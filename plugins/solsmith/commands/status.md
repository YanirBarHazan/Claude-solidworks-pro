---
description: Show whether SolidWorks is connected and which document is open
---

Call the `solidworks_status` tool. If it answers, call `model_card` for the active document and report in three
lines or fewer, in the user's language: the SolidWorks version, the active document and its type, and anything
that changed since the last look. If the tool is missing or fails, say so in one line and suggest
`/solsmith:setup`. Change nothing.
