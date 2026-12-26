"""Find the draft element a sheet coordinate points at.

Every dimension API in ``fwksupp.tlb`` takes the *object* being dimensioned:
``Dimensions.AddRadius(Object)``, ``AddDistanceBetweenObjects(Object1, x1, y1,
z1, keyPoint1, Object2, ...)``, ``AddAngleBetweenObjects(...)``. None of them
accepts bare coordinates. Several tools here were written as though a
coordinate-only overload existed -- ``AddRadial``, ``AddDiameter``,
``AddOrdinate``, ``AddDistanceBetweenPoints`` -- and none of those names is in
any Solid Edge type library, so those calls always raised.

Rather than declare a coordinate-driven dimension impossible, this module does
what an operator does with a mouse: it looks at the point and picks the
nearest element. That makes the object-based APIs reachable from the
coordinates an MCP caller actually has.

Geometry lives in two places. Sheet-level draft geometry (``sheet.Lines2d``
and friends) is already in sheet coordinates. Geometry derived from a model
lives on each drawing view (``view.DVLines2d`` and friends) in *view*
coordinates, which ``DrawingView.ViewToSheet`` converts. Verified against
Solid Edge 2026: a view placed at (0.2, 0.15) reports its first line running
from (-0.04, 0.01) to (0.04, 0.01), and ``ViewToSheet(0, 0)`` returns
(0.2, 0.15).
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from ..comutil import com_get

#: Sheet-level collections, mapped to the kind of curve they hold.
_SHEET_COLLECTIONS: dict[str, str] = {
    "Lines2d": "line",
    "Circles2d": "circle",
    "Arcs2d": "arc",
    "Ellipses2d": "curve",
    "EllipticalArcs2d": "curve",
    "LineStrings2d": "curve",
    "BsplineCurves2d": "curve",
    "Points2d": "point",
}

#: The same geometry as projected into a drawing view, in view coordinates.
_VIEW_COLLECTIONS: dict[str, str] = {
    "DVLines2d": "line",
    "DVCircles2d": "circle",
    "DVArcs2d": "arc",
    "DVEllipses2d": "curve",
    "DVEllipticalArcs2d": "curve",
    "DVLineStrings2d": "curve",
    "DVBSplineCurves2d": "curve",
    "DVPoints2d": "point",
}

#: Stop walking after this many elements. A busy sheet would otherwise cost
#: thousands of cross-process COM calls for a single dimension.
_SCAN_LIMIT = 4000

Mapper = Callable[[float, float], "tuple[float, float]"]


@dataclass(frozen=True)
class Hit:
    """An element found near a query point, with everything a caller needs."""

    obj: Any
    kind: str
    distance: float
    source: str
    #: Which collection it came from and where in it. pywin32 hands back a
    #: fresh wrapper for every Item() call, so ``hit_a.obj is hit_b.obj`` is
    #: False even for the same element. This triple is the real identity.
    collection: str = ""
    index: int = 0
    center: tuple[float, float] | None = None
    #: The radius of the model, not of the curve as drawn.
    radius: float | None = None
    #: The ends, the middle and the four outermost points, on the sheet.
    keypoints: tuple[tuple[float, float], ...] = ()

    @property
    def target(self) -> Any:
        """What a dimension takes: geometry in a view goes in as its Reference.

        The drawn element itself is accepted too, and then the coordinates are
        read as if the view stood at scale 1 on the corner of the sheet, so the
        dimension measures between two wrong points. Verified on Solid Edge 2026.
        """
        return self.obj if self.source == "sheet" else com_get(self.obj, "Reference", self.obj)

    def snap(self, x: float, y: float) -> tuple[float, float]:
        """The keypoint nearest to (x, y), or that point where there is none."""
        return min(self.keypoints, key=lambda p: math.dist(p, (x, y)), default=(x, y))

    @property
    def identity(self) -> tuple[str, str, int]:
        """What makes two hits the same drawing element."""
        return (self.source, self.collection, self.index)

    def describe(self) -> dict[str, Any]:
        """A JSON-safe summary, for reporting what a dimension attached to."""
        info: dict[str, Any] = {
            "kind": self.kind,
            "source": self.source,
            "index": self.index - 1,  # COM is 1-indexed; tools are 0-indexed
            "distance": round(self.distance, 9),
        }
        if self.center is not None:
            info["center"] = [self.center[0], self.center[1]]
        if self.radius is not None:
            info["radius"] = self.radius
        return info


def _point(obj: Any, member: str) -> tuple[float, float] | None:
    """Call a pure-[out] accessor such as GetStartPoint and return (x, y)."""
    try:
        value = getattr(obj, member)()
    except Exception:
        return None
    try:
        return (float(value[0]), float(value[1]))
    except Exception:
        return None


def _distance_to_segment(
    px: float, py: float, a: tuple[float, float], b: tuple[float, float]
) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    span = dx * dx + dy * dy
    if span == 0.0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / span))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _keypoint_distance(obj: Any, px: float, py: float, to_sheet: Mapper) -> float | None:
    """Fall back to the element's own keypoints for shapes we cannot solve.

    Every 2D element exposes ``KeyPointCount`` and ``GetKeyPoint(Index)``, so
    a spline or an ellipse still gets a usable, if coarser, distance.
    """
    count = com_get(obj, "KeyPointCount", 0) or 0
    best: float | None = None
    for index in range(int(count)):
        try:
            keypoint = obj.GetKeyPoint(index)
            point = to_sheet(float(keypoint[0]), float(keypoint[1]))
        except Exception:
            continue
        gap = math.hypot(px - point[0], py - point[1])
        if best is None or gap < best:
            best = gap
    return best


def _curve_keypoints(
    obj: Any, kind: str, centre: tuple[float, float], radius: float, to_sheet: Mapper
) -> tuple[tuple[float, float], ...]:
    x, y = centre
    if kind == "circle":
        return (centre, (x - radius, y), (x + radius, y), (x, y - radius), (x, y + radius))
    ends = (_point(obj, "GetStartPoint"), _point(obj, "GetEndPoint"))
    return (centre, *(to_sheet(*end) for end in ends if end is not None))


def _measure(
    obj: Any,
    kind: str,
    px: float,
    py: float,
    to_sheet: Mapper,
    source: str,
    collection: str = "",
    index: int = 0,
) -> Hit | None:
    """Distance from (px, py) to one element, in sheet coordinates."""
    tag: dict[str, Any] = {"collection": collection, "index": index}
    if kind == "line":
        start = _point(obj, "GetStartPoint")
        end = _point(obj, "GetEndPoint")
        if start is None or end is None:
            return None
        ends = (to_sheet(*start), to_sheet(*end))
        gap = _distance_to_segment(px, py, *ends)
        return Hit(obj=obj, kind=kind, distance=gap, source=source, keypoints=ends, **tag)

    if kind in ("circle", "arc"):
        centre = _point(obj, "GetCenterPoint")
        radius = com_get(obj, "Radius")
        if centre is None or radius is None:
            return None
        sheet_centre = to_sheet(*centre)
        # The radius is that of the model: on the sheet it has the view's scale.
        drawn = math.dist(sheet_centre, to_sheet(centre[0] + float(radius), centre[1]))
        # A click lands on the ring or on the middle, whichever is nearer.
        off = math.hypot(px - sheet_centre[0], py - sheet_centre[1])
        gap = min(abs(off - drawn), off)
        return Hit(
            obj=obj,
            kind=kind,
            distance=gap,
            source=source,
            center=sheet_centre,
            radius=float(radius),
            keypoints=_curve_keypoints(obj, kind, sheet_centre, drawn, to_sheet),
            **tag,
        )

    keypoint_gap = _keypoint_distance(obj, px, py, to_sheet)
    if keypoint_gap is None:
        return None
    return Hit(obj=obj, kind=kind, distance=keypoint_gap, source=source, **tag)


def _identity(x: float, y: float) -> tuple[float, float]:
    return (x, y)


def view_mapper(view: Any) -> Mapper:
    """A view-to-sheet converter, falling back to the view origin.

    A view is placed and scaled, never bent, so three points say where every
    other one goes: asking Solid Edge for each point of a drawing of 94 parts
    took 14 seconds.
    """
    try:
        x0, y0 = (float(v) for v in view.ViewToSheet(0.0, 0.0)[:2])
        x1, y1 = (float(v) for v in view.ViewToSheet(1.0, 0.0)[:2])
        x2, y2 = (float(v) for v in view.ViewToSheet(0.0, 1.0)[:2])
    except Exception:
        origin = _point(view, "GetOrigin") or (0.0, 0.0)
        return lambda x, y: (origin[0] + x, origin[1] + y)
    return lambda x, y: (
        x0 + (x1 - x0) * x + (x2 - x0) * y,
        y0 + (y1 - y0) * x + (y2 - y0) * y,
    )


def outermost_points(view: Any) -> list[tuple[Any, tuple[float, float]]] | None:
    """What to dimension at the far left, right, bottom and top of a view, or None.

    ``Range`` of a drawn element is exact, unlike that of the view, which has a
    margin and may hold more than is drawn. Of several elements equally far out
    the one nearest the lower left is taken: the overall dimensions stand below
    and to the left of the view. None when a far side is a free curve, which
    has no point there to measure from.
    """
    # Each: how far out, how far from the lower left, the element and its kind.
    best: list[tuple[float, float, Any, str] | None] = [None] * 4
    for name, kind in _VIEW_COLLECTIONS.items():
        collection = com_get(view, name)
        for at in range(1, int(com_get(collection, "Count", 0) or 0) + 1):
            element = collection.Item(at)
            try:
                x1, y1, x2, y2 = (float(v) for v in element.Range())
            except Exception:
                continue
            for side, (out, across) in enumerate(((-x1, y1), (x2, y1), (-y1, x1), (y2, x1))):
                now = best[side]
                if (
                    now is None
                    or out > now[0] + _SAME
                    or (out > now[0] - _SAME and across < now[1])
                ):
                    best[side] = (out, across, element, kind)
    to_sheet = view_mapper(view)
    found = []
    for side, winner in enumerate(best):
        if winner is None:
            return None
        out, _, element, kind = winner
        hit = _measure(element, kind, 0.0, 0.0, lambda x, y: (x, y), "view")
        if hit is None:
            return None
        points = list(hit.keypoints)
        if hit.center and hit.radius:  # an arc's own keypoints leave out where it bulges
            (x, y), r = hit.center, hit.radius
            points += [(x - r, y), (x + r, y), (x, y - r), (x, y + r)]
        axis, sign = side // 2, 1 if side % 2 else -1
        there = [p for p in points if abs(sign * p[axis] - out) < _SAME]
        if not there:
            return None
        found.append((hit.target, to_sheet(*min(there, key=lambda p: p[1 - axis]))))
    return found


#: A point this far outside a view cannot be meant for something in it.
_REACH = 0.02
#: Two places closer than this are the same place.
_SAME = 1e-6


def _out_of_reach(view: Any, near: tuple[float, float] | None) -> bool:
    if near is None:
        return False
    try:
        x1, y1, x2, y2 = (float(v) for v in view.Range())
    except Exception:
        return False
    return not (x1 - _REACH <= near[0] <= x2 + _REACH and y1 - _REACH <= near[1] <= y2 + _REACH)


def _sources(
    sheet: Any, near: tuple[float, float] | None = None
) -> Iterator[tuple[Any, str, Mapper, str, str]]:
    """Yield (collection, kind, to_sheet, source, name) for the sheet, or for what is near."""
    for name, kind in _SHEET_COLLECTIONS.items():
        collection = com_get(sheet, name)
        if collection is not None:
            yield collection, kind, _identity, "sheet", name

    views = com_get(sheet, "DrawingViews")
    count = int(com_get(views, "Count", 0) or 0)
    for index in range(1, count + 1):
        try:
            view = views.Item(index)
        except Exception:
            continue
        if _out_of_reach(view, near):
            continue
        convert = view_mapper(view)
        label = f"view {index - 1}"
        for name, kind in _VIEW_COLLECTIONS.items():
            collection = com_get(view, name)
            if collection is not None:
                yield collection, kind, convert, label, name


def nearest_element(
    sheet: Any,
    x: float,
    y: float,
    kinds: tuple[str, ...] | None = None,
    tolerance: float | None = None,
) -> Hit | None:
    """The draft element closest to (x, y) in sheet coordinates.

    Args:
        sheet: The active draft Sheet.
        x: Query point X, in meters of sheet space.
        y: Query point Y, in meters of sheet space.
        kinds: Restrict to these kinds ('line', 'circle', 'arc', 'curve',
            'point'). None accepts any.
        tolerance: Reject anything further away than this, in meters. None
            accepts the nearest element however far it is, which is what a
            caller naming an approximate position usually wants.

    Returns:
        The closest Hit, or None when the sheet holds nothing eligible.
    """
    best: Hit | None = None
    scanned = 0
    for collection, kind, to_sheet, source, name in _sources(sheet, (x, y)):
        if kinds is not None and kind not in kinds:
            continue
        count = int(com_get(collection, "Count", 0) or 0)
        for index in range(1, count + 1):
            if scanned >= _SCAN_LIMIT:
                break
            scanned += 1
            try:
                obj = collection.Item(index)
            except Exception:
                continue
            hit = _measure(obj, kind, x, y, to_sheet, source, collection=name, index=index)
            if hit is None:
                continue
            if best is None or hit.distance < best.distance:
                best = hit
    if best is None:
        return None
    if tolerance is not None and best.distance > tolerance:
        return None
    return best


def no_element_error(x: float, y: float, what: str) -> dict[str, Any]:
    """The error to return when nothing on the sheet can carry a dimension."""
    return {
        "error": (
            f"No {what} found near ({x}, {y}) on the active sheet. Solid Edge "
            f"dimensions attach to a drawing element, so the sheet needs "
            f"geometry there: draft 2D geometry, or a drawing view of a model."
        ),
        "point": [x, y],
    }


def element_count(sheet: Any) -> int:
    """How many elements a locate would consider. Used in error messages."""
    total = 0
    with contextlib.suppress(Exception):
        for collection, _kind, _to_sheet, _source, _name in _sources(sheet):
            total += int(com_get(collection, "Count", 0) or 0)
    return total
