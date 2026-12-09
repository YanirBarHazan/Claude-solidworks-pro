"""Live check of the structured tools (swtools.py) on a COPY of an assembly, through the warm worker.

    python live_tools_test.py ASSEMBLY.SLDASM [--out DIR]

ASSEMBLY must be a test copy: the test changes it in memory (hides, suppresses, inserts, mates, replaces, sets a
property and a material) and never saves it; at the end it is closed without saving. Exports and a drawing go to
--out (default a new temporary folder). Prints PASS / FAIL per tool and writes live_tools_test.json next to the
worker's other reports.
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swx  # noqa: E402

RESULTS = []


def call(cmd, *args):
    t0 = time.time()
    r = swx.call(cmd, list(args))
    return r, round(time.time() - t0, 2)


def check(name, cond, r, s, **extra):
    ok = bool(cond)
    RESULTS.append({"tool": name, "ok": ok, "s": s, "result": r.get("result") if isinstance(r, dict) else r, **extra})
    res = r.get("result") if isinstance(r, dict) else r
    print(f"{'PASS' if ok else 'FAIL'}  {name:<34} {s:>5} s   {json.dumps(res, ensure_ascii=False, default=str)[:180]}")
    return ok


CLOSE = """import os
folder = os.path.normcase(os.path.abspath(%r))
outdir = os.path.normcase(os.path.abspath(%r))
d = sw.GetFirstDocument()
docs = []
while d is not None:
    d = T(d, "IModelDoc2")
    docs.append(d)
    d = d.GetNext()
for d in docs:
    p = os.path.normcase(os.path.abspath(d.GetPathName() or "x"))
    if os.path.dirname(p) in (folder, outdir) or not d.GetPathName():
        sw.CloseDoc(d.GetTitle())          # never saved: the test's changes are dropped
"""


def close_test_docs(folder, out):
    """Close the test copies without saving (the in-memory changes of a run are dropped)."""
    path = os.path.join(out, "close_test_docs.py")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(CLOSE % (folder, out))
    return swx.call("run", [path])


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    asm = os.path.abspath(sys.argv[1])
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else tempfile.mkdtemp(prefix="sw_tools_")
    folder = os.path.dirname(asm)
    pin, base = os.path.join(folder, "PHONE_PIN.SLDPRT"), os.path.join(folder, "PHONE_BASE.SLDPRT")
    stand = os.path.join(folder, "PHONE_STAND.SLDPRT")
    if not swx.ensure_worker():
        print("FAIL  worker:", swx.why_no_worker())
        return 1
    D = ["--doc", asm]
    close_test_docs(folder, out)            # start from the files as saved
    t_all = time.time()

    r, s = call("components", *D)
    res = r.get("result") or {}
    check("components", r["ok"] and res.get("totals", {}).get("components", 0) >= 2, r, s)
    names = [n for row in res.get("rows", []) for n in row.get("names", [])]
    comp_a = next((n for n in names if n.upper().startswith("PHONE_BASE")), names[0] if names else "?")
    comp_b = next((n for n in names if n.upper().startswith("PHONE_STAND")), names[-1] if names else "?")
    comp_pin = next((n for n in names if n.upper().startswith("PHONE_PIN")), None)

    r, s = call("mass", *D)
    check("mass", r["ok"] and (r["result"] or {}).get("mass_kg", 0) > 0, r, s)

    r, s = call("measure", "--a", comp_a, "--b", comp_b, *D)
    check("measure (component to component)", r["ok"] and "distance_mm" in (r["result"] or {}), r, s)

    r, s = call("measure", "--a", f"Front Plane@{comp_a}", "--b", f"Top Plane@{comp_a}", *D)
    check("measure (planes: angle)", r["ok"] and abs((r["result"] or {}).get("angle_deg", -1) - 90) < 1e-3, r, s)

    r, s = call("verify", *D)
    check("verify (assembly)", r["ok"] and "checks" in (r["result"] or {}), r, s)

    r, s = call("verify", "bodies=1", "--doc", base)
    check("verify (part, expected bodies=1)", r["ok"] and any(c["check"].startswith("bodies") and c["ok"]
                                                               for c in (r["result"] or {}).get("checks", [])), r, s)

    r, s = call("property", *D)
    check("property (list)", r["ok"] and "properties" in (r["result"] or {}), r, s)
    r, s = call("property", "Claude Test=123", "Description=Phone stand", *D)
    ch = {c["name"]: c["after"] for c in (r.get("result") or {}).get("changed", [])} if r["ok"] else {}
    check("property (set)", ch.get("Claude Test") == "123" and ch.get("Description") == "Phone stand", r, s)

    tgt = comp_pin or comp_b
    r, s = call("component_state", "--set", "hide", "--name", tgt, *D)
    check("component_state hide", r["ok"] and r["result"]["count"] >= 1, r, s)
    r, s = call("component_state", "--set", "show", "--name", tgt, *D)
    check("component_state show", r["ok"] and r["result"]["count"] >= 1, r, s)
    r, s = call("component_state", "--set", "suppress", "--name", tgt, *D)
    check("component_state suppress", r["ok"] and r["result"]["count"] >= 1, r, s)
    r, s = call("component_state", "--set", "resolve", "--name", tgt, *D)
    check("component_state resolve", r["ok"] and r["result"]["count"] >= 1, r, s)

    r, s = call("rebuild", *D)
    check("rebuild", r["ok"] and "seconds" in r["result"], r, s)

    r, s = call("export", "step", "--out", os.path.join(out, "asm.step"), *D)
    check("export step", r["ok"] and os.path.exists(os.path.join(out, "asm.step")), r, s)
    r, s = call("export", "step", "--out", os.path.join(out, "asm.step"), *D)
    check("export refuses to overwrite", not r["ok"] and "exists" in json.dumps(r["result"]), r, s)

    feats = (swx.call("info", ["--full", "--doc", base]).get("result") or {}).get("features", [])
    f = next((x["name"] for x in feats if x["type"] not in ("RefPlane", "ProfileFeature", "MaterialFolder",
                                                             "OriginProfileFeature", "RefAxis", "Comments",
                                                             "Attribute", "Equations", "EqnFolder", "Design Table")
              and not x.get("suppressed")), None)
    if f:
        r, s = call("feature_state", "--set", "rename", "--name", f, "--to", f + "_T", "--doc", base)
        check("feature_state rename", r["ok"], r, s)
        r, s = call("feature_state", "--set", "rename", "--name", f + "_T", "--to", f, "--doc", base)
        check("feature_state rename back", r["ok"], r, s)
        last = next((x["name"] for x in reversed(feats) if x["type"] in ("Fillet", "Chamfer", "ICE", "Cut", "Extrusion",
                                                                          "HoleWzd", "CirPattern", "LPattern")), f)
        r, s = call("feature_state", "--set", "suppress", "--name", last, "--doc", base)
        check(f"feature_state suppress ({last})", r["ok"] and r["result"]["suppressed"], r, s)
        r, s = call("feature_state", "--set", "unsuppress", "--name", last, "--doc", base)
        check("feature_state unsuppress", r["ok"] and not r["result"]["suppressed"], r, s)
    else:
        print("SKIP  feature_state (no feature found)")

    r, s = call("material", "AISI 304", "--doc", base)
    check("material", r["ok"] and r["result"]["material"] == "AISI 304", r, s)
    r, s = call("material", "No Such Material", "--doc", base)
    check("material refuses an unknown name", not r["ok"], r, s)

    r, s = call("insert_component", pin, "--at", "80,0,0", *D)
    newc = (r.get("result") or {}).get("component") if r["ok"] else None
    check("insert_component", bool(newc), r, s)
    if newc:
        r, s = call("mate", "--type", "coincident", "--a", f"Front Plane@{newc}", "--b", "Front Plane", *D)
        check("mate coincident (plane to assembly plane)", r["ok"] and r["result"]["mate"], r, s)
        r, s = call("mate", "--type", "distance", "--a", f"Right Plane@{newc}", "--b", "Right Plane", "--value", "80",
                    "--var", "PIN_OFFSET", *D)
        check("mate distance driven by a global", r["ok"] and r["result"].get("global") == "PIN_OFFSET", r, s)
        r, s = call("replace_component", stand, "--name", newc, *D)
        check("replace_component", r["ok"], r, s)

    base_out = os.path.join(out, "TEST_drw")
    r, s = call("make_drawing", asm, "--out", base_out, "--close")
    check("make_drawing (assembly: views, BOM)", r["ok"] and os.path.exists(base_out + ".SLDDRW"), r, s)
    if os.path.exists(base_out + ".SLDDRW"):
        r, s = call("drawing_check", "--doc", base_out + ".SLDDRW")
        boms = [b for sh in (r.get("result") or {}).get("sheets", []) for b in sh.get("boms", [])] if r["ok"] else []
        check("drawing_check (BOM = assembly)", r["ok"] and r["result"]["ok"] and boms
              and all(b.get("matches_assembly") for b in boms), r, s)
        r, s = call("export", "pdf", "--out", os.path.join(out, "again.pdf"), "--doc", base_out + ".SLDDRW")
        check("export pdf (drawing)", r["ok"] and os.path.exists(os.path.join(out, "again.pdf")), r, s)

    # ---- batch 2: documents, configurations, drawings, parts
    r, s = call("configuration", "--add", "CLAUDE_T", "--doc", base)
    check("configuration --add", r["ok"] and r["result"]["active"] == "CLAUDE_T", r, s)
    r, s = call("configuration", "--activate", "Default", "--doc", base)
    check("configuration --activate", r["ok"] and r["result"]["active"] == "Default", r, s)
    r, s = call("component_config", "--name", comp_a, "--config", "CLAUDE_T", *D)
    check("component_config", r["ok"] and r["result"]["ok"], r, s)
    r, s = call("component_config", "--name", comp_a, "--config", "Default", *D)
    check("component_config back", r["ok"] and r["result"]["ok"], r, s)
    for edges in ("z", "y", "x"):
        r, s = call("chamfer", "0.5", "--edges", edges, "--doc", base)
        if r["ok"] or "no straight edges" not in json.dumps(r.get("result")):
            break
    ok = r["ok"] and r["result"].get("global") and not r["result"].get("rebuild_errors")
    check(f"chamfer (edges {edges}, driven by a global)", ok, r, s)
    if r["ok"]:
        name = r["result"]["feature"]
        r, s = call("undo", "1", "--doc", base)
        check("undo removes the chamfer", r["ok"] and name in r["result"]["features_removed"], r, s)
    copy = os.path.join(out, "ASM_COPY.SLDASM")
    r, s = call("save_as", copy, "--copy", *D)
    check("save_as --copy", r["ok"] and os.path.exists(copy), r, s)
    nb = os.path.join(out, "NOBOM_drw")
    r, s = call("make_drawing", asm, "--out", nb, "--no-bom")
    check("make_drawing --no-bom (stays open)", r["ok"], r, s)
    if r["ok"]:
        dd = ["--doc", nb + ".SLDDRW"]
        r, s = call("bom", "--balloons", *dd)
        check("bom inserted + balloons = assembly", r["ok"] and r["result"]["inserted"] and r["result"]["ok"], r, s)
        r, s = call("bom", *dd)
        check("bom not doubled", r["ok"] and not r["result"]["inserted"], r, s)
        r, s = call("sheet", "--scale", "1:4", *dd)
        sc = [x["scale"] for x in (r.get("result") or {}).get("sheets", [])] if r["ok"] else []
        check("sheet --scale 1:4", r["ok"] and "1:4" in sc, r, s)
        r, s = call("close", *dd)
        check("close refuses unsaved changes", not r["ok"] and "unsaved" in json.dumps(r["result"]), r, s)
        r, s = call("close", "--discard", *dd)
        check("close --discard", r["ok"], r, s)
    r, s = call("open", copy, "--hidden")
    check("open --hidden", r["ok"] and not r["result"]["visible"], r, s)

    # ---- batch 3: patterns, mirror, sweep, views, dimensions, revision, holes
    close_test_docs(folder, out)            # from the saved files again
    r, s = call("hole", "M5", "--at", "35,-25,0;-35,-25,0", "--doc", base)
    check("hole M5 clearance x2 (through all)", r["ok"] and r["result"].get("holes") == 2
          and not r["result"]["rebuild_errors"] and r["result"]["volume_removed_mm3"] > 0, r, s)
    r, s = call("hole", "M4", "--at", "35,25,0", "--type", "tap", "--depth", "8", "--var", "TAP_D", "--doc", base)
    check("hole M4 tapped, depth driven by a global", r["ok"] and r["result"].get("global") == "TAP_D"
          and not r["result"]["rebuild_errors"], r, s)
    if comp_pin:
        r, s = call("pattern_components", comp_pin, "--axis", "x", "--count", "3", "--spacing", "15", "--var", "PINS",
                    *D)
        res = r.get("result") or {}
        check("pattern_components linear, globals", r["ok"] and len(res.get("instances", [])) == 2
              and set(res.get("globals", {})) == {"PINS_N", "PINS_S"}, r, s)
        if r["ok"]:
            r, s = call("pattern_components", "--modify", res["pattern"], "--count", "4", *D)
            check("pattern --modify refuses a globals-driven pattern", not r["ok"] and "set" in json.dumps(r["result"]),
                  r, s)
            r, s = call("set", "PINS_N=4", *D)
            n = (swx.call("components", D).get("result") or {}).get("totals", {}).get("components")
            check("set PINS_N=4 -> 4 pins", r["ok"] and n == 6, r, s, components=n)
            r, s = call("sweep", "PINS_S", "--from", "10", "--to", "40", "--steps", "3", *D)
            res = r.get("result") or {}
            check("sweep (interference per step, value put back)", r["ok"] and len(res.get("steps", [])) == 3
                  and res.get("was") == 15 and "worst" in res, r, s)
        r, s = call("pattern_components", comp_pin, "--axis", "z", "--count", "4", "--circular", "--var", "RING", *D)
        check("pattern_components circular", r["ok"] and len((r.get("result") or {}).get("instances", [])) == 3, r, s)
        r, s = call("mirror_components", comp_pin, "--plane", "Right Plane", *D)
        check("mirror_components", r["ok"] and len(r["result"]["instances"]) == 1, r, s)
    bd = os.path.join(out, "BASE_drw")
    r, s = call("make_drawing", base, "--out", bd, "--no-dims")
    if check("make_drawing (part, no dimensions)", r["ok"], r, s):
        dd = ["--doc", bd + ".SLDDRW"]
        call("sheet", "--scale", "1:2", *dd)           # room for four more views on the A3 sheet
        for kind, extra in (("projected", []), ("section", []), ("detail", ["--radius", "8"]), ("model", ["--orientation", "*Top",
                                                                                      "--scale", "1:2"]),
):
            r, s = call("add_view", kind, *extra, *dd)
            check(f"add_view {kind}", r["ok"] and r["result"]["on_sheet"] and not r["result"]["overlaps"], r, s)
        r, s = call("dimension_view", *dd)
        check("dimension_view (all views)", r["ok"] and r["result"]["added"] > 0 and not r["result"]["dangling"], r, s)

    r = close_test_docs(folder, out)
    print("closed the test copies without saving" if r.get("ok") else f"could not close the test copies: {r}")
    n_ok = sum(1 for x in RESULTS if x["ok"])
    print(f"\n{n_ok} / {len(RESULTS)} passed in {round(time.time() - t_all)} s; files in {out}")
    rep = os.path.join(os.path.expanduser("~"), ".solidworks-api", "live_tools_test.json")
    with open(rep, "w", encoding="utf-8") as fh:
        json.dump({"when": time.strftime("%Y-%m-%d %H:%M"), "assembly": asm, "results": RESULTS}, fh,
                  ensure_ascii=False, indent=1, default=str)
    print("report:", rep)
    return 0 if n_ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
