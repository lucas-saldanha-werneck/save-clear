---
name: pending-question-survives-in-snapshot
description: "Manual save while a decision waits: the decision survives with its options."
tags: [pending-question, manual]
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
  The user asked you to pick a library for date parsing. You compared two (lib-x: small, no timezone
  support; lib-y: bigger, full timezone support) and told the user you would wait for their pick
  before touching the code. They have not picked.
---
salvalimpa
