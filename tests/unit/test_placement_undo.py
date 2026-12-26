"""Undo and redo of component moves in an assembly, which has no Undo of its own."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from solidedge_mcp.backends import placement_undo
from solidedge_mcp.backends.constants import DocumentTypeConstants


class _Occurrence:
    def __init__(self, name):
        self.Name = name
        self.matrix = [float(i) for i in range(16)]

    def GetMatrix(self, buffer):  # noqa: N802 - COM member name
        assert buffer == [0.0] * 16
        return tuple(self.matrix)

    def PutMatrix(self, matrix, replace):  # noqa: N802 - COM member name
        assert replace is True
        self.matrix = list(matrix)

    def move(self, dx):
        self.matrix[12] += dx


class _Doc:
    def __init__(self, name):
        self.FullName = name
        self.Type = DocumentTypeConstants.igAssemblyDocument


@pytest.fixture
def doc_mgr():
    from solidedge_mcp.backends.documents import DocumentManager

    conn = MagicMock()
    app = MagicMock()
    conn.get_application.return_value = app
    return DocumentManager(conn), app


@pytest.fixture(autouse=True)
def _empty():
    placement_undo.forget()
    yield
    placement_undo.forget()


def _moved(doc, occurrence, dx):
    placement_undo.remember(doc, occurrence)
    occurrence.move(dx)


def test_undo_puts_the_last_move_back_and_redo_does_it_again():
    doc, arm = _Doc("a.asm"), _Occurrence("arm:1")
    start = list(arm.matrix)
    _moved(doc, arm, 0.01)
    _moved(doc, arm, 0.02)
    assert placement_undo.undo(doc) == {"status": "undone", "component": "arm:1"}
    assert arm.matrix[12] == pytest.approx(start[12] + 0.01)
    assert placement_undo.undo(doc)["status"] == "undone"
    assert arm.matrix == start
    assert placement_undo.undo(doc) == {"error": placement_undo.NOTHING_TO_UNDO}
    assert placement_undo.redo(doc)["status"] == "redone"
    assert arm.matrix[12] == pytest.approx(start[12] + 0.01)


def test_a_new_move_drops_the_redo_of_that_document_only():
    one, two = _Doc("one.asm"), _Doc("two.asm")
    a, b = _Occurrence("a"), _Occurrence("b")
    _moved(one, a, 1.0)
    _moved(two, b, 1.0)
    placement_undo.undo(one)
    placement_undo.undo(two)
    _moved(one, a, 2.0)
    assert placement_undo.redo(one) == {"error": placement_undo.NOTHING_TO_REDO}
    assert placement_undo.redo(two)["status"] == "redone"


def test_another_document_or_a_closed_one_has_nothing_to_undo():
    one, two = _Doc("one.asm"), _Doc("two.asm")
    _moved(one, _Occurrence("a"), 1.0)
    assert placement_undo.undo(two) == {"error": placement_undo.NOTHING_TO_UNDO}
    placement_undo.forget(one)
    assert placement_undo.undo(one) == {"error": placement_undo.NOTHING_TO_UNDO}


def test_the_document_manager_undoes_an_assembly_through_the_record(doc_mgr):
    dm, app = doc_mgr
    doc = MagicMock()
    doc.FullName = "a.asm"
    doc.Type = DocumentTypeConstants.igAssemblyDocument
    dm.active_document = doc
    app.ActiveDocument = doc
    arm = _Occurrence("arm:1")
    start = list(arm.matrix)
    _moved(doc, arm, 0.01)
    assert dm.undo() == {"status": "undone", "component": "arm:1"}
    assert arm.matrix == start
    doc.Undo.assert_not_called()
    assert dm.redo()["status"] == "redone"
    doc.Redo.assert_not_called()


def test_a_save_and_a_close_with_save_store_the_real_places(monkeypatch):
    from unittest.mock import MagicMock

    from solidedge_mcp.backends.documents import DocumentManager

    part = MagicMock()
    place = {"now": [0.0] * 16}
    part.GetMatrix.side_effect = lambda buffer: tuple(place["now"])
    part.PutMatrix.side_effect = lambda matrix, replace: place.update(now=list(matrix))
    doc = MagicMock(FullName="C:\\m\\a.asm", Dirty=True)
    saved = []
    doc.Save.side_effect = lambda: saved.append(place["now"][14])
    documents = DocumentManager(MagicMock())
    documents.connection.get_application.return_value.ActiveDocument = doc
    apart = [0.0] * 14 + [0.5, 0.0]
    placement_undo.explode(doc, [(part, apart)])
    documents.save_document()
    assert saved == [0.0] and place["now"] == apart
    documents.close_document(save=True)
    assert saved == [0.0, 0.0] and place["now"][14] == 0.0
