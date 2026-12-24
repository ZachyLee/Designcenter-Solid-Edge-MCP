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
import struct
import time
from typing import Any

from ..assembly._base import ASSEMBLY_DOCUMENT_TYPES
from ..comutil import com_get
from ..errors import error_result
from ..facets import body_facets
from ..query._brep import BRepMixin
from ..validation import guard_overwrite
from ._step_colour import step_colour
from ._stl_units import _UNITS_PER_METRE, rescale_stl, stl_to_millimetres
from ._xt_colour import xt_colours

_PART_FILE = re.compile(r"\.(par|psm)$", re.IGNORECASE)
_KEY = re.compile(r"^\d+(/\d+)*$")
#: The walk and the saves stop here; the reply then says complete false.
#: Straight Brake took 25 s to walk and 155 s to save on the laptop.
PARTS_SECONDS = 480
MANIFEST = "parts.json"
#: The face mesh: how far a triangle may lie off the shape, in metres. A part with more
#: triangles than this limit is read once more, coarser.
_FACE_TOLERANCE = 0.0001
_COARSE_TOLERANCE = 0.001
_MOST_FACE_TRIANGLES = 300_000
#: A binary STL has two spare bytes per triangle, which hold the face's place in the list.
_MOST_FACES = 65_535
#: Reading the kind of each face stops here (seconds): the user waits for this after a click.
FACE_KINDS_SECONDS = 1.5


def _style_colour(style: Any) -> list[float] | None:
    """A face style's diffuse colour, 0-1 each; None for no style."""
    if style is None:
        return None
    red, green, blue = style.GetDiffuse()[:3]
    return [round(float(red), 4), round(float(green), 4), round(float(blue), 4)]


def _copy_colour(occurrence: Any) -> list[float] | None:
    """The colour this placed copy overrides its part's with (its face style), or None."""
    with contextlib.suppress(Exception):
        return _style_colour(occurrence.FaceStyle)
    return None


def _body_colour(document: Any) -> list[float] | None:
    """The part file's own colour, from its body's style, or None.

    Verified readable for 304 of 735 Straight Brake part files; empty for
    every part of the SolidWorks sample, whose colours no style call gives
    (see ``_step_colour``), so None is a normal answer here.
    """
    with contextlib.suppress(Exception):
        return _style_colour(document.Models.Item(1).Body.Style)
    return None


def _copy_text(document: Any, path: str) -> str | None:
    """The text of a copy of the part saved to path and deleted again, or None. Never raises."""
    log = os.path.splitext(path)[0] + ".log"
    try:
        for stale in (path, log):
            with contextlib.suppress(FileNotFoundError):
                os.remove(stale)  # never hand Solid Edge an existing path
        document.SaveCopyAs(path)
        with open(path, encoding="utf-8", errors="replace") as copy:
            return copy.read()
    except Exception:
        return None
    finally:
        for left in (path, log):
            with contextlib.suppress(OSError):
                os.remove(left)


def _colour_from_copies(document: Any, base: str) -> list[float] | None:
    """The part's colour from a Parasolid copy, else a STEP copy, saved at base and deleted.

    ``SaveCopyAs`` to either works from the open assembly with no window. The
    Parasolid copy is ten times quicker and settles a part of one colour; a
    part of several colours needs the STEP copy, which says how many faces
    each one covers. None when neither gives a colour: the part stays grey.
    """
    parasolid = _copy_text(document, base + ".x_t")
    found = xt_colours(parasolid) if parasolid else []
    if len(found) == 1:
        return found[0]
    step = _copy_text(document, base + ".stp")
    colour = step_colour(step) if step else None
    return colour or (found[0] if found else None)


def _body_box(document: Any) -> Any:
    """The part document's solid box in metres, or None (no solid, or unreadable)."""
    try:
        low, high = document.Models.Item(1).Body.GetRange([0.0] * 3, [0.0] * 3)
        return (low[0], low[1], low[2]), (high[0], high[1], high[2])
    except Exception:
        return None


def _placed_document(assembly: Any, key: str) -> Any:
    """The part document of the placed part at ``key`` ("2/0", 0-based indexes down the tree)."""
    steps = [int(step) for step in key.split("/")]
    collection = assembly.Occurrences
    for depth, step in enumerate(steps):
        if collection is None or not 0 <= step < collection.Count:
            break
        occurrence = collection.Item(step + 1)
        if depth == len(steps) - 1:
            return occurrence.SubOccurrenceDocument if depth else occurrence.OccurrenceDocument
        collection = com_get(occurrence, "SubOccurrences")
    raise ValueError(f"The assembly has no part at {key}.")


def _face_kinds(body: Any, ids: list[int]) -> list[dict[str, Any]]:
    """Per face id: its geometry and, for a round one, its radius, as far as time allows."""
    deadline = time.monotonic() + FACE_KINDS_SECONDS
    faces: list[dict[str, Any]] = []
    for face_id in ids:
        entry: dict[str, Any] = {"id": face_id}
        if time.monotonic() < deadline:
            face = body.GetFaceByFaceID(face_id)
            entry["geometry"] = BRepMixin._geometry_form_name(face)
            if entry["geometry"] != "plane":
                radius = com_get(com_get(face, "Geometry"), "Radius")
                if isinstance(radius, (int, float)):
                    entry["radius"] = float(radius)
        faces.append(entry)
    return faces


def _write_face_stl(path: str, points: list[float], places: list[int]) -> None:
    """A binary STL in mm; each triangle's two spare bytes hold its face's place in the list."""
    with open(path, "wb") as out:
        out.write(b"triangles with the place of their face".ljust(80, b"\0"))
        out.write(struct.pack("<I", len(places)))
        for number, place in enumerate(places):
            corners = (value * 1000.0 for value in points[number * 9 : number * 9 + 9])
            # The normal is left at zero: a viewer works it out from the corners.
            out.write(struct.pack("<12fH", 0.0, 0.0, 0.0, *corners, place))


class PartMeshesMixin:
    """Mixin providing the per-part STL export of an assembly."""

    @staticmethod
    def _file_colours(
        folder: str, parts: list[dict[str, Any]], documents: dict[str, Any], deadline: float
    ) -> None:
        """Colour the parts no style coloured, from a copy of their part file, until the deadline.

        After every shape is saved, never during the walk: read in the walk,
        the copies cut the Straight Brake's shapes at 458 of 742 part files in
        480 s (laptop, 21 Dec 2026; 155 s for all 742 without them). The
        files placed most often go first, so a cut leaves the fewest parts
        grey. Not on the refresh after an edit (part_keys): the viewer keeps
        the colours it has, and the refresh must stay quick.
        """
        waiting: dict[str, list[dict[str, Any]]] = {}
        for entry in parts:
            if entry["colour"] is None and entry["file"] in documents:
                waiting.setdefault(entry["file"], []).append(entry)
        most_used = sorted(waiting, key=lambda file_name: -len(waiting[file_name]))
        for number, file_name in enumerate(most_used):
            if time.monotonic() > deadline:
                return
            colour = _colour_from_copies(documents[file_name], os.path.join(folder, f"c{number}"))
            for entry in waiting[file_name]:
                entry["colour"] = colour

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
            body_colours: dict[str, list[float] | None] = {}  # part file -> its body style's
            uncoloured: dict[str, Any] = {}  # part file -> its document, for the colour pass
            resaved: set[str] = set()
            failed: list[dict[str, str]] = []
            parts: list[dict[str, Any]] = []

            def save(document: Any, file_name: str) -> str | None:
                """Save a part file's STL; the STL's name, or None when it has no solid."""
                models = None
                with contextlib.suppress(Exception):
                    models = document.Models.Count
                if models == 0:
                    # Seven Straight Brake part files hold only planes, sketches or copied
                    # surfaces (laptop, 21 Dec 2026): SaveCopyAs to STL and Parasolid raises
                    # "Error!", and to STEP writes a file with no shape. Say what it is.
                    failed.append({"file": file_name, "error": "the file has no solid in it"})
                    files[file_name] = None
                    return None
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
                    if wanted and file_name not in resaved:
                        resaved.add(file_name)
                        files.pop(file_name, None)  # save it again, once: it may have changed
                    if file_name not in files:
                        # Once per part file, never per placed copy: fetching the document
                        # and reading its body style again for each of the Straight Brake's
                        # 5,598 copies took more time than saving its 742 shapes.
                        document = (
                            occurrence.OccurrenceDocument
                            if top
                            else occurrence.SubOccurrenceDocument
                        )
                        save(document, file_name)
                        body_colours[file_name] = (
                            _body_colour(document) if files[file_name] else None
                        )
                        if body_colours[file_name] is None and files[file_name]:
                            uncoloured[file_name] = document
                    entry: dict[str, Any] = {
                        "key": key,
                        "name": str(occurrence.Name),
                        "file": file_name,
                        "stl": files[file_name],
                        "matrix": [float(v) for v in occurrence.GetMatrix([0.0] * 16)],
                        "visible": bool(occurrence.Visible),
                        "colour": _copy_colour(occurrence) or body_colours[file_name],
                    }
                    with contextlib.suppress(Exception):
                        if occurrence.HasBodyOverride:
                            entry["override"] = True
                    parts.append(entry)

            started = time.monotonic()
            walk(doc.Occurrences, "", True)
            shapes_done = time.monotonic()
            if not wanted:
                self._file_colours(folder, parts, uncoloured, deadline)
            result: dict[str, Any] = {
                "status": "exported",
                "folder": folder,
                "part_count": len(parts),
                "file_count": len(files),
                "failed": failed,
                "complete": state["complete"],
                "seconds": round(time.monotonic() - started, 1),
                "colour_seconds": round(time.monotonic() - shapes_done, 1),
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

    def export_face_mesh(
        self, file_path: str, part_keys: list[str] | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        """Write one placed part as an STL whose triangles say which face they lie on.

        part_keys: exactly one key of the active assembly. The reply's
        ``faces`` lists the faces (id as in face_operation, geometry, radius);
        a triangle's attribute bytes are its face's index in that list. The STL
        is in the part's own coordinates, as in ``export_part_meshes``.
        """
        try:
            doc = self.doc_manager.get_active_document()
            if doc.Type not in ASSEMBLY_DOCUMENT_TYPES:
                return {"error": "The active document is not an assembly."}
            if not part_keys or len(part_keys) != 1 or not _KEY.match(part_keys[0]):
                return {"error": 'face_mesh needs part_keys with one key, such as ["2/0"].'}
            document = _placed_document(doc, part_keys[0])
            if com_get(com_get(document, "Models"), "Count", 0) == 0:
                return {"error": "The part has no solid in it."}
            refused = guard_overwrite(file_path, overwrite)
            if refused:
                return refused
            body = document.Models.Item(1).Body
            points, face_ids = body_facets(body, _FACE_TOLERANCE)
            if len(face_ids) > _MOST_FACE_TRIANGLES:
                points, face_ids = body_facets(body, _COARSE_TOLERANCE)
            ids = list(dict.fromkeys(face_ids))
            if len(ids) > _MOST_FACES:
                return {"error": f"The part has too many faces to pick one ({len(ids)})."}
            place = {face_id: index for index, face_id in enumerate(ids)}
            _write_face_stl(file_path, points, [place[face_id] for face_id in face_ids])
            return {
                "status": "exported",
                "file_path": file_path,
                "part_key": part_keys[0],
                "triangle_count": len(face_ids),
                "faces": _face_kinds(body, ids),
            }
        except Exception as e:
            return error_result(e)
