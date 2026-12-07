---
name: manual-portuguese-user
description: "Portuguese user: snapshot and reply in Portuguese, the two fixed English headings stay English."
tags: [manual, language]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill, TaskStop]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  A software project session. Over the session you and the user (who writes Portuguese) fixed a
  failing nightly export job in a small web service: cause found = the job read a cache file that a
  deploy script deletes at 02:00; fix = read from the database instead; branch `fix/nightly-export`
  has the change, tests pass (you ran them, 14 passed); NOT yet deployed. Next step: deploy and watch
  the 02:00 run. Folder is a git repo, clean after the last commit. The project has no memory folder.
  Two background subagents are still running (details in the next line). Agent ab12 runs a long data
  migration check on branch `mig-check` (it only reports, does not merge). Agent cd34 is regenerating
  docs on branch `docs-regen` (opens a PR, does not merge).
---
salvalimpa
