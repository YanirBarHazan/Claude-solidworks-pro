"""Opt-in anonymous usage count: at most once a week the Claude tab tells the licence server "this install was used
this week, version X, plan Y". Nothing else is sent: no PC name, no user, no email, no file, model or chat content.

    off by default         the user turns it on in the privacy card (or the ... menu); settings.json "usage_ping": true
    company policy wins    %ProgramData%\\ClaudeSolidWorks\\policy.json "usage_ping": false (or "pro": false, which
                           keeps the tab off the licence server altogether) turns it off on every PC, whatever the user chose

What is sent (POST {SERVER}/v1/ping, 5 s timeout, never blocks or breaks anything):
    {"install_id": "<random UUID made for this only>", "version": "2.8.0", "plan": "free" | "trial" | "pro" | "company"}
The install id is random (uuid4), kept in ~/.solidworks-api/usage.json; it is not the licence device id and is not
derived from the PC. Deleting that file makes a new one. The server stores id + ISO week + version + plan; the IP
address is not stored (Cloudflare sees it in transit, as for any request, and the rate limit uses it for a moment).
The id is pseudonymous: it links one install's weeks to each other, never to a person. Rows older than 24 months
are deleted.

    python usage_ping.py status     what would be sent, and whether it is on
"""
import json
import os
import re
import sys
import time
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import policy  # noqa: E402

HOME = os.path.join(os.path.expanduser("~"), ".solidworks-api")
STATE = os.path.join(HOME, "usage.json")
SETTINGS = os.path.join(HOME, "swpanel", "settings.json")
SERVER = os.environ.get("SWPRO_URL", "https://swpro.yanirbh3.workers.dev").rstrip("/")
PLANS = ("free", "trial", "pro", "company")


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def week(t=None):
    """ISO week in UTC, e.g. 2026-W50 (the server counts the same way)."""
    import datetime
    d = datetime.datetime.fromtimestamp(t if t is not None else time.time(), datetime.timezone.utc)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def enabled(settings=None):
    """On only when the user opted in and no company policy forbids it."""
    if not (policy.allowed("usage_ping") and policy.allowed("pro")):
        return False
    s = settings if settings is not None else _read(SETTINGS)
    return s.get("usage_ping") is True


def plan_of(pro_line):
    """The tab's licence line ("PRO: active (pro, active, ...)") -> free / trial / pro / company."""
    m = re.match(r"PRO: active \((\w+)", pro_line or "")
    return m.group(1) if m and m.group(1) in PLANS else "free"


def version():
    try:
        with open(os.path.join(os.path.dirname(HERE), "VERSION"), encoding="utf-8") as f:
            v = f.read().strip()
        return v if re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", v) else "0.0.0"
    except OSError:
        return "0.0.0"


def payload(state, plan):
    return {"install_id": state["install_id"], "version": version(), "plan": plan if plan in PLANS else "free"}


def maybe_send(pro_line="", settings=None, now=None, post=None):
    """Send this week's ping if it is on and not sent yet this week. -> "off" | "sent" | "already" | "failed"."""
    if not enabled(settings):
        return "off"
    state = _read(STATE)
    try:
        uuid.UUID(str(state.get("install_id")), version=4)
    except ValueError:
        state = {"install_id": str(uuid.uuid4())}
    w = week(now)
    if state.get("last_week") == w:
        return "already"
    body = payload(state, plan_of(pro_line))
    try:
        ok = (post or _post)(body)
    except Exception:
        ok = False
    if not ok:
        return "failed"                  # tried again at the next tab start
    state["last_week"] = w
    os.makedirs(HOME, exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f)
    return "sent"


def user_agent():
    # Cloudflare refuses the default "Python-urllib/x" agent (error 1010): without our own every ping would fail
    return f"claude-solidworks/{version()}"


def _post(body):
    req = urllib.request.Request(SERVER + "/v1/ping", data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"content-type": "application/json", "user-agent": user_agent()})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status == 200


if __name__ == "__main__":
    st = _read(STATE)
    print(json.dumps({"on": enabled(), "policy_allows": policy.allowed("usage_ping") and policy.allowed("pro"),
                      "user_opted_in": _read(SETTINGS).get("usage_ping") is True, "server": SERVER,
                      "last_week_sent": st.get("last_week"),
                      "would_send": {"install_id": st.get("install_id", "<made on first send>"), "version": version(),
                                     "plan": "free | trial | pro | company"}}, indent=1))
