"""Watchdog for the warm worker: notices a worker that is stuck or gone and brings a new one up, so background
agents and the user's own commands go on instead of all failing behind one stuck call.

The tab asks the worker's control thread for `status` every few seconds (no COM, answered at once also while a
command runs) and hands each answer to `Watchdog.check`. What it decides:
    ok          nothing to do
    restart     the worker is gone (process ended, port closed) while work still needs it: start a new one
    kill        a command is stuck inside ONE SolidWorks call: a stop was asked HANG_S ago and never landed, or a
                command that cannot be stopped has run for STUCK_S. The worker process is killed and a new one
                started; the stuck call's caller gets "worker restarted" and can try again
    sw_hung     SolidWorks itself does not respond (its window is "Not responding"): a new worker would hang on
                the same call, so nothing is killed - the user is told once (their unsaved work is in there)
    give_up     MAX_RESTARTS restarts within WINDOW_S: something is wrong that a restart does not fix; told once
SolidWorks is never closed or killed here: the user may have unsaved work in it.

Pure Python: tests/test_watchdog.py drives it with a fake clock and fake status answers."""
import time

HANG_S = 120        # a stop was asked this long ago and SolidWorks is still inside the same call
STUCK_S = 1800      # a command that cannot be stopped (set, save, snapshot, card): a big assembly's rebuild can
                    # take minutes, never half an hour
MAX_RESTARTS = 3    # within WINDOW_S; after that the watchdog stops trying and says so
WINDOW_S = 900
COOLDOWN_S = 30     # after a restart the new worker needs time to connect to SolidWorks (often 20 s)


class Watchdog:
    def __init__(self, clock=time.time, hang_s=HANG_S, stuck_s=STUCK_S, max_restarts=MAX_RESTARTS,
                 window_s=WINDOW_S, cooldown_s=COOLDOWN_S):
        self.clock = clock
        self.hang_s, self.stuck_s = hang_s, stuck_s
        self.max_restarts, self.window_s, self.cooldown_s = max_restarts, window_s, cooldown_s
        self.restarts = []          # times of our restarts
        self.told = set()           # what the user was already told ("sw_hung", "give_up")
        self.gone_since = None

    def check(self, status, needed, sw_hung=False):
        """status: the worker's `status` answer ({"ok", "result"}) or None when it did not answer at all.
        needed: is there work that needs a worker now (agents running, a chat turn in progress)?
        sw_hung: SolidWorks' window does not respond (a bool, or a callable asked only when a command is stuck).
        -> (action, why)."""
        now = self.clock()
        if self.restarts and now - self.restarts[-1] < self.cooldown_s:
            return "ok", "starting"
        answered = bool(status and status.get("ok"))
        if not answered:
            if not needed:
                self.gone_since = None
                return "ok", "idle"
            if self.gone_since is None:     # one missed answer can be a busy accept queue: look again first
                self.gone_since = now
                return "ok", "no answer yet"
            return self._restart(now, "restart", "the worker does not answer")
        self.gone_since = None
        r = status.get("result") or {}
        if not r.get("busy"):
            self.told.discard("sw_hung")
            return "ok", "idle"
        waited = r.get("stop_waiting_s")
        stuck = None
        if waited is not None and waited >= self.hang_s:
            stuck = f"{r.get('cmd')} did not stop {waited:.0f} s after it was asked to ({r.get('stop')})"
        elif not r.get("timeout_s") and (r.get("s") or 0) >= self.stuck_s:
            stuck = f"{r.get('cmd')} has run for {r.get('s'):.0f} s"
        if stuck is None:
            return "ok", "busy"
        if callable(sw_hung):           # asked only now: it lists processes and windows
            sw_hung = sw_hung()
        if sw_hung:
            return self._once(now, "sw_hung", "SolidWorks does not respond: " + stuck)
        return self._restart(now, "kill", stuck)

    def _restart(self, now, action, why):
        self.restarts = [t for t in self.restarts if now - t < self.window_s]
        if len(self.restarts) >= self.max_restarts:
            return self._once(now, "give_up", f"{why}; {len(self.restarts)} restarts in "
                                              f"{self.window_s // 60} min did not help")
        self.restarts.append(now)
        self.gone_since = None
        self.told.discard("give_up")
        return action, why

    def _once(self, now, action, why):
        if action in self.told:
            return "ok", why
        self.told.add(action)
        return action, why


def sldworks_pids():
    """Process ids of SLDWORKS.exe (Windows tasklist); [] elsewhere or when it cannot tell."""
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return []
    pids = []
    for line in out.splitlines():
        cells = [c.strip('"') for c in line.split('","')]
        if len(cells) > 1 and cells[0].lower().startswith("sldworks") and cells[1].strip('"').isdigit():
            pids.append(int(cells[1].strip('"')))
    return pids


def sw_window_hung(pids=None):
    """True when a main window of SolidWorks is 'Not responding' (Windows IsHungAppWindow: it handled no message
    for 5 s). False elsewhere, or when it cannot tell - a wrong False only means the worker is restarted."""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
    except (ImportError, AttributeError):
        return False
    pids = set(sldworks_pids() if pids is None else pids)
    if not pids:
        return False
    hung = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if u.IsWindowVisible(hwnd) and u.GetWindow(hwnd, 4) == 0:      # a visible top-level window (no owner)
            p = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value in pids:
                hung.append(bool(u.IsHungAppWindow(hwnd)))
        return True
    try:
        u.EnumWindows(each, 0)
    except Exception:
        return False
    return any(hung)
