"""Undo and redo for component moves in an assembly.

An AssemblyDocument has no ``Undo`` method, and Solid Edge's own undo does not
see changes made through its API: on Solid Edge 2026 ``StartCommand(57643)``
(Edit Undo) left an ``Occurrence.Move`` in place, on an assembly and on a part
alike. So the server keeps its own record: each tool that moves or turns a
component saves the component's matrix first, and undo puts it back with
``PutMatrix``. Only those changes can be undone in an assembly.
"""

from __future__ import annotations

from typing import Any

from .comutil import com_get

NOTHING_TO_UNDO = (
    "Nothing to undo in this assembly. Only component moves and turns made "
    "through this server since the assembly was opened can be undone."
)
NOTHING_TO_REDO = "Nothing to redo in this assembly."

# Per entry: the document's full name, the occurrence, its matrix (16 floats).
_Entry = tuple[str, Any, list[float]]
_undo: list[_Entry] = []
_redo: list[_Entry] = []


def _key(doc: Any) -> str:
    return str(com_get(doc, "FullName", "") or id(doc))


def _matrix(occurrence: Any) -> list[float]:
    # GetMatrix's one parameter is [in, out]: pass 16 floats, read the result.
    return [float(value) for value in occurrence.GetMatrix([0.0] * 16)]


def remember(doc: Any, occurrence: Any) -> None:
    """Call just before a component of ``doc`` is moved or turned."""
    key = _key(doc)
    _undo.append((key, occurrence, _matrix(occurrence)))
    _redo[:] = [entry for entry in _redo if entry[0] != key]


def _step(
    doc: Any, source: list[_Entry], target: list[_Entry], status: str, empty: str
) -> dict[str, Any]:
    key = _key(doc)
    for at in range(len(source) - 1, -1, -1):
        if source[at][0] == key:
            _, occurrence, matrix = source.pop(at)
            target.append((key, occurrence, _matrix(occurrence)))
            occurrence.PutMatrix(matrix, True)
            return {"status": status, "component": com_get(occurrence, "Name", "")}
    return {"error": empty}


def undo(doc: Any) -> dict[str, Any]:
    return _step(doc, _undo, _redo, "undone", NOTHING_TO_UNDO)


def redo(doc: Any) -> dict[str, Any]:
    return _step(doc, _redo, _undo, "redone", NOTHING_TO_REDO)


def forget(doc: Any = None) -> None:
    """Drop the record of ``doc`` (it is closing), or of every document."""
    key = None if doc is None else _key(doc)
    for entries in (_undo, _redo):
        entries[:] = [entry for entry in entries if key is not None and entry[0] != key]
