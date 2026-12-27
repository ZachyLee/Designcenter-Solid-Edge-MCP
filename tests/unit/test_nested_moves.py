"""Moving and turning a part inside a subassembly, on a tree whose copies share one file."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import gaps, placement_undo
from solidedge_mcp.backends.constants import DocumentTypeConstants
from solidedge_mcp.managers import assembly_manager
from solidedge_mcp.tools import assembly

from .test_room import _List

SAME = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]


def _at(x, y, z, turn=0.0, axis=(0.0, 0.0, 1.0)):
    turned = gaps.turned(SAME, (0.0, 0.0, 0.0), axis, math.radians(turn))
    return [*turned[:12], x, y, z, 1.0]


def _times(a, b):
    return [sum(a[4 * r + k] * b[4 * k + c] for k in range(4)) for r in range(4) for c in range(4)]


class _Own:
    """A part as the file of its own assembly holds it: one place for all copies."""

    def __init__(self, name, matrix, inside=(), held=False):
        self.Name, self.matrix, self.inside, self.held = name, matrix, inside, held
        self.puts = []

    def GetMatrix(self, _):  # noqa: N802 - COM member name
        return tuple(self.matrix)

    def PutMatrix(self, matrix, replace):  # noqa: N802 - COM member name
        assert replace is True
        self.puts.append(matrix)
        if not self.held:
            self.matrix = list(matrix)


class _Seen:
    """The same part, seen from the top assembly through the places above it."""

    def __init__(self, own, above=()):
        self.ThisAsOccurrence, self.above, self.Name = own, above, own.Name
        self.OccurrenceFileName = self.SubOccurrenceFileName = own.Name.split(":")[0]
        self.SubOccurrences = _List([_Seen(each, (own, *above)) for each in own.inside]) or None

    def GetMatrix(self, _):  # noqa: N802 - COM member name
        matrix = self.ThisAsOccurrence.matrix
        for each in self.above:
            matrix = _times(matrix, each.matrix)
        return tuple(matrix)


@pytest.fixture
def tree(monkeypatch):
    """machine.asm: plate.par, arm.asm twice (the second turned); arm.asm holds hand.asm > pin."""
    pin = _Own("pin.par:1", _at(0.01, 0, 0, 30))
    hand = [_Own("hand.asm:1", _at(0, 0.02, 0, 90, (1.0, 0.0, 0.0)), (pin,))]
    arms = [_Own("arm.asm:1", _at(0.1, 0, 0), hand), _Own("arm.asm:2", _at(0, 0.5, 0, 90), hand)]
    top = [_Own("plate.par:1", list(SAME)), *arms]
    doc = SimpleNamespace(
        FullName="machine.asm",
        Type=DocumentTypeConstants.igAssemblyDocument,
        Occurrences=_List([_Seen(each) for each in top]),
    )
    monkeypatch.setattr(
        assembly_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
    )
    placement_undo.forget()
    yield SimpleNamespace(doc=doc, pin=pin, hand=hand[0])
    placement_undo.forget()


def _world(doc, path):
    return list(gaps._chain(doc, path)[-1].GetMatrix(None))


def test_a_move_goes_along_the_axes_of_the_top_assembly_and_undo_is_exact(tree):
    was, own = _world(tree.doc, [1, 0, 0]), list(tree.pin.matrix)
    moved = assembly.transform_component("move", path=[1, 0, 0], dx=0.003, dz=-0.002)
    now = _world(tree.doc, [1, 0, 0])
    assert now[:12] == pytest.approx(was[:12])
    assert [b - a for a, b in zip(was[12:15], now[12:15], strict=True)] == pytest.approx(
        [0.003, 0, -0.002]
    )
    assert moved["status"] == "moved" and "no component_index" in moved["note"]
    assert placement_undo.undo(tree.doc) == {"status": "undone", "component": "pin.par:1"}
    assert tree.pin.matrix == own


def test_the_reply_names_the_other_copies_and_the_app_reads_all_of_them_again(tree):
    moved = assembly.transform_component("move", path=[1, 0, 0], dx=0.003)
    assert moved["also_moved"] == [[2, 0, 0]] and moved["also_moved_count"] == 1
    assert moved["changed_components"] == [1, 2] and next(iter(moved)) == "changed_components"
    assert "arm.asm" not in moved["also_moved_note"]  # hand.asm is the file that changed
    assert "hand.asm is placed 2 times" in moved["also_moved_note"]


def test_a_part_that_is_placed_once_names_no_others(tree):
    tree.doc.Occurrences = _List(tree.doc.Occurrences[:2])
    moved = assembly.transform_component("set_origin", path=[1, 0], x=0.2, y=0.1, z=0.05)
    assert _world(tree.doc, [1, 0])[12:15] == pytest.approx([0.2, 0.1, 0.05])
    assert moved["changed_components"] == [1] and "also_moved" not in moved


def test_a_turn_is_about_an_axis_of_the_top_assembly(tree):
    was = _world(tree.doc, [2, 0, 0])
    turned = assembly.rotate_component(
        path=[2, 0, 0], axis_x1=0.1, axis_x2=0.1, axis_z2=1, angle=40
    )
    want = gaps.turned(was, (0.1, 0.0, 0.0), (0.0, 0.0, 1.0), math.radians(40))
    assert _world(tree.doc, [2, 0, 0]) == pytest.approx(want)
    assert turned["status"] == "rotated" and turned["also_moved"] == [[1, 0, 0]]


def test_a_part_that_a_relation_holds_is_put_back_and_told(tree):
    tree.pin.held = True
    own = list(tree.pin.matrix)
    reply = assembly.transform_component("move", path=[1, 0, 0], dx=0.003)
    assert "did not put the part there" in reply["error"] and tree.pin.puts[-1] == own
    assert placement_undo.undo(tree.doc) == {"error": placement_undo.NOTHING_TO_UNDO}


def test_a_big_assembly_still_says_that_copies_may_have_moved(tree, monkeypatch):
    monkeypatch.setattr("solidedge_mcp.backends.arrange.WALK_SECONDS", -1.0)
    monkeypatch.setattr(
        "solidedge_mcp.backends.arrange._every", lambda _: (_ for _ in ()).throw(ValueError("big"))
    )
    moved = assembly.transform_component("move", path=[1, 0, 0], dx=0.003)
    assert moved["status"] == "moved" and "every copy" in moved["also_moved_note"]


def test_until_a_hit_and_a_wrong_path_are_refused(tree):
    hit = assembly.transform_component("move_until_hit", path=[1, 0, 0], dx=0.003)
    assert "top level only" in hit["error"]
    assert "top level only" in assembly.rotate_component(path=[1, 0], until_hit=True)["error"]
    assert "nothing at path" in assembly.transform_component("move", path=[1, 7], dx=1)["error"]
    assert tree.pin.puts == tree.hand.puts == []


def test_a_path_of_one_step_is_a_component(tree, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        assembly_manager, "occurrence_move", lambda **given: seen.update(given) or {}
    )
    assembly.transform_component("move", path=[2], dx=0.001)
    assert seen["component_index"] == 2
