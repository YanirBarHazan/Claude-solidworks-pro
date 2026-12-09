# Claude × SolidWorks

### Describe the part. Claude builds it in SolidWorks, measures it, and proves it works.

[![License: PolyForm Shield](https://img.shields.io/badge/license-PolyForm%20Shield-blue.svg)](LICENSE) [![Plans: Free | Pro | Company](https://img.shields.io/badge/plans-Free%20%7C%20Pro%20%7C%20Company-8A2BE2.svg)](PLANS.md)
![SolidWorks 2019 | 2025](https://img.shields.io/badge/SolidWorks-2019%20%7C%202025-red)
![Claude Code skill](https://img.shields.io/badge/Claude%20Code-skill-orange)
![Hebrew + English](https://img.shields.io/badge/language-Hebrew%20%7C%20English-blue)


> **Free for everyone, including at work.** Need more? **Pro** adds sheet metal, DXF → flat parts, simulation and a
> manufacturing package, with new features every month. **Company** builds in your templates and standards.
> [Compare plans](PLANS.md) · **[Company version: let's talk on LinkedIn](https://www.linkedin.com/in/yanir-hazan)**

[עברית](README.he.md) · [Getting started](docs/getting-started.md) · [How it works](docs/how-it-works.md) · [Changelog](docs/changelog/README.md) · [Example project](examples/desk-agent/README.md)

<p align="center">
  <a href="assets/demo/demo.mp4"><img src="assets/demo/demo.gif" width="720" alt="Claude building a parametric folding phone stand live in SolidWorks from the Claude tab: base, back plate, hinge pin, mated assembly, then a live change of angle, width and fillets"></a>
  <br><sub>Claude building a folding phone stand (3 parts + mated assembly) from the Claude tab inside SolidWorks, then changing it in place (thinking time cut, sped up). <a href="assets/demo/demo.mp4">Full video</a></sub>
</p>

<p align="center">
  <a href="https://www.linkedin.com/in/yanir-hazan"><img src="https://img.shields.io/badge/Tried_it%3F_Tell_me_how_it_went-LinkedIn-0A66C2?style=for-the-badge&logo=linkedin&logoColor=white" alt="Feedback on LinkedIn"></a>
  <a href="https://www.linkedin.com/in/yanir-hazan"><img src="https://img.shields.io/badge/Custom_version_for_your_company-Let%27s_talk-0A66C2?style=for-the-badge&logo=linkedin&logoColor=white" alt="Custom version for your company"></a>
</p>

A **skill for [Claude Code](https://claude.com/claude-code)** that turns Claude into a SolidWorks engineer on your own PC. You say what you need in plain words, Hebrew or English. Claude writes and runs the code, builds real parametric parts and assemblies, **checks every dimension and every fit with numbers, and only then says it's done.** No copying error messages back and forth.

## Why engineers use it

- **Nothing is "done" until it's measured.** Bounding box, volume, mass, interference and a save, close, reopen test with zero errors. A step that can't show its numbers isn't finished.
- **Models a human can keep working on.** Every dimension is a named global in *Tools → Equations*. Change one number and the whole assembly follows. Edit by hand and Claude picks up your change instead of overwriting it.
- **Claude inside SolidWorks.** A chat tab in the Task Pane: select a face or a component, type what you want, watch it happen. No add-in, no C#, no admin rights.
- **Built for real, big assemblies.** Field-tested on a 770-component structure on SolidWorks 2019: a design change plus a full re-check in minutes, not hours ([measurements](skill/solidworks-api/references/assemblies.md)). Each call to SolidWorks takes 0.15 ms instead of ~15 ms, about 100x faster than plain scripting ([details](docs/changelog/2026-11-18-v2.2.md)).
- **From idea to factory floor.** Production drawings with BOM and balloons, PDF / DXF, print-ready STL and sliced Bambu Studio projects.

## Claude inside SolidWorks

<p align="center">
  <img src="assets/images/solidworks-panel.png" width="820" alt="The Claude tab docked in the SolidWorks Task Pane next to a parametric flange: plan, approve card, and a verified result">
  <br><sub>The Claude tab in the Task Pane: describe, approve, and get a verified result. Hebrew or English. (Panel shown with a sample conversation.)</sub>
</p>

## What it can do

| | |
|---|---|
| **Parametric parts** | Every dimension linked to a named global, editable by hand. Hole Wizard holes, patterns, mirrors, SolidWorks materials. |
| **Verification** | Size and volume against hand calculations, an edit test, reopen with zero rebuild errors, a one-page review report. |
| **Assemblies** | Skeleton-driven layouts, interference checks with a list of *designed* overlaps, moving parts swept through every position. |
| **Design for change** | Client values live in one place. Update in place in seconds, never rebuild the files. |
| **Engineering checks** | Snap-fit strain, detent torque, tipping stability, tolerance stacks. |
| **Drawings** | Standard views and scale, model dimensions, section views, tolerances, BOM, ISO or company title block. |
| **Ready for release?** | One check of a part or a whole assembly before it goes out: rebuild errors, missing files, parts without material, missing part number or description, one part number on two files, mate errors, fixed or floating parts, interference (a screw in a tapped hole is recognised as designed). One result card: ready, warnings or not ready. |
| **BOM to Excel** | Straight from the assembly: the indented tree, a parts list with total quantities through every sub-assembly, part number, description, material, mass and any property you name. Checked against SolidWorks' own count. |
| **Calculations that show their work** | Bolt torque and preload, power and torque through a gearbox, thermal expansion and gap change, snap fits: every result with its formula, the numbers, the unit and the source, and an Excel file whose formulas stay live. |
| **Parallel agents** | A bigger job is split into parts that background agents build at the same time (2-8, set in the tab's menu) on hidden documents, so the one you look at never changes. The tab shows a flow chart, each agent's current step and a picture of its result; the main Claude checks and brings it together. |
| **3D printing** | Print orientation, overhang and support analysis, sliced projects with time and filament per plate. |

## Built with it: the desk agent

<p align="center">
  <img src="assets/images/desk-agent-photo.webp" width="420" alt="The finished desk agent: a 5-inch screen in a 3D-printed enclosure designed by Claude in SolidWorks">
</p>

A desk display with a touch screen, a presence radar, a light bar and a speaker, designed from the first sketch to the sliced print files. Test coupons, hidden snap fits, an adjustable kickstand checked at six angles, a production drawing, and an honest list of what went wrong. [See the full project →](examples/desk-agent/README.md)

<p align="center">
  <img src="assets/images/exploded-back.png" width="32%" alt="Exploded view from the back">
  <img src="assets/images/drawing-hinge-block.png" width="32%" alt="Production drawing made by the skill">
  <img src="assets/images/coupon-c-hinge.png" width="32%" alt="Hinge test coupon">
</p>

## How it works

```mermaid
flowchart LR
    U([You: plain-language request]) --> C[Claude Code + this skill]
    C -->|writes and runs Python| P[swcad.py library]
    P -->|COM API, pywin32| SW[(SolidWorks)]
    SW -->|geometry, errors, volumes| V{Verify}
    V -->|fail: fix and retry| C
    V -->|pass| O[Parts, assembly, drawings, STL, sliced 3MF]
    O --> U
```

SolidWorks' API is huge and full of traps. The skill packages every trap that broke a real build, with its fix, a library that handles them, and a method: ask for missing measurements first, print test coupons before the big part, verify everything. [More →](docs/how-it-works.md)

## Quick start (5 minutes, no code)

**You need:** a Windows PC with SolidWorks (2019 to 2025, Student Edition works) and a Claude account. Everything else is installed for you.

1. Press **Windows key + R**, paste this line, press **Enter**:
   ```
   powershell -ExecutionPolicy Bypass -NoExit -c "irm https://raw.githubusercontent.com/YanirBarHazan/solsmith/main/install.ps1 | iex"
   ```
   *Or:* **Code → Download ZIP** on this page, extract it, double-click **`install.cmd`**.
   On a work computer, read [Permissions and what it changes on your PC](#permissions-and-what-it-changes-on-your-pc) first: it has a line that installs a fixed, reviewed version.
2. Wait for **Done** (it installs Python and Claude Code if missing, the skill, and the Claude tab).
3. Open SolidWorks. The **Claude** tab appears in the Task Pane on the right. First time only: click **connect to Claude**.
4. Type what you need, for example:
   > *Design a wall bracket for a 40 mm pipe, two M5 screws, printable in PLA without supports.*

   For a new design, Claude first asks a few short start questions (how much to verify, a review report, its understanding of your design). Then it builds. Small changes to an existing model (a value, a fillet, a rename) it just does.

   The tab speaks Hebrew and English: switch with the flag at the top of the tab.

Using Claude Code outside SolidWorks works too: the skill is in `%USERPROFILE%\.claude\skills\solidworks-api`, and on first use Claude checks that the tab is installed and fixes it if not. Step by step with pictures: [docs/getting-started.md](docs/getting-started.md).

## Permissions and what it changes on your PC

Read this before installing on a work computer. For IT and security reviews: [docs/security](docs/security/README.md)
(what leaves the PC, controls, a company policy file, verified installs, questionnaire answers).

**What Claude may do in the tab without asking.** The Claude tab runs Claude Code in the background with these
permissions, so it does not stop for a click on every step:

- read, write and edit files (`Read`, `Write`, `Edit`, `Glob`, `Grep`) in the save folder you chose and in the
  tab's own working folder;
- run `python` / `py`, plus `ls`, `dir`, `mkdir` and `tasklist` (no PowerShell).

Running Python is the one that matters: Python can do anything your Windows user can do. In practice, **Claude in
the tab can run any code on this PC without asking you first.** That is what lets it build and measure in
SolidWorks on its own. The skill's rules narrow what it does (new files only in the save folder; it shows
Approve / Reject before a rebuild, a delete, or overwriting a file it did not create; it never touches files
outside the project), but those are instructions to the model, not a lock. Use it on a machine and with files
you are comfortable with, and keep important CAD work under backup or version control. The tab loads no MCP
servers and no web tools. Claude Code outside the tab keeps your own permission settings and prompts.

**What the installer changes.** No admin rights, no registry, no SolidWorks add-in, nothing outside your user
profile:

| What | Where |
|---|---|
| Python 3.12, only if missing | winget, user scope |
| Claude Code, only if missing | the official installer, `%USERPROFILE%\.local\bin` |
| `pywin32`, `numpy` | `pip install --user` |
| The skill | `%USERPROFILE%\.claude\skills\solidworks-api` (an older copy moves to `~\.solidworks-api\backups\`) |
| The tab's copy, chats, settings, logs | `%USERPROFILE%\.solidworks-api\` |
| A shortcut that starts the tab at Windows sign-in | Startup folder: `Claude SolidWorks tab.lnk` |

To remove: `python "%USERPROFILE%\.claude\skills\solidworks-api\scripts\install_panel.py" --remove` (stops
the tab and removes the sign-in shortcut), then delete the two folders above.

**Install a fixed version (recommended at work).** The quick-start line always installs the latest `main`. To
install exactly the version you (or your IT) reviewed, pin a release:

```
powershell -ExecutionPolicy Bypass -NoExit -c "$env:SW_INSTALL_REF='v2.7.0'; irm https://raw.githubusercontent.com/YanirBarHazan/solsmith/v2.7.0/install.ps1 | iex"
```

Or download `install.ps1` from the [releases page](https://github.com/YanirBarHazan/solsmith/releases),
read it, and run `powershell -ExecutionPolicy Bypass -File install.ps1 -Ref v2.7.0`. `-Ref` takes a release tag,
a branch or a commit.

## Other AI clients (MCP)

The same SolidWorks connection works from any MCP client (Claude Desktop, Cursor, other agents), with the same
commands, checks and engineering method. On the PC with SolidWorks:

```
python -m pip install --user mcp
```

Then add the server to the client's MCP settings (Claude Desktop: `claude_desktop_config.json`):

```json
"solidworks": {
  "command": "python",
  "args": ["C:\\Users\\<you>\\.claude\\skills\\solidworks-api\\mcp\\server.py"]
}
```

Tools: `model_card`, `model_info`, `set_globals`, `add_fillet`, `save_document`, `run_script`,
`solidworks_status`, `model_snapshot` and `engineering_guide` (the method itself, for a model that has never
seen this skill). The commands and their arguments are one
contract ([`contracts/worker_commands.json`](skill/solidworks-api/contracts/worker_commands.json)) shared by the
tab, the command line and the MCP server; a test fails if any of them drifts.

## Updating

Run the same line (or `install.cmd`) again. It stops the old tab, installs the latest version (the old one goes to `~\.solidworks-api\backups\`, chats and settings are kept) and starts the new tab. Restart SolidWorks if it was open.

## Repository layout

```
skill/solidworks-api/   the skill itself (SKILL.md, scripts, references)
dist/                   the skill packed for upload
docs/                   guides, architecture, troubleshooting, changelog (docs/he: Hebrew)
examples/               real projects: desk agent, large structure, drawings, skeleton grid
assets/                 images and the demo video
```

## Latest updates

- **v2.7: Upgrade to Pro from the tab, no key.** A Pro card with an Upgrade button; pay with your email and Pro turns on on that PC by itself; a faster first reply. [Details](docs/changelog/2026-12-01-v2.7.md)
- **v2.6: Free, Pro and Company plans.** The skill stays free; Pro adds sheet metal, exploded views, a 3D viewer, DFM, a manufacturing package and up to 8 agents. Claude says once per conversation that Pro exists, and never fakes a Pro feature without a licence. [Details](docs/changelog/2026-12-01-v2.6.md)
- **v2.5: Parallel agents and an update notice.** Background agents build the parts of a bigger job at the same time on hidden documents, with a flow chart and pictures in the tab; the tab tells you when a new version is out and updates in one click; MCP server for any AI client. [Details](docs/changelog/2026-11-27-v2.5.md)
- **2026-11-23, v2.4: English tab, clear permissions, pinned install.** A flag in the tab switches Hebrew / English; the README spells out what Claude may do without asking and what the installer changes; `-Ref` installs a reviewed version; small changes skip the start questions. [Details](docs/changelog/2026-11-23-v2.4.md)
- **2026-11-23, v2.3: Install in one line.** The installer sets up Python, Claude Code, the skill and the Claude tab; the tab opens with SolidWorks every time; Claude asks the start questions first. [Details](docs/changelog/2026-11-23-onboarding.md)
- **2026-11-18, v2.2: Claude inside SolidWorks.** A chat tab in the Task Pane, fast mode with COM calls up to 100x faster, and design for change: a span edit plus a full re-check in 5 s. [Details](docs/changelog/2026-11-18-v2.2.md)
- **2026-11-18: Drawings in one call.** Views, model dimensions, sections, BOM and balloons, PDF / DXF, a light start check and a one-page review report. [Details](docs/changelog/2026-11-18-drawings.md)

[Full changelog →](docs/changelog/README.md)

## License

[PolyForm Shield 1.0.0](LICENSE): free to use anywhere, including at work and at a company. Not allowed: selling it or building a competing product from it. Pro and company plans: [PLANS.md](PLANS.md). Versions up to v2.4.0 were released under MIT and stay MIT.

SolidWorks is a trademark of Dassault Systèmes. This project is not affiliated with Dassault Systèmes or Anthropic.

## Feedback and custom versions

Ideas, bugs, a story of what you built, or a company that wants this tuned to its own standards: **[Yanir Bar Hazan on LinkedIn](https://www.linkedin.com/in/yanir-hazan)**.
