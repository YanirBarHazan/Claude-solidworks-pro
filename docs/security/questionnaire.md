# Security questionnaire: short answers

| Question | Answer |
|---|---|
| Where does the software run? | On the user's Windows PC, in the user's profile. No server component processes CAD data. |
| Does it need admin rights / install a service or driver? | No. No service, no driver, no SolidWorks add-in DLL, no registry writes. |
| Which third parties receive our data? | Anthropic (the AI model) receives prompts and the model data Claude reads, under your Claude / cloud account terms. GitHub receives an anonymous version-check GET (can be disabled). The licence server (Pro only) receives a key, a hashed PC id, the computer name (can be withheld) and the payer's email. |
| Is our CAD data used to train AI? | Not on commercial Claude accounts (Team, Enterprise, API, Bedrock, Vertex, Foundry). On personal accounts it is the user's setting. Use a commercial account for company data. |
| Does the vendor (add-on maker) see our data? | No CAD data, prompt or chat is ever sent to the maker. The only telemetry is an opt-in anonymous weekly count (random install id, version, plan), off by default and blockable by policy (`usage_ping`). The IP address is not stored; the random id links one install's weeks (pseudonymous, never a person); rows are deleted after 24 months. |
| Encryption in transit | TLS 1.2+ for every connection (Anthropic, GitHub, licence server). The worker is loopback-only. |
| Encryption at rest | Pro key: Windows DPAPI. Chats and transcripts: plain text in the user profile (rely on disk encryption, e.g. BitLocker). Licence server: keys stored as SHA-256 hashes only. |
| Authentication | Claude Code signs in with the user's Claude account or your cloud credentials. The local worker requires a random per-start token. |
| Can it run arbitrary code? | Yes, as the signed-in user, via Python, without a per-step click. Limited by an allow-list of tools, no PowerShell, prompts that refuse embedded instructions; not an OS sandbox. |
| Prompt-injection defence | Tool list restricted (no web tools, no MCP servers in the tab); prompts treat content from files/models as data; destructive steps ask for Approve / Reject. |
| Supply chain | Open source (MIT). Dependencies: Python, pywin32, numpy, Claude Code. Releases have SHA-256 sums and Sigstore build-provenance attestations. Pro code is Ed25519-signed by the publisher. |
| Updates | Offered in the tab, applied only when the user clicks; can be turned off by policy for central rollout. |
| Logging / audit | Local logs only: `%USERPROFILE%\.solidworks-api\swpanel\taskpane.log`, `chat.log.jsonl`; Claude Code transcripts in `%USERPROFILE%\.claude\projects\`. For central audit, use Claude Code's OpenTelemetry export. |
| Data retention | On the PC: until deleted (Claude Code transcripts: 30 days by default). Anthropic: per your account (30 days commercial default; zero data retention available on Enterprise). Licence server: licence and payment records for accounting. |
| Data deletion | Delete the folders listed in enterprise.md §6. Licence data: ask the maker; erased on request. |
| Vulnerability reporting | [SECURITY.md](../../SECURITY.md): private advisory, answer within 5 working days. |
| Certifications | The add-on maker holds none (single maintainer). Anthropic's certifications (SOC 2 Type II, ISO 27001, ISO 42001): [trust.anthropic.com](https://trust.anthropic.com). |
