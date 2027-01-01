"""Query and inspection tools for Solid Edge MCP.

Read-only getters have been migrated to MCP Resources (see resources.py).
This module retains measurement tools, setters, actions, feature editing,
and B-Rep topology queries.

Composite tools use a discriminator parameter (type/action/property/target)
to dispatch to the correct backend method via match/case.
"""

from typing import Any, Literal

from solidedge_mcp.backends.constants import DirectionConstants, ExtentTypeConstants
from solidedge_mcp.backends.query import DEFAULT_PAGE_LIMIT
from solidedge_mcp.managers import query_manager
from solidedge_mcp.tools._registry import register_tool

# ── Group 59: measure ──────────────────────────────────────────────


def measure(
    type: Literal["distance", "angle", "gap", "watch", "watches", "unwatch"] = "distance",
    x1: float = 0.0,
    y1: float = 0.0,
    z1: float = 0.0,
    x2: float = 0.0,
    y2: float = 0.0,
    z2: float = 0.0,
    x3: float = 0.0,
    y3: float = 0.0,
    z3: float = 0.0,
    path_a: list[int] | None = None,
    path_b: list[int] | None = None,
    face_id_a: int = -1,
    face_id_b: int = -1,
    of: Literal["gap", "centres", "angle", "volume", "mass", "size"] = "gap",
    at_least: float | None = None,
    at_most: float | None = None,
    name: str = "",
    size: str = "",
) -> dict[str, Any]:
    """Measure between points, parts or faces, and watch a limit. Never changes the model.

    distance: point1 to point2. angle: degrees at vertex point2 between
    point1 and point3.
    gap: the closest gap (distance) and the point on each side. In an
    assembly: path_a and path_b, 0-based indexes down the tree, [2] or [2, 0]
    for a part inside a subassembly; a whole subassembly works too. Add
    face_id_a/face_id_b (from query_body) to measure from one face of that
    part. path_a and face_id_a of a flat face without path_b: the room straight in
    front of that face, and the first part there (say after you moved that face).
    In a part: face_id_a and face_id_b, no paths. 0 means that they
    touch or overlap: query_component, property interference, tells which.
    Two faces also give angle_degrees (the smallest, 0 to 90); corner_degrees when
    they meet (the real corner, 0 to 180); plane_distance of two parallel flat faces;
    centre_distance (hole to hole, or hole centre to a parallel face), centre_delta.

    watch: keep an eye on a limit, name + at_least and/or at_most. of: gap or
    centres (mm) or angle (degrees), with paths and faces as in gap; volume (mm3) or
    mass (kg) of the open part; size (mm, degrees), + size, a name from
    manage_variable. Every later change measures it again and answers with
    watch_warnings when it breaks. Ends when that file is closed.
    watches: list them, measured now. unwatch: name.
    """
    match type:
        case "distance":
            return query_manager.measure_distance(x1=x1, y1=y1, z1=z1, x2=x2, y2=y2, z2=z2)
        case "angle":
            return query_manager.measure_angle(
                x1=x1, y1=y1, z1=z1, x2=x2, y2=y2, z2=z2, x3=x3, y3=y3, z3=z3
            )
        case "gap":
            return query_manager.measure_gap(
                path_a=path_a, path_b=path_b, face_id_a=face_id_a, face_id_b=face_id_b
            )
        case "watch" | "watches" | "unwatch":
            return query_manager.watch(
                action=type,
                name=name,
                of=of,
                at_least=at_least,
                at_most=at_most,
                path_a=path_a,
                path_b=path_b,
                face_id_a=face_id_a,
                face_id_b=face_id_b,
                size=size,
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ── Group 60: manage_variable ──────────────────────────────────────


def manage_variable(
    action: Literal[
        "set",
        "add",
        "query",
        "rename",
        "translate",
        "copy_clipboard",
        "add_from_clipboard",
        "set_formula",
        "variants",
        "variant_add",
        "variant_use",
        "variant_delete",
        "variant_files",
        "variant_sizes",
        "solidworks_variants",
        "goal_seek",
    ] = "set",
    name: str = "",
    value: float | None = None,
    formula: str | None = None,
    units_type: str | None = None,
    new_name: str | None = None,
    pattern: str = "*",
    case_insensitive: bool = True,
    values: dict[str, float] | None = None,
    without: list[int] | None = None,
    face_id: int = -1,
    of: Literal["volume", "mass", "gap", "centres", "angle"] = "volume",
    face_id_a: int = -1,
    face_id_b: int = -1,
) -> dict[str, Any]:
    """Manage the named sizes (Variable Table) and the variants of the active document.

    An assembly lists only its own: open the part file first to read a part's sizes.

    set: name + value in mm for a distance variable (mm2 for an area, mm3 for
    a volume), or degrees for an angular variable (the
    result carries units and value_degrees). add/set_formula: name + formula, a
    string whose bare numbers are read in the DOCUMENT's units -- on an inch
    template "0.025" means 0.025 inch, so write "25 mm" to mean 25 mm. The
    result reports the value Solid Edge computed. A constant formula is stored
    as a value and reads back with an empty formula; only expressions such as
    "Width * 2" survive as formulas.
    rename: name + new_name. query: wildcard pattern [+ case_insensitive].
    translate/copy_clipboard/add_from_clipboard: name [+ units_type].
    goal_seek: change one thing in the open part until a measured value is right,
    "how thick for 2 kg". value: the target; of: volume (mm3), mass (kg; the part
    needs a material), or gap, centres (mm), angle (degrees) between face_id_a and
    face_id_b. What may change: name, a size of the part, or for an imported part
    face_id, a flat face that is moved in or out. Not reached = all put back.

    Variants (SolidWorks configurations, family of parts, family of assemblies):
    variants: list them, and what the SolidWorks file beside this one holds. An
    import brings in one configuration only.
    solidworks_variants: make the SolidWorks configurations of this assembly as
    variants, from what the file stores.
    variant_add: name; a part with sizes: + values {size: mm or degrees}; an
    assembly: a copy of the active variant [+ without, component indexes to leave
    out]. What is moved or hidden afterwards belongs to the active variant.
    variant_use: name, switch to it. variant_delete: name.
    variant_files: write each variant (or name) as a file of its own beside this one.
    variant_sizes: an imported part without sizes: face_id of an end face + values
    {name: overall length in mm}; makes one new part file per length.
    Assembly variants are saved in the file at once.
    """
    match action:
        case "goal_seek":
            if value is None:
                return {"error": "value is required for 'goal_seek': the target"}
            return query_manager.goal_seek(
                of=of,
                target=value,
                name=name,
                face_id=face_id,
                face_id_a=face_id_a,
                face_id_b=face_id_b,
            )
        case (
            "variants"
            | "variant_add"
            | "variant_use"
            | "variant_delete"
            | "variant_files"
            | "variant_sizes"
            | "solidworks_variants"
        ):
            return query_manager.variants(
                action=action, name=name, values=values, face_id=face_id, without=without
            )
        case "set":
            if value is None:
                return {"error": "value is required for 'set' action"}
            return query_manager.set_variable(name=name, value=value)
        case "add":
            if formula is None:
                return {"error": "formula is required for 'add' action"}
            return query_manager.add_variable(name=name, formula=formula, units_type=units_type)
        case "query":
            return query_manager.query_variables(pattern=pattern, case_insensitive=case_insensitive)
        case "rename":
            if new_name is None:
                return {"error": "new_name is required for 'rename' action"}
            return query_manager.rename_variable(old_name=name, new_name=new_name)
        case "translate":
            return query_manager.translate_variable(name=name)
        case "copy_clipboard":
            return query_manager.copy_variable_to_clipboard(name=name)
        case "add_from_clipboard":
            return query_manager.add_variable_from_clipboard(name=name, units_type=units_type)
        case "set_formula":
            if formula is None:
                return {"error": "formula is required for 'set_formula' action"}
            return query_manager.set_variable_formula(name=name, formula=formula)
        case _:
            return {"error": f"Unknown action: {action}"}


# ── Group 61: manage_property ──────────────────────────────────────


def manage_property(
    action: Literal["set_document", "set_custom", "delete_custom"],
    name: str = "",
    value: str = "",
) -> dict[str, Any]:
    """Set a document (Title, Author, ...) or custom property, or delete a custom one."""
    match action:
        case "set_document":
            return query_manager.set_document_property(name=name, value=value)
        case "set_custom":
            return query_manager.set_custom_property(name=name, value=value)
        case "delete_custom":
            return query_manager.delete_custom_property(name=name)
        case _:
            return {"error": f"Unknown action: {action}"}


# ── Group 62: manage_material ──────────────────────────────────────


def manage_material(
    action: Literal["set", "set_density", "set_by_name", "get_library"] = "set",
    material_name: str = "",
    density: float = 0.0,
) -> dict[str, Any]:
    """Assign material to the active part.

    set/set_by_name: material_name from the material library.
    set_density: the mass at a density in kg/m3, once; the part keeps no
    density, so for the mass of an assembly use set.
    get_library: list library materials.
    """
    match action:
        case "set":
            return query_manager.set_material(material_name=material_name)
        case "set_density":
            return query_manager.set_material_density(density=density)
        case "set_by_name":
            return query_manager.set_material_by_name(material_name=material_name)
        case "get_library":
            return query_manager.get_material_library()
        case _:
            return {"error": f"Unknown action: {action}"}


# ── Group 63: set_appearance ───────────────────────────────────────


def set_appearance(
    target: Literal["body_color", "face_color", "opacity", "reflectivity"],
    red: int = 0,
    green: int = 0,
    blue: int = 0,
    face_index: int = 0,
    opacity: float = 1.0,
    reflectivity: float = 0.0,
) -> dict[str, Any]:
    """Set part body or face appearance.

    body_color: RGB 0-255. face_color: 0-based face_index + RGB.
    opacity/reflectivity: 0.0-1.0 on the body.
    """
    match target:
        case "body_color":
            return query_manager.set_body_color(red=red, green=green, blue=blue)
        case "face_color":
            return query_manager.set_face_color(
                face_index=face_index, red=red, green=green, blue=blue
            )
        case "opacity":
            return query_manager.set_body_opacity(opacity=opacity)
        case "reflectivity":
            return query_manager.set_body_reflectivity(reflectivity=reflectivity)
        case _:
            return {"error": f"Unknown target: {target}"}


# ── Group 64: manage_layer ─────────────────────────────────────────


def manage_layer(
    action: Literal["add", "activate", "set_properties", "delete"],
    name_or_index: str | int = "",
    show: bool | None = None,
    selectable: bool | None = None,
) -> dict[str, Any]:
    """Manage document layers by name (str) or 0-based index (int).

    add requires a name. set_properties: show/selectable (None = unchanged).
    delete removes the layer.
    """
    match action:
        case "add":
            if not isinstance(name_or_index, str):
                return {"error": "name_or_index must be a string for 'add' action"}
            return query_manager.add_layer(name=name_or_index)
        case "activate":
            return query_manager.activate_layer(name_or_index=name_or_index)
        case "set_properties":
            return query_manager.set_layer_properties(
                name_or_index=name_or_index, show=show, selectable=selectable
            )
        case "delete":
            return query_manager.delete_layer(name_or_index=name_or_index)
        case _:
            return {"error": f"Unknown action: {action}"}


# ── Group 65: select_set ──────────────────────────────────────────


def select_set(
    action: Literal[
        "clear",
        "add",
        "remove",
        "all",
        "copy",
        "cut",
        "delete",
        "suspend_display",
        "resume_display",
        "refresh_display",
    ],
    object_type: Literal["feature", "face", "plane", "occurrence"] = "feature",
    index: int = 0,
    path: list[int] | None = None,
) -> dict[str, Any]:
    """Manipulate the document SelectSet.

    add: object_type + 0-based index. An occurrence (assembly component) can
    also be named by path, 0-based indexes from the top level down as in
    query_component 'tree'; Solid Edge shows it highlighted. remove: 0-based
    index within the selection. cut/delete remove the selected objects from
    the model.
    """
    match action:
        case "clear":
            return query_manager.clear_select_set()
        case "add":
            return query_manager.select_add(object_type=object_type, index=index, path=path)
        case "remove":
            return query_manager.select_remove(index=index)
        case "all":
            return query_manager.select_all()
        case "copy":
            return query_manager.select_copy()
        case "cut":
            return query_manager.select_cut()
        case "delete":
            return query_manager.select_delete()
        case "suspend_display":
            return query_manager.select_suspend_display()
        case "resume_display":
            return query_manager.select_resume_display()
        case "refresh_display":
            return query_manager.select_refresh_display()
        case _:
            return {"error": f"Unknown action: {action}"}


# ── Group 66: edit_feature_extent ─────────────────────────────────

_EXTENT_TYPE_CONSTANTS: dict[str, int] = {
    "finite": ExtentTypeConstants.igFinite,
    "through_all": ExtentTypeConstants.igThroughAll,
    "none": ExtentTypeConstants.igNone,
}

_OFFSET_SIDE_CONSTANTS: dict[str, int] = {
    "left": DirectionConstants.igLeft,
    "right": DirectionConstants.igRight,
}

#: constant.tlb > FeaturePropertyConstants, the ExtentSide/ThicknessSide slot.
_SIDE_CONSTANTS: dict[str, int] = {
    "left": DirectionConstants.igLeft,
    "right": DirectionConstants.igRight,
    "symmetric": DirectionConstants.igSymmetric,
}


def edit_feature_extent(
    property: Literal[
        "get_direction1",
        "set_direction1",
        "get_direction2",
        "set_direction2",
        "get_thin_wall",
        "set_thin_wall",
        "get_from_face",
        "set_from_face",
        "get_body_array",
        "set_body_array",
        "get_to_face",
        "set_to_face",
        "get_direction1_treatment",
        "apply_direction1_treatment",
    ],
    feature_name: str = "",
    extent_type: Literal["finite", "through_all", "none"] = "finite",
    distance: float = 0.0,
    extent_side: Literal["left", "right", "symmetric"] = "right",
    thickness: float = 0.0,
    thickness_side: Literal["left", "right", "symmetric"] = "right",
    thin_wall: bool = True,
    add_end_caps: bool = False,
    remove_inside_material: bool = False,
    offset: float = 0.0,
    body_indices: list[int] | None = None,
    multi_body_cut: bool = True,
    offset_side: Literal["left", "right"] = "left",
    treatment_type: int = 0,
    draft_side: int = 0,
    draft_angle: float = 0.0,
    crown_type: int = 0,
    crown_side: int = 0,
    crown_curvature_side: int = 0,
    crown_radius_or_offset: float = 0.0,
    crown_takeoff_angle: float = 0.0,
) -> dict[str, Any]:
    """Get/set extent data on the named feature. Lengths in mm; angles in degrees.

    set_direction1/2: extent_type + distance (finite only) + extent_side.
    set_thin_wall: thickness + thickness_side, plus thin_wall / add_end_caps /
    remove_inside_material. set_from_face: offset (reuses the face already on
    the feature; a feature with no from-face cannot be edited here).
    set_body_array: 0-based body_indices + multi_body_cut.
    set_to_face: offset_side + distance.
    apply_direction1_treatment: treatment_type, draft_side, draft_angle,
    crown_* (raw FeaturePropertyConstants ints).
    """
    match property:
        case "get_direction1":
            return query_manager.get_direction1_extent(feature_name=feature_name)
        case "set_direction1":
            return query_manager.set_direction1_extent(
                feature_name=feature_name,
                extent_type=_EXTENT_TYPE_CONSTANTS[extent_type],
                distance=distance,
                extent_side=_SIDE_CONSTANTS[extent_side],
            )
        case "get_direction2":
            return query_manager.get_direction2_extent(feature_name=feature_name)
        case "set_direction2":
            return query_manager.set_direction2_extent(
                feature_name=feature_name,
                extent_type=_EXTENT_TYPE_CONSTANTS[extent_type],
                distance=distance,
                extent_side=_SIDE_CONSTANTS[extent_side],
            )
        case "get_thin_wall":
            return query_manager.get_thin_wall_options(feature_name=feature_name)
        case "set_thin_wall":
            return query_manager.set_thin_wall_options(
                feature_name=feature_name,
                thickness=thickness,
                thickness_side=_SIDE_CONSTANTS[thickness_side],
                thin_wall=thin_wall,
                add_end_caps=add_end_caps,
                remove_inside_material=remove_inside_material,
            )
        case "get_from_face":
            return query_manager.get_from_face_offset(feature_name=feature_name)
        case "set_from_face":
            return query_manager.set_from_face_offset(feature_name=feature_name, offset=offset)
        case "get_body_array":
            return query_manager.get_body_array(feature_name=feature_name)
        case "set_body_array":
            return query_manager.set_body_array(
                feature_name=feature_name,
                body_indices=body_indices or [],
                multi_body_cut=multi_body_cut,
            )
        case "get_to_face":
            return query_manager.get_to_face_offset(feature_name=feature_name)
        case "set_to_face":
            return query_manager.set_to_face_offset(
                feature_name=feature_name,
                offset_side=_OFFSET_SIDE_CONSTANTS[offset_side],
                distance=distance,
            )
        case "get_direction1_treatment":
            return query_manager.get_direction1_treatment(feature_name=feature_name)
        case "apply_direction1_treatment":
            return query_manager.apply_direction1_treatment(
                feature_name=feature_name,
                treatment_type=treatment_type,
                draft_side=draft_side,
                draft_angle=draft_angle,
                crown_type=crown_type,
                crown_side=crown_side,
                crown_curvature_side=crown_curvature_side,
                crown_radius_or_offset=crown_radius_or_offset,
                crown_takeoff_angle=crown_takeoff_angle,
            )
        case _:
            return {"error": f"Unknown property: {property}"}


# ── Group 67: manage_feature_tree ─────────────────────────────────


def manage_feature_tree(
    action: Literal["rename", "suppress", "unsuppress", "set_mode"],
    feature_name: str = "",
    new_name: str = "",
    mode: Literal["ordered", "synchronous"] = "ordered",
) -> dict[str, Any]:
    """Rename, suppress or unsuppress a feature by name, or set the modeling mode.

    set_mode: mode ordered/synchronous (ignores feature_name).
    """
    match action:
        case "rename":
            return query_manager.rename_feature(old_name=feature_name, new_name=new_name)
        case "suppress":
            return query_manager.suppress_feature(feature_name=feature_name)
        case "unsuppress":
            return query_manager.unsuppress_feature(feature_name=feature_name)
        case "set_mode":
            return query_manager.set_modeling_mode(mode=mode)
        case _:
            return {"error": f"Unknown action: {action}"}


# ── Group 68: query_edge ──────────────────────────────────────────


def query_edge(
    property: Literal["endpoints", "length", "tangent", "geometry", "curvature", "vertex", "by_id"],
    face_index: int = 0,
    edge_index: int = 0,
    param: float = 0.5,
    which: Literal["start", "end"] = "start",
    edge_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Read edge data (read-only). 0-based face_index and edge_index within that face.

    tangent/curvature: at param 0.0-1.0 along the edge. vertex: which start/end.
    Lengths/points in mm. by_id: kind, length, radius and box (min, max) of the edges
    with the numbers edge_ids; smooth true means there is no corner to round.
    """
    match property:
        case "by_id":
            return query_manager.get_edges_by_id(edge_ids=edge_ids)
        case "endpoints":
            return query_manager.get_edge_endpoints(face_index=face_index, edge_index=edge_index)
        case "length":
            return query_manager.get_edge_length(face_index=face_index, edge_index=edge_index)
        case "tangent":
            return query_manager.get_edge_tangent(
                face_index=face_index, edge_index=edge_index, param=param
            )
        case "geometry":
            return query_manager.get_edge_geometry(face_index=face_index, edge_index=edge_index)
        case "curvature":
            return query_manager.get_edge_curvature(
                face_index=face_index, edge_index=edge_index, param=param
            )
        case "vertex":
            return query_manager.get_vertex_point(
                face_index=face_index, edge_index=edge_index, which=which
            )
        case _:
            return {"error": f"Unknown property: {property}"}


# ── Group 69: query_face ──────────────────────────────────────────


def query_face(
    property: Literal["normal", "geometry", "loops", "curvature"],
    face_index: int = 0,
    u: float = 0.5,
    v: float = 0.5,
) -> dict[str, Any]:
    """Read face data (read-only). 0-based face_index.

    normal/curvature: evaluated at parametric (u, v) in 0.0-1.0.
    """
    match property:
        case "normal":
            return query_manager.get_face_normal(face_index=face_index, u=u, v=v)
        case "geometry":
            return query_manager.get_face_geometry(face_index=face_index)
        case "loops":
            return query_manager.get_face_loops(face_index=face_index)
        case "curvature":
            return query_manager.get_face_curvature(face_index=face_index, u=u, v=v)
        case _:
            return {"error": f"Unknown property: {property}"}


# ── Group 70: query_body ──────────────────────────────────────────


def query_body(
    property: Literal[
        "extreme_point",
        "faces_by_ray",
        "shells",
        "vertices",
        "shell_info",
        "point_inside",
        "user_physical_properties",
        "facet_data",
        "faces",
        "edges",
        "spatial_context",
        "check",
        "against_drawing",
    ],
    direction_x: float = 0.0,
    direction_y: float = 0.0,
    direction_z: float = 0.0,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
    origin_z: float = 0.0,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
    shell_index: int = 0,
    tolerance: float = 0.0,
    offset: int = 0,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> dict[str, Any]:
    """Read body-level topology (read-only). Lengths in mm.

    extreme_point: farthest point along direction_x/y/z.
    faces_by_ray: ray from origin_x/y/z along direction_x/y/z.
    shell_info: 0-based shell_index. point_inside: x,y,z.
    facet_data: tessellate at tolerance (0 = default).
    check: is the part one sound solid? Use it on an imported part, or when an
    edit is refused for no clear reason. Lists the faults with the face_ids at
    each, and for a part that is not solid the faces around the gaps. "where"
    gives the place in words, in mm and in the axes of the part itself: tell
    the user that, not the ids.
    thin_faces, tiny_faces and short_edges (smaller than tolerance, 0 = 0.1)
    are no faults: sound parts have them too.
    against_drawing: does the part match its drawing? Run it on every part
    built from a drawing, before you say it is done. The drawing stays open
    and the part is active. Names each line that is missing, too many or the
    wrong size, in the axes of the part (tolerance 0 = 0.2). The part may
    stand anywhere.
    user_physical_properties: mass, volume and center of gravity of the open
    part, or of the whole open assembly, worked out again as it is now.
    spatial_context: body count, bounding box with center, whether the body
    sits on the origin, the open sketch's plane, and the plane-to-axis map.

    faces: each face has index, id (stays the same after an edit; use it as
    face_id in face_operation), area, geometry, its box (min, max) and, for a
    flat face, its outward normal: all in the axes of the part. When the part
    sits turned in the open assembly, the reply says so (turned_in, axes) and
    side says where each flat face looks there: TOP, FRONT, LEFT...

    faces / edges / vertices / shells are PAGED: they walk the collection one
    COM call per entity, so they return at most `limit` items starting at the
    0-based `offset` (default 200, hard ceiling 2000). The reply is
    {total, offset, limit, items, truncated}; keep raising `offset` by `limit`
    while `truncated` is true.
    """
    match property:
        case "extreme_point":
            return query_manager.get_body_extreme_point(
                direction_x=direction_x, direction_y=direction_y, direction_z=direction_z
            )
        case "faces_by_ray":
            return query_manager.get_faces_by_ray(
                origin_x=origin_x,
                origin_y=origin_y,
                origin_z=origin_z,
                direction_x=direction_x,
                direction_y=direction_y,
                direction_z=direction_z,
            )
        case "faces":
            return query_manager.get_body_faces(offset=offset, limit=limit)
        case "edges":
            return query_manager.get_body_edges(offset=offset, limit=limit)
        case "shells":
            return query_manager.get_body_shells(offset=offset, limit=limit)
        case "vertices":
            return query_manager.get_body_vertices(offset=offset, limit=limit)
        case "spatial_context":
            return query_manager.get_spatial_context()
        case "check":
            return query_manager.check_body(tolerance=tolerance)
        case "against_drawing":
            return query_manager.check_against_drawing(tolerance=tolerance)
        case "shell_info":
            return query_manager.get_shell_info(shell_index=shell_index)
        case "point_inside":
            return query_manager.is_point_inside_body(x=x, y=y, z=z)
        case "user_physical_properties":
            return query_manager.get_user_physical_properties()
        case "facet_data":
            return query_manager.get_body_facet_data(tolerance=tolerance)
        case _:
            return {"error": f"Unknown property: {property}"}


# ── Group 71: query_bspline ───────────────────────────────────────


def query_bspline(
    type: Literal["curve", "surface"],
    face_index: int = 0,
    edge_index: int = 0,
) -> dict[str, Any]:
    """Read NURBS metadata (read-only). curve: 0-based face_index + edge_index.

    surface: 0-based face_index.
    """
    match type:
        case "curve":
            return query_manager.get_bspline_curve_info(
                face_index=face_index, edge_index=edge_index
            )
        case "surface":
            return query_manager.get_bspline_surface_info(face_index=face_index)
        case _:
            return {"error": f"Unknown type: {type}"}


# ── Composite: recompute ──────────────────────────────────────────


def recompute(scope: Literal["model", "document"] = "model") -> dict[str, Any]:
    """Recompute the active model (feature tree) or the whole document."""
    match scope:
        case "model":
            return query_manager.recompute()
        case "document":
            return query_manager.recompute_document()
        case _:
            return {"error": f"Unknown scope: {scope}"}


# ── Registration ──────────────────────────────────────────────────


def register(mcp: Any) -> None:
    """Register query tools with the MCP server."""
    tags = {"query"}
    register_tool(mcp, measure, tags=tags, read_only=True)
    register_tool(mcp, manage_variable, tags=tags)
    register_tool(mcp, manage_property, tags=tags, destructive=True)
    register_tool(mcp, manage_material, tags=tags)
    register_tool(mcp, set_appearance, tags=tags, idempotent=True)
    register_tool(mcp, manage_layer, tags=tags, destructive=True)
    register_tool(mcp, select_set, tags=tags, destructive=True)
    register_tool(mcp, edit_feature_extent, tags=tags)
    register_tool(mcp, manage_feature_tree, tags=tags)
    register_tool(mcp, query_edge, tags=tags, read_only=True)
    register_tool(mcp, query_face, tags=tags, read_only=True)
    register_tool(mcp, query_body, tags=tags, read_only=True)
    register_tool(mcp, query_bspline, tags=tags, read_only=True)
    register_tool(mcp, recompute, tags=tags, idempotent=True)
