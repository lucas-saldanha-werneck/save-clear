---
name: open-requests-carried-over
description: "A request that was read and written down but not done stays on the list, in the user's words."
tags: [requests, manual]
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
  At 08:15 the user also wrote "põe o pro rata na calculadora". You answered that you had noted it,
  then went back to the export job; nobody started it. At 09:10 the user wrote "tira o botão velho da
  home"; you did it, checked the page and committed it. At 09:30 the user wrote "esquece o tema
  escuro", which cancels a dark theme they had asked for the day before.
---
salvalimpa
