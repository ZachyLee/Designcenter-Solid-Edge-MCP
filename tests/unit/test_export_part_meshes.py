"""export_file(format="stl_parts"): one STL per part file plus parts.json."""

import json
import struct
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends.constants import DocumentTypeConstants
from solidedge_mcp.backends.export import _part_meshes, _stl_units


def _write_stl(path: str, size: float) -> None:
    """A binary STL of one triangle spanning size x size x size."""
    triangle = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, size, 0, 0, 0, size, size, 0)
    with open(path, "wb") as out:
        out.write(b"\0" * 80 + struct.pack("<I", 1) + triangle)


class FakeCollection:
    def __init__(self, items):
        self.items = items
        self.Count = len(items)

    def Item(self, index):  # noqa: N802 - COM name
        return self.items[index - 1]


def _part_document(saves, name, metres, inch=True):
    """A part document whose STL is written in inches unless inch=False."""
    document = MagicMock()

    def save_copy_as(path):
        saves.append((name, path))
        _write_stl(path, metres / 0.0254 if inch else metres * 1000.0)

    document.SaveCopyAs.side_effect = save_copy_as
    document.Models.Count = 1
    document.Models.Item.return_value.Body.GetRange.return_value = ((0, 0, 0), (metres,) * 3)
    document.Models.Item.return_value.Body.GetExactRange.return_value = (
        (0, 0, 0),
        (metres, metres / 2, 0.0127),
    )
    document.Models.Item.return_value.Body.Style.GetDiffuse.return_value = (0.5, 0.25, 1.0)
    return document


def _occurrence(name, file_name, document=None, children=None, x=0.0, top=True):
    occurrence = SimpleNamespace(
        Name=name,
        Visible=True,
        HasBodyOverride=False,
        FaceStyle=None,
        GetMatrix=lambda _buffer: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 0, 0, 1],
    )
    if top:
        occurrence.OccurrenceFileName = file_name
        occurrence.OccurrenceDocument = document
    else:
        occurrence.SubOccurrenceFileName = file_name
        occurrence.SubOccurrenceDocument = document
    if children is not None:
        occurrence.SubOccurrences = FakeCollection(children)
    return occurrence


@pytest.fixture
def assembly():
    """Top: a.par, then s.asm holding two copies of b.par (the second has a body override)."""
    from solidedge_mcp.backends.export import ExportManager

    saves: list[tuple[str, str]] = []
    a = _part_document(saves, "a", 0.1)
    b = _part_document(saves, "b", 0.02)
    second = _occurrence("b.par:2", r"C:\m\b.par", b, x=0.5, top=False)
    second.HasBodyOverride = True
    doc = MagicMock()
    doc.Type = DocumentTypeConstants.igAssemblyDocument
    doc.Occurrences = FakeCollection(
        [
            _occurrence("a.par:1", r"C:\m\a.par", a, x=0.25),
            _occurrence(
                "s.asm:1",
                r"C:\m\s.asm",
                children=[_occurrence("b.par:1", r"C:\m\b.par", b, top=False), second],
            ),
        ]
    )
    dm = MagicMock()
    dm.get_active_document.return_value = doc
    return ExportManager(dm), doc, saves


@pytest.fixture
def facets(monkeypatch):
    """Two triangles on face 130, then one on face 7, for every body; the calls made for them."""
    from solidedge_mcp.backends.export import _part_meshes

    calls: list[tuple[object, float]] = []

    def body_facets(body, tolerance):
        calls.append((body, tolerance))
        return [0.001 * n for n in range(27)], [130, 130, 7]

    monkeypatch.setattr(_part_meshes, "body_facets", body_facets)
    return calls


def _triangles(path):
    data = path.read_bytes()
    count = struct.unpack("<I", data[80:84])[0]
    assert len(data) == 84 + 50 * count
    return [struct.unpack("<12fH", data[84 + n * 50 : 134 + n * 50]) for n in range(count)]


class TestExportPartMeshes:
    def test_every_placed_part_once_per_file_in_mm(self, assembly, tmp_path):
        em, doc, saves = assembly
        result = em.export_part_meshes(str(tmp_path))
        assert result["status"] == "exported"
        assert (result["part_count"], result["file_count"], result["failed"]) == (3, 2, [])
        assert [name for name, _ in saves] == ["a", "b"]  # b.par saved once for two copies
        # Its body is read once per file too (box, exact size, style), not once per copy:
        # per copy, that reading took longer than saving the Straight Brake's shapes.
        b = doc.Occurrences.Item(2).SubOccurrences.Item(1).SubOccurrenceDocument
        assert b.Models.Item.call_count == 3
        manifest = json.loads((tmp_path / "parts.json").read_text())
        parts = manifest["parts"]
        assert [part["key"] for part in parts] == ["0", "1/0", "1/1"]
        assert parts[1]["stl"] == parts[2]["stl"]
        assert parts[0]["matrix"][12] == 250.0  # metres to mm in the file
        assert parts[2]["override"] is True and "override" not in parts[1]
        assert parts[0]["colour"] == [0.5, 0.25, 1.0]
        assert parts[0]["size_mm"] == [100.0, 50.0, 12.7]  # exact, from the body
        low, high = _stl_units.stl_extents(str(tmp_path / parts[0]["stl"]))
        assert high[0] == pytest.approx(100.0, rel=1e-4)  # inches rescaled to mm

    def test_every_placed_part_is_read_before_any_shape_is_saved(self, assembly, tmp_path):
        """In turn, each save made the next reads slow: 411 of 689 s on the Straight Brake."""
        em, doc, saves = assembly
        saved_before_read: list[int] = []
        for occurrence in (doc.Occurrences.Item(1), *doc.Occurrences.Item(2).SubOccurrences.items):
            matrix = occurrence.GetMatrix([])

            def get_matrix(_buffer, matrix=matrix):
                saved_before_read.append(len(saves))
                return matrix

            occurrence.GetMatrix = get_matrix
        em.export_part_meshes(str(tmp_path))
        assert saved_before_read == [0, 0, 0] and len(saves) == 2

    def test_a_cut_while_saving_shapes_is_said_and_keeps_every_place(
        self, assembly, tmp_path, monkeypatch
    ):
        from solidedge_mcp.backends.export import _part_meshes

        em, doc, _saves = assembly
        clock = [0.0]
        monkeypatch.setattr(_part_meshes.time, "monotonic", lambda: clock[0])
        document = doc.Occurrences.Item(1).OccurrenceDocument
        write_stl = document.SaveCopyAs.side_effect

        def slow_save(path):
            clock[0] += _part_meshes.PARTS_SECONDS + 1
            write_stl(path)

        document.SaveCopyAs.side_effect = slow_save
        result = em.export_part_meshes(str(tmp_path))
        assert result["complete"] is False
        manifest = json.loads((tmp_path / "parts.json").read_text())
        assert manifest["complete"] is False
        assert [part["stl"] for part in manifest["parts"]] == ["p0.stl", None, None]

    def test_a_shape_in_use_for_a_moment_is_tried_again(self, assembly, tmp_path, monkeypatch):
        """One "Access is denied" on a rename ended a whole export (laptop, 24 Dec 2026)."""
        em, _doc, _saves = assembly
        replace, refusals = _stl_units.os.replace, [PermissionError(13, "Access is denied")] * 2

        def busy_replace(source, target):
            if refusals:
                raise refusals.pop()
            replace(source, target)

        monkeypatch.setattr(_stl_units.os, "replace", busy_replace)
        monkeypatch.setattr(_stl_units.time, "sleep", lambda _seconds: None)
        result = em.export_part_meshes(str(tmp_path))
        assert result["status"] == "exported" and result["failed"] == [] and refusals == []
        _low, high = _stl_units.stl_extents(str(tmp_path / "p0.stl"))
        assert high[0] == pytest.approx(100.0, rel=1e-4)  # mm

    def test_a_shape_that_stays_in_use_costs_that_part_only(self, assembly, tmp_path, monkeypatch):
        em, _doc, _saves = assembly
        replace = _stl_units.os.replace

        def busy_replace(source, target):
            if target.endswith("p0.stl"):
                raise PermissionError(13, "Access is denied")
            replace(source, target)

        monkeypatch.setattr(_stl_units.os, "replace", busy_replace)
        monkeypatch.setattr(_stl_units.time, "sleep", lambda _seconds: None)
        result = em.export_part_meshes(str(tmp_path))
        assert [entry["file"] for entry in result["failed"]] == [r"C:\m\a.par"]
        parts = json.loads((tmp_path / "parts.json").read_text())["parts"]
        assert [part["stl"] for part in parts] == [None, "p1.stl", "p1.stl"]

    def test_part_keys_read_only_those_again_and_reply_in_metres(self, assembly, facets, tmp_path):
        em, doc, saves = assembly
        em.export_part_meshes(str(tmp_path))
        saves.clear()
        result = em.export_part_meshes(str(tmp_path), part_keys=["1/1"])
        # Never SaveCopyAs here: Solid Edge crashes when that path is opened again (Start over).
        assert saves == []
        b = doc.Occurrences.Item(2).SubOccurrences.Item(1).SubOccurrenceDocument
        assert facets == [(b.Models.Item.return_value.Body, 0.0001)]
        assert [part["key"] for part in result["parts"]] == ["1/1"]
        assert result["parts"][0]["matrix"][12] == 0.5  # the tool layer converts the reply
        assert result["parts"][0]["size_mm"][2] == 12.7  # already mm: the tool layer leaves it
        assert len(_triangles(tmp_path / result["parts"][0]["stl"])) == 3

    def test_the_size_covers_every_solid_and_one_that_cannot_be_read_is_none(self):
        document = MagicMock()
        document.Models.Count = 2
        bodies = [MagicMock(), MagicMock()]
        bodies[0].GetExactRange.return_value = ((0, 0, 0), (0.01, 0.01, 0.01))
        bodies[1].GetExactRange.return_value = ((-0.005, 0, 0), (0.002, 0.03, 0.01))
        document.Models.Item.side_effect = lambda n: SimpleNamespace(Body=bodies[n - 1])
        assert _part_meshes._exact_size(document) == [15.0, 30.0, 10.0]
        bodies[1].GetExactRange.side_effect = RuntimeError("no body")
        assert _part_meshes._exact_size(document) is None

    def test_part_keys_a_shape_that_cannot_be_read_is_said(self, assembly, monkeypatch, tmp_path):
        from solidedge_mcp.backends.export import _part_meshes

        em, _doc, _saves = assembly
        monkeypatch.setattr(_part_meshes, "body_facets", MagicMock(side_effect=RuntimeError("no")))
        result = em.export_part_meshes(str(tmp_path), part_keys=["0"])
        assert result["parts"][0]["stl"] is None
        assert result["failed"] == [{"file": r"C:\m\a.par", "error": "no"}]

    def test_a_part_file_with_no_solid_model_is_not_saved_and_says_why(self, assembly, tmp_path):
        em, doc, saves = assembly
        doc.Occurrences.items[0].OccurrenceDocument.Models.Count = 0
        result = em.export_part_meshes(str(tmp_path))
        assert result["failed"] == [{"file": r"C:\m\a.par", "error": "the file has no solid in it"}]
        assert [name for name, _ in saves] == ["b"]  # no save of a.par attempted
        parts = json.loads((tmp_path / "parts.json").read_text())["parts"]
        assert parts[0]["stl"] is None and parts[0]["colour"] is None

    def test_a_part_with_no_solid_is_listed_not_fatal(self, assembly, tmp_path):
        em, doc, _saves = assembly
        doc.Occurrences.items[0].OccurrenceDocument.SaveCopyAs.side_effect = lambda path: None
        result = em.export_part_meshes(str(tmp_path))
        assert result["failed"] == [{"file": r"C:\m\a.par", "error": "no STL written (no solid?)"}]
        parts = json.loads((tmp_path / "parts.json").read_text())["parts"]
        assert parts[0]["stl"] is None

    def test_an_existing_manifest_is_kept_without_overwrite(self, assembly, tmp_path):
        em, _doc, _saves = assembly
        (tmp_path / "parts.json").write_text("{}")
        assert "error" in em.export_part_meshes(str(tmp_path))

    def test_not_an_assembly(self, assembly, tmp_path):
        em, doc, _saves = assembly
        doc.Type = DocumentTypeConstants.igPartDocument
        assert "error" in em.export_part_meshes(str(tmp_path))

    def test_part_keys_sharing_a_file_read_it_once(self, assembly, facets, tmp_path):
        em, _doc, _saves = assembly
        result = em.export_part_meshes(str(tmp_path), part_keys=["1/0", "1/1"])
        assert len(facets) == 1
        assert [part["stl"] for part in result["parts"]] == ["p0.stl", "p0.stl"]

    def test_the_key_of_a_sub_assembly_gives_all_its_parts(self, assembly, facets, tmp_path):
        em, *_ = assembly
        result = em.export_part_meshes(str(tmp_path), part_keys=["1"])
        assert [part["key"] for part in result["parts"]] == ["1/0", "1/1"]

    def test_the_parts_of_a_hidden_sub_assembly_are_hidden(self, assembly, facets, tmp_path):
        em, doc, _saves = assembly
        doc.Occurrences.items[1].Visible = False
        result = em.export_part_meshes(str(tmp_path), part_keys=["0", "1"])
        assert [part["visible"] for part in result["parts"]] == [True, False, False]

    def test_part_keys_skip_sub_assemblies_that_hold_none(self, assembly, facets, tmp_path):
        em, doc, _saves = assembly
        old = doc.Occurrences.items[1]
        reads: list[int] = []

        class Counted(SimpleNamespace):
            @property
            def SubOccurrences(self):  # noqa: N802 - COM name; counts the walks into it
                reads.append(1)
                return old.SubOccurrences

        doc.Occurrences.items[1] = Counted(
            **{k: v for k, v in vars(old).items() if k != "SubOccurrences"}
        )
        result = em.export_part_meshes(str(tmp_path), part_keys=["0"])
        assert [part["key"] for part in result["parts"]] == ["0"]
        assert reads == [] and len(facets) == 1
        em.export_part_meshes(str(tmp_path), part_keys=["1/1"])
        assert reads == [1]

    def test_a_part_with_no_style_gets_its_colour_from_a_step_copy_once_per_file(
        self, assembly, tmp_path
    ):
        """A SolidWorks part: every style call answers None; the STEP copy carries the colour."""
        em, doc, saves = assembly
        step_saves: list[str] = []
        for occurrence in (doc.Occurrences.Item(1), doc.Occurrences.Item(2).SubOccurrences.Item(1)):
            document = (
                occurrence.OccurrenceDocument
                if hasattr(occurrence, "OccurrenceDocument")
                else occurrence.SubOccurrenceDocument
            )
            document.Models.Item.return_value.Body.Style = None
            write_stl = document.SaveCopyAs.side_effect

            def save_copy_as(path, write_stl=write_stl):
                if not path.endswith(".stp"):
                    return write_stl(path)
                assert not __import__("os").path.exists(path)  # never an existing path
                step_saves.append(path)
                with open(path, "w", encoding="utf-8") as out:
                    out.write(
                        "#1=ADVANCED_FACE('',(#5),#6,.T.);\n#2=MANIFOLD_SOLID_BREP('',#3);\n"
                        "#10=COLOUR_RGB('',1.,0.502,0.251);\n#11=FILL_AREA_STYLE_COLOUR('',#10);\n"
                        "#12=PRESENTATION_STYLE_ASSIGNMENT((#11));\n#13=STYLED_ITEM('',(#12),#2);\n"
                    )

            document.SaveCopyAs.side_effect = save_copy_as
        em.export_part_meshes(str(tmp_path))
        parts = json.loads((tmp_path / "parts.json").read_text())["parts"]
        assert [part["colour"] for part in parts] == [[1.0, 0.502, 0.251]] * 3
        assert len(step_saves) == 2  # a.par and b.par once each, not once per copy
        assert list(tmp_path.glob("*.stp")) == []  # the copies are deleted again

        # The refresh after an edit keeps it quick: no STEP copy, the viewer keeps its colours.
        step_saves.clear()
        result = em.export_part_meshes(str(tmp_path), part_keys=["0"])
        assert step_saves == [] and result["parts"][0]["colour"] is None

    def test_colours_come_after_every_shape_and_stop_at_the_time_limit(
        self, assembly, tmp_path, monkeypatch
    ):
        """Read in the walk, the copies cut the Straight Brake's shapes at the time limit."""
        from solidedge_mcp.backends.export import _part_meshes

        em, doc, saves = assembly
        clock = [0.0]
        monkeypatch.setattr(_part_meshes.time, "monotonic", lambda: clock[0])
        order: list[str] = []
        a = doc.Occurrences.Item(1).OccurrenceDocument
        b = doc.Occurrences.Item(2).SubOccurrences.Item(1).SubOccurrenceDocument
        for name, document in (("a", a), ("b", b)):
            document.Models.Item.return_value.Body.Style = None
            write_stl = document.SaveCopyAs.side_effect

            def save_copy_as(path, name=name, write_stl=write_stl):
                order.append(f"{name}{path[-4:]}")
                if path.endswith(".stl"):
                    return write_stl(path)
                assert not __import__("os").path.exists(path)  # never an existing path
                clock[0] += _part_meshes.PARTS_SECONDS + 1  # one copy uses up the time
                with open(path, "w", encoding="utf-8") as out:
                    # One colour, its second number cut by a line break as Parasolid cuts them.
                    out.write(
                        "**END_OF_HEADER****\nT51 : TRANSMIT FILE 83 3 14 1 .46666666\n"
                        "8653488 .2 81 1 15\n"
                    )

            document.SaveCopyAs.side_effect = save_copy_as
        result = em.export_part_meshes(str(tmp_path))
        # Both shapes first; then b.par (placed twice) before a.par, which the limit leaves grey.
        # A part of one colour needs the quick Parasolid copy only, no STEP copy.
        assert order == ["a.stl", "b.stl", "b.x_t"]
        assert result["complete"] is True and result["file_count"] == 2
        assert result["colour_seconds"] == _part_meshes.PARTS_SECONDS + 1
        parts = json.loads((tmp_path / "parts.json").read_text())["parts"]
        assert [part["colour"] for part in parts] == [None, [1.0, 0.4667, 0.2], [1.0, 0.4667, 0.2]]
        assert sorted(path.name for path in tmp_path.iterdir()) == [
            "p0.stl",
            "p1.stl",
            "parts.json",
        ]

    def test_a_part_of_several_colours_asks_the_step_copy_which_covers_most_faces(
        self, assembly, tmp_path
    ):
        em, doc, _saves = assembly
        document = doc.Occurrences.Item(1).OccurrenceDocument
        document.Models.Item.return_value.Body.Style = None
        write_stl = document.SaveCopyAs.side_effect
        copies = {
            # Parasolid: grey twice, red once; it cannot say which covers more faces.
            ".x_t": "**END_OF_HEADER**\nT51 83 3 7 .5 .5 .5 83 3 8 .5 .5 .5 83 3 9 1 0 0 1\n",
            # STEP: three faces, the solid red, one face grey: red covers two.
            ".stp": "#1=ADVANCED_FACE('',(#5),#6,.T.);\n#2=ADVANCED_FACE('',(#5),#6,.T.);\n"
            "#3=ADVANCED_FACE('',(#5),#6,.T.);\n#4=MANIFOLD_SOLID_BREP('',#7);\n"
            "#10=COLOUR_RGB('',1.,0.,0.);\n#11=COLOUR_RGB('',0.5,0.5,0.5);\n"
            "#12=STYLED_ITEM('',(#10),#4);\n#13=OVER_RIDING_STYLED_ITEM('',(#11),#1,#12);\n",
        }

        def save_copy_as(path):
            if path.endswith(".stl"):
                return write_stl(path)
            with open(path, "w", encoding="utf-8") as out:
                out.write(copies[path[-4:]])

        document.SaveCopyAs.side_effect = save_copy_as
        em.export_part_meshes(str(tmp_path))
        assert json.loads((tmp_path / "parts.json").read_text())["parts"][0]["colour"] == [1, 0, 0]

    def test_a_step_copy_that_fails_leaves_the_part_without_colour(self, assembly, tmp_path):
        em, doc, _saves = assembly
        document = doc.Occurrences.Item(1).OccurrenceDocument
        document.Models.Item.return_value.Body.Style = None
        write_stl = document.SaveCopyAs.side_effect

        def save_copy_as(path):
            if path.endswith(".stp"):
                raise RuntimeError("no STEP translator")
            write_stl(path)

        document.SaveCopyAs.side_effect = save_copy_as
        result = em.export_part_meshes(str(tmp_path))
        assert result["status"] == "exported" and result["failed"] == []
        assert json.loads((tmp_path / "parts.json").read_text())["parts"][0]["colour"] is None


class TestExportFaceMesh:
    """export_file(format="face_mesh"): each triangle says which face it lies on."""

    def test_a_nested_part_with_the_face_of_each_triangle(self, assembly, facets, tmp_path):
        em, doc, saves = assembly
        nested = doc.Occurrences.Item(2).SubOccurrences.Item(2).SubOccurrenceDocument
        path = tmp_path / "p0.stl"
        result = em.export_face_mesh(str(path), ["1/1"])
        assert result["status"] == "exported" and result["triangle_count"] == 3
        assert result["face_ids"] == [130, 7]
        assert facets == [(nested.Models.Item.return_value.Body, 0.0001)]
        assert saves == []  # nothing saved by Solid Edge
        triangles = _triangles(path)
        assert [each[12] for each in triangles] == [0, 0, 1]
        assert triangles[0][:3] == (0.0, 0.0, 0.0)
        assert triangles[1][3:12] == pytest.approx([float(n) for n in range(9, 18)])  # mm

    def test_a_face_of_a_second_solid_has_no_id(self, assembly, facets, tmp_path):
        em, doc, _saves = assembly
        doc.Occurrences.Item(1).OccurrenceDocument.Models.Count = 2
        path = tmp_path / "p0.stl"
        result = em.export_face_mesh(str(path), ["0"])
        assert result["face_ids"] == [130, 7] and result["triangle_count"] == 6
        assert [each[12] for each in _triangles(path)] == [0, 0, 1, 65535, 65535, 65535]

    @pytest.mark.parametrize("keys", [None, [], ["0", "1/0"], ["x"], ["9"], ["1/9"], ["0/0"]])
    def test_a_key_that_names_no_single_part_is_refused(self, assembly, facets, tmp_path, keys):
        em, _doc, _saves = assembly
        assert "error" in em.export_face_mesh(str(tmp_path / "p0.stl"), keys)
        assert not (tmp_path / "p0.stl").exists()

    def test_an_existing_file_is_kept_without_overwrite(self, assembly, facets, tmp_path):
        em, _doc, _saves = assembly
        path = tmp_path / "p0.stl"
        path.write_text("mine")
        assert "error" in em.export_face_mesh(str(path), ["0"])
        assert path.read_text() == "mine"
        assert em.export_face_mesh(str(path), ["0"], overwrite=True)["status"] == "exported"

    def test_the_edges_in_a_file_beside_it(self, assembly, facets, tmp_path, monkeypatch):
        em, doc, _saves = assembly
        body = doc.Occurrences.Item(1).OccurrenceDocument.Models.Item.return_value.Body
        monkeypatch.setattr(_part_meshes, "edges_for_picking", lambda each: [{"id": each is body}])
        path = tmp_path / "e.json"
        result = em.export_face_mesh(str(tmp_path / "p.stl"), ["0"], edges_path=str(path))
        assert result["edges_file"] == str(path) and result["edge_count"] == 1
        assert json.loads(path.read_text()) == {"units": "mm", "edges": [{"id": True}]}
        # The same guard as the STL, before either file is touched.
        again = em.export_face_mesh(str(tmp_path / "q.stl"), ["0"], edges_path=str(path))
        assert "error" in again and not (tmp_path / "q.stl").exists()

    def test_the_faces_come_also_without_the_edges(self, assembly, facets, tmp_path, monkeypatch):
        em, _doc, _saves = assembly
        monkeypatch.setattr(
            _part_meshes, "edges_for_picking", MagicMock(side_effect=RuntimeError("too slow"))
        )
        path = tmp_path / "e.json"
        result = em.export_face_mesh(str(tmp_path / "p.stl"), ["0"], edges_path=str(path))
        assert result["status"] == "exported" and result["edges_error"] == "too slow"
        assert "edges_file" not in result and not path.exists()


@pytest.mark.parametrize(("call_seconds", "expected"), [("900", 720), ("120", 480), ("0", 480)])
def test_the_export_uses_the_time_a_call_may_take(monkeypatch, call_seconds, expected):
    monkeypatch.setenv("SOLIDEDGE_MCP_CALL_TIMEOUT", call_seconds)
    assert _part_meshes._parts_seconds() == expected
