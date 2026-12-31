"""Adds an emulator to a system of ES-DE's custom system list. Pure: no I/O.

ES-DE reads `custom_systems/es_systems.xml` after its own list, and a system there replaces the
bundled one of the same name whole. See development/design/profiles.md, "ES-DE emulators".
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from warpzone.errors import WarpzoneError
from warpzone.gamelist import COMMENT, eol_of, indent_before, well_formed

_SYSTEM = re.compile(r"<system>.*?</system\s*>", re.DOTALL)
_NAME = re.compile(r"<name>\s*([^<]*?)\s*</name>")
_COMMAND = re.compile(r"<command(?:\s[^>]*)?>.*?</command\s*>", re.DOTALL)
_CLOSE = re.compile(r"</systemList\s*>")


class EsdeSystemsError(WarpzoneError):
    """The system list cannot be read or edited safely; the message says why."""


def _masked(text: str) -> str:
    """`text` with its comments blanked, so positions stay and nothing inside them matches."""
    return COMMENT.sub(lambda m: " " * len(m.group(0)), text)


def _find(text: str, system: str) -> re.Match[str] | None:
    if not well_formed(text):
        raise EsdeSystemsError("it is not well-formed XML")
    for block in _SYSTEM.finditer(_masked(text)):
        name = _NAME.search(block.group(0))
        if name and name.group(1) == system:
            return block
    return None


def _command(block: str, label: str) -> str | None:
    """The `<command>` element of `block` with that label, as it is written."""
    for m in _COMMAND.finditer(block):
        if ET.fromstring(m.group(0)).get("label") == label:
            return m.group(0)
    return None


def has_command(text: str, system: str, label: str) -> bool:
    """Whether the list gives `system` an emulator called `label`."""
    block = _find(text, system)
    return block is not None and _command(block.group(0), label) is not None


def definition_problem(definition: str, system: str, label: str) -> str | None:
    """Why `definition` cannot be the `<system>` element that offers `label`, or None."""
    try:
        root = ET.fromstring(definition)
    except ET.ParseError as exc:
        return f"not one XML element ({exc})"
    if root.tag != "system" or (root.findtext("name") or "").strip() != system:
        return f"must be a <system> named {system}"
    if label not in [c.get("label") for c in root.findall("command")]:
        return f"has no <command> with the label {label!r}"
    return None


def add_command(text: str, system: str, label: str, definition: str) -> str:
    """`text` with `label` among the emulators of `system`, every other byte kept.

    A list without the system gets `definition` (a whole `<system>`, since it hides the bundled
    one) before `</systemList>`; one that has the system keeps it and gets only that command,
    after its last one, so the default emulator does not change."""
    if has_command(text, system, label):
        return text
    nl = eol_of(text)
    block = _find(text, system)
    if block is None:
        closes = list(_CLOSE.finditer(_masked(text)))
        if not closes:
            raise EsdeSystemsError("it has no <systemList>")
        at = closes[-1].start()
        lines = nl.join(f"  {line}" for line in definition.strip().splitlines())
        if indent_before(text, at) is None:
            new = f"{text[:at]}{nl}{lines}{nl}{text[at:]}"
        else:
            at = text.rfind("\n", 0, at) + 1
            new = f"{text[:at]}{lines}{nl}{text[at:]}"
    else:
        command = _command(definition, label)
        commands = list(_COMMAND.finditer(block.group(0)))
        if command is None or not commands:
            raise EsdeSystemsError(f"its system {system} has no <command>")
        start = block.start() + commands[-1].start()
        end = block.start() + commands[-1].end()
        lead = indent_before(text, start)
        new = f"{text[:end]}{nl if lead is not None else ''}{lead or ''}{command}{text[end:]}"
    if not has_command(new, system, label):
        raise EsdeSystemsError("the edited list would not be valid")
    return new
