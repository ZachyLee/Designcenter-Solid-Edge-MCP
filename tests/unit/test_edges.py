"""Edges by their lasting number: what the drawn line of an edge says about it."""

import math
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import edges
from solidedge_mcp.backends.constants import GNTTypePropertyConstants as Kind


@pytest.fixture(autouse=True)
def _plain(monkeypatch):
    monkeypatch.setattr(edges, "late_bound", lambda each: each)
    monkeypatch.setattr(edges, "invoke_method", lambda each, name, types: each.GetFaces())
    monkeypatch.setattr(edges, "facets_with_normals", MagicMock(side_effect=RuntimeError))


def _edge(number, points, kind=None, circle=None, normals=()):
    faces = [
        SimpleNamespace(
            GetParamAtPoint=lambda *_: ((), (), (), (0.0, 0.0), ()),
            GetNormal=lambda *_, n=n: ((0.0, 0.0), n),
        )
        for n in normals
    ]
    return SimpleNamespace(
        ID=number,
        GetStrokeData=lambda *_: (len(points), [c for p in points for c in p]),
        Geometry=SimpleNamespace(Type=kind, GetCircleData=lambda *_: circle),
        GetFaces=lambda *_: (len(faces), faces),
        GetParamExtents=lambda: (0.0, 1.0),
        GetLengthAtParam=lambda a, b: 0.5,
    )


def _arc(radius, degrees, count):
    turns = [math.radians(degrees) * n / (count - 1) for n in range(count)]
    return [(0.01 + radius * math.cos(t), radius * math.sin(t), 0.02) for t in turns]


def _body(*items):
    held = SimpleNamespace(Count=len(items), Item=lambda n: items[n - 1])
    return SimpleNamespace(Edges=lambda query: held)


def test_a_line_an_arc_a_circle_and_a_free_curve():
    wave = [(0.001 * n, 0.001 * (n % 2), 0.0) for n in range(6)]
    found = edges.edges_for_picking(
        _body(
            _edge(4, [(0, 0, 0), (0, 0.003, 0.004)]),
            _edge(5, _arc(0.006, 90, 9)),
            _edge(6, _arc(0.006, 360, 25)),
            _edge(7, wave),
        )
    )
    assert [e["id"] for e in found] == [4, 5, 6, 7]
    assert [e["kind"] for e in found] == ["line", "circle", "circle", "curve"]
    assert [e["closed"] for e in found] == [False, False, True, False]
    assert found[0]["points"] == [[0, 0, 0], [0, 3, 4]] and found[0]["length"] == 5
    assert found[1]["radius"] == 6 and found[1]["length"] == pytest.approx(3 * math.pi, abs=1e-3)
    assert found[2]["length"] == pytest.approx(12 * math.pi, abs=1e-3)
    assert "radius" not in found[0] and "radius" not in found[3]


def test_few_points_ask_solid_edge_what_the_curve_is():
    # Three points always lie on a circle.
    points = _arc(0.006, 20, 3)
    middle = (0.01, 0.0, 0.02)
    arc = _edge(1, points, Kind.igCircle, (middle, (0, 0, 1), 0.006))
    free = _edge(2, points, Kind.igBSplineCurve)
    found = edges.edges_for_picking(_body(arc, free))
    assert (found[0]["kind"], found[0]["radius"]) == ("circle", 6.0)
    assert found[0]["length"] == pytest.approx(6 * math.radians(20), abs=1e-3)
    assert found[1]["kind"] == "curve"


def test_the_triangles_say_which_edges_are_smooth(monkeypatch):
    # Faces 1 and 2 lie flat beside each other, face 3 stands on the far side of face 2.
    flat = [0, 0, 0, 0, 1, 0, -1, 0, 0] + [0, 0, 0, 0, 1, 0, 1, 0, 0] + [1, 0, 0, 0, 1, 0, 1, 0, 1]
    normals = [0, 0, 1] * 6 + [1, 0, 0] * 3
    monkeypatch.setattr(edges, "facets_with_normals", lambda *_: (flat, [1, 2, 3], normals))
    found = edges.edges_for_picking(
        _body(
            _edge(1, [(0, 0, 0), (0, 1, 0)]),
            _edge(2, [(1, 0, 0), (0, 1, 0)]),
            _edge(3, [(5, 0, 0), (6, 0, 0)]),  # nowhere in the triangles, and no faces
        )
    )
    assert [e.get("smooth") for e in found] == [True, False, None]


def test_it_stops_when_the_time_is_up():
    with pytest.raises(edges.TooSlow, match="1 edges"):
        edges.edges_for_picking(_body(_edge(1, [(0, 0, 0), (1, 0, 0)])), seconds=-1)


@pytest.mark.parametrize(
    ("normals", "smooth"),
    [
        ([(1, 0, 0), (1, 0, 0)], True),
        ([(1, 0, 0), (0, 1, 0)], False),
        ([(1, 0, 0), (-1, 0, 0)], False),  # a knife edge
        ([(1, 0, 0)], None),
    ],
)
def test_smooth_is_two_faces_without_a_corner(normals, smooth):
    edge = _edge(1, [(0, 0, 0), (1, 0, 0)], normals=normals)
    assert edges.is_smooth(edge) is smooth
    assert edges.describe_edge(edge, 1).get("smooth") is smooth


def test_the_length_of_a_free_curve_is_solid_edges_own():
    wave = [(0.001 * n, 0.001 * (n % 2), 0.0) for n in range(6)]
    info = edges.describe_edge(_edge(1, wave), 1)
    assert info["length"] == 0.5 and info["max"] == [0.005, 0.001, 0.0]


def test_a_number_that_is_no_edge():
    body = MagicMock()
    body.GetEntityType.return_value = 5004  # a face
    assert edges.edge_by_id(body, 684) is None
    body.GetEntityType.return_value = 5002
    assert edges.edge_by_id(body, 4) is body.GetEntityByID.return_value
    body.GetEntityByID.side_effect = RuntimeError("E_INVALIDARG")
    assert edges.edge_by_id(body, 999) is None
