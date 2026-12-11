"""Is there a newer version? Asked by the Claude tab at start and once a day; the user decides in the tab.

    latest(fetch) -> {"version", "ref", "url", "notes"} or None    the newest published release (GitHub), or
                                                                   the VERSION on main when that is newer
    main_moved(installed, fetch) -> info or None                   an install from main: has the skill changed on
                                                                   main since the commit it was installed from?
                                                                   (a merge that forgot to raise VERSION is still
                                                                   offered - the logs: the new panel never was)
    newer(a, b) -> True when version a is newer than b             ("2.10.0" > "2.9.1")
    due(state, now) -> True when a check is due                    once a day, or after a "not now" day
    start_update(ref)                                              runs the installer for that release in its own
                                                                   window; it replaces the tab and starts the new one
Network: two public GET requests to GitHub, no account, nothing about the user is sent."""
import json
import os
import re
import subprocess
import time
import urllib.request

REPO = "YanirBarHazan/solsmith"
RELEASES = f"https://api.github.com/repos/{REPO}/releases/latest"
MAIN_VERSION = f"https://raw.githubusercontent.com/{REPO}/main/skill/solidworks-api/VERSION"
SKILL_COMMITS = f"https://api.github.com/repos/{REPO}/commits?path=skill/solidworks-api&sha=main&per_page=1"
COMPARE = f"https://api.github.com/repos/{REPO}/compare/{{base}}...{{head}}"
INSTALLED = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "INSTALLED_REF.json")
DAY = 24 * 3600


def _get(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "claude-solidworks-tab",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8")


def parse(v):
    m = re.match(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(v or ""))
    return tuple(int(x or 0) for x in m.groups()) if m else None


def newer(a, b):
    pa, pb = parse(a), parse(b)
    return bool(pa and pb and pa > pb)


def latest(fetch=_get):
    """The newest published release; the VERSION on main instead when it is newer (main moved on and no release
    was cut yet) or when there is no release."""
    rel = main = None
    try:
        r = json.loads(fetch(RELEASES))
        if parse(r.get("tag_name")) and not r.get("draft") and not r.get("prerelease"):
            rel = {"version": r["tag_name"].lstrip("v"), "ref": r["tag_name"], "url": r.get("html_url"),
                   "notes": (r.get("body") or "")[:1500]}
    except Exception:
        pass
    try:
        v = fetch(MAIN_VERSION).strip()
        if parse(v):
            main = {"version": v, "ref": "main", "url": f"https://github.com/{REPO}/tree/main/docs/changelog",
                    "notes": ""}
    except Exception:
        pass
    if rel and main and newer(main["version"], rel["version"]):
        return main
    return rel or main


def installed_ref(path=INSTALLED):
    """{"ref", "sha"} written by install.ps1 (the commit this copy came from), or {}."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def main_moved(installed, current, fetch=_get):
    """An install from main (not a pinned release): the newest commit that changed the skill, when the installed
    commit is behind it -> update info for ref "main", else None."""
    sha, ref = (installed or {}).get("sha"), (installed or {}).get("ref") or ""
    if not sha or (parse(ref) and ref.startswith("v")):         # a pinned release follows releases only
        return None
    try:
        c = json.loads(fetch(SKILL_COMMITS))[0]
        head = c["sha"]
        if head.startswith(sha) or sha.startswith(head):
            return None
        if json.loads(fetch(COMPARE.format(base=sha, head=head))).get("status") != "ahead":
            return None                                         # the install is newer, or the same skill
        date = ((c.get("commit") or {}).get("committer") or {}).get("date", "")[:10]
        return {"version": f"{current} ({date or head[:7]})", "ref": "main", "commit": head[:7],
                "url": f"https://github.com/{REPO}/compare/{sha[:7]}...{head[:7]}",
                "notes": ((c.get("commit") or {}).get("message") or "")[:300]}
    except Exception:
        return None


def summary(notes, n=4, width=140):
    """The first `n` points of the release notes as short plain lines, for the update card in the tab
    (markdown bold, links and headings dropped). The full notes and the code diff stay one click away."""
    out = []
    for line in str(notes or "").splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        if not re.match(r"^[-*•]\s+", t):
            continue
        t = re.sub(r"^[-*•]\s+", "", t)
        t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)          # [text](link) -> text
        t = t.replace("**", "").replace("`", "")
        out.append(t if len(t) <= width else t[:width - 1].rstrip() + "…")
        if len(out) == n:
            break
    return out


def compare_url(current, ref):
    """GitHub's view of every code change between the installed version and the offered one."""
    return f"https://github.com/{REPO}/compare/v{str(current).lstrip('v')}...{ref}"


def due(state, now=None):
    now = now or time.time()
    if now < state.get("snooze_until", 0):
        return False
    return "checked" not in state or now - state["checked"] >= DAY


def check(current, state_path, fetch=_get, now=None, force=False, installed=None):
    """-> info dict when a newer version is out (or, for an install from main, the skill changed on main since)
    and the user has not put it off; writes the check time."""
    try:
        state = json.load(open(state_path, encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not force and not due(state, now):
        return None
    info = latest(fetch)
    state["checked"] = now or time.time()
    state["latest"] = info and info["version"]
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    if info and newer(info["version"], current):
        return info
    return main_moved(installed_ref() if installed is None else installed, current, fetch)


def snooze(state_path, days=1, now=None):
    try:
        state = json.load(open(state_path, encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state["snooze_until"] = (now or time.time()) + days * DAY
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)


def update_command(ref):
    """The installer pinned to `ref`, as PowerShell runs it (the same line as the README's pinned install)."""
    if not re.match(r"^[\w.\-/]+$", ref):
        raise ValueError(f"bad ref {ref!r}")
    return (f"$env:SW_INSTALL_REF='{ref}'; Start-Sleep 3; "
            f"irm https://raw.githubusercontent.com/{REPO}/{ref}/install.ps1 | iex")


def start_update(ref):
    """Run the installer in its own window, detached: it stops this tab (which closes itself first), installs
    `ref`, and starts the new tab - it appears again in the Task Pane by itself."""
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(["powershell", "-NoProfile", "-NoExit", "-ExecutionPolicy", "Bypass", "-c", update_command(ref)],
                     creationflags=flags, close_fds=True)


def notes(fetch=_get, version_file=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                "VERSION")):
    """'What's new?' in one step (the logs: 25 steps searching for a changelog that did not ship): the installed
    version, the newest one, and the release notes of the installed version (or the newest when none)."""
    try:
        with open(version_file, encoding="utf-8") as f:
            mine = f.read().strip()
    except OSError:
        mine = "?"
    lines = [f"installed: {mine}"]
    new = None
    try:
        new = latest(fetch)
    except Exception:
        pass
    if new:
        lines.append(f"newest: {new['version']}" + (" (newer: the tab offers the update)"
                                                    if newer(new["version"], mine) else " (up to date)"))
    body = ""
    try:
        r = json.loads(fetch(f"https://api.github.com/repos/{REPO}/releases/tags/v{mine}"))
        body = r.get("body") or ""
    except Exception:
        body = (new or {}).get("notes") or ""
    lines.append("notes:\n" + (body.strip()[:2500] or f"none published - https://github.com/{REPO}/tree/main/docs/changelog"))
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["notes"]:
        sys.stdout.reconfigure(encoding="utf-8")
        print(notes())
    else:
        print("usage: python updater.py notes   installed version, newest version, what is new")
