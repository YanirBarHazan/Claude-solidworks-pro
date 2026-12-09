"""Engineering calculations that show their work: every result with its formula, the numbers put in, the unit
and the source - and an Excel file with LIVE formulas (change an input cell, the results follow).
No SolidWorks needed. Standard library only.

    python calc.py list
    python calc.py bolt d=8 grade=8.8 [K=0.2] [c=0.75]          [--xlsx FILE] [--lang he|en] [--json]
    python calc.py torque P=1.5 n=1450 [i=20] [eta=0.95]
    python calc.py thermal L=500 dT=60 material=aluminium [material2=steel]   (or alpha= / alpha2= in 1e-6 / °C)
    python calc.py snap t=1.6 y=0.6 L=12 b=6 E=3500 eps_max=2

Units: mm, N, MPa, N·m, kW, rpm, °C. A value not given takes its default (shown as an input with its source),
except the ones marked required. Not a substitute for the engineer's judgement: the source says where the formula
holds (elastic, constant section); checks that fail are flagged in the result.
Stress, deflection and factor of safety of the user's design (beams, shafts, vessels) are Pro (pro/stress) - not
here."""
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SHIGLEY = "Shigley's Mechanical Engineering Design, 10th ed."
ISO898 = "ISO 898-1 (bolt property classes)"
BAYER = "Bayer MaterialScience, Snap-Fit Joints for Plastics - A Design Guide (cantilever, constant section)"

# ISO 261 coarse pitch (mm) by nominal diameter
COARSE_PITCH = {1.6: 0.35, 2: 0.4, 2.5: 0.45, 3: 0.5, 4: 0.7, 5: 0.8, 6: 1.0, 8: 1.25, 10: 1.5, 12: 1.75, 14: 2.0,
                16: 2.0, 18: 2.5, 20: 2.5, 22: 2.5, 24: 3.0, 27: 3.0, 30: 3.5, 36: 4.0}
# ISO 898-1 proof stress Sp (MPa); 8.8 is 580 up to M16, 600 above
PROOF = {"4.6": 225, "4.8": 310, "5.6": 280, "5.8": 380, "6.8": 440, "8.8": 580, "9.8": 650, "10.9": 830,
         "12.9": 970}
# typical linear expansion, 1e-6 / °C at room temperature - the material's datasheet wins
ALPHA = {"steel": 12.0, "stainless": 17.3, "aluminium": 23.1, "aluminum": 23.1, "brass": 19.0, "copper": 16.6,
         "titanium": 8.6, "cast iron": 10.5, "pla": 68.0, "abs": 90.0, "petg": 68.0, "nylon": 80.0, "pom": 110.0}


def _bolt_lookup(v):
    out = {}
    if "P" not in v:
        p = COARSE_PITCH.get(float(v["d"]))
        if p is None:
            raise ValueError(f"no coarse pitch for d={v['d']}: give P=")
        out["P"] = (p, "ISO 261 coarse pitch")
    if "Sp" not in v:
        g = str(v.get("grade", "8.8"))
        if g not in PROOF:
            raise ValueError(f"grade {g}: one of {', '.join(PROOF)} or give Sp=")
        sp = 600 if g == "8.8" and float(v["d"]) > 16 else PROOF[g]
        out["Sp"] = (sp, f"{ISO898}, proof stress of class {g}")
    return out


def _thermal_lookup(v):
    out = {}
    for sym, key in (("alpha", "material"), ("alpha2", "material2")):
        if sym in v:
            continue
        m = str(v.get(key, "")).lower()
        if not m and sym == "alpha2":                    # no mating part: it does not grow
            out[sym] = (0.0, "no mating part given (material2= / alpha2=)")
            continue
        if m not in ALPHA:
            raise ValueError(f"give {sym}= (1e-6/°C) or {key}= one of {', '.join(ALPHA)}")
        out[sym] = (ALPHA[m], f"typical value for {m} - check the material's datasheet")
    return out


# inputs: (symbol, Hebrew, English, unit, default or None = required, source of the default)
# steps:  (symbol, Hebrew, English, unit, python expression, readable formula, source)
# checks: (python expression -> True when OK, Hebrew, English)
CALCS = {
    "bolt": {
        "title": ("מומנט הידוק ועומס מוקדם לבורג", "Bolt tightening torque and preload"),
        "inputs": [("d", "קוטר נומינלי", "nominal diameter", "mm", None, ""),
                   ("P", "פסיעה", "pitch", "mm", None, "ISO 261"),
                   ("Sp", "מאמץ הוכחה", "proof stress", "MPa", None, ISO898),
                   ("K", "מקדם מומנט", "torque coefficient", "-", 0.2,
                    f"{SHIGLEY} ch. 8: 0.2 when the condition is not stated (zinc 0.20, lubricated 0.18, black 0.30)"),
                   ("c", "חלק מעומס ההוכחה", "preload / proof load", "-", 0.75,
                    f"{SHIGLEY} ch. 8: 0.75 reusable joint, 0.90 permanent")],
        "lookup": _bolt_lookup,
        "auto": ("P", "Sp"),
        "steps": [("As", "שטח מאמץ מתיחה", "tensile stress area", "mm²", "pi/4*(d-0.9382*P)**2",
                   "As = π/4 · (d − 0.9382·P)²", "ISO 898-1 / ISO 724"),
                  ("Fp", "עומס הוכחה", "proof load", "N", "Sp*As", "Fp = Sp · As", ISO898),
                  ("Fi", "עומס מוקדם", "preload", "N", "c*Fp", "Fi = c · Fp", f"{SHIGLEY} ch. 8"),
                  ("T", "מומנט הידוק", "tightening torque", "N·m", "K*Fi*d/1000", "T = K · Fi · d",
                   f"{SHIGLEY} ch. 8 (torque - preload relation)")],
        "checks": [],
    },
    "torque": {
        "title": ("הספק, מהירות ומומנט", "Power, speed and torque"),
        "inputs": [("P", "הספק", "power", "kW", None, ""), ("n", "מהירות", "speed", "rpm", None, ""),
                   ("i", "יחס תמסורת (כניסה / יציאה)", "gear ratio (in / out)", "-", 1.0, "1 = direct drive"),
                   ("eta", "נצילות התמסורת", "drive efficiency", "-", 1.0, "1 = no losses; gears ~0.95-0.98 per stage")],
        "steps": [("T_in", "מומנט בכניסה", "input torque", "N·m", "9549*P/n", "T = 9549 · P / n  (= P / ω)",
                   "P = T · ω, ω = 2π·n/60"),
                  ("n_out", "מהירות ביציאה", "output speed", "rpm", "n/i", "n_out = n / i", ""),
                  ("T_out", "מומנט ביציאה", "output torque", "N·m", "T_in*i*eta", "T_out = T_in · i · η", "")],
        "checks": [],
    },
    "thermal": {
        "title": ("התארכות תרמית", "Thermal expansion"),
        "inputs": [("L", "אורך", "length", "mm", None, ""), ("dT", "שינוי טמפרטורה", "temperature change", "°C", None, ""),
                   ("alpha", "מקדם התפשטות", "expansion coefficient", "1e-6/°C", None, ""),
                   ("alpha2", "מקדם התפשטות של החלק השני", "expansion coefficient of the mating part", "1e-6/°C",
                    None, "")],
        "lookup": _thermal_lookup,
        "auto": ("alpha", "alpha2"),
        "steps": [("dL", "שינוי אורך", "change of length", "mm", "alpha*1e-6*L*dT", "ΔL = α · L · ΔT",
                   "linear thermal expansion"),
                  ("dL2", "שינוי אורך של החלק השני", "change of length of the mating part", "mm",
                   "alpha2*1e-6*L*dT", "ΔL2 = α2 · L · ΔT", "linear thermal expansion"),
                  ("dGap", "שינוי המרווח (חיובי: החלק השני גדל יותר)", "change of the gap (positive: the mating part grows more)", "mm", "dL2-dL",
                   "Δgap = ΔL2 − ΔL", "")],
        "checks": [],
    },
    "snap": {
        "title": ("תפס קפיצי (קנטילבר)", "Cantilever snap fit"),
        "inputs": [("t", "עובי הזרוע בשורש", "arm thickness at the root", "mm", None, ""),
                   ("y", "גובה השן (שקיעה)", "undercut (deflection)", "mm", None, ""),
                   ("L", "אורך הזרוע", "arm length", "mm", None, ""), ("b", "רוחב הזרוע", "arm width", "mm", None, ""),
                   ("E", "מודול אלסטיות (סקנט)", "secant modulus", "MPa", None, "material datasheet"),
                   ("eps_max", "עיבור מותר", "allowed strain", "%", None, "material datasheet / " + BAYER)],
        "steps": [("eps", "עיבור בשורש", "strain at the root", "%", "1.5*t*y/L**2*100", "ε = 1.5 · t · y / L²", BAYER),
                  ("F", "כוח כפיפה", "deflection force", "N", "b*t**2/6*E*(eps/100)/L", "P = (b·t²/6) · E·ε / L",
                   BAYER)],
        "checks": [("eps <= eps_max", "העיבור בתוך המותר", "strain within the allowed value")],
    },
}

FUNCS = {"pi": math.pi, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan, "atan": math.atan,
         "radians": math.radians, "degrees": math.degrees, "abs": abs}
XL_FUNCS = {"pi": "PI()", "sqrt": "SQRT", "sin": "SIN", "cos": "COS", "tan": "TAN", "atan": "ATAN",
            "radians": "RADIANS", "degrees": "DEGREES", "abs": "ABS"}
TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")


def evaluate(expr, values):
    return eval(expr, {"__builtins__": {}}, {**FUNCS, **values})      # noqa: S307 - our own expressions only


def to_excel(expr, cells):
    """Python expression -> Excel formula, symbols -> their cells (cells: {symbol: 'C3'})."""
    def tok(m):
        w = m.group(0)
        if w in cells:
            return cells[w]
        if w in XL_FUNCS:
            return XL_FUNCS[w]
        raise ValueError(f"unknown name {w!r} in {expr}")
    out = TOKEN.sub(tok, expr.replace("**", "^"))
    return out.replace("PI()(", "PI()*(")


def with_numbers(expr, values):
    """'K*Fi*d/1000' -> '0.2·16975·8/1000'."""
    def tok(m):
        w = m.group(0)
        if w in values:
            x = values[w]
            return f"({_fmt(x)})" if isinstance(x, (int, float)) and x < 0 else _fmt(x)
        return "π" if w == "pi" else w
    return TOKEN.sub(tok, expr).replace("**", "^").replace("*", "·")


def _fmt(x):
    if isinstance(x, str):
        return x
    if x == 0:
        return "0"
    a = abs(x)
    if a >= 1000:
        return f"{x:,.0f}"
    if a >= 1:
        return f"{x:.4g}" if a < 100 else f"{x:.1f}".rstrip("0").rstrip(".")
    return f"{x:.3g}"


def compute(name, given, lang="he"):
    """-> {calc, title, inputs[{sym, label, unit, value, source}], steps[{sym, label, unit, value, formula,
    with_numbers, source}], checks[{ok, text}], lines[]}"""
    if name not in CALCS:
        raise KeyError(f"unknown calculation {name!r}: one of {', '.join(CALCS)}")
    spec = CALCS[name]
    k = 0 if lang == "he" else 1
    syms = {i[0] for i in spec["inputs"]}
    v = {}
    for key, val in given.items():
        if key in syms:
            try:
                v[key] = float(val)
            except (TypeError, ValueError):
                raise ValueError(f"{name}: {key} must be a number, not {val!r}") from None
        else:
            v[key] = str(val)                          # a choice: grade=8.8, material=steel
    for sym, he, en, unit, default, src in spec["inputs"]:
        if sym not in v and default is None and sym not in spec.get("auto", ()):
            raise ValueError(f"{name}: {sym} ({en}, {unit}) is required")
    sources = {}
    looked = spec.get("lookup", lambda _v: {})(v)
    for sym, (val, src) in looked.items():
        v[sym] = val
        sources[sym] = src
    inputs = []
    for sym, he, en, unit, default, src in spec["inputs"]:
        if sym not in v:
            if default is None:
                raise ValueError(f"{name}: {sym} ({en}, {unit}) is required")
            v[sym] = default
            sources.setdefault(sym, src)
        inputs.append({"sym": sym, "label": (he, en)[k], "unit": unit, "value": v[sym], "given": sym in given,
                       "source": sources.get(sym) or (("נתון" if lang == "he" else "given") if sym in given else src)})
    steps = []
    for sym, he, en, unit, expr, formula, src in spec["steps"]:
        val = evaluate(expr, {s: x for s, x in v.items() if not isinstance(x, str)})
        steps.append({"sym": sym, "label": (he, en)[k], "unit": unit, "value": val, "formula": formula,
                      "expr": expr, "with_numbers": with_numbers(expr, v), "source": src})
        v[sym] = val
    checks = [{"ok": bool(evaluate(e, {s: x for s, x in v.items() if not isinstance(x, str)})), "text": (he, en)[k],
               "expr": e} for e, he, en in spec.get("checks", [])]
    res = {"calc": name, "title": spec["title"][k], "inputs": inputs, "steps": steps, "checks": checks}
    res["lines"] = lines(res, lang)
    return res


def lines(res, lang="he"):
    """Plain lines for the tab / a terminal: every step with its formula, the numbers and the source."""
    he = lang == "he"
    out = [f"**{res['title']}**"]
    u = (lambda x: "" if x["unit"] == "-" else " " + x["unit"])
    out.append(("נתונים: " if he else "Inputs: ") + ", ".join(f"{i['sym']} = {_fmt(i['value'])}{u(i)}"
                                                              for i in res["inputs"]))
    for s in res["steps"]:
        out.append(f"- {s['label']}: {s['formula']} = {s['with_numbers']} = **{_fmt(s['value'])}{u(s)}**")
        if s["source"]:
            out.append(("  מקור: " if he else "  Source: ") + s["source"])
    for c in res["checks"]:
        out.append(f"[{('תקין' if c['ok'] else 'נכשל') if he else ('Pass' if c['ok'] else 'Fail')}] {c['text']}")
    looked = [i for i in res["inputs"] if not i.get("given") and i["source"]]
    if looked:
        out.append(("ערכי ברירת מחדל ומקורם: " if he else "Defaults and their source: ")
                   + "; ".join(f"{i['sym']} = {_fmt(i['value'])} ({i['source']})" for i in looked))
    return out


def sheets(results, lang="he"):
    """One sheet per calculation: inputs as numbers, results as live Excel formulas over the input cells."""
    import xlsxw
    he = lang == "he"
    head = (["גודל", "סימול", "ערך", "יחידה", "נוסחה", "מקור"] if he
            else ["Quantity", "Symbol", "Value", "Unit", "Formula", "Source"])
    out = []
    for res in results:
        rows = [head]
        cells = {}
        for i in res["inputs"]:
            cells[i["sym"]] = f"C{len(rows) + 1}"
            rows.append([i["label"], i["sym"], i["value"], i["unit"], "", i["source"]])
        rows.append([("תוצאות" if he else "Results"), "", None, "", "", ""])
        for s in res["steps"]:
            cells[s["sym"]] = f"C{len(rows) + 1}"
            rows.append([s["label"], s["sym"], xlsxw.Formula(to_excel(s["expr"], cells), s["value"]), s["unit"],
                         s["formula"], s["source"]])
        for c in res["checks"]:
            rows.append([c["text"], "", xlsxw.Formula(to_excel(c["expr"], cells), c["ok"]), "", c["expr"], ""])
        out.append(xlsxw.Sheet(res["calc"], rows, rtl=he, widths=[26, 9, 14, 10, 30, 60], wrap_cols=(5,)))
    return out


def write_xlsx(path, results, lang="he"):
    import xlsxw
    path = xlsxw.free_path(os.path.abspath(path))
    return xlsxw.write(path, sheets(results, lang), title="SolSmith calculations")


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    if args[0] == "list":
        for n, s in CALCS.items():
            req = [i[0] for i in s["inputs"] if i[4] is None and i[0] not in s.get("auto", ())]
            print(f"{n:9} {s['title'][1]}  (inputs: {', '.join(i[0] for i in s['inputs'])}; required: {', '.join(req)})")
        return 0
    opt = {}
    for k in ("--xlsx", "--lang"):
        if k in args:
            i = args.index(k)
            opt[k] = args[i + 1]
            del args[i:i + 2]
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    name, given = args[0], dict(a.split("=", 1) for a in args[1:] if "=" in a)
    lang = opt.get("--lang", "he")
    try:
        res = compute(name, given, lang)
    except (KeyError, ValueError) as e:
        print(f"calc: {e}")
        return 2
    if opt.get("--xlsx"):
        res["xlsx"] = write_xlsx(opt["--xlsx"], [res], lang)
    print(json.dumps(res, ensure_ascii=False, indent=1) if as_json else "\n".join(res["lines"])
          + (f"\nExcel: {res['xlsx']}" if res.get("xlsx") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
