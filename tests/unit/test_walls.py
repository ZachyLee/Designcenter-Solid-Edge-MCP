"""The wall a cut would leave, on boxes with real triangles."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import sync_edits, walls
from solidedge_mcp.managers import feature_manager
from solidedge_mcp.tools import features

from .test_room import _Body, _List

UP = (0.0, 0.0, 1.0)
MM = 1e-3


def _pipe(x, y, radius, low, high, face, n=48):
    """The triangles of the round face of a hole, turned so that they face its axis."""
    found = []
    ring = [
        (x + radius * math.cos(2 * math.pi * k / n), y + radius * math.sin(2 * math.pi * k / n))
        for k in range(n + 1)
    ]
    for a, b in zip(ring, ring[1:], strict=False):
        one, two, three, four = (*a, low), (*b, low), (*b, high), (*a, high)
        found += [(face, [one, three, two]), (face, [one, four, three])]
    return found


def _box(low=(0, 0, 0), high=(40 * MM, 30 * MM, 10 * MM)):
    body = _Body([(low, high)])
    corners = zip(*[iter(zip(*[iter(body.points)] * 3, strict=True))] * 3, strict=True)
    return [(face, list(each)) for face, each in zip(body.ids, corners, strict=True)]


def _hole(x, y, radius, now=0.0, start=-math.inf, end=math.inf, blind=False):
    return walls.Hole((x, y, 0.0), UP, start, end, radius, now, blind)


def test_the_nearest_side_is_the_wall():
    wall = walls.thinnest([_box()], _hole(5 * MM, 15 * MM, 4.7 * MM))
    assert wall.face_id == 5 and wall.left == pytest.approx(0.3 * MM)


def test_a_hole_over_the_side_breaks_through():
    wall = walls.thinnest([_box()], _hole(5 * MM, 15 * MM, 6 * MM))
    assert wall.left == pytest.approx(-1 * MM)


def test_the_hole_next_to_it_is_a_wall_and_growing_together_counts_twice():
    solid = [*_box(), *_pipe(10 * MM, 15 * MM, 3 * MM, 0, 10 * MM, 7)]
    solid += _pipe(20 * MM, 15 * MM, 3 * MM, 0, 10 * MM, 8)
    hole = _hole(10 * MM, 15 * MM, 4 * MM, now=3 * MM)
    assert walls.thinnest([solid], hole).face_id == 8
    assert walls.thinnest([solid], hole).left == pytest.approx(3 * MM, abs=1e-5)
    both = walls.thinnest([solid], hole, frozenset({7, 8}))
    assert both.left == pytest.approx(2 * MM, abs=1e-5)


def test_only_what_lies_beside_the_cut_counts():
    step = _box((0, 0, 20 * MM), (40 * MM, 30 * MM, 30 * MM))
    wide = _box((-20 * MM, 0, 0), (40 * MM, 30 * MM, 20 * MM))
    hole = _hole(5 * MM, 15 * MM, 4.7 * MM, start=0.0, end=20 * MM)
    assert walls.thinnest([wide, step], hole).left == pytest.approx(10.3 * MM)


def test_a_blind_hole_leaves_a_floor_and_a_through_hole_does_not():
    blind = _hole(20 * MM, 15 * MM, 3 * MM, start=0.0, end=9.6 * MM, blind=True)
    wall = walls.thinnest([_box()], blind)
    assert wall.floor and wall.face_id == 2 and wall.left == pytest.approx(0.4 * MM)
    for end in (10 * MM, 12 * MM):
        assert not walls.thinnest([_box()], blind._replace(end=end)).floor


class _Plane:
    def __init__(self, root=(0.0, 0.0, 0.0)):
        self.root = root

    def GetNormal(self, _):  # noqa: N802 - COM member name
        return UP

    def GetReferenceDirection(self, _):  # noqa: N802 - COM member name
        return (1.0, 0.0, 0.0)

    def GetRootPoint(self, _):  # noqa: N802 - COM member name
        return self.root


@pytest.fixture
def part(monkeypatch):
    """The active part: a box of 40 x 30 x 10 mm, and what was cut in it."""
    body = SimpleNamespace(GetFaceByFaceID=lambda face: face)
    doc = SimpleNamespace(RefPlanes=_List([_Plane()]))
    monkeypatch.setattr(walls, "_solids", lambda _: [_box()])
    monkeypatch.setattr(walls, "solid_models", lambda _: [(0, SimpleNamespace(Body=body))])
    monkeypatch.setattr(walls.face_places, "read", lambda face: face)
    monkeypatch.setattr(walls.face_places, "describe", lambda face, _: f"face {face}")
    monkeypatch.setattr(
        feature_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
    )
    cuts = []
    for name in ("create_hole", "create_hole_through_all", "create_cylinder_cutout", "hollow"):
        monkeypatch.setattr(
            feature_manager, name, lambda _name=name, **given: cuts.append(_name) or {"cut": 1}
        )
    return cuts


def test_a_thin_wall_is_a_question_and_nothing_is_cut(part):
    given = {"method": "through_all", "x": 5 * MM, "y": 15 * MM, "diameter": 9.4 * MM}
    reply = features.create_hole(**given)
    assert part == [] and reply["wall_left"] == pytest.approx(0.3 * MM)
    assert "Nothing was changed yet" in reply["error"] and "0.3 mm, to the face 5" in reply["error"]
    assert features.create_hole(**given, allow_thin_wall=True) == {"cut": 1}
    assert part == ["create_hole_through_all"]


def test_a_thick_wall_is_cut_at_once(part):
    assert features.create_hole(x=5 * MM, y=15 * MM, diameter=8 * MM, depth=5 * MM) == {"cut": 1}


def test_a_cut_on_the_other_side_of_the_plane_meets_no_wall(part):
    given = {"method": "through_all", "x": 5 * MM, "y": 15 * MM, "diameter": 9.4 * MM}
    assert features.create_hole(**given, direction="Reverse") == {"cut": 1}


def test_a_round_cut_and_a_hollow_ask_too(part):
    round_cut = {"shape": "cylinder", "x1": 5 * MM, "y1": 15 * MM, "radius": 4.7 * MM}
    assert "error" in features.create_primitive_cutout(**round_cut, height=5 * MM)
    assert features.create_primitive_cutout(**{**round_cut, "radius": 4 * MM}) == {"cut": 1}
    assert "error" in features.face_operation(type="hollow", thickness=0.5 * MM)
    assert features.face_operation(type="hollow", thickness=1 * MM) == {"cut": 1}


def test_a_wall_that_cannot_be_measured_does_not_stop_the_cut(part, monkeypatch):
    def broken(_):
        raise RuntimeError("no triangles")

    monkeypatch.setattr(walls, "_solids", broken)
    assert features.create_hole(x=5 * MM, y=15 * MM, diameter=9.4 * MM, depth=5 * MM) == {"cut": 1}


def test_a_hole_grows_together_with_its_mirror_image(part, monkeypatch):
    """Solid Edge's live rules size both, so the wall between them loses twice."""
    faces = {
        face: sync_edits._RoundFace(3 * MM, (x * MM, 15 * MM, 5 * MM))
        for face, x in ((7, -6), (8, 6), (9, 30))
    }
    solid = _box((-40 * MM, 0, 0))
    for face, hole in faces.items():
        solid += _pipe(hole.centre[0], 15 * MM, 3 * MM, 0, 10 * MM, face)
    monkeypatch.setattr(walls, "_solids", lambda _: [solid])
    for name, answer in {
        "_model": lambda _: None,
        "_face": lambda _model, _index, face: SimpleNamespace(ID=face),
        "_radius": lambda _: 3 * MM,
        "_bore": lambda face, _: sync_edits._Bore(6.28, True, faces[face.ID].centre, UP),
    }.items():
        monkeypatch.setattr(sync_edits, name, answer)
    grown = {"doc": None, "face_index": 0, "face_id": 7, "radius": 5.7 * MM, "all_equal": False}
    ask = walls.before_resize(**grown, only_this_face=False)
    assert ask["wall_left"] == pytest.approx(0.6 * MM, abs=1e-5)
    assert walls.before_resize(**grown, only_this_face=True) is None
    # A smaller hole makes every wall thicker, so a wall that is thin already is no question.
    monkeypatch.setattr(walls, "THIN", 20 * MM)
    assert walls.before_resize(**{**grown, "radius": 2 * MM}, only_this_face=False) is None
