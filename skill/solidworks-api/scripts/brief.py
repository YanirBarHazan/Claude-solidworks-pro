"""Short tool answers: every command result goes back into Claude's conversation and is read again on every later
call of that turn (2026-12-09: the cost of a turn was tool calls x context). brief() keeps what a decision needs:
    - keys with nothing in them (None, "", [], {}) are left out - an absent key means "nothing there";
    - floats keep 6 significant digits (76619.8 mm3, not 76619.80000000003);
    - a list longer than LIST_MAX keeps its first LIST_MAX items and says how many more there are;
    - one line of compact JSON, no indent (indent=1 cost ~25 % more characters on model cards).
False, 0 and "ok" stay: they are answers. Strings are kept whole (a script's own print is its answer).
Standard library only."""
import json

LIST_MAX = 40


def _empty(v):
    return v is None or (isinstance(v, (str, list, dict, tuple)) and len(v) == 0)


def brief(v, list_max=LIST_MAX):
    if isinstance(v, bool) or v is None or isinstance(v, (int, str)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        r = float(f"{v:.6g}")
        return int(r) if r.is_integer() and abs(r) < 1e15 else r
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            x = brief(x, list_max)
            if not _empty(x):
                out[k] = x
        return out
    if isinstance(v, (list, tuple)):
        items = [brief(x, list_max) for x in v[:list_max]]
        if len(v) > list_max:
            items.append(f"... +{len(v) - list_max} more (ask with --full for all)")
        return items
    return str(v)


def dumps(v, list_max=LIST_MAX):
    """The text Claude reads: brief(v) as one compact JSON line (a string result is returned as it is)."""
    if isinstance(v, str):
        return v
    return json.dumps(brief(v, list_max), ensure_ascii=False, separators=(",", ":"))
