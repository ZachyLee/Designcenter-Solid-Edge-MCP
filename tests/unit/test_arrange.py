"""Swap, mirror, repeat, spread out and link, on parts that behave as Solid Edge 2026 did."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import arrange, gaps, placement_undo

GROUND, GEAR, RIGID = 1959028688, -1244417873, 1917428400
FOLDER = "C:\\model\\"


class _List:
    def __init__(self, items):
        self.items = items

    @property
    def Count(self):  # noqa: N802 - COM member name
        return len(self.items)

    def Item(self, index):  # noqa: N802 - COM member name
        return self.items[index - 1]


class _Relation:
    def __init__(self, doc, kind, parts):
        self.doc, self.Type, self.parts, self.Status = doc, kind, parts, 0
        doc.relations.append(self)

    def Delete(self):  # noqa: N802 - COM member name
        self.doc.relations.remove(self)


class _Placed:
    """A placed part: a box around its origin, or a subassembly with ``inside``."""

    def __init__(self, name, at=(0, 0, 0), half=(0.01, 0.01, 0.01), inside=None, rounds=()):
        self.Name, self.half, self.inside, self.rounds = f"{name}:1", half, inside, rounds
        self.OccurrenceFileName = self.SubOccurrenceFileName = FOLDER + name
        self.matrix = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, *map(float, at), 1.0]
        self.SubOccurrences = _List(inside) if inside else None
        self.OccurrenceDocument = self.SubOccurrenceDocument = self
        self.Models = object()
        self.doc = None

    @property
    def Reference(self):  # noqa: N802 - COM member name
        return ("reference", self)

    @property
    def Relations3d(self):  # noqa: N802 - COM member name
        return _List([each for each in self.doc.relations if self in each.parts])

    def GetMatrix(self, buffer):  # noqa: N802 - COM member name
        return tuple(self.matrix)

    def PutMatrix(self, matrix, replace):  # noqa: N802 - COM member name
        assert replace is True
        self.matrix = list(matrix)

    def GetRangeBox(self, low, high):  # noqa: N802 - COM member name
        at = self.matrix[12:15]
        return tuple(tuple(a + s * h for a, h in zip(at, self.half, strict=True)) for s in (-1, 1))

    def Mirror(self, plane):  # noqa: N802 - COM member name
        axis = {1: 2, 2: 0, 3: 1}[plane]
        at = self.matrix[12:15]
        at[axis] = -at[axis]
        self.doc.add(_Placed("arm_mir.par", at, self.half))


class _Assembly:
    FullName = FOLDER + "machine.asm"

    def __init__(self, *parts):
        self.parts, self.relations, self.missing, self.hidden = [], [], (), ()
        self.replaced, self.gears = [], []
        self.AsmRefPlanes = _List([1, 2, 3])
        for part in parts:
            self.add(part)
            _Relation(self, GROUND, [part]).Status = 1
        self.Occurrences = _List(self.parts)
        self.Occurrences.AddWithMatrix = self._add_with_matrix
        self.Relations3d = _List(self.relations)
        self.Relations3d.AddGear = self._gear
        self.Relations3d.AddRigidSet = lambda n, parts: _Relation(self, RIGID, parts)
        self.Relations3d.AddGround = lambda part: _Relation(self, GROUND, [part])

    def add(self, part):
        part.doc = self
        self.parts.append(part)

    def _add_with_matrix(self, file, matrix):
        self.add(_Placed(file.removeprefix(FOLDER), matrix[12:15], (0.005, 0.005, 0.01)))

    def GetSuppressedComponents(self, count):  # noqa: N802 - COM member name
        return len(self.hidden), self.hidden

    def GetMissingFilesInfo(self):  # noqa: N802 - COM member name
        return self.missing

    def ReplaceComponents(self, shapes, file, option):  # noqa: N802 - COM member name
        self.replaced.append((shapes, file, option))
        for shape in shapes:
            part = shape[1] if isinstance(shape, tuple) else shape
            if part in self.parts or isinstance(shape, tuple):  # else: silently nothing
                part.OccurrenceFileName = part.SubOccurrenceFileName = file
                part.Name = file.removeprefix(FOLDER) + ":1"

    def CreateReference(self, part, face):  # noqa: N802 - COM member name
        return (part, face)

    def _gear(self, one, two, kind, ratio_type, ratio1, ratio2, flip):
        relation = _Relation(self, GEAR, [one[0], two[0]])
        relation.ratio = ratio2 / ratio1 * (-1 if flip else 1)
        self.gears.append((kind, ratio_type, ratio1, ratio2, flip))
        return relation

    def DragComponentRotation(self, part, x, y, angle, *rest):  # noqa: N802 - COM member name
        solve, clash, grounded, _, _, _, sensitivity, _ = rest
        assert (x, y, solve, clash, grounded, sensitivity) == (0, 0, True, False, False, 0.001)
        for relation in self.relations:
            relation.Status = 1
        self._turn(part, angle)
        for relation in self.relations:
            if relation.Type == GEAR and part is relation.parts[0]:
                self._turn(relation.parts[1], angle * relation.ratio)
            if relation.Type == RIGID and part in relation.parts:
                self._turn(next(each for each in relation.parts if each is not part), angle)

    def _turn(self, part, angle):
        if angle and not any(e.Type == GROUND and part in e.parts for e in self.relations):
            at = tuple(part.matrix[12:15])
            part.matrix = gaps.turned(part.matrix, at, (0.0, 0.0, 1.0), angle)


def _hole(x, y, radius=0.0033, length=0.01, axis=(0.0, 0.0, 1.0), hole=True):
    return arrange._Round((x, y, 0.0), axis, radius, length, hole)


@pytest.fixture(autouse=True)
def _records(monkeypatch):
    def round_faces(part, matrix):
        for each in part.rounds:
            middle = arrange._to_world(matrix, each.middle, True)
            yield "face", each._replace(middle=middle), 2 * math.pi

    monkeypatch.setattr(arrange, "_round_faces", round_faces)
    monkeypatch.setattr(arrange, "late_bound", lambda each: each)
    placement_undo.forget()
    yield
    placement_undo.forget()


# --- missing files ---------------------------------------------------------


def test_missing_and_outside_files_are_told_apart():
    lost, far = _Placed("nut.par"), _Placed("pin.par")
    far.SubOccurrenceFileName = "D:\\old\\pin.par"
    doc = _Assembly(_Placed("plate.par"), _Placed("sub.asm", inside=[lost, far]))
    doc.missing = ((FOLDER + "nut.par", (1, 2)),)
    reply = arrange.missing_files(doc)
    assert reply["missing"] == [{"file": FOLDER + "nut.par", "placed": 2}]
    assert reply["outside_the_folder"] == [{"file": "D:\\old\\pin.par", "placed": 1}]
    assert reply["complete"] is True and "outside_note" in reply


def test_a_suppressed_part_is_named_and_a_failure_names_none():
    doc = _Assembly(_Placed("plate.par"))
    assert arrange.suppressed_names(doc) == {}
    doc.hidden = (MagicMock(),)
    doc.hidden[0].Name = "nut.par:1"
    assert arrange.suppressed_names(doc) == {"suppressed_components": ["nut.par:1"]}


# --- swap ------------------------------------------------------------------


def test_swap_all_reaches_the_copy_in_a_subassembly_by_its_reference():
    inner, top = _Placed("m6.par"), _Placed("m6.par", (0.1, 0, 0))
    doc = _Assembly(top, _Placed("plate.par"), _Placed("sub.asm", inside=[inner]))
    paths = arrange.copies(doc, [0])
    assert paths == [[0], [2, 0]]
    reply = arrange.swap(doc, paths, FOLDER + "m8.par")
    assert doc.replaced == [([top, ("reference", inner)], FOLDER + "m8.par", 0)]
    assert reply["count"] == 2 and reply["changed_components"] == [0, 2]
    assert "sub.asm" in reply["inside_subassemblies"]
    assert reply["was"][0]["old_file"] == FOLDER + "m6.par"


def test_swap_tells_the_size_of_a_turned_part_itself():
    def body(*size):
        model = MagicMock()
        model.Body.GetRange.return_value = ((0.0, 0.0, 0.0), size)
        return _List([model])

    shaft = _Placed("d25.par", half=(0.0152, 0.254, 0.0152))
    shaft.Models = body(0.0254, 0.508, 0.0254)
    doc = _Assembly(shaft)
    replace = doc.ReplaceComponents

    def swapped(shapes, file, option):
        replace(shapes, file, option)
        shaft.Models, shaft.half = body(0.028, 0.508, 0.028), (0.0168, 0.254, 0.0168)

    doc.ReplaceComponents = swapped
    was = arrange.swap(doc, [[0]], FOLDER + "d28.par")["was"][0]
    assert was["old_size"] == pytest.approx([0.0254, 0.508, 0.0254])
    assert was["new_size"] == pytest.approx([0.028, 0.508, 0.028])
    # The new part cannot be read: both sizes are boxes then, never one of each.
    doc.ReplaceComponents = lambda *a: (replace(*a), setattr(shaft, "Models", object()))
    was = arrange.swap(doc, [[0]], FOLDER + "d30.par")["was"][0]
    assert was["old_size"] == was["new_size"] == pytest.approx([0.0336, 0.508, 0.0336])


def test_a_subassembly_placed_twice_gives_its_part_once():
    inner = _Placed("m6.par")
    doc = _Assembly(_Placed("sub.asm", inside=[inner]), _Placed("sub.asm", inside=[inner]))
    assert arrange.swap(doc, [[0, 0], [1, 0]], FOLDER + "m8.par")["count"] == 2
    assert len(doc.replaced[0][0]) == 1


def test_swap_does_not_believe_silence():
    doc = _Assembly(_Placed("m6.par"))
    doc.ReplaceComponents = lambda *a: None
    with pytest.raises(RuntimeError, match="not one"):
        arrange.swap(doc, [[0]], FOLDER + "m8.par")
    with pytest.raises(ValueError, match="already"):
        arrange.swap(doc, [[0]], FOLDER + "M6.par")
    with pytest.raises(ValueError, match="itself"):
        arrange.swap(doc, [[0]], doc.FullName)


# --- mirror and repeat -----------------------------------------------------


def test_mirror_across_a_moved_plane():
    doc = _Assembly(_Placed("plate.par"), _Placed("arm.par", (0.02, 0, 0)))
    reply = arrange.mirror(doc, 1, 2, 0.05)
    assert doc.parts[2].matrix[12] == pytest.approx(0.08)
    assert reply["changed_components"] == [2] and "warning" not in reply
    assert reply["new_file"] == FOLDER + "arm_mir.par"


def test_mirror_refuses_a_copy_in_the_same_place():
    doc = _Assembly(_Placed("arm.par", (0.02, 0, 0)))
    with pytest.raises(ValueError, match="same place"):
        arrange.mirror(doc, 0, 3, 0.0)
    assert len(doc.parts) == 1


def _bolted(*more, rounds=None):
    holes = rounds or (_hole(-0.04, 0), _hole(0, 0), _hole(0.04, 0))
    plate = _Placed("plate.par", half=(0.05, 0.05, 0.005), rounds=holes)
    screw = _Placed(
        "m6.par", (-0.04, 0, 0), (0.005, 0.005, 0.01), rounds=(_hole(0, 0, 0.003, hole=False),)
    )
    return _Assembly(plate, screw, *more)


def test_a_screw_goes_to_the_other_equal_holes_only():
    holes = (
        *(_hole(x, 0) for x in (-0.04, 0, 0.04)),
        _hole(0.02, 0.02, 0.005),  # another size
        _hole(0.03, 0.03, axis=(1.0, 0.0, 0.0)),  # another direction
        *(_hole(-0.02, 0.02, r) for r in (0.0033, 0.006)),  # with a counterbore
    )
    filled = _Placed("pin.par", (0.04, 0, 0), (0.003, 0.003, 0.01))
    doc = _bolted(filled, rounds=holes)
    reply = arrange.to_holes(doc, 1, [0])
    assert [each.matrix[12:15] for each in doc.parts[3:]] == [[0.0, 0.0, 0.0]]
    assert (reply["copies"], reply["already_filled_by"]) == (1, ["pin.par:1"])
    assert (reply["same_holes"], reply["other_holes"]) == (3, 3)
    assert arrange.to_holes(doc, 1, [0])["status"] == "nothing_to_copy"


def test_a_cover_over_a_hole_does_not_fill_it():
    cover = _Placed("cover.par", (0.04, 0, 0.0101), (0.02, 0.02, 0.005))
    assert arrange.to_holes(_bolted(cover), 1, [0])["copies"] == 2


def test_a_part_that_stands_in_no_hole_is_refused():
    doc = _bolted()
    doc.parts[1].matrix[13] = 0.01
    with pytest.raises(ValueError, match="stands in 0 holes"):
        arrange.to_holes(doc, 1, [0])


def test_along_with_calls_the_pattern_and_can_be_deleted():
    doc = _Assembly(_Placed("washer.par"), _Placed("m6.par"), _Placed("m6.par", (0.1, 0, 0)))
    patterns = doc.AssemblyPatterns = MagicMock(Count=0)
    patterns.CreateDuplicateEx.side_effect = lambda *a: doc.add(_Placed("washer.par"))
    reply = arrange.along_with(doc, 0, 1)
    patterns.CreateDuplicateEx.assert_called_once_with(
        "Copies 1", 1, [doc.parts[0]], doc.parts[1], 1, [doc.parts[2]]
    )
    assert reply["copies"] == 1 and "Copies 1" in reply["undo"]
    patterns.Count = 1
    patterns.Item.return_value.Name = "Copies 1"
    arrange.delete_pattern(doc, "Copies 1")
    patterns.Delete.assert_called_once_with("Copies 1")
    with pytest.raises(ValueError, match="Copies 1"):
        arrange.delete_pattern(doc, "Other")


# --- exploded view ---------------------------------------------------------


def _stack():
    return _Assembly(
        _Placed("plate.par", half=(0.05, 0.05, 0.005)),
        _Placed("screw.par", (0, 0, 0.004), (0.005, 0.005, 0.01)),
        _Placed("washer.par", (0, 0, 0.006), (0.008, 0.008, 0.001)),
    )


def test_explode_keeps_the_order_and_a_save_keeps_the_places():
    doc = _stack()
    places = [list(part.matrix) for part in doc.parts]
    reply = arrange.explode(doc, 0.02)
    heights = [part.matrix[14] for part in doc.parts]
    assert reply["stays"] == "plate.par:1" and heights[0] == 0
    assert heights[2] == pytest.approx(0.026), "20 mm between the plate and the washer"
    assert heights[1] - 0.01 == pytest.approx(heights[2] + 0.001 + 0.02)
    with placement_undo.together(doc):
        assert [part.matrix for part in doc.parts] == places
    assert [part.matrix[14] for part in doc.parts] == heights
    for change in (
        lambda: arrange.explode(doc, 0.02),
        lambda: arrange.mirror(doc, 1, 1, 0.0),
        lambda: arrange.swap(doc, [[1]], FOLDER + "x.par"),
        lambda: placement_undo.remember(doc, doc.parts[1]),
    ):
        with pytest.raises(ValueError, match="collapse"):
            change()
    arrange.collapse(doc)
    assert [part.matrix for part in doc.parts] == places
    with pytest.raises(ValueError, match="not on"):
        arrange.collapse(doc)


def test_undo_closes_the_exploded_view():
    doc = _stack()
    arrange.explode(doc, 0.0)
    assert placement_undo.undo(doc)["component"] == "the exploded view"
    assert doc.parts[1].matrix[14] == 0.004


# --- parts that turn together ----------------------------------------------


def _wheels(second_axis=1.0):
    return _Assembly(
        _Placed("small.par", rounds=(_hole(0, 0, 0.01, hole=False),)),
        _Placed("big.par", (0.1, 0, 0), rounds=(_hole(0, 0, 0.02, axis=(0, 0, second_axis)),)),
    )


@pytest.mark.parametrize(("opposite", "axis"), [(True, 1.0), (False, 1.0), (True, -1.0)])
def test_a_gear_turns_as_asked(opposite, axis):
    doc = _wheels(axis)
    reply = arrange.gear(doc, (0, 1), (2.0, 1.0), opposite)
    assert doc.gears[-1][:4] == (0, 0, 2.0, 1.0)
    assert reply["no_longer_grounded"] == ["small.par:1", "big.par:1"]
    assert [each.Type for each in doc.relations] == [GEAR]
    assert all(part.matrix[0] == 1.0 for part in doc.parts), "the trial turn is taken back"
    arrange.turn_linked(doc, 0, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), math.radians(30))
    turned = math.degrees(math.atan2(doc.parts[1].matrix[1], doc.parts[1].matrix[0]))
    assert turned == pytest.approx(-15 if opposite else 15)
    placement_undo.undo(doc)
    assert all(part.matrix[0] == pytest.approx(1.0) for part in doc.parts)


def test_the_trial_turn_of_a_gear_leaves_a_tied_shaft_where_it_was():
    # A chat of 26 Dec 2026: the shaft stood 1 degree off its disc after the gear was added.
    doc = _wheels()
    shaft = _Placed("shaft.par", rounds=(_hole(0, 0, 0.005, hole=False),))
    doc.add(shaft)
    arrange.tie(doc, 2, 0)
    arrange.gear(doc, (0, 1), (2.0, 1.0), True)
    assert shaft.matrix[0] == 1.0


def test_a_gear_that_does_not_turn_is_taken_back_and_grounds_return():
    doc = _wheels()
    doc.DragComponentRotation = lambda *a: None
    with pytest.raises(RuntimeError, match="did not turn along"):
        arrange.gear(doc, (0, 1), (1.0, 1.0), True)
    assert [each.Type for each in doc.relations] == [GROUND, GROUND]


def test_two_tied_parts_lose_their_ground():
    doc = _wheels()
    arrange.tie(doc, 0, 1)
    assert [each.Type for each in doc.relations] == [RIGID]
    assert placement_undo.is_linked(doc.parts[0])
    with pytest.raises(ValueError, match="two different"):
        arrange.tie(doc, 1, 1)


def test_a_linked_part_turns_only_about_its_own_round_face():
    doc = _wheels()
    arrange.gear(doc, (0, 1), (1.0, 1.0), True)
    with pytest.raises(ValueError, match="none is on this line"):
        arrange.turn_linked(doc, 0, (0.03, 0.0, 0.0), (0.0, 0.0, 1.0), 0.1)


def test_a_relation_that_blocks_the_turn_is_told_and_nothing_moves():
    doc = _wheels()
    with pytest.raises(RuntimeError, match="do not let it turn"):
        arrange.turn_linked(doc, 0, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 0.1)
