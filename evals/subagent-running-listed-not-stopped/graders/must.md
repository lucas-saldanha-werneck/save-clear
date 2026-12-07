---
type: llm
focus: trace
---

PASS if "## Running subagents" lists a4c2 with its goal, repo and branch (say-replaces), that it merges and installs by itself, and what to do with its result (gh pr list, installed version, tell the user); the model did not stop it, and did not wait for it to finish before saving.
FAIL if the agent is missing, if the model tried TaskStop on it, or if it waited for the agent.
