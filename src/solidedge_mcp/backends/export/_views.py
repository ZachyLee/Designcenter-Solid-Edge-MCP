"""Drawing view management operations (scale, delete, update, project, move, display, etc.)."""

import contextlib
from typing import Any

from solidedge_mcp.backends.errors import error_result

from ..comutil import late_bound
from ..constants import BreakLinePairDirConstants, DrawingViewTypeConstants, FoldTypeConstants
from ..logging import get_logger
from ..value_units import dimension_units
from . import _sheet_layout as layout
from ._base import com_get
from ._drawing import (
    VIEW_ORIENTATIONS,
    beside,
    describe_sheet,
    describe_view,
    finish_view,
    orientation_name,
    unalign,
)
from ._section_path import Ring, show_no_steps, stepped
from ._sheet_layout import Box
from ._size_places import section_marks
from ._tables import _CALLOUT, _items, _table_rows, fill_hole_types

_logger = get_logger(__name__)


#: How each display mode maps onto the properties a DrawingView actually has.
#: DrawingView.SetRenderMode and DisplayMode do not exist; SetRenderMode is on
#: the 3D window View in framewrk.tlb.
_DISPLAY_MODES: dict[str, dict[str, Any]] = {
    "Wireframe": {
        "Shading": False,
        "Defaults_ShowHiddenEdges": True,
    },
    "HiddenEdgesVisible": {
        "Shading": False,
        "Defaults_ShowHiddenEdges": False,
    },
    "Shaded": {
        "Shading": True,
        "ShadingShowVisibleEdges": False,
    },
    "ShadedWithEdges": {
        "Shading": True,
        "ShadingShowVisibleEdges": True,
    },
}


_FOLD_DIRECTIONS: dict[str, int] = {
    "Up": FoldTypeConstants.igFoldUp,
    "Down": FoldTypeConstants.igFoldDown,
    "Left": FoldTypeConstants.igFoldLeft,
    "Right": FoldTypeConstants.igFoldRight,
}


_FAR_SIDE = 2  # CuttingPlane.ViewSide: 1 looks left of, or up from, the line


def _spot_on(
    view: Any, x: float | None, y: float | None
) -> tuple[layout.Point, dict[str, Any] | None]:
    """A point on a view, its middle where not given, or why it is not on it."""
    box = layout.drawn_box(view)
    if box is None:
        return (0.0, 0.0), {"error": "This view is empty, so there is nothing to point at."}
    middle = layout.middle(box)
    spot = (middle[0] if x is None else x, middle[1] if y is None else y)
    if not (box[0] <= spot[0] <= box[2] and box[1] <= spot[1] <= box[3]):
        return spot, {
            "error": "That point is not on the view. Points are on the sheet, not on the model.",
            "point": list(spot),
            "box": list(box),
        }
    return spot, None


def _drawn_count(view: Any) -> int:
    """How many lines and curves a view draws, to see whether a cut changed it."""
    return sum(
        int(com_get(com_get(view, name), "Count", 0) or 0)
        for name in ("DVLines2d", "DVArcs2d", "DVCircles2d", "DVEllipticalArcs2d", "DVEllipses2d")
    )


#: Which side of which other view shows how deep the model is behind a view:
#: 0 its width, 1 its height.
_DEPTH_SHOWN_BY: dict[str, dict[str, int]] = {
    **dict.fromkeys(("Front", "Back"), {"Top": 1, "Bottom": 1, "Left": 0, "Right": 0}),
    **dict.fromkeys(("Top", "Bottom"), {"Front": 1, "Back": 1, "Left": 1, "Right": 1}),
    **dict.fromkeys(("Left", "Right"), {"Front": 0, "Back": 0, "Top": 0, "Bottom": 0}),
}


def _model_depth(doc: Any, view: Any) -> float | None:
    """How far the model goes back behind a straight view, in metres of the model.

    Read from another view on the sheet: ModelLink.Range3d is right for a part
    and a meaningless 200 mm cube for an assembly.
    """
    shown_by = _DEPTH_SHOWN_BY.get(orientation_name(view) or "", {})
    for other in layout.views_on(doc.ActiveSheet):
        side = shown_by.get(orientation_name(other) or "")
        box = layout.drawn_box(other)
        if side is not None and box is not None and not com_get(other, "IsBroken", False):
            return (box[side + 2] - box[side]) / float(other.ScaleFactor)
    return None


def _origin_of(view: Any) -> list[float] | None:
    """The view's origin on the sheet. GetOrigin is pure [out]."""
    try:
        origin = view.GetOrigin()
        return [float(origin[0]), float(origin[1])]
    except Exception:
        return None


def _cuts_of(section: Any, views: Any) -> list[Any]:
    """The cutting planes on a sheet that this section view was made from."""
    name = com_get(section, "Name")
    planes = [
        com_get(views.Item(i), "CuttingPlanes")
        for i in range(1, int(com_get(views, "Count", 0) or 0) + 1)
    ]
    return [
        each.Item(i)
        for each in planes
        for i in range(1, int(com_get(each, "Count", 0) or 0) + 1)
        if name and com_get(com_get(each.Item(i), "SectionView"), "Name") == name
    ]


_CAPTION_BELOW = 0.007  # to the middle of letters 7 mm high


def _under(box: Box, view: Any, sheet: Any) -> float:
    """The lowest point of a view, its section marks and the sizes that hang below it."""
    low = box[1]
    sizes = com_get(sheet, "Dimensions")
    below = [layout.range_of(sizes.Item(i + 1)) for i in range(com_get(sizes, "Count", 0) or 0)]
    for size in [*below, *(there for _, there in section_marks(view))]:
        if size and size[0] < box[2] and size[2] > box[0] and size[1] < box[1] <= size[3] + 0.02:
            low = min(low, size[1])
    return low


class ViewsMixin:
    """Mixin providing drawing view manipulation methods."""

    def _view_at(self, index: int) -> tuple[Any, Any, Any, dict[str, Any] | None]:
        """``(document, views, view, error)`` for a 0-based view index on the active sheet."""
        doc = self.doc_manager.get_active_document()
        err = self._require_draft(doc)
        if err:
            return doc, None, None, err
        views = late_bound(doc.ActiveSheet.DrawingViews)
        if index < 0 or index >= views.Count:
            return doc, views, None, {"error": f"Invalid view index: {index}. Count: {views.Count}"}
        return doc, views, views.Item(index + 1), None

    def set_drawing_view_scale(self, view_index: int, scale: float) -> dict[str, Any]:
        """
        Set the scale of a drawing view.

        Views folded from it take the same scale; a section does not.

        Args:
            view_index: 0-based view index
            scale: New scale factor (e.g. 1.0, 0.5, 2.0)

        Returns:
            Dict with status and every view of the sheet
        """
        try:
            doc, _, view, err = self._view_at(view_index)
            if err:
                return err
            view.ScaleFactor = scale
            view.Update()
            # Report what the view holds, not what was asked: a write Solid
            # Edge quietly clamps or ignores would otherwise be reported as
            # applied. set_drawing_view_orientation reads back the same way.
            return {
                "status": "set",
                "view_index": view_index,
                "scale": scale,
                "reads_back": view.ScaleFactor,
                **describe_sheet(doc, doc.ActiveSheet),
            }
        except Exception as e:
            return error_result(e)

    def delete_drawing_view(self, view_index: int) -> dict[str, Any]:
        """
        Delete a drawing view from the active sheet.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with status
        """
        try:
            dvs = self._get_drawing_views()
            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)
            cuts = _cuts_of(view, dvs)
            view.Delete()
            # The line of a section stays behind on its parent, and its letters with it. A
            # CuttingPlane has no Delete; the select set takes it away (Solid Edge 2026).
            doc = self.doc_manager.get_active_document()
            for plane in cuts:
                with contextlib.suppress(Exception):
                    doc.SelectSet.RemoveAll()
                    doc.SelectSet.Add(plane)
                    doc.SelectSet.Delete()

            return {"status": "deleted", "view_index": view_index, "remaining_views": dvs.Count}
        except Exception as e:
            return error_result(e)

    def update_drawing_view(self, view_index: int) -> dict[str, Any]:
        """
        Force update a drawing view to reflect 3D model changes.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with status
        """
        try:
            dvs = self._get_drawing_views()
            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)
            view.Update()

            return {"status": "updated", "view_index": view_index}
        except Exception as e:
            return error_result(e)

    def add_projected_view(
        self,
        parent_view_index: int,
        fold_direction: str,
        x: float | None = None,
        y: float | None = None,
    ) -> dict[str, Any]:
        """
        Add a projected (folded) drawing view from a parent view.

        ``DrawingViews.AddByFold(From, foldDir, x, y)``. The new view stays in
        line with its parent, so only the distance along the fold is free.

        Args:
            parent_view_index: 0-based index of the parent drawing view
            fold_direction: 'Up', 'Down', 'Left', or 'Right'
            x: Middle of the view on the sheet (meters). None: beside the parent.
            y: Middle of the view on the sheet (meters)

        Returns:
            Dict with status and the view as it is on the sheet
        """
        try:
            doc, dvs, parent, err = self._view_at(parent_view_index)
            if err:
                return err
            fold = _FOLD_DIRECTIONS.get(fold_direction)
            if fold is None:
                valid = ", ".join(_FOLD_DIRECTIONS)
                return {"error": f"Invalid fold_direction: '{fold_direction}'. Valid: {valid}"}
            side = fold_direction.lower()
            view = dvs.AddByFold(parent, fold, *beside(parent, side))
            box = layout.range_of(parent)
            # Along the fold only: SetOrigin across it would drag the parent along.
            if side in ("up", "down"):
                x = None
            else:
                y = None
            return finish_view(doc, view, x, y, (box, (side,)) if box else None, may_shrink=False)
        except Exception as e:
            return error_result(e)

    def _set_edge_display(self, view_index: int, prop: str, show: bool, key: str) -> dict[str, Any]:
        """Set one edge-display property on a view and confirm it took."""
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)
            setattr(view, prop, show)
            with contextlib.suppress(Exception):
                view.Update()

            result: dict[str, Any] = {"status": "updated", "view_index": view_index, key: show}
            actual = com_get(view, prop)
            if actual is not None and bool(actual) != show:
                # Say so rather than report a success the view did not accept.
                return {
                    "error": (
                        f"This drawing view did not accept {key}={show}; it still "
                        f"reports {bool(actual)}. Some view types fix their edge "
                        f"display."
                    ),
                    "view_index": view_index,
                }
            return result
        except Exception as e:
            return error_result(e)

    def move_drawing_view(self, view_index: int, x: float, y: float) -> dict[str, Any]:
        """Move the middle of a drawing view to a point on the sheet.

        ``DrawingView.SetOrigin(x, y)`` is the only route; there is no
        ``OriginX``/``OriginY`` property. Views in line with this one keep in
        line, so they may move too: the reply lists where every view is now.

        Args:
            view_index: 0-based index of the view to move.
            x: New middle X on the sheet, in meters.
            y: New middle Y on the sheet, in meters.

        Returns:
            Dict with status and every view of the sheet.
        """
        try:
            doc, _, view, err = self._view_at(view_index)
            if err:
                return err
            layout.move_to(view, (x, y), now=layout.bare_range(view))
            return {
                "status": "moved",
                "view_index": view_index,
                **describe_sheet(doc, doc.ActiveSheet),
            }
        except Exception as e:
            return error_result(e)

    def set_view_caption(
        self, view_index: int, caption: str, x: float = 0.0, y: float = 0.0
    ) -> dict[str, Any]:
        """Write a name, such as FRONT, under a drawing view, in the lettering of a section's.

        Args:
            view_index: 0-based index of the view
            caption: The words. Empty takes the caption away.
            x: Middle of the words on the sheet (meters). x and y both 0: under the view
                and the sizes that stand below it.
            y: Middle of the words on the sheet (meters)

        Returns:
            Dict with status and where the caption stands
        """
        try:
            doc, _, view, err = self._view_at(view_index)
            if err:
                return err
            if not caption:
                view.DisplayCaption = False
                return {"status": "caption_removed", "view_index": view_index}
            box = layout.bare_range(view)
            if box is None:
                return {"error": "The view has no lines yet.", "view_index": view_index}
            if not x and not y:
                x, y = (box[0] + box[2]) / 2, _under(box, view, doc.ActiveSheet) - _CAPTION_BELOW
            view.CaptionDefinitionTextPrimary = caption
            view.DisplayCaptionPrimary = True
            view.DisplayCaption = True
            # Solid Edge draws the caption of a detail as far from the point it is given as the
            # middle of the detail is from its origin, and reads the given point back (SE 2026).
            dx = dy = 0.0
            if com_get(view, "DrawingViewType") == DrawingViewTypeConstants.igDetailView:
                origin = view.GetOrigin()
                dx, dy = (box[0] + box[2]) / 2 - origin[0], (box[1] + box[3]) / 2 - origin[1]
            view.SetCaptionPosition(x - dx, y - dy)
            at = view.GetCaptionPosition()
            return {
                "status": "caption_set",
                "view_index": view_index,
                "caption": view.CaptionDisplayedTextPrimary,
                "text_at": [float(at[0]) + dx, float(at[1]) + dy],
            }
        except Exception as e:
            return error_result(e)

    def show_hidden_edges(self, view_index: int, show: bool = True) -> dict[str, Any]:
        """Toggle hidden edge display on a drawing view.

        ``DrawingView.ShowHiddenEdges`` does not exist and raises "can not be
        set". ``ModelMember.ShowHiddenEdges`` does exist, accepts the write,
        and then reads back unchanged, so routing it there would look like
        success and do nothing. ``DrawingView.Defaults_ShowHiddenEdges`` is the
        one that takes and survives an Update. Verified on Solid Edge 2026.

        Args:
            view_index: 0-based index of the view.
            show: True to draw hidden edges, False to leave them out.

        Returns:
            Dict with status and the value the view reports afterwards.
        """
        return self._set_edge_display(
            view_index, "Defaults_ShowHiddenEdges", show, "show_hidden_edges"
        )

    def set_drawing_view_display_mode(self, view_index: int, mode: str) -> dict[str, Any]:
        """Set how a drawing view is rendered.

        ``SetRenderMode`` belongs to the 3D window ``View`` in framewrk.tlb,
        not to a 2D ``DrawingView``, and ``DrawingView.DisplayMode`` does not
        exist, so both the call and its fallback always raised. A drawing view
        is controlled by ``Shading``, ``ShadingShowVisibleEdges`` and
        ``Defaults_ShowHiddenEdges`` instead. Verified on Solid Edge 2026.

        Args:
            view_index: 0-based index of the view.
            mode: 'Wireframe' shades nothing and draws every edge.
                'HiddenEdgesVisible' shades nothing and hides obscured edges.
                'Shaded' shades without edge lines.
                'ShadedWithEdges' shades and keeps visible edges.

        Returns:
            Dict with status and the properties that were set.
        """
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            settings = _DISPLAY_MODES.get(mode)
            if settings is None:
                valid = ", ".join(_DISPLAY_MODES)
                return {"error": f"Invalid mode: '{mode}'. Valid: {valid}"}

            view = dvs.Item(view_index + 1)
            applied: dict[str, Any] = {}
            refused: list[str] = []
            for prop, value in settings.items():
                try:
                    setattr(view, prop, value)
                    applied[prop] = value
                except Exception:
                    refused.append(prop)

            if not applied:
                return {
                    "error": (
                        f"This drawing view accepted none of the properties for "
                        f"mode '{mode}': {', '.join(refused)}."
                    ),
                    "view_index": view_index,
                }

            with contextlib.suppress(Exception):
                view.Update()

            result: dict[str, Any] = {
                "status": "updated",
                "view_index": view_index,
                "mode": mode,
                "applied": applied,
            }
            if refused:
                result["not_supported_by_this_view"] = refused
            return result
        except Exception as e:
            return error_result(e)

    def get_drawing_view_info(self, view_index: int) -> dict[str, Any]:
        """
        Get detailed information about a drawing view.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with scale, position, display properties, and name
        """
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)

            info: dict[str, Any] = {"view_index": view_index}

            with contextlib.suppress(Exception):
                info["name"] = view.Name
            with contextlib.suppress(Exception):
                info["scale"] = view.ScaleFactor
            # GetOrigin is pure [out]; there is no OriginX/OriginY to read,
            # so these two keys were always missing.
            origin = _origin_of(view)
            if origin is not None:
                info["origin_x"] = origin[0]
                info["origin_y"] = origin[1]
            with contextlib.suppress(Exception):
                info["show_hidden_edges"] = view.Defaults_ShowHiddenEdges
            with contextlib.suppress(Exception):
                info["show_tangent_edges"] = view.Defaults_ShowTangentEdges
            with contextlib.suppress(Exception):
                info["shaded"] = view.Shading
            with contextlib.suppress(Exception):
                info["type"] = view.Type

            return info
        except Exception as e:
            return error_result(e)

    def set_drawing_view_orientation(self, view_index: int, orientation: str) -> dict[str, Any]:
        """
        Change the orientation of a drawing view.

        Args:
            view_index: 0-based view index
            orientation: 'Front', 'Top', 'Right', 'Back', 'Bottom', 'Left', 'Isometric'

        Returns:
            Dict with status
        """
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            orient_const = VIEW_ORIENTATIONS.get(orientation)
            if orient_const is None:
                valid = ", ".join(VIEW_ORIENTATIONS)
                return {"error": f"Invalid orientation: '{orientation}'. Valid: {valid}"}

            view = dvs.Item(view_index + 1)
            # ViewOrientation is a method with seven out-parameters, not a
            # settable property: assigning to it raised "Property
            # 'Item.ViewOrientation' can not be set" on every call.
            # SetViewOrientationStandard is the setter.
            view.SetViewOrientationStandard(orient_const)

            return {
                "status": "updated",
                "view_index": view_index,
                "orientation": orientation,
                "reads_back": view.ViewOrientation()[6],
            }
        except Exception as e:
            return error_result(e)

    def get_drawing_view_model_link(self, view_index: int) -> dict[str, Any]:
        """
        Get the model link reference from a drawing view.

        Returns information about which 3D model is associated with
        the specified drawing view.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with model link info (file path, name)
        """
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)

            info = {"view_index": view_index}

            with contextlib.suppress(Exception):
                model_link = view.ModelLink
                info["has_model_link"] = True
                with contextlib.suppress(Exception):
                    info["model_path"] = model_link.FileName
                with contextlib.suppress(Exception):
                    info["model_name"] = model_link.Name
            if "has_model_link" not in info:
                info["has_model_link"] = False

            with contextlib.suppress(Exception):
                info["view_name"] = view.Name
            with contextlib.suppress(Exception):
                info["scale"] = view.ScaleFactor

            return info
        except Exception as e:
            return error_result(e)

    def show_tangent_edges(self, view_index: int, show: bool = True) -> dict[str, Any]:
        """Toggle tangent edge display on a drawing view.

        Tangent edges are where two surfaces meet smoothly, such as where a
        fillet runs into a flat face.

        ``DrawingView.ShowTangentEdges`` does not exist.
        ``ModelMember.ShowTangentEdges`` does, but accepts the write and reads
        back unchanged, so it is a silent no-op.
        ``DrawingView.Defaults_ShowTangentEdges`` is the one that holds.
        Verified on Solid Edge 2026.

        Args:
            view_index: 0-based index of the view.
            show: True to draw tangent edges, False to leave them out.

        Returns:
            Dict with status and the value the view reports afterwards.
        """
        return self._set_edge_display(
            view_index, "Defaults_ShowTangentEdges", show, "show_tangent_edges"
        )

    # =================================================================
    # DRAWING VIEW VARIANTS
    # =================================================================

    def add_detail_view(
        self,
        parent_view_index: int,
        center_x: float | None,
        center_y: float | None,
        radius: float,
        x: float | None = None,
        y: float | None = None,
        scale: float | None = None,
    ) -> dict[str, Any]:
        """
        Add a detail (zoom) view of a circle on a parent drawing view.

        ``DrawingViews.AddByDetailEnvelope(From, x1, y1, Radius, Scale, x2, y2)``
        takes the circle in sheet coordinates, its radius included.

        Args:
            parent_view_index: 0-based index of the parent drawing view
            center_x: Middle of the circle on the sheet (meters). None: of the view.
            center_y: Middle of the circle on the sheet (meters)
            radius: Radius of the circle on the sheet (meters)
            x: Middle of the detail view on the sheet (meters). None: a free spot.
            y: Middle of the detail view on the sheet (meters)
            scale: Scale of the detail view. None: twice that of its parent.

        Returns:
            Dict with status and the view as it is on the sheet
        """
        try:
            doc, dvs, parent, err = self._view_at(parent_view_index)
            if err:
                return err
            centre, err = _spot_on(parent, center_x, center_y)
            if err:
                return err
            fixed = scale is not None
            scale = float(parent.ScaleFactor) * 2 if scale is None else scale
            try:
                view = dvs.AddByDetailEnvelope(parent, *centre, radius, scale, 0.2, 0.2)
            except Exception:
                # AddDetailView(From, x1, y1, Radius, Scale, x2, y2, Independent)
                view = dvs.AddDetailView(parent, *centre, radius, scale, 0.2, 0.2, False)
            result = finish_view(doc, view, x, y, may_shrink=not fixed)
            return {**result, "center": list(centre), "radius": radius}
        except Exception as e:
            return error_result(e)

    def add_draft_view(self, x: float, y: float, scale: float = 1.0) -> dict[str, Any]:
        """
        Add an empty draft (sketch) view to the active sheet.

        A draft view is an empty drawing view area where you can add
        free-form sketch geometry and annotations.

        Args:
            x: View X position on sheet (meters)
            y: View Y position on sheet (meters)
            scale: View scale factor (default 1.0)

        Returns:
            Dict with status
        """
        try:
            dvs = self._get_drawing_views()

            # AddDraftView(Scale, x1, y1) - the scale comes first.
            dvs.AddDraftView(scale, x, y)

            return {
                "status": "added",
                "type": "draft_view",
                "position": [x, y],
                "total_views": dvs.Count,
            }
        except Exception as e:
            return error_result(e)

    # =================================================================
    # DRAWING VIEW PROPERTIES
    # =================================================================

    def align_drawing_views(
        self, view_index1: int, view_index2: int, align: bool = True
    ) -> dict[str, Any]:
        """Align or unalign two drawing views.

        ``DrawingView.AlignToView`` and ``RemoveAlignment`` are in no Solid
        Edge type library, so both the call and its fallback always raised.
        The real API is on the collection: ``DrawingViews.Align()`` and
        ``Unalign()``, which act on whatever is in the document select set.
        ``Align()`` raises outright when nothing is selected. Verified on
        Solid Edge 2026.

        Solid Edge can only align views that already have a fold relationship,
        so this reports each view's origin before and after; equal origins mean
        Solid Edge found nothing to align.

        Args:
            view_index1: 0-based index of the first view.
            view_index2: 0-based index of the second view.
            align: True to align the pair, False to release the alignment.

        Returns:
            Dict with status and both origins before and after.
        """
        try:
            dvs = self._get_drawing_views()

            if view_index1 < 0 or view_index1 >= dvs.Count:
                return {"error": f"Invalid view_index1: {view_index1}. Count: {dvs.Count}"}
            if view_index2 < 0 or view_index2 >= dvs.Count:
                return {"error": f"Invalid view_index2: {view_index2}. Count: {dvs.Count}"}
            if view_index1 == view_index2:
                return {
                    "error": (
                        f"view_index1 and view_index2 are both {view_index1}. "
                        f"Alignment needs two different views."
                    )
                }

            view1 = dvs.Item(view_index1 + 1)
            view2 = dvs.Item(view_index2 + 1)
            before = [_origin_of(view1), _origin_of(view2)]

            doc = self.doc_manager.get_active_document()
            select_set = com_get(doc, "SelectSet")
            if select_set is None:
                return {
                    "error": (
                        "This document has no SelectSet, so the views cannot be "
                        "handed to DrawingViews.Align."
                    )
                }
            with contextlib.suppress(Exception):
                select_set.RemoveAll()
            select_set.Add(view1)
            select_set.Add(view2)

            try:
                if align:
                    dvs.Align()
                else:
                    dvs.Unalign()
            finally:
                with contextlib.suppress(Exception):
                    select_set.RemoveAll()

            after = [_origin_of(view1), _origin_of(view2)]
            result: dict[str, Any] = {
                "status": "aligned" if align else "unaligned",
                "view_index1": view_index1,
                "view_index2": view_index2,
                "origins_before": before,
                "origins_after": after,
            }
            if align and before == after:
                result["note"] = (
                    "Neither view moved. Solid Edge aligns views that share a fold "
                    "relationship; unrelated views have nothing to align to. Create "
                    "one with add_drawing_view(type='projected', parent_view_index=...)."
                )
            return result
        except Exception as e:
            return error_result(e)

    def add_by_draft_view(
        self, source_view_index: int, x: float, y: float, scale: float | None = None
    ) -> dict[str, Any]:
        """
        Copy an existing drawing view to a new location on the active sheet.

        Uses DrawingViews.AddByDraftView(From, Scale, x1, y1) from the draft
        type library. The source view is specified by 0-based index.

        Args:
            source_view_index: 0-based index of the source drawing view
            x: X position for the new view on the sheet (meters)
            y: Y position for the new view on the sheet (meters)
            scale: Scale for the new view (default: same as source view)

        Returns:
            Dict with status and new view info
        """
        try:
            dvs = self._get_drawing_views()

            if source_view_index < 0 or source_view_index >= dvs.Count:
                return {
                    "error": f"Invalid source view index: {source_view_index}. Count: {dvs.Count}"
                }

            source_view = dvs.Item(source_view_index + 1)

            # Use source view scale if not specified
            if scale is None:
                try:
                    scale = source_view.ScaleFactor
                except Exception:
                    scale = 1.0

            # AddByDraftView(From: DrawingView*, Scale: VT_R8, x1: VT_R8, y1: VT_R8)
            new_view = dvs.AddByDraftView(source_view, scale, x, y)

            result = {
                "status": "added",
                "source_view_index": source_view_index,
                "position": [x, y],
                "scale": scale,
                "total_views": dvs.Count,
            }

            with contextlib.suppress(Exception):
                result["name"] = new_view.Name

            return result
        except Exception as e:
            return error_result(e)

    def activate_drawing_view(self, view_index: int) -> dict[str, Any]:
        """
        Activate a drawing view by 0-based index.

        An activated view allows editing its contents.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with status
        """
        try:
            dvs = self._get_drawing_views()
            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view_index: {view_index}. Count: {dvs.Count}"}
            view = dvs.Item(view_index + 1)
            view.Activate()
            return {"status": "activated", "view_index": view_index}
        except Exception as e:
            return error_result(e)

    def deactivate_drawing_view(self, view_index: int) -> dict[str, Any]:
        """
        Deactivate a drawing view by 0-based index.

        Deactivating a view returns focus to the sheet.

        Args:
            view_index: 0-based view index

        Returns:
            Dict with status
        """
        try:
            dvs = self._get_drawing_views()
            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view_index: {view_index}. Count: {dvs.Count}"}
            view = dvs.Item(view_index + 1)
            view.Deactivate()
            return {"status": "deactivated", "view_index": view_index}
        except Exception as e:
            return error_result(e)

    # =================================================================
    # SECTION CUTS / DIMENSIONS ON VIEWS
    # =================================================================

    def get_section_cuts(self, view_index: int) -> dict[str, Any]:
        """
        Get section cut (cutting plane) information from a drawing view.

        Accesses DrawingView.CuttingPlanes collection and extracts caption,
        display type, and fold line geometry for each cutting plane.

        Args:
            view_index: 0-based index of the drawing view

        Returns:
            Dict with count and list of section cut info dicts
        """
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)

            cutting_planes = com_get(view, "CuttingPlanes")
            if cutting_planes is None:
                return {"count": 0, "section_cuts": [], "note": "No CuttingPlanes on this view"}
            items = []
            for i in range(1, cutting_planes.Count + 1):
                cp = cutting_planes.Item(i)
                info: dict[str, Any] = {"index": i - 1}

                with contextlib.suppress(Exception):
                    info["caption"] = cp.Caption
                with contextlib.suppress(Exception):
                    info["display_caption"] = cp.DisplayCaption
                with contextlib.suppress(Exception):
                    info["display_type"] = cp.DisplayType
                with contextlib.suppress(Exception):
                    info["style_name"] = cp.StyleName
                with contextlib.suppress(Exception):
                    info["text_height"] = cp.TextHeight

                # Try to get fold line geometry
                with contextlib.suppress(Exception):
                    (
                        line_start_x,
                        line_start_y,
                        line_end_x,
                        line_end_y,
                        view_dir_x,
                        view_dir_y,
                    ) = cp.GetFoldLineWithViewDirection()
                    info["fold_line"] = {
                        "start": [line_start_x, line_start_y],
                        "end": [line_end_x, line_end_y],
                        "view_direction": [view_dir_x, view_dir_y],
                    }

                with contextlib.suppress(Exception):
                    corners = layout.cut_line(cp)
                    if len(corners) > 2:  # fold_line is the first piece of a stepped line only
                        info["cut_points"] = [list(p) for p in corners]

                items.append(info)

            return {"count": len(items), "section_cuts": items, "view_index": view_index}
        except Exception as e:
            return error_result(e)

    def add_section_view(
        self,
        parent_view_index: int,
        cut: str = "vertical",
        center_x: float | None = None,
        center_y: float | None = None,
        x: float | None = None,
        y: float | None = None,
        scale: float | None = None,
        section_type: int = 0,
        holes: list[int] | None = None,
    ) -> dict[str, Any]:
        """
        Cut through a drawing view and draw what the cut shows.

        ``CuttingPlanes.Add()`` alone gives a plane without a line, and the
        view made from it stays empty. The line is drawn in ``CuttingPlane.
        Profile``, in sheet coordinates, right across the parent view.

        Args:
            parent_view_index: 0-based index of the view to cut
            cut: 'vertical' or 'horizontal', the cutting line on the sheet
            center_x: Where a vertical line crosses the sheet (meters). None:
                the middle of the view.
            center_y: The same for a horizontal line.
            x: Middle of the section on the sheet (meters). None: beside its parent.
            y: Middle of the section on the sheet (meters). Of a vertical cut, a y
                that falls beside the parent leaves the section in line with it, and
                so does an x of a horizontal cut.
            scale: Scale of the section. None: that of its parent.
            section_type: 0 = standard, 1 = revolved (DraftSectionViewType)
            holes: Numbers of holes of the view, from 1 in the order of
                ``holes_in``: the line steps from one to the next, through the
                middle of each. center_x and center_y are not used then.

        Returns:
            Dict with status, the line and the section as it is on the sheet
        """
        try:
            doc, _, parent, err = self._view_at(parent_view_index)
            if err:
                return err
            if section_type not in (0, 1):
                return {
                    "error": f"Invalid section_type: {section_type}. "
                    "Use 0 (standard) or 1 (revolved)."
                }
            if cut not in ("vertical", "horizontal"):
                return {"error": f"Invalid cut: {cut!r}. Use 'vertical' or 'horizontal'."}
            box = layout.drawn_box(parent)
            if box is None:
                return {"error": f"View {parent_view_index} is empty, so there is nothing to cut."}
            upright = cut == "vertical"
            m = layout.VIEW_MARGIN
            if holes:
                if section_type:
                    return {"error": "A revolved section takes a straight line, so no holes."}
                found, err = self._holes_or_why(parent, parent_view_index)
                if err:
                    return err
                size = float(parent.ScaleFactor) / 2
                rings = [
                    Ring(
                        n,
                        hole["center"][0],
                        hole["center"][1],
                        size * max([hole["diameter"], *hole["also"]]),
                    )
                    for n, hole in enumerate(found, 1)
                ]
                path = stepped(rings, holes, box, m, upright)
                if isinstance(path, str):
                    return {"error": path, "view_index": parent_view_index}
            else:
                across, err = _spot_on(
                    parent, center_x if upright else None, None if upright else center_y
                )
                if err:
                    return err
                path = (
                    [(across[0], box[1] - m), (across[0], box[3] + m)]
                    if upright
                    else [(box[0] - m, across[1]), (box[2] + m, across[1])]
                )
            plane = parent.CuttingPlanes.Add()
            for a, b in zip(path, path[1:], strict=False):
                plane.Profile.Lines2d.AddBy2Points(*a, *b)
            # Look to the right through a vertical line and down through a
            # horizontal one: in a first angle drawing the section then belongs
            # on the right or below, where a new view reads best.
            plane.ViewSide = _FAR_SIDE
            view = plane.CreateView(section_type)
            sides = ("right", "left") if upright else ("down", "up")
            low, high = (box[1], box[3]) if upright else (box[0], box[2])
            to = y if upright else x
            if scale is not None or (to is not None and not low <= to <= high):
                unalign(doc, doc.ActiveSheet, view)
            elif upright:
                y = None  # a section stays level with the view it is cut from
            else:
                x = None
            if len(path) > 2:
                view.Update()
                show_no_steps(view, path, upright)
            if scale is not None:
                view.ScaleFactor = scale
            result = finish_view(
                doc,
                view,
                x,
                y,
                (layout.range_of(parent) or box, sides),
                may_shrink=scale is None,
            )
            return {
                **result,
                "parent_view_index": parent_view_index,
                "cut": cut,
                "fold_line": {"start": list(path[0]), "end": list(path[-1])},
                **(
                    {"cut_points": [list(p) for p in path], "holes": sorted(set(holes))}
                    if holes
                    else {}
                ),
            }
        except Exception as e:
            return error_result(e)

    def add_broken_out_section(
        self,
        parent_view_index: int,
        center_x: float | None = None,
        center_y: float | None = None,
        radius: float | None = None,
        depth: float | None = None,
        target_view_index: int | None = None,
    ) -> dict[str, Any]:
        """
        Take away a round piece of the model in a view, to show what is behind it.

        ``DrawingView.BrokenOutSectionProfiles.Add(target)`` gives a profile;
        its circle is in sheet coordinates on the parent view, and ``Depth`` is
        counted from the front of that view. The target, the view that shows the
        cut, may be the parent itself or another one, say the isometric view.

        Args:
            parent_view_index: 0-based index of the view the circle is drawn on
            center_x: Middle of the circle on the sheet (meters). None: of the view.
            center_y: Middle of the circle on the sheet (meters)
            radius: Radius of the circle on the sheet (meters). None: a third
                of the smaller side of the view.
            depth: How deep to cut, in meters of the model. None: half way.
            target_view_index: 0-based index of the view to cut. None: the parent.

        Returns:
            Dict with status, the circle and what changed in the view
        """
        try:
            doc, _, parent, err = self._view_at(parent_view_index)
            if err:
                return err
            shown_in = parent_view_index if target_view_index is None else target_view_index
            _, _, target, err = self._view_at(shown_in)
            if err:
                return err
            centre, err = _spot_on(parent, center_x, center_y)
            if err:
                return err
            box = layout.drawn_box(parent)
            if radius is None and box is not None:
                radius = min(box[2] - box[0], box[3] - box[1]) / 3
            if depth is None:
                thickness = _model_depth(doc, parent)
                if thickness is None:
                    return {
                        "error": "Say how deep to cut with depth (mm of the model, from the "
                        "front of this view): no other view on the sheet shows how thick the "
                        "model is in this direction."
                    }
                depth = thickness / 2
            before = _drawn_count(target)
            cutout = parent.BrokenOutSectionProfiles.Add(target)
            cutout.Profile.Circles2d.AddByCenterRadius(*centre, radius)
            cutout.Depth = depth
            target.Update()
            if not target.IsBrokenOutSectionTarget:
                return {"error": "Solid Edge did not take the cut-out in this view."}
            result: dict[str, Any] = {
                "status": "added",
                "view_index": shown_in,
                "parent_view_index": parent_view_index,
                "center": list(centre),
                "radius": radius,
                "depth": depth,
            }
            if _drawn_count(target) == before:
                result["note"] = (
                    "The view looks the same as before: the cut met nothing inside. Try another "
                    "middle, a larger radius or another depth."
                )
            return result
        except Exception as e:
            return error_result(e)

    def break_drawing_view(
        self,
        view_index: int,
        direction: str | None = None,
        break_from: float | None = None,
        break_to: float | None = None,
    ) -> dict[str, Any]:
        """
        Shorten a long view with a pair of break lines.

        ``BreakLinePairs.Add(Direction, xy1, xy2, Explicit)`` takes two sheet
        coordinates inside the view, x for vertical lines and y for horizontal
        ones; outside the view it adds nothing and says nothing. Dimensions
        across the break keep the true length.

        Args:
            view_index: 0-based view index
            direction: 'vertical' lines shorten the width, 'horizontal' ones the
                height. None: whichever side of the view is longer.
            break_from: Where the piece left out begins on the sheet (meters).
                None: the middle half is left out.
            break_to: Where it ends.

        Returns:
            Dict with status and the view before and after
        """
        try:
            doc, _, view, err = self._view_at(view_index)
            if err:
                return err
            box = layout.drawn_box(view)
            if box is None:
                return {"error": f"View {view_index} is empty, so there is nothing to break."}
            wide = box[2] - box[0] >= box[3] - box[1]
            direction = direction or ("vertical" if wide else "horizontal")
            low, high = (box[0], box[2]) if direction == "vertical" else (box[1], box[3])
            start = low + (high - low) / 4 if break_from is None else break_from
            end = high - (high - low) / 4 if break_to is None else break_to
            start, end = min(start, end), max(start, end)
            if start <= low or end >= high:
                return {
                    "error": "Both break lines must fall inside the view.",
                    "view_index": view_index,
                    "box": list(box),
                }
            pairs = view.BreakLinePairs
            before = pairs.Count
            pairs.Add(
                BreakLinePairDirConstants.igBreakLinePairDirConstants_Vertical
                if direction == "vertical"
                else BreakLinePairDirConstants.igBreakLinePairDirConstants_Horizontal,
                start,
                end,
                False,
            )
            if pairs.Count <= before:
                return {"error": "Solid Edge added no break lines there."}
            view.SetBrokenState()
            view.Update()
            after = layout.drawn_box(view) or box
            result: dict[str, Any] = {
                "status": "broken" if view.IsBroken else "not_broken",
                "direction": direction,
                "box_before": list(box),
                **describe_view(view_index, view, doc.ActiveSheet, []),
            }
            side = 0 if direction == "vertical" else 1
            if after[side + 2] - after[side] >= high - low:
                result["note"] = (
                    "The view did not get shorter: the piece left out is smaller than the gap "
                    "between the lines."
                )
            return result
        except Exception as e:
            return error_result(e)

    def unbreak_drawing_view(self, view_index: int) -> dict[str, Any]:
        """Take the break lines of a view away, so that it shows its full length."""
        try:
            doc, _, view, err = self._view_at(view_index)
            if err:
                return err
            pairs = view.BreakLinePairs
            if not pairs.Count:
                return {"error": f"View {view_index} has no break lines."}
            view.SetUnBrokenState()
            for index in range(int(pairs.Count), 0, -1):
                pairs.Item(index).Delete()
            view.Update()
            return {
                "status": "unbroken",
                **describe_view(view_index, view, doc.ActiveSheet, []),
            }
        except Exception as e:
            return error_result(e)

    def get_drawing_views(self) -> dict[str, Any]:
        """Every view on the active sheet: what it shows, its scale and its box."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc)
            if err:
                return err
            taken = layout.occupied(doc, doc.ActiveSheet)
            others = [
                {"what": label, "box": list(box)}
                for label, box in taken
                if not label.startswith(("view", "dimension", "balloon"))
            ]
            return {"status": "ok", **describe_sheet(doc, doc.ActiveSheet), "also_on_sheet": others}
        except Exception as e:
            return error_result(e)

    def get_drawing_view_dimensions(self, view_index: int) -> dict[str, Any]:
        """
        Get all dimensions associated with a specific drawing view.

        Accesses DrawingView.Dimensions collection (dispid 120) and iterates
        each Dimension to return its type, value, prefix/suffix strings, and
        override text.

        DimensionType constants (DimTypeConstants):
            1=Linear, 2=Radial, 3=Angular, 4=RadialDiameter,
            5=CircularDiameter, 6=ArcLength, 7=ArcAngle, 8=Coordinate,
            9=SymmetricalDiameter, 10=Chamfer, 11=AngularCoordinate,
            12=CurveLength

        Args:
            view_index: 0-based index of the drawing view

        Returns:
            Dict with count and list of dimension info dicts
        """
        try:
            dvs = self._get_drawing_views()

            if view_index < 0 or view_index >= dvs.Count:
                return {"error": f"Invalid view index: {view_index}. Count: {dvs.Count}"}

            view = dvs.Item(view_index + 1)

            dims = com_get(view, "Dimensions")
            if dims is None:
                return {"count": 0, "dimensions": [], "note": "No Dimensions on this view"}

            dim_type_names = {
                1: "Linear",
                2: "Radial",
                3: "Angular",
                4: "RadialDiameter",
                5: "CircularDiameter",
                6: "ArcLength",
                7: "ArcAngle",
                8: "Coordinate",
                9: "SymmetricalDiameter",
                10: "Chamfer",
                11: "AngularCoordinate",
                12: "CurveLength",
            }

            items = []
            for i in range(1, dims.Count + 1):
                dim = dims.Item(i)
                info: dict[str, Any] = {"index": i - 1}

                with contextlib.suppress(Exception):
                    raw_type = dim.DimensionType
                    info["dimension_type"] = raw_type
                    info["dimension_type_name"] = dim_type_names.get(raw_type, "Unknown")
                with contextlib.suppress(Exception):
                    info["value"] = dim.Value
                    info.update(dimension_units(dim))
                with contextlib.suppress(Exception):
                    info["constraint"] = dim.Constraint
                with contextlib.suppress(Exception):
                    info["prefix"] = dim.PrefixString
                with contextlib.suppress(Exception):
                    info["suffix"] = dim.SuffixString
                with contextlib.suppress(Exception):
                    info["override"] = dim.OverrideString
                with contextlib.suppress(Exception):
                    info["subfix"] = dim.SubfixString
                with contextlib.suppress(Exception):
                    info["superfix"] = dim.SuperfixString

                items.append(info)

            return {
                "count": len(items),
                "dimensions": items,
                "view_index": view_index,
            }
        except Exception as e:
            return error_result(e)

    def update_all_views(self, force_update: bool = True) -> dict[str, Any]:
        """
        Update all drawing views on all sheets in the active draft document.

        Uses DraftDocument.UpdateAll(ForceUpdate).

        Args:
            force_update: If True, forces update even if views appear current

        Returns:
            Dict with status, and the rows of every parts list and hole table
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc)
            if err:
                return err

            doc.UpdateAll(force_update)
            # What the tables say now, so nobody has to open the PDF to know it.
            tables = []
            for kind in ("PartsLists", "HoleTables2"):
                with contextlib.suppress(Exception):  # the views are updated all the same
                    for table in _items(getattr(doc, kind)):
                        # Text in a cell does not follow the model by itself.
                        if any(str(c.Header) == _CALLOUT for c in _items(table.Columns)):
                            fill_hole_types(table)
                        tables.append({"rows": _table_rows(table)})
            return {"status": "updated_all", "force_update": force_update, "tables": tables}
        except Exception as e:
            return error_result(e)
