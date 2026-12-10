"""Short tool answers (token plan item 4): what goes back into the conversation keeps only what a decision needs."""
import json

import brief


def test_brief_drops_empty_keeps_answers():
    v = {"ok": False, "n": 0, "note": None, "rows": [], "warn": "", "extra": {}, "name": "RING"}
    assert brief.brief(v) == {"ok": False, "n": 0, "name": "RING"}


def test_brief_rounds_floats_and_caps_lists():
    out = brief.brief({"v": 76619.80000000003, "w": 2.0, "l": list(range(50))}, list_max=3)
    assert out["v"] == 76619.8 and out["w"] == 2 and isinstance(out["w"], int)
    assert out["l"][:3] == [0, 1, 2] and "+47 more" in out["l"][3]


def test_dumps_is_one_short_line_and_smaller():
    card = {"name": "RING", "volume_mm3": 56156.123456789, "bbox_mm": [124.00000001, 124.0, 12.0],
            "features": [{"name": f"F{i}", "error": None, "suppressed": False} for i in range(10)], "warnings": []}
    s = brief.dumps(card)
    assert "\n" not in s and json.loads(s)["volume_mm3"] == 56156.1
    assert len(s) < 0.7 * len(json.dumps(card, ensure_ascii=False, indent=1))
    assert brief.dumps("printed text\nkept") == "printed text\nkept"
