"""What kind of hole each hole of a part is, read from its solid: THRU, BLIND, CSK, C-BORE.

Works on a part without history. A thread is only named when a hole or thread feature of the
part holds one: the round face alone does not tell.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Iterator
from typing import Any, NamedTuple

from .. import sync_edits
from ..comutil import com_get, late_bound, solid_models
from ..constants import FaceQueryConstants, FeaturePropertyConstants, GNTTypePropertyConstants

_SAME = 2e-6
_BEYOND = 1e-5
_CHORD = 5e-6
#: shortcut: a cone at the mouth of a hole that is less than this much wider than the hole reads
#: as an edge break, not as a countersink. Ask the user when a part has countersinks this small.
_CHAMFER = 1.25


class Step(NamedTuple):
    """One round face of a hole along its axis."""

    low: float
    high: float
    r_low: float
    r_high: float
    edges: frozenset[int]
    faces: frozenset[int]

    @property
    def cone(self) -> bool:
        return abs(self.r_low - self.r_high) > _SAME

    @property
    def tip(self) -> bool:  # the cone a drill leaves has one round edge only
        return self.high - self.low < _SAME


class Bore(NamedTuple):
    """The round faces that follow each other on one axis."""

    foot: tuple[float, ...]
    axis: tuple[float, ...]
    steps: list[Step]


class Hole(NamedTuple):
    kind: str
    lines: list[str]


def _items(collection: Any) -> Iterator[Any]:
    for i in range(1, int(com_get(collection, "Count", 0) or 0) + 1):
        yield collection.Item(i)


def _dot(a: Any, b: Any) -> float:
    return sum(p * q for p, q in zip(a, b, strict=True))


def _steps(doc: Any) -> Iterator[tuple[tuple[float, ...], tuple[float, ...], Step]]:
    for _, model in solid_models(doc):
        for item in _items(model.Body.Faces(FaceQueryConstants.igQueryAll)):
            shape = com_get(item, "Geometry")
            kind = com_get(shape, "Type")
            if kind == GNTTypePropertyConstants.igCylinder:
                data = shape.GetCylinderData([0.0] * 3, [0.0] * 3)
            elif kind == GNTTypePropertyConstants.igCone:
                data = shape.GetConeData([0.0] * 3, [0.0] * 3)
            else:
                continue
            base, axis = tuple(map(float, data[0])), tuple(map(float, data[1]))
            _, points, normals = sync_edits._arc(late_bound(item))
            out = [points[k] - base[k] for k in range(3)]
            out = [out[k] - _dot(out, axis) * axis[k] for k in range(3)]
            if _dot(out, normals[:3]) >= 0:
                continue  # a shaft: its normal points away from the axis
            if next(a for a in axis if abs(a) > 1e-6) < 0:
                axis = tuple(-a for a in axis)
            foot = tuple(base[k] - _dot(base, axis) * axis[k] for k in range(3))
            along: list[tuple[float, float]] = []
            edges = list(_items(item.Edges))
            for edge in edges:
                flat = late_bound(edge).GetStrokeData(_CHORD, 0, [])[1]
                for n in range(0, len(flat), 3):
                    t = _dot(flat[n : n + 3], axis)
                    away = math.dist(flat[n : n + 3], [foot[k] + t * axis[k] for k in range(3)])
                    along.append((t, away))
            if along:
                low, high = min(along), max(along)
                ids = frozenset(int(edge.ID) for edge in edges)
                step = Step(low[0], high[0], low[1], high[1], ids, frozenset({int(item.ID)}))
                yield foot, axis, step


def read_bores(doc: Any) -> list[Bore]:
    """Every hole of the part, with halves of one face joined and its steps in order."""
    axes: list[Bore] = []
    for foot, axis, step in _steps(doc):
        for bore in axes:
            if math.dist(bore.foot, foot) < _SAME and _dot(bore.axis, axis) > 1 - 1e-9:
                break
        else:
            axes.append(bore := Bore(foot, axis, []))
        for k, other in enumerate(bore.steps):
            if all(abs(a - b) < _SAME for a, b in zip(other[:4], step[:4], strict=True)):
                both = other.edges | step.edges, other.faces | step.faces
                bore.steps[k] = Step(*other[:4], *both)
                break
        else:
            bore.steps.append(step)
    bores = []
    for bore in axes:
        run: list[Step] = []
        for step in sorted(bore.steps, key=lambda s: (s.low, s.high)):
            if run and step.low > max(s.high for s in run) + _SAME:
                bores.append(bore._replace(steps=run))
                run = []
            run.append(step)
        bores.append(bore._replace(steps=run))
    return bores


def threads(doc: Any) -> dict[int, str]:
    """The thread that the features of the part hold, by face ID."""
    found: dict[int, str] = {}
    for model in _items(com_get(doc, "Models")):
        for name in ("Holes", "Threads"):
            for feature in _items(com_get(model, name)):
                data = com_get(feature, "HoleData")
                text = str(com_get(data, "ThreadDescription") or "").strip()
                tapped = com_get(data, "TreatmentType") == FeaturePropertyConstants.igTappedHole
                if not text or (name == "Holes" and not tapped):
                    continue
                deep = com_get(data, "ThreadDepthMethod") == FeaturePropertyConstants.igFinite
                depth = float(com_get(data, "ThreadDepth") or 0) if deep else 0.0
                with contextlib.suppress(Exception):  # a suppressed feature has no faces
                    for face in _items(feature.Faces(FaceQueryConstants.igQueryAll)):
                        found[int(face.ID)] = f"{text} x {{}} DEEP|{depth}" if depth else text
    return found


def number(metres: float, inch: bool = False) -> str:
    return f"{metres / 0.0254:.3f}" if inch else f"{metres * 1000:.2f}".rstrip("0").rstrip(".")


class Reader:
    """Answers what a hole is by one of its edges, for one part and one way of looking."""

    def __init__(self, doc: Any, toward: Any, inch: bool = False) -> None:
        self.toward, self.inch = [float(v) for v in toward], inch
        self.bores, self.threads = read_bores(doc), threads(doc)
        self.bodies = [model.Body for _, model in solid_models(doc)]
        self.shells = [shell for body in self.bodies for shell in _items(body.Shells)]

    def _solid(self, point: list[float]) -> bool:
        return any(shell.IsPointInside(point) for shell in self.shells)

    def _ahead(self, point: list[float], way: list[float]) -> bool:
        return any(int(body.FacesByRay(*point, *way).Count) > 0 for body in self.bodies)

    def _end(self, bore: Bore, at: float, sign: int) -> str:
        """What is past an end of the hole: 'closed', 'open', or 'inside' with more part in line.

        FacesByRay looks both ways along the line (Solid Edge 2026), so one end of a hole in one
        wall says 'inside' for both.
        """
        point = [bore.foot[k] + (at + sign * _BEYOND) * bore.axis[k] for k in range(3)]
        if self._solid(point):
            return "closed"
        return "inside" if self._ahead(point, [sign * a for a in bore.axis]) else "open"

    def about(self, edge: int) -> Hole | None:
        bore = next((b for b in self.bores if any(edge in s.edges for s in b.steps)), None)
        if bore is None:
            return None

        def size(metres: float) -> str:
            return number(metres, self.inch)

        near = 1 if _dot(bore.axis, self.toward) > 0 else -1
        full = [s for s in bore.steps if not s.tip]
        pipes = [s for s in full if not s.cone]
        if not pipes:
            return Hole("OTHER", ["CONE, SEE SECTION"])
        core = min(pipes, key=lambda s: s.r_low)
        low, high = min(s.low for s in full), max(s.high for s in full)
        ends = {}
        for sign, at in ((-1, low), (1, high)):
            tip = any(s.tip and abs(s.low - at) < _SAME for s in bore.steps)
            ends[sign] = "closed" if tip else self._end(bore, at, sign)
        first = f"\u00d8{size(2 * core.r_low)}"
        odd = Hole("OTHER", [f"{first}, SEE SECTION"])
        shut = [sign for sign, end in ends.items() if end == "closed"]
        if len(shut) == 2 or len(pipes) + sum(s.cone for s in full) != len(full):
            return odd
        kinds: list[str] = []
        lines: list[str] = []
        for sign in (near, -near):
            where = "" if sign == near else " FAR SIDE"
            outer = sorted(
                (s for s in full if s is not core and (s.low - core.low) * sign > 0),
                key=lambda s: s.low * sign,
            )
            before, mouth = core.r_low, high if sign > 0 else low
            for n, step in enumerate(outer):
                inner, wide = (step.r_low, step.r_high)[::sign]
                start = step.low if sign > 0 else step.high
                if inner < before - _SAME or wide < inner - _SAME or sign in shut:
                    return odd  # it gets narrower on the way out, so no tool made it from here
                before = wide
                if not step.cone:
                    kinds.append("C-BORE")
                    deep = size(abs(mouth - start))
                    lines.append(f"C-BORE \u00d8{size(2 * wide)} x {deep} DEEP{where}")
                    continue
                if n + 1 < len(outer):
                    return odd  # a shoulder inside the hole
                angle = math.degrees(2 * math.atan2(wide - inner, step.high - step.low))
                sink = wide > _CHAMFER * inner
                if sink:
                    kinds.append("CSK")
                word = "CSK" if sink else "CHAMFER"
                lines.append(f"{word} \u00d8{size(2 * wide)} x {round(angle, 1):g}\u00b0{where}")
        if shut:
            open_at, bottom = (high, core.low) if shut[0] < 0 else (low, core.high)
            side = " FAR SIDE" if shut[0] == near else ""
            first += f" x {size(abs(open_at - bottom))} DEEP{side}"
            kinds = kinds or ["BLIND"]
        elif "inside" in ends.values() and not self._goes_on(bore):
            first += " THRU ONE WALL"
            kinds = kinds or ["THRU"]
        else:
            first += " THRU"
            kinds = kinds or ["THRU"]
        held = next((self.threads[f] for f in core.faces if f in self.threads), None)
        if held:
            text, _, depth = held.partition("|")
            lines.insert(0, text.format(size(float(depth))) if depth else text)
            kinds = ["TAPPED", *(k for k in kinds if k not in ("THRU", "BLIND"))]
        lines.insert(1 if held else 0, first)
        return Hole(" + ".join(dict.fromkeys(kinds)), lines)

    def _goes_on(self, bore: Bore) -> bool:
        """Whether the part ahead has the same hole again: two walls, drilled in one go."""
        return any(
            other is not bore
            and math.dist(other.foot, bore.foot) < _SAME
            and _dot(other.axis, bore.axis) > 1 - 1e-9
            for other in self.bores
        )
