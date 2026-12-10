"""What worked on THIS machine: one line per lesson, found again by a keyword instead of re-discovered by trial runs
(2026-12-09: three agents each spent several runs on the same circular-pattern selection and edge-picking
failures; one had already found the fix).

    python learned.py add "circular pattern" "axis Select2 mark 1, feature mark 4, FeatureCircularPattern5" \
        --failed "FeatureCircularPattern5 returned None with marks 0/0"
    python learned.py find pattern            the matching lessons, newest first, at most 8 lines
    python learned.py list                    the last 20

Stored locally in ~/.solidworks-api/learned.jsonl (SW_LEARNED moves it): never sent anywhere. The SolidWorks
version is recorded with each lesson when known (SW_REV), because API behaviour changes between versions.
"""
import json
import os
import sys
import time

PATH = os.environ.get("SW_LEARNED") or os.path.join(os.path.expanduser("~"), ".solidworks-api", "learned.jsonl")
MAX_TEXT = 300


def add(topic, worked, failed="", rev=None, path=None):
    path = path or PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    row = {"t": time.strftime("%Y-%m-%d %H:%M"), "topic": topic.strip()[:80], "worked": worked.strip()[:MAX_TEXT],
           "failed": failed.strip()[:MAX_TEXT], "rev": rev or os.environ.get("SW_REV", "")}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def rows(path=None):
    path = path or PATH
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def find(words, path=None, limit=8):
    """Lessons whose topic / worked / failed contain every word (case-insensitive), newest first; a topic seen
    again keeps only its newest lesson."""
    ws = [w.lower() for w in words if w]
    seen, out = set(), []
    for r in reversed(rows(path)):
        text = " ".join(str(r.get(k, "")) for k in ("topic", "worked", "failed")).lower()
        if all(w in text for w in ws) and r.get("topic") not in seen:
            seen.add(r.get("topic"))
            out.append(r)
        if len(out) >= limit:
            break
    return out


def line(r):
    s = f"{r['topic']}: {r['worked']}"
    if r.get("failed"):
        s += f"  (not: {r['failed']})"
    if r.get("rev"):
        s += f"  [SW {r['rev']}]"
    return s


def main(argv):
    if not argv or argv[0] not in ("add", "find", "list"):
        print(__doc__)
        return 2
    if argv[0] == "add":
        if len(argv) < 3:
            print("add TOPIC WORKED [--failed TEXT]")
            return 2
        failed = argv[argv.index("--failed") + 1] if "--failed" in argv else ""
        print(line(add(argv[1], argv[2], failed)))
        return 0
    found = find(argv[1:]) if argv[0] == "find" else list(reversed(rows()))[:20]
    print("\n".join(line(r) for r in found) or "nothing learned about that yet")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
