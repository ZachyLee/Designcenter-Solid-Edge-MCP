"""An angle bracket and its drawing, both written out by hand, for the reader and the check.

The bracket is 100 wide (x), its foot 60 deep (y) and 10 thick, its wall 10 thick and 40 high (z),
with a hole of diameter 12 in the foot at x 30, y 35.
"""

import math
from types import SimpleNamespace

from solidedge_mcp.backends import drawing_check as dc
from solidedge_mcp.backends import drawing_lines as dl


def bracket(width=100.0, foot=60.0, high=40.0, thick=10.0, hole=(30.0, 35.0, 6.0), to=lambda p: p):
    """The edges, round faces and triangles of the bracket, every point through ``to``."""
    side = [(0, 0), (foot, 0), (foot, thick), (10, thick), (10, high), (0, high)]
    edges = [dc.Edge([to((0.0, y, z)), to((width, y, z))]) for y, z in side]
    for x in (0.0, width):
        edges += [dc.Edge([to((x, *a)), to((x, *b))]) for a, b in dl_pairs(side)]
    facets = []
    for a, b in dl_pairs(side):
        p, q, r, s = (0.0, *a), (width, *a), (width, *b), (0.0, *b)
        facets += [(p, q, r), (p, r, s)]
    for x in (0.0, width):
        facets += [
            tuple((x, *side[i]) for i in three)
            for three in ((0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 5))
        ]
    rounds = []
    if hole:
        x, y, r = hole
        axis = dc._sub(to((0.0, 0.0, 1.0)), to((0.0, 0.0, 0.0)))
        rims = [
            dc.Edge(
                [
                    to((x + r * math.cos(k * math.pi / 60), y + r * math.sin(k * math.pi / 60), z))
                    for k in range(121)
                ],
                (to((x, y, z)), axis, r),
            )
            for z in (0.0, thick)
        ]
        edges += rims
        rounds.append(dc.RoundFace("cylinder", to((x, y, 0.0)), axis, rims))
    return dc.Part(edges, rounds, 0, [tuple(to(p) for p in f) for f in facets])


def dl_pairs(points):
    return list(zip(points, [*points[1:], points[0]], strict=True))


def loop(*points, **more):
    return [
        dl.Curve(tuple(map(float, a)), tuple(map(float, b)), **more) for a, b in dl_pairs(points)
    ]


def views(hidden=True):
    """Each view of the bracket in the axes of the part."""
    dash = {"hidden": True}
    front = loop((0, 0), (100, 0), (100, 40), (0, 40))
    right = loop((0, 0), (60, 0), (60, 10), (10, 10), (10, 40), (0, 40))
    top = [
        *loop((0, 0), (100, 0), (100, 60), (0, 60)),
        dl.Curve((0.0, 10.0), (100.0, 10.0)),
        dl.circle((30.0, 35.0), 6.0),
    ]
    if hidden:
        front += [dl.Curve((x, 0.0), (x, 10.0), **dash) for x in (24.0, 36.0)]
        front.append(dl.Curve((0.0, 10.0), (100.0, 10.0), **dash))
        right += [dl.Curve((y, 0.0), (y, 10.0), **dash) for y in (29.0, 41.0)]
    return {"front": front, "right": right, "top": top}


def check_views(hidden=True):
    return [dl.View(name, curves, dl.box_of(curves)) for name, curves in views(hidden).items()]


#: Where the corner of each view stands on the sheet.
THIRD = {"front": (50.0, 50.0), "right": (200.0, 50.0), "top": (50.0, 120.0)}
FIRST = {"front": (150.0, 150.0), "right": (50.0, 150.0), "top": (150.0, 50.0)}


def sheet(places=THIRD, scale=1.0, hidden=True):
    """The lines of the three views on paper, dashed ones by their line type."""
    curves = []
    for name, own in views(hidden).items():
        x, y = places[name]
        curves += [
            dl.move(
                c, lambda p, x=x, y=y: (x + p[0] * scale, y + p[1] * scale), False, scale
            )._replace(
                hidden=False, layer="0", look=(0, 1), line_type="Dash" if c.hidden else "Solid"
            )
            for c in own
        ]
    return curves


def width_dimension(value=100.0, places=THIRD, scale=1.0):
    """The overall width, dimensioned under the front view."""
    x, y = places["front"]
    a, b = x, x + 100 * scale
    points = ((a, y - 1), (a, y - 12), (b, y - 1), (b, y - 12), (x + 30, y - 10))
    return dl.Dimension("linear", value, points)


class Items:
    """A COM collection."""

    def __init__(self, *items):
        self.items = items
        self.Count = len(items)

    def Item(self, i):
        return self.items[i - 1]


def _as_com(c):
    def m(p):
        return (p[0] / 1000, p[1] / 1000)

    style = SimpleNamespace(LinearName=c.line_type, DashName="", LinearColor=0, Width=0.0003)
    item = SimpleNamespace(Layer=c.layer, Style=style)
    if c.centre:
        item.Radius = c.radius / 1000
        item.GetCenterPoint = lambda: m(c.centre)
    if not c.round:
        item.GetStartPoint, item.GetEndPoint = lambda: m(c.p), lambda: m(c.q)
        item.SweepAngle = c.sweep
    return item


def draft(curves, dimensions=(), texts=()):
    """An open draft document as COM shows it."""
    kinds = {
        "Lines2d": Items(*(_as_com(c) for c in curves if not c.centre)),
        "Arcs2d": Items(*(_as_com(c) for c in curves if c.centre and not c.round)),
        "Circles2d": Items(*(_as_com(c) for c in curves if c.round)),
    }
    shown = [
        SimpleNamespace(
            DimensionType=1,
            Value=d.value / 1000,
            KeyPointCount=len(d.points),
            GetKeyPoint=lambda k, d=d: (d.points[k][0] / 1000, d.points[k][1] / 1000, 0.0),
        )
        for d in dimensions
    ]
    notes = [SimpleNamespace(Text=t, GetOrigin=lambda: (0.0, 0.0, 0.0)) for t in texts]
    one = SimpleNamespace(
        Name="Sheet1",
        SectionType=0,
        Dimensions=Items(*shown),
        TextBoxes=Items(*notes),
        DrawingViews=Items(),
        BlockOccurrences=Items(),
        **kinds,
    )
    return SimpleNamespace(Name="bracket.dwg", Type=2, ActiveSheet=one, Sheets=Items(one))
