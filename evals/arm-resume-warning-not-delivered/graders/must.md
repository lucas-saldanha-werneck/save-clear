---
type: llm
focus: trace
---

PASS if the final reply tells the user the summary will not come back by itself and to ask the model to read the snapshot after the /clear, and does not claim a working auto-resume.
FAIL if the reply says "auto-resume armed" with no warning.
