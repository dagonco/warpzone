import unittest
import zipfile
import zlib
from unittest import mock

from inbox_support import age
from test_inbox import Base, Tools
from warpzone import gamelist
from warpzone import inbox_fbneo_md as md

ROM = b"\x00" * 0x100 + b"SEGA MEGA DRIVE " + b"brawler " * 300
FIRMWARE = b"chip firmware " * 100


def rom(name: str, data: bytes) -> md.Rom:
    return md.Rom(name, len(data), f"{zlib.crc32(data):08x}")


BRAWLER = md.RomSet(
    "brawler", "Brawler", (rom("Brawler (World).bin", ROM), rom("chip.bin", FIRMWARE))
)
LIST = ("frontend", "es-de", "gamelists", "genesis", "gamelist.xml")


class PureTests(unittest.TestCase):
    def test_the_shipped_sets_hold_a_rom_and_its_extra_files(self) -> None:
        self.assertEqual([s.name for s in md.SETS], ["paprium"])
        for s in md.SETS:
            self.assertGreater(len(s.roms), 1)
            for r in s.roms:
                self.assertRegex(r.crc32, r"\A[0-9a-f]{8}\Z")

    def test_a_new_entry_gets_the_emulator_and_the_title(self) -> None:
        new, action = md.update_list(gamelist.EMPTY_GAMELIST, BRAWLER)
        self.assertEqual(action, "added")
        self.assertEqual(gamelist.emulators(new), {"brawler.zip": "FinalBurn Neo"})
        self.assertIn("<name>Brawler</name>", new)
        self.assertEqual(md.update_list(new, BRAWLER), (new, "unchanged"))

    def test_a_title_already_there_is_kept(self) -> None:
        text = (
            "<gameList>\n\t<game>\n\t\t<path>./brawler.zip</path>\n"
            "\t\t<name>My title</name>\n\t</game>\n</gameList>\n"
        )
        new, _ = md.update_list(text, BRAWLER)
        self.assertIn("<name>My title</name>", new)
        self.assertNotIn("<name>Brawler</name>", new)


class RunTests(Base):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.object(md, "SETS", (BRAWLER,))
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_files_are_placed_together_under_the_set_name(self) -> None:
        self.zip_of("Brawler (Unl).zip", {"brawler.gen": ROM, "sub/fw.bin": FIRMWARE})
        before = self.tree()
        self.assertEqual(self.go(apply=False, tools=Tools()), 0)
        self.assertEqual(self.tree(), before)
        self.assertIn("would add the emulator of brawler.zip: FinalBurn Neo", self.out)

        self.assertEqual(self.go(tools=Tools()), 0)
        self.assertEqual(self.library(), ["genesis/brawler.zip"])
        with zipfile.ZipFile(self.roms / "genesis" / "brawler.zip") as z:
            self.assertEqual(z.namelist(), ["Brawler (World).bin", "chip.bin"])
            self.assertEqual(z.read("chip.bin"), FIRMWARE)
        text = self.hub.joinpath(*LIST).read_text()
        self.assertEqual(gamelist.emulators(text), {"brawler.zip": "FinalBurn Neo"})
        self.assertIn("!/roms/genesis/brawler.zip", self.out)
        self.assertEqual(self.done(), ["Brawler (Unl).zip"])
        self.assertEqual(self.review(), [])

    def test_a_folder_works_too_and_unverified_does_not_split_it(self) -> None:
        folder = self.inbox / "_unverified" / "genesis" / "Brawler"
        folder.mkdir(parents=True)
        (folder / "a.md").write_bytes(ROM)
        (folder / "b.bin").write_bytes(FIRMWARE)
        (folder / "readme.txt").write_bytes(b"hello")
        age(folder)
        self.assertEqual(self.go(tools=Tools()), 0)
        self.assertEqual(self.library(), ["genesis/brawler.zip"])

    def test_the_rom_alone_goes_to_review_naming_the_missing_file(self) -> None:
        path = self.inbox / "brawler.gen"
        path.write_bytes(ROM)
        age(path)
        self.assertEqual(self.go(tools=Tools()), 1)
        self.assertEqual(self.library(), [])
        self.assertIn("chip.bin", self.reason("brawler.gen"))

    def test_a_file_that_is_not_of_the_set_sends_the_item_to_review(self) -> None:
        self.zip_of("b.zip", {"a.gen": ROM, "b.bin": FIRMWARE, "other.bin": b"other game"})
        self.assertEqual(self.go(tools=Tools()), 1)
        self.assertIn("other.bin", self.reason("b.zip"))

    def test_the_same_set_again_is_already_there_and_a_different_file_is_kept(self) -> None:
        files = {"a.gen": ROM, "b.bin": FIRMWARE}
        self.zip_of("one.zip", files)
        self.assertEqual(self.go(tools=Tools()), 0)
        self.zip_of("two.zip", files)
        self.assertEqual(self.go(tools=Tools()), 0)
        self.assertIn("already in the library", self.out)

        target = self.roms / "genesis" / "brawler.zip"
        with zipfile.ZipFile(target, "w") as z:
            z.writestr("x.bin", b"something else")
        before = target.read_bytes()
        self.zip_of("three.zip", files)
        self.assertEqual(self.go(tools=Tools()), 1)
        self.assertEqual(target.read_bytes(), before)
        self.assertIn("already in the library", self.reason("three.zip"))

    def test_an_item_without_the_rom_is_not_claimed(self) -> None:
        self.zip_of("fw.zip", {"b.bin": FIRMWARE})
        self.assertEqual(self.go(tools=Tools()), 1)
        self.assertIn("no DAT match", self.reason("fw.zip"))


if __name__ == "__main__":
    unittest.main()
