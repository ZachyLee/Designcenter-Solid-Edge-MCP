"""Synchronous face edits on a body without history, and their own undo."""

from __future__ import annotations

import contextlib
import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import errors, sync_edits

E_INVALIDARG = "The parameter is incorrect."


class _Round:
    def __init__(self, radius):
        self.Radius = radius


class _Flat:
    @property
    def Radius(self):  # noqa: N802 - COM member name
        raise RuntimeError("a plane has no radius")


class _Face:
    def __init__(self, face_id, box, normal, radius=None):
        self.ID = face_id
        self.Geometry = _Flat() if radius is None else _Round(radius)
        self.box = list(box)
        self.normal = normal
        self.stale = False

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        # Two 3-element buffers, as the real Solid Edge 2026 demands.
        assert low == [0.0] * 3 and high == [0.0] * 3
        if self.stale:
            raise RuntimeError("E_FAIL")
        return (tuple(self.box[:3]), tuple(self.box[3:]))

    def GetNormal(self, count, params, buffer):  # noqa: N802 - COM member name
        assert count == 1 and len(params) == 2 and buffer == [0.0] * 3
        return (params, self.normal)


class _Faces:
    def __init__(self, faces):
        self.faces = faces
        self.Count = len(faces)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.faces[index - 1]


class _Doc:
    """A shaft along x, 0 to 0.5 m: face id 7 is the end at x = 0.5."""

    def __init__(self, name="shaft.par", ordered=True):
        self.FullName = name
        self.Type = 1
        self.cannot_convert = ""
        self.ordered = ordered
        self.length = 0.5
        self.turned = 0.0
        self.rules_off = False
        self.rules_log = []
        self.calls = []
        self.radius = 0.0127
        self.holes = {11: 0.005, 12: 0.005}
        self.refuses_radiate = False
        self.ModelingMode = 2 if ordered else 1
        feature = MagicMock()
        feature.ModelingModeType = 2
        self.features = [feature] if ordered else []
        model = MagicMock()
        model.Features.Count = len(self.features)
        model.Features.Item.side_effect = lambda index: self.features[index - 1]
        model.Body.Faces.side_effect = lambda query: _Faces(self._faces())
        model.Body.GetFaceByFaceID.side_effect = lambda face_id: {
            face.ID: face for face in self._faces()
        }.get(face_id)
        model.SyncLinearMove.side_effect = self._linear_move
        model.SyncRotate.side_effect = self._rotate
        model.ResizeRounds.Add.side_effect = self._resize
        model._oleobj_.GetIDsOfNames.return_value = 182
        model._oleobj_.InvokeTypes.side_effect = self._radiate
        self.model = model
        self.Models = MagicMock()
        self.Models.Count = 1
        self.Models.Item.return_value = model
        self._made = []

    def _faces(self):
        # New objects on every read, like Solid Edge after an edit.
        end = _Face(7, (self.length, -0.01, -0.01, self.length, 0.01, 0.01), (1.0, 0.0, 0.0))
        start = _Face(3, (0.0, -0.01, -0.01, 0.0, 0.01, 0.01), (-1.0, 0.0, 0.0))
        side = _Face(5, (0.0, -0.01, -0.01, self.length, 0.01, 0.01), (0.0, 1.0, 0.0), self.radius)
        holes = [
            _Face(face_id, (0.1, 0.0, 0.0, 0.1, 0.0, 0.0), (0.0, 1.0, 0.0), radius)
            for face_id, radius in self.holes.items()
        ]
        self._made = [start, end, side, *holes]
        return self._made

    def _radiate(self, dispid, lcid, flags, result, types, count, faces, change, coaxial, *rest):
        # The eight typed arguments that worked on Solid Edge 2026.
        assert (dispid, lcid, flags, result) == (182, 0, 1, (24, 0))
        assert types == (
            (3, 1),
            (0x2009, 1),
            (5, 1),
            (11, 1),
            (0x4003, 1),
            (0x6005, 1),
            (0x6003, 1),
            (0x6009, 1),
        )
        assert (count, coaxial, rest) == (1, False, (0, [], [], []))
        assert not self.ordered, "a radiate on an ordered body hangs on a message box"
        assert len(faces) == 1 and not faces[0].stale
        self.calls.append(("radiate", faces[0].ID, change, self.rules_off))
        if self.refuses_radiate:
            return
        if faces[0].ID == 5:
            self.radius += change
        else:
            for face_id in self.holes if not self.rules_off else [faces[0].ID]:
                self.holes[face_id] += change

    def _check(self, faces):
        if self.ordered:
            raise RuntimeError(E_INVALIDARG)
        assert len(faces) == 1 and not faces[0].stale
        for face in self._made:
            face.stale = True

    def _linear_move(self, count, faces, connected, precedence, *rest):
        self._check(faces)
        _, x, y, z, dx, dy, dz, _, distance, copy, detach = rest
        assert (count, connected, precedence, copy, detach) == (1, 0, 1, False, False)
        self.calls.append(("move", faces[0].ID, (x, y, z), (dx, dy, dz), distance, self.rules_off))
        # As the real Solid Edge 2026: the sign of the distance is ignored.
        self.length += abs(distance) * dx * (1 if faces[0].ID == 7 else 0)

    def _rotate(self, count, faces, connected, precedence, *rest):
        self._check(faces)
        self.calls.append(("turn", faces[0].ID, rest[1:4], rest[5:8], rest[8], self.rules_off))
        self.turned += rest[8]

    def _resize(self, count, faces, radius):
        self._check(faces)
        self.calls.append(("resize", faces[0].ID, radius))

    def MoveToSynchronous(self, feature, *rest):  # noqa: N802 - COM member name
        assert feature is self.features[0]
        # SheetMetalDocument (Type 4) has no eighth argument, VolumeDifference.
        assert rest == (True, False, 0, None, 0, None, 0.0)[: 6 if self.Type == 4 else 7]
        if self.cannot_convert:
            return (1, (self.cannot_convert,), 0, ())
        self.ordered = False
        feature.ModelingModeType = 1

    def SuspendLiveRules(self, off):  # noqa: N802 - COM member name
        self.rules_off = off
        self.rules_log.append(off)


@pytest.fixture(autouse=True)
def _empty(monkeypatch):
    # A fake is no dispatch object to wrap.
    monkeypatch.setattr(sync_edits, "late_bound", lambda item: item)
    sync_edits.forget()
    yield
    sync_edits.forget()


def test_move_along_the_normal_makes_an_imported_body_synchronous_first():
    doc = _Doc()
    reply = sync_edits.move_face(doc, 1, 0.01)
    assert doc.length == pytest.approx(0.51)
    assert reply["status"] == "moved"
    assert reply["made_synchronous"] is True
    assert reply["face_id"] == 7
    assert reply["direction"] == [1.0, 0.0, 0.0]
    # From the middle of the face, with the rules left on.
    assert doc.calls == [("move", 7, (0.5, 0.0, 0.0), (1.0, 0.0, 0.0), 0.01, False)]
    assert doc.rules_log == []


def test_a_synchronous_body_is_not_converted_again():
    doc = _Doc(ordered=False)
    assert sync_edits.move_face(doc, 1, -0.02)["made_synchronous"] is False
    assert doc.length == pytest.approx(0.48)
    # A minus distance reaches Solid Edge as a plus distance the other way.
    assert doc.calls[-1][3:5] == ((-1.0, 0.0, 0.0), 0.02)


def test_a_given_direction_is_made_a_unit_vector_and_face_id_wins():
    doc = _Doc(ordered=False)
    reply = sync_edits.move_face(doc, 0, 0.005, direction=(3.0, 0.0, 0.0), face_id=7)
    assert reply["direction"] == [1.0, 0.0, 0.0]
    assert doc.length == pytest.approx(0.505)


def test_only_this_face_switches_live_rules_off_and_always_back_on():
    doc = _Doc(ordered=False)
    reply = sync_edits.move_face(doc, 1, 0.01, only_this_face=True)
    assert reply["live_rules"] == "off for this edit"
    assert doc.calls[0][-1] is True
    assert doc.rules_log == [True, False]

    doc.model.SyncLinearMove.side_effect = RuntimeError("no")
    with pytest.raises(RuntimeError):
        sync_edits.move_face(doc, 1, 0.01, only_this_face=True)
    assert doc.rules_log == [True, False, True, False]


class _Frame:
    """A hollow post along x: ends 7 and 11 (inner), a hole 12, far end 3, a side 5."""

    def __init__(self, name="frame.par", answers=()):
        self.FullName = name
        self.Type = 1
        self.ModelingMode = 1
        self.boxes = {
            3: [0.0, 0, 0, 0.0, 1, 1],
            5: [0.0, 0, 0, 0.5, 1, 1],
            7: [0.5, 0, 0, 0.5, 1, 1],
            11: [0.49, 0, 0, 0.49, 1, 1],
            12: [0.45, 0, 0, 0.46, 1, 1],
        }
        self.answers = list(answers)  # per move: "" works, "refuse", "break"
        self.seen = []
        self.rules_off = False
        self.model = MagicMock()
        self.model.Features.Count = 0
        self.model.ScaleBodyFeatures.Count = 0
        self.model.Body.Faces.side_effect = lambda query: _Faces(self._faces())
        self.model.Body.GetFaceByFaceID.side_effect = lambda face_id: next(
            (face for face in self._faces() if face_id == face.ID), None
        )
        self.model.SyncLinearMove.side_effect = self._move
        self.Models = MagicMock(Count=1)
        self.Models.Item.return_value = self.model

    def _faces(self):
        type(self.model.Body).Volume = self.boxes[5][3]
        return [_Face(face_id, box, (1, 0, 0)) for face_id, box in self.boxes.items()]

    def SuspendLiveRules(self, off):  # noqa: N802 - COM member name
        self.rules_off = off

    def _move(self, count, faces, connected, precedence, *rest):
        assert count == len(faces) and (connected, precedence) == (0, 1)
        self.seen.append(([face.ID for face in faces], round(rest[4] * rest[8], 6), self.rules_off))
        answer = self.answers.pop(0) if self.answers else ""
        if answer == "refuse":
            raise RuntimeError("E_FAIL")
        if answer == "break":
            del self.boxes[12]
        for face in faces:
            if face.ID in self.boxes:
                self.boxes[face.ID][0] += rest[4] * rest[8]
                self.boxes[face.ID][3] += rest[4] * rest[8]
        self.boxes[5][3] += rest[4] * rest[8]


@pytest.fixture
def copies(monkeypatch):
    """The answers for each copy that is made to try a move on, and the copies themselves."""
    answers, made = [], []

    @contextlib.contextmanager
    def copy_of(doc):
        copy = _Frame("trial.par", answers.pop(0) if answers else ())
        copy.boxes = {face_id: list(box) for face_id, box in doc.boxes.items()}
        made.append(copy)
        yield copy

    monkeypatch.setattr(sync_edits.wall_trial, "copy_of", copy_of)
    return answers, made


def test_several_faces_move_in_one_edit_and_go_back_together(copies):
    doc = _Frame()
    reply = sync_edits.move_faces(doc, [7, 11, 12, 7], 0.05, (2.0, 0.0, 0.0), True)
    assert reply["face_ids"] == [7, 11, 12] and "Walls were not checked" in reply["note"]
    undone = sync_edits.undo(doc)
    assert undone["status"] == "undone" and undone["as_before"] is True
    assert doc.seen == [([7, 11, 12], 0.01, True)] * 5 + [([7, 11, 12], -0.01, True)] * 5
    assert len(copies[1]) == 2


def test_a_wrong_shape_on_the_copy_leaves_the_part_alone(copies):
    copies[0].append(["break"])
    doc = _Frame()
    with pytest.raises(sync_edits.EditRefused, match="1 faces are gone.*left out"):
        sync_edits.move_faces(doc, [7, 11], 0.05, (1.0, 0.0, 0.0), True)
    assert doc.seen == [] and not sync_edits.has_record(doc)


def test_a_chosen_face_lost_in_the_first_step_is_told_as_a_face_left_out(copies):
    copies[0].append(["break"])  # the second step does not find face 12 any more
    doc = _Frame()
    with pytest.raises(sync_edits.EditRefused, match="1 faces are gone.*left out") as told:
        sync_edits.move_faces(doc, [7, 12], 0.05, (1.0, 0.0, 0.0), True)
    assert "steps" not in str(told.value) and doc.seen == []


def test_a_wrong_shape_on_the_part_itself_is_told(copies):
    doc = _Frame(answers=["break"])
    with pytest.raises(sync_edits.EditRefused, match="WRONG now"):
        sync_edits.move_faces(doc, [7, 11], 0.05, (1.0, 0.0, 0.0), True)


def test_a_refused_step_is_tried_again_then_one_go_then_with_live_rules(copies):
    copies[0].append(["refuse"] * 6)
    doc = _Frame(answers=["refuse"])
    sync_edits.move_faces(doc, [7, 11, 12], -0.05, (1.0, 0.0, 0.0), True)
    assert [each[1:] for each in copies[1][0].seen] == (
        [(-0.01, True)] * 3 + [(-0.05, True)] * 3 + [(-0.01, False)] * 5
    )
    assert [each[1:] for each in doc.seen] == [(-0.01, False)] * 6
    assert doc.boxes[7][0] == pytest.approx(0.45)


@pytest.mark.parametrize(("distance", "steps"), [(0.004, 1), (0.03, 3), (0.031, 4), (1.0, 20)])
def test_a_long_move_goes_in_small_steps(copies, distance, steps):
    doc = _Frame()
    sync_edits.move_faces(doc, [7, 11, 12], distance, (1.0, 0.0, 0.0), True)
    assert len(doc.seen) == steps
    assert doc.boxes[7][0] == pytest.approx(0.5 + distance)


def test_a_move_that_stops_partway_says_how_far_it_came(copies):
    doc = _Frame(answers=["", "", "refuse", "refuse", "refuse"])
    with pytest.raises(sync_edits.EditRefused, match="only 2 of 5"):
        sync_edits.move_faces(doc, [7, 11, 12], 0.05, (1.0, 0.0, 0.0), True)


def test_a_move_that_only_the_part_refuses_goes_on_to_the_next_way(copies):
    doc = _Frame(answers=["refuse"] * 3)
    sync_edits.move_faces(doc, [7, 11, 12], 0.05, (1.0, 0.0, 0.0), True)
    assert [each[1:] for each in doc.seen] == [(0.01, True)] * 3 + [(0.05, True)]
    assert len(copies[1]) == 2 and copies[1][1].seen[0][1:] == (0.05, True)


def test_a_part_that_refuses_every_way_is_unchanged_and_says_so(copies):
    doc = _Frame(answers=["refuse"] * 9)
    with pytest.raises(sync_edits.EditRefused, match="unchanged.*on the part.*E_FAIL"):
        sync_edits.move_faces(doc, [7, 11, 12], 0.05, (1.0, 0.0, 0.0), True)
    assert doc.boxes[7][0] == 0.5 and not sync_edits.has_record(doc)


def test_a_move_refused_in_every_way_leaves_the_part_alone(copies):
    copies[0].append(["refuse"] * 9)
    doc = _Frame()
    with pytest.raises(sync_edits.EditRefused, match="Nothing was moved.*E_FAIL"):
        sync_edits.move_faces(doc, [7, 11, 12], -0.05, (1.0, 0.0, 0.0), True)
    assert doc.seen == []


@pytest.mark.parametrize(
    ("ids", "direction", "says"),
    [
        ([7, 11], None, "direction"),
        ([7, 99], (1.0, 0.0, 0.0), "99"),
        ([7, -1], (1, 0, 0), "under 0"),
    ],
)
def test_several_faces_are_refused_before_anything_moves(ids, direction, says):
    doc = _Doc(ordered=False)
    with pytest.raises(ValueError, match=says):
        sync_edits.move_faces(doc, ids, 0.05, direction)
    assert doc.calls == [] and not sync_edits.has_record(doc)


def test_undo_moves_the_face_back_by_its_id_and_redo_moves_it_again():
    doc = _Doc()
    sync_edits.move_face(doc, 1, 0.01)
    assert sync_edits.has_record(doc)
    undone = sync_edits.undo(doc)
    assert undone == {
        "status": "undone",
        "type": "face_move",
        "face_id": 7,
        "distance": -0.01,
        "faces_changed": 2,
        "face_ids_changed": [7, 5],
    }
    assert doc.length == pytest.approx(0.5)
    assert sync_edits.undo(doc) == {"error": sync_edits.NOTHING_TO_UNDO}
    assert sync_edits.redo(doc)["status"] == "redone"
    assert doc.length == pytest.approx(0.51)
    assert sync_edits.redo(doc) == {"error": sync_edits.NOTHING_TO_REDO}


def test_a_failed_undo_can_be_tried_again():
    doc = _Doc(ordered=False)
    sync_edits.move_face(doc, 1, 0.01)
    working = doc.model.SyncLinearMove.side_effect
    doc.model.SyncLinearMove.side_effect = RuntimeError("busy")
    with pytest.raises(RuntimeError):
        sync_edits.undo(doc)
    doc.model.SyncLinearMove.side_effect = working
    assert sync_edits.undo(doc)["status"] == "undone"
    assert doc.length == pytest.approx(0.5)


def test_each_document_has_its_own_record_and_forget_drops_one():
    shaft, plate = _Doc("shaft.par", ordered=False), _Doc("plate.par", ordered=False)
    sync_edits.move_face(shaft, 1, 0.01)
    sync_edits.move_face(plate, 1, 0.02)
    sync_edits.forget(shaft)
    assert not sync_edits.has_record(shaft)
    assert sync_edits.undo(plate)["distance"] == -0.02
    assert shaft.length == pytest.approx(0.51)


def test_turn_and_its_undo():
    doc = _Doc()
    reply = sync_edits.rotate_face(doc, 1, (0.5, 0.0, 0.0), (0.5, 0.0, 0.1), math.radians(5))
    assert reply["status"] == "rotated" and reply["made_synchronous"] is True
    assert doc.calls == [("turn", 7, (0.5, 0.0, 0.0), (0.5, 0.0, 0.1), math.radians(5), False)]
    sync_edits.undo(doc)
    assert doc.turned == pytest.approx(0.0)


def test_resize_round_leaves_no_undo_record():
    doc = _Doc()
    reply = sync_edits.resize_round(doc, 1, 0.003)
    assert reply["status"] == "resized" and "Delete the feature" in reply["undo"]
    assert doc.calls == [("resize", 7, 0.003)]
    assert not sync_edits.has_record(doc)


@pytest.mark.parametrize(
    "call, message",
    [
        (lambda doc: sync_edits.move_face(doc, 9, 0.01), "Invalid face index: 9"),
        (lambda doc: sync_edits.move_face(doc, 0, 0.01, face_id=99), "no face with id 99"),
        (lambda doc: sync_edits.resize_round(doc, 1, 0.0), "more than zero"),
        (
            lambda doc: sync_edits.rotate_face(doc, 1, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 1.0),
            "same point",
        ),
    ],
)
def test_bad_input_is_refused_before_solid_edge_is_asked(call, message):
    doc = _Doc()
    with pytest.raises(ValueError, match=message):
        call(doc)
    assert doc.calls == [] and doc.ordered is True


def test_an_edit_that_fails_on_a_body_with_nothing_to_convert_raises_the_first_error():
    doc = _Doc(ordered=False)
    doc.model.SyncLinearMove.side_effect = RuntimeError("first")
    with pytest.raises(RuntimeError, match="first"):
        sync_edits.move_face(doc, 1, 0.01)
    assert not sync_edits.has_record(doc)


def test_when_the_convert_itself_fails_the_first_error_is_the_one_reported():
    doc = _Doc(ordered=False)
    doc.features = [object()]
    doc.model.Features.Count = 1
    doc.MoveToSynchronous = MagicMock(side_effect=RuntimeError("already synchronous"))
    doc.model.SyncLinearMove.side_effect = RuntimeError("first")
    with pytest.raises(RuntimeError, match="first"):
        sync_edits.move_face(doc, 1, 0.01)


def test_resize_cylinder_makes_the_body_synchronous_first_and_changes_the_radius():
    doc = _Doc()
    reply = sync_edits.resize_cylinder(doc, 0, 0.015, face_id=5)
    assert not doc.ordered and doc.ModelingMode == 1
    assert doc.calls == [("radiate", 5, pytest.approx(0.0023), False)]
    assert reply["status"] == "resized" and reply["made_synchronous"] is True
    assert reply["old_radius"] == pytest.approx(0.0127)
    assert reply["radius"] == pytest.approx(0.015) and reply["diameter"] == pytest.approx(0.03)
    assert reply["faces_changed"] == 1 and reply["face_ids_changed"] == [5]


def test_resize_cylinder_reports_equal_holes_that_changed_together():
    doc = _Doc(ordered=False)
    reply = sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11)
    assert reply["faces_changed"] == 2 and reply["live_rules"] == "on"
    assert reply["made_synchronous"] is False


def test_resize_cylinder_only_this_face_switches_the_live_rules_back_on():
    doc = _Doc(ordered=False)
    reply = sync_edits.resize_cylinder(doc, 0, 0.006, only_this_face=True, face_id=11)
    assert reply["faces_changed"] == 1 and doc.holes == {11: pytest.approx(0.006), 12: 0.005}
    assert doc.rules_log == [True, False]


def test_resize_cylinder_undo_and_redo():
    doc = _Doc(ordered=False)
    sync_edits.resize_cylinder(doc, 0, 0.0104, face_id=5)
    assert sync_edits.undo(doc)["radius"] == pytest.approx(0.0127)
    assert sync_edits.redo(doc)["radius"] == pytest.approx(0.0104)
    assert [call[2] for call in doc.calls] == [
        pytest.approx(-0.0023),
        pytest.approx(0.0023),
        pytest.approx(-0.0023),
    ]


def test_resize_cylinder_says_so_when_solid_edge_changes_nothing():
    doc = _Doc(ordered=False)
    doc.refuses_radiate = True
    with pytest.raises(RuntimeError, match="did not give the face the new radius"):
        sync_edits.resize_cylinder(doc, 0, 0.015, face_id=5)
    assert not sync_edits.has_record(doc)


def test_resize_cylinder_refuses_a_flat_face_and_a_same_radius():
    doc = _Doc(ordered=False)
    with pytest.raises(ValueError, match="not round"):
        sync_edits.resize_cylinder(doc, 0, 0.015, face_id=7)
    assert sync_edits.resize_cylinder(doc, 0, 0.0127, face_id=5)["status"] == "unchanged"
    with pytest.raises(ValueError, match="more than zero"):
        sync_edits.resize_cylinder(doc, 0, 0.0, face_id=5)
    assert doc.calls == []


class _Box:
    """Stands in for the dialog watcher: Solid Edge showed its box ``dismissed`` times."""

    dismissed = 1

    def __init__(self, prefixes):
        self.prefixes = prefixes

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def test_a_move_solid_edge_refuses_with_its_box_is_an_error_and_is_not_tried_again(monkeypatch):
    monkeypatch.setattr(sync_edits, "dismiss_informational_dialog", _Box)
    doc = _Doc(ordered=False)
    doc.features = [object()]
    doc.model.Features.Count = 1
    doc.MoveToSynchronous = MagicMock()
    with pytest.raises(sync_edits.EditRefused, match="only_this_face"):
        sync_edits.move_face(doc, 1, 0.0127)
    # Not converted and run again: the box was the answer.
    doc.MoveToSynchronous.assert_not_called()
    assert doc.model.SyncLinearMove.call_count == 1
    assert not sync_edits.has_record(doc)


def test_a_radius_solid_edge_refuses_names_the_new_hole_as_the_other_way(monkeypatch):
    monkeypatch.setattr(sync_edits, "dismiss_informational_dialog", _Box)
    monkeypatch.setattr(sync_edits, "invoke_method", MagicMock())
    doc = _Doc(ordered=False)
    with pytest.raises(sync_edits.EditRefused, match="create_hole"):
        sync_edits._radiate(doc, object(), 0.0095, False)


def test_both_boxes_are_watched_for():
    assert sync_edits._REFUSED == (
        "The requested modification cannot be made.",
        "The attempted modification cannot be made.",
    )


def test_a_move_says_every_face_that_changed_not_only_the_one_asked():
    doc = _Doc(ordered=False)
    reply = sync_edits.move_face(doc, 1, 0.01, face_id=7)
    # The end face moved and the round side got longer with it.
    assert reply["faces_changed"] == 2
    assert sorted(reply["face_ids_changed"]) == [5, 7]
    assert "faces_gone" not in reply


def test_an_undo_says_the_faces_it_changed_too():
    doc = _Doc(ordered=False)
    sync_edits.move_face(doc, 1, 0.01, face_id=7)
    reply = sync_edits.undo(doc)
    assert reply["status"] == "undone" and sorted(reply["face_ids_changed"]) == [5, 7]


def test_faces_that_went_are_counted():
    doc = _Doc(ordered=False)
    before = sync_edits._boxes(doc)
    doc.holes = {11: 0.005}  # the two half holes merged into one face
    reply = sync_edits._followers(before, doc)
    assert reply["faces_gone"] == 1 and reply["face_ids_gone"] == [12]


def test_the_first_move_of_an_imported_part_says_its_faces_too():
    # That move also converts the part; the reply used to leave the list out.
    doc = _Doc(ordered=True)
    reply = sync_edits.move_face(doc, 1, 0.01, face_id=7)
    assert reply["made_synchronous"] is True
    assert sorted(reply["face_ids_changed"]) == [5, 7]


def _named(name):
    feature = MagicMock()
    feature.Name = name
    feature.ModelingModeType = 1
    return feature


def test_undo_does_not_take_back_a_face_edit_from_before_a_newer_feature():
    doc = _Doc(ordered=False)
    sync_edits.resize_cylinder(doc, 0, 0.0104, face_id=5)
    doc.features.append(_named("Hole 1"))
    doc.model.Features.Count = 1
    reply = sync_edits.undo(doc)
    assert "Hole 1" in reply["error"] and "delete_last" in reply["error"]
    assert doc.radius == pytest.approx(0.0104)
    # With the hole deleted, the face edit is the last change again.
    doc.features.clear()
    doc.model.Features.Count = 0
    assert sync_edits.undo(doc)["status"] == "undone"
    assert doc.radius == pytest.approx(0.0127)


def test_a_sheet_metal_part_is_converted_without_the_eighth_argument():
    doc = _Doc("cover.psm")
    doc.Type = 4
    assert sync_edits.move_face(doc, 1, 0.01, face_id=7)["made_synchronous"] is True


@pytest.mark.parametrize(
    "edit",
    [
        lambda doc: sync_edits.move_face(doc, 1, 0.01, face_id=7),
        lambda doc: sync_edits.resize_cylinder(doc, 0, 0.015, face_id=5),
    ],
)
def test_a_part_that_cannot_be_converted_is_refused_with_the_reason_and_left_alone(edit):
    doc = _Doc("fan.psm")
    doc.Type = 4
    doc.cannot_convert = "Contour Flange 1 : The feature cannot be created"
    with pytest.raises(sync_edits.ConvertRefused, match="Contour Flange 1") as refused:
        edit(doc)
    # The other way: an adjustable part refuses too, but its sizes can be set (issue 11).
    assert "manage_variable" in str(refused.value)
    # Setting the mode after a refusal made the body unreadable on Solid Edge 2026.
    assert doc.ModelingMode == 2 and doc.calls == []


def test_a_feature_that_was_converted_with_another_is_not_converted_again():
    doc = _Doc()
    doc.features.insert(0, _named("Tab 1"))  # synchronous by now
    doc.model.Features.Count = 2
    calls = []

    def convert(feature, *rest):
        calls.append(feature)
        feature.ModelingModeType = 1

    doc.MoveToSynchronous = convert
    assert sync_edits.make_synchronous(doc) == 1
    assert calls == [doc.features[1]]


def test_an_undo_says_whether_the_part_is_as_it_was():
    doc = _Doc(ordered=False)
    doc.model.Body.Volume = 7.41e-4
    sync_edits.move_face(doc, 1, 0.01, face_id=7)
    doc.model.Body.Volume = 7.41e-4 * (1 + 5e-6)  # rounding of a real exact undo
    assert sync_edits.undo(doc)["as_before"] is True

    doc.model.Body.Volume = 7.41e-4
    sync_edits.move_face(doc, 1, 0.01, face_id=7)
    doc.model.Body.Volume = 6.26e-4  # a face that followed the first move stayed where it was
    reply = sync_edits.undo(doc)
    assert reply["status"] == "undone" and reply["as_before"] is False
    assert "626000.0 mm3 (was 741000.0)" in reply["note"]


def test_an_undo_with_faces_that_merged_is_not_as_before():
    doc = _Doc(ordered=False)
    doc.model.Body.Volume = 7.41e-4
    sync_edits.move_face(doc, 1, 0.01, face_id=7)
    doc.holes = {11: 0.005}
    assert sync_edits.undo(doc)["as_before"] is False


class _HolesDoc(_Doc):
    """Holes 11 and 12, which find_holes makes into a hole and a pattern with one copy.

    As on Solid Edge 2026: SyncRadiate is refused on them, a new diameter goes to both, and
    the copy's face gets a new id.
    """

    def __init__(self, finds=True):
        super().__init__(name="plate.par", ordered=False)
        self.finds = finds
        self.changes_shape = True
        self.next_id = 100
        self.copy = 12
        self.silent = None
        hole, pattern, data = MagicMock(), MagicMock(), MagicMock()
        hole.Name, pattern.Name = "Hole_1", "Pattern_1"
        hole.Faces.side_effect = lambda query: _Faces([_Face(11, [0.0] * 6, None)])
        pattern.Faces.side_effect = lambda query: _Faces([_Face(self.copy, [0.0] * 6, None)])
        pattern.GetInputFeatures.side_effect = lambda buffer: (hole,)
        pattern.NumberOfOccurrences = 22
        hole.HoleData = data
        type(data).HoleDiameter = property(lambda _: self.label, self._set_diameter)
        self.label = 0.01
        self.hole = hole
        other = MagicMock(HoleData=data)
        other.Name = "Hole_2"
        other.Faces.side_effect = pattern.Faces.side_effect
        for name, found in (("Holes", hole), ("Patterns", pattern)):
            collection = getattr(self.model, name)
            collection.Count = 0
            collection.Item.side_effect = [None, found, other].__getitem__
            collection._oleobj_.InvokeTypes.side_effect = self._finder(collection)

    def _finder(self, collection):
        def find(dispid, lcid, flags, result, types, count, items, *rest):
            assert count == len(items) and types[0] == (3, 1) and types[1] == (0x2009, 1)
            if not self.finds:
                raise errors._ComError(-2147467259, "Unspecified error", None, None)
            # The second hole goes from Holes into the pattern.
            holes, patterns = self.model.Holes, self.model.Patterns
            holes.Count, patterns.Count = (2, 0) if collection is holes else (1, 1)
            return (1, ())

        return find

    def _set_diameter(self, _, value):
        self.label = value
        if self.changes_shape:
            self.next_id += 1
            self.copy = self.next_id
            self.holes = {11: value / 2, self.copy: value / 2}

    def _faces(self):
        faces = super()._faces()
        for face in faces:
            if face.ID in self.holes:
                x = 0.1 if face.ID == 11 else 0.3
                face.box = [x, 0.0, 0.0, x, 0.0, 0.0]
            if self.silent == face.ID:
                face.Geometry = MagicMock(spec=["Type"], Type=sync_edits._CYLINDER)
                radius = self.holes[face.ID]
                face.GetParamRange = lambda low, high: ((0.0, 0.0), (2 * math.pi, 1.0))
                face.GetPointAtParam = lambda count, at, buffer, r=radius: (
                    at,
                    (r * math.cos(at[0]), r * math.sin(at[0]), at[1])
                    + (r * math.cos(at[2]), r * math.sin(at[2]), at[3]),
                )
                face.GetNormal = lambda count, at, buffer: (
                    at,
                    (math.cos(at[0]), math.sin(at[0]), 0.0, math.cos(at[2]), math.sin(at[2]), 0.0),
                )
        return faces


def test_find_holes_counts_by_faces_and_names_the_pattern():
    doc = _HolesDoc()
    reply = sync_edits.find_holes(doc)
    assert reply["status"] == "found" and reply["hole_count"] == 2
    # Not Pattern.NumberOfOccurrences, which said 22.
    assert reply["holes"] == [
        {"diameter": 0.01, "count": 2, "pattern": "Pattern_1", "face_ids": [11, 12]}
    ]
    assert "warning" not in reply


def test_find_holes_on_a_shaft_finds_nothing_and_other_errors_are_not_hidden():
    doc = _HolesDoc(finds=False)
    assert sync_edits.find_holes(doc)["status"] == "no_holes_found"
    doc.model.Holes._oleobj_.InvokeTypes.side_effect = RuntimeError("Solid Edge is gone")
    with pytest.raises(RuntimeError, match="gone"):
        sync_edits.find_holes(doc)


def test_found_holes_are_sized_through_their_hole_data_and_new_face_ids_are_followed():
    doc = _HolesDoc()
    sync_edits.find_holes(doc)
    first = sync_edits.resize_cylinder(doc, 0, 0.006, face_id=12)
    assert (first["face_id"], first["faces_changed"]) == (101, 2)
    assert first["radius"] == pytest.approx(0.006) and "equal_faces_not_changed" not in first
    assert doc.calls == [], "SyncRadiate is refused on a found hole"
    sync_edits.resize_cylinder(doc, 0, 0.007, face_id=101)
    # Each undo gives the copy a new id again; the older record has to follow it.
    assert sync_edits.undo(doc)["radius"] == pytest.approx(0.006)
    assert sync_edits.undo(doc)["radius"] == pytest.approx(0.005)
    assert sync_edits.redo(doc)["radius"] == pytest.approx(0.006)
    assert sync_edits.redo(doc)["radius"] == pytest.approx(0.007)


def test_one_of_several_equal_found_holes_is_refused_before_anything_changes():
    doc = _HolesDoc()
    sync_edits.find_holes(doc)
    with pytest.raises(sync_edits.EditRefused, match="Nothing was changed"):
        sync_edits.resize_cylinder(doc, 0, 0.006, only_this_face=True, face_id=12)
    assert doc.label == 0.01 and not sync_edits.has_record(doc)


def test_a_new_label_on_the_old_shape_is_a_failure():
    doc = _HolesDoc()
    sync_edits.find_holes(doc)
    doc.changes_shape = False
    with pytest.raises(RuntimeError, match="it reads 5 mm.*No round face changed"):
        sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11)
    assert not sync_edits.has_record(doc)


def test_equal_holes_that_stay_behind_are_named():
    doc = _HolesDoc()
    sync_edits.find_holes(doc)
    doc.holes[55] = 0.005
    type(doc.hole.HoleData).HoleDiameter = property(
        lambda _: 0.01, lambda _, value: doc.holes.update({11: value / 2, 12: value / 2})
    )
    reply = sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11)
    assert reply["faces_changed"] == 2 and reply["equal_faces_not_changed"] == [55]


def test_a_cylinder_that_does_not_say_its_radius_is_measured():
    doc = _HolesDoc()
    sync_edits.find_holes(doc)
    doc.silent = 11
    assert sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11)["radius"] == pytest.approx(0.006)


def test_a_face_edit_from_before_find_holes_can_still_be_undone(monkeypatch):
    doc = _HolesDoc()
    names = frozenset({"BodyFeature_1"})
    monkeypatch.setattr(
        sync_edits,
        "_feature_names",
        lambda _: names | ({"Hole_1"} if doc.model.Holes.Count else set()),
    )
    sync_edits.move_face(doc, 0, 0.01, face_id=7)
    sync_edits.find_holes(doc)
    assert sync_edits.undo(doc)["status"] == "undone"


class _PlateDoc(_Doc):
    """Six cylinders of 5 mm radius. As on Solid Edge 2026 a radiate takes one face, and only the
    hole that mirrors it (12 for 11) follows."""

    #: Face id -> centre x, hole or shaft, start and end of the arc.
    SHAPES = {
        11: (0.1, True, 0.0, 2 * math.pi),
        12: (-0.1, True, 0.0, 2 * math.pi),
        13: (0.2, True, 0.0, 2 * math.pi),
        14: (0.3, True, 0.0, math.pi),  # 14 and 15: one hole made of two halves
        15: (0.3, True, math.pi, 2 * math.pi),
        16: (0.4, True, 0.0, math.pi / 2),  # a rounded inside corner
        17: (0.5, False, 0.0, 2 * math.pi),  # a pin
    }

    def __init__(self):
        super().__init__(name="plate.par", ordered=False)
        self.holes = dict.fromkeys(self.SHAPES, 0.005)
        self.no_room = None
        self.model._oleobj_.InvokeTypes.side_effect = self._one

    def _one(self, dispid, lcid, flags, result, types, count, faces, change, *rest):
        assert count == len(faces) == 1
        picked = faces[0].ID
        self.calls.append(picked)
        if picked == self.no_room:
            raise sync_edits.EditRefused("no room")
        self.holes[picked] += change
        if picked in (11, 12) and not self.rules_off:
            self.holes[23 - picked] += change

    def _faces(self):
        faces = super()._faces()
        for face in faces:
            if face.ID in self.SHAPES:
                self._round(face, self.holes[face.ID], *self.SHAPES[face.ID])
        return faces

    def _round(self, face, radius, x, hole, start, end):
        side = -1.0 if hole else 1.0
        face.box = [x, 0.0, 0.0, x, 0.0, 0.0]
        face.GetParamRange = lambda low, high: ((start, 0.0), (end, 1.0))

        def points(count, at, buffer):
            u1, v1, u2, v2 = at
            return at, (
                *(x + radius * math.cos(u1), radius * math.sin(u1), v1),
                *(x + radius * math.cos(u2), radius * math.sin(u2), v2),
            )

        def normals(count, at, buffer):
            u1, _, u2, _ = at
            return at, (
                *(side * math.cos(u1), side * math.sin(u1), 0.0),
                *(side * math.cos(u2), side * math.sin(u2), 0.0),
            )

        face.GetPointAtParam, face.GetNormal = points, normals


def _sizes(doc):
    return {each: round(radius * 1000, 6) for each, radius in doc.holes.items()}


def test_all_equal_sizes_every_hole_and_no_corner_or_pin_and_one_undo_takes_it_back():
    doc = _PlateDoc()
    doc.holes[13] = 0.006  # has the new size already: an undo must leave it
    reply = sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11, all_equal=True)
    assert _sizes(doc) == {11: 6, 12: 6, 13: 6, 14: 6, 15: 6, 16: 5, 17: 5}
    assert doc.calls == [11, 14, 15], "12 followed 11 and is not done twice"
    assert reply["face_id"] == 11 and reply["old_radius"] == 0.005
    assert reply["faces_changed"] == 4 and sorted(reply["face_ids_changed"]) == [11, 12, 14, 15]
    assert reply["equal_faces_not_changed"] == [16, 17] and "warning" not in reply
    assert sync_edits.undo(doc)["faces_changed"] == 4
    assert _sizes(doc) == {11: 5, 12: 5, 13: 6, 14: 5, 15: 5, 16: 5, 17: 5}
    sync_edits.redo(doc)
    assert _sizes(doc) == {11: 6, 12: 6, 13: 6, 14: 6, 15: 6, 16: 5, 17: 5}


def test_without_all_equal_only_the_mirrored_hole_follows():
    doc = _PlateDoc()
    reply = sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11)
    assert reply["faces_changed"] == 2 and reply["equal_faces_not_changed"] == [13, 14, 15, 16, 17]
    # And after all of them one can still be sized alone.
    sync_edits.resize_cylinder(doc, 0, 0.006, face_id=13, all_equal=True)
    sync_edits.resize_cylinder(doc, 0, 0.007, face_id=12, only_this_face=True)
    assert _sizes(doc) == {11: 6, 12: 7, 13: 6, 14: 6, 15: 6, 16: 5, 17: 5}


def test_a_hole_with_no_room_is_named_and_the_others_are_done():
    doc = _PlateDoc()
    doc.no_room = 13
    reply = sync_edits.resize_cylinder(doc, 0, 0.006, face_id=11, all_equal=True)
    assert "NOT all" in reply["warning"] and "no room" in reply["warning"]
    assert 13 in reply["equal_faces_not_changed"] and doc.calls == [11, 13, 14, 15]
    assert sync_edits.undo(doc)["faces_changed"] == 4 and set(doc.holes.values()) == {0.005}
    # The picked one itself refused: an error, and nothing changed.
    with pytest.raises(sync_edits.EditRefused):
        sync_edits.resize_cylinder(doc, 0, 0.006, face_id=13, all_equal=True)
    assert set(doc.holes.values()) == {0.005}


def test_all_equal_stops_in_time_and_says_so(monkeypatch):
    monkeypatch.setattr(sync_edits, "_MOST_SECONDS", -1.0)
    reply = sync_edits.resize_cylinder(_PlateDoc(), 0, 0.006, face_id=11, all_equal=True)
    assert reply["faces_changed"] == 2 and "Call again" in reply["warning"]


def test_all_equal_with_only_this_face_is_refused():
    with pytest.raises(ValueError, match="not both"):
        sync_edits.resize_cylinder(
            _PlateDoc(), 0, 0.006, face_id=11, all_equal=True, only_this_face=True
        )


# --- a refusal that takes earlier edits back as well (27 Dec 2026) -----------


def _refuses_and_takes_all_back(doc, monkeypatch):
    """What Solid Edge did: past 60 mm it refuses, and the body is as at the last save."""
    faces = 5
    monkeypatch.setattr(sync_edits, "_state", lambda doc: (doc.length, faces))
    works = doc._linear_move

    def move(count, moved, connected, precedence, *rest):
        if rest[8] > 0.06:
            doc.length = 0.5
            raise RuntimeError("The server threw an exception.")
        works(count, moved, connected, precedence, *rest)

    doc.model.SyncLinearMove.side_effect = move


def test_a_refused_move_keeps_the_edits_made_before_it(monkeypatch):
    doc = _Doc(ordered=False)
    _refuses_and_takes_all_back(doc, monkeypatch)
    sync_edits.move_face(doc, 1, 0.01)
    sync_edits.move_face(doc, 1, 0.02)
    with pytest.raises(RuntimeError, match="threw an exception"):
        sync_edits.move_face(doc, 1, 0.07)
    assert doc.length == pytest.approx(0.53)
    assert sync_edits.undo(doc)["status"] == "undone"
    assert doc.length == pytest.approx(0.51)


def test_when_they_cannot_be_made_again_the_error_says_what_was_lost(monkeypatch):
    doc = _Doc(ordered=False)
    _refuses_and_takes_all_back(doc, monkeypatch)
    sync_edits.move_face(doc, 1, 0.01)
    monkeypatch.setattr(sync_edits, "_again", MagicMock(side_effect=RuntimeError("no")))
    with pytest.raises(sync_edits.EditRefused, match="NOT as it was before this step"):
        sync_edits.move_face(doc, 1, 0.07)
    assert not sync_edits.has_record(doc)  # the record does not fit this body any more


def test_joined_moves_are_one_undo_and_leave_other_edits_alone():
    doc, other = _Doc(ordered=False), _Doc("other.par", ordered=False)
    sync_edits.move_face(doc, 1, 0.005)
    sync_edits.move_face(other, 1, 0.001)
    sync_edits.move_face(doc, 1, 0.03)
    sync_edits.move_face(doc, 1, -0.01)
    sync_edits.join_moves(doc, 2)
    assert sync_edits.undo(doc)["distance"] == pytest.approx(-0.02)
    assert doc.length == pytest.approx(0.505)
    assert sync_edits.undo(doc)["distance"] == pytest.approx(-0.005)
    assert sync_edits.undo(other)["status"] == "undone"
