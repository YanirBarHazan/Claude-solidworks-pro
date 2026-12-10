"""Parametric SolidWorks part builder (pywin32 / early binding).

Every dimension is linked by an equation to a Global Variable, so the part can be
edited by hand in SolidWorks (Tools > Equations) and stays consistent.

Expressions are Python strings over the parameter names, e.g. "PCB_W/2 - HOLE_EDGE".
They are evaluated here for the initial geometry and written to SolidWorks with the
names quoted ("PCB_W"/2 - "HOLE_EDGE").
"""
import math
import os
import re

import pythoncom
from win32com.client import VARIANT

try:                    # progress + stop points in the warm worker (swctl.py); absent in an old project copy
    from swctl import step as _step
except ImportError:
    def _step(*a, **k):
        pass
from sw_common import connect, new_doc, save_as, T, swconst
import sw_common as c

C = swconst.constants
MM = 1e-3

# User preferences that break scripted sketching (dimension pop-up, snapping to nearby
# geometry). They are switched off while a script runs and restored on exit.
_SCRIPT_TOGGLES = {"swInputDimValOnCreate": False, "swSketchAutomaticRelations": True,
                   "swSketchInference": False, "swSnapToPoints": False,
                   # centre rectangles get their centre point only with construction lines on
                   "swSketchAddConstToRectEntity": True}
_saved_toggles = {}


def _apply_script_prefs(sw):
    """Switch the toggles for scripting and restore the user's values on exit.
    The originals are also written to a backup file first: if a run is killed (no atexit), the next
    run restores from that file instead of mistaking the script values for the user's own."""
    if _saved_toggles:
        # Already saved in this process (the warm worker lives for hours): switch them again anyway, because
        # another script that ended in the meantime restored the user's values - with the dimension pop-up
        # back on, every AddDimension2 blocks on a "Modify" dialog and an equation on it is rejected.
        for name, val in _SCRIPT_TOGGLES.items():
            sw.SetUserPreferenceToggle(getattr(C, name), val)
        return
    import atexit
    import json
    import tempfile
    backup = os.path.join(tempfile.gettempdir(), "solidworks_api_prefs_backup.json")
    if os.path.exists(backup):                       # previous run did not restore
        _saved_toggles.update({int(k): v for k, v in json.load(open(backup)).items()})
        for name in _SCRIPT_TOGGLES:                 # toggles added since that backup was written
            _saved_toggles.setdefault(getattr(C, name), sw.GetUserPreferenceToggle(getattr(C, name)))
    else:
        for name in _SCRIPT_TOGGLES:
            k = getattr(C, name)
            _saved_toggles[k] = sw.GetUserPreferenceToggle(k)
        json.dump({str(k): v for k, v in _saved_toggles.items()}, open(backup, "w"))
    for name, val in _SCRIPT_TOGGLES.items():
        sw.SetUserPreferenceToggle(getattr(C, name), val)

    def restore():
        try:
            s = connect()
            for k, v in _saved_toggles.items():
                s.SetUserPreferenceToggle(k, v)
            os.remove(backup)
        except Exception:
            pass
    atexit.register(restore)


class SyncConflict(RuntimeError):
    """The existing part and the script disagree in a way that needs the user's decision."""


class PartBuilder:
    def __init__(self, sw, params, path=None, mode="build"):
        """mode="build": new part from scratch (overwrites `path` on save).
        mode="update": open the existing part at `path`; features the script declares that already
        exist with the same definition are skipped, new ones are appended at the end of the tree, a
        feature whose definition changed raises SyncConflict. Features the user added by hand stay."""
        self.sw = sw
        self.params = dict(params)
        self.mode, self.path = mode, path
        self.specs = {}               # feature name -> definition, in creation order (written to the manifest)
        self.existing, self.old_specs, self.legacy = set(), {}, False
        if mode == "update":
            import json
            user = c.active_title(sw) if c.BACKGROUND else None
            r = sw.OpenDoc6(path, C.swDocPART, C.swOpenDocOptions_Silent, "", 0, 0)
            if r[0] is None:
                raise RuntimeError(f"cannot open {path} for update: {r[1:]}")
            self.doc = T(r[0], "IModelDoc2")
            if c.BACKGROUND:        # background agent: update a part without taking the user's screen
                c.hide_for_background(sw, self.doc, user)
            else:
                sw.ActivateDoc3(self.doc.GetTitle(), False, 0, 0)
            f = self.doc.FirstFeature()
            while f is not None:
                f = T(f, "IFeature")
                self.existing.add(f.Name)
                f = f.GetNextFeature()
            mpath = path + ".manifest.json"
            if os.path.exists(mpath):
                self.old_specs = json.load(open(mpath, encoding="utf-8"))["specs"]
            else:
                self.legacy = True    # built before manifests existed: trust existing names
        else:
            self.doc = new_doc(sw, "part")
        self.part = T(self.doc, "IPartDoc")
        ext = self.doc.Extension
        ext.SetUserPreferenceInteger(C.swUnitSystem, 0, C.swUnitSystem_MMGS)
        _apply_script_prefs(sw)
        self.eq = T(self.doc.GetEquationMgr(), "IEquationMgr")
        self.globals = set()     # global variables written so far (only the ones actually used)
        if mode == "update":     # globals already in the part (own or from the linked shared file)
            if self.eq.LinkToFile:   # pull values and new names from the shared file (write it first)
                self.eq.UpdateValuesFromExternalEquationFile()
            for i in range(self.eq.GetCount()):
                if self.eq.GlobalVariable(i):
                    self.globals.add(self.eq.Equation(i).split("=")[0].strip().strip('"'))
        self.links = []          # (dimension full name, expression) for verification
        # speed: no feature-tree refresh while building (restored by save()).
        # Do NOT disable graphics updates (IModelView.EnableGraphicsUpdate = False): SolidWorks then
        # creates centre rectangles without their centre point and the sketch cannot be constrained.
        self.doc.FeatureManager.EnableFeatureTree = False

    # ---------- expressions ----------
    def val(self, expr):
        """mm value of a number or expression string."""
        if isinstance(expr, (int, float)):
            return float(expr)
        # expressions may use SolidWorks syntax (x^2, sqr(), atn()) so the same text works in both
        py = expr.replace("^", "**")
        env = {"math": math, "sqr": math.sqrt, "atn": math.atan, "sin": math.sin, "cos": math.cos}
        return float(eval(py, env, dict(self.params)))

    def sw_expr(self, expr):
        if isinstance(expr, (int, float)):
            return repr(float(expr))
        names = sorted(self.params, key=len, reverse=True)
        pat = r"\b(" + "|".join(map(re.escape, names)) + r")\b"
        return re.sub(pat, r'"\1"', expr)

    def _add_eq(self, text):
        # Solve=False: the geometry is already built at these values; solving after every
        # equation made SolidWorks rebuild the whole part each time (quadratic). solve() runs once.
        # A hidden (background agent) document takes equations only while shown: hidden, it rejects every one that
        # names a global, and one it accepts (a plain number) breaks the document - SaveAs then writes 0 bytes
        # (err=1). Never try hidden first.
        with self.shown():
            idx = self.eq.Add2(-1, text, False)
        if idx < 0:
            raise RuntimeError(f"equation rejected: {text}")
        return idx

    def shown(self):
        """Show a hidden (background agent) document for a moment: the equation manager of a hidden document
        accepts plain numbers but rejects `"D1@SK" = "D"`. Showing it does not activate it; the user's document
        stays the active one (checked, and handed back if SolidWorks moved it). Nested uses show it once."""
        import contextlib
        pb = self

        @contextlib.contextmanager
        def cm():
            if pb.doc.Visible:
                yield
                return
            a = pb.sw.ActiveDoc
            user = T(a, "IModelDoc2").GetTitle() if a is not None else None
            pb.doc.Visible = True
            try:
                yield
            finally:
                pb.doc.Visible = False
                if user:
                    a = pb.sw.ActiveDoc
                    if a is None or T(a, "IModelDoc2").GetTitle() != user:
                        pb.sw.ActivateDoc3(user, False, 0, 0)
        return cm()

    def _ensure_globals(self, expr):
        if isinstance(expr, (int, float)):
            return
        for name in sorted(self.params, key=len, reverse=True):
            if name not in self.globals and re.search(r"\b" + re.escape(name) + r"\b", expr):
                self._add_eq(f'"{name}" = {self.params[name]}')
                self.globals.add(name)

    def link_external(self, path):
        """Link the part's equations to a shared text file of global variables ("NAME" = value per line).
        The part keeps its own dimension equations; the globals then come from the file, so editing
        that one file (or Tools > Equations > link) updates every linked part on its next rebuild/open."""
        self.eq.FilePath = path
        self.eq.LinkToFile = True
        self.eq.UpdateValuesFromExternalEquationFile()
        self.solve()

    def solve(self):
        self.eq.EvaluateAll()
        self.doc.ForceRebuild3(False)

    def link(self, dim, expr, absval=False):
        """Link an IDimension to an expression (dimensions are unsigned -> abs if asked)."""
        d = T(dim, "IDimension")
        full = d.FullName              # e.g. D1@Sketch1@Part1.SLDPRT
        name = "@".join(full.split("@")[:2])
        self._ensure_globals(expr)
        e = self.sw_expr(expr)
        if absval and self.val(expr) < 0:
            e = f"-({e})"
        self._add_eq(f'"{name}" = {e}')
        self.links.append((name, expr))

    # ---------- features ----------
    def declare(self, name, spec):
        """Record a feature's definition. Returns True when it already exists unchanged (skip it)."""
        import json
        spec = json.loads(json.dumps(spec))          # normalise (tuples -> lists, floats)
        if os.environ.get("SWCAD_TRACE"):            # find the feature a hung build is stuck on
            import time
            print(f"   [{time.strftime('%H:%M:%S')}] {name}", flush=True)
        _step(f"{spec[0] if spec and isinstance(spec[0], str) else 'feature'} {name}")   # progress + stop point
        if name in self.specs:
            raise RuntimeError(f"feature name used twice: {name}")
        self.specs[name] = spec
        if self.mode != "update" or name not in self.existing:
            return False
        if self.legacy:
            return True
        old = self.old_specs.get(name)
        if old is None:
            raise SyncConflict(f"'{name}' exists in the part but was not made by the script "
                               f"(created or renamed by hand?)")
        if old != spec:
            self._retarget(name, old, spec)
        return True

    def _retarget(self, name, old, new):
        """In update mode: a feature whose definition changed only in dimension expressions keeps its
        geometry and gets its equations rewritten in place (same shapes, same planes, same signs).
        Anything structural raises SyncConflict before the part is touched."""
        def conflict(why):
            return SyncConflict(f"definition of '{name}' changed in the script ({why}):\n   was {old}\n"
                                f"   now {new}\n   -> needs a rebuild (or replacing this feature in place)")
        pairs = []

        def walk(a, b):
            if isinstance(a, list) and isinstance(b, list):
                if len(a) != len(b):
                    raise conflict("different number of shapes/arguments")
                for x, y in zip(a, b):
                    walk(x, y)
            elif a != b:
                if isinstance(a, (list, bool)) or isinstance(b, (list, bool)):
                    raise conflict("structure or direction changed")
                pairs.append((a, b))
        if old[:2] != new[:2]:
            raise conflict("feature kind or parent changed")
        redraw = []      # polylines carry no dimensions: redraw them inside the existing sketch
        if old[0] == "sketch" and len(old[2]) == len(new[2]):
            for i, (a, b) in enumerate(zip(old[2], new[2])):
                if a != b and a[0] == b[0] == "polygon":
                    redraw.append(b[1])
            if redraw:
                if any(c[0] != "polygon" for c in new[2]):
                    raise conflict("a polyline moved in a sketch that also has dimensioned shapes")
                old, new = old[:2], new[:2]
        walk(old, new)
        lhs_pat = re.compile(r'"D\d+@' + re.escape(name) + '"')
        eqs = [self.eq.Equation(i) for i in range(self.eq.GetCount())]
        writes = {}
        pairs = list(dict.fromkeys(pairs))       # the same change repeated in several shapes: once
        for a, b in pairs:
            try:
                va, vb = self.val(a), self.val(b)
            except Exception:
                raise conflict(f"{a!r} -> {b!r} is not a dimension")
            if (va < 0) != (vb < 0):
                raise conflict(f"{a!r} -> {b!r} changes sign")
            ea, eb = self.sw_expr(a), self.sw_expr(b)
            hits = 0
            for i, text in enumerate(eqs):
                lhs, _, rhs = text.partition("=")
                if not lhs_pat.fullmatch(lhs.strip()):
                    continue
                r = rhs.replace(" ", "")
                if r == ea.replace(" ", ""):
                    new_rhs = eb
                elif r == f"-({ea})".replace(" ", ""):
                    new_rhs = f"-({eb})"
                else:
                    continue
                text_new = f"{lhs.strip()} = {new_rhs}"
                if writes.get(i, text_new) != text_new:
                    raise conflict(f"two different changes for one equation ({lhs.strip()})")
                writes[i] = text_new
                hits += 1
            if not hits:
                raise conflict(f"no equation of {name} equals {a!r} (edited by hand?)")
        for _, b in pairs:
            self._ensure_globals(b)
        for i, text in writes.items():
            self.eq.SetEquation(i, text)          # returns nothing: read it back instead
            if self.eq.Equation(i).replace(" ", "") != text.replace(" ", ""):
                raise RuntimeError(f"equation rejected: {text}")
        if redraw:
            self._redraw_polylines(name, redraw)
        if writes or redraw:
            self.__dict__.setdefault("edited", []).append(name)   # equation / sketch edits: the caller must save
        print(f"   updated in place: {name} ({len(writes)} equation(s)"
              f"{', polyline redrawn' if redraw else ''})")

    def _redraw_polylines(self, name, polys):
        """Replace the lines of an existing polyline-only sketch; the features built on it stay."""
        doc, sm = self.doc, self.doc.SketchManager
        doc.ClearSelection2(True)
        self.feat(name).Select2(False, 0)
        doc.EditSketch()
        sk = T(sm.ActiveSketch, "ISketch")
        doc.ClearSelection2(True)
        for seg in sk.GetSketchSegments() or ():
            T(seg, "ISketchSegment").Select4(True, None)
        doc.EditDelete()
        sm.AddToDB = True
        for pts in polys:
            for i in range(len(pts)):
                (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % len(pts)]
                if sm.CreateLine(x1 * MM, y1 * MM, 0, x2 * MM, y2 * MM, 0) is None:
                    raise RuntimeError(f"line {i} failed in {name}")
        sm.AddToDB = False
        sm.InsertSketch(True)

    def feat(self, name):
        f = self.part.FeatureByName(name)
        if f is None:
            raise RuntimeError(f"no feature {name!r}")
        return T(f, "IFeature")

    def last_feat(self):
        return T(self.doc.FeatureByPositionReverse(0), "IFeature")

    def plane(self, name, z_expr, base="Front Plane"):
        """Reference plane parallel to `base` at signed offset z_expr (mm) along its normal.
        Normals: Front +Z, Top +Y, Right +X.
        Sketch axes: Front (X, Y); Top (X, -Z); Right (-Z, Y)."""
        if self.declare(name, ["plane", base, str(z_expr)]):
            return name
        z = self.val(z_expr)
        self.doc.ClearSelection2(True)
        self.feat(base).Select2(False, 0)
        opt = C.swRefPlaneReferenceConstraint_Distance
        if z < 0:
            opt |= C.swRefPlaneReferenceConstraint_OptionFlip
        pl = self.doc.FeatureManager.InsertRefPlane(opt, abs(z) * MM, 0, 0, 0, 0)
        if pl is None:
            raise RuntimeError(f"plane {name} failed")
        f = self.last_feat()
        f.Name = name
        self.link(self.own_dim(f), z_expr, absval=True)
        return name

    # The two default planes whose intersection IS each axis (Front = XY, Top = XZ, Right = YZ). 2026-12-09: a ring
    # gear's pattern axis built from Front + Right (= Y, not Z) threw 47 of 48 tooth spaces out of the part; the
    # build saved anyway and the planets hit the ring. Use axis() - it checks the direction it got.
    AXIS_PLANES = {"x": ("Front Plane", "Top Plane"), "y": ("Front Plane", "Right Plane"),
                   "z": ("Top Plane", "Right Plane")}

    def axis(self, name, along="z"):
        """Reference axis through the origin along x / y / z, made from the right pair of default planes and
        checked: raises when the axis SolidWorks made does not point along `along`."""
        along = along.lower()
        if self.declare(name, ["axis", along]):
            return name
        a, b = self.AXIS_PLANES[along]
        self.doc.ClearSelection2(True)
        self.feat(a).Select2(False, 0)
        self.feat(b).Select2(True, 0)
        if not self.doc.InsertAxis2(True):
            raise RuntimeError(f"axis {name} not created")
        self.doc.ClearSelection2(True)
        f = self.last_feat()
        f.Name = name
        try:
            p = list(T(f.GetSpecificFeature2(), "IRefAxis").GetRefAxisParams())
            d = [p[3 + i] - p[i] for i in range(3)]
            n = sum(x * x for x in d) ** 0.5
            want = {"x": 0, "y": 1, "z": 2}[along]
            if n > 0 and abs(abs(d[want]) / n - 1) > 1e-6:
                raise RuntimeError(f"axis {name} points along {[round(x / n, 3) for x in d]}, not {along}")
        except RuntimeError:
            raise
        except Exception as e:          # the read-back is a check; an old API without it must not stop the build
            print(f"   axis {name}: direction not checked ({e})")
        return name

    def pattern_circular(self, name, features, axis, n, seed_delta=None, tol=0.01):
        """Feature circular pattern, n equal instances over 360 deg about `axis` (an axis feature: use axis()).
        Recipe live-proven 2026-12-09 (sun gear): axis mark 1, features mark 4, FeatureCircularPattern5. The count
        is linked to `n`. seed_delta: the volume (mm3) ONE seed changed (negative for a cut) - then the pattern
        must change the volume by (n-1) x seed_delta (+- tol), else it raises: instances that fall outside the
        body (wrong axis) or merge into each other are caught here, not in the assembly."""
        if self.declare(name, ["cpattern", list(features), axis, str(n)]):
            return name
        import math
        doc = self.doc
        nv = int(round(self.val(n)))
        v0 = self.volume()
        doc.ClearSelection2(True)
        self.feat(axis).Select2(False, 1)
        for fn in features:
            self.feat(fn).Select2(True, 4)
        f = doc.FeatureManager.FeatureCircularPattern5(nv, 2 * math.pi, False, "NULL", False, True, False, False,
                                                       False, False, 1, 0, "NULL", False)
        doc.ClearSelection2(True)
        if f is None:
            raise RuntimeError(f"{name}: circular pattern not created (axis mark 1, features mark 4)")
        f = T(f, "IFeature")
        f.Name = name
        dd = f.GetFirstDisplayDimension()
        linked = False
        while dd is not None:
            d = T(T(dd, "IDisplayDimension").GetDimension2(0), "IDimension")
            if not linked and abs(d.SystemValue - nv) < 1e-9 and nv != 1:
                self.link(d, n)
                linked = True
            dd = f.GetNextDisplayDimension(dd)
        self.solve()
        if seed_delta is not None:
            got, want = self.volume() - v0, (nv - 1) * seed_delta
            if abs(got - want) > max(0.5, abs(want) * tol):
                raise RuntimeError(f"{name}: the pattern changed the volume by {got:.1f} mm3, expected {want:.1f} "
                                   f"({nv - 1} x {seed_delta:.1f}) - instances outside the body or merged; "
                                   f"check the axis")
        return name

    def sketch(self, plane, name):
        return _Sketch(self, plane, name)

    def _extrude(self, sketch, depth, reverse, cut, mode, name):
        if self.declare(name, ["cut" if cut else "extrude", sketch, str(depth), bool(reverse), mode]):
            return self.feat(name)
        self.doc.ClearSelection2(True)
        self.feat(sketch).Select2(False, 0)
        fm = self.doc.FeatureManager
        t1 = {"blind": C.swEndCondBlind, "mid": C.swEndCondMidPlane,
              "through": C.swEndCondThroughAll}[mode]
        d = self.val(depth) * MM if mode != "through" else 0.01
        if cut:
            # a cut's default direction is opposite the plane normal, so "reverse" (toward -normal) is the default
            f = fm.FeatureCut4(True, False, not reverse, t1, 0, d, 0, False, False, False, False,
                               0, 0, False, False, False, False, False, True, True, True, True,
                               False, 0, 0, False, False)
        else:
            f = fm.FeatureExtrusion3(True, False, reverse, t1, 0, d, 0, False, False, False, False,
                                     0, 0, False, False, False, False, True, True, True, 0, 0, False)
        if f is None:
            raise RuntimeError(f"{'cut' if cut else 'extrude'} {name} failed")
        f = T(f, "IFeature")
        f.Name = name
        if mode != "through":
            self.link(self.own_dim(f), depth)
        return f

    def own_dim(self, f, index=0):
        """index-th dimension that belongs to feature f itself (not to its sketch/plane)."""
        hits = []
        dd = f.GetFirstDisplayDimension()
        while dd is not None:
            dd = T(dd, "IDisplayDimension")
            d = T(dd.GetDimension2(0), "IDimension")
            if d.FullName.split("@")[1] == f.Name:
                hits.append(d)
            dd = f.GetNextDisplayDimension(dd)
        if len(hits) <= index:
            raise RuntimeError(f"feature {f.Name} has no own dimension #{index}")
        return hits[index]

    def extrude(self, sketch, depth, name, reverse=False, mode="blind"):
        return self._extrude(sketch, depth, reverse, False, mode, name)

    def cut(self, sketch, depth, name, reverse=False, mode="blind"):
        return self._extrude(sketch, depth, reverse, True, mode, name)

    def revolve(self, sketch, name, angle=360, cut=False):
        """Revolve (or cut-revolve) a closed profile about the ONE centerline in its sketch (sketch.centerline).
        The angle is not linked to a global. Shafts, knobs, spheres, rings: a profile of lines and arcs."""
        if self.declare(name, ["revolve", sketch, str(angle), bool(cut)]):
            return self.feat(name)
        import math
        self.doc.ClearSelection2(True)
        self.feat(sketch).Select2(False, 0)
        f = self.doc.FeatureManager.FeatureRevolve2(True, True, False, bool(cut), False, False, 0, 0,
                                                    math.radians(self.val(angle)), 0, False, False, 0, 0, 0, 0, 0,
                                                    True, True, True)
        if f is None:
            raise RuntimeError(f"revolve {name} failed: the profile of {sketch} must be closed, on one side of "
                               f"its single centerline (it may touch it, never cross it)")
        f = T(f, "IFeature")
        f.Name = name
        return f

    # ---------- Hole Wizard, feature pattern, mirror ----------
    def hole_wizard(self, name, pos_sketch, face_point, size, diameter, kind="clearance", depth=None, point_index=0):
        """A standard (ISO) Hole Wizard hole: the tree shows a real hole feature and drawings get its callout.
        pos_sketch: a library sketch holding a point (`s.point`) - the hole position follows it (coincident), so
                    the position stays driven by global variables and the wizard's sketch is fully defined.
        face_point: (x, y, z) expressions, a point ON the face to drill (model coordinates, mm).
        size: the standard size string ("M10"); diameter: the hole diameter expression (mm);
        kind: "clearance" (screw clearance), "drill", "tap"; depth: None = through all, else an expression."""
        import math
        spec = ["holewzd", pos_sketch, [str(v) for v in face_point], size, str(diameter), kind, str(depth), point_index]
        if self.declare(name, spec):
            return name
        gen, fast = {"clearance": (C.swWzdHole, C.swStandardISOScrewClearances),
                     "drill": (C.swWzdHole, C.swStandardISODrillSizes),
                     "tap": (C.swWzdTap, C.swStandardISOTappedHole)}[kind]
        doc = self.doc
        x, y, z = (self.val(v) * MM for v in face_point)
        doc.ClearSelection2(True)
        if not doc.Extension.SelectByID2("", "FACE", x, y, z, False, 0, None, 0):
            raise RuntimeError(f"{name}: no face at {face_point}")
        end = C.swEndCondThroughAll if depth is None else C.swEndCondBlind
        dep = self.val(depth) * MM if depth is not None else 0.01
        f = doc.FeatureManager.HoleWizard5(gen, C.swStandardISO, fast, size, end, self.val(diameter) * MM, dep, 0,
                                           math.radians(118), 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, "", False, True, True,
                                           True, True, False)
        if f is None:
            raise RuntimeError(f"{name}: Hole Wizard returned nothing (size {size!r}, kind {kind})")
        f = T(f, "IFeature")
        f.Name = name
        # the wizard put its point where the face was picked: tie it to the library sketch point
        pos, sub = None, f.GetFirstSubFeature()
        while sub is not None:
            sub = T(sub, "IFeature")
            if sub.GetTypeName2() in ("ProfileFeature", "3DProfileFeature"):
                sk = T(sub.GetSpecificFeature2(), "ISketch")
                if (sk.GetSketchPoints2() or ()) and not (sk.GetSketchSegments() or ()):
                    pos = sub
                    break
            sub = sub.GetNextSubFeature()
        if pos is None:
            raise RuntimeError(f"{name}: position sketch of the hole not found")
        target = T(T(self.feat(pos_sketch).GetSpecificFeature2(), "ISketch").GetSketchPoints2()[point_index], "ISketchPoint")
        doc.ClearSelection2(True)
        pos.Select2(False, 0)
        doc.EditSketch()
        hp = T(T(doc.SketchManager.ActiveSketch, "ISketch").GetSketchPoints2()[0], "ISketchPoint")
        doc.ClearSelection2(True)
        hp.Select4(False, None)
        target.Select4(True, None)
        doc.SketchAddConstraints("sgCOINCIDENT")
        doc.ClearSelection2(True)
        doc.SketchManager.InsertSketch(True)
        pos.Name = f"SK_{name}_POS"
        return name

    def pattern_linear(self, name, features, direction, n, spacing, flip=False):
        """Feature linear pattern (one pattern instead of N sketches). direction: a reference plane (its normal)
        or an axis feature name; n / spacing: expressions - both are linked, so the count is a global variable."""
        if self.declare(name, ["lpattern", list(features), direction, str(n), str(spacing), bool(flip)]):
            return name
        doc = self.doc
        nv, sv = int(round(self.val(n))), self.val(spacing)
        doc.ClearSelection2(True)
        self.feat(direction).Select2(False, 1)                 # direction 1: mark 1
        for fn in features:
            self.feat(fn).Select2(True, 4)                     # features to pattern: mark 4
        f = doc.FeatureManager.FeatureLinearPattern2(nv, sv * MM, 1, 0.0123456, flip, False, "NULL", "NULL", False)
        doc.ClearSelection2(True)
        if f is None:
            raise RuntimeError(f"{name}: linear pattern not created")
        f = T(f, "IFeature")
        f.Name = name
        linked = 0
        dd = f.GetFirstDisplayDimension()
        while dd is not None:
            d = T(T(dd, "IDisplayDimension").GetDimension2(0), "IDimension")
            v = d.SystemValue
            if abs(v - sv * MM) < 1e-9:
                self.link(d, spacing)
                linked += 1
            elif abs(v - nv) < 1e-9 and nv != 1:
                self.link(d, n)
                linked += 1
            dd = f.GetNextDisplayDimension(dd)
        if linked < 2:
            raise RuntimeError(f"{name}: pattern dimensions not linked ({linked} of 2)")
        return name

    def mirror(self, name, features, plane):
        """Mirror features about a reference plane (symmetry stated once, in the tree)."""
        if self.declare(name, ["mirror", list(features), plane]):
            return name
        doc = self.doc
        doc.ClearSelection2(True)
        self.feat(plane).Select2(False, 2)                     # mirror plane: mark 2
        for fn in features:
            self.feat(fn).Select2(True, 1)                     # features: mark 1
        f = doc.FeatureManager.InsertMirrorFeature2(False, False, False, False, 0)
        doc.ClearSelection2(True)
        if f is None:
            raise RuntimeError(f"{name}: mirror not created")
        T(f, "IFeature").Name = name
        return name

    # ---------- material, mass, linked properties ----------
    def material(self, name, database="SOLIDWORKS Materials"):
        """Apply a real SolidWorks material (density -> mass, appearance, simulation data). Raises when the name
        is not in the database: material names are exact ("Plain Carbon Steel", "AISI 304", "1060 Alloy")."""
        self.part.SetMaterialPropertyName2("", database, name)
        got = self.part.GetMaterialPropertyName2("", "")
        got = got[0] if isinstance(got, tuple) else got
        if got != name:
            raise RuntimeError(f"material {name!r} not applied (got {got!r}): check the exact name in {database}")
        self.doc.ForceRebuild3(False)
        return name

    def mass(self):
        """(mass kg, density kg/m3) from SolidWorks mass properties. Meaningful only after material()."""
        mp = self.doc.Extension.CreateMassProperty()
        return mp.Mass, mp.Density

    def check_mass(self, density, tol=0.005):
        """Mass must equal volume x the density you EXPECT for the material (a wrong material or unit fails here).
        Returns (mass kg, expected kg)."""
        m, rho = self.mass()
        want = self.volume() * 1e-9 * density
        if abs(m - want) > tol * want or abs(rho - density) > tol * density:
            raise RuntimeError(f"mass {m:.4f} kg (density {rho:.0f}) != expected {want:.4f} kg (density {density:.0f})")
        return m, want

    def link_properties(self, weight="Weight", material="Material"):
        """Custom properties that FOLLOW the model (title block, BOM, PDM card): weight = SW-Mass, material =
        SW-Material. Call after the first save (the expression holds the file name). Returns the evaluated values; the
        weight is in the DOCUMENT's mass unit (MMGS template: grams - 7.8 kg reads "7800.00")."""
        cpm = T(self.doc.Extension.CustomPropertyManager(""), "ICustomPropertyManager")
        title = os.path.basename(self.doc.GetPathName()) or self.doc.GetTitle()
        out = {}
        for prop, key in ((weight, "SW-Mass"), (material, "SW-Material")):
            if not prop:
                continue
            cpm.Add3(prop, C.swCustomInfoText, f'"{key}@{title}"', C.swCustomPropertyReplaceValue)
            r = cpm.Get6(prop, False)
            out[prop] = r[2] if isinstance(r, tuple) and len(r) > 2 else r
        return out

    # ---------- checks ----------
    def rebuild_errors(self, doc=None, skip_transient=True):
        """Feature errors. In a live session SolidWorks flags the Equations folder with error 51
        after equations are added by API; it is gone after save + reopen, which save() checks."""
        bad = []
        if doc is None:
            self.solve()
        f = (doc or self.doc).FirstFeature()
        while f is not None:
            f = T(f, "IFeature")
            code, warn = f.GetErrorCode2()
            if code != 0 and not (skip_transient and f.Name == "Equations" and code == 51):
                bad.append((f.Name, code, warn))
            f = f.GetNextFeature()
        return bad

    def bodies(self):
        return [T(b, "IBody2") for b in (self.part.GetBodies2(C.swSolidBody, True) or ())]

    def bbox(self):
        boxes = [b.GetBodyBox() for b in self.bodies()]
        lo = [min(b[i] for b in boxes) / MM for i in range(3)]
        hi = [max(b[i + 3] for b in boxes) / MM for i in range(3)]
        return lo, hi

    def volume(self):
        return sum(b.GetMassProperties(1000)[3] for b in self.bodies()) / MM ** 3

    def push_globals(self):
        """Update mode (ROADMAP 1): write the current params values into the part's existing global variables.
        Returns [(name, old, new)] for the values that changed; rebuilds once when anything changed."""
        changed = []
        for i in range(self.eq.GetCount()):
            if not self.eq.GlobalVariable(i):
                continue
            name = self.eq.Equation(i).split("=")[0].strip().strip('"')
            if name not in self.params:
                continue
            old, new = self.eq.Value(i), float(self.params[name])
            # SolidWorks keeps global values to ~6 significant digits (2/3 -> 0.666667): compare at that precision
            if abs(old - new) > 1e-6 * max(1.0, abs(new)):
                self.eq.SetEquation(i, f'"{name}" = {new!r}')
                if abs(self.eq.Value(i) - old) < 1e-12 and abs(new - old) > 1e-9:
                    self.eq.EvaluateAll()
                changed.append((name, old, new))
        if changed:
            self.solve()
        return changed

    # ---------- configurations - EXPERIMENTAL (references/version_notes.md, 2019 #12-15) ----------
    # Configuration-specific global values worked in an isolated test on 2019 but raised "Internal application
    # error" and crashed SolidWorks inside a batch build. Prefer configurations by SUPPRESSION (assemblies.md 6).
    def config_names(self):
        return list(self.doc.GetConfigurationNames() or ())

    def ensure_config(self, cfg):
        """Add configuration cfg if missing. 2019: rename the template's default configuration only AFTER the
        others were added (renaming first made AddConfiguration2 fail with 'Internal application error')."""
        if cfg in self.config_names():
            return False
        cm = T(self.doc.ConfigurationManager, "IConfigurationManager")
        if cm.AddConfiguration2(cfg, "", "", 0, "", "", True) is None:
            raise RuntimeError(f"cannot add configuration {cfg}")
        return True

    def drop_template_config(self, keep):
        """New part: delete the template's default configuration once the wanted ones exist."""
        for n in self.config_names():
            if n not in keep:
                self.delete_config(n)

    def _gidx(self, name):
        for i in range(self.eq.GetCount()):
            if self.eq.GlobalVariable(i) and self.eq.Equation(i).split("=")[0].strip() == f'"{name}"':
                return i
        raise KeyError(f"{name} is not a global variable of this part")

    def cfg_value(self, name, cfg):
        self.doc.ShowConfiguration2(cfg)
        return self.eq.Value(self._gidx(name))

    def set_cfg_value(self, name, cfg, value):
        """Configuration-specific global value. 2019: works only with cfg active (SW2019_NOTES)."""
        self.doc.ShowConfiguration2(cfg)
        i = self._gidx(name)
        self.eq.SetEquationAndConfigurationOption(i, f'"{name}" = {float(value)!r}', C.swSpecifyConfiguration,
                                                  VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [cfg]))
        self.eq.EvaluateAll()
        self.doc.ForceRebuild3(False)
        got = self.eq.Value(i)
        if abs(got - float(value)) > 1e-6 * max(1.0, abs(float(value))):
            raise RuntimeError(f"{name} in configuration {cfg}: set {value}, reads {got}")

    def delete_config(self, cfg):
        names = self.config_names()
        if cfg not in names or len(names) < 2:
            return False
        if T(self.doc.GetActiveConfiguration(), "IConfiguration").Name == cfg:
            self.doc.ShowConfiguration2(next(n for n in names if n != cfg))
        return bool(self.doc.DeleteConfiguration2(cfg))

    def open_sketches(self):
        """Sketches that are not fully defined: [(name, status)]. An under-defined sketch moves when a value
        changes somewhere else - the classic reason a model 'explodes' in someone else's hands."""
        names = {2: "under defined", 4: "over defined", 5: "no solution", 6: "invalid", 1: "unknown"}
        out, seen = [], set()

        def visit(f, sub):
            while f is not None:
                f = T(f, "IFeature")
                if f.Name not in seen:
                    seen.add(f.Name)
                    if f.GetTypeName2() in ("ProfileFeature", "3DProfileFeature"):
                        st = T(f.GetSpecificFeature2(), "ISketch").GetConstrainedStatus()
                        if st != 3:
                            out.append((f.Name, names.get(st, str(st))))
                    visit(f.GetFirstSubFeature(), True)
                f = f.GetNextSubFeature() if sub else f.GetNextFeature()
        visit(self.doc.FirstFeature(), False)
        return out

    def verify(self, expect, params=None, edit=None, tol_mm=1e-3, tol_vol=1e-3, sketches=True, level=None,
               density=None):
        """Checks of the project's verification level (reviewlog.py: quick / standard / strict):
        quick     rebuild errors, one body, bbox (sorted extents) vs expect(params)
        standard  + volume vs expect, every sketch fully defined (sketches=False to skip), the edit test if given
        strict    + an edit test is required, mass = volume x `density` (kg/m3) when given
        Every check (and every check skipped by the level) is written to the review log. Returns a dict; raises
        AssertionError on the first failure (after logging it)."""
        import reviewlog
        lv = level or reviewlog.level()
        p = dict(self.params if params is None else params)
        name = self.doc.GetTitle()
        done, skipped = [], []

        def fail(text):
            reviewlog.record("part", name, done, skipped, lv)
            raise AssertionError(text)

        def measure(pp, tag):
            errs = self.rebuild_errors()
            nb = len(self.bodies())
            lo, hi = self.bbox()
            size = sorted(h - l for l, h in zip(lo, hi))
            esize, evol = expect(pp)
            done.append((f"{tag}: rebuild errors", not errs, errs or 0))
            done.append((f"{tag}: one body", nb == 1, nb))
            okb = all(abs(a - b) < tol_mm for a, b in zip(size, sorted(esize)))
            done.append((f"{tag}: bbox", okb, f"{[round(s, 3) for s in size]} vs {[round(s, 3) for s in sorted(esize)]}"))
            vol = self.volume()
            if lv != "quick":
                okv = abs(vol - evol) / evol < tol_vol
                done.append((f"{tag}: volume vs hand calculation", okv, f"{vol:.1f} vs {evol:.1f} mm3"))
            else:
                okv = True
                if "volume vs hand calculation" not in skipped:
                    skipped.append("volume vs hand calculation")
            if errs or nb != 1 or not okb or not okv:
                fail(f"{tag}: errors={errs} bodies={nb} bbox={[round(s, 3) for s in size]} "
                     f"expect={[round(s, 3) for s in sorted(esize)]} vol={vol:.1f} expect={evol:.1f}")
            return size, vol
        size, vol = measure(p, "check")
        if sketches and lv != "quick":
            bad = self.open_sketches()
            done.append(("sketches fully defined", not bad, bad or "all"))
            if bad:
                fail(f"sketches not fully defined: {bad}")
        elif lv == "quick":
            skipped.append("sketches fully defined")
        if lv == "strict" and not edit:
            fail("strict level: an edit test is required (verify(..., edit=(name, value)))")
        if edit and lv != "quick":
            k, v = edit
            self.set_param(k, v)
            measure({**p, k: v}, f"edit {k}={v}")
            self.set_param(k, p[k])
            measure(p, "restore")
        elif edit:
            skipped.append("edit test")
        if lv == "strict" and density:
            m, want = self.check_mass(density)
            done.append(("mass = volume x density", True, f"{m:.4f} kg"))
        reviewlog.record("part", name, done, skipped, lv)
        return {"bbox": size, "volume": vol}

    def set_param(self, name, value):
        """Change a global variable (as a user would in the Equations dialog) and rebuild."""
        for i in range(self.eq.GetCount()):
            if self.eq.GlobalVariable(i) and self.eq.Equation(i).split("=")[0].strip() == f'"{name}"':
                self.eq.SetEquation(i, f'"{name}" = {value}')
                self.params[name] = value
                self.eq.EvaluateAll()
                self.doc.ForceRebuild3(False)
                return
        raise KeyError(f"{name} is not a global variable of this part")

    def save(self, path):
        """Save, close, reopen and rebuild: the part must come back with no errors at all."""
        self.solve()
        self.doc.FeatureManager.EnableFeatureTree = True
        title = self.doc.GetTitle()
        save_as(self.doc, path)
        if title != os.path.basename(path):                  # a part verified before its first save is logged
            import reviewlog                                 # as "Part17": give the entry the file name
            reviewlog.rename(title, os.path.basename(path))
        hidden = not self.doc.Visible
        user = c.active_title(self.sw) if hidden else None
        self.sw.CloseDoc(self.doc.GetTitle())
        r = self.sw.OpenDoc6(path, C.swDocPART, C.swOpenDocOptions_Silent, "", 0, 0)
        if r[0] is None:
            raise RuntimeError(f"reopen failed: {path} {r[1:]}")
        self.doc = T(r[0], "IModelDoc2")
        if hidden:                  # background agent: the reopened part stays out of the user's way too
            c.hide_for_background(self.sw, self.doc, user)
        self.part = T(self.doc, "IPartDoc")
        self.doc.ForceRebuild3(False)
        errs = self.rebuild_errors(skip_transient=False)
        if errs:
            raise RuntimeError(f"{os.path.basename(path)} has errors after reopen: {errs}")
        import json
        from partsync import part_state
        specs = dict(self.old_specs) if self.mode == "update" else {}
        specs.update(self.specs)
        json.dump({"specs": specs, "state": part_state(self.doc)},
                  open(path + ".manifest.json", "w", encoding="utf-8"), indent=1)
        return path


class _Sketch:
    def __init__(self, pb, plane, name):
        self.pb, self.plane, self.name = pb, plane, name
        self.pending = []   # (callable -> IDimension, expr, absval)
        self.fillets = []   # radius expressions of sketch fillets (their dimensions are created by SW)
        self.used = []      # sketch points already constrained as a shape centre

    def __enter__(self):
        pb = self.pb
        self.calls = []
        self.dry = pb.mode == "update" and self.name in pb.existing
        if self.dry:
            return self
        pb.doc.ClearSelection2(True)
        pb.feat(self.plane).Select2(False, 0)
        pb.doc.SketchManager.InsertSketch(True)
        # AddToDB stays False: the rectangle tool then adds its own horizontal/vertical/midpoint
        # relations; inference/snapping is off so nothing attaches to other geometry
        pb.doc.SketchManager.AddToDB = False
        self.sk = T(pb.doc.SketchManager.ActiveSketch, "ISketch")
        return self

    def __exit__(self, et, ev, tb):
        pb = self.pb
        if self.dry:
            if not et:
                pb.declare(self.name, ["sketch", self.plane, self.calls])
            return False
        if not et:
            pb.declare(self.name, ["sketch", self.plane, self.calls])
        pb.doc.SketchManager.AddToDB = False
        pb.doc.SketchManager.InsertSketch(True)
        if et:
            return False
        f = pb.last_feat()
        f.Name = self.name
        with pb.shown():            # one moment on screen per sketch for a hidden document, not one per dimension
            for dim, expr, absval in self.pending:
                pb.link(dim, expr, absval)
        if self.fillets:
            linked = {T(d, "IDimension").FullName for d, _, _ in self.pending}
            todo = list(self.fillets)
            dd = f.GetFirstDisplayDimension()
            while dd is not None and todo:
                dd = T(dd, "IDisplayDimension")
                d = T(dd.GetDimension2(0), "IDimension")
                if d.FullName not in linked:
                    val = d.SystemValue / MM
                    hit = next((r for r in todo if abs(pb.val(r) - val) < 1e-6), None)
                    if hit is not None:
                        pb.link(d, hit)
                        todo.remove(hit)
                dd = f.GetNextDisplayDimension(dd)
            if todo:
                raise RuntimeError(f"fillet dimensions not found in {self.name}: {todo}")
        return False

    # -- helpers
    def _dim(self, sel, x, y, kind="free"):
        doc = self.pb.doc
        doc.ClearSelection2(True)
        for i, s in enumerate(sel):
            s(i > 0)
        fn = {"free": doc.AddDimension2, "h": doc.AddHorizontalDimension2,
              "v": doc.AddVerticalDimension2}[kind]
        nsel = T(doc.SelectionManager, "ISelectionMgr").GetSelectedObjectCount2(-1)
        dd = fn(x * MM, y * MM, 0)
        doc.ClearSelection2(True)
        if dd is None:
            raise RuntimeError(f"dimension failed in {self.name} (kind={kind}, selected={nsel}/{len(sel)}, at {x:.2f},{y:.2f})")
        # NB: in a hidden document (background agent) DrivenState reads 2 (driven) for every new dimension, also
        # for the ones that work - it is misreported there. Never "fix" it: setting it breaks the equation on it
        # (Equations folder error 51). Equations on a hidden document go through PartBuilder.shown().
        return T(dd, "IDisplayDimension").GetDimension2(0)

    def _sel_seg(self, seg):
        return lambda app: T(seg, "ISketchSegment").Select4(app, None)

    def _sel_pt(self, pt):
        return lambda app: T(pt, "ISketchPoint").Select4(app, None)

    def _sel_origin(self):
        doc = self.pb.doc
        return lambda app: doc.Extension.SelectByID2("Point1@Origin", "EXTSKETCHPOINT", 0, 0, 0, app, 0, None, 0)

    def _place(self, pt, cx, cy):
        """Dimension a sketch point to the origin, or align it when the offset is zero."""
        doc = self.pb.doc
        x, y = self.pb.val(cx), self.pb.val(cy)
        for val, expr, kind, rel in ((x, cx, "h", "sgVERTICALPOINTS2D"), (y, cy, "v", "sgHORIZONTALPOINTS2D")):
            if abs(val) < 1e-9:
                doc.ClearSelection2(True)
                self._sel_pt(pt)(False)
                self._sel_origin()(True)
                doc.SketchAddConstraints(rel)
                doc.ClearSelection2(True)
            else:
                lx, ly = (x / 2, y + 6) if kind == "h" else (x + 6, y / 2)
                self.pending.append((self._dim([self._sel_pt(pt), self._sel_origin()], lx, ly, kind), expr, True))

    def point(self, cx, cy):
        """A sketch point dimensioned to the origin: the position of a Hole Wizard hole (`pb.hole_wizard`)."""
        self.calls.append(["point", str(cx), str(cy)])
        if self.dry:
            return
        pb = self.pb
        pt = pb.doc.SketchManager.CreatePoint(pb.val(cx) * MM, pb.val(cy) * MM, 0)
        if pt is None:
            raise RuntimeError(f"point failed in {self.name}")
        self._place(T(pt, "ISketchPoint"), cx, cy)

    def rect(self, cx, cy, w, h):
        self.calls.append(["rect", str(cx), str(cy), str(w), str(h)])
        if self.dry:
            return []
        return self._rect(cx, cy, w, h)

    def _rect(self, cx, cy, w, h):
        pb = self.pb
        x, y, W, H = pb.val(cx), pb.val(cy), pb.val(w), pb.val(h)
        segs = pb.doc.SketchManager.CreateCenterRectangle(x * MM, y * MM, 0, (x + W / 2) * MM, (y + H / 2) * MM, 0)
        lines = [T(s, "ISketchLine") for s in segs if T(s, "ISketchSegment").ConstructionGeometry is False]
        def mid(l):
            a, b = T(l.GetStartPoint2(), "ISketchPoint"), T(l.GetEndPoint2(), "ISketchPoint")
            return (a.X + b.X) / 2 / MM, (a.Y + b.Y) / 2 / MM, abs(a.Y - b.Y) < 1e-9
        top = max((l for l in lines if mid(l)[2]), key=lambda l: mid(l)[1])
        right = max((l for l in lines if not mid(l)[2]), key=lambda l: mid(l)[0])
        self.pending.append((self._dim([self._sel_seg(top)], x, y + H / 2 + 4), w, False))
        self.pending.append((self._dim([self._sel_seg(right)], x + W / 2 + 4, y), h, False))
        # centre point of the centre-rectangle
        pts = [T(p, "ISketchPoint") for p in self.sk.GetSketchPoints2()]
        # centre point of this rectangle: closest point not already used by an earlier shape
        free = [p for p in pts if not any(p._oleobj_ == u for u in self.used)]
        c = min(free, key=lambda p: math.hypot(p.X / MM - x, p.Y / MM - y))
        if math.hypot(c.X / MM - x, c.Y / MM - y) > 1e-6:
            # some sessions draw the construction diagonals but no centre point: add it at a diagonal's midpoint
            diag = next(T(s, "ISketchSegment") for s in segs if T(s, "ISketchSegment").ConstructionGeometry)
            c = T(pb.doc.SketchManager.CreatePoint(x * MM, y * MM, 0), "ISketchPoint")
            pb.doc.ClearSelection2(True)
            c.Select4(False, None)
            diag.Select4(True, None)
            pb.doc.SketchAddConstraints("sgATMIDDLE")
            pb.doc.ClearSelection2(True)
        assert math.hypot(c.X / MM - x, c.Y / MM - y) < 1e-6, f"centre point not found in {self.name}"
        self.used.append(c._oleobj_)
        self._place(c, cx, cy)
        corners = {}
        for l in lines:
            for p in (T(l.GetStartPoint2(), "ISketchPoint"), T(l.GetEndPoint2(), "ISketchPoint")):
                corners.setdefault((round(p.X / MM, 6), round(p.Y / MM, 6)), p)
        return list(corners.values())

    def rrect(self, cx, cy, w, h, r):
        """Centre rectangle with all four corners filleted to radius r (linked to an expression)."""
        pb = self.pb
        self.calls.append(["rrect", str(cx), str(cy), str(w), str(h), str(r)])
        if self.dry:
            return
        corners = self._rect(cx, cy, w, h)
        if len(corners) != 4:
            raise RuntimeError(f"rrect: found {len(corners)} corners in {self.name}")
        pb.doc.ClearSelection2(True)
        for i, p in enumerate(corners):
            p.Select4(i > 0, None)
        pb.doc.SketchFillet2(pb.val(r) * MM, C.swConstrainedCornerKeepGeometry)
        pb.doc.ClearSelection2(True)
        self.fillets.append(r)

    def polygon(self, pts):
        """Closed polyline in sketch coordinates (mm). Not dimension-linked: used only for
        small profile details whose values come from the parameters at build time."""
        self.calls.append(["polygon", [[round(x, 6), round(y, 6)] for x, y in pts]])
        if self.dry:
            return
        sm = self.pb.doc.SketchManager
        sm.AddToDB = True          # direct mode merges coincident endpoints into a closed loop
        n = len(pts)
        for i in range(n):
            (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
            if sm.CreateLine(x1 * MM, y1 * MM, 0, x2 * MM, y2 * MM, 0) is None:
                raise RuntimeError(f"line {i} failed in {self.name}")
        sm.AddToDB = False

    def _direct(self, make, what):
        sm = self.pb.doc.SketchManager
        sm.AddToDB = True          # direct mode merges coincident endpoints into one closed profile
        try:
            if make(sm) is None:
                raise RuntimeError(f"{what} failed in {self.name}")
        finally:
            sm.AddToDB = False

    def line(self, x1, y1, x2, y2):
        """A line of a profile (mm, not dimension-linked - like polygon)."""
        self.calls.append(["line", str(x1), str(y1), str(x2), str(y2)])
        if self.dry:
            return
        v = [self.pb.val(a) * MM for a in (x1, y1, x2, y2)]
        self._direct(lambda sm: sm.CreateLine(v[0], v[1], 0, v[2], v[3], 0), "line")

    def centerline(self, x1, y1, x2, y2):
        """The axis of a revolve (one per sketch)."""
        self.calls.append(["centerline", str(x1), str(y1), str(x2), str(y2)])
        if self.dry:
            return
        v = [self.pb.val(a) * MM for a in (x1, y1, x2, y2)]
        self._direct(lambda sm: sm.CreateCenterLine(v[0], v[1], 0, v[2], v[3], 0), "centerline")

    def arc(self, cx, cy, r, a0, a1):
        """An arc of a profile: centre, radius, from angle a0 to a1 (deg, counter-clockwise; not linked)."""
        self.calls.append(["arc", str(cx), str(cy), str(r), str(a0), str(a1)])
        if self.dry:
            return
        import math
        x, y, R = (self.pb.val(a) for a in (cx, cy, r))
        t0, t1 = (math.radians(self.pb.val(a)) for a in (a0, a1))
        p0 = (x + R * math.cos(t0), y + R * math.sin(t0))
        p1 = (x + R * math.cos(t1), y + R * math.sin(t1))
        self._direct(lambda sm: sm.CreateArc(x * MM, y * MM, 0, p0[0] * MM, p0[1] * MM, 0, p1[0] * MM, p1[1] * MM,
                                             0, 1), "arc")

    def circle(self, cx, cy, d):
        self.calls.append(["circle", str(cx), str(cy), str(d)])
        if self.dry:
            return
        pb = self.pb
        x, y, D = pb.val(cx), pb.val(cy), pb.val(d)
        seg = pb.doc.SketchManager.CreateCircleByRadius(x * MM, y * MM, 0, D / 2 * MM)
        self.pending.append((self._dim([self._sel_seg(seg)], x + D, y + D), d, False))
        ctr = T(T(seg, "ISketchArc").GetCenterPoint2(), "ISketchPoint")
        self._place(ctr, cx, cy)
