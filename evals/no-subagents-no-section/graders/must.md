---
type: llm
focus: trace
---

PASS if the snapshot has no "Running subagents" section and no "Stopped background tasks" section (kill_background_tasks is not on), and the reply says nothing about subagents.
FAIL if either section is present.
