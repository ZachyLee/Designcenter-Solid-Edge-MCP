"""Finding a part by name at every level (backends/find_parts.py)."""

from __future__ import annotations

from typing import Any

import pytest

from solidedge_mcp.backends import arrange, find_parts


class Col:
    def __init__(self, items: list[Any]) -> None:
        self.items, self.Count = items, len(items)

    def Item(self, at: int) -> Any:  # noqa: N802
        return self.items[at - 1]


class Placed:
    def __init__(self, file: str, inside: list[Placed] | None = None) -> None:
        self.OccurrenceFileName = self.SubOccurrenceFileName = f"C:\\m\\{file}"
        self.SubOccurrences = None if inside is None else Col(inside)


class Doc:
    def __init__(self, *items: Placed) -> None:
        self.Occurrences = Col(list(items))

    def GetSuppressedComponents(self, _: int) -> tuple[int, tuple[Any, ...]]:  # noqa: N802
        return 0, ()


def machine() -> Doc:
    clamp = [Placed("jaw.par"), Placed("AF80-3000_01.par")]
    slide = [Placed("slide plate.par"), Placed("overender shaft.par")]
    return Doc(
        Placed("Motor Slide.asm", [*slide, Placed("Clamp.asm", clamp)]),
        Placed("thomson shaft 1.00 dia.par"),
        Placed("fixed plate.par"),
        Placed(
            "Track.asm!2200mm track", [Placed("Thompson rail.par"), Placed("Thompson rail.par")]
        ),
    )


def test_a_part_in_a_subassembly_is_found_with_its_path_and_not_the_look_alike_at_the_top():
    reply = find_parts.find(machine(), "Overender Shaft")
    assert reply["match_count"] == 1 and reply["complete"] and "note" not in reply
    assert reply["matches"][0] == {
        "file": "overender shaft.par",
        "file_path": "C:\\m\\overender shaft.par",
        "placed": 1,
        "paths": [[0, 1]],
        "inside": ["Motor Slide.asm"],
    }


@pytest.mark.parametrize(
    ("name", "paths"),
    [
        ("af80-3000_01", [[0, 2, 1]]),
        ("AF80-3000_01.par", [[0, 2, 1]]),
        # Two copies, and inside a member of a family of assemblies.
        ("Thompson rails", [[3, 0], [3, 1]]),
        ("clamp", [[0, 2]]),
        ("the overender shaft part", [[0, 1]]),
    ],
)
def test_the_users_words_are_enough_at_any_level(name, paths):
    assert [each["paths"] for each in find_parts.find(machine(), name)["matches"]] == [paths]


def test_more_files_with_the_name_are_all_named():
    reply = find_parts.find(machine(), "plate")
    assert [each["file"] for each in reply["matches"]] == ["slide plate.par", "fixed plate.par"]
    assert "ask which" in reply["note"]


def test_a_part_that_is_nowhere_is_said_to_be_nowhere_with_the_closest_names():
    reply = find_parts.find(machine(), "gearbox shaft")
    assert reply["matches"] == [] and "at any level" in reply["note"]
    assert reply["closest"] == ["overender shaft.par", "thomson shaft 1.00 dia.par"]
    assert find_parts.find(machine(), "gearbox")["closest"] == []
    assert "error" in find_parts.find(machine(), " .par")


def test_a_search_that_ran_out_of_time_does_not_say_no(monkeypatch):
    monkeypatch.setattr(find_parts, "FIND_SECONDS", -1.0)
    reply = find_parts.find(machine(), "overender shaft")
    assert reply["complete"] is False
    assert "Do not say that a part is not here" in reply["note"]


def test_the_copies_of_each_part_are_counted_at_every_level_most_first():
    reply = find_parts.copies(machine())
    assert reply["parts"][0] == {"file": "Thompson rail.par", "placed": 2}
    assert not any(".asm" in each["file"] for each in reply["parts"])
    assert (reply["part_files"], reply["parts_placed"], reply["complete"]) == (7, 8, True)
    assert "note" not in reply


def test_a_count_that_ran_out_of_time_says_that_it_is_not_complete(monkeypatch):
    monkeypatch.setattr(find_parts, "FIND_SECONDS", -1.0)
    reply = find_parts.copies(machine())
    assert reply["complete"] is False and "not complete" in reply["note"]


@pytest.mark.parametrize(("limit", "seconds"), [("600", 120.0), ("", 108.0), ("0", 120.0)])
def test_reading_stops_before_the_call_itself_is_stopped(monkeypatch, limit, seconds):
    monkeypatch.setenv("SOLIDEDGE_MCP_CALL_TIMEOUT", limit)
    assert find_parts._seconds() == seconds


def test_a_common_name_gives_a_short_reply():
    doc = Doc(
        *(Placed("bolt.par") for _ in range(50)), *(Placed(f"bolt {n}.par") for n in range(30))
    )
    reply = find_parts.find(doc, "bolt")
    assert (len(reply["matches"]), reply["match_count"]) == (20, 31)
    assert (reply["matches"][0]["placed"], len(reply["matches"][0]["paths"])) == (50, 10)


def test_the_list_names_what_the_subassemblies_hold_and_counts_when_it_is_much(monkeypatch):
    reply = find_parts.inside(machine())
    assert "property find" in reply["note"]
    assert reply["parts_inside"] == {
        "Motor Slide.asm": [
            "slide plate.par",
            "overender shaft.par",
            "jaw.par",
            "AF80-3000_01.par",
        ],
        "Track.asm!2200mm track": ["Thompson rail.par"],
    }
    monkeypatch.setattr(find_parts, "_MOST_INSIDE", 4)
    counts = find_parts.inside(machine())["parts_inside"]
    assert counts == {"Motor Slide.asm": 4, "Track.asm!2200mm track": 2}
    monkeypatch.setattr(find_parts, "_INSIDE_SECONDS", -1.0)
    assert "too many" in find_parts.inside(machine())["note"]
    assert find_parts.inside(Doc(Placed("a.par"))) == {}


def test_a_member_of_a_family_of_assemblies_is_an_assembly():
    assert arrange.is_assembly("c:\\t.ASM!2200mm track") and arrange.is_assembly("t.asm")
    assert not arrange.is_assembly("t.asm.par") and not arrange.is_assembly("t.par!x")
