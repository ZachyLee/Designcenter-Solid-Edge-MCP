"""Hole creation tools."""

from typing import Any, Literal

from solidedge_mcp.backends import walls
from solidedge_mcp.backends.validation import validate_numerics
from solidedge_mcp.managers import feature_manager


def create_hole(
    method: Literal[
        "finite",
        "through_all",
        "from_to",
        "through_next",
        "sync",
        "finite_ex",
        "from_to_ex",
        "through_next_ex",
        "through_all_ex",
        "sync_ex",
        "multi_body",
        "sync_multi_body",
    ] = "finite",
    x: float = 0.0,
    y: float = 0.0,
    diameter: float = 0.0,
    depth: float = 0.0,
    direction: Literal["Normal", "Reverse"] = "Normal",
    plane_index: int = 1,
    from_plane_index: int = 0,
    to_plane_index: int = 0,
    allow_thin_wall: bool = False,
) -> dict[str, Any]:
    """Create a hole at (x, y) on a reference plane.

    All lengths in mm. depth: finite*, sync*, multi_body. plane_index is
    1-based (1=Top/XY, 2=Right/YZ, 3=Front/XZ; ignored by finite/from_to*).
    from/to_plane_index: required for from_to/from_to_ex; 1-based.
    When the change would leave a wall under 1 mm, or break into another face, nothing
    changes and the reply is a question for the user (wall_left, what it is next to).
    allow_thin_wall=true goes on: only when the user said so, knowing how thin it gets.
    """
    err = validate_numerics(x=x, y=y, diameter=diameter, depth=depth)
    if err:
        return err
    if not allow_thin_wall and (
        ask := feature_manager.before_cut(
            walls.before_hole,
            from_plane_index or plane_index,
            x,
            y,
            diameter / 2,
            "Both" if from_plane_index else direction,
            0.0 if "through" in method or from_plane_index else depth,
        )
    ):
        return ask
    match method:
        case "finite":
            return feature_manager.create_hole(
                x=x,
                y=y,
                diameter=diameter,
                depth=depth,
                plane_index=plane_index,
                direction=direction,
            )
        case "through_all":
            return feature_manager.create_hole_through_all(
                x=x, y=y, diameter=diameter, plane_index=plane_index, direction=direction
            )
        case "from_to":
            return feature_manager.create_hole_from_to(
                x=x,
                y=y,
                diameter=diameter,
                from_plane_index=from_plane_index,
                to_plane_index=to_plane_index,
            )
        case "through_next":
            return feature_manager.create_hole_through_next(
                x=x, y=y, diameter=diameter, direction=direction, plane_index=plane_index
            )
        case "sync":
            return feature_manager.create_hole_sync(
                x=x, y=y, diameter=diameter, depth=depth, plane_index=plane_index
            )
        case "finite_ex":
            return feature_manager.create_hole_finite_ex(
                x=x,
                y=y,
                diameter=diameter,
                depth=depth,
                direction=direction,
                plane_index=plane_index,
            )
        case "from_to_ex":
            return feature_manager.create_hole_from_to_ex(
                x=x,
                y=y,
                diameter=diameter,
                from_plane_index=from_plane_index,
                to_plane_index=to_plane_index,
            )
        case "through_next_ex":
            return feature_manager.create_hole_through_next_ex(
                x=x, y=y, diameter=diameter, direction=direction, plane_index=plane_index
            )
        case "through_all_ex":
            return feature_manager.create_hole_through_all_ex(
                x=x, y=y, diameter=diameter, plane_index=plane_index
            )
        case "sync_ex":
            return feature_manager.create_hole_sync_ex(
                x=x, y=y, diameter=diameter, depth=depth, plane_index=plane_index
            )
        case "multi_body":
            return feature_manager.create_hole_multi_body(
                x=x,
                y=y,
                diameter=diameter,
                depth=depth,
                plane_index=plane_index,
                direction=direction,
            )
        case "sync_multi_body":
            return feature_manager.create_hole_sync_multi_body(
                x=x, y=y, diameter=diameter, depth=depth, plane_index=plane_index
            )
        case _:
            return {"error": f"Unknown method: {method}"}
