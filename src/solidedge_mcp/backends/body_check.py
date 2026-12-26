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

from . import face_places, sync_edits
from .comutil import com_get, late_bound
from .constants import DocumentTypeConstants, FaceQueryConstants
from .errors import com_hresult
from .face_places import Box, Place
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
#: Undo steps besides the heals: the mode switches made here can be steps too (up to 2 seen).
_MORE_UNDOS = 3
#: Looking for gaps asks for every edge of every face: not on a body with more faces than this.
_MOST_FACES_WALKED = 1000
#: Open edges this close belong to the same gap.
_TOUCH = 1e-5
#: Most faces put into words at one fault.
_MOST_WORDS = 4
_NOT_SOUND = "The part is NOT sound yet: faults are left. "

#: Per body: the volume, the number of faces, whether it is a solid, and the faults (code and
#: what they are between).
_State = list[tuple[float, int, bool, list[tuple[Any, ...]]]]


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


def _where(faces: dict[int, Any], ids: Any, body: Box) -> str:
    """The faces at a fault in words, the round ones first: a hole is what people recognise."""
    places = [face_places.read(faces[each]) for each in ids if each in faces]
    places.sort(key=lambda place: place.radius is None)
    return "; ".join(face_places.describe(place, body) for place in places[:_MOST_WORDS])


def _faults(model: Any, words: bool = False) -> list[dict[str, Any]]:
    _, first, _, second, states, _ = invoke_method(model, "GetFaultsOfBody", _FAULT_TYPES)
    faults = []
    body, faces = None, {}
    if words and first:
        with contextlib.suppress(Exception):
            body = sync_edits.face_box(model.Body)
            faces = {each.ID: each for each in _items(_all_faces(model.Body))}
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
        fault = {
            "problem": _MEANING.get(int(code or 0), "a fault that Solid Edge does not explain"),
            "between": between,
            "face_ids": sorted(ids),
            "code": code,
        }
        if body and index < _MOST_ITEMS:
            with contextlib.suppress(Exception):
                fault["where"] = _where(faces, fault["face_ids"], body)
        faults.append(fault)
    return faults


def _all_faces(body: Any) -> Any:
    return body.Faces(FaceQueryConstants.igQueryAll)


def _gaps(edges: list[Any], body: Any) -> list[dict[str, Any]]:
    """Each gap in words: the open edges that touch each other go round one gap."""
    whole = sync_edits.face_box(body)
    groups: list[Box] = []
    for edge in edges:
        low, high = sync_edits.face_box(edge)
        apart = []
        for other_low, other_high in groups:
            if all(
                low[k] <= other_high[k] + _TOUCH and other_low[k] <= high[k] + _TOUCH
                for k in range(3)
            ):
                low = (
                    min(low[0], other_low[0]),
                    min(low[1], other_low[1]),
                    min(low[2], other_low[2]),
                )
                high = (
                    max(high[0], other_high[0]),
                    max(high[1], other_high[1]),
                    max(high[2], other_high[2]),
                )
            else:
                apart.append((other_low, other_high))
        groups = [*apart, (low, high)]
    return [
        {
            "where": face_places.where(group, whole),
            "size": [group[1][k] - group[0][k] for k in range(3)],
        }
        for group in groups[:_MOST_ITEMS]
    ]


def _open_faces(body: Any) -> dict[str, Any]:
    """The faces with an edge that no other face shares: they surround a gap in the skin."""
    faces = body.Faces(FaceQueryConstants.igQueryAll)
    if faces.Count > _MOST_FACES_WALKED:
        return {"note": f"Not looked for: the body has {faces.Count} faces, too many to walk."}
    owners: dict[int, list[int]] = {}
    edges: dict[int, Any] = {}
    for face in _items(faces):
        for edge in _items(face.Edges):
            owners.setdefault(edge.ID, []).append(face.ID)
            edges[edge.ID] = edge
    alone = [each for each, ids in owners.items() if len(ids) == 1]
    ids = sorted({owners[each][0] for each in alone})
    found: dict[str, Any] = {"count": len(ids), "face_ids": ids[:_MOST_ITEMS]}
    with contextlib.suppress(Exception):
        found["gaps"] = _gaps([edges[each] for each in alone], body)
    return found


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
        faults = _faults(model, words=True)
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
            found["faces_around_gaps"] = _open_faces(model.Body)
        bodies.append(found)
    sound = all(body["sound"] for body in bodies)
    reply = {"status": "checked", "sound": sound, "tolerance": size, "bodies": bodies}
    if any(not body["solid"] for body in bodies):
        reply["note"] = (
            "The part is not a solid: it is a skin of surfaces, and faces_around_gaps says where "
            "something is missing. Tell the user the place in words. Its volume and mass mean "
            "nothing. repair_body cannot close it: ask for a new export, or model the part again."
        )
    elif not sound:
        reply["note"] = (
            "Tell the user where it is in words, not by face id. Solid Edge can stop at the first "
            "fault of a face, so there can be more. face_operation, type repair_body, tries to "
            "repair it and can be undone."
        )
    surfaces = int(com_get(com_get(doc, "Constructions"), "Count", 0) or 0)
    if surfaces and com_get(com_get(doc, "Models"), "Count", 0):
        reply["surfaces_not_checked"] = surfaces
        reply["surfaces_note"] = (
            "The part also has surface bodies beside the solid, and they were not checked. In an "
            "import they can be a body that did not come in whole: say so."
        )
    return reply


def _state(doc: Any) -> _State:
    """Volume, faces and faults of every body: a failed repair can swap one fault for another."""
    return [
        (
            model.Body.Volume,
            model.Body.Faces(FaceQueryConstants.igQueryAll).Count,
            bool(model.Body.IsSolid),
            [(fault["code"], *fault["between"]) for fault in _faults(model)],
        )
        for model in _models(doc)
    ]


def _count(state: _State) -> int:
    return sum(len(faults) for *_, faults in state)


def _solid(state: _State) -> bool:
    """Solid Edge names no faults in a body that is not a solid, so no faults says nothing."""
    return all(solid for _, _, solid, _ in state)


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
    steps, most = 0, _MOST_PASSES * len(before) + _MORE_UNDOS
    while not _same(_state(doc), before) and steps < most:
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


def copy_beside(doc: Any, when: str = "before repair") -> str:
    """Save the part beside itself, so that whoever deletes its folder deletes the copy too."""
    sheet = com_get(doc, "Type") == DocumentTypeConstants.igSheetMetalDocument
    folder, name = os.path.split(str(com_get(doc, "FullName", "") or ""))
    if not os.path.isdir(folder):  # never saved
        # shortcut: a copy in the temp folder is never deleted here.
        folder = os.path.join(tempfile.gettempdir(), "solidedge-mcp-before-repair")
        os.makedirs(folder, exist_ok=True)
    stem = f"{os.path.splitext(name)[0]} {when} {uuid.uuid4().hex[:8]}"
    path = os.path.join(folder, f"{stem}{'.psm' if sheet else '.par'}")
    doc.SaveCopyAs(path)
    return path


def drop(copy: str) -> None:
    """The part is as it was, so its copy has no use."""
    with contextlib.suppress(OSError):
        os.remove(copy)


def again(doc: Any) -> dict[str, Any]:
    """Redo: repair once more, and say what is left this time."""
    run(doc)
    state = _state(doc)
    left = _count(state)
    if left or not _solid(state):
        return {"faults_left": left, "note": _NOT_SOUND + "Check it with query_body."}
    return {"faults_left": 0}


def _differences(doc: Any, before: list[dict[int, Place] | None]) -> dict[str, Any]:
    """What the repair did to the faces, body by body, in one list."""
    unread = {"changes_unknown": "The faces could not be compared: sizes can differ. Say so."}
    reply: dict[str, Any] = {}
    # The repair is done: a face that cannot be read must not hide that, or lose its undo.
    try:
        for model, old in zip(_models(doc), before, strict=True):
            new = face_places.read_all(model.Body)
            if old is None or new is None:
                return unread
            found = face_places.changes(old, new, sync_edits.face_box(model.Body))
            for key, entries in found.items():
                reply.setdefault(key, []).extend(entries)
    except Exception:
        return unread
    return reply


def repair(doc: Any) -> tuple[dict[str, Any], tuple[_State, str] | None]:
    """Repair the faults. Returns the reply and, when something changed, what undo needs."""
    before = _state(doc)
    if not com_get(com_get(doc, "Models"), "Count", 0) or not _solid(before):
        raise ValueError(
            "This part is not a solid but a skin of surfaces, and repair_body cannot close it. "
            "query_body, property check, names the faces around the gaps. Nothing was changed."
        )
    faults = _count(before)
    if not faults:
        return {
            "status": "unchanged",
            "faults_before": 0,
            "faults_left": 0,
            "note": "Solid Edge finds no faults in this part, so there was nothing to repair.",
        }, None
    copy = copy_beside(doc)
    faces = [face_places.read_all(model.Body) for model in _models(doc)]
    try:
        run(doc)
        after = _state(doc)
    except Exception:
        take_back(doc, before, copy)  # its own error matters more: the part is changed then
        drop(copy)
        raise
    left, solid = _count(after), _solid(after)
    if left >= faults or not solid:
        if not _same(after, before):
            take_back(doc, before, copy)
        drop(copy)
        found = f"{left} faults are left" if solid else "it was no longer a solid"
        raise RuntimeError(
            f"Solid Edge could not repair this part: {found} (it had {faults} faults). The "
            "part is as it was. query_body, property check, says where they are: ask for a new "
            "export, or remove the faulty faces and model that place again."
        )
    reply: dict[str, Any] = {
        "status": "repaired" if left == 0 else "partly_repaired",
        "faults_before": faults,
        "faults_left": left,
        "copy_before_repair": copy,
        "note": (
            "A repair moves edges or faces to make them fit. Tell the user every entry of "
            "sizes_changed and faces_moved: which hole or face, where, its old and its new size. "
            "undo_redo takes the repair back until a save."
        ),
        **_differences(doc, faces),
    }
    if left:
        reply["note"] = _NOT_SOUND + reply["note"]
    return reply, (before, copy)
