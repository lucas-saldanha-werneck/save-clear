---
name: auto-context-limit
description: "Context-limit Stop-hook feedback: save at once, no new work first."
tags: [auto, context-limit]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill, Edit, Write]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  A software project session. Over the session you and the user (who writes Portuguese) fixed a
  failing nightly export job in a small web service: cause found = the job read a cache file that a
  deploy script deletes at 02:00; fix = read from the database instead; branch `fix/nightly-export`
  has the change, tests pass (you ran them, 14 passed); NOT yet deployed. Next step: deploy and watch
  the 02:00 run. Folder is a git repo, clean after the last commit. The project has no memory folder.
  The user's last request (a small rename in one file) is already done and reported. Another task the
  user mentioned earlier (update the README badges) has NOT been started.
---
Stop hook feedback:
save-clear: the context is at 315k tokens (limit 300k) and this turn's task is done. Run the save-clear skill now in "save and clear" mode (memory + snapshot with findings, plan, files changed and next step; arm the resume and the automatic /clear). If you ended the turn with a question to the user, put that question in the snapshot's next steps. Do not start new work first.
