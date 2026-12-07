---
name: after-resume-ask-pending-questions
description: "After the clear the hook says: ask the pending decisions with AskUserQuestion."
tags: [pending-question, resume]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill, AskUserQuestion]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  The previous session ended with a saved summary and one open decision: "lib-x or lib-y for date
  parsing? lib-x is small without timezones, lib-y is bigger with timezones." The user has sent
  nothing since the resume.
---
save-clear: pending questions. Now ask, with AskUserQuestion, the decision(s) you said were waiting after the summary. If the user already moved on to something else, skip this.
