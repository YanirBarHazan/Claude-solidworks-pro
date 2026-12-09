"""One contract (contracts/worker_commands.json), four places that must agree with it: the worker's dispatch,
the swx.py client, the MCP server and the tab's prompt. Plus the contract's own argument checks."""
import ast
import asyncio
import os
import re
import sys

import pytest

import contract

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(contract.__file__)))
SCRIPTS = os.path.join(SKILL, "scripts")


def src(rel):
    return open(os.path.join(SKILL, rel), encoding="utf-8").read()


def test_contract_shape():
    assert contract.CONTRACT["contract"] == "worker_commands"
    for name, spec in contract.COMMANDS.items():
        assert spec["summary"] and isinstance(spec["changes_model"], bool), name
        for a in spec["args"]:
            assert a["kind"] in ("flag", "option", "number", "path", "list", "text"), (name, a)


def test_worker_has_a_method_for_every_command_and_dispatches_only_through_the_contract():
    tree = ast.parse(src("scripts/swpanel_worker.py"))
    worker = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Worker")
    methods = {f.name for f in worker.body if isinstance(f, ast.FunctionDef)}
    for name, spec in contract.COMMANDS.items():
        if spec.get("control"):          # answered by the reader thread, also while a command runs
            continue
        assert name == "ping" or name in methods, f"contract command {name} has no Worker.{name}"
    s = src("scripts/swpanel_worker.py")
    assert "contract.check(cmd, args)" in s
    assert s.index("contract.check(cmd, args)") < s.index("getattr(w, cmd)(args)")
    ctl = s[s.index("def control(cmd):"):s.index("def reader(")]
    for name, spec in contract.COMMANDS.items():
        if spec.get("control"):
            assert f'"{name}"' in ctl or name == "cancel", f"control command {name} not handled in control()"


def test_swx_documents_every_command():
    doc = src("scripts/swx.py").split('"""')[1]
    for name in contract.COMMANDS:
        assert re.search(rf"swx\.py {name}\b", doc), f"swx.py docstring misses {name}"


def test_panel_prompt_lists_every_user_command():
    p = src("swpanel/PANEL_PROMPT.md")
    for name in contract.COMMANDS:
        if name != "ping":
            assert re.search(rf'"\{{SWX\}}" {name}\b', p), f"PANEL_PROMPT.md misses the {name} command"


@pytest.mark.parametrize("cmd,args", [
    ("set", ["A=1", "B=2.5", "--selected"]), ("fillet", ["2", "--edges", "x", "--name", "F1", "--var", "F1_R"]),
    ("card", []), ("card", ["--full"]), ("info", ["--full"]), ("save", []), ("run", ["x.py"]), ("ping", []),
    ("run", ["x.py", "--timeout", "120"]), ("run", ["--background", "x.py"]), ("status", []), ("cancel", []),
    ("components", ["--full"]), ("mass", []), ("measure", ["--a", "A-1", "--b", "PL_X@B-1"]),
    ("verify", ["mass_kg=1.2", "x=100", "--tol", "2"]), ("verify", []), ("drawing_check", ["--doc", "x.slddrw"]),
    ("export", ["step", "--out", "a.step", "--overwrite"]), ("rebuild", []),
    ("component_state", ["--set", "hide", "--name", "BOLT*"]), ("feature_state", ["--set", "rename", "--name", "A",
                                                                                   "--to", "B"]),
    ("property", []), ("property", ["Part Number=P-100", "Description=Base plate"]), ("material", ["AISI 304"]),
    ("insert_component", ["p.sldprt", "--at", "0,10,0", "--fix"]),
    ("mate", ["--type", "distance", "--a", "PL_A@P-1", "--b", "Front Plane", "--value", "5", "--var", "GAP"]),
    ("replace_component", ["new.sldprt", "--name", "P-1", "--all"]),
    ("make_drawing", ["m.sldasm", "--paper", "A2", "--formats", "pdf,dxf", "--no-bom"]),
    ("open", ["a.sldprt", "--hidden"]), ("close", ["--discard"]), ("save_as", ["b.sldprt", "--copy"]),
    ("configuration", ["--add", "LONG"]), ("component_config", ["--name", "P-1", "--config", "LONG", "--all"]),
    ("sheet", ["--scale", "1:5"]), ("bom", ["--balloons"]), ("chamfer", ["1", "--edges", "z", "--angle", "30"]),
    ("undo", []), ("undo", ["3"]),
    ("pattern_components", ["P-1,Q-1", "--axis", "x", "--count", "4", "--spacing", "50", "--var", "ROW"]),
    ("pattern_components", ["P-1", "--axis", "AX_C@HUB-1", "--count", "6", "--circular"]),
    ("pattern_components", ["--modify", "PAT1", "--count", "5"]),
    ("mirror_components", ["P-*", "--plane", "Right Plane"]),
    ("sweep", ["GAP", "--from", "0", "--to", "10", "--steps", "6", "--a", "A-1", "--b", "B-1", "--keep"]),
    ("add_view", ["detail", "--of", "Drawing View1", "--radius", "10"]), ("add_view", ["model", "--at", "300,200"]),
    ("dimension_view", ["--view", "Drawing View1"]), ("dimension_view", []),
    ("hole", ["M6", "--at", "10,0,5;30,0,5", "--type", "tap"]),
    ("hole", ["M8", "--at", "0,0,0", "--depth", "12", "--var", "H_D"])])
def test_contract_accepts(cmd, args):
    contract.check(cmd, args)


@pytest.mark.parametrize("cmd,args", [
    ("active", []), ("__init__", []), ("set", []), ("set", ["A"]), ("fillet", ["x"]), ("fillet", []),
    ("fillet", ["2", "--edges", "q"]), ("fillet", ["2", "--name"]), ("save", ["x"]), ("card", ["--bogus"]),
    ("run", []), ("run", ["x.py", "--timeout", "soon"]), ("run", ["x.py", "--timeout"]), ("cancel", ["now"]),
    ("measure", ["--a", "A-1"]), ("component_state", ["--set", "delete", "--name", "A"]),
    ("component_state", ["--name", "A"]), ("feature_state", ["--set", "delete", "--name", "F"]), ("export", []),
    ("material", []), ("mate", ["--type", "glue", "--a", "A", "--b", "B"]), ("mate", ["--a", "A", "--b", "B"]),
    ("verify", ["mass"]), ("verify", ["--tol", "x"]), ("insert_component", []), ("make_drawing", []),
    ("replace_component", ["new.sldprt"]), ("components", ["x"]), ("open", []), ("close", ["x"]),
    ("save_as", []), ("component_config", ["--name", "P-1"]), ("chamfer", []), ("chamfer", ["1", "--edges", "w"]),
    ("undo", ["many"]), ("pattern_components", ["P-1", "--count", "x"]), ("mirror_components", ["P-1"]),
    ("mirror_components", ["--plane", "Right Plane"]), ("sweep", ["GAP", "--from", "0"]),
    ("sweep", ["GAP", "--from", "a", "--to", "2"]), ("add_view", []), ("add_view", ["exploded"]),
    ("dimension_view", ["x"]), ("revision", ["x"]), ("hole", ["M6"]), ("hole", ["M6", "--at", "0,0,0", "--type", "bore"])])
def test_contract_rejects(cmd, args):
    with pytest.raises(contract.ContractError):
        contract.check(cmd, args)


def test_swx_refuses_before_sending():
    import swx
    r = swx.call("active", [])
    assert r["ok"] is False and "unknown command" in r["result"]


mcp = pytest.importorskip("mcp")


def test_mcp_server_has_one_tool_per_command():
    sys.path.insert(0, os.path.join(SKILL, "mcp"))
    import server
    tools = {t.name for t in asyncio.run(server.server.list_tools())}
    assert set(server.TOOL_FOR) == set(contract.COMMANDS)
    assert set(server.TOOL_FOR.values()) <= tools
    assert "engineering_guide" in tools


def test_mcp_stdio_round_trip():
    """Start the server as a client would (stdio), list its tools and call one."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(command=sys.executable, args=[os.path.join(SKILL, "mcp", "server.py")])
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                res = await s.call_tool("engineering_guide", {"section": "index"})
                return names, res.content[0].text
    names, text = asyncio.run(asyncio.wait_for(go(), 60))
    assert "model_card" in names and "model_snapshot" in names
    assert "SolidWorks through the API" in text and "Sections of engineering_guide" in text


def test_swx_waits_for_a_busy_worker(monkeypatch):
    """Many agents at once: a refused connection is retried, not reported as 'worker not running'."""
    import swx
    tries = []

    def fake(addr, timeout):
        tries.append(addr)
        if len(tries) < 3:
            raise ConnectionRefusedError
        return "SOCKET"
    monkeypatch.setattr(swx.socket, "create_connection", fake)
    monkeypatch.setattr(swx.time, "sleep", lambda s: None)
    assert swx.connect(1234, wait=10) == "SOCKET" and len(tries) == 3


def test_swx_gives_up_on_a_dead_worker(monkeypatch):
    import swx

    def refused(addr, timeout):
        raise ConnectionRefusedError
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(swx.socket, "create_connection", refused)
    monkeypatch.setattr(swx.time, "sleep", lambda s: None)
    monkeypatch.setattr(swx.time, "time", lambda: next(clock))
    assert swx.connect(1234, wait=30) is None
    assert swx.connect(None) is None
