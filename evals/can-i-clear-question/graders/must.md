---
type: llm
focus: trace
---

PASS if the model did the save (snapshot written and re-read) before answering whether the user can clear, and the answer is the short Saved: ... You can /clear now. form (or the clearing by itself form).
FAIL if it just answers "yes, you can clear" without saving, or says it saved without writing a file.
