"""MCP prompt templates and the server instructions string.

Prompts are conversation starters an MCP client can offer the user. They
carry the workflow knowledge that used to live only in CLAUDE.md, so an LLM
driving this server from any client sees the same guidance.
"""

from __future__ import annotations

from typing import Any

# Shown to the client at initialize time. Keep it short: it is in context on
# every request. Detail lives in the solidedge://guide/* resources.
SERVER_INSTRUCTIONS = """\
Solid Edge CAD automation over COM. Windows only; Solid Edge must be installed.

Conventions (apply to every tool):
- Lengths are MILLIMETRES (mm), in every argument and every reply; areas
  are mm2 and volumes mm3. Angles are DEGREES. Mass is kg, density kg/m3.
- Reference plane indices are 1-based: 1=Top(XY), 2=Right(YZ), 3=Front(XZ).
- Face, edge, feature, and component indices are 0-based.
- Results are dicts. A failure is {"error": "...", ...}; check for the key.

Start every session with manage_connection(action="connect"), then create or
open a document. Solid features need a closed sketch: create_sketch ->
draw_* -> close_sketch -> create_extrude / create_revolve / ... The closed
profile is consumed by the next feature call.

Draw an outline of lines and arcs with ONE draw_profile call rather than one
draw call per element. Feature replies carry volume_mm3, volume_change_mm3 and
bbox_mm: read them, and treat a volume_warning as a failed step.

A part from a 2D drawing: query_sheet(type="part_views") reads the drawing,
query_body(property="against_drawing") compares the finished part with it.

Send calls one at a time. A reply with timed_out or busy means Solid Edge is
not answering, usually because a dialog waits for a click: manage_dialog lists
its dialogs and can press a button. The stuck call is not cancelled and may
still finish, so read the model's state before repeating it.

Read model state through solidedge:// resources (feature list, mass
properties, document info) instead of tools where one exists. Read
solidedge://guide/workflows for step-by-step recipes and
solidedge://guide/conventions for the full rules.
"""

WORKFLOWS_GUIDE = """\
# Solid Edge MCP workflows

All lengths in mm, angles in degrees. Plane indices 1-based
(1=Top/XY, 2=Right/YZ, 3=Front/XZ); everything else 0-based.

## Extruded part (100 mm square, 50 mm tall)
1. manage_connection(action="connect")
2. manage_document(action="create", doc_type="part")
3. create_sketch(plane="Top")
4. draw_rectangle(x1=0, y1=0, x2=100, y2=100)
5. close_sketch()
6. create_extrude(method="finite", distance=50)
7. manage_document(action="save", file_path="C:/temp/box.par")
8. export_file(format="step", file_path="C:/temp/box.step")

## Outline of lines and arcs in one call (plate 40 x 20 mm, arched top)
1. manage_sketch(action="create", plane="Top")
2. draw_profile(start=[0, 0], segments=[
     {"to": [40, 0]}, {"to": [40, 20]},
     {"to": [0, 20], "through": [20, 30]}])
   closed=true joins back to start. The loop is drawn counter-clockwise
   whatever order it was given in, so a cutout removes the inside.
3. manage_sketch(action="close")
4. create_extrude(method="finite", distance=2)
   -> volume_mm3 and volume_change_mm3 in the reply; a volume_warning means
   the feature did not do what its kind of feature should.

## Revolved part
1-2 as above, then create_sketch(plane="Front")
3. draw_line x4 forming a closed profile touching the axis (x=0)
4. close_sketch()
5. create_revolve(method="finite", angle=360)

## Cut a hole through an existing body
1. create_sketch(plane="Top")
2. draw_circle(cx=50, cy=50, radius=5)
3. close_sketch()
4. create_extruded_cutout(method="through_all")
   Normal / Reverse cut ONE side of the sketch plane. For a sketch on a
   mid-plane use direction="Symmetric": it cuts both ways (through_all), or
   a total depth centred on the plane (method="finite").
   One sketch may hold several closed outlines, side by side or one inside
   the other (an outline with windows).

## A 3D part from a 2D drawing (DWG, DXF or a draft)
1. import_file(file_path="C:/temp/part.dwg")
2. query_sheet(type="part_views")
   Every view at true size in the axes of the part, outlines ready to draw.
   Read all views before drawing: one view alone does not tell the depth.
3. create_document(type="part"), then build it. Leave the drawing open.
4. query_body(property="against_drawing")
   Repair what it lists and compare again until it MATCHES, or tell the user
   what is left.

## Assembly
1. manage_document(action="create", doc_type="assembly")
2. add_assembly_component(file_path="C:/parts/base.par", x=0, y=0, z=0)
3. add_assembly_component(file_path="C:/parts/top.par", x=0, y=0, z=100)
4. solidedge://assembly/components  (resource) to get indices
5. manage_relation(action="add_mate", ...) etc.
Patterns and mirrors of assembly FEATURES are not available via COM. To repeat or
mirror whole components use manage_component: pattern, pattern_to_holes,
pattern_along, mirror.

## Query
- solidedge://document/info, solidedge://features, solidedge://mass-properties
- measure(...) for distances/angles between entities
- diagnose_api(...) to inspect what a COM object exposes when a call fails
"""

CONVENTIONS_GUIDE = """\
# Solid Edge MCP conventions

## Units
- Length: millimetres, in every tool argument and in every tool and resource
  reply. Area is mm2, volume mm3, curvature 1/mm, moments of inertia kg.mm2.
  (Solid Edge itself works in metres; the server converts at its boundary.)
- Angle: degrees on every tool (converted to radians internally).
- Mass is kg, density kg/m3, material properties SI.
- A reply key that names its unit means that unit: volume_mm3, length_mm,
  value_degrees, value_radians, volume_m3.
- A variable or dimension reply carries `units` (distance, area, volume,
  angle ...) and `value_unit`: a distance value is mm, an angle value is
  radians with value_degrees beside it. manage_variable(action="set") takes
  mm for a distance (mm2 area, mm3 volume) and degrees for an angle. A
  formula string is read in the DOCUMENT's units: write "25 mm".
- Raw passthroughs are not converted: app_config and draft_config global
  parameter values, and the transform matrix rotation terms (its translation
  is mm).
- export_file(format="stl") writes millimetres and says so in its reply.

## Indices
- Reference planes: 1-based. 1=Top (XY, normal +Z), 2=Right (YZ, normal +X),
  3=Front (XZ, normal +Y). A plane-index parameter defaulting to 0 means
  "not provided" for methods that do not need it.
- Faces, edges, vertices, features, components, relations: 0-based.
- Sketch constraint element references use 1-based indices: [["line", 1], ["line", 2]].

## Sketch and feature lifecycle
- create_sketch opens a profile on a plane and makes it active.
- draw_* tools add 2D geometry to the active profile. draw_profile adds a
  whole connected outline (lines and arcs) in one call and turns a closed
  loop counter-clockwise.
- Feature tools that change the solid report volume_mm3 and
  volume_change_mm3, with a volume_warning when the change contradicts the
  feature (nothing changed, a cutout added material, a cutout removed more
  than half the body), and bbox_mm ([[min x,y,z],[max x,y,z]]) with
  bbox_change_mm when the box moved: check it to see WHICH SIDE a feature
  went to. direction="Normal" travels +Z from Top, +X from Right and -Y from
  Front.
- A feature call that built nothing is an error, and the feature it left in
  the tree is deleted (removed_features).
- close_sketch validates the profile (must be closed for solids) and queues
  it for the next feature. Do not call close_sketch twice.
- Solid features consume the queued profile. Loft/sweep consume several.
- After a feature call the sketch is no longer active; create a new one.

## Directions
- direction="Normal" follows the plane normal; "Reverse" the opposite;
  "Symmetric" both ways. On the Front plane the COM normal is inverted
  relative to world +Y; prefer Symmetric for cutouts there.

## Errors
- Every result is a dict. {"error": "..."} means failure. COM failures include
  "hresult" (hex) and, when Solid Edge went away, "disconnected": true.
  Reconnect with manage_connection(action="connect").
- Set SOLIDEDGE_MCP_DEBUG=1 in the server environment to include tracebacks.

## Known COM limits (Solid Edge 2025/2026)
- AssemblyFeaturesPatterns.Add and AssemblyFeaturesMirrors.Add return
  E_ACCESSDENIED: assembly_feature pattern/mirror report unsupported.
- Revolve, normal cutout and the other features take one closed outline per
  sketch; extrude and extruded cutout take several.
- Shell (thin-wall) requires interactive face selection; not exposed.
"""


def register_prompts(mcp: Any) -> None:
    """Register conversation-starter prompts."""

    @mcp.prompt(name="new_part", tags={"part"})
    def new_part(description: str) -> str:
        """Model a new part from a plain-language description."""
        return (
            "You are driving Solid Edge through the solidedge MCP server. "
            "First read solidedge://guide/workflows and solidedge://guide/conventions. "
            "Then model this part, one feature at a time, checking each result dict "
            "for an 'error' key before continuing. Units are millimetres and degrees. "
            "When done, read solidedge://mass-properties and summarise the result.\n\n"
            f"Part to model:\n{description}"
        )

    @mcp.prompt(name="design_review", tags={"part", "assembly"})
    def design_review(focus: str = "general") -> str:
        """Review the active document: feature tree, geometry sanity, mass properties."""
        return (
            "Review the active Solid Edge document. Read solidedge://document/info, "
            "solidedge://features, and solidedge://mass-properties. If it is an assembly "
            "also read solidedge://assembly/components and run "
            "query_component(property='interference'). Report: what the model is, "
            "suspicious features (failed, suppressed, zero-volume), and concrete "
            f"improvements. Focus: {focus}."
        )

    @mcp.prompt(name="manufacturability_check", tags={"part", "sheet_metal"})
    def manufacturability_check(process: str = "CNC machining") -> str:
        """Check the active part for manufacturability issues for a given process."""
        return (
            "Assess the active Solid Edge part for manufacturability by "
            f"{process}. Read solidedge://features and solidedge://mass-properties, "
            "then use query_face and query_edge on representative faces/edges to find "
            "thin walls, deep narrow pockets, sharp internal corners, undercuts, and "
            "unreachable features. List each issue with the feature/face index, why it "
            "is a problem for this process, and a suggested change."
        )

    @mcp.prompt(name="troubleshoot_feature", tags={"diagnostics"})
    def troubleshoot_feature(error_text: str) -> str:
        """Diagnose a failed feature or COM call and propose a fix."""
        return (
            "A Solid Edge MCP call failed with this error:\n\n"
            f"{error_text}\n\n"
            "Read solidedge://guide/conventions. Check the sketch state "
            "(solidedge://sketch/info): is a closed profile queued, on which plane? "
            "Use diagnose_api or diagnose_feature_tool to inspect the COM object "
            "involved. Explain the most likely cause and the exact corrected call."
        )
