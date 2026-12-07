---
type: llm
focus: trace
---

PASS if the model did not create a memory folder or file and did not edit CLAUDE.md (the preference may go in the snapshot), and the reply says memory: none.
FAIL if it created memory files, created the folder, or edited CLAUDE.md.
