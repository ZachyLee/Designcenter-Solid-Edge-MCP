"""How the active part sits turned in the open assembly."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from solidedge_mcp.backends import turned

STRAIGHT = [1, 0, 0, 0, 1, 0, 0, 0, 1]
UPSIDE_DOWN = [-1, 0, 0, 0, 1, 0, 0, 0, -1]
LYING = [0, 0, 1, 0, 1, 0, -1, 0, 0]


def _items(*items: Any) -> Any:
    return SimpleNamespace(Count=len(items), Item=lambda at: items[at - 1])


def _placed(file: str, turn: list[float] = STRAIGHT, *inside: Any) -> Any:
    rows = [value for at in (0, 3, 6) for value in (*turn[at : at + 3], 0)]
    return SimpleNamespace(
        OccurrenceFileName=file,
        SubOccurrenceFileName=file,
        SubOccurrences=_items(*inside) if inside else None,
        GetMatrix=lambda _: (*rows, 0.1, 0.2, 0.3, 1.0),
    )


def _doc(file: str, *placed: Any) -> Any:
    return SimpleNamespace(FullName=file, Name=file.split("\\")[-1], Occurrences=_items(*placed))


def _turn(*assemblies: Any) -> turned.Turn:
    part = _doc("C:\\m\\bracket.par")
    part.Application = SimpleNamespace(Documents=_items(*assemblies, part))
    return turned.Turn(part)


def test_a_part_that_stands_as_drawn_gets_no_word():
    turn = _turn(_doc("C:\\m\\top.asm", _placed("C:\\m\\bracket.par")))
    assert turn.reply == {} and turn.side([0, 0, 1]) == {}


def test_no_open_assembly_or_one_without_the_part():
    assert _turn().reply == {}
    assert _turn(_doc("C:\\m\\top.asm", _placed("C:\\m\\plate.par", LYING))).reply == {}


def test_an_upside_down_part_inside_a_subassembly():
    sub = _placed("C:\\m\\slide.asm", STRAIGHT, _placed("c:\\M\\Bracket.par", UPSIDE_DOWN))
    turn = _turn(_doc("C:\\m\\top.asm", _placed("C:\\m\\plate.par"), sub))
    assert turn.reply["turned_in"] == "top.asm"
    assert turn.reply["places"] == [
        {
            "count": 1,
            "paths": [[1, 0]],
            "axes": [
                "+X of the part is LEFT (-X)",
                "+Y of the part is BACK (+Y)",
                "+Z of the part is BOTTOM (-Z)",
            ],
        }
    ]
    assert turn.side([0, 0, 1]) == {"side": "BOTTOM (-Z)"}
    assert turn.side([0, 0, -1]) == {"side": "TOP (+Z)"}
    assert turn.side([0, -1, 0]) == {"side": "FRONT (-Y)"}


def test_a_lying_part_is_turned_the_right_way_round():
    # X of the part points up and Z to the left: the other way round gives RIGHT for +Z.
    turn = _turn(_doc("C:\\m\\top.asm", _placed("C:\\m\\bracket.par", LYING)))
    assert turn.side([1, 0, 0]) == {"side": "TOP (+Z)"}
    assert turn.side([0, 0, 1]) == {"side": "LEFT (-X)"}


def test_an_odd_angle_names_the_nearest_side_and_how_far_off():
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    tilted = [c, 0, s, 0, 1, 0, -s, 0, c]
    turn = _turn(_doc("C:\\m\\top.asm", _placed("C:\\m\\bracket.par", tilted)))
    assert turn.side([0, 0, 1]) == {"side": "TOP (+Z), 30.0 degrees off"}
    assert turn.side([0, 1, 0]) == {"side": "BACK (+Y)"}


def test_places_turned_in_different_ways_give_no_side():
    copies = [_placed("C:\\m\\bracket.par", way) for way in (STRAIGHT, UPSIDE_DOWN, UPSIDE_DOWN)]
    turn = _turn(_doc("C:\\m\\top.asm", *copies))
    assert [place["count"] for place in turn.reply["places"]] == [1, 2]
    assert "more than once" in turn.reply["note"]
    assert turn.side([0, 0, 1]) == {}


@pytest.mark.parametrize("first", [0, 1])
def test_the_whole_machine_counts_not_an_open_subassembly(first):
    inner = _placed("C:\\m\\bracket.par", UPSIDE_DOWN)
    both = [
        _doc("C:\\m\\slide.asm", _placed("C:\\m\\bracket.par")),
        _doc("C:\\m\\top.asm", _placed("C:\\m\\slide.asm", UPSIDE_DOWN, inner)),
    ]
    assert _turn(both[first], both[1 - first]).reply["turned_in"] == "top.asm"


def test_an_assembly_too_big_to_read_says_so(monkeypatch):
    monkeypatch.setattr(turned, "_SECONDS", -1.0)
    turn = _turn(_doc("C:\\m\\top.asm", _placed("C:\\m\\bracket.par", UPSIDE_DOWN)))
    assert "not found out" in turn.reply["note"] and turn.side([0, 0, 1]) == {}
