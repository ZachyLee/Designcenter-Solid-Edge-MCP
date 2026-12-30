"""Transform operations for assembly components."""

import math
from typing import Any

from solidedge_mcp.backends.errors import error_result

from .. import arrange, gaps, screws
from .. import placement_undo as _placement_undo
from ..logging import get_logger

_logger = get_logger(__name__)

_NAMED = 20
_HELD = (
    "The part did not move: it is there already, or its relations (mates) to other parts hold "
    "it. manage_relation 'list' shows them."
)
_ALONG = (
    "These parts are linked to it by relations (mates), so Solid Edge moved them too. Tell the "
    "user. One undo puts them all back. Not checked: whether they now run into others "
    "(query_component, property interference, with no component_index)."
)


class TransformsMixin:
    """Mixin providing component transform/move/rotate methods."""

    def screw_access(self, places: Any, moved: dict[str, Any]) -> dict[str, Any]:
        """For the reply of a move: the screws it blocked. ``places``: its undo record."""
        return screws.after_move(self.doc_manager.get_active_document(), places, moved)

    def moved_along(self, moved: dict[str, Any]) -> dict[str, Any]:
        """For the reply of a move: the other parts that Solid Edge moved with this one."""
        path = moved.get("path") or [moved.get("component_index", moved.get("component"))]
        others = _placement_undo.went_along(path[-1])
        if others is None:
            return {"error": _HELD}
        if not others:
            return {}
        reply: dict[str, Any] = {}
        if above := path[:-1]:  # there a part has another number than in its own file
            seen = gaps._chain(self.doc_manager.get_active_document(), above)[-1].SubOccurrences
            numbers = {str(seen.Item(at + 1).Name): at for at in range(seen.Count)}
            others = [(numbers[name], name, way) for _, name, way in others]
        else:
            reply["changed_components"] = [path[0], *(at for at, _, _ in others)]
        return {
            **reply,
            "moved_along": [
                {"name": name, "path": [*above, at], "distance": way}
                for at, name, way in others[:_NAMED]
            ],
            "moved_along_count": len(others),
            "moved_along_note": _ALONG,
        }

    def update_component_position(
        self, component_index: int, x: float, y: float, z: float
    ) -> dict[str, Any]:
        """
        Update a component's position using a transformation matrix.

        Args:
            component_index: 0-based index of the component
            x, y, z: New position coordinates (meters)

        Returns:
            Dict with status
        """
        try:
            _logger.info(f"Updating component position: index={component_index}, pos=({x},{y},{z})")
            doc = self.doc_manager.get_active_document()
            occurrences = doc.Occurrences

            if component_index < 0 or component_index >= occurrences.Count:
                return {"error": f"Invalid component index: {component_index}"}

            occurrence = occurrences.Item(component_index + 1)

            # Get current matrix to preserve rotation
            try:
                current = self._get_occurrence_matrix(occurrence)
                # Update translation (indices 12, 13, 14 in row-major 4x4)
                current[12] = x
                current[13] = y
                current[14] = z
                # PutMatrix(Matrix as SAFEARRAY(VT_R8)*, Replace as VT_BOOL)
                _placement_undo.remember(doc, occurrence)
                occurrence.PutMatrix(current, True)
                return {
                    "status": "position_updated",
                    "component": component_index,
                    "position": [x, y, z],
                }
            except Exception as e:
                return {
                    "error": f"Could not update position: {e}",
                    "note": "Position update may not be available for grounded components",
                }
        except Exception as e:
            _logger.error(f"Failed to update component position: {e}")
            return error_result(e)

    def occurrence_move(
        self, component_index: int, dx: float, dy: float, dz: float
    ) -> dict[str, Any]:
        """
        Move a component by a relative delta.

        Uses Occurrence.Move(DeltaX, DeltaY, DeltaZ) for relative translation.

        Args:
            component_index: 0-based index of the component
            dx: X translation in meters
            dy: Y translation in meters
            dz: Z translation in meters

        Returns:
            Dict with status
        """
        try:
            _logger.info(f"Moving component: index={component_index}, delta=({dx},{dy},{dz})")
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
            _placement_undo.remember(doc, occurrence)
            occurrence.Move(dx, dy, dz)

            return {"status": "moved", "component_index": component_index, "delta": [dx, dy, dz]}
        except Exception as e:
            _logger.error(f"Failed to move component: {e}")
            return error_result(e)

    def place_nested(
        self, path: list[int], to: tuple[float, float, float], relative: bool
    ) -> dict[str, Any]:
        """Move a part inside a subassembly by ``to``, or put its origin there (meters)."""

        def place(matrix: list[float]) -> list[float]:
            start = matrix[12:15] if relative else (0.0, 0.0, 0.0)
            return [*matrix[:12], *(a + b for a, b in zip(start, to, strict=True)), matrix[15]]

        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            moved = arrange.place_nested(doc, path, place)
            return {**moved, "status": "moved", "delta" if relative else "origin": list(to)}
        except Exception as e:
            _logger.error(f"Failed to move a part inside a subassembly: {e}")
            return error_result(e)

    def move_until_hit(
        self, component_index: int, dx: float, dy: float, dz: float, ignore: list[int] | None = None
    ) -> dict[str, Any]:
        """Move a component along (dx, dy, dz) in metres, at most that far, until it touches."""
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return gaps.move_until_hit(doc, component_index, (dx, dy, dz), ignore)
        except Exception as e:
            _logger.error(f"Failed to move component until it hits: {e}")
            return error_result(e)

    def occurrence_rotate(
        self,
        component_index: int,
        axis_x1: float,
        axis_y1: float,
        axis_z1: float,
        axis_x2: float,
        axis_y2: float,
        axis_z2: float,
        angle: float,
        until_hit: bool = False,
        ignore: list[int] | None = None,
        path: list[int] | None = None,
    ) -> dict[str, Any]:
        """Turn a component about the axis from point 1 to point 2 (meters), angle in degrees.

        until_hit: only until it touches another part. ignore: the components to pass by.
        path: a part inside a subassembly, instead of component_index.
        """
        try:
            doc = self.doc_manager.get_active_document()
            if not path:
                _, occurrence, err = self._validate_occurrence_index(doc, component_index)
                if err:
                    return err
            start, end = (axis_x1, axis_y1, axis_z1), (axis_x2, axis_y2, axis_z2)
            length = math.dist(start, end)
            if length == 0:
                return {"error": "The two points of the axis are the same: they give no axis."}
            axis = tuple((b - a) / length for a, b in zip(start, end, strict=True))
            assert len(axis) == 3
            if path:
                turned = arrange.place_nested(
                    doc, path, lambda was: gaps.turned(was, start, axis, math.radians(angle))
                )
                return {
                    **turned,
                    "status": "rotated",
                    "axis": [list(start), list(end)],
                    "angle_degrees": angle,
                }
            if until_hit:
                return gaps.turn_until_hit(
                    doc, component_index, start, axis, math.radians(angle), ignore
                )
            if _placement_undo.is_linked(occurrence):
                return arrange.turn_linked(doc, component_index, start, axis, math.radians(angle))
            _placement_undo.remember(doc, occurrence)
            occurrence.Rotate(*start, *end, math.radians(angle))
            return {
                "status": "rotated",
                "component_index": component_index,
                "axis": [list(start), list(end)],
                "angle_degrees": angle,
            }
        except Exception as e:
            _logger.error(f"Failed to rotate component: {e}")
            return error_result(e)

    def set_component_transform(
        self,
        component_index: int,
        origin_x: float,
        origin_y: float,
        origin_z: float,
        angle_x: float,
        angle_y: float,
        angle_z: float,
    ) -> dict[str, Any]:
        """
        Set a component's full transform (position + rotation).

        Uses Occurrence.PutTransform(OriginX, OriginY, OriginZ, AngleX, AngleY, AngleZ).
        Angles are in degrees (converted to radians internally).

        Args:
            component_index: 0-based index of the component
            origin_x: X position in meters
            origin_y: Y position in meters
            origin_z: Z position in meters
            angle_x: Rotation around X axis in degrees
            angle_y: Rotation around Y axis in degrees
            angle_z: Rotation around Z axis in degrees

        Returns:
            Dict with status
        """
        try:
            import math

            _logger.info(f"Setting component transform: index={component_index}")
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
            ax_rad = math.radians(angle_x)
            ay_rad = math.radians(angle_y)
            az_rad = math.radians(angle_z)
            _placement_undo.remember(doc, occurrence)
            occurrence.PutTransform(origin_x, origin_y, origin_z, ax_rad, ay_rad, az_rad)

            return {
                "status": "updated",
                "component_index": component_index,
                "origin": [origin_x, origin_y, origin_z],
                "angles_degrees": [angle_x, angle_y, angle_z],
            }
        except Exception as e:
            _logger.error(f"Failed to set component transform: {e}")
            return error_result(e)

    def set_component_origin(
        self, component_index: int, x: float, y: float, z: float
    ) -> dict[str, Any]:
        """
        Set a component's origin (position only, no rotation change).

        Uses Occurrence.PutOrigin(OriginX, OriginY, OriginZ).

        Args:
            component_index: 0-based index of the component
            x: X position in meters
            y: Y position in meters
            z: Z position in meters

        Returns:
            Dict with status
        """
        try:
            _logger.info(f"Setting component origin: index={component_index}, pos=({x},{y},{z})")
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
            _placement_undo.remember(doc, occurrence)
            occurrence.PutOrigin(x, y, z)

            return {"status": "updated", "component_index": component_index, "origin": [x, y, z]}
        except Exception as e:
            _logger.error(f"Failed to set component origin: {e}")
            return error_result(e)

    def mirror_component(
        self, component_index: int, plane_index: int, offset: float = 0.0
    ) -> dict[str, Any]:
        """Add a mirrored copy of a component.

        Args:
            component_index: 0-based index of the component
            plane_index: 1-based base plane (1=Top/XY, 2=Right/YZ, 3=Front/XZ)
            offset: Where the plane is along its axis (meters)
        """
        try:
            doc = self.doc_manager.get_active_document()
            err = self._require_assembly(doc)
            if err:
                return err
            return arrange.mirror(doc, component_index, plane_index, offset)
        except Exception as e:
            return error_result(e)

    def put_transform_euler(
        self,
        component_index: int,
        x: float,
        y: float,
        z: float,
        rx: float,
        ry: float,
        rz: float,
    ) -> dict[str, Any]:
        """
        Set a component's transform using Euler angles.

        Uses occurrence.PutTransform(x, y, z, rx_rad, ry_rad, rz_rad).
        Angles are in degrees (converted to radians internally).

        Args:
            component_index: 0-based index of the component
            x: X position in meters
            y: Y position in meters
            z: Z position in meters
            rx: Rotation around X axis in degrees
            ry: Rotation around Y axis in degrees
            rz: Rotation around Z axis in degrees

        Returns:
            Dict with status
        """
        try:
            _logger.info(f"Setting Euler transform: index={component_index}")
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            rx_rad = math.radians(rx)
            ry_rad = math.radians(ry)
            rz_rad = math.radians(rz)
            _placement_undo.remember(doc, occurrence)
            occurrence.PutTransform(x, y, z, rx_rad, ry_rad, rz_rad)

            return {
                "status": "updated",
                "component_index": component_index,
                "position": [x, y, z],
                "angles_degrees": [rx, ry, rz],
            }
        except Exception as e:
            _logger.error(f"Failed to set Euler transform: {e}")
            return error_result(e)

    def put_origin(
        self,
        component_index: int,
        x: float,
        y: float,
        z: float,
    ) -> dict[str, Any]:
        """
        Set a component's origin (position only, no rotation change).

        Uses occurrence.PutOrigin(x, y, z).

        Args:
            component_index: 0-based index of the component
            x: X position in meters
            y: Y position in meters
            z: Z position in meters

        Returns:
            Dict with status
        """
        try:
            _logger.info(f"Setting origin: index={component_index}, pos=({x},{y},{z})")
            doc = self.doc_manager.get_active_document()
            occurrences, occurrence, err = self._validate_occurrence_index(doc, component_index)
            if err:
                return err

            _placement_undo.remember(doc, occurrence)
            occurrence.PutOrigin(x, y, z)

            return {
                "status": "updated",
                "component_index": component_index,
                "origin": [x, y, z],
            }
        except Exception as e:
            _logger.error(f"Failed to set origin: {e}")
            return error_result(e)
