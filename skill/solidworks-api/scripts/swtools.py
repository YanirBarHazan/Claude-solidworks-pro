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
