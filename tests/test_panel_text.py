"""The Claude tab: both languages complete, markup escaped, insight tags in both languages."""
import os
import re

import swpanel_taskpane as tp

HTML = os.path.join(os.path.dirname(tp.HERE), "swpanel", "html", "panel.html")


def test_both_languages_have_every_line():
    assert set(tp.TXT) == {"he", "en"}
    assert set(tp.TXT["he"]) == set(tp.TXT["en"])
    src = open(tp.__file__, encoding="utf-8").read()
    for key in set(re.findall(r'self\.t\("(\w+)"', src)):
        assert key in tp.TXT["he"], key


def test_ui_lang():
    assert tp.ui_lang({"lang": "en"}) == "en"
    assert tp.ui_lang({"lang": "he"}) == "he"
    assert tp.ui_lang({"lang": "fr"}) in tp.LANGS
    assert tp.ui_lang({}) in tp.LANGS


def test_rich_escapes_and_tags():
    out = tp.Bridge.rich("<script>alert(1)</script>")
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert 'class="ins mfg"' in tp.Bridge.rich("[ייצור] כיפוף R1 ייסדק")
    assert 'class="ins mfg"' in tp.Bridge.rich("[Manufacturing] an R1 bend will crack")
    assert 'class="ins warn"' in tp.Bridge.rich("[Note] wall 0.8 mm")
    assert 'class="ins chg"' in tp.Bridge.rich("[שינוי] ביקשת 2 מ\"מ, עשיתי 2.5 מ\"מ כי זה העובי בגיליון")
    assert 'class="ins chg"' in tp.Bridge.rich("[Changed] asked 2 mm, made 2.5 mm: the sheet gauge")
    assert '<span class="num">3.5 mm</span>' in tp.Bridge.rich("wall 3.5 mm")


def test_panel_html_has_both_languages():
    html = open(HTML, encoding="utf-8").read()
    assert 'id="fl_he"' in html and 'id="fl_en"' in html
    blocks = re.findall(r"\n    (he|en): \{(.*?)\] \}", html, re.S)
    keys = {lang: set(re.findall(r"(?:[{,]|^)\s*([a-z0-9]+):", body, re.M)) for lang, body in blocks}
    assert set(keys) == {"he", "en"} and keys["he"] == keys["en"], keys
    for i in re.findall(r"byId\('(\w+)'\)", html):
        assert f'id="{i}"' in html, i


def test_conversations_from_the_local_log(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(tp, "PANEL", str(tmp_path))
    rows = [("2026-12-08 09:00:00", "user", "a", "first chat"), ("2026-12-08 09:01:00", "claude", "a", "ok"),
            ("2026-12-09 10:00:00", "user", "b", "second chat"), ("2026-12-09 10:00:05", "system", "b", "stopped"),
            ("2026-12-09 11:00:00", "claude", None, "no session")]
    with open(tmp_path / "chat.log.jsonl", "w", encoding="utf-8") as f:
        for t, who, sid, text in rows:
            f.write(json.dumps({"t": t, "who": who, "session": sid, "text": text}) + "\n")
        f.write("not json\n")
    convs = tp.Bridge.conversations(None)
    assert [c["sid"] for c in convs] == ["b", "a"]
    assert convs[1]["title"] == "first chat" and convs[1]["t"] == "2026-12-08 09:01:00"
