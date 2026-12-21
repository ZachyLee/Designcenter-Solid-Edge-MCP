"""xt_colours: the colours in a Parasolid text copy of a part."""

from solidedge_mcp.backends.export._xt_colour import xt_colours

HEADER = (
    "**ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz**************************\n"
    "**PART1;\nMC=unknown;\n**PART2;\nSCH=SCH_3400237_34000_13006;\nUSFLD_SIZE=0;\n**PART3;\n"
    "**END_OF_HEADER*****************************************************************\n"
)


def test_the_most_frequent_colour_first_with_numbers_cut_by_line_breaks():
    text = HEADER + (
        "T51 : TRANSMIT FILE created by modeller version 340023717 SCH_3400237_34000_13006\n"
        "81 1 1473 29 20 15 0 0 0 0 1474 83 3 1474 1 .466666668653488 .2000000029802\n"
        "325 81 1 1475 30 20 16 0 0 0 0 1476 83 3 1476 1 .466666668653488 .200000002980232\n"
        "5 81 1 1477 31 20 17 0 0 0 0 1478 83 3 1478 .466666668653488 .466666668653488 .73\n"
        "33333492279053 1 0 0\n"
    )
    assert xt_colours(text) == [[1.0, 0.4667, 0.2], [0.4667, 0.4667, 0.7333]]


def test_three_reals_outside_zero_to_one_are_not_a_colour():
    # A direction or a point is three reals too; a colour never leaves 0-1.
    assert xt_colours(HEADER + "T51 83 3 5 0 0 -1 83 3 6 12.5 0 1 83 3 7 0 1 0 1\n") == [
        [0.0, 1.0, 0.0]
    ]


def test_a_longer_node_number_is_not_read_as_node_type_83():
    assert xt_colours(HEADER + "T51 183 3 5 .1 .2 .3 83 30 5 .1 .2 .3\n") == []


def test_no_header_or_no_colour_gives_nothing():
    assert xt_colours("") == []
    assert xt_colours("83 3 5 .1 .2 .3") == []  # not a Parasolid text file
    assert xt_colours(HEADER + "T51 : TRANSMIT FILE 14 2 3 4\n") == []
