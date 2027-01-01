"""Millimetres at the MCP boundary.

Solid Edge's API works in metres, and so does every backend in this package.
What a caller sees is millimetres: this module converts each tool's length
arguments from mm to metres on the way in, and the lengths, areas and volumes
in each reply (tool or resource) from metres to mm, mm2 and mm3 on the way
out. :func:`solidedge_mcp.tools._registry.register_tool` applies it to every
tool, so nothing below the registry knows about millimetres.

Consequences worth knowing when reading the code:

* A tool FUNCTION, called directly from Python or a unit test, still takes and
  returns metres. Its docstring is the MCP description and therefore speaks
  millimetres, which is what a caller of the registered tool gets.
* The signature the client sees has the length defaults converted too
  (``bend_radius=0.001`` is published as ``1.0``).
* Angles stay degrees. Mass stays kg, density kg/m3 and material properties
  SI: only quantities built from a length alone are converted.
* Reply keys that already name their unit (``volume_mm3``, ``length_mm``,
  ``value_degrees``, ``volume_m3`` ...) are left exactly as they are.

Inputs are named per tool in :data:`LENGTH_PARAMS`; every other numeric or
structured parameter is named in :data:`OTHER_PARAMS`, so a new parameter has
to be put in one or the other before the unit test lets it through. Replies
are converted by key name (:data:`REPLY_KEYS`) because the backends return
plain dicts; the test holds the same ratchet over every key the source uses.
Only floats are converted: counts, indices and pixel sizes are ints.
"""

from __future__ import annotations

import functools
import inspect
import json
from collections.abc import Callable, Mapping
from typing import Any

MM_PER_M = 1000.0

# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------

_XY1 = ("x1", "y1", "x2", "y2")
_XY3 = (*_XY1, "x3", "y3")
_XYZ2 = ("x1", "y1", "z1", "x2", "y2", "z2")
_XYZ3 = (*_XYZ2, "x3", "y3", "z3")


def _names(*names: str) -> frozenset[str]:
    return frozenset(names)


#: Tool name -> the parameters that are lengths (numbers, or lists of them).
LENGTH_PARAMS: dict[str, frozenset[str]] = {
    "add_2d_dimension": _names(*_XY3),
    "add_annotation": _names("x", "y", *_XY1, "height", "leader_x", "leader_y"),
    "add_assembly_component": _names("x", "y", "z", "origin_x", "origin_y", "origin_z"),
    "add_assembly_relation": _names("offset"),
    "add_dimension_annotation": _names(
        *_XY3,
        "dim_x",
        "dim_y",
        "center_x",
        "center_y",
        "point_x",
        "point_y",
        "origin_x",
        "origin_y",
    ),
    "add_drawing_view": _names("x", "y", "center_x", "center_y", "radius", "depth"),
    "add_smart_frame": _names(*_XY1, "x", "y", "top", "bottom", "left", "right"),
    "add_symbol_annotation": _names("x", "y", *_XY1),
    "assembly_feature": _names("distance", "depth", "diameter"),
    "camera_control": _names("center_x", "center_y", "center_z"),
    "create_bend": _names("bend_deduction"),
    "create_blend": _names("radius", "radius1", "radius2"),
    "create_chamfer": _names("distance", "distance1", "distance2"),
    "create_contour_flange": _names("thickness", "bend_radius", "bend_deduction"),
    "create_dimple": _names("depth", "punch_tool_diameter"),
    "create_drawn_cutout": _names("depth"),
    "create_extrude": _names("distance", "wall_thickness"),
    "create_extruded_cutout": _names("distance"),
    "create_extruded_surface": _names("distance"),
    "create_flange": _names("flange_length", "inside_radius", "bend_deduction", "bend_radius"),
    "create_helix": _names("pitch", "height", "wall_thickness"),
    "create_helix_cutout": _names("pitch", "height"),
    "create_hole": _names("x", "y", "diameter", "depth"),
    "create_loft": _names("wall_thickness"),
    "create_lofted_flange": _names("thickness", "bend_radius"),
    "create_louver": _names("depth", "height"),
    "create_normal_cutout": _names("distance"),
    "create_pattern": _names(
        "x_spacing", "y_spacing", "x_offsets", "y_offsets", "spacing", "axis_point"
    ),
    "create_primitive": _names(*_XYZ3, "length", "width", "height", "radius", "depth"),
    "create_primitive_cutout": _names(*_XYZ2, "radius", "height"),
    "create_ref_plane": _names("distance", *_XYZ3),
    "create_ref_plane_on_curve": _names("distance", "distance_along"),
    "create_reinforcement": _names("thickness"),
    "create_revolve": _names("wall_thickness"),
    "create_round": _names("radius", "radii"),
    "create_sheet_metal_base": _names("thickness", "width", "bend_radius"),
    "create_slot": _names("width", "depth"),
    "create_stamped": _names("depth", "width"),
    "create_surface_mark": _names("clearance", "thickness"),
    "create_sweep": _names("wall_thickness"),
    "create_table": _names("x", "y"),
    "create_thread": _names("thread_diameter", "thread_depth"),
    "create_web_network": _names("thickness", "depth"),
    "delete_topology": _names("max_diameter"),
    "display_control": _names("x", "y", "z"),
    "draft_config": _names("x", "y"),
    "draw": _names(
        *_XY3, "center_x", "center_y", "radius", "major_radius", "minor_radius", "points", "x", "y"
    ),
    "draw_3d_line": _names(*_XYZ2),
    "draw_sheet_geometry": _names(*_XY3, "center_x", "center_y", "radius"),
    "edit_feature_extent": _names("distance", "thickness", "offset", "crown_radius_or_offset"),
    "face_operation": _names(
        "distance",
        "radius",
        "thickness",
        "axis_x1",
        "axis_y1",
        "axis_z1",
        "axis_x2",
        "axis_y2",
        "axis_z2",
    ),
    "manage_annotation_data": _names("x", "y"),
    "manage_component": _names("spacing", "offset"),
    "manage_drawing_view": _names("x", "y", "break_from", "break_to"),
    "manage_relation": _names("offset"),
    "manage_sketch": _names(*_XY1, "changes"),
    "measure": _names(*_XYZ3),
    "print_control": _names("width", "height"),
    "query_body": _names("origin_x", "origin_y", "origin_z", "x", "y", "z", "tolerance"),
    "rotate_component": _names("axis_x1", "axis_y1", "axis_z1", "axis_x2", "axis_y2", "axis_z2"),
    "set_camera": _names("eye_x", "eye_y", "eye_z", "target_x", "target_y", "target_z"),
    "set_component_orientation": _names("origin_x", "origin_y", "origin_z", "x", "y", "z"),
    "sheet_metal_misc": _names(
        "hem_width", "bend_radius", "jog_offset", "flange_length", "new_radius", "corner_size"
    ),
    "sketch_advanced_modify": _names(
        "axis_x1",
        "axis_y1",
        "axis_x2",
        "axis_y2",
        "offset_side_x",
        "offset_side_y",
        "offset_distance",
        "small_tolerance",
    ),
    "sketch_modify": _names("radius", "distance", "center_x", "center_y"),
    "sketch_project": _names("x", "y", "tolerance"),
    "thicken": _names("thickness"),
    "transform_component": _names("x", "y", "z", "dx", "dy", "dz"),
    "wiring": _names("x", "y", "z"),
}

#: Tool name -> numeric or structured parameters that are NOT plain lengths:
#: angles, ratios, counts, index lists, unit vectors, raw COM values, and the
#: few handled by :data:`SPECIAL_INPUTS`. Listed so that the test can demand
#: every such parameter of every tool be classified here or above.
OTHER_PARAMS: dict[str, frozenset[str]] = {
    "add_body": _names("scale"),  # a factor
    "add_assembly_component": _names("angle_x", "angle_y", "angle_z", "matrix", "segment_indices"),
    "add_assembly_constraint": _names("angle"),
    "add_assembly_relation": _names("angle", "ratio1", "ratio2"),
    "add_drawing_view": _names("scale", "holes"),  # holes: numbers, 1-based
    "app_config": _names("value"),  # raw ApplicationGlobalConstants value
    "assembly_feature": _names("scope_parts", "angle", "feature_indices"),
    "export_file": _names("part_keys"),
    "camera_control": _names("angle", "axis_x", "axis_y", "axis_z", "factor"),
    "create_bend": _names("bend_angle"),
    "create_chamfer": _names("angle", "edge_ids"),
    "create_draft_angle": _names("angle"),
    "create_extruded_surface": _names("draft_angle"),
    "create_flange": _names("bend_angle"),
    "create_helix": _names("revolutions"),
    "create_helix_cutout": _names("revolutions"),
    "create_loft": _names("profile_indices", "guide_profile_indices"),
    "create_lofted_cutout": _names("profile_indices"),
    "create_pattern": _names("angle", "rectangle_angle"),
    "create_ref_plane": _names("angle"),
    "create_round": _names("edge_ids"),
    "create_ref_plane_on_curve": _names("ratio"),
    "create_ref_plane_tangent": _names("angle"),
    "create_revolve": _names("angle"),
    "create_revolved_cutout": _names("angle"),
    "create_revolved_surface": _names("angle"),
    "create_surface_mark": _names("face_indices"),
    "delete_topology": _names("face_indices", "face_ids"),
    "draft_config": _names("value"),  # raw DraftGlobalConstants value
    "draw": _names("start_angle", "end_angle", "angle"),
    "draw_profile": _names("start", "segments"),  # the backend reads them as mm
    "edit_feature_extent": _names("body_indices", "draft_angle", "crown_takeoff_angle"),
    "face_operation": _names("angle", "direction_x", "direction_y", "direction_z", "face_ids"),
    "manage_component": _names("paths", "holes_in"),  # 0-based indexes down the assembly tree
    "manage_drawing_view": _names("scale"),
    "manage_material": _names("density"),  # kg/m3
    "manage_relation": _names("angle"),
    "manage_sheet": _names("views"),
    # paths: 0-based indexes down the assembly tree; limits: mm, degrees, mm3 or kg by ``of``,
    # read by the backend
    "measure": _names("path_a", "path_b", "at_least", "at_most"),
    # value: by the variable's own unit type; values: mm or degrees, read by the backend;
    # without: 0-based component indexes
    "manage_variable": _names("value", "values", "without"),
    "print_control": _names("scale"),
    "transform_component": _names("ignore", "path"),  # 0-based component indexes
    "query_body": _names("direction_x", "direction_y", "direction_z"),
    "query_component": _names("path"),  # 0-based indexes down the assembly tree
    "query_edge": _names("param", "edge_ids"),
    "query_face": _names("u", "v"),
    "rotate_component": _names("angle", "ignore", "path"),  # 0-based component indexes
    "select_set": _names("path"),  # 0-based indexes down the assembly tree
    "set_appearance": _names("opacity", "reflectivity"),
    "set_camera": _names("up_x", "up_y", "up_z", "scale_or_angle"),
    "set_component_orientation": _names("angle_x", "angle_y", "angle_z", "rx", "ry", "rz"),
    "sheet_metal_misc": _names("jog_angle", "edge_indices", "neutral_factor", "indices"),
    "sketch_constraint": _names("elements"),
    "sketch_modify": _names("angle_degrees", "scale_factor"),
    "sketch_project": _names("face_indices"),
    "structural_frame": _names("path_indices"),
    "wiring": _names(
        "path_indices",
        "path_directions",
        "conductor_indices",
        "wire_indices",
        "split_path_indices",
        "split_path_directions",
    ),
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def to_metres(value: Any) -> Any:
    """A length argument in mm, as metres. Lists, tuples and dicts are converted through."""
    if _is_number(value):
        # Division, not * 0.001: 150 / 1000 is the same double as the literal 0.15.
        return value / MM_PER_M
    if isinstance(value, (list, tuple)):
        return [to_metres(item) for item in value]
    if isinstance(value, dict):
        return {key: to_metres(item) for key, item in value.items()}
    return value


#: The translation of a 16-element transform sits in elements 12-14 or, in
#: the transposed layout, 3, 7 and 11. In a rigid transform whichever triple
#: is not the translation is zero, so scaling both is right for either layout.
_MATRIX_TRANSLATION = (3, 7, 11, 12, 13, 14)


def scale_matrix_translation(matrix: Any, factor: float) -> Any:
    """Scale the translation of a 4x4 transform given as 16 numbers."""
    if not isinstance(matrix, (list, tuple)) or len(matrix) != 16:
        return matrix
    if not all(_is_number(item) for item in matrix):
        return matrix
    out = list(matrix)
    for index in _MATRIX_TRANSLATION:
        out[index] = _scaled(float(out[index]), factor)
    return out


def _matrix_to_metres(arguments: dict[str, Any]) -> None:
    if arguments.get("matrix"):
        arguments["matrix"] = scale_matrix_translation(arguments["matrix"], 1.0 / MM_PER_M)


def _variable_value_to_si(arguments: dict[str, Any]) -> None:
    """manage_variable(action='set'): the value is in the variable's own unit.

    A distance variable is given in mm, an area in mm2, a volume in mm3; an
    angle stays degrees (the backend converts it) and anything else is passed
    through. Runs on the COM thread, like the tool itself.
    """
    if arguments.get("action") != "set" or not _is_number(arguments.get("value")):
        return
    from solidedge_mcp.managers import query_manager

    power = query_manager.variable_length_power(str(arguments.get("name", "")))
    if power:
        arguments["value"] = arguments["value"] / MM_PER_M**power


#: Tool name -> a function that fixes up arguments no plain rule covers.
SPECIAL_INPUTS: dict[str, Callable[[dict[str, Any]], None]] = {
    "add_assembly_component": _matrix_to_metres,
    "manage_variable": _variable_value_to_si,
}


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------

LENGTH = "length"
AREA = "area"
VOLUME = "volume"
CURVATURE = "curvature"  # 1 / length
INERTIA = "inertia"  # mass * length^2
MATRIX = "matrix"
STOP = "stop"  # leave this value, and everything under it, alone

_FACTOR: dict[str, float] = {
    LENGTH: MM_PER_M,
    AREA: MM_PER_M**2,
    VOLUME: MM_PER_M**3,
    CURVATURE: 1.0 / MM_PER_M,
    INERTIA: MM_PER_M**2,
}

#: Reply key -> what its numbers are. A key maps the same way wherever it
#: appears, except for the per-tool entries in :data:`REPLY_OVERRIDES`. A
#: container (dict or list) under a key converts every float beneath it,
#: except under a nested key that says otherwise.
REPLY_KEYS: dict[str, str] = {
    **dict.fromkeys(
        (
            "along",
            "also",
            "base_center",
            "base_point",
            "bend_deduction",
            "bend_radius",
            "bottom",
            "bounding_box",
            "box",
            "box_before",
            "center",
            "center_of_gravity",
            "center_of_volume",
            "center_x",
            "center_y",
            "centre_moved",
            "checked_every",
            "clearance",
            "corner1",
            "corner2",
            "crown_radius_or_offset",
            "cut_points",
            "centre_delta",
            "centre_distance",
            "delta",
            "depth",
            "diameter",
            "distance",
            "distance1",
            "distance2",
            "distance_along",
            "end",
            "end_vertex",
            "end_x",
            "end_y",
            "extreme_point",
            "eye",
            "flange_length",
            "fold_line",
            "height",
            "hem_width",
            "hole_diameter",
            "inside_radius",
            "jog_offset",
            "left",
            "length",
            "major_radius",
            "margins",
            "max",
            "max_diameter",
            "min",
            "minor_radius",
            "mirror_axis",
            "model",
            "offset",
            "offset_distance",
            "offset_side_x",
            "offset_side_y",
            "origin",
            "origin_tolerance",
            "origin_x",
            "origin_y",
            "new_diameter",
            "new_size",
            "old_diameter",
            "old_radius",
            "old_size",
            "outer_diameter",
            "own_size",
            "overall_height",
            "overall_width",
            "pitch",
            "point",
            "plane_distance",
            "point1",
            "point2",
            "point3",
            "points",
            "position",
            "punch_tool_diameter",
            "radii",
            "radii_of_gyration",
            "radius",
            "radius_on_sheet",
            "radius1",
            "radius2",
            "ray_origin",
            "right",
            "root_point",
            "size",
            "spacing",
            "stagger_offset",
            "start",
            "start_vertex",
            "start_x",
            "start_y",
            "target",
            "text_at",
            "text_height",
            "thickness",
            "thickness1",
            "thickness2",
            "thread_depth",
            "thread_diameter",
            "to_face_offset_distance",
            "tolerance",
            "top",
            "vertex",
            "wall_left",
            "wall_thickness",
            "width",
            "x",
            "x_offsets",
            "x_spacing",
            "y",
            "y_offsets",
            "y_spacing",
            "z",
        ),
        LENGTH,
    ),
    "area": AREA,
    "surface_area": AREA,
    "volume": VOLUME,
    "curvature": CURVATURE,
    "max_curvature": CURVATURE,
    "min_curvature": CURVATURE,
    "moments_of_inertia": INERTIA,
    "principal_moments": INERTIA,
    "matrix": MATRIX,
    # Unit vectors, parameter-space values and colours that sit under names a
    # length could also have, or inside a length container.
    **dict.fromkeys(
        (
            "axis",
            "color",
            "diffuse",
            "direction",
            "extrude_normal",
            "major_axis",
            "max_tangent",
            "normal",
            "param",
            "params",
            "plane_axis_map",
            "principal_axes",
            "ray_direction",
            "tangent",
            "up",
            "view_direction",
        ),
        STOP,
    ),
}

#: Tool or resource name -> {reply key -> kind}, where a key means something
#: else for that one tool. ``None`` switches a key's conversion off.
REPLY_OVERRIDES: dict[str, dict[str, str | None]] = {
    # The axis of a component rotation is two points, not a direction.
    "rotate_component": {"axis": LENGTH},
    # A dimension placed on a sheet replies with the length it measured
    # (an angular one replies with value_radians instead).
    "add_dimension_annotation": {"value": LENGTH},
    "add_2d_dimension": {"value": LENGTH},
}

#: Keys ending in one of these already name their unit and are left alone.
_SELF_DESCRIBING = ("_mm", "_mm2", "_mm3", "_cm3", "_m3", "_degrees", "_radians")

#: ``units`` strings the backends write, and what the converted reply holds.
_UNIT_LABELS: dict[str, str] = {
    "meters": "mm",
    "metres": "mm",
    "m": "mm",
    "m²": "mm²",
    "m³": "mm³",
    "kg·m²": "kg·mm²",
}

#: ``units`` of a variable or dimension -> power of the length in its value.
_VALUE_UNIT_POWER: dict[str, int] = {"distance": 1, "area": 2, "volume": 3}
_VALUE_UNIT_LABEL: dict[int, str] = {1: "mm", 2: "mm²", 3: "mm³"}
_VALUE_KEYS = ("value", "old_value", "new_value")


def _scaled(value: float, factor: float) -> float:
    # 0.0223 m * 1000 is 22.299999999999997; nine decimals of a millimetre is
    # far below anything Solid Edge resolves and hides the float noise.
    return round(value * factor, 9)


def _convert(value: Any, kind: str | None, overrides: Mapping[str, str | None]) -> Any:
    """Convert ``value`` in place where it is a container; return the new value."""
    if isinstance(value, dict):
        _convert_dict(value, kind, overrides)
        return value
    if isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = _convert(item, kind, overrides)
        return value
    if isinstance(value, tuple):
        return [_convert(item, kind, overrides) for item in value]
    if kind in _FACTOR and type(value) is float:
        return _scaled(value, _FACTOR[kind])
    return value


def _kind_of(key: Any, inherited: str | None, overrides: Mapping[str, str | None]) -> str | None:
    if not isinstance(key, str):
        return inherited
    if key in overrides:
        return overrides[key]
    if key.endswith(_SELF_DESCRIBING):
        return STOP
    return REPLY_KEYS.get(key, inherited)


def _convert_dict(
    reply: dict[Any, Any], inherited: str | None, overrides: Mapping[str, str | None]
) -> None:
    units = reply.get("units")
    value_power = _VALUE_UNIT_POWER.get(units) if isinstance(units, str) else None
    for key in list(reply):
        value = reply[key]
        if key == "units":
            reply[key] = _relabel(value)
            continue
        if value_power and key in _VALUE_KEYS:
            if type(value) is float:
                reply[key] = _scaled(value, MM_PER_M**value_power)
            continue
        kind = _kind_of(key, inherited, overrides)
        if kind == STOP:
            continue
        if kind == MATRIX:
            reply[key] = scale_matrix_translation(value, MM_PER_M)
            continue
        reply[key] = _convert(value, kind, overrides)
    if value_power and any(key in reply for key in _VALUE_KEYS):
        reply["value_unit"] = _VALUE_UNIT_LABEL[value_power]


def _relabel(units: Any) -> Any:
    if isinstance(units, str):
        return _UNIT_LABELS.get(units, units)
    if isinstance(units, dict):
        return {key: _relabel(value) for key, value in units.items()}
    return units


def to_millimetres(reply: Any, name: str = "") -> Any:
    """Convert the lengths, areas and volumes of a backend reply to mm units."""
    return _convert(reply, None, REPLY_OVERRIDES.get(name, {}))


# ---------------------------------------------------------------------------
# Wrappers
# ---------------------------------------------------------------------------


def _published_signature(fn: Callable[..., Any], lengths: frozenset[str]) -> inspect.Signature:
    """``fn``'s signature with the defaults of its length parameters in mm."""
    signature = inspect.signature(fn)
    parameters = []
    for parameter in signature.parameters.values():
        default = parameter.default
        if parameter.name in lengths and _is_number(default) and default != 0:
            parameter = parameter.replace(default=round(default * MM_PER_M, 9))
        parameters.append(parameter)
    return signature.replace(parameters=parameters)


def _call(fn: Callable[..., Any], signature: inspect.Signature, arguments: dict[str, Any]) -> Any:
    """Call ``fn`` with every argument by keyword where the parameter allows it.

    Wrappers further in (the volume report) look arguments up by name, so a
    complete call must not arrive as positionals.
    """
    args: list[Any] = []
    kwargs: dict[str, Any] = {}
    for name, parameter in signature.parameters.items():
        if name not in arguments:
            continue
        value = arguments[name]
        if parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            args.append(value)
        elif parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            args.extend(value)
        elif parameter.kind is inspect.Parameter.VAR_KEYWORD:
            kwargs.update(value)
        else:
            kwargs[name] = value
    return fn(*args, **kwargs)


def in_millimetres(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a tool so that it takes and returns millimetres.

    The wrapper publishes the mm signature, binds the call against it (so a
    default the caller left out is a default in mm), converts every length
    argument to metres and hands the tool a complete set of arguments.
    """
    name = fn.__name__
    lengths = LENGTH_PARAMS.get(name, frozenset())
    special = SPECIAL_INPUTS.get(name)
    signature = _published_signature(fn, lengths)

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        arguments = bound.arguments
        for parameter in lengths:
            if parameter in arguments:
                arguments[parameter] = to_metres(arguments[parameter])
        if special is not None:
            special(arguments)
        return to_millimetres(_call(fn, signature, arguments), name)

    wrapper.__signature__ = signature  # type: ignore[attr-defined]
    return wrapper


def resource_in_millimetres(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a resource handler, which returns JSON text, to reply in mm units."""
    name = fn.__name__

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        text = fn(*args, **kwargs)
        if not isinstance(text, str):
            return text
        try:
            payload = json.loads(text)
        except ValueError:
            return text
        return json.dumps(to_millimetres(payload, name))

    return wrapper
