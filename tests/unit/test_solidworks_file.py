"""Reading the configurations out of a SolidWorks file, on small files made the same way."""

from __future__ import annotations

import struct
import zlib

import pytest

from solidedge_mcp.backends import solidworks_file

NS = 'xmlns="http://www.solidworks.com/sw2003/schema"'
HOME = "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"
UP = "1 0 0 0 0 1 0 0 0 0 1 0 0 0.3 0 1"


def record(name: str, content: bytes, size: int | None = None) -> bytes:
    """One record as SolidWorks 2015 and newer writes it."""
    pack = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = pack.compress(content) + pack.flush()
    swapped = bytes((byte << 4 | byte >> 4) & 255 for byte in name.encode())
    head = struct.pack("<4sIIII", b"\0" * 4, 0, len(body), size or len(content), len(name))
    return b"\x14\x00\x06\x00\x08\x00" + head + swapped + body


def reference(file, configuration="Default", out="NO", hidden="NO", at=HOME):
    return (
        f'<swReference swName="{file}" swConfigurationName="{configuration}" '
        f'swSuppressed="{out}" swHidden="{hidden}" swTransform="{at}"/>'
    )


def assembly(configurations: dict[str, list[str]], recent="Default", stale=()):
    lines = [f"<swSolidWorks {NS}>"]
    for at, name in enumerate(configurations):
        lines.append(
            f'<swConfiguration swName="{name}" swModelRef="{at}" '
            f'swMostRecentConfiguration="{"YES" if name == recent else "NO"}" '
            f'swConfigurationNeedsUpdate="{"YES" if name in stale else "NO"}"/>'
        )
    for at, (name, references) in enumerate(configurations.items()):
        lines.append(
            f'<swModel id="{at}" swName="top" swConfigurationName="{name}">{"".join(references)}'
            "</swModel>"
        )
    lines.append("</swSolidWorks>")
    return record("swXmlContents/COMPINSTANCETREE", "".join(lines).encode())


def write(folder, name, *records):
    path = folder / name
    path.write_bytes(b"front matter" + b"".join(records) + b"end")
    return str(path)


def test_an_assembly_tells_its_configurations_and_their_parts(tmp_path):
    parts = [reference("Plate"), reference("Bolt")]
    path = write(
        tmp_path,
        "top.SLDASM",
        record("Contents/CMgr", b"\x14\x00\x06\x00\x08\x00 not a record"),
        assembly(
            {
                "Default": parts,
                "Open": [reference("Plate", at=UP), reference("Bolt", "M8", "YES", "YES")],
            },
            stale=["Open"],
        ),
    )
    found = solidworks_file.configurations(path)
    assert found is not None
    assert (found.names, found.last_saved, found.stale) == (
        ["Default", "Open"],
        "Default",
        ["Open"],
    )
    plate, bolt = found.parts["Open"]
    assert (plate.file, plate.left_out, plate.hidden, plate.matrix[13]) == (
        "plate",
        False,
        False,
        0.3,
    )
    assert (bolt.configuration, bolt.left_out, bolt.hidden) == ("M8", True, True)


def test_a_part_tells_the_names_and_the_one_last_saved(tmp_path):
    features = "".join(f'<swModel swConfigurationName="{n}"/>' for n in ("1041", "1042", "1041"))
    about = (
        '<Properties><property name="SW-Configuration Name" pid="7"><vt:lpstr>1042</vt:lpstr>'
        "</property></Properties>"
    )
    path = write(
        tmp_path,
        "cylinder.SLDPRT",
        record("swXmlContents/Features", f"<a {NS}>{features}</a>".encode()),
        record("docProps/ISolidWorksInformation.xml", about.encode()),
    )
    found = solidworks_file.configurations(path)
    assert found is not None
    assert (found.names, found.last_saved, found.parts) == (["1041", "1042"], "1042", {})


@pytest.mark.parametrize(
    "content",
    [
        b"\xd0\xcf\x11\xe0 an OLE file of an older SolidWorks",
        b"",
        b"\x14\x00\x06\x00\x08\x00",  # cut off in the head
        record("swXmlContents/COMPINSTANCETREE", b"<not xml"),
        record("swXmlContents/COMPINSTANCETREE", b'<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>'),
        record("swXmlContents/COMPINSTANCETREE", b"<a/>", size=2**31),
        record("swXmlContents/COMPINSTANCETREE", b"<a/>")[:-3],
    ],
)
def test_a_file_that_does_not_tell_gives_none(tmp_path, content):
    path = tmp_path / "old.sldasm"
    path.write_bytes(content)
    assert solidworks_file.configurations(str(path)) is None


def test_a_packed_bomb_is_cut_at_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(solidworks_file, "_MOST_BYTES", 1000)
    path = write(tmp_path, "a.sldasm", assembly({"Default": [reference("p")] * 50}))
    assert solidworks_file.configurations(path) is None
    # Also when the head lies about the size.
    lies = record("swXmlContents/COMPINSTANCETREE", b"<a>" + b" " * 5000 + b"</a>", size=10)
    assert solidworks_file.configurations(write(tmp_path, "b.sldasm", lies)) is None


@pytest.mark.parametrize("place", ["1 2 3", "nan " * 16, "x " * 16])
def test_a_place_that_is_no_matrix_is_refused(tmp_path, place):
    path = write(tmp_path, "a.sldasm", assembly({"Default": [reference("p", at=place)]}))
    with pytest.raises(ValueError):
        solidworks_file.configurations(path)


def test_beside_finds_the_file_it_was_made_from(tmp_path):
    (tmp_path / "top.sldasm").write_bytes(b"")
    (tmp_path / "rod.sldprt").write_bytes(b"")
    assert solidworks_file.beside(str(tmp_path / "top.asm")) == str(tmp_path / "top.sldasm")
    assert solidworks_file.beside(str(tmp_path / "rod.par")) == str(tmp_path / "rod.sldprt")
    assert solidworks_file.beside(str(tmp_path / "top.par")) is None
