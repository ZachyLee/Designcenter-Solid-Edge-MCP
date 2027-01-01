"""Sheet metal on a part that came in as one solid shape, such as a STEP file.

Verified on Solid Edge 2026 (25 and 26 Dec 2026):

* ``TransformToSynchronousSheetmetal`` works on a part opened with the part template, with a
  large flat face. In a sheet metal document it answers E_INVALIDARG. The document becomes sheet
  metal inside its own .par file, so an assembly keeps finding it, but a save overwrites the part.
* No number of undos takes the conversion back. The file as it was does, also while an assembly
  that holds the part is open.
* A solid block "converts" too, as a flat sheet as thick as the block.
* It reads the bends from the shape: the radius it is given is only for new ones. The neutral
  factor it is given is ignored on Parasolid parts, so it is set on the bends afterwards.
* ``ResizeBends``, ``Unbends``, ``Rebends`` and ``BreakCorners`` work in ordered mode and leave a
  feature, whose deletion is the way back. ``ResizeBends.Add`` takes the outer bend faces and the
  new inside radius. In synchronous mode it leaves no feature, does nothing below ordered ones,
  and breaks an existing flat pattern. ``Rebends.Add`` takes the flattened strip of the bend.
* Wrong ``BreakCorners.Add`` calls leave Solid Edge in a state in which no STEP part converts any
  more, until it is restarted. So only free outside corners found here ever reach it, one per
  call: with two edges in one call only one corner changed.
* ``Tabs.AddTab`` gives a tab of the right thickness only in synchronous mode, with a sketch that
  overlaps the sheet. In ordered mode it lands beside the sheet.
* ``FlatPatternModel.Update`` answers "up to date" after a bend got another radius and keeps the
  old flat. So a flat pattern is always made anew. After deleting the old one the folded model
  must be made active first, or the new one is the folded part.
* ``FlatPatternModel.GetCutSize`` is the exact flat size, but from one of the two sides the flat
  can lie at 45 degrees, with a larger rectangle. So both sides are tried.

All lengths here are metres and all angles radians, as in every backend.
"""

from __future__ import annotations

import contextlib
import glob
import math
import os
import shutil
from collections import Counter
from collections.abc import Iterator
from typing import Any, NamedTuple

from . import body_check, face_places, sync_edits
from .comutil import com_get, late_bound
from .constants import DocumentTypeConstants, FaceQueryConstants, GNTTypePropertyConstants
from .face_places import Box
from .invoke import (
    IN,
    OUT,
    VT_ARRAY,
    VT_BYREF,
    VT_DISPATCH,
    VT_I4,
    VT_R8,
    VT_VARIANT,
    invoke_method,
)

Vector = tuple[float, float, float]

_OBJECTS_IN = (VT_BYREF | VT_ARRAY | VT_DISPATCH, IN)
#: TransformToSynchronousSheetmetal(pRefFace, nEdgeNum, EdgesArray, BRType, dBRWidth, dBRLength,
#:   dBendRadius, dNeutralFactor). No rip edges and no bend relief.
_CONVERT_TYPES = (
    (VT_DISPATCH, IN),
    (VT_I4, IN),
    _OBJECTS_IN,
    (VT_VARIANT, IN),
    *[(VT_R8, IN)] * 4,
)
_EDGE_FACES = ((VT_BYREF | VT_I4, OUT), (VT_BYREF | VT_ARRAY | VT_DISPATCH, OUT))
_SYNCHRONOUS = 1
_ORDERED = 2
#: BreakCorners.Add, nChamferType. Read back from the material each takes off a 90 degree corner.
_CORNER_SHAPES = {"round": 39, "chamfer": 41}
#: Tabs.AddTab, ProfileSide: igLeft. In synchronous mode the tab goes into the sheet's thickness.
_TAB_SIDE = 1
#: Lengths this close are the same.
_SAME = 1e-6
#: Directions this close (sine of the angle) are parallel.
_PARALLEL = 1e-4
#: More faces than this are not read one by one.
_MOST_FACES = 1000
_COPY = "before sheet metal"
_MORE_UNDOS = 4


class Bend(NamedTuple):
    radius: float
    angle: float
    length: float
    inner: Any
    outer: Any
    box: Box


class Corner(NamedTuple):
    edge: Any
    middle: Vector
    #: The angle between the outward normals of the two sides: 90 degrees at a square corner.
    turn: float
    sides: tuple[Any, Any]
    outside: bool | None  # None: cannot be told


def _dot(a: Any, b: Any) -> float:
    return float(sum(x * y for x, y in zip(a, b, strict=True)))


def _minus(a: Any, b: Any) -> Vector:
    x, y, z = (p - q for p, q in zip(a, b, strict=True))
    return x, y, z


def _middle(box: Box) -> Vector:
    x, y, z = ((low + high) / 2 for low, high in zip(*box, strict=True))
    return x, y, z


def _body(doc: Any) -> Any:
    return sync_edits._model(doc).Body


def _faces(doc: Any) -> list[Any]:
    faces = _body(doc).Faces(FaceQueryConstants.igQueryAll)
    if faces.Count > _MOST_FACES:
        raise ValueError(f"This part has {faces.Count} faces, too many to read as sheet metal.")
    return sync_edits._items(faces)


def _kind(face: Any) -> Any:
    return com_get(com_get(face, "Geometry"), "Type")


def _is_flat(face: Any) -> bool:
    return bool(_kind(face) == GNTTypePropertyConstants.igPlane)


def _base(doc: Any) -> Any:
    """The largest flat face: the sheet lies still there while the rest folds."""
    flat = [face for face in _faces(doc) if _is_flat(face)]
    if not flat:
        raise ValueError("This part has no flat face, so it cannot be sheet metal.")
    return max(flat, key=lambda face: face.Area)


def _is_sheet(doc: Any) -> bool:
    return bool(com_get(doc, "Type") == DocumentTypeConstants.igSheetMetalDocument)


def _require_sheet(doc: Any) -> None:
    if not _is_sheet(doc):
        raise ValueError(
            "This is not a sheet metal part yet. Open the part itself, then sheet_metal_misc, "
            "action convert, turns it into one. Nothing was changed."
        )


def thickness_of(doc: Any) -> float:
    return float(doc.Variables.Translate("MaterialThickness").Value)


def _drop_flat(doc: Any) -> None:
    """Take the flat pattern away and go back to the folded part: an edit would leave it wrong."""
    if doc.FlatPatternModels.Count:
        patterns = doc.FlatPatternModels.Item(1).FlatPatterns
        for index in range(int(patterns.Count), 0, -1):
            patterns.Item(index).Delete()
        sync_edits._model(doc).MakeActive()


# --- bends ---------------------------------------------------------------------------------


def _along(base: Any, axis: Any, face: Any) -> tuple[float, float, float]:
    """How far round a cylinder face goes, and where it starts and ends along its axis."""
    low_u, low_v, high_u, high_v = sync_edits._flat(face.GetParamRange([0.0] * 2, [0.0] * 2))[:4]
    at = _dot(base, axis)
    return high_u - low_u, at + low_v, at + high_v


def bends(doc: Any) -> list[Bend]:
    """Every bend: two round faces on one axis whose radii differ by the sheet thickness.

    Read from the shape and not from the features, whose number depends on the file format.
    """
    thickness = thickness_of(doc)
    round_faces = []
    for face in _faces(doc):
        if _kind(face) == sync_edits._CYLINDER:
            base, axis, radius = face.Geometry.GetCylinderData([0.0] * 3, [0.0] * 3)
            round_faces.append((face, radius, base, axis, _along(base, axis, face)))
    found = []
    for inner, radius, base, axis, (span, start, end) in round_faces:
        for outer, bigger, other_base, other_axis, (other_span, first, last) in round_faces:
            if abs(bigger - radius - thickness) > _SAME or abs(span - other_span) > 1e-3:
                continue
            same_way = _dot(axis, other_axis)
            apart = _minus(other_base, base)
            off = math.dist(apart, [_dot(apart, axis) * part for part in axis])
            if abs(same_way) < 1 - _PARALLEL or off > _SAME:
                continue
            if same_way < 0:
                first, last = -last, -first
            # A counterbored hole has two such faces too, but one behind the other.
            if min(end, last) - max(start, first) > (end - start) / 2:
                box = sync_edits.face_box(inner)
                found.append(Bend(radius, span, end - start, inner, outer, box))
                break
    # By place, so that the numbers stay the same when a bend gets another radius.
    return sorted(found, key=lambda bend: [round(value, 2) for value in _middle(bend.box)])


def _describe(doc: Any, found: list[Bend]) -> list[dict[str, Any]]:
    whole = sync_edits.face_box(_body(doc))
    return [
        {
            "index": index,
            "radius": bend.radius,
            "angle_degrees": round(math.degrees(bend.angle), 2),
            "length": bend.length,
            "where": face_places.where(bend.box, whole),
        }
        for index, bend in enumerate(found)
    ]


def _chosen(wanted: list[int] | None, count: int, what: str) -> list[int]:
    """The asked indexes, or all of them. A wrong one is refused before Solid Edge sees it."""
    if count == 0:
        raise ValueError(f"This part has no {what}. Nothing was changed.")
    if wanted is None:
        return list(range(count))
    wrong = [each for each in wanted if type(each) is not int or not 0 <= each < count]
    if wrong or not wanted:
        raise ValueError(
            f"There is no {what} {wrong}: this part has {count}, numbered from 0 to {count - 1}. "
            "Nothing was changed."
        )
    return sorted(set(wanted))


# --- convert, and the way back -------------------------------------------------------------


def _edges(
    doc: Any, shortest: float = 0.0, longest: float = math.inf, near: Vector | None = None
) -> Iterator[tuple[Any, Vector, list[Any]]]:
    """Every straight edge of that length between two flat faces, with its middle and the faces.

    ``near`` leaves out, before anything else is read, the edges that do not start close to it.
    """
    for edge in sync_edits._items(_body(doc).Edges(FaceQueryConstants.igQueryAll)):
        start = com_get(edge, "StartVertex")
        if start is None:
            continue
        first = sync_edits._flat(start.GetPointData([0.0] * 3))[:3]
        if near is not None and math.dist(first, near) > longest:
            continue
        end = com_get(edge, "EndVertex")
        if end is None or com_get(edge.Geometry, "Radius") is not None:
            continue
        last = sync_edits._flat(end.GetPointData([0.0] * 3))[:3]
        if not shortest <= math.dist(first, last) <= longest:
            continue
        faces = [late_bound(face) for face in invoke_method(edge, "GetFaces", _EDGE_FACES)[1] or ()]
        if len(faces) == 2 and all(_is_flat(face) for face in faces):
            x, y, z = ((a + b) / 2 for a, b in zip(first, last, strict=True))
            yield edge, (x, y, z), faces


def _corner(edge: Any, middle: Vector, faces: list[Any]) -> Corner | None:
    """The corner at an edge; None where the two faces lie in one plane."""
    one, other = (sync_edits.face_normal(face) for face in faces)
    turn = math.acos(max(-1.0, min(1.0, _dot(one, other))))
    if turn < 0.01:
        return None
    # Outside when each face lies behind the plane of the other, inside when both lie before it.
    # A ring, such as the rim of a box, has its middle in the hole, so one face says nothing.
    behind = {
        _dot(normal, _minus(_middle(sync_edits.face_box(face)), middle)) < 0
        for normal, face in ((one, faces[1]), (other, faces[0]))
    }
    return Corner(
        edge, middle, turn, (faces[0], faces[1]), behind.pop() if len(behind) == 1 else None
    )


def _unchanged(doc: Any, before: tuple[float, int] | None) -> bool:
    """The body has the volume and the faces it had; the last digits of a volume wander."""
    now = sync_edits._state(doc)
    return bool(
        before
        and now
        and now[1] == before[1]
        and abs(now[0] - before[0]) <= sync_edits._SAME_VOLUME * before[0]
    )


def _why_not(doc: Any) -> str:
    """What about the shape Solid Edge cannot fold, as far as it can be seen."""
    base = _base(doc)
    up, here = sync_edits.face_normal(base), _middle(sync_edits.face_box(base))
    depths = [
        depth
        for face in _faces(doc)
        if _is_flat(face) and _dot(up, sync_edits.face_normal(face)) < _PARALLEL - 1
        if (depth := _dot(up, _minus(here, _middle(sync_edits.face_box(face))))) > _SAME
    ]
    if not depths:
        return "Its largest flat face has no parallel face behind it, so it has no one thickness. "
    # A corner of a cut-out is as long as the sheet is thick; a fold is longer.
    folds = [_corner(*each) for each in _edges(doc, 1.5 * min(depths))]
    inside = [corner.edge for corner in folds if corner and corner.outside is False]
    ends = Counter(
        tuple(round(value, 5) for value in sync_edits._flat(end.GetPointData([0.0] * 3))[:3])
        for edge in inside
        for end in (edge.StartVertex, edge.EndVertex)
    )
    closed = sum(1 for count in ends.values() if count > 2)
    if closed:
        return (
            f"In {closed} corners three walls meet, closed on all sides. One sheet cannot be "
            "folded into that: it needs a gap at the corner, or separate pieces that are "
            "welded. Adding a bend radius alone does not help, so do not offer it. "
        )
    sharp = len(inside)
    if sharp:
        return (
            f"Its walls meet in {sharp} sharp inside corners with no bend radius, and a sheet "
            "can only be folded with a radius. "
        )
    return ""


def convert(doc: Any, neutral_factor: float) -> dict[str, Any]:
    """Turn the solid part into sheet metal. The copy made first is the way back."""
    if _is_sheet(doc):
        raise ValueError(
            "This document is already sheet metal. If its body came from an import, open that "
            "file again as a part (import_file, open_as part), save it, and convert that."
        )
    if com_get(doc, "Type") != DocumentTypeConstants.igPartDocument:
        raise ValueError("Open the part itself first: only a part can become sheet metal.")
    if not 0 < neutral_factor < 1:
        raise ValueError("neutral_factor must be between 0 and 1. Nothing was changed.")
    path = str(com_get(doc, "FullName", "") or "")
    if not os.path.isfile(path):
        raise ValueError(
            "Save the part first (save_document, method save_as, a .par file): Solid Edge cannot "
            "undo this conversion, so the way back needs the saved part. Nothing was changed."
        )
    if doc.Models.Count != 1 or not _body(doc).IsSolid:
        raise ValueError("Only a part with exactly one solid body can become sheet metal.")
    base = _base(doc)
    before = sync_edits._state(doc)
    copy = body_check.copy_beside(doc, _COPY)
    failed: Exception | None = None
    try:
        # shortcut: 1 mm, which only a new bend made later would use.
        invoke_method(
            doc,
            "TransformToSynchronousSheetmetal",
            _CONVERT_TYPES,
            base._oleobj_,
            0,
            [],
            0,
            0.0,
            0.0,
            0.001,
            neutral_factor,
        )
    except Exception as e:
        failed = e
    if not _is_sheet(doc):
        body_check.drop(copy)
        reason = ""
        with contextlib.suppress(Exception):
            reason = _why_not(doc)
        as_it_was = "The part is as it was. " if _unchanged(doc, before) else ""
        raise RuntimeError(
            "Solid Edge cannot turn this part into sheet metal, so it has no flat pattern. "
            f"{reason}{as_it_was}Say so plainly. Sheet metal needs one thickness everywhere and "
            "a radius at every bend."
        ) from failed
    for feature in sync_edits._items(sync_edits._model(doc).Features):
        factor = com_get(feature, "NeutralFactor")
        if isinstance(factor, float) and abs(factor - neutral_factor) > 1e-9:
            feature.NeutralFactor = neutral_factor
    sync_edits._remember(doc, before, ("convert", None))
    found = bends(doc)
    reply: dict[str, Any] = {
        "status": "converted",
        "type": "convert",
        "thickness": thickness_of(doc),
        "bend_count": len(found),
        "bends": _describe(doc, found),
        "neutral_factor": neutral_factor,
        "copy_before": copy,
        "note": (
            "The shape did not change; the part now folds and unfolds. Saving puts the sheet "
            "metal in the part's own file. undo_redo cannot take this back, action undo_convert "
            "can, also after a save."
        ),
    }
    after = sync_edits._state(doc)
    if before and after and abs(after[0] - before[0]) > sync_edits._SAME_VOLUME * before[0]:
        reply["warning"] = "The volume changed in the conversion. Tell the user."
    if not found:
        reply["flat_plate"] = _FLAT_PLATE
    return reply


_FLAT_PLATE = (
    "It has no bends: it is one flat piece. Solid Edge calls any flat block sheet metal, however "
    "thick, so tell the user the thickness and do not call a thick plate sheet metal."
)


def undo_convert(doc: Any, open_file: Any) -> dict[str, Any]:
    """Put the part back from the copy made before the conversion. ``open_file`` opens a path."""
    path = str(com_get(doc, "FullName", "") or "")
    stem = glob.escape(os.path.splitext(path)[0])
    copies = sorted(glob.glob(f"{stem} {_COPY} *.par"), key=os.path.getmtime)
    if not _is_sheet(doc) or not copies:
        raise ValueError(
            "There is no conversion to take back: this part has no copy from before one. "
            "Nothing was changed."
        )
    sync_edits.forget(doc)
    doc.Close(False)
    try:
        shutil.copyfile(copies[-1], path)
    finally:
        back = open_file(path)
    if _is_sheet(back):
        raise RuntimeError(
            f"The conversion was NOT taken back. The part from before it is in {copies[-1]}"
        )
    body_check.drop(copies[-1])
    return {
        "status": "undone",
        "type": "undo_convert",
        "note": (
            "The part is the solid it was before the conversion, in its own file. Every change "
            "made after the conversion is gone too: say so."
        ),
    }


# --- flat pattern --------------------------------------------------------------------------


def _longest(face: Any) -> Any:
    """The longest straight edge of a face."""
    edges = sync_edits._items(face.Edges)
    straight = [edge for edge in edges if com_get(edge.Geometry, "Radius") is None]
    return max(straight or edges, key=lambda edge: math.dist(*sync_edits.face_box(edge)))


def _lay_flat(doc: Any, base: Any) -> Any:
    """A new flat pattern that lies on ``base``."""
    if not doc.FlatPatternModels.Count:
        doc.FlatPatternModels.Add(sync_edits._model(doc))
    flat = doc.FlatPatternModels.Item(1)
    longest = _longest(base)
    flat.FlatPatterns.Add(longest, base, com_get(longest, "StartVertex"), 0)
    return flat


def _sides(doc: Any) -> list[Any]:
    """The largest flat face, and the one on the other side of the sheet."""
    base = _base(doc)
    up = sync_edits.face_normal(base)
    behind = [
        face
        for face in _faces(doc)
        if _is_flat(face) and _dot(up, sync_edits.face_normal(face)) < _PARALLEL - 1
    ]
    return [base, *sorted(behind, key=lambda face: -face.Area)[:1]]


def _facing(flat: list[Any]) -> float:
    """The area of the flat faces that face the same way as the first, the largest."""
    up = sync_edits.face_normal(flat[0])
    return float(
        sum(face.Area for face in flat if _dot(up, sync_edits.face_normal(face)) > 1 - _PARALLEL)
    )


def _flat_faces(body: Any) -> list[Any]:
    faces = sync_edits._items(body.Faces(FaceQueryConstants.igQueryAll))
    return sorted((face for face in faces if _is_flat(face)), key=lambda face: -face.Area)


def _flat_model(doc: Any) -> Any:
    """The flat pattern of the part as it is now, made anew from the side that lies straight."""
    folds = bool(bends(doc))
    folded = _facing(_flat_faces(_body(doc)))
    smallest = math.inf
    for side in (0, 1, 0):  # back to the first side when the second one lies worse
        _drop_flat(doc)
        sides = _sides(doc)
        flat = _lay_flat(doc, sides[side % len(sides)])
        faces = _flat_faces(flat.Body)
        if folds and _facing(faces) < folded * 1.0001:
            raise RuntimeError("Solid Edge did not unfold this part. Say so.")
        width, height = flat.GetCutSize()
        across = _minus(*reversed(sync_edits.face_box(_longest(faces[0]))))
        straight = sorted(across)[1] < 1e-4  # an edge has a box a little wider than itself
        if straight or (side and width * height <= smallest * (1 + _SAME)):
            break
        smallest = min(smallest, width * height)
    return flat


def _flat_reply(doc: Any, flat: Any) -> dict[str, Any]:
    found = bends(doc)
    reply: dict[str, Any] = {
        "size": sorted((float(value) for value in flat.GetCutSize()), reverse=True),
        "thickness": thickness_of(doc),
        "bend_count": len(found),
        "bends": _describe(doc, found),
    }
    if not found:
        reply["flat_plate"] = _FLAT_PLATE
    return reply


def flat_pattern(doc: Any) -> dict[str, Any]:
    _require_sheet(doc)
    flat = _flat_model(doc)
    reply = _flat_reply(doc, flat)
    flat.MakeActive()
    return {
        "status": "unfolded",
        "type": "flat_pattern",
        **reply,
        "note": (
            "Solid Edge's own window now shows the flat pattern: leave the part open while the "
            "user looks at it. Only that window does: every other view, and volume_mm3 here, are "
            "of the folded part. show_folded shows the part again. It proves that the part "
            "unfolds from one sheet of this size, and nothing about tools, tonnage or cost."
        ),
    }


def show_folded(doc: Any) -> dict[str, Any]:
    _require_sheet(doc)
    sync_edits._model(doc).MakeActive()
    return {"status": "shown", "type": "show_folded"}


def save_flat_dxf(doc: Any, path: str) -> dict[str, Any]:
    """Write the flat pattern to ``path``; the reply says what is in it."""
    _require_sheet(doc)
    flat = _flat_model(doc)
    reply = _flat_reply(doc, flat)
    # SaveAsFlatDXFEx(FileName, Face, Edge, Vertex, UseFlatPatternModel), on Models.
    doc.Models.SaveAsFlatDXFEx(path, None, None, None, True)
    if not os.path.isfile(path) or not os.path.getsize(path):
        raise RuntimeError("Solid Edge wrote no DXF file.")
    return reply


# --- changes -------------------------------------------------------------------------------


def _feature_made(doc: Any, before: int, what: str) -> str:
    """The name of the feature a call added on top; a call that added none did not work."""
    features = sync_edits._model(doc).Features
    if int(features.Count) <= before:
        raise RuntimeError(f"Solid Edge did not {what}. Nothing was changed.")
    return str(features.Item(features.Count).Name)


def _delete_above(doc: Any, count: int) -> bool:
    """Take away the features above the first ``count``; False when one stays."""
    features = sync_edits._model(doc).Features
    with contextlib.suppress(Exception):
        while int(features.Count) > count:
            features.Item(features.Count).Delete()
    return int(features.Count) <= count


_WAY_BACK = "manage_feature, action delete_last, takes this back, also after a save."


def resize_bends(doc: Any, radius: float, wanted: list[int] | None) -> dict[str, Any]:
    _require_sheet(doc)
    if radius <= 0:
        raise ValueError("new_radius, the inside bend radius in mm, must be more than 0.")
    _drop_flat(doc)
    found = bends(doc)
    chosen = _chosen(wanted, len(found), "bend")
    old = {
        index: found[index].radius for index in chosen if abs(found[index].radius - radius) > _SAME
    }
    if not old:
        return {
            "status": "unchanged",
            "type": "resize_bend",
            "bends": _describe(doc, found),
            "note": "These bends already have this inside radius. Nothing was changed.",
        }
    doc.ModelingMode = _ORDERED
    found = bends(doc)  # the faces can be other ones in ordered mode
    faces = [found[index].outer._oleobj_ for index in old]
    model = sync_edits._model(doc)
    count = int(model.Features.Count)
    try:
        invoke_method(
            model.ResizeBends,
            "Add",
            ((VT_I4, IN), _OBJECTS_IN, (VT_R8, IN)),
            len(faces),
            faces,
            radius,
        )
        name = _feature_made(doc, count, "resize the bends")
        now = _describe(doc, bends(doc))
        if len(now) != len(found) or any(abs(now[i]["radius"] - radius) > _SAME for i in old):
            raise RuntimeError("Not every bend got the new radius.")
    except Exception as e:
        raise RuntimeError(
            "Solid Edge cannot make this bend radius. "
            + (
                "The part is as it was. Try a smaller step."
                if _delete_above(doc, count)
                else "The part is NOT as it was: say so, and do not save it."
            )
        ) from e
    return {
        "status": "resized",
        "type": "resize_bend",
        "feature": name,
        "bends_changed": [{**now[index], "old_radius": old[index]} for index in old],
        "note": f"The flat size changes too: flat_pattern gives the new one. {_WAY_BACK}",
    }


def _take_back(doc: Any, before: tuple[float, int] | None) -> bool:
    """Solid Edge's own undo until the body is the old one. It cannot after a save."""
    steps = 0
    while not _unchanged(doc, before) and steps < _MORE_UNDOS:
        doc.Undo()
        steps += 1
    if _unchanged(doc, before):
        return True
    for _ in range(steps):  # those steps were something else: give them back
        with contextlib.suppress(Exception):
            doc.Redo()
    return False


def unbend(doc: Any, wanted: list[int] | None) -> dict[str, Any]:
    """Flatten one bend in the part itself, for a cut across it."""
    _require_sheet(doc)
    _drop_flat(doc)
    found = bends(doc)
    if wanted is None and len(found) > 1:
        raise ValueError(f"Say which bend: indices takes one number from 0 to {len(found) - 1}.")
    chosen = _chosen(wanted, len(found), "bend")
    if len(chosen) != 1:
        raise ValueError("One bend per call. Nothing was changed.")
    words = _describe(doc, found)[chosen[0]]
    doc.ModelingMode = _ORDERED
    bend = bends(doc)[chosen[0]]  # the faces can be other ones in ordered mode
    model = sync_edits._model(doc)
    count = int(model.Features.Count)
    model.Unbends.Add(_base(doc), bend.inner)
    name = _feature_made(doc, count, "unfold this bend")
    if len(bends(doc)) != len(found) - 1:
        _delete_above(doc, count)
        raise RuntimeError("Solid Edge did not unfold this bend.")
    return {
        "status": "unfolded",
        "type": "unbend",
        "feature": name,
        "bend": words,
        "note": f"rebend folds it again. {_WAY_BACK}",
    }


def _strips(doc: Any, unbent: Any) -> list[Any]:
    """The flattened bend: the flat faces of the feature that run on into the sheet beside it."""
    own = sync_edits._items(unbent.Faces(FaceQueryConstants.igQueryAll))
    ids = {face.ID for face in own}
    up = sync_edits.face_normal(_base(doc))
    strips: list[Any] = []
    for *_, faces in _edges(doc):
        inside = [face for face in faces if face.ID in ids]
        if len(inside) != 1 or inside[0].ID in {face.ID for face in strips}:
            continue
        one, other = (sync_edits.face_normal(face) for face in faces)
        if _dot(one, other) > 1 - _PARALLEL and abs(_dot(one, up)) > 1 - _PARALLEL:
            strips.append(inside[0])
    return strips


def rebend(doc: Any) -> dict[str, Any]:
    """Fold the bend that was unfolded last."""
    _require_sheet(doc)
    _drop_flat(doc)
    model = sync_edits._model(doc)
    unbent = sync_edits._items(model.Unbends)
    folded = int(model.Rebends.Count)
    if len(unbent) <= folded:
        raise ValueError("No bend is unfolded, so there is nothing to fold. Nothing was changed.")
    doc.ModelingMode = _ORDERED
    count = int(model.Features.Count)
    for feature in reversed(unbent):
        for strip in _strips(doc, feature):
            with contextlib.suppress(Exception):  # only one side of the strip is taken
                model.Rebends.Add(strip)
            if int(model.Rebends.Count) > folded:
                return {
                    "status": "folded",
                    "type": "rebend",
                    "feature": _feature_made(doc, count, "fold this bend"),
                    "bend_count": len(bends(doc)),
                    "note": _WAY_BACK,
                }
    raise RuntimeError(
        "Solid Edge did not fold the bend again. manage_feature, action delete_last, takes the "
        "unfolding back."
    )


def corners(doc: Any, near: Vector | None = None) -> list[Corner]:
    """The free outside corners of the sheet, by place, or only those at ``near``."""
    thickness = thickness_of(doc)
    found = [
        corner
        for each in _edges(doc, thickness - _SAME, thickness + _SAME, near)
        if (corner := _corner(*each)) and corner.outside
    ]
    return sorted(found, key=lambda corner: [round(value, 4) for value in corner.middle])


def break_corners(doc: Any, shape: str, size: float, wanted: list[int] | None) -> dict[str, Any]:
    """Round or chamfer free outside corners. Everything is checked before Solid Edge is asked."""
    _require_sheet(doc)
    kind = _CORNER_SHAPES.get(shape)
    if kind is None:
        raise ValueError("corner_shape must be round or chamfer. Nothing was changed.")
    if not math.isfinite(size) or size <= 0:
        raise ValueError("corner_size in mm must be more than 0. Nothing was changed.")
    _drop_flat(doc)
    doc.ModelingMode = _ORDERED
    found = corners(doc)
    chosen = _chosen(wanted, len(found), "free outside corner")
    thickness = thickness_of(doc)
    needed: dict[Any, float] = {}
    room: dict[Any, float] = {}
    for index in chosen:
        corner = found[index]
        for side in corner.sides:
            along = size * math.tan(corner.turn / 2) if shape == "round" else size
            needed[side.ID] = needed.get(side.ID, 0.0) + along
            room[side.ID] = side.Area / thickness
    if any(need >= room[side] - _SAME for side, need in needed.items()):
        raise ValueError(
            f"corner_size is too big: the shortest side there is {min(room.values()) * 1000:.4g} "
            "mm long. Nothing was changed."
        )
    model = sync_edits._model(doc)
    whole = sync_edits.face_box(model.Body)
    start = int(model.Features.Count)
    names: list[str] = []
    done = []
    try:
        for index in chosen:
            middle = found[index].middle
            # Read again each time: a changed corner gives the edges beside it new objects.
            here = [
                each
                for each in corners(doc, middle)
                if math.dist(each.middle, middle) <= 10 * _SAME
            ]
            if len(here) != 1:
                raise RuntimeError(f"Corner {index} is gone.")
            count, volume = int(model.Features.Count), model.Body.Volume
            model.BreakCorners.Add(kind, 1, [here[0].edge._oleobj_], size)
            names.append(_feature_made(doc, count, "break this corner"))
            if model.Body.Volume >= volume:
                raise RuntimeError(f"Corner {index} did not change.")
            done.append({"index": index, "where": face_places.where((middle, middle), whole)})
    except Exception as e:
        back = _delete_above(doc, start)
        raise RuntimeError(
            f"Solid Edge could not break the corners: {e} "
            + ("The part is as it was." if back else "The part is NOT as it was: do not save it.")
        ) from e
    return {
        "status": "created",
        "type": "break_corner",
        "corner_shape": shape,
        "size": size,
        "corners_changed": done,
        "features": names,
        "note": (
            "One feature per corner: manage_feature, action delete_last, takes the last one back."
        ),
    }


def add_tab(doc: Any, profile: Any) -> dict[str, Any]:
    """Add a tab of the sheet's own thickness from a closed sketch that overlaps the sheet."""
    _require_sheet(doc)
    _drop_flat(doc)
    ordered = [
        str(feature.Name)
        for feature in sync_edits._items(sync_edits._model(doc).Features)
        if com_get(feature, "ModelingModeType") == _ORDERED
    ]
    if ordered:
        raise ValueError(
            f"Add the tab before {', '.join(ordered)}: a tab goes below them, and they do not "
            "follow. Take them away with manage_feature (delete_last), add the tab, then make "
            "them again. Nothing was changed."
        )
    if com_get(doc, "ModelingMode") != _SYNCHRONOUS:
        doc.ModelingMode = _SYNCHRONOUS
    before = sync_edits._state(doc)
    sync_edits._model(doc).Tabs.AddTab(profile, _TAB_SIDE)
    after = sync_edits._state(doc)
    if before is None or after is None or after[0] <= before[0]:
        _take_back(doc, before)
        raise RuntimeError(
            "Solid Edge added no tab. Draw the closed sketch on a plane that lies on the face of "
            "the sheet, and let it overlap the sheet by a few mm."
        )
    sync_edits._remember(doc, before, ("tab", None))
    return {
        "status": "created",
        "type": "tab",
        "thickness": thickness_of(doc),
        "note": "undo_redo takes the tab back, but not after a save.",
    }


def tab_again(doc: Any, before: tuple[float, int] | None, sign: float) -> dict[str, Any]:
    """Undo or redo a tab with Solid Edge's own undo: it leaves no feature to delete."""
    if sign > 0:
        doc.Redo()
    elif not _take_back(doc, before):
        raise RuntimeError(
            "The tab was NOT taken back: Solid Edge cannot do that after a save. Cut it off with "
            "a cutout instead."
        )
    return {"type": "tab"}
