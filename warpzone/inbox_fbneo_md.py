"""Mega Drive games that only FinalBurn Neo runs, for `warpzone inbox`.

A cartridge whose own chip has to be emulated needs its rom and the chip's firmware in one zip
under FBNeo's set name, which is what the core looks for. `HANDLER` is a kind handler that knows
these sets by the size and CRC32 of their files. The set choice and the gamelist edit are pure;
the rest touches the disk. See development/design/inbox.md, "Mega Drive sets for FBNeo".
"""

from __future__ import annotations

import os
import shutil
import weakref
import zipfile
import zlib
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from warpzone import gamelist, inbox_core, inbox_mame
from warpzone.inbox_console_iso import place_file
from warpzone.inbox_core import Context, ItemFailure, ItemResult, Options, UnitResult

SYSTEM = "genesis"
GAMELIST_REL = ("frontend", "es-de", "gamelists", SYSTEM, "gamelist.xml")
ZIP_DATE = (1996, 12, 24, 23, 32, 0)  # fixed, so the same set always zips to the same bytes

Key = tuple[int, str]  # size, crc32 in lower-case hexadecimal


@dataclass(frozen=True)
class Rom:
    name: str
    size: int
    crc32: str

    @property
    def key(self) -> Key:
        return self.size, self.crc32


@dataclass(frozen=True)
class RomSet:
    name: str  # FBNeo's set name without its `md_` prefix: the zip has to be called this
    title: str  # what the frontend shows
    roms: tuple[Rom, ...]  # the game's rom first, then what its chip needs

    @property
    def file_name(self) -> str:
        return f"{self.name}.zip"


# From FBNeo's src/burn/drv/megadrive/d_megadrive.cpp.
SETS = (
    RomSet(
        "paprium",
        "Paprium",
        (
            Rom("Paprium (World)(2020)(WaterMelon).bin", 0x800000, "28f16e0b"),
            Rom("little_man_firmware.bin", 0x40000, "9c2025cb"),
        ),
    ),
)


# ------------------------------------------------------------------ decisions (pure)


def find_set(keys: Collection[Key]) -> RomSet | None:
    """The set whose game rom is among `keys`; its other files may be missing."""
    return next((s for s in SETS if s.roms[0].key in keys), None)


def update_list(text: str, found: RomSet) -> tuple[str, str]:
    """`text` with FBNeo as the emulator of the set and, when its entry has no name, the set's
    title (the file name says little); and what was done, as `gamelist.update_entry`."""
    new, action = gamelist.update_entry(text, found.file_name, inbox_mame.EMU_FBNEO)
    if action == "unchanged":
        return text, action
    for block in gamelist.game_blocks(new):
        entry = block.group(0)
        if gamelist.entry_path(entry) == found.file_name and "<name>" not in entry:
            named = gamelist.set_child(entry, "name", found.title, gamelist.eol_of(new))
            new = new[: block.start()] + named + new[block.end() :]
            break
    return new, action


# ------------------------------------------------------------------ disk


def _crc32(path: Path) -> str:
    crc = 0
    with path.open("rb") as f:
        while chunk := f.read(inbox_core.CHUNK):
            crc = zlib.crc32(chunk, crc)
    return f"{crc:08x}"


def _key(path: Path) -> Key | None:
    """The key of a file, None when no set has a file of its size (it is then not read)."""
    size = path.stat().st_size
    if not any(r.size == size for s in SETS for r in s.roms):
        return None
    return size, _crc32(path)


def _keys_in(item: Path) -> set[Key]:
    """The keys inside a zip (from its directory), of the files of a folder or of a file."""
    if item.is_symlink():
        return set()
    if item.is_file() and item.suffix.lower() == ".zip":
        return set(inbox_mame.read_zip(item, verify=False)[1])
    files = [item]
    if item.is_dir():
        files = []
        for base, dirs, names in os.walk(item):
            dirs[:] = [d for d in dirs if not inbox_core.skip_name(d)]
            files.extend(Path(base) / n for n in names if not inbox_core.skip_name(n))
    return {key for p in files if not p.is_symlink() and (key := _key(p))}


def _make_zip(out: Path, found: RomSet, sources: dict[Key, Path]) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rom in found.roms:
            info = zipfile.ZipInfo(rom.name, ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with sources[rom.key].open("rb") as r, z.open(info, "w") as w:
                shutil.copyfileobj(r, w, inbox_core.CHUNK)


@dataclass
class RunState:
    backed_up: set[Path] = field(default_factory=set)


_STATE: weakref.WeakKeyDictionary[Context, RunState] = weakref.WeakKeyDictionary()


class FbneoMdHandler:
    """Items (a zip, a folder or a loose file) that hold the game rom of one of `SETS`."""

    def validate(self, opts: Options) -> None:
        return None

    def claims(self, ctx: Context, item: Path) -> bool:
        try:
            return find_set(_keys_in(item)) is not None
        except (zipfile.BadZipFile, OSError):
            return False

    def process(self, ctx: Context, item: Path, work: Path, result: ItemResult) -> None:
        staged, notes, failures = inbox_core.stage_item(item, work, ctx.tools)
        result.notes.extend(notes)
        if failures:
            result.reasons.extend(failures)
            return
        sources: dict[Key, Path] = {}
        rels: dict[str, Key | None] = {}
        for s in staged:
            if s.path.suffix.lower() in inbox_core.SIDECAR_EXTENSIONS:
                continue
            key = rels[s.rel] = _key(s.path)
            if key:
                sources[key] = s.path
        found = find_set(sources)
        if found is None:  # the zip's directory promised a rom its content does not have
            result.reasons.append(f"{item.name}: damaged archive")
            return
        wanted = {r.key for r in found.roms}
        others = [rel for rel, key in rels.items() if key not in wanted]
        missing = [r.name for r in found.roms if r.key not in sources]
        if missing:
            result.reasons.append(
                f"{found.title} needs {', '.join(missing)} in the same item: without it "
                f"{inbox_mame.EMU_FBNEO} cannot run the game"
            )
        if others:
            result.reasons.append(
                f"not part of {found.title}, drop it as its own item: {', '.join(others[:5])}"
                + (", ..." if len(others) > 5 else "")
            )
        if missing or others:
            return
        unit = self._place(ctx, found, sources, work)
        result.units.append(unit)
        if unit.reason:
            result.reasons.append(unit.reason)

    def _place(
        self, ctx: Context, found: RomSet, sources: dict[Key, Path], work: Path
    ) -> UnitResult:
        entry = found.file_name
        res = UnitResult(SYSTEM, entry, "placed" if ctx.opts.apply else "planned")
        dest = ctx.roms / SYSTEM / entry
        own = frozenset(r.key for r in found.roms)
        try:
            if dest.exists():
                if inbox_mame.read_zip(dest, verify=ctx.opts.apply)[1] != own:
                    raise ItemFailure(
                        f"{entry}: a different file with that name is already in the library"
                    )
                res.outcome = "already" if ctx.opts.apply else "exists"
            elif ctx.opts.apply:
                built = work / entry
                _make_zip(built, found, sources)
                if inbox_mame.read_zip(built, verify=True)[1] != own:
                    raise ItemFailure(f"{entry}: the zip does not match the original")
                place_file(built, dest)
            try:
                self._gamelist(ctx, found, res)
            except gamelist.GamelistError as exc:  # placed; a rerun retries the gamelist
                res.reason = f"{entry} is in the library but the gamelist was not updated: {exc}"
        except ItemFailure as exc:
            res.outcome, res.reason = "review", str(exc)
        except zipfile.BadZipFile:
            res.outcome = "review"
            res.reason = f"{entry}: a different file with that name is already in the library"
        except OSError as exc:
            res.outcome, res.reason = "review", f"{entry}: {exc.strerror or exc}"
        return res

    def _gamelist(self, ctx: Context, found: RomSet, res: UnitResult) -> None:
        shown = "/".join(GAMELIST_REL)
        path = ctx.opts.root.joinpath(*GAMELIST_REL)
        text = inbox_mame.read_gamelist(path)
        new, action = update_list(gamelist.EMPTY_GAMELIST if text is None else text, found)
        what = f"the emulator of {found.file_name}: {inbox_mame.EMU_FBNEO}"
        if action == "unchanged":
            res.notes.append(f"gamelist {shown}: already sets {inbox_mame.EMU_FBNEO}")
        elif not ctx.opts.apply:
            verb = {"added": "add", "changed": "change"}[action]
            res.notes.append(f"gamelist {shown}: would {verb} {what}")
        else:
            seen = _STATE.setdefault(ctx, RunState()).backed_up
            res.notes.extend(inbox_mame.save_gamelist(ctx, path, new, SYSTEM, shown, seen))
            res.notes.append(f"gamelist {shown}: {action} {what}")


HANDLER = FbneoMdHandler()
