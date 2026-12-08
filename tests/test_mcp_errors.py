"""A failed worker command reaches the MCP client as an error (is_error), not as a success that says FAILED."""
import os
import sys

import pytest

pytest.importorskip("mcp")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skill", "solidworks-api", "mcp"))
import server  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402


def test_failed_command_raises_tool_error(monkeypatch):
    monkeypatch.setattr(server.swx, "ensure_worker", lambda: True)
    monkeypatch.setattr(server.swx, "call", lambda cmd, args: {"ok": False, "result": {"error": "KeyError: X is not a global"}, "s": 0.1})
    with pytest.raises(ToolError, match="not a global"):
        server._call("set", ["X=1"])


def test_ok_command_returns_text(monkeypatch):
    monkeypatch.setattr(server.swx, "ensure_worker", lambda: True)
    monkeypatch.setattr(server.swx, "call", lambda cmd, args: {"ok": True, "result": {"rev": "33.0.0"}, "s": 0})
    assert "33.0.0" in server._call("ping", [])
