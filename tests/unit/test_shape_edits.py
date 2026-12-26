"""Shape edits of a part without history, on a fake that answers as Solid Edge 2026 did."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import body_check, face_places, shape_edits, sync_edits
from solidedge_mcp.backends.comutil import solid_models
from solidedge_mcp.backends.constants import GNTTypePropertyConstants
from solidedge_mcp.backends.features import FeatureManager
from solidedge_mcp.tools.features import add_body, delete_topology, face_operation

OK, FAILED = 1216476310, 1216476311
PLANE = GNTTypePropertyConstants.igPlane


class _List:
    def __init__(self, items=()):
        self.items = list(items)

    @property
    def Count(self):  # noqa: N802 - COM member name
        return len(self.items)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.items[index - 1]

    def Add(self, item):  # noqa: N802 - COM member name
        self.items.append(item)


class _Face:
    def __init__(self, face_id, area, outer, inner=(), kind=PLANE):
        self.ID, self.Area = face_id, area
        self.Geometry = SimpleNamespace(Type=kind)
        loops = [(outer, True), *((loop, False) for loop in inner)]
        self.Loops = _List(
            SimpleNamespace(IsOuterLoop=is_outer, Edges=_edges(loop)) for loop, is_outer in loops
        )
        self.Edges = _edges("".join(loop for loop, _ in loops))


def _edges(names):
    return _List(SimpleNamespace(ID=name) for name in names)


def _plate():
    """A plate: top 1 with a boss (wall 3, top 4) that has a hole (5, floor 6), sides 2, and a
    through hole 7 from the top to the bottom 8."""
    return [
        _Face(1, 90.0, "a", ["b", "f"]),
        _Face(2, 50.0, "ag", kind=0),
        _Face(3, 9.0, "bc", kind=0),
        _Face(4, 5.0, "c", ["d"]),
        _Face(5, 3.0, "de", kind=0),
        _Face(6, 1.0, "e"),
        _Face(7, 4.0, "fh", kind=0),
        _Face(8, 95.0, "g", ["h"]),
    ]


class _Body:
    def __init__(self, doc, volume):
        self.doc, self.Volume, self.faces = doc, volume, _plate()
        self.Shells = _List([SimpleNamespace(IsVoid=False)])

    def Faces(self, kind):  # noqa: N802 - COM member name
        return _List(self.faces)

    def GetFaceByFaceID(self, face_id):  # noqa: N802 - COM member name
        for face in self.faces:
            if face_id == face.ID:
                return face
        raise RuntimeError("E_INVALIDARG")

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        return (0.0, 0.0, 0.0), (0.1, 0.06, 0.03)

    def CreateCollection(self, kind):  # noqa: N802 - COM member name
        assert kind == 1  # seFaceCollection
        return _List()


class _Feature:
    def __init__(self, doc, name, owner, status):
        self.doc, self.Name, self.owner, self.status = doc, name, owner, status

    def GetStatusEx(self):  # noqa: N802 - COM member name
        if self.status == FAILED:
            raise RuntimeError("E_FAIL")
        return (self.status, "")

    def Delete(self):  # noqa: N802 - COM member name
        self.owner.items.remove(self)
        self.doc.calls.append(("Delete", self.Name))


class _Features(_List):
    def __init__(self, doc, kind):
        super().__init__()
        self.doc, self.kind = doc, kind

    def Add(self, *args):  # noqa: N802 - COM member name
        doc = self.doc
        doc.calls.append((self.kind, doc.ModelingMode, *args))
        name = f"{self.kind}_{len(self.items) + 1}"
        self.items.append(_Feature(doc, name, self, doc.status))
        if doc.status == OK and doc.changes:
            doc.bodies[0].Volume += 1.0e-6
            if self.kind in ("Unions", "Intersects"):
                doc.gone.add(doc.bodies.index(args[3][0]))
        if doc.raises:
            raise RuntimeError("E_NOINTERFACE")


class _Model:
    def __init__(self, doc, index):
        self.doc, self.index = doc, index
        self.Features = _List([SimpleNamespace(Name="BodyFeature_1")])
        for kind in (
            "DeleteFaces",
            "ReplaceFaces",
            "Thinwalls",
            "ScaleBodyFeatures",
            "Unions",
            "Subtracts",
            "Intersects",
        ):
            setattr(self, kind, _Features(doc, kind))

    @property
    def Body(self):  # noqa: N802 - COM member name
        if self.index in self.doc.gone:
            raise RuntimeError("E_FAIL")
        return self.doc.bodies[self.index]

    def ActivateBody(self):  # noqa: N802 - COM member name
        self.doc.calls.append(("ActivateBody", self.index))


class _Models(_List):
    def __init__(self, doc, count):
        super().__init__(_Model(doc, index) for index in range(count))
        self.doc, self.empty, self.names = doc, False, set()

    def AddBody(self, kind, name):  # noqa: N802 - COM member name
        if name in self.names:
            raise RuntimeError("0x807B003F")
        self.names.add(name)
        self.doc.calls.append(("AddBody", self.doc.ModelingMode, kind, name))
        self.empty = True

    def AddBodyFeature(self, path):  # noqa: N802 - COM member name
        doc = self.doc
        doc.calls.append(("AddBodyFeature", path))
        if doc.status == FAILED:
            raise RuntimeError("cannot read")
        if self.empty or not self.items:
            doc.bodies.append(_Body(doc, 7.0e-6))
            self.items.append(_Model(doc, len(self.items)))
        else:  # what it does to the active body
            doc.bodies[0] = _Body(doc, 7.0e-6)


class _Doc:
    def __init__(self, bodies=1, mode=1, status=OK, changes=True, raises=False):
        self.calls, self.gone, self.ModelingMode = [], set(), mode
        self.status, self.changes, self.raises = status, changes, raises
        self.bodies = [_Body(self, 1.0e-4 * (index + 1)) for index in range(bodies)]
        self.Models = _Models(self, bodies)

    def made(self, kind):
        return [call for call in self.calls if call[0] == kind]


@pytest.fixture(autouse=True)
def _places(monkeypatch):
    monkeypatch.setattr(face_places, "read", lambda face: face)
    monkeypatch.setattr(face_places, "describe", lambda face, box: f"face {face.ID}")


def _ids(collection):
    return [face.ID for face in collection.items]


class TestRegion:
    @pytest.mark.parametrize(
        ("picked", "expected"),
        [
            (3, [3, 4, 5, 6]),  # the boss takes the hole in it along
            (4, [3, 4, 5, 6]),
            (6, [5, 6]),  # the hole in the boss goes alone
            (7, [7]),  # a through hole
        ],
    )
    def test_takes_the_whole_shape_and_nothing_else(self, picked, expected):
        doc = _Doc()
        reply = shape_edits.delete_region(doc, 0, picked)
        ((_, mode, faces),) = doc.made("DeleteFaces")
        assert _ids(faces) == expected
        assert mode == 2  # as an ordered feature
        assert reply["faces_removed"] == len(expected)
        assert [each["face_id"] for each in reply["removed"]] == expected
        assert reply["feature_name"] in reply["undo"]

    @pytest.mark.parametrize("picked", [1, 2, 8])
    def test_a_face_of_the_part_itself_is_refused(self, picked):
        doc = _Doc()
        with pytest.raises(ValueError, match="main shape"):
            shape_edits.delete_region(doc, 0, picked)
        assert doc.calls == []


class TestJudgedByTheResult:
    def test_an_error_after_the_edit_is_done_is_no_failure(self):
        """DeleteFaces.Add answered E_NOINTERFACE and had removed the faces."""
        assert shape_edits.delete_faces(_Doc(raises=True), [7], [])["status"] == "deleted"

    @pytest.mark.parametrize("setup", [{"status": FAILED}, {"changes": False}])
    def test_a_feature_that_did_nothing_is_deleted_and_an_error(self, setup):
        doc = _Doc(**setup)
        with pytest.raises(RuntimeError, match="The part is unchanged"):
            shape_edits.delete_faces(doc, [2], [])
        assert doc.made("Delete") == [("Delete", "DeleteFaces_1")]
        assert doc.Models.Item(1).DeleteFaces.Count == 0

    def test_rounding_in_the_last_digit_is_no_change(self):
        doc = _Doc()
        now = shape_edits._solids(doc)
        assert shape_edits._same(now, [(0, now[0][1] * (1 + 1e-14), now[0][2])])
        assert not shape_edits._same(now, [(0, now[0][1] * 1.0001, now[0][2])])


class TestFaces:
    def test_by_index(self):
        doc = _Doc()
        shape_edits.delete_faces(doc, [], [2, 3])
        assert _ids(doc.made("DeleteFaces")[0][2]) == [3, 4]

    def test_none_given(self):
        with pytest.raises(ValueError, match="face_ids"):
            shape_edits.delete_faces(_Doc(), [], [])

    def test_unknown_id(self):
        doc = _Doc()
        with pytest.raises(ValueError, match="no face with id 99"):
            shape_edits.delete_faces(doc, [99], [])
        assert doc.calls == []

    def test_replace(self):
        doc = _Doc()
        shape_edits.replace_face(doc, [4], 1)
        ((_, _, faces, target),) = doc.made("ReplaceFaces")
        assert (_ids(faces), target.ID) == ([4], 1)

    def test_replace_by_itself_is_refused(self):
        with pytest.raises(ValueError, match="target"):
            shape_edits.replace_face(_Doc(), [4, 1], 1)


class TestHollow:
    def test_open_faces_go_in_as_one_collection(self):
        """An array of two faces opened only the first."""
        doc = _Doc()
        reply = shape_edits.hollow(doc, 0.002, [1, 8])
        ((_, _, side, wall, faces),) = doc.made("Thinwalls")
        assert (side, wall, _ids(faces)) == (4, 0.002, [1, 8])
        assert "note" not in reply

    def test_closed_says_so(self):
        doc = _Doc()
        assert "closed on all sides" in shape_edits.hollow(doc, 0.002, [])["note"]
        assert doc.made("Thinwalls")[0][2:] == (4, 0.002)

    def test_no_wall(self):
        with pytest.raises(ValueError, match="more than 0"):
            shape_edits.hollow(_Doc(), 0.0, [])


class TestScale:
    def test_every_body_about_the_origin(self):
        doc = _Doc(bodies=2)
        shape_edits.scale(doc, 1.02)
        assert doc.made("ScaleBodyFeatures") == [
            ("ScaleBodyFeatures", 2, 2, doc.bodies, 1.02, 1.02, 1.02, None)
        ]

    @pytest.mark.parametrize("factor", [0.0, -1.0, 1.0])
    def test_refused(self, factor):
        with pytest.raises(ValueError, match="factor"):
            shape_edits.scale(_Doc(), factor)

    def test_a_face_move_makes_the_scale_part_of_the_body_first(self, monkeypatch):
        """Below the scale feature a face moved 5.1 mm for 5 mm."""
        order = []
        monkeypatch.setattr(sync_edits, "make_synchronous", lambda doc: order.append("sync") or 1)
        monkeypatch.setattr(sync_edits, "_boxes", lambda doc: {})
        doc = _Doc()
        assert sync_edits._edit(doc, False, lambda: order.append("move"))[0] is False
        shape_edits.scale(doc, 1.02)
        assert sync_edits._edit(doc, False, lambda: order.append("move"))[0] is True
        assert order == ["move", "sync", "move"]


class TestCombine:
    def test_unite_keeps_the_first_body(self):
        """The other tools read the first model: it must not be the one that goes."""
        doc = _Doc(bodies=2)
        first, second = doc.bodies
        reply = shape_edits.combine(doc, "unite", 1, 0)
        assert doc.made("Unions") == [("Unions", 2, 1, [first], 1, [second], 0, 0)]
        assert [each["body_index"] for each in reply["bodies"]] == [0]
        assert "note" not in reply

    def test_subtract(self):
        doc = _Doc(bodies=2)
        first, second = doc.bodies
        reply = shape_edits.combine(doc, "subtract", 1, 0)
        assert doc.made("Subtracts") == [("Subtracts", 2, 1, [second], 1, [first], [0], 0, 0)]
        assert "still in the part" in reply["note"]

    def test_intersect(self):
        doc = _Doc(bodies=2)
        shape_edits.combine(doc, "intersect", 0, 1)
        assert len(doc.made("Intersects")) == 1

    @pytest.mark.parametrize(("one", "other"), [(0, 0), (0, 2), (-1, 0)])
    def test_wrong_bodies(self, one, other):
        with pytest.raises(ValueError, match="two different bodies"):
            shape_edits.combine(_Doc(bodies=2), "unite", one, other)

    def test_one_body(self):
        with pytest.raises(ValueError, match="only one body") as caught:
            shape_edits.combine(_Doc(), "unite", 0, 1)
        assert "separate pieces" not in str(caught.value)

    def test_one_body_in_two_pieces(self):
        doc = _Doc()
        doc.bodies[0].Shells = _List([SimpleNamespace(IsVoid=False)] * 2)
        with pytest.raises(ValueError, match="2 separate pieces"):
            shape_edits.combine(doc, "unite", 0, 1)


class TestImportBody:
    def test_the_part_that_was_there_stays(self):
        doc = _Doc()
        reply = shape_edits.import_body(doc, "C:/b.stp", "Lid")
        assert doc.calls == [
            ("AddBody", 2, 1, "Lid"),
            ("AddBodyFeature", "C:/b.stp"),
            ("ActivateBody", 0),
        ]
        assert [each["volume"] for each in reply["bodies"]] == [1.0e-4, 7.0e-6]

    def test_the_undo_cannot_mean_the_part_itself(self):
        """Solid Edge gave both bodies a feature named BodyFeature_1."""
        doc = _Doc()
        undo = shape_edits.import_body(doc, "C:/b.stp", "")["undo"]
        names = [model.Features.Item(1).Name for model in doc.Models.items]
        assert names == ["BodyFeature_1", "Imported body 1"]
        assert '"Imported body 1", delete_body true' in undo

    def test_a_second_file_gets_a_free_name(self):
        doc = _Doc()
        doc.Models.names.add("Body 2")  # left empty by a file that did not come in
        shape_edits.import_body(doc, "C:/b.stp", "")
        shape_edits.import_body(doc, "C:/c.stp", "")
        assert [call[3] for call in doc.made("AddBody")] == ["Body 3", "Body 4"]
        with pytest.raises(RuntimeError, match="another body_name"):
            shape_edits.import_body(doc, "C:/d.stp", "Body 3")

    def test_into_an_empty_part(self):
        doc = _Doc(bodies=0)
        assert len(shape_edits.import_body(doc, "C:/b.stp", "")["bodies"]) == 1
        assert doc.made("AddBody") == []

    def test_a_damaged_file(self):
        with pytest.raises(RuntimeError, match="no solid.*unchanged"):
            shape_edits.import_body(_Doc(status=FAILED), "C:/b.stp", "")

    def test_the_path_is_checked_first(self, tmp_path):
        manager = _manager(doc := _Doc())
        assert "error" in manager.add_body_feature("")
        assert "error" in manager.add_body_feature(str(tmp_path / "none.stp"))
        assert doc.calls == []


def _manager(doc):
    documents = MagicMock()
    documents.get_active_document.return_value = doc
    return FeatureManager(documents, MagicMock())


class TestABodyThatWasJoined:
    """Its Model stays in the part and reading its body raises."""

    @pytest.fixture
    def doc(self):
        doc = _Doc(bodies=2)
        shape_edits.combine(doc, "unite", 0, 1)
        return doc

    def test_is_no_solid(self, doc):
        assert [index for index, _ in solid_models(doc)] == [0]

    def test_the_check_reads_the_other(self, doc):
        assert body_check._models(doc) == [doc.Models.Item(1)]

    def test_the_geometry_proof_still_measures(self, doc):
        assert FeatureManager._total_face_count(doc, 2) == 8
        assert FeatureManager._total_volume(doc, 2) == pytest.approx(1.01e-4)

    def test_delete_last_does_not_guess(self, doc):
        manager = _manager(doc)
        manager._enumerate_features = lambda _doc: [
            {"name": "Import", "body_index": 0},
            {"name": "Union_1", "body_index": 0},
            {"name": "Lid", "body_index": 1},
        ]
        reply = manager.delete_last_feature()
        assert "Import, Union_1, Lid" in reply["error"]


class TestTools:
    @pytest.fixture
    def manager(self, monkeypatch):
        from solidedge_mcp.tools.features import _misc, _rounds_chamfers

        manager = MagicMock()
        monkeypatch.setattr(_misc, "feature_manager", manager)
        monkeypatch.setattr(_rounds_chamfers, "feature_manager", manager)
        return manager

    def test_calls(self, manager):
        delete_topology(type="region", face_id=7)
        manager.delete_region.assert_called_once_with(face_index=0, face_id=7)
        delete_topology(type="faces", face_ids=[7, 8])
        manager.delete_faces.assert_called_once_with(face_ids=[7, 8], face_indices=None)
        face_operation(type="replace", face_id=4, target_face_id=1)
        manager.replace_face.assert_called_once_with(face_ids=[4], target_face_id=1)
        face_operation(type="hollow", thickness=0.002, face_ids=[1])
        manager.hollow.assert_called_once_with(thickness=0.002, open_face_ids=[1])
        add_body(method="scale", scale=1.02)
        manager.scale_part.assert_called_once_with(factor=1.02)

    @pytest.mark.parametrize("how", ["unite", "subtract", "intersect"])
    def test_combine(self, manager, how):
        add_body(method=how, body_index=0, tool_body_index=1)
        manager.combine_bodies.assert_called_once_with(how, 0, 1)
