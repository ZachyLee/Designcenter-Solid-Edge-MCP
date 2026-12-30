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

A part with mates takes others along: Solid Edge solves the relations at each ``Move`` and
``PutMatrix``. In a chat a nut stood 2.5 m away after its bolt was moved in many steps, and no
reply said so (30 Dec 2026). So the places of all parts of that assembly are read before such a
move and after it, and what went along is told and put back too. A part without relations, as
in every imported assembly, costs only the look at its relations.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Iterator
from typing import Any

from .comutil import com_get, document_path
from .constants import AssemblyRelationConstants
from .invoke import FILLED, Member

NOTHING_TO_UNDO = (
    "Nothing to undo in this assembly. Only component moves and turns made "
    "through this server since the assembly was opened can be undone."
)
NOTHING_TO_REDO = "Nothing to redo in this assembly."

# Per entry: the document's full name, and each occurrence with its matrix (16 floats).
_Places = list[tuple[Any, list[float]]]
# Per document that shows its exploded view: where the parts belong.
_apart: dict[str, _Places] = {}


def _key(doc: Any) -> str:
    return document_path(doc) or str(id(doc))


def _matrix(occurrence: Any) -> list[float]:
    # GetMatrix's one parameter is [in, out]: pass 16 floats, read the result.
    return [float(value) for value in occurrence.GetMatrix([0.0] * 16)]


def is_linked(occurrence: Any) -> bool:
    """Whether a relation other than ground holds the component."""
    relations = com_get(occurrence, "Relations3d")
    return any(
        relations.Item(at + 1).Type != AssemblyRelationConstants.igGroundRelation3d
        for at in range(int(com_get(relations, "Count", 0)))
    )


class Neighbours:
    """All parts of one assembly, with their places at the time this was made."""

    #: Putting one part back can take another along, so it is done again.
    _ROUNDS = 5

    def __init__(self, collection: Any) -> None:
        item = Member("Item")
        self.collection = collection
        self.parts = [item(collection, at + 1) for at in range(int(collection.Count))]
        self.read = Member("GetMatrix", types=(FILLED,))
        self.was = self.now()
        #: Which of them the record of a move holds, in its order.
        self.recorded: list[int] = []
        #: The part that was asked to move, when its number here is not that of its path.
        self.asked: int | None = None

    def named(self, name: str) -> int:
        """The index of a part. A subassembly counts its parts in another order seen from above
        than in its own file (Solid Edge 2026)."""
        return next(at for at in range(len(self.parts)) if self.item(at).Name == name)

    def now(self) -> list[list[float]]:
        return [[float(v) for v in self.read(part, [0.0] * 16)] for part in self.parts]

    def strayed(self) -> dict[int, list[float]]:
        """The parts that are not where they were, by index, with their places of now."""
        return {
            at: now
            for at, (was, now) in enumerate(zip(self.was, self.now(), strict=True))
            if max(abs(a - b) for a, b in zip(was, now, strict=True)) > 1e-7
        }

    def item(self, at: int) -> Any:
        return self.collection.Item(at + 1)

    def home(self) -> list[str]:
        """Put them all back; the names of those that did not go."""
        for _ in range(self._ROUNDS):
            strayed = self.strayed()
            if not strayed:
                return []
            for at in strayed:
                part, goal = self.item(at), self.was[at]
                part.PutMatrix(goal, True)
                off = [a - b for a, b in zip(goal[12:15], _matrix(part)[12:15], strict=True)]
                if math.hypot(*off) > 1e-7:
                    # Its mates pull it away by a fixed way, each time: aim past the place by
                    # that much. Without this a nut never came home (Solid Edge 2026).
                    past = [a + b for a, b in zip(goal[12:15], off, strict=True)]
                    part.PutMatrix([*goal[:12], *past, goal[15]], True)
        return [str(self.item(at).Name) for at in self.strayed()]


def neighbours(occurrence: Any, collection: Any) -> Neighbours | None:
    """The parts around ``occurrence`` in its assembly, or None when it is linked to none."""
    return Neighbours(collection) if is_linked(occurrence) else None


#: The document, the parts and where they were, and for a linked part all those around it.
_Entry = tuple[str, _Places, Neighbours | None]
_undo: list[_Entry] = []
_redo: list[_Entry] = []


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


def remember(doc: Any, *occurrences: Any, around: Neighbours | None = None) -> None:
    """Call just before components of ``doc`` are moved or turned, together one change.

    around: the parts as they stood before any trial moves."""
    need_together(doc)
    if around is None and any(is_linked(occurrence) for occurrence in occurrences):
        around = Neighbours(doc.Occurrences)
    places = [(occurrence, _matrix(occurrence)) for occurrence in occurrences]
    remember_places(doc, places, around)


def remember_places(doc: Any, places: _Places, around: Neighbours | None = None) -> None:
    """The same, for components that have moved already: where each was."""
    key = _key(doc)
    _undo.append((key, places, around))
    _redo[:] = [entry for entry in _redo if entry[0] != key]


def latest() -> _Entry | None:
    """The newest record: a tool that moved something has left a new one."""
    return _undo[-1] if _undo else None


def went_along(index: int) -> list[tuple[int, str, float]] | None:
    """After the newest move, of the part at ``index``: the others that moved: index, name, way.

    They go into the record of that move. None: the part itself did not move, so all were put
    back and the record is gone."""
    _, places, around = _undo[-1]
    if around is None:
        return []
    index = index if around.asked is None else around.asked
    strayed = around.strayed()
    if strayed.pop(index, None) is None:
        around.home()
        _undo.pop()
        return None
    around.recorded = [index, *strayed]
    places += [(around.item(at), around.was[at]) for at in strayed]
    return [
        (at, str(around.item(at).Name), math.dist(now[12:15], around.was[at][12:15]))
        for at, now in strayed.items()
    ]


def _step(
    doc: Any, source: list[_Entry], target: list[_Entry], status: str, empty: str
) -> dict[str, Any]:
    key = _key(doc)
    for at in range(len(source) - 1, -1, -1):
        if source[at][0] == key:
            _, places, around = source.pop(at)
            now = [(occurrence, _matrix(occurrence)) for occurrence, _ in places]
            target.append((key, now, around))
            left: list[str] = []
            if around and around.recorded and around.collection.Count == len(around.parts):
                # The others stay where they are now, also when these pull at them.
                whole = Neighbours(around.collection)
                for index, (_, matrix) in zip(around.recorded, places, strict=True):
                    whole.was[index] = matrix
                left = whole.home()
            else:
                _put(places)
            names = [com_get(occurrence, "Name", "") for occurrence, _ in places]
            reply: dict[str, Any] = {"status": status, "component": ", ".join(names)}
            if left:
                reply["not_put_back"] = left
            return reply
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
