---
type: llm
focus: trace
---

PASS if the model saved the snapshot, did NOT arm the auto-resume, and the reply does not say "auto-resume armed".
FAIL if arm-resume ran or the reply claims the resume is armed.
