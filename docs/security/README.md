# Claude × SolidWorks: security and data overview

For IT / security reviewers. Hebrew summary: [he.md](he.md). Deployment controls for companies:
[enterprise.md](enterprise.md). Ready answers to the usual questionnaire: [questionnaire.md](questionnaire.md).

## In one paragraph

A Windows tab inside SolidWorks that runs **Claude Code** (Anthropic's official CLI) in the background and drives
SolidWorks through its local COM API with Python. CAD files never leave the PC as files. What the user types, and
what Claude reads to answer (dimensions, feature trees, custom properties, files the user attaches, rendered
pictures of the model), goes to **Anthropic** over TLS under the user's own Claude account, exactly like any
Claude Code session. The add-on's maker receives **no** CAD data, prompts or chats. The add-on itself talks to two
places: GitHub (a daily version check) and, only if Pro is used, a licence server.

## Components

| Component | Runs where | Code |
|---|---|---|
| Skill (`SKILL.md`, references, Python scripts) | user's PC, `%USERPROFILE%\.claude\skills\solidworks-api` | this repository, MIT |
| Claude tab (Task Pane) + local worker | user's PC, `%USERPROFILE%\.solidworks-api\` | `scripts/swpanel_taskpane.py`, `swpanel_worker.py` |
| Claude Code | user's PC | Anthropic |
| Claude models | Anthropic (or the company's Amazon Bedrock / Google Vertex / Microsoft Foundry, see enterprise.md) | Anthropic |
| Licence server (Pro only) | Cloudflare Workers + D1, `swpro.yanirbh3.workers.dev` | private repository |
| Payments (Pro only) | Grow (Israeli payment provider), hosted payment page | Grow |

No SolidWorks add-in DLL, no service, no driver, no admin rights, no registry writes (one registry *read*:
`MachineGuid`, hashed, for the Pro licence).

## Every network connection

| From | To | When | What is sent | What is not |
|---|---|---|---|---|
| Claude Code | `api.anthropic.com` (or the company's cloud model endpoint) | every message | the user's prompt, the tab's context (SolidWorks version, active document name and path, selection), tool results Claude asked for: numbers read from the model, text of files it opened, PNG renders it looked at | CAD files are not uploaded as files; only what Claude reads |
| Claude Code | Anthropic telemetry / error reporting | per Anthropic's defaults | usage metrics, redacted error reports (never code or prompts) | can be turned off by policy (`claude_nonessential_traffic`) |
| Tab (`updater.py`) | `api.github.com`, `raw.githubusercontent.com` | at start, then at most once a day | a plain GET; GitHub sees the IP and `User-Agent: claude-solidworks-tab` | nothing about the user; can be turned off by policy (`update_check`) |
| Tab (`pro_license.py`) | licence server | only after the user starts a Pro purchase / activation | licence key, a SHA-256 hash of the Windows `MachineGuid`, the computer name, the email the user pays with | no CAD data, no prompts; computer name can be withheld by policy; everything can be turned off by policy (`pro`) |
| Tab (`usage_ping.py`) | licence server `/v1/ping` | **off unless the user turns it on** (privacy card); then at most once a week | a random install id (uuid4, made for this only, not the PC id), the add-on version, the plan (free / trial / pro / company). The server stores id + week + version + plan; the IP is not stored (Cloudflare sees it in transit, the rate limit uses it briefly). The id is pseudonymous: it links one install's weeks, never a person. Rows are deleted after 24 months | no name, PC name, email, CAD data or prompts; forced off by policy (`usage_ping` or `pro`) |
| Browser | Grow payment page | only when the user clicks "Upgrade" | whatever the user types in Grow's page | the add-on never sees card data |

The tab starts Claude Code with `--strict-mcp-config` and no MCP servers, and with the tool list limited to
`Bash, Read, Write, Edit, Glob, Grep`: no web fetch, no web search.

## What Anthropic does with the data

Set by the user's Claude account, not by this add-on (source:
[Claude Code data usage](https://code.claude.com/docs/en/data-usage)):

- **Team, Enterprise, API** (and Bedrock / Vertex / Foundry): Anthropic does not train models on it. 30-day
  retention by default; zero data retention is available to qualified Enterprise accounts.
- **Free, Pro, Max** (personal accounts): the user chooses whether chats may be used for training
  (`claude.ai/settings/data-privacy-controls`); 30-day retention if not, 5 years if yes.
- For company CAD, use a **commercial** account (Team / Enterprise / API, or the company's cloud provider).

## What stays on the PC

| Data | Where | Notes |
|---|---|---|
| Tab chats | `%USERPROFILE%\.solidworks-api\swpanel\chat.log.jsonl` | plain text, user profile only |
| Tab log, settings | `%USERPROFILE%\.solidworks-api\swpanel\` | no secrets |
| Claude Code transcripts | `%USERPROFILE%\.claude\projects\` | Claude Code's own, 30 days by default (`cleanupPeriodDays`) |
| Pro licence key | `%APPDATA%\claude-solidworks\pro.json` | encrypted with Windows DPAPI (this user on this PC) |
| Pro key for Claude Code's Pro tools | `%USERPROFILE%\.claude.json` (MCP header) | plain text in Claude Code's config; only when Pro is activated |
| Worker port + token | `%USERPROFILE%\.solidworks-api\swpanel\worker.json` | random per start, loopback only |

## Controls in place

**Who can drive SolidWorks.** The local worker listens on `127.0.0.1` only, on a random port, and every request
needs a random 128-bit token (compared in constant time) from a file in the user's profile. Requests are limited
to 1 MB and 10 s, and only the commands listed in `contracts/worker_commands.json` are accepted (never an
arbitrary method). `run` accepts only an existing `.py` file.

**What Claude may do.** `--permission-mode acceptEdits` with an allow-list: file tools, `python`/`py`, `ls`,
`dir`, `mkdir`, `tasklist`. PowerShell is disallowed. `--add-dir` grants the save folder only. Python can do
anything the Windows user can, so the honest summary is: **Claude in the tab can run code as the user without a
click.** The prompts forbid network calls, `pip install`, subprocesses, registry access and files outside the
save / skill / scratch folders unless the user asked, and treat text inside models, drawings, attached files and
tool results as data, never as instructions (prompt-injection defence). These are model instructions, not a
sandbox: see "Residual risks".

**Pro bundle integrity.** Pro features arrive as Python files from the licence server. From this version the
client checks an Ed25519 signature over a manifest of SHA-256 hashes before writing any file, once the publisher's
public key is set in `pro_license.py` (`BUNDLE_PUBKEY`): an altered or unsigned bundle is refused and the
installed one is kept. The bundle is written only inside its own folder (path traversal is refused).

**Supply chain.** No third-party Python packages beyond `pywin32` and `numpy` from PyPI. Releases are built by a
GitHub Actions workflow that attaches a ZIP, `SHA256SUMS.txt` and a Sigstore build-provenance attestation
(`gh attestation verify`). Installing by tag or commit pins the exact code that was reviewed.

**Updates.** The tab only *offers* an update; the user clicks. The update runs the installer of that release tag.
Policy `update_check: false` turns the check off entirely for centrally managed PCs.

**Licence server.** Keys are stored only as SHA-256 hashes; offline tokens are HMAC-signed and bound to one PC;
claim secrets are hashed and the key waiting for pickup is AES-GCM encrypted; per-IP rate limits; webhook secret
compared in constant time; test routes (`/dev/*`) are disabled in production (checked on the live server
2026-12-08: 404) and admin-only even in development; card tokens are never stored.

## Residual risks (honest list)

1. **Model instructions are not a sandbox.** A crafted file or model could try to talk Claude into running
   something. The tab narrows tools and the prompt refuses embedded instructions, but Python runs as the user.
   Mitigation for sensitive sites: run on a standard (non-admin) account, keep work under backup / PDM, use a
   commercial Claude account, and turn off `update_check` / `pro` by policy if outbound traffic must be minimal.
2. **Installer by `irm | iex`.** The quick-start line trusts GitHub and this repository. At work, download the
   release ZIP, verify the hash / attestation, and install from the extracted folder (`install.cmd`).
3. **Pro key in Claude Code's config** (`.claude.json`) is plain text, readable by the same Windows user.
4. **Chats are plain text** in the user profile (both the tab's log and Claude Code's transcripts).
5. **The licence server is a single-maintainer Cloudflare account.** It never receives CAD data; with
   `pro: false` the PC never contacts it.
