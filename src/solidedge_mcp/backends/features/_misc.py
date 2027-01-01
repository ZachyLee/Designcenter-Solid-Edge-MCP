"""Miscellaneous feature operations (mirror, patterns, face ops, body ops, simplify, etc.)."""

import contextlib
import itertools
import math
from collections.abc import Callable
from typing import Any

from solidedge_mcp.backends.errors import error_result

from .. import shape_edits, sketch_edits, sync_edits
from ..comutil import com_get, solid_models
from ..constants import (
    DirectionConstants,
    FaceQueryConstants,
    FaceRotateConstants,
    ModelingModeConstants,
    PatternOffsetTypeConstants,
    PatternTypeConstants,
)
from ..invoke import IN, IN_OUT, VT_ARRAY, VT_BOOL, VT_BYREF, VT_DISPATCH, VT_I4, invoke_method
from ..logging import get_logger
from ..validation import guard_overwrite, validate_path
from ..volume_report import active_body_box, active_body_volume, annotate_box, annotate_volume
from ..walls import plane_frame
from ._base import enumerate_features, verifies_collection_growth, verifies_geometry
from ._primitives import says_how

_logger = get_logger(__name__)


# constant.tlb > AddBodyTypeConstants. Kept local because backends/constants.py
# does not carry this enum yet.
_ADD_BODY_TYPES = {
    "Solid": 1,  # igPartType
    "Part": 1,  # igPartType
    "SheetMetal": 2,  # igSheetMetalType
    "Construction": 5,  # igConstructionPartType
}

# MirrorCopies.AddSync(NumberOfFeatures, FeatureArray, MirrorPlane, MirrorOption)
_ADD_SYNC = (
    (VT_I4, IN),
    (VT_BYREF | VT_ARRAY | VT_DISPATCH, IN_OUT),
    (VT_DISPATCH, IN),
    (VT_BYREF | VT_BOOL, IN_OUT),
)

_MAKE_IT_THERE = (
    "Make the mirrored shape itself at the mirrored place: create_primitive_cutout or "
    "create_hole for a hole or pocket, create_primitive for a block or boss."
)


def _mirrors_into_air(doc: Any, feature: Any, plane: Any) -> bool:
    """Whether this cut, mirrored, meets no material at all.

    Asked before the call: there MirrorCopies.Add throws inside Solid Edge 2026 (29 Dec 2026).
    Points spread through the cut that are empty now are looked up again at the mirrored place.
    shortcut: a cut that meets the part with less than a fiftieth of its size counts as air.
    """
    faces = feature.Faces(FaceQueryConstants.igQueryAll)
    if not faces.Count:
        return False
    ranges = [faces.Item(i).GetRange() for i in range(1, faces.Count + 1)]
    low = [min(each[0][k] for each in ranges) for k in range(3)]
    high = [max(each[1][k] for each in ranges) for k in range(3)]
    shells = [
        model.Body.Shells.Item(i)
        for _, model in solid_models(doc)
        for i in range(1, model.Body.Shells.Count + 1)
    ]

    def solid(point: list[float]) -> bool:
        return any(shell.IsPointInside(point) for shell in shells)

    steps = (0.02, 0.26, 0.5, 0.74, 0.98)
    points = [
        [low[k] + at[k] * (high[k] - low[k]) for k in range(3)]
        for at in itertools.product(steps, repeat=3)
    ]
    empty = [point for point in points if not solid(point)]
    if len(empty) * 2 < len(points):
        return False  # a boss: the mirror of one has the same type as the mirror of a cut
    root, _, _, way = plane_frame(plane)
    for point in empty:
        away = 2 * sum((point[k] - root[k]) * way[k] for k in range(3))
        if solid([point[k] - away * way[k] for k in range(3)]):
            return False
    return True


#: Drafts.Add takes a DraftSide from FeaturePropertyConstants. It is inside or
#: outside; igLeft and igRight are not sides a draft has, and passing one
#: fails with a bare E_FAIL.
_DRAFT_SIDES = {"inside": 4, "outside": 5}  # igInside, igOutside


class MiscFeaturesMixin:
    """Mixin providing mirror, pattern, face ops, body ops, and simplify methods."""

    @verifies_geometry
    # self is positional-only so @verifies_geometry's ParamSpec can bind the
    # **kwargs; every other decorated creator has a fixed signature.
    def create_pattern(self, /, pattern_type: str, **kwargs: Any) -> dict[str, Any]:
        """
        Create a pattern of features.

        Note: Feature patterns require SAFEARRAY(IDispatch) marshaling of feature
        objects which is not currently supported via COM late binding. Use assembly-level
        component patterns (pattern_component) instead.

        Args:
            pattern_type: 'Rectangular' or 'Circular'
            **kwargs: Pattern-specific parameters

        Returns:
            Dict with error explaining limitation
        """
        return {
            "error": "Feature patterns (model.Patterns) require SAFEARRAY marshaling of "
            "feature objects which is not supported via COM late binding. "
            "Use assembly-level pattern_component() for component patterns instead.",
            "pattern_type": pattern_type,
        }

    def list_features(self) -> dict[str, Any]:
        """List the features of every body in the active part, in tree order.

        Reference planes are not features and do not appear here; read
        ``solidedge://model/edgebar-features`` for the full Pathfinder tree.
        """
        try:
            doc = self.doc_manager.get_active_document()
            features = self._enumerate_features(doc)
            return {"features": features, "count": len(features)}
        except Exception as e:
            return error_result(e)

    def get_feature_info(self, feature_index: int) -> dict[str, Any]:
        """Describe one feature, indexed 0-based into list_features()."""
        try:
            doc = self.doc_manager.get_active_document()
            features = self._enumerate_features(doc)

            if feature_index < 0 or feature_index >= len(features):
                return {
                    "error": (
                        f"Invalid feature index: {feature_index}. "
                        f"The active part has {len(features)} feature(s)."
                    )
                }

            entry = features[feature_index]
            model = doc.Models.Item(entry["body_index"] + 1)
            # The entry records its 1-based position in its own body, so the
            # index no longer has to be recomputed from the flat list.
            feature = model.Features.Item(entry["position_in_body"])

            info: dict[str, Any] = dict(entry)
            # Suppress is a read/write VT_BOOL property on part features.
            suppressed = com_get(feature, "Suppress")
            if suppressed is not None:
                info["suppressed"] = bool(suppressed)
            visible = com_get(feature, "Visible")
            if visible is not None:
                info["visible"] = bool(visible)
            return info
        except Exception as e:
            return error_result(e)

    def add_body(self, body_type: str = "Solid", body_name: str = "") -> dict[str, Any]:
        """
        Add a body to the part.

        Uses Models.AddBody(igBodyType, BodyName).

        Args:
            body_type: 'Solid' (or 'Part'), 'SheetMetal', 'Construction'
            body_name: Name for the new body (defaults to 'Body')

        Returns:
            Dict with status and body info
        """
        try:
            ig_body_type = _ADD_BODY_TYPES.get(body_type)
            if ig_body_type is None:
                return {
                    "error": f"Unknown body_type: {body_type}. "
                    f"Use one of {sorted(_ADD_BODY_TYPES)}."
                }

            doc = self.doc_manager.get_active_document()
            models = doc.Models

            name = body_name or "Body"
            # Models.AddBody(igBodyType: AddBodyTypeConstants, BodyName: BSTR)
            models.AddBody(ig_body_type, name)

            return {
                "status": "created",
                "type": "body",
                "body_type": body_type,
                "body_name": name,
            }
        except Exception as e:
            return error_result(e)

    @verifies_geometry
    def thicken_surface(
        self, thickness: float, direction: str = "Both", surface_index: int = 0
    ) -> dict[str, Any]:
        """
        Thicken a surface to create a solid.

        NOT AVAILABLE via COM automation. Models.AddThickenFeature takes
        (Side, offsetDistance, NumberOfFaces, Faces) - the Faces argument is a
        SAFEARRAY of the surface faces to thicken, and this server has no way to
        select the faces of a construction/surface body. The call is never made.

        Args:
            thickness: Thickness (meters)
            direction: 'Both', 'Inside', or 'Outside'

        Returns:
            Dict with an unsupported error
        """
        sides = {
            "Both": DirectionConstants.igSymmetric,
            "Normal": DirectionConstants.igRight,
            "Reverse": DirectionConstants.igLeft,
        }
        side = sides.get(direction)
        if side is None:
            return {"error": f"Invalid direction: {direction}. Use 'Both', 'Normal' or 'Reverse'."}
        try:
            doc = self.doc_manager.get_active_document()
            constructions = doc.Constructions
            count = com_get(constructions, "Count", 0)
            if surface_index < 0 or surface_index >= count:
                return {
                    "error": (
                        f"Invalid surface index: {surface_index}. Document has {count} "
                        "construction surfaces (0-based); make one with "
                        "create_extruded_surface or create_revolved_surface first."
                    )
                }
            # The faces are the construction body's. Verified on Solid Edge 2026:
            # Models.AddThickenFeature(Side, offsetDistance, NumberOfFaces, Faces)
            # over Constructions.Item(n).Body.Faces turns an extruded surface into
            # a 12-face solid for every side; the surface's own Faces property
            # raises.
            faces = constructions.Item(surface_index + 1).Body.Faces(FaceQueryConstants.igQueryAll)
            face_list = [faces.Item(i) for i in range(1, faces.Count + 1)]
            doc.Models.AddThickenFeature(side, thickness, len(face_list), face_list)
            return {
                "status": "created",
                "type": "thicken",
                "thickness": thickness,
                "direction": direction,
                "surface_index": surface_index,
                "faces_thickened": len(face_list),
            }
        except Exception as e:
            return error_result(e)

    def auto_simplify(self) -> dict[str, Any]:
        """
        Auto-simplify the model.

        NOT AVAILABLE via COM automation. Models.AddAutoSimplify(numInputs,
        Occurrences, vbRemoveInternals, BodyName) needs an array of assembly
        occurrences, which a part document cannot supply. The call is never made.
        """
        return {
            "error": (
                "Auto-simplify is not available through this server: "
                "Models.AddAutoSimplify(numInputs, Occurrences, vbRemoveInternals, "
                "BodyName) wants an array of occurrences, and given the model's own "
                "Body it took the Solid Edge 2026 process down (RPC_S_CALL_FAILED, "
                "then the server gone). Simplify the model in the Solid Edge UI."
            ),
            "unsupported": True,
        }

    def simplify_enclosure(self) -> dict[str, Any]:
        """
        Create a simplified enclosure.

        NOT AVAILABLE via COM automation. Models.AddSimplifyEnclosure(numInputs,
        Occurrences, RefPlane, EncloseType, BodyName) needs an array of assembly
        occurrences, which this server cannot select. The call is never made.
        """
        return {
            "error": (
                "Simplify enclosure is not available through this server: "
                "Models.AddSimplifyEnclosure(numInputs, Occurrences, RefPlane, "
                "EncloseType, BodyName) requires an array of assembly "
                "occurrences that this server cannot select. Use the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "simplify_enclosure",
        }

    def simplify_duplicate(self) -> dict[str, Any]:
        """
        Create a simplified duplicate.

        NOT AVAILABLE via COM automation. Models.AddSimplifyDuplicate(NumBodies,
        Bodies, FromOccurrence, numOccurrences, ToOccurrences, Name) needs body
        and occurrence objects this server cannot select. The call is never made.
        """
        return {
            "error": (
                "Simplify duplicate is not available through this server: "
                "Models.AddSimplifyDuplicate(NumBodies, Bodies, FromOccurrence, "
                "numOccurrences, ToOccurrences, Name) requires body and assembly "
                "occurrence objects that this server cannot select. Use the "
                "Solid Edge UI."
            ),
            "unsupported": True,
            "type": "simplify_duplicate",
        }

    def local_simplify_enclosure(self) -> dict[str, Any]:
        """
        Create a local simplified enclosure.

        NOT AVAILABLE via COM automation.
        Models.AddLocalSimplifyEnclosure(numInputs, TopologyProxies, RefPlane,
        EncloseType, BodyName) needs topology proxy objects (a user selection),
        which this server cannot obtain. The call is never made.
        """
        return {
            "error": (
                "Local simplify enclosure is not available through this server: "
                "Models.AddLocalSimplifyEnclosure(numInputs, TopologyProxies, "
                "RefPlane, EncloseType, BodyName) requires topology proxy "
                "objects from a user selection. Use the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "local_simplify_enclosure",
        }

    @verifies_geometry
    @says_how
    def create_mirror(self, feature_name: str, mirror_plane_index: int) -> dict[str, Any]:
        """
        Mirror one feature across a reference plane.

        The feature decides the way. A step of the part's history is mirrored by a new step
        (MirrorCopies.Add), a directly made shape by a direct change (AddSync). The wrong one of
        the two either fails or, for a direct shape in a part in ordered mode, answers OK, builds
        nothing and leaves a dead node (Solid Edge 2026, 29 Dec 2026).

        Args:
            feature_name: Name of the feature to mirror (from list_features)
            mirror_plane_index: 1-based index of the mirror plane
                (1=Top/XY, 2=Right/YZ, 3=Front/XZ, or higher for user planes)

        Returns:
            Dict with status and mirror info
        """
        try:
            doc = self.doc_manager.get_active_document()
            if doc.Models.Count == 0:
                return {"error": "No base feature exists."}
            kinds = {each["name"]: each["type"] for each in enumerate_features(doc)}
            if feature_name not in kinds:
                return {
                    "error": f"Feature '{feature_name}' not found.",
                    "available_features": list(kinds),
                }
            if kinds[feature_name] == "body":
                return {
                    "error": (
                        f"Nothing was changed: '{feature_name}' is the whole imported body, and it "
                        f"has no steps to mirror. {_MAKE_IT_THERE}"
                    )
                }
            ref_planes = doc.RefPlanes
            if mirror_plane_index < 1 or mirror_plane_index > ref_planes.Count:
                return {
                    "error": f"Invalid plane index: {mirror_plane_index}. Count: {ref_planes.Count}"
                }
            target, err = self._find_feature_by_name(feature_name)
            if err:
                return err

            ordered = ModelingModeConstants.seModelingModeOrdered
            is_step = com_get(target, "ModelingModeType") == ordered
            part_is_ordered = com_get(doc, "ModelingMode") == ordered
            if is_step and not part_is_ordered:
                return {
                    "error": (
                        f"Nothing was changed: '{feature_name}' is a step of the part's history, "
                        "and the part is in synchronous mode now. Set it back first "
                        "(manage_feature_tree, action set_mode, mode ordered), then mirror again."
                    )
                }
            if part_is_ordered and not is_step:
                return {
                    "error": (
                        f"Nothing was changed: '{feature_name}' was made directly, and the part "
                        f"is in ordered mode now. {_MAKE_IT_THERE}"
                    )
                }
            copies, plane = doc.Models.Item(1).MirrorCopies, ref_planes.Item(mirror_plane_index)
            may_cut = any(word in str(kinds[feature_name]) for word in ("cut", "hole", "mirror"))
            if may_cut and _mirrors_into_air(doc, target, plane):
                return {
                    "error": (
                        f"Nothing was changed: across plane {mirror_plane_index} the cut meets no "
                        "material, so there is nothing to cut. The same cut may be there already, "
                        "or another plane is meant (1 Top, 2 Right, 3 Front)."
                    )
                }
            if is_step:
                mirror = copies.Add(plane, 1, [target])
            else:
                # Late bound the array is refused. EnsureDispatch gets it through, but writes
                # wrappers of the part library to disk for good, and with those a sheet no longer
                # knows its views: no size could be placed any more (Solid Edge 2026).
                invoke_method(copies, "AddSync", _ADD_SYNC, 1, [target], plane, False)
                mirror = copies.Item(copies.Count)
            return {
                "status": "created",
                "type": "mirror_copy",
                "feature": feature_name,
                "mirror_plane": mirror_plane_index,
                "name": com_get(mirror, "Name", None),
            }
        except Exception as e:
            return error_result(e)

    def _shape_edit(self, edit: Callable[..., dict[str, Any]], *given: Any) -> dict[str, Any]:
        """Run one edit of ``shape_edits`` on the active part."""
        try:
            return edit(self.doc_manager.get_active_document(), *given)
        except Exception as e:
            return error_result(e)

    def delete_faces(
        self, face_ids: list[int], face_indices: list[int] | None = None
    ) -> dict[str, Any]:
        """Remove faces of the body, by id or by 0-based index; the ones around close the gap."""
        return self._shape_edit(shape_edits.delete_faces, face_ids, face_indices or [])

    def delete_region(self, face_index: int, face_id: int = -1) -> dict[str, Any]:
        """Remove the whole boss, rib, pocket or hole one face belongs to."""
        return self._shape_edit(shape_edits.delete_region, face_index, face_id)

    def replace_face(self, face_ids: list[int], target_face_id: int) -> dict[str, Any]:
        """Bring faces onto the surface of another face."""
        return self._shape_edit(shape_edits.replace_face, face_ids, target_face_id)

    def before_cut(
        self, check: Callable[..., dict[str, Any] | None], *given: Any
    ) -> dict[str, Any] | None:
        """The question a check of ``walls`` has about the cut to come, or None to go on.

        A wall that cannot be measured never stops a cut: Solid Edge has the last word on it.
        """
        try:
            return check(self.doc_manager.get_active_document(), *given)
        except Exception as e:
            _logger.warning("The wall this cut would leave could not be measured: %s", e)
            return None

    def hollow(self, thickness: float, open_face_ids: list[int]) -> dict[str, Any]:
        """Hollow the part (thin wall) with the given faces open."""
        return self._shape_edit(shape_edits.hollow, thickness, open_face_ids)

    def scale_part(self, factor: float) -> dict[str, Any]:
        """Scale the part evenly."""
        return self._shape_edit(shape_edits.scale, factor)

    def combine_bodies(self, how: str, body_index: int, tool_body_index: int) -> dict[str, Any]:
        """Join, cut or intersect two bodies of the part."""
        return self._shape_edit(shape_edits.combine, how, body_index, tool_body_index)

    def add_body_by_mesh(self) -> dict[str, Any]:
        """
        Add a body from mesh facets.

        NOT AVAILABLE via COM automation.
        Models.AddBodyByMeshFacets(NumberOfVertices, VertextPostionsOfFacets)
        needs an explicit array of facet vertex coordinates, which this server
        has no source for. The call is never made.
        """
        return {
            "error": (
                "Add body by mesh is not available through this server: "
                "Models.AddBodyByMeshFacets(NumberOfVertices, "
                "VertextPostionsOfFacets) requires an array of facet vertex "
                "coordinates. Import the mesh through the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "body_by_mesh",
        }

    def add_body_feature(self, import_file_name: str = "", body_name: str = "") -> dict[str, Any]:
        """Bring the solid of a file in as a body of its own (Models.AddBodyFeature)."""
        path, err = validate_path(import_file_name, must_exist=True)
        if err:
            return err
        return self._shape_edit(shape_edits.import_body, path, body_name)

    def add_by_construction(self, construction_index: int = 0) -> dict[str, Any]:
        """
        Add a body from an existing construction (surface) body.

        Uses Models.AddByConstruction(ConstructionSolid).

        Args:
            construction_index: 0-based index into doc.Constructions

        Returns:
            Dict with status and body info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models

            constructions = doc.Constructions
            if constructions.Count == 0:
                return {"error": "No construction bodies exist in the active document."}
            if construction_index < 0 or construction_index >= constructions.Count:
                return {
                    "error": f"Invalid construction_index: {construction_index}. "
                    f"Document has {constructions.Count} constructions."
                }

            construction = constructions.Item(construction_index + 1)

            # Models.AddByConstruction(ConstructionSolid: VT_DISPATCH)
            models.AddByConstruction(construction)

            return {
                "status": "created",
                "type": "construction_body",
                "construction_index": construction_index,
            }
        except Exception as e:
            return error_result(e)

    def add_body_by_tag(self, tag: str) -> dict[str, Any]:
        """Add body by tag reference"""
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models

            models.AddBodyByTag(tag)

            return {"status": "created", "type": "body_by_tag", "tag": tag}
        except Exception as e:
            return error_result(e)

    # The six below work on a body without history (an imported part); see
    # ``backends/sync_edits.py`` for what was verified on Solid Edge 2026.

    def make_synchronous(self) -> dict[str, Any]:
        """Move the ordered features of the active part to synchronous."""
        try:
            doc = self.doc_manager.get_active_document()
        except Exception as e:
            return error_result(e)
        try:
            moved = sync_edits.make_synchronous(doc)
        except sync_edits.ConvertRefused as e:
            return error_result(e)
        except Exception as e:
            # Solid Edge 2026 answers E_INVALIDARG for a body that is synchronous already,
            # and gives no property that tells the two cases apart.
            return {
                "status": "not_converted",
                "note": (
                    "Solid Edge refused to convert the part. It does that when the part is "
                    "synchronous already, so carry on with the edit: a real problem shows there."
                ),
                "reason": error_result(e).get("error", str(e)),
            }
        return {"status": "made_synchronous", "features_moved": moved}

    def move_face(
        self,
        face_index: int,
        distance: float,
        direction: tuple[float, float, float] | None = None,
        only_this_face: bool = False,
        face_id: int = -1,
    ) -> dict[str, Any]:
        """Move a face (metres) along ``direction``, or along its normal when None."""
        try:
            doc = self.doc_manager.get_active_document()
            return sync_edits.move_face(
                doc, face_index, distance, direction, only_this_face, face_id
            )
        except Exception as e:
            return error_result(e)

    def move_faces(
        self,
        face_ids: list[int],
        distance: float,
        direction: tuple[float, float, float] | None,
        only_this_face: bool = False,
    ) -> dict[str, Any]:
        """Move several faces together (metres) along ``direction``."""
        try:
            doc = self.doc_manager.get_active_document()
            return sync_edits.move_faces(doc, face_ids, distance, direction, only_this_face)
        except Exception as e:
            return error_result(e)

    def rotate_face_about_axis(
        self,
        face_index: int,
        axis_point1: tuple[float, float, float],
        axis_point2: tuple[float, float, float],
        angle: float,
        only_this_face: bool = False,
        face_id: int = -1,
    ) -> dict[str, Any]:
        """Turn a face by ``angle`` degrees about the axis through two points (metres)."""
        try:
            doc = self.doc_manager.get_active_document()
            reply = sync_edits.rotate_face(
                doc,
                face_index,
                axis_point1,
                axis_point2,
                math.radians(angle),
                only_this_face,
                face_id,
            )
            del reply["angle_radians"]
            return {**reply, "angle_degrees": angle}
        except Exception as e:
            return error_result(e)

    def resize_round(self, face_index: int, radius: float, face_id: int = -1) -> dict[str, Any]:
        """Give the round on a face a new radius (metres)."""
        try:
            doc = self.doc_manager.get_active_document()
            return sync_edits.resize_round(doc, face_index, radius, face_id)
        except Exception as e:
            return error_result(e)

    def resize_cylinder(
        self,
        face_index: int,
        radius: float,
        only_this_face: bool = False,
        face_id: int = -1,
        all_equal: bool = False,
    ) -> dict[str, Any]:
        """Give the round face of a shaft or a hole a new radius (metres)."""
        try:
            doc = self.doc_manager.get_active_document()
            return sync_edits.resize_cylinder(
                doc, face_index, radius, only_this_face, face_id, all_equal
            )
        except Exception as e:
            return error_result(e)

    def repair_body(self) -> dict[str, Any]:
        """Repair the faults of the active part's body."""
        try:
            return sync_edits.repair_body(self.doc_manager.get_active_document())
        except Exception as e:
            return error_result(e)

    def find_holes(self) -> dict[str, Any]:
        """Find the holes and hole patterns of the active part, as features in the tree."""
        try:
            return sync_edits.find_holes(self.doc_manager.get_active_document())
        except Exception as e:
            return error_result(e)

    @verifies_collection_growth("Models.*.FaceRotates")
    def create_face_rotate_by_edge(
        self, face_index: int, edge_index: int, angle: float
    ) -> dict[str, Any]:
        """
        Rotate a face around an edge axis.

        Tilts a face by rotating it around a specified edge. Useful for
        creating draft angles or adjusting face orientations.

        Args:
            face_index: 0-based face index to rotate
            edge_index: 0-based edge index to use as rotation axis
            angle: Rotation angle in degrees

        Returns:
            Dict with status and face rotate info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models

            if models.Count == 0:
                return {"error": "No features exist to rotate faces on"}

            model = models.Item(1)
            body = model.Body

            faces = body.Faces(FaceQueryConstants.igQueryAll)
            if face_index < 0 or face_index >= faces.Count:
                return {"error": f"Invalid face index: {face_index}. Body has {faces.Count} faces."}

            face = faces.Item(face_index + 1)

            # Get edge from the face
            face_edges = face.Edges
            if com_get(face_edges, "Count", 0) == 0:
                return {"error": f"Face {face_index} has no edges"}
            if edge_index < 0 or edge_index >= face_edges.Count:
                return {
                    "error": f"Invalid edge index: {edge_index}. Face has {face_edges.Count} edges."
                }

            edge = face_edges.Item(edge_index + 1)

            angle_rad = math.radians(angle)

            face_rotates = model.FaceRotates
            # FaceRotates.Add(FacesToBeRotated, FaceRotateType, BlendRecreation,
            #   startPointFor2PointAxis, endPointFor2PointAxis, axisObject,
            #   axisStartOrEnd, Angle). The literals this replaced (1, 1, ..., 2)
            # named the wrong members and raised E_INVALIDARG on every call.
            face_rotates.Add(
                face,
                FaceRotateConstants.igFaceRotateByGeometry,
                FaceRotateConstants.igFaceRotateRecreateBlends,
                None,
                None,
                edge,
                FaceRotateConstants.igFaceRotateAxisEnd,
                angle_rad,
            )

            return {
                "status": "created",
                "type": "face_rotate",
                "method": "by_edge",
                "face_index": face_index,
                "edge_index": edge_index,
                "angle_degrees": angle,
            }
        except Exception as e:
            return error_result(e)

    @verifies_collection_growth("Models.*.FaceRotates")
    def create_face_rotate_by_points(
        self, face_index: int, vertex1_index: int, vertex2_index: int, angle: float
    ) -> dict[str, Any]:
        """
        Rotate a face around an axis defined by two vertex points.

        Args:
            face_index: 0-based face index to rotate
            vertex1_index: 0-based index of first vertex defining rotation axis
            vertex2_index: 0-based index of second vertex defining rotation axis
            angle: Rotation angle in degrees

        Returns:
            Dict with status and face rotate info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models

            if models.Count == 0:
                return {"error": "No features exist to rotate faces on"}

            model = models.Item(1)
            body = model.Body

            faces = body.Faces(FaceQueryConstants.igQueryAll)
            if face_index < 0 or face_index >= faces.Count:
                return {"error": f"Invalid face index: {face_index}. Body has {faces.Count} faces."}

            face = faces.Item(face_index + 1)

            # Get vertices from the face
            vertices = face.Vertices
            if vertex1_index < 0 or vertex1_index >= vertices.Count:
                return {
                    "error": f"Invalid vertex1 index: "
                    f"{vertex1_index}. Face has "
                    f"{vertices.Count} vertices."
                }
            if vertex2_index < 0 or vertex2_index >= vertices.Count:
                return {
                    "error": f"Invalid vertex2 index: "
                    f"{vertex2_index}. Face has "
                    f"{vertices.Count} vertices."
                }

            point1 = vertices.Item(vertex1_index + 1)
            point2 = vertices.Item(vertex2_index + 1)

            angle_rad = math.radians(angle)

            face_rotates = model.FaceRotates
            # Same signature as by edge; (2, 1, ..., 0) raised E_INVALIDARG.
            face_rotates.Add(
                face,
                FaceRotateConstants.igFaceRotateByPoints,
                FaceRotateConstants.igFaceRotateRecreateBlends,
                point1,
                point2,
                None,
                FaceRotateConstants.igFaceRotateNone,
                angle_rad,
            )

            return {
                "status": "created",
                "type": "face_rotate",
                "method": "by_points",
                "face_index": face_index,
                "vertex1_index": vertex1_index,
                "vertex2_index": vertex2_index,
                "angle_degrees": angle,
            }
        except Exception as e:
            return error_result(e)

    @verifies_collection_growth("Models.*.Drafts")
    def create_draft_angle(
        self, face_index: int, angle: float, plane_index: int = 1, side: str = "inside"
    ) -> dict[str, Any]:
        """Add a draft angle to a face.

        Draft angles let a moulded part leave its mould.
        ``Drafts.Add(DraftPlane, NumberOfFaceSets, FaceSetArray,
        DraftAngleArray, DraftSide)``.

        DraftSide takes igInside (4) or igOutside (5). It was passing igRight
        (2), which is not a side a draft has, so every draft failed with a bare
        E_FAIL whatever face or plane was named. Verified on Solid Edge 2026:
        4 and 5 both work on every face of a box, 1, 2 and 3 all fail. The
        face array goes as a plain list; no VARIANT wrapper is needed.

        Args:
            face_index: 0-based face to draft.
            angle: Draft angle in degrees.
            plane_index: 1-based reference plane giving the pull direction
                (1=Top/XY, 2=Right/YZ, 3=Front/XZ).
            side: 'inside' or 'outside'.

        Returns:
            Dict with status and draft info.
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models

            if models.Count == 0:
                return {"error": "No features exist to add draft to"}

            model = models.Item(1)
            body = model.Body

            faces = body.Faces(FaceQueryConstants.igQueryAll)
            if face_index < 0 or face_index >= faces.Count:
                return {"error": f"Invalid face index: {face_index}. Body has {faces.Count} faces."}

            face = faces.Item(face_index + 1)
            ref_plane = doc.RefPlanes.Item(plane_index)

            angle_rad = math.radians(angle)

            side_const = _DRAFT_SIDES.get(side.strip().lower())
            if side_const is None:
                return {
                    "error": f"Invalid side: {side}. Use 'inside' or 'outside'.",
                }

            drafts = model.Drafts
            drafts.Add(ref_plane, 1, [face], [angle_rad], side_const)

            return {
                "status": "created",
                "type": "draft_angle",
                "face_index": face_index,
                "angle_degrees": angle,
                "plane_index": plane_index,
                "side": side.strip().lower(),
            }
        except Exception as e:
            return error_result(e)

    def convert_feature_type(self, feature_name: str, target_type: str) -> dict[str, Any]:
        """
        Convert a feature between cutout and protrusion.

        Uses Feature.ConvertToCutout() or Feature.ConvertToProtrusion()
        to toggle a feature between adding and removing material.

        Args:
            feature_name: Name of the feature (from list_features)
            target_type: 'cutout' or 'protrusion'

        Returns:
            Dict with conversion status and new feature reference
        """
        try:
            doc = self.doc_manager.get_active_document()

            # Find the feature by name
            features = doc.DesignEdgebarFeatures
            target_feature = None
            for i in range(1, features.Count + 1):
                feat = features.Item(i)
                try:
                    if feat.Name == feature_name:
                        target_feature = feat
                        break
                except Exception:
                    continue

            if target_feature is None:
                return {"error": f"Feature '{feature_name}' not found"}

            target_type_lower = target_type.strip().lower()
            # ConvertToCutoutAllowed and ConvertToProtrusionAllowed are
            # properties, not methods, so read them rather than call them.
            # Absent means the feature type does not convert at all.
            allowed_name = {
                "cutout": "ConvertToCutoutAllowed",
                "protrusion": "ConvertToProtrusionAllowed",
            }.get(target_type_lower)
            if allowed_name is not None:
                if not hasattr(target_feature, f"ConvertTo{target_type_lower.capitalize()}"):
                    return {
                        "error": (
                            f"Feature '{feature_name}' cannot become a "
                            f"{target_type_lower}. Only extruded and revolved "
                            f"protrusions and cutouts convert."
                        )
                    }
                if getattr(target_feature, allowed_name, True) is False:
                    return {
                        "error": (
                            f"Solid Edge will not convert '{feature_name}' to a "
                            f"{target_type_lower}. Converting the feature that "
                            f"creates the material would leave nothing behind."
                        )
                    }

            if target_type_lower == "cutout":
                result = target_feature.ConvertToCutout()
                new_name = None
                with contextlib.suppress(Exception):
                    new_name = result.Name
                return {
                    "status": "converted",
                    "original_name": feature_name,
                    "target_type": "cutout",
                    "new_name": new_name,
                }
            elif target_type_lower == "protrusion":
                result = target_feature.ConvertToProtrusion()
                new_name = None
                with contextlib.suppress(Exception):
                    new_name = result.Name
                return {
                    "status": "converted",
                    "original_name": feature_name,
                    "target_type": "protrusion",
                    "new_name": new_name,
                }
            else:
                return {
                    "error": f"Invalid target_type: {target_type}. Use 'cutout' or 'protrusion'"
                }
        except Exception as e:
            return error_result(e)

    @verifies_geometry
    def create_thicken_sync(
        self, thickness: float, direction: str = "Both", surface_index: int = 0
    ) -> dict[str, Any]:
        """
        Thicken a construction surface in a synchronous document.

        Thickens.AddSync lives on a Model, and a document that holds only a
        construction surface has none; Models.AddThickenFeature is the call
        that makes the solid in both modes (verified on Solid Edge 2026 in a
        synchronous part: Models 0 -> 1). So this is thicken_surface.

        Args:
            thickness: Thicken thickness in meters
            direction: 'Both', 'Normal', or 'Reverse'
            surface_index: 0-based construction surface to thicken

        Returns:
            Dict with status and thicken info
        """
        result = self.thicken_surface(thickness, direction=direction, surface_index=surface_index)
        if "status" in result:
            result["type"] = "thicken_sync"
        return result

    @verifies_geometry
    def create_mirror_sync_ex(self, feature_name: str, mirror_plane_index: int) -> dict[str, Any]:
        """
        Create a synchronous mirror copy using the extended AddSyncEx method.

        NOT AVAILABLE via COM automation. MirrorCopies.AddSyncEx takes
        (NumberOfFeatures, FeatureArray, MirrorPlane, MirrorOption,
        MirrorFeatures) where MirrorFeatures is an [in,out] SAFEARRAY that late
        binding cannot supply byref. The call is never made; use create_mirror
        (MirrorCopies.AddSync), which has a usable signature.

        Args:
            feature_name: Name of the feature to mirror (from list_features)
            mirror_plane_index: 1-based index of the mirror plane

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "MirrorCopies.AddSyncEx is not usable through COM late binding: "
                "it needs an [in,out] SAFEARRAY (MirrorFeatures) that cannot be "
                "passed byref. Use create_mirror (method='basic', "
                "MirrorCopies.AddSync) instead, or mirror in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "mirror_sync_ex",
            "feature": feature_name,
            "mirror_plane": mirror_plane_index,
        }

    @verifies_geometry
    def create_pattern_rectangular_ex(
        self,
        feature_name: str,
        x_count: int,
        y_count: int,
        x_spacing: float,
        y_spacing: float,
        plane_index: int = 1,
        rectangle_angle: float = 0.0,
    ) -> dict[str, Any]:
        """
        Create a rectangular pattern using the extended AddByRectangularEx method.

        Full signature: AddByRectangularEx(NumberOfFeatures, FeatureArray,
        ReferencePlane, XDirectionCount, YDirectionCount, XDirectionSpacing,
        YDirectionSpacing, RectangleAngle, PatternMethod, ReferenceIndex,
        PatternType).

        Args:
            feature_name: Name of the feature to pattern
            x_count: Number of instances in X direction
            y_count: Number of instances in Y direction
            x_spacing: Spacing between instances in X (meters)
            y_spacing: Spacing between instances in Y (meters)
            plane_index: 1-based reference plane the pattern is laid out on
            rectangle_angle: Rotation of the pattern grid in degrees

        Returns:
            Dict with status and pattern info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models
            if models.Count == 0:
                return {"error": "No base feature exists."}

            model = models.Item(1)

            target_feature, error = self._find_feature_by_name(feature_name)
            if error:
                return error

            ref_planes = doc.RefPlanes
            if plane_index < 1 or plane_index > ref_planes.Count:
                return {
                    "error": f"Invalid plane_index: {plane_index}. "
                    f"Document has {ref_planes.Count} reference planes."
                }
            ref_plane = ref_planes.Item(plane_index)

            patterns = model.Patterns
            # A plain sequence, not a VARIANT: Patterns.AddByRectangularEx
            # rejects VARIANT(VT_ARRAY | VT_DISPATCH, ...) with "Objects for
            # SAFEARRAYS must be sequences", verified against Solid Edge 2026.
            feature_arr = [target_feature]
            pattern = patterns.AddByRectangularEx(
                1,
                feature_arr,
                ref_plane,
                x_count,
                y_count,
                x_spacing,
                y_spacing,
                math.radians(rectangle_angle),
                PatternOffsetTypeConstants.sePatternFixedOffset,
                0,
                PatternTypeConstants.seSmartPattern,
            )

            return {
                "status": "created",
                "type": "pattern_rectangular_ex",
                "feature": feature_name,
                "x_count": x_count,
                "y_count": y_count,
                "x_spacing": x_spacing,
                "y_spacing": y_spacing,
                "plane_index": plane_index,
                "name": com_get(pattern, "Name", None),
            }
        except Exception as e:
            return error_result(e)

    @verifies_geometry
    def create_pattern_circular_ex(
        self,
        feature_name: str,
        count: int,
        angle: float = 0.0,
        plane_index: int = 1,
        axis_point: list[float] | None = None,
    ) -> dict[str, Any]:
        """
        Repeat a feature around an axis with Patterns.AddByCircularEx.

        AddByCircularEx(NumberOfFeatures, FeatureArray, ReferencePlane,
        RadialCount, AngleSpacing, AxisPoint, PatternMethod, CurveDirection,
        ArcPattern, PatternType). AxisPoint must hold three numbers: two raise
        0x80070057 (Solid Edge 2027).

        Args:
            feature_name: Name of the feature to repeat
            count: Number in all, the first included
            angle: Degrees from one to the next; 0 spreads them over the circle
            plane_index: 1-based reference plane the axis stands square on
            axis_point: [x, y, z] of a point on the axis (meters)

        Returns:
            Dict with status and pattern info
        """
        try:
            if count < 2:
                return {"error": f"count must be 2 or more, got {count}."}
            point = [float(value) for value in axis_point or (0.0, 0.0, 0.0)]
            if len(point) != 3:
                return {"error": "axis_point must be [x, y, z]."}
            step = angle or 360.0 / count
            if step < 0 or step * (count - 1) >= 360.0:
                return {
                    "error": f"{count} at {step:g} degrees do not fit in one turn. angle is "
                    "the step from one to the next, more than 0; 0 spreads them evenly."
                }
            doc = self.doc_manager.get_active_document()
            if doc.Models.Count == 0:
                return {"error": "No base feature exists."}
            target_feature, error = self._find_feature_by_name(feature_name)
            if error:
                return error
            ref_planes = doc.RefPlanes
            if plane_index < 1 or plane_index > ref_planes.Count:
                return {
                    "error": f"Invalid plane_index: {plane_index}. "
                    f"Document has {ref_planes.Count} reference planes."
                }
            pattern = doc.Models.Item(1).Patterns.AddByCircularEx(
                1,
                [target_feature],
                ref_planes.Item(plane_index),
                count,
                math.radians(step),
                point,
                PatternOffsetTypeConstants.sePatternFixedOffset,
                DirectionConstants.igRight,
                False,
                PatternTypeConstants.seSmartPattern,
            )
            return {
                "status": "created",
                "type": "pattern_circular_ex",
                "feature": feature_name,
                "count": count,
                "step_degrees": step,
                "name": com_get(pattern, "Name"),
            }
        except Exception as e:
            return error_result(e)

    def read_feature_sketch(self, feature_name: str) -> dict[str, Any]:
        """The lines, arcs and circles in the sketch of a finished feature."""
        try:
            feature, error = self._find_feature_by_name(feature_name)
            if error:
                return error
            return {
                "status": "ok",
                "feature": feature_name,
                "sketch": sketch_edits.read(feature),
            }
        except Exception as e:
            return error_result(e)

    def edit_feature_sketch(
        self, feature_name: str, changes: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Change the sketch of a finished feature and rebuild the part."""
        try:
            if not changes:
                return {"error": "Give at least one change. Read the sketch first."}
            feature, error = self._find_feature_by_name(feature_name)
            if error:
                return error
            volume, box = active_body_volume(), active_body_box()
            result = sketch_edits.change(self.doc_manager.get_active_document(), feature, changes)
            annotate_volume(result, volume, active_body_volume(), "report")
            return annotate_box(result, box, active_body_box())
        except Exception as e:
            return error_result(e)

    @verifies_geometry
    def create_pattern_duplicate(self, feature_name: str) -> dict[str, Any]:
        """
        Create a duplicate pattern of a feature.

        NOT AVAILABLE via COM automation. Patterns.AddDuplicate takes
        (NumberOfFeatures, FeatureArray, FromReference, NumberOfInstanceRefs,
        InstanceRefsArray, PatternType): FromReference and InstanceRefsArray are
        the placement references the copies land on, which this server cannot
        select. The call is never made.

        Args:
            feature_name: Name of the feature to duplicate

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "Duplicate patterns are not available through this server: "
                "Patterns.AddDuplicate needs a FromReference object and an array "
                "of instance references (a user selection) that cannot be built "
                "here. Use create_pattern(method='rectangular_ex') or duplicate "
                "the feature in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "pattern_duplicate",
            "feature": feature_name,
        }

    @verifies_geometry
    def create_pattern_by_fill(
        self,
        feature_name: str,
        fill_region_face_index: int,
        x_spacing: float,
        y_spacing: float,
    ) -> dict[str, Any]:
        """
        Create a fill pattern of a feature within a region.

        NOT AVAILABLE via COM automation. Patterns.AddByFill takes twelve
        arguments and its region is a RegionProfileArray - closed sketch region
        profiles - not the body face this tool is given. The call is never made.

        Args:
            feature_name: Name of the feature to pattern
            fill_region_face_index: 0-based face index defining the fill region
            x_spacing: Spacing in X direction (meters)
            y_spacing: Spacing in Y direction (meters)

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "Fill patterns are not available through this server: "
                "Patterns.AddByFill needs an array of region profiles (closed "
                "sketch regions), not a body face index. Use "
                "create_pattern(method='rectangular_ex') or fill-pattern the "
                "feature in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "pattern_by_fill",
            "feature": feature_name,
            "fill_region_face_index": fill_region_face_index,
            "x_spacing": x_spacing,
            "y_spacing": y_spacing,
        }

    @verifies_geometry
    def create_pattern_by_table(
        self,
        feature_name: str,
        x_offsets: list[float],
        y_offsets: list[float],
    ) -> dict[str, Any]:
        """
        Create a table-driven pattern of a feature.

        NOT AVAILABLE via COM automation. Patterns.AddPatternByTable takes
        fourteen arguments and is driven by an Excel workbook
        (InputExcelPath) plus KeyPoint objects for the from/to point options;
        it never accepts plain X/Y offset arrays. The call is never made.

        Args:
            feature_name: Name of the feature to pattern
            x_offsets: List of X offsets in meters
            y_offsets: List of Y offsets in meters (must match length of x_offsets)

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "Table-driven patterns are not available through this server: "
                "Patterns.AddPatternByTable is driven by an Excel file path and "
                "KeyPoint objects, not X/Y offset lists. Use "
                "create_pattern(method='rectangular_ex') or build the table "
                "pattern in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "pattern_by_table",
            "feature": feature_name,
            "x_offsets": list(x_offsets),
            "y_offsets": list(y_offsets),
        }

    @verifies_geometry
    def create_pattern_by_table_sync(
        self,
        feature_name: str,
        x_offsets: list[float],
        y_offsets: list[float],
    ) -> dict[str, Any]:
        """
        Create a synchronous table-driven pattern of a feature.

        NOT AVAILABLE via COM automation. Patterns.AddPatternByTableSync takes
        thirteen arguments and is driven by an Excel workbook (InputExcelPath)
        plus KeyPoint objects; it never accepts plain X/Y offset arrays. The
        call is never made.

        Args:
            feature_name: Name of the feature to pattern
            x_offsets: List of X offsets in meters
            y_offsets: List of Y offsets in meters

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "Synchronous table-driven patterns are not available through "
                "this server: Patterns.AddPatternByTableSync is driven by an "
                "Excel file path and KeyPoint objects, not X/Y offset lists. Use "
                "create_pattern(method='rectangular_ex') or build the table "
                "pattern in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "pattern_by_table_sync",
            "feature": feature_name,
            "x_offsets": list(x_offsets),
            "y_offsets": list(y_offsets),
        }

    @verifies_geometry
    def create_pattern_by_fill_ex(
        self,
        feature_name: str,
        fill_region_face_index: int,
        x_spacing: float,
        y_spacing: float,
        stagger_offset: float = 0.0,
    ) -> dict[str, Any]:
        """
        Create an extended fill pattern of a feature within a region.

        NOT AVAILABLE via COM automation. Patterns.AddByFillEx takes fifteen
        arguments and its region is a RegionProfileArray - closed sketch region
        profiles - not the body face this tool is given. The call is never made.

        Args:
            feature_name: Name of the feature to pattern
            fill_region_face_index: 0-based face index defining the fill region
            x_spacing: X direction spacing in meters
            y_spacing: Y direction spacing in meters
            stagger_offset: Stagger offset for pattern rows in meters

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "Fill patterns are not available through this server: "
                "Patterns.AddByFillEx needs an array of region profiles (closed "
                "sketch regions), not a body face index. Use "
                "create_pattern(method='rectangular_ex') or fill-pattern the "
                "feature in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "pattern_by_fill_ex",
            "feature": feature_name,
            "fill_region_face_index": fill_region_face_index,
            "x_spacing": x_spacing,
            "y_spacing": y_spacing,
            "stagger_offset": stagger_offset,
        }

    @verifies_geometry
    def create_pattern_by_curve_ex(
        self,
        feature_name: str,
        curve_edge_index: int,
        count: int,
        spacing: float,
    ) -> dict[str, Any]:
        """
        Create a pattern along a curve using the extended API.

        NOT AVAILABLE via COM automation. Patterns.AddByCurveEx takes 23
        required arguments, among them AnchorPointForCurves1 - a KeyPoint on the
        curve - plus a second curve set and a transform plane/surface. None of
        those can be selected here. The call is never made.

        Args:
            feature_name: Name of the feature to pattern
            curve_edge_index: 0-based edge index defining the curve path
            count: Number of pattern occurrences
            spacing: Spacing between occurrences in meters

        Returns:
            Dict with an unsupported error
        """
        return {
            "error": (
                "Curve patterns are not available through this server: "
                "Patterns.AddByCurveEx requires 23 arguments including an anchor "
                "KeyPoint on the curve and a transform plane or surface, which "
                "this server cannot select. Use "
                "create_pattern(method='rectangular_ex') or pattern along the "
                "curve in the Solid Edge UI."
            ),
            "unsupported": True,
            "type": "pattern_by_curve_ex",
            "feature": feature_name,
            "curve_edge_index": curve_edge_index,
            "count": count,
            "spacing": spacing,
        }

    def save_as_mirror_part(
        self,
        new_file_name: str,
        mirror_plane_index: int = 3,
        link_to_original: bool = True,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Save the active part as a mirrored copy.

        Creates a new part file that is a mirror of the current part about
        the specified reference plane.

        Args:
            new_file_name: Full file path for the mirrored part (.par)
            mirror_plane_index: 1-based index of the mirror plane (1=Top, 2=Front, 3=Right)
            link_to_original: If True, the mirror part maintains a link to the original

        Returns:
            Dict with status and file info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models
            if models.Count == 0:
                return {"error": "No model found in active document"}

            ref_planes = doc.RefPlanes
            if mirror_plane_index < 1 or mirror_plane_index > ref_planes.Count:
                return {
                    "error": f"Invalid mirror_plane_index: {mirror_plane_index}. "
                    f"Document has {ref_planes.Count} reference planes."
                }

            mirror_plane = ref_planes.Item(mirror_plane_index)

            err = guard_overwrite(new_file_name, overwrite)
            if err:
                return err

            models.SaveAsMirrorPart(new_file_name, mirror_plane, link_to_original)

            return {
                "status": "saved",
                "type": "mirror_part",
                "path": new_file_name,
                "mirror_plane_index": mirror_plane_index,
                "linked": link_to_original,
            }
        except Exception as e:
            return error_result(e)

    @verifies_geometry
    def create_user_defined_pattern(self, feature_name: str) -> dict[str, Any]:
        """
        Create a user-defined pattern using accumulated profiles as occurrence locations.

        Each accumulated profile defines where a copy of the seed feature will be placed.
        Create 2+ sketches with single points, close each, then call this method.

        Args:
            feature_name: Name of the seed feature to pattern

        Returns:
            Dict with status and pattern info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models
            if models.Count == 0:
                return {"error": "No model found in active document"}
            model = models.Item(1)

            # Find the seed feature
            features = doc.DesignEdgebarFeatures
            seed_feature = None
            for i in range(1, features.Count + 1):
                feat = features.Item(i)
                with contextlib.suppress(Exception):
                    if feat.Name == feature_name:
                        seed_feature = feat
                        break

            if seed_feature is None:
                return {"error": f"Feature '{feature_name}' not found"}

            all_profiles = self.sketch_manager.get_accumulated_profiles()
            if len(all_profiles) < 1:
                return {
                    "error": "User-defined pattern requires at least 1 profile "
                    "to define occurrence locations."
                }

            profiles_var = all_profiles

            udp = model.UserDefinedPatterns
            udp.AddByProfiles(len(all_profiles), profiles_var, seed_feature)

            self.sketch_manager.clear_accumulated_profiles()

            return {
                "status": "created",
                "type": "user_defined_pattern",
                "seed_feature": feature_name,
                "num_occurrences": len(all_profiles),
            }
        except Exception as e:
            return error_result(e)
