"""Feature indices must mean the same thing everywhere.

``list_features`` enumerates ``Models.Item(n).Features``, which holds real
features only. ``_get_feature_by_index`` used to index
``doc.DesignEdgebarFeatures``, which is the whole Pathfinder tree and begins
with three reference planes. Every index-taking operation therefore resolved a
different feature than the caller had read, and ``delete_feature(0)`` removed
a reference plane rather than the first extrusion.

Verified on Solid Edge 2026: a part with one extrusion and one cutout reports
those two through Models.Item(1).Features and five entries through
DesignEdgebarFeatures, the first three being RefPlane_1 to RefPlane_3.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


class FakeCollection:
    """A 1-indexed COM collection."""

    def __init__(self, items):
        self._items = list(items)

    @property
    def Count(self):
        return len(self._items)

    def Item(self, index):
        return self._items[index - 1]


def feature(name):
    feat = MagicMock()
    feat.Name = name
    feat.Type = 0
    return feat


@pytest.fixture
def part():
    """A part whose Pathfinder tree starts with three reference planes."""
    from solidedge_mcp.backends.features import FeatureManager

    planes = [feature(f"RefPlane_{i}") for i in (1, 2, 3)]
    real = [feature("ExtrudedProtrusion_1"), feature("ExtrudedCutout_1")]

    model = MagicMock()
    model.Features = FakeCollection(real)
    doc = MagicMock()
    doc.Models = FakeCollection([model])
    doc.DesignEdgebarFeatures = FakeCollection(planes + real)

    doc_manager = MagicMock()
    doc_manager.get_active_document.return_value = doc
    return FeatureManager(doc_manager, MagicMock()), doc, real, planes


class TestIndexResolution:
    def test_index_zero_is_the_first_real_feature(self, part):
        manager, _doc, real, _planes = part

        feat, err = manager._get_feature_by_index(0)

        assert err is None
        assert feat is real[0]

    def test_index_one_is_the_second_real_feature(self, part):
        manager, _doc, real, _planes = part

        feat, _err = manager._get_feature_by_index(1)

        assert feat is real[1]

    def test_a_reference_plane_is_never_reachable_by_index(self, part):
        manager, _doc, real, planes = part

        reachable = [manager._get_feature_by_index(i)[0] for i in range(2)]

        assert all(plane not in reachable for plane in planes)

    def test_the_count_in_the_error_matches_list_features(self, part):
        manager, _doc, _real, _planes = part

        _feat, err = manager._get_feature_by_index(4)

        # Four is a valid DesignEdgebarFeatures index and an invalid one here.
        assert err is not None
        assert "2 feature(s)" in err["error"]

    def test_a_negative_index_is_refused(self, part):
        manager, _doc, _real, _planes = part

        _feat, err = manager._get_feature_by_index(-1)

        assert err is not None


class TestIndexedOperations:
    def test_delete_removes_the_feature_the_caller_named(self, part):
        manager, _doc, real, planes = part

        result = manager.delete_feature(0)

        assert result["status"] == "deleted"
        real[0].Delete.assert_called_once()
        for plane in planes:
            plane.Delete.assert_not_called()

    def test_rename_renames_the_right_feature(self, part):
        manager, _doc, real, planes = part

        manager.feature_rename(1, "Pocket")

        assert real[1].Name == "Pocket"
        assert planes[0].Name == "RefPlane_1"

    def test_reorder_uses_the_real_reorder_method(self, part):
        manager, _doc, real, _planes = part

        result = manager.feature_reorder(1, 0, after=False)

        assert result["status"] == "reordered"
        # Reorder(TargetFeature, InsertBefore); MoveAfter/MoveBefore do not exist.
        real[1].Reorder.assert_called_once_with(real[0], True)
        assert not real[1].MoveBefore.called

    def test_reorder_after_inverts_the_insert_before_flag(self, part):
        manager, _doc, real, _planes = part

        manager.feature_reorder(0, 1, after=True)

        real[0].Reorder.assert_called_once_with(real[1], False)

    def test_suppress_targets_the_right_feature(self, part):
        manager, _doc, real, planes = part

        manager.feature_suppress(0)

        assert real[0].Suppress is True
        assert planes[0].Suppress is not True


class TestListAgrees:
    def test_list_features_and_the_index_lookup_use_one_collection(self, part):
        manager, _doc, real, _planes = part

        listed = manager.list_features()

        assert listed["count"] == len(real)
        for entry in listed["features"]:
            found, err = manager._get_feature_by_index(entry["index"])
            assert err is None
            assert found.Name == entry["name"]

    def test_reference_planes_are_not_listed(self, part):
        manager, _doc, _real, _planes = part

        names = [f["name"] for f in manager.list_features()["features"]]

        assert not any(name.startswith("RefPlane") for name in names)


class TestMultipleBodies:
    def test_indices_run_across_bodies_in_order(self):
        from solidedge_mcp.backends.features import FeatureManager

        first = MagicMock()
        first.Features = FakeCollection([feature("A1"), feature("A2")])
        second = MagicMock()
        second.Features = FakeCollection([feature("B1")])

        doc = MagicMock()
        doc.Models = FakeCollection([first, second])
        doc_manager = MagicMock()
        doc_manager.get_active_document.return_value = doc
        manager = FeatureManager(doc_manager, MagicMock())

        listed = manager.list_features()["features"]

        assert [f["name"] for f in listed] == ["A1", "A2", "B1"]
        assert [f["body_index"] for f in listed] == [0, 0, 1]
        # The second body's first feature is flat index 2 but position 1 in it.
        assert manager._get_feature_by_index(2)[0].Name == "B1"


IGBODYFEATURE = -1489778563


class Tree:
    """The tree of an imported part. Deleting a hole takes its pattern along, as Solid Edge does."""

    def __init__(self):
        self.features = [
            Node(self, "BodyFeature_1", IGBODYFEATURE),
            Node(self, "Hole_1", 0),
            Node(self, "Hole_10", 0),
            Node(self, "Pattern_1", 0, repeats="Hole_1"),
        ]
        self.Models = FakeCollection([self])

    @property
    def Features(self):  # noqa: N802 - COM member name
        return FakeCollection(self.features)

    @property
    def names(self):
        return [node.Name for node in self.features]


class Node:
    def __init__(self, tree, name, kind, repeats=None):
        self.tree, self.Name, self.Type, self.repeats = tree, name, kind, repeats
        self.Suppress = False

    def Delete(self):  # noqa: N802 - COM member name
        self.tree.features = [
            node for node in self.tree.features if node is not self and node.repeats != self.Name
        ]

    def Reorder(self, target, before):  # noqa: N802 - COM member name
        self.tree.moved = (self.Name, target.Name, before)


@pytest.fixture
def imported(monkeypatch):
    from solidedge_mcp.backends.features import FeatureManager
    from solidedge_mcp.tools.features import _misc

    tree, doc_manager = Tree(), MagicMock()
    doc_manager.get_active_document.return_value = tree
    monkeypatch.setattr(_misc, "feature_manager", FeatureManager(doc_manager, MagicMock()))
    return tree, _misc.manage_feature


class TestManageFeatureByName:
    """manage_feature took feature_name, ignored it, and deleted index 0: the whole body."""

    def test_delete_takes_the_named_feature_only(self, imported):
        tree, manage_feature = imported
        reply = manage_feature(action="delete", feature_name="Hole_10")
        assert reply == {"status": "deleted", "feature_name": "Hole_10", "index": 2}
        assert tree.names == ["BodyFeature_1", "Hole_1", "Pattern_1"]

    def test_delete_names_what_went_along(self, imported):
        tree, manage_feature = imported
        reply = manage_feature(action="delete", feature_name="Hole_1", index=2)
        assert reply["feature_name"] == "Hole_1" and reply["also_removed"] == ["Pattern_1"]
        assert tree.names == ["BodyFeature_1", "Hole_10"]

    @pytest.mark.parametrize("action", ["delete", "suppress", "unsuppress", "reorder", "rename"])
    @pytest.mark.parametrize("pick", [{"feature_name": "Hole_2"}, {}])
    def test_an_unknown_or_missing_feature_changes_nothing(self, imported, action, pick):
        tree, manage_feature = imported
        names = tree.names
        reply = manage_feature(action=action, new_name="X", target_index=1, **pick)
        assert "error" in reply and reply["available_features"] == names
        assert tree.names == names and not any(node.Suppress for node in tree.features)
        assert not hasattr(tree, "moved")

    @pytest.mark.parametrize("pick", [{"index": 0}, {"feature_name": "BodyFeature_1"}])
    def test_an_imported_body_goes_only_when_asked(self, imported, pick):
        tree, manage_feature = imported
        assert "delete_body=true" in manage_feature(action="delete", **pick)["error"]
        assert "BodyFeature_1" in tree.names
        assert manage_feature(action="delete", delete_body=True, **pick)["status"] == "deleted"
        assert "BodyFeature_1" not in tree.names

    def test_the_other_actions_take_the_named_feature(self, imported):
        tree, manage_feature = imported
        hole = tree.features[2]
        manage_feature(action="suppress", feature_name="Hole_10")
        assert [node.Name for node in tree.features if node.Suppress] == ["Hole_10"]
        manage_feature(action="unsuppress", feature_name="Hole_10")
        assert hole.Suppress is False
        manage_feature(action="reorder", feature_name="Hole_10", target_index=1, after=False)
        assert tree.moved == ("Hole_10", "Hole_1", True)
        manage_feature(action="rename", feature_name="Hole_10", new_name="Vent")
        assert tree.names == ["BodyFeature_1", "Hole_1", "Vent", "Pattern_1"]
