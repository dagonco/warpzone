"""Whether the system lets this user reach a folder.

A folder the system blocks can look like one that does not exist, and Syncthing fails on it only
once it is configured. See development/design/profiles.md, "Folders Android blocks".
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Callable
from pathlib import PurePosixPath


def _list(path: str) -> None:
    with os.scandir(path):
        pass


def blocked_by(path: str, listing: Callable[[str], None] = _list) -> str | None:
    """The folder that blocks `path`: itself, or its nearest ancestor that exists, when it
    cannot be listed. None when `path` can be read, or is missing below a folder that can."""
    for folder in (PurePosixPath(path), *PurePosixPath(path).parents):
        try:
            listing(str(folder))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except PermissionError:
            return str(folder)
        except OSError:
            return None
        return None
    return None


def advice(folder: str) -> str:
    """What to do about a folder `blocked_by` names."""
    parts = PurePosixPath(folder).parts
    if any(pair == ("Android", "data") for pair in itertools.pairwise(parts)):
        return (
            "Android keeps every app out of the other apps' folders, All files access included: "
            "set a folder in shared storage in the emulator's own settings"
        )
    if folder == "/storage":
        return "the card is not mounted, or `storage` names another one"
    return "give this user access to it (in Termux: All files access, in Android's settings)"
