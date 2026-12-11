"""Assembly helpers: place parts by transform, interference check, picture, STL export, the held-by-mates gate
(check_held: more than one Fixed component or any floating one fails)."""
import os

import pythoncom
from win32com.client import VARIANT

try:                    # progress + stop points in the warm worker (swctl.py); absent in an old project copy
    from swctl import step as _step
except ImportError:
    def _step(*a, **k):
        pass
from sw_common import new_doc, save_as, T, swconst, OUT

C = swconst.constants
MM = 1e-3
IDENT = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def place(sw, items, path):
    """items: list of (part path, (axX, axY, axZ), origin_mm). Components are fixed in place."""
    mu = T(sw.GetMathUtility(), "IMathUtility")
    for f, _, _ in items:
        r = sw.OpenDoc6(f, C.swDocPART, C.swOpenDocOptions_Silent, "", 0, 0)
        assert r[0] is not None, f"cannot open {f}"
    doc = new_doc(sw, "asm")
    asm = T(doc, "IAssemblyDoc")
    sw.ActivateDoc3(doc.GetTitle(), False, 0, 0)
    comps = []
    for f, axes, o in items:
        c = T(asm.AddComponent5(f, 0, "", False, "", 0, 0, 0), "IComponent2")
        assert c is not None, f"AddComponent5 failed for {f}"
        xf = [v for a in axes for v in a] + [v * MM for v in o] + [1, 0, 0, 0]
        c.Transform2 = mu.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, xf))
        comps.append(c)
    doc.ClearSelection2(True)
    for c in comps:
        c.Select4(True, None, False)
    asm.FixComponent()
    doc.ClearSelection2(True)
    doc.ForceRebuild3(False)
    save_as(doc, path)
    return doc, asm, comps


def interferences(asm):
    mgr = T(asm.InterferenceDetectionManager, "IInterferenceDetectionMgr")
    mgr.TreatCoincidenceAsInterference = False
    mgr.IncludeMultibodyPartInterferences = False
    found = []
    for itf in (mgr.GetInterferences() or ()):
        itf = T(itf, "IInterference")
        names = frozenset(T(c, "IComponent2").Name2.rsplit("-", 1)[0] for c in itf.Components)
        found.append((names, itf.Volume / MM ** 3))
    mgr.Done()
    return found


def check_interference(asm, expected):
    """expected: {frozenset(names): approx volume mm3 or None (any)}. Returns list of problems."""
    problems = []
    found = {}
    _step("interference check")
    for names, vol in interferences(asm):         # one pair can touch in several places: sum them
        found[names] = found.get(names, 0.0) + vol
    found = list(found.items())
    for names, vol in found:
        exp = expected.get(names, "missing")
        ok = exp is None or (exp != "missing" and abs(vol - exp) <= max(0.5, 0.05 * exp))
        print(f"   interference {sorted(names)} {vol:.2f} mm3 -> {'expected' if ok else 'UNEXPECTED'}")
        if not ok:
            problems.append((names, vol))
    for names in expected:
        if not any(n == names for n, _ in found):
            problems.append((names, "expected interference not found"))
            print(f"   expected interference {sorted(names)} NOT found")
    if not found:
        print("   no interference")
    return problems


def picture(doc, path, view="*Isometric"):
    doc.ShowNamedView2(view, -1)
    doc.ViewZoomtofit2()
    doc.GraphicsRedraw2()
    ok, _, _ = doc.Extension.SaveAs(path, 0, 1, None, 0, 0)
    return ok and os.path.exists(path)


def export_stl(sw, part_path, stl_path):
    r = sw.OpenDoc6(part_path, C.swDocPART, C.swOpenDocOptions_Silent, "", 0, 0)
    d = T(r[0], "IModelDoc2")
    sw.ActivateDoc3(d.GetTitle(), False, 0, 0)       # STL export only works on the active document
    ok, _, _ = d.Extension.SaveAs(stl_path, 0, 1, None, 0, 0)
    return ok and os.path.exists(stl_path)


def stl_bbox(path):
    """Bounding box (mm) of a binary STL - confirms units and size of the exported file."""
    import struct
    b = open(path, "rb").read()
    n = struct.unpack("<I", b[80:84])[0]
    lo, hi = [1e9] * 3, [-1e9] * 3
    for i in range(n):
        v = struct.unpack("<12f", b[84 + 50 * i:84 + 50 * i + 48])[3:]
        for k in range(9):
            lo[k % 3] = min(lo[k % 3], v[k]); hi[k % 3] = max(hi[k % 3], v[k])
    return lo, hi, n


# ---------------------------------------------------------------------------------------------------------------
# ROADMAP 3: many components at the top level (2019-safe)
def place_many(sw, items, path, batch=100, new_doc_fn=None):
    """items: [(file path, (X', Y', Z'), origin mm[, configuration])]. Loads referenced files without windows
    (DocumentVisible False - opening ~46 visible documents crashed 2019), adds them with AddComponents3 in batches,
    fixes them, saves after every batch. Returns (doc, asm, comps)."""
    import time
    from sw_common import new_doc as _new
    files = sorted(set(i[0] for i in items))
    try:
        sw.DocumentVisible(False, C.swDocPART)
        sw.DocumentVisible(False, C.swDocASSEMBLY)
        for k, f in enumerate(files, 1):
            _step(f"open {os.path.basename(f)}", k, len(files))
            kind = C.swDocASSEMBLY if f.lower().endswith(".sldasm") else C.swDocPART
            if sw.OpenDoc6(f, kind, C.swOpenDocOptions_Silent, "", 0, 0)[0] is None:
                raise RuntimeError(f"cannot open {f}")
    finally:
        sw.DocumentVisible(True, C.swDocPART)
        sw.DocumentVisible(True, C.swDocASSEMBLY)
    doc = (new_doc_fn or _new)(sw, "asm")
    asm = T(doc, "IAssemblyDoc")
    sw.ActivateDoc3(doc.GetTitle(), False, 0, 0)
    doc.FeatureManager.EnableFeatureTree = False
    comps = []
    for s in range(0, len(items), batch):
        chunk = items[s:s + batch]
        _step(f"place components {s + 1}-{s + len(chunk)}", s + len(chunk), len(items))
        xf = []
        for it in chunk:
            xf += [v for a in it[1] for v in a] + [v * MM for v in it[2]] + [1.0, 0.0, 0.0, 0.0]
        res = asm.AddComponents3(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [it[0] for it in chunk]),
                                 VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, xf),
                                 VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [""] * len(chunk)))
        got = [T(c, "IComponent2") for c in (res or ())]
        if len(got) != len(chunk):
            raise RuntimeError(f"AddComponents3 returned {len(got)} of {len(chunk)}")
        for c, it in zip(got, chunk):
            if len(it) > 3 and it[3]:
                c.ReferencedConfiguration = it[3]
        doc.ClearSelection2(True)
        for c in got:
            c.Select4(True, None, False)
        asm.FixComponent()
        doc.ClearSelection2(True)
        comps += got
        save_as(doc, path)
    doc.FeatureManager.EnableFeatureTree = True
    doc.ForceRebuild3(False)
    save_as(doc, path)
    return doc, asm, comps


# ---------------------------------------------------------------------------------------------------------------
# ROADMAP 2: mates on named reference geometry (sub-assemblies), checked against the expected transform
def _sel(doc, name, typ, append, mark):
    ok = doc.Extension.SelectByID2(name, typ, 0, 0, 0, append, mark, None, 0)
    if not ok:
        raise RuntimeError(f"select failed: {name} ({typ})")


def _mate(doc, kind, align, ents, flip=False, dist=0.0, lock=False, ratio=(0, 0)):
    """ents: [(name, type)] selected with mark 1 (pitfall 18/31: marks matter for mates). ratio: gear mates only."""
    asm = T(doc, "IAssemblyDoc")
    doc.ClearSelection2(True)
    for k, (n, t) in enumerate(ents):
        _sel(doc, n, t, k > 0, 1)
    r = asm.AddMate5(kind, align, flip, dist * MM, dist * MM, dist * MM, ratio[0], ratio[1], 0, 0, 0, False, lock, 0)
    mate, err = (r if isinstance(r, tuple) else (r, None))
    doc.ClearSelection2(True)
    if mate is None:
        raise RuntimeError(f"mate failed ({kind}) on {ents}: error {err}")
    return mate


def mate_concentric(doc, a, b, align=None, lock=True):
    """a, b: ('AX_HOLE1@NH-POLE-3IN-1@SA-PERIM', 'AXIS') or cylindrical faces ('...', 'FACE')."""
    return _mate(doc, C.swMateCONCENTRIC, C.swMateAlignALIGNED if align is None else align, [a, b], lock=lock)


def mate_coincident(doc, a, b, align=None, dist=0.0):
    kind = C.swMateCOINCIDENT if not dist else C.swMateDISTANCE
    return _mate(doc, kind, C.swMateAlignALIGNED if align is None else align, [a, b], dist=dist)


def mate_gear(doc, a, b, teeth_a, teeth_b, reverse=False):
    """Gear mate: a, b = the two gears' axes ('AX_GEAR@SUN-1@BOX', 'AXIS') or cylindrical faces. Ratio teeth_a :
    teeth_b. External pair (sun-planet): the gears turn opposite ways; internal pair (planet-ring): the same way -
    if the motion check shows the wrong sense, flip `reverse`. A gear mate only couples rotation: every gear still
    needs its concentric mate, and must NOT be locked by plane / angle mates (it would not turn at all).
    Prove it with motion_check() - a gear mate in the tree is not proof that the gears turn."""
    return _mate(doc, C.swMateGEAR, C.swMateAlignALIGNED, [a, b], flip=reverse, ratio=(teeth_a, teeth_b))


def planetary_ratios(z_sun, z_planet, z_ring, fixed="ring"):
    """Expected rotation of each member per 1 turn of the input (Willis), for motion_check. fixed="ring": input
    sun -> {"carrier": Zs/(Zs+Zr), "planet": absolute spin of a planet}. Checks the meshing conditions too:
    Zr = Zs + 2 Zp, and (Zs + Zr) / n_planets whole (the caller checks the second with its planet count)."""
    if z_ring != z_sun + 2 * z_planet:
        raise ValueError(f"teeth do not mesh: Zr {z_ring} != Zs + 2 Zp = {z_sun + 2 * z_planet}")
    if fixed != "ring":
        raise ValueError("only a fixed ring is handled")
    carrier = z_sun / (z_sun + z_ring)
    planet = carrier * (1 - z_ring / z_planet)        # (wr - wc)/(wp - wc) = Zp/Zr with wr = 0
    return {"carrier": carrier, "planet": planet}


def parse_motion(spec):
    """'SUN-1:CARRIER-1=0.2,PLANET-1=-0.333,RING-1=0' -> ("SUN-1", {"CARRIER-1": 0.2, ...}). A follower without
    '=ratio' only has to move (None). Ratio = follower angle / driver angle, signed (+ same sense)."""
    if ":" not in spec:
        raise ValueError("--motion DRIVER:FOLLOWER=RATIO,... (component names as in the tree, e.g. SUN-1)")
    driver, rest = spec.split(":", 1)
    follow = {}
    for item in filter(None, (x.strip() for x in rest.split(","))):
        name, _, r = item.partition("=")
        follow[name.strip()] = float(r) if r.strip() else None
    return driver.strip(), follow


def _rodrigues(v, axis, ang):
    import math
    c, s = math.cos(ang), math.sin(ang)
    k = axis
    dot = sum(a * b for a, b in zip(k, v))
    cr = (k[1] * v[2] - k[2] * v[1], k[2] * v[0] - k[0] * v[2], k[0] * v[1] - k[1] * v[0])
    return [v[i] * c + cr[i] * s + k[i] * dot * (1 - c) for i in range(3)]


def _unit(v):
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v]


def rotated(data, axis, center_mm, deg):
    """A Transform2.ArrayData (rows = the component's X, Y, Z axes in assembly coordinates, then the origin in m)
    turned by deg about the assembly line through center_mm along axis. Pure math."""
    import math
    k, ang = _unit(axis), math.radians(deg)
    rows = [_rodrigues(list(data[3 * i:3 * i + 3]), k, ang) for i in range(3)]
    c = [x * MM for x in center_mm]
    o = _rodrigues([data[9 + i] - c[i] for i in range(3)], k, ang)
    return [v for r in rows for v in r] + [o[i] + c[i] for i in range(3)] + list(data[12:16] or [1, 0, 0, 0])


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _square_row(data, axis):
    """Index of the component axis (0=X, 1=Y, 2=Z) most square to `axis`. A part turning about a line parallel to
    `axis` has TWO such rows; pick it once and keep it, or the angle jumps by 90 deg on numeric noise (live
    2026-12-10)."""
    k = _unit(axis)
    return min(range(3), key=lambda i: abs(_dot(data[3 * i:3 * i + 3], k)))


def spin(data, axis, row=None):
    """Angle (deg, -180..180) of one of the component's axes (`row`, default the one most square to `axis`) about
    `axis`, against a fixed assembly direction. Compare two with the SAME row (see turn()) to get how far a part
    turned - a planet's own spin too, its axis stays parallel."""
    import math
    k = _unit(axis)
    if row is None:
        row = _square_row(data, k)
    r = list(data[3 * row:3 * row + 3])
    d = _dot(r, k)
    u = [r[i] - d * k[i] for i in range(3)]
    # a fixed reference square to k: the assembly axis least aligned with k
    ref = min(([1, 0, 0], [0, 1, 0], [0, 0, 1]), key=lambda e: abs(_dot(e, k)))
    d = _dot(ref, k)
    e1 = _unit([ref[i] - d * k[i] for i in range(3)])
    e2 = [k[1] * e1[2] - k[2] * e1[1], k[2] * e1[0] - k[0] * e1[2], k[0] * e1[1] - k[1] * e1[0]]
    return math.degrees(math.atan2(_dot(u, e2), _dot(u, e1)))


def turn(before, after, axis):
    """How far (deg, -180..180) a component turned about `axis` between two Transform2.ArrayData - the same row
    measured in both. Steps must stay under 180 deg for a follower; motion_check walks in small steps and adds."""
    row = _square_row(before, axis)
    return _delta(spin(before, axis, row), spin(after, axis, row))


def _delta(a, b):
    d = (b - a + 180.0) % 360.0 - 180.0
    return d


def judge_motion(driver_turned, followers, expected, tol=0.02):
    """Pure: driver_turned = (asked deg, measured deg); followers {name: measured deg}; expected {name: ratio or
    None}. -> list of problems (empty = the mechanism moves as designed)."""
    asked, got = driver_turned
    probs = []
    if abs(got - asked) > max(0.05, abs(asked) * tol):
        probs.append(f"driver turned {got:.2f} deg of the {asked:g} asked - it is locked or blocked "
                     "(plane / angle mates on a part that should turn?)")
        return probs
    for name, ratio in expected.items():
        m = followers.get(name)
        if m is None:
            probs.append(f"{name}: not in the assembly")
            continue
        if ratio is None:
            if abs(m) < 0.05:
                probs.append(f"{name} did not move (expected to move)")
            continue
        want = ratio * got
        if abs(m - want) > max(0.05, abs(want) * tol):
            probs.append(f"{name} turned {m:.2f} deg, expected {want:.2f} (ratio {ratio:g})")
    return probs


def moved_alone(rows, expected):
    """Pure: the driver turned but nothing that should move did, at every angle -> the drag did not go through the
    mates (seen live 2026-12-10: SetTransformAndSolve2 on one part of a gear train moved it alone, while dragging
    another part drove the whole train). Not the same failure as a locked driver."""
    movers = [n for n, r in expected.items() if r is None or abs(r) > 1e-9]
    if not movers or not rows:
        return False
    for r in rows:
        if "followers" not in r or any("locked or blocked" in p for p in r.get("problems", [])):
            return False
        if any(abs(r["followers"].get(n, 0.0)) >= 0.05 for n in movers):
            return False
    return True


def rebase(expected, old_driver, new_driver):
    """Pure: the same mechanism seen from another driver. Ratios are turn / old driver's turn; divide by the new
    driver's ratio. The old driver gets 1/ratio; 'must move' (None) and 'must stay' (0) keep their meaning."""
    r = expected[new_driver]
    out = {old_driver: 1.0 / r}
    for n, v in expected.items():
        if n != new_driver:
            out[n] = v if v is None or v == 0 else v / r
    return out


def motion_check(sw, doc, driver, expected, axis=(0, 0, 1), center_mm=(0, 0, 0), angles=(15.0, 40.0),
                 interference=False, tol=0.02, designed=(), step=10.0, retry=True):
    """Definition of done for a mechanism: turn `driver` (a component name, e.g. "SUN-1") about the assembly line
    (center_mm, axis) to each angle, let the mates solve (SetTransformAndSolve2 = the user dragging it), and check
    that every follower turned by ratio x the driver (expected {name: ratio | None = must move | 0 = must stay}).
    The driver walks there in steps of at most `step` deg and every part's turn is added up, so a follower that
    turns past 180 deg is still measured right. With interference=True also lists the interfering pairs at the
    start and at every angle (a gear that clears at 0 deg can still hit at 7 deg); designed = pairs that may overlap
    ("PIN-1 / HUB-1", names sorted).
    If the driver turned ALONE (nothing followed), retry=True drives the first follower whose origin is on the line
    instead, with the ratios rebased; the result says so in "note". The driver is put back where it was.
    -> {"ok", "rows", "problems", "driver", "note"?}."""
    asm = T(doc, "IAssemblyDoc")
    comps = {T(c, "IComponent2").Name2: T(c, "IComponent2") for c in (asm.GetComponents(False) or [])}
    if driver not in comps:
        raise RuntimeError(f"motion_check: no component {driver} (have {sorted(comps)[:12]})")
    mu = T(sw.GetMathUtility(), "IMathUtility")

    def data(c):
        return list(T(c.Transform2, "IMathTransform").ArrayData)

    def move(drv, arr):
        xf = mu.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr))
        ok = drv.SetTransformAndSolve2(xf)
        doc.GraphicsRedraw2()
        return ok

    def itf():
        pairs = {}
        for names, vol in interferences(asm):
            pairs[names] = pairs.get(names, 0.0) + vol
        return {" / ".join(sorted(n)): round(v, 2) for n, v in pairs.items()}

    def walk(name, exp):
        drv = comps[name]
        start = data(drv)
        watch = [n for n in exp if n in comps]
        last = {n: data(comps[n]) for n in watch + [name]}
        total = {n: 0.0 for n in last}
        rows, at = [], 0.0
        if interference:
            rows.append({"angle": 0.0, "interference": itf()})
        try:
            for k, ang in enumerate(sorted(angles, key=abs)):
                _step(f"turn {name} {ang:g} deg", k + 1, len(angles))
                n_steps = max(1, int(-(-abs(ang - at) // step)))
                for j in range(1, n_steps + 1):
                    move(drv, rotated(start, axis, center_mm, at + (ang - at) * j / n_steps))
                    for n in last:
                        now = data(comps[n])
                        total[n] += turn(last[n], now, axis)
                        last[n] = now
                at = ang
                fol = {n: total[n] for n in watch}
                row = {"angle": ang, "driver": round(total[name], 3),
                       "followers": {n: round(v, 3) for n, v in fol.items()}}
                row["problems"] = judge_motion((ang, total[name]), fol, exp, tol)
                if interference:
                    row["interference"] = itf()
                rows.append(row)
        finally:
            try:
                move(drv, start)
            except Exception:
                pass
        return rows

    def problems_of(rows):
        probs = [f"at {r['angle']:g} deg: {p}" for r in rows for p in r.get("problems", [])]
        ok_pairs = {" / ".join(sorted(p.split(" / "))) for p in designed}
        for r in rows:
            bad = {p: v for p, v in (r.get("interference") or {}).items() if p not in ok_pairs}
            if bad:
                probs.append(f"at {r['angle']:g} deg: interference {bad} mm3 - moving parts must clear")
        return probs

    rows = walk(driver, expected)
    if not moved_alone(rows, expected):
        probs = problems_of(rows)
        return {"ok": not probs, "rows": rows, "problems": probs, "driver": driver}

    alone = (f"{driver} turned alone - nothing followed it, so the mates did not carry the drag "
             "(its interference at those angles is from that, not from the design)")
    c = [x * MM for x in center_mm]
    k = _unit(axis)

    def on_line(n):
        o = data(comps[n])[9:12]
        v = [o[i] - c[i] for i in range(3)]
        d = _dot(v, k)
        return sum((v[i] - d * k[i]) ** 2 for i in range(3)) ** 0.5 < 0.5 * MM
    cands = [n for n, r in expected.items() if n in comps and r not in (None, 0) and on_line(n)] if retry else []
    if not cands:
        return {"ok": False, "rows": rows, "driver": driver,
                "problems": [alone + "; no other part on the line to drive - check the mates, or try --motion "
                             "with another driver"]}
    alt = cands[0]
    exp2 = rebase(expected, driver, alt)
    rows2 = walk(alt, exp2)
    probs = problems_of(rows2)
    if moved_alone(rows2, exp2):
        probs = [alone, f"{alt} also turned alone - the mates do not connect the moving parts"]
    return {"ok": not probs, "rows": rows2, "problems": probs, "driver": alt,
            "note": alone + f"; checked by driving {alt} instead (ratios rebased)", "first_try": rows}



# ---------------------------------------------------------------------------------------------------------------
# Linear drives and travel limits (2026-12-10 vise: a screw drive the gate could not check, a screw mate whose pitch
# stayed 1 mm/turn, and a moving jaw that could be dragged out of the body and through solid parts - "done" anyway).
# General rules: every part that moves gets limits, and is checked over its WHOLE range, not where it happens to be.
def parse_travel(spec):
    """'MOVING-JAW-1:x:43:143' or 'ARM-1:z:-30:90:turn' -> {"part", "axis", "range", "kind"}. slide: the
    component origin's position along the assembly axis, mm. turn: degrees from where it is now."""
    bits = [b.strip() for b in spec.split(":")]
    if len(bits) not in (4, 5):
        raise ValueError("--travel PART:AXIS:MIN:MAX[:slide|turn] (e.g. JAW-1:x:43:143)")
    kind = bits[4] if len(bits) == 5 else "slide"
    if kind not in ("slide", "turn"):
        raise ValueError(f"travel kind {kind!r}: slide or turn")
    lo, hi = sorted((float(bits[2]), float(bits[3])))
    return {"part": bits[0], "axis": axis_of(bits[1]), "range": (lo, hi), "kind": kind}


def axis_of(a):
    if isinstance(a, (list, tuple)):
        return tuple(float(v) for v in a)
    v = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}.get(str(a).lower())
    return v if v else tuple(float(x) for x in str(a).split(","))


def translated(data, axis, mm):
    k = _unit(axis)
    return list(data[:9]) + [data[9 + i] + k[i] * mm * MM for i in range(3)] + list(data[12:16] or [1, 0, 0, 0])


def judge_travel(rng, reached, tol):
    """Pure. rng (lo, hi); reached {"lo", "hi", "past_lo", "past_hi"}: where the part ended when dragged to each
    end and past it. -> problems. A part that goes past an end has no stop (a limit mate, a hard face); a part that
    cannot reach an end is blocked inside its designed range."""
    lo, hi = rng
    p = []
    if reached["past_hi"] > hi + tol:
        p.append(f"no stop past {hi:g}: dragged on to {reached['past_hi']:.2f} - add a limit mate (or a stop face)")
    if reached["past_lo"] < lo - tol:
        p.append(f"no stop past {lo:g}: dragged on to {reached['past_lo']:.2f} - add a limit mate (or a stop face)")
    if abs(reached["hi"] - hi) > tol:
        p.append(f"cannot reach {hi:g}: stopped at {reached['hi']:.2f}")
    if abs(reached["lo"] - lo) > tol:
        p.append(f"cannot reach {lo:g}: stopped at {reached['lo']:.2f}")
    return p


def travel_check(sw, doc, part, axis, rng, kind="slide", center_mm=(0, 0, 0), samples=3, interference=True,
                 designed=(), over=None, tol=None):
    """Definition of done for anything that moves: drag `part` (SetTransformAndSolve2 = the user dragging it) in
    small steps to each end of its designed range and past it. It must reach both ends, stop at them (limit mate
    / stop face), and clear every other part at the ends and `samples` points between (designed = pairs that may
    overlap, "A-1 / B-1"). slide: range = the origin's position along axis (mm, assembly). turn: range = degrees
    from where it is now, about the line (center_mm, axis). The part is put back. -> {"ok", "problems", "reached",
    "interference"}."""
    asm = T(doc, "IAssemblyDoc")
    comps = {T(c, "IComponent2").Name2: T(c, "IComponent2") for c in (asm.GetComponents(False) or [])}
    if part not in comps:
        raise RuntimeError(f"travel_check: no component {part} (have {sorted(comps)[:12]})")
    comp, mu = comps[part], T(sw.GetMathUtility(), "IMathUtility")
    lo, hi = rng
    span = max(hi - lo, 1e-6)
    over = over if over is not None else max(5.0 if kind == "slide" else 10.0, 0.1 * span)
    tol = tol if tol is not None else (0.05 if kind == "slide" else 0.2)
    step = 5.0 if kind == "slide" else 10.0
    k = _unit(axis)
    start = list(T(comp.Transform2, "IMathTransform").ArrayData)
    state = {"pos": _dot(start[9:12], k) / MM if kind == "slide" else 0.0, "last": start}

    def read():
        now = list(T(comp.Transform2, "IMathTransform").ArrayData)
        if kind == "slide":
            state["pos"] = _dot(now[9:12], k) / MM
        else:
            state["pos"] += turn(state["last"], now, k)
        state["last"] = now
        return state["pos"]

    def go(target):
        """Walk toward target in steps; stop when the part no longer follows (it hit a stop)."""
        n = max(1, int(-(-abs(target - state["pos"]) // step)))
        for _ in range(n):
            here = state["pos"]
            want = here + (target - here) / n if n else target
            n -= 1
            d = state["last"]
            arr = translated(d, k, want - here) if kind == "slide" else rotated(d, k, center_mm, want - here)
            comp.SetTransformAndSolve2(mu.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr)))
            if abs(read() - want) > tol:
                break
        doc.GraphicsRedraw2()
        return state["pos"]

    ok_pairs = {" / ".join(sorted(p.split(" / "))) for p in designed}
    hits = {}

    def itf(at):
        if not interference:
            return
        bad = {}
        for names, vol in interferences(asm):
            key = " / ".join(sorted(names))
            if key not in ok_pairs:
                bad[key] = round(bad.get(key, 0.0) + vol, 2)
        if bad:
            hits[f"{at:g}"] = bad
    reached = {}
    try:
        _step(f"{part}: to {lo:g}", 1, 4)
        reached["lo"] = go(lo)
        itf(reached["lo"])
        _step(f"{part}: across the range", 2, 4)
        for j in range(1, samples + 1):
            itf(go(lo + span * j / (samples + 1)))
        _step(f"{part}: to {hi:g}", 3, 4)
        reached["hi"] = go(hi)
        itf(reached["hi"])
        _step(f"{part}: past the ends", 4, 4)
        reached["past_hi"] = go(hi + over)
        go(hi)
        go(lo)
        reached["past_lo"] = go(lo - over)
    finally:
        try:
            comp.SetTransformAndSolve2(mu.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, start)))
            doc.GraphicsRedraw2()
        except Exception:
            pass
    probs = [f"{part}: {p}" for p in judge_travel((lo, hi), reached, tol)]
    probs += [f"{part} at {at}: interference {b} mm3 - a moving part must clear over its whole range"
              for at, b in hits.items()]
    return {"ok": not probs, "problems": probs, "reached": {n: round(v, 3) for n, v in reached.items()},
            "interference": hits, "part": part, "kind": kind, "range": [lo, hi]}


def linear_check(sw, doc, driver, follower, mm_per_turn, axis, center_mm=(0, 0, 0), slide_axis=None,
                 degrees=(90.0, 360.0), tol=0.02):
    """A screw / rack drive: turn `driver` about (center_mm, axis) and measure how far `follower` slid along
    slide_axis (default: axis). Expected |mm_per_turn| x turns (the sign is the thread's hand). If the driver turns
    alone, the follower is dragged instead and the driver's turn is measured. -> {"ok", "problems", "rows",
    "measured_mm_per_turn"}."""
    asm = T(doc, "IAssemblyDoc")
    comps = {T(c, "IComponent2").Name2: T(c, "IComponent2") for c in (asm.GetComponents(False) or [])}
    for n in (driver, follower):
        if n not in comps:
            raise RuntimeError(f"linear_check: no component {n} (have {sorted(comps)[:12]})")
    mu = T(sw.GetMathUtility(), "IMathUtility")
    k, s = _unit(axis), _unit(slide_axis or axis)
    d_c, f_c = comps[driver], comps[follower]

    def data(c):
        return list(T(c.Transform2, "IMathTransform").ArrayData)

    def put(c, arr):
        c.SetTransformAndSolve2(mu.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr)))

    d0, f0 = data(d_c), data(f_c)
    rows = []
    try:
        turned, last = 0.0, d0
        for deg in sorted(degrees):
            while turned < deg - 1e-9:
                put(d_c, rotated(d0, k, center_mm, min(deg, turned + 10.0)))
                now = data(d_c)
                moved = turn(last, now, k)
                turned += moved
                last = now
                if abs(moved) < 0.1:           # the driver does not turn (locked): stop, it is judged below
                    break
            slid = (_dot(data(f_c)[9:12], s) - _dot(f0[9:12], s)) / MM
            rows.append({"driver_deg": round(turned, 3), "follower_mm": round(slid, 4)})
        alone = all(abs(r["follower_mm"]) < 1e-3 for r in rows)
        if alone:                       # drag the follower by one pitch and read the driver
            put(d_c, d0)
            turned, last = 0.0, data(d_c)
            for j in range(1, 11):
                put(f_c, translated(f0, s, abs(mm_per_turn) * j / 10.0))
                now = data(d_c)
                turned += turn(last, now, k)
                last = now
            slid = (_dot(data(f_c)[9:12], s) - _dot(f0[9:12], s)) / MM
            rows.append({"driver_deg": round(turned, 3), "follower_mm": round(slid, 4), "dragged": follower})
    finally:
        for c, arr in ((d_c, d0), (f_c, f0)):
            try:
                put(c, arr)
            except Exception:
                pass
        doc.GraphicsRedraw2()
    probs, got = [], None
    r = rows[-1]
    if abs(r["driver_deg"]) < 1e-3 or abs(r["follower_mm"]) < 1e-4:
        probs.append(f"{driver} -> {follower}: nothing followed (turned {r['driver_deg']:g} deg, slid "
                     f"{r['follower_mm']:g} mm) - the drive mate does not connect them")
    else:
        got = abs(r["follower_mm"]) / (abs(r["driver_deg"]) / 360.0)
        if abs(got - abs(mm_per_turn)) > abs(mm_per_turn) * tol:
            probs.append(f"{driver} -> {follower}: {got:.3f} mm per turn, expected {abs(mm_per_turn):g}")
    return {"ok": not probs, "problems": probs, "rows": rows,
            "measured_mm_per_turn": round(got, 4) if got is not None else None}


def face_at(comp, p_mm, tol_mm=1e-3):
    """The face of an assembly component that passes through a point given in the PART's own coordinates (mm) -
    picking by geometry needs no names inside the part, and works inside sub-assemblies (live 2026-12-10: named
    planes 'PL@PART-1' were not found from the parent assembly; error-51 mates on guessed faces)."""
    comp = T(comp, "IComponent2")
    a = list(T(comp.Transform2, "IMathTransform").ArrayData)
    x, y, z = (v * MM for v in p_mm)
    world = (x * a[0] + y * a[3] + z * a[6] + a[9], x * a[1] + y * a[4] + z * a[7] + a[10],
             x * a[2] + y * a[5] + z * a[8] + a[11])
    body = comp.GetBody()                           # live-tested in the vise build (one body per part)
    faces = [T(f, "IFace2") for f in ((T(body, "IBody2").GetFaces() or ()) if body is not None else ())]
    best = None
    for p in ((x, y, z), world):                    # part space first (as live), then assembly space
        for f in faces:
            q = f.GetClosestPointOn(*p)
            if q is None:
                continue
            d = sum((q[i] - p[i]) ** 2 for i in range(3)) ** 0.5
            if best is None or d < best[0]:
                best = (d, f)
        if best and best[0] <= tol_mm * MM:
            break
    if best is None or best[0] > tol_mm * MM:
        raise RuntimeError(f"face_at: no face through {p_mm} on {comp.Name2} "
                           f"(nearest {best[0] / MM:.3f} mm)" if best else f"face_at: {comp.Name2} has no body")
    return best[1]


def select_entities(doc, ents, mark=1):
    """Select faces / edges (COM entities, e.g. from face_at) and reference features (("feat", comp, "Top Plane"))
    for a mate. Raises on the first one that does not select."""
    doc.ClearSelection2(True)
    sm = T(doc.SelectionManager, "ISelectionMgr")
    for e in ents:
        if isinstance(e, tuple) and e and e[0] == "feat":
            f = T(e[1], "IComponent2").FeatureByName(e[2])
            ok = f is not None and T(f, "IFeature").Select2(True, mark)
        else:
            sd = T(sm.CreateSelectData(), "ISelectData")
            sd.Mark = mark
            ok = T(e, "IEntity").Select4(True, sd)
        if not ok:
            raise RuntimeError(f"select failed: {e}")


def mate_entities(doc, kind, ents, align=None, flip=False, dist=0.0, lock=False, limits=None):
    """Mate on entities (select_entities). align default CLOSEST: the parts stay where they were placed. limits=
    (min_mm, max_mm) with kind swMateDISTANCE makes a LIMIT mate - a slide's travel stop."""
    select_entities(doc, ents)
    asm = T(doc, "IAssemblyDoc")
    lo, hi = (limits if limits else (dist, dist))
    r = asm.AddMate5(kind, C.swMateAlignCLOSEST if align is None else align, flip, dist * MM, hi * MM, lo * MM,
                     0, 0, 0, 0, 0, False, lock, 0)
    mate, err = (r if isinstance(r, tuple) else (r, None))
    doc.ClearSelection2(True)
    if mate is None:
        why = ADD_MATE_ERRORS.get(err, "")
        raise RuntimeError(f"mate {kind} failed: error {err}{' ' + why if why else ''} - these two may already be "
                           f"held that way (redundant / over-defined: see `comp` mates) or the faces do not fit "
                           f"this mate kind")
    return mate


ADD_MATE_ERRORS = {0: "(unknown - SolidWorks gave no reason)", 2: "(wrong mate type for these entities)",
                   3: "(wrong alignment)", 4: "(wrong selections)", 5: "(the assembly would be over-defined)"}


def mate_limit(doc, a, b, min_mm, max_mm, now_mm=None):
    """Travel stop: a limit distance mate between two parallel faces (a on the moving part, b on the frame), so
    the part cannot be dragged out of its range. now_mm = the distance where it sits now (default min). Prove it
    with travel_check(); SolidWorks clamps a drag at the limits."""
    return mate_entities(doc, C.swMateDISTANCE, [a, b], dist=min_mm if now_mm is None else now_mm,
                         limits=(min_mm, max_mm))


def _delete_feature(doc, feat):
    doc.ClearSelection2(True)
    T(feat, "IFeature").Select2(False, 0)
    doc.EditDelete()


def mate_screw(sw, doc, a, b, mm_per_turn, driver, follower, axis, center_mm=(0, 0, 0)):
    """Screw mate with a MEASURED pitch. a, b: cylindrical faces (face_at) of the screw and the nut / bore.
    Live 2026-12-10 (SW 2027, 2019 type library): IScrewMateFeatureData.RevolutionVal was ignored on create and on
    ModifyDefinition - the mate came out 1 mm/turn. So each route is tried, measured with linear_check, and the
    first that gives the pitch is kept; the others are deleted. -> {"ok", "route", "measured_mm_per_turn",
    "tried"}; not ok = set the pitch by hand (Mates > the screw mate > Edit Feature > Distance/revolution)."""
    asm = T(doc, "IAssemblyDoc")
    p = abs(mm_per_turn) * MM

    def by_data(late):
        md = asm.CreateMateData(C.swMateSCREW)
        md = T(md, "IScrewMateFeatureData") if not late else __import__("win32com.client").client.dynamic.Dispatch(
            getattr(md, "_oleobj_", md))
        md.EntitiesToMate = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [a, b])
        md.RevolutionType = 1            # distance per revolution
        md.RevolutionVal = p
        return asm.CreateMate(md)

    def by_addmate(ratio):
        select_entities(doc, [a, b])
        r = asm.AddMate5(C.swMateSCREW, C.swMateAlignCLOSEST, False, p, p, p, *(ratio or (0, 0)), 0, 0, 0,
                         False, False, 0)
        doc.ClearSelection2(True)
        return r[0] if isinstance(r, tuple) else r
    routes = [("mate data", lambda: by_data(False)), ("mate data, late bound", lambda: by_data(True)),
              ("AddMate5 distance", lambda: by_addmate(None)), ("AddMate5 ratio", lambda: by_addmate((1, p)))]
    tried = []
    for name, make in routes:
        try:
            m = make()
        except Exception as e:
            tried.append({"route": name, "error": repr(e)[:120]})
            continue
        if m is None:
            tried.append({"route": name, "error": "no mate"})
            continue
        doc.ForceRebuild3(False)
        res = linear_check(sw, doc, driver, follower, mm_per_turn, axis, center_mm, degrees=(90.0,))
        tried.append({"route": name, "measured_mm_per_turn": res["measured_mm_per_turn"]})
        if res["ok"]:
            return {"ok": True, "route": name, "measured_mm_per_turn": res["measured_mm_per_turn"], "tried": tried}
        _delete_feature(doc, m)
    return {"ok": False, "route": None, "measured_mm_per_turn": None, "tried": tried,
            "todo": f"set the pitch by hand: Mates > the screw mate > Edit Feature > Distance/revolution = "
                    f"{abs(mm_per_turn):g} mm"}


def mate_errors(doc):
    """Error codes of every mate in the assembly (the Mates folder must be clean)."""
    bad = []
    f = doc.FirstFeature()
    while f is not None:
        f = T(f, "IFeature")
        if f.GetTypeName2() == "MateGroup":
            m = f.GetFirstSubFeature()
            while m is not None:
                m = T(m, "IFeature")
                code, warn = m.GetErrorCode2()
                if code or warn:
                    bad.append((m.Name, code, warn))
                m = m.GetNextSubFeature()
        f = f.GetNextFeature()
    return bad


def transform_error(comp, axes, origin_mm):
    """Max deviation (mm, deg) of a component's solved transform from the expected one (flipped mates pass
    the rebuild but fail here)."""
    import math
    d = list(T(comp.Transform2, "IMathTransform").ArrayData)
    dpos = max(abs(d[9 + k] / MM - origin_mm[k]) for k in range(3))
    dang = 0.0
    for i in range(3):
        got = d[3 * i:3 * i + 3]
        dot = sum(g * e for g, e in zip(got, axes[i]))
        dang = max(dang, math.degrees(math.acos(max(-1.0, min(1.0, dot)))))
    return dpos, dang


# ---------------------------------------------------------------------------------------------------------------
# Component linear pattern (SolidWorks 2019, verified 10/11/2026 - proto_pattern2/3).
# The ONLY recipe that worked: seed components selected with MARK 1, direction-1 axis MARK 2, direction-2 axis MARK 4,
# then FeatureManager.FeatureLinearPattern2. (CreateDefinition(swFmLocalLPattern)+CreateFeature returned None;
# FeatureLinearPattern5 by selection with other marks did nothing.) Count / spacing of an EXISTING pattern change
# through its definition (AccessSelections + ModifyDefinition), no rebuild of anything.
def linear_pattern(doc, seeds, axis1, n1, s1_mm, axis2=None, n2=1, s2_mm=0.0, flip1=False, flip2=False, name=None):
    """seeds: IComponent2 list; axis1/axis2: IFeature (reference axis). Returns the pattern IFeature or raises."""
    sm = T(doc.SelectionManager, "ISelectionMgr")
    doc.ClearSelection2(True)
    for k, c in enumerate(seeds):
        sd = T(sm.CreateSelectData(), "ISelectData")
        sd.Mark = 1
        c.Select4(k > 0, sd, False)
    axis1.Select2(True, 2)
    if axis2 is not None:
        axis2.Select2(True, 4)
    f = doc.FeatureManager.FeatureLinearPattern2(int(n1), s1_mm * MM, int(n2), s2_mm * MM, flip1, flip2,
                                                  "NULL", "NULL", False)
    doc.ClearSelection2(True)
    if f is None:
        raise RuntimeError("component linear pattern not created")
    f = T(f, "IFeature")
    if name:
        f.Name = name
    return f


def modify_pattern(doc, feat, n1=None, s1_mm=None, n2=None, s2_mm=None):
    """Change count / spacing of an existing component linear pattern in place."""
    data = T(feat.GetDefinition(), "ILocalLinearPatternFeatureData")
    if not data.AccessSelections(doc, None):
        raise RuntimeError(f"cannot access {feat.Name}")
    if n1 is not None:
        data.D1TotalInstances = int(n1)
    if s1_mm is not None:
        data.D1Spacing = s1_mm * MM
    if n2 is not None:
        data.D2TotalInstances = int(n2)
    if s2_mm is not None:
        data.D2Spacing = s2_mm * MM
    if not feat.ModifyDefinition(data, doc, None):
        raise RuntimeError(f"ModifyDefinition failed on {feat.Name}")
    doc.ForceRebuild3(False)


# ---------------------------------------------------------------------------------------------------------------
# Design-intent assemblies (v2): a skeleton part, seeds MATED to it, patterns driven by assembly equations.
# Proven on SolidWorks 2019 (2026-11-10): a value changed in Tools > Equations inside SolidWorks moves everything.
# ---------------------------------------------------------------------------------------------------------------
def set_equation(doc, name, text):
    """Add or replace the equation / global variable whose left side is "name" (part or assembly).
    text: a SolidWorks expression: '4200', '"N_X" + 1', '"D1@PL_Z1@SKEL<1>.Part"'. Rebuild afterwards."""
    eq = T(doc.GetEquationMgr(), "IEquationMgr")
    for i in range(eq.GetCount()):
        if eq.Equation(i).split("=")[0].strip() == f'"{name}"':
            eq.SetEquation(i, f'"{name}" = {text}')
            break
    else:
        if eq.Add2(-1, f'"{name}" = {text}', True) < 0:
            raise RuntimeError(f'equation rejected: "{name}" = {text}')
    eq.EvaluateAll()


def equations(doc):
    eq = T(doc.GetEquationMgr(), "IEquationMgr")
    return [eq.Equation(i) for i in range(eq.GetCount())]


def feature_dims(feat):
    """[(full name, system value)] of a feature's display dimensions, e.g. ('D1@PAT_POSTS@GRID.Assembly', 4.0)."""
    out = []
    d = feat.GetFirstDisplayDimension()
    while d is not None:
        dd = T(T(d, "IDisplayDimension").GetDimension2(0), "IDimension")
        out.append((dd.FullName, dd.SystemValue))
        d = feat.GetNextDisplayDimension(d)
    return out


def drive_pattern(doc, feat, n1=None, s1=None, n2=None, s2=None):
    """Drive a component linear pattern from assembly equations, so its count / spacing follow global variables.
    2019: D1 = count direction 1, D3 = spacing direction 1, D2 = count direction 2, D4 = spacing direction 2.
    Each argument is an expression string ('"N_X" + 1', '"SPAN_X"'); None leaves that dimension alone."""
    for d, text in (("D1", n1), ("D3", s1), ("D2", n2), ("D4", s2)):
        if text is not None:
            set_equation(doc, f"{d}@{feat.Name}", text)


def component_dim_ref(comp, feature, dim="D1"):
    """Assembly-equation reference to a dimension of a component: '"D1@PL_Z1@SKEL<1>.Part"'. With it an assembly
    global can READ the skeleton (one source inside SolidWorks)."""
    base, inst = comp.Name2.rsplit("-", 1)
    ext = "Assembly" if comp.GetPathName().lower().endswith(".sldasm") else "Part"
    return f'"{dim}@{feature}@{base}<{inst}>.{ext}"'


def edit_component_equation(sw, asm_doc, comp, name, text):
    """Change a global / equation INSIDE a component (e.g. the skeleton) from the assembly. The component document
    must be activated first: without it the change is silently ignored (2019)."""
    cdoc = T(comp.GetModelDoc2(), "IModelDoc2")
    sw.ActivateDoc3(cdoc.GetTitle(), False, 0, 0)
    try:
        set_equation(cdoc, name, text)
        cdoc.EditRebuild3()
    finally:
        sw.ActivateDoc3(asm_doc.GetTitle(), False, 0, 0)
    asm_doc.ForceRebuild3(False)


def fix_only(doc, comp):
    """Fix one component (the skeleton / base). Everything else should be mated or patterned."""
    doc.ClearSelection2(True)
    comp.Select4(False, None, False)
    T(doc, "IAssemblyDoc").FixComponent()
    doc.ClearSelection2(True)


def held_stats(doc):
    """How the top level of ONE assembly is held: fixed / mated / floating component names (pattern instances and
    suppressed components are skipped) + the sub-assembly documents below it."""
    r = {"name": doc.GetTitle(), "fixed": [], "mated": 0, "floating": [], "subs": []}
    for c in T(doc, "IAssemblyDoc").GetComponents(True) or []:
        c = T(c, "IComponent2")
        if c.GetSuppression2() == 0 or c.IsPatternInstance():
            continue
        if c.IsFixed():
            r["fixed"].append(c.Name2)
        elif not c.GetMates():
            r["floating"].append(c.Name2)
        else:
            r["mated"] += 1
        if c.GetPathName().lower().endswith(".sldasm"):
            m = c.GetModelDoc2()
            r["subs"].append(T(m, "IModelDoc2") if m is not None else c.GetPathName())
    return r


def check_held(doc, fixed_ok=None, recursive=True, log=True, raise_on_fail=True):
    """Rule 3 gate: in every assembly (and every sub-assembly file, once) at most ONE component is Fixed (the skeleton
    / base) and none floats (no Fix, no mates). Raises RuntimeError on a violation, so a build cannot report success.
    fixed_ok="<reason>": the user approved computed-transform placement (assemblies.md table, e.g. 700+ repeats on
    2019) - fixed components then pass, the reason is logged and must be told to the user. Floating never passes.
    Returns one dict per assembly checked. raise_on_fail=False: no raise, each failing dict has "why" (a report)."""
    out, todo, seen, bad = [], [doc], set(), []
    while todo:
        d = todo.pop(0)
        if isinstance(d, str):                      # sub-assembly not loaded (lightweight / suppressed)
            out.append({"name": os.path.basename(d), "skipped": "not loaded"})
            continue
        key = d.GetPathName() or d.GetTitle()
        if key in seen:
            continue
        seen.add(key)
        r = held_stats(d)
        r["ok"] = not r["floating"] and (len(r["fixed"]) <= 1 or bool(fixed_ok))
        if not r["ok"]:
            why = []
            if len(r["fixed"]) > 1:
                why.append(f"{len(r['fixed'])} components Fixed ({', '.join(r['fixed'][:5])}"
                           f"{', ...' if len(r['fixed']) > 5 else ''}) - only the skeleton / base may be fixed, mate the rest")
            if r["floating"]:
                why.append(f"{len(r['floating'])} floating ({', '.join(r['floating'][:5])}) - no Fix and no mates")
            bad.append(f"{r['name']}: " + "; ".join(why))
            r["why"] = "; ".join(why)
        if recursive:
            todo += r["subs"]
        r["subs"] = len(r["subs"])
        out.append(r)
    if log:
        try:
            import reviewlog
            for r in out:
                if "skipped" in r:
                    continue
                detail = f"fixed {len(r['fixed'])}, mated {r['mated']}, floating {len(r['floating'])}"
                if fixed_ok and len(r["fixed"]) > 1:
                    detail += f"; fixed approved: {fixed_ok}"
                reviewlog.record("assembly", r["name"], [("held by mates (rule 3)", r["ok"], detail)])
        except Exception:
            pass
    if bad and raise_on_fail:
        raise RuntimeError("HOLD FAIL " + " | ".join(bad))
    return out


def settle_distance_mates(doc, items, tol=0.01, passes=4):
    """A distance mate has two solutions. items: [(component, axes, origin_mm, [its distance mates])].
    Flip the mates of every component that is not at its computed position, repeat until all are (one flip
    re-solves the assembly and can move another component). Returns the names flipped; raises if not settled."""
    flipped = []
    for k in range(passes):
        _step("settle distance mates", k + 1, passes)
        wrong = [it for it in items if transform_error(it[0], it[1], it[2])[0] > tol]
        if not wrong:
            return flipped
        for comp, axes, o, mates in wrong:
            if transform_error(comp, axes, o)[0] <= tol:
                continue
            for m in mates:
                m = T(m, "IMate2")
                m.Flipped = not m.Flipped
            doc.ForceRebuild3(False)
            flipped.append(comp.Name2)
    left = [it[0].Name2 for it in items if transform_error(it[0], it[1], it[2])[0] > tol]
    if left:
        raise RuntimeError(f"distance mates not settled: {left[:5]}")
    return flipped


# ---------------------------------------------------------------------------------------------------------------
# One-line inspect / action commands (swx comp / mate / move / measure / unmate). The logs (2026-12-11 audit): one
# "the gear hits the ring" fix took 29 steps, 18 of them throw-away scripts written only to SEE an axis, a position
# or the mates of one component, 9 of them failed. These answer in one call each.
MATE_KINDS = {"coincident": "swMateCOINCIDENT", "concentric": "swMateCONCENTRIC", "parallel": "swMatePARALLEL",
              "perpendicular": "swMatePERPENDICULAR", "distance": "swMateDISTANCE", "angle": "swMateANGLE",
              "tangent": "swMateTANGENT", "limit": "swMateDISTANCE"}
MATE_TYPE_NAMES = ("COINCIDENT", "CONCENTRIC", "PERPENDICULAR", "PARALLEL", "TANGENT", "DISTANCE", "ANGLE",
                   "UNKNOWN", "SYMMETRIC", "CAMFOLLOWER", "GEAR", "WIDTH", "LOCKTOTOP", "SCREW", "LINEARCOUPLER",
                   "UNIVERSALJOINT", "COORDINATE", "SLOT", "HINGE", "SLIDER", "PROFILECENTER", "MAGNETIC")


def parse_xyz(text):
    """'1,2,3' -> (1.0, 2.0, 3.0). Pure."""
    v = tuple(float(x) for x in str(text).replace(" ", "").split(","))
    if len(v) != 3:
        raise ValueError(f"expected x,y,z in mm, got {text!r}")
    return v


def parse_ref(text):
    """A mate / measure reference, one token. Pure.
        COMP@x,y,z        the face of COMP through that point (mm, the part's own coordinates; assembly
                          coordinates are tried next)              -> ("face", COMP, (x, y, z))
        COMP#Top Plane    a plane / axis / feature of COMP by name  -> ("feat", COMP, "Top Plane")"""
    t = str(text).strip()
    if "#" in t:
        comp, feat = t.split("#", 1)
        if comp and feat:
            return ("feat", comp, feat)
    elif "@" in t:
        comp, pt = t.rsplit("@", 1)
        if comp:
            return ("face", comp, parse_xyz(pt))
    raise ValueError(f"reference {text!r}: use COMP@x,y,z (a face through that point) or COMP#Feature Name")


def find_component(doc, name):
    """A component by its tree name ('ring-1'), its name without the instance ('ring'), or a path through
    sub-assemblies ('gearbox-1/ring-1'). Raises with the names there are when none or several match."""
    comps = [T(c, "IComponent2") for c in (T(doc, "IAssemblyDoc").GetComponents(False) or ())]
    names = {c.Name2: c for c in comps}
    want = name.strip()
    if want in names:
        return names[want]
    hits = [c for n, c in names.items() if n.split("/")[-1] == want or n.split("/")[-1].rsplit("-", 1)[0] == want]
    if len(hits) == 1:
        return hits[0]
    some = ", ".join(sorted(names)[:25])
    if hits:
        raise RuntimeError(f"{name!r} matches {len(hits)} components: {', '.join(c.Name2 for c in hits)} - "
                           f"name one exactly")
    raise RuntimeError(f"no component {name!r}; there are: {some}")


def _xf(comp):
    return list(T(comp.Transform2, "IMathTransform").ArrayData)


def to_world(a, p):
    """A point of the part (metres) -> assembly coordinates (metres) by a Transform2 ArrayData. Pure."""
    x, y, z = p
    return (x * a[0] + y * a[3] + z * a[6] + a[9], x * a[1] + y * a[4] + z * a[7] + a[10],
            x * a[2] + y * a[5] + z * a[8] + a[11])


def dir_to_world(a, v):
    x, y, z = v
    return (x * a[0] + y * a[3] + z * a[6], x * a[1] + y * a[4] + z * a[7], x * a[2] + y * a[5] + z * a[8])


def _r(v, n=3):
    return [round(x, n) + 0.0 for x in v]


def cylinders(comp, limit=8):
    """The distinct cylindrical faces of a component, in ASSEMBLY coordinates: axis point (mm), axis direction,
    radius (mm), and a point ON the face in the part's own coordinates (mm) - ready for COMP@x,y,z."""
    a = _xf(comp)
    body = comp.GetBody()
    out, seen = [], set()
    for f in ((T(body, "IBody2").GetFaces() or ()) if body is not None else ()):
        f = T(f, "IFace2")
        s = T(f.GetSurface(), "ISurface")
        if not s.IsCylinder():
            continue
        p = list(s.CylinderParams)          # origin xyz, axis xyz, radius (part space, metres)
        org, ax, r = p[0:3], p[3:6], p[6]
        key = (round(r / MM, 2),) + tuple(round(v / MM, 1) for v in org) + tuple(round(v, 2) for v in ax)
        if key in seen:
            continue
        seen.add(key)
        # a point on the surface: origin + r * (a unit vector normal to the axis)
        n = (1.0, 0.0, 0.0) if abs(ax[0]) < 0.9 else (0.0, 1.0, 0.0)
        c = (ax[1] * n[2] - ax[2] * n[1], ax[2] * n[0] - ax[0] * n[2], ax[0] * n[1] - ax[1] * n[0])
        cl = sum(x * x for x in c) ** 0.5 or 1.0
        on = [org[i] + r * c[i] / cl for i in range(3)]
        q = f.GetClosestPointOn(*on)
        on = list(q[:3]) if q else on
        out.append({"r_mm": round(r / MM, 3), "axis_point_mm": _r([v / MM for v in to_world(a, org)]),
                    "axis_dir": _r(dir_to_world(a, ax), 4), "ref": f"@{','.join(str(round(v / MM, 3)) for v in on)}"})
        if len(out) >= limit:
            break
    return out


def mates_of(doc, comp_name):
    """The mates that touch a component: name, type, error code, the other component(s)."""
    out = []
    f = doc.FirstFeature()
    while f is not None:
        f = T(f, "IFeature")
        if f.GetTypeName2() == "MateGroup":
            m = f.GetFirstSubFeature()
            while m is not None:
                m = T(m, "IFeature")
                try:
                    spec = T(m.GetSpecificFeature2(), "IMate2")
                    comps = []
                    for i in range(spec.GetMateEntityCount()):
                        rc = spec.MateEntity(i).ReferenceComponent
                        comps.append(T(rc, "IComponent2").Name2 if rc is not None else "(assembly)")
                    kind = spec.Type
                except Exception:
                    comps, kind = [], None
                if comp_name in comps:
                    code, _w = m.GetErrorCode2()
                    out.append({"mate": m.Name, "type": MATE_TYPE_NAMES[kind] if isinstance(kind, int) and
                                0 <= kind < len(MATE_TYPE_NAMES) else kind,
                                "with": [c for c in comps if c != comp_name] or comps, "error": code or 0,
                                "suppressed": bool(m.IsSuppressed())})
                m = m.GetNextSubFeature()
        f = f.GetNextFeature()
    return out


def comp_report(doc, name, full=False):
    """Everything needed to fix how one component sits, in one answer: file, fixed / floating, origin and axes,
    bounding box, its mates (with errors) and its cylinder axes (with a ready COMP@x,y,z reference each)."""
    c = find_component(doc, name)
    a = _xf(c)
    box = c.GetBox(False, False)
    out = {"component": c.Name2, "file": os.path.basename(c.GetPathName() or ""), "fixed": bool(c.IsFixed()),
           "suppressed": bool(c.IsSuppressed()),
           "origin_mm": _r([v / MM for v in a[9:12]]),
           "x_axis": _r(a[0:3], 4), "y_axis": _r(a[3:6], 4), "z_axis": _r(a[6:9], 4)}
    if box:
        b = [v / MM for v in box]
        out["box_mm"] = {"min": _r(b[0:3], 2), "max": _r(b[3:6], 2), "size": _r([b[3] - b[0], b[4] - b[1],
                                                                                    b[5] - b[2]], 2)}
    out["mates"] = mates_of(doc, c.Name2)
    try:
        out["cylinders"] = cylinders(c, 30 if full else 8)
    except Exception as e:
        out["cylinders"] = f"not read: {e}"[:120]
    if not out["mates"] and not out["fixed"]:
        out["note"] = "floating: no mates and not fixed"
    return out


def resolve_ref(doc, ref):
    kind, comp, what = parse_ref(ref)
    c = find_component(doc, comp)
    if kind == "feat":
        return ("feat", c, what)
    return face_at(c, what)


def add_mate(doc, kind, ref_a, ref_b, dist_mm=0.0, flip=False, align=None, lo_hi=None):
    """swx mate: one mate from two references (parse_ref), checked: the mate's error code and the components'
    positions before / after. -> {mate, error, moved}."""
    k = MATE_KINDS.get(kind.lower())
    if k is None:
        raise ValueError(f"mate kind {kind!r}: one of {', '.join(MATE_KINDS)}")
    if kind.lower() == "limit" and not lo_hi:
        raise ValueError("mate limit needs --min and --max (mm)")
    ents = [resolve_ref(doc, ref_a), resolve_ref(doc, ref_b)]
    al = {None: None, "aligned": C.swMateAlignALIGNED, "anti": C.swMateAlignANTI_ALIGNED,
          "closest": C.swMateAlignCLOSEST}[align]
    names = [parse_ref(r)[1] for r in (ref_a, ref_b)]
    comps = [find_component(doc, n) for n in names]
    before = [_xf(c)[9:12] for c in comps]
    m = mate_entities(doc, getattr(C, k), ents, align=al, flip=flip, dist=dist_mm, limits=lo_hi)
    doc.EditRebuild3()
    name, code = None, 0
    try:                                # AddMate5's Mate2 is also the mate's feature
        mf = T(m, "IFeature")
        name, code = mf.Name, mf.GetErrorCode2()[0]
    except Exception:
        pass
    after = [_xf(c)[9:12] for c in comps]
    moved = {c.Name2: round(max(abs(a - b) for a, b in zip(x, y)) / MM, 3) for c, x, y in zip(comps, before, after)}
    return {"mate": name, "kind": kind, "error": code, "moved_mm": moved, "mate_errors": mate_errors(doc)[:10]}


def move_component(sw, doc, name, to_mm=None, by_mm=None, rot=None):
    """swx move: put a component's origin at a point, or shift it, and / or turn it about one of its own
    axes (rot = ('x'|'y'|'z', deg)). Mates win: the answer says where it ended after the rebuild."""
    import math
    c = find_component(doc, name)
    a = _xf(c)
    if rot:
        ax = {"x": a[0:3], "y": a[3:6], "z": a[6:9]}[rot[0]]
        ang = math.radians(rot[1])
        rows = [_rodrigues(a[3 * i:3 * i + 3], ax, ang) for i in range(3)]
        a[0:9] = [v for r in rows for v in r]
    if to_mm is not None:
        a[9:12] = [v * MM for v in to_mm]
    if by_mm is not None:
        a[9:12] = [a[9 + i] + by_mm[i] * MM for i in range(3)]
    want = a[9:12]
    mu = sw.GetMathUtility()
    xform = mu.CreateTransform(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, a))
    try:                                # live 2026-12-11: setting Transform2 -> 'Member not found' (late bound)
        c.SetTransformAndSolve2(xform)
    except Exception:
        c.Transform2 = xform
    doc.EditRebuild3()
    got = _xf(c)[9:12]
    off = max(abs(g - w) for g, w in zip(got, want)) / MM
    out = {"component": c.Name2, "origin_mm": _r([v / MM for v in got])}
    if off > 1e-3:
        out["held_back_mm"] = round(off, 3)
        out["note"] = "its mates / fix put it back: change or remove a mate (swx comp shows them)"
    return out


def measure(doc, ref_a, ref_b):
    """swx measure: distance / angle between two references (Tools > Measure). mm and degrees."""
    import math
    select_entities(doc, [resolve_ref(doc, ref_a), resolve_ref(doc, ref_b)])
    m = doc.Extension.CreateMeasure()
    m.ArcOption = 0                     # centre to centre for arcs
    ok = m.Calculate(None)
    doc.ClearSelection2(True)
    if not ok:
        raise RuntimeError("measure: SolidWorks could not measure these two")
    out = {}
    for k, attr, f in (("distance_mm", "Distance", 1 / MM), ("normal_distance_mm", "NormalDistance", 1 / MM),
                       ("center_distance_mm", "CenterDistance", 1 / MM), ("angle_deg", "Angle", 180 / math.pi)):
        try:
            v = getattr(m, attr)
        except Exception:
            continue
        if v is not None and v != -1:
            out[k] = round(v * f, 4)
    for k in ("IsParallel", "IsPerpendicular", "IsIntersect"):
        try:
            out[k[2:].lower()] = bool(getattr(m, k))
        except Exception:
            pass
    return out


def delete_mate(doc, name):
    """swx unmate: delete one mate by its name (swx comp lists them)."""
    f = doc.FirstFeature()
    while f is not None:
        f = T(f, "IFeature")
        if f.GetTypeName2() == "MateGroup":
            m = f.GetFirstSubFeature()
            while m is not None:
                m = T(m, "IFeature")
                if m.Name == name:
                    _delete_feature(doc, m)
                    doc.EditRebuild3()
                    return {"deleted": name, "mate_errors": mate_errors(doc)[:10]}
                m = m.GetNextSubFeature()
        f = f.GetNextFeature()
    raise RuntimeError(f"no mate named {name!r}")
