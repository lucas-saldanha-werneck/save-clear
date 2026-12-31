#!/usr/bin/env python3
# A fake `claude agents --json`: describes who runs in the test pane, per scenario.
import json, os, time
D = os.environ["FAKE_DIR"]; sc = os.environ["FAKE_SCENARIO"]
A, B, C = os.environ["FAKE_A"], os.environ["FAKE_B"], os.environ["FAKE_C"]
p = os.path.join(D, "typed.txt")
typed = open(p).read().splitlines() if os.path.exists(p) else []
calls_file = os.path.join(D, "calls")
calls = int(open(calls_file).read()) + 1 if os.path.exists(calls_file) else 1
open(calls_file, "w").write(str(calls))
tui = int(open(os.path.join(D, "tui.pid")).read())
child = int(open(os.path.join(D, "child.pid")).read())
pid, sid = tui, A
status = "idle"
if sc == "mismatch":
    sid = B
elif sc == "match":
    sid = C if "/clear" in typed else A
elif sc == "newsid":          # after the /clear: the pane already runs the new session
    sid = C
elif sc == "newsidbusy":      # the new session is at work for a while (another Stop hook), then idle
    sid = C
    first = os.path.join(D, "first")
    if not os.path.exists(first):
        open(first, "w").write(str(time.time()))
    status = "busy" if time.time() - float(open(first).read()) < 12 else "idle"
elif sc == "otherproc":
    if "/clear" in typed:
        pid, sid = child, C
elif sc == "switch":          # another session takes the pane after the first check
    sid = A if calls == 1 else B
elif sc == "switchlate":      # another session takes the pane while /clear sits in the prompt
    sid = A if calls <= 2 else B
print(json.dumps([{"kind": "interactive", "pid": pid, "sessionId": sid, "status": status, "cwd": D, "name": "fake"}]))
