"""Compare a part with the views of a drawing: which lines are missing, which are too many.

Pure geometry in MILLIMETRES, as in ``drawing_lines``: ``query/_against_drawing.py`` reads the part.
The part may stand anywhere and be turned any way. The place is found by letting the straight
lines of the drawing vote, not from the outer size: a part with one wrong size still lines up at
everything else, so only the wrong lines are named.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

from .drawing_lines import AXES, Curve, Point, View, at, distance, length

Vector = tuple[float, float, float]
Segment = tuple[Point, Point]

#: How far a line of the part may be from the drawn one.
TOLERANCE = 0.2
#: Most lines named per view.
_NAMED = 14
_AXIS = {"x": 0, "y": 1, "z": 2}
#: From which end of the third axis each view is looked at.
_FROM = {"front": -1, "back": 1, "right": 1, "left": -1, "top": 1, "bottom": -1}


class Edge(NamedTuple):
    #: Along the edge, the last point the first one again when it is closed.
    points: list[Vector]
    #: (centre, axis, radius) of a round edge.
    round: tuple[Vector, Vector, float] | None = None
    #: The outline of a round face as seen from one side, and no edge at all.
    outline: bool = False
    #: Runs smoothly from one face into the other: a drawing may leave it out.
    smooth: bool = False


class RoundFace(NamedTuple):
    #: cylinder, cone or torus
    kind: str
    base: Vector
    axis: Vector
    edges: list[Edge]
    #: Only for a torus: the radius of the circle its section runs on, and of the section.
    ring: float = 0.0
    section: float = 0.0


class Part(NamedTuple):
    edges: list[Edge]
    round_faces: list[RoundFace]
    #: Curved faces whose outline is not worked out (spheres, free form).
    other_faces: int = 0
    #: The body as triangles, to tell which edges are in sight.
    facets: Sequence[tuple[Vector, Vector, Vector]] = ()


class Turn(NamedTuple):
    """Drawing axis k is ``sign[k] * part[axis[k]] + offset[k]``."""

    axis: tuple[int, int, int]
    sign: tuple[int, int, int]
    offset: Vector = (0.0, 0.0, 0.0)

    @property
    def mirrored(self) -> bool:
        swaps = sum(a > b for a, b in itertools.combinations(self.axis, 2))
        turned = -1 if swaps % 2 else 1
        return turned * self.sign[0] * self.sign[1] * self.sign[2] < 0

    def to_drawing(self, p: Vector) -> Vector:
        a, s, o = self.axis, self.sign, self.offset
        return s[0] * p[a[0]] + o[0], s[1] * p[a[1]] + o[1], s[2] * p[a[2]] + o[2]

    def name(self, k: int) -> str:
        """What the part calls drawing axis k."""
        return "xyz"[self.axis[k]]

    def value(self, k: int, drawn: float) -> float:
        """A place on drawing axis k as the part has it."""
        return round((drawn - self.offset[k]) * self.sign[k], 2) + 0.0


def _sub(a: Vector, b: Vector) -> Vector:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _along(p: Vector, *steps: tuple[float, Vector]) -> Vector:
    x, y, z = p
    for much, way in steps:
        x, y, z = x + much * way[0], y + much * way[1], z + much * way[2]
    return x, y, z


def outlines(face: RoundFace, look: int) -> list[Edge]:
    """The lines where a round face turns away from someone looking along part axis ``look``.

    They lie in the plane through the axis of the face, across the look. Where the edges of the
    face cross that plane, its outline starts or ends, whatever shape the face is cut to.
    """
    sight: Vector = tuple(float(k == look) for k in range(3))  # type: ignore[assignment]
    if abs(_dot(face.axis, sight)) > 1e-3:
        return []
    a = face.axis
    side: Vector = (
        a[1] * sight[2] - a[2] * sight[1],
        a[2] * sight[0] - a[0] * sight[2],
        a[0] * sight[1] - a[1] * sight[0],
    )
    found = []
    for way in (1.0, -1.0):
        crossings = []
        for edge in face.edges:
            points = edge.points
            if math.dist(points[0], points[-1]) < 1e-3:
                # The seam can lie in the plane, its two ends a hair to either side of it.
                points = [*points[:-1], points[0]]
            for p, q in itertools.pairwise(points):
                u, v = _dot(_sub(p, face.base), sight), _dot(_sub(q, face.base), sight)
                if (u > 0) == (v > 0):
                    continue
                on = _along(p, (u / (u - v), _sub(q, p)))
                if _dot(_sub(on, face.base), side) * way > 0:
                    crossings.append((_dot(_sub(on, face.base), a), on))
        crossings.sort()
        if face.kind != "torus":
            on_plane = [p for _, p in crossings]
            if len(on_plane) % 2 == 0:
                pairs = zip(on_plane[::2], on_plane[1::2], strict=True)
                found += [Edge([p, q], outline=True) for p, q in pairs]
        elif len(crossings) == 2:
            centre = _along(face.base, (way * face.ring, side))
            turns = [
                math.atan2(_dot(_sub(p, centre), a), _dot(_sub(p, centre), side))
                for _, p in crossings
            ]
            sweep = (turns[1] - turns[0] + math.pi) % (2 * math.pi) - math.pi
            found.append(
                Edge(
                    [
                        _along(
                            centre,
                            (face.section * math.cos(turns[0] + sweep * k / 12), side),
                            (face.section * math.sin(turns[0] + sweep * k / 12), a),
                        )
                        for k in range(13)
                    ],
                    outline=True,
                )
            )
    return found


# ---------------------------------------------------------------------------
# Where does the part stand?
# ---------------------------------------------------------------------------


def _places(values: Iterable[float]) -> list[tuple[float, int]]:
    """The different values with how often each comes, the most frequent first."""
    count = Counter(round(v, 1) for v in values)
    exact = {round(v, 1): v for v in values}
    return [(exact[k], n) for k, n in count.most_common(60)]


def _best_offset(
    drawn: list[tuple[float, int]], part: list[tuple[float, int]]
) -> tuple[float, float]:
    """(votes, offset) that brings most lines of the part onto lines of the drawing."""
    if not drawn or not part:
        return 0.0, 0.0
    votes: Counter[int] = Counter()
    for d, n in drawn:
        for p, m in part:
            votes[round((d - p) * 10)] += min(n, m)
    ends = min(d for d, _ in drawn), max(d for d, _ in drawn)
    middle = sum(ends) / 2 - (min(p for p, _ in part) + max(p for p, _ in part)) / 2
    rough = max(
        votes, key=lambda k: (votes[k] + votes[k - 1] + votes[k + 1], -abs(k / 10 - middle))
    )
    near = [
        (min(n, m), d - p) for d, n in drawn for p, m in part if abs(d - p - rough / 10) <= 0.16
    ]
    weight = sum(n for n, _ in near)
    near.sort(key=lambda one: one[1])
    return float(weight), near[len(near) // 2][1]


def _turns(views: Sequence[View], part: Part) -> list[tuple[float, Turn]]:
    """Every way to turn or mirror the part, with its votes, the best first."""
    drawn: list[list[float]] = [[], [], []]
    for view in views:
        for k, axis in enumerate(AXES[view.name][:2]):
            drawn[_AXIS[axis]] += [p[k] for c in view.curves if not c.round for p in (c.p, c.q)]
            drawn[_AXIS[axis]] += [c.centre[k] for c in view.curves if c.round and c.centre]
    have: list[list[float]] = [[], [], []]
    for edge in part.edges:
        for k in range(3):
            values = [p[k] for p in edge.points]
            have[k] += [min(values), max(values)]
            if edge.round:
                have[k].append(edge.round[0][k])
    want = [_places(v) for v in drawn]
    offsets = {
        (k, a, s): _best_offset(want[k], _places([s * v for v in have[a]]))
        for k in range(3)
        for a in range(3)
        for s in (1, -1)
    }
    found = []
    ways = (1, -1)
    for a, b, c in itertools.permutations(range(3)):
        for order, sign in (((a, b, c), (s, t, u)) for s in ways for t in ways for u in ways):
            three = [offsets[k, order[k], sign[k]] for k in range(3)]
            turn = Turn(order, sign, (three[0][1], three[1][1], three[2][1]))
            found.append((sum(v for v, _ in three), turn))
    found.sort(
        key=lambda one: (-one[0], one[1].mirrored, one[1].axis != (0, 1, 2), -sum(one[1].sign))
    )
    return found


# ---------------------------------------------------------------------------
# Line by line
# ---------------------------------------------------------------------------


def _segments(edges: Iterable[Edge], turn: Turn, k: int, j: int) -> list[Segment]:
    out = []
    for edge in edges:
        points = [turn.to_drawing(p) for p in edge.points]
        out += [((p[k], p[j]), (q[k], q[j])) for p, q in itertools.pairwise(points)]
    return out


def _gap(point: Point, segments: Sequence[Segment], enough: float) -> float:
    """From a point to the nearest segment; stops looking once ``enough`` is reached."""
    best = math.inf
    x, y = point
    for (a, b), (c, d) in segments:
        # Beside the segment by more than the best so far: no need to work it out.
        if (
            min(a, c) - x > best
            or x - max(a, c) > best
            or min(b, d) - y > best
            or y - max(b, d) > best
        ):
            continue
        u, v = c - a, d - b
        along = u * u + v * v
        t = 0.0 if along < 1e-12 else max(0.0, min(1.0, ((x - a) * u + (y - b) * v) / along))
        best = min(best, math.hypot(x - a - t * u, y - b - t * v))
        if best <= enough:
            break
    return best


def _samples(curve: Curve, most: int) -> list[Point]:
    n = max(4, min(most, int(length(curve) / 2)))
    return [at(curve, k / n) for k in range(n + 1)]


def _in_view(view: View, part: Part, turn: Turn) -> tuple[int, int, list[Edge]]:
    """The two drawing axes of a view, and the part's edges and outlines seen from that side."""
    k, j = (_AXIS[a] for a in AXES[view.name][:2])
    look = turn.axis[3 - k - j]
    return k, j, part.edges + [e for f in part.round_faces for e in outlines(f, look)]


def _found(views: Sequence[View], part: Part, turn: Turn, tolerance: float, most: int) -> int:
    total = 0
    for view in views:
        k, j, edges = _in_view(view, part, turn)
        segments = _segments(edges, turn, k, j)
        total += sum(
            all(_gap(p, segments, tolerance) <= tolerance for p in _samples(c, most))
            for c in view.curves
        )
    return total


def place(views: Sequence[View], part: Part, tolerance: float = TOLERANCE) -> tuple[Turn, bool]:
    """How the part stands to the drawing, and whether only its mirror image fits.

    A part that fits as it stands is never called turned, and one that fits turned never mirrored.
    """
    ranked = _turns(views, part)
    best = ranked[0][0]
    # The votes only look at places along each axis: the best few are compared line by line.
    chosen = [t for v, t in ranked if v >= 0.9 * best][:8]
    for plain in (False, True):
        first = next(t for _, t in ranked if t.mirrored is plain)
        if first not in chosen:
            chosen.append(first)
    scored = [(_found(views, part, t, tolerance, 4), t) for t in chosen]
    top = max(n for n, _ in scored)
    slack = 0 if top < 20 else top // 50
    upright = [(n, t) for n, t in scored if not t.mirrored]
    turn = max(upright, key=lambda one: one[0]) if upright else (-1, chosen[0])
    if turn[0] >= top - slack:
        return turn[1], False
    return max(scored, key=lambda one: one[0])[1], True


def _in_sight(points: Sequence[Vector], triangles: Sequence[tuple[Vector, ...]]) -> bool:
    """Can any of the points be seen from above, with nothing of the part over it?

    x and y lie in the picture and z points at the viewer. On the rim of a triangle counts as
    under it: an edge right behind another one shows as one line with it.
    """
    for x, y, z in points:
        for a, b, c in triangles:
            if (
                max(a[2], b[2], c[2]) <= z + TOLERANCE
                or not min(a[0], b[0], c[0]) - 1e-3 <= x <= max(a[0], b[0], c[0]) + 1e-3
                or not min(a[1], b[1], c[1]) - 1e-3 <= y <= max(a[1], b[1], c[1]) + 1e-3
            ):
                continue
            whole = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
            if abs(whole) < 1e-9:
                continue  # stands upright: hides nothing but its own rim
            u = ((x - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (y - a[1])) / whole
            v = ((b[0] - a[0]) * (y - a[1]) - (x - a[0]) * (b[1] - a[1])) / whole
            over = a[2] + u * (b[2] - a[2]) + v * (c[2] - a[2])
            if u >= -1e-6 and v >= -1e-6 and u + v <= 1 + 1e-6 and over > z + TOLERANCE:
                break
        else:
            return True
    return False


def compare(
    views: Sequence[View], part: Part, turn: Turn, tolerance: float = TOLERANCE
) -> list[dict[str, Any]]:
    """Per view: lines of the drawing the part lacks, and edges of the part the drawing lacks."""
    said = []
    shown: dict[int, int] = Counter()
    extra: list[list[int]] = []
    seen_from: list[tuple[int, int, list[Edge]]] = []
    for view in views:
        k, j, edges = _in_view(view, part, turn)
        a, b = turn.name(k), turn.name(j)
        segments = _segments(edges, turn, k, j)
        missing = []
        partly = []
        for c in view.curves:
            gaps = [_gap(p, segments, tolerance) for p in _samples(c, 24)]
            on = [gap <= tolerance for gap in gaps]
            if all(on):
                continue
            if on[0] and on[-1] and sum(on) * 2 > len(on) and not c.round:
                partly.append(c)
            else:
                missing.append((c, max(gaps)))
        circles = [
            (turn.to_drawing(e.round[0]), e.round[2])
            for e in part.edges
            if e.round
            and math.dist(e.points[0], e.points[-1]) < 1e-3
            and abs(e.round[1][turn.axis[3 - k - j]]) > 0.999
        ]
        over = []
        for i, edge in enumerate(edges):
            points = [turn.to_drawing(p) for p in edge.points]
            flat = [(p[k], p[j]) for p in points]
            if len(flat) == 2:
                (x, y), (u, v) = flat
                flat = [(x + (u - x) * n / 8, y + (v - y) * n / 8) for n in range(9)]
            if all(any(distance(p, c) <= tolerance for c in view.curves) for p in flat):
                shown[i] += i < len(part.edges)
            else:
                over.append(i)
        extra.append(over)
        seen_from.append((k, j, edges))
        points2 = [p for s in segments for p in s]
        size = [round(max(p[n] for p in points2) - min(p[n] for p in points2), 2) for n in (0, 1)]
        box = view.box
        drawn = [round(box[2] - box[0], 2), round(box[3] - box[1], 2)]
        one: dict[str, Any] = {
            "view": view.name,
            "drawing_lines": len(view.curves),
            "found_on_part": len(view.curves) - len(missing) - len(partly),
            "size_drawn": {a: drawn[0], b: drawn[1]},
            "size_part": {a: size[0], b: size[1]},
        }
        for n, letter in enumerate((a, b)):
            if abs(drawn[n] - size[n]) > tolerance:
                one.setdefault("wrong_size", []).append(
                    f"{letter}: drawn {drawn[n]:g}, part {size[n]:g}"
                )
        if missing:
            missing.sort(key=lambda m: -length(m[0]))
            one["not_on_part"] = _some(
                [_say_missing(c, gap, circles, turn, k, j) for c, gap in missing]
            )
        if partly:
            one["only_ends_on_part"] = _some([_say_missing(c, 0.0, [], turn, k, j) for c in partly])
        said.append(one)
    for view, one, over, (k, j, edges) in zip(views, said, extra, seen_from, strict=True):
        over = [i for i in over if not edges[i].smooth]
        if not over:
            continue
        look = 3 - k - j
        way = _FROM[view.name]

        def seen(p: Vector, k: int = k, j: int = j, look: int = look, way: int = way) -> Vector:
            q = turn.to_drawing(p)
            return q[k], q[j], q[look] * way

        triangles = [tuple(seen(p) for p in facet) for facet in part.facets]
        behind = {i for i in over if not _in_sight([seen(p) for p in _inner(edges[i])], triangles)}
        # Many drawings leave out what lies behind, or show only some of it. More edges behind
        # that are not drawn than drawn hidden lines: then only an edge that no view shows counts.
        if len(behind) > sum(c.hidden for c in view.curves):
            quiet = {i for i in behind if i >= len(part.edges) or shown[i]}
            over = [i for i in over if i not in quiet]
            one["hidden_edges_not_drawn"] = len(quiet)
        if over:
            one["not_in_drawing"] = _some([_say_edge(edges[i], turn, k, j) for i in over])
    return said


def _inner(edge: Edge) -> list[Vector]:
    """Places along an edge, away from its ends."""
    p = edge.points
    if len(p) > 4:
        return [p[len(p) * n // 4] for n in (1, 2, 3)]
    return [_along(p[0], (t, _sub(p[-1], p[0]))) for t in (0.27, 0.52, 0.77)]


def _some(lines: list[str]) -> list[str]:
    lines = list(dict.fromkeys(lines))
    more = len(lines) - _NAMED
    return lines if more <= 0 else [*lines[:_NAMED], f"and {more} more"]


def _say_missing(
    c: Curve, gap: float, circles: Sequence[tuple[Vector, float]], turn: Turn, k: int, j: int
) -> str:
    def spot(p: Point) -> str:
        return f"{turn.name(k)} {turn.value(k, p[0]):g}, {turn.name(j)} {turn.value(j, p[1]):g}"

    hidden = "hidden " if c.hidden else ""
    if c.round and c.centre:
        text = f"{hidden}circle diameter {2 * c.radius:.6g} at {spot(c.centre)}"
        same = [r for at_, r in circles if math.dist((at_[k], at_[j]), c.centre) <= 0.5]
        nearest = min(same, key=lambda r: abs(r - c.radius), default=0.0)
        # Rings of other sizes on the same centre are other steps of a turned part.
        if abs(nearest - c.radius) <= 0.3 * c.radius:
            return f"{text}: the part has diameter {2 * round(nearest, 4):.6g} there"
        near = [
            (math.dist((at_[k], at_[j]), c.centre), at_)
            for at_, r in circles
            if abs(r - c.radius) <= 0.05
        ]
        if near:
            _, at_ = min(near)
            return f"{text}: the nearest one of that size is at {spot((at_[k], at_[j]))}"
        return f"{text}: no such circle on the part"
    what = "arc" if c.centre else "line"
    # A line just beside one of the part is a wrong size, one far off is a missing shape.
    by = f", the part is off by up to {gap:.3g} mm" if 0 < gap < math.inf else ""
    return f"{hidden}{what} from {spot(c.p)} to {spot(c.q)}{by}"


def _say_edge(edge: Edge, turn: Turn, k: int, j: int) -> str:
    def spot(p: Vector) -> str:
        q = turn.to_drawing(p)
        return f"{turn.name(k)} {turn.value(k, q[k]):g}, {turn.name(j)} {turn.value(j, q[j]):g}"

    if edge.round and math.dist(edge.points[0], edge.points[-1]) < 1e-3:
        flat = abs(edge.round[1][turn.axis[3 - k - j]]) > 0.999
        what = "circle" if flat else "round edge, seen from the side,"
        return f"{what} diameter {2 * round(edge.round[2], 4):.6g} at {spot(edge.round[0])}"
    what = "outline of a round face" if edge.outline else "edge"
    return f"{what} from {spot(edge.points[0])} to {spot(edge.points[-1])}"


def rescale(views: Sequence[View], factor: float) -> list[View]:
    def to(p: Point) -> Point:
        return p[0] * factor, p[1] * factor

    return [
        v._replace(
            curves=[
                c._replace(
                    p=to(c.p),
                    q=to(c.q),
                    centre=to(c.centre) if c.centre else None,
                    radius=c.radius * factor,
                )
                for c in v.curves
            ],
            box=tuple(n * factor for n in v.box),  # type: ignore[arg-type]
        )
        for v in views
    ]


def likely_factor(views: Sequence[View], part: Part) -> float | None:
    """How many times larger the part is than an unproven drawing, when all three sizes agree."""
    drawn = sorted(
        max(
            (v.box[2 + n] - v.box[n] for v in views for n in (0, 1) if AXES[v.name][n] == letter),
            default=0.0,
        )
        for letter in "xyz"
    )
    points = [p for e in part.edges for p in e.points]
    have = sorted(max(p[k] for p in points) - min(p[k] for p in points) for k in range(3))
    if not points or drawn[0] <= 0:
        return None
    ratios = [h / d for h, d in zip(have, drawn, strict=True)]
    return sum(ratios) / 3 if max(ratios) / min(ratios) < 1.005 else None
