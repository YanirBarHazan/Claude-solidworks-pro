# Deploying Claude × SolidWorks in a company

## 1. Install a reviewed, verified version

1. Download `claude-solidworks-<tag>.zip` and `SHA256SUMS.txt` from the
   [releases page](https://github.com/YanirBarHazan/Claude-solidworks-pro/releases).
2. Verify it:
   ```powershell
   Get-FileHash .\claude-solidworks-v2.8.0.zip -Algorithm SHA256     # must equal SHA256SUMS.txt
   gh attestation verify .\claude-solidworks-v2.8.0.zip --repo YanirBarHazan/Claude-solidworks-pro
   ```
   The attestation proves the ZIP was built by this repository's release workflow from that tag, unchanged.
3. Extract and run `install.cmd` as the engineer (no admin rights). The installer uses the files next to it and
   downloads nothing from this repository. It installs Python (winget) and Claude Code (official installer) only
   if they are missing; preinstall both with your own tooling to avoid that.

## 2. Company policy file

Create `%ProgramData%\ClaudeSolidWorks\policy.json` (admin-only by default, so users cannot loosen it):

```json
{
  "update_check": false,
  "pro": false,
  "send_device_name": false,
  "claude_nonessential_traffic": false
}
```

| Key | Default | Effect when `false` |
|---|---|---|
| `update_check` | true | the tab never contacts GitHub; you roll out new versions yourself |
| `pro` | true | the PC never contacts the licence server; no "Upgrade" card; Pro features stay off |
| `send_device_name` | true | licence checks send only the hashed PC id, not the Windows computer name |
| `claude_nonessential_traffic` | true | Claude Code started by the tab runs with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_TELEMETRY=1`, `DISABLE_ERROR_REPORTING=1` (no metrics, error reports, surveys or /feedback) |
| `test_hooks` | false | (keep false) the local `inject.json` test hook stays off |
| `usage_ping` | true | the opt-in anonymous weekly usage count (random id, version, plan) stays off on every PC, and its switch is hidden. It is off by default anyway; this keeps users from turning it on |

With all four set to `false`, the only outbound traffic is Claude Code's model connection.

## 3. Choose where the model runs

Claude Code (and therefore the tab) can use your company's own cloud instead of a personal Claude account. Set
these for the user (system environment variables or Claude Code's managed `settings.json`); the tab passes its
environment on:

- Amazon Bedrock: `CLAUDE_CODE_USE_BEDROCK=1` + AWS credentials / region
- Google Vertex AI: `CLAUDE_CODE_USE_VERTEX=1` + project / region
- Microsoft Foundry: `CLAUDE_CODE_USE_FOUNDRY=1`
- Or Claude for Enterprise / Team accounts (SSO, admin controls, no training on your data).

See Anthropic's docs: [data usage](https://code.claude.com/docs/en/data-usage),
[enterprise settings](https://code.claude.com/docs/en/settings).

## 4. Network allow-list

| Host | Needed for | Can be avoided |
|---|---|---|
| `api.anthropic.com`, `claude.ai` (sign-in) | the model | use Bedrock / Vertex / Foundry endpoints instead |
| `api.github.com`, `raw.githubusercontent.com`, `codeload.github.com` | update check, online install | `update_check: false` + offline ZIP install |
| `swpro.yanirbh3.workers.dev` | Pro licence | `pro: false` |
| `pypi.org`, `files.pythonhosted.org` | first install of `pywin32` / `numpy` | preinstall them |

## 5. Permissions to expect

The tab lets Claude edit files and run Python without a click (that is how it builds in SolidWorks). Run it on
the engineer's standard (non-admin) Windows account, keep CAD data under PDM / backup, and read
[README.md](README.md#residual-risks-honest-list).

## 6. Remove

```
python "%USERPROFILE%\.claude\skills\solidworks-api\scripts\install_panel.py" --remove
```
then delete `%USERPROFILE%\.claude\skills\solidworks-api`, `%USERPROFILE%\.solidworks-api` and (if Pro was used)
`%APPDATA%\claude-solidworks`, and run `claude mcp remove --scope user swpro`.
