"""Undo and redo for component moves in an assembly.

An AssemblyDocument has no ``Undo`` method, and Solid Edge's own undo does not
see changes made through its API: on Solid Edge 2026 ``StartCommand(57643)``
(Edit Undo) left an ``Occurrence.Move`` in place, on an assembly and on a part
alike. So the server keeps its own record: each tool that moves or turns a
component saves the component's matrix first, and undo puts it back with
``PutMatrix``. Only those changes can be undone in an assembly.

The exploded view of this server is such a record too: the parts are really moved
apart, because ``AutoExplode`` leaves an assembly without mates as it is. A save
puts them back for the time it takes, so the file never holds the parts apart.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

from .comutil import com_get, document_path

NOTHING_TO_UNDO = (
    "Nothing to undo in this assembly. Only component moves and turns made "
    "through this server since the assembly was opened can be undone."
)
NOTHING_TO_REDO = "Nothing to redo in this assembly."

# Per entry: the document's full name, and each occurrence with its matrix (16 floats).
_Places = list[tuple[Any, list[float]]]
_Entry = tuple[str, _Places]
_undo: list[_Entry] = []
_redo: list[_Entry] = []
# Per document that shows its exploded view: where the parts belong.
_apart: dict[str, _Places] = {}


def _key(doc: Any) -> str:
    return document_path(doc) or str(id(doc))


def _matrix(occurrence: Any) -> list[float]:
    # GetMatrix's one parameter is [in, out]: pass 16 floats, read the result.
    return [float(value) for value in occurrence.GetMatrix([0.0] * 16)]


def need_together(doc: Any) -> None:
    """Refuse a change that would mix up real places with those of the exploded view."""
    if _key(doc) in _apart:
        raise ValueError(
            "The exploded view is on, so the parts are not at their real places. Close it "
            "first: manage_component, action 'collapse'."
        )


def _put(places: _Places) -> None:
    for occurrence, matrix in places:
        occurrence.PutMatrix(matrix, True)


def explode(doc: Any, places: _Places) -> None:
    """Move components to ``places`` for show, and keep where they belong."""
    need_together(doc)
    _apart[_key(doc)] = [(occurrence, _matrix(occurrence)) for occurrence, _ in places]
    _put(places)


def collapse(doc: Any) -> int:
    """Put the parts of an exploded view back; how many there were."""
    places = _apart.get(_key(doc), [])
    _put(places)
    _apart.pop(_key(doc), None)
    return len(places)


@contextlib.contextmanager
def together(doc: Any) -> Iterator[None]:
    """The parts of an exploded view at their real places, for the time of a save."""
    key = _key(doc)
    belong = _apart.get(key, [])
    apart = [(occurrence, _matrix(occurrence)) for occurrence, _ in belong]
    _put(belong)
    try:
        yield
    finally:
        _put(apart)
        if belong and _key(doc) != key:  # saved under a new name
            _apart[_key(doc)] = _apart.pop(key)


def remember(doc: Any, *occurrences: Any) -> None:
    """Call just before components of ``doc`` are moved or turned, together one change."""
    need_together(doc)
    remember_places(doc, [(occurrence, _matrix(occurrence)) for occurrence in occurrences])


def remember_places(doc: Any, places: _Places) -> None:
    """The same, for components that have moved already: where each was."""
    key = _key(doc)
    _undo.append((key, places))
    _redo[:] = [entry for entry in _redo if entry[0] != key]


def latest() -> _Entry | None:
    """The newest record: a tool that moved something has left a new one."""
    return _undo[-1] if _undo else None


def _step(
    doc: Any, source: list[_Entry], target: list[_Entry], status: str, empty: str
) -> dict[str, Any]:
    key = _key(doc)
    for at in range(len(source) - 1, -1, -1):
        if source[at][0] == key:
            _, places = source.pop(at)
            target.append((key, [(occurrence, _matrix(occurrence)) for occurrence, _ in places]))
            _put(places)
            names = [com_get(occurrence, "Name", "") for occurrence, _ in places]
            return {"status": status, "component": ", ".join(names)}
    return {"error": empty}


def undo(doc: Any) -> dict[str, Any]:
    if collapse(doc):
        return {"status": "undone", "component": "the exploded view"}
    return _step(doc, _undo, _redo, "undone", NOTHING_TO_UNDO)


def redo(doc: Any) -> dict[str, Any]:
    need_together(doc)
    return _step(doc, _redo, _undo, "redone", NOTHING_TO_REDO)


def forget(doc: Any = None) -> None:
    """Drop the record of ``doc`` (it is closing), or of every document."""
    key = None if doc is None else _key(doc)
    for entries in (_undo, _redo):
        entries[:] = [entry for entry in entries if key is not None and entry[0] != key]
    for each in [key] if key is not None else list(_apart):
        _apart.pop(each, None)
