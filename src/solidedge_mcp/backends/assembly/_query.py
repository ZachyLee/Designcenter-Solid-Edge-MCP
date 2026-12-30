"""Query operations for assembly components."""

import contextlib
import math
import os
import re
import shutil
import tempfile
import time
from typing import Any

from solidedge_mcp.backends import arrange, find_parts, joints
from solidedge_mcp.backends.errors import error_result

from ..comutil import body_size, describe_document_type, document_name
from ..comutil import late_bound as _late_bound
from ..constants import RELATION_TYPE_NAMES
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
from ..query._base import r8_array
from ..query._brep import BRepMixin
from ._base import com_get, placed_document

_logger = get_logger(__name__)

#: How long get_document_tree may walk before it stops and reports what it
#: left out. A 1,200-part assembly took more than two minutes to walk whole.
TREE_SECONDS = 60.0

#: Said with every clash check: "no new clash" was told as "it still fits" with 1.35 mm left.
_OVERLAPS_ONLY = (
    "This finds overlaps only, not how close parts are. Before you say that a part still fits "
    "after you moved a flat face of it, measure the room left: measure, type gap, with path_a "
    "and face_id_a of that face and no path_b. Tell the user the number."
)
_TURNED = (
    "This part is turned in the assembly, so size is a box around the turned part and larger "
    "than the part. own_size, when given, is the part itself, along its own axes."
)
#: check_interference checks every pair only up to this many placed parts. On
#: Solid Edge 2026 94 parts took 3 s; with 5,598 parts Solid Edge was still busy,
#: and answered nothing else, after several minutes.
MAX_PARTS_EVERY_PAIR = 1000
#: In an assembly above that size, one component is checked only up to this many parts in it. On
#: the machine with 5,598 parts one part took 11 s, a subassembly of 182 parts 189 s, and one of
#: 261 parts was not done after 240 s.
MAX_PARTS_OF_ONE = 200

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
_SET1_VS_SET2 = 1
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


def _parts_up_to(collection: Any, limit: int) -> int:
    """How many parts are placed, at every level; stops counting at ``limit``."""
    found = 0
    for at in range(collection.Count):
        if found >= limit:
            break
        found += _parts_in(collection.Item(at + 1), limit - found)
    return found


def _parts_in(item: Any, limit: int) -> int:
    """The same for one placed component: 1 for a part."""
    inside = None if _PART_NAME.search(str(item.Name)) else com_get(item, "SubOccurrences")
    return _parts_up_to(inside, limit) if inside is not None else 1


def _add_paths(doc: Any, clashes: list[dict[str, Any]], sides: list[tuple[Any, Any]]) -> None:
    """Give each clash ``path_a`` and ``path_b``, the places select_set takes.

    A top-level part says its name, which is unique on its level. A part inside
    a subassembly comes as a Reference, whose ``GetOccurrencesInPath`` gives the
    occurrences from the top level down, also when the subassembly is used more
    than once (verified on Solid Edge 2026). A place that stays unclear is None.
    """
    levels: dict[tuple[int, ...], dict[str, int]] = {}

    def step(above: tuple[int, ...], collection: Any, name: str) -> tuple[int, ...]:
        """The place of the item with this name; each level is read once."""
        if above not in levels:
            levels[above] = {
                str(collection.Item(at + 1).Name): at for at in range(collection.Count)
            }
        return (*above, levels[above][name])

    def place(item: Any) -> list[int] | None:
        with contextlib.suppress(Exception):
            obj = _late_bound(item)
            name = com_get(obj, "Name")
            if name:
                return list(step((), doc.Occurrences, str(name)))
            top, count, _, below = obj.GetOccurrencesInPath()
            chain = [_late_bound(part) for part in (top, *below)]
            if len(chain) != count + 1:
                return None
            path = step((), doc.Occurrences, str(chain[0].Name))
            for parent, child in zip(chain, chain[1:], strict=False):
                path = step(path, parent.SubOccurrences, str(child.Name))
            return list(path)
        return None

    for clash, (a, b) in zip(clashes, sides, strict=True):
        clash["path_a"], clash["path_b"] = place(a), place(b)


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

            # First, because a client can cut a long reply: a part one level down was then
            # reported as "not in the assembly" (26 Dec 2026).
            return {
                **self._inside(doc),
                "components": components,
                "count": len(components),
                **arrange.suppressed_names(doc),
            }
        except Exception as e:
            return error_result(e)

    @staticmethod
    def _inside(doc: Any) -> dict[str, Any]:
        """What the list leaves out. The list itself never fails over it."""
        try:
            return find_parts.inside(doc)
        except Exception:
            return {"note": "Top level only: property find looks at every level."}

    def find_component(self, name: str) -> dict[str, Any]:
        """Find parts and subassemblies by name at every level of the active assembly.

        Args:
            name: The name, or some words of it. A file matches when it has them all.

        Returns:
            Dict with ``matches`` (file, how often it is placed and the paths), or ``closest``
        """
        try:
            doc = self.doc_manager.get_active_document()
            return self._require_assembly(doc) or find_parts.find(doc, name)
        except Exception as e:
            return error_result(e)

    def count_copies(self) -> dict[str, Any]:
        """Which parts are placed most often, at every level of the active assembly.

        Returns:
            Dict with ``parts`` (file, how often it is placed), most first
        """
        try:
            doc = self.doc_manager.get_active_document()
            return self._require_assembly(doc) or find_parts.copies(doc)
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

    def get_occurrence_bounding_box(
        self, component_index: int, path: list[int] | None = None
    ) -> dict[str, Any]:
        """
        Get the bounding box of a specific component (occurrence) in the assembly.

        Uses Occurrence.GetRangeBox() which returns min/max 3D points.

        Args:
            component_index: 0-based index of the component
            path: 0-based indexes down the tree, for a part inside a
                subassembly; replaces component_index when given. A
                SubOccurrence answers GetRangeBox in the top assembly's frame.

        Returns:
            Dict with min/max coordinates
        """
        try:
            doc = self.doc_manager.get_active_document()

            err = self._require_assembly(doc)
            if err:
                return err

            steps = list(path) if path else [component_index]
            collection = doc.Occurrences
            occurrence: Any = None  # steps is never empty
            for depth, step in enumerate(steps):
                if step < 0 or step >= collection.Count:
                    if path:
                        return {
                            "error": f"Invalid path {steps}: "
                            f"level {depth} has {collection.Count} item(s)"
                        }
                    return {
                        "error": f"Invalid component index: "
                        f"{component_index}. "
                        f"Count: {collection.Count}"
                    }
                occurrence = collection.Item(step + 1)
                if depth < len(steps) - 1:
                    collection = occurrence.SubOccurrences

            # GetRangeBox(MinRangePoint, MaxRangePoint), both [in,out]
            # SAFEARRAY(VT_R8). pywin32 fills a copy and hands the points back
            # in the return value; the buffers we pass are never written to.
            # Reading them back gave every component a zero-sized box.
            min_point, max_point = occurrence.GetRangeBox([0.0] * 3, [0.0] * 3)

            reply: dict[str, Any] = {
                **({"path": steps} if path else {"component_index": component_index}),
                "min": [min_point[0], min_point[1], min_point[2]],
                "max": [max_point[0], max_point[1], max_point[2]],
                "size": [
                    max_point[0] - min_point[0],
                    max_point[1] - min_point[1],
                    max_point[2] - min_point[2],
                ],
            }
            turn: list[float] = []
            with contextlib.suppress(Exception):
                turn = list(occurrence.GetMatrix([0.0] * 16))[:11]
            if any(1e-4 < abs(value) < 0.9999 for value in turn):
                reply["note"] = _TURNED
                inside = "SubOccurrenceDocument" if len(steps) > 1 else "OccurrenceDocument"
                own = body_size(com_get(occurrence, inside))
                if own:
                    reply["own_size"] = own
            return reply
        except Exception as e:
            return error_result(e)

    def get_placed_face(self, path: list[int], face_id: int) -> dict[str, Any]:
        """What one face of a placed part is, in the part's own coordinates.

        For a cylinder also a point on its axis, the axis and the radius. The
        face is looked up on the part's first solid, as the face tools do.
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            part = placed_document(doc, path)
            if com_get(com_get(part, "Models"), "Count", 0) == 0:
                return {"error": "The part has no solid in it."}
            face = part.Models.Item(1).Body.GetFaceByFaceID(face_id)
            if face is None:
                return {"error": f"The part has no face with id {face_id}."}
            found: dict[str, Any] = {
                "path": path,
                "face_id": face_id,
                "geometry": BRepMixin._geometry_form_name(face),
            }
            if found["geometry"] == "cylinder":
                base, axis, radius = face.Geometry.GetCylinderData(r8_array(3), r8_array(3))
                found.update(base_point=list(base), axis=list(axis), radius=radius)
            return found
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
                **arrange.suppressed_names(doc),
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

    def bolted_joints(self, path: list[int] | None = None) -> dict[str, Any]:
        """How the screws sit in their holes: all of them, or those at or under ``path``."""
        try:
            doc = self.doc_manager.get_active_document()
            return self._require_assembly(doc) or joints.bolted_joints(doc, path)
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
                most = MAX_PARTS_EVERY_PAIR
                if _parts_up_to(occurrences, most + 1) > most:
                    return {
                        "error": f"More than {most} parts: checking every pair would block "
                        "Solid Edge for many minutes. Give component_index to check one part."
                    }
                set1 = [occurrences.Item(i) for i in range(1, occurrences.Count + 1)]
                set2: list[Any] = []
                method = _SET1_VS_ITSELF
                checked = f"every pair of parts in {document_name(doc)}"
            else:
                # The others by name. "Set 1 against all other" (2) gave a status outside Solid
                # Edge's own list on a machine with 5,598 parts, where this found the contact.
                parts = [occurrences.Item(i) for i in range(1, occurrences.Count + 1)]
                set1 = [parts.pop(component_index)]
                if (
                    _parts_in(set1[0], MAX_PARTS_OF_ONE + 1) > MAX_PARTS_OF_ONE
                    and _parts_up_to(occurrences, MAX_PARTS_EVERY_PAIR + 1) > MAX_PARTS_EVERY_PAIR
                ):
                    return {
                        "error": f"Not checked: this subassembly holds more than {MAX_PARTS_OF_ONE}"
                        f" parts and the assembly more than {MAX_PARTS_EVERY_PAIR}, so this would "
                        "block Solid Edge for many minutes. Check a part or a smaller subassembly "
                        "instead, or open this subassembly and check its parts there."
                    }
                set2 = parts
                method = _SET1_VS_SET2
                # "count 0" of one subassembly was told as the count of a machine with 17.
                checked = (
                    f"only {_clash_name(set1[0])} against the other parts of {document_name(doc)}. "
                    "Not counted: clashes inside it and clashes between the others, so this is "
                    "not the number for the whole assembly"
                )

            # Without this a second check misses a part moved inside a subassembly since the first
            # (17 clashes told, 18 there: Solid Edge 2026, 29 Dec 2026).
            doc.UpdateAll()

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
                len(set2),
                set2 or 0,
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
            if clashes:
                _add_volumes(clashes, self._clash_report(doc, set1, method, set2))
                _add_paths(doc, clashes, sides)
            if int(status) not in _STATUS_NAMES and int(count) == 0:
                # Seen on a 5,598-part assembly: a status outside Solid Edge's own list.
                return {
                    "error": f"Solid Edge gave no valid result (status {status}), so this does "
                    "not show that there are no clashes."
                }
            return {
                "status": "no_interference" if int(count) == 0 else "interference",
                "analysis": _STATUS_NAMES.get(int(status), f"unknown ({status})"),
                "count": int(count),
                "checked": checked,
                "note": _OVERLAPS_ONLY,
                "clashes": clashes,
                "component_checked": component_index,
            }

        except Exception as e:
            return error_result(e)

    @staticmethod
    def _clash_report(doc: Any, set1: list[Any], method: int, set2: list[Any]) -> str:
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
                len(set2),
                set2 or 0,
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

            for i in range(1, relations.Count + 1):
                try:
                    rel = relations.Item(i)
                    rel_info: dict[str, Any] = {"index": i - 1}

                    try:
                        rel_info["type"] = rel.Type
                        rel_info["type_name"] = RELATION_TYPE_NAMES.get(
                            rel.Type, f"Unknown({rel.Type})"
                        )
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
        carries ``complete: false``. Top-level nodes keep their file and
        visible flag; a suppressed one is no occurrence and is named apart. The
        top two levels carry their range box (``min``/``max``, assembly
        coordinates). Other nodes carry only their name, which ends in the file
        name and ":n". Parts (.par/.psm) are not asked for children.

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
                **arrange.suppressed_names(doc),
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
