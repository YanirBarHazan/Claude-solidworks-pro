"""Claude x SolidWorks Pro: activate a key on this PC, check the subscription, connect the Pro tools.

    python pro_license.py activate SWP-XXXX-XXXX-XXXX-XXXX
    python pro_license.py status            # online check, falls back to the cached offline token
    python pro_license.py deactivate        # frees this PC's slot (a key works on 2 PCs)
    python pro_license.py banner            # one line for Claude at the start of a conversation (3 s max)

Stdlib only. Stores the key in %APPDATA%\\claude-solidworks\\pro.json (or ~/.config/claude-solidworks).
Activation registers the Pro MCP server with Claude Code (`claude mcp add ... swpro`), so the Pro tools
appear in Claude's tool list. They run on the Pro server and stop working when the subscription ends.
"""
from __future__ import annotations

import base64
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
FREE_MAX_AGENTS = 3                  # parallel agents in the Claude tab; Pro: up to agents.MAX_LIMIT


def _config_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    return Path(base) / "claude-solidworks" / "pro.json"


def load() -> dict:
    try:
        return json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(cfg: dict) -> None:
    p = _config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def device_id(cfg: dict) -> str:
    if not cfg.get("device_id"):
        cfg["device_id"] = str(uuid.uuid4())
    return cfg["device_id"]


def _post(path: str, body: dict, timeout: float = 10) -> tuple[int, dict]:  # noqa: D401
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


def remove_bundle() -> None:
    shutil.rmtree(PRO_DIR, ignore_errors=True)


def sync_bundle(cfg: dict, timeout: float = 20) -> str:
    """Downloads the Pro bundle when the server has a newer one. Returns 'updated' / 'current' / an error."""
    status, r = _post("/v1/bundle", {"key": cfg["key"], "device_id": device_id(cfg), "have": cfg.get("bundle_version") if (PRO_DIR / "PRO.md").exists() else None},
                      timeout=timeout)
    if status != 200:
        if status in (402, 403, 404):
            remove_bundle()
        return r.get("error") or f"http_{status}"
    if r.get("current"):
        return "current"
    tmp = PRO_DIR.with_name("pro.new")
    shutil.rmtree(tmp, ignore_errors=True)
    for rel, text in r["files"].items():
        dest = (tmp / rel).resolve()
        if tmp.resolve() not in dest.parents:          # never write outside the bundle folder
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    remove_bundle()
    tmp.rename(PRO_DIR)
    cfg["bundle_version"] = r["version"]
    save(cfg)
    return "updated"


def check(cfg: dict | None = None, timeout: float = 10) -> dict:
    """Current Pro state for this PC: {'pro': bool, 'state': ..., 'source': 'online'|'offline'|'none'}."""
    cfg = cfg if cfg is not None else load()
    if not cfg.get("key"):
        return {"pro": False, "state": "no_key", "source": "none", "upgrade_url": PLANS_URL}
    try:
        status, r = _post("/v1/check", {"key": cfg["key"], "device_id": device_id(cfg), "device_name": platform.node()},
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
    for k in ("key", "token", "last_state", "bundle_version"):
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
    try:
        cfg = load()
        if not cfg.get("key"):
            return f"PRO: not active. {PRO_PITCH}. Buy: {PAY_URL} Plans: {PLANS_URL}"
        r = check(cfg, timeout=timeout)
        if r.get("pro"):
            note = ""
            if r.get("source") == "online":
                try:
                    note = f", features {sync_bundle(cfg, timeout=15)}"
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
