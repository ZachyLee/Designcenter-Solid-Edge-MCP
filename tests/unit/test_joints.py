"""How screws sit in their holes, on bolts and plates with real triangles. Sizes in metres."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from solidedge_mcp.backends import joints, screws
from solidedge_mcp.managers import assembly_manager
from solidedge_mcp.tools import assembly

from .test_room import _List
from .test_screws import _BOLT, _HEX, _SHANK, _UP, _Placed, _prism, _solid


def _outward(solid):
    """The same solid with every triangle turned as Solid Edge turns it: out of a convex piece."""
    points, ids = solid
    middle = [(min(points[k::3]) + max(points[k::3])) / 2 for k in range(3)]
    turned = []
    for at in range(0, len(points), 9):
        a, b, c = (points[at + n : at + n + 3] for n in (0, 3, 6))
        n = screws._normal(a, b, c)
        out = sum(n[k] * (a[k] - middle[k]) for k in range(3)) > 0
        turned += [*a, *b, *c] if out else [*a, *c, *b]
    return turned, ids


def _ring(radius, low, high, inner=None, sides=4, at=0.0):
    """A block (or, with ``sides``, a prism) with a round hole; ``inner``: its (radius, low)."""
    points, ids = _outward(_prism(sides, radius, low, high, 1))
    if inner:
        wide, bottom = inner
        bore, faces = _outward(_prism(48, wide, bottom, high, 50, one_face=True))
        kept = [n for n in range(len(ids)) if ids[n] < 90]  # without its ends
        points = [v for n in kept for v in points[9 * n : 9 * n + 9]]
        ids = [ids[n] for n in kept]
        for n, face in enumerate(faces):
            a, b, c = (bore[9 * n + k : 9 * n + k + 3] for k in (0, 3, 6))
            if face < 90:
                points += [*a, *c, *b]  # the wall of a hole looks at its axis
                ids.append(face)
            elif face == 90 and bottom > low:  # the bottom of a blind hole
                points += [*a, *c, *b]
                ids.append(face)
        ends = [high] if bottom > low else [low, high]
        for z in ends:  # a flat ring, 48 pieces around
            for n in range(48):
                t = [2 * math.pi * k / 48 for k in (n, n + 1)]
                inside = [(wide * math.cos(a), wide * math.sin(a), z) for a in t]
                outside = [(*_edge(a, sides, radius), z) for a in t]
                for tri in (
                    (inside[0], outside[0], outside[1]),
                    (inside[0], outside[1], inside[1]),
                ):
                    up = tri if z == high else tri[::-1]
                    points += [float(v) for p in up for v in p]
                    ids.append(91)
        if bottom > low:
            floor, whole = _outward(_prism(sides, radius, low, high, 1))
            for n, face in enumerate(whole):
                if face == 90:
                    points += floor[9 * n : 9 * n + 9]
                    ids.append(92)
    return [v + (at if k % 3 == 0 else 0.0) for k, v in enumerate(points)], ids


def _edge(turn, sides, radius):
    """Where the edge of a prism lies in one direction."""
    piece = 2 * math.pi / sides
    beside = (turn % piece) - piece / 2
    reach = radius * math.cos(piece / 2) / math.cos(beside)
    return reach * math.cos(turn), reach * math.sin(turn)


_TOP = _ring(0.05, -0.01, 0.0, (0.0055, -0.01))


@pytest.fixture
def measure(monkeypatch):
    """Measure the joints of a machine of these (name, solid, place) and a 40 mm M10 bolt."""
    monkeypatch.setattr(screws, "body_facets", lambda body, _: body.solid)

    def run(*parts, bolt=_BOLT, bolts=((0.0, 0.0, 0.0),), **which):
        placed = [_Placed(f"bolt.par:{n + 1}", bolt, at) for n, at in enumerate(bolts)]
        placed += [_Placed(name, solid, *at) for name, solid, *at in parts]
        doc = SimpleNamespace(FullName="machine.asm", Type=3, Occurrences=_List(placed))
        monkeypatch.setattr(
            assembly_manager, "doc_manager", SimpleNamespace(get_active_document=lambda: doc)
        )
        return assembly.query_component("bolted_joints", **which)

    return run


def _one(reply):
    assert reply["screws_measured"] == 1, reply
    return reply["groups"][0]


def test_a_screw_in_a_blind_hole(measure):
    base = _ring(0.05, -0.05, -0.01, (0.005, -0.045))
    found = _one(measure(("top.par:1", _TOP), ("base.par:1", base)))
    assert found["shank_diameter_mm"] == 10
    assert found["length_under_head_mm"] == 40
    assert found["passes_through"] == ["top.par:1 (hole 11 mm)", "base.par:1 (hole 10 mm)"]
    assert found["last_part"] == {
        "name": "base.par:1",
        "path": [2],
        "hole_diameter_mm": 10,
        "hole": "blind",
        "off_centre_mm": 0,
        "depth_in_hole_mm": 30,
        "depth_per_diameter": 3,
    }
    assert found["tip"] == "5 mm short of the hole bottom"
    assert "nut" not in found and "not_known" not in found


def test_a_tip_past_the_bottom_can_not_be_read_as_room(measure):
    base = _ring(0.05, -0.05, -0.01, (0.005, -0.037))
    found = _one(measure(("top.par:1", _TOP), ("base.par:1", base)))
    assert found["tip"] == "3 mm PAST the hole bottom: it runs into the part"
    assert found["last_part"]["depth_in_hole_mm"] == 27


def test_a_hole_beside_the_screw_and_no_hole_at_all(measure):
    beside = _ring(0.05, -0.05, -0.01, (0.005, -0.045), at=0.003)
    found = _one(measure(("top.par:1", _TOP), ("base.par:1", beside)))
    assert found["last_part"]["off_centre_mm"] == 3
    assert found["passes_through"][1] == "base.par:1 (hole 10 mm, 3 mm off centre)"

    found = _one(measure(("top.par:1", _TOP), ("base.par:1", _ring(0.05, -0.05, -0.01))))
    assert found["passes_through"][1] == "base.par:1 (NO hole)"
    assert found["last_part"]["depth_in_solid_mm"] == 30
    assert found["tip"] == "in solid material, 30 mm deep: there is no hole"


def test_a_through_bolt_with_its_nut_and_the_room_behind(measure):
    nut = _ring(0.00924, -0.03, -0.022, (0.005, -0.03), sides=6)
    wall = _ring(0.05, -0.06, -0.05)
    plate = _ring(0.05, -0.022, -0.01, (0.0055, -0.022))
    parts = ("top.par:1", _TOP), ("plate.par:1", plate), ("wall.par:1", wall)
    found = _one(measure(*parts, ("nut.par:1", nut)))
    assert found["nut"] == "nut.par:1"
    assert found["tip"] == "10 mm past the nut"
    assert found["last_part"]["depth_in_hole_mm"] == 8
    assert found["free_past_last_part"] == "20 mm to wall.par:1"

    found = _one(measure(*parts))
    assert found["nut"] == "none found"
    assert found["tip"] == "18 mm past the far side of the last part"
    # A high round ring is no nut: nothing on it takes a key.
    ring = _ring(0.00924, -0.03, -0.022, (0.005, -0.03), sides=24)
    ring = ring[0], [1 if face < 50 else face for face in ring[1]]
    assert _one(measure(*parts, ("ring.par:1", ring)))["nut"] == "none found"


def test_the_way_out_in_front_of_the_head(measure):
    """The head of this bolt is 6 mm high, its shank 40 mm long."""
    base = _ring(0.05, -0.05, -0.01, (0.005, -0.045))
    parts = ("top.par:1", _TOP), ("base.par:1", base)
    found = _one(measure(*parts))
    assert found["free_in_front_of_head"] == "nothing within 75 mm"
    assert found["screw_needs_to_come_out_mm"] == 40
    assert "nut_needs_to_come_off_mm" not in found

    wall = _ring(0.05, 0.031, 0.04)
    assert _one(measure(*parts, ("wall.par:1", wall)))["free_in_front_of_head"] == (
        "25 mm to wall.par:1"
    )
    # A hole in that wall that the head goes through, and one that it does not.
    for wide, said in ((0.012, "nothing within 75 mm"), (0.008, "25 mm to wall.par:1")):
        wall = _ring(0.05, 0.031, 0.04, (wide, 0.031))
        found = _one(measure(*parts, ("wall.par:1", wall)))
        assert found["free_in_front_of_head"] == said


def test_a_head_in_a_recess_has_to_come_out_of_that_too(measure):
    recess = _ring(0.05, 0.0, 0.01, (0.012, 0.0))
    top = _solid(_TOP, (recess[0], [face + 200 for face in recess[1]]))
    base = _ring(0.05, -0.05, -0.01, (0.005, -0.045))
    found = _one(measure(("top.par:1", top), ("base.par:1", base)))
    assert found["screw_needs_to_come_out_mm"] == 50


def test_a_screw_longer_than_a_key_is_followed_all_the_way_out(measure):
    bolt = _solid(_HEX, _prism(24, 0.005, -0.2, 0.0, 20, one_face=True))
    assert _one(measure(("top.par:1", _TOP), bolt=bolt))["free_in_front_of_head"] == (
        "nothing within 200 mm"
    )
    wall = ("wall.par:1", _ring(0.05, 0.196, 0.2))
    for which in ({}, {"component_index": 0}):
        found = _one(measure(("top.par:1", _TOP), wall, bolt=bolt, **which))
        assert found["free_in_front_of_head"] == "190 mm to wall.par:1"
        assert found["screw_needs_to_come_out_mm"] == 200


def test_the_way_of_a_nut_is_as_wide_as_the_nut(measure):
    plate = _ring(0.05, -0.022, -0.01, (0.0055, -0.022))
    nut = _ring(0.013, -0.03, -0.022, (0.005, -0.03), sides=6)
    # Its corner is 10.5 mm from the axis: beside the head, and in the way of this nut.
    post = _ring(0.01, -0.06, -0.04, at=0.0205)
    parts = ("top.par:1", _TOP), ("plate.par:1", plate), ("post.par:1", post)
    found = _one(measure(*parts, ("nut.par:1", nut)))
    assert found["free_past_last_part"] == "10 mm to post.par:1"
    # From where it sits to past the tip: 8 mm of its own height and 10 mm of thread.
    assert found["nut_needs_to_come_off_mm"] == 18


def test_the_least_room_of_a_group_is_told_and_where(measure):
    places = [(0.2 * n, 0.0, 0.0) for n in range(3)]
    parts = [(f"top.par:{n + 1}", _TOP, at) for n, at in enumerate(places)]
    wall = _ring(0.05, 0.031, 0.04)
    found = measure(*parts, ("wall.par:1", wall, places[1]), bolts=places)["groups"]
    assert [each["count"] for each in found] == [3]
    assert found[0]["free_in_front_of_head"] == "25 mm to wall.par:1 (the least, at [1])"


def test_the_wall_beside_the_head_is_never_the_surface_under_it(measure):
    base = _ring(0.05, -0.05, -0.01, (0.005, -0.045))
    parts = ("top.par:1", _TOP), ("base.par:1", base)
    assert _one(measure(*parts))["wall_beside_head"] == "nothing within 75 mm"
    # A square block with its corner towards the head, from 30 - 10 mm on.
    post = _ring(0.01, 0.0, 0.02, at=0.03)
    found = _one(measure(*parts, ("post.par:1", post)))
    assert found["wall_beside_head"] == "10.76 mm to post.par:1"
    # The same block above the head: not beside it.
    above = _one(measure(*parts, ("post.par:1", post, (0.0, 0.0, 0.006))))
    assert above["wall_beside_head"] == "nothing within 75 mm"


def test_a_washer_wider_than_the_head_has_its_own_wall(measure):
    washer = _ring(0.012, -0.002, 0.0, (0.0055, -0.002), sides=24)
    base = _ring(0.05, -0.05, -0.002, (0.005, -0.045))
    post = _ring(0.01, -0.002, 0.02, at=0.03)
    found = _one(measure(("w.par:1", washer), ("base.par:1", base), ("post.par:1", post)))
    assert found["wall_beside_washer"] == "8 mm to post.par:1"


def test_a_countersunk_screw_says_what_is_not_known(measure):
    def cone(top, bottom, height):
        ring = _prism(24, 1.0, 0.0, height, 1, one_face=True)
        points = [
            v * (1 if k % 3 == 2 else (top if ring[0][k - k % 3 + 2] > 0 else bottom))
            for k, v in enumerate(ring[0])
        ]
        return points, ring[1]

    socket = _prism(6, 0.003, 0.002, 0.005, 40, inside=True)
    bolt = _solid(cone(0.01, 0.005, 0.005), _SHANK, socket)
    base = _ring(0.05, -0.05, 0.0, (0.005, -0.045))
    found = _one(measure(("base.par:1", base), bolt=bolt))
    assert "countersunk" in found["not_known"][0]
    assert "40 mm long" in found["not_known"][0]
    assert "length_under_head_mm" not in found and "wall_beside_head" not in found
    assert found["tip"] == "5 mm short of the hole bottom"
    assert found["screw_needs_to_come_out_mm"] == 45


def test_a_slot_is_not_measured_as_a_round_hole(measure):
    quarter = math.sqrt(0.5)

    def turn(solid):
        points = solid[0]
        return [
            v
            for at in range(0, len(points), 3)
            for v in (
                quarter * (points[at] - points[at + 1]),
                quarter * (points[at] + points[at + 1]),
                points[at + 2],
            )
        ], solid[1]

    # Two blocks of one part, 5.1 mm to each side of the screw.
    flat = [turn(_ring(0.05, -0.05, -0.01)) for _ in range(2)]
    reach = 0.05 * quarter + 0.0051
    for solid, side in zip(flat, (-1, 1), strict=True):
        for at in range(0, len(solid[0]), 3):
            solid[0][at] += side * reach
    found = _one(measure(("top.par:1", _TOP), ("slot.par:1", _solid(*flat))))
    assert found["passes_through"][1] == "slot.par:1 (a slot or other opening, not round)"
    assert found["tip"] == "not known: the opening is not round"


def test_equal_screws_stand_in_one_group_and_the_odd_one_first(measure):
    base = _ring(0.05, -0.05, -0.01, (0.005, -0.045))
    places = [(0.2 * n, 0.0, 0.0) for n in range(3)]
    parts = [(f"top.par:{n + 1}", _TOP, at) for n, at in enumerate(places)]
    parts += [(f"base.par:{n + 1}", base, at) for n, at in enumerate(places)]
    bolts = (*places[:2], (0.4, 0.0, 0.004))
    reply = measure(*parts, bolts=bolts)
    assert [(each["count"], each["paths"]) for each in reply["groups"]] == [
        (1, [[2]]),
        (2, [[0], [1]]),
    ]
    assert reply["groups"][0]["tip"] == "9 mm short of the hole bottom"
    assert reply["groups"][1]["last_part"]["name"] == "base.par"
    # Without the number of the copy, and with the whole text.
    assert reply["groups"][1]["passes_through"][0] == "top.par (hole 11 mm)"
    solid = [(f"base.par:{n + 1}", _ring(0.05, -0.05, -0.01), at) for n, at in enumerate(places)]
    twins = measure(*solid, bolts=places)["groups"][0]
    assert (twins["count"], twins["tip"]) == (
        3,
        "in solid material, 30 mm deep: there is no hole",
    )
    assert measure(*parts, bolts=bolts, component_index=2)["groups"] == reply["groups"][:1]


def test_what_was_not_measured_is_said(measure, monkeypatch):
    reply = measure(("top.par:1", _TOP), ("lost.par:1", _ring(0.05, -0.05, -0.01)))
    assert "not_checked" not in reply
    assert "Threads are not in the model" in reply["measured_with"]

    solids = screws._Assembly.solid

    def solid(self, part):
        if part.name == "lost.par:1":
            self.unread[part.name] = None
            return [], None, []
        return solids(self, part)

    monkeypatch.setattr(screws._Assembly, "solid", solid)
    reply = measure(("top.par:1", _TOP), ("lost.par:1", _ring(0.05, -0.05, -0.01)))
    assert reply["not_checked"] == "could not be read: lost.par:1"
    assert _one(reply)["not_known"] == ["lost.par:1 could not be read, and it is at this screw"]

    assert "shape of a screw" in measure(("top.par:1", _TOP), path=[1])["not_checked"]


def test_screws_after_the_time_limit_are_named(measure, monkeypatch):
    now = iter([0.0, 0.0, *[1.0] * 3, *[99.0] * 99])
    monkeypatch.setattr(joints, "time", SimpleNamespace(monotonic=lambda: next(now)))
    monkeypatch.setattr(screws, "time", SimpleNamespace(monotonic=lambda: 0.0))
    monkeypatch.setattr(joints, "MAX_SECONDS", 40.0)
    reply = measure(("top.par:1", _TOP), bolts=[(0.2 * n, 0.0, 0.0) for n in range(6)])
    assert reply["screws_measured"] == 4
    assert "3 small parts were not looked at" in reply["not_checked"]
    assert "bolt.par" in reply["not_checked"]


def test_the_flat_of_a_washer_face_counts_as_under_the_head():
    """A hexagon head whose corners end 0.5 mm above the flat it rests on."""
    face = _prism(24, 0.0066, 0.0, 0.0005, 60, one_face=True)
    head = _prism(6, 0.00924, 0.0005, 0.0065, 1)
    found = screws.head_of(*_solid(head, face, _SHANK), *_UP)
    assert found.length == pytest.approx(0.04)
    assert not found.sunk


def test_half_a_round_wall_is_the_end_of_a_slot_and_no_hole():
    points, ids = _ring(0.05, -0.05, 0.0, (0.0055, -0.05))
    wall = [
        (face, [tuple(points[9 * n + k : 9 * n + k + 3]) for k in (0, 3, 6)])
        for n, face in enumerate(ids)
        if face == 50
    ]
    assert [each.radius for each in joints._stretches(wall)] == [pytest.approx(0.0055)]
    assert joints._stretches([(f, t) for f, t in wall if max(p[0] for p in t) < 1e-9]) == []
