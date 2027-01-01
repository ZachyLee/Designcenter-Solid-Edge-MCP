"""Miscellaneous feature tools (thicken, pattern, mirror, face ops, etc.)."""

from typing import Any, Literal

from solidedge_mcp.backends import walls
from solidedge_mcp.backends.validation import validate_numerics
from solidedge_mcp.managers import feature_manager


def thicken(
    method: Literal["basic", "sync"] = "basic",
    thickness: float = 0.0,
    direction: str = "Both",
    surface_index: int = 0,
) -> dict[str, Any]:
    """Thicken a construction surface into a solid.

    basic: Models.AddThickenFeature over the faces of construction surface
    surface_index (0-based, in document order; make one with
    create_extruded_surface first). thickness in mm; direction is
    'Both' | 'Normal' | 'Reverse'. sync makes the same call (Thickens.AddSync
    lives on a Model, and a surface-only document has none).
    """
    err = validate_numerics(thickness=thickness)
    if err:
        return err
    match method:
        case "basic":
            return feature_manager.thicken_surface(
                thickness=thickness, direction=direction, surface_index=surface_index
            )
        case "sync":
            return feature_manager.create_thicken_sync(
                thickness=thickness, direction=direction, surface_index=surface_index
            )
        case _:
            return {"error": f"Unknown method: {method}"}


def create_pattern(
    method: Literal[
        "rectangular_ex",
        "circular_ex",
        "duplicate",
        "by_fill",
        "by_table",
        "by_table_sync",
        "by_fill_ex",
        "by_curve_ex",
        "user_defined",
    ] = "rectangular_ex",
    feature_name: str = "",
    x_count: int = 1,
    y_count: int = 1,
    x_spacing: float = 0.0,
    y_spacing: float = 0.0,
    count: int = 1,
    angle: float = 0.0,
    axis_point: list[float] | None = None,
    fill_region_face_index: int = 0,
    x_offsets: list[float] | None = None,
    y_offsets: list[float] | None = None,
    curve_edge_index: int = 0,
    spacing: float = 0.0,
    plane_index: int = 1,
    rectangle_angle: float = 0.0,
) -> dict[str, Any]:
    """Pattern an existing feature, selected by name (see list_features).

    rectangular_ex: x_count/y_count + x_spacing/y_spacing (mm), the
    1-based plane_index the grid sits on (1=Top/XY, 2=Right/YZ, 3=Front/XZ)
    and rectangle_angle (degrees, grid rotation). circular_ex: count in all,
    the first included, around the axis that stands square on plane_index and
    goes through axis_point ([x,y,z] mm in the part, default the origin);
    angle = degrees from one to the next, 0 = spread evenly over the full
    circle. user_defined: feature_name alone. Every other method is
    unsupported - duplicate, by_fill, by_fill_ex, by_table, by_table_sync and
    by_curve_ex need keypoints, region profiles or Excel tables that cannot be
    built here.
    """
    err = validate_numerics(
        x_spacing=x_spacing,
        y_spacing=y_spacing,
        angle=angle,
        spacing=spacing,
        rectangle_angle=rectangle_angle,
    )
    if err:
        return err
    match method:
        case "rectangular_ex":
            return feature_manager.create_pattern_rectangular_ex(
                feature_name=feature_name,
                x_count=x_count,
                y_count=y_count,
                x_spacing=x_spacing,
                y_spacing=y_spacing,
                plane_index=plane_index,
                rectangle_angle=rectangle_angle,
            )
        case "circular_ex":
            return feature_manager.create_pattern_circular_ex(
                feature_name=feature_name,
                count=count,
                angle=angle,
                plane_index=plane_index,
                axis_point=axis_point,
            )
        case "duplicate":
            return feature_manager.create_pattern_duplicate(feature_name=feature_name)
        case "by_fill":
            return feature_manager.create_pattern_by_fill(
                feature_name=feature_name,
                fill_region_face_index=fill_region_face_index,
                x_spacing=x_spacing,
                y_spacing=y_spacing,
            )
        case "by_table":
            return feature_manager.create_pattern_by_table(
                feature_name=feature_name, x_offsets=x_offsets or [], y_offsets=y_offsets or []
            )
        case "by_table_sync":
            return feature_manager.create_pattern_by_table_sync(
                feature_name=feature_name, x_offsets=x_offsets or [], y_offsets=y_offsets or []
            )
        case "by_fill_ex":
            return feature_manager.create_pattern_by_fill_ex(
                feature_name=feature_name,
                fill_region_face_index=fill_region_face_index,
                x_spacing=x_spacing,
                y_spacing=y_spacing,
            )
        case "by_curve_ex":
            return feature_manager.create_pattern_by_curve_ex(
                feature_name=feature_name,
                curve_edge_index=curve_edge_index,
                count=count,
                spacing=spacing,
            )
        case "user_defined":
            return feature_manager.create_user_defined_pattern(feature_name=feature_name)
        case _:
            return {"error": f"Unknown method: {method}"}


def create_mirror(
    method: Literal["basic", "sync_ex", "save_as_part"] = "basic",
    feature_name: str = "",
    mirror_plane_index: int = 3,
    new_file_name: str = "",
    link_to_original: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Mirror a feature across a reference plane, or save a mirrored part.

    mirror_plane_index is 1-based (1=Top/XY, 2=Right/YZ, 3=Front/XZ, 4+ = user
    planes). basic mirrors the one feature feature_name (see list_features), not
    the steps built on it: as a new step on a part with history, else as a direct
    change; the reply says which. new_file_name
    (absolute .par path) and link_to_original: save_as_part, which needs
    overwrite=true to replace an existing file.
    'sync_ex' (unsupported: MirrorCopies.AddSyncEx needs an [in,out] SAFEARRAY
    that COM late binding cannot pass byref); use 'basic'.
    """
    if mirror_plane_index < 1:
        return {
            "error": (
                f"mirror_plane_index must be >= 1 (got {mirror_plane_index}); "
                "plane indices are 1-based (1=Top/XY, 2=Right/YZ, 3=Front/XZ)."
            )
        }
    match method:
        case "basic":
            return feature_manager.create_mirror(
                feature_name=feature_name,
                mirror_plane_index=mirror_plane_index,
            )
        case "sync_ex":
            return feature_manager.create_mirror_sync_ex(
                feature_name=feature_name, mirror_plane_index=mirror_plane_index
            )
        case "save_as_part":
            return feature_manager.save_as_mirror_part(
                new_file_name=new_file_name,
                overwrite=overwrite,
                mirror_plane_index=mirror_plane_index,
                link_to_original=link_to_original,
            )
        case _:
            return {"error": f"Unknown method: {method}"}


def face_operation(
    type: Literal[
        "move",
        "rotate_about_axis",
        "resize_round",
        "resize_cylinder",
        "make_synchronous",
        "find_holes",
        "repair_body",
        "replace",
        "hollow",
        "rotate_by_points",
        "rotate_by_edge",
    ] = "rotate_by_points",
    face_index: int = 0,
    face_id: int = -1,
    distance: float = 0.0,
    direction_x: float = 0.0,
    direction_y: float = 0.0,
    direction_z: float = 0.0,
    axis_x1: float = 0.0,
    axis_y1: float = 0.0,
    axis_z1: float = 0.0,
    axis_x2: float = 0.0,
    axis_y2: float = 0.0,
    axis_z2: float = 0.0,
    radius: float = 0.0,
    only_this_face: bool = False,
    all_equal: bool = False,
    vertex1_index: int = 0,
    vertex2_index: int = 0,
    edge_index: int = 0,
    angle: float = 0.0,
    face_ids: list[int] | None = None,
    target_face_id: int = -1,
    thickness: float = 0.0,
    allow_thin_wall: bool = False,
) -> dict[str, Any]:
    """Move, turn, resize or replace a face of the solid body, or hollow the body.

    move, rotate_about_axis, resize_round and resize_cylinder also work on a part with no
    history, such as an imported one: the faces next to the edited face follow.
    Pick the face by face_index (0-based, as query_body lists them; indexes can
    change after an edit) or by face_id (from query_body; stays the same after
    an edit and wins when 0 or more). Read the faces again after a part is
    closed and opened: the ids can be different then.

    move: distance in mm along direction_x/y/z (any length; all zero = the
    face's own outward normal, so a plus distance makes the part longer there
    and a minus distance shorter; a minus distance goes against the direction).
    Several faces together: face_ids, with a direction. To make a hollow or welded
    frame longer, give every face that lies wholly beyond the place where it
    should stretch (the end, its inner sides, the holes and brackets there;
    query_body faces lists min and max) and only_this_face=true, so that
    the other end stays. The long faces in between follow by themselves.
    It is tried on a copy first: a broken shape there is an error and the part stays.
    rotate_about_axis: angle in degrees about
    the axis from axis_x1/y1/z1 to axis_x2/y2/z2 (mm). Both leave no feature in
    the tree; undo_redo undoes them. resize_round: radius in mm for the round
    on that face; it leaves a feature, and deleting that feature undoes it.
    resize_cylinder: radius in mm = the NEW radius (half the new diameter) of
    the round face of a shaft or a hole; the length and the axis stay. It
    leaves no feature; undo_redo undoes it. Only faces that mirror the picked
    one across the middle of the part change with it. all_equal=true sizes
    every hole as big as the picked one in this one call (say all small bolt
    holes) and leaves rounded corners and slot ends alone. faces_changed says
    how many round faces got the new radius, equal_faces_not_changed which of
    the old size did not. A hole can be made of two half-round faces, so use
    only_this_face only when asked.
    resize_cylinder (a hole made bigger), move (a flat face moved in, or a hole) and hollow:
    when a wall under 1 mm would be left, or it would break into another face, nothing
    changes and the reply is a question for the user (wall_left, what it is next to).
    allow_thin_wall=true goes on: only when the user said so, knowing how thin it gets.
    make_synchronous: moves the ordered features of the part to synchronous;
    the four above do this themselves when needed (made_synchronous: true).
    find_holes: finds the holes of an imported part and which of them form a
    pattern (diameter, count, pattern, face_ids); no other argument. It adds
    Hole_ and Pattern_ features to the tree and leaves the shape as it is.
    Deleting one of those features fills the hole. Do not call it to change
    hole sizes: it ties equal holes together for good, so one of them can not
    be sized alone any more, and a hole cut over one of them fills others.

    repair_body: repairs the faults that query_body, property check, finds;
    no other argument. Only faults_left 0 means that the part is sound. When
    nothing could be repaired the reply is an error and the part is as it was.
    It can not close a part with a missing face. sizes_changed names each hole
    or round face with a new size (old_diameter, new_diameter, where), and
    faces_moved every other face that moved: tell the user all of them.

    replace: brings the faces in face_ids (or face_id) onto the surface of
    target_face_id, for example the top of a rib level with the top of a boss.
    hollow: turns the solid into a shell (thin wall) with walls of thickness
    mm; the outside keeps its size. face_ids are the faces to leave open, such
    as the bottom of a cover; without them the hollow is closed on all sides,
    so ask which side is open when the user did not say. The wall must be
    thinner than half of the thinnest rib or wall. Both also work on an
    imported part and make a feature: undo says how to take it back.

    By default Solid Edge keeps symmetric, equal and parallel faces together
    (move one of four equal holes and all four move; move the floor of a
    recess and the plate's top face can follow, so the plate gets no thicker).
    only_this_face=true switches that off for this one edit. Read
    face_ids_changed in the reply: it lists every face that moved, and a face
    you did not mean is a wrong result (undo, then only_this_face=true).
    faces_gone / face_count_change: faces merged or split.

    Taking an edit back: undo_redo moves the face back, which restores the
    size and the volume but not always the same faces. Compare face_count and
    volume_mm3 with what they were before the first edit; when they differ the
    part is NOT back to its original, and only the unedited file is.

    When Solid Edge refuses an edit (it shows "cannot be made"), the reply is
    an error and nothing changed: try a smaller step or only_this_face=true;
    for a bigger hole, cut a new one at the same centre (create_hole), but not
    after find_holes.

    rotate_by_points / rotate_by_edge: the ordered face rotate; axis from
    vertex1_index/vertex2_index, or from edge_index (0-based).
    """
    err = validate_numerics(
        angle=angle,
        distance=distance,
        radius=radius,
        thickness=thickness,
        direction_x=direction_x,
        direction_y=direction_y,
        direction_z=direction_z,
        axis_x1=axis_x1,
        axis_y1=axis_y1,
        axis_z1=axis_z1,
        axis_x2=axis_x2,
        axis_y2=axis_y2,
        axis_z2=axis_z2,
    )
    if err:
        return err
    match type:
        case "move":
            given = (direction_x, direction_y, direction_z)
            direction = given if any(given) else None
            if face_ids and len(face_ids) > 1:
                # shortcut: no wall check here, the reply says so; each face alone would ask
                # about walls that move along. Measure on a copy when a thin wall slips through.
                return feature_manager.move_faces(
                    face_ids=face_ids,
                    distance=distance,
                    direction=direction,
                    only_this_face=only_this_face,
                )
            if face_ids:
                face_id = face_ids[0]
            if not allow_thin_wall and (
                ask := feature_manager.before_cut(
                    walls.before_move, face_index, face_id, distance, direction, only_this_face
                )
            ):
                return ask
            return feature_manager.move_face(
                face_index=face_index,
                distance=distance,
                direction=direction,
                only_this_face=only_this_face,
                face_id=face_id,
            )
        case "rotate_about_axis":
            return feature_manager.rotate_face_about_axis(
                face_index=face_index,
                axis_point1=(axis_x1, axis_y1, axis_z1),
                axis_point2=(axis_x2, axis_y2, axis_z2),
                angle=angle,
                only_this_face=only_this_face,
                face_id=face_id,
            )
        case "resize_round":
            return feature_manager.resize_round(
                face_index=face_index, radius=radius, face_id=face_id
            )
        case "resize_cylinder":
            if not allow_thin_wall and (
                ask := feature_manager.before_cut(
                    walls.before_resize, face_index, face_id, radius, all_equal, only_this_face
                )
            ):
                return ask
            return feature_manager.resize_cylinder(
                face_index=face_index,
                radius=radius,
                only_this_face=only_this_face,
                face_id=face_id,
                all_equal=all_equal,
            )
        case "make_synchronous":
            return feature_manager.make_synchronous()
        case "find_holes":
            return feature_manager.find_holes()
        case "repair_body":
            return feature_manager.repair_body()
        case "replace":
            return feature_manager.replace_face(
                face_ids=face_ids or ([face_id] if face_id >= 0 else []),
                target_face_id=target_face_id,
            )
        case "hollow":
            if not allow_thin_wall and (ask := walls.before_hollow(thickness)):
                return ask
            return feature_manager.hollow(thickness=thickness, open_face_ids=face_ids or [])
        case "rotate_by_points":
            return feature_manager.create_face_rotate_by_points(
                face_index=face_index,
                vertex1_index=vertex1_index,
                vertex2_index=vertex2_index,
                angle=angle,
            )
        case "rotate_by_edge":
            return feature_manager.create_face_rotate_by_edge(
                face_index=face_index, edge_index=edge_index, angle=angle
            )
        case _:
            return {"error": f"Unknown type: {type}"}


def add_body(
    method: Literal[
        "basic",
        "by_mesh",
        "feature",
        "construction",
        "by_tag",
        "unite",
        "subtract",
        "intersect",
        "scale",
    ] = "basic",
    body_type: Literal["Solid", "Part", "SheetMetal", "Construction"] = "Solid",
    body_name: str = "",
    import_file_path: str = "",
    construction_index: int = 0,
    tag: str = "",
    body_index: int = 0,
    tool_body_index: int = 1,
    scale: float = 1.0,
) -> dict[str, Any]:
    """Add a body to the part, combine two bodies, or scale the part.

    basic: body_type is passed to Models.AddBody ('Solid'/'Part',
    'SheetMetal', 'Construction') along with body_name (defaults to 'Body').
    feature: import_file_path, the absolute path of the file to import the
    body from (required); it comes in as one more body, where its file has it.
    construction: construction_index, 0-based into doc.Constructions.
    by_tag: tag. 'by_mesh' (unsupported: needs an array of facet vertex
    coordinates; import the mesh in the Solid Edge UI).

    unite, subtract, intersect: change body_index with tool_body_index (both
    0-based; the reply lists the bodies). unite joins two bodies into one;
    subtract cuts the tool body out of the first, and the tool body stays in
    the part; intersect keeps what they share. create_split cuts one body in
    two. scale: makes the whole part bigger or smaller by the factor scale,
    such as a shrink allowance for a mould: 1.02 is 2 % bigger. Holes grow too.
    All four also work on an imported part and make a feature: undo in the
    reply says how to take it back.
    """
    err = validate_numerics(scale=scale)
    if err:
        return err
    match method:
        case "basic":
            return feature_manager.add_body(body_type=body_type, body_name=body_name)
        case "by_mesh":
            return feature_manager.add_body_by_mesh()
        case "feature":
            return feature_manager.add_body_feature(
                import_file_name=import_file_path, body_name=body_name
            )
        case "construction":
            return feature_manager.add_by_construction(construction_index=construction_index)
        case "by_tag":
            return feature_manager.add_body_by_tag(tag=tag)
        case "unite":
            return feature_manager.combine_bodies("unite", body_index, tool_body_index)
        case "subtract":
            return feature_manager.combine_bodies("subtract", body_index, tool_body_index)
        case "intersect":
            return feature_manager.combine_bodies("intersect", body_index, tool_body_index)
        case "scale":
            return feature_manager.scale_part(factor=scale)
        case _:
            return {"error": f"Unknown method: {method}"}


def simplify(
    method: Literal["auto", "enclosure", "duplicate", "local_enclosure"] = "auto",
) -> dict[str, Any]:
    """Simplify the model for downstream use (lighter assembly representation).

    Every method is unsupported: Models.AddAutoSimplify, AddSimplifyEnclosure,
    AddSimplifyDuplicate and AddLocalSimplifyEnclosure all need an array of
    assembly occurrences or topology proxies from a user selection, which
    cannot be built here. Simplify the model in the Solid Edge UI.
    """
    match method:
        case "auto":
            return feature_manager.auto_simplify()
        case "enclosure":
            return feature_manager.simplify_enclosure()
        case "duplicate":
            return feature_manager.simplify_duplicate()
        case "local_enclosure":
            return feature_manager.local_simplify_enclosure()
        case _:
            return {"error": f"Unknown method: {method}"}


def manage_feature(
    action: Literal[
        "delete", "delete_last", "suppress", "unsuppress", "reorder", "rename", "convert"
    ] = "delete",
    index: int = -1,
    target_index: int = -1,
    after: bool = True,
    new_name: str = "",
    feature_name: str = "",
    target_type: str = "",
    delete_body: bool = False,
) -> dict[str, Any]:
    """Manage entries in the feature tree (delete, suppress, reorder, rename).

    Pick the feature by feature_name (it wins) or by index, its 0-based
    position in the feature tree; an unknown one changes nothing and the error
    lists the names. reorder moves it to 'target_index' ('after' places it
    behind the target). rename uses new_name. convert needs feature_name and
    target_type: 'cutout' or 'protrusion'.
    Deleting a feature is destructive and removes its geometry. also_removed
    in the reply names features that went with it: a pattern goes with the
    hole it repeats. An imported body is the whole part: it is deleted only
    with delete_body=true.
    delete_last deletes the newest feature and refuses to delete the first
    one: it takes back the last edit that made a feature (a hole, a cut, a
    round, a filled hole) without any risk to the body of an imported part.
    Check face_count and volume_mm3 in the reply against what they were before
    that edit: on a part that was made synchronous (any face_operation does
    that, also one Solid Edge refused), deleting a cut made over an existing
    hole fills the old hole too (Solid Edge 2026).
    """
    if feature_name and action not in ("delete_last", "convert"):
        found = feature_manager.named_feature_index(feature_name)
        if isinstance(found, dict):
            return found
        index = found
    match action:
        case "delete":
            return feature_manager.delete_feature(index=index, delete_body=delete_body)
        case "delete_last":
            return feature_manager.delete_last_feature()
        case "suppress":
            return feature_manager.feature_suppress(index=index)
        case "unsuppress":
            return feature_manager.feature_unsuppress(index=index)
        case "reorder":
            return feature_manager.feature_reorder(
                index=index, target_index=target_index, after=after
            )
        case "rename":
            return feature_manager.feature_rename(index=index, new_name=new_name)
        case "convert":
            return feature_manager.convert_feature_type(
                feature_name=feature_name, target_type=target_type
            )
        case _:
            return {"error": f"Unknown action: {action}"}


def create_draft_angle(
    face_index: int,
    angle: float,
    plane_index: int = 1,
    side: Literal["inside", "outside"] = "inside",
) -> dict[str, Any]:
    """Add a draft (taper) to a face, pulled from a reference plane.

    angle in degrees. face_index is 0-based. plane_index is the 1-based draft
    (parting) plane: 1=Top/XY, 2=Right/YZ, 3=Front/XZ. side is which way the
    face tapers.
    """
    err = validate_numerics(angle=angle)
    if err:
        return err
    return feature_manager.create_draft_angle(
        face_index=face_index, angle=angle, plane_index=plane_index, side=side
    )
