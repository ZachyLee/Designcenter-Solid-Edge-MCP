"""
Unit tests for FeatureManager backend methods.

Uses unittest.mock to simulate COM objects so tests run without Solid Edge.
"""

from unittest.mock import MagicMock

import pytest


@pytest.fixture
def managers():
    """Create mock doc_manager and sketch_manager for FeatureManager."""
    doc_mgr = MagicMock()
    sketch_mgr = MagicMock()

    # Default: active document with models collection
    doc = MagicMock()
    doc_mgr.get_active_document.return_value = doc
    # Primitives are synchronous-only; an ordered document makes Solid Edge
    # raise a bare E_INVALIDARG, so the manager refuses before calling COM.
    doc.ModelingMode = 1  # seModelingModeSynchronous

    # Default: model exists (models.Count >= 1)
    models = MagicMock()
    models.Count = 1
    model = MagicMock()
    models.Item.return_value = model
    doc.Models = models

    # Default: body with faces and edges
    body = MagicMock()
    model.Body = body
    face = MagicMock()
    edge1 = MagicMock()
    edge2 = MagicMock()
    edges = MagicMock()
    edges.Count = 2
    edges.Item.side_effect = lambda i: [None, edge1, edge2][i]
    face.Edges = edges
    faces = MagicMock()
    faces.Count = 1
    faces.Item.return_value = face
    body.Faces.return_value = faces

    # Default: active profile exists
    profile = MagicMock()
    sketch_mgr.get_active_sketch.return_value = profile
    sketch_mgr.get_active_refaxis.return_value = None
    sketch_mgr.get_accumulated_profiles.return_value = []

    return doc_mgr, sketch_mgr, doc, models, model, profile


@pytest.fixture
def feature_mgr(managers):
    """Create FeatureManager with mocked dependencies."""
    from solidedge_mcp.backends.features import FeatureManager

    doc_mgr, sketch_mgr, *_ = managers
    return FeatureManager(doc_mgr, sketch_mgr)


def _planes(doc, index=1):
    """The base planes as Solid Edge 2026 gives them: Top, Right, Front (its normal is -Y)."""
    normal, along = [((0, 0, 1), (1, 0, 0)), ((1, 0, 0), (0, 1, 0)), ((0, -1, 0), (1, 0, 0))][
        index - 1
    ]
    plane = doc.RefPlanes.Item.return_value
    plane.GetNormal.return_value = normal
    plane.GetReferenceDirection.return_value = along
    plane.GetRootPoint.return_value = (0.0, 0.0, 0.0)
    return doc.RefPlanes


# ============================================================================
# ADDED SHAPES
# ============================================================================


@pytest.mark.parametrize(
    ("make", "given", "call"),
    [
        ("create_cylinder", (0, 0, 0.007, 0.005, 0.004), "AddCylinderByCenterAndRadius"),
        ("create_sphere", (0, 0, 0.007, 0.005), "AddSphereByCenterAndRadius"),
        ("create_box_by_two_points", (0, 0, 0.011, 1, 1, 0.007), "AddBoxByTwoPoints"),
    ],
)
def test_an_added_shape_starts_at_its_height(feature_mgr, managers, make, given, call):
    _, _, doc, models, _, _ = managers
    planes = _planes(doc)
    moved = planes.AddParallelByDistance.return_value
    assert getattr(feature_mgr, make)(*given)["status"] == "created"
    planes.AddParallelByDistance.assert_called_once_with(planes.Item.return_value, 0.007, 2)
    args = getattr(models, call).call_args.args
    assert args[: len(given)] == given or args[7] == pytest.approx(0.004)
    assert moved in args
    moved.Delete.assert_called_once_with()


# ============================================================================
# BOX CUTOUT
# ============================================================================


class TestBoxCutout:
    def test_success(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        ref_planes = _planes(doc)
        box_features = MagicMock()
        models.Item(1).BoxFeatures = box_features

        result = feature_mgr.create_box_cutout_by_two_points(0, 0, 0, 0.05, 0.05, 0.05)
        assert result["status"] == "created"
        assert result["type"] == "box_cutout"
        assert result["corner1"] == [0, 0, 0]
        assert result["corner2"] == [0.05, 0.05, 0.05]
        # AddCutoutByTwoPoints(x1, y1, Z1, x2, y2, Z2, dAngle, dDepth, pPlane,
        # ProfileSide, ExtentSide, vbKeyPointExtent, pKeyPointObj,
        # pKeyPointFlags); igInside = 4, igRight = 2
        box_features.AddCutoutByTwoPoints.assert_called_once_with(
            0,
            0,
            0,
            0.05,
            0.05,
            0.05,
            0,
            0.05,
            ref_planes.Item.return_value,
            4,
            2,
            False,
            None,
            0,
        )

    def test_the_cut_starts_at_the_lower_corner(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        planes = _planes(doc)
        moved = planes.AddParallelByDistance.return_value
        feature_mgr.create_box_cutout_by_two_points(0.01, 0.02, 0.005, 0.03, 0.04, 0.002)
        planes.AddParallelByDistance.assert_called_once_with(planes.Item.return_value, 0.002, 2)
        given = models.Item(1).BoxFeatures.AddCutoutByTwoPoints.call_args.args
        assert given[:7] == (0.01, 0.02, 0.005, 0.03, 0.04, 0.002, 0)
        assert given[7] == pytest.approx(0.003) and given[8:] == (moved, 4, 2, False, None, 0)
        moved.Delete.assert_called_once_with()

    def test_two_corners_at_one_height_are_refused(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        _planes(doc)
        assert "no depth" in feature_mgr.create_box_cutout_by_two_points(0, 0, 1, 1, 1, 1)["error"]
        models.Item(1).BoxFeatures.AddCutoutByTwoPoints.assert_not_called()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_box_cutout_by_two_points(0, 0, 0, 1, 1, 1)
        assert "error" in result
        assert "No base feature" in result["error"]


# ============================================================================
# BOX CUTOUT BY CENTER
# ============================================================================


class TestBoxCutoutByCenter:
    def test_success(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        ref_planes = MagicMock()
        doc.RefPlanes = ref_planes
        box_features = MagicMock()
        models.Item(1).BoxFeatures = box_features

        result = feature_mgr.create_box_cutout_by_center(0, 0, 0, 0.1, 0.1, 0.05)
        assert result["status"] == "created"
        assert result["type"] == "box_cutout"
        assert result["method"] == "by_center"
        assert result["center"] == [0, 0, 0]
        # AddCutoutByCenter(x, y, z, dWidth, dHeight, dAngle, dDepth, pPlane,
        # ProfileSide, ExtentSide, vbKeyPointExtent, pKeyPointObj,
        # pKeyPointFlags); igInside = 4, igRight = 2
        box_features.AddCutoutByCenter.assert_called_once_with(
            0,
            0,
            0,
            0.1,
            0.1,
            0,
            0.05,
            ref_planes.Item.return_value,
            4,
            2,
            False,
            None,
            0,
        )

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_box_cutout_by_center(0, 0, 0, 1, 1, 1)
        assert "error" in result
        assert "No base feature" in result["error"]


# ============================================================================
# BOX CUTOUT BY THREE POINTS
# ============================================================================


class TestBoxCutoutByThreePoints:
    def test_success(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        ref_planes = MagicMock()
        doc.RefPlanes = ref_planes
        box_features = MagicMock()
        models.Item(1).BoxFeatures = box_features

        result = feature_mgr.create_box_cutout_by_three_points(0, 0, 0, 0.1, 0, 0, 0, 0.1, 0)
        assert result["status"] == "created"
        assert result["type"] == "box_cutout"
        assert result["method"] == "by_three_points"
        # AddCutoutByThreePoints(x1, y1, Z1, x2, y2, Z2, x3, y3, z3, dDepth,
        # pPlane, ProfileSide, ExtentSide, vbKeyPointExtent, pKeyPointObj,
        # pKeyPointFlags); igInside = 4, igRight = 2
        box_features.AddCutoutByThreePoints.assert_called_once_with(
            0,
            0,
            0,
            0.1,
            0,
            0,
            0,
            0.1,
            0,
            0.1,
            ref_planes.Item.return_value,
            4,
            2,
            False,
            None,
            0,
        )

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_box_cutout_by_three_points(0, 0, 0, 1, 0, 0, 0, 1, 0)
        assert "error" in result
        assert "No base feature" in result["error"]


# ============================================================================
# CYLINDER CUTOUT
# ============================================================================


class TestCylinderCutout:
    def test_success(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        ref_planes = _planes(doc)
        cyl_features = MagicMock()
        models.Item(1).CylinderFeatures = cyl_features

        result = feature_mgr.create_cylinder_cutout(0, 0, 0, 0.01, 0.05)
        assert result["status"] == "created"
        assert result["type"] == "cylinder_cutout"
        assert result["radius"] == 0.01
        assert result["height"] == 0.05
        # x, y, z, dRadius, dDepth, pPlane, ProfileSide igLeft, ExtentSide igRight, ...
        cyl_features.AddCutoutByCenterAndRadius.assert_called_once_with(
            0, 0, 0, 0.01, 0.05, ref_planes.Item.return_value, 1, 2, False, None, 0
        )
        ref_planes.AddParallelByDistance.assert_not_called()

    @pytest.mark.parametrize(
        ("point", "plane", "apart", "side"),
        [
            ((0.01, 0.02, 0.002), 1, 0.002, 2),
            ((0.01, 0.02, -0.004), 1, 0.004, 1),
            ((0.01, 0.02, 0.002), 2, 0.01, 2),
            ((0.01, 0.02, 0.002), 3, 0.02, 1),
        ],
    )
    def test_the_cut_starts_at_its_point(self, feature_mgr, managers, point, plane, apart, side):
        """Solid Edge drops the point onto the plane, so the plane is put at the start."""
        _, _, doc, models, _, _ = managers
        planes = _planes(doc, plane)
        moved = planes.AddParallelByDistance.return_value
        feature_mgr.create_cylinder_cutout(*point, 0.005, 0.003, plane_index=plane)
        planes.Item.assert_called_once_with(plane)
        planes.AddParallelByDistance.assert_called_once_with(planes.Item.return_value, apart, side)
        cut = models.Item(1).CylinderFeatures.AddCutoutByCenterAndRadius
        cut.assert_called_once_with(*point, 0.005, 0.003, moved, 1, 2, False, None, 0)
        moved.Delete.assert_called_once_with()

    def test_the_plane_goes_when_the_cut_fails(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        _planes(doc)
        cut = models.Item(1).CylinderFeatures.AddCutoutByCenterAndRadius
        cut.side_effect = RuntimeError("refused")
        assert "error" in feature_mgr.create_cylinder_cutout(0, 0, 0.002, 0.005, 0.003)
        doc.RefPlanes.AddParallelByDistance.return_value.Delete.assert_called_once_with()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_cylinder_cutout(0, 0, 0, 0.01, 0.05)
        assert "error" in result
        assert "No base feature" in result["error"]


# ============================================================================
# SPHERE CUTOUT
# ============================================================================


class TestSphereCutout:
    def test_success(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        ref_planes = _planes(doc)
        sph_features = MagicMock()
        models.Item(1).SphereFeatures = sph_features

        result = feature_mgr.create_sphere_cutout(0, 0, 0, 0.02)
        assert result["status"] == "created"
        assert result["type"] == "sphere_cutout"
        assert result["radius"] == 0.02
        sph_features.AddCutoutByCenterAndRadius.assert_called_once_with(
            0, 0, 0, 0.02, ref_planes.Item.return_value, 1, 2, False, False, None, 0
        )

    def test_the_plane_goes_through_the_center(self, feature_mgr, managers):
        _, _, doc, models, _, _ = managers
        planes = _planes(doc)
        moved = planes.AddParallelByDistance.return_value
        feature_mgr.create_sphere_cutout(0.01, 0.02, -0.003, 0.02)
        planes.AddParallelByDistance.assert_called_once_with(planes.Item.return_value, 0.003, 1)
        models.Item(1).SphereFeatures.AddCutoutByCenterAndRadius.assert_called_once_with(
            0.01, 0.02, -0.003, 0.02, moved, 1, 2, False, False, None, 0
        )
        moved.Delete.assert_called_once_with()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_sphere_cutout(0, 0, 0, 0.02)
        assert "error" in result
        assert "No base feature" in result["error"]


class TestSynchronousGuard:
    """Primitives are synchronous-only features.

    In an ordered part Solid Edge answers Models.AddBoxByCenter with a bare
    0x80070057 E_INVALIDARG. Verified against Solid Edge 2026: the identical
    call succeeds once ModelingMode is switched, so the manager checks the
    mode instead of letting the call fail without explanation.
    """

    def test_empty_ordered_part_is_switched_automatically(self, feature_mgr, managers):
        doc_mgr, _, doc, models, _, _ = managers
        doc.ModelingMode = 2  # ordered
        models.Count = 0

        result = feature_mgr.create_box_by_center(0, 0, 0, 0.05, 0.04, 0.03)
        assert "error" not in result
        assert doc.ModelingMode == 1

    def test_already_synchronous_is_untouched(self, feature_mgr, managers):
        doc_mgr, _, doc, models, _, _ = managers
        doc.ModelingMode = 1
        models.Count = 3

        result = feature_mgr.create_box_by_center(0, 0, 0, 0.05, 0.04, 0.03)
        assert "error" not in result

    def test_cylinder_rejects_a_zero_dimension(self, feature_mgr, managers):
        result = feature_mgr.create_cylinder(0, 0, 0, radius=0.0, height=0.05)
        assert "must be positive" in result["error"]


# ============================================================================
# A PART THAT KEEPS ITS HISTORY, AND AN IMPORTED ONE
# ============================================================================


@pytest.fixture
def ordered(feature_mgr, managers, monkeypatch):
    """An ordered part. Returns a function that says which features it has."""
    from solidedge_mcp.backends.features import _primitives

    _, sketch, doc, _, model, _ = managers
    doc.ModelingMode = 2
    doc.RefPlanes.Count = 5
    kinds = []
    monkeypatch.setattr(_primitives, "enumerate_features", lambda doc: [{"type": k} for k in kinds])
    converted = MagicMock(side_effect=lambda doc: setattr(doc, "ModelingMode", 1))
    monkeypatch.setattr(_primitives.sync_edits, "ensure_synchronous", converted)
    for name in ("create_sketch_on_plane_index", "close_sketch", "draw_line", "draw_circle"):
        getattr(sketch, name).return_value = {}
    for name in ("draw_arc", "set_axis_of_revolution"):
        getattr(sketch, name).return_value = {}

    def has(*types):
        kinds[:] = types
        return converted

    return has


@pytest.fixture
def sheet(ordered, managers, monkeypatch):
    """A synchronous sheet metal part, where a cut step takes 1 mm3 of 6."""
    from solidedge_mcp.backends.features import FeatureManager

    doc = managers[2]
    doc.Type, doc.ModelingMode = 4, 1
    body = managers[4].Body
    body.Volume = 6e-9
    _planes(doc)

    def cut(self, *_):
        assert doc.ModelingMode == 2
        body.Volume = 5e-9
        return {}

    for name in ("create_extruded_cutout", "create_revolved_cutout"):
        monkeypatch.setattr(FeatureManager, name, cut)
    return ordered("tab")


SHEET_CUTS = [
    ("create_box_cutout_by_two_points", (0, 0, 0, 0.01, 0.01, 0.01)),
    ("create_cylinder_cutout", (0, 0, 0, 0.003, 0.01)),
    ("create_sphere_cutout", (0, 0, 0, 0.005)),
]


@pytest.mark.parametrize(("make", "given"), SHEET_CUTS)
class TestSynchronousSheetMetal:
    """The direct cuts take Solid Edge down there, so they are never called."""

    def _no_direct_cut(self, model):
        model.BoxFeatures.AddCutoutByTwoPoints.assert_not_called()
        model.CylinderFeatures.AddCutoutByCenterAndRadius.assert_not_called()
        model.SphereFeatures.AddCutoutByCenterAndRadius.assert_not_called()

    def test_the_cut_is_a_step_made_synchronous(self, feature_mgr, managers, sheet, make, given):
        result = getattr(feature_mgr, make)(*given)
        assert result["status"] == "created" and "note" not in result
        sheet.assert_called_once()
        assert managers[2].ModelingMode == 1
        self._no_direct_cut(managers[4])

    def test_a_cut_that_stays_a_step_stays_in_sight(
        self, feature_mgr, managers, sheet, make, given
    ):
        doc, body = managers[2], managers[4].Body

        def hidden(doc):
            doc.ModelingMode, body.Volume = 1, 6e-9

        sheet.side_effect = hidden
        result = getattr(feature_mgr, make)(*given)
        assert "ordered mode" in result["note"]
        assert doc.ModelingMode == 2
        self._no_direct_cut(managers[4])

    def test_a_refused_cut_leaves_the_part_synchronous(
        self, feature_mgr, managers, sheet, make, given
    ):
        managers[1].create_sketch_on_plane_index.return_value = {"error": "no"}
        assert getattr(feature_mgr, make)(*given)["error"] == "no"
        assert managers[2].ModelingMode == 1
        self._no_direct_cut(managers[4])


HISTORY = ("body", "extruded cutout")


@pytest.mark.parametrize(
    ("make", "given", "calls"),
    [
        ("create_cylinder_cutout", (0.01, 0.02, 0.007, 0.005, 0.004), "ExtrudedCutouts"),
        ("create_sphere_cutout", (0.01, 0.02, 0.007, 0.005), "RevolvedCutouts"),
        ("create_box_cutout_by_two_points", (0, 0, 0.011, 1, 1, 0.007), "ExtrudedCutouts"),
    ],
)
def test_a_cut_is_a_step_on_a_part_with_history(feature_mgr, managers, ordered, make, given, calls):
    _, sketch, doc, _, model, _ = managers
    converted = ordered(*HISTORY)
    sketch.get_active_refaxis.return_value = MagicMock()
    planes = _planes(doc)
    reply = getattr(feature_mgr, make)(*given)
    assert reply["made_as"] == "a new step in the part's history"
    planes.AddParallelByDistance.assert_called_once_with(planes.Item.return_value, 0.007, 2)
    sketch.create_sketch_on_plane_index.assert_called_once_with(5)
    args = getattr(model, calls).AddFiniteMulti.call_args.args
    assert args[-2:] == (2, pytest.approx(0.004 if calls == "ExtrudedCutouts" else 6.283185))
    # The plane belongs to the step now, and the history stays.
    planes.AddParallelByDistance.return_value.Delete.assert_not_called()
    converted.assert_not_called()
    assert doc.ModelingMode == 2


@pytest.mark.parametrize(
    ("make", "given", "call"),
    [
        ("create_cylinder", (0, 0, 0, 0.005, 0.004), "AddFiniteExtrudedProtrusion"),
        ("create_sphere", (0, 0, 0, 0.005), "AddFiniteRevolvedProtrusion"),
        ("create_box_by_two_points", (0, 0, 0, 1, 1, 0.004), "AddFiniteExtrudedProtrusion"),
        ("create_box_by_center", (0, 0, 0, 1, 1, 0.004), "AddFiniteExtrudedProtrusion"),
        ("create_box_by_three_points", (0, 0, 0, 1, 0, 0, 1, 1, 0), "AddFiniteExtrudedProtrusion"),
    ],
)
def test_an_added_shape_is_a_step_on_a_part_with_history(
    feature_mgr, managers, ordered, make, given, call
):
    _, sketch, doc, models, _, _ = managers
    ordered("extruded protrusion")
    sketch.get_active_refaxis.return_value = MagicMock()
    _planes(doc)
    assert getattr(feature_mgr, make)(*given)["made_as"] == "a new step in the part's history"
    getattr(models, call).assert_called_once()


def test_the_corners_are_drawn_in_the_axes_of_the_plane(feature_mgr, managers, ordered):
    _, sketch, doc, _, _, _ = managers
    ordered(*HISTORY)
    # Front plane: its normal is -Y, so its own y is the part's Z.
    planes = _planes(doc, 3)
    feature_mgr.create_box_cutout_by_two_points(0.01, 0.08, 0.02, 0.03, 0.07, 0.05, plane_index=3)
    planes.AddParallelByDistance.assert_called_once_with(planes.Item.return_value, 0.08, 1)
    corners = [call.args[:2] for call in sketch.draw_line.call_args_list]
    assert corners == [(0.01, 0.02), (0.03, 0.02), (0.03, 0.05), (0.01, 0.05)]


def test_an_imported_part_is_changed_directly(feature_mgr, managers, ordered):
    _, sketch, doc, _, model, _ = managers
    converted = ordered("body")
    _planes(doc)
    reply = feature_mgr.create_cylinder_cutout(0, 0, 0, 0.005, 0.004)
    assert reply["made_as"] == "a direct change of the shape"
    converted.assert_called_once_with(doc)
    model.CylinderFeatures.AddCutoutByCenterAndRadius.assert_called_once()
    sketch.create_sketch_on_plane_index.assert_not_called()


@pytest.mark.parametrize("own", [True, False])
def test_a_step_that_fails_leaves_nothing_behind(feature_mgr, managers, ordered, own):
    _, sketch, doc, _, model, _ = managers
    ordered(*HISTORY)
    moved = _planes(doc).AddParallelByDistance.return_value
    users, ours = MagicMock(), MagicMock()
    sketch.active_sketch = users
    if own:

        def drawn(_):
            sketch.active_sketch = ours
            return {}

        sketch.create_sketch_on_plane_index.side_effect = drawn
        model.ExtrudedCutouts.AddFiniteMulti.side_effect = RuntimeError("no")
    else:
        sketch.create_sketch_on_plane_index.return_value = {"error": "no"}
    assert "no" in feature_mgr.create_cylinder_cutout(0, 0, 0.007, 0.005, 0.004)["error"]
    moved.Delete.assert_called_once_with()
    users.Delete.assert_not_called()
    assert ours.Delete.called is own


@pytest.mark.parametrize("given", [(0, 0, 0, 0.005, 0.0), (0, 0, 0, 0.0, 0.005)])
def test_a_step_without_a_size_is_refused(feature_mgr, managers, ordered, given):
    _, sketch, doc, _, _, _ = managers
    ordered(*HISTORY)
    _planes(doc)
    assert "no size" in feature_mgr.create_cylinder_cutout(*given)["error"]
    sketch.create_sketch_on_plane_index.assert_not_called()


def test_a_cut_through_air_says_so(feature_mgr, managers):
    import pythoncom

    _, _, doc, _, model, _ = managers
    _planes(doc)
    refused = pythoncom.com_error(-2147024809, "Exception occurred.", None, None)
    model.CylinderFeatures.AddCutoutByCenterAndRadius.side_effect = refused
    error = feature_mgr.create_cylinder_cutout(9, 0, 0, 0.005, 0.004)["error"]
    assert "no material" in error and "COM" not in error


def test_the_refusal_gives_no_advice_that_cannot_be_followed(feature_mgr, managers):
    _, _, doc, _, _, _ = managers
    doc.ModelingMode = 2
    error = feature_mgr._require_synchronous(doc)["error"]
    assert "allow_mode_switch" not in error and "new step" in error
