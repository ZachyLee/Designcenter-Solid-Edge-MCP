"""The projection symbol and the scale in the title block. Metres on the sheet."""

from types import SimpleNamespace
from typing import Any

import pytest

from solidedge_mcp.backends import drawing_lines as dl
from solidedge_mcp.backends.constants import (
    DocumentTypeConstants,
    DrawingViewTypeConstants,
    ViewOrientationConstants,
)
from solidedge_mcp.backends.export import ExportManager
from solidedge_mcp.backends.export import _title_marks as marks

V = ViewOrientationConstants


class Items(list):
    Count = property(len)

    def Item(self, index: int) -> Any:
        return self[index - 1]


class View:
    def __init__(self, code: int, x: float, y: float, scale: float = 0.5) -> None:
        self.code, self.at, self.ScaleFactor = code, (x, y), scale

    def ViewOrientation(self) -> Any:
        return 0, 0, 1, 0, 0, 0, self.code

    def GetOrigin(self) -> Any:
        return self.at

    def Range(self) -> Any:
        return self.at[0] - 0.02, self.at[1] - 0.02, self.at[0] + 0.02, self.at[1] + 0.02


FRONT, RIGHT = View(V.igFrontView, 0.2, 0.3), View(V.igRightView, 0.1, 0.3)


@pytest.mark.parametrize(
    ("code", "x", "y", "angle"),
    [
        (V.igRightView, 0.1, 0.3, "first"),
        (V.igRightView, 0.3, 0.3, "third"),
        (V.igLeftView, 0.3, 0.3, "first"),
        (V.igTopView, 0.2, 0.2, "first"),
        (V.igTopView, 0.2, 0.4, "third"),
        (V.igBottomView, 0.2, 0.4, "first"),
        (V.igBackView, 0.3, 0.3, None),
        (V.igRightView, 0.1, 0.2, None),  # not in line, so its place says nothing
    ],
)
def test_the_angle_is_where_the_views_stand(code, x, y, angle):
    assert marks.projection_angle([FRONT, View(code, x, y)]) == angle


def test_views_that_contradict_each_other():
    assert marks.projection_angle([FRONT, RIGHT, View(V.igTopView, 0.2, 0.4)]) is None


@pytest.mark.parametrize("angle", ["first", "third"])
def test_our_own_reader_reads_the_symbol(angle):
    thick, thin, circles = marks.symbol((0.573, 0.053), angle)

    def curve(line: Any, kind: str) -> dl.Curve:
        x1, y1, x2, y2 = (v * 1000 for v in line)
        return dl.Curve((x1, y1), (x2, y2), line_type=kind)

    curves = [curve(a, "Visible") for a in thick] + [curve(a, "Center") for a in thin]
    for (x, y), r in circles:
        at = ((x + r) * 1000, y * 1000)
        curves.append(dl.Curve(at, at, centre=(x * 1000, y * 1000), radius=r * 1000, sweep=7.0))
    curves.append(curve((0.0, 0.0, 0.594, 0.0), "Visible"))
    curves.append(curve((0.0, 0.42, 0.594, 0.42), "Visible"))
    assert dl.projection_symbol(curves)[0] == angle


class Drawn(SimpleNamespace):
    Layer = "Default"

    def Delete(self) -> None:
        self.home.remove(self)

    def Range(self) -> Any:
        return self.box


class Shapes(Items):
    def _new(self, box: Any, **more: Any) -> Drawn:
        item = Drawn(home=self, box=box, Style=SimpleNamespace(), **more)
        self.append(item)
        return item

    def AddBy2Points(self, *line: float) -> Drawn:
        return self._new(line)

    def AddByCenterRadius(self, x: float, y: float, r: float) -> Drawn:
        return self._new((x - r, y - r, x + r, y + r))

    def Add(self, x: float, y: float, z: float) -> Drawn:
        item = self._new((x, y - 0.004, x + 0.005, y), Text="", Edit=SimpleNamespace(TextSize=0.0))
        item.SetOrigin = lambda x, y, z: setattr(item, "box", (x, y - 0.004, x + 0.005, y))
        return item


def text(words: str, box: Any, side: int = 0, size: float = 0.003) -> Any:
    return SimpleNamespace(
        Text=words, Range=lambda: box, HorizontalAlignment=side, Edit=SimpleNamespace(TextSize=size)
    )


#: Two cells over each other: the company's on top, the scale below it.
CELLS = [
    (0.504, 0.010, 0.504, 0.061),
    (0.584, 0.010, 0.584, 0.061),
    (0.504, 0.061, 0.584, 0.061),
    (0.504, 0.045, 0.584, 0.045),
    (0.504, 0.016, 0.584, 0.016),
    (0.504, 0.010, 0.584, 0.010),
]


def sheet(views: Any = (FRONT, RIGHT), company: str = "Solid Edge") -> Any:
    layers = Items([SimpleNamespace(Name="Default")])
    layers.Add = lambda name: layers.append(SimpleNamespace(Name=name))  # type: ignore
    ground = SimpleNamespace(
        Lines2d=Items(SimpleNamespace(Range=lambda c=c: c) for c in CELLS),
        TextBoxes=Items(
            [
                text(company, (0.504, 0.047, 0.584, 0.059), 1, 0.00635),
                text("TITLE", (0.505, 0.040, 0.584, 0.045)),
                text("SCALE:", (0.505, 0.010, 0.527, 0.016)),
            ]
        ),
    )
    return SimpleNamespace(
        Name="Sheet1",
        Background=ground,
        Layers=layers,
        Lines2d=Shapes(),
        Circles2d=Shapes(),
        TextBoxes=Shapes(),
        DrawingViews=Items(views),
        SheetSetup=SimpleNamespace(SheetWidth=0.594, SheetHeight=0.42),
    )


def fill(on: Any) -> dict[str, Any]:
    doc = SimpleNamespace(Type=DocumentTypeConstants.igDraftDocument, ActiveSheet=on)
    documents = SimpleNamespace(get_active_document=lambda: doc)
    return ExportManager(documents).fill_title_block()


def test_the_symbol_stands_beside_the_company_name_and_the_scale_in_its_cell():
    on = sheet()
    reply = fill(on)
    assert reply["status"] == "filled" and reply["projection"] == "first", reply
    left, low, right, high = reply["box"]
    assert left > 0.544 + 0.0152, "clear of the letters of the name"
    assert right < 0.584 and low > 0.045 and high < 0.061
    assert {item.Layer for item in on.Lines2d + on.Circles2d} == {marks.LAYER}
    assert sorted({item.Style.Width for item in on.Lines2d}) == [0.00025, 0.0005]
    [scale] = on.TextBoxes
    assert scale.Text == reply["scale_text"] == "1:2"
    assert scale.box[0] > 0.505 + 6 * 0.003 * 0.48 and scale.box[1] > 0.010


def test_again_replaces_the_marks_and_nothing_else():
    on = sheet()
    mine = on.Lines2d.AddBy2Points(0.1, 0.1, 0.2, 0.1)
    fill(on)
    many = len(on.Lines2d)
    assert fill(on)["status"] == "filled"
    assert len(on.Lines2d) == many and mine in on.Lines2d and len(on.TextBoxes) == 1


def test_a_full_title_block_and_mixed_scales_say_so():
    reply = fill(sheet(company="A Company With A Long Name"))
    assert "no free place" in reply["note"] and "projection" not in reply
    views = FRONT, View(V.igRightView, 0.1, 0.3, 0.2)
    assert "do not share" in fill(sheet(views))["note"]


def test_an_enlarged_detail_does_not_count():
    detail = View(V.igRightView, 0.3, 0.3, 2.0)
    assert "do not share" in fill(sheet((FRONT, RIGHT, detail)))["error"]
    detail.DrawingViewType = DrawingViewTypeConstants.igDetailView
    after = fill(sheet((FRONT, RIGHT, detail)))
    assert after["projection"] == "first" and "note" not in after


def test_nothing_to_go_by_is_an_error():
    on = sheet([FRONT])
    on.Background = SimpleNamespace()
    assert "No projection symbol" in fill(on)["error"]


def test_a_name_too_long_for_its_cell_is_made_smaller_once():
    on = sheet()
    name = SimpleNamespace(
        TextScale=1.0,
        BalloonDisplayedText="Agent Switch",
        Range=lambda: (0.505, 0.02, 0.5884, 0.024),
    )
    short = SimpleNamespace(
        TextScale=1.0, BalloonDisplayedText="12/30/26", Range=lambda: (0.505, 0.02, 0.55, 0.024)
    )
    on.Background.Balloons = Items([name, short])
    assert fill(on)["made_smaller_to_fit"] == ["Agent Switch"]
    assert 0.505 + 0.0834 * name.TextScale < 0.584 and name.TextScale > 0.9
    kept = name.TextScale
    assert "made_smaller_to_fit" not in fill(on), "Solid Edge still tells the old box"
    assert (name.TextScale, short.TextScale) == (kept, 1.0)
