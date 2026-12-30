"""What a hole is called, from its round faces. Metres; the axis is z, the viewer on +z."""

from types import SimpleNamespace

import pytest

from solidedge_mcp.backends.constants import FeaturePropertyConstants
from solidedge_mcp.backends.export import _hole_types as ht
from solidedge_mcp.backends.export._hole_types import Bore, Step

D = "\u00d8"


def tube(low, high, radius, edge=1, face=1):
    return Step(low / 1e3, high / 1e3, radius / 1e3, radius / 1e3, {edge}, {face})


def cone(low, high, r_low, r_high):
    return Step(low / 1e3, high / 1e3, r_low / 1e3, r_high / 1e3, {8}, {8})


def about(*steps, closed=(), ahead=False, threads=None, toward=1.0, inch=False, more=()):
    """``closed`` lists the heights (mm) where the part goes on at an end of the hole."""
    reader = object.__new__(ht.Reader)
    reader.toward, reader.inch, reader.threads = [0.0, 0.0, toward], inch, threads or {}
    reader.bores = [Bore((0, 0, 0), (0, 0, 1), list(steps)), *more]
    reader._solid = lambda p: any(abs(p[2] * 1e3 - z) < 0.1 for z in closed)
    reader._ahead = lambda p, way: ahead
    hole = reader.about(1)
    return hole and (hole.kind, hole.lines)


def test_plain_and_blind():
    assert about(tube(0, 10, 5)) == ("THRU", [f"{D}10 THRU"])
    assert about(tube(2, 10, 5), closed=[2]) == ("BLIND", [f"{D}10 x 8 DEEP"])
    assert about(tube(0, 8, 5), closed=[8]) == ("BLIND", [f"{D}10 x 8 DEEP FAR SIDE"])
    assert about(tube(0, 25.4, 6.35), inch=True) == ("THRU", [f"{D}0.500 THRU"])


def test_the_tip_of_a_drill_does_not_count_as_depth():
    tip = Step(0.002, 0.002, 0.005, 0.005, frozenset({3}), frozenset({3}))
    assert about(tip, tube(2, 10, 5)) == ("BLIND", [f"{D}10 x 8 DEEP"])


def test_a_countersink_says_its_angle_and_side():
    """The plate of the first drawing: 6.7564 with 12.8778 x 100 degrees, 2.568 deep."""
    steps = cone(0, 2.568, 6.4389, 3.3782), tube(2.568, 19.05, 3.3782)
    lines = [f"{D}6.76 THRU", f"CSK {D}12.88 x 100\u00b0"]
    assert about(*steps, toward=-1.0) == ("CSK", lines)
    assert about(*steps) == ("CSK", [lines[0], lines[1] + " FAR SIDE"])


def test_a_small_cone_is_an_edge_break():
    kind, lines = about(tube(0, 9, 5), cone(9, 10, 5, 6))
    assert kind == "THRU" and lines == [f"{D}10 THRU", f"CHAMFER {D}12 x 90\u00b0"]


def test_counterbores_near_and_far_and_in_a_blind_hole():
    kind, lines = about(tube(0, 3, 9, 4), tube(3, 15, 5), tube(15, 20, 8, 5))
    assert kind == "C-BORE"
    assert lines == [f"{D}10 THRU", f"C-BORE {D}16 x 5 DEEP", f"C-BORE {D}18 x 3 DEEP FAR SIDE"]
    kind, lines = about(tube(5, 15, 5), tube(15, 20, 8, 5), closed=[5])
    assert lines[0] == f"{D}10 x 15 DEEP" and kind == "C-BORE"


def test_a_shape_no_tool_makes_from_there_is_not_named():
    kind, lines = about(tube(0, 5, 5), tube(5, 10, 8), tube(10, 15, 6))
    assert kind == "OTHER" and "SEE SECTION" in lines[0]
    assert about(tube(0, 5, 5), closed=[0, 5])[0] == "OTHER"
    assert about(Step(0, 0.01, 0.005, 0.007, {1}, {1}))[0] == "OTHER"


def test_one_wall_of_two():
    assert about(tube(0, 5, 5), ahead=True) == ("THRU", [f"{D}10 THRU ONE WALL"])
    other = Bore((0, 0, 0), (0, 0, 1), [tube(40, 45, 5, 6)])
    assert about(tube(0, 5, 5), ahead=True, more=[other]) == ("THRU", [f"{D}10 THRU"])


def test_a_thread_only_when_the_model_holds_one():
    held = {1: "M6 x {} DEEP|0.012"}
    assert about(tube(0, 20, 2.5), threads=held) == ("TAPPED", ["M6 x 12 DEEP", f"{D}5 THRU"])
    assert not any("M" in line for line in about(tube(0, 20, 2.5))[1])


class Items(list):
    Count = property(len)

    def Item(self, index):
        return self[index - 1]


@pytest.mark.parametrize(
    ("treatment", "method", "found"),
    [(37, 13, {7: "M4 x {} DEEP|0.01"}), (37, 16, {7: "M4"}), (33, 13, {})],
)
def test_threads_are_read_from_the_hole_features(treatment, method, found):
    data = SimpleNamespace(
        TreatmentType=treatment, ThreadDescription="M4", ThreadDepthMethod=method, ThreadDepth=0.01
    )
    hole = SimpleNamespace(HoleData=data, Faces=lambda kind: Items([SimpleNamespace(ID=7)]))
    part = SimpleNamespace(Models=Items([SimpleNamespace(Holes=Items([hole]), Threads=Items())]))
    assert FeaturePropertyConstants.igTappedHole == 37
    assert ht.threads(part) == found


def test_an_edge_of_no_hole():
    assert about(tube(0, 5, 5, edge=2)) is None
