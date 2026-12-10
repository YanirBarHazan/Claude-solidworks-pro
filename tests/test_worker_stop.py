"""Stopping a running script without killing the warm worker (swctl.py + swpanel_worker.serve), tested without
SolidWorks: the real worker loop, real sockets and the real swx.py client, with a stand-in for SolidWorks.

What must hold:
- `cancel` stops a running script at its next Python step, also one stuck in a loop that never calls step();
- a script's `except Exception` cannot swallow the stop;
- a timeout stops it the same way; a caller that goes away (killed Claude call) stops it too;
- `status` and `ping` answer at once while a script runs;
- after a stop the worker keeps serving, with CommandInProgress reset."""
import importlib
import os
import sys
import threading
import time
import types

import pytest

import swctl


# ---------------------------------------------------------------- swctl.Control alone
def test_step_is_a_no_op_outside_the_worker():
    assert swctl.CTL is None
    swctl.step("anything", 1, 2)


def test_cooperative_stop_at_step():
    ctl = swctl.Control()
    ctl.begin("run", ["x.py"], cancellable=True)
    ctl.step("extrude BASE", 1, 3)
    r = ctl.cancel("user")
    assert r["cancelled"] and r["running"]["step"] == "extrude BASE" and r["running"]["of"] == [1, 3]
    with pytest.raises(swctl.Cancelled):
        ctl.step("cut HOLE", 2, 3)
    ctl.end()
    ctl.end()                                    # idempotent
    assert ctl.status() == {"busy": False, "last": ctl.last} and ctl.last["stop"] == "user"


def test_a_short_command_cannot_be_stopped():
    ctl = swctl.Control()
    ctl.begin("set", ["A=1"], cancellable=False)
    r = ctl.cancel()
    assert not r["cancelled"] and "cannot be stopped" in r["why"]
    ctl.step("x")                                # no raise
    ctl.end()
    assert ctl.cancel() == {"cancelled": False, "why": "nothing running"}


def _run_in_thread(ctl, body, timeout=None):
    out = {}

    def go():
        ctl.begin("run", [], cancellable=True, timeout=timeout)
        try:
            try:
                body()
                out["result"] = "finished"
            finally:
                ctl.end()
        except swctl.Cancelled:
            ctl.end()
            out["result"] = f"stopped: {ctl.last['stop']}"
    t = threading.Thread(target=go)
    t.start()
    return t, out


def test_stop_reaches_a_loop_that_never_calls_step_and_is_not_swallowed():
    ctl = swctl.Control()

    def stubborn():
        while True:
            try:
                sum(range(1000))
            except Exception:                    # a script that "handles errors": must not eat the stop
                pass
    t, out = _run_in_thread(ctl, stubborn)
    time.sleep(0.2)
    assert ctl.status()["busy"]
    assert ctl.cancel("user")["cancelled"]
    t.join(5)
    assert not t.is_alive() and out["result"] == "stopped: user"


def test_timeout_stops_it():
    ctl = swctl.Control()
    t, out = _run_in_thread(ctl, lambda: [sum(range(1000)) for _ in iter(int, 1)], timeout=0.3)
    t.join(5)
    assert not t.is_alive() and out["result"] == "stopped: timeout"
    assert ctl.last["stop"] == "timeout"


def test_a_stop_for_an_old_job_does_not_hit_the_next_one():
    ctl = swctl.Control()
    old = ctl.begin("run", [], cancellable=True)
    ctl.end()
    ctl.begin("run", [], cancellable=True)
    assert ctl.cancel("client gone", job=old) == {"cancelled": False, "why": "nothing running"}
    ctl.end()


# ---------------------------------------------------------------- the worker loop, end to end
class FakeSW:
    """Just what the worker touches outside the commands."""
    def __init__(self):
        self.CommandInProgress = False
        self.ActiveDoc = None

    def RevisionNumber(self):
        return "33.1.0"

    def GetFirstDocument(self):
        return None


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    """The real swpanel_worker module with stand-ins for pywin32 / SolidWorks, serving on a real socket."""
    stubs = {
        "pythoncom": types.SimpleNamespace(CoInitialize=lambda: None),
        "daylog": types.SimpleNamespace(begin=lambda *a, **k: None, end=lambda *a, **k: None),
        "swcad": types.SimpleNamespace(PartBuilder=object),
    }
    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(sys.modules["sw_common"], "BACKGROUND", False, raising=False)
    sys.modules.pop("swpanel_worker", None)
    wmod = importlib.import_module("swpanel_worker")
    import swx
    monkeypatch.setattr(wmod, "PANEL", str(tmp_path))
    monkeypatch.setattr(swx, "PANEL", str(tmp_path))

    w = wmod.Worker.__new__(wmod.Worker)
    w.sw = FakeSW()
    threading.Thread(target=wmod.serve, kwargs={"worker": w}, daemon=True).start()
    t0 = time.time()
    while not os.path.exists(tmp_path / "worker.json") and time.time() - t0 < 5:
        time.sleep(0.02)
    yield types.SimpleNamespace(mod=wmod, w=w, swx=swx, dir=tmp_path)
    try:
        wmod.CTL.cancel("test over")
    except Exception:
        pass
    swctl.CTL = None
    sys.modules.pop("swpanel_worker", None)


def script(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return str(p)


def in_background(fn, *a):
    box = {}
    t = threading.Thread(target=lambda: box.update(r=fn(*a)), daemon=True)
    t.start()
    return t, box


def wait_busy(swx, timeout=5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = swx.call("status", [])["result"]
        if r.get("busy"):
            return r
        time.sleep(0.05)
    raise AssertionError("never busy")


def test_cancel_stops_a_running_script_and_the_worker_keeps_serving(worker):
    swx = worker.swx
    assert swx.call("ping", [])["result"] == {"rev": "33.1.0"}
    loop = script(worker.dir, "loop.py",
                  "i = 0\nwhile True:\n    i += 1\n    if i % 1000 == 0:\n        step('feature %d' % i)\n")
    t, box = in_background(swx.call, "run", [loop])
    st = wait_busy(swx)
    assert st["cmd"] == "run"
    assert swx.call("ping", [])["result"]["busy"] is True          # answers at once while busy
    r = swx.call("cancel", [])
    assert r["ok"] and r["result"]["cancelled"]
    t.join(10)
    res = box["r"]
    assert res["ok"] is False and res["result"]["stopped"] == "user"
    assert res["result"]["last_step"].startswith("feature ")
    assert worker.w.sw.CommandInProgress is False
    ok = script(worker.dir, "ok.py", "print('still here')\n")
    r2 = swx.call("run", [ok])
    assert r2["ok"] and "still here" in r2["printed"]


def test_timeout_from_the_command_line(worker):
    swx = worker.swx
    loop = script(worker.dir, "spin.py", "while True:\n    pass\n")
    r = swx.call("run", [loop, "--timeout", "0.5"])
    assert r["ok"] is False and r["result"]["stopped"] == "timeout" and "hint" in r["result"]


def test_a_caller_that_goes_away_stops_its_script(worker, monkeypatch):
    """Claude's Bash call killed or timed out -> its swx.py process ends -> the socket closes -> stop."""
    import json
    import socket
    swx = worker.swx
    loop = script(worker.dir, "orphan.py", "while True:\n    pass\n")
    w = json.load(open(worker.dir / "worker.json"))
    s = socket.create_connection(("127.0.0.1", w["port"]))
    s.sendall((json.dumps({"token": w["token"], "cmd": "run", "args": [loop]}) + "\n").encode())
    wait_busy(swx)
    s.close()                                                      # the client dies
    t0 = time.time()
    while swx.call("status", [])["result"].get("busy") and time.time() - t0 < 5:
        time.sleep(0.05)
    st = swx.call("status", [])["result"]
    assert not st["busy"] and st["last"]["stop"] == "client gone"


def test_script_errors_still_come_back_as_errors(worker):
    swx = worker.swx
    bad = script(worker.dir, "bad.py", "raise ValueError('boom')\n")
    r = swx.call("run", [bad])
    assert r["ok"] is False and r["result"]["error"] == "ValueError: boom"
    assert r["result"]["script_line"] == "line 1: raise ValueError('boom')"
    assert swx.call("status", [])["result"]["busy"] is False


def test_swx_sends_the_script_path_absolute_and_keeps_the_timeout_value(worker, monkeypatch):
    sent = {}
    real = worker.swx.contract.check

    def spy(cmd, args):
        sent[cmd] = list(args)
        return real(cmd, args)
    ok = script(worker.dir, "fine.py", "pass\n")
    monkeypatch.chdir(worker.dir)
    monkeypatch.setattr(worker.mod.contract, "check", spy)
    assert worker.swx.call("run", ["--timeout", "30", "fine.py"])["ok"]
    assert sent["run"][:2] == ["--timeout", "30"] and os.path.isabs(sent["run"][2])
    assert os.path.samefile(sent["run"][2], ok)


def test_mcp_run_script_finishes_and_a_cancelled_call_stops_the_script(worker, monkeypatch, tmp_path):
    """MCP clients cancel a tool call (notifications/cancelled): the script in the worker must stop too."""
    pytest.importorskip("mcp")
    import asyncio
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(swctl.__file__))), "mcp"))
    import server
    monkeypatch.setattr(server.os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)
    monkeypatch.setattr(server, "PROGRESS_EVERY", 0.1)

    async def go():
        done = await server.run_script("print('hello from mcp')", label="t")
        task = asyncio.ensure_future(server.run_script("while True:\n    pass\n", label="spin"))
        await asyncio.to_thread(wait_busy, worker.swx)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return done
    out = asyncio.run(asyncio.wait_for(go(), 20))
    assert "hello from mcp" in out and "[ok" in out
    t0 = time.time()
    while worker.swx.call("status", [])["result"].get("busy") and time.time() - t0 < 5:
        time.sleep(0.05)
    st = worker.swx.call("status", [])["result"]
    assert not st["busy"] and st["last"]["stop"] in ("user", "client gone")


def test_a_misspelled_library_call_is_refused_before_anything_runs(worker):
    swx = worker.swx
    typo = script(worker.dir, "typo.py", "print('ran')\npb = PartBuilder(sw, {})\npb.extrud('SK', 5, 'BASE')\n")
    r = swx.call("run", [typo])
    assert r["ok"] is False and r["result"]["ran"] is False
    assert "pb.extrud" in r["result"]["refused"] and "did you mean extrude" in r["result"]["refused"]
    assert "ran" not in r["printed"]                               # not one line of it ran


def test_a_script_saved_with_a_bom_runs(worker):
    p = worker.dir / "bom.py"
    p.write_bytes("\ufeffprint('bom ok')\n".encode("utf-8"))
    r = worker.swx.call("run", [str(p)])
    assert r["ok"] and "bom ok" in r["printed"]


def test_the_users_commands_go_before_background_agents(worker, monkeypatch):
    """8 agents queued must not make the user's small change wait for all of them (only for the one running)."""
    swx = worker.swx
    order = worker.dir / "order.txt"
    gate = worker.dir / "gate"
    hold = script(worker.dir, "hold.py",
                  f"import os, time\nwhile not os.path.exists({str(gate)!r}):\n    time.sleep(0.02)\n")
    agent = script(worker.dir, "agent.py", f"open({str(order)!r}, 'a').write('agent ')\n")
    user = script(worker.dir, "user.py", f"open({str(order)!r}, 'a').write('user ')\n")
    t0, _ = in_background(swx.call, "run", [hold])
    wait_busy(swx)
    monkeypatch.setenv("SWX_PRIORITY", "low")
    t1, _ = in_background(swx.call, "run", [agent])             # the agent asks first
    time.sleep(0.3)
    monkeypatch.delenv("SWX_PRIORITY")
    t2, _ = in_background(swx.call, "run", [user])              # the user asks second
    time.sleep(0.3)
    gate.write_text("go")
    for t in (t0, t1, t2):
        t.join(10)
    assert order.read_text() == "user agent "


# ---------------------------------------------------------------- asm_check (read-only assembly health)
class FakeAsm:
    dirty = False           # SolidWorks sets the save flag when the interference tool is done

    def GetSaveFlag(self):
        return self.dirty

    def GetType(self):
        return 2

    def GetTitle(self):
        return "FRAME.SLDASM"


def test_asm_check_reports_hold_mates_and_interference(worker, monkeypatch):
    fake = types.SimpleNamespace(
        check_held=lambda doc, log, raise_on_fail: [
            {"name": "FRAME.SLDASM", "ok": False, "fixed": [f"BEAM-{i}" for i in range(14)], "mated": 3,
             "floating": [], "subs": 1, "why": "14 components Fixed"},
            {"name": "SUB.SLDASM", "ok": True, "fixed": ["SKEL-1"], "mated": 8, "floating": [], "subs": 0}],
        mate_errors=lambda doc: [("Distance7", 0, True)],
        interferences=lambda asm: setattr(asm, "dirty", True) or [
            (frozenset({"PIN", "HINGE"}), 2.0), (frozenset({"PIN", "HINGE"}), 1.5), (frozenset({"LEG", "WHEEL"}), 40.0)])
    monkeypatch.setitem(sys.modules, "asmtools", fake)
    monkeypatch.setattr(worker.mod, "T", lambda o, iface: o)
    worker.w.sw.ActiveDoc = FakeAsm()
    r = worker.swx.call("asm_check", [])["result"]
    assert r["held_ok"] is False and r["interference"].startswith("not checked")
    top = r["assemblies"][0]
    assert top["fixed"] == 14 and len(top["fixed_names"]) == 10 and top["why"] == "14 components Fixed"
    assert r["mate_errors"] == [{"mate": "Distance7", "error": 0, "warning": True}]
    r = worker.swx.call("asm_check", ["--interference", "--full"])["result"]
    assert r["interference"] == {"pairs": 2, "rows": [{"components": ["LEG", "WHEEL"], "mm3": 40.0},
                                                      {"components": ["HINGE", "PIN"], "mm3": 3.5}]}
    assert "closing without saving is safe" in r["note"]
    assert len(r["assemblies"][0]["fixed_names"]) == 14


def test_asm_check_motion_turns_the_driver_and_says_when_not_checked(worker, monkeypatch):
    calls = {}

    def motion(sw, doc, driver, follow, **k):
        calls.update(driver=driver, follow=follow, **k)
        return {"ok": False, "rows": [], "problems": ["at 15 deg: driver turned 0.00 deg of the 15 asked"]}
    fake = types.SimpleNamespace(
        check_held=lambda doc, log, raise_on_fail: [],
        mate_errors=lambda doc: [],
        parse_motion=lambda spec: ("SUN-1", {"CARRIER-1": 0.2}),
        motion_check=motion)
    monkeypatch.setitem(sys.modules, "asmtools", fake)
    monkeypatch.setattr(worker.mod, "T", lambda o, iface: o)
    worker.w.sw.ActiveDoc = FakeAsm()
    r = worker.swx.call("asm_check", [])["result"]
    assert r["motion"].startswith("not checked")
    r = worker.swx.call("asm_check", ["--motion", "SUN-1:CARRIER-1=0.2", "--angles", "10,20"])["result"]
    assert r["motion"]["ok"] is False and calls["driver"] == "SUN-1"
    assert calls["angles"] == (10.0, 20.0) and calls["axis"] == (0, 0, 1) and calls["interference"] is False


def test_asm_check_refuses_a_part(worker, monkeypatch):
    monkeypatch.setattr(worker.mod, "T", lambda o, iface: o)
    worker.w.sw.ActiveDoc = types.SimpleNamespace(GetType=lambda: 1, GetTitle=lambda: "P.SLDPRT")
    r = worker.swx.call("asm_check", [])
    assert r["ok"] is False and "not an assembly" in r["result"]["error"]


def test_check_held_still_raises_by_default(monkeypatch):
    """The gate builds rely on (rule 3) is unchanged; raise_on_fail=False only reports."""
    for name, mod in {"pythoncom": types.SimpleNamespace(),
                      "win32com": types.SimpleNamespace(), "win32com.client": types.SimpleNamespace(VARIANT=None)}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    sc = sys.modules["sw_common"]
    for attr in ("new_doc", "save_as", "OUT"):
        monkeypatch.setattr(sc, attr, None, raising=False)
    monkeypatch.setattr(sc, "swconst", types.SimpleNamespace(constants=types.SimpleNamespace()), raising=False)
    sys.modules.pop("asmtools", None)
    asmtools = importlib.import_module("asmtools")
    monkeypatch.setattr(asmtools, "held_stats", lambda d: {"name": "A", "fixed": ["X-1", "Y-1"], "mated": 0,
                                                           "floating": ["Z-1"], "subs": []})
    doc = types.SimpleNamespace(GetPathName=lambda: "A.SLDASM", GetTitle=lambda: "A")
    with pytest.raises(RuntimeError, match="HOLD FAIL"):
        asmtools.check_held(doc, log=False)
    out = asmtools.check_held(doc, log=False, raise_on_fail=False)
    assert out[0]["ok"] is False and "2 components Fixed" in out[0]["why"] and "1 floating" in out[0]["why"]
    sys.modules.pop("asmtools", None)


# ---------------------------------------------------------------- gate (acceptance of a build plan)
GATE_PLAN = {"parts": {"sun": {"file": "sun.SLDPRT", "accept": {"volume_mm3": 6617, "bbox_mm": [28, 28, 42]}},
                       "ring": {"file": "ring.SLDPRT", "accept": {"volume_mm3": 56156}}},
             "assembly": {"file": "box.SLDASM", "accept": {"interference": {"designed": []},
                                                         "motion": {"spec": "SUN-1:CARRIER-1=0.2", "angles": [15, 40]}}}}


def test_worker_gate_measures_the_plan(worker, monkeypatch, tmp_path):
    (tmp_path / "sun.SLDPRT").write_text("x")
    (tmp_path / "box.SLDASM").write_text("x")
    plan = tmp_path / "plan.json"
    import json
    plan.write_text(json.dumps(GATE_PLAN), encoding="utf-8")
    w = worker.w
    monkeypatch.setattr(type(w), "target", lambda self, a: (types.SimpleNamespace(path=a[1]), []), raising=False)
    monkeypatch.setattr(type(w), "size", lambda self, d: {"bodies": 1, "bbox_mm": [28, 28, 42], "volume_mm3": 6620},
                        raising=False)
    monkeypatch.setattr(type(w), "errors", lambda self, d: [], raising=False)
    seen = {}

    def asm_check(self, a):
        seen["args"] = a
        return {"held_ok": True, "mate_errors": [], "interference": {"pairs": 0, "rows": []},
                "motion": {"ok": True, "problems": []}}
    monkeypatch.setattr(type(w), "asm_check", asm_check, raising=False)
    r = worker.swx.call("gate", ["--plan", str(plan), "--lang", "en"])["result"]
    st = {row["check"]: row["status"] for row in r["rows"]}
    assert st["sun: volume"] == "pass" and st["ring: file"] == "fail" and r["verdict"] == "fail"
    assert "--motion" in seen["args"] and "--interference" in seen["args"] and "15,40" in seen["args"]
    assert r["card"][0] == "[Fail] Acceptance gate: fail"


def test_a_background_agent_may_not_close_documents_but_the_user_may(worker):
    """Live 2026-12-09: an agent's CloseDoc while another agent worked crashed SolidWorks 2025."""
    swx = worker.swx
    body = "print('ran')\nx = 1\nsw.CloseDoc('planetary_gearbox.SLDASM')\n"
    r = swx.call("run", [script(worker.dir, "close.py", body), "--background"])
    assert r["ok"] is False and r["result"]["ran"] is False
    assert "line 3" in r["result"]["refused"] and "never close" in r["result"]["refused"]
    assert "ran" not in r["printed"]
    ok = swx.call("run", [script(worker.dir, "close2.py", "print('ran')\n")])     # no close: runs
    assert ok["ok"] and "ran" in ok["printed"]


def test_a_closed_solidworks_gives_a_clear_answer_and_frees_the_worker(worker, monkeypatch):
    exits = []
    monkeypatch.setattr(worker.mod, "EXIT", exits.append)

    def gone():
        raise Exception(-2147023174, "The RPC server is unavailable.", None, None)
    worker.w.sw.RevisionNumber = gone
    r = worker.swx.call("ping", [])
    assert not r["ok"] and r["result"] == worker.mod.SW_GONE
    t0 = time.time()
    while not exits and time.time() - t0 < 5:
        time.sleep(0.02)
    assert exits == [3] and not os.path.exists(worker.dir / "worker.json")


def test_worker_forgets_the_scripts_own_modules_before_a_run(worker, tmp_path):
    """Live 2026-12-10: a helper next to the script was edited, the warm worker kept the old copy."""
    helper = tmp_path / "proj" / "matelib_x.py"
    helper.parent.mkdir()
    helper.write_text("V = 1\n")
    sys.path.insert(0, str(helper.parent))
    try:
        import matelib_x
        assert matelib_x.V == 1
        gone = worker.mod.forget_user_modules(str(helper.parent / "build.py"))
        assert "matelib_x" in gone and "matelib_x" not in sys.modules
        assert worker.mod.forget_user_modules(os.path.join(worker.mod.HERE, "x.py")) == []   # never the skill's
    finally:
        sys.path.remove(str(helper.parent))
        sys.modules.pop("matelib_x", None)
