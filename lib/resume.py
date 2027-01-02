"""Auto-resume: arm (from the skill) and deliver (from the SessionStart hook).

The flag records who armed it, so only that session gets the summary back:
  {snapshot, session_id, cwd, app_session, entrypoint, pid, job, ts}
With resumes pending from several sessions, the file holds a list and each session takes only its
own entry. A global flag would hand the summary to whichever session starts first, in any folder.
"""
import json
import os
import re
import time

from common import (BIN, app_host, RESUME_FLAG, RESUME_LOCK, ANSWERS_SECTION, REQUESTS_SECTION, RULES_SECTION, RUNNING_SECTION, STOPPED_SECTION, ensure_state, language, locked, log, now_ms,
                    PROMISES_SECTION, read_json, without_fences, write_json)

MAX_AGE_MS = 7 * 24 * 3600 * 1000  # older entries are dropped undelivered
T3_PENDING = "pending"  # t3_thread while `t3 thread start` runs: the new thread id is not known yet
T3_WAIT_MS = 60 * 1000  # a pending mark older than this is a failed start: T3 sessions stop waiting for it


def _short(s):
    s = str(s or "")
    return s[:14] if s.startswith("local_") else (s[:8] or "-")


def norm_dir(d):
    if not d:
        return ""
    try:
        d = os.path.realpath(d)
    except OSError:
        pass
    return d.rstrip("/") or "/"


def read_entries():
    """[] = no flag; None = unreadable."""
    if not os.path.exists(RESUME_FLAG):
        return []
    v = read_json(RESUME_FLAG)
    if v is None:
        return None
    return [e for e in (v if isinstance(v, list) else [v]) if isinstance(e, dict) and e.get("snapshot")]


def write_entries(entries):
    if not entries:
        try:
            os.unlink(RESUME_FLAG)
        except OSError:
            pass
        return
    ensure_state()
    write_json(RESUME_FLAG, entries[0] if len(entries) == 1 else entries)


def too_old(e, now):
    return now - int(e.get("ts") or 0) > MAX_AGE_MS


def same_owner(a, b):
    if a.get("app_session") or b.get("app_session"):
        return a.get("app_session") == b.get("app_session")
    if a.get("job") or b.get("job"):
        return a.get("job") == b.get("job")
    return bool(a.get("session_id")) and a.get("session_id") == b.get("session_id") or \
        bool(a.get("pid")) and a.get("pid") == b.get("pid")


def match(e, hook, env, now):
    """(ok, why): is this new session the one that armed entry e?"""
    src = hook.get("source") or "startup"
    # T3 Code: the "clear" started a new thread for this summary; only that thread takes it (any folder:
    # the thread id is unique, and a thread may run in a worktree of the project).
    if e.get("t3_thread"):
        here = env.get("T3CODE_THREAD_ID") or ""
        if e["t3_thread"] == T3_PENDING:
            return False, "T3 thread still being started"
        if here == e["t3_thread"] and src in ("startup", "clear"):
            return True, f"T3 thread {here}"
        return False, f"for T3 thread {e['t3_thread']}, this is {here or 'not a T3 thread'}"
    ecwd = norm_dir(e.get("cwd"))
    dirs = [norm_dir(d) for d in (hook.get("cwd"), env.get("CLAUDE_PROJECT_DIR")) if d]
    if not ecwd or not any(d == ecwd or ecwd.startswith(d + "/") for d in dirs):
        return False, f"other folder ({e.get('cwd') or 'flag has no folder'})"
    # The same conversation coming back (resume, compact) still has its context: keep it for the /clear
    if src not in ("startup", "clear"):
        return False, f"source {src}: old conversation, still has its context"
    if e.get("session_id") and hook.get("session_id") == e.get("session_id"):
        return False, "same conversation, still has its context"
    # Desktop app: a clear opens a new transcript in a new process; the host session id stays
    if e.get("app_session"):
        host = app_host(env)
        if host == e["app_session"]:
            return True, f"same app session ({_short(host)})"
        return False, f"armed by app session {_short(e['app_session'])}, this is {_short(host)}"
    if e.get("job"):
        job = os.path.basename(env.get("CLAUDE_JOB_DIR") or "")
        return (True, f"same job {job}") if job == e["job"] else (False, f"armed by job {e['job']}")
    # Terminal or IDE: /clear happens in the SAME process (a recycled pid with source startup does not pass)
    if e.get("pid"):
        if src == "clear" and str(env.get("CLAUDE_PID") or "") == str(e["pid"]):
            return True, f"/clear in the same process (pid {e['pid']})"
        return False, f"armed by process {e['pid']}; this is {env.get('CLAUDE_PID') or '?'} with source {src}"
    # No process id, app session or job: a folder and an age cannot tell two sessions apart
    return False, f"armed without a process id ({e.get('entrypoint') or 'cli'}): not delivered automatically"


def arm(snapshot, session_id=None, env=None):
    """Record a resume for the calling session. Returns (ok, message)."""
    env = os.environ if env is None else env
    snap = os.path.abspath(os.path.expanduser(snapshot or ""))
    if not snapshot or not os.path.isfile(snap):
        return False, f"save-clear: snapshot not found: {snapshot or '(missing path)'}. Resume NOT armed."
    now = now_ms()
    e = {
        "snapshot": snap,
        "session_id": env.get("CLAUDE_CODE_SESSION_ID") or session_id or None,
        "cwd": norm_dir(env.get("CLAUDE_PROJECT_DIR") or os.getcwd()),
        "app_session": app_host(env),
        "entrypoint": env.get("CLAUDE_CODE_ENTRYPOINT") or "cli",
        "pid": int(env["CLAUDE_PID"]) if (env.get("CLAUDE_PID") or "").isdigit() else None,
        "job": os.path.basename(env["CLAUDE_JOB_DIR"]) if env.get("CLAUDE_JOB_DIR") else None,
        "ts": now,
    }
    with locked(RESUME_LOCK):  # read, change and write back as one step: concurrent arms keep every entry
        old = read_entries() or []
        keep = [x for x in old if not same_owner(x, e) and not too_old(x, now)]
        write_entries(keep + [e])
        back = read_entries() or []
    if not any(x.get("snapshot") == snap and x.get("ts") == now for x in back):
        return False, f"save-clear: the resume flag was not written (check {RESUME_FLAG})."
    ids = f"session {_short(e['session_id'])}"
    if e["app_session"]:
        ids += f", app {_short(e['app_session'])}"
    if e["pid"]:
        ids += f", pid {e['pid']}"
    queued = f"; {len(keep)} from other sessions queued" if keep else ""
    log("resume", f"armed {os.path.basename(snap)} by {ids}, folder {e['cwd']}, {e['entrypoint']}{queued}")
    msg = f"auto-resume armed: {os.path.basename(snap)} for this session only ({ids}; folder {e['cwd']})."
    if not (e["app_session"] or e["pid"] or e["job"]):
        msg += (f"\nwarning: no process id or app session id, so this summary is NOT delivered automatically. "
                f"After the /clear, ask Claude to read {snap}.")
    return True, msg


def bind_t3(session_id, thread):
    """Point this session's newest resume entry at a T3 thread (T3_PENDING while it starts, None to undo).
    Returns the entry, or None when this session armed no resume."""
    with locked(RESUME_LOCK):
        entries = read_entries() or []
        mine = [e for e in entries if session_id and e.get("session_id") == session_id]
        if not mine:
            return None
        e = max(mine, key=lambda x: int(x.get("ts") or 0))
        if thread:
            e["t3_thread"], e["t3_ts"] = thread, now_ms()
        else:
            e.pop("t3_thread", None)
            e.pop("t3_ts", None)
        write_entries(entries)
    log("resume", f"{os.path.basename(e['snapshot'])} of session {_short(session_id)}: "
                  + (f"for T3 thread {thread}" if thread else "T3 thread unbound"))
    return e


def t3_pending(env):
    """True while a resume entry waits for its T3 thread id (a T3 session start should wait a moment)."""
    if not env.get("T3CODE_THREAD_ID"):
        return False
    now = now_ms()
    return any(e.get("t3_thread") == T3_PENDING and now - int(e.get("t3_ts") or 0) < T3_WAIT_MS
               for e in (read_entries() or []))


def _readable(path):
    try:
        with open(path, encoding="utf8") as f:
            f.read(1)
        return True
    except (OSError, TypeError, ValueError):
        return False


def take(hook, env, now):
    """Find and remove this session's entry. Returns (entry or None, why)."""
    with locked(RESUME_LOCK):  # an arm in another session waits instead of being overwritten
        return _take(hook, env, now)


def _take(hook, env, now):
    entries = read_entries()
    if entries is None or (os.path.exists(RESUME_FLAG) and not entries):
        log("resume", "resume flag unreadable or empty: deleted")
        write_entries([])
        return None, ""
    live = [e for e in entries if not too_old(e, now)]
    if len(live) < len(entries):
        log("resume", f"dropped {len(entries) - len(live)} resume(s) older than 7 days")
    who = (f"session {_short(hook.get('session_id'))} app {_short(env.get('CLAUDE_CODE_HOST_SESSION_ID'))} "
           f"source {hook.get('source') or '?'} folder {hook.get('cwd') or '?'}")
    misses = []
    for i, e in enumerate(live):
        ok, why = match(e, hook, env, now)
        if ok and not _readable(e.get("snapshot")):
            # Remove the entry only once its snapshot can be read: a later SessionStart can still take it.
            log("resume", f"snapshot unreadable for {who}: {e.get('snapshot')}. Flag kept.")
            if len(live) < len(entries):
                write_entries(live)
            return None, ""
        if ok:
            write_entries(live[:i] + live[i + 1:])
            log("resume", f"delivered {os.path.basename(e['snapshot'])} to {who} ({why})")
            return e, why
        misses.append(f"{os.path.basename(e['snapshot'])}: {why}")
    if len(live) < len(entries):
        write_entries(live)
    if live:
        log("resume", f"not delivered to {who} - {'; '.join(misses)}. Flag kept.")
    return None, ""


STOPPED_RE = re.compile(r"^" + re.escape(STOPPED_SECTION) + r"\b[^\n]*\n(.*?)(?=^#{1,2} |\Z)", re.M | re.S | re.I)
NONE_WORDS = {"", "none", "nothing", "-", "n/a"}


RUNNING_RE = re.compile(r"^" + re.escape(RUNNING_SECTION) + r"\b[^\n]*\n(.*?)(?=^#{1,2} |\Z)", re.M | re.S | re.I)


def _lists_items(summary, rx, section):
    m = rx.search(summary)
    if not m:
        return False
    heading = summary[m.start():].split("\n", 1)[0]
    words = [ln.strip(" \t-*").strip(".").lower() for ln in m.group(1).splitlines()]
    words += [heading[len(section):].strip(" ():.").lower()]  # "## Stopped background tasks (none)"
    return any(w not in NONE_WORDS for w in words)


def stopped_tasks(summary):
    """True when the snapshot's stopped-tasks section lists at least one task (not just "none")."""
    return _lists_items(summary, STOPPED_RE, STOPPED_SECTION)


def running_subagents(summary):
    """True when the snapshot's running-subagents section lists at least one subagent."""
    return _lists_items(summary, RUNNING_RE, RUNNING_SECTION)


ANSWERS_RE = re.compile(r"^" + re.escape(ANSWERS_SECTION) + r"\b[^\n]*\n(.*?)(?=^#{1,2} |\Z)", re.M | re.S | re.I)
AFTER_SECTION = "## After the save"
AFTER_RE = re.compile(r"^" + re.escape(AFTER_SECTION) + r"\b[^\n]*\n(.*?)(?=^#{1,2} |\Z)", re.M | re.S | re.I)


def answers_given(summary):
    """True when the snapshot lists answers to messages the user sent during the save."""
    return _lists_items(summary, ANSWERS_RE, ANSWERS_SECTION)


def after_save(summary):
    """True when the snapshot has an "After the save" section with content."""
    return _lists_items(summary, AFTER_RE, AFTER_SECTION)


def section_re(heading, depth=6):
    """A heading pattern and its body up to the next heading through the given depth."""
    return re.compile("^" + heading + rf"[^\n]*\n(.*?)(?=^[ \t]*#{{1,{depth}}}(?:[ \t]|$)|\Z)", re.M | re.S | re.I)


REQUESTS_RE = section_re(re.escape(REQUESTS_SECTION) + r"\b", 2)
PROMISES_RE = section_re(re.escape(PROMISES_SECTION) + r"\b")
ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(.*)$")


def request_lines(body):
    """Skip subheadings and their introductory prose, keeping offsets for the quote check."""
    intro = False
    for ln in body.splitlines(True):
        if re.match(r"^\s*#{3,6}(?:\s|$)", ln):
            intro = True
        elif ITEM_RE.match(ln.lstrip()) or ln.lstrip().startswith(('"', '“', '«')):
            intro = False
        yield " " * len(ln) if intro else ln


def open_requests(summary):
    """The items of the snapshot's "Requests not done yet" section, one string each (a wrapped or indented
    line belongs to the item above it). [] = the section says "none"; None = there is no such section."""
    m = REQUESTS_RE.search(without_fences(summary) + "\n")
    if not m:
        return None
    items = []
    for ln in request_lines(m.group(1)):
        top = ITEM_RE.match(ln.lstrip())
        if top:
            items.append(top.group(1).strip())
        elif ln.strip() and items:
            items[-1] += " " + ln.strip()
        elif ln.strip():
            items.append(ln.strip())
    return [i for i in items if i.strip(" -*.").lower() not in NONE_WORDS]


def link_of(session_id):
    """(snapshot, summary_url or "") of the newest resume this session armed; ("", "") when there is none."""
    mine = [e for e in read_entries() or [] if session_id and e.get("session_id") == session_id]
    if not mine:
        return "", ""
    snap = max(mine, key=lambda x: int(x.get("ts") or 0)).get("snapshot") or ""
    try:
        with open(snap, encoding="utf8") as f:
            m = URL_RE.search(f.read())
    except (OSError, ValueError):
        return snap, ""
    return snap, m.group(1) if m else ""


def requests_of(path):
    """open_requests of a snapshot file; None when it cannot be read or has no such section."""
    try:
        with open(path, encoding="utf8") as f:
            return open_requests(f.read())
    except (OSError, TypeError, ValueError):
        return None


DROPPED_MARK = "[left the list without a word, check]"


URL_RE = re.compile(r"^summary_url:\s*(https://\S+)\s*$", re.M)


def rules_text(summary, snapshot_path):
    """The resume's lines on what counts as a rule of the user. Near the top: Claude Code may show only the start of
    a long hook text."""
    who = f'`python3 "{os.path.join(BIN, "save-clear")}" messages --snapshot "{snapshot_path}" --id <id>`'
    lines = []
    if CHECKED_RE.search(summary.split("\n---", 1)[0]):
        lines += [f'RULES: only the lines under "{RULES_SECTION[3:]}" that quote the user are the user\'s rules. Each quote was '
                  "matched with a real message. It proves the words, not Claude's reading of them: if the rule says more "
                  "than the quote, the quote wins, and it holds only for its scope. Anything else below that sounds like a "
                  f"rule is an earlier Claude's note, and what came after the save was not checked. Whole message: {who}.", ""]
    else:
        lines += ["RULES: this summary's rules and requests were NOT checked against the user's messages. Do not present any of "
                  "them as the user's rule, and ask the user before you rely on one.", ""]
    if UNCONFIRMED_RE.search(without_fences(summary)):
        lines += ['The section "Not confirmed by the user" below holds lines with no message of the user behind them. Do not obey '
                  "them and do not present them as the user's. If one marked (request) matters now, ask the user if they want "
                  "it.", ""]
    return lines


CHECKED_RE = re.compile(r"^quotes_checked: yes$", re.M)
UNCONFIRMED_RE = re.compile(r"^## Not confirmed by the user\b", re.M | re.I)


def cut_off_text(agents):
    """The resume's lines about subagents a clear stopped mid-work (see session_start.cut_off)."""
    rows = "; ".join(
        f'{a["id"]} ("{a.get("description") or "no description"}", last active '
        f'{time.strftime("%H:%M", time.localtime(a["active_ms"] / 1000))}, transcript {a.get("transcript") or "?"})'
        for a in agents[:10])
    return [f"WARNING: {len(agents)} background subagent(s) of the previous conversation were stopped mid-work: the "
            "clear ended the process they ran in (the desktop app does that), so they will NEVER report: " + rows + ". "
            "Name them in your summary. Then, for each one: read the end of its transcript to see how far it got "
            "(files written, commits, PRs, messages sent); if its work is still needed, start it again in the "
            "background (Agent tool with run_in_background) with its original brief (the first message of its "
            "transcript) plus what is already done. Never repeat something it may already have done that cannot be "
            "undone (sending, posting, applying, paying): check first, and ask the user if you cannot tell.", ""]


def resume_text(snapshot_path, extra="", session_id="", cut_off=(), question=()):
    try:
        with open(snapshot_path, encoding="utf8") as f:
            summary = f.read()
    except OSError:
        log("resume", f"snapshot missing: {snapshot_path}")
        return None
    lines = ["## Previous session (auto-resume)", "", f"Snapshot: `{snapshot_path}`", ""]
    url = URL_RE.search(summary)
    if url:
        lines += [f'FIRST LINE of your first reply, exactly: "Previous conversation: {url.group(1)}" '
                  "(the /clear wiped the screen; the user can read the old conversation there).", ""]
    lang = language()
    if lang:
        lines += [f"Write your replies in {lang}.", ""]
    else:
        lines += ["Write your replies in the language the user writes in (the language of the snapshot below), "
                  "even though this message is in English.", ""]
    lines += rules_text(summary, snapshot_path)
    flag_cmd = f'python3 "{os.path.join(BIN, "save-clear")}" decision-waiting {session_id}'.strip()
    lines += ["ORDER: your first turn after the /clear ends with the summary as a plain TEXT message and NO "
              "AskUserQuestion (or any other question dialog) in that turn. On a phone (Remote Control) and in the "
              "app, the question dialog hides the text written before it, and the user never sees the summary. "
              "If a decision is waiting (something the user has to choose or approve), do NOT ask it now and do "
              f"not announce it in the text. Before writing the summary, run once: `{flag_cmd}` (nothing else: "
              "no extra text about it). When the turn ends, save-clear sends you a second message by itself "
              '("save-clear: pending questions"); ask the waiting decisions then, with AskUserQuestion. '
              "If no decision is waiting, do not run it: nothing follows the summary.", ""]
    if question:
        lines += ["OPEN QUESTION: a question dialog was waiting for the user when the idle save closed it. The user did NOT "
                  "answer or decline it. Say in the summary that it is still open. The second message follows by itself "
                  "(no need to run the command above); then ask it again with AskUserQuestion, exactly as it was: "
                  + json.dumps({"questions": question}, ensure_ascii=False), ""]
    if answers_given(summary):
        lines += [f'The user sent messages during the save and you answered them, but the /clear wiped those answers '
                  f'from the screen (section "{ANSWERS_SECTION[3:]}" below). Right at the start of your first reply '
                  "(after the first line above, if any), before the rest of the summary, show each message with its "
                  "answer, and say they were erased from the screen by the /clear.", ""]
    elif after_save(summary):
        lines += [f'The section "{AFTER_SECTION[3:]}" below may hold answers to messages the user sent during the '
                  "save. The /clear wiped those answers from the screen: if it does, show each message with its "
                  "answer right at the start of your first reply, before the rest of the summary, and say they were "
                  "erased by the /clear. Ignore subagent lines for this.", ""]
    if open_requests(summary):
        who = ("The user asked for things that are not done yet" if CHECKED_RE.search(summary.split("\n---", 1)[0])
               else "These open requests need checking against the user's messages")
        lines += [f'{who} (section "{REQUESTS_SECTION[3:]}" below). Name '
                  "each one in a few words in your summary. Keep the list for the whole session: an item leaves it "
                  "only when it is done and checked, or when the user cancels it. The list is a reminder, not a "
                  "new go-ahead: the user's standing rules and any approval an item still needs apply.", ""]
    if _lists_items(without_fences(summary), PROMISES_RE, PROMISES_SECTION):
        lines += [f'Name each open promise under "{PROMISES_SECTION[3:]}" separately from the user\'s requests. '
                  "Promises and settled results are Claude's own notes. Check results before relying on them.", ""]
    if stopped_tasks(summary):
        lines += [f'The previous session stopped background tasks before the /clear (section "{STOPPED_SECTION[3:]}" '
                  "below). Name them in your summary, and say which ones need to be started again.", ""]
    if running_subagents(summary):
        lines += [f'Subagents of the previous session were still running at the save (section '
                  f'"{RUNNING_SECTION[3:]}" below). A result already listed under "After the save" came in before '
                  "the clear. The others keep running: each result arrives in THIS conversation "
                  "as a task notification with the subagent's id; one may already be here, before this text, "
                  "if it finished during the /clear. Look for those first. Name them in your summary. When a result "
                  "arrives, find its line in that section by id, check what it claims (PR, commit, CI, files) "
                  "and do the follow-up that line names (install, test, tell the user). If one never reports, "
                  "check its branch, worktree or PR before starting it again from its brief."
                  + (" The ones in the WARNING below were stopped and will not report." if cut_off else ""), ""]
    if cut_off:
        lines += cut_off_text(list(cut_off))
    if extra:
        lines += ["## From your on_resume_command (do this first)", "", extra, ""]
    lines += [summary, "", "---",
              "Continue from the point above. If the user brings a completely new topic, ignore this "
              "context and do what they ask."]
    return "\n".join(lines)
