"""Synchronous face edits on a body without history, and their own undo."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import sync_edits

E_INVALIDARG = "The parameter is incorrect."


class _Face:
    def __init__(self, face_id, box, normal):
        self.ID = face_id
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
        self.ordered = ordered
        self.length = 0.5
        self.turned = 0.0
        self.rules_off = False
        self.rules_log = []
        self.calls = []
        self.features = [object()] if ordered else []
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
        self.model = model
        self.Models = MagicMock()
        self.Models.Count = 1
        self.Models.Item.return_value = model
        self._made = []

    def _faces(self):
        # New objects on every read, like Solid Edge after an edit.
        end = _Face(7, (self.length, -0.01, -0.01, self.length, 0.01, 0.01), (1.0, 0.0, 0.0))
        start = _Face(3, (0.0, -0.01, -0.01, 0.0, 0.01, 0.01), (-1.0, 0.0, 0.0))
        self._made = [start, end]
        return self._made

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
        assert rest == (True, False, 0, None, 0, None, 0.0)
        self.ordered = False

    def SuspendLiveRules(self, off):  # noqa: N802 - COM member name
        self.rules_off = off
        self.rules_log.append(off)


@pytest.fixture(autouse=True)
def _empty():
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


def test_undo_moves_the_face_back_by_its_id_and_redo_moves_it_again():
    doc = _Doc()
    sync_edits.move_face(doc, 1, 0.01)
    assert sync_edits.has_record(doc)
    undone = sync_edits.undo(doc)
    assert undone == {"status": "undone", "type": "face_move", "face_id": 7, "distance": -0.01}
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
