"""Change the sketch of a finished feature in place, so that the part follows.

Drawing another feature on top of the old one gives the right shape with the wrong history.
Seen on Solid Edge 2027: a line's end points and a circle's radius can be written in the
sketch of an extrude, a cut or a revolve, and after ``Profile.End`` and ``Recompute`` the
body has exactly the new volume.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable
from typing import Any

from .comutil import com_get, describe_feature_type, late_bound
from .constants import FeatureStatusConstants, ProfileValidationConstants

Point = tuple[float, float]

#: Two places closer than this (metres) are the same place.
_SAME = 1e-6
_OPEN_ENDED = ("Lines2d", "Arcs2d")
_ROUND = ("Circles2d", "Arcs2d")
_ARC = ("Start", "End", "Center")


def _items(collection: Any) -> list[Any]:
    count = com_get(collection, "Count", 0)
    return [late_bound(collection.Item(i)) for i in range(1, int(count or 0) + 1)]


def _profiles(feature: Any) -> list[Any]:
    """The profiles a feature was built from: GetProfiles answers (count, profiles)."""
    found = None
    with contextlib.suppress(Exception):
        found = feature.GetProfiles()
    while isinstance(found, (list, tuple)):
        inner = [x for x in found if x is not None and not isinstance(x, (int, float, str))]
        if len(inner) == 1 and isinstance(inner[0], (list, tuple)):
            found = inner[0]
            continue
        if inner:
            return [late_bound(x) for x in inner]
        break
    one = com_get(feature, "Profile")
    return [] if one is None else [late_bound(one)]


def _point(element: Any, which: str) -> Point:
    x, y = getattr(element, f"Get{which}Point")()[:2]
    return float(x), float(y)


def _near(a: Point, b: Point) -> bool:
    return math.dist(a, b) < _SAME


def read(feature: Any) -> list[dict[str, Any]]:
    """Every line, arc and circle of the feature's sketch, in sketch coordinates."""
    out: list[dict[str, Any]] = []
    for profile in _profiles(late_bound(feature)):
        for kind in ("Lines2d", "Arcs2d", "Circles2d"):
            for element in _items(com_get(profile, kind)):
                item: dict[str, Any] = {"kind": kind[:-3].lower()}
                if kind in _OPEN_ENDED:
                    item["start"] = list(_point(element, "Start"))
                    item["end"] = list(_point(element, "End"))
                if kind in _ROUND:
                    item["center"] = list(_point(element, "Center"))
                    item["radius"] = float(element.Radius)
                out.append(item)
    return out


def _arc_centre(old: dict[str, Point], new: dict[str, Point]) -> Point:
    """Where the centre of an arc goes when its ends move.

    Both ends by the same step: along with them. One end: the arc leaves the other end in the
    direction it had, so a smooth join stays smooth. Both ends, differently: the arc keeps its
    shape, turned and scaled to the new ends.
    """
    start, end, centre = (complex(*old[k]) for k in ("Start", "End", "Center"))
    a, b = complex(*new["Start"]), complex(*new["End"])
    if abs(a - b) < _SAME:
        raise ValueError("An arc would have both ends at one place.")
    still = None
    if abs((a - start) - (b - end)) >= _SAME:
        still = (a, b) if abs(a - start) < _SAME else (b, a) if abs(b - end) < _SAME else None
    if still is None:
        moved = a + (centre - start) * (b - a) / (end - start)
    else:
        here, there = still
        inward, back = (centre - here) / abs(centre - here), here - there
        along = (inward.conjugate() * back).real
        if along > -_SAME * abs(back):
            raise ValueError(
                "An arc would turn inside out or go flat. Give its centre a 'to' as well."
            )
        moved = here - inward * abs(back) ** 2 / (2 * along)
    return moved.real, moved.imag


class _Write:
    """One value to write in the sketch, and the old one to write back.

    An arc is one value, its ends and its centre: on Solid Edge 2027 a new end point alone
    only slides along the old circle.
    """

    def __init__(self, element: Any, what: str, new: Any) -> None:
        self.element, self.what, self.new = element, what, new
        self.old = self.now()

    def now(self) -> Any:
        if self.what == "Radius":
            return float(self.element.Radius)
        if self.what == "Arc":
            return tuple(_point(self.element, which) for which in _ARC)
        return _point(self.element, self.what)

    def put(self, value: Any) -> None:
        if self.what == "Radius":
            self.element.Radius = value
        elif self.what == "Arc":
            start, end, centre = value
            self.element.SetCenterPoint(*centre)
            self.element.Radius = math.dist(start, centre)
            self.element.SetStartPoint(*start)
            self.element.SetEndPoint(*end)
        else:
            getattr(self.element, f"Set{self.what}Point")(*value)

    def right(self, value: Any) -> bool:
        now = self.now()
        if self.what == "Radius":
            return bool(abs(now - value) < _SAME)
        if self.what == "Arc":
            return all(_near(a, b) for a, b in zip(now, value, strict=True))
        return _near(now, value)


def _plan(profiles: list[Any], changes: list[dict[str, Any]]) -> list[_Write]:
    """What to write, all found from the sketch as it is now. Raises ValueError with the reason."""
    writes: list[_Write] = []
    lines, arcs, circles = (
        [late for profile in profiles for late in _items(com_get(profile, kind))]
        for kind in ("Lines2d", "Arcs2d", "Circles2d")
    )
    arc_places = [{which: _point(arc, which) for which in _ARC} for arc in arcs]
    arc_moves: list[dict[str, Point]] = [{} for _ in arcs]
    for number, change in enumerate(changes, 1):
        extra = set(change) - {"at", "to", "radius", "old_radius"}
        if extra or "at" not in change or not {"to", "radius"} & set(change):
            raise ValueError(
                f"Change {number} needs 'at' and 'to' or 'radius' (and 'old_radius' "
                f"when circles share a centre); it has {sorted(change)}."
            )
        for key in {"at", "to"} & set(change):
            if not isinstance(change[key], (list, tuple)) or len(change[key]) != 2:
                raise ValueError(f"Change {number}: '{key}' must be [x, y].")
        at = (float(change["at"][0]), float(change["at"][1]))
        to = (float(change["to"][0]), float(change["to"][1])) if "to" in change else None
        radius, old = change.get("radius"), change.get("old_radius")
        if radius is not None and radius <= 0:
            raise ValueError(f"Change {number}: the radius must be more than 0.")
        found = 0
        if to is not None and radius is None:
            for line in lines:
                for which in ("Start", "End"):
                    if _near(_point(line, which), at):
                        writes.append(_Write(line, which, to))
                        found += 1
            for places, moves in zip(arc_places, arc_moves, strict=True):
                for which in _ARC:
                    if _near(places[which], at):
                        moves[which] = to
                        found += 1
        radii = set()
        for circle in circles:
            now = float(circle.Radius)
            if not _near(_point(circle, "Center"), at) or (
                old is not None and abs(now - old) >= _SAME
            ):
                continue
            found += 1
            radii.add(round(now, 7))
            if radius is not None:
                writes.append(_Write(circle, "Radius", float(radius)))
            if to is not None:
                writes.append(_Write(circle, "Center", to))
        if not found:
            what = (
                "no circle has its centre" if radius is not None else "nothing has an end or centre"
            )
            raise ValueError(
                f"Change {number}: {what} at [{at[0] * 1000:g}, {at[1] * 1000:g}] mm. Read the "
                "sketch again. An arc gets a new radius from its new ends and centre ('to')."
            )
        if radius is not None and len(radii) > 1:
            raise ValueError(
                f"Change {number}: more than one circle has its centre there. "
                "Say which with 'old_radius'."
            )
    for arc, places, moves in zip(arcs, arc_places, arc_moves, strict=True):
        if moves:
            new = {**places, **moves}
            if "Center" not in moves:
                new["Center"] = _arc_centre(places, new)
            elif (
                abs(math.dist(new["Start"], new["Center"]) - math.dist(new["End"], new["Center"]))
                > _SAME
            ):
                raise ValueError("The new ends of an arc are not equally far from its new centre.")
            writes.append(_Write(arc, "Arc", tuple(new[which] for which in _ARC)))
    return writes


def _failed(doc: Any) -> set[str]:
    """The names of the features that do not build."""
    bad = set()
    for feature in _items(com_get(doc, "DesignEdgebarFeatures")):
        status = com_get(feature, "Status")
        if isinstance(status, tuple):
            status = status[0]
        if status == FeatureStatusConstants.igFeatureFailed:
            bad.add(str(com_get(feature, "Name")))
    return bad


def _build(doc: Any, feature: Any, profiles: list[Any], closed: bool) -> None:
    revolved = "revolv" in str(describe_feature_type(com_get(feature, "Type")).get("type")).lower()
    flag = (
        ProfileValidationConstants.igProfileForRevolve
        if revolved
        else ProfileValidationConstants.igProfileClosed
        if closed
        else ProfileValidationConstants.igProfileDefault
    )
    for profile in profiles:
        profile.End(flag)
    doc.Recompute()


def _ends(profiles: list[Any]) -> list[Callable[[], Point]]:
    return [
        lambda e=element, w=which: _point(e, w)  # type: ignore[misc]
        for profile in profiles
        for kind in _OPEN_ENDED
        for element in _items(com_get(profile, kind))
        for which in ("Start", "End")
    ]


def change(doc: Any, feature: Any, changes: list[dict[str, Any]]) -> dict[str, Any]:
    """Write the changes, rebuild the part, and put the old sketch back when that fails."""
    feature = late_bound(feature)
    profiles = _profiles(feature)
    if not profiles:
        return {
            "error": "This feature has no sketch to change. Use face_operation on its faces, or "
            "edit_feature_extent for a depth."
        }
    try:
        writes = _plan(profiles, changes)
    except ValueError as error:
        return {"error": str(error)}
    ends = _ends(profiles)
    places = [end() for end in ends]
    joined = [(i, j) for i, a in enumerate(places) for j in range(i) if _near(a, places[j])]
    met = {i for pair in joined for i in pair}
    closed = len(met) == len(ends)
    failed_before = _failed(doc)

    problem = ""
    try:
        # A relation in the sketch can move a neighbour along, so a second round sets that right.
        for _ in range(2):
            for write in writes:
                if not write.right(write.new):
                    write.put(write.new)
        if not all(write.right(write.new) for write in writes):
            problem = "something in the sketch did not take its new place"
        elif any(not _near(ends[i](), ends[j]()) for i, j in joined):
            problem = "two lines or arcs no longer meet. Move every end of the corner in one call"
        else:
            _build(doc, feature, profiles, closed)
            broken = sorted(_failed(doc) - failed_before)
            if broken:
                problem = f"these features no longer build: {', '.join(broken)}"
    except Exception as error:
        problem = f"Solid Edge refused it ({error})"
    if not problem:
        return {"status": "changed", "changed": len(writes), "sketch": read(feature)}

    for _ in range(2):
        for write in reversed(writes):
            with contextlib.suppress(Exception):
                if not write.right(write.old):
                    write.put(write.old)
    with contextlib.suppress(Exception):
        _build(doc, feature, profiles, closed)
    back = all(write.right(write.old) for write in writes) and _failed(doc) == failed_before
    state = (
        "The old sketch is back." if back else "The old sketch did NOT come back: check the part."
    )
    return {"error": f"The sketch was not changed: {problem}. {state}"}
