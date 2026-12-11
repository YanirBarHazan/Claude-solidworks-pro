"""Client of the warm SolidWorks worker (swpanel_worker.py). Standard library only: starts in ~50 ms.

    python swx.py card [--full] [--doc PATH]
    python swx.py info [--full] [--doc PATH]
    python swx.py set BOX_H=10 HOLE_D=12 [--selected] [--doc PATH]
    python swx.py fillet 2 [--edges selected|x|y|z] [--name N] [--var V]
    python swx.py save [--doc PATH]
    python swx.py snapshot [--doc PATH] [--out X.png] [--view iso|front|top|right]
    python swx.py run my_script.py [--background] [--timeout S]
    python swx.py run - --name NAME <<'PY'   the script on stdin: saved as <save folder>/scripts/NAME.py and run
    python swx.py asm_check [--interference] [--motion DRIVER:FOLLOWER=RATIO,...] [--travel PART:AXIS:MIN:MAX] [--full] [--doc PATH]   held, mate errors, motion, travel
    python swx.py comp NAME [--full] [--doc PATH]          one component: origin, axes, box, mates, cylinder axes
    python swx.py mate KIND COMP@x,y,z COMP#Plane [--dist MM] [--align aligned|anti|closest] [--flip]   one mate, checked
    python swx.py move NAME --to x,y,z | --by dx,dy,dz [--rot z:90]   move / turn a free component
    python swx.py measure COMP@x,y,z COMP@x,y,z          distance / angle
    python swx.py unmate MATE_NAME                       delete one mate
    python swx.py gate --plan PLAN.json [--only NAME] [--lang he|en]   acceptance gate of a build plan (no tokens)
    python swx.py release_check [--quick] [--props A,B] [--out DIR] [--lang he|en] [--doc PATH]   pre-release card
    python swx.py bom [--out FILE.xlsx] [--props A,B] [--lang he|en] [--doc PATH]   BOM of an assembly to Excel
    python swx.py close --under DIR   close the hidden, saved documents under DIR (a finished agent's parts)
    python swx.py status            what runs now, for how long, its last step (answers at once, also while busy)
    python swx.py cancel            stop the running script at its next step; the worker stays up
    python swx.py ping
--doc PATH works on that document without making it the active one (background agents).
A `run` is stopped by `cancel`, by its timeout (default 600 s) or when this client is stopped (Ctrl+C, a killed
process): the worker notices the closed connection. Its result then says `stopped` and what the script left.
The commands and their arguments: contracts/worker_commands.json (checked here before sending).
SWX_PRIORITY=low (set by the tab for its background agents): the worker serves the user's waiting commands first.
Prints JSON; exit code 1 when the command failed. A script's own print() output is cut to its head and tail
(whole text in last_run.txt; --full shows all).
"""
import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract  # noqa: E402

PANEL = os.path.join(os.path.expanduser("~"), ".solidworks-api", "swpanel")
BUSY_WAIT = 90          # seconds a busy worker may keep a caller waiting before it counts as not running
START_WAIT = 60         # a cold worker connects to SolidWorks and loads the type library: often more than 25 s


def pid_alive(pid):
    """False only when the process is surely gone (worker.json left behind by a stopped worker): then a refused
    connection is not a busy worker, and waiting BUSY_WAIT for it only delays starting a new one."""
    if not pid:
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return not (k.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259)   # 259 = STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def connect(port, wait=BUSY_WAIT):
    """The worker runs one command at a time; with several agents its queue of waiting connections can be full
    for a while. A refused connection is retried for `wait` seconds before the worker counts as not running."""
    if not port:
        return None
    t0, delay = time.time(), 0.2
    while True:
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=5)
        except (ConnectionRefusedError, socket.timeout, TimeoutError):
            if time.time() - t0 >= wait:
                return None
            time.sleep(delay)
            delay = min(delay * 2, 3.0)
        except OSError:
            return None


def call(cmd, args):
    try:
        contract.check(cmd, args)
    except contract.ContractError as e:
        return {"ok": False, "result": str(e)}
    w = None
    for _ in range(100):          # the tab may be starting the worker right now
        try:
            with open(os.path.join(PANEL, "worker.json")) as f:
                w = json.load(f)
            break
        except (OSError, ValueError):
            # only while the tab is starting the worker (it writes worker.starting first)
            if cmd == "ping" or not os.path.exists(os.path.join(PANEL, "worker.starting")):
                break
            time.sleep(0.2)
    if w is None:
        return {"ok": False, "result": "worker not running: " + _no_worker_hint()}
    s = connect(w.get("port"), BUSY_WAIT if pid_alive(w.get("pid")) else 0)
    if s is None:
        return {"ok": False, "result": "worker not running: " + _no_worker_hint()}
    with s:
        s.settimeout(None)
        if cmd == "run":                 # the worker runs in another folder: send the script's full path
            args = list(args)
            i = 0
            while i < len(args):
                if args[i] in ("--timeout", "--doc"):
                    i += 2
                elif args[i].startswith("--"):
                    i += 1
                else:
                    args[i] = os.path.abspath(args[i])
                    break
        for opt in ("--doc", "--under"):
            if opt in args[:-1]:
                i = args.index(opt)
                args = args[:i + 1] + [os.path.abspath(args[i + 1])] + args[i + 2:]
        req = {"token": w["token"], "cmd": cmd, "args": args}
        if os.environ.get("SWX_PRIORITY") == "low":     # background agents: the user's own requests go first
            req["prio"] = 1
        s.sendall((json.dumps(req) + "\n").encode("utf-8"))
        data = b""
        try:
            while not data.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError:
            data = b""
    if not data.strip():     # the worker ended mid-command (the tab's watchdog restarts a stuck one)
        return {"ok": False, "result": "worker restarted while this command ran (it was stuck or ended): check "
                                       "what the command left (card / info), then try again once"}
    return json.loads(data.decode("utf-8"))


DOC_COMMANDS = {k for k, v in contract.COMMANDS.items() if any(a["name"] == "--doc" for a in v["args"])}


def bind_job(cmd, args, environ=None):
    """The tab binds each request to the document that was active when the user sent it (SWX_JOB = a small json
    file it rewrites per request). A command without --doc then works on THAT document, not on whatever the user
    clicked meanwhile - they can go on working in another document without Claude following them there."""
    env = os.environ if environ is None else environ
    if cmd not in DOC_COMMANDS or "--doc" in args or not env.get("SWX_JOB") or env.get("SWX_PRIORITY") == "low":
        return list(args)
    try:
        with open(env["SWX_JOB"], encoding="utf-8") as f:
            path = (json.load(f) or {}).get("doc") or ""
    except (OSError, ValueError):
        return list(args)
    if not path or not os.path.isfile(path):         # an unsaved new document has no path: the active one, as before
        return list(args)
    return list(args) + ["--doc", path]


PRINT_HEAD, PRINT_TAIL = 600, 1400      # chars of a script's own output shown; the rest goes to last_run.txt


def trim_printed(text, full=False, keep=os.path.join(PANEL, "last_run.txt")):
    """A script's print() output, short: every char shown here is re-read by every later step of the chat (the
    logs: up to 6000 chars per run). Head and tail are shown, the whole text is kept in last_run.txt."""
    text = (text or "").rstrip()
    if full or len(text) <= PRINT_HEAD + PRINT_TAIL + 200:
        return text
    try:
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        with open(keep, "w", encoding="utf-8") as f:
            f.write(text)
        where = f"whole output: {keep}"
    except OSError:
        where = "rerun with --full for all of it"
    cut = len(text) - PRINT_HEAD - PRINT_TAIL
    return f"{text[:PRINT_HEAD]}\n[... {cut} chars cut - {where}; Grep it for one value]\n{text[-PRINT_TAIL:]}"


def script_from_stdin(argv, stdin=None, folder=None):
    """`swx.py run - [--name NAME] <<'PY' ... PY`: the script comes on stdin, is saved under
    <save folder>/scripts/NAME.py (kept: Edit it for the next try) and that path is run. Saves the separate
    Write step before each run - one round trip of the whole chat less."""
    argv = list(argv)
    name = "snippet"
    if "--name" in argv:
        i = argv.index("--name")
        name = argv[i + 1] if i + 1 < len(argv) else name
        del argv[i:i + 2]
    name = "".join(ch for ch in name if ch.isalnum() or ch in "-_")[:60] or "snippet"
    src = (stdin or sys.stdin).read()
    if folder is None:
        try:
            with open(os.path.join(PANEL, "settings.json"), encoding="utf-8") as f:
                base = json.load(f).get("save_dir")
        except (OSError, ValueError):
            base = None
        folder = os.path.join(base or os.getcwd(), "scripts")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name + ".py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    argv[argv.index("-")] = path
    return argv


def _no_worker_hint():
    st = sw_state()
    return SW_HINT[st] if st in SW_HINT else "the Claude tab starts it (or run swpanel_worker.py)"


def sw_state():
    """Is there a SolidWorks to talk to? -> "ok" | "not running" | "unreachable".
    "unreachable": SLDWORKS.exe runs but is not registered for automation - seen after a crash in a script or a
    dropped connection (2026-12-08: the window stays open, every client fails with 'Operation unavailable').
    Only a restart of SolidWorks fixes it; waiting does not."""
    try:
        import pythoncom
        pythoncom.GetActiveObject("SldWorks.Application")
        return "ok"
    except ImportError:
        return "ok"                     # no pywin32 here: let the worker find out
    except Exception:
        pass
    import subprocess
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/NH"], capture_output=True,
                             text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return "not running"
    return "unreachable" if "sldworks.exe" in out.lower() else "not running"


SW_HINT = {"not running": "SolidWorks is not open: open it first",
           "unreachable": "SolidWorks is open but does not accept connections (it lost its automation link, "
                          "usually after a crash): save your work, close SolidWorks and open it again"}


def ensure_worker(timeout=START_WAIT):
    """Start the warm worker when none answers (the Claude tab normally starts it). -> True when it answers.
    Returns at once (False) when there is no SolidWorks it could connect to: see sw_state() / why_no_worker()."""
    if call("ping", []).get("ok"):
        return True
    if sw_state() != "ok":
        return False
    import subprocess
    import time
    here = os.path.dirname(os.path.abspath(__file__))
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([pyw if os.path.exists(pyw) else sys.executable, os.path.join(here, "swpanel_worker.py")],
                     creationflags=flags)
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.5)
        if call("ping", []).get("ok"):
            return True
    return False


def why_no_worker():
    """One line for the user when the worker does not answer."""
    return SW_HINT.get(sw_state(), "the worker did not start: see ~/.solidworks-api/swpanel/taskpane.log")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    argv = sys.argv[2:]
    if sys.argv[1] == "run":
        argv = [a for a in argv if a != "--full"]     # display only: the whole print() output here
        if "-" in argv:                              # the script on stdin: written and run in ONE step
            argv = script_from_stdin(argv)
    r = call(sys.argv[1], bind_job(sys.argv[1], argv))
    sys.stdout.reconfigure(encoding="utf-8")
    if r.get("printed"):
        print(trim_printed(r["printed"], "--full" in sys.argv))
    if r.get("result") is not None or not r.get("ok"):
        import brief
        print(brief.dumps(r.get("result"), 10 ** 6 if "--full" in sys.argv else brief.LIST_MAX))
    print(f"[{'ok' if r.get('ok') else 'FAILED'} {r.get('s', 0)} s]")
    sys.exit(0 if r.get("ok") else 1)
