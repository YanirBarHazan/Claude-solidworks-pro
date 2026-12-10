"""The tab after the 2026-12-09 logs: usage-limit line in the user's language, a request bound to its document,
no endless request, and a supervisor that brings a crashed tab back."""
import json
import time
import types

import swpanel_taskpane as tp
import swx


# ---------------------------------------------------------------- usage limit
def test_usage_limit_lines():
    a = tp.usage_limit("You've hit your session limit · resets 3pm (Asia/Jerusalem)")
    assert a == {"kind": "session", "reset": "15:00"}
    assert tp.usage_limit("5-hour limit reached ∙ resets 7:30pm")["reset"] == "19:30"
    assert tp.usage_limit("You've hit your weekly limit · resets Mon 9am")["kind"] == "week"
    assert tp.usage_limit("You've hit your weekly limit · resets Mon 9am")["reset"] == "Mon 09:00"
    old = tp.usage_limit("Claude AI usage limit reached|1734567890")
    assert old["kind"] == "other" and old["reset"] == time.strftime("%H:%M", time.localtime(1734567890))
    assert tp.usage_limit("You've hit your Opus limit")["reset"] == ""
    assert tp.usage_limit("The bracket is 3 mm thick; no limit on the load was given.") is None
    assert tp.usage_limit("") is None and tp.usage_limit("x" * 1000 + " usage limit") is None


# ---------------------------------------------------------------- a request bound to its document
def test_swx_commands_go_to_the_bound_document(tmp_path):
    part = tmp_path / "bracket.SLDPRT"
    part.write_text("x")
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"doc": str(part)}))
    env = {"SWX_JOB": str(job)}
    assert swx.bind_job("card", [], env) == ["--doc", str(part)]
    assert swx.bind_job("run", ["s.py", "--timeout", "60"], env) == ["s.py", "--timeout", "60", "--doc", str(part)]
    assert swx.bind_job("card", ["--doc", "other.SLDPRT"], env) == ["--doc", "other.SLDPRT"]     # explicit wins
    assert swx.bind_job("status", [], env) == []                          # control commands: no document
    assert swx.bind_job("card", [], dict(env, SWX_PRIORITY="low")) == []  # background agents name their own
    assert swx.bind_job("card", [], {}) == []                             # outside the tab: as before
    job.write_text(json.dumps({"doc": ""}))                               # unsaved new document: the active one
    assert swx.bind_job("card", [], env) == []


def bridge(tmp_path, monkeypatch, sel):
    monkeypatch.setattr(tp, "JOB", str(tmp_path / "job.json"))
    monkeypatch.setattr(tp, "PANEL", str(tmp_path))
    b = tp.Bridge.__new__(tp.Bridge)
    b.set, b.lang, b.sel_info, b.doc_dirs = {"save_dir": str(tmp_path / "save")}, "he", sel, []
    return b


def test_bind_job_adds_the_model_folder(tmp_path, monkeypatch):
    model = tmp_path / "PDM" / "V2"
    model.mkdir(parents=True)
    (tmp_path / "save").mkdir()
    b = bridge(tmp_path, monkeypatch, {"doc": "NH-PT.SLDASM", "path": str(model / "NH-PT.SLDASM")})
    b.bind_job()
    assert json.load(open(tmp_path / "job.json"))["doc"].endswith("NH-PT.SLDASM")
    assert b.doc_dirs == [str(model)]
    b.bind_job()
    assert b.doc_dirs == [str(model)]                                     # once
    b.sel_info = {"doc": "x", "path": str(tmp_path / "save" / "x.SLDPRT")}
    b.bind_job()
    assert b.doc_dirs == [str(model)]                                     # the save folder is already readable


# ---------------------------------------------------------------- no endless request
def test_no_progress_asks_then_stops(tmp_path, monkeypatch):
    b = bridge(tmp_path, monkeypatch, None)
    now = [10000.0]
    monkeypatch.setattr(tp.time, "time", lambda: now[0])
    sess = types.SimpleNamespace(last_event=now[0], t0=now[0], is_alive=lambda: True)
    b.claude = b.run_ = sess
    b.w_progress, b.np_asked, b.np_extra = 0.0, False, 0.0
    said, flags = [], []
    b.bubble = lambda text, who="ai", t=None, card="": said.append(text)
    b.card = lambda buttons: ""
    b.handle_flag = flags.append
    b.chatlog = lambda *a: None
    b.check_progress()
    assert not said
    now[0] += tp.NO_PROGRESS_S + 1
    b.check_progress()
    b.check_progress()
    assert len(said) == 1 and not flags                                   # asked once
    now[0] = sess.last_event + tp.STUCK_S + 1
    b.check_progress()
    assert flags == ["stop"]


# ---------------------------------------------------------------- supervisor
def test_supervisor_restarts_a_crashed_tab_and_stops_on_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(tp, "PANEL", str(tmp_path))
    monkeypatch.setattr(tp, "STOP", str(tmp_path / "taskpane.stop"))
    runs, sleeps = [], []

    def spawn():
        runs.append(1)
        if len(runs) == 3:
            open(tp.STOP, "w").close()
            return 0
        return 0xC0000005                                                 # a hard crash
    tp.supervise(spawn=spawn, sleep=sleeps.append, clock=lambda: 0.0)
    assert len(runs) == 3 and sleeps == [3, 3]
    assert "ended without stop" in open(tmp_path / "taskpane.log", encoding="utf-8").read()


def test_supervisor_backs_off_when_the_tab_keeps_crashing(tmp_path, monkeypatch):
    monkeypatch.setattr(tp, "PANEL", str(tmp_path))
    monkeypatch.setattr(tp, "STOP", str(tmp_path / "taskpane.stop"))
    runs, sleeps = [], []

    def spawn():
        runs.append(1)
        if len(runs) == 8:
            open(tp.STOP, "w").close()
        return 1
    tp.supervise(spawn=spawn, sleep=sleeps.append, clock=lambda: 0.0, max_restarts=5, window_s=600)
    assert 600 in sleeps


def test_a_starting_solidworks_is_not_reported_unreachable_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(tp, "PANEL", str(tmp_path))
    monkeypatch.setattr(tp, "sw_running", lambda: False)
    monkeypatch.setattr(swx, "sw_state", lambda: "unreachable")
    monkeypatch.setattr(tp, "_told_unreachable", False)
    monkeypatch.setattr(tp, "_unreachable_since", None)
    now = [1000.0]
    monkeypatch.setattr(tp.time, "time", lambda: now[0])
    monkeypatch.setattr(tp.time, "sleep", lambda s: None)
    tp.watch_once()
    now[0] += 30
    tp.watch_once()
    assert not (tmp_path / "taskpane.log").exists()           # 30 s after start: still loading, say nothing
    now[0] += tp.UNREACHABLE_GRACE
    tp.watch_once()
    assert "does not accept connections" in (tmp_path / "taskpane.log").read_text(encoding="utf-8")
