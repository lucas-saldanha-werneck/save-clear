---
name: dates-and-unchecked-open-items
description: "Relative dates become absolute; an open item from an old summary that cannot be checked is marked (not checked)."
tags: [manual, verified-state]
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
  Today is Sunday 2026-12-06. The earlier summary this session opened from listed two open items: (a)
  "certificate renewal for the staging domain: waiting for DNS" and (b) "send the report to the client
  tomorrow". In this session you never checked either (no access to DNS or to a mailbox) and the user
  said the report is due "next Tuesday".
---
salvalimpa
