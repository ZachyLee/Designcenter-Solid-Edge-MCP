"""Query operations for assembly components."""

import contextlib
import math
import os
import re
import shutil
import tempfile
import time
from typing import Any

from solidedge_mcp.backends.errors import error_result

from ..comutil import describe_document_type
from ..invoke import (
    IN,
    IN_OUT,
    OUT,
    VT_ARRAY,
    VT_BYREF,
    VT_DISPATCH,
    VT_I4,
    VT_VARIANT,
    invoke_method,
)
from ..logging import get_logger
from ._base import com_get

_logger = get_logger(__name__)

#: How long get_document_tree may walk before it stops and reports what it
#: left out. A 1,200-part assembly took more than two minutes to walk whole.
TREE_SECONDS = 60.0

#: How long check_interference may look for where the clashing parts sit. The
#: walk of a 5,598-part assembly took 25 s on Solid Edge 2026.
PLACES_SECONDS = 30.0

#: Range boxes are read for the top level and the level under it only: one
#: more COM call per node would double the walk on a big assembly.
BOX_DEPTH = 1

#: A part occurrence ("bolt.par:1", "plate.psm:3") has no children to read.
_PART_NAME = re.compile(r"\.(par|psm)(:\d+)?$", re.IGNORECASE)


#: AssemblyDocument.CheckInterference(NumElementsSet1, Set1, Status, ComparisonMethod,
#:   NumElementsSet2, Set2, AddInterferenceAsOccurrence, ReportFilename, ReportType,
#:   NumInterferences, InterferingPartsSet1, InterferingPartsOtherSet, ...).
#: The types that work on Solid Edge 2026. The late-bound call fails with every
#: argument shape; the two result arrays only work as in/out arrays of objects.
_CHECK_TYPES = (
    (VT_I4, IN),
    (VT_ARRAY | VT_DISPATCH, IN),
    (VT_BYREF | VT_I4, OUT),
    *((VT_VARIANT, IN),) * 6,
    (VT_BYREF | VT_VARIANT, OUT),
    (VT_BYREF | VT_ARRAY | VT_DISPATCH, IN_OUT),
    (VT_BYREF | VT_ARRAY | VT_DISPATCH, IN_OUT),
)
#: InterferenceComparisonConstants.
_SET1_VS_ALL_OTHER = 2
_SET1_VS_ITSELF = 4
#: InterferenceReportConstants: seInterferenceReportPartNames | ...InterferenceVolume.
_REPORT_NAMES_AND_VOLUMES = 1 | 8
#: InterferenceStatusConstants.
_STATUS_NAMES = {
    1: "no interference",
    2: "confirmed interference",
    3: "probable interference",
    4: "confirmed and probable interference",
    5: "incomplete analysis",
}

_REPORT_ENTRY = re.compile(r"^\s*\d+ of \d+\s*$")
_REPORT_VOLUME = re.compile(r"(\d+(?:\.\d+)?)\s*mm\^3")


def _late_bound(item: Any) -> Any:
    """A raw dispatch object as a proxy whose members can be read."""
    with contextlib.suppress(Exception):
        from win32com.client import dynamic

        return dynamic.Dispatch(item)
    return item


def _clash_name(item: Any) -> str:
    """The name of one side of a clash.

    Solid Edge hands the two sides back as raw dispatch objects. Most are
    occurrences; a part inside a subassembly comes as a Reference, whose
    ``Object`` is the occurrence.
    """
    obj = _late_bound(item)
    name = com_get(obj, "Name") or com_get(com_get(obj, "Object"), "Name")
    return str(name) if name else "unknown"


def clash_volumes(report: str) -> list[tuple[frozenset[str], float]]:
    """Read (the two part names, the clash volume in mm3) per clash from a report.

    Each clash is a block: "3 of 17", the two part names, "Interference Volume
    352.326 mm^3". A report in other words or units gives an empty list.
    """
    found: list[tuple[frozenset[str], float]] = []
    names: list[str] | None = None
    for raw in report.splitlines():
        line = raw.strip()
        if _REPORT_ENTRY.match(line):
            names = []
        elif names is not None and line:
            volume = _REPORT_VOLUME.search(line)
            if volume:
                if len(names) == 2:
                    found.append((frozenset(names), float(volume.group(1))))
                names = None
            elif not line.startswith("Located at"):
                names.append(line)
    return found


def _add_volumes(clashes: list[dict[str, Any]], report: str) -> None:
    """Give each clash its ``volume_mm3`` when the report names the same two parts."""
    volumes = clash_volumes(report)
    for clash in clashes:
        pair = frozenset((clash["component_a"], clash["component_b"]))
        for at, (names, volume) in enumerate(volumes):
            if names == pair:
                clash["volume_mm3"] = volume
                del volumes[at]
                break


def _matrix(item: Any) -> list[float] | None:
    """Where an occurrence sits in the top assembly, or None when it does not say."""
    with contextlib.suppress(Exception):
        return [float(v) for v in item.GetMatrix([0.0] * 16)]
    return None


def _add_paths(doc: Any, clashes: list[dict[str, Any]], sides: list[tuple[Any, Any]]) -> bool:
    """Give each clash ``path_a`` and ``path_b``, the places select_set takes.

    A clash side says its name, not its place. Names are unique within one
    level, so a top-level part is found by name. A part inside a subassembly
    (a Reference) is looked up by name in the whole tree; when a subassembly is
    used more than once, the copy with the same matrix is the one. A place that
    stays unclear is None. Returns False when the walk ran out of time.
    """
    deadline = time.monotonic() + PLACES_SECONDS
    top: dict[str, list[int]] = {}
    nested: dict[str, list[tuple[list[int], Any]]] = {}
    complete = True

    def walk(collection: Any, above: list[int]) -> None:
        nonlocal complete
        for at in range(com_get(collection, "Count", 0) or 0):
            if time.monotonic() > deadline:
                complete = False
                return
            with contextlib.suppress(Exception):
                item = collection.Item(at + 1)
                name, path = str(item.Name), [*above, at]
                if above:
                    nested.setdefault(name, []).append((path, item))
                else:
                    top[name] = path
                if inside and not _PART_NAME.search(name):
                    walk(item.SubOccurrences, path)

    objects = [(_late_bound(a), _late_bound(b)) for a, b in sides]
    # Only a part inside a subassembly needs the walk below the top level.
    inside = any(com_get(obj, "Name") is None for pair in objects for obj in pair)
    walk(doc.Occurrences, [])
    for clash, pair in zip(clashes, objects, strict=True):
        for side, obj in zip(("a", "b"), pair, strict=True):
            name = clash[f"component_{side}"]
            if com_get(obj, "Name") is not None:
                path = top.get(name)
            else:
                found = nested.get(name, [])
                if len(found) > 1:
                    place = _matrix(obj)
                    found = [
                        (at, item)
                        for at, item in found
                        if place
                        and (other := _matrix(item))
                        and all(
                            math.isclose(x, y, abs_tol=1e-6)
                            for x, y in zip(place, other, strict=True)
                        )
                    ]
                # A walk that was cut off may have missed another copy.
                path = found[0][0] if len(found) == 1 and complete else None
            clash[f"path_{side}"] = path
    return complete


class QueryMixin:
    """Mixin providing assembly query/interrogation methods."""

    @staticmethod
    def _transform_degrees(transform: Any) -> tuple[list[float], list[float]]:
        """Split an Occurrence.GetTransform() result into position + degrees.

        GetTransform reports its angles in radians, but meters and degrees are
        the unit at this server's boundary: a caller who read ``rotation`` back
        and passed it to set_component_orientation was rotating by 1/57th of
        what they read.
        """
        position = [transform[0], transform[1], transform[2]]
        rotation = [
            math.degrees(transform[3]),
            math.degrees(transform[4]),
            math.degrees(transform[5]),
        ]
        return position, rotation

    def list_components(self) -> dict[str, Any]:
        """
        List all components in the active assembly.

        Uses Occurrence.GetTransform() for position/rotation and
        OccurrenceFileName for file path. Positions are meters and
        rotations degrees, matching what the setters take.

        Returns:
            Dict with list of components and their properties
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            components = []

            for i in range(1, occurrences.Count + 1):
                occurrence = occurrences.Item(i)
                comp = {
                    "index": i - 1,
                    "name": com_get(occurrence, "Name", f"Component {i}"),
                }

                # Get file path
                try:
                    comp["file_path"] = occurrence.OccurrenceFileName
                except Exception:
                    comp["file_path"] = "Unknown"

                # Get transform (originX, originY, originZ, angleX, angleY, angleZ)
                try:
                    transform = occurrence.GetTransform()
                    comp["position"], comp["rotation_degrees"] = self._transform_degrees(transform)
                except Exception:
                    comp["position"] = [0.0, 0.0, 0.0]
                    comp["rotation_degrees"] = [0.0, 0.0, 0.0]

                # Visibility/suppression
                try:
                    comp["visible"] = occurrence.Visible
                except Exception:
                    comp["visible"] = True

                components.append(comp)

            return {"components": components, "count": len(components)}
        except Exception as e:
            return error_result(e)

    def get_component_info(self, component_index: int) -> dict[str, Any]:
        """
        Get detailed information about a specific component.

        Uses GetTransform for position/rotation and GetMatrix for the full 4x4
        matrix. Rotations are degrees, matching what the setters take.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with component details
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            info = {
                "index": component_index,
                "name": com_get(occurrence, "Name", "Unknown"),
            }

            # File path
            try:
                info["file_path"] = occurrence.OccurrenceFileName
            except Exception:
                info["file_path"] = "Unknown"

            # Transform (position + rotation)
            try:
                transform = occurrence.GetTransform()
                info["position"], info["rotation_degrees"] = self._transform_degrees(transform)
            except Exception:
                pass

            # Full 4x4 matrix
            with contextlib.suppress(Exception):
                info["matrix"] = self._get_occurrence_matrix(occurrence)

            # Visibility
            with contextlib.suppress(Exception):
                info["visible"] = occurrence.Visible

            # Occurrence document info
            try:
                occ_doc = occurrence.OccurrenceDocument
                info["document_name"] = occ_doc.Name
            except Exception:
                pass

            return info
        except Exception as e:
            return error_result(e)

    def get_component_transform(self, component_index: int) -> dict[str, Any]:
        """
        Get the full transformation matrix of a component.

        Returns the 4x4 homogeneous transformation matrix and decomposed
        origin (meters) + rotation (degrees).

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with matrix, origin, and rotation
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            result = {
                "component_index": component_index,
                "name": occurrence.Name,
            }

            # Try GetTransform (origin + angles)
            try:
                transform = occurrence.GetTransform()
                result["origin"], result["rotation_degrees"] = self._transform_degrees(transform)
            except Exception:
                pass

            # Try GetMatrix (full 4x4)
            with contextlib.suppress(Exception):
                result["matrix"] = self._get_occurrence_matrix(occurrence)

            return result
        except Exception as e:
            return error_result(e)

    def get_occurrence_bounding_box(self, component_index: int) -> dict[str, Any]:
        """
        Get the bounding box of a specific component (occurrence) in the assembly.

        Uses Occurrence.GetRangeBox() which returns min/max 3D points.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with min/max coordinates
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            # GetRangeBox(MinRangePoint, MaxRangePoint), both [in,out]
            # SAFEARRAY(VT_R8). pywin32 fills a copy and hands the points back
            # in the return value; the buffers we pass are never written to.
            # Reading them back gave every component a zero-sized box.
            min_point, max_point = occurrence.GetRangeBox([0.0] * 3, [0.0] * 3)

            return {
                "component_index": component_index,
                "min": [min_point[0], min_point[1], min_point[2]],
                "max": [max_point[0], max_point[1], max_point[2]],
                "size": [
                    max_point[0] - min_point[0],
                    max_point[1] - min_point[1],
                    max_point[2] - min_point[2],
                ],
            }
        except Exception as e:
            return error_result(e)

    def is_subassembly(self, component_index: int) -> dict[str, Any]:
        """
        Check if a component is a subassembly (vs a part).

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with is_subassembly boolean
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            result = {"component_index": component_index}

            try:
                result["is_subassembly"] = occurrence.Subassembly
            except Exception:
                # Fallback: check if it has SubOccurrences
                try:
                    sub_occs = occurrence.SubOccurrences
                    result["is_subassembly"] = com_get(sub_occs, "Count", 0) > 0
                except Exception:
                    result["is_subassembly"] = False

            with contextlib.suppress(Exception):
                result["name"] = occurrence.Name

            return result
        except Exception as e:
            return error_result(e)

    def get_component_display_name(self, component_index: int) -> dict[str, Any]:
        """
        Get the display name of a component.

        The display name is the user-visible label in the assembly tree,
        which may differ from the internal Name or OccurrenceFileName.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with display_name and other name info
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            result: dict[str, Any] = {"component_index": component_index}

            # Occurrence has no DisplayName. Name already reads as
            # "part.par:1", which is the display name Solid Edge shows.
            with contextlib.suppress(Exception):
                result["display_name"] = occurrence.Name

            with contextlib.suppress(Exception):
                result["name"] = occurrence.Name

            with contextlib.suppress(Exception):
                result["file_name"] = occurrence.OccurrenceFileName

            return result
        except Exception as e:
            return error_result(e)

    def get_occurrence_document(self, component_index: int) -> dict[str, Any]:
        """
        Get document info for a component's source file.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with document name, path, and type
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            result: dict[str, Any] = {"component_index": component_index}

            try:
                occ_doc = occurrence.OccurrenceDocument
                with contextlib.suppress(Exception):
                    result["document_name"] = occ_doc.Name
                with contextlib.suppress(Exception):
                    result["full_name"] = occ_doc.FullName
                with contextlib.suppress(Exception):
                    result.update(describe_document_type(occ_doc.Type))
                with contextlib.suppress(Exception):
                    result["read_only"] = occ_doc.ReadOnly
            except Exception:
                result["error_note"] = "Could not access OccurrenceDocument"

            with contextlib.suppress(Exception):
                result["file_name"] = occurrence.OccurrenceFileName

            return result
        except Exception as e:
            return error_result(e)

    def get_sub_occurrences(self, component_index: int) -> dict[str, Any]:
        """
        Get sub-occurrences (children) of a component.

        For subassemblies, this returns the list of nested components.
        For parts, this returns an empty list.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with list of sub-occurrence names and count
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            if component_index < 0 or component_index >= occurrences.Count:
                return {
                    "error": f"Invalid component index: "
                    f"{component_index}. "
                    f"Count: {occurrences.Count}"
                }

            occurrence = occurrences.Item(component_index + 1)

            children = []
            try:
                sub_occs = occurrence.SubOccurrences
                if sub_occs and com_get(sub_occs, "Count", 0):
                    for j in range(1, sub_occs.Count + 1):
                        try:
                            child = sub_occs.Item(j)
                            child_info: dict[str, Any] = {"index": j - 1}
                            try:
                                child_info["name"] = child.Name
                            except Exception:
                                child_info["name"] = f"SubOcc_{j}"
                            # A SubOccurrence names its file
                            # SubOccurrenceFileName; OccurrenceFileName is on
                            # Occurrence, so this key was always missing.
                            with contextlib.suppress(Exception):
                                child_info["file"] = child.SubOccurrenceFileName
                            children.append(child_info)
                        except Exception:
                            children.append({"index": j - 1, "name": f"SubOcc_{j}"})
            except Exception:
                pass

            return {
                "component_index": component_index,
                "sub_occurrences": children,
                "count": len(children),
            }
        except Exception as e:
            return error_result(e)

    def get_structured_bom(self) -> dict[str, Any]:
        """
        Get a hierarchical Bill of Materials with subassembly structure.

        Unlike get_bom() which returns a flat list, this preserves the
        parent-child hierarchy of subassemblies.

        Returns:
            Dict with structured BOM tree
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            def build_bom_item(occ: Any, depth: int = 0) -> dict[str, Any]:
                item = {}
                try:
                    item["name"] = occ.Name
                except Exception:
                    item["name"] = "Unknown"

                try:
                    item["file"] = occ.OccurrenceFileName
                except Exception:
                    item["file"] = "Unknown"

                with contextlib.suppress(Exception):
                    item["visible"] = occ.Visible

                try:
                    item["suppressed"] = occ.IsSuppressed
                except Exception:
                    item["suppressed"] = False

                # Check for sub-occurrences (subassembly)
                children = []
                try:
                    sub_occs = occ.SubOccurrences
                    if sub_occs and com_get(sub_occs, "Count", 0) > 0:
                        item["type"] = "assembly"
                        for j in range(1, sub_occs.Count + 1):
                            try:
                                children.append(build_bom_item(sub_occs.Item(j), depth + 1))
                            except Exception:
                                children.append({"name": f"SubItem_{j}", "error": "unreadable"})
                    else:
                        item["type"] = "part"
                except Exception:
                    item["type"] = "part"

                if children:
                    item["children"] = children
                    item["child_count"] = len(children)

                return item

            bom = []
            for i in range(1, occurrences.Count + 1):
                try:
                    bom.append(build_bom_item(occurrences.Item(i)))
                except Exception:
                    bom.append({"name": f"Component_{i}", "error": "unreadable"})

            return {
                "bom": bom,
                "top_level_count": len(bom),
                "document": com_get(doc, "Name", "Unknown"),
            }
        except Exception as e:
            return error_result(e)

    def get_occurrence_bodies(self, component_index: int) -> dict[str, Any]:
        """
        Get body information from a specific component occurrence.

        Reads occurrence.Bodies property to enumerate solid bodies.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with body count and body info
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            # Occurrence.Bodies does not exist, so this listed nothing for
            # every component. Body is a single get-only property, and
            # GetSimplifiedBodies reports the rest.
            bodies_info = []
            candidates = []
            single = com_get(occurrence, "Body")
            if single is not None:
                candidates.append(single)
            with contextlib.suppress(Exception):
                count, simplified = occurrence.GetSimplifiedBodies()
                if simplified:
                    candidates.extend(list(simplified)[: int(count)])

            for index, body in enumerate(candidates):
                body_info: dict[str, Any] = {"index": index}
                with contextlib.suppress(Exception):
                    body_info["name"] = body.Name
                with contextlib.suppress(Exception):
                    body_info["volume"] = body.Volume
                with contextlib.suppress(Exception):
                    body_info["is_solid"] = bool(body.IsSolid)
                bodies_info.append(body_info)

            return {
                "component_index": component_index,
                "body_count": len(bodies_info),
                "bodies": bodies_info,
            }
        except Exception as e:
            return error_result(e)

    def get_occurrence_style(self, component_index: int) -> dict[str, Any]:
        """
        Get the style (appearance) of a component occurrence.

        Reads occurrence.Style property.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with style info
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            result: dict[str, Any] = {"component_index": component_index}

            try:
                style = occurrence.Style
                result["style"] = str(style) if style is not None else None
            except Exception:
                result["style"] = None
                result["style_note"] = "Style property not available on this occurrence"

            return result
        except Exception as e:
            return error_result(e)

    def get_face_style(self, component_index: int) -> dict[str, Any]:
        """
        Get the face style of a component occurrence.

        Reads occurrence.GetFaceStyle2() for face style information.

        Args:
            component_index: 0-based index of the component

        Returns:
            Dict with face style info
        """
        try:
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            result: dict[str, Any] = {"component_index": component_index}

            try:
                # GetFaceStyle2(vbHonourPrefs as VT_BOOL)
                face_style = occurrence.GetFaceStyle2(True)
                result["face_style"] = str(face_style) if face_style is not None else None
            except Exception:
                result["face_style"] = None
                result["face_style_note"] = "GetFaceStyle2 not available on this occurrence"

            return result
        except Exception as e:
            return error_result(e)

    def get_occurrence(self, internal_id: int) -> dict[str, Any]:
        """
        Get an occurrence by its internal ID.

        Uses Occurrences.GetOccurrence(ID) to retrieve a specific occurrence
        by its internal ID (not by index). This is useful when you know the
        internal identifier assigned by Solid Edge.

        Args:
            internal_id: Internal ID of the occurrence (integer)

        Returns:
            Dict with occurrence info (name, file path, transform, etc.)
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            occurrence = occurrences.GetOccurrence(internal_id)

            if occurrence is None:
                return {"error": f"No occurrence found with ID: {internal_id}"}

            info: dict[str, Any] = {"internal_id": internal_id}

            # Name
            try:
                info["name"] = occurrence.Name
            except Exception:
                info["name"] = "Unknown"

            # File path
            try:
                info["file_path"] = occurrence.OccurrenceFileName
            except Exception:
                info["file_path"] = "Unknown"

            # Transform (position + rotation)
            try:
                transform = occurrence.GetTransform()
                info["position"], info["rotation_degrees"] = self._transform_degrees(transform)
            except Exception:
                pass

            # Full 4x4 matrix
            with contextlib.suppress(Exception):
                info["matrix"] = self._get_occurrence_matrix(occurrence)

            # Visibility
            with contextlib.suppress(Exception):
                info["visible"] = occurrence.Visible

            # Occurrence document info
            try:
                occ_doc = occurrence.OccurrenceDocument
                info["document_name"] = occ_doc.Name
            except Exception:
                pass

            return info
        except Exception as e:
            return error_result(e)

    def check_interference(self, component_index: int | None = None) -> dict[str, Any]:
        """
        Run interference check on the active assembly.

        If component_index is provided, checks that component against all others.
        If not provided, checks all components against each other.

        Args:
            component_index: Optional 0-based index of a specific component to check

        Returns:
            Dict with interference status and details
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences

            if occurrences.Count < 2:
                return {
                    "status": "no_interference",
                    "message": "Need at least 2 components for interference check",
                }

            if component_index is not None and (
                component_index < 0 or component_index >= occurrences.Count
            ):
                return {"error": f"Invalid component index: {component_index}"}

            if component_index is None:
                set1 = [occurrences.Item(i) for i in range(1, occurrences.Count + 1)]
                method = _SET1_VS_ITSELF
            else:
                set1 = [occurrences.Item(component_index + 1)]
                method = _SET1_VS_ALL_OTHER

            # The fillers for the optional arguments must be 0: None gives a type
            # mismatch and Missing fails once NumInterferences is in the call.
            status, count, first, other = invoke_method(
                doc,
                "CheckInterference",
                _CHECK_TYPES,
                len(set1),
                set1,
                0,
                method,
                0,
                0,
                False,
                0,
                0,
                0,
                [],
                [],
            )
            sides = list(zip(first or (), other or (), strict=False))
            clashes: list[dict[str, Any]] = [
                {"component_a": _clash_name(a), "component_b": _clash_name(b)} for a, b in sides
            ]
            places_complete = True
            if clashes:
                _add_volumes(clashes, self._clash_report(doc, set1, method))
                places_complete = _add_paths(doc, clashes, sides)
            return {
                "status": "no_interference" if int(count) == 0 else "interference",
                "analysis": _STATUS_NAMES.get(int(status), f"unknown ({status})"),
                "count": int(count),
                "clashes": clashes,
                "component_checked": component_index,
                **({} if places_complete else {"places_complete": False}),
            }

        except Exception as e:
            return error_result(e)

    @staticmethod
    def _clash_report(doc: Any, set1: list[Any], method: int) -> str:
        """The text of Solid Edge's own clash report (part names and volumes), or ""."""
        folder = tempfile.mkdtemp(prefix="solidedge-mcp-")
        # A new folder, so the file cannot exist: Solid Edge asks before it overwrites.
        path = os.path.join(folder, "clashes.txt")
        try:
            invoke_method(
                doc,
                "CheckInterference",
                _CHECK_TYPES[:10],
                len(set1),
                set1,
                0,
                method,
                0,
                0,
                False,
                path,
                _REPORT_NAMES_AND_VOLUMES,
                0,
            )
            with open(path, encoding="utf-8-sig", errors="replace") as report:
                return report.read()
        except Exception as e:
            _logger.info(f"No clash report, so no clash volumes: {e}")
            return ""
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def get_bom(self) -> dict[str, Any]:
        """
        Get Bill of Materials from the active assembly.

        Recursively traverses all occurrences, deduplicates by file path,
        and returns a flat BOM with quantities.

        Returns:
            Dict with BOM items (file, name, quantity)
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            occurrences = doc.Occurrences
            bom_counts: dict[str, dict[str, Any]] = {}

            for i in range(1, occurrences.Count + 1):
                occurrence = occurrences.Item(i)

                # Skip items excluded from BOM
                try:
                    if not com_get(occurrence, "IncludeInBom", True):
                        continue
                except Exception:
                    pass

                # Skip pattern items (counted as part of pattern source)
                try:
                    if com_get(occurrence, "IsPatternItem", False):
                        continue
                except Exception:
                    pass

                # Get file path as key
                try:
                    file_path = occurrence.OccurrenceFileName
                except Exception:
                    file_path = f"Unknown_{i}"

                name = com_get(occurrence, "Name", os.path.basename(file_path))

                if file_path in bom_counts:
                    bom_counts[file_path]["quantity"] += 1
                else:
                    bom_counts[file_path] = {"name": name, "file_path": file_path, "quantity": 1}

            bom_items = list(bom_counts.values())

            return {
                "total_occurrences": occurrences.Count,
                "unique_parts": len(bom_items),
                "bom": bom_items,
            }
        except Exception as e:
            return error_result(e)

    def get_assembly_relations(self) -> dict[str, Any]:
        """
        Get all assembly relations (constraints) in the active assembly.

        Iterates the Relations3d collection to report constraint types,
        status, and connected occurrences.

        Returns:
            Dict with list of relations and their properties
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            relations = doc.Relations3d
            relation_list = []

            # Relation type constants
            type_names = {
                0: "Ground",
                1: "Axial",
                2: "Planar",
                3: "Connect",
                4: "Angle",
                5: "Tangent",
                6: "Cam",
                7: "Gear",
                8: "ParallelAxis",
                9: "Center",
            }

            for i in range(1, relations.Count + 1):
                try:
                    rel = relations.Item(i)
                    rel_info: dict[str, Any] = {"index": i - 1}

                    try:
                        rel_info["type"] = rel.Type
                        rel_info["type_name"] = type_names.get(rel.Type, f"Unknown({rel.Type})")
                    except Exception:
                        pass

                    with contextlib.suppress(Exception):
                        rel_info["status"] = rel.Status

                    with contextlib.suppress(Exception):
                        rel_info["suppressed"] = rel.Suppressed

                    with contextlib.suppress(Exception):
                        rel_info["name"] = rel.Name

                    relation_list.append(rel_info)
                except Exception:
                    relation_list.append({"index": i - 1})

            return {"relations": relation_list, "count": len(relation_list)}
        except Exception as e:
            return error_result(e)

    def get_document_tree(self) -> dict[str, Any]:
        """
        Get the hierarchical document tree of the active assembly.

        Walks occurrences and sub-occurrences, top level first. Big assemblies
        have thousands of occurrences and every COM read is slow, so the walk
        stops after TREE_SECONDS: an occurrence it did not finish carries
        ``more``, the number of direct children it did not read, and the reply
        carries ``complete: false``. Top-level nodes keep their file, visible
        and suppressed flags. The top two levels carry their range box
        (``min``/``max``, assembly coordinates). Other nodes carry only their
        name, which ends in the file name and ":n". Parts (.par/.psm) are not
        asked for children.

        Returns:
            Dict with nested tree of components
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            deadline = time.monotonic() + TREE_SECONDS
            state = {"complete": True, "nodes": 0}

            def read_children(collection: Any, depth: int) -> tuple[list[dict[str, Any]], int]:
                """Read a collection's items; returns (nodes, how many were left unread)."""
                count = com_get(collection, "Count", 0) or 0
                nodes: list[dict[str, Any]] = []
                for j in range(1, count + 1):
                    if time.monotonic() > deadline:
                        state["complete"] = False
                        return nodes, count - len(nodes)
                    try:
                        nodes.append(traverse(collection.Item(j), depth))
                    except Exception:
                        nodes.append({"name": f"Occurrence_{j}", "error": "could not read"})
                return nodes, 0

            def traverse(occ: Any, depth: int) -> dict[str, Any]:
                state["nodes"] += 1
                node: dict[str, Any] = {"name": com_get(occ, "Name", "Unknown")}
                if depth == 0:
                    node["file"] = com_get(occ, "OccurrenceFileName", "Unknown")
                    with contextlib.suppress(Exception):
                        node["visible"] = occ.Visible
                    node["suppressed"] = com_get(occ, "IsSuppressed", False)
                if depth <= BOX_DEPTH:
                    with contextlib.suppress(Exception):
                        low, high = occ.GetRangeBox([0.0] * 3, [0.0] * 3)
                        node["min"] = [low[0], low[1], low[2]]
                        node["max"] = [high[0], high[1], high[2]]
                if _PART_NAME.search(str(node["name"])):
                    return node
                with contextlib.suppress(Exception):
                    children, more = read_children(occ.SubOccurrences, depth + 1)
                    if children:
                        node["children"] = children
                    if more:
                        node["more"] = more
                return node

            tree, more = read_children(doc.Occurrences, 0)
            result: dict[str, Any] = {
                "tree": tree,
                "top_level_count": len(tree) + more,
                "nodes_read": state["nodes"],
                "complete": state["complete"],
                "document": com_get(doc, "Name", "Unknown"),
            }
            if more:
                result["more"] = more
            return result
        except Exception as e:
            return error_result(e)

    def get_occurrence_count(self) -> dict[str, Any]:
        """
        Get the count of top-level occurrences in the assembly.

        Returns:
            Dict with occurrence count
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            return {"count": doc.Occurrences.Count}
        except Exception as e:
            return error_result(e)
