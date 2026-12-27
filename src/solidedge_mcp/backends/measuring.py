"""What is measured between two faces, watched limits, and a size sought for a target.

Facts behind it, all measured on Solid Edge 2026 (27 Dec 2026):

* ``MeasureAngle`` answers E_FAIL as soon as one side is a round face or edge: it takes flat
  faces and straight edges only. ``MeasureDistance`` with SmartDistance gave 5 mm between a hole
  and the face it is drilled in, and 0 for a part inside a subassembly that was 90 mm away. So
  the angle and the centre distance are worked out here from the faces' own data.
* Solid Edge's own sensors are not used. One kept saying 60 mm, status up to date, when the gap
  was 55 after an edit in the part's own window, and one whose part was deleted stayed up to
  date too. ``Sensor.Delete`` breaks the whole collection, also after a reopen, and a sensor with
  an empty description makes every later save fail ("The server threw an exception").
* ``GoalSeek`` leaves the size changed when it cannot reach the target, and takes named sizes
  only. The search here puts everything back, and can move a face of an imported part.

Values are in the units a user reads: mm, degrees, mm3 and kg. Solid Edge gets metres.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple

from . import gaps, room, sync_edits
from .comutil import com_get, document_name, document_path, solid_models
from .constants import DocumentTypeConstants, GNTTypePropertyConstants, UnitTypeConstants
from .value_units import LENGTH_POWER

Vector = tuple[float, float, float]

UNITS = {"gap": "mm", "centres": "mm", "angle": "degrees", "volume": "mm3", "mass": "kg"}
_ASSEMBLIES = (
    DocumentTypeConstants.igAssemblyDocument,
    DocumentTypeConstants.igWeldmentAssemblyDocument,
)
#: Faces with a gap under this meet: 0.01 mm.
_TOUCHING = 1e-5
#: Directions closer than this (radians) are parallel: 0.006 degrees.
_PARALLEL = 1e-4


def is_assembly(doc: Any) -> bool:
    return com_get(doc, "Type") in _ASSEMBLIES


def _dot(a: Any, b: Any) -> float:
    return float(sum(x * y for x, y in zip(a, b, strict=True)))


def _cross(a: Vector, b: Vector) -> Vector:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


class _Side(NamedTuple):
    """A flat face (a point on it, its outward normal) or a round one (its axis)."""

    round: bool
    point: Vector
    along: Vector


def _side(face: Any, matrix: list[float] | None) -> _Side | None:
    shape = face.Geometry
    kind = com_get(shape, "Type")
    if kind == GNTTypePropertyConstants.igCylinder:
        point, along, _ = shape.GetCylinderData([0.0] * 3, [0.0] * 3)
    elif kind == GNTTypePropertyConstants.igPlane:
        point = shape.GetPlaneData([0.0] * 3, [0.0] * 3)[0]
        along = sync_edits.face_normal(face)  # the plane's own normal can point inwards
    else:
        return None
    if matrix is not None:
        rows = (matrix[0:3], matrix[4:7], matrix[8:11])

        def turned(v: Any) -> list[float]:
            return [sum(v[k] * rows[k][axis] for k in range(3)) for axis in range(3)]

        point = [value + matrix[12 + axis] for axis, value in enumerate(turned(point))]
        along = turned(along)
    size = math.hypot(*along)
    return _Side(
        kind == GNTTypePropertyConstants.igCylinder,
        (float(point[0]), float(point[1]), float(point[2])),
        (along[0] / size, along[1] / size, along[2] / size),
    )


def _placed_side(doc: Any, path: list[int] | None, face_id: int) -> _Side | None:
    if not path:
        return _side(gaps._part_face(doc, face_id), None)
    chain = gaps._chain(doc, path)
    # A SubOccurrence's matrix is in the top assembly's coordinates already.
    matrix = [float(value) for value in chain[-1].GetMatrix([0.0] * 16)]
    part = com_get(chain[-1], "SubOccurrenceDocument" if len(path) > 1 else "OccurrenceDocument")
    return _side(gaps._part_face(part, face_id), matrix)


def _compare(a: _Side, b: _Side) -> dict[str, Any]:
    """The angle between two faces and the distance between their centre lines or planes."""
    cosine = max(-1.0, min(1.0, _dot(a.along, b.along)))
    across = math.hypot(*_cross(a.along, b.along))
    between: Vector = (b.point[0] - a.point[0], b.point[1] - a.point[1], b.point[2] - a.point[2])
    angle = math.atan2(across, abs(cosine))
    if a.round != b.round:  # an axis and a plane
        angle = math.pi / 2 - angle
        normal = b.along if a.round else a.along
        if angle > _PARALLEL:
            return {"angle_degrees": math.degrees(angle)}
        return {"angle_degrees": 0.0, "centre_distance": abs(_dot(between, normal))}
    if across <= _PARALLEL:
        along = _dot(between, a.along)
        if not a.round:
            return {"angle_degrees": 0.0, "plane_distance": abs(along)}
        delta = [between[k] - along * a.along[k] for k in range(3)]
        return {
            "angle_degrees": 0.0,
            "centre_distance": math.hypot(*delta),
            "centre_delta": delta,
        }
    found: dict[str, Any] = {"angle_degrees": math.degrees(angle)}
    if a.round:
        found["centre_distance"] = abs(_dot(between, _cross(a.along, b.along))) / across
    else:
        # Two outward normals that differ by 60 degrees make a corner of 120.
        found["corner_degrees"] = 180.0 - math.degrees(math.acos(cosine))
    return found


def between(
    doc: Any,
    path_a: list[int] | None,
    path_b: list[int] | None,
    face_id_a: int = -1,
    face_id_b: int = -1,
) -> dict[str, Any]:
    """The closest gap; between two faces also their angle and centre distance."""
    if is_assembly(doc):
        if path_a and face_id_a >= 0 and not path_b:
            return room.in_front(doc, path_a, face_id_a)
        if not path_a or not path_b:
            raise ValueError("In an assembly give path_a and path_b, one per part.")
        reply = gaps.placed_gap(doc, path_a, path_b, face_id_a, face_id_b)
    else:
        if path_a or path_b or face_id_a < 0 or face_id_b < 0:
            raise ValueError("In a part give face_id_a and face_id_b, and no paths.")
        reply = gaps.face_gap(doc, face_id_a, face_id_b)
    if face_id_a >= 0 and face_id_b >= 0:
        sides = [
            _placed_side(doc, path, face_id)
            for path, face_id in ((path_a, face_id_a), (path_b, face_id_b))
        ]
        if sides[0] is None or sides[1] is None:
            reply["note"] = "No angle or centre distance: a face is neither flat nor a cylinder."
        else:
            reply.update(_compare(sides[0], sides[1]))
            if reply["distance"] > _TOUCHING:
                reply.pop("corner_degrees", None)  # the faces share no corner
    return reply


def _volume(doc: Any) -> float:
    solids = solid_models(doc)
    if not solids:
        raise ValueError("There is no solid to take the volume of. Open the part file.")
    return float(sum(model.Body.Volume for _, model in solids))


def material_density(doc: Any) -> float:
    """The density (kg/m3) of the material the open part has; 0 when it has none."""
    from .query._variables import VariablesMixin  # as in _variable

    found = VariablesMixin._find_variable(com_get(doc, "Variables"), "PhysicalProperties_Density")
    density = com_get(found, "Value", 0)
    return float(density) if type(density) in (int, float) and density > 0 else 0.0


def _variable(doc: Any, name: str) -> Any:
    from .query._variables import VariablesMixin  # imported here: that package imports this module

    found = VariablesMixin._find_variable(doc.Variables, name) if name else None
    if found is None:
        raise ValueError(
            f"There is no size '{name}' here. manage_variable, action query, lists the sizes of "
            "the open file; an imported part has none, so give faces."
        )
    return found


def _size_unit(variable: Any) -> tuple[str, float]:
    """The unit a size is read in, and what to multiply Solid Edge's value by."""
    unit = com_get(variable, "UnitsType")
    if unit == UnitTypeConstants.igUnitAngle:
        return "degrees", 180.0 / math.pi
    power = LENGTH_POWER.get(unit, 0)
    return ("", "mm", "mm2", "mm3")[power], 1000.0**power


def _value(
    doc: Any,
    of: str,
    path_a: list[int] | None = None,
    path_b: list[int] | None = None,
    face_id_a: int = -1,
    face_id_b: int = -1,
    size: str = "",
) -> float:
    match of:
        case "gap" | "centres" | "angle":
            found = between(doc, path_a, path_b, face_id_a, face_id_b)
            if of == "gap":
                if found["distance"] is None:
                    raise ValueError(found["note"])
                return float(found["distance"]) * 1000
            key = "angle_degrees" if of == "angle" else "centre_distance"
            if key not in found:
                raise ValueError(
                    "An angle needs two faces, each flat or a cylinder."
                    if of == "angle"
                    else "A centre distance needs two parallel cylinders, or a cylinder that "
                    "runs parallel to a flat face. Give face_id_a and face_id_b."
                )
            return float(found[key]) * (1 if of == "angle" else 1000)
        case "volume":
            return _volume(doc) * 1e9
        case "mass":
            density = material_density(doc)
            if not density:
                raise ValueError(
                    "This part has no material, so it has no weight. Ask which material it is, "
                    "set it with manage_material, action set, then try again."
                )
            return _volume(doc) * density
        case "size":
            variable = _variable(doc, size)
            return float(variable.Value) * _size_unit(variable)[1]
        case _:
            raise ValueError(f"Unknown 'of': {of}.")


# ── Watches ──────────────────────────────────────────────────────

#: A limit is broken only past this: the noise of a measurement.
_NOISE = 1e-6
#: A watch that takes longer to measure (seconds) is not measured after every change.
_SLOW = 3.0
_MOST_WATCHES = 20


@dataclass
class _Watch:
    name: str
    of: str
    unit: str
    doc: Any
    at_least: float | None
    at_most: float | None
    # Names down the tree, not indexes: an index is another part once one before it is deleted.
    parts: tuple[tuple[str, ...], tuple[str, ...]]
    faces: tuple[int, int]
    size: str
    state: str = "ok"
    now: float | None = None
    why: str = ""
    automatic: bool = True

    def limit(self) -> str:
        said = [
            f"{word} {value:g} {self.unit}".strip()
            for word, value in (("at least", self.at_least), ("at most", self.at_most))
            if value is not None
        ]
        return " and ".join(said)

    def said(self) -> dict[str, Any]:
        reply: dict[str, Any] = {
            "watch": self.name,
            "state": self.state,
            "of": self.of,
            "limit": self.limit(),
        }
        if self.now is not None:
            reply.update(now=round(self.now, 4), unit=self.unit)
        if self.why:
            reply["why"] = self.why
        if not self.automatic:
            reply["checked"] = "only when you ask (measure, type watches): it is slow to measure"
        return reply


_watches: list[_Watch] = []


def _key(doc: Any) -> str:
    return document_path(doc) or document_name(doc)


def _names(doc: Any, path: list[int] | None) -> tuple[str, ...]:
    return tuple(str(each.Name) for each in gaps._chain(doc, path)) if path else ()


def _path(doc: Any, names: tuple[str, ...]) -> list[int]:
    path: list[int] = []
    collection = doc.Occurrences if names else None
    for name in names:
        items = sync_edits._items(collection)
        at = next((k for k, each in enumerate(items) if str(each.Name) == name), None)
        if at is None:
            raise LookupError(f"{name} is not in the assembly any more")
        path.append(at)
        collection = com_get(items[at], "SubOccurrences")
    return path


def _measure_watch(watch: _Watch) -> None:
    try:
        now = _value(
            watch.doc,
            watch.of,
            _path(watch.doc, watch.parts[0]),
            _path(watch.doc, watch.parts[1]),
            *watch.faces,
            watch.size,
        )
    except Exception as error:
        watch.state, watch.now = "cannot be measured", None
        watch.why = (
            str(error)
            if isinstance(error, (LookupError, ValueError))
            else ("Solid Edge could not measure it any more")
        )
        return
    watch.now, watch.why = now, ""
    low = watch.at_least is not None and now < watch.at_least - _NOISE
    high = watch.at_most is not None and now > watch.at_most + _NOISE
    watch.state = "broken" if low or high else "ok"


def add_watch(
    doc: Any,
    name: str,
    of: str,
    at_least: float | None,
    at_most: float | None,
    path_a: list[int] | None = None,
    path_b: list[int] | None = None,
    face_id_a: int = -1,
    face_id_b: int = -1,
    size: str = "",
) -> dict[str, Any]:
    if at_least is None and at_most is None:
        raise ValueError("Give at_least, at_most or both: the limit to watch.")
    if not name.strip():
        raise ValueError("Give the watch a name.")
    if len(_watches) >= _MOST_WATCHES:
        raise ValueError(f"There are {_MOST_WATCHES} watches already. Remove one with unwatch.")
    unit = _size_unit(_variable(doc, size))[0] if of == "size" else UNITS.get(of, "")
    watch = _Watch(
        name.strip(),
        of,
        unit,
        doc,
        at_least,
        at_most,
        (_names(doc, path_a), _names(doc, path_b)),
        (face_id_a, face_id_b),
        size,
    )
    started = time.monotonic()
    # Measured here once as asked, so that a wrong part or face is refused and not watched.
    _value(doc, of, path_a, path_b, face_id_a, face_id_b, size)
    watch.automatic = time.monotonic() - started <= _SLOW
    _measure_watch(watch)
    _watches[:] = [
        each for each in _watches if (_key(each.doc), each.name) != (_key(doc), watch.name)
    ] + [watch]
    return {
        "status": "watching",
        **watch.said(),
        "note": (
            "Measured again after every change made here; a broken limit comes back as "
            "watch_warnings. It lasts for this session and is not saved in the file."
        ),
    }


def list_watches() -> dict[str, Any]:
    for watch in _watches:
        _measure_watch(watch)
    return {"watches": [watch.said() for watch in _watches], "count": len(_watches)}


def remove_watch(name: str) -> dict[str, Any]:
    kept = [each for each in _watches if each.name.lower() != name.strip().lower()]
    if len(kept) == len(_watches):
        known = ", ".join(each.name for each in _watches) or "none"
        raise ValueError(f"There is no watch '{name}'. The watches are: {known}.")
    _watches[:] = kept
    return {"status": "removed", "watch": name}


def forget(doc: Any = None) -> dict[str, Any]:
    """Drop the watches on ``doc`` (it is closing) or on every document, and say which."""
    key = None if doc is None else _key(doc)
    gone = [each for each in _watches if key is None or _key(each.doc) == key]
    _watches[:] = [each for each in _watches if each not in gone]
    return {"watches_ended": [each.name for each in gone]} if gone else {}


def warnings() -> dict[str, Any]:
    """What the last change did to the watches, for the reply of the tool that made it."""
    news = []
    for watch in _watches:
        if not watch.automatic:
            continue
        state, before = watch.state, watch.now
        _measure_watch(watch)
        moved = watch.now is not None and before is not None and abs(watch.now - before) > _NOISE
        if watch.state != state or (watch.state == "broken" and moved):
            told = watch.said()
            if before is not None and moved:
                told["before"] = round(before, 4)
            news.append(told)
    if not news:
        return {}
    bad = any(each["state"] != "ok" for each in news)
    return {
        "watch_warnings": news,
        "watch_note": (
            "This change broke a limit the user asked to watch. Say so first in your reply, with "
            "the value now and the limit, and offer to undo the change."
            if bad
            else "A watched limit is kept again. Say so."
        ),
    }


# ── Goal seek ────────────────────────────────────────────────────

_MOST_TRIES = 25
_MOST_SECONDS = 90.0
#: How close is there: 0.001 mm or degree; a hundred thousandth of a volume or a mass.
_CLOSE = 1e-3
_CLOSE_PART = 1e-5


class _NotReached(RuntimeError):
    """The search ended without the target."""


def _seek(
    read: Callable[[], float],
    put: Callable[[float], None],
    start: float,
    step: float,
    target: float,
    close: float,
    lowest: float | None,
) -> tuple[float, int]:
    """Secant steps, held between the two sides of the target once both are known."""
    ends_at = time.monotonic() + _MOST_SECONDS
    x0, f0 = start, read()
    x1 = start + step
    nearest = f0
    sides: dict[bool, float] = {f0 > target: x0}
    for tries in range(1, _MOST_TRIES + 1):
        if time.monotonic() > ends_at or abs(x1 - x0) < 1e-9:
            break
        try:
            put(x1)
            f1 = read()
        except Exception:  # the shape cannot take it: go half as far
            x1 = (x0 + x1) / 2
            continue
        if abs(f1 - target) <= close:
            return x1, tries
        if abs(f1 - f0) <= close * 1e-4:
            raise _NotReached("Changing this does not change what is measured.")
        if abs(f1 - target) < abs(nearest - target):
            nearest = f1
        sides[f1 > target] = x1
        x2 = x1 + (target - f1) * (x1 - x0) / (f1 - f0)
        if len(sides) == 2 and not min(sides.values()) < x2 < max(sides.values()):
            x2 = sum(sides.values()) / 2
        if lowest is not None and x2 <= lowest:
            x2 = (x1 + lowest) / 2
        x0, f0, x1 = x1, f1, x2
    raise _NotReached(f"The closest that could be reached is {nearest:.4g}.")


def goal_seek(
    doc: Any,
    of: str,
    target: float,
    name: str = "",
    face_id: int = -1,
    face_id_a: int = -1,
    face_id_b: int = -1,
) -> dict[str, Any]:
    """Change one size, or move one flat face, until the measured value is the target."""
    from .variants import _failed_features  # imported here: it imports sync_edits as well

    if is_assembly(doc):
        raise ValueError("Goal seek works in a part: open the part file, then try again.")
    if of not in UNITS:
        raise ValueError(f"'of' is one of {', '.join(UNITS)}.")
    if target < 0 or (target == 0 and of in ("volume", "mass")):
        raise ValueError(f"A target of {target:g} {UNITS[of]} cannot be.")
    if bool(name) == (face_id >= 0):
        raise ValueError(
            "Give one thing to change: name (a size of the part) or face_id (a flat face to "
            "move, for an imported part)."
        )

    def read() -> float:
        return _value(doc, of, None, None, face_id_a, face_id_b)

    was = read()
    before = sync_edits._state(doc)
    close = _CLOSE if of in ("gap", "centres", "angle") else abs(target) * _CLOSE_PART
    unit = UNITS[of]
    if abs(was - target) <= close:
        return {"status": "already_there", "of": of, "now": was, "unit": unit}

    moves = 0
    if name:
        variable = _variable(doc, name)
        formula = com_get(variable, "Formula", "")
        if formula:
            raise ValueError(f"{name} follows a formula ({formula}). Seek with a size in it.")
        start = float(variable.Value)
        size_unit, scale = _size_unit(variable)
        failed = _failed_features(doc)

        def put(value: float) -> None:
            variable.Value = value
            if _failed_features(doc) - failed:
                raise ValueError("a feature fails at this size")

        def back() -> None:
            variable.Value = start

        step, lowest = (abs(start) or 1e-3) * 0.01, (0.0 if start > 0 else None)
    else:
        side = _side(gaps._part_face(doc, face_id), None)
        if side is None or side.round:
            raise ValueError("Only a flat face can be moved for a target. Give another face_id.")
        start, step, lowest = 0.0, 1e-4, None
        at = 0.0

        def put(value: float) -> None:
            nonlocal at, moves
            # Only this face: the live rules would move the opposite one of a symmetric part too.
            sync_edits.move_face(doc, 0, value - at, side.along, True, face_id)
            at, moves = value, moves + 1

        def back() -> None:
            if moves:
                sync_edits.join_moves(doc, moves)
                sync_edits.undo(doc)

    try:
        found, tries = _seek(read, put, start, step, target, close, lowest)
    except Exception as error:
        back()
        now = sync_edits._state(doc)
        same = sync_edits._same_state(now, before)
        reply: dict[str, Any] = {
            "error": f"{target:g} {unit} was not reached. {error}",
            "was": was,
            "unit": unit,
            "as_before": same,
        }
        if not same:
            reply["note"] = (
                "The part is NOT exactly as it was before. Say so, and offer to open the file "
                "again without saving."
            )
        return reply

    reply = {
        "status": "reached",
        "of": of,
        "wanted": target,
        "now": read(),
        "was": was,
        "unit": unit,
        "tries": tries,
    }
    if name:
        reply["changed"] = {
            "size": name,
            "from": round(start * scale, 6),
            "to": round(found * scale, 6),
            "unit": size_unit,
        }
        reply["undo"] = "manage_variable, action set, with the old value."
    else:
        sync_edits.join_moves(doc, moves)
        reply["changed"] = {
            "face_id": face_id,
            "moved_out_mm": round(found * 1000, 6),
        }
        reply["undo"] = "undo_redo, action undo, moves the face back."
    after = sync_edits._state(doc)
    if before and after and before[1] != after[1]:
        reply["note"] = (
            f"The part has {after[1]} faces now (was {before[1]}): a hole, a round or a face came "
            "or went. Look at it, and say so."
        )
    return reply
