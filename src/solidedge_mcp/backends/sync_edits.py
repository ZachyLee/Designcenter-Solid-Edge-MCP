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
  its own record and undoes one by making the opposite edit. The opposite edit
  gives the size and the volume back, but not always the same faces: small
  faces that merged when a rib moved stay merged (48 faces became 46 and 44 on
  an imported bracket), and once the volume came back wrong. So every reply
  says which faces changed or went, and the tool adds the face count.
* By default the live rules keep symmetric and matching faces together: moving
  one hole of four equal ones moves all four. ``only_this_face`` suspends the
  rules for the one edit. ``SuspendLiveRules(True)`` stays on for the whole
  Solid Edge session, so it is always switched back.
* The radius of a cylinder (a shaft or a hole) is changed with
  ``Model.SyncRadiate``. Moving the round face slides the whole shaft sideways,
  ``FaceOffsets.Add`` changes nothing and ``ResizeHoles.Add`` fails on a shaft.
  SyncRadiate on a body that is still ordered does not raise: Solid Edge shows a
  modal "The requested modification cannot be made." box, the call waits until
  somebody clicks OK (it sat for 522 s) and then returns with nothing changed.
  So the body is always made synchronous first, the box is clicked away if it
  still comes, and the radius is read back.

* When Solid Edge refuses a move, it can take the body back to its last save or its last
  feature: every face move since then was gone, and the error did not say so (a plate went
  from 100 x 52 x 15 mm to 100 x 60 x 20 mm, 27 Dec 2026). ``_keeps_earlier_edits`` makes
  them again from the record.
* ``Holes.RecognizeAndCreateHoleGroups`` finds the holes of an imported body and
  ``Patterns.RecognizeAndCreatePatterns`` their patterns; the shape and the face ids stay.
  Solid Edge then refuses SyncRadiate on those holes, so their size is set through
  ``Hole.HoleData.HoleDiameter`` and equal holes follow. One of several equal holes cannot
  be sized alone: a new HoleData on one hole changed its label and not its shape, and once
  2 of 4 holes changed while all 4 labels did (25 Dec 2026). Hence the radii are read back.
  The copies in a pattern get new face ids from it, so a round face that is gone is looked for
  by its place, and the record for undo follows. ``Pattern.NumberOfOccurrences`` is not the
  number of holes: it said 22 for 8.

All lengths here are metres and all angles radians, as in every backend.
"""

from __future__ import annotations

import contextlib
import math
import time
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from . import wall_trial
from .comutil import com_get, late_bound
from .constants import DocumentTypeConstants, FaceQueryConstants
from .dialogs import dismiss_informational_dialog
from .errors import com_hresult
from .invoke import (
    IN,
    IN_OUT,
    OUT,
    VT_ARRAY,
    VT_BOOL,
    VT_BYREF,
    VT_DISPATCH,
    VT_I4,
    VT_R8,
    invoke_method,
)

#: SyncLinearMove / SyncRotate: the faces next to the moved one extend or trim.
_CONNECTED_EXTEND_TRIM = 0
#: SyncLinearMove / SyncRotate: the selected face wins over the rest of the model.
_PRECEDENCE_SELECTED = 1

#: ModelingModeConstants: seModelingModeSynchronous, seModelingModeOrdered.
_SYNCHRONOUS = 1
_ORDERED = 2
_E_FAIL = 0x80004005
#: GNTTypePropertyConstants.igCylinder: Face.Geometry.Type of a cylinder.
_CYLINDER = -114972029
#: Model.SyncRadiate(NumOfObjects, psaObjects, RadiateValue, bRadiateAllCoAxialFaces,
#:   nNumberOfMovingGroups, MovingGroupPositions, NumberOfEntitiesInEachMovingGroup,
#:   MovingGroupEntities). All eight must be given, with these types (Solid Edge 2026):
#: four arguments give DISP_E_TYPEMISMATCH, and the fifth as VT_INT, as the type
#: library declares it, is refused by pywin32.
_RADIATE_TYPES = (
    (VT_I4, IN),
    (VT_ARRAY | VT_DISPATCH, IN),
    (VT_R8, IN),
    (VT_BOOL, IN),
    (VT_BYREF | VT_I4, IN),
    (VT_BYREF | VT_ARRAY | VT_R8, IN),
    (VT_BYREF | VT_ARRAY | VT_I4, IN),
    (VT_BYREF | VT_ARRAY | VT_DISPATCH, IN),
)
#: How the text of the box starts that Solid Edge shows when it refuses a synchronous edit:
#: the first for a radiate, the second (title "Direct Modify") for a face move. Both are
#: modal, have only OK, and block the call until it is pressed.
_REFUSED = (
    "The requested modification cannot be made.",
    "The attempted modification cannot be made.",
)


class EditRefused(RuntimeError):
    """Solid Edge showed its "cannot be made" box for this edit."""


class ConvertRefused(RuntimeError):
    """Solid Edge cannot move this part's features to synchronous."""


#: Two radii closer than this (metres) are the same radius.
_SAME_RADIUS = 1e-9
#: The longest step (metres) of a move of several faces.
_SAFE_STEP = 0.01
#: Two places closer than this (metres) are the same place.
_SAME_PLACE = 1e-6
#: No new hole is started after this long: the app gives one call 600 s.
_MOST_SECONDS = 300.0

NOTHING_TO_UNDO = (
    "Nothing to undo on this part. Only face moves, turns, cylinder resizes, tabs and "
    "repairs made through this server since the part was opened can be undone here; an edit that "
    "made a feature (a hole, a round, a cut, a deleted hole) is undone by deleting that feature."
)
NOTHING_TO_REDO = "Nothing to redo on this part."

Vector = tuple[float, float, float]
#: Face id -> range box, or None when the body cannot be read that way.
_Boxes = dict[Any, tuple[float, ...]] | None
# Per entry: the document's full name, the names of the features it then had, its volume and face
# count before the edit, then what to run again.
#   ("move", face_id or a tuple of them, direction, distance, only_this_face)
#   ("turn", face_id, axis_point1, axis_point2, angle, only_this_face)
#   ("radiate", face_ids, old_radius, new_radius, only_this_face)
#   ("tab", None), ("convert", None)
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
        face = None
        with contextlib.suppress(Exception):  # an unknown id raises E_INVALIDARG
            face = model.Body.GetFaceByFaceID(face_id)
        if face is None:
            raise ValueError(
                f"The body has no face with id {face_id}. An edit or reopening the file can "
                "change the ids: read them again with query_body."
            )
        return face
    faces = model.Body.Faces(FaceQueryConstants.igQueryAll)
    count = int(faces.Count)
    if face_index < 0 or face_index >= count:
        raise ValueError(f"Invalid face index: {face_index}. Body has {count} faces.")
    return faces.Item(face_index + 1)


def _faces(model: Any, face_ids: tuple[int, ...]) -> list[Any]:
    return [_face(model, 0, face_id) for face_id in face_ids]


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


def exact_box(face: Any) -> tuple[Vector, Vector]:
    """Where a face really ends. face_box holds all of it, but can be much too wide
    at a free-form face: an impeller of 31 mm read as 37.2 mm high (1 Jan 2027)."""
    low, high = face.GetExactRange([0.0] * 3, [0.0] * 3)[-2:]
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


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


def _convert(doc: Any, feature: Any) -> None:
    """Move one ordered feature to synchronous (it can take the others with it)."""
    # MoveToSynchronous(pFeatureUnk, bIgnoreWarnings, bExtendSelection,
    #   NumberOfFeaturesCausingError, ErrorMessageArray, NumberOfFeaturesCausingWarning,
    #   WarningMessageArray, VolumeDifference). SheetMetalDocument has no VolumeDifference:
    #   with it the call is refused for one argument too many (Solid Edge 2026).
    arguments: list[Any] = [True, False, 0, None, 0, None]
    if com_get(doc, "Type") != DocumentTypeConstants.igSheetMetalDocument:
        arguments.append(0.0)
    answer = doc.MoveToSynchronous(feature, *arguments)
    # A feature it cannot convert raises nothing: the answer counts it and says why (a
    # contour flange, 22 Dec 2026). Going on from there left the body unreadable.
    values = answer if isinstance(answer, (tuple, list)) else (answer,)
    errors = next((each for each in values if type(each) is int), 0)
    if errors > 0 and com_get(feature, "ModelingModeType") == _ORDERED:
        reasons = next((each for each in values if isinstance(each, (tuple, list, str))), "")
        text = reasons if isinstance(reasons, str) else "; ".join(str(each) for each in reasons)
        raise ConvertRefused(
            "Solid Edge cannot make this part synchronous, so its faces cannot be moved, turned "
            f"or resized. Solid Edge says: {text.rstrip('. ') or 'no reason given'}. "
            "The part is unchanged. It has features, so it can have sizes to change instead: with "
            "this part open, manage_variable action query lists them. Often only the value tells "
            "which one it is (the length equals the part's box), so set one, then check the box "
            "and the face count, and set it back when they are wrong. If no size fits, add or "
            "remove material with a feature (create_extrude, create_hole, create_extruded_cutout)."
        )


def _convert_ordered(doc: Any, only_known: bool) -> int:
    """Convert from the last feature down. ``only_known``: only one that says it is ordered."""
    features = com_get(_model(doc), "Features")
    moved = 0
    for index in range(int(com_get(features, "Count", 0) or 0), 0, -1):
        feature = features.Item(index)
        mode = com_get(feature, "ModelingModeType")
        # Read again for each: converting one can convert all, and a second try is E_INVALIDARG.
        if mode == _ORDERED or (mode is None and not only_known):
            _convert(doc, feature)
            moved += 1
    return moved


def make_synchronous(doc: Any) -> int:
    """Move the ordered features of the first body to synchronous. Returns how many moved."""
    return _convert_ordered(doc, only_known=False)


def ensure_synchronous(doc: Any) -> bool:
    """Move every feature that is still ordered to synchronous. True when one was moved."""
    moved = _convert_ordered(doc, only_known=True)
    # Refused (0x807B008C) while a feature is still ordered, accepted after the move.
    if com_get(doc, "ModelingMode") == _ORDERED:
        doc.ModelingMode = _SYNCHRONOUS
    return moved > 0


def _watched(run: Callable[[], None]) -> None:
    """Run a move or a turn; press OK on Solid Edge's "cannot be made" box and say so."""
    try:
        with dismiss_informational_dialog(_REFUSED) as watcher:
            run()
    finally:
        # Whatever the call then answered, the box is the reason.
        if watcher.dismissed:
            raise EditRefused(
                "Solid Edge refused the change: the modification cannot be made on this shape. "
                "Try a smaller distance or angle, or only_this_face true so that no other "
                "face has to follow. Check the part with query_body before going on."
            ) from None


def _edit(doc: Any, only_this_face: bool, run: Callable[[], None]) -> tuple[bool, _Boxes]:
    """Run one synchronous edit.

    Returns True when the body had to be made synchronous first, and the boxes of the faces
    just before the edit: read again after the convert, which can give the faces new ids.
    """
    with _keeps_earlier_edits(doc):
        return _edit_once(doc, only_this_face, run)


def _edit_once(doc: Any, only_this_face: bool, run: Callable[[], None]) -> tuple[bool, _Boxes]:
    # Under an ordered scale feature a face moves by the distance times the scale (5.1 mm for
    # 5 mm, 26 Dec 2026), so that feature has to become part of the body first.
    scales = com_get(com_get(_model(doc), "ScaleBodyFeatures"), "Count", 0)
    made = isinstance(scales, int) and scales > 0 and make_synchronous(doc) > 0
    before = _boxes(doc)
    if only_this_face:
        doc.SuspendLiveRules(True)
    try:
        try:
            _watched(run)
        except EditRefused:
            raise
        except Exception as first:
            # An imported body that is still ordered refuses the edit (E_INVALIDARG).
            # When there is nothing to convert, the first error is the real one.
            try:
                converted = make_synchronous(doc)
            except ConvertRefused:
                raise
            except Exception:
                converted = 0
            if converted == 0:
                raise first from None
            made = True
            before = _boxes(doc)
            _watched(run)
    finally:
        if only_this_face:
            # RestoreLiveRules does not switch this off again; this does.
            doc.SuspendLiveRules(False)
    return made, before


def _move(doc: Any, faces: list[Any], direction: Vector, distance: float) -> None:
    # SyncLinearMove ignores the sign of the distance (Solid Edge 2026: -10 mm moved the
    # face +10 mm), so a minus distance turns the direction round.
    if distance < 0:
        direction = (-direction[0], -direction[1], -direction[2])
        distance = -distance
    low, high = face_box(faces[0])
    x, y, z = ((low[axis] + high[axis]) / 2 for axis in range(3))
    # SyncLinearMove(count, faces, connected faces, precedence, from point object,
    #   from x, y, z, direction x, y, z, to point object, distance, copy, detach).
    _model(doc).SyncLinearMove(
        len(faces),
        faces,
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


#: A body with more faces than this is not read before and after a move (two COM calls a face).
_MOST_FACES_WATCHED = 3000
#: How many ids a reply lists.
_MOST_IDS_LISTED = 40


def _boxes(doc: Any) -> _Boxes:
    """Face id -> range box of every face, or None when the body cannot be read that way."""
    try:
        faces = _model(doc).Body.Faces(FaceQueryConstants.igQueryAll)
        count = int(faces.Count)
        if count > _MOST_FACES_WATCHED:
            return None
        found: dict[Any, tuple[float, ...]] = {}
        for index in range(1, count + 1):
            face = faces.Item(index)
            low, high = face_box(face)
            found[com_get(face, "ID")] = (*low, *high)
        return found
    except Exception:
        return None


def _followers(before: _Boxes, doc: Any) -> dict[str, Any]:
    """Which faces a move or a turn changed, for the reply.

    Solid Edge moves more than the face it was given: its live rules keep
    parallel, symmetric and equal faces together, and faces can merge. The
    reply said only "moved", so a plate whose top face followed its recess
    floor down read as a success (first presales report, 21 Dec 2026).
    Nothing is said when the body could not be read.
    """
    after = None if before is None else _boxes(doc)
    if before is None or after is None:
        return {}
    changed = [
        each
        for each, box in after.items()
        if each in before and any(abs(a - b) > 1e-9 for a, b in zip(box, before[each], strict=True))
    ]
    gone = [each for each in before if each not in after]
    reply: dict[str, Any] = {
        "faces_changed": len(changed),
        "face_ids_changed": changed[:_MOST_IDS_LISTED],
    }
    if gone:
        reply["faces_gone"] = len(gone)
        reply["face_ids_gone"] = gone[:_MOST_IDS_LISTED]
    return reply


def _feature_names(doc: Any) -> frozenset[str]:
    """The names of the part's features, as delete_last sees them; empty when unreadable."""
    # Imported here: the features package imports this module.
    from .features._base import enumerate_features

    try:
        return frozenset(str(entry["name"]) for entry in enumerate_features(doc))
    except Exception:
        return frozenset()


#: Volumes this close (relative) are the same: an exact undo came back within 8e-6.
_SAME_VOLUME = 1e-5


def _state(doc: Any) -> tuple[float, int] | None:
    """The volume and the number of faces of the body, or None when they cannot be read."""
    try:
        body = _model(doc).Body
        volume, count = body.Volume, body.Faces(FaceQueryConstants.igQueryAll).Count
    except Exception:
        return None
    return (volume, count) if type(volume) is float and type(count) is int else None


def _same_state(a: tuple[float, int] | None, b: tuple[float, int] | None) -> bool:
    if a is None or b is None:
        return False
    return a[1] == b[1] and abs(a[0] - b[0]) <= _SAME_VOLUME * abs(b[0])


def _made_again(doc: Any, state: tuple[float, int]) -> bool:
    """Make the edits again that a refusal took away. True when the body is ``state`` again."""
    entries = [entry for entry in _undo if entry[0] == _key(doc)]
    now = _state(doc)
    at = [k for k, entry in enumerate(entries) if _same_state(entry[2], now)]
    if not at:
        return False
    try:
        for entry in entries[at[-1] :]:
            _again(doc, entry[3:], 1.0, entry[2])
    except Exception:
        return False
    return _same_state(_state(doc), state)


_making_again = False


@contextlib.contextmanager
def _keeps_earlier_edits(doc: Any) -> Iterator[None]:
    """After an edit that failed, the body is as it was before it, or the error says it is not."""
    global _making_again
    state = _state(doc)
    try:
        yield
    except Exception as error:
        now = _state(doc)
        if _making_again or state is None or now is None or _same_state(now, state):
            raise
        _making_again = True
        try:
            kept = _made_again(doc, state)
        finally:
            _making_again = False
        if kept:
            raise
        forget(doc)  # the record does not fit this body any more
        raise EditRefused(
            f"{error} The part is NOT as it was before this step: Solid Edge took earlier face "
            "changes back as well. Say so, measure the part, and make the lost changes again."
        ) from error


def _as_before(old: tuple[float, int] | None, doc: Any) -> dict[str, Any]:
    """Whether an undo gave the body back, for its reply; nothing when it cannot be told.

    The opposite move does not take back a face that followed the first one: a plate's top
    went down with its recess floor and stayed there, and the reply said "undone" (22 Dec 2026).
    """
    now = _state(doc)
    if old is None or now is None:
        return {}
    if _same_state(now, old):
        return {"as_before": True}
    return {
        "as_before": False,
        "note": (
            "The face was moved back, but the part is NOT as it was before the edit: "
            f"{now[1]} faces (was {old[1]}) and {now[0] * 1e9:.1f} mm3 (was {old[0] * 1e9:.1f}). "
            "Say so. The exact part is in the file as it was before the edit."
        ),
    }


def _remember(doc: Any, state: tuple[float, int] | None, entry: tuple[Any, ...]) -> None:
    key = _key(doc)
    _undo.append((key, _feature_names(doc), state, *entry))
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
        _move(doc, [_face(_model(doc), face_index, face_id)], along, distance)

    state = _state(doc)
    made, before = _edit(doc, only_this_face, run)
    if kept_id is not None:
        _remember(doc, state, ("move", kept_id, along, distance, only_this_face))
    return {
        "status": "moved",
        "type": "face_move",
        "face_index": face_index,
        "face_id": kept_id,
        "direction": list(along),
        "distance": distance,
        **_followers(before, doc),
        "made_synchronous": made,
        "live_rules": _rules(only_this_face),
        "undo": "undo_redo, action undo, moves the face back.",
    }


def _same_places(
    old: dict[Any, tuple[float, ...]], doc: Any, ids: tuple[int, ...]
) -> tuple[int, ...]:
    """The ids that ``doc`` has for these faces: a copy or a convert can number them anew."""
    now = _boxes(doc) or {}

    def near(face_id: Any, box: tuple[float, ...]) -> bool:
        return face_id in now and math.dist(now[face_id], box) < _SAME_PLACE

    found: list[int] = []
    for face_id in ids:
        box = old[face_id]
        likely = [face_id, *(each for each in now if each not in found)]
        same = next((each for each in likely if near(each, box)), None)
        if same is None:
            raise EditRefused(f"Nothing was moved: face {face_id} was not found again.")
        found.append(same)
    return tuple(found)


_LEFT_OUT = (
    "Nothing was moved and the part is unchanged: tried on a copy, the shape came out wrong: {}. "
    "Most often a face that belongs to the moved end was left out: an inner side, a hole, a "
    "bracket. Read the faces again with query_body and choose them all."
)


def _gone(before: _Boxes, after: _Boxes) -> str | None:
    gone = [each for each in before or () if each not in (after or before or ())]
    return f"{len(gone)} faces are gone, such as {gone[:_MOST_IDS_LISTED]}" if gone else None


def _wrong_move(
    before: _Boxes, after: _Boxes, ids: tuple[int, ...], shift: Vector, alone: bool
) -> str | None:
    """What is wrong with the body after these faces moved by ``shift``; None when it is right.

    Solid Edge answers success on a broken body: with the inner sides of a frame's tubes left
    out, 178 of its 188 faces were gone (Solid Edge 2027, 31 Dec 2026).
    """
    if before is None or after is None:
        return "its faces cannot be read, so the result cannot be checked"
    if gone := _gone(before, after):
        return gone
    if more := [each for each in after if each not in before]:
        return f"{len(more)} faces are new"

    def went(face_id: Any, by: Vector) -> bool:
        # Only along the move: a face between sloping sides may also change its size.
        old, new = before[face_id], after[face_id]
        return all(
            abs(new[at] - old[at] - by[at % 3]) < _SAME_PLACE
            for at in range(6)
            if abs(shift[at % 3]) > _SAME_PLACE
        )

    if stayed := [each for each in ids if not went(each, shift)]:
        return f"{len(stayed)} chosen faces are in a wrong place, such as {stayed[:10]}"
    if alone and (along := [each for each in before if each not in ids and went(each, shift)]):
        return f"{len(along)} faces that were not chosen moved along, such as {along[:10]}"
    return None


def _move_in_steps(
    doc: Any, ids: tuple[int, ...], along: Vector, distance: float, only: bool, steps: int
) -> None:
    """Move these faces, in one go or in equal steps. A step that is refused is tried again."""
    for step in range(steps):
        for last in (False, False, True):
            try:
                _edit(
                    doc, only, lambda: _move(doc, _faces(_model(doc), ids), along, distance / steps)
                )
                break
            except Exception as error:
                if last and step:
                    raise EditRefused(
                        f"{error} The faces moved only {step} of {steps} equal steps of the way: "
                        "say so, and measure the part."
                    ) from error
                if last:
                    raise


def _way_on_a_copy(
    doc: Any,
    places: dict[Any, tuple[float, ...]],
    ids: tuple[int, ...],
    along: Vector,
    distance: float,
    only: bool,
    ways: list[tuple[bool, int]],
) -> int:
    """Which of these ways (only_this_face, steps) gives the right shape on a copy of the part."""
    refusal: Exception | None = None
    with wall_trial.copy_of(doc) as copy:
        ensure_synchronous(copy)
        there = _same_places(places, copy, ids)
        start, before = _state(copy), _boxes(copy)
        for at, (rules_off, steps) in enumerate(ways):
            try:
                _move_in_steps(copy, there, along, distance, rules_off, steps)
            except Exception as error:
                refusal = error
                if _same_state(_state(copy), start):
                    continue
                # A step that broke the copy makes the next one fail: a chosen face is gone.
                lost = _gone(before, _boxes(copy))
                if lost is None:
                    break
                raise EditRefused(_LEFT_OUT.format(lost)) from error
            shift = (along[0] * distance, along[1] * distance, along[2] * distance)
            wrong = _wrong_move(before, _boxes(copy), there, shift, only or rules_off)
            if wrong is None:
                return at
            raise EditRefused(_LEFT_OUT.format(wrong))
    raise EditRefused(
        "Nothing was moved and the part is unchanged: Solid Edge refused it on a "
        f"copy. Ask for it once more, or try a smaller distance. Solid Edge says: {refusal}"
    ) from refusal


def _move_together(
    doc: Any, ids: tuple[int, ...], along: Vector, distance: float, only: bool
) -> tuple[bool, _Boxes, tuple[int, ...], bool]:
    """Move several faces, first on a copy: only a way that is right there is used on the part.

    Returns whether the body was made synchronous, its boxes before, the ids and the
    only_this_face that were used.
    """
    shift = (along[0] * distance, along[1] * distance, along[2] * distance)
    places = _boxes(doc)
    if places is None:
        raise EditRefused("Nothing was moved: the faces of this part cannot be read to check it.")
    # Solid Edge refuses a long move of a welded frame at random, on the part also when it did
    # it on the copy: 50 mm in one go worked in 29 of 75 tries, 50 mm back in 0 of 42, a step
    # of 10 mm in 80 of 80 (Solid Edge 2027, 31 Dec 2026). So: small steps, then in one go,
    # then the live rules the other way.
    # shortcut: at most 20 steps, so past 200 mm they get longer.
    steps = min(20, max(1, math.ceil(abs(distance) / _SAFE_STEP - 1e-9)))
    ways = list(dict.fromkeys([(only, steps), (only, 1), (not only, steps)]))
    made = False
    while True:
        at = _way_on_a_copy(doc, places, ids, along, distance, only, ways)
        rules_off, steps = ways[at]
        made = ensure_synchronous(doc) or made
        here = _same_places(places, doc, ids)
        start, before = _state(doc), _boxes(doc)
        try:
            _move_in_steps(doc, here, along, distance, rules_off, steps)
            break
        except Exception as error:
            if not _same_state(_state(doc), start):
                raise
            ways = ways[at + 1 :]
            if not ways:
                raise EditRefused(
                    "Nothing was moved and the part is unchanged: Solid Edge did it on a copy "
                    f"and refused it on the part. Ask for it once more. Solid Edge says: {error}"
                ) from error
    if wrong := _wrong_move(before, _boxes(doc), here, shift, only or rules_off):
        raise EditRefused(
            f"The part is WRONG now: {wrong}. It was right on a copy. Say so and do not save it. "
            "The exact part is in the file as it was before the edit."
        )
    return made, before, here, rules_off


def move_faces(
    doc: Any,
    face_ids: list[int],
    distance: float,
    direction: Vector | None,
    only_this_face: bool = False,
) -> dict[str, Any]:
    """Move several faces together by ``distance`` along ``direction``, as one edit.

    A hollow frame gets longer only this way: its end, the inner side of that end and the holes
    there have to go at the same time (gap of 20 Dec 2026).
    """
    ids = tuple(dict.fromkeys(face_ids))
    if any(face_id < 0 for face_id in ids):
        raise ValueError("face_ids holds a number under 0. Read the ids with query_body.")
    length = math.hypot(*direction) if direction else 0.0
    if direction is None or length == 0:
        raise ValueError(
            "Several faces have no common normal: give direction_x, direction_y, direction_z."
        )
    along = (direction[0] / length, direction[1] / length, direction[2] / length)
    _faces(_model(doc), ids)  # an unknown id is told before anything changes
    state = _state(doc)
    made, before, ids, rules_off = _move_together(doc, ids, along, distance, only_this_face)
    _remember(doc, state, ("move", ids, along, distance, rules_off))
    return {
        "status": "moved",
        "type": "face_move",
        "face_ids": list(ids),
        "direction": list(along),
        "distance": distance,
        **_followers(before, doc),
        "made_synchronous": made,
        "live_rules": _rules(rules_off),
        "note": (
            "Checked: no face is gone, and every chosen face moved by the distance. Walls were "
            "not checked: an inner face that was left out makes a wall thicker or thinner."
        ),
        "undo": "undo_redo, action undo, moves the faces back; read as_before in its reply.",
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

    state = _state(doc)
    made, before = _edit(doc, only_this_face, run)
    if kept_id is not None:
        _remember(doc, state, ("turn", kept_id, axis_point1, axis_point2, angle, only_this_face))
    return {
        "status": "rotated",
        "type": "face_rotate_synchronous",
        "face_index": face_index,
        "face_id": kept_id,
        "angle_radians": angle,
        **_followers(before, doc),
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

    made, _ = _edit(doc, False, run)
    return {
        "status": "resized",
        "type": "resize_round",
        "face_index": face_index,
        "radius": radius,
        "made_synchronous": made,
        "undo": "Delete the feature this made (manage_feature, action delete).",
    }


def _arc(face: Any) -> tuple[float, list[float], list[float]]:
    """How far a cylinder goes round (radians), two points on it, and the normals there."""
    low_u, low_v, high_u, high_v = _flat(face.GetParamRange([0.0] * 2, [0.0] * 2))[:4]
    # u runs round the cylinder, v along it. Two points at the same v, a quarter of u apart.
    params = [low_u, (low_v + high_v) / 2, low_u + (high_u - low_u) / 4, (low_v + high_v) / 2]
    points = _flat(face.GetPointAtParam(2, params, [0.0] * 6)[-1])
    normals = _flat(face.GetNormal(2, params, [0.0] * 6)[-1])
    return high_u - low_u, points, normals


def _measured_radius(face: Any) -> float | None:
    """The radius of a cylinder from two points on it.

    After a resize one hole of eight, and once its edges too, refused to say its radius
    (E_FAIL, 25 Dec 2026), while the surface itself still answered.
    """
    try:
        _, points, normals = _arc(face)
        return math.dist(points[:3], points[3:]) / math.dist(normals[:3], normals[3:])
    except Exception:
        return None


def _radius(face: Any) -> float | None:
    """The radius of a round face, or None for a face that has none (a flat one)."""
    shape = com_get(face, "Geometry")
    radius = com_get(shape, "Radius")
    if radius is None and com_get(shape, "Type") == _CYLINDER:
        radius = _measured_radius(face)
    return float(radius) if isinstance(radius, (int, float)) else None


class _RoundFace(NamedTuple):
    radius: float
    centre: Vector


def _round_faces(doc: Any) -> dict[Any, _RoundFace]:
    """Face id -> radius and the middle of its box, for every round face of the body."""
    found: dict[Any, _RoundFace] = {}
    for face in _items(_model(doc).Body.Faces(FaceQueryConstants.igQueryAll)):
        radius = _radius(face)
        if radius is not None:
            low, high = face_box(face)
            x, y, z = ((low[axis] + high[axis]) / 2 for axis in range(3))
            found[com_get(face, "ID")] = _RoundFace(radius, (x, y, z))
    return found


def _new_ids(
    before: dict[Any, _RoundFace], after: dict[Any, _RoundFace], change: float
) -> dict[Any, Any]:
    """Old id -> new id, for the round faces that Solid Edge made again at the same place."""
    made = {each: face for each, face in after.items() if each not in before}
    found: dict[Any, Any] = {}
    for old, face in before.items():
        if old in after or not made:
            continue
        near = min(made, key=lambda each: math.dist(made[each].centre, face.centre))
        # The middle of a half-round face shifts by half the change.
        if math.dist(made[near].centre, face.centre) <= abs(change) + 1e-6:
            found[old] = near
            del made[near]
    return found


def _items(collection: Any) -> list[Any]:
    count = com_get(collection, "Count", 0)
    return [collection.Item(at + 1) for at in range(count)] if type(count) is int else []


def _face_ids(feature: Any) -> list[Any]:
    return [com_get(face, "ID") for face in _items(feature.Faces(FaceQueryConstants.igQueryAll))]


def _pattern_holes(pattern: Any) -> list[Any]:
    """The holes a pattern repeats. The pattern's own faces are those of the copies only."""
    # Pattern.GetInputFeatures(InputFeatures [in, out]).
    found = pattern.GetInputFeatures([])
    return [late_bound(each) for each in found or ()]


def _found_hole(doc: Any, face_id: Any) -> Any:
    """The hole feature in the tree that a face belongs to, or None for a bare face."""
    model = _model(doc)
    for hole in _items(com_get(model, "Holes")):
        if face_id in _face_ids(hole):
            return hole
    for pattern in _items(com_get(model, "Patterns")):
        if face_id in _face_ids(pattern):
            return next(iter(_pattern_holes(pattern)), None)
    return None


def _change_radius(doc: Any, face: Any, change: float, only_this_face: bool) -> None:
    """Change the radius of a round face, by the way Solid Edge accepts for that face."""
    hole = _found_hole(doc, com_get(face, "ID"))
    data = com_get(hole, "HoleData")
    old = _radius(face)
    if data is None or old is None or abs(data.HoleDiameter / 2 - old) > 1e-6:
        _radiate(doc, face, change, only_this_face)
        return
    own = _face_ids(hole)
    equal = [
        each
        for each, other in _round_faces(doc).items()
        if each not in own and abs(other.radius - old) <= _SAME_RADIUS
    ]
    if only_this_face and equal:
        raise EditRefused(
            "Nothing was changed. This is a hole feature and other round faces have the same "
            "size. Holes from find_holes are tied together: one of them cannot be sized alone any "
            "more, and a new hole cut over one of them fills others of its pattern. Leave "
            "only_this_face false to size all of them, or say that one alone cannot be done here. "
            "If find_holes is not saved yet: close the part without saving, open it again and "
            "size the one hole without find_holes."
        )
    _watched(lambda: setattr(data, "HoleDiameter", (old + change) * 2))


def _radiate(doc: Any, face: Any, change: float, only_this_face: bool) -> None:
    """Change the radius of ``face`` by ``change`` (plus = bigger, for a shaft and a hole)."""
    if only_this_face:
        doc.SuspendLiveRules(True)
    try:
        try:
            with dismiss_informational_dialog(_REFUSED) as watcher:
                invoke_method(
                    _model(doc),
                    "SyncRadiate",
                    _RADIATE_TYPES,
                    1,
                    [face],
                    change,
                    False,
                    0,
                    [],
                    [],
                    [],
                )
        finally:
            if watcher.dismissed:
                raise EditRefused(
                    "Solid Edge refused the new radius: the modification cannot be made on "
                    "this shape (the round face would run into its neighbours). The radius "
                    "is unchanged. Try a smaller change; for a bigger hole, cut a new hole "
                    "of that size at the same centre (create_hole)."
                ) from None
    finally:
        if only_this_face:
            doc.SuspendLiveRules(False)


def _resize(
    doc: Any,
    face_id: Any,
    change: float,
    only_this_face: bool,
    before: dict[Any, _RoundFace],
) -> tuple[dict[str, Any], dict[Any, _RoundFace]]:
    """Change a radius, read every radius back, and follow the faces that got a new id.

    ``before`` is what _round_faces says now. Returns the reply and what it says afterwards.
    """
    old = before[face_id].radius
    with _keeps_earlier_edits(doc):
        _change_radius(doc, _face(_model(doc), 0, face_id), change, only_this_face)
    after = _round_faces(doc)
    renamed = _new_ids(before, after, change)
    now = {each: renamed.get(each, each) for each in before}
    changed = [
        now[each]
        for each, was in before.items()
        if now[each] in after and abs(after[now[each]].radius - was.radius) > _SAME_RADIUS
    ]
    new = after[now[face_id]].radius if now[face_id] in after else None
    if new is None or abs(new - old - change) > 1e-6:
        raise RuntimeError(
            "Solid Edge did not give the face the new radius "
            f"(asked {(old + change) * 1000:g} mm, it reads "
            f"{'nothing' if new is None else format(new * 1000, 'g') + ' mm'}). "
            + (
                f"But {len(changed) or 'some'} round faces did change: check the part."
                if changed or new is None
                else "No round face changed."
            )
        )

    def follow(ids: Any) -> Any:
        """Every edit on record follows its face to the new id."""
        if isinstance(ids, tuple):
            return tuple(renamed.get(each, each) for each in ids)
        return renamed.get(ids, ids)

    for entries in (_undo, _redo):
        entries[:] = [
            (*each[:4], follow(each[4]), *each[5:])
            if each[0] == _key(doc) and each[3] != "repair"
            else each
            for each in entries
        ]
    reply: dict[str, Any] = {
        "face_id": now[face_id],
        "radius": new,
        "faces_changed": len(changed),
        "face_ids_changed": changed,
    }
    left = [
        now[each]
        for each, was in before.items()
        if abs(was.radius - old) <= _SAME_RADIUS and now[each] not in changed
    ]
    if left and not only_this_face:
        reply["equal_faces_not_changed"] = left[:_MOST_IDS_LISTED]
    return reply, after


def _resize_each(
    doc: Any, face_ids: list[Any], radius: float, only_this_face: bool
) -> tuple[dict[str, Any], tuple[Any, ...]]:
    """Give each face the radius, one after another; one that has it already is left alone.

    SyncRadiate refuses several holes in one call (16 of 16 on a plate, 25 Dec 2026).
    Returns the reply for all of them and the ids of the faces it was called on.
    """
    faces = _round_faces(doc)
    sized: list[Any] = []
    changed: list[Any] = []
    reply: dict[str, Any] = {}
    first_id, warning = None, ""
    stop = time.monotonic() + _MOST_SECONDS
    for each in face_ids:
        # Gone or done: it followed an earlier one.
        if each not in faces or abs(faces[each].radius - radius) <= _SAME_RADIUS:
            continue
        if sized and time.monotonic() > stop:
            warning = "It took too long to do all in one call. Call again with one that is left."
            break
        try:
            reply, faces = _resize(doc, each, radius - faces[each].radius, only_this_face, faces)
        except Exception as e:
            if not sized:
                raise
            warning = str(e)
            # One hole with no room for the new size says nothing about the next.
            if isinstance(e, EditRefused):
                continue
            break
        first_id = reply["face_id"] if first_id is None else first_id
        sized.append(reply["face_id"])
        changed += reply["face_ids_changed"]
    if not sized:
        return {"face_id": face_ids[0], "radius": radius, "faces_changed": 0}, ()
    reply = {
        **reply,
        "face_id": first_id,
        "faces_changed": len(changed),
        "face_ids_changed": changed,
    }
    if warning:
        reply["warning"] = f"NOT all of them have the new size. {warning}"
    return reply, tuple(sized)


class _Bore(NamedTuple):
    span: float
    hole: bool
    centre: Vector
    axis: Vector


def _cross(a: Any, b: Any) -> Vector:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def _bore(face: Any, radius: float) -> _Bore | None:
    """How far round a face goes, whether it is a hole or a shaft, and its axis."""
    try:
        span, points, normals = _arc(face)
        apart = [points[k] - points[k + 3] for k in range(3)]
        # Normals point out of the solid: to the axis in a hole, away from it on a shaft.
        hole = sum(apart[k] * (normals[k] - normals[k + 3]) for k in range(3)) < 0
        out = radius if hole else -radius
        x, y, z = (points[k] + out * normals[k] for k in range(3))
        turn = _cross(normals[:3], normals[3:])
        length = math.hypot(*turn)
        return _Bore(span, hole, (x, y, z), (turn[0] / length, turn[1] / length, turn[2] / length))
    except Exception:
        return None


def _equal_holes(doc: Any, face_id: Any) -> list[Any]:
    """Ids of the holes (or shafts) of the same size as the picked one, that one included.

    Only faces that go all the way round, alone or together with others on the same axis: a
    rounded corner and the end of a slot can have the same radius.
    shortcut: two slot ends on one axis (a slot through two walls) read as a hole, look at the
    faces along the axis too when that comes up.
    """
    model, faces = _model(doc), _round_faces(doc)
    radius = faces[face_id].radius
    bores = {
        each: bore
        for each, face in faces.items()
        if abs(face.radius - radius) <= _SAME_RADIUS
        and (bore := _bore(_face(model, 0, each), radius)) is not None
    }
    if face_id not in bores:
        return [face_id]

    def same_axis(a: _Bore, b: _Bore) -> bool:
        between = [p - q for p, q in zip(a.centre, b.centre, strict=True)]
        return (
            math.hypot(*_cross(a.axis, b.axis)) < 1e-6
            and math.hypot(*_cross(between, a.axis)) < 1e-6
        )

    alike = {each: bore for each, bore in bores.items() if bore.hole == bores[face_id].hole}
    return [
        each
        for each, bore in alike.items()
        if each == face_id
        or sum(b.span for b in alike.values() if same_axis(bore, b)) > 2 * math.pi - 1e-3
    ]


def resize_cylinder(
    doc: Any,
    face_index: int,
    radius: float,
    only_this_face: bool = False,
    face_id: int = -1,
    all_equal: bool = False,
) -> dict[str, Any]:
    """Give the round face of a shaft or a hole a new radius. Leaves no feature in the tree.

    ``all_equal``: every other hole of the same size too. The live rules take along only the
    faces that mirror the picked one across a base plane of the part (2 of 16 equal holes on
    a plate, 25 Dec 2026), so the others are done one after another.
    """
    if radius <= 0:
        raise ValueError("The radius must be more than zero.")
    if all_equal and only_this_face:
        raise ValueError("Give all_equal or only_this_face, not both.")
    face = _face(_model(doc), face_index, face_id)
    old = _radius(face)
    if old is None:
        raise ValueError(
            "That face is not round, so it has no radius to change. "
            "Pick the round face of the shaft or hole (query_body lists the faces)."
        )
    if abs(radius - old) < _SAME_RADIUS:
        return {
            "status": "unchanged",
            "type": "resize_cylinder",
            "face_id": com_get(face, "ID"),
            "radius": old,
        }
    state = _state(doc)
    made = ensure_synchronous(doc)
    # Looked up again: making the body synchronous can stale the face.
    picked = com_get(_face(_model(doc), face_index, face_id), "ID")
    # The picked one first: when Solid Edge refuses that one, nothing has changed.
    others = [each for each in _equal_holes(doc, picked) if each != picked] if all_equal else []
    done, sized = _resize_each(doc, [picked, *others], radius, only_this_face)
    _remember(doc, state, ("radiate", sized, old, radius, only_this_face))
    return {
        "status": "resized",
        "type": "resize_cylinder",
        "face_index": face_index,
        "old_radius": old,
        "diameter": done["radius"] * 2,
        **done,
        "made_synchronous": made,
        "live_rules": _rules(only_this_face),
        "undo": "undo_redo, action undo, gives the old radius back.",
    }


def _recognise(collection: Any, name: str, count_flag: int, items: list[Any]) -> bool:
    """Run one of the two recognitions. False when Solid Edge finds nothing (it answers E_FAIL)."""
    types = (
        (VT_I4, IN),
        (VT_ARRAY | VT_DISPATCH, IN),
        (VT_BYREF | VT_I4, count_flag),
        (VT_BYREF | VT_ARRAY | VT_DISPATCH, IN_OUT),
    )
    try:
        return int(invoke_method(collection, name, types, len(items), items, 0, [])[0]) > 0
    except Exception as e:
        if com_hresult(e) == _E_FAIL:
            return False
        raise


def find_holes(doc: Any) -> dict[str, Any]:
    """Find the holes and hole patterns of a body, as features in the tree. The shape stays."""
    made = ensure_synchronous(doc)
    model = _model(doc)
    state, names = _state(doc), _feature_names(doc)
    _recognise(model.Holes, "RecognizeAndCreateHoleGroups", OUT, [model.Body])

    def patterns() -> list[tuple[Any, list[Any]]]:
        return [(each, _pattern_holes(each)) for each in _items(model.Patterns)]

    in_pattern = {str(hole.Name) for _, holes in patterns() for hole in holes}
    equal: dict[int, list[Any]] = {}
    for hole in _items(model.Holes):
        if str(hole.Name) not in in_pattern:
            equal.setdefault(round(hole.HoleData.HoleDiameter * 1e6), []).append(hole)
    for holes in equal.values():
        if len(holes) > 1:
            _recognise(model.Patterns, "RecognizeAndCreatePatterns", IN_OUT, holes)

    # The new features are not a later edit: without this, undo would refuse to go past them.
    new = _feature_names(doc) - names
    for entries in (_undo, _redo):
        entries[:] = [
            (each[0], each[1] | new, *each[2:]) if each[0] == _key(doc) else each
            for each in entries
        ]

    groups: list[dict[str, Any]] = []
    in_pattern = set()
    for pattern, holes in patterns():
        in_pattern |= {str(hole.Name) for hole in holes}
        own = [each for hole in holes for each in _face_ids(hole)]
        copies = _face_ids(pattern)
        groups.append(
            {
                "diameter": holes[0].HoleData.HoleDiameter if holes else None,
                # Every copy has as many faces as its hole.
                "count": len(holes) + round(len(copies) * len(holes) / (len(own) or 1)),
                "pattern": str(pattern.Name),
                "face_ids": (own + copies)[:_MOST_IDS_LISTED],
            }
        )
    alone: dict[int, dict[str, Any]] = {}
    for hole in _items(model.Holes):
        if str(hole.Name) in in_pattern:
            continue
        diameter = hole.HoleData.HoleDiameter
        group = alone.setdefault(
            round(diameter * 1e6),
            {"diameter": diameter, "count": 0, "pattern": None, "face_ids": []},
        )
        group["count"] += 1
        group["face_ids"] = (group["face_ids"] + _face_ids(hole))[:_MOST_IDS_LISTED]
    groups += alone.values()
    reply = {
        "status": "found" if groups else "no_holes_found",
        "type": "find_holes",
        "hole_count": sum(group["count"] for group in groups),
        "holes": groups,
        "made_synchronous": made,
    }
    now = _state(doc)
    if state and now and (now[1] != state[1] or abs(now[0] - state[0]) > _SAME_VOLUME * state[0]):
        reply["warning"] = "The shape of the part changed while the holes were read. Say so."
    return reply


def _again(
    doc: Any, entry: tuple[Any, ...], sign: float, before_edit: tuple[float, int] | None = None
) -> dict[str, Any]:
    """Run a recorded edit forwards (sign 1) or backwards (sign -1)."""
    kind, face_id = entry[0], entry[1]
    if kind == "repair":
        from . import body_check  # imported here: it imports this module

        if sign > 0:
            return {"type": "repair_body", **body_check.again(doc)}
        body_check.take_back(doc, *face_id)
        return {"type": "repair_body"}
    if kind == "tab":
        from . import sheet_parts  # imported here: it imports this module

        return sheet_parts.tab_again(doc, before_edit, sign)
    if kind == "convert":
        raise RuntimeError(
            "Nothing was undone: undo cannot take a conversion to sheet metal back. "
            "sheet_metal_misc, action undo_convert, puts the part back as it was before it."
        )

    def face() -> Any:
        return _face(_model(doc), 0, face_id)

    if kind == "move":
        _, _, along, distance, only = entry

        if type(face_id) is tuple:
            _, before, _, _ = _move_together(doc, face_id, along, sign * distance, only)
        else:
            _, before = _edit(doc, only, lambda: _move(doc, [face()], along, sign * distance))
        return {
            "type": "face_move",
            "face_id": face_id,
            "distance": sign * distance,
            **_followers(before, doc),
        }
    if kind == "radiate":
        _, _, old, new, only = entry
        done, _ = _resize_each(doc, list(face_id), new if sign > 0 else old, only)
        return {"type": "resize_cylinder", **done}
    _, _, point1, point2, angle, only = entry
    _, before = _edit(doc, only, lambda: _turn(doc, face(), point1, point2, sign * angle))
    return {
        "type": "face_rotate_synchronous",
        "face_id": face_id,
        "angle_radians": sign * angle,
        **_followers(before, doc),
    }


def _step(
    doc: Any, source: list[_Entry], target: list[_Entry], sign: float, status: str
) -> dict[str, Any]:
    key = _key(doc)
    for at in range(len(source) - 1, -1, -1):
        if source[at][0] == key:
            entry = source[at]
            # A hole or a cut made after the face edit is the last change, not the face edit:
            # undoing the older one left the new hole and took back the wrong thing.
            newer = sorted(_feature_names(doc) - entry[1])
            if newer:
                return {
                    "error": (
                        f"Nothing was {status}: after the last face edit the part got "
                        f"{', '.join(newer)}, and a feature is not in this list. To take back the "
                        "newest feature use manage_feature, action delete_last. Then undo_redo "
                        "reaches the face edit."
                    )
                }
            done = _again(doc, entry[3:], sign, entry[2])
            # Only once the opposite edit worked: a failed undo can be tried again.
            # Taken from the list again: a resize can have given its face a new id.
            target.append(source.pop(at))
            return {"status": status, **done, **(_as_before(entry[2], doc) if sign < 0 else {})}
    raise LookupError


def repair_body(doc: Any) -> dict[str, Any]:
    """Repair the faults of the body; the record keeps its undo in order with the face edits."""
    from . import body_check  # imported here: it imports this module

    state = _state(doc)
    reply, undo_with = body_check.repair(doc)
    if undo_with:
        _remember(doc, state, ("repair", undo_with))
    return {"type": "repair_body", **reply}


def has_record(doc: Any) -> bool:
    """True when ``doc`` has a move, turn or resize that this module can undo or redo."""
    key = _key(doc)
    return any(entry[0] == key for entry in (*_undo, *_redo))


def join_moves(doc: Any, count: int) -> None:
    """Make the last ``count`` moves of one face one entry, so that one undo takes them back."""
    key = _key(doc)
    at = [place for place, entry in enumerate(_undo) if entry[0] == key][-count:]
    if len(at) < 2:
        return
    moves = [_undo[place] for place in at]
    first, distance = moves[0], sum(move[6] for move in moves)
    joined = (key, moves[-1][1], *first[2:6], distance, *first[7:])
    _undo[:] = [entry for place, entry in enumerate(_undo) if place not in at] + [joined]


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
