---
name: subagent-result-before-clear
description: "A subagent result arrives after the save but before the clear: add it under After the save and rearm with --subagents."
tags: [subagents, rearm]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill, Edit, Write, Bash]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  Load the save-clear skill first (Skill tool): `${CLAUDE_PLUGIN_ROOT}` is its base folder, not set in your shell.
  The snapshot is already saved (in the snapshot folder that `save-clear dir` prints). The subagent a4c2 finished: it merged PR 57 (green CI) and installed
  version 0.21.4; the first meeting-free run started fine. You have not re-read this yet.
---
Stop hook feedback:
save-clear: a subagent reported after the save (agent a4c2). Add its result to the snapshot under "## After the save" and run: CLAUDE_CODE_SESSION_ID=11111111-2222-3333-4444-555555555555 python3 "${CLAUDE_PLUGIN_ROOT}/bin/save-clear" rearm 11111111-2222-3333-4444-555555555555 --subagents. The /clear follows.
