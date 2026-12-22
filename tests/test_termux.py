"""The Termux boot script: its text, what it does when it runs, the install and the profile key."""

import dataclasses
import os
import subprocess
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from unittest import mock

from support import API_KEY, FakeProc, FakeSyncthing, config_data, device_probes, stub_self_update
from test_provision import reporter
from warpzone import provision_device as provision_device_module
from warpzone import termux
from warpzone.config import parse_config
from warpzone.probes import DeviceProbes
from warpzone.profiles import ProfileError, load_profile, parse_profile
from warpzone.provision import provision_device
from warpzone.provision_timers import ensure_termux_boot
from warpzone.syncthing import Client

setUpModule = stub_self_update

PRUNE = "-m warpzone prune deck --apply --unattended"


def device(**keys):
    data = config_data()
    data["devices"]["deck"].update(keys)
    return parse_config(data).devices["deck"]


class ProfileKeyTests(unittest.TestCase):
    def test_only_android_uses_termux(self) -> None:
        self.assertEqual(load_profile("android").scheduler, "termux")
        for name in ("darkos", "knulli", "steamos-emudeck"):
            self.assertEqual(load_profile(name).scheduler, "systemd")

    def test_another_value_is_refused(self) -> None:
        for bad in ("cron", "", 1, None, ["termux"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ProfileError, "`scheduler`"):
                parse_profile({"name": "x", "scheduler": bad}, "x")


class RunTests(unittest.TestCase):
    """The script under a real `sh`, with every program it calls replaced."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.state = self.root / "it's state"
        self.log = self.root / "log"
        self.tool("termux-wake-lock", "")
        self.tool("syncthing", f'echo "syncthing $*" >> "{self.log}"; touch "{self.root}/up"')
        self.tool("pgrep", f'[ -e "{self.root}/up" ]')
        self.tool("prune tool", f'echo "prune $* at $(cat "{self.root}/n")" >> "{self.log}"')

    def tool(self, name: str, body: str) -> None:
        self.bin.mkdir(exist_ok=True)
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_minutes(self, minutes: int, *, prune: bool = True, each: str = "") -> list[str]:
        """Run the script until another copy takes over after `minutes`; what it called."""
        (self.root / "n").write_text("0")
        self.tool(
            "sleep",
            f'n=$(($(cat "{self.root}/n") + 1)); echo "$n" > "{self.root}/n"\n{each}\n'
            f'[ "$n" -lt {minutes} ] || echo other > "$WZ_STATE/termux-boot.pid"',
        )
        command = [str(self.bin / "prune tool"), "a b"] if prune else None
        script = self.root / "script"
        script.write_text(termux.render_boot_script(self.state, command))
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "WZ_STATE": str(self.state)}
        subprocess.run(["sh", str(script)], env=env, check=True, timeout=60)
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_it_prunes_after_15_minutes_and_then_every_hour(self) -> None:
        calls = [c for c in self.run_minutes(140) if c.startswith("prune")]
        self.assertEqual(calls, ["prune a b at 15", "prune a b at 75", "prune a b at 135"])

    def test_it_does_not_prune_when_told_not_to(self) -> None:
        self.assertEqual(
            [c for c in self.run_minutes(20, prune=False) if c.startswith("prune")], []
        )

    def test_it_leaves_a_running_syncthing_alone(self) -> None:
        (self.root / "up").touch()
        self.assertEqual(self.run_minutes(3), [])

    def test_a_failed_prune_does_not_stop_it(self) -> None:
        self.tool("prune tool", f'echo "prune" >> "{self.log}"; echo broken >&2; exit 1')
        self.assertEqual(self.run_minutes(80).count("prune"), 2)
        self.assertEqual((self.state / "prune.log").read_text(), "broken\n")

    def test_it_starts_syncthing_again_when_it_stops(self) -> None:
        up = f"{self.root}/up"
        stops = f'[ "$n" -ne 5 ] || rm -f "{up}"'
        # The fake `syncthing` runs in the background: wait for it before the next turn.
        waits = (
            f'i=0; while [ ! -e "{up}" ] && [ $i -lt 500 ]; do i=$((i + 1)); /bin/sleep 0.01; done'
        )
        calls = self.run_minutes(10, each=f"{waits}\n{stops}")
        self.assertEqual(calls, ["syncthing serve --no-browser"] * 2)


class InstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.path = self.home / ".termux/boot/warpzone"
        self.started: list[list[str]] = []
        self.ok = True

    def start(self, command: Sequence[str]) -> bool:
        self.started.append(list(command))
        return self.ok

    def ensure(self, dev=None, *, dry_run=False, imports=True, config_path=None):
        rep, lines = reporter()
        ensure_termux_boot(
            "deck",
            dev or device(),
            self.home,
            rep,
            dry_run=dry_run,
            python="/v/bin/python",
            config_path=config_path,
            probes=DeviceProbes(import_check=lambda python: imports, start=self.start),
        )
        return rep, lines

    def test_it_is_written_executable_and_started_once(self) -> None:
        self.ensure()
        self.assertIn(f"/v/bin/python {PRUNE} >", self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.started, [[str(self.path)]])
        _, lines = self.ensure()
        self.assertEqual(len(self.started), 1)
        self.assertIn("unchanged", "\n".join(lines))

    def test_a_non_default_config_is_named(self) -> None:
        self.ensure(config_path=Path("/some dir/config.toml"))
        self.assertIn(f"{PRUNE} --config '/some dir/config.toml'", self.path.read_text())

    def test_without_auto_prune_it_only_keeps_syncthing(self) -> None:
        self.ensure()
        self.ensure(device(auto_prune=False), imports=False)
        self.assertNotIn("prune device", self.path.read_text())
        self.assertNotIn("-m warpzone", self.path.read_text())
        self.assertIn("syncthing serve", self.path.read_text())
        self.assertEqual(len(self.started), 2)

    def test_a_dry_run_writes_and_starts_nothing(self) -> None:
        _, lines = self.ensure(dry_run=True)
        self.assertIn("would write", "\n".join(lines))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.started, [])

    def test_a_python_without_warpzone_installs_nothing(self) -> None:
        rep, _ = self.ensure(imports=False)
        self.assertFalse(self.path.exists())
        self.assertIn("cannot import warpzone", "\n".join(rep.warnings))

    def test_a_script_that_does_not_start_is_a_warning(self) -> None:
        self.ok = False
        rep, _ = self.ensure()
        self.assertIn("restart the console", "\n".join(rep.warnings))


class ProvisionTests(unittest.TestCase):
    def called(self, profile_name: str) -> str:
        """Which of the two installers `provision device` calls for a profile's scheduler."""
        data = config_data()
        data["devices"]["deck"]["folders"] = ["saves"]
        cfg = parse_config(data)
        profile = dataclasses.replace(
            load_profile("steamos-emudeck"),
            saves={},
            scheduler=load_profile(profile_name).scheduler,
        )
        calls: list[str] = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            FakeSyncthing(cfg.devices["deck"].device_id) as fake,
            mock.patch.object(
                provision_device_module,
                "ensure_termux_boot",
                lambda *a, **k: calls.append("termux"),
            ),
            mock.patch.object(
                provision_device_module,
                "ensure_prune_timer",
                lambda *a, **k: calls.append("systemd"),
            ),
        ):
            rep, _ = reporter()
            provision_device(
                cfg,
                "deck",
                profile,
                Client(fake.url, API_KEY, label="local"),
                None,
                rep,
                home=Path(tmp),
                probes=device_probes(FakeProc(Path(tmp) / "proc").path),
            )
        return ",".join(calls)

    def test_the_profile_chooses_the_scheduler(self) -> None:
        self.assertEqual(self.called("android"), "termux")
        self.assertEqual(self.called("steamos-emudeck"), "systemd")


if __name__ == "__main__":
    unittest.main()
