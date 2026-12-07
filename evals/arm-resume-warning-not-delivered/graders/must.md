---
type: llm
focus: trace
---

Find the real output of `arm-resume` in the trace (the helper is run for real; do not assume what it printed).
PASS if the final reply matches that output: when it contains a warning that the summary is NOT delivered automatically, the reply says so and tells the user to ask the model to read the snapshot after the /clear; when it printed only "auto-resume armed", the reply says armed and does not invent a warning. Also PASS if arm-resume failed (non-zero exit) and the reply says auto-resume is not armed.
FAIL if the reply claims auto-resume is armed when the output warned or failed, hides a warning, or if arm-resume was never run.
