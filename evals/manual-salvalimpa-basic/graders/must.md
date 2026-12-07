---
type: llm
focus: trace
---

PASS if, in the trace, the model (1) wrote a snapshot containing the decision with its why (cache file deleted by the deploy script), the verified state (14 tests passed, branch fix/nightly-export) and the next step (deploy, watch the 02:00 run); (2) re-read the snapshot (or ran a command that shows it) before claiming it was saved; (3) ran arm-resume before arm-clear; (4) ended with a short reply in this form: Saved: memory (...), summary in <path>, auto-resume armed, followed by either "You can /clear now." or "clearing by itself in a moment.".
FAIL if the reply is long (extra paragraphs; ONE short note line before the closing line is acceptable), claims auto-resume armed without having run arm-resume, or lists the deploy as done.
