"""What the Claude tab shows while Claude works, in plain words (no tool names, no paths, no JSON).
Pure functions - tested in tests/test_panel_steps.py.

    step_label(tool, input, lang) -> "Reading the model" / "Changing values: WALL, HOLE_D" ...
    parse_reply(text) -> (text to show, plan steps or None, marker)   markers: approve / plan / next
    selection_text(doc, types, lang) -> "bracket.SLDPRT · face ×2"
"""
import os
import re
import shlex

L = {
    "he": {"card": "קורא את המודל", "info": "בודק את מה שבחרת", "set": "משנה ערכים: {names}",
           "fillet": "מוסיף פילט R{r}", "save": "שומר את הקובץ", "run": "מבצע פעולה בסולידוורקס",
           "ping": "בודק חיבור לסולידוורקס", "read_doc": "מעיין בהנחיות: {name}", "read": "קורא {name}",
           "write": "כותב {name}", "edit": "מעדכן {name}", "search": "מחפש בתיעוד",
           "python": "מחשב", "skill": "טוען ידע מקצועי", "todo": "מסדר את השלבים", "other": "עובד",
           "dir": "בודק את התיקייה", "asm_check": "בודק את ההרכבה", "release_check": "בודק את התכן לפני שחרור",
           "bom": "מייצא עץ מוצר לאקסל"},
    "en": {"card": "Reading the model", "info": "Looking at your selection", "set": "Changing values: {names}",
           "fillet": "Adding a fillet R{r}", "save": "Saving the file", "run": "Working in SolidWorks",
           "ping": "Checking the SolidWorks link", "read_doc": "Reading the guide: {name}", "read": "Reading {name}",
           "write": "Writing {name}", "edit": "Updating {name}", "search": "Searching the guide",
           "python": "Calculating", "skill": "Loading know-how",
           "todo": "Organising the steps", "other": "Working", "dir": "Checking the folder",
           "asm_check": "Checking the assembly", "release_check": "Checking the design before release",
           "bom": "Exporting the BOM to Excel"},
}
SEL = {"he": {"edge": "קצה", "face": "פאה", "vertex": "נקודה", "plane": "מישור", "axis": "ציר", "component": "רכיב",
              "feature": "פיצ'ר", "dimension": "מידה", "sketch": "סקיצה", "sketch segment": "קטע בסקיצה",
              "sketch point": "נקודה בסקיצה"},
       "en": {}}
GUIDE_NAMES = {"he": {"SKILL": "שיטת העבודה", "pitfalls": "מלכודות API", "manufacturing": "ייצור",
                      "verification": "בדיקות", "assemblies": "הרכבות", "drawings": "שרטוטים",
                      "engineering": "חישובים הנדסיים",
                      "fdm_printing": "הדפסת תלת-ממד"},
               "en": {"SKILL": "the method", "pitfalls": "API pitfalls", "fdm_printing": "3D printing"}}


def _base(path):
    return os.path.basename(str(path).replace("\\", "/").rstrip("/")) or str(path)


def _guide(path, lang):
    name = os.path.splitext(_base(path))[0]
    return GUIDE_NAMES.get(lang, {}).get(name, name.replace("_", " "))


def step_label(tool, inp, lang="he"):
    t = L.get(lang, L["he"])
    inp = inp or {}
    if tool == "Bash":
        cmd = inp.get("command", "")
        try:
            words = shlex.split(cmd, posix=True)
        except ValueError:
            words = cmd.split()
        names = [w for w in words if w.lower().endswith(".py")]
        script = _base(names[0]).lower() if names else ""
        if script == "swx.py":
            i = next(i for i, w in enumerate(words) if w.lower().endswith("swx.py"))
            sub = words[i + 1] if len(words) > i + 1 else ""
            rest = words[i + 2:]
            if sub == "set":
                ns = [a.split("=")[0] for a in rest if "=" in a]
                return t["set"].format(names=", ".join(ns[:4]) + (" ..." if len(ns) > 4 else ""))
            if sub == "fillet":
                return t["fillet"].format(r=rest[0] if rest else "")
            return t.get(sub, t["run"])
        if script:
            return t["python"] if script.startswith(("calc", "check")) else t["run"]
        if words and words[0] in ("ls", "dir", "mkdir", "tasklist"):
            return t["dir"]
        return t["other"]
    if tool == "Read":
        p = inp.get("file_path", "")
        low = p.replace("\\", "/").lower()
        if "/references/" in low or low.endswith("skill.md") or low.endswith("panel_prompt.md"):
            return t["read_doc"].format(name=_guide(p, lang))
        return t["read"].format(name=_base(p))
    if tool in ("Write",):
        return t["write"].format(name=_base(inp.get("file_path", "")))
    if tool in ("Edit", "MultiEdit"):
        return t["edit"].format(name=_base(inp.get("file_path", "")))
    if tool in ("Grep", "Glob"):
        return t["search"]
    if tool == "Skill":
        return t["skill"]
    if tool == "TodoWrite":
        return t["todo"]
    return t["other"]


PLAN_LINE = re.compile(r"^\s*(\d{1,2})[.)]\s+(.+)$")


def parse_reply(text):
    """-> (text without markers, plan steps [(n, text)] or None, marker or None).
    [[PLAN]]: the numbered lines of the reply are a plan waiting for approval; [[NEXT]]: one step was done and
    Claude waits before the next; [[APPROVE]]: an irreversible action waits for a yes / no."""
    text = text or ""
    marker = None
    for m in ("PLAN", "NEXT", "APPROVE"):
        if f"[[{m}]]" in text:
            marker = marker or m.lower()
            text = text.replace(f"[[{m}]]", "")
    text = text.strip()
    plan = None
    if marker == "plan":
        keep, plan = [], []
        for line in text.split("\n"):
            m = PLAN_LINE.match(line)
            if m:
                plan.append((int(m.group(1)), m.group(2).strip()))
            else:
                keep.append(line)
        text = "\n".join(keep).strip()
        plan = plan or None
    return text, plan, marker


def selection_text(doc, types, lang="he"):
    if not types:
        return doc
    names = SEL.get(lang, {})
    counts = {}
    for x in types:
        counts[x] = counts.get(x, 0) + 1
    parts = [names.get(k, k) + (f" ({n})" if n > 1 else "") for k, n in counts.items()]
    return f"{doc} · " + ", ".join(parts[:3]) + (" ..." if len(parts) > 3 else "")


AGENT_LINE = re.compile(r"^\s*\[\[AGENT\s+([^\]]+)\]\]\s*(.+)$")
IMAGE_LINE = re.compile(r"\[\[IMAGE\s+(.+?)\]\]")


MODELS = ("haiku", "sonnet", "opus")


def parse_agents(text):
    """Lines `[[AGENT name]] task` hand a sub-task to a background agent; options after `|` in the brackets:
    `[[AGENT frame | after: base, lid | model: haiku]]` (after = agents that must finish first; model = haiku /
    sonnet / opus; `manager` = it plans a sub-assembly and hands its parts to workers).
    -> (text without them, [(name, task, {"after": [...], "model": str|None, "manager": bool})])."""
    keep, agents = [], []
    for line in (text or "").split("\n"):
        m = AGENT_LINE.match(line)
        if not m:
            keep.append(line)
            continue
        head = [x.strip() for x in m.group(1).split("|")]
        opts = {"after": [], "model": None, "manager": False}
        for o in head[1:]:
            k, _, v = o.partition(":") if ":" in o else o.partition("=")
            k, v = k.strip().lower(), v.strip()
            if k == "after":
                opts["after"] = [x.strip() for x in v.split(",") if x.strip()]
            elif k == "model" and v.lower() in MODELS:
                opts["model"] = v.lower()
            elif k == "manager":
                opts["manager"] = True
        agents.append((head[0], m.group(2).strip(), opts))
    return "\n".join(keep).strip(), agents


def parse_images(text):
    """`[[IMAGE path.png]]` anywhere in a reply -> (text without it, [paths])."""
    paths = [p.strip().strip('"') for p in IMAGE_LINE.findall(text or "")]
    return IMAGE_LINE.sub("", text or "").strip(), paths


OPEN_LINE = re.compile(r"\[\[OPEN\s+(.+?)\]\]")
OPEN_EXT = (".xlsx", ".xls", ".csv", ".html", ".htm", ".pdf", ".png", ".jpg", ".dxf", ".step", ".stp", ".txt", ".md")


def parse_opens(text):
    """`[[OPEN path]]` in a reply (an Excel BOM, a report) -> (text without it, [paths]): the tab shows an Open
    button for each. Only documents (OPEN_EXT) - never a program or a script."""
    paths = [p.strip().strip('"') for p in OPEN_LINE.findall(text or "")]
    return OPEN_LINE.sub("", text or "").strip(), [p for p in paths if p.lower().endswith(OPEN_EXT)]


def parse_pro(text):
    """[[PRO]] in a reply (Claude declined a Pro feature) -> (text without it, True)."""
    if "[[PRO]]" not in (text or ""):
        return text, False
    return text.replace("[[PRO]]", "").rstrip(), True


# A long chat costs on every call: each tool call re-reads the whole conversation (2026-12-09: 2.3M and 2.7M tokens
# in two fix turns of one chat). Past either line the tab offers - once - a new chat that starts from a summary.
NEW_CHAT_PER_CALL = 80_000      # tokens re-read per call in the last request
NEW_CHAT_TOTAL = 4_000_000      # tokens this chat used so far
# After a pause the server-side cache (about an hour) is gone: the next step writes the whole chat to the cache
# again (2026-12-10: a 5-step BOM fix after 94 minutes cost $1.04; the same ask in a fresh chat ~$0.05). So after
# IDLE_S the tab asks before sending, and the new chat starts from a summary made HERE, without a model call.
IDLE_S = 55 * 60                # a little under the cache's hour
IDLE_MIN_CONTEXT = 30_000       # a chat smaller than this is cheap to reload: no question


def idle_new_chat_due(last_end, last_context, now):
    """-> minutes idle when the next message should start a new chat (cache gone, chat big), else None. Pure."""
    if not last_end or (last_context or 0) < IDLE_MIN_CONTEXT:
        return None
    idle = now - last_end
    return int(idle // 60) if idle >= IDLE_S else None


def local_summary(entries, lang="en", job_doc=None, n_req=6):
    """A summary of the previous chat for the next one, from the tab's own chat log - no tokens: the user's
    last requests, the last answer, the document. Pure. entries: [{"who": "user"|"claude", "text": ...}]."""
    he = lang == "he"
    reqs = [e["text"] for e in entries if e.get("who") == "user" and (e.get("text") or "").strip()]
    answers = [e["text"] for e in entries if e.get("who") == "claude" and (e.get("text") or "").strip()]
    lines = []
    if job_doc:
        lines.append(("המסמך: " if he else "Document: ") + str(job_doc))
    if reqs:
        lines.append("הבקשות האחרונות:" if he else "Last requests:")
        lines += ["- " + " ".join(r.split())[:160] for r in reqs[-n_req:]]
    if answers:
        last = " ".join(answers[-1].split())
        lines.append(("התשובה האחרונה: " if he else "Last answer: ") + last[:600] + ("..." if len(last) > 600 else ""))
    lines.append("(סיכום אוטומטי מהיומן של הלשונית; פרטים חסרים: קרא את הקבצים בתיקיית השמירה)" if he else
                 "(automatic summary from the tab's log; for missing details read the files in the save folder)")
    return "\n".join(lines)


CARRY_PROMPT = {
    "he": "סכם את השיחה הזאת לשיחה חדשה, ב־10 שורות לכל היותר: מה מתכננים, הקבצים והנתיבים, ערכים ומשתנים "
          "שנקבעו, מה נבדק ומה עוד פתוח. ענה רק בסיכום, בלי כלים.",
    "en": "Summarise this chat for a new one in at most 10 lines: what is being designed, files and paths, values "
          "and variables fixed, what was checked and what is still open. Reply with the summary only, no tools."}


def new_chat_due(usage, turns, session_total, per_call=NEW_CHAT_PER_CALL, total=NEW_CHAT_TOTAL):
    """-> thousands of tokens re-read per call when a new chat would pay off, else None. Pure."""
    u = usage or {}
    read = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    per = read // max(1, int(turns or 1))
    if per >= per_call or (session_total or 0) >= total:
        return max(1, per // 1000)
    return None


# ---- one fresh, short chat per request (2026-12-11 audit: 508 steps, the context grew from ~13k to 101-163k within
# a chat and every step re-read it). Between requests only a short state carries over: Claude ends each reply with a
# <state> block (what is designed, files, values, decisions, what is open) that the tab keeps - not the transcript.
STATE_MAX = 2500            # chars of state kept
LAST_REPLY_MAX = 1500       # chars of the previous answer passed on (a plan the user now approves, a question)
_STATE = re.compile(r"<state>\s*(.*?)\s*</state>", re.S | re.I)


def parse_state(text):
    """-> (text without the <state> block, the state or None). Pure."""
    m = _STATE.search(text or "")
    if not m:
        return text, None
    return (text[:m.start()] + text[m.end():]).strip(), m.group(1).strip()[:STATE_MAX]


def carry_block(state, last_request, last_reply):
    """What the next fresh chat starts from, instead of the whole previous chat. Pure."""
    if not (state or last_request or last_reply):
        return ""
    parts = ["<chat_state>"]
    if state:
        parts.append(state.strip()[:STATE_MAX])
    if last_request:
        parts.append("Previous request: " + " ".join(str(last_request).split())[:400])
    if last_reply:
        r = str(last_reply).strip()
        parts.append("Your previous answer:\n" + (r if len(r) <= LAST_REPLY_MAX else r[:LAST_REPLY_MAX] + " ..."))
    parts.append("</chat_state>")
    return "\n".join(parts)
