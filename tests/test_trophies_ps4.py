"""PS4 trophies (shadPS4) in the library UI: the pure readers of the decrypted trophy list, the
unlock file and `npbind.dat`, the language rule, and the endpoints over a fake hub root. Every
file is built here; none comes from a real console."""

import dataclasses
import os
import struct
import tempfile
import unittest
from pathlib import Path

from console_iso_support import ps3_iso
from library_support import game, games, write_catalog
from test_serve import PNG, ServeCase
from test_trophies import ROWS, tropconf, tropusr
from warpzone import trophies, trophies_store

NPC = "NPWR99999_00"  # an obviously fake NPCommID
OTHER_NPC = "NPWR99998_00"
WHEN = 1_767_323_045  # 2026-01-02 03:04:05 UTC, in Unix seconds as shadPS4 writes them
LATER = WHEN + 3600
PS4_GAME = dict(games())["ps4"]  # roms/ps4/games/CUSA00000

# (id, ttype, hidden): the structure of the fake list.
SHAPE = [(0, "P", False), (1, "B", False), (2, "S", True), (3, "G", True)]
NAMES = {
    0: ("All of them", "Win every trophy"),
    1: ("First step", "Do the first thing"),
    2: ("Secret ending", "See the secret ending"),
    3: ("Hidden boss", "Beat the hidden boss"),
}


def trophy_xml(
    *,
    title: str | None = "Fake PS4 Game",
    names: dict[int, tuple[str, str]] | None = None,
    attributes: bool = True,
    unlocked: dict[int, int | None] | None = None,
    npcommid: str = NPC,
) -> bytes:
    """A shadPS4 trophy XML: `TROP.XML` or a `TROP_xx.XML` with `names`, `TROPCONF.XML` without,
    or the user's unlock file (a copy of `TROPCONF.XML` with `unlockstate` and `timestamp`)."""
    rows = []
    for number, ttype, hidden in SHAPE:
        attrs = f'id="{number:03d}"'
        if attributes:
            attrs += f' hidden="{"yes" if hidden else "no"}" ttype="{ttype}" pid="-1"'
        if unlocked is not None and number in unlocked:
            stamp = unlocked[number]
            attrs += ' unlockstate="true"'
            attrs += f' timestamp="{stamp}"' if stamp is not None else ""
        if names is None:
            rows.append(f"<trophy {attrs} />")
        else:
            name, detail = names[number]
            rows.append(f"<trophy {attrs}><name>{name}</name><detail>{detail}</detail></trophy>")
    head = f"<title-name>{title}</title-name><title-detail>{title} detail</title-detail>"
    text = (
        '<?xml version="1.0"?>\n'
        '<trophyconf version="1.1" platform="ps4" policy="large">\n'
        f"<npcommid>{npcommid}</npcommid>\n"
        "<trophyset-version>01.00</trophyset-version>\n"
        f"{head if title is not None else ''}\n" + "\n".join(rows) + "\n</trophyconf>\n"
    )
    return text.encode("utf-8")


def npbind(ids: list[str], *, magic: int = 0xD294A018) -> bytes:
    """An `npbind.dat` as shadPS4 reads it (npbind.cpp): a 0x80-byte big-endian header, then per
    entry four type-size-data records and 0x98 bytes of padding, then a 20-byte digest."""
    head = struct.pack(">IIQQQ", magic, 1, 0, 0x14C, len(ids)) + bytes(0x60)
    body = b""
    for npc in ids:
        body += struct.pack(">HH", 0x10, 12) + npc.encode("ascii")[:12].ljust(12, b"\0")
        body += struct.pack(">HH", 0x11, 12) + bytes(12)
        body += struct.pack(">HH", 0x12, 176) + bytes(176)
        body += struct.pack(">HH", 0x13, 16) + bytes(16)
        body += bytes(0x98)
    return head + body + bytes(20)


class UnlockFileTests(unittest.TestCase):
    def test_it_reports_the_unlocked_trophies_with_their_unix_time(self) -> None:
        data = trophy_xml(title=None, unlocked={1: WHEN, 3: LATER})
        self.assertEqual(trophies.parse_shadps4_unlocks(data), {1: WHEN, 3: LATER})

    def test_none_unlocked_is_empty(self) -> None:
        self.assertEqual(trophies.parse_shadps4_unlocks(trophy_xml(title=None)), {})

    def test_an_unlock_without_a_time_keeps_no_time(self) -> None:
        data = trophy_xml(title=None, unlocked={0: None, 2: 0})
        self.assertEqual(trophies.parse_shadps4_unlocks(data), {0: None, 2: None})

    def test_unlockstate_is_read_like_shadps4_reads_a_boolean(self) -> None:
        data = (
            b'<trophyconf><trophy id="000" unlockstate="false" timestamp="5" />'
            b'<trophy id="001" unlockstate="1" timestamp="7" />'
            b'<trophy id="002" unlockstate="" /><trophy id="x" unlockstate="true" /></trophyconf>'
        )
        self.assertEqual(trophies.parse_shadps4_unlocks(data), {1: 7})

    def test_a_damaged_file_is_refused(self) -> None:
        for bad in (
            b"",
            b"<trophyconf><trophy",
            b'<!DOCTYPE t [<!ENTITY a "x">]><trophyconf></trophyconf>',
            b"<gameList></gameList>",
        ):
            with self.subTest(bad=bad[:30]), self.assertRaises(trophies.TrophyError):
                trophies.parse_shadps4_unlocks(bad)


class LanguageTests(unittest.TestCase):
    def test_unset_is_shadps4s_default_console_language_then_the_master_file(self) -> None:
        self.assertEqual(trophies.shadps4_language_files(None), ("TROP_01.XML", "TROP.XML"))

    def test_the_scrape_language_picks_its_files_in_order(self) -> None:
        self.assertEqual(
            trophies.shadps4_language_files("es"), ("TROP_03.XML", "TROP_20.XML", "TROP.XML")
        )
        self.assertEqual(trophies.shadps4_language_files("ja"), ("TROP_00.XML", "TROP.XML"))
        self.assertEqual(
            trophies.shadps4_language_files("en"), ("TROP_01.XML", "TROP_18.XML", "TROP.XML")
        )

    def test_a_language_the_ps4_does_not_have_is_the_master_file(self) -> None:
        self.assertEqual(trophies.shadps4_language_files("sk"), ("TROP.XML",))

    def test_every_scrape_language_has_a_rule(self) -> None:
        from warpzone.config import SCRAPE_LANGUAGES

        for code in sorted(SCRAPE_LANGUAGES):
            with self.subTest(code=code):
                files = trophies.shadps4_language_files(code)
                self.assertEqual(files[-1], "TROP.XML")
                for name in files[:-1]:
                    self.assertRegex(name, r"^TROP_(0\d|[12]\d|30)\.XML$")


class SetTests(unittest.TestCase):
    def test_names_come_from_the_language_file_and_grades_from_tropconf(self) -> None:
        text = trophy_xml(names=NAMES, attributes=False, title="Juego falso")
        conf = trophy_xml(title=None)
        usr = trophy_xml(title=None, unlocked={1: WHEN, 3: LATER, 9: LATER})
        found = trophies.shadps4_set(NPC, text, conf, usr)
        self.assertEqual((found.system, found.npcommid), ("ps4", NPC))
        self.assertEqual(found.title, "Juego falso")
        self.assertEqual(found.detail, "Juego falso detail")
        self.assertEqual(
            found.trophies[:3],
            (
                trophies.Trophy(0, "platinum", False, "All of them", "Win every trophy"),
                trophies.Trophy(1, "bronze", False, "First step", "Do the first thing"),
                trophies.Trophy(2, "silver", True, "Secret ending", "See the secret ending"),
            ),
        )
        self.assertEqual(found.unlocked, {1: WHEN, 3: LATER})  # 9 is not in the list

    def test_without_tropconf_the_language_file_gives_the_grades(self) -> None:
        found = trophies.shadps4_set(NPC, trophy_xml(names=NAMES), None, None)
        self.assertEqual(
            [t.grade for t in found.trophies], ["platinum", "bronze", "silver", "gold"]
        )
        self.assertEqual([t.hidden for t in found.trophies], [False, False, True, True])
        self.assertEqual(found.unlocked, {})

    def test_a_damaged_tropconf_or_unlock_file_does_not_hide_the_set(self) -> None:
        found = trophies.shadps4_set(NPC, trophy_xml(names=NAMES), b"<trophyconf", b"junk")
        self.assertEqual(len(found.trophies), 4)
        self.assertEqual(found.unlocked, {})

    def test_a_damaged_language_file_is_refused(self) -> None:
        with self.assertRaises(trophies.TrophyError):
            trophies.shadps4_set(NPC, b"<trophyconf><trophy", None, None)

    def test_a_list_without_a_title_is_named_by_its_npcommid(self) -> None:
        found = trophies.shadps4_set(NPC, trophy_xml(names=NAMES, title=None), None, None)
        self.assertEqual(found.title, NPC)


class NpbindTests(unittest.TestCase):
    def test_it_reads_each_npcommid(self) -> None:
        self.assertEqual(trophies.parse_npbind(npbind([NPC])), (NPC,))
        self.assertEqual(trophies.parse_npbind(npbind([NPC, OTHER_NPC])), (OTHER_NPC, NPC))

    def test_a_malformed_id_is_left_out(self) -> None:
        self.assertEqual(trophies.parse_npbind(npbind(["npwr9999_00", "NOT AN ID"])), ())

    def test_a_damaged_file_has_none(self) -> None:
        good = npbind([NPC])
        for bad in (b"", good[:0x80], npbind([NPC], magic=0x12345678), good[:0x90]):
            with self.subTest(size=len(bad)):
                self.assertEqual(trophies.parse_npbind(bad), ())


def put_list(root: Path, npc: str, files: dict[str, bytes]) -> Path:
    folder = root / "saves" / "shadps4" / "trophylist" / npc
    (folder / "Xml").mkdir(parents=True, exist_ok=True)
    (folder / "Icons").mkdir(exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return folder


def put_unlocks(root: Path, npc: str, unlocked: dict[int, int | None]) -> Path:
    path = root / "saves" / "shadps4" / "trophy" / f"{npc}.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(trophy_xml(title=None, unlocked=unlocked, npcommid=npc))
    return path


class StoreLanguageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        put_list(
            self.root,
            NPC,
            {
                "Xml/TROPCONF.XML": trophy_xml(title=None),
                "Xml/TROP.XML": trophy_xml(names=NAMES, title="Master"),
                "Xml/TROP_01.XML": trophy_xml(names=NAMES, title="English"),
                "Xml/TROP_20.XML": trophy_xml(names=NAMES, title="Latino"),
            },
        )

    def title(self, language: str | None) -> str:
        store = trophies_store.TrophyStore(self.root, interval=0, language=language)
        return store.sets()[0].title

    def test_the_language_rule_picks_the_first_file_there(self) -> None:
        self.assertEqual(self.title(None), "English")
        self.assertEqual(self.title("es"), "Latino")  # no TROP_03.XML
        self.assertEqual(self.title("de"), "Master")

    def test_a_damaged_language_file_gives_way_to_the_next(self) -> None:
        folder = self.root / "saves" / "shadps4" / "trophylist" / NPC / "Xml"
        (folder / "TROP_01.XML").write_bytes(b"<trophyconf><trophy")
        self.assertEqual(self.title(None), "Master")

    def test_a_language_file_that_arrives_later_is_read(self) -> None:
        store = trophies_store.TrophyStore(self.root, interval=0, language="de")
        self.assertEqual(store.sets()[0].title, "Master")
        folder = self.root / "saves" / "shadps4" / "trophylist" / NPC / "Xml"
        (folder / "TROP_04.XML").write_bytes(trophy_xml(names=NAMES, title="Deutsch"))
        self.assertEqual(store.sets()[0].title, "Deutsch")


class LinkTests(unittest.TestCase):
    def test_a_set_links_only_to_the_games_of_its_system(self) -> None:
        linked = trophies.links(
            [("ps3", "a", "PS3 Game", (NPC,)), ("ps4", "b", "PS4 Game", (NPC,))]
        )
        listed = trophies.parse_tropconf(trophy_xml(names=NAMES)).trophies
        ps4 = trophies.TrophySet("ps4", NPC, "Same id", "", listed, {})
        ps3 = dataclasses.replace(ps4, system="ps3")
        found = trophies.summary_response([ps3, ps4], linked)
        self.assertEqual(
            {s["system"]: [g["id"] for g in s["games"]] for s in found["sets"]},
            {"ps3": ["a"], "ps4": ["b"]},
        )


class ApiTests(ServeCase):
    def setUp(self) -> None:
        super().setUp()
        write_catalog(self.root, games())
        sce_sys = self.library / PS4_GAME.primary / "sce_sys"
        sce_sys.mkdir(parents=True)
        (sce_sys / "npbind.dat").write_bytes(npbind([NPC]))
        self.folder = put_list(
            self.root,
            NPC,
            {
                "Xml/TROPCONF.XML": trophy_xml(title=None),
                "Xml/TROP.XML": trophy_xml(names=NAMES),
                "Icons/ICON0.PNG": PNG,
                "Icons/TROP001.PNG": PNG,
                "Icons/TROP002.PNG": PNG,
            },
        )
        self.unlocks = put_unlocks(self.root, NPC, {1: WHEN})
        put_list(
            self.root,
            OTHER_NPC,
            {"Xml/TROP.XML": trophy_xml(names=NAMES, title="Unlinked PS4", npcommid=OTHER_NPC)},
        )
        self.app.files.invalidate()

    def listing(self) -> list[tuple[str, int, int]]:
        found = []
        for path in sorted((self.root / "saves").rglob("*")):
            st = path.lstat()
            found.append((path.relative_to(self.root).as_posix(), st.st_size, st.st_mtime_ns))
        return found

    def test_the_ps4_sets_and_their_games(self) -> None:
        found = self.get("/api/v1/trophies").json
        self.assertEqual([s["npcommid"] for s in found["sets"]], [NPC, OTHER_NPC])
        first = found["sets"][0]
        self.assertEqual(first["system"], "ps4")
        self.assertEqual(first["title"], "Fake PS4 Game")
        self.assertEqual((first["count"], first["earned"], first["last"]), (4, 1, WHEN))
        self.assertEqual(
            first["games"], [{"id": PS4_GAME.id, "system": "ps4", "title": PS4_GAME.title}]
        )
        self.assertEqual(found["sets"][1]["games"], [])
        self.assertEqual(found["sets"][1]["earned"], 0)  # a list with no unlock file

    def test_a_ps3_set_with_the_same_npcommid_keeps_its_own_games(self) -> None:
        ps3_game = game("ps3", "roms/ps3/Fake.dec.iso", "Fake PS3", 50_000)
        write_catalog(self.root, [*games(), ("ps3", ps3_game)])
        disc = self.library / ps3_game.primary
        disc.parent.mkdir(parents=True, exist_ok=True)
        disc.write_bytes(ps3_iso("BLES99999", "Fake", trophies=[NPC]))
        rpcs3 = self.root / "saves" / "rpcs3" / "trophy" / NPC
        rpcs3.mkdir(parents=True)
        (rpcs3 / "TROPCONF.SFM").write_bytes(tropconf(ROWS))
        (rpcs3 / "TROPUSR.DAT").write_bytes(tropusr(len(ROWS), {}))
        self.app.files.invalidate()
        found = self.get("/api/v1/trophies").json["sets"]
        sets = {(s["system"], s["npcommid"]): s["games"] for s in found}
        self.assertEqual([g["id"] for g in sets[("ps4", NPC)]], [PS4_GAME.id])
        self.assertEqual([g["id"] for g in sets[("ps3", NPC)]], [ps3_game.id])
        detail = self.get(f"/api/v1/trophies/ps4/{NPC}").json
        self.assertEqual([g["id"] for g in detail["games"]], [PS4_GAME.id])
        in_game = self.get(f"/api/v1/games/{PS4_GAME.id}").json["trophies"]
        self.assertEqual([g["id"] for g in in_game[0]["games"]], [PS4_GAME.id])

    def test_one_set_in_full(self) -> None:
        found = self.get(f"/api/v1/trophies/ps4/{NPC}").json
        self.assertEqual(len(found["list"]), 4)
        self.assertEqual((found["list"][1]["unlocked"], found["list"][1]["time"]), (True, WHEN))
        self.assertEqual(found["list"][1]["name"], "First step")
        self.assertIsNone(found["list"][2]["name"])  # hidden, still locked

    def test_the_game_answer_lists_the_sets_of_its_npbind(self) -> None:
        found = self.get(f"/api/v1/games/{PS4_GAME.id}").json["trophies"]
        self.assertEqual([s["npcommid"] for s in found], [NPC])
        self.assertEqual(found[0]["system"], "ps4")
        self.assertEqual(len(found[0]["list"]), 4)

    def test_an_unlock_file_without_a_list_shows_no_set(self) -> None:
        put_unlocks(self.root, "NPWR99997_00", {0: WHEN})
        found = self.get("/api/v1/trophies").json
        self.assertNotIn("NPWR99997_00", [s["npcommid"] for s in found["sets"]])

    def test_a_damaged_list_leaves_only_that_set_out(self) -> None:
        (self.folder / "Xml" / "TROP.XML").write_bytes(b"<trophyconf><trophy")
        found = self.get("/api/v1/trophies").json
        self.assertEqual([s["npcommid"] for s in found["sets"]], [OTHER_NPC])
        self.assertEqual(self.get(f"/api/v1/trophies/ps4/{NPC}").status, 404)

    def test_a_new_unlock_shows_on_the_next_request(self) -> None:
        put_unlocks(self.root, NPC, {1: WHEN, 0: LATER})
        os.utime(self.unlocks, ns=(1, 2))
        found = self.get(f"/api/v1/trophies/ps4/{NPC}").json
        self.assertEqual((found["earned"], found["last"]), (2, LATER))

    def test_icons_are_served_read_only(self) -> None:
        reply = self.get(f"/api/v1/trophies/ps4/{NPC}/icon")
        self.assertEqual((reply.status, reply.body), (200, PNG))
        self.assertEqual(reply.headers["Content-Type"], "image/png")
        self.assertEqual(self.get(f"/api/v1/trophies/ps4/{NPC}/icons/1").body, PNG)

    def test_an_icon_that_must_not_show_is_404(self) -> None:
        (self.folder / "Icons" / "TROP003.PNG").symlink_to(self.secret)
        (self.folder / "Icons" / "TROP000.PNG").write_bytes(b"not a png")
        for path in (
            f"/api/v1/trophies/ps4/{NPC}/icons/2",  # hidden and still locked
            f"/api/v1/trophies/ps4/{NPC}/icons/3",  # a link
            f"/api/v1/trophies/ps4/{NPC}/icons/0",  # not a PNG
            f"/api/v1/trophies/ps4/{OTHER_NPC}/icon",  # no file
            f"/api/v1/trophies/ps4/{NPC.lower()}/icon",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status, 404)

    def test_a_linked_list_or_unlock_folder_is_not_read(self) -> None:
        elsewhere = self.tmp / "elsewhere"
        (elsewhere / "Xml").mkdir(parents=True)
        (elsewhere / "Xml" / "TROP.XML").write_bytes(trophy_xml(names=NAMES))
        (self.folder.parent / "NPWR99996_00").symlink_to(elsewhere)
        self.unlocks.unlink()
        self.unlocks.symlink_to(self.tmp / "x.xml")
        (self.tmp / "x.xml").write_bytes(trophy_xml(title=None, unlocked={0: WHEN}))
        found = self.get("/api/v1/trophies").json
        self.assertNotIn("NPWR99996_00", [s["npcommid"] for s in found["sets"]])
        self.assertEqual(found["sets"][0]["earned"], 0)

    def test_reading_trophies_writes_nothing(self) -> None:
        before = self.listing()
        self.get("/api/v1/trophies")
        self.get(f"/api/v1/trophies/ps4/{NPC}")
        self.get(f"/api/v1/trophies/ps4/{NPC}/icon")
        self.get(f"/api/v1/games/{PS4_GAME.id}")
        self.assertEqual(self.listing(), before)

    def test_the_server_reads_the_names_in_the_scrape_language(self) -> None:
        (self.folder / "Xml" / "TROP_03.XML").write_bytes(trophy_xml(names=NAMES, title="Falso"))
        self.cfg = dataclasses.replace(
            self.cfg, inbox=dataclasses.replace(self.cfg.inbox, scrape_language="es")
        )
        self.start(files=None)  # the App builds its own HubFiles from the configuration
        found = self.get(f"/api/v1/trophies/ps4/{NPC}").json
        self.assertEqual(found["title"], "Falso")


if __name__ == "__main__":
    unittest.main()
