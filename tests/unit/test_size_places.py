"""Where a size stands on a sheet. The fakes behave as Solid Edge 2026 did."""

import math

import pytest

from solidedge_mcp.backends.constants import DocumentTypeConstants
from solidedge_mcp.backends.export import ExportManager
from solidedge_mcp.backends.export import _size_places as places

HIGH = 0.0035


class Items:
    def __init__(self, *items):
        self.items = list(items)

    @property
    def Count(self):
        return len(self.items)

    def Item(self, index):
        return self.items[index - 1]


class Straight:
    def __init__(self, start, end):
        self.GetStartPoint, self.GetEndPoint = lambda: start, lambda: end


class Shown:
    """GetDisplayData: lines, and texts from their upper left corner."""

    def __init__(self, lines, words, middle, along):
        self.lines, self.words, self.along = lines, words, along
        wide = 0.48 * HIGH * len(words)
        (x, y), (u, v) = middle, along
        self.start = (x - u * wide / 2 - v * HIGH / 2, y - v * wide / 2 + u * HIGH / 2)

    def GetTextCountEx(self):
        return 1

    def GetTextAtIndexEx(self, _index):
        return (self.words, *self.start, 0.0, *self.along, 0.0, 0.0, 0.0, 1.0)

    def GetLineCount(self):
        return len(self.lines)

    def GetLineAtIndex(self, index):
        (a, b), (c, d) = self.lines[index]
        return a, b, 0.0, c, d, 0.0


class Linear:
    """A horizontal size; ``plus`` is the way Solid Edge counts TrackDistance, which differs."""

    DimensionType = 1
    BreakPosition, BreakDistance, TrackDistance = 2, 0.5, 0.0

    def __init__(self, x1, x2, y, words="117,48", plus=1, home=None):
        self.x1, self.x2, self.y, self.words, self.plus = x1, x2, y, words, plus
        self.home = home

    def GetDisplayData(self):
        line = self.y + self.plus * self.TrackDistance
        half = 0.24 * HIGH * len(self.words)
        x = {
            1: self.x2 + self.BreakDistance + half,
            2: self.x1 + self.BreakDistance * (self.x2 - self.x1),
            3: self.x1 - self.BreakDistance - half,
        }[self.BreakPosition]
        lines = [((self.x1, line), (self.x2, line))]
        if self.TrackDistance:
            lines += [((at, self.y), (at, line)) for at in (self.x1, self.x2)]
        return Shown(lines, self.words, (x, line + 0.0026), (1.0, 0.0))

    def Delete(self):
        self.home.items.remove(self)


class Radius:
    """A radius round 0.2, 0.2. Of a circle TrackDistance is the angle of the arrow; of an arc it
    is the share of the way from its one end to the other, and the sign does not count."""

    DimensionType = 2
    BreakPosition, BreakDistance, TrackDistance = 2, 0.5, 0.5

    def __init__(self, long, start=0.0, sweep=None):
        self.long, self.start, self.sweep = long, math.radians(start), sweep

    def arrow(self):
        if self.sweep is None:
            return self.TrackDistance
        return self.start + abs(self.TrackDistance) * math.radians(self.sweep)

    def GetDisplayData(self):
        a, r, half = self.arrow(), self.long, 0.24 * HIGH * 4
        past = self.BreakDistance + half
        text = {1: r + past, 2: self.BreakDistance * r, 3: -past}[self.BreakPosition]
        ends = {1: (0, r + past + half), 2: (0, r), 3: (-past - half, r)}[self.BreakPosition]
        u, v = math.cos(a), math.sin(a)
        if u < 0:  # a text is never upside down
            u, v = -u, -v
        x, y = 0.2 + text * math.cos(a), 0.2 + text * math.sin(a)
        line = tuple((0.2 + d * math.cos(a), 0.2 + d * math.sin(a)) for d in ends)
        return Shown([line], "R 24", (x - 0.0026 * v, y + 0.0026 * u), (u, v))


class Angle:
    """Between a line to the right and one that falls 33 degrees; 213 as Solid Edge first shows."""

    DimensionType = 3
    TrackDistance = 0.035
    _shown = (213.19, 180.0)

    @property
    def Value(self):
        return math.radians(self._shown[0])

    def SetQuadrant(self, quadrant):
        self._shown = [(146.81, 70), (33.19, 164), (146.81, 250), (33.19, -16)][quadrant]
        self.TrackDistance = 0.02

    def GetDisplayData(self):
        a, r = math.radians(self._shown[1]), self.TrackDistance
        shown = Shown([], "33", (r * math.cos(a), r * math.sin(a)), (1.0, 0.0))
        arc = [v for k in (-0.1, 0, 0.1) for v in (r * math.cos(a + k), r * math.sin(a + k), 0.0)]
        shown.GetArcAtIndex = lambda _index: tuple(arc)
        return shown


class Setup:
    SheetWidth, SheetHeight = 0.594, 0.42


class View:
    """A plate of 100 x 60 mm with its corner at 100, 100. Its lines are on the sheet already."""

    IsBroken = False

    def __init__(self):
        corners = [(0.1, 0.1), (0.2, 0.1), (0.2, 0.16), (0.1, 0.16)]
        self.DVLines2d = Items(
            *(Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1], strict=True))
        )

    def Range(self):
        m = 0.00635
        return 0.1 - m, 0.1 - m, 0.2 + m, 0.16 + m

    def ViewToSheet(self, x, y):
        return x, y, 0.0


class Edge:
    def __init__(self, a, b):
        self.a, self.b = a, b

    def GetStartPoint(self):
        return self.a

    def GetEndPoint(self):
        return self.b


class Sheet:
    def __init__(self, *sizes):
        self.SheetSetup = Setup()
        self.DrawingViews = Items(View())
        self.Dimensions = Items(*sizes)
        self.TextBoxes, self.Balloons = Items(), Items()
        for each in sizes:
            each.home = self.Dimensions


@pytest.fixture
def manager():
    class Doc:
        Type = DocumentTypeConstants.igDraftDocument
        ActiveSheet = None

    class Documents:
        def get_active_document(self):
            return Doc

    def make(sheet):
        Doc.ActiveSheet = sheet
        return ExportManager(Documents())

    return make


def stands(size):
    text, _ = places.read(size)
    return text.middle


@pytest.mark.parametrize("plus", [1, -1])
@pytest.mark.parametrize("at", [(0.15, 0.08), (0.12, 0.17), (0.23, 0.09), (0.06, 0.09)])
def test_the_text_of_a_size_goes_where_it_is_asked(plus, at):
    size = Linear(0.1, 0.2, 0.1, plus=plus)
    assert places.put(size, at) is None
    assert stands(size) == pytest.approx(at, abs=0.001)


@pytest.mark.parametrize("sweep", [-60.86, 60.86])
@pytest.mark.parametrize("way", [-25, 0, 20, 160, 200])
@pytest.mark.parametrize("out", [0.03, 0.07])
def test_the_arrow_of_a_radius_stays_on_its_arc(sweep, way, out):
    size = Radius(0.048, -sweep / 2, sweep)
    at = 0.2 + out * math.cos(math.radians(way)), 0.2 + out * math.sin(math.radians(way))
    places.put(size, at)
    assert abs(math.degrees(size.arrow())) <= 30.5
    assert stands(size) == pytest.approx(at, abs=0.002)


class Diameter(Radius):
    """The same with its line right across."""

    DimensionType = 4

    def GetDisplayData(self):
        a, r, half = self.arrow(), self.long, 0.24 * HIGH * 4
        out = r + self.BreakDistance + half
        text = {1: out, 2: (2 * self.BreakDistance - 1) * r, 3: -out}[self.BreakPosition]
        u, v = math.cos(a), math.sin(a)
        line = tuple(
            (0.2 + d * u, 0.2 + d * v) for d in (min(-r, text - half), max(r, text + half))
        )
        if u < 0:
            u, v = -u, -v
        x, y = 0.2 + text * math.cos(a), 0.2 + text * math.sin(a)
        return Shown([line], "O 48", (x - 0.0026 * v, y + 0.0026 * u), (u, v))


@pytest.mark.parametrize("way", [-25, 0, 20, 60, 160, 200, -100])
@pytest.mark.parametrize("out", [0.03, 0.07])
def test_the_line_of_a_diameter_goes_through_its_arc(way, out):
    size = Diameter(0.048, 30.43, -60.86)
    at = 0.2 + out * math.cos(math.radians(way)), 0.2 + out * math.sin(math.radians(way))
    places.put(size, at)
    assert abs(math.degrees(size.arrow())) <= 30.5
    if way not in (60, -100):
        assert stands(size) == pytest.approx(at, abs=0.002)


def test_a_balloon_on_the_part_says_so(manager):
    class Balloon(Linear):
        VertexCount = 1

        def SetVertex(self, _index, x, y, _z):
            self.x1, self.x2, self.y = x - 0.01, x + 0.01, y

    sheet = Sheet()
    sheet.Balloons.items.append(Balloon(0.19, 0.21, 0.13, "SPOTFACE"))
    em = manager(sheet)
    assert places.report_balloon(sheet)["touches"] == ["text on a line of view 0"]
    assert em.edit_annotation("move", "balloon", 0, 0.25, 0.13)["touches"] == []


@pytest.mark.parametrize(("way", "end"), [(60, 1), (-60, -1), (-120, 1), (120, -1)])
def test_a_radius_asked_beside_its_arc_goes_to_the_nearer_end(way, end):
    size = Radius(0.048, 30.43, -60.86)
    way = math.radians(way)
    places.put(size, (0.2 + 0.07 * math.cos(way), 0.2 + 0.07 * math.sin(way)))
    assert 25 < end * math.degrees(size.arrow()) < 30.43


@pytest.mark.parametrize("way", [-150, -30, 60, 135])
@pytest.mark.parametrize("out", [0.03, 0.07])
def test_the_radius_of_a_circle_goes_where_it_is_asked(way, out):
    size = Radius(0.048)
    at = 0.2 + out * math.cos(math.radians(way)), 0.2 + out * math.sin(math.radians(way))
    places.put(size, at)
    assert stands(size) == pytest.approx(at, abs=0.002)


def test_a_note_of_two_lines_is_as_wide_as_its_longest_and_two_high():
    note = Linear(0.1, 0.2, 0.1, "FIRST LINE\r\rSECOND")
    text, _ = places.read(note)
    assert text.half == pytest.approx((0.24 * HIGH * 10, 1.5 * HIGH))


def test_a_size_on_the_arrow_of_a_section_is_named():
    class Cut:
        TextHeight = 0.007

        class Profile:
            Lines2d = Items(Straight((0.16, 0.09), (0.16, 0.17)))

        def GetCaptionPosition(self, at_start):
            return 0.146, 0.09 if at_start else 0.17

    size = Linear(0.1, 0.2, 0.1)
    size.TrackDistance = -0.0126
    sheet = Sheet(size)
    assert places.report(sheet)["touches"] == []
    sheet.DrawingViews.items[0].CuttingPlanes = Items(Cut())
    assert places.report(sheet)["touches"] == ["text on the section arrow of view 0"]
    size.words, size.x2 = "7", 0.26  # its text is beside the arrow now, its line still runs through
    assert places.report(sheet)["touches"] == ["size line through the section arrow of view 0"]
    size.words, size.x2, size.TrackDistance = "117,48", 0.22, 0.03
    assert places.report(sheet)["touches"] == ["text on the section line of view 0"]


def test_an_angle_is_the_one_that_is_meant_and_the_nearer_of_the_two():
    size = Angle()
    places.put(size, (0.05, -0.015), math.radians(33.19))
    assert math.degrees(size.Value) == pytest.approx(33.19)
    assert stands(size) == pytest.approx((0.05, -0.0143), abs=0.002)
    size = Angle()
    places.put(size, None, math.radians(33.19))
    assert math.degrees(size.Value) == pytest.approx(33.19)


def test_a_kind_that_can_not_be_moved_says_so():
    size = Linear(0.1, 0.2, 0.1)
    size.DimensionType = 8
    assert "make it again" in places.put(size, (0.1, 0.1))


@pytest.mark.parametrize(
    ("track", "says"),
    [
        (0.0, ["size line on an edge of view 0"]),
        (-0.0026, ["text on a line of view 0"]),
        (-0.02, []),
    ],
)
def test_the_reply_says_what_a_size_covers(track, says):
    size = Linear(0.1, 0.2, 0.1)
    size.TrackDistance = track
    said = places.report(Sheet(size))
    assert said["touches"] == says
    assert said["on_part"] is (track == 0.0)


def test_two_sizes_on_top_of_each_other_are_named():
    first, second = Linear(0.1, 0.2, 0.1), Linear(0.1, 0.2, 0.1, "165,1")
    first.TrackDistance = second.TrackDistance = -0.02
    assert places.report(Sheet(first, second))["touches"] == ["text on the text of dimension 0"]


def test_a_text_near_a_line_of_another_size_does_not_touch_it():
    first, second = Linear(0.1, 0.2, 0.1), Linear(0.1, 0.2, 0.1, "165,1")
    first.TrackDistance, second.TrackDistance = -0.02, -0.028
    assert places.report(Sheet(first, second))["touches"] == []


def test_sizes_beside_a_view_get_a_row_of_their_own():
    first, second = Linear(0.1, 0.2, 0.1), Linear(0.12, 0.18, 0.1)
    sheet = Sheet(first)
    places.beside_the_view(first, sheet, 0, False, 0.1)
    sheet.Dimensions.items.append(second)
    places.beside_the_view(second, sheet, 0, False, 0.06)
    lines = [0.1 + each.TrackDistance for each in (first, second)]
    assert lines == pytest.approx([0.0904, 0.0824], abs=0.0002)


def test_two_size_lines_right_beside_each_other_are_named():
    first, second = Linear(0.1, 0.2, 0.1, "5"), Linear(0.1, 0.16, 0.1, "7")
    first.TrackDistance, second.TrackDistance = -0.02, -0.0207
    assert places.report(Sheet(first, second))["touches"] == [
        "size line on the line of dimension 0"
    ]


def test_when_one_side_is_full_a_size_goes_to_the_other():
    full = [Linear(0.1, 0.2, 0.1) for _ in range(8)]
    for row, each in enumerate(full):
        each.TrackDistance = -0.0096 - 0.008 * row
    size = Linear(0.12, 0.18, 0.1)
    places.beside_the_view(size, Sheet(*full, size), 0, False, 0.06)
    assert stands(size)[1] > 0.16


def test_a_short_size_has_its_text_beside_its_arrows():
    size = Linear(0.12, 0.124, 0.1, "12,7")
    places.beside_the_view(size, Sheet(size), 0, False, 0.004)
    assert stands(size)[0] > 0.126


def test_move_and_delete_one_size(manager):
    first, second = Linear(0.1, 0.2, 0.1), Linear(0.1, 0.2, 0.1)
    sheet = Sheet(first, second)
    em = manager(sheet)
    reply = em.edit_annotation("move", "dimension", 1, 0.15, 0.07)
    assert reply["status"] == "moved"
    assert reply["text_at"] == pytest.approx([0.15, 0.07], abs=0.001)
    assert stands(first) == pytest.approx((0.15, 0.1026))
    assert em.edit_annotation("delete", "dimension", 0)["remaining"] == 1
    assert sheet.Dimensions.items == [second]
    assert "Invalid" in em.edit_annotation("delete", "dimension", 5)["error"]
    assert "Invalid" in em.edit_annotation("delete", "dimension", -1)["error"]
    assert "x and y" in em.edit_annotation("move", "dimension", 0)["error"]


def test_ordinates_with_one_origin_share_its_mark():
    mark, double, other = (Linear(x, x, 0.1, words="0") for x in (0.1, 0.1, 0.3))
    mark.Value = double.Value = other.Value = 0.0
    sheet = Sheet(mark, double)
    double.home = sheet.Dimensions
    assert places.shared_zero(sheet, double) is mark
    assert sheet.Dimensions.items == [mark]
    sheet.Dimensions.items.append(other)
    assert places.shared_zero(sheet, other) is other


def test_deleting_the_mark_names_the_sizes_that_changed(manager):
    mark, near, far, apart = (Linear(0.1, 0.2, 0.1) for _ in range(4))
    mark.Value, near.Value, far.Value, apart.Value = 0.0, 0.0418, 0.1593, 0.2
    sheet = Sheet(mark, near, far, apart)
    gone = mark.Delete

    def delete():
        gone()
        near.Value, far.Value = 0.0, 0.1175

    mark.Delete = delete
    em = manager(sheet)
    reply = em.edit_annotation("delete", "dimension", 0)
    assert reply["changed_dimensions"] == [0, 1]
    assert "changed_dimensions" not in em.edit_annotation("delete", "dimension", 2)


def test_move_a_note_and_a_balloon(manager):
    class Note:
        def SetOrigin(self, *at):
            self.at = at

    class Balloon:
        VertexCount = 1

        def SetVertex(self, *at):
            self.at = at

    sheet = Sheet()
    note, balloon = Note(), Balloon()
    sheet.TextBoxes.items.append(note)
    sheet.Balloons.items.append(balloon)
    em = manager(sheet)
    em.edit_annotation("move", "text_box", 0, 0.03, 0.08)
    em.edit_annotation("move", "balloon", 0, 0.15, 0.3)
    assert note.at == (0.03, 0.08, 0.0)
    assert balloon.at == (1, 0.15, 0.3, 0.0)  # the text; the tip of its arrow stays


def test_query_sheet_says_where_every_size_stands(manager):
    size = Linear(0.1, 0.2, 0.1)
    listed = manager(Sheet(size)).get_sheet_dimensions()["dimensions"][0]
    assert listed["touches"] == ["size line on an edge of view 0"]


class ZeroMark:
    """Where X starts: its line runs up an edge of the view, with its name on it."""

    DimensionType, Value = 8, 0.0

    def __init__(self, along=(0.0, 1.0)):
        self.along, self.offsets = along, None

    def SetTextOffsets(self, up, aside):
        self.offsets = (up, aside)

    def GetDisplayData(self):
        middle, along = (
            ((0.1, 0.106), self.along) if not self.offsets else ((0.0956, 0.103), (1.0, 0.0))
        )
        return Shown([((0.1, 0.1), (0.1, 0.112))], "X1", middle, along)


def test_the_zero_mark_stands_beside_its_edge_and_its_line_may_run_on_it():
    mark = ZeroMark()
    on = Sheet(mark)
    assert "text on a line of view 0" in places.Sheet(on).about(0)["touches"]
    places.clear_zero_mark(mark)
    assert mark.offsets == (0.003, 0.0)
    assert places.Sheet(on).about(0)["touches"] == []
    level = ZeroMark((1.0, 0.0))
    places.clear_zero_mark(level)
    assert level.offsets is None
