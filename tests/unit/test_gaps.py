"""The closest gap and the move until it hits, on boxes that behave as Solid Edge 2026 did."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import errors, gaps, placement_undo


class _Box:
    """A placed box. ``parts`` makes it a subassembly, which cannot be measured itself."""

    def __init__(self, name, low=(0, 0, 0), high=(1, 1, 1), parts=None):
        self.Name, self.low, self.high, self.parts = name, low, high, parts or []
        self.matrix = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]
        self.parent = None
        self.places = []
        for part in self.parts:
            part.parent = self
        self.SubOccurrences = _List(self.parts) if parts else None

    @property
    def Reference(self):  # noqa: N802 - COM member name
        return ("reference", self)

    def GetMatrix(self, buffer):  # noqa: N802 - COM member name
        assert buffer == [0.0] * 16
        return tuple(self.matrix)

    def PutMatrix(self, matrix, replace):  # noqa: N802 - COM member name
        assert replace is True
        self.matrix = list(matrix)
        self.places.append(tuple(matrix[12:15]))

    def GetRangeBox(self, low, high):  # noqa: N802 - COM member name
        shift = [a + b for a, b in zip(self.matrix[12:15], self._above(), strict=True)]
        return tuple(tuple(c + s for c, s in zip(e, shift, strict=True)) for e in self._ends())

    def _above(self):
        return self.parent.matrix[12:15] if self.parent else (0.0, 0.0, 0.0)

    def _ends(self):
        return self.low, self.high


class _List:
    def __init__(self, items):
        self.items, self.Count = items, len(items)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.items[index - 1]


class _Assembly:
    def __init__(self, *items):
        self.FullName = "machine.asm"
        self.Occurrences = _List(list(items))
        self.measured = 0
        self.clash_checks = 0
        self._oleobj_ = MagicMock()
        self._oleobj_.InvokeTypes.side_effect = self._interference

    def _solid(self, shape):
        if isinstance(shape, tuple):
            return shape[1]
        if shape.parent or shape.parts:
            raise RuntimeError("E_FAIL")  # a SubOccurrence or a subassembly as it is
        return shape

    def MinimumDistance(self, a, b):  # noqa: N802 - COM member name
        self.measured += 1
        (low_a, high_a), (low_b, high_b) = (self._solid(x).GetRangeBox(0, 0) for x in (a, b))
        apart = [max(low_b[k] - high_a[k], low_a[k] - high_b[k], 0.0) for k in range(3)]
        return math.hypot(*apart), tuple(high_a), tuple(low_b)

    def _interference(self, dispid, lcid, flags, result, types, count, set1, method, *rest):
        self.clash_checks += 1
        compare, count2, set2 = rest[:3]
        assert (compare, count, count2) == (1, len(set1), len(set2))
        hits = 0
        for a in set1:
            for b in set2:
                ends = [self._solid(x).GetRangeBox(0, 0) for x in (a, b)]
                (la, ha), (lb, hb) = ends
                hits += all(min(ha[k], hb[k]) - max(la[k], lb[k]) > 1e-7 for k in range(3))
        return (2 if hits else 1, hits)


@pytest.fixture(autouse=True)
def _empty():
    placement_undo.forget()
    yield
    placement_undo.forget()


def _pin(z=0.0):
    return _Box("pin", (0.0, 0.0, z), (0.01, 0.01, z + 0.02))


def _block(name, z, thick=0.02):
    return _Box(name, (-0.1, -0.1, z), (0.1, 0.1, z + thick))


def test_gap_reaches_a_part_in_a_subassembly_by_its_reference():
    inner = _Box("plate", (0.3, 0, 0), (0.4, 1, 1))
    doc = _Assembly(_Box("a", (0, 0, 0), (0.1, 1, 1)), _Box("sub", parts=[inner]))
    reply = gaps.placed_gap(doc, [0], [1, 0])
    assert reply["distance"] == pytest.approx(0.2)
    assert reply["part_b"] == {"name": "plate", "path": [1, 0]}


def test_gap_of_a_whole_subassembly_is_that_of_its_nearest_part():
    near, far = _Box("near", (0.3, 0, 0), (0.4, 1, 1)), _Box("far", (0.9, 0, 0), (1, 1, 1))
    doc = _Assembly(_Box("a", (0, 0, 0), (0.1, 1, 1)), _Box("sub", parts=[far, near]))
    assert gaps.placed_gap(doc, [1], [0])["part_a"] == {"name": "near", "path": [1, 1]}
    assert doc.measured == 1, "the far part's box is further away than the gap found"


@pytest.mark.parametrize(
    ("path_a", "path_b", "message"),
    [
        ([0], [0], "the same part"),
        ([1], [1, 0], "inside the other"),
        ([0], [5], "nothing at path"),
        ([0], [], "same part|nothing at path"),
        ([0], [0, 3], "same part|nothing at path"),
    ],
)
def test_gap_refuses_paths_that_make_no_sense(path_a, path_b, message):
    doc = _Assembly(_Box("a"), _Box("sub", parts=[_Box("b")]))
    with pytest.raises(ValueError, match=message):
        gaps.placed_gap(doc, path_a, path_b)


def test_a_face_needs_the_path_of_a_part():
    doc = _Assembly(_Box("a"), _Box("sub", parts=[_Box("b"), _Box("c")]))
    with pytest.raises(ValueError, match="path of one part"):
        gaps.placed_gap(doc, [0], [1], face_id_b=4)


def test_a_part_stops_at_a_thin_plate_instead_of_going_through():
    pin, thin = _pin(), _block("thin", 0.12, thick=0.0005)
    doc = _Assembly(pin, thin)
    reply = gaps.move_until_hit(doc, 0, (0.0, 0.0, 0.5))
    assert reply["status"] == "hit" and reply["distance"] == pytest.approx(0.1)
    assert reply["touched"] == [{"name": "thin", "path": [1]}]
    assert pin.matrix[14] == pytest.approx(0.1)
    assert max(place[2] for place in pin.places) <= 0.1 + 1e-9


def test_undo_puts_the_part_back_in_one_step_and_redo_moves_it_again():
    pin = _pin()
    doc = _Assembly(pin, _block("block", 0.12))
    gaps.move_until_hit(doc, 0, (0.0, 0.0, 0.5))
    assert placement_undo.undo(doc)["status"] == "undone" and pin.matrix[14] == 0.0
    assert placement_undo.redo(doc)["status"] == "redone"
    assert pin.matrix[14] == pytest.approx(0.1)
    placement_undo.undo(doc)
    assert "error" in placement_undo.undo(doc)


def test_no_hit_goes_the_whole_way_and_no_further():
    pin = _pin()
    doc = _Assembly(pin, _block("behind", -0.5), _Box("aside", (0.5, 0.5, 0), (0.6, 0.6, 1)))
    reply = gaps.move_until_hit(doc, 0, (0.0, 0.0, 0.3))
    assert (reply["status"], reply["touched"]) == ("no_hit", [])
    assert pin.matrix[14] == pytest.approx(0.3) and doc.measured == 0


def test_a_part_that_slides_along_its_neighbour_is_not_stopped_by_it():
    slide = _Box("slide", (0.0, 0.0, 0.0), (0.05, 0.05, 0.05))
    rail = _Box("rail", (-1.0, 0.0, -0.1), (1.0, 0.05, 0.0))
    stop = _Box("stop", (0.25, 0.0, 0.0), (0.3, 0.05, 0.05))
    reply = gaps.move_until_hit(_Assembly(slide, rail, stop), 0, (0.4, 0.0, 0.0))
    assert reply["status"] == "hit" and reply["distance"] == pytest.approx(0.2)
    assert reply["touched"] == [{"name": "stop", "path": [2]}]
    assert reply["touching_at_start"] == [{"name": "rail", "path": [1]}]
    assert reply["checked_every"] == pytest.approx(0.2 / gaps.SLIDE_CHECKS)


def test_a_part_pushed_into_what_it_stands_on_does_not_move_and_leaves_no_undo():
    pin = _pin()
    doc = _Assembly(pin, _block("floor", -0.02))
    reply = gaps.move_until_hit(doc, 0, (0.0, 0.0, -0.1))
    assert (reply["status"], reply["distance"]) == ("hit", 0.0)
    assert reply["touched"] == [{"name": "floor", "path": [1]}]
    assert pin.matrix[14] == 0.0 and "error" in placement_undo.undo(doc)


def test_ignored_and_overlapping_parts_do_not_stop_it_and_the_overlap_is_said():
    pin, screw = _pin(), _Box("screw", (0.0, 0.0, 0.02), (0.01, 0.01, 0.03))
    inside = _Box("inside", (0.0, 0.0, 0.0), (0.01, 0.01, 0.01))
    doc = _Assembly(pin, screw, inside, _block("block", 0.12))
    reply = gaps.move_until_hit(doc, 0, (0.0, 0.0, 0.5), ignore=[1])
    assert reply["distance"] == pytest.approx(0.1)
    assert reply["touched"] == [{"name": "block", "path": [3]}]
    assert reply["overlapping_at_start_not_checked"] == [{"name": "inside", "path": [2]}]


def test_a_subassembly_moves_as_one_and_stops_by_the_part_in_front():
    sub = _Box("sub", parts=[_pin(), _pin(0.05)])
    reply = gaps.move_until_hit(_Assembly(sub, _block("block", 0.12)), 0, (0.0, 0.0, 0.5))
    assert reply["distance"] == pytest.approx(0.05)


def test_it_stops_in_time_and_says_so(monkeypatch):
    clock = iter(range(0, 10_000, 40))
    monkeypatch.setattr(gaps.time, "monotonic", lambda: next(clock))
    pin = _pin()
    doc = _Assembly(pin, _Box("wall", (0.0101, -1, -1), (0.02, 1, 1)))
    reply = gaps.move_until_hit(doc, 0, (0.0, 0.0, 0.5))
    assert reply["status"] == "no_hit", "straight up never meets the wall beside it"
    # Slanted towards the wall 0.1 mm beside it: every step is short.
    reply = gaps.move_until_hit(doc, 0, (0.0002, 0.0, 0.5))
    assert reply["status"] == "stopped_early" and "nothing hit so far" in reply["note"]


def test_an_error_on_the_way_puts_the_part_back(monkeypatch):
    pin = _pin()
    doc = _Assembly(pin, _block("floor", -0.02))
    calls = iter([False, RuntimeError("Solid Edge stopped answering")])

    def clash(*_):
        now = next(calls)
        if isinstance(now, Exception):
            raise now
        return now

    monkeypatch.setattr(gaps, "_clashes", clash)
    with pytest.raises(RuntimeError, match="stopped answering"):
        gaps.move_until_hit(doc, 0, (0.1, 0.0, 0.0))
    assert pin.matrix[12] == 0.0


def test_a_move_without_a_direction_is_refused():
    with pytest.raises(ValueError, match="Give dx, dy, dz"):
        gaps.move_until_hit(_Assembly(_pin()), 0, (0.0, 0.0, 0.0))


class _Arm(_Box):
    """A box whose range box follows a turn about Z, as Solid Edge's does."""

    def GetRangeBox(self, low, high):  # noqa: N802 - COM member name
        m = self.matrix
        corners = [
            [x * m[k] + y * m[4 + k] + z * m[8 + k] + m[12 + k] for k in range(3)]
            for x in (self.low[0], self.high[0])
            for y in (self.low[1], self.high[1])
            for z in (self.low[2], self.high[2])
        ]
        return tuple(tuple(end(c[k] for c in corners) for k in range(3)) for end in (min, max))


def test_a_part_turns_until_it_hits_and_undo_puts_it_back():
    arm = _Arm("arm", (0.0, -0.0001, 0.0), (0.1, 0.0001, 0.01))
    stop, far = (
        _Box("stop", (-0.01, 0.05, 0), (0.01, 0.06, 0.01)),
        _Box("far", (1, 1, 1), (2, 2, 2)),
    )
    doc = _Assembly(arm, stop, far)
    reply = gaps.turn_until_hit(doc, 0, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), math.radians(90))
    # The box of the arm, 0.1 long, reaches x 0.01 to y 0.05 where 0.1 * sin(a) = 0.05.
    assert reply["status"] == "hit" and reply["touched"][0]["name"] == "stop"
    assert reply["angle_degrees"] == pytest.approx(30, abs=0.2)
    assert "distance" not in reply
    placement_undo.undo(doc)
    assert arm.matrix[:3] == [1.0, 0, 0]


def test_turned_is_right_handed_about_a_line():
    start = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 2.0, 0.0, 0.0, 1.0]
    now = gaps.turned(start, (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), math.pi / 2)
    assert now[12:15] == pytest.approx([1.0, 1.0, 0.0])
    assert now[:3] == pytest.approx([0.0, 1.0, 0.0])


class _Asleep(_Assembly):
    """MinimumDistance refuses parts whose top-level occurrence is inactive; it says "True" too."""

    def MinimumDistance(self, a, b):  # noqa: N802 - COM member name
        for shape in (a, b):
            box = self._solid(shape)
            if (box.parent or box).__dict__.get("Activate") is not True:
                raise errors._ComError(-2147467259, "E_FAIL", None, None)
        return super().MinimumDistance(a, b)


def test_an_inactive_part_is_made_active_and_the_reply_says_so():
    inner = _Box("plate", (0.3, 0, 0), (0.4, 1, 1))
    other = _Box("far", (5, 0, 0), (6, 1, 1))
    doc = _Asleep(_Box("a", (0, 0, 0), (0.1, 1, 1)), _Box("sub", parts=[inner]), other)
    reply = gaps.placed_gap(doc, [0], [1, 0])
    assert reply["distance"] == pytest.approx(0.2)
    assert reply["activated"] == ["a", "sub"]
    assert reply["activated_count"] == 2
    assert not hasattr(other, "Activate")  # only what the measuring needs
    assert "activated" not in gaps.placed_gap(doc, [0], [1, 0])


def test_a_move_until_a_hit_does_not_go_through_an_inactive_part():
    doc = _Asleep(_pin(), _block("wall", 0.05))
    reply = gaps.move_until_hit(doc, 0, (0.0, 0.0, 0.2))
    assert reply["status"] == "hit" and reply["distance"] == pytest.approx(0.03, abs=1e-4)
    assert "could_not_be_checked" not in reply


def test_another_failure_is_passed_on_and_wakes_nothing():
    parts = [_Box(name, (at, 0, 0), (at + 0.5, 1, 1)) for at, name in enumerate("ab")]
    doc = _Assembly(*parts)
    doc.MinimumDistance = MagicMock(side_effect=ValueError("no solid"))
    with pytest.raises(ValueError, match="no solid"):
        gaps.placed_gap(doc, [0], [1])
    assert not any(hasattr(part, "Activate") for part in parts)
