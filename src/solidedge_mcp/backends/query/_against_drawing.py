"""Compare the active part with the open drawing: ``query_body(property="against_drawing")``."""

from __future__ import annotations

import math
from typing import Any

from solidedge_mcp.backends.errors import error_result

from .. import drawing_check as dc
from ..comutil import com_get, document_name, late_bound, solid_models
from ..constants import (
    DocumentTypeConstants,
    FaceQueryConstants,
    GNTTypePropertyConstants,
)
from ..drawing_check import TOLERANCE, RoundFace, Vector
from ..export._read_drawing import measured_sizes, read_drawing
from ..invoke import IN, IN_OUT, OUT, VT_ARRAY, VT_BYREF, VT_I4, VT_R8, Member, invoke_method
from ._base import QueryManagerBase, body_of

#: Points along a round edge stay this close to it (metres).
_CHORD = 5e-6
#: shortcut: line by line in Python; a part with more edges takes minutes. Compare with a grid
#: of the lines when single parts of this size are drawn.
_MOST_EDGES = 3_000

#: geometry.tlb Body.GetFacetData: Tolerance, FacetCount, Points. A late-bound call is refused.
_FACETS = ((VT_R8, IN), (VT_BYREF | VT_I4, OUT), (VT_BYREF | VT_ARRAY | VT_R8, IN_OUT))

_PARTS = (DocumentTypeConstants.igPartDocument, DocumentTypeConstants.igSheetMetalDocument)
_KINDS = {
    GNTTypePropertyConstants.igPlane: "plane",
    GNTTypePropertyConstants.igCylinder: "cylinder",
    GNTTypePropertyConstants.igCone: "cone",
    GNTTypePropertyConstants.igTorus: "torus",
}


def _mm(values: Any) -> Vector:
    return float(values[0]) * 1000, float(values[1]) * 1000, float(values[2]) * 1000


def _empty() -> tuple[list[float], list[float]]:
    return [0.0] * 3, [0.0] * 3


def _normal(kind: str, data: Any, p: Vector) -> Vector | None:
    """Along which line a face looks at p (either way round)."""
    if kind == "plane":
        return data[1]
    base, axis = data[0], data[1]
    out = dc._sub(p, base)
    out = dc._along(out, (-dc._dot(out, axis), axis))
    far = math.hypot(*out)
    if far < 1e-9:
        return None
    away: Vector = (out[0] / far, out[1] / far, out[2] / far)
    if kind == "cylinder":
        return away
    if kind == "torus":
        way = dc._sub(p, dc._along(base, (data[2], away)))
        size = math.hypot(*way)
        return (way[0] / size, way[1] / size, way[2] / size) if size > 1e-9 else None
    return None  # a cone: its edges are drawn unless proven smooth


def read_part(doc: Any) -> dc.Part:
    """Every edge of the part as points, with its round faces."""
    edges: list[dc.Edge] = []
    rounds: list[RoundFace] = []
    facets: list[tuple[Vector, Vector, Vector]] = []
    other = 0
    for _, model in solid_models(doc):
        body = model.Body
        flat = invoke_method(body_of(model), "GetFacetData", _FACETS, 0.0, 0, [])[1]
        facets += [
            (_mm(flat[n : n + 3]), _mm(flat[n + 3 : n + 6]), _mm(flat[n + 6 : n + 9]))
            for n in range(0, len(flat) - 8, 9)
        ]
        by_id: dict[int, int] = {}
        beside: dict[int, list[tuple[str, Any]]] = {}
        items = body.Edges(FaceQueryConstants.igQueryAll)
        first = len(edges)
        nth, geometry_of, id_of = Member("Item"), Member("Geometry"), Member("ID")
        for i in range(1, int(items.Count) + 1):
            item = nth(items, i)
            flat = late_bound(item).GetStrokeData(_CHORD, 0, [])[1]
            points = [_mm(flat[n : n + 3]) for n in range(0, len(flat), 3)]
            circle = None
            geometry = geometry_of(item)
            # A new Member each time: a line and a circle are two kinds of object.
            if Member("Type")(geometry) == GNTTypePropertyConstants.igCircle:
                centre, axis, radius = late_bound(geometry).GetCircleData(*_empty())
                circle = (_mm(centre), tuple(axis), float(radius) * 1000)
            by_id[int(id_of(item))] = len(edges)
            edges.append(dc.Edge(points, circle))
        faces = body.Faces(FaceQueryConstants.igQueryAll)
        for i in range(1, int(faces.Count) + 1):
            face = faces.Item(i)
            geometry = com_get(face, "Geometry")
            kind = _KINDS.get(com_get(geometry, "Type"), "")
            own = face.Edges
            around = [
                n
                for k in range(1, int(own.Count) + 1)
                if (n := by_id.get(int(id_of(own.Item(k))))) is not None
            ]
            data: Any = None
            if kind == "plane":
                root, normal = geometry.GetPlaneData(*_empty())
                data = (_mm(root), tuple(normal))
            elif kind:
                read = {"cylinder": "GetCylinderData", "cone": "GetConeData"}.get(kind)
                found = getattr(geometry, read or "GetTorusData")(*_empty())
                sizes = [float(v) * 1000 for v in found[2:4]] if kind == "torus" else [0.0, 0.0]
                data = (_mm(found[0]), tuple(found[1]), *sizes)
                rounds.append(RoundFace(kind, data[0], data[1], [edges[n] for n in around], *sizes))
            else:
                other += 1
            for n in around:
                beside.setdefault(n, []).append((kind, data))
        for n in range(first, len(edges)):
            two = beside.get(n, [])
            if len(two) == 2 and all(kind for kind, _ in two):
                points = edges[n].points
                middle = (
                    points[len(points) // 2]
                    if len(points) > 2
                    else dc._along(points[0], (0.5, dc._sub(points[-1], points[0])))
                )
                a, b = (_normal(kind, data, middle) for kind, data in two)
                if a and b and abs(dc._dot(a, b)) > 0.9999:
                    edges[n] = edges[n]._replace(smooth=True)
    return dc.Part(edges, rounds, other, facets)


class AgainstDrawingMixin(QueryManagerBase):
    """Mixin that checks a part against its drawing."""

    def check_against_drawing(self, tolerance: float = 0.0) -> dict[str, Any]:
        """Which lines of the open drawing the active part lacks (``tolerance`` in metres)."""
        try:
            app = self.doc_manager.connection.get_application()
            doc = self.doc_manager.get_active_document()
            documents = [
                late_bound(app.Documents.Item(i)) for i in range(1, int(app.Documents.Count) + 1)
            ]
            drafts = [
                d for d in documents if com_get(d, "Type") == DocumentTypeConstants.igDraftDocument
            ]
            if com_get(doc, "Type") not in _PARTS:
                return {
                    "error": "Bring the part to the front first (activate_document): this compares "
                    "the active part with the drawing that is open beside it."
                }
            if len(drafts) != 1:
                names = ", ".join(document_name(d) for d in drafts)
                return {
                    "error": f"{len(drafts)} drawings are open ({names}). Close all but the one to "
                    "compare with."
                    if drafts
                    else "No drawing is open to compare with. Open it (import_file for DWG and "
                    "DXF), then activate the part again."
                }
            models = solid_models(doc)
            if not models:
                return {"error": "The part has no solid yet: nothing to compare."}
            count = sum(int(m.Body.Edges(FaceQueryConstants.igQueryAll).Count) for _, m in models)
            if count > _MOST_EDGES:
                return {"error": f"The part has {count} edges, more than {_MOST_EDGES}: too many."}
            drawing = read_drawing(drafts[0])
            if isinstance(drawing, dict):
                return drawing
            return self._compared(drawing, read_part(doc), tolerance * 1000 or TOLERANCE)
        except Exception as e:
            return error_result(e)

    def _compared(self, drawing: Any, part: dc.Part, tolerance: float) -> dict[str, Any]:
        named = [view for view, _ in drawing.views if view.name]
        reply: dict[str, Any] = {
            "status": "ok",
            "drawing": drawing.name,
            "tolerance_mm": tolerance,
            "scale": drawing.scale,
        }
        cannot = None
        if drawing.to_scale is False:
            cannot = "its lines are not to scale. Compare the sizes with its dimensions by hand"
        elif not named:
            cannot = "none of its views could be named"
        if cannot:
            return {**reply, "verdict": f"NOT CHECKED: this drawing cannot be compared, {cannot}."}
        if drawing.to_scale is None:
            factor = dc.likely_factor(named, part) or 1.0
            if abs(factor - 1) > 0.002:
                named = dc.rescale(named, factor)
                reply["scale"] += (
                    f" Compared as if the part were drawn at 1:{factor:.4g}, which fits all three "
                    "outer sizes. The true size itself is NOT checked."
                )
        turn, mirrored = dc.place(named, part, tolerance)
        views = dc.compare(named, part, turn, tolerance)
        lines = sum(v["drawing_lines"] for v in views)
        found = sum(v["found_on_part"] for v in views)
        wrong = any(
            key in v for v in views for key in ("not_on_part", "not_in_drawing", "wrong_size")
        )
        warnings = []
        if mirrored and drawing.angle is None:
            warnings.append(
                "The drawing does not say first or third angle, and the part fits it only as FIRST "
                "angle. Tell the user which one you built."
            )
        elif mirrored:
            warnings.append(
                "The part is the MIRROR IMAGE of the drawing: a side or top view was read from the "
                f"wrong side. {drawing.projection}"
            )
        elif turn.axis != (0, 1, 2) or min(turn.sign) < 0:
            ways = ", ".join(
                f"drawing {'xyz'[k]} is part {'-' if turn.sign[k] < 0 else ''}{turn.name(k)}"
                for k in range(3)
            )
            warnings.append(f"The part is turned to the drawing: {ways}. That is no fault.")
        if part.other_faces:
            warnings.append(
                f"{part.other_faces} curved faces (sphere or free form) have an outline that is "
                "not worked out: a line missing beside one may be there."
            )
        if skipped := len(drawing.views) - len(named):
            warnings.append(f"{skipped} views without a name were not compared.")
        if len(named) == 1:
            warnings.append("Only one view: the depth of the part is not checked.")
        if drawing.warning:
            warnings.append(drawing.warning)
        if wrong or (mirrored and drawing.angle is not None):
            reply["verdict"] = (
                f"DIFFERS: {found} of {lines} lines of the drawing are on the part. Repair what "
                "wrong_size, not_on_part and not_in_drawing list, then compare again, or tell the "
                "user what is left."
            )
        elif found < lines:
            reply["verdict"] = (
                f"MATCHES but for {lines - found} of {lines} lines "
                "(only_ends_on_part): a middle stretch is not on the part. Right where two welded "
                "pieces meet, which one solid does not show. Otherwise something is missing there: "
                "tell the user."
            )
        else:
            reply["verdict"] = f"MATCHES: all {lines} lines of the drawing are on the part."
        if any("hidden_edges_not_drawn" in v for v in views):
            warnings.append(
                "The drawing does not show every hidden edge, so what lies inside or behind the "
                "part is only checked as far as it is drawn."
            )
        if warnings:
            reply["warnings"] = warnings
        reply["read_this"] = "Places are in mm, in the axes of the part itself."
        reply |= measured_sizes(drawing)
        reply["views_mm"] = views
        return reply
