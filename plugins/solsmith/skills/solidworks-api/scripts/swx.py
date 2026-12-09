"""Client of the warm SolidWorks worker (swpanel_worker.py). Standard library only: starts in ~50 ms.

    python swx.py card [--full] [--doc PATH]
    python swx.py info [--full] [--doc PATH]
    python swx.py set BOX_H=10 HOLE_D=12 [--selected] [--doc PATH]
    python swx.py fillet 2 [--edges selected|x|y|z] [--name N] [--var V]
    python swx.py save [--doc PATH]
    python swx.py snapshot [--doc PATH] [--out X.png] [--view iso|front|top|right]
    python swx.py run my_script.py [--background] [--timeout S]
    python swx.py asm_check [--interference] [--full] [--doc PATH]   how the assembly is held, mate errors
    python swx.py components [--full]                 components by file / configuration, how each is held
    python swx.py mass                               mass, volume, centre of gravity; parts without material
    python swx.py measure --a PART-1 --b PART-2      clearance / distance / angle between named entities
    python swx.py verify [mass_kg=1.2 x=100 ...] [--tol 1]   rebuild errors, size, mass, loose sketches, expected values
    python swx.py drawing_check                      dangling / off-sheet dimensions, BOM against the assembly
    python swx.py export step|x_t|igs|stl|3mf|png|pdf|dxf|dwg [--out PATH] [--overwrite]
    python swx.py rebuild                            force rebuild, time and errors
    python swx.py component_state --set suppress|resolve|hide|show|fix|float --name "BOLT*"
    python swx.py feature_state --set suppress|unsuppress|rename --name F [--to NEW]
    python swx.py property [NAME=VALUE ...] [--config C]   list or set custom properties
    python swx.py material "AISI 304" [--db DB]      apply a material, mass before / after
    python swx.py insert_component FILE [--at X,Y,Z] [--config C] [--fix]
    python swx.py mate --type coincident|concentric|parallel|perpendicular|tangent|distance|angle --a E1 --b E2 [--value V] [--var G]
    python swx.py replace_component NEW_FILE --name PART-1 [--all] [--config C]
    python swx.py make_drawing MODEL [--out BASE] [--paper A3] [--formats pdf,dxf] [--no-dims] [--no-bom] [--section]
    python swx.py open FILE [--hidden]   open a document (active, or hidden)
    python swx.py close [--discard]   close; refused with unsaved changes unless --discard
    python swx.py save_as NEW_PATH [--copy] [--overwrite]   save under a new name, or a copy
    python swx.py configuration [--activate C] [--add C]   list / show / add configurations
    python swx.py component_config --name PART-1 --config C [--all]   the configuration a component uses
    python swx.py sheet [--scale 1:5]   drawing sheets: size, scale, projection, views
    python swx.py bom [--view V] [--balloons]   insert / check the BOM of an assembly drawing
    python swx.py chamfer D [--edges selected|x|y|z] [--angle 45] [--name N] [--var V]   chamfer, distance driven by a new global
    python swx.py undo [N]   undo the last N operations (only when the user chose it)
    python swx.py pattern_components PART-1[,PART-2] --axis x|y|z|AXIS --count N --spacing MM [--circular] [--axis2 A --count2 N --spacing2 MM] [--var P] | --modify PAT --count N   component pattern, globals
    python swx.py mirror_components PART-1[,PART-2] --plane PLANE   mirror components about a plane
    python swx.py sweep GLOBAL --from A --to B [--steps 5] [--a E1 --b E2] [--keep]   interference / errors per value
    python swx.py add_view projected|section|detail|model [--of VIEW] [--at X,Y] [--orientation *Isometric] [--scale 2:1]
    python swx.py dimension_view [--view VIEW] [--no-tidy]   model dimensions into views, tidied
    python swx.py hole M6 --at X,Y,Z[;X,Y,Z] [--type clearance|tap|drill] [--depth MM --var V]   Hole Wizard holes
    python swx.py status            what runs now, for how long, its last step (answers at once, also while busy)
    python swx.py cancel            stop the running script at its next step; the worker stays up
    python swx.py ping
--doc PATH (every command but fillet, run, make_drawing) works on that document without making it the
active one (background agents).
A `run` is stopped by `cancel`, by its timeout (default 600 s) or when this client is stopped (Ctrl+C, a killed
process): the worker notices the closed connection. Its result then says `stopped` and what the script left.
The commands and their arguments: contracts/worker_commands.json (checked here before sending).
SWX_PRIORITY=low (set by the tab for its background agents): the worker serves the user's waiting commands first.
Prints JSON; exit code 1 when the command failed.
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
                if args[i] == "--timeout":
                    i += 2
                elif args[i].startswith("--"):
                    i += 1
                else:
                    args[i] = os.path.abspath(args[i])
                    break
        if "--doc" in args[:-1]:
            i = args.index("--doc")
            args = args[:i + 1] + [os.path.abspath(args[i + 1])] + args[i + 2:]
        req = {"token": w["token"], "cmd": cmd, "args": args}
        if os.environ.get("SWX_PRIORITY") == "low":     # background agents: the user's own requests go first
            req["prio"] = 1
        s.sendall((json.dumps(req) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            try:
                chunk = s.recv(65536)
            except ConnectionResetError:
                break                   # the answer, if it came whole, is still in data
            if not chunk:
                break
            data += chunk
    if not data.endswith(b"\n"):
        return {"ok": False, "result": f"the worker closed the connection before answering {cmd}: check `status`; "
                                       "a changing command may or may not have run"}
    return json.loads(data.decode("utf-8"))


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
    r = call(sys.argv[1], sys.argv[2:])
    sys.stdout.reconfigure(encoding="utf-8")
    if r.get("printed"):
        print(r["printed"].rstrip())
    if r.get("result") is not None or not r.get("ok"):
        print(json.dumps(r.get("result"), ensure_ascii=False, separators=(",", ":")) if not isinstance(r.get("result"), str)
              else r["result"])
    print(f"[{'ok' if r.get('ok') else 'FAILED'} {r.get('s', 0)} s]")
    sys.exit(0 if r.get("ok") else 1)
