"""Variants on fakes that answer as Solid Edge 2026 did (26 and 27 Dec 2026)."""

from __future__ import annotations

import math
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import placement_undo, sync_edits, variants
from solidedge_mcp.backends.comutil import document_name, document_path
from solidedge_mcp.backends.query import QueryManager

from .test_solidworks_file import NS, UP, assembly, record, reference, write

HOME = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


class ComError(Exception):
    pass


class _List:
    def __init__(self, items):
        self.items = items

    @property
    def Count(self):  # noqa: N802 - COM member name
        return len(self.items)

    def Item(self, index):  # noqa: N802 - COM member name
        if isinstance(index, str):
            return next(each for each in self.items if each.Name == index)
        return self.items[index - 1]


class _Placed:
    def __init__(self, asm, name):
        self.asm, self.Name = asm, f"{name}.par:1"
        self.OccurrenceFileName = f"C:\\model\\{name}.par"

    @property
    def Visible(self):  # noqa: N802 - COM member name
        return self.asm.state()["visible"].get(self.Name, True)

    @Visible.setter
    def Visible(self, value):  # noqa: N802 - COM member name
        self.asm.state()["visible"][self.Name] = value

    def PutMatrix(self, matrix, replace):  # noqa: N802 - COM member name
        assert replace is True and len(matrix) == 16
        self.asm.state()["places"][self.Name] = list(matrix)


class _Member:
    def __init__(self, asm, name):
        self.asm, self.MemberName = asm, name

    def ExcludeObject(self, occurrence):  # noqa: N802 - COM member name
        assert self.asm.active == self.MemberName
        self.asm.dirty = True
        self.asm.state()["out"].add(occurrence.Name)


class _Family(_List):
    def __init__(self, asm):
        super().__init__([])
        self.asm, self.GlobalEditMode = asm, True

    @property
    def ActiveMember(self):  # noqa: N802 - COM member name
        return self.asm.active

    def _new(self, name):
        if name in self.asm.states:
            raise ComError("E_INVALIDARG")
        was = self.asm.state()
        self.asm.states[name] = {
            "visible": dict(was["visible"]),
            "places": dict(was["places"]),
            "out": set(was["out"]),
        }
        self.items.append(_Member(self.asm, name))
        self.asm.active, self.asm.dirty = name, True

    def NewMember(self, name):  # noqa: N802 - COM member name
        self._new(name)

    def ActivateMember(self, name):  # noqa: N802 - COM member name
        if name not in [each.MemberName for each in self.items]:
            raise ComError("E_INVALIDARG")
        self.asm.active = name

    def DeleteMember(self, name):  # noqa: N802 - COM member name
        if name == self.items[0].MemberName:
            raise ComError("E_INVALIDARG")  # as Solid Edge does
        self.items[:] = [each for each in self.items if each.MemberName != name]
        del self.asm.states[name]

    def SaveMember(self, name, path):  # noqa: N802 - COM member name
        if self.asm.dirty:
            raise ComError("E_FAIL")
        with open(path, "w") as file:
            file.write(name)


class _Assembly:
    Type, ReadOnly = 3, False

    def __init__(self, path, parts=("plate", "bolt", "pin")):
        self.path, self.dirty, self.saves = str(path), True, 0
        self.states = {"": {"visible": {}, "places": {}, "out": set()}}
        self.active, self.family = "", None
        self.parts = [_Placed(self, name) for name in parts]

    def state(self):
        return self.states[self.active]

    @property
    def FullName(self):  # noqa: N802 - COM member name
        return self.path + ("!Master\x01" if self.family else "")

    @property
    def Name(self):  # noqa: N802 - COM member name
        return os.path.basename(self.path) + ("!Master\x01" if self.family else "")

    @property
    def IsFileFamilyByDocument(self):  # noqa: N802 - COM member name
        return self.family is not None

    @property
    def AssemblyFamilyMembers(self):  # noqa: N802 - COM member name
        return self.family

    @property
    def Occurrences(self):  # noqa: N802 - COM member name
        return _List([each for each in self.parts if each.Name not in self.state()["out"]])

    def Save(self):  # noqa: N802 - COM member name
        self.dirty, self.saves = False, self.saves + 1

    def CreateFamilyFile(self, first, second, positions):  # noqa: N802 - COM member name
        assert positions is False  # with True no part can be left out
        if self.dirty:
            raise ComError("E_FAIL")
        self.family = _Family(self)
        self.states[first] = self.states.pop("")
        self.active = first
        self.family.items.append(_Member(self, first))
        self.family._new(second)


@pytest.fixture(autouse=True)
def _no_records():
    placement_undo.forget()
    yield
    placement_undo.forget()


@pytest.fixture
def machine(tmp_path):
    return _Assembly(tmp_path / "top.asm")


# --- assembly ---------------------------------------------------------------


def test_the_first_variant_saves_first_and_leaves_parts_out_of_it_alone(machine):
    reply = variants.add(machine, "Light", None, [2, 0])
    assert (reply["active"], reply["copy_of"]) == ("Light", "Default")
    assert reply["left_out"] == ["plate.par:1", "pin.par:1"]
    assert reply["variants"] == ["Default", "Light"]
    assert machine.dirty is False  # an unsaved family breaks every later save
    assert machine.family.GlobalEditMode is False
    assert variants.use(machine, "default")["component_count"] == 3
    assert variants.use(machine, "Light")["component_count"] == 1


def test_a_place_belongs_to_the_active_variant_and_undo_does_not_cross_over(machine):
    placement_undo.remember_places(machine, [(machine.parts[0], HOME)])
    variants.add(machine, "Open", None, None)
    assert "error" in placement_undo.undo(machine)
    machine.parts[0].PutMatrix([2.0] * 16, True)
    placement_undo.remember_places(machine, [(machine.parts[0], HOME)])
    variants.use(machine, "Default")
    assert "error" in placement_undo.undo(machine)
    assert machine.states["Default"]["places"] == {}


@pytest.mark.parametrize("name", ["", "a/b", "a!b", "a.", "x" * 61, 'q"'])
def test_a_name_that_makes_no_file_name_is_refused(machine, name):
    with pytest.raises(ValueError, match="Give name"):
        variants.add(machine, name, None, None)
    assert machine.saves == 0


def test_refusals_change_nothing(machine):
    for given in ([3], [-1], [0, 1, 2]):
        with pytest.raises(ValueError, match="without"):
            variants.add(machine, "Light", None, given)
    with pytest.raises(ValueError, match="already"):
        variants.add(machine, "default", None, None)
    with pytest.raises(ValueError, match="no variants yet"):
        variants.use(machine, "Light")
    with pytest.raises(ValueError, match="no sizes"):
        variants.add(machine, "Light", {"L": 1.0}, None)
    assert machine.family is None and machine.saves == 0


@pytest.mark.parametrize("change", [{"path": "Assembly1"}, {"ReadOnly": True}])
def test_an_unsaved_or_read_only_file_is_refused_before_a_question_box(machine, change):
    for name, value in change.items():
        setattr(machine, name, value)
    with pytest.raises(ValueError, match="saved file"):
        variants.add(machine, "Light", None, None)
    assert machine.saves == 0


def test_the_exploded_view_must_be_closed_first(machine):
    placement_undo._apart[placement_undo._key(machine)] = [(machine.parts[0], HOME)]
    with pytest.raises(ValueError, match="exploded view"):
        variants.add(machine, "Light", None, None)


def test_the_file_opens_in_the_first_variant_so_that_one_stays(machine):
    said = "always opens in 'Default'"
    assert said in variants.add(machine, "Light", None, [0])["note"]
    assert said in variants.add(machine, "Bare", None, None)["note"]
    assert said in variants.use(machine, "Light")["note"]
    with pytest.raises(ValueError, match="'Default' is the first variant.*has to stay"):
        variants.delete(machine, "default")
    assert machine.active == "Light"


def test_delete_leaves_the_last_one_and_goes_to_another_first(machine):
    variants.add(machine, "Light", None, None)
    reply = variants.delete(machine, "light")
    assert (reply["deleted"], reply["active"]) == ("Light", "Default")
    with pytest.raises(ValueError, match="last variant"):
        variants.delete(machine, "Default")


def test_files_are_written_after_a_save_and_never_over_another(machine, tmp_path):
    variants.add(machine, "Light", None, None)
    machine.dirty = True
    reply = variants.files(machine, "")
    assert [os.path.basename(each["path"]) for each in reply["files"]] == [
        "top Default.asm",
        "top Light.asm",
    ]
    with pytest.raises(ValueError, match="exist already"):
        variants.files(machine, "Light")
    assert (tmp_path / "top Light.asm").read_text() == "Light"


def test_a_name_that_starts_with_the_file_name_does_not_repeat_it():
    path = os.path.join("folder", "bracket.par")
    assert variants._file_for(path, "long") == os.path.join("folder", "bracket long.par")
    assert variants._file_for(path, "Bracket 300") == os.path.join("folder", "Bracket 300.par")


def test_the_name_of_a_family_is_shown_without_its_member(machine):
    variants.add(machine, "Light", None, None)
    assert document_path(machine) == machine.path
    assert document_name(machine) == "top.asm"
    assert variants.path_to_draw(machine) == machine.path + "!Light"
    odd = SimpleNamespace(FullName="C:\\a.asm!b\\part.par", Name="wow!.par")
    assert (document_path(odd), document_name(odd)) == ("C:\\a.asm!b\\part.par", "wow!.par")


# --- SolidWorks -------------------------------------------------------------


def solidworks(folder, configurations, **more):
    write(folder, "top.sldasm", assembly(configurations, **more))


BASE = [reference("plate"), reference("bolt"), reference("pin")]


def test_the_configurations_that_differ_become_variants(machine, tmp_path):
    solidworks(
        tmp_path,
        {
            "Default": BASE,
            "Bare": [reference("plate"), reference("bolt", out="YES"), reference("pin")],
            "Step": [reference("plate", hidden="YES"), reference("bolt"), reference("pin", "M5")],
            "Open": [reference("plate"), reference("bolt"), reference("pin", at=UP)],
            "Stroke": BASE,
        },
        stale=["Stroke", "Bare"],
    )
    listed = {
        each["name"]: each for each in variants.listing(machine)["solidworks"]["configurations"]
    }
    assert listed["Default"] == {"name": "Default", "opened": True}
    assert listed["Bare"] == {"name": "Bare", "left_out": 1, "not_rebuilt": True}
    assert listed["Step"] == {"name": "Step", "hidden": 1, "other_part_sizes": ["pin: M5"]}
    assert "no difference" in listed["Stroke"]["differs"]

    reply = variants.from_solidworks(machine)
    assert [each["name"] for each in reply["made"]] == ["Bare", "Step", "Open"]
    assert [each["name"] for each in reply["not_made"]] == ["Stroke"]
    assert "did not rebuild" in reply["not_made"][0]["why"]
    assert machine.active == "Default" and machine.dirty is False
    assert machine.states["Default"] == {"visible": {}, "places": {}, "out": set()}
    assert machine.states["Bare"]["out"] == {"bolt.par:1"}
    assert machine.states["Step"]["visible"] == {"plate.par:1": False}
    assert machine.states["Open"]["places"]["pin.par:1"][13] == 0.3
    assert list(machine.states["Open"]["places"]) == ["pin.par:1"]

    # Again, with one of them gone and another variant in front: only that one is made.
    variants.delete(machine, "Step")
    variants.use(machine, "Bare")
    again = variants.from_solidworks(machine)
    assert [each["name"] for each in again["made"]] == ["Step"]
    assert machine.states["Step"]["out"] == set()  # a copy of Default, not of the one in front
    assert {"name": "Bare", "why": "there is a variant of this name already"} in again["not_made"]
    machine.family.items.pop(0)  # renamed by hand in Solid Edge
    with pytest.raises(ValueError, match="nothing to start from"):
        variants.from_solidworks(machine)


@pytest.mark.parametrize("used", ["M5", "M4"])
def test_a_part_from_an_assembly_has_the_size_that_the_assembly_uses(tmp_path, used):
    features = "".join(f'<swModel swConfigurationName="{name}"/>' for name in ("M4", "M5", "M6"))
    about = (
        '<Properties><property name="SW-Configuration Name" pid="7"><vt:lpstr>M4</vt:lpstr>'
        "</property></Properties>"
    )
    write(
        tmp_path,
        "pin.sldprt",
        record("swXmlContents/Features", f"<a {NS}>{features}</a>".encode()),
        record("docProps/ISolidWorksInformation.xml", about.encode()),
    )
    solidworks(tmp_path, {"Default": [reference("plate"), reference("pin", used)]})
    told = variants._describe(str(tmp_path / "pin.par"))["solidworks"]
    if used == "M4":  # both ways give the same one
        assert told["configurations"][0] == {"name": "M4", "opened": True}
        return
    assert told["configurations"] == [
        {"name": "M4", "last_saved": True},
        {"name": "M5", "used_by": ["top.sldasm"]},
        {"name": "M6"},
    ]
    assert "came in with that assembly" in told["note"]


def test_copies_of_one_file_are_paired_in_their_order(tmp_path):
    machine = _Assembly(tmp_path / "top.asm", ("bolt", "plate", "bolt"))
    for number, each in enumerate(machine.parts, 1):
        each.Name = f"{each.Name}{number}"
    first, second = reference("Bolt"), reference("Bolt", out="YES")
    solidworks(
        tmp_path,
        {
            "Default": [reference("Plate"), first, first],
            "Bare": [reference("Plate"), first, second],
        },
    )
    variants.from_solidworks(machine)
    assert machine.states["Bare"]["out"] == {"bolt.par:13"}


def test_an_assembly_that_was_changed_since_is_refused(machine, tmp_path):
    solidworks(tmp_path, {"Default": BASE[:2], "Open": BASE[:2]})
    with pytest.raises(ValueError, match="no longer those"):
        variants.from_solidworks(machine)
    assert machine.family is None


def test_without_a_readable_solidworks_file_it_says_so(machine, tmp_path):
    assert "solidworks" not in variants.listing(machine)
    with pytest.raises(ValueError, match="no SolidWorks assembly"):
        variants.from_solidworks(machine)
    (tmp_path / "top.sldasm").write_bytes(b"\xd0\xcf\x11\xe0")
    assert "cannot be read" in variants.listing(machine)["solidworks"]["note"]
    with pytest.raises(ValueError, match="cannot be read"):
        variants.from_solidworks(machine)


# --- part with sizes --------------------------------------------------------


class _PartMember:
    def __init__(self, part, name):
        self.part, self.Name, self.values = part, name, dict(part.now)
        self.DocumentName, self.Status = "", 1
        self._oleobj_ = SimpleNamespace(
            GetIDsOfNames=lambda lcid, name: name,
            Invoke=lambda name, lcid, flags, want, at, value: self._put(name, flags, at, value),
        )

    def _put(self, name, flags, at, value):
        assert (name, flags) == ("Value", 4)
        self.values[self.part.driven[at - 1]] = value

    @property
    def VariableCount(self):  # noqa: N802 - COM member name
        return len(self.part.driven)

    def Variable(self, at):  # noqa: N802 - COM member name
        return self.part.sizes[self.part.driven[at - 1]]

    def Value(self, at):  # noqa: N802 - COM member name
        return self.values[self.part.driven[at - 1]]

    def Apply(self):  # noqa: N802 - COM member name
        self.part.now = dict(self.values)

    def Delete(self):  # noqa: N802 - COM member name
        self.part.FamilyMembers.items.remove(self)

    def Populate(self):  # noqa: N802 - COM member name
        with open(self.DocumentName, "w") as file:
            file.write(self.Name)


class _PartFamily(_List):
    def __init__(self, part):
        super().__init__([])
        self.part = part

    def AddFamilyVariable(self, variable):  # noqa: N802 - COM member name
        self.part.driven.append(variable.DisplayName)

    def Add(self, name):  # noqa: N802 - COM member name
        self.items.append(_PartMember(self.part, name))
        self.items.sort(key=lambda each: each.Name)  # as Solid Edge lists them
        return self.Item(name)


class _Part:
    Type, ReadOnly, IsFamilyOfPartsMember = 1, False, False

    def __init__(self, path, sizes):
        self.FullName, self.driven = str(path), []
        self.sizes = {
            name: SimpleNamespace(DisplayName=name, UnitsType=unit, Formula=formula)
            for name, (_, unit, formula) in sizes.items()
        }
        self.now = {name: value for name, (value, _, _) in sizes.items()}
        self.FamilyMembers = _PartFamily(self)
        self.Variables = SimpleNamespace(Query=self._query)
        self.Models = _List([SimpleNamespace(Body=self)])

    def _query(self, pattern, named_by, kind, ignore_case):
        assert (pattern, named_by, kind, ignore_case) == ("*", 2, 3, True)
        return _List(list(self.sizes.values()))

    @property
    def Volume(self):  # noqa: N802 - COM member name
        return self.now["Length"] * 1e-4

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        return (0.0, 0.0, 0.0), (0.01, 0.01, self.now["Length"])

    @property
    def DesignEdgebarFeatures(self):  # noqa: N802 - COM member name
        status = 1216476311 if self.now["Length"] <= 0 else 1216476310
        return _List([SimpleNamespace(Name="Block", Status=status)])


@pytest.fixture
def bar(tmp_path):
    return _Part(
        tmp_path / "bar.par",
        {
            "Length": (0.05, 1, ""),
            "Tilt": (0.0, 2, ""),
            "Half": (0.025, 1, "Length / 2"),
            "PhysicalProperties_Density": (0.0, 16, ""),
        },
    )


def test_the_first_part_variant_keeps_the_part_as_it_was_under_default(bar):
    reply = variants.add(bar, "Long", {"Length": 80, "Tilt": 90}, None)
    listed = {each["name"]: each["sizes"] for each in reply["variants"]}
    assert listed["Default"]["Length"] == {"mm": 50.0}
    assert listed["Long"] == {"Length": {"mm": 80.0}, "Tilt": {"degrees": 90.0}}
    assert bar.now["Tilt"] == math.pi / 2 and "warning" not in reply
    assert variants.use(bar, "default")["sizes"]["Length"] == {"mm": 50.0}
    assert bar.now["Length"] == 0.05


def test_a_size_that_drives_nothing_is_told(bar):
    assert "did not change" in variants.add(bar, "Odd", {"Tilt": 5}, None)["warning"]


def test_sizes_the_part_cannot_take_leave_no_variant(bar):
    with pytest.raises(RuntimeError, match="Block fails.*"):
        variants.add(bar, "Bad", {"Length": -5}, None)
    assert [each.Name for each in bar.FamilyMembers.items] == ["Default"]
    assert bar.now["Length"] == 0.05


@pytest.mark.parametrize(
    "values", [None, {"Half": 3}, {"Nope": 1}, {"PhysicalProperties_Density": 1}]
)
def test_only_sizes_that_can_be_set_are_taken(bar, values):
    with pytest.raises(ValueError, match="the sizes are: Length, Tilt."):
        variants.add(bar, "Long", values, None)
    assert bar.FamilyMembers.Count == 0


def test_an_imported_part_is_sent_to_variant_sizes(tmp_path):
    part = _Part(tmp_path / "a.par", {})
    with pytest.raises(ValueError, match="variant_sizes"):
        variants.add(part, "Long", {"Length": 80}, None)


def test_part_files_go_beside_the_part_and_over_their_own_file_only(bar, tmp_path):
    variants.add(bar, "Long", {"Length": 80}, None)
    reply = variants.files(bar, "Long")
    assert reply["files"] == [{"name": "Long", "path": str(tmp_path / "bar Long.par")}]
    variants.files(bar, "Long")  # its own file, written again
    (tmp_path / "bar Default.par").write_text("the user's")
    with pytest.raises(ValueError, match="exists already"):
        variants.files(bar, "Default")
    assert (tmp_path / "bar Default.par").read_text() == "the user's"


def test_deleting_a_part_variant(bar):
    variants.add(bar, "Long", {"Length": 80}, None)
    assert variants.delete(bar, "long")["variants"] == ["Default"]
    with pytest.raises(ValueError, match="There are: Default"):
        variants.delete(bar, "Long")


# --- imported part: one file per length -------------------------------------


class _Shape:
    """An imported block along Z whose end face has id 7; a file holds its length."""

    Type, ReadOnly, Dirty = 1, False, False

    def __init__(self, app, path, length):
        self.app, self.FullName, self.length, self.closed = app, str(path), length, False
        self.faces = 6
        self.Models = _List([SimpleNamespace(Body=self)])

    @property
    def Volume(self):  # noqa: N802 - COM member name
        return self.length * 1e-4

    def Faces(self, kind):  # noqa: N802 - COM member name
        assert kind == 1
        return _List([SimpleNamespace(ID=at + 2, shape=self) for at in range(self.faces)])

    def GetRange(self, low, high):  # noqa: N802 - COM member name
        return (0.0, 0.0, 0.0), (0.01, 0.01, self.length)

    def SaveCopyAs(self, path):  # noqa: N802 - COM member name
        assert not os.path.exists(path)
        with open(path, "w") as file:
            file.write(str(self.length))

    def Save(self):  # noqa: N802 - COM member name
        with open(self.FullName, "w") as file:
            file.write(str(self.length))

    def Close(self, save):  # noqa: N802 - COM member name
        assert save is False
        self.closed = True

    def Activate(self):  # noqa: N802 - COM member name
        self.app.front = self


@pytest.fixture
def block(tmp_path, monkeypatch):
    app = SimpleNamespace(front=None, opened=[], both_ends=False)

    def open_file(path):
        with open(path) as file:
            app.opened.append(_Shape(app, path, float(file.read())))
        return app.opened[-1]

    def move_face(doc, face_index, distance, direction, only_this_face, face_id):
        assert (face_index, direction, face_id) == (-1, None, 7)
        if doc.length + distance <= 0.004:
            raise RuntimeError("refused")
        doc.length += distance * (2 if app.both_ends and not only_this_face else 1)
        doc.faces -= doc.length < 0.03

    app.Documents = SimpleNamespace(Open=open_file)
    monkeypatch.setattr(sync_edits, "move_face", move_face)
    monkeypatch.setattr(sync_edits, "face_normal", lambda face: (0.0, 0.0, 1.0))
    end = lambda face: ((0, 0, face.shape.length), (0.01, 0.01, face.shape.length))  # noqa: E731
    monkeypatch.setattr(sync_edits, "face_box", end)
    return _Shape(app, tmp_path / "rod.par", 0.05)


def test_each_length_is_a_file_and_the_open_part_stays(block, tmp_path):
    block.app.both_ends = True  # the live rules would move the other end too
    reply = variants.sizes(block.app, block, 7, {"short": 20, "same": 50, "long": 80, "bad": 1})
    assert [(each["name"], each["length_mm"]) for each in reply["made"]] == [
        ("short", 20.0),
        ("same", 50.0),
        ("long", 80.0),
    ]
    assert reply["made"][0]["faces_lost"] == 1 and "faces_lost" not in reply["made"][2]
    assert [each["name"] for each in reply["failed"]] == ["bad"]
    assert not (tmp_path / "rod bad.par").exists()
    assert float((tmp_path / "rod long.par").read_text()) == pytest.approx(0.08)
    assert (block.length, reply["length_now_mm"], block.app.front) == (0.05, 50.0, block)
    assert reply["volume_now_mm3"] == reply["made"][1]["volume_mm3"]
    assert all(each.closed for each in block.app.opened)


def test_sizes_never_write_over_a_file(block, tmp_path):
    (tmp_path / "rod long.par").write_text("the user's")
    with pytest.raises(ValueError, match="exist already"):
        variants.sizes(block.app, block, 7, {"short": 20, "long": 80})
    assert (tmp_path / "rod long.par").read_text() == "the user's"
    assert not (tmp_path / "rod short.par").exists()


@pytest.mark.parametrize(
    ("face_id", "lengths", "why"),
    [
        (99, {"a": 20}, "no face with id 99"),
        (7, {}, "Give values"),
        (7, {"a": -2}, "Give values"),
        (7, {str(at): 20 for at in range(11)}, "Give values"),
        (7, {"a": 20, "A": 30}, "the same"),
        (7, {"a/b": 20}, "Give name"),
    ],
)
def test_sizes_refuses_before_it_writes(block, tmp_path, face_id, lengths, why):
    with pytest.raises(ValueError, match=why):
        variants.sizes(block.app, block, face_id, lengths)
    assert os.listdir(tmp_path) == []


def test_sizes_wants_the_end_face_square_to_an_axis(block, monkeypatch):
    monkeypatch.setattr(sync_edits, "face_box", lambda face: ((0, 0, 0.02), (0.01, 0.01, 0.02)))
    with pytest.raises(ValueError, match="not at the end"):
        variants.sizes(block.app, block, 7, {"a": 20})
    monkeypatch.setattr(sync_edits, "face_normal", lambda face: (0.0, 0.6, 0.8))
    with pytest.raises(ValueError, match="flat end face"):
        variants.sizes(block.app, block, 7, {"a": 20})


# --- the manager ------------------------------------------------------------


def test_the_manager_reaches_each_action_and_turns_a_refusal_into_an_error(machine):
    documents = MagicMock()
    documents.get_active_document.return_value = machine
    manager = QueryManager(documents)
    assert manager.variants("variant_add", "Light", without=[0])["active"] == "Light"
    assert manager.variants("variant_use", "Default")["active"] == "Default"
    assert manager.variants("variants")["variants"] == ["Default", "Light"]
    assert len(manager.variants("variant_files")["files"]) == 2
    assert manager.variants("variant_delete", "Light")["deleted"] == "Light"
    assert "no SolidWorks assembly" in manager.variants("solidworks_variants")["error"]
    assert "Open the part" in manager.variants("variant_sizes", values={"a": 1.0})["error"]
