"""Export, drawing, and view tools for Solid Edge MCP."""

import math
from typing import Any, Literal

from solidedge_mcp.backends.validation import validate_path
from solidedge_mcp.managers import export_manager, view_manager
from solidedge_mcp.tools._registry import register_tool

# Orientation names accepted by the draft view backends (shared by every
# add_*_view / set_drawing_view_orientation path).
DrawingViewOrientation = Literal[
    "Front", "Back", "Top", "Bottom", "Right", "Left", "Isometric", "Iso"
]
# Render modes accepted by ViewModel.set_display_mode and
# DrawingViews.set_drawing_view_display_mode.
RenderMode = Literal["Wireframe", "HiddenEdgesVisible", "Shaded", "ShadedWithEdges"]

# ================================================================
# Group 47: export_file (8 → 1)
# ================================================================


def export_file(
    format: Literal[
        "step",
        "stl",
        "iges",
        "pdf",
        "dwg",
        "dxf",
        "parasolid",
        "jt",
        "flat_dxf",
        "prc",
        "plmxml",
        "image",
        "stl_parts",
        "face_mesh",
    ] = "step",
    file_path: str = "",
    ini_file_path: str = "",
    width: int = 800,
    height: int = 600,
    overwrite: bool = False,
    part_keys: list[str] | None = None,
    edges_path: str = "",
) -> dict[str, Any]:
    """Export the active document to file_path.

    Writing over an existing file is refused unless overwrite=true: Solid Edge
    answers one with a modal prompt that blocks every later call.
    plmxml: also ini_file_path. image: screenshot at width x height pixels.
    flat_dxf: the flat pattern of a sheet metal part, made or refreshed first (a solid
    part: sheet_metal_misc, action convert, before it). pdf/dwg/dxf of a drawing: save
    the drawing as .dft first; a pdf holds all of its sheets, dwg/dxf writes one file per
    sheet (files in the reply).
    stl_parts (assembly): file_path is a folder; one mm STL per part file plus
    parts.json (every placed part: key = 0-based index path "2/0", file, stl,
    4x4 matrix with mm translation, visible, colour 0-1, exact size_mm along the
    part's own x, y, z). part_keys: save only
    those parts' files again and return their matrices, after an edit or move.
    face_mesh (assembly): one placed part (part_keys: its key) as a mm STL in the
    part's own coordinates; the 2 attribute bytes of a triangle are the index of
    its face in the reply's face_ids (for face_operation), 65535 for none. edges_path: also a
    JSON file there with every edge of the part as points in mm, with its id for create_round
    and create_chamfer (on_edges); edges_error in the reply when that could not be made.
    """
    if file_path:
        file_path, err = validate_path(file_path, must_exist=False)
        if err:
            return err
    if edges_path:
        edges_path, err = validate_path(edges_path, must_exist=False)
        if err:
            return err
    match format:
        case "step":
            return export_manager.export_step(file_path=file_path, overwrite=overwrite)
        case "stl":
            return export_manager.export_stl(file_path=file_path, overwrite=overwrite)
        case "iges":
            return export_manager.export_iges(file_path=file_path, overwrite=overwrite)
        case "pdf":
            return export_manager.export_pdf(file_path=file_path, overwrite=overwrite)
        case "dwg":
            return export_manager.export_dwg(file_path=file_path, overwrite=overwrite)
        case "dxf":
            return export_manager.export_dxf(file_path=file_path, overwrite=overwrite)
        case "parasolid":
            return export_manager.export_parasolid(file_path=file_path, overwrite=overwrite)
        case "jt":
            return export_manager.export_jt(file_path=file_path, overwrite=overwrite)
        case "flat_dxf":
            return export_manager.export_flat_dxf(file_path=file_path, overwrite=overwrite)
        case "prc":
            return export_manager.export_to_prc(file_path=file_path, overwrite=overwrite)
        case "plmxml":
            return export_manager.export_to_plmxml(
                file_path=file_path, ini_file_path=ini_file_path, overwrite=overwrite
            )
        case "stl_parts":
            return export_manager.export_part_meshes(
                folder=file_path, part_keys=part_keys, overwrite=overwrite
            )
        case "face_mesh":
            return export_manager.export_face_mesh(
                file_path=file_path,
                part_keys=part_keys,
                overwrite=overwrite,
                edges_path=edges_path,
            )
        case "image":
            return export_manager.capture_screenshot(
                file_path=file_path, width=width, height=height, overwrite=overwrite
            )
        case _:
            return {"error": f"Unknown format: {format}"}


# ================================================================
# Group 48: add_drawing_view (8 → 1)
# ================================================================


def add_drawing_view(
    type: Literal[
        "model",
        "part",
        "sheet_metal",
        "weldment",
        "assembly",
        "assembly_ex",
        "with_config",
        "projected",
        "auxiliary",
        "section",
        "broken_out",
        "detail",
        "draft",
        "by_draft_view",
    ] = "model",
    x: float | None = None,
    y: float | None = None,
    orientation: DrawingViewOrientation = "Isometric",
    scale: float | None = None,
    config: str | None = None,
    configuration: str | None = None,
    parent_view_index: int = 0,
    fold_direction: Literal["Up", "Down", "Left", "Right"] = "Up",
    cut: Literal["vertical", "horizontal"] = "vertical",
    center_x: float | None = None,
    center_y: float | None = None,
    radius: float | None = None,
    depth: float | None = None,
    target_view_index: int | None = None,
    source_view_index: int = 0,
    section_type: int = 0,
    holes: list[int] | None = None,
) -> dict[str, Any]:
    """Add a view to the active drawing. All positions are mm on the SHEET.

    Leave out x,y (the middle of the view) and it goes in line with its parent
    or to a free spot; leave out scale and it fits the other views. The reply
    says where it is (box) and warns with off_sheet or overlaps.
    model (also part/assembly/...): the linked model in an orientation;
    configuration names one of its configurations.
    projected: folded from 0-based parent_view_index in fold_direction.
    section: cuts the parent right across, vertical or horizontal, through its
    middle or through center_x (vertical) / center_y (horizontal). holes: a
    stepped cut through the middle of each of these holes instead, by number
    from query_sheet(property='holes'); pick one hole of each kind. The section
    stays in line with its parent: of a vertical cut only x counts.
    broken_out: opens a round hole in a view to show the inside: circle
    center_x/center_y/radius on the parent (default its middle), depth in mm of
    the model from the front (default half way), shown in target_view_index
    (default the parent). The view must look at the outside; no new view.
    detail: a circle on the parent, enlarged (default twice; radius default 15).
    by_draft_view: a copy of source_view_index.
    """
    match type:
        case (
            "model"
            | "part"
            | "sheet_metal"
            | "weldment"
            | "assembly"
            | "assembly_ex"
            | "with_config"
        ):
            return export_manager.add_model_drawing_view(
                x=x,
                y=y,
                orientation=orientation,
                scale=scale,
                configuration=configuration or config,
            )
        case "projected" | "auxiliary":
            return export_manager.add_projected_view(
                parent_view_index=parent_view_index, fold_direction=fold_direction, x=x, y=y
            )
        case "section":
            return export_manager.add_section_view(
                parent_view_index=parent_view_index,
                cut=cut,
                center_x=center_x,
                center_y=center_y,
                x=x,
                y=y,
                scale=scale,
                section_type=section_type,
                holes=holes,
            )
        case "broken_out":
            return export_manager.add_broken_out_section(
                parent_view_index=parent_view_index,
                center_x=center_x,
                center_y=center_y,
                radius=radius,
                depth=depth,
                target_view_index=target_view_index,
            )
        case "detail":
            return export_manager.add_detail_view(
                parent_view_index=parent_view_index,
                center_x=center_x,
                center_y=center_y,
                radius=0.015 if radius is None else radius,
                x=x,
                y=y,
                scale=scale,
            )
        case "draft":
            return export_manager.add_draft_view(
                x=0.15 if x is None else x, y=0.15 if y is None else y
            )
        case "by_draft_view":
            return export_manager.add_by_draft_view(
                source_view_index=source_view_index,
                x=0.15 if x is None else x,
                y=0.15 if y is None else y,
                scale=scale,
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 49: manage_drawing_view (12 → 1)
# ================================================================


def manage_drawing_view(
    action: Literal[
        "get_model_link",
        "show_tangent_edges",
        "set_scale",
        "delete",
        "update",
        "move",
        "show_hidden_edges",
        "set_display_mode",
        "set_orientation",
        "activate",
        "deactivate",
        "get_dimensions",
        "align",
        "update_all",
        "break",
        "unbreak",
        "set_caption",
    ],
    view_index: int = 0,
    view_index2: int = 0,
    scale: float = 1.0,
    x: float = 0.0,
    y: float = 0.0,
    show: bool = True,
    mode: RenderMode = "Wireframe",
    orientation: DrawingViewOrientation = "Front",
    align: bool = True,
    force_update: bool = True,
    direction: Literal["vertical", "horizontal"] | None = None,
    break_from: float | None = None,
    break_to: float | None = None,
    caption: str = "",
) -> dict[str, Any]:
    """Manage an existing drawing view (0-based view_index). Lengths in mm.

    show_tangent_edges/show_hidden_edges: show. set_scale: scale.
    move: the middle of the view to x,y on the sheet; views in line follow.
    set_display_mode: mode. set_orientation: orientation.
    set_caption: name the view on the sheet, such as FRONT; x,y the middle of the words
    (default under the view and its sizes, so after them); an empty caption takes it away.
    align: second view via 0-based view_index2 + align flag.
    break: shorten a long view with two break lines, vertical ones (width) or
    horizontal ones (height), leaving out break_from to break_to on the sheet
    (default the middle half); dimensions keep the true length. unbreak: undo.
    update_all: force_update (ignores view_index); replies with the rows of the
    parts lists and hole tables as they are now. delete removes the view, its
    sizes, and the cut line a section has on its parent.
    """
    match action:
        case "get_model_link":
            return export_manager.get_drawing_view_model_link(view_index=view_index)
        case "show_tangent_edges":
            return export_manager.show_tangent_edges(view_index=view_index, show=show)
        case "set_scale":
            return export_manager.set_drawing_view_scale(view_index=view_index, scale=scale)
        case "delete":
            return export_manager.delete_drawing_view(view_index=view_index)
        case "update":
            return export_manager.update_drawing_view(view_index=view_index)
        case "move":
            return export_manager.move_drawing_view(view_index=view_index, x=x, y=y)
        case "show_hidden_edges":
            return export_manager.show_hidden_edges(view_index=view_index, show=show)
        case "set_display_mode":
            return export_manager.set_drawing_view_display_mode(view_index=view_index, mode=mode)
        case "set_orientation":
            return export_manager.set_drawing_view_orientation(
                view_index=view_index, orientation=orientation
            )
        case "activate":
            return export_manager.activate_drawing_view(view_index=view_index)
        case "deactivate":
            return export_manager.deactivate_drawing_view(view_index=view_index)
        case "get_dimensions":
            return export_manager.get_drawing_view_dimensions(view_index=view_index)
        case "align":
            return export_manager.align_drawing_views(
                view_index1=view_index, view_index2=view_index2, align=align
            )
        case "update_all":
            return export_manager.update_all_views(force_update=force_update)
        case "break":
            return export_manager.break_drawing_view(
                view_index=view_index,
                direction=direction,
                break_from=break_from,
                break_to=break_to,
            )
        case "unbreak":
            return export_manager.unbreak_drawing_view(view_index=view_index)
        case "set_caption":
            return export_manager.set_view_caption(view_index=view_index, caption=caption, x=x, y=y)
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 50a: add_annotation — text annotations (4 cases)
# ================================================================


def add_annotation(
    type: Literal["text_box", "leader", "balloon", "note"],
    x: float = 0.0,
    y: float = 0.0,
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    text: str = "",
    height: float = 0.005,
    leader_x: float | None = None,
    leader_y: float | None = None,
) -> dict[str, Any]:
    """Add a text annotation to the active draft. Lengths in mm.

    text_box/note: x,y + text + height, the box height in mm, which
    Solid Edge clamps upward to fit the text (the result reports what it
    actually holds, not what you asked for).
    leader: line (x1,y1)-(x2,y2) + text.
    balloon: x,y + text, optional leader tip at leader_x/leader_y: a note that
    points at an edge, say "R6 (4x)".
    To move or delete one: manage_annotation_data.
    """
    match type:
        case "text_box":
            return export_manager.add_text_box(x=x, y=y, text=text, height=height)
        case "leader":
            return export_manager.add_leader(x1=x1, y1=y1, x2=x2, y2=y2, text=text)
        case "balloon":
            return export_manager.add_balloon(
                x=x, y=y, text=text, leader_x=leader_x, leader_y=leader_y
            )
        case "note":
            return export_manager.add_note(x=x, y=y, text=text, height=height)
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 50b: add_dimension_annotation — dimension annotations (5 cases)
# ================================================================


def add_dimension_annotation(
    type: Literal[
        "dimension",
        "overall",
        "angular_dimension",
        "radial_dimension",
        "diameter_dimension",
        "ordinate_dimension",
    ],
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
    dim_x: float | None = None,
    dim_y: float | None = None,
    center_x: float = 0.0,
    center_y: float = 0.0,
    point_x: float = 0.0,
    point_y: float = 0.0,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
    view_index: int = 0,
    direction: Literal["aligned", "horizontal", "vertical"] = "aligned",
) -> dict[str, Any]:
    """Add a dimension annotation to the active draft. All coordinates in mm.

    Points are on the SHEET, not on the model: take them from query_sheet
    (view boxes, hole middles). overall: the full width and height of the view
    at 0-based view_index, no points needed; with all that sticks out, so not
    always the thickness of a plate.

    Solid Edge dimensions attach to a drawing element, so each coordinate is
    resolved to the nearest element on the sheet, the way a mouse pick would.
    The sheet needs geometry near the point: draft 2D geometry, or a drawing
    view of a model. The result reports what each end attached to, and value is
    the true size on the model: check it.

    dimension: (x1,y1)-(x2,y2), straight, or only the horizontal or vertical
        part of it (direction). Ends snap to line ends and circle middles.
    angular_dimension: a point on each of two lines, (x1,y1) and (x3,y3);
        (x2,y2) is the vertex, recorded but derived by Solid Edge.
    radial_dimension/diameter_dimension: center_x/y + point_x/y on the curve.
    ordinate_dimension: origin_x/y + point_x/y, horizontal unless direction is
        vertical. Its text stands outside the part, and more of them with the
        same origin and direction stand in one clean row: the tidy way to size
        many places from one corner.
    dim_x/dim_y: where the middle of the text goes, on the sheet; the size line
        goes with it. Without them a horizontal, vertical or straight dimension
        goes outside its view in the first free row, and a radius or diameter to
        a free place near its curve. An angle is the one between the two picked
        sides of the lines.
    The reply says where the size stands (text_at), on_part when that is inside
    the view, and touches: what the text or the size line covers. A size that
    touches something is hard to read: move it or delete it with
    manage_annotation_data (item dimension, index dimension_index), and check
    all sizes at the end with query_sheet (dimensions).
    """
    match type:
        case "dimension":
            return export_manager.add_dimension(
                x1=x1, y1=y1, x2=x2, y2=y2, dim_x=dim_x, dim_y=dim_y, direction=direction
            )
        case "overall":
            return export_manager.add_overall_dimensions(view_index=view_index)
        case "angular_dimension":
            return export_manager.add_angular_dimension(
                x1=x1, y1=y1, x2=x2, y2=y2, x3=x3, y3=y3, dim_x=dim_x, dim_y=dim_y
            )
        case "radial_dimension":
            return export_manager.add_radial_dimension(
                center_x=center_x,
                center_y=center_y,
                point_x=point_x,
                point_y=point_y,
                dim_x=dim_x,
                dim_y=dim_y,
            )
        case "diameter_dimension":
            return export_manager.add_diameter_dimension(
                center_x=center_x,
                center_y=center_y,
                point_x=point_x,
                point_y=point_y,
                dim_x=dim_x,
                dim_y=dim_y,
            )
        case "ordinate_dimension":
            return export_manager.add_ordinate_dimension(
                origin_x=origin_x,
                origin_y=origin_y,
                point_x=point_x,
                point_y=point_y,
                dim_x=dim_x,
                dim_y=dim_y,
                direction="vertical" if direction == "vertical" else "horizontal",
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 50c: add_symbol_annotation — symbol annotations (5 cases)
# ================================================================


def add_symbol_annotation(
    type: Literal[
        "center_mark",
        "centerline",
        "surface_finish",
        "weld_symbol",
        "geometric_tolerance",
    ],
    x: float = 0.0,
    y: float = 0.0,
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    symbol_type: Literal["machined", "any", "prohibited"] = "machined",
    weld_type: Literal["fillet", "groove", "plug", "spot", "seam"] = "fillet",
    tolerance_text: str = "",
) -> dict[str, Any]:
    """Add a symbol annotation to the active draft. Positions in mm.

    center_mark: x,y. centerline: (x1,y1)-(x2,y2).
    surface_finish: x,y + symbol_type. weld_symbol: x,y + weld_type.
    geometric_tolerance: x,y + tolerance_text (feature control frame text).
    """
    match type:
        case "center_mark":
            return export_manager.add_center_mark(x=x, y=y)
        case "centerline":
            return export_manager.add_centerline(x1=x1, y1=y1, x2=x2, y2=y2)
        case "surface_finish":
            return export_manager.add_surface_finish_symbol(x=x, y=y, symbol_type=symbol_type)
        case "weld_symbol":
            return export_manager.add_weld_symbol(x=x, y=y, weld_type=weld_type)
        case "geometric_tolerance":
            return export_manager.add_geometric_tolerance(x=x, y=y, tolerance_text=tolerance_text)
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 51: add_2d_dimension (4 → 1)
# ================================================================


def add_2d_dimension(
    type: Literal["distance", "length", "radius", "angle"] = "distance",
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
    object_index: int = 0,
    object_type: Literal["circle", "arc"] = "circle",
) -> dict[str, Any]:
    """Add a 2D dimension on the active draft sheet. Lengths in mm, in sheet space.

    distance: (x1,y1)-(x2,y2). Each end attaches to the nearest element.
    angle: a point on each of two lines, (x1,y1) and (x3,y3); (x2,y2) is the
        vertex, recorded but derived by Solid Edge.
    length: 0-based object_index into the sheet Lines2d collection.
    radius: 0-based object_index into Circles2d or Arcs2d, per object_type.
    """
    match type:
        case "distance":
            return export_manager.add_distance_dimension(x1=x1, y1=y1, x2=x2, y2=y2)
        case "length":
            return export_manager.add_length_dimension(object_index=object_index)
        case "radius":
            return export_manager.add_radius_dimension_2d(
                object_index=object_index, object_type=object_type
            )
        case "angle":
            return export_manager.add_angle_dimension_2d(x1=x1, y1=y1, x2=x2, y2=y2, x3=x3, y3=y3)
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 52a: camera_control — simple view actions (9 cases)
# ================================================================


def camera_control(
    action: Literal[
        "set_orientation",
        "zoom_fit",
        "zoom_to_selection",
        "rotate",
        "pan",
        "zoom",
        "refresh",
        "begin_dynamics",
        "end_dynamics",
    ],
    view: Literal["Iso", "Top", "Front", "Right", "Bottom", "Back", "Left"] = "Iso",
    angle: float = 0.0,
    center_x: float = 0.0,
    center_y: float = 0.0,
    center_z: float = 0.0,
    axis_x: float = 0.0,
    axis_y: float = 1.0,
    axis_z: float = 0.0,
    dx: int = 0,
    dy: int = 0,
    factor: float = 1.0,
) -> dict[str, Any]:
    """Control the 3D camera/view of the active window.

    set_orientation: view. Solid Edge only has named views for Iso, Top,
    Front and Right; Bottom, Back and Left report unsupported, so reach them
    by applying the opposite view and rotating 180 degrees.
    rotate: angle in DEGREES about the axis (axis_x,axis_y,axis_z) through
    center_x/y/z (mm). pan: dx,dy pixels. zoom: factor >1 zooms in,
    <1 zooms out. begin_dynamics/end_dynamics bracket a burst of calls.
    """
    match action:
        case "set_orientation":
            return view_manager.set_view(view=view)
        case "zoom_fit":
            return view_manager.zoom_fit()
        case "zoom_to_selection":
            return view_manager.zoom_to_selection()
        case "rotate":
            # The backend (View.RotateCamera) takes radians.
            return view_manager.rotate_camera(
                angle=math.radians(angle),
                center_x=center_x,
                center_y=center_y,
                center_z=center_z,
                axis_x=axis_x,
                axis_y=axis_y,
                axis_z=axis_z,
            )
        case "pan":
            return view_manager.pan_camera(dx=dx, dy=dy)
        case "zoom":
            return view_manager.zoom_camera(factor=factor)
        case "refresh":
            return view_manager.refresh_view()
        case "begin_dynamics":
            return view_manager.begin_camera_dynamics()
        case "end_dynamics":
            return view_manager.end_camera_dynamics()
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 52b: set_camera — full camera placement
# ================================================================


def set_camera(
    eye_x: float = 0.0,
    eye_y: float = 0.0,
    eye_z: float = 1.0,
    target_x: float = 0.0,
    target_y: float = 0.0,
    target_z: float = 0.0,
    up_x: float = 0.0,
    up_y: float = 1.0,
    up_z: float = 0.0,
    perspective: bool = False,
    scale_or_angle: float = 1.0,
) -> dict[str, Any]:
    """Set the 3D camera eye, target, up vector, and projection. Lengths in mm.

    scale_or_angle is the orthographic view scale when perspective=False, or
    the perspective field-of-view angle in DEGREES when perspective=True.
    """
    return view_manager.set_camera(
        eye_x=eye_x,
        eye_y=eye_y,
        eye_z=eye_z,
        target_x=target_x,
        target_y=target_y,
        target_z=target_z,
        up_x=up_x,
        up_y=up_y,
        up_z=up_z,
        perspective=perspective,
        scale_or_angle=scale_or_angle,
    )


# ================================================================
# Group 53: display_control (4 → 1)
# ================================================================


def display_control(
    action: Literal[
        "set_mode",
        "set_background",
        "model_to_screen",
        "screen_to_model",
        "set_texture",
    ],
    mode: RenderMode = "Shaded",
    red: int = 0,
    green: int = 0,
    blue: int = 0,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
    screen_x: int = 0,
    screen_y: int = 0,
    face_index: int = 0,
    texture_name: str = "",
) -> dict[str, Any]:
    """Control display settings and coordinate transforms.

    set_mode: mode. set_background: RGB 0-255.
    model_to_screen: model x,y,z (mm) -> pixels.
    screen_to_model: screen_x/screen_y pixels -> model mm.
    set_texture: 0-based face_index + texture_name.
    """
    match action:
        case "set_mode":
            return view_manager.set_display_mode(mode=mode)
        case "set_background":
            return view_manager.set_view_background(red=red, green=green, blue=blue)
        case "model_to_screen":
            return view_manager.transform_model_to_screen(x=x, y=y, z=z)
        case "screen_to_model":
            return view_manager.transform_screen_to_model(screen_x=screen_x, screen_y=screen_y)
        case "set_texture":
            return export_manager.set_face_texture(face_index=face_index, texture_name=texture_name)
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 54: manage_sheet (3 → 1)
# ================================================================


def manage_sheet(
    action: Literal["activate", "rename", "delete", "create_drawing", "add", "fill_title_block"],
    sheet_index: int = 0,
    new_name: str = "",
    template: str | None = None,
    views: list[str] | None = None,
) -> dict[str, Any]:
    """Manage draft sheets (0-based sheet_index).

    rename: new_name. delete removes the sheet and its views.
    create_drawing: a new drawing of the active model, which must be saved:
    views (default Front, Top, Right, Isometric; also Back, Bottom, Left) in
    line with the first, at the largest standard scale that fits the sheet;
    optional template path. Save it as .dft next, then add to it.
    add appends an empty sheet and ignores sheet_index.
    fill_title_block: draws the first or third angle symbol, as the views really
    stand, and writes their scale in the title block of the active sheet. Call it
    when the views are final; again after a change replaces both.
    """
    match action:
        case "activate":
            return export_manager.activate_sheet(sheet_index=sheet_index)
        case "rename":
            return export_manager.rename_sheet(sheet_index=sheet_index, new_name=new_name)
        case "delete":
            return export_manager.delete_sheet(sheet_index=sheet_index)
        case "create_drawing":
            return export_manager.create_drawing(template=template, views=views)
        case "add":
            return export_manager.add_draft_sheet()
        case "fill_title_block":
            return export_manager.fill_title_block()
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 55: print_control (4 → 1)
# ================================================================


def print_control(
    action: Literal["print", "set_printer", "get_printer", "set_paper_size", "print_full"],
    copies: int = 1,
    all_sheets: bool = True,
    printer_name: str = "",
    width: float = 0.0,
    height: float = 0.0,
    orientation: Literal["Landscape", "Portrait"] = "Landscape",
    num_copies: int = 1,
    print_orientation: int | None = None,
    paper_size: int | None = None,
    scale: float | None = None,
    print_to_file: bool = False,
    output_file_name: str | None = None,
    print_range: int | None = None,
    sheets: str | None = None,
    color_as_black: bool = False,
    collate: bool = True,
) -> dict[str, Any]:
    """Control printing for the active draft.

    print: copies + all_sheets. set_printer: printer_name.
    set_paper_size: width/height in mm + orientation.
    print_full: full DraftPrintUtility control - printer_name, num_copies,
    print_orientation/paper_size/print_range (raw COM ints), scale,
    print_to_file + output_file_name, sheets (e.g. '1-3'), color_as_black,
    collate. None leaves a print_full setting at the document default.
    """
    match action:
        case "print":
            return export_manager.print_drawing(copies=copies, all_sheets=all_sheets)
        case "set_printer":
            return export_manager.set_printer(printer_name=printer_name)
        case "get_printer":
            return export_manager.get_printer()
        case "set_paper_size":
            return export_manager.set_paper_size(
                width=width, height=height, orientation=orientation
            )
        case "print_full":
            return export_manager.print_document(
                printer=printer_name or None,
                num_copies=num_copies,
                orientation=print_orientation,
                paper_size=paper_size,
                scale=scale,
                print_to_file=print_to_file,
                output_file_name=output_file_name,
                print_range=print_range,
                sheets=sheets,
                color_as_black=color_as_black,
                collate=collate,
            )
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 56: query_sheet (9 → 1)
# ================================================================


def query_sheet(
    type: Literal[
        "dimensions",
        "balloons",
        "text_boxes",
        "drawing_objects",
        "sections",
        "lines2d",
        "circles2d",
        "arcs2d",
        "section_cuts",
        "views",
        "holes",
        "part_views",
    ] = "views",
    view_index: int = 0,
    view: str = "",
) -> dict[str, Any]:
    """List a collection on the active draft sheet (read-only).

    views: every view with its box on the sheet, scale, any overlap, and
    out_of_date when the model changed since (manage_drawing_view update_all);
    start here. dimensions: every size with where it stands and what it
    touches; none should touch anything. holes: the holes seen from the front in the view at 0-based
    view_index (a drawing of one part): middle and radius_on_sheet as drawn, and
    the true diameter.
    section_cuts: the cuts on the view at view_index. The rest ignore view_index.
    part_views: START HERE to build a 3D part from a drawing (also an imported
    DWG or DXF). The front, right and top view each at true size in the axes of
    the part, with closed outlines ready for draw_profile, circles, hidden
    lines, dimensions and notes. view: only that one ("front"), in full.
    """
    match type:
        case "dimensions":
            return export_manager.get_sheet_dimensions()
        case "balloons":
            return export_manager.get_sheet_balloons()
        case "text_boxes":
            return export_manager.get_sheet_text_boxes()
        case "drawing_objects":
            return export_manager.get_sheet_drawing_objects()
        case "sections":
            return export_manager.get_sheet_sections()
        case "lines2d":
            return export_manager.get_lines2d()
        case "circles2d":
            return export_manager.get_circles2d()
        case "arcs2d":
            return export_manager.get_arcs2d()
        case "section_cuts":
            return export_manager.get_section_cuts(view_index=view_index)
        case "views":
            return export_manager.get_drawing_views()
        case "part_views":
            return export_manager.get_part_views(view=view)
        case "holes":
            return export_manager.get_view_holes(view_index=view_index)
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 56b: draw_sheet_geometry - 2D geometry on the draft sheet
# ================================================================


def draw_sheet_geometry(
    shape: Literal["line", "rectangle", "circle", "circle_3point", "arc"],
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
    center_x: float = 0.0,
    center_y: float = 0.0,
    radius: float = 0.0,
) -> dict[str, Any]:
    """Draw 2D geometry on the active draft sheet. Lengths in mm, in sheet space.

    Draft annotation geometry, not a part sketch: use manage_sketch and draw
    for those. Read it back with query_sheet(type='lines2d'|'circles2d'|
    'arcs2d') and dimension it with add_2d_dimension.

    line: (x1,y1)-(x2,y2). rectangle: (x1,y1) and the opposite corner (x2,y2).
    circle: center_x/y + radius. circle_3point: (x1,y1), (x2,y2), (x3,y3).
    arc: center_x/y, start (x1,y1), end (x2,y2), swept counterclockwise.
    """
    return export_manager.draw_sheet_geometry(
        shape=shape,
        x1=x1,
        y1=y1,
        x2=x2,
        y2=y2,
        x3=x3,
        y3=y3,
        center_x=center_x,
        center_y=center_y,
        radius=radius,
    )


# ================================================================
# Group 57: manage_annotation_data (4 → 1)
# ================================================================


def manage_annotation_data(
    action: Literal["move", "delete", "add_symbol", "get_symbols", "get_pmi", "set_pmi_visibility"],
    item: Literal["dimension", "text_box", "balloon"] = "dimension",
    index: int = -1,
    file_path: str = "",
    x: float | None = None,
    y: float | None = None,
    insertion_type: int = 0,
    show: bool = True,
    show_dimensions: bool = True,
    show_annotations: bool = True,
) -> dict[str, Any]:
    """Move or delete one size, note or balloon; sheet symbols and PMI data.

    move: item + its 0-based index (query_sheet lists them) to x,y in mm on the
    sheet: the middle of the text of a dimension (its line goes with it), the
    upper left corner of a text_box (a note too), the text of a balloon (its
    arrow stays where it points). An ordinate can not be moved.
    delete: item + index. The ones after it then have an index one lower. Keep
    the 0 of ordinates: the others are measured from it.
    add_symbol: symbol file_path placed at x,y (mm) with insertion_type
    (raw SymbolInsertTypeConstants int).
    set_pmi_visibility: show (all PMI) + show_dimensions + show_annotations.
    """
    if action == "add_symbol" and file_path:
        file_path, err = validate_path(file_path, must_exist=True)
        if err:
            return err
    match action:
        case "move" | "delete":
            return export_manager.edit_annotation(action=action, item=item, index=index, x=x, y=y)
        case "add_symbol":
            return export_manager.add_symbol(
                file_path=file_path, x=x or 0.0, y=y or 0.0, insertion_type=insertion_type
            )
        case "get_symbols":
            return export_manager.get_symbols()
        case "get_pmi":
            return export_manager.get_pmi_info()
        case "set_pmi_visibility":
            return export_manager.set_pmi_visibility(
                show=show, show_dimensions=show_dimensions, show_annotations=show_annotations
            )
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 58: add_smart_frame (2 → 1)
# ================================================================


def add_smart_frame(
    method: Literal["two_point", "by_origin"] = "two_point",
    style_name: str = "",
    x1: float = 0.0,
    y1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    x: float = 0.0,
    y: float = 0.0,
    top: float = 0.0,
    bottom: float = 0.0,
    left: float = 0.0,
    right: float = 0.0,
) -> dict[str, Any]:
    """Add a smart frame (title block/border) to the sheet. Lengths in mm.

    two_point: corners (x1,y1)-(x2,y2). by_origin: origin x,y + the
    top/bottom/left/right margins. style_name selects the frame style.
    """
    match method:
        case "two_point":
            return export_manager.add_smart_frame(style_name=style_name, x1=x1, y1=y1, x2=x2, y2=y2)
        case "by_origin":
            return export_manager.add_smart_frame_by_origin(
                style_name=style_name, x=x, y=y, top=top, bottom=bottom, left=left, right=right
            )
        case _:
            return {"error": f"Unknown method: {method}"}


# ================================================================
# Group 59: draft_config (4 → 1)
# ================================================================


def draft_config(
    action: Literal["get_global", "set_global", "get_origin", "set_origin"],
    parameter: int = 0,
    value: float = 0.0,
    x: float = 0.0,
    y: float = 0.0,
) -> dict[str, Any]:
    """Manage draft document configuration.

    get_global/set_global: parameter is a raw DraftGlobalConstants int;
    set_global also takes value. set_origin: symbol file origin x,y in mm.
    """
    match action:
        case "get_global":
            return export_manager.get_draft_global_parameter(parameter=parameter)
        case "set_global":
            return export_manager.set_draft_global_parameter(parameter=parameter, value=value)
        case "get_origin":
            return export_manager.get_symbol_file_origin()
        case "set_origin":
            return export_manager.set_symbol_file_origin(x=x, y=y)
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 60: create_table (2 → 1)
# ================================================================


def create_table(
    type: Literal["parts_list", "hole_table", "bend"] = "parts_list",
    auto_balloon: bool = True,
    x: float | None = None,
    y: float | None = None,
    view_index: int | None = None,
    saved_settings: str = "",
) -> dict[str, Any]:
    """Create a table on the active draft sheet. The reply holds its rows.

    x,y: its top left corner on the sheet in mm; leave out for a free spot (on
    a new sheet when this one is full).
    parts_list (assembly): auto_balloon numbers the parts on the view at
    0-based view_index (default the isometric one).
    hole_table (one part): every hole seen from the front in view_index
    (default 0) with its number on the view, X, Y and size.
    bend: view_index of a flat-pattern view + optional saved_settings name
    (needs a sheet metal model).
    """
    match type:
        case "parts_list":
            return export_manager.create_parts_list(
                auto_balloon=auto_balloon,
                x=x,
                y=y,
                view_index=view_index,
                saved_settings=saved_settings,
            )
        case "hole_table":
            return export_manager.create_hole_table(view_index=view_index or 0, x=x, y=y)
        case "bend":
            return export_manager.create_bend_table(
                view_index=view_index or 0, saved_settings=saved_settings, auto_balloon=auto_balloon
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Registration
# ================================================================


def register(mcp: Any) -> None:
    """Register export, drawing, and view tools."""
    export_tags = {"export"}
    draft_tags = {"export", "draft"}
    register_tool(mcp, export_file, tags=export_tags, idempotent=True)
    register_tool(mcp, add_drawing_view, tags=draft_tags)
    register_tool(mcp, manage_drawing_view, tags=draft_tags, destructive=True)
    register_tool(mcp, add_annotation, tags=draft_tags)
    register_tool(mcp, add_dimension_annotation, tags=draft_tags)
    register_tool(mcp, add_symbol_annotation, tags=draft_tags)
    register_tool(mcp, add_2d_dimension, tags=draft_tags)
    register_tool(mcp, camera_control, tags=export_tags)
    register_tool(mcp, set_camera, tags=export_tags, idempotent=True)
    register_tool(mcp, display_control, tags=export_tags, idempotent=True)
    register_tool(mcp, manage_sheet, tags=draft_tags, destructive=True)
    register_tool(mcp, print_control, tags=draft_tags)
    register_tool(mcp, query_sheet, tags=draft_tags, read_only=True)
    register_tool(mcp, draw_sheet_geometry, tags=draft_tags)
    register_tool(mcp, manage_annotation_data, tags=draft_tags)
    register_tool(mcp, add_smart_frame, tags=draft_tags)
    register_tool(mcp, draft_config, tags=draft_tags)
    register_tool(mcp, create_table, tags=draft_tags)
