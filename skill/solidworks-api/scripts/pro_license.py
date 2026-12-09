"""Claude x SolidWorks Pro: activate a key on this PC, check the subscription, connect the Pro tools.

    python pro_license.py activate SWP-XXXX-XXXX-XXXX-XXXX
    python pro_license.py status            # online check, falls back to the cached offline token
    python pro_license.py deactivate        # frees this PC's slot (a key works on 2 PCs)
    python pro_license.py banner            # one line for Claude at the start of a conversation (3 s max)
    python pro_license.py buy you@mail.com  # keyless: ask Pro for THIS PC, pay with that email, it turns on by itself
    python pro_license.py claim             # look once whether the payment arrived (the tab polls this)
    python pro_license.py apply-update      # the user's OK: a downloaded, verified Pro update replaces the old one

Keyless activation: the customer never sees a key. `buy` (or the tab's "Upgrade to Pro") registers this PC with the
email the customer pays with; the payment binds the licence to the PC and the key arrives here only (never printed).
The PC id is tied to Windows (MachineGuid): a copied config file does not carry Pro to another PC.
Stdlib only. Stores the key in %APPDATA%\\claude-solidworks\\pro.json (or ~/.config/claude-solidworks); on Windows
the key is encrypted there with DPAPI (only this Windows user on this PC can read it back).
The Pro bundle is only written to disk when its Ed25519 signature checks out against BUNDLE_PUBKEY (once set).
A company policy (policy.py, %ProgramData%) can turn the licence server off completely, or keep the PC name private.
Activation registers the Pro MCP server with Claude Code (`claude mcp add ... swpro`), so the Pro tools
appear in Claude's tool list. They run on the Pro server and stop working when the subscription ends.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import policy

SERVER = os.environ.get("SWPRO_URL", "https://swpro.yanirbh3.workers.dev").rstrip("/")
PLANS_URL = "https://github.com/YanirBarHazan/claude-solidworks-pro/blob/main/PLANS.md"
PAY_URL = f"{SERVER}/pay"            # the server redirects to the current payment page (Grow)
SKILL_DIR = Path(__file__).resolve().parent.parent
PRO_DIR = SKILL_DIR / "pro"          # Pro bundle, downloaded for an active subscription only
# Cloudflare refuses the default "Python-urllib/x" agent (error 1010, live check): send our own
try:
    _VER = (SKILL_DIR / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    _VER = "0"
USER_AGENT = f"claude-solidworks/{_VER} (+{PLANS_URL})"
# Ed25519 public key (hex, 32 bytes) of the publisher's bundle-signing key. Empty = the server does not sign yet:
# the bundle is accepted unsigned (the old behaviour). Once set, an unsigned or altered bundle is refused.
BUNDLE_PUBKEY = os.environ.get("SWPRO_BUNDLE_PUBKEY", "")
FREE_MAX_AGENTS = 3                  # parallel agents in the Claude tab; Pro: up to agents.MAX_LIMIT


def _config_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    return Path(base) / "claude-solidworks" / "pro.json"


def machine_hash() -> str:
    """This Windows installation (MachineGuid), hashed; elsewhere the host name + MAC. Never sent in the clear."""
    guid = ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
            guid = winreg.QueryValueEx(k, "MachineGuid")[0]
    except (ImportError, OSError):
        guid = f"{platform.node()}|{uuid.getnode()}"
    return hashlib.sha256(f"swpro|{guid}".encode()).hexdigest()[:32]


def _dpapi(data: bytes, protect: bool) -> bytes | None:
    """Windows DPAPI (CryptProtectData / CryptUnprotectData), current user scope. None off Windows or on failure."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        buf = ctypes.create_string_buffer(data, len(data))
        src, out = BLOB(len(data), buf), BLOB()
        entropy = b"claude-solidworks-pro"
        ebuf = ctypes.create_string_buffer(entropy, len(entropy))
        ent = BLOB(len(entropy), ebuf)
        fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
        if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):  # UI_FORBIDDEN
            return None
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)
    except Exception:
        return None


def protect_key(key: str) -> dict:
    """What pro.json stores for the key: DPAPI-encrypted on Windows, plain elsewhere."""
    enc = _dpapi(key.encode(), True)
    return {"key_dpapi": base64.b64encode(enc).decode()} if enc else {"key": key}


def unprotect_key(cfg: dict) -> str | None:
    if cfg.get("key_dpapi"):
        raw = _dpapi(base64.b64decode(cfg["key_dpapi"]), False)
        return raw.decode() if raw else None
    return cfg.get("key")


def load() -> dict:
    try:
        cfg = json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if cfg.get("key_dpapi"):
        key = unprotect_key(cfg)
        cfg.pop("key_dpapi", None)
        if key:
            cfg["key"] = key
    m = machine_hash()
    if cfg.get("machine") and cfg["machine"] != m:    # the file came from another PC: nothing of it counts here
        cfg = {"machine": m}
        remove_bundle()
    cfg.setdefault("machine", m)
    return cfg


def save(cfg: dict) -> None:
    p = _config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    out = {k: v for k, v in cfg.items() if k != "key"}
    if cfg.get("key"):
        out.update(protect_key(cfg["key"]))
    p.write_text(json.dumps(out, indent=2), encoding="utf-8")


def device_name() -> str | None:
    """The Windows computer name, shown to the customer / support next to the PC slot; None under a policy."""
    return platform.node() if policy.allowed("send_device_name") else None


class PolicyOff(OSError):
    """The company policy turned the licence server off (policy.json "pro": false)."""


def device_id(cfg: dict) -> str:
    """Kept when this PC already has one (registered on the server); new PCs get the machine-bound id."""
    if not cfg.get("device_id"):
        cfg["device_id"] = "m-" + (cfg.get("machine") or machine_hash())
    return cfg["device_id"]


def claim_start(email: str, timeout: float = 10) -> dict:
    """Ask Pro for THIS PC with the email the customer pays with. -> {'ok', 'status', 'pay_url'} (no secret)."""
    cfg = load()
    status, r = _post("/v1/claim/start", {"email": email, "device_id": device_id(cfg), "device_name": device_name()},
                      timeout=timeout)
    if r.get("ok"):
        cfg.update(claim=r["claim"], claim_email=email.strip().lower(), claim_at=int(time.time()))
        save(cfg)
        if r.get("status") == "ready":                 # paid before asking: pick it up now
            return {**claim_poll(timeout=timeout), "pay_url": r.get("pay_url")}
    return {"ok": bool(r.get("ok")), "status": r.get("status") or r.get("error"), "pay_url": r.get("pay_url")}


def claim_poll(timeout: float = 10) -> dict:
    """Did the payment arrive? On 'done' the key and token are saved here (never printed) and Pro features fetched."""
    cfg = load()
    if not cfg.get("claim"):
        return {"ok": True, "status": "none"}
    status, r = _post("/v1/claim/poll", {"claim": cfg["claim"], "device_id": device_id(cfg),
                                         "device_name": device_name()}, timeout=timeout)
    st = r.get("status") or r.get("error")
    if st == "done" and r.get("key"):
        cfg["key"], cfg["token"] = r["key"], r.get("token")
        cfg["last_state"] = r.get("state")
        for k in ("claim", "claim_at"):
            cfg.pop(k, None)
        save(cfg)
        try:
            sync_bundle(cfg)
        except (urllib.error.URLError, OSError):
            pass
        return {"ok": True, "status": "done", "plan": r.get("plan"), "paid_until": r.get("paid_until")}
    if st in ("expired", "unknown_claim", "done"):     # nothing more will come for this claim
        for k in ("claim", "claim_at"):
            cfg.pop(k, None)
        save(cfg)
    return {"ok": bool(r.get("ok")), "status": st}


def buy(email: str, wait_min: int = 30) -> int:
    r = claim_start(email)
    if r.get("status") == "done":
        print("Pro is active on this PC.")
        return 0
    if not r.get("ok"):
        print({"invalid_email": "That email does not look right.", "too_many": "Too many tries - wait an hour."}
              .get(r.get("status"), f"Could not start: {r.get('status')}"))
        return 1
    print(f"Pay with {email.strip().lower()} here: {r['pay_url']}")
    print("Pro turns on here by itself once the payment arrives (this window waits up to "
          f"{wait_min} min; or it happens at the next start).")
    t = time.time()
    while time.time() - t < wait_min * 60:
        time.sleep(10)
        try:
            p = claim_poll()
        except (urllib.error.URLError, OSError):
            continue
        if p["status"] == "done":
            print(f"Pro is active on this PC (paid until {str(p.get('paid_until'))[:10]}).")
            return 0
        if p["status"] not in ("pending", "ready"):
            print(f"Stopped: {p['status']}")
            return 1
    return 2


def _post(path: str, body: dict, timeout: float = 10) -> tuple[int, dict]:  # noqa: D401
    if not policy.allowed("pro"):
        raise PolicyOff("licence server turned off by company policy")
    req = urllib.request.Request(SERVER + path, data=json.dumps(body).encode(), headers={"content-type": "application/json", "user-agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"error": f"http_{e.code}"}


def _token_payload(token: str | None) -> dict | None:
    """Reads the offline token's payload (expiry). The server signs it; this side only reads the date."""
    try:
        body = token.split(".")[0]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        return None


def cached_pro(cfg: dict | None = None) -> bool:
    """Pro by the cached signed token only (no network). The token lasts at most ~1 month (capped at the grace end), so access ends a few days
    after the subscription does even with no connection. Used by the Pro modules and the tab."""
    cfg = cfg if cfg is not None else load()
    payload = _token_payload(cfg.get("token")) if cfg.get("key") else None
    return bool(payload and payload.get("exp", 0) / 1000 > time.time())


def max_agents_limit() -> int:
    """How many background agents the tab may run at once: 3 free, up to 8 with Pro."""
    try:
        import agents
        return agents.MAX_LIMIT if cached_pro() else FREE_MAX_AGENTS
    except Exception:
        return FREE_MAX_AGENTS


def _bundle_damaged() -> bool:
    """A bundle written before the newline fix (CR CR LF line ends): download it again."""
    try:
        return any(b"\r\r\n" in f.read_bytes() for f in PRO_DIR.rglob("*.py"))
    except OSError:
        return True


PENDING_DIR = PRO_DIR.with_name("pro.pending")   # a verified newer bundle, waiting for the user's OK


def remove_bundle() -> None:
    shutil.rmtree(PRO_DIR, ignore_errors=True)
    shutil.rmtree(PENDING_DIR, ignore_errors=True)


def _write_bundle(folder: Path, files: dict) -> None:
    shutil.rmtree(folder, ignore_errors=True)
    for rel, text in files.items():
        dest = (folder / rel).resolve()
        if folder.resolve() not in dest.parents:       # never write outside the bundle folder
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        # newline="": the server sends CRLF and text mode made it CR CR LF, which breaks every backslash line
        # continuation (2026-12-08: pro/drawing_read.py did not compile on Windows)
        dest.write_text(text.replace("\r\n", "\n"), encoding="utf-8", newline="")


def _files_of(folder: Path) -> dict:
    out = {}
    if folder.is_dir():
        for p in folder.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts:
                out[p.relative_to(folder).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def pending_update(cfg: dict | None = None) -> dict | None:
    """A Pro update downloaded and verified but not applied: {'version', 'changed': [...], 'added', 'removed'}."""
    cfg = cfg if cfg is not None else load()
    if not cfg.get("bundle_pending") or not (PENDING_DIR / "PRO.md").exists():
        return None
    old, new = _files_of(PRO_DIR), _files_of(PENDING_DIR)
    return {"version": cfg["bundle_pending"],
            "changed": sorted(k for k in new if k in old and new[k] != old[k]),
            "added": sorted(k for k in new if k not in old), "removed": sorted(k for k in old if k not in new)}


def apply_pending(cfg: dict | None = None) -> str:
    """The user said yes: the waiting Pro bundle replaces the installed one. -> 'updated' | 'none'."""
    cfg = cfg if cfg is not None else load()
    if not pending_update(cfg):
        return "none"
    shutil.rmtree(PRO_DIR, ignore_errors=True)
    PENDING_DIR.rename(PRO_DIR)
    cfg["bundle_version"] = cfg.pop("bundle_pending")
    save(cfg)
    return "updated"


def bundle_problem(r: dict, pubkey: str | None = None) -> str | None:
    """None when the bundle may be written: its manifest is signed by BUNDLE_PUBKEY and every file matches it.
    Without a configured key the bundle is accepted as before (the server does not sign yet)."""
    pubkey = BUNDLE_PUBKEY if pubkey is None else pubkey
    if not pubkey:
        return None
    import ed25519_verify
    manifest, sig = r.get("manifest"), r.get("sig")
    if not manifest or not sig:
        return "bundle_unsigned"
    try:
        ok = ed25519_verify.verify(bytes.fromhex(pubkey), manifest.encode("utf-8"), base64.b64decode(sig))
        m = json.loads(manifest)
    except (ValueError, TypeError):
        return "bundle_bad_signature"
    if not ok:
        return "bundle_bad_signature"
    files = r.get("files") or {}
    if m.get("version") != r.get("version") or set(m.get("files", {})) != set(files):
        return "bundle_mismatch"
    for rel, text in files.items():
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != m["files"][rel]:
            return "bundle_mismatch"
    return None


def sync_bundle(cfg: dict, timeout: float = 20) -> str:
    """Pro code changes on this PC only with the user's OK. The first install (the user just bought Pro) and a repair
    of a damaged copy are written at once -> 'updated'. A newer version is downloaded, verified and kept aside in
    pro.pending -> 'pending'; the tab asks, and apply_pending() puts it in place. 'current' / an error otherwise."""
    installed = (PRO_DIR / "PRO.md").exists() and not _bundle_damaged()
    have = cfg.get("bundle_version") if installed else None
    if installed and cfg.get("bundle_pending") and (PENDING_DIR / "PRO.md").exists():
        have = cfg["bundle_pending"]                   # already waiting: nothing more to fetch unless it changed again
    status, r = _post("/v1/bundle", {"key": cfg["key"], "device_id": device_id(cfg), "have": have},
                      timeout=timeout)
    if status != 200:
        if status in (402, 403, 404):
            remove_bundle()
        return r.get("error") or f"http_{status}"
    if r.get("current"):
        return "pending" if have and have == cfg.get("bundle_pending") else "current"
    why = bundle_problem(r)
    if why:
        return why                                     # keep what is installed; write nothing that was not signed
    if installed:                                      # a newer version: set aside until the user says yes
        _write_bundle(PENDING_DIR, r["files"])
        cfg["bundle_pending"] = r["version"]
        save(cfg)
        return "pending"
    tmp = PRO_DIR.with_name("pro.new")
    _write_bundle(tmp, r["files"])
    remove_bundle()
    tmp.rename(PRO_DIR)
    cfg["bundle_version"] = r["version"]
    cfg.pop("bundle_pending", None)
    save(cfg)
    return "updated"


def check(cfg: dict | None = None, timeout: float = 10) -> dict:
    """Current Pro state for this PC: {'pro': bool, 'state': ..., 'source': 'online'|'offline'|'none'}."""
    cfg = cfg if cfg is not None else load()
    if not cfg.get("key"):
        return {"pro": False, "state": "no_key", "source": "none", "upgrade_url": PLANS_URL}
    try:
        status, r = _post("/v1/check", {"key": cfg["key"], "device_id": device_id(cfg), "device_name": device_name()},
                          timeout=timeout)
    except (urllib.error.URLError, OSError):
        payload = _token_payload(cfg.get("token"))
        ok = bool(payload and payload.get("exp", 0) / 1000 > time.time())
        return {"pro": ok, "state": "offline" if ok else "offline_expired", "source": "offline",
                "valid_until": time.strftime("%Y-%m-%d", time.localtime(payload["exp"] / 1000)) if payload else None}
    r.setdefault("pro", False)
    r["source"] = "online"
    if r.get("token"):
        cfg["token"] = r["token"]
    elif not r["pro"]:
        cfg.pop("token", None)
        remove_bundle()
    cfg["last_state"] = r.get("state") or r.get("error")
    save(cfg)
    return r


def _register_mcp(cfg: dict) -> str:
    args = ["mcp", "add", "--transport", "http", "--scope", "user", "swpro", SERVER + "/mcp",
            "--header", f"Authorization: Bearer {cfg['key']}", "--header", f"X-Device-Id: {device_id(cfg)}"]
    claude = shutil.which("claude")
    if not claude:
        return "Claude Code not found on PATH. Run this once it is installed:\n  claude " + " ".join(
            f'"{a}"' if " " in a else a for a in args)
    subprocess.run([claude, "mcp", "remove", "--scope", "user", "swpro"], capture_output=True)
    done = subprocess.run([claude, *args], capture_output=True, text=True)
    return "Pro tools connected to Claude Code (restart Claude to load them)." if done.returncode == 0 else done.stderr.strip()


def activate(key: str) -> int:
    cfg = load()
    cfg["key"] = key.strip().upper()
    r = check(cfg)
    if not r.get("ok"):
        msg = {"invalid_key": "Key not recognised. Check it, or contact support.",
               "device_limit": f"This key is already active on {r.get('max_devices', 2)} PCs. Run 'deactivate' on one of them first."}
        print(msg.get(r.get("error"), f"Activation failed: {r.get('error') or r.get('state')}"))
        if r.get("error") == "invalid_key":
            cfg.pop("key", None)
            save(cfg)
        return 1
    save(cfg)
    try:
        print("Pro features:", sync_bundle(cfg))
    except (urllib.error.URLError, OSError) as e:
        print("Pro features not downloaded yet (they will be at the next start):", e)
    print(f"Activated: {r.get('plan', 'pro').title()}, state {r['state']}, paid until {str(r.get('paid_until', ''))[:10]}.")
    print(_register_mcp(cfg))
    return 0


def deactivate() -> int:
    cfg = load()
    if cfg.get("key"):
        try:
            _post("/v1/release", {"key": cfg["key"], "device_id": device_id(cfg)})
        except (urllib.error.URLError, OSError):
            print("Server not reachable; removed locally only.")
    claude = shutil.which("claude")
    if claude:
        subprocess.run([claude, "mcp", "remove", "--scope", "user", "swpro"], capture_output=True)
    for k in ("key", "token", "last_state", "bundle_version", "bundle_pending"):
        cfg.pop(k, None)
    remove_bundle()
    save(cfg)
    print("Pro removed from this PC.")
    return 0


PRO_PITCH = ("Pro: sheet metal, DXF drawing -> flat part, exploded views, stress analysis, manufacturing package, "
             "weekly reports, up to 8 parallel agents")


def banner(timeout: float = 3) -> str:
    """One line for Claude to read at the start of every conversation (SKILL.md Step 0). Never raises, never slow:
    online check with a short timeout, cached token otherwise; refreshes the Pro bundle when it changed."""
    if not policy.allowed("pro"):
        return "PRO: off (company policy). Do not offer Pro or upgrades."
    try:
        cfg = load()
        if not cfg.get("key") and cfg.get("claim"):
            try:
                if claim_poll(timeout=timeout)["status"] == "done":
                    cfg = load()
            except (urllib.error.URLError, OSError):
                pass
        if not cfg.get("key"):
            waiting = " Waiting for the payment of " + cfg["claim_email"] + "." if cfg.get("claim") else ""
            return f"PRO: not active.{waiting} {PRO_PITCH}. Buy: {PAY_URL} Plans: {PLANS_URL}"
        r = check(cfg, timeout=timeout)
        if r.get("pro"):
            note = ""
            if r.get("source") == "online":
                try:
                    st = sync_bundle(cfg, timeout=15)
                    note = (", a Pro update is waiting for the user's OK in the tab (never apply it yourself)"
                            if st == "pending" else f", features {st}")
                except (urllib.error.URLError, OSError):
                    note = ", features not refreshed (offline)"
            if r.get("state") == "grace":
                note += f"; PAYMENT MISSED - Pro stops on {str(r.get('grace_until'))[:10]}, renew: {PLANS_URL}"
            have = "pro/PRO.md" if (PRO_DIR / "PRO.md").exists() else "bundle missing - run pro_license.py status online"
            return f"PRO: active ({r.get('plan', 'pro')}, {r.get('state')}{note}). Read {have} before a Pro task."
        return f"PRO: not active ({r.get('state') or r.get('error')}). {PRO_PITCH}. Renew: {PAY_URL} Plans: {PLANS_URL}"
    except Exception as e:  # the banner must never break the start of a session
        return f"PRO: unknown ({type(e).__name__}). Plans: {PLANS_URL}"


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "activate":
        return activate(argv[1])
    if argv[:1] == ["deactivate"]:
        return deactivate()
    if len(argv) >= 2 and argv[0] == "buy":
        return buy(argv[1])
    if argv[:1] == ["apply-update"]:                  # the user's OK for a waiting Pro update (the tab asks)
        print(apply_pending())
        return 0
    if argv[:1] == ["claim"]:
        print(claim_poll()["status"])
        return 0
    if argv[:1] == ["banner"]:
        print(banner())
        return 0
    if argv[:1] in (["status"], []):
        r = check()
        if r["pro"]:
            extra = f", grace until {r['grace_until'][:10]} - renew to keep Pro" if r.get("state") == "grace" else ""
            print(f"Pro: active ({r.get('state')}, {r['source']}{extra}).")
        else:
            print(f"Pro: not active ({r.get('state') or r.get('error')}). Plans: {PLANS_URL}")
        return 0 if r["pro"] else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
