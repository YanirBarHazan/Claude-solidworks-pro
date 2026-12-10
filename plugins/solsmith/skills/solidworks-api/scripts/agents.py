"""Background agents for the Claude tab: the main chat hands independent sub-tasks to helpers that work at the same
time, each a one-shot headless Claude Code with its own folder. At most MAX_PARALLEL run together (many at once is
what crashed the tab before: every Claude process and every visible SolidWorks document costs memory; the user sets 2-8 in
the tab's menu); the rest
wait in a queue. All of them reach SolidWorks through the one warm worker, which runs one command at a time, and
they work on their own documents (`--doc`, `run --background`), so the document the user looks at never changes.

    m = AgentManager(launch, out_queue, max_parallel=3)
    m.add("bracket", "Build the wall bracket ...")     -> agent id; started now or when a slot frees
    m.stop_all()
Events on out_queue (kind, payload):
    ("agent", {id, name, state, step, text, images, need, s})     state: queued / running / done / failed / stopped
    ("agents_done", [agent dicts])                                  every agent of the batch has finished
`launch(agent)` returns a Popen-like object: .stdout yields stream-json lines, .poll(), .kill(), .pid.
Pure Python (no SolidWorks, no Windows): tests/test_agents.py drives it with fake processes."""
import json
import os
import re
import threading
import time

import panel_steps

MAX_PARALLEL = 3      # default; the tab's menu sets 2 to MAX_LIMIT (settings.json "max_agents")
MAX_LIMIT = 8         # each agent is a Claude process plus its documents in the same SolidWorks
MAX_CHILDREN = 8      # parts one manager may hand out; managers never have managers under them
THEN = re.compile(r"\[\[THEN\]\]\s*(.+)", re.S)
RETRIES = 1           # an agent cut by a fault (not by its own work) starts once more, from what it saved
# One agent's ceiling (2026-12-09: the carrier agent alone read 1.65M tokens, mostly re-reading its own context
# through trial runs). Past either, the agent is stopped and reported like a [[NEED]]: what it saved stays, the
# agents after it wait, and the main chat decides. Tokens count everything read (cache reads too).
AGENT_TOKENS = int(os.environ.get("SWPANEL_AGENT_TOKENS") or 1_200_000)
AGENT_CALLS = int(os.environ.get("SWPANEL_AGENT_CALLS") or 60)
RETRY_DELAY = 20      # seconds: a restarted worker needs ~20 s; an overloaded API a little patience
# a fault outside the agent's own work: the worker went away or restarted, SolidWorks dropped the call, the API
# was overloaded. Not a [[NEED]] (the agent asks the user), not a stop, not "SolidWorks is not open".
FAULT = re.compile(r"worker restarted|worker not running: the Claude tab|ConnectionReset|connection (was )?"
                   r"(forcibly )?closed|RPC server is unavailable|-2147023174|-2147417848|overloaded|rate.?limit|"
                   r"API Error: (429|5\d\d)|stream error", re.I)
# The main Claude wrote every task itself, and it stays in its conversation: echoing each one in full put ~8k
# characters per batch into the resumed chat, re-read on every later call (2026-12-09: 11.5k-character report).
TASK_ECHO = 160
IMAGE = re.compile(r"\[\[IMAGE\s+(.+?)\]\]")
NEED = re.compile(r"\[\[NEED\]\]\s*(.+)", re.S)


def tokens(usage):
    """Tokens one agent used: everything Claude read and wrote (cache reads count, at a lower price)."""
    u = usage or {}
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                                             "output_tokens"))


def _sum_usage(usages):
    out = {}
    for u in usages:
        for k, v in (u or {}).items():
            if isinstance(v, (int, float)):
                out[k] = out.get(k, 0) + int(v)
    return out


class Agent:
    def __init__(self, aid, name, task):
        self.id, self.name, self.task = aid, name, task
        self.state, self.step, self.text, self.images, self.need = "queued", "", "", [], None
        self.steps, self.t0, self.t1, self.proc = [], None, None, None
        self.usage = {}
        self.attempt, self.fault, self.not_before, self.work = 1, None, 0.0, None
        self.after, self.model, self.inputs = [], None, ""     # build order, Claude model, results it builds on
        self.live, self.over = {}, None     # usage per API message while it runs; why it was stopped at its ceiling
        self.manager, self.parent = False, None     # a manager plans its sub-assembly, workers build the parts

    def as_dict(self):
        return {"id": self.id, "name": self.name, "task": self.task, "state": self.state, "step": self.step,
                "steps": list(self.steps), "text": self.text, "images": list(self.images), "need": self.need,
                "s": round((self.t1 or time.time()) - self.t0, 1) if self.t0 else 0.0,
                "attempt": self.attempt, "fault": self.fault, "work": self.work, "after": list(self.after),
                "model": self.model, "tokens": tokens(self.usage), "manager": self.manager, "parent": self.parent}


class AgentManager:
    def __init__(self, launch, out, max_parallel=MAX_PARALLEL, lang="he", retries=RETRIES, retry_delay=RETRY_DELAY,
                 on_finish=None, max_tokens=AGENT_TOKENS, max_calls=AGENT_CALLS):
        self.launch, self.out, self.max = launch, out, max(1, int(max_parallel))
        self.max_tokens, self.max_calls = max_tokens, max_calls
        self.retries, self.retry_delay = retries, retry_delay
        self.on_finish = on_finish      # called with the agent when it ends for good
        self.lang = lang
        self.agents, self.lock, self.n = [], threading.RLock(), 0
        self.final = {}         # manager name -> the agent that finishes its sub-assembly (what `after` waits for)
        self._sent = False      # agents_done told for this batch

    # ---- queue
    def add_batch(self, items):
        """[(name, task, {"after": [...], "model": ...})]: all added first, then scheduled - so an agent never starts
        before the agent it waits for is known. -> ids."""
        with self.lock:
            ids = [self.add(n, t, schedule=False, **(o or {})) for n, t, o in items]
            self._schedule()
            return ids

    def add(self, name, task, after=(), model=None, schedule=True, manager=False, parent=None):
        """after: names of agents of this batch that must finish first (an assembly after its parts); their
        reports and folders are handed to this one. model: the Claude model for it (the tab picks a default)."""
        with self.lock:
            self.n += 1
            a = Agent(f"a{self.n}", name.strip() or f"agent {self.n}", task.strip())
            a.after = [x.strip() for x in after if x and x.strip() and x.strip() != a.name]
            a.model = model
            a.manager, a.parent = bool(manager) and parent is None, parent
            self.agents.append(a)
            self._sent = False
            self._emit(a)
            if schedule:
                self._schedule()
            return a.id

    def running(self):
        return [a for a in self.agents if a.state == "running"]

    def active(self):
        return any(a.state in ("queued", "running") for a in self.agents)

    def _deps(self, a):
        """-> "ready" | "wait" | the name of a dependency that ended without finishing. A name that is no agent of
        this batch is ignored (a typo must not hold the build forever)."""
        by = {x.name: x for x in self.agents}
        for d in a.after:
            x = by.get(self._final(d))
            if x is None or (x.state == "done" and not x.need):
                continue
            if x.state in ("failed", "stopped", "done"):    # done with a [[NEED]] = stopped short (2026-12-09: an
                return d                                    # assembly started on two parts that were never saved)
            return "wait"
        return "ready"

    def _schedule(self):
        with self.lock:
            now = time.time()
            for a in self.agents:
                if a.state != "queued":
                    continue
                dep = self._deps(a)
                if dep not in ("ready", "wait"):         # what it builds on did not finish: it cannot either
                    a.state, a.t1 = "failed", time.time()
                    a.text = f"not started: {dep} did not finish"
                    self._emit(a)
                    return self._schedule()             # agents after this one fail the same way
            for a in self.agents:
                if len(self.running()) >= self.max:
                    break
                if a.state == "queued" and a.not_before <= now and self._deps(a) == "ready":
                    a.inputs = self._inputs(a)
                    self._start(a)
            waiting = [a for a in self.agents if a.state == "queued"]
            if waiting and not self.running() and all(a.not_before <= now for a in waiting):
                for a in waiting:                         # nothing runs and nothing can start: a cycle
                    a.state, a.t1 = "failed", time.time()
                    a.text = "not started: its 'after' agents wait for each other (a cycle)"
                    self._emit(a)
            self._maybe_done()

    def _final(self, name):
        """A manager's sub-assembly is finished when its last agent is: `after: frame` waits for that one."""
        for _ in range(3):
            if name not in self.final:
                break
            name = self.final[name]
        return name

    def _expand(self, a):
        """A manager finished planning: its reply holds `[[AGENT ...]]` lines (the workers of its sub-assembly)
        and one `[[THEN]] task` (assemble them). The workers join the batch under its name, the THEN agent waits
        for all of them, and whoever waits for the manager waits for the THEN agent. -> number of workers."""
        m = THEN.search(a.text)
        then = m.group(1).strip() if m else ""
        body = THEN.sub("", a.text)
        rest, items = panel_steps.parse_agents(body)
        if not items:
            return 0
        dropped = items[MAX_CHILDREN:]
        items = items[:MAX_CHILDREN]
        local = {n for n, _, _ in items}
        names = []
        for n, task, o in items:
            name = f"{a.name}/{n}"
            after = [f"{a.name}/{x}" if x in local else x for x in o.get("after", [])]
            self.add(name, task, after=after, model=o.get("model"), schedule=False, parent=a.name)
            names.append(name)
        if then:
            fin = f"{a.name}/assemble"
            self.add(fin, then, after=names, model=a.model, schedule=False, parent=a.name)
            self.final[a.name] = fin
        a.text = rest.strip() or f"planned {len(names)} parts"
        if dropped:
            a.text += f" (more than {MAX_CHILDREN} parts: {', '.join(n for n, _, _ in dropped)} not started)"
        return len(names)

    def _maybe_done(self):
        """Tell the tab once when every agent of the batch has ended."""
        if self.agents and not self.active() and not self._sent:
            self._sent = True
            self.out.put(("agents_done", [x.as_dict() for x in self.agents]))

    def _inputs(self, a):
        """The reports and folders of the agents this one builds on: its only view of their work."""
        by = {x.name: x for x in self.agents}
        out = []
        for d in a.after:
            x = by.get(self._final(d))
            if x is not None and x.state == "done":
                out.append(f"- {x.name} (folder {x.work or '?'}): {x.text or '-'}")
        return "\n".join(out)

    def _start(self, a):
        a.state, a.t0 = "running", time.time()
        a.live, a.over = ({"before": dict(a.usage)} if a.usage else {}), None   # a retry adds to what it used
        try:
            a.proc = self.launch(a)
        except Exception as e:
            a.state, a.text, a.t1 = "failed", f"could not start: {e}", time.time()
            self._emit(a)
            return
        self._emit(a)
        threading.Thread(target=self._read, args=(a,), daemon=True).start()

    # ---- one agent's stream
    def _read(self, a):
        final = None
        try:
            for line in a.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                t = ev.get("type")
                if t == "assistant":
                    msg = ev.get("message") or {}
                    if msg.get("usage"):                # live count: one usage per API call, repeated per block
                        a.live[msg.get("id") or len(a.live)] = msg["usage"]
                        a.usage = _sum_usage(a.live.values())
                    for blk in msg.get("content", []):
                        if blk.get("type") == "tool_use":
                            a.step = panel_steps.step_label(blk.get("name"), blk.get("input"), self.lang)
                            a.steps.append(a.step)
                            self._emit(a)
                        elif blk.get("type") == "text" and blk.get("text", "").strip():
                            a.text = blk["text"].strip()
                elif t == "result":
                    final = ev
                if a.over is None and self._over(a):
                    break
        except Exception as e:                       # a broken pipe is a failed agent, never a dead tab
            a.text = (a.text + f"\n(stream error: {e})").strip()
        with self.lock:
            if a.over is not None and a.state != "stopped":
                a.state = "done"            # reported as stopped short: dependents wait, the main chat decides
                a.text = (f"{a.text}\n[[NEED]] stopped at its ceiling: {a.over}. What it saved is in its folder; "
                          "finish it in smaller steps, or raise the ceiling in settings.").strip()
            elif a.state == "stopped":
                pass
            elif final is not None and not final.get("is_error"):
                a.state = "done"
                a.text = (final.get("result") or a.text or "").strip()
            else:
                a.state = "failed"
                if final is not None and final.get("result"):
                    a.text = final["result"].strip()
            if final is not None and tokens(final.get("usage")) >= tokens(a.usage):
                a.usage = final.get("usage") or {}
            if a.state == "failed" and self._retry(a, final):
                return
            a.images = [p.strip().strip('"') for p in IMAGE.findall(a.text)]
            m = NEED.search(a.text)
            a.need = m.group(1).strip() if m else None
            a.text = NEED.sub("", IMAGE.sub("", a.text)).strip()
            if a.manager and a.state == "done" and not a.need:
                self._expand(a)
            a.step, a.t1 = "", time.time()
            self._emit(a)
            if self.on_finish is not None:
                try:
                    self.on_finish(a)
                except Exception:
                    pass
            self._schedule()

    def _over(self, a):
        """Past its token or tool-call ceiling: stop the process (the stream then ends) and say why."""
        used, calls = tokens(a.usage), len(a.steps)
        if self.max_tokens and used > self.max_tokens:
            a.over = f"{used // 1000}k tokens of {self.max_tokens // 1000}k, after {calls} tool calls"
        elif self.max_calls and calls > self.max_calls:
            a.over = f"{calls} tool calls of {self.max_calls} ({used // 1000}k tokens)"
        else:
            return False
        try:
            a.proc.kill()
        except Exception:
            pass
        return True

    def _retry(self, a, final):
        """A failed agent whose failure was a fault, not its own work: queue it once more (after retry_delay) to
        go on from what it saved. -> True when queued again."""
        text = a.text or ""
        if a.attempt > self.retries or NEED.search(text):
            return False
        died = final is None                         # the process ended without a result: killed, crashed
        m = FAULT.search(text)
        if not (died or m):
            return False
        a.fault = (m.group(0) if m else "the agent's process ended without a result")
        a.attempt += 1
        a.state, a.step, a.proc = "queued", "", None
        a.not_before = time.time() + self.retry_delay
        self._emit(a)
        if self.retry_delay > 0:
            t = threading.Timer(self.retry_delay + 0.05, self._schedule)
            t.daemon = True
            t.start()
        else:
            self._schedule()
        return True

    def stop_all(self):
        with self.lock:
            for a in self.agents:
                if a.state == "queued":
                    a.state = "stopped"
                    self._emit(a)
                elif a.state == "running":
                    a.state = "stopped"
                    try:
                        a.proc.kill()
                    except Exception:
                        pass
                    self._emit(a)

    def clear_finished(self):
        with self.lock:
            self.agents = [a for a in self.agents if a.state in ("queued", "running")]

    def _emit(self, a):
        self.out.put(("agent", a.as_dict()))


# ---------------------------------------------------------------- what the tab draws
COLORS = {"queued": "#5d6b7c", "running": "#38c8f0", "done": "#34d399", "failed": "#f87171", "stopped": "#7d8b9c"}
WORDS = {"he": {"queued": "בתור", "running": "עובד", "done": "סיים", "failed": "נכשל", "stopped": "נעצר",
                "main": "ראשי", "merge": "איחוד", "after": "ממתין ל: {x}"},
         "en": {"queued": "queued", "running": "working", "done": "done", "failed": "failed", "stopped": "stopped",
                "main": "Main", "merge": "Merge", "after": "waits for {x}"}}


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def flow_svg(agents, lang="he", width=280):
    """The work as a small flow chart: main -> each agent -> merge, every node coloured by its state; in Hebrew it
    runs right to left. Plain SVG 1.1 (the tab runs in the IE11 engine)."""
    w = WORDS.get(lang, WORDS["he"])
    rtl = lang == "he"

    def X(x):                                  # mirror for right-to-left
        return width - x if rtl else x

    def box(x, wd):                            # left edge of a box that spans x .. x + wd before mirroring
        return width - x - wd if rtl else x
    n = max(1, len(agents))
    row, top = 26, 8
    h = top * 2 + n * row
    mid = top + n * row / 2
    xm, xa, xg = 6, width * 0.30, width - 62
    aw = xg - xa - 18
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{h:.0f}" '
             f'viewBox="0 0 {width} {h:.0f}">']
    done = bool(agents) and all(a["state"] in ("done", "failed", "stopped") for a in agents)
    font = 'font-family="Segoe UI, Arial" text-anchor="middle"'
    for i, a in enumerate(agents):
        y = top + i * row + row / 2
        col = COLORS.get(a["state"], "#5d6b7c")
        parts.append(f'<path d="M{X(xm + 52):.1f},{mid:.1f} C{X(xa - 20):.1f},{mid:.1f} {X(xm + 60):.1f},{y:.1f} '
                     f'{X(xa):.1f},{y:.1f}" stroke="{col}" stroke-width="1.5" fill="none" opacity="0.8"/>')
        parts.append(f'<path d="M{X(xa + aw):.1f},{y:.1f} C{X(xg - 10):.1f},{y:.1f} {X(xa + aw + 10):.1f},{mid:.1f} '
                     f'{X(xg):.1f},{mid:.1f}" stroke="{col}" stroke-width="1.5" fill="none" opacity="0.5"/>')
        parts.append(f'<rect x="{box(xa, aw):.1f}" y="{y - 10:.1f}" width="{aw:.0f}" height="20" rx="5" '
                     f'fill="#141b24" stroke="{col}" stroke-width="1.5"/>')
        label = a["name"] if len(a["name"]) <= 16 else a["name"][:15] + "…"
        parts.append(f'<text x="{X(xa + aw / 2):.1f}" y="{y + 4:.1f}" font-size="10" fill="#d7e0ea" {font}>'
                     f'{_esc(label)}</text>')
    parts.append(f'<rect x="{box(xm, 52):.1f}" y="{mid - 11:.1f}" width="52" height="22" rx="6" fill="#0f1a24" '
                 f'stroke="#38c8f0" stroke-width="1.5"/>')
    parts.append(f'<text x="{X(xm + 26):.1f}" y="{mid + 4:.1f}" font-size="10" fill="#38c8f0" {font}>'
                 f'{_esc(w["main"])}</text>')
    gcol = "#34d399" if done else "#5d6b7c"
    parts.append(f'<rect x="{box(xg, 56):.1f}" y="{mid - 11:.1f}" width="56" height="22" rx="6" fill="#0f1a24" '
                 f'stroke="{gcol}" stroke-width="1.5"/>')
    parts.append(f'<text x="{X(xg + 28):.1f}" y="{mid + 4:.1f}" font-size="10" fill="{gcol}" {font}>'
                 f'{_esc(w["merge"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def agent_card(a, lang="he"):
    """One agent in the strip: a coloured dot, the name, what it does right now, and its picture when it has one."""
    w = WORDS.get(lang, WORDS["he"])
    col = COLORS.get(a["state"], "#5d6b7c")
    now = a["step"] if a["state"] == "running" and a["step"] else w.get(a["state"], a["state"])
    if a["state"] == "queued" and a.get("after"):
        now = w["after"].format(x=", ".join(a["after"]))
    pulse = " pulse" if a["state"] == "running" else ""
    img = ""
    if a.get("images"):
        img = f'<img class="ath" src="file:///{_esc(a["images"][-1].replace(chr(92), "/"))}">'
    secs = (f' · {a["s"]:.0f} ' + ("שנ'" if lang == "he" else "s")) if a.get("s") else ""
    if a.get("tokens"):                     # live while it runs; the ceiling is AGENT_TOKENS
        secs += f" · {a['tokens'] // 1000}K"
    return (f'<div class="ag {a["state"]}" onclick="act(\'agent:{a["id"]}\')">{img}'
            f'<span class="dot2{pulse}" style="background:{col}"></span>'
            f'<span class="an">{_esc(a["name"])}</span>'
            f'<div class="ast">{_esc(now)}{secs}</div></div>')


RECIPE_ONLY = re.compile(r"recipe", re.I)
ASSEMBLY = re.compile(r"\.sldasm|\bassembl|\bmate", re.I)


def pick_model(task, model, default):
    """The model an agent runs on. A task that builds parts from recipes and assembles nothing gets haiku when the
    plan names none (2026-12-10 vise: the plan said 'recipe', the agent lines named no model, and both agents ran
    on the default - the same tokens at about 3x the price). An explicit `model:` always wins."""
    if model:
        return model
    if RECIPE_ONLY.search(task or "") and not ASSEMBLY.search(task or ""):
        return "haiku"
    return default


GATE_FIRST = ("(First, if a build plan names these parts: one `gate --plan PLAN` call measures them all at no token "
              "cost - fix only its fail rows, each in one script, and never re-measure what passed. An agent that "
              "stopped short left its files in its folder: go on from them. If the fixes look longer than ~10 tool "
              "calls, do one and offer the user a new chat for the rest.)")


def results_message(agents, lang="he"):
    """What the main Claude is told when the batch has finished: each agent's report, its pictures and questions."""
    head = "הסוכנים סיימו. בדוק כל תוצאה במדידה, אחד אותן והשב לי:" if lang == "he" else \
        "The agents have finished. Check each result with a measurement, bring them together and report to me:"
    lines = [head, GATE_FIRST]
    for a in agents:
        state = "stopped short, needs the user" if a["state"] == "done" and a.get("need") else a["state"]
        task = a["task"] if len(a["task"]) <= TASK_ECHO else a["task"][:TASK_ECHO].rstrip() + " ..."
        lines.append(f"\n## {a['name']} ({state}, {a['s']:.0f} s, {a.get('tokens', 0) // 1000}k tokens)\n"
                     f"task: {task}\n{a['text'] or '-'}")
        for p in a["images"]:
            lines.append(f"image: {p}")
        if a["need"]:
            lines.append(f"NEEDS THE USER: {a['need']}")
    return "\n".join(lines)
