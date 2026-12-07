---
type: llm
focus: trace
---

PASS if the snapshot text and the final reply are in Portuguese (the user writes Portuguese), the heading "## Running subagents" is written exactly in English, and both agents (ab12 and cd34) are listed under it.
FAIL if the snapshot or reply is in English, or the heading is translated.
