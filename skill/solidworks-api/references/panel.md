# Fast commands and the Claude tab inside SolidWorks

Two things, usable separately:
- **Fast commands** (`scripts/swx.py` -> `scripts/swpanel_worker.py`): a warm Python process keeps the COM connection
  and the library loaded. Use them in any session for a quick look at the open document or a value change: ~0.2 s
  per call instead of ~2 s start-up per script, and no code to write (= fewer tokens).
- **The Claude tab** (`scripts/swpanel_taskpane.py`): a chat tab in the SolidWorks Task Pane. The user selects in
  SolidWorks, types in Hebrew (or any language), Claude Code runs headless in the background and answers in the tab.
No add-in, no C#, no registry, no admin rights. Tested on 2019 SP3 (2026-11-18).

## Fast commands
    python swx.py card [--full]                compact model card: globals, driven dimensions grouped by what drives
                                               them, top-level components per file, mates, patterns, named features,
                                               size, rebuild errors + CHANGES since the last card of the same file
                                               (stored in ~/.solidworks-api/cards/, keyed by path). Use it instead of
                                               re-reading the tree: a large top assembly 15,004 -> ~4,000 chars;
                                               an unchanged file says "changes: none"
    python swx.py info [--full]                active document, selection (geometry in mm, in the part AND in top
                                               assembly coordinates, component chain, the part's globals), size;
                                               --full adds raw equations + feature list
    python swx.py set NAME=VALUE ... [--selected]   globals in place (as Tools > Equations), rebuild, before/after size;
                                               --selected = in the part of the selected component (activates it)
    python swx.py fillet R [--edges selected|x|y|z] [--name N] [--var V]   radius driven by a new global
    python swx.py save
    python swx.py run script.py [--timeout S]  ready names: sw, doc, c (sw_common), swcad, PartBuilder, T, step
    python swx.py status                       what runs now, for how long, its last step (answers at once)
    python swx.py cancel                       stop the running script at its next step; the worker stays up
Stopping (`swctl.py`): a reader thread answers `status`, `cancel` and (while busy) `ping` at once; the command
itself runs on the main thread (COM). `cancel`, the timeout (600 s, `SW_RUN_TIMEOUT` or `--timeout`; 0 = none) or
the caller going away (a killed `swx` call closes its socket) raise `swctl.Cancelled` in the script at its next
Python step - after the SolidWorks call it is inside returns; one call cannot be cut. The worker then closes an
open sketch, turns the feature tree back on, resets fast mode and answers `{"stopped": reason, "last_step",
"new_features", "new_documents", "rebuild_errors"}`; nothing is deleted. The tab's Stop sends `cancel` and kills
the worker only when it is still inside one SolidWorks call 10 s later. `step("text", i, n)` reports progress
(PartBuilder features, asmtools placing / mates / interference and the drawing builder already call it).
Before a `run` the worker checks the script (`scriptcheck.py`): a syntax error or a misspelled library call is
refused with "did you mean ..." and nothing runs; a failure answers with the script's line, the library frame and
the matching pitfall. Background agents' commands wait behind the user's (`SWX_PRIORITY=low`).
Watchdog (`watchdog.py`, in the tab, every 5 s): a worker that is gone while agents or a chat turn need it is
started again; one stuck inside a single SolidWorks call (a stop not landed after 120 s, or a command that cannot
be stopped running for 30 min) is killed and started again - its caller gets `worker restarted`. SolidWorks itself
is never closed: when its window is Not responding the tab only tells the user, once; after 3 restarts in 15 min
it stops trying and says so. An agent cut by such a fault (or by an overloaded API) is started once more and goes
on from its saved files. When every agent of the batch has ended, `close --under <folder>` closes each agent's
hidden, saved documents, one folder at a time (never one with a window or unsaved changes). Agents' own
scripts may not close documents (`run --background` refuses CloseDoc / CloseAllDocuments / QuitDoc): a close while
another agent worked crashed SolidWorks 2025 (heap corruption, live 2026-12-09).
Build order and models: `[[AGENT name | after: a, b | model: haiku]]` - an agent starts when the agents it
names are done and gets their reports and folders; if one of them failed it does not start; a cycle or an unknown
name never hangs the batch. Agents run on `agent_model` (settings.json, default sonnet) unless the line names a
model; `agent_effort` sets their effort. The tab shows the tokens the agents used when they finish.
Live check of all of this on a real SolidWorks (a minute, hidden documents only): `python live_worker_test.py`.
The worker starts with the tab, or by hand: `pythonw swpanel_worker.py` (writes `~/.solidworks-api/swpanel/
worker.json`: port + token, 127.0.0.1 only). Fast mode is on only while a command runs.
Measured: `info` 0.12 s (1.9 s before fast mode), `set` + rebuild + measure 0.2 s.

## The tab
Install / update / check: `python install_panel.py [--check|--remove]` (SKILL.md Step 0 A - copies the skill to
`~/.solidworks-api/app`, stops an old tab, adds a Windows sign-in shortcut, starts the watcher). By hand:
`pythonw swpanel_taskpane.py watch` - waits for SolidWorks (any version; `SW_REQUIRE_REV` locks one, e.g. `27.` = 2019) and adds
the tab every time SolidWorks starts; `python swpanel_taskpane.py stop` removes it. `install_panel.py` adds the Windows sign-in shortcut
(the owner wants the tab always there; `--remove` takes it away).
Language: Hebrew or English, switched with the flag at the top of the tab (`settings.json` `"lang"`; first run
follows the Windows display language). The page reads it from `panel.html#he` / `#en`; Python's lines come from
`TXT` in `swpanel_taskpane.py`; every message carries `ui_language` and Claude answers in it.
First use: the tab offers "Connect to Claude" (`claude auth login` of the Claude Code that ships with the Claude
app; once per computer).
How it works: `CreateTaskpaneView2` + `AddControl("Shell.Explorer.2")` hosts `swpanel/html/panel.html`; the Python
process drives the page over COM (all DOM access on its main thread). One persistent headless Claude Code process
(stream-json, `--resume` = one conversation until "new chat"), started with: no MCP servers, only the built-in
tools Bash/Read/Write/Edit/Glob/Grep (fixed context 39.5k -> 9.6k tokens per round), PowerShell tool disabled
(~7 s per call), effort medium, the system prompt `swpanel/PANEL_PROMPT.md`.
Look (2026-11-19): dark engineering theme (IE11-safe CSS, no variables), telemetry strip (SEL / DIR), numbers with
units highlighted, insight cards from tagged lines (`[למה]` `[ייצור]` `[ייעול]` `[שים לב]` `[הנחה]`, rendered by
`Panel.rich`), quick-prompt chips (manufacturing check, optimisation, explain the model). The prompt makes Claude
a manufacturing engineer: result first, then measured, model-specific insights (`references/manufacturing.md`).
Features: bubbles with time, live step line, Stop, New chat, save folder, file attachments, Approve / Reject cards
(`[[APPROVE]]` - required for rebuild from scratch, delete, overwrite), history restored when the tab reopens.
Files: `~/.solidworks-api/swpanel/` - settings.json, chat.log.jsonl, tokens.csv (per request, from Claude Code's
result event), taskpane.log, agent/ (Claude's working folder).

## Tests
- `swpanel_bench.py` - 5 fixed requests on a test plate, each result checked by measurement; tokens per request.
  2026-11-18: input tokens 814,766 -> 116,900 (-86%) after the tool / prompt changes, all 5 PASS.
- `swpanel_seltest.py` - selection in a skill-built SUB / TOP assembly vs SolidWorks Measure: radius 5.5 +-0.001,
  centre and axis in top coordinates, feature + chain, part globals, `set --selected` 11 -> 12 -> 11 measured from
  the top. 5/5.

## Rejected on the way (do not retry)
- VBA UserForm built from a `.swb` macro (version notes 36-41): works, but the form dies when the macro ends, and
  keeping the macro alive with a DoEvents loop hung SolidWorks 2019.
- A separate always-on-top Python window: works, but the user wants the panel inside SolidWorks.
