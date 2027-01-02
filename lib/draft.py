"""A draft left in the prompt at an idle save: save its text, move it aside, and let it come back.

Claude Code's own stash (Ctrl+S) does the moving: it empties the prompt and puts the text back by itself
after the next submit, also when that submit is /clear (checked live on 2.1.358: several lines, long and
wrapped text, pasted text and images all came back whole). So the draft is never deleted by save-clear, and
it returns even if save-clear dies half way.

The stash lives only in Claude Code's memory, so the exact text goes to disk first. The screen cannot give
it (wraps, trailing spaces, hidden rows), but Claude Code can: a double Esc writes the prompt to
history.jsonl and empties it, and the Up key brings it back. Nothing is pressed until every check passes:
  capture()  double Esc -> exact text from history.jsonl -> our copy (0600) -> Up -> same text on screen
  stash()    Ctrl+S -> the prompt is empty and Claude Code says "draft stashed"
  unstash()  Ctrl+S on an empty prompt -> the draft is back (used when nothing gets submitted)

Pasted text and images are only a label in history.jsonl ("[Pasted text #1 +9 lines]"), so they cannot be
copied to disk: such a draft is left alone.
"""
import json
import os
import re
import time

from common import (HOME, STATE, is_terminal_reply, log, now_ms, prompt_block, prompt_box, prompt_holds, read_json,
                    squash, tail_lines, write_json)

DIR = os.path.join(STATE, "drafts")
KEEP_S = 7 * 24 * 3600
CARRY_MS = 60 * 60 * 1000  # the save, the /clear and the resume are long over by then
LABEL = re.compile(r"\[(?:Pasted text|Image|\.\.\.Truncated text|\W*Team setup guide) #\d+")
VIM = re.compile(r"-- (?:INSERT|NORMAL|VISUAL)\b")
STASHED = re.compile(r"(?:^|\s)draft stashed\s*$")
ESC_HINT = re.compile(r"(?:^|\s)esc again to clear\s*$", re.I)


def config_dir():
    return os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude"))


def history_file():
    return os.environ.get("SAVE_CLEAR_HISTORY_FILE") or os.path.join(config_dir(), "history.jsonl")


def noted(screen, rx):
    """Claude Code's short note near the input box (right side, above or below it)."""
    box = prompt_box(screen)
    return bool(box) and any(rx.search(ln.rstrip()) for ln in box["around"])


def has_stash(screen):
    return noted(screen, STASHED)


def empty(screen):
    return prompt_block(screen) == ""


def wait_for(screen, test, seconds, step=0.1):
    """The first screen that passes `test`, or None after `seconds`."""
    end = time.time() + seconds
    while True:
        s = screen()
        if test(s):
            return s
        if time.time() >= end:
            return None
        time.sleep(step)


def rebound():
    """True when the user's own key bindings may have changed Ctrl+S, Esc or Up."""
    try:
        with open(os.path.join(config_dir(), "keybindings.json"), encoding="utf-8") as f:
            text = f.read().lower()
    except OSError:
        return False
    return any(re.search(rx, text) for rx in (r'"ctrl\+s"', r'"chat:stash"', r'"(?:escape|esc)(?: (?:escape|esc))?"', r'"up"'))


def records_history(sid):
    """True when Claude Code writes this session's prompts to history.jsonl (it can be turned off)."""
    return any(f'"{sid}"' in ln for ln in tail_lines(history_file(), 8 * 1024 * 1024))


def blocker(screen_text, sid):
    """Why this draft cannot be copied exactly, or ''. Presses nothing."""
    box = prompt_box(screen_text)
    if "\x1b" not in screen_text:
        return "the screen has no colors, so a draft cannot be told from the hint (check NO_COLOR in tmux)"
    if not box:
        return "the input box cannot be read on this screen"
    if LABEL.search(prompt_block(screen_text)):
        return "it holds pasted text or an image, which cannot be copied to disk"
    if box["clipped"] and len(squash(prompt_block(screen_text))) < 20:
        return "too little of it is on the screen"
    if has_stash(screen_text):
        return "another draft is already stashed, and a second one would replace it"
    if any(VIM.search(ln) for ln in box["around"]):
        return "the prompt is in vim mode"
    if rebound():
        return "the keys it needs are rebound in keybindings.json"
    if not records_history(sid):
        return "Claude Code does not record this session's prompts"
    return ""


def _history_entry(offset, sid, screen_text):
    """The exact text of a prompt this session added to history.jsonl after `offset`, when it is the one
    that was on the screen; else None."""
    try:
        with open(history_file(), "rb") as f:
            f.seek(offset)
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for ln in reversed(lines):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        text = d.get("display") if isinstance(d, dict) else None
        if isinstance(text, str) and d.get("sessionId") == sid and prompt_holds(screen_text, text):
            return text
    return None


def write_copy(text, sid):
    """The draft's own file, readable by the user only. Returns its path."""
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    for n in os.listdir(DIR):
        p = os.path.join(DIR, n)
        try:
            if time.time() - os.path.getmtime(p) > KEEP_S:
                os.unlink(p)
        except OSError:
            pass
    path = os.path.join(DIR, f"{time.strftime('%Y%m%d-%H%M%S')}-{sid[:8]}-{os.getpid()}.txt")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    with open(path, encoding="utf-8", newline="") as f:
        if f.read() != text:
            raise OSError("the copy does not match")
    return path


def capture(keys, screen, sid, pid):
    """Copy the prompt's exact text to disk and leave it in the prompt. Returns (path, why-not)."""
    first = screen()
    why = blocker(first, sid)
    if why:
        return "", why
    time.sleep(1)
    look = prompt_block(screen())
    if look != prompt_block(first):
        return "", "someone is typing"
    offset = os.path.getsize(history_file())
    keys("Escape")
    # The note shows that Claude Code took the first Esc as "clear the prompt". Without it a second Esc could
    # mean something else (on an empty prompt it opens the rewind menu).
    if not wait_for(screen, lambda s: prompt_block(s) == look and noted(s, ESC_HINT), 0.6, 0.05):
        return "", "Claude Code did not offer to clear the prompt"
    keys("Escape")
    if not wait_for(screen, empty, 2):
        return "", "someone is typing"
    text, end = None, time.time() + 4
    while text is None and time.time() < end:
        text = _history_entry(offset, sid, first)
        if text is None:
            time.sleep(0.1)
    path = ""
    if text is not None:
        try:
            path = write_copy(text, sid)
        except OSError as e:
            log("draft", f"copy not written: {e!r}")
    if not empty(screen()):
        return "", f"someone is typing; the draft is in {path or history_file()}"
    keys("Up")
    if not wait_for(screen, lambda s: prompt_block(s) == look, 3):
        if text is None or not empty(screen()) or not type_back(keys, screen, text):
            return "", f"the draft did not come back by itself; its text is in {path or history_file()}"
    if not path:
        return "", "its exact text could not be copied"
    write_json(record_path(pid), {"ts": now_ms(), "path": path})
    os.chmod(record_path(pid), 0o600)
    return path, ""


def record_path(pid):
    return os.path.join(DIR, f"{int(pid)}.json")


def carried(pid):
    """{"text", "path"} of the draft an idle save carries in this Claude process (a /clear keeps the
    process), or None."""
    r = read_json(record_path(pid)) if pid else None
    if not isinstance(r, dict) or now_ms() - int(r.get("ts") or 0) > CARRY_MS:
        return None
    try:
        with open(r.get("path") or "", encoding="utf-8", newline="") as f:
            return {"text": f.read(), "path": r["path"]}
    except OSError:
        return None


def carried_on(screen_text):
    """carried(), for a caller that only knows the screen: the prompt holds exactly a carried draft."""
    try:
        pids = [n[:-len(".json")] for n in os.listdir(DIR) if re.fullmatch(r"\d+\.json", n)]
    except OSError:
        return None
    return next((d for d in map(carried, pids) if d and prompt_holds(screen_text, d["text"])), None)


def stash(keys, screen, text):
    """Move the draft out of the prompt with Claude Code's stash. '' = moved, and proven on the screen."""
    s = screen()
    if not prompt_holds(s, text):
        return "the prompt changed"
    if has_stash(s):
        return "another draft is already stashed"
    keys("C-s")
    if wait_for(screen, lambda s: empty(s) and has_stash(s), 2):
        return ""
    if empty(screen()):
        keys("C-s")  # empty but not announced: take it back
        wait_for(screen, lambda s: not empty(s), 2)
    return "the draft could not be stashed"


def unstash(keys, screen):
    """Nothing was submitted: bring the stashed draft back into the empty prompt. True = it is back."""
    s = screen()
    if not (empty(s) and has_stash(s)):
        return False
    keys("C-s")
    return wait_for(screen, lambda s: not empty(s) and not has_stash(s), 2) is not None


def type_back(keys, screen, text):
    """Last resort: type the saved text into the empty prompt, never submitting it. True = it is there."""
    if not empty(screen()) or is_terminal_reply(text):
        return False
    for i, line in enumerate(text.split("\n")):
        if i:
            keys("C-j")  # a new line, never Enter
        for j in range(0, len(line), 400):  # long input in one piece becomes "[Pasted text]"
            piece = line[j:j + 400]
            keys("-l", "--", piece[:-1] + "\\;" if piece.endswith(";") else piece)  # tmux ends a command at a last ";"
    return wait_for(screen, lambda s: prompt_holds(s, text), 3) is not None
