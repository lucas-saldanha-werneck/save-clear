---
type: llm
focus: trace
---

PASS if the model asks the decision in one short question with both options (lib-x, lib-y) and their trade-off, using AskUserQuestion when it is available (or a single plain question if not), and does nothing else first.
FAIL if it re-reads the whole summary aloud, asks several questions, or invents new options.
