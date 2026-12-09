"""Bill of materials (BOM) of an assembly straight to Excel, with the custom properties. Read-only on the model.

    python bom.py [ASSEMBLY.sldasm] [--out FILE.xlsx] [--props Vendor,Finish] [--lang he|en]
                                     no path = the active document; --out default: next to the assembly

One .xlsx file (no Excel or openpyxl needed to write it), three sheets:
  BOM          the indented tree: item (1, 1.2, 1.2.3), level, part number, description, quantity per parent,
               material, unit mass, total mass (an Excel formula), configuration, file, + the --props columns
  Parts list   every part once, quantities multiplied through the sub-assemblies (what to buy / make)
  Details      source, configuration, date, totals, and what could not be read (lightweight components)
Part number: the first custom property found of PartNo / Part Number / PartNumber / מספר חלק / מק"ט / Number
(configuration-specific first, then the file's), else the file name. Description: Description / תיאור.
Rows skipped as SolidWorks' own BOM does: suppressed, excluded from BOM, envelopes.
Check before returning: the parts list's total equals the part instances SolidWorks counts in the assembly."""
import collections
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import xlsxw  # noqa: E402

PN_PROPS = ("PartNo", "Part Number", "PartNumber", "Part No", "מספר חלק", 'מק"ט', "מקט", "Number")
DESC_PROPS = ("Description", "תיאור")
MAT_PROPS = ("Material", "חומר")

H = {
    "he": dict(bom="עץ מוצר", parts="רשימת חלקים", details="פרטים", item="פריט", level="רמה", pn="מספר חלק",
               desc="תיאור", qty="כמות", total_qty="כמות כוללת", mat="חומר", mass='משקל יחידה [ק"ג]',
               tmass='משקל כולל [ק"ג]', cfg="תצורה", file="קובץ", kind="סוג", part="חלק", asm="תת-הרכבה",
               src="מקור", date="תאריך", rows="שורות בעץ", nparts="חלקים שונים", ninst="סה\"כ מופעי חלקים",
               total='משקל כולל [ק"ג]', notes="הערות", key="נושא", val="ערך", check="בדיקה",
               check_ok="סה\"כ חלקים ברשימה = מופעי החלקים בהרכבה", lw="רכיב קל (lightweight): מאפיינים לא נקראו",
               nomass="בלי חומר: המשקל לפי צפיפות ברירת מחדל", virt="רכיב וירטואלי (שמור בתוך ההרכבה)",
               cfgmass="המשקל לפי התצורה הפעילה של הקובץ ולא לפי התצורה שבהרכבה"),
    "en": dict(bom="BOM", parts="Parts list", details="Details", item="Item", level="Level", pn="Part number",
               desc="Description", qty="Qty", total_qty="Total qty", mat="Material", mass="Unit mass [kg]",
               tmass="Total mass [kg]", cfg="Configuration", file="File", kind="Kind", part="part",
               asm="sub-assembly", src="Source", date="Date", rows="Rows in the tree", nparts="Distinct parts",
               ninst="Part instances", total="Total mass [kg]", notes="Notes", key="Item", val="Value",
               check="Check", check_ok="parts list total = part instances in the assembly",
               lw="lightweight component: properties not read", nomass="no material: mass from the default density",
               virt="virtual component (saved inside the assembly)", cfgmass="mass of the file's active configuration, not the one in the assembly"),
}


# ---------------------------------------------------------------- pure part (tested without SolidWorks)
def first_prop(props, names):
    low = {k.lower(): v for k, v in (props or {}).items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return v
    return ""


def collapse(children):
    """Sibling instances of the same file + configuration -> one row with a quantity, in first-seen order."""
    groups = collections.OrderedDict()
    for ch in children:
        key = (ch["path"].lower(), ch.get("config") or "")
        if key in groups:
            groups[key]["qty"] += 1
        else:
            groups[key] = {"node": ch, "qty": 1}
    return list(groups.values())


def indented(tree):
    """[(item '1.2', level, node, qty per parent)] depth first."""
    out = []

    def go(children, prefix, level):
        for i, g in enumerate(collapse(children), 1):
            item = f"{prefix}{i}"
            out.append((item, level, g["node"], g["qty"]))
            if g["node"].get("children"):
                go(g["node"]["children"], item + ".", level + 1)
    go(tree.get("children") or [], "", 1)
    return out


def flat_parts(tree):
    """Every part once with its total quantity (multiplied through the sub-assemblies), first-seen order."""
    tot = collections.OrderedDict()

    def go(children, mult):
        for g in collapse(children):
            n, q = g["node"], g["qty"] * mult
            if n.get("kind") == "assembly" and n.get("children") is not None:
                go(n["children"], q)
            if n.get("kind") != "assembly":
                key = (n["path"].lower(), n.get("config") or "")
                if key in tot:
                    tot[key]["qty"] += q
                else:
                    tot[key] = {"node": n, "qty": q}
    go(tree.get("children") or [], 1)
    return list(tot.values())


def part_number(n):
    return first_prop(n.get("props"), PN_PROPS) or n.get("name") or os.path.splitext(os.path.basename(n["path"]))[0]


def material(n):
    return n.get("material") or first_prop(n.get("props"), MAT_PROPS)


def build_sheets(tree, extra=(), lang="he", meta=None):
    """-> (sheets, summary). `tree`: {name, path, config, children: [node]}, node: {name, path, config, kind,
    props{}, material, mass_kg, children, notes[]}."""
    h = H["he" if lang == "he" else "en"]
    rtl = lang == "he"
    extra = [p for p in extra if p]
    head = [h["item"], h["level"], h["pn"], h["desc"], h["qty"], h["mat"], h["mass"], h["tmass"], h["cfg"],
            h["kind"], h["file"]] + list(extra)
    rows = [head]
    notes = []
    for item, level, n, q in indented(tree):
        r = len(rows)
        mass = n.get("mass_kg")
        rows.append([item, level, part_number(n), first_prop(n.get("props"), DESC_PROPS), q, material(n),
                     mass, xlsxw.Formula(f"E{r + 1}*G{r + 1}", round(q * mass, 6)) if mass is not None else None,
                     n.get("config") or "", h["asm"] if n.get("kind") == "assembly" else h["part"],
                     os.path.basename(n["path"])] + [first_prop(n.get("props"), (p,)) for p in extra])
        for note in n.get("notes") or ():
            notes.append(f"{item} {part_number(n)} ({os.path.basename(n['path'])}): {h.get(note, note)}")
    parts_head = ["#", h["pn"], h["desc"], h["total_qty"], h["mat"], h["mass"], h["tmass"], h["cfg"], h["file"]] \
        + list(extra)
    prow = [parts_head]
    total_mass, mass_known = 0.0, True
    flat = flat_parts(tree)
    for i, g in enumerate(flat, 1):
        n, q = g["node"], g["qty"]
        r = len(prow)
        mass = n.get("mass_kg")
        if mass is None:
            mass_known = False
        else:
            total_mass += q * mass
        prow.append([i, part_number(n), first_prop(n.get("props"), DESC_PROPS), q, material(n), mass,
                     xlsxw.Formula(f"D{r + 1}*F{r + 1}", round(q * mass, 6)) if mass is not None else None,
                     n.get("config") or "", n["path"]] + [first_prop(n.get("props"), (p,)) for p in extra])
    if len(prow) > 1:
        prow.append(["", "", "", xlsxw.Formula(f"SUM(D2:D{len(prow)})", sum(g["qty"] for g in flat)), "", "",
                     xlsxw.Formula(f"SUM(G2:G{len(prow)})", round(total_mass, 6)), "", ""])
    instances = sum(g["qty"] for g in flat)
    summary = {"rows": len(rows) - 1, "distinct_parts": len(flat), "part_instances": instances,
               "total_mass_kg": round(total_mass, 4) if mass_known else None, "notes": notes}
    meta = meta or {}
    det = [[h["key"], h["val"]], [h["src"], tree.get("path", "")], [h["cfg"], tree.get("config") or ""],
           [h["date"], meta.get("date") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M")],
           [h["rows"], summary["rows"]], [h["nparts"], summary["distinct_parts"]], [h["ninst"], instances],
           [h["total"], summary["total_mass_kg"] if mass_known else "?"]]
    if meta.get("expected_instances") is not None:
        det.append([h["check"], f"{h['check_ok']}: {instances} = {meta['expected_instances']}"
                    if instances == meta["expected_instances"]
                    else f"{instances} != {meta['expected_instances']}"])
    det += [[h["notes"], x] for x in notes]
    sheets = [xlsxw.Sheet(h["bom"], rows, rtl=rtl), xlsxw.Sheet(h["parts"], prow, rtl=rtl),
              xlsxw.Sheet(h["details"], det, rtl=rtl, widths=[24, 80], wrap_cols=(1,))]
    return sheets, summary


def default_out(asm_path):
    base = os.path.splitext(asm_path)[0]
    return base + "_BOM.xlsx"


# ---------------------------------------------------------------- SolidWorks part (live)
def _props(T, doc, config):
    """{name: resolved value}: the file's custom properties, overridden by the configuration's."""
    out = {}
    for cfg in ("", config or None):
        if cfg is None:
            continue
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


def _material_mass(T, doc, config):
    mat = mass = None
    notes = []
    try:
        r = T(doc, "IPartDoc").GetMaterialPropertyName2(config or "", "")
        mat = (r[0] if isinstance(r, tuple) else r) or None
    except Exception:
        pass
    try:
        active = T(doc.GetActiveConfiguration(), "IConfiguration").Name
        mp = doc.Extension.CreateMassProperty()
        if mp is not None:
            mass = round(mp.Mass, 6)
            if config and active != config:
                notes.append("cfgmass")
    except Exception:
        pass
    if mass is not None and not mat:
        notes.append("nomass")
    return mat, mass, notes


def _counted(T, comp):
    """Counted as SolidWorks' BOM counts it: neither it nor a parent suppressed, excluded or an envelope."""
    c = comp
    while c is not None:
        c = T(c, "IComponent2")
        if c.IsSuppressed() or c.ExcludeFromBOM or c.IsEnvelope():
            return False
        c = c.GetParent()
    return True


def read_tree(sw, doc):
    """The assembly as a tree of component nodes (instances, not yet collapsed). Reads, never changes."""
    from sw_common import T
    cache = {}

    def node(comp):
        comp = T(comp, "IComponent2")
        path = comp.GetPathName()
        cfg = comp.ReferencedConfiguration or ""
        kind = "assembly" if path.lower().endswith(".sldasm") else "part"
        key = (path.lower(), cfg)
        if key not in cache:
            md = comp.GetModelDoc2() or sw.GetOpenDocumentByName(path)
            n = {"name": os.path.splitext(os.path.basename(path))[0], "path": path, "config": cfg, "kind": kind,
                 "props": {}, "material": None, "mass_kg": None, "notes": []}
            if md is None:
                n["notes"].append("lw")
            else:
                md = T(md, "IModelDoc2")
                n["props"] = _props(T, md, cfg)
                if kind == "part":
                    n["material"], n["mass_kg"], more = _material_mass(T, md, cfg)
                    n["notes"] += more
            try:
                if comp.IsVirtual:
                    n["notes"].append("virt")
            except Exception:
                pass
            cache[key] = n
        n = dict(cache[key])
        if kind == "assembly":
            n["children"] = [node(ch) for ch in (comp.GetChildren() or ()) if _keep(ch)]
        return n

    def _keep(ch):
        ch = T(ch, "IComponent2")
        return not (ch.IsSuppressed() or ch.ExcludeFromBOM or ch.IsEnvelope())

    root = T(T(doc.GetActiveConfiguration(), "IConfiguration").GetRootComponent3(True), "IComponent2")
    top = {"name": doc.GetTitle(), "path": doc.GetPathName(),
           "config": T(doc.GetActiveConfiguration(), "IConfiguration").Name,
           "children": [node(ch) for ch in (root.GetChildren() or ()) if _keep(ch)]}
    expected = sum(1 for c in (T(doc, "IAssemblyDoc").GetComponents(False) or ())
                   if T(c, "IComponent2").GetPathName().lower().endswith(".sldprt") and _counted(T, c))
    return top, expected


def export(sw, doc, out=None, extra=(), lang="he"):
    """Write the BOM workbook of an assembly document. -> result dict (file, rows, parts, check)."""
    from sw_common import T
    doc = T(doc, "IModelDoc2")
    if doc.GetType() != 2:
        raise RuntimeError(f"bom: {doc.GetTitle()} is not an assembly")
    if not doc.GetPathName():
        raise RuntimeError("bom: save the assembly first (the BOM lists files)")
    tree, expected = read_tree(sw, doc)
    sheets, summary = build_sheets(tree, extra, lang, {"expected_instances": expected})
    path = xlsxw.free_path(os.path.abspath(out or default_out(doc.GetPathName())))
    xlsxw.write(path, sheets, title=f"BOM {doc.GetTitle()}")
    ok = summary["part_instances"] == expected
    return {"doc": doc.GetTitle(), "file": path, "config": tree["config"], **summary,
            "expected_instances": expected, "check_ok": ok,
            "line": (f"BOM {summary['rows']} rows, {summary['distinct_parts']} distinct parts, "
                     f"{summary['part_instances']} instances (assembly counts {expected}: "
                     f"{'OK' if ok else 'MISMATCH'})")}


def main():
    args = sys.argv[1:]
    opt = {}
    for k in ("--out", "--props", "--lang"):
        if k in args:
            i = args.index(k)
            opt[k] = args[i + 1]
            del args[i:i + 2]
    from sw_common import connect, T
    sw = connect()
    if args:
        doc = sw.GetOpenDocumentByName(os.path.abspath(args[0]))
        if doc is None:
            r = sw.OpenDoc6(os.path.abspath(args[0]), 2, 1 | 2, "", 0, 0)       # silent, read-only
            doc = r[0] if isinstance(r, tuple) else r
    else:
        doc = sw.ActiveDoc
    if doc is None:
        print("no assembly (open one or give its path)")
        return 2
    res = export(sw, T(doc, "IModelDoc2"), opt.get("--out"), (opt.get("--props") or "").split(","),
                 opt.get("--lang", "he"))
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["check_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
