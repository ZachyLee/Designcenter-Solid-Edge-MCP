"""Millimetres at the MCP boundary; metres underneath."""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import pathlib
import re
import struct
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client

from solidedge_mcp.backends import value_units
from solidedge_mcp.backends.export import _stl_units
from solidedge_mcp.server import create_server
from solidedge_mcp.tools import _registry, _units
from solidedge_mcp.tools._units import (
    LENGTH_PARAMS,
    OTHER_PARAMS,
    REPLY_KEYS,
    in_millimetres,
    resource_in_millimetres,
    scale_matrix_translation,
    to_metres,
    to_millimetres,
)

SOURCE = pathlib.Path(_units.__file__).resolve().parents[1]
REVIEWED = pathlib.Path(__file__).with_name("reply_keys_reviewed.txt")


@pytest.fixture(scope="module")
def tools():
    return asyncio.run(create_server().get_tools())


# --- inputs ---------------------------------------------------------------


def _schema_types(schema: dict) -> set[str]:
    kinds = {schema.get("type")} | {option.get("type") for option in schema.get("anyOf", [])}
    return {kind for kind in kinds if kind}


class TestEveryParameterIsClassified:
    """A numeric or structured parameter is a length, or is named as not one."""

    def test_no_parameter_is_left_out(self, tools):
        unclassified = []
        for name, tool in tools.items():
            known = LENGTH_PARAMS.get(name, frozenset()) | OTHER_PARAMS.get(name, frozenset())
            for parameter, schema in tool.parameters.get("properties", {}).items():
                if _schema_types(schema) & {"number", "array", "object"} and parameter not in known:
                    unclassified.append(f"{name}.{parameter}")
        assert unclassified == []

    def test_no_parameter_is_classified_twice(self):
        for name in LENGTH_PARAMS.keys() & OTHER_PARAMS.keys():
            assert not LENGTH_PARAMS[name] & OTHER_PARAMS[name], name

    def test_the_tables_name_only_real_tools_and_parameters(self, tools):
        for table in (LENGTH_PARAMS, OTHER_PARAMS, _units.SPECIAL_INPUTS, _units.REPLY_OVERRIDES):
            assert set(table) <= set(tools)
        for table in (LENGTH_PARAMS, OTHER_PARAMS):
            for name, parameters in table.items():
                assert parameters <= set(tools[name].parameters["properties"]), name

    def test_a_length_is_never_an_integer_parameter(self, tools):
        for name, parameters in LENGTH_PARAMS.items():
            properties = tools[name].parameters["properties"]
            for parameter in parameters:
                assert _schema_types(properties[parameter]) & {"number", "array"}, (name, parameter)


class TestDescriptions:
    def test_no_tool_or_resource_speaks_metres(self, tools):
        server = create_server()
        resources = asyncio.run(server.get_resources())
        templates = asyncio.run(server.get_resource_templates())
        described = {**tools, **resources, **templates}
        for name, item in described.items():
            found = re.findall(
                r"\b(?:meters?|metres?|(?<!kg/)m\^?[23])\b", item.description or "", re.I
            )
            assert found == [], name

    def test_published_defaults_are_millimetres(self, tools):
        properties = tools["create_flange"].parameters["properties"]
        assert properties["bend_radius"]["default"] == 1.0
        assert tools["add_drawing_view"].parameters["properties"]["x"]["default"] == 150.0
        # An angle, a ratio and a unit vector keep their defaults.
        assert tools["create_revolve"].parameters["properties"]["angle"]["default"] == 360.0
        assert tools["set_camera"].parameters["properties"]["up_y"]["default"] == 1.0
        assert tools["draw_profile"].parameters["properties"]["units"]["default"] == "mm"


class TestToMetres:
    def test_a_number(self):
        assert to_metres(150) == 0.15
        assert to_metres(22.3) == pytest.approx(0.0223)

    def test_the_round_trip_of_a_default_is_exact(self):
        for metres in (0.15, 0.001, 0.005, 0.0001, 0.006, 0.25):
            assert to_metres(round(metres * 1000.0, 9)) == metres

    def test_lists_are_converted_through(self):
        assert to_metres([[0, 10], [20.0, 30]]) == [[0.0, 0.01], [0.02, 0.03]]

    def test_none_strings_and_booleans_are_left(self):
        assert to_metres(None) is None
        assert to_metres("x") == "x"
        assert to_metres(True) is True


class TestInMillimetres:
    def test_lengths_are_converted_and_everything_else_is_not(self):
        seen = {}

        def create_extrude(distance: float = 0.0, direction: str = "Normal", count: int = 2):
            seen.update(distance=distance, direction=direction, count=count)
            return {"status": "created", "distance": distance, "count": count}

        reply = in_millimetres(create_extrude)(distance=5, direction="Reverse")
        assert seen == {"distance": 0.005, "direction": "Reverse", "count": 2}
        assert reply == {"status": "created", "distance": 5.0, "count": 2}

    def test_a_default_left_out_is_a_default_in_millimetres(self):
        seen = {}

        def create_flange(bend_radius: float = 0.001, bend_angle: float = 90.0):
            seen.update(bend_radius=bend_radius, bend_angle=bend_angle)
            return {}

        wrapped = in_millimetres(create_flange)
        assert inspect.signature(wrapped).parameters["bend_radius"].default == 1.0
        assert inspect.signature(wrapped).parameters["bend_angle"].default == 90.0
        wrapped()
        assert seen == {"bend_radius": 0.001, "bend_angle": 90.0}

    def test_arguments_reach_the_tool_by_keyword(self):
        # The volume report looks `operation` up by name.
        def create_extrude(distance: float = 0.0, operation: str = "Add"):
            return {}

        inner = MagicMock(side_effect=create_extrude)
        inner.__name__ = "create_extrude"
        inner.__signature__ = inspect.signature(create_extrude)
        in_millimetres(inner)(2.0, "Cut")
        inner.assert_called_once_with(distance=0.002, operation="Cut")

    def test_a_tool_without_lengths_is_called_as_given(self):
        def manage_layer(action: str = "list", index: int = 0):
            return {"action": action, "index": index}

        assert in_millimetres(manage_layer)(action="show", index=3) == {
            "action": "show",
            "index": 3,
        }

    def test_spline_points_and_radii_lists(self):
        seen = {}

        def draw(points: list | None = None, radius: float = 0.0):
            seen["points"] = points
            return {}

        in_millimetres(draw)(points=[[0, 0], [10, 5]])
        assert seen["points"] == [[0.0, 0.0], [0.01, 0.005]]

    def test_draw_profile_keeps_its_own_units(self):
        seen = {}

        def draw_profile(start: list, segments: list, units: str = "mm"):
            seen.update(start=start, units=units)
            return {"start": [0.0, 0.0], "end": [0.04, 0.0], "enclosed_area_mm2": 800.0}

        reply = in_millimetres(draw_profile)(start=[0, 0], segments=[{"to": [40, 0]}])
        assert seen == {"start": [0, 0], "units": "mm"}
        assert reply == {"start": [0.0, 0.0], "end": [40.0, 0.0], "enclosed_area_mm2": 800.0}


class TestSpecialInputs:
    def test_a_component_matrix_gets_its_translation_converted(self):
        seen = {}

        def add_assembly_component(matrix: list | None = None, x: float = 0.0):
            seen["matrix"] = matrix
            return {}

        identity_at = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100, 200, 300, 1]
        in_millimetres(add_assembly_component)(matrix=identity_at)
        assert seen["matrix"][12:15] == [0.1, 0.2, 0.3]
        assert seen["matrix"][0] == 1 and seen["matrix"][15] == 1

    @pytest.mark.parametrize(
        ("power", "given", "expected"),
        [(1, 25.0, 0.025), (2, 400.0, 0.0004), (3, 1000.0, 1e-6), (0, 30.0, 30.0)],
    )
    def test_a_variable_is_set_in_its_own_unit(self, power, given, expected):
        seen = {}

        def manage_variable(action: str = "list", name: str = "", value: float = 0.0):
            seen["value"] = value
            return {}

        manager = MagicMock()
        manager.variable_length_power.return_value = power
        with patch("solidedge_mcp.managers.query_manager", manager):
            in_millimetres(manage_variable)(action="set", name="Width", value=given)
        assert seen["value"] == pytest.approx(expected)
        manager.variable_length_power.assert_called_once_with("Width")

    def test_other_variable_actions_do_not_look_the_variable_up(self):
        def manage_variable(action: str = "list", name: str = "", value: float = 0.0):
            return {}

        manager = MagicMock()
        with patch("solidedge_mcp.managers.query_manager", manager):
            in_millimetres(manage_variable)(action="list")
        manager.variable_length_power.assert_not_called()


# --- replies --------------------------------------------------------------


class TestToMillimetres:
    def test_lengths_areas_and_volumes(self):
        reply = to_millimetres({"radius": 0.0005, "area": 0.0025, "volume": 5.264e-6})
        assert reply == {"radius": 0.5, "area": 2500.0, "volume": 5264.0}

    def test_float_noise_is_rounded_away(self):
        assert to_millimetres({"distance": 0.0223})["distance"] == 22.3

    def test_only_floats_are_converted(self):
        reply = to_millimetres({"offset": 200, "limit": 200, "dimensions": [800, 600]})
        assert reply == {"offset": 200, "limit": 200, "dimensions": [800, 600]}
        assert to_millimetres({"offset": 0.002})["offset"] == 2.0

    def test_a_container_converts_everything_beneath_it(self):
        reply = to_millimetres(
            {
                "bounding_box": {
                    "min": [0.0, -0.002, 0.0],
                    "max": [0.05, 0.0, 0.049],
                    "dimensions": {"x": 0.05, "y": 0.002, "z": 0.049},
                }
            }
        )
        assert reply["bounding_box"] == {
            "min": [0.0, -2.0, 0.0],
            "max": [50.0, 0.0, 49.0],
            "dimensions": {"x": 50.0, "y": 2.0, "z": 49.0},
        }

    def test_unit_vectors_are_left_alone_even_inside_a_length_container(self):
        reply = to_millimetres(
            {
                "normal": [0.0, 0.0, 1.0],
                "fold_line": {"start": [0.1, 0.2], "end": [0.3, 0.2], "view_direction": [0.0, 1.0]},
                "direction": [1.0, 0.0, 0.0],
            }
        )
        assert reply["normal"] == [0.0, 0.0, 1.0]
        assert reply["direction"] == [1.0, 0.0, 0.0]
        assert reply["fold_line"] == {
            "start": [100.0, 200.0],
            "end": [300.0, 200.0],
            "view_direction": [0.0, 1.0],
        }

    def test_keys_that_name_their_unit_are_left_alone(self):
        reply = {
            "volume_mm3": 5264.2,
            "length_mm": 12.5,
            "center_of_gravity_mm": [1.0, 2.0, 3.0],
            "value_degrees": 90.0,
            "value_radians": 1.5708,
            "volume_m3": 5.2e-6,
            "bbox_mm": [[0.0, 0.0, 0.0], [10.0, 10.0, 5.0]],
        }
        assert to_millimetres(json.loads(json.dumps(reply))) == reply

    def test_curvature_and_inertia(self):
        reply = to_millimetres({"curvature": 200.0, "principal_moments": [2e-6, 3e-6, 4e-6]})
        assert reply["curvature"] == 0.2  # radius 5 mm
        assert reply["principal_moments"] == [2.0, 3.0, 4.0]

    def test_angles_ratios_mass_and_density_are_untouched(self):
        reply = {"angle": 45.0, "scale": 0.5, "mass": 0.0413, "density": 7850.0, "ratio": 0.25}
        assert to_millimetres(dict(reply)) == reply

    def test_unit_labels_follow_the_numbers(self):
        reply = to_millimetres(
            {
                "volume": 1e-6,
                "density": 7850.0,
                "units": {"volume": "m³", "density": "kg/m³", "radii_of_gyration": "meters"},
            }
        )
        assert reply["units"] == {
            "volume": "mm³",
            "density": "kg/m³",
            "radii_of_gyration": "mm",
        }
        assert to_millimetres({"distance": 0.01, "units": "meters"})["units"] == "mm"

    def test_a_matrix_gets_only_its_translation_converted(self):
        matrix = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.1, 0.2, 0.3, 1.0]
        assert to_millimetres({"matrix": matrix})["matrix"][12:15] == [100.0, 200.0, 300.0]
        assert matrix[0] == 1.0

    def test_the_transposed_matrix_layout_too(self):
        matrix = [1.0, 0.0, 0.0, 0.1, 0.0, 1.0, 0.0, 0.2, 0.0, 0.0, 1.0, 0.3, 0.0, 0.0, 0.0, 1.0]
        scaled = scale_matrix_translation(matrix, 1000.0)
        assert [scaled[3], scaled[7], scaled[11]] == [100.0, 200.0, 300.0]

    def test_a_tool_override(self):
        points = {"axis": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.1]]}
        assert to_millimetres(json.loads(json.dumps(points)), "rotate_component")["axis"][1] == [
            0.0,
            0.0,
            100.0,
        ]
        assert to_millimetres(json.loads(json.dumps(points)), "query_face") == points
        assert to_millimetres({"value": 0.025}, "add_2d_dimension") == {"value": 25.0}
        assert to_millimetres({"value": 0.025}, "app_config") == {"value": 0.025}

    def test_errors_and_non_dicts_pass_through(self):
        assert to_millimetres({"error": "nope"}) == {"error": "nope"}
        assert to_millimetres("text") == "text"
        assert to_millimetres(None) is None


class TestVariableAndDimensionValues:
    def test_a_distance_value_becomes_millimetres(self):
        reply = to_millimetres({"name": "Width", "value": 0.025, "units": "distance"})
        assert reply == {"name": "Width", "value": 25.0, "units": "distance", "value_unit": "mm"}

    def test_area_and_volume_values(self):
        assert to_millimetres({"value": 0.0004, "units": "area"})["value"] == 400.0
        assert to_millimetres({"value": 1e-6, "units": "volume"})["value_unit"] == "mm³"

    def test_an_angle_stays_radians_beside_its_degrees(self):
        reply = {"value": 1.5707963, "units": "angle", "value_degrees": 90.0}
        assert to_millimetres(dict(reply)) == reply

    def test_old_and_new_value_of_a_set(self):
        reply = to_millimetres({"old_value": 0.01, "new_value": 0.025, "units": "distance"})
        assert (reply["old_value"], reply["new_value"]) == (10.0, 25.0)

    def test_a_value_without_units_is_not_guessed(self):
        assert to_millimetres({"value": 0.025}) == {"value": 0.025}

    def test_a_list_of_variables(self):
        reply = to_millimetres(
            {
                "variables": [
                    {"name": "D", "value": 0.006, "units": "distance"},
                    {"name": "A", "value": 0.5, "units": "angle"},
                    {"name": "N", "value": 4.0, "units": "scalar"},
                ]
            }
        )
        assert [entry["value"] for entry in reply["variables"]] == [6.0, 0.5, 4.0]

    def test_dimension_units_from_the_unit_type(self):
        dim = MagicMock()
        dim.UnitsType = value_units.UnitTypeConstants.igUnitDistance
        assert value_units.dimension_units(dim)["units"] == "distance"

    def test_dimension_units_from_the_dimension_type(self):
        class Dim:
            Value = 1.5707963267948966

            def __init__(self, dimension_type):
                self.DimensionType = dimension_type

        assert value_units.dimension_units(Dim(1)) == {"units": "distance"}
        angular = value_units.dimension_units(Dim(3))
        assert angular["units"] == "angle"
        assert angular["value_degrees"] == pytest.approx(90.0)
        assert value_units.dimension_units(Dim(99)) == {}
        assert value_units.dimension_units(object()) == {}


class TestEveryReplyKeyIsReviewed:
    """A new reply key has to be classified before it ships."""

    @staticmethod
    def _source_keys() -> set[str]:
        keys: set[str] = set()
        for path in SOURCE.rglob("*.py"):
            if path.name == "_units.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Dict):
                    keys.update(
                        key.value
                        for key in node.keys
                        if isinstance(key, ast.Constant) and isinstance(key.value, str)
                    )
                elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
                    index = node.slice
                    if isinstance(index, ast.Constant) and isinstance(index.value, str):
                        keys.add(index.value)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "dict"
                ):
                    keys.update(keyword.arg for keyword in node.keywords if keyword.arg)
        return keys

    def test_no_key_is_unreviewed(self):
        reviewed = set(REVIEWED.read_text(encoding="utf-8").split("\n")) - {""}
        unreviewed = {
            key
            for key in self._source_keys() - reviewed - set(REPLY_KEYS)
            if not key.endswith(_units._SELF_DESCRIBING)
        }
        assert sorted(unreviewed) == [], (
            "Classify these in tools/_units.py REPLY_KEYS, or add them to "
            "tests/unit/reply_keys_reviewed.txt if they hold no length."
        )

    def test_a_key_is_not_both_converted_and_reviewed_as_plain(self):
        reviewed = set(REVIEWED.read_text(encoding="utf-8").split("\n")) - {""}
        assert sorted(reviewed & set(REPLY_KEYS)) == []


# --- wiring ---------------------------------------------------------------


class TestRegistryWiring:
    def test_a_registered_tool_takes_and_returns_millimetres(self):
        backend = MagicMock(return_value={"status": "created", "distance": 0.002})

        def create_extrude(distance: float = 0.0) -> dict:
            return backend(distance=distance)

        server = MagicMock()
        with patch.object(_registry, "on_com_thread", lambda fn: fn):
            _registry.register_tool(server, create_extrude)
        registered = server.tool.call_args.args[0]
        assert asyncio.run(registered(distance=2)) == {"status": "created", "distance": 2.0}
        backend.assert_called_once_with(distance=0.002)

    def test_the_volume_report_still_sees_a_cut(self):
        readings = iter([4.9115e-6, 4.66e-8])

        def create_extrude(distance: float = 0.0, operation: str = "Add") -> dict:
            return {"status": "created"}

        server = MagicMock()
        with (
            patch.object(_registry, "on_com_thread", lambda fn: fn),
            patch.object(_registry, "active_body_volume", lambda: next(readings)),
            patch.object(_registry, "active_body_box", lambda: None),
        ):
            _registry.register_tool(server, create_extrude, volume="add")
            reply = asyncio.run(server.tool.call_args.args[0](distance=2, operation="Cut"))
        assert "inverted" in reply["volume_warning"]
        assert reply["volume_mm3"] == pytest.approx(46.6)

    def test_a_resource_reply_is_converted(self):
        def geometry_volume() -> str:
            return json.dumps({"volume": 5.2642248e-6, "volume_mm3": 5264.2248})

        assert json.loads(resource_in_millimetres(geometry_volume)()) == {
            "volume": 5264.2248,
            "volume_mm3": 5264.2248,
        }

    def test_a_resource_that_is_not_json_is_returned_as_is(self):
        def guide() -> str:
            return "# Conventions\nLengths are mm."

        assert resource_in_millimetres(guide)() == "# Conventions\nLengths are mm."

    def test_through_the_server(self):
        server = create_server()
        manager = MagicMock()
        manager.measure_distance.return_value = {
            "distance": 0.05,
            "delta": {"x": 0.03, "y": 0.04, "z": 0.0},
            "point1": [0.0, 0.0, 0.0],
            "point2": [0.03, 0.04, 0.0],
            "units": "meters",
        }

        async def go():
            async with Client(server) as client:
                result = await client.call_tool("measure", {"type": "distance", "x2": 30, "y2": 40})
                return result.data

        with patch("solidedge_mcp.tools.query.query_manager", manager):
            reply = asyncio.run(go())
        assert reply == {
            "distance": 50.0,
            "delta": {"x": 30.0, "y": 40.0, "z": 0.0},
            "point1": [0.0, 0.0, 0.0],
            "point2": [30.0, 40.0, 0.0],
            "units": "mm",
        }
        sent = manager.measure_distance.call_args.kwargs
        assert (sent["x2"], sent["y2"]) == (0.03, 0.04)


# --- STL ------------------------------------------------------------------


def _binary_stl(path, triangles):
    with open(path, "wb") as handle:
        handle.write(b"solid edge".ljust(80, b" "))
        handle.write(struct.pack("<I", len(triangles)))
        for triangle in triangles:
            flat = [value for vertex in triangle for value in vertex]
            handle.write(struct.pack("<12fH", 0.0, 0.0, 1.0, *flat, 0))


def _box_triangles(size):
    x, y, z = size
    return [
        ((0, 0, 0), (x, 0, 0), (x, y, 0)),
        ((0, 0, 0), (x, y, 0), (0, y, 0)),
        ((0, 0, z), (x, 0, z), (x, y, z)),
        ((0, 0, 0), (0, 0, z), (0, y, z)),
    ]


# The tow cover: 50.8 x 12.5 x 50.9 mm.
SOLID = ((0.0, 0.0, 0.0), (0.0508, 0.0125, 0.0509))


class TestStlUnits:
    @pytest.mark.parametrize(
        ("unit", "per_metre"), [("inch", 1 / 0.0254), ("m", 1.0), ("cm", 100.0), ("ft", 1 / 0.3048)]
    )
    def test_a_binary_file_in_another_unit_is_rescaled(self, tmp_path, unit, per_metre):
        path = str(tmp_path / "part.stl")
        _binary_stl(path, _box_triangles([edge * per_metre for edge in SOLID[1]]))
        assert _stl_units.stl_to_millimetres(path, SOLID) == {"units": "mm", "rescaled_from": unit}
        low, high = _stl_units.stl_extents(path)
        assert high == pytest.approx((50.8, 12.5, 50.9), rel=1e-5)
        assert low == (0.0, 0.0, 0.0)

    def test_a_millimetre_file_is_left_byte_for_byte(self, tmp_path):
        path = tmp_path / "part.stl"
        _binary_stl(str(path), _box_triangles((50.8, 12.5, 50.9)))
        before = path.read_bytes()
        assert _stl_units.stl_to_millimetres(str(path), SOLID) == {"units": "mm"}
        assert path.read_bytes() == before

    def test_normals_and_attributes_survive_a_rescale(self, tmp_path):
        path = tmp_path / "part.stl"
        _binary_stl(str(path), _box_triangles([edge / 0.0254 for edge in SOLID[1]]))
        _stl_units.stl_to_millimetres(str(path), SOLID)
        data = path.read_bytes()
        assert len(data) == 84 + 4 * 50
        assert struct.unpack_from("<3f", data, 84) == (0.0, 0.0, 1.0)

    def test_an_ascii_file_is_rescaled(self, tmp_path):
        path = tmp_path / "part.stl"
        lines = ["solid part"]
        for triangle in _box_triangles([edge / 0.0254 for edge in SOLID[1]]):
            lines += ["facet normal 0 0 1", " outer loop"]
            lines += [f"  vertex {x!r} {y!r} {z!r}" for x, y, z in triangle]
            lines += [" endloop", "endfacet"]
        lines.append("endsolid part")
        path.write_text("\r\n".join(lines) + "\r\n")
        assert _stl_units.stl_to_millimetres(str(path), SOLID)["rescaled_from"] == "inch"
        text = path.read_bytes().decode()  # read_text(newline=...) needs Python 3.13
        assert text.count("\r\n") == len(lines)
        assert "facet normal 0 0 1" in text
        assert _stl_units.stl_extents(str(path))[1] == pytest.approx((50.8, 12.5, 50.9))

    def test_a_mesh_that_matches_nothing_is_left_and_reported(self, tmp_path):
        path = tmp_path / "part.stl"
        _binary_stl(str(path), _box_triangles((7.0, 7.0, 7.0)))
        before = path.read_bytes()
        reply = _stl_units.stl_to_millimetres(str(path), SOLID)
        assert reply["units"] == "unverified"
        assert path.read_bytes() == before

    def test_no_solid_to_compare_with(self, tmp_path):
        path = tmp_path / "assembly.stl"
        _binary_stl(str(path), _box_triangles((2.0, 0.5, 2.0)))
        reply = _stl_units.stl_to_millimetres(str(path), None)
        assert reply["units"] == "unverified"
        assert "units_warning" in reply

    def test_an_assembly_mesh_short_on_a_smaller_axis_still_matches(self):
        # The Straight Brake sample on Solid Edge 2026: inches, 15 % short in Z.
        mesh = ((0.0, 0.0, 0.0), (157.485, 391.072, 155.191))
        solid = ((-2.00108, -8.2575, -1.01165), (2.00108, 1.69534, 3.6011))
        assert _stl_units.detect_unit(mesh, solid) == "inch"

    def test_a_coarse_mesh_of_a_round_part_still_matches(self):
        # A faceted cylinder is slightly smaller than the solid's box.
        mesh = ((0.0, 0.0, 0.0), (1.99, 1.985, 4.0))
        solid = ((0.0, 0.0, 0.0), (0.0508, 0.0508, 0.1016))
        assert _stl_units.detect_unit(mesh, solid) == "inch"
