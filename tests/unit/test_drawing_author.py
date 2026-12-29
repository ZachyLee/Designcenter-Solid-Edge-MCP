"""A new drawing carries the author of SOLIDEDGE_MCP_AUTHOR, not the Windows user name."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from solidedge_mcp.backends.comutil import name_author
from solidedge_mcp.backends.documents import DocumentManager

from .test_drawing_layout import created, model


def _draft():
    return SimpleNamespace(SummaryInfo=SimpleNamespace(Author="windows-user"))


def test_named(monkeypatch):
    monkeypatch.setenv("SOLIDEDGE_MCP_AUTHOR", "Agent Switch")
    draft = _draft()
    name_author(draft)
    assert draft.SummaryInfo.Author == "Agent Switch"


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
