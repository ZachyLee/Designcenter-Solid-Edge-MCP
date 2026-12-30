"""The line of a stepped section: straight through the middle of each hole, with square steps.

Points are on the sheet. Worked out for an upright line; a level one is the same with x and y
changed over.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, NamedTuple

from ._sheet_layout import Box, Point

_SAME = 1e-5
#: In how many places between two holes a step is tried.
_TRIES = 80


class Ring(NamedTuple):
    """A hole as the line meets it: its number, its middle and its largest radius."""

    number: int
    x: float
    y: float
    radius: float


def _hits(ring: Ring, a: Point, b: Point) -> bool:
    """Whether the line from a to b (upright or level) goes through a hole but not its middle."""
    upright = abs(a[0] - b[0]) < _SAME
    across, along = (ring.x - a[0], ring.y) if upright else (ring.y - a[1], ring.x)
    low, high = sorted((a[1], b[1]) if upright else (a[0], b[0]))
    if abs(across) >= ring.radius or not low - ring.radius < along < high + ring.radius:
        return False
    whole = low <= along - ring.radius and along + ring.radius <= high
    return not (upright and whole and abs(across) < _SAME)


def stepped(
    rings: Sequence[Ring], numbers: Sequence[int], box: Box, over: float, upright: bool = True
) -> list[Point] | str:
    """The corners of the line through the holes ``numbers``, or why there is no such line.

    ``over`` is how far the line reaches past the view.
    """
    if not upright:
        turned = [Ring(r.number, r.y, r.x, r.radius) for r in rings]
        line = stepped(turned, numbers, (box[1], box[0], box[3], box[2]), over)
        return line if isinstance(line, str) else [(y, x) for x, y in line]
    known = {ring.number: ring for ring in rings}
    unknown = [n for n in numbers if n not in known]
    if unknown:
        return f"This view has no hole {unknown}. Its holes are numbered 1 to {len(rings)}."
    chosen = sorted((known[n] for n in set(numbers)), key=lambda r: r.y)
    line = [(chosen[0].x, box[1] - over)]
    for a, b in zip(chosen, chosen[1:], strict=False):
        if abs(a.x - b.x) < _SAME:
            continue
        low, high = a.y + a.radius, b.y - b.radius
        if low >= high:
            return (
                f"Holes {a.number} and {b.number} stand side by side, so there is no room for the "
                "step between them. Use the other cut direction or leave one of them out."
            )
        best: tuple[float, float] | None = None
        for k in range(1, _TRIES):
            y = low + (high - low) * k / _TRIES
            pieces = [((a.x, a.y), (a.x, y)), ((a.x, y), (b.x, y)), ((b.x, y), (b.x, b.y))]
            # The two chosen holes are cut whole: their own halves are no fault here.
            if any(_hits(r, *p) for r in rings if r not in (a, b) for p in pieces):
                continue
            left, right = sorted((a.x, b.x))
            room = min(
                math.dist((r.x, r.y), (min(max(r.x, left), right), y)) - r.radius for r in rings
            )
            if best is None or room > best[0] + _SAME:
                best = room, y
        if best is None:
            return (
                f"Between holes {a.number} and {b.number} every step of the line cuts badly "
                "through another hole. Take that hole in too, use the other cut direction, or "
                "leave one of the two out."
            )
        line += [(a.x, best[1]), (b.x, best[1])]
    line.append((chosen[-1].x, box[3] + over))
    for a_, b_ in zip(line, line[1:], strict=False):
        for ring in rings:
            if _hits(ring, a_, b_):
                return (
                    f"The line would cut hole {ring.number} beside its middle. Take that hole in "
                    "too, use the other cut direction, or leave out the hole in line with it."
                )
    return line


def show_no_steps(view: Any, line: Sequence[Point], upright: bool) -> int:
    """Hide the edges a step of the line leaves in the section: a drawing does not show them."""
    side = 1 if upright else 0
    steps = {
        a[side] for a, b in zip(line, line[1:], strict=False) if abs(a[side] - b[side]) < _SAME
    }
    hidden = 0
    for i in range(1, int(view.DVLines2d.Count) + 1) if steps else []:
        edge = view.DVLines2d.Item(i)
        a, b = view.ViewToSheet(*edge.GetStartPoint()), view.ViewToSheet(*edge.GetEndPoint())
        if any(abs(a[side] - s) < _SAME and abs(b[side] - s) < _SAME for s in steps):
            edge.ShowHideEdgeOverride = 2  # as the Hide Edges command leaves it (Solid Edge 2026)
            hidden += 1
    return hidden
