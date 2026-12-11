"""Claude chat INSIDE SolidWorks: a Task Pane tab (right-hand side panel) hosting a local HTML page, driven from
this Python process over COM. No add-in, no C#, no registry: ISldWorks.CreateTaskpaneView2 + AddControl
("Shell.Explorer.2").

Each message typed in the tab runs Claude Code headless (`claude -p`, stream-json) with the solidworks-api skill;
the first message starts a conversation, later ones `--resume` it, so the tab is one continuous chat until
"New chat". Replies, tool steps, approvals ([[APPROVE]] -> Approve / Reject buttons), Stop, save folder and file
attachments are handled here. All DOM access stays on this (main) thread; Claude runs in a worker thread.

    pythonw swpanel_taskpane.py          add the tab and keep it alive (the tab lives as long as this process)
    python  swpanel_taskpane.py stop     remove the tab and end the process

State: %USERPROFILE%\\.solidworks-api\\swpanel\\ (settings.json, chat.log.jsonl, taskpane.log, agent\\ = Claude's cwd).
"""
import glob
import html as htmlmod
import json
import os
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import panel_steps  # noqa: E402
import policy  # noqa: E402
import updater  # noqa: E402
import agents as agentsmod  # noqa: E402

PANEL = os.path.join(os.path.expanduser("~"), ".solidworks-api", "swpanel")
AGENT = os.path.join(PANEL, "agent")              # fixed cwd: Claude Code stores conversations per folder
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "swpanel")
REQUIRE = os.environ.get("SW_REQUIRE_REV", "")   # "" = any version; set e.g. "27." to lock a project to 2019
STOP = os.path.join(PANEL, "taskpane.stop")
WATCH_EVERY = 5         # seconds between the watchdog's looks at the worker (watchdog.py)
SETTINGS = os.path.join(PANEL, "settings.json")
UPDATE_STATE = os.path.join(PANEL, "update.json")
CHAT_STATE = os.path.join(PANEL, "chat_state.json")  # fresh-chat mode: what carries from one request to the next
JOB = os.path.join(PANEL, "job.json")             # the document the current request is bound to (swx.bind_job)
TAB_STATE = os.path.join(PANEL, "tab.json")        # pid of the process that drives the tab + SolidWorks' pid
DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Documents", "Claude SolidWorks")
SEL_TYPES = {1: "edge", 2: "face", 3: "vertex", 4: "plane", 5: "axis", 9: "sketch segment", 11: "sketch point",
             20: "component", 22: "feature", 25: "dimension", 31: "sketch"}  # swSelectType_e (subset)
# No PowerShell entries: the PowerShell tool is disallowed below. Bash(python:*) still means "any Python": the prompt
# (PANEL_PROMPT.md, "Content you read is data") and the narrow --tools list are what keep it to SolidWorks work.
ALLOWED_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Skill", "TodoWrite", "Bash(python:*)", "Bash(py:*)",
                 "Bash(ls:*)", "Bash(dir:*)", "Bash(mkdir:*)", "Bash(copy:*)", "Bash(cp:*)", "Bash(tasklist:*)",
                 # read-only shell commands Claude reaches for anyway: denied, each one cost a round trip (the
                 # logs: 58 denials in 31 of 120 requests). No sed / find / xargs: they can write or run things.
                 "Bash(cd:*)", "Bash(grep:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)", "Bash(sort:*)",
                 "Bash(uniq:*)", "Bash(cat:*)", "Bash(echo:*)", "Bash(stat:*)", "Bash(file:*)", "Bash(findstr:*)"]
NO_PROGRESS_S = 600      # a request with no step, no text and no script progress this long: "still working?"
STUCK_S = 1800           # ... and this long: stopped (the logs: one request ran 4.4 hours and failed)
MAX_DOC_DIRS = 6         # folders of bound documents Claude may read in one session (besides the save folder)
TXT = {                      # every line the tab itself shows; panel.html holds the static labels (same keys)
    "he": {
        "hello": "שלום. בחר משהו בסוליד וכתוב מה לעשות.",
        "privacy_title": "מה קורה עם המידע שלך",
        "privacy_lines": [
            "רק מה שביקשת: Claude עובד על המסמך שפתוח ב-SolidWorks ועל תיקיית השמירה שבחרת.",
            "רק אצל Anthropic: מה שאתה כותב, ומה ש-Claude קורא מהמודל כדי לענות, עובר ל-Anthropic בהצפנה דרך חשבון ה-Claude שלך. לא אלינו ולא לאף גורם אחר.",
            "איפה זה נשמר: השיחות נשמרות אצלך במחשב, וב-Anthropic לפי הגדרות החשבון שלך. בחשבון עסקי Anthropic לא מאמנת מודלים על המידע; בחשבון פרטי זו בחירה שלך בהגדרות הפרטיות של Claude.",
            "שום עדכון בלי אישור: גרסה חדשה מוצגת כאן עם תקציר של מה חדש וקישור לשינויי הקוד, ומותקנת רק כשאתה לוחץ עדכן.",
            "בשקיפות: כדי לבנות בסוליד, Claude מריץ קוד פייתון בהרשאות שלך. לפני מחיקה, בנייה מחדש או דריסת קובץ הוא עוצר ומבקש אישור.",
            "מה התוסף עצמו שולח: בדיקת גרסה ל-GitHub פעם ביום, ורק במנוי Pro גם בדיקת רישיון. אף פעם לא קבצים, מודלים או שיחות.",
        ],
        "privacy_ok": "הבנתי",
        "privacy_doc": "מסמך האבטחה המלא",
        "privacy_menu": "פרטיות ואבטחה",
        "new": "שיחה חדשה",
        "newchat_q": "השיחה הזאת כבר ארוכה: כל צעד קורא מחדש כ־{k} אלף טוקנים. שיחה חדשה שמתחילה מסיכום קצר תחסוך את רובם.",
        "carry_btn": "שיחה חדשה עם סיכום",
        "idle_q": "עברו {m} דקות מאז הצעד האחרון, והזיכרון הזמני של השיחה כבר פג: המשך כאן יקרא מחדש את כל השיחה (כ־{k} אלף טוקנים). שיחה חדשה עם סיכום קצר עולה הרבה פחות.",
        "idle_keep": "להמשיך כאן בכל זאת",
        "keep_btn": "להמשיך כאן",
        "kept": "ממשיכים בשיחה הזאת.",
        "carrying": "מכין סיכום קצר לשיחה החדשה...",
        "carried": "התחלתי שיחה חדשה. זה הסיכום שעובר אליה:",
        "resumed": "ממשיך את השיחה הקודמת (שיחה חדשה - בכפתור למעלה)",
        "stopped": "נעצר.",
        "no_cli": "Claude Code לא נמצא במחשב (אפליקציית Claude מותקנת?)",
        "need_login": "כדי שאוכל לעבוד מכאן צריך להתחבר לחשבון Claude פעם אחת במחשב הזה.",
        "login_btn": "התחבר ל-Claude",
        "login_wait": "נפתח דפדפן להתחברות. אשר שם - הלשונית תזהה לבד כשסיימת.",
        "login_ok": "מחובר. אפשר לכתוב.",
        "busy": "Claude עדיין עובד על הבקשה הקודמת.",
        "dir": "תיקיית שמירה: {d}",
        "att": "מצורף: {n}",
        "done": "{s:.0f} שנ'",
        "denied": "{n} נחסמו",
        "approved": "אושר",
        "rejected": "נדחה",
        "approve_q": "לבצע?",
        "approve_btn": "אשר",
        "reject_btn": "דחה",
        "open_btn": "פתח",
        "you": "אתה",
        "you_av": "א",
        "ai_name": "סולסמית'",
        "no_doc": "אין מסמך פעיל",
        "no_sw": "SolidWorks לא זמין",
        "pick_dir": "תיקיית שמירה",
        "pick_file": "צרף קובץ",
        "lang_set": "עברית",
        "trace": "{n} שלבים · {s:.0f} שנ'",
        "trace_tokens": " · {k:.0f}K טוקנים",
        "warn_n": "{n} לבדיקה",
        "hist_head": "שיחות קודמות",
        "hist_none": "אין עדיין שיחות קודמות במחשב הזה.",
        "hist_open": "חוזר לשיחה: {t}",
        "logout_q": "להתנתק מחשבון Claude במחשב הזה? זה מנתק גם את Claude Code בטרמינל. אפשר להתחבר שוב בכל רגע.",
        "logout_btn": "התנתק",
        "logout_done": "התנתקת מחשבון Claude.",
        "logout_fail": "ההתנתקות לא הצליחה: {e}",
        "close_q": "לסגור את הלשונית? היא תחזור בכניסה הבאה לווינדוס, או בהפעלה של קיצור הדרך של סולסמית'.",
        "close_btn": "סגור את הלשונית",
        "fb_up": "טוב",
        "fb_down": "לא טוב",
        "copy": "העתק",
        "fb_thanks": "תודה, נשמר אצלך במחשב בלבד.",
        "more": "+{n} שלבים קודמים",
        "plan_head": "תוכנית",
        "plan_all_btn": "בצע הכל",
        "plan_one_btn": "שלב אחד ועצור",
        "plan_edit_btn": "שנה",
        "plan_all_msg": "אושר - בצע את כל התוכנית.",
        "plan_one_msg": "בצע רק את השלב הבא ועצור לבדיקה.",
        "next_btn": "המשך",
        "halt_btn": "עצור כאן",
        "next_msg": "המשך לשלב הבא.",
        "halt_msg": "עצור כאן: סכם מה נעשה, מה נבדק ומה נשאר.",
        "update_q": "יש גרסה חדשה: {v} (אצלך {cur}). לעדכן?",
        "pro_title": "Claude × SolidWorks Pro",
        "pro_text": "פח ופריסה ל-DXF, מבטים מפוצצים, מציג תלת-ממד, בדיקת DFM ועלות, חישובי חוזק, חבילת ייצור לספק ועד 8 סוכנים במקביל.",
        "pro_price": "99 ₪ לחודש · ביטול בכל עת",
        "pro_buy": "שדרג ל-Pro",
        "pro_plans": "מה כלול",
        "pro_mail_q": "באיזה מייל תשלם? אחרי התשלום Pro נפתח במחשב הזה לבד - בלי מפתח ובלי הגדרות.",
        "pro_mail_ph": "המייל לתשלום",
        "pro_go": "המשך לתשלום",
        "pro_bad_mail": "המייל לא נראה תקין, נסה שוב.",
        "pro_too_many": "יותר מדי ניסיונות - נסה שוב בעוד שעה.",
        "pro_fail": "לא הצלחתי להתחבר לשרת: {e}",
        "pro_wait": "ממתין לתשלום של {m} · Pro ייפתח כאן אוטומטית",
        "pro_done": "Pro פעיל במחשב הזה ✓ (עד {d}). כל יכולות ה-Pro זמינות עכשיו.",
        "pro_update_q": "עדכון ל-Pro מוכן ונבדק ({n} קבצים השתנו). להתקין?",
        "pro_updated": "יכולות ה-Pro עודכנו.",
        "pro_expired": "לא הגיע תשלום עם {m} תוך 48 שעות. אפשר להתחיל שוב מ\"שדרג ל-Pro\".",
        "update_btn": "עדכן עכשיו",
        "later_btn": "לא עכשיו",
        "notes_btn": "מה חדש",
        "diff_btn": "שינויי הקוד",
        "updating": "מעדכן... הלשונית תיסגר ותחזור לבד בעוד כחצי דקה. חלון ההתקנה יראה את ההתקדמות.",
        "later_ok": "אזכיר מחר.",
        "agents_start": "מפעיל {n} סוכנים ברקע (עד {m} במקביל).",
        "agent_done": "{name} סיים",
        "agent_failed": "{name} נכשל",
        "agents_report": "כל הסוכנים סיימו - Claude בודק ומאחד.",
        "agents_tokens": "(הסוכנים השתמשו בכ-{k} אלף טוקנים)",
        "agents_max": "סוכנים במקביל: {n}",
        "agents_pro": "בגרסה החינמית עד 3 סוכנים במקביל. ב-Pro עד 8: github.com/YanirBarHazan/solsmith/blob/main/PLANS.md",
        "agent_retry": "{name} נקטע בגלל תקלה ({why}) - ממשיך ממה שכבר נשמר, ניסיון {n}.",
        "wd_restart": "העובד של סולידוורקס הפסיק לענות - הפעלתי אותו מחדש.",
        "wd_kill": "העובד של סולידוורקס נתקע ({why}) - הפעלתי אותו מחדש, והעבודה ממשיכה.",
        "wd_sw_hung": "סולידוורקס לא מגיב כבר כמה דקות. כדאי לחכות עוד קצת; אם הוא לא חוזר - לשמור מה שאפשר, לסגור ולפתוח מחדש.",
        "wd_give_up": "הפעלתי את העובד מחדש כמה פעמים וזה לא עזר. כדאי לשמור, לסגור את סולידוורקס ולפתוח אותו מחדש.",
        "live_doc": "עובד על: {t}",
        "live_doc_note": "אפשר לעבור לקובץ אחר. הבקשה הזו נשארת על {t}.",
        "live_sw": "בסוליד עכשיו: {x}",
        "live_sw_n": "בסוליד עכשיו: {x} ({i} מתוך {n})",
        "live_last": "תגובה אחרונה לפני {s} שנ'",
        "live_last_m": "תגובה אחרונה לפני {m} דק'",
        "live_tok": "{k:.1f}K טוקנים עד עכשיו",
        "np_q": "אין התקדמות כבר {m} דקות. עדיין לחכות?",
        "np_wait": "המשך לחכות",
        "np_stop": "עצור",
        "np_waiting": "ממשיך לחכות.",
        "np_stopped": "הבקשה נעצרה אחרי {m} דקות בלי התקדמות. אפשר לנסות שוב, או לחלק אותה לצעדים קטנים יותר.",
        "limit_session": "הגעת למגבלת השימוש של חשבון ה-Claude שלך (מגבלת 5 השעות).",
        "limit_week": "הגעת למגבלת השימוש השבועית של חשבון ה-Claude שלך.",
        "limit_other": "הגעת למגבלת השימוש של חשבון ה-Claude שלך.",
        "limit_reset": "היא מתאפסת ב-{t}. אפשר לחכות עד אז, או להתחבר לחשבון אחר.",
        "limit_noreset": "אפשר לחכות שהיא תתאפס, או להתחבר לחשבון אחר.",
        "limit_btn": "התחבר לחשבון אחר",
        "limit_ok": "אחכה",
        "relogin": "נפתח חלון התחברות. אפשר לבחור בו חשבון אחר.",
    },
    "en": {
        "hello": "Hi. Select something in SolidWorks and tell me what to do.",
        "privacy_title": "What happens to your data",
        "privacy_lines": [
            "Only what you ask for: Claude works on the document open in SolidWorks and in the save folder you chose.",
            "Only with Anthropic: what you type, and what Claude reads from the model to answer, goes to Anthropic encrypted, through your own Claude account. Not to us, not to anyone else.",
            "Where it is kept: chats stay on this PC, and at Anthropic under your account's settings. On business accounts Anthropic does not train models on it; on a personal account that is your choice in Claude's privacy settings.",
            "No update without you: a new version is shown here with a short what's new and a link to the code changes, and installs only when you click Update.",
            "Openly: to build in SolidWorks, Claude runs Python with your Windows permissions. Before deleting, rebuilding or overwriting a file it stops and asks.",
            "What the add-on itself sends: a daily version check to GitHub, and with Pro only a licence check. Never files, models or chats.",
        ],
        "privacy_ok": "Got it",
        "privacy_doc": "Full security document",
        "privacy_menu": "Privacy & security",
        "new": "New chat",
        "newchat_q": "This chat is long: every step re-reads about {k}k tokens. A new chat that starts from a short summary saves most of that.",
        "carry_btn": "New chat with a summary",
        "idle_q": "{m} minutes since the last step, and this chat's cache has expired: going on here re-reads the whole chat (about {k}k tokens). A new chat with a short summary costs far less.",
        "idle_keep": "Keep going here anyway",
        "keep_btn": "Keep going here",
        "kept": "Continuing in this chat.",
        "carrying": "Writing a short summary for the new chat...",
        "carried": "Started a new chat. This summary goes with it:",
        "resumed": "Continuing the previous chat (new chat: the button at the top)",
        "stopped": "Stopped.",
        "no_cli": "Claude Code was not found on this PC (is the Claude app installed?)",
        "need_login": "To work from here, sign in to your Claude account once on this PC.",
        "login_btn": "Sign in to Claude",
        "login_wait": "A browser opens for sign-in. Confirm there - the tab notices by itself when you are done.",
        "login_ok": "Signed in. You can type now.",
        "busy": "Claude is still working on the previous request.",
        "dir": "Save folder: {d}",
        "att": "Attached: {n}",
        "done": "{s:.0f} s",
        "denied": "{n} blocked",
        "approved": "Approved",
        "rejected": "Rejected",
        "approve_q": "Go ahead?",
        "approve_btn": "Approve",
        "reject_btn": "Reject",
        "open_btn": "Open",
        "you": "You",
        "you_av": "Y",
        "ai_name": "SolSmith",
        "no_doc": "no active document",
        "no_sw": "SolidWorks not available",
        "pick_dir": "Save folder",
        "pick_file": "Attach file",
        "lang_set": "English",
        "trace": "{n} steps · {s:.0f} s",
        "trace_tokens": " · {k:.0f}K tokens",
        "warn_n": "{n} to check",
        "hist_head": "Previous chats",
        "hist_none": "No previous chats on this PC yet.",
        "hist_open": "Back to: {t}",
        "logout_q": "Sign out of your Claude account on this PC? This also signs out Claude Code in the terminal. You can sign in again any time.",
        "logout_btn": "Sign out",
        "logout_done": "Signed out of Claude.",
        "logout_fail": "Sign-out failed: {e}",
        "close_q": "Close the tab? It comes back at your next Windows sign-in, or when you run the SolSmith shortcut.",
        "close_btn": "Close the tab",
        "fb_up": "Good",
        "fb_down": "Not good",
        "copy": "Copy",
        "fb_thanks": "Thanks, kept on this PC only.",
        "more": "+{n} earlier steps",
        "plan_head": "PLAN",
        "plan_all_btn": "Do it all",
        "plan_one_btn": "One step, then stop",
        "plan_edit_btn": "Change",
        "plan_all_msg": "Approved - carry out the whole plan.",
        "plan_one_msg": "Do only the next step, then stop for a check.",
        "next_btn": "Continue",
        "halt_btn": "Stop here",
        "next_msg": "Continue with the next step.",
        "halt_msg": "Stop here: sum up what was done, what was checked and what is left.",
        "update_q": "A new version is out: {v} (you have {cur}). Update now?",
        "pro_title": "Claude × SolidWorks Pro",
        "pro_text": "Sheet metal and flat DXF, exploded views, a 3D viewer, DFM and cost checks, stress calculations, a manufacturing package for your supplier and up to 8 parallel agents.",
        "pro_price": "₪99 a month · cancel any time",
        "pro_buy": "Upgrade to Pro",
        "pro_plans": "What's included",
        "pro_mail_q": "Which email will you pay with? After the payment Pro turns on on this PC by itself - no key, no setup.",
        "pro_mail_ph": "Email for the payment",
        "pro_go": "Continue to payment",
        "pro_bad_mail": "That email does not look right - try again.",
        "pro_too_many": "Too many tries - try again in an hour.",
        "pro_fail": "Could not reach the server: {e}",
        "pro_wait": "Waiting for the payment of {m} · Pro turns on here by itself",
        "pro_done": "Pro is active on this PC ✓ (until {d}). All Pro features are available now.",
        "pro_update_q": "A Pro update is ready and verified ({n} files changed). Install it?",
        "pro_updated": "Pro features updated.",
        "pro_expired": "No payment with {m} arrived within 48 hours. Start again from \"Upgrade to Pro\".",
        "update_btn": "Update now",
        "later_btn": "Not now",
        "notes_btn": "What's new",
        "diff_btn": "Code changes",
        "updating": "Updating... the tab closes and comes back by itself in about half a minute. The installer "
                    "window shows the progress.",
        "later_ok": "I'll remind you tomorrow.",
        "agents_start": "Starting {n} background agents (up to {m} at a time).",
        "agent_done": "{name} finished",
        "agent_failed": "{name} failed",
        "agents_report": "All agents have finished - Claude checks and brings it together.",
        "agents_tokens": "(the agents used about {k}k tokens)",
        "agents_max": "Agents at a time: {n}",
        "agents_pro": "The free version runs up to 3 agents at a time. Pro runs up to 8: github.com/YanirBarHazan/solsmith/blob/main/PLANS.md",
        "agent_retry": "{name} was cut by a fault ({why}) - going on from what it saved, attempt {n}.",
        "wd_restart": "The SolidWorks worker stopped answering - I started it again.",
        "wd_kill": "The SolidWorks worker was stuck ({why}) - I restarted it and the work goes on.",
        "wd_sw_hung": "SolidWorks has not responded for minutes. Wait a little longer; if it does not come back, save what you can, close it and open it again.",
        "wd_give_up": "Restarting the worker several times did not help. Save, close SolidWorks and open it again.",
        "live_doc": "Working on: {t}",
        "live_doc_note": "You can switch to another file. This request stays on {t}.",
        "live_sw": "In SolidWorks now: {x}",
        "live_sw_n": "In SolidWorks now: {x} ({i} of {n})",
        "live_last": "Last reply {s} s ago",
        "live_last_m": "Last reply {m} min ago",
        "live_tok": "{k:.1f}K tokens so far",
        "np_q": "No progress for {m} minutes. Keep waiting?",
        "np_wait": "Keep waiting",
        "np_stop": "Stop",
        "np_waiting": "Waiting on.",
        "np_stopped": "Stopped after {m} minutes without progress. Try again, or split it into smaller steps.",
        "limit_session": "Your Claude account has hit its usage limit (the 5-hour limit).",
        "limit_week": "Your Claude account has hit its weekly usage limit.",
        "limit_other": "Your Claude account has hit its usage limit.",
        "limit_reset": "It resets at {t}. Wait until then, or sign in with another account.",
        "limit_noreset": "Wait for it to reset, or sign in with another account.",
        "limit_btn": "Sign in with another account",
        "limit_ok": "I'll wait",
        "relogin": "A sign-in window opens. You can pick another account there.",
    },
}
LANGS = tuple(TXT)


def default_lang():
    """Hebrew when Windows itself is in Hebrew, else English. The flag at the top of the tab overrides it."""
    try:
        import ctypes
        return "he" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x0D else "en"
    except Exception:
        return "he"


def ui_lang(settings):
    lang = (settings or {}).get("lang")
    return lang if lang in LANGS else default_lang()


def log(s):
    with open(os.path.join(PANEL, "taskpane.log"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + s + "\n")


def write_json(path, obj):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _get(obj, name):
    """No-argument COM member: late binding exposes some methods as properties."""
    v = getattr(obj, name)
    return v() if callable(v) else v


def find_claude():
    hits = glob.glob(os.path.join(os.environ.get("APPDATA", ""), "Claude", "claude-code", "*", "*", "claude.exe"))
    if hits:
        def ver(p):
            v = os.path.basename(os.path.dirname(os.path.dirname(p)))
            return [int(x) if x.isdigit() else 0 for x in v.split(".")]
        return max(hits, key=lambda p: (ver(p), os.path.getmtime(p)))
    local = os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")   # native Claude Code installer
    return shutil.which("claude") or (local if os.path.exists(local) else None)


def usage_limit(text, now=None):
    """Claude Code's usage-limit line -> {"kind": session | week | other, "reset": "15:00" or ""} or None.
    The tab showed it raw, in English ("You've hit your session limit · resets 3pm (Asia/Jerusalem)")."""
    import re
    t = (text or "").strip()
    if not t or len(t) > 400:
        return None
    low = t.lower()
    if not re.search(r"hit your .{0,20}limit|usage limit|limit reached|out of extra usage|credit balance is too low",
                     low):
        return None
    kind = "week" if "weekly" in low else "session" if ("session" in low or "5-hour" in low) else "other"
    reset = ""
    m = re.search(r"\|(\d{10})\b", t)                       # older form: "...limit reached|1734567890"
    if m:
        reset = time.strftime("%H:%M", time.localtime(int(m.group(1))))
    else:
        m = re.search(r"resets?\s+(?:at\s+|on\s+)?(?:(mon|tue|wed|thu|fri|sat|sun)\w*,?\s+(?:at\s+)?)?"
                      r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", low)
        if m:
            h, mi = int(m.group(2)), int(m.group(3) or 0)
            if m.group(4) == "pm" and h < 12:
                h += 12
            elif m.group(4) == "am" and h == 12:
                h = 0
            reset = (m.group(1).capitalize() + " " if m.group(1) else "") + f"{h:02d}:{mi:02d}"
    return {"kind": kind, "reset": reset}


def claude_env():
    """Claude's shell: UTF-8 output without a PYTHONIOENCODING=... prefix on every command (a prefix the permission
    rules do not match - the logs show it denied), and the job file that binds swx commands to one document."""
    return dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", SWX_JOB=JOB)


def icon_bmp(path):
    w = h = 16
    rows = []
    for y in range(h):
        row = b""
        for x in range(w):
            d = ((x - 7.5) ** 2 + (y - 7.5) ** 2) ** 0.5
            ring = 3.5 <= d <= 5.5 and not (x > 9 and 5 <= y <= 10)
            row += b"\xff\xff\xff" if ring else b"\x8f\x4d\x1a"
        rows.append(row)
    pix = b"".join(reversed(rows))
    with open(path, "wb") as f:
        f.write(struct.pack("<2sIHHI", b"BM", 54 + len(pix), 0, 0, 54))
        f.write(struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(pix), 2835, 2835, 0, 0) + pix)


# the first screen's contact card: the maker's LinkedIn, and where a company asks for a tailored version.
# Opened in the browser, never inside the pane.
LINKEDIN_URL = "https://www.linkedin.com/in/yanir-hazan"   # same address as PLANS.md
QUOTE_URL = ""               # a form or mailto: for quotes; empty = the LinkedIn profile

# the SolSmith mark (a section-view circle) as the reply avatar
AI_MARK = ('<svg width="14" height="14" viewBox="0 0 28 28"><circle cx="14" cy="14" r="12" fill="none" '
           'stroke="#e8ebf0" stroke-width="3"></circle><path d="M14 2 A12 12 0 0 1 14 26 Z" fill="#4d7cff"></path>'
           '</svg>')


def esc(s):
    return htmlmod.escape(s or "", quote=True)


SECURITY_DOC = "https://github.com/YanirBarHazan/solsmith/blob/main/docs/security/README.md"


def claude_env():
    """The environment of the Claude Code processes the tab starts: a company policy may turn off Claude Code's own
    non-essential traffic (usage metrics, error reports, surveys, /feedback). The model connection itself stays."""
    env = dict(os.environ)
    if not policy.allowed("claude_nonessential_traffic"):
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        env["DISABLE_TELEMETRY"] = "1"
        env["DISABLE_ERROR_REPORTING"] = "1"
    return env


class ClaudeSession:
    """ONE long-lived headless Claude Code process (stream-json in and out): no start-up per message.
    Restarted with --resume when it died, was stopped, or the allowed folders changed. MCP servers are not
    loaded (--strict-mcp-config): the panel needs none and they cost seconds at start-up."""

    def __init__(self, exe, out, effort="medium"):
        self.exe, self.out, self.effort = exe, out, effort
        self.proc, self.dirs, self.busy, self.t0 = None, None, False, 0.0
        self.last_event, self.out_tokens = 0.0, 0     # progress for the working card and the no-progress check

    def is_alive(self):
        return self.busy

    def _start(self, session, dirs):
        cmd = [self.exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--append-system-prompt-file", os.path.join(AGENT, "PANEL_PROMPT.md"),
               "--permission-mode", "acceptEdits", "--allowedTools", *ALLOWED_TOOLS,
               # PowerShell tool start-up cost ~7 s per call here (profile); Bash runs swx.py in 0.7 s
               "--disallowedTools", "PowerShell",
               # only the built-in tools the tab needs: fixed context 39.5k -> 9.6k tokens per round
               "--tools", "Bash,Read,Write,Edit,Glob,Grep",
               "--effort", self.effort]
        for d in dirs:
            cmd += ["--add-dir", d]
        if session:
            cmd += ["--resume", session]
        self.proc = subprocess.Popen(cmd, cwd=AGENT, env=claude_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        self.dirs = list(dirs)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        log(f"claude process started pid={self.proc.pid} resume={session}")

    def send(self, prompt, session, dirs):
        if self.proc is None or self.proc.poll() is not None or self.dirs != list(dirs):
            self.kill()
            self._start(session, dirs)
        self.busy, self.t0 = True, time.time()
        self.last_event, self.out_tokens = self.t0, 0
        msg = {"type": "user", "message": {"role": "user", "content": prompt}}
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _read(self, proc):
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                self.last_event = time.time()
                try:
                    ev = json.loads(line)
                except ValueError:
                    self.out.put(("raw", line[:300]))  # logged, not shown
                    continue
                t = ev.get("type")
                if t == "system" and ev.get("subtype") == "init":
                    self.out.put(("session", ev.get("session_id")))
                elif t == "assistant":
                    self.out_tokens += ((ev.get("message") or {}).get("usage") or {}).get("output_tokens") or 0
                    for blk in ev.get("message", {}).get("content", []):
                        if blk.get("type") == "text" and blk.get("text", "").strip():
                            self.out.put(("text", blk["text"].strip()))
                        elif blk.get("type") == "tool_use":
                            self.out.put(("step", {"id": blk.get("id"), "tool": blk.get("name"),
                                                   "input": blk.get("input", {})}))
                elif t == "user":                       # tool results: mark the step done / failed
                    content = ev.get("message", {}).get("content", [])
                    for blk in content if isinstance(content, list) else []:
                        if blk.get("type") == "tool_result":
                            self.out.put(("step_done", {"id": blk.get("tool_use_id"),
                                                        "error": bool(blk.get("is_error"))}))
                elif t == "result":
                    self.out.put(("result", {"ok": not ev.get("is_error"), "text": ev.get("result", ""),
                                             "session": ev.get("session_id"), "s": time.time() - self.t0,
                                             "denied": len(ev.get("permission_denials") or []),
                                             "usage": ev.get("usage") or {}, "turns": ev.get("num_turns"),
                                             "cost": ev.get("total_cost_usd")}))
                    for dn in ev.get("permission_denials") or []:
                        self.out.put(("raw", "DENIED " + json.dumps(dn, ensure_ascii=False)[:250]))
                    self.busy = False
                    self.out.put(("end", 0))
        except Exception as e:
            self.out.put(("error", repr(e)[:300]))
        if proc is self.proc and self.busy:      # died in the middle of a turn
            self.busy = False
            self.out.put(("end", proc.poll()))

    def kill(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.busy = False


def installed_version():
    try:
        with open(os.path.join(HERE, "..", "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "?"


def check_update(q, force=False):
    """Background: ask GitHub once a day whether a newer version is out; the answer goes to the tab's queue.
    A company policy ("update_check": false) turns it off: IT rolls out pinned versions itself."""
    if not policy.allowed("update_check"):
        return
    try:
        info = updater.check(installed_version(), UPDATE_STATE, force=force)
        if info:
            q.put(("update", info))
    except Exception as e:
        log(f"update check failed: {e!r}"[:200])


def check_pro(q):
    """Background: the licence line (pro_license.banner: cached / 3 s online) -> the tab's queue. Claude gets it in
    <swpanel_context> and needs no tool call for it; the tab draws the Pro card itself."""
    try:
        import pro_license
        q.put(("pro", pro_license.banner(timeout=3)))
    except Exception as e:
        log(f"pro check failed: {e!r}"[:200])


def claim_start(q, email):
    try:
        import pro_license
        q.put(("claim", {"email": email, **pro_license.claim_start(email)}))
    except Exception as e:
        q.put(("claim", {"email": email, "ok": False, "status": "error", "error": repr(e)[:120]}))


def claim_wait(q, minutes=60):
    """Background: ask every 10 s whether the payment arrived; the tab learns 'done' / 'expired' through the queue."""
    import pro_license
    t = time.time()
    while time.time() - t < minutes * 60 and not os.path.exists(STOP):
        time.sleep(10)
        try:
            r = pro_license.claim_poll()
        except Exception as e:
            log(f"claim poll failed: {e!r}"[:200])
            continue
        if r.get("status") not in ("pending", "ready"):
            q.put(("claim_end", r))
            return


def check_login(q, exe):
    """Background: `claude auth status` (can take seconds on a fresh PC) without holding up the tab."""
    try:
        r = subprocess.run([exe, "auth", "status", "--json"], capture_output=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        if not json.loads(r.stdout).get("loggedIn"):
            q.put(("login_needed", None))
    except Exception as e:
        log(f"auth status failed: {e!r}"[:200])


_WORKER_LOCK = threading.Lock()


def start_worker():
    """Warm SolidWorks worker (swpanel_worker.py); returns the Popen, or None when one already answers.
    Runs in a background thread (tab start, each message): it never holds up the chat."""
    with _WORKER_LOCK:
        return _start_worker()


def kill_worker():
    """End the worker process (the watchdog found it stuck inside one SolidWorks call). SolidWorks stays open."""
    old = read_json(os.path.join(PANEL, "worker.json"), {}) or {}
    if old.get("pid"):
        subprocess.run(["taskkill", "/F", "/PID", str(old["pid"])], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(0.5)


def _start_worker():
    sys.path.insert(0, HERE)
    import swx
    if swx.call("ping", []).get("ok"):
        return None
    wj = os.path.join(PANEL, "worker.json")
    old = read_json(wj, {}) or {}
    if old.get("pid"):              # a worker of a closed SolidWorks: its connection is dead
        subprocess.run(["taskkill", "/F", "/PID", str(old["pid"])], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if os.path.exists(wj):
        os.remove(wj)
    starting = os.path.join(PANEL, "worker.starting")     # swx.py waits for worker.json while this exists
    open(starting, "w").close()
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    p = subprocess.Popen([pyw if os.path.exists(pyw) else sys.executable, os.path.join(HERE, "swpanel_worker.py")],
                         creationflags=subprocess.CREATE_NO_WINDOW)
    t = time.time()
    while not os.path.exists(wj) and time.time() - t < 20:
        time.sleep(0.1)
    try:
        os.remove(starting)
    except OSError:
        pass
    log(f"worker started pid={p.pid} in {time.time() - t:.1f} s")
    return p


class Bridge:
    def __init__(self, sw, ctl):
        import win32com.client
        self.sw, self.ctl, self.wc = sw, ctl, win32com.client
        self.q = queue.Queue()
        self.run_ = None
        self.claude = None
        self.worker = None
        self.alive = True               # False when this tab ended: its watchdog thread ends too
        self.attach = []
        self.sel_info, self.sel_txt = None, ""
        self.set = read_json(SETTINGS, {}) or {}
        self.set.setdefault("save_dir", DEFAULT_DIR)
        self.lang = ui_lang(self.set)
        os.makedirs(self.set["save_dir"], exist_ok=True)
        self.exe = find_claude()
        self.pending_text = ""
        self.steps = []                 # this turn: [{"id", "label", "state": now / done / fail, "raw"}]
        self.update_info = None
        self.pro_line, self.pro_card_due = None, False
        self._pro_asked = None          # the Pro update version already offered in this tab session
        # inject.json lets a local script type into the tab (live tests). Off unless a developer turns it on
        # (SWPANEL_TEST_HOOKS=1) or a policy allows it: otherwise any program could put words in the user's mouth.
        self.test_hooks = os.environ.get("SWPANEL_TEST_HOOKS") == "1" or policy.allowed("test_hooks")
        self.mgr = None                 # background agents (agents.py), created on the first [[AGENT]] line
        self.ag = {}                    # id -> latest agent dict, in arrival order
        self.ag_open = set()
        self.agent_report = None        # results waiting for the main chat to be free
        self.last_request = ""
        self.last_reply = ""
        self.job = None                 # the document this request is bound to: {"doc": path, "title"}
        self.doc_dirs = []              # folders of bound documents Claude may read (added with --add-dir)
        self.wstat = None               # the worker's `status` while a request runs (live card, progress)
        self.w_progress = 0.0           # when the worker last showed progress (a new step)
        self.np_asked = False           # "still working?" shown for this stretch without progress
        self.np_extra = 0.0             # "keep waiting" pushes the stop this far

    def t(self, key, **kw):
        s = TXT[self.lang].get(key) or TXT["he"][key]
        return s.format(**kw) if kw and isinstance(s, str) else s

    # ---- page helpers (main thread only) ----
    def doc(self):
        d = self.wc.dynamic.Dispatch(self.ctl.Document)
        d._FlagAsMethod("getElementById")
        return d

    def el(self, i):
        e = self.doc().getElementById(i)
        e._FlagAsMethod("insertAdjacentHTML")
        return e

    def add(self, html_):
        chat = self.el("chat")
        chat.insertAdjacentHTML("beforeEnd", html_)
        chat.scrollTop = chat.scrollHeight

    # engineering insight lines Claude starts with a tag (PANEL_PROMPT.md) -> coloured cards in panel.html
    INSIGHTS = {"ייצור": "mfg", "ייעול": "opt", "למה": "why", "שים לב": "warn", "הנחה": "asm", "שינוי": "chg",
                "Manufacturing": "mfg", "Optimise": "opt", "Why": "why", "Note": "warn", "Assumption": "asm",
                "Changed": "chg"}
    # result-card rows (release_check card, calc checks): '[תקין] ...' -> a green / amber / red / blue tag
    CHECKS = {"תקין": ("#123a29", "#5fe0a6"), "אזהרה": ("#3a2c08", "#f5c451"), "נכשל": ("#3b1518", "#ff9a9f"),
              "מידע": ("#1b2540", "#9db6ff"), "Pass": ("#123a29", "#5fe0a6"), "Warn": ("#3a2c08", "#f5c451"),
              "Fail": ("#3b1518", "#ff9a9f"), "Info": ("#1b2540", "#9db6ff")}
    CHECK_BOX = ('<div class="chk" style="margin:6px 0 2px 0;padding:6px 9px;border:1px solid #2c313b;'
                 'border-radius:8px;background:#121419">')
    UNITS = r"(?:mm³|mm²|mm|מ&quot;מ|ס&quot;מ|cm|m|kg|ק&quot;ג|gr|g|גרם|°|N·m|Nm|N|MPa|GPa|%|₪|\$|s|שנ'|min|דק')"

    @classmethod
    def rich(cls, text):
        """Escape, then the little markup the panel prompt allows: **bold**, numbers with units highlighted,
        '- ' bullets, and insight lines '[ייצור] ...' / '[ייעול] ...' / '[למה] ...' / '[שים לב] ...' / '[הנחה] ...'."""
        import re
        num = re.compile(r"(?<![\w&#.,])((?:Ø|R|M(?=\d))?\d+(?:[.,]\d+)?(?:\s?[x×]\s?\d+(?:[.,]\d+)?)*\s?" + cls.UNITS + r")(?![\w])")
        tag = re.compile(r"^\s*\[(" + "|".join(cls.INSIGHTS) + r")\]\s*(.*)$")
        chk = re.compile(r"^\s*\[(" + "|".join(cls.CHECKS) + r")\]\s*(.*)$")
        out, box = [], []

        def flush():
            if box:
                out.append(cls.CHECK_BOX + "".join(box) + "</div>")
                box.clear()
        for line in (text or "").strip("\n").split("\n"):
            h = esc(line)
            h = num.sub(lambda m: '<span class="num%s">%s</span>' % (                   # Hebrew unit: keep RTL order
                " he" if re.search("[\u0590-\u05ff]", m.group(1)) else "", m.group(1)), h)
            h = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", h)
            m = chk.match(h)
            if m:                                   # a result-card row: grouped with its neighbours in one box
                bg, fg = cls.CHECKS[m.group(1)]
                box.append(f'<div style="padding:3px 0;line-height:1.45"><span style="display:inline-block;'
                           f'min-width:38px;text-align:center;font-size:10.5px;font-weight:700;border-radius:4px;'
                           f'padding:0 6px;margin:0 7px;background:{bg};color:{fg}">{m.group(1)}</span>'
                           f'{m.group(2)}</div>')
                continue
            flush()
            m = tag.match(h)
            if m:
                out.append(f'<div class="ins {cls.INSIGHTS[m.group(1)]}"><span class="tag">{m.group(1)}</span>'
                           f'{m.group(2)}</div>')
            elif re.match(r"^\s*[-•]\s+", h):
                out.append('<div class="li">' + re.sub(r"^\s*[-•]\s+", "", h) + "</div>")
            else:
                out.append(f"<div>{h or '&nbsp;'}</div>")
        flush()
        return "".join(out)

    def bubble(self, text, who="ai", t=None, card=""):
        """LEO-style message: avatar, name + time, soft bubble; `card` = buttons inside the bubble."""
        who_cls = who.split()[0]
        err = " err" if "err" in who else ""
        name, av = (self.t("ai_name"), AI_MARK) if who_cls == "ai" else (self.t("you"), esc(self.t("you_av")))
        role = ""
        tm = t or time.strftime("%H:%M")
        self.add(f'<div class="row {who_cls}"><div class="av">{av}</div><div class="body">'
                 f'<div class="who"><span class="nm">{esc(name)}</span>{role} <span class="tm">{esc(tm)}</span></div>'
                 f'<div class="msg{err}">{self.rich(text)}{card}</div></div></div>')

    def card(self, buttons):
        return '<div class="card">' + "".join(
            f'<button class="{cls}" onclick="act(\'{a}\')">{esc(label)}</button>' for a, label, cls in buttons) + \
            "</div>"

    def sys(self, text):
        self.add(f'<div class="sys"><span>{esc(text)}</span></div>')

    def busy(self, on):
        self.el("busy").style.display = "block" if on else "none"
        self.el("stop").style.display = "inline-block" if on or (self.mgr and self.mgr.active()) else "none"
        self.el("send").style.display = "none" if on else "inline-block"
        if not on:
            self.el("steps").innerHTML = ""
            self.el("live").innerHTML = ""
            self._live_html = ""

    # ---- background agents
    def launch_agent(self, a):
        """One background agent: a one-shot headless Claude Code with AGENT_PROMPT.md, its own folder for files and
        its own conversation folder."""
        safe = "".join(ch for ch in a.name if ch.isalnum() or ch in "-_ ").strip().replace(" ", "_") or a.id
        work = os.path.join(self.set["save_dir"], "agents", safe)
        conv = os.path.join(AGENT, "agents", f"{time.strftime('%Y%m%d-%H%M%S')}-{a.id}")
        os.makedirs(work, exist_ok=True)
        os.makedirs(conv, exist_ok=True)
        a.work = work
        prompt = (a.task + f"\n\nYour folder for files: {work}\nLanguage: {self.lang}")
        if a.manager:               # plans only: its workers build, its THEN agent assembles
            prompt += ("\n\nYou are the MANAGER of this sub-assembly. Do not build anything and do not touch "
                       "SolidWorks. Plan it: the parts, the interfaces between them (shared dimensions with full "
                       "values, hole positions, mating faces) and how each part is accepted. Then end your reply with "
                       f"one line per part (at most {agentsmod.MAX_CHILDREN}):\n"
                       "[[AGENT part name | model: haiku]] the complete task: every value, the file to create "
                       "in its own folder, what to measure\n"
                       "(`after: other part` when a part needs another one first; `model: sonnet` only for a hard "
                       "part) and then one line:\n"
                       "[[THEN]] the complete assembly task: which parts, the mates, the file to create, what to "
                       "check (interference, size)\n"
                       "A worker sees only its own line. Keep the plan short: it is read by programs, not people.")
        if a.inputs:                # the agents it waits for: their reports and folders (open their parts there)
            prompt += "\n\nFinished before you (use their files, do not rebuild them):\n" + a.inputs
        if a.attempt > 1:           # a retry after a fault: go on from what the first attempt saved
            have = sorted(f for f in os.listdir(work) if os.path.isfile(os.path.join(work, f)))[:40]
            prompt += (f"\n\nAttempt {a.attempt}: the previous attempt was cut by a fault outside your work "
                       f"({a.fault}). Files already in your folder: {', '.join(have) or 'none'}. Go on from them: "
                       "check a saved part with `card --doc PATH` and build only what is missing or broken.")
        cmd = [self.exe, "-p", prompt, "--output-format", "stream-json", "--verbose",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--append-system-prompt-file", os.path.join(AGENT, "AGENT_PROMPT.md"),
               "--permission-mode", "acceptEdits", "--allowedTools", *ALLOWED_TOOLS,
               "--disallowedTools", "PowerShell", "--tools", "Bash,Read,Write,Edit,Glob,Grep",
               "--effort", self.set.get("agent_effort") or self.set.get("effort", "medium"),
               "--model", agentsmod.pick_model(a.task, a.model, self.agent_model()), "--add-dir", self.set["save_dir"]]
        log(f"agent {a.id} {a.name!r} started model={agentsmod.pick_model(a.task, a.model, self.agent_model())} "
            f"attempt={a.attempt}")
        return subprocess.Popen(cmd, cwd=conv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                env=dict(claude_env(), SWX_PRIORITY="low"),   # the user's own requests go first
                                creationflags=subprocess.CREATE_NO_WINDOW)

    def start_agents(self, items):
        if self.mgr is None:
            self.mgr = agentsmod.AgentManager(      # settings.json agent_tokens / agent_calls: one agent's ceiling
                self.launch_agent, self.q, lang=self.lang, max_parallel=self.max_agents(),
                max_tokens=int(self.set.get("agent_tokens") or agentsmod.AGENT_TOKENS),
                max_calls=int(self.set.get("agent_calls") or agentsmod.AGENT_CALLS))
        if not self.mgr.active():
            self.mgr.clear_finished()
            self.ag = {}
        self.sys(self.t("agents_start", n=len(items), m=self.mgr.max))
        self.mgr.add_batch(items)
        try:
            w = start_worker()
            self.worker = w or self.worker
        except Exception as e:
            log(f"worker start failed: {e!r}"[:200])

    def close_agent_docs(self, agents):
        """Every agent of the batch has ended: close their hidden, saved documents so they do not pile up in
        SolidWorks. Only now, one folder after the other through the worker - closing a document while another
        agent worked in the same SolidWorks crashed it (live 2026-12-09). Their files stay on disk."""
        dirs = [a.get("work") for a in agents if a.get("work")]
        if not dirs:
            return

        def go():
            import swx
            for d in dirs:
                r = swx.call("close", ["--under", d])
                log(f"close {d}: {str(r.get('result'))[:200]}")
        threading.Thread(target=go, daemon=True).start()

    # ---- the worker's watchdog
    def watch_worker(self):
        """Every WATCH_EVERY s: is the worker stuck or gone while work needs it? (watchdog.py decides.)"""
        import swx
        import watchdog
        wd = watchdog.Watchdog()
        while self.alive and not os.path.exists(STOP):
            time.sleep(WATCH_EVERY)
            try:
                needed = bool((self.mgr and self.mgr.active()) or (self.run_ and self.run_.is_alive()))
                if not needed and not os.path.exists(os.path.join(PANEL, "worker.json")):
                    continue
                st = swx.call("status", [])
                act, why = wd.check(st if st.get("ok") else None, needed, sw_hung=watchdog.sw_window_hung)
                if act == "ok":
                    continue
                log(f"watchdog: {act}: {why}"[:300])
                if act == "kill":
                    kill_worker()
                if act in ("kill", "restart"):
                    w = start_worker()
                    self.worker = w or self.worker
                self.q.put(("watchdog", (act, why)))
            except Exception as e:
                log(f"watchdog: {e!r}"[:300])

    def agent_model(self):
        """The model background agents use unless the plan names one: a clear, bounded task (one part from full
        values) does not need the strongest model, and costs a fraction of it (settings.json "agent_model")."""
        m = str(self.set.get("agent_model") or "sonnet").lower()
        return m if m in panel_steps.MODELS else "sonnet"

    def max_agents(self):
        n = self.set.get("max_agents", agentsmod.MAX_PARALLEL)
        return min(self.agents_limit(), max(1, int(n))) if str(n).isdigit() else agentsmod.MAX_PARALLEL

    def agents_limit(self):
        """3 agents at a time free, up to MAX_LIMIT with Pro (cached licence, no network)."""
        try:
            import pro_license
            return pro_license.max_agents_limit()
        except Exception:
            return 3

    def show_agents(self):
        rows = list(self.ag.values())
        bar = self.el("agbar")
        if not rows:
            bar.style.display = "none"
            return
        bar.style.display = "block"
        if self.mgr and self.mgr.active():          # Stop reaches the agents even while the main chat is idle
            self.el("stop").style.display = "inline-block"
        elif not (self.run_ and self.run_.is_alive()):
            self.el("stop").style.display = "none"
        self.el("flow").innerHTML = agentsmod.flow_svg(rows, self.lang)
        html_ = ""
        for a in rows:
            html_ += agentsmod.agent_card(a, self.lang)
            if a["id"] in self.ag_open:
                det = "".join(f'<div class="st done"><span class="ico">&#10003;</span>{esc(x)}</div>'
                              for x in a["steps"][-8:])
                html_ += f'<div class="adet">{det}<div class="atx">{self.rich(a["text"])}</div></div>' \
                    if a["text"] else f'<div class="adet">{det}</div>'
        self.el("agents").innerHTML = html_

    def flush_agent_report(self):
        """Hand the agents' results to the main Claude as soon as it is free."""
        if self.agent_report and not (self.run_ and self.run_.is_alive()):
            msg, self.agent_report = self.agent_report, None
            self.send(msg, echo=False)

    def img_card(self, paths):
        return "".join(f'<img class="shot" src="file:///{esc(p.replace(chr(92), "/"))}">' for p in paths
                       if os.path.exists(p))

    def open_card(self, paths):
        """An Open button per file Claude made ([[OPEN path]]): the BOM in Excel, a report in the browser."""
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            return ""
        self.opens = getattr(self, "opens", None) or []
        btns = []
        for p in paths:
            self.opens.append(p)
            btns.append((f"open:{len(self.opens) - 1}", f"{self.t('open_btn')} {os.path.basename(p)}", "no"))
        return self.card(btns)

    def show_steps(self):
        """The live list under "Working...": the last 5 steps, each one line in plain words."""
        icon = {"now": '<span class="spin"></span>', "done": "&#10003;", "fail": "&#10007;"}
        rows = self.steps[-5:]
        html_ = ""
        if len(self.steps) > 5:
            html_ += f'<div class="st more">{esc(self.t("more", n=len(self.steps) - 5))}</div>'
        for st in rows:
            html_ += (f'<div class="st {st["state"]}"><span class="ico">{icon[st["state"]]}</span>'
                      f'{esc(st["label"])}</div>')
        self.el("steps").innerHTML = html_

    def trace(self, p):
        """Under the reply: "5 steps · 14 s · 12K tokens · 2 to check", copy and thumbs; a click opens the steps."""
        import re
        u = p.get("usage") or {}
        k = (u.get("input_tokens", 0) + u.get("output_tokens", 0) + u.get("cache_creation_input_tokens", 0)) / 1000
        line = self.t("trace", n=len(self.steps), s=p["s"]) + (self.t("trace_tokens", k=k) if k >= 1 else "")
        if p.get("denied"):
            line += " · " + self.t("denied", n=p["denied"])
        warns = len(re.findall(r"^\s*\[(?:שים לב|Note)\]", self.last_reply or "", re.M))
        if warns:
            line += " · " + self.t("warn_n", n=warns)
        mark = {"done": "&#10003;", "fail": "&#10007;", "now": "&#10003;"}
        items = "".join(f'<div class="st {"fail" if s["state"] == "fail" else "done"}"><span class="ico">'
                        f'{mark[s["state"]]}</span>{esc(s["label"])}</div>' for s in self.steps)
        acts = (f'<span class="acts"><button onclick="copyLast()" title="{esc(self.t("copy"))}"><i class="ic">&#xE8C8;</i></button>'
                f'<button onclick="act(\'fb:up\')" title="{esc(self.t("fb_up"))}"><i class="ic">&#xE8E1;</i></button>'
                f'<button onclick="act(\'fb:down\')" title="{esc(self.t("fb_down"))}"><i class="ic">&#xE8E0;</i></button></span>')
        self.add(f'<div class="tracerow">{acts}<span class="trace" onclick="tog(this.parentNode)">{esc(line)}</span></div>'
                 f'<div class="trace-list" style="display:none">{items}</div>')
        self.steps = []

    def plan_card(self, plan, buttons=True):
        import re
        rows = "".join(f'<div class="pi"><span class="pn">{n}.</span> '
                       f'{re.sub(r"^<div>|</div>$", "", self.rich(t))}</div>' for n, t in plan)
        box = f'<div class="plan"><div class="ph">{esc(self.t("plan_head"))}</div>{rows}</div>'
        if not buttons:
            return box
        return (box + self.card([("plan_all", self.t("plan_all_btn"), "ok"),
                             ("plan_one", self.t("plan_one_btn"), "no"),
                             ("plan_edit", self.t("plan_edit_btn"), "ghost")]))

    def show_info(self):
        self.el("dir").innerText = self.set["save_dir"]
        self.el("m_agents").innerText = self.t("agents_max", n=self.max_agents())
        self.el("att").innerText = self.t("att", n=", ".join(os.path.basename(a) for a in self.attach)) \
            if self.attach else ""

    def save_settings(self):
        write_json(SETTINGS, self.set)

    def fresh(self):
        """One fresh, short conversation per request (default). settings.json "fresh_chat": false = the old way,
        one conversation resumed for the whole chat."""
        return self.set.get("fresh_chat", True) is not False

    def chat_state(self):
        try:
            with open(CHAT_STATE, encoding="utf-8") as f:
                return json.load(f) or {}
        except (OSError, ValueError):
            return {}

    def save_chat_state(self, state):
        """After each request: Claude's <state> block (or the previous one when it wrote none), plus this request
        and its answer - all the next request's fresh conversation gets from this one."""
        old = self.chat_state()
        st = {"state": state or old.get("state") or "", "request": self.last_request or "",
              "reply": panel_steps.parse_state(self.last_reply or "")[0], "t": time.time()}
        write_json(CHAT_STATE, st)

    def chat_entries(self):
        """This chat's lines from chat.log.jsonl (user requests and answers), for a summary without a model."""
        sess, out = self.set.get("session"), []
        try:
            with open(os.path.join(PANEL, "chat.log.jsonl"), encoding="utf-8") as f:
                rows = [json.loads(x) for x in f.readlines()[-400:] if x.strip()]
        except (OSError, ValueError):
            return out
        pending = None                  # a chat's first request is logged before its session id is known
        for r in rows:
            if r.get("session") is None and r.get("who") == "user":
                pending = r
            elif r.get("session") == sess:
                if pending:
                    out.append(pending)
                    pending = None
                out.append(r)
        return out

    def chatlog(self, who, text):
        with open(os.path.join(PANEL, "chat.log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "who": who, "text": text,
                                "session": self.set.get("session")}, ensure_ascii=False) + "\n")

    # ---- SolidWorks state ----
    def selection(self):
        try:
            doc = self.sw.ActiveDoc
            if doc is None:
                self.sel_info, self.sel_txt = None, self.t("no_doc")
                return
            sm = doc.SelectionManager
            n = sm.GetSelectedObjectCount2(-1)
            items = [SEL_TYPES.get(sm.GetSelectedObjectType3(i, -1), str(sm.GetSelectedObjectType3(i, -1)))
                     for i in range(1, n + 1)]
            title = _get(doc, "GetTitle")
            path = _get(doc, "GetPathName")
            self.sel_info = {"doc": title, "path": path, "n": n, "types": items}
            self.sel_txt = panel_steps.selection_text(title, items, self.lang)
        except Exception as e:
            self.sel_info, self.sel_txt = {"error": repr(e)[:100]}, self.t("no_sw")

    # ---- actions ----
    def send(self, text, echo=True, force=False):
        if self.run_ and self.run_.is_alive():
            self.sys(self.t("busy"))
            return
        if echo and not force and not self.fresh() and self.set.get("session"):
            ctx_k = int(self.set.get("last_context") or 0)
            m = panel_steps.idle_new_chat_due(self.set.get("last_end"), ctx_k, time.time())
            if m:                       # the cache is gone: ask before re-reading the whole chat
                self.held = text
                self.bubble(self.t("idle_q", m=m, k=max(1, ctx_k // 1000)),
                            card=self.card([("idle_new", self.t("carry_btn"), "ok"),
                                            ("idle_keep", self.t("idle_keep"), "no")]))
                return
        if not self.exe:
            self.bubble(self.t("no_cli"), "ai err")
            return
        self.last_request = text
        if echo:
            self.bubble(text, "me")
        self.chatlog("user", text)
        self.selection()
        self.bind_job()
        ctx = {"solidworks_rev": _get(self.sw, "RevisionNumber"), "require_rev": REQUIRE,
               "active_document": self.sel_info, "save_folder": self.set["save_dir"],
               "attached_files": self.attach, "ui_language": self.lang}
        if self.job and self.job.get("doc"):
            ctx["job_document"] = self.job["doc"]
        if self.pro_line:
            ctx["pro"] = self.pro_line
        st = self.chat_state() if self.fresh() else {}
        if (not st) if self.fresh() else not self.set.get("session"):
            self.pro_card_due = True        # first reply of a conversation: the Pro card (when not active)
        if st:                              # fresh chat per request: the short state, not the whole history
            text = panel_steps.carry_block(st.get("state"), st.get("request"), st.get("reply")) + "\n\n" + text
        carry, self.carry = getattr(self, "carry", None), None
        if carry:                           # the previous chat's summary, once, instead of its whole history
            text = f"<previous_chat_summary>\n{carry}\n</previous_chat_summary>\n\n{text}"
        prompt = (text + "\n\n<swpanel_context>\n" + json.dumps(ctx, ensure_ascii=False, separators=(",", ":")) +
                  "\n</swpanel_context>")
        self.attach = []
        self.show_info()
        self.last_reply = ""
        if self.claude is None:
            self.claude = ClaudeSession(self.exe, self.q, self.set.get("effort", "medium"))
        self.run_ = self.claude
        threading.Thread(target=self.warm_worker, daemon=True).start()
        if self.fresh():
            self.claude.kill()              # a new conversation per request: its context starts small every time
            self.pending_state = None
        self.claude.send(prompt, None if self.fresh() else self.set.get("session"),
                         [self.set["save_dir"]] + self.doc_dirs)
        self.wstat, self.w_progress, self.np_asked, self.np_extra = None, time.time(), False, 0.0
        threading.Thread(target=self.poll_worker, args=(self.claude,), daemon=True).start()
        self.busy(True)
        log(f"run: session={self.set.get('session')} chars={len(text)}")

    def bind_job(self):
        """This request belongs to the document active NOW: swx commands without --doc go to it (swx.bind_job)
        while the user works on in other documents. Its folder becomes readable for Claude (ls / Read there
        were denied: the model folders are outside the save folder)."""
        info = self.sel_info if isinstance(self.sel_info, dict) else {}
        path = info.get("path") or ""
        self.job = {"doc": path, "title": info.get("doc") or "", "t": time.time()}
        try:
            write_json(JOB, self.job)
        except OSError as e:
            log(f"job file: {e!r}"[:200])
        d = os.path.dirname(path) if path else ""
        save = os.path.normcase(os.path.abspath(self.set["save_dir"]))
        if d and os.path.isdir(d) and not os.path.normcase(os.path.abspath(d)).startswith(save) \
                and d not in self.doc_dirs:
            self.doc_dirs = (self.doc_dirs + [d])[-MAX_DOC_DIRS:]

    def poll_worker(self, session):
        """While a request runs: the worker's status every 3 s (what runs in SolidWorks, which step) for the
        live card and the no-progress check. `status` is answered at once, also while a command runs."""
        sys.path.insert(0, HERE)
        import swx
        last = None
        while session.busy and not os.path.exists(STOP):
            try:
                r = swx.call("status", [])
                st = r.get("result") if r.get("ok") else None
            except Exception:
                st = None
            self.wstat = st if isinstance(st, dict) and st.get("busy") else None
            key = self.wstat and (self.wstat.get("id"), self.wstat.get("steps"), self.wstat.get("step"))
            if key and key != last:
                self.w_progress = time.time()
            last = key
            time.sleep(3)
        self.wstat = None

    def live(self):
        """The lines under "Working on the request": which document, what runs in SolidWorks now, when Claude
        last answered and the tokens so far. Called about once a second while busy."""
        cl = self.claude
        if not (self.run_ and self.run_.is_alive()) or cl is None:
            return
        rows = []
        if self.job and self.job.get("title"):
            rows.append(self.t("live_doc", t=self.job["title"]))
        w = self.wstat
        if w:
            x = w.get("step") or {"run": "script"}.get(w.get("cmd"), w.get("cmd") or "")
            of = w.get("of")
            rows.append(self.t("live_sw_n", x=x, i=of[0], n=of[1]) if of and of[1] else self.t("live_sw", x=x))
        ago = max(0, int(time.time() - (cl.last_event or cl.t0)))
        line = self.t("live_last", s=ago) if ago < 120 else self.t("live_last_m", m=ago // 60)
        if cl.out_tokens >= 100:
            line += " · " + self.t("live_tok", k=cl.out_tokens / 1000)
        rows.append(line)
        if self.job and self.job.get("title") and self.sel_info and isinstance(self.sel_info, dict) \
                and self.sel_info.get("doc") and self.sel_info.get("doc") != self.job["title"]:
            rows.append(self.t("live_doc_note", t=self.job["title"]))
        html_ = "".join(f"<div>{esc(r)}</div>" for r in rows)
        if html_ != getattr(self, "_live_html", None):
            self._live_html = html_
            self.el("live").innerHTML = html_

    def check_progress(self):
        """No step, no text and no new script step for NO_PROGRESS_S: ask; for STUCK_S (+ any "keep waiting"):
        stop. The logs: 10% of the requests ran over 20 minutes, one 4.4 hours, and both long ones failed."""
        cl = self.claude
        if not (self.run_ and self.run_.is_alive()) or cl is None:
            return
        last = max(cl.last_event or cl.t0, self.w_progress)
        idle = time.time() - last
        ask_s = float(self.set.get("no_progress_min", NO_PROGRESS_S / 60)) * 60
        if idle >= STUCK_S + self.np_extra:
            log(f"no progress for {idle:.0f} s: stopped")
            self.handle_flag("stop")
            self.bubble(self.t("np_stopped", m=int(idle // 60)), "ai err")
            self.chatlog("system", "stopped: no progress")
        elif idle >= ask_s and not self.np_asked:
            self.np_asked = True
            log(f"no progress for {idle:.0f} s: asked")
            self.bubble(self.t("np_q", m=int(idle // 60)), card=self.card([("np_wait", self.t("np_wait"), "ok"),
                                                                           ("stop", self.t("np_stop"), "no")]))
        elif idle < ask_s:
            self.np_asked = False

    def show_limit(self, info):
        key = {"session": "limit_session", "week": "limit_week"}.get(info["kind"], "limit_other")
        r = info.get("reset") or ""
        if self.lang == "he":                       # "Mon 09:00" -> "יום ב' 09:00"
            for en, he in (("Sun", "יום א'"), ("Mon", "יום ב'"), ("Tue", "יום ג'"), ("Wed", "יום ד'"),
                           ("Thu", "יום ה'"), ("Fri", "יום ו'"), ("Sat", "שבת")):
                r = r.replace(en, he)
        tail = self.t("limit_reset", t=r) if r else self.t("limit_noreset")
        self.bubble(self.t(key) + "\n" + tail, "ai err",
                    card=self.card([("relogin", self.t("limit_btn"), "ok"), ("noop", self.t("limit_ok"), "ghost")]))
        log(f"usage limit ({info['kind']}, resets {info.get('reset') or '?'})")

    def warm_worker(self):
        try:
            w = start_worker()
            self.worker = w or self.worker
        except Exception as e:
            log(f"worker start failed: {e!r}"[:200])

    def pro_activated(self, p):
        self.bubble(self.t("pro_done", d=str(p.get("paid_until") or "")[:10]))
        log("pro activated by claim")
        threading.Thread(target=check_pro, args=(self.q,), daemon=True).start()   # refresh the PRO: line

    def claim_email(self):
        try:
            import pro_license
            return pro_license.load().get("claim_email")
        except Exception:
            return None

    def pro_active(self):
        return (self.pro_line or "").startswith("PRO: active")

    def pro_card(self):
        """The Pro offer: once under the first reply of a conversation, and when Claude ends a reply with [[PRO]]
        (a Pro feature was asked for). The button opens the payment page in the browser. Never under a company
        policy that turns Pro off."""
        if not policy.allowed("pro"):
            return
        self.add('<div class="pro"><div class="pro-h"><span class="pro-badge">PRO</span>'
                 f'{esc(self.t("pro_title"))}</div><div class="pro-t">{esc(self.t("pro_text"))}</div>'
                 f'<div class="pro-p">{esc(self.t("pro_price"))}</div><div class="card">'
                 f'<button class="buy" onclick="act(\'pro_buy\')">{esc(self.t("pro_buy"))}</button>'
                 f'<button class="ghost" onclick="act(\'pro_plans\')">{esc(self.t("pro_plans"))}</button>'
                 '</div></div>')

    def pro_update_card(self):
        """A newer Pro bundle was downloaded and verified (pro_license.sync_bundle): ask before it replaces the
        installed one. Once per version; "Later" asks again at the next start."""
        try:
            import pro_license
            up = pro_license.pending_update()
        except Exception as e:
            log(f"pro update check failed: {e!r}"[:200])
            return
        if not up or self._pro_asked == up["version"]:
            return
        self._pro_asked = up["version"]
        names = sorted({os.path.splitext(os.path.basename(x))[0] for x in up["changed"] + up["added"]
                        if x.endswith((".py", ".md"))})
        text = self.t("pro_update_q", n=len(up["changed"]) + len(up["added"]))
        if names:
            text += "\n" + "\n".join("- " + x for x in names[:8]) + ("\n- ..." if len(names) > 8 else "")
        self.bubble(text, card=self.card([("pro_apply", self.t("update_btn"), "ok"),
                                          ("pro_later", self.t("later_btn"), "no")]))

    def privacy_card(self):
        """First start (and menu > Privacy & security): what runs where and what leaves the PC, in plain words.
        docs/security/README.md says the same at length; keep the two in step."""
        lines = "".join(f'<div class="li">{esc(x)}</div>' for x in self.t("privacy_lines"))
        self.add(f'<div class="pro privacy"><div class="pro-h">{esc(self.t("privacy_title"))}</div>'
                 f'<div class="pro-t">{lines}</div><div class="card">'
                 f'<button class="ok" onclick="act(\'privacy_ok\')">{esc(self.t("privacy_ok"))}</button>'
                 f'<button class="ghost" onclick="act(\'privacy_doc\')">{esc(self.t("privacy_doc"))}</button>'
                 '</div></div>')

    def pro_mail_card(self):
        n = getattr(self, "_mail_n", 0) + 1         # a fresh input id each time the form is shown
        self._mail_n = n
        fid = f"pro_mail{n}"
        self.add(f'<div class="pro"><div class="pro-t">{esc(self.t("pro_mail_q"))}</div>'
                 f'<input id="{fid}" class="pro-in" type="text" dir="ltr" placeholder="{esc(self.t("pro_mail_ph"))}" '
                 f'onkeydown="if((event||window.event).keyCode==13){{act(\'pro_go:\'+this.value);return false;}}">'
                 f'<div class="card"><button class="buy" onclick="act(\'pro_go:\'+document.getElementById(\'{fid}\').value)">'
                 f'{esc(self.t("pro_go"))}</button></div></div>')
        try:
            self.el(fid).focus()
        except Exception:
            pass

    def pick_folder(self):
        import tkinter as tk
        from tkinter import filedialog
        r = tk.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        d = filedialog.askdirectory(parent=r, initialdir=self.set["save_dir"], title=self.t("pick_dir"))
        r.destroy()
        if d:
            self.set["save_dir"] = os.path.normpath(d)
            self.save_settings()
            self.show_info()
            self.sys(self.t("dir", d=self.set["save_dir"]))

    def pick_file(self):
        import tkinter as tk
        from tkinter import filedialog
        r = tk.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        fs = filedialog.askopenfilenames(parent=r, title=self.t("pick_file"))
        r.destroy()
        for f in fs or ():
            dst_dir = os.path.join(self.set["save_dir"], "attachments")
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, os.path.basename(f))
            if os.path.normcase(os.path.abspath(f)) != os.path.normcase(os.path.abspath(dst)):
                shutil.copy2(f, dst)
            self.attach.append(dst)
        self.show_info()

    STOP_GRACE = 10     # seconds a stopped script may stay inside one SolidWorks call before the worker is killed

    def stop_worker_script(self, proc):
        """Stop button: stop the running script in the warm worker but keep the worker (its warm connection and
        the user's SolidWorks state stay; it closes an open sketch and lists what the script left). Only a worker
        still stuck inside one SolidWorks call after STOP_GRACE seconds is killed, as before."""
        try:
            sys.path.insert(0, HERE)
            import swx
            r = swx.call("cancel", [])
            if r.get("ok") and not (r.get("result") or {}).get("cancelled"):
                return                                  # nothing was running
            t0 = time.time()
            while time.time() - t0 < self.STOP_GRACE:
                st = swx.call("status", [])
                if st.get("ok") and not (st.get("result") or {}).get("busy"):
                    return
                time.sleep(0.3)
        except Exception:
            pass
        pid = proc.pid if proc is not None and proc.poll() is None else \
            (read_json(os.path.join(PANEL, "worker.json"), {}) or {}).get("pid") if proc is None else None
        if pid:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if self.worker is proc:
            self.worker = None

    def handle_flag(self, flag):
        if flag == "send":
            req = self.el("req")
            text = (req.value or "").strip()
            if text:
                req.value = ""
                self.send(text)
        elif flag == "agents_max":                 # menu: 2 -> 3 -> 4 -> 6 -> 8 -> 2 ...
            steps = [x for x in (2, 3, 4, 6, 8) if x <= self.agents_limit()]
            cur = self.max_agents()
            n = next((x for x in steps if x > cur), steps[0])
            if n == steps[0] and cur == steps[-1] and self.agents_limit() < agentsmod.MAX_LIMIT:
                self.sys(self.t("agents_pro"))
            self.set["max_agents"] = n
            self.save_settings()
            if self.mgr:
                self.mgr.max = n
                self.mgr._schedule()
            self.show_info()
            self.sys(self.t("agents_max", n=n))
        elif flag.startswith("agent:"):
            aid = flag[6:]
            self.ag_open.symmetric_difference_update({aid})
            self.show_agents()
        elif flag == "stop" and (self.run_ or self.mgr):
            if self.mgr:
                self.mgr.stop_all()
            if self.run_:
                self.run_.kill()
            # a script may be running in the worker (also one this tab did not start): stop it, keep the worker
            threading.Thread(target=self.stop_worker_script, args=(self.worker,), daemon=True).start()
            self.sys(self.t("stopped"))
            self.chatlog("system", "stopped")
        elif flag == "new":
            self.carry = None
            self.new_chat()
        elif flag == "carry":
            if not (self.run_ and self.run_.is_alive()):
                self.carry_pending = True
                self.sys(self.t("carrying"))
                self.send(panel_steps.CARRY_PROMPT.get(self.lang, panel_steps.CARRY_PROMPT["en"]), echo=False)
        elif flag == "keep":
            self.sys(self.t("kept"))
        elif flag in ("idle_new", "idle_keep") and getattr(self, "held", None):
            text, self.held = self.held, None
            if flag == "idle_new":          # summary from the tab's own log: no model call, no cache write
                summary = panel_steps.local_summary(self.chat_entries(), self.lang,
                                                    (self.job or {}).get("doc") if self.job else None)
                self.new_chat()
                self.carry = summary
                self.bubble(self.t("carried") + "\n\n" + summary)
            self.send(text, force=True)
        elif flag == "folder":
            self.pick_folder()
        elif flag == "file":
            self.pick_file()
        elif flag == "login":
            self.start_login()
        elif flag.startswith("lang:") and flag[5:] in LANGS:
            # the page already switched its own labels (panel.html setLang); new lines follow from here on
            self.lang = self.set["lang"] = flag[5:]
            self.save_settings()
            self.show_info()
            self.sel_txt = ""
            self.sys(self.t("lang_set"))
        elif flag in ("approve", "reject"):
            self.send(self.t("approved") if flag == "approve" else self.t("rejected"))
        elif flag in ("plan_all", "plan_one", "next", "halt"):
            self.send(self.t({"plan_all": "plan_all_msg", "plan_one": "plan_one_msg", "next": "next_msg",
                              "halt": "halt_msg"}[flag]))
        elif flag == "update_now" and self.update_info:
            if self.run_ and self.run_.is_alive():
                self.sys(self.t("busy"))
                return
            self.sys(self.t("updating"))
            log(f"update to {self.update_info['ref']}")
            updater.start_update(self.update_info["ref"])
            open(STOP, "w").close()          # close this tab cleanly; the installer starts the new one
        elif flag == "update_later":
            updater.snooze(UPDATE_STATE)
            self.sys(self.t("later_ok"))
        elif flag == "update_diff" and self.update_info:
            os.startfile(updater.compare_url(installed_version(), self.update_info["ref"]))
        elif flag == "update_notes" and self.update_info and self.update_info.get("url"):
            os.startfile(self.update_info["url"])          # the browser, not this pane
        elif flag == "pro_buy":
            self.pro_mail_card()
        elif flag.startswith("pro_go:"):
            email = flag[7:].strip()
            if "@" not in email or "." not in email.split("@")[-1]:
                self.sys(self.t("pro_bad_mail"))
            else:
                threading.Thread(target=claim_start, args=(self.q, email), daemon=True).start()
        elif flag == "pro_plans":
            try:
                import pro_license
                os.startfile(pro_license.PLANS_URL)
            except Exception as e:
                log(f"pro link failed: {e!r}"[:200])
        elif flag in ("linkedin", "quote"):
            url = (QUOTE_URL if flag == "quote" else "") or LINKEDIN_URL
            if url.startswith(("https://", "mailto:")):
                os.startfile(url)                          # the browser / mail app, not this pane
        elif flag == "history":
            self.history_card()
        elif flag.startswith("resume:"):
            sid = flag[7:]
            if any(c["sid"] == sid for c in self.conversations(1000)):
                self.resume(sid)
        elif flag == "logout":
            self.bubble(self.t("logout_q"), card=self.card([("logout_yes", self.t("logout_btn"), "ok"),
                                                            ("noop", self.t("later_btn"), "no")]))
        elif flag == "logout_yes" and self.exe:
            if self.run_ and self.run_.is_alive():
                self.run_.kill()
            try:
                r = subprocess.run([self.exe, "auth", "logout"], capture_output=True, encoding="utf-8",
                                   errors="replace", timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                ok = r.returncode == 0
                self.sys(self.t("logout_done") if ok else self.t("logout_fail", e=(r.stdout + r.stderr).strip()[:120]))
            except Exception as e:
                self.sys(self.t("logout_fail", e=repr(e)[:120]))
            log("logout")
            self.offer_login()
        elif flag == "close":
            self.bubble(self.t("close_q"), card=self.card([("close_yes", self.t("close_btn"), "ok"),
                                                           ("noop", self.t("later_btn"), "no")]))
        elif flag == "close_yes":
            log("closed by the user")
            open(STOP, "w").close()          # the tab and the watcher end; the sign-in shortcut starts them again
        elif flag in ("fb:up", "fb:down"):
            # a thumb under a reply: kept in the local chat log only (nothing is sent anywhere)
            self.chatlog("feedback", flag[3:] + " | " + (self.last_request or "")[:200])
            self.sys(self.t("fb_thanks"))
        elif flag == "intro_seen":
            self.set["intro_seen"] = installed_version()     # the short tour plays once
            self.save_settings()
        elif flag.startswith("open:"):              # an Open button under a reply (open_card)
            try:
                p = (getattr(self, "opens", None) or [])[int(flag[5:])]
                if p.lower().endswith(panel_steps.OPEN_EXT) and os.path.isfile(p):
                    os.startfile(p)                    # Excel / the browser, not this pane
            except Exception as e:
                log(f"open failed: {e!r}"[:200])
        elif flag == "pro_apply":
            try:
                import pro_license
                r = pro_license.apply_pending()
            except Exception as e:
                r = f"error {e!r}"[:200]
            log(f"pro update: {r}")
            self.sys(self.t("pro_updated") if r == "updated" else r)
        elif flag == "pro_later":
            self.sys(self.t("later_ok"))
        elif flag == "privacy":
            self.privacy_card()
        elif flag == "privacy_ok":
            self.set["privacy_seen"] = installed_version()
            self.save_settings()
        elif flag == "privacy_doc":
            os.startfile(SECURITY_DOC)                     # the browser, not this pane
        elif flag == "plan_edit":
            self.el("req").focus()
        elif flag == "np_wait":
            self.np_extra += NO_PROGRESS_S          # the automatic stop moves on as well
            if self.claude:
                self.claude.last_event = time.time()
            self.np_asked = False
            self.sys(self.t("np_waiting"))
        elif flag == "relogin":                     # usage limit: sign in with another account
            if self.exe:
                subprocess.Popen([self.exe, "auth", "login"], cwd=AGENT, creationflags=subprocess.CREATE_NEW_CONSOLE)
                self.sys(self.t("relogin"))

    def handle_event(self, kind, p):
        if kind == "session" and p:
            self.new_session = p          # kept only if the turn succeeds (see "result")
        elif kind == "text":
            if p.startswith("Not logged in"):
                return
            lim = usage_limit(p)
            if lim:
                self.limit_shown = True
                self.show_limit(lim)
                return
            p, state = panel_steps.parse_state(p)
            if state:
                self.pending_state = state
            show, plan, _marker = panel_steps.parse_reply(p)
            show, items = panel_steps.parse_agents(show)
            show, imgs = panel_steps.parse_images(show)
            show, opens = panel_steps.parse_opens(show)
            show, pro = panel_steps.parse_pro(show)
            if show or plan or imgs or opens:
                self.bubble(show, card=(self.plan_card(plan) if plan else "") + self.img_card(imgs)
                            + self.open_card(opens))
            if pro and not self.pro_active():
                self.pro_card()
                self.pro_card_due = False
            if items:
                self.start_agents(items)
            self.last_reply = p
            self.chatlog("claude", p)
        elif kind == "step":
            for st in self.steps:
                if st["state"] == "now":
                    st["state"] = "done"
            self.steps.append({"id": p.get("id"), "state": "now",
                               "label": panel_steps.step_label(p.get("tool"), p.get("input"), self.lang)})
            self.show_steps()
        elif kind == "step_done":
            for st in self.steps:
                if st["id"] == p.get("id"):
                    st["state"] = "fail" if p.get("error") else "done"
            self.show_steps()
        elif kind == "result":
            txt = p.get("text") or ""
            sid = p.get("session") or getattr(self, "new_session", None)
            if p["ok"] and sid and self.set.get("session") != sid:
                self.set["session"] = sid
                self.save_settings()
            if not p["ok"] and "no conversation found" in txt.lower():
                self.set.pop("session", None)      # resumed conversation is gone: next message starts fresh
                self.save_settings()
            lim = usage_limit(txt)
            if lim:                               # shown once, in Hebrew / English, not the raw English line
                if not getattr(self, "limit_shown", False):
                    self.show_limit(lim)
                txt = ""
            self.limit_shown = False
            if lim:
                pass
            elif getattr(self, "carry_pending", False):     # the summary for the next chat: kept, not shown here
                self.carry_pending = False
                self.carry_ready = txt.strip() if p["ok"] and txt.strip() else None
            elif not p["ok"]:
                if "login" in txt.lower():
                    self.offer_login()
                else:
                    self.bubble(txt or "error", "ai err")
            elif txt and txt.strip() != self.last_reply.strip():
                show, plan, _m = panel_steps.parse_reply(txt)
                show, items = panel_steps.parse_agents(show)
                show, imgs = panel_steps.parse_images(show)
                show, opens = panel_steps.parse_opens(show)
                show, pro = panel_steps.parse_pro(show)
                if show or plan or imgs or opens:
                    self.bubble(show, card=(self.plan_card(plan) if plan else "") + self.img_card(imgs)
                                + self.open_card(opens))
                if pro and not self.pro_active():
                    self.pro_card()
                    self.pro_card_due = False
                if items:
                    self.start_agents(items)
            if p["ok"] and self.pro_card_due and self.pro_line and not self.pro_active():
                self.pro_card()
            self.pro_card_due = False
            self.trace(p)
            marker = panel_steps.parse_reply(txt + "\n" + self.last_reply)[2]
            if marker == "approve":
                self.bubble(self.t("approve_q"), card=self.card([("approve", self.t("approve_btn"), "ok"),
                                                                   ("reject", self.t("reject_btn"), "no")]))
            elif marker == "next":
                self.bubble("", card=self.card([("next", self.t("next_btn"), "ok"),
                                                ("halt", self.t("halt_btn"), "no")]))
            log(f"result ok={p['ok']} s={p['s']:.1f} denied={p.get('denied')}")
            u = p.get("usage") or {}
            tf = os.path.join(PANEL, "tokens.csv")
            new = not os.path.exists(tf)
            with open(tf, "a", encoding="utf-8") as f:   # per request, from Claude Code's own result event
                if new:
                    f.write("time,session,ok,seconds,turns,input,cache_write,cache_read,output,cost_usd,request\n")
                req = (self.last_request or "").replace(",", " ").replace("\n", " ")[:60]
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')},{p.get('session')},{p['ok']},{p['s']:.1f},"
                        f"{p.get('turns')},{u.get('input_tokens', 0)},{u.get('cache_creation_input_tokens', 0)},"
                        f"{u.get('cache_read_input_tokens', 0)},{u.get('output_tokens', 0)},{p.get('cost')},{req}\n")
            self.sess_tokens = getattr(self, "sess_tokens", 0) + agentsmod.tokens(u)
            read = sum(int(u.get(x) or 0) for x in ("input_tokens", "cache_creation_input_tokens",
                                                    "cache_read_input_tokens"))
            self.set["last_end"], self.set["last_context"] = time.time(), read // max(1, int(p.get("turns") or 1))
            self.save_settings()        # kept across tab restarts: the idle question after a pause
            k = panel_steps.new_chat_due(u, p.get("turns"), self.sess_tokens)
            if self.fresh() and p["ok"]:
                self.save_chat_state(getattr(self, "pending_state", None))
            if k and p["ok"] and not self.fresh() and not getattr(self, "newchat_offered", False) \
                    and not getattr(self, "carry_ready", None):
                self.newchat_offered = True     # once per chat; the user decides
                self.bubble(self.t("newchat_q", k=k), card=self.card([("carry", self.t("carry_btn"), "ok"),
                                                                      ("keep", self.t("keep_btn"), "no")]))
        elif kind == "agent":
            old = self.ag.get(p["id"], {}).get("state")
            self.ag[p["id"]] = p
            self.show_agents()
            if old in ("running", "failed") and p["state"] == "queued" and p.get("fault"):
                self.sys(self.t("agent_retry", name=p["name"], why=p["fault"], n=p.get("attempt", 2)))
            if old == "running" and p["state"] in ("done", "failed"):
                key = "agent_done" if p["state"] == "done" else "agent_failed"
                self.bubble(self.t(key, name=p["name"]), card=self.img_card(p["images"]))
        elif kind == "watchdog":
            act, why = p
            if act == "kill":
                self.sys(self.t("wd_kill", why=why))
            elif act == "restart":
                self.sys(self.t("wd_restart"))
            elif act == "sw_hung":
                self.sys(self.t("wd_sw_hung"))
            elif act == "give_up":
                self.sys(self.t("wd_give_up"))
        elif kind == "agents_done":
            self.close_agent_docs(p)
            self.agent_report = agentsmod.results_message(p, self.lang)
            self.sys(self.t("agents_report") + " " + self.t("agents_tokens",
                                                             k=sum(a.get("tokens", 0) for a in p) // 1000))
            self.flush_agent_report()
        elif kind == "pro" and p:
            self.pro_line = p
            log(p[:80])
            self.pro_update_card()
        elif kind == "claim":
            st = p.get("status")
            if st == "done":
                self.pro_activated(p)
            elif p.get("ok"):
                self.sys(self.t("pro_wait", m=p["email"]))
                log(f"claim started for {p['email'][:2]}..., status {st}")
                try:
                    os.startfile(p.get("pay_url") or "")
                except Exception as e:
                    log(f"pay link failed: {e!r}"[:200])
                if not getattr(self, "claim_thread", None) or not self.claim_thread.is_alive():
                    self.claim_thread = threading.Thread(target=claim_wait, args=(self.q,), daemon=True)
                    self.claim_thread.start()
            else:
                self.sys(self.t({"invalid_email": "pro_bad_mail", "too_many": "pro_too_many"}.get(st, "pro_fail"),
                                e=p.get("error") or st))
        elif kind == "claim_end":
            if p.get("status") == "done":
                self.pro_activated(p)
            elif p.get("status") == "expired":
                self.sys(self.t("pro_expired", m=self.claim_email() or ""))
        elif kind == "login_needed":
            self.offer_login()
        elif kind == "update" and p:
            self.update_info = p
            # nothing changes on this PC until the user clicks Update: the card says what is new in a few lines,
            # and links to the full notes and to the exact code changes on GitHub
            cur = self.t("update_q", v=p["version"], cur=installed_version())
            points = updater.summary(p.get("notes"))
            text = cur + ("\n" + "\n".join("- " + x for x in points) if points else "")
            self.bubble(text, card=self.card([("update_now", self.t("update_btn"), "ok"),
                                              ("update_later", self.t("later_btn"), "no"),
                                              ("update_notes", self.t("notes_btn"), "ghost"),
                                              ("update_diff", self.t("diff_btn"), "ghost")]))
        elif kind == "raw":
            log(f"raw: {p}")
        elif kind == "error":
            self.bubble(p, "ai err")
            log(f"error: {p}")
        elif kind == "end":
            self.busy(False)
            summary, self.carry_ready = getattr(self, "carry_ready", None), None
            if summary:
                self.new_chat()
                self.carry = summary
                self.bubble(self.t("carried") + "\n\n" + summary)
            self.flush_agent_report()

    def new_chat(self):
        if self.mgr:
            self.mgr.stop_all()
            self.mgr.clear_finished()
        self.ag = {}
        self.show_agents()
        if self.run_ and self.run_.is_alive():
            self.run_.kill()
        self.set.pop("session", None)
        self.save_settings()
        self.sess_tokens, self.newchat_offered = 0, False
        try:
            os.remove(CHAT_STATE)           # a new chat starts with no carried state
        except OSError:
            pass
        self.el("chat").innerHTML = ""
        self.show_recent()
        self.sys(self.t("new"))

    # ---- login (claude auth status / login) ----
    def logged_in(self):
        if not self.exe:
            return False
        try:
            r = subprocess.run([self.exe, "auth", "status", "--json"], capture_output=True, encoding="utf-8",
                               errors="replace", timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
            return bool(json.loads(r.stdout).get("loggedIn"))
        except Exception as e:
            log(f"auth status failed: {e!r}"[:200])
            return False

    def offer_login(self):
        self.bubble(self.t("need_login"), card=self.card([("login", self.t("login_btn"), "ok")]))

    def start_login(self):
        # a small console window: the browser opens for the Anthropic sign-in; the window closes by itself
        subprocess.Popen([self.exe, "auth", "login"], cwd=AGENT, creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.sys(self.t("login_wait"))
        self.login_poll = time.time()

    def conversations(self, limit=12):
        """Earlier chats from the local chat log, newest first: [{"sid", "title" (first request), "t" (last time)}].
        Claude Code keeps each conversation, so any of them can be resumed (--resume)."""
        convs = {}
        try:
            for l in open(os.path.join(PANEL, "chat.log.jsonl"), encoding="utf-8"):
                try:
                    d = json.loads(l)
                except ValueError:
                    continue
                sid = d.get("session")
                if not sid or d.get("who") not in ("user", "claude"):
                    continue
                c = convs.setdefault(sid, {"sid": sid, "title": "", "t": ""})
                if d["who"] == "user" and not c["title"]:
                    c["title"] = " ".join((d.get("text") or "").split())[:70]
                c["t"] = d.get("t", "")
        except OSError:
            return []
        rows = sorted((c for c in convs.values() if c["title"]), key=lambda c: c["t"], reverse=True)
        return rows[:limit]

    def show_recent(self):
        """The first screen's short list of earlier chats (the page shows it only while the chat is empty)."""
        cur = self.set.get("session")
        rows = [c for c in self.conversations(4) if c["sid"] != cur][:3]
        self.el("recent").innerHTML = "".join(
            f'<div class="rc" onclick="act(\'resume:{esc(c["sid"])}\')"><span class="rt">{esc(c["t"][5:16])}</span>'
            f'{esc(c["title"])}</div>' for c in rows)
        self.el("recentbox").style.display = "block" if rows else "none"

    def history_card(self):
        rows = self.conversations()
        if not rows:
            self.sys(self.t("hist_none"))
            return
        items = "".join(f'<div class="rc" onclick="act(\'resume:{esc(c["sid"])}\')"><span class="rt">'
                        f'{esc(c["t"][5:16])}</span>{esc(c["title"])}</div>' for c in rows)
        self.add(f'<div class="pro hist"><div class="pro-h">{esc(self.t("hist_head"))}</div>{items}</div>')

    def resume(self, sid):
        """Open an earlier chat: its messages come back from the local log, and the next message continues it."""
        if self.run_ and self.run_.is_alive():
            self.run_.kill()
        self.set["session"] = sid
        self.save_settings()
        self.el("chat").innerHTML = ""
        self.replay()

    def replay(self):
        sid = self.set.get("session")
        if not sid:
            return False
        rows = []
        try:
            for l in open(os.path.join(PANEL, "chat.log.jsonl"), encoding="utf-8"):
                d = json.loads(l)
                if d.get("session") == sid and d.get("who") in ("user", "claude"):
                    rows.append(d)
        except (OSError, ValueError):
            return False
        for d in rows[-40:]:
            show, plan, _m = panel_steps.parse_reply(d["text"])
            self.bubble(show, "me" if d["who"] == "user" else "ai", t=d.get("t", "")[11:16],
                        card=self.plan_card(plan, buttons=False) if plan else "")
        if rows:
            self.sys(self.t("resumed"))
        return bool(rows)

    def loop(self):
        self.show_info()
        self.replay()          # nothing to replay: the page shows its first screen (greeting, tour, privacy lines)
        self.show_recent()
        self.login_poll = None
        if self.exe:
            threading.Thread(target=check_login, args=(self.q, self.exe), daemon=True).start()
        threading.Thread(target=check_pro, args=(self.q,), daemon=True).start()
        threading.Thread(target=self.warm_worker, daemon=True).start()   # warm before the first message
        threading.Thread(target=self.watch_worker, daemon=True).start()  # a stuck or gone worker is restarted
        if self.claim_email():
            self.claim_thread = threading.Thread(target=claim_wait, args=(self.q,), daemon=True)
            self.claim_thread.start()
        last_sel = last_live = 0.0
        last_upd = time.time()
        threading.Thread(target=check_update, args=(self.q,), daemon=True).start()
        while not os.path.exists(STOP):
            if time.time() - last_upd > 3600:            # the tab may stay open for days: look again hourly
                last_upd = time.time()                   # (updater.check itself asks GitHub once a day)
                threading.Thread(target=check_update, args=(self.q,), daemon=True).start()
            flag = self.el("flag")
            f = flag.value
            if f:
                flag.value = ""
                self.handle_flag(f)
            inj = os.path.join(PANEL, "inject.json")   # test hook: {"text": ...} or {"flag": ...}
            if self.test_hooks and os.path.exists(inj):
                js = read_json(inj, {}) or {}
                os.remove(inj)
                if js.get("text"):
                    self.send(js["text"])
                elif js.get("flag"):
                    self.handle_flag(js["flag"])
            try:
                while True:
                    self.handle_event(*self.q.get_nowait())
            except queue.Empty:
                pass
            if self.login_poll and time.time() - self.login_poll >= 3:
                self.login_poll = time.time()
                if self.logged_in():
                    self.login_poll = None
                    self.sys(self.t("login_ok"))
            if time.time() - last_live >= 1.0:
                last_live = time.time()
                self.live()
                self.check_progress()
            if time.time() - last_sel >= 1.5:
                last_sel = time.time()
                self.selection()
                self.el("sel").innerText = self.sel_txt
                write_json(os.path.join(PANEL, "seen.json"), {
                    "time": time.time(), "busy": bool(self.run_ and self.run_.is_alive()),
                    "session": self.set.get("session"), "sel": self.sel_txt,
                    "chat_text": self.el("chat").innerText[-1500:]})
            time.sleep(0.15)


def sw_running():
    import pythoncom
    try:
        pythoncom.GetActiveObject("SldWorks.Application")
        return True
    except pythoncom.com_error:
        return False


CRASH_LOG = os.path.join(PANEL, "crash.log")
WATCH_BUSY = 3           # exit code of a watcher that found another one running (the supervisor waits, no restart)


def crash_log(name):
    """pythonw has no console: an unhandled error, or a hard crash inside a COM call, used to end the process
    without a single line (2026-12-09 15:04: the tab vanished, the log says nothing). Now every unhandled error
    goes to taskpane.log + crash.log, and a hard crash leaves its stack in crash.log (faulthandler)."""
    import faulthandler
    import traceback
    os.makedirs(PANEL, exist_ok=True)
    try:
        if os.path.getsize(CRASH_LOG) > 1_000_000:
            os.replace(CRASH_LOG, CRASH_LOG + ".old")
    except OSError:
        pass
    f = open(CRASH_LOG, "a", encoding="utf-8", buffering=1)
    f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"{name} started, pid {os.getpid()}\n")
    faulthandler.enable(file=f, all_threads=True)
    if sys.stderr is None:
        sys.stderr = f
    if sys.stdout is None:
        sys.stdout = f

    def hook(et, ev, tb):
        try:
            log(f"unhandled error ({name}): {ev!r}"[:300])
        except Exception:
            pass
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "".join(traceback.format_exception(et, ev, tb)))
    sys.excepthook = hook
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)
    return f


def supervise(spawn=None, sleep=time.sleep, clock=time.time, max_restarts=5, window_s=600):
    """`watch`, the process started at Windows sign-in: a tiny loop with no SolidWorks or page code in it, so it
    has nothing to crash on. It runs the real watcher (`watch-child`) as its own process and starts it again when
    that process ends without `stop` - a crash used to leave no tab until the next Windows sign-in. More than
    `max_restarts` ends within `window_s`: it waits `window_s` before the next try (and says so in the log)."""
    if spawn is None:
        import win32api
        import win32event
        import winerror
        _mutex = win32event.CreateMutex(None, False, "Local\\swpanel_supervisor")    # noqa: F841 - held for life
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")

        def spawn():
            return subprocess.Popen([pyw if os.path.exists(pyw) else sys.executable, os.path.abspath(__file__),
                                     "watch-child"], cwd=HERE, creationflags=subprocess.CREATE_NO_WINDOW).wait()
    os.makedirs(PANEL, exist_ok=True)
    if os.path.exists(STOP):
        os.remove(STOP)
    log("supervisor started")
    ends = []
    while not os.path.exists(STOP):
        t0 = clock()
        rc = spawn()
        if os.path.exists(STOP):
            break
        if rc == WATCH_BUSY:                 # an older watcher still runs (before an update finished): wait
            sleep(30)
            continue
        log(f"tab process ended without stop (exit code {rc if rc is None or rc < 0 else hex(rc)}, after "
            f"{clock() - t0:.0f} s): starting it again" + (" - see crash.log" if rc else ""))
        now = clock()
        ends = [t for t in ends if now - t < window_s] + [now]
        if len(ends) > max_restarts:
            log(f"tab process ended {len(ends)} times in {window_s // 60} min: next try in {window_s // 60} min")
            sleep(window_s)
            ends = []
        else:
            sleep(3)
    log("supervisor stopped")


def watch():
    """Background watcher (the `watch-child` of `supervise`, or by hand): every time SolidWorks starts, add the
    tab; when SolidWorks closes, wait for the next start. One instance per user. Ends with `stop`."""
    import pythoncom
    import win32api
    import win32event
    import winerror
    _mutex = win32event.CreateMutex(None, False, "Local\\swpanel_watch")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        sys.exit(WATCH_BUSY)
    os.makedirs(PANEL, exist_ok=True)
    pythoncom.CoInitialize()
    log("watcher started")
    while not os.path.exists(STOP):
        try:                        # nothing may end the watcher but `stop`: it is the only thing that brings
            watch_once()            # the tab back the next time SolidWorks opens
        except Exception as e:
            log(f"watcher: {e!r}"[:300])
            time.sleep(10)
    log("watcher stopped")


_told_unreachable = False
_unreachable_since = None
UNREACHABLE_GRACE = 120    # a SolidWorks that is still starting is "unreachable" too (live 2026-12-09 22:50: the
                           # watcher said "save your work and restart" seconds after the user opened it)


def watch_once():
    """One SolidWorks session: wait for it, add the tab, keep it while SolidWorks runs."""
    global _told_unreachable, _unreachable_since
    if not sw_running():
        if not _told_unreachable:
            import swx
            if swx.sw_state() == "unreachable":     # say it once: the tab cannot appear until SolidWorks restarts
                _unreachable_since = _unreachable_since or time.time()
                if time.time() - _unreachable_since >= UNREACHABLE_GRACE:
                    log("watcher: " + swx.SW_HINT["unreachable"])
                    _told_unreachable = True
            else:
                _unreachable_since = None
        time.sleep(3)
        return
    _told_unreachable, _unreachable_since = False, None
    time.sleep(8)                   # SolidWorks registers itself before its window is ready
    for attempt in range(1, 5):     # a slow start (big add-ins, a license dialog) can refuse the first try
        try:
            r = run(clear_stop=False)
            break
        except Exception as e:
            log(f"watcher: run failed (try {attempt}): {e!r}"[:300])
            r = "error"
            if os.path.exists(STOP) or not sw_running():
                return
            time.sleep(10 * attempt)
    while sw_running() and not os.path.exists(STOP):   # same instance still up (closed tab / refused)
        time.sleep(5)
        if r is None:               # the tab ended while SolidWorks lives on (e.g. after an error): re-add
            break


def sw_pid(sw):
    try:
        import win32process
        return win32process.GetWindowThreadProcessId(int(sw.Frame().GetHWnd()))[1]
    except Exception:
        return None


def pane_pages(pid):
    """[(hwnd, page)] of every IE control in SolidWorks' windows (process `pid`): WM_HTML_GETOBJECT is the
    documented way for another process to reach the page of an IE control."""
    import pythoncom
    import win32gui
    import win32process
    msg = win32gui.RegisterWindowMessage("WM_HTML_GETOBJECT")
    hwnds = []

    def child(h, _):
        if win32gui.GetClassName(h) == "Internet Explorer_Server":
            hwnds.append(h)
        return True

    def top(h, _):
        if win32process.GetWindowThreadProcessId(h)[1] == pid:
            try:
                win32gui.EnumChildWindows(h, child, None)
            except Exception:
                pass
        return True
    win32gui.EnumWindows(top, None)
    out = []
    for h in hwnds:
        try:
            lres = win32gui.SendMessageTimeout(h, msg, 0, 0, 0x0002, 1000)[1]       # SMTO_ABORTIFHUNG
            out.append((h, pythoncom.ObjectFromLresult(lres, pythoncom.IID_IDispatch, 0)))
        except Exception:
            pass
    return out


class AdoptedPane:
    """A tab page left in SolidWorks by a process that ended (crash, kill): SolidWorks keeps its icon and page,
    and only the process that made a task-pane view can remove it. Taking it over instead of adding a new view
    means no second, dead icon (the logs: 'a second icon that does nothing'). Bridge only needs .Document."""
    def __init__(self, hwnd, url):
        self.hwnd, self.url, self._doc = hwnd, url, None

    @property
    def Document(self):
        if self._doc is None:
            self._doc = pane_pages_of(self.hwnd)[0][1]
        return self._doc


def pane_pages_of(hwnd):
    import pythoncom
    import win32gui
    msg = win32gui.RegisterWindowMessage("WM_HTML_GETOBJECT")
    lres = win32gui.SendMessageTimeout(hwnd, msg, 0, 0, 0x0002, 1000)[1]
    return [(hwnd, pythoncom.ObjectFromLresult(lres, pythoncom.IID_IDispatch, 0))]


def adopt_stale_pane(swpid, url, frag):
    """-> AdoptedPane when this SolidWorks still shows the page of a tab process that is gone, else None.
    Other leftover pages (more than one crash) get a line saying they are inactive."""
    import win32com.client
    sys.path.insert(0, HERE)
    import swx
    st = read_json(TAB_STATE, {}) or {}
    if not swpid or st.get("sw_pid") != swpid or not st.get("pid") or \
            (st["pid"] != os.getpid() and swx.pid_alive(st["pid"])):      # its process still drives it
        return None
    mine = []
    for h, d in pane_pages(swpid):
        try:
            u = str(win32com.client.dynamic.Dispatch(d).URL)
        except Exception:
            continue
        if u.lower().replace("\\", "/").split("?")[0].split("#")[0].endswith("/.solidworks-api/swpanel/panel.html"):
            mine.append((h, d))
    if not mine:
        return None
    for h, d in mine[1:]:
        try:
            win32com.client.dynamic.Dispatch(d).body.innerHTML = (
                '<div style="padding:16px;color:#a1a9b6;font:13px Segoe UI">'
                'לשונית ישנה ולא פעילה - היא תיעלם כשתפתח את סולידוורקס מחדש. השתמש בלשונית הפעילה.<br><br>'
                'An old, inactive tab: it goes away when SolidWorks restarts. Use the active one.</div>')
        except Exception:
            pass
    h, d = mine[0]
    token = str(int(time.time()))
    win32com.client.dynamic.Dispatch(d).parentWindow.location.href = f"{url}?t={token}#{frag}"   # fresh page
    t0 = time.time()
    while time.time() - t0 < 15:
        time.sleep(0.2)
        try:
            nd = win32com.client.dynamic.Dispatch(pane_pages_of(h)[0][1])
            if token in str(nd.URL) and str(nd.readyState) == "complete":
                return AdoptedPane(h, url)
        except Exception:
            pass
    log("take-over: the old tab page did not reload in 15 s")
    return None


def run(clear_stop=True):
    import pythoncom
    import win32com.client
    os.makedirs(AGENT, exist_ok=True)
    if clear_stop and os.path.exists(STOP):
        os.remove(STOP)
    shutil.copyfile(os.path.join(SRC, "html", "panel.html"), os.path.join(PANEL, "panel.html"))
    old_swx = os.path.join(PANEL, "swx.py")     # before v2.5 a copy lived here; swx.py now needs contract.py beside it
    if os.path.exists(old_swx):
        os.remove(old_swx)
    with open(os.path.join(SRC, "PANEL_PROMPT.md"), encoding="utf-8") as f:
        prompt = f.read().replace("{SWX}", os.path.join(HERE, "swx.py")).replace("{SCRIPTS}", HERE) \
            .replace("{SKILL}", os.path.dirname(HERE))
    with open(os.path.join(AGENT, "PANEL_PROMPT.md"), "w", encoding="utf-8") as f:
        f.write(prompt)
    with open(os.path.join(SRC, "AGENT_PROMPT.md"), encoding="utf-8") as f:
        aprompt = f.read().replace("{SWX}", os.path.join(HERE, "swx.py")).replace("{SKILL}", os.path.dirname(HERE))
    with open(os.path.join(AGENT, "AGENT_PROMPT.md"), "w", encoding="utf-8") as f:
        f.write(aprompt)
    icon = os.path.join(PANEL, "claude16.bmp")
    icon_bmp(icon)
    pythoncom.CoInitialize()
    sw = win32com.client.Dispatch(
        pythoncom.GetActiveObject("SldWorks.Application").QueryInterface(pythoncom.IID_IDispatch))
    rev = _get(sw, "RevisionNumber")
    if REQUIRE and not rev.startswith(REQUIRE):
        log(f"refused: SolidWorks {rev}, need {REQUIRE}*")
        return "refused"
    t0 = time.time()
    # the page reads its language from the #fragment (IE11 in edge mode has no execScript to push it later)
    st = read_json(SETTINGS, {}) or {}
    frag = ui_lang(st) + ("" if st.get("intro_seen") else "-intro")      # "-intro": show the short tour, once
    url = "file:///" + os.path.join(PANEL, "panel.html").replace("\\", "/")
    tp, ctl, swpid = None, None, sw_pid(sw)
    try:
        ctl = adopt_stale_pane(swpid, url, frag)
    except Exception as e:
        log(f"take-over of an old tab failed: {e!r}"[:200])
    if ctl is None:
        tp = sw.CreateTaskpaneView2(icon, "Claude")
        ctl = tp.AddControl("Shell.Explorer.2", "")
        ctl.Navigate2(url + "#" + frag)
        while ctl.ReadyState != 4 and time.time() - t0 < 15:
            time.sleep(0.05)
        _get(tp, "ShowView")
    write_json(TAB_STATE, {"pid": os.getpid(), "sw_pid": swpid, "adopted": tp is None})
    log(f"tab ready in {time.time() - t0:.2f} s, rev={rev}, claude={find_claude()}"
        + (" (took over the tab of an ended process: no second icon)" if tp is None else ""))
    br = None
    try:
        br = Bridge(sw, ctl)
        br.loop()
    except Exception as e:  # SolidWorks closed or the tab was removed
        log(f"loop ended: {e!r}"[:300])
    finally:
        if br:
            br.alive = False
        if br and br.claude:
            br.claude.kill()
        if br and br.mgr:
            br.mgr.stop_all()
        try:
            if tp is not None:
                _get(tp, "DeleteView")
                os.remove(TAB_STATE)        # nothing left behind for the next start to take over
        except Exception:
            pass
        log("stopped")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    if mode == "stop":
        open(STOP, "w").close()
    elif mode == "watch":                   # Windows sign-in shortcut / install_panel.py: the supervisor
        crash_log("supervisor")
        supervise()
    elif mode == "watch-child":
        crash_log("watcher")
        watch()
    else:
        crash_log("tab")
        run()
