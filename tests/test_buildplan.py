"""Build plan + acceptance gate: the pure judging (buildplan.py) and the worker's gate command with fake documents.
The plan below is the 9.12 gearbox: the ring that saved with +13 % volume and the assembly that could not turn."""
import buildplan as bp

PLAN = {"name": "planetary 1:5", "globals": {"m": 2, "Z_RING": 48},
        "parts": {"sun": {"file": "sun.SLDPRT", "accept": {"volume_mm3": 6617, "bbox_mm": [28, 28, 42]}},
                  "ring": {"file": "ring.SLDPRT", "accept": {"volume_mm3": 56156, "tol_pct": 1}}},
        "assembly": {"file": "box.SLDASM",
                     "accept": {"interference": {"designed": ["PLANET-1 / PIN-1"]},
                                "motion": {"spec": "SUN-1:CARRIER-1=0.2", "angles": [15, 40]},
                                "travel": {"none": "gears turn without end"}}}}


def test_validate_catches_a_plan_without_acceptance():
    assert bp.validate(PLAN) == []
    bad = {"parts": {"x": {"file": "x.SLDPRT"}}, "assembly": {"file": "a.SLDASM", "accept": {"motion": {"spec": "S"}}}}
    probs = bp.validate(bad)
    assert any("no accept values" in p for p in probs) and any("no interference" in p for p in probs)
    assert any("motion.spec" in p for p in probs)


def test_tonights_ring_fails_and_the_sun_passes():
    sun = bp.judge_part("sun", PLAN["parts"]["sun"]["accept"],
                        {"bodies": 1, "bbox_mm": [28.0, 42.0, 28.0], "volume_mm3": 6614.6}, [])
    ring = bp.judge_part("ring", PLAN["parts"]["ring"]["accept"],
                         {"bodies": 1, "bbox_mm": [124, 124, 12], "volume_mm3": 63638.0}, [])
    assert bp.verdict(sun) == "pass"
    assert bp.verdict(ring) == "fail" and "+13.3 %" in ring[0]["got"]
    assert bp.judge_part("carrier", {}, None, None)[0]["status"] == "fail"


def test_assembly_not_run_is_incomplete_never_pass():
    acc = PLAN["assembly"]["accept"]
    res = {"held_ok": True, "mate_errors": [], "interference": "not checked: add --interference",
           "motion": "not checked: ..."}
    rows = bp.judge_assembly(acc, res)
    assert bp.verdict(rows) == "incomplete"
    res.update(interference={"pairs": 2, "rows": [{"components": ["PIN-1", "PLANET-1"], "mm3": 0.4},
                                                  {"components": ["PLANET-1", "RING-1"], "mm3": 389.0}]},
               motion={"ok": False, "problems": ["at 15 deg: driver turned 0.00 deg of the 15 asked"]})
    rows = bp.judge_assembly(acc, res)
    itf = [r for r in rows if "interference" in r["check"]][0]
    assert itf["status"] == "fail" and "RING-1" in itf["got"] and "PIN-1" not in itf["got"]
    lines = bp.card(rows, "he")
    assert lines[0].startswith("[נכשל]") and lines[1].startswith("[נכשל]")


def test_show_is_a_table_people_can_read():
    text = bp.show(PLAN, "he")
    assert "| sun | sun.SLDPRT | 6617 ±1 % | 28 × 28 × 42 |" in text and "SUN-1:CARRIER-1=0.2" in text


def test_motion_must_be_stated_even_when_nothing_moves():
    plan = {"parts": {"x": {"file": "x.SLDPRT", "accept": {"volume_mm3": 1}}},
            "assembly": {"file": "a.SLDASM", "accept": {"interference": {}}}}
    assert any("no motion acceptance" in p for p in bp.validate(plan))
    plan["assembly"]["accept"]["motion"] = {"none": "bracket, nothing moves"}
    assert bp.validate(plan) == []
    rows = bp.judge_assembly(plan["assembly"]["accept"], {"held_ok": True, "mate_errors": [],
                                                          "interference": {"pairs": 0, "rows": []}})
    assert bp.verdict(rows) == "pass" and any(r["status"] == "info" for r in rows)


def test_unspoken_expectations_are_judged_in_the_users_words():
    """2026-12-10: the user expected the gears to turn together without collisions and never said so."""
    plan = dict(PLAN, expect=[{"text": "the gears turn together", "check": "motion"},
                              {"text": "nothing collides", "check": "interference"},
                              {"text": "looks like the sketch", "check": "manual"}])
    assert bp.validate(plan) == []
    assert any("check must be" in p for p in bp.validate(dict(PLAN, expect=[{"text": "x", "check": "vibes"}])))
    rows = bp.judge_assembly(PLAN["assembly"]["accept"], {
        "held_ok": True, "mate_errors": [],
        "interference": {"pairs": 1, "rows": [{"components": ["PLANET-1", "RING-1"], "mm3": 389.0}]},
        "motion": {"ok": True, "problems": [], "driver": "CARRIER-1", "note": "SUN-1 turned alone"}})
    exp = bp.judge_expect(plan, rows)
    assert [r["status"] for r in exp] == ["pass", "fail", "not_checked"]
    assert "389" in exp[1]["got"]
    lines = bp.card(exp + rows, "en")
    assert lines[0].startswith("[Fail]") and lines[1].startswith("[Fail] expected: nothing collides")
    assert lines[2].startswith("[Warn] expected: looks like") and lines[3].startswith("[Pass] expected: the gears")
    assert "- the gears turn together (motion)" in bp.show(plan, "en")


# ---- 2026-12-10 vise: a screw drive and travel limits, for anything that moves ---------------------------------
VISE = {"parts": {"jaw": {"file": "JAW.SLDPRT", "agent": "jaw", "accept": {"volume_mm3": 260317}}},
        "assembly": {"file": "VISE.SLDASM",
                     "accept": {"interference": {"designed": []},
                                "motion": {"linear": [{"driver": "SCREW-1", "follower": "JAW-1", "mm_per_turn": 3,
                                                       "axis": "x", "center_mm": [0, 0, 45]}]},
                                "travel": [{"part": "JAW-1", "axis": "x", "range": [43, 143]}]}}}


def test_a_moving_assembly_must_give_travel_limits():
    import copy
    plan = copy.deepcopy(VISE)
    assert bp.validate(plan) == []
    del plan["assembly"]["accept"]["travel"]
    assert any("give travel limits" in p for p in bp.validate(plan))
    plan["assembly"]["accept"]["travel"] = [{"part": "JAW-1", "axis": "x"}]
    assert any("needs part, axis, range" in p for p in bp.validate(plan))
    plan["assembly"]["accept"]["motion"] = {"none": "static"}
    del plan["assembly"]["accept"]["travel"]
    assert bp.validate(plan) == []                                # nothing moves: no limits needed


def test_screw_drive_and_travel_are_judged_and_never_silently_pass():
    acc = VISE["assembly"]["accept"]
    base = {"held_ok": True, "mate_errors": [], "interference": {"pairs": 0, "rows": []}}
    rows = bp.judge_assembly(acc, dict(base))
    assert bp.verdict(rows) == "incomplete"                       # not run = not checked
    res = dict(base, linear=[{"ok": False, "problems": ["SCREW-1 -> JAW-1: 1.000 mm per turn, expected 3"],
                              "measured_mm_per_turn": 1.0}],
               travel=[{"ok": False, "problems": ["JAW-1: no stop past 143: dragged on to 148.00"]}])
    rows = bp.judge_assembly(acc, res)
    bad = [r["got"] for r in rows if r["status"] == "fail"]
    assert bp.verdict(rows) == "fail" and any("1.000 mm per turn" in b for b in bad)
    assert any("no stop past 143" in b for b in bad)
    res["linear"][0] = {"ok": True, "problems": [], "measured_mm_per_turn": 3.0}
    res["travel"][0] = {"ok": True, "problems": []}
    assert bp.verdict(bp.judge_assembly(acc, res)) == "pass"


def test_gate_finds_parts_in_the_agents_own_folder(tmp_path):
    proj = tmp_path / "vise"
    (tmp_path / "agents" / "jaw").mkdir(parents=True)
    proj.mkdir()
    (tmp_path / "agents" / "jaw" / "JAW.SLDPRT").write_text("x")
    plan = dict(VISE, _dir=str(proj))
    got = bp.path_of(plan, "JAW.SLDPRT", "jaw")
    assert got == str(tmp_path / "agents" / "jaw" / "JAW.SLDPRT")
    assert bp.path_of(plan, "JAW.SLDPRT") == str(proj / "JAW.SLDPRT")      # no agent named: the plan's folder
