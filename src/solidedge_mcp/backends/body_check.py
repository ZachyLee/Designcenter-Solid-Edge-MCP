"""Find and repair faults in the body of a part, such as a damaged import.

Verified on Solid Edge 2026 with files damaged on purpose (25 Dec 2026):

* ``Model.GetFaultsOfBody`` names the faults of a solid. It says nothing about a part that came
  in as loose surfaces: with one side missing it gave 0 faults, no solid (``Constructions``
  instead of ``Models``) and a volume 75 times too big. So the solid itself is checked too.
* ``HealAndOptimizeBodyEx`` with heal alone changed nothing. With optimize and clean it repaired
  a hole wall that was off its edges by 0.2 mm (the edges went to the wall). A wall off its corner
  points took two passes: the first moved the points and left the edges off. It did not repair a
  hole that crosses the side of the plate, or a missing face, and it raises nothing then: only a
  second check tells.
* It answers 0x807B0051 on a synchronous body while the document is in ordered mode.
* It leaves no feature. ``Document.Undo`` takes it back, but after a face edit only when the
  modeling mode is switched first, and never after a save. So a copy is kept too.
* ``GetSmallFacesOfBody`` gives areas, though the page calls them sizes.
* Thin faces and short edges are not faults, and the repair leaves them: sound parts have them.

All lengths here are metres, as in every backend.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import uuid
from typing import Any

from .comutil import com_get, late_bound
from .constants import DocumentTypeConstants, FaceQueryConstants
from .errors import com_hresult
from .invoke import (
    IN,
    OUT,
    VT_ARRAY,
    VT_BYREF,
    VT_DISPATCH,
    VT_I4,
    VT_R8,
    invoke_method,
)

_COUNT = (VT_BYREF | VT_I4, OUT)
_OBJECTS = (VT_BYREF | VT_ARRAY | VT_DISPATCH, OUT)
_NUMBERS = (VT_BYREF | VT_ARRAY | VT_R8, OUT)
_FAULT_TYPES = (_COUNT, _OBJECTS, _COUNT, _OBJECTS, (VT_BYREF | VT_ARRAY | VT_I4, OUT), _NUMBERS)
_DETAIL_TYPES = ((VT_R8, IN), _COUNT, _OBJECTS, _NUMBERS)

#: GNTTypePropertyConstants.igFace, igEdge, igVertex.
_KINDS = {167551075: "face", 167551093: "edge", 167551101: "corner point"}
#: FaultStates is documented nowhere; these three were made on purpose and read back.
_MEANING = {
    13804: "two edges of a face cross each other",
    13822: "a corner point does not lie on its face",
    13823: "an edge does not lie on its face",
}
#: Faces thinner and edges shorter than this are listed when the caller gives no size.
_SMALL = 0.0001
#: Most entries per list in a reply; the counts are always complete.
_MOST_ITEMS = 20
_WRONG_MODE = 0x807B0051
#: ModelingModeConstants: seModelingModeSynchronous, seModelingModeOrdered.
_SYNCHRONOUS = 1
_ORDERED = 2
_MOST_PASSES = 3
#: Every pass is an undo step, and so can the mode switches made here be: up to 2 were seen.
_MOST_UNDOS = _MOST_PASSES + 3

#: Per body: the volume, the number of faces, and the faults (code and what they are between).
_State = list[tuple[float, int, list[tuple[Any, ...]]]]


def _models(doc: Any) -> list[Any]:
    """The solid models of the part, or its imported surfaces when it has no solid."""
    for name in ("Models", "Constructions"):
        found = com_get(doc, name)
        count = int(com_get(found, "Count", 0) or 0)
        if count:
            return [found.Item(index) for index in range(1, count + 1)]
    raise ValueError("There is no body to check. Open the part itself first, not an assembly.")


def _items(collection: Any) -> list[Any]:
    return [collection.Item(index) for index in range(1, int(collection.Count) + 1)]


def _face_ids(entity: Any, kind: str) -> list[int]:
    """The face itself, or the faces that meet at an edge or a corner point."""
    if kind == "face":
        return [entity.ID]
    if kind == "edge":  # an Edge has no Faces property
        found = invoke_method(entity, "GetFaces", (_COUNT, _OBJECTS))[1]
        return [late_bound(face).ID for face in found or ()]
    return [face.ID for face in _items(entity.Faces)]


def _faults(model: Any) -> list[dict[str, Any]]:
    _, first, _, second, states, _ = invoke_method(model, "GetFaultsOfBody", _FAULT_TYPES)
    faults = []
    for index, entity in enumerate(first or ()):
        code = states[index] if index < len(states or ()) else None
        between, ids = [], set()
        for each in (entity, second[index] if index < len(second or ()) else None):
            if each is None:
                continue
            each = late_bound(each)
            kind = _KINDS.get(com_get(each, "Type"), "part of the body")
            between.append(f"{kind} {com_get(each, 'ID')}")
            with contextlib.suppress(Exception):
                ids.update(_face_ids(each, kind))
        faults.append(
            {
                "problem": _MEANING.get(int(code or 0), "a fault that Solid Edge does not explain"),
                "between": between,
                "face_ids": sorted(ids),
                "code": code,
            }
        )
    return faults


def _open_face_ids(body: Any) -> list[int]:
    """The faces with an edge that no other face shares: they surround a gap in the skin."""
    owners: dict[int, list[int]] = {}
    for face in _items(body.Faces(FaceQueryConstants.igQueryAll)):
        for edge in _items(face.Edges):
            owners.setdefault(edge.ID, []).append(face.ID)
    return sorted({ids[0] for ids in owners.values() if len(ids) == 1})


def _small(model: Any, name: str, size: float, id_key: str, size_key: str) -> dict[str, Any]:
    count, entities, sizes = invoke_method(model, name, _DETAIL_TYPES, size)
    pairs = sorted(zip(sizes or (), (late_bound(each).ID for each in entities or ()), strict=False))
    return {
        "count": count,
        "items": [{id_key: each, size_key: value} for value, each in pairs[:_MOST_ITEMS]],
    }


def check(doc: Any, tolerance: float = 0.0) -> dict[str, Any]:
    """Say whether the part is one sound solid, and what is wrong with it. Changes nothing."""
    size = tolerance if tolerance > 0 else _SMALL
    bodies = []
    for index, model in enumerate(_models(doc)):
        faults = _faults(model)
        solid = bool(model.Body.IsSolid)
        found: dict[str, Any] = {
            "index": index,
            "solid": solid,
            "sound": solid and not faults,
            "fault_count": len(faults),
            "faults": faults[:_MOST_ITEMS],
            "thin_faces": _small(model, "GetSliverFacesOfBody", size, "face_id", "width"),
            "tiny_faces": _small(model, "GetSmallFacesOfBody", size, "face_id", "area"),
            "short_edges": _small(model, "GetShorterEdgesOfBody", size, "edge_id", "length"),
        }
        if not solid:
            found["faces_around_gaps"] = _open_face_ids(model.Body)
        bodies.append(found)
    sound = all(body["sound"] for body in bodies)
    reply = {"status": "checked", "sound": sound, "tolerance": size, "bodies": bodies}
    if any(not body["solid"] for body in bodies):
        reply["note"] = (
            "The part is not a solid: it is a skin of surfaces, and faces_around_gaps border on "
            "what is missing. Its volume and mass mean nothing. repair_body cannot close it: ask "
            "for a new export, or model the part again."
        )
    elif not sound:
        reply["note"] = (
            "Solid Edge can stop at the first fault of a face, so there can be more. "
            "face_operation, type repair_body, tries to repair it and can be undone."
        )
    return reply


def _state(doc: Any) -> _State:
    """Volume, faces and faults of every body: a failed repair can swap one fault for another."""
    return [
        (
            model.Body.Volume,
            model.Body.Faces(FaceQueryConstants.igQueryAll).Count,
            [(fault["code"], *fault["between"]) for fault in _faults(model)],
        )
        for model in _models(doc)
    ]


def _count(state: _State) -> int:
    return sum(len(faults) for _, _, faults in state)


def _same(one: _State, other: _State) -> bool:
    return len(one) == len(other) and all(
        a[1:] == b[1:] and abs(a[0] - b[0]) <= 1e-9 * abs(a[0])
        for a, b in zip(one, other, strict=True)
    )


def _heal(doc: Any) -> None:
    for _ in range(_MOST_PASSES):
        old = _state(doc)
        for model in _models(doc):
            if _faults(model):
                model.HealAndOptimizeBodyEx(True, True, True, False, False, "")
        new = _state(doc)
        if not _count(new) or _same(old, new):
            return


def run(doc: Any) -> None:
    """Heal until no fault is left or a pass changes nothing, in the mode Solid Edge accepts."""
    try:
        _heal(doc)
    except Exception as e:
        if com_hresult(e) != _WRONG_MODE or com_get(doc, "ModelingMode") != _ORDERED:
            raise
        doc.ModelingMode = _SYNCHRONOUS
        try:
            _heal(doc)
        finally:
            with contextlib.suppress(Exception):
                doc.ModelingMode = _ORDERED


def take_back(doc: Any, before: _State, copy: str) -> None:
    """Undo a repair with Solid Edge's own undo, and check that the body is the old one."""
    mode = com_get(doc, "ModelingMode")
    # After a face edit Undo does nothing until the mode is switched (Solid Edge 2026).
    for each in (_ORDERED, _SYNCHRONOUS):
        with contextlib.suppress(Exception):
            doc.ModelingMode = each
    steps = 0
    while not _same(_state(doc), before) and steps < _MOST_UNDOS:
        doc.Undo()
        steps += 1
    back = _same(_state(doc), before)
    if not back:  # those steps were something else: give them back
        for _ in range(steps):
            with contextlib.suppress(Exception):
                doc.Redo()
    with contextlib.suppress(Exception):
        doc.ModelingMode = mode
    if not back:
        raise RuntimeError(
            "The repair was NOT undone: Solid Edge cannot take it back any more, as after a save. "
            f"The part from before the repair is in {copy}"
        )


def _copy(doc: Any) -> str:
    sheet = com_get(doc, "Type") == DocumentTypeConstants.igSheetMetalDocument
    # shortcut: these copies are never deleted here, clean the folder when it grows too big.
    folder = os.path.join(tempfile.gettempdir(), "solidedge-mcp-before-repair")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{uuid.uuid4().hex}{'.psm' if sheet else '.par'}")
    doc.SaveCopyAs(path)
    return path


def repair(doc: Any) -> tuple[dict[str, Any], tuple[_State, str] | None]:
    """Repair the faults. Returns the reply and, when something changed, what undo needs."""
    if not com_get(com_get(doc, "Models"), "Count", 0):
        _models(doc)
        raise ValueError(
            "This part is not a solid but a skin of surfaces, and repair_body cannot close it. "
            "query_body, property check, names the faces around the gaps. Nothing was changed."
        )
    before = _state(doc)
    faults = _count(before)
    if not faults:
        return {
            "status": "unchanged",
            "faults_before": 0,
            "faults_left": 0,
            "note": "Solid Edge finds no faults in this part, so there was nothing to repair.",
        }, None
    copy = _copy(doc)
    try:
        run(doc)
        left = _count(_state(doc))
    except Exception:
        with contextlib.suppress(Exception):
            take_back(doc, before, copy)
        raise
    if left >= faults:
        if not _same(_state(doc), before):
            take_back(doc, before, copy)
        raise RuntimeError(
            f"Solid Edge could not repair this part: {left} faults are left (it had {faults}). The "
            "part is as it was. query_body, property check, says where they are: ask for a new "
            "export, or remove the faulty faces and model that place again."
        )
    reply: dict[str, Any] = {
        "status": "repaired" if left == 0 else "partly_repaired",
        "faults_before": faults,
        "faults_left": left,
        "copy_before_repair": copy,
        "note": (
            "A repair moves edges or faces to make them fit, so sizes at the repaired place can "
            "differ from the original design: say so. undo_redo takes it back until a save."
        ),
    }
    if left:
        reply["note"] = "The part is NOT sound yet: faults are left. " + reply["note"]
    return reply, (before, copy)
