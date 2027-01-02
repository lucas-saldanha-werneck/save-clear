"""What the user really said, read from the session's own transcript (.jsonl), and the check that ties every
standing rule and open request of a snapshot to it.

Why: a summary written after a compaction used to copy its rules from the compaction's summary, and each save
copied the rules of the save before. A guess of Claude, or an answer about one task, became "always". So a line
counts as the user's only when it quotes a message that is in a transcript. An older summary is never a source.

A quote proves that the user said the words, not that the rule means the same. The snapshot keeps the quote next
to the rule so a stretch can be seen.
"""
import functools
import hashlib
import json
import os
import re
import tempfile
import time
import unicodedata

from common import (CONFIRM_HEADER, HOME, NOT_HUMAN, PROMISES_SECTION, REQUESTS_SECTION, RULES_SECTION, SETTLED_SECTION,
                    STATE, UNCONFIRMED_SECTION, _ts_ms, is_resume_text, log, now_ms, read_json, resume_msg,
                    transcript_of, without_fences, write_json)
from resume import DROPPED_MARK, PROMISES_RE, REQUESTS_RE, request_lines, section_re

CHECKED_KEY = "quotes_checked"     # frontmatter line this check writes; the resume trusts no rule without it
RULE_FORMAT = '- <rule> | "<the user\'s exact words>" | <YYYY-MM-DD HH:MM> | scope: <name of the task, or always> | <id>'
REQUEST_FORMAT = '- "<the user\'s exact words>" | <YYYY-MM-DD HH:MM> | <id> | <where it stands>'
MAX_TRIES = 3                      # the third arm-resume in a row moves the failing lines itself and arms
TRIES_MAX_AGE_MS = 60 * 60 * 1000  # an older count belongs to another save
CHAIN_MAX = 200                    # earlier summaries followed at most
BUDGET_S = 40                      # time spent reading earlier transcripts, at most
CUT = "\0"                         # where text that is not the user's was taken out: no quote can match across it

# ----- the user's messages -----

NOT_THE_USER = re.compile(r"^(Another Claude session sent a message:|The \S+ plugin sent a message:|"
                          r"<event |\[Cross-session |\[Image: |Goal check-in)")
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
REMINDER = re.compile(r"<system-reminder>.*?(?:</system-reminder>|\Z)", re.S)
# Claude Code closes a pasted block with the id it opened it with, so pasted text cannot close its own block.
PASTED = re.compile(r"<pasted_content(?P<id> id=\"[^\"]*\")?>(?P<body>.*?)(?:</pasted_content(?P=id)>|\Z)"
                    r"|<pasted_content>.*?(?:</pasted_content>|\Z)", re.S)
QUOTED = re.compile(r"(?:^[ \t]*>[^\n]*(?:\n|\Z))+", re.M)  # "> ..." lines: the user quotes someone else
USER_LINE = re.compile(rb'"type":\s*"(?:user|queued_command|goal_status)"|<command-name>/goal<')
SNAPSHOT_LINE = b"## Previous session (auto-resume)"
OPENED_FROM = re.compile(r"## Previous session \(auto-resume\)\s+Snapshot: `([^`\n]+)`")
TOOL_USE_ID = re.compile(rb'"tool_use_id":\s*"([^"]+)"')


def _raw_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def own_words(raw, custom=None):
    """The user's own words in a message: the arguments of a slash command, no system reminder, no pasted or quoted
    block (CUT + its length + CUT stays in its place). "" when nothing in it is the user's."""
    text = raw.lstrip()
    if text.startswith(("<command-name>", "<command-message>")):
        m = COMMAND_ARGS.search(text)
        text = m.group(1) if m else ""
    text = REMINDER.sub(CUT, text)
    for rx in (PASTED, QUOTED):
        text = rx.sub(lambda m: f"{CUT}{len(m.group(0))}{CUT}\n", text)
    text = text.strip()
    plain = re.sub(CUT + r"(?:\d+" + CUT + ")?", " ", text).strip()
    if not plain or NOT_HUMAN.match(plain) or NOT_THE_USER.match(plain) or is_resume_text(plain, custom):
        return ""
    return text


def _answers_in_text(content, questions):
    """{question: answer} from the tool result's text: '... "<question>"="<answer>", ... . You can now ...'."""
    spots = sorted((content.find(f'"{q}"="'), q) for q in questions if q)
    spots = [(at, q) for at, q in spots if at >= 0]
    out = {}
    for n, (at, q) in enumerate(spots):
        end = spots[n + 1][0] if n + 1 < len(spots) else len(content)
        part = content[at + len(q) + 4:end]
        stop = part.rfind('".') if n + 1 == len(spots) else part.rfind('"')
        out[q] = part[:stop] if stop >= 0 else part
    return out


def _button_messages(d, asked):
    """One message per answered question of an AskUserQuestion result. A question with no answer gives nothing."""
    content = (d.get("message") or {}).get("content")
    for b in content if isinstance(content, list) else []:
        if not (isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in asked) or b.get("is_error"):
            continue
        questions = [q for q in asked[b["tool_use_id"]] if isinstance(q, dict)]
        result = d.get("toolUseResult") if isinstance(d.get("toolUseResult"), dict) else {}
        answers = result.get("answers")
        if not isinstance(answers, dict):
            answers = _answers_in_text(_raw_text(b.get("content")), [str(q.get("question") or "") for q in questions])
        notes = result.get("annotations") if isinstance(result.get("annotations"), dict) else {}
        for n, q in enumerate(questions, 1):
            text = str(q.get("question") or "")
            answer = answers.get(text)
            answer = ", ".join(map(str, answer)) if isinstance(answer, list) else str(answer or "")
            note = notes.get(text)
            note = str(note.get("notes") or "") if isinstance(note, dict) else ""
            options = q.get("options") if isinstance(q.get("options"), list) else []
            first = str(options[0].get("label") or "") if options and isinstance(options[0], dict) else ""
            if q.get("header") == CONFIRM_HEADER and answer == first:
                continue  # "clear now?": the helper presses this one when nobody answers
            if answer.strip() or note.strip():
                yield n, text, "\n".join(x for x in (answer.strip(), note.strip()) if x)


def read_transcript(path):
    """{messages, compactions, opened_from} of one transcript. A message: {id, ts, kind, text, question, session}.
    Reads the file line by line, so a compaction in the middle changes nothing. Never raises."""
    out = {"path": path, "messages": [], "compactions": [], "opened_from": ""}
    session = os.path.basename(path)[:-len(".jsonl")]
    custom, asked, seen, goal = resume_msg(), {}, set(), None
    try:
        f = open(path, "rb")
    except (OSError, TypeError, ValueError):
        return out
    with f:
        for line in f:
            question = b'"AskUserQuestion"' in line
            opened = SNAPSHOT_LINE in line and not out["opened_from"]
            if not (question or opened or USER_LINE.search(line)) or b'"api-request-blob"' in line[:600]:
                continue
            if b'"tool_result"' in line and not question and not opened \
                    and not any(m.decode("utf8", "replace") in asked for m in TOOL_USE_ID.findall(line)):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict) or d.get("isSidechain"):
                continue
            kind, att = d.get("type"), d.get("attachment")
            att = att if isinstance(att, dict) else {}
            msg = d.get("message") if isinstance(d.get("message"), dict) else {}
            if opened and att.get("hookEvent") == "SessionStart":
                m = OPENED_FROM.search("\n".join(_strings(att)))
                out["opened_from"] = m.group(1) if m else ""
            if kind == "assistant":
                for b in msg.get("content") if isinstance(msg.get("content"), list) else []:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion":
                        qs = (b.get("input") or {}).get("questions") if isinstance(b.get("input"), dict) else None
                        asked[b.get("id")] = qs if isinstance(qs, list) else []
                continue
            if att.get("type") == "goal_status":  # /goal: its text is here, and the command record after it is empty
                goal = d if att.get("sentinel") else goal
                continue
            typed_goal = goal and _raw_text(msg.get("content") or d.get("content")).lstrip().startswith("<command-name>/goal<")
            if typed_goal and kind == "system":
                kind, d = "user", dict(d, uuid=goal.get("uuid") or d.get("uuid"))
            queued = kind == "attachment" and att.get("type") == "queued_command"
            if kind != "user" and not queued:
                continue
            ts = _ts_ms(d) or 0
            if d.get("isCompactSummary"):
                out["compactions"].append(ts)
                continue
            origin = d.get("origin") or att.get("origin")
            if d.get("isMeta") or att.get("isMeta") or d.get("textNotTyped") or d.get("hostSaysNotTyped") \
                    or (isinstance(origin, dict) and origin.get("kind") not in (None, "human")):
                continue
            key = str(d.get("uuid") or hashlib.sha1(line).hexdigest())
            if key in seen:
                continue
            seen.add(key)
            base = {"id": "u-" + re.sub(r"[^0-9a-f]", "", key.lower())[:8], "ts": ts, "session": session, "question": ""}
            content = att.get("prompt") if queued else msg.get("content")
            if not queued and isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result"
                                                                for b in content):
                out["messages"] += [dict(base, id=f"{base['id']}.{n}", kind="button", question=q, text=a)
                                    for n, q, a in _button_messages(d, asked)]
                continue
            text = own_words(_raw_text(content), custom)
            if not text and typed_goal:
                text, goal = str(goal["attachment"].get("condition") or "").strip(), None
            if text:
                out["messages"].append(dict(base, kind="queued" if queued else "typed", text=text))
    return out


def _strings(v):
    if isinstance(v, str):
        yield v
        if v.startswith("{"):  # the hook's own output, kept as JSON text
            try:
                yield from _strings(json.loads(v))
            except ValueError:
                pass
    elif isinstance(v, (list, dict)):
        for x in (v.values() if isinstance(v, dict) else v):
            yield from _strings(x)


def when(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts / 1000)) if ts else "(no date)"


def shown(text):
    """The text with a visible mark where a pasted block or a reminder was left out."""
    text = re.sub(CUT + r"(\d+)" + CUT, r"[pasted or quoted block of \1 characters left out: not the user's own words]", text)
    return text.replace(CUT, "")


def tail(m, quote=""):
    """The fields that point at message m, ready to paste into a snapshot line."""
    q = quote or " ".join(shown(m["text"]).split())
    words = f'"{q}"' if not m["question"] else f'"{" ".join(m["question"].split())}" -> "{q}"'
    return f"{words} | {when(m['ts'])} | {m['id']}"


# ----- where the messages come from: this transcript, then the earlier ones -----

def front(text):
    """The snapshot's frontmatter as {key: value}."""
    out = {}
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for ln in lines[1:]:
            if ln.strip() == "---":
                break
            k, sep, v = ln.partition(":")
            if sep:
                out[k.strip()] = v.strip().strip("\"'`").strip()
    return out


def read_text(path, newline=None):
    try:
        with open(path, encoding="utf8", errors="replace", newline=newline) as f:
            return f.read()
    except (OSError, TypeError, ValueError):
        return ""


def _projects_dir():
    return os.path.realpath(os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude"), "projects"))


def _own_transcript(path):
    """The path when it is a transcript Claude Code wrote (<config>/projects/<project>/<id>.jsonl), else ""."""
    if not path or not path.endswith(".jsonl"):
        return ""
    real = os.path.realpath(os.path.expanduser(path))
    return path if os.path.isfile(real) and real.startswith(_projects_dir() + os.sep) else ""


def snapshot_ref(value, here):
    """The path a `previous_snapshot:` value names, or "" (null, a compaction file, no such file)."""
    if not value or value.lower() in ("null", "none", "-") or COMPACT_FILE.search(value):
        return ""
    path = os.path.expanduser(value)
    path = path if os.path.isabs(path) else os.path.join(os.path.dirname(os.path.abspath(here)), path)
    return path if os.path.isfile(path) else ""


class Evidence:
    """The user's messages: this session's transcript first, then the transcripts of the summaries before it."""

    def __init__(self, session_id="", snapshot=""):
        self.cache, self.start, self.incomplete = {}, time.monotonic(), False
        self.first, self.chain, self.walk = snapshot, [], None
        head = front(read_text(snapshot)) if snapshot else {}
        self.current = transcript_of(session_id) or self._transcript(head)

    @staticmethod
    def _transcript(head):
        named = os.path.basename(head.get("transcript") or "")
        return (_own_transcript(head.get("transcript")) or transcript_of(head.get("session_id"))
                or (transcript_of(named[:-len(".jsonl")]) if named.endswith(".jsonl") else ""))

    def read(self, path):
        if path not in self.cache:
            self.cache[path] = read_transcript(path)
        return self.cache[path]

    def transcripts(self):
        """Every transcript of the chain, newest first, each found and read once, when it is first needed."""
        self.walk = self.walk or self._walk()
        n = 0
        while True:
            if n == len(self.chain):
                t = next(self.walk, None)
                if t is None:
                    return
                self.chain.append(t)
            yield self.chain[n]
            n += 1

    def _walk(self):
        """The chain itself. Stops after BUDGET_S."""
        done, seen = set(), set()
        todo = [self.first] if self.first else []
        path = self.current
        while path or todo:
            if path and path not in done:
                done.add(path)
                if len(done) > 1 and time.monotonic() - self.start > BUDGET_S and path not in self.cache:
                    self.incomplete = True
                    return
                t = self.read(path)
                yield t
                opened = snapshot_ref(t["opened_from"], path)
                if opened:
                    todo.append(opened)
            path = ""
            while todo and not path and len(seen) < CHAIN_MAX:
                snap = os.path.realpath(todo.pop(0))
                if snap in seen:
                    continue
                seen.add(snap)
                head = front(read_text(snap))
                path = self._transcript(head)
                before = snapshot_ref(head.get("previous_snapshot"), snap)
                if before:
                    todo.append(before)
            if not path:
                if todo:
                    self.incomplete = True
                return

    def candidates(self, mid):
        for t in self.transcripts():
            for m in t["messages"]:
                if m["id"] == mid:
                    yield m

    def by_id(self, mid, quote="", date=""):
        # The first eight hex digits can collide. Keep the first hit for diagnostics only.
        first = None
        for m in self.candidates(mid):
            first = first or m
            if not quote or (not quote_problem(quote, m) and (not date or _right_date(date, m))):
                return m
        return first

    def with_words(self, quote):
        """The newest message that holds these words, or None."""
        for t in self.transcripts():
            for m in reversed(t["messages"]):
                if not quote_problem(quote, m):
                    return m
        return None


# ----- does a quote match a message? -----

_SAME = {ord(a): b for a, b in zip("\u2018\u2019\u201b\u0060\u00b4\u201c\u201d\u201e\u00ab\u00bb\u2010\u2011\u2012\u2013\u2014\u2212",
                                   "'''''\"\"\"\"\"------")}
NEGATIONS = set("not never without don't dont doesn't didn't isn't aren't can't cannot won't wouldn't shouldn't mustn't "
                "nao nunca jamais sem nem sin tampoco pas ne nicht kein keine keinen nie niemals non senza".split())
# "no" is "not" in English and Spanish, but "in the" in Portuguese
PORTUGUESE = set("nao voce em um uma com isso pra foi tem ao eu".split())
ALWAYS = re.compile(
    r"\b(?:always|never|every ?time|any ?time|from now on|forever|permanent(?:ly)?|as a rule|standing rule|by default|"
    r"in general|(?:every|all|any) (?:sessions?|chats?|conversations?|tasks?|projects?|folders?)|"
    r"sempre|nunca|jamais|toda vez|todas as vezes|d(?:aqui|e agora) (?:pra|para|em) (?:a )?(?:frente|diante)|a partir de agora|"
    r"(?:tod[ao]s?|qualquer) (?:[ao]s? )?(?:sess\w+|conversas?|tarefas?|projetos?|pastas?)|"
    r"siempre|cada vez|todas las veces|de ahora en adelante|a partir de ahora|"
    r"toujours|chaque fois|desormais|dorenavant|immer|nie|niemals|jedes mal|ab jetzt|ogni volta|d'ora in poi)\b"
    r"|\u3044\u3064\u3082|\u5e38\u306b|\u6c7a\u3057\u3066|\u603b\u662f|\u7e3d\u662f|\u6c38\u8fdc|\u6c38\u9060|\u4ece\u4e0d|\u6bcf\u6b21|\ud56d\uc0c1|\uc808\ub300")
WIDE_SCOPE = re.compile(r"\b(?:this|the|whole|entire|esta|este|toda|todo|nesta|neste) (?:[ao] )?(folder|project|repo|repository|pasta|projeto)\b")
BARE_SCOPE = set("this the that a current task session chat conversation only just now today here for in "
                 "esta este essa desta desse nesta tarefa sessao conversa so apenas hoje aqui agora".split())
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


@functools.lru_cache(maxsize=50000)  # each quote is looked for in every message of the chain
def norm(s):
    """Text for comparing: no case, accents, line breaks or kinds of quote and dash. CUT is kept."""
    s = unicodedata.normalize("NFKD", s.translate(_SAME)).translate(_SAME).casefold()
    s = "".join(c for c in s if c == CUT or c.isspace() or unicodedata.category(c) not in ("Mn", "Cc", "Cf"))
    s = unicodedata.normalize("NFC", s)  # Hangul: back to whole syllables
    return " ".join(s.replace(CUT, f" {CUT} ").split())


def _find(piece, source):
    """"" when the words of `piece` are in `source`; else why not."""
    p = norm(piece).replace(CUT, "").strip(" .,;:!?\"'")
    s = norm(source)
    if s and norm(piece) == s:
        return ""
    if len(p.split()) < 2 and not (CJK.search(p) and len(p) >= 4):
        return "it is too short to show what the user asked; quote more of the message"
    left = "" if CJK.match(p[0]) else r"(?<!\w)"
    right = "" if CJK.match(p[-1]) else r"(?!\w)"
    why = "these words are not in that message"
    if p not in s:
        return why
    for m in re.finditer(left + re.escape(p) + right, s):
        clause = re.split(r"[.!?;:,\0]", s[:m.start()])[-1].split()[-3:]
        cut_no = NEGATIONS.intersection(clause) or ("no" in clause and not PORTUGUESE.intersection(s.split()))
        if not cut_no:
            return ""
        why = f'the quote leaves out the "{" ".join(clause)}" right before it; quote that too'
    return why


PIECES = re.compile(r'"\s*(?:->|\u2192|\+|,|and|/|;)\s*"')


def quote_pieces(quote):
    return [p for p in PIECES.split(quote.translate(_SAME)) if p.strip()]


def button_parts(quote, question):
    """Split after the known question. Either half may itself contain a quoted arrow."""
    for sep in PIECES.finditer(quote.translate(_SAME)):
        if not question or norm(quote[:sep.start()]) == norm(question):
            return quote[:sep.start()], quote[sep.end():]
    return question, ""


def quote_problem(quote, m):
    """"" when every quoted piece is in message m (for a button: the user's answer, and the question it answers)."""
    if not m["question"]:
        if not _find(quote, m["text"]):
            return ""
        found = [_find(p, m["text"]) for p in quote_pieces(quote)]
        return next((w for w in found if w), "" if found else "the quote is empty")
    _, reply = button_parts(quote, m["question"])
    if reply and not _find(reply, m["text"]):
        return ""
    pieces = quote_pieces(quote)
    answer = norm(m["text"]).strip(" .,;:!?\"'")
    is_answer = [norm(p).strip(" .,;:!?\"'") == answer or not _find(p, m["text"]) for p in pieces]
    if not any(is_answer):
        return "none of it is the user's answer to that question (the question itself is Claude's text)"
    for p, ok in zip(pieces, is_answer):
        if not ok and _find(p, m["question"]):
            return f'"{p}" is neither in the question nor in the answer'
    if len(answer.split()) < 3 and all(is_answer):
        return 'a short answer says nothing alone; write "<the question>" -> "<the answer>"'
    return ""


def says_always(quote, m):
    """The quoted words themselves say "always" (or a yes to a question that says it)."""
    q = norm(quote)
    if not m["question"]:
        return bool(ALWAYS.search(q))
    if ALWAYS.search(norm(m["text"])):
        return True
    first = (norm(m["text"]).split() or [""])[0].strip(".,;:!")
    return bool(ALWAYS.search(q)) and first not in NEGATIONS and first != "no"


# ----- the lines of a snapshot -----

RULE_WORD = r"(?:rules?|regras?|reglas?|r[e\u00e8]gles?|regeln?|regole)"
IN_FORCE = r"(?:session|sess[a\u00e3]o|sesi[o\u00f3]n|s[e\u00e9]ance|sitzung|sessione|standing|vigentes?|vigor|permanentes?|val(?:em|endo|idas)|v[a\u00e1]lidas)"
# The heading is English, exactly; summaries written before 0.31.0 may have it in the user's language.
RULES_RE = section_re(r"#{2,6}[ \t]*(?:" + re.escape(RULES_SECTION[3:]) + r"\b|(?=[^\n]*\b" + RULE_WORD
                      + r"\b)(?=[^\n]*\b" + IN_FORCE + r"\b)(?!not confirmed))")
SETTLED_RE = section_re(r"## Already settled\b")
UNCONFIRMED_RE = section_re(r"## Not confirmed by the user\b")
BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
NONE = {"", "none", "nothing", "-", "n/a", "nenhum", "nenhuma", "ninguna", "aucune", "keine", "nessuna"}
ID = re.compile(r"^`?\[?(u-[0-9a-f]{8}(?:\.\d+)?)\]?`?$", re.I)
ANY_ID = re.compile(r"\b(?:u-[0-9a-f]{8}(?:\.\d+)?|p-[0-9a-f]{8})\b", re.I)
UNCHECKED = "(not checked: no transcript)"
PARTIAL = "(not checked: incomplete transcript search)"
DATE = re.compile(r"^(\d{4}-\d\d-\d\d)(?:[ T]\d\d:\d\d.*)?$")
SCOPE = re.compile(r"^scope:\s*(.*)$", re.I)
FIELDS = re.compile(r"[\"\u201d\u00bb]\s*\|\s*(?=\d{4}-\d\d-\d\d|scope:|`?\[?u-[0-9a-f]{8})", re.I)
OPEN_QUOTE = re.compile(r"[\"\u201c\u00ab]")
FIRST_QUOTE = re.compile(r"[\"\u201c\u00ab]([^\"\u201c\u201d\u00bb]{3,})[\"\u201d\u00bb]")
READING = "not in the quote:"
COMPACT_FILE = re.compile(r"[^\s`\"'()\[\]]{0,300}(?:EMERGENCY-COMPACT|COMPACT-SUMMARY)-\d{8}-\d{6}[^\s`\"'()\[\]]{0,300}")
NOT_A_SOURCE = "(a compaction file: not a source)"


def lines_of(text, rx):
    """[(start, end, item)] of every line of the section(s): a bullet at any depth, or a line of its own; a
    wrapped line belongs to the bullet above it. Table rows and Claude's notes stand alone."""
    out = []
    for sec in rx.finditer(without_fences(text if text.endswith("\n") else text + "\n")):
        at = sec.start(1)
        wrap = False
        body = sec.group(1)
        for ln in request_lines(body) if rx is REQUESTS_RE else body.splitlines(True):
            bare = ln.strip()
            bullet = BULLET.match(ln)
            table = bare.startswith("|") or (rx is DONE_RE and not bullet and "|" in bare
                                             and "|" in re.sub(r'"[^"]*"', "", bare.translate(_SAME)))
            if bare and wrap and not table and not bullet:
                out[-1] = (out[-1][0], at + len(ln), out[-1][2] + " " + bare)
            elif bare:
                out.append((at, at + len(ln), BULLET.sub("", ln).strip()))
            wrap = bare and not table and rx not in (PROMISES_RE, SETTLED_RE)
            at += len(ln)
    return [i for i in out if i[2].strip(" -*_.").lower() not in NONE]


def listed_lines(text):
    """(True, rule lines), (False, request lines). A "### Session rules" inside the requests holds requests: a line
    in both lists would be edited twice, and the second edit would cut other text."""
    inside = [sec.span(1) for sec in REQUESTS_RE.finditer(without_fences(text if text.endswith("\n") else text + "\n"))]
    rules = [i for i in lines_of(text, RULES_RE) if not any(a <= i[0] < b for a, b in inside)]
    return (True, rules), (False, lines_of(text, REQUESTS_RE))


def parse_line(item, rule):
    """{label, quote, date, scope, id, extra} of a snapshot line; missing parts are ""."""
    if item.endswith(" " + DROPPED_MARK):
        item = item[:-len(DROPPED_MARK)].rstrip()
    out = dict.fromkeys(("label", "quote", "date", "stamp", "scope", "id", "extra"), "")
    if not rule and OPEN_QUOTE.match(item):
        start = 0
    else:
        m = re.search(r"\|\s*(?=[\"\u201c\u00ab])", item)
        start = m.end() if m else -1
    if start < 0:
        out["label"] = item
        fields = item.split("|")[1:]
    else:
        out["label"] = item[:start].rstrip("| \t")
        end = FIELDS.search(item, start + 1)
        out["quote"] = item[start + 1:end.start()] if end else (FIRST_QUOTE.findall(item[start:]) or [""])[0]
        fields = item[end.end():].split("|") if end else item[start + 1:].split("|")[1:]
    rest = []
    for f in (x.strip() for x in fields):
        if DATE.match(f) and not out["date"]:
            out["date"], out["stamp"] = DATE.match(f).group(1), f
        elif SCOPE.match(f) and not out["scope"]:
            out["scope"] = SCOPE.match(f).group(1).strip()
        elif ID.match(f) and not out["id"]:
            out["id"] = ID.match(f).group(1).lower()
        elif f and not f.startswith(READING):
            rest.append(f)
    out["extra"] = " | ".join(rest)
    return out


def _right_date(date, m):
    return date in (when(m["ts"])[:10], time.strftime("%Y-%m-%d", time.gmtime(m["ts"] / 1000)))


def line_problem(item, rule, ev):
    """(why it fails or "", the message, the parsed line)."""
    p = parse_line(item, rule)
    missing = [name for name, ok in (("the user's exact words in quotes", p["quote"]), ("the date", p["date"]),
                                     ("the message id", p["id"]), ("scope", p["scope"] or not rule)) if not ok]
    m = ev.by_id(p["id"], p["quote"], p["date"]) if p["id"] else None
    if missing:
        why = "it lacks " + ", ".join(missing)
    elif not rule and not m and (not ev.current or ev.incomplete) and p["extra"]:
        p["unchecked"] = PARTIAL if ev.current else UNCHECKED
        return "", None, p
    elif not m:
        why = f"no message of the user has the id {p['id']}"
    elif quote_problem(p["quote"], m):
        why = f"the quote does not match message {m['id']}: {quote_problem(p['quote'], m)}"
    elif not _right_date(p["date"], m):
        why = f"message {m['id']} is from {when(m['ts'])}, not {p['date']}"
    elif rule:
        why = _rule_problem(p, m)
    else:
        why = ""
    if why and (missing or not m or "does not match" in why):
        found = found_tail(item, p, ev)
        if found:
            why += f". These words are in {found.rsplit(' ', 1)[1]}: use {found}"
    return why, m, p


def found_tail(item, p, ev):
    """'"words" | date | id' of the newest message that holds the line's quoted words, or ""."""
    quote = p["quote"] or (FIRST_QUOTE.findall(item) or [""])[0]
    m = ev.with_words(quote) if quote else None
    return (tail(m) if m["question"] else tail(m, quote)) if m else ""


def repaired(item, rule, p, ev):
    """The line with the date and the id of the message its quote is in, or "" when that does not make it pass."""
    found = found_tail(item, p, ev)
    if not found or (rule and not (p["label"] and p["scope"])):
        return ""
    new = (f"{p['label']} | {found.rsplit(' | ', 1)[0]} | scope: {p['scope']} | {found.rsplit(' | ', 1)[1]}" if rule
           else f"{found} | {FIRST_QUOTE.sub('', item, count=1).strip(' :|') or 'open'}")
    return "" if line_problem(new, rule, ev)[0] else new


def _rule_problem(p, m):
    scope = norm(p["scope"])
    if p["extra"]:
        return f'there is text after the fields ("{p["extra"][:60]}"); one rule per line, nothing after the id'
    if not p["label"]:
        return "the rule itself is missing before the quote"
    wide = WIDE_SCOPE.search(scope)
    if ALWAYS.search(scope) or (wide and wide.group(1) not in norm(p["quote"])):
        if not says_always(p["quote"], m):
            return (f'the scope is "{p["scope"]}", but the quoted words do not say so. Name the one task it was about, '
                    "or ask the user with a button whether it holds always")
    elif not [w for w in re.findall(r"\w+", scope) if w not in BARE_SCOPE]:
        return f'the scope "{p["scope"]}" does not say which task; name it'
    return ""


def names_not_said(label, quote):
    """Names in the rule (capitalized, not at its start) that the quoted words do not have."""
    said = norm(quote)
    names = re.findall(r"(?<![.!?] )(?<!^)\b[A-Z\u00c0-\u00dd][\w-]{2,}", label)
    out = []
    for n in names:
        if not re.search(r"(?<!\w)" + re.escape(norm(n)) + r"(?!\w)", said) and n not in out:
            out.append(n)
    return out[:5]


# ----- the check itself -----

def _tries_path(session_id, snapshot):
    key = session_id or os.path.basename(snapshot)
    return os.path.join(STATE, "check-tries", re.sub(r"[^A-Za-z0-9_.-]", "_", key)[:120] + ".json")


def _count_try(path):
    """This try's number (1, 2, ...). MAX_TRIES when it cannot be counted: the save is never blocked forever."""
    old = read_json(path)
    fresh = isinstance(old, dict) and 0 <= now_ms() - int(old.get("ts") or 0) < TRIES_MAX_AGE_MS
    n = int(old.get("n") or 0) + 1 if fresh else 1
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json(path, {"n": n, "ts": now_ms()})
    except OSError:
        return MAX_TRIES
    return n


def _words(s):
    return set(re.findall(r"\w{4,}", ALWAYS.sub(" ", norm(s))))


def _still_there(item, text):
    """An old rule is still in the text, maybe reworded: one line holds most of its words."""
    want = _words(item)
    return not want or any(len(want & _words(ln)) * 2 > len(want) for ln in text.splitlines())


def _add(text, rx, heading, rows):
    """Rows added at the end of a section (made if missing; a lone "none" goes away)."""
    if not rows:
        return text
    text = text if text.endswith("\n") else text + "\n"
    new = "".join(f"- {r}\n" for r in rows)
    visible = without_fences(text)
    sec = rx and rx.search(visible)
    if not sec:
        return f"{text[:len(visible)]}\n{heading}\n{new}{text[len(visible):]}"
    body = "".join(ln for ln, visible in zip(text[sec.start(1):sec.end(1)].splitlines(True), sec.group(1).splitlines(True))
                   if not visible.strip() or visible.strip(" -*_.\n").lower() not in NONE).rstrip("\n")
    if body:
        body += "\n"
    after = text[sec.end(1):]
    return text[:sec.start(1)] + body + new + ("\n" if after else "") + after


def _set_front(text, key, value):
    if front(text).get(key) == value:
        return text
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return f"---\n{key}: {value}\n---\n" + text
    end = next((i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---"), None)
    if end is None:
        return text
    head = [ln for ln in lines[1:end] if not ln.startswith(key + ":")]
    return "\n".join(["---"] + head + [f"{key}: {value}"] + lines[end:])


def compacted_text(compactions):
    n = len(compactions)
    return f"{n} time{'s' if n > 1 else ''} in this session, last {when(max(compactions))}" if n else ""


def _rewrite(snapshot, text, raw):
    """Replace in the same directory, even when the snapshot name is near the filesystem limit."""
    tmp = tempfile.NamedTemporaryFile("w", dir=os.path.dirname(snapshot), delete=False, encoding="utf8",
                                      newline="\r\n" if "\r\n" in raw else "\n")
    try:
        with tmp:
            tmp.write(text)
        os.chmod(tmp.name, os.stat(snapshot).st_mode & 0o777)
        os.replace(tmp.name, snapshot)
    except OSError:
        os.unlink(tmp.name)
        raise


def check(snapshot, session_id=""):
    """Check the snapshot's rules and requests against the real messages. Returns (ok, text for Claude).

    ok False = do not arm: nothing was written, the text names each failing line and its fix. After MAX_TRIES the
    failing lines are moved to UNCONFIRMED_SECTION and ok is True. On ok the snapshot also says whether the session
    compacted, and lines of the earlier summary that vanished are put back (checked) or listed as not confirmed."""
    raw = read_text(snapshot, newline="")
    text = raw.replace("\r\n", "\n")
    if not text:
        return True, ""  # resume.arm says what is wrong with the file
    text = text if text.endswith("\n") else text + "\n"
    ev = Evidence(session_id, snapshot)
    bad, passed = [], []
    for rule, lines in listed_lines(text):
        for start, end, item in lines:
            why, m, p = line_problem(item, rule, ev)
            (bad if why else passed).append((start, end, item, why, rule, m, p))
    files = sorted({m.group(0) for m in COMPACT_FILE.finditer(text)})
    tries = _tries_path(session_id, snapshot)
    notes = []
    if bad or files:
        n = _count_try(tries) if ev.current else MAX_TRIES  # no transcript: Claude cannot fix it by trying again
        if n < MAX_TRIES:
            return False, _refusal(bad, files, n, ev)
        still = []
        for b in bad:  # last try: a quote that is real, with a missing or wrong date or id, is completed
            fixed = repaired(b[2], b[4], b[6], ev)
            if fixed:
                _, m, p = line_problem(fixed, b[4], ev)
                passed.append((b[0], b[1], b[2], "", b[4], m, dict(p, fixed=fixed)))
            else:
                still.append(b)
        bad = still
    try:
        os.unlink(tries)
    except OSError:
        pass
    new = _apply(text, bad, passed, files, notes)
    new, unproven = _carry(new, snapshot, ev, notes)
    # A line with no proof is marked in its list or moved to UNCONFIRMED_SECTION. Only a marked one weakens the lists.
    partial = ev.incomplete and (unproven or any(p.get("unchecked") for *_, p in passed))
    new = _set_front(new, CHECKED_KEY, "yes" if ev.current and not partial else "no")
    if ev.current:
        done = compacted_text(ev.read(ev.current)["compactions"])
        if done:
            new = _set_front(new, "compacted", done)
    if new != text:
        try:
            _rewrite(snapshot, new, raw)
        except OSError as e:
            return False, f"save-clear: the checked snapshot could not be written ({e}). Resume NOT armed."
    if bad:
        notes.insert(0, f"check: {len(bad)} line(s) with no proof in the user's messages were moved to "
                        f'"{UNCONFIRMED_SECTION}". Do not move them back. Tell the user in one short line.')
        log("evidence", f"{len(bad)} line(s) of {os.path.basename(snapshot)} moved to not confirmed")
    if files:
        notes.append("check: the names of compaction files were taken out of the snapshot; they are not a source.")
    visible = without_fences(new)
    if not RULES_RE.search(visible):
        notes.append(f'check: the snapshot has no "{RULES_SECTION}" section (this heading in English, exactly), so the '
                     "next session is told that there are no rules of the user.")
    if not REQUESTS_RE.search(visible):
        notes.append(f'check: the snapshot has no "{REQUESTS_SECTION}" section (this heading in English, exactly). Add it '
                     'now: every request of the user that is not finished, in their own words, or "none"; then arm again.')
    if not ev.current:
        notes.append("check: the transcript of this session was not found. Verify marked requests before relying on them.")
    elif partial:
        notes.append("check: the earlier transcripts could not all be searched. Verify marked requests before relying on them.")
    return True, "\n".join(notes)


def uncheck(snapshot):
    """The check broke. Recover the lists without consulting transcripts or trusting a copied flag."""
    raw = read_text(snapshot, newline="")
    text = _set_front(raw.replace("\r\n", "\n"), CHECKED_KEY, "no")
    notes = ["check: the rules and requests could not be checked. Verify the marked items against the earlier summary."]
    try:
        text, _ = _carry(text, snapshot, None, notes)
    except Exception as e:
        log("evidence", f"carry failed: {e!r}")
        notes = ["check: the lists could not be checked or carried over. Review the earlier summary before continuing."]
    try:
        _rewrite(snapshot, text, raw)
    except OSError as e:
        return f"check: could not save unchecked lists ({e}). Review the earlier summary before continuing."
    return "\n".join(notes)


def _refusal(bad, files, n, ev):
    out = [f"save-clear: resume NOT armed (try {n} of {MAX_TRIES}). These lines are not proven by a real message of the user:"]
    for _, _, item, why, rule, _, _ in bad:
        out.append(f"- [{'rule' if rule else 'request'}] {item[:300]}{' [line cut here]' if len(item) > 300 else ''}\n  why: {why}")
    for f in files:
        out.append(f"- the snapshot names {f}: a compaction's summary is never a source. Take the name out and use the "
                   "user's messages")
    if bad:
        out += ["Fix them in the snapshot and run arm-resume again:", f"  rule:    {RULE_FORMAT}", f"  request: {REQUEST_FORMAT}",
                "  Find the words with `save-clear messages --search \"<word>\"` (earlier sessions: add `--snapshot "
                "<previous_snapshot>`), and copy them, do not rewrite them.",
                "  No such message (your own guess, a caution, a question the user did not answer, a line only an older "
                f'summary has)? It is not the user\'s: move it to "{UNCONFIRMED_SECTION}", or delete it.']
    if ev.incomplete:
        out.append("  Note: there were too many earlier transcripts to read in time; an old quote may exist and not be found.")
    if n == MAX_TRIES - 1:
        out.append("  Next time, the lines that still fail are moved there by the script, and the resume is armed.")
    return "\n".join(out)


def _checked_line(item, rule, m, p):
    """Apply the same timestamp and marks to new lines and lines put back from an earlier file."""
    names = names_not_said(p["label"], p["quote"]) if rule else []
    dropped = item.endswith(" " + DROPPED_MARK)
    base = item[:-len(DROPPED_MARK)].rstrip() if dropped else item
    if rule:
        base = re.sub(r"\s*\|\s*" + re.escape(READING) + r"[^|]*$", "", base)
    else:
        for mark in (UNCHECKED, PARTIAL):
            if base.endswith(" " + mark):
                base = base[:-len(mark)].rstrip()
    if m and m["ts"] and p["stamp"]:
        head, sep, rest = base.rpartition(f"| {p['stamp']} |")
        base = f"{head}| {when(m['ts'])} |{rest}" if sep else base
    if names:
        base += f" | {READING} {', '.join(names)}"
    if p.get("unchecked"):
        base += " " + p["unchecked"]
    return base + (" " + DROPPED_MARK if dropped else ""), names


def _apply(text, bad, passed, files, notes):
    """Move the failing lines, and mark names the user did not say."""
    edits = [(s, e, "") for s, e, *_ in bad]
    for start, end, item, _, rule, m, p in passed:
        want, names = _checked_line(p.get("fixed") or item, rule, m, p)
        if want != item:
            edits.append((start, end, f"- {want}\n"))
        if names:
            notes.append(f"check: the rule \"{p['label'][:120]}\" names {', '.join(names)}, which its quote does not. "
                         "The line now says so. If that part is your guess, take it out.")
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    for rx in (RULES_RE, REQUESTS_RE):
        sec = rx.search(without_fences(text))
        if sec and any(b[4] == (rx is RULES_RE) for b in bad) and not text[sec.start(1):sec.end(1)].strip():
            text = text[:sec.start(1)] + "none\n\n" + text[sec.end(1):]
    text = _add(text, UNCONFIRMED_RE, UNCONFIRMED_SECTION,
                [f"({'rule' if rule else 'request'}) {item}" for _, _, item, _, rule, _, _ in bad])
    for f in files:
        text = text.replace(f, NOT_A_SOURCE)
    if files:  # a frontmatter value must stay a value
        for key in ("previous_snapshot", "transcript"):
            if NOT_A_SOURCE in front(text).get(key, ""):
                text = _set_front(text, key, "null")
    return text


def old_lines(text, ev):
    """[(rule?, item, line ready to keep or "", message, fields)] of an earlier summary's rules and requests."""
    out = []
    for rule, lines in listed_lines(text):
        for _, _, item in lines:
            if ev is None:
                out.append((rule, item, "" if rule else item, None, parse_line(item, rule)))
                continue
            why, m, p = line_problem(item, rule, ev)
            keep = _checked_line(item, rule, m, p)[0] if not why else ""
            if why and not p["id"]:  # written before 0.31.0: the user's words in quotes, no id
                keep = repaired(item, rule, p, ev)
                if keep:
                    _, m, p = line_problem(keep, rule, ev)
            out.append((rule, item, keep, m, p))
    return out


# Only this section can close an item. A translated heading can keep the invisible tag.
DONE_RE = section_re(r"## (?!Requests not done yet\b|Not confirmed\b|Standing rules\b|Promises of Claude\b|Already settled\b)"
                     r"(?:(?:What was done|O que foi feito|Lo que se hizo|Ce qui a été fait)\b|[^\n]*<!-- save-clear:done -->)")
PROMISE_END = re.compile(r"\b(?:done|completed|fulfilled|gave up|given up|abandoned|cancelled|canceled)\b")
NEGATED = re.compile(
    r"\b(?:(?:not|never|\w+n't) (?:yet |been |\w+ly )*(?:finished|resolved|complete|" + PROMISE_END.pattern + r")"
    r"|(?:nao|nunca) (?:foi |esta )?(?:feit|concluid|complet|cancelad|terminad)[oa]s?"
    r"|no (?:se |fue |esta |(?:se )?(?:he|has|ha|hemos|han) )?(?:hizo|pudo|(?:hech|termin|complet|cancel)\w*)"
    r"|pas (?:encore |ete )*(?:fait|termine|annule|complete)e?|nicht (?:erledigt|gemacht|getan|fertig|abgeschlossen|abgebrochen))\b")
# When unsure, keep the item: one that comes back is marked and seen, one that closes by mistake is silently lost.
DOUBT = re.compile(r"\b(?:not|never|\w+n't|nao|nunca|pas|nicht|nie|if|maybe|perhaps|partly|partially|pending|needs work|(?:a)?waiting|wip|"
                   r"in progress|ongoing|blocked|unfinished|incomplete|talvez|parcial(?:mente)?|pendente|pendiente|faltam?|"
                   r"aguardando|em andamento|em aberto(?! d[eao]s?\b)|en abierto|e[mn] espera|e[mn] curso|en progreso|bloquead[oa]|no se|e[nm] process?o|(?:a|por|sin|sem) (?:hacer|fazer|terminar|empezar|comecar))\b"
                   r"|[?\u274c]|~~|^\W*(?:no|open|abert[oa]|abiert[oa])\W*$"
                   # "todo" is also "all" in Spanish and Portuguese: "todo listo", "todo o fluxo testado"
                   r"|(?<!removed )(?!(?:(?<=the )|(?<=my )|(?<=your )|(?<=a ))to-?do list\b)\bto-?do\b"
                   r"(?! (?:list[oa]s?|hech\w*|ok|bien|funcion\w*|correct(?:[oa]s?|amente)|en orden|verde|salio|o|el|lo|mundo|dia)\b)")
# After a finished verb STILL says something else ("Verified that the tests still work"), and RUNNING does not
# ("Confirmed migration started and is still running").
STILL_WORD = r"\b(?:still|remains|ainda|continua|segue|sigue|permanece) (?:esta )?"
STILL = re.compile(
    STILL_WORD + r"work\w*|"
    r"\b(?:started|starting|iniciad[oa]|comecad[oa]|comecei|iniciei|empezad[oa])(?!.*\b(?:success|sucesso|exito|ok))\b")
RUNNING = re.compile(
    STILL_WORD + r"(?:(?:open|abert|abiert|need|runn|fail|in\b|em\b|en\b|sem|sin)\w*"
    r"|(?!working(?! on)|passing|funcionando|passando|pasando)(?:\w+ing|\w+ndo(?:se)?)\b)")
FINISHED = re.compile(r"^\W*(?:done|feito|hecho|verified|checked|confirmed|verifi(?:quei|cado|que)|confirm(?:ei|ado|e)|conferi(?:do)?)\b(?! if\b)")


def _positive(entry, subject, promise):
    """A citation in What was done closes an item, with any explanation after it, unless the status is negative:
    its first clause has a negation or a doubt, or "not done" stands anywhere. Quoted words are not the status."""
    status, subject = norm(entry), norm(subject)
    status = status.replace(f'"{subject}"' if f'"{subject}"' in status else subject, " ", 1)
    status = re.sub(r"[*_`]+", "", re.sub(r'"[^"]*"', " ", status))
    if re.fullmatch(r"[\s.:;()!-]*hecho todo[\s.;()!-]*", status):  # "todo" is "all" here only when nothing else is said
        return not promise
    status = re.sub(r"\b((?:verifi|confirm|conferi|check)\w*):", r"\1", status)  # "Confirmed: it is still running" is one clause
    first = next((c for c in re.split(r"[.,;:()]|\s-+\s", status) if re.search(r"[^\W\d_]|[?\u274c]|~~", c)), "")
    doubt = NEGATED.search(status) or DOUBT.search(first) or RUNNING.search(first) or (STILL.search(first) and not FINISHED.search(first))
    return not doubt and (not promise or bool(PROMISE_END.search(status)))


def _identity(s):
    """Keep distinctions such as -i vs -I and ト vs ド that the transcript search folds away."""
    return unicodedata.normalize("NFC", " ".join(s.translate(_SAME).split()))


def _done(text):
    """Entries indexed by id. Never join words from one entry to an id in another."""
    out = {}
    for _, _, entry in lines_of(text, DONE_RE):
        words = _identity(ANY_ID.sub(" ", entry))
        ids = set(ANY_ID.findall(entry.lower()))
        for mid in ids:
            out.setdefault(mid, []).append((words, ids))
    return out


def _closed(done, mid, quote, items, collisions=(), message=None):
    """Four consecutive words (all for a short quote), unique among items named in this entry."""
    if mid not in done:
        return False
    subject, question = quote, ""
    if "." in mid:  # a button: the question is Claude's
        question, answer = button_parts(quote, message["question"] if message else "")
        subject = answer or (message["text"] if message else quote)
    fold = _identity if CJK.search(subject) else norm
    words = re.findall(r"\w+", fold(subject))
    size = min(4, len(words))
    for entry, ids in done[mid]:
        if question:
            entry = re.sub(re.escape(_identity(question)), " ", entry, flags=re.I)
        if not _positive(entry, subject, mid.startswith("p-")):
            continue
        others = [q for i, q in items if i in ids and (i, q) != (mid, quote)]
        if f'"{subject}"' in entry and subject not in others and not any(subject in q for q in collisions):
            return True
        # One word: "Produção" is not in "pré-produção", nor "C++" in "C#".
        alone = re.escape(norm(subject).strip(" .,;:!?"))
        if not size or (size == 1 and not re.search(rf"(?<![\w-]){alone}(?![\w+#-])", norm(entry))):
            continue
        rivals = [" " + " ".join(re.findall(r"\w+", fold(q))) + " " for q in (*others, *collisions)]
        line = " " + " ".join(re.findall(r"\w+", fold(entry))) + " "
        for i in range(len(words) - size + 1):
            piece = " " + " ".join(words[i:i + size]) + " "
            if piece in line and not any(piece in q for q in rivals):
                return True
    return False


def _dropped(item):
    return item if item.endswith(" " + DROPPED_MARK) else f"{item} {DROPPED_MARK}"


NOTE_DATE = re.compile(r"\|\s*(\d{4}-\d\d-\d\d \d\d:\d\d)\s*(?=\||$)")
ARCHIVE = re.compile(r"^## More results from this save \((\d{1,10})\)$", re.M)
MORE = re.compile(r"\((\d{1,10}) more settled items in earlier summaries\)")


def _notes_in(text, rx, previous=()):
    """Claude's notes by (id, subject), plus the spans to replace. Leave malformed lines alone."""
    rows, spans, more = {}, [], 0
    known = {subject: mid for mid, subject in previous}
    promise = rx is PROMISES_RE
    prefix = "p-" if promise else "s-"
    for start, end, item in lines_of(text, rx):
        count = MORE.fullmatch(item) if not promise else None
        if count:
            more = int(count.group(1))
            spans.append((start, end))
            continue
        dates = list(NOTE_DATE.finditer(item))
        if not dates or item.startswith("|"):
            continue
        date = dates[-1]
        body, rest = item[:date.start()].strip(), item[date.end() + 1:].strip()
        subject, arrow, result = body.partition(" -> " if " -> " in body else "->") if not promise else (body, "", "")
        subject = " ".join(subject.split())
        if not subject or (not promise and not (arrow and result.strip())):
            continue
        mid, _, state = rest.partition("|")
        valid_id = re.fullmatch(prefix + "[0-9a-f]{8}", mid.strip(), re.I)
        if not promise and (state or (mid and not valid_id)):
            continue  # unknown fields on a settled line: leave the original intact
        if not valid_id:
            mid = known.get(subject) or prefix + hashlib.sha256(subject.encode("utf8")).hexdigest()[:8]
            state = rest.lstrip("|")
        mid = mid.strip().lower()
        stamp = date.group(1)
        row = f"{body} | {stamp} | {mid}"
        if promise:
            row += " | " + (state.strip() or "open")
        key = mid, subject
        if key not in rows or stamp >= rows[key][0]:
            rows[key] = stamp, row
        spans.append((start, end))
    return rows, spans, more


def _settled(rows, old, more):
    """Newest first. Count the bullets, newlines and the one overflow note against both limits."""
    for key, value in old.items():
        if key not in rows or rows[key][0] < value[0]:
            rows[key] = value
    keep, saved, size = [], [], 1  # allow a blank line before the next heading
    for key in sorted(rows, key=lambda k: rows[k][0], reverse=True):
        row = rows[key][1]
        if len(keep) < 20 and size + len(row) + 3 <= 4000:
            keep.append(key)
            size += len(row) + 3
        elif rows[key] == old.get(key):
            more += 1
        else:  # A new result with no earlier copy must stay in this file.
            saved.append(row)
    while more:
        note = f"({more} more settled items in earlier summaries)"
        if len(keep) < 20 and size + len(note) + 3 <= 4000:
            return [rows[k][1] for k in keep] + [note], saved
        key = keep.pop()
        size -= len(rows[key][1]) + 3
        if rows[key] == old.get(key):
            more += 1
        else:
            saved.insert(0, rows[key][1])
    return [rows[k][1] for k in keep], saved


def _claude_notes(text, earlier, done, notes):
    """These sections never go through the user quote check. The latest result wins."""
    for rx, heading in ((PROMISES_RE, PROMISES_SECTION), (SETTLED_RE, SETTLED_SECTION)):
        old, _, more = _notes_in(earlier, rx)
        rows, spans, _ = _notes_in(text, rx, old)
        if rx is SETTLED_RE:
            more += sum(map(int, ARCHIVE.findall(without_fences(earlier))))
        if not rows and not old and not more:
            continue
        for start, end in reversed(spans):
            text = text[:start] + text[end:]
        if rx is PROMISES_RE:
            for (mid, subject), (_, row) in old.items():
                if (mid, subject) not in rows and not _closed(done, mid, subject, old):
                    rows[mid, subject] = "", _dropped(row)
                    notes.append(f"check: an open promise of Claude was put back: {subject}")
            text = _add(text, rx, heading, [row for _, row in rows.values()])
            continue
        items, saved = _settled(rows, old, more)
        text = _add(text, rx, heading, items)
        if saved:
            text = _add(text, None, f"## More results from this save ({len(saved)})", saved)
    return text


def _carry(text, snapshot, ev, notes):
    """Match each quoted item in its own list. Merely mentioning its id or words elsewhere proves nothing."""
    prev = snapshot_ref(front(text).get("previous_snapshot"), snapshot)
    earlier = read_text(prev) if prev else ""
    done = _done(text) if ev is not None else {}
    text = _claude_notes(text, earlier, done, notes)
    if not earlier:
        return text, False
    back, lost = {True: [], False: []}, []
    listed = set()
    for rule, lines in listed_lines(text):
        for _, _, item in lines:
            p = parse_line(item, rule)
            listed.add((rule, p["id"], _identity(p["quote"])))
    old = old_lines(earlier, ev)
    quotes = {(mid, q) for _, mid, q in listed} | {(p["id"], _identity(p["quote"])) for *_, p in old}
    unconfirmed = {item for _, _, item in lines_of(text, UNCONFIRMED_RE)}
    unproven = False
    for rule, item, keep, m, p in old:
        if not keep:
            row = f"({'rule' if rule else 'request'}) {item}"
            if row not in unconfirmed and not (rule and _still_there(item, text)):
                lost.append(row)
            continue
        mid, quote = p["id"], _identity(p["quote"])
        key = rule, mid, quote
        if key in listed:
            continue
        listed.add(key)
        if mid in done:
            # All lists have been checked. Look for collisions in the transcripts read to prove them.
            rivals = [x["text"] for t in ev.chain for x in t["messages"] if x["id"] == mid and x is not m]
            if _closed(done, mid, quote, quotes, rivals, m):
                continue
        if rule and not ALWAYS.search(norm(p["scope"])):
            notes.append(f'check: task rule "{p["quote"]}" ({p["scope"]}, {mid}) disappeared. Check that its task ended.')
            continue
        unproven |= not m
        back[rule].append(_dropped(keep))
    text = _add(text, RULES_RE, RULES_SECTION, back[True])
    text = _add(text, REQUESTS_RE, REQUESTS_SECTION, back[False])
    text = _add(text, UNCONFIRMED_RE, UNCONFIRMED_SECTION, lost)
    for rule, name in ((True, "standing rule"), (False, "open request")):
        if back[rule]:
            notes.append(f"check: {len(back[rule])} {name}(s) of the earlier summary were nowhere in this one, so they were put "
                         "back. If one is done or the user cancelled it, say so in "
                         '"What was done" with its id and quoted words and take it off the list; else leave it:\n'
                         + "\n".join(f"- {i}" for i in back[rule]))
    if lost:
        notes.append(f"check: {len(lost)} line(s) of the earlier summary have no message the check could verify. They are "
                     f'now under "{UNCONFIRMED_SECTION}":\n' + "\n".join(f"- {i}" for i in lost))
    return text, unproven


# ----- for `save-clear messages` and `save-clear dir` -----

PAGE_CHARS = 12000  # about 3,000 tokens
MESSAGE_CHARS = 1200


def _row(m, search="", snapshot=""):
    """One message as text. A long one is cut with a visible mark (with --search: around the words)."""
    text = shown(m["text"])
    head = f"[{m['id']}] {when(m['ts'])} {m['kind']}: "
    if m["question"]:
        q = " ".join(m["question"].split())
        head += f'"{q[:600]}"' + (f" [cut: {len(q) - 600} more characters]" if len(q) > 600 else "") + " -> "
    if len(text) <= MESSAGE_CHARS:
        return head + (f'"{text}"' if m["question"] else text)
    at = max(0, text.casefold().find(search.casefold()) - MESSAGE_CHARS // 3) if search else 0
    part = text[at:at + MESSAGE_CHARS]
    left, right = at, len(text) - at - len(part)
    return (head + (f"[cut: {left} characters before] " if left else "") + part
            + (f" [cut: {right} more characters]" if right else "") + f" [whole message: save-clear messages"
            + (f' --snapshot "{snapshot}"' if snapshot else "") + f" --id {m['id']}]")


def _pages(rows, size=PAGE_CHARS):
    pages = [[]]
    for r in rows:
        if pages[-1] and sum(map(len, pages[-1])) + len(r) > size:
            pages.append([])
        pages[-1].append(r)
    return pages


def messages_text(session_id="", snapshot="", search="", mid="", page=1):
    """What `save-clear messages` prints: the user's real messages, in pages."""
    ev = Evidence("" if snapshot else session_id, snapshot)
    again = "save-clear messages" + (f' --snapshot "{snapshot}"' if snapshot else "") + (f" --id {mid}" if mid else "") \
        + (f' --search "{search}"' if search else "")
    if not ev.current:
        return 1, ("save-clear: the transcript of this session was not found, so the user's messages cannot be listed. Write no "
                   "rule or request as the user's.")
    now = ev.read(ev.current)
    if mid:
        m = ev.by_id(mid.lower().strip("[]"))
        if not m:
            return 1, f"save-clear: no message of the user has the id {mid}" + ("" if snapshot else
                                                                              " here (earlier sessions: add --snapshot <file>)")
        text = shown(m["text"])
        rows = [text[i:i + PAGE_CHARS] for i in range(0, len(text), PAGE_CHARS)] or [""]
        title = f"message {m['id']}, {when(m['ts'])}, {m['kind']}" + (f', answer to "{m["question"]}"' if m["question"] else "")
    elif search:
        want = norm(search)
        found = [m for t in ev.transcripts() for m in t["messages"] if want in norm(m["text"]) or want in norm(m["question"])]
        rows = [_row(m, search, snapshot) for m in sorted(found, key=lambda m: m["ts"])]
        title = f'{len(rows)} message(s) of the user with "{search}", oldest first'
    else:
        rows = [_row(m, "", snapshot) for m in now["messages"]]
        title = f"{len(rows)} message(s) of the user in this session, oldest first"
    pages = _pages(rows)
    page = min(max(page, 1), len(pages))
    out = [f"{title}; page {page} of {len(pages)}. Read from the transcript, not from any summary."]
    if now["compactions"]:
        out.append(f"compacted: {compacted_text(now['compactions'])}. What the context holds from before it is Claude's summary, "
                   "not the user's words.")
    if ev.incomplete:
        out.append("note: too many earlier transcripts to read in time; the oldest were not searched.")
    out += pages[page - 1]
    if page < len(pages):
        out.append(f"next: {again} --page {page + 1}")
    return 0, "\n".join(out)


def dir_text(session_id, previous):
    """The lines `save-clear dir --project` prints about the user's messages and the earlier summary's lines."""
    ev = Evidence(session_id, "")
    ev.first = previous
    out = []
    if ev.current:
        t = ev.read(ev.current)
        out.append(f"user messages: {len(t['messages'])} in this session, read them all with `save-clear messages`"
                   + (f"\ncompacted: {compacted_text(t['compactions'])}. Take rules and requests from `save-clear messages`, "
                      "never from the compaction's summary" if t["compactions"] else ""))
    rules, requests, unchecked = [], [], []
    earlier = read_text(previous) if previous else ""
    for rule, item, keep, m, _ in old_lines(earlier, ev):
        if keep and not m:
            unchecked.append(f"- {keep}")
        else:
            (rules if rule else requests).append(f"- proven: {keep}" if keep else f"- NOT proven: {item}")
    for name, rows, section in (("standing rules", rules, RULES_SECTION), ("open requests", requests, REQUESTS_SECTION)):
        if rows:
            out.append(f"{name} in previous_snapshot ({len(rows)}; keep a proven one under \"{section}\" while it holds and is not "
                       "done or cancelled; for one NOT proven, look for the user's words with `save-clear messages --snapshot "
                       f"\"{previous}\" --search \"<word>\"`, else put it under \"{UNCONFIRMED_SECTION}\"):")
            out += rows
    if unchecked:
        out += ["Unchecked open requests in previous_snapshot (keep marked until proven):"] + unchecked
    for rx, heading in ((PROMISES_RE, PROMISES_SECTION), (SETTLED_RE, SETTLED_SECTION)):
        rows, _, more = _notes_in(earlier, rx)
        if rows or more:
            out.append(f"{heading[3:]} in previous_snapshot (Claude's own notes):")
            out += [f"- {row}" for _, row in rows.values()]
            if more:
                out.append(f"({more} more settled items in earlier summaries)")
    return "\n".join(out)


def opened_from(session_id):
    """The snapshot this session was opened with (written in its own transcript by the SessionStart hook), or ""."""
    path = transcript_of(session_id)
    return snapshot_ref(read_transcript(path)["opened_from"], path) if path else ""
