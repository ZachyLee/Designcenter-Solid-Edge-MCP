"""Sketching tools for Solid Edge MCP."""

from typing import Any, Literal

from solidedge_mcp.backends.validation import validate_numerics
from solidedge_mcp.managers import feature_manager, sketch_manager
from solidedge_mcp.tools._registry import register_tool

SketchElementType = Literal["line", "circle", "arc", "ellipse", "spline"]

# === Composite: manage_sketch ===


def manage_sketch(
    action: Literal[
        "create",
        "close",
        "create_on_plane",
        "set_axis",
        "set_visibility",
        "get_geometry",
        "read_feature",
        "edit_feature",
    ] = "create",
    plane: Literal["Top", "Front", "Right", "XY", "XZ", "YZ"] = "Top",
    plane_index: int = 1,
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    visible: bool = False,
    closed: bool = True,
    feature_name: str = "",
    changes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create, close, or configure the active 2D sketch, or change a finished feature's.

    create: on named plane (Top=XY, Right=YZ, Front=XZ).
    create_on_plane: 1-based plane_index (1=Top/XY, 2=Right/YZ, 3=Front/XZ,
    4+ = user planes). close: finish the profile; closed=True validates a
    closed region (needed for solids) and returns 'validation_code' (0=clean).
    set_axis: revolve axis from (x1,y1) to (x2,y2) in mm.
    set_visibility: visible. get_geometry: ordered element list.
    read_feature: lines, arcs and circles in the sketch of feature_name.
    edit_feature: change that sketch and rebuild the part. THE way to change a
    size of a part that was built from features: do not add a feature on top.
    changes, all in one call, mm in sketch coordinates as read_feature gives
    them: {"at":[x,y],"to":[x,y]} moves a corner (every line and arc that ends
    there) or a centre; {"at":[x,y],"radius":r} sets the circle with its centre
    there (add "old_radius" when several share it). An arc follows its ends and
    stays smooth at an end that did not move; for another bend, move its centre
    too. When the part can not follow, the old sketch is put back. undo_redo
    does not know this step: take it back with the opposite changes.
    """
    err = validate_numerics(x1=x1, y1=y1, x2=x2, y2=y2)
    if err:
        return err
    match action:
        case "create":
            return sketch_manager.create_sketch(plane=plane)
        case "close":
            return sketch_manager.close_sketch(closed=closed)
        case "create_on_plane":
            return sketch_manager.create_sketch_on_plane_index(plane_index=plane_index)
        case "set_axis":
            return sketch_manager.set_axis_of_revolution(x1=x1, y1=y1, x2=x2, y2=y2)
        case "set_visibility":
            return sketch_manager.hide_profile(visible=visible)
        case "get_geometry":
            return sketch_manager.get_ordered_geometry()
        case "read_feature":
            return feature_manager.read_feature_sketch(feature_name=feature_name)
        case "edit_feature":
            return feature_manager.edit_feature_sketch(
                feature_name=feature_name, changes=changes or []
            )
        case _:
            return {"error": f"Unknown action: {action}"}


# === Composite: draw ===


def draw(
    shape: Literal[
        "line",
        "circle",
        "rectangle",
        "arc",
        "polygon",
        "ellipse",
        "spline",
        "arc_3pt",
        "circle_2pt",
        "circle_3pt",
        "point",
        "construction_line",
    ] = "line",
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
    center_x: float = 0.0,
    center_y: float = 0.0,
    radius: float = 0.0,
    major_radius: float = 0.0,
    minor_radius: float = 0.0,
    start_angle: float = 0.0,
    end_angle: float = 360.0,
    angle: float = 0.0,
    sides: int = 6,
    points: list[list[float]] | None = None,
    x: float = 0.0,
    y: float = 0.0,
) -> dict[str, Any]:
    """Draw one element in the active sketch. Lengths in mm; angles in degrees.

    line/construction_line/rectangle/circle_2pt: (x1,y1)-(x2,y2).
    circle: center_x/y + radius. arc: center + radius + start/end_angle.
    polygon: center + radius + sides. ellipse: center + major/minor_radius + angle.
    spline: points [[x,y],...]. arc_3pt: (x1,y1) start, (x2,y2) a point the arc
    passes through, (x3,y3) end. circle_3pt: three points. point: x,y.
    """
    err = validate_numerics(
        x1=x1,
        y1=y1,
        x2=x2,
        y2=y2,
        x3=x3,
        y3=y3,
        center_x=center_x,
        center_y=center_y,
        radius=radius,
        major_radius=major_radius,
        minor_radius=minor_radius,
        start_angle=start_angle,
        end_angle=end_angle,
        angle=angle,
        x=x,
        y=y,
    )
    if err:
        return err
    match shape:
        case "line":
            return sketch_manager.draw_line(x1=x1, y1=y1, x2=x2, y2=y2)
        case "circle":
            return sketch_manager.draw_circle(center_x=center_x, center_y=center_y, radius=radius)
        case "rectangle":
            return sketch_manager.draw_rectangle(x1=x1, y1=y1, x2=x2, y2=y2)
        case "arc":
            return sketch_manager.draw_arc(
                center_x=center_x,
                center_y=center_y,
                radius=radius,
                start_angle=start_angle,
                end_angle=end_angle,
            )
        case "polygon":
            return sketch_manager.draw_polygon(
                center_x=center_x, center_y=center_y, radius=radius, sides=sides
            )
        case "ellipse":
            return sketch_manager.draw_ellipse(
                center_x=center_x,
                center_y=center_y,
                major_radius=major_radius,
                minor_radius=minor_radius,
                angle=angle,
            )
        case "spline":
            return sketch_manager.draw_spline(points=points or [])
        case "arc_3pt":
            return sketch_manager.draw_arc_by_3_points(
                start_x=x1, start_y=y1, along_x=x2, along_y=y2, end_x=x3, end_y=y3
            )
        case "circle_2pt":
            return sketch_manager.draw_circle_by_2_points(x1=x1, y1=y1, x2=x2, y2=y2)
        case "circle_3pt":
            return sketch_manager.draw_circle_by_3_points(x1=x1, y1=y1, x2=x2, y2=y2, x3=x3, y3=y3)
        case "point":
            return sketch_manager.draw_point(x=x, y=y)
        case "construction_line":
            return sketch_manager.draw_construction_line(x1=x1, y1=y1, x2=x2, y2=y2)
        case _:
            return {"error": f"Unknown shape: {shape}"}


# === Composite: sketch_modify (common operations) ===


def sketch_modify(
    action: Literal["fillet", "chamfer", "offset", "rotate", "scale", "mirror", "paste"],
    radius: float = 0.0,
    distance: float = 0.0,
    center_x: float = 0.0,
    center_y: float = 0.0,
    angle_degrees: float = 0.0,
    scale_factor: float = 1.0,
    axis: Literal["X", "Y"] = "X",
) -> dict[str, Any]:
    """Modify all geometry in the active sketch. Lengths in mm.

    fillet: radius. chamfer/offset: distance. rotate: center_x/y + angle_degrees.
    scale: center_x/y + scale_factor. mirror: axis X or Y (adds mirrored copies).
    paste: paste clipboard geometry.
    """
    err = validate_numerics(
        radius=radius,
        distance=distance,
        center_x=center_x,
        center_y=center_y,
        angle_degrees=angle_degrees,
        scale_factor=scale_factor,
    )
    if err:
        return err
    match action:
        case "fillet":
            return sketch_manager.sketch_fillet(radius=radius)
        case "chamfer":
            return sketch_manager.sketch_chamfer(distance=distance)
        case "offset":
            return sketch_manager.sketch_offset(distance=distance)
        case "rotate":
            return sketch_manager.sketch_rotate(
                center_x=center_x, center_y=center_y, angle_degrees=angle_degrees
            )
        case "scale":
            return sketch_manager.sketch_scale(
                center_x=center_x, center_y=center_y, scale_factor=scale_factor
            )
        case "mirror":
            return sketch_manager.sketch_mirror(axis=axis)
        case "paste":
            return sketch_manager.sketch_paste()
        case _:
            return {"error": f"Unknown action: {action}"}


# === Composite: sketch_advanced_modify (specialized operations) ===


def sketch_advanced_modify(
    action: Literal["mirror_spline", "offset_2d", "clean"],
    axis_x1: float = 0.0,
    axis_y1: float = 0.0,
    axis_x2: float = 0.0,
    axis_y2: float = 0.0,
    copy: bool = True,
    offset_side_x: float = 0.0,
    offset_side_y: float = 0.0,
    offset_distance: float = 0.0,
    clean_points: bool = True,
    clean_splines: bool = True,
    clean_identical: bool = True,
    clean_small: bool = True,
    small_tolerance: float = 0.0001,
) -> dict[str, Any]:
    """Specialized sketch operations. Lengths in mm.

    mirror_spline: axis (axis_x1,axis_y1)-(axis_x2,axis_y2); copy keeps original.
    offset_2d: offset toward point (offset_side_x, offset_side_y) by offset_distance.
    clean: delete stray points/splines/duplicates/tiny elements (< small_tolerance)
    per the clean_* flags.
    """
    err = validate_numerics(
        axis_x1=axis_x1,
        axis_y1=axis_y1,
        axis_x2=axis_x2,
        axis_y2=axis_y2,
        offset_side_x=offset_side_x,
        offset_side_y=offset_side_y,
        offset_distance=offset_distance,
        small_tolerance=small_tolerance,
    )
    if err:
        return err
    match action:
        case "mirror_spline":
            return sketch_manager.mirror_spline(
                axis_x1=axis_x1, axis_y1=axis_y1, axis_x2=axis_x2, axis_y2=axis_y2, copy=copy
            )
        case "offset_2d":
            return sketch_manager.offset_sketch_2d(
                offset_side_x=offset_side_x,
                offset_side_y=offset_side_y,
                offset_distance=offset_distance,
            )
        case "clean":
            return sketch_manager.clean_sketch_geometry(
                clean_points=clean_points,
                clean_splines=clean_splines,
                clean_identical=clean_identical,
                clean_small=clean_small,
                small_tolerance=small_tolerance,
            )
        case _:
            return {"error": f"Unknown action: {action}"}


# === Composite: sketch_constraint ===


def sketch_constraint(
    type: Literal["geometric", "keypoint"] = "geometric",
    constraint_type: Literal[
        "Horizontal",
        "Vertical",
        "Parallel",
        "Perpendicular",
        "Equal",
        "Concentric",
        "Tangent",
    ] = "Horizontal",
    elements: list[list[str | int]] | None = None,
    element1_type: SketchElementType = "line",
    element1_index: int = 0,
    keypoint1: int = 0,
    element2_type: SketchElementType = "line",
    element2_index: int = 0,
    keypoint2: int = 0,
) -> dict[str, Any]:
    """Add a 2D relation in the active sketch. Element indices are 1-BASED.

    geometric: constraint_type plus the elements to relate, named either as
    elements=[["line", 1], ["line", 2]] or as element1_type/element1_index and
    element2_type/element2_index. Type is line/circle/arc/ellipse/spline.
    Horizontal/Vertical take one element, the rest take two.
    keypoint: weld element1 keypoint1 to element2 keypoint2. Keypoints are
    0=start, 1=end, 2=midpoint (lines/arcs); 0=center (circles).
    """
    match type:
        case "geometric":
            # The element1_*/element2_* parameters used to be read only by the
            # keypoint branch, so naming elements that way here silently sent
            # an empty list and the call failed asking for elements it had
            # been given. Both spellings now work.
            pairs: list[list[str | int]] = list(elements) if elements else []
            if not pairs:
                if element1_index:
                    pairs.append([element1_type, element1_index])
                if element2_index:
                    pairs.append([element2_type, element2_index])
            return sketch_manager.add_constraint(constraint_type=constraint_type, elements=pairs)
        case "keypoint":
            return sketch_manager.add_keypoint_constraint(
                element1_type=element1_type,
                element1_index=element1_index,
                keypoint1=keypoint1,
                element2_type=element2_type,
                element2_index=element2_index,
                keypoint2=keypoint2,
            )
        case _:
            return {"error": f"Unknown constraint type: {type}"}


# === Composite: sketch_project ===


def sketch_project(
    source: Literal[
        "edge",
        "include_edge",
        "ref_plane",
        "silhouette",
        "region_faces",
        "chain",
        "to_curve",
    ],
    face_index: int = 0,
    edge_index: int = 0,
    plane_index: int = 1,
    face_indices: list[int] | None = None,
    x: float = 0.0,
    y: float = 0.0,
    tolerance: float = 0.001,
) -> dict[str, Any]:
    """Bring external geometry into the active sketch.

    edge/include_edge: 0-based face_index + edge_index. ref_plane: 1-based
    plane_index (1=Top/XY, 2=Right/YZ, 3=Front/XZ). silhouette: body outline.
    region_faces: 0-based face_indices. chain: pick a chain near (x,y) within
    tolerance (mm). to_curve: convert included geometry to curves.
    """
    err = validate_numerics(x=x, y=y, tolerance=tolerance)
    if err:
        return err
    match source:
        case "edge":
            return sketch_manager.project_edge(face_index=face_index, edge_index=edge_index)
        case "include_edge":
            return sketch_manager.include_edge(face_index=face_index, edge_index=edge_index)
        case "ref_plane":
            return sketch_manager.project_ref_plane(plane_index=plane_index)
        case "silhouette":
            return sketch_manager.project_silhouette_edges()
        case "region_faces":
            return sketch_manager.include_region_faces(face_indices=face_indices or [])
        case "chain":
            return sketch_manager.chain_locate(x=x, y=y, tolerance=tolerance)
        case "to_curve":
            return sketch_manager.convert_to_curve()
        case _:
            return {"error": f"Unknown source: {source}"}


# === Registration ===


# === draw_3d_line ===


def draw_3d_line(
    x1: float = 0.0,
    y1: float = 0.0,
    z1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    z2: float = 0.0,
    new_sketch: bool = False,
) -> dict[str, Any]:
    """Draw a 3D sketch line (mm) in the active part or assembly.

    Lines accumulate in the document's active 3D sketch (new_sketch=true
    starts another) and are the paths structural_frame runs along, named by
    the 0-based index this returns.
    """
    err = validate_numerics(x1=x1, y1=y1, z1=z1, x2=x2, y2=y2, z2=z2)
    if err:
        return err
    return sketch_manager.draw_line_3d(x1, y1, z1, x2, y2, z2, new_sketch=new_sketch)


# === draw_profile ===


def draw_profile(
    start: list[float],
    segments: list[dict[str, Any]],
    closed: bool = True,
    units: Literal["mm"] = "mm",
    winding: Literal["ccw", "as_given"] = "ccw",
) -> dict[str, Any]:
    """Draw a whole connected outline in the active sketch in ONE call.

    start: [x, y]. segments continue from the previous end point, in order:
    {"to":[x,y]} line; {"to":[x,y],"through":[x,y]} arc through a point on it;
    {"to":[x,y],"center":[x,y],"ccw":true} arc about a centre (ccw default).
    closed=true joins the last point back to start. Coordinates in mm, as
    every other tool (units is always 'mm'; it is kept so that earlier calls
    still work). Validated completely before drawing: a bad segment draws
    nothing. A closed loop is made counter-clockwise (reported as
    reversed_to_ccw) so a cutout removes the inside; winding='as_given'
    keeps the order. Replies with element counts and enclosed_area_mm2.
    Example: start=[0,0], segments=[{"to":[40,0]},{"to":[40,20]},
    {"to":[0,20],"through":[20,30]}] is a 40x20 box with an arched top.
    """
    return sketch_manager.draw_profile(
        start=start, segments=segments, closed=closed, units=units, winding=winding
    )


def register(mcp: Any) -> None:
    """Register sketching tools with the MCP server."""
    tags = {"sketch"}
    register_tool(mcp, manage_sketch, tags=tags)
    register_tool(mcp, draw, tags=tags)
    register_tool(mcp, draw_profile, tags=tags)
    register_tool(mcp, sketch_modify, tags=tags)
    register_tool(mcp, sketch_advanced_modify, tags=tags, destructive=True)
    register_tool(mcp, sketch_constraint, tags=tags)
    register_tool(mcp, sketch_project, tags=tags)
    register_tool(mcp, draw_3d_line, tags=tags)
