"""Live check of the warm worker against a running SolidWorks: stop, timeout, a caller that goes away, the script
check before a run, explained errors, and that the worker keeps serving afterwards. Everything it builds is a
hidden, unsaved document closed at the end; the user's documents are not touched.

    python live_worker_test.py            SolidWorks open (any document, or none)

Prints one PASS / FAIL line per check and writes ~/.solidworks-api/live_worker_test.json (send it back when a check
fails). Takes about a minute. The worker must be this version: if the Claude tab runs an older one, install this
version first (python install_panel.py) - the script says so.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import swx  # noqa: E402

REPORT = os.path.join(os.path.expanduser("~"), ".solidworks-api", "live_worker_test.json")
DIR = tempfile.mkdtemp(prefix="sw_live_worker_")
results = []


def check(name, ok, **info):
    results.append({"check": name, "ok": bool(ok), **info})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"   {info}" if info and not ok else ""))
    return ok


def script(name, body):
    p = os.path.join(DIR, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    return p


def run_bg(*args):
    """swx.call in a thread -> (thread, box with the result)."""
    import threading
    box = {}
    t = threading.Thread(target=lambda: box.update(r=swx.call(*args)), daemon=True)
    t.start()
    return t, box


def wait(pred, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = swx.call("status", []).get("result") or {}
        if pred(st):
            return st, time.time() - t0
        time.sleep(0.1)
    return None, timeout


def idle(timeout=15):
    return wait(lambda st: st.get("busy") is False, timeout)


# a hidden part with many small features: each one is a stop point (PartBuilder reports it as a step).
# A round plate: circles in a hidden part are verified; rectangles in a hidden part crashed SolidWorks
# (2026-12-07, CreateCenterRectangle "The server threw an exception") - probe_rect() looks into that.
MANY = '''
p = {"D": 150.0, "T": 4.0}
pb = PartBuilder(sw, p)
with pb.sketch("Front Plane", "SK_PLATE") as s:
    s.circle(0, 0, "D")
pb.extrude("SK_PLATE", "T", "PLATE")
for i in range(60):
    x, y = -50 + (i % 10) * 11, -25 + (i // 10) * 10
    with pb.sketch("Front Plane", f"SK_H{i}") as s:
        s.circle(x, y, 3)
    pb.cut(f"SK_H{i}", "T", f"HOLE{i}")
print("all 60 holes")
'''


def main():
    print("output:", DIR)
    if not swx.ensure_worker():
        check("worker starts", False, why=swx.why_no_worker())
        return
    st = swx.call("status", [])
    if not st.get("ok"):
        print("\nThe running worker is an older version (it does not know `status`).\n"
              "Install this version first:  python install_panel.py   then run this test again.")
        check("worker is this version", False, answer=st.get("result"))
        return
    rev = swx.call("ping", []).get("result", {}).get("rev")
    check("worker is this version", True, rev=rev)
    who = script("active.py", "d = sw.ActiveDoc\nprint(T(d, 'IModelDoc2').GetTitle() if d is not None else '-')\n")
    active_before = (swx.call("run", [who]).get("printed") or "").strip()

    # 1. the script check refuses a typo before anything runs
    typo = script("typo.py", "print('this must not print')\npb = PartBuilder(sw, {})\npb.extrud('SK', 1, 'X')\n")
    r = swx.call("run", [typo])
    res = r.get("result") or {}
    check("misspelled call refused before running", isinstance(res, dict) and res.get("ran") is False
          and "did you mean extrude" in res.get("refused", "") and "must not" not in (r.get("printed") or ""),
          result=res)

    # 2. cancel in the middle of a build; the worker answers status / ping at once meanwhile
    many = script("many.py", MANY)
    t, box = run_bg("run", [many, "--background"])
    st, _ = wait(lambda s: s.get("busy") and s.get("steps", 0) >= 6, 60)
    check("progress reported while building", st is not None and bool(st.get("step")), status=st)
    t0 = time.time()
    p = swx.call("ping", [])
    check("ping answers at once while busy", p.get("ok") and time.time() - t0 < 2 and (p.get("result") or {}).get("busy"),
          answer=p, s=round(time.time() - t0, 2))
    c = swx.call("cancel", [])
    t0 = time.time()
    t.join(60)
    took = round(time.time() - t0, 2)
    res = (box.get("r") or {}).get("result") or {}
    check("cancel stops the build", isinstance(res, dict) and res.get("stopped") == "user", result=res, cancel=c)
    stopped = isinstance(res, dict) and bool(res.get("stopped"))
    check("cancel lands quickly (< 5 s)", stopped and took < 5, seconds=took)
    check("stopped build is reported (new document listed)", stopped and bool(res.get("new_documents")), result=res)
    check("no sketch left open / no rebuild errors", stopped and not res.get("cleanup_error")
          and not res.get("rebuild_errors"), result=res)
    st, _ = idle()
    check("worker idle and alive after the stop", st is not None and swx.call("ping", []).get("ok"))

    # 3. a timeout stops a loop of SolidWorks calls
    spin = script("spin.py", "while True:\n    sw.RevisionNumber()\n")
    t0 = time.time()
    r = swx.call("run", [spin, "--timeout", "3"])
    took = round(time.time() - t0, 2)
    res = r.get("result") or {}
    check("timeout stops a script", isinstance(res, dict) and res.get("stopped") == "timeout" and took < 8,
          result=res, seconds=took)

    # 4. a caller that goes away (Claude's command killed): its script stops
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "swx.py"), "run", spin],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait(lambda s: s.get("busy"), 10)
    proc.kill()
    st, took = idle(15)
    check("a killed caller stops its script", st is not None and (st.get("last") or {}).get("stop") == "client gone",
          status=st, seconds=round(took, 2))

    # 5. a failure comes back explained
    bad = script("bad.py", "pb = PartBuilder(sw, {})\npb.plane('PL_X', 5, base='No Such Plane')\n")
    r = swx.call("run", [bad, "--background"])
    res = r.get("result") or {}
    check("a failure names the script line", isinstance(res, dict) and "line 2" in res.get("script_line", ""),
          result=res)

    # 6. the worker still does real work; the user's document is where it was
    many_ok = script("small.py", MANY.replace("range(60)", "range(2)"))
    r = swx.call("run", [many_ok, "--background"])
    check("a normal build still works after all that", r.get("ok") and "all 60 holes" in (r.get("printed") or ""),
          result=r.get("result"))
    # 6b. a finished agent's hidden documents are closed (`close --under`), and only those
    agent_dir = os.path.join(DIR, "agent_x")
    os.makedirs(agent_dir, exist_ok=True)
    part = os.path.join(agent_dir, "x.sldprt")
    build = script("agent_part.py", f"d = c.new_doc(sw, 'part')\nc.save_as(d, {part!r})\n")
    r = swx.call("run", [build, "--background"])
    r2 = swx.call("close", ["--under", agent_dir])
    res = r2.get("result") or {}
    gone = script("gone.py", f"print(sw.GetOpenDocumentByName({part!r}) is None)\n")
    still = (swx.call("run", [gone]).get("printed") or "").strip()
    check("close --under closes a finished agent's hidden part", r.get("ok") and r2.get("ok")
          and len(res.get("closed", [])) == 1 and still == "True", build=r.get("result"), close=res, gone=still)
    # 7. asm_check (read-only) on the user's assembly, when one is active
    if active_before.lower().endswith(".sldasm"):
        t0 = time.time()
        r = swx.call("asm_check", [])
        res = r.get("result") or {}
        check("asm_check reads the active assembly", r.get("ok") and isinstance(res, dict) and "held_ok" in res,
              result=str(res)[:600], seconds=round(time.time() - t0, 2))
        print(f"      held_ok={res.get('held_ok')}  assemblies={len(res.get('assemblies', []))}  "
              f"mate errors={len(res.get('mate_errors', []))}  {round(time.time() - t0, 1)} s")
    else:
        print("SKIP  asm_check (open an assembly and run again to include it)")
    probe_rect()
    if active_before not in ("", "-"):
        back = script("back.py", f"sw.ActivateDoc3({active_before!r}, False, 0, 0)\n")
        swx.call("run", [back])
    active_after = (swx.call("run", [who]).get("printed") or "").strip()
    check("the user's active document is unchanged", active_before == active_after,
          before=active_before, after=active_after)


PROBE = r'''
import json
out = {}
def attempt(name, fn, add_to_db=False):
    doc = c.new_doc(sw, "part")
    sm = doc.SketchManager
    try:
        c.select(doc, "Front Plane", "PLANE")
        sm.InsertSketch(True)
        sm.AddToDB = add_to_db
        r = fn(sm)
        n = len(r) if isinstance(r, (tuple, list)) else (0 if r is None else 1)
        out[name] = f"ok ({n} segments)" if n else "returned None"
    except Exception as e:
        out[name] = repr(e)[:160]
    finally:
        try:
            sm.AddToDB = False
            sm.InsertSketch(True)
        except Exception:
            pass
        sw.CloseDoc(doc.GetTitle())
attempt("circle", lambda sm: sm.CreateCircleByRadius(0, 0, 0, 0.01))
attempt("line", lambda sm: sm.CreateLine(0, 0, 0, 0.05, 0, 0))
attempt("center_rect", lambda sm: sm.CreateCenterRectangle(0, 0, 0, 0.05, 0.03, 0))
attempt("center_rect_addtodb", lambda sm: sm.CreateCenterRectangle(0, 0, 0, 0.05, 0.03, 0), True)
attempt("corner_rect", lambda sm: sm.CreateCornerRectangle(-0.05, -0.03, 0, 0.05, 0.03, 0))
attempt("corner_rect_addtodb", lambda sm: sm.CreateCornerRectangle(-0.05, -0.03, 0, 0.05, 0.03, 0), True)
print("PROBE" + json.dumps(out))
'''


def probe_rect():
    """Which sketch calls work in a hidden part (--background) and in a visible one. Information for the fix,
    not pass / fail: one line per call."""
    p = script("probe.py", PROBE)
    found = {}
    for mode, args in (("hidden", [p, "--background"]), ("visible", [p])):
        r = swx.call("run", args)
        line = next((ln for ln in (r.get("printed") or "").splitlines() if ln.startswith("PROBE")), None)
        got = json.loads(line[5:]) if line else {"error": str(r.get("result"))[:300]}
        found[mode] = got
        for k, v in got.items():
            print(f"INFO  {mode:7} {k:22} {v}")
    results.append({"check": "probe: sketch calls hidden / visible", "ok": True, "info": True, "found": found})
    who = script("active2.py", "d = sw.ActiveDoc\nprint(T(d, 'IModelDoc2').GetTitle() if d is not None else '-')\n")
    return (swx.call("run", [who]).get("printed") or "").strip()


def cleanup():
    """Close the hidden test documents (only those the worker created, never the user's)."""
    try:
        swx.call("run", [script("cleanup.py", "c.close_out_docs(sw)\n")])
    except Exception as e:
        print("cleanup:", e)


if __name__ == "__main__":
    t0 = time.time()
    try:
        main()
    except Exception as e:      # the finally below ends with sys.exit, which would swallow this silently
        import traceback
        traceback.print_exc()
        check("test ran to the end", False, error=repr(e)[:300])
    finally:
        cleanup()
        real = [r for r in results if not r.get("info")]
        ok = sum(r["ok"] for r in real)
        print(f"\n{ok} / {len(real)} passed in {time.time() - t0:.0f} s")
        os.makedirs(os.path.dirname(REPORT), exist_ok=True)
        with open(REPORT, "w", encoding="utf-8") as f:
            json.dump({"when": time.strftime("%Y-%m-%d %H:%M"), "results": results}, f, ensure_ascii=False,
                      indent=1, default=str)
        print("report:", REPORT)
        sys.exit(0 if real and ok == len(real) else 1)
