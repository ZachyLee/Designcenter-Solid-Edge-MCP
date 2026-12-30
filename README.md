# Solid Edge MCP Server

AI-assisted CAD through the [Model Context Protocol](https://modelcontextprotocol.io). Create, analyze, modify, and export Solid Edge models from Claude or any MCP client.

> **This is a fork** of [tylerwagler/SolidEdge-MCP](https://github.com/tylerwagler/SolidEdge-MCP) at commit `49384d0` (0.1.0rc1), MIT licensed like the original. [`FORK_CHANGES.md`](FORK_CHANGES.md) describes what it changes:
>
> - **Millimetres** instead of metres in every tool argument and every reply (areas mm2, volumes mm3); STL export is converted to mm. Calls written for the original must multiply their lengths by 1000.
> - **Edits on imported parts** that have no feature history, such as parts from SolidWorks or STEP.
> - **A 3D part from a 2D drawing** (DWG, DXF or a Solid Edge draft): read the views, build the part, compare it with the drawing.
> - **Checks around a change**: clashes, gaps, screws that a move blocks, and a question before a cut leaves a thin wall.
> - **Drawings** with views that fit the sheet, real sections and a hole table.
> - **Variants**, including the configurations stored in a SolidWorks assembly.
> - **Safer calls**: a time limit, a way to answer a dialog that blocks Solid Edge, and a restart after a crash.
>
> The sections below say what each of these does, and [what was tested](#how-much-of-it-works).
>
> This is an independent, unofficial project. It is not a Siemens product and is not supported by Siemens. Solid Edge and Designcenter are trademarks of Siemens.

**122 tools** · **53 resources + 2 guides** · **4 prompts** · Windows only (COM automation) · MIT

## What it does

- **Connect** to a running Solid Edge, or start one
- **Documents**: create, open, save, close parts, sheet metal, assemblies, drafts
- **Sketch** 2D profiles: lines, circles, arcs, rectangles, polygons, splines, constraints
- **Features**: extrude, revolve, sweep, loft, helix, cutouts, holes, rounds, chamfers, patterns, mirrors, ref planes, surfaces, sheet metal
- **Assemblies**: place, move, swap, mirror and repeat components, relations, BOM, interference, bolted joints
- **Drafts**: drawing views, sections, annotations, dimensions, parts lists, hole tables
- **Query**: geometry, mass properties, feature tree, variables, materials
- **Import**: STEP, IGES, Parasolid, JT, ACIS, STL, DXF, DWG, SolidWorks parts and assemblies
- **Export**: STEP, STL, IGES, JT, Parasolid, PDF, DXF, DWG, images

### What this fork adds

**Change an imported part**
- Move or turn a face, change the diameter of a shaft or a hole, change the radius of a round.
- Find the holes and hole patterns, and resize equal holes together.
- Remove a boss, rib, pocket or hole; hollow a part; join, cut or intersect two bodies.
- Check whether the body is one sound solid, and repair what Solid Edge can repair.
- Convert a part to sheet metal, change its bends and export the flat pattern as DXF.

**Build a part from a 2D drawing**
- Read an open DWG, DXF or draft as named views at true size, with their closed outlines, circles and dimensions.
- Draw a whole outline of lines and arcs in one call (`draw_profile`).
- Compare the finished part with the drawing, line by line, and list the sizes that the drawing does not give.
- It reads line drawings, not scans or photos.

**Check before and after a change**
- For holes, common cuts and moves of a flat face: when a wall under 1 mm would be left, or the cut would break into another face, nothing is changed at first. The reply asks the user instead.
- Find clashes with their volume, measure gaps, angles and centre distances, and watch a limit while the model changes.
- Move a part until it touches the next one.
- After a move, name the screws that a straight 75 mm key can no longer reach.
- Every feature reply carries the body volume, its change and the bounding box, with a warning when the change contradicts the feature. A feature that builds nothing is removed from the tree.

**Work with assemblies**
- Find a part by name at every level, and move a part inside a subassembly.
- Swap all copies of a part, mirror a part, and repeat a screw in the matching holes.
- List missing files, make an exploded view, and link parts as gears or as one rigid set.

**Drawings**
- Views are measured, scaled and placed so that they do not overlap.
- Sections, broken-out sections, break lines, hole tables, and parts lists with balloons.
- PDF export holds every sheet. DWG and DXF export write one file per sheet.

**Variants**
- Make and switch variants of a part or an assembly, or one file per length from an imported part.
- Solid Edge opens only the configuration that was last saved in SolidWorks. This server lists the others and rebuilds those whose differences are stored in the assembly file.

**Keep the server running**
- A time limit on every call, and `manage_dialog` to answer the Solid Edge dialog a call is stuck behind.
- `solid_edge_process` to see whether Solid Edge has stopped, and to restart it.

[`FORK_CHANGES.md`](FORK_CHANGES.md) has the limits of each one and how it was measured.

## How much of it works

### Tested in this fork

The additions above were tried on Solid Edge 2026 (226.00.10.03) between 2 and 29 December 2026, on our own test parts, on parts and assemblies imported from SolidWorks, and in chats with an assistant. The results are in [`FORK_CHANGES.md`](FORK_CHANGES.md).

Not everything is covered:

- The original's tools have not all been tried again since the change to millimetres.
- The full live sweep and the integration tests have not been recorded again for this fork.
- Bent sheet metal parts from SolidWorks, and mirrored features in sheet metal, are not tested.

### What the creators check

These counts are for the current code (`scripts/count_verified_creators.py`):

- **165 of the 213 `create_*` backend methods verify their own result.** The body's face count and volume, or the COM collection the feature lands in, must change; otherwise the call reports an error instead of `status: "created"`.
- **The other 48 refuse**, some of them only for one argument, returning `unsupported: True` with the reason: a Solid Edge defect, a call that crashes the process, or an object only the UI can select. The largest groups are pattern variants, sheet metal (contour flanges, louvers, slots), features that end at a keypoint, blends, and lofted and swept surfaces.

### Measured by the original author

These figures are from 18 September 2026, before the fork, on Solid Edge 2026 (226.00.01.04). [`reference/VERIFICATION_STATUS.md`](reference/VERIFICATION_STATUS.md) carries the commands behind them.

- `scripts/live_sweep.py` drove all 119 tools the original had, and recorded each in [`reference/LIVE_SWEEP.md`](reference/LIVE_SWEEP.md): 116 OK, 16 honest refusals and 2 deliberate error probes across 134 cases.
- 80 integration tests pin the fixes and a known-answer box; the unit tests cover shape, not truth.

## Requirements

- Windows 10/11
- Solid Edge installed, licensed, and launched at least once (registers the COM server). Developed against Solid Edge 2025/2026.
- Python 3.11+ and [uv](https://docs.astral.sh/uv/)

## Install

```bash
git clone https://github.com/ZachyLee/Designcenter-Solid-Edge-MCP
cd Designcenter-Solid-Edge-MCP
uv sync --all-extras
```

## Configure your client

**Claude Code**: copy [`examples/claude_code.mcp.json`](examples/claude_code.mcp.json) to `.mcp.json` in your project (or run `claude mcp add solidedge -- uv --directory C:/path/to/Designcenter-Solid-Edge-MCP run solidedge-mcp`).

**Claude Desktop**: merge [`examples/claude_desktop_config.json`](examples/claude_desktop_config.json) into your `claude_desktop_config.json`.

Both examples use:

```json
{
  "mcpServers": {
    "solidedge": {
      "command": "uv",
      "args": ["--directory", "C:/path/to/Designcenter-Solid-Edge-MCP", "run", "solidedge-mcp"]
    }
  }
}
```

Restart the client, then ask it to connect to Solid Edge.

### Environment variables

| Variable | Effect |
|---|---|
| `SOLIDEDGE_MCP_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING` (default), `ERROR`. Logs go to stderr. |
| `SOLIDEDGE_MCP_DEBUG` | `1` forces DEBUG logging and includes Python tracebacks in error results. |
| `SOLIDEDGE_MCP_CALL_TIMEOUT` | Seconds one call may take before the server stops waiting for it. Default 120; 0 turns the limit off. |
| `SOLIDEDGE_MCP_AUTHOR` | The author written on each new drawing, for example `Agent Switch`. Without it Solid Edge writes the Windows user name. "Last saved by" always holds the Windows user name. |

### Troubleshooting

- **Server does not start**: run `uv --directory C:/path/to/Designcenter-Solid-Edge-MCP run solidedge-mcp` in a terminal and read stderr.
- **"Not connected"**: call `manage_connection(action="connect")` first. If Solid Edge was restarted, call it again; the server drops the dead connection and reattaches.
- **A call times out**: Solid Edge may be waiting on a dialog. `manage_dialog(action="list")` shows it and `action="click"` answers it. If Solid Edge has stopped, use `solid_edge_process`.
- **Pattern or mirror in an assembly**: `manage_component` mirrors and repeats whole parts. Solid Edge 2025/2026 blocks automation only for patterns and mirrors of assembly *features* (COM error 0x80070005, E_ACCESSDENIED); make those in the part instead.
- **Feature "created" but nothing visible**: the server verifies geometry after every material-changing feature and reports an error when nothing changed. Check the sketch is closed and on the plane you expect.

## Conventions the LLM sees

The server publishes these in its MCP `instructions` and in two resources, `solidedge://guide/workflows` and `solidedge://guide/conventions`:

- Lengths in **millimetres** (areas mm2, volumes mm3), angles in **degrees**. Solid Edge
  and the backends work in metres; `tools/_units.py` converts at the tool boundary
- Reference planes are **1-based**: 1=Top (XY), 2=Right (YZ), 3=Front (XZ)
- Faces, edges, features, components are **0-based**
- Every result is a dict; `{"error": ...}` means failure. COM failures carry `hresult`.
- Solids need a closed sketch: `create_sketch → draw_* → close_sketch → create_extrude`

Tools carry MCP annotations (`readOnlyHint`, `destructiveHint`) and tags (`part`, `assembly`, `draft`, `sheet_metal`, `query`, `export`, `app`, `document`, `sketch`, `diagnostics`) so clients can filter the manifest.

## Architecture

```
src/solidedge_mcp/
├── server.py          # FastMCP instance: instructions, registration
├── managers.py        # Global backend manager instances
├── prompts/           # Server instructions, guides, prompt templates
├── tools/             # MCP surface: one module per area, register() each
│   ├── _registry.py   #   register_tool/register_resource: COM thread + annotations
│   ├── features/      #   50 feature tools split by family
│   ├── resources.py   #   53 read-only solidedge:// resources
│   └── guide.py       #   solidedge://guide/* resources
└── backends/          # pywin32 COM automation
    ├── connection.py  # attach/start Solid Edge, liveness + reconnect
    ├── com_thread.py  # single STA worker thread all COM calls run on
    ├── errors.py      # com_error -> readable error dicts
    ├── documents.py   # create/open/save; tracks document switches
    ├── sketching.py   # 2D profiles
    ├── features/      # 3D features (mixin package)
    ├── assembly/      # assembly operations (mixin package)
    ├── query/         # interrogation (mixin package)
    ├── export/        # export, drafting, views (mixin package)
    └── constants.py   # Solid Edge enum values
```

Every tool and resource is marshalled onto one COM worker thread (`CoInitializeEx` STA), because FastMCP otherwise runs synchronous tools on a thread pool and COM proxies are apartment-bound.

## Development

```bash
uv sync --all-extras
uv run pytest              # unit tests (mocked COM); integration tests deselected
uv run pytest -m integration   # needs a running, licensed Solid Edge
uv run pytest --cov        # coverage
uv run ruff check . && uv run ruff format --check .
uv run mypy src/
```

CI runs lint, format, type check, and unit tests on `windows-latest` for every pull request. That is a weak gate: the COM audits skip when the gitignored type-library dump is absent, and no runner has Solid Edge, so the audits, `pytest -m integration` and `scripts/live_sweep.py` run only on a machine that does. Run them before tagging a release.

### COM conformance

Unit tests mock COM with objects that answer to any attribute, so a misspelled member or a wrong argument count passes them and only fails against real Solid Edge. Six checks close that gap using the scraped type libraries, and four more need none:

```bash
uv run python scripts/audit_com_signatures.py --by-file
uv run python scripts/audit_com_signatures.py --filter backends/features/_holes.py
uv run python scripts/audit_com_receivers.py
uv run python scripts/audit_com_writes.py
uv run python scripts/audit_com_hasattr.py
uv run python scripts/audit_reported_writes.py
uv run python scripts/audit_com_enum_args.py
uv run python scripts/audit_dead_params.py
```

`tests/unit/test_constants_typelib.py` verifies every COM enum value in `constants.py`. `tests/unit/test_com_members.py` fails on any COM member name absent from the type libraries. `tests/unit/test_com_receivers.py` goes further: it infers what each receiver is by following declared types and fails when a member is read off an interface that does not have it, which is invisible to a name check when the name is real somewhere else. `tests/unit/test_com_writes.py` covers the other direction: a write to a member that is a method, or to a property the type library marks read-only. Solid Edge answers "Property 'Item.X' can not be set." and a try/except around it turns the dead feature into a reported success. All skip when the dump is missing, so a fresh clone and CI stay green.

Four checks need no type library. `tests/unit/test_reported_writes.py` fails when a COM write is swallowed by a suppress and the value is then reported as applied -- the shape behind most of the silent no-ops found in this codebase, from text heights that never changed to a variable rename that reported "not found". `tests/unit/test_com_hasattr.py` fails on `hasattr` used to test what a COM proxy can do: the probe reads False both for a member that is absent and for one whose getter raised, which is how every layer call came to refuse draft documents, whose layers live on the sheet rather than the document. `tests/unit/test_manager_mro.py` fails when two mixins define the same method on a manager, which leaves one of them unreachable.

`tests/unit/test_dead_params.py` fails when a parameter is declared and never read, in a tool or a backend method. Nothing downstream can catch that: Solid Edge is never told the value, so it has nothing to reject, and the call returns a cheerful success. Three shipped that way -- a component position that always placed at the origin, a table position Solid Edge chose for itself, and a revolve axis setting nothing consulted. A parameter that genuinely has nowhere to go says so with `del <param>`.

`scripts/scrape_typelibs.py` regenerates `reference/typelib_dump.json` (gitignored, ~20 MB) from the installed Solid Edge type libraries. `reference/typelib_summary.md` is the committed digest. `scripts/manual/` holds hand-run COM experiments; they are not tests.

## License

MIT
