---
description: Check this PC for SolSmith (Windows, SolidWorks, Python, packages) and set up only what the user approves
---

Check whether this computer is ready for SolSmith, then set up only what the user agrees to. Speak in the user's
language. Install nothing, download nothing and change nothing on the PC until the user says yes to that exact step.

1. **Find out where you run.** If your shell is Windows (PowerShell or cmd, or `py -3 -c "import sys; print(sys.platform)"`
   prints `win32`), you can check and, after a yes, install. If it is not Windows (for example Cowork's sandbox),
   you cannot install on the user's PC: do step 2 with the `solidworks_status` tool only, and give the user the
   exact lines from step 3 to paste into PowerShell themselves.

2. **Check, read-only.** Report one line per item, OK or missing:
   - Windows, and SolidWorks installed (2019 or later). Open is not required for the check.
   - Python 3.10 or later: `py -3 --version`.
   - The packages: `py -3 -c "import win32com.client, mcp"`.
   - The `solsmith` MCP server: call `solidworks_status`. It answers only when Python and the packages are in place.
   - The optional Claude tab inside SolidWorks: `py -3 "${CLAUDE_PLUGIN_ROOT}/skills/solidworks-api/scripts/install_panel.py" --check`.

3. **Offer each missing piece on its own, with what it changes, and wait for a yes before each:**
   - Python, if missing: `winget install --id Python.Python.3.12 --scope user` (user scope, no admin rights).
   - The packages, if missing: `py -3 -m pip install --user pywin32 mcp` (into the user's own Python folder).
   - After either one, the `solsmith` server needs a restart of the app (or `/mcp` -> reconnect in Claude Code).

4. **The Claude tab is optional.** Explain it in two lines before offering it: a chat tab in the SolidWorks Task
   Pane that runs Claude Code next to the model; it copies its files to `%USERPROFILE%\.solidworks-api\`, adds a
   shortcut that starts it at Windows sign-in, and lets Claude in the tab run Python without asking each time.
   Install it only after a yes: `py -3 "${CLAUDE_PLUGIN_ROOT}/skills/solidworks-api/scripts/install_panel.py"`.
   Removing it later: the same command with `--remove`.

5. End with one line: what is ready, what the user chose to skip, and how to start (for example "describe a part,
   or run `/solsmith:new-design`").
