"""The `storage` key of a device and the `{storage}` placeholder of a profile."""

import copy
import unittest
from pathlib import Path

from support import config_data
from warpzone.bios import default_root
from warpzone.config import Config, ConfigError, parse_config
from warpzone.model import device_specs, hub_specs
from warpzone.profiles import Profile, ProfileError, for_device, load_profile, parse_profile

CARD_A = "/storage/AAAA-0001"
CARD_B = "/storage/BBBB-0002"


def card_profile() -> Profile:
    return parse_profile(
        {
            "name": "card",
            "ignore_perms": True,
            "paths": {"library": "{storage}/warpzone/library"},
            "saves": {
                "retroarch-saves": {
                    "path": "{storage}/saves",
                    "create_when": "{storage}",
                    "previous_paths": ["{storage}/old"],
                },
                "ppsspp-saves": {"path": "/shared/PSP/SAVEDATA"},
            },
            "bios": {"emu-keys": {"hub": "bios/emu", "path": "{storage}/keys"}},
        },
        "test",
    )


def card_config(**storage: str) -> Config:
    data = copy.deepcopy(config_data())
    for name in ("deck", "machine"):
        data["devices"][name].update(profile="card", folders=["library", "saves", "bios"])
        if name in storage:
            data["devices"][name]["storage"] = storage[name]
    return parse_config(data)


class ConfigTests(unittest.TestCase):
    def test_it_is_optional_and_loses_a_trailing_slash(self) -> None:
        cfg = card_config(deck=CARD_A + "/")
        self.assertEqual(cfg.devices["deck"].storage, CARD_A)
        self.assertIsNone(cfg.devices["machine"].storage)

    def test_only_a_plain_absolute_path_is_accepted(self) -> None:
        for bad in ("", "/", "storage/x", "~/x", "/storage/../etc", "/storage/{storage}", 4, None):
            with self.subTest(bad=bad), self.assertRaises(ConfigError) as ctx:
                card_config(deck=bad)  # type: ignore[arg-type]
            self.assertIn("devices.deck.storage: must be an absolute path", str(ctx.exception))


class ForDeviceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profiles = {"card": card_profile()}

    def test_every_path_is_filled_and_the_others_stay(self) -> None:
        profile = for_device(self.profiles, card_config(deck=CARD_A).devices["deck"])
        self.assertEqual(profile.paths["library"], f"{CARD_A}/warpzone/library")
        save = profile.saves["retroarch-saves"]
        self.assertEqual(
            (save.path, save.create_when, save.previous_paths),
            (f"{CARD_A}/saves", CARD_A, (f"{CARD_A}/old",)),
        )
        self.assertEqual(profile.saves["ppsspp-saves"].path, "/shared/PSP/SAVEDATA")
        self.assertEqual(profile.bios["emu-keys"].path, f"{CARD_A}/keys")

    def test_two_devices_share_a_profile_with_different_cards(self) -> None:
        cfg = card_config(deck=CARD_A, machine=CARD_B)
        for name, card in (("deck", CARD_A), ("machine", CARD_B)):
            specs = device_specs(cfg, name, for_device(self.profiles, cfg.devices[name]))
            library = next(s for s in specs if s.id == "wz-library")
            self.assertEqual(library.path, f"{card}/warpzone/library")

    def test_a_missing_storage_is_an_error(self) -> None:
        with self.assertRaisesRegex(ProfileError, r"devices\.deck\.storage: required"):
            for_device(self.profiles, card_config().devices["deck"])

    def test_a_storage_the_profile_does_not_use_is_an_error(self) -> None:
        data = copy.deepcopy(config_data())
        data["devices"]["deck"]["storage"] = CARD_A
        profiles = {"steamos-emudeck": load_profile("steamos-emudeck")}
        with self.assertRaisesRegex(ProfileError, "does not use it"):
            for_device(profiles, parse_config(data).devices["deck"])

    def test_a_profile_without_the_placeholder_is_unchanged(self) -> None:
        for name in ("darkos", "knulli", "steamos-emudeck"):
            data = copy.deepcopy(config_data())
            data["devices"]["deck"]["profile"] = name
            profile = load_profile(name)
            device = parse_config(data).devices["deck"]
            self.assertEqual(for_device({name: profile}, device), profile)

    def test_the_card_never_reaches_the_hub(self) -> None:
        cfg = card_config(deck=CARD_A, machine=CARD_B)
        for spec in hub_specs(cfg, self.profiles):
            self.assertNotIn("storage", spec.path)

    def test_bios_check_finds_the_library_on_the_card(self) -> None:
        library = Path(CARD_B) / "warpzone" / "library"
        found = default_root(
            card_config(deck=CARD_A, machine=CARD_B),
            self.profiles,
            Path("/home/u"),
            lambda p: p == library / "roms",
        )
        self.assertEqual(found, library)


if __name__ == "__main__":
    unittest.main()
