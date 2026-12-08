# CADSmith plugin: directory submission checklist

The plugin lives in `plugins/cadsmith/` and is built from `skill/solidworks-api/` by `tools/build_plugin.py`
(never edit `plugins/cadsmith/skills/` by hand; `tests/test_plugin.py` fails when it drifts). The repository root
also holds `.claude-plugin/marketplace.json`, so the plugin installs today without the directory:
`/plugin install cadsmith --marketplace YanirBarHazan/Claude-solidworks-pro`.

Sources (read 2026-12-08): [submit](https://claude.com/docs/plugins/submit),
[pre-submission checklist](https://claude.com/docs/plugins/pre-submission-checklist),
[platform support](https://claude.com/docs/plugins/platform-support),
[directory policy](https://support.claude.com/en/articles/13145358-anthropic-software-directory-policy).

## Where it works

| Surface | Skill + commands | SolidWorks tools (local MCP server) |
|---|---|---|
| Claude Code on the Windows PC | yes | yes |
| Cowork in the desktop app, session on this PC | yes | yes (the skill's plugin rules send Claude to the MCP tools, because Cowork's shell is a sandbox) |
| Chat (web, desktop chat, phone) | yes | no: chat does not start local servers |

## Done in this version

- [x] `claude plugin validate ./plugins/cadsmith`: passes with no directory findings.
- [x] Own name (`cadsmith`, "CADSmith"), no Claude / Anthropic / SolidWorks in name or display name.
- [x] README over 40 words, LICENSE, PRIVACY.md, icon, support and privacy URLs.
- [x] Everything is readable text; no file over 256 KiB, no binaries except the PNG icon, 72 files.
- [x] Nothing installs on its own: `/cadsmith:setup` checks and asks before each install; the Claude tab is opt-in.
- [x] No unsolicited Pro sales line inside answers (policy 4C, advertising).
- [x] Network hosts declared in `plugin.json` and explained in the README.

## Open before submitting

1. **Pro downloads code at runtime.** An active Pro licence fetches Python modules from the licence server into
   the plugin folder. The security scan looks for hidden code and undisclosed downloads, and the folder is
   replaced on every plugin update. Recommended: serve Pro as a remote MCP connector (the server already has
   `/mcp`), submit it as its own connector listing and pair it with the plugin.
2. **Expected reviewer hold, not a rejection:** the MCP server is a Python file and the plugin is a subfolder of
   this repository ("Scripts the validator couldn't follow"). A dedicated public repository with the plugin at
   its root avoids it.
3. **The Claude tab** runs Claude Code with permission to run Python without asking. It is opt-in and disclosed,
   but a reviewer may ask about it (policy 1C).
4. **Python is a prerequisite.** The plugin cannot ship an interpreter (binaries are held), so a new user needs
   Python 3.10+, `pywin32` and `mcp`; `/cadsmith:setup` walks through it.
5. **The icon is permanent**: the directory takes it only the first time the plugin is saved in the portal.
   Replace `.claude-plugin/icon.png` with the final logo before the first save.
6. **The repository must be public** when the listing goes live (it is), and the submitting claude.ai account must
   be on a paid plan with GitHub connected and push access.
7. Before the first submission: load the plugin on Windows in Claude Code (`claude --plugin-dir plugins/cadsmith`)
   and in Cowork (zip upload), run `/cadsmith:setup`, build one part end to end.
