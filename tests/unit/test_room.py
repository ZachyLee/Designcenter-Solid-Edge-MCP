"""The room in front of a flat face, on boxes with real triangles."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import measuring, room
from solidedge_mcp.backends.constants import DocumentTypeConstants, GNTTypePropertyConstants

#: Corner numbers (x + 2y + 4z) of the two triangles of each side, and the side's outward normal.
_SIDES = {
    1: ((0, 2, 1), (1, 2, 3), (0, 0, -1)),
    2: ((4, 5, 6), (5, 7, 6), (0, 0, 1)),
    3: ((0, 1, 4), (1, 5, 4), (0, -1, 0)),
    4: ((2, 6, 3), (3, 6, 7), (0, 1, 0)),
    5: ((0, 4, 2), (2, 4, 6), (-1, 0, 0)),
    6: ((1, 3, 5), (3, 7, 5), (1, 0, 0)),
}
_PLACE = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0.0, 0.0, 0.0, 1.0]


class _List(list):
    Count = property(len)

    def Item(self, number):  # noqa: N802 - COM member name
        return self[number - 1]


class _Body:
    def __init__(self, boxes):
        self.points, self.ids = [], []
        for low, high in boxes:
            corners = [[(low, high)[n >> k & 1][k] for k in range(3)] for n in range(8)]
            for face, (*triangles, _) in _SIDES.items():
                for triangle in triangles:
                    self.points += [value for n in triangle for value in corners[n]]
                    self.ids.append(face)

    def GetFaceByFaceID(self, face_id):  # noqa: N802 - COM member name
        kind = GNTTypePropertyConstants.igPlane if face_id in _SIDES else 0
        return SimpleNamespace(id=face_id, Geometry=SimpleNamespace(Type=kind))


def _placed(name, *boxes, matrix=_PLACE):
    """A placed part made of boxes, given in the part's own coordinates."""
    ends = [
        [sum(p[r] * matrix[4 * r + k] for r in range(3)) + matrix[12 + k] for k in range(3)]
        for box in boxes
        for p in ([box[n >> k & 1][k] for k in range(3)] for n in range(8))
    ]
    low, high = ([pick(p[k] for p in ends) for k in range(3)] for pick in (min, max))
    document = SimpleNamespace(Models=_List([SimpleNamespace(Body=_Body(boxes))]))
    return SimpleNamespace(
        Name=name,
        SubOccurrences=None,
        OccurrenceDocument=document,
        GetMatrix=lambda _: matrix,
        GetRangeBox=lambda *_: (low, high),
    )


@pytest.fixture(autouse=True)
def _solid_edge(monkeypatch):
    monkeypatch.setattr(room, "body_facets", lambda body, _: (body.points, body.ids))
    monkeypatch.setattr(room.gaps, "_clashes", lambda *_: False)
    monkeypatch.setattr(room.sync_edits, "face_normal", lambda face: _SIDES[face.id][2])
    monkeypatch.setattr(
        room, "solid_models", lambda document: [(0, each) for each in document.Models]
    )


def _assembly(*parts):
    return SimpleNamespace(
        Type=DocumentTypeConstants.igAssemblyDocument, Occurrences=_List(list(parts))
    )


# A foot that stands against a plate (gap 0 at y 0), with a pad of that plate 6.35 mm below it.
_FOOT = ((0.0, 0.0, 0.0), (0.05, 0.012, 0.1))
_PLATE = [((-0.1, -0.02, -0.2), (0.1, 0.0, 0.2)), ((0.0, 0.0, -0.05), (0.05, 0.02, -0.00635))]


def test_the_room_to_a_pad_of_a_part_that_the_foot_already_touches():
    found = room.in_front(_assembly(_placed("foot", _FOOT), _placed("plate", *_PLATE)), [0], 1)
    assert found["distance"] == pytest.approx(0.00635)
    assert found["part_b"] == {"name": "plate", "path": [1]}
    assert found["direction"] == [0.0, 0.0, -1.0]


def test_a_face_that_touches_has_no_room_and_a_free_one_says_so():
    machine = _assembly(_placed("foot", _FOOT), _placed("plate", *_PLATE))
    assert room.in_front(machine, [0], 3)["distance"] == pytest.approx(0.0)
    free = room.in_front(machine, [0], 2)
    assert free["distance"] is None and "No other part" in free["note"]


def test_the_nearest_of_two_parts_and_a_turned_one():
    # Turned by 90 degrees about X: the part's own y is up (z) in the assembly.
    turned = [1.0, 0, 0, 0, 0, 0.0, 1.0, 0, 0, -1.0, 0.0, 0, 0.0, 0.02, 0.13, 1.0]
    machine = _assembly(
        _placed("foot", _FOOT),
        _placed("far", ((0.0, 0.0, 0.2), (0.05, 0.01, 0.3))),
        _placed("turned", ((0.0, 0.0, 0.0), (0.05, 0.03, 0.03)), matrix=turned),
    )
    found = room.in_front(machine, [0], 2)
    assert found["part_b"]["name"] == "turned"
    assert found["distance"] == pytest.approx(0.03)


def test_a_part_that_the_face_is_already_in_is_named(monkeypatch):
    # In the first chats the bracket was 5 mm in the motor, and the reply gave 7.7 mm to a washer.
    monkeypatch.setattr(room.gaps, "_clashes", lambda _, one, other: other[0].name == "motor")
    machine = _assembly(
        _placed("foot", _FOOT),
        _placed("motor", ((0.0, 0.0, 0.095), (0.05, 0.05, 0.3))),
        _placed("washer", ((0.0, 0.0, 0.1077), (0.05, 0.01, 0.11))),
    )
    found = room.in_front(machine, [0], 2)
    assert found["part_b"]["name"] == "washer" and "no room" in found["overlaps_note"]
    assert found["overlaps"] == [{"name": "motor", "path": [1]}]


def test_a_slanted_side_counts_where_it_is_in_front_of_the_face_only():
    face = [[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]]
    slope = [(-1.0, 0.0, 0.0), (1.0, 0.0, 2.0), (-1.0, 4.0, 0.0)]  # height = x + 1
    assert room._ahead(face, [slope]) == pytest.approx(1.0)
    assert room._ahead(face, [[(p[0] + 3, p[1], p[2]) for p in slope]]) is None


def test_measure_gap_asks_for_the_room_when_path_b_is_left_out(monkeypatch):
    machine = _assembly(_placed("foot", _FOOT), _placed("plate", *_PLATE))
    assert measuring.between(machine, [0], None, 1)["distance"] == pytest.approx(0.00635)
    with pytest.raises(ValueError, match="path_a and path_b"):
        measuring.between(machine, [0], None)
    with pytest.raises(ValueError, match="flat face"):
        room.in_front(machine, [0], 99)
    with pytest.raises(ValueError, match="No other part"):
        measuring._value(machine, "gap", [0], None, 2)


def test_parts_that_only_share_an_edge_are_not_in_front_of_each_other():
    face = [[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]]
    less = 1.0 - 1e-11  # rounding: a sliver of 0.00001 mm2 in common
    beside = [(less, 0.0, 0.5), (1.0, 1.0, 0.5), (0.0, less, 0.5)]
    assert room._ahead(face, [beside]) is None
