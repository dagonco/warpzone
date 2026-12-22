import struct
import tempfile
import unittest
from pathlib import Path

from switch_support import make_nsp, make_nup, nup_package
from test_inbox_switch import MK8, MK8_DLC, MK8_UPD, SwitchBase
from warpzone import inbox_nup as nup
from warpzone import inbox_switch as sw
from warpzone.inbox_core import whitelist_line

S2 = "0400ABCDEF012000"  # a made-up Switch 2 game titledb does not know
GAME, UPDATE, ADDON = 0, 1, 2
STANDALONE = 1
MK8_TITLE = "Mario Kart 8 Deluxe"


def patched(data: bytes, at: int, value: bytes) -> bytes:
    return data[:at] + value + data[at + len(value) :]


class HeaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = make_nup(nup_package(MK8))

    def refuse(self, data: bytes, message: str, size: int | None = None) -> None:
        with self.assertRaisesRegex(nup.NupError, message):
            nup.parse_superblock(data[:0x80], len(data) if size is None else size)

    def test_a_good_header(self) -> None:
        block = nup.parse_superblock(self.data[:0x80], len(self.data))
        self.assertEqual((block.toc_offset, block.package_count), (0x80, 1))
        self.assertEqual(block.toc_size, 0x70)

    def test_headers_that_do_not_describe_the_file_are_refused(self) -> None:
        d = self.data
        self.refuse(b"PFS0" + d[4:], "bad magic")
        self.refuse(d[:0x7F], "bad magic", len(d))
        self.refuse(patched(d, 3, b"\x02"), "version 2 is not supported")
        self.refuse(patched(d, 0x4C, b"\x04"), "unknown NUP flags 0x4")
        self.refuse(d, "bytes but the file has", len(d) - 1)
        self.refuse(patched(d, 0x04, struct.pack("<H", 0x40)), "does not follow the header")
        self.refuse(patched(d, 0x08, struct.pack("<Q", 0x90)), "does not follow the header")
        self.refuse(patched(d, 0x10, struct.pack("<Q", 2**63)), "past its region")
        self.refuse(patched(d, 0x38, struct.pack("<Q", 0xF1)), "past its region")
        self.refuse(patched(d, 0x48, struct.pack("<I", 0)), r"lists 0 package")
        self.refuse(patched(d, 0x48, struct.pack("<I", 2**31)), "package")
        self.refuse(patched(d, 0x48, struct.pack("<I", 2)), "too small")

    def test_package_records_that_cannot_be_trusted_are_refused(self) -> None:
        toc, size = self.data[0x80:0xF0], len(self.data)
        cases = {
            "bad NUP table": patched(toc, 0, b"XXXX"),
            "different packages": patched(toc, 4, struct.pack("<I", 2)),
            "unknown NUP package kind 3": patched(toc, 0x30 + 0x18, b"\x03"),
            "meta block runs past": patched(toc, 0x30 + 0x20, struct.pack("<Q", size + 1)),
        }
        for message, data in cases.items():
            with self.subTest(message), self.assertRaisesRegex(nup.NupError, message):
                nup.parse_packages(data, 1, size)
        with self.assertRaises(nup.NupError):
            nup.parse_packages(toc[:-1], 1, size)


class ReadTests(unittest.TestCase):
    def read(self, data: bytes) -> list[nup.Package]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.nup"
            path.write_bytes(data)
            return nup.read_nup(path)

    def test_the_packages_and_their_titles(self) -> None:
        found = self.read(
            make_nup(
                nup_package(MK8, title="Pokémon"),
                nup_package(MK8, 65536, UPDATE, flags=STANDALONE),
                nup_package(MK8, 65536, UPDATE, flags=STANDALONE, romfs=False),
            )
        )
        self.assertEqual([p.title for p in found], ["Pokémon", "", ""])
        self.assertEqual([p.kind for p in found], [GAME, UPDATE, UPDATE])
        self.assertEqual([p.standalone for p in found], [False, True, False])
        self.assertEqual((found[1].title_id, found[1].version), (MK8, 65536))

    def test_a_damaged_table_of_contents_is_refused(self) -> None:
        data = make_nup(nup_package(MK8))
        with self.assertRaisesRegex(nup.NupError, "SHA-256 mismatch"):
            self.read(patched(data, 0x80 + 0x30, b"\xff"))

    def test_a_meta_block_with_a_record_past_its_end_gives_no_title(self) -> None:
        data = make_nup(nup_package(MK8, title="Name"))
        size_field = len(data) - len("Name") - 4
        self.assertEqual(self.read(patched(data, size_field, b"\xff\xff"))[0].title, "")


class MainPackageTests(unittest.TestCase):
    def pick(self, *packages: nup.Package) -> tuple[int, int]:
        found = nup.main_package(packages)
        return found.kind, found.version

    def test_which_package_a_container_is_filed_as(self) -> None:
        game = nup.Package(MK8, 0, GAME)
        update = nup.Package(MK8, 65536, UPDATE)
        whole = nup.Package(MK8, 131072, UPDATE, standalone=True)
        older = nup.Package(MK8, 65536, UPDATE, standalone=True)
        dlc = nup.Package(MK8_DLC, 196608, ADDON)
        self.assertEqual(self.pick(game), (GAME, 0))
        self.assertEqual(self.pick(dlc, update, game), (GAME, 65536))
        self.assertEqual(self.pick(older, whole, dlc), (GAME, 131072))
        self.assertEqual(self.pick(update), (UPDATE, 65536))
        self.assertEqual(self.pick(dlc), (ADDON, 196608))
        for packages in ((game, game), (update, dlc), (dlc, dlc)):
            with self.subTest(packages), self.assertRaisesRegex(nup.NupError, "split it first"):
                self.pick(*packages)


class LibraryKeyTests(unittest.TestCase):
    def test_the_kind_of_a_nup_is_in_its_name(self) -> None:
        self.assertEqual(sw.library_key(f"a [{S2}][v5][UPD].nup"), (S2, 5, "UPD"))
        self.assertEqual(sw.library_key(f"a [{S2}][v5].nup"), (S2, 5, "BASE"))
        self.assertEqual(sw.library_key(f"a [{MK8_UPD}][v5][BASE].nsp"), (MK8_UPD, 5, "UPD"))
        self.assertIsNone(sw.library_key(f"a [{MK8}][v5][BASE].nsz"))
        self.assertIsNone(sw.library_key("a.nup"))


class PlacingTests(SwitchBase):
    def test_a_game_is_filed_as_it_is_without_nsz_or_keys(self) -> None:
        data = make_nup(nup_package(MK8))
        self.drop("a1b2c3.nup", data)
        self.assertEqual(self.go(nsz=False, keys=False), 0, self.out)
        name = f"{MK8_TITLE} [{MK8}][v0][BASE].nup"
        self.assertEqual(self.files(), [f"roms/switch/{name}"])
        self.assertEqual(self.read(f"roms/switch/{name}"), data)
        self.assertIn(whitelist_line("switch", name), self.out)
        self.assertIn("only its table of contents is checked", self.out)
        self.assertEqual(self.done(), ["a1b2c3.nup"])
        self.assertEqual(self.nsz_calls(), [])

    def test_a_whole_game_packed_as_an_update_is_filed_as_the_game(self) -> None:
        for title_id in (MK8, MK8_UPD):
            with self.subTest(title_id):
                self.setUp()
                self.drop(
                    "x.nup", make_nup(nup_package(title_id, 917504, UPDATE, flags=STANDALONE))
                )
                self.assertEqual(self.go(), 0, self.out)
                self.assertEqual(
                    self.files(), [f"roms/switch/{MK8_TITLE} [{MK8}][v917504][BASE].nup"]
                )
                self.assertIn("filed as the game", self.out)

    def test_updates_and_dlc_go_to_their_folders(self) -> None:
        self.drop("u.nup", make_nup(nup_package(MK8, 65536, UPDATE, flags=1, romfs=False)))
        self.drop("d.nup", make_nup(nup_package(MK8_DLC, 0, ADDON)))
        self.assertEqual(self.go(), 0, self.out)
        self.assertEqual(
            self.files("extras/switch"),
            [
                f"dlc/{MK8_TITLE}/{MK8_TITLE} - Wave 1 [{MK8_DLC}][v0][DLC].nup",
                f"updates/{MK8_TITLE}/{MK8_TITLE} [{MK8}][v65536][UPD].nup",
            ],
        )

    def test_a_game_with_its_update_and_dlc_inside(self) -> None:
        self.drop(
            "x.nup",
            make_nup(
                nup_package(MK8), nup_package(MK8, 65536, UPDATE), nup_package(MK8_DLC, 0, ADDON)
            ),
        )
        self.assertEqual(self.go(), 0, self.out)
        self.assertEqual(self.files(), [f"roms/switch/{MK8_TITLE} [{MK8}][v65536][BASE].nup"])
        self.assertIn("holds the game with 1 update(s) and 1 DLC", self.out)

    def test_the_title_in_the_file_names_a_game_titledb_cannot(self) -> None:
        data = make_nup(nup_package(S2, title="../Made: UP™"))
        for titledb, note in ((True, "not in titledb"), (False, "titledb_dir is not set")):
            with self.subTest(titledb=titledb):
                self.setUp()
                self.drop("x.nup", data)
                self.assertEqual(self.go(titledb=titledb), 0, self.out)
                self.assertEqual(self.files(), [f"roms/switch/-Made - Up [{S2}][v0][BASE].nup"])
                self.assertIn(note, self.out)

    def test_report_only_writes_nothing(self) -> None:
        self.drop("x.nup", make_nup(nup_package(MK8)))
        before = self.tree()
        self.assertEqual(self.go(apply=False), 0, self.out)
        self.assertIn("would place", self.out)
        self.assertEqual(self.tree(), before)


class ReviewTests(SwitchBase):
    def reviewed(self, data: bytes, message: str, **kw: bool) -> None:
        self.drop("x.nup", data)
        self.assertEqual(self.go(**kw), 1, self.out)
        self.assertIn(message, self.reason("x.nup"))
        self.assertEqual(self.files(), [])

    def test_a_cut_copy(self) -> None:
        self.reviewed(make_nup(nup_package(MK8))[:-1], "bytes but the file has")

    def test_not_a_nup(self) -> None:
        self.reviewed(make_nsp(MK8), "not a NUP container")

    def test_a_title_id_of_another_kind(self) -> None:
        self.reviewed(make_nup(nup_package(MK8_DLC)), "says BASE but the TitleID says DLC")

    def test_a_game_with_no_name_anywhere(self) -> None:
        self.reviewed(make_nup(nup_package(S2)), "is not in titledb")

    def test_a_dlc_needs_titledb(self) -> None:
        self.reviewed(
            make_nup(nup_package(MK8_DLC, 0, ADDON, title="Wave 1")),
            "titledb_dir is not set",
            titledb=False,
        )


class AlreadyThereTests(SwitchBase):
    def place(self, folder: str, name: str, data: bytes) -> None:
        path = self.hub / "library" / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def test_the_same_file_under_another_name_is_already_there(self) -> None:
        data = make_nup(nup_package(MK8))
        self.place("roms/switch", f"Old [{MK8}][v0].nup", data)
        self.drop("x.nup", data)
        self.assertEqual(self.go(), 0, self.out)
        self.assertEqual(self.files(), [f"roms/switch/Old [{MK8}][v0].nup"])
        self.assertIn("already in the library", self.out)

    def test_other_bytes_for_the_same_game_go_to_review(self) -> None:
        self.place("roms/switch", f"{MK8_TITLE} [{MK8}][v0][BASE].nsp", make_nsp(MK8))
        self.drop("x.nup", make_nup(nup_package(MK8)))
        self.assertEqual(self.go(), 1)
        self.assertIn("a different file for", self.reason("x.nup"))

    def test_an_update_with_the_title_id_of_its_game_is_not_the_game(self) -> None:
        name = f"{MK8_TITLE} [{MK8}][v65536][UPD].nup"
        self.place(f"extras/switch/updates/{MK8_TITLE}", name, b"update")
        self.drop("x.nup", make_nup(nup_package(MK8), nup_package(MK8, 65536, UPDATE)))
        self.assertEqual(self.go(), 0, self.out)
        self.assertEqual(self.files("roms/switch"), [f"{MK8_TITLE} [{MK8}][v65536][BASE].nup"])


if __name__ == "__main__":
    unittest.main()
