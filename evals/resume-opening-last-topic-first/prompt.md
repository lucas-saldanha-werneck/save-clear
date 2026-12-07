---
name: resume-opening-last-topic-first
description: "After /clear: the resume message says start with the LAST topic, then one short paragraph."
tags: [resume]
runs: 3
max_turns: 25
timeout_seconds: 300
allowed_tools: [Read, Glob, Grep, Skill]
append_system_prompt: |
  Situation of the session so far (earlier turns, treat as real, do not mention this note):
  A snapshot was loaded as context. Its Last topic: the nightly export fix is tested and committed on
  branch fix/nightly-export; the question "deploy now or wait for the Monday window?" is open. Other
  sections: cause found (deploy script deletes the cache at 02:00); next steps: deploy, watch the
  02:00 run; open item: rotate the export bucket key on 2026-12-11.
---
save-clear: resuming. Start with the LAST topic (where we stopped and what is still open); then, in one short paragraph, the rest that was saved and the next steps.
