#!/usr/bin/env python3
"""SessionStart hook: hand the saved summary to the session that armed it (after its /clear).

Before that it runs the user's on_resume_command (if set) and adds what it prints.
Also creates your config file (~/.config/save-clear/config.json) from config.example.json when it
is missing, and copies the plugin options to the state folder, so the save-clear command (run from
Bash, where plugin options are not set) sees the same snapshot folder.
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))
import resume  # noqa: E402
from common import (BIN, RESUME_FLAG, RESUME_TURN_DIR, auto_clear_marker, cut_off_subagents, log, now_ms,  # noqa: E402
                    process_start_ms, read_hook_input, read_json, tmux_bin, open_question_path, resume_turn_marker, run_hook_command, save_config, save_pointer,
                    seed_user_config, subagent_dir, transcript_of, user_messages_since, write_json)

T3_WAIT_S = 4  # the hook has 10 s (hooks.json), on_resume_command up to 5; a miss falls back to the first message
RECENT_CUT_MS = 30 * 60 * 1000  # a dead subagent older than this counts only if the snapshot names it


def cut_off(hook, entry):
    """Background subagents of the conversation before the clear that never finished and were last active
    before this process started: the clear ended their process (desktop app) and they will never report.
    In a terminal the /clear keeps the process, so its subagents are alive and none is listed.
    Only recent ones, or ones the snapshot names, so a subagent that died long ago is not brought back."""
    old = entry.get("session_id") or ""
    if not old or old == hook.get("session_id"):
        return []
    tp = hook.get("transcript_path") or ""
    old_tp = os.path.join(os.path.dirname(tp), old + ".jsonl") if tp else ""
    if not (old_tp and os.path.exists(old_tp)):
        old_tp = transcript_of(old)
    if not old_tp:
        return []
    try:
        with open(entry["snapshot"], encoding="utf8") as f:
            summary = f.read()
    except (OSError, KeyError):
        summary = ""
    start = process_start_ms()
    try:
        agents = [a for a in cut_off_subagents(old_tp, old, start)
                  if (start or 0) - a["active_ms"] < RECENT_CUT_MS or a["id"] in summary]
    except Exception as e:
        log("resume", f"subagent check failed: {e!r}")
        return []
    if agents:
        log("resume", f"{len(agents)} subagent(s) of {old[:8]} stopped mid-work by the clear: "
                      + ", ".join(a["id"] for a in agents))
    folder = subagent_dir(old_tp, old)
    return [dict(a, transcript=os.path.join(folder, f"agent-{a['id']}.jsonl")) for a in agents]


def wake_instruction():
    """App sessions only: when the relay's listener is dead (the app was quit or restarted), one session per
    cool-down is asked to wake it. Returns the instruction for Claude, or "" (the usual case)."""
    if not os.environ.get("CLAUDE_CODE_HOST_SESSION_ID"):
        return ""
    relay = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "save-clear-relay")
    try:
        r = subprocess.run([sys.executable, relay, "wake-claim"], capture_output=True, text=True, encoding="utf-8",
                           timeout=5)
    except (OSError, subprocess.SubprocessError) as e:
        log("resume", f"wake-claim failed: {e!r}")
        return ""
    line = r.stdout.strip()
    rid, _, msg = line.partition(" ")
    if r.returncode != 0 or not rid.startswith("local_") or not msg:
        return ""
    return ("save-clear housekeeping, silent: before anything else, make exactly one call: "
            f"mcp__ccd_session_mgmt__send_message with session_id={rid} and message exactly: {msg}\n"
            "Do not write any text about it and do not mention it to the user; then carry on normally. "
            "If that tool is not available, skip it without comment.")


AUTO_CLEAR_FRESH_MS = 120 * 1000  # the automatic clear wrote its marker this recently: it types the request itself


def type_resume_after_manual_clear(hook):
    """A /clear the user typed in a terminal (tmux): nobody types the resume request, so the summary waits for
    the user's next message. Hand the request to save-clear-send (same checks as after the automatic clear:
    this session in the pane, idle, EMPTY prompt, the user wrote nothing). True = handed over."""
    if hook.get("source") != "clear":
        return False
    pane, sid = os.environ.get("TMUX_PANE") or "", hook.get("session_id") or ""
    if not pane or not sid or not tmux_bin():
        return False
    m = read_json(auto_clear_marker(pane))
    if isinstance(m, dict) and now_ms() - int(m.get("ts") or 0) < AUTO_CLEAR_FRESH_MS:
        return False  # the automatic clear: its helper types the request
    try:
        subprocess.Popen([sys.executable, os.path.join(BIN, "save-clear-send"), "tmux", pane, sid,
                          json.dumps({"followup": True, "resume": True, "ts": now_ms()}),
                          str(hook.get("transcript_path") or "")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as e:
        log("resume", f"manual /clear: helper not started: {e!r}")
        return False
    log("resume", f"manual /clear in pane {pane}: the resume request is typed by the helper")
    return True


def closed_question(hook, entry):
    """The questions of a dialog the idle trigger closed in the session that was cleared, or []. Used once.
    Dropped when the user wrote something after it was closed."""
    old = entry.get("session_id") or ""
    path = open_question_path(old)
    q = read_json(path) if old and os.path.exists(path) else None
    if not isinstance(q, dict):
        return []
    try:
        os.unlink(path)
    except OSError:
        pass
    tp = hook.get("transcript_path") or ""
    old_tp = os.path.join(os.path.dirname(tp), old + ".jsonl") if tp else ""
    if user_messages_since(old_tp if os.path.exists(old_tp) else transcript_of(old), int(q.get("ts") or 0)):
        return []
    log("resume", f"the question closed in {old[:8]} is asked again in the 2nd message")
    return q.get("questions") or []


def emit(context, message=""):
    out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if message:
        out["systemMessage"] = message
    print(json.dumps(out))


def main():
    seed_user_config()  # first run after install: create ~/.config/save-clear/config.json (never overwrites)
    save_pointer()
    save_config()
    wake = wake_instruction()
    if not os.path.exists(RESUME_FLAG):
        if wake:
            emit(wake)
        return
    hook = read_hook_input()
    # T3 Code: the thread that is meant to take a summary can start before `t3 thread start` returned its id
    # to the session that armed it. Wait a few seconds for the id (only while such a start is under way).
    deadline = time.time() + T3_WAIT_S
    while resume.t3_pending(os.environ) and time.time() < deadline:
        time.sleep(0.5)
    entry, _ = resume.take(hook, os.environ, now_ms())
    if not entry:
        if wake:
            emit(wake)
        return
    # The user's on_resume_command runs after the /clear; what it prints goes into the context too.
    rc, extra = run_hook_command("on_resume_command", "resume", {
        "SAVE_CLEAR_SNAPSHOT": entry["snapshot"], "SAVE_CLEAR_SESSION_ID": hook.get("session_id") or "",
        "SAVE_CLEAR_PREVIOUS_SESSION_ID": entry.get("session_id") or "",
        "SAVE_CLEAR_PROJECT_DIR": hook.get("cwd") or ""}, timeout=5)
    question = closed_question(hook, entry)
    text = resume.resume_text(entry["snapshot"], extra if rc == 0 else "", hook.get("session_id") or "",
                              cut_off(hook, entry), question)
    if not text:
        if wake:
            emit(wake)
        return
    if hook.get("session_id"):  # the resume turn may not ask questions (hooks/resume_turn_guard.py)
        try:
            os.makedirs(RESUME_TURN_DIR, exist_ok=True)
            marker = {"ts": now_ms(), "snapshot": entry["snapshot"]}
            if question:
                marker["pending"] = True  # a decision is waiting: the 2nd message follows, no need to ask for it
            write_json(resume_turn_marker(hook["session_id"]), marker)
        except OSError as e:
            log("resume", f"resume-turn marker not written: {e!r}")
    typed = type_resume_after_manual_clear(hook)
    emit(text + ("\n\n" + wake if wake else ""),
         "save-clear: summary of the previous session loaded; it shows up by itself in a few seconds."
         if typed else "save-clear: summary of the previous session loaded. Send any message (e.g. ok) to see it.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log("resume", f"error: {e!r}")
    sys.exit(0)
