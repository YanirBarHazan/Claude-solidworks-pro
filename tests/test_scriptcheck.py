"""scriptcheck.py: refuse a script that calls library names that do not exist (before SolidWorks moves), never
refuse a valid one, and explain a failure with the script's line and the matching pitfall."""
import glob
import os
import re
import warnings

import pytest

import scriptcheck as sc

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def refused(src):
    with pytest.raises(sc.ScriptCheckError) as e:
        sc.precheck(src)
    return str(e.value)


def test_no_false_alarm_on_any_script_in_the_repository():
    """The one thing the check must never do is block a valid script."""
    files = glob.glob(os.path.join(REPO, "**", "*.py"), recursive=True)
    assert len(files) > 50
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        for f in files:
            with open(f, encoding="utf-8-sig") as fh:
                sc.precheck(fh.read(), f)


@pytest.mark.parametrize("src,needle", [
    ("pb = PartBuilder(sw, P)\npb.extrud('SK', 5, 'B')\n", "pb.extrud - PartBuilder has no extrud - did you mean extrude"),
    ("pb = swcad.PartBuilder(sw, P)\npb.holewizard('H')\n", "did you mean hole_wizard"),
    ("from swcad import PartBuilder as PBX\nb = PBX(sw, P)\nb.bboxx()\n", "b.bboxx"),
    ("import asmtools\nasmtools.check_interferance(a, {})\n", "asmtools has no check_interferance - did you mean check_interference"),
    ("import drawings as D\nD.make_drawings(sw, 'x', 'y')\n", "did you mean make_drawing"),
    ("c.conect()\n", "sw_common has no conect - did you mean connect"),
    ("pb = PartBuilder(sw, P)\nwith pb.sketch('Front Plane', 'SK') as s:\n    s.rectangle(0, 0, 1, 1)\n",
     "a PartBuilder sketch has no rectangle"),
    ("x = (1,\n", "syntax error, line 1"),
])
def test_refuses(src, needle):
    assert needle in refused(src)


@pytest.mark.parametrize("src", [
    "pb = PartBuilder(sw, P)\npb.extrude('SK', 5, 'B')\npb.doc.ForceRebuild3(False)\nprint(pb.links)\n",
    "for c in comps:\n    c.Name2\n",                       # `c` reused: not sw_common any more
    "pb = PartBuilder(sw, P)\npb = other()\npb.anything()\n",  # bound to two things: not checked
    "import asmtools\nasmtools.C.swDocPART\nasmtools.place\n",
    "pb = PartBuilder(sw, P)\npb.whatever()  # fine\n# swcheck: off\n",
    "\ufeffprint('bom')\n",
    "doc.SomeComMethod()\nsw.AnythingAtAll(1, 2)\n",           # COM objects are never checked
    "swcad = None\nswcad.foo\n",
])
def test_accepts(src):
    sc.precheck(src)


def test_every_known_error_points_at_the_right_pitfall():
    """Renumbering pitfalls.md must not make explain() quote the wrong one."""
    p = sc.pitfalls()
    about = {1: "not callable", 2: "Invoke", 3: "Operation unavailable", 5: "COM object", 14: "FeatureByName",
             16: "SelectByID2", 18: "InsertRefPlane", 9: "SaveAs", 11: "AddComponent5", 38: "OpenDoc6",
             8: "NewDocument"}
    for pat, num in sc.KNOWN:
        assert num in p, f"pitfall {num} missing"
        assert about[num].lower() in p[num].lower(), f"pitfall {num} is no longer about {about[num]}: {p[num][:80]}"


def run_and_explain(tmp_path, body):
    path = tmp_path / "s.py"
    path.write_text(body, encoding="utf-8")
    try:
        exec(compile(body, str(path), "exec"), {})
    except Exception as e:
        return sc.explain(e, str(path))
    raise AssertionError("did not fail")


def test_explain_names_the_script_line_and_the_pitfall(tmp_path):
    r = run_and_explain(tmp_path, "x = 1\nraise RuntimeError('plane PL_TOP failed')\n")
    assert r["script_line"] == "line 2: raise RuntimeError('plane PL_TOP failed')"
    assert r["pitfall"].startswith("pitfalls.md 18:") and "InsertRefPlane" in r["pitfall"]


def test_explain_suggests_the_right_method_name(tmp_path):
    r = run_and_explain(tmp_path, "class PartBuilder:\n    pass\nPartBuilder().extrud()\n")
    assert r["hint"] == "did you mean extrude, _extrude?"


def test_explain_reads_a_com_error(tmp_path):
    class com_error(Exception):
        hresult = -2147352567
    e = com_error(-2147352567, "Exception occurred.", (0, "SldWorks", "bad index", None, 0, 0), None)
    r = sc.explain(e)
    assert r["com_error"] == {"hresult": -2147352567, "text": "Exception occurred.", "detail": "bad index"}
    assert re.match(r"com_error: ", r["error"])
