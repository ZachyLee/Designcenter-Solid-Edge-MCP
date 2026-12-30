"""Where a size stands on a draft sheet: put it at a point, read where it is, say what it covers.

Solid Edge says nowhere what its placing properties mean. Measured on Solid Edge 2026:

* ``TrackDistance`` of a linear size is how far its line stands from the measured points, and which
  way is plus differs from size to size. Of an angle it is the radius of the arc. Of the radius
  of a circle, and of its diameter made with ``AddRadialDiameter``, it is the angle of the line in
  radians. On an arc it is, for both, how far along the arc the arrow stands, 0 at the one end
  and 1 at the other, and the sign does not count.
* ``BreakPosition`` 2 puts the text between the arrows, ``BreakDistance`` being the share of the
  way; 1 and 3 put it past one end or the other, ``BreakDistance`` being how far.
* ``GetDisplayData`` gives the lines and the texts as drawn; a text starts at its upper left corner.

So a size is moved, read back, and moved by what is still missing. Metres of sheet space.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from ..comutil import com_get, late_bound
from . import _sheet_layout as layout
from ._locate import view_mapper
from ._read_drawing import _curves
from ._sheet_layout import Box, Point

Line = tuple[Point, Point]

LINEAR, RADIAL, ANGULAR, DIAMETER = 1, 2, 3, 4  # DimTypeConstants
_ORDINATE = 8
_MARK_UP = 0.003
_BETWEEN = 2
_PAST_AN_END = (1, 3)
_TEXT_HEIGHT = 0.0035
# shortcut: the width of a letter for its height in the fonts of the ISO style, measured on
# "117,48" and "51,09"; read the font when a template with a much wider one must be respected.
_LETTER = 0.48
_SYMBOL = 1.7  # the diameter sign, with the room after it
_NEAR = 0.0005
_ON_EDGE = 0.0002
_TOO_CLOSE = 0.003  # two size lines side by side nearer than this read as one
# From the drawn view to the middle of the first text beside it, so that the size line stands
# 10 mm off: the text is below a line on the right or below a view, else on its far side.
_CLEAR = (0.007, 0.0125)
_ASIDE = 0.004  # from the arrows to a text that has no room between them
_NEXT = 0.008  # from one row of sizes to the next
_ROWS = 8


class Text(NamedTuple):
    """The text of a size as a turned rectangle: its middle, its direction and its half sizes."""

    middle: Point
    along: Point
    half: Point

    def crossed_by(self, line: Line) -> bool:
        """Whether a line runs through the rectangle (cut to it side by side: Liang-Barsky)."""
        (ax, ay), (bx, by) = (self._own(p) for p in line)
        first, last = 0.0, 1.0
        for start, step, half in ((ax, bx - ax, self.half[0]), (ay, by - ay, self.half[1])):
            if abs(step) < 1e-9:
                if abs(start) >= half:
                    return False
                continue
            ends = sorted(((-half - start) / step, (half - start) / step))
            first, last = max(first, ends[0]), min(last, ends[1])
        return first < last

    def sides(self) -> list[Line]:
        (x, y), (u, v), (w, h) = self
        corners = [
            (x + a * w * u - b * h * v, y + a * w * v + b * h * u)
            for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ]
        return list(zip(corners, corners[1:] + corners[:1], strict=True))

    def covers(self, other: Text) -> bool:
        x, y = self._own(other.middle)
        inside = abs(x) < self.half[0] and abs(y) < self.half[1]
        return inside or any(self.crossed_by(side) for side in other.sides())

    def _own(self, p: Point) -> Point:
        (u, v), dx, dy = self.along, p[0] - self.middle[0], p[1] - self.middle[1]
        return dx * u + dy * v, dy * u - dx * v


def read(size: Any) -> tuple[Text | None, list[Line]]:
    """The text of a size and its straight lines, as they stand on the sheet."""
    try:
        shown = late_bound(size.GetDisplayData())
        found = [shown.GetTextAtIndexEx(i) for i in range(int(shown.GetTextCountEx()))]
        lines = []
        for i in range(int(shown.GetLineCount())):
            x1, y1, _, x2, y2, _ = (float(v) for v in shown.GetLineAtIndex(i))
            lines.append(((x1, y1), (x2, y2)))
        if not found:
            return None, lines
        high = float(com_get(com_get(size, "Style"), "Height", 0) or _TEXT_HEIGHT)
        u, v = float(found[0][4]), float(found[0][5])
        starts = [(float(t[1]) * u + float(t[2]) * v) for t in found]
        rows = [str(t[0]).split("\r") for t in found]
        ends = [
            s + high * (_SYMBOL if row == ["O"] else _LETTER * max(map(len, row)))
            for s, row in zip(starts, rows, strict=True)
        ]
        high *= max(map(len, rows))  # the rows of a note stand one text height apart
        wide = max(ends) - min(starts)
        x, y = float(found[0][1]), float(found[0][2])
    except Exception:
        return None, []
    middle = (x + u * wide / 2 + v * high / 2, y + v * wide / 2 - u * high / 2)
    return Text(middle, (u, v), (wide / 2, high / 2)), lines


def is_zero_mark(size: Any) -> bool:
    """Whether this is the mark of where X or Y starts: an ordinate size of nothing."""
    return com_get(size, "DimensionType") == _ORDINATE and com_get(size, "Value") == 0


def clear_zero_mark(size: Any) -> None:
    """Take the name of an upright zero mark off its line, which is an edge of the view.

    Any text offset puts it beside the line, to the left; the first number is then how far it
    stands along the line. The level mark has its name beside the line on its own.
    """
    text, _ = read(size)
    if text is not None and abs(text.along[1]) > 0.5:
        size.SetTextOffsets(_MARK_UP, 0.0)


def _at(size: Any) -> Text:
    text, _ = read(size)
    if text is None:
        raise ValueError("Solid Edge does not say where the text of this size is.")
    return text


def _along(size: Any, wanted: Callable[[Text], float], share: float | None, past: float) -> None:
    """Slide the text on its line. ``wanted`` gives how far it still has to go."""
    # Counted from the one end or from the other: Solid Edge does not say which, so try both.
    if share is None:
        places = [(end, past) for end in _PAST_AN_END]
    else:
        places = [(_BETWEEN, share), (_BETWEEN, 1 - share)]

    def off(place: tuple[int, float]) -> float:
        size.BreakPosition, size.BreakDistance = place
        return abs(wanted(_at(size)))

    size.BreakPosition, size.BreakDistance = min(places, key=off)


def _put_linear(size: Any, at: Point) -> None:
    size.BreakPosition, size.BreakDistance = _BETWEEN, 0.5
    size.TrackDistance = 0.0
    zero = _at(size)
    size.TrackDistance = 0.03
    there = _at(size).middle
    step = (there[0] - zero.middle[0]) / 0.03, (there[1] - zero.middle[1]) / 0.03
    size.TrackDistance = (at[0] - zero.middle[0]) * step[0] + (at[1] - zero.middle[1]) * step[1]
    text, lines = read(size)
    if text is None:
        return
    u, v = text.along

    def still(now: Text) -> float:
        return (at[0] - now.middle[0]) * u + (at[1] - now.middle[1]) * v

    off = still(text)
    if abs(off) < _NEAR:
        return
    half = _measured(lines, text.along) / 2
    if abs(off) < half:
        _along(size, still, 0.5 + off / (2 * half), 0.0)
    else:
        _along(size, still, None, max(abs(off) - half - text.half[0], 0.001))


def _measured(lines: list[Line], along: Point) -> float:
    """How far apart the ends of a linear size are, on the sheet: from its extension lines.

    Its own line can be longer: the arrows of a short size stand outside. Without extension lines
    it stands between the measured points.
    """
    (u, v), own = along, [each for each in lines if _parallel(each, along)]
    across = [x * u + y * v for each in lines if each not in own for x, y in each]
    return max(across) - min(across) if across else max((math.dist(*e) for e in own), default=0.0)


def _put_round(size: Any, at: Point, kind: int) -> None:
    size.BreakPosition, size.BreakDistance = _BETWEEN, 0.5
    _, lines = read(size)
    if not lines:
        return
    start, end = max(lines, key=lambda each: math.dist(*each))
    centre = start if kind == RADIAL else layout.middle((*start, *end))
    radius = math.dist(centre, end)
    arc = _arc_of(size, centre)
    # The arrow of a radius has to stay on its arc: a text on the hollow side goes past the centre.
    turned = 0.0
    if arc:
        turned = min(0.0, math.pi, key=lambda more: _share(arc, _way(centre, at) + more)[1])
    edge = 0.0 if turned and kind == RADIAL else radius  # a diameter goes on to the other side
    aim = at
    for _ in range(2):  # the text stands above its line, so the second time by what was missed
        way, off = _way(centre, aim) + turned, 0.0
        size.TrackDistance = way
        if arc:
            size.TrackDistance, off = _share(arc, way)
            way = arc[0] + size.TrackDistance * arc[1]
        # How far out along the line, which is not where it was asked when that is beside the arc.
        far = abs((at[0] - centre[0]) * math.cos(way) + (at[1] - centre[1]) * math.sin(way))
        text = _at(size)

        def still(now: Text) -> float:
            return math.dist(now.middle, at)

        if kind == DIAMETER and far < radius:
            _along(size, still, (far + radius) / (2 * radius), 0.0)
        elif kind == RADIAL and far < radius and not turned:
            _along(size, still, far / radius, 0.0)
        else:
            _along(size, still, None, max(far - edge - text.half[0], 0.001))
        got = _at(size).middle
        if off or math.dist(got, at) < _NEAR:
            return
        aim = aim[0] + at[0] - got[0], aim[1] + at[1] - got[1]


def _way(centre: Point, p: Point) -> float:
    return math.atan2(p[1] - centre[1], p[0] - centre[0])


def _arc_of(size: Any, centre: Point) -> tuple[float, float] | None:
    """Where the arc under a size starts and how far it turns, None under a full circle."""

    def arrow(track: float) -> float:
        size.TrackDistance = track
        _, lines = read(size)
        return _way(centre, max(lines, key=lambda each: math.dist(*each))[1])

    start, there, back = arrow(0.0), arrow(0.25), arrow(-0.25)
    if abs(math.remainder(there - back, math.tau)) > 0.001:
        return None  # on a circle the sign counts
    return start, 4 * math.remainder(there - start, math.tau)


def _share(arc: tuple[float, float], way: float) -> tuple[float, float]:
    """How far along the arc a direction is, and by how much it misses the arc (radians).

    A miss goes to just inside the nearer end: on the end itself the next curve starts.
    """
    start, turn = arc
    on = math.copysign(1, turn) * (way - start) % math.tau
    if on <= abs(turn):
        return on / abs(turn), 0.0
    after, before = on - abs(turn), math.tau - on
    return (0.95, after) if after < before else (0.05, before)


def _put_angle(size: Any, at: Point | None, value: float | None) -> None:
    """Choose which of the four angles between two lines is shown, and how far out."""
    value = float(size.Value) if value is None else value
    centre = _arc_centre(size)
    best = None
    for quadrant in range(4):
        size.SetQuadrant(quadrant)
        if abs(float(size.Value) - value) > 0.001:
            continue
        if at is None:
            return
        size.TrackDistance = max(math.dist(centre, at), 0.005) if centre else size.TrackDistance
        off = math.dist(_at(size).middle, at)
        if best is None or off < best[0]:
            best = (off, quadrant)
    if best and at is not None:
        size.SetQuadrant(best[1])  # this puts the arc back where it was
        if centre:
            size.TrackDistance = max(math.dist(centre, at), 0.005)


def _arc_centre(size: Any) -> Point | None:
    with contextlib.suppress(Exception):
        a = [float(v) for v in late_bound(size.GetDisplayData()).GetArcAtIndex(0)]
        (x1, y1), (x2, y2), (x3, y3) = (a[0], a[1]), (a[3], a[4]), (a[6], a[7])
        d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
        s1, s2, s3 = x1 * x1 + y1 * y1, x2 * x2 + y2 * y2, x3 * x3 + y3 * y3
        return (
            (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d,
            (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d,
        )
    return None


def put(size: Any, at: Point | None, value: float | None = None) -> str | None:
    """Put the middle of a size's text at a point; the line goes with it. An error text, or None.

    ``value``: for an angle, which of the angles between its two lines is meant (radians).
    """
    kind = com_get(size, "DimensionType")
    if kind == ANGULAR:
        _put_angle(size, at, value)
    elif at is None:
        return None
    elif kind == LINEAR:
        _put_linear(size, at)
    elif kind in (RADIAL, DIAMETER):
        _put_round(size, at, kind)
    else:
        return (
            "This kind of size can not be moved. Delete it and make it again with dim_x and dim_y."
        )
    return None


def _parallel(line: Line, along: Point) -> bool:
    (x1, y1), (x2, y2) = line
    long = math.hypot(x2 - x1, y2 - y1)
    return long > 1e-6 and abs((x2 - x1) * along[1] - (y2 - y1) * along[0]) < 0.01 * long


def _on_one_line(a: Line, b: Line, near: float = _ON_EDGE) -> float:
    """How far two lines run on top of each other, or nearer to each other than ``near``."""
    (x, y), end = a
    long = math.dist(*a)
    if long < 1e-6:
        return 0.0
    u, v = (end[0] - x) / long, (end[1] - y) / long
    if any(abs((q[1] - y) * u - (q[0] - x) * v) > near for q in b):
        return 0.0
    ends = sorted((q[0] - x) * u + (q[1] - y) * v for q in b)
    return min(long, ends[1]) - max(0.0, ends[0])


def section_marks(view: Any) -> Iterator[tuple[str, Box]]:
    """Where a section line runs, and its letters, each with its arrow to the line."""
    cuts = com_get(view, "CuttingPlanes")
    for i in range(1, int(com_get(cuts, "Count", 0) or 0) + 1):
        with contextlib.suppress(Exception):
            cut = cuts.Item(i)
            corners = layout.cut_line(cut)
            for (x1, y1), (x2, y2) in zip(corners, corners[1:], strict=False):
                if min(abs(x2 - x1), abs(y2 - y1)) < 1e-6:  # the box of a slanting one is not it
                    yield "line", (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            half = float(cut.TextHeight) / 2
            for at_start in (True, False):
                x, y = cut.GetCaptionPosition(at_start)
                ex, ey = min((corners[0], corners[-1]), key=lambda end: math.dist(end, (x, y)))
                low, high = (min(x, ex) - half, min(y, ey) - half), (max(x, ex), max(y, ey))
                yield "arrow", (*low, high[0] + half, high[1] + half)


def _pieces(view: Any) -> list[Line]:
    """The drawn lines of a view on the sheet, the round ones as short straight pieces."""
    from .. import drawing_lines as dl

    to = view_mapper(view)
    pieces: list[Line] = []
    for curve in _curves(view, "DV"):
        many = 24 if curve.centre else 1
        points = [dl.at(curve, k / many) for k in range(many + 1)]
        placed = [to(x / 1000, y / 1000) for x, y in points]
        pieces += zip(placed, placed[1:], strict=False)
    return pieces


class Sheet:
    """What stands on a sheet, read once, to ask it about one or about all sizes."""

    def __init__(self, sheet: Any) -> None:
        self.sheet = sheet
        self.views = [
            (index, box, view)
            for index, view in enumerate(layout.views_on(sheet))
            if (box := layout.drawn_box(view)) is not None
        ]
        self._pieces: dict[int, list[Line]] = {}
        items = com_get(sheet, "Dimensions")
        self.sizes = [
            read(items.Item(i)) for i in range(1, int(com_get(items, "Count", 0) or 0) + 1)
        ]
        self.others = list(self._others())

    def _others(self) -> Iterator[tuple[str, Box]]:
        width, height = layout.sheet_size(self.sheet)
        wide, high = layout._TITLE_BLOCK
        yield "the title block", (width - wide, 0.0, width, high)
        for index, _, view in self.views:
            for name, there in section_marks(view):
                yield f"the section {name} of view {index}", there
        for label, name in (("text_box", "TextBoxes"), ("balloon", "Balloons")):
            items = com_get(self.sheet, name)
            for i in range(1, int(com_get(items, "Count", 0) or 0) + 1):
                item = items.Item(i)
                box = layout.range_of(item)
                if box is None:
                    continue
                if name == "Balloons":  # its box holds the leader too: only the text counts
                    text, _ = read(item)
                    box = _box(text) if text else box
                yield f"{label} {i - 1}", box

    def pieces(self, index: int, view: Any) -> list[Line]:
        if index not in self._pieces:
            self._pieces[index] = _pieces(view)
        return self._pieces[index]

    def about(self, index: int) -> dict[str, Any]:
        """Where size ``index`` stands, whether that is on the part, and what it covers."""
        text, lines = self.sizes[index]
        if text is None:
            return {}
        own = [each for each in lines if _parallel(each, text.along)]
        # Of an ordinate or a leader every line is its own; of a linear size the longest is it.
        line = max(own, key=lambda each: math.dist(*each), default=None)
        stands = self._stands(text, lines, line, index)
        if is_zero_mark(com_get(self.sheet, "Dimensions").Item(index + 1)):
            # It marks the edge it is measured from, so its line runs along that edge.
            stands["touches"] = [t for t in stands["touches"] if "on an edge of view" not in t]
        return stands

    def about_balloon(self, index: int) -> dict[str, Any]:
        """The same for the text of a balloon. Its leader is meant to run over the part."""
        text, _ = read(com_get(self.sheet, "Balloons").Item(index + 1))
        return self._stands(text, [], None, None, f"balloon {index}") if text else {}

    def _stands(
        self,
        text: Text,
        lines: list[Line],
        line: Line | None,
        index: int | None,
        itself: str = "",
    ) -> dict[str, Any]:
        box = _box(text)
        touches: list[str] = []
        on_part = False
        for at, drawn, view in self.views:
            on_part |= _holds(drawn, text.middle)
            if not layout.overlap(drawn, _grown(_box_of(text, line))):
                continue
            pieces = self.pieces(at, view)
            if any(text.crossed_by(piece) for piece in pieces):
                touches.append(f"text on a line of view {at}")
            if line and sum(_on_one_line(line, piece) for piece in pieces) > 0.001:
                touches.append(f"size line on an edge of view {at}")
        for other, (words, drawn_lines) in enumerate(self.sizes):
            if other == index or words is None:
                continue
            if text.covers(words):
                touches.append(f"text on the text of dimension {other}")
            elif any(text.crossed_by(each) for each in drawn_lines):
                touches.append(f"text on a line of dimension {other}")
            elif any(words.crossed_by(each) for each in lines):
                touches.append(f"line through the text of dimension {other}")
            elif line and any(_on_one_line(line, each, _TOO_CLOSE) > 0.001 for each in drawn_lines):
                touches.append(f"size line on the line of dimension {other}")
        for name, there in self.others:
            if name == itself:
                continue
            if layout.overlap(box, there):
                touches.append(f"text on {name}")
            elif line and _crosses(line, there):
                touches.append(f"size line through {name}")
        if not layout.inside_frame(box, self.sheet):
            touches.append("text outside the frame of the sheet")
        return {"text_at": list(text.middle), "on_part": on_part, "touches": touches}


def _box(text: Text) -> Box:
    return _box_of(text, None)


def _box_of(text: Text, line: Line | None) -> Box:
    points = [p for side in text.sides() for p in side] + list(line or ())
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _crosses(line: Line, box: Box) -> bool:
    half = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
    return Text(layout.middle(box), (1.0, 0.0), half).crossed_by(line)


def _grown(box: Box) -> Box:
    return box[0] - _NEAR, box[1] - _NEAR, box[2] + _NEAR, box[3] + _NEAR


def _holds(box: Box, p: Point) -> bool:
    return box[0] < p[0] < box[2] and box[1] < p[1] < box[3]


def _index_of_last(sheet: Any) -> int:
    return int(com_get(com_get(sheet, "Dimensions"), "Count", 0) or 0) - 1


def report(sheet: Any, index: int | None = None) -> dict[str, Any]:
    """``Sheet.about`` for one size, the last made by default. Never the reason a size fails."""
    with contextlib.suppress(Exception):
        index = _index_of_last(sheet) if index is None else index
        return {"dimension_index": index, **Sheet(sheet).about(index)}
    return {}


def report_balloon(sheet: Any, index: int | None = None) -> dict[str, Any]:
    """``Sheet.about_balloon``, the last made by default. Never the reason a balloon fails."""
    with contextlib.suppress(Exception):
        count = int(com_get(com_get(sheet, "Balloons"), "Count", 0) or 0)
        return Sheet(sheet).about_balloon(count - 1 if index is None else index)
    return {}


def beside_the_view(size: Any, sheet: Any, view_index: int, upright: bool, room: float) -> None:
    """A size across or up a view goes outside it, in the first free row, the nearer side first.

    Without a free row it goes where it covers least. ``room``: how far apart the measured points
    are on the sheet, in the direction of the size.
    """
    now = Sheet(sheet)
    drawn = next((box for index, box, _ in now.views if index == view_index), None)
    text = now.sizes[-1][0] if now.sizes else None
    if drawn is None or text is None:
        return
    side = 0 if upright else 1
    low, high, here = drawn[side], drawn[side + 2], text.middle[side]
    ways = [(-1, low), (1, high)]
    if here - low > high - here:
        ways.reverse()
    along = text.middle[1 - side]
    if room < 2 * text.half[0] + 0.001:
        along += room / 2 + text.half[0] + _ASIDE
    spots = [
        edge + sign * (_CLEAR[(sign < 0) == upright] + row * _NEXT)
        for sign, edge in ways
        for row in range(_ROWS)
    ]
    _first_clear(size, [(out, along) if upright else (along, out) for out in spots], now)


def clear_of_all(size: Any, sheet: Any, spots: list[Point]) -> None:
    """The first of these places where a size covers nothing, else the one where it covers least."""
    now = Sheet(sheet)
    if now.sizes and now.sizes[-1][0] is not None:
        _first_clear(size, spots, now)


def _first_clear(size: Any, spots: list[Point], now: Sheet) -> None:
    best: tuple[int, Point] | None = None
    for spot in spots:
        put(size, spot)
        now.sizes[-1] = read(size)
        many = len(now.about(len(now.sizes) - 1).get("touches", []))
        if best is None or many < best[0]:
            best = (many, spot)
        if many == 0:
            return
    if best:
        put(size, best[1])


def values(sizes: Any) -> list[float]:
    """The value of every size on the sheet, in order."""
    return [float(getattr(sizes.Item(i + 1), "Value", 0) or 0) for i in range(sizes.Count)]


def changed(before: list[float], sizes: Any) -> dict[str, Any]:
    """The sizes that read something else since another one was deleted.

    Without its zero mark the first ordinate size becomes the new zero, and the others are
    measured from there.
    """
    now = values(sizes)
    other = [i for i, (a, b) in enumerate(zip(before, now, strict=False)) if abs(a - b) > 1e-9]
    if not other:
        return {}
    return {
        "changed_dimensions": other,
        "warning": "You deleted the zero mark these sizes were measured from. They now read "
        "something else, the first one 0. Delete them and make them again.",
    }


def shared_zero(sheet: Any, new: Any) -> Any:
    """The zero mark to measure from: the one that stands on the same spot already, if any.

    Two marks on one spot look like one doubled, and deleting the double turned sizes into 0.
    """
    spot = read(new)[0]
    sizes = sheet.Dimensions
    for i in range(sizes.Count - 1):
        old = sizes.Item(i + 1)
        if float(getattr(old, "Value", 1) or 0):
            continue
        there = read(old)[0]
        if spot and there and math.dist(spot.middle, there.middle) < 0.0001:
            new.Delete()
            return old
    return new
