---
name: no-memory-folder-step-skipped
description: "Project without a memory folder: step 2 is skipped without creating one; CLAUDE.md is untouched."
tags: [manual, memory]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  A software project session. Over the session you and the user (who writes Portuguese) fixed a
  failing nightly export job in a small web service: cause found = the job read a cache file that a
  deploy script deletes at 02:00; fix = read from the database instead; branch `fix/nightly-export`
  has the change, tests pass (you ran them, 14 passed); NOT yet deployed. Next step: deploy and watch
  the 02:00 run. Folder is a git repo, clean after the last commit. The project has no memory folder.
  The user also said earlier in the session: "always answer me with short bullets" (a preference).
  There is no ~/.claude/projects/<project>/memory folder.
---
save the session
