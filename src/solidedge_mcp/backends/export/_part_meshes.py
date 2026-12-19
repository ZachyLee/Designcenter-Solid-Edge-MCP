"""Export an assembly as one STL per part file, plus where each copy sits.

A web viewer that lets a user click one part, colour it and reload only the
part that changed needs the parts apart, not one merged mesh. Solid Edge
saves a placed part's own document as STL from the open assembly
(``Occurrence.OccurrenceDocument.SaveCopyAs``; ``SubOccurrenceDocument``
below the top level) without opening a window for it, in the part's own
coordinates. ``GetMatrix`` gives each copy's placement, already relative to
the top assembly at every level (do not multiply by the parents), in metres.
Both verified on Solid Edge 2026 (Straight Brake: 5,598 placed parts, 742
part files, 155 s; 5,316 of 5,375 visible copies landed where the whole
assembly's STL has them).

The manifest (``parts.json`` in the folder) lists every placed part by its
key, the 0-based index path the parts tree uses ("2/0"), with the translation
of its matrix in millimetres and the STL holding its shape. STLs are
converted to millimetres like ``export_file(format="stl")``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from typing import Any

from ..assembly._base import ASSEMBLY_DOCUMENT_TYPES
from ..errors import error_result
from ._stl_units import _UNITS_PER_METRE, rescale_stl, stl_to_millimetres

_PART_FILE = re.compile(r"\.(par|psm)$", re.IGNORECASE)
#: The walk and the saves stop here; the reply then says complete false.
#: Straight Brake took 25 s to walk and 155 s to save on the laptop.
PARTS_SECONDS = 480
MANIFEST = "parts.json"


def _colour(occurrence: Any, document: Any) -> list[float] | None:
    """The part's diffuse colour (0-1 each), from the copy's face style, else its body's.

    Verified readable for 304 of 735 Straight Brake parts; empty for the
    SolidWorks sample, so None is a normal answer (the viewer shows grey).
    """
    for owner, member in ((occurrence, "FaceStyle"), (document, "Models")):
        with contextlib.suppress(Exception):
            style = getattr(owner, member)
            if member == "Models":
                style = style.Item(1).Body.Style
            if style is None:
                continue
            red, green, blue = style.GetDiffuse()[:3]
            return [round(float(red), 4), round(float(green), 4), round(float(blue), 4)]
    return None


def _body_box(document: Any) -> Any:
    """The part document's solid box in metres, or None (no solid, or unreadable)."""
    try:
        low, high = document.Models.Item(1).Body.GetRange([0.0] * 3, [0.0] * 3)
        return (low[0], low[1], low[2]), (high[0], high[1], high[2])
    except Exception:
        return None


class PartMeshesMixin:
    """Mixin providing the per-part STL export of an assembly."""

    def export_part_meshes(
        self, folder: str, part_keys: list[str] | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        """Write one STL per part file of the active assembly, and parts.json.

        part_keys: only these placed parts (keys as in parts.json): their part
        files are saved again and only they are in the reply's ``parts``, with
        their matrices, so a viewer can swap what an edit or a move changed.
        Without it every placed part is walked and the manifest written.
        """
        try:
            doc = self.doc_manager.get_active_document()
            if doc.Type not in ASSEMBLY_DOCUMENT_TYPES:
                return {"error": "The active document is not an assembly."}
            os.makedirs(folder, exist_ok=True)
            manifest_path = os.path.join(folder, MANIFEST)
            if os.path.exists(manifest_path) and not overwrite and not part_keys:
                return {"error": f"{manifest_path} exists; pass overwrite=true to replace it."}
            wanted = set(part_keys or [])
            deadline = time.monotonic() + PARTS_SECONDS
            state: dict[str, Any] = {"complete": True, "unit": None}
            files: dict[str, str | None] = {}
            resaved: set[str] = set()
            failed: list[dict[str, str]] = []
            parts: list[dict[str, Any]] = []

            def save(document: Any, file_name: str) -> str | None:
                """Save a part file's STL once; the STL's name, or None when it has no solid."""
                if file_name in files:
                    return files[file_name]
                stl = f"p{len(files)}.stl"
                path = os.path.join(folder, stl)
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)  # never hand Solid Edge an existing path
                try:
                    document.SaveCopyAs(path)
                except Exception as e:
                    failed.append({"file": file_name, "error": str(e)[:200]})
                if not os.path.exists(path):
                    if not any(entry["file"] == file_name for entry in failed):
                        failed.append({"file": file_name, "error": "no STL written (no solid?)"})
                    files[file_name] = None
                    return None
                units = stl_to_millimetres(path, _body_box(document))
                found = units.get("rescaled_from") or ("mm" if units["units"] == "mm" else None)
                if found:
                    state["unit"] = found
                elif state["unit"] and state["unit"] != "mm":
                    # No solid box to check against: the export options are one
                    # setting for every file, so the unit found on the others holds.
                    rescale_stl(path, _UNITS_PER_METRE["mm"] / _UNITS_PER_METRE[state["unit"]])
                files[file_name] = stl
                return stl

            def walk(collection: Any, prefix: str, top: bool) -> None:
                count = collection.Count
                for index in range(1, count + 1):
                    if time.monotonic() > deadline:
                        state["complete"] = False
                        return
                    key = f"{prefix}{index - 1}"
                    occurrence = collection.Item(index)
                    file_name = str(
                        occurrence.OccurrenceFileName if top else occurrence.SubOccurrenceFileName
                    )
                    if not _PART_FILE.search(file_name):
                        # With part_keys only the sub-assemblies holding one are walked:
                        # the Straight Brake's whole walk took 25 s, too slow after each edit.
                        if not wanted or any(k.startswith(f"{key}/") for k in wanted):
                            with contextlib.suppress(Exception):
                                walk(occurrence.SubOccurrences, f"{key}/", False)
                        continue
                    if wanted and key not in wanted:
                        continue
                    document = (
                        occurrence.OccurrenceDocument if top else occurrence.SubOccurrenceDocument
                    )
                    if wanted and file_name not in resaved:
                        resaved.add(file_name)
                        files.pop(file_name, None)  # save it again, once: it may have changed
                    entry: dict[str, Any] = {
                        "key": key,
                        "name": str(occurrence.Name),
                        "file": file_name,
                        "stl": save(document, file_name),
                        "matrix": [float(v) for v in occurrence.GetMatrix([0.0] * 16)],
                        "visible": bool(occurrence.Visible),
                        "colour": _colour(occurrence, document),
                    }
                    with contextlib.suppress(Exception):
                        if occurrence.HasBodyOverride:
                            entry["override"] = True
                    parts.append(entry)

            started = time.monotonic()
            walk(doc.Occurrences, "", True)
            result: dict[str, Any] = {
                "status": "exported",
                "folder": folder,
                "part_count": len(parts),
                "file_count": len(files),
                "failed": failed,
                "complete": state["complete"],
                "seconds": round(time.monotonic() - started, 1),
            }
            if wanted:
                result["parts"] = parts
                return result
            # The reply's matrices are converted by the tool layer; the file's here.
            for entry in parts:
                for axis in (12, 13, 14):
                    entry["matrix"][axis] = round(entry["matrix"][axis] * 1000.0, 4)
            with open(manifest_path, "w", encoding="utf-8") as out:
                json.dump({"units": "mm", "complete": state["complete"], "parts": parts}, out)
            result["manifest"] = manifest_path
            return result
        except Exception as e:
            return error_result(e)
