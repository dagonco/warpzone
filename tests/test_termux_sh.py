"""`warpzone/data/termux.sh`, the installer for Termux, under a real `sh` with fake programs."""

import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from support import config_data
from warpzone.config import parse_config

SCRIPT = Path(__file__).resolve().parent.parent / "warpzone" / "data" / "termux.sh"
DEVICE_ID = "-".join(["CCCCCCC"] * 8)


class TermuxInstaller(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        self.cards = self.root / "storage"
        self.log = self.root / "log"
        self.script = self.root / "clone" / "termux.sh"
        for folder in (self.home, self.bin, self.cards / "1234-ABCD", self.script.parent):
            folder.mkdir(parents=True)
        shutil.copy(SCRIPT, self.script)
        (self.script.parent / "updater.sh").write_text('echo "updater $*" >> "$WZ_LOG"\nexit 7\n')
        self.tool("termux-wake-lock", "")
        self.tool("pkg", 'echo "pkg $*" >> "$WZ_LOG"')
        self.tool("sleep", "")
        self.tool("pgrep", '[ -e "$WZ_ROOT/up" ]')
        self.tool(
            "syncthing",
            f"""case $1 in
device-id) [ -e "$WZ_ROOT/keys" ] && echo {DEVICE_ID} ;;
generate) echo generate >> "$WZ_LOG"; touch "$WZ_ROOT/keys" ;;
serve) echo "$*" >> "$WZ_LOG"; touch "$WZ_ROOT/up" ;;
cli) [ -e "$WZ_ROOT/up" ] ;;
esac""",
        )

    def tool(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_it(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "WZ_CARDS": str(self.cards),
            "WZ_ROOT": str(self.root),
            "WZ_LOG": str(self.log),
        }
        return subprocess.run(
            [os.environ.get("WZ_TEST_SHELL", "sh"), str(self.script), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def write_config(self, name: str) -> Path:
        path = self.home / ".config/warpzone/config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"[devices.{name}]\n")
        return path

    def test_the_first_run_starts_syncthing_and_prints_a_valid_table(self) -> None:
        done = self.run_it("odin")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            self.calls(),
            [
                "pkg install -y git openssh python syncthing termux-api",
                "generate",
                "serve --no-browser",
            ],
        )
        table = re.search(r"^\[devices\.odin\]\n(?:.+\n)+", done.stdout, re.M)
        assert table is not None
        data = config_data()
        data["devices"] = tomllib.loads(table[0])["devices"]
        device = parse_config(data).devices["odin"]
        self.assertEqual(device.device_id, DEVICE_ID)
        self.assertEqual(device.profile, "android")
        self.assertEqual(device.storage, str(self.cards / "1234-ABCD/Emulation"))
        self.assertFalse(device.self_update)
        self.assertEqual(list((self.cards / "1234-ABCD/Emulation").iterdir()), [])

    def test_it_can_run_again_without_new_keys_or_a_second_syncthing(self) -> None:
        first = self.run_it("odin")
        self.log.unlink()
        self.assertEqual(self.run_it("odin").stdout, first.stdout)
        self.assertEqual(self.calls(), ["pkg install -y git openssh python syncthing termux-api"])

    def test_a_console_in_the_config_goes_to_the_updater(self) -> None:
        config = self.write_config("odin")
        shutil.rmtree(self.cards)
        done = self.run_it("odin", "--", "--channel", "rc")
        self.assertEqual(done.returncode, 7)
        self.assertEqual(self.calls()[-1], f"updater install odin --config {config} --channel rc")

    def test_another_consoles_table_does_not_count(self) -> None:
        self.write_config("odin2")
        self.assertIn("[devices.odin]", self.run_it("odin").stdout)

    def test_without_a_card_it_uses_the_shared_storage(self) -> None:
        (self.cards / "1234-ABCD").rmdir()
        shared = self.cards / "emulated/0"
        shared.mkdir(parents=True)
        self.assertIn(f'storage = "{shared}/Emulation"', self.run_it("odin").stdout)

    def test_two_cards_need_a_storage(self) -> None:
        (self.cards / "5678-ABCD").mkdir()
        done = self.run_it("odin")
        self.assertEqual(done.returncode, 1)
        self.assertIn("--storage", done.stderr)
        self.assertEqual(self.calls(), [])
        chosen = self.root / "my games"
        done = self.run_it("odin", "--storage", str(chosen))
        self.assertIn(f'storage = "{chosen}"', done.stdout)

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_a_storage_it_cannot_write_names_the_permission(self) -> None:
        card = self.cards / "1234-ABCD"
        card.chmod(0o555)
        self.addCleanup(card.chmod, 0o755)
        done = self.run_it("odin")
        self.assertEqual(done.returncode, 1)
        self.assertIn("All files access", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_bad_arguments_change_nothing(self) -> None:
        for args in ((), ("Odin",), ("a", "b"), ("odin", "--storage"), ("odin", "--other")):
            with self.subTest(args=args):
                self.assertEqual(self.run_it(*args).returncode, 2)
        for storage in ("games", "/a/../b", "/a/..", '/a"b', "/a\\b"):
            with self.subTest(storage=storage):
                self.assertEqual(self.run_it("odin", "--storage", storage).returncode, 1)
        self.assertEqual(self.calls(), [])

    def test_outside_termux_it_does_nothing(self) -> None:
        (self.bin / "termux-wake-lock").unlink()
        done = self.run_it("odin")
        self.assertEqual(done.returncode, 1)
        self.assertIn("not Termux", done.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_syncthing_that_never_answers_is_an_error(self) -> None:
        (self.root / "keys").touch()
        self.tool("syncthing", f'[ "$1" = device-id ] && echo {DEVICE_ID}')
        done = self.run_it("odin")
        self.assertEqual(done.returncode, 1)
        self.assertIn("does not answer", done.stderr)


if __name__ == "__main__":
    unittest.main()
