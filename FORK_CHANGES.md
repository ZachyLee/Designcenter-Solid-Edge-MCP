# Fork changes

Local fork of [tylerwagler/SolidEdge-MCP](https://github.com/tylerwagler/SolidEdge-MCP)
at commit `49384d0` (0.1.0rc1, 2026-09-19). MIT licensed like the original; the
`LICENSE` file is unchanged and must stay with any copy.

## 2027-01-01

### Change the sketch of a finished feature, and repeat a feature around an axis

Checked on Solid Edge 2027. The tool count stays 122.

- `manage_sketch` `read_feature` and `edit_feature`: the lines, arcs and circles in the sketch of a feature, and new places or
  radii for them. The part is rebuilt; when a feature no longer builds, the old sketch is put back. Before, no tool could
  change a finished sketch, so a new size became one more feature on top.
- `create_pattern` `circular_ex` works: `count`, `angle`, `plane_index` and `axis_point` (in place of `axis_face_index`).
  `Patterns.AddByCircularEx` wants three numbers for the point; two raise 0x80070057. Before, the tool said it was not possible.

## 2026-12-31

### Sheet metal: a cut that took Solid Edge down, one wall of an L or a U, and the thickness

Found on Solid Edge 2027. The tool count stays 122.

- `create_primitive_cutout` on a synchronous sheet metal part ended Solid Edge with everything open in it, also for one cut in
  a flat plate: 15 of 15 (`CylinderFeatures`, `BoxFeatures` and `SphereFeatures` `AddCutout*`, 0x800706BE). These calls are not
  made there any more. The cut is a step in ordered mode, which is then made synchronous. That works for a round or a square
  cut through the sheet, also through two walls. Solid Edge refuses it for a ball and for a pocket: the part then stays in
  ordered mode, because a step does not show in synchronous mode, and `note` in the reply says so.
- `manage_sketch` `close` with `closed=false` joins lines and arcs whose ends touch. Before, `create_sheet_metal_base` along an
  L or a U gave one wall and no error.
- `create_sheet_metal_base` gives an empty part the `thickness` asked for. Before, the sheet was 1 mm and the reply said what
  was asked. A part that has sheet keeps its thickness, and another one is refused.

### Solid Edge 2027

Checked on 227.00.00.127: the live sweep gives the same answer as Solid Edge 2026 in all 134 cases.

- Solid Edge 2027 shows a new user a "Command Tips" box once, by itself. Until it is answered every COM call is rejected or
  reads as "no such member". The server looks for it before each call and once a second during one, and presses Cancel.
- `export_file` `stl_parts` may take 80% of `SOLIDEDGE_MCP_CALL_TIMEOUT` where that is more than 480 s. The 742 part files of a
  5,598 part machine took 413 s on 2027 (372 s on 2026), and one run was cut at 480 s.

## 2026-12-30

### Rounds and chamfers on picked edges

For picking an edge in a 3D view. The tool count stays 122.

- `export_file` `face_mesh` takes `edges_path`: a JSON file with every edge of the part as points in mm, its number, kind,
  length, radius, and `smooth` when the faces beside it meet without a corner. 0.1 s for 27 edges, 0.9 s for 253, 1.3 s for 530. After 3 s
  it stops: the faces still come, with `edges_error`. `smooth` is read from the triangles in one call, 0.03 s where asking
  edge by edge took 4 s, with the same answer on 490 edges of five parts.
- `create_round` and `create_chamfer` take method `on_edges` with `edge_ids`: all in one feature, on imported parts and parts
  with history. A smooth edge is refused before any change, as Solid Edge answers it with a bare E_FAIL. The feature stays
  only when the volume moved, by an amount that fits the size, and the solid is sound; else it is taken away and the reply
  names the edge that fails. A 0.2 mm chamfer on a sheet metal edge once took 787 mm3 off and left a sound solid.
- A sheet metal part refuses every edge in synchronous mode and takes them in ordered mode, so it is switched there first
  (and back when nothing was made).
- `query_edge` `by_id` gives kind, length, radius and box of the edges with those numbers.
- An edge keeps its number over a save, a move of another face and an undo. After `manage_feature` `delete_last` in a part in
  synchronous mode it comes back with another one, and the volume was 0.001 mm3 off on one part; an undo was exact. The reply
  names the way back that fits. Read the edges again after each change.

### Drawings: stepped sections, the type of each hole, the projection symbol

Presales asked for these on the first drawing of a base plate. The tool count stays 122.

- `add_drawing_view` `section` takes `holes`: the numbers of holes in the parent view (`query_sheet` holes now numbers
  them). The line goes through the middle of each with square steps between them. A line that would cut another hole beside
  its middle, or has no room for a step, is refused with the reason and nothing is drawn. The edges a step leaves in the
  section are hidden, as a drawing does not show them. `query_sheet` section_cuts gives every corner of such a line.
- A section stays level with its parent. The range of a view counts its caption in, so "put its middle at the same y" set a
  section 9 mm too high, and a given y had already released it from its parent. A view is now placed and moved by its middle
  without the caption, and a y that falls beside the parent leaves the section in line. The reply says `off_level` when a
  section beside its parent does not line up, and `box_holds_caption` when the box of a view is larger than its lines.
- `create_table` `hole_table` has the columns Type (THRU, BLIND, CSK, C-BORE, TAPPED) and Callout (diameter, depth,
  countersink with angle, counterbore with depth, FAR SIDE for what is cut from the back). Both are read from the round faces
  of the solid, so they work for an imported part, where Solid Edge's own codes give "Other" or nothing. `update_all` follows
  the model; a cell that still holds what is true is left alone, so a line somebody added to it stays.
- A thread is named only when a hole or thread feature of the part holds one (`HoleData.ThreadDescription`). An imported part
  holds none, so its table never says M6.
- `manage_sheet` `fill_title_block` draws the first or third angle symbol (ISO 5456-2) in a free place of the title block and
  writes the scale in its SCALE cell. The angle comes from where the views stand. An enlarged detail does not
  count for either. It is refused when they do not say, or when there is no free place. A second call replaces the marks.
  A property text that runs out of its cell, such as the author, is made smaller on that drawing; the template file is not touched.
- `manage_drawing_view` `set_caption` names a view on the sheet (FRONT, BACK), under the view and the sizes below it.
  Solid Edge draws the name of a detail away from the point it is given, and answers with that point: corrected for.
- The X zero mark of a hole table has its name beside the edge of the view, not on it.
- `export_file` `image` of a drawing fills the picture with the sheet. The border depended on the shape of the window.

Limits: the columns are for round holes seen from the front. A hole with a shoulder inside, or a cone alone, says
"SEE SECTION". A cone less than 1.25 times as wide as its hole is called a chamfer. The title block is read from the straight
lines and texts of the template's background; one that is a picture has no cells to find.

Files: `backends/export/_section_path.py`, `_hole_types.py`, `_title_marks.py` (new), `_views.py`, `_tables.py`, `_drawing.py`,
`_sheet_layout.py`, `_size_places.py`, `tools/export.py`, `tools/_units.py`. Tests: `test_section_path.py`,
`test_hole_types.py`, `test_title_marks.py`, `test_drawing_layout.py`.

## 2026-12-29

### Sizes on a drawing: put them anywhere, move and delete them, and know what they cover

- **No size could be placed any more** after one `create_mirror` of a directly made shape. That call used pywin32's
  `EnsureDispatch`, which writes wrapper classes of the part library to `%TEMP%\gen_py` for good. From then on, in every later
  run, a sheet's `DrawingViews` came back as `SketchDrawingViews` without a count, and the sheet seemed to hold no views. The
  mirror no longer writes them, and the server ignores what is there already.
- `dim_x`/`dim_y` of `add_dimension_annotation` were ignored; the middle of the text now goes there and the line with it.
  Without them a straight size goes outside its view in the first free row, and a radius or diameter to a free place near it.
  Diameters are made with `AddRadialDiameter`, whose text can stand outside.
- `manage_annotation_data` has `move` and `delete` for one dimension, text box or balloon.
- The reply to a new or moved size, and every row of `query_sheet` dimensions, has `text_at`, `on_part` and `touches`.
- Ordinates with the same origin share one zero mark; there was one for each, on top of each other. Deleting such a mark makes
  Solid Edge measure the others from the next one (159.3 became 0 or 117.48): the reply to `delete` now names the sizes that changed.
- An angle is the one between the two picked sides (Solid Edge gave 213 for 33). Deleting a section view takes its cut line
  along. The arrow of a balloon points at `leader_x`/`leader_y`, as the text always said; it was the other way round.
- Not repaired: a weld symbol is drawn at the corner of the sheet, whatever place is given.

Files: `backends/connection.py`, `backends/export/_size_places.py` (new), `_annotations.py`, `_drawing.py`, `_views.py`,
`backends/features/_misc.py`, `tools/export.py`, `tools/_units.py`.

### The exact size of each part in `stl_parts`

- Each part in `parts.json`, and in the reply to `part_keys`, has `size_mm`: the size along the part file's own x, y and z over
  all its solids, from `Body.GetExactRange`. Null when it cannot be read. The triangles of the STL cut a curve short: a wheel of
  542 mm read 2 mm small. File: `backends/export/_part_meshes.py`.

### The author of a new drawing

- `SOLIDEDGE_MCP_AUTHOR` in the server's environment names the author of each new drawing. Without it Solid Edge writes the
  Windows user name, which the title block, a PDF, a DWG and a DXF then show. The hidden `Username` and `FriendlyUserName` of
  the drawing get it right after its first save, which writes them. "Last saved by" still holds the Windows user name: Solid Edge writes it at each save.

### Every sheet of a drawing in DWG and DXF

- Solid Edge writes only the sheet in front. `export_file` dwg and dxf now write one file per sheet: the first keeps the name
  asked for, the others add " - " and the sheet's name. `files` in the reply lists them.

Files: `backends/comutil.py`, `documents.py`, `export/_drawing.py`, `export/_file_export.py`.

### Which screws a move blocks

- `transform_component`, `rotate_component` and `set_component_orientation` look, after a move that worked, at the screws near
  the new place, and answer `screw_access`: `newly_blocked` names each screw that a key could reach before and cannot now, the
  part in the way and `room_mm`. A screw that was short of room before is not new; when it has less room now it is in
  `already_blocked_now_less_room`. Also for a screw, or a subassembly with screws, that is moved itself.
- A screw is known by its shape, not by its file name: one solid, round about an axis, with a head 1.25 to 2.7 times as wide as
  the shank, no bore right through, and flats, a socket, a slot or lobes on or in the head.
- The key is an assumption: as wide as the head, straight, 75 mm long. The reply says so, and what was not measured. The check
  stops after about 3 s and never makes the move fail.
- `invoke.Quick` reads COM members without the type library: 1 ms each, against 4 to 8 ms for a late-bound proxy.

Measured on Solid Edge 2026: right on 39 moves of a 94-part machine; 0.4 to 1.8 s more per move there, 2 to 3.5 s on a machine
of 5,598 parts, where the time can run out before the screws are measured. The reply then says so.

Not covered: room to swing the key, nuts, carriage bolts, screws without a head or without a drive in the model, screws made of
several solids, and heads wider than 80 mm.

Files: `backends/screws.py` (new), `invoke.py`, `placement_undo.py`, `assembly/_transforms.py`, `tools/assembly.py`.

### A mirror goes by the feature

- `create_mirror`, method `basic`: a step of the part's history is mirrored by a new step, a directly made shape by a direct
  change. The reply says which (`made_as`) and how to take it back (`undo`). `allow_mode_switch` is gone: it left a part with
  history in the synchronous view, where it shows no shape.
- Refused with nothing changed, each with what to do instead: the whole body of an imported part, a direct shape while the part
  is in ordered mode, a step while the part is in synchronous mode, and a cut that meets no material at the mirrored place.

Measured on Solid Edge 2026, 44 checks: a boss, a hole and a pocket across planes 1 to 3 on a part with history, a synchronous
part and an imported part, exact in volume and place; the mirrored steps follow later sizes; saved, reopened and undone.

Not covered: a round or a chamfer alone; the thin wall question of the cut tools is not asked for a mirrored cut; a boss mirrored
to a place beside the part becomes a lump of its own; a direct boss mirrored over a hole fills it; sheet metal is not tested.

Files: `features/_misc.py`, `features/_primitives.py`, `features/_base.py`, `tools/features/_misc.py`.

## 2026-12-28

### A part from a 2D drawing: read the drawing, then compare the part with it

- `query_sheet`, type `part_views`: an open draft (native, or an imported DWG or DXF) as views of a part. Each view is named
  where its place makes that safe (first or third angle from the note or the projection symbol), at true size proven by the
  dimensions, in the axes of the part. Closed outlines are ready for `draw_profile`; circles, hidden lines, dimensions and notes
  follow. Borders, dimension lines, centre lines and copies of a line are left out and counted. `view` gives one view.
  What is not safe is said: a view without a name, an angle or a scale the drawing does not tell.
- `query_body`, property `against_drawing`: compares the active part with the open drawing, line by line in every view, with
  `tolerance` (0.2 mm). Names the lines that are missing, the edges in sight that are too many, and wrong sizes, in the axes of
  the part. The part may stand anywhere and be turned; a mirror image is told. Read-only.

Not covered: sections and details, more than 3,000 lines on a sheet, more than 3,000 edges, the outline of spheres and free
form faces, a scan, and assemblies. A hidden edge that the drawing does not show is not counted as a fault.

### Sizes the drawing does not give

- `part_views` and `against_drawing` answer `not_dimensioned_mm`: the places along x, y and z and the diameters and radii that
  no dimension or round note (R5, Ø12) gives, so that were measured from a line. A linear dimension ties two places
  together; what is not tied to the corner of the part is listed. Mirrored places count as given. `tell_the_user` asks to name
  them. Not for a native draft whose views Solid Edge made from a model.

### Several outlines in one sketch

- `create_extrude`, `create_extrude_symmetric`, `create_extruded_cutout` (finite, through all, through next, from to) take a
  sketch with several closed outlines, side by side or one inside the other. Solid Edge 2026 builds nothing from one Profile
  with two loops of lines or arcs, so each loop gets its own Profile just before the feature. A sketch with dimensions,
  ellipses or free curves is left as it is.
- When a feature that built nothing is deleted, its sketch goes too: the error now says so, and the sketch is forgotten.

Found, not changed: `query_body`, property `facet_data`, answers E_INVALIDARG on Solid Edge 2026 for every part tried. The
same call through `invoke_method` works (used here).

Files: `backends/drawing_lines.py`, `drawing_check.py`, `sketch_loops.py`, `export/_read_drawing.py`,
`query/_against_drawing.py` (all new), `sketching.py`, `invoke.py`, `features/_extrude.py`, `_cutout.py`, `_base.py`.

## 2026-12-27

### Where a cut starts, more cuts checked, and nested parts moved

- `create_primitive_cutout` and `create_primitive` (box_two_points, cylinder, sphere) start at the height they are given.
  Solid Edge drops x, y, z onto the plane it gets and starts there, so the server puts a plane at that height and deletes it
  after. x, y, z are a point of the part on every plane, not the plane's own x and y (measured on Top, Right and Front).
  A box cut with no depth and a minus `height` are refused. box_center and box_three_points still start on the plane.
- The wall check also looks at `create_extruded_cutout` (`finite`, `through_all` and their multi-body forms), a box and a
  ball cut, and `face_operation`, type `move` (a flat face moved in, or a hole moved), and at the wall before the start of
  a cut. `allow_thin_wall` goes on, as before. A sketch, box or ball that runs out at a side is no question: a slot or a
  step is often meant to.
- `transform_component` and `rotate_component` take `path`: a part inside a subassembly, at any depth, in the axes of the
  top assembly. The place belongs to the file of that subassembly, so the part moves in every copy of it; `also_moved`
  names them. undo_redo puts it back.

A flat face that is moved takes its mirror image across a base plane along (live rules), so a wall between the two is counted
from both sides. They can take other faces along too: the inner side of a tube went with the outer one, and the check
warned of a break-through that did not happen. So before `move` asks about a wall, the move is made on a copy of the part
(`SaveCopyAs` to the temp folder, opened without a window but as the active document, thrown away after), and the wall that is told was measured
there. A safe move and `only_this_face` make no copy.

Not covered: a revolved, swept, lofted, helical or normal cut, `through_next` and `from_to`, a sketch with an ellipse or a
free curve, a face that is turned, a wall that gets thin only because of other faces that the live rules take along, and
`delete_topology`. Until a hit works
at the top level only.

Files: `backends/cut_shapes.py` (new), `wall_trial.py` (new), `walls.py`, `arrange.py`, `constants.py`, `features/_primitives.py`,
`assembly/_transforms.py`, `tools/assembly.py`, `tools/_units.py`, `tools/features/_primitives.py`, `_cutout.py`, `_misc.py`.

### The wall a cut would leave

- `create_hole`, `create_primitive_cutout` (cylinder) and `face_operation`, type `resize_cylinder`, first work out the
  wall between the hole and every other face of the part, and the floor under a blind hole. Under 1 mm, or when the hole
  would break into another face, nothing is cut: the reply is a question for the user, with `wall_left` and what the wall
  is next to. `face_operation`, type `hollow`, asks the same for a wall under 1 mm.
- `allow_thin_wall`: go on; for when the user said so.

Why: Solid Edge makes such a cut without a word, and an assistant told its user about the thin wall only after the cut
(5 of 6 chats). Not checked: a hole that comes out through the same face it is close to.

Files: `backends/walls.py` (new), `tools/features/_holes.py`, `_primitives.py`, `_misc.py`.

### Measuring inactive parts

- `measure`, types `gap` and `watch`, and `transform_component`, method `move_until_hit` (and turning until a hit), make
  the parts active that Solid Edge has to measure, and name them in `activated`. Only the top-level parts or subassemblies
  that are measured, never the whole machine. They stay active: of a subassembly it can not be read what it was.

Why: big assemblies are often saved with their parts inactive, and `MinimumDistance` answers E_FAIL for those. The gap was
an error, and a part that was moved until it hits went 1,500 mm through its neighbours with `no_hit` (Solid Edge 2026,
a subassembly of a press brake with 182 parts). The clash check, the face list and the search by name work without this.

Files: `backends/gaps.py`.

### A part inside a subassembly

- `query_component`, property `find` with `name`: looks for the user's words at every level and gives per file its
  `file_path`, how often it is placed and the `paths` (as measure, select_set and bounding_box take them). Nothing found:
  it says so for all levels, with the `closest` names. Out of time (120 s, or 90 % of the
  time one call may take): it says that it did not see everything.
- Property `copies`: the 20 part files that are placed most often, counted at every level.
- Property `list` names the parts that the subassemblies hold (`parts_inside`), or counts them when they are more than 40
  names. It may take 3 s for that; after that it only points to `find`.
- A member of a family of assemblies (`track.asm!2200mm track`) is walked too; its parts were left out before.

Why: asked for "the overender shaft", which sits in a subassembly, the agent answered 3 of 3 times that there is no such
part, because the list names the top level only and a part there had a similar name. Measured on Solid Edge 2026: 96 placed
parts and subassemblies 1.3 s, 6,067 of them 40 s.

Files: `backends/find_parts.py` (new), `arrange.py`, `assembly/_query.py`, `tools/assembly.py`.

### Which end of a turned part

- `query_body`, property `faces`, says when the part sits turned in the open assembly (`turned_in`), what its axes are
  there ("+Z of the part is BOTTOM (-Z)"), and for each flat face the `side` where it looks in the assembly.

Why: "longer at the bottom" moved the wrong end first in 14 of 15 trial chats, because the bracket is upside down in the
machine and the faces are listed in the axes of the part. Limits: only when the assembly is open beside the part; a part
that is placed more than once and turned in different ways gets the axes of each place and no `side`; when the walk
through the assembly takes more than 5 s the reply says that it was not found out.

Files: `backends/turned.py` (new), `arrange.py`, `query/_brep.py`, `tools/query.py`.

### The fit after a change

- `measure`, type `gap`, with `path_a` and `face_id_a` of a flat face and no `path_b`: the room straight in front of
  that face, and the first part there. The closest gap of two parts cannot give it: a bracket that stands on a plate
  has gap 0 to it, while its foot has 6.35 mm to a pad of the same plate.
- `query_component`, property `interference`, says that it finds overlaps only, and names that measurement.
- The check of one component names all other components instead of "against all other": on a machine with 5,598 parts
  Solid Edge 2026 answered that with a status outside its own list. In an assembly above 1,000 parts a
  subassembly with more than 200 parts is not checked: it would block Solid Edge for many minutes.
- `transform_component` says after a move that the fit is not checked yet, and how to check it.
- `manage_component` replace and `query_component`, property `bounding_box`, give the size of a turned part itself
  (`old_size`, `new_size`, `own_size`), not of the box around it: a 25.4 mm shaft was told as 30.4 mm.

Why: in trial chats "no new clash" was told as "it still fits" with 1.35 mm left (3 of 3), and a slide moved into a
cylinder was told as done (2 of 5). Limits: flat faces only; it looks along the face's own direction; a part that
the face is already in is named in `overlaps`, not measured.

Files: `backends/room.py` (new), `measuring.py`, `arrange.py`, `comutil.py`, `assembly/_query.py`,
`tools/assembly.py`, `tools/query.py`, `tools/_units.py`.

### Angle, centre distance, watched limits, goal seek

New types and an action on existing tools (the tool count stays 122):

- `measure`, type `gap`, between two faces also gives the angle, the real corner where they meet, the distance of
  two parallel faces, and the distance between hole centres or from a hole centre to a wall. In parts and
  assemblies, also for parts inside subassemblies.
- `measure`, types `watch`, `watches`, `unwatch`: a limit on a gap, centre distance, angle, volume, weight or named
  size. Each later change measures it again, and its reply says when a limit breaks. Watches last until the file
  closes and are not saved in it.
- `manage_variable`, action `goal_seek`: changes one named size, or moves one flat face of an imported part, until a
  volume, weight, gap, centre distance or angle is the target. When it cannot be reached, everything is put back.

Solid Edge's own sensors and `GoalSeek` are not used; `backends/measuring.py` says why, with the measurements.
Limits: angles and centres need flat faces or cylinders, by face id (no edges); goal seek works in one open part.

Fixed: when Solid Edge refused a face move, it could take earlier unsaved face moves back too, without a word. They
are made again now, or the error says that they are lost.

Fixed: `query_body`, property `user_physical_properties`, gave the weight in steel whatever the part's material was.

Files: `backends/measuring.py` (new), `sync_edits.py`, `gaps.py`, `documents.py`, `tools/_registry.py`.

### Variants: SolidWorks configurations, family of parts, family of assemblies

New actions on `manage_variable` (the tool count stays 122):

- `variants` lists the variants of the open file, and the configurations the SolidWorks file of the same name
  beside it holds: how many parts each leaves out, hides or moves, and which SolidWorks had not rebuilt.
- `solidworks_variants` makes those that differ as variants of the assembly.
- `variant_add`, `variant_use`, `variant_delete`, `variant_files`: on a part with sizes a family of parts, on an
  assembly a family of assemblies. What is moved, hidden or left out belongs to the active variant.
- `variant_sizes` makes one part file per length from an imported part, which has no sizes to drive.

Solid Edge 2026 imports only the configuration that was last saved in SolidWorks. The others are read from the
file itself (`backends/solidworks_file.py`): SolidWorks 2015 and newer, assemblies. Limits: a configuration that
SolidWorks had not rebuilt can hold old places; another size of a part is named, not made; the sizes of a
SolidWorks part file are listed by name only.

Also: a drawing of a family shows the active variant, and names and paths no longer end in `!Master`.

Files: `backends/variants.py` and `backends/solidworks_file.py` (new), `comutil.py`, `invoke.py`.

## 2026-12-26

### Drawings: views that fit, sections, hole table, break lines

`manage_sheet` `create_drawing` put the views on fixed spots at 1:1, with the views over each other and off
the sheet. It now measures them, takes the largest standard scale that fits and puts them in line. New, in
tools that were there (the tool count stays 122):

- `add_drawing_view`: `model` (any orientation or configuration), `section` that really cuts, `broken_out`.
  Without x, y and scale a view goes in line with its parent or to a free spot. Every reply gives the box on
  the sheet and says `off_sheet` or `overlaps`. The types `part`, `assembly`, `assembly_ex` and `with_config`
  still work and are the same as `model`; `auxiliary` is the same as `projected`.
- `create_table`: `hole_table`, for a view of one part; `parts_list` replies with its rows and with the rows
  that got no balloon. A table goes to a free spot, or to a new sheet when there is none.
- `manage_drawing_view`: `break` and `unbreak`. `add_dimension_annotation`: `overall`, and `direction`.
- `query_sheet`: `views` (now the default) and `holes`. `export_file`: `dwg`; `pdf` holds all sheets and
  names views that are older than the model. `manage_annotation_data` `get_pmi` gives the dimension values.

Wrong before, on Solid Edge 2026:

- `save_document`, `close_document` and `save_copy_as` used the document that was opened last by a tool. After
  `create_drawing` that was the model: a save under a .dft name wrote the model there. They now ask Solid Edge.
- Three copies of the orientation table gave another view than the one asked for.
- A linear dimension on a view at another scale than 1:1 measured between two wrong points, and an ordinate
  dimension always measured 0.
- `add_section_cut` made an empty view: no line was drawn.
- The sheet count and sheet index counted the background sheets.
- A picture of a drawing was an error: the window of a drawing has no `View`.

Limits: a hole table is made for a part, not for an assembly. A section was one straight line right across
until 30 Dec 2026. The
drawing has to be saved before a PDF, because the title block prints an error until then. Solid Edge can not
open a SolidWorks drawing (.slddrw).

Files: `backends/export/_sheet_layout.py` and `_tables.py` (new), `_drawing.py`, `_views.py`, `_locate.py`,
`_annotations.py`, `_file_export.py`, `_draft.py`, `backends/documents.py`, `tools/export.py`. Tests:
`tests/unit/test_drawing_layout.py`.

### Change the shape of an imported part: `delete_topology`, `face_operation`, `add_body`

New: `delete_topology` type `region` (the whole boss, rib, pocket or hole that one face belongs to) and a
working type `faces`; `face_operation` types `replace` and `hollow`; `add_body` methods `unite`,
`subtract`, `intersect` and `scale`. The tool count stays the same. Facts behind it, on Solid Edge 2026
with parts from STEP and SolidWorks:

- A set of faces can be built: `Body.CreateCollection(1)`, then `Add`. The old texts said it could not.
  `Thinwalls.Add` with an array of two open faces opens only the first and says nothing.
- Every edit is an ordered feature, also on a synchronous body. In synchronous mode `DeleteFaces.Add`
  raises E_NOINTERFACE after it has done the edit, and the body box stays the old one. Deleting the
  feature is the undo, also after a save.
- A feature that cannot be built is still added, without an error. It is judged by its status and by the
  body, and deleted when it failed.
- `region` finds a shape that stands on one flat face or goes into it. A shape that runs out to a side
  is refused: its faces go in `face_ids`.
- `ScaleBodyFeatures.Add` needs `None` for its optional key point; it scales about the origin. A face
  below an ordered scale feature moves by the distance times the scale, so `face_operation` makes the
  part synchronous first.
- `Models.AddBodyFeature` replaces the active body: `add_body` `feature` took the user's part away. An
  empty body is now added first, with a name that is still free. A damaged file is an error and changes
  nothing. The new feature gets its own name, because Solid Edge can name it as the first body's.
- A body that was united with another one leaves a `Model` whose body cannot be read. The volume, box
  and face count of the replies, and `query_body` `check`, now pass over it. `delete_last` refuses on a
  part built from several bodies: the newest feature cannot be told there.
- After `subtract` the tool body stays in the part, and an export contains it.

`query_component` `list` now starts with a note when it leaves out the parts inside assemblies: in a
chat a base plate one level down was "not in the assembly", and another part was changed.

Left out: `Threads.Add` and `Blends.Add` refuse on an imported body. `SplitFaces` and
`DeleteFaces.AddNoHeal` add nothing or refuse. `create_shell` and `delete_faces_no_heal`, which no tool
used, are gone.

Files: `backends/shape_edits.py` (new), `backends/comutil.py`, `backends/sync_edits.py`,
`backends/volume_report.py`, `backends/body_check.py`, `backends/features/_base.py`,
`backends/features/_misc.py`, `backends/assembly/_query.py`, `tools/features/_misc.py`,
`tools/features/_rounds_chamfers.py`, `tools/_units.py`. Tests: `tests/unit/test_shape_edits.py`,
`tests/unit/test_assembly_query.py`.

### `sheet_metal_misc`: an imported part as sheet metal

`convert` only pressed a menu command and answered success. It now converts, and eight actions are
new: `undo_convert`, `flat_pattern`, `show_folded`, `resize_bend`, `unbend`, `rebend`,
`break_corner` and `tab`. `export_file` `flat_dxf` makes the flat pattern itself. The tool count stays
the same. The unused `thickness` is gone. Facts behind it, on Solid Edge 2026:

- `TransformToSynchronousSheetmetal` works on a part opened with the part template. Undo never takes
  it back, so a copy is made first and `undo_convert` puts it back, also after a save.
- It refuses a part with sharp folds or welded pads. It takes any flat block, however thick: the reply
  then says that it is one flat piece.
- `FlatPatternModel.Update` answers "up to date" after a bend got another radius and keeps the old
  size. So the flat pattern is always made anew. After the old one is deleted the folded model must
  be made active, or the new flat pattern is the folded part. From one of its two sides a part can lie
  at 45 degrees, with a larger cut size: the other side is tried then.
- `ResizeBends` in synchronous mode breaks an existing flat pattern and does nothing below ordered
  features. In ordered mode it leaves a feature that can be deleted.
- Wrong `BreakCorners.Add` calls are the likely cause of a state in which Solid Edge converts no STEP
  part until it is restarted. Every argument is checked first, and only free outside corners that
  the tool found are passed, one per call: with two in one call only one changed.
- `Tabs.AddTab` is right only in synchronous mode, and its undo does not work after a save.
- There is no rip: it works only on a box that still does not convert afterwards.

Files: `backends/sheet_parts.py` (new), `backends/sync_edits.py`, `backends/body_check.py`,
`backends/features/_sheet_metal.py`, `backends/export/_file_export.py`, `tools/features/_sheet_metal.py`,
`tools/export.py`, `tools/documents.py`, `tools/_units.py`. Tests: `tests/unit/test_sheet_parts.py`.

### `import_file` works, says what came in, and has `open_as`

It failed on every foreign file. Facts behind the fix, on Solid Edge 2026 with clean files:

- `Documents.Open` answers E_FAIL for STEP, IGES, Parasolid, JT, ACIS, STL, 3MF, DXF, DWG and
  SolidWorks. `Documents.OpenWithTemplate` with the default template opens all but 3MF and a SolidWorks
  drawing, which stay an error. Solid Edge's own files still open with `Open`.
- With a damaged file, or a DXF as a part, `OpenWithTemplate` opens an empty document and raises
  nothing. As an assembly, a damaged STEP file even gives one placed part, with no body in it. So the
  tool looks for a body or a drawing; an empty document is closed again and is an error.
- `open_as`: `auto` (default), `part`, `sheet_metal`, `assembly`, `draft`. `auto` takes DXF/DWG as a
  drawing, `.sldasm` and a STEP file with `NEXT_ASSEMBLY_USAGE_OCCURRENCE` as an assembly, and the
  rest as a part. As a part, an assembly is merged into one body without a word, so for the formats
  that do not say it themselves the reply has a `note`.
- The reply has `body_count`, `solid`, `face_count`, `size_mm`, `volume_mm3` (only for a solid), or
  `component_count`, or `drawing_objects`. The size comes from `GetExactRange`: `GetRange` is
  0.01 mm too big on a STEP import.
- The part files of an imported assembly are written beside the file and stay after a save. Solid Edge
  does not write over a file of the same name: it adds `_0`.
- A JT assembly can be only an index, with its parts in a folder of the same name beside it. Without
  that folder nothing comes in.

Files: `backends/documents.py`, `backends/constants.py`, `tools/documents.py`. Tests:
`tests/unit/test_export_misc.py` (`TestImportFile`).

## 2026-12-25

### `query_body` property `check`, and `face_operation` type `repair_body`

Is an imported part one sound solid, where is it faulty, and can Solid Edge repair it? Folded into
tools that exist: the tool count stays the same. Facts behind it, on Solid Edge 2026 with exports
of `fixed plate` damaged on purpose (a changed number or a face taken out of the file):

- `Model.GetFaultsOfBody` finds a wall that does not fit its edges (0.2 and 0.01 mm) and a hole
  that crosses the side of the plate. For a part with a missing side it finds nothing: that comes
  in as surfaces, with a wrong volume. So `check` also asks whether there is a solid at all, and
  names the faces around the gap.
- `HealAndOptimizeBodyEx` with heal alone changes nothing. Heal, optimize and clean together
  repair the walls, one of them only in a second pass, so up to 3 passes run. They cannot repair
  the hole across the side or the missing face, and Solid Edge raises no error for it.
- So `repair_body` checks again. With no fault less than before it takes everything back and
  answers an error; `faults_left` is 0 only when the part is sound. A sound part is not touched.
- `undo_redo` takes a repair back in order with the face edits. After a save Solid Edge cannot:
  the reply then says so and names a copy from before the repair. It sits beside
  the part, or in the temp folder when the part was never saved; a failed repair deletes it.
- A resize after a repair, and a part that is no longer a solid after it, are handled and tested.
- Every fault and every gap has `where`: what it is (a hole with its diameter, a flat face), on which
  side of the part, and its centre in mm. Face ids alone meant nothing to the user.
- After a repair `sizes_changed` names each round face with a new size (old and new diameter) and
  `faces_moved` every other face that moved more than 0.01 mm. When a hole no longer matches its
  twins, the reply names the call that makes it equal again. It never does that by itself.
- Thin faces and short edges are listed apart. Sound parts of the sample have them (0.07 mm), and
  the repair leaves them.
- The fault codes are documented nowhere; three are put into words, the others are given as they are.

Files: `backends/body_check.py`, `backends/face_places.py`, `backends/sync_edits.py`, `backends/query/_brep.py`,
`backends/features/_misc.py`, `tools/query.py`, `tools/features/_misc.py`. Tests:
`tests/unit/test_body_check.py`, `tests/unit/test_face_places.py`.

### `face_operation` type `resize_cylinder`: `all_equal` sizes all equal holes in one call

Facts behind it, on Solid Edge 2026 with parts translated from SolidWorks:

- The live rules do not keep equal holes together. They take along only what mirrors the picked
  face across a base plane of the part: 2 of 16 equal holes on `slide plate`, 1 with the rules off.
- `SyncRadiate` refuses all 16 faces in one call ("cannot be made"). So with `all_equal=true` the
  tool goes through the holes one after another and reads every radius back after each one.
- Equal radius is not enough: the sample frame has dozens of rounded corners of one radius. Only
  faces that go all the way round count, alone or with others on the same axis, and only holes
  for a hole (shafts for a shaft). The rest is named in `equal_faces_not_changed`.
- No feature is made, so one hole can still be sized alone afterwards. One undo takes all back.
- 16 holes take 16 s, 8 holes in the large frame 20 s. After 300 s no new hole is started and the
  reply says to call again.

The advice to cut a bigger hole at the same centre is gone from the refusal for found holes. After
`find_holes` such a cut takes the pattern apart and fills its other holes (16 became 12 and the
new one). Without `find_holes` it works, so it stays in the refusal for a plain face.

Files: `backends/sync_edits.py`, `backends/features/_misc.py`, `tools/features/_misc.py`. Tests:
`tests/unit/test_sync_edits.py`, `tests/unit/test_tools_features.py`.

### `manage_feature`: `feature_name` picks the feature

`delete`, `suppress`, `unsuppress`, `reorder` and `rename` took a `feature_name` and did not read
it. They used `index`, whose default was 0. So "delete Hole_1" on an imported part deleted
`BodyFeature_1`, the whole body. Now:

- `feature_name` picks the feature and wins over `index`. There is no default feature any more:
  an unknown or missing one changes nothing, and the error lists the names (`available_features`).
- An imported body is deleted only with `delete_body=true`.
- `delete` reads the tree again. `also_removed` names features that Solid Edge took away too:
  deleting a found hole also deletes the pattern that repeats it.
- Solid Edge 2026 refuses `suppress` on a synchronous part (0x80004021), by name and by index.

Files: `backends/features/_base.py`, `tools/features/_misc.py`. Tests:
`tests/unit/test_features_index.py`, `tests/unit/test_dead_feature_cleanup.py`.

### `face_operation` type `find_holes`, and sizing the holes it found

`Holes.RecognizeAndCreateHoleGroups` and `Patterns.RecognizeAndCreatePatterns` find the holes
of an imported part. The reply lists them by size and pattern with their face ids. Folded into
`face_operation`, like the two below into tools that exist: the tool count stays the same.
Facts behind it, on Solid Edge 2026 with parts translated from SolidWorks:

- The shape and the face ids stay. Deleting a found `Hole_` feature fills the hole.
- Solid Edge refuses `SyncRadiate` on such a hole, so `resize_cylinder` sets
  `Hole.HoleData.HoleDiameter` and reads every radius back. This also makes a hole from
  `create_hole` method `sync` resizable; it was refused before.
- Equal found holes change together (16 of 16, 8 of 8). `only_this_face` on one of them is
  refused: a new HoleData on one hole changed its label and not its shape.
- The copies in a pattern get new face ids. The reply gives the new id, and the undo record
  follows it. Equal holes that did not change are named in `equal_faces_not_changed`.
- `Pattern.NumberOfOccurrences` is not the number of holes (22 for 8), so holes are counted by
  their faces. One hole of eight did not say its radius after a resize (E_FAIL); it is then
  measured from two points and normals on the face.

### `measure` type `gap`

`MinimumDistance` between two placed parts, subassemblies or faces, by path. A part inside a
subassembly is given as `SubOccurrence.Reference`; checked three levels down in a turned and
moved assembly. `ThisAsOccurrence` was 0.56 mm off.

### `transform_component` method `move_until_hit`

A straight move that stops at the first part it touches, on the gap above; one undo puts it
back. Not `DragComponentTranslation`: that looks only at the end position (a pin went through
a 20 mm block) and moved twice the distance on a hit. Limits: no turning, no relations. Parts
that touch at the start have gap 0 all along, so they are checked for a clash at even steps
(`checked_every` in the reply). Parts that overlap at the start are listed and not checked.
`ignore` leaves out components, such as the moving part's own screws. On the 86-part sample
the motor slide goes 152.4 mm to the cylinder.

Files: `backends/gaps.py` (new), `backends/sync_edits.py`, `backends/comutil.py`,
`backends/query/_physical_props.py`, `backends/assembly/_transforms.py`, `tools/query.py`,
`tools/assembly.py`, `tools/features/_misc.py`.

## 2026-12-24

### Tools run off the server's event loop

FastMCP runs a plain tool function on its event loop. One long Solid Edge step then blocked
the server: no other request was read, so `manage_dialog` (made to answer during a stuck
step) could not answer, and when a client gave up on a waiting request the server ended with
`BrokenResourceError` ("Connection closed" for the client). Every tool and resource is now
awaited on a worker thread (`_off_the_loop` in `tools/_registry.py`). COM work still runs one
call at a time on the one COM thread.

FastMCP's background task worker is off (`QuietFastMCP` in `server.py`); no tool uses it. It
wakes about 200 times a second and competed with the COM thread for the Python lock. Measured
on Solid Edge 2026, tree of 6,067 parts: 33 to 36 s with tools on the event loop, over 60 s
(cut off) with tools off it and the worker on, 34 to 40 s with the worker off.

### `solid_edge_process` — watch and restart a Solid Edge that stopped

New tool, for an app that keeps Solid Edge running for its users. It uses no COM
thread, so it answers while a call hangs. Facts behind it, seen on Solid Edge 2026:

- After a crash `Edge.exe` can stay alive with no window and still answer simple COM
  questions, so `check` reports `running` and `window` apart, and `restart` ends what is
  left before it starts a new one. The crashing call answers 0x80010105.
- A COM call on a frozen Solid Edge returns only when the process is ended.
- `work_seconds` (processor time of Solid Edge, the processes it started and the COM
  thread) stands still when it is frozen and grows when it is only slow.
- `restart` starts `Edge.exe` itself (13 to 16 s) with the user's full environment: an MCP
  client may give this server only a few variables.
- 0x8001010A and 0x80010001 mean busy, and no longer count as "disconnected".
- `open_document` answers `read_only`: a file a crashed Solid Edge still holds opens so.

`restart` ran on a live Solid Edge 2026: running again 18 to 31 s after the end. Files: `backends/process.py` (new), `backends/connection.py`,
`backends/com_thread.py`, `backends/errors.py`, `tools/connection.py`.

## 2026-12-17

### `query_component` property `interference` — the clash check works

It used to answer "not reachable through COM automation". It is reachable:
`AssemblyDocument.CheckInterference` only refuses the argument types pywin32 guesses.
Called through `IDispatch.InvokeTypes` with a type per parameter
(`backends/invoke.py`, new) it answers in 0.3 s for an 86-part assembly (Solid Edge 2026).

- No `component_index`: every top-level component against every other
  (`seInterferenceComparisonSet1vsItself`). With one: that component against all others.
- Reply: `status` (`no_interference` / `interference`), `analysis` (Solid Edge's own
  status by name), `count`, and `clashes`: `component_a`, `component_b` and, when Solid
  Edge's report names the same two parts, `volume_mm3`. The volume comes from a second
  call that writes Solid Edge's text report to a temporary file; when that fails, or the
  report is not in English or not in mm^3, the clashes are listed without a volume.
- A part inside a subassembly comes back as a Reference; its name is read from
  `Reference.Object`.
- Verified live: a shaft moved 5 mm into its neighbours went from 0 to 3 clashes and back
  to 0. The imported SolidWorks sample has 17 on its own: 16 of 352.3 mm3 between screws
  and `fixed plate`, and one other. The thread options of `CheckInterference` and
  `CheckInterference2` are accepted and change nothing on imported parts, so the tool does
  not offer them. Corrected on 2026-12-25: this said that the 16 are screws in threaded
  holes. `fixed plate` has no holes there; why they overlap is not known.
- Not reachable: the "confirmed" flags (argument 13) and the clash bodies (argument 14)
  answer E_INVALIDARG in every shape tried. Neither is needed.

### `face_operation` type `resize_cylinder` — a new diameter for a shaft or a hole

`radius` is the new radius of the round face. `Model.SyncRadiate` does it, again through
`InvokeTypes` (all eight parameters typed; four give a type mismatch).

- Verified live on parts translated from SolidWorks: a shaft 25.4 -> 30.0 mm and
  25.4 -> 20.8 mm (length kept, still 3 faces, volume as the maths says), a bore and a
  bolt hole made bigger. Each held after save, close and reopen.
- **The body is made synchronous first, always.** On a body that is still ordered
  SyncRadiate does not raise: Solid Edge shows a modal "The requested modification cannot
  be made." box and the call waits until somebody clicks OK (522 s in the probe), then
  returns with nothing changed. So `ensure_synchronous` moves every ordered feature and
  sets `ModelingMode`, the call runs under `dismiss_informational_dialog` for exactly that
  box, and the radius is read back: a radius that did not change is an error.
- **Live rules.** With the rules on, equal faces change together (one bolt-hole face
  asked, 4 of 4 changed); `only_this_face=true` changes one. A hole can be made of two
  half-round faces, so "only this face" can leave it out of round. The reply says
  `faces_changed` and `face_ids_changed`.
- Leaves no feature; `undo_redo` makes the opposite change, like a face move.
- `query_body` property `faces` now gives a round face its `radius` (mm), so the caller
  knows what the resize starts from. A reply with `status: "unchanged"` (the radius asked
  for is the radius it has) no longer carries a `volume_warning`.
- Checked through the MCP server on Solid Edge 2026 after the build: clash check 17 of 17
  with volumes in 1.9 s; an ordered shaft resized in 1.4 s with no message box; undo,
  redo, save and reopen exact; 4 of 4 equal holes with the rules on, 1 with
  `only_this_face`.

Files: `backends/invoke.py` (new), `backends/sync_edits.py`, `backends/assembly/_query.py`,
`backends/features/_misc.py`, `tools/features/_misc.py`, `tools/assembly.py`,
`tools/_units.py`. Tests: `tests/unit/test_sync_edits.py`,
`tests/unit/test_assembly_query.py`, `tests/unit/test_tools_features.py`.

## 2026-12-15

### `face_operation` — synchronous edits on a part without history

A part that came from another CAD system opens as one body with no feature history. Solid
Edge's synchronous technology can still edit it, and `face_operation` now reaches that:

- `type="move"`: `Model.SyncLinearMove` moves one face by `distance` mm along
  `direction_x/y/z`, or along the face's own outward normal when no direction is given.
  The faces next to it extend or trim, so a shaft gets longer, a plate wider, a hole moves.
- `type="rotate_about_axis"`: `Model.SyncRotate` turns one face by `angle` degrees about
  the axis through two points.
- `type="resize_round"`: `ResizeRounds.Add` gives the round on a face a new radius.
- `type="make_synchronous"`: `PartDocument.MoveToSynchronous` on the ordered features of
  the first body. The three above call it themselves when Solid Edge refuses the edit on a
  body that is still ordered, and say so with `made_synchronous: true`.

Pick the face by `face_index`, or by `face_id`, which stays the same after an edit (a face
index can change). `query_body(property="faces")` now also gives each face's `id`, its box
(`min`, `max`) and, for a flat face, its `normal`, so a caller can choose "the end face at
the largest x" without a ray.

Found on Solid Edge 2026, and built in:

- **Undo.** `doc.Undo()` and Edit Undo do nothing after a face move or turn, and neither
  leaves a feature in the tree. The server keeps its own record per document and
  `undo_redo` makes the opposite move (`backends/sync_edits.py`). A resized round does
  leave a feature; deleting that feature undoes it.
- **Live rules.** By default Solid Edge keeps symmetric and equal faces together: move one
  of four equal holes and all four move. `only_this_face=true` calls
  `SuspendLiveRules(True)` for the one edit and always `SuspendLiveRules(False)` after it,
  because the switch otherwise stays on for the whole Solid Edge session.
- **Sign of the distance.** `SyncLinearMove` ignores a minus distance (-10 mm moved the
  face +10 mm), so a minus distance is sent as a plus distance the other way.
- **`Face.GetRange`** takes two 3-element buffers; one 6-element buffer gives
  DISP_E_TYPEMISMATCH.
- **Already synchronous.** `MoveToSynchronous` answers E_INVALIDARG for a body that is
  synchronous already, and nothing tells the two cases apart, so `make_synchronous`
  replies `not_converted` with the reason instead of an error.
- **Face ids and reopen.** A face id held across save, close and reopen no longer named
  the same face. Read the faces again after opening a part.
- **Stale faces.** A face object is dead after any edit, so every try looks the face up
  again.

### `manage_feature` action `delete_last`

Deletes the newest feature and refuses to delete the first one. On an imported part the
first feature is the whole body, so a caller can take back its last hole, cut, round or
filled hole without ever being able to delete the part itself by a wrong index.

Not in this change: changing the diameter of a cylinder or hole (`FaceOffsets.Add`,
`ResizeHoles.Add` and a cylinder-face move did not do it), and deleting arbitrary faces.

Files: `backends/sync_edits.py` (new), `backends/features/_misc.py`,
`backends/documents.py`, `backends/query/_brep.py`, `tools/features/_misc.py`,
`tools/_units.py`. Tests: `tests/unit/test_sync_edits.py`, `tests/unit/test_tools_features.py`.

## 2026-12-14

### `query_component` property `tree` — fast walk with a time limit

On a real 1,200-part assembly the old walk ran for more than two minutes. Now:

- It stops after 60 s. A node it did not finish carries `more` (direct children
  not read); the reply carries `complete: false`, `nodes_read` and, when top-level
  items were left, `more`.
- Parts (`.par`/`.psm` names) are not asked for children.
- Top-level nodes keep `file`, `visible`, `suppressed`. The top two levels carry
  their range box `min`/`max` (mm, assembly coordinates). Deeper nodes carry
  `name` and `children` only.

### `select_set` — select an assembly component by its place in the tree

`select_set` action `add` takes `object_type: "occurrence"` and `path`, 0-based
indexes from the top level down as in the `tree` (`[2, 0]` = first child of the
third top-level item). Solid Edge then shows that component highlighted.
Without `path`, `index` names a top-level occurrence.

## 2026-12-02

### `draw_profile` — a whole outline in one call (tool 120)

`draw` adds one sketch element per call. `draw_profile` takes a start point and an
ordered list of segments and draws the connected chain in a single call:

```json
{"start": [0, 0], "units": "mm", "segments": [
  {"to": [40, 0]},
  {"to": [40, 20]},
  {"to": [0, 20], "through": [20, 30]}
]}
```

- `{"to": [x, y]}` line; `{"to", "through"}` arc through a point;
  `{"to", "center", "ccw"}` arc about a centre (counter-clockwise by default).
- `closed` (default true) joins the last point back to the start.
- Coordinates are mm (since 2026-12-03, like every other tool; `units` is kept only so
  that earlier calls still work and accepts `mm` alone).
- The path is validated completely first: a bad segment draws nothing.
- A closed loop is turned counter-clockwise (`reversed_to_ccw` in the reply) because a
  cutout from a clockwise loop removed the outside of the profile instead of the inside
  on Solid Edge 2026. `winding="as_given"` keeps the order.
- The reply gives element counts, the winding and `enclosed_area_mm2`.

Files: `backends/profile_path.py` (geometry, no COM), `SketchManager.draw_profile`,
`tools/sketching.py`.

### Volume in every feature reply

Feature tools that change the solid now add `volume_before_mm3`, `volume_mm3` and `volume_change_mm3` to a
successful reply, and a `volume_warning` when the change contradicts the feature:
nothing changed, a protrusion removed material, a cutout added material, or a cutout
removed more than half of the body (an inverted cut). `create_extrude(operation="Cut")`
is judged as a removal. Construction surfaces and reference planes carry no report.

Files: `backends/volume_report.py`, `tools/_registry.py` (`register_tool(volume=...)`),
`tools/features/__init__.py`.

### Symmetric cutouts

`create_extruded_cutout` accepts `direction="Symmetric"` for the two methods where it was
verified on Solid Edge 2026 (226.00.10.03), and `create_extrude(operation="Cut",
direction="Symmetric")` no longer refuses:

| method | PlaneSide passed | effect |
|---|---|---|
| `finite` | `igSymmetric` (3) | centred on the sketch plane; `distance` is the TOTAL depth |
| `through_all` | `igBoth` (6) | through everything on both sides |

The two values are not interchangeable: `igSymmetric` on a through-all cut and `igBoth`
on a finite cut each return success and remove nothing. Measured on a 40 mm block with a
2 x 2 mm profile on its mid-plane: finite 20 mm symmetric removed 80 mm3, and a one-sided
through-all cut on each side afterwards removed 40 mm3 more, so the 20 mm was centred;
through-all with `igBoth` removed 160 mm3, with `igSymmetric` 0. `Symmetric` with any
other cutout method is refused. Before this, a cut from a mid-plane sketch needed the
profile drawn twice and two cutouts (Normal, then Reverse).

Files: `backends/features/_cutout.py`, `backends/features/_extrude.py`,
`tools/features/_cutout.py`, `tools/features/_extrude.py`.

### Call time limit and `manage_dialog` (tool 121)

A COM call that Solid Edge does not answer used to block the server for ever: Solid Edge
has one UI thread, a modal dialog holds it, and the server has one COM thread.

- Every call now has a time limit: 120 s, or `SOLIDEDGE_MCP_CALL_TIMEOUT` seconds
  (0 or less turns it off). A COM call cannot be cancelled, so the limit ends the wait,
  not the call. The reply is an error with `timed_out`, `busy_with` (the call), the
  `dialogs` Solid Edge has open (title, text, buttons, read with Win32, no COM) and
  what to do next.
- While that call is still running, further calls are refused at once (`busy`) instead of
  queueing behind it. They are accepted again as soon as it finishes.
- `manage_dialog` runs off the COM thread, so it answers while Solid Edge is stuck:
  `list` shows Solid Edge's dialogs and the stuck call; `click` presses a button by its
  caption. It only touches dialogs of the Solid Edge process it connected to (the process
  id is remembered at connect time).

Files: `backends/com_thread.py`, `backends/dialogs.py`, `backends/connection.py`,
`tools/connection.py`, `tools/_registry.py` (`register_tool(com=False)`).

### Bounding box in feature replies, and which way "Normal" goes

Feature replies that carry the volume also carry `bbox_mm` (`[[min x, y, z], [max x, y,
z]]`) and, when the box moved, `bbox_change_mm` per corner. The volume cannot show that a
feature went to the wrong side of its sketch plane; the box does.

`query_body(property="spatial_context")` now gives each base plane an `extrude_normal`:
the direction `direction="Normal"` really travels. Measured: Top +Z, Right +X, Front -Y
(the Front plane's geometric `normal` is +Y, which is what the map used to imply).

Files: `backends/volume_report.py`, `tools/_registry.py`, `backends/query/_spatial.py`.

### Features that built nothing are removed

The existing check turns a feature call that changed nothing into an error, but the call
had still added a feature to the tree. That feature is now deleted and named in
`removed_features`. Measured: a cutout whose profile lies outside the body returned the
error with `removed_features: ["ExtrudedCutout_1"]` and the tree was as before.

File: `backends/features/_base.py`.

### What a clockwise cut loop does

Measured with `winding="as_given"`: a clockwise loop INVERTS a through-all cut, one-sided
or symmetric: it kept the 2 x 2 mm profile and removed the rest of the block (480 of
500 mm3, and 1248 of 1300 mm3). The reply carried the "more than half of the body was
removed" warning both times. `draw_profile` turns loops counter-clockwise by default, so
this only happens when that is switched off or the loop is drawn element by element.

### Tests

`tests/conftest.py` installs inert stand-ins for pywin32 where it is missing, so the
unit suite runs off Windows (58 tests that need real pywin32 still fail there, as they
did before the fork). New: `tests/unit/test_profile_path.py`,
`tests/unit/test_volume_report.py`, `tests/unit/test_call_timeout.py`,
`tests/unit/test_dead_feature_cleanup.py`; symmetric-cut cases added to the existing cutout,
extrude and tool-dispatch tests.

## 2026-12-03

### Millimetres everywhere

Every tool argument and every tool and resource reply is now in millimetres (areas mm2,
volumes mm3, curvature 1/mm, moments of inertia kg.mm2). Before this the server spoke
metres, with mm only in `draw_profile` and in the `*_mm` reply fields, and wrote STL in
inches.

How: Solid Edge's API is metres, and the backends and tool functions stay in metres. The
conversion is one layer, `tools/_units.py`, applied by `register_tool` and
`register_resource` to everything that is registered:

- **Arguments.** `LENGTH_PARAMS` names, per tool, the parameters that are lengths (273
  across 68 tools). They are divided by 1000 before the tool runs. The published
  signature carries the defaults in mm too (`bend_radius` 0.001 is published as 1.0), and
  a default the caller leaves out is taken from that signature. Every other numeric or
  list parameter is named in `OTHER_PARAMS`; a test fails if a parameter of any tool is in
  neither table.
- **Replies.** Converted by key: `REPLY_KEYS` maps a key to length, area, volume,
  curvature or inertia, and a container (a bounding box, a point list) converts every
  float beneath it. Unit vectors and parameter-space values (`normal`, `direction`,
  `axis`, `up`, `tangent`, ...) are named so that they are skipped, also inside a length
  container. Only floats are converted, so counts, indices, paging offsets and pixel
  sizes are untouched. Keys that name their unit (`volume_mm3`, `length_mm`,
  `value_degrees`, `volume_m3`) are left as they are. `units` labels are rewritten to
  match (`meters` -> `mm`, `m3` -> `mm3`). A test collects every dict key in the source
  and fails on one that is neither in `REPLY_KEYS` nor in
  `tests/unit/reply_keys_reviewed.txt`.
- **Values whose unit depends on the data.** A variable or dimension reply now always
  carries `units` (`backends/value_units.py`): a `distance` value is converted to mm,
  `area` to mm2, `volume` to mm3, and `value_unit` says which; an angle stays radians with
  `value_degrees` beside it. `manage_variable(action="set")` reads the value in the
  variable's own unit (mm, mm2, mm3; degrees for an angle). Drawing dimensions, which have
  no unit type, are classified by `DimensionType`.
- **Transforms.** A 4x4 matrix (component placement, sketch matrix) gets its translation
  converted and its rotation left alone, whichever layout it is in.
- **STL.** `export_file(format="stl")` compares the written mesh with the solid's bounding
  box to find the unit Solid Edge wrote it in, rescales it to mm when it is not, and
  replies `units: "mm"` (with `rescaled_from`). Where there is no solid to compare with
  (an assembly) the file is left and the reply says `units: "unverified"`
  (`backends/export/_stl_units.py`).
- **Messages.** Backend error texts that quoted a length in metres quote it in mm.

Not converted, on purpose: angles (degrees), mass (kg), density (kg/m3), material
properties (SI), raw global-parameter values (`app_config`, `draft_config`), the camera's
`scale_or_angle`, formula strings (read in the document's units), and whatever
`diagnose_api` prints from a COM object.

`draw_profile`: mm was already available; it is now the only unit.

Files: `tools/_units.py` (new), `tools/_registry.py`, `backends/value_units.py` (new),
`backends/export/_stl_units.py` (new), `backends/export/_file_export.py`,
`backends/query/_variables.py`, `backends/query/_features.py`,
`backends/export/_drawing.py`, `backends/export/_views.py`, tool docstrings, prompts and
guides. Tests: `tests/unit/test_units.py`, `tests/unit/reply_keys_reviewed.txt`.

Anyone holding calls written for the metre version must multiply their lengths by 1000:
the server cannot tell 0.002 mm from 0.002 m.
