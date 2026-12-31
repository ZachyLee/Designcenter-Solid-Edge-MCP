"""The wall a cut would leave, worked out before the cut is made.

Solid Edge makes a hole 0.3 mm from a side, or into the hole next to it, without a word. In 6
trial chats of 27 Dec 2026 the agent told the user of such a wall once before the cut and five
times after it. So a hole is measured first, on the triangles of the body: nothing in the part
changes for it.

All lengths here are metres, as in every backend.
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple

from . import cut_shapes, face_places, sync_edits, wall_trial
from .comutil import com_get, solid_models
from .constants import GNTTypePropertyConstants
from .cut_shapes import BESIDE, FLOOR, NOISE, Frame, Wall, clipped, floors
from .facets import body_facets
from .logging import get_logger
from .room import _SLIVER, TOLERANCE, Triangle, Vector, _across, _area, _box, _common, _dot

_logger = get_logger(__name__)

#: A wall thinner than this is asked about first: 1 mm.
THIN = 1e-3
#: Two holes mirror each other when their middles do, as far as triangles tell.
_SAME_SPOT = 5e-5


class Hole(NamedTuple):
    """A round cut to come: its axis, which stretch of it is cut, and its new radius."""

    point: Vector
    axis: Vector
    start: float
    end: float
    radius: float
    #: The radius it has now; 0 for a new hole.
    now: float = 0.0
    #: A hole that ends in the part leaves a floor, and so does one that starts in it.
    blind: bool = False


def _nearest(corners: Triangle) -> tuple[float, float]:
    """The point of a flat shape, seen along the third axis, that is closest to the axis."""
    best, found, sides = math.inf, (0.0, 0.0), set()
    for number, (px, py, _) in enumerate(corners):
        qx, qy, _ = corners[(number + 1) % len(corners)]
        dx, dy = qx - px, qy - py
        size = dx * dx + dy * dy
        t = 0.0 if size == 0 else min(1.0, max(0.0, -(px * dx + py * dy) / size))
        x, y = px + t * dx, py + t * dy
        if math.hypot(x, y) < best:
            best, found = math.hypot(x, y), (x, y)
        turn = px * qy - py * qx
        if abs(turn) > 1e-15:
            sides.add(turn > 0)
    # Seen edge-on the shape is a line, and no point lies inside it.
    inside = len(sides) == 1 and abs(_flat_area(corners)) > 1e-12
    return (0.0, 0.0) if inside else found


def _flat_area(corners: Triangle) -> float:
    ends = [*corners[1:], corners[0]]
    return sum(p[0] * q[1] - p[1] * q[0] for p, q in zip(corners, ends, strict=True)) / 2


def _solids(doc: Any) -> list[list[tuple[int, Triangle]]]:
    """(face id, corners) of every solid's triangles, turning left when seen from outside."""
    found = []
    for _, model in solid_models(doc):
        points, ids = body_facets(model.Body, TOLERANCE)
        triangles: list[tuple[int, Triangle]] = []
        volume = 0.0
        for n, face in enumerate(ids):
            a, b, c = (
                (points[k], points[k + 1], points[k + 2]) for k in range(9 * n, 9 * n + 9, 3)
            )
            volume += _dot(a, sync_edits._cross(b, c))
            triangles.append((face, [a, b, c]))
        if volume < 0:
            triangles = [(face, corners[::-1]) for face, corners in triangles]
        found.append(triangles)
    return found


def thinnest(
    solids: list[list[tuple[int, Triangle]]], hole: Hole, growing: frozenset[int] = frozenset()
) -> Wall | None:
    """The thinnest wall between the hole and another face; below 0 the hole breaks through.

    ``growing``: faces of holes that get the same new radius, so that their side moves too.
    shortcut: a face that the axis itself goes through, or that touches the hole already, is
    where the hole comes out. A wall between the hole and another spot of that same face (a hole
    almost as wide as the shaft it crosses) is not seen; look per triangle when that comes up.
    """
    u, v = _across(hole.axis)
    best: Wall | None = None
    for number, triangles in enumerate(solids):
        beside: dict[int, float] = {}
        open_: set[int] = set()
        across: list[tuple[int, float, float]] = []
        for face, corners in triangles:
            seen: Triangle = []
            for corner in corners:
                apart = tuple(corner[k] - hole.point[k] for k in range(3))
                seen.append((_dot(apart, u), _dot(apart, v), _dot(apart, hole.axis)))
            one, other = (tuple(seen[k][n] - seen[0][n] for n in range(3)) for k in (1, 2))
            normal = sync_edits._cross(one, other)
            size = math.hypot(*normal)
            if size == 0:
                continue
            if (
                hole.blind
                and abs(normal[2]) > FLOOR * size
                and math.hypot(*_nearest(seen)) < hole.radius
            ):
                across.append((face, min(p[2] for p in seen), math.copysign(1.0, normal[2])))
            within = clipped(seen, hole.start + NOISE, hole.end - NOISE)
            if not within:
                continue
            x, y = _nearest(within)
            away = math.hypot(x, y)
            if away <= hole.now + 2 * TOLERANCE:
                open_.add(face)
            elif normal[0] * x + normal[1] * y > BESIDE * size * away:
                beside[face] = min(away, beside.get(face, math.inf))
        for face, away in beside.items():
            if face not in open_:
                grown = hole.radius - hole.now if face in growing else 0.0
                best = _thinner(best, Wall(away - hole.radius - grown, number, face, False))
        floor, face = floors(across, hole.start, hole.end)
        if face >= 0:
            best = _thinner(best, Wall(floor, number, face, True))
    return best


def _thinner(one: Wall | None, other: Wall) -> Wall:
    return one if one is not None and one.left <= other.left else other


def _mm(metres: float) -> str:
    return f"{round(metres * 1000, 2) + 0.0:g}"


def _question(left: float | None, what: str, extra: dict[str, Any]) -> dict[str, Any]:
    return {
        "error": (
            f"Nothing was changed yet: {what} Solid Edge did not refuse it: this server asks first "
            "when a wall gets under 1 mm. Tell the user the wall and ask what they want, with a "
            "size or place that leaves more. allow_thin_wall=true makes the change; use it "
            "only when the user said to go on although the wall gets this thin."
        ),
        **({} if left is None else {"wall_left": left}),
        **extra,
    }


def _ask(
    doc: Any, solids: list[list[tuple[int, Triangle]]], wall: Wall | None, cut: str = "the hole"
) -> dict[str, Any] | None:
    """What to ask about this wall; None when it is thick enough."""
    if wall is None or wall.left > THIN - NOISE:
        return None
    model = solid_models(doc)[wall.solid][1]
    points = [p for _, corners in solids[wall.solid] for p in corners]
    place = face_places.read(model.Body.GetFaceByFaceID(wall.face_id))
    other = face_places.describe(place, _box(points))
    if wall.floor:
        what = f"{cut} would leave a floor of only {_mm(wall.left)} mm, to the {other}."
    elif wall.left > NOISE:
        what = f"{cut} would leave a wall of only {_mm(wall.left)} mm, to the {other}."
    else:
        what = f"{cut} would break through the {other}, {_mm(-wall.left)} mm past it."
    return _question(max(wall.left, 0.0), what, {"wall_face_id": wall.face_id})


def before_hole(
    doc: Any,
    plane_index: int,
    x: float,
    y: float,
    radius: float,
    how: str,
    depth: float,
) -> dict[str, Any] | None:
    """The question to ask before a new round hole at (x, y) of a reference plane, or None.

    ``how``: "Normal" or "Reverse", the side of the plane that is cut, or "Both".
    """
    point, axis = _on_plane(doc.RefPlanes.Item(plane_index), x, y)
    if how == "Reverse":
        axis = (-axis[0], -axis[1], -axis[2])
    start = -math.inf if how == "Both" else 0.0
    end = depth if depth > 0 else math.inf
    return _new_hole(doc, Hole(point, axis, start, end, radius, 0.0, depth > 0))


def before_cylinder(
    doc: Any, plane_index: int, point: Vector, radius: float, height: float
) -> dict[str, Any] | None:
    """The question to ask before a cylinder is cut from this point of the part, or None."""
    normal = plane_frame(doc.RefPlanes.Item(plane_index)).way
    return _new_hole(doc, Hole(point, normal, 0.0, height, radius, 0.0, True))


def _new_hole(doc: Any, hole: Hole) -> dict[str, Any] | None:
    if hole.radius <= 0:
        return None
    solids = _solids(doc)
    return _ask(doc, solids, thinnest(solids, hole)) if solids else None


def plane_frame(plane: Any) -> Frame:
    normal, along, root = (
        sync_edits._flat(getattr(plane, name)([0.0] * 3))[:3]
        for name in ("GetNormal", "GetReferenceDirection", "GetRootPoint")
    )
    return Frame(
        (root[0], root[1], root[2]),
        (along[0], along[1], along[2]),
        sync_edits._cross(normal, along),
        (normal[0], normal[1], normal[2]),
    )


def _on_plane(plane: Any, x: float, y: float) -> tuple[Vector, Vector]:
    """A point given in the plane's own x and y, in the part; and the plane's normal."""
    root, along, up, normal = plane_frame(plane)
    a, b, c = (root[k] + x * along[k] + y * up[k] for k in range(3))
    return (a, b, c), normal


def before_box(
    doc: Any, plane_index: int, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float
) -> dict[str, Any] | None:
    """The question to ask before a box is cut out between two corners, or None."""
    frame = plane_frame(doc.RefPlanes.Item(plane_index))
    (x1, y1, z1), (x2, y2, z2) = frame.see((x1, y1, z1)), frame.see((x2, y2, z2))
    corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    outline = list(zip(corners, corners[1:] + corners[:1], strict=True))
    solids = _solids(doc)
    wall = cut_shapes.beside_outline(solids, frame, outline, min(z1, z2), max(z1, z2), THIN)
    return _ask(doc, solids, wall, "the cut")


def before_ball(doc: Any, centre: Vector, radius: float) -> dict[str, Any] | None:
    """The question to ask before a ball is cut out, or None."""
    solids = _solids(doc)
    wall = cut_shapes.beside_ball(solids, centre, radius, THIN)
    return _ask(doc, solids, wall, "the cut")


def before_sketch_cut(
    doc: Any, profile: Any, through: bool, distance: float, direction: str
) -> dict[str, Any] | None:
    """The question to ask before the sketch is cut into the part, or None.

    shortcut: a sketch with an ellipse or a free curve is not checked, add it when users draw them.
    """
    outline = cut_shapes.outline(profile)
    if outline is None:
        return None
    if direction == "Symmetric":
        end = math.inf if through else distance / 2
        start = -end
    else:
        start, end = 0.0, math.inf if through else distance
        if direction == "Reverse":
            start, end = -end, start
    solids = _solids(doc)
    frame = cut_shapes.sketch_frame(profile)
    wall = cut_shapes.beside_outline(solids, frame, outline, start, end, THIN)
    return _ask(doc, solids, wall, "the cut")


def before_move(
    doc: Any,
    face_index: int,
    face_id: int,
    distance: float,
    direction: Vector | None,
    only_this_face: bool = False,
) -> dict[str, Any] | None:
    """The question to ask before a flat face or a hole is moved, or None.

    Without ``only_this_face`` the live rules move the mirror image of a flat face too, so a wall
    between the two gets thinner from both sides (measured on 27 Dec 2026). They can take other
    faces along too, as the inner side of a tube: then the wall stays as it is. So before it asks,
    the move is made on a copy of the part and the wall is measured there.
    shortcut: a wall that gets thin only because of those other faces is asked about only when the
    moved face seems to leave a thin wall as well; try every move on a copy when that comes up.
    """
    face = sync_edits._face(sync_edits._model(doc), face_index, face_id)
    picked = com_get(face, "ID")
    solids = _solids(doc)
    if com_get(com_get(face, "Geometry"), "Type") == GNTTypePropertyConstants.igPlane:
        normal = sync_edits.face_normal(face)
        along = direction or normal
        inwards = -distance * _dot(along, normal) / math.hypot(*along)
        if inwards <= NOISE:
            return None  # it goes outwards or sideways: no wall behind it gets thinner
        left = _after_move(solids, picked, normal, inwards, only_this_face)
        ask = _ask(doc, solids, _thinnest_of(left), "the moved face")
        if ask is None or only_this_face:
            return ask
        try:
            left = _tried(doc, solids, picked, normal, along, distance)
        except Exception as e:
            _logger.warning("The move could not be tried on a copy: %s", e)
            return ask
        return _ask(doc, solids, _thinnest_of(left), "the moved face")
    radius = sync_edits._radius(face)
    bore = sync_edits._bore(face, radius) if radius else None
    if radius is None or bore is None or not bore.hole or direction is None:
        return None
    x, y, z = (bore.centre[k] + distance * direction[k] / math.hypot(*direction) for k in range(3))
    u, v = _across(bore.axis)

    def off(p: Vector) -> float:
        apart = [p[k] - bore.centre[k] for k in range(3)]
        return math.hypot(_dot(apart, u), _dot(apart, v))

    # Its own faces move along: also the other half of a hole that is made of two.
    others = [
        [(id_, t) for id_, t in solid if any(abs(off(p) - radius) > 2 * TOLERANCE for p in t)]
        for solid in solids
    ]
    along_axis = [
        _dot([p[k] - bore.centre[k] for k in range(3)], bore.axis)
        for solid in solids
        for id_, corners in solid
        if id_ == picked
        for p in corners
    ]
    hole = Hole(bore.centre, bore.axis, min(along_axis), max(along_axis), radius)
    before, after = (thinnest(others, hole._replace(point=p)) for p in (hole.point, (x, y, z)))
    if after and before and after.left >= before.left - 2 * TOLERANCE:
        return None
    return _ask(doc, solids, after)


#: Face id -> the wall between it and the moved face.
_Left = dict[int, Wall]


def _thinnest_of(left: _Left) -> Wall | None:
    return min(left.values(), key=lambda wall: wall.left, default=None)


def _after_move(
    solids: list[list[tuple[int, Triangle]]],
    picked: int,
    normal: Vector,
    inwards: float,
    only_this_face: bool = False,
    done: bool = False,
) -> _Left:
    """The walls behind a flat face and its mirror image, when no other face moves along.

    ``done``: the move was made already, so the walls are told as they are.
    """
    twin = None if only_this_face else _facing(solids, picked, normal)
    left = _behind(solids, picked, twin, normal, inwards, done)
    if twin is not None:
        back = (-normal[0], -normal[1], -normal[2])
        for id_, wall in _behind(solids, twin, picked, back, inwards, done).items():
            left[id_] = _thinner(left.get(id_), wall)
    return left


def _tried(
    doc: Any,
    solids: list[list[tuple[int, Triangle]]],
    picked: int,
    normal: Vector,
    along: Vector,
    distance: float,
) -> _Left:
    """The walls that the move really leaves, measured after it on a copy of the part."""
    size = math.hypot(*along)
    way = (along[0] / size, along[1] / size, along[2] / size)
    inwards = -distance * _dot(way, normal)
    with wall_trial.copy_of(doc) as copy:
        sync_edits.ensure_synchronous(copy)
        before = _solids(copy)
        # The copy can count its faces in another way, so they are found by their place.
        face = _same_face(before, _face_box(solids, picked), picked)
        sync_edits._edit_once(
            copy,
            False,
            lambda: sync_edits._move(
                copy, [sync_edits._face(sync_edits._model(copy), 0, face)], way, distance
            ),
        )
        expected = _after_move(before, face, normal, inwards)
        after = _solids(copy)
        real = _after_move(after, face, normal, inwards, done=True)
        found: _Left = {}
        for id_ in {*expected, *real}:
            # Broken through, a wall is not behind the face any more: then it is as expected.
            wall = real.get(id_) or expected[id_]
            if wall.left <= THIN:
                own = _same_face(solids, _face_box(before, id_), id_)
                found[own] = wall._replace(face_id=own)
        return found


def _face_box(solids: list[list[tuple[int, Triangle]]], face: int) -> tuple[Any, Any]:
    return _box([p for solid in solids for id_, corners in solid if id_ == face for p in corners])


def _same_face(solids: list[list[tuple[int, Triangle]]], box: tuple[Any, Any], likely: int) -> int:
    """The face in this box: the one with the same id when it is there."""
    points: dict[int, Triangle] = {}
    for solid in solids:
        for id_, corners in solid:
            points.setdefault(id_, []).extend(corners)
    for id_ in sorted(points, key=lambda id_: id_ != likely):
        low, high = _box(points[id_])
        if math.dist(low, box[0]) < _SAME_SPOT and math.dist(high, box[1]) < _SAME_SPOT:
            return id_
    raise LookupError("A face of the part is not in its copy.")


def _facing(solids: list[list[tuple[int, Triangle]]], picked: int, normal: Vector) -> int | None:
    """The face that mirrors this flat one across a base plane, on the other side of the part."""
    axis = next((k for k in range(3) if abs(normal[k]) > 1 - 1e-6), None)
    solid = next(solid for solid in solids if any(id_ == picked for id_, _ in solid))
    points: dict[int, Triangle] = {}
    for id_, corners in solid:
        points.setdefault(id_, []).extend(corners)
    boxes = {id_: _box(corners) for id_, corners in points.items()}
    if axis is None or abs(boxes[picked][0][axis]) < _SAME_SPOT:
        return None
    low, high = (list(end) for end in boxes[picked])
    low[axis], high[axis] = -high[axis], -low[axis]
    return next(
        (
            id_
            for id_, box in boxes.items()
            if math.dist(box[0], low) < _SAME_SPOT and math.dist(box[1], high) < _SAME_SPOT
        ),
        None,
    )


def _behind(
    solids: list[list[tuple[int, Triangle]]],
    picked: int,
    twin: int | None,
    normal: Vector,
    inwards: float,
    done: bool,
) -> _Left:
    """The walls straight behind a flat face once it moves in; below 0 it breaks through.

    ``twin``: the face that comes towards it as far as it goes itself.
    """
    number = next(at for at, solid in enumerate(solids) if any(id_ == picked for id_, _ in solid))
    way = (-normal[0], -normal[1], -normal[2])
    root = next(corners[0] for id_, corners in solids[number] if id_ == picked)
    frame = Frame(root, *_across(way), way)
    seen = [(id_, [frame.see(p) for p in t]) for id_, t in solids[number]]
    own = [(t, *_box(t)) for id_, t in seen if id_ == picked]
    walls: dict[int, float] = {}
    for id_, triangle in seen:
        turned, size = cut_shapes._normal(triangle)
        low, high = _box(triangle)
        if id_ == picked or turned[2] <= BESIDE * size or low[2] - 2 * inwards > THIN:
            continue
        for patch, least, most in own:
            if any(high[k] <= least[k] or low[k] >= most[k] for k in (0, 1)):
                continue
            shared = _common(patch, triangle)
            if len(shared) > 2 and _area(shared) > _SLIVER:
                height = min(p[2] for p in shared)
                walls[id_] = min(height, walls.get(id_, math.inf))
    # A face that starts at the moved one is a side of it, and follows it.
    return {
        id_: Wall(
            height - (0.0 if done else inwards * (2 if id_ == twin else 1)), number, id_, False
        )
        for id_, height in walls.items()
        if height > 2 * TOLERANCE
    }


def before_resize(
    doc: Any, face_index: int, face_id: int, radius: float, all_equal: bool, only_this_face: bool
) -> dict[str, Any] | None:
    """The question to ask before a hole gets a bigger radius, or None.

    Without ``only_this_face`` the live rules size its mirror images along with it.
    """
    face = sync_edits._face(sync_edits._model(doc), face_index, face_id)
    now = sync_edits._radius(face)
    if now is None or radius <= now:
        return None
    picked = com_get(face, "ID")
    solids = _solids(doc)
    if all_equal:
        faces = sync_edits._equal_holes(doc, picked)
    else:
        faces = [picked] if only_this_face else _mirrored(doc, picked, now, solids)
    growing = frozenset(faces)
    worst: Wall | None = None
    for each in faces:
        bore = sync_edits._bore(sync_edits._face(sync_edits._model(doc), 0, each), now)
        if bore is None or not bore.hole:
            continue
        along = [
            _dot([p[k] - bore.centre[k] for k in range(3)], bore.axis)
            for solid in solids
            for face_, corners in solid
            if face_ == each
            for p in corners
        ]
        if along:
            hole = Hole(bore.centre, bore.axis, min(along), max(along), radius, now)
            wall = thinnest(solids, hole, growing)
            worst = wall if worst is None else _thinner(worst, wall) if wall else worst
    return _ask(doc, solids, worst)


def _mirrored(
    doc: Any, picked: int, radius: float, solids: list[list[tuple[int, Triangle]]]
) -> list[int]:
    """The picked face and the round faces of its size that mirror it across a base plane.

    By the triangles first: asking Solid Edge about every face took 1 s for 48 faces.
    """
    points: dict[int, Triangle] = {}
    for face, corners in solids[0]:
        points.setdefault(face, []).extend(corners)
    middles = {}
    for face, corners in points.items():
        low, high = _box(corners)
        middles[face] = tuple((low[k] + high[k]) / 2 for k in range(3))
    here = middles[picked]
    images = [tuple(-c if k == at else c for k, c in enumerate(here)) for at in range(3)]
    found = [picked]
    for face, middle in middles.items():
        if face != picked and any(math.dist(middle, image) < _SAME_SPOT for image in images):
            size = sync_edits._radius(sync_edits._face(sync_edits._model(doc), 0, face))
            if size is not None and abs(size - radius) <= sync_edits._SAME_RADIUS:
                found.append(face)
    return found


def before_hollow(thickness: float) -> dict[str, Any] | None:
    """The question to ask before the part is hollowed with a very thin wall, or None."""
    if not 0 < thickness < THIN - NOISE:
        return None
    return _question(thickness, f"all walls of the part would be only {_mm(thickness)} mm.", {})
