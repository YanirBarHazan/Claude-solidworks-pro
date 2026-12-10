"""Lessons from the logs, zero tokens: the day's costly requests and the errors that repeated."""
import daylog


def test_token_hotspots_names_the_loop_and_the_long_chat():
    rows = [{"time": "2026-12-09 23:06:10", "turns": "49", "input": "10", "cache_write": "50000",
             "cache_read": "2260000", "output": "9000", "request": "תקן את התיבה"},
            {"time": "2026-12-09 21:00:00", "turns": "4", "input": "10", "cache_write": "0", "cache_read": "90000",
             "output": "500", "request": "small"}]
    hot = daylog.token_hotspots(rows)
    assert len(hot) == 1 and "23:06" in hot[0] and "2.3M" in hot[0] and "49 קריאות" in hot[0]


def test_repeated_errors_suggest_a_lesson():
    runs = [{"ok": False, "error": "SelectByID2 returned False"}] * 2 + [{"ok": False, "error": "once"}, {"ok": True}]
    out = daylog.repeated_errors(runs)
    assert len(out) == 1 and out[0].startswith("2 פעמים: SelectByID2") and "learned.py add" in out[0]
