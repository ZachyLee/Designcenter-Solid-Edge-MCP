"""The sketch of a finished feature, changed in place, with a made-up Solid Edge."""

import math

import pytest

from solidedge_mcp.backends import sketch_edits
from solidedge_mcp.backends.constants import FeatureStatusConstants as Status
from solidedge_mcp.tools._units import to_metres


@pytest.fixture(autouse=True)
def no_pywin32(monkeypatch):
    monkeypatch.setattr(sketch_edits, "late_bound", lambda item: item)


class Items:
    def __init__(self, *items):
        self.items = list(items)

    @property
    def Count(self):
        return len(self.items)

    def Item(self, i):
        return self.items[i - 1]


class Line:
    stuck = False

    def __init__(self, a, b):
        self.a, self.b = a, b

    def GetStartPoint(self):
        return self.a

    def GetEndPoint(self):
        return self.b

    def SetStartPoint(self, x, y):
        if not self.stuck:
            self.a = (x, y)

    def SetEndPoint(self, x, y):
        self.b = (x, y)


class Circle:
    def __init__(self, c, r):
        self.c, self.Radius = c, r

    def GetCenterPoint(self):
        return self.c

    def SetCenterPoint(self, x, y):
        self.c = (x, y)


class Arc(Circle):
    """Like Solid Edge 2027: a new end point only slides along the circle there is."""

    def __init__(self, a, b, c):
        super().__init__(c, math.dist(a, c))
        self.angles = [math.atan2(p[1] - c[1], p[0] - c[0]) for p in (a, b)]

    def _get(self, i):
        t = self.angles[i]
        return (self.c[0] + self.Radius * math.cos(t), self.c[1] + self.Radius * math.sin(t))

    def _set(self, i, x, y):
        self.angles[i] = math.atan2(y - self.c[1], x - self.c[0])

    def GetStartPoint(self):
        return self._get(0)

    def GetEndPoint(self):
        return self._get(1)

    def SetStartPoint(self, x, y):
        self._set(0, x, y)

    def SetEndPoint(self, x, y):
        self._set(1, x, y)


class Profile:
    def __init__(self, lines=(), circles=(), arcs=()):
        self.Lines2d, self.Circles2d, self.Arcs2d = Items(*lines), Items(*circles), Items(*arcs)
        self.flags = []

    def End(self, flag):
        self.flags.append(flag)
        return 0


class Feature:
    Name, Type = "Block", 0
    Status = (Status.igFeatureOK, None)

    def __init__(self, *profiles):
        self.profiles = profiles

    def GetProfiles(self):
        return (len(self.profiles), self.profiles)


class Doc:
    """Builds as long as ``good`` says so."""

    def __init__(self, feature, good=lambda: True):
        self.DesignEdgebarFeatures, self.feature, self.good = Items(feature), feature, good

    def Recompute(self):
        ok = self.good()
        self.feature.Status = (Status.igFeatureOK if ok else Status.igFeatureFailed, None)


def box():
    p = [(0.0, 0.0), (0.1, 0.0), (0.1, 0.05), (0.0, 0.05)]
    return Profile([Line(p[i], p[(i + 1) % 4]) for i in range(4)])


WIDER = [{"at": [0.1, 0.0], "to": [0.12, 0.0]}, {"at": [0.1, 0.05], "to": [0.12, 0.05]}]


def test_a_side_moves_and_the_corners_stay_together():
    profile = box()
    feature = Feature(profile)
    result = sketch_edits.change(Doc(feature), feature, WIDER)
    assert result["status"] == "changed"
    assert [x["end"] for x in result["sketch"]] == [[0.12, 0.0], [0.12, 0.05], [0, 0.05], [0, 0]]
    assert profile.flags == [1]  # closed


def test_what_does_not_build_is_put_back():
    profile = box()
    feature = Feature(profile)
    doc = Doc(feature, lambda: profile.Lines2d.Item(1).b[0] < 0.11)
    before = sketch_edits.read(feature)
    result = sketch_edits.change(doc, feature, WIDER)
    assert "no longer build: Block" in result["error"]
    assert "old sketch is back" in result["error"]
    assert sketch_edits.read(feature) == before


def test_a_held_line_is_told_and_put_back():
    profile = box()
    profile.Lines2d.Item(2).stuck = True
    feature = Feature(profile)
    before = sketch_edits.read(feature)
    result = sketch_edits.change(Doc(feature), feature, WIDER)
    assert "did not take its new place" in result["error"]
    assert sketch_edits.read(feature) == before


def test_an_arc_follows_and_stays_smooth_where_it_did_not_move():
    """The base of the faucet of 1 January 2027: 50 to 54 across, smooth into the post."""
    arc = Arc((0.025, 0.004), (0.021, 0.03), (0.1075, 0.03))  # radius 86.5 by both ends
    post = Line((0.021, 0.03), (0.021, 0.157))
    rim = Line((0.025, 0.0), (0.025, 0.004))
    feature = Feature(Profile([rim, post], arcs=[arc]))
    result = sketch_edits.change(
        Doc(feature),
        feature,
        [{"at": [0.025, y], "to": [0.027, y]} for y in (0.0, 0.004)],
    )
    assert result["status"] == "changed"
    assert arc.GetStartPoint() == pytest.approx((0.027, 0.004))
    assert arc.GetEndPoint() == pytest.approx((0.021, 0.03))
    assert arc.c[1] == pytest.approx(0.03)  # still square on the post
    assert arc.Radius == pytest.approx(0.0593333)


def test_a_rounded_corner_moves_along():
    arc = Arc((0.1, 0.04), (0.09, 0.05), (0.09, 0.04))
    feature = Feature(Profile(arcs=[arc]))
    sides = [{"at": [0.1, 0.04], "to": [0.12, 0.04]}, {"at": [0.09, 0.05], "to": [0.11, 0.05]}]
    sketch_edits.change(Doc(feature), feature, sides)
    assert arc.c == pytest.approx((0.11, 0.04))
    assert arc.Radius == pytest.approx(0.01)


def test_circles_round_one_centre_need_the_old_radius():
    ring = Feature(Profile(circles=[Circle((0.0, 0.0), 0.02), Circle((0.0, 0.0), 0.03)]))
    change = {"at": [0, 0], "radius": 0.04}
    assert "old_radius" in sketch_edits.change(Doc(ring), ring, [change])["error"]
    result = sketch_edits.change(Doc(ring), ring, [{**change, "old_radius": 0.03}])
    assert [x["radius"] for x in result["sketch"]] == [0.02, 0.04]


@pytest.mark.parametrize(
    "change", [{"at": [0.5, 0.5], "to": [0, 0]}, {"at": [0, 0]}, {"to": [0, 0]}, {"at": 1, "to": 2}]
)
def test_a_wrong_change_changes_nothing(change):
    profile = box()
    feature = Feature(profile)
    assert "error" in sketch_edits.change(Doc(feature), feature, [WIDER[0], change])
    assert profile.flags == []


def test_no_sketch():
    class Imported:
        Name = "Body"

    assert "no sketch" in sketch_edits.change(None, Imported(), WIDER)["error"]


def test_changes_arrive_in_metres():
    assert to_metres([{"at": [100, 0], "radius": 5}]) == [{"at": [0.1, 0.0], "radius": 0.005}]
