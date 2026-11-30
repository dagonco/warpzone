"""Native trophies for the library UI, as pure functions: RPCS3's TROPCONF.SFM and TROPUSR.DAT,
shadPS4's trophy XML files and Vita3K's TROP.SFM and TROPUSR.DAT parsed from bytes, the PS3
disc, PS4 `npbind.dat` and Vita app links and the answers of the trophy endpoints. See "Native
trophies" in development/design/library-ui.md; `trophies_store` reads the files.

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

MAX_FILE_BYTES = 1 << 20  # a trophy file or npbind.dat over this is refused
GRADES = ("platinum", "gold", "silver", "bronze")
_TTYPE = {"P": "platinum", "G": "gold", "S": "silver", "B": "bronze"}
NPCOMMID = re.compile(r"^[A-Z]{4}\d{5}_\d{2}$")
# The emulator folder below the hub's `saves/` whose trophies a catalog system shows.
EMULATORS = {"ps3": "rpcs3", "ps4": "shadps4", "psvita": "vita3k"}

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


def _trophyconf(data: bytes) -> ET.Element:
    """The `<trophyconf>` element of a trophy XML file, read from where it starts (after a
    signature comment or an XML declaration). A file over 1 MiB, with a document type, without
    the element or not valid XML raises `TrophyError`."""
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
    return root


def _trophy_id(node: ET.Element) -> int | None:
    raw = (node.get("id") or "").strip()
    return int(raw) if raw.isdigit() and len(raw) <= 4 else None


def parse_tropconf(data: bytes) -> Conf:
    """A trophy list: RPCS3's TROPCONF.SFM, one of shadPS4's `TROPCONF.XML`, `TROP.XML` and
    `TROP_xx.XML`, or Vita3K's `TROP.SFM` and `TROP_xx.SFM` (the same `<trophyconf>` schema).
    Anything that is not one raises `TrophyError`."""
    root = _trophyconf(data)
    found: dict[int, Trophy] = {}
    for node in root.findall("trophy"):
        number = _trophy_id(node)
        if number is None:
            continue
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


# ----------------------------------------------------------------------------- shadPS4

# The language files of shadPS4's decrypted list (`s_language_xml_names` in
# src/core/libraries/np/np_trophy.cpp: `TROP_<n>.XML` for the PS4 system language n), by
# `[inbox] scrape_language` code, the closest first. `TROP.XML` is shadPS4's own fallback.
SHADPS4_LANGUAGES: dict[str, tuple[int, ...]] = {
    "ja": (0,),
    "en": (1, 18),
    "fr": (2, 22),
    "es": (3, 20),
    "de": (4,),
    "it": (5,),
    "nl": (6,),
    "pt": (7, 17),
    "ru": (8,),
    "ko": (9,),
    "zh": (11, 10),
    "fi": (12,),
    "sv": (13,),
    "da": (14,),
    "no": (15,),
    "pl": (16,),
    "tr": (19,),
    "cz": (23,),
    "hu": (24,),
    "sk": (),
}
SHADPS4_DEFAULT_LANGUAGE = 1  # `console_language` in src/core/emulator_settings.h
SHADPS4_MASTER = "TROP.XML"
_TRUE = frozenset("1tTyY")  # pugixml's as_bool, which shadPS4 uses for `unlockstate`


def shadps4_language_files(language: str | None) -> tuple[str, ...]:
    """The list files to read a set's text from, the first that exists winning: those of the
    language, or of shadPS4's default language when it is unset, then `TROP.XML`."""
    numbers = SHADPS4_LANGUAGES.get(language, ()) if language else (SHADPS4_DEFAULT_LANGUAGE,)
    return (*(f"TROP_{n:02d}.XML" for n in numbers), SHADPS4_MASTER)


def parse_shadps4_unlocks(data: bytes) -> dict[int, int | None]:
    """The unlocked trophies of shadPS4's `home/<user>/trophy/<NPCommID>.xml`: trophy id to the
    Unix time in seconds (None for none or 0). A file that is not a `<trophyconf>` raises
    `TrophyError`."""
    unlocked: dict[int, int | None] = {}
    for node in _trophyconf(data).findall("trophy"):
        number = _trophy_id(node)
        if number is None or (node.get("unlockstate") or " ").strip()[:1] not in _TRUE:
            continue
        stamp = (node.get("timestamp") or "").strip()
        seconds = int(stamp) if stamp.isdigit() else 0
        unlocked.setdefault(number, seconds or None)
    return unlocked


def shadps4_set(npcommid: str, text: bytes, conf: bytes | None, usr: bytes | None) -> TrophySet:
    """A set from shadPS4's files: the title, names and details from `text` (the language file),
    each trophy's grade and hidden flag from `conf` (`TROPCONF.XML`, which shadPS4 copies to
    the unlock file) when it lists it, and the unlocks from `usr`. A missing or damaged `conf`
    or `usr` is left aside; a damaged `text` raises `TrophyError`."""
    parsed = parse_tropconf(text)
    try:
        shape = {t.id: t for t in parse_tropconf(conf).trophies} if conf is not None else {}
    except TrophyError:
        shape = {}
    try:
        unlocked = parse_shadps4_unlocks(usr) if usr is not None else {}
    except TrophyError:
        unlocked = {}
    listed = tuple(
        Trophy(t.id, shape[t.id].grade, shape[t.id].hidden, t.name, t.detail)
        if t.id in shape
        else t
        for t in parsed.trophies
    )
    ids = {t.id for t in listed}
    return TrophySet(
        "ps4",
        npcommid,
        parsed.title or npcommid,
        parsed.detail,
        listed,
        {k: v for k, v in unlocked.items() if k in ids},
    )


# ----------------------------------------------------------------------------- Vita3K

# Vita3K's TROPUSR.DAT (`save_trophy_progress_file` and `load_trophy_progress_file` in
# vita3k/np/src/trophy/context.cpp, the fields in vita3k/np/include/np/trophy/context.h): the
# host's byte order, little-endian on every host Vita3K runs on; the magic, 128 unlock bits
# (four words, bit `id & 31` of word `id >> 5`), 128 hidden bits, the group count, the trophy
# count, the platinum id, 16 group counts, then 128 timestamps (u64, `std::time`: Unix seconds)
# and 128 grades (i32). Vita3K refuses a file that is shorter or has another magic.
VITA3K_USR_MAGIC = 0x12D5819A
VITA3K_MAX_TROPHIES = 128
_VITA3K_BITS = VITA3K_MAX_TROPHIES >> 5  # words of unlock bits
_VITA3K_STAMPS = 0x70  # the magic, both bit arrays, three words and the 16 group counts
VITA3K_USR_SIZE = _VITA3K_STAMPS + (8 + 4) * VITA3K_MAX_TROPHIES  # 1648 bytes
# The PS Vita system languages (`SceSystemParamLang` in vita3k/util/include/util/system.h) are
# numbered 0 to 19 as the PS4's are, so the rule is shadPS4's without the languages a PS Vita
# lacks. Vita3K reads `TROP_<nn>.SFM` for its `sys-lang` (1, English (US), by default in
# vita3k/config/include/config/config.h), else `TROP.SFM`.
VITA3K_LANGUAGES: dict[str, tuple[int, ...]] = {
    code: tuple(n for n in numbers if n < 20) for code, numbers in SHADPS4_LANGUAGES.items()
}
VITA3K_DEFAULT_LANGUAGE = 1
VITA3K_MASTER = "TROP.SFM"


def vita3k_language_files(language: str | None) -> tuple[str, ...]:
    """The files of a Vita set's `conf/<NPCommID>/` to read its text from, the first that exists
    and parses winning: those of the language, or of Vita3K's default when it is unset, then
    `TROP.SFM`."""
    numbers = VITA3K_LANGUAGES.get(language, ()) if language else (VITA3K_DEFAULT_LANGUAGE,)
    return (*(f"TROP_{n:02d}.SFM" for n in numbers), VITA3K_MASTER)


def parse_vita3k_tropusr(data: bytes) -> dict[int, int | None]:
    """The unlocked trophies of Vita3K's TROPUSR.DAT: trophy id to the Unix time in seconds
    (None for 0). A file Vita3K would not load raises `TrophyError`."""
    if len(data) > MAX_FILE_BYTES:
        raise TrophyError("the file is too large")
    if len(data) < VITA3K_USR_SIZE:
        raise TrophyError("the file is shorter than Vita3K writes it")
    magic, *bits = struct.unpack_from(f"<I{_VITA3K_BITS}I", data, 0)
    if magic != VITA3K_USR_MAGIC:
        raise TrophyError("not a Vita3K TROPUSR.DAT")
    stamps = struct.unpack_from(f"<{VITA3K_MAX_TROPHIES}Q", data, _VITA3K_STAMPS)
    return {
        n: stamps[n] or None for n in range(VITA3K_MAX_TROPHIES) if bits[n >> 5] & (1 << (n & 31))
    }


def vita3k_set(npcommid: str, text: bytes, usr: bytes | None) -> TrophySet:
    """A set from Vita3K's files: the title, each trophy's grade, hidden flag, name and detail
    from `text` (`TROP.SFM` or a `TROP_xx.SFM`, as Vita3K's trophy collection reads them) and
    the unlocks from `usr`. A missing or damaged `usr` is no unlock, as Vita3K shows it; a
    damaged `text` raises `TrophyError`."""
    parsed = parse_tropconf(text)
    try:
        unlocked = parse_vita3k_tropusr(usr) if usr is not None else {}
    except TrophyError:
        unlocked = {}
    ids = {t.id for t in parsed.trophies}
    return TrophySet(
        "psvita",
        npcommid,
        parsed.title or npcommid,
        parsed.detail,
        parsed.trophies,
        {k: v for k, v in unlocked.items() if k in ids},
    )


# ----------------------------------------------------------------------------- the game link


def disc_ids(names: Iterable[str]) -> tuple[str, ...]:
    """The well-formed NPCommIDs among `names` (the folder names of a PS3 disc's `TROPDIR` or of
    a Vita app's `sce_sys/trophy`), exact and sorted."""
    return tuple(sorted({n for n in names if NPCOMMID.match(n)}))


GameRef = dict[str, str]
Links = dict[tuple[str, str], list[GameRef]]


# npbind.dat, as shadPS4 reads it (src/core/file_format/npbind.cpp and npbind.h): a 0x80-byte
# big-endian header (magic, version, u64 file size, u64 entry size, u64 entry count, 0x60
# reserved bytes), then per entry four records of u16 type, u16 size and that many bytes (the
# first holds the NPCommID), followed by 0x98 bytes of padding.
NPBIND_MAGIC = 0xD294A018
_NPBIND_HEADER = 0x80
_NPBIND_RECORDS = 4
_NPBIND_PADDING = 0x98
_MAX_NPBIND_ENTRIES = 64


def parse_npbind(data: bytes) -> tuple[str, ...]:
    """The well-formed NPCommIDs of a PS4 game's `sce_sys/npbind.dat`, exact and sorted; () for a
    file shadPS4 would not load."""
    if len(data) > MAX_FILE_BYTES or len(data) < _NPBIND_HEADER:
        return ()
    magic, _, _, _, count = struct.unpack_from(">IIQQQ", data, 0)
    if magic != NPBIND_MAGIC or count > _MAX_NPBIND_ENTRIES:
        return ()
    names: list[str] = []
    at = _NPBIND_HEADER
    for _ in range(count):
        records: list[bytes] = []
        for _ in range(_NPBIND_RECORDS):
            if at + 4 > len(data):
                return ()
            size = struct.unpack_from(">HH", data, at)[1]
            at += 4
            if at + size > len(data):
                return ()
            records.append(data[at : at + size])
            at += size
        at = min(at + _NPBIND_PADDING, len(data))
        names.append(records[0].rstrip(b"\0").decode("ascii", "replace"))
    return disc_ids(names)


def links(games: Iterable[tuple[str, str, str, Sequence[str]]]) -> Links:
    """Catalog games by (system, NPCommID), from (system, game id, title, the game's
    NPCommIDs): a set links only to games of its own system. Each list sorted by game id."""
    found: Links = {}
    for system, game_id, title, ids in games:
        for npcommid in ids:
            found.setdefault((system, npcommid), []).append(
                {"id": game_id, "system": system, "title": title}
            )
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


def games_of(linked: Mapping[tuple[str, str], Sequence[GameRef]], s: TrophySet) -> list[GameRef]:
    """The catalog games a set links to (`links`)."""
    return list(linked.get((s.system, s.npcommid), ()))


def summary_response(
    sets: Iterable[TrophySet], linked: Mapping[tuple[str, str], Sequence[GameRef]]
) -> dict[str, Any]:
    """`GET /api/v1/trophies`: every set, the latest unlock first (sets with none by title),
    and the totals."""
    views = sorted((set_summary(s, games_of(linked, s)) for s in sets), key=_order)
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
