"""Structured tools: one worker command per common operation (ROADMAP "Structured tools"), so a small change is one
call with a fixed answer instead of a script Claude writes, runs and fixes. Each function takes the Worker (for its
SolidWorks connection and shared helpers) and the command's arguments, already checked against
contracts/worker_commands.json. Every answer has fixed fields; the changing ones also carry `rebuild_errors` and
`saved` (always False: nothing here saves the model - `save` does, when the user wants it).

    read-only     components, mass, measure, verify, drawing_check, export (writes a new file, not the model)
    assemblies    insert_component, mate, replace_component, component_state
    parts / any   feature_state, property, material, rebuild
    drawings      make_drawing (new drawing + PDF), drawing_check, export
"""
import contextlib
import fnmatch
import os
import time

from sw_common import T, swconst

C = swconst.constants
MM = 1000.0
KINDS = {1: "part", 2: "assembly", 3: "drawing"}
FORMATS = {"step": ".step", "stp": ".step", "x_t": ".x_t", "parasolid": ".x_t", "igs": ".igs", "iges": ".igs",
           "stl": ".stl", "pdf": ".pdf", "dxf": ".dxf", "dwg": ".dwg", "png": ".png", "3mf": ".3mf"}
DRAWING_ONLY = {".pdf", ".dxf", ".dwg"}
MATE_KINDS = {"coincident": 0, "concentric": 1, "perpendicular": 2, "parallel": 3, "tangent": 4, "distance": 5,
              "angle": 6}
ALIGN = {"aligned": 0, "anti": 1, "closest": 2}


def k(name, default):
    return getattr(C, name, default)


@contextlib.contextmanager
def shown(w, doc):
    """Some SolidWorks calls do nothing on a hidden document (--doc opens it hidden) or on an inactive one:
    AddComponent5 returns None, a drawing's PDF export fails (live 2026-12-08, SolidWorks 2025). Show and activate it
    for the call; the user's active document comes back and a hidden one is hidden again (sw_common)."""
    import sw_common as c
    user = c.active_title(w.sw)
    hidden = not doc.Visible
    if hidden:
        doc.Visible = True
    if user != doc.GetTitle():
        w.sw.ActivateDoc3(doc.GetTitle(), False, 0, 0)
    try:
        yield doc
    finally:
        if hidden:
            c.hide_for_background(w.sw, doc, user)
        elif user and user != doc.GetTitle():
            w.sw.ActivateDoc3(user, False, 0, 0)


def feature_by_name(doc, name):
    """FeatureByName lives on IPartDoc / IAssemblyDoc / IDrawingDoc, not on IModelDoc2."""
    iface = {1: "IPartDoc", 2: "IAssemblyDoc", 3: "IDrawingDoc"}[doc.GetType()]
    f = T(doc, iface).FeatureByName(name)
    return T(f, "IFeature") if f is not None else None


def parse(cmd_args, flags=(), options=()):
    """-> (positional list, {option: value}, {flag}) of arguments the contract already accepted."""
    pos, opt, fl = [], {}, set()
    a, i = list(cmd_args or []), 0
    while i < len(a):
        if a[i] in flags:
            fl.add(a[i])
            i += 1
        elif a[i] in options:
            opt[a[i]] = a[i + 1]
            i += 2
        else:
            pos.append(a[i])
            i += 1
    return pos, opt, fl


def need(doc, kind, cmd):
    t = doc.GetType()
    want = {"part": (1,), "assembly": (2,), "drawing": (3,), "model": (1, 2)}[kind]
    if t not in want:
        raise RuntimeError(f"{cmd}: {doc.GetTitle()} is a {KINDS.get(t, t)}, not a {' or '.join(KINDS[x] for x in want)}")


def comps_of(doc, top_only=True):
    return [T(x, "IComponent2") for x in (T(doc, "IAssemblyDoc").GetComponents(top_only) or ())]


def match_comps(doc, pattern):
    """Components whose name (PART-1, SUB-1/PART-2) or file name matches the pattern (* and ? allowed)."""
    out = []
    for x in comps_of(doc, top_only=False):
        name = x.Name2
        fname = os.path.splitext(os.path.basename(x.GetPathName() or ""))[0]
        if fnmatch.fnmatch(name.lower(), pattern.lower()) or fnmatch.fnmatch(fname.lower(), pattern.lower()) \
                or fnmatch.fnmatch(name.split("/")[-1].lower(), pattern.lower()):
            out.append(x)
    if not out:
        names = sorted({x.Name2 for x in comps_of(doc)})[:25]
        raise KeyError(f"no component matches {pattern!r}; top-level components: {names}")
    return out


def mass_props(doc):
    mp = doc.Extension.CreateMassProperty()
    if mp is None:
        return None
    com = mp.CenterOfMass
    return {"mass_kg": round(mp.Mass, 6), "volume_mm3": round(mp.Volume * 1e9, 3),
            "area_mm2": round(mp.SurfaceArea * 1e6, 3), "density_kg_m3": round(mp.Density, 3),
            "center_of_mass_mm": [round(v * MM, 3) for v in com] if com else None}


def material_of(doc):
    if doc.GetType() != 1:
        return None
    r = T(doc, "IPartDoc").GetMaterialPropertyName2("", "")
    name = r[0] if isinstance(r, tuple) else r
    return name or None


# ================================================================ read-only
def components(w, args):
    """Top-level components grouped by file and configuration (= BOM counts) and how each is held."""
    doc, rest = w.target(args)
    need(doc, "assembly", "components")
    _pos, _opt, fl = parse(rest, flags=("--full",))
    groups = {}
    tot = {"components": 0, "suppressed": 0, "fixed": 0, "floating": 0, "mated": 0, "patterned": 0, "hidden": 0}
    for x in comps_of(doc):
        tot["components"] += 1
        key = (os.path.basename(x.GetPathName() or x.Name2), x.ReferencedConfiguration)
        g = groups.setdefault(key, {"file": key[0], "config": key[1], "count": 0, "names": [], "suppressed": 0,
                                    "fixed": 0, "floating": 0})
        g["count"] += 1
        g["names"].append(x.Name2)
        if x.GetSuppression2() == 0:
            g["suppressed"] += 1
            tot["suppressed"] += 1
            continue
        if not x.Visible:
            tot["hidden"] += 1
        if x.IsPatternInstance():
            tot["patterned"] += 1
        elif x.IsFixed():
            g["fixed"] += 1
            tot["fixed"] += 1
        elif not x.GetMates():
            g["floating"] += 1
            tot["floating"] += 1
        else:
            tot["mated"] += 1
    rows = sorted(groups.values(), key=lambda g: (-g["count"], g["file"]))
    if "--full" not in fl:
        for g in rows:
            if len(g["names"]) > 5:
                g["names"] = g["names"][:5] + [f"+{len(g['names']) - 5} more"]
        if len(rows) > 40:
            rows = rows[:40] + [{"more_files": len(rows) - 40}]
    return {"doc": doc.GetTitle(), "files": len(groups), "totals": tot, "rows": rows}


def mass(w, args):
    """Mass, volume, area, centre of gravity of a part or assembly; parts without a SolidWorks material are named
    (their mass is SolidWorks' default density, not the real one)."""
    doc, _ = w.target(args)
    need(doc, "model", "mass")
    r = {"doc": doc.GetTitle(), **(mass_props(doc) or {})}
    if doc.GetType() == 1:
        r["material"] = material_of(doc)
        if not r["material"]:
            r["warning"] = "no SolidWorks material: the mass uses the default density (1000 kg/m3), not the real one"
    else:
        no_mat = set()
        for x in comps_of(doc, top_only=False):
            if x.GetSuppression2() == 0 or not (x.GetPathName() or "").lower().endswith(".sldprt"):
                continue
            m = x.GetModelDoc2()
            if m is not None and not material_of(T(m, "IModelDoc2")):
                no_mat.add(os.path.basename(x.GetPathName()))
        r["parts_without_material"] = sorted(no_mat)[:30]
        if no_mat:
            r["warning"] = f"{len(no_mat)} part file(s) have no SolidWorks material: the total mass is not real"
    return r


def _select_entity(w, doc, name, append, mark=0):
    """Select by name: a component (PART-1, SUB-1/PART-2), or a plane / axis / point / feature (PL_X@PART-1 in an
    assembly: the assembly's own name is added). -> what it was."""
    if doc.GetType() == 2:
        if "@" not in name:
            try:
                comp = match_comps(doc, name)
            except KeyError:
                comp = []
            if len(comp) == 1:
                if not comp[0].Select4(append, None, False):
                    raise RuntimeError(f"cannot select component {name}")
                return "component"
        elif name.count("@") == 1:
            name = f"{name}@{os.path.splitext(doc.GetTitle())[0]}"
    for typ in ("PLANE", "AXIS", "DATUMPOINT", "BODYFEATURE", "COMPONENT", "SKETCH", "EDGE", "FACE"):
        if doc.Extension.SelectByID2(name, typ, 0, 0, 0, append, mark, None, 0):
            return typ.lower()
    raise KeyError(f"nothing named {name!r} (component, plane, axis, point or feature) in {doc.GetTitle()}")


def measure(w, args):
    """Minimum distance (and angle, when both are planar / linear) between two named entities: components,
    planes, axes, points. 0 mm between two components = they touch or overlap (asm_check --interference)."""
    doc, rest = w.target(args)
    need(doc, "model", "measure")
    _pos, opt, _fl = parse(rest, options=("--a", "--b"))
    doc.ClearSelection2(True)
    try:
        ka = _select_entity(w, doc, opt["--a"], False)
        kb = _select_entity(w, doc, opt["--b"], True)
        m = doc.Extension.CreateMeasure()
        if m is None or not m.Calculate(None):
            raise RuntimeError(f"SolidWorks could not measure {opt['--a']} to {opt['--b']}")
        r = {"a": opt["--a"], "a_is": ka, "b": opt["--b"], "b_is": kb}
        d = m.Distance
        if d is not None and d >= 0:
            r["distance_mm"] = round(d * MM, 4)
        for key, attr in (("normal_distance_mm", "NormalDistance"), ("center_distance_mm", "CenterDistance")):
            try:
                v = getattr(m, attr)
                if v is not None and v >= 0:
                    r[key] = round(v * MM, 4)
            except Exception:
                pass
        try:
            a = m.Angle
            if a is not None and a >= 0:
                r["angle_deg"] = round(a * 180 / 3.141592653589793, 4)
        except Exception:
            pass
        if "distance_mm" not in r and "angle_deg" not in r:
            raise RuntimeError(f"no distance between {opt['--a']} and {opt['--b']} (SolidWorks gave {d})")
        if ka == "component" and kb == "component" and r.get("distance_mm") == 0:
            r["note"] = "0 mm: the components touch or overlap (asm_check --interference tells which)"
        return r
    finally:
        doc.ClearSelection2(True)


def verify(w, args):
    """Rebuild errors, bodies, size, volume, mass, material and sketches that are not fully defined; optional
    expected values (KEY=VALUE: mass_kg, volume_mm3, x, y, z bounding box mm, bodies) checked within --tol %."""
    doc, rest = w.target(args)
    need(doc, "model", "verify")
    pos, opt, _fl = parse(rest, options=("--tol",))
    tol = float(opt.get("--tol", 1.0)) / 100.0
    t0 = time.time()
    doc.ForceRebuild3(False)
    r = {"doc": doc.GetTitle(), "rebuild_s": round(time.time() - t0, 2), "rebuild_errors": w.errors(doc)}
    got = {}
    if doc.GetType() == 1:
        sz = w.size(doc) or {}
        got["bodies"] = sz.get("bodies", 0)
        if sz.get("bbox_mm"):
            got["x"], got["y"], got["z"] = sz["bbox_mm"]
        r["bbox_mm"] = sz.get("bbox_mm")
        r["bodies"] = got["bodies"]
        r["material"] = material_of(doc)
    mp = mass_props(doc) or {}
    got["mass_kg"], got["volume_mm3"] = mp.get("mass_kg"), mp.get("volume_mm3")
    r.update(mass_kg=mp.get("mass_kg"), volume_mm3=mp.get("volume_mm3"))
    loose = []
    f = doc.FirstFeature()
    while f is not None:
        f = T(f, "IFeature")
        if f.GetTypeName2() in ("ProfileFeature", "3DProfileFeature") and not f.IsSuppressed():
            try:
                st = T(f.GetSpecificFeature2(), "ISketch").GetConstrainedStatus()
                if st != 3:                      # swConstrainedStatus_FullyDefined
                    loose.append(f.Name)
            except Exception:
                pass
        f = f.GetNextFeature()
    r["sketches_not_fully_defined"] = loose
    checks = [{"check": "no rebuild errors", "ok": not r["rebuild_errors"]}]
    if doc.GetType() == 1:
        checks.append({"check": "material set", "ok": bool(r["material"])})
    for a in pos:
        key, _, val = a.partition("=")
        key, want = key.strip().lower(), float(val)
        have = got.get(key)
        if have is None:
            checks.append({"check": f"{key} = {want:g}", "ok": False, "got": "not measured", "keys": sorted(got)})
            continue
        ok = abs(have - want) <= max(tol * abs(want), 1e-6) if key != "bodies" else int(have) == int(want)
        checks.append({"check": f"{key} = {want:g}", "ok": ok, "got": have})
    r["checks"] = checks
    r["ok"] = all(c["ok"] for c in checks)
    return r


def _views_by_sheet(drw):
    """[(sheet name, sheet view, [views])] of every sheet (GetViews: per sheet the sheet itself, then its views)."""
    names = list(drw.GetSheetNames() or ())
    out = []
    for i, block in enumerate(drw.GetViews() or ()):
        block = [T(v, "IView") for v in (block or ())]
        if block:
            out.append((names[i] if i < len(names) else block[0].GetName2(), block[0], block[1:]))
    return out


def drawing_check(w, args):
    """An existing drawing, every sheet: views, dimensions per view, dangling and off-sheet dimensions, views
    without a model, and the BOM quantities against the assembly it shows."""
    import drawings
    doc, _ = w.target(args)
    need(doc, "drawing", "drawing_check")
    drw = T(doc, "IDrawingDoc")
    r = {"doc": doc.GetTitle(), "sheets": [], "problems": []}
    total_dims = 0
    for sname, _sv, views in _views_by_sheet(drw):
        sheet = T(drw.Sheet(sname), "ISheet")
        p = sheet.GetProperties2() if sheet is not None else None
        wd, ht = (p[5], p[6]) if p and len(p) > 6 else (None, None)
        srow = {"sheet": sname, "size_mm": [round(wd * MM), round(ht * MM)] if wd else None, "views": []}
        for v in views:
            name = v.GetName2()
            dims = drawings.dims_of(v)
            total_dims += len(dims)
            vrow = {"view": name, "dims": len(dims)}
            ref = v.ReferencedDocument
            vrow["model"] = T(ref, "IModelDoc2").GetTitle() if ref is not None else None
            if ref is None and v.Type not in (k("swDrawingDetailView", 3),):
                r["problems"].append(f"{sname}/{name}: no model (broken reference?)")
            dang = [n for _, d, _, n in dims if d]
            off = [n for _, _, (x, y), n in dims if wd and not (0 <= x <= wd and 0 <= y <= ht)]
            if dang:
                vrow["dangling"] = dang[:10]
                r["problems"].append(f"{sname}/{name}: {len(dang)} dangling dimension(s)")
            if off:
                vrow["off_sheet"] = off[:10]
                r["problems"].append(f"{sname}/{name}: {len(off)} dimension(s) off the sheet")
            srow["views"].append(vrow)
        asm_ref = next((T(v.ReferencedDocument, "IModelDoc2") for v in views if v.ReferencedDocument is not None
                        and T(v.ReferencedDocument, "IModelDoc2").GetType() == 2), None)
        for v in [_sv] + views:            # a BOM table hangs on the sheet as often as on a view
            for t in (v.GetTableAnnotations() or ()):
                t = T(t, "ITableAnnotation")
                if t.Type != k("swTableAnnotation_BillOfMaterials", 2):
                    continue
                model = asm_ref
                ref = v.ReferencedDocument
                if ref is not None and T(ref, "IModelDoc2").GetType() == 2:
                    model = T(ref, "IModelDoc2")
                brow = {"on": v.GetName2()}
                srow.setdefault("boms", []).append(brow)
                if model is None:
                    brow["matches_assembly"] = None
                    continue
                rows = drawings.read_table(t)
                head = [str(x).upper() for x in rows[0]] if rows else []
                cp = next((i for i, x in enumerate(head) if "PART" in x), 1)
                cq = next((i for i, x in enumerate(head) if "QTY" in x or "QUANT" in x), len(head) - 1)
                got = {}
                for row in rows[1:]:
                    try:
                        got[str(row[cp]).strip()] = int(float(str(row[cq]).strip()))
                    except (ValueError, IndexError):
                        pass
                want = drawings.expected_bom(model)
                brow.update(rows=len(rows) - 1, assembly=model.GetTitle(), matches_assembly=got == want)
                if got != want:
                    brow["differs"] = dict(list({n: [got.get(n), want.get(n)] for n in set(got) | set(want)
                                                 if got.get(n) != want.get(n)}.items())[:15])
                    r["problems"].append(f"{sname}: BOM quantities differ from {model.GetTitle()}")
        r["sheets"].append(srow)
    r["dims"] = total_dims
    r["ok"] = not r["problems"]
    return r


def export(w, args):
    """STEP / Parasolid / IGES / STL / 3MF / PNG of a part or assembly, PDF / DXF / DWG of a drawing (PDF: every
    sheet). Writes a copy; the open document keeps its name. An existing file is replaced only with --overwrite."""
    doc, rest = w.target(args)
    pos, opt, fl = parse(rest, flags=("--overwrite",), options=("--out",))
    fmt = pos[0].lower().lstrip(".")
    ext = FORMATS.get(fmt)
    if ext is None:
        raise ValueError(f"export: unknown format {fmt!r}; formats: {sorted(set(FORMATS))}")
    if (ext in DRAWING_ONLY) != (doc.GetType() == 3) and ext not in (".png",):
        raise RuntimeError(f"export {fmt}: {'only a drawing' if ext in DRAWING_ONLY else 'not a drawing'} exports "
                           f"as {fmt}; {doc.GetTitle()} is a {KINDS.get(doc.GetType())}")
    src = doc.GetPathName()
    out = opt.get("--out")
    if not out:
        if not src:
            raise RuntimeError("export: the document was never saved; pass --out PATH")
        out = os.path.splitext(src)[0] + ext
    out = os.path.abspath(out)
    if not out.lower().endswith(ext):
        out += ext
    if os.path.exists(out):
        if "--overwrite" not in fl:
            raise FileExistsError(f"export: {out} exists; pass --overwrite to replace it")
        os.remove(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    data = None
    if ext == ".pdf":
        data = w.sw.GetExportFileData(k("swExportPdfData", 1))
        if data is not None:
            data.SetSheets(k("swExportData_ExportAllSheets", 1), None)
    with shown(w, doc) if doc.GetType() == 3 else contextlib.nullcontext():
        r = doc.Extension.SaveAs(out, 0, k("swSaveAsOptions_Silent", 1) | k("swSaveAsOptions_Copy", 2), data, 0, 0)
    ok = r[0] if isinstance(r, tuple) else r
    if not os.path.exists(out) or os.path.getsize(out) == 0:
        raise RuntimeError(f"export {fmt} failed: {r}")
    return {"doc": doc.GetTitle(), "file": out, "kb": round(os.path.getsize(out) / 1024, 1), "result": bool(ok)}


# ================================================================ changes
def rebuild(w, args):
    """Force a full rebuild (Ctrl+Q) and report the time and the rebuild errors."""
    doc, _ = w.target(args)
    t0 = time.time()
    doc.ForceRebuild3(False)
    return {"doc": doc.GetTitle(), "seconds": round(time.time() - t0, 2), "rebuild_errors": w.errors(doc),
            "saved": False}


def component_state(w, args):
    """suppress / resolve / hide / show / fix / float components by name or file name (* ? allowed)."""
    doc, rest = w.target(args)
    need(doc, "assembly", "component_state")
    _pos, opt, _fl = parse(rest, options=("--set", "--name"))
    action, comps = opt["--set"], match_comps(doc, opt["--name"])
    asm = T(doc, "IAssemblyDoc")
    changed, failed = [], []
    if action in ("fix", "float"):
        doc.ClearSelection2(True)
        for x in comps:
            x.Select4(True, None, False)
        (asm.FixComponent if action == "fix" else asm.UnfixComponent)()
        doc.ClearSelection2(True)
        for x in comps:
            (changed if bool(x.IsFixed()) == (action == "fix") else failed).append(x.Name2)
    else:
        for x in comps:
            if action in ("suppress", "resolve"):
                state = 0 if action == "suppress" else 2           # swComponentSuppressed / FullyResolved
                x.SetSuppression2(state)
                ok = (x.GetSuppression2() == 0) == (action == "suppress")
            else:
                x.Visible = 0 if action == "hide" else 1          # swComponentHidden / Visible
                ok = bool(x.Visible) == (action == "show")
            (changed if ok else failed).append(x.Name2)
    doc.EditRebuild3()
    r = {"doc": doc.GetTitle(), "action": action, "changed": changed[:50], "count": len(changed),
         "rebuild_errors": w.errors(doc), "saved": False}
    if failed:
        r["not_changed"] = failed[:50]
    return r


def feature_state(w, args):
    """suppress / unsuppress / rename one feature (this configuration). Deleting is not offered: ask the user."""
    doc, rest = w.target(args)
    need(doc, "model", "feature_state")
    _pos, opt, _fl = parse(rest, options=("--set", "--name", "--to"))
    action, name = opt["--set"], opt["--name"]
    f = feature_by_name(doc, name)
    if f is None:
        raise KeyError(f"no feature {name!r} in {doc.GetTitle()}; named features: "
                       f"{[x['name'] for x in w.features(doc, 60)][:40]}")
    before = w.size(doc)
    if action == "rename":
        new = opt.get("--to")
        if not new:
            raise ValueError("feature_state --set rename needs --to NEW_NAME")
        if feature_by_name(doc, new) is not None:
            raise ValueError(f"a feature named {new!r} exists already")
        f.Name = new
        if f.Name != new:
            raise RuntimeError(f"rename refused by SolidWorks (name kept {f.Name!r})")
        return {"doc": doc.GetTitle(), "feature": new, "was": name, "saved": False}
    sup = action == "suppress"
    ok = f.SetSuppression2(0 if sup else 1, 1, None)       # swSuppressFeature / Unsuppress, this configuration
    doc.EditRebuild3()
    if bool(f.IsSuppressed()) != sup:
        raise RuntimeError(f"{action} {name} did not take ({ok})")
    return {"doc": doc.GetTitle(), "feature": name, "suppressed": sup, "size_before": before,
            "size_after": w.size(doc), "rebuild_errors": w.errors(doc), "saved": False}


def _props(cpm):
    out = {}
    for n in (cpm.GetNames() or ()):
        r = cpm.Get6(n, False)
        if isinstance(r, tuple) and len(r) > 2:
            out[n] = {"value": r[1], "resolved": r[2]} if r[1] != r[2] else r[2]
        else:
            out[n] = r
    return out


def property(w, args):
    """Custom properties (title block, BOM): no NAME=VALUE = list them; NAME=VALUE ... = set them (replace).
    --config C: the configuration-specific ones. A value like "SW-Mass@part.SLDPRT" links to the model."""
    doc, rest = w.target(args)
    pos, opt, _fl = parse(rest, options=("--config",))
    cfg = opt.get("--config", "")
    if cfg and cfg not in (doc.GetConfigurationNames() or ()):
        raise KeyError(f"no configuration {cfg!r}; configurations: {list(doc.GetConfigurationNames() or ())}")
    cpm = T(doc.Extension.CustomPropertyManager(cfg), "ICustomPropertyManager")
    before = _props(cpm)
    if not pos:
        return {"doc": doc.GetTitle(), "config": cfg or None, "properties": before}
    changed = []
    for a in pos:
        name, _, val = a.partition("=")
        name = name.strip()
        res = cpm.Add3(name, k("swCustomInfoText", 30), val, k("swCustomPropertyReplaceValue", 2))
        if res not in (0, 1, None):       # swCustomInfoAddResult_AddedOrChanged = 0
            raise RuntimeError(f"property {name}: SolidWorks refused ({res})")
        changed.append(name)
    after = _props(cpm)
    return {"doc": doc.GetTitle(), "config": cfg or None,
            "changed": [{"name": n, "before": before.get(n), "after": after.get(n)} for n in changed], "saved": False}


def material(w, args):
    """Apply a SolidWorks material to a part (exact name from the material library) and report the mass before
    and after."""
    doc, rest = w.target(args)
    need(doc, "part", "material")
    pos, opt, _fl = parse(rest, options=("--db",))
    name, db = pos[0], opt.get("--db", "SOLIDWORKS Materials")
    old, m0 = material_of(doc), (mass_props(doc) or {}).get("mass_kg")
    T(doc, "IPartDoc").SetMaterialPropertyName2("", db, name)
    got = material_of(doc)
    if got != name:
        raise KeyError(f"material {name!r} not applied (got {got!r}): the name must match {db} exactly, "
                       f"e.g. 'AISI 304', '6061-T6 (SS)', 'ABS', 'Plain Carbon Steel'")
    doc.EditRebuild3()
    mp = mass_props(doc) or {}
    return {"doc": doc.GetTitle(), "material_before": old, "material": got, "mass_kg_before": m0,
            "mass_kg": mp.get("mass_kg"), "density_kg_m3": mp.get("density_kg_m3"), "saved": False}


def _open_silent(w, path):
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    d = w.sw.GetOpenDocumentByName(path)
    if d is not None:
        return T(d, "IModelDoc2"), False
    dtype = {".sldprt": 1, ".sldasm": 2}.get(os.path.splitext(path)[1].lower())
    if dtype is None:
        raise ValueError(f"not a part or assembly: {path}")
    w.sw.DocumentVisible(False, dtype)
    try:
        r = w.sw.OpenDoc6(path, dtype, k("swOpenDocOptions_Silent", 1), "", 0, 0)
    finally:
        w.sw.DocumentVisible(True, dtype)
    d = r[0] if isinstance(r, tuple) else r
    if d is None:
        raise RuntimeError(f"cannot open {path}: {r}")
    return T(d, "IModelDoc2"), True


def insert_component(w, args):
    """A part or sub-assembly into the active assembly at a point (mm); then `mate` holds it. Optional
    configuration. Answers with the new component's name."""
    doc, rest = w.target(args)
    need(doc, "assembly", "insert_component")
    pos, opt, fl = parse(rest, flags=("--fix",), options=("--config", "--at"))
    path = os.path.abspath(pos[0])
    _m, _opened = _open_silent(w, path)
    xyz = [float(v) / MM for v in opt.get("--at", "0,0,0").split(",")]
    if len(xyz) != 3:
        raise ValueError("--at X,Y,Z in mm")
    cfg = opt.get("--config", "")
    names_before = {x.Name2 for x in comps_of(doc)}
    asm = T(doc, "IAssemblyDoc")
    with shown(w, doc):
        comp = asm.AddComponent5(path, 1 if cfg else 0, "", bool(cfg), cfg, *xyz)
    if comp is None:
        raise RuntimeError(f"SolidWorks did not insert {path} (configuration {cfg or 'default'})")
    comp = T(comp, "IComponent2")
    if "--fix" in fl:
        doc.ClearSelection2(True)
        comp.Select4(False, None, False)
        asm.FixComponent()
        doc.ClearSelection2(True)
    else:   # a new component lands fixed only when it is the first; else it floats until mated
        pass
    doc.EditRebuild3()
    new = [x.Name2 for x in comps_of(doc) if x.Name2 not in names_before]
    return {"doc": doc.GetTitle(), "component": comp.Name2, "file": path,
            "config": comp.ReferencedConfiguration, "fixed": bool(comp.IsFixed()),
            "held": "fixed" if comp.IsFixed() else "floating - add mates (mate) to hold it", "new": new,
            "rebuild_errors": w.errors(doc), "saved": False}


def mate(w, args):
    """A mate between two named entities: PL_BASE@PART-1, AX_HOLE@PART-2, Front Plane (of the assembly), or a
    component name (its origin cannot be mated - use its planes). distance / angle can be driven by a new global."""
    doc, rest = w.target(args)
    need(doc, "assembly", "mate")
    _pos, opt, fl = parse(rest, flags=("--flip",), options=("--type", "--a", "--b", "--value", "--align", "--var",
                                                            "--name"))
    kind = opt["--type"]
    val = float(opt["--value"]) if "--value" in opt else None
    if kind in ("distance", "angle") and val is None:
        raise ValueError(f"mate --type {kind} needs --value ({'mm' if kind == 'distance' else 'degrees'})")
    asm = T(doc, "IAssemblyDoc")
    doc.ClearSelection2(True)
    _select_entity(w, doc, opt["--a"], False, 1)
    _select_entity(w, doc, opt["--b"], True, 1)
    d = (val or 0.0) / MM if kind == "distance" else 0.0
    ang = (val or 0.0) * 3.141592653589793 / 180 if kind == "angle" else 0.0
    align = ALIGN[opt.get("--align", "closest")]
    res = asm.AddMate5(MATE_KINDS[kind], align, "--flip" in fl, d, d, d, 0, 0, ang, ang, ang, False, False, 0)
    m, err = res if isinstance(res, tuple) else (res, None)
    doc.ClearSelection2(True)
    if m is None:
        raise RuntimeError(f"{kind} mate {opt['--a']} - {opt['--b']} not added (error {err}): wrong entities, or "
                           "it over-defines the assembly")
    f = last_mate(doc)       # AddMate5 answers an IMate2, not the feature (its Name is not the mate's name)
    if f is None:
        raise RuntimeError("mate added but not found in the Mates folder")
    if opt.get("--name"):
        f.Name = opt["--name"]
    r = {"doc": doc.GetTitle(), "mate": f.Name, "type": kind}
    if val is not None:
        r["value"] = val
    if opt.get("--var") and kind in ("distance", "angle"):
        try:
            r["global"], r["dimension"] = opt["--var"], w.link_new_global(doc, f, opt["--var"], val)
        except Exception as e:      # the mate stands; only the link failed
            r["global_error"] = f"{type(e).__name__}: {e}"[:200]
    doc.EditRebuild3()
    import asmtools
    r["mate_errors"] = [{"mate": n, "error": c, "warning": wn} for n, c, wn in asmtools.mate_errors(doc)]
    r["rebuild_errors"] = w.errors(doc)
    r["saved"] = False
    return r


def last_mate(doc):
    """The newest mate feature (the last one in the Mates folder)."""
    f, last = doc.FirstFeature(), None
    while f is not None:
        f = T(f, "IFeature")
        if f.GetTypeName2() == "MateGroup":
            m = f.GetFirstSubFeature()
            while m is not None:
                last = T(m, "IFeature")
                m = last.GetNextSubFeature()
        f = f.GetNextFeature()
    return last


def replace_component(w, args):
    """Swap a component's file (that instance, or --all of them); mates are re-attached where SolidWorks can."""
    doc, rest = w.target(args)
    need(doc, "assembly", "replace_component")
    pos, opt, fl = parse(rest, flags=("--all",), options=("--name", "--config"))
    path = os.path.abspath(pos[0])
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    comps = match_comps(doc, opt["--name"])
    if len(comps) > 1 and "--all" not in fl:
        raise ValueError(f"{len(comps)} components match {opt['--name']!r}: name one, or pass --all")
    import asmtools
    errs0 = {n for n, _c, _w in asmtools.mate_errors(doc)}
    old = comps[0].GetPathName()
    doc.ClearSelection2(True)
    comps[0].Select4(False, None, False)
    ok = T(doc, "IAssemblyDoc").ReplaceComponents2(path, opt.get("--config", ""), "--all" in fl,
                                                  0 if "--config" not in opt else 1, True)
    doc.ClearSelection2(True)
    if not ok:
        raise RuntimeError(f"SolidWorks did not replace {opt['--name']} with {path}")
    doc.EditRebuild3()
    errs = asmtools.mate_errors(doc)
    return {"doc": doc.GetTitle(), "replaced": opt["--name"], "old_file": old, "new_file": path,
            "all_instances": "--all" in fl,
            "new_mate_errors": [{"mate": n, "error": c} for n, c, _w in errs if n not in errs0],
            "rebuild_errors": w.errors(doc), "saved": False}


def make_drawing(w, args):
    """A drawing of a part or assembly (drawings.make_drawing): views, model dimensions (parts), BOM + balloons
    (assemblies), checks, saved as .SLDDRW plus PDF. Never replaces an existing drawing unless --overwrite."""
    import drawings
    pos, opt, fl = parse(args, flags=("--overwrite", "--no-dims", "--no-bom", "--section", "--close"),
                         options=("--out", "--paper", "--formats"))
    model = os.path.abspath(pos[0])
    if not os.path.exists(model):
        raise FileNotFoundError(model)
    base = os.path.abspath(opt.get("--out") or os.path.splitext(model)[0] + "_drw")
    base = os.path.splitext(base)[0] if base.lower().endswith(".slddrw") else base
    if os.path.exists(base + ".SLDDRW") and "--overwrite" not in fl:
        raise FileExistsError(f"{base}.SLDDRW exists; pass --out NEW_PATH or --overwrite")
    paper = opt.get("--paper", "A3").upper()
    if paper not in drawings.PAPER:
        raise ValueError(f"--paper: one of {sorted(drawings.PAPER)}")
    fmts = tuple(x.strip().lower() for x in opt.get("--formats", "pdf").split(",") if x.strip())
    rep = drawings.make_drawing(w.sw, model, base, paper=paper, dims=False if "--no-dims" in fl else "auto",
                                bom=False if "--no-bom" in fl else "auto", exports=fmts, close="--close" in fl,
                                section="--section" in fl)
    keep = ("ok", "line", "scale", "views", "dims", "dangling", "off_sheet", "bom_ok", "balloons", "files", "problems",
            "preview")
    return {key: rep.get(key) for key in keep if key in rep}


# ================================================================ batch 2: documents, configurations, drawings, parts
def open_doc(w, args):
    """Open a part / assembly / drawing (visible and active, or --hidden for background work)."""
    pos, _opt, fl = parse(args, flags=("--hidden",))
    path = os.path.abspath(pos[0])
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    dtype = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}.get(os.path.splitext(path)[1].lower())
    if dtype is None:
        raise ValueError(f"not a SolidWorks file: {path}")
    d = w.sw.GetOpenDocumentByName(path)
    was_open = d is not None
    if d is None:
        hidden = "--hidden" in fl
        if hidden:
            w.sw.DocumentVisible(False, dtype)
        try:
            r = w.sw.OpenDoc6(path, dtype, k("swOpenDocOptions_Silent", 1), "", 0, 0)
        finally:
            if hidden:
                w.sw.DocumentVisible(True, dtype)
        d = r[0] if isinstance(r, tuple) else r
        if d is None:
            raise RuntimeError(f"cannot open {path}: {r}")
    d = T(d, "IModelDoc2")
    if "--hidden" not in fl:
        w.sw.ActivateDoc3(d.GetTitle(), False, 0, 0)
    return {"doc": d.GetTitle(), "kind": KINDS.get(dtype), "path": path, "was_open": was_open,
            "visible": bool(d.Visible), "rebuild_errors": w.errors(d) if dtype != 3 else []}


def close_doc(w, args):
    """Close a document. One with unsaved changes is refused unless --discard (its changes are then lost)."""
    doc, rest = w.target(args)
    _pos, _opt, fl = parse(rest, flags=("--discard",))
    title = doc.GetTitle()
    if doc.GetSaveFlag() and "--discard" not in fl:
        raise RuntimeError(f"{title} has unsaved changes: save it, or pass --discard to close without saving")
    w.sw.CloseDoc(title)
    return {"closed": title, "discarded_changes": bool("--discard" in fl)}


def save_as(w, args):
    """Save under a new name (the open document takes the new name; open assemblies follow it), or --copy (the
    open document keeps its name). Never replaces a file without --overwrite."""
    doc, rest = w.target(args)
    pos, _opt, fl = parse(rest, flags=("--copy", "--overwrite"))
    out = os.path.abspath(pos[0])
    ext = {1: ".sldprt", 2: ".sldasm", 3: ".slddrw"}[doc.GetType()]
    if os.path.splitext(out)[1].lower() != ext:
        raise ValueError(f"save_as: a {KINDS[doc.GetType()]} is saved as {ext.upper()}")
    if os.path.exists(out) and "--overwrite" not in fl:
        raise FileExistsError(f"save_as: {out} exists; pass --overwrite to replace it")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    old = doc.GetPathName()
    opts = k("swSaveAsOptions_Silent", 1) | (k("swSaveAsOptions_Copy", 2) if "--copy" in fl else 0)
    r = doc.Extension.SaveAs(out, 0, opts, None, 0, 0)
    ok = r[0] if isinstance(r, tuple) else r
    if not ok or not os.path.exists(out):
        raise RuntimeError(f"save_as failed: {r}")
    return {"doc": doc.GetTitle(), "file": out, "was": old or None, "copy": "--copy" in fl, "saved": True}


def configuration(w, args):
    """List configurations (with the active one); --activate NAME shows one; --add NAME adds one (copied from the
    active one) and activates it."""
    doc, rest = w.target(args)
    need(doc, "model", "configuration")
    _pos, opt, _fl = parse(rest, options=("--activate", "--add"))
    names = list(doc.GetConfigurationNames() or ())
    before = doc.ConfigurationManager.ActiveConfiguration.Name
    r = {"doc": doc.GetTitle()}
    if "--add" in opt:
        new = opt["--add"]
        if new in names:
            raise ValueError(f"configuration {new!r} exists already")
        c = doc.ConfigurationManager.AddConfiguration2(new, "", "", 0, before, "", True)
        if c is None:
            raise RuntimeError(f"configuration {new!r} not added")
        doc.ShowConfiguration2(new)
        r["added"] = new
    if "--activate" in opt:
        name = opt["--activate"]
        if name not in names:
            raise KeyError(f"no configuration {name!r}; configurations: {names}")
        if not doc.ShowConfiguration2(name):
            raise RuntimeError(f"configuration {name!r} not shown")
        doc.EditRebuild3()
    r.update(configurations=list(doc.GetConfigurationNames() or ()), active_before=before,
             active=doc.ConfigurationManager.ActiveConfiguration.Name)
    if "--add" in opt or "--activate" in opt:
        r.update(size=w.size(doc), rebuild_errors=w.errors(doc), saved=False)
    return r


def component_config(w, args):
    """The configuration a component uses (one instance, or --all that match)."""
    doc, rest = w.target(args)
    need(doc, "assembly", "component_config")
    _pos, opt, fl = parse(rest, flags=("--all",), options=("--name", "--config"))
    comps = match_comps(doc, opt["--name"])
    if len(comps) > 1 and "--all" not in fl:
        raise ValueError(f"{len(comps)} components match {opt['--name']!r}: name one, or pass --all")
    changed = []
    for x in comps:
        m = x.GetModelDoc2()
        cfgs = list(T(m, "IModelDoc2").GetConfigurationNames() or ()) if m is not None else []
        if cfgs and opt["--config"] not in cfgs:
            raise KeyError(f"{x.Name2}: no configuration {opt['--config']!r}; it has {cfgs}")
        old = x.ReferencedConfiguration
        x.ReferencedConfiguration = opt["--config"]
        changed.append({"component": x.Name2, "before": old, "after": None, "_c": x})
    doc.EditRebuild3()
    for row in changed:
        row["after"] = row.pop("_c").ReferencedConfiguration
    import asmtools
    return {"doc": doc.GetTitle(), "changed": changed,
            "ok": all(r["after"] == opt["--config"] for r in changed),
            "mate_errors": [{"mate": n, "error": c} for n, c, _w in asmtools.mate_errors(doc)],
            "rebuild_errors": w.errors(doc), "saved": False}


def sheet(w, args):
    """The drawing's sheets: size, scale, projection, views; --scale A:B changes the current sheet's scale."""
    doc, rest = w.target(args)
    need(doc, "drawing", "sheet")
    _pos, opt, _fl = parse(rest, options=("--scale",))
    drw = T(doc, "IDrawingDoc")
    cur = T(drw.GetCurrentSheet(), "ISheet")
    r = {"doc": doc.GetTitle(), "current": cur.GetName()}
    if "--scale" in opt:
        a, _, b = opt["--scale"].partition(":")
        a, b = float(a), float(b or 1)
        old = cur.GetProperties2()
        with shown(w, doc):
            ok = cur.SetScale(a, b, True, False)
            doc.EditRebuild3()
        r["scale_before"] = f"{old[2]:g}:{old[3]:g}"
        if not ok:
            raise RuntimeError(f"scale {opt['--scale']} not applied")
    rows = []
    for name in (drw.GetSheetNames() or ()):
        s = T(drw.Sheet(name), "ISheet")
        p = s.GetProperties2()
        rows.append({"sheet": name, "size_mm": [round(p[5] * MM), round(p[6] * MM)], "scale": f"{p[2]:g}:{p[3]:g}",
                     "projection": "first angle" if p[4] else "third angle", "format": os.path.basename(
                         s.GetTemplateName() or "") or None})
    r["sheets"] = rows
    for sname, _sv, views in _views_by_sheet(drw):
        for row in rows:
            if row["sheet"] == sname:
                row["views"] = [v.GetName2() for v in views]
    if "--scale" in opt:
        r["saved"] = False
    return r


def bom(w, args):
    """Insert a BOM (top level) on a drawing view of an assembly - the first such view, or --view NAME - and check
    its quantities against the assembly; --balloons adds balloons. A BOM already there is checked, not doubled."""
    import drawings
    doc, rest = w.target(args)
    need(doc, "drawing", "bom")
    _pos, opt, fl = parse(rest, flags=("--balloons",), options=("--view",))
    drw = T(doc, "IDrawingDoc")
    views = [v for _s, _sv, vs in _views_by_sheet(drw) for v in vs]
    if "--view" in opt:
        views = [v for v in views if v.GetName2() == opt["--view"]]
        if not views:
            raise KeyError(f"no view {opt['--view']!r}")
    host = next((v for v in views if v.ReferencedDocument is not None
                 and T(v.ReferencedDocument, "IModelDoc2").GetType() == 2), None)
    if host is None:
        raise RuntimeError("no drawing view of an assembly to hang the BOM on")
    model = T(host.ReferencedDocument, "IModelDoc2")
    existing = drawing_check(w, args if "--doc" in args else [])
    boms = [b for sh in existing["sheets"] for b in sh.get("boms", [])]
    r = {"doc": doc.GetTitle(), "view": host.GetName2(), "assembly": model.GetTitle()}
    if boms:
        r.update(inserted=False, boms=boms)
    else:
        sheet_ = T(drw.GetCurrentSheet(), "ISheet")
        p = sheet_.GetProperties2()
        wd, ht = p[5], p[6]
        with shown(w, doc):
            table = host.InsertBomTable4(False, 0.07 * wd, ht - 0.04 * ht, k("swBOMConfigurationAnchor_TopLeft", 1),
                                         k("swBomType_TopLevelOnly", 2), host.ReferencedConfiguration,
                                         drawings.bom_template(w.sw), False, k("swNumberingType_None", 0), False)
            doc.ForceRebuild3(False)
        if table is None:
            raise RuntimeError("BOM table not created (template?)")
        after = drawing_check(w, args if "--doc" in args else [])
        r.update(inserted=True, boms=[b for sh in after["sheets"] for b in sh.get("boms", [])])
    if "--balloons" in fl:
        with shown(w, doc):
            doc.ClearSelection2(True)
            doc.Extension.SelectByID2(host.GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
            notes = drw.AutoBalloon5(drw.CreateAutoBalloonOptions())
            doc.ClearSelection2(True)
        r["balloons"] = len(notes) if notes else 0
    r["ok"] = all(b.get("matches_assembly") for b in r["boms"]) and bool(r["boms"])
    r["saved"] = False
    return r


def _select_edges(doc, spec):
    """'selected' (the user's selection) or x | y | z: every straight edge of the part parallel to that axis."""
    if spec == "selected":
        sm = T(doc.SelectionManager, "ISelectionMgr")
        n = sum(1 for i in range(1, sm.GetSelectedObjectCount2(-1) + 1) if sm.GetSelectedObjectType3(i, -1) == 1)
        if n == 0:
            raise RuntimeError("--edges selected: no edges selected")
        return n
    ax, n = "xyz".index(spec), 0
    doc.ClearSelection2(True)
    for b in T(doc, "IPartDoc").GetBodies2(0, True) or ():
        for e in T(b, "IBody2").GetEdges() or ():
            e = T(e, "IEdge")
            if not T(e.GetCurve(), "ICurve").IsLine():
                continue
            ps = T(e.GetStartVertex(), "IVertex").GetPoint()
            pe = T(e.GetEndVertex(), "IVertex").GetPoint()
            d = [pe[i] - ps[i] for i in range(3)]
            ln = sum(x * x for x in d) ** 0.5
            if ln > 1e-9 and abs(abs(d[ax]) / ln - 1) < 1e-6:
                T(e, "IEntity").Select4(True, None)
                n += 1
    if n == 0:
        raise RuntimeError(f"no straight edges parallel to {spec}")
    return n


def chamfer(w, args):
    """Chamfer (distance x 45 deg, or --angle) on the selected edges or every straight edge parallel to x / y / z;
    the distance is driven by a new global variable, as fillet does."""
    doc, rest = w.target(args)
    need(doc, "part", "chamfer")
    pos, opt, _fl = parse(rest, options=("--edges", "--angle", "--name", "--var"))
    with shown(w, doc):       # a hidden part's equation manager ignores the new global (as for set)
        return _chamfer(w, doc, pos, opt)


def _chamfer(w, doc, pos, opt):
    dist, ang = float(pos[0]), float(opt.get("--angle", 45))
    n = _select_edges(doc, opt.get("--edges", "selected").lower())
    before = w.size(doc)
    f = doc.FeatureManager.InsertFeatureChamfer(4, k("swChamferAngleDistance", 1), dist / MM,
                                                ang * 3.141592653589793 / 180, 0, 0, 0, 0)
    if f is None:
        doc.ClearSelection2(True)
        raise RuntimeError(f"chamfer failed on {n} edges (distance too large?)")
    f = T(f, "IFeature")
    existing = {x["name"] for x in w.features(doc, 500)}
    name = opt.get("--name") or next(f"CHAMFER{i}" for i in range(1, 999) if f"CHAMFER{i}" not in existing)
    f.Name = name
    var = opt.get("--var") or f"{name}_D"
    r = {"feature": f.Name, "edges": n, "distance_mm": dist, "angle_deg": ang}
    try:
        r["global"], r["dimension"] = var, w.link_new_global(doc, f, var, dist)
    except Exception as e:
        r["global_error"] = f"{type(e).__name__}: {e}"[:200]
    doc.ClearSelection2(True)
    doc.ForceRebuild3(False)
    r.update(rebuild_errors=w.errors(doc), size_before=before, size_after=w.size(doc), saved=False)
    return r


def undo(w, args):
    """Undo the last N SolidWorks operations of a document (Ctrl+Z), e.g. after a stopped script - only when the
    user chose it. Reports the features before and after."""
    doc, rest = w.target(args)
    pos, _opt, _fl = parse(rest)
    n = int(float(pos[0])) if pos else 1
    if not 1 <= n <= 50:
        raise ValueError("undo: 1 to 50 steps")
    before = [x["name"] for x in w.features(doc, 100000)]
    with shown(w, doc):       # live 2026-12-09 (2025): EditUndo2 on a hidden document threw after 23 s
        doc.EditUndo2(n)
        doc.EditRebuild3()
    after = [x["name"] for x in w.features(doc, 100000)]
    return {"doc": doc.GetTitle(), "steps": n, "features_removed": [x for x in before if x not in after][:50],
            "features_added": [x for x in after if x not in before][:50], "rebuild_errors": w.errors(doc),
            "saved": False}


# ================================================================ batch 3: patterns, mirror, sweep, views, revision, hole
def _origin_planes(doc):
    """The document's three origin planes in tree order (Front, Top, Right - whatever their language)."""
    out, f = [], doc.FirstFeature()
    while f is not None and len(out) < 3:
        f = T(f, "IFeature")
        if f.GetTypeName2() == "RefPlane":
            out.append(f.Name)
        f = f.GetNextFeature()
    if len(out) < 3:
        raise RuntimeError("the document has no three origin planes")
    return out


def _last_feature(doc, type_name):
    f, last = doc.FirstFeature(), None
    while f is not None:
        f = T(f, "IFeature")
        if f.GetTypeName2() == type_name:
            last = f
        f = f.GetNextFeature()
    return last


def _direction(doc, spec):
    """A pattern direction: x | y | z = an axis of the document's origin (made once as AX_X / AX_Y / AX_Z from two
    origin planes), else a named axis or edge (AX_HOLE@PART-1)."""
    s = spec.strip()
    if s.lower() not in ("x", "y", "z"):
        return s
    name = f"AX_{s.upper()}"
    if feature_by_name(doc, name) is not None:
        return name
    front, top, right = _origin_planes(doc)
    a, b = {"x": (top, front), "y": (front, right), "z": (top, right)}[s.lower()]
    doc.ClearSelection2(True)
    ok = doc.Extension.SelectByID2(a, "PLANE", 0, 0, 0, False, 0, None, 0) and \
        doc.Extension.SelectByID2(b, "PLANE", 0, 0, 0, True, 0, None, 0) and doc.InsertAxis2(True)
    doc.ClearSelection2(True)
    f = _last_feature(doc, "RefAxis") if ok else None
    if f is None:
        raise RuntimeError(f"could not make the axis {name} from {a} and {b}")
    f.Name = name
    return name


def _select_marked_comps(doc, comps, mark):
    sm = T(doc.SelectionManager, "ISelectionMgr")
    for c in comps:
        sd = T(sm.CreateSelectData(), "ISelectData")
        sd.Mark = mark
        if not c.Select4(True, sd, False):
            raise RuntimeError(f"cannot select component {c.Name2}")


def _comps_list(doc, spec):
    """Components named in a comma list (patterns allowed), each once, in order."""
    out, seen = [], set()
    for part in [x.strip() for x in spec.split(",") if x.strip()]:
        for c in match_comps(doc, part):
            if c.Name2 not in seen:
                seen.add(c.Name2)
                out.append(c)
    return out


def _link_globals(doc, feat, pairs):
    """pairs: [(global name, value, system value to find among the feature's dimensions)]. Each global is added and
    drives the feature dimension with that value. -> {global: dimension} (missing ones are not in it)."""
    import asmtools
    eq = T(doc.GetEquationMgr(), "IEquationMgr")
    dims = asmtools.feature_dims(feat)
    used, out = set(), {}
    for var, value, sysval in pairs:
        hit = next((n for n, v in dims if n not in used and abs(v - sysval) < 1e-9), None)
        if hit is None:
            continue
        used.add(hit)
        dname = "@".join(hit.split("@")[:2])
        if eq.Add2(-1, f'"{var}"= {value:g}', False) < 0 or eq.Add2(-1, f'"{dname}" = "{var}"', False) < 0:
            raise RuntimeError(f"could not add equations for {var} / {dname}")
        out[var] = dname
    eq.EvaluateAll()
    return out


def pattern_components(w, args):
    """Linear (one or two directions) or --circular pattern of components; the counts and spacings are driven by new
    globals (--var P: P_N, P_S, P_N2, P_S2). --modify NAME changes an existing pattern's count / spacing in place."""
    doc, rest = w.target(args)
    need(doc, "assembly", "pattern_components")
    pos, opt, fl = parse(rest, flags=("--circular", "--flip"),
                         options=("--axis", "--count", "--spacing", "--axis2", "--count2", "--spacing2", "--name",
                                  "--var", "--modify"))
    with shown(w, doc):
        if "--modify" in opt:
            return _modify_pattern(w, doc, opt)
        if not pos:
            raise ValueError("pattern_components: name the seed components (PART-1 or PART-1,PART-2)")
        return _new_pattern(w, doc, pos[0], opt, fl)


def _new_pattern(w, doc, seeds_spec, opt, fl):
    import math
    if "--axis" not in opt or "--count" not in opt:
        raise ValueError("pattern_components needs --axis (x, y, z or a named axis / edge) and --count")
    seeds = _comps_list(doc, seeds_spec)
    circ = "--circular" in fl
    n = int(float(opt["--count"]))
    if n < 2:
        raise ValueError("--count: 2 or more (the seed counts)")
    if circ:
        sp = float(opt.get("--spacing", 360))          # circular: the total angle, instances equally spaced
    else:
        if "--spacing" not in opt:
            raise ValueError("a linear pattern needs --spacing (mm)")
        sp = float(opt["--spacing"])
    n2 = int(float(opt.get("--count2", 1)))
    sp2 = float(opt.get("--spacing2", 0))
    ax1 = _direction(doc, opt["--axis"])
    ax2 = _direction(doc, opt["--axis2"]) if "--axis2" in opt else None
    names_before = {x.Name2 for x in comps_of(doc, top_only=False)}
    fm = doc.FeatureManager
    doc.ClearSelection2(True)
    _select_marked_comps(doc, seeds, 1)
    _select_entity(w, doc, ax1, True, 2)
    if ax2 and not circ:
        _select_entity(w, doc, ax2, True, 4)
    if circ:
        f = fm.FeatureCircularPattern5(n, math.radians(sp), "--flip" in fl, "NULL", False, True, False, False, False,
                                       False, 1, 0, "NULL", False)
    else:
        f = fm.FeatureLinearPattern2(n, sp / MM, n2, sp2 / MM if n2 > 1 else 0.01, "--flip" in fl, False, "NULL",
                                     "NULL", False)
    doc.ClearSelection2(True)
    if f is None:
        raise RuntimeError(f"SolidWorks did not create the {'circular' if circ else 'linear'} pattern (axis {ax1})")
    f = T(f, "IFeature")
    existing = {x["name"] for x in w.features(doc, 100000)}
    name = opt.get("--name") or next(f"PAT{i}" for i in range(1, 999) if f"PAT{i}" not in existing)
    f.Name = name
    var = opt.get("--var") or name
    pairs = [(f"{var}_N", n, float(n)), (f"{var}_S", sp, math.radians(sp) if circ else sp / MM)]
    if n2 > 1 and not circ:
        pairs += [(f"{var}_N2", n2, float(n2)), (f"{var}_S2", sp2, sp2 / MM)]
    r = {"doc": doc.GetTitle(), "pattern": name, "kind": "circular" if circ else "linear",
         "seeds": [c.Name2 for c in seeds], "axis": ax1, "count": n,
         ("total_angle_deg" if circ else "spacing_mm"): sp}
    if n2 > 1 and not circ:
        r.update(axis2=ax2, count2=n2, spacing2_mm=sp2)
    try:
        r["globals"] = _link_globals(doc, f, pairs)
        missing = [p[0] for p in pairs if p[0] not in r["globals"]]
        if missing:
            r["global_error"] = f"not linked (dimension not found): {missing}"
    except Exception as e:
        r["global_error"] = f"{type(e).__name__}: {e}"[:200]
    doc.ForceRebuild3(False)
    r["instances"] = sorted(x.Name2 for x in comps_of(doc, top_only=False) if x.Name2 not in names_before)
    r["rebuild_errors"] = w.errors(doc)
    r["saved"] = False
    return r


def _pattern_numbers(data, linear):
    import math
    if linear:
        return {"count": data.D1TotalInstances, "spacing_mm": round(data.D1Spacing * MM, 4),
                "count2": data.D2TotalInstances, "spacing2_mm": round(data.D2Spacing * MM, 4)}
    return {"count": data.TotalInstances, "angle_deg": round(math.degrees(data.Spacing), 4)}


def _modify_pattern(w, doc, opt):
    import math
    import asmtools
    name = opt["--modify"]
    f = feature_by_name(doc, name)
    if f is None:
        raise KeyError(f"no pattern {name!r}")
    drivers = [e for e in asmtools.equations(doc) if f"@{name}\"" in e.split("=")[0]]
    if drivers:
        raise ValueError(f"{name} is driven by globals ({'; '.join(drivers)}): change them with set")
    typ = f.GetTypeName2()
    iface = {"LocalLPattern": "ILocalLinearPatternFeatureData",
             "LocalCirPattern": "ILocalCircularPatternFeatureData"}.get(typ)
    if iface is None:
        raise ValueError(f"{name} is a {typ}, not a component linear / circular pattern")
    linear = typ == "LocalLPattern"
    data = T(f.GetDefinition(), iface)
    if not data.AccessSelections(doc, None):
        raise RuntimeError(f"cannot edit {name}")
    r = {"doc": doc.GetTitle(), "pattern": name, "kind": "linear" if linear else "circular",
         "before": _pattern_numbers(data, linear)}
    if linear:
        if "--count" in opt:
            data.D1TotalInstances = int(float(opt["--count"]))
        if "--spacing" in opt:
            data.D1Spacing = float(opt["--spacing"]) / MM
        if "--count2" in opt:
            data.D2TotalInstances = int(float(opt["--count2"]))
        if "--spacing2" in opt:
            data.D2Spacing = float(opt["--spacing2"]) / MM
    else:
        if "--count" in opt:
            data.TotalInstances = int(float(opt["--count"]))
        if "--spacing" in opt:
            data.Spacing = math.radians(float(opt["--spacing"]))
    if not f.ModifyDefinition(data, doc, None):
        data.ReleaseSelectionAccess()
        raise RuntimeError(f"SolidWorks did not change {name}")
    doc.ForceRebuild3(False)
    r["after"] = _pattern_numbers(T(f.GetDefinition(), iface), linear)
    r["rebuild_errors"] = w.errors(doc)
    r["saved"] = False
    return r


def mirror_components(w, args):
    """Mirror components about a plane (the assembly's or PL_X@PART-1): new instances of the same files placed and
    oriented as the mirror image (no new 'opposite hand' files)."""
    import pythoncom
    from win32com.client import VARIANT
    doc, rest = w.target(args)
    need(doc, "assembly", "mirror_components")
    pos, opt, _fl = parse(rest, options=("--plane",))
    if not pos:
        raise ValueError("mirror_components: name the components (PART-1 or PART-*)")
    comps = _comps_list(doc, pos[0])
    names_before = {x.Name2 for x in comps_of(doc, top_only=False)}
    with shown(w, doc):
        doc.ClearSelection2(True)
        _select_entity(w, doc, opt["--plane"], False)
        plane = T(doc.SelectionManager, "ISelectionMgr").GetSelectedObject6(1, -1)
        doc.ClearSelection2(True)
        if plane is None:
            raise KeyError(f"no plane {opt['--plane']!r}")
        arr = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [c._oleobj_ for c in comps])
        orient = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I4,
                         [k("swMirrorComponentOrientation_RotatePlaneY", 0)] * len(comps))
        res = T(doc, "IAssemblyDoc").MirrorComponents3(plane, arr, orient, False, None, False, None, 0, "", "", 0,
                                                       False, False, False)
        doc.ForceRebuild3(False)
    new = sorted(x.Name2 for x in comps_of(doc, top_only=False) if x.Name2 not in names_before)
    if not new and not res:
        raise RuntimeError(f"SolidWorks did not mirror {[c.Name2 for c in comps]} about {opt['--plane']}")
    f, x = None, doc.FirstFeature()
    while x is not None:
        x = T(x, "IFeature")
        if "mirror" in x.GetTypeName2().lower():
            f = x
        x = x.GetNextFeature()
    import asmtools
    return {"doc": doc.GetTitle(), "mirrored": [c.Name2 for c in comps], "plane": opt["--plane"],
            "feature": f.Name if f is not None else None, "instances": new,
            "mate_errors": [{"mate": n, "error": c} for n, c, _w in asmtools.mate_errors(doc)],
            "rebuild_errors": w.errors(doc), "saved": False}


def _interferences(doc):
    """{'A-1 + B-2': mm3} of every interfering pair of components (instances kept apart, unlike
    asmtools.interferences which groups by file)."""
    mgr = T(T(doc, "IAssemblyDoc").InterferenceDetectionManager, "IInterferenceDetectionMgr")
    mgr.TreatCoincidenceAsInterference = False
    mgr.IncludeMultibodyPartInterferences = False
    out = {}
    try:
        for itf in (mgr.GetInterferences() or ()):
            itf = T(itf, "IInterference")
            key = " + ".join(sorted(T(c, "IComponent2").Name2 for c in itf.Components))
            out[key] = out.get(key, 0.0) + itf.Volume * 1e9
    finally:
        mgr.Done()
    return out


def sweep(w, args):
    """Drive a global variable through a range: at each step rebuild errors, mate errors and interfering pairs (an
    assembly) or size and mass (a part), and --a / --b the distance between two entities. The value is put back
    at the end unless --keep. Answers with a row per step and the worst step."""
    doc, rest = w.target(args)
    need(doc, "model", "sweep")
    pos, opt, fl = parse(rest, flags=("--keep", "--no-interference"),
                         options=("--from", "--to", "--steps", "--a", "--b"))
    if not pos:
        raise ValueError("sweep: name the global variable")
    var = pos[0]
    eq = T(doc.GetEquationMgr(), "IEquationMgr")
    idx = {eq.Equation(i).split("=")[0].strip().strip('"'): i for i in range(eq.GetCount()) if eq.GlobalVariable(i)}
    if var not in idx:
        raise KeyError(f"{var} is not a global variable of {doc.GetTitle()}; globals: {sorted(idx)}")
    i = idx[var]
    old_eq, old_val = eq.Equation(i), eq.Value(i)
    lo, hi = float(opt["--from"]), float(opt["--to"])
    n = int(float(opt.get("--steps", 5)))
    if not 2 <= n <= 50:
        raise ValueError("--steps: 2 to 50")
    values = [round(lo + (hi - lo) * j / (n - 1), 6) for j in range(n)]
    asm = doc.GetType() == 2
    import asmtools
    rows = []
    t0 = time.time()
    doc_args = ["--doc", doc.GetPathName()] if "--doc" in args else []
    with shown(w, doc):
        try:
            for v in values:
                eq.SetEquation(i, f'"{var}" = {v:g}')
                eq.EvaluateAll()
                doc.ForceRebuild3(False)
                row = {"value": v, "rebuild_errors": len(w.errors(doc))}
                if asm:
                    row["mate_errors"] = len(asmtools.mate_errors(doc))
                    if "--no-interference" not in fl:
                        pairs = _interferences(doc)
                        row["interference_mm3"] = round(sum(pairs.values()), 3)
                        row["pairs"] = {a: round(b, 3) for a, b in pairs.items()}
                else:
                    row["size_mm"] = w.size(doc)
                    mp = mass_props(doc)
                    row["mass_kg"] = mp["mass_kg"] if mp else None
                if "--a" in opt and "--b" in opt:
                    try:
                        m = measure(w, ["--a", opt["--a"], "--b", opt["--b"]] + doc_args)
                        row["distance_mm"] = m.get("distance_mm")
                    except Exception as e:
                        row["distance_error"] = str(e)[:120]
                rows.append(row)
        finally:
            if "--keep" not in fl:
                eq.SetEquation(i, old_eq)
                eq.EvaluateAll()
                doc.ForceRebuild3(False)
    r = {"doc": doc.GetTitle(), "global": var, "was": round(old_val, 6), "steps": rows,
         "seconds": round(time.time() - t0, 2), "kept": values[-1] if "--keep" in fl else None,
         "steps_with_errors": [x["value"] for x in rows if x["rebuild_errors"] or x.get("mate_errors")]}
    if any("interference_mm3" in x for x in rows):
        worst = max(rows, key=lambda x: x.get("interference_mm3", 0))
        r["worst"] = {"value": worst["value"], "interference_mm3": worst["interference_mm3"]}
        r["clear_at"] = [x["value"] for x in rows if not x.get("interference_mm3")]
    elif any(x.get("distance_mm") is not None for x in rows):
        worst = min((x for x in rows if x.get("distance_mm") is not None), key=lambda x: x["distance_mm"])
        r["worst"] = {"value": worst["value"], "distance_mm": worst["distance_mm"]}
    r["saved"] = False
    return r


# ---------------------------------------------------------------- drawing views
def _sheet_size(drw):
    p = T(drw.GetCurrentSheet(), "ISheet").GetProperties2()
    return p[5], p[6]


def _free_spot(drw, parent, wv, hv, aligned=None):
    """Centre (m) of a free place for a view wv x hv. aligned: "both" (a projected view: on the parent's row or
    column), "column" (a section from a horizontal cut: on the parent's column) - SolidWorks keeps those aligned
    with the parent, whatever position is asked; else anywhere, nearest the parent first. The title block corner
    (lower right) is kept free."""
    import drawings
    W, H = _sheet_size(drw)
    boxes = [tuple(v.GetOutline()) for v in drawings.views_of(drw)]
    gap = 0.01

    def free(cx, cy):
        x0, y0, x1, y1 = cx - wv / 2, cy - hv / 2, cx + wv / 2, cy + hv / 2
        if x0 < 0.012 or y0 < 0.012 or x1 > W - 0.012 or y1 > H - 0.012:
            return False
        if x1 > 0.55 * W and y0 < 0.22 * H:                  # title block
            return False
        return all(x1 + gap < b[0] or x0 - gap > b[2] or y1 + gap < b[1] or y0 - gap > b[3] for b in boxes)
    o = parent.GetOutline() if parent is not None else (W / 2, H / 2, W / 2, H / 2)
    pcx, pcy = (o[0] + o[2]) / 2, (o[1] + o[3]) / 2
    step = 0.005
    xs = [i * step for i in range(int(W / step) + 1)]
    ys = [i * step for i in range(int(H / step) + 1)]
    if aligned == "both":
        cands = [(x, pcy) for x in xs] + [(pcx, y) for y in ys]
    elif aligned == "column":
        cands = [(pcx, y) for y in ys]
    else:
        cands = [(x, y) for x in xs for y in ys]
    cands.sort(key=lambda p: (p[0] - pcx) ** 2 + (p[1] - pcy) ** 2)
    for cx, cy in cands:
        if free(cx, cy):
            return cx, cy
    raise RuntimeError("no free place on the sheet for the view" + (" in line with its parent" if aligned else "")
                       + ": pass --at X,Y (mm), a smaller --scale, or a smaller sheet scale (sheet --scale)")


def _to_view_sketch(sw, parent, pts):
    """Sheet points (m) -> the parent view's sketch space (as drawings._section does)."""
    import pythoncom
    from win32com.client import VARIANT
    mu = T(sw.GetMathUtility(), "IMathUtility")
    tr = T(T(parent.GetSketch(), "ISketch").ModelToSketchTransform, "IMathTransform")
    out = []
    for x, y in pts:
        p = T(mu.CreatePoint(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [x, y, 0.0])), "IMathPoint")
        out.append(T(p.MultiplyTransform(tr), "IMathPoint").ArrayData)
    return out


def add_view(w, args):
    """Add a view to the current sheet: projected (from --of, direction by position), section (A-A, horizontal cut
    through the middle of --of), detail (circle --radius mm on the sheet around --center, default the middle of
    --of, 2x its scale), or model (a named orientation of the model, *Isometric by default). Placed at --at X,Y (mm
    on the sheet) or in the first free place next to the parent view."""
    import math
    import drawings
    doc, rest = w.target(args)
    need(doc, "drawing", "add_view")
    pos, opt, _fl = parse(rest, options=("--of", "--at", "--orientation", "--model", "--scale", "--radius",
                                         "--center", "--label"))
    kind = (pos[0] if pos else "projected").lower()
    if kind not in ("projected", "section", "detail", "model"):
        raise ValueError("view kind: projected, section, detail or model")
    drw = T(doc, "IDrawingDoc")
    views = drawings.views_of(drw)
    names = [v.GetName2() for v in views]
    if "--of" in opt:
        parent = next((v for v in views if v.GetName2() == opt["--of"]), None)
        if parent is None:
            raise KeyError(f"no view {opt['--of']!r} on the current sheet; views: {names}")
    else:
        parent = views[0] if views else None
    if parent is None and kind != "model":
        raise RuntimeError(f"a {kind} view needs a view to start from (--of); the sheet has none")
    o = parent.GetOutline() if parent is not None else (0, 0, 0.1, 0.1)
    pw, ph = o[2] - o[0], o[3] - o[1]
    cx, cy = (o[0] + o[2]) / 2, (o[1] + o[3]) / 2
    if "--center" in opt:
        cx, cy = (float(v) / MM for v in opt["--center"].split(","))
    radius = float(opt.get("--radius", 0)) / MM or min(pw, ph) / 4
    size = {"detail": (4 * radius + 0.01, 4 * radius + 0.01), "model": (max(pw, ph) * 1.1, max(pw, ph) * 1.1)}.get(
        kind, (pw, ph))
    if "--at" in opt:
        x, y = (float(v) / MM for v in opt["--at"].split(","))
    else:
        if "--scale" in opt and parent is not None:     # the view's own scale changes its size on the sheet
            a_, _, b_ = opt["--scale"].partition(":")
            pa, pb = parent.ScaleRatio
            f_ = (float(a_) / float(b_ or 1)) / (pa / pb)
            size = (size[0] * f_, size[1] * f_)
        x, y = _free_spot(drw, parent, *size, aligned={"projected": "both", "section": "column"}.get(kind))
    with shown(w, doc):
        doc.ClearSelection2(True)
        if kind == "projected":
            doc.Extension.SelectByID2(parent.GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
            v = drw.CreateUnfoldedViewAt3(x, y, 0, False)
        elif kind == "model":
            model = opt.get("--model") or (T(parent.ReferencedDocument, "IModelDoc2").GetPathName()
                                           if parent is not None and parent.ReferencedDocument is not None else None)
            if not model:
                raise ValueError("a model view needs --model PATH (or --of a view of the model)")
            v = drw.CreateDrawViewFromModelView3(os.path.abspath(model), opt.get("--orientation", "*Isometric"),
                                                 x, y, 0)
        elif kind == "section":
            used = {n.replace("Section View ", "").replace("Detail View ", "").split("-")[0].strip()
                    for n in names}
            label = opt.get("--label") or next(ch for ch in "ABCDEFGHJKLMNPRSTUVWXYZ" if ch not in used)
            v = drawings._section(w.sw, doc, drw, parent, cx, cy, pw, x, y, label)
        else:
            drw.ActivateView(parent.GetName2())
            c0, c1 = _to_view_sketch(w.sw, parent, [(cx, cy), (cx + radius, cy)])
            rs = math.dist(c0[:2], c1[:2])
            doc.ClearSelection2(True)
            circ = doc.SketchManager.CreateCircleByRadius(c0[0], c0[1], 0, rs)
            if circ is None:
                raise RuntimeError("detail circle not drawn")
            doc.ClearSelection2(True)
            T(circ, "ISketchSegment").Select4(False, None)
            a, b = parent.ScaleRatio
            v = drw.CreateDetailViewAt4(x, y, 0, k("swDetViewSTANDARD", 0), 2 * a, b, opt.get("--label", ""),
                                        k("swDetCircleCIRCLE", 1), True, False, False, 5)
        doc.ClearSelection2(True)
        if v is None:
            raise RuntimeError(f"SolidWorks did not create the {kind} view at ({x * MM:.0f}, {y * MM:.0f}) mm")
        v = T(v, "IView")
        if "--scale" in opt:
            import pythoncom
            from win32com.client import VARIANT
            a, _, b = opt["--scale"].partition(":")
            v.UseSheetScale = False
            v.ScaleRatio = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(a), float(b or 1)])
            if abs(v.ScaleDecimal - float(a) / float(b or 1)) > 1e-9:
                v.ScaleDecimal = float(a) / float(b or 1)
        doc.EditRebuild3()
    a, b = v.ScaleRatio
    ol = v.GetOutline()
    W, H = _sheet_size(drw)
    return {"doc": doc.GetTitle(), "view": v.GetName2(), "kind": kind, "of": parent.GetName2() if parent else None,
            "scale": f"{a:g}:{b:g}", "center_mm": [round((ol[0] + ol[2]) / 2 * MM), round((ol[1] + ol[3]) / 2 * MM)],
            "size_mm": [round((ol[2] - ol[0]) * MM), round((ol[3] - ol[1]) * MM)],
            "on_sheet": ol[0] >= 0 and ol[1] >= 0 and ol[2] <= W and ol[3] <= H,
            "overlaps": [x_.GetName2() for x_ in drawings.views_of(drw) if x_.GetName2() != v.GetName2() and not (
                ol[2] <= x_.GetOutline()[0] or ol[0] >= x_.GetOutline()[2] or ol[3] <= x_.GetOutline()[1]
                or ol[1] >= x_.GetOutline()[3])],
            "views": [x_.GetName2() for x_ in drawings.views_of(drw)], "saved": False}


def dimension_view(w, args):
    """Import the model's dimensions into one view (--view) or all views, remove repeats, auto-arrange each view and
    move diameter / radius texts clear of the view (drawings._dedupe / _tidy_radial). Answers with the dimensions
    per view before / after and the dangling ones."""
    import drawings
    doc, rest = w.target(args)
    need(doc, "drawing", "dimension_view")
    _pos, opt, fl = parse(rest, flags=("--no-tidy",), options=("--view",))
    drw = T(doc, "IDrawingDoc")
    views = drawings.views_of(drw)
    if "--view" in opt:
        views = [v for v in views if v.GetName2() == opt["--view"]]
        if not views:
            raise KeyError(f"no view {opt['--view']!r} on the current sheet")
    before = {v.GetName2(): len(drawings.dims_of(v)) for v in drawings.views_of(drw)}
    types = k("swInsertDimensions", 8) | k("swInsertDimensionsMarkedForDrawing", 32768) | \
        k("swInsertHoleWizardProfileDimensions", 65536) | k("swInsertHoleWizardLocationDimensions", 131072)
    removed = 0
    with shown(w, doc):
        for _ in range(2):                    # the import is not reliable on the first call (drawings.make_drawing)
            doc.ForceRebuild3(False)
            doc.ClearSelection2(True)
            if "--view" in opt:
                doc.Extension.SelectByID2(views[0].GetName2(), "DRAWINGVIEW", 0, 0, 0, False, 0, None, 0)
            drw.InsertModelAnnotations3(k("swImportModelItemsFromEntireModel", 0), types, "--view" not in opt, False,
                                        False, True)
            doc.ClearSelection2(True)
            removed += drawings._dedupe(doc, drw)
            if sum(len(drawings.dims_of(v)) for v in views) > sum(before[v.GetName2()] for v in views):
                break
        if "--no-tidy" not in fl:
            for v in views:
                dds = v.GetDisplayDimensions() or ()
                if len(dds) >= 2:
                    drw.ActivateView(v.GetName2())
                    doc.ClearSelection2(True)
                    if sum(drawings._pick(doc, T(T(dd, "IDisplayDimension").GetAnnotation(), "IAnnotation"))
                           for dd in dds) >= 2:
                        try:
                            doc.Extension.AlignDimensions(k("swAlignDimensionType_AutoArrange", 0), 0.006)
                        except Exception:
                            pass
                drawings._tidy_radial(v)
            doc.ClearSelection2(True)
        doc.EditRebuild3()
    W, H = _sheet_size(drw)
    rows = []
    for v in drawings.views_of(drw):
        d = drawings.dims_of(v)
        rows.append({"view": v.GetName2(), "before": before.get(v.GetName2(), 0), "after": len(d),
                     "dangling": sum(1 for x in d if x[1]),
                     "off_sheet": sum(1 for x in d if not (0 <= x[2][0] <= W and 0 <= x[2][1] <= H))})
    return {"doc": doc.GetTitle(), "views": rows, "added": sum(r["after"] - r["before"] for r in rows),
            "repeats_removed": removed, "dangling": sum(r["dangling"] for r in rows),
            "off_sheet": sum(r["off_sheet"] for r in rows), "saved": False}


# the revision table is a Pro feature (PLANS.md, advanced drawings): pro/drawings/revision.py


# ---------------------------------------------------------------- hole
CLEARANCE = {"M2": 2.4, "M2.5": 2.9, "M3": 3.4, "M4": 4.5, "M5": 5.5, "M6": 6.6, "M8": 9.0, "M10": 11.0, "M12": 13.5,
             "M14": 15.5, "M16": 17.5, "M20": 22.0, "M24": 26.0}             # ISO 273 normal
TAP_DRILL = {"M2": 1.6, "M2.5": 2.05, "M3": 2.5, "M4": 3.3, "M5": 4.2, "M6": 5.0, "M8": 6.8, "M10": 8.5, "M12": 10.2,
             "M14": 12.0, "M16": 14.0, "M20": 17.5, "M24": 21.0}


def hole(w, args):
    """Hole Wizard holes (ISO clearance / tapped / drilled) on a face, at one or more points on it (mm, part
    coordinates; the first point picks the face). Through all, or --depth (driven by a new global with --var)."""
    doc, rest = w.target(args)
    need(doc, "part", "hole")
    pos, opt, _fl = parse(rest, options=("--at", "--type", "--depth", "--diameter", "--name", "--var"))
    with shown(w, doc):
        return _hole(w, doc, pos, opt)


def _hole(w, doc, pos, opt):
    import math
    size = pos[0].upper().replace(" ", "")
    kind = opt.get("--type", "clearance")
    pts = [[float(v) / MM for v in p.split(",")] for p in opt["--at"].split(";") if p.strip()]
    if not pts or any(len(p) != 3 for p in pts):
        raise ValueError("--at X,Y,Z[;X,Y,Z...] in mm")
    table = {"clearance": CLEARANCE, "tap": TAP_DRILL, "drill": {}}[kind]
    if "--diameter" in opt:
        dia = float(opt["--diameter"])
    elif size in table:
        dia = table[size]
    else:
        try:
            dia = float(size.lstrip("ØD"))
        except ValueError:
            raise ValueError(f"unknown size {size} for a {kind} hole: pass --diameter MM") from None
    gen, fast = {"clearance": (k("swWzdHole", 0), k("swStandardISOScrewClearances", 144)),
                 "drill": (k("swWzdHole", 0), k("swStandardISODrillSizes", 143)),
                 "tap": (k("swWzdTap", 2), k("swStandardISOTappedHole", 147))}[kind]
    depth = float(opt["--depth"]) if "--depth" in opt else None
    vol0 = (mass_props(doc) or {}).get("volume_mm3")
    doc.ClearSelection2(True)
    if not doc.Extension.SelectByID2("", "FACE", pts[0][0], pts[0][1], pts[0][2], False, 0, None, 0):
        raise RuntimeError(f"no face at {[round(v * MM, 3) for v in pts[0]]} mm")
    end = k("swEndCondBlind", 0) if depth else k("swEndCondThroughAll", 1)
    if kind == "tap":   # live 2026-12-09 (2025): Value1 = thread depth, Value3 = near countersink angle, Value6 =
        # drill angle; zeros there gave a 50.8 mm thread and a rebuild error
        major = float(size.lstrip("M")) if size.startswith("M") else dia
        thread = 0.8 * depth if depth else 2 * major
        vals = [thread / MM, 0, math.radians(90), 0, 0, math.radians(118)] + [0] * 6
    else:
        vals = [math.radians(118)] + [0] * 11
    f = doc.FeatureManager.HoleWizard5(gen, k("swStandardISO", 8), fast, size if kind != "drill" else f"{dia:g}", end,
                                       dia / MM, (depth or 10) / MM, 0, *vals, "", False, True, True, True, True, False)
    doc.ClearSelection2(True)
    if f is None:
        raise RuntimeError(f"Hole Wizard returned nothing ({kind} {size}, diameter {dia} mm)")
    f = T(f, "IFeature")
    existing = {x["name"] for x in w.features(doc, 100000)}
    name = opt.get("--name") or next(f"HOLE{i}" for i in range(1, 999) if f"HOLE{i}" not in existing)
    f.Name = name
    pos_sk, sub = None, f.GetFirstSubFeature()
    while sub is not None:
        sub = T(sub, "IFeature")
        if sub.GetTypeName2() in ("ProfileFeature", "3DProfileFeature"):
            sk = T(sub.GetSpecificFeature2(), "ISketch")
            if (sk.GetSketchPoints2() or ()) and not (sk.GetSketchSegments() or ()):
                pos_sk = sub
                break
        sub = sub.GetNextSubFeature()
    r = {"feature": name, "type": kind, "size": size, "diameter_mm": dia, "depth_mm": depth or "through all"}
    if pos_sk is not None:
        pos_sk.Name = f"SK_{name}_POS"
        if len(pts) > 1:
            import pythoncom
            from win32com.client import VARIANT
            doc.ClearSelection2(True)
            pos_sk.Select2(False, 0)
            doc.EditSketch()
            sk = T(doc.SketchManager.ActiveSketch, "ISketch")
            mu = T(w.sw.GetMathUtility(), "IMathUtility")
            tr = T(sk.ModelToSketchTransform, "IMathTransform")
            doc.SketchManager.AddToDB = True
            for p in pts[1:]:
                mp = T(mu.CreatePoint(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, p)), "IMathPoint")
                q = T(mp.MultiplyTransform(tr), "IMathPoint").ArrayData
                doc.SketchManager.CreatePoint(q[0], q[1], 0)
            doc.SketchManager.AddToDB = False
            doc.ClearSelection2(True)
            doc.SketchManager.InsertSketch(True)
        r["holes"] = len(T(pos_sk.GetSpecificFeature2(), "ISketch").GetSketchPoints2() or ())
    if depth and opt.get("--var"):
        try:
            got = _link_globals(doc, f, [(opt["--var"], depth, depth / MM)])
            r["global"] = opt["--var"] if got else None
            if not got:
                r["global_error"] = "the depth dimension was not found on the hole"
        except Exception as e:
            r["global_error"] = f"{type(e).__name__}: {e}"[:200]
    doc.ForceRebuild3(False)
    vol1 = (mass_props(doc) or {}).get("volume_mm3")
    r.update(points_mm=[[round(v * MM, 3) for v in p] for p in pts],
             volume_removed_mm3=round(vol0 - vol1, 3) if vol0 is not None and vol1 is not None else None,
             rebuild_errors=w.errors(doc), saved=False)
    return r
