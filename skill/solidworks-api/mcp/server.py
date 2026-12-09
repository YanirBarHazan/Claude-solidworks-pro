"""SolidWorks for any AI client, over MCP (Model Context Protocol): Claude Desktop, Cursor, other agents.
The same warm worker the Claude tab uses, the same contract (contracts/worker_commands.json), and the skill's
engineering method served as a tool so a model that never saw this skill still works the same way.

    pip install mcp                  (Python 3.10+; pywin32 is already there from the installer)
    python server.py                 stdio transport - an MCP client starts it (README: "Other AI clients")

Tools: one per worker command (tests/test_contracts.py checks they match the contract), plus engineering_guide
(the method and references).
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from typing import Literal

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, SCRIPTS)

import contract  # noqa: E402
import swx  # noqa: E402
from mcp.server.mcpserver import Context, MCPServer  # noqa: E402
from mcp.server.mcpserver import Image  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.types import TextContent, ToolAnnotations  # noqa: E402

# the tool that serves each contract command (one each - checked by tests/test_contracts.py)
TOOL_FOR = {"ping": "solidworks_status", "card": "model_card", "info": "model_info", "set": "set_globals",
            "fillet": "add_fillet", "save": "save_document", "run": "run_script",
            "snapshot": "model_snapshot", "status": "worker_status", "cancel": "cancel_script",
            "asm_check": "assembly_check", "components": "list_components", "mass": "mass_properties",
            "measure": "measure", "verify": "verify_model", "drawing_check": "drawing_check", "export": "export_file",
            "rebuild": "rebuild", "component_state": "component_state", "feature_state": "feature_state",
            "property": "custom_properties", "material": "set_material", "insert_component": "insert_component",
            "mate": "add_mate", "replace_component": "replace_component", "make_drawing": "make_drawing",
            "open": "open_document", "close": "close_document", "save_as": "save_document_as",
            "configuration": "configurations", "component_config": "component_configuration", "sheet": "drawing_sheets",
            "bom": "drawing_bom", "chamfer": "add_chamfer", "undo": "undo",
            "pattern_components": "pattern_components", "mirror_components": "mirror_components",
            "sweep": "sweep_global", "add_view": "add_drawing_view", "dimension_view": "dimension_drawing_view",
            "hole": "add_hole"}

INSTRUCTIONS = """You drive the user's running SolidWorks as a senior mechanical engineer would.
Before any design work call engineering_guide("index") once and follow it. The rules that matter most:
1. Never guess a missing dimension, side or material: ask. List every assumption back to the user.
2. Change an existing model in place (set_globals) - never rebuild a part to change a value.
3. Never report success without numbers: rebuild errors, size and volume against your own hand calculation.
   Say what you did not verify.
4. Every dimension you create is driven by a named global variable; name features and reference geometry.
5. Never overwrite the user's hand edits silently; start with model_card to see what changed since last time.
6. Before deleting, rebuilding or overwriting a file you did not create, stop and ask.
7. A tool before a script: run_script only for what no tool does. Keep scripts short; call step("what", i, n)
   between steps of a long one. A stopped script (cancel, timeout) leaves what it built: report it, ask.
8. Two failed attempts at the same step: stop, say what you tried and what failed, and ask.
Units: mm, mm2, mm3, kg."""

server = MCPServer(name="solidworks", title="SolidWorks (Claude x SolidWorks)", instructions=INSTRUCTIONS,
                   version=open(os.path.join(SKILL, "VERSION"), encoding="utf-8").read().strip())
READ = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
CHANGE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


PROGRESS_EVERY = 2.0      # seconds between status polls while a script runs


def _call(cmd, args):
    """Run one contract command in the worker (started on demand); the result as text for the model. A failed
    command raises ToolError: the client then sees is_error, not a success that happens to say FAILED."""
    text, _res, ok = _call_full(cmd, args)
    if not ok:
        raise ToolError(text)
    return text


def _call_raw(cmd, args):
    """-> (text for the model, the command's raw result)."""
    return _call_full(cmd, args)[:2]


def _call_full(cmd, args):
    """-> (text for the model, the command's raw result, ok)."""
    if cmd not in ("ping", "status", "cancel") and not swx.ensure_worker():
        return "SolidWorks worker did not start: " + swx.why_no_worker(), None, False
    r = swx.call(cmd, args)
    out = []
    if r.get("printed"):
        out.append(r["printed"].rstrip())
    res = r.get("result")
    if res is not None:
        out.append(res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=1))
    out.append(f"[{'ok' if r.get('ok') else 'FAILED'} {r.get('s', 0)} s]")
    return "\n".join(out), res, bool(r.get("ok"))


@server.tool(name="solidworks_status", annotations=READ,
             description=contract.COMMANDS["ping"]["summary"] + " Starts nothing.")
def solidworks_status() -> str:
    return _call("ping", [])


@server.tool(name="model_card", annotations=READ, description=contract.COMMANDS["card"]["summary"]
             + " Read it first for every document, and again to see what changed.")
def model_card(full: bool = False, doc: str | None = None) -> str:
    return _call("card", (["--full"] if full else []) + (["--doc", doc] if doc else []))


@server.tool(name="model_info", annotations=READ, description=contract.COMMANDS["info"]["summary"])
def model_info(full: bool = False, doc: str | None = None) -> str:
    return _call("info", (["--full"] if full else []) + (["--doc", doc] if doc else []))


@server.tool(name="set_globals", annotations=CHANGE, description=contract.COMMANDS["set"]["summary"]
             + " Example: {\"WALL\": 3, \"HOLE_D\": \"6.6\"}. selected=true: in the selected component's part.")
def set_globals(assignments: dict[str, float | str], selected: bool = False, doc: str | None = None) -> str:
    args = [f"{k}={v}" for k, v in assignments.items()] + (["--selected"] if selected else []) \
        + (["--doc", doc] if doc else [])
    return _call("set", args)


@server.tool(name="add_fillet", annotations=CHANGE, description=contract.COMMANDS["fillet"]["summary"])
def add_fillet(radius_mm: float, edges: Literal["selected", "x", "y", "z"] = "selected", name: str | None = None,
               variable: str | None = None) -> str:
    args = [repr(float(radius_mm)), "--edges", edges]
    if name:
        args += ["--name", name]
    if variable:
        args += ["--var", variable]
    return _call("fillet", args)


@server.tool(name="save_document", annotations=CHANGE, description=contract.COMMANDS["save"]["summary"])
def save_document(doc: str | None = None) -> str:
    return _call("save", ["--doc", doc] if doc else [])


@server.tool(name="model_snapshot", annotations=READ, description=contract.COMMANDS["snapshot"]["summary"]
             + " Returns the picture itself: look at it (a 1 mm sliver can pass every number).")
def model_snapshot(doc: str | None = None, out: str | None = None,
                   view: Literal["iso", "front", "top", "right"] = "iso") -> list[TextContent | Image]:
    args = (["--doc", doc] if doc else []) + (["--out", out] if out else []) + ["--view", view]
    text, res = _call_raw("snapshot", args)
    png = res.get("png") if isinstance(res, dict) else None
    out_ = [TextContent(type="text", text=text)]
    if png and os.path.exists(png):
        out_.append(Image(path=png))
    return out_


@server.tool(name="run_script", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                                             openWorldHint=False),
             description=contract.COMMANDS["run"]["summary"]
             + " Pass the Python code itself. Use the library (PartBuilder links every dimension to a global; "
               "engineering_guide('library')) rather than raw API calls. timeout_s: stopped after this long "
               "(0 = none). Cancelling this call stops the script too.")
async def run_script(code: str, label: str = "script", timeout_s: float = 600, ctx: Context | None = None) -> str:
    d = os.path.join(os.path.expanduser("~"), ".solidworks-api", "mcp", "scripts")
    os.makedirs(d, exist_ok=True)
    safe = "".join(ch for ch in label if ch.isalnum() or ch in "-_")[:40] or "script"
    path = os.path.join(d, f"{time.strftime('%Y%m%d-%H%M%S')}_{safe}.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(code)
    job = asyncio.ensure_future(asyncio.to_thread(_call, "run", [path, "--timeout", repr(float(timeout_s))]))
    seen = None
    try:
        while True:
            done, _ = await asyncio.wait({job}, timeout=PROGRESS_EVERY)
            if done:
                return job.result()
            st = await asyncio.to_thread(swx.call, "status", [])
            r = st.get("result") or {}
            msg = r.get("step")
            if ctx is not None and r.get("busy") and msg and msg != seen:
                seen = msg
                of = r.get("of") or [None, None]
                try:
                    await ctx.report_progress(of[0] or r.get("steps", 0), of[1], f"{msg} ({r.get('s')} s)")
                except Exception:   # the client asked for no progress: fine
                    pass
    except asyncio.CancelledError:      # the client cancelled this call: stop the script in the worker too
        await asyncio.to_thread(swx.call, "cancel", [])
        raise


@server.tool(name="assembly_check", annotations=READ, description=contract.COMMANDS["asm_check"]["summary"])
def assembly_check(interference: bool = False, full: bool = False, doc: str | None = None) -> str:
    return _call("asm_check", (["--interference"] if interference else []) + (["--full"] if full else [])
                 + (["--doc", doc] if doc else []))


def _d(doc):
    return ["--doc", doc] if doc else []


def _desc(cmd):
    return contract.COMMANDS[cmd]["summary"]


@server.tool(name="list_components", annotations=READ, description=_desc("components"))
def list_components(full: bool = False, doc: str | None = None) -> str:
    return _call("components", (["--full"] if full else []) + _d(doc))


@server.tool(name="mass_properties", annotations=READ, description=_desc("mass"))
def mass_properties(doc: str | None = None) -> str:
    return _call("mass", _d(doc))


@server.tool(name="measure", annotations=READ, description=_desc("measure"))
def measure(a: str, b: str, doc: str | None = None) -> str:
    return _call("measure", ["--a", a, "--b", b] + _d(doc))


@server.tool(name="verify_model", annotations=READ, description=_desc("verify"))
def verify_model(expect: dict[str, float] | None = None, tol_percent: float = 1.0, doc: str | None = None) -> str:
    return _call("verify", [f"{k}={v}" for k, v in (expect or {}).items()] + ["--tol", str(tol_percent)] + _d(doc))


@server.tool(name="drawing_check", annotations=READ, description=_desc("drawing_check"))
def drawing_check(doc: str | None = None) -> str:
    return _call("drawing_check", _d(doc))


@server.tool(name="export_file", annotations=CHANGE, description=_desc("export"))
def export_file(format: Literal["step", "x_t", "igs", "stl", "3mf", "png", "pdf", "dxf", "dwg"],
                out: str | None = None, overwrite: bool = False, doc: str | None = None) -> str:
    return _call("export", [format] + (["--out", out] if out else []) + (["--overwrite"] if overwrite else [])
                 + _d(doc))


@server.tool(name="rebuild", annotations=CHANGE, description=_desc("rebuild"))
def rebuild(doc: str | None = None) -> str:
    return _call("rebuild", _d(doc))


@server.tool(name="component_state", annotations=CHANGE, description=_desc("component_state"))
def component_state(action: Literal["suppress", "resolve", "hide", "show", "fix", "float"], name: str,
                    doc: str | None = None) -> str:
    return _call("component_state", ["--set", action, "--name", name] + _d(doc))


@server.tool(name="feature_state", annotations=CHANGE, description=_desc("feature_state"))
def feature_state(action: Literal["suppress", "unsuppress", "rename"], name: str, new_name: str | None = None,
                  doc: str | None = None) -> str:
    return _call("feature_state", ["--set", action, "--name", name] + (["--to", new_name] if new_name else [])
                 + _d(doc))


@server.tool(name="custom_properties", annotations=CHANGE, description=_desc("property"))
def custom_properties(set_values: dict[str, str] | None = None, config: str | None = None,
                      doc: str | None = None) -> str:
    return _call("property", [f"{k}={v}" for k, v in (set_values or {}).items()]
                 + (["--config", config] if config else []) + _d(doc))


@server.tool(name="set_material", annotations=CHANGE, description=_desc("material"))
def set_material(name: str, database: str | None = None, doc: str | None = None) -> str:
    return _call("material", [name] + (["--db", database] if database else []) + _d(doc))


@server.tool(name="insert_component", annotations=CHANGE, description=_desc("insert_component"))
def insert_component(file: str, at_mm: list[float] | None = None, config: str | None = None, fix: bool = False,
                     doc: str | None = None) -> str:
    return _call("insert_component", [file] + (["--at", ",".join(str(v) for v in at_mm)] if at_mm else [])
                 + (["--config", config] if config else []) + (["--fix"] if fix else []) + _d(doc))


@server.tool(name="add_mate", annotations=CHANGE, description=_desc("mate"))
def add_mate(type: Literal["coincident", "concentric", "perpendicular", "parallel", "tangent", "distance", "angle"],
             a: str, b: str, value: float | None = None, align: Literal["aligned", "anti", "closest"] | None = None,
             flip: bool = False, var: str | None = None, name: str | None = None, doc: str | None = None) -> str:
    return _call("mate", ["--type", type, "--a", a, "--b", b] + (["--value", str(value)] if value is not None else [])
                 + (["--align", align] if align else []) + (["--flip"] if flip else [])
                 + (["--var", var] if var else []) + (["--name", name] if name else []) + _d(doc))


@server.tool(name="replace_component", annotations=CHANGE, description=_desc("replace_component"))
def replace_component(file: str, name: str, all_instances: bool = False, config: str | None = None,
                      doc: str | None = None) -> str:
    return _call("replace_component", [file, "--name", name] + (["--all"] if all_instances else [])
                 + (["--config", config] if config else []) + _d(doc))


@server.tool(name="make_drawing", annotations=CHANGE, description=_desc("make_drawing"))
def make_drawing(model: str, out: str | None = None, paper: Literal["A4", "A3", "A2", "A1"] = "A3",
                 formats: list[str] | None = None, dims: bool = True, bom: bool = True, section: bool = False,
                 close: bool = False, overwrite: bool = False) -> str:
    return _call("make_drawing", [model] + (["--out", out] if out else []) + ["--paper", paper]
                 + (["--formats", ",".join(formats)] if formats else []) + ([] if dims else ["--no-dims"])
                 + ([] if bom else ["--no-bom"]) + (["--section"] if section else []) + (["--close"] if close else [])
                 + (["--overwrite"] if overwrite else []))


@server.tool(name="open_document", annotations=CHANGE, description=_desc("open"))
def open_document(file: str, hidden: bool = False) -> str:
    return _call("open", [file] + (["--hidden"] if hidden else []))


@server.tool(name="close_document", annotations=CHANGE, description=_desc("close"))
def close_document(discard_changes: bool = False, doc: str | None = None) -> str:
    return _call("close", (["--discard"] if discard_changes else []) + _d(doc))


@server.tool(name="save_document_as", annotations=CHANGE, description=_desc("save_as"))
def save_document_as(file: str, copy: bool = False, overwrite: bool = False, doc: str | None = None) -> str:
    return _call("save_as", [file] + (["--copy"] if copy else []) + (["--overwrite"] if overwrite else []) + _d(doc))


@server.tool(name="configurations", annotations=CHANGE, description=_desc("configuration"))
def configurations(activate: str | None = None, add: str | None = None, doc: str | None = None) -> str:
    return _call("configuration", (["--activate", activate] if activate else []) + (["--add", add] if add else [])
                 + _d(doc))


@server.tool(name="component_configuration", annotations=CHANGE, description=_desc("component_config"))
def component_configuration(name: str, config: str, all_matching: bool = False, doc: str | None = None) -> str:
    return _call("component_config", ["--name", name, "--config", config] + (["--all"] if all_matching else [])
                 + _d(doc))


@server.tool(name="drawing_sheets", annotations=CHANGE, description=_desc("sheet"))
def drawing_sheets(scale: str | None = None, doc: str | None = None) -> str:
    return _call("sheet", (["--scale", scale] if scale else []) + _d(doc))


@server.tool(name="drawing_bom", annotations=CHANGE, description=_desc("bom"))
def drawing_bom(view: str | None = None, balloons: bool = False, doc: str | None = None) -> str:
    return _call("bom", (["--view", view] if view else []) + (["--balloons"] if balloons else []) + _d(doc))


@server.tool(name="add_chamfer", annotations=CHANGE, description=_desc("chamfer"))
def add_chamfer(distance_mm: float, edges: Literal["selected", "x", "y", "z"] = "selected", angle_deg: float = 45,
                name: str | None = None, var: str | None = None, doc: str | None = None) -> str:
    return _call("chamfer", [str(distance_mm), "--edges", edges, "--angle", str(angle_deg)]
                 + (["--name", name] if name else []) + (["--var", var] if var else []) + _d(doc))


@server.tool(name="undo", annotations=CHANGE, description=_desc("undo"))
def undo(steps: int = 1, doc: str | None = None) -> str:
    return _call("undo", [str(steps)] + _d(doc))


@server.tool(name="pattern_components", annotations=CHANGE, description=_desc("pattern_components"))
def pattern_components(seeds: str | None = None, axis: str | None = None, count: int | None = None,
                       spacing: float | None = None, circular: bool = False, axis2: str | None = None,
                       count2: int | None = None, spacing2: float | None = None, flip: bool = False,
                       name: str | None = None, var: str | None = None, modify: str | None = None,
                       doc: str | None = None) -> str:
    a = [seeds] if seeds else []
    for flag, v in (("--axis", axis), ("--count", count), ("--spacing", spacing), ("--axis2", axis2),
                    ("--count2", count2), ("--spacing2", spacing2), ("--name", name), ("--var", var),
                    ("--modify", modify)):
        if v is not None:
            a += [flag, str(v)]
    return _call("pattern_components", a + (["--circular"] if circular else []) + (["--flip"] if flip else [])
                 + _d(doc))


@server.tool(name="mirror_components", annotations=CHANGE, description=_desc("mirror_components"))
def mirror_components(components: str, plane: str, doc: str | None = None) -> str:
    return _call("mirror_components", [components, "--plane", plane] + _d(doc))


@server.tool(name="sweep_global", annotations=CHANGE, description=_desc("sweep"))
def sweep_global(name: str, start: float, end: float, steps: int = 5, a: str | None = None, b: str | None = None,
                 interference: bool = True, keep: bool = False, doc: str | None = None) -> str:
    return _call("sweep", [name, "--from", str(start), "--to", str(end), "--steps", str(steps)]
                 + (["--a", a, "--b", b] if a and b else []) + ([] if interference else ["--no-interference"])
                 + (["--keep"] if keep else []) + _d(doc))


@server.tool(name="add_drawing_view", annotations=CHANGE, description=_desc("add_view"))
def add_drawing_view(kind: Literal["projected", "section", "detail", "model"], of: str | None = None,
                     at_mm: str | None = None, orientation: str | None = None, model: str | None = None,
                     scale: str | None = None, radius_mm: float | None = None, center_mm: str | None = None,
                     label: str | None = None, doc: str | None = None) -> str:
    a = [kind]
    for flag, v in (("--of", of), ("--at", at_mm), ("--orientation", orientation), ("--model", model),
                    ("--scale", scale), ("--radius", radius_mm), ("--center", center_mm), ("--label", label)):
        if v is not None:
            a += [flag, str(v)]
    return _call("add_view", a + _d(doc))


@server.tool(name="dimension_drawing_view", annotations=CHANGE, description=_desc("dimension_view"))
def dimension_drawing_view(view: str | None = None, tidy: bool = True, doc: str | None = None) -> str:
    return _call("dimension_view", (["--view", view] if view else []) + ([] if tidy else ["--no-tidy"]) + _d(doc))


@server.tool(name="add_hole", annotations=CHANGE, description=_desc("hole"))
def add_hole(size: str, at_mm: str, kind: Literal["clearance", "tap", "drill"] = "clearance",
             depth_mm: float | None = None, diameter_mm: float | None = None, name: str | None = None,
             var: str | None = None, doc: str | None = None) -> str:
    a = [size, "--at", at_mm, "--type", kind]
    for flag, v in (("--depth", depth_mm), ("--diameter", diameter_mm), ("--name", name), ("--var", var)):
        if v is not None:
            a += [flag, str(v)]
    return _call("hole", a + _d(doc))


@server.tool(name="worker_status", annotations=READ, description=contract.COMMANDS["status"]["summary"])
def worker_status() -> str:
    return _call("status", [])


@server.tool(name="cancel_script", annotations=CHANGE, description=contract.COMMANDS["cancel"]["summary"])
def cancel_script() -> str:
    return _call("cancel", [])


GUIDE = {"index": "SKILL.md", "library": "SKILL.md"}
GUIDE.update({os.path.splitext(n)[0]: os.path.join("references", n)
              for n in sorted(os.listdir(os.path.join(SKILL, "references"))) if n.endswith(".md")})


@server.tool(name="engineering_guide", annotations=READ,
             description="The engineering method of this skill and its references (pitfalls, verification, "
                         "assemblies, drawings, manufacturing, engineering ...). "
                         "section='index' first; it lists the others.")
def engineering_guide(section: str = "index") -> str:
    rel = GUIDE.get(section)
    if rel is None:
        return f"no section {section!r}; sections: {', '.join(GUIDE)}"
    with open(os.path.join(SKILL, rel), encoding="utf-8") as f:
        text = f.read()
    if section == "index":
        text += "\n\n## Sections of engineering_guide\n" + ", ".join(GUIDE)
    return text


if __name__ == "__main__":
    server.run("stdio")
