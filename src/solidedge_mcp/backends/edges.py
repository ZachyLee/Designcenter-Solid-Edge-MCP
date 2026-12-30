"""The edges of a part's solid by their lasting numbers.

``Edge.ID`` stays the same after a save and after a move of another face, and
``Body.GetEntityByID`` gives the edge back (there is no ``GetEdgeByEdgeID``).
A round takes the numbers of the edges it uses up away. One edge costs about
1 ms with ``Member`` (6 ms with late-bound calls: a frame of 530 edges then took
over 3 s); asking what kind of curve it is costs 6 ms more, so the line itself
says that where it can. Solid Edge 2026.
"""

from __future__ import annotations

import math
import time
from typing import Any

from .comutil import com_get, late_bound
from .constants import GNTTypePropertyConstants
from .facets import facets_with_normals
from .invoke import (
    FILLED,
    IN,
    OUT,
    VT_ARRAY,
    VT_BYREF,
    VT_DISPATCH,
    VT_I4,
    VT_R8,
    Member,
    invoke_method,
)

Point = tuple[float, float, float]

EDGE_SECONDS = 3.0
_CHORD = 0.0001  # how far the drawn line may lie off the edge, in metres
_SAME = 2e-6
_ENOUGH = 5  # points that settle whether a curve is round; fewer lie on a circle by chance
_ENTITY_IS_EDGE = 5002  # Body.GetEntityType; a face answers 5004
_FACES = ((VT_BYREF | VT_I4, OUT), (VT_BYREF | VT_ARRAY | VT_DISPATCH, OUT))
_STROKE = ((VT_R8, IN), (VT_BYREF | VT_I4, OUT), FILLED, (VT_BYREF | VT_ARRAY | VT_R8, OUT))
_SMOOTH = math.radians(1.0)
_KINDS = {
    GNTTypePropertyConstants.igLine: "line",
    GNTTypePropertyConstants.igCircle: "circle",
}


class TooSlow(RuntimeError):
    """The edges of a part take longer than the caller can wait."""


def edge_by_id(body: Any, edge_id: int) -> Any | None:
    """The edge with that number, or None when the solid has none (a face's number is none)."""
    try:
        found = body.GetEntityByID(edge_id)
        return late_bound(found) if body.GetEntityType(found) == _ENTITY_IS_EDGE else None
    except Exception:  # E_INVALIDARG for a number the body does not have
        return None


def points_of(edge: Any, stroke: Member | None = None) -> list[Point]:
    stroke = stroke or Member("GetStrokeData", types=_STROKE)
    flat = stroke(edge, _CHORD, 0, [], [])[1]
    return [(flat[i], flat[i + 1], flat[i + 2]) for i in range(0, len(flat) - 2, 3)]


def _minus(a: Point, b: Point) -> Point:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _cross(a: Point, b: Point) -> Point:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def _dot(a: Point, b: Point) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _circle(points: list[Point]) -> tuple[Point, float] | None:
    """The middle and radius of the circle through all points, or None."""
    a = points[0]
    u, v = _minus(points[len(points) // 3], a), _minus(points[2 * len(points) // 3], a)
    n = _cross(u, v)
    size = _dot(n, n)
    if size < 1e-24:
        return None
    left, right = _cross(n, u), _cross(v, n)
    uu, vv = _dot(u, u), _dot(v, v)
    middle: Point = (
        a[0] + (vv * left[0] + uu * right[0]) / (2 * size),
        a[1] + (vv * left[1] + uu * right[1]) / (2 * size),
        a[2] + (vv * left[2] + uu * right[2]) / (2 * size),
    )
    radius = math.dist(a, middle)
    for p in points:
        off_plane = abs(_dot(_minus(p, a), n)) / math.sqrt(size)
        if abs(math.dist(p, middle) - radius) > _SAME or off_plane > _SAME:
            return None
    return middle, radius


def _around(points: list[Point], middle: Point) -> float:
    """The angle an arc goes through, from the pieces of its drawn line."""
    total = 0.0
    for p, q in zip(points, points[1:], strict=False):
        a, b = _minus(p, middle), _minus(q, middle)
        cross = _cross(a, b)
        total += math.atan2(math.sqrt(_dot(cross, cross)), _dot(a, b))
    return total


def _kind_of(edge: Any, points: list[Point]) -> tuple[str, float | None, float | None]:
    """Kind, radius and length, each None when the drawn line does not settle it."""
    if len(points) == 2:
        return "line", None, math.dist(*points)
    if len(points) >= _ENOUGH:
        found = _circle(points)
        if found:
            return "circle", found[1], found[1] * _around(points, found[0])
        return "curve", None, None
    geometry = late_bound(late_bound(edge).Geometry)
    kind = _KINDS.get(com_get(geometry, "Type"), "curve")
    if kind != "circle":
        return kind, None, None
    middle, _, radius = geometry.GetCircleData([0.0] * 3, [0.0] * 3)
    return kind, float(radius), float(radius) * _around(points, middle)


def _drawn_length(points: list[Point]) -> float:
    return sum(math.dist(p, q) for p, q in zip(points, points[1:], strict=False))


def edges_for_picking(body: Any, seconds: float = EDGE_SECONDS) -> list[dict[str, Any]]:
    """Every edge as a drawn line in millimetres, with its number and what it is.

    The length of a free curve is that of the drawn line, so a trace too short.
    ``smooth`` (see is_smooth) is left out where it cannot be told or the time is
    up. Raises TooSlow when the lines themselves do not fit in the time.
    """
    until = time.monotonic() + seconds
    edges = body.Edges(1)
    count = int(edges.Count)
    item, number = Member("Item"), Member("ID")
    stroke = Member("GetStrokeData", types=_STROKE)
    found = []
    lines = []
    for i in range(1, count + 1):
        if time.monotonic() > until:
            raise TooSlow(
                f"The part has {count} edges; reading them takes longer than {seconds:g} s."
            )
        edge = item(edges, i)
        points = points_of(edge, stroke)
        if len(points) < 2:
            continue
        kind, radius, length = _kind_of(edge, points)
        entry: dict[str, Any] = {
            "id": int(number(edge)),
            "kind": kind,
            "length": round((length or _drawn_length(points)) * 1000, 3),
            "closed": math.dist(points[0], points[-1]) < _SAME,
            "points": [[round(c * 1000, 3) for c in p] for p in points],
        }
        if radius is not None:
            entry["radius"] = round(radius * 1000, 4)
        found.append(entry)
        lines.append((edge, points))
    corners = _corners(body)
    for entry, (edge, points) in zip(found, lines, strict=True):
        smooth = _smooth_from(corners, points)
        if smooth is None and time.monotonic() < until:
            smooth = is_smooth(edge, points)
        if smooth is not None:
            entry["smooth"] = smooth
    return found


Corners = dict[tuple[int, ...], dict[int, Point]]


def _place(point: Point) -> tuple[int, ...]:
    return tuple(round(c / _SAME) for c in point)


def _corners(body: Any) -> Corners:
    """The direction of each face at each corner of the triangles. One call for all edges."""
    found: Corners = {}
    try:
        flat, faces, normals = facets_with_normals(body, _CHORD)
    except Exception:  # is_smooth asks edge by edge
        return found
    for i in range(0, len(normals) - 2, 3):
        place = _place((flat[i], flat[i + 1], flat[i + 2]))
        normal = (normals[i], normals[i + 1], normals[i + 2])
        found.setdefault(place, {})[faces[i // 9]] = normal
    return found


def _smooth_from(corners: Corners, points: list[Point]) -> bool | None:
    """is_smooth, read at both ends of the edge; None when the triangles do not settle it.

    It said the same as is_smooth for all 490 edges it settled of 499 on five
    parts, in 0.03 s where that takes 4 s (Solid Edge 2026).
    """
    start, end = (corners.get(_place(p), {}) for p in (points[0], points[-1]))
    both = [face for face in start if face in end]
    if len(both) != 2:
        return None
    first, last = (_no_corner(at[both[0]], at[both[1]]) for at in (start, end))
    return first if first == last else None


def _no_corner(a: Point, b: Point) -> bool:
    cross = _cross(a, b)
    return math.atan2(math.sqrt(_dot(cross, cross)), _dot(a, b)) < _SMOOTH


def describe_edge(edge: Any, edge_id: int) -> dict[str, Any]:
    """What an edge is, how long, and the box round it. Metres."""
    points = points_of(edge)
    kind, radius, length = _kind_of(edge, points)
    if length is None:
        start, end = edge.GetParamExtents()[:2]
        length = float(edge.GetLengthAtParam(start, end))
    info: dict[str, Any] = {
        "id": edge_id,
        "kind": kind,
        "length": length,
        "closed": math.dist(points[0], points[-1]) < _SAME,
        "min": [min(p[k] for p in points) for k in range(3)],
        "max": [max(p[k] for p in points) for k in range(3)],
    }
    smooth = is_smooth(edge, points)
    if smooth is not None:
        info["smooth"] = smooth
    if radius is not None:
        info["radius"] = radius
    return info


def is_smooth(edge: Any, points: list[Point] | None = None) -> bool | None:
    """Whether the two faces of an edge run into each other without a corner.

    The border of a round is such an edge, and Solid Edge refuses a round or a
    chamfer on it with a bare E_FAIL. None when it cannot be told. Measured in
    the middle of the edge only; ``points`` are its points_of, when known.
    """
    try:
        points = points or points_of(edge)
        middle = points[len(points) // 2]
        if len(points) == 2:
            (a, b, c), (x, y, z) = points
            middle = ((a + x) / 2, (b + y) / 2, (c + z) / 2)
        normals = []
        for item in invoke_method(late_bound(edge), "GetFaces", _FACES)[1] or ():
            face = late_bound(item)
            place = face.GetParamAtPoint(1, list(middle), [], [], [], [])[3]
            answer = face.GetNormal(1, list(place), [0.0] * 3)
            normal = answer[-1] if isinstance(answer[-1], (tuple, list)) else answer
            normals.append((float(normal[0]), float(normal[1]), float(normal[2])))
        if len(normals) != 2:
            return None
        return _no_corner(*normals)
    except Exception:
        return None
