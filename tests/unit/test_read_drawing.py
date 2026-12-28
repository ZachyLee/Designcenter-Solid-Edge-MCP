"""A drawing read as views of a part, and the reply of the check, on a made-up drawing."""

import json
import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import drawing_lines as dl
from solidedge_mcp.backends.export import ExportManager
from solidedge_mcp.backends.export import _read_drawing as rd
from solidedge_mcp.backends.query import QueryManager
from solidedge_mcp.backends.query import _against_drawing as ad
from tests.unit.made_up_drawing import (
    FIRST,
    THIRD,
    Items,
    bracket,
    draft,
    loop,
    sheet,
    width_dimension,
)


def read(doc, view=""):
    manager = MagicMock()
    manager.get_active_document.return_value = doc
    return ExportManager(manager).get_part_views(view)


def by_name(reply):
    return {v["view"]: v for v in reply["views_mm"]}


def test_three_views_named_at_true_size_with_outlines_to_draw():
    reply = read(draft(sheet(), [width_dimension()], ["THIRD ANGLE PROJECTION"]))
    views = by_name(reply)
    assert set(views) == {"front", "right", "top"}
    assert views["front"]["size"] == [100, 40] and views["right"]["size"] == [60, 40]
    assert views["top"]["circles_x_y_diameter"] == [[30, 35, 12]]
    assert len(views["right"]["outline"][0]["segments"]) == 5
    assert len(views["front"]["hidden_lines"]) == 3
    assert views["front"]["dimensions"] == ["x 0.0 to 100.0 = 100.0"]
    assert reply["scale"].startswith("True size, proven: 1 of 1")
    assert reply["projection"].startswith("Third angle")


def test_first_angle_puts_the_same_names_on_the_other_sides():
    reply = read(draft(sheet(FIRST), [], ["First angle projection"]))
    views = by_name(reply)
    assert views["top"]["size"] == [100, 60] and views["right"]["size"] == [60, 40]
    assert views["top"]["why"] == "below the front view"


def test_a_drawing_that_does_not_tell_the_angle_says_so():
    assert "assume THIRD angle" in read(draft(sheet()))["projection"]


def test_half_scale_is_proven_and_made_true():
    reply = read(draft(sheet(scale=0.5), [width_dimension(scale=0.5)]))
    assert "times 2" in reply["scale"]
    assert by_name(reply)["front"]["size"] == [100, 40]


def test_without_a_dimension_the_scale_is_not_proven():
    assert read(draft(sheet()))["scale"].startswith("NOT PROVEN")


def test_a_dimension_that_was_typed_over_makes_it_not_to_scale():
    dimensions = [width_dimension(v) for v in (100.0, 137.0, 151.0)]
    assert read(draft(sheet(), dimensions))["scale"].startswith("NOT TO SCALE")


def along(axis, low, high, place):
    """A linear dimension from ``low`` to ``high`` along x or y of a view whose corner is there."""
    (x, y), k = place, 0 if axis == "right" else 1
    if k == 0:
        points = ((x + low, y - 1), (x + low, y - 12), (x + high, y - 1), (x + high, y - 12))
        return dl.Dimension("linear", high - low, (*points, (x + low + 1, y - 10)))
    points = ((x - 1, y + low), (x - 12, y + low), (x - 1, y + high), (x - 12, y + high))
    return dl.Dimension("linear", high - low, (*points, (x - 10, y + low + 1)))


def test_sizes_without_a_dimension_are_listed():
    reply = read(draft(sheet(), [width_dimension()]))
    assert reply["not_dimensioned_mm"] == [
        "x from 0 to: 30",
        "z from 0 to: 10, 40",
        "y from 0 to: 10, 35, 60",
        "diameter 12 at x 30, y 35",
    ]
    assert "measured from its lines" in reply["tell_the_user"]


def test_a_chain_of_dimensions_and_a_note_give_every_size():
    front, right, top = THIRD["front"], THIRD["right"], THIRD["top"]
    chain = [
        along("right", 0, 100, front),
        along("up", 0, 10, front),
        along("up", 10, 40, front),
        along("right", 0, 60, right),
        along("right", 0, 10, right),
        along("right", 30, 100, top),
        along("up", 35, 60, top),
    ]
    reply = read(draft(sheet(), chain, ["1x Ø12 THRU"]))
    assert reply["not_dimensioned_mm"].startswith("None") and "tell_the_user" not in reply
    # One link less, and what hung on it is named.
    assert read(draft(sheet(), chain[:-1], ["12 DIA"]))["not_dimensioned_mm"] == ["y from 0 to: 35"]


def test_a_mirrored_place_is_given_and_slanted_ends_stand_apart():
    x, y = THIRD["front"]
    ramp = loop((0, 0), (100, 0), (100, 20), (80, 40), (20, 40), (0, 20))
    curves = [dl.move(c, lambda p: (x + p[0], y + p[1])) for c in ramp]
    for foot in (5, 95):
        curves.append(dl.Curve((x + foot, y), (x + foot, y + 10)))
    reply = read(draft(curves, [width_dimension(), along("right", 0, 5, (x, y))]))
    assert reply["not_dimensioned_mm"] == [
        "z from 0 to: 40",
        "ends of slanted edges, x from 0 to: 20",
        "ends of slanted edges, z from 0 to: 20",
    ]


def test_a_border_centre_lines_and_copies_are_left_out_and_counted():
    border = loop((0, 0), (420, 0), (420, 297), (0, 297), layer="B", look=(1, 1))
    axis = dl.Curve((80.0, 100.0), (80.0, 200.0), layer="0", line_type="CENTER")
    doc = draft([*sheet(), *border, axis, *sheet()[:3]], [], ["one", "two", "three"])
    reply = read(doc)
    assert set(by_name(reply)) == {"front", "right", "top"}
    left = reply["not_part_of_the_part"]
    assert left["centre lines"] == 1 and left["copies of a line"] == 3
    assert left["border and title block"] == 4


def test_construction_lines_drawn_many_times_are_no_part():
    far = dl.circle((60.0, -100.0), 170.0, layer="C", look=(2, 1), line_type="Solid")
    reply = read(draft([*sheet(), *[far] * 10]))
    assert by_name(reply)["front"]["size"] == [100, 40]


def test_a_view_beside_the_others_is_not_named():
    detail = loop((300, 200), (330, 200), (330, 222), (300, 222), layer="0", look=(0, 1))
    views = read(draft([*sheet(), *detail]))["views_mm"]
    assert [v["view"] for v in views if v["view"].startswith("view ")] == ["view 4"]
    assert "Not named, not safe" in views[-1]["why"]


def test_one_view_only_and_an_unknown_one():
    doc = draft(sheet())
    assert [v["view"] for v in read(doc, "top")["views_mm"]] == ["top"]
    assert "This drawing has: front, right, top" in read(doc, "left")["error"]


def test_refusals():
    part = MagicMock(Type=1)
    assert "error" in read(part)
    assert "No lines of a part" in read(draft([]))["error"]


def test_the_projection_symbol_tells_the_angle_and_is_no_view():
    def symbol(x):
        big, small = 4.0, 2.0
        return [
            dl.circle((400.0, 10.0), big),
            dl.circle((400.0, 10.0), small),
            dl.Curve((x, 10 - small), (x, 10 + small)),
            dl.Curve((x + 9, 10 - big), (x + 9, 10 + big)),
            dl.Curve((x, 10 + small), (x + 9, 10 + big)),
            dl.Curve((x, 10 - small), (x + 9, 10 - big)),
        ]

    for x, angle in ((410.0, "Third"), (381.0, "First")):
        own = [c._replace(layer="S", look=(3, 1)) for c in symbol(x)]
        places = THIRD if angle == "Third" else FIRST
        reply = read(draft([*sheet(places), *own]))
        assert reply["projection"].startswith(angle)
        assert len(reply["views_mm"]) == 3


def test_an_outline_with_an_arc_goes_round_ready_to_draw():
    curves = [
        dl.Curve((0.0, 0.0), (40.0, 0.0)),
        dl.Curve((40.0, 20.0), (40.0, 0.0)),
        dl.arc((20.0, 20.0), (40.0, 20.0), (0.0, 20.0), math.pi),
        dl.Curve((0.0, 20.0), (0.0, 0.0)),
    ]
    outer, _, loose = dl.closed_outlines(curves)
    assert not loose and len(outer) == 1
    segments = dl.as_profile(outer[0])["segments"]
    assert [s["through"] for s in segments if "through" in s] == [[20.0, 40.0]]


def test_a_reply_that_is_too_long_names_what_it_leaves_out():
    big = {"view": "top", "size": [1, 1], "hidden_lines": [[1.5] * 4] * 1200}
    small = {"view": "front", "size": [1, 1]}
    reply = rd._that_fits({"views_mm": [dict(big), dict(small)]})
    assert "view='top'" in reply["views_mm"][0]["left_out"]
    alone = rd._that_fits({"views_mm": [dict(big)]})
    assert len(json.dumps(alone)) <= rd.MOST_CHARACTERS
    assert alone["views_mm"][0]["hidden_lines_left_out"].endswith("the smallest or last")


# --- query_body(property="against_drawing") ---------------------------------


@pytest.fixture
def check(monkeypatch):
    def run(part, *drafts, kind=1):
        body = MagicMock(Volume=1.0)
        body.Edges.return_value.Count = 20
        doc = MagicMock(Type=kind)
        doc.Models = Items(MagicMock(Body=body))
        manager = MagicMock()
        manager.get_active_document.return_value = doc
        app = manager.connection.get_application.return_value
        app.Documents = Items(doc, *drafts)
        monkeypatch.setattr(ad, "read_part", lambda _: part)
        return QueryManager(manager).check_against_drawing()

    return run


def test_a_right_part_matches(check):
    reply = check(bracket(), draft(sheet(), [width_dimension()], ["THIRD ANGLE PROJECTION"]))
    assert reply["verdict"] == "MATCHES: all 21 lines of the drawing are on the part."
    assert reply["tolerance_mm"] == 0.2 and "warnings" not in reply


def test_many_lines_with_only_their_ends_on_the_part_are_all_counted(check, monkeypatch):
    side = {"view": "front", "drawing_lines": 40, "found_on_part": 20}
    side["only_ends_on_part"] = ["one", "and 19 more"]
    monkeypatch.setattr(ad.dc, "compare", lambda *_: [side])
    reply = check(bracket(), draft(sheet(), [width_dimension()]))
    assert reply["verdict"].startswith("MATCHES but for 20 of 40 lines")


def test_a_wrong_part_differs(check):
    reply = check(bracket(foot=57.0), draft(sheet(), [width_dimension()]))
    assert reply["verdict"].startswith("DIFFERS")


def test_a_mirrored_part_is_wrong_only_when_the_drawing_tells_the_angle(check):
    part = bracket(to=lambda p: (p[0], -p[1], p[2]))
    told = check(part, draft(sheet(), [width_dimension()], ["THIRD ANGLE PROJECTION"]))
    assert told["verdict"].startswith("DIFFERS") and "MIRROR IMAGE" in told["warnings"][0]
    untold = check(part, draft(sheet(), [width_dimension()]))
    assert untold["verdict"].startswith("MATCHES") and "FIRST angle" in untold["warnings"][0]


def test_an_unproven_scale_is_fitted_and_said(check):
    reply = check(bracket(), draft(sheet(scale=0.5)))
    assert reply["verdict"].startswith("MATCHES")
    assert "1:2" in reply["scale"] and "NOT checked" in reply["scale"]


def test_a_drawing_that_is_not_to_scale_is_not_checked(check):
    dimensions = [width_dimension(v) for v in (100.0, 137.0, 151.0)]
    assert check(bracket(), draft(sheet(), dimensions))["verdict"].startswith("NOT CHECKED")


def test_what_has_to_be_open(check):
    drawing = draft(sheet())
    assert "No drawing is open" in check(bracket())["error"]
    assert "2 drawings are open" in check(bracket(), drawing, drawing)["error"]
    assert "Bring the part to the front" in check(bracket(), drawing, kind=2)["error"]
