"""Company knowledge MCP tools: a plain 'Pro feature' answer without Pro, errors as ToolError, and (when the Pro
repo sits next to this one, as in the developer's checkout) a real search through the Pro engine."""
import asyncio
import os
import sys

import pytest

pytest.importorskip("mcp")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skill", "solidworks-api", "mcp"))
import server  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

TOOLS = {"company_knowledge_search", "company_knowledge_get", "company_knowledge_status", "company_knowledge_scan",
         "company_parts_find", "company_parts_similar"}


def test_tools_are_listed():
    assert TOOLS <= {t.name for t in asyncio.run(server.server.list_tools())}


def test_without_pro_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "KB_DIR", str(tmp_path / "none"))
    with pytest.raises(ToolError, match="Pro feature"):
        server.company_knowledge_search("bend radius")


def test_licence_refusal_says_pro(tmp_path, monkeypatch):
    (tmp_path / "knowledge.py").write_text("class ProRequired(RuntimeError): pass\nraise ProRequired('no')\n")
    monkeypatch.setattr(server, "KB_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "knowledge", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    with pytest.raises(ToolError, match="Pro feature"):
        server.company_knowledge_status()


PRO = os.environ.get("PRO_REPO", os.path.join(os.path.dirname(ROOT), "claude-solidworks-pro-server"))


@pytest.mark.skipif(not os.path.isfile(os.path.join(PRO, "pro", "knowledge", "kb_engine.py")),
                    reason="Pro repo not checked out next to this one")
def test_real_engine_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLSMITH_KB_DIR", str(tmp_path / "kb"))
    monkeypatch.setenv("SOLSMITH_KB_POLICY", str(tmp_path / "policy.json"))
    monkeypatch.setattr(server, "KB_DIR", os.path.join(PRO, "pro", "knowledge"))
    monkeypatch.delitem(sys.modules, "knowledge", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    import pro_license
    monkeypatch.setattr(pro_license, "cached_pro", lambda cfg=None: True)
    docs = tmp_path / "std"
    docs.mkdir()
    (docs / "נוהל כיפוף.md").write_text("# כיפוף\nרדיוס כיפוף מינימלי באלומיניום 5052: פי 1.5 מהעובי.\n",
                                       encoding="utf-8")
    assert '"new": 1' in asyncio.run(server.company_knowledge_scan(add_folder=str(docs)))
    out = server.company_knowledge_search("רדיוס כיפוף באלומיניום")
    assert "נוהל כיפוף.md" in out and '"כיפוף"' in out
    hit_id = int(out.split("[", 2)[1].split("]")[0])
    assert "5052" in server.company_knowledge_get(hit_id)
    assert "1 files" in server.company_knowledge_status()
    assert "SolidWorks files: none" in server.company_parts_find(material="steel")
    with pytest.raises(ToolError, match="no item"):
        server.company_knowledge_get(999999)


def test_solidworks_scan_goes_through_the_worker(tmp_path, monkeypatch):
    (tmp_path / "knowledge.py").write_text("def add_folder(p): pass\n")
    monkeypatch.setattr(server, "KB_DIR", str(tmp_path))
    monkeypatch.delitem(sys.modules, "knowledge", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    sent = {}

    async def fake_run(code, label, timeout_s, ctx=None):
        sent.update(code=code, label=label, timeout=timeout_s)
        return "ok"
    monkeypatch.setattr(server, "run_script", fake_run)
    assert asyncio.run(server.company_knowledge_scan(solidworks=True)) == "ok"
    assert "import knowledge" in sent["code"] and "kb_sw.scan_with_solidworks(sw" in sent["code"]
    assert repr(str(tmp_path)) in sent["code"] and sent["timeout"] == 0
    compile(sent["code"], "x", "exec")
