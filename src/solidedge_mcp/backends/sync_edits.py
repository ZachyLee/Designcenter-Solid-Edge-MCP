"""Synchronous edits of a body that has no history (an imported part).

Solid Edge's synchronous technology lets a face of any solid be moved or
turned, and the faces next to it follow. An imported part opens as one ordered
``BodyFeature``; before the first synchronous edit that feature has to be moved
to synchronous with ``PartDocument.MoveToSynchronous`` (verified on Solid Edge
2026 with parts translated from SolidWorks: without it ``Model.SyncLinearMove``
raises E_INVALIDARG; setting ``ModelingMode`` is refused and not needed).

Three things the caller must know, all verified on Solid Edge 2026:

* A face object is stale after every edit, so a face is looked up again by its
  ``Face.ID`` (``Body.GetFaceByFaceID``), which survives an edit. It did not
  survive a save, close and reopen: read the faces again after opening a part.
* A move or a turn leaves no feature in the tree and Solid Edge's own undo does
  not see it (``doc.Undo`` and Edit Undo both do nothing). So this module keeps
  its own record and undoes one by making the opposite edit.
* By default the live rules keep symmetric and matching faces together: moving
  one hole of four equal ones moves all four. ``only_this_face`` suspends the
  rules for the one edit. ``SuspendLiveRules(True)`` stays on for the whole
  Solid Edge session, so it is always switched back.

All lengths here are metres and all angles radians, as in every backend.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import Any

from .comutil import com_get
from .constants import FaceQueryConstants

#: SyncLinearMove / SyncRotate: the faces next to the moved one extend or trim.
_CONNECTED_EXTEND_TRIM = 0
#: SyncLinearMove / SyncRotate: the selected face wins over the rest of the model.
_PRECEDENCE_SELECTED = 1

NOTHING_TO_UNDO = (
    "Nothing to undo on this part. Only face moves and turns made through this "
    "server since the part was opened can be undone here; an edit that made a "
    "feature (a hole, a round, a cut, a deleted hole) is undone by deleting that feature."
)
NOTHING_TO_REDO = "Nothing to redo on this part."

Vector = tuple[float, float, float]
# Per entry: the document's full name, then what to run again.
#   ("move", face_id, direction, distance, only_this_face)
#   ("turn", face_id, axis_point1, axis_point2, angle, only_this_face)
_Entry = tuple[Any, ...]
_undo: list[_Entry] = []
_redo: list[_Entry] = []


def _key(doc: Any) -> str:
    return str(com_get(doc, "FullName", "") or id(doc))


def _model(doc: Any) -> Any:
    models = doc.Models
    if int(com_get(models, "Count", 0) or 0) == 0:
        raise ValueError("The part has no body to edit.")
    return models.Item(1)


def _face(model: Any, face_index: int, face_id: int = -1) -> Any:
    """The face with ``face_id`` when one is given (0 or more), else the one at ``face_index``."""
    if face_id >= 0:
        face = model.Body.GetFaceByFaceID(face_id)
        if face is None:
            raise ValueError(f"The body has no face with id {face_id}.")
        return face
    faces = model.Body.Faces(FaceQueryConstants.igQueryAll)
    count = int(faces.Count)
    if face_index < 0 or face_index >= count:
        raise ValueError(f"Invalid face index: {face_index}. Body has {count} faces.")
    return faces.Item(face_index + 1)


def _flat(values: Any) -> list[float]:
    flat: list[float] = []
    for item in values if isinstance(values, (tuple, list)) else (values,):
        if isinstance(item, (tuple, list)):
            flat.extend(float(value) for value in item)
        elif isinstance(item, (int, float)):
            flat.append(float(item))
    return flat


def face_box(face: Any) -> tuple[Vector, Vector]:
    """A face's range box: (min corner, max corner)."""
    # Face.GetRange(MinRangePoint, MaxRangePoint): two 3-element [in, out] arrays, answered
    # as two tuples. One 6-element array gives DISP_E_TYPEMISMATCH (Solid Edge 2026).
    flat = _flat(face.GetRange([0.0] * 3, [0.0] * 3))
    if len(flat) < 6:
        raise ValueError("Solid Edge gave no range box for the face.")
    return (flat[0], flat[1], flat[2]), (flat[3], flat[4], flat[5])


def face_normal(face: Any) -> Vector:
    """The outward normal in the middle of a face's parameter range."""
    u, v = 0.5, 0.5
    with contextlib.suppress(Exception):
        low_u, low_v, high_u, high_v = _flat(face.GetParamRange([0.0] * 2, [0.0] * 2))[:4]
        u, v = (low_u + high_u) / 2, (low_v + high_v) / 2
    result = face.GetNormal(1, [u, v], [0.0, 0.0, 0.0])
    normal = _flat(result[-1] if isinstance(result, tuple) else result)
    if len(normal) < 3:
        raise ValueError("Solid Edge gave no normal for the face.")
    return normal[0], normal[1], normal[2]


def make_synchronous(doc: Any) -> int:
    """Move the ordered features of the first body to synchronous. Returns how many moved."""
    features = com_get(_model(doc), "Features")
    moved = 0
    for index in range(int(com_get(features, "Count", 0) or 0), 0, -1):
        # MoveToSynchronous(pFeatureToMove, bIgnoreWarnings, bExtentSelection,
        #   plNumberOfFeaturesCausingError, pbstrNamesOfFeaturesCausingError,
        #   plNumberOfFeaturesCausingWarning, pbstrNamesOfFeaturesCausingWarning,
        #   dVolumeDifference). The arguments are the ones that worked on Solid Edge 2026.
        doc.MoveToSynchronous(features.Item(index), True, False, 0, None, 0, None, 0.0)
        moved += 1
    return moved


def _edit(doc: Any, only_this_face: bool, run: Callable[[], None]) -> bool:
    """Run one synchronous edit. Returns True when the body had to be made synchronous first."""
    made = False
    if only_this_face:
        doc.SuspendLiveRules(True)
    try:
        try:
            run()
        except Exception as first:
            # An imported body that is still ordered refuses the edit (E_INVALIDARG).
            # When there is nothing to convert, the first error is the real one.
            try:
                converted = make_synchronous(doc)
            except Exception:
                converted = 0
            if converted == 0:
                raise first from None
            made = True
            run()
    finally:
        if only_this_face:
            # RestoreLiveRules does not switch this off again; this does.
            doc.SuspendLiveRules(False)
    return made


def _move(doc: Any, face: Any, direction: Vector, distance: float) -> None:
    # SyncLinearMove ignores the sign of the distance (Solid Edge 2026: -10 mm moved the
    # face +10 mm), so a minus distance turns the direction round.
    if distance < 0:
        direction = (-direction[0], -direction[1], -direction[2])
        distance = -distance
    low, high = face_box(face)
    x, y, z = ((low[axis] + high[axis]) / 2 for axis in range(3))
    # SyncLinearMove(count, faces, connected faces, precedence, from point object,
    #   from x, y, z, direction x, y, z, to point object, distance, copy, detach).
    _model(doc).SyncLinearMove(
        1,
        [face],
        _CONNECTED_EXTEND_TRIM,
        _PRECEDENCE_SELECTED,
        None,
        x,
        y,
        z,
        *direction,
        None,
        distance,
        False,
        False,
    )


def _turn(doc: Any, face: Any, point1: Vector, point2: Vector, angle: float) -> None:
    # SyncRotate(count, faces, connected faces, precedence, axis point 1 object,
    #   x1, y1, z1, axis point 2 object, x2, y2, z2, angle, copy, detach).
    _model(doc).SyncRotate(
        1,
        [face],
        _CONNECTED_EXTEND_TRIM,
        _PRECEDENCE_SELECTED,
        None,
        *point1,
        None,
        *point2,
        angle,
        False,
        False,
    )


def _remember(doc: Any, entry: tuple[Any, ...]) -> None:
    key = _key(doc)
    _undo.append((key, *entry))
    _redo[:] = [each for each in _redo if each[0] != key]


def _rules(only_this_face: bool) -> str:
    return "off for this edit" if only_this_face else "on"


def move_face(
    doc: Any,
    face_index: int,
    distance: float,
    direction: Vector | None = None,
    only_this_face: bool = False,
    face_id: int = -1,
) -> dict[str, Any]:
    """Move one face by ``distance`` along ``direction`` (default: its outward normal)."""
    face = _face(_model(doc), face_index, face_id)
    kept_id = com_get(face, "ID")
    along = direction or face_normal(face)
    length = sum(part * part for part in along) ** 0.5
    if length == 0:
        raise ValueError("The direction has no length.")
    along = (along[0] / length, along[1] / length, along[2] / length)

    # Looked up again on each try: making the body synchronous can stale the face.
    def run() -> None:
        _move(doc, _face(_model(doc), face_index, face_id), along, distance)

    made = _edit(doc, only_this_face, run)
    if kept_id is not None:
        _remember(doc, ("move", kept_id, along, distance, only_this_face))
    return {
        "status": "moved",
        "type": "face_move",
        "face_index": face_index,
        "face_id": kept_id,
        "direction": list(along),
        "distance": distance,
        "made_synchronous": made,
        "live_rules": _rules(only_this_face),
        "undo": "undo_redo, action undo, moves the face back.",
    }


def rotate_face(
    doc: Any,
    face_index: int,
    axis_point1: Vector,
    axis_point2: Vector,
    angle: float,
    only_this_face: bool = False,
    face_id: int = -1,
) -> dict[str, Any]:
    """Turn one face by ``angle`` (radians) about the axis through the two points."""
    if axis_point1 == axis_point2:
        raise ValueError("The two axis points are the same point.")
    kept_id = com_get(_face(_model(doc), face_index, face_id), "ID")

    def run() -> None:
        _turn(doc, _face(_model(doc), face_index, face_id), axis_point1, axis_point2, angle)

    made = _edit(doc, only_this_face, run)
    if kept_id is not None:
        _remember(doc, ("turn", kept_id, axis_point1, axis_point2, angle, only_this_face))
    return {
        "status": "rotated",
        "type": "face_rotate_synchronous",
        "face_index": face_index,
        "face_id": kept_id,
        "angle_radians": angle,
        "made_synchronous": made,
        "live_rules": _rules(only_this_face),
        "undo": "undo_redo, action undo, turns the face back.",
    }


def resize_round(doc: Any, face_index: int, radius: float, face_id: int = -1) -> dict[str, Any]:
    """Give the round on a face a new radius. Leaves a feature that can be deleted."""
    if radius <= 0:
        raise ValueError("The radius must be more than zero.")

    def run() -> None:
        # ResizeRounds.Add(NumberOfFaces, FaceArray, Radius).
        _model(doc).ResizeRounds.Add(1, [_face(_model(doc), face_index, face_id)], radius)

    made = _edit(doc, False, run)
    return {
        "status": "resized",
        "type": "resize_round",
        "face_index": face_index,
        "radius": radius,
        "made_synchronous": made,
        "undo": "Delete the feature this made (manage_feature, action delete).",
    }


def _again(doc: Any, entry: tuple[Any, ...], sign: float) -> dict[str, Any]:
    """Run a recorded edit forwards (sign 1) or backwards (sign -1)."""
    kind, face_id = entry[0], entry[1]

    def face() -> Any:
        return _face(_model(doc), 0, face_id)

    if kind == "move":
        _, _, along, distance, only = entry
        _edit(doc, only, lambda: _move(doc, face(), along, sign * distance))
        return {"type": "face_move", "face_id": face_id, "distance": sign * distance}
    _, _, point1, point2, angle, only = entry
    _edit(doc, only, lambda: _turn(doc, face(), point1, point2, sign * angle))
    return {"type": "face_rotate_synchronous", "face_id": face_id, "angle_radians": sign * angle}


def _step(
    doc: Any, source: list[_Entry], target: list[_Entry], sign: float, status: str
) -> dict[str, Any]:
    key = _key(doc)
    for at in range(len(source) - 1, -1, -1):
        if source[at][0] == key:
            entry = source[at]
            done = _again(doc, entry[1:], sign)
            # Only once the opposite edit worked: a failed undo can be tried again.
            source.pop(at)
            target.append(entry)
            return {"status": status, **done}
    raise LookupError


def has_record(doc: Any) -> bool:
    """True when ``doc`` has a face move or turn that this module can undo or redo."""
    key = _key(doc)
    return any(entry[0] == key for entry in (*_undo, *_redo))


def undo(doc: Any) -> dict[str, Any]:
    try:
        return _step(doc, _undo, _redo, -1.0, "undone")
    except LookupError:
        return {"error": NOTHING_TO_UNDO}


def redo(doc: Any) -> dict[str, Any]:
    try:
        return _step(doc, _redo, _undo, 1.0, "redone")
    except LookupError:
        return {"error": NOTHING_TO_REDO}


def forget(doc: Any = None) -> None:
    """Drop the record of ``doc`` (it is closing), or of every document."""
    key = None if doc is None else _key(doc)
    for entries in (_undo, _redo):
        entries[:] = [entry for entry in entries if key is not None and entry[0] != key]
