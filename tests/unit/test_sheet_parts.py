"""Sheet metal on an imported part, on a fake that answers as Solid Edge 2026 did."""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import sheet_parts, sync_edits
from solidedge_mcp.backends.export import ExportManager
from solidedge_mcp.backends.features import FeatureManager

PLANE, CYLINDER = -1909484335, sync_edits._CYLINDER
T = 0.003
TURN = math.pi / 2


class _List:
    def __init__(self, items=()):
        self.items = list(items)

    @property
    def Count(self):  # noqa: N802 - COM member name
        return len(self.items)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.items[index - 1]


def _ole(answer):
    """The raw object InvokeTypes is called on; ``answer(name, args)`` is what it does."""
    return SimpleNamespace(
        GetIDsOfNames=lambda lcid, name: name,
        InvokeTypes=lambda name, lcid, flags, result, types, *args: answer(name, args),
    )


class _Face:
    count = 0

    def __init__(self, kind, box, area=1.0, normal=(0.0, 0.0, 1.0), cylinder=None, edges=()):
        _Face.count += 1
        self.ID, self.Area, self.box, self.normal = _Face.count, area, box, normal
        self.Edges, self._oleobj_ = _List(edges), self
        self.Geometry = SimpleNamespace(Type=kind)
        self.span = (0.0, 0.0, 1.0, 1.0)
        if cylinder:
            base, axis, radius, turn, length = cylinder
            self.span = (0.0, 0.0, turn, length)
            self.Geometry.GetCylinderData = lambda *a: (base, axis, radius)

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        return self.box

    def GetParamRange(self, low, high):  # noqa: N802 - COM member name
        return self.span[:2], self.span[2:]

    def GetNormal(self, count, params, normals):  # noqa: N802 - COM member name
        return (params, self.normal)


class _Edge:
    def __init__(self, start, end, faces=()):
        self.ends, self.faces = (start, end), faces
        self.StartVertex, self.EndVertex = (
            SimpleNamespace(GetPointData=lambda out, at=at: at) for at in self.ends
        )
        self.Geometry = SimpleNamespace()
        self._oleobj_ = _ole(lambda name, args: (len(self.faces), tuple(self.faces)))

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        return tuple(zip(*(sorted(pair) for pair in zip(*self.ends, strict=True)), strict=True))


def _bend(radius, at=0.0, length=0.1):
    """The inner and the outer face of one bend, on one axis."""
    box = ((at, 0.0, 0.0), (at + radius, length, radius))
    return [
        _Face(CYLINDER, box, cylinder=((at, 0.0, 0.0), (0.0, 1.0, 0.0), r, TURN, length))
        for r in (radius, radius + T)
    ]


class _Doc:
    """A sheet of 3 mm with bends; ``calls`` holds, in order, what reached Solid Edge."""

    def __init__(self, path="part.par", kind=4, radii=(0.003, 0.003), converts=True):
        self.FullName, self.Type, self.ModelingMode = str(path), kind, 1
        self.radii, self.converts, self.calls = list(radii), converts, []
        self.volume, self.works, self.slanted = 1.0, True, set()
        self.flat_area, self.cut = 5.0, {}
        self.corner_at = [(0.0, 0.0), (0.2, 0.0)]
        self.features = _List()
        for index, _ in enumerate(radii):
            self._feature(f"Flange_{index + 1}", 1, NeutralFactor=0.33)
        self.Variables = SimpleNamespace(Translate=lambda name: SimpleNamespace(Value=T))
        self._oleobj_ = _ole(self._convert)
        body = SimpleNamespace(IsSolid=True, GetRange=lambda *a: ((0.0,) * 3, (0.2, 0.1, T)))
        body.Faces = lambda query: _List(self._faces())
        body.Edges = lambda query: _List(self._edges())
        self.model = SimpleNamespace(
            Body=body,
            Features=self.features,
            MakeActive=lambda: self.calls.append(("fold",)),
            ResizeBends=SimpleNamespace(_oleobj_=_ole(self._resize)),
            BreakCorners=SimpleNamespace(Add=self._break),
            Unbends=_List(),
            Rebends=_List(),
            Tabs=SimpleNamespace(AddTab=self._tab),
        )
        self.model.Unbends.Add = self._unbend
        self.Models = _List([self.model])
        self.Models.SaveAsFlatDXFEx = self._dxf
        self.FlatPatternModels = _List()
        self.FlatPatternModels.Add = self._flat_model
        self._read()

    def _read(self):
        self.model.Body.Volume = self.volume

    def _feature(self, name, mode, **more):
        feature = SimpleNamespace(Name=name, ModelingModeType=mode, **more)
        feature.Delete = lambda: self.features.items.remove(feature)
        self.features.items.append(feature)
        return feature

    def _faces(self):
        long = _Edge((0.0, 0.0, 0.0), (0.2, 0.0, 0.0))
        up = _Face(PLANE, ((0.0, 0.0, T), (0.2, 0.1, T)), 2.0, edges=[long])
        down = _Face(PLANE, ((0.0, 0.0, 0.0), (0.2, 0.1, 0.0)), 1.9, (0.0, 0.0, -1.0), None, [long])
        bends = [face for at, r in enumerate(self.radii) for face in _bend(r, at / 10)]
        self.outer = bends[1::2]
        return [up, down, *bends]

    def _edges(self):
        edges = []
        for x, y in self.corner_at:
            left = x == 0.0
            side = _Face(
                PLANE, ((x, 0.0, 0.0), (x, 0.1, T)), 0.1 * T, (-1.0 if left else 1.0, 0, 0)
            )
            front = _Face(PLANE, ((0.0, y, 0.0), (0.2, y, T)), 0.2 * T, (0.0, -1.0, 0.0))
            edges.append(_Edge((x, y, 0.0), (x, y, T), (side, front)))
        return edges

    # What Solid Edge does with each call.
    def _convert(self, name, args):
        self.calls.append((name, *args))
        if not self.converts:
            raise RuntimeError("E_FAIL")
        self.Type = 4

    def _resize(self, name, args):
        self.calls.append(("resize", self.ModelingMode, *args))
        if self.works:
            for face in args[1]:
                self.radii[[f.ID for f in self.outer].index(face.ID)] = args[2]
        self._feature("Resize Bend_1", 2)

    def _break(self, kind, count, edges, size):
        self.calls.append(("corner", self.ModelingMode, kind, count, len(edges), size))
        self._feature(f"BreakCorner_{len(self.calls)}", 2)
        if self.works:
            self.volume -= 0.01
            self._read()

    def _unbend(self, face, bend):
        radius = bend.Geometry.GetCylinderData()[2]
        self.calls.append(("unbend", self.ModelingMode, face.Area, radius))
        self.radii.pop()
        self._feature("Unbend_1", 2)

    def _tab(self, profile, side):
        self.calls.append(("tab", self.ModelingMode, profile, side))
        self.volume += 0.1 if self.works else 0.0
        self._read()

    def _flat_model(self, model):
        flat = SimpleNamespace(
            FlatPatterns=_List(), MakeActive=lambda: self.calls.append(("show",))
        )

        def add(edge, face, vertex, kind):
            side = "up" if face.normal[2] > 0 else "down"
            self.calls.append(("lay", side))
            slanted = side in self.slanted
            end = (0.1, 0.1, 0.0) if slanted else (0.2, 0.0, 0.0)
            laid = _Face(PLANE, ((0.0,) * 3, end), self.flat_area, edges=[_Edge((0.0,) * 3, end)])
            flat.Body = SimpleNamespace(Faces=lambda query: _List([laid]))
            flat.GetCutSize = lambda: (0.3, 0.3) if slanted else (0.1, 0.2)
            pattern = SimpleNamespace()
            pattern.Delete = lambda: (
                self.calls.append(("unlay",)),
                flat.FlatPatterns.items.remove(pattern),
            )
            flat.FlatPatterns.items.append(pattern)

        flat.FlatPatterns.Add = add
        self.FlatPatternModels.items.append(flat)

    def _dxf(self, path, *rest):
        self.calls.append(("dxf", *rest))
        if self.works:
            with open(path, "w") as out:
                out.write("LINE")

    def SaveCopyAs(self, path):  # noqa: N802 - COM member name
        with open(path, "wb") as out:
            out.write(b"solid")

    def Close(self, save):  # noqa: N802 - COM member name
        self.calls.append(("close", save))

    def Undo(self):  # noqa: N802 - COM member name
        self.calls.append(("undo",))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    # The fake faces are no dispatch objects: they are read as they are.
    monkeypatch.setattr(sheet_parts, "late_bound", lambda item: item)
    sync_edits.forget()
    yield
    sync_edits.forget()


@pytest.fixture
def part(tmp_path):
    path = tmp_path / "plate.par"
    path.write_bytes(b"solid")
    return _Doc(path, kind=1)


def _copies(doc):
    from pathlib import Path

    return list(Path(doc.FullName).parent.glob("* before sheet metal *.par"))


class TestConvert:
    def test_what_solid_edge_is_asked(self, part):
        reply = sheet_parts.convert(part, 0.33)
        name, face, *rest = part.calls[0]
        assert name == "TransformToSynchronousSheetmetal"
        assert face.Area == 2.0  # the largest flat face
        assert rest == [0, [], 0, 0.0, 0.0, 0.001, 0.33]
        assert (reply["thickness"], reply["bend_count"]) == (T, 2)
        assert [round(bend["angle_degrees"]) for bend in reply["bends"]] == [90, 90]
        assert [str(copy) for copy in _copies(part)] == [reply["copy_before"]]
        assert "flat_plate" not in reply

    def test_the_neutral_factor_is_set_on_the_bends(self, part):
        """Solid Edge ignores the argument on a Parasolid part."""
        sheet_parts.convert(part, 0.4)
        assert [feature.NeutralFactor for feature in part.features.items] == [0.4, 0.4]

    def test_a_flat_piece_is_called_one(self, tmp_path):
        path = tmp_path / "block.par"
        path.write_bytes(b"solid")
        assert "one flat piece" in sheet_parts.convert(_Doc(path, 1, radii=()), 0.33)["flat_plate"]

    def test_a_refusal_says_the_part_is_as_it_was(self, part):
        part.converts = False
        with pytest.raises(RuntimeError, match="cannot turn this part.*as it was"):
            sheet_parts.convert(part, 0.33)
        assert _copies(part) == []

    @pytest.mark.parametrize(
        "ends, words",
        [
            ([(1, 0, 0)], "1 sharp inside corners with no bend radius"),
            ([(1, 0, 0), (0, 1, 0), (0, 0, 1)], "In 1 corners three walls meet.*do not offer"),
        ],
    )
    def test_why_it_cannot_be_folded(self, part, ends, words):
        """A radius cures a sharp fold, but not a closed corner: the chats offered it for both."""
        part.converts = False
        up = _Face(PLANE, ((0.0, 0.0, 0.0), (1.0, 1.0, 0.0)))
        side = _Face(PLANE, ((0.0, 0.0, 0.0), (0.0, 1.0, 1.0)), normal=(1.0, 0.0, 0.0))
        part.model.Body.Edges = lambda query: _List(
            [_Edge((0.0, 0.0, 0.0), tuple(map(float, end)), (up, side)) for end in ends]
        )
        with pytest.raises(RuntimeError, match=words):
            sheet_parts.convert(part, 0.33)

    def test_the_rim_of_a_box_is_no_fold(self):
        """The middle of a ring lies in its hole, before the inner wall."""
        rim = _Face(PLANE, ((0.0, 0.0, 1.0), (1.0, 1.0, 1.0)))
        wall = _Face(PLANE, ((0.1, 0.0, 0.0), (0.1, 1.0, 1.0)), normal=(1.0, 0.0, 0.0))
        assert sheet_parts._corner(None, (0.1, 0.5, 1.0), [wall, rim]).outside is None

    def test_a_part_that_changed_is_not_called_as_it_was(self, part):
        part.converts = False
        part._oleobj_ = _ole(lambda name, args: (setattr(part, "volume", 0.5), part._read()))
        with pytest.raises(RuntimeError) as refused:
            sheet_parts.convert(part, 0.33)
        assert "as it was" not in str(refused.value)

    @pytest.mark.parametrize(
        "change, words",
        [
            ({"FullName": ""}, "Save the part first"),
            ({"Type": 4}, "already sheet metal"),
            ({"Type": 3}, "Open the part itself"),
        ],
    )
    def test_refused_before_solid_edge(self, part, change, words):
        for name, value in change.items():
            setattr(part, name, value)
        with pytest.raises(ValueError, match=words):
            sheet_parts.convert(part, 0.33)
        assert part.calls == []

    @pytest.mark.parametrize("factor", [0, 1, -1, 33])
    def test_a_wrong_neutral_factor_never_reaches_solid_edge(self, part, factor):
        with pytest.raises(ValueError, match="neutral_factor"):
            sheet_parts.convert(part, factor)
        assert part.calls == []


class TestUndoConvert:
    def test_the_old_file_comes_back(self, part, tmp_path):
        sheet_parts.convert(part, 0.33)
        (tmp_path / "plate.par").write_bytes(b"sheet")
        opened = []

        def open_file(path):
            opened.append(path)
            return SimpleNamespace(Type=1)

        assert sheet_parts.undo_convert(part, open_file)["status"] == "undone"
        assert (tmp_path / "plate.par").read_bytes() == b"solid"
        assert part.calls[-1] == ("close", False)
        assert opened == [part.FullName]
        assert _copies(part) == []

    def test_nothing_to_take_back(self, part):
        part.Type = 4
        with pytest.raises(ValueError, match="no conversion"):
            sheet_parts.undo_convert(part, None)
        assert part.calls == []

    def test_undo_redo_does_not_claim_it(self, part):
        """Solid Edge's own undo answers without an error and leaves the part sheet metal."""
        sheet_parts.convert(part, 0.33)
        with pytest.raises(RuntimeError, match="undo_convert"):
            sync_edits.undo(part)
        assert ("undo",) not in part.calls


class TestBends:
    def test_a_counterbored_hole_is_no_bend(self):
        doc = _Doc(radii=(0.003,))
        faces = doc._faces()
        axis, turn = (0.0, 0.0, 1.0), 2 * math.pi
        for radius, base in ((0.004, (0.0, 0.0, 0.0)), (0.004 + T, (0.0, 0.0, 0.01))):
            box = (base, base)
            faces.append(_Face(CYLINDER, box, cylinder=(base, axis, radius, turn, 0.01)))
        doc.model.Body.Faces = lambda query: _List(faces)
        assert [bend.radius for bend in sheet_parts.bends(doc)] == [0.003]


class TestResize:
    def test_what_solid_edge_is_asked(self):
        doc = _Doc()
        reply = sheet_parts.resize_bends(doc, 0.005, [1])
        what, mode, count, faces, radius = doc.calls[-1]
        # The outer face, in ordered mode: in synchronous mode the flat pattern breaks.
        assert (what, mode, count, radius) == ("resize", 2, 1, 0.005)
        assert faces[0].Geometry.GetCylinderData()[2] == pytest.approx(0.003 + T)
        changed = reply["bends_changed"]
        assert [(b["index"], b["old_radius"], b["radius"]) for b in changed] == [(1, 0.003, 0.005)]
        assert reply["feature"] == "Resize Bend_1"

    def test_a_radius_that_did_not_come_is_taken_away(self):
        doc = _Doc()
        doc.works = False
        with pytest.raises(RuntimeError, match="as it was"):
            sheet_parts.resize_bends(doc, 0.005, None)
        assert doc.features.Count == 2

    def test_the_same_radius_changes_nothing(self):
        doc = _Doc()
        assert sheet_parts.resize_bends(doc, 0.003, None)["status"] == "unchanged"
        assert doc.calls == []

    @pytest.mark.parametrize("radius, which", [(0, None), (-1, None), (0.005, [2]), (0.005, [])])
    def test_wrong_input_never_reaches_solid_edge(self, radius, which):
        doc = _Doc()
        with pytest.raises(ValueError):
            sheet_parts.resize_bends(doc, radius, which)
        assert doc.calls == []


class TestFlat:
    def test_the_size(self):
        doc = _Doc()
        reply = sheet_parts.flat_pattern(doc)
        assert reply["size"] == [0.2, 0.1]
        assert doc.calls == [("lay", "up"), ("show",)]

    def test_an_old_flat_pattern_is_never_used_again(self):
        """Update answers "up to date" with the old size; without fold, the new one is folded."""
        doc = _Doc()
        sheet_parts.flat_pattern(doc)
        doc.calls.clear()
        sheet_parts.flat_pattern(doc)
        assert doc.calls == [("unlay",), ("fold",), ("lay", "up"), ("show",)]

    @pytest.mark.parametrize("slanted, last", [({"up"}, "down"), ({"up", "down"}, "down")])
    def test_the_side_that_lies_straight(self, slanted, last):
        doc = _Doc()
        doc.slanted = slanted
        sheet_parts.flat_pattern(doc)
        assert [call[1] for call in doc.calls if call[0] == "lay"] == ["up", last]

    def test_a_part_that_stayed_folded(self):
        doc = _Doc()
        doc.flat_area = 2.0
        with pytest.raises(RuntimeError, match="did not unfold"):
            sheet_parts.flat_pattern(doc)

    def test_an_edit_takes_the_flat_pattern_away_first(self):
        doc = _Doc()
        sheet_parts.flat_pattern(doc)
        doc.calls.clear()
        sheet_parts.resize_bends(doc, 0.005, None)
        assert [call[0] for call in doc.calls] == ["unlay", "fold", "resize"]

    def test_a_solid_part_is_pointed_to_convert(self, part):
        with pytest.raises(ValueError, match="action convert"):
            sheet_parts.flat_pattern(part)


class TestFlatDxf:
    @staticmethod
    def _export(doc, path):
        manager = MagicMock()
        manager.get_active_document.return_value = doc
        return ExportManager(manager).export_flat_dxf(str(path))

    def test_the_flat_pattern_is_made_first(self, tmp_path):
        doc = _Doc()
        reply = self._export(doc, tmp_path / "flat")
        assert doc.calls == [("lay", "up"), ("dxf", None, None, None, True)]
        assert reply["status"] == "exported"
        assert (reply["path"], reply["size_bytes"]) == (str(tmp_path / "flat.dxf"), 4)
        assert reply["size"] == [0.2, 0.1]

    def test_no_file_is_an_error(self, tmp_path):
        doc = _Doc()
        doc.works = False
        assert "wrote no DXF" in self._export(doc, tmp_path / "flat.dxf")["error"]

    def test_a_solid_part(self, part, tmp_path):
        assert "action convert" in self._export(part, tmp_path / "flat.dxf")["error"]


class TestBreakCorner:
    @pytest.mark.parametrize("shape, kind", [("round", 39), ("chamfer", 41)])
    def test_one_corner_per_call(self, shape, kind):
        """With two edges in one call Solid Edge changed only one corner."""
        doc = _Doc()
        reply = sheet_parts.break_corners(doc, shape, 0.002, None)
        assert doc.calls == [("corner", 2, kind, 1, 1, 0.002)] * 2
        assert len(reply["features"]) == len(reply["corners_changed"]) == 2

    @pytest.mark.parametrize(
        "shape, size, which",
        [
            ("blob", 0.002, None),
            ("", 0.002, None),
            (39, 0.002, None),
            ("round", 0.0, None),
            ("round", -0.002, None),
            ("round", math.nan, None),
            ("round", math.inf, None),
            ("round", 0.1, None),  # as long as the side
            ("chamfer", 0.1, [0]),
            ("round", 0.002, [2]),
            ("round", 0.002, [-1]),
            ("round", 0.002, [0, 9]),
            ("round", 0.002, []),
            ("round", 0.002, [True]),
            ("round", 0.002, ["0"]),
        ],
    )
    def test_wrong_input_never_reaches_solid_edge(self, shape, size, which):
        """A wrong call leaves Solid Edge unable to convert any part until it is restarted."""
        doc = _Doc()
        with pytest.raises(ValueError, match="Nothing was changed"):
            sheet_parts.break_corners(doc, shape, size, which)
        assert doc.calls == []

    def test_inside_corners_are_never_offered(self):
        doc = _Doc()
        real = doc._edges

        def turned_inward():
            edges = real()
            for face in edges[0].faces:
                face.normal = tuple(-part for part in face.normal)
            return edges

        doc._edges = turned_inward
        assert [corner.middle[0] for corner in sheet_parts.corners(doc)] == [0.2]

    def test_a_part_with_no_free_corner(self):
        doc = _Doc()
        doc.corner_at = []
        with pytest.raises(ValueError, match="no free outside corner"):
            sheet_parts.break_corners(doc, "round", 0.002, None)
        assert doc.calls == []

    def test_a_corner_that_did_not_change_is_taken_away(self):
        doc = _Doc()
        doc.works = False
        with pytest.raises(RuntimeError, match="as it was"):
            sheet_parts.break_corners(doc, "round", 0.002, None)
        assert doc.features.Count == 2


class TestUnbend:
    def test_what_solid_edge_is_asked(self):
        doc = _Doc()
        assert sheet_parts.unbend(doc, [0])["feature"] == "Unbend_1"
        assert doc.calls == [("unbend", 2, 2.0, 0.003)]  # the largest face, and the inner one

    @pytest.mark.parametrize("which", [None, [0, 1], [5], []])
    def test_one_bend_that_exists(self, which):
        doc = _Doc()
        with pytest.raises(ValueError):
            sheet_parts.unbend(doc, which)
        assert doc.calls == []

    def test_rebend_takes_the_flat_strip(self):
        doc = _Doc()
        box = ((0.0,) * 3, (0.1, 0.1, 0.0))
        strip, sheet = _Face(PLANE, box), _Face(PLANE, box)
        side = _Face(PLANE, box, normal=(1.0, 0.0, 0.0))
        doc.model.Unbends.items.append(SimpleNamespace(Faces=lambda query: _List([strip, side])))
        doc.model.Body.Edges = lambda query: _List(
            [_Edge((0.0,) * 3, (0.0, 0.1, 0.0), each) for each in ((side, strip), (strip, sheet))]
        )

        def rebend(face):
            doc.calls.append(("rebend", face.ID))
            doc.model.Rebends.items.append(face)
            doc._feature("Rebend_1", 2)

        doc.model.Rebends.Add = rebend
        assert sheet_parts.rebend(doc)["feature"] == "Rebend_1"
        assert doc.calls == [("rebend", strip.ID)]

    def test_nothing_to_fold(self):
        with pytest.raises(ValueError, match="No bend is unfolded"):
            sheet_parts.rebend(_Doc())


class TestTab:
    def test_what_solid_edge_is_asked(self):
        doc = _Doc()
        doc.ModelingMode = 2
        sheet_parts.add_tab(doc, "profile")
        # In ordered mode the tab lands beside the sheet.
        assert doc.calls == [("tab", 1, "profile", 1)]

    def test_not_below_ordered_features(self):
        doc = _Doc()
        doc._feature("BreakCorner_1", 2)
        with pytest.raises(ValueError, match="before BreakCorner_1"):
            sheet_parts.add_tab(doc, "profile")
        assert doc.calls == []

    def test_a_tab_that_added_nothing(self):
        doc = _Doc()
        doc.works = False
        with pytest.raises(RuntimeError, match="added no tab"):
            sheet_parts.add_tab(doc, "profile")

    def test_undo_after_a_save_is_not_claimed(self):
        doc = _Doc()
        doc.Redo = lambda: doc.calls.append(("redo",))
        sheet_parts.add_tab(doc, "profile")
        with pytest.raises(RuntimeError, match="NOT taken back"):
            sync_edits.undo(doc)
        assert doc.calls[1:] == [("undo",)] * 4 + [("redo",)] * 4

    def test_a_sketch_is_needed(self):
        manager, sketches = MagicMock(), MagicMock()
        manager.get_active_document.return_value = _Doc()
        sketches.get_active_sketch.return_value = None
        assert "closed sketch" in FeatureManager(manager, sketches).add_tab()["error"]
