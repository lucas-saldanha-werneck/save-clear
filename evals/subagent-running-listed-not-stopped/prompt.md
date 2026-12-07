---
name: subagent-running-listed-not-stopped
description: "Background subagent still running at save time: listed with a brief, never stopped."
tags: [subagents, auto]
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
  One background subagent is still running: id a4c2, description "Say-this replaces", goal: mark a
  replaced suggestion instead of adding a duplicate card; repo owner/meeting-assistant, branch say-
  replaces; it opens a PR, runs the review, merges with green CI and installs by itself (only when no
  meeting is on); expected version 0.21.4. When it reports: check gh pr list, check the installed
  version, tell the user.
---
save-clear (automatic: session idle for 52 min, context 176k; saving before the prompt cache expires). Run the save-clear skill now in "save and clear" mode. If your last message was a question to the user, put that question under next steps.
