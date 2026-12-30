"""The projection symbol and the scale in the title block of a drawing.

Both go on the sheet over its title block, not on the background, which every sheet of that size
shares. They have a layer of their own, so doing it again takes the old ones away first.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from typing import Any

from solidedge_mcp.backends.errors import error_result

from ..comutil import com_get
from ..constants import DrawingViewTypeConstants, TextHorizontalAlignmentConstants
from . import _sheet_layout as layout
from ._drawing import orientation_name
from ._sheet_layout import Box, Point
from ._tables import _items

LAYER = "Title block marks"

#: ISO 5456-2: the cone is as long as its large end is high, the small end is half as high.
_R = 0.0035
_GAP = 0.0035
_PAST = 0.001  # how far a centre line reaches past the shape
_SIZE = 4 * _R + _GAP + 2 * _PAST, 2 * _R + 2 * _PAST
_THICK, _THIN = 0.0005, 0.00025  # ISO 128 line group 0.5
_ROOM = 0.0008  # least distance to a line or a text
_STEP = 0.0005
_TO_LINE = 0.0008  # from the end of a text made smaller to the line of its cell
_SMALLEST = 0.6  # of its own size: smaller than that nobody reads it
#: Width of a letter for its height, with some room: 0.48 measured in the standard template.
_LETTER = 0.55

#: The word at the start of a cell that is to be filled in with something else.
_FIELD = re.compile(
    r"\s*(title|dwg|drawing|scale|rev|size|drawn|date|name|weight|mass|file|sheet|check|eng|mgr|"
    r"appr|material|finish|part|project|unless)\b",
    re.I,
)
#: Where a view stands from the front view in first angle: which coordinate, which way.
_FIRST = {"Right": (0, -1), "Left": (0, 1), "Top": (1, -1), "Bottom": (1, 1)}


def projection_angle(views: list[Any]) -> str | None:
    """'first' or 'third', from where the views really stand, or None when they do not say."""
    named = [(orientation_name(view), view.GetOrigin()) for view in views]
    said = set()
    for _, base in (each for each in named if each[0] == "Front"):
        for name, at in named:
            if name not in _FIRST:
                continue
            side, way = _FIRST[name]
            if abs(at[1 - side] - base[1 - side]) < 1e-5:  # in line, so folded from it
                said.add("first" if (at[side] - base[side]) * way > 0 else "third")
    return said.pop() if len(said) == 1 else None


def symbol(centre: Point, angle: str) -> tuple[list[Box], list[Box], list[tuple[Point, float]]]:
    """The thick lines, the centre lines and the circles of the symbol."""
    left, y = centre[0] - (4 * _R + _GAP) / 2, centre[1]
    first = angle == "first"
    small = left if first else left + 2 * _R + _GAP
    large = small + 2 * _R
    cx = large + _GAP + _R if first else left + _R
    r = _R / 2
    thick = [
        (small, y - r, small, y + r),
        (large, y - _R, large, y + _R),
        (small, y + r, large, y + _R),
        (small, y - r, large, y - _R),
    ]
    long = _R + _PAST
    thin = [
        (small - _PAST, y, large + _PAST, y),
        (cx - long, y, cx + long, y),
        (cx, y - long, cx, y + long),
    ]
    return thick, thin, [((cx, y), r), ((cx, y), _R)]


def _apart(a: Box, b: Box) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def cell_at(point: Point, lines: list[Box]) -> Box | None:
    """The cell of the title block round a point, or None when it is not closed on all sides."""
    x, y = point
    upright = [a for a in lines if a[2] - a[0] < 1e-6 and a[1] - 1e-6 <= y <= a[3] + 1e-6]
    level = [a for a in lines if a[3] - a[1] < 1e-6 and a[0] - 1e-6 <= x <= a[2] + 1e-6]
    left, right = [a[0] for a in upright if a[0] < x], [a[0] for a in upright if a[0] > x]
    low, high = [a[1] for a in level if a[1] < y], [a[1] for a in level if a[1] > y]
    if not (left and right and low and high):
        return None
    return max(left), max(low), min(right), min(high)


def room_for_symbol(
    lines: list[Box], texts: list[tuple[str, Box]], others: list[Box], area: Box
) -> Point | None:
    """The middle of the roomiest free place in a cell that has no field to fill in."""
    fields = [layout.middle(box) for text, box in texts if _FIELD.match(text)]
    best: tuple[int, float, float, Point] | None = None  # of equal places the right one
    across, up = (int((area[k + 2] - area[k]) / _STEP) for k in (0, 1))
    cells: dict[Box, bool] = {}
    for i in range(across + 1):
        for k in range(up + 1):
            spot = area[0] + i * _STEP, area[1] + k * _STEP
            cell = cell_at(spot, lines)
            if cell is None:
                continue
            if cell not in cells:
                cells[cell] = not any(
                    cell[0] < x < cell[2] and cell[1] < y < cell[3] for x, y in fields
                )
            if not cells[cell]:
                continue
            box = layout.around(spot, _SIZE)
            taken = [*lines, *(b for _, b in texts), *others]
            room = min(_apart(box, b) for b in taken)
            off = -abs(spot[1] - (cell[1] + cell[3]) / 2)
            here = round(room / _STEP), round(off, 6), spot[0], spot
            if room > _ROOM and (best is None or here > best):
                best = here
    return best[3] if best else None


def _letters(item: Any, box: Box) -> Box:
    """Where the letters of a text box are: its box may be a whole cell round a short text."""
    lines = re.split(r"[\r\n\v]", str(com_get(item, "Text", "") or ""))
    size = float(com_get(com_get(item, "Edit"), "TextSize", 0.0) or 0.0)
    wide = min(max(map(len, lines)) * size * _LETTER, box[2] - box[0]) or box[2] - box[0]
    side = com_get(item, "HorizontalAlignment")
    if side == TextHorizontalAlignmentConstants.igTextHzAlignLeft:
        return box[0], box[1], box[0] + wide, box[3]
    if side == TextHorizontalAlignmentConstants.igTextHzAlignCenter:
        middle = (box[0] + box[2]) / 2
        return middle - wide / 2, box[1], middle + wide / 2, box[3]
    return box


def _read_background(sheet: Any) -> tuple[list[Box], list[tuple[str, Box]]]:
    ground = sheet.Background
    lines = [b for item in _items(com_get(ground, "Lines2d")) if (b := layout.range_of(item))]
    texts: list[tuple[str, Box]] = []
    for name, words in (("TextBoxes", "Text"), ("Balloons", "BalloonText")):
        for item in _items(com_get(ground, name)):
            box = layout.range_of(item)
            if box is not None:
                box = _letters(item, box) if name == "TextBoxes" else box
                texts.append((str(com_get(item, words, "") or ""), box))
    return lines, texts


def _marks(sheet: Any) -> Iterator[Any]:
    for name in ("Lines2d", "Circles2d", "TextBoxes"):
        for item in _items(com_get(sheet, name)):
            if com_get(item, "Layer") == LAYER:
                yield item


def _shrink_to_cell(sheet: Any, lines: list[Box]) -> list[str]:
    """Make a property text, such as the author, smaller when it runs out of its cell.

    Only on this drawing: the template file is not touched.
    """
    smaller = []
    for item in _items(com_get(sheet.Background, "Balloons")):
        words = str(com_get(item, "BalloonDisplayedText", "") or "")
        box = layout.range_of(item) if words else None
        # shortcut: a text made smaller once stays as it is, because Solid Edge keeps telling the
        # old box until the file is opened again; measure anew when names change in one session.
        if box is None or com_get(item, "TextScale") != 1.0:
            continue
        cell = cell_at((box[0] + 0.001, (box[1] + box[3]) / 2), lines)
        if cell is None or box[2] <= cell[2]:
            continue
        scale = (cell[2] - _TO_LINE - box[0]) / (box[2] - box[0])
        if scale >= _SMALLEST:
            item.TextScale = round(scale, 3)
            smaller.append(words)
    return smaller


class TitleMarksMixin:
    """Mixin that fills in what the title block of the template leaves empty."""

    def fill_title_block(self) -> dict[str, Any]:
        """
        Draw the first or third angle symbol in the title block and write the scale in it.

        The angle comes from where the views stand, not from the template: a wrong
        symbol makes a shop read the part mirrored. Again after a change of the
        views, and the old marks go first.

        Returns:
            Dict with status, what was put where, and why when something was not
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_draft(doc)
            if err:
                return dict(err)
            sheet = doc.ActiveSheet
            for item in list(_marks(sheet)):
                item.Delete()
            if LAYER not in [str(layer.Name) for layer in _items(sheet.Layers)]:
                sheet.Layers.Add(LAYER)
            lines, texts = _read_background(sheet)
            # A detail stands anywhere, and its own scale is in its caption.
            views = [
                view
                for view in layout.views_on(sheet)
                if com_get(view, "DrawingViewType") != DrawingViewTypeConstants.igDetailView
            ]
            result: dict[str, Any] = {"status": "filled"}
            if smaller := _shrink_to_cell(sheet, lines):
                result["made_smaller_to_fit"] = smaller
            notes = []
            for reason in (
                self._draw_symbol(doc, sheet, views, lines, texts, result),
                self._write_scale(sheet, views, lines, texts, result),
            ):
                if reason:
                    notes.append(reason)
            if notes:
                result["note"] = " ".join(notes)
            if len(notes) == 2:
                return {"error": result["note"]}
            return result
        except Exception as e:
            return error_result(e)

    @staticmethod
    def _draw_symbol(
        doc: Any,
        sheet: Any,
        views: list[Any],
        lines: list[Box],
        texts: list[tuple[str, Box]],
        result: dict[str, Any],
    ) -> str | None:
        angle = projection_angle(views)
        if angle is None:
            return (
                "No projection symbol: the sheet has no front view with a top, bottom, left or "
                "right view in line with it, or those views contradict each other."
            )
        width, _ = layout.sheet_size(sheet)
        wide, high = layout._TITLE_BLOCK
        others = [b for name, b in layout.occupied(doc, sheet) if name != "title block"]
        others += [b for item in _items(sheet.TextBoxes) if (b := layout.range_of(item))]
        spot = room_for_symbol(lines, texts, others, (width - wide, 0.0, width, high))
        if spot is None:
            return (
                f"No projection symbol: the title block has no free place of "
                f"{_SIZE[0] * 1000:g} x {_SIZE[1] * 1000:g} mm for it."
            )
        thick, thin, circles = symbol(spot, angle)
        drawn = [(sheet.Lines2d.AddBy2Points(*line), "Visible", _THICK) for line in thick]
        drawn += [(sheet.Lines2d.AddBy2Points(*line), "Center", _THIN) for line in thin]
        drawn += [
            (sheet.Circles2d.AddByCenterRadius(*middle, radius), "Visible", _THICK)
            for middle, radius in circles
        ]
        for item, style, thickness in drawn:
            item.Style.LinearName = style
            item.Style.Width = thickness
            item.Layer = LAYER
        result["projection"] = angle
        result["box"] = list(layout.around(spot, _SIZE))
        return None

    @staticmethod
    def _write_scale(
        sheet: Any,
        views: list[Any],
        lines: list[Box],
        texts: list[tuple[str, Box]],
        result: dict[str, Any],
    ) -> str | None:
        scales = {
            round(float(view.ScaleFactor), 9)
            for view in views
            if orientation_name(view) not in (None, "Isometric")
        }
        if len(scales) != 1:
            return "No scale written: the straight views do not share one scale."
        label = next(
            (
                i
                for i, (text, _) in enumerate(texts)
                if re.fullmatch(r"\s*scale\s*:?\s*", text, re.I)
            ),
            None,
        )
        cell = cell_at(layout.middle(texts[label][1]), lines) if label is not None else None
        if label is None or cell is None:
            return "No scale written: the title block has no empty SCALE cell."
        text = layout.scale_text(scales.pop())
        box = texts[label][1]
        height = min(0.003, 0.6 * (cell[3] - cell[1]))
        start = box[2] + 0.001
        middle = (box[1] + box[3]) / 2
        item = sheet.TextBoxes.Add(start, middle, 0)
        item.Layer = LAYER
        item.Text = text
        item.Edit.TextSize = height
        item.Text = text  # the box grows to its text only when that is written
        own = layout.range_of(item)
        if own is None or own[2] > cell[2]:
            item.Delete()
            return f"No scale written: {text} does not fit in the SCALE cell."
        item.SetOrigin(start, middle + (own[3] - own[1]) / 2, 0)
        result["scale_text"] = text
        return None
