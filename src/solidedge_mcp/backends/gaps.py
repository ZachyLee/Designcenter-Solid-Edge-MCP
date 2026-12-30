"""The closest gap between placed parts, and a straight move that stops at a hit.

Facts behind it, all measured on Solid Edge 2026 (25 Dec 2026):

* ``MinimumDistance`` takes a top-level occurrence as it is. A part inside a
  subassembly has to be given as ``SubOccurrence.Reference``: the SubOccurrence
  itself and a whole subassembly answer E_FAIL, and ``ThisAsOccurrence`` gave a
  gap 0.56 mm off, because it leaves out where the subassembly is placed.
* ``AssemblyDocument.DragComponentTranslation`` is not used. With collision
  detection on it looks only at the end position (a pin went through a 20 mm
  block with no hit), and on a hit it moved the part twice the distance.
* ``MinimumDistance`` also answers E_FAIL when one of the parts is inactive, as big assemblies
  are often saved; the clash check does not mind (27 Dec 2026). ``Occurrence.Activate`` at the
  top level wakes the part, or all that a subassembly holds (60 parts in 0.8 s). Of a
  subassembly it reads True also when the parts inside are inactive, so the state before
  cannot be read, nor put back.
* Two parts that touch have gap 0 and no interference, so the gap alone cannot
  tell a part that slides along its neighbour from one that is pushed into it.

All lengths here are metres, as in every backend.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from . import placement_undo
from .comutil import com_get
from .errors import com_hresult
from .invoke import IN, OUT, VT_ARRAY, VT_BYREF, VT_DISPATCH, VT_I4, VT_VARIANT, invoke_method

Vector = tuple[float, float, float]

#: A gap under this is contact: 0.01 mm.
CONTACT = 1e-5
#: How long a move may look for a hit. Well under the 120 s limit of one call.
MAX_SECONDS = 60.0
#: How many places along the way are checked against the parts that touch at the start.
SLIDE_CHECKS = 50
#: ... but never closer together than this: 0.5 mm.
SLIDE_STEP = 5e-4
#: More placed parts than this take minutes to read.
MAX_PARTS = 1000

#: AssemblyDocument.CheckInterference up to NumInterferences, with two sets of parts.
_CLASH_TYPES = (
    (VT_I4, IN),
    (VT_ARRAY | VT_DISPATCH, IN),
    (VT_BYREF | VT_I4, OUT),
    (VT_VARIANT, IN),
    (VT_VARIANT, IN),
    (VT_ARRAY | VT_DISPATCH, IN),
    *((VT_VARIANT, IN),) * 3,
    (VT_BYREF | VT_VARIANT, OUT),
)
#: What MinimumDistance answers for an inactive part.
_E_FAIL = 0x80004005
_MOST_NAMED = 10
#: InterferenceComparisonConstants.seInterferenceComparisonSet1vsSet2.
_SET1_VS_SET2 = 1
#: InterferenceStatusConstants: no, confirmed, probable, confirmed and probable interference.
_CLASH_STATUS = (1, 2, 3, 4)


class Part(NamedTuple):
    """One placed part: where it is, and the object Solid Edge measures with."""

    path: tuple[int, ...]
    name: str
    shape: Any
    low: Vector
    high: Vector

    def said(self) -> dict[str, Any]:
        return {"name": self.name, "path": list(self.path)}


def _chain(doc: Any, path: list[int]) -> list[Any]:
    """The occurrences from the top level down to ``path`` (0-based indexes down the tree)."""
    chain: list[Any] = []
    collection = doc.Occurrences
    for step in path:
        if collection is None or not 0 <= step < collection.Count:
            chain = []
            break
        chain.append(collection.Item(step + 1))
        collection = com_get(chain[-1], "SubOccurrences")
    if not chain:
        raise ValueError(f"The assembly has nothing at path {list(path)}.")
    return chain


def _parts(item: Any, path: tuple[int, ...], found: list[Part]) -> list[Part]:
    """Every part under ``item``, or ``item`` itself when it is a part."""
    inside = com_get(item, "SubOccurrences")
    count = com_get(inside, "Count", 0)
    if type(count) is int and count > 0:
        for at in range(count):
            _parts(inside.Item(at + 1), (*path, at), found)
        return found
    if len(found) >= MAX_PARTS:
        raise ValueError(
            f"More than {MAX_PARTS} placed parts: measuring them all would block Solid Edge "
            "for minutes. Open the subassembly on its own, or name two parts by path."
        )
    low, high = item.GetRangeBox([0.0] * 3, [0.0] * 3)
    shape = item if len(path) == 1 else item.Reference
    found.append(Part(path, str(item.Name), shape, tuple(low), tuple(high)))
    return found


def _box_gap(a: Part, b: Part) -> float:
    """The gap between two range boxes: the real gap is never smaller."""
    return math.hypot(
        *(max(b.low[k] - a.high[k], a.low[k] - b.high[k], 0.0) for k in range(3)),
    )


def _measure(doc: Any, a: Any, b: Any) -> tuple[float, list[float], list[float]]:
    # MinimumDistance(Element1, Element2) answers the distance and the point on each side.
    distance, point1, point2 = doc.MinimumDistance(a, b)
    return float(distance), [float(v) for v in point1], [float(v) for v in point2]


def _measure_parts(
    doc: Any, a: tuple[Any, Part], b: tuple[Any, Part], woken: dict[int, str]
) -> tuple[float, list[float], list[float]]:
    """``_measure`` for placed parts; wakes the inactive ones. ``woken`` names them, once each."""
    try:
        return _measure(doc, a[0], b[0])
    except Exception as e:
        asleep = {part.path[0] for _, part in (a, b)} - woken.keys()
        if com_hresult(e) != _E_FAIL or not asleep:
            raise
    for at in sorted(asleep):
        occurrence = doc.Occurrences.Item(at + 1)
        woken[at] = str(occurrence.Name)
        occurrence.Activate = True
    return _measure(doc, a[0], b[0])


def _told(woken: dict[int, str]) -> dict[str, Any]:
    if not woken:
        return {}
    return {
        "activated": list(woken.values())[:_MOST_NAMED],
        "activated_count": len(woken),
        "activated_note": (
            "Solid Edge measures active parts only, so these were made active. "
            "No shape or place changed."
        ),
    }


def _placed_face(doc: Any, path: list[int], face_id: int) -> Any:
    """A face of a placed part as a reference the assembly can measure to."""
    chain = _chain(doc, path)
    documents = [
        com_get(each, "SubOccurrenceDocument" if depth else "OccurrenceDocument")
        for depth, each in enumerate(chain)
    ]
    found = _part_face(documents[-1], face_id)
    # From the part up: each assembly on the way makes a reference to the one below it.
    for depth in range(len(chain) - 1, -1, -1):
        owner = documents[depth - 1] if depth else doc
        placed = chain[depth].ThisAsOccurrence if depth else chain[depth]
        found = owner.CreateReference(placed, found)
    return found


def _part_face(part: Any, face_id: int) -> Any:
    if com_get(com_get(part, "Models"), "Count", 0) == 0:
        raise ValueError("That part has no solid in it.")
    body = part.Models.Item(1).Body
    try:
        face = body.GetFaceByFaceID(face_id)
    except Exception:  # E_INVALIDARG for an id the body does not have
        face = None
    if face is None:
        raise ValueError(f"The part has no face with id {face_id}: query_body gives the ids.")
    return face


def face_gap(part: Any, face_id_a: int, face_id_b: int) -> dict[str, Any]:
    """The closest gap between two faces of one open part."""
    distance, point1, point2 = _measure(
        part, _part_face(part, face_id_a), _part_face(part, face_id_b)
    )
    return {"distance": distance, "point1": point1, "point2": point2}


def placed_gap(
    doc: Any, path_a: list[int], path_b: list[int], face_id_a: int = -1, face_id_b: int = -1
) -> dict[str, Any]:
    """The closest gap between two placed parts, subassemblies or faces of placed parts."""
    shorter = min(len(path_a), len(path_b))
    if path_a[:shorter] == path_b[:shorter] and (face_id_a < 0 or face_id_b < 0):
        raise ValueError("path_a and path_b are the same part, or one is inside the other.")

    def side(path: list[int], face_id: int) -> tuple[list[Part], Any]:
        parts = _parts(_chain(doc, path)[-1], tuple(path), [])
        if face_id < 0:
            return parts, None
        if len(parts) != 1 or parts[0].path != tuple(path):
            raise ValueError("A face_id needs the path of one part, not of a subassembly.")
        return parts, _placed_face(doc, path, face_id)

    parts_a, face_a = side(path_a, face_id_a)
    parts_b, face_b = side(path_b, face_id_b)
    # Nearest boxes first: once a box is further away than the best gap, so is every later part.
    pairs = sorted(((_box_gap(a, b), a, b) for a in parts_a for b in parts_b), key=lambda p: p[0])
    best: tuple[float, list[float], list[float]] | None = None
    ends = pairs[0][1:]
    woken: dict[int, str] = {}
    for apart, a, b in pairs:
        if best is not None and apart >= best[0]:
            break
        now = _measure_parts(
            doc,
            (a.shape if face_a is None else face_a, a),
            (b.shape if face_b is None else face_b, b),
            woken,
        )
        if best is None or now[0] < best[0]:
            best, ends = now, (a, b)
    assert best is not None  # both sides have a part
    return {
        "distance": best[0],
        "point1": best[1],
        "point2": best[2],
        "part_a": ends[0].said(),
        "part_b": ends[1].said(),
        **_told(woken),
    }


def _clashes(doc: Any, moving: list[Part], others: list[Part]) -> bool:
    status, count = invoke_method(
        doc,
        "CheckInterference",
        _CLASH_TYPES,
        len(moving),
        [part.shape for part in moving],
        0,
        _SET1_VS_SET2,
        len(others),
        [part.shape for part in others],
        False,
        0,
        0,
        0,
    )
    if int(status) not in _CLASH_STATUS:
        raise RuntimeError(f"Solid Edge gave no valid clash result (status {status}).")
    return int(count) > 0


def _in_the_way(moving: list[Part], other: Part, travel: Vector) -> bool:
    """Whether the boxes of the moving parts pass the box of ``other``."""
    return any(
        all(
            part.low[k] + min(travel[k], 0.0) - CONTACT <= other.high[k]
            and part.high[k] + max(travel[k], 0.0) + CONTACT >= other.low[k]
            for k in range(3)
        )
        for part in moving
    )


def move_until_hit(
    doc: Any, component_index: int, travel: Vector, ignore: list[int] | None = None
) -> dict[str, Any]:
    """Move a component along ``travel``, no further than its length, until it touches a part.

    A part that is clear at the start is found by its gap: a step as long as the smallest gap
    can never jump over anything. A part that touches at the start has gap 0 all the way along,
    so it is checked for a clash at even steps, and the place where the clash begins is halved
    down to ``CONTACT``. ``ignore`` holds the indexes of components to pass by: a bolted part
    is held by its own screws, which in many assemblies are components like any other.
    """
    furthest = math.hypot(*travel)
    if furthest == 0:
        raise ValueError("Give dx, dy, dz: the direction, and how far the part may go at most.")
    along = tuple(value / furthest for value in travel)

    def placed(start: list[float], distance: float) -> list[float]:
        return [*start[:12], *(start[12 + k] + along[k] * distance for k in range(3)), *start[15:]]

    moving = _parts(_chain(doc, [component_index])[0], (component_index,), [])
    reply = _until_hit(
        doc,
        component_index,
        moving,
        furthest,
        placed,
        lambda part: _in_the_way(moving, part, travel),
        ignore,
    )
    return {**reply, "delta": [value * reply["distance"] for value in along]}


def turned(matrix: list[float], point: Vector, axis: Vector, angle: float) -> list[float]:
    """``matrix`` turned by ``angle`` (radians, right-handed) about the line through ``point``."""
    cos, sin = math.cos(angle), math.sin(angle)

    def turn(v: list[float]) -> list[float]:
        along = sum(a * b for a, b in zip(axis, v, strict=True)) * (1 - cos)
        x, y, z = axis
        across = (y * v[2] - z * v[1], z * v[0] - x * v[2], x * v[1] - y * v[0])
        return [v[k] * cos + across[k] * sin + axis[k] * along for k in range(3)]

    place = turn([matrix[12 + k] - point[k] for k in range(3)])
    rows = [value for at in (0, 4, 8) for value in (*turn(matrix[at : at + 3]), matrix[at + 3])]
    return [*rows, *(place[k] + point[k] for k in range(3)), matrix[15]]


def turn_until_hit(
    doc: Any,
    component_index: int,
    point: Vector,
    axis: Vector,
    angle: float,
    ignore: list[int] | None = None,
) -> dict[str, Any]:
    """Turn a component about a line, by at most ``angle`` radians, until it touches a part.

    The way of the point furthest from the line is the distance: no point goes further, so a
    step as long as the smallest gap cannot jump over anything here either.
    """
    if angle == 0:
        raise ValueError("Give an angle: the way to turn, and how far the part may turn at most.")
    moving = _parts(_chain(doc, [component_index])[0], (component_index,), [])

    corners = [
        (x, y, z)
        for part in moving
        for x in (part.low[0], part.high[0])
        for y in (part.low[1], part.high[1])
        for z in (part.low[2], part.high[2])
    ]
    along = [sum((c[k] - point[k]) * axis[k] for k in range(3)) for c in corners]
    middle = (min(along) + max(along)) / 2
    on_axis = [[point[k] + at * axis[k] for k in range(3)] for at in along]
    radius = max(math.dist(c, foot) for c, foot in zip(corners, on_axis, strict=True))
    # Whatever the angle, the parts stay in this ball around a point of the axis.
    x, y, z = (point[k] + middle * axis[k] for k in range(3))
    ball = max(math.dist(c, (x, y, z)) for c in corners) + CONTACT
    around = Part((), "", None, (x - ball, y - ball, z - ball), (x + ball, y + ball, z + ball))
    way = math.copysign(1.0, angle) / radius

    reply = _until_hit(
        doc,
        component_index,
        moving,
        abs(angle) * radius,
        lambda start, distance: turned(start, point, axis, distance * way),
        lambda part: _box_gap(around, part) == 0,
        ignore,
    )
    if "checked_every" in reply:
        reply["checked_every_degrees"] = math.degrees(reply.pop("checked_every") / radius)
    turn = round(math.degrees(reply.pop("distance") * way), 6)
    return {**reply, "angle_degrees": turn}


def _until_hit(
    doc: Any,
    component_index: int,
    moving: list[Part],
    furthest: float,
    placed: Callable[[list[float], float], list[float]],
    near: Callable[[Part], bool],
    ignore: list[int] | None,
) -> dict[str, Any]:
    """Move along the way of ``placed(start matrix, distance)`` until a hit, see above."""
    occurrence = _chain(doc, [component_index])[0]
    others: list[Part] = []
    for at in range(doc.Occurrences.Count):
        if at != component_index and at not in (ignore or ()):
            _parts(doc.Occurrences.Item(at + 1), (at,), others)
    others = [part for part in others if near(part)]

    start = [float(value) for value in occurrence.GetMatrix([0.0] * 16)]
    ends_at = time.monotonic() + MAX_SECONDS

    def place(distance: float) -> None:
        occurrence.PutMatrix(placed(start, distance), True)

    # Linked parts go along at each step, and drift far away in many. So they do not count as a
    # hit, all go home after the trials, and the real move is made in one.
    around = placement_undo.neighbours(occurrence, doc.Occurrences)
    along: set[int] = set()

    def staying(parts: list[Part]) -> list[Part]:
        if around:
            along.update(around.strayed())
        return [part for part in parts if part.path[0] not in along]

    woken: dict[int, str] = {}

    def gap(part: Part) -> float:
        return min(
            _measure_parts(doc, (each.shape, each), (part.shape, part), woken)[0] for each in moving
        )

    moved = 0.0
    early = False
    hit: list[Part] = []
    gaps: dict[tuple[int, ...], float] = {}
    unread: list[Part] = []
    try:
        for part in others:
            try:
                gaps[part.path] = gap(part)
            except Exception:  # a part with no solid in it, say
                unread.append(part)
        others = [part for part in others if part not in unread]
        touching = [part for part in others if gaps[part.path] < CONTACT]
        overlapping = [part for part in touching if _clashes(doc, moving, [part])]
        sliding = [part for part in touching if part not in overlapping]
        clear = [part for part in others if part not in touching]

        # least[path]: the gap is at least this, from the last measurement less the way since.
        least = {part.path: gaps[part.path] for part in clear}
        if not clear:
            moved = furthest
        while moved < furthest:
            if time.monotonic() > ends_at:
                early = True
                break
            nearest = math.inf
            for part in sorted(clear, key=lambda each: least[each.path]):
                if least[part.path] >= nearest:
                    break
                least[part.path] = gap(part)
                nearest = min(nearest, least[part.path])
            if nearest < CONTACT:
                here = staying(clear)
                if len(here) == len(clear):
                    break
                clear = here
                continue
            step = min(nearest, furthest - moved)
            moved += step
            place(moved)
            least = {path: value - step for path, value in least.items()}

        sliding = staying(sliding)
        checks = max(1, min(SLIDE_CHECKS, math.ceil(moved / SLIDE_STEP))) if sliding else 0
        free, way = 0.0, moved
        for at in range(1, checks + 1):
            if time.monotonic() > ends_at:
                early, moved = True, free
                break
            place(way * at / checks)
            if _clashes(doc, moving, sliding):
                here = staying(sliding)
                if len(here) < len(sliding):
                    sliding = here
                    if not (sliding and _clashes(doc, moving, sliding)):
                        free = way * at / checks
                        continue
                blocked = way * at / checks
                while blocked - free > CONTACT:
                    middle = (free + blocked) / 2
                    place(middle)
                    if _clashes(doc, moving, sliding):
                        blocked = middle
                    else:
                        free = middle
                place(blocked)
                hit = [part for part in sliding if _clashes(doc, moving, [part])]
                moved, early = free if free > CONTACT else 0.0, False
                break
            free = way * at / checks
        if not hit:
            place(moved)
            hit = [part for part in clear if least[part.path] < CONTACT and gap(part) < CONTACT]
    finally:
        # Back to the start first, so that undo remembers where the part was.
        left: list[str] = []
        if around:
            left = around.home()
        else:
            place(0.0)
    if moved > 0:
        placement_undo.remember(doc, occurrence, around=around)
        place(moved)

    reply: dict[str, Any] = {
        "status": "hit" if hit else "stopped_early" if early else "no_hit",
        "component_index": component_index,
        "distance": moved,
        "touched": [part.said() for part in hit],
        **_told(woken),
    }
    if left and not moved:  # else the answer names them as moved along
        reply["not_put_back"] = left
    if along - {component_index}:
        reply["went_along_not_checked"] = [
            str(doc.Occurrences.Item(at + 1).Name) for at in sorted(along - {component_index})
        ]
    if sliding:
        reply["touching_at_start"] = [part.said() for part in sliding]
        reply["checked_every"] = way / checks
    if overlapping:
        reply["overlapping_at_start_not_checked"] = [part.said() for part in overlapping]
    if unread:
        reply["could_not_be_checked"] = [part.said() for part in unread]
    if early:
        reply["note"] = (
            f"Stopped after {MAX_SECONDS:g} s with nothing hit so far. The part is where it got "
            "to; call again to go on from there."
        )
    return reply
