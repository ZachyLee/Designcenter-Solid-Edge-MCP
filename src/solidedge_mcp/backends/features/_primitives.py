"""Primitive solid feature operations (box, cylinder, sphere)."""

import contextlib
from collections.abc import Iterator
from typing import Any

from solidedge_mcp.backends.errors import error_result

from ..comutil import com_get
from ..constants import (
    DirectionConstants,
    ThicknessSideConstants,
)
from ..logging import get_logger
from ..walls import plane_frame
from ._base import verify_geometry_on_creators

_logger = get_logger(__name__)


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
        side = DirectionConstants.igRight if height > 0 else DirectionConstants.igLeft
        moved = doc.RefPlanes.AddParallelByDistance(plane, abs(height), side)
        try:
            yield moved, apart
        finally:
            # A plane that stays behind does no harm, and the shape is made: no error for it.
            with contextlib.suppress(Exception):
                moved.Delete()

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
            err = self._require_synchronous(doc)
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

            return {
                "status": "created",
                "type": "box",
                "method": "by_center",
                "center": [center_x, center_y, center_z],
                "dimensions": {"length": length, "width": width, "height": height},
            }
        except Exception as e:
            return error_result(e)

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
            err = self._require_synchronous(doc)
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

            return {
                "status": "created",
                "type": "box",
                "method": "by_two_points",
                "corner1": [x1, y1, z1],
                "corner2": [x2, y2, z2],
            }
        except Exception as e:
            return error_result(e)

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
            err = self._require_synchronous(doc)
            if err:
                return err
            models = doc.Models
            top_plane = self._get_ref_plane(doc, plane_index)

            import math

            # Calculate depth from the three points
            dx = x2 - x1
            dy = y2 - y1
            depth = math.sqrt(dx * dx + dy * dy)
            if depth == 0:
                depth = 0.01  # fallback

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

            return {
                "status": "created",
                "type": "box",
                "method": "by_three_points",
                "point1": [x1, y1, z1],
                "point2": [x2, y2, z2],
                "point3": [x3, y3, z3],
            }
        except Exception as e:
            return error_result(e)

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
            err = self._require_synchronous(doc)
            if err:
                return err
            if radius <= 0 or height <= 0:
                # Solid Edge answers a zero dimension with a bare E_INVALIDARG.
                return {
                    "error": (
                        f"radius and height must be positive (got radius={radius * 1000:g} mm, "
                        f"height={height * 1000:g} mm)."
                    )
                }
            models = doc.Models

            # AddCylinderByCenterAndRadius: x, y, z, dRadius,
            # dDepth, pPlane, ExtentSide, vbKeyPointExtent,
            # pKeyPointObj, pKeyPointFlags
            point = (base_center_x, base_center_y, base_center_z)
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

            return {
                "status": "created",
                "type": "cylinder",
                "base_center": [base_center_x, base_center_y, base_center_z],
                "radius": radius,
                "height": height,
            }
        except Exception as e:
            return error_result(e)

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
            err = self._require_synchronous(doc)
            if err:
                return err
            models = doc.Models

            # AddSphereByCenterAndRadius: x, y, z, dRadius,
            # pPlane, ExtentSide, vbKeyPointExtent,
            # vbCreateLiveSection, pKeyPointObj, pKeyPointFlags
            point = (center_x, center_y, center_z)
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

            return {
                "status": "created",
                "type": "sphere",
                "center": [center_x, center_y, center_z],
                "radius": radius,
            }
        except Exception as e:
            return error_result(e)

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
            err = self._require_synchronous(doc)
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

            return {
                "status": "created",
                "type": "box_cutout",
                "method": "by_two_points",
                "corner1": [x1, y1, z1],
                "corner2": [x2, y2, z2],
            }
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
            import math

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
            err = self._require_synchronous(doc)
            if err:
                return err
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            # CylinderFeatures belongs to Model, not to the Models collection.
            cyl_features = com_get(models.Item(1), "CylinderFeatures")

            if cyl_features is None:
                return {"error": "CylinderFeatures collection not accessible"}

            with self._plane_at(doc, plane_index, (center_x, center_y, center_z)) as (plane, _):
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

            return {
                "status": "created",
                "type": "cylinder_cutout",
                "center": [center_x, center_y, center_z],
                "radius": radius,
                "height": height,
            }
        except Exception as e:
            return error_result(e)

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
            err = self._require_synchronous(doc)
            if err:
                return err
            models = doc.Models

            if models.Count == 0:
                return {"error": "No base feature exists. Create a base feature first."}

            # SphereFeatures belongs to Model, not to the Models collection.
            sph_features = com_get(models.Item(1), "SphereFeatures")

            if sph_features is None:
                return {"error": "SphereFeatures collection not accessible"}

            with self._plane_at(doc, plane_index, (center_x, center_y, center_z)) as (plane, _):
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

            return {
                "status": "created",
                "type": "sphere_cutout",
                "center": [center_x, center_y, center_z],
                "radius": radius,
            }
        except Exception as e:
            return error_result(e)
