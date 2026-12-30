"""Drawing creation, sheet management, and drawing view creation operations."""

import contextlib
import math
import os
from typing import Any

from solidedge_mcp.backends.errors import describe_exception, error_result

from ..comutil import late_bound, name_author
from ..constants import (
    DocumentTypeConstants,
    DrawingViewTypeConstants,
    FoldTypeConstants,
    PartDrawingViewTypeConstants,
    SheetSectionTypeConstants,
    ViewOrientationConstants,
)
from ..features._base import verifies_collection_growth
from ..logging import get_logger
from ..value_units import dimension_units
from ..variants import path_to_draw
from . import _sheet_layout as layout
from ._base import NOT_A_DRAFT, com_get
from ._sheet_layout import GAP, SCALES, Box
from ._size_places import Sheet

_logger = get_logger(__name__)

#: constant.tlb > ViewOrientationConstants values accepted by the DrawingViews
#: Add* methods and by DrawingView.SetViewOrientationStandard, keyed by the
#: names this server exposes. This is the one mapping; three copies of it had
#: drifted onto a set of values Solid Edge does not use.
VIEW_ORIENTATIONS: dict[str, int] = {
    "Front": ViewOrientationConstants.igFrontView,
    "Back": ViewOrientationConstants.igBackView,
    "Top": ViewOrientationConstants.igTopView,
    "Bottom": ViewOrientationConstants.igBottomView,
    "Right": ViewOrientationConstants.igRightView,
    "Left": ViewOrientationConstants.igLeftView,
    "Isometric": ViewOrientationConstants.igTopFrontRightView,
    "Iso": ViewOrientationConstants.igTopFrontRightView,
}


#: The method that draws each kind of model, by the file it is saved in.
_VIEW_METHODS: dict[str, str] = {
    ".par": "AddPartView",
    ".psm": "AddSheetMetalView",
    ".pwd": "AddWeldmentView",
    ".asm": "AddAssemblyView",
}

#: Which way to fold from a front view, in a first angle drawing; a third angle
#: sheet needs the opposite one. What came out is read back, not assumed.
_FOLDS: dict[str, tuple[str, int, int]] = {
    "Top": ("down", FoldTypeConstants.igFoldDown, FoldTypeConstants.igFoldUp),
    "Bottom": ("up", FoldTypeConstants.igFoldUp, FoldTypeConstants.igFoldDown),
    "Left": ("right", FoldTypeConstants.igFoldRight, FoldTypeConstants.igFoldLeft),
    "Right": ("left", FoldTypeConstants.igFoldLeft, FoldTypeConstants.igFoldRight),
}
_VIEW_KINDS = {
    DrawingViewTypeConstants.igXSectionView: "section",
    DrawingViewTypeConstants.igIsoXSectionView: "section",
    DrawingViewTypeConstants.igDetailView: "detail",
}
_OPPOSITE = {"up": "down", "down": "up", "left": "right", "right": "left"}

#: A section further than this out of line with its parent view is seen to be so.
_LEVEL = 0.0005

_NO_MODEL = "No model link found. Create a drawing with create_drawing() first."


def orientation_name(view: Any) -> str | None:
    """'Front', 'Top', ... of a drawing view, or None for a section or a detail."""
    try:
        code = view.ViewOrientation()[6]
    except Exception:
        return None
    return next((name for name, value in VIEW_ORIENTATIONS.items() if value == code), None)


def _named(orientation: str) -> str | None:
    name = str(orientation).strip().capitalize()
    return "Isometric" if name == "Iso" else name if name in VIEW_ORIENTATIONS else None


def _unknown_orientation(orientation: str) -> dict[str, Any]:
    valid = ", ".join(name for name in VIEW_ORIENTATIONS if name != "Iso")
    return {"error": f"Invalid orientation: {orientation}. Valid: {valid}"}


def draw_model(
    views: Any, link: Any, code: int, scale: float, configuration: str | None = None
) -> Any:
    """Add a view of the linked model in the way its kind of file needs."""
    suffix = os.path.splitext(str(com_get(link, "FileName", "")))[1].lower()
    method = _VIEW_METHODS.get(suffix, "AddPartView")
    at = (link, code, scale, 0.2, 0.2, PartDrawingViewTypeConstants.sePartDesignedView)
    if configuration is None:
        view = getattr(views, method)(*at)
    elif method == "AddAssemblyView":
        view = views.AddAssemblyView(*at, configuration)
    else:
        view = views.AddPartViewByConfiguration(*at, configuration)
    view.Update()  # an assembly view holds nothing until then
    return view


def working_sheets(doc: Any) -> list[Any]:
    """The sheets a person sees as tabs: Sheets also holds the backgrounds and more.

    Each paper size of the template has a background sheet with its border in
    the same collection, and there is a "2D Model" sheet.
    """
    every = [doc.Sheets.Item(i) for i in range(1, int(doc.Sheets.Count) + 1)]
    return [
        sheet
        for sheet in every
        if com_get(sheet, "SectionType") not in SheetSectionTypeConstants.not_working
    ]


def beside(base: Any, side: str) -> layout.Point:
    """A point well clear of a view on one side, to fold a view to."""
    box = layout.range_of(base) or (0.2, 0.2, 0.2, 0.2)
    x, y = base.GetOrigin()
    dx, dy = box[2] - box[0] + GAP, box[3] - box[1] + GAP
    sideways = {"left": -dx, "right": dx}.get(side, 0.0)
    return float(x) + sideways, float(y) + {"down": -dy, "up": dy}.get(side, 0.0)


def out_of_date(view: Any) -> bool:
    """Whether the model changed after this view was drawn."""
    return com_get(view, "IsUpToDate") is False


def describe_view(
    index: int, view: Any, sheet: Any, taken: list[tuple[str, Box]]
) -> dict[str, Any]:
    """One view as it is on the sheet, and what is wrong with where it is."""
    scale = float(com_get(view, "ScaleFactor", 0.0) or 0.0)
    info: dict[str, Any] = {
        "view_index": index,
        "name": com_get(view, "Name"),
        "orientation": orientation_name(view),
        "scale": scale,
        "scale_text": layout.scale_text(scale),
    }
    kind = _VIEW_KINDS.get(com_get(view, "DrawingViewType"))
    if kind:
        info["kind"] = kind
    caption = com_get(view, "CaptionDisplayedTextPrimary")
    if caption and com_get(view, "DisplayCaption"):
        info["caption"] = caption
        info["box_holds_caption"] = True
    if out_of_date(view):
        info["out_of_date"] = True
    box = layout.drawn_box(view)
    if box is None:
        info["empty"] = True
        return info
    info["box"] = list(box)
    if not layout.inside_frame(box, sheet):
        info["off_sheet"] = True
    covers = layout.covered_by(
        box, [t for t in taken if t[0] not in (f"view {index}", "dimension", "balloon")]
    )
    if covers:
        info["overlaps"] = covers
    return info


def _off_level(views: list[Any]) -> dict[str, dict[str, Any]]:
    """The sections that stand beside the view they were cut from, but not in line with it."""
    found: dict[str, dict[str, Any]] = {}
    for index, parent in enumerate(views):
        planes = com_get(parent, "CuttingPlanes")
        for i in range(1, int(com_get(planes, "Count", 0) or 0) + 1):
            with contextlib.suppress(Exception):  # a line without a section yet
                plane = planes.Item(i)
                section, line = plane.SectionView, layout.cut_line(plane)
                side = 1 if abs(line[0][0] - line[1][0]) < 1e-6 else 0
                off = float(section.GetOrigin()[side]) - float(parent.GetOrigin()[side])
                box = layout.drawn_box(parent)
                same = math.isclose(section.ScaleFactor, parent.ScaleFactor, rel_tol=1e-6)
                # Further off than half its parent it was put elsewhere on purpose.
                if box and same and _LEVEL < abs(off) < (box[side + 2] - box[side]) / 2:
                    found[str(section.Name)] = {
                        "parent_view_index": index,
                        "along": "xy"[side],
                        "delta": off,
                    }
    return found


def describe_sheet(doc: Any, sheet: Any) -> dict[str, Any]:
    """Every view of a sheet, and the size of the sheet."""
    width, height = layout.sheet_size(sheet)
    taken = layout.occupied(doc, sheet)
    views = layout.views_on(sheet)
    off = _off_level(views)
    return {
        "sheet_name": com_get(sheet, "Name"),
        "width": width,
        "height": height,
        "views": [
            describe_view(i, view, sheet, taken)
            | ({"off_level": off[name]} if (name := str(com_get(view, "Name"))) in off else {})
            for i, view in enumerate(views)
        ],
    }


def finish_view(
    doc: Any,
    view: Any,
    x: float | None = None,
    y: float | None = None,
    line_up: tuple[Box, tuple[str, ...]] | None = None,
    may_shrink: bool = True,
) -> dict[str, Any]:
    """Update a view just added, give it a place, and say what it became.

    ``line_up`` is the box of the view it is aligned with and the sides to try
    there first. Without room there, or without a parent, any free spot will
    do; a view that may shrink takes a smaller standard scale if it has to.
    """
    sheet = doc.ActiveSheet
    view.Update()
    index = len(layout.views_on(sheet)) - 1
    taken = layout.occupied(doc, sheet, skip=index)
    notes: list[str] = []
    box = layout.range_of(view)
    if box is not None:
        if x is not None or y is not None:
            bare = layout.bare_range(view) or box
            now = layout.middle(bare)
            to = now[0] if x is None else x, now[1] if y is None else y
            layout.move_to(view, to, now=bare)
        elif not _place_beside(view, box, line_up, sheet, taken):
            _place_anywhere(doc, view, line_up is not None, may_shrink, sheet, taken, notes)
    info = describe_view(index, view, sheet, taken)
    if info.get("empty"):
        return {
            "error": "Solid Edge added the view but nothing is drawn in it, so it is of no use. "
            "Delete it with manage_drawing_view(action='delete').",
            "view": info,
        }
    result: dict[str, Any] = {"status": "added", **info}
    if notes:
        result["note"] = " ".join(notes)
    return result


def _place_beside(
    view: Any,
    box: Box,
    line_up: tuple[Box, tuple[str, ...]] | None,
    sheet: Any,
    taken: list[tuple[str, Box]],
) -> bool:
    if line_up is None:
        return False
    parent, sides = line_up
    size = box[2] - box[0], box[3] - box[1]
    now = layout.middle(box)
    for side in sides:
        upright = side in ("up", "down")
        spot = layout.spot_beside(size, parent, side, now[0] if upright else now[1], sheet, taken)
        if spot is not None:
            layout.move_to(view, spot, "y" if upright else "x")
            return True
    return False


def _place_anywhere(
    doc: Any,
    view: Any,
    aligned: bool,
    may_shrink: bool,
    sheet: Any,
    taken: list[tuple[str, Box]],
    notes: list[str],
) -> None:
    if aligned:
        # First of all: a new scale goes to every view it is still in line with.
        unalign(doc, sheet, view)
        notes.append("There was no room in line with its parent view, so it stands elsewhere.")
    first = float(view.ScaleFactor)
    scales = [first, *(s for s in SCALES if s < first and first / s <= 10.0 and may_shrink)]
    for scale in scales:
        if scale != first:
            view.ScaleFactor = scale
            view.Update()
        box = layout.range_of(view)
        if box is None:
            return
        spot = layout.free_spot((box[2] - box[0], box[3] - box[1]), sheet, taken)
        if spot is None:
            continue
        if scale != first:
            notes.append(
                f"It is drawn at {layout.scale_text(scale)} instead of "
                f"{layout.scale_text(first)}, because the sheet is full."
            )
        layout.move_to(view, spot)
        return
    if scales[-1] != first:
        view.ScaleFactor = first
        view.Update()
    notes.append(
        "There is no free room for it on this sheet. Give x and y, move or scale other views, "
        "or add a sheet with manage_sheet(action='add')."
    )


def unalign(doc: Any, sheet: Any, view: Any) -> None:
    """Release a view from the ones it lines up with, so that moving or scaling it leaves them."""
    selected = doc.SelectSet
    selected.RemoveAll()
    selected.Add(view)
    try:
        late_bound(sheet.DrawingViews).Unalign()
    finally:
        selected.RemoveAll()


class DrawingMixin:
    """Mixin providing drawing creation and sheet management methods."""

    @verifies_collection_growth("Documents", root="application")
    def create_drawing(
        self, template: str | None = None, views: list[str] | None = None
    ) -> dict[str, Any]:
        """
        Create a 2D drawing from the active 3D model, laid out on the sheet.

        The first view is the base; the other straight views are folded from
        it, so they line up, and isometric and back views go beside them. The
        scale is the largest standard one at which everything fits.

        Args:
            template: Drawing template path (optional)
            views: List of views to create - ['Front', 'Top', 'Right', 'Isometric']

        Returns:
            Dict with status, and every view with its scale and box
        """
        try:
            source_doc = self.doc_manager.get_active_document()
            app = self.doc_manager.connection.get_application()

            if com_get(source_doc, "Type") == DocumentTypeConstants.igDraftDocument:
                return {
                    "error": "The active document is a drawing already. Activate the model to "
                    "draw, or use add_drawing_view to add a view to this drawing."
                }
            source_path = path_to_draw(source_doc)
            if not source_path or not com_get(source_doc, "Path", source_path):
                return {
                    "error": "Active document must be saved before creating a drawing. "
                    "Use save_document() first."
                }
            if template and not os.path.exists(template):
                return {"error": f"Template not found: {template}"}

            wanted: list[str] = []
            for given in views or ["Front", "Top", "Right", "Isometric"]:
                name = _named(given)
                if name is None:
                    return _unknown_orientation(given)
                if name not in wanted:
                    wanted.append(name)

            draft = app.Documents.Add(template or "SolidEdge.DraftDocument")
            name_author(draft)
            link = draft.ModelLinks.Add(source_path)
            sheet = draft.ActiveSheet
            failed = self._lay_out(late_bound(sheet.DrawingViews), link, wanted, sheet)

            result: dict[str, Any] = {
                "status": "created",
                "type": "drawing",
                "draft_name": com_get(draft, "Name", "Draft"),
                "model_link": source_path,
                "views_requested": wanted,
                **describe_sheet(draft, sheet),
                "note": (
                    "The drawing is not saved yet. Save it as .dft before exporting: the "
                    "title block shows an error for the date until then."
                ),
            }
            if failed:
                result["views_failed"] = failed
            return result
        except Exception as e:
            return error_result(e)

    def _lay_out(self, views: Any, link: Any, wanted: list[str], sheet: Any) -> dict[str, str]:
        """Draw the wanted views and place them; return those that failed, with why."""
        trial = 0.1  # only to measure with
        failed: dict[str, str] = {}
        base = draw_model(views, link, VIEW_ORIENTATIONS[wanted[0]], trial)
        placed: dict[str, Any] = {"base": base}
        extras: list[Any] = []
        for name in wanted[1:]:
            try:
                side, view = (
                    self._fold_to(views, base, name) if wanted[0] == "Front" else ("", None)
                )
                if view is not None:
                    placed[side] = view
                else:
                    extras.append(draw_model(views, link, VIEW_ORIENTATIONS[name], trial))
            except Exception as exc:
                failed[name] = describe_exception(exc)

        def full_size(view: Any) -> layout.Point:
            box = layout.drawn_box(view) or (0.0, 0.0, trial / 1000, trial / 1000)
            return (box[2] - box[0]) / trial, (box[3] - box[1]) / trial

        plan = layout.arrange(
            {side: full_size(view) for side, view in placed.items()},
            [full_size(view) for view in extras],
            sheet,
        )
        if plan is None:
            failed["layout"] = "The views do not fit on this sheet at any standard scale."
            return failed
        scale, centres, extra_centres = plan
        # A folded view takes the scale of its base, and moving the base takes it along.
        for view in (base, *extras):
            view.ScaleFactor = scale
            view.Update()
        layout.move_to(base, centres["base"])
        for side, view in placed.items():
            if side != "base":
                view.Update()
                layout.move_to(view, centres[side], "y" if side in ("up", "down") else "x")
        for view, centre in zip(extras, extra_centres, strict=True):
            layout.move_to(view, centre)
        return failed

    @staticmethod
    def _fold_to(views: Any, base: Any, name: str) -> tuple[str, Any]:
        """Fold the view called ``name`` from a front view; ('', None) if none gives it."""
        if name not in _FOLDS:
            return "", None
        side, first, second = _FOLDS[name]
        for where, fold in ((side, first), (_OPPOSITE[side], second)):
            view = views.AddByFold(base, fold, *beside(base, where))
            view.Update()
            if orientation_name(view) == name:
                return where, view
            view.Delete()
        return "", None

    def add_model_drawing_view(
        self,
        x: float | None = None,
        y: float | None = None,
        orientation: str = "Isometric",
        scale: float | None = None,
        configuration: str | None = None,
    ) -> dict[str, Any]:
        """Add a drawing view of the model this drawing is linked to.

        draft.tlb has a DrawingViews method per kind of model: AddPartView,
        AddSheetMetalView, AddWeldmentView and AddAssemblyView, each ``(From,
        Orientation, Scale, x, y, ViewType)``. The file of the model link
        decides which one is right, so a caller cannot pick the wrong one.

        Args:
            x: Middle of the view on the sheet, in meters. None: a free spot.
            y: Middle of the view on the sheet, in meters.
            orientation: 'Front', 'Back', 'Top', 'Bottom', 'Right', 'Left',
                'Isometric'.
            scale: View scale factor. None: that of the first view.
            configuration: Name of a configuration of the model.

        Returns:
            Dict with status and the view as it is on the sheet.
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc)
            if err:
                return err
            if not com_get(com_get(doc, "ModelLinks"), "Count", 0):
                return {"error": _NO_MODEL}
            name = _named(orientation)
            if name is None:
                return _unknown_orientation(orientation)
            views = self._get_drawing_views()
            fixed = scale is not None
            if scale is None:
                scale = float(views.Item(1).ScaleFactor) if views.Count else 1.0
            view = draw_model(
                views, doc.ModelLinks.Item(1), VIEW_ORIENTATIONS[name], scale, configuration
            )
            result = finish_view(doc, view, x, y, may_shrink=not fixed)
            if configuration is not None:
                result["configuration"] = configuration
            return result
        except Exception as e:
            return error_result(e)

    # =================================================================
    # SHEET MANAGEMENT
    # =================================================================

    def add_draft_sheet(self) -> dict[str, Any]:
        """
        Add a new sheet to the active draft document.

        The active document must be a Draft document. Creates a new sheet
        and activates it.

        Returns:
            Dict with status and new sheet info
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_draft(
                doc, "Active document is not a draft document. Create a drawing first."
            )
            if err:
                return err

            sheet = doc.Sheets.AddSheet()
            sheet.Activate()
            names = [com_get(each, "Name") for each in working_sheets(doc)]
            name = com_get(sheet, "Name")
            return {
                "status": "added",
                "sheet_index": names.index(name) if name in names else len(names) - 1,
                "total_sheets": len(names),
                "name": name,
            }
        except Exception as e:
            return error_result(e)

    def get_sheet_info(self) -> dict[str, Any]:
        """
        Get information about the active draft sheet.

        Returns:
            Dict with sheet name, size, scale, and counts of drawing objects
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_draft(doc)
            if err:
                return err

            sheet = doc.ActiveSheet
            sheets = working_sheets(doc)

            info = {
                "status": "ok",
                "sheet_name": sheet.Name,
                "sheet_count": len(sheets),
            }

            # SheetWidth and SheetHeight are on SheetSetup, not on Sheet, so
            # both keys were always missing from the result.
            with contextlib.suppress(Exception):
                setup = sheet.SheetSetup
                info["width"] = setup.SheetWidth
                info["height"] = setup.SheetHeight

            # Sheet.Background is a Sheet object, not a string. Putting the
            # proxy in the result made json.dumps raise "Object of type
            # CDispatch is not JSON serializable" for the whole resource.
            with contextlib.suppress(Exception):
                background = sheet.Background
                info["background"] = com_get(background, "Name", str(background))

            # Count drawing objects
            with contextlib.suppress(Exception):
                info["drawing_views"] = sheet.DrawingViews.Count
            with contextlib.suppress(Exception):
                info["text_boxes"] = sheet.TextBoxes.Count
            with contextlib.suppress(Exception):
                info["leaders"] = sheet.Leaders.Count
            with contextlib.suppress(Exception):
                info["dimensions"] = sheet.Dimensions.Count

            return info
        except Exception as e:
            return error_result(e)

    def activate_sheet(self, sheet_index: int) -> dict[str, Any]:
        """
        Activate a specific draft sheet by index.

        Args:
            sheet_index: 0-based sheet index

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_draft(doc)
            if err:
                return err

            sheets = working_sheets(doc)
            if sheet_index < 0 or sheet_index >= len(sheets):
                return {"error": f"Invalid sheet index: {sheet_index}. Count: {len(sheets)}"}

            sheet = sheets[sheet_index]
            sheet.Activate()

            return {"status": "activated", "sheet_name": sheet.Name, "sheet_index": sheet_index}
        except Exception as e:
            return error_result(e)

    def rename_sheet(self, sheet_index: int, new_name: str) -> dict[str, Any]:
        """
        Rename a draft sheet.

        Args:
            sheet_index: 0-based sheet index
            new_name: New name for the sheet

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_draft(doc)
            if err:
                return err

            sheets = working_sheets(doc)
            if sheet_index < 0 or sheet_index >= len(sheets):
                return {"error": f"Invalid sheet index: {sheet_index}. Count: {len(sheets)}"}

            sheet = sheets[sheet_index]
            old_name = sheet.Name
            sheet.Name = new_name

            return {
                "status": "renamed",
                "old_name": old_name,
                "new_name": new_name,
                "sheet_index": sheet_index,
            }
        except Exception as e:
            return error_result(e)

    def delete_sheet(self, sheet_index: int) -> dict[str, Any]:
        """
        Delete a draft sheet.

        Args:
            sheet_index: 0-based sheet index

        Returns:
            Dict with status
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_draft(doc)
            if err:
                return err

            sheets = working_sheets(doc)
            if len(sheets) <= 1:
                return {"error": "Cannot delete the last sheet"}

            if sheet_index < 0 or sheet_index >= len(sheets):
                return {"error": f"Invalid sheet index: {sheet_index}. Count: {len(sheets)}"}

            sheet = sheets[sheet_index]
            sheet_name = sheet.Name
            sheet.Delete()

            return {
                "status": "deleted",
                "sheet_name": sheet_name,
                "remaining_sheets": len(sheets) - 1,
            }
        except Exception as e:
            return error_result(e)

    # =================================================================
    # SHEET COLLECTION QUERIES
    # =================================================================

    def get_sheet_dimensions(self) -> dict[str, Any]:
        """
        Get all dimensions on the active draft sheet.

        Iterates sheet.Dimensions collection and collects type, value, and
        position where available.

        Returns:
            Dict with count and list of dimension info dicts
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc, NOT_A_DRAFT)
            if err:
                return err
            sheet = doc.ActiveSheet
            dims = sheet.Dimensions
            items = []
            stands = Sheet(sheet)
            for i in range(1, dims.Count + 1):
                dim = dims.Item(i)
                info: dict[str, Any] = {"index": i - 1}
                with contextlib.suppress(Exception):
                    info["type"] = dim.Type
                with contextlib.suppress(Exception):
                    info["value"] = dim.Value
                    info.update(dimension_units(dim))
                with contextlib.suppress(Exception):
                    info["name"] = dim.Name
                with contextlib.suppress(Exception):
                    info.update(stands.about(i - 1))
                items.append(info)
            return {"count": len(items), "dimensions": items}
        except Exception as e:
            return error_result(e)

    def get_sheet_balloons(self) -> dict[str, Any]:
        """
        Get all balloons on the active draft sheet.

        Iterates sheet.Balloons collection and collects text and position
        where available.

        Returns:
            Dict with count and list of balloon info dicts
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc, NOT_A_DRAFT)
            if err:
                return err
            sheet = doc.ActiveSheet
            balloons = sheet.Balloons
            items = []
            for i in range(1, balloons.Count + 1):
                balloon = balloons.Item(i)
                info: dict[str, Any] = {"index": i - 1}
                with contextlib.suppress(Exception):
                    info["text"] = balloon.BalloonText
                # Balloon has no x/y, so both keys were always missing. It has
                # no GetOrigin either; its position comes from its one
                # keypoint, the same way Symbol2d's does.
                with contextlib.suppress(Exception):
                    keypoint = balloon.GetKeyPoint(0)
                    info["x"] = float(keypoint[0])
                    info["y"] = float(keypoint[1])
                items.append(info)
            return {"count": len(items), "balloons": items}
        except Exception as e:
            return error_result(e)

    def get_sheet_text_boxes(self) -> dict[str, Any]:
        """
        Get all text boxes on the active draft sheet.

        Iterates sheet.TextBoxes collection and collects text content
        and position where available.

        Returns:
            Dict with count and list of text box info dicts
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc, NOT_A_DRAFT)
            if err:
                return err
            sheet = doc.ActiveSheet
            text_boxes = sheet.TextBoxes
            items = []
            for i in range(1, text_boxes.Count + 1):
                tb = text_boxes.Item(i)
                info: dict[str, Any] = {"index": i - 1}
                with contextlib.suppress(Exception):
                    info["text"] = tb.Text
                # TextBox has no x/y properties, so both keys were always
                # missing. Its position comes from GetOrigin's out-parameters.
                with contextlib.suppress(Exception):
                    origin = tb.GetOrigin()
                    info["x"] = float(origin[0])
                    info["y"] = float(origin[1])
                with contextlib.suppress(Exception):
                    info["height"] = tb.Height
                items.append(info)
            return {"count": len(items), "text_boxes": items}
        except Exception as e:
            return error_result(e)

    def get_sheet_drawing_objects(self) -> dict[str, Any]:
        """
        Get all drawing objects on the active draft sheet.

        Iterates sheet.DrawingObjects collection and collects type and
        name where available.

        Returns:
            Dict with count and list of drawing object info dicts
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc, NOT_A_DRAFT)
            if err:
                return err
            sheet = doc.ActiveSheet
            drawing_objects = sheet.DrawingObjects
            items = []
            for i in range(1, drawing_objects.Count + 1):
                obj = drawing_objects.Item(i)
                info: dict[str, Any] = {"index": i - 1}
                with contextlib.suppress(Exception):
                    info["type"] = str(type(obj).__name__)
                with contextlib.suppress(Exception):
                    info["name"] = obj.Name
                items.append(info)
            return {"count": len(items), "drawing_objects": items}
        except Exception as e:
            return error_result(e)

    def get_sheet_sections(self) -> dict[str, Any]:
        """
        Get all section views on the active draft sheet.

        Iterates sheet.Sections collection and collects label and
        info where available.

        Returns:
            Dict with count and list of section view info dicts
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc, NOT_A_DRAFT)
            if err:
                return err
            # Sections is on DraftDocument, not on Sheet.
            sections = doc.Sections
            items = []
            for i in range(1, sections.Count + 1):
                sec = sections.Item(i)
                info: dict[str, Any] = {"index": i - 1}
                # Section has Name, Index, Type and Sheets. It has no Label,
                # so that key was always missing.
                with contextlib.suppress(Exception):
                    info["name"] = sec.Name
                with contextlib.suppress(Exception):
                    info["type"] = sec.Type
                with contextlib.suppress(Exception):
                    info["sheet_count"] = sec.Sheets.Count
                items.append(info)
            return {"count": len(items), "sections": items}
        except Exception as e:
            return error_result(e)

    def get_drawing_view_count(self) -> dict[str, Any]:
        """
        Get the number of drawing views on the active sheet.

        Returns:
            Dict with view count
        """
        try:
            dvs = self._get_drawing_views()
            return {"count": dvs.Count}
        except Exception as e:
            return error_result(e)

    def get_drawing_view_scale(self, view_index: int) -> dict[str, Any]:
        """
        Get the scale of a drawing view.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with scale value
        """
        try:
            dvs = self._get_drawing_views()
            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)
            scale = view.ScaleFactor

            return {"view_index": view_index, "scale": scale}
        except Exception as e:
            return error_result(e)
