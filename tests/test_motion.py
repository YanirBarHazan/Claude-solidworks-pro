"""Definition of done for mechanisms (2026-12-09 planetary gearbox): the pure math of asmtools.motion_check and a
fake assembly whose solver either drives the followers through gear ratios or, like tonight, locks everything."""
import importlib
import math
import sys
import types

import pytest


@pytest.fixture
def at(monkeypatch):
    for name, mod in {"pythoncom": types.SimpleNamespace(VT_ARRAY=0x2000, VT_R8=5),
                      "win32com": types.SimpleNamespace(),
                      "win32com.client": types.SimpleNamespace(VARIANT=lambda kind, arr: list(arr))}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    sc = sys.modules["sw_common"]
    for attr in ("new_doc", "save_as", "OUT"):
        monkeypatch.setattr(sc, attr, None, raising=False)
    monkeypatch.setattr(sc, "T", lambda o, iface: o, raising=False)
    monkeypatch.setattr(sc, "swconst", types.SimpleNamespace(constants=types.SimpleNamespace()), raising=False)
    sys.modules.pop("asmtools", None)
    mod = importlib.import_module("asmtools")
    yield mod
    sys.modules.pop("asmtools", None)


def xf(deg, origin_mm=(0, 0, 0)):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [c, s, 0, -s, c, 0, 0, 0, 1] + [v / 1000 for v in origin_mm] + [1, 0, 0, 0]


def test_rotated_and_spin_round_trip(at):
    d = at.rotated(xf(10, (30, 0, 5)), (0, 0, 1), (0, 0, 0), 90)
    assert at.spin(d, (0, 0, 1)) == pytest.approx(100)
    assert d[9:12] == pytest.approx([0, 0.03, 0.005], abs=1e-12)      # the origin orbits the line too
    assert at.spin(xf(-170), (0, 0, 1)) == pytest.approx(-170)
    assert at._delta(170, -170) == pytest.approx(20)                  # across +-180


def test_planetary_ratios_and_mesh_condition(at):
    r = at.planetary_ratios(12, 18, 48)
    assert r["carrier"] == pytest.approx(0.2) and r["planet"] == pytest.approx(-1 / 3)
    with pytest.raises(ValueError, match="do not mesh"):
        at.planetary_ratios(12, 18, 50)


def test_parse_motion(at):
    assert at.parse_motion("SUN-1:CARRIER-1=0.2, PLANET-1=-0.333,RING-1=0,BELT-1") == (
        "SUN-1", {"CARRIER-1": 0.2, "PLANET-1": -0.333, "RING-1": 0.0, "BELT-1": None})
    with pytest.raises(ValueError):
        at.parse_motion("SUN-1")


def test_judge_motion(at):
    exp = {"C-1": 0.2, "R-1": 0.0, "B-1": None}
    assert at.judge_motion((30, 30), {"C-1": 6.0, "R-1": 0.0, "B-1": 3.0}, exp) == []
    probs = at.judge_motion((30, 30), {"C-1": 0.0, "R-1": 0.0, "B-1": 0.0}, exp)
    assert any("C-1 turned 0.00" in p for p in probs) and any("B-1 did not move" in p for p in probs)
    locked = at.judge_motion((30, 0.0), {}, exp)
    assert len(locked) == 1 and "locked" in locked[0]


class Comp:
    def __init__(self, name, deg=0.0, origin=(0, 0, 0)):
        self.Name2, self.data, self.solver = name, xf(deg, origin), None

    @property
    def Transform2(self):
        return types.SimpleNamespace(ArrayData=list(self.data))

    def SetTransformAndSolve2(self, x):
        return self.solver(self, x)


def gearbox(at, locked, alone=(), noise=False):
    """Sun drives carrier (0.2) and planet spin (-1/3); ring fixed. locked=True: tonight's plane mates. alone: parts
    that, dragged, move by themselves (live 2026-12-10: the sun did, the carrier drove the train). noise: the
    planet's X and Y rows pick up 1e-9 z noise that flips which one looks 'most square' (the live 90 deg jumps)."""
    comps = {n: Comp(n) for n in ("SUN-1", "CARRIER-1", "PLANET-1", "RING-1")}
    comps["PLANET-1"].data = xf(0, (30, 0, 0))
    start = {n: list(c.data) for n, c in comps.items()}
    ratios = at.planetary_ratios(12, 18, 48)
    per_sun = {"SUN-1": 1.0, "CARRIER-1": ratios["carrier"], "PLANET-1": ratios["planet"], "RING-1": 0.0}
    flip = [0]

    def solve(c, arr):
        if locked:
            return True
        c.data = list(arr)
        if c.Name2 in alone:
            return True
        # the fake never turns a part 180 deg or more from its start in these tests
        sun = at.turn(start[c.Name2], arr, (0, 0, 1)) / per_sun[c.Name2]
        for n, o in comps.items():
            if o is not c:
                o.data = at.rotated(start[n], (0, 0, 1), (0, 0, 0), sun * per_sun[n])
        if noise:
            flip[0] ^= 1
            d = comps["PLANET-1"].data
            d[2], d[5] = (1e-9, 0.0) if flip[0] else (0.0, 1e-9)
        return True
    for c in comps.values():
        c.solver = solve
    asm = types.SimpleNamespace(GetComponents=lambda top: list(comps.values()))
    doc = types.SimpleNamespace(GraphicsRedraw2=lambda: None, **{})
    sw = types.SimpleNamespace(GetMathUtility=lambda: types.SimpleNamespace(CreateTransform=lambda arr: arr))
    return sw, doc, asm, comps, ratios


def run(at, monkeypatch, locked, itf=(), alone=(), noise=False, driver="SUN-1", expected=None):
    sw, doc, asm, comps, r = gearbox(at, locked, alone, noise)
    monkeypatch.setattr(at, "T", lambda o, iface: asm if iface == "IAssemblyDoc" else o)
    monkeypatch.setattr(at, "interferences", lambda a: list(itf))
    exp = expected or {"CARRIER-1": r["carrier"], "PLANET-1": r["planet"], "RING-1": 0}
    out = at.motion_check(sw, doc, driver, exp, interference=bool(itf), designed=("PIN-1 / PLANET-1",))
    return out, comps


def test_motion_check_passes_a_working_gearbox_and_puts_the_driver_back(at, monkeypatch):
    out, comps = run(at, monkeypatch, locked=False)
    assert out["ok"], out["problems"]
    assert out["rows"][-1]["followers"]["CARRIER-1"] == pytest.approx(8.0, abs=1e-3)
    assert at.spin(comps["SUN-1"].data, (0, 0, 1)) == pytest.approx(0, abs=1e-9)
    assert out["driver"] == "SUN-1" and "note" not in out


def test_motion_check_fails_tonights_locked_gearbox(at, monkeypatch):
    out, _ = run(at, monkeypatch, locked=True)
    assert not out["ok"] and "locked or blocked" in out["problems"][0]


def test_motion_check_reports_tooth_interference_but_not_designed_pairs(at, monkeypatch):
    itf = [(frozenset({"PLANET-1", "RING-1"}), 389.0), (frozenset({"PIN-1", "PLANET-1"}), 0.4)]
    out, _ = run(at, monkeypatch, locked=False, itf=itf)
    assert not out["ok"]
    assert all("PLANET-1 / RING-1" in p and "PIN-1" not in p for p in out["problems"])


def test_turn_keeps_one_row_through_noise(at):
    """Live 2026-12-10: a planet's X and Y rows are both square to Z; picking 'the most square' anew each time
    jumped 90 deg on 1e-9 noise. turn() measures the same row before and after."""
    a = xf(0)
    a[5] = 1e-12
    b = at.rotated(xf(0), (0, 0, 1), (0, 0, 0), -25)
    b[2] = 1e-9
    assert at.turn(a, b, (0, 0, 1)) == pytest.approx(-25, abs=1e-6)


def test_noisy_planet_rows_still_measure_right(at, monkeypatch):
    out, _ = run(at, monkeypatch, locked=False, noise=True)
    assert out["ok"], out["problems"]


def test_follower_past_180_is_added_up_in_steps(at, monkeypatch):
    """The carrier drives; the sun turns 5 x 40 = 200 deg, which a single before/after read calls -160."""
    r = at.planetary_ratios(12, 18, 48)
    exp = {"SUN-1": 1 / r["carrier"], "PLANET-1": r["planet"] / r["carrier"], "RING-1": 0}
    out, _ = run(at, monkeypatch, locked=False, driver="CARRIER-1", expected=exp)
    assert out["ok"], out["problems"]
    assert out["rows"][-1]["followers"]["SUN-1"] == pytest.approx(200, abs=1e-3)


def test_driver_alone_retries_with_a_part_on_the_line(at, monkeypatch):
    """Live 2026-12-10: dragging the sun moved it alone (and so it 'hit' the planets); dragging the carrier drove
    the train. The planet is off the line, so it is skipped as a driver even though it is listed first."""
    r = at.planetary_ratios(12, 18, 48)
    exp = {"PLANET-1": r["planet"], "CARRIER-1": r["carrier"], "RING-1": 0}
    out, _ = run(at, monkeypatch, locked=False, alone=("SUN-1",), expected=exp)
    assert out["ok"], out["problems"]
    assert out["driver"] == "CARRIER-1" and "turned alone" in out["note"]
    assert out["rows"][-1]["followers"]["SUN-1"] == pytest.approx(200, abs=1e-3)


def test_driver_alone_with_nothing_else_to_drive_fails_clearly(at, monkeypatch):
    out, _ = run(at, monkeypatch, locked=False, alone=("SUN-1", "CARRIER-1"))
    assert not out["ok"]
    assert "turned alone" in out["problems"][0] and any("also turned alone" in p for p in out["problems"])


def test_rebase_and_moved_alone_are_pure(at):
    assert at.rebase({"C": 0.2, "P": -1 / 3, "R": 0, "B": None}, "S", "C") == pytest.approx(
        {"S": 5.0, "P": -5 / 3, "R": 0, "B": None})
    rows = [{"angle": 15, "followers": {"C": 0.0, "R": 0.0}, "problems": ["C turned 0.00 deg, expected 3"]}]
    assert at.moved_alone(rows, {"C": 0.2, "R": 0})
    assert not at.moved_alone([{"angle": 15, "followers": {"C": 3.0}, "problems": []}], {"C": 0.2})


# ---- 2026-12-10 vise: screw drive, travel limits, interference over the whole range -----------------------------
def vise(at, monkeypatch, pitch=3.0, stop=(43.0, 143.0), itf_from=None):
    """A screw (turns about x through (0,0,45)) drives a jaw along x: pitch mm per turn. stop=(lo, hi) clamps the
    jaw like a limit mate (None = tonight: it slides on forever). itf_from: jaw x past which it hits the body."""
    screw, jaw = Comp("SCREW-1"), Comp("JAW-1", origin=(93, 0, 0))
    s0, j0 = list(screw.data), list(jaw.data)
    ax = (1, 0, 0)

    def clamp(x):
        return x if stop is None else min(max(x, stop[0]), stop[1])

    def solve(c, arr):
        if c is screw:                  # steps < 180 deg: add them up like a solver keeps the real angle
            ang = (jaw.data[9] / 1e-3 - 93) / pitch * 360.0 + at.turn(screw.data, arr, ax)
            x = clamp(93 + pitch * ang / 360.0)
            ang = (x - 93) / pitch * 360.0
            screw.data = at.rotated(s0, ax, (0, 0, 45), ang)
        else:
            x = clamp(arr[9] / 1e-3)
            screw.data = at.rotated(s0, ax, (0, 0, 45), (x - 93) / pitch * 360.0)
        jaw.data = j0[:9] + [x * 1e-3, 0, 0] + j0[12:]
        return True
    screw.solver = jaw.solver = solve
    comps = {"SCREW-1": screw, "JAW-1": jaw}
    asm = types.SimpleNamespace(GetComponents=lambda top: list(comps.values()))
    monkeypatch.setattr(at, "T", lambda o, iface: asm if iface == "IAssemblyDoc" else o)
    monkeypatch.setattr(at, "interferences", lambda a: (
        [(frozenset({"JAW-1", "BODY-1"}), 120.0)] if itf_from is not None and jaw.data[9] / 1e-3 > itf_from else []))
    doc = types.SimpleNamespace(GraphicsRedraw2=lambda: None)
    sw = types.SimpleNamespace(GetMathUtility=lambda: types.SimpleNamespace(CreateTransform=lambda arr: arr))
    return sw, doc, comps


def test_travel_with_stops_passes_and_puts_the_part_back(at, monkeypatch):
    sw, doc, comps = vise(at, monkeypatch)
    out = at.travel_check(sw, doc, "JAW-1", (1, 0, 0), (43, 143))
    assert out["ok"], out["problems"]
    assert out["reached"]["past_hi"] == pytest.approx(143) and out["reached"]["past_lo"] == pytest.approx(43)
    assert comps["JAW-1"].data[9] == pytest.approx(0.093)


def test_travel_without_stops_fails_like_tonights_jaw(at, monkeypatch):
    sw, doc, _ = vise(at, monkeypatch, stop=None)
    out = at.travel_check(sw, doc, "JAW-1", (1, 0, 0), (43, 143))
    assert not out["ok"] and any("no stop past 143" in p for p in out["problems"])
    assert any("no stop past 43" in p for p in out["problems"])


def test_travel_finds_a_collision_away_from_where_the_part_sits(at, monkeypatch):
    sw, doc, _ = vise(at, monkeypatch, itf_from=130)
    out = at.travel_check(sw, doc, "JAW-1", (1, 0, 0), (43, 143))
    assert not out["ok"] and any("JAW-1 at 143" in p and "BODY-1 / JAW-1" in p for p in out["problems"])
    out = at.travel_check(sw, doc, "JAW-1", (1, 0, 0), (43, 143), designed=("JAW-1 / BODY-1",))
    assert out["ok"], out["problems"]


def test_travel_that_cannot_reach_its_end(at, monkeypatch):
    sw, doc, _ = vise(at, monkeypatch, stop=(43, 120))
    out = at.travel_check(sw, doc, "JAW-1", (1, 0, 0), (43, 143))
    assert any("cannot reach 143" in p for p in out["problems"])


def test_linear_check_measures_the_pitch(at, monkeypatch):
    sw, doc, _ = vise(at, monkeypatch, pitch=3.0)
    out = at.linear_check(sw, doc, "SCREW-1", "JAW-1", 3, (1, 0, 0), (0, 0, 45))
    assert out["ok"], out["problems"]
    assert out["measured_mm_per_turn"] == pytest.approx(3.0, rel=1e-3)
    sw, doc, _ = vise(at, monkeypatch, pitch=1.0)            # tonight's mate: 1 mm per turn
    out = at.linear_check(sw, doc, "SCREW-1", "JAW-1", 3, (1, 0, 0), (0, 0, 45))
    assert not out["ok"] and "1.000 mm per turn, expected 3" in out["problems"][0]


def test_parse_travel(at):
    assert at.parse_travel("JAW-1:x:143:43") == {"part": "JAW-1", "axis": (1, 0, 0), "range": (43.0, 143.0),
                                                 "kind": "slide"}
    assert at.parse_travel("LID-1:0,1,0:0:110:turn")["kind"] == "turn"
    with pytest.raises(ValueError):
        at.parse_travel("JAW-1:x:43")
