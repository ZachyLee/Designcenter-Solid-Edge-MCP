"""Angle and centre distance, watched limits and goal seek, on fakes that act as Solid Edge did."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import gaps, measuring, sync_edits
from solidedge_mcp.backends.constants import GNTTypePropertyConstants as Shape
from solidedge_mcp.backends.query import QueryManager
from solidedge_mcp.tools import _registry

C30, S30 = math.cos(math.radians(30)), math.sin(math.radians(30))


class _List:
    def __init__(self, items):
        self.items, self.Count = items, len(items)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.items[index - 1]


class _Geometry:
    def __init__(self, kind, point, along):
        self.Type, self.point, self.along = kind, point, along

    def GetCylinderData(self, point, axis):  # noqa: N802 - COM member name
        assert point == [0.0] * 3 and axis == [0.0] * 3
        return tuple(self.point), tuple(self.along), 0.005

    def GetPlaneData(self, point, normal):  # noqa: N802 - COM member name
        assert point == [0.0] * 3 and normal == [0.0] * 3
        # The plane's own normal points the other way: only the face's normal counts.
        return tuple(self.point), tuple(-value for value in self.along)


class _Face:
    def __init__(self, kind, point, along):
        self.Geometry, self.normal = _Geometry(kind, point, along), along


def _flat(point, normal):
    return _Face(Shape.igPlane, point, normal)


def _hole(x, y, axis=(0.0, 0.0, 1.0)):
    return _Face(Shape.igCylinder, (x, y, 0.0), axis)


class _Variables:
    def __init__(self, **sizes):
        self.sizes = sizes

    def Item(self, name):  # noqa: N802 - COM member name
        return self.sizes[name]


class _Size:
    """A length in metres. Above ``most`` a feature fails, as an impossible size does."""

    def __init__(self, name, value, unit=1, formula="", most=math.inf):
        self.DisplayName, self.UnitsType, self.Formula = name, unit, formula
        self.most, self._value, self.puts = most, value, []

    @property
    def Value(self):  # noqa: N802 - COM member name
        return self._value

    @Value.setter
    def Value(self, value):  # noqa: N802 - COM member name
        self._value = value
        self.puts.append(value)


class _Plate:
    """100 x 60 mm, ``Thick`` 20 mm; faces 1 bottom, 2 top, 3 a wall, 4 and 5 holes, 6 a 30° end."""

    Type = 1

    def __init__(self, density=0.0, **more):
        self.FullName = "plate.par"
        self.thick = _Size("Thick", 0.02, **more)
        self.moved = 0.0
        self.Variables = _Variables(
            Thick=self.thick,
            Other=_Size("Other", 0.01),
            PhysicalProperties_Density=_Size("PhysicalProperties_Density", density, 0),
        )
        self.faces = {
            1: _flat((0, 0, 0), (0.0, 0.0, -1.0)),
            2: _flat((0, 0, 0.02), (0.0, 0.0, 1.0)),
            3: _flat((0, -0.03, 0), (0.0, -1.0, 0.0)),
            4: _hole(-0.02, 0.0),
            5: _hole(0.02, 0.015),
            6: _flat((0.05, 0, 0), (C30, 0.0, S30)),
            7: _Face(-1, (0, 0, 0), (0.0, 0.0, 1.0)),
        }
        body = MagicMock()
        body.GetFaceByFaceID.side_effect = self._face
        body.Faces.side_effect = lambda query: _List([None] * len(self.faces))
        type(body).Volume = property(lambda _: 0.1 * 0.06 * self.height)
        self.body = body
        self.Models = _List([MagicMock(Body=body)])
        self.DesignEdgebarFeatures = _List([self])
        self.Name = "Protrusion_1"
        self.gap = 0.03

    @property
    def height(self):
        return self.thick.Value + self.moved

    @property
    def Status(self):  # noqa: N802 - COM member name
        return 1216476311 if self.thick.Value > self.thick.most else 1216476310

    def _face(self, face_id):
        if face_id not in self.faces:
            raise RuntimeError("E_INVALIDARG")
        return self.faces[face_id]

    def MinimumDistance(self, a, b):  # noqa: N802 - COM member name
        return self.gap, (0.0, 0.0, 0.0), (0.0, 0.0, self.gap)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(sync_edits, "face_normal", lambda face: face.normal)
    monkeypatch.setattr(sync_edits, "late_bound", lambda item: item)
    measuring.forget()
    sync_edits.forget()
    yield
    measuring.forget()
    sync_edits.forget()


# --- the angle and the centres ----------------------------------------------


def test_two_holes_give_the_centre_distance_and_which_way():
    found = measuring.between(_Plate(), None, None, 4, 5)
    assert found["distance"] == 0.03
    assert found["angle_degrees"] == 0.0
    assert found["centre_distance"] == pytest.approx(math.hypot(0.04, 0.015))
    assert found["centre_delta"] == pytest.approx([0.04, 0.015, 0.0])


def test_a_hole_and_a_wall_give_the_distance_of_the_hole_centre():
    for faces in ((5, 3), (3, 5)):
        found = measuring.between(_Plate(), None, None, *faces)
        assert found["centre_distance"] == pytest.approx(0.045)
        assert found["angle_degrees"] == 0.0
    # A hole square to a face has no one distance to it.
    square = measuring.between(_Plate(), None, None, 4, 2)
    assert square["angle_degrees"] == pytest.approx(90.0) and "centre_distance" not in square


def test_flat_faces_give_the_angle_and_the_real_corner_only_where_they_meet():
    plate = _Plate()
    assert measuring.between(plate, None, None, 1, 2)["plane_distance"] == pytest.approx(0.02)
    apart = measuring.between(plate, None, None, 2, 6)
    assert apart["angle_degrees"] == pytest.approx(60.0) and "corner_degrees" not in apart
    plate.gap = 0.0
    # Normals 60 degrees apart make a corner of 120, normals 120 apart one of 60.
    assert measuring.between(plate, None, None, 2, 6)["corner_degrees"] == pytest.approx(120.0)
    assert measuring.between(plate, None, None, 1, 6)["corner_degrees"] == pytest.approx(60.0)


def test_two_crossing_holes_give_the_distance_of_their_axes():
    plate = _Plate()
    plate.faces[8] = _Face(Shape.igCylinder, (0.0, 0.0, 0.01), (1.0, 0.0, 0.0))
    found = measuring.between(plate, None, None, 5, 8)
    assert found["angle_degrees"] == pytest.approx(90.0)
    assert found["centre_distance"] == pytest.approx(0.015)


def test_another_shape_gives_the_gap_and_says_why_there_is_no_angle():
    found = measuring.between(_Plate(), None, None, 4, 7)
    assert found["distance"] == 0.03 and "neither flat nor a cylinder" in found["note"]


def test_a_face_that_is_not_there_is_named_and_not_a_com_code():
    with pytest.raises(ValueError, match="no face with id 99"):
        measuring.between(_Plate(), None, None, 4, 99)
    with pytest.raises(ValueError, match="face_id_a and face_id_b"):
        measuring.between(_Plate(), None, None, 4)


# --- in an assembly ---------------------------------------------------------


class _Placed:
    def __init__(self, name, matrix, part=None, inside=()):
        self.Name, self.matrix, self.part = name, matrix, part
        self.SubOccurrences = _List(list(inside)) if inside else None

    @property
    def OccurrenceDocument(self):  # noqa: N802 - COM member name
        return self.part

    SubOccurrenceDocument = OccurrenceDocument

    def GetMatrix(self, buffer):  # noqa: N802 - COM member name
        assert buffer == [0.0] * 16
        return tuple(self.matrix)


def _at(x=0.0, y=0.0, z=0.0, turned=0.0):
    c, s = math.cos(math.radians(turned)), math.sin(math.radians(turned))
    return [1.0, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, x, y, z, 1.0]


@pytest.fixture
def machine(monkeypatch):
    part = _Plate()
    asm = MagicMock(Type=3, FullName="machine.asm")
    inner = _Placed("plate:1", _at(z=0.1, turned=25), part)
    asm.Occurrences = _List(
        [
            _Placed("plate:1", _at(), part),
            _Placed("pin:1", _at(), part),
            _Placed("sub:1", _at(z=0.1), None, [inner]),
        ]
    )
    asm.gaps = {}

    def placed_gap(doc, path_a, path_b, face_id_a, face_id_b):
        names = (measuring._names(doc, path_a)[-1], measuring._names(doc, path_b)[-1])
        return {"distance": doc.gaps.get(names, 0.05)}

    monkeypatch.setattr(gaps, "placed_gap", placed_gap)
    return asm


def test_faces_of_placed_parts_are_turned_to_where_the_parts_are(machine):
    # The matrix of a part in a subassembly holds its place in the top assembly already.
    found = measuring.between(machine, [0], [2, 0], 2, 1)
    assert found["angle_degrees"] == pytest.approx(25.0)
    same = measuring.between(machine, [0], [1], 4, 5)
    assert same["centre_delta"] == pytest.approx([0.04, 0.015, 0.0])
    with pytest.raises(ValueError, match="path_a and path_b"):
        measuring.between(machine, None, None, 4, 5)


# --- watches ----------------------------------------------------------------


def _watch(doc, name="w", of="gap", at_least=None, at_most=None, **more):
    return measuring.add_watch(doc, name, of, at_least, at_most, **more)


def test_a_watch_says_once_that_it_broke_again_when_it_moves_and_when_it_is_kept():
    plate = _Plate()
    made = _watch(plate, "wall", at_least=25, face_id_a=4, face_id_b=3)
    assert (made["state"], made["now"], made["limit"]) == ("ok", 30.0, "at least 25 mm")
    assert measuring.warnings() == {}
    plate.gap = 0.02
    told = measuring.warnings()
    assert told["watch_warnings"] == [
        {
            "watch": "wall",
            "state": "broken",
            "of": "gap",
            "limit": "at least 25 mm",
            "now": 20.0,
            "unit": "mm",
            "before": 30.0,
        }
    ]
    assert "broke a limit" in told["watch_note"]
    assert measuring.warnings() == {}  # nothing changed since
    plate.gap = 0.01
    assert measuring.warnings()["watch_warnings"][0]["before"] == 20.0
    plate.gap = 0.025  # exactly on the limit is kept
    assert "kept again" in measuring.warnings()["watch_note"]


@pytest.mark.parametrize(
    "of, limit, now",
    [
        ("volume", {"at_most": 130_000}, 120_000.0),
        ("mass", {"at_most": 1}, 0.936),
        ("size", {"at_least": 5, "at_most": 25}, 20.0),
    ],
)
def test_a_watch_on_the_part_itself(of, limit, now):
    plate = _Plate(density=7800.0)
    made = _watch(plate, of=of, size="Thick" if of == "size" else "", **limit)
    assert made["now"] == pytest.approx(now) and made["state"] == "ok"
    plate.thick.Value = 0.03
    assert measuring.list_watches()["watches"][0]["state"] == "broken"


def test_a_watch_on_an_angle_in_degrees_and_on_centres():
    plate = _Plate()
    angle = _watch(plate, "a", "angle", at_most=61, face_id_a=2, face_id_b=6)
    assert angle["now"] == 60.0 and angle["unit"] == "degrees"
    assert _watch(plate, "c", "centres", 42, None, face_id_a=4, face_id_b=5)["now"] == 42.72


def test_a_watch_that_cannot_work_is_refused_and_not_kept():
    plate = _Plate()
    for wrong, why in (
        (lambda: _watch(plate, face_id_a=4, face_id_b=3), "at_least, at_most"),
        (lambda: _watch(plate, " ", at_least=1, face_id_a=4, face_id_b=3), "name"),
        (lambda: _watch(plate, at_least=1, face_id_a=4, face_id_b=99), "no face"),
        (lambda: _watch(plate, of="mass", at_most=1), "no material"),
        (lambda: _watch(plate, of="size", size="Nope", at_most=1), "no size 'Nope'"),
        (lambda: _watch(plate, of="centres", at_most=1, face_id_a=4, face_id_b=2), "parallel"),
    ):
        with pytest.raises(ValueError, match=why):
            wrong()
    assert measuring.list_watches() == {"watches": [], "count": 0}


def test_a_watch_follows_its_parts_by_name_when_another_part_goes(machine):
    machine.gaps[("pin:1", "plate:1")] = 0.04
    _watch(machine, "pin", at_least=30, path_a=[1], path_b=[2, 0])
    _watch(machine, "plate", at_least=30, path_a=[0], path_b=[1])
    del machine.Occurrences.items[0]
    machine.Occurrences.Count = 2
    told = measuring.warnings()["watch_warnings"]
    assert [each["watch"] for each in told] == ["plate"]
    assert told[0]["state"] == "cannot be measured"
    assert told[0]["why"] == "plate:1 is not in the assembly any more"


def test_a_slow_watch_is_measured_only_when_asked(monkeypatch):
    plate = _Plate()
    times = iter([0.0, 5.0])
    monkeypatch.setattr(measuring.time, "monotonic", lambda: next(times))
    assert "only when you ask" in _watch(plate, at_least=25, face_id_a=4, face_id_b=3)["checked"]
    plate.gap = 0.01
    assert measuring.warnings() == {}
    assert measuring.list_watches()["watches"][0]["state"] == "broken"


def test_the_same_name_replaces_and_there_is_a_most(monkeypatch):
    plate = _Plate()
    for limit in (25, 26):
        _watch(plate, at_least=limit, face_id_a=4, face_id_b=3)
    assert measuring.list_watches()["count"] == 1
    monkeypatch.setattr(measuring, "_MOST_WATCHES", 1)
    with pytest.raises(ValueError, match="unwatch"):
        _watch(plate, "other", at_least=1, face_id_a=4, face_id_b=3)
    with pytest.raises(ValueError, match="The watches are: w"):
        measuring.remove_watch("x")
    assert measuring.remove_watch("W")["status"] == "removed"


def test_the_watches_of_a_closing_file_end_also_after_it_was_saved_under_another_name():
    plate, other = _Plate(), _Plate()
    other.FullName = "other.par"
    _watch(plate, "one", at_least=1, face_id_a=4, face_id_b=3)
    _watch(other, "two", at_least=1, face_id_a=4, face_id_b=3)
    plate.FullName = "copy.par"
    assert measuring.forget(plate) == {"watches_ended": ["one"]}
    assert measuring.forget(plate) == {}
    assert measuring.forget() == {"watches_ended": ["two"]}


def test_every_tool_that_can_change_the_model_answers_with_the_watches(monkeypatch):
    monkeypatch.setattr(_registry, "watch_warnings", lambda: {"watch_warnings": ["broken"]})
    monkeypatch.setattr(_registry, "on_com_thread", lambda fn: fn)
    monkeypatch.setattr(_registry, "_off_the_loop", lambda fn: fn)

    def edit() -> dict:
        return {"error": "refused"}

    def told(**kinds):
        mcp = MagicMock()
        _registry.register_tool(mcp, edit, **kinds)
        return mcp.tool.call_args.args[0]()

    assert told() == {"error": "refused", "watch_warnings": ["broken"]}
    assert told(read_only=True) == {"error": "refused"}
    assert told(com=False) == {"error": "refused"}


# --- goal seek --------------------------------------------------------------


@pytest.fixture
def moves(monkeypatch):
    """sync_edits on the plate: the top goes up and down; past 50 mm Solid Edge refuses."""
    done = []

    def move_face(doc, face_index, distance, direction, only_this_face, face_id):
        assert (face_index, only_this_face) == (0, True)
        if not -0.02 < doc.moved + distance < 0.05:
            raise sync_edits.EditRefused("no room")
        if face_id == 2:
            doc.moved += distance
        done.append((face_id, distance, direction))
        sync_edits._undo.append((sync_edits._key(doc), frozenset(), None, "move", face_id))

    def join_moves(doc, count):
        assert count == len(done)

    def undo(doc):
        doc.moved = 0.0
        return {"status": "undone"}

    for each in (move_face, join_moves, undo):
        monkeypatch.setattr(sync_edits, each.__name__, each)
    return done


def test_a_named_size_is_changed_until_the_volume_is_right():
    plate = _Plate()
    reply = measuring.goal_seek(plate, "volume", 90_000, "Thick")
    assert reply["status"] == "reached"
    assert reply["now"] == pytest.approx(90_000, abs=1)
    assert reply["changed"] == {
        "size": "Thick",
        "from": 20.0,
        "to": pytest.approx(15.0, abs=1e-3),
        "unit": "mm",
    }
    assert plate.thick.Value == pytest.approx(0.015, abs=1e-6)


def test_a_weight_needs_a_material_and_then_works():
    with pytest.raises(ValueError, match="no material"):
        measuring.goal_seek(_Plate(), "mass", 1.0, "Thick")
    reply = measuring.goal_seek(_Plate(density=7800.0), "mass", 0.468, "Thick")
    assert reply["changed"]["to"] == pytest.approx(10.0, abs=1e-3) and reply["unit"] == "kg"


def test_a_target_out_of_reach_puts_the_size_back():
    plate = _Plate(most=0.03)  # a feature fails above 30 mm: 180,000 mm3
    reply = measuring.goal_seek(plate, "volume", 500_000, "Thick")
    assert "was not reached" in reply["error"] and reply["as_before"] is True
    assert plate.thick.Value == 0.02
    unrelated = measuring.goal_seek(_Plate(), "volume", 90_000, "Other")
    assert "does not change what is measured" in unrelated["error"]


def test_a_flat_face_of_an_imported_part_is_moved_and_it_is_one_undo(moves):
    plate = _Plate()
    reply = measuring.goal_seek(plate, "volume", 90_000, face_id=2)
    assert reply["changed"] == {"face_id": 2, "moved_out_mm": pytest.approx(-5.0, abs=1e-3)}
    assert plate.height == pytest.approx(0.015, abs=1e-6)
    assert {(face_id, along) for face_id, _, along in moves} == {(2, (0.0, 0.0, 1.0))}


def test_a_face_that_cannot_go_that_far_is_put_back(moves):
    plate = _Plate()
    reply = measuring.goal_seek(plate, "volume", 900_000, face_id=2)
    assert reply["as_before"] is True and plate.moved == 0.0
    assert "The closest that could be reached" in reply["error"]


def test_it_says_so_when_the_part_could_not_be_put_back(moves, monkeypatch):
    monkeypatch.setattr(sync_edits, "undo", lambda doc: {"error": "no"})
    reply = measuring.goal_seek(_Plate(), "volume", 900_000, face_id=2)
    assert reply["as_before"] is False and "NOT exactly as it was" in reply["note"]


def test_goal_seek_says_what_it_cannot_do(machine):
    plate = _Plate(formula="Other * 2")
    for run, why in (
        (lambda: measuring.goal_seek(machine, "volume", 1, "Thick"), "open the part"),
        (lambda: measuring.goal_seek(plate, "volume", 0, "Thick"), "cannot be"),
        (lambda: measuring.goal_seek(plate, "gap", -5, "Thick", -1, 4, 3), "cannot be"),
        (lambda: measuring.goal_seek(plate, "volume", 9), "one thing to change"),
        (lambda: measuring.goal_seek(plate, "volume", 9, "Thick", 2), "one thing to change"),
        (lambda: measuring.goal_seek(plate, "volume", 9, "Thick"), "follows a formula"),
        (lambda: measuring.goal_seek(plate, "volume", 9, face_id=4), "Only a flat face"),
        (lambda: measuring.goal_seek(plate, "size", 9, "Thick"), "'of' is one of"),
    ):
        with pytest.raises(ValueError, match=why):
            run()
    there = measuring.goal_seek(_Plate(), "volume", 120_000, "Thick")
    assert there["status"] == "already_there"


# --- the manager ------------------------------------------------------------


def test_the_manager_reaches_each_action_and_turns_a_refusal_into_an_error():
    documents = MagicMock()
    documents.get_active_document.return_value = plate = _Plate()
    manager = QueryManager(documents)

    def watch(action, name="w", at_least=None):
        return manager.watch(action, name, "gap", at_least, None, None, None, 4, 3, "")

    assert watch("watch", at_least=25)["status"] == "watching"
    assert watch("watches")["count"] == 1
    assert watch("unwatch")["status"] == "removed"
    assert "no watch" in watch("unwatch")["error"]
    assert manager.goal_seek("volume", 90_000, "Thick", -1, -1, -1)["status"] == "reached"
    assert plate.thick.Value == pytest.approx(0.015, abs=1e-6)
    assert "error" in manager.goal_seek("volume", 0, "Thick", -1, -1, -1)
    assert manager.measure_gap(None, None, 4, 5)["angle_degrees"] == 0.0
