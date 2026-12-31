import dataclasses
import shutil
import unittest
from pathlib import Path

import test_cemu
from test_doctor import by_name
from warpzone import esde_systems
from warpzone.doctor import OK, WARN
from warpzone.profiles import ProfileError, load_profile, parse_profile

RULE = load_profile("steamos-emudeck").esde_systems
assert RULE is not None
FBNEO = RULE.add["genesis"]
LIST = """<?xml version="1.0"?>
<systemList>
  <!-- <system><name>genesis</name><command label="FinalBurn Neo">old</command></system> -->
  <system>
\t<name>wiiu</name>
\t<command label="Cemu (Native)">cemu %ROM%</command>
  </system>
</systemList>
"""
OWN = LIST.replace("wiiu", "genesis")


def add(text: str) -> str:
    return esde_systems.add_command(text, "genesis", FBNEO.label, FBNEO.definition)


class PureTests(unittest.TestCase):
    def test_a_missing_system_is_added_whole_and_the_rest_is_kept(self) -> None:
        self.assertFalse(esde_systems.has_command(LIST, "genesis", FBNEO.label))
        new = add(LIST)
        self.assertTrue(esde_systems.has_command(new, "genesis", FBNEO.label))
        self.assertTrue(esde_systems.has_command(new, "genesis", "Genesis Plus GX"))
        self.assertTrue(new.startswith(LIST.removesuffix("</systemList>\n")))
        self.assertEqual(add(new), new)

    def test_the_default_emulator_stays_first(self) -> None:
        self.assertLess(
            FBNEO.definition.index('label="Genesis Plus GX"'),
            FBNEO.definition.index('label="FinalBurn Neo"'),
        )

    def test_a_system_already_there_gets_only_the_command(self) -> None:
        new = add(OWN)
        line = next(x for x in new.splitlines() if "fbneo_libretro" in x)
        self.assertEqual(new.replace(line + "\n", ""), OWN)
        self.assertGreater(new.index(line), new.index("Cemu (Native)"))

    def test_a_list_that_cannot_be_edited_is_an_error(self) -> None:
        for text in ("<systemList><system></systemList>", "<other/>", "<systemList/>"):
            with self.subTest(text=text), self.assertRaises(esde_systems.EsdeSystemsError):
                add(text)

    def test_the_profile_table_is_checked(self) -> None:
        good = {
            "file": "~/x.xml",
            "process": ["es-de"],
            "fbneo_core": "~/f.so",
            "add": {"genesis": {"label": FBNEO.label, "definition": FBNEO.definition}},
        }
        parse_profile({"name": "x", "esde_systems": good}, "t")
        entry = good["add"]["genesis"]  # type: ignore[index]
        for bad in (
            {**good, "file": "x.xml"},
            {**good, "process": []},
            {**good, "more": 1},
            {**good, "add": {}},
            {**good, "add": {"nes": entry}},
            {**good, "add": {"genesis": {**entry, "label": "Other"}}},
            {**good, "add": {"genesis": {**entry, "definition": "<system>"}}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ProfileError):
                parse_profile({"name": "x", "esde_systems": bad}, "t")


class Device(test_cemu.Device):
    def setUp(self) -> None:
        super().setUp()
        self.profile = dataclasses.replace(self.profile, cemu=None)
        self.list = self.home / "ES-DE/custom_systems/es_systems.xml"
        self.list.parent.mkdir(parents=True)
        self.list.write_text(LIST)

    def saved(self) -> list[Path]:
        folder = self.state / "backups" / "es-de"
        return [p for p in folder.rglob("*") if p.is_file()] if folder.is_dir() else []


class ProvisionTests(Device, unittest.TestCase):
    def test_it_is_added_once_with_a_backup(self) -> None:
        self.provision()
        self.assertEqual(self.list.read_text(), add(LIST))
        self.assertEqual([p.read_text() for p in self.saved()], [LIST])
        _, lines = self.provision()
        self.assertEqual(len(self.saved()), 1)
        self.assertTrue(any("already has the added emulators" in x for x in lines))

    def test_nothing_is_written_while_es_de_runs_or_in_a_dry_run(self) -> None:
        _, lines = self.provision(dry_run=True)
        self.assertTrue(any("would add FinalBurn Neo for genesis" in x for x in lines))
        self.assertEqual(self.list.read_text(), LIST)
        for comm in ("es-de", "ES-DE.AppImage"):
            self.start(comm)
            rep, _ = self.provision()
            self.assertTrue(any("ES-DE is running" in w for w in rep.warnings))
            self.assertEqual(self.list.read_text(), LIST)
            shutil.rmtree(self.proc.path / "4242")

    def test_a_missing_or_broken_list_is_a_warning(self) -> None:
        self.list.write_text("<systemList>")
        rep, _ = self.provision()
        self.assertTrue(any("left alone" in w for w in rep.warnings))
        self.assertEqual(self.list.read_text(), "<systemList>")
        self.list.unlink()
        rep, _ = self.provision()
        self.assertTrue(any("no custom system list" in w for w in rep.warnings))
        self.assertFalse(self.list.exists())


class DoctorTests(Device, unittest.TestCase):
    CONFIG = test_cemu.DoctorTests.CONFIG
    check = test_cemu.DoctorTests.check

    def setUp(self) -> None:
        super().setUp()
        self.write_syncthing_config()

    def test_the_missing_emulator_then_an_old_core(self) -> None:
        result = by_name(self.check(), "ES-DE emulators")
        self.assertEqual(result.status, WARN)
        self.assertIn("lacks FinalBurn Neo for genesis", result.detail)
        self.assertIn("warpzone provision device deck", result.fix)

        self.provision()
        self.assertEqual(by_name(self.check(), "ES-DE emulators").status, OK)

        game = self.home / "Emulation/roms/genesis/paprium.zip"
        game.parent.mkdir(parents=True)
        game.write_bytes(b"x")
        core = self.home / RULE.fbneo_core.removeprefix("~/")
        core.parent.mkdir(parents=True)
        core.write_bytes(b"an old core")
        result = by_name(self.check(), "ES-DE emulators")
        self.assertEqual(result.status, WARN)
        self.assertIn("too old for Paprium", result.detail)
        core.write_bytes(b"... little_man_firmware.bin ...")
        self.assertEqual(by_name(self.check(), "ES-DE emulators").status, OK)


if __name__ == "__main__":
    unittest.main()
