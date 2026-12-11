"""Warm SolidWorks worker for the Claude panel: one long-lived Python process that keeps the SolidWorks COM
connection and the skill's modules loaded, so each command costs milliseconds instead of ~2 s of start-up.
Started by swpanel_taskpane.py; commands come from swx.py over 127.0.0.1 (token in the panel folder).

Commands: contracts/worker_commands.json (ping, card, info, set, fillet, save, snapshot, run, asm_check,
close, status, cancel). The
dispatch below accepts only those; status and cancel are answered at once by a reader thread, also while a command
runs (swctl.py: stop, timeout, progress); tests/test_contracts.py keeps this file, swx.py, the MCP server and the tab's prompt in step with it.
"""
import contextlib
import hmac
import io
import itertools
import json
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
import traceback

PANEL = os.path.join(os.path.expanduser("~"), ".solidworks-api", "swpanel")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("SW_OUT", os.path.join(PANEL, "scratch"))
os.environ.setdefault("SW_REQUIRE_REV", "")   # any version unless the user locked one (setup.md)
os.environ["SW_DAYLOG_MODE"] = "worker"   # day log: one line per changing command (serve), not per process
os.environ["SW_FAST"] = "0"   # long-lived: fast mode only around each command (serve), never for the whole session
import pythoncom  # noqa: E402
import contract  # noqa: E402
import daylog  # noqa: E402
import sw_common as c  # noqa: E402
import swcad  # noqa: E402
import scriptcheck  # noqa: E402
import swctl  # noqa: E402
import swauto  # noqa: E402
from sw_common import T  # noqa: E402

MM = 1000.0
SEL = {1: "edge", 2: "face", 3: "vertex", 4: "plane", 5: "axis", 9: "sketch segment", 11: "sketch point",
       20: "component", 22: "feature", 25: "dimension", 31: "sketch"}
DOC_TYPES = {1: "part", 2: "assembly", 3: "drawing"}
# commands that change something go to the day log (read-only ones not); both come from the contract
LOGGED = {n for n, spec in contract.COMMANDS.items() if spec["changes_model"]}
RUN_TIMEOUT = float(os.environ.get("SW_RUN_TIMEOUT", "600")) or None   # seconds; a stuck script is stopped
CTL = None      # swctl.Control, set by serve()
REV = None      # SolidWorks revision, from the last ping
_ORDER = itertools.count()      # arrival order inside one priority
NO_CLOSE = re.compile(r"\b(CloseDoc|CloseAllDocuments|QuitDoc|close_out_docs)\s*\(")   # not in agents' scripts


def forget_user_modules(script_path):
    """The warm worker keeps every imported module. A script that imports its own helper (matelib.py next to it)
    got the OLD copy after the helper was edited (live 2026-12-10: a fix 'did nothing' until importlib.reload).
    Before each run, drop modules loaded from the script's folder or below it - never the skill's own."""
    root = os.path.normcase(os.path.dirname(os.path.abspath(script_path)))
    if root == os.path.normcase(HERE):
        return []
    gone = []
    for name, m in list(sys.modules.items()):
        f = getattr(m, "__file__", None)
        if f and os.path.normcase(os.path.abspath(f)).startswith(root + os.sep):
            sys.modules.pop(name, None)
            gone.append(name)
    return gone


def r3(v, k=MM):
    return [round(x * k, 4) for x in v]


class Worker:
    def __init__(self):
        self.sw = c.connect()
        try:        # a worker killed by the tab's watchdog mid-command leaves SolidWorks in "command" mode
            self.sw.CommandInProgress = False
        except Exception:
            pass

    def target(self, args):
        """--doc PATH: that document (opened hidden when it is not open, never made active); else the active one.
        -> (IModelDoc2, args without --doc PATH)."""
        args = list(args or [])
        if "--doc" not in args:
            return self.active(), args
        i = args.index("--doc")
        path = os.path.abspath(args[i + 1])
        rest = args[:i] + args[i + 2:]
        d = self.sw.GetOpenDocumentByName(path)
        if d is None:
            dtype = {".sldprt": 1, ".sldasm": 2, ".slddrw": 3}.get(os.path.splitext(path)[1].lower())
            if dtype is None:
                raise ValueError(f"--doc: not a SolidWorks file: {path}")
            self.sw.DocumentVisible(False, dtype)
            try:
                r = self.sw.OpenDoc6(path, dtype, 1, "", 0, 0)        # swOpenDocOptions_Silent
            finally:
                self.sw.DocumentVisible(True, dtype)
            d = r[0] if isinstance(r, tuple) else r
            if d is None:
                raise RuntimeError(f"--doc: cannot open {path}: {r[1:] if isinstance(r, tuple) else r}")
        return T(d, "IModelDoc2"), rest

    def active(self):
        d = self.sw.ActiveDoc
        if d is None:
            raise RuntimeError("no active document")
        return T(d, "IModelDoc2")

    # ---------- info ----------
    def selection(self, doc):
        sm = T(doc.SelectionManager, "ISelectionMgr")
        out = []
        for i in range(1, sm.GetSelectedObjectCount2(-1) + 1):
            t = sm.GetSelectedObjectType3(i, -1)
            o = sm.GetSelectedObject6(i, -1)
            it = {"type": SEL.get(t, t)}
            comp = None
            try:
                comp = sm.GetSelectedObjectsComponent4(i, -1)
                if comp is not None:
                    comp = T(comp, "IComponent2")
                    chain, p = [], comp
                    while p is not None:
                        chain.append(p.Name2.split("/")[-1])   # Name2 of a nested component is already a path
                        p = p.GetParent()
                        p = T(p, "IComponent2") if p is not None else None
                    it["component"] = "/".join(reversed(chain))
                    it["component_file"] = comp.GetPathName()
                    md = comp.GetModelDoc2()
                    if md is not None:            # the globals that drive the selected part (for set --selected)
                        it["component_globals"] = {e["eq"].split("=")[0].strip().strip('"'): e["value"]
                                                   for e in self.equations(T(md, "IModelDoc2")) if e["global"]}
                if t == 2:
                    f = T(o, "IFace2")
                    s = T(f.GetSurface(), "ISurface")
                    it["area_mm2"] = round(f.GetArea() * MM * MM, 3)
                    feat = f.GetFeature()
                    if feat is not None:
                        it["feature"] = T(feat, "IFeature").Name
                    if s.IsPlane():
                        pp = s.PlaneParams
                        it.update(surface="plane", normal=r3(pp[0:3], 1), point=r3(pp[3:6]))
                    elif s.IsCylinder():
                        cp = s.CylinderParams
                        it.update(surface="cylinder", origin=r3(cp[0:3]), axis=r3(cp[3:6], 1),
                                  radius=round(cp[6] * MM, 4), diameter=round(2 * cp[6] * MM, 4))
                    else:
                        it["surface"] = "other"
                elif t == 1:
                    e = T(o, "IEdge")
                    cv = T(e.GetCurve(), "ICurve")
                    prm = e.GetCurveParams2()
                    it["length"] = round(cv.GetLength3(prm[6], prm[7]) * MM, 4)
                    it["start"], it["end"] = r3(prm[0:3]), r3(prm[3:6])
                    if cv.IsCircle():
                        cp = cv.CircleParams
                        it.update(curve="circle", center=r3(cp[0:3]), axis=r3(cp[3:6], 1),
                                  radius=round(cp[6] * MM, 4), diameter=round(2 * cp[6] * MM, 4))
                    elif cv.IsLine():
                        it["curve"] = "line"
                elif t == 3:
                    it["point"] = r3(T(o, "IVertex").GetPoint())
                elif t in (22, 4, 5):
                    f = T(o, "IFeature")
                    it.update(name=f.Name, feature_type=f.GetTypeName2())
                elif t == 20:
                    cm = T(o, "IComponent2")
                    it.update(name=cm.Name2, file=cm.GetPathName())
                elif t == 9:
                    sg = T(o, "ISketchSegment")
                    kind = {0: "line", 1: "arc", 2: "ellipse", 3: "spline", 4: "text", 5: "parabola"}
                    it.update(segment=kind.get(sg.GetType(), sg.GetType()), length=round(sg.GetLength() * MM, 4),
                              sketch=T(sg.GetSketch(), "IFeature").Name)
                    if sg.GetType() == 1:
                        it["radius"] = round(T(o, "ISketchArc").GetRadius() * MM, 4)
                if comp is not None:
                    self.to_assembly(it, comp)
            except Exception as ex:     # report what could be read, never fail the whole info
                it["read_error"] = repr(ex)[:120]
            out.append(it)
        return out

    def to_assembly(self, it, comp):
        """Geometry read from a component is in the PART's coordinates; add the same in the open assembly's
        coordinates (component Transform2 = part -> top assembly, also through sub-assemblies)."""
        from win32com.client import VARIANT
        mu = T(self.sw.GetMathUtility(), "IMathUtility")
        xf = T(comp.Transform2, "IMathTransform")

        def arr(v):
            return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(x) for x in v])

        def pt(p_mm):
            m = T(mu.CreatePoint(arr([x / MM for x in p_mm])), "IMathPoint")
            return r3(T(m.MultiplyTransform(xf), "IMathPoint").ArrayData)

        def vec(v):
            m = T(mu.CreateVector(arr(v)), "IMathVector")
            return r3(T(m.MultiplyTransform(xf), "IMathVector").ArrayData, 1)
        a = {}
        for k in ("point", "origin", "center", "start", "end"):
            if k in it:
                a[k] = pt(it[k])
        for k in ("normal", "axis"):
            if k in it:
                a[k] = vec(it[k])
        if a:
            it["in_assembly"] = a
            it["frame"] = "part coordinates; in_assembly = top assembly coordinates"

    def equations(self, doc):
        eq = T(doc.GetEquationMgr(), "IEquationMgr")
        return [{"eq": eq.Equation(i), "value": round(eq.Value(i), 6), "global": bool(eq.GlobalVariable(i))}
                for i in range(eq.GetCount())]

    def features(self, doc, limit=80):
        out, f = [], doc.FirstFeature()
        skip = {"HistoryFolder", "SensorFolder", "DocsFolder", "DetailCabinet", "SurfaceBodyFolder",
                "SolidBodyFolder", "InkMarkupFolder", "EnvFolder", "CommentsFolder", "MaterialFolder",
                "OriginProfileFeature", "SelectionSetFolder", "FavoriteFolder", "BlockFolder", "EqnFolder"}
        while f is not None and len(out) < limit:
            f = T(f, "IFeature")
            tn = f.GetTypeName2()
            if tn not in skip:
                code, _warn = f.GetErrorCode2()
                row = {"name": f.Name, "type": tn}
                if code:
                    row["error"] = code
                if f.IsSuppressed():
                    row["suppressed"] = True
                out.append(row)
            f = f.GetNextFeature()
        return out

    def size(self, doc):
        if doc.GetType() != 1:
            return None
        bodies = T(doc, "IPartDoc").GetBodies2(0, True) or ()
        if not bodies:
            return {"bodies": 0}
        boxes = [T(b, "IBody2").GetBodyBox() for b in bodies]
        lo = [min(b[i] for b in boxes) for i in range(3)]
        hi = [max(b[i + 3] for b in boxes) for i in range(3)]
        vol = sum(T(b, "IBody2").GetMassProperties(1000)[3] for b in bodies)
        return {"bodies": len(bodies), "bbox_mm": r3([h - l for l, h in zip(lo, hi)]),
                "volume_mm3": round(vol * 1e9, 3)}

    def info(self, args):
        """info [--full]: document + selection with geometry + size; --full adds equations and the feature list
        (the model itself is summarised by `card`)."""
        doc, args = self.target(args)
        r = {"doc": doc.GetTitle(), "path": doc.GetPathName(), "kind": DOC_TYPES.get(doc.GetType()),
             "unsaved_changes": bool(doc.GetSaveFlag()),
             "config": doc.ConfigurationManager.ActiveConfiguration.Name,
             "selection": self.selection(doc), "size": self.size(doc)}
        if "--full" in (args or []):
            r.update(equations=self.equations(doc), features=self.features(doc))
        return r

    # ---------- card: compact model summary + changes since the last card of the same file ----------
    AUTO = ("Sketch", "Plane", "Axis", "Point", "Boss-Extrude", "Cut-Extrude", "Fillet", "Chamfer", "Coincident",
            "Distance", "Concentric", "Parallel", "Perpendicular", "LocalLPattern", "Mirror")
    PATTERN_TYPES = {"LocalLPattern", "LocalCirPattern", "LPattern", "CirPattern", "MirrorPattern",
                     "MirrorCompFeat", "DerivedLPattern", "TablePattern", "SketchPattern"}

    def state(self, doc):
        """Everything the card shows, as plain data (also what the next card is compared against)."""
        st = {"kind": DOC_TYPES.get(doc.GetType()), "globals": {}, "eqs": [], "feats": [], "patterns": [],
              "configs": list(doc.GetConfigurationNames() or ()), "comps": {}, "suppressed": 0, "mates": 0,
              "mate_errors": 0, "errors": []}
        for e in self.equations(doc):
            name = e["eq"].split("=")[0].strip().strip('"')
            if e["global"]:
                st["globals"][name] = e["value"]
            else:
                st["eqs"].append(e["eq"].replace(" ", ""))
        f = doc.FirstFeature()
        while f is not None:
            f = T(f, "IFeature")
            tn, nm = f.GetTypeName2(), f.Name
            if tn == "MateGroup":
                s = f.GetFirstSubFeature()
                while s is not None:
                    s = T(s, "IFeature")
                    st["mates"] += 1
                    if s.GetErrorCode2()[0]:
                        st["mate_errors"] += 1
                    s = s.GetNextSubFeature()
            elif tn in self.PATTERN_TYPES:
                st["patterns"].append(nm)
            code = f.GetErrorCode2()[0]
            if code and not (nm == "Equations" and code == 51):
                st["errors"].append(f"{nm}:{code}")
            if tn not in ("HistoryFolder", "SensorFolder", "DocsFolder", "DetailCabinet", "SurfaceBodyFolder",
                          "SolidBodyFolder", "InkMarkupFolder", "EnvFolder", "CommentsFolder", "MaterialFolder",
                          "OriginProfileFeature", "SelectionSetFolder", "FavoriteFolder", "BlockFolder", "EqnFolder",
                          "MateGroup", "Reference", "RefPlane" if nm in ("Front Plane", "Top Plane", "Right Plane")
                          else "-"):
                st["feats"].append(f"{nm}({tn})" + ("[s]" if f.IsSuppressed() else ""))
            f = f.GetNextFeature()
        if doc.GetType() == 2:
            for cm in T(doc, "IAssemblyDoc").GetComponents(True) or ():
                cm = T(cm, "IComponent2")
                k = os.path.basename(cm.GetPathName())
                st["comps"][k] = st["comps"].get(k, 0) + 1
                if cm.GetSuppression2() == 0:     # swComponentSuppressed; IsSuppressed() lies after a silent open (note 27)
                    st["suppressed"] += 1
            st["feats"] = [x for x in st["feats"] if "(Reference)" not in x]
        sz = self.size(doc)
        if sz:
            st["size"] = sz
        else:
            b = T(doc, "IAssemblyDoc").GetBox(0) if doc.GetType() == 2 else None
            if b:
                st["size"] = {"bbox_mm": r3([b[3] - b[0], b[4] - b[1], b[5] - b[2]])}
        return st

    @staticmethod
    def delta(old, new):
        out = []
        for k in sorted(set(old["globals"]) | set(new["globals"])):
            a, b = old["globals"].get(k), new["globals"].get(k)
            if a != b:
                out.append(f"{k} {a} -> {b}" if a is not None and b is not None else f"{'+' if b is not None else '-'}{k}")
        fo, fn = set(old["feats"]), set(new["feats"])
        out += [f"+{x}" for x in sorted(fn - fo)[:15]] + [f"-{x}" for x in sorted(fo - fn)[:15]]
        eo, en = set(old["eqs"]), set(new["eqs"])
        out += [f"+eq {x}" for x in sorted(en - eo)[:10]] + [f"-eq {x}" for x in sorted(eo - en)[:10]]
        for k in sorted(set(old["comps"]) | set(new["comps"])):
            a, b = old["comps"].get(k, 0), new["comps"].get(k, 0)
            if a != b:
                out.append(f"{k} x{a} -> x{b}")
        if old["configs"] != new["configs"]:
            out.append(f"configs {old['configs']} -> {new['configs']}")
        for k in ("mates", "mate_errors", "suppressed"):
            if old.get(k) != new.get(k):
                out.append(f"{k} {old.get(k)} -> {new.get(k)}")
        if old.get("size") != new.get("size"):
            out.append(f"size {old.get('size')} -> {new.get('size')}")
        return out

    def card(self, args):
        """card [--full]: compact model summary; after the first time also what changed since the last card."""
        import hashlib
        doc, args = self.target(args)
        path = doc.GetPathName() or doc.GetTitle()
        cdir = os.path.join(os.path.dirname(PANEL), "cards")
        os.makedirs(cdir, exist_ok=True)
        cf = os.path.join(cdir, hashlib.sha1(path.lower().encode("utf-8")).hexdigest()[:16] + ".json")
        st = self.state(doc)
        old = None
        if os.path.exists(cf):
            with open(cf, encoding="utf-8") as fh:
                old = json.load(fh)
        lim = 10 ** 6 if "--full" in args else 40
        L = [f"CARD {doc.GetTitle()} ({st['kind']}) config={doc.ConfigurationManager.ActiveConfiguration.Name}"
             f" of {st['configs']} unsaved={'yes' if doc.GetSaveFlag() else 'no'}",
             f"path {path}"]
        if st["globals"]:
            L.append("globals: " + ", ".join(f"{k}={v:g}" for k, v in list(st["globals"].items())[:lim]))
        if st["eqs"]:
            groups = {}                      # right-hand side -> driven dimensions (142 lines -> a few)
            for e in st["eqs"]:
                lhs, _, rhs = e.partition("=")
                groups.setdefault(rhs, []).append(lhs.strip('"'))
            items = sorted(groups.items(), key=lambda kv: -len(kv[1]))
            L.append(f"driven dimensions ({len(st['eqs'])}): " + "; ".join(
                f"{rhs} -> {len(ls)}x ({', '.join(ls[:3])}{', ...' if len(ls) > 3 else ''})"
                for rhs, ls in items[:min(lim, 12)]) + (f"; +{len(items) - 12} more" if len(items) > 12 and lim == 40 else ""))
        if st["comps"]:
            top = sorted(st["comps"].items(), key=lambda kv: -kv[1])
            L.append(f"top-level components {sum(st['comps'].values())} (suppressed {st['suppressed']}): "
                     + ", ".join(f"{k} x{v}" for k, v in top[:min(lim, 20)])
                     + (f" +{len(top) - 20} files" if len(top) > 20 and lim == 40 else ""))
            L.append(f"mates {st['mates']} (errors {st['mate_errors']}); patterns: {', '.join(st['patterns']) or '-'}")
        named = [x for x in st["feats"] if not x.split("(")[0].rstrip("0123456789").startswith(self.AUTO)
                 or "[s]" in x]
        auto = len(st["feats"]) - len(named)
        L.append(f"features {len(st['feats'])} ({auto} auto-named): " + " ".join(named[:lim])
                 + (f" +{len(named) - lim} more (--full)" if len(named) > lim else ""))
        if st.get("size"):
            L.append("size " + ", ".join(f"{k} {v}" for k, v in st["size"].items()))
        if st["errors"]:
            L.append("REBUILD ERRORS: " + ", ".join(st["errors"][:20]))
        if old is None:
            L.append("first card of this file")
        else:
            d = self.delta(old["state"], st)
            L.append(f"changes since {old['time']}: " + ("; ".join(d) if d else "none"))
        with open(cf + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({"path": path, "time": time.strftime("%Y-%m-%d %H:%M"), "state": st}, fh, ensure_ascii=False)
        os.replace(cf + ".tmp", cf)
        print("\n".join(L))
        return None

    # ---------- set ----------
    def errors(self, doc):
        bad, f = [], doc.FirstFeature()
        while f is not None:
            f = T(f, "IFeature")
            code, _w = f.GetErrorCode2()
            if code and not (f.Name == "Equations" and code == 51):
                bad.append([f.Name, code])
            f = f.GetNextFeature()
        return bad

    def set(self, args):
        top, args = self.target(args)
        target = top
        if "--selected" in args:
            args = [a for a in args if a != "--selected"]
            sm = T(top.SelectionManager, "ISelectionMgr")
            comp = sm.GetSelectedObjectsComponent4(1, -1) if sm.GetSelectedObjectCount2(-1) else None
            if comp is None:
                raise RuntimeError("--selected: nothing selected inside a component")
            target = T(T(comp, "IComponent2").GetModelDoc2(), "IModelDoc2")
        if target is not top:
            # 2019: an equation change inside a component is silently ignored unless its document is active
            # (asmtools.edit_component_equation); the top document is re-activated in the finally below
            self.sw.ActivateDoc3(target.GetTitle(), False, 0, 0)
        hidden = not target.Visible     # a background agent's part (--doc): its equation manager ignores changes
        user = c.active_title(self.sw) if hidden else None      # while hidden, so show it for the moment
        if hidden:
            target.Visible = True
        try:
            return self._set(top, target, args)
        finally:
            if hidden:
                c.hide_for_background(self.sw, target, user)
            if target is not top:
                self.sw.ActivateDoc3(top.GetTitle(), False, 0, 0)
                top.ForceRebuild3(False)

    def _set(self, top, target, args):
        eq = T(target.GetEquationMgr(), "IEquationMgr")
        names = {}
        for i in range(eq.GetCount()):
            if eq.GlobalVariable(i):
                names[eq.Equation(i).split("=")[0].strip().strip('"')] = i
        before = self.size(target)
        changed = []
        for a in args:
            name, _, val = a.partition("=")
            name, val = name.strip(), val.strip()
            if name not in names:
                raise KeyError(f"{name} is not a global variable of {target.GetTitle()}; globals: {sorted(names)}")
            i = names[name]
            old = eq.Value(i)
            eq.SetEquation(i, f'"{name}" = {val}')
            changed.append([name, round(old, 6), val])
        eq.EvaluateAll()
        if target is not top:
            target.EditRebuild3()
        else:
            target.ForceRebuild3(False)
        for row in changed:
            row.append(round(eq.Value(names[row[0]]), 6))
        return {"doc": target.GetTitle(), "changed": [{"name": n, "old": o, "expr": e, "new": v}
                                                      for n, o, e, v in changed],
                "rebuild_errors": self.errors(target), "size_before": before, "size_after": self.size(target),
                "top_errors": self.errors(top) if target is not top else None, "saved": False}

    # ---------- assembly check (read-only) ----------
    def asm_check(self, args):
        """How an assembly is held (fixed / mated / floating, every sub-assembly once), its mate errors and, with
        --interference, every interfering pair. Read-only: the library's live-tested checks (asmtools)."""
        doc, rest = self.target(args)
        if doc.GetType() != 2:
            raise RuntimeError(f"asm_check: {doc.GetTitle()} is not an assembly")
        import asmtools
        full = "--full" in rest
        cut = (lambda xs: list(xs)) if full else (lambda xs: list(xs)[:10])
        held = asmtools.check_held(doc, log=False, raise_on_fail=False)
        out = {"doc": doc.GetTitle(), "held_ok": all(h.get("ok", True) for h in held), "assemblies": []}
        for h in held:
            if "skipped" in h:
                out["assemblies"].append(h)
                continue
            row = {"name": h["name"], "ok": h["ok"], "mated": h["mated"],
                   "fixed": len(h["fixed"]), "fixed_names": cut(h["fixed"]),
                   "floating": len(h["floating"]), "floating_names": cut(h["floating"]),
                   "sub_assemblies": h["subs"]}
            if "why" in h:
                row["why"] = h["why"]
            out["assemblies"].append(row)
        if not full and len(out["assemblies"]) > 15:       # the failing ones first
            out["assemblies_not_shown"] = len(out["assemblies"]) - 15
            bad = [a for a in out["assemblies"] if not a.get("ok", True)]
            out["assemblies"] = (bad + [a for a in out["assemblies"] if a.get("ok", True)])[:15]
        out["mate_errors"] = [{"mate": n, "error": c, "warning": w} for n, c, w in asmtools.mate_errors(doc)]
        if "--interference" in rest:
            pairs = {}
            was_clean = not doc.GetSaveFlag()
            for names, vol in asmtools.interferences(T(doc, "IAssemblyDoc")):
                pairs[names] = pairs.get(names, 0.0) + vol      # one pair can touch in several places
            rows = sorted(({"components": sorted(n), "mm3": round(v, 3)} for n, v in pairs.items()),
                          key=lambda r: -r["mm3"])
            out["interference"] = {"pairs": len(rows), "rows": rows if full else rows[:30]}
            if was_clean and doc.GetSaveFlag():     # live 2026-12-08 (SW 2025): the manager's Done() sets the flag
                out["note"] = ("SolidWorks now marks the assembly as changed (its interference tool does that); "
                               "nothing in it changed - closing without saving is safe")
        else:
            out["interference"] = "not checked: add --interference (can take minutes on a big assembly)"
        if "--motion" in rest:
            spec = rest[rest.index("--motion") + 1]
            driver, follow = asmtools.parse_motion(spec)
            o = self._opts(rest, ("--axis", "--angles", "--center"))
            axis = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}.get(o.get("--axis", "z").lower())
            if axis is None:
                axis = tuple(float(v) for v in o["--axis"].split(","))
            angles = tuple(float(v) for v in o.get("--angles", "15,40").split(","))
            center = tuple(float(v) for v in o.get("--center", "0,0,0").split(","))
            out["motion"] = asmtools.motion_check(self.sw, doc, driver, follow, axis=axis, center_mm=center,
                                                  angles=angles, interference="--interference" in rest)
        else:
            out["motion"] = ("not checked: a mechanism is done only after --motion DRIVER:FOLLOWER=RATIO,... "
                             "shows the parts turn as designed")
        if "--travel" in rest:               # PART:AXIS:MIN:MAX[:slide|turn] - reaches both ends, stops, clears
            t = asmtools.parse_travel(rest[rest.index("--travel") + 1])
            o = self._opts(rest, ("--center",))
            out["travel"] = asmtools.travel_check(
                self.sw, doc, t["part"], t["axis"], t["range"], kind=t["kind"],
                center_mm=tuple(float(v) for v in o.get("--center", "0,0,0").split(",")),
                interference="--interference" in rest)
        return out

    # ---- one-line inspect / action commands on an assembly (asmtools: comp_report / add_mate / ...)
    def _asm(self, args, cmd):
        doc, rest = self.target(args)
        if doc.GetType() != 2:
            raise RuntimeError(f"{cmd}: {doc.GetTitle()} is not an assembly - open or pass (--doc) the assembly")
        return doc, rest

    @staticmethod
    def _positional(rest, n):
        out, i = [], 0
        while i < len(rest) and len(out) < n:
            if rest[i].startswith("--"):
                i += 1 if rest[i] in ("--flip", "--full") else 2
                continue
            out.append(rest[i])
            i += 1
        return out

    def comp(self, args):
        """One component, everything needed to fix how it sits: origin, axes, box, mates, cylinder axes."""
        doc, rest = self._asm(args, "comp")
        import asmtools
        return asmtools.comp_report(doc, self._positional(rest, 1)[0], full="--full" in rest)

    def mate(self, args):
        """KIND REF_A REF_B: one mate, then its error code and how far each component moved."""
        doc, rest = self._asm(args, "mate")
        import asmtools
        kind, a, b = self._positional(rest, 3)
        o = self._opts(rest, ("--dist", "--align", "--min", "--max"))
        lo_hi = (float(o["--min"]), float(o["--max"])) if "--min" in o and "--max" in o else None
        return asmtools.add_mate(doc, kind, a, b, dist_mm=float(o.get("--dist", 0)), flip="--flip" in rest,
                                 align=o.get("--align"), lo_hi=lo_hi)

    def move(self, args):
        """NAME --to x,y,z | --by dx,dy,dz [--rot x|y|z:deg]: where the component ended after the rebuild."""
        doc, rest = self._asm(args, "move")
        import asmtools
        o = self._opts(rest, ("--to", "--by", "--rot"))
        rot = None
        if "--rot" in o:
            ax, deg = o["--rot"].split(":")
            rot = (ax.strip().lower(), float(deg))
        return asmtools.move_component(self.sw, doc, self._positional(rest, 1)[0],
                                       to_mm=asmtools.parse_xyz(o["--to"]) if "--to" in o else None,
                                       by_mm=asmtools.parse_xyz(o["--by"]) if "--by" in o else None, rot=rot)

    def measure(self, args):
        """REF_A REF_B: distance / angle (mm, deg)."""
        doc, rest = self._asm(args, "measure")
        import asmtools
        a, b = self._positional(rest, 2)
        return asmtools.measure(doc, a, b)

    def unmate(self, args):
        """MATE_NAME: delete that mate."""
        doc, rest = self._asm(args, "unmate")
        import asmtools
        return asmtools.delete_mate(doc, self._positional(rest, 1)[0])

    def _moves(self, path, acc):
        """The plan's screw drives and travel limits, measured (asmtools.linear_check / travel_check). Each part is
        put back where it was. -> {"linear": [...], "travel": [...]}; an error is that item's problem, not a crash."""
        mo = acc.get("motion") if isinstance(acc.get("motion"), dict) else {}
        if not mo.get("linear") and not isinstance(acc.get("travel"), list):
            return {}
        import asmtools
        doc, _ = self.target(["--doc", path])
        designed = tuple((acc.get("interference") or {}).get("designed", []))
        out = {"linear": [], "travel": []}
        for ln in mo.get("linear") or []:
            try:
                out["linear"].append(asmtools.linear_check(
                    self.sw, doc, ln["driver"], ln["follower"], float(ln["mm_per_turn"]),
                    asmtools.axis_of(ln["axis"]), tuple(ln.get("center_mm", (0, 0, 0))),
                    slide_axis=asmtools.axis_of(ln["slide_axis"]) if ln.get("slide_axis") else None))
            except Exception as e:
                out["linear"].append({"ok": False, "problems": [f"{ln.get('driver')}: {e!r}"[:200]]})
        tr = acc.get("travel")
        for t in tr if isinstance(tr, list) else []:
            try:
                out["travel"].append(asmtools.travel_check(
                    self.sw, doc, t["part"], asmtools.axis_of(t["axis"]), tuple(float(v) for v in t["range"]),
                    kind=t.get("kind", "slide"), center_mm=tuple(t.get("center_mm", (0, 0, 0))),
                    interference="interference" in acc, designed=designed))
            except Exception as e:
                out["travel"].append({"ok": False, "problems": [f"{t.get('part')}: {e!r}"[:200]]})
        return out

    # ---------- acceptance gate (read-only) ----------
    def gate(self, args):
        """gate --plan PLAN.json [--only NAME|assembly] [--lang he|en]: every part and the assembly of a build plan
        measured and judged against its accept values (buildplan.py). Missing files fail; checks that did not run
        are 'not checked'."""
        import buildplan
        o = self._opts(args, ("--plan", "--only", "--lang"))
        if not o.get("--plan"):
            raise ValueError("gate: --plan PLAN.json")
        plan = buildplan.load(o["--plan"])
        only, lang = o.get("--only"), o.get("--lang", "he")
        rows = []
        parts = plan.get("parts") or {}
        for k, (name, p) in enumerate(parts.items()):
            if only and only != name:
                continue
            swctl.step(f"measuring {name}", k + 1, len(parts))
            path = buildplan.path_of(plan, p.get("file", ""), p.get("agent"))
            if not os.path.exists(path):
                rows += buildplan.judge_part(name, p.get("accept") or {}, None, None)
                continue
            doc, _ = self.target(["--doc", path])
            rows += buildplan.judge_part(name, p.get("accept") or {}, self.size(doc) or {}, self.errors(doc))
        asm = plan.get("assembly")
        if asm and only in (None, "assembly"):
            path = buildplan.path_of(plan, asm.get("file", ""), asm.get("agent"))
            acc = asm.get("accept") or {}
            if not os.path.exists(path):
                rows += buildplan.judge_assembly(acc, None)
            else:
                a = ["--doc", path]
                if "interference" in acc:
                    a.append("--interference")
                mo = acc.get("motion")
                if mo and mo.get("spec"):
                    a += ["--motion", mo["spec"], "--axis", str(mo.get("axis", "z")),
                          "--angles", ",".join(str(x) for x in mo.get("angles", (15, 40))),
                          "--center", ",".join(str(x) for x in mo.get("center_mm", (0, 0, 0)))]
                res = self.asm_check(a)
                res.update(self._moves(path, acc))
                rows += buildplan.judge_assembly(acc, res)
        if only is None:
            rows = buildplan.judge_expect(plan, rows) + rows
        return {"verdict": buildplan.verdict(rows), "rows": rows, "card": buildplan.card(rows, lang),
                "problems": buildplan.validate(plan)}

    # ---------- pre-release check and BOM (read-only) ----------
    @staticmethod
    def _opts(rest, names):
        out = {}
        for n in names:
            if n in rest:
                out[n] = rest[rest.index(n) + 1]
        return out

    def release_check(self, args):
        """One result card for a part or an assembly (releasecheck.py): saved, rebuild, files, material, properties,
        duplicate part numbers, mates, held, interference, sketches. Read-only."""
        doc, rest = self.target(args)
        import releasecheck
        o = self._opts(rest, ("--props", "--out", "--lang"))
        lang = o.get("--lang", "he")
        res = releasecheck.run(self.sw, doc, releasecheck.parse_props(o.get("--props", "PartNo,Description")),
                               interference="--quick" not in rest, lang=lang, step=swctl.step)
        if o.get("--out"):
            res["report"] = releasecheck.write_report(res, o["--out"], lang)
        return res

    def bom(self, args):
        """Bill of materials of an assembly to .xlsx (bom.py). Read-only on the model."""
        doc, rest = self.target(args)
        import bom
        o = self._opts(rest, ("--out", "--props", "--lang"))
        swctl.step("reading the assembly tree", 1, 2)
        res = bom.export(self.sw, doc, o.get("--out"), (o.get("--props") or "").split(","), o.get("--lang", "he"))
        swctl.step("Excel written", 2, 2)
        return res

    # ---------- fillet ----------
    def link_new_global(self, doc, feat, var, value):
        """Drive the feature's first dimension by a new global variable (as the skill does for its own parts)."""
        eq = T(doc.GetEquationMgr(), "IEquationMgr")
        d = feat.GetFirstDisplayDimension()
        dim = T(T(d, "IDisplayDimension").GetDimension2(0), "IDimension")
        dname = "@".join(dim.FullName.split("@")[:2])
        if eq.Add2(-1, f'"{var}"= {value}', False) < 0 or eq.Add2(-1, f'"{dname}" = "{var}"', False) < 0:
            raise RuntimeError(f"could not add equations for {var} / {dname}")
        eq.EvaluateAll()
        return dname

    def fillet(self, args):
        """fillet R [--edges selected|x|y|z] [--name NAME] [--var VAR]
        x|y|z: every straight edge of the part parallel to that axis (e.g. the vertical corners of a plate)."""
        r = float(args[0])
        opt = dict(zip(args[1::2], args[2::2]))
        spec = opt.get("--edges", "selected").lower()
        doc = self.active()
        if doc.GetType() != 1:
            raise RuntimeError("fillet: active document must be a part")
        n = 0
        if spec == "selected":
            sm = T(doc.SelectionManager, "ISelectionMgr")
            n = sum(1 for i in range(1, sm.GetSelectedObjectCount2(-1) + 1) if sm.GetSelectedObjectType3(i, -1) == 1)
            if n == 0:
                raise RuntimeError("fillet --edges selected: no edges selected")
        else:
            k = "xyz".index(spec)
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
                    if ln > 1e-9 and abs(abs(d[k]) / ln - 1) < 1e-6:
                        T(e, "IEntity").Select4(True, None)
                        n += 1
            if n == 0:
                raise RuntimeError(f"fillet: no straight edges parallel to {spec}")
        before = self.size(doc)
        f = doc.FeatureManager.FeatureFillet3(2, r / MM, 0, 0, 0, 0, 0, None, None, None, None, None, None, None)
        if f is None:
            raise RuntimeError(f"FeatureFillet3 failed on {n} edges (radius too large?)")
        f = T(f, "IFeature")
        existing = {x["name"] for x in self.features(doc, 500)}
        name = opt.get("--name") or next(f"FILLET{i}" for i in range(1, 999) if f"FILLET{i}" not in existing)
        f.Name = name
        var = opt.get("--var") or f"{name}_R"
        dname = self.link_new_global(doc, f, var, r)
        doc.ClearSelection2(True)
        doc.ForceRebuild3(False)
        return {"feature": f.Name, "edges": n, "radius_mm": r, "global": var, "dimension": dname,
                "rebuild_errors": self.errors(doc), "size_before": before, "size_after": self.size(doc),
                "saved": False}

    def save(self, args):
        doc, _ = self.target(args)
        if not doc.GetPathName():
            raise RuntimeError("document was never saved: use a script with save_as into the save folder")
        r = doc.Save3(1, 0, 0)      # swSaveAsOptions_Silent
        ok = r[0] if isinstance(r, tuple) else r
        return {"doc": doc.GetTitle(), "saved": bool(ok), "path": doc.GetPathName(), "result": str(r)}

    def snapshot(self, args):
        """snapshot [--doc PATH] [--out PNG] [--view iso|front|top|right]: a PNG of the document. SolidWorks saves
        pictures of the active document only, so the document is shown for a moment and the user's comes back."""
        doc, rest = self.target(args)
        opt = dict(zip(rest[0::2], rest[1::2]))
        src = doc.GetPathName() or os.path.join(PANEL, "scratch", doc.GetTitle())
        out = os.path.abspath(opt.get("--out") or os.path.splitext(src)[0] + ".png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        view = {"iso": "*Isometric", "front": "*Front", "top": "*Top", "right": "*Right"}[opt.get("--view", "iso")]
        before = self.sw.ActiveDoc
        before_title = T(before, "IModelDoc2").GetTitle() if before is not None else None
        try:
            self.sw.ActivateDoc3(doc.GetTitle(), False, 0, 0)
            doc.ShowNamedView2(view, -1)
            doc.ViewZoomtofit2()
            r = doc.Extension.SaveAs(out, 0, 1, None, 0, 0)
            ok = r[0] if isinstance(r, tuple) else r
            if not ok or not os.path.exists(out):
                raise RuntimeError(f"PNG not written: {r}")
        finally:
            if before_title and before_title != doc.GetTitle():
                self.sw.ActivateDoc3(before_title, False, 0, 0)
        return {"doc": doc.GetTitle(), "png": out}

    def run(self, args):
        """run SCRIPT [--background] [--timeout S]. The script can be stopped (swctl): at its next Python step
        it raises swctl.Cancelled; stopped() then closes what it left open and lists what it built."""
        background = "--background" in args
        doc_path = None
        if "--doc" in args[:-1]:                 # the document this job belongs to (the tab binds each request)
            i = args.index("--doc")
            doc_path, args = args[i + 1], args[:i] + args[i + 2:]
        path = Worker.script_path(args)          # --timeout S is read by execute() (run_timeout)
        path = os.path.abspath(path) if path else ""
        if not (path.lower().endswith(".py") and os.path.isfile(path)):   # only a Python file on disk, nothing else
            raise ValueError(f"run: not a .py file: {path}")
        with open(path, encoding="utf-8-sig") as f:          # -sig: a file saved with a BOM still runs
            source = f.read()
        try:
            doc = self.target(["--doc", doc_path])[0] if doc_path else self.active()
        except RuntimeError:
            doc = None
        # objects that cannot fall into the early / late binding traps (swauto.py); `# swauto: off` = raw objects
        if swauto.enabled(source) and getattr(c, "swmod", None) is not None:
            sw, doc = swauto.Auto(self.sw, "ISldWorks"), (swauto.Auto(doc, "IModelDoc2") if doc is not None else None)
            tt = lambda obj, iface, mod=None: swauto.Auto(obj, iface, mod) if obj is not None else None  # noqa: E731
        else:
            sw, tt = self.sw, T
        ns = {"__name__": "__main__", "__file__": path, "sw": sw, "doc": doc, "c": c, "swcad": swcad,
              "PartBuilder": swcad.PartBuilder, "T": tt, "step": swctl.step}
        scriptcheck.precheck(source, path)       # typos in library calls / syntax: refused before SolidWorks moves
        if background and NO_CLOSE.search(source):
            # live 2026-12-09: an agent's script closed an assembly while other agents worked in the same
            # SolidWorks; 4 s later SolidWorks died (heap corruption). Agents never close: the tab does it with
            # `close --under`, one at a time, once every agent of the batch has finished.
            raise scriptcheck.ScriptCheckError(
                f"line {source[:NO_CLOSE.search(source).start()].count(chr(10)) + 1}: background agents never "
                "close documents (other agents work in the same SolidWorks). Leave them open and saved: the tab "
                "closes them when all agents have finished. To start over on a file, open it with --doc and "
                "change it, or save under a new name.")
        forget_user_modules(path)
        code = compile(source, path, "exec")
        self._before = self.mark()
        old_bg = c.BACKGROUND
        c.BACKGROUND = background
        try:
            exec(code, ns)
        except SystemExit as e:
            if e.code not in (None, 0):
                raise RuntimeError(f"script exit {e.code}")
        finally:
            c.BACKGROUND = old_bg
        return None

    def close(self, args):
        """close --under DIR | --doc PATH: close background documents (hidden, saved) - a finished agent's parts,
        so hidden documents do not pile up in the user's SolidWorks. Never a document with a window (the user's) and
        never one with unsaved changes: those are listed, left open. Drawings and assemblies first, then parts."""
        under = args[args.index("--under") + 1] if "--under" in args[:-1] else None
        path = args[args.index("--doc") + 1] if "--doc" in args[:-1] else None
        if not under and not path:
            raise ValueError("close: give --under DIR or --doc PATH")
        under = os.path.normcase(os.path.abspath(under)).rstrip("\\/") + os.sep if under else None
        path = os.path.normcase(os.path.abspath(path)) if path else None
        rep = {"closed": [], "kept_unsaved": [], "kept_visible": []}
        for kinds in ((3, 2), (1,)):         # an assembly holds its parts: close it first, then walk again
            for d in self.open_docs():
                p = os.path.normcase(d.GetPathName() or "")
                if not p or not ((under and p.startswith(under)) or p == path) or d.GetType() not in kinds:
                    continue
                if d.Visible:
                    rep["kept_visible"].append(d.GetTitle())
                elif d.GetSaveFlag():
                    rep["kept_unsaved"].append(d.GetTitle())
                else:
                    title = d.GetTitle()          # read before closing: a closed document's object is gone
                    self.sw.CloseDoc(title)
                    rep["closed"].append(title)
        return rep

    @staticmethod
    def script_path(args):
        """The script of `run [--background] [--timeout S] SCRIPT` (options in any order)."""
        i = 0
        while i < len(args):
            if args[i] in ("--timeout", "--doc"):
                i += 2
            elif args[i].startswith("--"):
                i += 1
            else:
                return args[i]
        return None

    @staticmethod
    def run_timeout(args):
        """Seconds before `run` is stopped: --timeout S (0 = none), default RUN_TIMEOUT."""
        if "--timeout" not in args:
            return RUN_TIMEOUT
        v = float(args[args.index("--timeout") + 1])
        return v if v > 0 else None

    # ---------- after a stop ----------
    def open_docs(self):
        """Every open document (the GetFirstDocument / GetNext walk used across the library)."""
        out, d = [], self.sw.GetFirstDocument()
        while d is not None:
            d = T(d, "IModelDoc2")
            out.append(d)
            d = d.GetNext()
        return out

    def mark(self):
        """What exists before a script runs: open documents and the active document's top-level features."""
        m = {"docs": set(), "active": None, "features": set(), "count": None}
        try:
            for d in self.open_docs():
                m["docs"].add(d.GetTitle())
            doc = self.sw.ActiveDoc
            if doc is not None:
                doc = T(doc, "IModelDoc2")
                m["active"] = doc.GetTitle()
                # the feature count only: walking every feature of the user's assembly cost ~0.6 s on every run
                # (live 2026-12-08); new features are appended, so stopped() reads just the new ones from the end
                m["count"] = self._feature_count(doc)
                if m["count"] is None:
                    m["features"] = {f["name"] for f in self.features(doc, 100000)}
        except Exception:       # best effort: the report is less precise, the script still runs
            pass
        return m

    @staticmethod
    def _feature_count(doc):
        try:
            n = doc.GetFeatureCount()
            return int(n) if n is not None else None
        except Exception:
            return None

    def _new_features(self, doc, before):
        """Features added since mark(): from the end of the tree when the count was taken, else by name."""
        n0, n1 = before.get("count"), self._feature_count(doc)
        if n0 is not None and n1 is not None:
            if n1 <= n0:
                return []
            out = []
            for i in range(n1 - n0):
                f = doc.FeatureByPositionReverse(i)
                if f is not None:
                    out.append(T(f, "IFeature").Name)
            return out[::-1]
        return [f["name"] for f in self.features(doc, 100000) if f["name"] not in before["features"]]

    def stopped(self):
        """Leave SolidWorks usable after a script was stopped mid-way, and say what it left behind. Nothing is
        deleted (the user decides), and nothing is rebuilt: a forced rebuild of the user's big assembly could take
        minutes. Error codes are read as they stand; documents the script did not touch are left alone."""
        rep = {"closed_sketch": False, "new_features": [], "new_documents": [], "rebuild_errors": []}
        before = getattr(self, "_before", None) or {"docs": set(), "active": None, "features": set()}
        try:
            for d in self.open_docs():
                sm = d.SketchManager
                if sm is not None and sm.ActiveSketch is not None:   # stopped inside a sketch: close it
                    sm.InsertSketch(True)
                    rep["closed_sketch"] = True
                try:
                    d.FeatureManager.EnableFeatureTree = True       # PartBuilder turns it off while building
                except Exception:
                    pass
                if d.GetTitle() not in before["docs"]:
                    rep["new_documents"].append(d.GetTitle())
                    rep["rebuild_errors"] += [[d.GetTitle()] + e for e in self.errors(d)]
            doc = self.sw.ActiveDoc
            if doc is not None:
                doc = T(doc, "IModelDoc2")
                if doc.GetTitle() == before["active"]:
                    rep["new_features"] = self._new_features(doc, before)
                    if rep["new_features"]:           # the script built in the user's document
                        rep["rebuild_errors"] += [[doc.GetTitle()] + e for e in self.errors(doc)]
        except Exception as e:
            rep["cleanup_error"] = f"{type(e).__name__}: {e}"[:300]
        return rep

MAX_REQUEST = 1 << 20      # a request is a command and a few arguments: more is not a client of ours


def _read_line(conn):
    data = b""
    while not data.endswith(b"\n"):
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
        if len(data) > MAX_REQUEST:
            raise ValueError("request too large")
    return data


def _reply(conn, out):
    try:
        conn.sendall((json.dumps(out, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
    except OSError:         # the caller went away (stopped, timed out): nobody to answer
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def control(cmd):
    """status / cancel: answered by the reader thread at once, also while a command runs. No COM here."""
    if cmd == "status":
        return CTL.status()
    return CTL.cancel("user")


def reader(conn, token, jobs):
    """One connection: read the request; answer a control command at once, queue any other for the main
    thread; then watch the connection: when the caller goes away (its process was stopped or timed out) the
    command is cancelled if it is still running, dropped if it is still waiting."""
    try:
        conn.settimeout(10)              # a client that connects and sends nothing must not hold a thread
        req = json.loads(_read_line(conn).decode("utf-8"))
        if not hmac.compare_digest(str(req.get("token", "")).encode(), token.encode()):
            raise PermissionError("bad token")
        cmd, args = req["cmd"], req.get("args", [])
        contract.check(cmd, args)        # only the contract's commands: never an arbitrary method
    except Exception:
        return _reply(conn, {"ok": False, "result": traceback.format_exc(limit=3)[-1500:], "s": 0})
    if contract.COMMANDS[cmd].get("control"):
        return _reply(conn, {"ok": True, "result": control(cmd), "s": 0})
    if cmd == "ping" and CTL.status()["busy"] and REV:
        # alive and busy: answer now (the tab and the MCP server check this before every command); an idle worker
        # still answers from SolidWorks below, so a dead connection (SolidWorks closed) is noticed
        return _reply(conn, {"ok": True, "result": {"rev": REV, "busy": True}, "s": 0})
    job = {"conn": conn, "cmd": cmd, "args": args, "state": "queued", "id": None}
    prio = 1 if req.get("prio") == 1 else 0     # 0 = the user (tab, Claude Code, MCP), 1 = background agents
    jobs.put((prio, next(_ORDER), job))         # same priority: first come, first served
    try:
        conn.settimeout(None)
        while conn.recv(1):              # the client sends nothing more: b"" = it closed its end
            pass
    except OSError:                      # closed by the main thread after answering
        pass
    if job["state"] == "queued":
        job["state"] = "gone"
    elif job["state"] == "running":
        CTL.cancel("client gone", job=job["id"])


def execute(w, cmd, args):
    """Run one command on the main thread. -> (ok, result, printed).
    CommandInProgress: out-of-process calls 0.15 ms instead of ~15 ms (version note 45). It stays on until the
    command's report is written too - the stop report and the day log used to run after it was reset and took
    ~9 s after a stop and ~1 s after every run with an assembly open (live 2026-12-08). Always reset at the end, or
    the user's SolidWorks stays in "command" mode."""
    if cmd == "ping":
        global REV
        REV = w.sw.RevisionNumber()
        return True, {"rev": REV}, ""
    try:
        w.sw.CommandInProgress = True
        return _execute(w, cmd, args)
    finally:
        try:
            w.sw.CommandInProgress = False
        except Exception:
            pass


def _execute(w, cmd, args):
    buf = io.StringIO()
    cancellable = bool(contract.COMMANDS[cmd].get("cancellable"))
    timeout = Worker.run_timeout(args) if cmd == "run" else None
    logged = cmd in LOGGED
    try:
        try:
            w._before = None
            CTL.begin(cmd, args, cancellable=cancellable, timeout=timeout)
            if logged:
                daylog.begin(w.sw, T, name=f"swx {cmd}", args=args, once=False)
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                res = getattr(w, cmd)(args)
        finally:
            CTL.end()                    # disarm first: a stop can no longer land below
    except swctl.Cancelled as e:
        CTL.end()                        # again, in case the stop landed inside the first end()
        # an injected stop carries no message (only its class can be sent): the reason is in the control state
        reason = (CTL.last or {}).get("stop") or str(e) or "user"
        left = w.stopped()
        if logged:
            daylog.end(w.sw, T, ok=False, error=f"stopped: {reason}", assemblies=False)
        last = CTL.last or {}
        res = {"stopped": reason, "after_s": last.get("s"), "last_step": last.get("step"), **left}
        if reason == "timeout":
            res["hint"] = "the script ran past its timeout: split it into smaller steps or pass --timeout"
        return False, res, buf.getvalue()
    except scriptcheck.ScriptCheckError as e:          # nothing ran
        if logged:
            daylog.end(w.sw, T, ok=False, error=f"script check: {e}"[:300])
        return False, {"refused": str(e), "ran": False}, buf.getvalue()
    except Exception as e:
        if logged:
            daylog.end(w.sw, T, ok=False, error=f"{type(e).__name__}: {e}"[:300])
        if cmd == "run":       # the script's own line, the library frame, a matching pitfall - not a raw traceback
            return False, scriptcheck.explain(e, Worker.script_path(args)), buf.getvalue()
        # the other commands raise with a message meant for the user (an unknown global, no active document, a part
        # where an assembly is needed): that message, not a traceback through the worker (live 2026-12-08)
        msg = e.args[0] if isinstance(e, KeyError) and e.args else str(e)
        tb = traceback.extract_tb(e.__traceback__)
        return False, {"error": f"{type(e).__name__}: {msg}"[:1500],
                       "at": f"{os.path.basename(tb[-1].filename)}:{tb[-1].lineno}" if tb else None}, buf.getvalue()
    if logged:
        daylog.end(w.sw, T, ok=True)
    return True, res, buf.getvalue()


def serve(worker=None):
    """worker: a stand-in for tests (tests/test_worker_stop.py); else the real one, connected to SolidWorks."""
    global CTL
    os.makedirs(PANEL, exist_ok=True)
    if worker is None:
        pythoncom.CoInitialize()
    w = worker or Worker()
    CTL = swctl.CTL = swctl.Control()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)       # background agents queue here while one command runs (swx.connect retries too)
    token = secrets.token_hex(16)
    jobs = queue.PriorityQueue()     # the user's commands before background agents' (swx SWX_PRIORITY)

    def accept():
        while True:
            conn, _ = srv.accept()
            threading.Thread(target=reader, args=(conn, token, jobs), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()

    tmp = os.path.join(PANEL, "worker.json.tmp")
    # owner-only where the OS honours it (on Windows the profile folder's ACL already keeps other users out)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"port": srv.getsockname()[1], "token": token, "pid": os.getpid()}, f)
    os.replace(os.path.join(PANEL, "worker.json.tmp"), os.path.join(PANEL, "worker.json"))
    while True:                          # one command at a time; COM stays on this thread
        _prio, _n, job = jobs.get()
        if job["state"] == "gone":       # its caller stopped waiting before it started
            continue
        job["state"], job["id"] = "running", CTL._seq + 1
        t0 = time.time()
        gone = False
        try:
            ok, res, printed = execute(w, job["cmd"], job["args"])
        except BaseException as e:       # noqa: BLE001 - nothing may end the worker but its process
            gone = sw_gone(e)
            ok, printed = False, ""
            res = SW_GONE if gone else traceback.format_exc(limit=6)[-2500:]
        job["state"] = "done"
        _reply(job["conn"], {"ok": ok, "result": res, "printed": printed[-6000:], "s": round(time.time() - t0, 3)})
        if gone:                         # its connection is dead for good: make room for a new worker
            try:
                os.remove(os.path.join(PANEL, "worker.json"))
            except OSError:
                pass
            EXIT(3)


# SolidWorks closed or crashed under the worker: every later call fails the same way (live 2026-12-09: `ping`
# answered with a raw "The RPC server is unavailable" traceback and the worker stayed up, useless)
RPC_GONE = {-2147023174, -2147023170, -2147417848}     # RPC server unavailable / call failed / disconnected
SW_GONE = ("SolidWorks closed or crashed: this connection to it is gone. Open SolidWorks again; a new connection "
           "starts with the next command.")


EXIT = os._exit


def sw_gone(e):
    code = getattr(e, "hresult", None)
    if code is None and getattr(e, "args", None):
        code = e.args[0]
    return code in RPC_GONE


if __name__ == "__main__":
    serve()
