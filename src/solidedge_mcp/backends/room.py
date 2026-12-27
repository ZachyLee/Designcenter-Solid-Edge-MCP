"""The room in front of a flat face of a placed part: how far it can go before it hits a part.

The closest gap between two parts cannot tell this (measured on Solid Edge 2026, 27 Dec 2026): a
bracket that stands on a plate has gap 0 to it, and its foot still had 6.35 mm to a pad of that
same plate. Solid Edge's clash check finds the pad only once the foot is in it. So the triangles
of the parts that lie in front of the face are measured along the face's own direction.

All lengths here are metres, as in every backend.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from . import gaps, sync_edits
from .comutil import com_get, solid_models
from .constants import GNTTypePropertyConstants
from .facets import body_facets
from .gaps import CONTACT

Vector = tuple[float, float, float]
Flat = tuple[float, float]
Triangle = list[Vector]

#: How far a triangle may lie off a round face: 0.02 mm. On flat faces there is no error.
TOLERANCE = 2e-5
#: Two triangles share less than this (m2) when only their edges meet: 0.0001 mm2.
_SLIVER = 1e-10


def _dot(a: Any, b: Any) -> float:
    return float(a[0] * b[0] + a[1] * b[1] + a[2] * b[2])


def _across(along: Vector) -> tuple[Vector, Vector]:
    """Two directions square to ``along`` and to each other."""
    least = min(range(3), key=lambda k: abs(along[k]))
    x, y, z = along
    first = ((0.0, z, -y), (-z, 0.0, x), (y, -x, 0.0))[least]
    size = math.hypot(*first)
    u = (first[0] / size, first[1] / size, first[2] / size)
    return u, (y * u[2] - z * u[1], z * u[0] - x * u[2], x * u[1] - y * u[0])


def _common(one: Triangle, other: Triangle) -> Triangle:
    """What two triangles share, seen along the third axis, with the heights of ``other``."""
    turn = (one[1][0] - one[0][0]) * (one[2][1] - one[0][1]) - (one[1][1] - one[0][1]) * (
        one[2][0] - one[0][0]
    )
    corners = one if turn > 0 else one[::-1]
    kept = other
    for at in range(3):
        a, b = corners[at], corners[(at + 1) % 3]

        def inside(p: Vector, a: Vector = a, b: Vector = b) -> float:
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

        before, kept = kept, []
        for number, p in enumerate(before):
            q = before[(number + 1) % len(before)]
            side_p, side_q = inside(p), inside(q)
            if side_p >= 0:
                kept.append(p)
            if (side_p > 0 > side_q) or (side_p < 0 < side_q):
                t = side_p / (side_p - side_q)
                kept.append(
                    (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]), p[2] + t * (q[2] - p[2]))
                )
    return kept


def _area(shape: Triangle) -> float:
    return (
        abs(
            sum(
                p[0] * q[1] - q[0] * p[1] for p, q in zip(shape, shape[1:] + shape[:1], strict=True)
            )
        )
        / 2
    )


def _box(corners: Triangle) -> tuple[Vector, Vector]:
    low, high = (tuple(pick(p[k] for p in corners) for k in range(3)) for pick in (min, max))
    return low, high  # type: ignore[return-value]


def _ahead(face: list[Triangle], part: list[Triangle]) -> float | None:
    """The shortest way up (third axis) from the face at height 0 to the part, or None."""
    low, high = _box([p for each in face for p in each])
    patches = [(each, *_box(each)) for each in face]
    best: float | None = None
    for triangle in part:
        below, above = _box(triangle)
        if (
            above[2] < -CONTACT
            or (best is not None and below[2] >= best)
            or any(above[k] <= low[k] or below[k] >= high[k] for k in (0, 1))
        ):
            continue
        for patch, least, most in patches:
            if any(above[k] <= least[k] or below[k] >= most[k] for k in (0, 1)):
                continue
            shared = _common(patch, triangle)
            if len(shared) < 3 or _area(shared) < _SLIVER:
                continue
            height = min(p[2] for p in shared)
            if height >= -CONTACT and (best is None or height < best):
                best = max(height, 0.0)
    return best


def _triangles(
    body: Any, matrix: list[float], see: Callable[[Vector], Vector]
) -> list[tuple[int, Triangle]]:
    """(face id, corners) of a placed body, each corner as ``see`` gives it."""
    points, ids = body_facets(body, TOLERANCE)

    def placed(at: int) -> Vector:
        x, y, z = points[at : at + 3]
        a, b, c = (
            x * matrix[k] + y * matrix[4 + k] + z * matrix[8 + k] + matrix[12 + k] for k in range(3)
        )
        return see((a, b, c))

    return [(face, [placed(9 * n + 3 * k) for k in range(3)]) for n, face in enumerate(ids)]


def _document(occurrence: Any, path: Any) -> Any:
    return com_get(occurrence, "SubOccurrenceDocument" if len(path) > 1 else "OccurrenceDocument")


def _matrix(occurrence: Any) -> list[float]:
    return [float(value) for value in occurrence.GetMatrix([0.0] * 16)]


def in_front(doc: Any, path: list[int], face_id: int) -> dict[str, Any]:
    """How far the flat face can go straight out of its part before it meets another part."""
    occurrence = gaps._chain(doc, path)[-1]
    document = _document(occurrence, path)
    face = gaps._part_face(document, face_id)
    if com_get(face.Geometry, "Type") != GNTTypePropertyConstants.igPlane:
        raise ValueError(
            "The room in front of a face needs a flat face. For a round one give path_b too."
        )
    matrix = _matrix(occurrence)
    normal = sync_edits.face_normal(face)
    out = [sum(normal[row] * matrix[4 * row + k] for row in range(3)) for k in range(3)]
    size = math.hypot(*out)
    along = (out[0] / size, out[1] / size, out[2] / size)
    u, v = _across(along)

    def turned(p: Any) -> Vector:
        return _dot(p, u), _dot(p, v), _dot(p, along)

    own = [t for f, t in _triangles(document.Models.Item(1).Body, matrix, turned) if f == face_id]
    if not own:
        raise ValueError(f"Solid Edge gave no triangles for face {face_id}.")
    level = own[0][0][2]

    def seen(p: Any) -> Vector:
        a, b, c = turned(p)
        return a, b, c - level

    own = [[(p[0], p[1], 0.0) for p in t] for t in own]
    low, high = _box([p for t in own for p in t])

    others: list[tuple[float, gaps.Part]] = []
    itself: list[gaps.Part] = []
    for at in range(doc.Occurrences.Count):
        for part in gaps._parts(doc.Occurrences.Item(at + 1), (at,), []):
            if part.path == tuple(path):
                itself.append(part)
                continue
            corners = [
                seen((x, y, z))
                for x in (part.low[0], part.high[0])
                for y in (part.low[1], part.high[1])
                for z in (part.low[2], part.high[2])
            ]
            below, above = _box(corners)
            if above[2] >= -CONTACT and all(
                above[k] > low[k] and below[k] < high[k] for k in (0, 1)
            ):
                others.append((below[2], part))
    # A part that the face is already in shows only its far side ahead, so it is named apart.
    behind = [part for start, part in others if start < -CONTACT]
    inside = [part.said() for part in behind if gaps._clashes(doc, itself, [part])]
    best: tuple[float, gaps.Part] | None = None
    for start, part in sorted(others, key=lambda each: each[0]):
        if best is not None and start >= best[0]:
            break
        other = gaps._chain(doc, list(part.path))[-1]
        place = _matrix(other)
        solid = [
            t
            for _, model in solid_models(_document(other, part.path))
            for _, t in _triangles(model.Body, place, seen)
        ]
        way = _ahead(own, solid)
        if way is not None and (best is None or way < best[0]):
            best = (way, part)
    reply: dict[str, Any] = {
        "part_a": {"name": str(occurrence.Name), "path": list(path)},
        "direction": [round(value, 6) + 0.0 for value in along],
    }
    if inside:
        reply["overlaps"] = inside
        reply["overlaps_note"] = (
            "This part already runs into the parts in overlaps. If the face is in one of them "
            "there is no room, and the distance is only to the next part behind it."
        )
    if best is None:
        return {"distance": None, **reply, "note": "No other part lies in front of this face."}
    return {"distance": best[0], **reply, "part_b": best[1].said()}
