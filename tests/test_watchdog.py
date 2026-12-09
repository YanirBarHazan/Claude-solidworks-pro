"""The worker's watchdog: restart a gone worker only when work needs it, kill one stuck inside a SolidWorks call,
never touch SolidWorks itself, and stop trying (saying so once) when restarts do not help."""
import watchdog as wd


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def busy(**kw):
    return {"ok": True, "result": dict({"busy": True, "cmd": "run", "s": 10}, **kw)}


IDLE = {"ok": True, "result": {"busy": False}}


def test_idle_or_busy_is_left_alone():
    w = wd.Watchdog(clock=Clock())
    assert w.check(IDLE, needed=True)[0] == "ok"
    assert w.check(busy(s=500, timeout_s=600), needed=True)[0] == "ok"
    assert w.check(None, needed=False)[0] == "ok"            # no worker and nothing needs one


def test_a_gone_worker_is_restarted_after_a_second_look():
    c = Clock()
    w = wd.Watchdog(clock=c)
    assert w.check(None, needed=True)[0] == "ok"
    c.t += 5
    assert w.check(None, needed=True)[0] == "restart"
    c.t += 5                                                   # the new one is starting: give it time
    assert w.check(None, needed=True) == ("ok", "starting")


def test_a_stop_that_never_lands_kills_the_worker():
    w = wd.Watchdog(clock=Clock())
    assert w.check(busy(stop="timeout", stop_waiting_s=60), needed=True)[0] == "ok"
    act, why = w.check(busy(stop="timeout", stop_waiting_s=130), needed=True)
    assert act == "kill" and "did not stop" in why


def test_a_command_that_cannot_be_stopped_is_killed_only_after_a_long_time():
    c = Clock()
    w = wd.Watchdog(clock=c)
    assert w.check(busy(cmd="set", s=600), needed=False)[0] == "ok"
    assert w.check(busy(cmd="set", s=wd.STUCK_S + 1), needed=False)[0] == "kill"


def test_a_hung_solidworks_is_reported_once_and_nothing_is_killed():
    w = wd.Watchdog(clock=Clock())
    stuck = busy(stop="user", stop_waiting_s=300)
    asked = []
    assert w.check(stuck, True, sw_hung=lambda: asked.append(1) or True)[0] == "sw_hung"
    assert w.check(stuck, True, sw_hung=True)[0] == "ok"
    assert w.check(busy(), True, sw_hung=lambda: asked.append(1) or True)[0] == "ok"
    assert asked == [1]                                       # windows are looked at only when a call is stuck


def test_gives_up_after_too_many_restarts_and_says_it_once():
    c = Clock()
    w = wd.Watchdog(clock=c)
    stuck = busy(stop="timeout", stop_waiting_s=500)
    acts = []
    for _ in range(6):
        acts.append(w.check(stuck, True)[0])
        c.t += wd.COOLDOWN_S + 1
    assert acts[:3] == ["kill"] * 3 and acts[3] == "give_up" and acts[4:] == ["ok", "ok"]
    c.t += wd.WINDOW_S
    assert w.check(stuck, True)[0] == "kill"                  # a new window: it tries again
