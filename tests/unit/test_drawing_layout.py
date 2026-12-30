"""Drawings: what goes on the sheet, where, and with which COM arguments.

The fakes behave as Solid Edge 2026 was seen to: a view's Range is its drawn
geometry plus 6.35 mm a side, a folded view follows the scale of its base,
SetOrigin moves the origin and not the middle, and a section is empty without
a line.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends.constants import DocumentTypeConstants, ViewOrientationConstants
from solidedge_mcp.backends.export import ExportManager, _tables
from solidedge_mcp.backends.export import _sheet_layout as layout
from solidedge_mcp.backends.export._hole_types import Hole
from solidedge_mcp.backends.export._locate import outermost_points

VIEW = ViewOrientationConstants
M = layout.VIEW_MARGIN
NAMES = {1: "Top", 2: "Right", 3: "Left", 4: "Front", 5: "Bottom", 6: "Back", 9: "Isometric"}
#: AddByFold from a front view: fold direction -> orientation, first angle.
FIRST_ANGLE = {1: VIEW.igBottomView, 2: VIEW.igTopView, 3: VIEW.igLeftView, 4: VIEW.igRightView}
THIRD_ANGLE = {1: VIEW.igTopView, 2: VIEW.igBottomView, 3: VIEW.igRightView, 4: VIEW.igLeftView}


class Items(list):
    """A COM collection: 1-based Item and Count."""

    Count = property(len)

    def Item(self, index: int) -> Any:
        return self[index - 1]


class Element:
    """A line or a circle as drawn in a view, in model metres around the view's origin."""

    def __init__(self, view: Any, ends: Any = None, circle: Any = None, edge: int = 0) -> None:
        self.view, self.ends, self.circle, self.edge = view, ends, circle, edge
        self.Reference = SimpleNamespace(of=self)
        self.EdgeType = 1
        if circle:
            self.Radius = circle[2]

    def GetStartPoint(self) -> Any:
        return self.ends[0]

    def GetEndPoint(self) -> Any:
        return self.ends[1]

    def GetCenterPoint(self) -> Any:
        return self.circle[:2]

    def Range(self) -> Any:
        if self.circle:
            x, y, r = self.circle
            return x - r, y - r, x + r, y + r
        (x1, y1), (x2, y2) = self.ends
        return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


class View:
    """A drawing view of a box, ``offset`` being where its middle is from its origin."""

    Name = "View"
    DisplayCaption = False
    IsUpToDate = True
    IsBroken = False

    def __init__(
        self, model: Any, code: int, scale: float, at: Any, base: Any = None, kind: int = 1
    ) -> None:
        self.in_line: Any = None
        self.model, self.code, self.base, self.kind = model, code, base, kind
        self._scale, self.origin = scale, list(at)
        self.DrawingViewType = kind
        self.empty = False
        self.ModelLink = model
        self.CuttingPlanes = Planes(self)
        self.BrokenOutSectionProfiles = Items()
        self.BrokenOutSectionProfiles.Add = self._cut_out  # type: ignore[attr-defined]
        self.IsBrokenOutSectionTarget = False
        self.BreakLinePairs = Breaks(self)
        self.deleted = False
        w, h = self.size
        ox, oy = model.offset
        c = [(ox - w / 2, oy - h / 2), (ox + w / 2, oy - h / 2), (ox + w / 2, oy + h / 2)]
        c.append((ox - w / 2, oy + h / 2))
        self.DVLines2d = Items(Element(self, (c[i], c[(i + 1) % 4])) for i in range(4))
        self.DVCircles2d = Items(
            Element(self, circle=(ox + x, oy + y, r), edge=i)
            for i, (x, y, r) in enumerate(model.circles if NAMES[code] == model.face else [], 1)
        )

    @property
    def size(self) -> Any:
        x, y, z = self.model.size
        if self.code in (VIEW.igFrontView, VIEW.igBackView):
            return x, z
        if self.code in (VIEW.igTopView, VIEW.igBottomView):
            return x, y
        return (y, z) if self.code in (VIEW.igLeftView, VIEW.igRightView) else (x + y, z + y)

    @property
    def ScaleFactor(self) -> float:
        return self.base.ScaleFactor if self.base else self._scale

    @ScaleFactor.setter
    def ScaleFactor(self, value: float) -> None:
        self._scale, self.base = value, None
        if self.in_line is not None:  # Solid Edge gives it to the parent too
            self.in_line.ScaleFactor = value

    def Update(self) -> None:
        self.empty = self.kind == 4 and not self.model.planes[-1].lines

    def Range(self) -> Any:
        s = self.ScaleFactor
        w, h = (0.0, 0.0) if self.empty else (self.size[0] * s, self.size[1] * s)
        x = self.origin[0] + self.model.offset[0] * s
        y = self.origin[1] + self.model.offset[1] * s
        return x - w / 2 - M, y - h / 2 - M, x + w / 2 + M, y + h / 2 + M

    def GetOrigin(self) -> Any:
        return tuple(self.origin)

    def SetOrigin(self, x: float, y: float) -> None:
        for view in getattr(self.model, "views", []):
            if view.base is self:  # the views folded from this one go along
                view.origin = [
                    view.origin[0] + x - self.origin[0],
                    view.origin[1] + y - self.origin[1],
                ]
        self.origin = [x, y]

    def ViewToSheet(self, x: float, y: float) -> Any:
        s = self.ScaleFactor
        return self.origin[0] + s * x, self.origin[1] + s * y

    def ViewOrientation(self) -> Any:
        return (0, 0, 0, 0, 0, 0, self.code)

    def GetEdgeOrFaceID(self, element: Element) -> Any:
        return element.edge, True

    def Delete(self) -> None:
        self.model.views.remove(self)

    def _cut_out(self, target: View) -> Any:
        profile = SimpleNamespace(
            Profile=SimpleNamespace(Circles2d=MagicMock()), Depth=0.0, target=target
        )
        self.BrokenOutSectionProfiles.append(profile)
        target.IsBrokenOutSectionTarget = True
        return profile


class Planes(Items):
    def __init__(self, view: View) -> None:
        super().__init__()
        self.view = view

    def Add(self) -> Any:
        lines: list[Any] = []
        model = self.view.model

        def draw(*line: float) -> None:
            lines.append(line)
            profile.append(
                SimpleNamespace(GetStartPoint=lambda: line[:2], GetEndPoint=lambda: line[2:])
            )

        def create(section_type: int) -> View:
            plane.section_type = section_type
            view = View(model, VIEW.igLeftView, self.view.ScaleFactor, self.view.origin, kind=4)
            view.empty, view.in_line = not lines, self.view
            view.Name = "Section A"
            model.views.append(view)
            plane.SectionView = view
            return view

        profile = Items()
        profile.AddBy2Points = draw  # type: ignore[attr-defined]
        plane = SimpleNamespace(
            Profile=SimpleNamespace(Lines2d=profile),
            lines=lines,
            ViewSide=1,
            CreateView=create,
        )
        model.planes.append(plane)
        self.append(plane)
        return plane


class Breaks(Items):
    def __init__(self, view: View) -> None:
        super().__init__()
        self.view = view

    def Add(self, direction: int, start: float, end: float, explicit: bool) -> None:
        self.append(SimpleNamespace(args=(direction, start, end, explicit)))
        self.view.SetBrokenState = lambda: setattr(self.view, "IsBroken", True)  # type: ignore


class Views(Items):
    """DrawingViews of one sheet; ``folds`` is the projection angle of the template."""

    def __init__(self, folds: dict[int, int]) -> None:
        super().__init__()
        self.folds, self.calls = folds, []
        self.Unalign = MagicMock(side_effect=lambda: setattr(self[-1], "in_line", None))

    def _model(self, name: str, *args: Any) -> View:
        link, code, scale, x, y = args[:5]
        self.calls.append((name, *args[1:]))
        view = View(link, code, scale, (x, y))
        link.views = self
        self.append(view)
        return view

    def AddPartView(self, *args: Any) -> View:
        return self._model("AddPartView", *args)

    def AddAssemblyView(self, *args: Any) -> View:
        return self._model("AddAssemblyView", *args)

    def AddSheetMetalView(self, *args: Any) -> View:
        return self._model("AddSheetMetalView", *args)

    def AddPartViewByConfiguration(self, *args: Any) -> View:
        return self._model("AddPartViewByConfiguration", *args)

    def AddByFold(self, parent: View, fold: int, x: float, y: float) -> View:
        self.calls.append(("AddByFold", fold))
        view = View(parent.model, self.folds[fold], 1.0, (x, y), base=parent)
        self.append(view)
        return view

    def AddByDetailEnvelope(self, parent: View, *args: Any) -> View:
        self.calls.append(("AddByDetailEnvelope", *args))
        view = View(parent.model, parent.code, args[3], args[4:6], kind=5)
        self.append(view)
        return view


class Dimension:
    plus = 1  # which way TrackDistance goes; Solid Edge does either

    def __init__(self, first: Any, second: Any) -> None:
        self.first, self.second = first, second
        self.axis: Any = None
        self.TrackDistance = 0.0

    @property
    def vertical(self) -> bool:
        return getattr(self, "MeasurementAxisDirection", False)

    @property
    def Value(self) -> float:
        view = self.first[0].of.view
        dx = abs(self.first[1] - self.second[1]) / view.ScaleFactor
        dy = abs(self.first[2] - self.second[2]) / view.ScaleFactor
        if not hasattr(self, "MeasurementAxisEx"):
            return (dx * dx + dy * dy) ** 0.5
        return dy if self.vertical else dx

    def Range(self) -> Any:
        x, y = self.first[1:3]
        if self.vertical:  # a plus distance goes to the left
            line = x - self.plus * self.TrackDistance
            return min(line, x), 0.1, max(line, x), 0.2
        line = y + self.plus * self.TrackDistance
        return 0.1, min(line, y), 0.2, max(line, y)


class Dimensions(Items):
    def AddDistanceBetweenObjects(self, *a: Any) -> Dimension:
        assert a[3] == a[8] == 0.0 and a[4] is a[9] is True
        self.append(Dimension(a[0:3], a[5:8]))
        return self[-1]


class Table:
    """Hangs down from its origin, its top left corner."""

    def __init__(self, sheet: Any, size: Any, columns: list[str]) -> None:
        self.sheet, self.size, self.at = sheet, size, (0.0254, 0.0127)
        self.origin: Any = None
        self.holes: list[Any] = []
        self.Columns = Items(SimpleNamespace(Header=c, Width=0.02) for c in columns)
        self.Columns.append(SimpleNamespace(Header="Hidden", Width=0.0))
        self.Columns.Add = self._add_column  # type: ignore[attr-defined]
        self.own: dict[tuple[int, int], Any] = {}
        self.cells: list[list[str]] = []
        page = SimpleNamespace(Sheet=sheet.Name, Width=size[0], Height=size[1])
        page.GetOrigin = lambda: self.at
        self.Pages = Items([page])
        self.deleted = False

    Rows = property(lambda self: SimpleNamespace(Count=len(self.cells)))

    def Cell(self, row: int, column: int) -> Any:
        if column > 5:  # one of our own: Solid Edge keeps what is written there
            return self.own.setdefault((row, column), SimpleNamespace(value=""))
        return SimpleNamespace(value=(self.cells[row - 1] + ["secret"])[column - 1])

    def _add_column(self, after: int, right: bool) -> None:
        assert (after, right) == (len(self.Columns), True)
        self.Columns.append(SimpleNamespace(Header="", Width=0.03))

    def GetHoles(self, kind: int) -> Any:
        assert kind == 0
        return [SimpleNamespace(Object=e, Parent=e.view) for e, _ in self.holes]

    def SetOrigin(self, x: float, y: float) -> None:
        self.at = (x, y)

    def Update(self) -> None:
        self.cells = [
            [f"1.{i}", "", "", f"{2000 * hole.Radius:.2f} mm"]
            for i, (hole, _) in enumerate(self.holes, 1)
        ]

    def AddNewXYoriginEx(self, element: Any, key: int) -> None:
        self.origin, self.origin_on = (element.of, key), self.draft.active.Name

    def AddHole(self, element: Any, origin: int) -> None:
        self.holes.append((element.of, origin))


class Draft:
    """A draft document with its sheets, linked to a model."""

    Type = DocumentTypeConstants.igDraftDocument
    Name = "Draft1"
    Path = "C:/w"

    def __init__(self, link: Any = None, folds: Any = None) -> None:
        self.folds = folds or FIRST_ANGLE
        self.sheets = [self._sheet("Sheet1", 0), self._sheet("A2-Sheet", 1)]
        self.active = self.sheets[0]
        self.ModelLinks = Items([link] if link else [])
        self.ModelLinks.Add = self._link  # type: ignore[attr-defined]
        self.PartsLists, self.HoleTables2, self.DraftBendTables = Items(), Items(), Items()
        self.SelectSet = MagicMock()
        self.Sheets = Items(self.sheets)
        self.Sheets.AddSheet = self._add_sheet  # type: ignore[attr-defined]
        self.link = link

    ActiveSheet = property(lambda self: self.active)

    def _sheet(self, name: str, kind: int) -> Any:
        sheet = SimpleNamespace(
            Name=name,
            SectionType=kind,
            SheetSetup=SimpleNamespace(SheetWidth=0.594, SheetHeight=0.42),
            DrawingViews=Views(self.folds),
            Balloons=Items(),
            Dimensions=Dimensions(),
        )
        sheet.Activate = lambda: setattr(self, "active", sheet)
        return sheet

    def _add_sheet(self) -> Any:
        self.Sheets.append(self._sheet("Sheet2", 0))
        return self.Sheets[-1]

    def _link(self, path: str) -> Any:
        self.link.FileName = path
        self.ModelLinks.append(self.link)
        return self.link


def model(size: Any = (0.1, 0.06, 0.01), name: str = "C:/w/plate.par", **more: Any) -> Any:
    given = {"offset": (0.0, 0.0), "circles": [], "face": "Top", "planes": [], **more}
    return SimpleNamespace(size=size, FileName=name, ModelDocument="the part", **given)


def manager(doc: Any) -> ExportManager:
    documents = MagicMock()
    documents.get_active_document.return_value = doc
    return ExportManager(documents)


def drawing(of: Any = None, *views: str, scale: float = 1.0, **more: Any) -> Any:
    """An export manager on a draft with a view per name, well apart."""
    doc = Draft(of or model(), **more)
    places = iter(((0.15, 0.3), (0.15, 0.15), (0.4, 0.3), (0.35, 0.15)))
    for name in views or ("Front",):
        code = next(k for k, v in NAMES.items() if v == name)
        doc.active.DrawingViews.AddPartView(doc.link, code, scale, *next(places), 0)
    return manager(doc), doc, doc.active.DrawingViews


def created(link: Any, folds: Any = None, **asked: Any) -> Any:
    """create_drawing from a saved model; the reply and the draft."""
    source = SimpleNamespace(Type=1, FullName=link.FileName, Path="C:/w")
    draft = Draft(link, folds)
    draft.ModelLinks.clear()
    em = manager(source)
    documents = Items([source])

    def add(template: str) -> Draft:
        draft.template = template  # type: ignore[attr-defined]
        documents.append(draft)
        return draft

    documents.Add = add  # type: ignore[attr-defined]
    em.doc_manager.connection.get_application.return_value = SimpleNamespace(Documents=documents)
    return em.create_drawing(**asked), draft


def by_name(reply: Any) -> Any:
    return {view["orientation"]: view for view in reply["views"]}


class TestSheetLayout:
    @pytest.mark.parametrize(
        ("scale", "text"), [(1.0, "1:1"), (2.0, "2:1"), (0.5, "1:2"), (0.001, "1:1000")]
    )
    def test_a_scale_reads_as_on_a_drawing(self, scale, text):
        assert layout.scale_text(scale) == text

    def test_an_empty_view_has_no_drawn_box(self):
        view = SimpleNamespace(Range=lambda: (0.1, 0.1, 0.1 + 2 * M, 0.1 + 2 * M))
        assert layout.drawn_box(view) is None

    def test_the_title_block_is_not_a_free_spot(self):
        sheet = Draft().active
        taken = layout.occupied(Draft(), sheet)
        spot = layout.free_spot((0.05, 0.03), sheet, taken, near=(0.59, 0.01))
        assert not layout.covered_by(layout.around(spot, (0.05, 0.03)), taken)
        assert spot[0] < 0.42 or spot[1] > 0.07

    def test_a_full_sheet_has_no_free_spot(self):
        sheet = Draft().active
        assert layout.free_spot((0.6, 0.1), sheet, []) is None

    def test_what_does_not_fit_at_any_scale_is_none(self):
        assert layout.arrange({"base": (1e4, 1.0)}, [], Draft().active) is None

    def test_tables_on_another_sheet_do_not_count(self):
        doc = Draft()
        table = Table(doc.sheets[1], (0.1, 0.1), [])
        doc.PartsLists.append(table)
        assert "parts list" not in dict(layout.occupied(doc, doc.active))
        table.Pages[0].Sheet = "Sheet1"
        box = dict(layout.occupied(doc, doc.active))["parts list"]
        assert box == pytest.approx((0.0254, 0.0127 - 0.1, 0.1254, 0.0127))


class TestCreateDrawing:
    @pytest.mark.parametrize(
        "size", [(0.1, 0.06, 0.01), (0.3, 0.5, 0.03), (2.0, 0.05, 0.05), (0.53, 0.9, 0.8)]
    )
    @pytest.mark.parametrize("folds", [FIRST_ANGLE, THIRD_ANGLE])
    def test_the_views_fit_the_sheet_and_stay_apart(self, size, folds):
        reply, _ = created(model(size), folds)

        assert reply["status"] == "created", reply
        views = by_name(reply)
        assert list(views) == ["Front", "Top", "Right", "Isometric"]
        assert len({view["scale"] for view in reply["views"]}) == 1
        assert not any("overlaps" in v or "off_sheet" in v for v in reply["views"])
        # In line with the front view, on the side the template folds to.
        front, top, right = (views[n]["box"] for n in ("Front", "Top", "Right"))
        assert top[0] + top[2] == pytest.approx(front[0] + front[2])
        assert right[1] + right[3] == pytest.approx(front[1] + front[3])
        assert (top[1] < front[1]) is (folds is FIRST_ANGLE)
        assert (right[0] < front[0]) is (folds is FIRST_ANGLE)

    def test_the_scale_is_the_largest_that_fits(self):
        assert created(model((0.1, 0.06, 0.01)))[0]["views"][0]["scale"] == 1.0
        assert created(model((5.0, 3.0, 1.0)))[0]["views"][0]["scale"] == 0.02

    def test_an_assembly_is_drawn_as_one_and_placed_by_its_middle(self):
        """The origin of an assembly can lie far from what is drawn."""
        reply, draft = created(model(name="C:/w/a.asm", offset=(0.2, -0.3)))

        added = [c for c in draft.active.DrawingViews.calls if c[0] != "AddByFold"]
        assert [c[:2] for c in added] == [("AddAssemblyView", 4), ("AddAssemblyView", 9)]
        assert not any("overlaps" in v or "off_sheet" in v for v in reply["views"])

    def test_a_view_no_fold_gives_is_added_on_its_own(self):
        reply, draft = created(model(), views=["Front", "Back", "iso"])

        assert list(by_name(reply)) == ["Front", "Back", "Isometric"]
        assert [c[1] for c in draft.active.DrawingViews.calls] == [4, 6, 9]

    def test_an_unknown_view_makes_no_drawing(self):
        reply, draft = created(model(), views=["Front", "Sideways"])

        assert "Sideways" in reply["error"]
        assert not hasattr(draft, "template")

    def test_a_template_that_is_not_there_is_not_ignored(self):
        assert "not found" in created(model(), template="C:/no.dft")[0]["error"]

    def test_a_model_that_was_never_saved(self):
        source = SimpleNamespace(Type=1, FullName="Part1", Path="")
        em = manager(source)
        documents = SimpleNamespace(Documents=Items([source]))
        em.doc_manager.connection.get_application.return_value = documents
        assert "saved" in em.create_drawing()["error"]

    def test_a_drawing_of_a_drawing(self):
        em, doc, _ = drawing()
        em.doc_manager.connection.get_application.return_value.Documents.Count = 1
        assert "drawing already" in em.create_drawing()["error"]


class TestAddModelView:
    def test_it_takes_the_scale_of_the_sheet_and_a_free_spot(self):
        em, _, views = drawing(None, "Front", scale=0.5)

        reply = em.add_model_drawing_view(orientation="Iso")

        assert reply["status"] == "added" and reply["view_index"] == 1
        assert views.calls[-1] == ("AddPartView", 9, 0.5, 0.2, 0.2, 0)
        assert "overlaps" not in reply and "off_sheet" not in reply

    @pytest.mark.parametrize(
        ("orientation", "code"),
        [("Front", 4), ("Back", 6), ("Top", 1), ("Bottom", 5), ("Right", 2), ("Left", 3)],
    )
    def test_the_orientation_is_the_one_asked_for(self, orientation, code):
        """Three copies of this map gave the bottom view for 'Front'."""
        em, _, views = drawing(model(name="C:/w/a.asm"))
        reply = em.add_model_drawing_view(orientation=orientation)
        assert views.calls[-1][:2] == ("AddAssemblyView", code)
        assert reply["orientation"] == orientation

    def test_the_middle_goes_where_asked(self):
        em, _, views = drawing(model(offset=(0.02, 0.01)))
        box = em.add_model_drawing_view(0.3, 0.2, "Top")["box"]
        assert layout.middle(tuple(box)) == pytest.approx((0.3, 0.2))

    def test_a_view_that_covers_another_says_so(self):
        em, _, _ = drawing()
        assert em.add_model_drawing_view(0.15, 0.3, "Top")["overlaps"] == ["view 0"]
        assert em.add_model_drawing_view(0.0, 0.0, "Top")["off_sheet"] is True

    def test_a_full_sheet_makes_it_smaller_and_says_so(self):
        em, _, _ = drawing(model((0.35, 0.3, 0.01)), "Top")
        reply = em.add_model_drawing_view(orientation="Top")
        assert reply["scale"] < 1.0 and "instead of 1:1" in reply["note"]
        assert "overlaps" not in reply

    def test_a_configuration_that_is_refused_is_not_replaced(self):
        em, _, views = drawing()
        views.AddPartViewByConfiguration = MagicMock(side_effect=Exception("no such"))
        assert "error" in em.add_model_drawing_view(configuration="Long")
        assert len(views) == 1

    def test_configurations_go_to_the_right_method(self):
        em, _, views = drawing()
        assert em.add_model_drawing_view(configuration="Long")["configuration"] == "Long"
        assert views.calls[-1][0] == "AddPartViewByConfiguration" and views.calls[-1][-1] == "Long"

    def test_no_model(self):
        assert "model link" in manager(Draft()).add_model_drawing_view()["error"]


class TestProjectedView:
    @pytest.mark.parametrize(
        ("side", "fold", "axis", "sign"),
        [("Up", 1, 1, 1), ("Down", 2, 1, -1), ("Right", 3, 0, 1), ("Left", 4, 0, -1)],
    )
    def test_it_goes_beside_its_parent_and_in_line(self, side, fold, axis, sign):
        em, _, views = drawing(model((0.05, 0.05, 0.05)), "Front")
        views[0].SetOrigin(0.25, 0.2)

        box = em.add_projected_view(0, side)["box"]

        assert views.calls[-1] == ("AddByFold", fold)
        at = layout.middle(tuple(box))
        assert at[1 - axis] == pytest.approx((0.25, 0.2)[1 - axis])
        assert sign * (at[axis] - (0.25, 0.2)[axis]) > 0.05

    def test_the_parent_is_not_dragged_along(self):
        em, _, views = drawing(model((0.05, 0.05, 0.05)), "Front")
        em.add_projected_view(0, "Right", x=0.4, y=0.05)
        assert views[1].origin == pytest.approx([0.4, 0.3])

    def test_bad_input(self):
        em, _, _ = drawing()
        assert "Invalid fold" in em.add_projected_view(0, "In")["error"]
        assert "Invalid view" in em.add_projected_view(7, "Up")["error"]


STEPPED = [(-0.02, 0.02, 0.003), (0.02, 0.02, 0.003), (0.02, -0.02, 0.003)]


class TestSectionView:
    def test_the_line_is_drawn_through_the_middle_before_the_view_is_made(self):
        em, doc, views = drawing(None, "Top")

        reply = em.add_section_view(0)

        assert reply["status"] == "added" and reply["kind"] == "section", reply
        plane = doc.link.planes[0]
        assert plane.lines == [pytest.approx((0.15, 0.27 - M, 0.15, 0.33 + M))]
        assert plane.ViewSide == 2 and plane.section_type == 0
        assert reply["box"][0] > 0.2, "on the right of its parent"
        assert views[1].origin[1] == pytest.approx(0.3), "in line with it"

    def test_a_horizontal_line_at_a_place(self):
        em, doc, _ = drawing(None, "Top")
        reply = em.add_section_view(0, "horizontal", center_y=0.32)
        assert doc.link.planes[0].lines == [pytest.approx((0.1 - M, 0.32, 0.2 + M, 0.32))]
        assert reply["box"][3] < 0.27, "below its parent"

    def test_a_line_beside_the_view_is_refused(self):
        em, doc, _ = drawing(None, "Top")
        reply = em.add_section_view(0, center_x=0.4)
        assert "not on the view" in reply["error"] and not doc.link.planes

    def test_a_section_with_nothing_in_it_is_not_a_success(self):
        em, doc, _ = drawing(None, "Top")
        doc.link.planes = MagicMock()
        doc.link.planes.__getitem__.return_value.lines = []
        assert "nothing is drawn" in em.add_section_view(0)["error"]

    def test_a_place_beside_the_parent_leaves_it_level(self):
        """The caption counts into the range: put at the same y, the section stood 9 mm high."""
        em, _, views = drawing(None, "Top")
        reply = em.add_section_view(0, x=0.3, y=0.31)
        assert views[1].origin == pytest.approx([0.3, 0.3]) and "off_level" not in reply
        views.Unalign.assert_not_called()

    def test_a_section_out_of_line_is_told(self):
        em, doc, views = drawing(None, "Top")
        em.add_section_view(0, x=0.3)
        views[1].origin[1] += 0.009
        [parent, section] = em.move_drawing_view(0, 0.15, 0.3)["views"]
        assert "off_level" not in parent
        assert section["off_level"] == {
            "parent_view_index": 0,
            "along": "y",
            "delta": pytest.approx(0.009),
        }
        views[1].origin[1] = 0.1  # far off: somebody put it there
        assert "off_level" not in em.move_drawing_view(0, 0.15, 0.3)["views"][1]

    def test_a_view_gets_its_name_under_its_sizes(self):
        em, doc, views = drawing(None, "Front")
        view = views[0]
        x1, y1, x2, y2 = view.Range()
        size = SimpleNamespace(Range=lambda: (x1, y1 - 0.02, x2, y1))
        far = SimpleNamespace(Range=lambda: (x2 + 0.01, y1 - 0.09, x2 + 0.02, y1))
        doc.ActiveSheet.Dimensions = Items([size, far])
        view.SetCaptionPosition = lambda x, y: setattr(view, "caption_at", (x, y))
        view.GetCaptionPosition = lambda: view.caption_at
        view.CaptionDisplayedTextPrimary = "FRONT"
        reply = em.set_view_caption(0, "FRONT")
        assert reply["text_at"] == pytest.approx([(x1 + x2) / 2, y1 - 0.027]), reply
        assert (view.CaptionDefinitionTextPrimary, view.DisplayCaption) == ("FRONT", True)
        assert em.set_view_caption(0, "FRONT", 0.1, 0.2)["text_at"] == [0.1, 0.2]
        # A detail is drawn from another origin: the caption is asked that much further back.
        view.DrawingViewType = 5
        view.GetOrigin = lambda: ((x1 + x2) / 2 - 0.0128, (y1 + y2) / 2 - 0.0955)
        assert em.set_view_caption(0, "DETAIL B", 0.1, 0.2)["text_at"] == pytest.approx([0.1, 0.2])
        assert view.caption_at == pytest.approx((0.1 - 0.0128, 0.2 - 0.0955))
        assert em.set_view_caption(0, "")["status"] == "caption_removed"
        assert view.DisplayCaption is False

    def test_a_view_moves_by_its_middle_without_the_caption(self):
        em, _, views = drawing(None, "Top")
        bare = type(views[0]).Range

        class Captioned(View):
            def Range(self) -> Any:
                low = 0.018 if self.DisplayCaption else 0.0
                x1, y1, x2, y2 = bare(self)
                return x1, y1 - low, x2, y2

        views[0].__class__ = Captioned
        views[0].DisplayCaption = True
        em.move_drawing_view(0, 0.2, 0.25)
        assert views[0].origin == pytest.approx([0.2, 0.25]) and views[0].DisplayCaption is True

    def test_through_holes_the_line_steps(self, hole_edges):
        em, doc, views = drawing(model(circles=STEPPED), "Top")

        reply = em.add_section_view(0, holes=[1, 3])

        plane = doc.link.planes[0]
        line = [tuple(p) for p in reply["cut_points"]]
        assert plane.lines == [(*a, *b) for a, b in zip(line, line[1:], strict=False)]
        assert [round(p[0], 4) for p in line] == [0.17, 0.17, 0.13, 0.13]
        assert line[0][1] < 0.28 < line[1][1] == line[2][1] < 0.32 < line[3][1]
        assert reply["holes"] == [1, 3]
        cut = em.get_section_cuts(0)["section_cuts"][0]
        assert cut["cut_points"] == [list(p) for p in line]

    def test_a_hole_it_does_not_have(self, hole_edges):
        em, doc, _ = drawing(model(circles=STEPPED), "Top")
        assert "no hole [9]" in em.add_section_view(0, holes=[9])["error"]
        assert "straight" in em.add_section_view(0, holes=[1], section_type=1)["error"]
        assert not doc.link.planes

    def test_without_room_in_line_it_is_released_and_put_elsewhere(self):
        em, doc, views = drawing(model((0.3, 0.2, 0.1)), "Top", "Front")
        views[0].SetOrigin(0.25, 0.3)
        views[1].SetOrigin(0.25, 0.1)

        reply = em.add_section_view(0, "horizontal")

        doc.SelectSet.Add.assert_called_once_with(views[2])
        views.Unalign.assert_called_once_with()
        assert "stands elsewhere" in reply["note"] and "overlaps" not in reply

    @pytest.mark.parametrize("scale", [None, 0.5])
    def test_a_smaller_section_leaves_its_parent_as_it_was(self, scale):
        """The parent shrank along: the next cut, at places read before, missed its holes."""
        em, doc, views = drawing(model((0.3, 0.2, 0.1)), "Top", "Front", "Isometric")
        views[0].SetOrigin(0.25, 0.3)
        views[1].SetOrigin(0.25, 0.1)

        reply = em.add_section_view(0, "horizontal", scale=scale)

        assert reply["scale"] < 1 and views[0].ScaleFactor == 1.0, reply

    def test_bad_input(self):
        em, _, _ = drawing()
        assert "Invalid cut" in em.add_section_view(0, "diagonal")["error"]
        assert "Invalid section_type" in em.add_section_view(0, section_type=5)["error"]


class TestBrokenOutSection:
    def test_half_way_into_the_model_by_default(self):
        """The depth comes from the other view: the plate is 60 mm deep behind its front."""
        em, _, views = drawing(None, "Front", "Top", scale=0.5)

        reply = em.add_broken_out_section(0)

        cut = views[0].BrokenOutSectionProfiles[0]
        assert cut.target is views[0]
        assert cut.Depth == pytest.approx(0.03)
        x, y, r = cut.Profile.Circles2d.AddByCenterRadius.call_args.args
        assert (x, y) == pytest.approx((0.15, 0.3)) and r == pytest.approx(0.005 / 3)
        assert reply["status"] == "added" and "looks the same" in reply["note"]

    def test_shown_in_another_view(self):
        em, _, views = drawing(None, "Front", "Isometric")
        reply = em.add_broken_out_section(0, 0.16, 0.301, 0.004, 0.02, target_view_index=1)
        cut = views[0].BrokenOutSectionProfiles[0]
        assert cut.target is views[1] and cut.Depth == 0.02 and reply["view_index"] == 1
        cut.Profile.Circles2d.AddByCenterRadius.assert_called_once_with(0.16, 0.301, 0.004)

    def test_the_depth_has_to_be_known(self):
        em, _, views = drawing(None, "Front")
        assert "how deep" in em.add_broken_out_section(0)["error"]
        assert not views[0].BrokenOutSectionProfiles


class TestDetailView:
    def test_twice_the_scale_of_its_parent(self):
        em, _, views = drawing(None, "Top", scale=0.5)
        reply = em.add_detail_view(0, 0.16, 0.31, 0.01)
        assert views.calls[-1] == ("AddByDetailEnvelope", 0.16, 0.31, 0.01, 1.0, 0.2, 0.2)
        assert reply["kind"] == "detail" and "overlaps" not in reply


class TestBreakLines:
    def test_the_middle_half_of_the_longer_side(self):
        em, _, views = drawing(model((0.2, 0.02, 0.02)), "Front")
        reply = em.break_drawing_view(0)
        assert views[0].BreakLinePairs[0].args == (0, pytest.approx(0.1), pytest.approx(0.2), False)
        assert reply["status"] == "broken" and reply["direction"] == "vertical"

    def test_horizontal_lines_leave_out_height(self):
        em, _, views = drawing(model((0.02, 0.02, 0.2)), "Front")
        em.break_drawing_view(0, break_from=0.31, break_to=0.29)
        assert views[0].BreakLinePairs[0].args == (1, 0.29, 0.31, False)

    def test_lines_outside_the_view_are_refused(self):
        """Solid Edge adds nothing there and says nothing."""
        em, _, views = drawing(model((0.2, 0.02, 0.02)), "Front")
        reply = em.break_drawing_view(0, "vertical", 0.01, 0.02)
        assert "inside the view" in reply["error"] and not views[0].BreakLinePairs


class TestViewsOnTheSheet:
    def test_move_is_by_the_middle(self):
        em, _, views = drawing(model(offset=(0.03, 0.0)))
        reply = em.move_drawing_view(0, 0.3, 0.2)
        assert layout.middle(tuple(reply["views"][0]["box"])) == pytest.approx((0.3, 0.2))
        assert views[0].origin == pytest.approx([0.27, 0.2])

    def test_scale_reads_back_what_the_view_holds(self):
        em, _, views = drawing()
        assert em.set_drawing_view_scale(0, 0.5)["reads_back"] == 0.5

    def test_the_list_names_the_blocks_and_old_views(self):
        em, _, views = drawing(None, "Front", "Top")
        views[1].IsUpToDate = False
        reply = em.get_drawing_views()
        assert [v.get("out_of_date") for v in reply["views"]] == [None, True]
        assert [v["what"] for v in reply["also_on_sheet"]] == ["title block", "revision block"]

    def test_only_working_sheets_count(self):
        """Sheets also holds a background per paper size, and the 2D model."""
        em, doc, _ = drawing()
        assert em.add_draft_sheet()["sheet_index"] == 1
        assert doc.active.Name == "Sheet2"
        assert em.activate_sheet(2)["error"].endswith("Count: 2")
        assert em.activate_sheet(1)["sheet_name"] == "Sheet2"


class TestDimensions:
    @pytest.mark.parametrize("plus", [1, -1])
    def test_the_overall_size_stands_outside_the_view(self, plus, monkeypatch):
        monkeypatch.setattr(Dimension, "plus", plus)
        em, doc, _ = drawing(None, "Top", scale=0.5)

        reply = em.add_overall_dimensions(0)

        assert reply["overall_width"] == pytest.approx(0.1)
        assert reply["overall_height"] == pytest.approx(0.06)
        width, height = doc.active.Dimensions
        box = (0.125, 0.285)
        assert width.Range()[1] == pytest.approx(box[1] - 0.016)
        assert height.Range()[0] == pytest.approx(box[0] - 0.016)

    def test_the_line_starts_at_the_nearest_of_equal_edges(self):
        """Each side of the plate is a whole edge: take its lower or left end."""
        _, _, views = drawing(None, "Top")
        points = [point for _, point in outermost_points(views[0]) or []]
        assert points == [
            pytest.approx(p) for p in ((0.1, 0.27), (0.2, 0.27), (0.1, 0.27), (0.1, 0.33))
        ]

    def test_a_round_part_is_measured_across(self):
        em, doc, views = drawing(model((0.08, 0.08, 0.01), circles=[(0, 0, 0.04)]), "Top")
        views[0].DVLines2d.clear()
        assert em.add_overall_dimensions(0)["overall_width"] == pytest.approx(0.08)

    def test_a_broken_view_is_refused(self):
        em, doc, views = drawing()
        views[0].IsBroken = True
        assert "unbreak" in em.add_overall_dimensions(0)["error"]
        assert not doc.active.Dimensions

    @pytest.mark.parametrize(
        ("direction", "value"), [("horizontal", 0.08), ("vertical", 0.04), ("aligned", 0.0894427)]
    )
    def test_between_two_holes_at_any_scale(self, direction, value):
        """The drawn element with sheet coordinates measured between two wrong points."""
        holes = [(-0.04, -0.02, 0.0033), (0.04, 0.02, 0.0033)]
        em, doc, views = drawing(model(circles=holes), "Top", scale=0.5)

        reply = em.add_dimension(0.1301, 0.2901, 0.1699, 0.31, direction=direction)

        assert reply["value"] == pytest.approx(value, abs=1e-6)
        dimension = doc.active.Dimensions[0]
        assert dimension.first == (views[0].DVCircles2d[0].Reference, 0.13, 0.29)
        assert reply["attached_to"][0]["radius"] == 0.0033

    def test_twice_the_same_point(self):
        em, doc, _ = drawing(None, "Top")
        assert "same point" in em.add_dimension(0.1, 0.27, 0.1001, 0.27)["error"]
        assert not doc.active.Dimensions

    def test_an_ordinate_names_the_place_of_its_text(self):
        """Without one Solid Edge measured 0, whatever the points."""
        em, doc, _ = drawing(None, "Top")
        doc.active.Dimensions = dims = MagicMock(Count=0)
        dims.AddCoordinateEx.return_value = 0.1

        reply = em.add_ordinate_dimension(0.1, 0.27, 0.2, 0.27)

        zero = dims.AddCoordinateOriginEx.call_args.args
        assert zero[1:] == pytest.approx((0.1, 0.27, 0.0, True, 0.1, 0.254, 0.0))
        measured = dims.AddCoordinateEx.call_args.args
        assert measured[0] is dims.AddCoordinateOriginEx.return_value
        assert measured[2:] == pytest.approx((0.2, 0.27, 0.0, True, 0.2, 0.254, 0.0))
        assert reply["value"] == 0.1
        em.add_ordinate_dimension(0.1, 0.27, 0.1, 0.33, direction="vertical")
        assert dims.AddCoordinateEx.call_args.args[6:8] == pytest.approx((0.084, 0.33))

    def test_a_centre_mark_sits_on_the_hole(self):
        em, doc, views = drawing(model(circles=[(0, 0, 0.01)]), "Top")
        doc.active.CenterMarks = marks = MagicMock()
        assert em.add_center_mark(0.151, 0.3)["position"] == [0.15, 0.3]
        marks.AddByCenter.assert_called_once_with(
            views[0].DVCircles2d[0].Reference, 0.15, 0.3, 0.0, True
        )
        em.add_center_mark(0.4, 0.1)
        marks.Add.assert_called_once_with(0.4, 0.1, 0)


HOLES = [(0.04, 0.02, 0.0033), (-0.04, 0.02, 0.0033), (0, 0, 0.01), (0, 0, 0.015), (0.02, 0, 0.002)]


@pytest.fixture
def hole_edges(monkeypatch):
    """Edges 1 to 4 bound a hole; edge 5 is the rim of a pin."""
    monkeypatch.setattr(_tables, "_hole_edges", lambda model: {1, 2, 3, 4})
    kinds = {
        1: Hole("THRU", ["\u00d86.6 THRU"]),
        2: Hole("CSK", ["\u00d86.6 THRU", "CSK \u00d813 x 90\u00b0 FAR SIDE"]),
        3: Hole("BLIND", ["\u00d820 x 5 DEEP"]),
    }
    reader = MagicMock()
    reader.return_value.about.side_effect = kinds.get
    monkeypatch.setattr(_tables, "Reader", reader)
    return kinds


def test_the_edges_of_a_pin_are_not_those_of_a_hole(monkeypatch):
    def face(*edges: int) -> Any:
        return SimpleNamespace(Edges=Items(SimpleNamespace(ID=e) for e in edges))

    round_faces = [
        (face(1, 2), SimpleNamespace(hole=True), None),
        (face(5), SimpleNamespace(hole=False), None),
    ]
    monkeypatch.setattr(_tables.arrange, "_round_faces", lambda model, matrix: round_faces)
    assert _tables._hole_edges("the part") == {1, 2}


class TestHoleTable:
    def _doc(self, *views: str) -> Any:
        em, doc, drawn = drawing(model(circles=HOLES), *views)

        def add(settings: str, kind: int) -> Table:
            assert (settings, kind) == ("", 1)
            table = Table(doc.active, (0.105, 0.05), ["Hole", "X", "Y", "Size"])
            table.draft = doc  # type: ignore[attr-defined]
            doc.HoleTables2.append(table)
            table.Delete = lambda: doc.HoleTables2.remove(table)  # type: ignore[attr-defined]
            return table

        doc.HoleTables2.Add = add
        return em, doc, drawn

    def test_real_holes_only_top_row_first_from_the_corner(self, hole_edges):
        em, doc, views = self._doc("Top")

        reply = em.create_hole_table(0)

        assert reply["status"] == "created" and reply["row_count"] == 3, reply
        table = doc.HoleTables2[0]
        circles = views[0].DVCircles2d
        assert table.holes == [(circles[1], 1), (circles[0], 1), (circles[2], 1)]
        line, end = table.origin
        assert line.ends[end] == pytest.approx((-0.05, -0.03))
        assert reply["measured_from"] == "the lower left corner of the view"
        assert reply["stepped_holes"] == [{"diameter": 0.02, "also": [0.03]}]
        columns = ["Hole", "X", "Y", "Size", "Type", "Callout"]
        assert list(reply["rows"][0]) == columns, "no hidden columns"
        assert "warning" not in reply

    def test_it_stands_on_a_free_spot(self, hole_edges):
        em, doc, _ = self._doc("Top")
        em.create_hole_table(0)
        [box] = layout.table_boxes(doc.HoleTables2[0], "Sheet1")
        others = [t for t in layout.occupied(doc, doc.active) if t[0] != "hole table"]
        assert not layout.covered_by(box, others) and layout.inside_frame(box, doc.active)

    def test_an_update_says_what_the_table_holds_now(self, hole_edges):
        em, doc, _ = self._doc("Top")
        rows = em.create_hole_table(0)["rows"]
        doc.UpdateAll = lambda force: None  # type: ignore[attr-defined]
        assert em.update_all_views()["tables"] == [{"rows": rows}] and rows

    def test_each_hole_has_its_type_and_full_callout(self, hole_edges):
        em, doc, _ = self._doc("Top")
        rows = em.create_hole_table(0)["rows"]
        assert [row["Type"] for row in rows] == ["CSK", "THRU", "BLIND"]
        assert rows[0]["Callout"] == "\u00d86.6 THRU, CSK \u00d813 x 90\u00b0 FAR SIDE"
        table = doc.HoleTables2[0]
        assert table.Cell(1, 7).value.count("\r") == 1, "two lines in the cell"
        assert table.Columns[6].Width > table.Columns[5].Width > 0.01
        assert table.Columns[4].Width == 0.0, "a hidden column stays hidden"

    def test_an_update_follows_the_model_and_keeps_what_a_person_added(self, hole_edges):
        em, doc, _ = self._doc("Top")
        em.create_hole_table(0)
        table = doc.HoleTables2[0]
        table.Cell(2, 7).value += "\rM8 LATER"
        hole_edges[2] = Hole("THRU", ["\u00d86.61 THRU"])
        doc.UpdateAll = lambda force: None  # type: ignore[attr-defined]
        [told] = em.update_all_views()["tables"]
        assert [told["rows"][0][k] for k in ("Type", "Callout")] == ["THRU", "\u00d86.61 THRU"]
        assert told["rows"][1]["Callout"].endswith("M8 LATER")
        assert len(table.Columns) == 7, "the columns are not added twice"

    def test_a_row_of_another_size_gets_no_type(self, hole_edges, monkeypatch):
        """The rows and the holes are two lists: better no type than that of another hole."""
        em, doc, _ = self._doc("Top")
        real = Table.GetHoles
        monkeypatch.setattr(Table, "GetHoles", lambda self, kind: real(self, kind)[::-1])
        reply = em.create_hole_table(0)
        assert reply["rows_without_type"] == ["1", "3"]
        assert reply["rows"][0]["Type"] == ""

    def test_on_a_new_sheet_the_origin_mark_stays_with_the_view(self, hole_edges, monkeypatch):
        em, doc, _ = self._doc("Top")
        real = layout.free_spot
        monkeypatch.setattr(
            layout,
            "free_spot",
            lambda size, sheet, *a: sheet.Name != "Sheet1" and real(size, sheet, *a) or None,
        )
        reply = em.create_hole_table(0)
        assert reply["sheet_name"] == "Sheet2" and "new sheet" in reply["note"], reply
        assert "numbers are on Sheet1" in reply["note"]
        [table] = doc.HoleTables2
        assert table.sheet.Name == "Sheet2" and table.origin_on == "Sheet1"

    def test_or_where_asked(self, hole_edges):
        em, doc, _ = self._doc("Top")
        assert em.create_hole_table(0, 0.3, 0.2)["box"] == pytest.approx([0.3, 0.15, 0.405, 0.2])

    def test_a_part_without_a_corner_measures_from_a_hole(self, hole_edges):
        em, doc, views = self._doc("Top")
        views[0].DVLines2d.clear()
        reply = em.create_hole_table(0)
        assert doc.HoleTables2[0].origin == (views[0].DVCircles2d[2], 0)
        assert "middle of the hole" in reply["measured_from"]

    def test_a_view_without_holes_and_an_assembly(self, hole_edges):
        em, doc, _ = self._doc("Front")
        assert "No hole" in em.create_hole_table(0)["error"]
        doc.link.FileName = "C:/w/a.asm"
        assert "per part" in em.create_hole_table(0)["error"]
        assert not doc.HoleTables2

    def test_a_hole_that_is_refused_leaves_no_half_table(self, hole_edges, monkeypatch):
        em, doc, _ = self._doc("Top")
        monkeypatch.setattr(Table, "AddHole", MagicMock(side_effect=Exception("no")))
        assert "error" in em.create_hole_table(0) and not doc.HoleTables2

    def test_holes_can_be_asked_for(self, hole_edges):
        em, _, views = self._doc("Top")
        holes = em.get_view_holes(0)["holes"]
        assert holes[0] == {
            "number": 1,
            "center": [pytest.approx(0.11), 0.32],
            "diameter": 0.0066,
            "also": [],
            "radius_on_sheet": 0.0033,
        }
        views[0].ScaleFactor = 0.5  # the middle is on the sheet, so its size there is needed too
        assert em.get_view_holes(0)["holes"][0]["radius_on_sheet"] == 0.00165


class TestPartsList:
    def _doc(self, height: float = 0.05, *views: str) -> Any:
        em, doc, drawn = drawing(model(name="C:/w/a.asm"), *(views or ("Front", "Isometric")))
        doc.added = []

        def add(*args: Any) -> Table:
            table = Table(doc.active, (0.14, height), ["Item Number", "Quantity"])
            table.cells = [["1", "2"], ["2*", "1"]]
            table.Delete = lambda: doc.PartsLists.remove(table)  # type: ignore[attr-defined]
            doc.PartsLists.append(table)
            doc.added.append(args)
            if args[2]:
                balloon = SimpleNamespace(Range=lambda: (0.3, 0.2, 0.31, 0.21))
                balloon.Delete = lambda: doc.sheets[0].Balloons.remove(balloon)
                doc.sheets[0].Balloons.append(balloon)
            return table

        doc.PartsLists.Add = add
        return em, doc, drawn

    def test_balloons_on_the_isometric_view_and_what_has_none(self):
        em, doc, views = self._doc()
        reply = em.create_parts_list()
        assert doc.added == [(views[1], "", 1, 1)]
        assert reply["balloons_added"] == 1 and reply["row_count"] == 2
        assert reply["rows_without_balloon"] == [{"Item Number": "2*", "Quantity": "1"}]

    def test_another_view_and_no_balloons(self):
        em, doc, views = self._doc()
        reply = em.create_parts_list(auto_balloon=False, view_index=0)
        assert doc.added == [(views[0], "", 0, 1)] and "rows_without_balloon" not in reply
        assert "Invalid view" in em.create_parts_list(view_index=9)["error"]

    def test_no_room_puts_it_on_a_new_sheet_with_one_set_of_balloons(self):
        em, doc, _ = self._doc(0.35, "Front", "Top", "Isometric")
        reply = em.create_parts_list()
        assert reply["sheet_name"] == "Sheet2" and "new sheet" in reply["note"]
        assert len(doc.PartsLists) == 1 and len(doc.sheets[0].Balloons) == 1
        assert doc.active.Name == "Sheet1", "back to where the caller was"

    def test_no_views(self):
        assert "No drawing views" in manager(Draft()).create_parts_list()["error"]


class TestExportADrawing:
    def _export(self, tmp_path: Any, doc: Any, write: bytes = b"/Type /Page /Type /Pages") -> Any:
        em = manager(doc)
        app = em.doc_manager.connection.get_application.return_value
        app.GetGlobalParameter.return_value = 0
        seen: list[Any] = []

        def save(path: str) -> None:
            seen.append([c.args for c in app.SetGlobalParameter.call_args_list])
            with open(path, "wb") as out:
                out.write(write)

        doc.SaveCopyAs = save
        return em, app, seen

    def test_a_pdf_holds_every_sheet_and_the_option_is_put_back(self, tmp_path):
        _, doc, _ = drawing()
        em, app, seen = self._export(tmp_path, doc)

        reply = em.export_to_pdf(str(tmp_path / "a"))

        assert reply["pages"] == 1 and reply["sheet_count"] == 1 and "warning" not in reply
        assert seen == [[(172, 1)]]
        assert app.SetGlobalParameter.call_args.args == (172, 0)

    def test_the_option_is_put_back_after_a_failure(self, tmp_path):
        _, doc, _ = drawing()
        em, app, _ = self._export(tmp_path, doc)
        doc.SaveCopyAs = MagicMock(side_effect=Exception("disk"))
        assert "error" in em.export_to_pdf(str(tmp_path / "a.pdf"))
        assert app.SetGlobalParameter.call_args.args == (172, 0)

    def test_a_drawing_never_saved_prints_an_error_so_it_is_refused(self, tmp_path):
        _, doc, _ = drawing()
        doc.Path = ""
        em, _, seen = self._export(tmp_path, doc)
        assert "Save the drawing first" in em.export_to_pdf(str(tmp_path / "a.pdf"))["error"]
        assert not seen

    def test_views_older_than_the_model_are_named(self, tmp_path):
        _, doc, views = drawing()
        views[0].IsUpToDate = False
        em, _, _ = self._export(tmp_path, doc)
        assert "Sheet1: view 0" in em.export_to_dwg(str(tmp_path / "a"))["warning"]

    def test_dwg_is_for_drawings_and_leaves_the_pdf_option_alone(self, tmp_path):
        _, doc, _ = drawing()
        em, app, _ = self._export(tmp_path, doc)
        assert em.export_to_dwg(str(tmp_path / "a"))["path"].endswith("a.dwg")
        app.SetGlobalParameter.assert_not_called()
        doc.Type = DocumentTypeConstants.igPartDocument
        assert "Only a drawing" in em.export_to_dwg(str(tmp_path / "b.dwg"))["error"]

    def test_an_existing_file_is_kept(self, tmp_path):
        _, doc, _ = drawing()
        em, _, seen = self._export(tmp_path, doc)
        (tmp_path / "a.dwg").write_bytes(b"mine")
        assert "error" in em.export_to_dwg(str(tmp_path / "a.dwg"))
        assert not seen and (tmp_path / "a.dwg").read_bytes() == b"mine"

    def test_nothing_written_is_an_error(self, tmp_path):
        _, doc, _ = drawing()
        em, _, _ = self._export(tmp_path, doc)
        doc.SaveCopyAs = lambda path: None
        assert "wrote no DWG" in em.export_to_dwg(str(tmp_path / "a.dwg"))["error"]

    def test_the_picture_of_a_drawing_shows_the_whole_sheet(self, tmp_path):
        """The window has no View, and plain Fit leaves the edges of the sheet out."""
        _, doc, _ = drawing()
        window = MagicMock(
            spec=["Fit", "FitEx", "SaveAsImage", "Zoom", "UsableWidth", "UsableHeight"]
        )
        window.Zoom, window.UsableWidth, window.UsableHeight = 40.0, 1131, 492
        window.SaveAsImage.side_effect = lambda *_: zooms.append(window.Zoom)
        zooms: list[float] = []
        doc.Windows = Items([window])
        path = str(tmp_path / "a.png")
        assert manager(doc).capture_screenshot(path, 1200, 720)["dimensions"] == [1200, 720]
        window.FitEx.assert_called_with(1)
        window.SaveAsImage.assert_called_once_with(path, 1200, 720)
        # A wide low window: the sheet was fitted to its height, the picture has room for more.
        width, height = layout.sheet_size(doc.ActiveSheet)
        assert zooms == [
            pytest.approx(40 * min(1131 / width, 1131 * 0.6 / height) / (492 / height))
        ]
        assert window.FitEx.call_count == 2, "the window shows the whole sheet again"
