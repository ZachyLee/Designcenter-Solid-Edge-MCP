"""A feature call that built nothing must not leave its dead node in the tree."""

from __future__ import annotations

from unittest.mock import MagicMock

from solidedge_mcp.backends.features._base import FeatureManagerBase, verifies_geometry
from solidedge_mcp.backends.sketching import SketchManager


class _Feature:
    def __init__(self, fails: bool = False) -> None:
        self.deleted = False
        self._fails = fails

    def Delete(self) -> None:  # noqa: N802 - COM member name
        if self._fails:
            raise RuntimeError("will not delete")
        self.deleted = True


class _Doc:
    """A plain stand-in: the cleanup refuses to act on a mocked document."""


def _manager(names_now: list[str], features: dict[str, _Feature]) -> FeatureManagerBase:
    manager = FeatureManagerBase.__new__(FeatureManagerBase)
    manager.doc_manager = MagicMock()
    manager.doc_manager.get_active_document.return_value = _Doc()
    manager._enumerate_features = lambda doc: [
        {"name": name} for name in names_now if not getattr(features.get(name), "deleted", False)
    ]
    manager._get_feature_by_index = lambda index: (features.get(names_now[index]), None)
    return manager


class TestFeatureNames:
    def test_reads_the_tree_in_order(self):
        assert _manager(["A", "B"], {})._feature_names() == ["A", "B"]

    def test_a_mocked_document_reads_as_unknown(self):
        manager = _manager(["A"], {})
        manager.doc_manager.get_active_document.return_value = MagicMock()
        assert manager._feature_names() is None

    def test_no_document_reads_as_unknown(self):
        manager = _manager(["A"], {})
        manager.doc_manager.get_active_document.side_effect = RuntimeError("none")
        assert manager._feature_names() is None


class TestDeleteFeaturesAddedSince:
    def test_only_the_new_feature_is_deleted(self):
        features = {"Plate": _Feature(), "Cut_1": _Feature(), "Cut_2": _Feature()}
        manager = _manager(["Plate", "Cut_1", "Cut_2"], features)
        assert manager._delete_features_added_since(["Plate", "Cut_1"]) == ["Cut_2"]
        assert features["Cut_2"].deleted
        assert not features["Plate"].deleted
        assert not features["Cut_1"].deleted

    def test_nothing_new_deletes_nothing(self):
        features = {"Plate": _Feature()}
        manager = _manager(["Plate"], features)
        assert manager._delete_features_added_since(["Plate"]) == []
        assert not features["Plate"].deleted

    def test_an_unknown_tree_before_deletes_nothing(self):
        features = {"Plate": _Feature()}
        manager = _manager(["Plate"], features)
        assert manager._delete_features_added_since(None) == []
        assert not features["Plate"].deleted

    def test_a_feature_that_will_not_delete_is_not_listed(self):
        features = {"Plate": _Feature(), "Cut_1": _Feature(fails=True)}
        manager = _manager(["Plate", "Cut_1"], features)
        assert manager._delete_features_added_since(["Plate"]) == []


class _Verified:
    """The smallest object @verifies_geometry can decorate."""

    _no_geometry_created = staticmethod(FeatureManagerBase._no_geometry_created)

    def __init__(self, snapshots, removed):
        self._snapshots = iter(snapshots)
        self._removed = removed
        self.cleanup_called_with = "not called"

    def _geometry_snapshot(self):
        return next(self._snapshots)

    def _feature_names(self):
        return ["Plate"]

    def _delete_features_added_since(self, names_before):
        self.cleanup_called_with = names_before
        return self._removed

    @verifies_geometry
    def create_extruded_cutout_through_all(self):
        return {"status": "created", "type": "extruded_cutout_through_all"}


class TestVerifiesGeometry:
    def test_a_no_op_is_reported_and_its_feature_removed(self):
        same = (1, 16, 4.0e-6)
        subject = _Verified([same, same], removed=["ExtrudedCutout_2"])
        result = subject.create_extruded_cutout_through_all()
        assert "created no geometry" in result["error"]
        assert "ExtrudedCutout_2" in result["error"]
        assert result["removed_features"] == ["ExtrudedCutout_2"]
        assert subject.cleanup_called_with == ["Plate"]

    def test_the_sketch_that_went_with_the_feature_is_forgotten(self):
        class Gone:
            @property
            def Lines2d(self):
                raise OSError("Object is not connected to server")

        same = (1, 16, 4.0e-6)
        for profile, words in ((Gone(), True), (MagicMock(), False)):
            subject = _Verified([same, same], removed=["ExtrudedCutout_2"])
            subject.sketch_manager = SketchManager(MagicMock())
            subject.sketch_manager.active_profile = profile
            error = subject.create_extruded_cutout_through_all()["error"]
            assert ("draw it again" in error) is words
            assert (subject.sketch_manager.active_profile is None) is words

    def test_a_real_feature_is_left_alone(self):
        subject = _Verified([(1, 16, 4.0e-6), (1, 20, 3.9e-6)], removed=["never"])
        result = subject.create_extruded_cutout_through_all()
        assert result["status"] == "created"
        assert subject.cleanup_called_with == "not called"

    def test_the_error_reads_cleanly_when_nothing_could_be_removed(self):
        same = (1, 16, 4.0e-6)
        result = _Verified([same, same], removed=[]).create_extruded_cutout_through_all()
        assert result["removed_features"] == []
        assert "was deleted" not in result["error"]


class TestDeleteLastFeature:
    def test_deletes_the_newest_feature(self):
        body, hole = _Feature(), _Feature()
        hole.Name = "Hole 1"
        manager = _manager(["Body", "Hole 1"], {"Body": body, "Hole 1": hole})
        reply = manager.delete_last_feature()
        assert reply == {"status": "deleted", "feature_name": "Hole 1", "index": 1}
        assert hole.deleted and not body.deleted

    def test_never_deletes_the_first_feature(self):
        body = _Feature()
        reply = _manager(["Body"], {"Body": body}).delete_last_feature()
        assert "Nothing to delete" in reply["error"]
        assert not body.deleted
