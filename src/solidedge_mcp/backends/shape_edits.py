"""Change the shape of a part that has no history: remove a boss or a pocket, make one face
level with another, hollow, scale, and join, cut or intersect two bodies.

All verified on Solid Edge 2026 on parts that came in from STEP and SolidWorks (26 Dec 2026):

* A set of faces is ``Body.CreateCollection(seFaceCollection)`` filled with ``Add``. An array
  is not the same: ``Thinwalls.Add`` given an array of two open faces opens the first one,
  leaves the second closed and says nothing; an array in an array makes Solid Edge throw.
* Every edit here is made as an ordered feature, also on a body that is synchronous. In
  synchronous mode ``DeleteFaces.Add`` raises E_NOINTERFACE after it has done the edit,
  ``Body.GetRange`` keeps the old size after ``ReplaceFaces.Add``, and Solid Edge's undo list
  is emptied by the next face move. As a feature each is exact, is undone by deleting it, and
  that still works after a save.
* A feature that cannot be built is still added to the tree, with no error: it fails its
  status and leaves the body as it was. So the feature is judged, and deleted when it failed.
* A body that was joined to another one, or intersected with it, stays in ``Models`` without a
  readable body. A body that was cut out of another one stays as a body of its own.

All lengths are metres, as in every backend.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable
from typing import Any

from . import face_places, sync_edits
from .comutil import com_get, solid_models
from .constants import FaceQueryConstants, FeatureStatusConstants, GNTTypePropertyConstants
from .errors import describe_exception
from .face_places import Box

#: TopologyCollectionTypeConstants.seFaceCollection
_FACES = 1
#: ModelingModeConstants: seModelingModeSynchronous, seModelingModeOrdered
_SYNCHRONOUS, _ORDERED = 1, 2
#: FeaturePropertyConstants.igInside: the wall is made inside the part, the outside stays.
_INSIDE = 4
#: SETargetDesignBodyOption / SETargetConstructionBodyOption, their first member.
_SEVERAL_BODIES = 0
#: SESubtractDirection.igSubtractDirectionNone: the tool is a solid, it has no side.
_NO_SIDE = 0
#: AddBodyTypeConstants.igPartType
_PART_BODY = 1
_MOST_NAMED = 12

_BUILT = (FeatureStatusConstants.igFeatureOK, FeatureStatusConstants.igFeatureWarned)


def _items(collection: Any) -> list[Any]:
    return [collection.Item(index) for index in range(1, int(collection.Count) + 1)]


def _solids(doc: Any) -> list[tuple[int, float, int]]:
    """Index (0-based), volume and number of faces of each body."""
    return [
        (index, model.Body.Volume, model.Body.Faces(FaceQueryConstants.igQueryAll).Count)
        for index, model in solid_models(doc)
    ]


def _bodies(doc: Any) -> list[dict[str, Any]]:
    return [
        {"body_index": index, "volume": volume, "faces": faces}
        for index, volume, faces in _solids(doc)
    ]


def _same(one: list[tuple[int, float, int]], other: list[tuple[int, float, int]]) -> bool:
    """Whether the bodies are the same; a rebuilt body differs in the last digits."""
    return len(one) == len(other) and all(
        a[0] == b[0] and a[2] == b[2] and math.isclose(a[1], b[1], rel_tol=1e-9)
        for a, b in zip(one, other, strict=True)
    )


def _is_built(feature: Any) -> bool:
    try:
        status = feature.GetStatusEx()  # raises on a feature that failed
    except Exception:
        return False
    return (status[0] if isinstance(status, tuple) else status) in _BUILT


def _ordered(doc: Any) -> None:
    if com_get(doc, "ModelingMode") == _SYNCHRONOUS:
        doc.ModelingMode = _ORDERED


def _feature(doc: Any, model: Any, kind: str, make: Callable[[Any], Any], refused: str) -> str:
    """Add one feature to the collection ``kind`` of ``model``; its name, or an error."""
    _ordered(doc)
    before = _solids(doc)
    collection = getattr(model, kind)
    count = int(collection.Count)
    reason = ""
    try:
        make(collection)
    except Exception as error:
        reason = f" Solid Edge says: {describe_exception(error)}."
    made = _items(collection)[count:]
    if made and _is_built(made[-1]) and not _same(_solids(doc), before):
        return str(made[-1].Name)
    for feature in reversed(made):
        feature.Delete()
    left = "The part is unchanged."
    if not _same(_solids(doc), before):
        left = "The part is NOT as it was before: check it with query_body."
    raise RuntimeError(f"{refused}{reason} {left}")


def _undo(feature: str) -> str:
    return f'manage_feature, action delete, feature_name "{feature}"; also after a save.'


def _collection(model: Any, faces: list[Any]) -> Any:
    chosen = model.Body.CreateCollection(_FACES)
    for face in faces:
        chosen.Add(face)
    return chosen


def _chosen(model: Any, face_ids: list[int]) -> list[Any]:
    if not face_ids:
        raise ValueError("Say which faces: face_ids, as query_body lists them.")
    return [sync_edits._face(model, 0, each) for each in dict.fromkeys(face_ids)]


def _box(model: Any) -> Box:
    low, high = model.Body.GetRange([0.0] * 3, [0.0] * 3)
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


def _describe(model: Any, faces: list[Any]) -> list[dict[str, Any]]:
    box = _box(model)
    return [
        {"face_id": face.ID, "what": face_places.describe(face_places.read(face), box)}
        for face in faces[:_MOST_NAMED]
    ]


def _region(model: Any, start: Any) -> list[Any]:
    """The faces of the boss, rib, pocket or hole that ``start`` belongs to.

    Where such a shape stands on a flat face, or goes into one, that face has an inner loop.
    Cut the body apart at every inner loop of a flat face: the largest piece is the main
    shape, and what hangs only on the piece of ``start`` (a hole in the boss) goes with it.
    """
    faces = {face.ID: face for face in _items(model.Body.Faces(FaceQueryConstants.igQueryAll))}
    owners: dict[Any, list[Any]] = {}
    cut: set[Any] = set()
    for face_id, face in faces.items():
        for edge in _items(face.Edges):
            owners.setdefault(edge.ID, []).append(face_id)
        if com_get(face.Geometry, "Type") == GNTTypePropertyConstants.igPlane:
            for loop in _items(face.Loops):
                if not loop.IsOuterLoop:
                    cut.update(edge.ID for edge in _items(loop.Edges))

    def reach(seeds: list[Any], links: dict[Any, set[Any]], barred: set[Any]) -> set[Any]:
        found, open_ends = set(seeds), list(seeds)
        while open_ends:
            for other in links.get(open_ends.pop(), set()) - found - barred:
                found.add(other)
                open_ends.append(other)
        return found

    inside: dict[Any, set[Any]] = {}
    across: dict[Any, set[Any]] = {}
    for edge_id, sharing in owners.items():
        for one in sharing:
            across.setdefault(one, set()).update(sharing)
            if edge_id not in cut:
                inside.setdefault(one, set()).update(sharing)
    pieces: list[set[Any]] = []
    left = set(faces)
    while left:
        pieces.append(reach([next(iter(left))], inside, set()))
        left -= pieces[-1]
    main = max(pieces, key=lambda piece: sum(faces[each].Area for each in piece))
    if start.ID in main:
        raise ValueError(
            "This face belongs to the main shape of the part, not to a boss, rib, pocket or hole "
            "that stands on one flat face or goes into it. Nothing was changed. Pick a face of "
            "the shape itself (its top, side or floor); if it runs out to a side of the part, "
            "give all its faces in face_ids with type faces."
        )
    own = next(piece for piece in pieces if start.ID in piece)
    kept = reach(list(main), across, own)
    return [face for face_id, face in faces.items() if face_id not in kept]


def delete_region(doc: Any, face_index: int, face_id: int = -1) -> dict[str, Any]:
    """Remove the whole boss, rib, pocket or hole that one face belongs to."""
    model = sync_edits._model(doc)
    faces = _region(model, sync_edits._face(model, face_index, face_id))
    return _delete(doc, model, faces, "region")


def delete_faces(doc: Any, face_ids: list[int], face_indices: list[int]) -> dict[str, Any]:
    """Remove exactly these faces and let the ones around them close the gap."""
    model = sync_edits._model(doc)
    faces = _chosen(model, face_ids or [sync_edits._face(model, at).ID for at in face_indices])
    return _delete(doc, model, faces, "faces")


def _delete(doc: Any, model: Any, faces: list[Any], kind: str) -> dict[str, Any]:
    removed = _describe(model, faces)
    name = _feature(
        doc,
        model,
        "DeleteFaces",
        lambda all_: all_.Add(_collection(model, faces)),
        "Solid Edge cannot close the part when these faces go. Give every face of the boss, "
        "rib or pocket, with its rounds, or use type region with one face of it.",
    )
    return {
        "status": "deleted",
        "type": kind,
        "feature_name": name,
        "faces_removed": len(faces),
        "removed": removed,
        "undo": _undo(name),
    }


def replace_face(doc: Any, face_ids: list[int], target_face_id: int) -> dict[str, Any]:
    """Bring faces onto the surface of another face of the part."""
    model = sync_edits._model(doc)
    faces = _chosen(model, face_ids)
    target = sync_edits._face(model, 0, target_face_id)
    if target_face_id in face_ids:
        raise ValueError("The target face can not be one of the faces to replace.")
    was = _describe(model, faces)
    name = _feature(
        doc,
        model,
        "ReplaceFaces",
        lambda all_: all_.Add(_collection(model, faces), target),
        "Solid Edge cannot bring this face onto the target: the faces beside it would not meet "
        "the target's surface, or it lies there already.",
    )
    return {
        "status": "replaced",
        "type": "replace",
        "feature_name": name,
        "was": was,
        "undo": _undo(name),
    }


def hollow(doc: Any, thickness: float, open_face_ids: list[int]) -> dict[str, Any]:
    """Hollow the part with one wall thickness, measured inwards from the outside."""
    if thickness <= 0:
        raise ValueError("The wall thickness must be more than 0.")
    model = sync_edits._model(doc)
    faces = _chosen(model, open_face_ids) if open_face_ids else []
    opened = _describe(model, faces)

    def make(all_: Any) -> None:
        if faces:
            all_.Add(_INSIDE, thickness, _collection(model, faces))
        else:
            all_.Add(_INSIDE, thickness)

    name = _feature(
        doc,
        model,
        "Thinwalls",
        make,
        "Solid Edge cannot hollow the part like this. The wall can be too thick for a thin or "
        "small spot (a rib, a hole wall, a small round), or an open face cuts a boss or a "
        "pocket off from the rest. Try a thinner wall or another open face.",
    )
    reply = {
        "status": "hollowed",
        "type": "hollow",
        "feature_name": name,
        "thickness": thickness,
        "open_faces": opened,
        "undo": _undo(name),
    }
    if not faces:
        reply["note"] = (
            "No face was opened: the hollow is closed on all sides and can not be seen from "
            "outside. Say so. To open it, undo this and give face_ids."
        )
    return reply


def scale(doc: Any, factor: float) -> dict[str, Any]:
    """Scale every body of the part evenly about the part's origin."""
    if factor <= 0 or factor == 1:
        raise ValueError("scale is a factor above 0 and not 1: 1.02 makes the part 2 % bigger.")
    model = sync_edits._model(doc)
    bodies = [each.Body for _, each in solid_models(doc)]
    name = _feature(
        doc,
        model,
        "ScaleBodyFeatures",
        # The last argument, a key point to scale about, is optional in the type library, and
        # without it the call is a type mismatch. None scales about the origin.
        lambda all_: all_.Add(len(bodies), bodies, factor, factor, factor, None),
        "Solid Edge cannot scale the part by this factor.",
    )
    return {
        "status": "scaled",
        "type": "scale",
        "feature_name": name,
        "scale": factor,
        "note": (
            "Every size changed, holes and threads too: a hole for a standard screw no longer "
            "has its standard size. The part grew or shrank about its origin; this tool cannot "
            "do it about another point, such as its centre."
        ),
        "undo": _undo(name),
    }


_COMBINE = {"unite": "Unions", "subtract": "Subtracts", "intersect": "Intersects"}


def combine(doc: Any, how: str, body_index: int, tool_body_index: int) -> dict[str, Any]:
    """Join, cut or intersect: ``body_index`` is changed by ``tool_body_index``."""
    models = dict(solid_models(doc))
    if len(models) < 2:
        text = "The part has only one body, so there is nothing to combine it with."
        shells = _items(sync_edits._model(doc).Body.Shells)
        pieces = sum(1 for shell in shells if not com_get(shell, "IsVoid", False))
        if pieces > 1:
            text += (
                f" That one body is {pieces} separate pieces with a gap between them (they came "
                "in like that). To join them, add material that touches both (create_extrude)."
            )
        else:
            text += (
                " Solids that touch are one body as soon as a file is opened. add_body, method "
                "feature, brings in a second body from a file."
            )
        raise ValueError(text)
    wrong = [each for each in (body_index, tool_body_index) if each not in models]
    if wrong or body_index == tool_body_index:
        raise ValueError(
            f"body_index and tool_body_index must be two different bodies of {sorted(models)}."
        )
    if how != "subtract":
        # Either way round gives the same solid. The later body is the one that goes, because
        # the other tools work on the first one.
        body_index, tool_body_index = sorted((body_index, tool_body_index))
    target, tool = models[body_index], models[tool_body_index]
    sides = ([_NO_SIDE],) if how == "subtract" else ()
    name = _feature(
        doc,
        target,
        _COMBINE[how],
        lambda all_: all_.Add(
            1, [target.Body], 1, [tool.Body], *sides, _SEVERAL_BODIES, _SEVERAL_BODIES
        ),
        "Solid Edge cannot combine these two bodies. They may not touch or overlap.",
    )
    reply = {
        "status": "combined",
        "type": how,
        "feature_name": name,
        "bodies": _bodies(doc),
        "undo": _undo(name),
    }
    if how == "subtract":
        reply["note"] = (
            f"Body {tool_body_index}, which made the cut, is still in the part as a body of its "
            "own, and an export contains it too. Say so."
        )
    return reply


def _new_body(doc: Any, name: str) -> None:
    """Add an empty body. A name that is taken is refused, also one of a body that stayed empty."""
    first = int(doc.Models.Count) + 1
    for each in [name] if name else [f"Body {number}" for number in range(first, first + 20)]:
        with contextlib.suppress(Exception):
            doc.Models.AddBody(_PART_BODY, each)
            return
    raise RuntimeError("Solid Edge added no new body. Give another body_name. Nothing was changed.")


def import_body(doc: Any, path: str, name: str) -> dict[str, Any]:
    """Bring the solid of a file in as a body of its own.

    ``Models.AddBodyFeature`` puts it in the active body and takes away what was there: on a
    part with a body that is the user's part. So an empty body is added first, in ordered mode:
    in synchronous mode the new solid can still land in the first body.
    """
    kept = _solids(doc)
    if kept:
        _ordered(doc)
        _new_body(doc, name)
    reason = ""
    try:
        doc.Models.AddBodyFeature(path)
    except Exception as error:
        reason = f" Solid Edge says: {describe_exception(error)}."
    if kept:  # the other tools work on the first body
        solid_models(doc)[0][1].ActivateBody()
    now = _solids(doc)
    if _same(now, kept):
        raise RuntimeError(
            "Solid Edge took no solid from this file: it can be damaged, or hold only surfaces."
            f"{reason} The part is unchanged."
        )
    if not _same(now[: len(kept)], kept) or len(now) <= len(kept):
        raise RuntimeError(
            f"The file did not come in as a body of its own.{reason} The part is NOT as it was: "
            "close it without saving."
        )
    index, model = solid_models(doc)[-1]
    # Solid Edge can give it the name of the first body's feature. Undone by that name, the
    # user's part would go.
    feature = model.Features.Item(model.Features.Count)
    feature.Name = f"Imported body {index}"
    return {
        "status": "created",
        "type": "body_feature",
        "feature_name": feature.Name,
        "import_file_name": path,
        "bodies": _bodies(doc),
        "note": "The new body lies where its own file has it, measured from the origin.",
        "undo": (
            f'manage_feature, action delete, feature_name "{feature.Name}", delete_body true; '
            "first delete what was made with it."
        ),
    }
