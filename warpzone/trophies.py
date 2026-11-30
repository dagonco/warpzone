"""Native trophies for the library UI, as pure functions: RPCS3's TROPCONF.SFM and TROPUSR.DAT
parsed from bytes, the PS3 disc link and the answers of the trophy endpoints. See "Trophies"
in development/design/library-ui.md; `trophies_store` reads the files.

Each emulator has a parser that ends in the same `TrophySet`, so the views do not know which
emulator a set came from.
"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_FILE_BYTES = 1 << 20  # a TROPCONF.SFM or TROPUSR.DAT over this is refused
GRADES = ("platinum", "gold", "silver", "bronze")
_TTYPE = {"P": "platinum", "G": "gold", "S": "silver", "B": "bronze"}
NPCOMMID = re.compile(r"^[A-Z]{4}\d{5}_\d{2}$")
# The emulator folder below the hub's `saves/` whose trophies a catalog system shows.
EMULATORS = {"ps3": "rpcs3"}

# TROPUSR.DAT, as RPCS3 reads it (rpcs3/Loader/TROPUSR.h and TROPUSR.cpp): big-endian; a 0x30-byte
# header (magic, unknown, table count, unknown, 32 reserved bytes), then one 0x20-byte header
# per table (type, entry size, unknown, entry count, u64 offset, u64 reserved). Table 6 holds
# the unlock state: 0x70-byte entries of type, size, entry id, unknown, trophy id, state (not 0
# is unlocked), two unknown words, timestamp1, timestamp2 and 64 reserved bytes.
TROPUSR_MAGIC = 0x818F54AD
_HEADER = 0x30
_TABLE_HEADER = 0x20
_STATE_TABLE = 6
_STATE_ENTRY = 0x70
_MAX_TABLES = 64
# RPCS3 stores cellRtc ticks: microseconds since 0001-01-01 00:00 UTC (`RTC_MAGIC_OFFSET` in
# rpcs3/Emu/Cell/Modules/cellRtc.h is this value at 1970-01-01).
RTC_UNIX_OFFSET = 62_135_596_800_000_000


class TrophyError(ValueError):
    """A trophy file that cannot be read as one."""


@dataclass(frozen=True)
class Trophy:
    id: int
    grade: str | None  # one of GRADES, or None for a type the file does not name
    hidden: bool
    name: str
    detail: str


@dataclass(frozen=True)
class Conf:
    """What a trophy list says: the game's title and detail and its trophies in id order."""

    title: str
    detail: str
    trophies: tuple[Trophy, ...]


@dataclass(frozen=True)
class TrophySet:
    """One game's trophies on the hub: `unlocked` maps a trophy id to its UTC epoch (None when
    the file records no time)."""

    system: str
    npcommid: str
    title: str
    detail: str
    trophies: tuple[Trophy, ...]
    unlocked: Mapping[int, int | None] = field(default_factory=dict)


# ----------------------------------------------------------------------------- RPCS3


def rpcs3_time(tick: int) -> int | None:
    """A cellRtc tick as a UTC epoch in seconds; None for 0 (no time) or a tick before 1970."""
    if tick < RTC_UNIX_OFFSET:
        return None
    return (tick - RTC_UNIX_OFFSET) // 1_000_000


def parse_tropusr(data: bytes) -> dict[int, int | None]:
    """The unlocked trophies of a TROPUSR.DAT: trophy id to UTC epoch. A file RPCS3 would not
    load (wrong magic, a table that does not fit) raises `TrophyError`."""
    if len(data) > MAX_FILE_BYTES:
        raise TrophyError("the file is too large")
    if len(data) < _HEADER:
        raise TrophyError("the file is shorter than its header")
    magic, _, tables, _ = struct.unpack_from(">IIII", data, 0)
    if magic != TROPUSR_MAGIC:
        raise TrophyError("not a TROPUSR.DAT")
    if tables > _MAX_TABLES or _HEADER + tables * _TABLE_HEADER > len(data):
        raise TrophyError("the table headers do not fit")
    unlocked: dict[int, int | None] = {}
    for n in range(tables):
        kind, _, _, count, offset, _ = struct.unpack_from(
            ">IIIIQQ", data, _HEADER + n * _TABLE_HEADER
        )
        if kind != _STATE_TABLE:
            continue
        if offset + count * _STATE_ENTRY > len(data):
            raise TrophyError("the unlock table does not fit")
        for i in range(count):
            at = offset + i * _STATE_ENTRY
            trophy, state = struct.unpack_from(">II", data, at + 16)
            stamp = struct.unpack_from(">Q", data, at + 40)[0]  # timestamp2, as RPCS3 reports it
            if state:
                unlocked.setdefault(trophy, rpcs3_time(stamp))
    return unlocked


def parse_tropconf(data: bytes) -> Conf:
    """A TROPCONF.SFM (the PS3 trophy list, UTF-8 XML after a signature comment). Anything that
    is not a `<trophyconf>` raises `TrophyError`."""
    if len(data) > MAX_FILE_BYTES:
        raise TrophyError("the file is too large")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise TrophyError("a trophy list has no document type")
    start = data.find(b"<trophyconf")
    if start < 0:
        raise TrophyError("no <trophyconf> element")
    try:
        root = ET.fromstring(data[start:])
    except ET.ParseError as exc:
        raise TrophyError(f"not valid XML ({exc})") from exc
    if root.tag != "trophyconf":
        raise TrophyError(f"the root element is <{root.tag}>")
    found: dict[int, Trophy] = {}
    for node in root.findall("trophy"):
        raw = (node.get("id") or "").strip()
        if not raw.isdigit() or len(raw) > 4:
            continue
        number = int(raw)
        found.setdefault(
            number,
            Trophy(
                number,
                _TTYPE.get((node.get("ttype") or "").strip().upper()),
                (node.get("hidden") or "").strip().lower() == "yes",
                _text(node, "name"),
                _text(node, "detail"),
            ),
        )
    return Conf(
        _text(root, "title-name"),
        _text(root, "title-detail"),
        tuple(found[i] for i in sorted(found)),
    )


def _text(node: ET.Element, tag: str) -> str:
    return " ".join((node.findtext(tag) or "").split())


def rpcs3_set(npcommid: str, conf: bytes, usr: bytes | None) -> TrophySet:
    """A set from RPCS3's two files. A missing or damaged TROPUSR.DAT is no unlock, as RPCS3
    itself starts a new one then; a damaged TROPCONF.SFM raises `TrophyError`."""
    parsed = parse_tropconf(conf)
    try:
        unlocked = parse_tropusr(usr) if usr is not None else {}
    except TrophyError:
        unlocked = {}
    ids = {t.id for t in parsed.trophies}
    return TrophySet(
        "ps3",
        npcommid,
        parsed.title or npcommid,
        parsed.detail,
        parsed.trophies,
        {k: v for k, v in unlocked.items() if k in ids},
    )


# ----------------------------------------------------------------------------- the disc link


def disc_ids(names: Iterable[str]) -> tuple[str, ...]:
    """The NPCommIDs among the folder names of a disc's `TROPDIR`, exact and sorted."""
    return tuple(sorted({n for n in names if NPCOMMID.match(n)}))


GameRef = dict[str, str]


def links(games: Iterable[tuple[str, str, str, Sequence[str]]]) -> dict[str, list[GameRef]]:
    """Catalog games by NPCommID, from (system, game id, title, the disc's NPCommIDs); each
    list sorted by game id."""
    found: dict[str, list[GameRef]] = {}
    for system, game_id, title, ids in games:
        for npcommid in ids:
            found.setdefault(npcommid, []).append({"id": game_id, "system": system, "title": title})
    return {k: sorted(v, key=lambda g: g["id"]) for k, v in found.items()}


# ----------------------------------------------------------------------------- answers


def icon_visible(trophy_set: TrophySet, trophy_id: int) -> bool:
    """Whether a trophy's icon may be served: it exists and is not hidden while locked."""
    trophy = next((t for t in trophy_set.trophies if t.id == trophy_id), None)
    return trophy is not None and (not trophy.hidden or trophy_id in trophy_set.unlocked)


def _last(trophy_set: TrophySet) -> int | None:
    times = [t for t in trophy_set.unlocked.values() if t is not None]
    return max(times) if times else None


def set_summary(trophy_set: TrophySet, games: Sequence[GameRef]) -> dict[str, Any]:
    """A set without its list: counts per grade, the last unlock and the catalog games."""
    grades = {g: {"total": 0, "earned": 0} for g in GRADES}
    for trophy in trophy_set.trophies:
        if trophy.grade is not None:
            grades[trophy.grade]["total"] += 1
            if trophy.id in trophy_set.unlocked:
                grades[trophy.grade]["earned"] += 1
    return {
        "system": trophy_set.system,
        "npcommid": trophy_set.npcommid,
        "title": trophy_set.title,
        "games": [dict(g) for g in games],
        "count": len(trophy_set.trophies),
        "earned": len(trophy_set.unlocked),
        "grades": grades,
        "last": _last(trophy_set),
    }


def set_detail(trophy_set: TrophySet, games: Sequence[GameRef]) -> dict[str, Any]:
    """A set with its list. A hidden trophy not unlocked has no name and no detail."""
    listed = []
    for trophy in trophy_set.trophies:
        unlocked = trophy.id in trophy_set.unlocked
        shown = unlocked or not trophy.hidden
        listed.append(
            {
                "id": trophy.id,
                "grade": trophy.grade,
                "hidden": trophy.hidden,
                "name": trophy.name if shown else None,
                "detail": trophy.detail if shown else None,
                "unlocked": unlocked,
                "time": trophy_set.unlocked.get(trophy.id) if unlocked else None,
            }
        )
    return {**set_summary(trophy_set, games), "detail": trophy_set.detail, "list": listed}


def _order(view: Mapping[str, Any]) -> tuple[Any, ...]:
    last = view["last"]
    return (last is None, -(last or 0), view["title"].casefold(), view["system"], view["npcommid"])


def summary_response(
    sets: Iterable[TrophySet], linked: Mapping[str, Sequence[GameRef]]
) -> dict[str, Any]:
    """`GET /api/v1/trophies`: every set, the latest unlock first (sets with none by title),
    and the totals."""
    views = sorted((set_summary(s, linked.get(s.npcommid, ())) for s in sets), key=_order)
    grades = {g: {"total": 0, "earned": 0} for g in GRADES}
    for view in views:
        for grade, counts in view["grades"].items():
            grades[grade]["total"] += counts["total"]
            grades[grade]["earned"] += counts["earned"]
    lasts = [v["last"] for v in views if v["last"] is not None]
    return {
        "total": {
            "sets": len(views),
            "count": sum(v["count"] for v in views),
            "earned": sum(v["earned"] for v in views),
            "grades": grades,
            "last": max(lasts) if lasts else None,
        },
        "sets": views,
    }
