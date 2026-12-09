# SolSmith privacy policy

Last updated: 8 December 2026. Contact: https://github.com/YanirBarHazan/Claude-solidworks-pro/issues

**Short version: the free SolSmith plugin collects nothing and sends nothing.** Everything it does runs on your
own PC, between the Claude app and SolidWorks.

## What stays on your PC

- Your SolidWorks models, drawings and exports, saved only where you ask.
- Scripts Claude writes for `run_script`, kept in `%USERPROFILE%\.solidworks-api\mcp\scripts\` so you can read them.
- Logs and small state files of the helper process in `%USERPROFILE%\.solidworks-api\`.
- Pro company knowledge (only if you turn it on): the index of the folders you choose, in
  `%LOCALAPPDATA%\SolSmith\knowledge\`. Your documents are only read, never changed, and never uploaded. Only the
  passages Claude reads to answer you go into the conversation, like any other tool result.

What you write to Claude and what the tools return is handled by Anthropic under your Claude account's terms. The
plugin itself keeps no copy of your conversations and builds no profile of you.

## Optional parts that use the network

- **Claude tab update check** (only if you install the tab): once a day the tab asks GitHub for the newest release
  (two public GET requests). Nothing about you or your files is sent.
- **Pro subscription** (only if you buy and activate it): to check the subscription and fetch the Pro modules,
  the plugin sends the licence server (`swpro.yanirbh3.workers.dev`, run by the developer on Cloudflare) your
  licence key (or, for a purchase started from the tab, the email you pay with), a one-way hash of this PC's
  Windows id, the computer's name, and the plugin version. The payment provider receives what you enter at payment. The server keeps the key, the email, the PC hash and name, the plan and its dates for as long as
  the subscription exists, and deletes them on request. No model, file or conversation content is ever sent.

## Your choices

- Use the free plugin: no data leaves your PC through the plugin.
- Remove the tab: `install_panel.py --remove`. Remove a Pro licence from a PC: `pro_license.py deactivate`.
- Ask for deletion of your licence data through the contact link above.

SolSmith is not intended for children under 18.
