"""A new drawing carries the author of SOLIDEDGE_MCP_AUTHOR, not the Windows user name."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from solidedge_mcp.backends.comutil import name_author
from solidedge_mcp.backends.documents import DocumentManager

from .test_drawing_layout import Draft, created, manager, model


def _draft():
    hidden = {
        "Username": SimpleNamespace(Value="windows-user"),
        "FriendlyUserName": SimpleNamespace(Value="Full Name (Department)"),
    }
    sets = {"ExtendedSummaryInformation": SimpleNamespace(Item=hidden.__getitem__)}
    return SimpleNamespace(
        SummaryInfo=SimpleNamespace(Author="windows-user"),
        Properties=SimpleNamespace(Item=sets.__getitem__),
        hidden=hidden,
    )


def test_named(monkeypatch):
    monkeypatch.setenv("SOLIDEDGE_MCP_AUTHOR", "Agent Switch")
    draft = _draft()
    name_author(draft)
    assert draft.SummaryInfo.Author == "Agent Switch"
    assert {each.Value for each in draft.hidden.values()} == {"Agent Switch"}


def test_left_alone_when_not_set(monkeypatch):
    monkeypatch.delenv("SOLIDEDGE_MCP_AUTHOR", raising=False)
    draft = _draft()
    name_author(draft)
    assert draft.SummaryInfo.Author == "windows-user"


def test_a_refusal_does_not_stop_the_drawing(monkeypatch):
    monkeypatch.setenv("SOLIDEDGE_MCP_AUTHOR", "Agent Switch")
    name_author(SimpleNamespace())


def test_both_ways_to_make_a_drawing(monkeypatch):
    monkeypatch.setenv("SOLIDEDGE_MCP_AUTHOR", "Agent Switch")
    connection = MagicMock()
    assert DocumentManager(connection).create_draft()["status"] == "created"
    new = connection.get_application.return_value.Documents.Add.return_value
    assert new.SummaryInfo.Author == "Agent Switch"

    made: list = []
    monkeypatch.setattr("solidedge_mcp.backends.export._drawing.name_author", made.append)
    reply, draft = created(model())
    assert reply["status"] == "created"
    assert made == [draft]


def test_a_dwg_or_dxf_per_sheet_and_the_sheet_in_front_comes_back(monkeypatch, tmp_path):
    """Solid Edge writes the sheet in front only (Solid Edge 2026, 29 Dec 2026)."""
    monkeypatch.setattr("solidedge_mcp.backends.export._file_export.views_on", lambda sheet: [])
    for kind in ("dwg", "dxf"):
        doc = Draft(model())
        second = doc.Sheets.AddSheet()
        second.Name = "Holes: 1/2"
        second.Activate()

        def save(path, doc=doc):
            with open(path, "w") as out:
                out.write(doc.active.Name)

        doc.SaveCopyAs = save
        reply = getattr(manager(doc), f"export_{kind}")(str(tmp_path / f"plate.{kind}"))
        assert [each["sheet"] for each in reply["files"]] == ["Sheet1", "Holes: 1/2"]
        assert (tmp_path / f"plate.{kind}").read_text() == "Sheet1"
        assert (tmp_path / f"plate - Holes_ 1_2.{kind}").read_text() == "Holes: 1/2"
        assert doc.active is second
        # The second file is in the way: nothing is written over.
        (tmp_path / f"plate.{kind}").unlink()
        assert (
            "already exists"
            in getattr(manager(doc), f"export_{kind}")(str(tmp_path / f"plate.{kind}"))["error"]
        )
        assert not (tmp_path / f"plate.{kind}").exists()
