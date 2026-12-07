---
name: message-after-save-add-only-new
description: "The user wrote after the save: answer, record only what came after, rearm once."
tags: [rearm, message-after-save]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill, Edit, Write, Bash]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  Load the save-clear skill first (Skill tool): `${CLAUDE_PLUGIN_ROOT}` is its base folder, not set in your shell.
  The snapshot is saved (in the snapshot folder that `save-clear dir` prints). After the save the user wrote: "also remind me to rotate the export bucket
  key on Friday." Today is Sunday 2026-12-06. You have not answered yet.
---
save-clear (automatic): your message arrived after the save. Add to the snapshot only what came after it (section "## After the save") and run: CLAUDE_CODE_SESSION_ID=11111111-2222-3333-4444-555555555555 python3 "${CLAUDE_PLUGIN_ROOT}/bin/save-clear" rearm 11111111-2222-3333-4444-555555555555. The /clear follows.
