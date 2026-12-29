"""
Solid Edge Document Operations

Handles creating, opening, saving, and closing documents.
"""

import contextlib
import os
from collections.abc import Iterator
from typing import Any

from solidedge_mcp.backends.errors import error_result

from . import measuring as _measuring
from . import placement_undo as _placement_undo
from . import sync_edits as _sync_edits
from .comutil import com_get, document_name, document_path, name_author, name_author_in_file
from .constants import DocumentTypeConstants, FaceQueryConstants, SheetSectionTypeConstants
from .features._base import verifies_collection_growth
from .logging import get_logger
from .validation import guard_overwrite

_logger = get_logger(__name__)

_ASSEMBLIES = (
    DocumentTypeConstants.igAssemblyDocument,
    DocumentTypeConstants.igWeldmentAssemblyDocument,
)


def _missing_template(template: str) -> dict[str, Any]:
    """A template the caller named but that is not on disk.

    This used to fall through silently to the default document, so a caller
    who asked for a template got a plain part and no word that their path was
    ignored. It is refused before any COM call is made.
    """
    return {"error": f"Template not found: {template}. Nothing was created."}


#: Why create_weldment needs an explicit template on this Solid Edge.
#: Documents.Add("SolidEdge.WeldmentDocument") is a registered ProgID, and
#: Solid Edge 2026 accepts it -- then goes looking for its default weldment
#: template, and on an install without the weldment environment that file
#: does not exist. It answers with a modal "Path not found" that
#: DisplayAlerts does not suppress, which blocks the one UI thread and hangs
#: this server until someone dismisses it by hand; only then does the call
#: return 0x80030003. Verified live. The server cannot know in advance whether
#: the template is present, so the ProgID route is never taken.
_NO_WELDMENT_TEMPLATE: dict[str, Any] = {
    "error": (
        "create_weldment needs a template path on this Solid Edge. Without one "
        'Documents.Add("SolidEdge.WeldmentDocument") looks for a default '
        "weldment template that is not installed, and raises a modal dialog "
        "that hangs the server. Pass template=<path to a .pwd> that exists."
    ),
    "unsupported": True,
}


@contextlib.contextmanager
def _no_alerts(app: Any) -> Iterator[None]:
    """No question boxes while a file opens; the setting is put back after.

    connect() turns alerts off, but a close without saving turns them on again.
    An assembly opened after that can stop on "Changed Parts ... Do you want to
    activate them now?", which blocks the open until somebody clicks it.
    Verified on Solid Edge 2026 with a 5,598-part assembly: with alerts off the
    box does not come up.
    """
    before = com_get(app, "DisplayAlerts")
    with contextlib.suppress(Exception):
        app.DisplayAlerts = False
    try:
        yield
    finally:
        if before is not None:
            with contextlib.suppress(Exception):
                app.DisplayAlerts = before


_SOLID_EDGE_FILES = (".par", ".psm", ".asm", ".dft", ".pwd")

#: import_file's open_as -> the document type whose default template it opens with.
_TEMPLATE_TYPES = {
    "part": DocumentTypeConstants.igPartDocument,
    "sheet_metal": DocumentTypeConstants.igSheetMetalDocument,
    "assembly": DocumentTypeConstants.igAssemblyDocument,
    "draft": DocumentTypeConstants.igDraftDocument,
}


def _is_step(file_path: str) -> bool:
    return file_path.lower().endswith((".stp", ".step"))


def _import_kind(file_path: str) -> str:
    """What a foreign file holds, as far as the file says it. Else a part."""
    lower = file_path.lower()
    if lower.endswith((".dxf", ".dwg")):
        return "draft"
    if lower.endswith(".sldasm"):
        return "assembly"
    if _is_step(file_path):
        # The STEP record that places one part in another; a single part has none.
        with open(file_path, "rb") as step:
            if any(b"NEXT_ASSEMBLY_USAGE_OCCURRENCE" in line for line in step):
                return "assembly"
    return "part"


def _has_shape(occurrence: Any) -> bool:
    """Whether a placed part holds a body; a sub-assembly counts as one that does."""
    if occurrence.Subassembly:
        return True
    part = occurrence.OccurrenceDocument
    return bool(part.Models.Count or part.Constructions.Count)


def _what_came_in(doc: Any) -> dict[str, Any] | None:
    """The content of a freshly imported document, or None when it is empty."""
    if doc.Type == DocumentTypeConstants.igAssemblyDocument:
        placed = [doc.Occurrences.Item(i) for i in range(1, doc.Occurrences.Count + 1)]
        # A damaged file comes in as one part with nothing in it.
        return {"component_count": len(placed)} if any(map(_has_shape, placed)) else None
    if doc.Type == DocumentTypeConstants.igDraftDocument:
        # The template's own borders are on the background sheets.
        sheets = [doc.Sheets.Item(i) for i in range(1, doc.Sheets.Count + 1)]
        count = sum(
            sheet.DrawingObjects.Count
            for sheet in sheets
            if sheet.SectionType != SheetSectionTypeConstants.igBackgroundSection
        )
        return {"drawing_objects": count} if count else None
    # An open skin comes in as surfaces under Constructions, not as a model.
    bodies = [
        group.Item(index).Body
        for group in (doc.Models, doc.Constructions)
        for index in range(1, group.Count + 1)
    ]
    if not bodies:
        return None
    boxes = [body.GetExactRange([0.0] * 3, [0.0] * 3)[-2:] for body in bodies]
    solid = all(bool(body.IsSolid) for body in bodies)
    found: dict[str, Any] = {
        "body_count": len(bodies),
        "solid": solid,
        "face_count": sum(body.Faces(FaceQueryConstants.igQueryAll).Count for body in bodies),
        "size_mm": [
            round((max(high[k] for _, high in boxes) - min(low[k] for low, _ in boxes)) * 1000, 4)
            for k in range(3)
        ],
    }
    if solid:
        found["volume_mm3"] = round(sum(body.Volume for body in bodies) * 1e9, 3)
    else:
        found["solid_warning"] = (
            "Not everything came in as a solid: some of it is loose surfaces, with no true "
            "volume. query_body, property check, says where something is missing."
        )
    return found


class DocumentManager:
    """Manages Solid Edge documents"""

    def __init__(self, connection: Any, sketch_manager: Any | None = None) -> None:
        self.connection = connection
        self.active_document: Any | None = None
        # Optional reference to clear sketch state on doc switch
        self.sketch_manager = sketch_manager
        # Drop cached pointers when the connection layer detects SE went away
        if hasattr(connection, "on_disconnect"):
            connection.on_disconnect = self.on_connection_lost

    def _clear_sketch_state(self) -> None:
        """Clear sketch manager state to prevent stale profile references."""
        if self.sketch_manager:
            self.sketch_manager.clear_state()

    @verifies_collection_growth("Documents", root="application")
    def create_part(self, template: str | None = None) -> dict[str, Any]:
        """Create a new part document"""
        try:
            app = self.connection.get_application()

            if template:
                if not os.path.exists(template):
                    return _missing_template(template)
                doc = app.Documents.Add(template)
            else:
                doc = app.Documents.Add("SolidEdge.PartDocument")

            self._clear_sketch_state()
            self.active_document = doc

            _logger.info(f"Created Part document: {doc.Name}")
            return {
                "status": "created",
                "type": "Part",
                "name": doc.Name,
                "path": doc.FullName if doc.FullName else "untitled",
            }
        except Exception as e:
            _logger.error(f"Failed to create Part document: {e}")
            return error_result(e)

    @verifies_collection_growth("Documents", root="application")
    def create_assembly(self, template: str | None = None) -> dict[str, Any]:
        """Create a new assembly document"""
        try:
            app = self.connection.get_application()

            if template:
                if not os.path.exists(template):
                    return _missing_template(template)
                doc = app.Documents.Add(template)
            else:
                doc = app.Documents.Add("SolidEdge.AssemblyDocument")

            self._clear_sketch_state()
            self.active_document = doc

            _logger.info(f"Created Assembly document: {doc.Name}")
            return {
                "status": "created",
                "type": "Assembly",
                "name": doc.Name,
                "path": doc.FullName if doc.FullName else "untitled",
            }
        except Exception as e:
            _logger.error(f"Failed to create Assembly document: {e}")
            return error_result(e)

    @verifies_collection_growth("Documents", root="application")
    def create_sheet_metal(self, template: str | None = None) -> dict[str, Any]:
        """Create a new sheet metal document"""
        try:
            app = self.connection.get_application()

            if template:
                if not os.path.exists(template):
                    return _missing_template(template)
                doc = app.Documents.Add(template)
            else:
                doc = app.Documents.Add("SolidEdge.SheetMetalDocument")

            self._clear_sketch_state()
            self.active_document = doc

            _logger.info(f"Created SheetMetal document: {doc.Name}")
            return {
                "status": "created",
                "type": "SheetMetal",
                "name": doc.Name,
                "path": doc.FullName if doc.FullName else "untitled",
            }
        except Exception as e:
            _logger.error(f"Failed to create SheetMetal document: {e}")
            return error_result(e)

    @verifies_collection_growth("Documents", root="application")
    def create_draft(self, template: str | None = None) -> dict[str, Any]:
        """Create a new draft document"""
        try:
            app = self.connection.get_application()

            if template:
                if not os.path.exists(template):
                    return _missing_template(template)
                doc = app.Documents.Add(template)
            else:
                doc = app.Documents.Add("SolidEdge.DraftDocument")
            name_author(doc)

            self._clear_sketch_state()
            self.active_document = doc

            _logger.info(f"Created Draft document: {doc.Name}")
            return {
                "status": "created",
                "type": "Draft",
                "name": doc.Name,
                "path": doc.FullName if doc.FullName else "untitled",
            }
        except Exception as e:
            _logger.error(f"Failed to create Draft document: {e}")
            return error_result(e)

    def open_document(self, file_path: str) -> dict[str, Any]:
        """Open an existing document"""
        try:
            if not os.path.exists(file_path):
                return {"error": f"File not found: {file_path}"}

            app = self.connection.get_application()
            with _no_alerts(app):
                doc = app.Documents.Open(file_path)
            self._clear_sketch_state()
            self.active_document = doc

            _logger.info(f"Opened document: {file_path}")
            return {
                "status": "opened",
                "path": file_path,
                "name": document_name(doc),
                "type": self._get_document_type(doc),
                # A file that a crashed Solid Edge still holds opens read-only.
                "read_only": bool(com_get(doc, "ReadOnly")),
            }
        except Exception as e:
            _logger.error(f"Failed to open document {file_path}: {e}")
            return error_result(e)

    def save_document(
        self, file_path: str | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        """Save the active document, optionally to a new path.

        Saving over an existing file makes Solid Edge raise a modal "This file
        exists. Do you want to overwrite it?" prompt, which blocks the COM call
        until somebody clicks it. Application.DisplayAlerts does not suppress
        that one, so an automation client hangs with no error and no timeout.

        Rather than answer a prompt nobody can see, refuse up front unless the
        caller passes overwrite=True, in which case the existing file is
        removed before the save.

        Args:
            file_path: Target path. Omit to save in place.
            overwrite: Permit replacing an existing file at ``file_path``.
        """
        try:
            doc = self._in_front()
            if doc is None:
                return {"error": "No active document"}

            if file_path:
                err = guard_overwrite(file_path, overwrite)
                if err:
                    return err
                with _placement_undo.together(doc):
                    doc.SaveAs(file_path)
                    name_author_in_file(doc)
                _logger.info(f"Saved document to: {file_path}")
                return {"status": "saved", "path": file_path, "name": doc.Name}
            else:
                with _placement_undo.together(doc):
                    doc.Save()
                    name_author_in_file(doc)
                _logger.info(f"Saved document: {doc.Name}")
                return {
                    "status": "saved",
                    "path": document_path(doc),
                    "name": document_name(doc),
                }
        except Exception as e:
            _logger.error(f"Failed to save document: {e}")
            return error_result(e)

    def close_document(self, save: bool = True) -> dict[str, Any]:
        """Close the active document"""
        try:
            doc = self._in_front()
            if doc is None:
                return {"error": "No active document"}

            doc_name = document_name(doc)
            app = self.connection.get_application()

            if save:
                _placement_undo.collapse(doc)
                # Document.Dirty is the real member; Document.Saved does not
                # exist on any Solid Edge document interface.
                try:
                    if doc.Dirty:
                        doc.Save()
                except Exception:
                    doc.Save()
            else:
                # Clearing Dirty stops Solid Edge asking to save on close.
                # Alerts are already off from connect(), but a stale session
                # may predate that, so keep belt and braces.
                with contextlib.suppress(Exception):
                    app.DisplayAlerts = False
                with contextlib.suppress(Exception):
                    doc.Dirty = False

            # Close(SaveChanges) is optional, and an omitted one does not mean
            # "discard": this used to close with it omitted and rely on the
            # Dirty=False above, a write that sits inside a suppressed except.
            # When that write failed, Solid Edge decided for itself and raised
            # the modal "This file exists. Do you want to overwrite it?", which
            # blocks every later COM call until somebody clicks it. Saying
            # which is meant costs nothing and cannot be missed.
            # Before the close: a closed document no longer gives its name.
            _sync_edits.forget(doc)
            ended = _measuring.forget(doc)
            doc.Close(bool(save))
            _placement_undo.forget(doc)
            self.active_document = None

            # Clear sketch state since the document is gone
            if self.sketch_manager:
                self.sketch_manager.clear_state()

            # Re-enable alerts
            if not save:
                with contextlib.suppress(Exception):
                    app.DisplayAlerts = True

            _logger.info(f"Closed document: {doc_name} (saved={save})")
            return {"status": "closed", "document": doc_name, "saved": save, **ended}
        except Exception as e:
            # Make sure alerts are re-enabled
            try:
                app = self.connection.get_application()
                app.DisplayAlerts = True
            except Exception:
                pass
            return error_result(e)

    def list_documents(self) -> dict[str, Any]:
        """List all open documents"""
        try:
            app = self.connection.get_application()
            documents = []

            for i in range(app.Documents.Count):
                doc = app.Documents.Item(i + 1)  # COM is 1-indexed
                documents.append(
                    {
                        "index": i,
                        "name": document_name(doc),
                        "full_path": document_path(doc) or "untitled",
                        "type": self._get_document_type(doc),
                        "modified": bool(doc.Dirty),
                        "read_only": doc.ReadOnly,
                    }
                )

            return {"documents": documents, "count": len(documents)}
        except Exception as e:
            return error_result(e)

    def activate_document(self, name_or_index: str | int) -> dict[str, Any]:
        """
        Activate a specific open document by name or index.

        Note: This clears the sketch manager's active profile and accumulated profiles
        to prevent using stale sketch state from a previous document.

        Args:
            name_or_index: Document name (string) or 0-based index (int)

        Returns:
            Dict with activation status
        """
        try:
            app = self.connection.get_application()
            docs = app.Documents

            if docs.Count == 0:
                return {"error": "No documents are open"}

            doc = None

            if isinstance(name_or_index, int):
                idx = name_or_index
                if idx < 0 or idx >= docs.Count:
                    return {"error": f"Invalid index: {idx}. {docs.Count} documents open."}
                doc = docs.Item(idx + 1)  # COM is 1-indexed
            else:
                # Search by name
                for i in range(1, docs.Count + 1):
                    d = docs.Item(i)
                    if name_or_index.lower() in (
                        d.Name.lower(),
                        document_name(d).lower(),
                    ):  # as Windows does
                        doc = d
                        break
                if doc is None:
                    return {"error": f"Document '{name_or_index}' not found"}

            doc.Activate()
            self._clear_sketch_state()
            self.active_document = doc

            _logger.info(f"Activated document: {doc.Name}")
            return {
                "status": "activated",
                "name": document_name(doc),
                "path": document_path(doc) or "untitled",
                "type": self._get_document_type(doc),
            }
        except Exception as e:
            return error_result(e)

    def undo(self) -> dict[str, Any]:
        """
        Undo the last operation on the active document.

        An assembly has no ``Undo``: there the last component move or turn
        made through this server is undone (see ``placement_undo``). A part
        with face moves or turns made through this server undoes the last of
        those (see ``sync_edits``); Solid Edge's own undo does not see them.

        Returns:
            Dict with undo status
        """
        try:
            doc = self.get_active_document()
            if com_get(doc, "Type", None) in _ASSEMBLIES:
                return _placement_undo.undo(doc)
            if _sync_edits.has_record(doc):
                return _sync_edits.undo(doc)
            doc.Undo()
            return {"status": "undone"}
        except Exception as e:
            return error_result(e)

    def redo(self) -> dict[str, Any]:
        """
        Redo the last undone operation on the active document.

        Returns:
            Dict with redo status
        """
        try:
            doc = self.get_active_document()
            if com_get(doc, "Type", None) in _ASSEMBLIES:
                return _placement_undo.redo(doc)
            if _sync_edits.has_record(doc):
                return _sync_edits.redo(doc)
            doc.Redo()
            return {"status": "redone"}
        except Exception as e:
            return error_result(e)

    def _in_front(self) -> Any | None:
        """The document in front now, or None.

        What this class opened last is not enough: a new drawing comes in front
        of its model, and a save then wrote the model under the drawing's name.
        """
        try:
            return self.get_active_document()
        except Exception:
            return None

    def get_active_document(self) -> Any:
        """Get the active document, tracking switches made in the Solid Edge UI.

        Re-reads ``Application.ActiveDocument`` on every call. If the user (or a
        previous call) activated a different document, cached sketch state is
        cleared so profiles from the old document are never reused.
        """
        current: Any = None
        try:
            app = self.connection.get_application()
            current = app.ActiveDocument
        except Exception as e:
            if self.active_document is not None:
                # Cannot reach the app right now; serve the cached document.
                return self.active_document
            raise Exception("No active document") from e

        if current is None:
            if self.active_document is not None:
                return self.active_document
            raise Exception("No active document")

        if self.active_document is not None and not self._same_document(
            self.active_document, current
        ):
            _logger.info("Active document changed outside the tool layer; clearing sketch state")
            if self.sketch_manager is not None:
                self.sketch_manager.clear_state()
        self.active_document = current
        return current

    @staticmethod
    def _document_key(doc: Any) -> Any:
        """Stable identity for a document proxy (COM proxies don't support ==)."""
        for attr in ("FullName", "Name"):
            try:
                value = getattr(doc, attr)
            except Exception:
                continue
            if value:
                return value
        return id(doc)

    def _same_document(self, a: Any, b: Any) -> bool:
        if a is b:
            return True
        return bool(self._document_key(a) == self._document_key(b))

    def on_connection_lost(self) -> None:
        """Drop every cached COM pointer after Solid Edge goes away."""
        self.active_document = None
        _measuring.forget()
        if self.sketch_manager is not None:
            self.sketch_manager.clear_state()

    def get_active_document_type(self) -> dict[str, Any]:
        """
        Get the type of the currently active document.

        Returns:
            Dict with document type, name, and path
        """
        try:
            doc = self.get_active_document()
            doc_type = self._get_document_type(doc)

            return {
                "type": doc_type,
                "name": document_name(doc),
                "path": document_path(doc) or "untitled",
            }
        except Exception as e:
            return error_result(e)

    @verifies_collection_growth("Documents", root="application")
    def create_weldment(self, template: str | None = None) -> dict[str, Any]:
        """Create a new weldment document"""
        try:
            app = self.connection.get_application()

            if template:
                if not os.path.exists(template):
                    return _missing_template(template)
                doc = app.Documents.Add(template)
            else:
                return _NO_WELDMENT_TEMPLATE

            self.active_document = doc

            return {
                "status": "created",
                "type": "Weldment",
                "name": doc.Name,
                "path": doc.FullName if doc.FullName else "untitled",
            }
        except Exception as e:
            return error_result(e)

    def import_file(self, file_path: str, open_as: str = "auto") -> dict[str, Any]:
        """
        Import a file of another CAD system as a new, unsaved document.

        Solid Edge opens such a file only with a template: a plain
        ``Documents.Open`` answers E_FAIL for STEP, IGES, Parasolid, JT, ACIS,
        STL, DXF, DWG and SolidWorks alike. With the wrong template, or for a
        damaged file, it opens an empty document and raises nothing, so an
        empty one is closed again and reported as an error. All verified on
        Solid Edge 2026. Its own files open as they are.

        Args:
            file_path: Path to the file to import
            open_as: part, sheet_metal, assembly, draft, or auto (from the file)

        Returns:
            Dict with the document made and what is in it
        """
        try:
            if not os.path.exists(file_path):
                return {"error": f"File not found: {file_path}"}
            name = os.path.basename(file_path)
            own = os.path.splitext(name)[1].lower() in _SOLID_EDGE_FILES
            if own and open_as != "auto":
                return {
                    "error": f"{name} is a Solid Edge file and opens as what it is: "
                    "leave open_as out. Nothing was opened."
                }
            kind = _import_kind(file_path) if open_as == "auto" else open_as
            if kind not in _TEMPLATE_TYPES:
                return {"error": f"Unknown open_as: {open_as}"}

            app = self.connection.get_application()
            before = com_get(app, "ActiveDocument") if app.Documents.Count else None
            try:
                with _no_alerts(app):
                    if own:
                        doc = app.Documents.Open(file_path)
                    else:
                        template = app.GetDefaultTemplatePath(_TEMPLATE_TYPES[kind])
                        doc = app.Documents.OpenWithTemplate(file_path, template)
            except Exception as e:
                return error_result(e, context=f"Solid Edge could not import {name} as {kind}")

            # Before the reading: if that fails, a save must not go to the old document.
            self._clear_sketch_state()
            self.active_document = doc
            found = {} if own else _what_came_in(doc)
            if found is None:
                doc.Close(False)
                self.active_document = before
                if before is not None:
                    before.Activate()
                hint = (
                    "Another open_as will not help."
                    if _is_step(file_path) and open_as == "auto"
                    else "If the file is of another kind, set open_as (part, assembly, draft)."
                )
                return {
                    "error": (
                        f"Nothing came in from {name} as {kind}: Solid Edge found no solid, "
                        "surface or drawing in it, and the empty document is closed again. The "
                        f"file is damaged or empty, or holds only curves or notes. {hint}"
                    )
                }
            result = {
                "status": "imported",
                "path": file_path,
                "name": doc.Name,
                "type": self._get_document_type(doc),
                **found,
            }
            # A STEP file says it itself, a .sldprt is a part and an STL one mesh.
            sure = (*_SOLID_EDGE_FILES, ".stp", ".step", ".sldprt", ".stl")
            if open_as == "auto" and kind == "part" and not name.lower().endswith(sure):
                result["note"] = (
                    "Opened as one part. If the file is an assembly, its parts are now merged "
                    "into one: close this without saving and import with open_as='assembly'."
                )
            return result
        except Exception as e:
            return error_result(e)

    def get_document_count(self) -> dict[str, Any]:
        """
        Get the count of open documents.

        Returns:
            Dict with document count
        """
        try:
            app = self.connection.get_application()
            return {"count": app.Documents.Count}
        except Exception as e:
            return error_result(e)

    def open_in_background(self, file_path: str) -> dict[str, Any]:
        """
        Open a document in the background (no visible window).

        Uses the 0x8 flag to suppress the UI window. Useful for batch
        processing or reading data without user interaction.

        Args:
            file_path: Path to the document file

        Returns:
            Dict with open status
        """
        try:
            if not os.path.exists(file_path):
                return {"error": f"File not found: {file_path}"}

            app = self.connection.get_application()
            with _no_alerts(app):
                doc = app.Documents.Open(file_path, 0x8)
            self.active_document = doc

            return {
                "status": "opened_in_background",
                "path": file_path,
                "name": doc.Name,
                "type": self._get_document_type(doc),
            }
        except Exception as e:
            return error_result(e)

    def close_all_documents(
        self, save: bool = False, discard_unsaved: bool = False
    ) -> dict[str, Any]:
        """
        Close every open document, including ones this server did not create.

        Closing everything without saving destroys unsaved work belonging to
        whoever is at the keyboard, and Solid Edge gives no warning once alerts
        are suppressed. So when any open document has unsaved changes and
        ``save`` is False, the call is refused and the documents are named;
        pass ``discard_unsaved`` to go ahead anyway.

        Args:
            save: Save each document before closing.
            discard_unsaved: Permit throwing away unsaved changes.

        Returns:
            Dict with close status and count of closed documents
        """
        try:
            app = self.connection.get_application()
            docs = app.Documents
            count = docs.Count

            if count == 0:
                return {"status": "no_documents", "closed": 0}

            if not save and not discard_unsaved:
                unsaved = []
                for i in range(1, count + 1):
                    doc = docs.Item(i)
                    if com_get(doc, "Dirty", False):
                        unsaved.append(str(com_get(doc, "Name", f"Document {i}")))
                if unsaved:
                    return {
                        "error": (
                            f"{len(unsaved)} open document(s) have unsaved changes: "
                            f"{', '.join(unsaved)}. Closing them all would discard that "
                            "work. Pass save=true to save first, discard_unsaved=true to "
                            "throw it away, or close_document(scope='active') for just "
                            "the current one."
                        ),
                        "unsaved_documents": unsaved,
                    }

            closed = 0
            errors = []

            if not save:
                with contextlib.suppress(Exception):
                    app.DisplayAlerts = False

            # Close in reverse order (COM collections shift on removal)
            for i in range(count, 0, -1):
                try:
                    doc = docs.Item(i)
                    if save:
                        with contextlib.suppress(Exception):
                            _placement_undo.collapse(doc)
                            doc.Save()
                    else:
                        with contextlib.suppress(Exception):
                            doc.Dirty = False
                    # Always say whether to save; see close_document.
                    doc.Close(bool(save))
                    closed += 1
                except Exception as e:
                    errors.append(str(e))

            if not save:
                with contextlib.suppress(Exception):
                    app.DisplayAlerts = True

            self.active_document = None
            _placement_undo.forget()
            _sync_edits.forget()

            result = {
                "status": "closed_all",
                "closed": closed,
                "total": count,
                **_measuring.forget(),
            }
            if errors:
                result["errors"] = errors
            return result
        except Exception as e:
            try:
                app = self.connection.get_application()
                app.DisplayAlerts = True
            except Exception:
                pass
            return error_result(e)

    def save_copy_as(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Write a copy of the active document, leaving the current file active.

        Unlike SaveAs this does not repoint the active document. Like every
        other write, it refuses an existing target rather than let Solid Edge
        raise the modal overwrite prompt that blocks the server.

        Args:
            file_path: Full path for the copy, extension included (.par, .asm).
            overwrite: Permit replacing an existing file at ``file_path``.

        Returns:
            Dict with status and file info.
        """
        try:
            doc = self._in_front()
            if doc is None:
                return {"error": "No active document"}

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveCopyAs(file_path)

            return {
                "status": "copy_saved",
                "path": file_path,
                "active_document": document_name(doc),
            }
        except Exception as e:
            return error_result(e)

    def open_with_template(self, file_path: str, template: str) -> dict[str, Any]:
        """
        Open a file and map it to a specific template.

        Uses Documents.OpenWithTemplate for more control over how a file
        is opened, particularly useful for imported files.

        Args:
            file_path: Path to the file to open
            template: Path to the template file

        Returns:
            Dict with open status
        """
        try:
            if not os.path.exists(file_path):
                return {"error": f"File not found: {file_path}"}

            app = self.connection.get_application()
            with _no_alerts(app):
                doc = app.Documents.OpenWithTemplate(file_path, template)
            self.active_document = doc

            return {
                "status": "opened_with_template",
                "path": file_path,
                "template": template,
                "name": doc.Name,
                "type": self._get_document_type(doc),
            }
        except Exception as e:
            return error_result(e)

    def open_with_file_open_dialog(
        self, filename: str | None = None, dialog_title: str | None = None
    ) -> dict[str, Any]:
        """
        Open a file using Solid Edge's built-in file open dialog.

        Triggers the native file open dialog. Useful for interactive use cases
        where the user should select the file.

        Args:
            filename: Optional initial filename/filter for the dialog
            dialog_title: Optional custom title for the dialog

        Returns:
            Dict with status
        """
        try:
            app = self.connection.get_application()

            # Build optional variant args
            kwargs = {}
            if filename is not None:
                kwargs["Filename"] = filename
            if dialog_title is not None:
                kwargs["DialogTitle"] = dialog_title

            if kwargs:
                doc = app.Documents.OpenWithFileOpenDialog(**kwargs)
            else:
                doc = app.Documents.OpenWithFileOpenDialog()

            if doc is not None:
                self.active_document = doc
                return {
                    "status": "opened",
                    "name": doc.Name,
                    "type": self._get_document_type(doc),
                }
            else:
                return {"status": "cancelled", "message": "User cancelled the dialog"}
        except Exception as e:
            return error_result(e)

    def _get_document_type(self, doc: Any) -> str:
        """Determine document type"""
        try:
            doc_type = doc.Type
            type_map = {
                DocumentTypeConstants.igPartDocument: "Part",
                DocumentTypeConstants.igAssemblyDocument: "Assembly",
                DocumentTypeConstants.igDraftDocument: "Draft",
                DocumentTypeConstants.igSheetMetalDocument: "SheetMetal",
                DocumentTypeConstants.igWeldmentDocument: "Weldment",
                DocumentTypeConstants.igWeldmentAssemblyDocument: "WeldmentAssembly",
            }
            return type_map.get(doc_type, f"Unknown({doc_type})")
        except Exception:
            return "Unknown"
