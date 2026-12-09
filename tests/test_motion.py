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


def gearbox(at, locked):
    """Sun drives carrier (0.2) and planet spin (-1/3); ring fixed. locked=True: tonight's plane mates."""
    comps = {n: Comp(n) for n in ("SUN-1", "CARRIER-1", "PLANET-1", "RING-1")}
    start = {n: list(c.data) for n, c in comps.items()}
    ratios = at.planetary_ratios(12, 18, 48)

    def solve(c, arr):
        if locked:
            return True
        turn = at._delta(at.spin(start["SUN-1"], (0, 0, 1)), at.spin(arr, (0, 0, 1)))
        c.data = list(arr)
        comps["CARRIER-1"].data = at.rotated(start["CARRIER-1"], (0, 0, 1), (0, 0, 0), turn * ratios["carrier"])
        comps["PLANET-1"].data = at.rotated(start["PLANET-1"], (0, 0, 1), (0, 0, 0), turn * ratios["planet"])
        return True
    for c in comps.values():
        c.solver = solve
    asm = types.SimpleNamespace(GetComponents=lambda top: list(comps.values()))
    doc = types.SimpleNamespace(GraphicsRedraw2=lambda: None, **{})
    sw = types.SimpleNamespace(GetMathUtility=lambda: types.SimpleNamespace(CreateTransform=lambda arr: arr))
    return sw, doc, asm, comps, ratios


def run(at, monkeypatch, locked, itf=()):
    sw, doc, asm, comps, r = gearbox(at, locked)
    monkeypatch.setattr(at, "T", lambda o, iface: asm if iface == "IAssemblyDoc" else o)
    monkeypatch.setattr(at, "interferences", lambda a: list(itf))
    out = at.motion_check(sw, doc, "SUN-1", {"CARRIER-1": r["carrier"], "PLANET-1": r["planet"], "RING-1": 0},
                          interference=bool(itf), designed=("PIN-1 / PLANET-1",))
    return out, comps


def test_motion_check_passes_a_working_gearbox_and_puts_the_driver_back(at, monkeypatch):
    out, comps = run(at, monkeypatch, locked=False)
    assert out["ok"], out["problems"]
    assert out["rows"][-1]["followers"]["CARRIER-1"] == pytest.approx(8.0, abs=1e-3)
    assert at.spin(comps["SUN-1"].data, (0, 0, 1)) == pytest.approx(0, abs=1e-9)


def test_motion_check_fails_tonights_locked_gearbox(at, monkeypatch):
    out, _ = run(at, monkeypatch, locked=True)
    assert not out["ok"] and "locked or blocked" in out["problems"][0]


def test_motion_check_reports_tooth_interference_but_not_designed_pairs(at, monkeypatch):
    itf = [(frozenset({"PLANET-1", "RING-1"}), 389.0), (frozenset({"PIN-1", "PLANET-1"}), 0.4)]
    out, _ = run(at, monkeypatch, locked=False, itf=itf)
    assert not out["ok"]
    assert all("PLANET-1 / RING-1" in p and "PIN-1" not in p for p in out["problems"])
