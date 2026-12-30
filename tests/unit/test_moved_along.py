"""Parts that Solid Edge moves with another, because mates link them. Sizes in metres."""

from __future__ import annotations

import functools
from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import placement_undo
from solidedge_mcp.managers import assembly_manager
from solidedge_mcp.tools import assembly

from .test_gaps import _Assembly, _Box, _List
from .test_nested_moves import _at, _Own, _Seen, _world

_GROUND, _PLANAR = 1959028688, -2058948880


class _Mated(_Box):
    """A box that takes the boxes in ``pulls`` along when it goes up, and leaves them there when
    it comes down again: in many steps up and back they drift away, as in Solid Edge."""

    def __init__(self, name, x=0.0, z=0.0, held=False):
        super().__init__(name, (x, 0, z), (x + 0.01, 0.01, z + 0.01))
        self.pulls, self.held, self.relations = [], held, [_GROUND, _PLANAR]
        self.lag = 1.0

    @property
    def Relations3d(self):  # noqa: N802 - COM member name
        return _List([SimpleNamespace(Type=each) for each in self.relations])

    def PutMatrix(self, matrix, replace):  # noqa: N802 - COM member name
        if self.held:
            return
        up = matrix[14] - self.matrix[14]
        super().PutMatrix(matrix, replace)
        for each in self.pulls if up > 1e-9 else ():
            each.matrix[14] += self.lag * up

    def Move(self, *way):  # noqa: N802 - COM member name
        moved = [a + b for a, b in zip(self.matrix[12:15], way, strict=True)]
        self.PutMatrix([*self.matrix[:12], *moved, 1.0], True)


@pytest.fixture
def machine(monkeypatch):
    """0: a bolt that pulls 1: its nut; 2: a plate with no mates; 3: a lid 100 mm over the bolt."""
    bolt, nut = _Mated("bolt.par:1"), _Mated("nut.par:1", x=0.05)
    plate, lid = _Mated("plate.par:1", x=0.2), _Mated("lid.par:1", z=0.11)
    bolt.pulls = [nut]
    plate.relations = [_GROUND]
    doc = _Assembly(bolt, nut, plate, lid)
    doc.Type = 3
    monkeypatch.setattr(
        assembly_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
    )
    monkeypatch.setattr(assembly_manager, "screw_access", lambda *_: {})
    placement_undo.forget()
    yield SimpleNamespace(doc=doc, bolt=bolt, nut=nut, plate=plate, lid=lid)
    placement_undo.forget()


def _heights(machine):
    return [round(each.matrix[14], 6) for each in machine.doc.Occurrences.items]


def test_a_part_that_went_along_is_named_with_how_far_and_one_undo_puts_both_back(machine):
    moved = assembly.transform_component("move", 0, dz=0.04)
    assert moved["moved_along"] == [
        {"name": "nut.par:1", "path": [1], "distance": pytest.approx(0.04)}
    ]
    assert moved["moved_along_count"] == 1
    assert "Tell the user" in moved["moved_along_note"]
    assert moved["changed_components"] == [0, 1]
    assert _heights(machine) == [0.04, 0.04, 0, 0]
    assert placement_undo.undo(machine.doc) == {
        "status": "undone",
        "component": "bolt.par:1, nut.par:1",
    }
    assert _heights(machine) == [0, 0, 0, 0]
    assert placement_undo.redo(machine.doc)["status"] == "redone"
    assert _heights(machine) == [0.04, 0.04, 0, 0]


def test_a_part_without_mates_says_nothing_more_and_no_other_part_is_read(machine):
    machine.nut.GetMatrix = None
    moved = assembly.transform_component("move", 2, dz=0.04)
    assert moved["status"] == "moved"
    assert not {"moved_along", "changed_components"} & set(moved)
    machine.plate.relations = []
    assert assembly.transform_component("move", 2, dz=0.04)["status"] == "moved"


def test_a_linked_part_that_took_nothing_along_says_nothing_more(machine):
    moved = assembly.transform_component("move", 3, dz=0.04)
    assert moved["status"] == "moved" and "moved_along" not in moved


def test_a_part_that_its_mates_hold_is_an_error_and_leaves_nothing_to_undo(machine):
    machine.nut.held = True
    for method in ("move", "put_origin", "move_until_hit"):
        machine.nut.PutOrigin = lambda *_: None
        moved = assembly.transform_component(method, 1, z=0.02, dz=0.02)
        assert "mates" in moved["error"] and "status" not in moved
        assert placement_undo.latest() is None
    assert _heights(machine) == [0, 0, 0, 0]


def test_linked_parts_do_not_drift_in_the_steps_of_a_move_until_a_hit(machine):
    moved = assembly.transform_component("move_until_hit", 0, dz=0.3)
    assert moved["status"] == "hit" and moved["touched"][0]["name"] == "lid.par:1"
    assert moved["distance"] == pytest.approx(0.1, abs=1e-6)
    assert moved["moved_along"][0]["distance"] == pytest.approx(0.1, abs=1e-6)
    assert machine.nut.matrix[14] == pytest.approx(0.1, abs=1e-6)
    placement_undo.undo(machine.doc)
    assert _heights(machine) == [0, 0, 0, 0]


def test_a_part_that_goes_along_does_not_stop_the_move(machine):
    # The nut stands 20 mm over the bolt, and lags behind it: it would be hit at 40 mm.
    machine.nut.low, machine.nut.high = (0, 0, 0.03), (0.01, 0.01, 0.04)
    machine.bolt.lag = 0.5
    moved = assembly.transform_component("move_until_hit", 0, dz=0.3)
    assert moved["touched"][0]["name"] == "lid.par:1"
    assert moved["went_along_not_checked"] == ["nut.par:1"]


def test_a_part_that_touches_at_the_start_and_goes_along_does_not_stop_it_either(machine):
    machine.nut.low, machine.nut.high = (0, 0, 0.01), (0.01, 0.01, 0.02)
    machine.bolt.lag = 0.5
    # One that touches from the side and stays: the slide is checked in steps, up and back.
    machine.plate.low, machine.plate.high = (0.01, 0, 0), (0.02, 0.01, 0.5)
    moved = assembly.transform_component("move_until_hit", 0, dz=0.05)
    assert (moved["status"], moved["distance"]) == ("no_hit", pytest.approx(0.05))
    assert moved["went_along_not_checked"] == ["nut.par:1"]
    assert [each["name"] for each in moved["touching_at_start"]] == ["plate.par:1"]
    # Once along, not once for each step.
    assert machine.nut.matrix[14] == pytest.approx(0.025, abs=1e-6)


def test_a_part_that_its_mates_pull_back_each_time_goes_home_all_the_same(machine):
    assembly.transform_component("move", 0, dz=0.04)
    put = machine.nut.PutMatrix
    machine.nut.PutMatrix = lambda m, r: put([*m[:14], m[14] - 0.04, 1.0], r)
    machine.bolt.pulls = []
    assert "not_put_back" not in placement_undo.undo(machine.doc)
    assert _heights(machine) == [0, 0, 0, 0]


def test_a_part_that_stays_away_after_the_trials_is_never_passed_over(machine):
    machine.nut.low, machine.nut.high = (0, 0, 0.5), (0.01, 0.01, 0.51)
    machine.nut.held = True  # it follows, and does not go back
    moved = assembly.transform_component("move_until_hit", 0, dz=0.05)
    assert [each["name"] for each in moved["moved_along"]] == ["nut.par:1"]
    assert moved["moved_along"][0]["distance"] == pytest.approx(machine.nut.matrix[14])


def test_also_when_the_part_itself_could_not_move_at_all(machine):
    machine.nut.held = True
    machine.lid.low, machine.lid.high = (0, 0, 0.01), (0.01, 0.01, 0.02)  # it touches the bolt
    stuck = assembly.transform_component("move_until_hit", 0, dz=0.05)
    assert (stuck["status"], stuck["distance"]) == ("hit", 0)
    assert stuck["not_put_back"] == ["nut.par:1"]


def test_an_undo_leaves_a_part_alone_that_did_not_belong_to_that_move(machine):
    assembly.transform_component("move", 0, dz=-0.04)
    assert _heights(machine) == [-0.04, 0, 0, 0]
    machine.doc.Occurrences.items[1].matrix[14] = 0.5
    # Going up again the bolt pulls at the nut.
    placement_undo._undo[-1][2].recorded = [0]
    assert "not_put_back" not in placement_undo.undo(machine.doc)
    assert _heights(machine) == [0, 0.5, 0, 0]


def test_a_part_that_does_not_go_back_is_named(machine):
    assembly.transform_component("move", 0, dz=0.04)
    machine.nut.held = True
    machine.bolt.pulls = []
    assert placement_undo.undo(machine.doc)["not_put_back"] == ["nut.par:1"]


@pytest.fixture
def nested(monkeypatch):
    """hand.asm holds a pin that takes a ring along. Its own file counts them the other way."""
    pin, ring = _Own("pin.par:1", _at(0.01, 0, 0)), _Own("ring.par:1", _at(0.02, 0, 0))
    pin.Relations3d = _List([SimpleNamespace(Type=_PLANAR)])
    put = pin.PutMatrix

    def pull(matrix, replace):
        ring.matrix[14] += max(matrix[14] - pin.matrix[14], 0.0)
        put(matrix, replace)

    pin.PutMatrix = pull
    hand, lid = _Own("hand.asm:1", _at(0, 0, 0), (pin, ring)), _Own("lid.par:1", _at(0, 0, 0))
    top = [_Seen(lid), _Seen(hand)]
    for each, own in zip(top, (lid, hand), strict=True):
        each.PutMatrix = own.PutMatrix
    top[1].OccurrenceDocument = SimpleNamespace(Occurrences=_List([ring, pin]))
    doc = SimpleNamespace(FullName="machine.asm", Type=3, Occurrences=_List(top))
    monkeypatch.setattr(
        assembly_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
    )
    monkeypatch.setattr(assembly_manager, "screw_access", lambda *_: {})
    placement_undo.forget()
    yield SimpleNamespace(doc=doc, top=top, lid=lid, hand=hand)
    placement_undo.forget()


def _inside(doc):
    return [_world(doc, [1, at])[14] for at in (0, 1)]


def test_inside_a_subassembly_the_neighbours_are_named_by_their_path(nested):
    moved = assembly.transform_component("move", path=[1, 0], dz=0.003)
    assert [(each["name"], each["path"]) for each in moved["moved_along"]] == [
        ("ring.par:1", [1, 1])
    ]
    assert moved["changed_components"] == [1]
    assert _inside(nested.doc) == [0.003, 0.003]
    placement_undo.undo(nested.doc)
    assert _inside(nested.doc) == [0, 0]


def test_mates_of_the_top_assembly_that_answer_later_take_the_move_back(nested):
    nested.top[1].Relations3d = _List([SimpleNamespace(Type=_PLANAR)])
    updates = []
    nested.doc.UpdateAll = lambda: updates.append(1)
    assert assembly.transform_component("move", path=[1, 0], dz=0.003)["status"] == "moved"
    placement_undo.undo(nested.doc)

    def answer(who):  # the whole subassembly goes the other way, or another part goes along
        who.matrix[14] -= _world(nested.doc, [1, 0])[14]

    for who in (nested.hand, nested.lid):
        nested.doc.UpdateAll = functools.partial(answer, who)
        moved = assembly.transform_component("move", path=[1, 0], dz=0.003)
        assert "top assembly" in moved["error"]
        assert [*_inside(nested.doc), nested.lid.matrix[14]] == [0, 0, 0]
        assert "error" in placement_undo.undo(nested.doc)
