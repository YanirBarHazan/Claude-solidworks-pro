"""The tab's plain-language steps, reply markers and selection line."""
import panel_steps as ps


def test_swx_commands_become_plain_words():
    assert ps.step_label("Bash", {"command": 'python "C:/x/swx.py" card'}, "he") == "קורא את המודל"
    assert ps.step_label("Bash", {"command": 'python "C:/x/swx.py" set WALL=3 HOLE_D=6.6'}, "en") == \
        "Changing values: WALL, HOLE_D"
    assert ps.step_label("Bash", {"command": "python swx.py fillet 2 --edges x"}, "en") == "Adding a fillet R2"
    assert ps.step_label("Bash", {"command": "python swx.py run C:/t/a.py"}, "en") == "Working in SolidWorks"


def test_files_and_guides():
    assert ps.step_label("Read", {"file_path": r"C:\a\references\manufacturing.md"}, "he") == "מעיין בהנחיות: ייצור"
    assert ps.step_label("Read", {"file_path": "C:/p/params.txt"}, "en") == "Reading params.txt"
    assert ps.step_label("Write", {"file_path": "C:/p/build.py"}, "en") == "Writing build.py"
    assert ps.step_label("Grep", {"pattern": "x"}, "he") == "מחפש בתיעוד"
    assert ps.step_label("Mystery", {}, "en") == "Working"


def test_no_raw_command_ever_leaks():
    label = ps.step_label("Bash", {"command": 'cmd /c "del C:\\secret" && curl http://x'}, "en")
    assert "del" not in label and "curl" not in label


def test_parse_plan():
    text, plan, marker = ps.parse_reply("My understanding: a bracket.\n1. Part A\n2) Holes\n[[PLAN]]")
    assert marker == "plan" and plan == [(1, "Part A"), (2, "Holes")] and text == "My understanding: a bracket."


def test_parse_next_and_approve():
    assert ps.parse_reply("Step 1 done.\n[[NEXT]]")[2] == "next"
    t, plan, m = ps.parse_reply("Delete Part2?\n[[APPROVE]]")
    assert m == "approve" and plan is None and t == "Delete Part2?"
    assert ps.parse_reply("plain")[2] is None


def test_selection_text():
    assert ps.selection_text("a.SLDPRT", [], "he") == "a.SLDPRT"
    assert ps.selection_text("a.SLDPRT", ["face", "face", "edge"], "he") == "a.SLDPRT · פאה (2), קצה"
    assert ps.selection_text("a.SLDPRT", ["face"], "en") == "a.SLDPRT · face"


def test_parse_pro_marker():
    from panel_steps import parse_pro
    assert parse_pro("זה ב-Pro.\n[[PRO]]") == ("זה ב-Pro.", True)
    assert parse_pro("plain reply") == ("plain reply", False)
    assert parse_pro(None) == (None, False)


def test_idle_new_chat_due():
    import panel_steps as ps
    assert ps.idle_new_chat_due(None, 100_000, 10_000) is None
    assert ps.idle_new_chat_due(1000, 10_000, 1000 + 7200) is None          # small chat: cheap to reload
    assert ps.idle_new_chat_due(1000, 140_000, 1000 + 600) is None          # cache still warm
    assert ps.idle_new_chat_due(1000, 140_000, 1000 + 94 * 60) == 94


def test_local_summary_without_a_model():
    import panel_steps as ps
    rows = [{"who": "user", "text": f"request {i}"} for i in range(9)] + [{"who": "claude", "text": "x" * 900}]
    s = ps.local_summary(rows, "he", job_doc="C:/a/vise.SLDASM")
    assert "vise.SLDASM" in s and "request 8" in s and "request 2" not in s and "..." in s
    assert len(s.splitlines()) <= 10


def test_state_block_is_cut_out_and_carried():
    import panel_steps as ps
    text, st = ps.parse_state("Done: 3 holes.\n<state>\nvise.SLDASM, JAW_W=80\nopen: limits\n</state>")
    assert text == "Done: 3 holes." and st.startswith("vise.SLDASM")
    assert ps.parse_state("no block")[1] is None
    b = ps.carry_block(st, "add limits", "x" * 3000)
    assert b.startswith("<chat_state>") and "JAW_W=80" in b and "add limits" in b and b.endswith("</chat_state>")
    assert len(b) < 2200 and ps.carry_block(None, None, None) == ""
