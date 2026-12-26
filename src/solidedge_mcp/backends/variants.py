"""Variants: a family of parts, a family of assemblies, and the SolidWorks configurations.

All verified on Solid Edge 2026 on copies of the overender sample (26 and 27 Dec 2026):

* ``CreateFamilyFile`` raises E_FAIL on a document with unsaved changes, so a save comes right
  before it. With its last argument True the family is of positions, which leaves no part out.
* While a member is active, places, ``Visible`` and ``ExcludeObject`` belong to that member only,
  also after the file was opened again. A left-out part leaves ``Occurrences``: later indexes drop.
* ``SaveCopyAs`` to an .asm on a family that was never saved ("STG error") makes every later save
  of the session fail. So each change of an assembly's members is saved at once.
* The full name of a family ends in ``!Master`` and a control character (``document_path``).
* An imported part has no sizes and no dimension can be put on it from outside. Its lengths are
  made as separate files: a copy each, in which one face is moved.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
from collections import Counter, defaultdict
from typing import Any

from . import placement_undo, solidworks_file, sync_edits
from .comutil import com_get, document_path
from .constants import (
    DocumentTypeConstants,
    FeatureStatusConstants,
    UnitTypeConstants,
    VariableNameBy,
    VariableVarType,
)
from .errors import describe_exception
from .invoke import put_indexed
from .value_units import LENGTH_POWER

_MOST_SIZES = 10
_MOST_NAMED = 12
#: Two places this close are the same: 0.001 mm, and 0.001 mm over 1 m for a turn.
_SAME = 1e-6
#: A length made by moving a face is right within 0.001 mm.
_EXACT = 1e-6
_BAD_NAME = re.compile(r'[\\/:*?"<>|!\x00-\x1f]')
_STATUS = {
    1: "no file yet",
    2: "file up to date",
    3: "file out of date",
    4: "link to its file broken",
    7: "released",
}


def _is_assembly(doc: Any) -> bool:
    return com_get(doc, "Type") in (
        DocumentTypeConstants.igAssemblyDocument,
        DocumentTypeConstants.igWeldmentAssemblyDocument,
    )


def _need_name(name: str) -> str:
    name = name.strip()
    if not name or len(name) > 60 or _BAD_NAME.search(name) or name.endswith("."):
        raise ValueError(
            'Give name: up to 60 characters, without \\ / : * ? " < > | ! and no dot at the end.'
        )
    return name


def _need_file(doc: Any) -> str:
    """The document's own path. Without one, or read-only, a save would stop on a question box."""
    path = document_path(doc)
    if not os.path.isabs(path) or com_get(doc, "ReadOnly"):
        raise ValueError(
            "Variants are kept in the file, so this needs a saved file that is not read-only. "
            "Save the document under a name first."
        )
    return path


def _file_for(path: str, name: str) -> str:
    """Beside ``path``: "bracket long.par", for the name "long" and for "bracket long"."""
    stem, extension = os.path.splitext(path)
    folder, own = os.path.split(stem)
    if name.lower().startswith(own.lower()):
        return os.path.join(folder, f"{name}{extension}")
    return f"{stem} {name}{extension}"


def _members(collection: Any) -> list[Any]:
    return [collection.Item(at + 1) for at in range(int(com_get(collection, "Count", 0) or 0))]


def _find(names: list[str], name: str) -> str:
    for each in names:
        if each.lower() == name.strip().lower():
            return each
    raise ValueError(
        f"There is no variant '{name}'. "
        + (f"There are: {', '.join(names)}." if names else "This file has no variants yet.")
    )


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _family(doc: Any) -> Any:
    """The members of an assembly, or None when it is no family."""
    return doc.AssemblyFamilyMembers if com_get(doc, "IsFileFamilyByDocument") is True else None


def _member_names(family: Any) -> list[str]:
    return [str(each.MemberName) for each in _members(family)] if family is not None else []


def _active(family: Any, names: list[str]) -> str:
    # After the file was opened again it can read "Master": the first member then.
    active = str(com_get(family, "ActiveMember", "") or "")
    return active if active in names else names[0]


def path_to_draw(doc: Any) -> str:
    """The path for the model link of a drawing: of a family, the variant that is active.

    ``x.asm!Light`` draws that member (2026). The full name of a family names no member.
    """
    path = document_path(doc)
    names = _member_names(_family(doc)) if _is_assembly(doc) else []
    return f"{path}!{_active(_family(doc), names)}" if names else path


def _leaves_family(doc: Any) -> None:
    """Undo keeps places, and those belong to one member: they must not reach another one."""
    placement_undo.need_together(doc)
    placement_undo.forget(doc)


def _new_member(doc: Any, name: str, first: str) -> None:
    """A new member that is a copy of the active one, and active."""
    family = _family(doc)
    if family is None:
        doc.Save()
        doc.CreateFamilyFile(first, name, False)
        family = _family(doc)
    else:
        family.NewMember(name)
    with contextlib.suppress(Exception):
        family.GlobalEditMode = False
    family.ActivateMember(name)


def _member(doc: Any, name: str) -> Any:
    return next(each for each in _members(_family(doc)) if str(each.MemberName) == name)


def _leave_out(doc: Any, name: str, occurrences: list[Any]) -> None:
    member = _member(doc, name)
    before = int(doc.Occurrences.Count)
    for each in occurrences:
        member.ExcludeObject(each)
    if int(doc.Occurrences.Count) != before - len(occurrences):
        raise RuntimeError("Solid Edge did not leave out all the parts.")


def _first_name(doc: Any) -> str:
    """What the assembly as it is now is called when it gets its first variant."""
    found = _solidworks(document_path(doc))
    if found and found.last_saved and not _BAD_NAME.search(found.last_saved):
        return found.last_saved
    return "Default"


def _add_to_assembly(doc: Any, name: str, without: list[int]) -> dict[str, Any]:
    _need_file(doc)
    _leaves_family(doc)
    family = _family(doc)
    names = _member_names(family)
    first = _active(family, names) if names else _first_name(doc)
    if name.lower() in {each.lower() for each in names or [first]}:
        raise ValueError(f"There is a variant '{name}' already. Give another name.")
    count = int(doc.Occurrences.Count)
    if any(not 0 <= at < count for at in without) or len(set(without)) >= count:
        raise ValueError(f"without: component indexes from 0 to {count - 1}, not all of them.")
    left_out = [str(doc.Occurrences.Item(at + 1).Name) for at in sorted(set(without))]
    _new_member(doc, name, first)
    if without:
        _leave_out(doc, name, [doc.Occurrences.Item(at + 1) for at in sorted(set(without))])
    doc.Save()
    return {
        "status": "variant added",
        "saved": True,
        "active": name,
        "variants": _member_names(_family(doc)),
        "copy_of": first,
        "left_out": left_out,
        "note": (
            f"'{name}' is active: what you move, hide or leave out now belongs to it alone, and "
            f"'{first}' stays as it was. A changed part file changes in every variant. "
            + ("Component indexes are lower now: list the components again. " if without else "")
            + _OPENS_IN.format(names[0] if names else first)
        ),
    }


#: Whatever was active at the save (measured 27 Dec 2026).
_OPENS_IN = "The file always opens in '{}', also when it is saved in another variant."


def _use_in_assembly(doc: Any, name: str) -> dict[str, Any]:
    family = _family(doc)
    names = _member_names(family)
    name = _find(names, name)
    _leaves_family(doc)
    family.ActivateMember(name)
    if _active(family, names) != name:
        raise RuntimeError(f"Solid Edge did not switch to '{name}'.")
    parts = _members(doc.Occurrences)
    return {
        "status": "variant active",
        "active": name,
        "variants": names,
        "component_count": len(parts),
        "hidden_components": sum(1 for each in parts if com_get(each, "Visible") is False),
        "note": (
            "Component indexes can differ per variant: list the components again. "
            + _OPENS_IN.format(names[0])
        ),
    }


# ---------------------------------------------------------------------------
# SolidWorks configurations
# ---------------------------------------------------------------------------


def _solidworks(path: str) -> solidworks_file.Configurations | None:
    twin = solidworks_file.beside(path)
    try:
        return solidworks_file.configurations(twin) if twin else None
    except (OSError, ValueError):
        return None


def _moved(part: solidworks_file.Placed, base: solidworks_file.Placed) -> bool:
    return any(abs(a - b) > _SAME for a, b in zip(part.matrix[:15], base.matrix[:15], strict=True))


def _differences(found: solidworks_file.Configurations, name: str) -> dict[str, Any] | None:
    """What a configuration does otherwise than the opened one, or None when that is not known."""
    parts, base = found.parts.get(name), found.parts.get(found.last_saved)
    if not parts or not base or [p.file for p in parts] != [p.file for p in base]:
        return None
    pairs = [(a, b) for a, b in zip(parts, base, strict=True) if not a.left_out]
    sizes = {f"{a.file}: {a.configuration}" for a, b in pairs if a.configuration != b.configuration}
    return {
        "left_out": sum(a.left_out for a in parts) - sum(b.left_out for b in base),
        "hidden": sum(a.hidden and not b.hidden for a, b in pairs),
        "moved": sum(_moved(a, b) for a, b in pairs),
        "other_part_sizes": sorted(sizes)[:_MOST_NAMED],
    }


def _is_same(differences: dict[str, Any]) -> bool:
    return not any(differences.values())


def _used_by(twin: str) -> dict[str, list[str]]:
    """Per configuration of a SolidWorks part, the assemblies beside it that place it so.

    An assembly brings the part in with the configuration it uses, not the one the part
    file was last saved with (sample: 1041-1042 against 1041-1041, 27 Dec 2026).
    """
    folder, part = os.path.dirname(twin), os.path.splitext(os.path.basename(twin))[0].lower()
    used: dict[str, list[str]] = {}
    beside = sorted(each for each in os.listdir(folder) if each.lower().endswith(".sldasm"))
    for name in beside[:_MOST_NAMED]:
        found = _solidworks(os.path.join(folder, os.path.splitext(name)[0] + ".asm"))
        placed = found.parts.get(found.last_saved, []) if found else []
        for configuration in {p.configuration for p in placed if p.file.lower() == part}:
            used.setdefault(configuration, []).append(name)
    return used


def _describe(path: str) -> dict[str, Any]:
    """The configurations of the SolidWorks file beside ``path``, for the list of variants."""
    twin = solidworks_file.beside(path)
    if twin is None:
        return {}
    found = _solidworks(path)
    if found is None:
        return {
            "solidworks": {
                "file": os.path.basename(twin),
                "note": "Its configurations cannot be read: SolidWorks 2015 or newer lists them.",
            }
        }
    listed: list[dict[str, Any]] = []
    used = {} if found.parts else _used_by(twin)
    unsure = bool(set(used) - {found.last_saved})
    for name in found.names:
        entry: dict[str, Any] = {"name": name}
        if unsure:
            entry.update({"last_saved": True} if name == found.last_saved else {})
            entry.update({"used_by": used[name]} if name in used else {})
        elif name == found.last_saved:
            entry["opened"] = True
        elif found.parts:
            differences = _differences(found, name)
            if differences is None:
                entry["differs"] = "not known"
            elif _is_same(differences):
                entry["differs"] = "the file shows no difference"
            else:
                entry.update({key: value for key, value in differences.items() if value})
        if name in found.stale:
            entry["not_rebuilt"] = True
        listed.append(entry)
    note = "Solid Edge opened one configuration, the one last saved in SolidWorks."
    if unsure:
        note = (
            "Solid Edge has one configuration of this part: the used_by one when the part came in "
            "with that assembly, the last_saved one when the part file was opened by itself."
        )
    if len(found.names) > 1:
        note += " The others are not in the Solid Edge file."
        if found.parts:
            note += " Action solidworks_variants makes those that differ."
        if found.stale:
            note += (
                " not_rebuilt: SolidWorks did not update it at the last save, so its places in "
                "the file can be old, and a position that differs may show no difference here."
            )
    if len(found.names) > 1 and not found.parts:
        note += (
            " Their sizes are not in readable form: open the part in SolidWorks with the wanted "
            "configuration active, save it, and open that file; or use Siemens' migration tool."
        )
    return {
        "solidworks": {
            "file": os.path.basename(twin),
            "configurations": listed,
            "note": note,
        }
    }


def _pair(doc: Any, base: list[solidworks_file.Placed]) -> list[int]:
    """For each part in the SolidWorks file its index in the assembly.

    Per file both lists have the same order (86 of 86 on the sample); the copy numbers differ.
    """
    here: dict[str, list[int]] = defaultdict(list)
    for at, each in enumerate(_members(doc.Occurrences)):
        name = os.path.basename(str(each.OccurrenceFileName))
        here[os.path.splitext(name)[0].lower()].append(at)
    counts = Counter(part.file for part in base)
    if {file: len(indexes) for file, indexes in here.items()} != dict(counts):
        raise ValueError(
            "The parts of this assembly are no longer those of the SolidWorks file: some were "
            "added, removed or swapped. Do this right after the assembly was opened."
        )
    taken: Counter[str] = Counter()
    found = []
    for part in base:
        found.append(here[part.file][taken[part.file]])
        taken[part.file] += 1
    return found


def from_solidworks(doc: Any) -> dict[str, Any]:
    """Make each SolidWorks configuration that differs a variant of this assembly."""
    if not _is_assembly(doc):
        raise ValueError("This needs the assembly: the file of a part does not hold its sizes.")
    path = _need_file(doc)
    twin = solidworks_file.beside(path)
    if twin is None:
        raise ValueError("There is no SolidWorks assembly of the same name beside this file.")
    found = _solidworks(path)
    base = found.parts.get(found.last_saved) if found else None
    if found is None or not base:
        raise ValueError(
            f"The configurations in {os.path.basename(twin)} cannot be read. "
            "SolidWorks 2015 or newer lists them."
        )
    names = _member_names(_family(doc)) if _family(doc) is not None else []
    if names and found.last_saved not in names:
        raise ValueError(
            f"No variant here is called '{found.last_saved}', the configuration that was opened, "
            f"so there is nothing to start from. The variants: {', '.join(names)}."
        )
    if any(part.left_out for part in base):
        raise ValueError(
            f"'{found.last_saved}', the configuration that was opened, leaves parts out, and "
            "those are not in this assembly. Save the file in SolidWorks with all parts first."
        )
    _leaves_family(doc)
    if names:
        _family(doc).ActivateMember(found.last_saved)
    places = _pair(doc, base)
    made: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for name in found.names:
        if name == found.last_saved:
            continue
        if name.lower() in [each.lower() for each in names]:
            skipped.append({"name": name, "why": "there is a variant of this name already"})
            continue
        differences = _differences(found, name)
        if differences is None or _is_same(differences):
            why = "its parts cannot be compared" if differences is None else "no difference stored"
            if name in found.stale and differences is not None:
                why += "; SolidWorks did not rebuild it at the last save, so ask what it changes"
            skipped.append({"name": name, "why": why})
            continue
        if _BAD_NAME.search(name):
            skipped.append({"name": name, "why": "its name has a character that is not allowed"})
            continue
        if made:
            _family(doc).ActivateMember(found.last_saved)
        _new_member(doc, name, found.last_saved)
        occurrences = _members(doc.Occurrences)
        out = []
        for part, was, at in zip(found.parts[name], base, places, strict=True):
            if part.left_out:
                out.append(occurrences[at])
                continue
            if _moved(part, was):
                occurrences[at].PutMatrix(part.matrix[:15] + [1.0], True)
            if part.hidden != was.hidden:
                occurrences[at].Visible = not part.hidden
        _leave_out(doc, name, out)
        entry = {"name": name, **{key: value for key, value in differences.items() if value}}
        if name in found.stale:
            entry["not_rebuilt"] = True
        made.append(entry)
    if made:
        _family(doc).ActivateMember(found.last_saved)
        doc.Save()
    return {
        "status": "variants made" if made else "nothing to make",
        "saved": bool(made),
        "active": found.last_saved,
        "made": made,
        "not_made": skipped,
        "note": (
            "Made from what is stored in the SolidWorks file. other_part_sizes: the "
            "configuration uses another size of that part; here it keeps the opened size. "
            "not_rebuilt: SolidWorks had not updated it, so its places can be old."
        ),
    }


# ---------------------------------------------------------------------------
# Part with sizes of its own
# ---------------------------------------------------------------------------


def _part_family(doc: Any) -> Any:
    family = com_get(doc, "FamilyMembers")
    if family is None:
        raise ValueError("Variants need a part, a sheet metal part or an assembly.")
    return family


def _shown(value: Any, unit: Any) -> dict[str, Any]:
    if unit in LENGTH_POWER:
        power = LENGTH_POWER[unit]
        return {("mm", "mm2", "mm3")[power - 1]: round(value * 1000**power, 6)}
    if unit == UnitTypeConstants.igUnitAngle:
        return {"degrees": round(math.degrees(value), 6)}
    return {"value": value}


def _stored(value: float, unit: Any) -> float:
    if unit in LENGTH_POWER:
        return float(value / 1000 ** LENGTH_POWER[unit])
    return math.radians(value) if unit == UnitTypeConstants.igUnitAngle else float(value)


def _columns(member: Any) -> dict[str, tuple[int, Any]]:
    """The sizes a family drives: name -> place in the table, unit."""
    found = {}
    for at in range(1, int(com_get(member, "VariableCount", 0) or 0) + 1):
        variable = member.Variable(at)
        found[str(variable.DisplayName)] = (at, com_get(variable, "UnitsType"))
    return found


def _describe_member(member: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": str(member.Name),
        "sizes": {
            name: _shown(member.Value(at), unit) for name, (at, unit) in _columns(member).items()
        },
    }
    status = _STATUS.get(com_get(member, "Status", 0))
    if status:
        entry["file_status"] = status
    return entry


def _part_variables(doc: Any) -> dict[str, Any]:
    """The sizes that can be set: those the user named and the dimensions, without a formula."""
    found = {}
    listed = doc.Variables.Query(
        "*", VariableNameBy.seVariableNameByBoth, VariableVarType.SeVariableVarTypeBoth, True
    )
    for each in _members(listed):
        name = str(com_get(each, "DisplayName", "") or "")
        if name and not name.startswith("PhysicalProperties_") and not com_get(each, "Formula"):
            found[name] = each
    return found


def _failed_features(doc: Any) -> set[str]:
    return {
        str(each.Name)
        for each in _members(com_get(doc, "DesignEdgebarFeatures"))
        if com_get(each, "Status") == FeatureStatusConstants.igFeatureFailed
    }


def _shape(doc: Any) -> tuple[float, ...]:
    """Volume in mm3 and box in mm: enough to see that a size drives nothing."""
    body = doc.Models.Item(1).Body
    low, high = body.GetRange([0.0] * 3, [0.0] * 3)
    return (
        round(float(body.Volume) * 1e9, 2),
        *(round(float(each) * 1000, 3) for each in (*low, *high)),
    )


def _add_to_part(doc: Any, name: str, values: dict[str, float]) -> dict[str, Any]:
    family = _part_family(doc)
    names = [str(each.Name) for each in _members(family)]
    if name.lower() in {each.lower() for each in names or ["Default"]}:
        raise ValueError(f"There is a variant '{name}' already. Give another name.")
    known = _part_variables(doc)
    if not known:
        raise ValueError(
            "This part has no sizes to vary: an imported part is a shape without dimensions. For "
            "other lengths use action variant_sizes: it makes one file per length."
        )
    lost = [each for each in values if each not in known]
    if lost or not values:
        raise ValueError(
            f"{'Not a size that can be set: ' + ', '.join(lost) if lost else 'Give values'}. "
            f"values is {{size name: mm or degrees}}; the sizes are: "
            f"{', '.join(list(known)[:_MOST_NAMED])}."
        )
    driven = _columns(family.Item(1)) if names else {}
    for each in values:
        if each not in driven:
            family.AddFamilyVariable(known[each])
    if not names:
        family.Add("Default")  # the part as it is, so there is a way back
    before, failed_before = _shape(doc), _failed_features(doc)
    member = family.Add(name)
    try:
        for each, (at, unit) in _columns(member).items():
            if each in values:
                put_indexed(member, "Value", at, _stored(values[each], unit))
        member.Apply()
        failed = _failed_features(doc) - failed_before
        if failed:
            raise RuntimeError(f"{', '.join(sorted(failed))} fails with them")
        same = _shape(doc) == before
    except Exception as e:
        member.Delete()
        shown = names[0] if names else "Default"
        family.Item(shown).Apply()
        raise RuntimeError(
            f"The part cannot take these sizes, so '{name}' was not made and the part shows "
            f"'{shown}': {describe_exception(e)}"
        ) from e
    return {
        "status": "variant added",
        "active": name,
        "variants": [_describe_member(each) for each in _members(family)],
        **({"warning": "The shape did not change: these sizes drive nothing."} if same else {}),
        "note": "The part shows this variant now. Save the part to keep it in the file.",
    }


def _write_part_files(doc: Any, chosen: list[Any], path: str) -> list[dict[str, Any]]:
    written = []
    for member in chosen:
        target = _file_for(path, str(member.Name))
        own = str(com_get(member, "DocumentName", "") or "")
        # Its own file from before is written again without a question; another file is not touched.
        if os.path.exists(target) and os.path.normcase(own) != os.path.normcase(target):
            raise ValueError(f"{target} exists already and is not the file of this variant.")
        member.DocumentName = target
        member.Populate()
        if not os.path.exists(target):
            raise RuntimeError(f"Solid Edge wrote no file for '{member.Name}'.")
        written.append({"name": str(member.Name), "path": target})
    return written


# ---------------------------------------------------------------------------
# Imported part: one file per length
# ---------------------------------------------------------------------------


def _extent(doc: Any, axis: int) -> float:
    low, high = doc.Models.Item(1).Body.GetRange([0.0] * 3, [0.0] * 3)
    return float(high[axis] - low[axis])


def _face_of(doc: Any, face_id: int) -> Any:
    faces = doc.Models.Item(1).Body.Faces(1)
    for each in _members(faces):
        if com_get(each, "ID") == face_id:
            return each
    raise ValueError(f"The part has no face with id {face_id}.")


def _make_size(app: Any, target: str, face_id: int, axis: int, length: float) -> dict[str, Any]:
    """Give the copy at ``target`` its length. Raises when neither way gives exactly that."""
    problem = "the length did not come out right"
    # With the live rules on, a symmetric part moves both ends: 50 mm became 100 (motor bracket).
    for only_this_face in (True, False):
        copy = app.Documents.Open(target)
        keep = False
        try:
            faces = int(copy.Models.Item(1).Body.Faces(1).Count)
            change = length - _extent(copy, axis)
            if abs(change) > _EXACT:
                sync_edits.move_face(copy, -1, change, None, only_this_face, face_id)
            if abs(_extent(copy, axis) - length) <= _EXACT:
                body = copy.Models.Item(1).Body  # read before the save: after it, it is stale
                volume, lost = float(body.Volume), faces - int(body.Faces(1).Count)
                copy.Save()
                keep = True
                return {
                    "length_mm": round(length * 1000, 6),
                    "volume_mm3": round(volume * 1e9, 3),
                    **({"faces_lost": lost} if lost > 0 else {}),
                }
        except Exception as e:
            problem = str(e)
        finally:
            sync_edits.forget(copy)
            if not keep:
                with contextlib.suppress(Exception):
                    copy.Dirty = False
            copy.Close(False)
    raise RuntimeError(problem[:200])


def sizes(app: Any, doc: Any, face_id: int, lengths: dict[str, float]) -> dict[str, Any]:
    """One new part file per length; ``lengths`` is {name: overall length in mm}."""
    if _is_assembly(doc) or com_get(doc, "Models") is None:
        raise ValueError("Open the part itself first: this works on the part file in front.")
    path = _need_file(doc)
    if not 1 <= len(lengths) <= _MOST_SIZES or any(
        not math.isfinite(each) or each <= 0 for each in lengths.values()
    ):
        raise ValueError(f"Give values as {{name: length in mm}}, 1 to {_MOST_SIZES} of them.")
    if int(doc.Models.Count) != 1:
        raise ValueError("The part has more than one body, so one face does not set its length.")
    face = _face_of(doc, face_id)
    normal = sync_edits.face_normal(face)
    axis = max(range(3), key=lambda at: abs(normal[at]))
    if abs(normal[axis]) < 1 - 1e-6:
        raise ValueError("Take a flat end face that looks along X, Y or Z.")
    body = doc.Models.Item(1).Body
    ends = body.GetRange([0.0] * 3, [0.0] * 3)[1 if normal[axis] > 0 else 0]
    if abs(sync_edits.face_box(face)[0][axis] - ends[axis]) > _EXACT:
        raise ValueError("This face is not at the end of the part. Take the end face.")
    targets = {_need_name(name): _file_for(path, _need_name(name)) for name in lengths}
    there = [target for target in targets.values() if os.path.exists(target)]
    if there or len({target.lower() for target in targets.values()}) != len(lengths):
        raise ValueError(
            "These files exist already, give other names: " + ", ".join(there)
            if there
            else "Two of the names are the same."
        )
    made: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    now, volume = _extent(doc, axis), float(body.Volume)
    for (name, target), wanted in zip(targets.items(), lengths.values(), strict=True):
        try:
            doc.SaveCopyAs(target)
            made.append(
                {
                    "name": name,
                    "path": target,
                    **_make_size(app, target, face_id, axis, wanted / 1000),
                }
            )
        except Exception as e:
            failed.append({"name": name, "error": str(e)[:200]})
            with contextlib.suppress(OSError):
                os.remove(target)  # our own copy from a moment ago, with the wrong length
    doc.Activate()
    if not made:
        raise RuntimeError(f"No file was made: {failed[0]['error']}")
    return {
        "status": "files made",
        "along": "XYZ"[axis],
        "length_now_mm": round(now * 1000, 6),
        "volume_now_mm3": round(volume * 1e9, 3),
        "made": made,
        **({"failed": failed} if failed else {}),
        "note": (
            "The open part is unchanged. Each file is a part of its own, not linked to the "
            "others. faces_lost: a hole or round near that end is gone, so check that file."
        ),
    }


# ---------------------------------------------------------------------------
# For both
# ---------------------------------------------------------------------------


def listing(doc: Any) -> dict[str, Any]:
    """The variants of the active document, and the SolidWorks configurations beside it."""
    solidworks = _describe(document_path(doc))
    if _is_assembly(doc):
        family = _family(doc)
        names = _member_names(family)
        active = {"active": _active(family, names)} if names else {}
        return {"kind": "assembly", "variants": names, **active, **solidworks}
    family = _part_family(doc)
    if com_get(doc, "IsFamilyOfPartsMember") is True:
        return {
            "kind": "part",
            "variants": [],
            "note": "This part is itself one variant, made from the file of its family.",
            **solidworks,
        }
    listed = [_describe_member(each) for each in _members(family)]
    return {"kind": "part", "variants": listed, **solidworks}


def add(
    doc: Any, name: str, values: dict[str, float] | None, without: list[int] | None
) -> dict[str, Any]:
    name = _need_name(name)
    if _is_assembly(doc):
        if values:
            raise ValueError("An assembly variant has no sizes: open the part to vary those.")
        return _add_to_assembly(doc, name, without or [])
    if without:
        raise ValueError("without leaves parts out of an assembly; this is a part.")
    return _add_to_part(doc, name, values or {})


def use(doc: Any, name: str) -> dict[str, Any]:
    if _is_assembly(doc):
        return _use_in_assembly(doc, name)
    members = {str(each.Name): each for each in _members(_part_family(doc))}
    chosen = members[_find(list(members), name)]
    chosen.Apply()
    return {"status": "variant active", "active": str(chosen.Name), **_describe_member(chosen)}


def delete(doc: Any, name: str) -> dict[str, Any]:
    if not _is_assembly(doc):
        members = {str(each.Name): each for each in _members(_part_family(doc))}
        name = _find(list(members), name)
        members[name].Delete()
        return {
            "status": "variant deleted",
            "deleted": name,
            "variants": [each for each in members if each != name],
            "note": "The part keeps the sizes it shows now. A file made of the variant stays.",
        }
    _need_file(doc)
    family = _family(doc)
    names = _member_names(family)
    name = _find(names, name)
    if len(names) == 1:
        raise ValueError("This is the last variant: the assembly itself. It cannot be deleted.")
    if name == names[0]:  # Solid Edge answers "Exception occurred"
        raise ValueError(
            f"'{name}' is the first variant, the one the file opens in: it has to stay."
        )
    _leaves_family(doc)
    left = [each for each in names if each != name]
    if _active(family, names) == name:
        family.ActivateMember(left[0])
    family.DeleteMember(name)
    doc.Save()
    return {
        "status": "variant deleted",
        "saved": True,
        "deleted": name,
        "active": _active(_family(doc), left),
        "variants": left,
    }


def files(doc: Any, name: str) -> dict[str, Any]:
    """Write one variant, or all of them, as files of their own beside this one."""
    path = _need_file(doc)
    if not _is_assembly(doc):
        members = {str(each.Name): each for each in _members(_part_family(doc))}
        _find(list(members), name or next(iter(members), ""))
        chosen = [members[_find(list(members), name)]] if name else list(members.values())
        written = _write_part_files(doc, chosen, path)
        return {"status": "files written", "files": written}
    family = _family(doc)
    names = _member_names(family)
    wanted = [_find(names, name or next(iter(names), ""))] if name or not names else names
    targets = {each: _file_for(path, each) for each in wanted}
    there = [target for target in targets.values() if os.path.exists(target)]
    if there:
        raise ValueError(f"These files exist already: {', '.join(there)}.")
    with placement_undo.together(doc):
        doc.Save()
    for each, target in targets.items():
        family.SaveMember(each, target)
        if not os.path.exists(target):
            raise RuntimeError(f"Solid Edge wrote no file for '{each}'.")
    return {
        "status": "files written",
        "files": [{"name": each, "path": target} for each, target in targets.items()],
        "note": "Each is a plain assembly that uses the same part files.",
    }
