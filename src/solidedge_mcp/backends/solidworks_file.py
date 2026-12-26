"""The configurations a SolidWorks file holds, read from the file itself.

Solid Edge 2026 imports only the configuration that was active at the last save, and says nothing
about the others. A file of SolidWorks 2015 or newer lists them all in readable XML (verified on
the overender sample, 26 Dec 2026: all 86 places equal to what Solid Edge imported, to 1e-15).

The file is a row of records: a fixed mark, sizes, the name with the two halves of each byte
swapped, then the content packed with raw deflate. An older file is an OLE file and is not read.

The file comes from a stranger, so every size in it is checked before it is used.
"""

from __future__ import annotations

import math
import os
import re
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from xml.etree import ElementTree

_MARK = b"\x14\x00\x06\x00\x08\x00"
_HEAD = struct.Struct("<4sIIII")  # unknown, checksum, packed size, real size, length of the name
#: The sample's largest is 0.4 MB, for 86 parts in 8 configurations.
_MOST_BYTES = 64 * 1024 * 1024
_TREE = "swXmlContents/COMPINSTANCETREE"
_FEATURES = "swXmlContents/Features"
_ABOUT = "docProps/ISolidWorksInformation.xml"


@dataclass
class Placed:
    """One top-level part of an assembly in one configuration; matrix in metres."""

    file: str
    configuration: str
    left_out: bool
    hidden: bool
    matrix: list[float]


@dataclass
class Configurations:
    names: list[str]
    last_saved: str = ""
    #: SolidWorks did not rebuild these at the last save: what is stored may be old.
    stale: list[str] = field(default_factory=list)
    #: Assembly only: configuration -> its parts, in the order Solid Edge imports them.
    parts: dict[str, list[Placed]] = field(default_factory=dict)


def _streams(data: bytes, wanted: set[str]) -> Iterator[tuple[str, bytes]]:
    at = data.find(_MARK)
    while at >= 0:
        start = at + len(_MARK) + _HEAD.size
        if start > len(data):
            return
        _, _, packed, size, length = _HEAD.unpack_from(data, at + len(_MARK))
        at = data.find(_MARK, at + 1)
        if not 0 < length <= 260 or start + length + packed > len(data) or size > _MOST_BYTES:
            continue
        swapped = data[start : start + length]
        name = bytes((byte << 4 | byte >> 4) & 255 for byte in swapped).decode("latin-1")
        if name not in wanted:
            continue
        body = data[start + length : start + length + packed]
        try:
            yield name, zlib.decompressobj(-15).decompress(body, _MOST_BYTES)
        except zlib.error:
            continue


def _xml(content: bytes) -> ElementTree.Element | None:
    if b"<!" in content.replace(b"<!--", b""):  # no DOCTYPE, so no entities that blow up
        return None
    try:
        return ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError):
        return None


def _named(root: ElementTree.Element, tag: str) -> Iterator[ElementTree.Element]:
    return (each for each in root.iter() if str(each.tag).rpartition("}")[2] == tag)


def _matrix(text: str) -> list[float]:
    values = [float(part) for part in text.split()]
    if len(values) != 16 or not all(math.isfinite(value) for value in values):
        raise ValueError("a place in the SolidWorks file is not 16 numbers")
    return values


def _placed(reference: ElementTree.Element) -> Placed:
    return Placed(
        file=reference.get("swName", "").lower(),
        configuration=reference.get("swConfigurationName", ""),
        left_out=reference.get("swSuppressed") == "YES",
        hidden=reference.get("swHidden", "NO") != "NO",
        matrix=_matrix(reference.get("swTransform", "")),
    )


def _assembly(root: ElementTree.Element) -> Configurations:
    found = Configurations(names=[])
    model_of: dict[str | None, str] = {}  # by its id, so a renamed file is read too
    for each in _named(root, "swConfiguration"):
        name = each.get("swName", "")
        found.names.append(name)
        model_of[each.get("swModelRef", "")] = name
        if each.get("swMostRecentConfiguration") == "YES":
            found.last_saved = name
        if each.get("swConfigurationNeedsUpdate") == "YES":
            found.stale.append(name)
    for model in _named(root, "swModel"):
        owner = model_of.get(model.get("id"))
        if owner is not None:
            parts = [_placed(each) for each in _named(model, "swReference")]
            if parts:
                found.parts[owner] = parts
    return found


def configurations(path: str) -> Configurations | None:
    """The configurations of a .sldasm or .sldprt; None when the file does not tell."""
    with open(path, "rb") as file:
        data = file.read()
    found: Configurations | None = None
    last_saved = ""
    for name, content in _streams(data, {_TREE, _FEATURES, _ABOUT}):
        if name == _ABOUT:
            about = re.search(rb"SW-Configuration Name[^>]*>(?:\s*<[^>]*>)*([^<]+)<", content)
            last_saved = about.group(1).decode("utf-8", "replace").strip() if about else ""
            continue
        root = _xml(content)
        if root is None:
            continue
        if name == _TREE:
            found = _assembly(root)
        elif found is None:
            names = [each.get("swConfigurationName", "") for each in _named(root, "swModel")]
            found = Configurations(names=list(dict.fromkeys(filter(None, names))))
    if found is None or not found.names:
        return None
    found.last_saved = found.last_saved or last_saved
    return found


def beside(path: str) -> str | None:
    """The SolidWorks file a Solid Edge file was made from: same folder, same name."""
    base, extension = os.path.splitext(path)
    twin = base + (".sldasm" if extension.lower() == ".asm" else ".sldprt")
    return twin if os.path.isfile(twin) else None
