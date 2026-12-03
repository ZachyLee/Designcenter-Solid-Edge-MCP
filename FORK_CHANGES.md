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

### Tests

`tests/conftest.py` installs inert stand-ins for pywin32 where it is missing, so the
unit suite runs off Windows (58 tests that need real pywin32 still fail there, as they
did before the fork). New: `tests/unit/test_profile_path.py`,
`tests/unit/test_volume_report.py`.
