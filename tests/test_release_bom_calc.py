"""The base tools that answer "Claude can't read SolidWorks files, export a BOM or check a design": the pre-release
check (releasecheck.py), the BOM to Excel (bom.py + xlsxw.py) and the calculations that show their work (calc.py).
Their pure parts - the SolidWorks reading is covered live (scripts/live_release_bom.py, on a real SolidWorks)."""
import re
import zipfile

import pytest

import bom
import calc
import panel_steps
import releasecheck
import swpanel_taskpane as tp
import xlsxw


# ---------------------------------------------------------------- xlsx writer
def test_xlsx_is_a_valid_workbook(tmp_path):
    p = str(tmp_path / "t.xlsx")
    xlsxw.write(p, [xlsxw.Sheet("עץ מוצר", [["a", "b", "c"], [1, 2.5, xlsxw.Formula("A2*B2", 2.5)],
                                             ["<&>\x01", None, True]], rtl=True),
                    xlsxw.Sheet("עץ מוצר", [["x"]])])                     # duplicate name -> renamed
    with zipfile.ZipFile(p) as z:
        assert z.testzip() is None
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
        assert 'rightToLeft="1"' in sheet and "<f>A2*B2</f><v>2.5</v>" in sheet and "&lt;&amp;&gt;" in sheet
        assert 'name="עץ מוצר_2"' in z.read("xl/workbook.xml").decode()
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.load_workbook(p)
    ws = wb.worksheets[0]
    assert ws.sheet_view.rightToLeft and ws.freeze_panes == "A2"
    assert ws["C2"].value == "=A2*B2" and ws["B2"].value == 2.5 and ws["A3"].value == "<&>"


def test_col_letters():
    assert [xlsxw.col_letter(i) for i in (0, 25, 26, 27, 701, 702)] == ["A", "Z", "AA", "AB", "ZZ", "AAA"]


def test_free_path_keeps_a_free_name(tmp_path):
    p = str(tmp_path / "b.xlsx")
    assert xlsxw.free_path(p) == p
    open(p, "w").close()
    assert xlsxw.free_path(p) == p          # not locked: overwritten


# ---------------------------------------------------------------- BOM
def node(name, kind="part", children=None, cfg="Default", **kw):
    n = {"name": name, "path": rf"C:\p\{name}.{'SLDASM' if kind == 'assembly' else 'SLDPRT'}", "config": cfg,
         "kind": kind, "props": kw.pop("props", {}), "material": kw.pop("material", "AISI 304"),
         "mass_kg": kw.pop("mass", 0.5), "notes": kw.pop("notes", [])}
    if children is not None:
        n["children"] = children
    return n


def tree():
    screw = node("screw", props={"PartNo": "S-1", "Description": "M6x20"}, mass=0.01)
    sub = node("hinge", "assembly", [node("leaf", props={"מספר חלק": "L-7"}), node("leaf", props={"מספר חלק": "L-7"}),
                                     screw], mass=None)
    return {"name": "top.SLDASM", "path": r"C:\p\top.SLDASM", "config": "Default",
            "children": [node("base", props={"PartNo": "B-1", "Description": "בסיס"}, mass=2.0), sub, sub,
                         screw, screw, screw, screw]}


def test_indented_numbering_and_quantities():
    rows = [(item, level, n["name"], q) for item, level, n, q in bom.indented(tree())]
    assert rows == [("1", 1, "base", 1), ("2", 1, "hinge", 2), ("2.1", 2, "leaf", 2), ("2.2", 2, "screw", 1),
                    ("3", 1, "screw", 4)]


def test_parts_list_multiplies_through_sub_assemblies():
    flat = {g["node"]["name"]: g["qty"] for g in bom.flat_parts(tree())}
    assert flat == {"base": 1, "leaf": 4, "screw": 6}      # screws: 4 on top + 1 in each of 2 hinges


def test_bom_sheets_and_summary():
    sheets, s = bom.build_sheets(tree(), extra=["Vendor"], lang="he", meta={"expected_instances": 11})
    assert s["distinct_parts"] == 3 and s["part_instances"] == 11 and s["rows"] == 5
    assert s["total_mass_kg"] == round(2.0 + 4 * 0.5 + 6 * 0.01, 4)
    bom_rows = sheets[0].rows
    assert bom_rows[0][2] == "מספר חלק" and bom_rows[0][-1] == "Vendor" and sheets[0].rtl
    assert bom_rows[1][2] == "B-1" and bom_rows[1][3] == "בסיס"
    assert bom_rows[3][2] == "L-7"                          # Hebrew property name is a part number too
    assert bom_rows[2][7] is None                           # a sub-assembly without mass: no total formula
    assert isinstance(bom_rows[1][7], xlsxw.Formula) and bom_rows[1][7].text == "E2*G2"
    parts = sheets[1].rows
    assert parts[-1][3].text == "SUM(D2:D4)" and parts[-1][3].value == 11
    details = dict((r[0], r[1]) for r in sheets[2].rows)
    assert "11 = 11" in details["בדיקה"]


def test_bom_part_number_falls_back_to_the_file_name_and_notes_are_listed():
    t = {"name": "t", "path": "t", "config": "", "children": [node("bracket", notes=["lw"], material=None)]}
    sheets, s = bom.build_sheets(t, lang="en")
    assert sheets[0].rows[1][2] == "bracket" and not sheets[0].rtl
    assert s["notes"] and "lightweight" in s["notes"][0] and "bracket.SLDPRT" in s["notes"][0]   # the file, too


def test_bom_workbook_round_trip(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    sheets, _ = bom.build_sheets(tree(), lang="he")
    p = xlsxw.write(str(tmp_path / "top_BOM.xlsx"), sheets)
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames == ["עץ מוצר", "רשימת חלקים", "פרטים"]
    assert [r[1].value for r in wb["רשימת חלקים"].iter_rows(min_row=2, max_row=4)] == ["B-1", "L-7", "S-1"]


def test_default_out_is_next_to_the_assembly():
    assert bom.default_out(r"C:\proj\frame.SLDASM") == r"C:\proj\frame_BOM.xlsx"


# ---------------------------------------------------------------- pre-release check
def test_verdict():
    c = releasecheck.check
    assert releasecheck.verdict([c("saved", "pass", ""), c("sketches", "info", "")]) == "ready"
    assert releasecheck.verdict([c("saved", "warn", ""), c("material", "pass", "")]) == "warnings"
    assert releasecheck.verdict([c("saved", "warn", ""), c("material", "fail", "")]) == "not_ready"


def test_required_properties_accept_aliases():
    req = releasecheck.parse_props("PartNo,Description,Finish")
    assert req == ["@pn", "@desc", "Finish"]
    assert releasecheck.missing_props({'מק"ט': "123", "תיאור": "x", "Finish": "anodise"}, req) == []
    assert releasecheck.missing_props({"Part Number": " ", "description": "x"}, req) == ["PartNo", "Finish"]


def test_duplicate_part_numbers():
    docs = [{"path": r"C:\a.SLDPRT", "props": {"PartNo": "100"}}, {"path": r"C:\b.SLDPRT", "props": {"מספר חלק": "100"}},
            {"path": r"C:\c.SLDPRT", "props": {"PartNo": "200"}}, {"path": r"C:\a.SLDPRT", "props": {"PartNo": "100"}}]
    assert releasecheck.duplicate_part_numbers(docs) == [("100", ["a.SLDPRT", "b.SLDPRT"])]


def test_interference_with_a_fastener_is_probably_designed():
    pairs = [{"components": ["plate-1", "bracket-1"], "paths": ["plate.SLDPRT", "bracket.SLDPRT"], "mm3": 12.0},
             {"components": ["plate-1", "ISO 4762 M6 x 20-1"], "paths": ["plate.SLDPRT", "x.SLDPRT"], "mm3": 3.0},
             {"components": ["frame-1", "בורג-2"], "paths": [], "mm3": 1.0}]
    bad, designed = releasecheck.classify_interference(pairs)
    assert [p["mm3"] for p in bad] == [12.0] and len(designed) == 2


def result(lang="he"):
    c = releasecheck.check
    res = {"doc": "frame.SLDASM", "path": r"C:\p\frame.SLDASM", "date": "2026-12-09 12:00", "seconds": 3.1,
           "checks": [c("saved", "pass", "שמור"), c("material", "fail", "2 מתוך 9 חלקים בלי חומר", ["a.SLDPRT"]),
                      c("interference", "skipped", "--quick"), c("sketches", "info", "1"),
                      c("properties", "warn", "3 <docs>")]}
    res["verdict"] = releasecheck.verdict(res["checks"])
    return res


def test_card_lines_worst_first_and_never_start_with_english_in_hebrew():
    lines = releasecheck.card_lines(result(), "he")
    assert lines[0] == "**לא מוכן לשחרור: frame**"
    assert [re.match(r"\[(.+?)\]", x).group(1) for x in lines[1:]] == ["נכשל", "אזהרה", "מידע", "תקין"]
    assert lines[-1] == "[תקין] שמירה"                       # what passed: one short line
    for x in lines[1:]:
        assert not re.match(r"^\[[^\]]+\] [A-Za-z]", x), x         # RTL: the title after the tag is Hebrew
    en = releasecheck.card_lines(result(), "en")
    assert en[1].startswith("[Fail] Material")


def test_counts_read_naturally():
    assert releasecheck.pl(1, True, "זוג אחד מתנגש", "זוגות מתנגשים", "pair", "pairs") == "זוג אחד מתנגש"
    assert releasecheck.pl(3, True, "זוג אחד מתנגש", "זוגות מתנגשים", "pair", "pairs") == "3 זוגות מתנגשים"
    assert releasecheck.pl(1, False, "", "", "pair", "pairs") == "1 pair"


def test_report_html_is_rtl_and_escaped():
    h = releasecheck.report_html(result(), "he")
    assert 'dir="rtl"' in h and "לא מוכן לשחרור" in h and "&lt;docs&gt;" in h and "<docs>" not in h


def test_the_tab_draws_card_lines_as_one_box():
    text = "\n".join(releasecheck.card_lines(result(), "he")) + "\nלתקן קודם את החומר"
    out = tp.Bridge.rich(text)
    assert out.count('class="chk"') == 1 and out.count("#3b1518") == 1 and out.count("#123a29") == 1
    assert out.index('class="chk"') < out.index("לתקן קודם")
    assert out.count('class="chk"') == 1
    assert tp.Bridge.rich("[Warn] a\nplain\n[Pass] b").count('class="chk"') == 2


def test_open_marker_only_for_documents():
    text, paths = panel_steps.parse_opens('BOM ready\n[[OPEN C:\\p\\frame_BOM.xlsx]]\n[[OPEN "C:\\evil.exe"]]')
    assert text == "BOM ready" and paths == ["C:\\p\\frame_BOM.xlsx"]


def test_step_labels():
    assert panel_steps.step_label("Bash", {"command": 'python "C:/x/swx.py" bom --out a.xlsx'}) == "מייצא עץ מוצר לאקסל"
    assert panel_steps.step_label("Bash", {"command": "python swx.py release_check"}, "en") == \
        "Checking the design before release"
    assert panel_steps.step_label("Bash", {"command": "python C:/s/calc.py bolt d=8"}) == "מחשב"


# ---------------------------------------------------------------- calculations
def test_bolt_m8_8_8_matches_the_tables():
    r = calc.compute("bolt", {"d": 8, "grade": "8.8"}, "en")
    v = {s["sym"]: s["value"] for s in r["steps"]}
    assert v["As"] == pytest.approx(36.6, abs=0.05)          # ISO 898-1 table: 36.6 mm²
    assert v["Fp"] == pytest.approx(21200, rel=0.01)          # proof load M8 8.8: 21 200 N
    assert v["T"] == pytest.approx(25.5, abs=0.2)
    srcs = {i["sym"]: i["source"] for i in r["inputs"]}
    assert "ISO 261" in srcs["P"] and "8.8" in srcs["Sp"]
    assert calc.compute("bolt", {"d": 20, "grade": "8.8"})["inputs"][2]["value"] == 600     # above M16


def test_every_step_shows_formula_numbers_and_source():
    r = calc.compute("bolt", {"d": 10, "grade": "10.9", "K": 0.18}, "he")
    for s in r["steps"]:
        assert s["formula"] and s["with_numbers"] and s["source"]
    text = "\n".join(r["lines"])
    assert "T = K · Fi · d" in text and "0.18·" in text and "מקור:" in text
    for line in r["lines"]:
        assert not re.match(r"^[A-Za-z]", line), line


def test_thermal_gap_and_negative_numbers():
    r = calc.compute("thermal", {"L": 500, "dT": 60, "material": "aluminium", "material2": "steel"})
    v = {s["sym"]: s["value"] for s in r["steps"]}
    assert v["dL"] == pytest.approx(0.693) and v["dGap"] == pytest.approx(0.36 - 0.693)
    r = calc.compute("thermal", {"L": 100, "dT": -20, "alpha": 12})
    assert "(-20)" in r["steps"][0]["with_numbers"]


def test_snap_check_fails_when_strain_too_high():
    r = calc.compute("snap", {"t": 2, "y": 1.5, "L": 10, "b": 5, "E": 2300, "eps_max": 2})
    assert r["steps"][0]["value"] == pytest.approx(4.5) and r["checks"][0]["ok"] is False
    assert any(x.startswith("[נכשל]") for x in r["lines"])


def test_bad_inputs_are_refused():
    with pytest.raises(KeyError):
        calc.compute("beam", {})                    # stress / deflection is Pro, not here
    with pytest.raises(ValueError):
        calc.compute("bolt", {"grade": "8.8"})      # d missing
    with pytest.raises(ValueError):
        calc.compute("bolt", {"d": 7})              # no coarse pitch for M7
    with pytest.raises(ValueError):
        calc.compute("thermal", {"L": 1, "dT": 1, "material": "unobtainium"})


def test_excel_formulas_follow_the_inputs():
    assert calc.to_excel("pi/4*(d-0.9382*P)**2", {"d": "C2", "P": "C3"}) == "PI()/4*(C2-0.9382*C3)^2"
    assert calc.to_excel("16*T/(pi*d**3)", {"T": "C5", "d": "C2"}) == "16*C5/(PI()*C2^3)"
    with pytest.raises(ValueError):
        calc.to_excel("__import__('os')", {})
    r = calc.compute("bolt", {"d": 8})
    sh = calc.sheets([r])[0]
    formulas = [row[2] for row in sh.rows if isinstance(row[2], xlsxw.Formula)]
    assert [f.text for f in formulas] == ["PI()/4*(C2-0.9382*C3)^2", "C4*C8", "C6*C9", "C5*C10*C2/1000"]


def test_calc_workbook_evaluates_like_python(tmp_path):
    """The cached values Excel shows before it recalculates are the Python results."""
    openpyxl = pytest.importorskip("openpyxl")
    r = calc.compute("torque", {"P": 1.5, "n": 1450, "i": 20, "eta": 0.95})
    p = calc.write_xlsx(str(tmp_path / "c.xlsx"), [r])
    ws = openpyxl.load_workbook(p, data_only=True).worksheets[0]
    got = [row[2] for row in ws.iter_rows(min_row=1, values_only=True) if row[1] == "T_out"]
    assert got[0] == pytest.approx(9549 * 1.5 / 1450 * 20 * 0.95)
