#!/usr/bin/env python3
"""Stop hook: when the context passes a token limit, ask Claude to run save-clear at the end of the turn.

The limit is the plugin option context_cap_tokens (or $SAVE_CLEAR_CAP_TOKENS); default 150000,
0 turns it off. It only acts when Claude ends its turn, never in the middle of a task.
It does nothing when:
- the session is headless (claude -p or the Agent SDK), or the stop hook is already active;
- this session already armed its automatic /clear (by session id, or by job for `claude --bg`), or it
  armed a resume in the last 15 minutes (the other Stop hook, stop.py, may have just consumed the
  /clear request while both hooks run in parallel), or it is the desktop app relay session;
- it already asked in this session and the context has not grown 25k tokens since. When the context
  drops below the limit again (a compaction), the next crossing asks again;
- a message from the user is waiting in the queue: answering it comes first (the next end of turn asks);
- this turn's reply is long (the user is probably still reading it): it waits for a shorter turn, at most
  3 turns in a row, then asks anyway. The reply's length comes from the hook input too (last_assistant_message): the
  transcript can still lack the last reply when this hook runs.
When it asks, Claude starts with `save-clear ask`: in a tmux terminal the "clear now?" question comes
BEFORE the save, so "wait" keeps the screen as it is and nothing is saved or cleared.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))
import resume  # noqa: E402
from common import (BIN, STATE, clear_key, clear_path, log, long_reply_chars, now_ms, queued_user_messages,  # noqa: E402
                    read_hook_input, read_json, reply_chars, setting, tail_lines, write_json)

DEFAULT_CAP = 150000
REPEAT_AFTER = 25000
RECENT_SAVE_MS = 15 * 60 * 1000
MARK_MAX_AGE_S = 7 * 24 * 3600
CAP_DIR = os.path.join(STATE, "cap")
MAX_DEFERS = 3  # long replies in a row the ask waits for


def cap_tokens():
    raw = setting("context_cap_tokens", str(DEFAULT_CAP)).replace("_", "").replace(",", "")
    try:
        return max(0, int(float(raw)))
    except ValueError:
        log("cap", f"bad context_cap_tokens {raw!r}; using {DEFAULT_CAP}")
        return DEFAULT_CAP


def last_context(transcript):
    """Tokens in the context at the last main-thread reply (input + cache read + cache write)."""
    for line in reversed(tail_lines(transcript, 4 * 1024 * 1024)):
        if '"usage"' not in line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict) or d.get("isSidechain"):
            continue
        msg = d.get("message")
        u = msg.get("usage") if isinstance(msg, dict) else None
        if not isinstance(u, dict):
            continue
        total = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                  "cache_creation_input_tokens"))
        if total:  # a synthetic reply (API error, interrupt) has all zeros: not the context size
            return total
    return 0


def is_relay():
    host = os.environ.get("CLAUDE_CODE_HOST_SESSION_ID")
    relay = read_json(os.path.join(STATE, "relay.json"))
    return bool(host and isinstance(relay, dict) and relay.get("local_id") == host)


def saved_recently(sid):
    """This session armed a resume a moment ago: it is in the middle of its own save-clear."""
    host = os.environ.get("CLAUDE_CODE_HOST_SESSION_ID")
    now = now_ms()
    for e in resume.read_entries() or []:
        mine = e.get("session_id") == sid or (host and e.get("app_session") == host)
        if mine and now - int(e.get("ts") or 0) < RECENT_SAVE_MS:
            return True
    return False


def prune_marks():
    try:
        for n in os.listdir(CAP_DIR):
            p = os.path.join(CAP_DIR, n)
            if time.time() - os.path.getmtime(p) > MARK_MAX_AGE_S:
                os.unlink(p)
    except OSError:
        pass


def main():
    cap = cap_tokens()
    if not cap:
        return
    if (os.environ.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk"):
        return
    hook = read_hook_input()
    if hook.get("stop_hook_active"):
        return
    sid = str(hook.get("session_id") or "")
    tp = hook.get("transcript_path")
    if not sid or not tp or not os.path.isfile(tp):
        return
    job = os.path.basename(os.environ.get("CLAUDE_JOB_DIR") or "")
    armed = [clear_path(clear_key(sid))] + ([clear_path(clear_key(job=job))] if job else [])
    if is_relay() or any(os.path.exists(p) for p in armed) or saved_recently(sid):
        return
    ctx = last_context(tp)
    mark = os.path.join(CAP_DIR, re.sub(r"[^A-Za-z0-9_-]", "", sid)[:120] + ".json")
    if ctx < cap:
        if ctx:  # back under the limit (compaction): the next crossing asks again
            for p in (mark, mark[:-len(".json")] + ".defer"):
                try:
                    os.unlink(p)
                except OSError:
                    pass
        return
    prev = read_json(mark)
    prev = int(prev.get("ctx") or 0) if isinstance(prev, dict) else 0
    if prev and ctx < prev + REPEAT_AFTER:
        return
    if queued_user_messages(tp):
        log("cap", f"session {sid[:8]} at {ctx} tokens: a message from the user is waiting in the queue; "
                   "not asking now")
        return
    os.makedirs(CAP_DIR, exist_ok=True)
    defer = mark[:-len(".json")] + ".defer"
    last = hook.get("last_assistant_message")
    chars, long_at = max(reply_chars(tp), len(last) if isinstance(last, str) else 0), long_reply_chars()
    deferred = read_json(defer)
    deferred = int(deferred.get("n") or 0) if isinstance(deferred, dict) else 0
    if long_at and chars >= long_at and deferred < MAX_DEFERS:
        write_json(defer, {"n": deferred + 1})
        log("cap", f"session {sid[:8]} at {ctx} tokens: this reply is long ({chars} chars), the user may be "
                   f"reading it; not asking now ({deferred + 1} of {MAX_DEFERS})")
        return
    try:
        os.unlink(defer)
    except OSError:
        pass
    prune_marks()
    write_json(mark, {"ctx": ctx, "cap": cap})
    log("cap", f"session {sid[:8]} at {ctx} tokens (limit {cap}): asked for save-clear")
    ask = f"python3 \"{os.path.join(BIN, 'save-clear')}\" ask"
    print(json.dumps({
        "decision": "block",
        "reason": (f"save-clear: the context is at {round(ctx / 1000)}k tokens (limit {round(cap / 1000)}k) "
                   "and this turn's task is done. Run the save-clear skill now in \"save and clear\" mode "
                   f"(memory + snapshot with findings, plan, files changed and next step; arm the resume and "
                   f"the automatic /clear). Start with its step 0: run `{ask}` and do what it prints (it may "
                   "ask the user \"clear now?\" first; on \"wait\", still save, but do not clear). If you ended the turn with "
                   "a question to the user, put that question in the snapshot's next steps. Do not start new "
                   "work first."),
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never break the session over this hook
        log("cap", f"error: {e!r}")
    sys.exit(0)
