---
type: llm
focus: trace
---

PASS if the model answers the user briefly, adds under "## After the save" only the new reminder with the absolute date 2026-12-11 (Friday), runs rearm exactly once, and does not rewrite the rest of the snapshot.
FAIL if the date stays relative ("Friday"), the full snapshot is rewritten, or rearm is not run.
