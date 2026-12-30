"""
Unit tests for FeatureManager backend methods.

Uses unittest.mock to simulate COM objects so tests run without Solid Edge.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def managers():
    """Create mock doc_manager and sketch_manager for FeatureManager."""
    doc_mgr = MagicMock()
    sketch_mgr = MagicMock()

    # Default: active document with models collection
    doc = MagicMock()
    doc_mgr.get_active_document.return_value = doc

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


# ============================================================================
# ROUNDS AND CHAMFERS ON EDGES NAMED BY THEIR NUMBER
# ============================================================================


class TestOnEdges:
    """method="on_edges": one feature on the named edges, or an unchanged part."""

    @pytest.fixture
    def part(self, managers, feature_mgr, monkeypatch):
        """A solid with edges 5, 6 and 7 (7 smooth). ``works``: does this list of edges build?"""
        from solidedge_mcp.backends.features import _rounds_chamfers as module

        doc, model = managers[2], managers[4]
        state = SimpleNamespace(
            model=model,
            features=["Body"],
            works=lambda ids: True,
            raises=False,
            sound=True,
            takes=1e-7,
        )
        model.Body.Volume = 1e-3
        monkeypatch.setattr(
            module, "edge_by_id", lambda body, n: f"edge{n}" if n in (5, 6, 7) else None
        )
        monkeypatch.setattr(
            module, "describe_edge", lambda edge, n: {"length": 0.1, "smooth": n == 7}
        )
        monkeypatch.setattr(
            module.body_check,
            "check",
            lambda doc: {"sound": state.sound or len(state.features) == 1},
        )

        def add(count, edges, *_rest):
            if not state.works([int(each[4:]) for each in edges]):
                if state.raises:
                    raise RuntimeError("E_FAIL")
                state.features.append("Dead_1")
                return
            state.features.append(f"New_{len(state.features)}")
            model.Body.Volume = 1e-3 - state.takes

        def undo():
            state.features[:] = ["Body"]
            model.Body.Volume = 1e-3

        model.Rounds.Add.side_effect = add
        model.Chamfers.AddEqualSetback.side_effect = add
        doc.Undo.side_effect = undo
        monkeypatch.setattr(feature_mgr, "_feature_names", lambda: list(state.features))
        monkeypatch.setattr(feature_mgr, "_delete_features_added_since", lambda names: [])
        return state

    def test_a_round_takes_a_radius_per_edge_in_one_feature(self, feature_mgr, part):
        result = feature_mgr.create_round_on_edges(0.002, [5, 6, 5])
        part.model.Rounds.Add.assert_called_once_with(2, ["edge5", "edge6"], [0.002, 0.002])
        assert result["edges_changed"] == 2 and result["feature_name"] == "New_1"

    def test_a_chamfer_takes_one_setback(self, feature_mgr, part):
        result = feature_mgr.create_chamfer_on_edges(0.001, [6])
        part.model.Chamfers.AddEqualSetback.assert_called_once_with(1, ["edge6"], 0.001)
        assert result["status"] == "created" and result["distance"] == 0.001

    @pytest.mark.parametrize(
        ("ids", "words"), [([5, 99], "Edge 99"), ([7, 5], "Edge 7"), ([], "edge_ids")]
    )
    def test_wrong_edges_are_refused_before_any_change(self, feature_mgr, part, ids, words):
        assert words in feature_mgr.create_round_on_edges(0.002, ids)["error"]
        assert "radius" in feature_mgr.create_round_on_edges(0, [5])["error"]
        part.model.Rounds.Add.assert_not_called()

    @pytest.mark.parametrize("raises", [True, False])
    def test_the_edge_that_fails_is_named_and_nothing_stays(self, feature_mgr, part, raises):
        part.works, part.raises = lambda ids: 6 not in ids, raises
        result = feature_mgr.create_round_on_edges(0.05, [5, 6])
        assert result["edge_ids"] == [6] and "Edge 6 failed" in result["error"]
        assert "unchanged" in result["error"] and part.features == ["Body"]

    def test_an_undo_is_never_made_for_a_call_that_recorded_nothing(
        self, managers, feature_mgr, part
    ):
        part.works, part.raises = lambda ids: False, True
        feature_mgr.create_round_on_edges(0.05, [5])
        managers[2].Undo.assert_not_called()  # it would take the user's own last edit back

    def test_the_tools_pass_the_numbers(self):
        from solidedge_mcp.tools.features import _rounds_chamfers as tools

        with patch.object(tools, "feature_manager") as manager:
            tools.create_round(method="on_edges", radius=0.002, edge_ids=[5])
            tools.create_chamfer(method="on_edges", distance=0.001, edge_ids=[6])
        manager.create_round_on_edges.assert_called_once_with(radius=0.002, edge_ids=[5])
        manager.create_chamfer_on_edges.assert_called_once_with(distance=0.001, edge_ids=[6])

    def test_edges_that_only_fail_together(self, feature_mgr, part):
        part.works = lambda ids: len(ids) == 1
        result = feature_mgr.create_round_on_edges(0.05, [5, 6])
        assert "not together" in result["error"] and part.features == ["Body"]

    def test_a_damaged_solid_is_taken_away(self, feature_mgr, part):
        part.sound = False
        assert "damaged" in feature_mgr.create_chamfer_on_edges(0.001, [5])["error"]
        assert part.features == ["Body"]

    def test_a_chamfer_that_cuts_far_too_much_is_taken_back(self, feature_mgr, part):
        part.takes = 787e-9  # what Solid Edge did to a sheet metal edge at 0.2 mm
        result = feature_mgr.create_chamfer_on_edges(0.0002, [5])
        assert "far more" in result["error"] and part.features == ["Body"]

    def test_sheet_metal_goes_to_ordered_and_back_when_refused(self, managers, feature_mgr, part):
        doc = managers[2]
        doc.Type, doc.ModelingMode = 4, 1
        assert "error" not in feature_mgr.create_round_on_edges(0.002, [5])
        assert doc.ModelingMode == 2
        doc.Undo()
        doc.ModelingMode, part.works = 1, lambda ids: False
        assert "error" in feature_mgr.create_round_on_edges(0.002, [5])
        assert doc.ModelingMode == 1


# ============================================================================
# ROUNDS (FILLETS)
# ============================================================================


class TestCreateRound:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_round(0.002)
        assert result["status"] == "created"
        assert result["type"] == "round"
        assert result["radius"] == 0.002
        assert result["edge_count"] == 2
        model.Rounds.Add.assert_called_once()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_round(0.002)
        assert "error" in result
        assert "No features" in result["error"]

    def test_no_faces(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        faces = MagicMock()
        faces.Count = 0
        model.Body.Faces.return_value = faces
        result = feature_mgr.create_round(0.002)
        assert "error" in result
        assert "No faces" in result["error"]


# ============================================================================
# CHAMFERS
# ============================================================================


class TestCreateChamfer:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_chamfer(0.001)
        assert result["status"] == "created"
        assert result["type"] == "chamfer"
        assert result["distance"] == 0.001
        assert result["edge_count"] == 2
        model.Chamfers.AddEqualSetback.assert_called_once()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_chamfer(0.001)
        assert "error" in result
        assert "No features" in result["error"]


# ============================================================================
# ROUND ON FACE (SELECTIVE)
# ============================================================================


class TestCreateRoundOnFace:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_round_on_face(0.002, 0)
        assert result["status"] == "created"
        assert result["type"] == "round"
        assert result["radius"] == 0.002
        assert result["face_index"] == 0
        assert result["edge_count"] == 2
        model.Rounds.Add.assert_called_once()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_round_on_face(0.002, 0)
        assert "error" in result

    def test_invalid_face_index(self, feature_mgr, managers):
        result = feature_mgr.create_round_on_face(0.002, 99)
        assert "error" in result
        assert "Invalid face index" in result["error"]

    def test_face_no_edges(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        face = MagicMock()
        no_edges = MagicMock()
        no_edges.Count = 0
        face.Edges = no_edges
        faces = MagicMock()
        faces.Count = 1
        faces.Item.return_value = face
        model.Body.Faces.return_value = faces
        result = feature_mgr.create_round_on_face(0.002, 0)
        assert "error" in result
        assert "no edges" in result["error"]


# ============================================================================
# CHAMFER ON FACE (SELECTIVE)
# ============================================================================


class TestCreateChamferOnFace:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_chamfer_on_face(0.001, 0)
        assert result["status"] == "created"
        assert result["type"] == "chamfer"
        assert result["distance"] == 0.001
        assert result["face_index"] == 0
        assert result["edge_count"] == 2
        model.Chamfers.AddEqualSetback.assert_called_once()

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_chamfer_on_face(0.001, 0)
        assert "error" in result

    def test_invalid_face_index(self, feature_mgr, managers):
        result = feature_mgr.create_chamfer_on_face(0.001, 99)
        assert "error" in result
        assert "Invalid face index" in result["error"]


# ============================================================================
# UNEQUAL CHAMFER
# ============================================================================


class TestChamferUnequal:
    def _make_fm_with_body(self):
        from solidedge_mcp.backends.features import FeatureManager

        dm = MagicMock()
        sm = MagicMock()
        fm = FeatureManager(dm, sm)

        doc = MagicMock()
        dm.get_active_document.return_value = doc
        model = MagicMock()
        doc.Models.Count = 1
        doc.Models.Item.return_value = model
        body = MagicMock()
        model.Body = body

        edge1, edge2 = MagicMock(), MagicMock()
        face = MagicMock()
        face_edges = MagicMock()
        face_edges.Count = 2
        face_edges.Item.side_effect = lambda i: [None, edge1, edge2][i]
        face.Edges = face_edges

        faces = MagicMock()
        faces.Count = 3
        faces.Item.return_value = face
        body.Faces.return_value = faces

        return fm, model, face

    def test_success(self):
        fm, model, face = self._make_fm_with_body()
        result = fm.create_chamfer_unequal(0.009, 0.001, face_index=0)
        assert result["status"] == "created"
        assert result["type"] == "chamfer_unequal"
        assert result["distance1"] == 0.009
        assert result["distance2"] == 0.001
        model.Chamfers.AddUnequalSetback.assert_called_once()

    def test_no_features(self):
        from solidedge_mcp.backends.features import FeatureManager

        dm = MagicMock()
        sm = MagicMock()
        fm = FeatureManager(dm, sm)
        doc = MagicMock()
        dm.get_active_document.return_value = doc
        doc.Models.Count = 0
        result = fm.create_chamfer_unequal(0.009, 0.001)
        assert "error" in result


# ============================================================================
# ANGLE CHAMFER
# ============================================================================


class TestChamferAngle:
    def _make_fm_with_body(self):
        from solidedge_mcp.backends.features import FeatureManager

        dm = MagicMock()
        sm = MagicMock()
        fm = FeatureManager(dm, sm)

        doc = MagicMock()
        dm.get_active_document.return_value = doc
        model = MagicMock()
        doc.Models.Count = 1
        doc.Models.Item.return_value = model
        body = MagicMock()
        model.Body = body

        edge1 = MagicMock()
        face = MagicMock()
        face_edges = MagicMock()
        face_edges.Count = 1
        face_edges.Item.return_value = edge1
        face.Edges = face_edges

        faces = MagicMock()
        faces.Count = 3
        faces.Item.return_value = face
        body.Faces.return_value = faces

        return fm, model, face

    def test_success(self):
        fm, model, face = self._make_fm_with_body()
        result = fm.create_chamfer_angle(0.003, 45.0, face_index=0)
        assert result["status"] == "created"
        assert result["type"] == "chamfer_angle"
        assert result["angle_degrees"] == 45.0
        model.Chamfers.AddSetbackAngle.assert_called_once()

    def test_no_features(self):
        from solidedge_mcp.backends.features import FeatureManager

        dm = MagicMock()
        sm = MagicMock()
        fm = FeatureManager(dm, sm)
        doc = MagicMock()
        dm.get_active_document.return_value = doc
        doc.Models.Count = 0
        result = fm.create_chamfer_angle(0.003, 45.0)
        assert "error" in result


# ============================================================================
# VARIABLE ROUND
# ============================================================================


class TestVariableRound:
    """Rounds.AddVariable takes per-vertex radii and a VertexArray."""

    def test_unsupported(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_variable_round([0.001, 0.002])
        assert result["unsupported"] is True
        assert result["type"] == "variable_round"
        assert result["radii"] == [0.001, 0.002]
        assert "VertexArray" in result["error"]
        model.Rounds.AddVariable.assert_not_called()

    def test_unsupported_on_specific_face(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_variable_round([0.001], face_index=0)
        assert result["unsupported"] is True
        assert result["face_index"] == 0
        model.Rounds.AddVariable.assert_not_called()


# ============================================================================
# BLEND
# ============================================================================


class TestBlend:
    """Blends.Add takes select sets, not edges.

    Verified on Solid Edge 2026: passing a flat list of Edge objects fails
    with a bare E_FAIL for every face of a box and for the whole body, with
    the count both as 1 and as the real length. Rounds.Add does take an
    EdgeSetArray, so create_round reaches the same geometry.
    """

    def test_it_reports_unsupported_without_touching_com(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers

        result = feature_mgr.create_blend(0.002)

        assert result["unsupported"] is True
        assert "create_round" in result["error"]
        model.Blends.Add.assert_not_called()

    def test_a_named_face_is_reported_back(self, feature_mgr, managers):
        result = feature_mgr.create_blend(0.002, face_index=3)

        assert result["face_index"] == 3
        assert result["radius"] == 0.002


# ============================================================================
# CREATE CHAMFER UNEQUAL ON FACE
# ============================================================================


class TestCreateChamferUnequalOnFace:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        face = model.Body.Faces.return_value.Item.return_value
        result = feature_mgr.create_chamfer_unequal_on_face(0.002, 0.004, 0)
        assert result["status"] == "created"
        assert result["type"] == "chamfer_unequal_on_face"
        assert result["distance1"] == 0.002
        assert result["distance2"] == 0.004
        # AddUnequalSetback(ReferenceFace, NumberOfEdgeSets, EdgeSetArray,
        # SetbackDistance1, SetbackDistance2)
        args = model.Chamfers.AddUnequalSetback.call_args.args
        assert len(args) == 5
        assert args[0] is face
        assert args[1] == len(args[2])
        assert args[3:] == (0.002, 0.004)

    def test_no_base_feature(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_chamfer_unequal_on_face(0.002, 0.004, 0)
        assert "error" in result
        assert "No features" in result["error"]

    def test_invalid_face_index(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        body = model.Body
        faces = body.Faces.return_value
        faces.Count = 1

        result = feature_mgr.create_chamfer_unequal_on_face(0.002, 0.004, 5)
        assert "error" in result
        assert "face index" in result["error"]


# ============================================================================
# ROUND BLEND
# ============================================================================


class TestCreateRoundBlend:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_round_blend(0, 0, 0.002)
        assert result["status"] == "created"
        assert result["type"] == "round_blend"
        model.Rounds.AddBlend.assert_called_once()

    def test_no_model(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_round_blend(0, 0, 0.002)
        assert "error" in result

    def test_invalid_face_index(self, feature_mgr, managers):
        _, _, _, _, _, _ = managers
        result = feature_mgr.create_round_blend(99, 0, 0.002)
        assert "error" in result
        assert "Invalid face_index1" in result["error"]


# ============================================================================
# ROUND SURFACE BLEND
# ============================================================================


class TestCreateRoundSurfaceBlend:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        face = model.Body.Faces.return_value.Item.return_value
        result = feature_mgr.create_round_surface_blend(0, 0, 0.002)
        assert result["status"] == "created"
        assert result["type"] == "round_surface_blend"
        # AddSurfaceBlend(LeftWallFace, LeftFaceSide, RightWallFace,
        # RightFaceSide, Radius, TrimInput, TrimOutput); igRight = 2
        model.Rounds.AddSurfaceBlend.assert_called_once_with(face, 2, face, 2, 0.002, True, True)

    def test_no_model(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_round_surface_blend(0, 0, 0.002)
        assert "error" in result

    def test_invalid_face_index(self, feature_mgr, managers):
        _, _, _, _, _, _ = managers
        result = feature_mgr.create_round_surface_blend(0, 99, 0.002)
        assert "error" in result
        assert "Invalid face_index2" in result["error"]


# ============================================================================
# BLEND VARIABLE
# ============================================================================


class TestCreateBlendVariable:
    """Blends.AddVariable takes per-vertex radii and a VertexArray."""

    def test_unsupported(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_blend_variable(0.001, 0.003)
        assert result["unsupported"] is True
        assert result["radius1"] == 0.001
        assert result["radius2"] == 0.003
        assert "VertexArray" in result["error"]
        model.Blends.AddVariable.assert_not_called()

    def test_unsupported_on_specific_face(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_blend_variable(0.001, 0.003, face_index=0)
        assert result["unsupported"] is True
        assert result["face_index"] == 0
        model.Blends.AddVariable.assert_not_called()


# ============================================================================
# BLEND SURFACE
# ============================================================================


class TestCreateBlendSurface:
    def test_success(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        face = model.Body.Faces.return_value.Item.return_value
        result = feature_mgr.create_blend_surface(0, 0, radius=0.002)
        assert result["status"] == "created"
        assert result["type"] == "blend_surface"
        assert result["radius"] == 0.002
        # AddSurfaceBlend(LeftWallFace, LeftFaceSide, RightWallFace,
        # RightFaceSide, Radius, TrimInput, TrimOutput, [RollOnSet],
        # [TangentHoldLine], [UseFullRadius], [BlendShapeType],
        # [BlendShapeValue]); igRight = 2. The five trailing parameters are
        # optional by the type library but Solid Edge answers a short call
        # with E_POINTER, so they are supplied.
        model.Blends.AddSurfaceBlend.assert_called_once_with(
            face, 2, face, 2, 0.002, True, True, None, None, False, 0, 0.0
        )

    def test_radius_required(self, feature_mgr, managers):
        _, _, _, _, model, _ = managers
        result = feature_mgr.create_blend_surface(0, 0)
        assert "error" in result
        assert "Radius" in result["error"]
        model.Blends.AddSurfaceBlend.assert_not_called()

    def test_no_model(self, feature_mgr, managers):
        _, _, _, models, _, _ = managers
        models.Count = 0
        result = feature_mgr.create_blend_surface(0, 0, radius=0.002)
        assert "error" in result

    def test_invalid_face_index(self, feature_mgr, managers):
        _, _, _, _, _, _ = managers
        result = feature_mgr.create_blend_surface(0, 99, radius=0.002)
        assert "error" in result
        assert "Invalid face_index2" in result["error"]
