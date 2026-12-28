"""Primitive solid creation and cutout tools."""

from typing import Any, Literal

from solidedge_mcp.backends import walls
from solidedge_mcp.backends.validation import validate_numerics
from solidedge_mcp.managers import feature_manager


def create_primitive(
    shape: Literal[
        "box_two_points", "box_center", "box_three_points", "cylinder", "sphere"
    ] = "box_two_points",
    x1: float = 0.0,
    y1: float = 0.0,
    z1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    z2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
    z3: float = 0.0,
    length: float = 0.0,
    width: float = 0.0,
    height: float = 0.0,
    radius: float = 0.0,
    depth: float = 0.0,
    plane_index: int = 1,
) -> dict[str, Any]:
    """Create a primitive solid (no sketch needed), on every part, as create_primitive_cutout does.

    All coordinates/dimensions in mm. box_two_points: (x1,y1,z1)-(x2,y2,z2)
    corners. box_center: center (x1,y1,z1) + length/width/height.
    box_three_points: three corner points. cylinder: starts at (x1,y1,z1) and goes
    height along the plane's normal, radius. sphere: center (x1,y1,z1), radius.
    box_center and box_three_points start on the plane, whatever z1 is.
    plane_index is 1-based: 1=Top/XY (normal +Z), 2=Right/YZ (+X), 3=Front/XZ (-Y).
    """
    err = validate_numerics(
        x1=x1,
        y1=y1,
        z1=z1,
        x2=x2,
        y2=y2,
        z2=z2,
        x3=x3,
        y3=y3,
        z3=z3,
        length=length,
        width=width,
        height=height,
        radius=radius,
        depth=depth,
    )
    if err:
        return err
    match shape:
        case "box_two_points":
            return feature_manager.create_box_by_two_points(
                x1=x1, y1=y1, z1=z1, x2=x2, y2=y2, z2=z2, plane_index=plane_index
            )
        case "box_center":
            return feature_manager.create_box_by_center(
                center_x=x1,
                center_y=y1,
                center_z=z1,
                length=length,
                width=width,
                height=height,
                plane_index=plane_index,
            )
        case "box_three_points":
            return feature_manager.create_box_by_three_points(
                x1=x1,
                y1=y1,
                z1=z1,
                x2=x2,
                y2=y2,
                z2=z2,
                x3=x3,
                y3=y3,
                z3=z3,
                plane_index=plane_index,
            )
        case "cylinder":
            # A cylinder's axial length is "height" to most callers; "depth" is
            # accepted too because that is what the COM parameter is called.
            return feature_manager.create_cylinder(
                base_center_x=x1,
                base_center_y=y1,
                base_center_z=z1,
                radius=radius,
                height=height or depth,
                plane_index=plane_index,
            )
        case "sphere":
            return feature_manager.create_sphere(
                center_x=x1, center_y=y1, center_z=z1, radius=radius, plane_index=plane_index
            )
        case _:
            return {"error": f"Unknown shape: {shape}"}


def create_primitive_cutout(
    shape: Literal["box", "cylinder", "sphere"] = "box",
    x1: float = 0.0,
    y1: float = 0.0,
    z1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    z2: float = 0.0,
    radius: float = 0.0,
    height: float = 0.0,
    plane_index: int = 1,
    allow_thin_wall: bool = False,
) -> dict[str, Any]:
    """Create a primitive cutout (removes material; no sketch needed), on every part.

    A part with feature history gets it as a new step and keeps its history and sizes; an
    imported or synchronous part is changed directly. made_as in the reply says which.
    All coordinates/dimensions in mm, x,y,z in the axes of the part whatever the plane.
    box: (x1,y1,z1)-(x2,y2,z2) corners. cylinder: starts at (x1,y1,z1) and goes height along
    the plane's normal, radius. sphere: center, radius.
    plane_index is 1-based: 1=Top/XY (normal +Z), 2=Right/YZ (+X), 3=Front/XZ (-Y).
    A cut that would leave a wall under 1 mm, or a cylinder that would break into another
    face, is not made and the reply is a question for the user (wall_left, what it is next
    to). A box or ball that runs out at a side is cut without a question.
    allow_thin_wall=true goes on: only when the user said so, knowing how thin it gets.
    """
    err = validate_numerics(
        x1=x1,
        y1=y1,
        z1=z1,
        x2=x2,
        y2=y2,
        z2=z2,
        radius=radius,
        height=height,
    )
    if err:
        return err
    match shape:
        case "box":
            corners = (x1, y1, z1, x2, y2, z2)
            if not allow_thin_wall and (
                ask := feature_manager.before_cut(walls.before_box, plane_index, *corners)
            ):
                return ask
            return feature_manager.create_box_cutout_by_two_points(
                x1=x1, y1=y1, z1=z1, x2=x2, y2=y2, z2=z2, plane_index=plane_index
            )
        case "cylinder":
            if height < 0:
                return {"error": "height goes along the plane's normal and must be positive."}
            if not allow_thin_wall and (
                ask := feature_manager.before_cut(
                    walls.before_cylinder, plane_index, (x1, y1, z1), radius, height
                )
            ):
                return ask
            return feature_manager.create_cylinder_cutout(
                center_x=x1,
                center_y=y1,
                center_z=z1,
                radius=radius,
                height=height,
                plane_index=plane_index,
            )
        case "sphere":
            if not allow_thin_wall and (
                ask := feature_manager.before_cut(walls.before_ball, (x1, y1, z1), radius)
            ):
                return ask
            return feature_manager.create_sphere_cutout(
                center_x=x1, center_y=y1, center_z=z1, radius=radius, plane_index=plane_index
            )
        case _:
            return {"error": f"Unknown shape: {shape}"}
