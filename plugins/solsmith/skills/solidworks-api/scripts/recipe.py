"""Part recipe: a part as a short JSON file instead of a Python script - fewer tokens to write, nothing to debug,
readable and editable by people, and every feature goes through the tested PartBuilder calls.

    {"file": "bracket.SLDPRT",                                   relative to the recipe's folder
     "globals": {"W": 100, "H": 60, "T": 8, "D": 6.6, "N": 6, "PCD": 40},
     "features": [
       {"sketch": "SK_BASE", "on": "Front Plane", "shapes": [["rect", 0, 0, "W", "H"]]},
       {"extrude": "BASE", "sketch": "SK_BASE", "depth": "T"},
       {"sketch": "SK_HOLE", "on": "Front Plane", "shapes": [["circle", "PCD/2", 0, "D"]]},
       {"cut": "HOLE", "sketch": "SK_HOLE", "depth": "T", "mode": "through"},
       {"axis": "AX_Z", "along": "z"},
       {"pattern_circular": "HOLES", "features": ["HOLE"], "axis": "AX_Z", "n": "N", "seed_delta": "auto"},
       {"pattern_linear": "ROW", "features": ["X"], "direction": "Right Plane", "n": "N", "spacing": "P"},
       {"plane": "PL_TOP", "offset": "T", "base": "Front Plane"},
       {"mirror": "MIR", "features": ["X"], "plane": "Right Plane"}],
     "accept": {"volume_mm3": 46696, "tol_pct": 1, "bbox_mm": [100, 60, 8]}}

Shapes: ["rect", cx, cy, w, h], ["rrect", cx, cy, w, h, r], ["circle", cx, cy, d], ["point", cx, cy],
["polygon", [[x, y], ...]]. Values are numbers or expressions of the globals (every dimension is linked).
extrude / cut: "reverse": true, "mode": "blind" | "through". seed_delta "auto" = the volume the seed features
changed, measured while building, so a pattern whose instances miss the body fails at once.
`accept` is asserted BEFORE save: a part that misses it is not saved (AssertionError with the numbers).

Run it in the worker with a two-line script:
    import recipe
    print(recipe.run_file(sw, r"C:\\...\\bracket.recipe.json"))
or check a recipe without SolidWorks:  python recipe.py check FILE.json
Revolve (2026-12-10: a knob made by hand-written script, 12 trial scripts in one agent): a sketch with a closed
profile of ["line", x1, y1, x2, y2] / ["arc", cx, cy, r, a0_deg, a1_deg] and ONE ["centerline", x1, y1, x2, y2],
then {"revolve": "KNOB", "sketch": "SK_KNOB", "angle": 360} ("cut": true removes material). Profile shapes are not
dimension-linked (like polygon). A sphere Ø20: arc 0,0,10,-90,90 + line 0,-10,0,10 + centerline 0,-10,0,10.
A cut that removes nothing in its direction is tried once the other way; the result lists it under "flipped"
(the accept values still judge it). A cut that fails both ways says which sketch, plane and depth.
Anything a recipe cannot say (a sweep, a fillet on picked edges) stays a normal PartBuilder script.
"""
import json
import os
import sys

SHAPES = {"rect": 4, "rrect": 5, "circle": 3, "point": 2, "polygon": 1, "line": 4, "arc": 5, "centerline": 4}
OPS = {
    "sketch": ({"on", "shapes"}, set()),
    "extrude": ({"sketch", "depth"}, {"reverse", "mode"}),
    "cut": ({"sketch", "depth"}, {"reverse", "mode"}),
    "revolve": ({"sketch"}, {"angle", "cut"}),
    "plane": ({"offset"}, {"base"}),
    "axis": (set(), {"along"}),
    "pattern_circular": ({"features", "axis", "n"}, {"seed_delta", "tol"}),
    "pattern_linear": ({"features", "direction", "n", "spacing"}, {"flip"}),
    "mirror": ({"features", "plane"}, set()),
}
ACCEPT = {"volume_mm3", "tol_pct", "bbox_mm", "bbox_tol_mm", "bodies"}


def op_of(f):
    ops = [k for k in f if k in OPS]
    if len(ops) > 1:      # "sketch" / "axis" are also arguments (extrude's sketch, a pattern's axis)
        ops = [o for o in ops if set(ops) - {o} <= OPS[o][0] | OPS[o][1]]
    if len(ops) != 1:
        raise ValueError(f"feature {f}: exactly one of {sorted(OPS)} as its key (the value is the feature name)")
    return ops[0]


def check(r):
    """-> list of problems; empty = the recipe can run. Pure: no SolidWorks."""
    probs, names = [], set()
    if not r.get("file"):
        probs.append("no file")
    if not isinstance(r.get("globals", {}), dict):
        probs.append("globals must be an object")
    feats = r.get("features") or []
    if not feats:
        probs.append("no features")
    for i, f in enumerate(feats):
        try:
            op = op_of(f)
        except ValueError as e:
            probs.append(f"#{i + 1}: {e}")
            continue
        name = f[op]
        need, opt = OPS[op]
        miss = need - set(f)
        extra = set(f) - need - opt - {op}
        if miss:
            probs.append(f"{name}: missing {sorted(miss)}")
        if extra:
            probs.append(f"{name}: unknown keys {sorted(extra)}")
        if name in names:
            probs.append(f"{name}: name used twice")
        refs = [f.get("sketch")] if op in ("extrude", "cut", "revolve") else list(f.get("features") or [])
        refs += [f.get("axis")] if op == "pattern_circular" else []
        for ref in refs:
            if ref and ref not in names:
                probs.append(f"{name}: '{ref}' is not made before it")
        if op == "sketch":
            for s in f.get("shapes") or []:
                if not s or s[0] not in SHAPES or len(s) - 1 != SHAPES[s[0]]:
                    probs.append(f"{name}: shape {s} (kinds: {', '.join(f'{k}/{v}' for k, v in SHAPES.items())})")
            if sum(1 for s in f.get("shapes") or [] if s and s[0] == "centerline") > 1:
                probs.append(f"{name}: one centerline per sketch (the revolve axis)")
        if op == "revolve":
            sk = next((g for g in feats if g.get("sketch") == f.get("sketch") and "on" in g), None)
            if sk is not None and not any(s and s[0] == "centerline" for s in sk.get("shapes") or []):
                probs.append(f"{name}: its sketch {f.get('sketch')} needs a centerline (the axis)")
        names.add(name)
    acc = r.get("accept") or {}
    if not acc:
        probs.append("no accept values: a part nobody can judge is not done")
    if set(acc) - ACCEPT:
        probs.append(f"accept: unknown keys {sorted(set(acc) - ACCEPT)}")
    return probs


def judge(acc, size):
    """size {bodies, bbox_mm, volume_mm3} -> list of failures (empty = accepted)."""
    bad = []
    tol = float(acc.get("tol_pct", 1.0)) / 100
    if "volume_mm3" in acc:
        w, g = float(acc["volume_mm3"]), size["volume_mm3"]
        if abs(g - w) > max(0.5, abs(w) * tol):
            bad.append(f"volume {g:.1f} mm3, expected {w:g} ({(g - w) / w * 100:+.1f} %)")
    if "bbox_mm" in acc:
        bt = float(acc.get("bbox_tol_mm", 0.05))
        if any(abs(g - w) > bt for g, w in zip(sorted(size["bbox_mm"]), sorted(acc["bbox_mm"]))):
            bad.append(f"size {size['bbox_mm']}, expected {acc['bbox_mm']}")
    if size["bodies"] != acc.get("bodies", 1):
        bad.append(f"{size['bodies']} bodies, expected {acc.get('bodies', 1)}")
    return bad


def run(sw, r, base_dir="", mode="build"):
    """Build the recipe with PartBuilder, check `accept`, save. -> short summary dict (what the agent reports)."""
    from swcad import PartBuilder
    probs = check(r)
    if probs:
        raise ValueError("recipe: " + "; ".join(probs))
    path = r["file"] if os.path.isabs(r["file"]) else os.path.join(base_dir, r["file"])
    pb = PartBuilder(sw, r.get("globals") or {}, path=path, mode=mode)
    delta, made, flipped, on = {}, [], [], {}
    for f in r["features"]:
        op = op_of(f)
        name = f[op]
        v0 = pb.volume() if pb.bodies() else 0.0
        if op == "sketch":
            on[name] = f["on"]
            with pb.sketch(f["on"], name) as s:
                for sh in f["shapes"]:
                    getattr(s, sh[0])(*sh[1:])
        elif op == "extrude":
            pb.extrude(f["sketch"], f["depth"], name, reverse=bool(f.get("reverse")), mode=f.get("mode", "blind"))
        elif op == "cut":
            _cut(pb, f, name, on.get(f["sketch"], "?"), flipped)
        elif op == "revolve":
            pb.revolve(f["sketch"], name, f.get("angle", 360), cut=bool(f.get("cut")))
        elif op == "plane":
            pb.plane(name, f["offset"], base=f.get("base", "Front Plane"))
        elif op == "axis":
            pb.axis(name, f.get("along", "z"))
        elif op == "pattern_circular":
            sd = f.get("seed_delta")
            if sd == "auto":
                sd = sum(delta.get(x, 0.0) for x in f["features"])
            pb.pattern_circular(name, f["features"], f["axis"], f["n"], seed_delta=sd, tol=f.get("tol", 0.01))
        elif op == "pattern_linear":
            pb.pattern_linear(name, f["features"], f["direction"], f["n"], f["spacing"], flip=bool(f.get("flip")))
        elif op == "mirror":
            pb.mirror(name, f["features"], f["plane"])
        if op in ("extrude", "cut", "revolve"):
            delta[name] = (pb.volume() if pb.bodies() else 0.0) - v0
        made.append(name)
    pb.solve()
    lo, hi = pb.bbox()
    size = {"bodies": len(pb.bodies()), "bbox_mm": [round(h - l, 3) for l, h in zip(lo, hi)],
            "volume_mm3": round(pb.volume(), 1)}
    errs = pb.rebuild_errors()
    bad = judge(r.get("accept") or {}, size) + ([f"rebuild errors {errs}"] if errs else [])
    if bad:
        raise AssertionError(f"{os.path.basename(path)} NOT saved - accept failed: " + "; ".join(bad))
    pb.save(path)
    out = {"file": path, "features": len(made), **size, "accept": "pass"}
    if flipped:
        out["flipped"] = flipped
    return out


def _cut(pb, f, name, plane, flipped):
    """A cut that removes nothing in its direction (SolidWorks returns no feature) is tried once the other way -
    live 2026-12-10 two agents lost a script run each to 'cut ... failed' and wrote debug scripts."""
    rev, mode = bool(f.get("reverse")), f.get("mode", "blind")
    try:
        return pb.cut(f["sketch"], f["depth"], name, reverse=rev, mode=mode)
    except RuntimeError as e:
        if "failed" not in str(e):
            raise
    pb.specs.pop(name, None)
    try:
        r = pb.cut(f["sketch"], f["depth"], name, reverse=not rev, mode=mode)
    except RuntimeError as e:
        if "failed" not in str(e):
            raise
        pb.specs.pop(name, None)
        raise RuntimeError(f"cut {name} failed both ways: sketch {f['sketch']} on {plane}, depth {f['depth']} "
                           f"({mode}) - the shape does not overlap the body from that plane; check the plane "
                           f"offset and the shape's position") from None
    flipped.append(name)
    return r


def run_file(sw, recipe_path, mode="build"):
    with open(recipe_path, encoding="utf-8") as fh:
        r = json.load(fh)
    return run(sw, r, os.path.dirname(os.path.abspath(recipe_path)), mode=mode)


def main(argv):
    if len(argv) != 2 or argv[0] != "check":
        print(__doc__)
        return 2
    with open(argv[1], encoding="utf-8") as fh:
        probs = check(json.load(fh))
    print("\n".join(probs) or "ok")
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
