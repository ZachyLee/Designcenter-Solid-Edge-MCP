"""Which screws a move has just blocked: the room for a key in front of their heads.

In chats a support was moved in front of two screws and the user was not told, whatever the reply
of the move asked for (28 Dec 2026). So the move tools look themselves, after the move.

A screw is known by its shape, not by its file name: a solid that is round about one axis, with a
head wider than its shank, no bore right through, and flats or lobes in or on the head to turn it.

All lengths here are metres, as in every backend.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple

from .arrange import _file, _within
from .comutil import com_get, solid_models
from .constants import FaceQueryConstants
from .facets import body_facets
from .gaps import CONTACT, Part, Vector, _box_gap, _chain
from .invoke import FILLED, Member, quick
from .logging import get_logger
from .room import _across, _box, _document, _dot, _matrix

_logger = get_logger(__name__)

#: ASSUMED: a straight key or bit, as wide as the head and this long.
KEY = 0.075
#: What a move may take longer because of this check.
MAX_SECONDS = 3.0
#: A screw is not longer than this, and its head not wider than twice the second one.
_LONGEST, _WIDEST = 0.3, 0.04
#: How far a triangle may lie off a round face, and what may stick into the way of the key.
_TOLERANCE, _GRAZE = 2e-5, 5e-5
_MOST_NAMED = 20


class Head(NamedTuple):
    """The middle of the top of a screw head, the way out of the hole, and half its width.

    Of a whole screw also: how far under the top the shank begins, half the width of the shank,
    its length, and whether the head is countersunk."""

    top: Vector
    out: Vector
    radius: float
    under: float = 0.0
    shank: float = 0.0
    length: float = 0.0
    sunk: bool = False


class Move(NamedTuple):
    """A placed part or subassembly that moved: its matrix in the top assembly, then and now."""

    path: tuple[int, ...]
    was: list[float]
    now: list[float]


# ---------------------------------------------------------------------------
# Is it a screw?
# ---------------------------------------------------------------------------


def _normal(a: Any, b: Any, c: Any) -> Vector:
    """Square to a triangle, out of its solid, as long as twice the triangle is large."""
    e, f = ([q[k] - a[k] for k in range(3)] for q in (b, c))
    return e[1] * f[2] - e[2] * f[1], e[2] * f[0] - e[0] * f[2], e[0] * f[1] - e[1] * f[0]


def _turns(a: Any, b: Any, c: Any) -> bool:
    """Whether a key can turn the part by this triangle. The third axis is that of the part: on
    a face that is round about it no normal points past it."""
    n = _normal(a, b, c)
    size = math.hypot(*n)
    return size > 0 and any(
        abs(p[0] * n[1] - p[1] * n[0]) > 0.4 * size * math.hypot(p[0], p[1]) for p in (a, b, c)
    )


def head_of(points: list[float], faces: list[int], base: Any, axis: Any) -> Head | None:
    """The head of a screw that is round about this axis, or None when it is not a screw."""
    u, v = _across(axis)
    ways = (u, v, axis)
    level = [_dot(base, way) for way in ways]
    places = list(zip(points[0::3], points[1::3], points[2::3], strict=True))
    # Each corner once: six triangles share one, and this is most of the work.
    once = {
        p: [_dot(p, way) - at for way, at in zip(ways, level, strict=True)] for p in set(places)
    }
    corners = list(once.values())
    widths = [math.hypot(p[0], p[1]) for p in corners]
    radius = max(widths)
    low, high = min(p[2] for p in corners), max(p[2] for p in corners)
    rim = [p[2] for p, r in zip(corners, widths, strict=True) if r > 0.9 * radius]
    up = 1.0 if min(rim) - low > high - max(rim) else -1.0
    top = high if up > 0 else low
    # From here on: how deep a corner lies under the top of the head.
    depths = [(top - p[2]) * up for p in corners]
    length = high - low
    edge = max((top - h) * up for h in rim)
    below = edge + (length - edge) / 4  # past a cone or a rounding under the head
    shank = max((r for r, d in zip(widths, depths, strict=True) if d > below), default=0.0)
    if not (
        length <= _LONGEST
        and radius <= _WIDEST
        and shank > 0
        and 1.25 <= radius / shank <= 2.7
        and edge <= 3 * shank <= 3 * (length - edge)
    ):
        return None

    def round_about(size: float, flat: list[list[float]]) -> bool:
        """As wide in every direction, or nearly: a hexagon is 0.87 of its corners."""
        turns = [n * math.pi / 4 for n in range(8)]
        return all(
            max(p[0] * math.cos(t) + p[1] * math.sin(t) for p in flat) > 0.8 * size for t in turns
        )

    if not (
        round_about(radius, corners)
        and round_about(shank, [p for p, d in zip(corners, depths, strict=True) if d > below])
    ):
        return None
    # Where the shank begins: under a countersunk head that is well below the edge.
    head = min(
        (
            d
            for r, d in zip(widths, depths, strict=True)
            if d > edge and 0.95 * shank < r < 1.1 * shank
        ),
        default=edge,
    )

    # The flat under the head is not always at its rim: a hexagon has a washer face. Closer to
    # the shank there is only a rounding.
    seat = max(d for r, d in zip(widths, depths, strict=True) if r > 1.24 * shank)
    start = min(
        d
        for r, d in zip(widths, depths, strict=True)
        if d > seat - _GRAZE and 0.95 * shank < r < 1.1 * shank
    )
    sunk = start - edge > (radius - shank) / 3
    under = start if sunk else seat

    turned_by: set[int] = set()
    bored = True
    # Next to the axis: a ray on it would run along the edges of triangles that meet there.
    x, y = 0.031 * shank, 0.047 * shank
    for number, face in enumerate(faces):
        a, b, c = (once[p] for p in places[3 * number : 3 * number + 3])
        turns = [
            (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])
            for p, q in ((a, b), (b, c), (c, a))
        ]
        if bored and (min(turns) > 0 or max(turns) < 0):
            bored = False
        deep = [(top - p[2]) * up for p in (a, b, c)]
        # From the upper half of the head on: the square neck of a carriage bolt turns nothing.
        if face in turned_by or min(deep) > edge / 2 + _GRAZE or max(deep) > head + shank / 2:
            continue
        if _turns(a, b, c):
            turned_by.add(face)
    if bored or len(turned_by) < 2:
        return None
    return Head(
        tuple(base[k] + top * axis[k] for k in range(3)),
        tuple(up * axis[k] for k in range(3)),
        radius,
        under,
        shank,
        length - under,
        sunk,
    )


# ---------------------------------------------------------------------------
# What stands in front of it
# ---------------------------------------------------------------------------


def _cut(shape: list[Vector], height: float, keep: float) -> list[Vector]:
    """The part of a flat shape above (``keep`` 1) or below (-1) a height."""
    kept: list[Vector] = []
    for p, q in zip(shape, shape[1:] + shape[:1], strict=True):
        a, b = (p[2] - height) * keep, (q[2] - height) * keep
        if a >= 0:
            kept.append(p)
        if a * b < 0:
            t = a / (a - b)
            kept.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]), height))
    return kept


def _nearest(shape: list[Vector]) -> float:
    """How close a flat shape, seen from above, comes to the axis."""
    sides, best = set(), math.inf
    for p, q in zip(shape, shape[1:] + shape[:1], strict=True):
        dx, dy = q[0] - p[0], q[1] - p[1]
        size = dx * dx + dy * dy
        t = min(1.0, max(0.0, -(p[0] * dx + p[1] * dy) / size)) if size else 0.0
        best = min(best, math.hypot(p[0] + t * dx, p[1] + t * dy))
        sides.add(p[0] * q[1] - p[1] * q[0] > 0)
    return 0.0 if len(sides) == 1 else best


def _way(head: Head, far: float = KEY) -> tuple[Vector, Vector]:
    """The box around the way of the key."""
    x, y, z = (t + far * o for t, o in zip(head.top, head.out, strict=True))
    low, high = _box([head.top, (x, y, z)])
    a, b, c = (value - head.radius for value in low)
    d, e, f = (value + head.radius for value in high)
    return (a, b, c), (d, e, f)


def _in_box(points: list[float], low: Vector, high: Vector) -> Iterable[int]:
    """Where the triangles start that may lie in a box."""
    near: Iterable[int] = range(0, len(points), 9)
    for k in range(3):  # a big part has 10,000 triangles, and one or two are in the way
        least, most = low[k], high[k]
        near = [
            at
            for at in near
            if (points[at + k] > least or points[at + k + 3] > least or points[at + k + 6] > least)
            and (points[at + k] < most or points[at + k + 3] < most or points[at + k + 6] < most)
        ]
    return near


def room_to(head: Head, points: list[float], far: float = KEY) -> float | None:
    """How far a key as wide as the head can go out before it meets this solid; None: free as
    ``far`` as was looked."""
    u, v = _across(head.out)
    radius = head.radius - _GRAZE
    low, high = _way(head, far)
    best: float | None = None
    for at in _in_box(points, low, high):
        nine = points[at : at + 9]
        seen = [[nine[n + k] - head.top[k] for k in range(3)] for n in (0, 3, 6)]
        shape = [(_dot(p, u), _dot(p, v), _dot(p, head.out)) for p in seen]
        shape = _cut(shape, _GRAZE, 1.0)
        shape = shape and _cut(shape, far if best is None else best, -1.0)
        if not shape or _nearest(shape) >= radius:
            continue
        # The lowest point of the shape inside the key: halve the height it is cut at.
        free, met = min(p[2] for p in shape), max(p[2] for p in shape)
        while met - free > _GRAZE:
            middle = (free + met) / 2
            lower = _cut(shape, middle, -1.0)
            if lower and _nearest(lower) < radius:
                met = middle
            else:
                free = middle
        best = free
    # A solid that holds the whole key has no surface in it: then a line out of it ends inside.
    return 0.0 if best is None and _inside(head, points, far) else best


def _inside(head: Head, points: list[float], far: float) -> bool:
    """Whether the middle of the key lies in the solid: a line from there meets it unevenly."""
    start = [head.top[k] + far / 2 * head.out[k] for k in range(3)]
    met = False
    for at in range(0, len(points), 9):
        # Along the third axis, a hair beside round numbers so that no edge is hit.
        a, b, c = (
            (
                points[at + n] - start[0] - 1.3e-7,
                points[at + n + 1] - start[1] - 1.7e-7,
                points[at + n + 2],
            )
            for n in (0, 3, 6)
        )
        turns = [a[0] * b[1] - a[1] * b[0], b[0] * c[1] - b[1] * c[0], c[0] * a[1] - c[1] * a[0]]
        total = sum(turns)
        if (min(turns) > 0 or max(turns) < 0) and (
            turns[0] * c[2] + turns[1] * a[2] + turns[2] * b[2]
        ) / total > start[2]:
            met = not met
    return met


# ---------------------------------------------------------------------------
# In the assembly
# ---------------------------------------------------------------------------

_MEASURED_WITH = (
    "ASSUMED: a straight key or bit as wide as the head, 75 mm long. Not checked: room to swing "
    "it, nuts, and screws without a head. A screw is known by its shape."
)


def _boxes(collection: Any) -> Iterator[tuple[int, Any, Vector, Vector]]:
    """Index, item and range box of each placed part or subassembly, at about 1 ms each."""
    item_at, box_of = Member("Item"), Member("GetRangeBox", types=(FILLED, FILLED))
    for at in range(int(collection.Count)):
        item = item_at(collection, at + 1)
        low, high = box_of(item, [0.0] * 3, [0.0] * 3)
        yield at, quick(item), tuple(low), tuple(high)


def _near(
    collection: Any, above: tuple[int, ...], wanted: list[Part], ends_at: float
) -> list[Part]:
    """The placed parts whose box comes within the length of the key of a wanted box."""
    found: list[Part] = []
    for at, item, low, high in _boxes(collection):
        if time.monotonic() > ends_at:
            raise TimeoutError(f"the parts could not all be read in {MAX_SECONDS:g} s")
        here = Part((*above, at), "", item, low, high)
        if all(_box_gap(here, each) > KEY + _WIDEST for each in wanted):
            continue
        inside = com_get(item, "SubOccurrences")
        if com_get(inside, "Count", 0):
            found += _near(inside, here.path, wanted, ends_at)
        else:
            found.append(here._replace(name=str(item.Name)))
    return found


def _times(a: list[float], b: list[float]) -> list[float]:
    return [sum(a[4 * r + k] * b[4 * k + c] for k in range(4)) for r in range(4) for c in range(4)]


class _Assembly:
    """The parts near a move, each as it was and as it is now."""

    def __init__(self, doc: Any, moves: list[Move]) -> None:
        self.doc, self.moves = doc, moves
        self.ends_at = time.monotonic() + MAX_SECONDS
        self.solids: dict[str, tuple[list[float], Head | None, list[int]]] = {}
        self.places: dict[tuple[int, ...], list[float]] = {}
        self.unread: dict[str, None] = {}

    def group(self, part: Part) -> int | None:
        """Which of the moves took the part along."""
        return next(
            (n for n, each in enumerate(self.moves) if part.path[: len(each.path)] == each.path),
            None,
        )

    def place(self, part: Part, before: bool) -> list[float]:
        if part.path not in self.places:
            self.places[part.path] = _matrix(part.shape)
        now, group = self.places[part.path], self.group(part)
        if not before or group is None:
            return now
        return _times(_within(now, self.moves[group].now), self.moves[group].was)

    def solid(self, part: Part) -> tuple[list[float], Head | None, list[int]]:
        """The triangles of a part in its own axes, its head when it is a screw, and the face
        of each triangle."""
        file = _file(part.shape, len(part.path))
        if file not in self.solids:
            points: list[float] = []
            ids: list[int] = []
            head = None
            try:
                bodies = [m.Body for _, m in solid_models(_document(part.shape, part.path))]
                for body in bodies:
                    corners, faces = body_facets(body, _TOLERANCE)
                    points += corners
                    ids += faces
                if not points:
                    raise ValueError("no solid in it")
                if len(bodies) == 1:
                    head = _head_of_body(bodies[0], points, faces)
            except Exception as e:
                _logger.warning(f"Screw check: {file} could not be read: {e}")
                self.unread[part.name] = None
            self.solids[file] = points, head, ids
        return self.solids[file]

    def key(self, screw: Part, before: bool) -> Head:
        """The head of a screw in the top assembly."""
        head = self.solid(screw)[1]
        assert head is not None
        frame = [*head.out, *(0.0,) * 9, *head.top, 1.0]
        return _framed(_times(frame, self.place(screw, before)), head.radius)

    def first(
        self, key: Head, others: Iterable[Part], before: bool, far: float = KEY
    ) -> tuple[float, Part] | None:
        """The first of ``others`` that a key meets on its way out of this head."""
        frame = [*key.out, *(0.0,) * 9, *key.top, 1.0]
        way = Part((), "", None, *_way(key, far))
        best: tuple[float, Part] | None = None
        for part in others:
            # The box is that of now: it says nothing of where a moved part was.
            if (not before or self.group(part) is None) and _box_gap(way, part) > 0:
                continue
            seen = _framed(_within(frame, self.place(part, before)), key.radius)
            room = room_to(seen, self.solid(part)[0], far)
            if room is not None and (best is None or room < best[0]):
                best = room, part
        return best


def _framed(frame: list[float], radius: float) -> Head:
    return Head((frame[12], frame[13], frame[14]), (frame[0], frame[1], frame[2]), radius)


def _head_of_body(body: Any, points: list[float], faces: list[int]) -> Head | None:
    if max(max(points[k::3]) - min(points[k::3]) for k in range(3)) > _LONGEST:
        return None
    round_faces = body.Faces(FaceQueryConstants.igQueryCylinder)
    # The shank is one of the first: a screw has few round faces beside it.
    for at in range(min(3, round_faces.Count)):
        # GetCylinderData(BasePoint, AxisVector, Radius)
        base, axis, _ = round_faces.Item(at + 1).Geometry.GetCylinderData([0.0] * 3, [0.0] * 3)
        if head := head_of(points, faces, base, axis):
            return head
    return None


def newly_blocked(doc: Any, moves: list[Move]) -> dict[str, Any]:
    """What these moves, already made, did to the room in front of the screws nearby."""
    moves = [each for each in moves if math.dist(each.was, each.now) > CONTACT]
    if not moves:
        return {}
    look = _Assembly(doc, moves)
    moved = []
    for each in moves:
        low, high = _chain(doc, list(each.path))[-1].GetRangeBox([0.0] * 3, [0.0] * 3)
        moved.append(Part(each.path, "", None, tuple(low), tuple(high)))
    parts = _near(doc.Occurrences, (), moved, look.ends_at)
    moving = [part for part in parts if look.group(part) is not None]
    small = [
        part
        for part in parts
        if max(b - a for a, b in zip(part.low, part.high, strict=True)) < _LONGEST + _WIDEST
        and any(part is each or _box_gap(part, each) < KEY for each in moving)
    ]
    # The nearest first: when the time runs out, those that matter most were looked at.
    small.sort(key=lambda part: min(_box_gap(part, each) for each in moving))
    checked, late = 0, 0
    blocked: list[dict[str, Any]] = []
    tighter: list[dict[str, Any]] = []
    for number, screw in enumerate(small):
        if time.monotonic() > look.ends_at:
            late = len(small) - number
            break
        if look.solid(screw)[1] is None:
            continue
        checked += 1
        mine = look.group(screw)
        key = look.key(screw, before=False)
        now = look.first(key, (p for p in parts if look.group(p) != mine), before=False)
        if now is None:
            continue
        around = parts
        if mine is not None:  # the screw moved too: what stood around it where it was
            key = look.key(screw, before=True)
            there = Part((), "", None, *_way(key))
            try:
                still = _near(doc.Occurrences, (), [there], look.ends_at)
            except TimeoutError:
                checked, late = checked - 1, len(small) - number
                break
            around = moving + [part for part in still if look.group(part) is None]
        was = look.first(key, (p for p in around if p.path != screw.path), before=True)
        said = {
            "screw": screw.name,
            "path": list(screw.path),
            "blocked_by": now[1].name,
            "room_mm": round(1000 * now[0], 1),
        }
        if was is None:
            blocked.append(said)
        elif now[0] < was[0] - _GRAZE:
            tighter.append({**said, "room_before_mm": round(1000 * was[0], 1)})
    return _told(checked, late, blocked, tighter, list(look.unread))


def _told(
    checked: int,
    late: int,
    blocked: list[dict[str, Any]],
    tighter: list[dict[str, Any]],
    unread: list[str],
) -> dict[str, Any]:
    reply: dict[str, Any] = {"screws_checked": checked, "newly_blocked": blocked[:_MOST_NAMED]}
    missed = []
    if not checked and not late:
        missed.append("no screw was found within 75 mm of the new place, so none was measured")
    if late:
        missed.append(
            f"time ran out ({MAX_SECONDS:g} s): {late} small parts nearby were not looked at, "
            "and some of them may be screws"
        )
    if unread:
        missed.append(f"could not be read: {', '.join(unread[:_MOST_NAMED])}")
    if missed:
        reply["not_checked"] = "; ".join(missed)
    if tighter:
        reply["already_blocked_now_less_room"] = tighter[:_MOST_NAMED]
    if blocked:
        names = ", ".join(
            f"{each['screw']} ({each['room_mm']:g} mm to {each['blocked_by']})"
            for each in blocked[:_MOST_NAMED]
        )
        reply["tell_the_user"] = (
            f"This move put a part in front of {len(blocked)} screw(s) that a key could reach "
            f"before: {names}. Name them, what is in the way and the room left, and that the "
            "75 mm long key is an assumption."
        )
    reply["measured_with"] = _MEASURED_WITH
    return reply


def after_move(
    doc: Any, places: list[tuple[Any, list[float]]], moved: dict[str, Any]
) -> dict[str, Any]:
    """The check for the reply ``moved`` of a move tool; ``places`` is its entry in the undo
    record: what moved, and from where. It never raises: the move is made, whatever comes here."""
    try:
        moves = []
        if path := moved.get("path"):
            was = places[0][1]  # in the subassembly's own file, the same for every copy
            for each in (path, *moved.get("also_moved", ())):
                chain = _chain(doc, each)
                moves.append(Move(tuple(each), _times(was, _matrix(chain[-2])), _matrix(chain[-1])))
        else:
            index = moved.get("component_index", moved.get("component"))
            for at, (part, was) in zip(
                moved.get("changed_components", [index]), places, strict=True
            ):
                moves.append(Move((at,), was, _matrix(part)))
        found = newly_blocked(doc, moves)
        if len(moved.get("also_moved", ())) != moved.get("also_moved_count", 0) or (
            "also_moved_note" in moved and "also_moved" not in moved
        ):
            missed = "not every other copy of the part was looked at"
            found["not_checked"] = "; ".join(filter(None, (found.get("not_checked"), missed)))
    except Exception as e:
        _logger.warning(f"Screw check after a move: {e}")
        found = {"not_checked": f"The screws nearby were NOT checked: {e}"}
    return {"screw_access": found} if found else {}
