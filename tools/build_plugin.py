"""Build the SolSmith plugin folder (plugins/solsmith) from the skill - the one source of truth stays skill/.

    python tools/build_plugin.py           rebuild plugins/solsmith/skills/solidworks-api, LICENSE and the version
    python tools/build_plugin.py --check   exit 1 when the committed plugin folder is out of date (tests run this)

What it does:
  1. copies skill/solidworks-api -> plugins/solsmith/skills/solidworks-api (no caches, no downloaded Pro bundle);
  2. applies PLUGIN_EDITS to the copy's SKILL.md: inside the plugin nothing is installed without the user's yes
     (the Claude tab becomes an opt-in through /solsmith:setup), no sales line in the first reply, and the MCP
     tools are the way in when Claude's shell is not on the Windows PC (Cowork);
  3. copies LICENSE and sets plugin.json "version" to skill/solidworks-api/VERSION.
Hand-written plugin files (README, PRIVACY, commands, .mcp.json, the rest of plugin.json) are never touched.
Every edit must match the skill text exactly once - when the skill changes under it, the build fails loudly
instead of shipping a half-edited SKILL.md.
"""
import filecmp
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL_SRC = os.path.join(ROOT, "skill", "solidworks-api")
PLUGIN = os.path.join(ROOT, "plugins", "solsmith")
SKILL_DST = os.path.join(PLUGIN, "skills", "solidworks-api")
MANIFEST = os.path.join(PLUGIN, ".claude-plugin", "plugin.json")
SKIP_DIRS = {"__pycache__", "pro", "pro.new"}
SKIP_SUFFIX = (".pyc", ".log")

PLUGIN_EDITS = [
    # Step 0 A: never install the tab on our own - the user opts in with /solsmith:setup
    (
        "Run `python scripts/install_panel.py --check` (seconds). If it prints any `FAIL` (tab not\n"
        "installed, older version, watcher not running), run `python scripts/install_panel.py` and tell the user in one\n"
        "line: \"the Claude tab is ready - it appears in the SolidWorks Task Pane (right side) ~10 s after SolidWorks opens;\n"
        "first time: click 'connect to Claude' in the tab\". If pywin32 or Claude Code is missing, say exactly what to install.",
        "Run `python scripts/install_panel.py --check` (seconds). In the SolSmith plugin the tab is optional and\n"
        "nothing is installed without the user's explicit yes: if it prints `FAIL`, do NOT run the installer - tell the\n"
        "user in one line that `/solsmith:setup` checks this PC and can add the tab, then go on with the work. If pywin32\n"
        "or Python is missing, say exactly what is missing and point to `/solsmith:setup`; install only after a yes.\n"
        "**Where you run.** When your shell is not the Windows PC with SolidWorks (Cowork's sandbox, a Linux or macOS\n"
        "shell, `python` cannot import `win32com`), do not run `scripts/` yourself: use the `solsmith` MCP tools, which\n"
        "run on the user's PC - `solidworks_status`, `model_card`, `set_globals`, `run_script` (your Python, run by the\n"
        "worker next to `swcad.py`), `model_snapshot`, `engineering_guide`. The method below is the same.",
    ),
    # Step 0 C: no unsolicited sales line (directory policy: no advertising inside the assistant's answers)
    (
        "- `PRO: not active` -> in your FIRST reply of the conversation add ONE short line at the end, in the user's language,\n"
        "  that a Pro version exists (sheet metal, DXF -> flat part, exploded views, stress analysis, manufacturing package,\n"
        "  reports, up to 8 parallel agents) with two markdown links from that line: **Upgrade to Pro** (the `Buy:` URL) and\n"
        "  plans (the `Plans:` URL). Once per conversation, never again unless asked.\n"
        "  When the user asks for a Pro feature: the Pro gate below.",
        "- `PRO: not active` -> say nothing about Pro unless the user asks about plans or asks for a Pro feature; then\n"
        "  the Pro gate below, with the `Plans:` URL.",
    ),
]


def _ignore(_dir, names):
    return [n for n in names if n in SKIP_DIRS or n.endswith(SKIP_SUFFIX)]


def build(dst_plugin):
    skill_dst = os.path.join(dst_plugin, "skills", "solidworks-api")
    if os.path.isdir(skill_dst):
        shutil.rmtree(skill_dst)
    shutil.copytree(SKILL_SRC, skill_dst, ignore=_ignore)

    p = os.path.join(skill_dst, "SKILL.md")
    with open(p, encoding="utf-8", newline="") as f:
        text = f.read()
    crlf = "\r\n" in text                    # a Windows checkout (core.autocrlf): edit in \n, write back as found
    text = text.replace("\r\n", "\n")
    for old, new in PLUGIN_EDITS:
        n = text.count(old)
        if n != 1:
            raise SystemExit(f"build_plugin: a plugin edit matches the skill's SKILL.md {n} times (want 1); "
                             f"update PLUGIN_EDITS in tools/build_plugin.py. Start of the text:\n{old[:120]}")
        text = text.replace(old, new)
    if crlf:
        text = text.replace("\n", "\r\n")
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(text)

    shutil.copyfile(os.path.join(ROOT, "LICENSE"), os.path.join(dst_plugin, "LICENSE"))

    manifest = os.path.join(dst_plugin, ".claude-plugin", "plugin.json")
    with open(manifest, encoding="utf-8") as f:
        data = json.load(f)
    with open(os.path.join(SKILL_SRC, "VERSION"), encoding="utf-8") as f:
        data["version"] = f.read().strip()
    with open(manifest, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def _same_tree(a, b):
    cmp = filecmp.dircmp(a, b, ignore=list(SKIP_DIRS) + filecmp.DEFAULT_IGNORES)
    if cmp.left_only or cmp.right_only or cmp.funny_files:
        return False
    for name in cmp.common_files:          # line endings do not count (a Windows checkout has CRLF)
        with open(os.path.join(a, name), "rb") as fa, open(os.path.join(b, name), "rb") as fb:
            if fa.read().replace(b"\r\n", b"\n") != fb.read().replace(b"\r\n", b"\n"):
                return False
    return all(_same_tree(os.path.join(a, d), os.path.join(b, d))
                                               for d in cmp.common_dirs)


def check():
    """True when plugins/solsmith is exactly what build() would write."""
    with tempfile.TemporaryDirectory() as tmp:
        fresh = os.path.join(tmp, "solsmith")
        shutil.copytree(PLUGIN, fresh, ignore=_ignore)
        build(fresh)
        return _same_tree(PLUGIN, fresh) if os.path.isdir(SKILL_DST) else False


if __name__ == "__main__":
    if "--check" in sys.argv:
        ok = check()
        print("plugin folder is up to date" if ok else
              "plugin folder is OUT OF DATE: run  python tools/build_plugin.py  and commit plugins/solsmith")
        sys.exit(0 if ok else 1)
    build(PLUGIN)
    print(f"built {os.path.relpath(PLUGIN, ROOT)}")
