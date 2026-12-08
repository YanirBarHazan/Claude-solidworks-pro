"""The SolSmith plugin folder (plugins/solsmith): in step with the skill, and inside the directory's limits
(https://claude.com/docs/plugins/pre-submission-checklist). `claude plugin validate ./plugins/solsmith` and the
developer portal's Validate run the full checks; these catch drift on every push."""
import importlib.util
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(ROOT, "plugins", "solsmith")
IMAGE = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")

spec = importlib.util.spec_from_file_location("build_plugin", os.path.join(ROOT, "tools", "build_plugin.py"))
build_plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_plugin)


def _files():
    for d, dirs, names in os.walk(PLUGIN):
        dirs[:] = [x for x in dirs if x not in build_plugin.SKIP_DIRS]
        for n in names:
            if not n.endswith(build_plugin.SKIP_SUFFIX):
                yield os.path.join(d, n)


def test_plugin_folder_matches_the_skill():
    assert build_plugin.check(), "run: python tools/build_plugin.py  and commit plugins/solsmith"


def test_plugin_skill_has_the_plugin_rules():
    with open(os.path.join(PLUGIN, "skills", "solidworks-api", "SKILL.md"), encoding="utf-8") as f:
        text = f.read()
    for _, new in build_plugin.PLUGIN_EDITS:
        assert new in text
    assert "run `python scripts/install_panel.py` and tell the user" not in text   # never installs on its own


def test_manifest():
    with open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        m = json.load(f)
    assert re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", m["name"])
    assert not re.search(r"claude|anthropic|solidworks", m["name"] + m["displayName"], re.I)   # own brand only
    with open(os.path.join(ROOT, "skill", "solidworks-api", "VERSION"), encoding="utf-8") as f:
        assert m["version"] == f.read().strip()
    for k in ("description", "author", "license", "privacyPolicyUrl", "supportUrl"):
        assert m.get(k), k
    assert os.path.isfile(os.path.join(PLUGIN, m["icon"]))


def test_mcp_server_points_inside_the_plugin():
    with open(os.path.join(PLUGIN, ".mcp.json"), encoding="utf-8") as f:
        servers = json.load(f)["mcpServers"]
    for s in servers.values():
        script = [a for a in s["args"] if a.startswith("${CLAUDE_PLUGIN_ROOT}/")]
        assert script, "start a file in the plugin with plain arguments"
        assert os.path.isfile(os.path.join(PLUGIN, script[0].split("/", 1)[1]))


def test_readme_and_license():
    with open(os.path.join(PLUGIN, "README.md"), encoding="utf-8") as f:
        prose = re.sub(r"```.*?```", "", f.read(), flags=re.S)
    assert len(prose.split()) >= 40
    assert os.path.isfile(os.path.join(PLUGIN, "LICENSE"))
    assert os.path.isfile(os.path.join(PLUGIN, "PRIVACY.md"))


def test_files_within_directory_limits():
    files = list(_files())
    assert len(files) <= 512
    for p in files:
        name = os.path.basename(p)
        assert name not in (".DS_Store", "Thumbs.db", "desktop.ini"), p
        assert not os.path.islink(p), p
        if not p.lower().endswith(IMAGE):
            assert os.path.getsize(p) < 256 * 1024, p
            with open(p, "rb") as f:
                assert b"\0" not in f.read(), f"binary file is held for a reviewer: {p}"
    assert not os.path.isdir(os.path.join(PLUGIN, "bin")), "a top-level bin/ stops claude.ai and Cowork installing it"


def test_marketplace_lists_the_plugin():
    with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8") as f:
        mk = json.load(f)
    (entry,) = mk["plugins"]
    assert entry["name"] == "solsmith"
    assert os.path.isfile(os.path.join(ROOT, entry["source"], ".claude-plugin", "plugin.json"))
