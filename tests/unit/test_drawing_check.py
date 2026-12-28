"""The part against its drawing: right parts match wherever they stand, wrong ones are named."""

import math

import pytest

from solidedge_mcp.backends import drawing_check as dc
from solidedge_mcp.backends import drawing_lines as dl
from tests.unit.made_up_drawing import bracket, check_views


def compared(part, views=None, tolerance=dc.TOLERANCE):
    views = views or check_views()
    turn, mirrored = dc.place(views, part, tolerance)
    return {v["view"]: v for v in dc.compare(views, part, turn, tolerance)}, turn, mirrored


def faults(said):
    keys = ("wrong_size", "not_on_part", "only_ends_on_part", "not_in_drawing")
    return {(name, key): v[key] for name, v in said.items() for key in keys if key in v}


@pytest.mark.parametrize(
    "to",
    [
        lambda p: p,
        lambda p: (p[0] - 50, p[1] + 7.5, p[2] - 300),
        lambda p: (p[1], -p[0], p[2]),
        lambda p: (p[2] + 5, p[0], p[1] - 9),
        lambda p: (-p[0], -p[1], p[2]),
    ],
    ids=["as drawn", "moved", "quarter turn", "axes swapped", "half turn"],
)
def test_a_right_part_matches_wherever_it_stands(to):
    said, turn, mirrored = compared(bracket(to=to))
    assert not mirrored
    assert faults(said) == {}
    assert [v["found_on_part"] for v in said.values()] == [7, 8, 6]


def test_a_part_that_stands_as_drawn_is_not_called_turned():
    _, turn, _ = compared(bracket(hole=None), check_views())
    assert turn.axis == (0, 1, 2) and turn.sign == (1, 1, 1)


def test_the_mirror_image_is_told_from_a_turned_part():
    _, _, mirrored = compared(bracket(to=lambda p: (-p[0], p[1], p[2])))
    assert mirrored


@pytest.mark.parametrize(
    "wrong, view, key, words",
    [
        ({"foot": 57.0}, "right", "wrong_size", "y: drawn 60, part 57"),
        ({"width": 101.0}, "front", "wrong_size", "x: drawn 100, part 101"),
        ({"high": 39.0}, "front", "wrong_size", "z: drawn 40, part 39"),
        ({"thick": 12.0}, "right", "not_on_part", "line from y 60, z 10 to y 10, z 10"),
        ({"hole": None}, "top", "not_on_part", "circle diameter 12 at x 30, y 35: no such"),
        ({"hole": (30.0, 35.0, 5.0)}, "top", "not_on_part", "the part has diameter 10 there"),
        ({"hole": (33.0, 35.0, 6.0)}, "top", "not_on_part", "nearest one of that size is at x 33"),
    ],
    ids=["foot", "width", "height", "thickness", "no hole", "hole size", "hole place"],
)
def test_one_wrong_size_is_named_and_the_rest_is_not(wrong, view, key, words):
    said, _, mirrored = compared(bracket(**wrong))
    assert not mirrored
    assert any(words in line for line in said[view][key]), said[view]
    lines = sum(v["drawing_lines"] for v in said.values())
    assert sum(v["found_on_part"] for v in said.values()) >= lines - 9


def test_places_are_given_in_the_axes_of_the_part():
    part = bracket(hole=None, to=lambda p: (p[0] + 500, p[1], p[2]))
    said, *_ = compared(part)
    assert "circle diameter 12 at x 530, y 35" in said["top"]["not_on_part"][0]


def test_the_tolerance_decides():
    part = bracket(foot=60.15)
    assert faults(compared(part)[0]) == {}
    assert faults(compared(part, tolerance=0.1)[0]) != {}


def test_hidden_edges_that_are_not_drawn_are_no_fault_but_counted():
    said, *_ = compared(bracket(), check_views(hidden=False))
    assert faults(said) == {}
    # The foot and the wall meet, the end of the foot, one rim of the hole and its two sides.
    assert said["front"]["hidden_edges_not_drawn"] == 5


def test_an_edge_in_sight_that_is_not_drawn_is_too_many():
    part = bracket()
    extra = dc.Edge([(20.0, 0.0, 20.0), (80.0, 0.0, 20.0)])  # on the front face
    said, *_ = compared(part._replace(edges=[*part.edges, extra]), check_views(hidden=False))
    assert said["front"]["not_in_drawing"] == ["edge from x 20, z 20 to x 80, z 20"]


def test_a_smooth_edge_need_not_be_drawn():
    part = bracket()
    extra = dc.Edge([(20.0, 0.0, 20.0), (80.0, 0.0, 20.0)], smooth=True)
    said, *_ = compared(part._replace(edges=[*part.edges, extra]))
    assert faults(said) == {}


def test_a_line_with_only_its_ends_on_the_part_is_told_apart():
    views = check_views()
    views[0].curves.append(dl.Curve((0.0, 20.0), (100.0, 20.0)))
    part = bracket()
    ends = [
        dc.Edge([(0.0, 0.0, 20.0), (40.0, 0.0, 20.0)]),
        dc.Edge([(60.0, 0.0, 20.0), (100.0, 0.0, 20.0)]),
    ]
    said, *_ = compared(part._replace(edges=[*part.edges, *ends]), views)
    assert faults(said) == {("front", "only_ends_on_part"): ["line from x 0, z 20 to x 100, z 20"]}


def test_the_outline_of_a_cone_and_of_a_torus():
    def ring(z, r):
        return dc.Edge(
            [(r * math.cos(k * math.pi / 30), r * math.sin(k * math.pi / 30), z) for k in range(61)]
        )

    cone = dc.RoundFace("cone", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), [ring(0.0, 10.0), ring(8.0, 6.0)])
    lines = dc.outlines(cone, 1)
    assert sorted(round(p[0], 2) for e in lines for p in e.points) == [-10, -6, 6, 10]
    assert dc.outlines(cone, 2) == []  # along the axis there is none
    # A round of 2 between a cylinder of radius 10 and its end face.
    torus = dc.RoundFace(
        "torus", (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), [ring(0.0, 10.0), ring(2.0, 8.0)], 8.0, 2.0
    )
    right = next(e for e in dc.outlines(torus, 1) if e.points[0][0] > 0)
    assert all(abs(math.hypot(p[0] - 8, p[2]) - 2) < 1e-6 for p in right.points)


def test_the_factor_of_a_drawing_without_dimensions():
    half = dc.rescale(check_views(), 0.5)
    assert dc.likely_factor(half, bracket()) == pytest.approx(2.0)
    assert dc.likely_factor(half, bracket(foot=70.0)) is None


def test_long_lists_are_cut_with_a_count():
    assert dc._some([str(n) for n in range(20)])[-1] == "and 6 more"
