"""The NUP container (`.nup`): unencrypted Switch and Switch 2 dumps, read without keys.

`read_nup` validates the superblock and the hash of the table of contents and returns the
package records; `main_package` decides which one the file is filed as. The game data is never
read. See development/design/inbox.md, "Switch games" (NUP containers).
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from warpzone.errors import WarpzoneError

MAGIC = b"NUP\x01"
TOC_MAGIC = b"TOC\x01"
SUPERBLOCK_BYTES = 0x80
TOC_HEADER_BYTES = 0x30
PACKAGE_BYTES = 0x40
BLOB_ALIGNMENT = 16
MAX_PACKAGES = 4096
MAX_META_RECORDS = 4096
MAX_TITLE_BYTES = 4096
CHUNK = 1024 * 1024
KIND_BASE, KIND_UPDATE, KIND_ADDON = 0, 1, 2
FLAG_STANDALONE = 0x01  # an update packed without its base game
NO_DIRECTORY = 0xFFFFFFFF
TLV_TITLE = 0x0005


class NupError(WarpzoneError):
    """The file is not a NUP container warpzone can file; the message is the reason."""


@dataclass(frozen=True)
class Superblock:
    toc_offset: int
    toc_size: int
    toc_sha256: bytes
    package_count: int


@dataclass(frozen=True)
class Package:
    title_id: str
    version: int
    kind: int
    meta_offset: int = 0
    meta_size: int = 0
    standalone: bool = False  # packed without a base game, with a program and data of its own
    title: str = ""  # the title name in its meta block, "" when it has none


def parse_superblock(head: bytes, file_size: int) -> Superblock:
    """The superblock in the first bytes of a file of `file_size` bytes. Raises NupError when
    it does not describe that file."""
    if len(head) < SUPERBLOCK_BYTES or head[:3] != MAGIC[:3]:
        raise NupError("not a NUP container (bad magic)")
    if head[3] != MAGIC[3]:
        raise NupError(f"NUP format version {head[3]} is not supported")
    header_size, _, toc_offset, toc_size = struct.unpack_from("<HHQQ", head, 4)
    blob_offset, total, count, flags = struct.unpack_from("<QQII", head, 0x38)
    if flags:
        raise NupError(f"unknown NUP flags {flags:#x}")
    if total != file_size:
        raise NupError(f"the NUP header says {total} bytes but the file has {file_size}")
    if header_size < SUPERBLOCK_BYTES or toc_offset != header_size:
        raise NupError("the NUP table of contents does not follow the header")
    if blob_offset % BLOB_ALIGNMENT or not toc_offset + toc_size <= blob_offset <= file_size:
        raise NupError("the NUP table of contents runs past its region")
    if not 0 < count <= MAX_PACKAGES:
        raise NupError(f"the NUP header lists {count} package(s)")
    if TOC_HEADER_BYTES + PACKAGE_BYTES * count > toc_size:
        raise NupError("the NUP table of contents is too small for its packages")
    return Superblock(toc_offset, toc_size, head[0x18:0x38], count)


def parse_packages(toc: bytes, count: int, file_size: int) -> list[Package]:
    """The `count` package records at the start of a table of contents."""
    if len(toc) < TOC_HEADER_BYTES + PACKAGE_BYTES * count or toc[:4] != TOC_MAGIC:
        raise NupError("bad NUP table of contents")
    if struct.unpack_from("<I", toc, 4)[0] != count:
        raise NupError("the NUP header and its table of contents list different packages")
    packages: list[Package] = []
    for i in range(count):
        at = TOC_HEADER_BYTES + PACKAGE_BYTES * i
        (title_id,) = struct.unpack_from("<Q", toc, at)
        exefs, romfs, version, kind, flags = struct.unpack_from("<IIIBB", toc, at + 0x0C)
        meta_offset, meta_size = struct.unpack_from("<QI", toc, at + 0x20)
        if kind not in (KIND_BASE, KIND_UPDATE, KIND_ADDON):
            raise NupError(f"unknown NUP package kind {kind}")
        if meta_offset + meta_size > file_size:
            raise NupError("a NUP meta block runs past the end of the file")
        standalone = bool(flags & FLAG_STANDALONE) and NO_DIRECTORY not in (exefs, romfs)
        packages.append(
            Package(f"{title_id:016X}", version, kind, meta_offset, meta_size, standalone)
        )
    return packages


def main_package(packages: Sequence[Package]) -> Package:
    """The package a container is filed as: its base game, at the version of the newest update
    packed with it; else the newest update that is a whole game by itself, as a game; else its
    only package. Raises NupError when that leaves no single answer."""
    bases = [p for p in packages if p.kind == KIND_BASE]
    if len(bases) > 1:
        raise NupError(f"holds {len(bases)} base games; split it first")
    if bases:
        return replace(bases[0], version=max(p.version for p in packages if p.kind != KIND_ADDON))
    whole = [p for p in packages if p.kind == KIND_UPDATE and p.standalone]
    if whole:
        return replace(max(whole, key=lambda p: p.version), kind=KIND_BASE)
    if len(packages) != 1:
        raise NupError(f"holds {len(packages)} packages and no base game; split it first")
    return packages[0]


def _read_title(f: BinaryIO, package: Package) -> str:
    """The title name in the meta block of a package, "" when it has none that can be read."""
    at, end = package.meta_offset, package.meta_offset + package.meta_size
    for _ in range(MAX_META_RECORDS):
        if at + 8 > end:
            break
        f.seek(at)
        head = f.read(8)
        if len(head) < 8:
            break
        kind, _, size = struct.unpack("<HHI", head)
        at += 8 + size
        if at > end:
            break
        if kind == TLV_TITLE:
            if size > MAX_TITLE_BYTES:
                break
            return f.read(size).decode("utf-8", errors="replace").strip()
    return ""


def read_nup(path: Path) -> list[Package]:
    """The packages of a `.nup`, with their titles. The table of contents is trusted only once
    its SHA-256 matches the header's."""
    size = path.stat().st_size
    with path.open("rb") as f:
        block = parse_superblock(f.read(SUPERBLOCK_BYTES), size)
        f.seek(block.toc_offset)
        records = f.read(TOC_HEADER_BYTES + PACKAGE_BYTES * block.package_count)
        digest = hashlib.sha256(records)
        left = block.toc_size - len(records)
        while left > 0 and (chunk := f.read(min(CHUNK, left))):
            digest.update(chunk)
            left -= len(chunk)
        if digest.digest() != block.toc_sha256:
            raise NupError("the NUP table of contents is damaged (SHA-256 mismatch)")
        return [
            replace(p, title=_read_title(f, p))
            for p in parse_packages(records, block.package_count, size)
        ]
