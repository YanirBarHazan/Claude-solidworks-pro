"""swx tells the user why there is no worker, and does not wait for one when SolidWorks cannot be reached."""
import time

import swx


def test_unreachable_solidworks_returns_at_once(monkeypatch):
    monkeypatch.setattr(swx, "call", lambda cmd, args: {"ok": False})
    monkeypatch.setattr(swx, "sw_state", lambda: "unreachable")
    t = time.time()
    assert swx.ensure_worker() is False
    assert time.time() - t < 1
    assert "close SolidWorks and open it again" in swx.why_no_worker()


def test_not_running_hint(monkeypatch):
    monkeypatch.setattr(swx, "sw_state", lambda: "not running")
    assert "not open" in swx.why_no_worker()
