"""PS Vita trophies (Vita3K) in the library UI: the pure reader of Vita3K's TROPUSR.DAT, the
language rule, the set, and the endpoints over a fake hub root with the link through the
installed app's `sce_sys/trophy/`. Every file is built here; none comes from a real console."""

import dataclasses
import os
import struct
import tempfile
import unittest
from pathlib import Path

from library_support import game, games, write_catalog
from test_serve import PNG, ServeCase
from test_trophies import ROWS, tropconf
from warpzone import trophies, trophies_store

NPC = "NPWR99999_00"  # an obviously fake NPCommID
OTHER_NPC = "NPWR99998_00"
WHEN = 1_767_323_045  # 2026-01-02 03:04:05 UTC, in Unix seconds as Vita3K writes them
LATER = WHEN + 3600
VITA_GAME = game("psvita", "roms/psvita/app/PCSE99999", "Fake Vita", 50_000, kind="dir")


def vita_tropusr(
    unlocked: dict[int, int],
    *,
    stamps: dict[int, int] | None = None,
    magic: int = 0x12D5819A,
    count: int = len(ROWS),
) -> bytes:
    """A TROPUSR.DAT as Vita3K writes it (`save_trophy_progress_file` in
    vita3k/np/src/trophy/context.cpp): little-endian magic, the unlock bits, the hidden bits,
    the group count, the trophy count, the platinum id, 16 group counts, 128 timestamps in Unix
    seconds and 128 grades. `stamps` sets a time without its unlock bit."""
    progress = [0, 0, 0, 0]
    times = [0] * 128
    for number, stamp in unlocked.items():
        progress[number >> 5] |= 1 << (number & 31)
        times[number] = stamp
    for number, stamp in (stamps or {}).items():
        times[number] = stamp
    return struct.pack(
        "<I4I4IIIi16I128Q128i",
        magic,
        *progress,
        *[0, 0, 0, 0],
        0,
        count,
        0,
        *[0] * 16,
        *times,
        *[4] * 128,
    )


class TropusrTests(unittest.TestCase):
    def test_the_file_is_vita3ks_size(self) -> None:
        self.assertEqual(len(vita_tropusr({})), 1648)

    def test_it_reports_the_unlocked_trophies_with_their_unix_time(self) -> None:
        data = vita_tropusr({1: WHEN, 3: LATER, 40: LATER, 127: WHEN})
        self.assertEqual(
            trophies.parse_vita3k_tropusr(data), {1: WHEN, 3: LATER, 40: LATER, 127: WHEN}
        )

    def test_a_time_without_its_unlock_bit_is_not_an_unlock(self) -> None:
        data = vita_tropusr({1: WHEN}, stamps={2: LATER})
        self.assertEqual(trophies.parse_vita3k_tropusr(data), {1: WHEN})

    def test_an_unlock_without_a_time_keeps_no_time(self) -> None:
        self.assertEqual(trophies.parse_vita3k_tropusr(vita_tropusr({0: 0})), {0: None})

    def test_a_file_vita3k_would_not_load_is_refused(self) -> None:
        good = vita_tropusr({1: WHEN})
        for bad in (
            b"",
            good[:1647],
            vita_tropusr({1: WHEN}, magic=0x818F54AD),
            good[::-1],
            good + bytes(trophies.MAX_FILE_BYTES),
        ):
            with self.subTest(size=len(bad)), self.assertRaises(trophies.TrophyError):
                trophies.parse_vita3k_tropusr(bad)


class LanguageTests(unittest.TestCase):
    def test_unset_is_vita3ks_default_system_language_then_the_master_file(self) -> None:
        self.assertEqual(trophies.vita3k_language_files(None), ("TROP_01.SFM", "TROP.SFM"))

    def test_the_scrape_language_picks_its_files_in_order(self) -> None:
        self.assertEqual(trophies.vita3k_language_files("es"), ("TROP_03.SFM", "TROP.SFM"))
        self.assertEqual(
            trophies.vita3k_language_files("en"), ("TROP_01.SFM", "TROP_18.SFM", "TROP.SFM")
        )
        self.assertEqual(
            trophies.vita3k_language_files("pt"), ("TROP_07.SFM", "TROP_17.SFM", "TROP.SFM")
        )
        self.assertEqual(trophies.vita3k_language_files("tr"), ("TROP_19.SFM", "TROP.SFM"))

    def test_a_language_the_vita_does_not_have_is_the_master_file(self) -> None:
        for code in ("cz", "hu", "sk"):
            with self.subTest(code=code):
                self.assertEqual(trophies.vita3k_language_files(code), ("TROP.SFM",))

    def test_every_scrape_language_has_a_rule(self) -> None:
        from warpzone.config import SCRAPE_LANGUAGES

        for code in sorted(SCRAPE_LANGUAGES):
            with self.subTest(code=code):
                files = trophies.vita3k_language_files(code)
                self.assertEqual(files[-1], "TROP.SFM")
                for name in files[:-1]:
                    self.assertRegex(name, r"^TROP_(0\d|1\d)\.SFM$")


class SetTests(unittest.TestCase):
    def test_the_language_file_gives_the_text_grades_and_hidden_flags(self) -> None:
        text = tropconf(ROWS, title="Juego falso")
        found = trophies.vita3k_set(NPC, text, vita_tropusr({1: WHEN, 3: LATER, 9: LATER}))
        self.assertEqual((found.system, found.npcommid), ("psvita", NPC))
        self.assertEqual((found.title, found.detail), ("Juego falso", "Juego falso detail"))
        self.assertEqual(
            found.trophies[:3],
            (
                trophies.Trophy(0, "platinum", False, "All of them", "Win every trophy"),
                trophies.Trophy(1, "bronze", False, "First step", "Do the first thing"),
                trophies.Trophy(2, "silver", True, "Secret ending", "See the secret ending"),
            ),
        )
        self.assertEqual(found.unlocked, {1: WHEN, 3: LATER})  # 9 is not in the list

    def test_a_missing_or_damaged_unlock_file_is_nothing_earned(self) -> None:
        for usr in (None, b"junk", vita_tropusr({1: WHEN}, magic=1)):
            with self.subTest(usr=usr[:4] if usr else usr):
                found = trophies.vita3k_set(NPC, tropconf(ROWS), usr)
                self.assertEqual((len(found.trophies), found.unlocked), (4, {}))

    def test_a_damaged_language_file_is_refused(self) -> None:
        with self.assertRaises(trophies.TrophyError):
            trophies.vita3k_set(NPC, b"<trophyconf><trophy", None)


def put_conf(root: Path, npc: str, files: dict[str, bytes]) -> Path:
    folder = root / "saves" / "vita3k" / "trophy" / "conf" / npc
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return folder


def put_usr(root: Path, npc: str, data: bytes) -> Path:
    path = root / "saves" / "vita3k" / "trophy" / "data" / npc / "TROPUSR.DAT"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class StoreLanguageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        put_conf(
            self.root,
            NPC,
            {
                "TROPCONF.SFM": tropconf([]),
                "TROP.SFM": tropconf(ROWS, title="Master"),
                "TROP_01.SFM": tropconf(ROWS, title="English"),
                "TROP_03.SFM": tropconf(ROWS, title="Español"),
            },
        )

    def title(self, language: str | None) -> str:
        store = trophies_store.TrophyStore(self.root, interval=0, language=language)
        return store.sets()[0].title

    def test_the_language_rule_picks_the_first_file_there(self) -> None:
        self.assertEqual(self.title(None), "English")
        self.assertEqual(self.title("es"), "Español")
        self.assertEqual(self.title("de"), "Master")

    def test_a_damaged_language_file_gives_way_to_the_next(self) -> None:
        folder = self.root / "saves" / "vita3k" / "trophy" / "conf" / NPC
        (folder / "TROP_03.SFM").write_bytes(b"<trophyconf><trophy")
        self.assertEqual(self.title("es"), "Master")

    def test_a_language_file_that_arrives_later_is_read(self) -> None:
        store = trophies_store.TrophyStore(self.root, interval=0, language="de")
        self.assertEqual(store.sets()[0].title, "Master")
        folder = self.root / "saves" / "vita3k" / "trophy" / "conf" / NPC
        (folder / "TROP_04.SFM").write_bytes(tropconf(ROWS, title="Deutsch"))
        self.assertEqual(store.sets()[0].title, "Deutsch")


class ApiTests(ServeCase):
    def setUp(self) -> None:
        super().setUp()
        write_catalog(self.root, [*games(), ("psvita", VITA_GAME)])
        trophy = self.library / VITA_GAME.primary / "sce_sys" / "trophy"
        (trophy / NPC).mkdir(parents=True)
        (trophy / NPC / "TROPHY.TRP").write_bytes(b"\xdc\xa2\x4d\x00")
        (trophy / "@eaDir").mkdir()  # a NAS's index folder, not a set
        self.folder = put_conf(
            self.root,
            NPC,
            {
                "TROPCONF.SFM": tropconf([]),
                "TROP.SFM": tropconf(ROWS, title="Fake Vita Game"),
                "ICON0.PNG": PNG,
                "TROP001.PNG": PNG,
                "TROP002.PNG": PNG,
            },
        )
        self.usr = put_usr(self.root, NPC, vita_tropusr({1: WHEN}))
        put_conf(self.root, OTHER_NPC, {"TROP.SFM": tropconf(ROWS, title="Unlinked Vita")})
        self.app.files.invalidate()

    def listing(self) -> list[tuple[str, int, int]]:
        found = []
        for path in sorted((self.root / "saves").rglob("*")):
            st = path.lstat()
            found.append((path.relative_to(self.root).as_posix(), st.st_size, st.st_mtime_ns))
        return found

    def test_the_vita_sets_and_their_games(self) -> None:
        found = self.get("/api/v1/trophies").json
        self.assertEqual([s["npcommid"] for s in found["sets"]], [NPC, OTHER_NPC])
        first = found["sets"][0]
        self.assertEqual((first["system"], first["title"]), ("psvita", "Fake Vita Game"))
        self.assertEqual((first["count"], first["earned"], first["last"]), (4, 1, WHEN))
        self.assertEqual(
            first["games"], [{"id": VITA_GAME.id, "system": "psvita", "title": VITA_GAME.title}]
        )
        self.assertEqual(found["sets"][1]["games"], [])
        self.assertEqual(found["sets"][1]["earned"], 0)  # a list with no unlock file

    def test_one_set_in_full(self) -> None:
        found = self.get(f"/api/v1/trophies/psvita/{NPC}").json
        self.assertEqual(len(found["list"]), 4)
        self.assertEqual((found["list"][1]["unlocked"], found["list"][1]["time"]), (True, WHEN))
        self.assertEqual(found["list"][1]["name"], "First step")
        self.assertIsNone(found["list"][2]["name"])  # hidden, still locked

    def test_the_game_answer_lists_the_sets_of_its_app(self) -> None:
        found = self.get(f"/api/v1/games/{VITA_GAME.id}").json["trophies"]
        self.assertEqual([s["npcommid"] for s in found], [NPC])
        self.assertEqual(found[0]["system"], "psvita")

    def test_an_unlock_file_without_a_list_shows_no_set(self) -> None:
        put_usr(self.root, "NPWR99997_00", vita_tropusr({0: WHEN}))
        found = self.get("/api/v1/trophies").json
        self.assertNotIn("NPWR99997_00", [s["npcommid"] for s in found["sets"]])

    def test_a_damaged_list_leaves_only_that_set_out(self) -> None:
        (self.folder / "TROP.SFM").write_bytes(b"<trophyconf><trophy")
        found = self.get("/api/v1/trophies").json
        self.assertEqual([s["npcommid"] for s in found["sets"]], [OTHER_NPC])
        self.assertEqual(self.get(f"/api/v1/trophies/psvita/{NPC}").status, 404)

    def test_a_new_unlock_shows_on_the_next_request(self) -> None:
        self.usr.write_bytes(vita_tropusr({1: WHEN, 0: LATER}))
        os.utime(self.usr, ns=(1, 2))
        found = self.get(f"/api/v1/trophies/psvita/{NPC}").json
        self.assertEqual((found["earned"], found["last"]), (2, LATER))

    def test_icons_are_served_read_only(self) -> None:
        reply = self.get(f"/api/v1/trophies/psvita/{NPC}/icon")
        self.assertEqual((reply.status, reply.body), (200, PNG))
        self.assertEqual(self.get(f"/api/v1/trophies/psvita/{NPC}/icons/1").body, PNG)
        self.assertEqual(self.get(f"/api/v1/trophies/psvita/{NPC}/icons/2").status, 404)

    def test_a_linked_set_or_unlock_file_is_not_read(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "TROP.SFM").write_bytes(tropconf(ROWS))
        (self.folder.parent / "NPWR99996_00").symlink_to(elsewhere)
        self.usr.unlink()
        self.usr.symlink_to(self.tmp / "x.dat")
        (self.tmp / "x.dat").write_bytes(vita_tropusr({0: WHEN}))
        found = self.get("/api/v1/trophies").json
        self.assertNotIn("NPWR99996_00", [s["npcommid"] for s in found["sets"]])
        self.assertEqual(found["sets"][0]["earned"], 0)

    def test_a_linked_trophy_folder_in_the_app_links_no_game(self) -> None:
        trophy = self.library / VITA_GAME.primary / "sce_sys" / "trophy"
        (self.tmp / "away" / NPC).mkdir(parents=True)
        (trophy / NPC / "TROPHY.TRP").unlink()
        (trophy / NPC).rmdir()
        trophy.rename(self.tmp / "gone")
        trophy.symlink_to(self.tmp / "away")
        found = self.get("/api/v1/trophies").json
        self.assertEqual(found["sets"][0]["games"], [])

    def test_reading_trophies_writes_nothing(self) -> None:
        before = self.listing()
        self.get("/api/v1/trophies")
        self.get(f"/api/v1/trophies/psvita/{NPC}")
        self.get(f"/api/v1/trophies/psvita/{NPC}/icon")
        self.get(f"/api/v1/games/{VITA_GAME.id}")
        self.assertEqual(self.listing(), before)

    def test_the_server_reads_the_names_in_the_scrape_language(self) -> None:
        (self.folder / "TROP_03.SFM").write_bytes(tropconf(ROWS, title="Falso"))
        self.cfg = dataclasses.replace(
            self.cfg, inbox=dataclasses.replace(self.cfg.inbox, scrape_language="es")
        )
        self.start(files=None)  # the App builds its own HubFiles from the configuration
        found = self.get(f"/api/v1/trophies/psvita/{NPC}").json
        self.assertEqual(found["title"], "Falso")


if __name__ == "__main__":
    unittest.main()
