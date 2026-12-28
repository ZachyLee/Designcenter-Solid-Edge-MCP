"""Give every closed outline of a sketch its own Profile, as an extrude or a cut needs it.

Solid Edge 2026 builds nothing from one Profile that holds two closed loops of lines or arcs,
whatever flags ``Profile.End`` gets. The same loops, each in its own Profile of one ProfileSet,
build exactly: two islands, or an outline with holes of any shape. Circles alone, or one outline,
work in one Profile and are left as they are.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from .comutil import com_get, late_bound
from .constants import ProfileValidationConstants

Point = tuple[float, float]


def _loops(ends: list[tuple[Point, Point]]) -> list[list[tuple[int, bool]]] | None:
    """Each closed loop as (element, runs backwards) in walking order.

    None when an end does not meet exactly one other.
    """

    def key(p: Point) -> tuple[int, int]:
        return round(p[0] * 1e6), round(p[1] * 1e6)

    at: dict[tuple[int, int], list[tuple[int, bool]]] = defaultdict(list)
    for i, (start, end) in enumerate(ends):
        at[key(start)].append((i, False))
        at[key(end)].append((i, True))
    if any(len(met) != 2 or met[0][0] == met[1][0] for met in at.values()):
        return None
    loops, seen = [], set[int]()
    for first in range(len(ends)):
        if first in seen:
            continue
        loop, step = [], (first, False)
        while step[0] not in seen:
            seen.add(step[0])
            loop.append(step)
            i, backwards = step
            met = at[key(ends[i][0 if backwards else 1])]
            step = met[1] if met[0][0] == i else met[0]
        loops.append(loop)
    return loops


def _elements(profile: Any, kind: str) -> list[Any]:
    items = com_get(profile, kind)
    return [late_bound(items.Item(i)) for i in range(1, int(com_get(items, "Count", 0) or 0) + 1)]


def _redraw(profile: Any, kind: str, element: Any, backwards: bool) -> None:
    """The same line, arc or circle in another profile."""
    if kind == "Circles2d":
        x, y = element.GetCenterPoint()
        profile.Circles2d.AddByCenterRadius(x, y, float(element.Radius))
        return
    start, end = element.GetStartPoint(), element.GetEndPoint()
    ends = (end, start) if backwards else (start, end)
    if kind == "Lines2d":
        profile.Lines2d.AddBy2Points(*ends[0], *ends[1])
        return
    x, y = element.GetCenterPoint()
    radius = float(element.Radius)
    middle = math.atan2(start[1] - y, start[0] - x) + float(element.SweepAngle) / 2
    on = x + radius * math.cos(middle), y + radius * math.sin(middle)
    profile.Arcs2d.AddByStartAlongEnd(*ends[0], *on, *ends[1])


def profile_per_loop(sketch: Any, profile: Any) -> tuple[Any, ...]:
    """The profiles to build ``profile`` from: itself, or one for each of its closed loops.

    The loops beyond the first move out of ``profile`` into new ones. A sketch with dimensions, or
    with anything but lines, arcs and circles, is left alone: moving would lose what drives it.
    """
    made = com_get(com_get(sketch, "Profiles"), "Count")
    if isinstance(made, int) and made > 1:
        # Split by an earlier feature, and used once more.
        return tuple(late_bound(sketch.Profiles.Item(i)) for i in range(1, made + 1))
    count = {
        kind: int(com_get(com_get(profile, kind), "Count", 0) or 0)
        for kind in (
            "Lines2d",
            "Arcs2d",
            "Circles2d",
            "Ellipses2d",
            "BSplineCurves2d",
            "Dimensions",
        )
    }
    open_ones = count["Lines2d"] + count["Arcs2d"]
    if not open_ones or count["Ellipses2d"] or count["BSplineCurves2d"] or count["Dimensions"]:
        return (profile,)
    if count["Circles2d"] == 0 and open_ones < 4:
        return (profile,)  # too few for two loops
    parts = [(k, e) for k in ("Lines2d", "Arcs2d") for e in _elements(profile, k)]
    loops = _loops([(e.GetStartPoint(), e.GetEndPoint()) for _, e in parts])
    if loops is None:
        return (profile,)
    groups = [[(*parts[i], backwards) for i, backwards in loop] for loop in loops]
    groups += [[("Circles2d", e, False)] for e in _elements(profile, "Circles2d")]
    if len(groups) < 2:
        return (profile,)
    profiles = [profile]
    for group in groups[1:]:
        new = late_bound(sketch.Profiles.Add(profile.Plane))
        # In walking order: Solid Edge does not close a loop whose arcs come after all its lines.
        for kind, element, backwards in group:
            _redraw(new, kind, element, backwards)
        profiles.append(new)
    for group in groups[1:]:
        for _, element, _ in group:
            element.Delete()
    for one in profiles:
        one.End(ProfileValidationConstants.igProfileClosed)
    return tuple(profiles)
