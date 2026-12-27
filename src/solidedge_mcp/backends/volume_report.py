"""Report the body volume before and after a feature tool runs.

``status: created`` says a COM call returned, not that the model changed the
way the caller meant. A cutout drawn the wrong way round removes the plate and
keeps the sliver, and still answers ``created``. Putting the measured volume
and its change in every feature reply lets the caller see that at once,
without a second call.

The measurement is the sum of ``Body.Volume`` over the document's models, the
same reading the geometry verification in ``features/_base.py`` uses. It is
skipped silently whenever it cannot be read (no part document, a mocked
document in unit tests), so it never turns a working call into a failure.
"""

from __future__ import annotations

from typing import Any, Literal

from .comutil import solid_models
from .constants import FaceQueryConstants

#: What a tool is expected to do to the volume.
#: ``add`` / ``remove``: warn when it went the other way or did not change.
#: ``change``: warn only when it did not change. ``report``: never warn.
Expectation = Literal["add", "remove", "change", "report"]

_MM3_PER_M3 = 1e9
#: Relative change below this is "no change" (double precision noise).
_NO_CHANGE = 1e-12


def active_body_volume() -> float | None:
    """Total solid volume of the active part in cubic metres, or None if unreadable."""
    try:
        from solidedge_mcp.managers import doc_manager

        doc = doc_manager.get_active_document()
    except Exception:
        return None
    if type(doc).__module__.startswith("unittest.mock"):
        return None
    try:
        count = doc.Models.Count
        if type(count) is not int:
            return None
        solids = solid_models(doc)
        if count and not solids:
            return None
        total = 0.0
        for _, model in solids:
            volume = model.Body.Volume
            if type(volume) is not float:
                return None
            total += volume
    except Exception:
        return None
    return total


def active_body_face_count() -> int | None:
    """How many faces the active part's solid has, or None if unreadable.

    An edit taken back by its opposite can leave the size and the volume right
    and the faces different (two that merged stay merged). The count is the
    cheap reading that shows it.
    """
    try:
        from solidedge_mcp.managers import doc_manager

        doc = doc_manager.get_active_document()
    except Exception:
        return None
    if type(doc).__module__.startswith("unittest.mock"):
        return None
    try:
        count = doc.Models.Count
        if type(count) is not int or count < 1:
            return None
        total = 0
        for _, model in solid_models(doc) or [(0, doc.Models.Item(1))]:
            faces = model.Body.Faces(FaceQueryConstants.igQueryAll).Count
            if type(faces) is not int:
                return None
            total += faces
    except Exception:
        return None
    return total


def annotate_faces(result: Any, before: int | None, after: int | None) -> Any:
    """Add ``face_count`` and, when it changed, ``face_count_change`` to a successful reply."""
    if not isinstance(result, dict) or "error" in result or after is None:
        return result
    result["face_count"] = after
    if before is not None and after != before:
        result["face_count_change"] = after - before
    return result


Box = tuple[tuple[float, float, float], tuple[float, float, float]]


def active_body_box() -> Box | None:
    """Bounding box of the active part's solid, in metres, or None if unreadable.

    ``Body.GetRange`` takes two [in, out] SAFEARRAY(VT_R8) buffers; pywin32
    wants plain lists and hands the filled points back as the result. Several
    bodies are merged into one box. No body yet is None, not a zero box.
    """
    try:
        from solidedge_mcp.managers import doc_manager

        doc = doc_manager.get_active_document()
    except Exception:
        return None
    if type(doc).__module__.startswith("unittest.mock"):
        return None
    try:
        count = doc.Models.Count
        if type(count) is not int or count < 1:
            return None
        low = [float("inf")] * 3
        high = [float("-inf")] * 3
        for _, model in solid_models(doc) or [(0, doc.Models.Item(1))]:
            box = model.Body.GetRange([0.0] * 3, [0.0] * 3)
            for axis in range(3):
                low[axis] = min(low[axis], float(box[0][axis]))
                high[axis] = max(high[axis], float(box[1][axis]))
    except Exception:
        return None
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


def assembly_box() -> Box | None:
    """Bounding box of the active assembly's components, in metres, or None.

    ``Occurrence.GetRangeBox`` takes two [in, out] buffers like
    ``Body.GetRange``; without them it fails with "Type mismatch" (seen on
    Solid Edge 2026). Not an assembly, or no components, is None.
    """
    try:
        from solidedge_mcp.managers import doc_manager

        doc = doc_manager.get_active_document()
    except Exception:
        return None
    if type(doc).__module__.startswith("unittest.mock"):
        return None
    try:
        occurrences = doc.Occurrences
        count = occurrences.Count
        if type(count) is not int or count < 1:
            return None
        low = [float("inf")] * 3
        high = [float("-inf")] * 3
        for index in range(1, count + 1):
            box = occurrences.Item(index).GetRangeBox([0.0] * 3, [0.0] * 3)
            for axis in range(3):
                low[axis] = min(low[axis], float(box[0][axis]))
                high[axis] = max(high[axis], float(box[1][axis]))
    except Exception:
        return None
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


def _box_mm(box: Box) -> list[list[float]]:
    return [[round(value * 1000.0, 4) for value in corner] for corner in box]


def annotate_box(result: Any, before: Box | None, after: Box | None) -> Any:
    """Add ``bbox_mm`` ([[min x, y, z], [max x, y, z]]) to a successful reply.

    ``bbox_change_mm`` says how far each corner moved, when it moved: a
    feature built on the wrong side of its sketch plane shows up here at once
    (a plate meant for -Y that grew the box towards +Y), where the volume
    alone looks right.
    """
    if not isinstance(result, dict) or "error" in result or after is None:
        return result
    result["bbox_mm"] = _box_mm(after)
    if before is not None:
        change = [
            [round((after[corner][axis] - before[corner][axis]) * 1000.0, 4) for axis in range(3)]
            for corner in range(2)
        ]
        if any(value != 0 for corner in change for value in corner):
            result["bbox_change_mm"] = change
    return result


def annotate_volume(
    result: Any,
    before: float | None,
    after: float | None,
    expect: Expectation,
) -> Any:
    """Add ``volume_before_mm3``, ``volume_mm3`` and ``volume_change_mm3`` to a good reply.

    Returns ``result`` untouched when it is an error, is not a dict, or either
    reading is missing. A ``volume_warning`` is added when the change
    contradicts what the tool is for.
    """
    if not isinstance(result, dict) or "error" in result:
        return result
    if before is None or after is None:
        return result

    change = after - before
    result["volume_before_mm3"] = round(before * _MM3_PER_M3, 6)
    result["volume_mm3"] = round(after * _MM3_PER_M3, 6)
    result["volume_change_mm3"] = round(change * _MM3_PER_M3, 6)

    unchanged = abs(change) <= _NO_CHANGE * max(1.0, abs(before), abs(after))
    warning: str | None = None
    if expect == "report":
        warning = None
    elif result.get("status") == "unchanged" or result.get("type") in (
        "find_holes",
        "repair_body",
    ):
        # The tool itself says it changed nothing (the size asked for is the size it has),
        # or it only names what is there, or it counts its own result: a repair is judged by
        # the faults that are left, and need not change the volume.
        warning = None
    elif unchanged:
        warning = "The body volume did not change: the feature may have had no effect."
    elif expect == "add" and change < 0:
        warning = "A feature that adds material reduced the volume: check the result."
    elif expect == "remove" and change > 0:
        warning = "A feature that removes material increased the volume: check the result."
    elif expect == "remove" and before > 0 and after < 0.5 * before:
        warning = (
            "More than half of the body was removed. If that was not intended, the "
            "cut is inverted (it kept the profile and removed the rest): delete the "
            "feature and redraw the cut profile counter-clockwise."
        )
    if warning:
        result["volume_warning"] = warning
    return result
