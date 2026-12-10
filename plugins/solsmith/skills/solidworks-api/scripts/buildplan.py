"""Build plan: one small JSON file that says what is built and how each piece is accepted - read by people, written
by Claude, checked by Python (zero tokens).

    {"name": "planetary gearbox 1:5",
     "globals": {"m": 2, "Z_SUN": 12, "Z_PLANET": 18, "Z_RING": 48},          shared interfaces, for people
     "expect": [{"text": "the gears turn together, 5:1", "check": "motion"},       what the user takes for granted,
                {"text": "nothing collides while it turns", "check": "interference"},   in their words, each tied
                {"text": "fits the 130 mm housing", "check": "size"}],                  to a check (or "manual")
     "parts": {"sun": {"file": "sun.SLDPRT", "agent": "sun",
                       "accept": {"volume_mm3": 6617, "tol_pct": 1, "bbox_mm": [28, 28, 42], "bodies": 1}}},
     "assembly": {"file": "planetary_gearbox.SLDASM",
                  "accept": {"held": true, "mate_errors": 0,
                             "interference": {"designed": ["PIN-1 / PLANET-1"]},
                             "motion": {"spec": "SUN-1:CARRIER-1=0.2,PLANET-1=-0.333", "axis": "z",
                                        "angles": [15, 40]}}}}
    A static assembly says so: "motion": {"none": "bracket, nothing moves"} - silence is not allowed.
    A screw / rack drive: "motion": {"linear": [{"driver": "SCREW-1", "follower": "JAW-1", "mm_per_turn": 3,
                                                  "axis": "x", "center_mm": [0, 0, 45]}]}
    Everything that moves has limits, checked over the whole range (travel_check: reaches both ends, stops there,
    clears every other part on the way):
        "travel": [{"part": "JAW-1", "axis": "x", "range": [43, 143]},                     slide: origin, mm
                   {"part": "LID-1", "axis": "y", "range": [0, 110], "kind": "turn", "center_mm": [0, 50, 20]}]
    or "travel": {"none": "gears turn without end"} - a moving assembly must say one or the other.

Files are relative to the plan's folder. Why (2026-12-09): every acceptance value of the gearbox lived only in
agent task text; agents printed a 13 % volume miss and saved, and nobody ran interference or motion before "done".
"travel" (2026-12-10 vise): the moving jaw could be dragged out of the body and through solid parts, and
interference was checked only where the jaw happened to sit; the screw drive could not be checked at all.
"expect" (2026-12-10): the user expected the gears to move together and not to collide, and never said so; the
build checked neither. Claude writes those unspoken expectations down before building, the user sees them in the
plan, and the gate judges each one through its check - or marks it "manual" (not checked, a person looks).
The worker's `gate --plan PATH` measures every part and the assembly against this file; this module is the pure
judging half (no SolidWorks), so it is tested anywhere.

    python buildplan.py check PLAN.json     problems in the file (exit 1 when any)
    python buildplan.py show PLAN.json      the plan as a table for people (--lang en)
"""
import json
import os
import sys

PART_KEYS = {"volume_mm3", "tol_pct", "bbox_mm", "bbox_tol_mm", "bodies", "rebuild_errors"}
ASM_KEYS = {"held", "mate_errors", "interference", "motion", "travel"}
# expect[].check -> the gate rows it reads (by the end of the row's name); "manual" = a person looks
EXPECT_CHECKS = {"motion": ("assembly: motion",), "interference": ("assembly: interference",),
                 "held": ("assembly: held by mates",), "travel": ("assembly: travel",), "mates": ("assembly: mate errors",),
                 "volume": (": volume",), "size": (": size",), "bodies": (": bodies",),
                 "rebuild": (": rebuild errors",), "manual": ()}
TAGS = {"he": {"pass": "[תקין]", "fail": "[נכשל]", "not_checked": "[אזהרה]", "info": "[מידע]"},
        "en": {"pass": "[Pass]", "fail": "[Fail]", "not_checked": "[Warn]", "info": "[Info]"}}
WORDS = {"he": {"not_checked": "לא נבדק", "missing": "הקובץ חסר", "pass": "עבר", "fail": "נכשל",
                "incomplete": "לא הושלם", "verdict": "שער קבלה", "volume": "נפח", "bbox": "מידות",
                "bodies": "גופים", "rebuild": "שגיאות בנייה", "held": "מוחזק בצימודים", "mates": "שגיאות צימוד",
                "interference": "חפיפה", "motion": "תנועה", "part": "חלק", "file": "קובץ", "accept": "קבלה"},
         "en": {"not_checked": "not checked", "missing": "file missing", "pass": "pass", "fail": "fail",
                "incomplete": "incomplete", "verdict": "Acceptance gate", "volume": "volume", "bbox": "size",
                "bodies": "bodies", "rebuild": "rebuild errors", "held": "held by mates", "mates": "mate errors",
                "interference": "interference", "motion": "motion", "part": "part", "file": "file",
                "accept": "accept"}}


def load(path):
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    plan["_dir"] = os.path.dirname(os.path.abspath(path))
    return plan


def path_of(plan, rel, agent=None):
    """A file of the plan. Not there and the piece names its agent: the agent's own folder (<save>/agents/<agent>,
    up to 3 levels above the plan) - live 2026-12-10, agents save in their own folders as they are told, the plan
    named its own folder, and the gate called every part missing."""
    p = rel if os.path.isabs(rel) else os.path.join(plan.get("_dir", ""), rel)
    if os.path.exists(p) or not agent or not rel:
        return p
    safe = "".join(ch for ch in agent if ch.isalnum() or ch in "-_ ").strip().replace(" ", "_")
    d = plan.get("_dir", "")
    for _ in range(4):
        q = os.path.join(d, "agents", safe, os.path.basename(rel))
        if os.path.exists(q):
            return q
        d = os.path.dirname(d)
    return p


def validate(plan):
    """-> list of problems (empty = usable). Catches what made 9.12 go wrong: no acceptance at all."""
    probs = []
    parts = plan.get("parts") or {}
    if not isinstance(parts, dict) or not parts:
        probs.append("parts: none")
    for name, p in (parts.items() if isinstance(parts, dict) else []):
        if not p.get("file"):
            probs.append(f"{name}: no file")
        acc = p.get("accept") or {}
        if not acc:
            probs.append(f"{name}: no accept values - a part without them cannot be judged")
        bad = set(acc) - PART_KEYS
        if bad:
            probs.append(f"{name}: unknown accept keys {sorted(bad)}")
        if "bbox_mm" in acc and (not isinstance(acc["bbox_mm"], list) or len(acc["bbox_mm"]) != 3):
            probs.append(f"{name}: bbox_mm must be [x, y, z]")
    asm = plan.get("assembly")
    if asm:
        if not asm.get("file"):
            probs.append("assembly: no file")
        acc = asm.get("accept") or {}
        bad = set(acc) - ASM_KEYS
        if bad:
            probs.append(f"assembly: unknown accept keys {sorted(bad)}")
        if "interference" not in acc:
            probs.append("assembly: no interference acceptance")
        mo = acc.get("motion")
        if mo is None:
            probs.append('assembly: no motion acceptance - give motion.spec, or {"none": "why nothing moves"}')
        elif not (isinstance(mo, dict) and (mo.get("none") or ":" in str(mo.get("spec", "")) or mo.get("linear"))):
            probs.append("assembly: motion.spec must be DRIVER:FOLLOWER=RATIO,... (or motion.linear for a screw)")
        for i, ln in enumerate((mo or {}).get("linear") or [] if isinstance(mo, dict) else []):
            if not (isinstance(ln, dict) and ln.get("driver") and ln.get("follower") and ln.get("mm_per_turn")
                    and ln.get("axis")):
                probs.append(f"assembly: motion.linear {i + 1} needs driver, follower, mm_per_turn, axis")
        moving = isinstance(mo, dict) and not mo.get("none")
        tr = acc.get("travel")
        if moving and tr is None:
            probs.append('assembly: it moves, so give travel limits: travel [{"part", "axis", "range"}] for each '
                         'moving part, or {"none": "why it has no ends"}')
        elif isinstance(tr, list):
            for i, t in enumerate(tr):
                if not (isinstance(t, dict) and t.get("part") and t.get("axis")
                        and isinstance(t.get("range"), list) and len(t["range"]) == 2):
                    probs.append(f"assembly: travel {i + 1} needs part, axis, range [min, max]")
                elif t.get("kind", "slide") not in ("slide", "turn"):
                    probs.append(f"assembly: travel {i + 1} kind must be slide or turn")
        elif tr is not None and not (isinstance(tr, dict) and tr.get("none")):
            probs.append('assembly: travel must be a list, or {"none": "why"}')
    for i, e in enumerate(plan.get("expect") or []):
        if not isinstance(e, dict) or not e.get("text"):
            probs.append(f"expect {i + 1}: needs text (the user's expectation in their words)")
        elif e.get("check") not in EXPECT_CHECKS:
            probs.append(f"expect {i + 1} ({e['text']}): check must be one of {sorted(EXPECT_CHECKS)}")
        elif e["check"] == "motion" and not any(((asm or {}).get("accept") or {}).get("motion", {}).get(k)
                                                 for k in ("spec", "linear")):
            probs.append(f"expect {i + 1} ({e['text']}): needs assembly.accept.motion.spec")
    return probs


def judge_expect(plan, rows):
    """The user's unspoken expectations, each judged by the gate rows of its check. -> rows (prepended to the card
    so people read their own words first)."""
    out = []
    for e in plan.get("expect") or []:
        if not isinstance(e, dict) or not e.get("text"):
            continue
        ends = EXPECT_CHECKS.get(e.get("check"), ())
        hit = [r for r in rows if ends and any(r["check"].endswith(x) or r["check"] == x for x in ends)]
        if not hit:
            st, got = "not_checked", ("a person checks" if e.get("check") == "manual" else "no check ran")
        elif any(r["status"] == "fail" for r in hit):
            st, got = "fail", "; ".join(str(r["got"]) for r in hit if r["status"] == "fail")
        elif any(r["status"] == "not_checked" for r in hit):
            st, got = "not_checked", "-"
        else:
            st, got = "pass", "yes"
        out.append(_row(f"expected: {e['text']}", e.get("check"), got, st))
    return out


def _row(check, want, got, status):
    return {"check": check, "want": want, "got": got, "status": status}


def judge_part(name, acc, size, errors):
    """acc: the part's accept values; size: the worker's size() ({bodies, bbox_mm, volume_mm3}) or None when the
    file is missing; errors: rebuild errors [[feature, code]]. -> rows."""
    if size is None:
        return [_row(f"{name}: file", "saved", "missing", "fail")]
    rows = []
    tol = float(acc.get("tol_pct", 1.0)) / 100.0
    if "volume_mm3" in acc:
        want, got = float(acc["volume_mm3"]), size.get("volume_mm3")
        ok = got is not None and abs(got - want) <= max(0.5, abs(want) * tol)
        diff = f" ({(got - want) / want * 100:+.1f} %)" if got is not None and want else ""
        rows.append(_row(f"{name}: volume", f"{want:g} mm3 ±{tol * 100:g} %", f"{got}{diff}", "pass" if ok else "fail"))
    else:
        rows.append(_row(f"{name}: volume", "-", size.get("volume_mm3"), "not_checked"))
    if "bbox_mm" in acc:
        bt = float(acc.get("bbox_tol_mm", 0.05))
        got = size.get("bbox_mm") or []
        ok = len(got) == 3 and all(abs(g - w) <= bt for g, w in zip(sorted(got), sorted(acc["bbox_mm"])))
        rows.append(_row(f"{name}: size", acc["bbox_mm"], got, "pass" if ok else "fail"))
    want_b = acc.get("bodies", 1)
    rows.append(_row(f"{name}: bodies", want_b, size.get("bodies"), "pass" if size.get("bodies") == want_b else "fail"))
    allowed = acc.get("rebuild_errors", 0)
    rows.append(_row(f"{name}: rebuild errors", allowed, len(errors or []),
                     "pass" if len(errors or []) <= allowed else "fail"))
    return rows


def judge_assembly(acc, res):
    """acc: the assembly's accept values; res: the worker's asm_check result (or None when the file is missing).
    Every acceptance item that did not run is a 'not_checked' row - never silently a pass."""
    if res is None:
        return [_row("assembly: file", "saved", "missing", "fail")]
    rows = []
    if acc.get("held", True):
        rows.append(_row("assembly: held by mates", True, res.get("held_ok"), "pass" if res.get("held_ok") else "fail"))
    n_err = len(res.get("mate_errors") or [])
    rows.append(_row("assembly: mate errors", acc.get("mate_errors", 0), n_err,
                     "pass" if n_err <= acc.get("mate_errors", 0) else "fail"))
    if "interference" in acc:
        itf = res.get("interference")
        if not isinstance(itf, dict):
            rows.append(_row("assembly: interference", "none beyond designed", "-", "not_checked"))
        else:
            designed = {" / ".join(sorted(p.split(" / "))) for p in (acc["interference"] or {}).get("designed", [])}
            bad = [r for r in itf.get("rows", []) if " / ".join(sorted(r["components"])) not in designed]
            rows.append(_row("assembly: interference", "none beyond designed",
                             "; ".join(f"{' / '.join(r['components'])} {r['mm3']} mm3" for r in bad) or "none",
                             "fail" if bad else "pass"))
    if isinstance(acc.get("motion"), dict) and acc["motion"].get("none"):
        rows.append(_row("assembly: motion", "static", acc["motion"]["none"], "info"))
    elif "motion" in acc and acc["motion"].get("spec"):
        mo = res.get("motion")
        if not isinstance(mo, dict):
            rows.append(_row("assembly: motion", acc["motion"].get("spec"), "-", "not_checked"))
        else:
            rows.append(_row("assembly: motion", acc["motion"].get("spec"),
                             "; ".join(mo.get("problems") or []) or ("as designed" + (
                                 f" (driven by {mo['driver']}: {mo['note']})" if mo.get("note") else "")),
                             "pass" if mo.get("ok") else "fail"))
    if isinstance(acc.get("motion"), dict):
        got = res.get("linear") or []
        for i, ln in enumerate(acc["motion"].get("linear") or []):
            want = f"{ln.get('driver')} -> {ln.get('follower')} {ln.get('mm_per_turn')} mm/turn"
            r = got[i] if i < len(got) and isinstance(got[i], dict) else None
            if r is None:
                rows.append(_row("assembly: motion", want, "-", "not_checked"))
            else:
                rows.append(_row("assembly: motion", want, "; ".join(r.get("problems") or [])
                                 or f"{r.get('measured_mm_per_turn')} mm/turn", "pass" if r.get("ok") else "fail"))
    tr = acc.get("travel")
    if isinstance(tr, dict) and tr.get("none"):
        rows.append(_row("assembly: travel", "no ends", tr["none"], "info"))
    elif isinstance(tr, list):
        got = res.get("travel") or []
        for i, t in enumerate(tr):
            want = f"{t.get('part')} {t.get('range')} {t.get('kind', 'slide')}: reaches both ends, stops, clears"
            r = got[i] if i < len(got) and isinstance(got[i], dict) else None
            if r is None:
                rows.append(_row("assembly: travel", want, "-", "not_checked"))
            else:
                rows.append(_row("assembly: travel", want, "; ".join(r.get("problems") or []) or "yes",
                                 "pass" if r.get("ok") else "fail"))
    return rows


def verdict(rows):
    if any(r["status"] == "fail" for r in rows):
        return "fail"
    if any(r["status"] == "not_checked" for r in rows):
        return "incomplete"
    return "pass"


def card(rows, lang="he"):
    """Lines the tab draws as one result card (same tags as release_check): verdict first, then failures, then
    'not checked', passes last."""
    t, w = TAGS.get(lang, TAGS["he"]), WORDS.get(lang, WORDS["he"])
    v = verdict(rows)
    tag = {"pass": t["pass"], "fail": t["fail"], "incomplete": t["not_checked"]}[v]
    out = [f"{tag} {w['verdict']}: {w[v]}"]
    order = {"fail": 0, "not_checked": 1, "pass": 2}
    rows = sorted(rows, key=lambda r: (not r["check"].startswith("expected: "), order.get(r["status"], 3)))
    for r in rows:
        st = r["status"]
        extra = f" ({w['not_checked']})" if st == "not_checked" else ""
        out.append(f"{t.get(st, t['info'])} {r['check']}: {r['got']} / {r['want']}{extra}")
    return out


def show(plan, lang="he"):
    """The plan as a plain table for people (they edit the JSON, or ask Claude to)."""
    w = WORDS.get(lang, WORDS["he"])
    lines = [f"# {plan.get('name', '')}".rstrip(), ""]
    if plan.get("globals"):
        lines.append(", ".join(f"{k} = {v}" for k, v in plan["globals"].items()))
        lines.append("")
    for e in plan.get("expect") or []:
        if isinstance(e, dict) and e.get("text"):
            lines.append(f"- {e['text']} ({e.get('check', '?')})")
    if plan.get("expect"):
        lines.append("")
    lines.append(f"| {w['part']} | {w['file']} | {w['volume']} | {w['bbox']} |")
    lines.append("| --- | --- | --- | --- |")
    for name, p in (plan.get("parts") or {}).items():
        a = p.get("accept") or {}
        vol = f"{a['volume_mm3']:g} ±{a.get('tol_pct', 1):g} %" if "volume_mm3" in a else "-"
        box = " × ".join(f"{v:g}" for v in a["bbox_mm"]) if "bbox_mm" in a else "-"
        lines.append(f"| {name} | {p.get('file', '')} | {vol} | {box} |")
    asm = plan.get("assembly")
    if asm:
        a = asm.get("accept") or {}
        lines.append("")
        lines.append(f"{asm.get('file', '')}: {w['interference']} "
                     f"{'-' if 'interference' not in a else ', '.join(a['interference'].get('designed', [])) or '0'}"
                     f"; {w['motion']} {(a.get('motion') or {}).get('spec') or (a.get('motion') or {}).get('none') or '-'}")
    return "\n".join(lines)


def main(argv):
    if len(argv) < 2 or argv[0] not in ("check", "show"):
        print(__doc__)
        return 2
    plan = load(argv[1])
    lang = argv[argv.index("--lang") + 1] if "--lang" in argv else "he"
    if argv[0] == "show":
        print(show(plan, lang))
        return 0
    probs = validate(plan)
    for p in probs:
        print(p)
    print("ok" if not probs else f"{len(probs)} problem(s)")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
