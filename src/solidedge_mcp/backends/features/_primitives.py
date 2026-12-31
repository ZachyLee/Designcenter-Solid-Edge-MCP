"""Primitive solid feature operations (box, cylinder, sphere)."""

import contextlib
import functools
import math
from collections.abc import Callable, Iterator
from typing import Any

from solidedge_mcp.backends.errors import error_result

from .. import sync_edits
from ..comutil import com_get
from ..constants import (
    DirectionConstants,
    DocumentTypeConstants,
    ModelingModeConstants,
    ThicknessSideConstants,
)
from ..logging import get_logger
from ..walls import plane_frame
from ._base import enumerate_features, verify_geometry_on_creators

_logger = get_logger(__name__)

_Point = tuple[float, float]


def _is_ordered(doc: Any) -> bool:
    return bool(com_get(doc, "ModelingMode") == ModelingModeConstants.seModelingModeOrdered)


def _rectangle(a: Any, b: Any) -> list[_Point]:
    return [(a[0], a[1]), (b[0], a[1]), (b[0], b[1]), (a[0], b[1])]


def _nothing_there(cut: bool, doc: Any) -> str:
    if not cut and com_get(doc, "Type") == DocumentTypeConstants.igSheetMetalDocument:
        return (
            "Nothing was added: a sheet metal part takes no block, only sheet (a tab or a flange)."
        )
    return (
        f"Nothing was {'cut' if cut else 'added'}: most likely the "
        f"{'part has no material' if cut else 'shape does not fit the part'} at this place. "
        "x, y and z are in the part's own axes, and a round shape goes along the plane's normal. "
        "Read where the part lies (query_body, property faces) and give the place again."
    )


def says_how(make: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Add to the reply which of the two ways the shape was made, and how to take it back."""

    @functools.wraps(make)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        before = self._feature_names()
        result = make(self, *args, **kwargs)
        if "error" in result:
            # A cut through air: E_INVALIDARG on a direct change, a step that changed nothing else.
            if result.get("hresult") == "0x80070057" or "models_before" in result:
                doc = self.doc_manager.get_active_document()
                return {"error": _nothing_there("cutout" in make.__name__, doc)}
            return result
        step = _is_ordered(self.doc_manager.get_active_document())
        result["made_as"] = (
            "a new step in the part's history" if step else "a direct change of the shape"
        )
        new = [each for each in self._feature_names() or [] if each not in (before or [])]
        if before is not None and len(new) == 1:
            result["feature_name"] = new[0]
            # Deleting a direct mirror also takes the shape it has grown together with.
            result["undo"] = (
                "undo_redo, action undo, takes it back."
                if "mirror" in make.__name__ and not step
                else f"manage_feature, action delete, feature_name {new[0]}, takes it back."
            )
        return result

    return wrapper


@verify_geometry_on_creators
class PrimitiveMixin:
    """Mixin providing primitive solid creation methods."""

    @contextlib.contextmanager
    def _plane_at(
        self, doc: Any, plane_index: int, *points: tuple[float, float, float]
    ) -> Iterator[tuple[Any, float]]:
        """The plane moved to the lowest of these points of the part, and how far apart they lie.

        Both along the plane's normal. The primitives drop the x, y, z they get onto the plane
        and start there: asked for Z 2 to 5 mm, Solid Edge 2026 made Z 0 to 3 mm (27 Dec 2026,
        measured on all three base planes). So the plane has to be at the right height.
        """
        plane = self._get_ref_plane(doc, plane_index)
        frame = plane_frame(plane)
        heights = [frame.see(point)[2] for point in points]
        height, apart = min(heights), max(heights) - min(heights)
        if abs(height) < 1e-9:
            yield plane, apart
            return
        moved = self._parallel_plane(doc, plane, height)
        try:
            yield moved, apart
        finally:
            # A plane that stays behind does no harm, and the shape is made: no error for it.
            with contextlib.suppress(Exception):
                moved.Delete()

    @staticmethod
    def _parallel_plane(doc: Any, plane: Any, height: float) -> Any:
        side = DirectionConstants.igRight if height > 0 else DirectionConstants.igLeft
        return doc.RefPlanes.AddParallelByDistance(plane, abs(height), side)

    @staticmethod
    def _has_history(doc: Any) -> bool:
        """True for an ordered part with more than an imported body: a shape is a step there.

        Solid Edge's own box, cylinder and ball are synchronous-only, and a move to synchronous
        would take the history and its sizes away.
        """
        if not _is_ordered(doc) or not com_get(doc.Models, "Count", 0):
            return False
        return any(each["type"] != "body" for each in enumerate_features(doc))

    @staticmethod
    def _is_sheet(doc: Any) -> bool:
        """True for sheet metal with a body. Never cut it directly in synchronous mode.

        BoxFeatures, CylinderFeatures and SphereFeatures AddCutout* then take Solid Edge down
        with everything open in it: 15 of 15 (Solid Edge 2027, 31 Dec 2026).
        """
        sheet = com_get(doc, "Type") == DocumentTypeConstants.igSheetMetalDocument
        return sheet and bool(com_get(doc.Models, "Count", 0))

    def _cut_as_step(
        self, doc: Any, reply: dict[str, Any], step: Callable[[], dict[str, Any] | None]
    ) -> dict[str, Any]:
        """Make the cut as a step; in a synchronous part, then make that step synchronous too."""
        if _is_ordered(doc):
            return step() or reply
        doc.ModelingMode = ModelingModeConstants.seModelingModeOrdered
        made = False
        try:
            error = step()
            made = error is None
        finally:
            if not made:
                doc.ModelingMode = ModelingModeConstants.seModelingModeSynchronous
        if error:
            return error
        volume = float(doc.Models.Item(1).Body.Volume)
        try:
            sync_edits.ensure_synchronous(doc)
        except Exception as e:
            _logger.info(f"The cut stays a step: {e}")
        # A step that stays ordered is not in the synchronous shape: the cut would be out of sight.
        if _is_ordered(doc) or abs(float(doc.Models.Item(1).Body.Volume) - volume) > 1e-12:
            doc.ModelingMode = ModelingModeConstants.seModelingModeOrdered
            reply["note"] = (
                "The part is in ordered mode now, with the cut as a step. In synchronous mode the "
                "cut does not show, so stay in ordered mode, and make flanges before the cuts."
            )
        self.sketch_manager.drop_dead_sketch()
        return reply

    def _ready_for_shape(self, doc: Any) -> dict[str, Any] | None:
        """Get a part without history ready for a direct change: an imported body opens ordered."""
        if _is_ordered(doc) and com_get(doc.Models, "Count", 0):
            sync_edits.ensure_synchronous(doc)
        return self._require_synchronous(doc)

    def _step(
        self,
        doc: Any,
        plane_index: int,
        cut: bool,
        height: float,
        depth: float | None,
        *,
        corners: list[_Point] | None = None,
        middle: _Point = (0.0, 0.0),
        radius: float = 0.0,
    ) -> dict[str, Any] | None:
        """Make the shape as a step of the part's history: a sketch, and a cut or a protrusion.

        ``corners``, or ``middle`` and ``radius``, are in the plane's own x and y; ``height`` is
        from the plane along its normal. No depth makes a ball. Returns the error, or None.
        """
        if (depth is not None and depth <= 0) or (corners is None and radius <= 0):
            return {"error": "The shape has no size: its depth and its radius must be positive."}
        sketch, moved = self.sketch_manager, None
        earlier = sketch.active_sketch
        if abs(height) >= 1e-9:
            # It belongs to the step: Solid Edge deletes this plane together with the step.
            moved = self._parallel_plane(doc, self._get_ref_plane(doc, plane_index), height)
            plane_index = doc.RefPlanes.Count
        result = self._draw_step(plane_index, corners, middle, radius, depth is None)
        if "error" not in result:
            if depth is None:
                result = (self.create_revolved_cutout if cut else self.create_revolve)()
            else:
                result = (self.create_extruded_cutout if cut else self.create_extrude)(depth)
        if "error" not in result:
            return None
        # Nothing was made, so nothing may stay behind. The user's own sketch is not ours.
        mine = sketch.active_sketch if sketch.active_sketch is not earlier else None
        for left in (mine, moved):
            if left is not None:
                with contextlib.suppress(Exception):
                    left.Delete()
        sketch.drop_dead_sketch()
        return result

    def _draw_step(
        self,
        plane_index: int,
        corners: list[_Point] | None,
        middle: _Point,
        radius: float,
        ball: bool,
    ) -> dict[str, Any]:
        sketch, (x, y) = self.sketch_manager, middle
        result = sketch.create_sketch_on_plane_index(plane_index)
        if "error" in result:
            return result
        if corners:
            ends = zip(corners, corners[1:] + corners[:1], strict=True)
            drawn = [sketch.draw_line(*start, *end) for start, end in ends]
        elif ball:
            # Half a circle, turned about its flat side.
            drawn = [
                sketch.draw_arc(x, y, radius, -90, 90),
                sketch.draw_line(x, y + radius, x, y - radius),
                sketch.set_axis_of_revolution(x, y - radius, x, y + radius),
            ]
        else:
            drawn = [sketch.draw_circle(x, y, radius)]
        return next((each for each in drawn if "error" in each), None) or sketch.close_sketch()

    def _box_step(
        self, doc: Any, plane_index: int, cut: bool, *points: tuple[float, float, float]
    ) -> dict[str, Any] | None:
        a, b = map(plane_frame(self._get_ref_plane(doc, plane_index)).see, points)
        height, depth = min(a[2], b[2]), abs(a[2] - b[2])
        return self._step(doc, plane_index, cut, height, depth, corners=_rectangle(a, b))

    def _round_step(
        self,
        doc: Any,
        plane_index: int,
        cut: bool,
        point: tuple[float, float, float],
        radius: float,
        depth: float | None,
    ) -> dict[str, Any] | None:
        x, y, height = plane_frame(self._get_ref_plane(doc, plane_index)).see(point)
        return self._step(doc, plane_index, cut, height, depth, middle=(x, y), radius=radius)

    @says_how
    def create_box_by_center(
        self,
        center_x: float,
        center_y: float,
        center_z: float,
        length: float,
        width: float,
        height: float,
        plane_index: int = 1,
    ) -> dict[str, Any]:
        """
        Create a box primitive by center point and dimensions.

        Args:
            center_x, center_y, center_z: Center point coordinates (meters)
            length: Length in meters (X direction)
            width: Width in meters (Y direction)
            height: Height in meters (Z direction)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and box info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "box",
                "method": "by_center",
                "center": [center_x, center_y, center_z],
                "dimensions": {"length": length, "width": width, "height": height},
            }
            if self._has_history(doc):
                x, y, _ = plane_frame(self._get_ref_plane(doc, plane_index)).see(
                    (center_x, center_y, center_z)
                )
                low, high = (x - length / 2, y - width / 2), (x + length / 2, y + width / 2)
                corners = _rectangle(low, high)
                return self._step(doc, plane_index, False, 0.0, height, corners=corners) or reply
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models
            top_plane = self._get_ref_plane(doc, plane_index)

            # AddBoxByCenter: x, y, z, dWidth, dHeight, dAngle, dDepth, pPlane,
            #                  ExtentSide, vbKeyPointExtent, pKeyPointObj, pKeyPointFlags
            models.AddBoxByCenter(
                center_x,
                center_y,
                center_z,
                length,  # dWidth
                width,  # dHeight
                0,  # dAngle (rotation)
                height,  # dDepth
                top_plane,  # pPlane
                DirectionConstants.igRight,  # ExtentSide
                False,  # vbKeyPointExtent
                None,  # pKeyPointObj
                0,  # pKeyPointFlags
            )

            return reply
        except Exception as e:
            return error_result(e)

    @says_how
    def create_box_by_two_points(
        self, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float, plane_index: int = 1
    ) -> dict[str, Any]:
        """
        Create a box primitive by two opposite corners.

        Args:
            x1, y1, z1: First corner coordinates (meters)
            x2, y2, z2: Opposite corner coordinates (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and box info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "box",
                "method": "by_two_points",
                "corner1": [x1, y1, z1],
                "corner2": [x2, y2, z2],
            }
            if self._has_history(doc):
                points = (x1, y1, z1), (x2, y2, z2)
                return self._box_step(doc, plane_index, False, *points) or reply
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models

            # AddBoxByTwoPoints: x1, y1, z1, x2, y2, z2, dAngle, dDepth, pPlane,
            #                     ExtentSide, vbKeyPointExtent, pKeyPointObj, pKeyPointFlags
            with self._plane_at(doc, plane_index, (x1, y1, z1), (x2, y2, z2)) as (plane, apart):
                models.AddBoxByTwoPoints(
                    x1,
                    y1,
                    z1,
                    x2,
                    y2,
                    z2,
                    0,  # dAngle
                    apart or abs(y2 - y1),  # dDepth
                    plane,  # pPlane
                    DirectionConstants.igRight,  # ExtentSide
                    False,  # vbKeyPointExtent
                    None,  # pKeyPointObj
                    0,  # pKeyPointFlags
                )

            return reply
        except Exception as e:
            return error_result(e)

    @says_how
    def create_box_by_three_points(
        self,
        x1: float,
        y1: float,
        z1: float,
        x2: float,
        y2: float,
        z2: float,
        x3: float,
        y3: float,
        z3: float,
        plane_index: int = 1,
    ) -> dict[str, Any]:
        """
        Create a box primitive by three points.

        Args:
            x1, y1, z1: First corner point (meters)
            x2, y2, z2: Second point defining width (meters)
            x3, y3, z3: Third point defining height (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and box info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "box",
                "method": "by_three_points",
                "point1": [x1, y1, z1],
                "point2": [x2, y2, z2],
                "point3": [x3, y3, z3],
            }
            # Calculate depth from the three points
            dx = x2 - x1
            dy = y2 - y1
            depth = math.sqrt(dx * dx + dy * dy)
            if depth == 0:
                depth = 0.01  # fallback

            if self._has_history(doc):
                see = plane_frame(self._get_ref_plane(doc, plane_index)).see
                a, b, c = see((x1, y1, z1)), see((x2, y2, z2)), see((x3, y3, z3))
                along = (b[0] - a[0], b[1] - a[1])
                length = math.hypot(*along) or 1.0
                # How far the third point lies beside the first side: that is the other side.
                wide = (along[0] * (c[1] - a[1]) - along[1] * (c[0] - a[0])) / length**2
                out = (-along[1] * wide, along[0] * wide)
                far = [(p[0] + out[0], p[1] + out[1]) for p in (b, a)]
                corners = [(a[0], a[1]), (b[0], b[1]), *far]
                return self._step(doc, plane_index, False, 0.0, depth, corners=corners) or reply
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models
            top_plane = self._get_ref_plane(doc, plane_index)

            # AddBoxByThreePoints: x1,y1,z1, x2,y2,z2, x3,y3,z3, dDepth, pPlane,
            #                       ExtentSide, vbKeyPointExtent, pKeyPointObj, pKeyPointFlags
            models.AddBoxByThreePoints(
                x1,
                y1,
                z1,
                x2,
                y2,
                z2,
                x3,
                y3,
                z3,
                depth,  # dDepth
                top_plane,  # pPlane
                DirectionConstants.igRight,  # ExtentSide
                False,  # vbKeyPointExtent
                None,  # pKeyPointObj
                0,  # pKeyPointFlags
            )

            return reply
        except Exception as e:
            return error_result(e)

    @says_how
    def create_cylinder(
        self,
        base_center_x: float,
        base_center_y: float,
        base_center_z: float,
        radius: float,
        height: float,
        plane_index: int = 1,
    ) -> dict[str, Any]:
        """
        Create a cylinder primitive.

        Args:
            base_center_x, base_center_y, base_center_z: Base circle center (meters)
            radius: Cylinder radius (meters)
            height: Cylinder height (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and cylinder info
        """
        try:
            doc = self.doc_manager.get_active_document()
            if radius <= 0 or height <= 0:
                # Solid Edge answers a zero dimension with a bare E_INVALIDARG.
                return {
                    "error": (
                        f"radius and height must be positive (got radius={radius * 1000:g} mm, "
                        f"height={height * 1000:g} mm)."
                    )
                }
            reply: dict[str, Any] = {
                "status": "created",
                "type": "cylinder",
                "base_center": [base_center_x, base_center_y, base_center_z],
                "radius": radius,
                "height": height,
            }
            point = (base_center_x, base_center_y, base_center_z)
            if self._has_history(doc):
                return self._round_step(doc, plane_index, False, point, radius, height) or reply
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models

            # AddCylinderByCenterAndRadius: x, y, z, dRadius,
            # dDepth, pPlane, ExtentSide, vbKeyPointExtent,
            # pKeyPointObj, pKeyPointFlags
            with self._plane_at(doc, plane_index, point) as (plane, _):
                models.AddCylinderByCenterAndRadius(
                    base_center_x,
                    base_center_y,
                    base_center_z,
                    radius,
                    height,  # dDepth
                    plane,  # pPlane
                    DirectionConstants.igRight,  # ExtentSide
                    False,  # vbKeyPointExtent
                    None,  # pKeyPointObj
                    0,  # pKeyPointFlags
                )

            return reply
        except Exception as e:
            return error_result(e)

    @says_how
    def create_sphere(
        self, center_x: float, center_y: float, center_z: float, radius: float, plane_index: int = 1
    ) -> dict[str, Any]:
        """
        Create a sphere primitive.

        Args:
            center_x, center_y, center_z: Sphere center coordinates (meters)
            radius: Sphere radius (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and sphere info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "sphere",
                "center": [center_x, center_y, center_z],
                "radius": radius,
            }
            point = (center_x, center_y, center_z)
            if self._has_history(doc):
                return self._round_step(doc, plane_index, False, point, radius, None) or reply
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models

            # AddSphereByCenterAndRadius: x, y, z, dRadius,
            # pPlane, ExtentSide, vbKeyPointExtent,
            # vbCreateLiveSection, pKeyPointObj, pKeyPointFlags
            with self._plane_at(doc, plane_index, point) as (plane, _):
                models.AddSphereByCenterAndRadius(
                    center_x,
                    center_y,
                    center_z,
                    radius,
                    plane,  # pPlane
                    DirectionConstants.igRight,  # ExtentSide
                    False,  # vbKeyPointExtent
                    False,  # vbCreateLiveSection
                    None,  # pKeyPointObj
                    0,  # pKeyPointFlags
                )

            return reply
        except Exception as e:
            return error_result(e)

    @says_how
    def create_box_cutout_by_two_points(
        self, x1: float, y1: float, z1: float, x2: float, y2: float, z2: float, plane_index: int = 1
    ) -> dict[str, Any]:
        """
        Create a box-shaped cutout (boolean subtract) by two opposite corners.

        Requires an existing base feature to cut from.
        Full signature: AddCutoutByTwoPoints(x1, y1, Z1, x2, y2, Z2, dAngle,
        dDepth, pPlane, ProfileSide, ExtentSide, vbKeyPointExtent, pKeyPointObj,
        pKeyPointFlags) - note the ProfileSide argument, which the protrusion
        call AddByTwoPoints does not have.

        Args:
            x1, y1, z1: First corner coordinates (meters)
            x2, y2, z2: Opposite corner coordinates (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and cutout info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "box_cutout",
                "method": "by_two_points",
                "corner1": [x1, y1, z1],
                "corner2": [x2, y2, z2],
            }
            if self._has_history(doc) or self._is_sheet(doc):
                points = (x1, y1, z1), (x2, y2, z2)
                return self._cut_as_step(
                    doc, reply, lambda: self._box_step(doc, plane_index, True, *points)
                )
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            # BoxFeatures belongs to Model, not to the Models collection, so
            # the probe that used to come first here could never succeed.
            box_features = com_get(models.Item(1), "BoxFeatures")

            if box_features is None:
                return {"error": "BoxFeatures collection not accessible"}

            with self._plane_at(doc, plane_index, (x1, y1, z1), (x2, y2, z2)) as (plane, depth):
                if depth == 0:
                    return {
                        "error": "Both corners are at the same height above the plane, so the "
                        "cut has no depth."
                    }
                box_features.AddCutoutByTwoPoints(
                    x1,
                    y1,
                    z1,
                    x2,
                    y2,
                    z2,
                    0,  # dAngle
                    depth,  # dDepth
                    plane,  # pPlane
                    ThicknessSideConstants.igInside,  # ProfileSide
                    DirectionConstants.igRight,  # ExtentSide
                    False,  # vbKeyPointExtent
                    None,  # pKeyPointObj
                    0,  # pKeyPointFlags
                )

            return reply
        except Exception as e:
            return error_result(e)

    def create_box_cutout_by_center(
        self,
        center_x: float,
        center_y: float,
        center_z: float,
        length: float,
        width: float,
        height: float,
        plane_index: int = 1,
    ) -> dict[str, Any]:
        """
        Create a box-shaped cutout by center point and dimensions.

        Removes a rectangular volume centered at the given point.
        Requires an existing base feature.
        Full signature: AddCutoutByCenter(x, y, z, dWidth, dHeight, dAngle,
        dDepth, pPlane, ProfileSide, ExtentSide, vbKeyPointExtent, pKeyPointObj,
        pKeyPointFlags).

        Args:
            center_x, center_y, center_z: Center point coordinates (meters)
            length: Length in meters (X direction)
            width: Width in meters (Y direction)
            height: Height in meters (Z direction)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and cutout info
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_synchronous(doc)
            if err:
                return err
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            top_plane = self._get_ref_plane(doc, plane_index)

            box_features = com_get(models.Item(1), "BoxFeatures")

            if box_features is None:
                return {"error": "BoxFeatures collection not accessible"}

            box_features.AddCutoutByCenter(
                center_x,
                center_y,
                center_z,
                length,  # dWidth
                width,  # dHeight
                0,  # dAngle
                height,  # dDepth
                top_plane,  # pPlane
                ThicknessSideConstants.igInside,  # ProfileSide
                DirectionConstants.igRight,  # ExtentSide
                False,  # vbKeyPointExtent
                None,  # pKeyPointObj
                0,  # pKeyPointFlags
            )

            return {
                "status": "created",
                "type": "box_cutout",
                "method": "by_center",
                "center": [center_x, center_y, center_z],
                "dimensions": {"length": length, "width": width, "height": height},
            }
        except Exception as e:
            return error_result(e)

    def create_box_cutout_by_three_points(
        self,
        x1: float,
        y1: float,
        z1: float,
        x2: float,
        y2: float,
        z2: float,
        x3: float,
        y3: float,
        z3: float,
        plane_index: int = 1,
    ) -> dict[str, Any]:
        """
        Create a box-shaped cutout by three points.

        Removes a rectangular volume defined by three corner points.
        Requires an existing base feature.
        Full signature: AddCutoutByThreePoints(x1, y1, Z1, x2, y2, Z2, x3, y3,
        z3, dDepth, pPlane, ProfileSide, ExtentSide, vbKeyPointExtent,
        pKeyPointObj, pKeyPointFlags).

        Args:
            x1, y1, z1: First corner point (meters)
            x2, y2, z2: Second point defining width (meters)
            x3, y3, z3: Third point defining height (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and cutout info
        """
        try:
            doc = self.doc_manager.get_active_document()
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            top_plane = self._get_ref_plane(doc, plane_index)

            dx = x2 - x1
            dy = y2 - y1
            depth = math.sqrt(dx * dx + dy * dy)
            if depth == 0:
                depth = 0.01

            box_features = com_get(models.Item(1), "BoxFeatures")

            if box_features is None:
                return {"error": "BoxFeatures collection not accessible"}

            box_features.AddCutoutByThreePoints(
                x1,
                y1,
                z1,
                x2,
                y2,
                z2,
                x3,
                y3,
                z3,
                depth,  # dDepth
                top_plane,  # pPlane
                ThicknessSideConstants.igInside,  # ProfileSide
                DirectionConstants.igRight,  # ExtentSide
                False,  # vbKeyPointExtent
                None,  # pKeyPointObj
                0,  # pKeyPointFlags
            )

            return {
                "status": "created",
                "type": "box_cutout",
                "method": "by_three_points",
                "point1": [x1, y1, z1],
                "point2": [x2, y2, z2],
                "point3": [x3, y3, z3],
            }
        except Exception as e:
            return error_result(e)

    @says_how
    def create_cylinder_cutout(
        self,
        center_x: float,
        center_y: float,
        center_z: float,
        radius: float,
        height: float,
        plane_index: int = 1,
    ) -> dict[str, Any]:
        """
        Create a cylindrical cutout (boolean subtract) primitive.

        Uses CylinderFeatures.AddCutoutByCenterAndRadius.
        Requires an existing base feature to cut from.
        Type library: AddCutoutByCenterAndRadius(x, y, z, dRadius, dDepth, pPlane,
        ProfileSide, ExtentSide, vbKeyPointExtent, pKeyPointObj, pKeyPointFlags).

        Args:
            center_x, center_y, center_z: Center of the round end where the cut starts (meters)
            radius: Cylinder radius (meters)
            height: Cylinder/cut depth (meters), from there along the plane's normal
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and cutout info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "cylinder_cutout",
                "center": [center_x, center_y, center_z],
                "radius": radius,
                "height": height,
            }
            point = (center_x, center_y, center_z)
            if self._has_history(doc) or self._is_sheet(doc):
                return self._cut_as_step(
                    doc,
                    reply,
                    lambda: self._round_step(doc, plane_index, True, point, radius, height),
                )
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            # CylinderFeatures belongs to Model, not to the Models collection.
            cyl_features = com_get(models.Item(1), "CylinderFeatures")

            if cyl_features is None:
                return {"error": "CylinderFeatures collection not accessible"}

            with self._plane_at(doc, plane_index, point) as (plane, _):
                cyl_features.AddCutoutByCenterAndRadius(
                    center_x,
                    center_y,
                    center_z,
                    radius,
                    height,  # dDepth
                    plane,  # pPlane
                    DirectionConstants.igLeft,  # ProfileSide (igLeft = inside profile = hole)
                    DirectionConstants.igRight,  # ExtentSide
                    False,  # vbKeyPointExtent
                    None,  # pKeyPointObj
                    0,  # pKeyPointFlags
                )

            return reply
        except Exception as e:
            return error_result(e)

    @says_how
    def create_sphere_cutout(
        self, center_x: float, center_y: float, center_z: float, radius: float, plane_index: int = 1
    ) -> dict[str, Any]:
        """
        Create a spherical cutout (boolean subtract) primitive.

        Uses SphereFeatures.AddCutoutByCenterAndRadius.
        Requires an existing base feature to cut from.
        Type library: AddCutoutByCenterAndRadius(x, y, z, dRadius, pPlane,
        ProfileSide, ExtentSide, vbKeyPointExtent, vbCreateLiveSection,
        pKeyPointObj, pKeyPointFlags).

        Args:
            center_x, center_y, center_z: Sphere center coordinates (meters)
            radius: Sphere radius (meters)
            plane_index: Reference plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)

        Returns:
            Dict with status and cutout info
        """
        try:
            doc = self.doc_manager.get_active_document()
            reply: dict[str, Any] = {
                "status": "created",
                "type": "sphere_cutout",
                "center": [center_x, center_y, center_z],
                "radius": radius,
            }
            point = (center_x, center_y, center_z)
            if self._has_history(doc) or self._is_sheet(doc):
                return self._cut_as_step(
                    doc,
                    reply,
                    lambda: self._round_step(doc, plane_index, True, point, radius, None),
                )
            err = self._ready_for_shape(doc)
            if err:
                return err
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            # SphereFeatures belongs to Model, not to the Models collection.
            sph_features = com_get(models.Item(1), "SphereFeatures")

            if sph_features is None:
                return {"error": "SphereFeatures collection not accessible"}

            with self._plane_at(doc, plane_index, point) as (plane, _):
                sph_features.AddCutoutByCenterAndRadius(
                    center_x,
                    center_y,
                    center_z,
                    radius,
                    plane,  # pPlane
                    DirectionConstants.igLeft,  # ProfileSide (igLeft = inside profile = hole)
                    DirectionConstants.igRight,  # ExtentSide
                    False,  # vbKeyPointExtent
                    False,  # vbCreateLiveSection
                    None,  # pKeyPointObj
                    0,  # pKeyPointFlags
                )

            return reply
        except Exception as e:
            return error_result(e)
