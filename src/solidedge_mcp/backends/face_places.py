"""Say in words where a face is, and which faces differ between two readings of a body.

An id means nothing to the person who asked: "face 405" is "the 15.875 mm hole towards the right".
The texts are in millimetres and in the axes of the part itself, with the words of the view cube.
All other lengths are metres, as in every backend.
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple

from . import sync_edits
from .comutil import com_get, late_bound
from .constants import FaceQueryConstants, GNTTypePropertyConstants

Vector = tuple[float, float, float]
Box = tuple[Vector, Vector]

_SIDES = (("left (-X)", "right (+X)"), ("front (-Y)", "back (+Y)"), ("bottom (-Z)", "top (+Z)"))
#: A body with more faces than this is not read face by face.
_MOST_FACES = 1000
#: Two sizes this close are the same.
_SAME_SIZE = 1e-6
#: Solid Edge gives a box with the slack of a faulty edge added (0.0025 mm seen): that is no move.
_SAME_PLACE = 1e-5
#: A face with a new id counts as the old one when its middle is this close.
_NEAR = 1e-3


class Place(NamedTuple):
    """One face as it was read."""

    kind: str
    box: Box
    radius: float | None
    #: The radius of its round edges, when they all have the same one.
    edge_radius: float | None


def _mm(metres: float) -> str:
    return f"{round(metres * 1000, 3) + 0.0:.10g}"


def _centre(box: Box) -> Vector:
    x, y, z = ((box[0][axis] + box[1][axis]) / 2 for axis in range(3))
    return x, y, z


def where(box: Box, body: Box) -> str:
    """Such as "on the right (+X) side, towards the top (+Z), centre at X 50, Y 5, Z 90 mm"."""
    on, near = [], []
    for axis, sides in enumerate(_SIDES):
        start, size = body[0][axis], body[1][axis] - body[0][axis]
        if size <= 0:
            continue
        low, high = (box[0][axis] - start) / size, (box[1][axis] - start) / size
        if high < 0.01 or low > 0.99:
            on.append(sides[low > 0.99])
        elif high - low < 0.67 and not 1 / 3 <= (low + high) / 2 <= 2 / 3:
            near.append(sides[low + high > 1])
    words = [f"on the {side} side" for side in on]
    if near:
        words.append(f"towards the {' and the '.join(near)}")
    x, y, z = (_mm(value) for value in _centre(box))
    return f"{', '.join(words) or 'near the middle'}, centre at X {x}, Y {y}, Z {z} mm"


def _edge_radius(face: Any) -> float | None:
    edges = face.Edges
    radii = []
    for index in range(1, int(edges.Count) + 1):
        radius = com_get(com_get(edges.Item(index), "Geometry"), "Radius")
        if isinstance(radius, (int, float)):
            radii.append(float(radius))
    return radii[0] if radii and max(radii) - min(radii) <= _SAME_SIZE else None


def read(face: Any) -> Place:
    face = late_bound(face)
    box = sync_edits.face_box(face)
    radius = sync_edits._radius(face)
    if radius is None:
        flat = com_get(com_get(face, "Geometry"), "Type") == GNTTypePropertyConstants.igPlane
        return Place("flat face" if flat else "curved face", box, None, None)
    bore = sync_edits._bore(face, radius)
    return Place("hole" if bore and bore.hole else "round face", box, radius, _edge_radius(face))


def describe(place: Place, body: Box) -> str:
    size = f" of {_mm(place.radius * 2)} mm diameter" if place.radius is not None else ""
    return f"{place.kind}{size} {where(place.box, body)}"


def read_all(body: Any) -> dict[int, Place] | None:
    """Face id -> how it is now; None when there are too many faces or one cannot be read."""
    try:
        faces = body.Faces(FaceQueryConstants.igQueryAll)
        if faces.Count > _MOST_FACES:
            return None
        found = [faces.Item(index) for index in range(1, int(faces.Count) + 1)]
        return {face.ID: read(face) for face in found}
    except Exception:
        return None


def _pairs(before: dict[int, Place], after: dict[int, Place]) -> list[tuple[int, int]]:
    """Old id and new id of each face that is still there."""
    pairs = [(each, each) for each in before if each in after]
    made = [each for each in after if each not in before]
    for old in (each for each in before if each not in after):
        near = [
            new
            for new in made
            if after[new].kind == before[old].kind
            and math.dist(_centre(after[new].box), _centre(before[old].box)) <= _NEAR
        ]
        if len(near) == 1:  # with more than one, which is which would be a guess
            pairs.append((old, near[0]))
            made.remove(near[0])
    return pairs


def _differ(one: float | None, other: float | None) -> bool:
    return one is not None and other is not None and abs(one - other) > _SAME_SIZE


def _size_change(face_id: int, was: Place, now: Place, after: dict[int, Place]) -> dict[str, Any]:
    """One round face with a new size. The edges say what a faulty hole was meant to be."""
    assert was.radius is not None and now.radius is not None
    # On a faulty hole the wall and its edges had two sizes; the edges are what fitted the plate.
    old = was.edge_radius if _differ(was.edge_radius, was.radius) else was.radius
    assert old is not None
    entry: dict[str, Any] = {
        "face_id": face_id,
        "old_diameter": old * 2,
        "new_diameter": now.radius * 2,
    }
    if old != was.radius:
        entry["was_faulty"] = (
            f"Before the repair the wall had {_mm(was.radius * 2)} mm diameter and its edges "
            f"{_mm(old * 2)} mm."
        )
    twins = [
        each
        for each, other in after.items()
        if each != face_id and other.kind == now.kind and not _differ(other.radius, old)
        if other.radius is not None
    ]
    if twins and _differ(now.radius, old):
        entry["equal_faces_of_old_size"] = twins[:20]
        entry["advice"] = (
            f"It no longer matches {len(twins)} others of {_mm(old * 2)} mm. Tell the user, and "
            "ask before you change it: face_operation, type resize_cylinder, "
            f"face_id {face_id}, radius {old * 1000:.8g}, only_this_face true makes it equal again."
        )
    return entry


def changes(before: dict[int, Place], after: dict[int, Place], body: Box) -> dict[str, Any]:
    """The round faces with a new size, the faces that moved, and those that came or went."""
    sizes, moved = [], []
    pairs = _pairs(before, after)
    for old, new in pairs:
        was, now = before[old], after[new]
        words = describe(now, body)
        if _differ(was.radius, now.radius) or _differ(was.edge_radius, now.edge_radius):
            sizes.append({"where": words, **_size_change(new, was, now, after)})
            shift = math.dist(_centre(was.box), _centre(now.box))
        else:
            shift = max(
                abs(a - b)
                for corner, other in zip(was.box, now.box, strict=True)
                for a, b in zip(corner, other, strict=True)
            )
        if shift > _SAME_PLACE:
            moved.append({"face_id": new, "where": words, "distance": shift})
    reply: dict[str, Any] = {"sizes_changed": sizes, "faces_moved": moved}
    if gone := sorted(set(before) - {old for old, _ in pairs}):
        reply["face_ids_gone"] = gone
        reply["faces_gone_where"] = [describe(before[each], body) for each in gone[:20]]
    if new_ids := sorted(set(after) - {new for _, new in pairs}):
        reply["face_ids_new"] = new_ids
        reply["faces_new_where"] = [describe(after[each], body) for each in new_ids[:20]]
    return reply
