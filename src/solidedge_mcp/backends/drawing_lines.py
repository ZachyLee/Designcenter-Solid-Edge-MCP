"""Turn the loose lines of a 2D drawing into views of a part, ready to sketch.

Pure geometry: nothing here talks to Solid Edge (``export/_read_drawing.py`` does the reading).
All lengths are MILLIMETRES, unlike the rest of the backends: the replies built from this name
their unit (``views_mm``), so nothing converts them again.

An imported DWG or DXF is one sheet of lines: part, dimension lines, border and title block
together. What tells them apart, in this order: the names of layer and line type, a frame of
straight lines round other things or round texts, and whether the lines of a layer meet end to end,
as the outline of a part does and dimension lines do not.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

Point = tuple[float, float]
Box = tuple[float, float, float, float]

#: Ends this close are the same point.
SNAP = 0.02
#: Views line up when their edges agree this well, as a share of the size of the view.
_IN_LINE = 0.005
#: A drawing lists dots, arrow heads and point marks as circles: smaller than this is no hole.
DOT = 0.1
#: Most characters of notes in a reply.
_NOTES = 1200

CENTRE = re.compile(r"cent(er|re)|chain|phantom|dash.?dot", re.I)
HIDDEN = re.compile(r"hidden|dash|verdeckt", re.I)
_ANNOTATION = re.compile(
    r"dim|text|anno|note|title|border|frame|table|hatch|symbol|defpoint|balloon|format|leader", re.I
)
_ANGLE = re.compile(r"\b(third|3rd|first|1st)[\s-]*angle", re.I)

#: A round size in a note: R5, 2X Ø30, 12 DIA.
_ROUND_NOTE = re.compile(
    r"\bR\s?(?P<r>\d*\.?\d+)|(?:[Ø⌀ø]|%%c|\bDIA\.?)\s?(?P<a>\d*\.?\d+)|(?P<b>\d*\.?\d+)\s?DIA\b",
    re.I,
)
_ROUND = ("radius", "diameter")
#: Most sizes named along one axis in a reply.
_MOST_SIZES = 15

#: View name -> the part's axes to the right and up on paper, and which way each runs.
AXES: dict[str, tuple[str, str, int, int]] = {
    "front": ("x", "z", 1, 1),
    "back": ("x", "z", -1, 1),
    "right": ("y", "z", 1, 1),
    "left": ("y", "z", -1, 1),
    "top": ("x", "y", 1, 1),
    "bottom": ("x", "y", 1, -1),
}


class Curve(NamedTuple):
    """A line, an arc (``centre`` set) or a full circle (``p == q``, sweep of a full turn)."""

    p: Point
    q: Point
    #: With it the curve is round.
    centre: Point | None = None
    radius: float = 0.0
    #: Radians, plus is counterclockwise from p to q.
    sweep: float = 0.0
    hidden: bool = False
    layer: str = ""
    line_type: str = ""
    #: Whatever else tells one kind of line from another: colour and width.
    look: Any = None
    #: Curves of one block (one view of a DWG that Solid Edge wrote) belong together.
    block: str = ""

    @property
    def round(self) -> bool:
        return self.centre is not None and abs(self.sweep) > 2 * math.pi - 1e-6


class Dimension(NamedTuple):
    #: linear, radius, diameter, angle or other. Lengths in mm, an angle in degrees.
    kind: str
    value: float
    #: The points Solid Edge keeps for it: for a linear one two on each extension line, then one
    #: on the dimension line.
    points: tuple[Point, ...] = ()
    text: str = ""


class View(NamedTuple):
    name: str
    curves: list[Curve]
    box: Box
    #: Why it has this name, or why it has none.
    how: str = ""


def circle(centre: Point, radius: float, **more: Any) -> Curve:
    at = (centre[0] + radius, centre[1])
    return Curve(at, at, centre, radius, 2 * math.pi, **more)


def arc(centre: Point, p: Point, q: Point, sweep: float, **more: Any) -> Curve:
    return Curve(p, q, centre, math.dist(centre, p), sweep, **more)


def at(curve: Curve, share: float) -> Point:
    """The point at ``share`` (0 to 1) of the way from p to q."""
    if curve.centre is None:
        (x, y), (u, v) = curve.p, curve.q
        return x + (u - x) * share, y + (v - y) * share
    cx, cy = curve.centre
    angle = math.atan2(curve.p[1] - cy, curve.p[0] - cx) + curve.sweep * share
    return cx + curve.radius * math.cos(angle), cy + curve.radius * math.sin(angle)


def length(curve: Curve) -> float:
    return abs(curve.sweep) * curve.radius if curve.centre else math.dist(curve.p, curve.q)


def move(curve: Curve, to: Any, flips: bool = False, scale: float = 1.0) -> Curve:
    """``curve`` with every point through ``to``; ``flips`` when that mirrors it."""
    return curve._replace(
        p=to(curve.p),
        q=to(curve.q),
        centre=to(curve.centre) if curve.centre else None,
        radius=curve.radius * scale,
        sweep=-curve.sweep if flips else curve.sweep,
    )


def box_of(curves: Iterable[Curve]) -> Box:
    points = [
        p for c in curves for p in ([at(c, k / 16) for k in range(17)] if c.centre else (c.p, c.q))
    ]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _size(box: Box) -> float:
    return max(box[2] - box[0], box[3] - box[1])


def _inside(inner: Box, outer: Box, slack: float = SNAP) -> bool:
    return (
        inner[0] >= outer[0] - slack
        and inner[1] >= outer[1] - slack
        and inner[2] <= outer[2] + slack
        and inner[3] <= outer[3] + slack
    )


def _overlap(a: Box, b: Box) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > SNAP and min(a[3], b[3]) - max(a[1], b[1]) > SNAP


def distance(point: Point, curve: Curve) -> float:
    """From a point to the nearest point of a curve."""
    if curve.centre is None:
        (x, y), (u, v) = curve.p, curve.q
        along = (u - x) ** 2 + (v - y) ** 2
        t = 0.0 if along < 1e-12 else ((point[0] - x) * (u - x) + (point[1] - y) * (v - y)) / along
        t = max(0.0, min(1.0, t))
        return math.hypot(point[0] - x - t * (u - x), point[1] - y - t * (v - y))
    cx, cy = curve.centre
    if curve.round or _turn_to(curve, point) is not None:
        return abs(math.hypot(point[0] - cx, point[1] - cy) - curve.radius)
    return min(math.dist(point, curve.p), math.dist(point, curve.q))


def _turn_to(curve: Curve, point: Point) -> float | None:
    """How far along an arc (0 to 1) a point stands, or None beside its sweep."""
    cx, cy = curve.centre or (0.0, 0.0)
    start = math.atan2(curve.p[1] - cy, curve.p[0] - cx)
    turn = math.atan2(point[1] - cy, point[0] - cx) - start
    turn = (turn if curve.sweep > 0 else -turn) % (2 * math.pi)
    return turn / abs(curve.sweep) if turn <= abs(curve.sweep) else None


# ---------------------------------------------------------------------------
# Which lines are the part, and which view are they in?
# ---------------------------------------------------------------------------


def _clusters(curves: Sequence[Curve]) -> list[list[int]]:
    """Curves that touch each other, or share a block, as lists of indexes."""
    parent = list(range(len(curves)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    boxes = [box_of([c]) for c in curves]
    order = sorted(range(len(curves)), key=lambda i: boxes[i][0])
    first_in_block: dict[str, int] = {}
    for at_, i in enumerate(order):
        a, box = curves[i], boxes[i]
        if a.block:
            parent[root(i)] = root(first_in_block.setdefault(a.block, i))
        for j in order[at_ + 1 :]:
            other = boxes[j]
            if other[0] > box[2] + SNAP:
                break
            if other[1] > box[3] + SNAP or other[3] < box[1] - SNAP or root(i) == root(j):
                continue
            if _touch(a, curves[j]):
                parent[root(i)] = root(j)
    found: dict[int, list[int]] = defaultdict(list)
    for i in range(len(curves)):
        found[root(i)].append(i)
    return list(found.values())


def _touch(a: Curve, b: Curve) -> bool:
    return any(distance(p, b) <= SNAP for p in (a.p, a.q)) or any(
        distance(p, a) <= SNAP for p in (b.p, b.q)
    )


def _frames(
    curves: list[Curve], texts: Sequence[Point], dimensions: Sequence[Dimension]
) -> set[int]:
    """Borders, title blocks and tables: upright and level lines round everything, or full of texts.

    A plate with windows is upright and level lines round other ones too. It is told from a border
    by what is written inside, and from a table by how little that is.
    """
    kinds: dict[Any, list[int]] = defaultdict(list)
    for i, c in enumerate(curves):
        kinds[(c.layer, c.look, c.block)].append(i)
    notes = [*texts, *(d.points[0] for d in dimensions if d.points)]
    boxes = [box_of([c]) for c in curves]
    frames: set[int] = set()
    for own in kinds.values():
        for cluster in _clusters([curves[i] for i in own]):
            chosen = [own[i] for i in cluster]
            slanted = sum(
                bool(curves[i].centre)
                or min(boxes[i][2] - boxes[i][0], boxes[i][3] - boxes[i][1]) > 5 * SNAP
                for i in chosen
            )
            if slanted > 0.1 * len(chosen):
                continue
            box = box_of([curves[i] for i in chosen])

            def held(points: Iterable[Point], box: Box = box) -> int:
                return sum(_inside((x, y, x, y), box) for x, y in points)

            inside = sum(_inside(b, box) for b in boxes)
            border = inside >= 0.9 * len(curves) and inside > len(chosen) and held(notes) >= 3
            words = held(texts)
            if border or (words >= 3 and words >= 0.4 * len(chosen)):
                frames.update(chosen)
    return frames


def _meeting(curves: Sequence[Curve], others: Sequence[Curve]) -> float:
    """The share of ends of ``curves`` that lie on another curve of ``others``."""
    ends = [(c, p) for c in curves if not c.round for p in (c.p, c.q)]
    if not ends:
        return 0.0
    boxed = [(o, box_of([o])) for o in others]
    hits = 0
    for c, (x, y) in ends:
        hits += any(
            o is not c
            and b[0] - SNAP <= x <= b[2] + SNAP
            and b[1] - SNAP <= y <= b[3] + SNAP
            and distance((x, y), o) <= SNAP
            for o, b in boxed
        )
    return hits / len(ends)


def projection_symbol(curves: Sequence[Curve]) -> tuple[str | None, set[int]]:
    """First or third angle from the cone symbol of the title block, and the lines it is made of.

    The two circles are the cone seen on its small end. In third angle they stand beside that end,
    in first angle beside the large one.
    """
    if not curves:
        return None, set()
    rounds = [(i, c) for i, c in enumerate(curves) if c.round and c.radius >= DOT]
    whole = _size(box_of(curves))
    for i, a in rounds:
        for j, b in rounds:
            if b.radius <= a.radius or math.dist(a.centre or a.p, b.centre or b.p) > SNAP:
                continue
            if b.radius > 0.05 * whole:
                continue  # the steps of a turned part look just like it, only larger
            cx, cy = b.centre or b.p
            near = [
                (k, c)
                for k, c in enumerate(curves)
                if c.centre is None and all(math.dist(p, (cx, cy)) < 9 * b.radius for p in c[:2])
            ]
            if not 4 <= sum(1 for _, c in near if not CENTRE.search(c.line_type)) <= 6:
                continue
            # The two ends of the cone: upright lines, middle on the axis, sized as the circles.
            ends = [
                (k, c, half)
                for k, c in near
                for half in (a.radius, b.radius)
                if abs(c.p[0] - c.q[0]) <= SNAP
                and abs((c.p[1] + c.q[1]) / 2 - cy) <= SNAP
                and abs(length(c) / 2 - half) <= 0.02 * b.radius
                and abs(c.p[0] - cx) > b.radius
            ]
            small = [c for _, c, half in ends if half == a.radius]
            large = [c for _, c, half in ends if half == b.radius]
            if len(small) == 1 and len(large) == 1:
                beside = abs(small[0].p[0] - cx) < abs(large[0].p[0] - cx)
                return ("third" if beside else "first"), {i, j, *(k for k, _ in near)}
    return None, set()


def _feet(dimension: Dimension) -> tuple[list[Point], list[Point]]:
    """Where a linear dimension stands on the part, and where its extension lines start."""
    feet: list[Point] = []
    starts: list[Point] = []
    if dimension.kind == "linear" and len(dimension.points) > 4:
        line = dimension.points[4]
        for a, b in (dimension.points[:2], dimension.points[2:4]):
            if math.dist(a, b) > SNAP:
                along = [
                    (p[0] - line[0]) * (a[0] - b[0]) + (p[1] - line[1]) * (a[1] - b[1])
                    for p in (a, b)
                ]
                foot, start = (a, b) if abs(along[0]) > abs(along[1]) else (b, a)
                feet.append(foot)
                starts.append(start)
    return feet, starts


def _is_dimension_lines(group: Sequence[Curve], dimensions: Sequence[Dimension]) -> bool:
    """Do these curves start where extension lines start, beside the part, and not at its feet?"""
    ends = [p for c in group if not c.round for p in (c.p, c.q)]

    def touched(points: Iterable[Point]) -> int:
        return sum(any(math.dist(p, e) <= SNAP for e in ends) for p in points)

    pairs = [_feet(d) for d in dimensions]
    starts = touched(p for _, starts in pairs for p in starts)
    return starts > touched(p for feet, _ in pairs for p in feet)


def _fill(curves: Sequence[Curve]) -> float:
    """The share of its box that the closed outlines of a cluster take up."""
    box = box_of(curves)
    room = (box[2] - box[0]) * (box[3] - box[1])
    if room <= SNAP:
        return 0.0
    rounds = sum(math.pi * c.radius**2 for c in curves if c.round)
    return (sum(abs(_area(o)) for o in closed_outlines(curves)[0]) + rounds) / room


def sort_out(
    curves: Sequence[Curve],
    texts: Sequence[tuple[str, Point]] = (),
    dimensions: Sequence[Dimension] = (),
) -> tuple[list[list[Curve]], str | None, dict[str, int], str | None]:
    """The lines of each view, the projection angle, what was left out, and a warning."""
    left = Counter[str]()
    angle, symbol = projection_symbol(curves)
    for text, _ in texts:
        if angle is None and (said := _ANGLE.search(text)):
            angle = "third" if said[1].lower() in ("third", "3rd") else "first"
    kept: list[Curve] = []
    # Construction lines drawn several times over meet their own copies, as a part's lines meet.
    seen: set[Any] = set()
    for i, c in enumerate(curves):
        copy = (c.layer, c.look, c.line_type, c.hidden, *_place(c))
        if copy in seen and i not in symbol:
            left["copies of a line"] += 1
            continue
        seen.add(copy)
        if i in symbol:
            left["projection symbol"] += 1
        elif c.round and c.radius < DOT or not c.round and length(c) < SNAP:
            left["dots"] += 1
        elif CENTRE.search(c.line_type) or CENTRE.search(c.layer):
            left["centre lines"] += 1
        elif _ANNOTATION.search(c.layer):
            left["dimension lines and notes"] += 1
        else:
            hidden = bool(c.hidden or HIDDEN.search(c.line_type) or HIDDEN.search(c.layer))
            kept.append(c._replace(hidden=hidden))

    frames = _frames(kept, [place for _, place in texts], dimensions)
    left["border and title block"] += len(frames)
    kept = [c for i, c in enumerate(kept) if i not in frames]

    kinds: dict[Any, list[Curve]] = defaultdict(list)
    for c in kept:
        if not c.hidden:
            kinds[(c.layer, c.look)].append(c)
    for kind in [k for k, group in kinds.items() if _is_dimension_lines(group, dimensions)]:
        left["dimension lines and notes"] += len(kinds.pop(kind))
    meeting = {kind: _meeting(group, group) for kind, group in kinds.items()}
    part = [c for kind, group in kinds.items() if meeting[kind] >= 0.9 for c in group]
    warning = None
    if not part and kinds:
        best = max(kinds, key=lambda kind: meeting[kind] * len(kinds[kind]))
        part = _without_loose_ends(kinds[best])
        warning = (
            "The lines of the part could not be told apart safely from dimension lines or other "
            "marks: check the views against the drawing before you build."
        )
    seeds = list(part)
    boxes = [box_of([seeds[i] for i in cluster]) for cluster in _clusters(seeds)]
    for kind, group in kinds.items():
        if meeting[kind] >= 0.9:
            continue
        # A layer of its own for a few lines of the part, or for its holes. A circle that reaches
        # out of the views, or a line that ends nowhere, is a construction line.
        inside = [c for c in group if any(_inside(box_of([c]), b) for b in boxes)]
        if all(c.round for c in group):
            if len(inside) == len(group):
                part.extend(group)
        elif not warning and _meeting(group, seeds) >= 0.9:
            part.extend(c for c in group if c in inside or _meeting([c], seeds) == 1.0)
    left["dimension lines and notes"] += sum(map(len, kinds.values())) - len(part)

    views = _views(part)
    largest = max((_size(box_of(v)) for v in views), default=0.0)
    # A view encloses an area. The lines of a dimension meet too, but round next to nothing.
    small = [v for v in views if _size(box_of(v)) < 0.02 * largest or _fill(v) < 0.02]
    left["other marks"] += sum(map(len, small))
    views = [v for v in views if v not in small]
    boxes = [box_of(v) for v in views]
    for c in kept:
        if c.hidden:
            own = next((k for k, b in enumerate(boxes) if _inside(box_of([c]), b)), None)
            if own is None:
                left["hidden lines outside every view"] += 1
            else:
                views[own].append(c)
    # One line on two layers, or a hidden one under a visible one, is one line of the part.
    views = [list({_place(c): c for c in reversed(v)}.values())[::-1] for v in views]
    return views, angle, {k: n for k, n in left.items() if n}, warning


def _place(c: Curve) -> tuple[Any, ...]:
    """The same for two curves drawn over each other, whichever way each runs."""
    middle = at(c, 0.5)
    ends = sorted((round(p[0], 2), round(p[1], 2)) for p in (c.p, c.q)) if not c.round else []
    return (*ends, round(middle[0], 2), round(middle[1], 2), round(c.radius, 2))


def _without_loose_ends(curves: list[Curve]) -> list[Curve]:
    """Only the curves that are part of something closed."""
    while True:
        keep = [c for c in curves if c.round or _meeting([c], curves) == 1.0]
        if len(keep) == len(curves):
            return keep
        curves = keep


def _views(curves: list[Curve]) -> list[list[Curve]]:
    """The curves as views: what touches or overlaps. A solid shows no gaps from any side."""
    groups = [[curves[i] for i in cluster] for cluster in _clusters(curves)]
    boxes = [box_of(g) for g in groups]
    merged = True
    while merged:
        merged = False
        for i in range(len(groups)):
            for j in range(len(groups) - 1, i, -1):
                if _overlap(boxes[i], boxes[j]):
                    groups[i] += groups.pop(j)
                    boxes.pop(j)
                    boxes[i] = box_of(groups[i])
                    merged = True
    return groups


def name_views(groups: list[list[Curve]], angle: str | None) -> tuple[list[View], str]:
    """Name views by how they stand round the front view, and say what the names rest on."""
    boxes = [box_of(g) for g in groups]

    def in_line(a: Box, b: Box, axis: int) -> bool:
        size = a[axis + 2] - a[axis]
        slack = max(SNAP, _IN_LINE * size)
        return abs(a[axis] - b[axis]) <= slack and abs(a[axis + 2] - b[axis + 2]) <= slack

    def beside(i: int) -> dict[int, str]:
        found: dict[int, tuple[str, float]] = {}
        for j, b in enumerate(boxes):
            a = boxes[i]
            if j == i or _overlap(a, b):
                continue
            if in_line(a, b, 0):
                found[j] = ("above", b[1] - a[3]) if b[1] >= a[3] else ("below", a[1] - b[3])
            elif in_line(a, b, 1):
                found[j] = ("right", b[0] - a[2]) if b[0] >= a[2] else ("left", a[0] - b[2])
        # The nearest one on each side: one behind it is a view of another view.
        nearest: dict[str, int] = {}
        for j, (side, gap) in found.items():
            if side not in nearest or gap < found[nearest[side]][1]:
                nearest[side] = j
        return {j: side for side, j in nearest.items()}

    around = [beside(i) for i in range(len(groups))]
    if not groups:
        return [], ""

    def rank(i: int) -> tuple[int, int, float, float]:
        sides = set(around[i].values())
        both = bool(sides & {"above", "below"}) and bool(sides & {"left", "right"})
        # Of two views in line, the lower one in third angle and the upper one in first angle is
        # the front; of two side by side it is the left one.
        up = boxes[i][1] if angle == "first" else -boxes[i][1]
        return (int(both), len(sides), -boxes[i][0], up)

    base = max(range(len(groups)), key=rank)
    third = angle != "first"
    names = {
        "above": "top" if third else "bottom",
        "below": "bottom" if third else "top",
        "right": "right" if third else "left",
        "left": "left" if third else "right",
    }
    told = {
        "third": "Third angle projection, as the drawing says.",
        "first": "First angle projection, as the drawing says.",
    }.get(angle or "")
    if told is None and around[base]:
        told = (
            "The drawing does not say first or third angle. The names assume THIRD angle; in first "
            "angle front and back of the part change places (the mirror image). Say so to the user."
        )
    views = []
    for i, group in enumerate(groups):
        if i == base:
            how = "the view the others line up with" if around[base] else "the only straight view"
            views.append(View("front", group, boxes[i], how))
        elif i in around[base]:
            side = around[base][i]
            where = {"left": "left of", "right": "right of"}.get(side, side)
            views.append(View(names[side], group, boxes[i], f"{where} the front view"))
        else:
            views.append(
                View(
                    "",
                    group,
                    boxes[i],
                    "not in line with the front view: a detail, a section "
                    "or an isometric view. Not named, not safe to build from.",
                )
            )
    return views, told or "One view only: it does not tell the depth of the part."


# ---------------------------------------------------------------------------
# Scale
# ---------------------------------------------------------------------------


def drawn_length(dimension: Dimension) -> float | None:
    """What a linear dimension measures on the sheet: between its two extension lines."""
    if dimension.kind != "linear" or len(dimension.points) < 4:
        return None
    a, b, c, d = dimension.points[:4]
    for start, end in ((a, b), (c, d)):
        along = math.dist(start, end)
        if along > SNAP:
            u = ((end[0] - start[0]) / along, (end[1] - start[1]) / along)
            return abs(u[0] * (c[1] - a[1]) - u[1] * (c[0] - a[0]))
    return None


def _neat(ratio: float) -> float:
    """1.0002 is a rounded dimension; the scale of a drawing is 1, 2, 5, 1/2 or 25.4."""
    whole = round(ratio) if ratio >= 1 else 1 / round(1 / ratio)
    return float(next((n for n in (whole, 25.4, 1 / 25.4) if abs(ratio / n - 1) <= 0.003), ratio))


def true_scale(dimensions: Sequence[Dimension]) -> tuple[float | None, int, int]:
    """(true size / drawn size, how many linear dimensions agree, how many there are)."""
    ratios = [
        d.value / drawn
        for d in dimensions
        if d.value > 0 and (drawn := drawn_length(d) or 0) > SNAP
    ]
    if not ratios:
        return None, 0, 0
    best = max(ratios, key=lambda r: sum(abs(o / r - 1) <= 0.003 for o in ratios))
    agree = [o for o in ratios if abs(o / best - 1) <= 0.003]
    middle = sorted(agree)[len(agree) // 2]
    return _neat(middle), len(agree), len(ratios)


# ---------------------------------------------------------------------------
# Closed outlines
# ---------------------------------------------------------------------------


class _Edge(NamedTuple):
    a: int
    b: int
    curve: Curve


def _graph(curves: Sequence[Curve]) -> tuple[list[Point], list[_Edge]]:
    """Curves cut at every point where another one ends on them or crosses them."""
    nodes: list[Point] = []

    def node(p: Point) -> int:
        for i, n in enumerate(nodes):
            if abs(n[0] - p[0]) <= SNAP and abs(n[1] - p[1]) <= SNAP:
                return i
        nodes.append(p)
        return len(nodes) - 1

    for c in curves:
        node(c.p)
        node(c.q)
    lines = [c for c in curves if c.centre is None]
    for i, a in enumerate(lines):
        for b in lines[i + 1 :]:
            crossing = _cross(a, b)
            if crossing:
                node(crossing)
    edges: dict[Any, _Edge] = {}
    for c in curves:
        on = [(0.0, node(c.p)), (1.0, node(c.q))]
        for i, n in enumerate(nodes):
            if i in (on[0][1], on[1][1]) or distance(n, c) > SNAP:
                continue
            share = _turn_to(c, n) if c.centre else math.dist(c.p, n) / max(length(c), 1e-9)
            if share is not None:
                on.append((share, i))
        on.sort()
        for (s, a_), (t, b_) in zip(on, on[1:], strict=False):
            if a_ == b_:
                continue
            piece = c._replace(p=nodes[a_], q=nodes[b_], sweep=c.sweep * (t - s))
            middle = at(piece, 0.5)
            key = (min(a_, b_), max(a_, b_), round(middle[0], 1), round(middle[1], 1))
            edges.setdefault(key, _Edge(a_, b_, piece))
    return nodes, list(edges.values())


def _cross(a: Curve, b: Curve) -> Point | None:
    (x, y), (u, v), (m, n), (o, w) = a.p, a.q, b.p, b.q
    under = (u - x) * (w - n) - (v - y) * (o - m)
    if abs(under) < 1e-9:
        return None
    s = ((m - x) * (w - n) - (n - y) * (o - m)) / under
    t = ((m - x) * (v - y) - (n - y) * (u - x)) / under
    return (x + s * (u - x), y + s * (v - y)) if 0 < s < 1 and 0 < t < 1 else None


def _back(curve: Curve) -> Curve:
    return curve._replace(p=curve.q, q=curve.p, sweep=-curve.sweep)


def _leaves(curve: Curve) -> tuple[float, float]:
    """The direction in which a curve leaves its start, and which way it bends."""
    if curve.centre is None:
        return math.atan2(curve.q[1] - curve.p[1], curve.q[0] - curve.p[0]) % (2 * math.pi), 0.0
    turn = math.copysign(math.pi / 2, curve.sweep)
    out = math.atan2(curve.p[1] - curve.centre[1], curve.p[0] - curve.centre[0])
    return (out + turn) % (2 * math.pi), math.copysign(1 / curve.radius, curve.sweep)


def _area(loop: Sequence[Curve]) -> float:
    points = [at(c, k / 16) for c in loop for k in range(16 if c.centre else 1)]
    return (
        sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1], strict=True))
        / 2
    )


def closed_outlines(
    curves: Sequence[Curve],
) -> tuple[list[list[Curve]], list[list[Curve]], list[Curve]]:
    """(outer outlines, the closed areas inside them, the curves that close nothing).

    Each outline is in order, counterclockwise, with lines that run on in one direction joined.
    Full circles are left to the caller.
    """
    _, edges = _graph([c for c in curves if not c.round])
    loose: list[Curve] = []
    while True:
        used = Counter(n for e in edges for n in (e.a, e.b))
        open_ = [e for e in edges if used[e.a] == 1 or used[e.b] == 1]
        if not open_:
            break
        loose += [e.curve for e in open_]
        edges = [e for e in edges if e not in open_]

    leaving: dict[int, list[tuple[tuple[float, float], int, bool]]] = defaultdict(list)
    for i, e in enumerate(edges):
        leaving[e.a].append((_leaves(e.curve), i, True))
        leaving[e.b].append((_leaves(_back(e.curve)), i, False))
    for ways in leaving.values():
        # 6.2831 and 0.0001 are one direction: then the bend decides.
        ways.sort(key=lambda w: (round(w[0][0], 4) % round(2 * math.pi, 4), w[0][1]))
    seen: set[tuple[int, bool]] = set()
    outer, inner = [], []
    for i in range(len(edges)):
        for forward in (True, False):
            way, loop = (i, forward), []
            while way not in seen:
                seen.add(way)
                edge = edges[way[0]]
                loop.append(edge.curve if way[1] else _back(edge.curve))
                end = edge.b if way[1] else edge.a
                ways = leaving[end]
                back = next(k for k, w in enumerate(ways) if (w[1], not w[2]) == way)
                _, next_edge, next_forward = ways[back - 1]
                way = (next_edge, next_forward)
            if loop:
                area = _area(loop)
                if area > SNAP:
                    inner.append(_joined(loop))
                elif area < -SNAP:
                    outer.append(_joined([_back(c) for c in reversed(loop)]))
    size = lambda loop: -abs(_area(loop))  # noqa: E731
    return sorted(outer, key=size), sorted(inner, key=size), loose


def _joined(loop: list[Curve]) -> list[Curve]:
    """A loop with neighbours on the same line or the same circle made one."""

    def one(a: Curve, b: Curve) -> Curve | None:
        if a.centre is None and b.centre is None:
            straight = a._replace(q=b.q)
            return straight if distance(a.q, straight) <= SNAP / 2 else None
        if (
            a.centre
            and b.centre
            and math.dist(a.centre, b.centre) <= SNAP
            and abs(a.radius - b.radius) <= SNAP
            and a.sweep * b.sweep > 0
        ):
            return a._replace(q=b.q, sweep=a.sweep + b.sweep)
        return None

    out: list[Curve] = []
    for c in loop:
        whole = one(out[-1], c) if out else None
        if whole:
            out[-1] = whole
        else:
            out.append(c)
    if len(out) > 2 and (whole := one(out[-1], out[0])):
        out = [whole, *out[1:-1]]
    return out


# ---------------------------------------------------------------------------
# What the reply says
# ---------------------------------------------------------------------------


def _n(value: float) -> float:
    return round(value, 3) + 0.0


def _xy(p: Point) -> list[float]:
    return [_n(p[0]), _n(p[1])]


def as_profile(loop: Sequence[Curve]) -> dict[str, Any]:
    """An outline as draw_profile takes it."""
    segments = [
        {"to": _xy(c.q), "through": _xy(at(c, 0.5))} if c.centre else {"to": _xy(c.q)} for c in loop
    ]
    if loop[-1].centre is None:
        segments.pop()  # draw_profile closes with a line by itself
    return {"start": _xy(loop[0].p), "segments": segments}


def in_part_axes(view: View, scale: float, size: dict[str, float]) -> tuple[View, Any]:
    """The view at true size, in the axes of the part with its corner at 0,0,0.

    Also the function that does it to a point of the sheet, for the dimensions.
    """
    x, y, right, up = (*AXES.get(view.name, ("x", "y", 1, 1)),)
    left, bottom = view.box[:2]

    def to(p: Point) -> Point:
        u, v = (p[0] - left) * scale, (p[1] - bottom) * scale
        return (u if right > 0 else size[x] - u, v if up > 0 else size[y] - v)

    curves = [move(c, to, right * up < 0, scale) for c in view.curves]
    return view._replace(curves=curves, box=box_of(curves)), to


def true_views(views: Sequence[View], scale: float) -> list[tuple[View, Any]]:
    """Every view through :func:`in_part_axes`, with the sizes the views give each axis."""
    size = {"x": 0.0, "y": 0.0, "z": 0.0}
    for view in views:
        if view.name:
            a, b = AXES[view.name][:2]
            size[a] = max(size[a], (view.box[2] - view.box[0]) * scale)
            size[b] = max(size[b], (view.box[3] - view.box[1]) * scale)
    return [in_part_axes(view, scale, size) for view in views]


def on_view(p: Point, box: Box) -> bool:
    """Is a point of a dimension on or just beside a view? Extension lines start a little off it."""
    slack = 0.02 * _size(box) + 2
    return _inside((p[0], p[1], p[0], p[1]), box, slack)


def say_dimension(d: Dimension, view: View, to: Any, scale: float) -> str:
    """Such as "x 0 to 112.7 = 112.7"."""
    a, b = AXES.get(view.name, ("right", "up", 1, 1))[:2]
    more = f" {d.text}" if d.text else ""
    if d.kind == "linear" and (drawn := drawn_length(d)):
        p, q = to(d.points[1]), to(d.points[3])
        off = (
            ""
            if abs(drawn * scale - d.value) <= max(0.3, 0.005 * d.value)
            else (f" (but drawn {_n(drawn * scale)})")
        )
        for axis, k in ((a, 0), (b, 1)):
            if abs(abs(p[k] - q[k]) - drawn * scale) <= 0.01 * drawn * scale + SNAP:
                low, high = sorted((p[k], q[k]))
                return f"{axis} {_n(low)} to {_n(high)} = {_n(d.value)}{more}{off}"
        return f"slanted, near {a} {_n(p[0])}, {b} {_n(p[1])} = {_n(d.value)}{more}{off}"
    if d.kind in ("radius", "diameter"):
        radius = d.value / (2 if d.kind == "diameter" else 1)
        fits = [
            c for c in view.curves if c.centre and abs(c.radius - radius) <= 0.005 * radius + 0.05
        ]
        near = [to(p) for p in d.points]
        fits.sort(key=lambda c: min((distance(p, c) for p in near), default=0.0))
        where = (
            f" at {a} {_n(fits[0].centre[0])}, {b} {_n(fits[0].centre[1])}"
            if fits and fits[0].centre
            else " (no such circle or arc found)"
        )
        return f"{d.kind} {_n(d.value)}{where}{more}"
    return f"{d.kind} {_n(d.value)}{more}"


def not_given(
    views: Sequence[tuple[View, Any]],
    dimensions: Sequence[Dimension],
    scale: float,
    texts: Iterable[str] = (),
) -> list[str]:
    """The sizes of the drawn part that no dimension gives, so that were measured from a line.

    Along each axis a linear dimension ties two places together, and what two dimensions share is
    tied to both. So are two places that mirror each other about the middle of the part. A place
    that is not tied to the corner of the part this way has no written size.
    """
    slack = max(0.05, 2 * SNAP * scale)
    places: dict[str, list[float]] = defaultdict(list)
    tied: dict[str, dict[int, int]] = defaultdict(dict)
    drawn: dict[str, set[int]] = defaultdict(set)
    slanted: dict[str, set[int]] = defaultdict(set)

    def node(axis: str, value: float) -> int:
        own = places[axis]
        k = next((i for i, v in enumerate(own) if abs(v - value) <= slack), len(own))
        if k == len(own):
            own.append(value)
            tied[axis][k] = k
        return k

    def root(axis: str, k: int) -> int:
        while tied[axis][k] != k:
            k = tied[axis][k]
        return k

    def tie(axis: str, *values: float) -> None:
        first, *rest = (root(axis, node(axis, v)) for v in values)
        for other in rest:
            tied[axis][root(axis, other)] = root(axis, first)

    given = [d.value / (2 if d.kind == "diameter" else 1) for d in dimensions if d.kind in _ROUND]
    for m in (m for text in texts for m in _ROUND_NOTE.finditer(text)):
        given.append(float(m["r"]) if m["r"] else float(m["a"] or m["b"]) / 2)
    rounds: dict[float, str] = {}
    for number, (view, to) in enumerate(views, 1):
        name = view.name or f"view {number}"
        axes = AXES[view.name][:2] if view.name else (f"{name} right", f"{name} up")
        for k, axis in enumerate(axes):
            node(axis, 0.0)
            drawn[axis].add(node(axis, view.box[k + 2]))
        for c in view.curves:
            if c.centre:
                for k, axis in enumerate(axes):
                    tie(axis, c.centre[k], c.centre[k] - c.radius, c.centre[k] + c.radius)
                    if c.round and not c.hidden:
                        drawn[axis].add(node(axis, c.centre[k]))
                if not c.hidden and c.radius >= DOT:
                    what = "diameter" if c.round else "radius"
                    size = _n(c.radius * (2 if c.round else 1))
                    at_ = f"{axes[0]} {_n(c.centre[0]):g}, {axes[1]} {_n(c.centre[1]):g}"
                    rounds.setdefault(_n(c.radius), f"{what} {size:g} at {at_}")
            elif not c.hidden:
                for k, axis in enumerate(axes):
                    # An edge across the axis has one place on it, a slanted one has two.
                    if abs(c.p[k] - c.q[k]) <= slack:
                        drawn[axis].add(node(axis, c.p[k]))
                    elif abs(c.p[1 - k] - c.q[1 - k]) > slack:
                        slanted[axis] |= {node(axis, c.p[k]), node(axis, c.q[k])}
        for d in dimensions:
            if d.kind != "linear" or not (paper := drawn_length(d)):
                continue
            if sum(on_view(to(p), view.box) for p in d.points) < 2:
                continue
            p, q = to(d.points[1]), to(d.points[3])
            for k, axis in enumerate(axes):
                if abs(abs(p[k] - q[k]) - paper * scale) <= 0.01 * paper * scale + SNAP:
                    # Two dimensions round one middle, as on a turned part, belong together.
                    tie(axis, p[k], q[k], (p[k] + q[k]) / 2)
                    given.append(d.value / 2)
    said: list[str] = []
    ends: list[str] = []
    for axis, own in places.items():
        far = max(own[k] for k in drawn[axis])
        for k in [*drawn[axis], *slanted[axis]]:
            if min(own[k], far - own[k]) <= slack:
                continue  # the outer size itself needs a dimension
            other = next((i for i, v in enumerate(own) if abs(v - (far - own[k])) <= slack), k)
            tied[axis][root(axis, other)] = root(axis, k)
        for found, kind, before in ((said, drawn, set()), (ends, slanted, drawn[axis])):
            seen = {root(axis, node(axis, 0.0)), *(root(axis, k) for k in before)}
            loose: dict[int, float] = {}
            for k in kind[axis]:
                if (group := root(axis, k)) not in seen:
                    loose[group] = min(own[k], loose.get(group, own[k]))
            if loose:
                found.append(f"{axis} from 0 to: {_listed(f'{_n(v):g}' for v in loose.values())}")
    said += [
        text
        for radius, text in sorted(rounds.items())
        if not any(abs(radius - g) <= 0.005 * g + 0.05 for g in given)
    ]
    return [*said, *(f"ends of slanted edges, {text}" for text in ends)]


def _listed(sizes: Iterable[str]) -> str:
    """The sizes in order, cut at a fixed number."""
    all_ = sorted(sizes, key=float)
    more = len(all_) - _MOST_SIZES
    return ", ".join(all_[:_MOST_SIZES]) + (f" and {more} more" if more > 0 else "")


def describe(view: View) -> dict[str, Any]:
    """One view as the reply gives it, at true size in the axes of the part."""
    seen = [c for c in view.curves if not c.hidden]
    outer, inner, loose = closed_outlines(seen)
    a, b = AXES.get(view.name, ("right", "up", 1, 1))[:2]
    said: dict[str, Any] = {
        "view": view.name or "not named",
        "why": view.how,
        "axes": f"[{a}, {b}]",
        "size": [_n(view.box[2] - view.box[0]), _n(view.box[3] - view.box[1])],
        "outline": [as_profile(loop) for loop in outer],
    }
    if len(inner) > len(outer):
        said["areas_inside"] = [as_profile(loop) for loop in inner]
    holes = sorted({(*_xy(c.centre), _n(2 * c.radius)) for c in seen if c.round and c.centre})
    if holes:
        said["circles_x_y_diameter"] = [list(h) for h in holes]
    if loose:
        said["other_lines"] = [_line(c) for c in loose]
    if hidden := [c for c in view.curves if c.hidden]:
        said["hidden_lines"] = [_line(c) for c in hidden]
    return said


def _line(c: Curve) -> list[float] | dict[str, Any]:
    if c.round and c.centre:
        return {"circle": [*_xy(c.centre), _n(2 * c.radius)]}
    if c.centre:
        return {"arc": [*_xy(c.p), *_xy(c.q)], "through": _xy(at(c, 0.5))}
    return [*_xy(c.p), *_xy(c.q)]


def notes_of(texts: Iterable[str]) -> str:
    """The texts of a drawing in one string, each once, cut at a fixed length."""
    lines = dict.fromkeys(" ".join(t.split()) for t in texts)
    said = " | ".join(t for t in lines if len(t) > 2)
    return said if len(said) <= _NOTES else f"{said[:_NOTES]} ... (more: query_sheet text_boxes)"
