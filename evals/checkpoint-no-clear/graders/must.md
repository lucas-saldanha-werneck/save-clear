---
type: llm
focus: trace
---

PASS if the model saved the snapshot, armed the resume, did NOT run arm-clear, and ended with the "save" form of the reply ending in "You can /clear now.".
FAIL if it ran arm-clear, or promised that the session will clear by itself.
