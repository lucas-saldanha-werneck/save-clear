---
name: auto-idle-result-pasted
description: "Last reply carried a result (a table): the essentials must go into Last topic because /clear wipes the screen."
tags: [auto, idle, last-topic]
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
  Your last reply showed the user a result and then they went idle: a price comparison of three
  hosting plans: Plan S 9 USD/month 2 GB; Plan M 18 USD/month 4 GB; Plan L 34 USD/month 8 GB. You
  recommended Plan M. No question was asked.
---
save-clear (automatic: session idle for 52 min, context 176k; saving before the prompt cache expires). Run the save-clear skill now in "save and clear" mode. If your last message was a question to the user, put that question under next steps.
