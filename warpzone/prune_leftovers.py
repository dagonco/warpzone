"""Emulator data of games the hub deleted on purpose: what an emulator kept outside the library
for a game (RPCS3's compiled cache and installed game data), as `[leftovers.*]` in the profile
declares it. The decisions are pure (`gone`, `ids_for`, `plan`); the disk side lists, measures and
removes; `prune` gives the Syncthing answers and prints. See development/design/prune.md,
"Emulator data of deleted games".
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import stat
import struct
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from warpzone import inbox_console_iso, procs, settings_formats
from warpzone.paths import expand_home
from warpzone.probes import DeviceProbes
from warpzone.profiles import Leftovers
from warpzone.report import Reporter

DIR, FILE, LINK, OTHER = "dir", "file", "link", "other"
# Whatever a declaration's `match` says, an id holds no separator, dot or wildcard.
SAFE_ID = re.compile(r"[A-Za-z0-9_-]+")
INDEX_MAX_BYTES = 16 * 1024 * 1024
LINKED_BASE = "reached through a symbolic link"
IS_LINK = "a symbolic link"
NOT_PLAIN = "neither a folder nor a regular file"
IN_SYNCED = "a synced folder is or holds it"
HOLDS_SYNCED = "it holds a synced folder"
TRACKED = "it holds files Syncthing syncs"
CHANGED = "changed since it was inspected"
HELD_ID = "a game the console still holds has this id"
UNKNOWN_HELD = "the id of a game the console still holds cannot be read"

_DQ_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "t": "\t", "n": "\n", "r": "\r", "0": "\0"}
_DQ_HEX = {"x": 2, "u": 4, "U": 8}


@dataclass(frozen=True)
class Listing:
    """A base folder as it was listed: whether its real path is the declared one, and each
    entry's kind (`DIR`, `FILE`, `LINK` or `OTHER`), never following a link."""

    real: bool
    names: Mapping[str, str]


@dataclass(frozen=True)
class Item:
    """One folder or file to remove: what declared it, the id, the game file of the record it
    follows (relative to the library) and its absolute path."""

    emulator: str
    id: str
    game: str
    path: str
    kind: str


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)


# --------------------------------------------------------------------------- pure


def game_matches(patterns: Sequence[str], path: str) -> bool:
    """Whether `path` (relative to the library, `/`) matches a pattern segment by segment, so
    `*` never crosses a `/`; case-sensitive."""
    parts = path.split("/")
    for pattern in patterns:
        wanted = pattern.split("/")
        if len(wanted) == len(parts) and all(
            fnmatch.fnmatchcase(p, w) for p, w in zip(parts, wanted, strict=True)
        ):
            return True
    return False


def hub_deleted(info: Mapping[str, Any] | None) -> bool:
    """Whether a `db/file` answer says the hub deleted the file: `global` deleted, neither
    ignored nor invalid."""
    hub = (info or {}).get("global") or {}
    return bool(hub.get("deleted")) and not hub.get("ignored") and not hub.get("invalid")


def gone(
    rule: Leftovers,
    record: Iterable[str],
    hub: Mapping[str, Mapping[str, Any] | None],
    held: Collection[str],
) -> list[str]:
    """The record's game files whose emulator data may go: the declaration's `games` match,
    the hub deleted them and the console holds no copy after this run."""
    return sorted(
        {
            path
            for path in record
            if game_matches(rule.games, path) and hub_deleted(hub.get(path)) and path not in held
        }
    )


def _double_quoted(body: str) -> str | None:
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == '"':
            return None
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= len(body):
            return None
        code = body[i + 1]
        if code in _DQ_ESCAPES:
            out.append(_DQ_ESCAPES[code])
            i += 2
            continue
        width = _DQ_HEX.get(code)
        digits = body[i + 2 : i + 2 + width] if width else ""
        if not width or len(digits) != width or not re.fullmatch(r"[0-9A-Fa-f]+", digits):
            return None
        value = int(digits, 16)
        if value > 0x10FFFF:
            return None
        out.append(chr(value))
        i += 2 + width
    return "".join(out)


def _scalar(raw: str) -> str | None:
    """A YAML scalar as the settings handler gives it, unquoted strictly; None when in doubt."""
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return _double_quoted(raw[1:-1])
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        body = raw[1:-1]
        if body.replace("''", "").count("'"):
            return None
        return body.replace("''", "'")
    if not raw or raw[0] in "\"'" or " #" in raw or raw.startswith("#"):
        return None
    return raw


def parse_index(text: str, fmt: str) -> dict[str, str]:
    """An emulator's index, id -> game path. `yaml-flat` is the only format: one `key: value`
    per line, read by the settings handler, which leaves out a key whose value spans lines, is
    nested or is given twice; a quoted value is unquoted strictly. Anything doubtful is left
    out, so it can only give fewer ids."""
    if fmt != "yaml-flat":
        return {}
    found = settings_formats.handler("yaml-flat").read(text).values
    index: dict[str, str] = {}
    for key, raw in found.items():
        value = _scalar(raw) if isinstance(raw, str) else None
        if value:
            index[key] = value
    return index


def ids_for(index: Mapping[str, str], game: str, roots: Collection[str], match: str) -> list[str]:
    """The id the index gives the game file `game` (relative to the library), when exactly one
    id maps to `<root>/<game>` for one of `roots`, normalised, and it is a safe id that fully
    matches `match`; otherwise none."""
    wanted = {os.path.normpath(os.path.join(root, game)) for root in roots}
    ids = [key for key, path in index.items() if os.path.normpath(path) in wanted]
    if len(ids) != 1:
        return []
    found = ids[0]
    if SAFE_ID.fullmatch(found) is None or re.fullmatch(match, found) is None:
        return []
    return ids


def _split(template: str, home: str) -> tuple[str, str]:
    """(base folder, last component) of a path template, `~` expanded."""
    full = expand_home(template, Path(home))
    base, last = full.rsplit("/", 1)
    return os.path.normpath(base), last


def bases(rule: Leftovers, home: str) -> list[str]:
    """The base folders of the declaration's templates, in order, once each."""
    return list(dict.fromkeys(_split(t, home)[0] for t in rule.paths))


def _within(path: str, folder: str) -> bool:
    """Whether `path` is `folder` or below it (both absolute and normalised)."""
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _refusal(
    path: str, protected: Collection[str], inspected: Mapping[str, Collection[str]]
) -> str | None:
    for folder in protected:
        if _within(path, folder):
            return IN_SYNCED
        if _within(folder, path):
            return HOLDS_SYNCED
    for root, tracked in inspected.items():
        if _within(root, path):
            return HOLDS_SYNCED
        if _within(path, root):
            rel = path[len(root.rstrip("/")) + 1 :]
            if any(t == rel or t.startswith(rel + "/") for t in tracked):
                return TRACKED
    return None


def plan(
    rule: Leftovers,
    *,
    record: Iterable[str],
    hub: Mapping[str, Mapping[str, Any] | None],
    held: Collection[str],
    index: Mapping[str, str],
    roots: Collection[str],
    home: str,
    listings: Mapping[str, Listing],
    protected: Collection[str],
    inspected: Mapping[str, Collection[str]],
    present: Collection[str] | None = frozenset(),
) -> Plan:
    """What to remove for one declaration, and what is kept and why.

    `record` holds the unexpired paths of the record of deleted games, `hub` their `db/file`
    answers, `held` the ones the console still holds after this run, `index` the emulator's
    index, `roots` the library root as configured and as resolved, `listings` each existing base
    folder, `protected` the real paths of the folders never touched, and `inspected` each
    whitelisted root this run walked with the paths Syncthing tracks there. `present` holds the
    ids of the games the console still holds, read with the declaration's `held_id`, or None
    when one of them could not be read (then every id is kept). All paths are absolute and
    normalised."""
    result = Plan()
    seen: set[str] = set()
    for game in gone(rule, record, hub, held):
        for found in ids_for(index, game, roots, rule.match):
            for template in rule.paths:
                base, last = _split(template, home)
                listing = listings.get(base)
                if listing is None:
                    continue
                pattern = last.replace("{id}", found)
                for name, kind in sorted(listing.names.items()):
                    path = f"{base}/{name}"
                    if path in seen or not fnmatch.fnmatchcase(name, pattern):
                        continue
                    seen.add(path)
                    why = (
                        LINKED_BASE
                        if not listing.real
                        else IS_LINK
                        if kind == LINK
                        else NOT_PLAIN
                        if kind not in (DIR, FILE)
                        else _refusal(path, protected, inspected) or _held(rule, found, present)
                    )
                    if why is not None:
                        result.kept.append((path, why))
                    else:
                        result.items.append(Item(rule.key, found, game, path, kind))
    return result


def _held(rule: Leftovers, found: str, present: Collection[str] | None) -> str | None:
    if rule.held_id is None:
        return None
    if present is None:
        return UNKNOWN_HELD
    return HELD_ID if found in present else None


# --------------------------------------------------------------------------- the disk


def read_held_id(reader: str, f: BinaryIO) -> str | None:
    """The id of a game file the console holds, read with `reader` (`[leftovers.*] held_id`);
    None when it cannot be read. `ps3-param-sfo` reads the TITLE_ID of a PS3 disc image from a
    few sectors, never the whole file."""
    if reader != "ps3-param-sfo":
        return None
    try:
        return inbox_console_iso.ps3_title_id(f) or None
    except (OSError, ValueError, struct.error):
        return None


def _game_paths(root: str, pattern: str) -> list[str] | None:
    """The paths below `root` that match a `games` pattern segment by segment, without following
    a link to a folder; None when a folder on the way cannot be listed."""
    current = [""]
    segments = pattern.split("/")
    for depth, segment in enumerate(segments):
        last = depth == len(segments) - 1
        following: list[str] = []
        for rel in current:
            try:
                with os.scandir(os.path.join(root, rel) if rel else root) as entries:
                    for entry in entries:
                        if not fnmatch.fnmatchcase(entry.name, segment):
                            continue
                        if last or entry.is_dir(follow_symlinks=False):
                            following.append(f"{rel}/{entry.name}" if rel else entry.name)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                return None
        current = following
    return current


def held_ids(rule: Leftovers, root: str, exclude: Collection[str]) -> set[str] | None:
    """The ids of the game files the console holds that the declaration's `games` match (the
    paths in `exclude` left out), read with its `held_id`; None when one cannot be read."""
    if rule.held_id is None:
        return set()
    found: set[str] = set()
    for pattern in rule.games:
        paths = _game_paths(root, pattern)
        if paths is None:
            return None
        for rel in paths:
            if rel in exclude:
                continue
            full = os.path.join(root, rel)
            try:
                st = os.lstat(full)
                if stat.S_ISDIR(st.st_mode):
                    continue
                if not stat.S_ISREG(st.st_mode):
                    return None
                with open(full, "rb") as f:
                    value = read_held_id(rule.held_id, f)
            except OSError:
                return None
            if value is None:
                return None
            found.add(value)
    return found


def read_index(path: str, fmt: str) -> dict[str, str] | None:
    """The emulator's index, or None when it is missing or cannot be read."""
    try:
        with open(path, "rb") as f:
            data = f.read(INDEX_MAX_BYTES + 1)
    except OSError:
        return None
    if len(data) > INDEX_MAX_BYTES:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return parse_index(text, fmt)


def base_is_real(base: str) -> bool:
    """Whether `base` is a folder reached through no symbolic link."""
    return os.path.realpath(base) == os.path.normpath(base) and os.path.isdir(base)


def _kind(st: os.stat_result) -> str:
    if stat.S_ISLNK(st.st_mode):
        return LINK
    if stat.S_ISDIR(st.st_mode):
        return DIR
    return FILE if stat.S_ISREG(st.st_mode) else OTHER


def list_base(base: str) -> Listing | None:
    """The entries of a base folder and their kinds, or None when it is not a folder."""
    if not os.path.isdir(base):
        return None
    names: dict[str, str] = {}
    try:
        with os.scandir(base) as entries:
            for entry in entries:
                try:
                    names[entry.name] = _kind(entry.stat(follow_symlinks=False))
                except OSError:
                    names[entry.name] = OTHER
    except OSError:
        return None
    return Listing(base_is_real(base), names)


def measure(path: str) -> tuple[int, tuple[int, int, str]]:
    """The bytes of the regular files at or below `path`, never following a link, and the
    identity of `path` (device, inode, kind)."""
    st = os.lstat(path)
    identity = (st.st_dev, st.st_ino, _kind(st))
    if not stat.S_ISDIR(st.st_mode):
        return (st.st_size if stat.S_ISREG(st.st_mode) else 0), identity
    total = 0
    pending = [path]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        inner = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(inner.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(inner.st_mode):
                        total += inner.st_size
        except OSError:
            continue
    return total, identity


@dataclass
class Found:
    item: Item
    size: int
    identity: tuple[int, int, str]


@dataclass
class EmulatorReport:
    """One declaration in one prune run: what it would remove, what it keeps and what it did."""

    rule: Leftovers
    found: list[Found] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)
    deleted: int = 0
    deleted_bytes: int = 0
    failed: int = 0
    postponed: bool = False
    present: set[str] | None = field(default_factory=set)  # held ids seen when inspected

    @property
    def bytes(self) -> int:
        return sum(f.size for f in self.found)

    @property
    def games(self) -> int:
        return len({f.item.game for f in self.found})


def roots_of(root: str) -> set[str]:
    return {os.path.normpath(root), os.path.realpath(root)}


def inspect(
    rules: Iterable[Leftovers],
    *,
    root: str,
    record: Collection[str],
    hub_info: Callable[[str], Mapping[str, Any] | None],
    trashed: Collection[str],
    home: str,
    protected: Collection[str],
    inspected: Mapping[str, Collection[str]],
) -> list[EmulatorReport]:
    """What each declaration would remove, for the record's paths: `trashed` are the copies
    this run deletes itself (rule 4b), which count as gone."""
    reports: list[EmulatorReport] = []
    for rule in rules:
        report = EmulatorReport(rule)
        reports.append(report)
        games = [p for p in record if game_matches(rule.games, p)]
        held = {p for p in games if p not in trashed and os.path.lexists(os.path.join(root, p))}
        candidates = [p for p in games if p not in held]
        if not candidates:
            continue
        index = read_index(expand_home(rule.index, Path(home)), rule.index_format)
        if not index:
            continue
        hub = {p: hub_info(p) for p in candidates}
        listings = {b: found for b in bases(rule, home) if (found := list_base(b)) is not None}
        report.present = held_ids(rule, root, set(trashed))
        decided = plan(
            rule,
            record=candidates,
            hub=hub,
            held=held,
            index=index,
            roots=roots_of(root),
            home=home,
            listings=listings,
            protected=protected,
            inspected=inspected,
            present=report.present,
        )
        report.kept = decided.kept
        for item in decided.items:
            try:
                size, identity = measure(item.path)
            except OSError as exc:
                report.kept.append((item.path, f"cannot be read: {exc.strerror or exc}"))
                continue
            report.found.append(Found(item, size, identity))
    return reports


def _still_removable(
    found: Found,
    rule: Leftovers,
    *,
    root: str,
    home: str,
    hub_info: Callable[[str], Mapping[str, Any] | None],
) -> bool:
    """The re-checks right before one removal: the hub still has the game deleted, the console
    holds no copy, the index still gives the id, the base is still reached through no link and
    the item is the one inspected."""
    item = found.item
    if not hub_deleted(hub_info(item.game)) or os.path.lexists(os.path.join(root, item.game)):
        return False
    index = read_index(expand_home(rule.index, Path(home)), rule.index_format) or {}
    if ids_for(index, item.game, roots_of(root), rule.match) != [item.id]:
        return False
    if not base_is_real(os.path.dirname(item.path)):
        return False
    try:
        st = os.lstat(item.path)
    except OSError:
        return False
    return (st.st_dev, st.st_ino, _kind(st)) == found.identity and found.identity[2] in (DIR, FILE)


def _remove(found: Found) -> None:
    if found.identity[2] == DIR:
        if not shutil.rmtree.avoids_symlink_attacks:
            raise OSError("this system cannot remove a folder without following links")
        shutil.rmtree(found.item.path)
    else:
        os.unlink(found.item.path)


def apply(
    reports: Iterable[EmulatorReport],
    *,
    root: str,
    home: str,
    hub_info: Callable[[str], Mapping[str, Any] | None],
    still_safe: Callable[[], str | None],
    probes: DeviceProbes,
    rep: Reporter,
    shown: Callable[[str], str],
) -> None:
    """Remove what each report found, checking everything again right before each removal.
    `still_safe` says why the library folder or the record no longer holds; it stops the rest."""
    for report in reports:
        if not report.found:
            continue
        key = report.rule.key
        try:
            busy = procs.running(report.rule.process, proc=probes.proc, exe=True)
        except procs.NoProc:
            rep.warn(
                f"{key}: cannot tell whether it is running (no /proc), so its data of deleted "
                "games was left alone"
            )
            report.postponed = True
            continue
        if busy:
            rep.out(f"{key}: running, its data of deleted games waits for the next run")
            report.postponed = True
            continue
        now = held_ids(report.rule, root, ())
        present = None if now is None or report.present is None else now | report.present
        for found in report.found:
            held = _held(report.rule, found.item.id, present)
            if held is not None:
                report.failed += 1
                rep.warn(f"{key}: kept {shown(found.item.path)} ({held})")
                continue
            why = still_safe()
            if why is not None:
                rep.warn(f"{key}: stopped deleting: {why}")
                report.failed += len(report.found) - report.deleted - report.failed
                break
            try:
                if not _still_removable(
                    found, report.rule, root=root, home=home, hub_info=hub_info
                ):
                    report.failed += 1
                    rep.warn(f"{key}: kept {shown(found.item.path)} ({CHANGED})")
                    continue
                _remove(found)
            except OSError as exc:
                report.failed += 1
                rep.warn(f"{key}: cannot delete {shown(found.item.path)}: {exc}")
                continue
            report.deleted += 1
            report.deleted_bytes += found.size
