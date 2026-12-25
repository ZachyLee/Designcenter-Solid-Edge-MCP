"""Body check and repair, on a fake that answers as Solid Edge 2026 did for the damaged files."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import body_check, face_places, sync_edits
from solidedge_mcp.backends.volume_report import annotate_volume

FACE, EDGE, VERTEX = 167551075, 167551093, 167551101
WRONG_MODE = 0x807B0051


class _Raw:
    """What InvokeTypes answers: nothing can be read off it before it is late bound."""

    __slots__ = ("_real",)

    def __init__(self, real):
        self._real = real


def _raw(items):
    return tuple(_Raw(each) for each in items)


class _List:
    def __init__(self, items):
        self.items = items
        self.Count = len(items)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.items[index - 1]


class _Entity:
    """A face, an edge or a corner point; an edge gives its faces only through GetFaces."""

    def __init__(self, kind, entity_id, faces=(), edges=()):
        self.Type, self.ID = kind, entity_id
        self.Edges = _List(list(edges))
        if kind == VERTEX:
            self.Faces = _List(list(faces))
        if kind == EDGE:
            self._oleobj_ = SimpleNamespace(
                GetIDsOfNames=lambda lcid, name: name,
                InvokeTypes=lambda name, *rest: (len(faces), _raw(faces)),
            )


class _Doc:
    """A plate. ``left`` is how many faults the heal leaves."""

    def __init__(
        self, faults=(), left=0, first_pass=None, solid=True, mode=2, synchronous=False, faces=()
    ):
        self.FullName, self.Type = "plate.par", 1
        self.ModelingMode = mode
        self.synchronous = synchronous
        self.volume, self.faults, self.left = 100.0, list(faults), left
        self.history, self.future, self.healed = [], [], 0
        self.first_pass = first_pass
        self.thin, self.tiny = (), 0.0
        body = SimpleNamespace(IsSolid=solid, Faces=lambda query: _List(list(faces)))
        self.model = SimpleNamespace(
            Body=body,
            HealAndOptimizeBodyEx=self._heal,
            _oleobj_=SimpleNamespace(
                GetIDsOfNames=lambda lcid, name: name, InvokeTypes=self._invoke
            ),
        )
        self._volume()
        self.Models = _List([self.model] if solid else [])
        self.Constructions = _List([] if solid else [self.model])
        self.copies = []

    def _volume(self):
        self.model.Body.Volume = self.volume

    def _invoke(self, name, lcid, flags, result, types, *args):
        if name == "GetFaultsOfBody":
            first = _raw(each[0] for each in self.faults)
            second = _raw(each[1] for each in self.faults)
            return len(first), first, len(second), second, tuple(e[2] for e in self.faults), ()
        if name == "GetSliverFacesOfBody":
            hits = [(face, width) for face, width in self.thin if width < args[0]]
            return len(hits), _raw(h[0] for h in hits), tuple(h[1] for h in hits)
        if name == "GetSmallFacesOfBody" and self.tiny:
            return 1, _raw([_Entity(FACE, 9)]), (self.tiny,)
        return 0, (), ()

    def _heal(self, *flags):
        assert flags == (True, True, True, False, False, "")
        if self.synchronous and self.ModelingMode == 2:
            raise RuntimeError(WRONG_MODE)
        self.healed += 1
        if self.first_pass:  # the first pass swaps one fault for another
            self.history.append((self.volume, self.faults))
            self.faults, self.first_pass = self.first_pass, None
            return
        if self.left < len(self.faults):
            self.history.append((self.volume, self.faults))
            self.volume, self.faults = self.volume - 1, self.faults[: self.left]
            self._volume()

    def Undo(self):  # noqa: N802 - COM member name
        if self.history:
            self.future.append((self.volume, self.faults))
            self.volume, self.faults = self.history.pop()
            self._volume()

    def Redo(self):  # noqa: N802 - COM member name
        if self.future:
            self.history.append((self.volume, self.faults))
            self.volume, self.faults = self.future.pop()
            self._volume()

    def SaveCopyAs(self, path):  # noqa: N802 - COM member name
        self.copies.append(path)
        with open(path, "w") as file:
            file.write("copy")


def _off_edge():
    wall, side = _Entity(FACE, 405), _Entity(FACE, 20)
    return (wall, _Entity(EDGE, 401, faces=[wall, side]), 13823)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr(body_check.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(body_check, "com_hresult", lambda e: e.args[0])
    monkeypatch.setattr(body_check, "late_bound", lambda item: getattr(item, "_real", item))
    sync_edits.forget()
    yield
    sync_edits.forget()


def test_check_names_the_fault_and_the_faces_at_it():
    body = body_check.check(_Doc([_off_edge()]))["bodies"][0]
    assert body["sound"] is False and body["fault_count"] == 1
    assert body["faults"][0] == {
        "problem": "an edge does not lie on its face",
        "between": ["face 405", "edge 401"],
        "face_ids": [20, 405],
        "code": 13823,
    }


def test_check_reads_the_faces_of_a_corner_point_and_admits_an_unknown_code():
    wall = _Entity(FACE, 104)
    corner = _Entity(VERTEX, 72, faces=[wall, _Entity(FACE, 60)])
    fault = body_check.check(_Doc([(wall, corner, 99)]))["bodies"][0]["faults"][0]
    assert fault["face_ids"] == [60, 104] and fault["code"] == 99
    assert "does not explain" in fault["problem"]


def test_a_sound_part_with_a_thin_face_is_still_sound():
    doc = _Doc()
    doc.thin = ((_Entity(FACE, 27), 0.00002), (_Entity(FACE, 28), 0.0004))
    reply = body_check.check(doc)
    assert reply["sound"] is True and "note" not in reply
    assert reply["bodies"][0]["thin_faces"] == {
        "count": 1,
        "items": [{"face_id": 27, "width": 0.00002}],
    }
    doc.tiny = 2.4e-07  # square metres: Solid Edge gives an area here, not a length
    assert body_check.check(doc)["bodies"][0]["tiny_faces"]["items"] == [
        {"face_id": 9, "area": 2.4e-07}
    ]
    assert body_check.check(doc, 0.0005)["bodies"][0]["thin_faces"]["count"] == 2


def test_surfaces_without_a_solid_are_not_sound_though_solid_edge_finds_no_fault():
    shared, open_edge = _Entity(EDGE, 1), _Entity(EDGE, 2)
    faces = [_Entity(FACE, 3, edges=[shared, open_edge]), _Entity(FACE, 4, edges=[shared])]
    doc = _Doc(solid=False, faces=faces)
    reply = body_check.check(doc)
    assert reply["sound"] is False and "not a solid" in reply["note"]
    assert reply["bodies"][0]["faces_around_gaps"] == {"count": 1, "face_ids": [3]}
    with pytest.raises(ValueError, match="cannot close"):
        sync_edits.repair_body(doc)
    assert doc.healed == 0 and not sync_edits.has_record(doc)


def test_a_sound_part_is_not_touched():
    doc = _Doc()
    assert sync_edits.repair_body(doc)["status"] == "unchanged"
    assert doc.healed == 0 and not doc.copies and not sync_edits.has_record(doc)


def test_repair_undo_and_redo():
    doc = _Doc([_off_edge(), _off_edge()])
    reply = sync_edits.repair_body(doc)
    assert (reply["status"], reply["faults_before"], reply["faults_left"]) == ("repaired", 2, 0)
    assert doc.copies == [reply["copy_before_repair"]]
    assert sync_edits.undo(doc)["status"] == "undone"
    assert (doc.volume, len(doc.faults)) == (100.0, 2)
    assert sync_edits.redo(doc)["status"] == "redone"
    assert (doc.volume, len(doc.faults)) == (99.0, 0)


def test_a_synchronous_body_is_healed_in_the_other_mode_and_the_mode_comes_back():
    doc = _Doc([_off_edge()], synchronous=True)
    assert sync_edits.repair_body(doc)["status"] == "repaired"
    assert doc.ModelingMode == 2


def test_faults_that_stay_are_an_error_and_never_a_success():
    doc = _Doc([_off_edge()], left=1)
    with pytest.raises(RuntimeError, match="could not repair this part: 1 faults are left"):
        sync_edits.repair_body(doc)
    assert doc.volume == 100.0 and not sync_edits.has_record(doc)


def _off_corner():
    wall = _Entity(FACE, 104)
    return (wall, _Entity(VERTEX, 72, faces=[wall]), 13822)


def test_a_fault_that_needs_a_second_pass_gets_it_and_one_undo_takes_both_back():
    doc = _Doc([_off_corner()], first_pass=[_off_edge()])
    assert sync_edits.repair_body(doc)["status"] == "repaired" and doc.healed == 2
    sync_edits.undo(doc)
    assert doc.volume == 100.0 and doc.faults[0][2] == 13822


def test_a_failed_repair_that_swapped_the_fault_is_taken_back():
    doc = _Doc([_off_corner()], left=1, first_pass=[_off_edge()])
    with pytest.raises(RuntimeError, match="The part is as it was"):
        sync_edits.repair_body(doc)
    assert doc.faults[0][2] == 13822


def test_a_part_repaired_only_in_part_says_so():
    reply = sync_edits.repair_body(_Doc([_off_edge(), _off_edge()], left=1))
    assert (reply["status"], reply["faults_left"]) == ("partly_repaired", 1)
    assert reply["note"].startswith("The part is NOT sound yet")


def test_an_undo_that_did_nothing_is_an_error_that_names_the_copy_and_can_be_tried_again():
    doc = _Doc([_off_edge()])
    copy = sync_edits.repair_body(doc)["copy_before_repair"]
    doc.history.clear()  # a save
    with pytest.raises(RuntimeError, match="NOT undone") as raised:
        sync_edits.undo(doc)
    assert copy in str(raised.value) and doc.volume == 99.0
    assert sync_edits.has_record(doc)


def test_a_resize_after_a_repair_is_recorded_and_both_can_be_undone(monkeypatch):
    doc = _Doc([_off_edge()])
    sync_edits.repair_body(doc)
    before = {4: SimpleNamespace(radius=0.005)}
    monkeypatch.setattr(sync_edits, "_change_radius", lambda *args: None)
    monkeypatch.setattr(sync_edits, "_face", lambda *args: None)
    monkeypatch.setattr(sync_edits, "_round_faces", lambda doc: {7: SimpleNamespace(radius=0.006)})
    monkeypatch.setattr(sync_edits, "_new_ids", lambda *args: {4: 7})
    assert sync_edits._resize(doc, 4, 0.001, False, before)[0]["face_id"] == 7
    assert sync_edits.undo(doc)["status"] == "undone" and doc.volume == 100.0


def test_a_repair_that_loses_the_solid_is_no_success(monkeypatch):
    doc = _Doc([_off_edge()])
    heal = doc._heal

    def lose(*flags):
        heal(*flags)
        doc.model.Body.IsSolid = False

    doc.model.HealAndOptimizeBodyEx = lose
    undo = doc.Undo
    doc.Undo = lambda: (undo(), setattr(doc.model.Body, "IsSolid", True))
    with pytest.raises(RuntimeError, match="no longer a solid"):
        sync_edits.repair_body(doc)
    assert doc.volume == 100.0 and not sync_edits.has_record(doc)


def test_a_model_that_is_not_a_solid_is_refused_though_it_has_no_faults():
    doc = _Doc()
    doc.model.Body.IsSolid = False
    with pytest.raises(ValueError, match="cannot close"):
        sync_edits.repair_body(doc)


def test_the_copy_is_beside_the_part_and_goes_when_the_repair_failed(tmp_path):
    doc = _Doc([_off_edge()])
    doc.FullName = str(tmp_path / "plate.par")
    sync_edits.repair_body(doc)
    kept = list(tmp_path.glob("plate before repair *.par"))
    assert len(kept) == 1
    failing = _Doc([_off_edge()], left=1)
    failing.FullName = doc.FullName
    with pytest.raises(RuntimeError):
        sync_edits.repair_body(failing)
    assert list(tmp_path.glob("plate before repair *.par")) == kept


def test_redo_of_a_partial_repair_says_that_faults_are_left():
    doc = _Doc([_off_edge(), _off_edge()], left=1)
    sync_edits.repair_body(doc)
    sync_edits.undo(doc)
    reply = sync_edits.redo(doc)
    assert reply["faults_left"] == 1 and "NOT sound" in reply["note"]


def test_a_heal_that_breaks_off_and_cannot_be_taken_back_says_so(monkeypatch):
    doc = _Doc([_off_corner()], first_pass=[_off_edge()])
    heal = doc._heal

    def break_off(*flags):
        if doc.healed:
            doc.history.clear()
            raise RuntimeError(1)
        heal(*flags)

    doc.model.HealAndOptimizeBodyEx = break_off
    with pytest.raises(RuntimeError, match="NOT undone"):
        sync_edits.repair_body(doc)
    assert doc.copies and body_check.os.path.exists(doc.copies[0])


def test_undo_goes_back_as_far_as_every_body_can_need():
    doc = _Doc([_off_edge()])
    body = body_check._state(doc)[0]
    doc.history = [(100.0, [_off_edge()])] + [(50.0, [])] * 7
    doc.volume, doc.faults = 99.0, []
    doc._volume()
    doc.Models = _List([doc.model, doc.model])
    body_check.take_back(doc, [body, body], "copy")
    assert doc.volume == 100.0


def test_check_admits_surfaces_beside_the_solid_and_does_not_walk_a_huge_skin():
    doc = _Doc()
    doc.Constructions = _List([doc.model])
    assert body_check.check(doc)["surfaces_not_checked"] == 1
    skin = _Doc(solid=False, faces=[_Entity(FACE, each) for each in range(1001)])
    gaps = body_check.check(skin)["bodies"][0]["faces_around_gaps"]
    assert "1001 faces" in gaps["note"] and "face_ids" not in gaps


def test_a_repair_that_keeps_the_volume_gets_no_volume_warning():
    reply = annotate_volume({"status": "repaired", "type": "repair_body"}, 1.0, 1.0, "change")
    assert "volume_warning" not in reply


def test_check_says_where_the_fault_is_the_hole_first(monkeypatch):
    fault = _off_edge()
    doc = _Doc([fault], faces=[_Entity(FACE, 20), fault[0]])
    monkeypatch.setattr(sync_edits, "face_box", lambda thing: ((0.0,) * 3, (1.0,) * 3))
    monkeypatch.setattr(
        face_places, "read", lambda face: SimpleNamespace(radius=1.0 if face.ID == 405 else None)
    )
    monkeypatch.setattr(face_places, "describe", lambda place, body: str(place.radius))
    assert body_check.check(doc)["bodies"][0]["faults"][0]["where"] == "1.0; None"


def test_the_repair_lists_what_changed_or_says_that_it_does_not_know(monkeypatch):
    reply = sync_edits.repair_body(_Doc([_off_edge()]))  # the fake faces have no box
    assert reply["status"] == "repaired" and "Say so" in reply["changes_unknown"]
    monkeypatch.setattr(sync_edits, "face_box", lambda thing: ((0.0,) * 3, (1.0,) * 3))
    seen = []
    monkeypatch.setattr(face_places, "read_all", lambda body: {"volume": body.Volume})
    monkeypatch.setattr(
        face_places, "changes", lambda *args: seen.append(args[:2]) or {"sizes_changed": ["x"]}
    )
    assert sync_edits.repair_body(_Doc([_off_edge()]))["sizes_changed"] == ["x"]
    assert seen == [({"volume": 100.0}, {"volume": 99.0})]
