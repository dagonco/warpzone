"""Native trophies in the library UI: the pure parsers of RPCS3's TROPCONF.SFM and TROPUSR.DAT,
the views, the PS3 disc link, and the endpoints over a fake hub root. Every file is built
here; none comes from a real console."""

import io
import os
import struct
import unittest
from datetime import UTC, datetime

from console_iso_support import ps3_iso
from library_support import game, games, write_catalog
from test_serve import PNG, ServeCase
from warpzone import inbox_console_iso, trophies

NPC = "NPWR99999_00"  # an obviously fake NPCommID
OTHER_NPC = "NPWR99998_00"
RTC_UNIX = 62_135_596_800_000_000  # microseconds from 0001-01-01 to 1970-01-01, UTC
WHEN = int(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp())
LATER = WHEN + 3600


def tick(epoch: int, micro: int = 123_456) -> int:
    return RTC_UNIX + epoch * 1_000_000 + micro


def tropusr(count: int, unlocked: dict[int, int], *, magic: int = 0x818F54AD) -> bytes:
    """A TROPUSR.DAT as RPCS3 writes it: header, two table headers, table 4 (0x60-byte entries)
    and table 6 (0x70-byte entries), big-endian. `unlocked` maps a trophy id to its tick."""
    t4_offset = 0x30 + 2 * 0x20
    t6_offset = t4_offset + count * 0x60
    head = struct.pack(">IIII", magic, 0x10000, 2, 0) + bytes(32)
    tables = struct.pack(">IIIIQQ", 4, 0x50, 1, count, t4_offset, 0)
    tables += struct.pack(">IIIIQQ", 6, 0x60, 1, count, t6_offset, 0)
    t4 = b"".join(
        struct.pack(">IIIIIIi", 4, 0x50, i, 0, i, 4, -1) + bytes(68) for i in range(count)
    )
    t6 = b""
    for i in range(count):
        stamp = unlocked.get(i, 0)
        state = 1 if i in unlocked else 0
        t6 += struct.pack(">IIIIIIIIQQ", 6, 0x60, i, 0, i, state, 0, 0, stamp, stamp) + bytes(64)
    return head + tables + t4 + t6


def tropconf(
    rows: list[tuple[int, str, bool, str, str]],
    *,
    npcommid: str = NPC,
    title: str = "Fake Trophy Game",
) -> bytes:
    """A TROPCONF.SFM: the signature comment, then `<trophyconf>` with one `<trophy>` per row
    (id, ttype, hidden, name, detail)."""
    body = "".join(
        f'<trophy id="{i:03d}" hidden="{"yes" if hidden else "no"}" ttype="{ttype}" pid="-1">'
        f"<name>{name}</name><detail>{detail}</detail></trophy>\n"
        for i, ttype, hidden, name, detail in rows
    )
    text = (
        "<!--Sce-Np-Trophy-Signature: 00ff-->\n"
        '<trophyconf version="1.0">\n'
        f"<npcommid>{npcommid}</npcommid>\n"
        "<trophyset-version>01.00</trophyset-version>\n"
        f"<title-name>{title}</title-name>\n"
        f"<title-detail>{title} detail</title-detail>\n"
        f"{body}</trophyconf>\n"
    )
    return text.encode("utf-8")


ROWS = [
    (0, "P", False, "All of them", "Win every trophy"),
    (1, "B", False, "First step", "Do the first thing"),
    (2, "S", True, "Secret ending", "See the secret ending"),
    (3, "G", True, "Hidden boss", "Beat the hidden boss"),
]


class TimeTests(unittest.TestCase):
    def test_a_tick_is_microseconds_from_year_one_in_utc(self) -> None:
        self.assertEqual(trophies.rpcs3_time(tick(WHEN)), WHEN)
        self.assertEqual(trophies.rpcs3_time(RTC_UNIX), 0)

    def test_no_tick_or_one_before_1970_is_no_time(self) -> None:
        self.assertIsNone(trophies.rpcs3_time(0))
        self.assertIsNone(trophies.rpcs3_time(RTC_UNIX - 1))


class TropusrTests(unittest.TestCase):
    def test_it_reports_the_unlocked_trophies_with_their_time(self) -> None:
        data = tropusr(4, {1: tick(WHEN), 3: tick(LATER)})
        self.assertEqual(trophies.parse_tropusr(data), {1: WHEN, 3: LATER})

    def test_none_unlocked_is_empty(self) -> None:
        self.assertEqual(trophies.parse_tropusr(tropusr(15, {})), {})

    def test_an_unlock_without_a_time_keeps_no_time(self) -> None:
        self.assertEqual(trophies.parse_tropusr(tropusr(2, {0: 0})), {0: None})

    def test_a_damaged_file_is_refused(self) -> None:
        good = tropusr(3, {1: tick(WHEN)})
        for bad in (b"", good[:40], tropusr(3, {}, magic=0x12345678), good[:-1]):
            with self.subTest(size=len(bad)), self.assertRaises(trophies.TrophyError):
                trophies.parse_tropusr(bad)


class TropconfTests(unittest.TestCase):
    def test_it_reads_the_title_and_each_trophy(self) -> None:
        conf = trophies.parse_tropconf(tropconf(ROWS))
        self.assertEqual(conf.title, "Fake Trophy Game")
        self.assertEqual(conf.detail, "Fake Trophy Game detail")
        self.assertEqual(
            conf.trophies[:3],
            (
                trophies.Trophy(0, "platinum", False, "All of them", "Win every trophy"),
                trophies.Trophy(1, "bronze", False, "First step", "Do the first thing"),
                trophies.Trophy(2, "silver", True, "Secret ending", "See the secret ending"),
            ),
        )
        self.assertEqual(conf.trophies[3].grade, "gold")

    def test_non_ascii_text_is_kept(self) -> None:
        conf = trophies.parse_tropconf(
            tropconf([(0, "B", False, "Reunión", "¡Hecho!")], title="Juego ™")
        )
        self.assertEqual(conf.title, "Juego ™")
        self.assertEqual(conf.trophies[0].name, "Reunión")

    def test_what_is_not_a_trophy_list_is_refused(self) -> None:
        for bad in (
            b"",
            b"not xml",
            b"<gameList></gameList>",
            b'<!DOCTYPE t [<!ENTITY a "x">]><trophyconf></trophyconf>',
            b"<trophyconf>" + b"x" * trophies.MAX_FILE_BYTES + b"</trophyconf>",
        ):
            with self.subTest(bad=bad[:30]), self.assertRaises(trophies.TrophyError):
                trophies.parse_tropconf(bad)


def fake_set(unlocked: dict[int, int | None]) -> trophies.TrophySet:
    conf = trophies.parse_tropconf(tropconf(ROWS))
    return trophies.TrophySet("ps3", NPC, conf.title, conf.detail, conf.trophies, unlocked)


class ViewTests(unittest.TestCase):
    def test_totals_count_each_grade(self) -> None:
        view = trophies.set_summary(fake_set({1: WHEN, 3: LATER}), [])
        self.assertEqual(view["count"], 4)
        self.assertEqual(view["earned"], 2)
        self.assertEqual(view["last"], LATER)
        self.assertEqual(
            view["grades"],
            {
                "platinum": {"total": 1, "earned": 0},
                "gold": {"total": 1, "earned": 1},
                "silver": {"total": 1, "earned": 0},
                "bronze": {"total": 1, "earned": 1},
            },
        )

    def test_a_hidden_trophy_not_unlocked_has_no_name_or_detail(self) -> None:
        listed = trophies.set_detail(fake_set({3: LATER}), [])["list"]
        self.assertEqual(
            listed[2],
            {
                "id": 2,
                "grade": "silver",
                "hidden": True,
                "name": None,
                "detail": None,
                "unlocked": False,
                "time": None,
            },
        )
        self.assertEqual(listed[3]["name"], "Hidden boss")
        self.assertEqual(listed[3]["time"], LATER)
        self.assertTrue(trophies.icon_visible(fake_set({3: LATER}), 3))
        self.assertFalse(trophies.icon_visible(fake_set({}), 2))
        self.assertTrue(trophies.icon_visible(fake_set({}), 1))
        self.assertFalse(trophies.icon_visible(fake_set({}), 9))

    def test_the_summary_puts_the_latest_unlock_first(self) -> None:
        a = fake_set({1: WHEN})
        b = trophies.TrophySet("ps3", OTHER_NPC, "Another", "", a.trophies, {0: LATER})
        c = trophies.TrophySet("ps3", "NPWR99997_00", "A none", "", a.trophies, {})
        found = trophies.summary_response([c, a, b], {})
        self.assertEqual([s["npcommid"] for s in found["sets"]], [OTHER_NPC, NPC, "NPWR99997_00"])
        self.assertEqual(found["total"]["sets"], 3)
        self.assertEqual(found["total"]["count"], 12)
        self.assertEqual(found["total"]["earned"], 2)
        self.assertEqual(found["total"]["last"], LATER)

    def test_only_valid_npcommids_are_folder_names(self) -> None:
        self.assertEqual(
            trophies.disc_ids(["NPWR99999_00", "npwr99999_00", "README", "NPWR1_00", OTHER_NPC]),
            (OTHER_NPC, NPC),
        )


class DiscTests(unittest.TestCase):
    def test_the_tropdir_folders_of_a_ps3_disc(self) -> None:
        image = io.BytesIO(ps3_iso(trophies=[NPC, OTHER_NPC]))
        self.assertEqual(inbox_console_iso.ps3_trophy_folders(image), [NPC, OTHER_NPC])

    def test_a_disc_without_tropdir_or_not_a_ps3_disc_has_none(self) -> None:
        self.assertEqual(inbox_console_iso.ps3_trophy_folders(io.BytesIO(ps3_iso())), [])
        self.assertEqual(inbox_console_iso.ps3_trophy_folders(io.BytesIO(b"\0" * 40000)), [])


PS3_GAME = game("ps3", "roms/ps3/Fake Trophy Game.dec.iso", "Fake Trophy Game", 50_000)


class ApiTests(ServeCase):
    def setUp(self) -> None:
        super().setUp()
        write_catalog(self.root, [*games(), ("ps3", PS3_GAME)])
        disc = self.library / PS3_GAME.primary
        disc.parent.mkdir(parents=True, exist_ok=True)
        disc.write_bytes(ps3_iso("BLES99999", "Fake", trophies=[NPC]))
        self.trophy_dir = self.root / "saves" / "rpcs3" / "trophy"
        self.put_set(NPC, ROWS, {1: tick(WHEN)})
        self.put_set(OTHER_NPC, ROWS[:2], {}, title="Unlinked Game")
        (self.trophy_dir / NPC / "ICON0.PNG").write_bytes(PNG)
        (self.trophy_dir / NPC / "TROP001.PNG").write_bytes(PNG)
        (self.trophy_dir / NPC / "TROP002.PNG").write_bytes(PNG)
        self.app.files.invalidate()

    def put_set(
        self, npc: str, rows: list[tuple[int, str, bool, str, str]], unlocked: dict[int, int], **kw
    ) -> None:
        folder = self.trophy_dir / npc
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "TROPCONF.SFM").write_bytes(tropconf(rows, npcommid=npc, **kw))
        (folder / "TROPUSR.DAT").write_bytes(tropusr(len(rows), unlocked))

    def listing(self) -> list[tuple[str, int, int]]:
        found = []
        for path in sorted((self.root / "saves").rglob("*")):
            st = path.lstat()
            found.append((path.relative_to(self.root).as_posix(), st.st_size, st.st_mtime_ns))
        return found

    def test_the_trophy_sets_and_their_games(self) -> None:
        reply = self.get("/api/v1/trophies")
        self.assertEqual(reply.status, 200)
        found = reply.json
        self.assertEqual([s["npcommid"] for s in found["sets"]], [NPC, OTHER_NPC])
        first = found["sets"][0]
        self.assertEqual(first["system"], "ps3")
        self.assertEqual(first["title"], "Fake Trophy Game")
        self.assertEqual(first["count"], 4)
        self.assertEqual(first["earned"], 1)
        self.assertEqual(first["last"], WHEN)
        self.assertEqual(
            first["games"], [{"id": PS3_GAME.id, "system": "ps3", "title": "Fake Trophy Game"}]
        )
        self.assertEqual(found["sets"][1]["games"], [])
        self.assertEqual(found["sets"][1]["title"], "Unlinked Game")
        self.assertNotIn("list", first)

    def test_one_set_in_full(self) -> None:
        found = self.get(f"/api/v1/trophies/ps3/{NPC}").json
        self.assertEqual(found["npcommid"], NPC)
        self.assertEqual(len(found["list"]), 4)
        self.assertEqual(found["list"][1]["unlocked"], True)
        self.assertEqual(found["list"][1]["time"], WHEN)
        self.assertIsNone(found["list"][2]["name"])

    def test_an_unknown_or_malformed_set_is_404(self) -> None:
        for path in (
            "/api/v1/trophies/ps3/NPWR00000_00",
            "/api/v1/trophies/ps3/..",
            "/api/v1/trophies/ps3/%2e%2e%2fsecret",
            "/api/v1/trophies/snes/" + NPC,
            f"/api/v1/trophies/ps3/{NPC.lower()}",
        ):
            with self.subTest(path=path):
                reply = self.get(path)
                self.assertEqual(reply.status, 404)
                self.assertEqual(self.error(reply)["code"], "not-found")

    def test_the_game_answer_lists_the_sets_of_its_disc(self) -> None:
        found = self.get(f"/api/v1/games/{PS3_GAME.id}").json["trophies"]
        self.assertEqual([s["npcommid"] for s in found], [NPC])
        self.assertEqual(len(found[0]["list"]), 4)
        other = self.get(f"/api/v1/games/{games()[0][1].id}").json
        self.assertEqual(other["trophies"], [])

    def test_the_system_list_marks_a_game_whose_disc_carries_a_held_set(self) -> None:
        bare = game("ps3", "roms/ps3/Fake Bare Game.dec.iso", "Fake Bare Game", 50_000)
        unheld = game("ps3", "roms/ps3/Fake Unheld Game.dec.iso", "Fake Unheld Game", 50_000)
        write_catalog(self.root, [*games(), ("ps3", PS3_GAME), ("ps3", bare), ("ps3", unheld)])
        (self.library / bare.primary).write_bytes(ps3_iso("BLES99998", "Bare"))
        (self.library / unheld.primary).write_bytes(
            ps3_iso("BLES99997", "Unheld", trophies=["NPWR99997_00"])
        )
        self.app.files.invalidate()
        found = self.get("/api/v1/systems/ps3/games").json["games"]
        self.assertEqual(
            {g["id"]: g["has_achievements"] for g in found},
            {PS3_GAME.id: True, bare.id: False, unheld.id: False},
        )
        psx = self.get("/api/v1/systems/psx/games").json["games"]
        self.assertEqual({g["has_achievements"] for g in psx}, {False})

    def test_icons_are_served_read_only(self) -> None:
        reply = self.get(f"/api/v1/trophies/ps3/{NPC}/icon")
        self.assertEqual((reply.status, reply.body), (200, PNG))
        self.assertEqual(reply.headers["Content-Type"], "image/png")
        self.assertEqual(self.get(f"/api/v1/trophies/ps3/{NPC}/icons/1").body, PNG)

    def test_an_icon_that_must_not_show_is_404(self) -> None:
        (self.trophy_dir / NPC / "TROP003.PNG").symlink_to(self.secret)
        for path in (
            f"/api/v1/trophies/ps3/{NPC}/icons/2",  # hidden and still locked
            f"/api/v1/trophies/ps3/{NPC}/icons/3",  # a link
            f"/api/v1/trophies/ps3/{NPC}/icons/0",  # no file
            f"/api/v1/trophies/ps3/{NPC}/icons/x",
            f"/api/v1/trophies/ps3/{NPC}/icons/..",
            f"/api/v1/trophies/ps3/{OTHER_NPC}/icon",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status, 404)

    def test_a_linked_trophy_folder_is_not_read(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "TROPCONF.SFM").write_bytes(tropconf(ROWS, npcommid="NPWR99996_00"))
        (self.trophy_dir / "NPWR99996_00").symlink_to(elsewhere)
        found = self.get("/api/v1/trophies").json
        self.assertNotIn("NPWR99996_00", [s["npcommid"] for s in found["sets"]])

    def test_a_change_on_disk_shows_on_the_next_request(self) -> None:
        self.put_set(OTHER_NPC, ROWS[:2], {0: tick(LATER)}, title="Unlinked Game")
        os.utime(self.trophy_dir / OTHER_NPC / "TROPUSR.DAT", ns=(1, 2))
        found = self.get("/api/v1/trophies").json
        self.assertEqual(found["sets"][0]["npcommid"], OTHER_NPC)
        self.assertEqual(found["sets"][0]["earned"], 1)

    def test_reading_trophies_writes_nothing(self) -> None:
        before = self.listing()
        self.get("/api/v1/trophies")
        self.get(f"/api/v1/trophies/ps3/{NPC}")
        self.get(f"/api/v1/trophies/ps3/{NPC}/icon")
        self.get(f"/api/v1/games/{PS3_GAME.id}")
        self.assertEqual(self.listing(), before)

    def test_no_trophy_folder_is_an_empty_answer(self) -> None:
        for path in sorted(self.trophy_dir.rglob("*"), reverse=True):
            path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
        found = self.get("/api/v1/trophies").json
        self.assertEqual(found["sets"], [])
        self.assertEqual(found["total"]["sets"], 0)


if __name__ == "__main__":
    unittest.main()
