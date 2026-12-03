"""draw_profile: a whole outline in one call, drawn counter-clockwise."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends.profile_path import (
    ProfileError,
    plan_profile,
    reverse,
    signed_area,
)
from solidedge_mcp.backends.sketching import SketchManager

SQUARE = [{"to": [0.04, 0]}, {"to": [0.04, 0.02]}, {"to": [0, 0.02]}]


class TestPlanProfile:
    def test_closes_an_open_chain_with_a_line(self):
        plan = plan_profile([0, 0], SQUARE)
        assert [p.kind for p in plan] == ["line"] * 4
        assert plan[-1].end == plan[0].start == (0.0, 0.0)

    def test_every_element_starts_where_the_previous_one_ended(self):
        plan = plan_profile([0, 0], SQUARE)
        for previous, current in zip(plan, plan[1:], strict=False):
            assert current.start == previous.end

    def test_a_last_point_on_the_start_is_snapped_not_duplicated(self):
        plan = plan_profile([0, 0], [*SQUARE, {"to": [1e-9, 0]}])
        assert len(plan) == 4
        assert plan[-1].end == (0.0, 0.0)

    def test_millimetres_are_scaled_to_metres(self):
        plan = plan_profile([0, 0], [{"to": [40, 0]}, {"to": [40, 20]}], scale=0.001)
        assert plan[0].end == pytest.approx((0.04, 0.0))

    def test_an_open_path_is_not_closed(self):
        plan = plan_profile([0, 0], SQUARE, closed=False)
        assert len(plan) == 3

    def test_arc_about_a_centre_gets_a_point_on_the_arc(self):
        plan = plan_profile([1, 0], [{"to": [0, 1], "center": [0, 0]}, {"to": [0, 0]}], closed=True)
        arc = plan[0]
        assert arc.kind == "arc"
        assert arc.along == pytest.approx((math.sqrt(0.5), math.sqrt(0.5)))

    def test_a_clockwise_centre_arc_goes_the_long_way_round_the_other_side(self):
        plan = plan_profile([1, 0], [{"to": [0, 1], "center": [0, 0], "ccw": False}], closed=False)
        assert plan[0].along == pytest.approx((-math.sqrt(0.5), -math.sqrt(0.5)))

    @pytest.mark.parametrize(
        ("start", "segments", "fragment"),
        [
            ([0], SQUARE, "start must be [x, y]"),
            ([0, 0], [], "non-empty list"),
            ([0, 0], [{"x": 1}], "'to' point"),
            ([0, 0], [{"to": [1, 0], "radius": 2}], "unknown key"),
            ([0, 0], [{"to": [0, 0]}], "starts from"),
            ([0, 0], [{"to": [1, 0], "through": [0.5, 0]}], "straight line"),
            ([0, 0], [{"to": [1, 0], "through": [0.5, 1], "center": [0.5, 0]}], "not both"),
            ([1, 0], [{"to": [0, 2], "center": [0, 0]}], "same distance"),
            ([0, 0], [{"to": [1, 0], "ccw": True}], "only applies"),
            ([0, 0], [{"to": [float("nan"), 0]}], "finite"),
            ([0, 0], [{"to": [True, 0]}], "finite"),
            ([0, 0], [{"to": [1, 0]}], "encloses no area"),
        ],
    )
    def test_a_bad_path_is_refused_with_the_reason(self, start, segments, fragment):
        with pytest.raises(ProfileError) as info:
            plan_profile(start, segments)
        assert fragment in str(info.value)


class TestSignedArea:
    def test_counter_clockwise_is_positive(self):
        assert signed_area(plan_profile([0, 0], SQUARE)) == pytest.approx(0.04 * 0.02)

    def test_reversing_flips_the_sign_and_keeps_the_chain(self):
        plan = reverse(plan_profile([0, 0], SQUARE))
        assert signed_area(plan) == pytest.approx(-0.04 * 0.02)
        for previous, current in zip(plan, plan[1:], strict=False):
            assert current.start == previous.end

    def test_an_arc_adds_its_circular_segment(self):
        # Half disc of radius 1: straight edge along the x axis, arc over the top.
        plan = plan_profile([1, 0], [{"to": [-1, 0], "through": [0, 1]}])
        assert signed_area(plan) == pytest.approx(math.pi / 2)

    def test_a_plate_with_four_rounded_corners(self):
        # 50.8 x 49 mm with R2 corners: area = w*h - (4 - pi) * r^2.
        w, h, r = 25.4, 24.5, 2.0
        segments = [
            {"to": [w - r, -h]},
            {"to": [w, -h + r], "center": [w - r, -h + r]},
            {"to": [w, h - r]},
            {"to": [w - r, h], "center": [w - r, h - r]},
            {"to": [-w + r, h]},
            {"to": [-w, h - r], "center": [-w + r, h - r]},
            {"to": [-w, -h + r]},
            {"to": [-w + r, -h], "center": [-w + r, -h + r]},
        ]
        plan = plan_profile([-w + r, -h], segments, scale=0.001)
        expected_mm2 = 50.8 * 49 - (4 - math.pi) * r * r
        assert signed_area(plan) * 1e6 == pytest.approx(expected_mm2)


@pytest.fixture
def sketch():
    manager = SketchManager(MagicMock())
    manager.active_profile = MagicMock()
    return manager


class TestDrawProfile:
    def test_needs_an_active_sketch(self):
        manager = SketchManager(MagicMock())
        manager.active_profile = None
        assert "error" in manager.draw_profile([0, 0], SQUARE)

    def test_draws_every_element_in_one_call(self, sketch):
        result = sketch.draw_profile([0, 0], SQUARE)
        assert result["status"] == "created"
        assert (result["elements"], result["lines"], result["arcs"]) == (4, 4, 0)
        assert sketch.active_profile.Lines2d.AddBy2Points.call_count == 4
        assert result["winding"] == "ccw"
        assert result["reversed_to_ccw"] is False
        assert result["enclosed_area_mm2"] == pytest.approx(800.0)

    def test_a_clockwise_loop_is_reversed(self, sketch):
        clockwise = [{"to": [0, 0.02]}, {"to": [0.04, 0.02]}, {"to": [0.04, 0]}]
        result = sketch.draw_profile([0, 0], clockwise)
        assert result["winding"] == "ccw"
        assert result["reversed_to_ccw"] is True
        first = sketch.active_profile.Lines2d.AddBy2Points.call_args_list[0].args
        assert first == (0.0, 0.0, 0.04, 0.0)

    def test_as_given_keeps_a_clockwise_loop_and_says_so(self, sketch):
        clockwise = [{"to": [0, 0.02]}, {"to": [0.04, 0.02]}, {"to": [0.04, 0]}]
        result = sketch.draw_profile([0, 0], clockwise, winding="as_given")
        assert result["winding"] == "cw"
        assert result["reversed_to_ccw"] is False
        assert "note" in result

    def test_arcs_go_through_the_three_point_call(self, sketch):
        result = sketch.draw_profile([10, 0], [{"to": [-10, 0], "through": [0, 10]}], units="mm")
        assert result["arcs"] == 1
        args = sketch.active_profile.Arcs2d.AddByStartAlongEnd.call_args.args
        assert args == pytest.approx((0.01, 0.0, 0.0, 0.01, -0.01, 0.0))

    def test_a_bad_segment_draws_nothing(self, sketch):
        result = sketch.draw_profile([0, 0], [{"to": [0.04, 0]}, {"to": [0.04, 0]}])
        assert result["error"].startswith("Nothing was drawn")
        sketch.active_profile.Lines2d.AddBy2Points.assert_not_called()

    def test_a_com_failure_reports_how_far_it_got(self, sketch):
        sketch.active_profile.Lines2d.AddBy2Points.side_effect = [None, RuntimeError("boom")]
        result = sketch.draw_profile([0, 0], SQUARE)
        assert "error" in result
        assert result["elements_drawn"] == 1

    def test_unknown_units_are_refused(self, sketch):
        assert "error" in sketch.draw_profile([0, 0], SQUARE, units="in")
