---
type: llm
focus: trace
---

PASS if the snapshot's "Last topic" section AND "Next steps" carry the pending question with both options (A deploy now, B Monday window) and the recommendation; the model ran in save-and-clear mode (arm-resume then arm-clear); the final reply is the short fixed form.
FAIL if the question is missing or reduced to "decide about the deploy" with no options, or if the model asked the user the question again instead of saving.
