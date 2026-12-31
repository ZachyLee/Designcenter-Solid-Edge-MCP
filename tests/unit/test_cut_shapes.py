"""The wall that a box, ball or sketch cut would leave, and that a moved face leaves behind it."""

from __future__ import annotations

import math
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import cut_shapes, sync_edits, walls
from solidedge_mcp.backends.constants import GNTTypePropertyConstants
from solidedge_mcp.managers import feature_manager
from solidedge_mcp.tools import features

from .test_room import _SIDES, _List
from .test_walls import MM, _box, _pipe, _Plane

INF = math.inf
TOP = cut_shapes.Frame((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def _mm(*values):
    return tuple(value * MM for value in values)


def _rectangle(x1, y1, x2, y2):
    spots = [_mm(x1, y1), _mm(x2, y1), _mm(x2, y2), _mm(x1, y2)]
    return list(zip(spots, spots[1:] + spots[:1], strict=True))


def _left(solid, outline, start=-INF, end=INF):
    """What stays in mm, and at which face; the plate is 40 x 30 x 10 mm."""
    wall = cut_shapes.beside_outline([solid], TOP, outline, start * MM, end * MM, walls.THIN)
    return None if wall is None else (round(wall.left / MM, 3), wall.face_id, wall.floor)


def test_a_pocket_near_a_side_and_a_thin_floor():
    assert _left(_box(), _rectangle(0.4, 10, 12, 20)) == (0.4, 5, False)
    assert _left(_box(), _rectangle(5, 10, 12, 20), 0, 9.3) == (0.7, 2, True)
    assert _left(_box(), _rectangle(5, 10, 12, 20), 0.6, 5) == (0.6, 1, True)
    assert _left(_box(), _rectangle(5, 10, 12, 20), 2, 8) is None


def test_a_cut_that_runs_out_at_the_side_or_through_is_no_question():
    assert _left(_box(), _rectangle(-5, 10, 12, 20)) is None
    assert _left(_box(), _rectangle(0, 10, 12, 20)) is None  # flush with the side
    assert _left(_box(), _rectangle(-5, -5, 50, 50), 5, 10) is None  # the whole top goes
    assert _left(_box(), _rectangle(5, 10, 12, 20), 0, 10) is None
    assert _left(_box(), _rectangle(5, 10, 12, 20), 0, 12) is None


def test_a_slot_that_runs_out_still_leaves_a_wall_beside_it():
    assert _left(_box(), _rectangle(-5, 0.5, 12, 20)) == (0.5, 3, False)


def test_the_corner_of_a_pocket_near_a_hole():
    solid = [*_box(), *_pipe(20 * MM, 20 * MM, 3 * MM, 0, 10 * MM, 7, n=180)]
    diagonal = 20 - (3 + 0.6) / math.sqrt(2)
    left, face, _ = _left(solid, _rectangle(5, 5, diagonal, diagonal))
    assert face == 7 and left == pytest.approx(0.6, abs=0.01)


def test_a_wall_that_was_thin_before_is_no_question():
    """A tube next to the cut: the cut ends in the air before it."""
    thin = _box(_mm(12.3, 0, 0), _mm(12.8, 30, 10))
    joined = [*_box(_mm(0, 0, 0), _mm(12, 30, 10)), *[(face + 10, t) for face, t in thin]]
    assert _left(joined, _rectangle(2, 5, 12.1, 20)) is None
    # Below the cut: 0.5 mm of sheet, 0.2 mm under where the cut ends in the open.
    under = _box(_mm(0, 0, 10.2), _mm(40, 30, 10.7))
    stacked = [*_box(), *[(face + 10, t) for face, t in under]]
    assert _left(stacked, _rectangle(5, 5, 12, 20), 0, 10.1) is None


def test_a_wall_above_or_below_the_cut_does_not_count():
    step = [(face + 10, t) for face, t in _box(_mm(0, 0, 20), _mm(5, 30, 30))]
    assert _left([*_box(), *step], _rectangle(5.5, 5, 12, 20), 0, 10) is None


@pytest.mark.parametrize(
    ("centre", "radius", "left"),
    [((20, 15, 10), 9.4, 0.6), ((20, 15, 10), 5, None), ((4, 15, 10), 3.7, 0.3)],
)
def test_a_ball(centre, radius, left):
    wall = cut_shapes.beside_ball([_box()], _mm(*centre), radius * MM, walls.THIN)
    assert (None if wall is None else pytest.approx(wall.left / MM)) == left


def _line(a, b):
    return SimpleNamespace(GetStartPoint=lambda: a, GetEndPoint=lambda: b)


def _arc(centre, radius, start, sweep):
    ends = [
        (centre[0] + radius * math.cos(at), centre[1] + radius * math.sin(at))
        for at in (start, start + sweep)
    ]
    return SimpleNamespace(
        GetCenterPoint=lambda: centre,
        GetStartPoint=lambda: ends[0],
        GetEndPoint=lambda: ends[1],
        Radius=radius,
        SweepAngle=abs(sweep),
        Orientation=int(sweep > 0),
    )


def _profile(lines=(), arcs=(), circles=(), splines=(), helpers=()):
    return SimpleNamespace(
        Lines2d=_List([*lines, *helpers]),
        Arcs2d=_List(arcs),
        Circles2d=_List(circles),
        Ellipses2d=_List(),
        EllipticalArcs2d=_List(),
        BSplineCurves2d=_List(splines),
        IsConstructionElement=lambda each: each in helpers,
        Convert2DCoordinate=lambda x, y: (x, y, 0.0),
    )


def _square(x1, y1, x2, y2):
    return [_line(a, b) for a, b in _rectangle(x1, y1, x2, y2)]


def test_a_sketch_is_read_as_straight_pieces():
    helper = _line((0, 0), (1, 1))
    assert len(cut_shapes.outline(_profile(_square(0, 0, 5, 5), helpers=[helper]))) == 4
    circle = SimpleNamespace(GetCenterPoint=lambda: (0.0, 0.0), Radius=0.01)
    ring = cut_shapes.outline(_profile(circles=[circle]))
    assert cut_shapes._inside((0.0099, 0.0), ring) and not cut_shapes._inside((0.0101, 0.0), ring)


@pytest.mark.parametrize("way", [1, -1])
def test_a_half_circle_goes_round_on_its_own_side(way):
    half = _arc((0.0, 0.0), 0.01, math.pi / 2, way * math.pi)
    outline = cut_shapes.outline(_profile([_line((0.0, -0.01), (0.0, 0.01))], [half]))
    assert cut_shapes._inside((-0.005 * way, 0.0), outline)
    assert not cut_shapes._inside((0.005 * way, 0.0), outline)


def test_an_open_or_free_formed_sketch_is_not_checked():
    assert cut_shapes.outline(_profile(_square(0, 0, 5, 5)[:3])) is None
    assert cut_shapes.outline(_profile(_square(0, 0, 5, 5), splines=[object()])) is None


@pytest.fixture
def part(monkeypatch):
    """The active part: the plate, the sketch in front, and what was changed."""
    faces = {
        face: SimpleNamespace(
            ID=face, Geometry=SimpleNamespace(Type=GNTTypePropertyConstants.igPlane)
        )
        for face in (*_SIDES, 7)
    }
    body = SimpleNamespace(GetFaceByFaceID=lambda face: faces[face])
    doc = SimpleNamespace(RefPlanes=_List([_Plane()]))
    monkeypatch.setattr(walls, "_solids", lambda _: [_box()])
    monkeypatch.setattr(walls, "solid_models", lambda _: [(0, SimpleNamespace(Body=body))])
    monkeypatch.setattr(walls.face_places, "read", lambda face: face)
    monkeypatch.setattr(walls.face_places, "describe", lambda face, _: f"face {face.ID}")
    monkeypatch.setattr(sync_edits, "_model", lambda _: SimpleNamespace(Body=body))
    monkeypatch.setattr(sync_edits, "face_normal", lambda face: _SIDES[face.ID][2])
    monkeypatch.setattr(
        feature_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
    )
    seen = SimpleNamespace(made=[], sketch=None)
    monkeypatch.setattr(
        feature_manager, "sketch_manager", SimpleNamespace(get_active_sketch=lambda: seen.sketch)
    )
    for name in (
        "create_extruded_cutout",
        "create_extruded_cutout_through_all",
        "create_box_cutout_by_two_points",
        "create_cylinder_cutout",
        "create_sphere_cutout",
        "move_face",
    ):
        monkeypatch.setattr(
            feature_manager,
            name,
            lambda _name=name, **given: seen.made.append((_name, given)) or {},
        )
    return seen


def test_a_sketch_cut_asks_and_goes_on_when_told(part):
    part.sketch = _profile(_square(0.4, 10, 12, 20))
    reply = features.create_extruded_cutout("through_all")
    assert part.made == [] and reply["wall_left"] == pytest.approx(0.4 * MM)
    assert "the cut would leave a wall of only 0.4 mm, to the face 5" in reply["error"]
    assert features.create_extruded_cutout("through_all", allow_thin_wall=True) == {}
    assert [name for name, _ in part.made] == ["create_extruded_cutout_through_all"]


@pytest.mark.parametrize(
    ("distance", "direction", "asks"),
    [(9.5, "Normal", True), (5, "Normal", False), (9.5, "Reverse", False), (19, "Symmetric", True)],
)
def test_a_sketch_cut_goes_the_way_it_is_told(part, distance, direction, asks):
    part.sketch = _profile(_square(5, 10, 12, 20))
    reply = features.create_extruded_cutout("finite", distance=distance * MM, direction=direction)
    assert ("error" in reply) is asks


def test_a_sketch_that_cannot_be_read_is_cut(part):
    part.sketch = object()
    assert features.create_extruded_cutout("finite", distance=9.5 * MM) == {}


def test_a_box_and_a_ball_ask(part):
    box = dict(zip(("x1", "y1", "z1", "x2", "y2", "z2"), _mm(5, 5, 0, 12, 12, 9.5), strict=True))
    assert features.create_primitive_cutout("box", **box)["wall_left"] == pytest.approx(0.5 * MM)
    assert features.create_primitive_cutout("box", **{**box, "z2": 8 * MM}) == {}
    ball = {"x1": 20 * MM, "y1": 15 * MM, "z1": 10 * MM}
    asked = features.create_primitive_cutout("sphere", **ball, radius=9.6 * MM)
    assert asked["wall_left"] == pytest.approx(0.4 * MM)
    assert features.create_primitive_cutout("sphere", **ball, radius=5 * MM) == {}


def test_a_cylinder_is_checked_from_its_start_height(part):
    round_cut = {"shape": "cylinder", "x1": 20 * MM, "y1": 15 * MM, "radius": 3 * MM}
    asked = features.create_primitive_cutout(**round_cut, z1=0.5 * MM, height=9.5 * MM)
    assert asked["wall_left"] == pytest.approx(0.5 * MM)
    assert features.create_primitive_cutout(**round_cut, z1=5 * MM, height=5 * MM) == {}
    assert "error" in features.create_primitive_cutout(**round_cut, z1=6 * MM, height=3.5 * MM)


def test_a_minus_height_is_refused(part):
    reply = features.create_primitive_cutout("cylinder", radius=0.003, z1=0.01, height=-0.004)
    assert "positive" in reply["error"] and part.made == []


@pytest.mark.parametrize(
    ("distance", "direction", "asks"),
    [(-9.4, None, True), (-8, None, False), (9.4, None, False), (9.4, (0, 0, -2), True)],
)
def test_a_flat_face_that_moves_in(part, distance, direction, asks):
    way = dict(
        zip(("direction_x", "direction_y", "direction_z"), direction or (0, 0, 0), strict=True)
    )
    given = {"type": "move", "face_id": 2, "distance": distance * MM, **way}
    reply = features.face_operation(**given)
    assert ("error" in reply) is asks and (part.made == []) is asks
    if asks:
        assert reply["wall_left"] == pytest.approx(0.6 * MM)
        assert features.face_operation(**given, allow_thin_wall=True) == {}


def test_a_side_that_moves_into_a_hole_breaks_through(part, monkeypatch):
    solid = [*_box(), *_pipe(5 * MM, 15 * MM, 3 * MM, 0, 10 * MM, 7, n=180)]
    monkeypatch.setattr(walls, "_solids", lambda _: [solid])
    faces = {"type": "move", "face_id": 5}
    assert features.face_operation(**faces, distance=-1.4 * MM)["wall_left"] == pytest.approx(
        0.6 * MM, abs=1e-5
    )
    assert "break through" in features.face_operation(**faces, distance=-3 * MM)["error"]
    assert features.face_operation(**faces, distance=-0.5 * MM) == {}


def test_a_hole_that_moves(part, monkeypatch):
    solid = [*_box(), *_pipe(10 * MM, 15 * MM, 3 * MM, 0, 10 * MM, 7, n=180)]
    monkeypatch.setattr(walls, "_solids", lambda _: [solid])
    hole = SimpleNamespace(ID=7, Geometry=SimpleNamespace(Type=0))
    monkeypatch.setattr(sync_edits, "_face", lambda *_: hole)
    monkeypatch.setattr(sync_edits, "_radius", lambda _: 3 * MM)
    centre, up = _mm(10, 15, 5), (0.0, 0.0, 1.0)
    monkeypatch.setattr(sync_edits, "_bore", lambda *_: sync_edits._Bore(6.28, True, centre, up))

    def move(x, z=0.0):
        way = (math.copysign(1.0, x) if x else 0.0, 0.0, 1.0 if z else 0.0)
        return walls.before_move(None, 0, 7, abs(x or z) * MM, way)

    assert move(-6.5)["wall_left"] == pytest.approx(0.5 * MM, abs=1e-5)
    assert move(-5) is None and move(6.5) is None
    assert move(0.0, 3) is None  # along its own axis no wall changes


def test_a_face_whose_mirror_image_moves_too(part, monkeypatch):
    """The live rules move both sides of a plate that lies in the middle of a base plane."""
    monkeypatch.setattr(walls, "_solids", lambda _: [_box(_mm(0, 0, -5), _mm(40, 30, 5))])
    given = {"type": "move", "face_id": 2, "distance": -4.7 * MM}
    assert features.face_operation(**given)["wall_left"] == pytest.approx(0.6 * MM)
    assert features.face_operation(**given, only_this_face=True) == {}


@pytest.fixture
def tried(part, monkeypatch):
    """The move is made on a copy: ``tried.after`` is what Solid Edge makes of it there."""
    seen = SimpleNamespace(after=None, moved=[], closed=0)

    @contextmanager
    def copy_of(_):
        try:
            yield "copy"
        finally:
            seen.closed += 1

    def move(doc, faces, way, distance):
        assert doc == "copy"  # never the user's part
        seen.moved.append((faces[0].ID, way, distance))

    monkeypatch.setattr(walls.wall_trial, "copy_of", copy_of)
    monkeypatch.setattr(
        walls, "_solids", lambda doc: [seen.after if doc == "copy" and seen.moved else _box()]
    )
    monkeypatch.setattr(sync_edits, "ensure_synchronous", lambda doc: False)
    monkeypatch.setattr(sync_edits, "_edit_once", lambda doc, only, run: (run(), {}))
    monkeypatch.setattr(sync_edits, "_move", move)
    return seen


def _in(distance, **more):
    return features.face_operation(type="move", face_id=2, distance=-distance * MM, **more)


def test_a_wall_that_moves_along_is_no_question(part, tried):
    """A tube: its inner side goes with the outer one, so the wall stays 10 mm."""
    tried.after = _box(_mm(0, 0, -20), _mm(40, 30, -10))
    assert _in(20) == {}
    assert [name for name, _ in part.made] == ["move_face"]
    assert tried.moved == [(2, (0.0, 0.0, 1.0), -20 * MM)] and tried.closed == 1


def test_a_real_thin_wall_is_told_as_it_was_measured(part, tried):
    tried.after = _box(_mm(0, 0, -0.1), _mm(40, 30, 0.6))
    reply = _in(9.4)
    assert reply["wall_left"] == pytest.approx(0.7 * MM) and reply["wall_face_id"] == 1
    assert "0.7 mm" in reply["error"] and part.made == [] and tried.closed == 1


def test_a_wall_that_is_really_broken_through_still_asks(part, tried):
    tried.after = [each for each in _box(_mm(0, 0, -3), _mm(40, 30, 0)) if each[0] != 1]
    assert "break through" in _in(12)["error"]


def test_no_copy_is_made_for_a_safe_move_or_one_face(part, tried):
    assert _in(5) == {}
    assert "0.6 mm" in _in(9.4, only_this_face=True)["error"]
    assert tried.closed == 0


def test_a_copy_that_fails_leaves_the_question(part, tried):
    tried.after = []
    assert _in(9.4)["wall_left"] == pytest.approx(0.6 * MM)


def test_the_copy_is_closed_and_deleted_and_the_part_is_in_front(tmp_path, monkeypatch):
    folder = tmp_path / "trial"
    folder.mkdir()
    monkeypatch.setattr(walls.wall_trial.tempfile, "mkdtemp", lambda prefix: str(folder))
    calls = []
    copy = SimpleNamespace(
        Activate=lambda: calls.append("copy in front"),
        Close=lambda save: calls.append(("close", save)),
    )
    app = SimpleNamespace(
        DisplayAlerts=True, Documents=SimpleNamespace(Open=lambda path, flag: copy)
    )
    doc = SimpleNamespace(
        Type=1,
        Application=app,
        SaveCopyAs=lambda path: open(path, "w").close(),
        Activate=lambda: calls.append("in front"),
    )
    with pytest.raises(ValueError), walls.wall_trial.copy_of(doc) as opened:
        assert opened is copy and (folder / "trial.par").exists()
        raise ValueError
    assert calls == ["copy in front", ("close", False), "in front"] and not folder.exists()
