"""swx comp / mate / move / measure / unmate: the pure parts (references, component lookup, the report) on fakes."""
import importlib
import sys
import types

import pytest

from test_motion import xf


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
    yield importlib.import_module("asmtools")
    sys.modules.pop("asmtools", None)


def test_parse_ref(at):
    assert at.parse_ref("ring-1@0,0,12.5") == ("face", "ring-1", (0.0, 0.0, 12.5))
    assert at.parse_ref("base-1#Top Plane") == ("feat", "base-1", "Top Plane")
    assert at.parse_ref("sub-1/ring-1@1, 2, 3")[1] == "sub-1/ring-1"
    for bad in ("ring-1", "@1,2,3", "ring-1@1,2", "#Top"):
        with pytest.raises(ValueError):
            at.parse_ref(bad)


class Comp:
    def __init__(self, name, data, fixed=False):
        self.Name2, self._d, self._fixed = name, data, fixed
        self.Transform2 = types.SimpleNamespace(ArrayData=data)

    def GetBox(self, a, b):
        o = self._d[9:12]
        return [o[0] - .01, o[1] - .01, o[2], o[0] + .01, o[1] + .01, o[2] + .005]

    def GetPathName(self):
        return "C:/w/" + self.Name2.split("/")[-1].rsplit("-", 1)[0] + ".SLDPRT"

    def IsFixed(self):
        return self._fixed

    def IsSuppressed(self):
        return False

    def GetBody(self):
        return None


class Doc:
    def __init__(self, comps):
        self._c = comps

    def GetComponents(self, top):
        return self._c

    def FirstFeature(self):
        return None


def test_find_component_by_tree_name_short_name_or_path(at):
    d = Doc([Comp("ring-1", xf(0)), Comp("planet-1", xf(0)), Comp("planet-2", xf(0)), Comp("sub-1/sun-1", xf(0))])
    assert at.find_component(d, "ring-1").Name2 == "ring-1"
    assert at.find_component(d, "ring").Name2 == "ring-1"
    assert at.find_component(d, "sun").Name2 == "sub-1/sun-1"
    with pytest.raises(RuntimeError, match="matches 2"):
        at.find_component(d, "planet")
    with pytest.raises(RuntimeError, match="there are: planet-1"):
        at.find_component(d, "gear")


def test_comp_report_in_one_answer(at):
    d = Doc([Comp("ring-1", xf(90, (10, 0, 5)))])
    r = at.comp_report(d, "ring")
    assert r["origin_mm"] == pytest.approx([10, 0, 5]) and r["x_axis"] == pytest.approx([0, 1, 0], abs=1e-4)
    assert r["box_mm"]["size"] == pytest.approx([20, 20, 5]) and r["file"] == "ring.SLDPRT"
    assert r["mates"] == [] and r["cylinders"] == [] and "floating" in r["note"]


def test_to_world(at):
    a = xf(90, (10, 0, 0))
    assert at.to_world(a, (0.001, 0, 0)) == pytest.approx((0.01, 0.001, 0))
    assert at.dir_to_world(a, (1, 0, 0)) == pytest.approx((0, 1, 0), abs=1e-12)
