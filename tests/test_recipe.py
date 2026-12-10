"""Part recipes (recipe.py): the JSON a person can read and an agent writes instead of a script."""
import recipe

OK = {"file": "bracket.SLDPRT", "globals": {"W": 100, "H": 60, "T": 8, "D": 6.6, "N": 6, "PCD": 40},
      "features": [
          {"sketch": "SK_BASE", "on": "Front Plane", "shapes": [["rect", 0, 0, "W", "H"]]},
          {"extrude": "BASE", "sketch": "SK_BASE", "depth": "T"},
          {"sketch": "SK_HOLE", "on": "Front Plane", "shapes": [["circle", "PCD/2", 0, "D"]]},
          {"cut": "HOLE", "sketch": "SK_HOLE", "depth": "T", "mode": "through"},
          {"axis": "AX_Z", "along": "z"},
          {"pattern_circular": "HOLES", "features": ["HOLE"], "axis": "AX_Z", "n": "N", "seed_delta": "auto"}],
      "accept": {"volume_mm3": 46947, "tol_pct": 1, "bbox_mm": [100, 60, 8]}}


def test_a_good_recipe_has_no_problems():
    assert recipe.check(OK) == []


def test_problems_are_named():
    bad = {"file": "x.SLDPRT", "features": [
        {"sketch": "S", "on": "Front Plane", "shapes": [["circle", 0, 0]]},
        {"extrude": "E", "sketch": "MISSING", "depth": 5, "colour": "red"},
        {"cut": "E", "sketch": "S", "depth": 1},
        {"fillet": "F"}]}
    p = recipe.check(bad)
    assert any("shape ['circle', 0, 0]" in x for x in p)
    assert any("'MISSING' is not made before it" in x for x in p)
    assert any("unknown keys ['colour']" in x for x in p)
    assert any("name used twice" in x for x in p)
    assert any("exactly one of" in x for x in p)
    assert any("no accept values" in x for x in p)


def test_judge_blocks_the_save_on_a_miss():
    assert recipe.judge(OK["accept"], {"bodies": 1, "bbox_mm": [8, 100, 60], "volume_mm3": 47000}) == []
    bad = recipe.judge(OK["accept"], {"bodies": 2, "bbox_mm": [100, 60, 8], "volume_mm3": 53200})
    assert any("+13.3 %" in b for b in bad) and any("2 bodies" in b for b in bad)


def test_learned_lessons_are_found_by_keyword(tmp_path):
    import learned
    p = str(tmp_path / "l.jsonl")
    learned.add("circular pattern", "axis mark 1, feature mark 4", "marks 0/0 -> None", rev="33.0", path=p)
    learned.add("edge chamfer", "select the face, not the edge point on the seam", path=p)
    learned.add("circular pattern", "use pb.pattern_circular", path=p)
    hits = learned.find(["PATTERN"], path=p)
    assert len(hits) == 1 and hits[0]["worked"] == "use pb.pattern_circular"
    old = learned.add("hole", "sketch circles", "pattern failed", rev="33.0", path=p)
    assert learned.line(old) == "hole: sketch circles  (not: pattern failed)  [SW 33.0]"
    assert learned.find(["nothing-here"], path=p) == []


# ---- 2026-12-10 vise: revolve in a recipe, a cut tried the other way ------------------------------------------
KNOB = {"file": "knob.SLDPRT", "globals": {"R": 10},
        "features": [
            {"sketch": "SK_KNOB", "on": "Front Plane",
             "shapes": [["arc", 0, 0, "R", -90, 90], ["line", 0, "-R", 0, "R"], ["centerline", 0, "-R", 0, "R"]]},
            {"revolve": "KNOB", "sketch": "SK_KNOB", "angle": 360}],
        "accept": {"volume_mm3": 4188.8, "bbox_mm": [20, 20, 20]}}


def test_a_revolve_recipe_checks_and_needs_its_axis():
    assert recipe.check(KNOB) == []
    import copy
    k = copy.deepcopy(KNOB)
    k["features"][0]["shapes"].pop()
    assert any("needs a centerline" in p for p in recipe.check(k))
    k["features"][0]["shapes"] += [["centerline", 0, 0, 0, 1], ["centerline", 0, 0, 1, 0]]
    assert any("one centerline per sketch" in p for p in recipe.check(k))


class FakePB:
    def __init__(self, fail_dirs):
        self.specs, self.fail_dirs, self.calls = {}, fail_dirs, []

    def cut(self, sketch, depth, name, reverse=False, mode="blind"):
        if name in self.specs:
            raise RuntimeError(f"feature name used twice: {name}")
        self.specs[name] = 1
        self.calls.append(reverse)
        if reverse in self.fail_dirs:
            raise RuntimeError(f"cut {name} failed")
        return name


def test_a_cut_that_misses_is_tried_the_other_way_once():
    flipped = []
    pb = FakePB({False})
    assert recipe._cut(pb, {"sketch": "S", "depth": 10}, "SLOT", "Top Plane", flipped) == "SLOT"
    assert pb.calls == [False, True] and flipped == ["SLOT"]
    pb = FakePB({False, True})
    try:
        recipe._cut(pb, {"sketch": "S", "depth": 10}, "SLOT", "PL_TOP", [])
        raise AssertionError("expected a failure")
    except RuntimeError as e:
        assert "failed both ways" in str(e) and "PL_TOP" in str(e)
