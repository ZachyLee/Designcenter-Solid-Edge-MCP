"""How the screws of an assembly sit: the parts each goes through, its hole, its tip, its head.

The gap and clash checks answer this only face by face, about 20 calls a screw, and wrongly in
two places: a tip past the bottom of its hole read as room, and the wall beside a head gave the
gap to the surface under it (30 Dec 2026). So the triangles of the parts around a screw are read
in the axes of the screw: the third axis runs along it, 0 is under the head, plus is out.

The triangles of a body turn the same way all over it, so they tell a hole from a boss: checked
on 37 part files, where the volume within them was that of the body (Solid Edge 2026).

All lengths here are metres, as in every backend; the reply is in mm, with keys that say so.
"""

from __future__ import annotations

import math
import re
import time
from typing import Any, NamedTuple

from .arrange import _within
from .gaps import Part, Vector, _box_gap, _chain
from .room import _across, _box, _dot
from .screws import (
    _GRAZE,
    _LONGEST,
    _MOST_NAMED,
    _WIDEST,
    KEY,
    Head,
    _Assembly,
    _cut,
    _in_box,
    _near,
    _nearest,
    _normal,
    _times,
    _turns,
)

#: Well under the 60 s that a client may wait for one call.
MAX_SECONDS = 40.0
#: Two circles this close are one hole.
_SAME = 3e-5
#: Longer than any part: a line along the screw must meet every wall of a part.
_FAR = 50.0

Triangles = list[tuple[int, list[Vector]]]

_MEASURED_WITH = (
    "Measured on the shapes in the part files. Threads are not in the model, so the whole shank "
    "counts, also where the real screw has no thread. A screw is known by its shape. The bottom "
    "of a hole is where its round wall ends, without the cone of the drill. Holes cut in the "
    "assembly itself are not seen. free_in_front_of_head and free_past_last_part are straight "
    "along the screw, for something as wide as the head or the nut. Compare them with the mm the "
    "screw needs to come out and the nut to come off (or go on) while the other stays in place. "
    "Not checked: room to swing a key. Not judged: strength, torque or whether a joint is good."
)


class Stretch(NamedTuple):
    """A piece of a round hole, from ``low`` to ``high`` along the screw."""

    low: float
    high: float
    radius: float
    x: float
    y: float


class Passed(NamedTuple):
    """A part on the line of the screw. Without ``hole`` the screw is in solid material over
    ``solid``, or, when that is 0, in an opening that is not round."""

    part: Part
    top: float
    solid: float
    hole: list[Stretch]
    blind: bool
    #: The width from the axis and the height of a part that is small enough to be a washer or nut.
    reach: float
    height: float
    flats: int


# ---------------------------------------------------------------------------
# One part, in the axes of the screw
# ---------------------------------------------------------------------------


def _circle(points: list[Vector]) -> tuple[float, float, float] | None:
    """The circle (x, y, radius) that all these points lie on, seen along the third axis."""
    a = points[0]
    b = max(points, key=lambda p: math.dist(p[:2], a[:2]))
    bx, by = b[0] - a[0], b[1] - a[1]
    c = max(points, key=lambda p: abs(bx * (p[1] - a[1]) - by * (p[0] - a[0])))
    cx, cy = c[0] - a[0], c[1] - a[1]
    d = 2 * (bx * cy - by * cx)
    if abs(d) < 1e-9:  # a flat wall
        return None
    bb, cc = bx * bx + by * by, cx * cx + cy * cy
    x, y = (cy * bb - by * cc) / d, (bx * cc - cx * bb) / d
    radius = math.hypot(x, y)
    x, y = x + a[0], y + a[1]
    if any(abs(math.hypot(p[0] - x, p[1] - y) - radius) > _SAME for p in points):
        return None
    return x, y, radius


def _stretches(solid: Triangles) -> list[Stretch]:
    """The round holes along the third axis, each stretch of one width on its own."""
    walls: dict[int, list[Vector]] = {}
    normals: dict[int, Vector] = {}
    for face, corners in solid:
        n = _normal(*corners)
        if abs(n[2]) < 0.001 * math.hypot(*n):
            walls.setdefault(face, []).extend(corners)
            normals[face] = n
    found: list[tuple[Stretch, list[Vector]]] = []
    for face, points in sorted(walls.items(), key=lambda each: min(p[2] for p in each[1])):
        circle = _circle(points)
        if circle is None:
            continue
        x, y, radius = circle
        # The last corner lies on the triangle of the normal: in a hole that points to the axis.
        end, n = points[-1], normals[face]
        if (end[0] - x) * n[0] + (end[1] - y) * n[1] > 0:
            continue
        low, high = min(p[2] for p in points), max(p[2] for p in points)
        for at, (other, theirs) in enumerate(found):  # the other half of the same hole
            if (
                math.dist((x, y, radius), (other.x, other.y, other.radius)) < 2 * _SAME
                and low <= other.high
                and high >= other.low
            ):
                both = other._replace(low=min(low, other.low), high=max(high, other.high))
                found[at] = both, theirs + points
                break
        else:
            found.append((Stretch(low, high, radius, x, y), points))

    def closed(hole: Stretch, points: list[Vector]) -> bool:
        """All around, but for a split in a lock washer; the end of a slot is half a circle."""
        turns = sorted({math.atan2(p[1] - hole.y, p[0] - hole.x) for p in points})
        steps = [b - a for a, b in zip(turns, turns[1:] + [turns[0] + 2 * math.pi], strict=True)]
        return max(steps) < 2.1

    return [hole for hole, points in found if closed(hole, points)]


def _heights(solid: Triangles, x: float, y: float) -> list[float]:
    """Where a line along the third axis goes in and out of the solid, from below."""
    found = []
    for _, (a, b, c) in solid:
        turns = [
            (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])
            for p, q in ((a, b), (b, c), (c, a))
        ]
        total = sum(turns)
        if min(turns) > 0 or max(turns) < 0:
            found.append((turns[1] * a[2] + turns[2] * b[2] + turns[0] * c[2]) / total)
    return sorted(found)


def _spots(radius: float, x: float = 0.0, y: float = 0.0) -> list[tuple[float, float]]:
    """Twelve places on a circle, beside round angles so that no edge of a triangle is met."""
    turns = [0.123 + n * math.pi / 6 for n in range(12)]
    return [(x + radius * math.cos(t), y + radius * math.sin(t)) for t in turns]


def _filled(solid: Triangles, at: tuple[float, float], length: float) -> list[tuple[float, float]]:
    """The solid pieces of a line beside the shank."""
    heights = _heights(solid, *at)
    pieces = [
        (max(low, -length), min(high, 0.0))
        for low, high in zip(heights[::2], heights[1::2], strict=False)
    ]
    return [(low, high) for low, high in pieces if high - low > _GRAZE]


def _in_span(hole: Stretch, screw: Head) -> float:
    return min(hole.high, 0.0) - max(hole.low, -screw.length)


def _hole_of(solid: Triangles, screw: Head) -> list[Stretch]:
    """The hole the screw is in, from the head down: all stretches in one line, or nothing."""
    holes = [
        each
        for each in _stretches(solid)
        # Narrower is a ledge that stops the screw; wider than twice the head is a room.
        if 0.7 * screw.shank <= each.radius <= 2 * screw.radius
        and math.hypot(each.x, each.y) < each.radius + screw.shank
    ]
    touched = [each for each in holes if _in_span(each, screw) > _GRAZE]
    if not touched:
        return []
    mine = min(touched, key=lambda each: math.hypot(each.x, each.y))
    run: list[Stretch] = []
    for each in sorted(holes, key=lambda each: -each.high):
        if math.dist((each.x, each.y), (mine.x, mine.y)) > _SAME:
            continue
        if run and run[-1].low - each.high > each.radius:  # the next wall of a channel
            if _in_span(each, screw) <= _GRAZE:
                break
            run = []
        run.append(each)
    return run


def passed(part: Part, solid: Triangles, screw: Head, whole: bool) -> Passed | None:
    """What the screw meets in one part, or None when it does not go through it."""
    points = [p for _, corners in solid for p in corners]
    reach = height = 0.0
    if whole:
        reach = max(math.hypot(p[0], p[1]) for p in points)
        height = max(p[2] for p in points) - min(p[2] for p in points)
    flats = {
        face
        for face, corners in solid
        if whole and abs((n := _normal(*corners))[2]) < 0.001 * math.hypot(*n) and _turns(*corners)
    }
    size = reach, height, len(flats)
    if hole := _hole_of(solid, screw):
        end = hole[-1]
        inside = 0.85 * min(end.radius, screw.shank)
        stops = [
            any(end.low - 1.2 * end.radius < z < end.low + _GRAZE for z in _heights(solid, *spot))
            for spot in _spots(inside, end.x, end.y)
        ]
        return Passed(part, hole[0].high, 0.0, hole, sum(stops) >= 6, *size)
    core = [_filled(solid, spot, screw.length) for spot in _spots(screw.shank / 2)]
    if sum(map(bool, core)) >= 6:
        deep = sorted(sum(high - low for low, high in each) for each in core)
        top = max(high for each in core for _, high in each)
        return Passed(part, top, deep[6], [], False, *size)
    ring = [_filled(solid, at, screw.length) for at in _spots((screw.shank + screw.radius) / 2)]
    if sum(bool(ring[n] and ring[n + 6]) for n in range(6)) >= 2:  # on both sides of the screw
        top = max(high for each in ring for _, high in each)
        return Passed(part, top, 0.0, [], False, *size)
    return None


# ---------------------------------------------------------------------------
# One screw in the assembly
# ---------------------------------------------------------------------------


def _mm(value: float) -> float:
    # A hair up: 3.175 would else be 3.17 at one screw and 3.18 at its twin.
    return round(1000 * value + 1e-4, 2) + 0.0


class _Screw:
    """One screw, and the parts around it in its axes."""

    def __init__(self, look: _Assembly, part: Part, parts: list[Part]) -> None:
        head = look.solid(part)[1]
        assert head is not None
        self.look, self.part, self.head = look, part, head
        self.others = [each for each in parts if each.path != part.path]
        top = [t - head.under * o for t, o in zip(head.top, head.out, strict=True)]
        self.frame = _times([*head.out, *(0.0,) * 9, *top, 1.0], look.place(part, before=False))

    def at(self, height: float) -> Vector:
        """A place on the line of the screw, in the top assembly."""
        x, y, z = (self.frame[12 + k] + height * self.frame[k] for k in range(3))
        return x, y, z

    def around(self, low: float, high: float, radius: float) -> Part:
        """The box around a piece of the line."""
        least, most = _box([self.at(low), self.at(high)])
        a, b, c = (value - radius for value in least)
        d, e, f = (value + radius for value in most)
        return Part((), "", None, (a, b, c), (d, e, f))

    def seen(self, part: Part, low: float, high: float, radius: float) -> Triangles:
        """The triangles of a part near a piece of the line, in the axes of the screw."""
        points, _, faces = self.look.solid(part)
        frame = _within(self.frame, self.look.place(part, before=False))
        out, zero = (frame[0], frame[1], frame[2]), frame[12:15]
        u, v = _across(out)
        ends = [[zero[k] + z * out[k] for k in range(3)] for z in (low, high)]
        least = tuple(min(e[k] for e in ends) - radius for k in range(3))
        most = tuple(max(e[k] for e in ends) + radius for k in range(3))
        found = []
        for at in _in_box(points, least, most):  # type: ignore[arg-type]
            corners = []
            for n in (at, at + 3, at + 6):
                p = [points[n + k] - zero[k] for k in range(3)]
                corners.append((_dot(p, u), _dot(p, v), _dot(p, out)))
            if all(
                min(p[k] for p in corners) < radius > -max(p[k] for p in corners) for k in (0, 1)
            ):
                found.append((faces[at // 9], corners))
        return found

    def passes(self) -> list[Passed]:
        """The parts on the line of the screw, from the head down."""
        way = self.around(-self.head.length, 0.0, self.head.shank)
        found = []
        for part in self.others:
            if _box_gap(way, part) > 0:
                continue
            solid = self.seen(part, -_FAR, _FAR, 2 * self.head.radius)
            whole = len(solid) == len(self.look.solid(part)[2])
            if solid and (one := passed(part, solid, self.head, whole)):
                found.append(one)
        # A sleeve comes after the wider hole it sits in.
        return sorted(found, key=lambda each: (-each.top, -_width(each)))

    def unread(self) -> list[str]:
        way = self.around(-self.head.length, self.head.under, self.head.radius)
        return [
            part.name
            for part in self.others
            if _box_gap(way, part) == 0 and not self.look.solid(part)[0]
        ]

    def beside(
        self, low: float, high: float, radius: float, but: Part | None = None
    ) -> tuple[float, Part] | None:
        """The nearest wall beside a round piece of the screw, from its edge, within 75 mm."""
        piece = self.around(low, high, radius)
        best: tuple[float, Part] | None = None
        for gap, part in sorted(
            ((_box_gap(piece, each), each) for each in self.others), key=lambda each: each[0]
        ):
            if gap >= (KEY if best is None else best[0]):
                break
            if but is not None and part.path == but.path:
                continue
            for _, corners in self.seen(part, low, high, radius + KEY):
                # Between the two ends only: what lies under the head is no wall beside it.
                shape = _cut(corners, low + _GRAZE, 1.0)
                shape = shape and _cut(shape, high - _GRAZE, -1.0)
                room = _nearest(shape) - radius if shape else KEY
                if room < (KEY if best is None else best[0]):
                    best = max(room, 0.0), part
        return best

    def out(self, far: float) -> tuple[float, Part | None]:
        """The way out in front of the head, as wide as the head."""
        key = self.look.key(self.part, before=False)
        return self.look.first(key, self.others, before=False, far=far) or (far, None)

    def past(self, last: Passed, radius: float, far: float) -> tuple[float, Part | None]:
        """The way on from where the hole comes out, for something this wide."""
        away = tuple(-value for value in self.frame[:3])
        low = last.hole[-1].low
        ways = [(0.0, [each for each in self.others if each.path != last.part.path])]
        # Its own next wall, not the edge of the hole: that may be rounded.
        ways.append((self.head.shank, [last.part]))
        met = []
        for step, parts in ways:
            key = Head(self.at(low - step), away, radius)  # type: ignore[arg-type]
            if hit := self.look.first(key, parts, before=False, far=far - step):
                met.append((hit[0] + step, hit[1]))
        return min(met, key=lambda each: each[0], default=(far, None))


def _width(each: Passed) -> float:
    return each.hole[-1].radius if each.hole else 0.0


def _touched(hole: list[Stretch], screw: Head) -> tuple[Stretch, float]:
    """The stretch that holds the screw, and how deep the screw is in all that are as narrow."""
    touched = [each for each in hole if _in_span(each, screw) > _GRAZE]
    # A lock nut has a narrower ring at its end: all that is not wider than the shank counts.
    limit = max(min(each.radius for each in touched), screw.shank) + 1e-4
    tight = [each for each in touched if each.radius <= limit]
    return max(tight, key=lambda each: _in_span(each, screw)), sum(
        _in_span(each, screw) for each in tight
    )


def _off(hole: Stretch) -> float:
    return _mm(math.hypot(hole.x, hole.y))


def _said(each: Passed, screw: Head) -> str:
    if each.solid:
        return f"{each.part.name} (NO hole)"
    if not each.hole:
        return f"{each.part.name} (a slot or other opening, not round)"
    hole, _ = _touched(each.hole, screw)
    off = f", {_off(hole):g} mm off centre" if _off(hole) > 0.05 else ""
    return f"{each.part.name} (hole {_mm(2 * hole.radius):g} mm{off})"


def _last(last: Passed, screw: Head) -> dict[str, Any]:
    """The hole in the last part, and where the tip is."""
    said: dict[str, Any] = {"name": last.part.name, "path": list(last.part.path)}
    if last.solid:
        return {
            "last_part": {**said, "hole": "NONE", "depth_in_solid_mm": _mm(last.solid)},
            "tip": f"in solid material, {_mm(last.solid):g} mm deep: there is no hole",
        }
    if not last.hole:
        why = "not known: the opening is not round"
        return {"last_part": {**said, "hole": why}, "tip": why}
    hole, depth = _touched(last.hole, screw)
    said |= {
        "hole_diameter_mm": _mm(2 * hole.radius),
        "hole": "blind" if last.blind else "through",
        "off_centre_mm": _off(hole),
        "depth_in_hole_mm": _mm(depth),
        "depth_per_diameter": round(depth / (2 * screw.shank), 2),
    }
    short = _mm(-screw.length - last.hole[-1].low)
    if last.blind:
        tip = (
            f"{-short:g} mm PAST the hole bottom: it runs into the part"
            if short < 0
            else f"{short:g} mm short of the hole bottom"
        )
    else:
        end = "nut" if _is_nut(last, screw) else "far side of the last part"
        tip = f"{abs(short):g} mm {'past' if short < 0 else 'short of'} the {end}"
    return {"last_part": said, "tip": tip}


def _is_nut(each: Passed, screw: Head) -> bool:
    """A small part with a hole right through and four flats or more, too high for a washer."""
    return (
        bool(each.hole)
        and not each.blind
        and 0 < each.reach < 2.7 * screw.shank
        and each.height > 0.7 * screw.shank
        and each.flats >= 4
    )


def joint(look: _Assembly, part: Part, parts: list[Part]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The facts about one screw: those that its twins share, and the room around it."""
    screw = _Screw(look, part, parts)
    head = screw.head
    way = screw.passes()
    missed = [f"{name} could not be read, and it is at this screw" for name in screw.unread()]
    facts: dict[str, Any] = {
        "screw": part.name,
        "shank_diameter_mm": _mm(2 * head.shank),
        "length_under_head_mm": _mm(head.length),
        "passes_through": [_said(each, head) for each in way],
    }
    room: dict[str, Any] = {}
    if head.sunk:
        below = facts.pop("length_under_head_mm")
        missed.append(
            "length under the head and wall beside it: the head is countersunk. The shank below "
            f"the cone is {below:g} mm long"
        )
    else:
        room["wall_beside_head"] = screw.beside(0.0, head.under, head.radius)
    # Out of the parts it goes through, also out of a recess for the head.
    rise = head.under if head.sunk else max([0.0, *(each.top for each in way)])
    needs = head.length + rise
    facts["screw_needs_to_come_out_mm"] = _mm(needs)
    room["free_in_front_of_head"] = screw.out(max(KEY, needs))
    if not way:
        missed.append("hole, depth and tip: the shank goes through no part")
    else:
        thin = [each for each in way if each.hole and each.height < 0.7 * head.shank]
        washer = max(thin, key=lambda each: each.reach, default=None)
        if washer and washer.reach > head.radius:
            low = washer.hole[-1].low
            room["wall_beside_washer"] = screw.beside(
                low, low + washer.height, washer.reach, washer.part
            )
        nut = next((each for each in reversed(way) if _is_nut(each, head)), None)
        last = nut or way[-1]
        facts |= _last(last, head)
        if last.hole and not last.blind:
            facts["nut"] = nut.part.name if nut else "none found"
            needs = head.length + nut.top if nut else 0.0
            if nut:
                facts["nut_needs_to_come_off_mm"] = _mm(needs)
            wide = max(head.radius, nut.reach if nut else 0.0)
            room["free_past_last_part"] = screw.past(last, wide, max(KEY, needs))
    if missed:
        facts["not_known"] = missed
    return facts, room


# ---------------------------------------------------------------------------
# All of them
# ---------------------------------------------------------------------------


def _bare(text: str) -> str:
    """A text without the numbers of the copies in it: bolt.par:3 is bolt.par."""
    return re.sub(r":\d+\b", "", text)


def _shared(said: Any) -> Any:
    """The facts without which copy of a part it is, so that twins read the same."""
    if isinstance(said, dict):
        return {key: _shared(value) for key, value in said.items() if key != "path"}
    if isinstance(said, list):
        return [_shared(value) for value in said]
    return _bare(said) if isinstance(said, str) else said


def _grouped(found: list[tuple[Part, dict[str, Any], dict[str, Any]]]) -> list[dict[str, Any]]:
    groups: dict[str, list[tuple[Part, dict[str, Any], dict[str, Any]]]] = {}
    for each in found:
        groups.setdefault(str(_shared(each[1])), []).append(each)
    said = []
    for group in sorted(groups.values(), key=len):  # the odd ones first
        _, facts, room = group[0]
        one = {
            "count": len(group),
            "paths": [list(part.path) for part, _, _ in group[:_MOST_NAMED]],
            **(facts if len(group) == 1 else _shared(facts)),
        }
        for key in room:
            near = [(*(theirs.get(key) or (KEY, None)), part) for part, _, theirs in group]
            gap, other, part = min(near, key=lambda hit: hit[0])
            if other is None:
                one[key] = f"nothing within {_mm(gap):g} mm"
                continue
            where = f" (the least, at {list(part.path)})" if len(group) > 1 else ""
            one[key] = f"{_mm(gap):g} mm to {other.name}{where}"
        said.append(one)
    return said


def bolted_joints(doc: Any, path: list[int] | None) -> dict[str, Any]:
    """How the screws sit: all of the assembly, or those at or under ``path``."""
    look = _Assembly(doc, [])
    look.ends_at = time.monotonic() + MAX_SECONDS
    here = Part((), "", None, (-math.inf,) * 3, (math.inf,) * 3)
    if path is not None:
        low, high = _chain(doc, path)[-1].GetRangeBox([0.0] * 3, [0.0] * 3)
        # A long screw needs its own length in front of it.
        here = here._replace(
            low=tuple(v - _LONGEST for v in low), high=tuple(v + _LONGEST for v in high)
        )
    parts = _near(doc.Occurrences, (), [here], look.ends_at)
    small = [
        part
        for part in parts
        if part.path[: len(path or ())] == tuple(path or ())
        and max(b - a for a, b in zip(part.low, part.high, strict=True)) < _LONGEST + _WIDEST
    ]
    found = []
    late: list[Part] = []
    for number, part in enumerate(small):
        if time.monotonic() > look.ends_at:
            late = small[number:]
            break
        if look.solid(part)[1] is not None:
            found.append((part, *joint(look, part, parts)))
    groups = _grouped(found)
    reply: dict[str, Any] = {"screws_measured": len(found), "groups": groups[:_MOST_NAMED]}
    if len(groups) > _MOST_NAMED:
        reply["more_groups"] = (
            f"{len(groups) - _MOST_NAMED} larger groups are not listed: ask for one part or "
            "subassembly at a time"
        )
    missed = []
    if late:
        names = sorted({_bare(part.name) for part in late})
        missed.append(
            f"time ran out ({MAX_SECONDS:g} s): {len(late)} small parts were not looked at, and "
            f"some may be screws: {', '.join(names[:_MOST_NAMED])}. Ask for them by path"
        )
    if look.unread:
        missed.append(f"could not be read: {', '.join(list(look.unread)[:_MOST_NAMED])}")
    if not found and not late:
        missed.append("no part here has the shape of a screw")
    if missed:
        reply["not_checked"] = "; ".join(missed)
    reply["measured_with"] = _MEASURED_WITH
    return reply
