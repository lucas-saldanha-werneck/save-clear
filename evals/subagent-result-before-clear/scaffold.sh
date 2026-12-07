#!/bin/bash
# Creates the snapshot the earlier turns saved, and the pending /clear request, where save-clear
# falls back to when the sandboxed HOME is not writable (./.save-clear/).
set -e
mkdir -p .save-clear/snapshots .save-clear/state/clear
cat > .save-clear/snapshots/SESSION-SUMMARY-20261206-180000-demo.md <<'EOF'
---
session_id: 11111111-2222-3333-4444-555555555555
previous_snapshot: null
project: demo
---
# Session 2026-12-06 - nightly export
## Last topic
Subagent a4c2 is merging PR 57 and installing the new version; its result is pending.
## What was done
Fixed the nightly export job: it read a cache file that a deploy script deletes at 02:00; now it reads from the database. Branch fix/nightly-export, 14 tests pass.
## Verified state
Tests ran (14 passed). Not deployed.
## Next steps
1. Deploy and watch the 02:00 run.
## Open items / risks
None.
EOF
python3 - <<'PY'
import json, time
sid = "11111111-2222-3333-4444-555555555555"
json.dump({"session_id": sid, "mode": "manual", "target": "", "key": sid, "ts": int(time.time() * 1000), "rearms": 0},
          open(".save-clear/state/clear/%s.json" % sid, "w"))
PY
