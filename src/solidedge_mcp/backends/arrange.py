"""Arrange the parts of an assembly: swap, mirror, repeat, spread out, and what is missing.

All verified on Solid Edge 2026 on imported assemblies, whose parts have no mates and are only
grounded (26 Dec 2026):

* ``ReplaceComponents`` takes a top-level occurrence as it is. A part inside a subassembly has
  to be given as ``SubOccurrence.Reference``: with the SubOccurrence itself nothing happens and
  no error comes. ``Occurrence.Replace`` with ReplaceAll leaves the copies inside subassemblies.
* A suppressed part leaves ``Occurrences``, so every later index drops by one.
  ``GetSuppressedComponents`` still finds it, also after the file was opened again.
* ``Occurrence.Mirror`` wants one of ``AsmRefPlanes``; an assembly has no ``RefPlanes``. It adds a
  copy and leaves the part. A part that is not symmetric gets a mirrored file next to the assembly.
* Solid Edge looks for a missing file at the place stored in the assembly too, and takes it from
  there without a word. So files outside the assembly's folder are told as well.
* ``AutoExplode`` answers success on an assembly without mates and moves nothing.

All lengths are metres, as in every backend.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from . import placement_undo, sync_edits
from .comutil import body_size, com_get, document_path, late_bound, solid_models
from .constants import AssemblyRelationConstants, FaceQueryConstants
from .gaps import CONTACT, Part, Vector, _chain, _parts, turned

#: How long a walk through all placed parts may take. Well under the 120 s limit of one call.
WALK_SECONDS = 45.0
_MOST_NAMED = 40
#: Two axes this close are one: a screw stands in its hole. 0.1 mm.
_ON_AXIS = 1e-4
#: Two sizes this close are the same: 0.02 mm.
_SAME_SIZE = 2e-5
_PLANES = {1: ("Top (XY)", 2), 2: ("Right (YZ)", 0), 3: ("Front (XZ)", 1)}
_AXES = "XYZ"
_GROUND = AssemblyRelationConstants.igGroundRelation3d
#: Relation3dStatusConstants: the relation is solved.
_SOLVED = 1
#: The turn that shows whether a gear works: 1 degree.
_TRIAL = math.radians(1)


def _file(occurrence: Any, depth: int) -> str:
    """The file of a placed part; ``depth`` 1 is the top level."""
    return str(
        occurrence.OccurrenceFileName if depth == 1 else occurrence.SubOccurrenceFileName or ""
    )


def _same_file(one: str, other: str) -> bool:
    return os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(other))


def _box(occurrence: Any) -> tuple[Vector, Vector]:
    low, high = occurrence.GetRangeBox([0.0] * 3, [0.0] * 3)
    return (low[0], low[1], low[2]), (high[0], high[1], high[2])


def _middle(box: tuple[Vector, Vector]) -> list[float]:
    return [(a + b) / 2 for a, b in zip(*box, strict=True)]


def _size(box: tuple[Vector, Vector]) -> list[float]:
    return [b - a for a, b in zip(*box, strict=True)]


def _own_size(occurrence: Any, depth: int) -> list[float] | None:
    return body_size(
        com_get(occurrence, "SubOccurrenceDocument" if depth > 1 else "OccurrenceDocument")
    )


def _matrix(occurrence: Any) -> list[float]:
    return [float(value) for value in occurrence.GetMatrix([0.0] * 16)]


def is_assembly(file: str) -> bool:
    """Also a member of a family of assemblies: "track.asm!2200mm track"."""
    return re.search(r"\.asm(!|$)", file, re.IGNORECASE) is not None


class _Until(NamedTuple):
    time: float
    seconds: float


def stop_at(seconds: float) -> _Until:
    return _Until(time.monotonic() + seconds, seconds)


def _every(doc: Any, seconds: float = WALK_SECONDS) -> Iterator[tuple[tuple[int, ...], str]]:
    """Path and file of each placed part and subassembly. Raises when it takes too long."""
    return _walk(doc.Occurrences, (), stop_at(seconds))


def _below(
    item: Any, path: tuple[int, ...], until: _Until
) -> Iterator[tuple[tuple[int, ...], str]]:
    """The same for what one placed subassembly holds."""
    inside = com_get(item, "SubOccurrences")
    return iter(()) if inside is None else _walk(inside, path, until)


def _walk(
    collection: Any, above: tuple[int, ...], until: _Until
) -> Iterator[tuple[tuple[int, ...], str]]:
    for at in range(int(collection.Count)):
        if time.monotonic() > until.time:
            raise ValueError(
                f"The assembly is too big to read all its parts in {until.seconds:g} s. "
                "Open the subassembly on its own, or name the parts by path."
            )
        item, path = collection.Item(at + 1), (*above, at)
        file = _file(item, len(path))
        yield path, file
        if is_assembly(file):
            yield from _below(item, path, until)


# ---------------------------------------------------------------------------
# What is not there
# ---------------------------------------------------------------------------


def suppressed(doc: Any) -> list[Any]:
    """The SuppressComponent objects of the assembly."""
    _, found = doc.GetSuppressedComponents(0)
    return [late_bound(each) for each in found or ()]


def suppressed_names(doc: Any) -> dict[str, list[str]]:
    """For the replies that list components: a suppressed part is in none of them."""
    try:
        names = [str(each.Name) for each in suppressed(doc)]
    except Exception:
        return {}
    return {"suppressed_components": names} if names else {}


def unsuppress(doc: Any, name: str) -> dict[str, Any]:
    """Bring a suppressed component back. The name may be left out when there is only one."""
    found = {str(each.Name): each for each in suppressed(doc)}
    if not found:
        raise ValueError("No component of this assembly is suppressed.")
    if not name and len(found) == 1:
        name = next(iter(found))
    if name not in found:
        raise ValueError(f"Give component_name, one of: {', '.join(found)}.")
    found[name].UnSuppress()
    index = next(
        (at for at in range(doc.Occurrences.Count) if doc.Occurrences.Item(at + 1).Name == name),
        None,
    )
    if index is None:
        raise RuntimeError(f"Solid Edge did not bring {name} back.")
    return {
        "status": "updated",
        "component": index,
        "name": name,
        "suppressed": False,
        "note": "The components after it have an index one higher than before.",
    }


def missing_files(doc: Any) -> dict[str, Any]:
    """The files the assembly cannot find, and those it takes from outside its own folder."""
    missing = [
        {"file": str(file), "placed": len(places)} for file, places in doc.GetMissingFilesInfo()
    ]
    folder = os.path.normcase(os.path.dirname(document_path(doc)))
    placed: dict[str, int] = {}
    complete = True
    try:
        for _, file in _every(doc):
            if file:
                placed[file] = placed.get(file, 0) + 1
    except ValueError:
        complete = False
    lost = {os.path.normcase(str(each["file"])) for each in missing}
    outside = [
        {"file": file, "placed": count}
        for file, count in placed.items()
        if os.path.normcase(file) not in lost
        and not os.path.normcase(file).startswith(folder + os.sep)
    ]
    reply: dict[str, Any] = {
        "missing_count": len(missing),
        "missing": missing,
        "outside_the_folder": outside,
        "files_checked": len(placed),
        "complete": complete,
        **suppressed_names(doc),
        "note": (
            "Checked: the files this Solid Edge assembly points to. A part that was already "
            "missing when the assembly was brought in from another CAD system may not be listed."
        ),
    }
    if outside:
        reply["outside_note"] = (
            "Solid Edge found these somewhere else on this computer. On another computer, or "
            "when the folder is sent on, they would be missing."
        )
    return reply


# ---------------------------------------------------------------------------
# Swap
# ---------------------------------------------------------------------------


def copies(doc: Any, path: list[int]) -> list[list[int]]:
    """Every place of the file that is placed at ``path``, also inside subassemblies."""
    file = _file(_chain(doc, path)[-1], len(path))
    return [list(each) for each, other in _every(doc) if _same_file(file, other)]


def swap(doc: Any, paths: list[list[int]], new_file: str) -> dict[str, Any]:
    """Put ``new_file`` in the place of the parts at ``paths``, all in one step."""
    placement_undo.need_together(doc)
    if _same_file(new_file, document_path(doc)):
        raise ValueError("An assembly cannot hold itself.")
    before: dict[tuple[int, ...], tuple[str, str, tuple[Vector, Vector], list[float]]] = {}
    sizes: dict[str, list[float] | None] = {}  # read now: after the swap the old part is gone
    shapes: dict[tuple[str, int], Any] = {}
    inside: list[str] = []
    for path in dict.fromkeys(tuple(each) for each in paths):
        chain = _chain(doc, list(path))
        part = chain[-1]
        file = _file(part, len(path))
        if _same_file(file, new_file):
            continue
        before[path] = str(part.Name), file, _box(part), _matrix(part)
        if file not in sizes:
            sizes[file] = _own_size(part, len(path))
        # A subassembly that is placed twice holds its part once.
        owner = _file(chain[-2], len(path) - 1) if len(path) > 1 else ""
        if owner and owner not in inside:
            inside.append(owner)
        shapes[os.path.normcase(owner), path[-1]] = part.Reference if owner else part
    if not before:
        raise ValueError(f"These components are {os.path.basename(new_file)} already.")

    # ReplaceComponents(ComponentsToReplace, NewOccurrenceFileName, ConstraintReplacementOption)
    doc.ReplaceComponents(list(shapes.values()), new_file, 0)

    swapped, failed, shifted, kinds = [], [], [], {}
    for path, (name, file, box, matrix) in before.items():
        part = _chain(doc, list(path))[-1]
        if not _same_file(_file(part, len(path)), new_file):
            failed.append(name)
            continue
        swapped.append({"path": list(path), "old_name": name, "new_name": str(part.Name)})
        if math.dist(_matrix(part), matrix) > CONTACT:
            shifted.append(str(part.Name))
        if file not in kinds:
            now = _box(part)
            old_size, new_size = sizes[file], _own_size(part, len(path))
            if old_size is None or new_size is None:  # a subassembly: both as boxes, or neither
                old_size, new_size = _size(box), _size(now)
            kinds[file] = {
                "old_file": file,
                "old_size": old_size,
                "new_size": new_size,
                "centre_moved": [b - a for a, b in zip(_middle(box), _middle(now), strict=True)],
            }
    if not swapped:
        raise RuntimeError("Solid Edge gave no error, but not one of the components was replaced.")
    reply: dict[str, Any] = {
        "changed_components": sorted({each["path"][0] for each in swapped}),
        "status": "replaced",
        "count": len(swapped),
        "new_file": new_file,
        "replaced": swapped[:_MOST_NAMED],
        "was": list(kinds.values()),
        "undo": "Replace the same paths again, each with its old_file.",
    }
    if failed:
        reply["warning"] = f"NOT replaced: {', '.join(failed)}."
    if shifted:
        reply["origin_moved"] = shifted
    if inside:
        names = ", ".join(os.path.basename(each) for each in inside)
        reply["inside_subassemblies"] = f"Also changed in every other place of: {names}."
    return reply


# ---------------------------------------------------------------------------
# Move a part inside a subassembly
# ---------------------------------------------------------------------------


def _within(matrix: list[float], holder: list[float]) -> list[float]:
    """A place in the top assembly as a place in the subassembly that stands at ``holder``."""
    # Rows are axes, so the turn back is the same table with rows and columns swapped.
    rows = [holder[0:3], holder[4:7], holder[8:11]]

    def back(v: list[float]) -> list[float]:
        return [sum(v[k] * row[k] for k in range(3)) for row in rows]

    turned_ = [value for at in (0, 4, 8) for value in (*back(matrix[at : at + 3]), 0.0)]
    return [*turned_, *back([matrix[12 + k] - holder[12 + k] for k in range(3)]), 1.0]


def place_nested(
    doc: Any, path: list[int], place: Callable[[list[float]], list[float]]
) -> dict[str, Any]:
    """Put the part at ``path`` where ``place`` says; both matrices are the top assembly's.

    The place belongs to the subassembly's own file, so the part moves in every other copy of
    that subassembly too. The reply names them.
    """
    placement_undo.need_together(doc)
    chain = _chain(doc, path)
    part, holder = chain[-1], chain[-2]
    # The part as the subassembly's own file holds it: its matrix is the one that is saved.
    own = part.ThisAsOccurrence
    was, want = _matrix(own), place(_matrix(part))
    inside = com_get(holder, "SubOccurrenceDocument" if len(path) > 2 else "OccurrenceDocument")
    around = placement_undo.neighbours(own, com_get(inside, "Occurrences"))
    if around:
        around.asked = around.named(own.Name)
    top = placement_undo.neighbours(chain[0], doc.Occurrences)
    own.PutMatrix(_within(want, _matrix(holder)), True)
    if top:  # the mates of the top assembly answer only now
        doc.UpdateAll()
    held = math.dist(_matrix(_chain(doc, path)[-1]), want) > CONTACT
    if held or (top and top.strayed()):
        own.PutMatrix(was, True)
        if around:
            around.home()
        if top:
            doc.UpdateAll()
            top.home()
        raise RuntimeError(
            "Solid Edge did not put the part there, so it was put back. A relation in the "
            "subassembly may hold it: open the subassembly and look at its relations."
            if held and not top
            else "Not moved: relations (mates) in the top assembly are on this part or its "
            "subassembly, and moved other parts instead or as well. All were put back. Move the "
            "whole subassembly, or open the subassembly and move the part there."
        )
    placement_undo.remember_places(doc, [(own, was)], around)

    file = _file(holder, len(path) - 1)
    reply: dict[str, Any] = {
        "changed_components": [path[0]],
        "path": path,
        "name": str(part.Name),
        "subassembly": file,
    }
    try:
        others = [
            [*each, path[-1]]
            for each, other in _every(doc)
            if _same_file(file, other) and list(each) != path[:-1]
        ]
    except ValueError:
        reply["also_moved_note"] = (
            f"{os.path.basename(file)} may be placed more than once; the assembly is too big to "
            "find out. The part moved in every copy of it. Tell the user."
        )
        return reply
    if others:
        reply["changed_components"] = sorted({path[0], *(each[0] for each in others)})
        reply["also_moved_count"] = len(others)
        reply["also_moved"] = others[:_MOST_NAMED]
        reply["also_moved_note"] = (
            f"{os.path.basename(file)} is placed {len(others) + 1} times and is one file, so the "
            "part moved in every copy, in the directions of that copy. Tell the user."
        )
    return reply


# ---------------------------------------------------------------------------
# Mirror and repeat
# ---------------------------------------------------------------------------


def _added(doc: Any, count: int) -> dict[str, Any]:
    """The reply about the components from index ``count`` on, which were just added."""
    indexes = list(range(count, doc.Occurrences.Count))
    parts = [doc.Occurrences.Item(at + 1) for at in indexes]
    return {
        "changed_components": indexes,
        "added": [
            {
                "component_index": at,
                "name": str(part.Name),
                "min": list(_box(part)[0]),
                "max": list(_box(part)[1]),
            }
            for at, part in zip(indexes, parts, strict=True)
        ][:_MOST_NAMED],
        "undo": f"Delete the added components, the highest index first: {indexes[::-1]}.",
    }


def mirror(doc: Any, component_index: int, plane_index: int, offset: float) -> dict[str, Any]:
    """Add a mirrored copy of a component, across a base plane moved by ``offset``."""
    placement_undo.need_together(doc)
    part = _chain(doc, [component_index])[0]
    if plane_index not in _PLANES:
        raise ValueError("plane_index is 1 (Top, XY), 2 (Right, YZ) or 3 (Front, XZ).")
    plane, axis = _PLANES[plane_index]
    box, file, count = _box(part), _file(part, 1), int(doc.Occurrences.Count)
    if abs(_middle(box)[axis] - offset) < _ON_AXIS:
        raise ValueError(
            f"This plane goes through the middle of the component ({_AXES[axis]} "
            f"{offset * 1000:.10g} mm), so the copy would stand in the same place. Give offset: "
            f"where the plane is along {_AXES[axis]}, such as the middle of the part it sits on."
        )
    part.Mirror(doc.AsmRefPlanes.Item(plane_index))
    if doc.Occurrences.Count != count + 1:
        raise RuntimeError("Solid Edge gave no error, but added no mirrored copy.")
    copy = doc.Occurrences.Item(count + 1)
    if offset:
        # Mirrored across the base plane, then moved: the same as a plane at the offset.
        matrix = _matrix(copy)
        matrix[12 + axis] += 2 * offset
        copy.PutMatrix(matrix, True)
    want = _middle(box)
    want[axis] = 2 * offset - want[axis]
    new_file = _file(copy, 1)
    reply = {**_added(doc, count), "status": "mirrored", "component_index": component_index}
    reply["plane"] = f"{plane} at {_AXES[axis]} {offset * 1000:.10g} mm"
    if _same_file(file, new_file):
        reply["file"] = "The same part file: the part is symmetric."
    else:
        reply["new_file"] = new_file
        reply["file"] = "A new, mirrored file next to the assembly, linked to the first one."
    if math.dist(want, _middle(_box(copy))) > _ON_AXIS:
        reply["warning"] = "The copy does not stand where a mirror image should: check its box."
    return reply


class _Round(NamedTuple):
    """A round face of a placed part: a hole or a shaft, in the assembly's frame."""

    middle: Vector
    axis: Vector
    radius: float
    length: float
    hole: bool


def _to_world(matrix: list[float], v: Vector, place: bool) -> Vector:
    x, y, z = (
        sum(v[row] * matrix[4 * row + k] for row in range(3)) + (matrix[12 + k] if place else 0.0)
        for k in range(3)
    )
    return x, y, z


def _round_faces(part: Any, matrix: list[float]) -> Iterator[tuple[Any, _Round, float]]:
    """Each round face of a part document placed by ``matrix``, and how far it goes round."""
    for _, model in solid_models(part):
        faces = model.Body.Faces(FaceQueryConstants.igQueryAll)
        for at in range(int(faces.Count)):
            item = faces.Item(at + 1)
            face = late_bound(item)
            radius = sync_edits._radius(face)
            bore = sync_edits._bore(face, radius) if radius else None
            if radius and bore is not None and bore.span > 0:
                placed = _Round(
                    _to_world(matrix, bore.centre, True),
                    _to_world(matrix, bore.axis, False),
                    radius,
                    float(face.Area) / (radius * bore.span),
                    bore.hole,
                )
                yield item, placed, bore.span


def _rounds(part: Any, matrix: list[float]) -> list[_Round]:
    """The round faces that go all the way round; halves are joined."""
    found: list[tuple[_Round, float]] = []
    for _, now, span in _round_faces(part, matrix):
        for k, (other, so_far) in enumerate(found):
            if (
                other.hole == now.hole
                and abs(other.radius - now.radius) < _SAME_SIZE
                and math.dist(other.middle, now.middle) < _SAME_SIZE
            ):
                found[k] = other, so_far + span
                break
        else:
            found.append((now, span))
    return [each for each, span in found if span > 1.9 * math.pi]


def _off_axis(point: Vector | list[float], hole: _Round) -> tuple[float, float]:
    """How far ``point`` is from the axis of ``hole``, and how far along it from the middle."""
    out = [point[k] - hole.middle[k] for k in range(3)]
    along = sum(out[k] * hole.axis[k] for k in range(3))
    return math.dist(out, [along * hole.axis[k] for k in range(3)]), along


def _parallel(a: Vector, b: Vector) -> bool:
    return abs(sum(p * q for p, q in zip(a, b, strict=True))) > 1 - 1e-9


def _by_axis(rounds: list[_Round]) -> list[list[_Round]]:
    """The holes that share an axis together: a counterbore is one hole of two sizes."""
    groups: list[list[_Round]] = []
    for each in rounds:
        for group in groups:
            if _parallel(group[0].axis, each.axis) and _off_axis(each.middle, group[0])[0] < 1e-6:
                group.append(each)
                break
        else:
            groups.append([each])
    return groups


def _ordered(group: list[_Round], axis: Vector) -> list[_Round]:
    return sorted(group, key=lambda e: (e.radius, sum(e.middle[k] * axis[k] for k in range(3))))


def _alike(one: list[_Round], other: list[_Round]) -> bool:
    """Same sizes in the same order, seen along the same way."""

    def shape(group: list[_Round]) -> list[float]:
        steps = [e.middle[k] - group[0].middle[k] for e in group for k in range(3)]
        return [*(e.radius for e in group), *(e.length for e in group), *steps]

    return len(one) == len(other) and all(
        abs(a - b) < _SAME_SIZE for a, b in zip(shape(one), shape(other), strict=True)
    )


def _filled(hole: _Round, parts: list[Part]) -> str | None:
    """The name of the part that already stands in the hole."""
    for part in parts:
        box = part.low, part.high
        off, along = _off_axis(_middle(box), hole)
        half = sum(size / 2 * abs(way) for size, way in zip(_size(box), hole.axis, strict=True))
        if off < hole.radius and abs(along) < half + hole.length / 2 - _ON_AXIS:
            return part.name
    return None


def to_holes(doc: Any, component_index: int, holes_in: list[int]) -> dict[str, Any]:
    """Copy a component to every other hole that is the same as the one it stands in."""
    placement_undo.need_together(doc)
    source = _chain(doc, [component_index])[0]
    target = _chain(doc, holes_in)[-1]
    if holes_in[0] == component_index:
        raise ValueError("holes_in is the part with the holes, not the part to copy.")
    member = "SubOccurrenceDocument" if len(holes_in) > 1 else "OccurrenceDocument"
    if com_get(getattr(target, member), "Models") is None:
        raise ValueError("holes_in must be the path of one part, not of a subassembly.")
    moving = _parts(source, (component_index,), [])
    if len(moving) != 1 or len(moving[0].path) != 1:
        raise ValueError("Only a part can be copied to holes, not a subassembly.")
    start = _matrix(source)
    shafts = _rounds(source.OccurrenceDocument, start)
    groups = _by_axis(
        [each for each in _rounds(getattr(target, member), _matrix(target)) if each.hole]
    )
    target_name = str(target.Name)
    if not groups:
        raise ValueError(f"{target_name} has no round holes.")
    mine = [
        group
        for group in groups
        if any(
            _parallel(group[0].axis, each.axis) and _off_axis(each.middle, group[0])[0] < _ON_AXIS
            for each in shafts
        )
    ]
    if len(mine) != 1:
        raise ValueError(
            f"{source.Name} stands in {len(mine)} holes of {target_name}, and must stand in "
            "exactly one: that one says which holes are the same and how it sits in them."
        )
    axis = mine[0][0].axis
    first = _ordered(mine[0], axis)
    same = [
        _ordered(group, axis)
        for group in groups
        if group is not mine[0] and _parallel(group[0].axis, axis)
    ]
    same = [group for group in same if _alike(first, group)]
    others: list[Part] = []
    for at in range(doc.Occurrences.Count):
        if at != component_index:
            _parts(doc.Occurrences.Item(at + 1), (at,), others)
    others = [part for part in others if part.path != tuple(holes_in)]

    count = int(doc.Occurrences.Count)
    file = _file(source, 1)
    full: list[str] = []
    for group in same:
        name = _filled(group[0], others)
        if name is not None:
            full.append(name)
            continue
        matrix = list(start)
        for k in range(3):
            matrix[12 + k] += group[0].middle[k] - first[0].middle[k]
        doc.Occurrences.AddWithMatrix(file, matrix)
    reply: dict[str, Any] = {
        "status": "copied",
        "component_index": component_index,
        "name": str(source.Name),
        "holes_in": target_name,
        "hole_diameter": first[0].radius * 2,
        "same_holes": len(same) + 1,
        "copies": doc.Occurrences.Count - count,
    }
    if full:
        reply["already_filled_by"] = full
    if len(groups) > len(same) + 1:
        reply["other_holes"] = len(groups) - len(same) - 1
        reply["note"] = "The other holes have another size, depth or direction: nothing was put in."
    if reply["copies"] == 0:
        reply["status"] = "nothing_to_copy"
        return reply
    return {**_added(doc, count), **reply}


def along_with(doc: Any, component_index: int, target_index: int) -> dict[str, Any]:
    """Repeat a component as another one is repeated: a washer for every copy of the screw."""
    placement_undo.need_together(doc)
    part, pattern_part = (_chain(doc, [at])[0] for at in (component_index, target_index))
    if component_index == target_index:
        raise ValueError("target_index is the part it goes with, not the part to copy.")
    file = _file(pattern_part, 1)
    to = [
        doc.Occurrences.Item(at + 1)
        for at in range(doc.Occurrences.Count)
        if at != target_index and _same_file(_file(doc.Occurrences.Item(at + 1), 1), file)
    ]
    if not to:
        raise ValueError(f"{pattern_part.Name} is placed only once at the top level.")
    patterns = doc.AssemblyPatterns
    taken = {str(patterns.Item(at + 1).Name) for at in range(int(patterns.Count))}
    name = next(f"Copies {n}" for n in range(1, len(taken) + 2) if f"Copies {n}" not in taken)
    count = int(doc.Occurrences.Count)
    # CreateDuplicateEx(PatternName, NumberOfInputParts, InputParts, FromOccurrence,
    #   NumberOfToOccurrences, ToOccurrences)
    patterns.CreateDuplicateEx(name, 1, [part], pattern_part, len(to), to)
    made = doc.Occurrences.Count - count
    if made != len(to):
        raise RuntimeError(f"Solid Edge made {made} copies where {len(to)} were asked for.")
    return {
        **_added(doc, count),
        "undo": f"manage_component, action 'delete', component_name '{name}'.",
        "status": "pattern_created",
        "pattern": name,
        "copies": made,
        "goes_with": str(pattern_part.Name),
    }


def delete_pattern(doc: Any, name: str) -> dict[str, Any]:
    """Take a pattern of components away, with every copy it made."""
    patterns = doc.AssemblyPatterns
    names = [str(patterns.Item(at + 1).Name) for at in range(int(patterns.Count))]
    if name not in names:
        raise ValueError(f"No pattern {name!r}. Patterns: {', '.join(names) or 'none'}.")
    count = int(doc.Occurrences.Count)
    patterns.Delete(name)
    return {
        "status": "deleted",
        "pattern": name,
        "components_removed": count - int(doc.Occurrences.Count),
    }


# ---------------------------------------------------------------------------
# Exploded view
# ---------------------------------------------------------------------------


def explode(doc: Any, spacing: float) -> dict[str, Any]:
    """Move the top-level components apart, each out of the largest one the shortest way.

    Parts that leave the same way and hide each other go one behind the other, in the order in
    which they stand. Shown only: ``placement_undo`` keeps where they belong.
    """
    placement_undo.need_together(doc)
    parts = [doc.Occurrences.Item(at + 1) for at in range(doc.Occurrences.Count)]
    if len(parts) < 2:
        raise ValueError(
            "The assembly has one component at the top level, so nothing can be taken apart. "
            "Open that subassembly on its own and explode it there."
        )
    boxes = [_box(part) for part in parts]

    def volume(at: int) -> float:
        return math.prod(max(side, 1e-6) for side in _size(boxes[at]))

    base = max(range(len(parts)), key=volume)
    low, high = boxes[base]
    gap = spacing or 0.15 * max(_size(boxes[base]))

    ways: dict[tuple[int, int], list[int]] = {}
    for at in range(len(parts)):
        if at == base:
            continue
        # How far the part has to go to be clear of the base, for each of the six ways out.
        clear = {
            (axis, side): (high[axis] - boxes[at][0][axis])
            if side > 0
            else (boxes[at][1][axis] - low[axis])
            for axis in (2, 0, 1)
            for side in (1, -1)
        }
        ways.setdefault(min(clear, key=lambda way: round(clear[way], 6)), []).append(at)

    places = []
    for (axis, side), found in ways.items():
        across = [k for k in range(3) if k != axis]
        done = [(boxes[base], 0.0)]
        for at in sorted(found, key=lambda each: side * _end(boxes[each], axis, side)):
            box = boxes[at]
            go = gap
            for (other_low, other_high), went in done:
                if all(
                    box[0][k] < other_high[k] - CONTACT and box[1][k] > other_low[k] + CONTACT
                    for k in across
                ):
                    front = side * _end((other_low, other_high), axis, side) + went
                    go = max(go, front + gap - side * _end(box, axis, -side))
            done.append((box, go))
            matrix = _matrix(parts[at])
            matrix[12 + axis] += side * go
            places.append((parts[at], matrix))
    placement_undo.explode(doc, places)
    return {
        "status": "exploded",
        "moved": len(places),
        "stays": str(parts[base].Name),
        "spacing": gap,
        "note": (
            "Fit the view to see it all. For show only: a save keeps every part at its real "
            "place in the file. Close the "
            "view with action 'collapse' before you measure, check clashes or change anything."
        ),
    }


def _end(box: tuple[Vector, Vector], axis: int, side: int) -> float:
    return box[1][axis] if side > 0 else box[0][axis]


def collapse(doc: Any) -> dict[str, Any]:
    """Put every part of the exploded view back."""
    moved = placement_undo.collapse(doc)
    if not moved:
        raise ValueError("The exploded view of this assembly is not on.")
    return {"status": "collapsed", "moved": moved}


# ---------------------------------------------------------------------------
# Parts that turn together
# ---------------------------------------------------------------------------


def _relations(occurrence: Any) -> list[Any]:
    relations = occurrence.Relations3d
    return [relations.Item(at + 1) for at in range(int(relations.Count))]


def _free(doc: Any, indexes: tuple[int, int]) -> list[str]:
    """Take the ground relations of these components away; the names of those that had one."""
    freed = []
    for occurrence in (_chain(doc, [at])[0] for at in indexes):
        for relation in reversed(_relations(occurrence)):
            if relation.Type == _GROUND:
                relation.Delete()
                freed.append(str(occurrence.Name))
    return freed


def _own_axis(doc: Any, occurrence: Any) -> tuple[Any, _Round]:
    """The axis a part turns about: that of most of its round surface. With a face on it."""
    axes: list[list[Any]] = []  # face, its _Round, area on this axis
    for face, now, span in _round_faces(occurrence.OccurrenceDocument, _matrix(occurrence)):
        area = span * now.radius * now.length
        for each in axes:
            if _parallel(each[1].axis, now.axis) and _off_axis(now.middle, each[1])[0] < 1e-6:
                each[2] += area
                break
        else:
            axes.append([face, now, area])
    if not axes:
        raise ValueError(f"{occurrence.Name} has no round face, so no axis to turn about.")
    face, now, _ = max(axes, key=lambda each: each[2])
    return doc.CreateReference(occurrence, face), now


def _turn(before: list[float], after: list[float], axis: Vector) -> float:
    """How far a part turned about ``axis``, in radians."""
    sin = cos = 0.0
    for at in (0, 4, 8):
        a, b = before[at : at + 3], after[at : at + 3]
        across = sync_edits._cross(a, b)
        along = [sum(v[k] * axis[k] for k in range(3)) for v in (a, b)]
        sin += sum(across[k] * axis[k] for k in range(3))
        cos += sum(a[k] * b[k] for k in range(3)) - along[0] * along[1]
    return math.atan2(sin, cos)


def _drag(doc: Any, part: Any, angle: float, axis: Vector, face: Any) -> None:
    # DragComponentRotation(Occurrence, 0, 0, Angle, SolveRelations, DetectCollisions,
    #   MoveGrounded, X, Y, Z, Sensitivity, EdgeOrAxis)
    doc.DragComponentRotation(part, 0, 0, angle, True, False, False, *axis, 0.001, face)


def _link(doc: Any, kind: str, indexes: tuple[int, int], make: Any) -> dict[str, Any]:
    """Free both components from the ground and relate them; all back when that fails.

    ``make(parts)`` adds the relation, and raises when it does not work. A new relation says
    unsolved until something is dragged, so its status alone proves nothing.
    """
    placement_undo.need_together(doc)
    if indexes[0] == indexes[1]:
        raise ValueError("Give two different components.")
    parts = [_chain(doc, [at])[0] for at in indexes]
    before = _everywhere(doc)
    count = int(doc.Relations3d.Count)
    freed = []
    for part in parts:
        for relation in reversed(_relations(part)):
            if relation.Type == _GROUND:
                relation.Delete()
                freed.append(part)
    try:
        make(parts)
    except Exception:
        while doc.Relations3d.Count > count - len(freed):
            doc.Relations3d.Item(doc.Relations3d.Count).Delete()
        _put_back(before)
        for part in freed:
            doc.Relations3d.AddGround(part)
        raise
    _put_back(before)
    names = [str(part.Name) for part in freed]
    undo = "manage_relation 'delete' on this relation, the last one in its list."
    if names:
        undo += f" Then ground what was held before with manage_component: {', '.join(names)}."
    return {
        "status": "created",
        "type": kind,
        "occurrence1": indexes[0],
        "occurrence2": indexes[1],
        "no_longer_grounded": names,
        "undo": undo,
    }


def _everywhere(doc: Any) -> list[tuple[Any, list[float]]]:
    """Every top-level part with its place: a drag also moves what is linked to the part."""
    parts = [doc.Occurrences.Item(at + 1) for at in range(doc.Occurrences.Count)]
    return [(part, _matrix(part)) for part in parts]


def _put_back(places: list[tuple[Any, list[float]]]) -> None:
    for part, matrix in places:
        if _matrix(part) != matrix:
            part.PutMatrix(matrix, True)


def gear(
    doc: Any, indexes: tuple[int, int], ratios: tuple[float, float], opposite: bool
) -> dict[str, Any]:
    """Couple the turning of two components, each about its own axis."""
    lines: list[_Round] = []

    def make(parts: list[Any]) -> None:
        sides = [_own_axis(doc, part) for part in parts]
        faces = [face for face, _ in sides]
        lines.extend(line for _, line in sides)
        same_way = sum(p * q for p, q in zip(lines[0].axis, lines[1].axis, strict=True)) >= 0
        wanted = ratios[1] / ratios[0] * (-1 if opposite == same_way else 1)
        # Which way a face's axis runs for Solid Edge is not to be read, so turn and see.
        for flip in (opposite, not opposite):
            # AddGear(Element1, Element2, GearType, RatioType, GearRatio1, GearRatio2, Flip)
            relation = doc.Relations3d.AddGear(*faces, 0, 0, *map(float, ratios), flip)
            before = _everywhere(doc)
            start = [_matrix(part) for part in parts]
            _drag(doc, parts[0], _TRIAL, lines[0].axis, faces[0])
            first, second = (
                _turn(was, _matrix(part), line.axis)
                for was, part, line in zip(start, parts, lines, strict=True)
            )
            if abs(first) > _TRIAL / 2 and abs(second - wanted * first) < 1e-6:
                return
            relation.Delete()
            _put_back(before)
        raise RuntimeError(
            "The second part did not turn along with the first, so the gear was taken back. "
            "Another relation may hold it: see manage_relation 'list'."
        )

    reply = _link(doc, "gear", indexes, make)
    return {
        **reply,
        "ratio1": ratios[0],
        "ratio2": ratios[1],
        "opposite": opposite,
        "axes": [{"point": list(line.middle), "direction": list(line.axis)} for line in lines],
    }


def tie(doc: Any, index1: int, index2: int) -> dict[str, Any]:
    """Make two components move and turn as one."""

    def make(parts: list[Any]) -> None:
        # AddRigidSet(NumberOfOccurrences, Occurrences)
        relation = doc.Relations3d.AddRigidSet(2, parts)
        _drag(doc, parts[0], 0.0, (0.0, 0.0, 1.0), None)  # solves it, and turns nothing
        if relation.Status != _SOLVED:
            raise RuntimeError("Solid Edge could not tie these two together: taken back.")

    return _link(doc, "rigid_set", (index1, index2), make)


def _round_face_on(doc: Any, occurrence: Any, point: Vector, axis: Vector) -> Any:
    """A Reference to a round face of ``occurrence`` about this line."""
    line = _Round(point, axis, 0.0, 0.0, False)
    for face, now, _ in _round_faces(occurrence.OccurrenceDocument, _matrix(occurrence)):
        if _parallel(now.axis, axis) and _off_axis(now.middle, line)[0] < _ON_AXIS:
            return doc.CreateReference(occurrence, face)
    raise ValueError(
        f"{occurrence.Name} is linked to other parts, so it can only turn about the axis of one "
        "of its own round faces, and none is on this line. query_component 'face' gives the "
        "base point and axis of a round face."
    )


def turn_linked(
    doc: Any, component_index: int, point: Vector, axis: Vector, angle: float
) -> dict[str, Any]:
    """Turn a component and let the parts it is linked to follow.

    ``Occurrence.Rotate`` raises E_FAIL on such a part. ``DragComponentRotation`` turns about a
    round face, right-handed about the axis of that face, which can run either way: the
    direction arguments change nothing. So the result is read, and turned back if it was wrong.
    """
    occurrence = _chain(doc, [component_index])[0]
    face = _round_face_on(doc, occurrence, point, axis)
    before = _everywhere(doc)
    want = turned(before[component_index][1], point, axis, angle)

    def drag(way: float) -> bool:
        _drag(doc, occurrence, way * angle, axis, face)
        return max(abs(a - b) for a, b in zip(_matrix(occurrence), want, strict=True)) < 1e-5

    placement_undo.need_together(doc)
    if not drag(1.0):
        _put_back(before)
        if not drag(-1.0):
            _put_back(before)
            raise RuntimeError(
                "The relations of this component do not let it turn like this. Nothing moved. "
                "manage_relation 'list' shows them: a grounded partner blocks it."
            )
    moved = [
        at
        for at, (part, matrix) in enumerate(before)
        if max(abs(a - b) for a, b in zip(_matrix(part), matrix, strict=True)) > 1e-7
    ]
    placement_undo.remember_places(doc, [before[at] for at in moved])
    return {
        "changed_components": moved,
        "status": "rotated",
        "component_index": component_index,
        "angle_degrees": round(math.degrees(angle), 9),
        "turned_along": [str(before[at][0].Name) for at in moved if at != component_index],
    }
