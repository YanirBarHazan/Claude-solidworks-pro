"""Background agents: at most N at once, the rest queued; steps in words; results, pictures and questions handed
back; stop; and the flow chart / cards the tab draws. Fake processes stand in for Claude Code."""
import json
import queue
import threading
import time

import agents as ag
import panel_steps as ps


class FakeProc:
    """Streams the given events, but only after `gate` is set - so a test can hold agents 'running'."""
    def __init__(self, events, gate):
        self.events, self.gate, self.killed, self.pid = events, gate, False, 1

    @property
    def stdout(self):
        self.gate.wait(5)
        for e in self.events:
            if self.killed:
                return
            yield json.dumps(e) + "\n"

    def poll(self):
        return None

    def kill(self):
        self.killed = True
        self.gate.set()


def run_events(text, ok=True):
    return [{"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "python swx.py run b.py --background"}}]}},
            {"type": "result", "is_error": not ok, "result": text, "usage": {"output_tokens": 10}}]


def drain(q, until, timeout=5):
    seen, t0 = [], time.time()
    while time.time() - t0 < timeout:
        try:
            k, p = q.get(timeout=0.1)
        except queue.Empty:
            continue
        seen.append((k, p))
        if until(k, p):
            break
    return seen


def test_only_max_parallel_run_and_the_queue_follows():
    q, gates, started = queue.Queue(), {}, []

    def launch(a):
        started.append(a.name)
        gates[a.name] = threading.Event()
        return FakeProc(run_events(f"{a.name} built. [[IMAGE C:/w/{a.name}.png]]"), gates[a.name])
    m = ag.AgentManager(launch, q, max_parallel=2, lang="en")
    for n in ("base", "lid", "hinge", "clip"):
        m.add(n, f"build the {n}")
    assert started == ["base", "lid"] and len(m.running()) == 2
    assert [a.state for a in m.agents] == ["running", "running", "queued", "queued"]
    gates["base"].set()
    drain(q, lambda k, p: k == "agent" and p["name"] == "base" and p["state"] == "done")
    time.sleep(0.1)
    assert started == ["base", "lid", "hinge"]                       # a slot freed -> the next one starts
    for n in ("lid", "hinge"):
        gates[n].set()
    time.sleep(0.3)
    gates["clip"].set()
    seen = drain(q, lambda k, p: k == "agents_done")
    done = [p for k, p in seen if k == "agents_done"][0]
    assert [a["state"] for a in done] == ["done"] * 4
    assert done[0]["images"] == ["C:/w/base.png"] and "[[IMAGE" not in done[0]["text"]
    assert done[0]["steps"] == ["Working in SolidWorks"]


def test_failure_need_and_report():
    q, gate = queue.Queue(), threading.Event()
    gate.set()
    m = ag.AgentManager(lambda a: FakeProc(run_events("Missing the pipe size. [[NEED]] Pipe diameter?", ok=False),
                                           gate), q, lang="en")
    m.add("bracket", "build it")
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    a = done[0]
    assert a["state"] == "failed" and a["need"] == "Pipe diameter?" and "[[NEED]]" not in a["text"]
    msg = ag.results_message(done, "en")
    assert "NEEDS THE USER: Pipe diameter?" in msg and "## bracket (failed" in msg


def test_launch_error_is_a_failed_agent_not_a_crash():
    q = queue.Queue()

    def boom(a):
        raise OSError("claude.exe not found")
    m = ag.AgentManager(boom, q)
    m.add("x", "y")
    assert m.agents[0].state == "failed" and "not found" in m.agents[0].text


def test_stop_all():
    q, gates = queue.Queue(), {}

    def launch(a):
        gates[a.name] = threading.Event()
        return FakeProc(run_events("never"), gates[a.name])
    m = ag.AgentManager(launch, q, max_parallel=1)
    m.add("a", "t")
    m.add("b", "t")
    m.stop_all()
    assert [a.state for a in m.agents] == ["stopped", "stopped"] and not m.active()


def test_flow_and_cards_render():
    rows = [{"id": "a1", "name": "base plate", "state": "done", "step": "", "s": 41.2, "images": ["C:\\w\\b.png"]},
            {"id": "a2", "name": "hinge", "state": "running", "step": "Working in SolidWorks", "s": 12, "images": []},
            {"id": "a3", "name": "a very long agent name here", "state": "queued", "step": "", "s": 0, "images": []}]
    svg = ag.flow_svg(rows, "he")
    assert svg.startswith("<svg") and svg.count("<rect") == 5 and "ראשי" in svg and "איחוד" in svg
    assert "#34d399" in svg and "#38c8f0" in svg and "…" in svg
    card = ag.agent_card(rows[1], "en")
    assert "Working in SolidWorks" in card and "pulse" in card and "act('agent:a2')" in card
    assert 'src="file:///C:/w/b.png"' in ag.agent_card(rows[0], "en")
    assert "<script" not in ag.agent_card(dict(rows[2], name="<script>x</script>"), "en")


def test_reply_markers_for_agents_and_images():
    text, items = ps.parse_agents("Splitting it:\n[[AGENT base]] Build a 120x80x6 plate\n[[AGENT lid]] Build the lid")
    assert text == "Splitting it:" and items == [("base", "Build a 120x80x6 plate", {"after": [], "model": None, "manager": False}),
                                                 ("lid", "Build the lid", {"after": [], "model": None, "manager": False})]
    _, items = ps.parse_agents("[[AGENT frame | after: base, lid | model: Haiku]] Assemble\n"
                               "[[AGENT x | model=gpt]] y")
    assert items == [("frame", "Assemble", {"after": ["base", "lid"], "model": "haiku", "manager": False}),
                     ("x", "y", {"after": [], "model": None, "manager": False})]
    t, imgs = ps.parse_images('Done.\n[[IMAGE "C:/out/a.png"]]')
    assert t == "Done." and imgs == ["C:/out/a.png"]


class DiedProc(FakeProc):
    """A process that ends without a result event (killed, crashed)."""
    def __init__(self):
        super().__init__([], threading.Event())
        self.gate.set()


def test_an_agent_cut_by_a_fault_goes_on_once_and_its_documents_are_closed():
    q, tries, finished = queue.Queue(), [], []

    def launch(a):
        tries.append((a.name, a.attempt, a.fault))
        gate = threading.Event()
        gate.set()
        if a.attempt == 1:
            return FakeProc(run_events("worker restarted while this command ran", ok=False), gate)
        return FakeProc(run_events("built from the saved base"), gate)
    m = ag.AgentManager(launch, q, lang="en", retry_delay=0, on_finish=lambda a: finished.append(a.state))
    m.add("base", "build it")
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    assert [t[1] for t in tries] == [1, 2] and tries[1][2] == "worker restarted"
    assert done[0]["state"] == "done" and done[0]["attempt"] == 2
    assert finished == ["done"]                    # closed once, at the very end - not after the cut attempt


def test_a_dead_process_is_retried_but_only_once():
    q, tries = queue.Queue(), []

    def launch(a):
        tries.append(a.attempt)
        return DiedProc()
    m = ag.AgentManager(launch, q, retry_delay=0)
    m.add("x", "y")
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    assert tries == [1, 2] and done[0]["state"] == "failed"


def test_its_own_failure_is_not_retried():
    q, tries = queue.Queue(), []

    def launch(a):
        tries.append(a.attempt)
        gate = threading.Event()
        gate.set()
        return FakeProc(run_events("the fillet is larger than the wall", ok=False), gate)
    m = ag.AgentManager(launch, q, retry_delay=0)
    m.add("x", "y")
    drain(q, lambda k, p: k == "agents_done")
    assert tries == [1]


def test_a_retry_waits_its_delay_and_stop_all_cancels_it():
    q = queue.Queue()
    m = ag.AgentManager(lambda a: DiedProc(), q, retry_delay=30)
    m.add("x", "y")
    drain(q, lambda k, p: k == "agent" and p["state"] == "queued" and p["attempt"] == 2)
    assert m.agents[0].state == "queued" and m.active() and not m.running()
    m.stop_all()
    assert m.agents[0].state == "stopped" and not m.active()


def test_fault_words():
    for t in ["worker restarted while this command ran", "API Error: 529 overloaded", "API Error: 429",
              "(-2147023174, 'The RPC server is unavailable.')", "stream error: [Errno 32]"]:
        assert ag.FAULT.search(t), t
    for t in ["SolidWorks is not open: open it first", "rebuild error in BASE", "API Error: 400 bad request"]:
        assert not ag.FAULT.search(t), t


def ok_launch(log=None):
    def launch(a):
        if log is not None:
            log.append((a.name, a.inputs))
        gate = threading.Event()
        gate.set()
        return FakeProc(run_events(f"{a.name} built"), gate)
    return launch


def test_an_agent_waits_for_the_ones_it_builds_on_and_gets_their_reports():
    q, log = queue.Queue(), []
    m = ag.AgentManager(ok_launch(log), q, max_parallel=4)
    m.add_batch([("frame", "assemble", {"after": ["base", "lid"]}), ("base", "b", {}), ("lid", "l", {})])
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    order = [n for n, _ in log]
    assert order.index("frame") == 2 and {d["state"] for d in done} == {"done"}
    assert "base built" in log[2][1] and "lid built" in log[2][1]


def test_when_a_part_fails_what_builds_on_it_does_not_start():
    q, started = queue.Queue(), []

    def launch(a):
        started.append(a.name)
        gate = threading.Event()
        gate.set()
        return FakeProc(run_events("wall too thin [[NEED]] which wall?", ok=False), gate)
    m = ag.AgentManager(launch, q)
    m.add_batch([("base", "b", {}), ("frame", "f", {"after": ["base"]}), ("top", "t", {"after": ["frame"]})])
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"]
    assert started == ["base"] and len(done) == 1
    assert [a["state"] for a in done[0]] == ["failed"] * 3 and "base did not finish" in done[0][1]["text"]


def test_a_cycle_or_an_unknown_name_never_hangs_the_batch():
    q = queue.Queue()
    m = ag.AgentManager(ok_launch(), q)
    m.add_batch([("a", "x", {"after": ["b"]}), ("b", "y", {"after": ["a"]}), ("c", "z", {"after": ["nobody"]})])
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    st = {a["name"]: a["state"] for a in done}
    assert st == {"a": "failed", "b": "failed", "c": "done"} and not m.active()


def test_tokens_and_the_report_show_them():
    assert ag.tokens({"input_tokens": 10, "cache_read_input_tokens": 5000, "output_tokens": 990}) == 6000
    msg = ag.results_message([{"name": "n", "state": "done", "s": 3, "task": "t", "text": "x", "images": [],
                               "need": None, "tokens": 6000}], "en")
    assert "6k tokens" in msg


def test_an_agent_that_stopped_with_a_need_holds_its_assembly():
    """2026-12-09: ring and carrier ended 'done' with [[NEED]] (nothing saved); the assembly started anyway."""
    q, gate = queue.Queue(), threading.Event()
    gate.set()
    started = []

    def launch(a):
        started.append(a.name)
        text = "Pattern failed twice. [[NEED]] how to make the holes?" if a.name == "ring" else "built"
        return FakeProc(run_events(text), gate)
    m = ag.AgentManager(launch, q, lang="en")
    m.add_batch([("ring", "build the ring " + "x" * 400, {}), ("asm", "assemble", {"after": ["ring"]})])
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    st = {a["name"]: a["state"] for a in done}
    assert started == ["ring"] and st["asm"] == "failed"
    msg = ag.results_message(done, "en")
    assert "## ring (stopped short, needs the user" in msg and "x" * 200 not in msg and " ..." in msg


def _costly(n_calls, per_call):
    ev = []
    for i in range(n_calls):
        ev.append({"type": "assistant", "message": {"id": f"m{i}", "usage": {"cache_read_input_tokens": per_call,
                                                                              "output_tokens": 100},
                   "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "python try.py"}}]}})
    ev.append({"type": "result", "is_error": False, "result": "all done", "usage": {"output_tokens": 1}})
    return ev


def test_agent_stopped_at_token_ceiling_holds_its_dependents():
    """2026-12-09: one agent read 1.65M tokens in trial runs. Past its ceiling it is stopped, reported like a
    [[NEED]] (what it saved stays), and the assembly after it does not start."""
    q, gate, started, procs = queue.Queue(), threading.Event(), [], {}

    def launch(a):
        started.append(a.name)
        procs[a.name] = FakeProc(_costly(30, 100_000) if a.name == "carrier" else run_events("ok"), gate)
        return procs[a.name]
    m = ag.AgentManager(launch, q, lang="en", max_tokens=1_000_000, max_calls=0)
    m.add_batch([("carrier", "build", {}), ("asm", "assemble", {"after": ["carrier"]})])
    gate.set()
    seen = drain(q, lambda k, p: k == "agents_done")
    done = {p["name"]: p for p in [p for k, p in seen if k == "agents_done"][0]}
    c = done["carrier"]
    assert procs["carrier"].killed and c["state"] == "done" and "ceiling" in c["need"]
    assert 1_000_000 < c["tokens"] < 1_300_000 and len(c["steps"]) == 10
    assert "asm" not in started and done["asm"]["state"] != "done"


def test_agent_stopped_at_tool_call_ceiling():
    q, gate = queue.Queue(), threading.Event()
    m = ag.AgentManager(lambda a: FakeProc(_costly(30, 10), gate), q, lang="en", max_tokens=0, max_calls=5)
    m.add("part", "build")
    gate.set()
    seen = drain(q, lambda k, p: k == "agents_done")
    a = [p for k, p in seen if k == "agents_done"][0][0]
    assert "6 tool calls of 5" in a["need"] and len(a["steps"]) == 6


def test_a_manager_hands_out_its_parts_and_what_waits_for_it_waits_for_its_assembly():
    q, log = queue.Queue(), []
    plan = ("Frame: two rails and a cross bar, rails 400 long.\n"
            "[[AGENT rail | model: haiku]] rail 400x20x20\n"
            "[[AGENT bar | after: rail]] cross bar between the rails\n"
            "[[THEN]] assemble rail x2 + bar, check interference")

    def launch(a):
        log.append((a.name, a.model, a.inputs))
        gate = threading.Event()
        gate.set()
        return FakeProc(run_events(plan if a.manager else f"{a.name} built"), gate)
    m = ag.AgentManager(launch, q, max_parallel=4)
    m.add_batch([("frame", "plan the frame", {"manager": True, "model": "sonnet"}),
                 ("top", "assemble the frame and the lid", {"after": ["frame"]})])
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    order = [n for n, _, _ in log]
    assert order == ["frame", "frame/rail", "frame/bar", "frame/assemble", "top"]
    assert log[1][1] == "haiku" and log[3][1] == "sonnet"            # a worker's model, the manager's for THEN
    assert "frame/rail built" in log[2][2] and "frame/bar built" in log[3][2] and "frame/assemble built" in log[4][2]
    st = {a["name"]: a for a in done}
    assert all(a["state"] == "done" for a in done) and st["frame/rail"]["parent"] == "frame"
    assert "[[AGENT" not in st["frame"]["text"] and "[[THEN]]" not in st["frame"]["text"]


def test_a_worker_cannot_be_a_manager_and_a_manager_without_parts_just_finishes():
    q = queue.Queue()

    def launch(a):
        gate = threading.Event()
        gate.set()
        text = "[[AGENT sub | manager]] x\n[[THEN]] y" if a.name == "m" else "only text"
        return FakeProc(run_events(text), gate)
    m = ag.AgentManager(launch, q)
    m.add_batch([("m", "plan", {"manager": True})])
    done = [p for k, p in drain(q, lambda k, p: k == "agents_done") if k == "agents_done"][0]
    st = {a["name"]: a for a in done}
    assert st["m/sub"]["manager"] is False and set(st) == {"m", "m/sub", "m/assemble"}


def test_new_chat_is_offered_when_each_call_rereads_a_long_chat():
    """2026-12-09: fix turns of 49 calls re-read ~47k-66k tokens per call; offered once past 80k per call or 4M."""
    assert ps.new_chat_due({"cache_read_input_tokens": 2_000_000, "input_tokens": 10}, 49, 2_000_000) is None
    assert ps.new_chat_due({"cache_read_input_tokens": 4_500_000}, 50, 4_500_000) == 90
    assert ps.new_chat_due({"cache_read_input_tokens": 200_000}, 10, 4_100_000) == 20
    assert "10" in ps.CARRY_PROMPT["he"] and "10 lines" in ps.CARRY_PROMPT["en"]


def test_agent_card_shows_live_tokens():
    a = {"id": "a1", "name": "ring", "state": "running", "step": "Working", "s": 30, "tokens": 340_500, "images": []}
    assert "340K" in ag.agent_card(a, "en")


def test_recipe_parts_run_on_haiku_unless_the_plan_names_a_model():
    """2026-12-10 vise: the plan said 'recipe', the agent lines named no model, both agents ran on sonnet."""
    import agents
    assert agents.pick_model("Build every part from a recipe JSON. (1) KNOB.SLDPRT ...", None, "sonnet") == "haiku"
    assert agents.pick_model("recipe parts, then VISE-FIXED.SLDASM with mates", None, "sonnet") == "sonnet"
    assert agents.pick_model("Build from a recipe", "opus", "sonnet") == "opus"
    assert agents.pick_model("a sheet metal bracket", None, "sonnet") == "sonnet"
