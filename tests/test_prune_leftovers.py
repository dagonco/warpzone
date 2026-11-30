"""Emulator data of games the hub deleted on purpose: the pure decisions of `prune_leftovers`,
and prune removing them on a fake console."""

import dataclasses
import io
import os
import tempfile
import unittest
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from console_iso_support import ps3_iso
from support import FakeProc, device_probes
from test_prune import hub_copy, ignored_info
from test_prune_trashed import (
    TrashedDevice,
    deleted_file,
    deleted_hub,
    record_entry,
    trashed_info,
)
from warpzone import procs
from warpzone import prune_leftovers as pl
from warpzone.profiles import Leftovers, ProfileError, load_profile, parse_profile
from warpzone.prune_leftovers import DIR, FILE, LINK, Listing

RULE = load_profile("steamos-emudeck").leftovers["rpcs3"]
HOME = "/home/user"  # a fake home folder: the decisions never touch the disk
ROOT = f"{HOME}/Emulation"
GAME = "roms/ps3/Example Game (Europe).dec.iso"
OTHER_GAME = "roms/ps3/Other Game (USA).dec.iso"
ID = "BLES00001"
OTHER_ID = "BCUS00002"
CACHE = f"{HOME}/.cache/rpcs3/cache"
GAMEDATA = f"{ROOT}/storage/rpcs3/dev_hdd0/game"
LOCKS = f"{GAMEDATA}/\uff04locks"
SAVEDATA = f"{ROOT}/storage/rpcs3/dev_hdd0/home/00000001/savedata"
TROPHY = f"{ROOT}/storage/rpcs3/dev_hdd0/home/00000001/trophy"


def deleted_info() -> dict[str, Any]:
    """db/file of a game the hub deleted: `global` deleted, neither ignored nor invalid."""
    return {
        "global": {"deleted": True, "ignored": False, "invalid": False, "size": 0},
        "local": {"deleted": True},
    }


def live_info() -> dict[str, Any]:
    """db/file of a game the console turned off while the hub still has it."""
    return {
        "global": {"deleted": False, "size": 5, "type": "FILE_INFO_TYPE_FILE"},
        "local": {"ignored": True},
    }


def listings() -> dict[str, Listing]:
    """The three bases RPCS3 declares, each holding the deleted game's item and other games'."""
    return {
        CACHE: Listing(True, {ID: DIR, OTHER_ID: DIR, "BLES00071": DIR}),
        GAMEDATA: Listing(True, {ID: DIR, OTHER_ID: DIR, "\uff04locks": DIR}),
        LOCKS: Listing(
            True,
            {f"{ID}_v01.00": FILE, f"{OTHER_ID}_v01.00": FILE, "BLES00071_v": FILE},
        ),
    }


def decide(
    rule: Leftovers = RULE,
    *,
    record: Collection[str] = (GAME,),
    hub: Mapping[str, Any] | None = None,
    held: Collection[str] = (),
    index: Mapping[str, str] | None = None,
    roots: Collection[str] = (ROOT,),
    found: Mapping[str, Listing] | None = None,
    protected: Collection[str] = (SAVEDATA, TROPHY),
    inspected: Mapping[str, Collection[str]] | None = None,
    present: Collection[str] | None = frozenset(),
) -> pl.Plan:
    return pl.plan(
        rule,
        record=record,
        hub={GAME: deleted_info(), OTHER_GAME: live_info()} if hub is None else hub,
        held=held,
        index=(
            {ID: f"{ROOT}/{GAME}", OTHER_ID: f"{ROOT}/{OTHER_GAME}"} if index is None else index
        ),
        roots=roots,
        home=HOME,
        listings=listings() if found is None else found,
        protected=protected,
        inspected={ROOT: {"roms/ps3/Kept Game.iso"}} if inspected is None else inspected,
        present=present,
    )


def paths(result: pl.Plan) -> list[str]:
    return sorted(item.path for item in result.items)


THREE = sorted([f"{CACHE}/{ID}", f"{GAMEDATA}/{ID}", f"{LOCKS}/{ID}_v01.00"])


class PlanTests(unittest.TestCase):
    def test_a_deleted_ps3_game_yields_its_cache_its_data_and_its_marker(self) -> None:
        result = decide()
        self.assertEqual(paths(result), THREE)
        self.assertEqual({i.id for i in result.items}, {ID})
        self.assertEqual({i.game for i in result.items}, {GAME})
        self.assertEqual({i.emulator for i in result.items}, {"rpcs3"})
        self.assertEqual(result.kept, [])

    def test_a_game_only_removed_from_a_whitelist_yields_nothing(self) -> None:
        # Not in the record, and the hub still has it.
        self.assertEqual(decide(record=(), hub={GAME: live_info()}).items, [])
        # Not in the record even though the hub deleted it (by hand, not from the UI).
        self.assertEqual(decide(record=()).items, [])

    def test_a_recorded_game_the_hub_has_again_yields_nothing(self) -> None:
        self.assertEqual(decide(hub={GAME: live_info()}).items, [])
        for flag in ("ignored", "invalid"):
            with self.subTest(flag):
                info = deleted_info()
                info["global"][flag] = True
                self.assertEqual(decide(hub={GAME: info}).items, [])
        self.assertEqual(decide(hub={GAME: None}).items, [])
        self.assertEqual(decide(hub={}).items, [])

    def test_a_game_the_console_still_holds_yields_nothing(self) -> None:
        self.assertEqual(decide(held={GAME}).items, [])

    def test_saves_and_trophies_never_appear(self) -> None:
        reckless = dataclasses.replace(
            RULE,
            paths=(
                *RULE.paths,
                "~/Emulation/storage/rpcs3/dev_hdd0/home/00000001/savedata/{id}*",
                "~/Emulation/storage/rpcs3/dev_hdd0/home/{id}",
            ),
        )
        found = listings()
        found[SAVEDATA] = Listing(True, {f"{ID}-SAVE": DIR, ID: DIR})
        # A folder named like the id that holds the save folders.
        found[f"{ROOT}/storage/rpcs3/dev_hdd0/home"] = Listing(True, {ID: DIR})
        evil_protected = (SAVEDATA, TROPHY, f"{ROOT}/storage/rpcs3/dev_hdd0/home/{ID}/x")
        result = decide(reckless, found=found, protected=evil_protected)
        self.assertEqual(paths(result), THREE)
        kept = dict(result.kept)
        self.assertIn(f"{SAVEDATA}/{ID}-SAVE", kept)
        self.assertIn(f"{SAVEDATA}/{ID}", kept)
        self.assertIn(f"{ROOT}/storage/rpcs3/dev_hdd0/home/{ID}", kept)
        for item in result.items:
            for folder in (SAVEDATA, TROPHY):
                self.assertFalse(item.path.startswith(folder))

    def test_a_template_that_is_a_save_folder_itself_is_kept(self) -> None:
        rule = dataclasses.replace(
            RULE, paths=("~/Emulation/storage/rpcs3/dev_hdd0/home/00000001/{id}",)
        )
        found = {f"{ROOT}/storage/rpcs3/dev_hdd0/home/00000001": Listing(True, {ID: DIR})}
        result = decide(
            rule, found=found, protected=(f"{ROOT}/storage/rpcs3/dev_hdd0/home/00000001/{ID}",)
        )
        self.assertEqual(result.items, [])
        self.assertEqual(len(result.kept), 1)

    def test_a_bad_id_yields_nothing(self) -> None:
        for bad in (
            "BLES0001",
            "bles00001",
            "BLES000011",
            "BLES-00001",
            " BLES00001",
            "BLES0000\u0661",
        ):
            with self.subTest(bad):
                result = decide(index={bad: f"{ROOT}/{GAME}"})
                self.assertEqual(result.items, [])

    def test_an_id_that_could_reach_another_folder_yields_nothing_whatever_match_says(self) -> None:
        loose = dataclasses.replace(RULE, match=".+")
        for bad in (
            "..",
            "../BLES00001",
            "BLES00001/..",
            "BLES*",
            "BLES?0001",
            "[B]LES00001",
            "a.b",
        ):
            with self.subTest(bad):
                found = listings()
                found[CACHE] = Listing(True, {bad: DIR, "x": DIR, ID: DIR})
                result = decide(loose, index={bad: f"{ROOT}/{GAME}"}, found=found)
                self.assertEqual(result.items, [])

    def test_a_game_the_index_does_not_list_yields_nothing(self) -> None:
        self.assertEqual(decide(index={OTHER_ID: f"{ROOT}/{OTHER_GAME}"}).items, [])
        self.assertEqual(decide(index={}).items, [])

    def test_a_path_the_index_lists_under_two_ids_yields_nothing(self) -> None:
        index = {ID: f"{ROOT}/{GAME}", "BLES00003": f"{ROOT}/{GAME}"}
        self.assertEqual(decide(index=index).items, [])

    def test_the_index_path_is_compared_normalised_and_with_the_resolved_root(self) -> None:
        self.assertEqual(paths(decide(index={ID: f"{ROOT}//{GAME}"})), THREE)
        resolved = "/var/home/user/Emulation"
        index = {ID: f"{resolved}/{GAME}"}
        self.assertEqual(decide(index=index).items, [])
        self.assertEqual(paths(decide(index=index, roots=(ROOT, resolved))), THREE)

    def test_games_outside_the_declared_patterns_yield_nothing(self) -> None:
        for game in ("roms/ps3/sub/Example.iso", "roms/ps2/Example.iso", "roms/ps3/Example.pkg"):
            with self.subTest(game):
                result = decide(
                    record=(game,), hub={game: deleted_info()}, index={ID: f"{ROOT}/{game}"}
                )
                self.assertEqual(result.items, [])

    def test_a_link_is_kept_and_listed(self) -> None:
        found = listings()
        found[CACHE] = Listing(True, {ID: LINK})
        result = decide(found=found)
        self.assertNotIn(f"{CACHE}/{ID}", paths(result))
        self.assertIn(f"{CACHE}/{ID}", dict(result.kept))

    def test_something_that_is_neither_a_folder_nor_a_file_is_kept(self) -> None:
        found = listings()
        found[CACHE] = Listing(True, {ID: pl.OTHER})
        self.assertIn(f"{CACHE}/{ID}", dict(decide(found=found).kept))

    def test_a_base_reached_through_a_link_is_kept_whole(self) -> None:
        found = listings()
        found[GAMEDATA] = Listing(False, {ID: DIR})
        result = decide(found=found)
        self.assertNotIn(f"{GAMEDATA}/{ID}", paths(result))
        self.assertIn(f"{GAMEDATA}/{ID}", dict(result.kept))

    def test_a_missing_base_gives_nothing_for_it(self) -> None:
        found = listings()
        del found[CACHE]
        self.assertEqual(len(decide(found=found).items), 2)

    def test_inside_the_library_only_what_syncthing_does_not_track(self) -> None:
        tracked = {"roms/ps3/Kept Game.iso", f"storage/rpcs3/dev_hdd0/game/{ID}/USRDIR/x.bin"}
        result = decide(inspected={ROOT: tracked})
        self.assertNotIn(f"{GAMEDATA}/{ID}", paths(result))
        self.assertIn(f"{GAMEDATA}/{ID}", dict(result.kept))
        self.assertIn(f"{CACHE}/{ID}", paths(result))
        # A name that only starts like the item is not inside it.
        result = decide(inspected={ROOT: {f"storage/rpcs3/dev_hdd0/game/{ID}x/y"}})
        self.assertEqual(paths(result), THREE)

    def test_a_whitelisted_folder_that_was_not_inspected_is_protected(self) -> None:
        result = decide(inspected={}, protected=(SAVEDATA, TROPHY, ROOT))
        self.assertEqual(paths(result), [f"{CACHE}/{ID}"])

    def test_an_item_that_holds_a_whitelisted_root_is_kept(self) -> None:
        rule = dataclasses.replace(RULE, paths=("~/a/b/{id}",))
        found = {f"{HOME}/a/b": Listing(True, {ID: DIR})}
        result = decide(rule, found=found, inspected={f"{HOME}/a/b/{ID}/lib": set()})
        self.assertEqual(result.items, [])

    def test_an_item_matched_by_two_templates_is_listed_once(self) -> None:
        rule = dataclasses.replace(RULE, paths=(*RULE.paths, "~/.cache/rpcs3/cache/{id}*"))
        self.assertEqual(paths(decide(rule)), THREE)

    def test_two_deleted_games(self) -> None:
        record = (GAME, OTHER_GAME)
        hub = {GAME: deleted_info(), OTHER_GAME: deleted_info()}
        result = decide(record=record, hub=hub)
        self.assertEqual(len(result.items), 6)
        self.assertEqual({i.game for i in result.items}, {GAME, OTHER_GAME})


class PresentIdTests(unittest.TestCase):
    def test_an_id_a_game_the_console_still_holds_carries_is_kept(self) -> None:
        result = decide(present={ID, "BLES09999"})
        self.assertEqual(result.items, [])
        self.assertEqual(sorted(dict(result.kept)), THREE)
        self.assertEqual(set(dict(result.kept).values()), {pl.HELD_ID})

    def test_other_ids_held_do_not_matter(self) -> None:
        self.assertEqual(paths(decide(present={OTHER_ID})), THREE)

    def test_a_present_game_that_cannot_be_read_keeps_every_id(self) -> None:
        result = decide(present=None)
        self.assertEqual(result.items, [])
        self.assertEqual(set(dict(result.kept).values()), {pl.UNKNOWN_HELD})

    def test_a_declaration_without_a_reader_does_not_look(self) -> None:
        rule = dataclasses.replace(RULE, held_id=None)
        self.assertEqual(paths(decide(rule, present=None)), THREE)

    def test_the_ps3_reader(self) -> None:
        self.assertEqual(pl.read_held_id("ps3-param-sfo", _bytes(ps3_iso(ID))), ID)
        self.assertIsNone(pl.read_held_id("ps3-param-sfo", _bytes(b"12345")))
        self.assertIsNone(pl.read_held_id("ps3-param-sfo", _bytes(ps3_iso(ID, sfb=False))))
        self.assertIsNone(pl.read_held_id("unknown", _bytes(ps3_iso(ID))))


def _bytes(data: bytes) -> io.BytesIO:
    return io.BytesIO(data)


class ProcessExeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = FakeProc(Path(tmp.name) / "proc")

    def running(self, **kw: Any) -> bool:
        return procs.running(["rpcs3"], proc=self.proc.path, self_pid=1, parent_pid=1, **kw)

    def test_the_executable_of_an_appimage_child_counts(self) -> None:
        self.proc.add(77, "AppRun.wrapped")
        os.symlink("/tmp/.mount_ab12/usr/bin/rpcs3", self.proc.path / "77" / "exe")
        self.assertTrue(self.running(exe=True))
        self.assertFalse(self.running())  # only when asked: other callers keep their rule

    def test_a_deleted_executable_still_counts(self) -> None:
        self.proc.add(78, "AppRun.wrapped")
        os.symlink("/tmp/.mount_ab12/usr/bin/rpcs3 (deleted)", self.proc.path / "78" / "exe")
        self.assertTrue(self.running(exe=True))

    def test_another_executable_or_none_does_not(self) -> None:
        self.proc.add(79, "AppRun.wrapped")
        os.symlink("/tmp/.mount_ab12/usr/bin/rpcs3-helper", self.proc.path / "79" / "exe")
        self.proc.add(80, "other")
        self.assertFalse(self.running(exe=True))


class GoneTests(unittest.TestCase):
    def test_gone_needs_the_record_the_hub_and_no_copy(self) -> None:
        hub = {GAME: deleted_info(), OTHER_GAME: live_info()}
        self.assertEqual(pl.gone(RULE, [GAME, OTHER_GAME], hub, ()), [GAME])
        self.assertEqual(pl.gone(RULE, [GAME], hub, {GAME}), [])
        self.assertEqual(pl.gone(RULE, [], hub, ()), [])

    def test_hub_deleted(self) -> None:
        self.assertTrue(pl.hub_deleted(deleted_info()))
        self.assertFalse(pl.hub_deleted(live_info()))
        self.assertFalse(pl.hub_deleted(None))
        self.assertFalse(pl.hub_deleted({"local": {"deleted": True}}))

    def test_game_patterns_match_segment_by_segment(self) -> None:
        self.assertTrue(pl.game_matches(["roms/ps3/*.iso"], "roms/ps3/A [b] (c).dec.iso"))
        self.assertFalse(pl.game_matches(["roms/ps3/*.iso"], "roms/ps3/a/b.iso"))
        self.assertFalse(pl.game_matches(["roms/ps3/*.iso"], "roms/ps3/b.ISO"))
        self.assertFalse(pl.game_matches(["roms/ps3/*.iso"], "roms/ps3.iso"))


class IndexTests(unittest.TestCase):
    def parse(self, text: str) -> dict[str, str]:
        return pl.parse_index(text, "yaml-flat")

    def test_rpcs3_games_yml(self) -> None:
        text = (
            f"{ID}: /home/user/Emulation/roms/ps3/Example Game (Europe) (En,Fr).dec.iso\n"
            "NPEB00002: /home/user/Emulation/storage/rpcs3/dev_hdd0/game/NPEB00002/\n"
        )
        self.assertEqual(
            self.parse(text),
            {
                ID: "/home/user/Emulation/roms/ps3/Example Game (Europe) (En,Fr).dec.iso",
                "NPEB00002": "/home/user/Emulation/storage/rpcs3/dev_hdd0/game/NPEB00002/",
            },
        )

    def test_quoted_values(self) -> None:
        text = "A0001: \"/x/it's \\\"q\\\" \\u00e9\\x41\\\\.iso\"\nA0002: '/x/it''s: here.iso'\n"
        self.assertEqual(
            self.parse(text), {"A0001": '/x/it\'s "q" \u00e9A\\.iso', "A0002": "/x/it's: here.iso"}
        )

    def test_doubtful_entries_are_left_out(self) -> None:
        text = (
            "---\n"
            "# a comment\n"
            "DUP00001: /a.iso\n"
            "DUP00001: /b.iso\n"
            "MULTI0001: /c\n"
            "  continued.iso\n"
            "NEST00001:\n"
            "  - /d.iso\n"
            'BAD00001: "/e\\q.iso"\n'
            'OPEN00001: "/f.iso\n'
            "HASH00001: /g.iso # note\n"
            "FLOW00001: [/h.iso]\n"
            "OK0000001: /i.iso\n"
        )
        self.assertEqual(self.parse(text), {"OK0000001": "/i.iso"})

    def test_an_unknown_format_reads_nothing(self) -> None:
        self.assertEqual(pl.parse_index(f"{ID}: /a.iso\n", "json"), {})

    def test_ids_for(self) -> None:
        index = {ID: f"{ROOT}/{GAME}", OTHER_ID: f"{ROOT}/{OTHER_GAME}"}
        self.assertEqual(pl.ids_for(index, GAME, [ROOT], RULE.match), [ID])
        self.assertEqual(pl.ids_for(index, "roms/ps3/none.iso", [ROOT], RULE.match), [])


class BasesTests(unittest.TestCase):
    def test_the_bases_of_rpcs3(self) -> None:
        self.assertEqual(pl.bases(RULE, HOME), [CACHE, GAMEDATA, LOCKS])


def profile_with(**table: Any) -> dict[str, Any]:
    entry = {
        "games": ["roms/ps3/*.iso"],
        "index": "~/.config/rpcs3/games.yml",
        "index_format": "yaml-flat",
        "match": "[A-Z]{4}\\d{5}",
        "process": ["rpcs3"],
        "paths": ["~/.cache/rpcs3/cache/{id}"],
    }
    entry.update(table)
    return {"name": "x", "leftovers": {"rpcs3": {k: v for k, v in entry.items() if v is not None}}}


class ProfileTests(unittest.TestCase):
    def test_the_shipped_declaration(self) -> None:
        self.assertEqual(RULE.games, ("roms/ps3/*.iso",))
        self.assertEqual(RULE.index, "~/.config/rpcs3/games.yml")
        self.assertEqual(
            RULE.paths,
            (
                "~/.cache/rpcs3/cache/{id}",
                "~/Emulation/storage/rpcs3/dev_hdd0/game/{id}",
                "~/Emulation/storage/rpcs3/dev_hdd0/game/\uff04locks/{id}_v*",
            ),
        )

    def test_a_valid_table(self) -> None:
        self.assertIn("rpcs3", parse_profile(profile_with(), "t").leftovers)

    def test_templates_the_id_is_cleanly_separated_in(self) -> None:
        for path in (
            "~/a/b/{id}",
            "~/a/b/{id}_v*",
            "~/a/b/{id}.bin",
            "~/a/b/{id}-x?",
            "~/a/b/c_{id}",
            "~/a/b/c.{id}.d",
            "~/a/b/\uff04{id}",
        ):
            with self.subTest(path):
                parse_profile(profile_with(paths=[path]), "t")

    def test_the_reader_of_held_ids_is_optional(self) -> None:
        rule = parse_profile(profile_with(held_id=None), "t").leftovers["rpcs3"]
        self.assertIsNone(rule.held_id)
        rule = parse_profile(profile_with(held_id="ps3-param-sfo"), "t").leftovers["rpcs3"]
        self.assertEqual(rule.held_id, "ps3-param-sfo")
        self.assertEqual(RULE.held_id, "ps3-param-sfo")

    def test_refusals(self) -> None:
        bad: list[dict[str, Any]] = [
            {"extra": 1},
            {"games": None},
            {"games": ["/roms/ps3/*.iso"]},
            {"games": ["roms/../x"]},
            {"index": "games.yml"},
            {"index": "~/{id}.yml"},
            {"index_format": "yaml"},
            {"index_format": None},
            {"match": "("},
            {"match": None},
            {"process": []},
            {"paths": []},
            {"paths": ["relative/{id}"]},
            {"paths": ["~/a/b/c"]},
            {"paths": ["~/a/{id}/c"]},
            {"paths": ["~/a/b/{id}{id}"]},
            {"paths": ["~/a/b/{id}{x}"]},
            {"paths": ["~/a/b/[{id}]"]},
            {"paths": ["~/a/*/{id}"]},
            {"paths": ["~/a/../b/{id}"]},
            {"paths": ["~/a//b/{id}"]},
            {"paths": ["~/a/{id}"]},
            {"paths": ["/a/{id}"]},
            {"paths": ["~/a/b/{id}/"]},
            {"paths": ["~/a/b/{id}*"]},
            {"paths": ["~/a/b/*{id}"]},
            {"paths": ["~/a/b/{id}?"]},
            {"paths": ["~/a/b/c{id}"]},
            {"paths": ["~/a/b/{id}c"]},
            {"paths": ["~/a/b/{id}1"]},
            {"paths": ["~/a/b/*_{id}"]},
            {"paths": ["~/a/b/x?{id}"]},
            {"held_id": "nope"},
        ]
        for change in bad:
            with self.subTest(change), self.assertRaises(ProfileError):
                parse_profile(profile_with(**change), "t")
        with self.assertRaises(ProfileError):
            parse_profile({"name": "x", "leftovers": {"Bad Name": {}}}, "t")
        with self.assertRaises(ProfileError):
            parse_profile({"name": "x", "leftovers": []}, "t")


# --------------------------------------------------------------------------- on a console


class LeftoverDevice(TrashedDevice):
    """A console with RPCS3's data for the deleted game and for another game it still has."""

    def __init__(self, test: unittest.TestCase) -> None:
        super().__init__(test)
        self.proc = FakeProc(self.home / "proc")
        self.cache = self.home / ".cache/rpcs3/cache"
        self.gamedata = self.root / "storage/rpcs3/dev_hdd0/game"
        self.locks = self.gamedata / "\uff04locks"
        self.savedata = self.root / "storage/rpcs3/dev_hdd0/home/00000001/savedata"
        self.fake.folders["wz-save-rpcs3-saves"] = {
            "id": "wz-save-rpcs3-saves",
            "path": str(self.savedata),
            "type": "sendreceive",
            "paused": False,
        }
        for serial in (ID, OTHER_ID):
            self.write(self.cache / serial / "ppu-x" / "a.obj", 100)
            self.write(self.gamedata / serial / "USRDIR" / "EBOOT.BIN", 1000)
            self.write(self.gamedata / serial / "PARAM.SFO", 10)
            self.write(self.locks / f"{serial}_v01.00", 0)
            self.write(self.savedata / f"{serial}-SAVE00" / "SYS.DAT", 7)
        self.index({ID: self.root / GAME, OTHER_ID: self.root / OTHER_GAME})

    @staticmethod
    def write(path: Path, size: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)

    def index(self, entries: Mapping[str, Path | str]) -> None:
        index = self.home / ".config/rpcs3/games.yml"
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text("".join(f"{k}: {v}\n" for k, v in entries.items()))

    def turned_off_game(self) -> Path:
        """The deleted game, still on the console because it was turned off first."""
        path = self.put(GAME, "12345", info=trashed_info())
        self.put_record([record_entry([deleted_file(GAME)])])
        return path

    def synced_deletion(self) -> None:
        """The deleted game, already gone from the console: it was whitelisted there."""
        self.fake.file_info[("wz-library", GAME)] = {
            "global": deleted_hub(),
            "local": {"deleted": True, "ignored": False},
        }
        self.put_record([record_entry([deleted_file(GAME)])])

    def items(self) -> list[Path]:
        return [self.cache / ID, self.gamedata / ID, self.locks / f"{ID}_v01.00"]

    def others(self) -> list[Path]:
        return [
            self.cache / OTHER_ID,
            self.gamedata / OTHER_ID,
            self.locks / f"{OTHER_ID}_v01.00",
            self.savedata / f"{ID}-SAVE00" / "SYS.DAT",
            self.savedata / f"{OTHER_ID}-SAVE00" / "SYS.DAT",
        ]

    def prune(self, **kw: Any) -> int:
        kw.setdefault("probes", device_probes(self.proc.path))
        return super().prune(**kw)


class LeftoverDeviceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dev = LeftoverDevice(self)

    def out(self) -> str:
        return "\n".join(self.dev.lines)

    def assert_untouched(self) -> None:
        for path in self.dev.items() + self.dev.others():
            self.assertTrue(path.exists(), path)

    def test_a_report_lists_them_with_their_sizes_and_deletes_nothing(self) -> None:
        self.dev.turned_off_game()
        self.assertEqual(self.dev.prune(), 0)
        self.assert_untouched()
        out = self.out()
        self.assertIn("rpcs3: 3 item(s) of 1 game(s) the hub deleted on purpose, 1.1 KiB", out)
        self.assertIn(f"  ~/.cache/rpcs3/cache/{ID} (100 B)", out)
        self.assertIn(f"  ~/Emulation/storage/rpcs3/dev_hdd0/game/{ID} (1010 B)", out)
        self.assertIn(
            f"  ~/Emulation/storage/rpcs3/dev_hdd0/game/\uff04locks/{ID}_v01.00 (0 B)", out
        )
        self.assertIn("report only", out)

    def test_apply_deletes_the_game_then_its_emulator_data_and_nothing_else(self) -> None:
        game = self.dev.turned_off_game()
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertFalse(game.exists())
        for path in self.dev.items():
            self.assertFalse(path.exists(), path)
        for path in self.dev.others():
            self.assertTrue(path.exists(), path)
        self.assertTrue(self.dev.locks.is_dir())
        self.assertIn("rpcs3: deleted 3 item(s), 1.1 KiB", self.out())
        # Once gone, the next run finds nothing.
        self.dev.lines.clear()
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertNotIn("rpcs3", self.out())

    def test_a_game_syncthing_already_deleted_on_the_console(self) -> None:
        self.dev.synced_deletion()
        self.assertEqual(self.dev.prune(apply=True), 0)
        for path in self.dev.items():
            self.assertFalse(path.exists(), path)
        for path in self.dev.others():
            self.assertTrue(path.exists(), path)
        self.assertNotIn("wz-library: deleted", self.out())

    def test_a_game_only_removed_from_the_whitelist_keeps_its_emulator_data(self) -> None:
        game = self.dev.put(GAME, "12345", info=ignored_info(hub_copy()))
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertFalse(game.exists())
        self.assert_untouched()
        self.assertNotIn("rpcs3", self.out())

    def test_a_copy_that_is_kept_keeps_its_emulator_data(self) -> None:
        self.dev.put(GAME, "12345", info=trashed_info())
        self.dev.put_record([record_entry([deleted_file(GAME, sha1="0" * 40)])])
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertTrue((self.dev.root / GAME).exists())
        self.assert_untouched()

    def test_nothing_while_the_emulator_runs(self) -> None:
        self.dev.synced_deletion()
        self.dev.proc.add(4242, "rpcs3")
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assert_untouched()
        self.assertIn("rpcs3: running", self.out())

    def test_nothing_without_proc(self) -> None:
        self.dev.synced_deletion()
        self.assertEqual(
            self.dev.prune(apply=True, probes=device_probes(self.dev.home / "none")), 0
        )
        self.assert_untouched()
        self.assertTrue(any("no /proc" in w for w in self.dev.warnings))

    def test_an_unattended_run_names_nothing(self) -> None:
        self.dev.synced_deletion()
        self.assertEqual(self.dev.prune(apply=True, unattended=True), 0)
        self.assertIn("rpcs3: 3 item(s) of 1 game(s)", self.out())
        self.assertNotIn(ID, self.out())
        for path in self.dev.items():
            self.assertFalse(path.exists(), path)

    def test_the_size_cap_counts_them(self) -> None:
        self.dev.synced_deletion()
        self.assertEqual(self.dev.prune(apply=True, max_gib=1 / 1024**3), 1)
        self.assert_untouched()
        self.assertTrue(any("refusing to delete 1.1 KiB" in w for w in self.dev.warnings))

    def test_a_record_that_is_not_in_sync_authorises_nothing(self) -> None:
        self.dev.synced_deletion()
        self.dev.set_record_info("HUB:8", "HUB:7", 1)
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assert_untouched()

    def test_an_index_that_changed_before_the_delete_keeps_them(self) -> None:
        self.dev.synced_deletion()
        original = pl.inspect

        def then_change(*args: Any, **kw: Any) -> list[pl.EmulatorReport]:
            found = original(*args, **kw)
            self.dev.index({ID: self.dev.root / "roms/ps3/Elsewhere.iso"})
            return found

        with mock.patch.object(pl, "inspect", then_change):
            self.assertEqual(self.dev.prune(apply=True), 1)
        self.assert_untouched()
        self.assertTrue(any("3 item(s) were not deleted" in w for w in self.dev.warnings))

    def test_a_game_back_on_the_hub_before_the_delete_keeps_them(self) -> None:
        self.dev.synced_deletion()
        original = pl.inspect

        def then_back(*args: Any, **kw: Any) -> list[pl.EmulatorReport]:
            found = original(*args, **kw)
            self.dev.fake.file_info[("wz-library", GAME)] = ignored_info(hub_copy())
            return found

        with mock.patch.object(pl, "inspect", then_back):
            self.assertEqual(self.dev.prune(apply=True), 1)
        self.assert_untouched()

    def test_an_item_replaced_by_a_link_before_the_delete_is_kept(self) -> None:
        self.dev.synced_deletion()
        original = pl.inspect
        target = self.dev.home / "precious"
        self.dev.write(target / "keep.me", 3)

        def then_swap(*args: Any, **kw: Any) -> list[pl.EmulatorReport]:
            found = original(*args, **kw)
            os.rename(self.dev.cache / ID, self.dev.home / "moved")
            os.symlink(target, self.dev.cache / ID)
            return found

        with mock.patch.object(pl, "inspect", then_swap):
            self.assertEqual(self.dev.prune(apply=True), 1)
        self.assertTrue((target / "keep.me").exists())
        self.assertTrue((self.dev.cache / ID).is_symlink())
        self.assertFalse((self.dev.gamedata / ID).exists())

    def test_a_link_in_place_of_an_item_is_listed_and_not_followed(self) -> None:
        self.dev.synced_deletion()
        target = self.dev.home / "precious"
        self.dev.write(target / "keep.me", 3)
        os.rename(self.dev.cache / ID, self.dev.home / "moved")
        os.symlink(target, self.dev.cache / ID)
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertTrue((target / "keep.me").exists())
        self.assertIn(f"  ~/.cache/rpcs3/cache/{ID} (a symbolic link)", self.out())
        self.assertFalse((self.dev.gamedata / ID).exists())

    def test_a_base_reached_through_a_link_is_left_alone(self) -> None:
        self.dev.synced_deletion()
        real = self.dev.home / "real-cache"
        os.rename(self.dev.cache, real)
        os.symlink(real, self.dev.cache)
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertTrue((real / ID).exists())
        self.assertIn("reached through a symbolic link", self.out())

    def test_data_inside_the_library_that_syncthing_tracks_is_kept(self) -> None:
        self.dev.synced_deletion()
        rel = f"storage/rpcs3/dev_hdd0/game/{ID}/PARAM.SFO"
        self.dev.fake.file_info[("wz-library", rel)] = {
            "global": hub_copy(10),
            "local": {"ignored": False},
        }
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assertTrue((self.dev.gamedata / ID).exists())
        self.assertIn("it holds files Syncthing syncs", self.out())
        self.assertFalse((self.dev.cache / ID).exists())

    def test_a_delete_that_fails_does_not_stop_the_rest(self) -> None:
        self.dev.synced_deletion()
        real = pl._remove
        calls: list[str] = []

        def flaky(found: pl.Found) -> None:
            calls.append(found.item.path)
            if len(calls) == 1:
                raise PermissionError("denied")
            real(found)

        with mock.patch.object(pl, "_remove", flaky):
            self.assertEqual(self.dev.prune(apply=True), 1)
        self.assertEqual(len(calls), 3)
        self.assertEqual(sum(p.exists() for p in self.dev.items()), 1)
        self.assertIn("rpcs3: deleted 2 item(s)", self.out())

    def test_nothing_while_the_emulator_runs_inside_its_appimage(self) -> None:
        self.dev.synced_deletion()
        # The AppImage runtime has quit; only the emulator it started runs, under another name.
        self.dev.proc.add(4243, "AppRun.wrapped")
        os.symlink("/tmp/.mount_ab12/usr/bin/rpcs3", self.dev.proc.path / "4243" / "exe")
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assert_untouched()
        self.assertIn("rpcs3: running", self.out())

    def test_a_game_the_console_holds_with_the_same_serial_keeps_them(self) -> None:
        self.dev.synced_deletion()
        newer = self.dev.root / "roms/ps3/Example Game (Europe) (Rev 1).dec.iso"
        newer.parent.mkdir(parents=True, exist_ok=True)
        newer.write_bytes(ps3_iso(ID))
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assert_untouched()
        self.assertIn(f"({pl.HELD_ID})", self.out())

    def test_a_game_the_console_holds_with_another_serial_does_not_matter(self) -> None:
        self.dev.synced_deletion()
        other = self.dev.root / OTHER_GAME
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(ps3_iso(OTHER_ID))
        self.assertEqual(self.dev.prune(apply=True), 0)
        for path in self.dev.items():
            self.assertFalse(path.exists(), path)

    def test_a_game_the_console_holds_that_cannot_be_read_keeps_them(self) -> None:
        self.dev.synced_deletion()
        other = self.dev.root / OTHER_GAME
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b"not a disc")
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assert_untouched()
        self.assertIn(f"({pl.UNKNOWN_HELD})", self.out())

    def test_a_game_with_the_same_serial_that_arrives_before_the_delete_keeps_them(self) -> None:
        self.dev.synced_deletion()
        original = pl.inspect

        def then_arrives(*args: Any, **kw: Any) -> list[pl.EmulatorReport]:
            found = original(*args, **kw)
            newer = self.dev.root / "roms/ps3/Example Game (Rev 1).dec.iso"
            newer.parent.mkdir(parents=True, exist_ok=True)
            newer.write_bytes(ps3_iso(ID))
            return found

        with mock.patch.object(pl, "inspect", then_arrives):
            self.assertEqual(self.dev.prune(apply=True), 1)
        self.assert_untouched()

    def test_an_item_that_cannot_be_measured_is_kept_and_listed(self) -> None:
        self.dev.synced_deletion()
        real = pl.measure

        def flaky(path: str) -> tuple[int, tuple[int, int, str]]:
            if path.endswith(f"cache/{ID}"):
                raise PermissionError("denied")
            return real(path)

        with mock.patch.object(pl, "measure", flaky):
            self.assertEqual(self.dev.prune(), 0)
        self.assertIn(f"  ~/.cache/rpcs3/cache/{ID} (cannot be read: denied)", self.out())
        self.assertIn("rpcs3: 2 item(s) of 1 game(s)", self.out())

    def test_no_index_means_nothing(self) -> None:
        self.dev.synced_deletion()
        (self.dev.home / ".config/rpcs3/games.yml").unlink()
        self.assertEqual(self.dev.prune(apply=True), 0)
        self.assert_untouched()
        self.assertNotIn("rpcs3", self.out())

    def test_the_folder_report_records_what_syncthing_tracks(self) -> None:
        self.dev.put("roms/nes/a.nes", info=ignored_info(hub_copy()))
        self.dev.put("roms/nes/b.nes", info=None)
        report = self.dev.inspect()
        self.assertIn("roms/nes/a.nes", report.tracked)
        self.assertNotIn("roms/nes/b.nes", report.tracked)


if __name__ == "__main__":
    unittest.main()
