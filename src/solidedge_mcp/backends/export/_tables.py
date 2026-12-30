"""Tables on a draft sheet: the parts list with its balloons, and the hole table."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from solidedge_mcp.backends.errors import error_result

from .. import arrange
from ..comutil import com_get, late_bound
from ..constants import HoleTableType, KeypointIndexConstants
from ..features._base import verifies_collection_growth
from ..logging import get_logger
from . import _sheet_layout as layout
from ._drawing import orientation_name
from ._hole_types import Reader
from ._size_places import clear_zero_mark

_logger = get_logger(__name__)

_IDENTITY = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
_VISIBLE_EDGE = 1  # EdgeType of a line or curve drawn solid
_SAME_SPOT = 1e-5


def _items(collection: Any) -> list[Any]:
    return [collection.Item(i) for i in range(1, int(com_get(collection, "Count", 0) or 0) + 1)]


def _table_rows(table: Any) -> list[dict[str, str]]:
    """The cells a reader sees, one dict per row, by the heading of the column."""
    shown = [
        (at, str(column.Header))
        for at, column in enumerate(_items(table.Columns), start=1)
        if float(com_get(column, "Width", 1.0) or 0.0) > 0
    ]
    return [
        {
            header: ", ".join(str(table.Cell(row, at).value or "").split("\r")).strip()
            for at, header in shown
        }
        for row in range(1, int(table.Rows.Count) + 1)
    ]


def _hole_edges(model: Any) -> set[int]:
    """The edge IDs of a part that bound a hole, so not those of a pin or a rim."""
    return {
        int(edge.ID)
        for face, found, _ in arrange._round_faces(model, _IDENTITY)
        if found.hole
        for edge in _items(face.Edges)
    }


def holes_in(view: Any) -> list[dict[str, Any]]:
    """The holes seen from the front in a view of one part: one entry per middle.

    A counterbore is several circles around one middle: the smallest is the
    hole, the others are named in ``also``. ``circle`` is the drawn element.
    """
    edges = _hole_edges(view.ModelLink.ModelDocument)
    found: list[dict[str, Any]] = []
    for circle in _items(view.DVCircles2d):
        if com_get(circle, "EdgeType", _VISIBLE_EDGE) != _VISIBLE_EDGE:
            continue
        if int(view.GetEdgeOrFaceID(circle)[0]) not in edges:
            continue
        x, y = view.ViewToSheet(*circle.GetCenterPoint())
        found.append(
            {"circle": circle, "center": [float(x), float(y)], "diameter": 2 * float(circle.Radius)}
        )
    holes: list[dict[str, Any]] = []
    for each in sorted(found, key=lambda h: h["diameter"]):
        for hole in holes:
            if math.dist(hole["center"], each["center"]) < _SAME_SPOT:
                if each["diameter"] - max([hole["diameter"], *hole["also"]]) > _SAME_SPOT:
                    hole["also"].append(each["diameter"])
                break
        else:
            holes.append({**each, "also": []})
    # Top row first, each row from left to right, the way a person numbers them.
    return sorted(holes, key=lambda h: (-round(h["center"][1], 4), h["center"][0]))


#: The columns of a hole table that this server fills: Solid Edge has no word for either of a
#: hole that was not made with its own hole command, so of none in an imported part.
_TYPE, _CALLOUT = "Type", "Callout"
_LETTER, _MARGINS = 0.0019, 0.005  # what a letter and both margins of a cell take


def fill_hole_types(table: Any) -> list[str]:
    """Write what kind of hole each row is, read from the solid. Returns the rows left empty.

    A cell that still holds what is true is left alone, so what a person added to it stays.
    """
    at = {str(column.Header): n for n, column in enumerate(_items(table.Columns), start=1)}
    new = _CALLOUT not in at
    for name in (_TYPE, _CALLOUT):
        if name not in at:
            count = int(table.Columns.Count)
            table.Columns.Add(count, True)
            at[name] = count + 1
            table.Columns.Item(count + 1).Header = name
    readers: dict[str, Reader] = {}
    unread: list[str] = []
    size = next((n for name, n in at.items() if name.lower().startswith("size")), 0)
    for row, reference in enumerate(table.GetHoles(0), start=1):
        circle = late_bound(reference).Object
        view = late_bound(late_bound(reference).Parent)
        written = (
            re.search(r"\d*[.,]?\d+", str(table.Cell(row, size).value or "")) if size else None
        )
        shown = float(written[0].replace(",", ".")) if written else 0.0
        across = 2 * float(circle.Radius)
        inch = abs(shown * 0.0254 - across) < 2e-5 * 25.4
        if not inch and abs(shown / 1000 - across) > 2e-5:
            unread.append(str(row))  # not the hole of this row, or a unit we do not know
            continue
        name = str(view.Name)
        if name not in readers:
            model = view.ModelLink.ModelDocument
            readers[name] = Reader(model, view.ViewOrientation()[:3], inch)
        hole = readers[name].about(int(view.GetEdgeOrFaceID(circle)[0]))
        if hole is None:
            unread.append(str(row))
            continue
        callout = "\r".join(hole.lines)
        if callout not in str(table.Cell(row, at[_CALLOUT]).value or ""):
            table.Cell(row, at[_TYPE]).value = hole.kind
            table.Cell(row, at[_CALLOUT]).value = callout
    # A table just made gets all its columns to measure: Solid Edge makes them wide.
    for name, n in at.items():
        column = table.Columns.Item(n)
        if name not in (_TYPE, _CALLOUT) and not (new and com_get(column, "Width", 0.0)):
            continue
        cells = [str(table.Cell(r, n).value or "") for r in range(1, int(table.Rows.Count) + 1)]
        longest = max(len(line) for cell in [name, *cells] for line in cell.split("\r"))
        column.Width = _MARGINS + _LETTER * longest
    table.Update()
    return unread


def _corner(view: Any) -> tuple[Any, int] | None:
    """The line, and which end of it, at the lower left corner of a view."""
    box = layout.drawn_box(view)
    for line in _items(view.DVLines2d) if box else []:
        for end, point in (
            (KeypointIndexConstants.igLineStart, line.GetStartPoint()),
            (KeypointIndexConstants.igLineEnd, line.GetEndPoint()),
        ):
            if box and math.dist(view.ViewToSheet(*point), box[:2]) < 10 * _SAME_SPOT:
                return line, end
    return None


class TablesMixin:
    """Mixin providing the parts list and the hole table."""

    def _put_table(
        self, doc: Any, build: Callable[[], Any], x: float | None, y: float | None
    ) -> tuple[Any, dict[str, Any]]:
        """Make a table and give it a place: where asked, a free spot, or a new sheet.

        A table lands on the active sheet at a corner of its own choosing, over
        the frame. Its origin is its top left corner.
        """
        sheet = doc.ActiveSheet
        taken_before = layout.occupied(doc, sheet)
        balloons_before = sheet.Balloons.Count
        table = build()

        def size() -> layout.Point:
            page = table.Pages.Item(1)
            return float(page.Width), float(page.Height)

        width, height = size()
        info: dict[str, Any] = {"sheet_name": sheet.Name}
        if x is None or y is None:
            taken = taken_before + [
                ("balloon", box)
                for item in _items(sheet.Balloons)[balloons_before:]
                if (box := layout.range_of(item))
            ]
            spot = layout.free_spot((width, height), sheet, taken)
            if spot is None:
                table.Delete()
                for item in reversed(_items(sheet.Balloons)[balloons_before:]):
                    item.Delete()
                other = doc.Sheets.AddSheet()
                other.Activate()
                try:
                    table = build()
                finally:
                    info["sheet_name"] = other.Name
                width, height = size()
                spot = layout.free_spot((width, height), other, layout.occupied(doc, sheet)[:2])
                sheet.Activate()
                info["note"] = (
                    f"There was no room for the table on {sheet.Name}, so it is on a new sheet, "
                    f"{other.Name}, with nothing else on it. The view and its numbers are on "
                    f"{sheet.Name}."
                )
            if spot is None:  # longer than a whole sheet
                spot = (layout.sheet_size(sheet)[0] / 2, layout.sheet_size(sheet)[1] / 2)
                info["note"] = "The table is larger than the sheet: use a larger template."
            x, y = spot[0] - width / 2, spot[1] + height / 2
        table.SetOrigin(x, y)
        info["box"] = [x, y - height, x + width, y]
        return table, info

    @verifies_collection_growth("PartsLists")
    def create_parts_list(
        self,
        auto_balloon: bool = True,
        x: float | None = None,
        y: float | None = None,
        view_index: int | None = None,
        saved_settings: str = "",
    ) -> dict[str, Any]:
        """
        Create a parts list, with balloons on one view, on the active draft sheet.

        ``PartsLists.Add(DrawingView, SavedSettings, AutoBalloon,
        CreatePartsList)``; PartsLists is on the document, not on the sheet.

        Args:
            auto_balloon: Whether to put balloons on the view
            x: Left edge of the table on the sheet (meters). None: a free spot.
            y: Top edge of the table on the sheet (meters)
            view_index: 0-based index of the view that gets the balloons. None:
                the isometric view, or else the first.
            saved_settings: Name of a saved parts list style

        Returns:
            Dict with status, the rows, and which rows have no balloon
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc)
            if err:
                return err
            views = layout.views_on(doc.ActiveSheet)
            if not views:
                return {"error": "No drawing views on active sheet. Add a view first."}
            if view_index is None:
                names = [orientation_name(view) for view in views]
                view_index = names.index("Isometric") if "Isometric" in names else 0
            if not 0 <= view_index < len(views):
                return {"error": f"Invalid view index: {view_index}. Count: {len(views)}"}
            sheet = doc.ActiveSheet
            before = sheet.Balloons.Count
            table, info = self._put_table(
                doc,
                lambda: doc.PartsLists.Add(
                    views[view_index], saved_settings, 1 if auto_balloon else 0, 1
                ),
                x,
                y,
            )
            rows = _table_rows(table)
            result: dict[str, Any] = {
                "status": "created",
                "type": "parts_list",
                "view_index": view_index,
                "row_count": len(rows),
                "rows": rows,
                "balloons_added": sheet.Balloons.Count - before,
                **info,
            }
            # Solid Edge marks an item it could not balloon with a star.
            hidden = [row for row in rows if any(v.endswith("*") for v in list(row.values())[:1])]
            if auto_balloon and hidden:
                result["rows_without_balloon"] = hidden
                result["balloon_note"] = (
                    "The parts of the rows marked * cannot be seen in this view, so they have no "
                    "balloon."
                )
            return result
        except Exception as e:
            return error_result(e)

    @verifies_collection_growth("HoleTables2")
    def create_hole_table(
        self, view_index: int = 0, x: float | None = None, y: float | None = None
    ) -> dict[str, Any]:
        """
        Create a table of the holes seen in a view of one part, with their places.

        ``HoleTables2.Add(SavedSettings, igByUserSelection)``, then an origin
        and each hole's circle, and two columns of our own: the type of each hole
        and its full callout, read from the solid. Every element goes in as its ``Reference``; the
        drawn element itself is refused. Asked to find the holes on its own,
        Solid Edge finds only holes made with its hole command: none in a part
        that came from another system.

        Args:
            view_index: 0-based index of the view the holes are seen in from the front
            x: Left edge of the table on the sheet (meters). None: a free spot.
            y: Top edge of the table on the sheet (meters)

        Returns:
            Dict with status, the rows and where X and Y are measured from
        """
        try:
            doc, _, view, err = self._view_at(view_index)
            if err:
                return err
            holes, err = self._holes_or_why(view, view_index)
            if err:
                return err
            corner = _corner(view)
            if corner:
                start, key = corner
                origin = "the lower left corner of the view"
            else:
                box = layout.drawn_box(view)
                centre = layout.middle(box) if box else (0.0, 0.0)
                middle = min(holes, key=lambda h: math.dist(h["center"], centre))
                start, key = middle["circle"], KeypointIndexConstants.igCircleCenter
                origin = "the middle of the hole nearest to the middle of the view"

            home = doc.ActiveSheet
            unread: list[str] = []

            def build() -> Any:
                table = doc.HoleTables2.Add("", HoleTableType.igByUserSelection)
                try:
                    home.Activate()  # the origin mark lands on the active sheet
                    marks_before = int(com_get(com_get(home, "Dimensions"), "Count", 0) or 0)
                    table.AddNewXYoriginEx(start.Reference, key)
                    if corner:
                        for mark in _items(com_get(home, "Dimensions"))[marks_before:]:
                            clear_zero_mark(mark)
                    for hole in holes:
                        table.AddHole(hole["circle"].Reference, 1)
                    table.Update()
                    unread[:] = fill_hole_types(table)
                except Exception:
                    table.Delete()  # leave no half table on the sheet
                    raise
                return table

            table, info = self._put_table(doc, build, x, y)
            rows = _table_rows(table)
            result: dict[str, Any] = {
                "status": "created",
                "type": "hole_table",
                "view_index": view_index,
                "measured_from": origin,
                "row_count": len(rows),
                "rows": rows,
                **info,
            }
            stepped = [h for h in holes if h["also"]]
            if stepped:
                result["stepped_holes"] = [
                    {"diameter": h["diameter"], "also": h["also"]} for h in stepped
                ]
            if unread:
                result["rows_without_type"] = unread
            if len(rows) != len(holes):
                result["warning"] = f"The view shows {len(holes)} holes and the table {len(rows)}."
            return result
        except Exception as e:
            return error_result(e)

    def _holes_or_why(
        self, view: Any, view_index: int
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        source = str(com_get(com_get(view, "ModelLink"), "FileName", ""))
        if source.lower().endswith(".asm"):
            return [], {
                "error": "This view shows an assembly. Holes are listed per part: make a drawing "
                "of the part.",
                "view_index": view_index,
            }
        holes = holes_in(view)
        if not holes:
            return [], {
                "error": "No hole is seen from the front in this view. Use a view that looks "
                "straight into the holes.",
                "view_index": view_index,
            }
        return holes, None

    def get_view_holes(self, view_index: int = 0) -> dict[str, Any]:
        """The holes seen from the front in a view: middle on the sheet, true diameter."""
        try:
            _, _, view, err = self._view_at(view_index)
            if err:
                return err
            holes, err = self._holes_or_why(view, view_index)
            if err:
                return err
            return {
                "status": "ok",
                "view_index": view_index,
                "count": len(holes),
                "holes": [
                    {
                        "number": n,
                        **{k: v for k, v in h.items() if k != "circle"},
                        "radius_on_sheet": h["diameter"] / 2 * float(view.ScaleFactor),
                    }
                    for n, h in enumerate(holes, 1)
                ],
            }
        except Exception as e:
            return error_result(e)
