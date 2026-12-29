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
