"""Stop, timeout and progress for the warm worker's commands. Standard library only (tested without SolidWorks).

The worker runs one command at a time on its main thread (COM lives there). A second thread answers `status` and
`cancel` while a command runs. Cancelling raises `Cancelled` inside the running script at its next Python step:
right after the SolidWorks call it is in returns (a single SolidWorks call cannot be cut in the middle). The worker
then cleans up and stays alive with its warm connection, instead of being killed.

    CTL = Control()                      one per worker
    CTL.begin(cmd, args, cancellable, timeout)   on the main thread, before the command
    CTL.end()                            after it, always (idempotent)
    CTL.cancel(reason)                   from any thread: "user", "timeout", "client gone"
    CTL.status()                         from any thread: what runs, for how long, its last step
    step("extrude BASE", i, n)           from scripts and the library: progress + a cancel point; a no-op
                                         outside the worker
"""
import ctypes
import threading
import time


class Cancelled(BaseException):
    """The running command was stopped (user, timeout, or the caller went away). A BaseException, so a script's
    `except Exception` cannot swallow it."""


def _inject(thread_id, exc):
    """Raise `exc` in another thread at its next Python step; exc=None clears one not delivered yet."""
    if not hasattr(ctypes, "pythonapi"):            # not CPython: only the cooperative step() check works
        return 0
    return ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread_id),
                                                      ctypes.py_object(exc) if exc is not None else None)


class Control:
    def __init__(self, clock=time.time):
        self._lock = threading.Lock()
        self._clock = clock
        self._job = None
        self._seq = 0
        self.last = None        # the last finished job's status (for `status` right after a cancel)

    # ---------- main thread ----------
    def begin(self, cmd, args=(), cancellable=False, timeout=None):
        with self._lock:
            self._seq += 1
            self._job = {"id": self._seq, "cmd": cmd, "args": list(args)[:6], "started": self._clock(),
                         "cancellable": cancellable, "thread": threading.get_ident(), "step": None,
                         "steps": 0, "requested": None, "injected": False, "delivered": False,
                         "timeout": timeout, "timer": None}
            if timeout and cancellable:
                t = threading.Timer(float(timeout), self.cancel, kwargs={"reason": "timeout", "job": self._seq})
                t.daemon = True
                self._job["timer"] = t
                t.start()
            return self._seq

    def end(self):
        """Disarm. Safe to call twice; clears a stop that was sent but not delivered yet, so it can never land in
        the worker's own code after the command."""
        with self._lock:
            j = self._job
            if j is None:
                return
            self._job = None
            if j["timer"] is not None:
                j["timer"].cancel()
            if j["injected"] and not j["delivered"]:
                _inject(j["thread"], None)
            self.last = self._view(j, done=True)

    def delivered(self):
        """The main thread caught Cancelled: the injected exception is spent."""
        with self._lock:
            if self._job is not None:
                self._job["delivered"] = True

    def step(self, text=None, i=None, n=None):
        """Progress from the running command + a cooperative cancel point."""
        with self._lock:
            j = self._job
            if j is None:
                return
            j["steps"] += 1
            if text is not None:
                j["step"] = {"text": str(text)[:200], "i": i, "n": n, "at": self._clock()}
            stop = j["requested"] is not None and j["cancellable"] and not j["delivered"]
            if stop:
                j["delivered"] = True
                if j["injected"]:                   # we raise it here: drop the async copy
                    _inject(j["thread"], None)
        if stop:
            raise Cancelled(j["requested"]["reason"])

    # ---------- any thread ----------
    def cancel(self, reason="user", job=None):
        """Ask the running command to stop. -> what happened, for the caller."""
        with self._lock:
            j = self._job
            if j is None or (job is not None and j["id"] != job):
                return {"cancelled": False, "why": "nothing running"}
            if not j["cancellable"]:
                return {"cancelled": False, "why": f"{j['cmd']} cannot be stopped (one short SolidWorks call)",
                        "running": self._view(j)}
            if j["requested"] is None:
                j["requested"] = {"reason": reason, "at": self._clock()}
                if j["thread"] != threading.get_ident() and _inject(j["thread"], Cancelled):
                    j["injected"] = True
            return {"cancelled": True, "reason": j["requested"]["reason"], "running": self._view(j)}

    def status(self):
        with self._lock:
            if self._job is None:
                return {"busy": False, "last": self.last}
            return {"busy": True, **self._view(self._job)}

    def _view(self, j, done=False):
        now = self._clock()
        v = {"id": j["id"], "cmd": j["cmd"], "args": j["args"], "s": round(now - j["started"], 1),
             "steps": j["steps"], "step": j["step"]["text"] if j["step"] else None}
        if j["step"] and j["step"]["n"]:
            v["of"] = [j["step"]["i"], j["step"]["n"]]
        if j["timeout"]:
            v["timeout_s"] = j["timeout"]
        if j["requested"]:
            v["stop"] = j["requested"]["reason"]
            if not done:     # asked but not stopped yet: SolidWorks is still inside one call
                v["stop_waiting_s"] = round(now - j["requested"]["at"], 1)
        if done:
            v["done"] = True
        return v


CTL = None      # the worker sets its Control here; step() is a no-op elsewhere (plain scripts, tests)


def step(text=None, i=None, n=None):
    """Report progress and let a stop request through. Call it between steps of a long script:
    `step("hole 3 of 12", 3, 12)`. Costs microseconds; does nothing outside the worker."""
    if CTL is not None:
        CTL.step(text, i, n)
