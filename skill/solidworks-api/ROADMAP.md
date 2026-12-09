# Roadmap

## Structured tools (plan 2026-12-06): one command per common operation instead of a script
Why: everything outside `set` / `fillet` is a script Claude writes, runs, fixes and runs again - most of the time a
small change takes goes there. Each tool below is one contract command (worker, `swx`, MCP, tab prompt - kept in
step by `tests/test_contracts.py`), atomic where SolidWorks allows it, and answers with fixed fields: what changed,
before / after numbers, `rebuild_errors`, `saved`. Done first (2026-12-06): stop / timeout / progress (`swctl.py`),
the script check before a run and explained failures (`scriptcheck.py`), the user's commands before agents'.
2026-12-07: `asm_check` (rows 1, 4, 5: read-only, over the live-tested asmtools checks) - live check pending
(`scripts/live_worker_test.py` with an assembly open).
Each tool ships only after a live run on 2019 and 2025 with its numbers checked. **A** = first batch.
2026-12-09: 15 tools in `swtools.py`, live 28 / 28 on SolidWorks 2025 (`scripts/live_tools_test.py`, a copy of a
3-part assembly): rows 1 `components`, 2 `insert_component`, 3 `mate`, 6 + 14 `measure`, 7 `replace_component`,
8 `component_state`, 12 `mass`, 15 `make_drawing`, 16 `drawing_check`, 17 + 25 `export`, 18 via `property`,
24 `verify`, 26 `feature_state`, 27 `property`, 28 `material`, 32 `rebuild` (4 and 5 = `asm_check`).
Batch 2 the same day, live 42 / 42 with batch 1: 9 `component_config`, 21 `bom`, 23 `sheet` (scale), 29 `chamfer`,
31 `configuration`, 33 `open` / `close`, 34 `save_as`, 35 `undo`. Batch 3 the same day, live with the rest: 10
`pattern_components` (linear, 2 directions, circular; globals; --modify), 11 `mirror_components`, 13 `sweep`,
19 `add_view` (projected / section / detail / model), 20 `dimension_view`, 30 `hole`. Row 22 (revision table)
is Pro (PLANS.md, advanced drawings): `pro/drawings/revision.py`. Not yet: the 2019 run of all of them.

| # | Tool | What it does | Answers with |
|---|---|---|---|
| **Assemblies** ||||
| 1 A | `components` | components of the active assembly: file, configuration, count, fixed / floating / mated, suppressed | rows + totals (= BOM counts) |
| 2 A | `insert_component` | a part / sub-assembly, optional configuration, mated to named references (`PL_*`, `AX_*`) or placed at a point | component name, mates added, held state |
| 3 A | `mate` | coincident / concentric / distance / angle / parallel between named or selected entities; a value becomes a global | mate name, solved position, mate errors |
| 4 A | `mate_check` | mate errors, over-defined, fixed / floating components (`check_held`) | problems list, audit line |
| 5 A | `interference` | interference with a list of designed overlaps | unexpected pairs + volume, missing expected ones |
| 6 A | `clearance` | minimum distance between two components (or all against one) | mm, the closest pair |
| 7 A | `replace_component` | swap a component's file (all instances or one), keep mates | mates kept / broken |
| 8 A | `component_state` | suppress / resolve / hide / show / fix / float components, by name or name pattern | components changed |
| 9 | `component_config` | the configuration a component uses | before / after size, rebuild errors |
| 10 | `pattern_components` | linear / circular component pattern, count and spacing as globals; change an existing one | instances, globals |
| 11 | `mirror_components` | mirror components about a named plane | instances |
| 12 | `mass` | mass, centre of gravity, inertia of a part or assembly | kg, mm |
| 13 | `sweep` | drive a mate / global through a range; interference and a value at each step | per-step table, worst step |
| 14 | `measure` | distance / angle between two entities (selection or names), in assembly coordinates | mm / deg |
| **Drawings** ||||
| 15 A | `make_drawing` | `drawings.make_drawing`: sheet, scale, views, model dimensions, BOM + balloons, title block, PDF / DXF | views, dims, dangling, off-sheet, BOM check, files |
| 16 A | `drawing_check` | an existing drawing: dangling / off-sheet dimensions, missing dimensions against the model, BOM counts against the assembly | problems list |
| 17 A | `export_drawing` | PDF / DXF / DWG, all sheets or some | files, pages |
| 18 A | `title_block` | the properties the title block shows (part number, revision, material, drawn by, date) | before / after values |
| 19 | `add_view` | projected / section / detail / isometric view on a sheet | view name, scale |
| 20 | `dimension_view` | model dimensions into a view, then tidy (`_dedupe`, `_tidy_radial`) | dims added, dangling |
| 21 | `bom` | insert or update the BOM and balloons | rows, counts check |
| 22 | `revision` | add a revision row (date, description, by) | new revision |
| 23 | `sheet` | sheet size, scale, sheet format | before / after |
| **Parts and any document** ||||
| 24 A | `verify` | rebuild errors, bodies, bounding box, volume, mass, open sketches, against expected values | pass / fail per check |
| 25 A | `export` | STEP / Parasolid / IGES / STL / PDF / DXF of any document | files, sizes |
| 26 A | `feature_state` | suppress / unsuppress / rename features; delete only after approval | features changed, rebuild errors |
| 27 A | `property` | custom and configuration-specific properties | before / after |
| 28 A | `material` | SolidWorks material of a part | material, mass before / after |
| 29 | `chamfer` | like `fillet`: selected or axis-parallel edges, distance as a global | feature, global, size |
| 30 | `hole` | Hole Wizard hole at points on a face (size, kind, depth as globals) | feature, positions |
| 31 | `configuration` | add / rename / activate configurations, a global's value per configuration | configurations, values |
| 32 | `rebuild` | force rebuild (Ctrl+Q) of a document or all open ones | time, errors per document |
| 33 | `open` / `close` | open hidden or visible, close without saving what the tool opened | documents |
| 34 | `save_as` | save a copy / under a new name in the project folder (references updated) | path, references |
| 35 | `undo` | undo the last N SolidWorks operations (after a stopped script, by the user's choice) | features removed |

Pro features (sheet metal, exploded views, DFM, stress, manufacturing package, drawing sets for a whole assembly)
stay Pro tools and appear only with an active licence.

## Version 2 plan (2026-11-10): from "a correct model" to "a model a human can open, understand and change"
Findings behind it (measured on the 770-component field model, SolidWorks 2019; baseline from `scripts/audit.py`):
- Top assembly: 213 placed components, **all fixed, 0 mates** (audit score 50/100); 11 sub-assemblies fully mated
  (score 100). Assemblies are regenerated from zero on any layout value (10 of 17 minutes); hand edits are lost.
- Parts: 76 of 76 with **no SolidWorks material** (so no mass); 0 default feature names; 119 of 119 sketches fully
  defined.
- All geometry knowledge lived in project Python (3,500 lines, ~1,330 of them generic infrastructure written in
  the conversation). SKILL.md loaded 2,671 words on every use, ~40% about 3D printing.

| # | Phase | Content | Proof |
|---|---|---|---|
| 1 | **Foundation + measurement** - done 2026-11-10 | lean SKILL.md (1,012 words, -63%) + module map; dialogue module + project card; `audit.py` | baseline above |
| 2 | **Design-intent assemblies** | skeleton part (grid, named planes / axes, driven by globals); seeds mated to it instead of fixed; pattern spacing / count linked to assembly equations; **update assemblies in place** | 3x3 cut-out: a value changed inside SolidWorks moves everything; open / rebuild time measured before the full model; audit score |
| 3 | **Hand + script together** | change detection on every file + automatic backup before any write; two-way value sync (3-way compare); `USER_` features left alone | scenarios: hand value edit, hand feature, both sides edited - nothing lost |
| 4 | **Project scaffold** | one command creates a project: parameter text file, generic runner, one-command update, verify, cleanup, guide PDF, file-name prefix | field project migrated with an identical result |
| 5 | **Real engineering data** | SolidWorks materials, mass vs hand calculation, linked properties (mass, material), company templates, Hole Wizard, feature patterns / mirror, fully-defined-sketch gate, tree folders | per part: material, mass check, 0 open sketches |
| 6 | **Drawings + BOM** - core done 2026-11-18 (`drawings.py`) | views, sections, model-linked dimensions, BOM + balloons, title block from properties, PDF / DXF | every dimension vs the model; BOM counts = layout counts |
| 7 | **Sheet metal** (Pro version, not in this skill) | base / edge flange, cuts, flat pattern, bend table / K-factor, DXF | flat pattern size vs hand calculation |
| 8 | **Simulation** (Pro version, not in this skill) | add-in + licence check; static study (material, fixtures, loads, mesh, run, factor of safety); documented hand calculation when no licence | a case with a known analytic answer |
| 9 | **Benchmark, other versions, release** | fixed benchmark tasks measured in time and tokens per skill version; run on SolidWorks 2025; "tested on" table; v2 release | v1 vs v2 table |

Progress 2026-11-11 (SolidWorks 2019, one live test each): phase 2 recipe in the library (`assemblies.md` 13); phase 3: `filesafe` backup / change detection, two-way value pull, hand features kept; phase 5: material, mass check, linked properties, fully-defined-sketch gate. Open in 3: a generic runner that does the pull automatically (phase 4). Phase 5 also: Hole Wizard hole, feature linear pattern, mirror (`part_features.md`). Open in 5: templates, tree folders.

Cost levers (each measured or to be measured): lean core; one session per phase with a hand-over file; tools that
run without Claude; scaffold instead of rewriting infrastructure; tested recipe catalogue + API probe script;
one status file per run; preflight before a run; built-in step timer; save after each unit + resume list.

---

## Version 1 code changes (history)

The guidance in SKILL.md and references/ is updated. These library changes have been prototyped in real use and
must be added to `scripts/` **and tested on a live SolidWorks** (smoke_test + sync_test must still pass) before
they are claimed in SKILL.md.

| # | Change | Effort | Status (2026-11-09, SolidWorks 2019 field use) |
|---|---|---|---|
| 1 | **Update in place by default** (top priority): part scripts call `partsync.decide`; value-only changes go through `set_param`; colours and custom properties as a separate pass; a run that changes only values must build 0 parts from scratch | M | **done** (swcad.push_globals, partsync.check_open/compare, example runner): 0 rebuilds on a value change; + fingerprint skip (70 parts in 1 s) |
| 2 | Mate helpers on named references (`mate_concentric`, `mate_coincident`, fastener recipe) + transform check after solve, for sub-assemblies (references/assemblies.md §2) | M | **done, first use** (asmtools._mate / mate_errors / transform_error, plane-to-plane recipe) |
| 3 | `asmtools.place_many()`: hidden loading (`DocumentVisible`), `AddComponents3` batches of ~100, save per batch | S | **done** (asmtools.place_many): 738 comps in 60 s |
| 4 | `swcad.verify_part()`: errors, bodies, bbox, volume, edit test, save/reopen, colour with 1/255 tolerance | S | **done** (PartBuilder.verify) |
| 5 | `swcad.val()` accepts SolidWorks syntax (`^`, `sqr`, `atn`, `sin`, `cos`) so one expression serves Python and the equation | S | **done** |
| 6 | `sw_common.connect()` honours `SW_REQUIRE_REV` | S | **done** (default off; set e.g. 27.) |
| 7 | Batch builds in one SolidWorks session (no per-part connect/close) | M | **done in the example** (build_all.py, runpy in one process) |
| 8 | Pre-run hygiene: stale lock cleanup, "no docs open" check, stall detector on the trace log | S | **done** (scripts/hygiene.py) |
| 9 | `clearance.py`: segment/cylinder/box distances with an allowed-overlap list, run before CAD | M | **done in the example** (check_geometry.py); move to scripts/clearance.py |
| 10 | Layout-following parts as one part with a configuration per length (design table optional) | L | **changed**: configuration-specific equations crashed 2019 -> use suppression-based configurations; file per length updated in place works |
| 11 | `volumes.py`: exact volumes for tube-with-holes, rod-in-disk, ring | S | **done in the example** (hole_in_tube, rod_in_disk in the project helper module); move to scripts/volumes.py |
After adding: rebuild `dist/solidworks-api.skill`.

## Next (from the 2026-11-09 field log)
| # | Change | Effort |
|---|---|---|
| 12 | Generic `scripts/runner.py` (fingerprint + one-open update + one session) instead of the example's project runner | M |
| 13 | Fingerprint scope: include a shared module only for scripts that import it (one change reopened 70 parts) | S |
| 14 | Suppression-based configuration helper for parts and assemblies, tested on 2019 | M |
| 15 | Resume list for long batches (a crash mid-batch restarts at the failed item) | S |
| 16 | Hole helper that also creates the named plane (`PL_<hole>`) - every mated part needs it | S |
| 17 | **done** Component linear pattern + modify in place (`asmtools.linear_pattern`, `modify_pattern`) and pattern planner (`scripts/patterns.py`) | - |
| 18 | Mirror halves in the planner (`MirrorComponents3`), then patterns of sub-assemblies with internal patterns (e.g. an anchor set with N anchors) | M |
| 19 | Lock check before saving over shared files (second SolidWorks instance) in `save_as` | S |
