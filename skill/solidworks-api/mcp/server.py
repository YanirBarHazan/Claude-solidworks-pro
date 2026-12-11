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

import brief  # noqa: E402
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
            "asm_check": "assembly_check", "release_check": "release_check", "bom": "export_bom",
            "close": "close_background_documents", "gate": "acceptance_gate",
            "comp": "component_info", "mate": "add_mate", "move": "move_component", "measure": "measure",
            "unmate": "delete_mate"}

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
9. Company standards first: before choosing a material, bend radius, tolerance, fastener, finish or weld, call
   company_knowledge_search (Pro, local) and quote the rule with its source. Nothing found: say so.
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
        out.append(brief.dumps(res, 10 ** 6 if "--full" in args else brief.LIST_MAX))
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
def assembly_check(interference: bool = False, full: bool = False, doc: str | None = None,
                   motion: str | None = None) -> str:
    return _call("asm_check", (["--interference"] if interference else []) + (["--full"] if full else [])
                 + (["--motion", motion] if motion else []) + (["--doc", doc] if doc else []))


@server.tool(name="acceptance_gate", annotations=READ, description=contract.COMMANDS["gate"]["summary"])
def acceptance_gate(plan: str, only: str | None = None, lang: Literal["he", "en"] = "en") -> str:
    return _call("gate", ["--plan", plan] + (["--only", only] if only else []) + ["--lang", lang])


@server.tool(name="component_info", annotations=READ, description=contract.COMMANDS["comp"]["summary"])
def component_info(component: str, full: bool = False, doc: str | None = None) -> str:
    return _call("comp", [component] + (["--full"] if full else []) + (["--doc", doc] if doc else []))


@server.tool(name="add_mate", annotations=CHANGE, description=contract.COMMANDS["mate"]["summary"])
def add_mate(kind: str, ref_a: str, ref_b: str, dist_mm: float | None = None, align: str | None = None,
             flip: bool = False, min_mm: float | None = None, max_mm: float | None = None,
             doc: str | None = None) -> str:
    return _call("mate", [kind, ref_a, ref_b] + (["--dist", str(dist_mm)] if dist_mm is not None else [])
                 + (["--align", align] if align else []) + (["--flip"] if flip else [])
                 + (["--min", str(min_mm), "--max", str(max_mm)] if min_mm is not None and max_mm is not None else [])
                 + (["--doc", doc] if doc else []))


@server.tool(name="move_component", annotations=CHANGE, description=contract.COMMANDS["move"]["summary"])
def move_component(component: str, to: str | None = None, by: str | None = None, rot: str | None = None,
                   doc: str | None = None) -> str:
    return _call("move", [component] + (["--to", to] if to else []) + (["--by", by] if by else [])
                 + (["--rot", rot] if rot else []) + (["--doc", doc] if doc else []))


@server.tool(name="measure", annotations=READ, description=contract.COMMANDS["measure"]["summary"])
def measure(ref_a: str, ref_b: str, doc: str | None = None) -> str:
    return _call("measure", [ref_a, ref_b] + (["--doc", doc] if doc else []))


@server.tool(name="delete_mate", annotations=CHANGE, description=contract.COMMANDS["unmate"]["summary"])
def delete_mate(mate: str, doc: str | None = None) -> str:
    return _call("unmate", [mate] + (["--doc", doc] if doc else []))


@server.tool(name="release_check", annotations=READ, description=contract.COMMANDS["release_check"]["summary"])
def release_check(quick: bool = False, props: str | None = None, out_dir: str | None = None,
                  lang: Literal["he", "en"] = "en", doc: str | None = None) -> str:
    return _call("release_check", (["--quick"] if quick else []) + (["--props", props] if props else [])
                 + (["--out", out_dir] if out_dir else []) + ["--lang", lang] + (["--doc", doc] if doc else []))


@server.tool(name="export_bom", annotations=CHANGE, description=contract.COMMANDS["bom"]["summary"])
def export_bom(out: str | None = None, props: str | None = None, lang: Literal["he", "en"] = "en",
               doc: str | None = None) -> str:
    return _call("bom", (["--out", out] if out else []) + (["--props", props] if props else []) + ["--lang", lang]
                 + (["--doc", doc] if doc else []))


@server.tool(name="engineering_calc", annotations=READ,
             description="An engineering calculation that shows its work: every result with its formula, the "
                         "numbers put in, the unit and the source; optionally an Excel file with live formulas. "
                         "No SolidWorks needed. calc: 'list' for the calculations and their inputs, or one of them "
                         "(bolt, torque, thermal, snap); inputs: {symbol: value}, units mm, N, MPa, kW, rpm, °C. "
                         "Show the lines with the formulas and sources to the user; never only the result.")
def engineering_calc(calc: str, inputs: dict[str, str | float] | None = None, xlsx: str | None = None,
                     lang: Literal["he", "en"] = "en") -> str:
    import calc as calcs
    if calc == "list":
        return "\n".join(f"{n}: {s['title'][1]}; inputs " + ", ".join(
            f"{i[0]} ({i[2]}, {i[3]}{', default ' + str(i[4]) if i[4] is not None else ''})" for i in s["inputs"])
            for n, s in calcs.CALCS.items())
    try:
        res = calcs.compute(calc, inputs or {}, lang)
        if xlsx:
            res["xlsx"] = calcs.write_xlsx(xlsx, [res], lang)
    except (KeyError, ValueError) as e:
        raise ToolError(f"calc: {e}") from None
    return "\n".join(res["lines"]) + (f"\nExcel: {res['xlsx']}" if res.get("xlsx") else "")
@server.tool(name="close_background_documents", annotations=CHANGE,
             description=contract.COMMANDS["close"]["summary"])
def close_background_documents(under: str | None = None, doc: str | None = None) -> str:
    if not under and not doc:
        raise ToolError("give under (a folder) or doc (a file path)")
    return _call("close", (["--under", under] if under else []) + (["--doc", doc] if doc else []))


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


# ---------------------------------------------------------------- company knowledge (Pro, local only)
# The index and its code live in the Pro bundle (pro/knowledge). It runs in this process, reads only files on this
# PC and sends nothing anywhere; without Pro the tools answer with one line saying so.

KB_DIR = os.path.join(SKILL, "pro", "knowledge")
KB_OFF = ("Company knowledge is a SolSmith Pro feature and Pro is not active on this PC. "
          "Answer from general engineering practice and say that no company standard was checked.")


def _kb():
    if not os.path.isfile(os.path.join(KB_DIR, "knowledge.py")):
        raise ToolError(KB_OFF)
    if KB_DIR not in sys.path:
        sys.path.insert(0, KB_DIR)
    try:
        import knowledge
    except Exception as e:  # noqa: BLE001 - ProRequired from the licence guard, or a broken bundle
        raise ToolError(KB_OFF if type(e).__name__ == "ProRequired" else f"company knowledge unavailable: {e}")
    return knowledge


def _kb_run(fn):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ == "KbError":
            raise ToolError(str(e))
        raise


@server.tool(name="company_knowledge_search", annotations=READ,
             description="Search the company's own standards, procedures and tables (local index on this PC) "
                         "before choosing a material, bend radius, tolerance, fastener, finish or weld, and when the "
                         "user says 'our standard'. Words in Hebrew or English; try a second wording if nothing "
                         "fits. Each hit: [id] file, page/sheet, heading, snippet. Quote the rule and name the "
                         "source. kind: pdf / docx / xlsx / pptx / md / txt / csv.")
def company_knowledge_search(query: str, kind: str | None = None, limit: int = 8) -> str:
    k = _kb()
    return _kb_run(lambda: k.format_search(k.search(query, limit=max(1, min(limit, 30)), kind=kind)))


@server.tool(name="company_knowledge_get", annotations=READ,
             description="The full text of a company_knowledge_search hit (by its [id]), with file and page; "
                         "context=1 adds the passage before and after.")
def company_knowledge_get(id: int, context: int = 0) -> str:
    k = _kb()
    return _kb_run(lambda: json.dumps(k.get(id, context=max(0, min(context, 3))), ensure_ascii=False, indent=1))


@server.tool(name="company_knowledge_status", annotations=READ,
             description="Which folders the company knowledge index covers, how many files, last update, "
                         "skipped files and why.")
def company_knowledge_status() -> str:
    k = _kb()
    return _kb_run(lambda: k.format_status(k.status()))


@server.tool(name="company_knowledge_scan", annotations=CHANGE,
             description="Update the company knowledge index (only new or changed files are read). add_folder: a "
                         "folder the user asked to include, indexed from now on. solidworks=true also reads new / "
                         "changed SolidWorks parts, assemblies and drawings through the running SolidWorks "
                         "(read-only, no window; a few seconds per file - tell the user before a big first scan). "
                         "Reads files only; changes none.")
async def company_knowledge_scan(add_folder: str | None = None, solidworks: bool = False,
                                 ctx: Context | None = None) -> str:
    k = _kb()
    if add_folder:
        await asyncio.to_thread(_kb_run, lambda: k.add_folder(add_folder))
    if not solidworks:
        return await asyncio.to_thread(_kb_run, lambda: json.dumps(k.scan(), ensure_ascii=False))
    code = (f"import json, sys\nsys.path.insert(0, {KB_DIR!r})\nimport knowledge  # Pro licence check\n"
            "import kb_sw\nprint(json.dumps(kb_sw.scan_with_solidworks(sw, step=step), ensure_ascii=False))\n")
    return await run_script(code, label="company-knowledge-scan", timeout_s=0, ctx=ctx)


def _sz(v):
    return [float(x) for x in v] if v else None


@server.tool(name="company_parts_find", annotations=READ,
             description="Find the company's SolidWorks parts / assemblies / drawings in the local index by fields: "
                         "text (names, properties, notes), kind (part / assembly / drawing), material (contains), "
                         "max_size / min_size [a, b, c] mm in any orientation. Before modelling a new part, look for "
                         "an existing one. Each: file, part no, description, material, size, mass.")
def company_parts_find(text: str | None = None, kind: str | None = None, material: str | None = None,
                       max_size: list[float] | None = None, min_size: list[float] | None = None,
                       limit: int = 20) -> str:
    k = _kb()
    return _kb_run(lambda: k.format_parts(k.find_parts(text=text, kind=kind, material=material,
                                                       min_size=_sz(min_size), max_size=_sz(max_size),
                                                       limit=max(1, min(limit, 100))), "SolidWorks files"))


@server.tool(name="company_parts_similar", annotations=READ,
             description="Company parts closest in shape (box sides, volume, area) to an indexed file (path) or to "
                         "numbers (size [a, b, c] mm, volume mm3). distance 0 = same, 0.05 ~ 5 % apart. Use it to "
                         "reuse an existing part instead of drawing a new one.")
def company_parts_similar(path: str | None = None, size: list[float] | None = None, volume: float | None = None,
                          limit: int = 8) -> str:
    k = _kb()
    return _kb_run(lambda: k.format_parts(k.similar(path=path, size=_sz(size), volume=volume,
                                                    limit=max(1, min(limit, 50))), "Closest"))


if __name__ == "__main__":
    server.run("stdio")
