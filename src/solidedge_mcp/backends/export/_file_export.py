"""File export operations (STEP, STL, IGES, PDF, DXF, Parasolid, JT, etc.)."""

import contextlib
import os
import re
from typing import Any

from solidedge_mcp.backends.errors import error_result

from .. import sheet_parts
from ..comutil import com_get
from ..constants import ApplicationGlobalConstants, DocumentTypeConstants, SheetFitConstants
from ..logging import get_logger
from ..validation import guard_overwrite
from ..volume_report import active_body_box, assembly_box
from ._drawing import out_of_date, working_sheets
from ._sheet_layout import sheet_size, views_on
from ._stl_units import stl_to_millimetres

_logger = get_logger(__name__)

_ALL_SHEETS = 1  # of seApplicationGlobalDraftSaveAsPDFSheetOptions; 0 is the active sheet
_NOT_IN_A_NAME = re.compile(r'[<>:"/\\|?*]')


def _fill_picture(window: Any, sheet: tuple[float, float], shape: float) -> None:
    """Zoom a fitted sheet so that it fills a picture of ``shape`` (its height for its width).

    Solid Edge fits the sheet to its window, and lays the width of the window over the width of
    the picture: in a wide low window the sheet came out 57% as wide as the picture.
    """
    wide, high = com_get(window, "UsableWidth"), com_get(window, "UsableHeight")
    if not wide or not high:
        return
    fitted = min(wide / sheet[0], high / sheet[1])
    window.Zoom = window.Zoom * min(wide / sheet[0], wide * shape / sheet[1]) / fitted


class FileExportMixin:
    """Mixin providing file export methods."""

    def export_to_step(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Export the active document to STEP format.

        Args:
            file_path: Output file path

        Returns:
            Dict with status and export info
        """
        try:
            doc = self.doc_manager.get_active_document()

            # Ensure file has .step or .stp extension
            if not file_path.lower().endswith((".step", ".stp")):
                file_path += ".step"

            # Save as STEP
            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveCopyAs(file_path)

            _logger.info(f"Exported to STEP: {file_path}")
            return {
                "status": "exported",
                "format": "STEP",
                "path": file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            _logger.error(f"STEP export failed: {e}")
            return error_result(e)

    def export_to_stl(
        self, file_path: str, quality: str = "Medium", overwrite: bool = False
    ) -> dict[str, Any]:
        """
        Export the active document to STL format (for 3D printing).

        Args:
            file_path: Output file path
            quality: Mesh quality - 'Low', 'Medium', or 'High'

        Returns:
            Dict with status and export info
        """
        try:
            doc = self.doc_manager.get_active_document()

            # Ensure file has .stl extension
            if not file_path.lower().endswith(".stl"):
                file_path += ".stl"

            # Quality mapping (actual values depend on Solid Edge version)
            quality_map = {"Low": 0.01, "Medium": 0.001, "High": 0.0001}
            quality_map.get(quality, 0.001)

            # Save as STL
            # Note: Actual method may vary by Solid Edge version
            # Some Solid Edge versions expose other export entry points; there
            # is no working fallback here, so a failure is swallowed exactly as
            # before rather than probed for with hasattr.
            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            with contextlib.suppress(Exception):
                doc.SaveCopyAs(file_path)

            # The write above is suppressed because some Solid Edge versions
            # expose other entry points, so the file is what proves it worked.
            if not os.path.exists(file_path):
                return {
                    "error": (
                        "Solid Edge wrote no STL file. This document type may not "
                        "export to STL; try STEP or Parasolid."
                    ),
                    "path": file_path,
                }

            # Solid Edge writes the file in the unit of its STL export options
            # (inches by default); the file is checked against the solid, or an
            # assembly's components, and converted, so that what is handed over
            # is always millimetres.
            units = stl_to_millimetres(file_path, active_body_box() or assembly_box())
            return {
                "status": "exported",
                "format": "STL",
                "path": file_path,
                "quality": quality,
                **units,
                "size_bytes": os.path.getsize(file_path),
            }
        except Exception as e:
            return error_result(e)

    def export_to_iges(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Export the active document to IGES format.

        Args:
            file_path: Output file path

        Returns:
            Dict with status and export info
        """
        try:
            doc = self.doc_manager.get_active_document()

            # Ensure file has .iges or .igs extension
            if not file_path.lower().endswith((".iges", ".igs")):
                file_path += ".iges"

            # Save as IGES
            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveCopyAs(file_path)

            return {
                "status": "exported",
                "format": "IGES",
                "path": file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    def export_to_pdf(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Export the active document to PDF, a drawing with all of its sheets.

        Solid Edge writes only the sheet on screen unless its own option says
        otherwise, so that option is changed for this one export.
        """
        if not file_path.lower().endswith(".pdf"):
            file_path += ".pdf"
        return self._export_drawing(file_path, "PDF", overwrite)

    def export_to_dwg(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Export the active drawing to DWG."""
        if not file_path.lower().endswith(".dwg"):
            file_path += ".dwg"
        err = self._require_draft(
            self.doc_manager.get_active_document(),
            "Only a drawing can be exported to DWG. Make one first with "
            "manage_sheet(action='create_drawing').",
        )
        return err or self._export_drawing(file_path, "DWG", overwrite)

    def _export_drawing(self, file_path: str, kind: str, overwrite: bool) -> dict[str, Any]:
        try:
            doc = self.doc_manager.get_active_document()
            sheets = None
            targets: list[tuple[str, Any]] = [(file_path, None)]
            if com_get(doc, "Type") == DocumentTypeConstants.igDraftDocument:
                if not com_get(doc, "Path"):
                    return {
                        "error": "Save the drawing first (save_document, a .dft file): until then "
                        "its title block prints an error where the date and file name belong."
                    }
                every = working_sheets(doc)
                sheets = len(every)
                # Solid Edge writes only the sheet in front to a DWG or DXF and has no option
                # for all of them (2026, 29 Dec 2026): each further sheet gets its own file.
                if kind != "PDF" and sheets > 1:
                    stem, ending = os.path.splitext(file_path)
                    targets = [
                        (f"{stem} - {_NOT_IN_A_NAME.sub('_', sheet.Name)}{ending}", sheet)
                        if number
                        else (file_path, sheet)
                        for number, sheet in enumerate(every)
                    ]
                with contextlib.suppress(Exception):
                    doc.UpdatePropertyTextCacheAndDisplay()
            for target, _ in targets:
                err = guard_overwrite(target, overwrite)
                if err:
                    return err
            app = self.doc_manager.connection.get_application()
            if kind == "PDF" and sheets:
                option = ApplicationGlobalConstants.seApplicationGlobalDraftSaveAsPDFSheetOptions
                before = app.GetGlobalParameter(option)
                app.SetGlobalParameter(option, _ALL_SHEETS)
                try:
                    doc.SaveCopyAs(file_path)
                finally:
                    app.SetGlobalParameter(option, before)
            elif len(targets) > 1:
                in_front = doc.ActiveSheet
                try:
                    for target, sheet in targets:
                        sheet.Activate()
                        doc.SaveCopyAs(target)
                finally:
                    in_front.Activate()
            else:
                doc.SaveCopyAs(file_path)
            for target, _ in targets:
                if not os.path.exists(target):
                    return {"error": f"Solid Edge wrote no {kind} file.", "path": target}
            result: dict[str, Any] = {
                "status": "exported",
                "format": kind,
                "path": file_path,
                "size_bytes": os.path.getsize(file_path),
            }
            if sheets:
                result["sheet_count"] = sheets
                if len(targets) > 1:
                    result["files"] = [
                        {"sheet": sheet.Name, "path": target} for target, sheet in targets
                    ]
                old = [
                    f"{sheet.Name}: view {index}"
                    for sheet in working_sheets(doc)
                    for index, view in enumerate(views_on(sheet))
                    if out_of_date(view)
                ]
                if old:
                    result["warning"] = (
                        f"The model changed after these views were drawn ({', '.join(old)}). "
                        "Update them with manage_drawing_view(action='update_all') and export "
                        "again."
                    )
            if kind == "PDF":
                with open(file_path, "rb") as written:
                    result["pages"] = len(re.findall(rb"/Type\s*/Page\b", written.read()))
            return result
        except Exception as e:
            return error_result(e)

    def export_to_dxf(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export to DXF format"""
        try:
            doc = self.doc_manager.get_active_document()

            if not file_path.lower().endswith(".dxf"):
                file_path += ".dxf"
            if com_get(doc, "Type") == DocumentTypeConstants.igDraftDocument:
                return self._export_drawing(file_path, "DXF", overwrite)

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveCopyAs(file_path)

            return {
                "status": "exported",
                "format": "DXF",
                "path": file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    def export_to_parasolid(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export to Parasolid format (X_T or X_B)"""
        try:
            doc = self.doc_manager.get_active_document()

            if not (file_path.lower().endswith(".x_t") or file_path.lower().endswith(".x_b")):
                file_path += ".x_t"

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveCopyAs(file_path)

            return {
                "status": "exported",
                "format": "Parasolid",
                "path": file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    def export_to_jt(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Export to JT format"""
        try:
            doc = self.doc_manager.get_active_document()

            if not file_path.lower().endswith(".jt"):
                file_path += ".jt"

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveCopyAs(file_path)

            return {
                "status": "exported",
                "format": "JT",
                "path": file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    def export_flat_dxf(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Export sheet metal flat pattern to DXF format.

        Only works on sheet metal documents. The flat pattern is made, or brought
        up to date, first.

        Args:
            file_path: Output DXF file path

        Returns:
            Dict with export status
        """
        try:
            doc = self.doc_manager.get_active_document()

            if not file_path.lower().endswith(".dxf"):
                file_path += ".dxf"

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            return {
                "status": "exported",
                "format": "Flat DXF",
                "path": file_path,
                **sheet_parts.save_flat_dxf(doc, file_path),
                "size_bytes": os.path.getsize(file_path),
            }
        except Exception as e:
            return error_result(e)

    def capture_screenshot(
        self,
        file_path: str,
        width: int = 1920,
        height: int = 1080,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Capture a screenshot of the current view.

        Uses View.SaveAsImage(filename, width, height). Supports .png, .jpg, .bmp formats.

        Args:
            file_path: Output image file path (.png, .jpg, .bmp)
            width: Image width in pixels
            height: Image height in pixels

        Returns:
            Dict with status, path, and file size
        """
        try:
            doc = self.doc_manager.get_active_document()

            # Ensure file has image extension
            valid_exts = [".png", ".jpg", ".jpeg", ".bmp"]
            if not any(file_path.lower().endswith(ext) for ext in valid_exts):
                file_path += ".png"

            # A drawing's window has no View: the window itself fits and saves.
            if com_get(doc, "Type") == DocumentTypeConstants.igDraftDocument:
                view = doc.Windows.Item(1)
                view.FitEx(SheetFitConstants.igFitAll)
            else:
                view, err = self._resolve_view(doc, "No window available for screenshot")
                if err:
                    return err

            # View.SaveAsImage(Filename, Width, Height)
            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            draft = com_get(doc, "Type") == DocumentTypeConstants.igDraftDocument
            if draft:
                _fill_picture(view, sheet_size(doc.ActiveSheet), height / width)
            view.SaveAsImage(file_path, width, height)
            if draft:
                view.FitEx(SheetFitConstants.igFitAll)

            return {
                "status": "captured",
                "path": file_path,
                "dimensions": [width, height],
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    def export_to_prc(
        self,
        file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Export the active document to PRC format (3D PDF).

        Args:
            file_path: Output file path (.prc extension)

        Returns:
            Dict with status and export info
        """
        try:
            doc = self.doc_manager.get_active_document()

            if not file_path.lower().endswith(".prc"):
                file_path += ".prc"

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveAsPRC(file_path)

            return {
                "status": "exported",
                "format": "PRC",
                "path": file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    def export_to_plmxml(
        self,
        file_path: str,
        ini_file_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """
        Export the active document to PLMXML format.

        Args:
            file_path: Output PLMXML file path (.xml extension)
            ini_file_path: Path to the PLMXML INI configuration file

        Returns:
            Dict with status and export info
        """
        try:
            doc = self.doc_manager.get_active_document()

            # SaveAsPLMXML is declared only on the SolidEdgeDocument
            # interface, and a PartDocument does not answer it: hasattr reads
            # False on Solid Edge 2026. Say so rather than let the call raise
            # a bare COM error.
            if not hasattr(doc, "SaveAsPLMXML"):
                return {
                    "error": (
                        "This document does not support PLMXML export. Solid Edge "
                        "declares SaveAsPLMXML on the generic SolidEdgeDocument "
                        "interface, and the part, sheet metal, assembly and draft "
                        "documents do not answer it."
                    ),
                    "unsupported": True,
                }

            err = guard_overwrite(file_path, overwrite)
            if err:
                return err

            doc.SaveAsPLMXML(file_path, ini_file_path)

            return {
                "status": "exported",
                "format": "PLMXML",
                "path": file_path,
                "ini_file": ini_file_path,
                "size_bytes": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        except Exception as e:
            return error_result(e)

    # Aliases for consistency with MCP tool names
    def export_step(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_step"""
        return self.export_to_step(file_path, overwrite=overwrite)

    def export_stl(
        self, file_path: str, quality: str = "Medium", overwrite: bool = False
    ) -> dict[str, Any]:
        """Alias for export_to_stl"""
        return self.export_to_stl(file_path, quality, overwrite=overwrite)

    def export_iges(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_iges"""
        return self.export_to_iges(file_path, overwrite=overwrite)

    def export_pdf(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_pdf"""
        return self.export_to_pdf(file_path, overwrite=overwrite)

    def export_dwg(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_dwg"""
        return self.export_to_dwg(file_path, overwrite=overwrite)

    def export_dxf(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_dxf"""
        return self.export_to_dxf(file_path, overwrite=overwrite)

    def export_parasolid(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_parasolid"""
        return self.export_to_parasolid(file_path, overwrite=overwrite)

    def export_jt(self, file_path: str, overwrite: bool = False) -> dict[str, Any]:
        """Alias for export_to_jt"""
        return self.export_to_jt(file_path, overwrite=overwrite)
