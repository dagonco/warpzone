"""Android: the `android` profile, a device's `storage`, blocked folders and the Termux script."""

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import API_KEY, FakeProc, FakeSyncthing, config_data, device_probes, stub_self_update
from test_provision import reporter
from warpzone import access, termux
from warpzone.config import ConfigError, parse_config
from warpzone.model import device_specs, hub_specs
from warpzone.profiles import ProfileError, load_profile, load_profiles
from warpzone.provision import provision_device
from warpzone.provision_folders import ProvisionError
from warpzone.syncthing import Client

setUpModule = stub_self_update

PHONE_ID = "EEEEEEE-EEEEEEE-EEEEEEE-EEEEEEE-EEEEEEE-EEEEEEE-EEEEEEE-EEEEEEE"
CARD = "/storage/ABCD-1234/Emulation"
SHARED = "/storage/emulated/0"


def android_config(**extra):
    data = config_data()
    table = {"device_id": PHONE_ID, "profile": "android", "folders": ["library", "saves"]}
    data["devices"] = {"phone": {**table, **extra}}
    return parse_config(data)


class StorageTests(unittest.TestCase):
    def paths(self, **extra):
        cfg, profiles = load_profiles(android_config(**extra))
        specs = device_specs(cfg, "phone", profiles[cfg.devices["phone"].profile])
        return {s.id: s.path for s in specs}

    def test_a_device_without_a_card_needs_no_storage_key(self) -> None:
        self.assertEqual(self.paths()["wz-library"], f"{SHARED}/Emulation/library")

    def test_a_card_moves_everything_that_lives_in_storage(self) -> None:
        paths = self.paths(storage=CARD + "/")
        self.assertEqual(paths["wz-library"], f"{CARD}/library")
        self.assertEqual(paths["wz-save-eden-saves"], f"{CARD}/DATA/eden/nand/user/save")
        self.assertEqual(paths["wz-save-retroarch-saves"], f"{SHARED}/RetroArch/saves")

    def test_two_devices_of_one_profile_keep_their_own_paths(self) -> None:
        data = config_data()
        base = {"profile": "android", "folders": ["library"]}
        data["devices"] = {
            "phone": {**base, "device_id": PHONE_ID},
            "odin": {**base, "device_id": PHONE_ID.replace("E", "F"), "storage": CARD},
        }
        cfg, profiles = load_profiles(parse_config(data))
        roots = {n: profiles[d.profile].paths["library"] for n, d in cfg.devices.items()}
        self.assertEqual(roots, {"phone": f"{SHARED}/Emulation/library", "odin": f"{CARD}/library"})
        library = next(s for s in hub_specs(cfg, profiles) if s.id == "wz-library")
        self.assertEqual(len(library.devices), 2)

    def test_storage_is_refused_where_the_profile_takes_none(self) -> None:
        data = config_data()
        data["devices"]["deck"]["storage"] = CARD
        with self.assertRaisesRegex(ProfileError, "devices.deck: .*takes no `storage`"):
            load_profiles(parse_config(data))

    def test_storage_must_be_a_plain_absolute_path(self) -> None:
        for bad in ("Emulation", "/a/../b", "", "/", 3, "/x/{storage}"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, "phone.storage"):
                android_config(storage=bad)


class ProfileTests(unittest.TestCase):
    def test_no_path_is_in_another_apps_folder(self) -> None:
        profile = load_profile("android")
        paths = [*profile.paths.values(), *(s.path for s in profile.saves.values())]
        self.assertEqual([p for p in paths if "/Android/" in p or "{" in p], [])

    def test_nothing_edits_a_programs_files(self) -> None:
        p = load_profile("android")
        self.assertFalse(
            p.settings or p.es_systems or p.retroarch or p.artwork or p.switch_content or p.links
        )

    def test_what_cores_write_next_to_the_bios_is_ignored_as_on_the_steam_devices(self) -> None:
        written = {p for p in load_profile("android").library_ignore if "/bios/" in p}
        self.assertIn("/bios/dc/vmu_save_*.bin", written)
        self.assertLessEqual(written, set(load_profile("steamos-emudeck").library_ignore))

    def test_the_hub_folders_are_the_ones_of_the_steam_devices(self) -> None:
        deck, phone = load_profile("steamos-emudeck").saves, load_profile("android").saves
        self.assertEqual(set(phone) - set(deck), set())

    def test_every_emulator_keeps_its_saves_below_storage(self) -> None:
        saves = load_profile("android").saves
        data = f"{SHARED}/Emulation/DATA"
        expected = {
            "eden-saves": f"{data}/eden/nand/user/save",
            "eden-profiles": f"{data}/eden/nand/system/save/8000000000000010",
            "pcsx2-saves": f"{data}/ARMSX2/memcards",
            "ppsspp-saves": f"{data}/PPSSPP/PSP/SAVEDATA",
            "melonds-saves": f"{data}/melonds/saves",
            "azahar-saves": f"{data}/azahar/sdmc",
            "duckstation-saves": f"{data}/duckstation/saves",
        }
        found = {k: s.path for k, s in saves.items() if not k.startswith("retroarch-")}
        self.assertEqual(found, expected)
        for key, save in saves.items():
            with self.subTest(key=key):
                self.assertTrue(save.create_when and save.path.startswith(save.create_when + "/"))


class BlockedTests(unittest.TestCase):
    EDEN = f"{SHARED}/Android/data/dev.eden.eden_emulator/files/nand/user/save"

    def judge(self, path, denied, exists=()):
        def listing(folder):
            if folder in denied:
                raise PermissionError(13, "Permission denied", folder)
            if folder not in exists:
                raise FileNotFoundError(2, "No such file or directory", folder)

        return access.blocked_by(path, listing)

    def test_android_13_shows_the_folder_and_refuses_to_list_it(self) -> None:
        self.assertEqual(self.judge(self.EDEN, {self.EDEN}), self.EDEN)

    def test_android_16_says_that_the_folder_does_not_exist(self) -> None:
        data = f"{SHARED}/Android/data"
        self.assertEqual(self.judge(self.EDEN, {data}), data)

    def test_a_folder_that_is_only_missing_is_not_blocked(self) -> None:
        self.assertIsNone(self.judge(f"{SHARED}/Emulation/library", set(), {SHARED}))

    def test_the_advice_fits_the_folder(self) -> None:
        self.assertIn("emulator's own settings", access.advice(self.EDEN))
        self.assertIn("card is not mounted", access.advice("/storage"))
        self.assertIn("All files access", access.advice(SHARED))


class ProvisionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.root = Path(tmp.name) / "Emulation"
        (self.root / "DATA/eden/nand/user/save").mkdir(parents=True)
        self.server = self.enterContext(FakeSyncthing(PHONE_ID))
        self.started: list[list[str]] = []
        self.missing: set[str] = set()

    def provision(self, blocked_by, folders=("saves",), **kw):
        cfg, profiles = load_profiles(
            android_config(folders=list(folders), storage=str(self.root), auto_prune=False)
        )
        rep, lines = reporter()
        with contextlib.redirect_stdout(io.StringIO()):
            provision_device(
                cfg,
                "phone",
                profiles[cfg.devices["phone"].profile],
                Client(self.server.url, API_KEY, dry_run=kw.get("dry_run", False)),
                None,
                rep,
                home=self.home,
                probes=device_probes(
                    FakeProc(self.home / "proc").path,
                    blocked_by=blocked_by,
                    start=lambda c: self.started.append(list(c)) or True,
                    which=lambda command: None if command in self.missing else command,
                ),
            )
        return "\n".join([*lines, *rep.warnings])

    def test_a_blocked_save_folder_is_skipped_and_the_rest_goes_on(self) -> None:
        out = self.provision(lambda p: p if "eden" in p else None)
        self.assertIn("wz-save-eden-saves: skipped", out)
        self.assertNotIn("wz-save-eden-saves", self.server.folders)
        self.assertEqual(self.started, [[str(self.home / termux.SCRIPT)]])

    def test_a_blocked_library_stops_before_any_change(self) -> None:
        with self.assertRaisesRegex(ProvisionError, "Nothing was changed"):
            self.provision(lambda p: "/storage/emulated/0", folders=("library",))
        self.assertEqual((self.server.folders, self.started), ({}, []))

    def test_the_script_is_started_again_when_it_has_not_changed(self) -> None:
        self.provision(lambda p: None)
        self.assertIn("unchanged", self.provision(lambda p: None))
        self.assertEqual(len(self.started), 2)

    def test_it_says_when_nothing_would_bring_termux_back(self) -> None:
        self.assertNotIn("termux-api", self.provision(lambda p: None))
        self.missing.add(termux.JOB_COMMAND)
        self.assertIn("pkg install termux-api", self.provision(lambda p: None))

    def test_a_dry_run_writes_and_starts_nothing(self) -> None:
        self.assertIn("would write", self.provision(lambda p: None, dry_run=True))
        self.assertFalse((self.home / termux.SCRIPT).exists())
        self.assertEqual(self.started, [])


class ScriptTests(unittest.TestCase):
    """The real script under `sh`, with stand-ins for the Termux commands."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self.log = self.dir / "log"
        # A turn takes no time here, so it waits for the Syncthing started in the background.
        self.fake(
            "sleep",
            'while [ ! -e "$UP" ]; do :; done; echo turn >>"$LOG"\n'
            '[ "$(grep -c turn "$LOG")" -lt 80 ] || rm -f "$S"',
        )
        self.fake("syncthing", 'echo "syncthing $*" >>"$LOG"; : >"$UP"')
        self.fake("pgrep", '[ -e "$UP" ]')
        self.fake("nice", 'echo "prune at $(grep -c turn "$LOG")" >>"$LOG"')
        self.fake("termux-wake-lock", 'echo wake >>"$LOG"')
        self.fake("flock", '[ ! -e "$TAKEN" ]')
        self.fake("timeout", 'shift; exec "$@"')
        self.fake("termux-job-scheduler", 'echo "job $*" >>"$LOG"')

    def fake(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_script(self, prune=("warpzone", "prune")):
        script = self.dir / "warpzone"
        text = termux.render(self.dir / "state dir", list(prune) if prune else None)
        script.write_text(text.replace(text.splitlines()[0], "#!/bin/sh"))
        script.chmod(0o755)
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "LOG": str(self.log),
            "UP": str(self.dir / "up"),
            "S": str(script),
            "TAKEN": str(self.dir / "taken"),
        }
        subprocess.run([str(script)], env=env, timeout=50, stderr=subprocess.DEVNULL, check=False)
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_it_starts_syncthing_once_prunes_hourly_and_ends_with_its_file(self) -> None:
        lines = self.run_script()
        self.assertEqual(sum(x.startswith("syncthing serve") for x in lines), 1)
        self.assertEqual([x for x in lines if "prune" in x], ["prune at 15", "prune at 75"])
        self.assertEqual(lines.count("turn"), 80)

    def test_android_is_asked_once_to_start_it_again_after_killing_termux(self) -> None:
        jobs = [x for x in self.run_script() if x.startswith("job ")]
        self.assertEqual(len(jobs), 1)
        self.assertIn(f"--script {self.dir / 'warpzone'}", jobs[0])
        self.assertIn("--persisted true", jobs[0])

    def test_it_works_without_the_job_scheduler(self) -> None:
        (self.bin / "termux-job-scheduler").unlink()
        self.assertEqual(self.run_script().count("turn"), 80)

    def test_without_a_prune_it_only_keeps_syncthing(self) -> None:
        self.assertFalse([x for x in self.run_script(prune=None) if "prune" in x])

    def test_a_second_copy_does_nothing(self) -> None:
        (self.dir / "taken").touch()
        self.assertEqual(self.run_script(), [])


if __name__ == "__main__":
    unittest.main()
