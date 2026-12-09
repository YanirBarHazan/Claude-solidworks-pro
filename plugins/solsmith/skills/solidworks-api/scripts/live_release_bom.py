"""Live check of the pre-release check, the BOM to Excel and the calculations on a real SolidWorks: what the CI
cannot test. Builds its OWN test parts and assembly in a new folder and closes only what it opened; the user's
documents are not touched. ~/Documents/Claude SolidWorks/live_release_<date-time>/

    python live_release_bom.py          one line per check, stops at the first failure

Test assembly (all placed fixed, so `held` warns by design):
  plate   80 x 50 x 4, AISI 304, PartNo P-100, Description        x1
  block   20 x 20 x 20, NO material, PartNo P-100 (a duplicate)    x2 (one overlaps the plate, one far away)
  ISO4762_pin  Ø6 x 20, Plain Carbon Steel, PartNo PIN-6           x1 (through the plate: a designed overlap)
Expected: verdict not_ready; material fails on block; part number P-100 on two files; interference: plate / block
unexpected, the pin pairs probably designed; BOM 3 distinct parts, 4 instances, equal to SolidWorks' count."""
import json
import os
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
OUT = os.path.join(os.path.expanduser("~"), "Documents", "Claude SolidWorks",
                   "live_release_" + time.strftime("%Y%m%d-%H%M%S"))
RESULTS = []
CLEANUP = []        # paths of the documents this test made: closed at the end, also after a failure


def step(text, ok, detail=""):
    line = f"{'OK  ' if ok else 'FAIL'} {text}" + (f" - {detail}" if detail else "")
    print(line, flush=True)
    RESULTS.append(line)
    if not ok:
        finish(1)


def close_own():
    try:
        import sw_common as c
        from sw_common import T
        sw = c.connect()
        for p in CLEANUP:
            d = sw.GetOpenDocumentByName(p)
            if d is not None:
                sw.CloseDoc(T(d, "IModelDoc2").GetTitle())
    except Exception as e:
        print(f"cleanup: {e!r}")


def finish(code):
    if code:
        close_own()
    with open(os.path.join(OUT, "result.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(RESULTS) + "\n")
    sys.exit(code)


def props(doc, **kv):
    from sw_common import T
    cpm = T(doc.Extension.CustomPropertyManager(""), "ICustomPropertyManager")
    for k, v in kv.items():
        cpm.Add3(k, 30, v, 2)            # swCustomInfoText, swCustomPropertyReplaceValue


def part(sw, name, build, material=None, **kv):
    import swcad
    pb = build(swcad)
    if material:
        pb.material(material)
    props(pb.doc, **kv)
    path = pb.save(os.path.join(OUT, name + ".SLDPRT"))
    CLEANUP.append(path)
    return path, pb.doc.GetTitle()


def main():
    os.makedirs(OUT, exist_ok=True)
    print(f"test files go to {OUT}; test parts appear in SolidWorks for a moment", flush=True)
    import sw_common as c
    import swx
    from sw_common import T
    sw = c.connect()
    step("worker started", swx.ensure_worker())
    made = []

    def plate(s):
        pb = s.PartBuilder(sw, {"W": 80, "H": 50, "T": 4})
        with pb.sketch("Front Plane", "SK_PLATE") as sk:
            sk.rect(0, 0, "W", "H")
        pb.extrude("SK_PLATE", "T", "PLATE")
        return pb

    def block(s):
        pb = s.PartBuilder(sw, {"A": 20})
        with pb.sketch("Front Plane", "SK_BLOCK") as sk:
            sk.rect(0, 0, "A", "A")
        pb.extrude("SK_BLOCK", "A", "BLOCK")
        return pb

    def pin(s):
        pb = s.PartBuilder(sw, {"D": 6, "L": 20})
        with pb.sketch("Front Plane", "SK_PIN") as sk:
            sk.circle(0, 0, "D")
        pb.extrude("SK_PIN", "L", "PIN")
        return pb

    p_plate, t = part(sw, "plate", plate, "AISI 304", PartNo="P-100", Description="test plate")
    made.append(t)
    p_block, t = part(sw, "block", block, None, PartNo="P-100", Description="test block")
    made.append(t)
    p_pin, t = part(sw, "ISO4762_pin", pin, "Plain Carbon Steel", PartNo="PIN-6", Description="pin 6x20")
    made.append(t)
    step("three test parts built", all(os.path.exists(p) for p in (p_plate, p_block, p_pin)))

    import asmtools
    ident = asmtools.IDENT
    asm_path = os.path.join(OUT, "release_test.SLDASM")
    doc, _asm, comps = asmtools.place(sw, [(p_plate, ident, (0, 0, 0)), (p_block, ident, (0, 0, 0)),
                                           (p_block, ident, (200, 200, 0)), (p_pin, ident, (0, 0, -8))], asm_path)
    made.append(doc.GetTitle())
    CLEANUP.insert(0, asm_path)
    step("test assembly saved", os.path.exists(asm_path), asm_path)

    # pre-release check through the worker, on the test assembly by path
    sw.CloseDoc(made[-1])                      # the check opens it hidden by path, as a background agent would
    made.pop()
    before = c.active_title(sw)
    t0 = time.time()
    r = swx.call("release_check", ["--doc", asm_path, "--out", OUT, "--lang", "he"])
    step("release_check ran", r.get("ok"), f"{time.time() - t0:.1f} s" if r.get("ok") else str(r.get("result"))[-400:])
    res = r["result"]
    by = {ch["id"]: ch for ch in res["checks"]}
    print("\n".join(res["card"]), flush=True)
    step("verdict not_ready", res["verdict"] == "not_ready", res["verdict"])
    step("material fails on block only", by["material"]["status"] == "fail" and by["material"]["items"] == ["block.SLDPRT"],
         by["material"]["items"])
    step("duplicate part number P-100", by["part_numbers"]["status"] == "fail"
         and any("P-100" in i for i in by["part_numbers"]["items"]), by["part_numbers"]["items"])
    it = by["interference"]
    bad = [i for i in it["items"] if not i.startswith("מתוכנן")]
    designed = [i for i in it["items"] if i.startswith("מתוכנן")]
    step("interference: plate / block unexpected", it["status"] == "warn" and len(bad) == 1
         and "plate" in bad[0] and "block" in bad[0], it["items"])
    step("interference: the pin pairs are probably designed", len(designed) >= 1
         and all("ISO4762" in i for i in designed), designed)
    step("held warns (all placed fixed)", by["held"]["status"] == "warn", by["held"]["summary"])
    step("rebuild clean", by["rebuild"]["status"] == "pass", by["rebuild"]["summary"])
    step("HTML card written", os.path.exists(res.get("report") or ""), res.get("report"))
    step("the active document did not change", c.active_title(sw) == before, c.active_title(sw))

    # BOM to Excel
    xl = os.path.join(OUT, "release_test_BOM.xlsx")
    r = swx.call("bom", ["--doc", asm_path, "--out", xl, "--props", "Description", "--lang", "he"])
    step("bom ran", r.get("ok"), "" if r.get("ok") else str(r.get("result"))[-400:])
    b = r["result"]
    step("BOM: 3 distinct parts, 4 instances = SolidWorks' count", b["distinct_parts"] == 3 and b["part_instances"] == 4
         and b["check_ok"], b["line"])
    step("BOM file is a workbook with 3 sheets", zipfile.is_zipfile(b["file"])
         and len([n for n in zipfile.ZipFile(b["file"]).namelist() if n.startswith("xl/worksheets/")]) == 3, b["file"])
    step("BOM notes the part without material", any("block" in n for n in b["notes"]), b["notes"])

    # calculation with Excel
    cx = os.path.join(OUT, "bolt_M8.xlsx")
    out = subprocess.run([sys.executable, os.path.join(HERE, "calc.py"), "bolt", "d=8", "--xlsx", cx, "--lang", "he"],
                         capture_output=True, text=True, encoding="utf-8")
    step("calc bolt M8 with Excel", out.returncode == 0 and os.path.exists(cx) and "25.48" in out.stdout,
         out.stdout.splitlines()[-1] if out.stdout else out.stderr[-300:])

    # close only what this test opened
    for title in reversed(made):
        try:
            sw.CloseDoc(title)
        except Exception:
            pass
    for p in (asm_path, p_plate, p_block, p_pin):
        d = sw.GetOpenDocumentByName(p)
        if d is not None:
            sw.CloseDoc(T(d, "IModelDoc2").GetTitle())
    step("test documents closed", all(sw.GetOpenDocumentByName(p) is None for p in (asm_path, p_plate, p_block, p_pin)))
    print(f"\nAll checks passed. Open the card and the Excel files in {OUT} to look at them.")
    json.dump({"release_check": res, "bom": b}, open(os.path.join(OUT, "result.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    finish(0)


if __name__ == "__main__":
    main()
