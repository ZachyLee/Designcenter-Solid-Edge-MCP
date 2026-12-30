"""The line of a stepped section, on the holes of the plate it was made for (sheet mm)."""

import pytest

from solidedge_mcp.backends.export._section_path import Ring, stepped

BOX = (129.2, 138.0, 230.8, 392.0)
PLATE = [
    Ring(1, 174.44, 379.3, 2.18),
    Ring(2, 185.56, 379.3, 2.18),
    Ring(3, 141.9, 372.95, 6.35),
    Ring(4, 218.1, 372.95, 6.35),
    Ring(5, 165.94, 288.88, 3.22),
    Ring(6, 195.985, 288.88, 3.22),
    Ring(7, 180.0, 265.0, 6.35),
    Ring(8, 165.94, 241.89, 3.22),
    Ring(9, 195.985, 241.89, 3.22),
    Ring(10, 180.0, 206.2, 3.175),
    Ring(11, 180.0, 180.26, 3.175),
    Ring(12, 141.9, 157.05, 6.35),
    Ring(13, 180.0, 157.05, 3.175),
    Ring(14, 218.1, 157.05, 6.35),
]


def test_a_boss_a_countersunk_and_a_plain_hole():
    line = stepped(PLATE, [4, 6, 9, 13], BOX, 6.0)
    assert not isinstance(line, str)
    assert [x for x, _ in line] == [180.0, 180.0, 195.985, 195.985, 218.1, 218.1]
    ys = [y for _, y in line]
    assert ys[0] == 132.0 and ys[-1] == 398.0
    assert ys[1] == ys[2] and 206.2 + 3.175 < ys[1] < 241.89 - 3.22, "between holes 10 and 9"
    assert ys[3] == ys[4] and 288.88 + 3.22 < ys[3] < 372.95 - 6.35


def test_a_level_line_is_the_same_turned():
    turned = [Ring(r.number, r.y, r.x, r.radius) for r in PLATE]
    box = (BOX[1], BOX[0], BOX[3], BOX[2])
    line = stepped(turned, [4, 6, 9, 13], box, 6.0, upright=False)
    upright = stepped(PLATE, [4, 6, 9, 13], BOX, 6.0)
    assert line == [(y, x) for x, y in upright]


def test_holes_in_line_need_no_step():
    assert stepped(PLATE, [13, 10], BOX, 6.0) == [(180.0, 132.0), (180.0, 398.0)]


@pytest.mark.parametrize(
    ("holes", "why"),
    [
        ([4, 44], "no hole [44]"),
        ([3, 4], "side by side"),
        ([2], "cut hole 7 beside its middle"),
    ],
)
def test_a_line_that_would_cut_badly_is_refused(holes, why):
    line = stepped(PLATE, holes, BOX, 6.0)
    assert isinstance(line, str) and why in line


def test_no_free_place_for_the_step():
    """Between the two stands a slot of holes from side to side."""
    wall = [Ring(3 + n, 5 + 10.0 * n, 50.0, 6.0) for n in range(11)]
    line = stepped(
        [Ring(1, 20.0, 41.0, 2.0), Ring(2, 80.0, 59.0, 2.0), *wall], [1, 2], (0, 0, 100, 100), 5.0
    )
    assert isinstance(line, str) and "Take that hole in too" in line
