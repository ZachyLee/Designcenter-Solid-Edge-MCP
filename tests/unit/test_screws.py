"""Screws that a move blocks, on bolts and boxes with real triangles."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import arrange, placement_undo, screws
from solidedge_mcp.backends.constants import FaceQueryConstants
from solidedge_mcp.backends.invoke import FILLED, Member, Quick
from solidedge_mcp.managers import assembly_manager
from solidedge_mcp.tools import assembly

from .test_room import _SIDES, _List

SAME = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]


def _prism(sides, radius, low, high, first_face, one_face=False, inside=False):
    """(points, face ids) of an upright prism; ``inside``: a hole, without its two ends."""
    ring = [
        (radius * math.cos(2 * math.pi * n / sides), radius * math.sin(2 * math.pi * n / sides))
        for n in range(sides)
    ]
    points, ids = [], []
    for n, (a, b) in enumerate(zip(ring, ring[1:] + ring[:1], strict=True)):
        side = first_face if one_face else first_face + n
        triangles = [((*a, low), (*b, low), (*b, high)), ((*a, low), (*b, high), (*a, high))]
        faces = [side, side]
        if not inside:
            triangles += [((0, 0, z), (*a, z), (*b, z)) for z in (low, high)]
            faces += [90, 91]
        points += [float(v) for t in triangles for p in t for v in p]
        ids += faces
    return points, ids


def _solid(*pieces):
    return [v for p, _ in pieces for v in p], [i for _, ids in pieces for i in ids]


# M10: a head of 6 mm with its top at z 6, a shank of 40 mm below it.
_HEX = _prism(6, 0.00924, 0.0, 0.006, 1)
_SHANK = _prism(24, 0.005, -0.04, 0.0, 20, one_face=True)
_BOLT = _solid(_HEX, _SHANK)
_ROUND = _prism(24, 0.008, 0.0, 0.006, 1, one_face=True)
_UP = ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0))


def test_a_bolt_is_known_by_its_shape_whichever_way_its_axis_runs():
    for axis in ((0.0, 0.0, 1.0), (0.0, 0.0, -1.0)):
        head = screws.head_of(*_BOLT, (0.0, 0.0, 0.5), axis)
        assert head.top == pytest.approx((0.0, 0.0, 0.006))
        assert head.out == pytest.approx((0.0, 0.0, 1.0))
        assert head.radius == pytest.approx(0.00924)


@pytest.mark.parametrize(
    "pieces",
    [
        (_ROUND, _SHANK),  # a pin with a round head: nothing to turn it by
        (_SHANK,),  # a pin
        (_HEX,),  # a hexagon bar
        (
            _prism(6, 0.00924, 0, 0.006, 1),
            _prism(24, 0.005, -0.004, 0, 20, True),
        ),  # a nut-like stub
        (_ROUND, _prism(4, 0.006, -0.004, 0.0, 1), _SHANK),  # carriage bolt: square under the head
        (_prism(6, 0.05, 0.0, 0.03, 1), _prism(24, 0.03, -0.2, 0.0, 20, True)),  # too big
    ],
)
def test_what_is_not_a_screw(pieces):
    assert screws.head_of(*_solid(*pieces), *_UP) is None


def test_a_fitting_with_a_bore_right_through_is_not_a_screw():
    def open_ended(*args, **more):
        points, ids = _prism(*args, **more)
        kept = [n for n, face in enumerate(ids) if face < 90]
        return [v for n in kept for v in points[9 * n : 9 * n + 9]], [ids[n] for n in kept]

    pieces = open_ended(6, 0.00924, 0.0, 0.006, 1), open_ended(24, 0.005, -0.04, 0.0, 20, True)
    assert screws.head_of(*_solid(*pieces), *_UP) is None


def test_a_socket_head_is_a_screw():
    socket = _prism(6, 0.0046, 0.001, 0.006, 40, inside=True)
    assert screws.head_of(*_solid(_ROUND, _SHANK, socket), *_UP) is not None


def _box(low, high):
    corners = [[(low, high)[n >> k & 1][k] for k in range(3)] for n in range(8)]
    points, ids = [], []
    for face, (*triangles, _) in _SIDES.items():
        for triangle in triangles:
            points += [float(v) for n in triangle for v in corners[n]]
            ids.append(face)
    return points, ids


_KEY = screws.Head((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 0.01)


@pytest.mark.parametrize(
    ("low", "high", "room"),
    [
        ((-0.05, -0.05, 0.03), (0.05, 0.05, 0.05), 0.03),  # across the way
        ((0.005, -0.05, 0.02), (0.05, 0.05, 0.2), 0.02),  # half in the way, and past the end
        ((-0.05, -0.05, -0.05), (0.05, 0.05, 0.2), 0.0),  # holds the whole key: no face in it
        ((0.005, -0.05, -0.05), (0.05, 0.05, 0.2), 0.0),  # a wall that starts below the head
        ((0.0101, -0.05, -0.05), (0.05, 0.05, 0.2), None),  # beside it
        ((-0.05, -0.05, 0.0751), (0.05, 0.05, 0.2), None),  # past the end
        ((-0.05, -0.05, -0.05), (0.05, 0.05, 0.0), None),  # what the screw holds down
    ],
)
def test_the_room_in_front_of_a_head(low, high, room):
    found = screws.room_to(_KEY, _box(low, high)[0])
    assert found == (None if room is None else pytest.approx(room, abs=1e-4))


# ---------------------------------------------------------------------------
# In an assembly
# ---------------------------------------------------------------------------


class _Placed:
    """A placed part (or, with ``inside``, a subassembly) at x, y, z."""

    def __init__(self, name, solid, at=(0.0, 0.0, 0.0), inside=None):
        self.Name = name
        self.OccurrenceFileName = self.SubOccurrenceFileName = name.split(":")[0]
        self.matrix = [*SAME[:12], *at, 1.0]
        self.SubOccurrences = _List(inside) if inside else None
        self.solid = solid
        round_face = SimpleNamespace(
            Geometry=SimpleNamespace(GetCylinderData=lambda *_: (*_UP, 0.005))
        )

        def faces(kind):
            assert kind == FaceQueryConstants.igQueryCylinder
            return _List([round_face])

        self.OccurrenceDocument = self.SubOccurrenceDocument = SimpleNamespace(
            Models=_List(
                [SimpleNamespace(Body=SimpleNamespace(solid=solid, Faces=faces, Volume=1))]
            )
        )

    def GetMatrix(self, _):  # noqa: N802 - COM member name
        return tuple(self.matrix)

    def PutMatrix(self, matrix, _):  # noqa: N802 - COM member name
        self.matrix = list(matrix)

    def Move(self, *way):  # noqa: N802 - COM member name
        self.matrix[12:15] = [a + b for a, b in zip(self.matrix[12:15], way, strict=True)]

    def GetRangeBox(self, *_):  # noqa: N802 - COM member name
        if self.SubOccurrences:
            boxes = [each.GetRangeBox() for each in self.SubOccurrences]
            return tuple(
                tuple(pick(box[side][k] for box in boxes) for k in range(3))
                for side, pick in ((0, min), (1, max))
            )
        points = self.solid[0]
        return tuple(
            tuple(pick(points[k::3]) + self.matrix[12 + k] for k in range(3)) for pick in (min, max)
        )


@pytest.fixture
def machine(monkeypatch):
    """0: a plate with 1: a bolt in it, 2: a block 100 mm beside, 3: a lid 60 mm over a bolt, 4."""
    parts = [
        _Placed("plate.par:1", _box((-0.03, -0.03, -0.03), (0.03, 0.03, 0.0))),
        _Placed("4711-A.par:1", _BOLT),
        _Placed("block.par:1", _box((-0.02, -0.02, 0.0), (0.02, 0.02, 0.02)), (0.1, 0.0, 0.03)),
        _Placed("lid.par:1", _box((-0.02, -0.02, 0.0), (0.02, 0.02, 0.01)), (0.3, 0.0, 0.066)),
        _Placed("4711-A.par:2", _BOLT, (0.3, 0.0, 0.0)),
    ]
    doc = SimpleNamespace(FullName="machine.asm", Type=3, Occurrences=_List(parts))
    monkeypatch.setattr(screws, "body_facets", lambda body, _: body.solid)
    monkeypatch.setattr(
        assembly_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
    )
    placement_undo.forget()
    yield doc
    placement_undo.forget()


def _move(index, dx=0.0, dy=0.0, dz=0.0):
    reply = assembly.transform_component("move", index, dx=dx, dy=dy, dz=dz)
    assert reply["status"] == "moved"
    return reply["screw_access"]


def test_a_block_in_front_of_a_bolt_is_told_by_name_with_the_room_left(machine):
    found = _move(2, dx=-0.1)
    assert found["newly_blocked"] == [
        {"screw": "4711-A.par:1", "path": [1], "blocked_by": "block.par:1", "room_mm": 24.0}
    ]
    assert "4711-A.par:1 (24 mm to block.par:1)" in found["tell_the_user"]
    assert "ASSUMED" in found["measured_with"] and "swing" in found["measured_with"]
    assert "not_checked" not in found


def test_a_move_that_blocks_nothing_and_the_way_back_give_no_warning(machine):
    beside = _move(2, dx=-0.06)
    assert beside["screws_checked"] == 1 and beside["newly_blocked"] == []
    assert "tell_the_user" not in beside
    _move(2, dx=-0.04)
    assert _move(2, dx=0.1)["newly_blocked"] == []


def test_a_bolt_that_was_blocked_before_is_not_new_and_less_room_is_said_apart(machine):
    # The lid is 60 mm over the second bolt. The block goes between the two.
    found = _move(2, dx=0.2)
    assert found["newly_blocked"] == [] and "tell_the_user" not in found
    (less,) = found["already_blocked_now_less_room"]
    assert (less["screw"], less["room_mm"], less["room_before_mm"]) == ("4711-A.par:2", 24.0, 60.0)


def test_a_bolt_that_is_moved_under_a_part_is_blocked_too(machine):
    (found,) = _move(1, dx=0.1)["newly_blocked"]
    assert (found["screw"], found["blocked_by"]) == ("4711-A.par:1", "block.par:1")


def test_parts_that_move_together_do_not_block_each_other(machine):
    machine.Occurrences[4:] = [
        _Placed("cover.asm:1", None, inside=machine.Occurrences[3:]),
    ]
    del machine.Occurrences[3]
    monkey = machine.Occurrences[3]
    was = monkey.GetMatrix(None)
    for part in monkey.SubOccurrences:
        part.Move(0.0, 0.5, 0.0)
    monkey.Move(0.0, 0.5, 0.0)
    found = screws.newly_blocked(machine, [screws.Move((3,), list(was), monkey.matrix)])
    assert found["screws_checked"] == 1 and found["newly_blocked"] == []
    assert "already_blocked_now_less_room" not in found


def test_what_was_not_measured_is_said_and_never_called_free(machine, monkeypatch):
    far = _move(2, dy=5.0)
    assert far["screws_checked"] == 0 and "no screw was found" in far["not_checked"]
    _move(2, dy=-5.0)

    ticks = iter([0.0] * 6 + [99.0] * 99)  # the parts can be read, then the time is up
    monkeypatch.setattr(screws, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    late = _move(2, dx=-0.1)
    assert late["screws_checked"] == 0 and "time ran out" in late["not_checked"]
    monkeypatch.setattr(screws, "time", SimpleNamespace(monotonic=iter(range(0, 999, 9)).__next__))
    assert "NOT checked" in _move(2, dx=0.1)["not_checked"]


def test_a_part_that_cannot_be_read_is_named_and_the_move_stands(machine, monkeypatch):
    def broken(*_):
        raise RuntimeError("no triangles")

    monkeypatch.setattr(screws, "body_facets", broken)
    found = _move(2, dx=-0.1)
    assert "could not be read" in found["not_checked"] and "4711-A.par:1" in found["not_checked"]
    monkeypatch.setattr(screws, "_near", broken)
    assert "NOT checked: no triangles" in _move(2, dx=0.1)["not_checked"]
    assert machine.Occurrences[2].matrix[12] == pytest.approx(0.1)


def test_a_failed_move_and_a_move_of_nothing_have_no_check(machine, monkeypatch):
    monkeypatch.setattr(machine.Occurrences[2], "Move", None)
    assert "screw_access" not in assembly.transform_component("move", 2, dx=0.1)
    assert "screw_access" not in assembly.transform_component("move", 1)


def test_a_turn_and_a_new_place_are_checked_like_a_move(machine, monkeypatch):
    monkeypatch.setattr(arrange, "is_linked", lambda _: False)
    block = machine.Occurrences[2]
    block.Rotate = lambda *_: block.PutMatrix(
        [-1.0, 0, 0, 0, 0, -1.0, *SAME[6:12], 0, 0, 0.03, 1], 1
    )
    turned = assembly.rotate_component(2, axis_x1=0.05, axis_x2=0.05, axis_z2=1.0, angle=180)
    assert [each["screw"] for each in turned["screw_access"]["newly_blocked"]] == ["4711-A.par:1"]
    block.PutTransform = lambda x, y, z, *_: block.PutMatrix([*SAME[:12], x, y, z, 1.0], 1)
    placed = assembly.set_component_orientation("put_euler", 2, x=0.3, z=0.03)
    assert "already_blocked_now_less_room" in placed["screw_access"]


def test_a_nested_part_is_checked_in_every_copy(machine):
    # frame.asm twice, the second 1 m away; each stands over a bolt of its own.
    own = _Placed("arm.par:1", _box((-0.02, -0.02, 0.0), (0.02, 0.02, 0.02)))
    copies = [_Placed("arm.par:1", own.solid, (x, 0.0, 0.03)) for x in (0.0, 1.0)]
    frames = [
        _Placed("frame.asm:1", None, (x, 0.0, 0.0), inside=[copy])
        for x, copy in zip((0.0, 1.0), copies, strict=True)
    ]
    second = _Placed("4711-A.par:3", _BOLT, (1.0, 0.0, 0.0))
    machine.Occurrences[:] = [*frames, machine.Occurrences[1], second]
    reply = {"path": [0, 0], "also_moved": [[1, 0]]}
    was = [*SAME[:12], 0.1, 0.0, 0.03, 1.0]
    found = screws.after_move(machine, [(own, was)], reply)["screw_access"]["newly_blocked"]
    assert [each["screw"] for each in found] == ["4711-A.par:1", "4711-A.par:3"]
    big = {"path": [0, 0], "also_moved_note": "It may be placed more than once."}
    assert (
        "other copy" in screws.after_move(machine, [(own, was)], big)["screw_access"]["not_checked"]
    )


def test_a_part_without_a_solid_is_not_taken_for_free_room(machine):
    machine.Occurrences[1].OccurrenceDocument.Models.clear()
    found = _move(2, dx=-0.1)
    assert (
        found["screws_checked"] == 0 and "could not be read: 4711-A.par:1" in found["not_checked"]
    )


def test_what_was_found_before_the_time_ran_out_is_kept(machine, monkeypatch):
    near, calls = screws._near, []

    def once(*args):
        calls.append(args)
        if len(calls) > 1:
            raise TimeoutError
        return near(*args)

    monkeypatch.setattr(screws, "_near", once)
    found = _move(1, dx=0.1)
    assert found["screws_checked"] == 0 and "time ran out" in found["not_checked"]


def test_quick_reads_members_without_the_type_library():
    calls = []

    class _Raw:
        def __init__(self, name="top"):
            self.name = name

        def GetIDsOfNames(self, _, name):  # noqa: N802 - COM member name
            return name

        def Invoke(self, name, *rest):  # noqa: N802 - COM member name
            calls.append((self.name, name, rest[3:]))
            return 7 if name == "Count" else _Raw(name)

        def InvokeTypes(self, name, _lcid, _flags, _result, types, *args):  # noqa: N802
            calls.append((self.name, name, types, args))
            return (1.0,)

    top = Quick(_Raw())
    assert top.Occurrences.Count == 7 and top.Item(3).GetMatrix([0.0]) == (1.0,)
    assert calls == [
        ("top", "Occurrences", ()),
        ("Occurrences", "Count", ()),
        ("top", "Item", (3,)),
        ("Item", "GetMatrix", (FILLED,), ([0.0],)),
    ]
    assert Member("Name")(SimpleNamespace(Name="fake")) == "fake"
