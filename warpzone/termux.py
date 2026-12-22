"""The boot script warpzone installs in Termux, where Android has no systemd. Pure: no I/O.

See development/design/profiles.md, "Android".
"""

from __future__ import annotations

import shlex
from pathlib import Path

BOOT_SCRIPT = ".termux/boot/warpzone"
STATE_DIR = ".local/state/warpzone"
PRUNE_BOOT_MINUTES = 15  # as `timers.PRUNE_BOOT`
PRUNE_EVERY_MINUTES = 60  # as `timers.PRUNE_INTERVAL`


def prune_command(python: str, name: str, config_path: Path | None) -> list[str]:
    """The same unattended prune as the systemd timer's (`timers.render_prune_units`)."""
    command = [python, "-m", "warpzone", "prune", name, "--apply", "--unattended"]
    return command if config_path is None else [*command, "--config", str(config_path)]


def render_boot_script(state: Path, prune: list[str] | None) -> str:
    """The script that keeps Syncthing running and, with `prune`, runs that command hourly.

    It counts minutes instead of reading the clock, which can jump after a boot. The copy whose
    PID is in `termux-boot.pid` is the only one that goes on, so starting a new one retires the
    old one at its next turn.
    """
    lines = [
        "#!/data/data/com.termux/files/usr/bin/sh",
        "# Written by `warpzone provision device`, which replaces any edit made here.",
        f"state={shlex.quote(str(state))}",
        'mkdir -p "$state"',
        'echo "$$" > "$state/termux-boot.pid"',
        "termux-wake-lock",
        "minute=0",
        'while [ "$(cat "$state/termux-boot.pid")" = "$$" ]; do',
        "    if ! pgrep -x syncthing > /dev/null; then",
        "        syncthing serve --no-browser > /dev/null 2>&1 &",
        "    fi",
    ]
    if prune is not None:
        lines += [
            f'    if [ "$minute" -eq {PRUNE_BOOT_MINUTES} ]; then',
            f'        nice -n 10 {shlex.join(prune)} > "$state/prune.log" 2>&1',
            "    fi",
        ]
    lines += [
        f"    minute=$(((minute + 1) % {PRUNE_EVERY_MINUTES}))",
        "    sleep 60",
        "done",
    ]
    return "\n".join(lines) + "\n"
