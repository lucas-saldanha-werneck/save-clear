#!/usr/bin/env python3
# A fake `tmux` for the unit tests. It never talks to a tmux server: it records every call and
# keeps a one-line prompt in a file, so capture-pane shows what was typed since the last Enter.
import json
import os
import sys
import time

D = os.environ.get("FAKE_TMUX_DIR")
if not D:
    sys.exit(1)
args = sys.argv[1:]
calls = os.path.join(D, "tmux-calls.jsonl")
with open(calls, "a") as f:
    f.write(json.dumps(args) + "\n")
TUI = os.path.join(D, "tui.json")


def tui(v):
    """A small model of Claude Code's input box (behavior checked on 2.1.358), used when a test wrote tui.json:
    {"prompt", "stash", "dialog": [lines], "esc": bool, "history": file or "", "session": id, "width": n}."""
    def save():
        with open(TUI, "w", encoding="utf-8") as f:
            json.dump(v, f)

    def draw():
        w, out = v.get("width", 60), ["\u23fa earlier reply", ""]
        line = "\u2500" * w
        if v.get("dialog"):
            out += [line] + v["dialog"]
            out += ["  Send or clear your message to answer \u00b7 ctrl+s to stash"] if v["prompt"] else ["  enter to select \u00b7 esc to cancel"]
            if not v["prompt"]:
                return out
        out += [(" " * (w - 20)) + note for on, note in ((v.get("esc"), "esc again to clear"), (v.get("stash"), "draft stashed")) if on]
        rows = []
        for ln in (v["prompt"] or "").split("\n"):
            rows += [ln[i:i + w - 2] for i in range(0, len(ln), w - 2)] or [""]
        high = v.get("rows", 99)
        top = line if len(rows) <= high else "\u2500\u2500\u2500 \u2191 %d more " % (len(rows) - high) + line[18:]
        first = "\u276f " if len(rows) <= high else "  "
        rows = rows[-high:]
        if not v["prompt"]:
            rows = ["\x1b[2mTry \"fix typecheck errors\"\x1b[0m"]
        return out + [top] + [(first if i == 0 else "  ") + r for i, r in enumerate(rows)] + [line, "  auto mode on"]

    if args[0] == "capture-pane":
        sys.stdout.buffer.write(("\x1b[0m" + "\n".join(draw()) + "\n").encode("utf-8"))
        return
    rest = args[1:]
    if "-t" in rest:
        del rest[rest.index("-t"):rest.index("-t") + 2]
    if rest[:1] == ["-l"]:
        v["prompt"] += " ".join(a for a in rest[1:] if a != "--").replace("\\;", ";")
        v["prompt"] += v.pop("intrude", "")  # the user types at the same moment
        return save()
    for k in rest:
        esc, v["esc"] = v.get("esc"), False
        if k == "Escape" and v.get("dialog"):
            v["dialog"] = None
            with open(v["transcript"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "user", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                                    "message": {"content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}}) + "\n")
            with open(os.environ["FAKE_AGENTS"]) as f:
                listed = f.read()
            with open(os.environ["FAKE_AGENTS"], "w") as f:
                f.write(listed.replace("waiting", "idle"))
        elif k == "Escape" and v["prompt"] and not esc:
            v["esc"] = True
        elif k == "Escape" and v["prompt"]:
            if v.get("history"):
                with open(v["history"], "a", encoding="utf-8") as f:
                    f.write(json.dumps({"display": v["prompt"], "pastedContents": {}, "sessionId": v["session"]}) + "\n")
            v["last"], v["prompt"] = v["prompt"], ""
        elif k == "Escape":
            v["rewind"] = True  # on an empty prompt: the rewind menu, never wanted
        elif k == "Up":
            v["prompt"] = v.get("last") or ""
        elif k == "C-s":
            if v["prompt"]:
                v["stash"], v["prompt"] = v["prompt"], ""
            else:
                v["prompt"], v["stash"] = v.get("stash") or "", None
        elif k == "C-j":
            v["prompt"] += "\n"
        elif k == "BSpace":
            v["prompt"] = v["prompt"][:-1]
        elif k == "Enter":
            if v.get("dialog") and not v["prompt"]:
                v["dialog"], v["answered"] = None, True
            elif v["prompt"]:
                v.setdefault("submitted", []).append(v["prompt"])
                v["prompt"], v["stash"] = v.get("stash") or "", None
    save()


if args and args[0] in ("capture-pane", "send-keys") and os.path.exists(TUI):
    with open(TUI, encoding="utf-8") as f:
        state = json.load(f)
    tui(state)
    sys.exit(0)
if args and args[0] == "list-clients":
    sys.stdout.write(os.environ.get("FAKE_TMUX_CLIENT_ACTIVITY", "") + "\n")
    sys.exit(0)
draft_file = os.path.join(D, "draft.txt")
draft = open(draft_file).read() if os.path.exists(draft_file) else ""
cmd = args[0] if args else ""
if cmd == "list-panes":
    # FAKE_TMUX_PANES: "<pane_pid> <pane_id>" lines, e.g. "4242 %7"
    sys.stdout.write(os.environ.get("FAKE_TMUX_PANES", "").replace(";", "\n") + "\n")
elif cmd == "capture-pane":
    # screen.txt, when a test wrote one, is what the pane shows (e.g. an open question dialog).
    shown = os.path.join(D, "screen.txt")
    if os.path.exists(shown):
        with open(shown, encoding="utf-8") as f:
            sys.stdout.buffer.write(f.read().encode("utf-8"))
    else:
        sys.stdout.buffer.write(("\x1b[0m\n❯ " + draft + "\n").encode("utf-8"))
elif cmd == "send-keys":
    if "Enter" in args and "-l" not in args and os.path.exists(os.path.join(D, "screen.txt")):
        os.unlink(os.path.join(D, "screen.txt"))  # Enter answers the open dialog: it closes
    rest, literal, i = [], False, 1
    while i < len(args):
        if args[i] == "-t":
            i += 2
            continue
        if args[i] == "-l":
            literal = True
        else:
            rest.append(args[i])
        i += 1
    for k in rest:
        if k == "Enter" and not literal:
            if draft.strip() == "/clear" and os.environ.get("FAKE_TMUX_CLEARS") == "1":
                st = os.environ["FAKE_JOB_STATE"]
                with open(st) as f:
                    v = json.load(f)
                v["resumeSessionId"] = "new-conversation-after-clear"
                with open(st, "w") as f:
                    json.dump(v, f)
            draft = ""
        elif k == "C-z" and not literal:
            pass
        elif k == "BSpace" and not literal:
            draft = draft[:-1]
        else:
            draft += k
            queue = os.environ.get("FAKE_TMUX_QUEUE_ON_CLEAR")
            if queue and literal and draft.strip() == "/clear":  # a remote message lands during the pre-Enter delay
                with open(queue, "a") as f:
                    f.write(json.dumps({"type": "queue-operation", "operation": "enqueue",
                                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 1)),
                                        "content": "wait, do not clear yet"}) + "\n")
    with open(draft_file, "w") as f:
        f.write(draft)
sys.exit(0)
