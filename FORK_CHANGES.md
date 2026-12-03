# Fork changes

Local fork of [tylerwagler/SolidEdge-MCP](https://github.com/tylerwagler/SolidEdge-MCP)
at commit `49384d0` (0.1.0rc1, 2026-09-19). MIT licensed like the original; the
`LICENSE` file is unchanged and must stay with any copy.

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
- `units`: `m` (default, as every other tool) or `mm`.
- The path is validated completely first: a bad segment draws nothing.
- A closed loop is turned counter-clockwise (`reversed_to_ccw` in the reply) because a
  cutout from a clockwise loop removed the outside of the profile instead of the inside
  on Solid Edge 2026. `winding="as_given"` keeps the order.
- The reply gives element counts, the winding and `enclosed_area_mm2`.

Files: `backends/profile_path.py` (geometry, no COM), `SketchManager.draw_profile`,
`tools/sketching.py`.

### Volume in every feature reply

Feature tools that change the solid now add `volume_mm3` and `volume_change_mm3` to a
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
