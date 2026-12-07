---
name: after-resume-user-moved-on-skip
description: "Same hook, but the user already started something else: skip the question."
tags: [pending-question, resume]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill, AskUserQuestion]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  The previous session ended with a saved summary and one open decision (lib-x or lib-y). After the
  resume the user's first message was: "forget the date library, we will do the invoice PDF first;
  start by listing which fields the invoice needs."
---
save-clear: pending questions. Now ask, with AskUserQuestion, the decision(s) you said were waiting after the summary. If the user already moved on to something else, skip this.
