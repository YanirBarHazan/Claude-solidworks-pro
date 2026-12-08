# SolSmith

**Describe the part. Claude builds it in SolidWorks, measures it, and proves it works.**

SolSmith turns Claude into a careful mechanical design engineer working in the SolidWorks that runs on your own
Windows PC. You say what you need, in English or Hebrew. Claude asks for any missing dimension instead of guessing,
builds real parametric parts and assemblies, checks every dimension, volume and fit with numbers, and only then
says it is done. Every dimension is a named global variable, so you (or Claude) can change one number later and
the whole model follows. Hand edits are detected and kept, not overwritten.

SolSmith is an independent project for SOLIDWORKS users. It is not made, endorsed or supported by Dassault
Systèmes or by Anthropic. SOLIDWORKS is a registered trademark of Dassault Systèmes.

## What you get

- **A skill** (`solidworks-api`): the engineering method and a Python library that handles the SolidWorks API's
  pitfalls - parts, assemblies, mates, patterns, configurations, drawings with BOM and balloons, PDF, DXF and STL
  export, interference and fit checks, engineering checks (snap fits, bolt torque, tipping), 3D-print preparation.
- **A local MCP server** (`solsmith`) that connects Claude to the running SolidWorks on this PC: `solidworks_status`,
  `model_card`, `model_info`, `set_globals`, `add_fillet`, `save_document`, `model_snapshot`, `run_script` and
  `engineering_guide`.
- **Commands**: `/solsmith:setup` (check this PC; installs only what you approve), `/solsmith:status`,
  `/solsmith:new-design`, `/solsmith:review` (read-only).

## Requirements

- Windows 10 or 11 with SolidWorks 2019 or later (tested on 2019 and 2025).
- Python 3.10 or later with `pywin32` and `mcp`. Run `/solsmith:setup`: it checks each one and shows the exact
  command before anything is installed. Nothing is downloaded or installed on its own.
- Claude Code, or a Cowork session that runs on your computer, in the Claude desktop app. Chat on the web or
  phone loads the skill but cannot reach SolidWorks, because the server has to run on the PC with SolidWorks.

## Install

In Claude Code:

```
/plugin install solsmith --marketplace YanirBarHazan/Claude-solidworks-pro
```

In the Claude desktop app: **Customize > Plugins > Add > Add marketplace**, enter
`YanirBarHazan/Claude-solidworks-pro`, then add SolSmith. Then run `/solsmith:setup`.

## Use it

Open SolidWorks, then ask, for example: "design a wall bracket for a 6 kg shelf, 3 mm steel, two M6 screws". For
a new design Claude first asks a short set of start questions (verification level, review report, your values),
then builds, measures and reports what it verified and what it did not. For a small change ("make the wall 4 mm")
it changes the model in place. `/solsmith:review` gives a read-only report on any open model.

## What runs on your PC and what is sent

- **The MCP server** is `skills/solidworks-api/mcp/server.py`, started by the Claude app with `py -3`. It talks to
  SolidWorks over COM through a small helper process (`scripts/swpanel_worker.py`) and listens only on
  `127.0.0.1`. It sends nothing over the network.
- **`run_script`** runs Python that Claude writes, on your PC, with your Windows user's rights. The scripts are
  kept in `%USERPROFILE%\.solidworks-api\mcp\scripts\` so you can read every one of them. Claude Code asks before
  each call unless you allow the tool.
- **Files** go only where you ask (your project folder). The helper keeps logs and small state files in
  `%USERPROFILE%\.solidworks-api\`.
- **No telemetry.** The free plugin makes no network request at all.
- **Optional Claude tab** (only after you say yes in `/solsmith:setup`): a chat tab in the SolidWorks Task Pane.
  It copies its files to `%USERPROFILE%\.solidworks-api\app`, adds a sign-in shortcut in your Startup folder, runs
  Claude Code with permission to run Python without asking each time, and checks GitHub once a day for a newer
  version (two public GET requests, nothing about you is sent). Remove it with `install_panel.py --remove`.
- **Optional Pro subscription** (only if you buy and activate it): `scripts/pro_license.py` contacts the licence
  server `swpro.yanirbh3.workers.dev` with your licence key (or, for a purchase from the tab, the email you pay
  with), a one-way hash of this PC's Windows id, the computer's name and the plugin version, and downloads the
  Pro modules to the skill's `pro/` folder. No model, file or conversation content is sent.

Privacy policy: [PRIVACY.md](PRIVACY.md). Source: every file is readable Python and Markdown in this folder.

## License

[PolyForm Shield 1.0.0](LICENSE): free to use for any purpose, including at work.
