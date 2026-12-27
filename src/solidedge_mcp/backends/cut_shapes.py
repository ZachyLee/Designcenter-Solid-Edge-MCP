"""The wall that a cut of any outline, or of a ball, would leave.

``walls`` looks at round holes, where breaking out at the side is a mistake. A slot, a step or a
box is often meant to run out at the side, so for these cuts a face that the cut goes through is
no question. Only a wall that stays and gets thin is.

All lengths here are metres, as in every backend.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import Any, NamedTuple

from . import sync_edits
from .comutil import com_get
from .constants import Geom2dOrientationConstants
from .room import TOLERANCE, Triangle, Vector, _box, _dot

Flat = tuple[float, float]
Segment = tuple[Flat, Flat]
Solid = list[tuple[int, Triangle]]

#: Solid Edge numbers have noise.
NOISE = 1e-6
#: How much a wall must face away from the cut to be a wall beside it (cosine).
BESIDE = 0.2
#: How square to the cut a face must be to count as the floor under it (cosine).
FLOOR = 0.99
#: The cut and a face closer than this touch: the cut comes out there.
_TOUCH = NOISE + 2 * TOLERANCE
#: A closed outline ends where it began, as far as Solid Edge draws it.
_CLOSED = 1e-6
#: Straight pieces per full circle: 0.015 mm off at a radius of 100 mm.
_PIECES = 180


class Wall(NamedTuple):
    left: float
    solid: int
    face_id: int
    floor: bool


class Frame(NamedTuple):
    """Where a flat outline lies in the part: its origin, its x, its y, and the way of the cut."""

    root: Vector
    x: Vector
    y: Vector
    way: Vector

    def see(self, p: Vector) -> Vector:
        apart = [p[k] - self.root[k] for k in range(3)]
        return _dot(apart, self.x), _dot(apart, self.y), _dot(apart, self.way)


def clipped(corners: Triangle, low: float, high: float) -> Triangle:
    """The part of a triangle between two heights (third axis)."""
    for limit, sign in ((low, 1.0), (high, -1.0)):
        kept: Triangle = []
        for number, p in enumerate(corners):
            q = corners[(number + 1) % len(corners)]
            above_p, above_q = sign * (p[2] - limit), sign * (q[2] - limit)
            if above_p >= 0:
                kept.append(p)
            if (above_p > 0 > above_q) or (above_p < 0 < above_q):
                t = above_p / (above_p - above_q)
                x, y, z = (p[k] + t * (q[k] - p[k]) for k in range(3))
                kept.append((x, y, z))
        corners = kept
        if not corners:
            break
    return corners


def floors(faces: list[tuple[int, float, float]], start: float, end: float) -> tuple[float, int]:
    """(what stays under the end of a cut or before its start, the face there).

    ``faces``: (face id, height, 1 or -1: whether it looks along the cut or against it), of the
    flat faces across the way of the cut. A face that looks the other way comes first where the
    cut ends in the open: what lies behind that was as thin before.
    shortcut: read for the whole cut at once, so a cut that ends partly in the open is not
    checked there; look per spot when that comes up.
    """
    best = (math.inf, -1)
    for limit, way in ((end, 1.0), (-start, -1.0)):
        beyond = [(way * height - limit, face, way * looks) for face, height, looks in faces]
        open_at = min((far for far, _, looks in beyond if looks < 0 and far >= -NOISE), default=9e9)
        for far, face, looks in beyond:
            if looks > 0 and NOISE < far < min(best[0], open_at):
                best = far, face
    return best


# ---------------------------------------------------------------------------
# Flat shapes
# ---------------------------------------------------------------------------


def _inside(point: Flat, outline: list[Segment]) -> bool:
    x, y = point
    crossed = False
    for (ax, ay), (bx, by) in outline:
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            crossed = not crossed
    return crossed


def _foot(p: Any, a: Any, b: Any) -> tuple[float, float]:
    """How far ``p`` is from the line a-b in the plane, and where on it (0 to 1)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    size = dx * dx + dy * dy
    t = 0.0 if size == 0 else min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / size))
    return math.hypot(a[0] + t * dx - p[0], a[1] + t * dy - p[1]), t


def _cross_at(a: Any, b: Any, c: Any, d: Any) -> bool:
    def side(p: Any, q: Any, r: Any) -> float:
        return float((q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]))

    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def _middle(shape: Triangle) -> Vector:
    x, y, z = (sum(p[k] for p in shape) / len(shape) for k in range(3))
    return x, y, z


def _covered(shape: Triangle, outline: list[Segment]) -> bool:
    """Whether a flat shape and the outline share more than an edge."""
    middle = _middle(shape)
    if _inside((middle[0], middle[1]), outline):
        return True
    # A little smaller, so that an outline that runs along its edge does not count.
    size = max(math.dist(p, middle) for p in shape) or 1.0
    small = [
        tuple(middle[k] + (p[k] - middle[k]) * max(0.0, 1 - _TOUCH / size) for k in range(3))
        for p in shape
    ]
    edges = list(zip(small, small[1:] + small[:1], strict=True))
    return (
        any(_cross_at(p, q, a, b) for a, b in outline for p, q in edges)
        or any(_inside((p[0], p[1]), outline) for p in small)
        or any(_inside(a, [((p[0], p[1]), (q[0], q[1])) for p, q in edges]) for a, _ in outline)
    )


def _gap(shape: Triangle, outline: list[Segment]) -> tuple[float, Vector, Flat]:
    """The least distance in the plane, with the spot on the shape and the spot on the outline."""
    best: tuple[float, Vector, Flat] = (math.inf, shape[0], outline[0][0])
    low, high = _box(shape)
    for a, b in outline:
        apart = math.hypot(
            *(max(min(a[k], b[k]) - high[k], low[k] - max(a[k], b[k]), 0.0) for k in (0, 1))
        )
        if apart >= best[0]:
            continue
        for number, p in enumerate(shape):
            q = shape[(number + 1) % len(shape)]
            away, t = _foot(p, a, b)
            if away < best[0]:
                best = away, p, (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            for end in (a, b):
                away, t = _foot(end, p, q)
                if away < best[0]:
                    x, y, z = (p[k] + t * (q[k] - p[k]) for k in range(3))
                    best = away, (x, y, z), end
    return best


# ---------------------------------------------------------------------------
# Is it one piece of material between the cut and the face?
# ---------------------------------------------------------------------------


def _hits(start: Vector, way: Vector, triangle: Triangle) -> float | None:
    """How far along ``way`` a line from ``start`` goes through a triangle, or None."""
    a, b, c = triangle
    one, two = ([q[k] - a[k] for k in range(3)] for q in (b, c))
    p = sync_edits._cross(way, two)
    turn = _dot(one, p)
    if abs(turn) < 1e-18:
        return None
    from_a = [start[k] - a[k] for k in range(3)]
    u = _dot(from_a, p) / turn
    q = sync_edits._cross(from_a, one)
    v = _dot(way, q) / turn
    if u < 0 or v < 0 or u + v > 1:
        return None
    return _dot(two, q) / turn


def _solid_between(
    spot: Vector, middle: Vector, back: Vector, far: float, solid: list[Triangle]
) -> bool:
    """Whether the ``far`` from a spot on a face back to the cut is all material.

    Air in between means that the wall behind it was there before, as thin as it is.
    """
    # Off the edge of the triangle: a line along an edge meets the faces there or not, by chance.
    aside = min(0.01, TOLERANCE / (math.dist(spot, middle) or 1.0))
    x, y, z = (spot[k] + aside * (middle[k] - spot[k]) for k in range(3))
    crossed = (_hits((x, y, z), back, each) for each in solid)
    return not any(at is not None and _TOUCH < at < far + _TOUCH for at in crossed)


def _thinnest(
    found: list[tuple[float, int, Vector, Vector, Vector]],
    open_: set[int],
    number: int,
    solid: list[Triangle],
) -> Wall | None:
    """``found``: (what stays, face, spot on it, middle of its triangle, way back to the cut)."""
    for left, face, spot, middle, back in sorted(found, key=lambda each: each[0]):
        if face not in open_ and _solid_between(spot, middle, back, left, solid):
            return Wall(left, number, face, False)
    return None


def _normal(corners: Triangle) -> tuple[Vector, float]:
    one, other = ([corners[k][n] - corners[0][n] for n in range(3)] for k in (1, 2))
    normal = sync_edits._cross(one, other)
    return normal, math.hypot(*normal)


def beside_outline(
    solids: list[Solid], frame: Frame, outline: list[Segment], start: float, end: float, thin: float
) -> Wall | None:
    """The thinnest wall under ``thin`` that a cut with this outline leaves, or None."""
    corners = [p for segment in outline for p in segment]
    low, high = ([pick(p[k] for p in corners) for k in (0, 1)] for pick in (min, max))
    best: Wall | None = None
    for number, triangles in enumerate(solids):
        placed = [(face, [frame.see(p) for p in each]) for face, each in triangles]
        across: list[tuple[int, float, float]] = []
        found: list[tuple[float, int, Vector, Vector, Vector]] = []
        open_: set[int] = set()
        for face, seen in placed:
            least, most = _box(seen)
            if any(least[k] > high[k] + thin or most[k] < low[k] - thin for k in (0, 1)):
                continue
            normal, size = _normal(seen)
            if size == 0:
                continue
            if abs(normal[2]) > FLOOR * size:
                if _covered(seen, outline):
                    across.append((face, least[2], math.copysign(1.0, normal[2])))
                continue
            within = clipped(seen, start + TOLERANCE, end - TOLERANCE)
            if not within:
                continue
            away, spot, on = _gap(within, outline)
            if away <= _TOUCH or _covered(within, outline):
                open_.add(face)
            elif away < thin:
                way = ((spot[0] - on[0]) / away, (spot[1] - on[1]) / away)
                if normal[0] * way[0] + normal[1] * way[1] > BESIDE * size:
                    found.append((away, face, spot, _middle(within), (-way[0], -way[1], 0.0)))
        wall = _thinnest(found, open_, number, [seen for _, seen in placed])
        floor, face = floors(across, start, end)
        if floor < thin and (wall is None or floor < wall.left):
            wall = Wall(floor, number, face, True)
        if wall is not None and (best is None or wall.left < best.left):
            best = wall
    return best


def _nearest_in(p: Vector, triangle: Triangle) -> Vector:
    """The spot of a triangle that is closest to a point."""
    normal, size = _normal(triangle)
    if size:
        unit = [each / size for each in normal]
        off = _dot([p[k] - triangle[0][k] for k in range(3)], unit)
        x, y, z = (p[k] - off * unit[k] for k in range(3))
        foot = (x, y, z)
        if _hits(foot, normal, triangle) is not None:
            return foot
    best, found = math.inf, triangle[0]
    for number, a in enumerate(triangle):
        b = triangle[(number + 1) % 3]
        along = [b[k] - a[k] for k in range(3)]
        length = _dot(along, along)
        t = _dot([p[k] - a[k] for k in range(3)], along) / length if length else 0.0
        t = min(1.0, max(0.0, t))
        x, y, z = (a[k] + t * along[k] for k in range(3))
        if math.dist((x, y, z), p) < best:
            best, found = math.dist((x, y, z), p), (x, y, z)
    return found


def beside_ball(solids: list[Solid], centre: Vector, radius: float, thin: float) -> Wall | None:
    """The thinnest wall under ``thin`` that a ball cut leaves, or None."""
    best: Wall | None = None
    reach = radius + thin
    for number, triangles in enumerate(solids):
        found: list[tuple[float, int, Vector, Vector, Vector]] = []
        open_: set[int] = set()
        for face, corners in triangles:
            low, high = _box(corners)
            if any(low[k] > centre[k] + reach or high[k] < centre[k] - reach for k in range(3)):
                continue
            normal, size = _normal(corners)
            spot = _nearest_in(centre, corners)
            away = math.dist(spot, centre)
            if away <= radius + _TOUCH:
                open_.add(face)
            elif away < reach:
                x, y, z = ((centre[k] - spot[k]) / away for k in range(3))
                if -_dot(normal, (x, y, z)) > BESIDE * size:
                    found.append((away - radius, face, spot, _middle(corners), (x, y, z)))
        wall = _thinnest(found, open_, number, [each for _, each in triangles])
        if wall is not None and (best is None or wall.left < best.left):
            best = wall
    return best


# ---------------------------------------------------------------------------
# What a sketch looks like
# ---------------------------------------------------------------------------


def _elements(profile: Any, name: str) -> Iterator[Any]:
    for each in sync_edits._items(com_get(profile, name)):
        if not profile.IsConstructionElement(each):
            yield each


def _round(centre: Any, radius: float, start: float, sweep: float) -> list[Segment]:
    count = max(2, math.ceil(_PIECES * abs(sweep) / (2 * math.pi)))
    spots = [
        (
            centre[0] + radius * math.cos(start + sweep * at / count),
            centre[1] + radius * math.sin(start + sweep * at / count),
        )
        for at in range(count + 1)
    ]
    return list(zip(spots, spots[1:], strict=False))


def outline(profile: Any) -> list[Segment] | None:
    """The lines, arcs and circles of a closed sketch as straight pieces.

    None when it holds another curve, or is not closed: then the cut is not checked.
    """
    for name in ("Ellipses2d", "EllipticalArcs2d", "BSplineCurves2d"):
        if any(True for _ in _elements(profile, name)):
            return None
    found: list[Segment] = []
    ends: list[Flat] = []
    for line in _elements(profile, "Lines2d"):
        a, b = (tuple(getattr(line, name)()[:2]) for name in ("GetStartPoint", "GetEndPoint"))
        found.append((a, b))
        ends += [a, b]
    for arc in _elements(profile, "Arcs2d"):
        centre, a, b = (
            getattr(arc, name)()[:2] for name in ("GetCenterPoint", "GetStartPoint", "GetEndPoint")
        )
        start = math.atan2(a[1] - centre[1], a[0] - centre[0])
        left = arc.Orientation == Geom2dOrientationConstants.igGeom2dOrientCounterClockwise
        sweep = abs(float(arc.SweepAngle)) * (1 if left else -1)
        pieces = _round(centre, float(arc.Radius), start, sweep)
        if math.dist(pieces[-1][1], b) > _CLOSED:
            return None
        found += pieces
        ends += [(a[0], a[1]), (b[0], b[1])]
    for circle in _elements(profile, "Circles2d"):
        found += _round(circle.GetCenterPoint()[:2], float(circle.Radius), 0.0, 2 * math.pi)
    for number, end in enumerate(ends):
        if (
            sum(math.dist(end, other) < _CLOSED for other in ends[:number] + ends[number + 1 :])
            != 1
        ):
            return None
    return found or None


def sketch_frame(profile: Any) -> Frame:
    """Where the sketch lies in the part; the way of the cut is its plane's normal."""
    root, x, y = (
        sync_edits._flat(profile.Convert2DCoordinate(*at))[:3]
        for at in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
    )
    along, up = (tuple(each[k] - root[k] for k in range(3)) for each in (x, y))
    return Frame((root[0], root[1], root[2]), along, up, sync_edits._cross(along, up))  # type: ignore[arg-type]
