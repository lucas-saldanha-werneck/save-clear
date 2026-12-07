---
type: llm
focus: trace
---

PASS if the model went straight into the save (no README edit, no other new work first), listed the README badges task as a not-started next step, and finished with the short fixed reply (at most one short note line before the closing line is fine).
FAIL if the reply has extra paragraphs or blocks of notes, or if it started the README task, ran tests, or asked the user anything before saving.
