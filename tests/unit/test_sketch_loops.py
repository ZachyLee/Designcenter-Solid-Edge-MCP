"""One profile for each closed outline of a sketch, as an extrude or a cut needs it."""

import math
from types import SimpleNamespace

from solidedge_mcp.backends.sketch_loops import profile_per_loop


class Kind:
    def __init__(self):
        self.items = []

    @property
    def Count(self):
        return len(self.items)

    def Item(self, i):
        return self.items[i - 1]

    def _add(self, **members):
        item = SimpleNamespace(**members)
        item.Delete = lambda: self.items.remove(item)
        self.items.append(item)

    def AddBy2Points(self, a, b, c, d):
        self._add(GetStartPoint=lambda: (a, b), GetEndPoint=lambda: (c, d))

    def AddByCenterRadius(self, x, y, r):
        self._add(GetCenterPoint=lambda: (x, y), Radius=r)

    def AddByStartAlongEnd(self, a, b, m, n, c, d):
        self._add(GetStartPoint=lambda: (a, b), GetEndPoint=lambda: (c, d), on=(m, n))


class Profile:
    def __init__(self, *_):
        self.Plane = "plane"
        self.ended = []
        for kind in (
            "Lines2d",
            "Arcs2d",
            "Circles2d",
            "Ellipses2d",
            "BSplineCurves2d",
            "Dimensions",
        ):
            setattr(self, kind, Kind())

    def End(self, flags):
        self.ended.append(flags)

    def box(self, x, y, size=1.0):
        p = [(x, y), (x + size, y), (x + size, y + size), (x, y + size)]
        for a, b in zip(p, [*p[1:], p[0]], strict=True):
            self.Lines2d.AddBy2Points(*a, *b)
        return self


SKETCH = SimpleNamespace(Profiles=SimpleNamespace(Add=Profile))


def test_two_boxes_get_a_profile_each():
    first = Profile().box(0, 0).box(5, 0)
    profiles = profile_per_loop(SKETCH, first)
    assert profiles[0] is first
    assert [p.Lines2d.Count for p in profiles] == [4, 4]
    assert all(p.ended == [1] for p in profiles)


def test_a_sketch_that_was_split_before_is_used_whole():
    first, second = Profile().box(0, 0), Profile().box(5, 0)
    both = [first, second]
    split = SimpleNamespace(Profiles=SimpleNamespace(Count=2, Item=lambda i: both[i - 1]))
    assert profile_per_loop(split, first) == (first, second)


def test_a_circle_in_a_box_moves_out():
    first = Profile().box(0, 0)
    first.Circles2d.AddByCenterRadius(0.5, 0.5, 0.1)
    profiles = profile_per_loop(SKETCH, first)
    assert [(p.Lines2d.Count, p.Circles2d.Count) for p in profiles] == [(4, 0), (0, 1)]


def test_a_loop_with_arcs_is_redrawn_in_walking_order():
    drawn = []

    class Watched(Profile):
        def __init__(self, *_):
            super().__init__()
            for kind in (self.Lines2d, self.Arcs2d):
                add = kind._add
                kind._add = lambda add=add, **m: (
                    drawn.append((m["GetStartPoint"](), m["GetEndPoint"]())),
                    add(**m),
                )

    first = Profile().box(5, 5)
    first.Lines2d.AddBy2Points(0, 0, 2, 0)
    first.Lines2d.AddBy2Points(2, 1, 0, 1)
    for start, end, centre, turn in (((2, 0), (2, 1), (2, 0.5), 1), ((0, 1), (0, 0), (0, 0.5), 1)):
        first.Arcs2d._add(
            GetStartPoint=lambda s=start: s,
            GetEndPoint=lambda e=end: e,
            GetCenterPoint=lambda c=centre: c,
            Radius=0.5,
            SweepAngle=turn * math.pi,
        )
    sketch = SimpleNamespace(Profiles=SimpleNamespace(Add=Watched))
    _, slot = profile_per_loop(sketch, first)
    assert (slot.Lines2d.Count, slot.Arcs2d.Count) == (2, 2)
    assert [round(v, 6) for v in slot.Arcs2d.Item(1).on] == [2.5, 0.5]
    assert all(a[1] == b[0] for a, b in zip(drawn, [*drawn[1:], drawn[0]], strict=True))


def test_left_alone():
    one = Profile().box(0, 0)
    assert profile_per_loop(SKETCH, one) == (one,)
    assert one.ended == []
    circles = Profile()
    circles.Circles2d.AddByCenterRadius(0, 0, 1)
    circles.Circles2d.AddByCenterRadius(5, 0, 1)
    assert profile_per_loop(SKETCH, circles) == (circles,)
    driven = Profile().box(0, 0).box(5, 0)
    driven.Dimensions._add()
    assert profile_per_loop(SKETCH, driven) == (driven,)
    open_one = Profile().box(0, 0).box(5, 0)
    open_one.Lines2d.items.pop()
    assert profile_per_loop(SKETCH, open_one) == (open_one,)
    assert open_one.Lines2d.Count == 7
