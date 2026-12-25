"""Where a face is in words, and what a repair changed. The plate is the one of 25 Dec 2026."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import body_check, face_places, sync_edits
from solidedge_mcp.backends.face_places import Place

BODY = ((-0.1524, 0.0, 0.0), (0.1524, 0.03175, 0.508))


def _hole(x, z, radius, edge_radius=None, kind="hole"):
    box = ((x - radius, 0.0, z - radius), (x + radius, 0.03175, z + radius))
    return Place(kind, box, radius, edge_radius or radius)


SIDE = Place("flat face", ((0.1524, 0.0, 0.0), (0.1524, 0.03175, 0.508)), None, None)
TWINS = {1: _hole(-0.08414, 0.2, 0.0079375), 2: _hole(-0.08414, 0.3, 0.0079375)}
#: The faulty hole: its wall is 0.2 mm bigger in radius than its edges.
FAULTY = _hole(0.08414, 0.20955, 0.0081375, 0.0079375)


def test_the_place_is_in_the_words_of_the_view_cube_and_in_mm():
    assert face_places.describe(FAULTY, BODY) == (
        "hole of 16.275 mm diameter towards the right (+X), "
        "centre at X 84.14, Y 15.875, Z 209.55 mm"
    )
    assert face_places.describe(SIDE, BODY) == (
        "flat face on the right (+X) side, centre at X 152.4, Y 15.875, Z 254 mm"
    )
    low_left = ((-0.15, 0.0, 0.01), (-0.14, 0.0, 0.02))
    assert face_places.where(low_left, BODY).startswith(
        "on the front (-Y) side, towards the left (-X) and the bottom (-Z), centre"
    )
    middle = ((-0.01, 0.0, 0.25), (0.01, 0.03175, 0.26))
    assert face_places.where(middle, BODY).startswith("near the middle, centre at X 0,")


def test_a_repaired_hole_is_named_with_its_old_and_new_size_and_its_twins():
    after = {**TWINS, 405: _hole(0.08414, 0.20955, 0.0081375), 7: SIDE}
    reply = face_places.changes({**TWINS, 405: FAULTY, 7: SIDE}, after, BODY)
    (entry,) = reply["sizes_changed"]
    assert entry["face_id"] == 405 and "towards the right (+X)" in entry["where"]
    assert entry["old_diameter"] == pytest.approx(0.015875)
    assert entry["new_diameter"] == pytest.approx(0.016275)
    assert "16.275 mm diameter and its edges 15.875 mm" in entry["was_faulty"]
    assert entry["equal_faces_of_old_size"] == [1, 2]
    assert "face_id 405, radius 7.9375, only_this_face true" in entry["advice"]
    assert "ask before" in entry["advice"]
    assert reply["faces_moved"] == [] and "face_ids_gone" not in reply


def test_a_wall_that_went_to_its_edges_still_matches_its_twins():
    after = {**TWINS, 405: _hole(0.08414, 0.20955, 0.0079375)}
    (entry,) = face_places.changes({**TWINS, 405: FAULTY}, after, BODY)["sizes_changed"]
    assert entry["old_diameter"] == entry["new_diameter"] == pytest.approx(0.015875)
    assert "advice" not in entry


def test_a_moved_face_is_named_and_the_slack_of_a_box_is_not():
    def shifted(by):
        return Place("flat face", tuple((x + by, y, z) for x, y, z in SIDE.box), None, None)

    assert face_places.changes({7: SIDE}, {7: shifted(2.5e-6)}, BODY)["faces_moved"] == []
    (entry,) = face_places.changes({7: SIDE}, {7: shifted(0.0002)}, BODY)["faces_moved"]
    assert entry["face_id"] == 7 and entry["distance"] == pytest.approx(0.0002)


def test_a_face_with_a_new_id_is_followed_and_a_lost_one_is_named():
    before = {**TWINS, 405: FAULTY, 7: SIDE}
    after = {**TWINS, 900: _hole(0.08414, 0.20955, 0.0081375)}
    reply = face_places.changes(before, after, BODY)
    assert reply["sizes_changed"][0]["face_id"] == 900
    assert reply["face_ids_gone"] == [7] and "right (+X) side" in reply["faces_gone_where"][0]
    assert "face_ids_new" not in reply


def _thing(entity_id, low, high, **more):
    return SimpleNamespace(ID=entity_id, GetRange=lambda a, b: (low, high), **more)


def _list(items):
    return SimpleNamespace(Count=len(items), Item=lambda index: items[index - 1])


@pytest.fixture
def raw(monkeypatch):
    monkeypatch.setattr(face_places, "late_bound", lambda item: item)


def test_read_tells_a_hole_from_a_shaft_and_takes_the_radius_of_its_edges(monkeypatch, raw):
    circle = SimpleNamespace(Geometry=SimpleNamespace(Radius=0.0079375))
    line = SimpleNamespace(Geometry=SimpleNamespace())
    face = _thing(
        405,
        *FAULTY.box,
        Geometry=SimpleNamespace(Radius=0.0081375),
        Edges=_list([circle, line, circle]),
    )
    monkeypatch.setattr(sync_edits, "_bore", lambda *args: SimpleNamespace(hole=True))
    assert face_places.read(face) == FAULTY
    monkeypatch.setattr(sync_edits, "_bore", lambda *args: SimpleNamespace(hole=False))
    assert face_places.read(face).kind == "round face"


def test_each_gap_is_named_by_the_open_edges_that_touch():
    x = 0.1524
    edges = [
        _thing(1, (x, 0.0, 0.0), (x, 0.03175, 0.0)),
        _thing(2, (x, 0.0, 0.508), (x, 0.03175, 0.508)),
        _thing(3, (x, 0.0, 0.0), (x, 0.0, 0.508)),
        _thing(4, (x, 0.03175, 0.0), (x, 0.03175, 0.508)),
        _thing(5, (-0.09, 0.0, 0.2), (-0.08, 0.0, 0.21)),
    ]
    big, small = body_check._gaps(edges, _thing(0, *BODY))
    assert big["where"].startswith("on the right (+X) side, centre at X 152.4,")
    assert big["size"] == pytest.approx([0.0, 0.03175, 0.508])
    assert small["where"].startswith("on the front (-Y) side, towards the left (-X)")
