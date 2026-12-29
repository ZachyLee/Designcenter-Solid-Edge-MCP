"""
Unit tests for AssemblyManager query backend methods.

Tests query mixin: GetOccurrenceBoundingBox, GetBom, GetDocumentTree,
GetComponentDisplayName, GetOccurrenceDocument, GetSubOccurrences,
CheckInterference, IsSubassembly, GetOccurrenceBodies,
GetOccurrenceStyle, GetFaceStyle, GetOccurrence.
Uses unittest.mock to simulate COM objects.
"""

import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends.constants import DocumentTypeConstants

IG_ASSEMBLY_DOCUMENT = DocumentTypeConstants.igAssemblyDocument
IG_DRAFT_DOCUMENT = DocumentTypeConstants.igDraftDocument
IG_PART_DOCUMENT = DocumentTypeConstants.igPartDocument


@pytest.fixture
def asm_mgr():
    """Create AssemblyManager with mocked dependencies."""
    from solidedge_mcp.backends.assembly import AssemblyManager

    dm = MagicMock()
    doc = MagicMock()
    doc.Type = IG_ASSEMBLY_DOCUMENT
    dm.get_active_document.return_value = doc
    return AssemblyManager(dm), doc


@pytest.fixture
def asm_mgr_with_sketch():
    """Create AssemblyManager with mocked doc and sketch manager."""
    from solidedge_mcp.backends.assembly import AssemblyManager

    dm = MagicMock()
    sm = MagicMock()
    doc = MagicMock()
    doc.Type = IG_ASSEMBLY_DOCUMENT
    dm.get_active_document.return_value = doc
    return AssemblyManager(dm, sm), doc, sm


# ============================================================================
# OCCURRENCE BOUNDING BOX
# ============================================================================


class TestGetOccurrenceBoundingBox:
    def test_success(self, asm_mgr):
        """GetRangeBox returns the points; it does not fill the buffers.

        This test used to mock it as mutating its arguments, which is not what
        pywin32 does with an [in,out] SAFEARRAY. Real components therefore came
        back with a zero-sized box, verified against Solid Edge 2026.
        """
        am, doc = asm_mgr
        occ = MagicMock()
        occ.GetRangeBox.return_value = ((0.0, 0.0, 0.0), (0.1, 0.2, 0.3))

        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_occurrence_bounding_box(0)
        assert result["component_index"] == 0
        assert result["min"] == [0.0, 0.0, 0.0]
        assert result["max"] == [0.1, 0.2, 0.3]
        assert result["size"] == pytest.approx([0.1, 0.2, 0.3])
        # Two plain lists, sized 3, and nothing else.
        args, kwargs = occ.GetRangeBox.call_args
        assert args == ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0])
        assert not kwargs

    def test_part_inside_a_subassembly_by_path(self, asm_mgr):
        am, doc = asm_mgr
        part = MagicMock()
        part.GetRangeBox.return_value = ((1.0, 2.0, 3.0), (1.5, 2.5, 3.5))
        sub = MagicMock()
        sub.SubOccurrences.Count = 1
        sub.SubOccurrences.Item.return_value = part
        doc.Occurrences.Count = 3
        doc.Occurrences.Item.return_value = sub

        result = am.get_occurrence_bounding_box(0, path=[2, 0])

        doc.Occurrences.Item.assert_called_once_with(3)
        sub.SubOccurrences.Item.assert_called_once_with(1)
        part.GetRangeBox.assert_called_once_with([0.0, 0.0, 0.0], [0.0, 0.0, 0.0])
        assert result["path"] == [2, 0]
        assert "component_index" not in result
        assert result["min"] == [1.0, 2.0, 3.0]
        assert result["size"] == pytest.approx([0.5, 0.5, 0.5])

    def test_a_turned_part_gives_its_own_size_too(self, asm_mgr):
        am, doc = asm_mgr
        shaft = MagicMock()
        shaft.GetRangeBox.return_value = ((0.0, 0.0, 0.0), (0.0304, 0.508, 0.0304))
        shaft.OccurrenceDocument.Models.Count = 1
        body = shaft.OccurrenceDocument.Models.Item.return_value.Body
        body.GetRange.return_value = ((0.0, 0.0, 0.0), (0.0254, 0.508, 0.0254))
        doc.Occurrences.Count = 1
        doc.Occurrences.Item.return_value = shaft

        shaft.GetMatrix.return_value = (0.8, 0, -0.6, 0, 0, 1, 0, 0, 0.6, 0, 0.8, 0, 5, 5, 5, 1)
        result = am.get_occurrence_bounding_box(0)
        assert result["size"] == pytest.approx([0.0304, 0.508, 0.0304])
        assert result["own_size"] == pytest.approx([0.0254, 0.508, 0.0254])
        assert "turned" in result["note"]

        shaft.OccurrenceDocument.Models.Count = 2  # which body is the part? then only the note
        result = am.get_occurrence_bounding_box(0)
        assert "own_size" not in result and "turned" in result["note"]

        # Turned by a quarter: the box is as large as the part.
        shaft.GetMatrix.return_value = (0, 0, 1, 0, 0, 1, 0, 0, -1, 0, 0, 0, 5, 5, 5, 1)
        assert "note" not in am.get_occurrence_bounding_box(0)

        shaft.GetMatrix.side_effect = RuntimeError("no matrix")
        assert "error" not in am.get_occurrence_bounding_box(0)

    def test_path_past_the_end_of_a_level(self, asm_mgr):
        am, doc = asm_mgr
        sub = MagicMock()
        sub.SubOccurrences.Count = 1
        doc.Occurrences.Count = 3
        doc.Occurrences.Item.return_value = sub

        result = am.get_occurrence_bounding_box(0, path=[2, 4])
        assert result == {"error": "Invalid path [2, 4]: level 1 has 1 item(s)"}

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        del doc.Occurrences  # Remove attribute

        result = am.get_occurrence_bounding_box(0)
        assert "error" in result

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 2
        doc.Occurrences = occurrences

        result = am.get_occurrence_bounding_box(5)
        assert "error" in result


# ============================================================================
# BOM
# ============================================================================


class TestGetBom:
    def test_basic_bom(self, asm_mgr):
        am, doc = asm_mgr

        occ1 = MagicMock()
        occ1.OccurrenceFileName = "C:/parts/bolt.par"
        occ1.Name = "Bolt_1"
        occ1.IncludeInBom = True
        occ1.IsPatternItem = False

        occ2 = MagicMock()
        occ2.OccurrenceFileName = "C:/parts/bolt.par"
        occ2.Name = "Bolt_2"
        occ2.IncludeInBom = True
        occ2.IsPatternItem = False

        occ3 = MagicMock()
        occ3.OccurrenceFileName = "C:/parts/plate.par"
        occ3.Name = "Plate_1"
        occ3.IncludeInBom = True
        occ3.IsPatternItem = False

        occurrences = MagicMock()
        occurrences.Count = 3
        occurrences.Item.side_effect = lambda i: [None, occ1, occ2, occ3][i]
        doc.Occurrences = occurrences

        result = am.get_bom()
        assert result["total_occurrences"] == 3
        assert result["unique_parts"] == 2

        # Find bolt and plate in BOM
        bolt = next(b for b in result["bom"] if "bolt" in b["file_path"])
        plate = next(b for b in result["bom"] if "plate" in b["file_path"])
        assert bolt["quantity"] == 2
        assert plate["quantity"] == 1

    def test_excludes_non_bom_items(self, asm_mgr):
        am, doc = asm_mgr

        occ1 = MagicMock()
        occ1.OccurrenceFileName = "C:/parts/bolt.par"
        occ1.Name = "Bolt_1"
        occ1.IncludeInBom = True
        occ1.IsPatternItem = False

        occ2 = MagicMock()
        occ2.OccurrenceFileName = "C:/parts/ref.par"
        occ2.Name = "Reference_1"
        occ2.IncludeInBom = False
        occ2.IsPatternItem = False

        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.side_effect = lambda i: [None, occ1, occ2][i]
        doc.Occurrences = occurrences

        result = am.get_bom()
        assert result["unique_parts"] == 1
        assert result["bom"][0]["name"] == "Bolt_1"

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_bom()
        assert "error" in result

    def test_empty_assembly(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 0
        doc.Occurrences = occurrences

        result = am.get_bom()
        assert result["total_occurrences"] == 0
        assert result["unique_parts"] == 0
        assert result["bom"] == []


# ============================================================================
# DOCUMENT TREE
# ============================================================================


class TestGetDocumentTree:
    def test_flat_assembly(self, asm_mgr):
        am, doc = asm_mgr

        occ1 = MagicMock()
        occ1.Name = "Part_1"
        occ1.OccurrenceFileName = "C:/parts/part1.par"
        occ1.Visible = True
        occ1.SubOccurrences.Count = 0

        occ2 = MagicMock()
        occ2.Name = "Part_2"
        occ2.OccurrenceFileName = "C:/parts/part2.par"
        occ2.Visible = True
        occ2.SubOccurrences.Count = 0

        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.side_effect = lambda i: [None, occ1, occ2][i]
        doc.Occurrences = occurrences
        doc.Name = "Assembly.asm"

        result = am.get_document_tree()
        assert result["top_level_count"] == 2
        assert result["tree"][0]["name"] == "Part_1"
        assert result["tree"][1]["file"] == "C:/parts/part2.par"

    def test_nested_assembly(self, asm_mgr):
        am, doc = asm_mgr

        # Sub-occurrence
        sub_occ = MagicMock()
        sub_occ.Name = "SubPart_1"
        sub_occ.OccurrenceFileName = "C:/parts/sub.par"
        sub_occ.Visible = True
        sub_occs = MagicMock()
        sub_occs.Count = 0
        sub_occ.SubOccurrences = sub_occs

        # Top-level occurrence with children
        occ1 = MagicMock()
        occ1.Name = "SubAsm_1"
        occ1.OccurrenceFileName = "C:/asm/sub.asm"
        occ1.Visible = True
        sub_occs_parent = MagicMock()
        sub_occs_parent.Count = 1
        sub_occs_parent.Item.return_value = sub_occ
        occ1.SubOccurrences = sub_occs_parent

        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = occ1
        doc.Occurrences = occurrences
        doc.Name = "TopAsm.asm"

        result = am.get_document_tree()
        assert result["top_level_count"] == 1
        assert result["tree"][0]["name"] == "SubAsm_1"
        assert len(result["tree"][0]["children"]) == 1
        assert result["tree"][0]["children"][0]["name"] == "SubPart_1"

    def test_parts_are_not_asked_for_children_and_boxes_stop_at_level_two(self, asm_mgr):
        am, doc = asm_mgr

        def occ(name, children=()):
            o = MagicMock()
            o.Name = name
            o.GetRangeBox.return_value = ([0.0, 0.0, 0.0], [0.1, 0.2, 0.3])
            o.SubOccurrences.Count = len(children)
            o.SubOccurrences.Item.side_effect = lambda i: children[i - 1]
            return o

        # A part is never asked, even if its collection would answer.
        bolt = occ("bolt.par:1", [MagicMock()])
        deep = occ("deep.psm:2", [MagicMock()])
        inner = occ("inner.asm:1", [deep])
        top = occ("top.asm:1", [inner, bolt])
        doc.Occurrences.Count = 1
        doc.Occurrences.Item.side_effect = lambda i: top

        result = am.get_document_tree()

        assert result["complete"] is True
        assert result["nodes_read"] == 4
        node = result["tree"][0]
        assert node["max"] == [0.1, 0.2, 0.3]  # level one
        assert node["children"][0]["min"] == [0.0, 0.0, 0.0]  # level two
        assert "min" not in node["children"][0]["children"][0]  # level three
        assert "file" not in node["children"][0]
        bolt.SubOccurrences.Item.assert_not_called()
        deep.SubOccurrences.Item.assert_not_called()

    def test_walk_stops_at_the_time_limit_and_counts_what_it_left(self, asm_mgr, monkeypatch):
        from solidedge_mcp.backends.assembly import _query

        am, doc = asm_mgr
        clock = iter(range(0, 1000, 25))  # every read of the clock is 25 s later
        monkeypatch.setattr(_query.time, "monotonic", lambda: next(clock))

        parts = []
        for n in range(5):
            o = MagicMock()
            o.Name = f"p{n}.par:1"
            parts.append(o)
        doc.Occurrences.Count = 5
        doc.Occurrences.Item.side_effect = lambda i: parts[i - 1]

        result = am.get_document_tree()

        # Deadline 60 s: reads at 25 and 50 s, the third check at 75 s stops.
        assert result["complete"] is False
        assert len(result["tree"]) == 2
        assert result["more"] == 3
        assert result["top_level_count"] == 5

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_document_tree()
        assert "error" in result


# ============================================================================
# ASSEMBLY: GET COMPONENT DISPLAY NAME
# ============================================================================


class TestGetComponentDisplayName:
    def test_success(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        # Occurrence has no DisplayName; Name is what Solid Edge shows.
        del occ.DisplayName
        occ.Name = "Bolt_1"
        occ.OccurrenceFileName = "C:/parts/bolt.par"
        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_component_display_name(0)
        assert result["display_name"] == "Bolt_1"
        assert result["name"] == "Bolt_1"
        assert result["file_name"] == "C:/parts/bolt.par"

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.get_component_display_name(5)
        assert "error" in result

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_component_display_name(0)
        assert "error" in result


# ============================================================================
# ASSEMBLY: GET OCCURRENCE DOCUMENT
# ============================================================================


class TestGetOccurrenceDocument:
    def test_success(self, asm_mgr):
        am, doc = asm_mgr
        occ_doc = MagicMock()
        occ_doc.Name = "bolt.par"
        occ_doc.FullName = "C:/parts/bolt.par"
        occ_doc.Type = 1
        occ_doc.ReadOnly = False

        occ = MagicMock()
        occ.OccurrenceDocument = occ_doc
        occ.OccurrenceFileName = "C:/parts/bolt.par"
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_occurrence_document(0)
        assert result["document_name"] == "bolt.par"
        assert result["full_name"] == "C:/parts/bolt.par"
        # A bare 1 does not say "part"; the name leads and the code follows.
        assert result["type"] == "part"
        assert result["type_code"] == 1
        assert result["read_only"] is False

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.get_occurrence_document(5)
        assert "error" in result

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_occurrence_document(0)
        assert "error" in result


# ============================================================================
# ASSEMBLY: GET SUB-OCCURRENCES
# ============================================================================


class TestGetSubOccurrences:
    def test_with_children(self, asm_mgr):
        am, doc = asm_mgr
        # A SubOccurrence names its file SubOccurrenceFileName;
        # OccurrenceFileName is on Occurrence, so the key was always missing.
        child1 = MagicMock()
        child1.Name = "SubPart_1"
        child1.SubOccurrenceFileName = "C:/parts/sub1.par"
        del child1.OccurrenceFileName

        child2 = MagicMock()
        child2.Name = "SubPart_2"
        child2.SubOccurrenceFileName = "C:/parts/sub2.par"
        del child2.OccurrenceFileName

        sub_occs = MagicMock()
        sub_occs.Count = 2
        sub_occs.Item.side_effect = lambda i: {1: child1, 2: child2}[i]

        occ = MagicMock()
        occ.SubOccurrences = sub_occs
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_sub_occurrences(0)
        assert result["count"] == 2
        assert result["sub_occurrences"][0]["name"] == "SubPart_1"
        assert result["sub_occurrences"][1]["file"] == "C:/parts/sub2.par"

    def test_no_children(self, asm_mgr):
        am, doc = asm_mgr
        sub_occs = MagicMock()
        sub_occs.Count = 0

        occ = MagicMock()
        occ.SubOccurrences = sub_occs
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_sub_occurrences(0)
        assert result["count"] == 0
        assert result["sub_occurrences"] == []

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.get_sub_occurrences(5)
        assert "error" in result

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_sub_occurrences(0)
        assert "error" in result


# ============================================================================
# INTERFERENCE CHECK
# ============================================================================


def _named(name):
    occurrence = MagicMock()
    occurrence.Name = name
    return occurrence


def _clashing_doc(doc, answer, report=None):
    """Three parts; ``answer`` is what Solid Edge fills into the out parameters."""
    parts = [_named("shaft.par:1"), _named("plate.par:1"), _named("screw.par:1")]
    doc.Occurrences.Count = len(parts)
    doc.Occurrences.Item.side_effect = lambda i: parts[i - 1]
    doc._oleobj_.GetIDsOfNames.return_value = 24579

    def invoke(dispid, lcid, flags, result, types, *args):
        if isinstance(args[7], str):  # the report call: argument 8 is the file path
            if report is None:
                raise RuntimeError("E_FAIL")
            with open(args[7], "w", encoding="utf-8-sig") as out:
                out.write(report)
            return (answer[0], answer[1])
        return answer

    doc._oleobj_.InvokeTypes.side_effect = invoke
    return parts


REPORT = """Report Name: clashes.txt
Select Set #1:
    shaft.par:1
    plate.par:1

Interferences:
    1 of 2
    shaft.par:1
    Located at:     0.00 mm     -430.25 mm     400.05 mm

    plate.par:1
    Located at:     0.00 mm     -496.96 mm     400.05 mm

    Interference Volume 21291.413 mm^3
    Located at:     0.00 mm     -309.56 mm     400.05 mm

    2 of 2
    plate.par:1
    screw.par:1
    Interference Volume 352.326 mm^3
"""


def _answers(pairs, report):
    def invoke(dispid, lcid, flags, result, types, *args):
        if isinstance(args[7], str):
            if report is None:
                raise RuntimeError("E_FAIL")
            with open(args[7], "w", encoding="utf-8-sig") as out:
                out.write(report)
            return pairs[:2]
        return pairs

    return invoke


class TestCheckInterference:
    @pytest.fixture(autouse=True)
    def _plain_objects(self, monkeypatch):
        # The fakes are plain objects already; win32com is not there to wrap them.
        from solidedge_mcp.backends.assembly import _query

        monkeypatch.setattr(_query, "_late_bound", lambda item: item)

    @pytest.mark.parametrize("component_index", [None, 0])
    def test_the_assembly_is_updated_before_each_check(self, asm_mgr, component_index):
        # Solid Edge 2026: after one check, a part moved inside a subassembly was not seen by the
        # next (17 clashes, 18 after UpdateAll or on a freshly opened assembly).
        am, doc = asm_mgr
        _clashing_doc(doc, (1, 0, (), ()))
        order = []
        doc.UpdateAll.side_effect = lambda: order.append("update")
        check = doc._oleobj_.InvokeTypes.side_effect
        doc._oleobj_.InvokeTypes.side_effect = lambda *a: (order.append("check"), check(*a))[1]

        am.check_interference(component_index)
        am.check_interference(component_index)

        assert order == ["update", "check", "update", "check"]

    def test_no_count_when_the_assembly_cannot_be_updated(self, asm_mgr):
        am, doc = asm_mgr
        _clashing_doc(doc, (1, 0, (), ()))
        doc.UpdateAll.side_effect = RuntimeError("E_FAIL")

        result = am.check_interference()

        assert "error" in result and "count" not in result

    def test_every_pair_is_checked_with_the_types_solid_edge_accepts(self, asm_mgr):
        am, doc = asm_mgr
        parts = _clashing_doc(doc, (1, 0, (), ()))

        result = am.check_interference()

        assert "overlaps only" in result.pop("note")
        assert result.pop("checked").startswith("every pair of parts in ")
        assert result == {
            "status": "no_interference",
            "analysis": "no interference",
            "count": 0,
            "clashes": [],
            "component_checked": None,
        }
        doc._oleobj_.GetIDsOfNames.assert_called_once_with(0, "CheckInterference")
        # Verified on Solid Edge 2026: set 1 as an array of objects by value, the
        # status by reference, six plain fillers that are 0, the count by reference
        # and the two result arrays as in/out arrays of objects, given empty.
        doc._oleobj_.InvokeTypes.assert_called_once_with(
            24579,
            0,
            1,
            (24, 0),
            (
                (3, 1),
                (0x2009, 1),
                (0x4003, 2),
                (12, 1),
                (12, 1),
                (12, 1),
                (12, 1),
                (12, 1),
                (12, 1),
                (0x400C, 2),
                (0x6009, 3),
                (0x6009, 3),
            ),
            3,
            parts,
            0,
            4,  # seInterferenceComparisonSet1vsItself
            0,
            0,
            False,
            0,
            0,
            0,
            [],
            [],
        )

    def test_one_component_is_checked_against_all_others(self, asm_mgr):
        am, doc = asm_mgr
        parts = _clashing_doc(doc, (1, 0, None, None))

        result = am.check_interference(component_index=1)

        assert result["status"] == "no_interference"
        # A count of 0 for one component was told as the count of the whole machine.
        assert result["checked"].startswith("only ")
        assert "not the number for the whole assembly" in result["checked"]
        args = doc._oleobj_.InvokeTypes.call_args.args[5:]
        # Set 1 against set 2, with all others named (seInterferenceComparisonSet1vsSet2).
        assert args[:6] == (1, [parts[1]], 0, 1, 2, [parts[0], parts[2]])

    def test_clashes_are_named_and_get_the_volume_from_the_report(self, asm_mgr):
        am, doc = asm_mgr
        parts = _clashing_doc(doc, (2, 2, (), ()), report=REPORT)
        # A part inside a subassembly comes back as a Reference: no Name, an Object.
        reference = MagicMock(spec=["Object"])
        reference.Object = parts[2]
        doc._oleobj_.InvokeTypes.side_effect = _answers(
            (2, 2, (parts[0], parts[1]), (parts[1], reference)), REPORT
        )

        result = am.check_interference()

        assert result["status"] == "interference"
        assert result["analysis"] == "confirmed interference"
        assert result["count"] == 2
        assert result["clashes"] == [
            {
                "component_a": "shaft.par:1",
                "component_b": "plate.par:1",
                "volume_mm3": 21291.413,
                "path_a": [0],
                "path_b": [1],
            },
            # This Reference does not say where it sits.
            {
                "component_a": "plate.par:1",
                "component_b": "screw.par:1",
                "volume_mm3": 352.326,
                "path_a": [1],
                "path_b": None,
            },
        ]
        report_call = doc._oleobj_.InvokeTypes.call_args_list[1].args
        assert len(report_call[4]) == 10
        assert report_call[12].endswith("clashes.txt") and report_call[13] == 9

    def test_clashes_are_still_listed_when_the_report_fails(self, asm_mgr):
        am, doc = asm_mgr
        parts = _clashing_doc(doc, None)
        doc._oleobj_.InvokeTypes.side_effect = _answers((2, 1, (parts[0],), (parts[1],)), None)

        result = am.check_interference()

        assert result["clashes"] == [
            {
                "component_a": "shaft.par:1",
                "component_b": "plate.par:1",
                "path_a": [0],
                "path_b": [1],
            }
        ]

    def _nested(self, doc, slides, clash_in, chain_is_whole=True):
        """A shaft, then slides slide.asm copies, each with a plate; the one in clash_in clashes."""

        def collection(items):
            found = MagicMock()
            found.Count = len(items)
            found.Item.side_effect = lambda i: items[i - 1]
            return found

        shaft = _named("shaft.par:1")
        tops = []
        for n in range(1, slides + 1):
            slide = _named(f"slide.asm:{n}")
            slide.SubOccurrences = collection([_named("rail.par:1"), _named("plate.par:1")])
            tops.append(slide)
        _clashing_doc(doc, None)
        doc.Occurrences = collection([shaft, *tops])
        reference = MagicMock(spec=["Object", "GetOccurrencesInPath"])
        reference.Object = _named("plate.par:1")
        # Solid Edge 2026: the top occurrence, how many below it, how many it found, and those.
        below = (_named("plate.par:1"),) if chain_is_whole else ()
        reference.GetOccurrencesInPath.return_value = (tops[clash_in - 1], 1, len(below), below)
        doc._oleobj_.InvokeTypes.side_effect = _answers((2, 1, (shaft,), (reference,)), None)

    def test_a_part_inside_a_subassembly_gets_the_path_select_set_takes(self, asm_mgr):
        am, doc = asm_mgr
        self._nested(doc, slides=2, clash_in=2)

        clash = am.check_interference()["clashes"][0]

        assert (clash["path_a"], clash["path_b"]) == ([0], [2, 1])

    def test_an_unclear_place_is_null(self, asm_mgr):
        am, doc = asm_mgr
        self._nested(doc, slides=1, clash_in=1, chain_is_whole=False)

        clash = am.check_interference()["clashes"][0]

        assert clash["component_b"] == "plate.par:1" and clash["path_b"] is None

    def test_a_very_big_assembly_is_not_checked_whole(self, asm_mgr, monkeypatch):
        from solidedge_mcp.backends.assembly import _query

        am, doc = asm_mgr
        self._nested(doc, slides=2, clash_in=2)  # a shaft and two slides of two parts: 5 parts
        monkeypatch.setattr(_query, "MAX_PARTS_EVERY_PAIR", 4)

        assert "component_index" in am.check_interference()["error"]
        doc._oleobj_.InvokeTypes.assert_not_called()
        assert am.check_interference(component_index=0)["count"] == 1
        monkeypatch.setattr(_query, "MAX_PARTS_EVERY_PAIR", 5)
        assert am.check_interference()["count"] == 1

    def test_a_big_subassembly_of_a_very_big_assembly_is_not_checked(self, asm_mgr, monkeypatch):
        from solidedge_mcp.backends.assembly import _query

        am, doc = asm_mgr
        self._nested(doc, slides=2, clash_in=2)  # a shaft and two slides of two parts: 5 parts
        monkeypatch.setattr(_query, "MAX_PARTS_OF_ONE", 1)
        assert am.check_interference(component_index=1)["count"] == 1  # the assembly is small
        monkeypatch.setattr(_query, "MAX_PARTS_EVERY_PAIR", 4)
        doc._oleobj_.InvokeTypes.reset_mock()
        assert "smaller subassembly" in am.check_interference(component_index=1)["error"]
        doc._oleobj_.InvokeTypes.assert_not_called()
        monkeypatch.setattr(_query, "MAX_PARTS_OF_ONE", 2)
        assert am.check_interference(component_index=1)["count"] == 1

    def test_a_nonsense_status_is_not_reported_as_no_clashes(self, asm_mgr):
        am, doc = asm_mgr
        _clashing_doc(doc, (14663344, 0, (), ()))

        assert "does not show" in am.check_interference()["error"]

    def test_a_report_in_other_words_gives_no_volumes(self):
        from solidedge_mcp.backends.assembly._query import clash_volumes

        assert clash_volumes("1 von 2\n a\n b\n Volumen 3,5 mm^3") == []
        assert clash_volumes(REPORT) == [
            (frozenset({"shaft.par:1", "plate.par:1"}), 21291.413),
            (frozenset({"plate.par:1", "screw.par:1"}), 352.326),
        ]

    def test_invalid_index_still_validated(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 2
        doc.Occurrences = occurrences

        result = am.check_interference(99)
        assert "Invalid component index" in result["error"]

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.check_interference()
        assert "error" in result

    def test_too_few_components(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.check_interference()
        assert result["status"] == "no_interference"

    def test_invalid_component_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 3
        doc.Occurrences = occurrences

        result = am.check_interference(component_index=10)
        assert "error" in result


# ============================================================================
# ASSEMBLY: IS SUBASSEMBLY
# ============================================================================


class TestIsSubassembly:
    def test_true(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        occ.Subassembly = True
        occ.Name = "SubAsm_1"
        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.is_subassembly(0)
        assert result["is_subassembly"] is True
        assert result["name"] == "SubAsm_1"

    def test_false(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        occ.Subassembly = False
        occ.Name = "Part_1"
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.is_subassembly(0)
        assert result["is_subassembly"] is False

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.is_subassembly(5)
        assert "error" in result

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.is_subassembly(0)
        assert "error" in result


# ============================================================================
# BATCH 8: GET OCCURRENCE BODIES
# ============================================================================


class TestGetOccurrenceBodies:
    """Occurrence.Bodies does not exist; Body is singular."""

    def _assembly(self, doc, occurrence):
        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.return_value = occurrence
        doc.Occurrences = occurrences

    def test_reports_the_single_body(self, asm_mgr):
        am, doc = asm_mgr
        body = MagicMock()
        body.Name = "Body_1"
        body.Volume = 0.001
        body.IsSolid = True
        occ = MagicMock()
        occ.Body = body
        del occ.Bodies
        occ.GetSimplifiedBodies.side_effect = Exception("no simplified bodies")
        self._assembly(doc, occ)

        result = am.get_occurrence_bodies(0)

        assert result["body_count"] == 1
        assert result["bodies"][0]["name"] == "Body_1"
        assert result["bodies"][0]["volume"] == 0.001
        assert result["bodies"][0]["is_solid"] is True

    def test_adds_the_simplified_bodies(self, asm_mgr):
        am, doc = asm_mgr
        main = MagicMock()
        main.Name = "Body_1"
        extra = MagicMock()
        extra.Name = "Body_2"
        occ = MagicMock()
        occ.Body = main
        del occ.Bodies
        occ.GetSimplifiedBodies.return_value = (1, (extra,))
        self._assembly(doc, occ)

        result = am.get_occurrence_bodies(0)

        assert [b["name"] for b in result["bodies"]] == ["Body_1", "Body_2"]

    def test_a_component_with_no_body(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        occ.Body = None
        del occ.Bodies
        occ.GetSimplifiedBodies.side_effect = Exception("none")
        self._assembly(doc, occ)

        result = am.get_occurrence_bodies(0)

        assert result["body_count"] == 0

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        assert "error" in am.get_occurrence_bodies(0)

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        assert "error" in am.get_occurrence_bodies(5)


# ============================================================================
# BATCH 8: GET OCCURRENCE STYLE
# ============================================================================


class TestGetOccurrenceStyle:
    def test_success(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        occ.Style = "Steel"
        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_occurrence_style(0)
        assert result["component_index"] == 0
        assert result["style"] == "Steel"

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_occurrence_style(0)
        assert "error" in result

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.get_occurrence_style(5)
        assert "error" in result


# ============================================================================
# BATCH 8: GET FACE STYLE
# ============================================================================


class TestGetFaceStyle:
    def test_success(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        occ.GetFaceStyle2.return_value = "Aluminum"
        occurrences = MagicMock()
        occurrences.Count = 2
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_face_style(0)
        assert result["component_index"] == 0
        assert result["face_style"] == "Aluminum"
        # GetFaceStyle2(vbHonourPrefs as VT_BOOL)
        occ.GetFaceStyle2.assert_called_once_with(True)

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_face_style(0)
        assert "error" in result

    def test_invalid_index(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        doc.Occurrences = occurrences

        result = am.get_face_style(5)
        assert "error" in result


# ============================================================================
# GET OCCURRENCE BY ID
# ============================================================================


class TestGetOccurrence:
    def test_success(self, asm_mgr):
        am, doc = asm_mgr
        occ = MagicMock()
        occ.Name = "Part_1"
        occ.OccurrenceFileName = "C:/parts/part1.par"
        occ.GetTransform.return_value = [0.1, 0.2, 0.3, 0.0, 0.0, 0.0]
        occ.Visible = True

        occurrences = MagicMock()
        occurrences.GetOccurrence.return_value = occ
        doc.Occurrences = occurrences

        result = am.get_occurrence(42)
        assert result["internal_id"] == 42
        assert result["name"] == "Part_1"
        assert result["file_path"] == "C:/parts/part1.par"
        assert result["position"] == [0.1, 0.2, 0.3]
        occurrences.GetOccurrence.assert_called_once_with(42)

    def test_not_assembly(self, asm_mgr):
        am, doc = asm_mgr
        doc.Type = IG_PART_DOCUMENT

        result = am.get_occurrence(1)
        assert "error" in result
        assert "not an assembly" in result["error"]

    def test_com_error(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.GetOccurrence.side_effect = Exception("ID not found in occurrences")
        doc.Occurrences = occurrences

        result = am.get_occurrence(99999)
        assert "error" in result
        assert "ID not found" in result["error"]


# ============================================================================
# TRANSFORM UNITS
# ============================================================================


class TestTransformUnits:
    """GetTransform reports radians; this server's boundary is degrees.

    Every rotation setter (set_component_transform, put_transform_euler,
    occurrence_rotate) takes degrees, so a caller who read a rotation back
    and passed it straight to a setter was rotating by 1/57th of what they
    read. Each read path must hand back degrees.
    """

    QUARTER_TURN = [0.1, 0.2, 0.3, 0.0, 0.0, math.pi / 2]

    def _occ(self, transform):
        occ = MagicMock()
        occ.Name = "Part_1"
        occ.OccurrenceFileName = "C:/parts/part1.par"
        occ.GetTransform.return_value = transform
        occ.Visible = True
        return occ

    def test_list_components_reports_degrees(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = self._occ(self.QUARTER_TURN)
        doc.Occurrences = occurrences

        comp = am.list_components()["components"][0]
        assert comp["position"] == [0.1, 0.2, 0.3]
        assert comp["rotation_degrees"] == pytest.approx([0.0, 0.0, 90.0])

    def test_list_components_says_first_what_it_leaves_out(self, asm_mgr):
        """A part one level down was reported as not in the assembly."""
        am, doc = asm_mgr
        parts = [self._occ(self.QUARTER_TURN) for _ in range(3)]
        for part, name in zip(parts, ("a.par", "Slide.asm", "Slide.asm"), strict=True):
            part.OccurrenceFileName = f"C:\\x\\{name}"
        doc.Occurrences.Count = 3
        doc.Occurrences.Item.side_effect = lambda index: parts[index - 1]
        reply = am.list_components()
        assert next(iter(reply)) == "note"
        assert "Top level only" in reply["note"] and "find" in reply["note"]
        assert list(reply["parts_inside"]) == ["Slide.asm"]

        doc.Occurrences.Count = 1
        assert "note" not in am.list_components()

    def test_component_info_reports_degrees(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = self._occ(self.QUARTER_TURN)
        doc.Occurrences = occurrences

        info = am.get_component_info(0)
        assert info["rotation_degrees"] == pytest.approx([0.0, 0.0, 90.0])
        assert "rotation_rad" not in info

    def test_component_transform_reports_degrees(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = self._occ(self.QUARTER_TURN)
        doc.Occurrences = occurrences

        result = am.get_component_transform(0)
        assert result["origin"] == [0.1, 0.2, 0.3]
        assert result["rotation_degrees"] == pytest.approx([0.0, 0.0, 90.0])
        assert "rotation_angles" not in result

    def test_get_occurrence_reports_degrees(self, asm_mgr):
        am, doc = asm_mgr
        occurrences = MagicMock()
        occurrences.GetOccurrence.return_value = self._occ(self.QUARTER_TURN)
        doc.Occurrences = occurrences

        info = am.get_occurrence(42)
        assert info["rotation_degrees"] == pytest.approx([0.0, 0.0, 90.0])

    def test_round_trip_through_a_setter(self, asm_mgr):
        """What a read hands back is what a setter accepts."""
        am, doc = asm_mgr
        occ = self._occ(self.QUARTER_TURN)
        occurrences = MagicMock()
        occurrences.Count = 1
        occurrences.Item.return_value = occ
        doc.Occurrences = occurrences

        rotation = am.get_component_transform(0)["rotation_degrees"]
        am.set_component_transform(0, 0.0, 0.0, 0.0, *rotation)

        # PutTransform takes radians: the degrees we read must arrive back as
        # the same radians GetTransform reported.
        assert occ.PutTransform.call_args.args[5] == pytest.approx(math.pi / 2)


class TestPlacedFace:
    CYLINDER, CONE = -114972029, -114972031

    def _part(self, asm_mgr, kind):
        am, doc = asm_mgr
        face = MagicMock()
        face.Geometry.Type = kind
        face.Geometry.GetCylinderData.return_value = ((0.01, 0.02, 0.0), (0.0, 0.0, 1.0), 0.00475)
        part = MagicMock()
        part.Models.Count = 1
        part.Models.Item.return_value.Body.GetFaceByFaceID.return_value = face
        sub = MagicMock()
        sub.SubOccurrences.Count = 1
        sub.SubOccurrences.Item.return_value.SubOccurrenceDocument = part
        doc.Occurrences.Count = 3
        doc.Occurrences.Item.return_value = sub
        return am, part, face

    def test_cylinder_of_a_nested_part_gives_axis_and_radius(self, asm_mgr):
        am, part, face = self._part(asm_mgr, self.CYLINDER)
        assert am.get_placed_face([2, 0], 130) == {
            "path": [2, 0],
            "face_id": 130,
            "geometry": "cylinder",
            "base_point": [0.01, 0.02, 0.0],
            "axis": [0.0, 0.0, 1.0],
            "radius": 0.00475,
        }
        part.Models.Item.assert_called_once_with(1)
        part.Models.Item.return_value.Body.GetFaceByFaceID.assert_called_once_with(130)
        face.Geometry.GetCylinderData.assert_called_once_with([0.0] * 3, [0.0] * 3)

    def test_other_shapes_give_only_what_they_are(self, asm_mgr):
        am, _, face = self._part(asm_mgr, self.CONE)
        result = am.get_placed_face([2, 0], 5)
        assert result == {"path": [2, 0], "face_id": 5, "geometry": "cone"}
        face.Geometry.GetCylinderData.assert_not_called()

    def test_no_such_face_solid_or_part(self, asm_mgr):
        am, part, _ = self._part(asm_mgr, self.CONE)
        part.Models.Item.return_value.Body.GetFaceByFaceID.return_value = None
        assert am.get_placed_face([2, 0], 9) == {"error": "The part has no face with id 9."}
        part.Models.Count = 0
        assert am.get_placed_face([2, 0], 9) == {"error": "The part has no solid in it."}
        assert "no part at 2/4" in am.get_placed_face([2, 4], 9)["error"]
