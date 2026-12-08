"""Company policy: what an IT department can switch off on every PC, without editing the skill.

The file is %ProgramData%\\ClaudeSolidWorks\\policy.json. Only an administrator can write under %ProgramData%
by default, so a user cannot loosen it; the skill only reads it. Any key may be left out (the default applies).

    {
      "update_check": false,        # never ask GitHub for a newer version (IT rolls out pinned versions)
      "pro": false,                 # no licence server at all: no Pro, no "Upgrade" card, no network from the tab
      "send_device_name": false,    # licence checks send only the hashed PC id, not the Windows computer name
      "claude_nonessential_traffic": false,  # Claude Code started by the tab sends no usage metrics, error
                                             # reports, surveys or /feedback (CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC)
      "test_hooks": false,          # (default) the tab ignores inject.json, the local test hook
      "usage_ping": false           # the opt-in anonymous weekly usage count stays off, whatever the user chose
    }

Environment variables override nothing here on purpose: a policy is a company decision, not a user setting.
Developers can point SWPOLICY_FILE at another file for tests.
"""
import json
import os

DEFAULTS = {"update_check": True, "pro": True, "send_device_name": True, "claude_nonessential_traffic": True,
            "test_hooks": False, "usage_ping": True}


def path():
    if os.environ.get("SWPOLICY_FILE"):
        return os.environ["SWPOLICY_FILE"]
    base = os.environ.get("ProgramData") or os.environ.get("PROGRAMDATA") or "/etc"
    return os.path.join(base, "ClaudeSolidWorks", "policy.json")


def load():
    """Defaults, overridden by the policy file's known keys (unknown keys and wrong types are ignored)."""
    out = dict(DEFAULTS)
    try:
        with open(path(), encoding="utf-8-sig") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return out
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in DEFAULTS and isinstance(v, bool):
                out[k] = v
    return out


def allowed(key):
    return bool(load().get(key, DEFAULTS.get(key)))
