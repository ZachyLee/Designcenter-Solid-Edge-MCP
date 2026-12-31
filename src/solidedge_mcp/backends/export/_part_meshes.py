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
of its matrix in millimetres, the STL holding its shape and the exact size of
the shape along the part file's own x, y and z (``size_mm``). STLs are
converted to millimetres like ``export_file(format="stl")``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import struct
import time
from array import array
from typing import Any

from ..assembly._base import ASSEMBLY_DOCUMENT_TYPES, placed_document
from ..com_thread import call_timeout_seconds
from ..comutil import com_get
from ..edges import edges_for_picking
from ..errors import error_result
from ..facets import body_facets
from ..validation import guard_overwrite
from ._step_colour import step_colour
from ._stl_units import _UNITS_PER_METRE, rescale_stl, stl_to_millimetres
from ._xt_colour import xt_colours

_PART_FILE = re.compile(r"\.(par|psm)$", re.IGNORECASE)
_KEY = re.compile(r"^\d+(/\d+)*$")
#: The walk and the saves stop here, or at 80% of the time one call may take where that is
#: longer (``SOLIDEDGE_MCP_CALL_TIMEOUT``); the reply then says complete false.
#: Straight Brake took 300 s on the laptop: 108 to walk, 175 to save, 17 for colours.
#: Solid Edge 2027 needed 413 s, and was cut at 480 s with 201 of 742 files to go (31 Dec 2026).
PARTS_SECONDS = 480.0
MANIFEST = "parts.json"
#: The face mesh: how far a triangle may lie off the shape, in metres. A part with more
#: triangles than this limit is read once more, coarser.
_FACE_TOLERANCE = 0.0001
_COARSE_TOLERANCE = 0.001
_MOST_FACE_TRIANGLES = 300_000
#: A binary STL has two spare bytes per triangle, which hold the face's place in the list.
#: This place stands for no face.
_NO_FACE = 65_535


def _parts_seconds() -> float:
    """How long the export may take: a call that ends in time says what it left out."""
    return max(PARTS_SECONDS, 0.8 * (call_timeout_seconds() or 0.0))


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


def _exact_size(document: Any) -> list[float] | None:
    """The part's size along its own x, y and z in mm, over all its solids, or None. Never raises.

    From the shape itself: over a curve the triangles of an STL read up to 2 mm too small
    (a wheel of 542 mm, laptop, 29 Dec 2026).
    """
    with contextlib.suppress(Exception):
        bodies = [document.Models.Item(n).Body for n in range(1, document.Models.Count + 1)]
        boxes = [body.GetExactRange([0.0] * 3, [0.0] * 3)[-2:] for body in bodies]
        return [
            round((max(high[k] for _, high in boxes) - min(low[k] for low, _ in boxes)) * 1000, 4)
            for k in range(3)
        ]
    return None


def _part_facets(document: Any) -> tuple[list[float], list[int]]:
    """The triangles of a part's solids and the face id of each; 0 on any solid but the first.

    The face tools work on the first solid only, and ids are counted per
    solid, so a face of another one must not pass for a face of the first.
    """
    points: list[float] = []
    face_ids: list[int] = []
    for number in range(1, document.Models.Count + 1):
        body = com_get(document.Models.Item(number), "Body")
        if body is None:
            continue
        corners, ids = body_facets(body, _FACE_TOLERANCE)
        if len(ids) > _MOST_FACE_TRIANGLES:
            corners, ids = body_facets(body, _COARSE_TOLERANCE)
        points += corners
        face_ids += ids if number == 1 else [0] * len(ids)
    return points, face_ids


def _write_edges(document: Any, path: str) -> dict[str, Any]:
    """The edges of the first solid as a JSON file; what the reply says about it."""
    try:
        edges = edges_for_picking(document.Models.Item(1).Body)
        with open(path, "w", encoding="utf-8") as out:
            json.dump({"units": "mm", "edges": edges}, out, separators=(",", ":"))
        return {"edges_file": path, "edge_count": len(edges)}
    except Exception as e:
        return {"edges_error": str(e)}


def _write_face_stl(path: str, points: list[float], places: list[int]) -> None:
    """A binary STL in mm; each triangle's two spare bytes hold its face's place in the list.

    Written a byte column at a time: one triangle at a time took seconds for
    a part of 300,000. The normal stays zero: a viewer works it out.
    """
    corners = array("f", (value * 1000.0 for value in points)).tobytes()
    spare = array("H", places).tobytes()
    data = bytearray(50 * len(places))
    for column in range(36):
        data[12 + column :: 50] = corners[column::36]
    for column in range(2):
        data[48 + column :: 50] = spare[column::2]
    with open(path, "wb") as out:
        out.write(b"triangles with the place of their face".ljust(80, b"\0"))
        out.write(struct.pack("<I", len(places)))
        out.write(data)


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
        their matrices, so a viewer can swap what an edit or a move changed. The
        key of a subassembly stands for all its parts.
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
            seconds = _parts_seconds()
            deadline = time.monotonic() + seconds
            walk_deadline = deadline - seconds / 2  # leave time for the shapes
            state: dict[str, Any] = {"complete": True, "unit": None}
            files: dict[str, str | None] = {}
            sizes: dict[str, list[float] | None] = {}  # part file -> its exact size
            body_colours: dict[str, list[float] | None] = {}  # part file -> its body style's
            uncoloured: dict[str, Any] = {}  # part file -> its document, for the colour pass
            first_copy: dict[str, tuple[Any, bool]] = {}  # part file -> a placed copy, at the top?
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
                if wanted:
                    # After an edit the shape comes from the body itself, not SaveCopyAs:
                    # Solid Edge crashes (PRTDAT.dll) when it opens a path again from which
                    # it wrote an STL in the same run, and "Start over" does just that.
                    try:
                        points, face_ids = _part_facets(document)
                        _write_face_stl(path, points, [_NO_FACE] * len(face_ids))
                        files[file_name] = stl
                    except Exception as e:
                        failed.append({"file": file_name, "error": str(e)[:200]})
                        files[file_name] = None
                    return files[file_name]
                try:
                    document.SaveCopyAs(path)
                except Exception as e:
                    failed.append({"file": file_name, "error": str(e)[:200]})
                if not os.path.exists(path):
                    if not any(entry["file"] == file_name for entry in failed):
                        failed.append({"file": file_name, "error": "no STL written (no solid?)"})
                    files[file_name] = None
                    return None
                try:
                    units = stl_to_millimetres(path, _body_box(document))
                    found = units.get("rescaled_from") or ("mm" if units["units"] == "mm" else None)
                    if found:
                        state["unit"] = found
                    elif state["unit"] and state["unit"] != "mm":
                        # No solid box to check against: the export options are one
                        # setting for every file, so the unit found on the others holds.
                        rescale_stl(path, _UNITS_PER_METRE["mm"] / _UNITS_PER_METRE[state["unit"]])
                except OSError as e:
                    # One file nobody can rewrite in mm must not cost the whole machine;
                    # left in inches it would show 25 times too small, so it is left out.
                    failed.append({"file": file_name, "error": str(e)[:200]})
                    files[file_name] = None
                    return None
                files[file_name] = stl
                return stl

            def asked(key: str) -> bool:
                """Whether part_keys names this placed part, or a subassembly that holds it."""
                steps = key.split("/")
                return any("/".join(steps[: n + 1]) in wanted for n in range(len(steps)))

            def walk(collection: Any, prefix: str, top: bool, shown: bool = True) -> None:
                """Read every placed part; touch no part document.

                After a new part document is fetched and saved, Solid Edge 2026 took
                about 0.5 s over the next few reads of the assembly (0.4 ms each
                otherwise). Reading and saving in turn cost the Straight Brake 411 of
                689 s that way (laptop, 24 Dec 2026), so all reads come first.
                """
                count = collection.Count
                for index in range(1, count + 1):
                    if time.monotonic() > walk_deadline:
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
                        if not wanted or asked(key) or any(k.startswith(f"{key}/") for k in wanted):
                            # A hidden subassembly hides its parts, which do not say so.
                            seen = shown and com_get(occurrence, "Visible") is not False
                            with contextlib.suppress(Exception):
                                walk(occurrence.SubOccurrences, f"{key}/", False, seen)
                        continue
                    if wanted and not asked(key):
                        continue
                    entry: dict[str, Any] = {
                        "key": key,
                        "name": str(occurrence.Name),
                        "file": file_name,
                        "stl": None,
                        "matrix": [float(v) for v in occurrence.GetMatrix([0.0] * 16)],
                        "visible": shown and bool(occurrence.Visible),
                        "colour": _copy_colour(occurrence),
                    }
                    with contextlib.suppress(Exception):
                        if occurrence.HasBodyOverride:
                            entry["override"] = True
                    parts.append(entry)
                    first_copy.setdefault(file_name, (occurrence, top))

            def save_shapes() -> None:
                """Each part file's shape and own colour, once per file, not per placed copy."""
                for file_name, (occurrence, top) in first_copy.items():
                    if time.monotonic() > deadline:
                        state["complete"] = False
                        return
                    document = (
                        occurrence.OccurrenceDocument if top else occurrence.SubOccurrenceDocument
                    )
                    if save(document, file_name):
                        sizes[file_name] = _exact_size(document)
                        body_colours[file_name] = _body_colour(document)
                        if body_colours[file_name] is None:
                            uncoloured[file_name] = document

            started = time.monotonic()
            walk(doc.Occurrences, "", True)
            walk_done = time.monotonic()
            save_shapes()
            for entry in parts:
                entry["stl"] = files.get(entry["file"])
                entry["size_mm"] = sizes.get(entry["file"])
                entry["colour"] = entry["colour"] or body_colours.get(entry["file"])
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
                "walk_seconds": round(walk_done - started, 1),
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
        self,
        file_path: str,
        part_keys: list[str] | None = None,
        overwrite: bool = False,
        edges_path: str = "",
    ) -> dict[str, Any]:
        """Write one placed part as an STL whose triangles say which face they lie on.

        part_keys: exactly one key of the active assembly. A triangle's
        attribute bytes are the index of its face in the reply's ``face_ids``
        (ids as in face_operation), or 65535 on a solid the face tools do not
        reach. What kind of face each one is shows in the triangles: asking
        Solid Edge took 3 to 14 ms per face, too slow for a part of 600 faces
        (laptop, 24 Dec 2026). The STL is in the part's own coordinates.

        edges_path: also write the edges of the first solid there, as JSON in
        the same coordinates. The faces are given also when that fails.
        """
        try:
            doc = self.doc_manager.get_active_document()
            if doc.Type not in ASSEMBLY_DOCUMENT_TYPES:
                return {"error": "The active document is not an assembly."}
            if not part_keys or len(part_keys) != 1 or not _KEY.match(part_keys[0]):
                return {"error": 'face_mesh needs part_keys with one key, such as ["2/0"].'}
            document = placed_document(doc, [int(step) for step in part_keys[0].split("/")])
            if com_get(com_get(document, "Models"), "Count", 0) == 0:
                return {"error": "The part has no solid in it."}
            for path in filter(None, (file_path, edges_path)):
                refused = guard_overwrite(path, overwrite)
                if refused:
                    return refused
            points, face_ids = _part_facets(document)
            ids = [face_id for face_id in dict.fromkeys(face_ids) if face_id]
            if len(ids) >= _NO_FACE:
                return {"error": f"The part has too many faces to pick one ({len(ids)})."}
            place = {face_id: index for index, face_id in enumerate(ids)}
            _write_face_stl(file_path, points, [place.get(each, _NO_FACE) for each in face_ids])
            return {
                "status": "exported",
                "file_path": file_path,
                "part_key": part_keys[0],
                "triangle_count": len(face_ids),
                "face_ids": ids,
                **(_write_edges(document, edges_path) if edges_path else {}),
            }
        except Exception as e:
            return error_result(e)
