"""Read an open 2D drawing as views of a part: ``query_sheet(type="part_views")``."""

from __future__ import annotations

import contextlib
import json
import math
from collections.abc import Callable
from typing import Any, NamedTuple

from solidedge_mcp.backends.errors import error_result

from .. import drawing_lines as dl
from ..comutil import com_get, document_name, late_bound
from ..constants import DocumentTypeConstants, ViewOrientationConstants
from ..drawing_lines import CENTRE, DOT, HIDDEN, SNAP
from ..invoke import IN, OUT, VT_BYREF, VT_DISPATCH, VT_I4, VT_R8, Member, invoke_method
from ._base import NOT_A_DRAFT, ExportManagerBase

#: A chat client may cut a reply after 20,000 characters, and what it cuts is lost without a word.
MOST_CHARACTERS = 18_000
#: shortcut: a drawing is read one line at a time, about 3 ms each, and compared pair by pair
#: (2,500 lines: 14 s). Read by layer when a real part drawing passes this.
MOST_LINES = 3_000

_STRAIGHT = {
    ViewOrientationConstants.igFrontView: "front",
    ViewOrientationConstants.igBackView: "back",
    ViewOrientationConstants.igTopView: "top",
    ViewOrientationConstants.igBottomView: "bottom",
    ViewOrientationConstants.igRightView: "right",
    ViewOrientationConstants.igLeftView: "left",
}
#: draft.tlb > DimTypeConstants
_DIMENSIONS = {1: "linear", 2: "radius", 3: "angle", 4: "diameter", 5: "diameter", 9: "diameter"}


class Drawing(NamedTuple):
    name: str
    sheet: str
    #: Each view at true size in the axes of the part, with the function from sheet to part.
    views: list[tuple[dl.View, Callable[[dl.Point], dl.Point]]]
    dimensions: list[dl.Dimension]
    #: "third", "first" or None when the drawing does not tell. "known": Solid Edge made the views.
    angle: str | None
    projection: str
    #: True, False (the dimensions contradict the lines) or None (nothing to prove it with).
    to_scale: bool | None
    scale: str
    factor: float
    left_out: dict[str, int]
    warning: str | None
    texts: list[str]


def _mm(p: Any) -> dl.Point:
    return float(p[0]) * 1000, float(p[1]) * 1000


def _curves(
    holder: Any, prefix: str = "", to: Callable[[dl.Point], dl.Point] | None = None, **more: Any
) -> list[dl.Curve]:
    """The lines, arcs and circles of a sheet, a block or (``prefix`` "DV") a drawing view."""
    out: list[dl.Curve] = []
    line_types: dict[str, str] = {}
    for kind in ("Lines2d", "Arcs2d", "Circles2d"):
        items = com_get(holder, prefix + kind)
        nth, start, end = Member("Item"), Member("GetStartPoint", 2), Member("GetEndPoint", 2)
        centre_of, radius_of, sweep_of = (
            Member("GetCenterPoint", 2),
            Member("Radius"),
            Member("SweepAngle"),
        )
        layer, style_of = Member("Layer"), Member("Style")
        type_name, colour, width = Member("LinearName"), Member("LinearColor"), Member("Width")
        for i in range(1, int(com_get(items, "Count", 0) or 0) + 1):
            item = nth(items, i)
            if kind == "Lines2d":
                curve = dl.Curve(_mm(start(item)), _mm(end(item)))
            else:
                radius = float(radius_of(item)) * 1000
                if radius < DOT and not prefix:
                    out.append(dl.circle((0.0, 0.0), radius))  # an arrow head: only counted
                    continue
                centre = _mm(centre_of(item))
                if kind == "Circles2d":
                    curve = dl.circle(centre, radius)
                else:
                    curve = dl.arc(centre, _mm(start(item)), _mm(end(item)), float(sweep_of(item)))
                    # The end Solid Edge gives decides which way an arc of a mirrored block runs.
                    if math.dist(dl.at(curve, 1.0), curve.q) > 0.1:
                        curve = curve._replace(sweep=-curve.sweep)
            if prefix:
                curve = curve._replace(hidden=_is_hidden(item))
            else:
                style = style_of(item)
                name = str(type_name(style) or "")
                if name not in line_types:
                    line_types[name] = f"{name} {com_get(late_bound(style), 'DashName', '') or ''}"
                curve = curve._replace(
                    layer=str(layer(item) or ""),
                    line_type=line_types[name],
                    look=(colour(style), width(style)),
                )
            curve = curve._replace(**more)
            out.append(dl.move(curve, to) if to else curve)
    return out


def _is_hidden(item: Any) -> bool:
    """Does a line of a drawing view have a hidden line's style?"""
    with contextlib.suppress(Exception):
        found = invoke_method(
            late_bound(item),
            "GetSegmentedStyle",
            ((VT_I4, IN), *[(VT_BYREF | VT_R8, OUT)] * 4, (VT_BYREF | VT_DISPATCH, OUT)),
            1,
        )
        style = late_bound(found[-1])
        # The description of a line style ends in "Type=Dash".
        said = f"{com_get(style, 'Name', '')} {com_get(style, 'Description', '')}"
        return bool(HIDDEN.search(said)) and not CENTRE.search(said)
    return False


def _in_blocks(holder: Any, depth: int = 0, block: str = "") -> list[dl.Curve]:
    """The curves inside the blocks of a sheet: a DWG from Solid Edge has one block per view."""
    out: list[dl.Curve] = []
    blocks = com_get(holder, "BlockOccurrences")
    for i in range(1, int(com_get(blocks, "Count", 0) or 0) + 1):
        occurrence = late_bound(blocks.Item(i))
        inside = late_bound(com_get(occurrence, "BlockView"))
        if inside is None:
            continue

        def to(p: dl.Point, occurrence: Any = occurrence) -> dl.Point:
            return _mm(occurrence.BlockViewToOccurrence(p[0] / 1000, p[1] / 1000))

        name = block or f"block {i}"
        found = _curves(inside, block=name)
        if depth < 3:
            found += _in_blocks(inside, depth + 1, name)
        if not found:
            continue
        # A mirrored block turns arcs round, a scaled one changes radii.
        zero, right, up = to((0.0, 0.0)), to((100.0, 0.0)), to((0.0, 100.0))
        across = (right[0] - zero[0]) * (up[1] - zero[1]) - (right[1] - zero[1]) * (up[0] - zero[0])
        scale = math.dist(zero, right) / 100
        out += [dl.move(c, to, across < 0, scale) for c in found]
    return out


def _dimensions(sheet: Any) -> list[dl.Dimension]:
    out: list[dl.Dimension] = []
    items = com_get(sheet, "Dimensions")
    for i in range(1, int(com_get(items, "Count", 0) or 0) + 1):
        item = late_bound(items.Item(i))
        kind = _DIMENSIONS.get(com_get(item, "DimensionType"), "other")
        value = com_get(item, "Value")
        if not isinstance(value, float) or value == 0:
            continue
        points: list[dl.Point] = []
        with contextlib.suppress(Exception):
            points = [_mm(item.GetKeyPoint(k)) for k in range(min(5, int(item.KeyPointCount)))]
        parts = [com_get(item, name, "") for name in ("PrefixString", "SuffixString")]
        text = " ".join(str(part).strip() for part in parts if part and str(part).strip())
        shown = math.degrees(value) if kind == "angle" else value * 1000
        out.append(dl.Dimension(kind, shown, tuple(points), text))
    return out


def _made_views(sheet: Any) -> list[dl.View]:
    """The views Solid Edge made from a model, at true size, named by the side they show."""
    views: list[dl.View] = []
    items = com_get(sheet, "DrawingViews")
    for i in range(1, int(com_get(items, "Count", 0) or 0) + 1):
        view = late_bound(items.Item(i))
        curves = [
            c
            for c in _curves(view, "DV")
            if (dl.length(c) >= SNAP if not c.round else c.radius >= DOT)
        ]
        if not curves:
            continue
        name = ""
        with contextlib.suppress(Exception):
            if com_get(view, "DrawingViewType") == 1:  # igPrincipleView
                name = _STRAIGHT.get(int(view.ViewOrientation()[-1]), "")
        if name in [v.name for v in views]:
            name = ""  # the same side again, such as a second model on the sheet
        how = "as Solid Edge made it" if name else "a section, a detail or an isometric view"
        views.append(dl.View(name, curves, dl.box_of(curves), how))
    return views


def _sheets(doc: Any) -> list[Any]:
    """The active sheet first, then the other ones that are no backgrounds."""
    active = doc.ActiveSheet
    sheets = [late_bound(doc.Sheets.Item(i)) for i in range(1, int(doc.Sheets.Count) + 1)]
    rest = [s for s in sheets if com_get(s, "SectionType") in (0, 3) and s.Name != active.Name]
    return [late_bound(active), *rest]


def read_drawing(doc: Any) -> Drawing | dict[str, Any]:
    """The views of the first sheet that shows a part, or an error dict."""
    seen = []
    for sheet in _sheets(doc):
        name = str(sheet.Name)
        made = _made_views(sheet)
        if made:
            dimensions = _dimensions(sheet)
            views = dl.true_views(made, 1.0)
            return Drawing(
                document_name(doc),
                name,
                views,
                [d._replace(points=()) for d in dimensions],
                "known",
                "The views are named by Solid Edge, which made them from a model.",
                True,
                "True size, taken from the model of the drawing.",
                1.0,
                {},
                None,
                _texts(sheet)[0],
            )
        count = sum(int(com_get(com_get(sheet, k), "Count", 0) or 0) for k in ("Lines2d", "Arcs2d"))
        if count > MOST_LINES:
            return {
                "error": f"Sheet {name} has {count} lines, more than the {MOST_LINES} read "
                "in one go. This is no drawing of one part, or needs its other layers taken out.",
            }
        curves = _curves(sheet) + _in_blocks(sheet)
        if not curves:
            seen.append(name)
            continue
        texts, places = _texts(sheet)
        dimensions = _dimensions(sheet)
        groups, angle, left_out, warning = dl.sort_out(
            curves, list(zip(texts, places, strict=True)), dimensions
        )
        if not groups:
            seen.append(name)
            continue
        named, projection = dl.name_views(groups, angle)
        ratio, agree, of = dl.true_scale(dimensions)
        to_scale = None if ratio is None else agree * 2 >= of
        factor = ratio if ratio and to_scale else 1.0
        if to_scale:
            scale = (
                f"True size, proven: {agree} of {of} length dimensions agree with the drawn lines"
                + ("." if factor == 1.0 else f" times {round(factor, 6):g}.")
            )
        elif to_scale is None:
            scale = (
                "NOT PROVEN: the drawing has no length dimension to compare with. The sizes are as "
                "drawn on the sheet, so the real part may be larger or smaller. Ask for one size."
            )
        else:
            scale = (
                f"NOT TO SCALE: only {agree} of {of} length dimensions agree with the drawn lines. "
                "Take the sizes from the dimensions, not from the lines."
            )
        return Drawing(
            document_name(doc),
            name,
            dl.true_views(named, factor),
            dimensions,
            angle,
            projection,
            to_scale,
            scale,
            factor,
            left_out,
            warning,
            texts,
        )
    return {
        "error": f"No lines of a part found on this drawing (looked at: {', '.join(seen)}). A scan "
        "or a picture has no lines to read."
    }


def _texts(sheet: Any) -> tuple[list[str], list[dl.Point]]:
    texts, places = [], []
    items = com_get(sheet, "TextBoxes")
    for i in range(1, int(com_get(items, "Count", 0) or 0) + 1):
        item = late_bound(items.Item(i))
        text = str(com_get(item, "Text", "") or "").strip()
        with contextlib.suppress(Exception):
            places.append(_mm(item.GetOrigin()))
            texts.append(text)
    return texts, places


def measured_sizes(drawing: Drawing) -> dict[str, Any]:
    """The reply's part on sizes that no dimension of the drawing gives."""
    if drawing.angle == "known":
        return {}  # the views of a model: every size is the model's own
    sizes = dl.not_given(drawing.views, drawing.dimensions, drawing.factor, drawing.texts)
    if not sizes:
        return {"not_dimensioned_mm": "None: every size has a dimension on the drawing."}
    return {
        "not_dimensioned_mm": sizes,
        "tell_the_user": "The drawing gives no dimension for the sizes in not_dimensioned_mm: they "
        "are measured from its lines. Name them in your answer (group many) and ask the user to "
        "check them.",
    }


def _said_of(drawing: Drawing) -> list[dict[str, Any]]:
    """Every view described, with the dimensions that stand at it."""
    said = [dl.describe(view) for view, _ in drawing.views]
    for number, one in enumerate(said, 1):
        if one["view"] == "not named":
            one["view"] = f"view {number}"
    for d in drawing.dimensions:
        places = [
            sum(dl.on_view(to(p), view.box) for p in d.points) if d.points else 0
            for view, to in drawing.views
        ]
        if not any(places):
            continue
        k = places.index(max(places))
        view, to = drawing.views[k]
        said[k].setdefault("dimensions", []).append(dl.say_dimension(d, view, to, drawing.factor))
    return said


class ReadDrawingMixin(ExportManagerBase):
    """Mixin that reads a drawing as views of a part."""

    def get_part_views(self, view: str = "") -> dict[str, Any]:
        """The views of the part on the active drawing, or the one called ``view``."""
        try:
            doc = self.doc_manager.get_active_document()
            if com_get(doc, "Type") != DocumentTypeConstants.igDraftDocument:
                return {"error": NOT_A_DRAFT}
            drawing = read_drawing(doc)
            if isinstance(drawing, dict):
                return drawing
            said = _said_of(drawing)
            names = [one["view"] for one in said]
            if view and view not in names:
                return {"error": f"No view {view!r}. This drawing has: {', '.join(names)}"}
            reply: dict[str, Any] = {
                "status": "ok",
                "sheet_name": drawing.sheet,
                "read_this": "Lengths in mm at true size. Each view is in the axes of the part "
                "(front x,z; right y,z; top x,y), with the corner of the part at 0,0,0. outline "
                "and areas_inside are closed: draw each with its own draw_profile call. When the "
                "part is built, compare: query_body(property='against_drawing').",
                "scale": drawing.scale,
                "projection": drawing.projection,
            }
            if drawing.warning:
                reply["warning"] = drawing.warning
            if not view:
                reply |= measured_sizes(drawing)
                reply["notes"] = dl.notes_of(drawing.texts)
                if drawing.left_out:
                    reply["not_part_of_the_part"] = drawing.left_out
                if unplaced := [d for d in drawing.dimensions if not d.points]:
                    reply["dimensions_mm"] = [
                        f"{d.kind} {round(d.value, 3):g} {d.text}".strip() for d in unplaced
                    ]
            reply["views_mm"] = [one for one in said if view in ("", one["view"])]
            return _that_fits(reply)
        except Exception as e:
            return error_result(e)


def _that_fits(reply: dict[str, Any]) -> dict[str, Any]:
    """The reply with whole views taken out until it is short enough, each still named."""

    def size(value: Any) -> int:
        return len(json.dumps(value))

    views = reply["views_mm"]
    while size(reply) > MOST_CHARACTERS and len(views) > 1:
        k = max(range(len(views)), key=lambda i: size(views[i]))
        if "left_out" in views[k]:
            break
        name = views[k]["view"]
        views[k] = {
            "view": name,
            "size": views[k]["size"],
            "left_out": f"Too long for one reply: query_sheet(type='part_views', view='{name}')",
        }
    for key in ("hidden_lines", "other_lines", "areas_inside"):
        for one in views:
            if size(reply) > MOST_CHARACTERS and key in one:
                many = len(one[key])
                while one[key] and size(reply) > MOST_CHARACTERS:
                    one[key] = one[key][: len(one[key]) * 3 // 4]
                one[f"{key}_left_out"] = f"{many - len(one[key])} of {many}, the smallest or last"
    return reply
