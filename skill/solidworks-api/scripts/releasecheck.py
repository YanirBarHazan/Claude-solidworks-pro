"""Pre-release design check of a part or an assembly: one result card the engineer reads in seconds. Read-only.

    python releasecheck.py [FILE.sldprt|.sldasm] [--quick] [--props PartNo,Description] [--out DIR] [--lang he|en]
                           no path = the active document; --quick skips interference detection (minutes on a
                           big assembly); --out writes <name>.release_check.html + .json there

Checks (each: pass / warn / fail / info, with the names):
  saved          unsaved changes, never saved
  rebuild        rebuild errors (fail) and warnings (warn), top document and every part / sub-assembly
  files          components whose file is missing (assemblies)
  material       parts without a material (their mass and the BOM weight are wrong)
  properties     required custom properties missing (default: a part number - PartNo / Part Number / מספר חלק /
                 מק"ט - and Description / תיאור)
  part_numbers   one part number on two different files
  mates          mate errors (fail) and warnings (warn)
  held           components fixed (only the base may be) or floating (no mates)
  interference   interfering pairs with volume; a pair with a fastener / Toolbox part is "probably designed"
                 (a screw in a tapped hole modelled at the drill size) and shown as info
  sketches       sketches not fully defined (info: editability, not a release blocker)
Verdict: ready (all pass / info), warnings, not_ready (any fail). Components that are lightweight are listed as
not checked: resolve them for a full check. Nothing is changed or saved; SolidWorks' own interference tool sets
the "changed" flag on the assembly - nothing in it changed, closing without saving is safe."""
import html
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PN_PROPS = ("PartNo", "Part Number", "PartNumber", "Part No", "מספר חלק", 'מק"ט', "מקט", "Number")
DESC_PROPS = ("Description", "תיאור")
FASTENER = re.compile(r"toolbox|screw|bolt|\bnut\b|washer|stud|insert|dowel|\bpin\b|rivet|iso ?\d{3,5}|din ?\d{2,5}|"
                      r"bs ?en|ansi|socket head|hex head|בורג|אום|דיסקית|פין|מסמרת|הליקויל", re.I)
MM = 1e-3

TITLES = {
    "saved": ("שמירה", "Saved"),
    "rebuild": ("בנייה מחדש", "Rebuild"),
    "files": ("קבצים", "Files"),
    "material": ("חומר", "Material"),
    "properties": ("מאפיינים", "Properties"),
    "part_numbers": ("מספרי חלק", "Part numbers"),
    "mates": ("אילוצים", "Mates"),
    "held": ("קיבוע רכיבים", "Components held"),
    "interference": ("התנגשויות", "Interference"),
    "sketches": ("סקיצות", "Sketches"),
    "not_checked": ("לא נבדקו", "Not checked"),
}
VERDICT = {"ready": ("מוכן לשחרור", "Ready for release"), "warnings": ("מוכן עם הערות", "Ready with warnings"),
           "not_ready": ("לא מוכן לשחרור", "Not ready for release")}
TAG = {"pass": ("תקין", "Pass"), "warn": ("אזהרה", "Warn"), "fail": ("נכשל", "Fail"), "info": ("מידע", "Info"),
       "skipped": ("דולג", "Skipped")}
ORDER = ("fail", "warn", "info", "pass", "skipped")


# ---------------------------------------------------------------- pure part (tested without SolidWorks)
def pl(n, he, he_one, he_many, en_one, en_many):
    """Count + noun in the right number: pl(1, True, 'מסמך אחד', 'מסמכים', ...) -> 'מסמך אחד'."""
    if he:
        return he_one if n == 1 else f"{n} {he_many}"
    return f"{n} {en_one if n == 1 else en_many}"


def check(cid, status, summary, items=()):
    return {"id": cid, "status": status, "summary": summary, "items": list(items)}


def verdict(checks):
    st = {c["status"] for c in checks}
    return "not_ready" if "fail" in st else ("warnings" if "warn" in st else "ready")


def missing_props(props, required):
    """Required names missing from {name: value} (case-insensitive; empty value = missing). The default 'part
    number' / 'description' requirements accept any of their aliases."""
    low = {k.lower() for k, v in (props or {}).items() if str(v).strip()}
    out = []
    for r in required:
        names = PN_PROPS if r == "@pn" else DESC_PROPS if r == "@desc" else (r,)
        if not any(n.lower() in low for n in names):
            out.append({"@pn": "PartNo", "@desc": "Description"}.get(r, r))
    return out


def duplicate_part_numbers(docs):
    """docs: [{name, path, props}] -> [(part number, [file names])] used by more than one file."""
    seen = {}
    for d in docs:
        low = {k.lower(): v for k, v in (d.get("props") or {}).items()}
        pn = next((str(low[n.lower()]).strip() for n in PN_PROPS if str(low.get(n.lower(), "")).strip()), "")
        if pn:
            seen.setdefault(pn, set()).add(re.split(r"[\\/]", d["path"])[-1])
    return [(pn, sorted(f)) for pn, f in sorted(seen.items()) if len(f) > 1]


def classify_interference(pairs):
    """pairs: [{components: [names], paths: [paths], mm3}] -> (unexpected, probably_designed)."""
    bad, designed = [], []
    for p in pairs:
        text = " ".join(p.get("components", [])) + " " + " ".join(p.get("paths", []))
        (designed if FASTENER.search(text) else bad).append(p)
    return bad, designed


def card_lines(res, lang="he"):
    """The result card as tab lines: a bold verdict, then one '[תקין] / [אזהרה] / [נכשל] / [מידע]' line per check
    (the tab shows them as a card - swpanel_taskpane.Panel.rich). Worst first."""
    k = 0 if lang == "he" else 1
    lines = [f"**{VERDICT[res['verdict']][k]}: {os.path.splitext(res['doc'])[0]}**"]
    for c in sorted(res["checks"], key=lambda c: ORDER.index(c["status"])):
        if c["status"] in ("skipped", "pass"):
            continue
        lines.append(f"[{TAG[c['status']][k]}] {TITLES[c['id']][k]}: {c['summary']}")
    ok = [TITLES[c["id"]][k] for c in res["checks"] if c["status"] == "pass"]
    if ok:                                            # what passed: one line, the card stays short
        lines.append(f"[{TAG['pass'][k]}] " + ", ".join(ok))
    return lines


def report_html(res, lang="he"):
    """A standalone HTML card (prints well, opens anywhere): the verdict, every check with its names."""
    k = 0 if lang == "he" else 1
    colour = {"pass": "#3ecf8e", "warn": "#f0b429", "fail": "#ff8a8f", "info": "#7fa2ff", "skipped": "#7a8291"}
    vcol = {"ready": "#3ecf8e", "warnings": "#f0b429", "not_ready": "#ff8a8f"}[res["verdict"]]
    rows = []
    for c in sorted(res["checks"], key=lambda c: ORDER.index(c["status"])):
        items = "".join(f"<li><bdi>{html.escape(str(i))}</bdi></li>" for i in c["items"][:200])
        more = f"<li>+{len(c['items']) - 200}</li>" if len(c["items"]) > 200 else ""
        rows.append(f'<div class="chk"><span class="tag" style="background:{colour[c["status"]]}">'
                    f'{TAG[c["status"]][k]}</span><b>{html.escape(TITLES[c["id"]][k])}</b> '
                    f'<span class="sum">{html.escape(c["summary"])}</span>'
                    + (f"<ul>{items}{more}</ul>" if items else "") + "</div>")
    head = ("בדיקה לפני שחרור", "Pre-release check")[k]
    meta = f"{html.escape(res.get('path') or '')} · {html.escape(res.get('date', ''))} · {res.get('seconds', 0)} s"
    return (f'<!DOCTYPE html><html lang="{("he", "en")[k]}" dir="{("rtl", "ltr")[k]}"><head><meta charset="utf-8">'
            f"<title>{head} - {html.escape(res['doc'])}</title><style>"
            "body{font:14px 'Segoe UI',Arial,sans-serif;background:#0e1014;color:#e8ebf0;margin:0;padding:24px}"
            ".card{max-width:760px;margin:auto;background:#1a1d24;border:1px solid #2c313b;border-radius:12px;"
            "padding:18px 20px}.v{font-size:20px;font-weight:700;margin:2px 0 4px}.meta{color:#a1a9b6;font-size:12px;"
            "margin-bottom:14px;direction:ltr;text-align:start}.chk{border-top:1px solid #2c313b;padding:9px 0}"
            ".tag{display:inline-block;color:#0e1014;font-weight:700;font-size:11px;border-radius:4px;padding:1px 8px;"
            "margin-inline-end:8px}.sum{color:#c4cad4}ul{margin:6px 0 0;padding-inline-start:22px;color:#a1a9b6;"
            "font-size:12.5px}@media print{body{background:#fff;color:#000}.card{border-color:#ccc;background:#fff}"
            ".sum,ul,.meta{color:#333}}</style></head><body><div class=\"card\">"
            f'<div style="color:#a1a9b6;font-size:12px">{head}</div>'
            f'<div class="v" style="color:{vcol}">{VERDICT[res["verdict"]][k]}: '
            f'<bdi dir="ltr">{html.escape(res["doc"])}</bdi></div>'
            f'<div class="meta">{meta}</div>{"".join(rows)}</div></body></html>')


# ---------------------------------------------------------------- SolidWorks part (live)
def _props(T, doc, config=""):
    out = {}
    for cfg in ("", config) if config else ("",):
        try:
            cpm = T(doc.Extension.CustomPropertyManager(cfg), "ICustomPropertyManager")
            for n in cpm.GetNames() or ():
                r = cpm.Get6(n, False)
                v = r[2] if isinstance(r, tuple) and len(r) > 2 else r
                if v not in (None, ""):
                    out[n] = str(v)
        except Exception:
            continue
    return out


def _doc_facts(T, doc, cfg=""):
    """Rebuild errors / warnings, material (parts), properties, sketches not fully defined - one feature walk."""
    import audit
    feats = audit.walk(doc)
    errs, warns, loose = [], [], []
    for f in feats:
        code, warn = audit.errors_of(f)
        if code and not (f.Name == "Equations" and code == 51):      # transient after equations added by API
            (warns if warn else errs).append(f.Name)
        if f.GetTypeName2() in audit.SKETCH_TYPES:
            try:
                if T(f.GetSpecificFeature2(), "ISketch").GetConstrainedStatus() != 3:
                    loose.append(f.Name)
            except Exception:
                pass
    facts = {"errors": errs, "warnings": warns, "sketches_loose": loose, "props": _props(T, doc, cfg),
             "material": None, "kind": {1: "part", 2: "assembly", 3: "drawing"}.get(doc.GetType(), "?")}
    if doc.GetType() == 1:
        r = T(doc, "IPartDoc").GetMaterialPropertyName2(cfg or "", "")
        facts["material"] = (r[0] if isinstance(r, tuple) else r) or None
    return facts


def _manager(T, asm):
    m = asm.InterferenceDetectionManager
    return T(m, "IInterferenceDetectionMgr") if m is not None else None


def _interference(sw, T, doc):
    """Interfering pairs, or None when SolidWorks gives no detection manager. Live 2026-12-09: an assembly opened
    hidden by path (--doc, a background agent) has none; it is shown for the check and hidden again, and the user's
    active document comes back."""
    asm = T(doc, "IAssemblyDoc")
    mgr = _manager(T, asm)
    shown, user = False, None
    if mgr is None and not doc.Visible:
        import sw_common as c
        user = c.active_title(sw)
        try:
            doc.Visible = True
            sw.ActivateDoc3(doc.GetTitle(), False, 0, 0)
            shown = True
            mgr = _manager(T, asm)
        except Exception:
            mgr = None
    try:
        if mgr is None:
            return None
        mgr.TreatCoincidenceAsInterference = False
        mgr.IncludeMultibodyPartInterferences = False
        pairs = {}
        try:
            for itf in (mgr.GetInterferences() or ()):
                itf = T(itf, "IInterference")
                comps = [T(c, "IComponent2") for c in itf.Components]
                key = tuple(sorted(c.Name2 for c in comps))
                p = pairs.setdefault(key, {"components": list(key), "paths": sorted({os.path.basename(c.GetPathName())
                                                                                    for c in comps}), "mm3": 0.0})
                p["mm3"] += itf.Volume / MM ** 3
        finally:
            mgr.Done()
        return sorted(pairs.values(), key=lambda p: -p["mm3"])
    finally:
        if shown:
            import sw_common as c
            c.hide_for_background(sw, doc, user)


def run(sw, doc, required=("@pn", "@desc"), interference=True, lang="he", step=None):
    """-> result dict {doc, path, kind, verdict, checks[], card[], not_checked[]}."""
    from sw_common import T
    t0 = time.time()
    doc = T(doc, "IModelDoc2")
    say = step or (lambda *a: None)
    he = lang == "he"
    checks, docs, not_checked = [], [], []
    top_path = doc.GetPathName()
    is_asm = doc.GetType() == 2
    if doc.GetType() not in (1, 2):
        raise RuntimeError("release check: open a part or an assembly (a drawing: check its model)")

    # saved
    if not top_path:
        checks.append(check("saved", "warn", "המסמך לא נשמר מעולם" if he else "never saved"))
    elif doc.GetSaveFlag():
        checks.append(check("saved", "warn", "יש שינויים שלא נשמרו" if he else "unsaved changes"))
    else:
        checks.append(check("saved", "pass", "שמור" if he else "saved"))

    say("reading the documents", 1, 4)
    top = _doc_facts(T, doc, T(doc.GetActiveConfiguration(), "IConfiguration").Name)
    docs.append({"name": doc.GetTitle(), "path": top_path or doc.GetTitle(), "kind": top["kind"], **top})
    missing_files, comps = [], []
    if is_asm:
        asm = T(doc, "IAssemblyDoc")
        seen = {(top_path or "").lower()}
        comps = [T(c, "IComponent2") for c in (asm.GetComponents(False) or ())]
        for c in comps:
            if c.IsSuppressed():
                continue
            path = c.GetPathName()
            if path and not os.path.exists(path) and not getattr(c, "IsVirtual", False):
                missing_files.append(os.path.basename(path))
            key = path.lower()
            if key in seen:
                continue
            seen.add(key)
            md = c.GetModelDoc2() or sw.GetOpenDocumentByName(path)
            if md is None:
                not_checked.append(os.path.basename(path))
                continue
            md = T(md, "IModelDoc2")
            f = _doc_facts(T, md, c.ReferencedConfiguration or "")
            docs.append({"name": os.path.basename(path), "path": path, **f})

    # rebuild
    errs = [f"{os.path.basename(d['path'])}: {', '.join(d['errors'][:8])}" for d in docs if d["errors"]]
    warns = [f"{os.path.basename(d['path'])}: {', '.join(d['warnings'][:8])}" for d in docs if d["warnings"]]
    if errs:
        checks.append(check("rebuild", "fail", pl(len(errs), he, "מסמך אחד עם שגיאות", "מסמכים עם שגיאות",
                                                   "document with errors", "documents with errors"), errs + warns))
    elif warns:
        checks.append(check("rebuild", "warn", pl(len(warns), he, "מסמך אחד עם אזהרות", "מסמכים עם אזהרות",
                                                   "document with warnings", "documents with warnings"), warns))
    else:
        checks.append(check("rebuild", "pass", (f"אין שגיאות ב-{len(docs)} מסמכים" if he
                                                else f"no errors in {len(docs)} documents")))
    # files
    if is_asm:
        mf = sorted(set(missing_files))
        checks.append(check("files", "fail" if mf else "pass",
                            pl(len(mf), he, "קובץ אחד לא נמצא", "קבצים לא נמצאו", "file not found", "files not found") if mf
                            else ("כל הקבצים נמצאו" if he else "all files found"), mf))
    # material
    parts = [d for d in docs if d["kind"] == "part"]
    nomat = [os.path.basename(d["path"]) for d in parts if not d["material"]]
    checks.append(check("material", "fail" if nomat else "pass",
                        (f"{len(nomat)} מתוך {len(parts)} חלקים בלי חומר" if he
                         else f"{len(nomat)} of {len(parts)} parts without material") if nomat
                        else (f"לכל {len(parts)} החלקים יש חומר" if he else f"all {len(parts)} parts have one"), nomat))
    # properties
    req = [r for r in required if r]
    miss = []
    for d in docs:
        m = missing_props(d["props"], req)
        if m:
            miss.append(f"{os.path.basename(d['path'])}: {', '.join(m)}")
    names = ", ".join({"@pn": "PartNo", "@desc": "Description"}.get(r, r) for r in req)
    checks.append(check("properties", "warn" if miss else "pass",
                        (pl(len(miss), he, "מסמך אחד", "מסמכים", "document", "documents") + (" בלי " if he else " missing ") + names)
                        if miss else (f"{names} קיימים בכל המסמכים" if he else f"{names} everywhere"), miss))
    # part numbers
    dup = duplicate_part_numbers(docs)
    checks.append(check("part_numbers", "fail" if dup else "pass",
                        pl(len(dup), he, "מספר חלק אחד משותף לכמה קבצים", "מספרי חלק משותפים לכמה קבצים",
                           "part number on several files", "part numbers on several files")
                        if dup else ("אין כפילויות" if he else "none"), [f"{pn}: {', '.join(f)}" for pn, f in dup]))
    if is_asm:
        import asmtools
        say("mates and how the components are held", 2, 4)
        me = asmtools.mate_errors(doc)
        bad = [f"{n} ({c})" for n, c, w in me if c and not w]
        mw = [n for n, c, w in me if w or not c]
        checks.append(check("mates", "fail" if bad else ("warn" if mw else "pass"),
                            (f"{len(bad)} שגיאות, {len(mw)} אזהרות" if he else f"{len(bad)} errors, {len(mw)} warnings")
                            if (bad or mw) else ("ללא שגיאות" if he else "no errors"), bad + mw))
        held = asmtools.check_held(doc, log=False, raise_on_fail=False)
        why = [f"{h['name']}: {h['why']}" for h in held if h.get("why")]
        checks.append(check("held", "warn" if why else "pass",
                            pl(len(why), he, "הרכבה אחת עם רכיב מקובע או צף", "הרכבות עם רכיב מקובע או צף",
                               "assembly with fixed / floating components", "assemblies with fixed / floating components") if why
                            else ("כל הרכיבים מוחזקים באילוצים" if he else "every component held by mates"), why))
        if interference:
            say("interference detection", 3, 4)
            was_clean = not doc.GetSaveFlag()
            pairs = _interference(sw, T, doc)
            if pairs is None:
                checks.append(check("interference", "info", "לא נבדקו: פתח את ההרכבה בחלון והרץ שוב" if he else
                                    "not checked: open the assembly in a window and run again"))
                pairs = []
                skip_itf = True
            else:
                skip_itf = False
            bad, designed = classify_interference(pairs)
            fmt = (lambda p: f"{' / '.join(p['components'])}: {p['mm3']:.1f} mm³")
            if skip_itf:
                pass
            elif bad:
                st, s = "warn", pl(len(bad), he, "זוג אחד מתנגש", "זוגות מתנגשים", "interfering pair", "interfering pairs")
            elif designed:
                st, s = "info", (pl(len(designed), he, "זוג אחד עם מחבר", "זוגות עם מחבר", "pair with a fastener",
                                     "pairs with a fastener") + (" (כנראה הברגה או לחיצה מתוכננת)" if he
                                                                 else " (probably a designed thread / press fit)"))
            else:
                st, s = "pass", ("אין התנגשויות" if he else "none")
            if not skip_itf:
                checks.append(check("interference", st, s, [fmt(p) for p in bad] + [
                    ("מתוכנן כנראה: " if he else "probably designed: ") + fmt(p) for p in designed]))
            if was_clean and doc.GetSaveFlag():
                checks[-1]["note"] = "the interference tool marked the assembly changed; nothing changed"
        else:
            checks.append(check("interference", "skipped", "--quick"))
    # sketches
    loose = [f"{os.path.basename(d['path'])}: {', '.join(d['sketches_loose'][:6])}" for d in docs if d["sketches_loose"]]
    checks.append(check("sketches", "info" if loose else "pass",
                        pl(len(loose), he, "מסמך אחד עם סקיצה לא מוגדרת", "מסמכים עם סקיצה לא מוגדרת",
                           "document with under-defined sketches", "documents with under-defined sketches") if loose else ("הכול מוגדר" if he else "all fully defined"), loose))
    if not_checked:
        checks.append(check("not_checked", "info", pl(len(not_checked), he, "רכיב קל אחד לא נבדק", "רכיבים קלים לא נבדקו",
                                                   "lightweight component not checked", "lightweight components not checked"),
                            not_checked))
    say("result card", 4, 4)
    res = {"doc": doc.GetTitle(), "path": top_path, "kind": "assembly" if is_asm else "part",
           "documents_checked": len(docs), "not_checked": not_checked, "checks": checks,
           "date": time.strftime("%Y-%m-%d %H:%M"), "seconds": round(time.time() - t0, 1)}
    res["verdict"] = verdict(checks)
    res["card"] = card_lines(res, lang)
    return res


def write_report(res, out_dir, lang="he"):
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, os.path.splitext(res["doc"])[0] + ".release_check")
    with open(base + ".html", "w", encoding="utf-8") as f:
        f.write(report_html(res, lang))
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    return base + ".html"


def parse_props(text):
    """'PartNo,Description' -> the default aliases for those two, other names as given."""
    out = []
    for p in (text or "").split(","):
        p = p.strip()
        if not p:
            continue
        out.append("@pn" if p.lower() in (n.lower() for n in PN_PROPS) else
                   "@desc" if p.lower() in (n.lower() for n in DESC_PROPS) else p)
    return out


def main():
    args = sys.argv[1:]
    opt = {}
    for k in ("--out", "--props", "--lang"):
        if k in args:
            i = args.index(k)
            opt[k] = args[i + 1]
            del args[i:i + 2]
    quick = "--quick" in args
    args = [a for a in args if a != "--quick"]
    from sw_common import connect, T
    sw = connect()
    doc = sw.GetOpenDocumentByName(os.path.abspath(args[0])) if args else sw.ActiveDoc
    if doc is None and args:
        p = os.path.abspath(args[0])
        r = sw.OpenDoc6(p, 2 if p.lower().endswith(".sldasm") else 1, 1 | 2, "", 0, 0)
        doc = r[0] if isinstance(r, tuple) else r
    if doc is None:
        print("no document (open one or give its path)")
        return 2
    lang = opt.get("--lang", "he")
    res = run(sw, T(doc, "IModelDoc2"), parse_props(opt.get("--props", "PartNo,Description")), not quick, lang)
    if opt.get("--out"):
        res["report"] = write_report(res, opt["--out"], lang)
    print("\n".join(res["card"]))
    print(json.dumps({k: v for k, v in res.items() if k != "card"}, ensure_ascii=False, indent=1))
    return 1 if res["verdict"] == "not_ready" else 0


if __name__ == "__main__":
    sys.exit(main())
