"""The script that stands in for systemd in Termux, on Android. Pure: no I/O.

See development/design/profiles.md, "Android".
"""

from __future__ import annotations

import shlex
from pathlib import Path

SCRIPT = ".termux/boot/warpzone"  # Termux runs what is in this folder when the device starts
PRUNE_TURN = 15  # the first prune, in minutes after the start, as `timers.PRUNE_BOOT`
TURNS = 60  # and the minutes between two of them, as `timers.PRUNE_INTERVAL`
JOB_COMMAND = "termux-job-scheduler"  # of the `termux-api` package
JOB_ID = 8384
JOB_PERIOD_MS = 15 * 60 * 1000  # the shortest Android accepts


def prune_command(python: str, name: str, config_path: Path | None) -> list[str]:
    """The unattended prune that `timers.render_prune_units` runs on the other devices."""
    command = [python, "-m", "warpzone", "prune", name, "--apply", "--unattended"]
    return command if config_path is None else [*command, "--config", str(config_path)]


def render(state: Path, prune: list[str] | None) -> str:
    """A loop of one-minute turns: start Syncthing when none runs and, hourly, run `prune`.

    A lock lets one copy run, so starting it again is harmless. It starts over when its own
    file changes and ends when the file is gone. Turns are counted because the clock can jump
    after a boot. Descriptor 9, the lock, is closed for every program it starts.

    A job of Android runs the script again after the system closes Termux. `timeout` is there
    because the command waits forever in a Termux whose API app is not installed.
    """
    hourly = []
    if prune is not None:
        run = f'nice -n 10 {shlex.join(prune)} >"$state/prune.log" 2>&1 9>&-'
        hourly = [f'\t[ "$turn" -ne {PRUNE_TURN} ] || {run}']
    return "\n".join(
        [
            "#!/data/data/com.termux/files/usr/bin/sh",
            "# Written by `warpzone provision device`: an edit made here is lost.",
            f"state={shlex.quote(str(state))}",
            'mkdir -p "$state"',
            'exec 9>"$state/keeper.lock"',
            "flock -n 9 || exit 0",
            "termux-wake-lock 9>&-",
            f"timeout 20 {JOB_COMMAND} --job-id {JOB_ID} --period-ms {JOB_PERIOD_MS} "
            '--persisted true --battery-not-low false --script "$0" >/dev/null 2>&1 9>&-',
            'self=$(cksum <"$0")',
            "turn=0",
            "while :; do",
            '\t[ "$(cksum <"$0")" = "$self" ] || exec "$0"',
            "\tpgrep -x syncthing >/dev/null ||",
            '\t\tsyncthing serve --no-browser --log-file="$state/syncthing.log" '
            ">/dev/null 2>&1 9>&- &",
            *hourly,
            f"\tturn=$(((turn + 1) % {TURNS}))",
            "\tsleep 60 9>&-",
            "done",
            "",
        ]
    )
