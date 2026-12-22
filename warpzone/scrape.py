"""Scraping game metadata and media with Skyscraper: the pure decisions.

Which games to scrape (`select`), the Skyscraper command lines, the reading of its output, the
merge plan for the hub's gamelists and media, the not-found and incomplete memories and the
report lines. No filesystem and no subprocess here: the disk and the tool are in `scrape_io`.
See development/design/scrape.md.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from enum import Enum
from pathlib import Path, PurePath
from typing import Any, Literal

from warpzone import artwork, gamelist, whitelist
from warpzone.catalog import DIR, FILE, Game, Part
from warpzone.errors import UsageError

# The version the flags below were tested with.
SKYSCRAPER_VERSION = "3.21.1"

# ES-DE systems whose folder is also Skyscraper's platform name (checked against Skyscraper's
# `peas.json`; "Systems and platforms" in development/design/scrape.md says what is left out).
_SAME_NAME: tuple[str, ...] = (
    "3do",
    "amiga",
    "amstradcpc",
    "apple2",
    "apple2gs",
    "arcadia",
    "arduboy",
    "atari2600",
    "atari5200",
    "atari7800",
    "atari800",
    "atarijaguar",
    "atarijaguarcd",
    "atarilynx",
    "atarist",
    "atomiswave",
    "bbcmicro",
    "c64",
    "cdtv",
    "channelf",
    "coco",
    "crvision",
    "dragon32",
    "dreamcast",
    "fds",
    "fm7",
    "fmtowns",
    "gameandwatch",
    "gamecom",
    "gamegear",
    "gb",
    "gba",
    "gbc",
    "gc",
    "gmaster",
    "intellivision",
    "macintosh",
    "mame",
    "mastersystem",
    "megadrive",
    "megaduck",
    "moto",
    "msx",
    "msx2",
    "n64",
    "n64dd",
    "naomi",
    "nds",
    "neogeo",
    "neogeocd",
    "nes",
    "ngp",
    "ngpc",
    "oric",
    "palm",
    "pc88",
    "pc98",
    "pcengine",
    "pcenginecd",
    "pcfx",
    "pico8",
    "plus4",
    "pokemini",
    "ps2",
    "ps3",
    "ps4",
    "psp",
    "psvita",
    "psx",
    "pv1000",
    "samcoupe",
    "saturn",
    "scv",
    "sega32x",
    "segacd",
    "sg-1000",
    "snes",
    "supervision",
    "switch",
    "ti99",
    "tic80",
    "trs-80",
    "vectrex",
    "vic20",
    "videopac",
    "vircon32",
    "virtualboy",
    "vsmile",
    "wii",
    "wiiu",
    "wonderswan",
    "wonderswancolor",
    "x1",
    "x68000",
    "xbox",
    "xbox360",
    "zmachine",
    "zx81",
    "zxspectrum",
)

# ES-DE systems whose platform has another name, or that share one with a base system (a
# regional variant, or a family Skyscraper lists as aliases of one platform).
_OTHER_NAME: dict[str, str] = {
    "amiga1200": "amiga",
    "amiga600": "amiga",
    "amigacd32": "cd32",
    "astrocde": "astrocade",
    "cdimono1": "cdi",
    "colecovision": "coleco",
    "famicom": "nes",
    "genesis": "megadrive",
    "mark3": "mastersystem",
    "megacd": "segacd",
    "megacdjp": "segacd",
    "megadrivejp": "megadrive",
    "msx1": "msx",
    "msxturbor": "msx2",
    "n3ds": "3ds",
    "naomigd": "naomi",
    "neogeocdjp": "neogeocd",
    "odyssey2": "videopac",
    "saturnjp": "saturn",
    "sega32xjp": "sega32x",
    "sega32xna": "sega32x",
    "sfc": "snes",
    "snesna": "snes",
    "supergrafx": "pcengine",
    "tanodragon": "dragon32",
    "tg-cd": "pcenginecd",
    "tg16": "pcengine",
    "to8": "moto",
    # The MAME-set systems with no platform of their own: Skyscraper lists each as an alias of
    # `mame`, and `arcade` is the same ScreenScraper system (75) as `mame`.
    **dict.fromkeys(
        (
            "arcade",
            "cps",
            "cps1",
            "cps2",
            "cps3",
            "fba",
            "fbneo",
            "mame-advmame",
            "model2",
            "model3",
            "stv",
        ),
        "mame",
    ),
}

# Hub system folder -> Skyscraper platform name.
PLATFORMS: dict[str, str] = {**{name: name for name in _SAME_NAME}, **_OTHER_NAME}

# The folder below a system folder that the frontend reads as the system's own (see "Systems and
# platforms" in development/design/scrape.md). The hub has no system list, so this is the hub's
# copy of `artwork.FrontendSystem.base`.
FRONTEND_BASES: dict[str, str] = {
    **{system: "roms/" for system in whitelist.SUBROOT_SYSTEMS},
    "ps4": "shortcuts/",
}
# The systems whose game is a folder and whose gamelist entry is a launcher file in another place
# (`catalog._ps4_games`, `_vita_games`): what Skyscraper is given is that file, and a game with no
# launcher is not in the frontend at all.
LAUNCHER_SYSTEMS: frozenset[str] = frozenset({"ps4", "psvita"})

# The hub's media kinds a scrape fills (`titlescreens` and `physicalmedia` are not available
# from Skyscraper's ScreenScraper module) and the extensions the library UI reads for each.
MEDIA_KINDS: tuple[str, ...] = (
    "covers",
    "screenshots",
    "miximages",
    "marquees",
    "3dboxes",
    "backcovers",
    "videos",
)
IMAGE_EXTENSIONS: tuple[str, ...] = ("png", "jpg", "jpeg")
VIDEO_EXTENSIONS: tuple[str, ...] = ("mp4", "webm")
KIND_EXTENSIONS: dict[str, tuple[str, ...]] = {
    kind: VIDEO_EXTENSIONS if kind == "videos" else IMAGE_EXTENSIONS for kind in MEDIA_KINDS
}

# A game ScreenScraper did not know is not asked for again for this many days (same size).
NOT_FOUND_DAYS = 30
# The ES-DE tag that keeps a game out of scraping.
NO_MULTISCRAPE = "nomultiscrape"
# Games per Skyscraper call.
BATCH_SIZE = 100
# Seconds a game is assumed to cost in a time budget (see "Quota and time budget" in
# development/design/scrape-unattended.md).
EST_SECONDS_PER_GAME = 18


def batch_fits(now: float, deadline: float, games: int) -> bool:
    """Whether a batch of `games` is expected to end by `deadline` (the same clock as `now`)."""
    return now + games * EST_SECONDS_PER_GAME <= deadline


def choose_systems(requested: Sequence[str] | None) -> list[str]:
    """The systems a `scrape` run goes through: the ones named (once each, in the order
    given) or every scraped system. `UsageError` for a name that is not scraped."""
    if not requested:
        return sorted(PLATFORMS)
    chosen: list[str] = []
    for name in requested:
        if name not in PLATFORMS:
            raise UsageError(f"--system {name}: not a system warpzone scrapes")
        if name not in chosen:
            chosen.append(name)
    return chosen


# ------------------------------------------------------------------ select


@dataclass(frozen=True)
class NotFound:
    """A record of `scrape-not-found.json`: the size the file had and the day it was tried."""

    size: int
    tried: date


@dataclass(frozen=True)
class Pick:
    """A game to scrape. `has_entry` is False when the hub gamelist has no entry for it;
    `missing` lists the media kinds (in `MEDIA_KINDS` order) the hub has no file of; `bare` is
    whether its entry has none of the `TEXT_FIELDS`."""

    game: Game
    has_entry: bool
    missing: tuple[str, ...]
    bare: bool = False


@dataclass(frozen=True)
class Selection:
    """What `select` decided: the games to scrape and how many it left out because ScreenScraper
    did not know them recently."""

    picks: tuple[Pick, ...]
    skipped_not_found: int = 0


def is_placed(game: Game, placed: Collection[str]) -> bool:
    """Whether a catalog game is one of the entries `inbox` placed, given as library paths
    (`roms/<system>/<name>`): the game's primary file is the entry, or lies inside it (the
    primary of an `.m3u` folder is the playlist in it), or the entry is one of the game's
    parts or lies inside one (a PS4 update folder, a DLC folder or a Vita licence is placed
    for a game that is already there)."""
    paths = {game.primary, *(part.path for part in game.parts)}
    return any(
        q == p or q.startswith(p + "/") or p.startswith(q + "/") for p in placed for q in paths
    )


def entry_part(game: Game) -> Part | None:
    """The part of a game its gamelist path names: the one whose path ends with the path
    (below `./`), the primary first, else the primary. A PS4 or Vita game's primary is its
    folder and its gamelist path names the launcher file."""
    rel = artwork.relative(game.gamelist)
    ordered = sorted(game.parts, key=lambda p: p.path != game.primary)
    if rel is not None:
        for part in ordered:
            if part.path.endswith("/" + rel):
                return part
    return next((p for p in ordered if p.path == game.primary), None)


def frontend_games(system: str, games: Iterable[Game]) -> list[Game]:
    """The games of a system as the frontend lists them, for a scrape: `gamelist` shifted to the
    folder the frontend reads (`FRONTEND_BASES`), without the games it does not list (outside
    that folder, or with no launcher file for `LAUNCHER_SYSTEMS`). Everything else about a
    game is as in the catalog. See development/design/scrape.md, "Systems and platforms"."""
    base = FRONTEND_BASES.get(system, "")
    found: list[Game] = []
    for game in games:
        rel = artwork.relative(game.gamelist)
        if rel is None:
            found.append(game)  # staging reports it
            continue
        if system in LAUNCHER_SYSTEMS:
            part = entry_part(game)
            if part is None or part.type != FILE:
                continue
        if base:
            if not rel.startswith(base) or len(rel) == len(base):
                continue
            game = replace(game, gamelist="./" + rel[len(base) :])
        found.append(game)
    return found


def staged_name(name: str, real_parts: Sequence[str]) -> str:
    """The name a game is staged under: its `gamelist` path `name`, except that one in a folder
    exactly one level below the system folder gets the real folder above that one in front
    (`Dir/Game.cue` of `roms/psx/Dir/Game.cue` is staged as `psx/Dir/Game.cue`). See
    development/design/scrape.md, "Flow", step "Stage"."""
    rel = name.split("/")
    if len(rel) == 2 and len(real_parts) >= 3 and list(real_parts[-2:]) == rel:
        return f"{real_parts[-3]}/{name}"
    return name


def media_stem(game: Game) -> str:
    """The name the hub's media files of a game have, without kind folder and extension.

    It is the gamelist path without `./` and without its extension, except that a folder (an
    `.m3u` folder, a PS3 `.ps3` folder) keeps its whole name, as the library UI reads it.
    """
    rel = artwork.relative(game.gamelist) or game.gamelist
    part = entry_part(game)
    if part is not None and part.type == DIR:
        return rel
    return posixpath.splitext(rel)[0]


def _has_media(media: Collection[str], kind: str, stem: str) -> bool:
    return any(f"{kind}/{stem}.{ext}" in media for ext in KIND_EXTENSIONS[kind])


def _entries_by_path(
    entries: Sequence[artwork.Entry], tags: Collection[str] = ("game", "folder")
) -> dict[str, artwork.Entry]:
    """The entries of the kinds in `tags` (`<game>` and `<folder>`) by their path below the
    system folder (`./` removed); the first one wins and a path that is not a plain relative path
    is left out."""
    by_path: dict[str, artwork.Entry] = {}
    for item in entries:
        rel = artwork.relative(item.path)
        if rel is not None and item.tag in tags:
            by_path.setdefault(rel, item)
    return by_path


def _known_recently(
    game: Game, not_found: Mapping[str, NotFound], today: date, retry_not_found: bool
) -> bool:
    record = not_found.get(game.gamelist)
    if record is None or retry_not_found or record.size != game.size:
        return False
    return (today - record.tried).days < NOT_FOUND_DAYS


def select(
    games: Sequence[Game],
    entries: Sequence[artwork.Entry],
    media: Collection[str],
    *,
    not_found: Mapping[str, NotFound] | None = None,
    today: date,
    retry_not_found: bool = False,
) -> Selection:
    """The games of one system that a scrape should try, in the order given.

    `entries` are the hub gamelist's entries (`artwork.parse_gamelist`); `media` holds the
    paths of the hub's media files below the system's media folder in lower-case-extension
    form, `<kind>/<stem>.<ext>` with `/` (a file in another extension of the kind counts as
    present). A game is picked when it has no entry, or has one that is not marked
    `<nomultiscrape>` and lacks a file of a kind in `MEDIA_KINDS` or is bare (`is_bare`). A
    game in `not_found` (keyed by gamelist path) that is still within `NOT_FOUND_DAYS` is left
    out and counted, unless `retry_not_found`. See development/design/scrape.md, "Flow" and
    "The cache".
    """
    by_path = _entries_by_path(entries)
    records = not_found or {}
    picks: list[Pick] = []
    skipped = 0
    for game in games:
        entry = by_path.get(artwork.relative(game.gamelist) or "")
        if entry is not None and entry.fields.get(NO_MULTISCRAPE, "").lower() == "true":
            continue
        stem = media_stem(game)
        missing = tuple(k for k in MEDIA_KINDS if not _has_media(media, k, stem))
        bare = entry is not None and is_bare(entry)
        if entry is not None and not missing and not bare:
            continue
        if _known_recently(game, records, today, retry_not_found):
            skipped += 1
            continue
        picks.append(Pick(game, entry is not None, missing, bare))
    return Selection(tuple(picks), skipped)


def render_dry_run(system: str, selection: Selection) -> str:
    """What `scrape --dry-run` prints for a system (no trailing newline): the games a run would
    scrape, split into "no entry", "missing media" with the kinds and "bare entry"."""
    picks = selection.picks
    noun = "game" if len(picks) == 1 else "games"
    lines = [f"scrape: {system}: would scrape {len(picks)} {noun}"]
    for pick in picks:
        name = artwork.relative(pick.game.gamelist) or pick.game.gamelist
        if not pick.has_entry:
            lines.append(f"  {'no entry':<13}  {name}")
            continue
        if pick.missing:
            lines.append(f"  {'missing media':<13}  {name}: {', '.join(pick.missing)}")
        if pick.bare:
            lines.append(f"  {'bare entry':<13}  {name}")
    if selection.skipped_not_found:
        lines.append(
            f"  skipped {selection.skipped_not_found} not found in the last {NOT_FOUND_DAYS} days"
        )
    return "\n".join(lines)


def render_dry_totals(selections: Mapping[str, Selection]) -> str:
    """The last line of `scrape --dry-run`: the totals over every system."""
    picks = [p for sel in selections.values() for p in sel.picks]
    entryless = sum(1 for p in picks if not p.has_entry)
    bare_only = sum(1 for p in picks if p.has_entry and not p.missing)
    systems = sum(1 for sel in selections.values() if sel.picks)
    noun = "game" if len(picks) == 1 else "games"
    parts = f"{entryless} with no entry, {len(picks) - entryless - bare_only} missing media"
    if bare_only:
        parts += f", {bare_only} with a bare entry"
    return (
        f"scrape: would scrape {len(picks)} {noun} in {systems} "
        f"{'system' if systems == 1 else 'systems'} ({parts})"
    )


# ------------------------------------------------------------------ command lines

Step = Literal["gather", "main", "box"]
GATHER: Step = "gather"
MAIN: Step = "main"
BOX: Step = "box"

# The artwork files warpzone ships in `warpzone/data/skyscraper/`.
ARTWORK_ESDE = "artwork-esde.xml"
ARTWORK_3DBOX = "artwork-3dbox.xml"

_FLAGS: dict[str, tuple[str, ...]] = {
    GATHER: ("onlymissing", "videos", "backcovers", "unattend", "nohints"),
    MAIN: (
        "miximages",
        "videos",
        "backcovers",
        "theinfront",
        "nobrackets",
        "relative",
        "unattend",
        "nohints",
    ),
    BOX: ("theinfront", "nobrackets", "relative", "unattend", "nohints"),
}


# Extensions Skyscraper's platform does not list but warpzone stages (`--addext`), by Skyscraper
# platform. Its `3ds` platform lists only `*.3ds` and `*.cci`, so Azahar's compressed image would
# be skipped, and a batch that names it is refused as not found; its `ps4` platform lists no
# `.desktop`, the launcher a PS4 game is staged as; its `switch` platform lists no `.nup`.
EXTRA_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "3ds": ("*.zcci",),
    "ps4": ("*.desktop",),
    "switch": ("*.nup",),
}


def skyscraper_args(
    step: Step,
    platform: str,
    *,
    input_dir: str | PurePath,
    batch: str | PurePath,
    gamelist_dir: str | PurePath | None = None,
    media_dir: str | PurePath | None = None,
    artwork_file: str | PurePath | None = None,
    region: str | None = None,
    language: str | None = None,
) -> list[str]:
    """The arguments of one Skyscraper call (without the program), for `step`: `gather` fills
    Skyscraper's cache from ScreenScraper; `main` and `box` generate the gamelist
    (`gamelist_dir`) and media (`media_dir`) of the batch from the cache with `artwork_file`.
    `region` and `language` go on the gather only. No credential option can be built here.
    See development/design/scrape.md, "What warpzone passes", "Language and region" and
    "Credentials".
    """
    if step not in _FLAGS:
        raise ValueError(f"unknown step {step!r}")
    head = ["-p", platform]
    tail = ["--includefrom", str(batch), "--flags", ",".join(_FLAGS[step])]
    if platform in EXTRA_EXTENSIONS:
        # one value, extensions separated by a space (Skyscraper's own syntax)
        tail = ["--addext", " ".join(EXTRA_EXTENSIONS[platform]), *tail]
    if step == GATHER:
        choice = [
            *(["--region", region] if region else []),
            *(["--lang", language] if language else []),
        ]
        return [*head, "-s", "screenscraper", *choice, "-i", str(input_dir), *tail]
    if gamelist_dir is None or media_dir is None or artwork_file is None:
        raise ValueError(f"step {step!r} needs gamelist_dir, media_dir and artwork_file")
    return [
        *head,
        "-f",
        "esde",
        "-i",
        str(input_dir),
        "-g",
        str(gamelist_dir),
        "-o",
        str(media_dir),
        "-a",
        str(artwork_file),
        *tail,
    ]


# ------------------------------------------------------------------ Skyscraper's output


class Stop(Enum):
    """A condition that ends the gather for every system (see "Failures" in the design)."""

    QUOTA = "quota"  # ScreenScraper's daily request limit
    CLOSED = "closed"  # ScreenScraper's API is closed
    BLACKLISTED = "blacklisted"  # ScreenScraper refused Skyscraper
    BUSY = "busy"  # closed or too busy for anonymous users
    NETWORK = "network"  # ScreenScraper could not be reached


@dataclass(frozen=True)
class Outcome:
    """What a Skyscraper run said: the condition that stops the scrape, if any, the names
    (staged file names without their last extension) of the games it reported as not found,
    and, among those, the ones whose answer came after a retry line (ScreenScraper may have
    been down, so the answer is not to be trusted). `answered` counts the games it said
    anything about, found or not."""

    stop: Stop | None = None
    not_found: tuple[str, ...] = ()
    retried: tuple[str, ...] = ()
    answered: int = field(default=0, compare=False)


# Skyscraper 3.21.1 (src/screenscraper.cpp, src/scraperworker.cpp), after dropping the colour codes.
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HARD_STOPS: tuple[tuple[Stop, str], ...] = (
    (Stop.QUOTA, "Your daily ScreenScraper request limit has been reached"),
    (Stop.BLACKLISTED, "Skyscraper has apparently been blacklisted at ScreenScraper"),
    (Stop.CLOSED, "The ScreenScraper API is currently closed"),
)
# These lines are printed on every try of a request, so they stop the run only when the output
# has no sign that ScreenScraper answered: no game found and none reported as not found.
_SOFT_STOPS: tuple[tuple[Stop, str], ...] = (
    (Stop.BUSY, "too busy to handle requests from unregistered and inactive users"),
    (Stop.NETWORK, "Retrying request with timeout of"),
)
# Skyscraper starts a game's line with its progress, `#3/100 (T2) ` and `Pass 1 ` while it
# searches; the same game can be reported on more than one line.
_PROGRESS = r"^(?:#\d+/\d+ \(T\d+\) (?:Pass \d+ )?)?"
_FOUND = re.compile(_PROGRESS + r"-{4} Game '(?P<name>.*)' found! :\) -{4}$")
_NOT_FOUND = re.compile(
    _PROGRESS
    + r"-{4} Game '(?P<name>.*)' "
    + r"(?:not found|match \('.*', score: \d+, threshold: \d+\) too low)"
)


def classify_output(text: str) -> Outcome:
    """Classify the output of a Skyscraper run. Text that matches nothing known gives an
    `Outcome` with no stop and no games: an unknown output is not a failure. See
    development/design/scrape.md, "The cache" (games that stay incomplete) for `retried`."""
    lines = [_ANSI.sub("", line).strip() for line in text.splitlines()]
    joined = "\n".join(lines)
    stop: Stop | None = next((s for s, needle in _HARD_STOPS if needle in joined), None)
    names: list[str] = []
    retried: list[str] = []
    answered: set[str] = set()
    retrying = False
    for line in lines:
        if any(needle in line for _, needle in _SOFT_STOPS):
            retrying = True
        elif m := _NOT_FOUND.match(line):
            if m["name"] not in names:
                names.append(m["name"])
                if retrying:
                    retried.append(m["name"])
            answered.add(m["name"])
            retrying = False
        elif m := _FOUND.match(line):
            answered.add(m["name"])
            retrying = False
    if stop is None and not answered:
        stop = next((s for s, needle in _SOFT_STOPS if needle in joined), None)
    return Outcome(stop, tuple(names), tuple(retried), len(answered))


# ------------------------------------------------------------------ merge

# The text fields an entry takes from Skyscraper's (the ones the library UI reads), in the
# order they are written.
ENTRY_FIELDS: tuple[str, ...] = (
    "name",
    "desc",
    "rating",
    "releasedate",
    "developer",
    "publisher",
    "genre",
    "players",
)
# What a scrape adds to a bare entry: the fields of `ENTRY_FIELDS` that say something about the
# game (the name is the file name until a scrape or a person gives it a title).
TEXT_FIELDS: tuple[str, ...] = tuple(key for key in ENTRY_FIELDS if key != "name")


def is_bare(entry: artwork.Entry) -> bool:
    """Whether an entry has none of the `TEXT_FIELDS`, whatever else it holds (play data, an
    emulator): the entry ES-DE or the play state created before a scrape. See
    development/design/scrape.md, "Merge"."""
    return not any(entry.fields.get(key) for key in TEXT_FIELDS)


def _placeholder_name(entry: artwork.Entry, name: str) -> bool:
    """Whether `name` is the file name of the entry's game or its stem: never a real title."""
    base = posixpath.basename(artwork.relative(entry.path) or entry.path)
    return name in (base, posixpath.splitext(base)[0])


def fill_fields(entry: artwork.Entry, wanted: Mapping[str, str]) -> dict[str, str]:
    """The fields of `wanted` (by `ENTRY_FIELDS` order) to add to an existing entry: those it
    has no value for, and the name when it is only the file name. An entry marked
    `<nomultiscrape>` gets none. See development/design/scrape.md, "Merge"."""
    if entry.fields.get(NO_MULTISCRAPE, "").lower() == "true":
        return {}
    found: dict[str, str] = {}
    for key in ENTRY_FIELDS:
        value = _clean(wanted.get(key, "")).strip()
        have = entry.fields.get(key, "")
        if not value or value == have:
            continue
        if not have or (key == "name" and _placeholder_name(entry, have)):
            found[key] = value
    return found


# Where Skyscraper leaves each hub kind: the pass (`MAIN` or `BOX`) and the folder of that
# pass's media folder (`3dboxes` are the `covers` of the 3D box pass).
MEDIA_SOURCES: dict[str, tuple[Step, str]] = {
    "covers": (MAIN, "covers"),
    "screenshots": (MAIN, "screenshots"),
    "miximages": (MAIN, "miximages"),
    "marquees": (MAIN, "marquees"),
    "3dboxes": (BOX, "covers"),
    "backcovers": (MAIN, "backcovers"),
    "videos": (MAIN, "videos"),
}

# What a listed file of Skyscraper's output is. Only a regular file is copied.
FileType = Literal["file", "symlink", "other"]

# Characters XML 1.0 cannot hold.
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


class Result(Enum):
    """What a merge did for one game."""

    ADDED = "added"  # a new gamelist entry (and the media Skyscraper made)
    FILLED = "filled"  # no new entry, but media the hub lacked
    NOT_FOUND = "not found"  # Skyscraper produced nothing for the game
    UNCHANGED = "unchanged"  # nothing new to add (or `<nomultiscrape>`)


@dataclass(frozen=True)
class MediaCopy:
    """One file to copy from Skyscraper's output to the hub.

    `source` is below the media folder of the pass `step`; `dest` is below the hub's media
    folder of the system, `<kind>/<stem>.<ext>`."""

    kind: str
    step: Step
    source: str
    dest: str


@dataclass(frozen=True)
class Dropped:
    """Something the merge left out, and why (a warning for the report)."""

    what: str
    reason: str


@dataclass(frozen=True)
class GameMerge:
    """The plan for one game: the entry to add (None when the hub has one or Skyscraper gave
    none), the fields to add to the entry the hub has (`fill`, its `fields` are the ones that
    entry lacks), the files to copy and the verdict. `still_bare` is whether the hub's entry has
    no text after the merge, `was_bare` whether it had none before."""

    game: Game
    result: Result
    had_entry: bool
    entry: artwork.Entry | None = None
    copies: tuple[MediaCopy, ...] = ()
    fill: artwork.Entry | None = None
    still_bare: bool = False
    was_bare: bool = False

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(c.kind for c in self.copies)

    @property
    def filled_fields(self) -> tuple[str, ...]:
        return () if self.fill is None else tuple(k for k in ENTRY_FIELDS if k in self.fill.fields)


@dataclass(frozen=True)
class MergePlan:
    """What `plan_merge` decided, for the writer to execute: media first, then the entries."""

    games: tuple[GameMerge, ...] = ()
    dropped: tuple[Dropped, ...] = ()

    @property
    def entries(self) -> tuple[artwork.Entry, ...]:
        return tuple(g.entry for g in self.games if g.entry is not None)

    @property
    def copies(self) -> tuple[MediaCopy, ...]:
        return tuple(c for g in self.games for c in g.copies)

    @property
    def fills(self) -> tuple[artwork.Entry, ...]:
        return tuple(g.fill for g in self.games if g.fill is not None)


def _clean(text: str) -> str:
    return _ILLEGAL.sub("", text)


def _staged_name(path: str, root: str) -> str | None:
    """A Skyscraper entry's `<path>` as a name below the staged folder, or None when it is
    outside it, climbs with `..` or is empty. `./Game.zip`, `Game.zip` and `<root>/Game.zip`
    are the same name."""
    p = path.strip().replace("\\", "/")
    if p.startswith("/"):
        prefix = root.rstrip("/") + "/"
        if not p.startswith(prefix):
            return None
        p = p[len(prefix) :]
    return artwork.relative(p)


def _sources(
    staged: Mapping[str, Game],
    staged_root: str,
    skyscraper_entries: Sequence[artwork.Entry],
    dropped: list[Dropped],
) -> dict[str, artwork.Entry]:
    """Skyscraper's entries by staged name (the first one of a name wins); an entry outside the
    staged folder or for a game that is not staged is added to `dropped`."""
    source: dict[str, artwork.Entry] = {}
    for item in skyscraper_entries:
        if item.tag not in ("game", "folder"):
            continue
        name = _staged_name(item.path, staged_root)
        if name is None:
            dropped.append(Dropped(item.path, "entry path is outside the staged folder; dropped"))
        elif name not in staged:
            dropped.append(Dropped(item.path, "entry is not a staged game; dropped"))
        else:
            source.setdefault(name, item)
    return source


def _new_entry(game: Game, source: artwork.Entry | None) -> artwork.Entry | None:
    if source is None:
        return None
    fields: dict[str, str] = {}
    for key in ENTRY_FIELDS:
        value = _clean(source.fields.get(key, "")).strip()
        if value:
            fields[key] = value
    return artwork.Entry("game", game.gamelist, fields)


def _fill_entry(
    game: Game, existing: artwork.Entry, source: artwork.Entry | None
) -> artwork.Entry | None:
    if source is None:
        return None
    fields = fill_fields(existing, source.fields)
    return artwork.Entry(existing.tag, game.gamelist, fields) if fields else None


def _plan_copies(
    game: Game,
    name: str,
    hub_media: Collection[str],
    main_files: Mapping[str, FileType],
    box_files: Mapping[str, FileType],
    claimed: set[str],
    dropped: list[Dropped],
) -> tuple[list[MediaCopy], bool]:
    """The copies for one game, and whether Skyscraper's output has any media for it."""
    stem = media_stem(game)
    source_stem = posixpath.splitext(name)[0]  # Skyscraper drops the last extension
    copies: list[MediaCopy] = []
    seen = False
    for kind in MEDIA_KINDS:
        step, folder = MEDIA_SOURCES[kind]
        files = main_files if step == MAIN else box_files
        have = _has_media(hub_media, kind, stem)
        for ext in KIND_EXTENSIONS[kind]:
            source = f"{folder}/{source_stem}.{ext}"
            file_type = files.get(source)
            if file_type is None:
                continue
            seen = True
            dest = f"{kind}/{stem}.{ext}"
            if have or dest in claimed:
                break
            if file_type == "symlink":
                dropped.append(
                    Dropped(
                        f"{step}/{source}",
                        "is a symbolic link (Skyscraper's `symlink` option); skipped",
                    )
                )
                continue
            if file_type != "file":
                dropped.append(Dropped(f"{step}/{source}", "is not a regular file; skipped"))
                continue
            claimed.add(dest)
            copies.append(MediaCopy(kind, step, source, dest))
            break
    return copies, seen


def plan_merge(
    staged: Mapping[str, Game],
    staged_root: str,
    hub_entries: Sequence[artwork.Entry],
    hub_media: Collection[str],
    skyscraper_entries: Sequence[artwork.Entry],
    main_files: Mapping[str, FileType],
    box_files: Mapping[str, FileType],
) -> MergePlan:
    """What to add to the hub for one batch of staged games. Pure: nothing is read or written.
    See development/design/scrape.md, "Merge" for the rules.

    - `staged` maps a staged name (`staged_name`, below the staged folder) to its game,
      for the games of the batch; `staged_root` is the staged folder, to read absolute paths.
    - `hub_entries` are the hub gamelist's (`artwork.parse_gamelist`); `hub_media` holds the
      hub's media paths as for `select`, `<kind>/<stem>.<ext>`.
    - `skyscraper_entries` are the entries of the main pass's gamelist.
    - `main_files` and `box_files` list the files of the two passes' media folders,
      `<folder>/<name>.<ext>` with `/`, with their type.
    """
    dropped: list[Dropped] = []
    source = _sources(staged, staged_root, skyscraper_entries, dropped)
    hub = _entries_by_path(hub_entries)
    claimed: set[str] = set()
    games: list[GameMerge] = []
    for name, game in staged.items():
        existing = hub.get(artwork.relative(game.gamelist) or "")
        if existing is not None and existing.fields.get(NO_MULTISCRAPE, "").lower() == "true":
            games.append(GameMerge(game, Result.UNCHANGED, True))
            continue
        copies, seen = _plan_copies(game, name, hub_media, main_files, box_files, claimed, dropped)
        entry = None if existing is not None else _new_entry(game, source.get(name))
        fill = None if existing is None else _fill_entry(game, existing, source.get(name))
        if entry is not None:
            result = Result.ADDED
        elif copies or fill is not None:
            result = Result.FILLED
        elif not seen and name not in source:
            result = Result.NOT_FOUND
        else:
            result = Result.UNCHANGED
        bare = False
        was_bare = existing is not None and is_bare(existing)
        if existing is not None:
            bare = was_bare and not (fill and any(k in fill.fields for k in TEXT_FIELDS))
        elif entry is not None:
            bare = is_bare(entry)
        games.append(
            GameMerge(
                game, result, existing is not None, entry, tuple(copies), fill, bare, was_bare
            )
        )
    return MergePlan(tuple(games), tuple(dropped))


def render_entries(
    entries: Sequence[artwork.Entry],
    *,
    indent: str = "\t",
    eol: str = "\n",
    child: str | None = None,
) -> str:
    """The text of new gamelist entries, to go before `</gameList>`: each one's `<path>` and
    its fields in `ENTRY_FIELDS` order, XML-escaped, with the characters XML 1.0 cannot hold
    dropped. `indent` is the file's own indentation of an entry, `child` that of its fields
    (twice `indent` when unset) and `eol` its line ending."""
    inner = indent * 2 if child is None else child
    lines: list[str] = []
    for item in entries:
        lines.append(f"{indent}<{item.tag}>")
        lines.append(f"{inner}<path>{gamelist.escape(_clean(item.path))}</path>")
        for key in ENTRY_FIELDS:
            if key in item.fields:
                text = gamelist.escape(_clean(item.fields[key]))
                lines.append(f"{inner}<{key}>{text}</{key}>")
        lines.append(f"{indent}</{item.tag}>")
    return "".join(line + eol for line in lines)


def fill_entries(
    text: str, current: Sequence[artwork.Entry], fills: Sequence[artwork.Entry]
) -> tuple[str, frozenset[str]]:
    """`text` (a gamelist, whose entries are `current`) with the fields of each of `fills` set
    in the entry that has its path, and the relative paths filled. What the entry has now is
    checked again with `fill_fields`, so a field with a value is never replaced; the indentation,
    the line endings and every other byte stay. `GamelistError` when the result would not be
    well-formed XML."""
    existing = _entries_by_path(current)
    blocks: dict[str, re.Match[str]] = {}
    for match in gamelist.entry_blocks(text):
        blocks.setdefault(gamelist.entry_path(match.group(0)), match)
    eol = gamelist.eol_of(text)
    edits: list[tuple[int, int, str]] = []
    done: set[str] = set()
    for fill in fills:
        rel = artwork.relative(fill.path)
        have = existing.get(rel or "")
        found = blocks.get(rel or "")
        if rel is None or have is None or found is None or rel in done:
            continue
        fields = fill_fields(have, fill.fields)
        if not fields:
            continue
        block = found.group(0)
        for key in ENTRY_FIELDS:
            if key in fields:
                block = gamelist.set_child(block, key, fields[key], eol)
        edits.append((found.start(), found.end(), block))
        done.add(rel)
    new = text
    for start, end, block in sorted(edits, reverse=True):
        new = new[:start] + block + new[end:]
    if edits and gamelist.well_formed(text) and not gamelist.well_formed(new):
        raise gamelist.GamelistError("the edited gamelist would not be well-formed XML")
    return new, frozenset(done)


def add_entries(text: str, entries: Sequence[artwork.Entry]) -> str:
    """`text` (a gamelist) with `entries` added before `</gameList>`, in the file's own
    indentation and line ending. Nothing else changes: comments, ES-DE's
    `<alternativeEmulator>` block and every existing entry stay byte for byte. `GamelistError`
    when the result would not be well-formed XML, or the text has no `<gameList>`."""
    if not entries:
        return text
    new = gamelist.append_games(
        text, lambda entry, child, eol: render_entries(entries, indent=entry, child=child, eol=eol)
    )
    if gamelist.well_formed(text) and not gamelist.well_formed(new):
        raise gamelist.GamelistError("the edited gamelist would not be well-formed XML")
    return new


# ------------------------------------------------------------------ refreshing the text

# The fields `--refresh-text` replaces with what Skyscraper's cache holds.
REFRESH_FIELDS: tuple[str, ...] = ("name", "desc", "genre")


@dataclass(frozen=True)
class FieldChange:
    """One field of an entry going from `old` ("" when it had none) to `new`."""

    key: str
    old: str
    new: str


@dataclass(frozen=True)
class TextChange:
    """The text fields of the entry at `path` (below the system folder) that a refresh changes."""

    path: str
    fields: tuple[FieldChange, ...]

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(f.key for f in self.fields)

    @property
    def rename(self) -> FieldChange | None:
        return next((f for f in self.fields if f.key == "name"), None)


def refresh_candidates(games: Sequence[Game], entries: Sequence[artwork.Entry]) -> list[Game]:
    """The games whose text a refresh looks at: those the hub gamelist has a `<game>` entry for
    that is not marked `<nomultiscrape>` (a `<folder>` entry is never changed). A game with no
    entry is never added by a refresh. See development/design/scrape.md, "Refreshing the text"."""
    by_path = _entries_by_path(entries, ("game",))
    found: list[Game] = []
    for game in games:
        entry = by_path.get(artwork.relative(game.gamelist) or "")
        if entry is not None and entry.fields.get(NO_MULTISCRAPE, "").lower() != "true":
            found.append(game)
    return found


def _same_letters(have: str, value: str) -> bool:
    """Whether two names have the same letters and digits in the same order, whatever their
    case, spaces and punctuation. An accent is a difference."""
    letters = [[c for c in name.casefold() if c.isalnum()] for name in (have, value)]
    return bool(letters[0]) and letters[0] == letters[1]


def refresh_fields(entry: artwork.Entry, wanted: Mapping[str, str]) -> tuple[FieldChange, ...]:
    """What a refresh changes in `entry`: each of `REFRESH_FIELDS` for which `wanted` has a value
    that differs from the entry's. An empty value is skipped, so a field never becomes empty or
    goes away; a name that is only the game's file name or its stem, or that differs from the
    entry's only in case, spaces or punctuation, never replaces it; and an entry marked
    `<nomultiscrape>` changes nothing. Both sides are parsed values, so an escape in the file
    (`&quot;`, `&#39;`) is not a difference."""
    if entry.fields.get(NO_MULTISCRAPE, "").lower() == "true":
        return ()
    found: list[FieldChange] = []
    for key in REFRESH_FIELDS:
        value = _clean(wanted.get(key, "")).strip()
        have = entry.fields.get(key, "")
        if not value or value == have:
            continue
        if key == "name" and (_placeholder_name(entry, value) or _same_letters(have, value)):
            continue
        found.append(FieldChange(key, have, value))
    return tuple(found)


def plan_refresh(
    staged: Mapping[str, Game], staged_root: str, skyscraper_entries: Sequence[artwork.Entry]
) -> tuple[list[artwork.Entry], list[Dropped]]:
    """The values a refresh may take from Skyscraper's gamelist for one batch of staged games:
    one entry per game Skyscraper has an entry for, at the game's `gamelist` path, holding only
    the `REFRESH_FIELDS` it has a value for, and the entries it dropped with the reason.
    Skyscraper's paths are matched as in `plan_merge`."""
    dropped: list[Dropped] = []
    source = _sources(staged, staged_root, skyscraper_entries, dropped)
    wanted: list[artwork.Entry] = []
    for name, game in staged.items():
        item = source.get(name)
        if item is None:
            continue
        fields = {
            key: value
            for key in REFRESH_FIELDS
            if (value := _clean(item.fields.get(key, "")).strip())
        }
        wanted.append(artwork.Entry("game", game.gamelist, fields))
    return wanted, dropped


def refresh_changes(
    current: Sequence[artwork.Entry], wanted: Sequence[artwork.Entry]
) -> tuple[TextChange, ...]:
    """The changes a refresh makes to a gamelist whose entries are `current`, for the `wanted`
    values (`plan_refresh`), in the order of `wanted`. Only `<game>` entries change. Pure:
    nothing is edited."""
    existing = _entries_by_path(current, ("game",))
    changes: list[TextChange] = []
    seen: set[str] = set()
    for item in wanted:
        rel = artwork.relative(item.path)
        have = existing.get(rel or "")
        if rel is None or have is None or rel in seen:
            continue
        fields = refresh_fields(have, item.fields)
        if fields:
            changes.append(TextChange(rel, fields))
            seen.add(rel)
    return tuple(changes)


def _holds(block: str, fields: Sequence[FieldChange]) -> bool:
    """Whether the edited entry `block` reads back with the new value of every field."""
    try:
        (entry,) = artwork.parse_gamelist(f"<gameList>{block}</gameList>")
    except (ValueError, artwork.ArtworkError):
        return False
    return all(entry.fields.get(f.key) == f.new for f in fields)


def _tags(block: str, key: str) -> int:
    """How many `<key>` elements (empty or not) `block` has."""
    return len(re.findall(rf"<{key}(?=[\s/>])", block))


def refresh_entries(
    text: str, current: Sequence[artwork.Entry], wanted: Sequence[artwork.Entry]
) -> tuple[str, tuple[TextChange, ...], tuple[TextChange, ...]]:
    """`text` (a gamelist, whose entries are `current`) with the `REFRESH_FIELDS` of the `<game>`
    entries in `wanted` set, the changes made and the changes left out. A missing tag is added as
    the entry's last child. A change is left out, and its entry stays as it is, when the entry's
    block cannot be found in the text or its edit would not be a plain replacement that reads back
    with the new values: a value in a CDATA section, an element with attributes or an empty one
    the parser reads as no value would get a second tag. Everything else stays byte for byte.
    `GamelistError` when the result would not be well-formed XML."""
    blocks: dict[str, re.Match[str]] = {}
    for match in gamelist.entry_blocks(text):
        if match.group(1) == "game":
            blocks.setdefault(gamelist.entry_path(match.group(0)), match)
    eol = gamelist.eol_of(text)
    edits: list[tuple[int, int, str]] = []
    applied: list[TextChange] = []
    left: list[TextChange] = []
    for change in refresh_changes(current, wanted):
        found = blocks.get(change.path)
        if found is None:
            left.append(change)
            continue
        block = found.group(0)
        for item in change.fields:
            block = gamelist.set_child(block, item.key, item.new, eol)
        plain = all(
            _tags(block, f.key) == max(1, _tags(found.group(0), f.key)) for f in change.fields
        )
        if plain and _holds(block, change.fields):
            edits.append((found.start(), found.end(), block))
            applied.append(change)
        else:
            left.append(change)
    new = text
    for start, end, block in sorted(edits, reverse=True):
        new = new[:start] + block + new[end:]
    if edits and gamelist.well_formed(text) and not gamelist.well_formed(new):
        raise gamelist.GamelistError("the edited gamelist would not be well-formed XML")
    return new, tuple(applied), tuple(left)


def refresh_counts(changes: Iterable[TextChange]) -> dict[str, int]:
    """How many entries change in each of `REFRESH_FIELDS`, for the fields that change in any."""
    counts = {key: 0 for key in REFRESH_FIELDS}
    for change in changes:
        for key in change.keys:
            counts[key] += 1
    return {key: n for key, n in counts.items() if n}


def _counts_text(changes: Sequence[TextChange]) -> str:
    return ", ".join(f"{key} {n}" for key, n in refresh_counts(changes).items())


def render_refresh(
    system: str,
    changes: Sequence[TextChange],
    *,
    checked: int,
    not_in_cache: int,
    left_out: int = 0,
    dropped: Sequence[Dropped] = (),
    dry_run: bool,
) -> str:
    """The lines `scrape --refresh-text` prints for a system (no trailing newline): how many of
    the `checked` entries change and in which fields, every name change as old and new name, and
    the warnings. `not_in_cache` entries had nothing from Skyscraper and stay as they are, and so
    do the `left_out` ones whose text cannot be edited in place. See
    development/design/scrape.md, "Refreshing the text"."""
    noun = "entry" if checked == 1 else "entries"
    if changes:
        verb = "would refresh" if dry_run else "refreshed"
        head = (
            f"scrape: {system}: {verb} the text of {len(changes)} of {checked} {noun} "
            f"({_counts_text(changes)})"
        )
    elif left_out:
        head = f"scrape: {system}: no text changed in {checked} {noun}"
    else:
        head = f"scrape: {system}: the text of {checked} {noun} is up to date"
    lines = [
        head
        + (f"; {not_in_cache} not in the cache" if not_in_cache else "")
        + (f"; {left_out} left as they are (not editable)" if left_out else "")
    ]
    for change in changes:
        if change.rename is not None:
            old = change.rename.old or "(no name)"
            lines.append(f'  {"renamed":<9}  {change.path}: "{old}" -> "{change.rename.new}"')
    lines += [f"  {'warning':<9}  {d.what}: {d.reason}" for d in dropped]
    return "\n".join(lines)


def render_refresh_totals(changes: Sequence[TextChange], systems: int, *, dry_run: bool) -> str:
    """The last line of `scrape --refresh-text`: the totals over the systems it reached."""
    if not changes:
        return "scrape: no text to refresh"
    verb = "would refresh" if dry_run else "refreshed"
    noun = "entry" if len(changes) == 1 else "entries"
    where = f"{systems} {'system' if systems == 1 else 'systems'}"
    return f"scrape: {verb} the text of {len(changes)} {noun} in {where} ({_counts_text(changes)})"


# ------------------------------------------------------------------ report


@dataclass(frozen=True)
class Report:
    """One system's scrape, to print. `merges` are the games of every batch merged;
    `account` is whether `userCreds` is set in Skyscraper's config."""

    system: str
    merges: tuple[GameMerge, ...]
    dropped: tuple[Dropped, ...] = ()
    skipped_not_found: int = 0
    version: str | None = None
    account: bool = False


def _label(merge: GameMerge) -> str:
    return artwork.relative(merge.game.gamelist) or merge.game.gamelist


def render_report(report: Report) -> str:
    """The lines `scrape` prints for a system (no trailing newline). Games with an entry and
    nothing new are counted, not listed."""
    count = len(report.merges)
    tool = "Skyscraper" + (f" {report.version}" if report.version else "")
    account = "set" if report.account else "anonymous"
    noun = "game" if count == 1 else "games"
    lines = [f"scrape: {report.system}: {count} {noun} ({tool}, ScreenScraper account: {account})"]
    totals = {result: 0 for result in Result}
    for merge in report.merges:
        totals[merge.result] += 1
        if merge.result is Result.ADDED:
            lines.append(f"  {'added':<9}  {_label(merge)}: {', '.join(merge.kinds) or 'no media'}")
        elif merge.result is Result.FILLED:
            parts = []
            if merge.kinds or not merge.fill:
                parts.append(", ".join(merge.kinds))
            if merge.fill:
                parts.append(f"fields {', '.join(merge.filled_fields)}")
            kept = " (entry kept)" if merge.had_entry and not merge.fill else ""
            lines.append(f"  {'filled':<9}  {_label(merge)}: {'; '.join(parts)}{kept}")
        elif merge.result is Result.NOT_FOUND:
            lines.append(f"  {'not found':<9}  {_label(merge)}")
    lines += [f"  {'warning':<9}  {d.what}: {d.reason}" for d in report.dropped]
    parts = [f"{totals[r]} {r.value}" for r in Result if totals[r]]
    if report.skipped_not_found:
        parts.append(
            f"skipped {report.skipped_not_found} not found in the last {NOT_FOUND_DAYS} days"
        )
    lines.append(f"scrape: {report.system}: {', '.join(parts) or 'nothing to do'}")
    return "\n".join(lines)


# The reasons a gather stops, besides the quota (see "Failures" in the design).
_STOP_REASONS: dict[Stop, str] = {
    Stop.CLOSED: "ScreenScraper's API is closed",
    Stop.BLACKLISTED: "ScreenScraper refused Skyscraper",
    Stop.BUSY: "ScreenScraper is closed or too busy for anonymous users",
    Stop.NETWORK: "ScreenScraper could not be reached",
}


def stop_message(stop: Stop, *, not_tried: int = 0, account: bool = False) -> str:
    """The line for a condition that stops the gather. `not_tried` is the games left;
    `account` is whether `userCreds` is already set, which makes the hint for a busy
    ScreenScraper pointless."""
    if stop is Stop.QUOTA:
        noun = "game" if not_tried == 1 else "games"
        return (
            "quota: ScreenScraper's daily request limit is reached; "
            f"{not_tried} {noun} not tried. Run warpzone scrape again tomorrow."
        )
    text = _STOP_REASONS[stop]
    if stop is Stop.BUSY and not account:
        text += "; add `userCreds` to `[screenscraper]` in Skyscraper's config.ini"
    return text


def failed_message(system: str, log: str) -> str:
    """The line for a Skyscraper run that failed, cannot run or hit the time limit."""
    return f"Skyscraper failed on {system} (see {log})"


def gamelist_message(system: str, reason: str) -> str:
    """The line for a hub gamelist that cannot be written (it kept changing during the
    write, `scrape_io.WRITE_TRIES` times, or cannot be read): the entries wait for the next run."""
    return f"{system}: {reason}; the entries are left for the next run"


# ------------------------------------------------------------------ the summary of a run


class StopReason(Enum):
    """Why a run ended before every selected game was tried: a condition of ScreenScraper (the
    `Stop`s), the time budget, or a lock that is no longer the run's."""

    QUOTA = "quota"
    CLOSED = "closed"
    BLACKLISTED = "blacklisted"
    BUSY = "busy"
    NETWORK = "network"
    DEADLINE = "deadline"
    LOCK_LOST = "lock lost"

    @classmethod
    def of(cls, stop: Stop) -> StopReason:
        return cls(stop.value)


@dataclass(frozen=True)
class SystemSummary:
    """One system's run, as `render_report` counts it. The paths are the games' gamelist paths
    relative to the system's folder (`./` and the leading slash dropped)."""

    system: str
    added: int = 0
    filled: int = 0
    unchanged: int = 0
    not_found: int = 0
    skipped_not_found: int = 0  # left out because ScreenScraper did not know them recently
    skipped_incomplete: int = 0  # left out by the caller's `skip_incomplete`
    added_paths: tuple[str, ...] = ()
    filled_paths: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Summary:
    """What a run did, for the caller to record: the systems it reached, why it stopped early
    (None when it did not), how many selected games it did not try, the systems with a failed
    batch or gamelist, and whether the run counts as failed (what makes the attended command
    exit 1). `batches` is how many batches the run started."""

    systems: tuple[SystemSummary, ...] = ()
    stop: StopReason | None = None
    not_tried: int = 0
    failed_systems: tuple[str, ...] = ()
    failed: bool = False
    batches: int = 0

    @property
    def budget_spent(self) -> bool:
        return self.stop is StopReason.DEADLINE

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0


def merge_summaries(first: Summary, then: Summary) -> Summary:
    """The summary of two runs one after the other, for a caller that scrapes in several passes.
    A system in both has its counts and lists added (it stays where it was first); the stop is
    the first one."""
    by_system = {item.system: item for item in first.systems}
    for item in then.systems:
        old = by_system.get(item.system)
        if old is not None:
            item = SystemSummary(
                item.system,
                added=old.added + item.added,
                filled=old.filled + item.filled,
                unchanged=old.unchanged + item.unchanged,
                not_found=old.not_found + item.not_found,
                skipped_not_found=old.skipped_not_found + item.skipped_not_found,
                skipped_incomplete=old.skipped_incomplete + item.skipped_incomplete,
                added_paths=old.added_paths + item.added_paths,
                filled_paths=old.filled_paths + item.filled_paths,
                warnings=old.warnings + item.warnings,
            )
        by_system[item.system] = item
    return Summary(
        tuple(by_system.values()),
        first.stop or then.stop,
        first.not_tried + then.not_tried,
        tuple(dict.fromkeys((*first.failed_systems, *then.failed_systems))),
        first.failed or then.failed,
        first.batches + then.batches,
    )


def summarize_system(report: Report, skipped_incomplete: int = 0) -> SystemSummary:
    """The counts of a system's `Report`, the same ones it prints."""
    by_result: dict[Result, list[str]] = {result: [] for result in Result}
    for merge in report.merges:
        by_result[merge.result].append(_label(merge))
    return SystemSummary(
        report.system,
        added=len(by_result[Result.ADDED]),
        filled=len(by_result[Result.FILLED]),
        unchanged=len(by_result[Result.UNCHANGED]),
        not_found=len(by_result[Result.NOT_FOUND]),
        skipped_not_found=report.skipped_not_found,
        skipped_incomplete=skipped_incomplete,
        added_paths=tuple(by_result[Result.ADDED]),
        filled_paths=tuple(by_result[Result.FILLED]),
        warnings=tuple(f"{d.what}: {d.reason}" for d in report.dropped),
    )


def budget_message(not_tried: int) -> str:
    """The line for a run that stopped because the next batch would not fit the time budget."""
    noun = "game" if not_tried == 1 else "games"
    return f"scrape: time budget spent; {not_tried} {noun} not tried"


def lock_lost_message(not_tried: int) -> str:
    """The line for a run that stopped because the lock is no longer its own."""
    noun = "game" if not_tried == 1 else "games"
    return f"scrape: the lock is no longer held by this run; stopped, {not_tried} {noun} not tried"


# ------------------------------------------------------------------ the not-found memory

NotFoundRecords = dict[str, NotFound]  # gamelist path -> the record, for one system


def parse_not_found(data: object) -> dict[str, NotFoundRecords]:
    """The not-found memory (`scrape-not-found.json`) by system. Anything that is not the
    expected shape counts as empty: a record that cannot be read is simply asked for again."""
    memory: dict[str, NotFoundRecords] = {}
    systems = data.get("systems") if isinstance(data, dict) else None
    if not isinstance(systems, dict):
        return memory
    for system, rows in systems.items():
        if not isinstance(system, str) or not isinstance(rows, dict):
            continue
        records: NotFoundRecords = {}
        for path, row in rows.items():
            size = row.get("size") if isinstance(row, dict) else None
            tried = row.get("tried") if isinstance(row, dict) else None
            if not isinstance(path, str) or not isinstance(tried, str):
                continue
            if not isinstance(size, int) or isinstance(size, bool):
                continue
            try:
                records[path] = NotFound(size, date.fromisoformat(tried))
            except ValueError:
                continue
        memory[system] = records
    return memory


def render_not_found(memory: Mapping[str, Mapping[str, NotFound]]) -> dict[str, Any]:
    """The JSON value of the memory; a system with no record is left out."""
    return {
        "version": 1,
        "systems": {
            system: {
                path: {"size": rec.size, "tried": rec.tried.isoformat()}
                for path, rec in sorted(records.items())
            }
            for system, records in sorted(memory.items())
            if records
        },
    }


def remember_not_found(
    records: Mapping[str, NotFound],
    merges: Sequence[GameMerge],
    asked_not_found: Collection[str],
    retried: Collection[str],
    today: date,
) -> NotFoundRecords:
    """The records of a system after a batch was merged: a game whose merge found something
    loses its record; a `NOT_FOUND` one gets it only when its stem is in `asked_not_found` and
    not in `retried`. See development/design/scrape.md, "The cache"."""
    result = dict(records)
    for merge in merges:
        key = merge.game.gamelist
        if merge.result is not Result.NOT_FOUND:
            result.pop(key, None)
            continue
        stem = posixpath.splitext(posixpath.basename(artwork.relative(key) or key))[0]
        if stem in asked_not_found and stem not in retried:
            result[key] = NotFound(merge.game.size, today)
    return result


# ------------------------------------------------------------------ the incomplete memory


@dataclass(frozen=True)
class Incomplete:
    """A record of the `"incomplete"` section of `scrape-not-found.json`: a game ScreenScraper
    knows but that still lacks `missing` kinds after a scrape, or whose entry is still `bare`
    (no `TEXT_FIELDS`), the size its file had and the day the scrape was."""

    size: int
    missing: tuple[str, ...]
    tried: date
    bare: bool = False


IncompleteRecords = dict[str, Incomplete]  # gamelist path -> the record, for one system


def parse_incomplete(data: object) -> dict[str, IncompleteRecords]:
    """The incomplete memory by system, from the value of `scrape-not-found.json`. A file
    without the `"incomplete"` key, anything that is not the expected shape and every record
    that cannot be read count as empty: such a game is simply scraped again."""
    memory: dict[str, IncompleteRecords] = {}
    systems = data.get("incomplete") if isinstance(data, dict) else None
    if not isinstance(systems, dict):
        return memory
    for system, rows in systems.items():
        if not isinstance(system, str) or not isinstance(rows, dict):
            continue
        records: IncompleteRecords = {}
        for path, row in rows.items():
            if not isinstance(path, str) or not isinstance(row, dict):
                continue
            size, missing, tried = row.get("size"), row.get("missing"), row.get("tried")
            bare = row.get("bare", False)
            if not isinstance(size, int) or isinstance(size, bool) or not isinstance(tried, str):
                continue
            if not isinstance(missing, list) or not isinstance(bare, bool):
                continue
            if not (missing or bare) or any(kind not in MEDIA_KINDS for kind in missing):
                continue
            try:
                day = date.fromisoformat(tried)
            except ValueError:
                continue
            records[path] = Incomplete(size, tuple(missing), day, bare)
        memory[system] = records
    return memory


def _render_incomplete(rec: Incomplete) -> dict[str, Any]:
    row: dict[str, Any] = {"size": rec.size, "missing": list(rec.missing)}
    if rec.bare:
        row["bare"] = True
    row["tried"] = rec.tried.isoformat()
    return row


def render_memory(
    not_found: Mapping[str, Mapping[str, NotFound]],
    incomplete: Mapping[str, Mapping[str, Incomplete]],
) -> dict[str, Any]:
    """The JSON value of the whole memory file: the not-found records as `render_not_found`
    renders them, plus the `"incomplete"` key when there is a record in it."""
    data = render_not_found(not_found)
    rows = {
        system: {path: _render_incomplete(rec) for path, rec in sorted(records.items())}
        for system, records in sorted(incomplete.items())
        if records
    }
    if rows:
        data["incomplete"] = rows
    return data


def skip_incomplete(pick: Pick, record: Incomplete | None) -> bool:
    """Whether the nightly run leaves a pick alone. See development/design/scrape-unattended.md,
    "The incomplete memory"."""
    return (
        record is not None
        and pick.has_entry
        and record.size == pick.game.size
        and set(pick.missing) <= set(record.missing)
        and (record.bare or not pick.bare)
    )


def remember_incomplete(
    records: Mapping[str, Incomplete],
    merges: Sequence[GameMerge],
    picks: Mapping[str, Pick],
    written: bool,
    today: date,
    lost: Collection[str] = (),
) -> IncompleteRecords:
    """The records of a system after a batch was merged. `picks` are the batch's picks by
    gamelist path, `written` whether the gamelist write succeeded (when not, the records stay as
    they were) and `lost` the gamelist paths of games with a copy that did not land. `missing` is
    the kinds of the pick that the merge did not add and `bare` whether the entry still has no
    text. See development/design/scrape.md, "The cache" (games that stay incomplete) for when a
    game is recorded."""
    if not written:
        return dict(records)
    result = dict(records)
    for merge in merges:
        key = merge.game.gamelist
        pick = picks.get(key)
        if pick is None or merge.result is Result.NOT_FOUND or key in lost:
            continue
        if not (merge.had_entry or merge.entry is not None):
            continue
        added = set(merge.kinds)
        missing = tuple(k for k in pick.missing if k not in added)
        if missing or merge.still_bare:
            result[key] = Incomplete(merge.game.size, missing, today, merge.still_bare)
        else:
            result.pop(key, None)
    return result


# ------------------------------------------------------------------ Skyscraper's config

_VERSION = re.compile(r"(?<![\d.])(\d+)\.(\d+)\.(\d+)(?![\d])")


def parse_version(text: str) -> tuple[int, int, int] | None:
    """The first `X.Y.Z` of `Skyscraper --version`'s output (a banner with the version in it)."""
    m = _VERSION.search(_ANSI.sub("", text))
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def tested_version() -> tuple[int, int, int]:
    major, minor, patch = (int(n) for n in SKYSCRAPER_VERSION.split("."))
    return major, minor, patch


# The hub image sets this to the folder it keeps Skyscraper's `config.ini` and cache in (the
# volume mounted at /skyscraper, which the image's `Skyscraper` script links as `~/.skyscraper`).
SKYSCRAPER_DIR_ENV = "WARPZONE_SKYSCRAPER_DIR"


def skyscraper_dir(env: Mapping[str, str]) -> Path | None:
    """The folder `WARPZONE_SKYSCRAPER_DIR` names (the hub image sets it), else None."""
    value = env.get(SKYSCRAPER_DIR_ENV)
    return Path(value) if value else None


def config_ini_path(env: Mapping[str, str], home: Path, exists: Callable[[Path], bool]) -> Path:
    """Where Skyscraper keeps `config.ini`: the `WARPZONE_SKYSCRAPER_DIR` folder when the
    variable is set (the hub image), else `~/.skyscraper/` when that folder exists, else
    `$XDG_CONFIG_HOME/skyscraper/` (`~/.config/skyscraper/` when the variable is unset) in a
    build with XDG paths. Only the place is decided here; nothing is read."""
    image = skyscraper_dir(env)
    if image is not None:
        return image / "config.ini"
    legacy = home / ".skyscraper"
    if exists(legacy):
        return legacy / "config.ini"
    base = env.get("XDG_CONFIG_HOME")
    return (Path(base) if base else home / ".config") / "skyscraper" / "config.ini"


def has_user_creds(lines: Iterable[str]) -> bool:
    """Whether `[screenscraper]` of a `config.ini` has a `userCreds` key, over the file's lines.
    The value is never sliced out, stored, compared or printed; a key with an empty value counts
    as present. See development/design/scrape.md, "Credentials"."""
    section = ""
    for raw in lines:
        line = raw.strip()
        if not line or line[0] in ";#":
            continue
        if line[0] == "[":
            end = line.find("]")
            section = line[1:end].strip() if end > 0 else ""
            continue
        eq = line.find("=")
        if (
            eq > 0
            and section == "screenscraper"
            and line[:eq].strip().strip("\"'").strip() == "userCreds"
        ):
            return True
    return False


# ------------------------------------------------------------------ the ES-DE warning


def recent_message(system: str, minutes: int, *, refresh: bool = False) -> str:
    """The warning for a hub gamelist written a few minutes ago: a console with ES-DE open
    keeps its own copy in memory and writes it back without what the run wrote (`refresh`: the
    refreshed text)."""
    head = (
        f"{system}: the gamelist was modified {minutes} min ago. ES-DE on a console keeps its "
        "gamelist in memory and writes it back when a game is launched, which would drop "
    )
    if refresh:
        return (
            f"{head}the refreshed text. If it does not stick, quit ES-DE on every console and "
            "run `warpzone scrape --refresh-text` again (it takes the text from the cache, "
            "with no request)"
        )
    return (
        f"{head}the new entries. If they do not stick, quit ES-DE on every console and run "
        "`warpzone scrape` again (it adds them from the cache, with no request)"
    )
