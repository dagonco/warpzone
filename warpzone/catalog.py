"""The catalog index: games and their parts, derived from a listing of the library (pure).

A game is what the library UI turns on or off; a part is one path below `library/` that the
game needs on a console. This module decides everything that needs no disk (`derive`, the
title key, the search, the JSON encoding of a system file, the merge); `catalog_store.py`
walks the disk and writes the files. See development/design/library-ui.md, "The catalog index".
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from warpzone import dat as datmod
from warpzone import inbox, ra, whitelist
from warpzone.inbox_switch import base_title_id

FORMAT = 1
ID_LENGTH = 16
FILE, DIR = "file", "dir"
UNLISTABLE = "unlistable"
UNVERIFIED = "unverified"  # filed by `inbox` from `_unverified/`: no DAT knows it
# Systems whose games live one level down, in `roms/<system>/roms/` (defined by the whitelist
# model, which also says which paths make up a whole system: `whitelist.system_roots`).
INNER_ROMS = whitelist.SUBROOT_SYSTEMS
# The Switch folders after `roms/switch`: the updates and DLC that a base game claims.
SWITCH_EXTRAS = whitelist.system_roots("switch")[1:]
# Files whose text derive reads (a launcher, a shortcut, a cue sheet).
TEXT_SUFFIXES = (".desktop", ".psvita", ".cue", ".gdi", ".m3u")
SIDECAR_SUFFIXES = (".m3u", ".cue", ".gdi")  # claim order: playlists first
# EmuDeck leaves `systeminfo.txt`, `metadata.txt` and a `readme.txt` ("place your roms here") in
# system folders, and an emulator setup a `roms.txt`; none of them is a game.
JUNK_NAMES = frozenset(
    {"@eaDir", "Thumbs.db", "systeminfo.txt", "metadata.txt", "readme.txt", "roms.txt"}
)


@dataclass(frozen=True)
class Node:
    """One file or folder of the listing: `path` is relative to `library/`, with `/`."""

    path: str
    kind: str  # FILE or DIR
    size: int = 0
    mtime: int = 0  # whole seconds


@dataclass(frozen=True)
class Listing:
    """What derive reads: every node below the system's roots, and the text of the small
    files whose content matters (`TEXT_SUFFIXES`)."""

    nodes: Sequence[Node]
    texts: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Part:
    path: str
    type: str  # FILE or DIR
    size: int
    mtime: int
    files: int | None = None  # DIR only: the count of files below
    sha1: str | None = None  # FILE only: filled in by the store, never by derive


@dataclass(frozen=True)
class Game:
    id: str
    title: str
    key: str
    primary: str
    parts: tuple[Part, ...]
    gamelist: str
    size: int
    added: str | None = None
    dat: str | None = None
    ra: Mapping[str, Any] | None = None
    flags: tuple[str, ...] = ()
    serials: tuple[str, ...] = ()  # the DAT's serials (Redump), when `inbox` identified it


def game_id(primary: str) -> str:
    return hashlib.sha256(primary.encode("utf-8")).hexdigest()[:ID_LENGTH]


# ------------------------------------------------------------------ roots


def system_roots(system: str) -> list[str]:
    """The paths a whole system is whitelisted by, relative to `library/`."""
    return list(whitelist.system_roots(system))


# ------------------------------------------------------------------ title key

_GROUPS = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_SUBTITLE = re.compile(r"\s[-\u2013\u2014]\s|:(?:\s|$)")
_TRAILING_THE = re.compile(r"(?:,\s*|\s+)the\s*$")
_APOSTROPHES = re.compile("['\u2019\u2018\u02bc`]")
_NAME_EXT = re.compile(r"\.[A-Za-z0-9]{1,8}$")
# The double suffixes `inbox` gives a decrypted PS3 image and an Xbox image.
_MARKED_SUFFIXES = (".dec.iso", ".xiso.iso")


def _strip_groups(text: str) -> str:
    while True:
        out = _GROUPS.sub(" ", text)
        if out == text:
            return out
        text = out


def _normalize(text: str, *, strip_groups: bool) -> str:
    if strip_groups:
        text = _strip_groups(text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.category(c).startswith("M")).casefold()
    # The No-Intro form `Legend of Zelda, The - A Link`: a `the` that ends the title or
    # the part before the subtitle goes. It is dealt with before punctuation disappears.
    m = _SUBTITLE.search(text)
    main, rest = (text[: m.start()], text[m.start() :]) if m else (text, "")
    text = _TRAILING_THE.sub("", main.rstrip()) + rest
    text = _APOSTROPHES.sub("", text).replace("&", " and ")
    words = "".join(c if c.isalnum() else " " for c in text).split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def title_key(title: str) -> str:
    """The key that groups the versions of a game across systems (see the design)."""
    return _normalize(title, strip_groups=True) or _normalize(title, strip_groups=False)


# ------------------------------------------------------------------ listing helpers


def is_junk(name: str) -> bool:
    return name.startswith(".") or name in JUNK_NAMES


def _suffix(name: str) -> str:
    return posixpath.splitext(name)[1].lower()


def _stem(name: str) -> str:
    """A file name without its extension (up to eight characters, no spaces), so
    `Mr. Driller` keeps its dot."""
    return _NAME_EXT.sub("", name)


def _title(name: str) -> str:
    """The display title of a file name: its stem, without the format marker of a
    `.dec.iso` or `.xiso.iso` image. See development/design/library-ui.md, "The catalog index"."""
    stem = _stem(name)
    lowered = name.lower()
    for marked in _MARKED_SUFFIXES:
        if lowered.endswith(marked):
            return stem[: len(name) - len(marked)]
    return stem


def unlistable(path: str) -> bool:
    """Whether a path cannot be written as a whitelist line (see "Escaping")."""
    if any(c in path for c in "\n\r\0"):
        return True
    return any(part != part.strip() for part in path.split("/"))


class _Tree:
    """Nodes by parent, and the totals of every folder (size, files, newest mtime)."""

    def __init__(self, nodes: Iterable[Node]) -> None:
        self.nodes: dict[str, Node] = {}
        self.children: dict[str, list[Node]] = {}
        self._size: dict[str, int] = {}
        self._files: dict[str, int] = {}
        self._mtime: dict[str, int] = {}
        for node in nodes:
            self.nodes[node.path] = node
            self.children.setdefault(posixpath.dirname(node.path), []).append(node)
        for kids in self.children.values():
            kids.sort(key=lambda n: n.path)
        for node in self.nodes.values():
            if node.kind == FILE:
                parent = posixpath.dirname(node.path)
                while parent:
                    self._size[parent] = self._size.get(parent, 0) + node.size
                    self._files[parent] = self._files.get(parent, 0) + 1
                    self._mtime[parent] = max(self._mtime.get(parent, 0), node.mtime)
                    parent = posixpath.dirname(parent)

    def kids(self, path: str, kind: str | None = None) -> list[Node]:
        return [
            n
            for n in self.children.get(path, [])
            if not is_junk(posixpath.basename(n.path)) and (kind is None or n.kind == kind)
        ]

    def part(self, path: str) -> Part:
        node = self.nodes[path]
        if node.kind == FILE:
            return Part(path, FILE, node.size, node.mtime)
        return Part(
            path,
            DIR,
            self._size.get(path, 0),
            self._mtime.get(path, node.mtime),
            self._files.get(path, 0),
        )

    def files_under(self, path: str) -> dict[str, str]:
        """Lower-case path -> path of every file below a folder (what a cue can name)."""
        prefix = path + "/"
        return {
            p.lower(): p for p, n in self.nodes.items() if n.kind == FILE and p.startswith(prefix)
        }


def _build(
    tree: _Tree,
    title: str,
    primary: str,
    parts: Sequence[str],
    gamelist: str,
) -> Game:
    built = tuple(tree.part(p) for p in dict.fromkeys(parts))
    flags = (UNLISTABLE,) if any(unlistable(p.path) for p in built) else ()
    return Game(
        id=game_id(primary),
        title=title,
        key=title_key(title),
        primary=primary,
        parts=built,
        gamelist=gamelist,
        size=sum(p.size for p in built),
        flags=flags,
    )


def _gamelist_path(system: str, path: str) -> str:
    base = f"roms/{system}/"
    return "./" + (path[len(base) :] if path.startswith(base) else path)


def _m3u_refs(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and line[0] != "#"]


def _refs(path: str, text: str) -> list[str]:
    suffix = _suffix(path)
    if suffix == ".cue":
        return inbox.cue_refs(text)
    if suffix == ".gdi":
        return inbox.gdi_refs(text)
    return _m3u_refs(text)


# ------------------------------------------------------------------ derivation

_DISC = re.compile(r"\(Disc ([1-9][0-9]*)\)")


def _disc_of(name: str) -> tuple[str, int] | None:
    """(the name without its `(Disc N)` group, N), or None for a name with no such group or
    more than one."""
    found = list(_DISC.finditer(name))
    if len(found) != 1:
        return None
    m = found[0]
    return name[: m.start()] + "\0" + name[m.end() :], int(m.group(1))


def disc_sets(paths: Iterable[str]) -> list[tuple[str, ...]]:
    """The loose discs that make one game, each set in disc order: files of one folder whose
    names differ only in their `(Disc N)` group, discs 1 to N all there (N of 2 or more). See
    development/design/library-ui.md, "How parts are derived"."""
    groups: dict[tuple[str, str], dict[int, str]] = {}
    for path in paths:
        folder, _, name = path.rpartition("/")
        found = _disc_of(name)
        if found is not None:
            groups.setdefault((folder, found[0]), {})[found[1]] = path
    return [
        tuple(discs[n] for n in range(1, len(discs) + 1))
        for discs in groups.values()
        if len(discs) > 1 and set(discs) == set(range(1, len(discs) + 1))
    ]


def is_disc_set(game: Game) -> bool:
    """Whether the game is a set of loose discs (`disc_sets`), its parts the discs."""
    paths = tuple(p.path for p in game.parts)
    return (
        len(paths) > 1 and all(p.type == FILE for p in game.parts) and disc_sets(paths) == [paths]
    )


def _disc_set_title(name: str) -> str:
    """The title of a set of loose discs: the one of disc 1 without its `(Disc 1)` group."""
    title = _title(name)
    m = _DISC.search(title)
    if m is None:
        return title
    return " ".join(x for x in (title[: m.start()].rstrip(), title[m.end() :].lstrip()) if x)


def _mame_set_folders(tree: _Tree, folder: str, files: Sequence[Node]) -> dict[str, str]:
    """Zip path -> path of the folder of its disks (`roms/mame/<set>/` beside `<set>.zip`).
    See development/design/library-ui.md, "How parts are derived"."""
    if folder != "roms/mame":
        return {}
    zips = {
        posixpath.basename(n.path)[: -len(".zip")]: n.path
        for n in files
        if n.path.lower().endswith(".zip")
    }
    return {
        zips[name]: n.path
        for n in tree.kids(folder, DIR)
        if (name := posixpath.basename(n.path)) in zips
    }


def _default_games(tree: _Tree, system: str, listing: Listing, roots: Sequence[str]) -> list[Game]:
    games: list[Game] = []
    claimed: set[str] = set()

    def single(node: Node, title: str, extra: Sequence[str] = ()) -> None:
        parts = [node.path, *extra]
        games.append(_build(tree, title, node.path, parts, _gamelist_path(system, node.path)))

    def visit(folder: str) -> None:
        files = [
            n
            for n in tree.kids(folder, FILE)
            if not n.path.endswith(".part") and n.path not in claimed
        ]
        sidecars = sorted(
            (n for n in files if _suffix(n.path) in SIDECAR_SUFFIXES),
            key=lambda n: (_suffix(n.path) != ".m3u", n.path),
        )
        available = tree.files_under(folder) if sidecars else {}
        for sidecar in sidecars:
            if sidecar.path in claimed:
                continue
            parts = [sidecar.path]
            pending = [sidecar.path]
            while pending:
                current = pending.pop()
                for ref in _refs(current, listing.texts.get(current, "")):
                    found = inbox.resolve_refs(current, [ref], available)
                    if found is None or found[0] in parts or found[0] in claimed:
                        continue
                    parts.append(found[0])
                    if _suffix(found[0]) in SIDECAR_SUFFIXES:
                        pending.append(found[0])
            claimed.update(parts)
            name = posixpath.basename(sidecar.path)
            games.append(
                _build(
                    tree, _title(name), sidecar.path, parts, _gamelist_path(system, sidecar.path)
                )
            )
        set_folders = _mame_set_folders(tree, folder, files) if system == "mame" else {}
        loose = [n.path for n in files if n.path not in claimed and n.path not in set_folders]
        for discs in disc_sets(loose):
            claimed.update(discs)
            title = _disc_set_title(posixpath.basename(discs[0]))
            games.append(_build(tree, title, discs[0], discs, _gamelist_path(system, discs[0])))
        for node in files:
            if node.path not in claimed:
                extra = [set_folders[node.path]] if node.path in set_folders else []
                single(node, _title(posixpath.basename(node.path)), extra)
        taken = set(set_folders.values())
        for node in tree.kids(folder, DIR):
            name = posixpath.basename(node.path)
            lower = name.lower()
            if node.path in taken:
                continue
            if lower.endswith(".m3u") or (system == "ps3" and lower.endswith(".ps3")):
                single(node, name[: name.rfind(".")])
            else:
                visit(node.path)

    for root in roots:
        visit(root)
    return games


PS4_UPDATE_SUFFIX = "-UPDATE"  # `games/<CUSA>-UPDATE/`, see inbox_ps4
_EXEC_GAME = re.compile(r'/games/([^/"\']+)/eboot\.bin["\']?\s*$')


def _ps4_games(tree: _Tree, system: str, listing: Listing) -> list[Game]:
    shortcuts: dict[str, list[str]] = {}
    for node in tree.kids("roms/ps4/shortcuts", FILE):
        if _suffix(node.path) != ".desktop":
            continue
        for line in listing.texts.get(node.path, "").splitlines():
            if line.startswith("Exec="):
                m = _EXEC_GAME.search(line.strip())
                if m:
                    shortcuts.setdefault(m.group(1), []).append(node.path)
                break
    games = []
    folders = tree.kids("roms/ps4/games", DIR)
    names = {posixpath.basename(n.path) for n in folders}
    for node in folders:
        cusa = posixpath.basename(node.path)
        if cusa.endswith(PS4_UPDATE_SUFFIX) and cusa[: -len(PS4_UPDATE_SUFFIX)] in names:
            continue  # the update of a game in the library: a part of that game
        linked = shortcuts.get(cusa, [])
        parts = [node.path]
        if cusa + PS4_UPDATE_SUFFIX in names:
            parts.append(f"{node.path}{PS4_UPDATE_SUFFIX}")
        dlc = f"roms/ps4/dlc/{cusa}"
        if dlc in tree.nodes and tree.nodes[dlc].kind == DIR:
            parts.append(dlc)
        title = _title(posixpath.basename(linked[0])) if linked else cusa
        gamelist = _gamelist_path(system, linked[0] if linked else node.path)
        games.append(_build(tree, title, node.path, [*parts, *linked], gamelist))
    for node in tree.kids("roms/ps4", FILE):  # a .pkg filed without orbis-pkg-util
        if _suffix(node.path) == ".pkg":
            title = _title(posixpath.basename(node.path))
            games.append(
                _build(tree, title, node.path, [node.path], _gamelist_path(system, node.path))
            )
    return games


def _vita_games(tree: _Tree, system: str, listing: Listing) -> list[Game]:
    launchers: dict[str, list[str]] = {}
    for node in tree.kids("roms/psvita", FILE):
        if _suffix(node.path) == ".psvita":
            launchers.setdefault(listing.texts.get(node.path, "").strip(), []).append(node.path)
    games = []
    for node in tree.kids("roms/psvita/app", DIR):
        title_id = posixpath.basename(node.path)
        licence = f"roms/psvita/license/{title_id}"
        parts = [node.path]
        if licence in tree.nodes and tree.nodes[licence].kind == DIR:
            parts.append(licence)
        linked = launchers.get(title_id, [])
        parts.extend(linked)
        title = _title(posixpath.basename(linked[0])) if linked else title_id
        gamelist = _gamelist_path(system, linked[0] if linked else node.path)
        games.append(_build(tree, title, node.path, parts, gamelist))
    return games


_SWITCH_ID = re.compile(r"\[([0-9A-Fa-f]{16})\]")


def _switch_extras(tree: _Tree) -> list[tuple[int, str, set[str]]]:
    """(order, folder, base TitleIDs) of every update and DLC folder."""
    found: list[tuple[int, str, set[str]]] = []
    for order, root in enumerate(SWITCH_EXTRAS):
        bases: dict[str, set[str]] = {n.path: set() for n in tree.kids(root, DIR)}
        prefix = root + "/"
        for path in tree.nodes:
            if not path.startswith(prefix):
                continue
            folder = prefix + path[len(prefix) :].split("/", 1)[0]
            if folder in bases:
                for m in _SWITCH_ID.finditer(posixpath.basename(path)):
                    bases[folder].add(base_title_id(m.group(1).upper()))
        found.extend((order, folder, ids) for folder, ids in sorted(bases.items()))
    return found


def _switch_games(tree: _Tree, system: str, listing: Listing) -> list[Game]:
    extras = _switch_extras(tree)
    games = []
    for node in tree.kids("roms/switch", FILE):
        if node.path.endswith(".part"):
            continue
        ids = [m.group(1).upper() for m in _SWITCH_ID.finditer(posixpath.basename(node.path))]
        base = next((i for i in ids if i.endswith("000")), None)
        parts = [node.path]
        if base:
            parts.extend(folder for _, folder, bases in extras if base in bases)
        title = _title(posixpath.basename(node.path))
        games.append(_build(tree, title, node.path, parts, _gamelist_path(system, node.path)))
    return games


def unclaimed(system: str, listing: Listing) -> list[str]:
    """The update and DLC folders that no base game of the library claims (Switch only)."""
    if system != "switch":
        return []
    tree = _Tree(listing.nodes)
    claimed = {p.path for g in _switch_games(tree, system, listing) for p in g.parts}
    return sorted(folder for _, folder, _ in _switch_extras(tree) if folder not in claimed)


def derive(system: str, listing: Listing) -> list[Game]:
    """The games of one system, sorted by primary path. Pure: `listing` is all it reads."""
    tree = _Tree(listing.nodes)
    if system == "ps4":
        games = _ps4_games(tree, system, listing)
    elif system == "psvita":
        games = _vita_games(tree, system, listing)
    elif system == "switch":
        games = _switch_games(tree, system, listing)
    else:
        games = _default_games(tree, system, listing, system_roots(system))
    unique = {g.id: g for g in games}
    return sorted(unique.values(), key=lambda g: g.primary)


# ------------------------------------------------------------------ merge


def merge(
    previous: Mapping[str, Game],
    derived: Sequence[Game],
    *,
    today: str,
    dat: Mapping[str, str] | None = None,
    serials: Mapping[str, tuple[str, ...]] | None = None,
    unverified: Collection[str] = (),
) -> list[Game]:
    """Derived games plus what only earlier runs and `inbox` know (see "Building and updating
    it" in development/design/library-ui.md).

    `dat` maps the primary path of a game `inbox` just filed to its DAT name, `serials` to the
    DAT's serials. `unverified` lists the primary paths of games `inbox` filed with no DAT
    match; they get the `unverified` flag, which a game keeps until a DAT name is recorded.
    A new game is `added` today; games no longer derived are dropped.
    """
    out = []
    for game in derived:
        old = previous.get(game.id)
        known = {p.path: p for p in old.parts} if old else {}
        parts = []
        for part in game.parts:
            was = known.get(part.path)
            if (
                part.type == FILE
                and part.sha1 is None
                and was is not None
                and was.type == FILE
                and (was.size, was.mtime) == (part.size, part.mtime)
            ):
                part = replace(part, sha1=was.sha1)
            parts.append(part)
        fresh = serials or {}
        found = fresh.get(game.primary) or (old.serials if old else ())
        if is_disc_set(game):  # what `inbox` knows of each disc, as for an `.m3u` folder
            later = (s for p in game.parts[1:] for s in fresh.get(p.path, ()))
            found = tuple(dict.fromkeys((*found, *later)))
        named = game.primary in (dat or {})
        marked = game.primary in unverified or (
            old is not None and UNVERIFIED in old.flags and not named
        )
        out.append(
            replace(
                game,
                flags=(*game.flags, UNVERIFIED) if marked else game.flags,
                parts=tuple(parts),
                added=(old.added if old and old.added else today),
                dat=(dat or {}).get(game.primary) or (old.dat if old else None),
                ra=old.ra if old else None,
                serials=found,
            )
        )
    return out


# ------------------------------------------------------------------ DAT serials


@dataclass(frozen=True)
class SerialIndex:
    """What `catalog --dats` looks games up in: every DAT game, by name and, for a game of
    one rom, by (size, SHA-1) of that rom. Each key holds every distinct serial list it has
    (an empty one for a DAT game without serials)."""

    by_name: Mapping[str, frozenset[tuple[str, ...]]]
    by_rom: Mapping[tuple[int, str], frozenset[tuple[str, ...]]]
    has_serials: bool = False  # whether any DAT game lists a serial

    def __bool__(self) -> bool:
        return self.has_serials


def serial_index(dats: Iterable[datmod.Dat]) -> SerialIndex:
    """The index of the games of `dats`."""
    names: dict[str, set[tuple[str, ...]]] = {}
    roms: dict[tuple[int, str], set[tuple[str, ...]]] = {}
    has_serials = False
    for dat in dats:
        for game in dat.games:
            has_serials = has_serials or bool(game.serials)
            names.setdefault(game.name, set()).add(game.serials)
            if len(game.roms) == 1 and game.roms[0].sha1:
                roms.setdefault((game.roms[0].size, game.roms[0].sha1), set()).add(game.serials)
    return SerialIndex(
        {k: frozenset(v) for k, v in names.items()},
        {k: frozenset(v) for k, v in roms.items()},
        has_serials,
    )


def m3u_disc_names(text: str) -> list[str]:
    """The names of the discs a playlist lists: each entry without its folder and extension,
    which is the DAT game name when `inbox` filed the disc."""
    return [_stem(posixpath.basename(ref.replace("\\", "/"))) for ref in _m3u_refs(text)]


def _answer(options: frozenset[tuple[str, ...]]) -> tuple[str, ...] | None:
    """The one serial list among the options of a key the DAT knows: `()` when it has none,
    None when it has two different ones (no single answer)."""
    listed = {o for o in options if o}
    if not listed:
        return ()
    return next(iter(listed)) if len(listed) == 1 else None


def _identify_file(part: Part, index: SerialIndex, dat: str | None) -> tuple[str, ...] | None:
    """`identify` for one file part: by the stored DAT name, else by SHA-1 and size, else by
    its name without the extension."""
    if dat and dat in index.by_name:
        return _answer(index.by_name[dat])
    if part.sha1:
        options = index.by_rom.get((part.size, part.sha1.lower()))
        found = _answer(options) if options else None
        if found is not None:
            return found
    options = index.by_name.get(_stem(posixpath.basename(part.path)))
    return _answer(options) if options else None


def _union(found: Iterable[tuple[str, ...] | None]) -> tuple[str, ...] | None:
    """The serials of every disc in disc order, or None when one disc is not identified."""
    union: list[str] = []
    for serials in found:
        if serials is None:
            return None
        union.extend(serials)
    return tuple(dict.fromkeys(union))


def identify(game: Game, index: SerialIndex, discs: Sequence[str] = ()) -> tuple[str, ...] | None:
    """The DAT serials of a game by exact identity: the serials when it is identified, `()`
    when it is identified but the DAT lists no serial for it, None when it is not identified
    or the DATs give two different answers. The order of the checks is in
    development/design/library-ui.md, "DAT serials" (`discs`: see `m3u_disc_names`)."""
    if is_disc_set(game):
        return _union(
            _identify_file(part, index, game.dat if n == 0 else None)
            for n, part in enumerate(game.parts)
        )
    if game.dat and game.dat in index.by_name:
        return _answer(index.by_name[game.dat])
    primary = next((p for p in game.parts if p.path == game.primary), None)
    if primary is not None and primary.type == FILE:
        return _identify_file(primary, index, None)
    if discs and game.primary.lower().endswith(".m3u"):
        return _union(_answer(o) if (o := index.by_name.get(name)) else None for name in discs)
    return None


def dat_serials(
    game: Game, index: SerialIndex, discs: Sequence[str] = ()
) -> tuple[str, ...] | None:
    """The serials `identify` finds, or None when there are none to give."""
    return identify(game, index, discs) or None


@dataclass(frozen=True)
class SerialPlan:
    games: tuple[Game, ...]  # all the games given, with the serials filled in
    filled: tuple[str, ...]  # ids of games that got serials (or other ones, with `force`)
    had: tuple[str, ...]  # ids of games left as they were: they have serials already
    no_serial: tuple[str, ...]  # ids of games the DAT knows but lists no serial for
    unmatched: tuple[str, ...]  # ids of games with no serials and no exact DAT match


def fill_serials(
    games: Iterable[Game],
    index: SerialIndex,
    discs: Mapping[str, Sequence[str]],
    *,
    force: bool = False,
) -> SerialPlan:
    """Give the games that have no serials the ones `identify` finds (see "DAT serials" in
    development/design/library-ui.md for `force` and the `no_serial` and `unmatched` counts).
    `discs` maps a game id to its playlist's disc names."""
    out: list[Game] = []
    filled: list[str] = []
    had: list[str] = []
    no_serial: list[str] = []
    unmatched: list[str] = []
    for game in games:
        found = (
            None if game.serials and not force else identify(game, index, discs.get(game.id, ()))
        )
        if game.serials and (not force or not found or found == game.serials):
            had.append(game.id)
        elif found is None:
            unmatched.append(game.id)
        elif not found:
            no_serial.append(game.id)
        else:
            filled.append(game.id)
            game = replace(game, serials=found)
        out.append(game)
    return SerialPlan(tuple(out), tuple(filled), tuple(had), tuple(no_serial), tuple(unmatched))


def pending_hashes(games: Iterable[Game]) -> list[Part]:
    return [p for g in games for p in g.parts if p.type == FILE and p.sha1 is None]


def fill_hashes(games: Sequence[Game], hashes: Mapping[str, str]) -> list[Game]:
    """The games with the sha1 of each file part in `hashes` (by path) filled in."""
    out = []
    for game in games:
        parts = tuple(
            replace(p, sha1=hashes[p.path])
            if p.type == FILE and p.sha1 is None and p.path in hashes
            else p
            for p in game.parts
        )
        out.append(replace(game, parts=parts))
    return out


@dataclass(frozen=True)
class Diff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.changed)


def diff(previous: Mapping[str, Game], games: Sequence[Game]) -> Diff:
    """Game ids that appeared, disappeared or differ."""
    now = {g.id: g for g in games}
    return Diff(
        added=tuple(sorted(set(now) - set(previous))),
        removed=tuple(sorted(set(previous) - set(now))),
        changed=tuple(sorted(i for i in set(now) & set(previous) if now[i] != previous[i])),
    )


# ------------------------------------------------------------------ JSON


def _part_json(part: Part) -> dict[str, Any]:
    out: dict[str, Any] = {
        "path": part.path,
        "type": part.type,
        "size": part.size,
        "mtime": part.mtime,
    }
    if part.type == DIR:
        out["files"] = part.files or 0
    else:
        out["sha1"] = part.sha1
    return out


def _game_json(game: Game) -> dict[str, Any]:
    return {
        "title": game.title,
        "key": game.key,
        "primary": game.primary,
        "parts": [_part_json(p) for p in game.parts],
        "gamelist": game.gamelist,
        "size": game.size,
        "added": game.added,
        "dat": game.dat,
        "ra": dict(game.ra) if game.ra is not None else None,
        "flags": list(game.flags),
        "serials": list(game.serials),
    }


def encode_game(game: Game) -> dict[str, Any]:
    """One game as the system file holds it (the trash manifest keeps it the same way)."""
    return _game_json(game)


def encode(system: str, games: Iterable[Game], updated: str) -> bytes:
    """The bytes of a system file: UTF-8 JSON with sorted keys, so the same catalog always
    gives the same bytes."""
    doc = {
        "format": FORMAT,
        "system": system,
        "updated": updated,
        "games": {g.id: _game_json(g) for g in games},
    }
    return (json.dumps(doc, sort_keys=True, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


@dataclass(frozen=True)
class SystemDoc:
    system: str
    updated: str
    games: dict[str, Game]


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _part_from_json(raw: object) -> Part | None:
    if not isinstance(raw, dict):
        return None
    path, kind = raw.get("path"), raw.get("type")
    size, mtime = _int(raw.get("size")), _int(raw.get("mtime"))
    if not isinstance(path, str) or kind not in (FILE, DIR) or size is None or mtime is None:
        return None
    sha1 = raw.get("sha1")
    return Part(
        path,
        kind,
        size,
        mtime,
        files=_int(raw.get("files")) if kind == DIR else None,
        sha1=sha1 if kind == FILE and isinstance(sha1, str) else None,
    )


def _game_from_json(ident: str, raw: object) -> Game | None:
    if not isinstance(raw, dict):
        return None
    primary, title, gamelist = raw.get("primary"), raw.get("title"), raw.get("gamelist")
    raw_parts = raw.get("parts")
    if not (isinstance(primary, str) and isinstance(title, str) and isinstance(raw_parts, list)):
        return None
    parts = [_part_from_json(p) for p in raw_parts]
    if any(p is None for p in parts) or game_id(primary) != ident:
        return None
    built = tuple(p for p in parts if p is not None)
    added, dat, ra, flags = raw.get("added"), raw.get("dat"), raw.get("ra"), raw.get("flags")
    serials = raw.get("serials")
    return Game(
        id=ident,
        title=title,
        key=title_key(title),
        primary=primary,
        parts=built,
        gamelist=gamelist if isinstance(gamelist, str) else "./" + posixpath.basename(primary),
        size=sum(p.size for p in built),
        added=added if isinstance(added, str) else None,
        dat=dat if isinstance(dat, str) else None,
        ra=ra if isinstance(ra, dict) else None,
        flags=tuple(f for f in flags if isinstance(f, str)) if isinstance(flags, list) else (),
        serials=tuple(x for x in serials if isinstance(x, str))
        if isinstance(serials, list)
        else (),
    )


def decode_game(ident: str, raw: object) -> Game | None:
    """The game `encode_game` made under id `ident`, or None when `raw` is not one (or its id
    is not the one of its primary path)."""
    return _game_from_json(ident, raw)


def decode(data: bytes) -> SystemDoc | None:
    """The system file in `data`, or None when it is not one of this format (a game that
    does not parse is left out; the next run derives it again)."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        return None
    system, updated, raw_games = doc.get("system"), doc.get("updated"), doc.get("games")
    if not isinstance(system, str) or not isinstance(raw_games, dict):
        return None
    games: dict[str, Game] = {}
    for ident, raw in raw_games.items():
        game = _game_from_json(ident, raw)
        if game is not None:
            games[ident] = game
    return SystemDoc(system, updated if isinstance(updated, str) else "", games)


# ------------------------------------------------------------------ RetroAchievements

RA_LIST_FORMAT = 1
RA_LIST_DAYS = 7  # a cached game list younger than this is not downloaded again
RA_GAME_URL = "https://retroachievements.org/game/"
NO_HASH, NO_LIST, NOT_LINKED, LINKED, SUPPORTED = (
    "no-hash",
    "no-list",
    "not-linked",
    "linked",
    "supported",
)
_RA_TIME = "%Y-%m-%dT%H:%M:%SZ"


@dataclass(frozen=True)
class RaTarget:
    """The part RAHasher is run on for a game, as it is on disk now."""

    of: str  # path below library/
    size: int
    mtime: int


def _m3u_first_disc(tree: _Tree, listing: Listing, folder: str) -> Node | None:
    """The first disc of a `<game>.m3u/` folder: the first entry of the playlist inside it
    (the one named like the folder, else the first by name)."""
    playlists = sorted(
        (n for n in tree.kids(folder, FILE) if _suffix(n.path) == ".m3u"),
        key=lambda n: (posixpath.basename(n.path) != posixpath.basename(folder), n.path),
    )
    available = tree.files_under(folder)
    for playlist in playlists:
        for ref in _m3u_refs(listing.texts.get(playlist.path, "")):
            found = inbox.resolve_refs(playlist.path, [ref], available)
            return tree.nodes[found[0]] if found else None
    return None


def ra_targets(system: str, games: Iterable[Game], listing: Listing) -> dict[str, RaTarget]:
    """Game id -> the part to hash for RetroAchievements: the primary part, or the first
    disc of an `.m3u` folder. Only systems in `ra.CONSOLE_IDS` have any; a game with no such
    part (a folder that is not an `.m3u`, a playlist that names nothing) has none."""
    if system not in ra.CONSOLE_IDS:
        return {}
    tree = _Tree(listing.nodes)
    out: dict[str, RaTarget] = {}
    for game in games:
        node = tree.nodes.get(game.primary)
        if node is None:
            continue
        if node.kind == DIR and game.primary.lower().endswith(".m3u"):
            node = _m3u_first_disc(tree, listing, game.primary)
        if node is not None and node.kind == FILE:
            out[game.id] = RaTarget(node.path, node.size, node.mtime)
    return out


def ra_current(game: Game, target: RaTarget) -> bool:
    """Whether the stored RA hash of the game is of the part as it is now."""
    stored = game.ra
    return (
        isinstance(stored, Mapping)
        and isinstance(stored.get("hash"), str)
        and (stored.get("of"), stored.get("size"), stored.get("mtime"))
        == (target.of, target.size, target.mtime)
    )


def ra_pending(games: Iterable[Game], targets: Mapping[str, RaTarget]) -> list[Game]:
    """The games that have a part to hash and no hash of it as it is now."""
    return [g for g in games if g.id in targets and not ra_current(g, targets[g.id])]


def ra_entry(ra_hash: str, target: RaTarget) -> dict[str, Any]:
    return {"hash": ra_hash, "of": target.of, "size": target.size, "mtime": target.mtime}


def with_ra(games: Sequence[Game], entries: Mapping[str, Mapping[str, Any]]) -> list[Game]:
    """The games with the `ra` of each id in `entries` set."""
    return [replace(g, ra=dict(entries[g.id])) if g.id in entries else g for g in games]


@dataclass(frozen=True)
class RaList:
    """The cached game list of one RA console."""

    console: int
    fetched: str  # UTC time, `%Y-%m-%dT%H:%M:%SZ`
    games: Mapping[str, ra.RaGame]  # RA hash -> game


def encode_ra_list(console: int, games: Mapping[str, ra.RaGame], fetched: str) -> bytes:
    doc = {
        "format": RA_LIST_FORMAT,
        "console": console,
        "fetched": fetched,
        "games": {
            h: {"id": g.id, "title": g.title, "achievements": g.achievements, "points": g.points}
            for h, g in games.items()
        },
    }
    return (json.dumps(doc, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def decode_ra_list(data: bytes) -> RaList | None:
    """The list in `data`, or None when it is not a cached list of this format."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("format") != RA_LIST_FORMAT:
        return None
    console, fetched, raw = _int(doc.get("console")), doc.get("fetched"), doc.get("games")
    if console is None or not isinstance(fetched, str) or not isinstance(raw, dict):
        return None
    games: dict[str, ra.RaGame] = {}
    for ra_hash, item in raw.items():
        if not isinstance(item, dict):
            continue
        games[ra_hash] = ra.RaGame(
            str(item.get("title", "?")),
            _int(item.get("achievements")) or 0,
            _int(item.get("id")) or 0,
            _int(item.get("points")) or 0,
        )
    return RaList(console, fetched, games)


def ra_list_fresh(fetched: str, now: datetime) -> bool:
    """Whether a list fetched at `fetched` is younger than `RA_LIST_DAYS`. A time that does
    not parse, or one in the future, counts as stale."""
    try:
        when = datetime.strptime(fetched, _RA_TIME).replace(tzinfo=UTC)
    except ValueError:
        return False
    return timedelta(0) <= now - when < timedelta(days=RA_LIST_DAYS)


@dataclass(frozen=True)
class RaState:
    state: str  # NO_HASH | NO_LIST | NOT_LINKED | LINKED | SUPPORTED
    title: str | None = None  # RA's title for the game, when its hash is in the list
    achievements: int = 0
    points: int = 0
    url: str | None = None


def ra_state(system: str, stored: Mapping[str, Any] | None, lists: Mapping[int, RaList]) -> RaState:
    """The badge state of a game from its stored `ra` and the cached lists (by console id);
    `no-list` comes first (see "RetroAchievements" in development/design/library-ui.md)."""
    console = ra.CONSOLE_IDS.get(system)
    ra_list = lists.get(console) if console is not None else None
    if ra_list is None:
        return RaState(NO_LIST)
    ra_hash = stored.get("hash") if stored else None
    if not isinstance(ra_hash, str):
        return RaState(NO_HASH)
    game = ra_list.games.get(ra_hash.lower())
    if game is None:
        return RaState(NOT_LINKED)
    url = f"{RA_GAME_URL}{game.id}" if game.id else None
    if not game.achievements:
        return RaState(LINKED, game.title, 0, game.points, url)
    return RaState(SUPPORTED, game.title, game.achievements, game.points, url)


# ------------------------------------------------------------------ search


@dataclass(frozen=True)
class Group:
    key: str
    title: str
    games: tuple[tuple[str, Game], ...]  # (system, game)


def search(
    query: str,
    games: Iterable[tuple[str, Game]],
    *,
    names: Mapping[str, str] | None = None,
    limit: int = 100,
) -> list[Group]:
    """Games whose title key or name (`names`, by game id) has, for each word of the query, a
    word that starts with it, grouped by key and ranked (`GET /api/v1/search` in
    development/design/library-ui.md)."""
    wanted = _normalize(query, strip_groups=False)
    words = wanted.split()
    if not words:
        return []
    names = names or {}
    groups: dict[str, list[tuple[str, Game]]] = {}
    for system, game in games:
        have = game.key.split()
        name = names.get(game.id)
        if name:
            have += _normalize(name, strip_groups=False).split()
        if all(any(h.startswith(w) for h in have) for w in words):
            groups.setdefault(game.key, []).append((system, game))

    def rank(key: str) -> tuple[int, str]:
        return (0 if key == wanted else 1 if key.startswith(wanted) else 2, key)

    out = []
    for key in sorted(groups, key=rank)[:limit]:
        members = tuple(sorted(groups[key], key=lambda sg: (sg[0], sg[1].title, sg[1].id)))
        out.append(Group(key, members[0][1].title, members))
    return out
