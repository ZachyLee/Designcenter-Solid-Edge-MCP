"""Where things are on a draft sheet, and where there is still room.

A drawing that Solid Edge accepts can still be useless: views on top of each
other, or half off the paper. Everything that puts something on a sheet asks
here for a place first and reports here what it ended up covering.

All numbers are metres of sheet space, boxes are ``(left, bottom, right, top)``.
Verified on Solid Edge 2026: ``DrawingView.Range()`` is the drawn geometry plus
6.35 mm on every side (more below a view with a caption).
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Iterator
from typing import Any

from ..comutil import com_get, late_bound

Box = tuple[float, float, float, float]
Point = tuple[float, float]

#: What DrawingView.Range() adds on each side of the drawn geometry.
VIEW_MARGIN = 0.00635
#: Between two views: room for a dimension line with its text.
GAP = 0.025
_FRAME = 0.010
_STEP = 0.005
_CLEAR = 0.005  # between something placed in a free spot and its neighbours

# ponytail: the title and revision blocks of the standard metric template,
# measured from the corner of the sheet. Their size is the same on every sheet
# size; read the background geometry if a customer template must be respected.
_TITLE_BLOCK = (0.153, 0.061)
_REVISION_BLOCK = (0.137, 0.030)

#: ISO 5455 scales, largest first.
SCALES = (10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005, 0.002, 0.001)


def scale_text(scale: float) -> str:
    """0.5 as '1:2', 2.0 as '2:1'."""
    if scale >= 1:
        return f"{scale:g}:1"
    return f"1:{round(1 / scale, 3):g}" if scale > 0 else str(scale)


def sheet_size(sheet: Any) -> Point:
    setup = sheet.SheetSetup
    return float(setup.SheetWidth), float(setup.SheetHeight)


def range_of(item: Any) -> Box | None:
    """The box an item on the sheet reports, or None when it has none yet."""
    try:
        x1, y1, x2, y2 = (float(v) for v in item.Range())
    except Exception:
        return None
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def bare_range(view: Any) -> Box | None:
    """``range_of`` a view without its caption, which Solid Edge counts in below the view.

    Marks the document as changed, so it is only for calls that change the sheet anyhow.
    """
    if not com_get(view, "DisplayCaption", False):
        return range_of(view)
    view.DisplayCaption = False
    try:
        return range_of(view)
    finally:
        view.DisplayCaption = True


def drawn_box(view: Any) -> Box | None:
    """The box of a view's drawn geometry: its range without the margin."""
    box = range_of(view)
    if box is None:
        return None
    m = VIEW_MARGIN
    if min(box[2] - box[0], box[3] - box[1]) <= 2 * m + 1e-7:
        return None  # nothing is drawn: an empty view is only its margin
    return box[0] + m, box[1] + m, box[2] - m, box[3] - m


def middle(box: Box) -> Point:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def around(centre: Point, size: Point) -> Box:
    w, h = size[0] / 2, size[1] / 2
    return centre[0] - w, centre[1] - h, centre[0] + w, centre[1] + h


def overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def inside_frame(box: Box, sheet: Any) -> bool:
    width, height = sheet_size(sheet)
    f = _FRAME - 1e-9
    return box[0] >= f and box[1] >= f and box[2] <= width - f and box[3] <= height - f


def views_on(sheet: Any) -> list[Any]:
    """The drawing views of a sheet, late bound (index 0 is the first)."""
    views = late_bound(sheet.DrawingViews)
    return [views.Item(i) for i in range(1, int(com_get(views, "Count", 0) or 0) + 1)]


def cut_line(plane: Any) -> list[Point]:
    """The corners of a section line on the sheet, from end to end: two for a straight one."""
    lines = com_get(com_get(plane, "Profile"), "Lines2d")
    corners: list[Point] = []
    for i in range(1, int(com_get(lines, "Count", 0) or 0) + 1):
        line = lines.Item(i)
        ends = [(float(p[0]), float(p[1])) for p in (line.GetStartPoint(), line.GetEndPoint())]
        if len(corners) == 2 and min(math.dist(corners[1], p) for p in ends) > 1e-6:
            corners.reverse()
        if corners and math.dist(corners[-1], ends[1]) < 1e-6:
            ends.reverse()
        corners += ends[1:] if corners else ends
    return corners


def table_boxes(table: Any, sheet_name: str) -> Iterator[Box]:
    """The boxes of a table's pages on one sheet. The origin is the top left corner."""
    pages = com_get(table, "Pages")
    for i in range(1, int(com_get(pages, "Count", 0) or 0) + 1):
        page = pages.Item(i)
        if page.Sheet == sheet_name:  # a name, not a Sheet object
            x, y = page.GetOrigin()
            yield float(x), float(y) - float(page.Height), float(x) + float(page.Width), float(y)


def occupied(doc: Any, sheet: Any, skip: int | None = None) -> list[tuple[str, Box]]:
    """Everything on the sheet that a new item must not cover.

    ``skip`` leaves out one view, by 0-based index: the one being placed.
    """
    width, height = sheet_size(sheet)
    taken: list[tuple[str, Box]] = [
        ("title block", (width - _TITLE_BLOCK[0], 0.0, width, _TITLE_BLOCK[1])),
        (
            "revision block",
            (width - _REVISION_BLOCK[0], height - _REVISION_BLOCK[1], width, height),
        ),
    ]
    for index, view in enumerate(views_on(sheet)):
        box = range_of(view)
        if box is not None and index != skip:
            taken.append((f"view {index}", box))
    for label, collection in (
        ("parts list", "PartsLists"),
        ("hole table", "HoleTables2"),
        ("bend table", "DraftBendTables"),
    ):
        tables = com_get(doc, collection)
        for i in range(1, int(com_get(tables, "Count", 0) or 0) + 1):
            with contextlib.suppress(Exception):
                taken += [(label, box) for box in table_boxes(tables.Item(i), sheet.Name)]
    for label, collection in (("balloon", "Balloons"), ("dimension", "Dimensions")):
        items = com_get(sheet, collection)
        for i in range(1, int(com_get(items, "Count", 0) or 0) + 1):
            box = range_of(items.Item(i))
            if box is not None:
                taken.append((label, box))
    return taken


def covered_by(box: Box, taken: list[tuple[str, Box]]) -> list[str]:
    return sorted({label for label, other in taken if overlap(box, other)})


def _steps(start: float, end: float) -> list[float]:
    return [start + i * _STEP for i in range(int((end - start) / _STEP + 1e-9) + 1)]


def free_spot(
    size: Point, sheet: Any, taken: list[tuple[str, Box]], near: Point | None = None
) -> Point | None:
    """The centre nearest to ``near`` where a box of this size covers nothing."""
    width, height = sheet_size(sheet)
    near = near or (width / 2, height / 2)
    size = size[0] + 2 * _CLEAR, size[1] + 2 * _CLEAR
    half_w, half_h = size[0] / 2 + _FRAME, size[1] / 2 + _FRAME
    spots = [
        (x, y) for x in _steps(half_w, width - half_w) for y in _steps(half_h, height - half_h)
    ]
    for spot in sorted(spots, key=lambda p: math.dist(p, near)):
        if not covered_by(around(spot, size), taken):
            return spot
    return None


def spot_beside(
    size: Point, base: Box, side: str, across: float, sheet: Any, taken: list[tuple[str, Box]]
) -> Point | None:
    """The first free centre on one side of ``base``: right, left, up or down.

    ``across`` is the coordinate that has to stay as it is, because a folded or
    section view is aligned with the view it came from.
    """
    upright = side in ("up", "down")
    half = (size[1] if upright else size[0]) / 2
    sign = 1 if side in ("right", "up") else -1
    edge = base[{"left": 0, "down": 1, "right": 2, "up": 3}[side]]
    # Both boxes hold the margin of a view already; GAP is between the geometry.
    along = edge + sign * (half + GAP - 2 * VIEW_MARGIN)
    while True:
        spot = (across, along) if upright else (along, across)
        box = around(spot, size)
        if not inside_frame(box, sheet):
            return None
        if not covered_by(box, taken):
            return spot
        along += sign * _STEP


def move_to(view: Any, centre: Point, axis: str | None = None, now: Box | None = None) -> None:
    """Put the middle of a view at a point. ``axis`` 'x' or 'y' moves it along that only.

    ``now`` is the box whose middle goes there; None takes the whole range, caption included.

    The origin of a view is not its middle (an assembly's is where its own
    origin falls), so it is moved by the difference. SetOrigin on an aligned
    view carries the views it is aligned with along, except along the fold.
    """
    now = now or range_of(view)
    if now is None:
        return
    at = middle(now)
    dx = 0.0 if axis == "y" else centre[0] - at[0]
    dy = 0.0 if axis == "x" else centre[1] - at[1]
    x, y = view.GetOrigin()
    view.SetOrigin(float(x) + dx, float(y) + dy)


def arrange(
    around_base: dict[str, Point], extras: list[Point], sheet: Any
) -> tuple[float, dict[str, Point], list[Point]] | None:
    """The largest standard scale at which a set of views fits, and their centres.

    ``around_base`` holds the full-size width and height of the view in the
    middle ('base') and of those folded from it ('left', 'right', 'up',
    'down'); ``extras`` those of the unaligned views (isometric, back), which
    go in a column on the right.
    """
    width, height = sheet_size(sheet)
    blocks = [
        (width - _TITLE_BLOCK[0], 0.0, width, _TITLE_BLOCK[1]),
        (width - _REVISION_BLOCK[0], height - _REVISION_BLOCK[1], width, height),
    ]
    base = around_base["base"]
    for scale in SCALES:
        columns = [around_base.get("left"), base, around_base.get("right")]
        widths = [c[0] * scale for c in columns if c]
        if extras:
            widths.append(max(e[0] for e in extras) * scale)
        rows = [around_base.get("down"), base, around_base.get("up")]
        heights = [r[1] * scale for r in rows if r]
        xs = _spread(widths, _FRAME, width - _FRAME)
        ys = _spread(heights, _FRAME, height - _FRAME)
        stack = _spread(
            [e[1] * scale for e in extras], _TITLE_BLOCK[1], height - _REVISION_BLOCK[1], GAP / 2
        )
        if xs is None or ys is None or stack is None:
            continue
        x_base, y_base = xs[1 if columns[0] else 0], ys[1 if rows[0] else 0]
        centres = {"base": (x_base, y_base)}
        if columns[0]:
            centres["left"] = (xs[0], y_base)
        if columns[2]:
            centres["right"] = (xs[2 if columns[0] else 1], y_base)
        if rows[0]:
            centres["down"] = (x_base, ys[0])
        if rows[2]:
            centres["up"] = (x_base, ys[2 if rows[0] else 1])
        extra_centres = [(xs[-1], y) for y in reversed(stack)]
        boxes = [
            around(centres[k], (v[0] * scale, v[1] * scale)) for k, v in around_base.items()
        ] + [
            around(c, (e[0] * scale, e[1] * scale))
            for c, e in zip(extra_centres, extras, strict=True)
        ]
        if not any(overlap(box, block) for box in boxes for block in blocks):
            return scale, centres, extra_centres
    return None


def _spread(sizes: list[float], start: float, end: float, gap: float = GAP) -> list[float] | None:
    """Centres of items in a row with equal room between them, or None if too tight."""
    room = (end - start - sum(sizes)) / (len(sizes) + 1)
    if room < gap:
        return None
    centres, at = [], start
    for size in sizes:
        centres.append(round(at + room + size / 2, 3))
        at += room + size
    return centres
