"""The hub's native trophy files for `serve`: the trophy folders below `saves/` read on request
and kept while their size and mtime stay the same, the icons, and the NPCommIDs of each PS3
disc, PS4 game and PS Vita app of the library. Nothing here writes, and no symbolic link is
followed. The decisions are in `trophies`; see "Native trophies" in
development/design/library-ui.md.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from warpzone import catalog, inbox_console_iso, trophies
from warpzone.safefile import open_regular, safe_file
from warpzone.trophies import TrophyError, TrophySet

CHECK_SECONDS = 5.0  # the trophy folders are listed again after this long
CONF = "TROPCONF.SFM"
USR = "TROPUSR.DAT"
SET_ICON = "ICON0.PNG"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_ICON_BYTES = 1 << 20
# The save folder (below `saves/<emulator>/`) with one folder per set, by emulator.
LIST_FOLDERS = {"rpcs3": ("trophy",), "shadps4": ("trophylist",), "vita3k": ("trophy", "conf")}
# shadPS4: the unlock files `<NPCommID>.xml`, below the hub root; the set folder's subfolders.
SHADPS4_UNLOCKS = ("saves", "shadps4", "trophy")
SHADPS4_XML = "Xml"
SHADPS4_ICONS = "Icons"
SHADPS4_CONF = "TROPCONF.XML"
NPBIND = ("sce_sys", "npbind.dat")
# Vita3K: `TROPUSR.DAT` in `data/<NPCommID>/`, below the hub root; a Vita app's set folders.
VITA3K_UNLOCKS = ("saves", "vita3k", "trophy", "data")
VITA_TROPHY = ("sce_sys", "trophy")

Stamp = tuple[tuple[int, int] | None, ...]


def trophy_folder(system: str) -> tuple[str, ...] | None:
    """The folder of a system's trophy sets below the hub root, or None for a system with no
    trophy reader."""
    emulator = trophies.EMULATORS.get(system)
    return ("saves", emulator, *LIST_FOLDERS[emulator]) if emulator else None


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def read_bytes(root: Path, base: Path, name: str, limit: int) -> bytes | None:
    """A regular file `base/name` below `root` with no link on the way, of at most `limit`
    bytes; None for anything else."""
    path = safe_file(root, base, (name,))
    if path is None:
        return None
    try:
        opened = open_regular(path)
        if opened is None:
            return None
        with opened[0] as handle:
            if opened[1] > limit:
                return None
            data = handle.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


class TrophyStore:
    """The trophy sets of the hub, each parsed again only when one of its files changed; the
    folder is listed again at most every `interval` seconds. `language` is `[inbox]
    scrape_language`, which picks the language file of a PS4 or PS Vita set
    (`trophies.shadps4_language_files`, `trophies.vita3k_language_files`)."""

    def __init__(
        self,
        root: Path,
        *,
        interval: float = CHECK_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        language: str | None = None,
    ) -> None:
        self.root = root
        self.interval = interval
        self.clock = clock
        self.languages = trophies.shadps4_language_files(language)
        self.vita_languages = trophies.vita3k_language_files(language)
        self._lock = threading.Lock()
        self._sets: dict[tuple[str, str], tuple[Stamp, TrophySet | None]] = {}
        self._checked = float("-inf")
        self._discs: dict[str, tuple[tuple[str, int, int], tuple[str, ...]]] = {}

    # ------------------------------------------------------------- the sets

    def _folder(self, system: str) -> Path | None:
        """The system's trophy folder when it is a real folder below the hub root."""
        rel = trophy_folder(system)
        if rel is None:
            return None
        base = self.root.joinpath(*rel)
        real = os.path.join(os.path.realpath(self.root), *rel)
        return base if os.path.realpath(base) == real and os.path.isdir(real) else None

    def _names(self, base: Path) -> list[str]:
        try:
            with os.scandir(base) as found:
                return sorted(
                    e.name
                    for e in found
                    if trophies.NPCOMMID.match(e.name) and e.is_dir(follow_symlinks=False)
                )
        except OSError:
            return []

    def _read(self, system: str, base: Path, npcommid: str) -> tuple[Stamp, TrophySet | None]:
        if system == "ps4":
            return self._read_shadps4(base, npcommid)
        if system == "psvita":
            return self._read_vita3k(base, npcommid)
        folder = base / npcommid
        stamp: Stamp = (_stat(folder / CONF), _stat(folder / USR))
        held = self._sets.get((system, npcommid))
        if held is not None and held[0] == stamp:
            return held
        conf = read_bytes(self.root, folder, CONF, trophies.MAX_FILE_BYTES)
        usr = read_bytes(self.root, folder, USR, trophies.MAX_FILE_BYTES)
        found: TrophySet | None = None
        if conf is not None:
            try:
                found = trophies.rpcs3_set(npcommid, conf, usr)
            except TrophyError:
                found = None
        return stamp, found

    def _read_shadps4(self, base: Path, npcommid: str) -> tuple[Stamp, TrophySet | None]:
        """A PS4 set: its list folder's `TROPCONF.XML` and language files, and the unlock file
        in the other folder. A set whose list has no language file that parses is left out."""
        xml = base / npcommid / SHADPS4_XML
        unlocks = self.root.joinpath(*SHADPS4_UNLOCKS)
        names = (SHADPS4_CONF, *self.languages)
        stamp: Stamp = (
            *(_stat(xml / n) for n in names),
            _stat(unlocks / f"{npcommid}.xml"),
        )
        held = self._sets.get(("ps4", npcommid))
        if held is not None and held[0] == stamp:
            return held
        conf = read_bytes(self.root, xml, SHADPS4_CONF, trophies.MAX_FILE_BYTES)
        usr = read_bytes(self.root, unlocks, f"{npcommid}.xml", trophies.MAX_FILE_BYTES)
        for name in self.languages:
            text = read_bytes(self.root, xml, name, trophies.MAX_FILE_BYTES)
            if text is None:
                continue
            try:
                return stamp, trophies.shadps4_set(npcommid, text, conf, usr)
            except TrophyError:
                continue
        return stamp, None

    def _read_vita3k(self, base: Path, npcommid: str) -> tuple[Stamp, TrophySet | None]:
        """A PS Vita set: its `conf/` folder's language files and the `TROPUSR.DAT` in `data/`. A
        set with no language file that parses is left out."""
        folder = base / npcommid
        data = self.root.joinpath(*VITA3K_UNLOCKS, npcommid)
        stamp: Stamp = (*(_stat(folder / n) for n in self.vita_languages), _stat(data / USR))
        held = self._sets.get(("psvita", npcommid))
        if held is not None and held[0] == stamp:
            return held
        usr = read_bytes(self.root, data, USR, trophies.MAX_FILE_BYTES)
        for name in self.vita_languages:
            text = read_bytes(self.root, folder, name, trophies.MAX_FILE_BYTES)
            if text is None:
                continue
            try:
                return stamp, trophies.vita3k_set(npcommid, text, usr)
            except TrophyError:
                continue
        return stamp, None

    def sets(self) -> tuple[TrophySet, ...]:
        """Every readable set, by system and NPCommID; a set whose list is damaged is left out."""
        with self._lock:
            if self.clock() - self._checked >= self.interval:
                self._checked = self.clock()
                seen: dict[tuple[str, str], tuple[Stamp, TrophySet | None]] = {}
                for system in sorted(trophies.EMULATORS):
                    base = self._folder(system)
                    if base is None:
                        continue
                    for npcommid in self._names(base):
                        seen[(system, npcommid)] = self._read(system, base, npcommid)
                self._sets = seen
            return tuple(s for _, s in sorted(self._sets.values(), key=_key) if s is not None)

    def find(self, system: str, npcommid: str) -> TrophySet | None:
        """One set, or None for an unknown system, a malformed NPCommID or a set not there."""
        if system not in trophies.EMULATORS or not trophies.NPCOMMID.match(npcommid):
            return None
        return next((s for s in self.sets() if s.system == system and s.npcommid == npcommid), None)

    def icon(self, system: str, npcommid: str, trophy: int | None) -> bytes | None:
        """The set's icon (`trophy` None) or a trophy's, as PNG bytes; None when the set is not
        there, the trophy may not be shown (`trophies.icon_visible`), or the file is missing,
        a link or not a PNG."""
        found = self.find(system, npcommid)
        base = self._folder(system)
        if found is None or base is None:
            return None
        if trophy is None:
            name = SET_ICON
        elif trophies.icon_visible(found, trophy):
            name = f"TROP{trophy:03d}.PNG"
        else:
            return None
        folder = base / npcommid / SHADPS4_ICONS if system == "ps4" else base / npcommid
        data = read_bytes(self.root, folder, name, MAX_ICON_BYTES)
        return data if data is not None and data.startswith(PNG_SIGNATURE) else None

    # ------------------------------------------------------------- the games

    def disc_ids(self, system: str, game: catalog.Game) -> tuple[str, ...]:
        """The NPCommIDs a game carries: a PS3 disc's `PS3_GAME/TROPDIR/<NPCommID>`, a PS4 game
        folder's `sce_sys/npbind.dat`, a PS Vita app folder's `sce_sys/trophy/<NPCommID>`. Read
        once per size and mtime the catalog records for the primary part; () for any other
        system."""
        if system not in trophies.EMULATORS:
            return ()
        part = next((p for p in game.parts if p.path == game.primary), None)
        if part is None:
            return ()
        key = (part.type, part.size, part.mtime)
        with self._lock:
            held = self._discs.get(game.primary)
            if held is not None and held[0] == key:
                return held[1]
            if system == "ps3":
                found = trophies.disc_ids(self._tropdir(part))
            elif system == "psvita":
                found = trophies.disc_ids(self._app_trophies(part))
            else:
                found = self._npbind(part)
            self._discs[game.primary] = (key, found)
            return found

    def _npbind(self, part: catalog.Part) -> tuple[str, ...]:
        if part.type != catalog.DIR:
            return ()
        library = self.root / "library"
        folder = library.joinpath(*part.path.split("/"), NPBIND[0])
        data = read_bytes(self.root, folder, NPBIND[1], trophies.MAX_FILE_BYTES)
        return trophies.parse_npbind(data) if data is not None else ()

    def _app_trophies(self, part: catalog.Part) -> list[str]:
        if part.type != catalog.DIR:
            return []
        parts = (*part.path.split("/"), *VITA_TROPHY)
        return _subfolders(safe_dir(self.root, self.root / "library", parts))

    def _tropdir(self, part: catalog.Part) -> list[str]:
        library = self.root / "library"
        parts = tuple(part.path.split("/"))
        if part.type == catalog.DIR:
            return _subfolders(safe_dir(self.root, library, (*parts, "PS3_GAME", "TROPDIR")))
        path = safe_file(self.root, library, parts)
        if path is None:
            return []
        try:
            opened = open_regular(path)
            if opened is None:
                return []
            with opened[0] as handle:
                return inbox_console_iso.ps3_trophy_folders(handle)
        except OSError:
            return []

    def links(self, games: Sequence[tuple[str, catalog.Game]]) -> trophies.Links:
        """`trophies.links` of the given catalog games."""
        return trophies.links(
            (system, g.id, g.title, self.disc_ids(system, g)) for system, g in games
        )


def _key(held: tuple[Stamp, TrophySet | None]) -> tuple[str, str]:
    found = held[1]
    return (found.system, found.npcommid) if found is not None else ("", "")


def _subfolders(folder: Path | None) -> list[str]:
    """The names of the real folders (not links) in `folder`; [] for None or an unreadable one."""
    if folder is None:
        return []
    try:
        with os.scandir(folder) as found:
            return [e.name for e in found if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def safe_dir(root: Path, base: Path, parts: tuple[str, ...]) -> Path | None:
    """`base/parts` when it is a folder with no link anywhere below `root`; else None."""
    real_root = os.path.realpath(root)
    try:
        below = base.relative_to(root)
    except ValueError:
        return None
    wanted = os.path.join(real_root, *below.parts, *parts)
    if not wanted.startswith(real_root + os.sep) or os.path.realpath(wanted) != wanted:
        return None
    return Path(wanted) if os.path.isdir(wanted) else None
