"""The `android` profile: the emulators and ES-DE of an Android handheld, from Termux."""

import copy
import dataclasses
import unittest

from support import config_data
from warpzone.config import Config, parse_config
from warpzone.model import ModelError, device_specs, hub_specs
from warpzone.profiles import Profile, for_device, load_profile

PROFILE = load_profile("android")
CARD = "/storage/AAAA-0001/Emulation"
# What the profile may set. Anything else edits a program's files, which needs to know whether
# the program is open, and Android hides the processes of other apps.
ALLOWED = {
    "name", "description", "paths", "saves", "library_ignore", "ignore_perms", "scheduler",
    "updater_install",
}  # fmt: skip


def odin_config(folders: tuple[str, ...] = ("library", "saves", "frontend")) -> Config:
    data = copy.deepcopy(config_data())
    data["devices"]["deck"].update(profile="android", folders=list(folders), storage=CARD)
    return parse_config(data)


class ProfileTests(unittest.TestCase):
    def test_no_rule_depends_on_which_programs_run(self) -> None:
        empty = Profile("", "")
        used = {
            f.name
            for f in dataclasses.fields(Profile)
            if getattr(PROFILE, f.name) != getattr(empty, f.name)
        }
        self.assertLessEqual(used, ALLOWED)

    def test_saves_go_to_the_folders_of_the_steam_deck(self) -> None:
        deck = load_profile("steamos-emudeck")
        self.assertEqual(
            set(PROFILE.saves),
            {
                "eden-saves",
                "eden-profiles",
                "pcsx2-saves",
                "retroarch-saves",
                "retroarch-states",
            },
        )
        self.assertLessEqual(set(PROFILE.saves), set(deck.saves))

    def test_eden_keeps_the_layout_of_its_nand(self) -> None:
        deck = load_profile("steamos-emudeck").saves
        for key in ("eden-saves", "eden-profiles"):
            tail = PROFILE.saves[key].path.partition("/nand/")[2]
            self.assertTrue(tail)
            self.assertEqual(tail, deck[key].path.partition("/nand/")[2])

    def test_the_folders_of_a_device(self) -> None:
        cfg = odin_config()
        profile = for_device({"android": PROFILE}, cfg.devices["deck"])
        specs = {s.id: s for s in device_specs(cfg, "deck", profile)}
        self.assertEqual(specs["wz-library"].path, f"{CARD}/library")
        self.assertEqual(specs["wz-library"].type, "receiveonly")
        self.assertEqual(specs["wz-media"].path, f"{CARD}/ES-DE/downloaded_media")
        self.assertEqual(specs["wz-save-pcsx2-saves"].path, f"{CARD}/DATA/ARMSX2/memcards")
        self.assertTrue(all(s.ignore_perms for s in specs.values()))

    def test_what_es_de_writes_in_the_rom_directory_is_never_synced(self) -> None:
        for name in ("/roms/*/systeminfo.txt", "/roms/systems.txt", "/roms/.nomedia"):
            self.assertIn(f"(?d){name}", PROFILE.library_ignore)

    def test_what_cores_write_next_to_the_bios_is_ignored_as_on_the_steam_deck(self) -> None:
        written = {p for p in PROFILE.library_ignore if "/bios/" in p}
        self.assertIn("/bios/dc/vmu_save_*.bin", written)
        self.assertLessEqual(written, set(load_profile("steamos-emudeck").library_ignore))

    def test_retroarchs_folders_wait_for_retroarch(self) -> None:
        for key in ("retroarch-saves", "retroarch-states"):
            save = PROFILE.saves[key]
            self.assertEqual(save.create_when, save.path.rpartition("/")[0])

    def test_saves_have_history_on_the_hub(self) -> None:
        cfg = odin_config()
        profiles = {n: load_profile(n) for n in ("android", "steamos-emudeck")}
        saves = [s for s in hub_specs(cfg, profiles) if s.id.startswith("wz-save-eden")]
        self.assertEqual(len(saves), 2)
        for spec in saves:
            self.assertEqual(spec.versioning["type"], "staggered")

    def test_groups_without_a_path_are_refused(self) -> None:
        for group in ("tools", "songs", "settings"):
            with self.subTest(group=group), self.assertRaises(ModelError):
                device_specs(odin_config(("library", group)), "deck", PROFILE)


if __name__ == "__main__":
    unittest.main()
