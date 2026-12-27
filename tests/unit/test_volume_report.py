"""Feature replies carry the measured volume and its change."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from solidedge_mcp.backends import volume_report
from solidedge_mcp.backends.volume_report import (
    active_body_box,
    active_body_volume,
    annotate_box,
    annotate_volume,
    assembly_box,
)
from solidedge_mcp.tools import _registry


class TestAnnotateVolume:
    def test_adds_volume_and_change_in_cubic_millimetres(self):
        result = annotate_volume({"status": "created"}, 0.0, 4.9115e-6, "add")
        assert result["volume_mm3"] == pytest.approx(4911.5)
        assert result["volume_change_mm3"] == pytest.approx(4911.5)
        assert "volume_warning" not in result

    def test_errors_pass_through_untouched(self):
        error = {"error": "nope"}
        assert annotate_volume(error, 1e-6, 2e-6, "add") == {"error": "nope"}

    @pytest.mark.parametrize(("before", "after"), [(None, 1e-6), (1e-6, None)])
    def test_an_unreadable_volume_adds_nothing(self, before, after):
        assert annotate_volume({"status": "created"}, before, after, "add") == {"status": "created"}

    def test_a_non_dict_result_is_left_alone(self):
        assert annotate_volume("text", 1e-6, 2e-6, "add") == "text"

    @pytest.mark.parametrize("expect", ["add", "remove", "change"])
    def test_no_change_is_flagged(self, expect):
        result = annotate_volume({"status": "created"}, 5e-6, 5e-6, expect)
        assert "did not change" in result["volume_warning"]

    def test_a_tool_that_says_it_changed_nothing_is_not_flagged(self):
        result = annotate_volume({"status": "unchanged"}, 5e-6, 5e-6, "change")
        assert result["volume_change_mm3"] == 0
        assert "volume_warning" not in result

    def test_report_never_warns(self):
        result = annotate_volume({"status": "deleted"}, 5e-6, 5e-6, "report")
        assert result["volume_change_mm3"] == 0
        assert "volume_warning" not in result

    def test_a_protrusion_that_removes_material_is_flagged(self):
        result = annotate_volume({"status": "created"}, 5e-6, 4e-6, "add")
        assert "reduced the volume" in result["volume_warning"]

    def test_a_cutout_that_adds_material_is_flagged(self):
        result = annotate_volume({"status": "created"}, 5e-6, 6e-6, "remove")
        assert "increased the volume" in result["volume_warning"]

    def test_an_inverted_cut_is_flagged(self):
        # The tow cover case: 4911.5 mm3 plate, an inverted cut left 46.6 mm3.
        result = annotate_volume({"status": "created"}, 4.9115e-6, 4.66e-8, "remove")
        assert "inverted" in result["volume_warning"]

    def test_an_ordinary_cut_is_not_flagged(self):
        result = annotate_volume({"status": "created"}, 4.9115e-6, 4.865e-6, "remove")
        assert result["volume_change_mm3"] == pytest.approx(-46.5)
        assert "volume_warning" not in result


class _Doc:
    """A plain (non-mock) stand-in for a part document with solid bodies."""

    def __init__(self, volumes):
        models = MagicMock()
        models.Count = len(volumes)
        models.Item.side_effect = lambda index: _Model(volumes[index - 1])
        self.Models = models


class _Model:
    def __init__(self, volume):
        self.Body = _Body(volume)


class _Body:
    def __init__(self, volume):
        self.Volume = volume


def _with_document(doc):
    manager = MagicMock()
    manager.get_active_document.return_value = doc
    return patch("solidedge_mcp.managers.doc_manager", manager)


class TestActiveBodyVolume:
    def test_sums_every_body(self):
        with _with_document(_Doc([1e-6, 2.5e-6])):
            assert active_body_volume() == pytest.approx(3.5e-6)

    def test_no_body_yet_is_zero(self):
        with _with_document(_Doc([])):
            assert active_body_volume() == 0.0

    def test_a_mocked_document_is_not_measured(self):
        with _with_document(MagicMock()):
            assert active_body_volume() is None

    def test_an_unreadable_volume_is_none_not_a_partial_sum(self):
        with _with_document(_Doc([1e-6, "?"])):
            assert active_body_volume() is None

    def test_no_document_is_none(self):
        manager = MagicMock()
        manager.get_active_document.side_effect = RuntimeError("no document")
        with patch("solidedge_mcp.managers.doc_manager", manager):
            assert active_body_volume() is None


class TestRegistryWrapper:
    def _run(self, expect, volumes, **kwargs):
        readings = iter(volumes)

        def tool(operation: str = "Add") -> dict:
            return {"status": "created"}

        with patch.object(_registry, "active_body_volume", lambda: next(readings)):
            return _registry._reports_volume(tool, expect)(**kwargs)

    def test_reads_before_and_after(self):
        result = self._run("add", [1e-6, 3e-6])
        assert result["volume_change_mm3"] == pytest.approx(2000.0)

    def test_extrude_with_operation_cut_is_judged_as_a_removal(self):
        result = self._run("add", [4.9115e-6, 4.66e-8], operation="Cut")
        assert "inverted" in result["volume_warning"]

    def test_the_wrapper_keeps_the_tool_signature(self):
        def tool(distance: float = 0.0) -> dict:
            """Docstring."""
            return {}

        wrapped = _registry._reports_volume(tool, "add")
        assert wrapped.__name__ == "tool"
        assert wrapped.__wrapped__ is tool

    def test_the_module_exposes_the_expectation_names(self):
        assert set(volume_report.Expectation.__args__) == {"add", "remove", "change", "report"}


class _BoxBody:
    Volume = 1.0e-6

    def __init__(self, low, high):
        self._box = (tuple(low), tuple(high))

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        return self._box


class _BoxDoc:
    def __init__(self, boxes):
        models = MagicMock()
        models.Count = len(boxes)
        models.Item.side_effect = lambda index: type(
            "M", (), {"Body": _BoxBody(*boxes[index - 1])}
        )()
        self.Models = models


PLATE = ((-0.0254, -0.002, -0.0245), (0.0254, 0.0, 0.0245))


class TestActiveBodyBox:
    def test_reads_the_body_range(self):
        with _with_document(_BoxDoc([PLATE])):
            assert active_body_box() == PLATE

    def test_several_bodies_are_merged(self):
        other = ((0.0, 0.0, 0.0), (0.05, 0.01, 0.01))
        with _with_document(_BoxDoc([PLATE, other])):
            low, high = active_body_box()
        assert low == (-0.0254, -0.002, -0.0245)
        assert high == (0.05, 0.01, 0.0245)

    def test_no_body_is_none(self):
        with _with_document(_BoxDoc([])):
            assert active_body_box() is None

    def test_a_mocked_document_is_not_measured(self):
        with _with_document(MagicMock()):
            assert active_body_box() is None


class _RangeOccurrence:
    def __init__(self, low, high):
        self._box = (tuple(low), tuple(high))

    def GetRangeBox(self, low, high):  # noqa: N802 - COM member name
        return self._box


class _AssemblyDoc:
    def __init__(self, boxes):
        occurrences = MagicMock()
        occurrences.Count = len(boxes)
        occurrences.Item.side_effect = lambda index: _RangeOccurrence(*boxes[index - 1])
        self.Occurrences = occurrences


class TestAssemblyBox:
    def test_the_components_are_merged(self):
        frame = ((-2.0, -8.2, -1.0), (2.0, 1.6, 3.6))
        arm = ((0.0, 0.0, 0.0), (1.0, 1.7, 1.0))
        with _with_document(_AssemblyDoc([frame, arm])):
            assert assembly_box() == ((-2.0, -8.2, -1.0), (2.0, 1.7, 3.6))

    def test_no_components_is_none(self):
        with _with_document(_AssemblyDoc([])):
            assert assembly_box() is None

    def test_a_part_is_none(self):
        with _with_document(_BoxDoc([PLATE])):
            assert assembly_box() is None


class TestAnnotateBox:
    def test_first_feature_reports_the_box_in_millimetres(self):
        result = annotate_box({"status": "created"}, None, PLATE)
        assert result["bbox_mm"] == [[-25.4, -2.0, -24.5], [25.4, 0.0, 24.5]]
        assert "bbox_change_mm" not in result

    def test_a_plate_built_on_the_wrong_side_is_visible(self):
        wrong_side = ((-0.0254, 0.0, -0.0245), (0.0254, 0.002, 0.0245))
        result = annotate_box({"status": "created"}, None, wrong_side)
        assert result["bbox_mm"][0][1] == 0.0
        assert result["bbox_mm"][1][1] == 2.0

    def test_growth_is_reported_per_corner(self):
        taller = ((-0.0254, -0.002, -0.0245), (0.0254, 0.0105, 0.0264))
        result = annotate_box({"status": "created"}, PLATE, taller)
        assert result["bbox_change_mm"] == [[0.0, 0.0, 0.0], [0.0, 10.5, 1.9]]

    def test_an_unchanged_box_reports_no_change(self):
        result = annotate_box({"status": "created"}, PLATE, PLATE)
        assert "bbox_change_mm" not in result

    def test_errors_and_unreadable_boxes_pass_through(self):
        assert annotate_box({"error": "x"}, PLATE, PLATE) == {"error": "x"}
        assert annotate_box({"status": "created"}, PLATE, None) == {"status": "created"}


def test_face_count_and_its_change_are_added():
    from solidedge_mcp.backends.volume_report import annotate_faces

    assert annotate_faces({"status": "moved"}, 48, 46) == {
        "status": "moved",
        "face_count": 46,
        "face_count_change": -2,
    }
    assert annotate_faces({"status": "moved"}, 48, 48) == {"status": "moved", "face_count": 48}
    assert annotate_faces({"error": "no"}, 48, 46) == {"error": "no"}
    assert annotate_faces({"status": "moved"}, 48, None) == {"status": "moved"}


def test_the_volume_before_the_change_is_told():
    reply = volume_report.annotate_volume({"status": "created"}, 2e-6, 1.5e-6, "report")
    assert reply["volume_before_mm3"] == 2000.0
    assert reply["volume_before_mm3"] + reply["volume_change_mm3"] == reply["volume_mm3"]
