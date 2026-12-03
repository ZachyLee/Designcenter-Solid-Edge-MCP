"""Planning for ``draw_profile``: a whole connected outline in one call.

Pure geometry, no COM. A path is a start point and an ordered list of
segments, each continuing from where the previous one ended:

* ``{"to": [x, y]}`` -- a straight line;
* ``{"to": [x, y], "through": [x, y]}`` -- an arc passing through a point;
* ``{"to": [x, y], "center": [x, y], "ccw": true}`` -- an arc about a centre,
  counter-clockwise unless ``ccw`` is false.

The plan is a list of line and three-point-arc primitives whose end points
coincide exactly, so Solid Edge sees one connected chain, plus the signed area
of the loop. The signed area matters for cutouts: a cutout built from a
clockwise loop has been seen to remove everything *outside* the profile
(Solid Edge 2026), so closed loops are turned counter-clockwise by default.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

Point = tuple[float, float]

#: End points closer than this (metres) are treated as the same point.
COINCIDENT_TOLERANCE = 1e-7


class ProfileError(ValueError):
    """The path description cannot be drawn; the message says which part."""


@dataclass(frozen=True)
class Primitive:
    """One element to draw: a line, or an arc through ``along``."""

    kind: str  # "line" | "arc"
    start: Point
    end: Point
    along: Point | None = None


def _point(value: Any, what: str, scale: float) -> Point:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in value)
        or not all(math.isfinite(v) for v in value)
    ):
        raise ProfileError(f"{what} must be [x, y] with two finite numbers, got {value!r}")
    return (float(value[0]) * scale, float(value[1]) * scale)


def _distance(a: Point, b: Point) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _arc_about_centre(start: Point, end: Point, centre: Point, ccw: bool, what: str) -> Point:
    """Return a point halfway along the arc from start to end about centre."""
    r0 = _distance(centre, start)
    r1 = _distance(centre, end)
    if r0 <= COINCIDENT_TOLERANCE:
        raise ProfileError(f"{what}: the centre coincides with the arc's start point")
    if abs(r0 - r1) > max(COINCIDENT_TOLERANCE, 1e-6 * r0):
        raise ProfileError(
            f"{what}: start and end are not the same distance from the centre "
            f"({r0 * 1000:.6f} mm and {r1 * 1000:.6f} mm)"
        )
    a0 = math.atan2(start[1] - centre[1], start[0] - centre[0])
    a1 = math.atan2(end[1] - centre[1], end[0] - centre[0])
    sweep = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
    if abs(sweep) < 1e-12:
        raise ProfileError(f"{what}: start and end coincide; a full circle is not a path segment")
    mid = a0 + sweep / 2
    return (centre[0] + r0 * math.cos(mid), centre[1] + r0 * math.sin(mid))


def _check_through(start: Point, along: Point, end: Point, what: str) -> None:
    chord = _distance(start, end)
    if _distance(start, along) <= COINCIDENT_TOLERANCE or (
        _distance(along, end) <= COINCIDENT_TOLERANCE
    ):
        raise ProfileError(f"{what}: 'through' coincides with an end of the arc")
    cross = (along[0] - start[0]) * (end[1] - start[1]) - (along[1] - start[1]) * (
        end[0] - start[0]
    )
    if abs(cross) <= 1e-9 * max(chord, COINCIDENT_TOLERANCE) ** 2:
        raise ProfileError(f"{what}: start, 'through' and 'to' lie on one straight line")


def plan_profile(
    start: Any,
    segments: Any,
    *,
    closed: bool = True,
    scale: float = 1.0,
) -> list[Primitive]:
    """Validate the whole path and return the primitives to draw, in order.

    Nothing is drawn if any segment is invalid: the error names the segment.
    ``scale`` converts the caller's units to metres (0.001 for millimetres).
    """
    current = _point(start, "start", scale)
    first = current
    if not isinstance(segments, (list, tuple)) or not segments:
        raise ProfileError("segments must be a non-empty list")

    plan: list[Primitive] = []
    for number, segment in enumerate(segments, start=1):
        what = f"segment {number}"
        if not isinstance(segment, dict) or "to" not in segment:
            raise ProfileError(f"{what} must be an object with a 'to' point, got {segment!r}")
        unknown = set(segment) - {"to", "through", "center", "centre", "ccw"}
        if unknown:
            raise ProfileError(f"{what}: unknown key(s) {sorted(unknown)}")
        end = _point(segment["to"], f"{what} 'to'", scale)
        centre_value = segment.get("center", segment.get("centre"))
        if "through" in segment and centre_value is not None:
            raise ProfileError(f"{what}: give 'through' or 'center', not both")
        if _distance(current, end) <= COINCIDENT_TOLERANCE:
            raise ProfileError(f"{what}: 'to' is the point the segment starts from")

        if "through" in segment:
            along = _point(segment["through"], f"{what} 'through'", scale)
            _check_through(current, along, end, what)
            plan.append(Primitive("arc", current, end, along))
        elif centre_value is not None:
            centre = _point(centre_value, f"{what} 'center'", scale)
            ccw = segment.get("ccw", True)
            if not isinstance(ccw, bool):
                raise ProfileError(f"{what}: 'ccw' must be true or false")
            along = _arc_about_centre(current, end, centre, ccw, what)
            plan.append(Primitive("arc", current, end, along))
        else:
            if "ccw" in segment:
                raise ProfileError(f"{what}: 'ccw' only applies to an arc given by 'center'")
            plan.append(Primitive("line", current, end))
        current = end

    if closed:
        gap = _distance(current, first)
        if gap <= COINCIDENT_TOLERANCE:
            last = plan[-1]
            plan[-1] = Primitive(last.kind, last.start, first, last.along)
        else:
            plan.append(Primitive("line", current, first))
        if len(plan) == 2 and all(p.kind == "line" for p in plan):
            raise ProfileError("a closed profile of two straight lines encloses no area")
    return plan


def _arc_sweep(arc: Primitive) -> tuple[float, float]:
    """Return (radius, signed sweep angle) of a three-point arc; ccw is positive."""
    (x1, y1), (x2, y2), (x3, y3) = arc.start, arc.along or arc.end, arc.end
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    ux = (
        (x1**2 + y1**2) * (y2 - y3) + (x2**2 + y2**2) * (y3 - y1) + (x3**2 + y3**2) * (y1 - y2)
    ) / d
    uy = (
        (x1**2 + y1**2) * (x3 - x2) + (x2**2 + y2**2) * (x1 - x3) + (x3**2 + y3**2) * (x2 - x1)
    ) / d
    radius = math.hypot(x1 - ux, y1 - uy)
    a0 = math.atan2(y1 - uy, x1 - ux)
    a1 = math.atan2(y3 - uy, x3 - ux)
    turns_left = (x2 - x1) * (y3 - y2) - (y2 - y1) * (x3 - x2) > 0
    sweep = (a1 - a0) % (2 * math.pi) if turns_left else -((a0 - a1) % (2 * math.pi))
    return radius, sweep


def signed_area(plan: list[Primitive]) -> float:
    """Signed area enclosed by a closed plan, in square metres; ccw is positive."""
    area = 0.0
    for prim in plan:
        (x1, y1), (x2, y2) = prim.start, prim.end
        area += 0.5 * (x1 * y2 - x2 * y1)
        if prim.kind == "arc":
            radius, sweep = _arc_sweep(prim)
            area += 0.5 * radius * radius * (sweep - math.sin(sweep))
    return area


def reverse(plan: list[Primitive]) -> list[Primitive]:
    """The same outline traversed the other way round."""
    return [Primitive(p.kind, p.end, p.start, p.along) for p in reversed(plan)]
