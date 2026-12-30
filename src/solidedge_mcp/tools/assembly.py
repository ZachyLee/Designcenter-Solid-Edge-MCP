"""Assembly tools for Solid Edge MCP."""

import functools
from collections.abc import Callable
from typing import Any, Literal

from solidedge_mcp.backends import placement_undo
from solidedge_mcp.backends.validation import validate_numerics, validate_path
from solidedge_mcp.managers import assembly_manager
from solidedge_mcp.tools._registry import register_tool

# ================================================================
# Group 72: add_assembly_component (7 -> 1)
# ================================================================


def add_assembly_component(
    method: Literal[
        "basic",
        "with_transform",
        "family",
        "family_with_transform",
        "family_with_matrix",
        "by_template",
        "adjustable",
        "tube",
    ] = "basic",
    file_path: str = "",
    x: float = 0,
    y: float = 0,
    z: float = 0,
    origin_x: float = 0,
    origin_y: float = 0,
    origin_z: float = 0,
    angle_x: float = 0,
    angle_y: float = 0,
    angle_z: float = 0,
    family_member_name: str = "",
    template_name: str = "",
    matrix: list[float] | None = None,
    segment_indices: list[int] | None = None,
) -> dict[str, Any]:
    """Place a component (file_path) into the active assembly.

    basic/adjustable: x,y,z position. with_transform: origin_x/y/z + angle_x/y/z.
    family/family_with_transform/family_with_matrix: also family_member_name;
    family_with_matrix uses a 16-element row-major 4x4 matrix.
    by_template: template_name. tube: segment_indices (0-based path segments).
    Positions in mm, angles in degrees.
    """
    if file_path:
        file_path, err = validate_path(file_path, must_exist=True)
        if err:
            return err
    err = validate_numerics(
        x=x,
        y=y,
        z=z,
        origin_x=origin_x,
        origin_y=origin_y,
        origin_z=origin_z,
        angle_x=angle_x,
        angle_y=angle_y,
        angle_z=angle_z,
    )
    if err:
        return err
    match method:
        case "basic":
            return assembly_manager.add_component(file_path=file_path, x=x, y=y, z=z)
        case "with_transform":
            return assembly_manager.add_component_with_transform(
                file_path=file_path,
                origin_x=origin_x,
                origin_y=origin_y,
                origin_z=origin_z,
                angle_x=angle_x,
                angle_y=angle_y,
                angle_z=angle_z,
            )
        case "family":
            return assembly_manager.add_family_member(
                file_path=file_path, family_member_name=family_member_name, x=x, y=y, z=z
            )
        case "family_with_transform":
            return assembly_manager.add_family_with_transform(
                file_path=file_path,
                family_member_name=family_member_name,
                origin_x=origin_x,
                origin_y=origin_y,
                origin_z=origin_z,
                angle_x=angle_x,
                angle_y=angle_y,
                angle_z=angle_z,
            )
        case "family_with_matrix":
            return assembly_manager.add_family_with_matrix(
                family_file_path=file_path, member_name=family_member_name, matrix=matrix or []
            )
        case "by_template":
            return assembly_manager.add_by_template(
                file_path=file_path, template_name=template_name
            )
        case "adjustable":
            return assembly_manager.add_adjustable_part(file_path=file_path, x=x, y=y, z=z)
        case "tube":
            return assembly_manager.add_tube(
                segment_indices=segment_indices or [], part_filename=file_path
            )
        case _:
            return {"error": f"Unknown method: {method}"}


# ================================================================
# Group 73: manage_component (6 -> 1)
# ================================================================


def manage_component(
    action: Literal[
        "delete",
        "replace",
        "suppress",
        "reorder",
        "make_writable",
        "swap_family",
        "ground",
        "pattern",
        "pattern_to_holes",
        "pattern_along",
        "mirror",
        "explode",
        "collapse",
    ],
    component_index: int = 0,
    new_file_path: str = "",
    replace_all: bool = False,
    suppress: bool = True,
    target_index: int = 0,
    new_member_name: str = "",
    ground: bool = True,
    plane_index: int = 1,
    count: int = 1,
    spacing: float = 0.0,
    direction: Literal["X", "Y", "Z"] = "X",
    paths: list[list[int]] | None = None,
    component_name: str = "",
    holes_in: list[int] | None = None,
    offset: float = 0.0,
) -> dict[str, Any]:
    """Change which components an assembly has, and show it exploded (0-based component_index).

    delete removes one, or with component_name a pattern with all its copies.
    replace: new_file_path goes in its place, at the same position; for several parts at
    once give paths (0-based indexes down the tree, as in query_component 'tree':
    [[1], [7, 2]]), and replace_all swaps every copy of those files, also inside
    subassemblies. The reply gives the old and new size: say when the new part is no match.
    suppress: takes one out of the model; suppress=false with component_name brings it back.
    reorder: target_index. swap_family: new_member_name. ground: ground flag.
    pattern: linear copies via count, spacing (mm), direction X/Y/Z.
    pattern_to_holes: copies a part (a screw) to every other hole that is the same as the one it
    stands in, and skips filled holes. holes_in: path of the part with the holes.
    pattern_along: repeats component_index wherever the part target_index is repeated (a washer
    for every copy of that screw).
    mirror: adds a mirrored copy, the part stays. plane_index 1=Top/XY, 2=Right/YZ, 3=Front/XZ;
    offset (mm): where that plane is along Z, X or Y. 'The other side' is nearly always the other
    side of the part it sits on: take the middle of that part's box as offset.
    explode: moves the top-level parts apart to show how it goes together, spacing in mm (0 =
    chosen for you). For show only: saving keeps the real places, so do not save for it.
    collapse puts all back exactly.
    A reply with undo says how to take that change back; indexes can shift after it.
    """
    if action == "replace" and new_file_path:
        new_file_path, err = validate_path(new_file_path, must_exist=True)
        if err:
            return err
    err = validate_numerics(spacing=spacing, offset=offset)
    if err:
        return err
    match action:
        case "delete":
            return assembly_manager.delete_component(
                component_index=component_index, component_name=component_name
            )
        case "replace":
            return assembly_manager.replace_component(
                component_index=component_index,
                new_file_path=new_file_path,
                replace_all=replace_all,
                paths=paths,
            )
        case "suppress":
            return assembly_manager.suppress_component(
                component_index=component_index, suppress=suppress, component_name=component_name
            )
        case "reorder":
            return assembly_manager.reorder_occurrence(
                component_index=component_index, target_index=target_index
            )
        case "make_writable":
            return assembly_manager.make_writable(component_index=component_index)
        case "swap_family":
            return assembly_manager.swap_family_member(
                component_index=component_index, new_member_name=new_member_name
            )
        case "ground":
            return assembly_manager.ground_component(component_index=component_index, ground=ground)
        case "pattern":
            return assembly_manager.pattern_component(
                component_index=component_index, count=count, spacing=spacing, direction=direction
            )
        case "mirror":
            return assembly_manager.mirror_component(
                component_index=component_index, plane_index=plane_index, offset=offset
            )
        case "pattern_to_holes":
            if not holes_in:
                return {"error": "Give holes_in: the path of the part with the holes, as [0]."}
            return assembly_manager.pattern_to_holes(
                component_index=component_index, holes_in=holes_in
            )
        case "pattern_along":
            return assembly_manager.pattern_along(
                component_index=component_index, target_index=target_index
            )
        case "explode":
            return assembly_manager.explode_view(spacing=spacing)
        case "collapse":
            return assembly_manager.collapse_view()
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 74: query_component (18 -> 1)
# ================================================================


def query_component(
    property: Literal[
        "list",
        "find",
        "copies",
        "info",
        "bounding_box",
        "bom",
        "structured_bom",
        "tree",
        "transform",
        "count",
        "is_subassembly",
        "display_name",
        "document",
        "sub_occurrences",
        "bodies",
        "style",
        "is_tube",
        "adjustable_part",
        "face_style",
        "occurrence",
        "interference",
        "bolted_joints",
        "tube",
        "face",
        "missing_files",
    ] = "list",
    component_index: int | None = None,
    internal_id: int = 0,
    path: list[int] | None = None,
    face_id: int = -1,
    name: str = "",
) -> dict[str, Any]:
    """Read assembly component data (read-only).

    'find': where is the part the user names? name takes the user's words; it looks
    at every level, also inside subassemblies, and gives per file its file_path,
    how often it is placed and the paths. 'list' is the top level only.
    'copies': which parts are placed most often? The 20 part files with the most
    copies, counted at every level, and how many part files and parts there are.
    list/copies/bom/structured_bom/tree/count/missing_files ignore component_index.
    'missing_files': files the assembly cannot find, also inside subassemblies,
    and files it takes from outside its own folder (they would be missing on
    another computer). Suppressed parts are named as suppressed_components.
    Per-component properties use 0-based component_index (default 0).
    'bounding_box' also takes path instead: 0-based indexes down the tree
    (as in 'tree' and select_set) for a part inside a subassembly, e.g.
    [2, 0]; the box is in the top assembly's coordinates. For a turned part
    it is larger than the part: own_size is then the part itself.
    'occurrence' looks up by internal_id instead.
    'face' needs path (one step for a top-level part) and face_id: what that
    face of the placed part is (geometry), and for a cylinder its base_point
    (mm), axis and radius, in the part's own coordinates.
    'interference' checks component_index against all others, or every
    pair when component_index is omitted (up to 1,000 parts; above that one part
    or a subassembly of up to 200 parts at a time, which can take minutes): count, and
    per clash the two components, volume_mm3 when Solid Edge reports it, and
    path_a/path_b: where each sits, also inside a subassembly (null when
    unclear). Give such a path to select_set (add, object_type 'occurrence')
    to highlight that part.
    'bolted_joints' measures how screws sit: size, the parts each goes through in order, the
    hole in the last part and the depth in it, the tip (short of or PAST the hole bottom, or
    past the nut), and the wall beside the head. Also whether there is room to put screws and
    nuts in or take them out: the free way in front of the head and past the nut, and the mm
    each needs. Move no parts to find that out. All screws, or those of a component_index or
    path; equal ones in one group. Numbers only: it does not judge strength.
    """
    idx = component_index if component_index is not None else 0
    match property:
        case "list":
            return assembly_manager.list_components()
        case "find":
            return assembly_manager.find_component(name=name)
        case "copies":
            return assembly_manager.count_copies()
        case "info":
            return assembly_manager.get_component_info(component_index=idx)
        case "bounding_box":
            return assembly_manager.get_occurrence_bounding_box(component_index=idx, path=path)
        case "bom":
            return assembly_manager.get_bom()
        case "structured_bom":
            return assembly_manager.get_structured_bom()
        case "tree":
            return assembly_manager.get_document_tree()
        case "transform":
            return assembly_manager.get_component_transform(component_index=idx)
        case "count":
            return assembly_manager.get_occurrence_count()
        case "is_subassembly":
            return assembly_manager.is_subassembly(component_index=idx)
        case "display_name":
            return assembly_manager.get_component_display_name(component_index=idx)
        case "document":
            return assembly_manager.get_occurrence_document(component_index=idx)
        case "sub_occurrences":
            return assembly_manager.get_sub_occurrences(component_index=idx)
        case "bodies":
            return assembly_manager.get_occurrence_bodies(component_index=idx)
        case "style":
            return assembly_manager.get_occurrence_style(component_index=idx)
        case "is_tube":
            return assembly_manager.is_tube(component_index=idx)
        case "adjustable_part":
            return assembly_manager.get_adjustable_part(component_index=idx)
        case "face_style":
            return assembly_manager.get_face_style(component_index=idx)
        case "occurrence":
            return assembly_manager.get_occurrence(internal_id=internal_id)
        case "interference":
            # None means "check all pairs"; index 0 is a real component.
            return assembly_manager.check_interference(
                component_index=component_index if component_index is not None else None
            )
        case "bolted_joints":
            if path is None and component_index is not None:
                path = [component_index]
            return assembly_manager.bolted_joints(path=path)
        case "tube":
            return assembly_manager.get_tube(component_index=idx)
        case "missing_files":
            return assembly_manager.missing_files()
        case "face":
            return assembly_manager.get_placed_face(
                path=path if path is not None else [idx], face_id=face_id
            )
        case _:
            return {"error": f"Unknown property: {property}"}


# ================================================================
# Group 75: set_component_appearance (2 -> 1)
# ================================================================


def set_component_appearance(
    property: Literal["visibility", "color"],
    component_index: int = 0,
    visible: bool = True,
    red: int = 0,
    green: int = 0,
    blue: int = 0,
) -> dict[str, Any]:
    """Set visibility or RGB color (0-255) of a component (0-based index)."""
    match property:
        case "visibility":
            return assembly_manager.set_component_visibility(
                component_index=component_index, visible=visible
            )
        case "color":
            return assembly_manager.set_component_color(
                component_index=component_index, red=red, green=green, blue=blue
            )
        case _:
            return {"error": f"Unknown property: {property}"}


# ================================================================
# Group 76a: transform_component (4 of 7)
# ================================================================


#: After a move: in a chat a slide was left inside a cylinder, and the user was told that it moved.
_FIT_NOT_CHECKED = (
    "Not checked: whether the part now runs into others. Check it before you reply "
    "(query_component, property interference, with this component_index) and tell the user. "
    "Not needed when you put a part back where it was."
)


#: A nested part: the check of one component does not see the parts of its own subassembly.
_NESTED_FIT_NOT_CHECKED = (
    "Not checked: whether the part now runs into others, also those of its own subassembly. "
    "Check it before you reply (query_component, property interference, with no "
    "component_index) and tell the user. Not needed when you put a part back where it was."
)
_NESTED_NOT_UNTIL_HIT = (
    "Until a hit works for a component at the top level only, not with a path. Measure the gap "
    "(measure, type gap) and move or turn the part by that much, or open the subassembly."
)


def _tells_what_it_did(move: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Add to the reply of a tool that moved a part which others Solid Edge moved with it, and
    which screws a key can no longer reach."""

    @functools.wraps(move)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        before = placement_undo.latest()
        moved = move(*args, **kwargs)
        entry = placement_undo.latest()
        if entry is not None and entry is not before and "error" not in moved:
            along = assembly_manager.moved_along(moved)
            if "error" in along:
                return along
            moved.update(along)
            moved.update(assembly_manager.screw_access(entry[1], moved))
        return moved

    return wrapper


@_tells_what_it_did
def transform_component(
    method: Literal["update_position", "set_origin", "put_origin", "move", "move_until_hit"],
    component_index: int = 0,
    x: float = 0,
    y: float = 0,
    z: float = 0,
    dx: float = 0,
    dy: float = 0,
    dz: float = 0,
    ignore: list[int] | None = None,
    path: list[int] | None = None,
) -> dict[str, Any]:
    """Reposition a component (0-based index). Lengths in mm.

    path instead of component_index: a part inside a subassembly, as query_component
    'find' gives it, such as [2, 0]; x,y,z and dx,dy,dz stay those of the top assembly. The
    part moves in every copy of that subassembly: also_moved names them, tell the user.
    update_position/set_origin/put_origin: absolute x,y,z.
    move: relative dx,dy,dz.
    move_until_hit: straight along dx,dy,dz until it touches another part, and
    at most that far (it cannot turn a part). A bolted part is stopped at 0 mm by
    its own screws: give the component indexes to pass by in ignore, and say
    which. The reply gives the distance moved and the parts in touched; status
    no_hit = it went the whole way. A part it already touches at the start
    (touching_at_start) is checked only every checked_every mm, so something
    thinner than that can be missed; parts it already overlaps are not checked.
    Linked parts that went along could not stop it (went_along_not_checked). Say so
    when it matters.
    moved_along in the reply: other parts that went along because mates link them to it; tell
    the user. To look at the room around a screw, move nothing: query_component bolted_joints.
    screw_access in the reply: the screws that the part now blocks for a key.
    """
    err = validate_numerics(
        x=x,
        y=y,
        z=z,
        dx=dx,
        dy=dy,
        dz=dz,
    )
    if err:
        return err
    if path and len(path) == 1:
        component_index, path = path[0], None
    if path:
        if method == "move_until_hit":
            return {"error": _NESTED_NOT_UNTIL_HIT}
        relative = method == "move"
        moved = assembly_manager.place_nested(
            path=path, to=(dx, dy, dz) if relative else (x, y, z), relative=relative
        )
        if "error" not in moved:
            moved["note"] = _NESTED_FIT_NOT_CHECKED
        return moved
    match method:
        case "update_position":
            moved = assembly_manager.update_component_position(
                component_index=component_index, x=x, y=y, z=z
            )
        case "set_origin":
            moved = assembly_manager.set_component_origin(
                component_index=component_index, x=x, y=y, z=z
            )
        case "put_origin":
            moved = assembly_manager.put_origin(component_index=component_index, x=x, y=y, z=z)
        case "move":
            moved = assembly_manager.occurrence_move(
                component_index=component_index, dx=dx, dy=dy, dz=dz
            )
        case "move_until_hit":
            return assembly_manager.move_until_hit(
                component_index=component_index, dx=dx, dy=dy, dz=dz, ignore=ignore
            )
        case _:
            return {"error": f"Unknown method: {method}"}

    if "error" not in moved:
        moved["note"] = _FIT_NOT_CHECKED
    return moved


# ================================================================
# Group 76b: set_component_orientation (2 of 7)
# ================================================================


@_tells_what_it_did
def set_component_orientation(
    method: Literal["set_transform", "put_euler"],
    component_index: int = 0,
    origin_x: float = 0,
    origin_y: float = 0,
    origin_z: float = 0,
    angle_x: float = 0,
    angle_y: float = 0,
    angle_z: float = 0,
    x: float = 0,
    y: float = 0,
    z: float = 0,
    rx: float = 0,
    ry: float = 0,
    rz: float = 0,
) -> dict[str, Any]:
    """Set full position + rotation of a component (0-based index).

    Position in mm and rotation in degrees, named either way: origin_x/y/z
    with angle_x/y/z, or x/y/z with rx/ry/rz. Whichever set you fill is used,
    so naming the rotation the other way no longer rotates by zero and reports
    success.
    """
    err = validate_numerics(
        origin_x=origin_x,
        origin_y=origin_y,
        origin_z=origin_z,
        angle_x=angle_x,
        angle_y=angle_y,
        angle_z=angle_z,
        x=x,
        y=y,
        z=z,
        rx=rx,
        ry=ry,
        rz=rz,
    )
    if err:
        return err
    # Each branch used to read only its own vocabulary, so naming the rotation
    # the other way left it at zero: the component did not move and the result
    # still said "updated". Each branch now prefers its own names and falls
    # back to the other set.
    match method:
        case "set_transform":
            return assembly_manager.set_component_transform(
                component_index=component_index,
                origin_x=origin_x or x,
                origin_y=origin_y or y,
                origin_z=origin_z or z,
                angle_x=angle_x or rx,
                angle_y=angle_y or ry,
                angle_z=angle_z or rz,
            )
        case "put_euler":
            return assembly_manager.put_transform_euler(
                component_index=component_index,
                x=x or origin_x,
                y=y or origin_y,
                z=z or origin_z,
                rx=rx or angle_x,
                ry=ry or angle_y,
                rz=rz or angle_z,
            )
        case _:
            return {"error": f"Unknown method: {method}"}


# ================================================================
# Group 76c: rotate_component (1 of 7)
# ================================================================


@_tells_what_it_did
def rotate_component(
    component_index: int = 0,
    axis_x1: float = 0,
    axis_y1: float = 0,
    axis_z1: float = 0,
    axis_x2: float = 0,
    axis_y2: float = 0,
    axis_z2: float = 0,
    angle: float = 0,
    until_hit: bool = False,
    ignore: list[int] | None = None,
    path: list[int] | None = None,
) -> dict[str, Any]:
    """Rotate a component (0-based index) about the axis from point 1 to point 2.

    Axis points in mm, angle in degrees, right-handed. A part with a gear, a rigid
    set or a mate takes the parts it is linked to along; turned_along names them, and
    the axis must then be that of one of its round faces.
    until_hit: turns until it touches another part, and at most by angle. Like
    transform_component 'move_until_hit': the same replies, ignore works the same.
    path instead of component_index: a part inside a subassembly, as in
    transform_component: it turns in every copy of that subassembly (also_moved).
    """
    err = validate_numerics(
        angle=angle,
        axis_x1=axis_x1,
        axis_y1=axis_y1,
        axis_z1=axis_z1,
        axis_x2=axis_x2,
        axis_y2=axis_y2,
        axis_z2=axis_z2,
    )
    if err:
        return err
    if path and len(path) == 1:
        component_index, path = path[0], None
    if path and until_hit:
        return {"error": _NESTED_NOT_UNTIL_HIT}
    turned = assembly_manager.occurrence_rotate(
        component_index=component_index,
        axis_x1=axis_x1,
        axis_y1=axis_y1,
        axis_z1=axis_z1,
        axis_x2=axis_x2,
        axis_y2=axis_y2,
        axis_z2=axis_z2,
        angle=angle,
        until_hit=until_hit,
        ignore=ignore,
        path=path,
    )
    if path and "error" not in turned:
        turned["note"] = _NESTED_FIT_NOT_CHECKED
    return turned


# ================================================================
# Group 77: add_assembly_constraint (5 -> 1)
# ================================================================


def add_assembly_constraint(
    type: Literal["mate", "align", "planar_align", "axial_align", "angle"],
    component1_index: int = 0,
    component2_index: int = 0,
    mate_type: str = "Mate",
    angle: float = 0,
    face1_index: int = 0,
    face2_index: int = 0,
) -> dict[str, Any]:
    """Constrain two components (0-based indices) through their faces.

    mate / align / planar_align relate planar faces face1_index and
    face2_index (0-based faces of each component's body): mate makes them
    touch, align aligns them. axial_align makes two cylindrical faces
    coaxial. angle takes angle in degrees. All go through
    AssemblyDocument.CreateReference, the documented route.
    """
    err = validate_numerics(angle=angle)
    if err:
        return err
    match type:
        case "mate":
            return assembly_manager.create_mate(
                mate_type=mate_type,
                component1_index=component1_index,
                component2_index=component2_index,
                face1_index=face1_index,
                face2_index=face2_index,
            )
        case "align":
            return assembly_manager.add_align_constraint(
                component1_index=component1_index,
                component2_index=component2_index,
                face1_index=face1_index,
                face2_index=face2_index,
            )
        case "planar_align":
            return assembly_manager.add_planar_align_constraint(
                component1_index=component1_index,
                component2_index=component2_index,
                face1_index=face1_index,
                face2_index=face2_index,
            )
        case "axial_align":
            return assembly_manager.add_axial_align_constraint(
                component1_index=component1_index,
                component2_index=component2_index,
                face1_index=face1_index,
                face2_index=face2_index,
            )
        case "angle":
            return assembly_manager.add_angle_constraint(
                component1_index=component1_index, component2_index=component2_index, angle=angle
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 78: add_assembly_relation (6 -> 1)
# ================================================================


def add_assembly_relation(
    type: Literal["planar", "axial", "angular", "point", "tangent", "gear", "rigid_set"],
    occurrence1_index: int = 0,
    occurrence2_index: int = 0,
    offset: float = 0.0,
    orientation: Literal["Align", "Antialign", "NotSpecified"] = "Align",
    angle: float = 0.0,
    ratio1: float = 1.0,
    ratio2: float = 1.0,
    face1_index: int = 0,
    face2_index: int = 0,
    opposite: bool = True,
) -> dict[str, Any]:
    """Add a 3D relation between two occurrences (0-based indices).

    planar and axial take face1_index/face2_index, the 0-based faces of each
    occurrence's body (list them with the part's face query): planar wants
    planar faces, axial cylindrical ones. orientation 'Antialign' mates
    planar faces (they touch); 'Align' aligns them. offset applies to nothing
    here and must be 0. angular, point and tangent cannot be made from here, nor a cam
    or a path: do not offer them.
    rigid_set: the two move and turn as one from now on (a shaft and its gear).
    gear: the two turn together, each about the axis of most of its round
    surface (axes in the reply, for rotate_component; check that it is the right
    one). ratio1 turns of the first give ratio2 turns of the second, so for two
    gears ratio1 = teeth of the second, ratio2 = teeth of the first. opposite:
    they turn against each other, as two gears in mesh do.
    Both types take the ground relations away that hold these two parts still.
    Then turn one with rotate_component: the others follow.
    """
    err = validate_numerics(offset=offset, angle=angle, ratio1=ratio1, ratio2=ratio2)
    if err:
        return err
    match type:
        case "planar":
            return assembly_manager.add_planar_relation(
                occurrence1_index=occurrence1_index,
                occurrence2_index=occurrence2_index,
                offset=offset,
                orientation=orientation,
                face1_index=face1_index,
                face2_index=face2_index,
            )
        case "axial":
            return assembly_manager.add_axial_relation(
                occurrence1_index=occurrence1_index,
                occurrence2_index=occurrence2_index,
                orientation=orientation,
                face1_index=face1_index,
                face2_index=face2_index,
            )
        case "angular":
            return assembly_manager.add_angular_relation(
                occurrence1_index=occurrence1_index,
                occurrence2_index=occurrence2_index,
                angle=angle,
            )
        case "point":
            return assembly_manager.add_point_relation(
                occurrence1_index=occurrence1_index, occurrence2_index=occurrence2_index
            )
        case "tangent":
            return assembly_manager.add_tangent_relation(
                occurrence1_index=occurrence1_index, occurrence2_index=occurrence2_index
            )
        case "gear":
            return assembly_manager.add_gear_relation(
                occurrence1_index=occurrence1_index,
                occurrence2_index=occurrence2_index,
                ratio1=ratio1,
                ratio2=ratio2,
                opposite=opposite,
            )
        case "rigid_set":
            return assembly_manager.add_rigid_set(
                occurrence1_index=occurrence1_index, occurrence2_index=occurrence2_index
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 79: manage_relation (13 -> 1)
# ================================================================


def manage_relation(
    action: Literal[
        "list",
        "info",
        "delete",
        "get_offset",
        "set_offset",
        "get_angle",
        "set_angle",
        "get_normals",
        "set_normals",
        "suppress",
        "unsuppress",
        "get_geometry",
        "get_gear_ratio",
    ],
    relation_index: int = 0,
    offset: float = 0.0,
    angle: float = 0.0,
    aligned: bool = True,
) -> dict[str, Any]:
    """Inspect or edit assembly relations (0-based relation_index; list ignores it).

    set_offset: offset (mm). set_angle: angle (degrees). set_normals: aligned.
    delete removes the relation.
    """
    err = validate_numerics(offset=offset, angle=angle)
    if err:
        return err
    match action:
        case "list":
            return assembly_manager.get_assembly_relations()
        case "info":
            return assembly_manager.get_relation_info(relation_index=relation_index)
        case "delete":
            return assembly_manager.delete_relation(relation_index=relation_index)
        case "get_offset":
            return assembly_manager.get_relation_offset(relation_index=relation_index)
        case "set_offset":
            return assembly_manager.set_relation_offset(
                relation_index=relation_index, offset=offset
            )
        case "get_angle":
            return assembly_manager.get_relation_angle(relation_index=relation_index)
        case "set_angle":
            return assembly_manager.set_relation_angle(relation_index=relation_index, angle=angle)
        case "get_normals":
            return assembly_manager.get_normals_aligned(relation_index=relation_index)
        case "set_normals":
            return assembly_manager.set_normals_aligned(
                relation_index=relation_index, aligned=aligned
            )
        case "suppress":
            return assembly_manager.suppress_relation(relation_index=relation_index)
        case "unsuppress":
            return assembly_manager.unsuppress_relation(relation_index=relation_index)
        case "get_geometry":
            return assembly_manager.get_relation_geometry(relation_index=relation_index)
        case "get_gear_ratio":
            return assembly_manager.get_gear_ratio(relation_index=relation_index)
        case _:
            return {"error": f"Unknown action: {action}"}


# ================================================================
# Group 80: assembly_feature (9 -> 1)
# ================================================================


def assembly_feature(
    type: Literal[
        "extruded_cutout",
        "revolved_cutout",
        "hole",
        "extruded_protrusion",
        "revolved_protrusion",
        "mirror",
        "pattern",
        "swept_protrusion",
        "recompute",
    ],
    scope_parts: list[int] | None = None,
    extent_type: Literal["Finite", "ThroughAll"] = "Finite",
    extent_side: Literal["OneSide", "BothSides"] = "OneSide",
    profile_side: Literal["Left", "Right", "Symmetric"] = "Left",
    distance: float = 0.01,
    angle: float = 360.0,
    depth: float = 0.01,
    diameter: float = 0.006,
    feature_indices: list[int] | None = None,
    plane_index: int = 1,
    mirror_type: int = 1,
    pattern_type: Literal["Rectangular", "Circular"] = "Rectangular",
    num_trace_curves: int = 1,
    num_cross_sections: int = 1,
    options: int = 0,
) -> dict[str, Any]:
    """Create assembly-level features from the active closed sketch.

    Cutouts/hole: scope_parts = 0-based occurrence indices to cut.
    extruded_*: extent_type/extent_side/profile_side + distance (mm).
    revolved_*: angle (degrees). hole: depth and diameter (mm).
    swept_protrusion: num_trace_curves/num_cross_sections.
    recompute: options (raw COM flags, 0=default).
    'mirror'/'pattern' unsupported: AssemblyFeaturesMirrors.Add and
    AssemblyFeaturesPatterns.Add return E_ACCESSDENIED on SE 2025/2026.
    Mirror or pattern in the part document, or use manage_component.
    """
    err = validate_numerics(distance=distance, angle=angle, depth=depth)
    if err:
        return err
    match type:
        case "extruded_cutout":
            return assembly_manager.create_assembly_extruded_cutout(
                scope_parts=scope_parts or [],
                extent_type=extent_type,
                extent_side=extent_side,
                profile_side=profile_side,
                distance=distance,
            )
        case "revolved_cutout":
            return assembly_manager.create_assembly_revolved_cutout(
                scope_parts=scope_parts or [],
                extent_type=extent_type,
                extent_side=extent_side,
                profile_side=profile_side,
                angle=angle,
            )
        case "hole":
            return assembly_manager.create_assembly_hole(
                scope_parts=scope_parts or [],
                extent_type=extent_type,
                extent_side=extent_side,
                depth=depth,
                diameter=diameter,
            )
        case "extruded_protrusion":
            return assembly_manager.create_assembly_extruded_protrusion(
                extent_type=extent_type,
                extent_side=extent_side,
                profile_side=profile_side,
                distance=distance,
            )
        case "revolved_protrusion":
            return assembly_manager.create_assembly_revolved_protrusion(
                extent_type=extent_type,
                extent_side=extent_side,
                profile_side=profile_side,
                angle=angle,
            )
        case "mirror":
            return assembly_manager.create_assembly_mirror(
                feature_indices=feature_indices or [],
                plane_index=plane_index,
                mirror_type=mirror_type,
            )
        case "pattern":
            return assembly_manager.create_assembly_pattern(
                feature_indices=feature_indices or [], pattern_type=pattern_type
            )
        case "swept_protrusion":
            return assembly_manager.create_assembly_swept_protrusion(
                num_trace_curves=num_trace_curves, num_cross_sections=num_cross_sections
            )
        case "recompute":
            return assembly_manager.recompute_assembly_features(options=options)
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Group 81: virtual_component (3 -> 1)
# ================================================================


def virtual_component(
    method: Literal["new", "predefined", "bidm"] = "new",
    name: str = "",
    component_type: Literal["Part", "Assembly", "Sheetmetal", "Unknown"] = "Part",
    filename: str = "",
    doc_number: str = "",
    revision_id: str = "",
) -> dict[str, Any]:
    """Add a virtual (placeholder) component to the assembly.

    new: name + component_type. predefined: filename of an existing file.
    bidm: doc_number + revision_id + component_type (managed documents).
    """
    if method == "predefined" and filename:
        filename, err = validate_path(filename, must_exist=True)
        if err:
            return err
    match method:
        case "new":
            return assembly_manager.add_virtual_component(name=name, component_type=component_type)
        case "predefined":
            return assembly_manager.add_virtual_component_predefined(filename=filename)
        case "bidm":
            return assembly_manager.add_virtual_component_bidm(
                doc_number=doc_number, revision_id=revision_id, component_type=component_type
            )
        case _:
            return {"error": f"Unknown method: {method}"}


# ================================================================
# Group 82: structural_frame (2 -> 1)
# ================================================================


def structural_frame(
    method: Literal["basic", "by_orientation"] = "basic",
    part_filename: str = "",
    path_indices: list[int] | None = None,
    coord_system_name: str = "",
) -> dict[str, Any]:
    """Create a structural frame from part_filename along path_indices (0-based).

    by_orientation additionally takes coord_system_name.
    """
    if part_filename:
        part_filename, err = validate_path(part_filename, must_exist=True)
        if err:
            return err
    match method:
        case "basic":
            return assembly_manager.add_structural_frame(
                part_filename=part_filename, path_indices=path_indices or []
            )
        case "by_orientation":
            return assembly_manager.add_structural_frame_by_orientation(
                part_filename=part_filename,
                coord_system_name=coord_system_name,
                path_indices=path_indices or [],
            )
        case _:
            return {"error": f"Unknown method: {method}"}


# ================================================================
# Group 83: wiring (4 -> 1)
# ================================================================


def wiring(
    type: Literal["wire", "cable", "bundle", "splice"] = "wire",
    path_indices: list[int] | None = None,
    path_directions: list[bool] | None = None,
    conductor_indices: list[int] | None = None,
    wire_indices: list[int] | None = None,
    split_path_indices: list[int] | None = None,
    split_path_directions: list[bool] | None = None,
    description: str = "",
    x: float = 0,
    y: float = 0,
    z: float = 0,
) -> dict[str, Any]:
    """Create wire-harness elements in the assembly.

    wire: path_indices + path_directions. cable: + wire_indices.
    bundle: + conductor_indices. Both may take split_path_indices/directions.
    splice: x,y,z (mm) + conductor_indices. All indices 0-based.
    """
    err = validate_numerics(x=x, y=y, z=z)
    if err:
        return err
    match type:
        case "wire":
            return assembly_manager.add_wire(
                path_indices=path_indices or [],
                path_directions=path_directions or [],
                description=description,
            )
        case "cable":
            return assembly_manager.add_cable(
                path_indices=path_indices or [],
                path_directions=path_directions or [],
                wire_indices=wire_indices or [],
                split_path_indices=split_path_indices,
                split_path_directions=split_path_directions,
                description=description,
            )
        case "bundle":
            return assembly_manager.add_bundle(
                path_indices=path_indices or [],
                path_directions=path_directions or [],
                conductor_indices=conductor_indices or [],
                split_path_indices=split_path_indices,
                split_path_directions=split_path_directions,
                description=description,
            )
        case "splice":
            return assembly_manager.add_splice(
                x=x, y=y, z=z, conductor_indices=conductor_indices or [], description=description
            )
        case _:
            return {"error": f"Unknown type: {type}"}


# ================================================================
# Registration
# ================================================================


def register(mcp: Any) -> None:
    """Register assembly tools with the MCP server."""
    tags = {"assembly"}
    register_tool(mcp, add_assembly_component, tags=tags)
    register_tool(mcp, manage_component, tags=tags, destructive=True)
    register_tool(mcp, query_component, tags=tags, read_only=True)
    register_tool(mcp, set_component_appearance, tags=tags, idempotent=True)
    register_tool(mcp, transform_component, tags=tags)
    register_tool(mcp, set_component_orientation, tags=tags, idempotent=True)
    register_tool(mcp, rotate_component, tags=tags)
    register_tool(mcp, add_assembly_constraint, tags=tags)
    register_tool(mcp, add_assembly_relation, tags=tags)
    register_tool(mcp, manage_relation, tags=tags, destructive=True)
    register_tool(mcp, assembly_feature, tags=tags)
    register_tool(mcp, virtual_component, tags=tags)
    register_tool(mcp, structural_frame, tags=tags)
    register_tool(mcp, wiring, tags=tags)
