#!/usr/bin/env python3
"""Hook and command tests: sample hook JSON on stdin, check the output, exit code and files.

Everything runs in temporary folders (SAVE_CLEAR_STATE_DIR, SAVE_CLEAR_SNAPSHOT_DIR); no tmux,
no real Claude session. Run: python3 tests/test_hooks.py -v
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
with open(os.path.join(ROOT, "lib", "common.py"), encoding="utf-8") as _f:
    RESUME_MSG = next(ast.literal_eval(n.value) for n in ast.parse(_f.read()).body  # the text save-clear types
                      if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "RESUME_MSG")
SID_A = "aaaaaaaa-0000-0000-0000-00000000000a"
SID_B = "bbbbbbbb-0000-0000-0000-00000000000b"
SID_NEW = "cccccccc-0000-0000-0000-00000000000c"
# The automatic /clear types into a terminal through tmux, which does not run natively on Windows.
# There save-clear falls back to "type /clear yourself" (see ArmClear), so these paths are skipped.
NO_TMUX = sys.platform == "win32"
NO_TMUX_WHY = "automatic /clear needs tmux, which does not run natively on Windows"


def iso(offset_s=0):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + offset_s))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = os.path.realpath(self.tmp.name)
        self.state = os.path.join(t, "state")
        self.snaps = os.path.join(t, "snaps")
        self.proj = os.path.join(t, "project")
        os.makedirs(self.proj)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CLAUDE", "TMUX", "SAVE_CLEAR", "TERM_PROGRAM", "LC_TERMINAL", "T3CODE"))}
        self.env.update(SAVE_CLEAR_UNDER_TERMINAL="0", SAVE_CLEAR_NESTED_CLAUDE="0", SAVE_CLEAR_STATE_DIR=self.state, SAVE_CLEAR_SNAPSHOT_DIR=self.snaps,
                        SAVE_CLEAR_CLAUDE="/nonexistent/claude", SAVE_CLEAR_POINTER=os.path.join(t, "pointer"),
                        SAVE_CLEAR_APP_LOG=os.path.join(t, "app-main.log"), SAVE_CLEAR_SESSIONS_DIR=os.path.join(t, "sessions"),
                        SAVE_CLEAR_CONFIG=os.path.join(t, "user-config.json"),
                        SAVE_CLEAR_CHECK_WAIT="0")  # no pause between the tries of the target check
        # A fake tmux first on PATH: no test ever reaches a real tmux server.
        self.fakebin = os.path.join(t, "fakebin")
        os.makedirs(self.fakebin)
        with open(os.path.join(self.fakebin, "tmux"), "w") as f:
            f.write(f'#!/bin/sh\nexec "{PY}" "{ROOT}/tests/fake_tmux.py" "$@"\n')
        os.chmod(os.path.join(self.fakebin, "tmux"), 0o755)
        self.env.update(PATH=self.fakebin + os.pathsep + self.env.get("PATH", ""), FAKE_TMUX_DIR=t)
        self.t = t

    def tearDown(self):
        # Windows cannot delete a folder while a process still uses it: a helper the Stop hook
        # started in the background may need a moment to exit.
        for _ in range(50):
            try:
                self.tmp.cleanup()
                return
            except OSError:
                time.sleep(0.2)
        self.tmp.cleanup()

    def run_py(self, rel, args=(), stdin=None, **env):
        e = dict(self.env)
        e.update({k: str(v) for k, v in env.items()})
        r = subprocess.run([PY, os.path.join(ROOT, rel), *args], input=json.dumps(stdin) if stdin is not None else "",
                           capture_output=True, text=True, encoding="utf-8", cwd=self.proj, env=e, timeout=60)
        return r

    def snapshot(self, body="# Session test\n## Last topic\nwe were testing\n"):
        os.makedirs(self.snaps, exist_ok=True)
        p = os.path.join(self.snaps, "SESSION-SUMMARY-20260101-000000-test.md")
        with open(p, "w") as f:
            f.write(f"---\nsession_id: {SID_A}\n---\n" + body)
        return p

    def arm(self, snap, **env):
        base = dict(CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_PID=4242, CLAUDE_PROJECT_DIR=self.proj)
        base.update(env)
        return self.run_py("bin/save-clear", ["arm-resume", snap], **base)

    def start(self, source="clear", sid=SID_NEW, cwd=None, **env):
        return self.run_py("hooks/session_start.py", stdin={"session_id": sid, "source": source, "cwd": cwd or self.proj},
                           **env)

    def flag_path(self, name):
        return os.path.join(self.state, name)


class Resume(Base):
    def test_arm_rejects_missing_snapshot(self):
        r = self.arm(os.path.join(self.snaps, "nope.md"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("NOT armed", r.stderr)
        self.assertFalse(os.path.exists(self.flag_path("pending_resume.json")))

    def test_clear_in_same_process_gets_summary_once(self):
        snap = self.snapshot()
        r = self.arm(snap)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("auto-resume armed", r.stdout)
        out = self.start(CLAUDE_PID=4242)
        ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("we were testing", ctx)
        self.assertIn(f"Snapshot: `{snap}`", ctx)
        self.assertFalse(os.path.exists(self.flag_path("pending_resume.json")), "entry consumed")
        self.assertEqual(self.start(CLAUDE_PID=4242).stdout.strip(), "", "delivered only once")

    @unittest.skipUnless(shutil.which("tmux") or any(os.path.exists(p) for p in (
        "/opt/homebrew/bin/tmux", "/usr/local/bin/tmux", "/usr/bin/tmux")), "no tmux here (Windows): nothing to type into")
    def test_manual_clear_in_tmux_hands_the_resume_request_to_the_helper(self):
        # A /clear the user typed (no fresh marker from the automatic clear): the summary shows up by itself.
        self.arm(self.snapshot())
        out = json.loads(self.start(CLAUDE_PID=4242, TMUX_PANE="%5", SAVE_CLEAR_START_DELAY="0").stdout)
        self.assertIn("shows up by itself", out["systemMessage"])
        with open(os.path.join(self.state, "save-clear.log")) as f:
            self.assertIn("manual /clear in pane %5", f.read())

    def test_automatic_clear_marker_keeps_the_old_message(self):
        # The automatic clear wrote its marker: its own helper types the request, so nothing else does.
        self.arm(self.snapshot())
        os.makedirs(os.path.join(self.state, "auto-clear"), exist_ok=True)
        with open(os.path.join(self.state, "auto-clear", "_5.json"), "w") as f:
            json.dump({"ts": int(time.time() * 1000)}, f)
        out = json.loads(self.start(CLAUDE_PID=4242, TMUX_PANE="%5").stdout)
        self.assertIn("Send any message", out["systemMessage"])

    def test_no_tmux_pane_keeps_the_old_message(self):
        self.arm(self.snapshot())
        out = json.loads(self.start(CLAUDE_PID=4242, TMUX_PANE="").stdout)
        self.assertIn("Send any message", out["systemMessage"])

    def test_other_process_other_folder_and_compact_do_not_take_it(self):
        self.arm(self.snapshot())
        self.assertEqual(self.start(CLAUDE_PID=9999).stdout.strip(), "")            # another terminal
        self.assertEqual(self.start(source="startup", CLAUDE_PID=4242).stdout.strip(), "")  # new process, not /clear
        other = os.path.join(os.path.dirname(self.proj), "elsewhere")
        os.makedirs(other)
        self.assertEqual(self.start(cwd=other, CLAUDE_PID=4242).stdout.strip(), "")  # another folder
        self.assertEqual(self.start(source="compact", sid=SID_A, CLAUDE_PID=4242).stdout.strip(), "")
        self.assertTrue(os.path.exists(self.flag_path("pending_resume.json")), "flag kept for the right session")
        self.assertIn("we were testing", self.start(CLAUDE_PID=4242).stdout)

    def test_desktop_app_matches_on_host_session(self):
        self.arm(self.snapshot(), CLAUDE_CODE_HOST_SESSION_ID="local_one", CLAUDE_CODE_ENTRYPOINT="claude-desktop")
        self.assertEqual(self.start(source="startup", CLAUDE_CODE_HOST_SESSION_ID="local_two").stdout.strip(), "")
        self.assertIn("we were testing", self.start(source="startup", CLAUDE_CODE_HOST_SESSION_ID="local_one").stdout)

    def test_ide_session_needs_the_same_process(self):
        # An IDE session has no app session id: only a /clear in the same process may take the summary.
        self.arm(self.snapshot(), CLAUDE_CODE_ENTRYPOINT="claude-vscode")
        self.assertEqual(self.start(source="startup", sid=SID_B, CLAUDE_CODE_ENTRYPOINT="claude-vscode",
                                    CLAUDE_PID=9999).stdout.strip(), "", "another IDE session in the same folder")
        self.assertEqual(self.start(CLAUDE_CODE_ENTRYPOINT="claude-vscode", CLAUDE_PID=9999).stdout.strip(), "")
        self.assertIn("we were testing", self.start(CLAUDE_CODE_ENTRYPOINT="claude-vscode", CLAUDE_PID=4242).stdout)

    def test_no_stable_identity_is_never_delivered_automatically(self):
        snap = self.snapshot()
        r = self.arm(snap, CLAUDE_PID="", CLAUDE_CODE_SESSION_ID="")
        self.assertIn("NOT delivered automatically", r.stdout)
        self.assertEqual(self.start(CLAUDE_PID=9999).stdout.strip(), "", "another session's /clear in the same folder")
        self.assertTrue(os.path.exists(self.flag_path("pending_resume.json")), "entry kept for its owner")

    def test_unreadable_snapshot_keeps_the_entry(self):
        snap = self.snapshot()
        self.arm(snap)
        away = snap + ".away"
        os.replace(snap, away)
        self.assertEqual(self.start(CLAUDE_PID=4242).stdout.strip(), "", "nothing to deliver yet")
        self.assertTrue(os.path.exists(self.flag_path("pending_resume.json")), "entry kept, not lost")
        os.replace(away, snap)
        self.assertIn("we were testing", self.start(CLAUDE_PID=4242).stdout)

    def test_two_sessions_queue(self):
        self.arm(self.snapshot())
        other = os.path.join(self.snaps, "SESSION-SUMMARY-other.md")
        with open(other, "w") as f:
            f.write("# other session\n")
        self.arm(other, CLAUDE_CODE_SESSION_ID=SID_B, CLAUDE_PID=5555)
        self.assertIn("other session", self.start(CLAUDE_PID=5555).stdout)
        self.assertIn("we were testing", self.start(CLAUDE_PID=4242).stdout)

    def test_summary_url_is_shown_first(self):
        snap = self.snapshot("summary_url: https://example.com/page/1\n# Session\n")
        self.arm(snap)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn('"Previous conversation: https://example.com/page/1"', ctx)

    def test_plugin_option_reaches_the_command(self):
        custom = os.path.join(os.path.dirname(self.snaps), "custom")
        env = {k: v for k, v in self.env.items() if k != "SAVE_CLEAR_SNAPSHOT_DIR"}
        self.env = env
        self.start(CLAUDE_PLUGIN_OPTION_SNAPSHOT_DIR=custom)  # hook env has the option
        r = self.run_py("bin/save-clear", ["dir"])           # Bash env does not
        self.assertEqual(r.stdout.splitlines()[0], custom)
        self.assertTrue(os.path.isdir(custom))

    def test_dir_project_prints_transcript_path(self):
        sid = "aaaaaaaa-1111-2222-3333-444444444444"
        cfg = os.path.join(self.t, "cfgdir")
        os.makedirs(os.path.join(cfg, "projects", "p"))
        tp = os.path.join(cfg, "projects", "p", sid + ".jsonl")
        with open(tp, "w") as f:
            f.write("{}\n")
        r = self.run_py("bin/save-clear", ["dir", "--project", "x"], CLAUDE_CODE_SESSION_ID=sid, CLAUDE_CONFIG_DIR=cfg)
        self.assertIn("transcript: " + tp, r.stdout)

    def summary_with(self, name, requests, previous="null"):
        os.makedirs(self.snaps, exist_ok=True)
        p = os.path.join(self.snaps, name)
        with open(p, "w", encoding="utf8") as f:
            f.write(f"---\nsession_id: x\nprevious_snapshot: {previous}\nproject: my-proj\n---\n# s\n## Last topic\nx\n"
                    + requests + "## What was done\n- other bullet\n")
        return p

    def test_dir_project_prints_the_open_requests_of_the_previous_summary(self):
        self.summary_with("SESSION-SUMMARY-20260101-000000-a.md",
                          '## Requests not done yet\n- "pro rata" (08:15): not started\n  - asked twice\n- "tax column"\n')
        out = self.run_py("bin/save-clear", ["dir", "--project", "my-proj"]).stdout
        self.assertIn("open requests in previous_snapshot (3;", out)
        self.assertIn('- NOT proven: "pro rata" (08:15): not started\n- NOT proven: asked twice\n- NOT proven: "tax column"\n', out)
        self.assertNotIn("other bullet", out)
        self.assertNotIn("open requests", self.run_py("bin/save-clear", ["dir", "--project", "new-one"]).stdout)

    def test_skill_template_has_open_requests(self):
        with open(os.path.join(ROOT, "skills", "save-clear", "SKILL.md"), encoding="utf8") as f:
            self.assertIn("\n   ## Requests not done yet (REQUIRED", f.read())

    def test_skill_template_has_standing_rules_and_transcript(self):
        with open(os.path.join(ROOT, "skills", "save-clear", "SKILL.md"), encoding="utf8") as f:
            s = f.read()
        self.assertIn("## Standing rules of this session", s)
        self.assertIn("transcript: <transcript>", s)


DROPPED = "[left the list without a word, check]"
PROMISES = "## Promises of Claude not done yet"
SETTLED = "## Already settled (may be out of date: check before relying on it)"
Q_ALWAYS = "Should the export always skip weekends?"


class QuotedRules(Base):
    """arm-resume accepts a rule or a request only with the user's words from the transcript. Made-up chats."""

    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.t, "cfg")
        os.makedirs(os.path.join(self.cfg, "projects", "p"))
        os.makedirs(self.snaps, exist_ok=True)
        self.n, self.day = 0, "2026-03-04"

    def rec(self, **kw):
        self.n += 1
        return dict({"uuid": f"{self.n:08x}-0000-0000-0000-000000000000", "timestamp": f"{self.day}T12:{self.n % 60:02d}:00.000Z"}, **kw)

    def typed(self, text, **kw):
        return self.rec(type="user", message={"role": "user", "content": text}, **kw)

    def queued(self, text, **kw):
        return self.rec(type="attachment", attachment={"type": "queued_command", "prompt": text}, **kw)

    def asked(self, question, answer, header="Export", as_text=False, labels=("Yes", "No"), error=False):
        tid = f"toolu_{self.n}"
        q = {"question": question, "header": header, "options": [{"label": x} for x in labels]}
        text = f'Your questions have been answered: "{question}"="{answer}". You can now continue.'
        res = self.rec(type="user", message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "content": text, **({"is_error": True} if error else {})}]})
        if not as_text and not error:
            res["toolUseResult"] = {"questions": [q], "answers": {question: answer} if answer else {}}
        return [self.rec(type="assistant", message={"content": [
            {"type": "tool_use", "id": tid, "name": "AskUserQuestion", "input": {"questions": [q]}}]}), res]

    def compaction(self, text="This session is being continued from a previous conversation. Never email the client."):
        return self.typed(text, isCompactSummary=True)

    def chat(self, sid, *records):
        path = os.path.join(self.cfg, "projects", "p", sid + ".jsonl")
        with open(path, "w", encoding="utf8") as f:
            for r in records:
                for x in r if isinstance(r, list) else [r]:
                    f.write(json.dumps(x) + "\n")
        return path

    def snap(self, name="b", rules="none", requests="none", previous="null", sid=SID_A, extra="", head=""):
        p = os.path.join(self.snaps, f"SESSION-SUMMARY-2026030{ord(name) - 96}-000000-{name}.md")
        with open(p, "w", encoding="utf8") as f:
            f.write(f"---\nsession_id: {sid}\nprevious_snapshot: {previous}\n{head}---\n# s\n## Last topic\nx\n"
                    f"## Standing rules of this session\n{rules}\n## Requests not done yet\n{requests}\n"
                    f"## What was done\n- other bullet\n{extra}")
        return p

    def go(self, snap, sid=SID_A, **env):
        return self.arm(snap, CLAUDE_CODE_SESSION_ID=sid, CLAUDE_CONFIG_DIR=self.cfg, **env)

    def cmd(self, *args, sid=SID_A):
        return self.run_py("bin/save-clear", args, CLAUDE_CODE_SESSION_ID=sid, CLAUDE_CONFIG_DIR=self.cfg)

    def read(self, p):
        """The snapshot; the times the check fills in are cut back to the date the tests write."""
        with open(p, encoding="utf8") as f:
            return re.sub(r"\| 2026-03-0\d \d\d:\d\d \|", "| 2026-03-04 |", f.read())

    def section(self, p, name):
        return self.read(p).split(f"## {name}", 1)[1].split("\n", 1)[1].split("\n## ", 1)[0].strip()

    def ok(self, snap, **kw):
        r = self.go(snap, **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("auto-resume armed", r.stdout)
        return r

    def refused(self, snap, *why):
        r = self.go(snap)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("NOT armed", r.stderr)
        for w in why:
            self.assertIn(w, r.stderr)
        self.assertFalse(os.path.exists(self.flag_path("pending_resume.json")))
        return r

    def test_typed_queued_and_button_messages_are_listed(self):
        self.chat(SID_A, self.typed("use blue for the header"), self.queued("and keep the logo small"),
                  self.asked("Which font?", "Serif, please"), self.asked("Which size?", "Twelve points", as_text=True),
                  self.typed([{"type": "text", "text": "see this picture"}, {"type": "image"}]),
                  self.typed("<command-name>/goal</command-name>\n<command-args>finish the footer</command-args>"),
                  self.rec(type="attachment", attachment={"type": "goal_status", "sentinel": True, "condition": "ship it by noon"}),
                  self.rec(type="system", subtype="local_command", content="<command-name>/goal</command-name>\n<command-args></command-args>"),
                  self.rec(type="attachment", attachment={"type": "goal_status", "sentinel": True, "condition": "and tidy up after"}),
                  self.typed("<command-name>/goal</command-name>\n<command-args></command-args>"))
        out = self.cmd("messages").stdout
        for want in ("[u-00000001] 2026-03-0", "typed: use blue for the header", "queued: and keep the logo small",
                     '.1] 2026-03-0', 'button: "Which font?" -> "Serif, please"', '"Which size?" -> "Twelve points"',
                     "see this picture", "finish the footer", "typed: ship it by noon", "typed: and tidy up after", "8 message(s) of the user"):
            self.assertIn(want, out)

    def test_what_is_not_the_users_is_left_out(self):
        self.chat(SID_A, self.typed("a real message"), self.compaction(), self.typed("meta text", isMeta=True),
                  self.typed("Stop hook feedback:\nzzz"), self.typed("<task-notification>zzz</task-notification>"),
                  self.typed("Base directory for this skill: zzz"), self.typed(RESUME_MSG),
                  self.typed("zzz from a plugin", origin={"kind": "plugin", "name": "x"}),
                  self.queued("zzz from a peer", origin={"kind": "peer"}), self.typed("zzz side", isSidechain=True),
                  self.asked("Never answered zzz?", ""), self.asked("Refused zzz?", "x", error=True),
                  self.asked("Clear now zzz?", "Go ahead", header="save-clear", labels=("Go ahead", "Wait")),
                  self.typed("<system-reminder>zzz</system-reminder>read this:\n<pasted_content id=\"a1\">zzz\n"
                             "</pasted_content>zzz\n</pasted_content id=\"a1\">\n> zzz quoted\nthanks"))
        out = self.cmd("messages").stdout
        self.assertNotIn("zzz", out)
        self.assertNotIn("Never email", out)
        self.assertIn("2 message(s) of the user", out)
        self.assertIn("characters left out: not the user's own words]", out)
        self.assertIn("thanks", out)
        self.assertIn("compacted: 1 time in this session", out)

    def test_long_messages_and_long_chats_come_in_pages_with_marks(self):
        self.chat(SID_A, self.typed("start " + "word " * 5000 + "the end"), *[self.typed(f"message number {i} " + "x" * 900) for i in range(40)])
        first = self.cmd("messages").stdout
        self.assertLess(len(first), 16000)
        self.assertRegex(first, r"\[cut: \d+ more characters\] \[whole message: save-clear messages --id u-00000001\]")
        self.assertIn("next: save-clear messages --page 2", first)
        pages = int(first.split("page 1 of ")[1].split(".")[0])
        rest = "".join(self.cmd("messages", "--page", str(i)).stdout for i in range(1, pages + 1))
        self.assertTrue(all(f"message number {i} " in rest for i in range(40)))
        whole = self.cmd("messages", "--id", "u-00000001").stdout
        self.assertIn("page 1 of 3", whole)
        self.assertIn("the end", self.cmd("messages", "--id", "u-00000001", "--page", "3").stdout)
        self.assertIn("message number 7 ", self.cmd("messages", "--search", "NUMBER 7").stdout)
        self.assertEqual(self.cmd("messages", "--id", "u-ffffffff").returncode, 1)
        self.assertEqual(self.cmd("messages", "--nope").returncode, 2)

    def test_proven_lines_pass_and_the_resume_says_what_a_rule_is(self):
        self.chat(SID_A, self.typed("please do not email the client yet"), self.compaction(), self.queued("add the tax column too"))
        rule = '- No email to the client | "do not email the client yet" | 2026-03-04 | scope: March invoice | u-00000001'
        req = '- "add the tax column too" | 2026-03-04 | u-00000003 | not started'
        s = self.snap(rules=rule, requests=req)
        self.ok(s)
        text = self.read(s)
        self.assertIn(rule + "\n", text)
        self.assertIn(req + "\n", text)
        self.assertNotIn("Not confirmed", text)
        self.assertIn("compacted: 1 time in this session, last 2026-03-0", text.split("\n---")[0])
        self.ok(s)
        self.assertEqual(self.read(s), text, "a second arm changes nothing")
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertLess(ctx.index("RULES: only the lines under"), ctx.index("ORDER:"))
        self.assertIn("the quote wins", ctx)

    def test_a_guess_or_a_rule_only_in_the_compaction_summary_is_refused(self):
        self.chat(SID_A, self.typed("write the report for the client"), self.compaction())
        self.refused(self.snap(rules="- Never email the client (always)"), "it lacks the user's exact words in quotes")
        self.refused(self.snap(rules='- Never email the client | "Never email the client" | 2026-03-04 | scope: always | u-00000002'),
                     "no message of the user has the id u-00000002")

    def test_wrong_id_gets_the_right_one_and_a_wrong_date_is_refused(self):
        self.chat(SID_A, self.typed("keep the old logo"), self.typed("something else entirely"))
        self.refused(self.snap(rules='- Old logo | "keep the old logo" | 2026-03-04 | scope: site | u-00000002'),
                     "these words are not in that message", 'These words are in u-00000001: use "keep the old logo" | 2026-03-0')
        self.refused(self.snap(rules='- Old logo | "keep the old logo" | 2026-01-01 | scope: site | u-00000001'), "not 2026-01-01")

    def test_the_time_comes_from_the_transcript(self):
        self.chat(SID_A, self.typed("keep the old logo"))
        s = self.snap(rules='- Old logo | "keep the old logo" | 2026-03-04 23:59 | scope: site | u-00000001')
        self.ok(s)
        with open(s, encoding="utf8") as f:
            self.assertRegex(f.read(), r"\| 2026-03-0\d \d\d:01 \| scope: site")

    def test_scope_always_needs_words_that_say_always(self):
        self.chat(SID_A, self.typed("no need to call her, we print it here"), self.typed("never push to main"),
                  self.asked(Q_ALWAYS, "Yes"), self.asked(Q_ALWAYS, "No, only this time"))
        line = '- {} | "{}" | 2026-03-04 | scope: {} | {}'
        for scope in ("always", "always in this folder", "this project", "every session", "sempre"):
            self.refused(self.snap(rules=line.format("Do not call her", "no need to call her", scope, "u-00000001")), "do not say so")
            os.unlink(os.path.join(self.state, "check-tries", SID_A + ".json"))
        self.refused(self.snap(rules=line.format("Do not call her", "no need to call her", "this task only", "u-00000001")), "name it")
        os.unlink(os.path.join(self.state, "check-tries", SID_A + ".json"))
        self.refused(self.snap(rules=f'- Skip weekends | "{Q_ALWAYS}" -> "No, only this time" | 2026-03-04 | scope: always | u-00000005.1'),
                     "do not say so")
        self.ok(self.snap(rules=line.format("Do not call her", "no need to call her", "test of the export", "u-00000001") + "\n"
                          + line.format("No push to main", "never push to main", "always", "u-00000002") + "\n"
                          + f'- Skip weekends | "{Q_ALWAYS}" -> "Yes" | 2026-03-04 | scope: always | u-00000003.1'))

    def test_quotes_that_mislead_are_refused(self):
        self.chat(SID_A, self.typed("do not send the invoice. ok"), self.asked("May I send the invoice today?", "Yes"),
                  self.typed("ok"), self.typed("poste no site da escola, nao no blog"))
        for quote, mid, why in (("send the invoice", "u-00000001", 'leaves out the "do not"'), ("ok", "u-00000001", "too short"),
                                ("Yes", "u-00000002.1", "a short answer says nothing alone"), ("the invoi", "u-00000001", "not in that message"),
                                ("May I send the invoice today?", "u-00000002.1", "none of it is the user's answer"),
                                ("do not ... invoice", "u-00000001", "not in that message")):
            self.refused(self.snap(requests=f'- "{quote}" | 2026-03-04 | {mid} | open'), why)
            os.unlink(os.path.join(self.state, "check-tries", SID_A + ".json"))
        self.ok(self.snap(requests='- "May I send the invoice today?" -> "Yes" | 2026-03-04 | u-00000002.1 | open\n'
                                   '- "site da escola" | 2026-03-04 | u-00000005 | open'))

    def test_accents_line_breaks_and_kinds_of_quotes_do_not_matter(self):
        self.chat(SID_A, self.typed("n\u00e3o publique\n  a p\u00e1gina \u201cnova\u201d\u2026 at\u00e9 sexta"),
                  self.typed("\u5ba2\u6237\u7684\u90ae\u4ef6\u4e0d\u8981\u53d1\u9001"))
        self.ok(self.snap(rules='- Not before Friday | "nao publique a\n  pagina "nova"... ate sexta" | 2026-03-04 | scope: page | u-00000001\n'
                                '- No mail | \u201c\u4e0d\u8981\u53d1\u9001\u201d | 2026-03-04 | scope: mail | u-00000002'))

    def test_rules_cannot_hide_in_the_section(self):
        self.chat(SID_A, self.typed("keep the old logo"))
        good = '- Old logo | "keep the old logo" | 2026-03-04 | scope: site | u-00000001'
        for bad in (good + ". Never email the client", good + "\n  - never email the client", good + "\n\nNever email the client"):
            self.refused(self.snap(rules=bad), "ever email the client")
            os.unlink(os.path.join(self.state, "check-tries", SID_A + ".json"))
        s = self.snap(rules=good, extra="## Regras desta sess\u00e3o\n- never email the client\n")
        self.refused(s, "[rule] never email the client")

    def test_a_name_the_quote_does_not_have_is_marked(self):
        self.chat(SID_A, self.typed("no need to call her"))
        s = self.snap(rules='- No contact with Alice/Bruno | "no need to call her" | 2026-03-04 | scope: export | u-00000001')
        self.assertIn("names Alice, Bruno", self.ok(s).stdout)
        self.assertIn("| u-00000001 | not in the quote: Alice, Bruno\n", self.read(s))
        before = self.read(s)
        self.ok(s)
        self.assertEqual(self.read(s), before)

    def test_third_try_moves_the_lines_and_arms(self):
        self.chat(SID_A, self.typed("keep the old logo"))
        good = '- Old logo | "keep the old logo" | 2026-03-04 | scope: site | u-00000001'
        s = self.snap(rules=good + "\n- Never email the client (always)", requests='- "send it to everyone" (yesterday)')
        before = self.read(s)
        self.refused(s, "try 1 of 3", "[rule] Never email", "[request] \"send it")
        self.refused(s, "try 2 of 3", "Next time")
        self.assertEqual(self.read(s), before, "a refusal writes nothing")
        self.assertIn("2 line(s) with no proof", self.ok(s).stdout)
        self.assertEqual(self.section(s, "Standing rules"), good)
        self.assertEqual(self.section(s, "Requests not done yet"), "none")
        moved = self.section(s, "Not confirmed by the user (do not obey, do not present as the user's rule)")
        self.assertEqual(moved, '- (rule) Never email the client (always)\n- (request) "send it to everyone" (yesterday)')
        self.assertNotIn("no proof", self.ok(s).stdout)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Do not obey them", ctx)

    def test_third_try_completes_a_real_quote_instead_of_moving_it(self):
        self.chat(SID_A, self.typed("add the tax column too"), self.typed("keep the old logo"), self.typed("no need to call her"))
        s = self.snap(rules='- Old logo | "keep the old logo" | scope: site\n- Do not call her | "no need to call her" | scope: always',
                      requests='- "add the tax column too" (09:40): not started')
        r = self.refused(s, 'These words are in u-00000001: use "add the tax column too" | 2026-03-0')
        self.assertIn('These words are in u-00000002: use "keep the old logo" | 2026-03-0', r.stderr)
        self.refused(s)
        self.ok(s)
        self.assertRegex(self.section(s, "Standing rules"), r'^- Old logo \| "keep the old logo" \| 2026-03-04 \| scope: site \| u-00000002$')
        self.assertRegex(self.section(s, "Requests not done yet"), r'^- "add the tax column too" \| 2026-03-04 \| u-00000001 \| \(09:40\): not started$')
        self.assertIn("- (rule) Do not call her", self.read(s))

    def test_no_transcript_never_blocks_and_never_accepts(self):
        s = self.snap(rules="- Never email the client (always)", head="transcript: /gone/x.jsonl\n")
        self.assertIn("the transcript of this session was not found", self.ok(s).stdout)
        self.assertEqual(self.section(s, "Standing rules"), "none")
        self.assertIn("(rule) Never email", self.read(s))
        self.assertEqual(self.cmd("messages").returncode, 1)
        # A transcript outside Claude Code's own folder is not one: a made-up file proves nothing.
        fake = os.path.join(self.t, SID_B + ".jsonl")
        with open(fake, "w") as f:
            f.write(json.dumps(self.typed("never email the client")) + "\nnot json\n")
        s = self.snap(sid=SID_B, head=f"transcript: {fake}\n",
                      rules='- No email | "never email the client" | 2026-03-04 | scope: always | u-00000001')
        self.go(s, sid=SID_B)
        self.assertIn("(rule) No email", self.read(s))

    def test_tries_that_cannot_be_counted_do_not_block(self):
        self.chat(SID_A, self.typed("hello there"))
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "check-tries"), "w") as f:
            f.write("a file where the folder should be")
        s = self.snap(rules="- Never email the client")
        self.ok(s)
        self.assertIn("(rule) Never email", self.read(s))

    def test_carried_rule_is_checked_in_the_transcript_it_came_from(self):
        self.chat(SID_B, self.typed("never push to main"), self.typed("no need to call her"))
        true = '- No push to main | "never push to main" | 2026-03-04 | scope: always | u-00000001'
        false = "- Never call her (always)"
        old = self.snap("a", rules=true + "\n" + false, sid=SID_B)
        self.chat(SID_A, self.typed("go on with the export"))
        out = self.cmd("dir", "--project", "x").stdout
        self.assertNotIn("proven", out, "another project's summary")
        self.refused(self.snap("b", rules=true + "\n" + false, previous=old), "[rule] Never call her")
        s = self.snap("b", rules=true, previous=os.path.basename(old))
        self.assertIn("1 line(s) of the earlier summary have no message", self.ok(s).stdout)
        self.assertEqual(self.section(s, "Standing rules"), true)
        self.assertIn("(rule) Never call her", self.read(s))
        # two saves later the words are still found, and an "always" rule that vanished comes back
        self.chat(SID_NEW, self.typed("next step please"))
        s3 = self.snap("c", previous=s, sid=SID_NEW)
        self.assertIn("1 standing rule(s) of the earlier summary were nowhere", self.ok(s3, sid=SID_NEW).stdout)
        self.assertEqual(self.section(s3, "Standing rules"), true + " " + DROPPED)
        s3 = self.snap("c", previous=s, sid=SID_NEW, extra="- u-00000001 never push to main was cancelled by the user\n")
        self.ok(s3, sid=SID_NEW)
        self.assertEqual(self.section(s3, "Standing rules"), "none")

    def test_a_check_that_breaks_arms_but_vouches_for_nothing(self):
        self.chat(SID_A, self.typed("hello there"))
        old = self.snap("a", requests=f'- "hello there" | {self.day} | u-00000001 | open',
                        extra=f"{PROMISES}\n- rerun tests | {self.day} 12:00 | waiting\n")
        s = self.snap(rules="- Never email the client", head="quotes_checked: yes\n", previous=old)
        code = ("import runpy, sys; sys.path.insert(0, sys.argv[1] + '/lib'); import evidence\n"
                "def broken(*a): raise RuntimeError('x')\n"
                "evidence.check = broken; sys.argv = ['save-clear', 'arm-resume', sys.argv[2]]\n"
                "runpy.run_path(evidence.__file__[:-len('lib/evidence.py')] + 'bin/save-clear', run_name='__main__')")
        env = dict(self.env, CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CONFIG_DIR=self.cfg, CLAUDE_PID="4242")
        r = subprocess.run([PY, "-c", code, ROOT, s], capture_output=True, text=True, encoding="utf-8", env=env, cwd=self.proj)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("could not be checked", r.stdout)
        self.assertIn("quotes_checked: no", self.read(s))
        self.assertIn("hello there", self.section(s, "Requests not done yet"))
        self.assertIn("rerun tests", self.read(s))
        self.assertEqual(self.read(s).count(DROPPED), 2)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("were NOT checked", ctx)

    def test_dir_shows_which_earlier_lines_are_proven(self):
        self.chat(SID_B, self.typed("add the tax column too"))
        self.snap("a", rules="- Never call her", sid=SID_B, head="project: x\n",
                  requests='- "add the tax column too" (09:40): not started')
        self.chat(SID_A, self.typed("go on"), self.compaction())
        out = self.cmd("dir", "--project", "x").stdout
        self.assertIn("- NOT proven: Never call her", out)
        self.assertRegex(out, r'- proven: "add the tax column too" \| 2026-03-0\d \d\d:\d\d \| u-00000001 \| ')
        self.assertIn("compacted: 1 time in this session", out)

    def test_the_snapshot_that_opened_the_session_wins(self):
        self.chat(SID_B, self.typed("hello there"))
        old = self.snap("a", sid=SID_B, head="project: x\n")
        self.snap("c", sid=SID_B, head="project: x\n")
        text = json.dumps({"hookSpecificOutput": {"additionalContext": f"## Previous session (auto-resume)\n\nSnapshot: `{old}`\n"}})
        self.chat(SID_A, self.rec(type="attachment", attachment={"type": "hook_success", "hookEvent": "SessionStart", "stdout": text}))
        self.assertIn(f"previous_snapshot (this session was opened from it): {old}", self.cmd("dir", "--project", "x").stdout)

    def test_lost_requests_come_back_only_when_proven(self):
        self.chat(SID_B, self.typed("add the tax column too"))
        old = self.snap("a", sid=SID_B, requests='- "add the tax column too" (09:40): not started\n- "paint it red" (09:41)')
        self.chat(SID_A, self.typed("go on"))
        s = self.snap("b", previous=old)
        for again in (False, True):
            r = self.ok(s)
            self.assertEqual("put back" in r.stdout, not again)
            self.assertEqual(self.read(s).count("[left the list without a word, check]"), 1)
            self.assertIn("| u-00000001 | (09:40): not started", self.section(s, "Requests not done yet"))
            self.assertIn('(request) "paint it red"', self.read(s))
            self.assertIn("## What was done\n- other bullet\n", self.read(s))
        s = self.snap("b", previous=old, extra='- done: "add the tax column too" u-00000001, tested; "paint it red" cancelled\n')
        self.ok(s)
        self.assertEqual(self.section(s, "Requests not done yet"), "none")

    def twice(self, snap):
        self.ok(snap)
        with open(snap, "rb") as f:
            first = f.read()
        self.ok(snap)
        with open(snap, "rb") as f:
            self.assertEqual(f.read(), first, "arming twice must leave the file byte for byte the same")
        return first.decode("utf8").replace("\r\n", "\n")

    def test_each_request_and_rule_in_one_message_is_carried_separately(self):
        words = ['export "A | B" tomorrow', 'check the café totals', 'print the report']
        rules = [f'- {q} | "{q}" | {self.day} | scope: always | u-00000001' for q in ("always use CSV", "never email reports")]
        self.chat(SID_A, self.typed(". ".join(words + ["always use CSV", "never email reports"])))
        rows = [f'- "{q}" | {self.day} | u-00000001 | open' for q in words]
        for n in (2, 3):
            old = self.snap("a", rules="\n".join(rules), requests="\n".join(rows[:n]))
            s = self.snap(previous=old, rules=rules[0], requests="\n".join(rows[:1] + rows[2:n]))
            text = self.twice(s)
            self.assertEqual(text.count(DROPPED), 2)
            self.assertIn(rows[1] + " " + DROPPED, self.section(s, "Requests not done yet"))
            self.assertIn(rules[1] + " " + DROPPED, self.section(s, "Standing rules"))
            self.assertEqual(text.count(words[0]), 1)

    def test_done_entry_with_evidence_id_or_two_items(self):
        a, b = "read the email but keep a tab open", "read the email but archive it"
        self.chat(SID_A, self.typed(a), self.typed(b))
        old = self.snap("a", requests=f'- "{a}" | {self.day} | u-00000001 | open\n- "{b}" | {self.day} | u-00000002 | open')
        for entry, left in ((f'1. "{a}" (u-00000001): tab CANCELLED with "Email only" (u-00000003.3).', [b]),
                            (f'- "{b}" (u-00000002): went live with their ok (u-00000001).', [a]),
                            (f'- "{a}" (u-00000001) and "{b}" (u-00000002): done', [])):
            with self.subTest(entry=entry):
                s = self.snap(previous=old, extra=entry + "\n")
                self.ok(s)
                self.assertEqual([q for q in (a, b) if q in self.section(s, "Requests not done yet")], left)

    def test_chain_limit_does_not_invalidate_proven_lines(self):
        self.chat(SID_A, self.typed("do it"), self.typed("do more"))
        old = self.snap("a", requests=f'- "do it" | {self.day} | u-00000001 | open')
        s = self.snap(previous=old, requests=f'- "do more" | {self.day} | u-00000002 | open',
                      extra='- "do it" u-00000001 done\n')
        self.limited_check(s, "CHAIN_MAX = 1")
        self.assertIn("quotes_checked: yes", self.read(s))
        self.assertNotIn(DROPPED, self.read(s))

    def test_negated_completion_outside_the_quote(self):
        self.chat(SID_A, self.typed("do it"))
        old = self.snap("a", requests=f'- "do it" | {self.day} | u-00000001 | open',
                        extra=f"{PROMISES}\n- rerun tests | {self.day} 12:00 | p-12345678 | waiting\n")
        for status in ("not done", "isn't done", "nao feito", "não foi feito", "no se hizo", "no hecho",
                       "pas fait", "nicht erledigt"):
            with self.subTest(status=status):
                s = self.snap(previous=old, extra=f'- {status} u-00000001 "do it"\n- {status} p-12345678 "rerun tests"\n')
                self.ok(s)
                self.assertEqual(self.read(s).count(DROPPED), 2)
        s = self.snap(previous=old, extra='- done u-00000001 "do it", not on Friday\n'
                                         '- done p-12345678 "rerun tests", previously "not done"\n')
        self.assertNotIn(DROPPED, self.twice(s))

    def test_only_clear_completions_retire_requests_and_promises(self):
        self.chat(SID_A, self.typed("deploy to production"))
        old = self.snap("a", requests=f'- "deploy to production" | {self.day} | u-00000001 | open',
                        extra=f"{PROMISES}\n- rerun tests | {self.day} 12:00 | p-12345678 | waiting\n")
        for status in ("**not** done", "not complete", "_never_ actually done", "maybe done", "done?", "pending",
                       "done _if_ approved", "**não** feito", "~~done~~", "❌", "in progress", "blocked on approval",
                       "em andamento", "no se completó", "sin hacer", "started — pending approval",
                       "iniciado — aguardando aprovação", "awaiting approval", "TODO after approval", "WIP", "en progreso",
                       "no se desplegó", "open", "still open", "continua aberto", "sigue abierto", "TODO", "TODO API tests", "Left as TODO", "TODO complete the migration", "Todo add tests", "por hacer", "still needs work", "Started working on it", "Implementação iniciada",
                       "done; PR #42 open", "done, server started", "**done**", "done — not tested on Windows",
                       "TODO correct typo", "TODO list endpoints", "TODO OS upgrade", "Confirmed migration started and is still running",
                       "Confirmado que a migração foi iniciada e ainda está rodando", "Done but still failing on Windows",
                       "Confirmado que la migración se ha iniciado y sigue ejecutándose", "em aberto", "ficou em aberto", "en espera",
                       "sigue en espera", "hecho TODO add tests", "left in the TODO", "No he hecho todo, falta publicar", "No he hecho todo",
                       "Aún no hemos hecho todo", "No se ha hecho todo", "hecho todo, falta publicar", "Hecho TODO: add tests",
                       "Confirmed: started and is still running", "Confirmed migration started and is still working on it",
                       "done, 3 rounds; PR #70 merged, no findings", "feito sem erros, não testei no Windows"):
            with self.subTest(status=status):
                s = self.snap(previous=old, extra=f'- u-00000001 "deploy to production": {status}\n'
                                                 f'- p-12345678 "rerun tests": {status}\n')
                self.ok(s)
                self.assertEqual(self.read(s).count(DROPPED), 0 if status.startswith(("done,", "done;", "done —", "**done")) else 1 if "sem erros" in status else 2)

    def test_finished_statuses_that_look_unfinished_still_close(self):
        self.chat(SID_A, self.typed("deploy to production"))
        old = self.snap("a", requests=f'- "deploy to production" | {self.day} | u-00000001 | open')
        for status in ("hecho todo", "Hecho todo.", "todo listo", "todo correcto", "todo funciona", "todo o fluxo testado",
                       "updated the todo list", "Verified that the tests still work", "checked, still passing",
                       "Verified: server started successfully", "confirmado que ainda funciona"):
            with self.subTest(status=status):
                s = self.snap(previous=old, extra=f'- u-00000001 "deploy to production": {status}\n')
                self.ok(s)
                self.assertNotIn(DROPPED, self.read(s))

    def test_button_answer_must_appear_outside_the_question(self):
        question = "Should I run Windows or Linux?"
        self.chat(SID_A, self.asked(question, "Linux"))
        old = self.snap("a", requests=f'- "{question}" -> "Linux" | {self.day} | u-00000001.1 | open')
        for result in ("Ran Windows", "done", '-> "Linux"', "Ran Linux"):
            s = self.snap(previous=old, extra=f'- u-00000001.1 "{question}" — {result}\n')
            self.assertEqual(DROPPED in self.twice(s), "Linux" not in result, result)

    def test_a_one_word_answer_must_stand_alone(self):
        for mid, question, answer, other in (("u-00000001.1", "Qual ambiente?", "Produção", "implantado em pré-produção"),
                                             ("u-00000003.1", "Which language?", "C++", "Implemented in C#")):
            self.chat(SID_A, self.asked(question, answer))
            old = self.snap("a", requests=f'- "{question}" -> "{answer}" | {self.day} | {mid} | open')
            for result in (other, f"feito em {answer}"):
                s = self.snap(previous=old, extra=f'- {mid} "{question}": {result}\n')
                self.assertEqual(DROPPED in self.twice(s), result == other, result)

    def test_a_rules_subheading_inside_the_requests_cuts_no_text(self):
        self.chat(SID_A, self.typed("send invoice"))
        for intro in ("- ", "Still pending:\n"):
            self.rules_subheading(intro)

    def rules_subheading(self, intro):
        s = self.snap(requests=f'### Session rules\n{intro}"never said" | {self.day} | u-00000009 | open',
                      extra="- kept one\n- kept two\n## Findings\n- kept three\n")
        for _ in range(3):
            self.go(s)
        text = self.read(s)
        for kept in ("kept one", "kept two", "## Findings", "kept three"):
            self.assertIn(kept, text)
        self.assertEqual(text.count("never said"), 1)

    def test_case_distinguishes_flags_in_one_message(self):
        self.chat(SID_A, self.typed("test curl -i. test curl -I"))
        a, b = [f'- "test curl -{flag}" | {self.day} | u-00000001 | open' for flag in "iI"]
        old = self.snap("a", requests=a + "\n" + b)
        s = self.snap(previous=old, requests=a)
        self.twice(s)
        self.assertIn(b + " " + DROPPED, self.read(s))
        s = self.snap(previous=old, extra='- u-00000001 "test curl -i"\n')
        self.assertEqual(self.twice(s).count(DROPPED), 1)
        self.assertIn(b + " " + DROPPED, self.read(s))

    def test_requests_under_subheadings_are_checked_resumed_and_carried(self):
        self.chat(SID_A, self.typed("send invoice"))
        req = f'- "send invoice" | {self.day} | u-00000001 | open'
        old = self.snap("a", requests=f"none\n### Billing\n###### Today\n{req}")
        self.assertRegex(self.twice(old), r'send invoice" \| \d{4}-\d\d-\d\d \d\d:\d\d')
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("The user asked for things", ctx)
        s = self.snap(previous=old)
        self.twice(s)
        self.assertIn(req + " " + DROPPED, self.read(s))

    def test_exact_quote_distinguishes_punctuation(self):
        self.chat(SID_A, self.typed("test C++. test C#"))
        rows = [f'- "test {lang}" | {self.day} | u-00000001 | open' for lang in ("C++", "C#")]
        old = self.snap("a", requests="\n".join(rows))
        s = self.snap(previous=old, extra='- done u-00000001 "test C++"\n')
        self.assertEqual(self.twice(s).count(DROPPED), 1)
        self.assertIn("test C#", self.section(s, "Requests not done yet"))

    def test_wrapped_completion_with_a_quoted_pipe(self):
        self.chat(SID_A, self.typed("run ls | grep foo"))
        old = self.snap("a", requests=f'- "run ls | grep foo" | {self.day} | u-00000001 | open')
        s = self.snap(previous=old, extra='- u-00000001\n  "run ls | grep foo"\n')
        self.assertNotIn(DROPPED, self.twice(s))

    def test_settled_subject_can_contain_an_arrow(self):
        rows = "".join(f"- user->{name}() -> {result} | {self.day} 12:00\n"
                       for name, result in (("login", "passed"), ("logout", "failed")))
        s = self.snap(extra=f"{SETTLED}\n{rows}")
        self.assertEqual(len(set(re.findall(r"s-[0-9a-f]{8}", self.twice(s)))), 2)

    def test_current_completion_does_not_read_old_transcripts(self):
        self.chat(SID_A, self.typed("send invoice"))
        self.chat(SID_B, self.typed("old message"))
        old = self.snap("a", sid=SID_B, requests=f'- "send invoice" | {self.day} | u-00000001 | open')
        s = self.snap(previous=old, extra='- done u-00000001 "send invoice"\n')
        code = ("import sys; sys.path.insert(0, sys.argv[1] + '/lib'); import evidence\n"
                "from unittest.mock import patch\n"
                "with patch.object(evidence, 'read_transcript', wraps=evidence.read_transcript) as read:\n"
                "    print(evidence.check(sys.argv[2])[0], read.call_count)")
        r = subprocess.run([PY, "-c", code, ROOT, s], capture_output=True, text=True, cwd=self.proj,
                           env=dict(self.env, CLAUDE_CONFIG_DIR=self.cfg))
        self.assertEqual(r.stdout.strip(), "True 1", r.stderr)
        self.assertNotIn(DROPPED, self.read(s))

    def test_button_question_alone_cannot_close_the_answer(self):
        question = "Should I run all tests on Windows?"
        path = self.chat(SID_A, self.asked(question, "Do Linux instead"))
        old = self.snap("a", requests=f'- "{question}" -> "Do Linux instead" | {self.day} | u-00000001.1 | open')
        for words, closed in (("run all tests on Windows", False), ("Do Linux instead", True)):
            with self.subTest(words=words):
                s = self.snap(previous=old, extra=f"- done u-00000001.1 {words}\n")
                self.assertEqual(DROPPED not in self.twice(s), closed)
        os.unlink(path)
        s = self.snap(previous=old, extra="- done u-00000001.1 run all tests on Windows\n")
        self.assertIn(DROPPED, self.twice(s))

    def test_whole_short_message_and_button_answer_with_arrow(self):
        answer = 'Change "A" -> "B"'
        self.chat(SID_A, self.typed("ok"), self.asked("Which change?", answer))
        self.ok(self.snap(requests=f'- "ok" | {self.day} | u-00000001 | open\n'
                                   f'- "Which change?" -> "{answer}" | {self.day} | u-00000002.1 | open'))

    def test_distinct_japanese_requests(self):
        self.chat(SID_A, self.typed("カートを開く。カードを開く"))
        a, b = [f'- "{q}" | {self.day} | u-00000001 | open' for q in ("カートを開く", "カードを開く")]
        old = self.snap("a", requests=a + "\n" + b)
        s = self.snap(previous=old, requests=a, extra='- done u-00000001 "カートを開く"\n')
        self.twice(s)
        self.assertIn(b + " " + DROPPED, self.read(s))

    def test_headings_and_unknown_text_are_preserved(self):
        self.chat(SID_A, self.typed("do it"))
        sub = f'### Requests not done yet\n- "do it" | {self.day} | u-00000001 | open\n'
        s = self.snap(rules="none\n### Never email the client", requests="none\n###### Details\nKEEP",
                      extra=f"{PROMISES}\n{sub}{SETTLED}\n- test -> passed | {self.day} 10:00 | s-12345678\n"
                            f"- extra -> passed | {self.day} 11:00 | s-23456789 | keep this field\n"
                            "KEEP THIS\n### Notes\nmore notes\n")
        text = self.twice(s)
        self.assertIn(sub, text)
        self.assertIn("\nKEEP THIS\n", text)
        self.assertIn("s-23456789 | keep this field\n", text)
        self.assertIn("### Notes\nmore notes", text)
        self.assertIn("### Never email the client", text)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("Name each open promise", ctx)
        self.assertNotIn("The user asked for things", ctx)

    def test_table_rows_are_independent_and_survive_note_rewrites(self):
        self.chat(SID_A, self.typed("do it"))
        old = self.snap("a", requests=f'- "do it" | {self.day} | u-00000001 | open')
        table = "| first | second |\n| --- | --- |\n| keep | this |\n"
        s = self.snap(previous=old, extra="| u-00000001 | other work |\n| none | do it |\n"
                                         f"{SETTLED}\n- test -> passed | {self.day} 10:00 | s-12345678\n{table}")
        text = self.twice(s)
        self.assertIn(DROPPED, text)
        self.assertIn(table, text)
        s = self.snap(previous=old, extra="id | work\n--- | ---\nu-00000001 | other work\nnone | do it\n")
        self.assertIn(DROPPED, self.twice(s))
        s = self.snap(previous=old, extra="| u-00000001 | do it |\n")
        self.assertNotIn(DROPPED, self.twice(s))

    def test_restore_before_unclosed_fence(self):
        self.chat(SID_A, self.typed("do it"))
        old = self.snap("a", requests=f'- "do it" | {self.day} | u-00000001 | open')
        s = self.snap(previous=old, extra=f"{PROMISES}\n- rerun tests | {self.day} 12:00 | waiting\n~~~\nexample\n")
        self.assertTrue(self.twice(s).endswith("~~~\nexample\n"))
        self.assertIn("rerun tests", self.twice(self.snap("c", previous=s)))
        s = self.snapshot()
        with open(s, "w", encoding="utf8") as f:
            f.write(f"---\nprevious_snapshot: {old}\n---\n## Requests not done yet\nnone\n```\nexample\n")
        self.assertIn(DROPPED + "\n", self.twice(s).split("```")[0])

    def test_timestamp_in_promise_is_part_of_its_identity(self):
        rows = "".join(f"- run | 2026-01-01 12:00 | {k} | {self.day} 12:00 | waiting\n" for k in "AB")
        text = self.twice(self.snap(extra=f"{PROMISES}\n{rows}"))
        self.assertEqual(len(set(re.findall(r"p-[0-9a-f]{8}", text))), 2)

    def test_long_spaces_in_promise(self):
        s = self.snap(extra=f"{PROMISES}\n- run{' ' * 40000}tests | {self.day} 12:00 | waiting\n")
        start = time.monotonic()
        self.ok(s)
        self.assertLess(time.monotonic() - start, 2)
        self.assertIn("p-", self.read(s))

    def test_missing_task_rule_is_named_once_unless_closed(self):
        self.chat(SID_A, self.typed("never send invoices"))
        old = self.snap("a", rules=f'- Hold invoices | "never send invoices" | {self.day} | scope: billing | u-00000001')
        for entry, count in (("", 1), ('- "never send invoices" u-00000001 cancelled\n', 0)):
            s = self.snap(previous=old, extra=entry)
            out = self.ok(s).stdout
            self.assertEqual(len(re.findall(r"^check: .*never send invoices", out, re.M)), count)
            self.assertEqual(self.section(s, "Standing rules"), "none")

    def test_check_exception_still_carries_previous_lists(self):
        broken = self.asked("Which change?", "Use blue")
        broken[0]["message"]["content"][0]["id"] = []
        self.chat(SID_A, broken)
        old = self.snap("a", requests=f'- "do it" | {self.day} | u-00000001 | open',
                        rules=f'- No push | "never push" | {self.day} | scope: always | u-00000002',
                        extra=f"{PROMISES}\n- rerun tests | {self.day} 12:00 | waiting\n"
                              f"{SETTLED}\n- test -> passed | {self.day} 12:00\n")
        s = self.snap(previous=old)
        out = self.ok(s).stdout
        self.assertIn("quotes_checked: no", self.read(s))
        self.assertIn("do it", self.section(s, "Requests not done yet"))
        self.assertIn("never push", self.read(s))
        self.assertIn("rerun tests", self.read(s))
        self.assertIn("test -> passed", self.read(s))
        self.assertRegex(out, "check: .*earlier summary")
        self.twice(s)

    def test_long_snapshot_name_can_be_rewritten(self):
        s = os.path.join(self.snaps, "x" * 248 + ".md")
        os.rename(self.snap(), s)
        self.assertIn("quotes_checked: no", self.twice(s))

    def test_only_a_done_entry_with_id_and_own_words_can_close(self):
        q = 'export "A | B" tomorrow'
        self.chat(SID_A, self.typed(q), self.typed(q))
        req = f'- "{q}" | {self.day} | u-00000001 | open'
        old = self.snap("a", requests=req)
        done = f'- done u-00000001 {q}\n'
        s = self.snap(previous=old, requests=req.replace("00000001", "00000002"),
                      extra=f'- see u-00000001\n- {q}\n- done u-00000002 {q}\n## Next steps\n{done}'
                            f'## Not confirmed by the user\n{done}## Findings\n~~~md\n## What was done\n{done}~~~\n')
        self.twice(s)
        self.assertIn(req + " " + DROPPED, self.section(s, "Requests not done yet"))
        for title in ("What was done", "O que foi feito", "完了した作業 <!-- save-clear:done -->",
                      "What was done today", "O que foi feito nesta sessao"):
            s = self.snap(previous=old, extra=f"## {title}\n{done}")
            self.ok(s)
            self.assertEqual(self.section(s, "Requests not done yet"), "none")

    def test_shortened_quote_must_distinguish_siblings(self):
        a, b = "please run all the tests in Café today", "please run all the tests in staging today"
        self.chat(SID_A, self.typed(a + ". " + b))
        old = self.snap("a", requests="\n".join(f'- "{q}" | {self.day} | u-00000001 | open' for q in (a, b)))
        s = self.snap(previous=old, extra="- u-00000001: please run all the tests\n- done u-00000001: in staging today\n")
        self.assertEqual(self.twice(s).count(DROPPED), 2)
        s = self.snap(previous=old, extra="- u-00000001: tests in cafe today\n")
        self.twice(s)
        self.assertNotIn(a, self.section(s, "Requests not done yet"))
        self.assertIn(b, self.section(s, "Requests not done yet"))

    def test_colliding_message_ids_do_not_hide_or_close_each_other(self):
        a, b = "run the tests on Linux", "run the tests on Windows"
        self.chat(SID_B, self.typed(a, uuid="deadbeef-1"))
        self.chat(SID_A, self.typed(b, uuid="deadbeef-2"))
        old = self.snap("a", requests=f'- "{a}" | {self.day} | u-deadbeef | open', sid=SID_B)
        s = self.snap(previous=old, extra=f"- done: u-deadbeef {b}\n")
        self.twice(s)
        self.assertIn(a, self.section(s, "Requests not done yet"))
        s = self.snap(previous=old, extra=f"- done: u-deadbeef {a}\n")
        self.ok(s)
        self.assertEqual(self.section(s, "Requests not done yet"), "none")

    def test_crlf_fenced_examples_and_empty_sections(self):
        self.chat(SID_A, self.typed("export all tables"))
        req = f'- "export all tables" | {self.day} | u-00000001 | open'
        old = self.snap("a", requests=req)
        example = f"## Requests not done yet\n- bogus\n{PROMISES}\n- bogus\n## What was done\n- done u-00000001 export all tables"
        s = self.snap(previous=old, extra=f"{PROMISES}\nnone\n{SETTLED}\nnone\n")
        with open(s, encoding="utf8") as f:
            body = f.read().replace("## Last topic", "## Last topic\nFENCE")
        with open(s, "w", encoding="utf8", newline="\r\n") as f:
            f.write(body.replace("FENCE", "```md\n" + example + "\n```"))
        text = self.twice(s)
        with open(s, "rb") as f:
            self.assertNotIn(b"\n", f.read().replace(b"\r\n", b""))
        self.assertIn(example, text)
        self.assertIn(req + " " + DROPPED, self.read(s))
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("Name each open promise", ctx)

    def test_promises_and_settled_results_survive_five_omissions(self):
        self.chat(SID_A, self.typed("keep this request open"))
        req = f'- "keep this request open" | {self.day} | u-00000001 | open'
        promise = "I will rerun the test tomorrow"
        results = "".join(f"- test {n} -> passed | 2026-03-04 12:{n:02d}\n" for n in range(26))
        old = self.snap("a", requests=req, head="project: x\n",
                        extra=f"{PROMISES}\n- {promise} | 2026-03-04 11:59 | waiting\n{SETTLED}\n{results}")
        out = self.cmd("dir", "--project", "x").stdout
        self.assertIn(promise, out)
        self.assertIn("test 25 -> passed", out)
        self.assertNotIn("proven: " + promise, out)
        initial = self.twice(old)
        self.assertIn("## More results from this save (6)", initial)
        self.assertEqual(initial.count(" -> passed"), 26)
        for name in "bcdef":
            s = self.snap(name, previous=old)
            text = self.twice(s)
            self.assertEqual(text.count(promise), 1)
            self.assertRegex(text, r"p-[0-9a-f]{8} \| waiting " + re.escape(DROPPED))
            self.assertEqual(text.count(DROPPED), 2)
            body = text.split(SETTLED + "\n")[1].split("\n## ")[0].strip()
            self.assertLessEqual(len(body.splitlines()), 20)
            self.assertLessEqual(len(body), 4000)
            ids = re.findall(r"s-[0-9a-f]{8}", body)
            self.assertEqual(len(set(ids)), len(ids))
            self.assertEqual(re.findall(r"test (\d+) ->", body), [str(n) for n in range(25, 6, -1)])
            self.assertEqual(body.count("7 more settled items"), 1)
            old = s
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Name each open promise", ctx)
        self.assertIn("separately from the user's requests", ctx)

    def test_claude_notes_keep_ids_across_updates_and_require_a_real_close(self):
        self.chat(SID_A, self.typed("start the tests"))
        promise = "I will rerun the test tomorrow"
        notes = (f"{PROMISES}\n- {promise} | 2026-03-04 12:00 | | waiting\n- malformed\n"
                 f"{SETTLED}\n- test run -> failed | 2026-03-04 12:00\n")
        a = self.snap("a", extra=notes)
        before = self.twice(a)
        pid, sid = re.findall(r"\b[ps]-[0-9a-f]{8}\b", before)
        b = self.snap(previous=a, extra=notes.replace("waiting", "scheduled").replace("failed", "passed"))
        after = self.twice(b)
        self.assertIn(pid + " | scheduled", after)
        self.assertIn("passed | 2026-03-04 12:00 | " + sid, after)
        self.assertNotIn("failed", after)
        self.assertNotIn(DROPPED, after)
        for entry, closed in (("done " + pid, False), (pid + " " + promise, False),
                              (f"not done: {pid} {promise}", False), (f"done: {pid} {promise}", True),
                              (f"given up: {promise} {pid}", True)):
            s = self.snap("c", previous=b, extra=f"- {entry}\n")
            self.assertEqual(PROMISES not in self.twice(s), closed, entry)

    def test_claude_notes_reuse_explicit_ids_and_ignore_mentions_elsewhere(self):
        a = self.snap("a", extra=f"{PROMISES}\n- check the build | 2026-03-04 10:00 | p-deadbeef | waiting\n"
                                 f"{SETTLED}\n- build -> failed | 2026-03-04 10:00 | s-12345678\n")
        b = self.snap(previous=a, extra=f"{PROMISES}\n- check the build | 2026-03-04 11:00 | started\n"
                                        f"{SETTLED}\n- build -> passed | 2026-03-04 11:00\n")
        text = self.twice(b)
        self.assertEqual(text.count("check the build"), 1)
        self.assertIn("p-deadbeef | started", text)
        self.assertIn("passed | 2026-03-04 11:00 | s-12345678", text)
        c = self.snap("c", previous=b, extra="## Findings\n- done p-deadbeef check the build\n")
        self.assertIn("p-deadbeef | started " + DROPPED, self.twice(c))

    def test_settled_character_limit_and_newest_first(self):
        results = "".join(f"- check {i} -> {'é' * 900} | 2026-03-04 12:0{i}\n" for i in range(6))
        old = self.snap("a", extra=f"{SETTLED}\n{results}")
        s = self.snap(previous=old, extra=f"{SETTLED}\n- new -> passed | 2026-03-05 00:01\n")
        body = self.twice(s).split(SETTLED + "\n")[1].split("\n## ")[0]
        self.assertLessEqual(len(body), 4000)
        self.assertTrue(body.startswith("- new -> passed"))
        self.assertEqual(re.findall("check (\\d)", body), ["5", "4", "3", "2"])
        self.assertIn("2 more settled items", body)

    def test_unchecked_open_request_is_handed_over_then_proven(self):
        req = f'- "run this test" | {self.day} | u-00000001 | waiting'
        rule = f'- No push | "never push code" | {self.day} | scope: always | u-00000002'
        s = self.snap("a", rules=rule, requests=req, head="project: x\nquotes_checked: yes\n")
        first = self.twice(s)
        self.assertIn("quotes_checked: no", first)
        self.assertIn(req + " (not checked: no transcript)", first)
        self.assertIn("(rule) No push", first)
        self.assertIn("Unchecked open requests", self.cmd("dir", "--project", "x").stdout)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("were NOT checked", ctx)
        self.assertIn("open requests need checking", ctx)
        self.assertIn(req, ctx)
        self.chat(SID_A, self.typed("run this test"), self.typed("never push code"))
        after = self.twice(self.snap(previous=s))
        self.assertIn("quotes_checked: yes", after)
        self.assertIn("run this test", after)
        self.assertNotIn("not checked:", after)

    def limited_check(self, s, limit):
        code = ("import sys; sys.path.insert(0, sys.argv[1] + '/lib'); import evidence\n"
                f"evidence.{limit}; print(evidence.check(sys.argv[2]))")
        r = subprocess.run([PY, "-c", code, ROOT, s], capture_output=True, text=True, cwd=self.proj,
                           env=dict(self.env, CLAUDE_CONFIG_DIR=self.cfg))
        self.assertIn("True", r.stdout, r.stderr)

    def test_incomplete_search_keeps_a_request_but_does_not_vouch_for_it(self):
        self.chat(SID_A, self.typed("go on"))
        self.chat(SID_B, self.typed("run this test"))
        req = f'- "run this test" | {self.day} | u-00000002 | waiting'
        old = self.snap("a", sid=SID_B, requests=req)
        s = self.snap(previous=old, requests=req)
        self.limited_check(s, "BUDGET_S = -1")
        self.assertIn("quotes_checked: no", self.read(s))
        self.assertIn("not checked: incomplete", self.section(s, "Requests not done yet"))
        self.assertNotIn("not checked:", self.twice(s))

    def test_incomplete_search_moves_an_unproven_rule_and_still_vouches_for_the_lists(self):
        self.chat(SID_A, self.typed("go on"))
        self.chat(SID_B, self.typed("never send invoices"))
        old = self.snap("a", sid=SID_B, rules=f'- Hold | "never send invoices" | {self.day} | scope: always | u-00000002')
        s = self.snap(previous=old)
        for _ in range(2):
            self.limited_check(s, "CHAIN_MAX = 1")
            self.assertIn("quotes_checked: yes", self.read(s))
            self.assertEqual(self.section(s, "Standing rules"), "none")
            self.assertEqual(self.read(s).count("(rule) Hold"), 1)

    def test_hundred_open_requests(self):
        words = [f"export column number {i}" for i in range(100)]
        self.chat(SID_A, self.typed(". ".join(words)))
        rows = [f'- "{q}" | {self.day} | u-00000001 | open' for q in words]
        old = self.snap("a", requests="\n".join(rows))
        s = self.snap(previous=old, requests="\n".join(rows[::2]))
        start = time.monotonic()
        self.ok(s)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(self.read(s).count(DROPPED), 50)

    def test_a_compaction_file_is_never_a_source(self):
        name = "COMPACT-SUMMARY-20260304-120000-aaaaaaaa.md"
        self.chat(SID_A, self.typed("hello there"))
        s = self.snap(previous=os.path.join(self.snaps, name), extra=f"- rules taken from `{name}`\n")
        self.refused(s, f"the snapshot names {name}")
        self.refused(s)
        self.ok(s)
        self.assertNotIn(name, self.read(s))
        self.assertIn("previous_snapshot: null", self.read(s))

    def test_a_snapshot_without_the_check_is_not_trusted(self):
        s = self.snap(rules="- Never email the client", head="project: x\n")
        os.makedirs(self.state, exist_ok=True)
        with open(self.flag_path("pending_resume.json"), "w") as f:
            json.dump({"snapshot": s, "session_id": SID_A, "cwd": self.proj, "pid": 4242, "ts": int(time.time() * 1000)}, f)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("were NOT checked", ctx)

    def test_missing_sections_still_arm_with_a_note(self):
        self.chat(SID_A, self.typed("hello there"))
        out = self.ok(self.snapshot()).stdout
        self.assertIn('no "## Standing rules of this session" section', out)
        self.assertIn('no "## Requests not done yet" section', out)


RACE = r"""
import os, sys, time
sys.path.insert(0, os.path.join(sys.argv[1], "lib"))
import resume
real = resume.read_entries
def slow():
    v = real()
    time.sleep(float(os.environ["RACE_SLEEP"]))
    return v
if os.environ.get("RACE_SLOW") == "1":
    resume.read_entries = slow
if sys.argv[2] == "arm":
    ok, msg = resume.arm(sys.argv[3])
    print(msg)
else:
    e, why = resume.take({"session_id": "x", "source": "clear", "cwd": os.environ["CLAUDE_PROJECT_DIR"]},
                         os.environ, resume.now_ms())
    print("took", e and e["snapshot"])
"""


class Concurrency(Base):
    def race(self, what, snap="", slow=False, **env):
        e = dict(self.env, RACE_SLEEP="0.8", RACE_SLOW="1" if slow else "0", CLAUDE_PROJECT_DIR=self.proj)
        e.update({k: str(v) for k, v in env.items()})
        return subprocess.Popen([PY, "-c", RACE, ROOT, what, snap], env=e, cwd=self.proj,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def entries(self):
        if not os.path.exists(self.flag_path("pending_resume.json")):
            return []
        with open(self.flag_path("pending_resume.json")) as f:
            v = json.load(f)
        return v if isinstance(v, list) else [v]

    def test_concurrent_arms_keep_every_entry(self):
        procs = []
        for i in range(5):
            snap = os.path.join(self.snaps, f"S-{i}.md")
            os.makedirs(self.snaps, exist_ok=True)
            with open(snap, "w") as f:
                f.write(f"# session {i}\n")
            procs.append(self.race("arm", snap, slow=True, CLAUDE_CODE_SESSION_ID=f"sess-{i}", CLAUDE_PID=7000 + i))
        for p in procs:
            p.communicate(timeout=60)
        self.assertEqual(len(self.entries()), 5, "every session's resume survives concurrent arms")

    def test_take_does_not_drop_an_entry_armed_meanwhile(self):
        self.arm(self.snapshot())                                   # A, pid 4242
        other = os.path.join(self.snaps, "S-B.md")
        with open(other, "w") as f:
            f.write("# B\n")
        taker = self.race("take", slow=True, CLAUDE_PID=4242)      # A's /clear: reads, then is slow
        time.sleep(0.3)
        armer = self.race("arm", other, CLAUDE_CODE_SESSION_ID=SID_B, CLAUDE_PID=5555)
        out, _ = taker.communicate(timeout=60)
        armer.communicate(timeout=60)
        self.assertIn("SESSION-SUMMARY", out, "A got its summary")
        self.assertEqual([e["snapshot"] for e in self.entries()], [other], "B's entry was not lost")


class Stop(Base):
    def write_flag(self, ts=None, **extra):
        os.makedirs(self.state, exist_ok=True)
        f = {"session_id": SID_A, "mode": "tmux", "target": "%99", "key": SID_A, "ts": ts or int(time.time() * 1000)}
        f.update(extra)
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as fh:
            json.dump(f, fh)

    def transcript(self, *entries):
        p = os.path.join(self.proj, "t.jsonl")
        with open(p, "w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return p

    def test_no_flag_is_silent(self):
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A})
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_old_flag_is_dropped(self):
        self.write_flag(ts=int(time.time() * 1000) - 20 * 60 * 1000)
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A}, CLAUDE_CODE_ENTRYPOINT="cli")
        self.assertEqual(r.stdout, "")
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))

    def test_message_after_save_blocks_then_rearm(self):
        self.write_flag(mode="manual-test")  # a mode that skips the terminal check
        tp = self.transcript(
            {"type": "user", "timestamp": iso(-3600), "message": {"role": "user", "content": "old message"}},
            {"type": "user", "timestamp": iso(1), "message": {"role": "user", "content": "one more thing: rename it"}},
            {"type": "user", "timestamp": iso(1), "message": {"role": "user", "content": "<command-name>/x</command-name>"}},
        )
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp})
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("one more thing: rename it", out["reason"])
        self.assertNotIn("old message", out["reason"])
        self.assertIn("## After the save", out["reason"])
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "flag kept until the re-arm")
        self.assertIn(f"rearm {SID_A}", out["reason"], "the re-arm command names this session")
        r = self.run_py("bin/save-clear", ["rearm", SID_A])
        self.assertIn("round 1", r.stdout)
        with open(self.flag_path(f"clear/{SID_A}.json")) as f:
            self.assertEqual(json.load(f)["deltas"], 1)


    def test_queued_message_blocks_the_clear(self):
        self.write_flag(mode="manual-test")
        tp = self.transcript({"type": "queue-operation", "operation": "enqueue", "timestamp": iso(1),
                              "content": "Wait: do not clear"})
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp})
        self.assertIn('"decision": "block"', r.stdout, r.stdout)
        self.assertIn("Wait: do not clear", r.stdout)

    def test_save_clear_request_is_not_a_message_after_the_save(self):
        # `arm-clear --now` right after the user's "Save-clear": the request falls inside MARGIN_MS and,
        # counted as new, blocked the stop and then called the clear off (seen live 14/12).
        self.write_flag(mode="manual-test", rearms=1)
        tp = self.transcript(
            {"type": "user", "timestamp": iso(-5), "message": {"role": "user", "content": "Save-clear"}},
            {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(-5), "content": "salvalimpa"})
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp})
        self.assertNotIn('"decision": "block"', r.stdout, r.stdout)
        self.assertNotIn("called off", r.stdout)

    def test_cancelled_queued_message_and_notifications_do_not_block(self):
        self.write_flag(mode="manual-test")
        tp = self.transcript(
            {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(1), "content": "<task-notification>x"},
            {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(1), "content": "never mind"},
            {"type": "queue-operation", "operation": "remove", "timestamp": iso(2), "content": "never mind",
             "reason": "cancelled"})
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp})
        self.assertNotIn('"decision": "block"', r.stdout, r.stdout)


@unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
class ClearFlags(Base):
    """Each session has its own automatic-clear request."""
    def arm_bg(self, sid, job):
        return self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=sid,
                           CLAUDE_JOB_DIR=os.path.join(self.t, "jobs", job), CLAUDE_CODE_ENTRYPOINT="cli")

    def flags(self):
        c = json.loads(self.run_py("bin/save-clear", ["status"]).stdout)["clear"]
        return c if isinstance(c, list) else [c] if c else []

    def stop_with_message(self, sid, job):
        tp = os.path.join(self.proj, f"t-{sid[:4]}.jsonl")
        with open(tp, "w") as f:
            f.write(json.dumps({"type": "user", "timestamp": iso(1),
                                "message": {"role": "user", "content": "one more thing"}}) + "\n")
        return self.run_py("hooks/stop.py", stdin={"session_id": sid, "transcript_path": tp},
                           CLAUDE_JOB_DIR=os.path.join(self.t, "jobs", job))

    def test_second_session_does_not_replace_the_first_request(self):
        self.assertIn("mode=bg", self.arm_bg(SID_A, "jobA").stdout)
        self.assertIn("mode=bg", self.arm_bg(SID_B, "jobB").stdout)
        self.assertEqual(sorted(f["session_id"] for f in self.flags()), [SID_A, SID_B])
        r = self.stop_with_message(SID_A, "jobA")
        self.assertIn('"decision": "block"', r.stdout, "A's Stop hook still finds A's request")

    def test_rearm_only_touches_the_callers_request(self):
        self.arm_bg(SID_A, "jobA")
        r = self.run_py("bin/save-clear", ["rearm"], CLAUDE_CODE_SESSION_ID=SID_B)
        self.assertEqual(r.returncode, 1, "B has no request of its own to re-arm")
        [a] = self.flags()
        self.assertEqual((a["session_id"], a.get("deltas", 0)), (SID_A, 0), "A's request untouched")
        r = self.run_py("bin/save-clear", ["rearm", SID_A])
        self.assertIn("round 1", r.stdout)


class ArmClear(Base):
    def test_iterm_without_tmux_falls_back_to_manual(self):
        # The helper cannot see whether an iTerm2 prompt is empty or idle, so it must not type there.
        code = (
            "import importlib.machinery, importlib.util, sys, os\n"
            "ld = importlib.machinery.SourceFileLoader('sc', os.path.join(sys.argv[1], 'bin', 'save-clear'))\n"
            "m = importlib.util.module_from_spec(importlib.util.spec_from_loader('sc', ld))\n"
            "ld.exec_module(m)\n"
            "m.tty_of = lambda pid: 'ttys001'\n"
            "m.is_iterm = lambda: True\n"
            "m.check = lambda *a: (0, 'ok: target runs this session')\n"
            "sys.exit(m.cmd_arm_clear([]))\n")
        e = dict(self.env, CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli", TERM_PROGRAM="iTerm.app")
        r = subprocess.run([PY, "-c", code, ROOT], capture_output=True, text=True, encoding="utf-8", env=e, cwd=self.proj, timeout=60)
        self.assertIn("mode=manual", r.stdout, r.stdout + r.stderr)
        self.assertIn("type /clear", r.stdout)
        self.assertEqual(json.loads(self.run_py("bin/save-clear", ["status"]).stdout)["clear"] or [], [])


    def test_plain_terminal_falls_back_to_manual(self):
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli",
                        TERM_PROGRAM="Apple_Terminal", CLAUDE_PID=os.getpid())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("mode=manual", r.stdout)
        self.assertIn("type /clear", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))

    def test_desktop_app_never_types_into_inherited_pane(self):
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A,
                        CLAUDE_CODE_ENTRYPOINT="claude-desktop", TMUX_PANE="%0")
        self.assertIn("mode=app", r.stdout)
        self.assertIn("clear_session", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))

    def test_tmux_pane_that_cannot_be_checked_is_not_armed(self):
        # SAVE_CLEAR_CLAUDE points nowhere: the target cannot be confirmed, so no flag.
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli",
                        TMUX_PANE="%987654")
        self.assertIn("mode=manual", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))


@unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
class BgHelper(Base):
    """`claude --bg` mode of the helper, against a fake tmux and a fake job state file."""
    JOB = "job12345"

    def run_bg(self, state="idle", messages=(), draft="", clears=False, raw=(), config_dir=None, **env):
        home = os.path.join(self.t, "home")
        jd = os.path.join(config_dir or os.path.join(home, ".claude"), "jobs", self.JOB)
        if config_dir:
            env["CLAUDE_CONFIG_DIR"] = config_dir
        os.makedirs(jd, exist_ok=True)
        st = os.path.join(jd, "state.json")
        with open(st, "w") as f:
            json.dump({"state": state, "resumeSessionId": SID_A}, f)
        if draft:
            with open(os.path.join(self.t, "draft.txt"), "w") as f:
                f.write(draft)
        tp = os.path.join(self.proj, "t.jsonl")
        with open(tp, "w") as f:
            for m in messages:
                f.write(json.dumps({"type": "user", "timestamp": iso(1), "message": {"role": "user", "content": m}}) + "\n")
            for e in raw:
                f.write(json.dumps(e) + "\n")
        self.tp = tp
        flag = {"session_id": SID_A, "mode": "bg", "target": self.JOB, "key": "job-" + self.JOB,
                "ts": int(time.time() * 1000)}
        r = self.run_py("bin/save-clear-send", ["bg", self.JOB, SID_A, json.dumps(flag), tp], HOME=home,
                        FAKE_JOB_STATE=st, FAKE_TMUX_CLEARS="1" if clears else "0", SAVE_CLEAR_BG_WAIT="2",
                        **{k: v.replace("{tp}", tp) for k, v in env.items()})
        calls = os.path.join(self.t, "tmux-calls.jsonl")
        keys = []
        if os.path.exists(calls):
            with open(calls) as f:
                keys = [a for a in (json.loads(l) for l in f) if a and a[0] == "send-keys"]
        return r, " ".join(" ".join(k) for k in keys)

    def test_job_that_never_goes_idle_is_not_typed_into(self):
        r, keys = self.run_bg(state="working")
        self.assertNotIn("/clear", keys)

    def test_busy_job_marks_the_rearmed_flag(self):
        # The flag the helper writes back says the session stayed busy, for kill_background_tasks.
        self.run_bg(state="working")
        with open(self.flag_path(f"clear/job-{self.JOB}.json")) as f:
            self.assertTrue(json.load(f).get("busy_rearm"))

    def test_message_rearm_is_not_marked_busy(self):
        self.run_bg(messages=["wait, one more thing"])
        with open(self.flag_path(f"clear/job-{self.JOB}.json")) as f:
            self.assertNotIn("busy_rearm", json.load(f))

    def test_message_after_the_save_stops_the_clear(self):
        r, keys = self.run_bg(messages=["wait, one more thing"])
        self.assertNotIn("/clear", keys)

    def test_draft_in_the_prompt_is_not_submitted(self):
        r, keys = self.run_bg(draft="half typed")
        self.assertNotIn("/clear", keys)

    def test_terminal_reply_in_the_background_prompt_is_erased_not_a_draft(self):
        # tmux passes the terminal's DA1/DA2 answer to the prompt: the same strict rule as the terminal mode
        junk = "?64;1;2;4;6;17;18;21;22;52c>64;2500;0c"
        r, keys = self.run_bg(draft=junk, clears=True)
        self.assertIn(" ".join(["BSpace"] * len(junk)), keys, "exactly the terminal reply was erased")
        self.assertIn("/clear", keys, "then the clear went on")
        self.assertIn("save-clear: resuming", keys)
        self.assertNotIn(junk, keys, "the reply was never typed back")

    def test_resume_request_only_after_a_confirmed_clear(self):
        r, keys = self.run_bg(clears=False)
        self.assertIn("/clear", keys)
        self.assertNotIn("save-clear: resuming", keys, "clear not confirmed: no resume request typed")
        os.unlink(os.path.join(self.t, "tmux-calls.jsonl"))
        r, keys = self.run_bg(clears=True)
        self.assertIn("save-clear: resuming", keys)


    def test_job_state_follows_claude_config_dir(self):
        r, keys = self.run_bg(clears=True, config_dir=os.path.join(self.t, "alt-config"))
        self.assertIn("save-clear: resuming", keys, "the clear is confirmed from $CLAUDE_CONFIG_DIR/jobs")

    def test_queued_message_stops_the_clear(self):
        r, keys = self.run_bg(raw=[{"type": "queue-operation", "operation": "enqueue", "timestamp": iso(1),
                                    "content": "Wait: do not clear"}])
        self.assertNotIn("/clear", keys)

    def test_message_during_the_pre_enter_delay_withholds_enter(self):
        r, keys = self.run_bg(clears=True, FAKE_TMUX_QUEUE_ON_CLEAR="{tp}")
        self.assertIn("/clear", keys, "typed /clear, then the message arrived")
        self.assertNotIn("/clear Enter", keys.replace("-l /clear send-keys", "/clear"))
        with open(os.path.join(self.t, "tmux-calls.jsonl")) as f:
            calls = [json.loads(l) for l in f]
        sends = [c for c in calls if c[0] == "send-keys"]
        i = next(n for n, c in enumerate(sends) if c[-1] == "/clear")
        self.assertNotIn("Enter", [c[-1] for c in sends[i:]], "Enter not pressed after /clear")
        self.assertTrue(os.path.exists(self.flag_path("clear/job-" + self.JOB + ".json")), "request re-armed")

    def test_attach_command_survives_spaces_and_shell_characters(self):
        tools = os.path.join(self.t, "my tools;touch PWNED")
        os.makedirs(tools)
        fake = os.path.join(tools, "claude")
        out = os.path.join(self.t, "attach-args")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\necho "$@" > "{out}"\n')
        os.chmod(fake, 0o755)
        self.run_bg(SAVE_CLEAR_CLAUDE=fake)
        with open(os.path.join(self.t, "tmux-calls.jsonl")) as f:
            [new] = [json.loads(l) for l in f if json.loads(l)[0] == "new-session"]
        subprocess.run(["sh", "-c", new[-1]], cwd=self.t, timeout=10)  # what tmux does with the command string
        self.assertFalse(os.path.exists(os.path.join(self.t, "PWNED")), "no shell syntax ran from the path")
        with open(out) as f:
            self.assertEqual(f.read().strip(), "attach " + self.JOB)

    def test_custom_resume_message_and_pre_clear_in_bg_mode(self):
        log = os.path.join(self.t, "hook-log.jsonl")
        script = os.path.join(self.t, "hook.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(HOOK_SCRIPT)
        with open(self.env["SAVE_CLEAR_CONFIG"], "w", encoding="utf-8") as f:
            json.dump({"resume_message": PT_RESUME, "pre_clear_command": f'"{PY}" "{script}"'}, f,
                      ensure_ascii=False)
        r, keys = self.run_bg(clears=True, HOOK_LOG=log)
        self.assertIn(PT_RESUME, keys)
        self.assertNotIn("save-clear: resuming", keys)
        with open(log, encoding="utf-8") as f:
            [call] = [json.loads(l) for l in f]
        self.assertEqual((call["SAVE_CLEAR_EVENT"], call["SAVE_CLEAR_MODE"], call["SAVE_CLEAR_TARGET"]),
                         ("pre_clear", "bg", self.JOB))


class Compact(Base):
    def test_pre_and_post(self):
        tp = os.path.join(self.proj, "t.jsonl")
        with open(tp, "w") as f:
            f.write('{"type":"user"}\n')
        r = self.run_py("hooks/compact.py", ["pre"], stdin={"session_id": SID_A, "transcript_path": tp, "trigger": "auto"})
        self.assertIn("emergency snapshot saved", r.stdout)
        r = self.run_py("hooks/compact.py", ["post"], stdin={"session_id": SID_A, "compact_summary": "the summary"})
        self.assertIn("compaction summary kept", r.stdout)
        names = sorted(os.listdir(self.snaps))
        self.assertEqual([n.split("-")[0] for n in names], ["COMPACT", "EMERGENCY", "EMERGENCY"])
        self.assertTrue(any(n.endswith(".jsonl.gz") for n in names))

    def test_backup_is_private_complete_and_old_ones_pruned(self):
        os.makedirs(self.snaps)
        for i in range(12):  # older backups, oldest first
            base = os.path.join(self.snaps, f"EMERGENCY-COMPACT-20200101-0000{i:02d}-old")
            for ext in (".jsonl.gz", ".md"):
                with open(base + ext, "w") as f:
                    f.write("x")
        tp = os.path.join(self.proj, "t.jsonl")
        with open(tp, "w") as f:
            f.write('{"type":"user"}\n')
        r = self.run_py("hooks/compact.py", ["pre"], stdin={"session_id": SID_A, "transcript_path": tp})
        self.assertIn("emergency snapshot saved", r.stdout)
        names = sorted(os.listdir(self.snaps))
        gz = [n for n in names if n.endswith(".jsonl.gz")]
        self.assertEqual(len(gz), 10, names)
        self.assertEqual(len([n for n in names if n.endswith(".md")]), 10, names)
        self.assertNotIn("EMERGENCY-COMPACT-20200101-000000-old.jsonl.gz", names, "oldest pruned")
        self.assertFalse([n for n in names if "tmp" in n], "no temporary file left")
        new = [n for n in gz if SID_A[:8] in n]
        self.assertEqual(len(new), 1)
        if sys.platform != "win32":
            self.assertEqual(os.stat(os.path.join(self.snaps, new[0])).st_mode & 0o777, 0o600)

    def test_never_blocks_on_bad_input(self):
        r = subprocess.run([PY, os.path.join(ROOT, "hooks/compact.py"), "pre"], input="not json",
                           capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stdout), (0, ""))


class ClearGuard(Base):
    def test_holds_once_then_allows(self):
        tp = os.path.join(self.proj, "t.jsonl")
        skill = "Base directory for this skill: /x/plugins/save-clear/skills/save-clear\n..."
        with open(tp, "w") as f:
            for e in ({"type": "user", "timestamp": iso(-60), "message": {"role": "user", "content": skill}},
                      {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content": "wait, also check X"}}):
                f.write(json.dumps(e) + "\n")
        hook = {"tool_input": {"session_id": "self"}, "transcript_path": tp}
        out = json.loads(self.run_py("hooks/clear_guard.py", stdin=hook).stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("wait, also check X", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.run_py("hooks/clear_guard.py", stdin=hook).stdout, "", "second call goes through")

    def guard(self, *entries, lines=()):
        self.n = getattr(self, "n", 0) + 1  # a transcript of its own per call: the guard holds once per file
        tp = os.path.join(self.proj, f"t{self.n}.jsonl")
        with open(tp, "w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
            for l in lines:
                f.write(l + "\n")
        out = self.run_py("hooks/clear_guard.py", stdin={"tool_input": {"session_id": "self"}, "transcript_path": tp}).stdout
        return json.loads(out)["hookSpecificOutput"] if out.strip() else None

    SKILL = {"type": "user", "timestamp": iso(-60),
             "message": {"role": "user", "content": "Base directory for this skill: /x/plugins/save-clear/skills/save-clear"}}

    def test_image_or_text_starting_with_lt_counts(self):
        img = {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}]}}
        self.assertEqual((self.guard(self.SKILL, img) or {}).get("permissionDecision"), "deny", "image only")
        lt = {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content": "<3 thanks, also fix Y"}}
        out = self.guard(self.SKILL, lt) or {}
        self.assertEqual(out.get("permissionDecision"), "deny")
        self.assertIn("<3 thanks", out["permissionDecisionReason"])
        sysmsg = {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content":
                  "<command-name>/model</command-name>"}}
        self.assertIsNone(self.guard(self.SKILL, sysmsg), "a command record is not a message")

    def test_without_the_skill_marker_the_first_recent_message_counts(self):
        old = {"type": "user", "timestamp": iso(-3600), "message": {"role": "user", "content": "long ago"}}
        new = {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content": "please also do Y"}}
        out = self.guard(old, new) or {}
        self.assertEqual(out.get("permissionDecision"), "deny")
        self.assertIn("please also do Y", out["permissionDecisionReason"])
        self.assertNotIn("long ago", out["permissionDecisionReason"])

    def test_a_broken_line_does_not_let_the_clear_through(self):
        msg = {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content": "wait, one more"}}
        tp = os.path.join(self.proj, "t.jsonl")
        with open(tp, "w") as f:
            f.write(json.dumps(self.SKILL) + "\n" + '{"type": "user", "trunc' + "\n" + json.dumps(msg) + "\n")
        out = self.run_py("hooks/clear_guard.py", stdin={"tool_input": {"session_id": "self"}, "transcript_path": tp}).stdout
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_other_targets_ignored(self):
        r = self.run_py("hooks/clear_guard.py", stdin={"tool_input": {"session_id": "local_x"}})
        self.assertEqual(r.stdout, "")


class ResumeTurnGuard(Base):
    """The first turn after a resume may not ask a question (the dialog hides the summary on a phone)."""

    def resume(self):
        self.arm(self.snapshot())
        self.assertIn("we were testing", self.start(CLAUDE_PID=4242).stdout)

    def marker(self, sid=SID_NEW):
        return os.path.join(self.state, "resume-turn", sid + ".json")

    def ask(self, tool="AskUserQuestion", sid=SID_NEW, **tool_input):
        out = self.run_py("hooks/resume_turn_guard.py", ["ask"], stdin={
            "session_id": sid, "tool_name": tool, "tool_input": tool_input}).stdout
        return json.loads(out)["hookSpecificOutput"] if out.strip() else None

    def prompt(self, text, sid=SID_NEW):
        return self.run_py("hooks/resume_turn_guard.py", ["prompt"], stdin={"session_id": sid, "prompt": text})

    def test_question_denied_in_the_resume_turn(self):
        self.resume()
        out = self.ask(questions=[{"question": "which?"}])
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("plain text", out["permissionDecisionReason"])
        self.assertEqual(self.ask(tool="mcp__ccd_turn__wrap_up", ask="which one?")["permissionDecision"], "deny")
        self.assertIsNone(self.ask(tool="mcp__ccd_turn__wrap_up"), "a wrap_up without a question goes through")
        self.assertIsNone(self.ask(sid=SID_B), "another session is not affected")

    def test_block_holds_through_stop_hook_continuations_and_the_resume_message(self):
        self.resume()
        self.assertEqual(self.prompt(RESUME_MSG).returncode, 0)  # the typed resume request is not the user's own
        self.assertTrue(os.path.exists(self.marker()))
        self.assertEqual(self.ask()["permissionDecision"], "deny")
        # a Stop hook pushing the turn on sends no UserPromptSubmit, so a second question is denied too
        self.assertEqual(self.ask()["permissionDecision"], "deny")

    def test_question_allowed_after_the_next_user_prompt(self):
        self.resume()
        self.prompt(RESUME_MSG)
        self.prompt("ok, now do the next thing")
        self.assertFalse(os.path.exists(self.marker()))
        self.assertIsNone(self.ask())

    def test_stale_marker_is_ignored_and_deleted(self):
        self.resume()
        old = int(time.time() * 1000) - 13 * 3600 * 1000
        with open(self.marker(), "w") as f:
            json.dump({"ts": old}, f)
        self.assertIsNone(self.ask())
        self.assertFalse(os.path.exists(self.marker()))

    def test_unreadable_marker_allows(self):
        self.resume()
        with open(self.marker(), "w") as f:
            f.write("not json")
        self.assertIsNone(self.ask())

    def test_no_marker_allows(self):
        self.assertIsNone(self.ask())
        self.assertEqual(self.prompt("hello").returncode, 0)
        self.assertEqual(self.run_py("hooks/resume_turn_guard.py", ["ask"], stdin={}).stdout, "")

    def test_plain_session_start_writes_no_marker(self):
        self.assertEqual(self.start(source="startup").stdout.strip(), "")
        self.assertFalse(os.path.exists(self.marker()))

    def test_hooks_json_registers_the_guard(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            h = json.load(f)["hooks"]
        pre = [g for g in h["PreToolUse"] if "AskUserQuestion" in g.get("matcher", "")]
        self.assertTrue(pre and "mcp__ccd_turn__wrap_up" in pre[0]["matcher"])
        self.assertIn("resume_turn_guard.py", json.dumps(h["UserPromptSubmit"]))

    # ----- the 2nd message: the questions right after the summary -----
    HOST = "local_12345678-1234-1234-1234-123456789abc"

    def flag_decision(self, sid=SID_NEW):
        return self.run_py("bin/save-clear", ["decision-waiting", sid])

    def stop(self, sid=SID_NEW, transcript="", **env):
        return self.run_py("hooks/resume_turn_guard.py", ["stop"],
                           stdin={"session_id": sid, "transcript_path": transcript}, **env)

    def relay_on(self):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "relay.json"), "w") as f:
            json.dump({"local_id": "local_aaaaaaaa-1234-1234-1234-123456789abc"}, f)

    def jobs(self):
        d = os.path.join(self.state, "relay-inbox")
        out = []
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if not n.startswith("."):
                with open(os.path.join(d, n)) as f:
                    out.append(json.load(f))
        return out

    def test_resume_text_names_the_flag_command_with_the_session_id(self):
        self.arm(self.snapshot())
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"save-clear\" decision-waiting {SID_NEW}", ctx)
        self.assertIn("pending questions", ctx)

    def test_decision_waiting_marks_the_marker_only_in_a_resume_turn(self):
        self.assertEqual(self.flag_decision().returncode, 0)  # no marker: harmless, creates nothing
        self.assertFalse(os.path.exists(self.marker()))
        self.resume()
        self.assertEqual(self.flag_decision().returncode, 0)
        with open(self.marker()) as f:
            self.assertIs(json.load(f)["pending"], True)
        self.assertEqual(self.ask()["permissionDecision"], "deny", "still no question in turn 1")

    def test_no_decision_waiting_no_second_message(self):
        self.resume()
        self.relay_on()
        r = self.stop(CLAUDE_CODE_HOST_SESSION_ID=self.HOST)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(self.jobs(), [])
        self.assertTrue(os.path.exists(self.marker()), "the block stays until the user's next prompt")

    def test_app_decision_waiting_sends_one_message_through_the_relay(self):
        self.resume()
        self.relay_on()
        self.flag_decision()
        self.stop(CLAUDE_CODE_HOST_SESSION_ID=self.HOST)
        jobs = self.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["to"], self.HOST)
        self.assertTrue(jobs[0]["message"].startswith("save-clear: pending questions"))
        self.assertIsNone(jobs[0]["after_clear"])
        self.assertFalse(os.path.exists(self.marker()))
        self.assertIsNone(self.ask(), "turn 2 may ask")
        self.stop(CLAUDE_CODE_HOST_SESSION_ID=self.HOST)  # a later Stop: sent once only
        self.assertEqual(len(self.jobs()), 1)

    def test_second_message_not_sent_when_the_user_already_wrote(self):
        self.resume()
        self.relay_on()
        self.flag_decision()
        tp = os.path.join(self.t, "t.jsonl")
        with open(tp, "w") as f:
            f.write(json.dumps({"type": "user", "timestamp": iso(1), "message": {"content": "wait, one more thing"}}) + "\n")
        self.stop(transcript=tp, CLAUDE_CODE_HOST_SESSION_ID=self.HOST)
        self.assertEqual(self.jobs(), [])

    def test_the_resume_and_followup_texts_are_not_the_users_own(self):
        self.resume()
        self.relay_on()
        self.flag_decision()
        tp = os.path.join(self.t, "t.jsonl")
        with open(tp, "w") as f:
            for text in (RESUME_MSG, "save-clear: pending questions. Now ask"):
                f.write(json.dumps({"type": "user", "timestamp": iso(1), "message": {"content": text}}) + "\n")
        self.stop(transcript=tp, CLAUDE_CODE_HOST_SESSION_ID=self.HOST)
        self.assertEqual(len(self.jobs()), 1)

    def test_app_without_a_relay_sends_nothing(self):
        self.resume()
        self.flag_decision()
        self.stop(CLAUDE_CODE_HOST_SESSION_ID=self.HOST)
        self.assertEqual(self.jobs(), [])
        with open(os.path.join(self.state, "save-clear.log")) as f:
            self.assertIn("NOT sent (no relay configured)", f.read())

    def test_terminal_pane_not_proven_sends_nothing(self):
        self.resume()
        self.flag_decision()
        self.stop(TMUX_PANE="%0")  # claude cannot be listed in tests: the pane is not proven to run this session
        with open(os.path.join(self.state, "save-clear.log")) as f:
            self.assertIn("2nd message NOT sent", f.read())

    def test_hooks_json_registers_the_stop_mode(self):
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as f:
            h = json.load(f)["hooks"]
        self.assertTrue(any("resume_turn_guard.py" in a and "stop" in c["args"] for g in h["Stop"] for c in g["hooks"]
                            for a in c["args"]))


class StateDir(Base):
    def test_plugin_data_reaches_bash_through_pointer(self):
        data = os.path.join(os.path.dirname(self.state), "plugin-data")
        self.env.pop("SAVE_CLEAR_STATE_DIR")
        self.start(CLAUDE_PLUGIN_DATA=data, CLAUDE_PLUGIN_ROOT=ROOT)  # hook env has it
        self.arm(self.snapshot())                                # Bash env does not
        self.assertTrue(os.path.exists(os.path.join(data, "pending_resume.json")))

    def test_other_plugins_data_folder_in_bash_env_is_ignored(self):
        # Another plugin's SessionStart hook can export its own CLAUDE_PLUGIN_DATA into the session
        # (CLAUDE_ENV_FILE), so every Bash command carries a folder that is not ours.
        data = os.path.join(os.path.dirname(self.state), "plugin-data")
        other = os.path.join(os.path.dirname(self.state), "codex-openai-codex")
        self.env.pop("SAVE_CLEAR_STATE_DIR")
        self.start(CLAUDE_PLUGIN_DATA=data, CLAUDE_PLUGIN_ROOT=ROOT)
        self.arm(self.snapshot(), CLAUDE_PLUGIN_DATA=other)
        self.assertTrue(os.path.exists(os.path.join(data, "pending_resume.json")))
        self.assertFalse(os.path.exists(os.path.join(other, "pending_resume.json")))

    def test_hook_with_another_plugins_data_does_not_move_the_pointer(self):
        data = os.path.join(os.path.dirname(self.state), "plugin-data")
        other = os.path.join(os.path.dirname(self.state), "codex-openai-codex")
        self.env.pop("SAVE_CLEAR_STATE_DIR")
        self.start(CLAUDE_PLUGIN_DATA=data, CLAUDE_PLUGIN_ROOT=ROOT)
        self.start(CLAUDE_PLUGIN_DATA=other)                     # no CLAUDE_PLUGIN_ROOT of ours
        with open(self.env["SAVE_CLEAR_POINTER"], encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), data)

    def unwritable_home(self):
        """A HOME that is a plain file: nothing can be created under it (works as root and on Windows)."""
        home = os.path.join(self.t, "home-is-a-file")
        with open(home, "w") as f:
            f.write("x")
        for k in ("SAVE_CLEAR_STATE_DIR", "SAVE_CLEAR_SNAPSHOT_DIR", "SAVE_CLEAR_POINTER"):
            self.env.pop(k)
        return dict(HOME=home, USERPROFILE=home)

    def test_unwritable_home_falls_back_to_the_working_directory_and_says_so(self):
        r = self.run_py("bin/save-clear", ["dir"], **self.unwritable_home())
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        want = os.path.join(self.proj, ".save-clear", "snapshots")
        self.assertEqual(os.path.realpath(lines[0]), os.path.realpath(want))
        self.assertTrue(os.path.isdir(want))
        self.assertTrue(any(l.startswith("note:") and "not writable" in l for l in lines), r.stdout)

    def test_unwritable_plugin_data_folder_falls_back_for_the_state(self):
        # The plugin system sets CLAUDE_PLUGIN_DATA; in a sandboxed run it can sit where nothing may be written.
        blocked = os.path.join(self.t, "plugin-data-is-a-file")
        with open(blocked, "w") as f:
            f.write("x")
        env = self.unwritable_home()
        env.update(CLAUDE_PLUGIN_DATA=os.path.join(blocked, "save-clear"), CLAUDE_PLUGIN_ROOT=ROOT)
        r = self.run_py("bin/save-clear", ["dir"], **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(any(l.startswith("note:") and "state goes to" in l for l in r.stdout.splitlines()), r.stdout)
        snap = self.snapshot_in(self.proj)
        r = self.run_py("bin/save-clear", ["arm-resume", snap], CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_PID=4242,
                        CLAUDE_PROJECT_DIR=self.proj, **env)
        self.assertEqual(r.returncode, 0, r.stderr)  # the lock file lives in the fallback folder
        self.assertTrue(os.path.exists(os.path.join(self.proj, ".save-clear", "state", "pending_resume.json")))

    def snapshot_in(self, folder):
        p = os.path.join(folder, "SESSION-SUMMARY-20260101-000000-test.md")
        with open(p, "w") as f:
            f.write(f"---\nsession_id: {SID_A}\n---\n# Session test\n## Last topic\nx\n")
        return p

    def test_explicit_snapshot_dir_is_never_replaced_by_the_fallback(self):
        env = self.unwritable_home()
        env["SAVE_CLEAR_SNAPSHOT_DIR"] = self.snaps
        r = self.run_py("bin/save-clear", ["dir"], **env)
        self.assertEqual(os.path.realpath(r.stdout.splitlines()[0]), os.path.realpath(self.snaps))
        self.assertFalse(any(l.startswith("note:") and "snapshots go to" in l for l in r.stdout.splitlines()))

    def test_writable_home_keeps_the_default_and_prints_no_note(self):
        home = os.path.join(self.t, "home")
        os.makedirs(home)
        for k in ("SAVE_CLEAR_STATE_DIR", "SAVE_CLEAR_SNAPSHOT_DIR", "SAVE_CLEAR_POINTER"):
            self.env.pop(k)
        r = self.run_py("bin/save-clear", ["dir"], HOME=home, USERPROFILE=home)
        self.assertEqual(os.path.realpath(r.stdout.splitlines()[0]),
                         os.path.realpath(os.path.join(home, ".claude", "snapshots")))
        self.assertFalse(any(l.startswith("note:") for l in r.stdout.splitlines()))
        self.assertFalse(os.path.exists(os.path.join(self.proj, ".save-clear")))


APP = "local_11111111-1111-1111-1111-111111111111"
RELAY_ID = "local_22222222-2222-2222-2222-222222222222"


class Relay(Base):
    def relay(self, *args, **env):
        return self.run_py("bin/save-clear-relay", args, **env)

    def inbox(self):
        d = os.path.join(self.state, "relay-inbox")
        return sorted(f for f in os.listdir(d) if f.endswith(".json")) if os.path.isdir(d) else []

    def heartbeat(self, age=0):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "relay-listener.alive"), "w") as f:
            f.write(f"{os.getpid()} {int(time.time() - age)}\n")

    def app_log(self, *lines):
        with open(self.env["SAVE_CLEAR_APP_LOG"], "w") as f:
            f.write("".join(l + "\n" for l in lines))

    def test_no_relay_falls_back(self):
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(r.returncode, 4)
        self.assertIn("next message", r.stderr)
        self.assertEqual(self.inbox(), [])

    def test_app_mode_points_to_relay_and_fallback(self):
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_ENTRYPOINT="claude-desktop",
                        CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertIn("mode=app", r.stdout)
        self.assertIn("save-clear-relay request", r.stdout)

    def test_request_queues_and_reports_listening(self):
        self.assertEqual(self.relay("setup", RELAY_ID).returncode, 0)
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)          # no heartbeat
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(f"send_message to {RELAY_ID}", r.stderr)
        self.assertIn("RELAY listen", r.stderr)
        [name] = self.inbox()
        with open(os.path.join(self.state, "relay-inbox", name)) as f:
            job = json.load(f)
        self.assertEqual((job["to"], job["after_clear"]), (APP, APP))
        self.assertTrue(job["message"].startswith("save-clear: resuming"))
        self.heartbeat()
        self.assertEqual(self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP).returncode, 0)
        self.heartbeat(age=120)                                              # stale heartbeat
        self.assertEqual(self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP).returncode, 2)

    def test_off_file_refuses(self):
        self.relay("setup", RELAY_ID)
        self.relay("off")
        noon = time.mktime((2026, 11, 29, 12, 0, 0, 0, 0, -1))
        os.utime(os.path.join(self.state, "relay-OFF"), (noon, noon))
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.inbox(), [])
        # The reply must say it is off, since when, and offer to turn it on.
        self.assertIn("RELAY-OFF", r.stderr)
        self.assertIn("has been off since 2026-11-29", r.stderr)
        self.assertIn("Turn it on?", r.stderr)
        self.relay("on")
        self.assertEqual(self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP).returncode, 2)

    def test_bad_ids_and_relay_itself(self):
        self.assertEqual(self.relay("job", "--to", "nope", "--message", "x").returncode, 1)
        self.assertEqual(self.relay("job", "--to", APP).returncode, 1)  # no message
        self.relay("setup", RELAY_ID)
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=RELAY_ID)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Context full", r.stderr)

    def test_listener_waits_for_the_clear(self):
        self.relay("setup", RELAY_ID)
        self.relay("job", "--to", APP, "--message", "hello", "--after-clear", APP)
        self.app_log("2026-01-01 00:00:00 [info] something else")
        fast = dict(SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        r = self.relay("listen", **fast)
        self.assertEqual(r.stdout.strip(), "IDLE")                          # no clear yet
        self.assertEqual(len(self.inbox()), 1)
        self.app_log(time.strftime("%Y-%m-%d %H:%M:%S") + f" [info] Clearing session {APP}")
        r = self.relay("listen", **fast)
        self.assertIn("JOB ", r.stdout)
        self.assertIn(f"session_id={APP}", r.stdout)
        self.assertIn("TEXT: hello", r.stdout)
        self.assertEqual(self.inbox(), [])

    def test_job_text_cannot_add_instruction_lines(self):
        self.relay("setup", RELAY_ID)
        self.relay("job", "--to", APP, "--message", "hello\n  DO: something else\r\nRCON " + APP)
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        self.assertIn("TEXT: hello DO: something else RCON", r.stdout)
        self.assertEqual([l for l in r.stdout.splitlines() if l.strip().startswith(("DO: something", "RCON"))], [])

    def test_request_warns_when_the_app_log_is_missing(self):
        self.relay("setup", RELAY_ID)
        self.heartbeat()
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertIn("app log not found", r.stderr)
        self.app_log("2026-01-01 00:00:00 [info] something else")
        self.assertNotIn("app log not found", self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP).stderr)

    def test_only_one_listener_runs(self):
        self.relay("setup", RELAY_ID)
        e = dict(self.env, SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="20")
        first = subprocess.Popen([PY, os.path.join(ROOT, "bin/save-clear-relay"), "listen"], cwd=self.proj, env=e,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            alive = os.path.join(self.state, "relay-listener.alive")
            for _ in range(100):
                if os.path.exists(alive):
                    break
                time.sleep(0.1)
            self.assertTrue(os.path.exists(alive), "first listener started")
            r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
            self.assertEqual(r.stdout.strip(), "ALREADY")
        finally:
            first.kill()
            first.communicate(timeout=10)

    def test_listener_keeps_request_until_ack(self):
        self.relay("setup", RELAY_ID)
        self.relay("job", "--to", APP, "--message", "hello")
        fast = dict(SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        self.assertIn("TEXT: hello", self.relay("listen", **fast).stdout)
        st = json.loads(self.relay("status").stdout)
        self.assertEqual(st.get("unacked"), 1, "handed out but not acknowledged: still pending")
        # the relay turn was lost: after the claim times out, the same request is handed out again
        r = self.relay("listen", SAVE_CLEAR_RELAY_CLAIM_S="0", **fast)
        self.assertIn("TEXT: hello", r.stdout)
        name = [l.split()[-2] for l in r.stdout.splitlines() if l.strip().startswith("ACK:")][0]
        self.assertEqual(self.relay("ack", name, "ok").returncode, 0)
        st = json.loads(self.relay("status").stdout)
        self.assertEqual((st["queued"], st["unacked"], st["failed"]), (0, 0, 0))

    def test_failed_deliveries_are_retried_then_kept_as_failed(self):
        self.relay("job", "--to", APP, "--message", "hello")
        fast = dict(SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        for attempt in range(3):
            r = self.relay("listen", **fast)
            self.assertIn("TEXT: hello", r.stdout, f"attempt {attempt + 1}")
            name = [l.split()[-2] for l in r.stdout.splitlines() if l.strip().startswith("ACK:")][0]
            self.relay("ack", name, "failed")
        self.assertEqual(self.relay("listen", **fast).stdout.strip(), "IDLE", "no 4th attempt")
        st = json.loads(self.relay("status").stdout)
        self.assertEqual((st["queued"], st["unacked"], st["failed"]), (0, 0, 1))

    def test_listener_without_app_log_uses_grace(self):
        self.relay("job", "--to", APP, "--message", "hi", "--after-clear", APP)
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="2",
                       SAVE_CLEAR_RELAY_GRACE="0", SAVE_CLEAR_APP_LOG=os.path.join(self.proj, "missing.log"))
        self.assertIn("TEXT: hi", r.stdout)

    def test_waker_sees_relay_clear(self):
        self.relay("setup", RELAY_ID)
        self.app_log(f"2026-01-01 00:00:00 [info] Clearing session {RELAY_ID}")
        self.assertEqual(self.relay("clear-count").stdout.strip(), "1")
        self.app_log(*[f"2026-01-01 00:00:0{i} [info] Clearing session {RELAY_ID}" for i in range(2)])
        r = self.relay("wait-clear", "--base", "1", "--timeout", "5", SAVE_CLEAR_RELAY_POLL="0.1")
        self.assertTrue(r.stdout.startswith("CLEARED"), r.stdout)

    def test_rules_have_paths_filled_in(self):
        out = self.relay("rules").stdout
        self.assertIn("save-clear-relay\" listen", out)
        self.assertNotIn("{RELAY}", out)
        self.assertIn("## Context full", out)


class RelayAuto(Base):
    """`save-clear-relay ensure`: the relay sets itself up in the desktop app, never in a terminal."""
    def setUp(self):
        super().setUp()
        self.sessions = os.path.join(self.t, "app-sessions")
        os.makedirs(os.path.join(self.sessions, "acct", "org"))
        self.calls = os.path.join(self.t, "claude-calls.txt")
        # fake `claude -p`: records its arguments
        fake = os.path.join(self.t, "fake_claude_p.py")
        with open(fake, "w") as f:
            f.write("import sys\nopen(sys.argv[1], 'a').write(' '.join(sys.argv[2:]) + '\\n')\nprint('relay ready')\n")
        # fake deep-link opener: the app imports the session (log line + session file)
        opener = os.path.join(self.t, "fake_open.py")
        with open(opener, "w") as f:
            f.write("import json, os, sys, time\n"
                    "log, sess, url = sys.argv[1], sys.argv[2], sys.argv[3]\n"
                    "cli = url.split('session=')[1]\n"
                    "open(log, 'a').write(time.strftime('%Y-%m-%d %H:%M:%S') + "
                    "f' [info] Resume deep link: imported {cli} as Desktop session local_{cli}\\n')\n"
                    "json.dump({'sessionId': 'local_' + cli, 'isArchived': False, 'model': 'claude-haiku-x', "
                    "'permissionMode': os.environ.get('FAKE_MODE', 'bypassPermissions'), 'title': 'relay ready'}, "
                    "open(os.path.join(sess, 'local_' + cli + '.json'), 'w'))\n")
        if sys.platform == "win32":
            claude = os.path.join(self.t, "claude.cmd")
            with open(claude, "w") as f:
                f.write(f'@"{PY}" "{fake}" "{self.calls}" %*\n')
        else:
            claude = os.path.join(self.t, "claude")
            with open(claude, "w") as f:
                f.write(f'#!/bin/sh\nexec "{PY}" "{fake}" "{self.calls}" "$@"\n')
            os.chmod(claude, 0o755)
        self.env.update(SAVE_CLEAR_CLAUDE=claude, SAVE_CLEAR_APP_SESSIONS=self.sessions,
                        SAVE_CLEAR_OPEN=f'"{PY}" "{opener}" "{self.env["SAVE_CLEAR_APP_LOG"]}" '
                                        f'"{os.path.join(self.sessions, "acct", "org")}"',
                        SAVE_CLEAR_RELAY_IMPORT_S="5", SAVE_CLEAR_RELAY_POLL="0.1")
        self.app_session(APP, permissionMode="bypassPermissions")

    def app_session(self, sid, **fields):
        v = {"sessionId": sid, "isArchived": False}
        v.update(fields)
        with open(os.path.join(self.sessions, "acct", "org", sid + ".json"), "w") as f:
            json.dump(v, f)

    def ensure(self, **env):
        e = dict(CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_HOST_SESSION_ID=APP)
        e.update(env)
        return self.run_py("bin/save-clear-relay", ["ensure"], **e)

    def created(self):
        try:
            with open(self.calls) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def relay_json(self):
        p = os.path.join(self.state, "relay.json")
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return json.load(f)

    def test_no_relay_created_once(self):
        r = self.ensure()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("relay created: local_", r.stdout)
        [call] = self.created()
        self.assertIn("-p --session-id", call)
        self.assertIn("--model haiku", call)
        self.assertIn("--permission-mode bypassPermissions", call, "same permission mode as the caller")
        rid = self.relay_json()["local_id"]
        self.assertIn(f'set_session_title session_id={rid} title="Don\'t touch it, relay"', r.stdout)
        self.assertIn("request", r.stdout)
        # again: the same relay, nothing created
        r2 = self.ensure()
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn(f"relay ready: {rid}", r2.stdout)
        self.assertEqual(len(self.created()), 1, "never two relays")
        self.assertEqual(self.relay_json()["local_id"], rid)
        # request then queues for it and says how to wake it
        q = self.run_py("bin/save-clear-relay", ["request"], CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(q.returncode, 2, q.stderr)
        self.assertIn(f"send_message to {rid}", q.stderr)

    def test_custom_title_and_model(self):
        r = self.ensure(SAVE_CLEAR_RELAY_TITLE="Relay X", SAVE_CLEAR_RELAY_MODEL="sonnet")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('title="Relay X"', r.stdout)
        self.assertIn("--model sonnet", self.created()[0])
        self.assertIn("set_session_model", r.stdout, "the fake app reports haiku, so it asks to set sonnet")

    def test_plan_mode_caller_gives_default_mode(self):
        self.app_session(APP, permissionMode="plan")
        self.ensure(FAKE_MODE="default")
        self.assertIn("--permission-mode default", self.created()[0])

    def test_archived_relay_reported_and_not_used(self):
        self.app_session(RELAY_ID, isArchived=True)
        self.assertEqual(self.run_py("bin/save-clear-relay", ["setup", RELAY_ID]).returncode, 1,
                         "setup refuses an archived session")
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "relay.json"), "w") as f:
            json.dump({"local_id": RELAY_ID}, f)
        st = json.loads(self.run_py("bin/save-clear-relay", ["status"]).stdout)
        self.assertIs(st["archived"], True)
        q = self.run_py("bin/save-clear-relay", ["request"], CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(q.returncode, 4)
        self.assertIn("archived", q.stderr)
        self.assertFalse(os.path.isdir(os.path.join(self.state, "relay-inbox")) and
                         [n for n in os.listdir(os.path.join(self.state, "relay-inbox")) if n.endswith(".json")])
        r = self.ensure()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("archived", r.stdout)
        v = self.relay_json()
        self.assertNotEqual(v["local_id"], RELAY_ID)
        self.assertEqual(v["replaced"], RELAY_ID)
        self.assertEqual(len(self.created()), 1)

    def test_terminal_session_never_creates(self):
        for env in (dict(CLAUDE_CODE_ENTRYPOINT="cli"), dict(CLAUDE_CODE_HOST_SESSION_ID=""),
                    dict(CLAUDE_CODE_ENTRYPOINT="", CLAUDE_CODE_HOST_SESSION_ID="")):
            r = self.ensure(**env)
            self.assertEqual(r.returncode, 5, (env, r.stdout, r.stderr))
        self.assertEqual(self.created(), [])
        self.assertIsNone(self.relay_json())
        out = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A).stdout
        self.assertNotIn("relay", out)

    def test_off_setting_does_nothing(self):
        r = self.ensure(SAVE_CLEAR_RELAY="off")
        self.assertEqual(r.returncode, 3)
        with open(self.env["SAVE_CLEAR_CONFIG"], "w") as f:
            json.dump({"relay": "off"}, f)
        self.assertEqual(self.ensure().returncode, 3)
        self.assertEqual(self.created(), [])
        self.assertIsNone(self.relay_json())

    def test_existing_relay_is_left_alone(self):
        self.app_session(RELAY_ID, title="my relay", permissionMode="bypassPermissions")
        self.run_py("bin/save-clear-relay", ["setup", RELAY_ID])
        r = self.ensure()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"relay ready: {RELAY_ID}", r.stdout)
        self.assertNotIn("DO ", r.stdout, "a relay the user set up keeps its title")
        self.assertEqual(self.created(), [])

    def test_failed_creation_cools_down(self):
        self.env["SAVE_CLEAR_OPEN"] = f'"{PY}" -c "pass"'          # the app never imports it
        self.env["SAVE_CLEAR_RELAY_IMPORT_S"] = "0.3"
        r = self.ensure()
        self.assertEqual(r.returncode, 6)
        self.assertIn("did not import", r.stderr)
        self.assertIsNone(self.relay_json())
        r = self.ensure()
        self.assertEqual(r.returncode, 6)
        self.assertIn("less than", r.stderr)
        self.assertEqual(len(self.created()), 1, "no retry during the cool-down")

    def test_concurrent_creator_waits(self):
        os.makedirs(self.state, exist_ok=True)
        open(os.path.join(self.state, "relay-create.lock"), "w").close()
        r = self.ensure()
        self.assertEqual(r.returncode, 6)
        self.assertIn("another session", r.stderr)
        self.assertEqual(self.created(), [])


class RelayUpgrade(Base):
    """`claude plugin update` and /reload-plugins never restart the relay's listener: a newer install takes
    over by itself (re-exec, or replacing an older listener) and app sessions wake the relay with the new
    rules while an older listener runs."""

    def install(self, parent, version):
        import shutil
        root = os.path.join(self.t, parent, "save-clear", version)
        for d in ("bin", "lib", "relay", ".claude-plugin"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(root, d))
        pj = os.path.join(root, ".claude-plugin", "plugin.json")
        with open(pj) as f:
            meta = json.load(f)
        meta["version"] = version
        with open(pj, "w") as f:
            json.dump(meta, f)
        return os.path.join(root, "bin", "save-clear-relay")

    def run_relay(self, path, *args, **env):
        e = dict(self.env)
        e.update({k: str(v) for k, v in env.items()})
        return subprocess.run([PY, path, *args], capture_output=True, text=True, cwd=self.proj, env=e, timeout=60)

    @unittest.skipIf(sys.platform == "win32", "no re-exec on Windows (os.execv starts a new process there)")
    def test_listener_restarts_from_a_newer_install(self):
        old = self.install("cache", "1.0.0")
        new = self.install("cache", "1.1.0")
        r = self.run_relay(old, "listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        self.assertEqual(r.stdout.strip(), "IDLE", r.stderr)
        with open(os.path.join(self.state, "relay.log")) as f:
            self.assertIn(f"the listener restarts from {new}", f.read())

    @unittest.skipIf(sys.platform == "win32", "uses ps and flock")
    def test_a_newer_listener_replaces_an_older_one(self):
        old = self.install("old", "1.0.0")  # separate folders: the old one must not re-exec by itself
        new = self.install("new", "1.1.0")
        e = dict(self.env, SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="60")
        proc = subprocess.Popen([PY, old, "listen"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                cwd=self.proj, env=e)
        try:
            alive = os.path.join(self.state, "relay-listener.alive")
            for _ in range(150):
                if os.path.exists(alive) and open(alive).read().split()[:1] == [str(proc.pid)]:
                    break
                time.sleep(0.2)
            self.assertTrue(json.loads(self.run_relay(new, "status").stdout)["listener_outdated"])
            r = self.run_relay(new, "listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
            self.assertEqual(r.stdout.strip(), "IDLE", r.stdout + r.stderr)
            self.assertIsNotNone(proc.wait(timeout=20), "the old listener was stopped")
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()


class RelayWake(Base):
    """SessionStart of an app session wakes a dead relay (the app was quit or restarted): once per cool-down."""
    def setUp(self):
        super().setUp()
        self.sessions = os.path.join(self.t, "app-sessions")
        os.makedirs(os.path.join(self.sessions, "acct", "org"))
        self.env.update(SAVE_CLEAR_APP_SESSIONS=self.sessions)
        self.app_row(RELAY_ID)
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "relay.json"), "w") as f:
            json.dump({"local_id": RELAY_ID}, f)
        self.beat(age=3600)

    def app_row(self, sid, **fields):
        with open(os.path.join(self.sessions, "acct", "org", sid + ".json"), "w") as f:
            json.dump(dict({"sessionId": sid, "isArchived": False}, **fields), f)

    def beat(self, age=0, pid=None):
        with open(os.path.join(self.state, "relay-listener.alive"), "w") as f:
            f.write(f"{pid or os.getpid()} {int(time.time() - age)}\n")

    def app_start(self, me=APP, **env):
        e = dict(CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_HOST_SESSION_ID=me)
        e.update(env)
        return self.start(source="startup", **e)

    def context(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""

    def test_dead_listener_makes_the_session_send_the_wake_message_silently(self):
        r = self.app_start()
        ctx = self.context(r)
        self.assertIn("mcp__ccd_session_mgmt__send_message", ctx)
        self.assertIn(f"session_id={RELAY_ID}", ctx)
        self.assertIn("RELAY listen. Run", ctx)
        self.assertNotIn("systemMessage", json.loads(r.stdout), "no visible noise for the user")
        with open(os.path.join(self.state, "relay.log"), encoding="utf-8") as f:
            self.assertIn("to wake " + RELAY_ID, f.read())

    @unittest.skipIf(sys.platform == "win32", "uses ps")
    def test_an_older_listener_makes_the_session_wake_the_relay_with_the_new_rules(self):
        fake = subprocess.Popen([PY, "-c", "import time; time.sleep(60)",
                                 os.path.join(self.t, "c", "save-clear", "0.1.0", "bin", "save-clear-relay"), "listen"])
        try:
            self.beat(age=0, pid=fake.pid)
            ctx = self.context(self.app_start())
            self.assertIn(f"session_id={RELAY_ID}", ctx)
            self.assertIn(os.path.join(ROOT, "bin", "save-clear-relay"), ctx, "the new copy's rules")
            with open(os.path.join(self.state, "relay.log"), encoding="utf-8") as f:
                self.assertIn("listener runs an older save-clear", f.read())
        finally:
            fake.kill()
            fake.wait()

    def test_only_one_wake_per_cooldown(self):
        self.assertIn("send_message", self.context(self.app_start()))
        self.assertEqual(self.context(self.app_start()), "")
        self.assertEqual(self.context(self.app_start(me="local_33333333-3333-3333-3333-333333333333")), "")
        os.utime(os.path.join(self.state, "relay-wake.stamp"), (1, 1))  # cool-down over
        self.assertIn("send_message", self.context(self.app_start()))

    def test_stale_lock_does_not_block_and_a_fresh_lock_does(self):
        lock = os.path.join(self.state, "relay-wake.lock")
        open(lock, "w").close()
        self.assertEqual(self.context(self.app_start()), "")  # another session is claiming right now
        os.utime(lock, (1, 1))
        self.assertIn("send_message", self.context(self.app_start()))

    def test_live_listener_means_no_wake(self):
        self.beat(age=0)
        self.assertEqual(self.context(self.app_start()), "")

    def test_recently_dead_listener_means_no_wake_yet(self):
        self.beat(age=120)  # past the 60 s heartbeat limit but inside the 5 min wait (re-arming / waker's turn)
        self.assertEqual(self.context(self.app_start()), "")

    def test_missing_heartbeat_counts_as_dead(self):
        os.unlink(os.path.join(self.state, "relay-listener.alive"))
        self.assertIn("send_message", self.context(self.app_start()))

    def test_never_wakes_from_the_relay_session_itself(self):
        self.assertEqual(self.context(self.app_start(me=RELAY_ID)), "")

    def test_terminal_session_never_wakes(self):
        self.assertEqual(self.context(self.start(source="startup", CLAUDE_CODE_ENTRYPOINT="cli")), "")
        self.assertEqual(self.context(self.start(source="startup", CLAUDE_CODE_ENTRYPOINT="cli",
                                                 CLAUDE_CODE_HOST_SESSION_ID=APP)), "")

    def test_off_archived_or_no_relay_means_no_wake(self):
        open(os.path.join(self.state, "relay-OFF"), "w").close()
        self.assertEqual(self.context(self.app_start()), "")
        os.unlink(os.path.join(self.state, "relay-OFF"))
        self.assertEqual(self.context(self.app_start(SAVE_CLEAR_RELAY="off")), "")
        self.app_row(RELAY_ID, isArchived=True)
        self.assertEqual(self.context(self.app_start()), "")
        self.app_row(RELAY_ID)
        os.unlink(os.path.join(self.state, "relay.json"))
        self.assertEqual(self.context(self.app_start()), "")

    def test_wake_is_appended_to_the_resume_summary(self):
        self.assertEqual(self.arm(self.snapshot()).returncode, 0)
        r = self.start(CLAUDE_PID=4242, CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_HOST_SESSION_ID=APP)
        ctx = self.context(r)
        self.assertIn("we were testing", ctx)
        self.assertIn(f"session_id={RELAY_ID}", ctx)
        self.assertIn("summary of the previous session loaded", json.loads(r.stdout)["systemMessage"])


class ContextCap(Base):
    """Token-limit hook: asks for a save-clear at the end of a turn when the context is too big."""
    def transcript(self, tokens, sidechain_tokens=None):
        p = os.path.join(self.proj, "cap.jsonl")
        rows = [{"type": "assistant", "message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": tokens - 10,
                                                             "cache_creation_input_tokens": 0}}}]
        if sidechain_tokens is not None:
            rows.append({"type": "assistant", "isSidechain": True,
                         "message": {"usage": {"input_tokens": sidechain_tokens}}})
        with open(p, "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        return p

    def cap(self, tokens, sid=SID_A, extra=None, **env):
        hook = {"session_id": sid, "transcript_path": self.transcript(tokens)}
        hook.update(extra or {})
        env.setdefault("CLAUDE_CODE_ENTRYPOINT", "cli")
        return self.run_py("hooks/context_cap.py", stdin=hook, **env)

    def test_below_default_limit_is_silent(self):
        self.assertEqual(self.cap(149000).stdout, "")

    def test_above_default_limit_blocks_once(self):
        out = json.loads(self.cap(160000).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("160k", out["reason"])
        self.assertIn("limit 150k", out["reason"])
        self.assertEqual(self.cap(170000).stdout, "", "no second ask until +25k")
        self.assertIn('"block"', self.cap(186000).stdout, "asks again after +25k")

    def test_user_can_change_or_turn_off_the_limit(self):
        self.assertIn("limit 300k", self.cap(310000, SAVE_CLEAR_CAP_TOKENS="300000").stdout)
        self.assertIn("limit 200k", self.cap(250000, sid=SID_B, CLAUDE_PLUGIN_OPTION_CONTEXT_CAP_TOKENS="200000").stdout)
        self.assertEqual(self.cap(900000, sid=SID_NEW, SAVE_CLEAR_CAP_TOKENS="0").stdout, "")

    def test_skips_headless_active_armed_and_relay(self):
        self.assertEqual(self.cap(400000, CLAUDE_CODE_ENTRYPOINT="sdk-cli").stdout, "")
        self.assertEqual(self.cap(400000, extra={"stop_hook_active": True}).stdout, "")
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as f:
            json.dump({"session_id": SID_A}, f)
        self.assertEqual(self.cap(400000).stdout, "", "save-clear already armed")
        with open(self.flag_path("relay.json"), "w") as f:
            json.dump({"local_id": "relay-1"}, f)
        self.assertEqual(self.cap(400000, sid=SID_B, CLAUDE_CODE_HOST_SESSION_ID="relay-1").stdout, "")

    def test_no_second_ask_right_after_a_save(self):
        # The save-clear turn just armed the resume; stop.py already consumed the /clear request.
        self.arm(self.snapshot())
        self.assertEqual(self.cap(400000).stdout, "", "this session just saved")

    def test_bg_job_request_counts_as_armed(self):
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        with open(self.flag_path("clear/job-j1.json"), "w") as f:
            json.dump({"session_id": SID_A, "mode": "bg", "target": "j1"}, f)
        self.assertEqual(self.cap(400000, CLAUDE_JOB_DIR=os.path.join(self.t, "jobs", "j1")).stdout, "")

    def test_asks_again_after_the_context_shrinks(self):
        self.assertIn('"block"', self.cap(160000).stdout)
        self.assertEqual(self.cap(100000).stdout, "", "after a compaction")
        self.assertIn('"block"', self.cap(160000).stdout, "past the limit again: ask again")

    def test_zero_usage_row_is_skipped(self):
        p = self.transcript(400000)
        with open(p, "a") as f:
            f.write(json.dumps({"type": "assistant", "message": {"model": "<synthetic>", "usage": {
                "input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}) + "\n")
        r = self.run_py("hooks/context_cap.py", stdin={"session_id": SID_A, "transcript_path": p},
                        CLAUDE_CODE_ENTRYPOINT="cli")
        self.assertIn('"block"', r.stdout, "a synthetic reply with zero usage is not the context size")

    def test_ignores_subagent_usage_and_bad_input(self):
        p = self.transcript(100000, sidechain_tokens=900000)
        r = self.run_py("hooks/context_cap.py", stdin={"session_id": SID_A, "transcript_path": p},
                        CLAUDE_CODE_ENTRYPOINT="cli")
        self.assertEqual(r.stdout, "")
        r = self.run_py("hooks/context_cap.py", stdin=None, CLAUDE_CODE_ENTRYPOINT="cli")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertIn("limit 150k", self.cap(400000, SAVE_CLEAR_CAP_TOKENS="abc").stdout, "bad value = default")


def read_text(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read()


class IdleTrigger(Base):
    """bin/save-clear-idle: a session idle for N minutes gets a save-clear request typed into its tmux pane.

    A fake `claude agents --json` (a .py file), a fake ~/.claude/projects and the fake tmux. Nothing is
    scheduled: launchd is never touched here (see InstallScript for the installer, with a fake launchctl)."""
    PANE_PID = 4242

    def setUp(self):
        super().setUp()
        self.projects = os.path.join(self.t, "projects")
        os.makedirs(os.path.join(self.projects, "-tmp-project"))
        self.agents_file = os.path.join(self.t, "agents.json")
        fake = os.path.join(self.t, "fake_claude_agents.py")
        with open(fake, "w") as f:
            # Records each call; from the 3rd call on (right before Enter) it answers FAKE_AGENTS_LATER if that file exists.
            f.write("import os, sys\n"
                    "c = os.environ['FAKE_AGENTS'] + '.calls'\n"
                    "n = (len(open(c).read()) if os.path.exists(c) else 0) + 1\n"
                    "open(c, 'a').write('x')\n"
                    "later = os.environ['FAKE_AGENTS'] + '.later'\n"
                    "src = later if n > 2 and os.path.exists(later) else os.environ['FAKE_AGENTS']\n"
                    "sys.stdout.write(open(src).read())\n")
        self.env.update(SAVE_CLEAR_CLAUDE=fake, FAKE_AGENTS=self.agents_file, SAVE_CLEAR_PROJECTS_DIR=self.projects,
                        SAVE_CLEAR_IDLE_TYPE_DELAY="0", FAKE_TMUX_PANES=f"{self.PANE_PID} %7",
                        SAVE_CLEAR_IDLE_LOOKAHEAD="0")
        self.set_agents()

    def set_agents(self, status="idle", kind="interactive", sid=SID_A, later=False):
        with open(self.agents_file + (".later" if later else ""), "w") as f:
            json.dump([{"kind": kind, "pid": self.PANE_PID, "sessionId": sid, "status": status,
                        "cwd": self.proj, "name": "test"}], f)

    def session(self, tokens=120000, idle_min=55, sid=SID_A, rows=()):
        p = os.path.join(self.projects, "-tmp-project", sid + ".jsonl")
        with open(p, "w") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
            f.write(json.dumps({"type": "assistant", "timestamp": self.at(idle_min), "message": {"usage": {
                "input_tokens": 10, "cache_read_input_tokens": tokens - 10, "cache_creation_input_tokens": 0}}}) + "\n")
        t = time.time() - idle_min * 60
        os.utime(p, (t, t))
        return p

    def idle(self, *args, **env):
        return self.run_py("bin/save-clear-idle", args, **env)

    def agents_calls(self):
        return len(read_text(self.agents_file + ".calls"))

    def mark(self, sid=SID_A):
        return json.loads(read_text(os.path.join(self.state, "idle", sid + ".done")))

    def tmux_calls(self):
        p = os.path.join(self.t, "tmux-calls.jsonl")
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    def typed(self):
        return [c for c in self.tmux_calls() if c[:1] == ["send-keys"]]

    def log_text(self):
        p = os.path.join(self.state, "save-clear.log")
        return read_text(p)

    def test_zero_turns_it_off(self):
        self.session()
        r = self.idle("--dry-run", SAVE_CLEAR_IDLE_MINUTES="0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("off", r.stdout)
        self.assertEqual(self.typed(), [])
        r = self.idle(CLAUDE_PLUGIN_OPTION_IDLE_MINUTES="0")
        self.assertEqual((r.returncode, self.typed()), (0, []))

    def test_too_early_or_too_late_does_nothing(self):
        self.session(idle_min=20)
        self.idle()
        self.session(idle_min=120)
        self.idle()
        self.assertEqual(self.typed(), [])
        self.assertNotIn("sent", self.log_text())

    def test_small_context_is_skipped_once(self):
        self.session(tokens=30000)
        r = self.idle("--dry-run")
        self.assertIn("context below 80000", r.stdout)
        self.assertEqual(self.typed(), [])
        self.idle()  # a real run records the decision for this idle stretch
        self.assertEqual(self.idle("--dry-run").stdout, "", "decided once per idle stretch")
        self.session(tokens=30000, idle_min=54)  # a new idle stretch, with a lower limit
        self.assertIn("would-type" if not NO_TMUX else "not in a tmux pane",
                      self.idle("--dry-run", "--min-tokens", "20000").stdout)

    def test_busy_or_non_interactive_sessions_are_ignored(self):
        self.session()
        self.set_agents(status="busy")
        self.idle()
        self.set_agents(kind="background")
        self.idle()
        self.assertEqual(self.typed(), [])

    def test_armed_clear_or_recent_resume_is_skipped(self):
        self.session()
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as f:
            json.dump({"session_id": SID_A}, f)
        self.assertIn("already armed its /clear", self.idle("--dry-run").stdout)
        os.unlink(self.flag_path(f"clear/{SID_A}.json"))
        self.arm(self.snapshot())
        self.assertIn("armed a resume in the last 15 minutes", self.idle("--dry-run").stdout)

    def test_no_loop_right_after_an_automatic_resume(self):
        resumed = {"type": "user", "message": {"content": RESUME_MSG}}
        first = {"type": "assistant", "message": {"usage": {"input_tokens": 100000}}}
        self.session(tokens=110000, rows=[resumed, first])
        self.assertIn("little new since the automatic resume", self.idle("--dry-run").stdout)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_types_again_once_the_session_grew_after_a_resume(self):
        resumed = {"type": "user", "message": {"content": RESUME_MSG}}
        first = {"type": "assistant", "message": {"usage": {"input_tokens": 100000}}}
        self.session(tokens=150000, rows=[resumed, first])
        self.assertIn("would-type", self.idle("--dry-run").stdout, "grew 50k since the resume")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_resume_text_inside_a_tool_result_is_not_a_resume(self):
        # A tool result (e.g. reading the save-clear source or log) quotes the resume request: that is
        # not an automatic resume, so the small growth after it must not block the request.
        quoted = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "RESUME_MSG = (\"" + RESUME_MSG + "\")"}]}}
        later = {"type": "user", "message": {"content": "about the line: " + RESUME_MSG}}
        side = {"type": "user", "isSidechain": True, "message": {"content": RESUME_MSG}}
        first = {"type": "assistant", "message": {"usage": {"input_tokens": 100000}}}
        self.session(tokens=110000, rows=[quoted, first, later, first, side, first])
        r = self.idle("--dry-run")
        self.assertNotIn("little new since the automatic resume", r.stdout)
        self.assertIn("would-type", r.stdout)

    def test_session_outside_tmux_is_skipped(self):
        self.session()
        r = self.idle("--dry-run", FAKE_TMUX_PANES="")
        self.assertIn("not in a tmux pane", r.stdout)
        self.assertEqual(self.typed(), [])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_dry_run_types_nothing(self):
        self.session()
        r = self.idle("--dry-run")
        self.assertIn('"would-type"', r.stdout)
        self.assertIn('"target": "%7"', r.stdout)
        self.assertEqual(self.typed(), [])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_idle_session_gets_the_request_once(self):
        self.session(tokens=120000, idle_min=52)
        r = self.idle()
        self.assertEqual(r.returncode, 0, r.stderr)
        typed = self.typed()
        self.assertEqual(len(typed), 2, typed)
        self.assertEqual(typed[0][:4], ["send-keys", "-t", "%7", "-l"])
        self.assertIn("save-clear (automatic: session idle for 52 min, context 120k", typed[0][4])
        self.assertEqual(typed[1], ["send-keys", "-t", "%7", "Enter"])
        self.assertIn('"event": "sent"', self.log_text())
        self.idle()
        self.assertEqual(len(self.typed()), 2, "no second request in the same idle stretch")

    # ----- a later idle stretch: ask again only after the user did something -----
    @staticmethod
    def at(minutes_ago):
        return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - minutes_ago * 60))

    def asked(self, minutes_ago=54):
        """The transcript record of the request typed by the first send."""
        return {"type": "user", "timestamp": self.at(minutes_ago), "message": {"content": self.typed()[0][4]}}

    def said(self, content="go on with the tests", minutes_ago=53, **extra):
        return dict({"type": "user", "timestamp": self.at(minutes_ago), "message": {"content": content}}, **extra)

    def first_send(self):
        self.session(idle_min=55)
        self.idle()
        self.assertEqual(len(self.typed()), 2)

    def notify_file(self):
        out = os.path.join(self.t, "notified.txt")
        script = os.path.join(self.t, "notify.py")
        with open(script, "w") as f:
            f.write("import sys\nopen(sys.argv[1], 'a', encoding='utf-8').write(sys.argv[2] + '\\n')\n")
        with open(os.path.join(self.t, "user-config.json"), "w") as f:
            json.dump({"notify_command": f"{PY} {script} {out}"}, f)
        return out

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_not_asked_again_while_the_user_did_nothing(self):
        self.first_send()
        m = self.mark()
        self.assertIn("sent_at", m)
        self.assertEqual((m["asked_pid"], m["pending"]), (self.PANE_PID, True))
        # The request landed (transcript changed), the session did not clear (say, a usage limit) and
        # it sat idle again: the same context is not saved twice. None of these rows is the user.
        limit = {"type": "assistant", "timestamp": self.at(53.9), "message": {
            "content": [{"type": "text", "text": "usage limit reached"}], "usage": {"input_tokens": 0}}}
        rows = [self.asked(), limit,
                self.said("Stop hook feedback: check it", isMeta=True),
                self.said([{"type": "tool_result", "tool_use_id": "t", "content": "<command-name>x \"image\""}]),
                self.said("This session is being continued from a previous conversation that ran out of context.",
                          isCompactSummary=True),
                self.said("in the subagent", isSidechain=True),
                self.said("<command-name>/stack</command-name>\n<command-message>stack</command-message>",
                          origin={"kind": "plugin", "name": "some-plugin"}),
                {"type": "user", "timestamp": self.at(53), "promptSource": "system",
                 "message": {"content": "<task-notification>\n<task-id>b1</task-id>"}},
                {"type": "queue-operation", "operation": "enqueue", "timestamp": self.at(53), "content": "never mind"},
                {"type": "queue-operation", "operation": "remove", "timestamp": self.at(52.9), "content": "never mind",
                 "reason": "user_cancelled"}]
        self.session(idle_min=51, rows=rows)
        self.idle()
        self.assertEqual(len(self.typed()), 2, "no new request while the user did nothing")
        self.assertIn("already asked to save and the user did nothing since", self.log_text())
        m = self.mark()
        self.assertEqual((m["fails"], "pending" in m, "gave_up" in m), (1, False, False))
        self.session(idle_min=51, rows=rows)  # one more hour like that: still nothing, and no second failure
        self.idle()
        self.assertEqual((len(self.typed()), self.mark()["fails"]), (2, 1))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_asks_again_after_the_user_did_something(self):
        image = [{"type": "image", "source": {"type": "base64", "data": "AAAA"}}]
        for name, row in (("message", self.said()),
                          ("queued message", {"type": "queue-operation", "operation": "enqueue",
                                              "timestamp": self.at(53), "content": "one more thing"}),
                          ("image", self.said(image)),
                          ("slash command", self.said("<command-message>x</command-message>\n<command-name>/x</command-name>")),
                          ("! command", self.said("<bash-input>ls</bash-input>")),
                          ("interrupt", self.said([{"type": "text", "text": "[Request interrupted by user]"}]))):
            with self.subTest(name):
                for f in ("tmux-calls.jsonl", os.path.join("state", "idle", SID_A + ".done")):
                    if os.path.exists(os.path.join(self.t, f)):
                        os.unlink(os.path.join(self.t, f))
                self.first_send()
                self.session(idle_min=51, rows=[self.asked(), row])
                self.idle()
                self.assertEqual(len(self.typed()), 4, "a new idle stretch after the user gets a new request")
                self.assertNotIn("fails", self.mark(), "a request the user answered is not a failure")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_gives_up_and_notifies_once_after_two_requests_that_did_not_clear(self):
        out = self.notify_file()
        self.first_send()
        asked1, words, asked2 = self.asked(54), self.said(minutes_ago=53), self.asked(52)
        self.session(idle_min=51, rows=[asked1])
        self.idle()  # failure 1: landed, nobody wrote, same process still on the same id
        self.session(idle_min=50.9, rows=[asked1, words])
        self.idle()
        self.assertEqual(len(self.typed()), 4, "the user wrote: second request")
        self.session(idle_min=50.8, rows=[asked1, words, asked2])
        self.idle()  # failure 2
        self.assertEqual(self.mark()["fails"], 2)
        self.assertTrue(self.mark()["gave_up"])
        for n in range(2):  # the user writes again and leaves, twice: this session is left alone
            self.session(idle_min=50.7 - n / 10, rows=[asked1, words, asked2, self.said("and now?", minutes_ago=51.5)])
            r = self.idle("--only", SID_A)
            self.assertIn("gave up on this session", r.stdout)
        self.assertEqual(len(self.typed()), 4, "no third request")
        self.assertEqual(self.log_text().count('"gave-up"'), 1)
        self.assertEqual(len(read_text(out).splitlines()), 1, "notified once")
        self.assertIn("stayed as it was", read_text(out))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_requests_the_user_answered_never_add_up_to_giving_up(self):
        out = self.notify_file()
        self.first_send()
        rows = []
        for n in range(1, 4):  # three more hours: each time the user wrote after the request
            rows += [self.asked(60 - 2 * n), self.said(f"reply {n}", minutes_ago=59 - 2 * n)]
            self.session(idle_min=51 - n / 10, rows=rows)
            self.idle()
            self.assertEqual(len(self.typed()), 2 + 2 * n)
        self.assertNotIn("gave-up", self.log_text())
        self.assertNotIn("fails", self.mark())
        self.assertFalse(os.path.exists(out))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_same_session_open_in_another_pane_is_not_asked_and_is_not_a_failure(self):
        # Pane %7 (pid 4242) was asked, saved and cleared: it now has a new id. Pane %8 (pid 4343) still
        # runs the old id and shares its transcript, where the request and the save now are.
        self.first_send()
        other = 4343
        with open(self.agents_file, "w") as f:
            json.dump([{"kind": "interactive", "pid": other, "sessionId": SID_A, "status": "idle", "name": "copy"}], f)
        self.session(idle_min=51, rows=[self.asked()])
        r = self.idle("--only", SID_A, FAKE_TMUX_PANES=f"{other} %8")
        self.assertIn("already asked in another process", r.stdout)
        self.assertEqual(len(self.typed()), 2, "the copy is not asked to save the same context")
        m = self.mark()
        self.assertEqual(("fails" in m, "gave_up" in m, m["asked_pid"]), (False, False, self.PANE_PID))
        # The user works in the copy, then leaves: now it is asked.
        self.session(idle_min=50.9, rows=[self.asked(), self.said()])
        self.idle(FAKE_TMUX_PANES=f"{other} %8")
        typed = self.typed()
        self.assertEqual((len(typed), typed[2][:3]), (4, ["send-keys", "-t", "%8"]))
        self.assertEqual(self.mark()["asked_pid"], other)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_request_that_never_landed_is_not_a_failure(self):
        out = self.notify_file()
        for n in range(1, 4):  # Enter was pressed, but the request never reached the transcript
            self.session(idle_min=55 - n)
            self.idle()
            self.assertEqual(len(self.typed()), 2 * n, "asked again in the next idle stretch")
        self.assertNotIn("fails", self.mark())
        self.assertNotIn("gave-up", self.log_text())
        self.assertFalse(os.path.exists(out))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_no_response_is_logged_once_and_not_retyped(self):
        self.session(idle_min=52)
        self.idle()
        m = self.mark()
        m["sent_at"] -= 300  # five minutes ago, and the transcript still did not change
        with open(os.path.join(self.state, "idle", SID_A + ".done"), "w") as f:
            json.dump(m, f)
        self.idle()
        self.idle()
        self.assertEqual(len(self.typed()), 2, "never a second copy in the same stretch")
        self.assertEqual(self.log_text().count('"no-response"'), 1)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_failed_check_before_enter_erases_the_typed_text(self):
        self.session()
        self.set_agents(status="busy", later=True)  # goes busy between typing and Enter
        r = self.idle("--only", SID_A)
        self.assertIn("the typed text was erased", r.stdout)
        typed = self.typed()
        self.assertEqual(typed[0][3], "-l")
        self.assertNotIn(["send-keys", "-t", "%7", "Enter"], typed)
        self.assertEqual(typed[1][:3], ["send-keys", "-t", "%7"])
        self.assertEqual(set(typed[1][3:]), {"BSpace"})
        self.assertEqual(read_text(os.path.join(self.t, "draft.txt")), "", "prompt left empty")

    def test_agents_not_asked_when_nothing_is_in_the_window(self):
        self.session(idle_min=20)
        self.idle()
        self.live(SID_B)
        self.session(idle_min=200)
        self.idle()
        self.assertEqual(self.agents_calls(), 0, "past the window, and its session ended")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_agents_asked_three_times_per_send(self):
        self.session()
        self.idle()
        self.assertEqual(len(self.typed()), 2)
        self.assertEqual(self.agents_calls(), 3, "to list, right before typing, right before Enter")

    def test_window_never_reaches_60_minutes(self):
        self.session(idle_min=60.5)
        r = self.idle("--only", SID_A, SAVE_CLEAR_IDLE_MINUTES="55")  # 55 + 8 would reach 63
        self.assertIn("past the window (55-59)", r.stdout)
        self.assertEqual(self.typed(), [])
        r = self.idle("--only", SID_A, SAVE_CLEAR_IDLE_MINUTES="59")
        self.assertIn("leaves no window", r.stdout)
        self.assertEqual((r.returncode, self.typed()), (0, []))
        self.assertIn("leaves no window", self.idle("--dry-run", "--idle-min", "50", "--max-min", "50").stdout)

    def test_missing_transcripts_are_logged_once(self):
        r = self.idle()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.idle()
        self.assertEqual(self.log_text().count("no transcripts under"), 1)
        self.assertEqual(self.agents_calls(), 0)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_custom_idle_minutes(self):
        self.session(idle_min=12)
        self.idle(SAVE_CLEAR_IDLE_MINUTES="10")
        self.assertEqual(len(self.typed()), 2)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_draft_in_the_prompt_is_never_touched(self):
        self.session()
        with open(os.path.join(self.t, "draft.txt"), "w") as f:
            f.write("half-written idea")
        r = self.idle("--only", SID_A)
        self.assertIn("the prompt has a draft", r.stdout)
        self.assertEqual(self.typed(), [])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_terminal_reply_in_the_prompt_is_erased_not_a_draft(self):
        self.session()
        junk = "?64;1;2;4;6;17;18;21;22;52c>64;2500;0c"
        with open(os.path.join(self.t, "draft.txt"), "w") as f:
            f.write(junk)
        r = self.idle("--only", SID_A)
        self.assertIn("terminal reply", r.stdout)
        self.assertEqual(read_text(os.path.join(self.t, "draft.txt")), "", "only the terminal reply was erased")
        self.assertFalse(any(len(t) > 3 and t[3] == "-l" for t in self.typed()), "nothing typed this round")

    def test_terminal_reply_pattern_is_strict(self):
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        from common import is_terminal_reply
        for yes in ["?64;1;2;4;6;17;18;21;22;52c>64;2500;0c", "\x1b[?64;1;2c", "[>64;2500;0c", "12;40R", "?64;1;2c ?64;1;2c"]:
            self.assertTrue(is_terminal_reply(yes), yes)
        for no in ["", "half-written idea", "5c", "12;40R please", "?64;1;2c and more", "c", ">64", "hello?64;1c"]:
            self.assertFalse(is_terminal_reply(no), no)

    # ----- the clock: only messages count -----
    def add_rows(self, *rows, file_idle_min=None):
        p = os.path.join(self.projects, "-tmp-project", SID_A + ".jsonl")
        with open(p, "a") as f:
            f.write("".join(json.dumps(row) + "\n" for row in rows))
        if file_idle_min is not None:
            t = time.time() - file_idle_min * 60
            os.utime(p, (t, t))
        return p

    def live(self, sid=SID_A, status="idle"):
        """Claude Code's own session file, with the process id of a live process (this test)."""
        d = self.env["SAVE_CLEAR_SESSIONS_DIR"]
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{self.PANE_PID}.json"), "w") as f:
            json.dump({"pid": os.getpid(), "sessionId": sid, "kind": "interactive", "status": status}, f)

    BOOKKEEPING = ({"type": "last-prompt", "lastPrompt": "x"}, {"type": "data-flow-records", "records": []},
                   {"type": "system", "subtype": "away_summary"}, {"type": "bridge-session"})

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_bookkeeping_writes_do_not_reset_the_clock_or_start_a_new_stretch(self):
        self.session(idle_min=51)
        self.add_rows(*[dict(r, timestamp=self.at(1)) for r in self.BOOKKEEPING], file_idle_min=0)
        self.idle()
        self.assertEqual(len(self.typed()), 2, "the last message is 51 min old, whatever the file's time says")
        self.assertIn("idle for 51 min", self.typed()[0][4])
        self.add_rows(*self.BOOKKEEPING, file_idle_min=0)
        self.idle()
        self.assertEqual(len(self.typed()), 2, "the same stretch: not asked twice")

    def test_a_skip_is_logged_once_per_stretch_whatever_is_written_to_the_file(self):
        self.session(tokens=30000, idle_min=51)
        for _ in range(3):
            self.idle()
            self.add_rows(*self.BOOKKEEPING, file_idle_min=0)
        self.assertEqual(self.log_text().count("context below"), 1)

    def test_a_compaction_restarts_the_clock_and_the_size(self):
        self.session(tokens=300000, idle_min=55)
        self.add_rows({"type": "system", "subtype": "compact_boundary", "timestamp": self.at(51),
                       "compactMetadata": {"trigger": "auto", "postTokens": 25000}}, file_idle_min=0)
        r = self.idle("--dry-run").stdout
        self.assertIn("context below 80000", r)
        self.assertIn('"idle_min": 51', r)

    def test_a_local_command_does_not_restart_the_clock(self):
        self.session(idle_min=51)
        self.add_rows(self.said("<command-name>/rename</command-name>", minutes_ago=5),
                      self.said("<system-reminder>\nThe user named this session</system-reminder>", minutes_ago=5, isMeta=True), file_idle_min=5)
        self.assertIn('"idle_min": 51', self.idle("--dry-run").stdout)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_waits_for_a_session_that_is_about_to_reach_the_limit(self):
        self.session(idle_min=50 - 3 / 60)  # due in 3 s; timestamps have whole seconds
        r = self.idle(SAVE_CLEAR_IDLE_LOOKAHEAD="10")
        self.assertEqual((r.returncode, len(self.typed())), (0, 2), r.stderr)
        self.assertIn("idle for 50 min", self.typed()[0][4])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_megabytes_of_bookkeeping_hide_nothing(self):
        filler = [{"type": "data-flow-records", "records": "x" * 1000000}] * 9
        self.first_send()
        asked = self.asked()
        self.session(idle_min=51, rows=[asked] + filler)
        self.idle()
        self.assertEqual(len(self.typed()), 2, "asked, and the user did nothing since")
        self.session(idle_min=50.8, rows=[self.said()])
        self.add_rows(*filler, file_idle_min=0)
        self.idle()
        self.assertEqual(len(self.typed()), 4, self.log_text())
        self.assertIn('"ctx": 120000', self.log_text())

    def test_an_unknown_context_size_is_not_a_small_one(self):
        self.session(idle_min=51, tokens=10)
        p = self.add_rows()
        with open(p, "w") as f:
            f.write(json.dumps(self.said(minutes_ago=51)) + "\n")
        self.idle()
        self.assertIn("the context size is not in the transcript", self.log_text())

    # ----- no eligible session is skipped in silence -----
    def test_sessions_missing_from_one_of_the_two_lists(self):
        self.live(SID_B)  # a file for another session only: this one is still looked at
        self.session(tokens=30000, idle_min=51)
        self.idle()
        self.assertIn("context below", self.log_text())
        self.live(SID_A)  # its file says it runs, `claude agents` does not list it
        self.set_agents(sid=SID_B)
        self.session(idle_min=50.5)
        self.idle()
        self.idle()
        self.assertEqual(self.log_text().count("does not list this session"), 1)

    def test_past_the_window_is_logged_once(self):
        for files in (False, True):
            with self.subTest(session_files=files):
                shutil.rmtree(self.state, ignore_errors=True)
                if files:
                    self.live()
                self.session(idle_min=90)
                self.idle()
                n = self.agents_calls()
                self.idle()
                self.assertEqual(self.log_text().count("past the window (50-58)"), 1)
                self.assertEqual(self.agents_calls(), n, "nothing more to ask")
        self.assertEqual(self.typed(), [])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_every_process_of_a_session_is_looked_at(self):
        with open(self.agents_file, "w") as f:  # the same session in a plain terminal and in a tmux pane
            json.dump([{"kind": "interactive", "pid": pid, "sessionId": SID_A, "status": "idle"} for pid in (4343, self.PANE_PID)], f)
        self.session(idle_min=51)
        self.idle()
        self.assertEqual(len(self.typed()), 2, self.log_text())

    # ----- work in progress -----
    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_silent_background_shell_does_not_block(self):
        self.live(status="shell")
        self.set_agents(status="busy")  # what `claude agents` says for it
        self.session(idle_min=51)
        self.idle()
        self.assertEqual(len(self.typed()), 2, self.log_text())

    def test_a_message_in_the_queue_holds(self):
        self.session(idle_min=51)
        self.add_rows({"type": "queue-operation", "operation": "enqueue", "timestamp": self.at(0), "content": "SECRET wait"})
        self.idle()
        self.assertEqual(self.typed(), [])
        self.assertIn("waits in the queue", self.log_text())
        self.assertNotIn("SECRET", self.log_text())

    def test_states_that_are_not_free_are_logged_once(self):
        for status, why in (("busy", "a turn is running"), ("starting", "does not know"), ("waiting", "a dialog is open")):
            with self.subTest(status):
                shutil.rmtree(self.state, ignore_errors=True)
                self.set_agents(status=status)
                self.session(idle_min=51)
                self.idle()
                self.idle()
                self.assertEqual(self.log_text().count(why), 1)
        self.assertEqual(self.typed(), [])

    @unittest.skipIf(sys.platform == "win32", "needs os.getuid")
    def test_growing_background_output_holds_only_its_own_session(self):
        for sid, n in ((SID_A, 0), (SID_B, 2)):
            with self.subTest(sid):
                shutil.rmtree(self.state, ignore_errors=True)
                self.session(idle_min=51)
                tasks = os.path.join(self.t, f"claude-{os.getuid()}", "-tmp-project", sid, "tasks")
                os.makedirs(tasks)
                with open(os.path.join(tasks, "b1.output"), "w") as f:
                    f.write("tick\n")
                self.idle(TMPDIR=self.t)
                self.assertEqual((len(self.typed()), "still writing output" in self.log_text()), (n, not n))
                shutil.rmtree(os.path.join(self.t, f"claude-{os.getuid()}"))

    def test_a_subagent_that_did_not_report_holds_however_silent(self):
        for name, meta, silent_min in (("writing", {}, 0), ("silent", {}, 45), ("no file", None, 0)):
            for status in ("busy", "idle"):
                with self.subTest(name, status=status):
                    shutil.rmtree(self.state, ignore_errors=True)
                    self.set_agents(status=status)
                    tp = self.session(idle_min=51)
                    self.add_rows({"type": "system", "subtype": "turn_duration", "pendingBackgroundAgentCount": 1, "timestamp": self.at(51)},
                                  *([self.said("<system-reminder>renamed</system-reminder>", minutes_ago=2, isMeta=True)] if status == "idle" else []))
                    folder = os.path.join(tp[:-len(".jsonl")], "subagents")
                    shutil.rmtree(folder, ignore_errors=True)
                    if meta is not None:
                        os.makedirs(folder)
                        for n, body in (("agent-a1.meta.json", {"requestShape": "background", "description": "PRIVATE"}), ("agent-a1.jsonl", {})):
                            with open(os.path.join(folder, n), "w") as f:
                                json.dump(body, f)
                            t = time.time() - silent_min * 60
                            os.utime(os.path.join(folder, n), (t, t))
                    self.idle()
                    self.idle()
                    self.assertEqual(self.typed(), [])
                    self.assertEqual(self.log_text().count("1 subagent(s) did not report yet"), 1, self.log_text())
                    self.assertNotIn("PRIVATE", self.log_text())

    # ----- drafts, and what changes between the look and the key: on the input box of tests/fake_tmux.py -----
    def box(self, **v):
        with open(os.path.join(self.t, "tui.json"), "w") as f:
            json.dump(dict({"prompt": "", "stash": None, "dialog": None}, **v), f)

    def tui(self):
        return json.loads(read_text(os.path.join(self.t, "tui.json")))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_any_draft_is_left_alone_logged_and_told_once(self):
        for name, v in (("plain", {"prompt": "SECRET"}), ("first rows blank", {"prompt": "\n\nSECRET"}),
                        ("only blank rows on the screen", {"prompt": "SECRET\n\n", "rows": 2}),
                        ("stashed", {"stash": "SECRET"})):
            with self.subTest(name):
                shutil.rmtree(self.state, ignore_errors=True)
                out = self.notify_file()
                if os.path.exists(out):
                    os.unlink(out)
                self.session(idle_min=51)
                self.box(**v)
                before = self.tui()
                self.idle()
                self.idle()
                self.assertEqual(self.tui(), before, "no key at all")
                self.assertEqual(self.typed(), [])
                self.assertEqual(self.log_text().count('"skipped"'), 1)
                self.assertEqual(len(read_text(out).splitlines()), 1)
                self.assertNotIn("SECRET", self.log_text() + read_text(out))
                self.box()
                self.idle()
                self.assertEqual(len(self.tui()["submitted"]), 1, "the draft is gone: the next run asks")
                os.unlink(os.path.join(self.t, "tmux-calls.jsonl"))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_text_typed_by_the_user_meanwhile_is_neither_sent_nor_logged(self):
        self.session(idle_min=51)
        self.box(intrude=" SECRET")
        out = self.notify_file()
        self.idle()
        self.assertEqual(len(read_text(out).splitlines()), 1, "text was left in the prompt: the user hears about it")
        self.assertNotIn("submitted", self.tui())
        self.assertTrue(self.tui()["prompt"].endswith(" SECRET"))
        self.assertNotIn("SECRET", self.log_text())

    def during_call(self, n, action):
        """Python source `action` runs inside the n-th `claude agents` call."""
        with open(self.env["SAVE_CLEAR_CLAUDE"], "a") as f:
            f.write(f"import json, time\nif n == {n}:\n    {action}\n")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_a_new_message_during_the_checks_stops_the_request(self):
        for n, keys in ((1, 0), (2, 0), (3, 2)):  # listing; right before typing; right before Enter (typed, then erased)
            with self.subTest(call=n):
                self.tearDown()
                self.setUp()
                p = self.session(idle_min=51)
                self.during_call(n, f"open({p!r}, 'a').write(json.dumps({self.said(minutes_ago=0)!r}) + '\\n')")
                self.box()
                self.idle()
                self.assertEqual((len(self.typed()), self.tui()["prompt"]), (keys, ""))
                self.assertNotIn("submitted", self.tui())
                self.assertIn("the conversation moved on", self.log_text())

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_someone_at_the_keyboard_is_left_alone(self):
        self.session(idle_min=51)
        self.idle(FAKE_TMUX_CLIENT_ACTIVITY=int(time.time()) - 5)
        self.assertEqual(self.typed(), [])
        self.assertIn("someone is using the terminal", self.log_text())
        self.idle(FAKE_TMUX_CLIENT_ACTIVITY=int(time.time()) - 600)
        self.assertEqual(len(self.typed()), 2, "the next run asks")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_no_key_after_the_pane_is_not_ours(self):
        for name, change in (("another session", {"sid": SID_B}), ("a dialog", {"status": "waiting"}), ("unknown", {"status": "starting"})):
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                self.session(idle_min=51)
                self.box()
                self.set_agents(later=True, **change)
                self.idle()
                self.assertEqual(len(self.typed()), 1, "typed once, then no Enter and no Backspace")
                self.assertIn("Enter not sent", self.log_text())

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_a_pane_too_small_to_check_the_request_gets_no_key(self):
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        from common import prompt_block
        line = "\u2500" * 40
        small = "\x1b[0m\n" + line + "\n\u276f \n" + line + "\n  auto mode on\n" + "\n" * 8
        self.assertEqual(prompt_block(small), "")
        with open(os.path.join(self.t, "screen.txt"), "w", encoding="utf-8") as f:
            f.write(small)
        self.session(idle_min=51)
        self.idle()
        self.assertEqual(self.typed(), [])
        self.assertIn("too small", self.log_text())

    @unittest.skipIf(sys.platform == "win32", "no POSIX permissions")
    def test_the_log_is_private_also_when_it_was_not(self):
        os.makedirs(self.state)
        p = os.path.join(self.state, "save-clear.log")
        open(p, "w").close()
        os.chmod(p, 0o644)
        self.session(tokens=30000)
        for _ in range(2):
            self.idle()
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
            os.unlink(p)
            self.session(tokens=30000, idle_min=54)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_pane_running_another_session_is_not_typed_into(self):
        self.session(sid=SID_A)
        # the pane's process now reports session B, but A's transcript is the idle one
        with open(self.agents_file, "w") as f:
            json.dump([{"kind": "interactive", "pid": self.PANE_PID, "sessionId": SID_A, "status": "idle"},
                       {"kind": "interactive", "pid": self.PANE_PID, "sessionId": SID_B, "status": "idle"}], f)
        r = self.idle("--only", SID_A)
        self.assertIn("no single Claude in the pane", r.stdout)
        self.assertEqual(self.typed(), [])


@unittest.skipIf(sys.platform == "win32", "install.sh is a bash script for macOS (launchd) and Linux (cron line)")
class InstallScript(Base):
    """install.sh with a fake HOME and a fake launchctl: no real launchd job is ever loaded."""
    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.t, "home")
        os.makedirs(self.home)
        self.calls = os.path.join(self.t, "launchctl-calls")
        # `print` says "not loaded" unless FAKE_LOADED_PRINTS more answers say "loaded";
        # `bootstrap` fails FAKE_BOOTSTRAP_FAILS times first.
        with open(os.path.join(self.fakebin, "launchctl"), "w") as f:
            f.write(f'''#!/bin/sh
echo "$@" >> "{self.calls}"
count() {{ n=$(cat "{self.t}/lc-$1" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "{self.t}/lc-$1"; echo $n; }}
case "$1" in
  print) [ "$(count print)" -le "${{FAKE_LOADED_PRINTS:-0}}" ] && exit 0; exit 1 ;;
  bootstrap) [ "$(count bootstrap)" -le "${{FAKE_BOOTSTRAP_FAILS:-0}}" ] && exit 5; exit 0 ;;
esac
exit 0
''')
        os.chmod(os.path.join(self.fakebin, "launchctl"), 0o755)

    def install(self, *args, os_name="Darwin", **env):
        e = dict(self.env, HOME=self.home, SAVE_CLEAR_INSTALL_OS=os_name)
        e.update(env)
        return subprocess.run(["bash", os.path.join(ROOT, "install.sh"), *args], capture_output=True, text=True,
                              env=e, timeout=60)

    def launchctl(self):
        return read_text(self.calls)

    def test_dry_run_changes_nothing(self):
        r = self.install("--idle", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("<string>com.claude-tools.save-clear-idle</string>", r.stdout)
        self.assertIn(os.path.join(ROOT, "bin", "save-clear-idle"), r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library")))
        self.assertEqual(self.launchctl(), "")

    def test_install_and_uninstall_with_custom_prefix(self):
        r = self.install("--idle", "--interval", "300", SAVE_CLEAR_LAUNCHD_PREFIX="org.example")
        self.assertEqual(r.returncode, 0, r.stderr)
        plist = os.path.join(self.home, "Library", "LaunchAgents", "org.example.save-clear-idle.plist")
        body = read_text(plist)
        self.assertIn("<integer>300</integer>", body)
        self.assertIn("bootstrap gui/", self.launchctl())
        if sys.platform == "darwin":
            self.assertEqual(subprocess.run(["plutil", "-lint", plist], capture_output=True).returncode, 0)
        r = self.install("--uninstall", SAVE_CLEAR_LAUNCHD_PREFIX="org.example")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(plist))
        self.assertIn("bootout gui/", self.launchctl())

    def test_waits_for_bootout_and_retries_bootstrap(self):
        r = self.install("--idle", FAKE_LOADED_PRINTS="2", FAKE_BOOTSTRAP_FAILS="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.launchctl().splitlines()
        self.assertEqual([c.split()[0] for c in calls],
                         ["bootout", "print", "print", "print", "bootstrap", "bootstrap"])
        r = self.install("--idle", FAKE_BOOTSTRAP_FAILS="9")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bootstrap failed", r.stderr)

    def test_job_gets_config_dir_and_an_error_log(self):
        cfg = os.path.join(self.t, "alt claude")
        r = self.install("--idle", "--dry-run", CLAUDE_CONFIG_DIR=cfg)
        self.assertIn(f"<key>CLAUDE_CONFIG_DIR</key><string>{cfg}</string>", r.stdout)
        self.assertIn(f"<key>StandardErrorPath</key><string>{os.path.join(self.state, 'idle-job.log')}</string>",
                      r.stdout)
        self.assertNotIn("CLAUDE_CONFIG_DIR", self.install("--idle", "--dry-run").stdout)
        r = self.install("--idle", os_name="Linux", CLAUDE_CONFIG_DIR=cfg)
        self.assertIn(f"CLAUDE_CONFIG_DIR='{cfg}' ", r.stdout)
        self.assertIn("2>>'" + os.path.join(self.state, "idle-job.log") + "'", r.stdout)
        self.assertTrue(os.path.isdir(self.state), "the log's folder exists before cron writes to it")

    def test_linux_rejects_intervals_cron_cannot_express(self):
        for bad in ("90", "3600", "7200", "2700", "420"):
            r = self.install("--idle", "--interval", bad, os_name="Linux")
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("multiple of 60", r.stderr)
        self.assertIn("*/5 * * * *", self.install("--idle", "--interval", "300", os_name="Linux").stdout)

    def test_linux_only_prints_a_cron_line(self):
        r = self.install("--idle", os_name="Linux")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("crontab -e", r.stdout)
        self.assertIn("*/2 * * * *", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library")))
        self.assertEqual(self.launchctl(), "")

    def test_bad_arguments(self):
        self.assertEqual(self.install().returncode, 2)
        self.assertEqual(self.install("--idle", "--interval", "5").returncode, 2)
        self.assertEqual(self.install("--bogus").returncode, 2)


PT_RESUME = "salvalimpa: retomando. Comece pelo ÚLTIMO assunto (onde paramos e o que está em aberto)."
# A command a user could plug in: logs the save-clear variables it got, prints HOOK_PRINT, exits HOOK_EXIT.
HOOK_SCRIPT = r"""
import json, os, sys
NAMES = ("SAVE_CLEAR_EVENT", "SAVE_CLEAR_SNAPSHOT", "SAVE_CLEAR_SESSION_ID", "SAVE_CLEAR_PREVIOUS_SESSION_ID",
         "SAVE_CLEAR_MODE", "SAVE_CLEAR_TARGET", "SAVE_CLEAR_PROJECT_DIR", "CLAUDE_PID")
with open(os.environ["HOOK_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({k: os.environ[k] for k in NAMES if k in os.environ}) + "\n")
sys.stdout.write(os.environ.get("HOOK_PRINT", "").replace("|", "\n"))
sys.exit(int(os.environ.get("HOOK_EXIT", "0")))
"""


class UserConfig(Base):
    """Options in ~/.config/save-clear/config.json (SAVE_CLEAR_CONFIG) and the commands users plug in."""

    def setUp(self):
        super().setUp()
        self.hook_log = os.path.join(self.t, "hook-log.jsonl")
        script = os.path.join(self.t, "hook script.py")  # a space in the path on purpose
        with open(script, "w", encoding="utf-8") as f:
            f.write(HOOK_SCRIPT)
        self.cmd = f'"{PY}" "{script}"'
        self.env["HOOK_LOG"] = self.hook_log

    def config(self, **values):
        with open(self.env["SAVE_CLEAR_CONFIG"], "w", encoding="utf-8") as f:
            json.dump(values, f, ensure_ascii=False)

    def hook_calls(self):
        if not os.path.exists(self.hook_log):
            return []
        with open(self.hook_log, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def test_config_file_is_read_and_env_wins(self):
        custom = os.path.join(self.t, "from-file")
        self.config(snapshot_dir=custom, language="Portuguese", extra_steps="Call plan_steps before clear_session.")
        r = self.run_py("bin/save-clear", ["dir"])
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], self.snaps, "the env var beats the config file")
        self.assertIn("language: Portuguese", lines)
        self.assertIn("Call plan_steps before clear_session.", r.stdout)
        self.env.pop("SAVE_CLEAR_SNAPSHOT_DIR")
        self.assertEqual(self.run_py("bin/save-clear", ["dir"]).stdout.splitlines()[0], custom)
        r = self.run_py("bin/save-clear", ["dir"], CLAUDE_PLUGIN_OPTION_LANGUAGE="German")
        self.assertIn("language: German", r.stdout, "a plugin option beats the config file")

    def test_dir_project_prints_snapshot_facts(self):
        plain = self.run_py("bin/save-clear", ["dir"]).stdout
        self.assertNotIn("snapshot_path:", plain, "plain `dir` output is unchanged")
        os.makedirs(self.snaps, exist_ok=True)
        old = os.path.join(self.snaps, "SESSION-SUMMARY-20260101-000000-a.md")
        other = os.path.join(self.snaps, "SESSION-SUMMARY-20260102-000000-b.md")
        with open(old, "w") as f:
            f.write("---\nsession_id: x\nproject: my-proj\n---\n# s\n")
        with open(other, "w") as f:
            f.write("---\nsession_id: y\nproject: other\n---\n# s\n")
        r = self.run_py("bin/save-clear", ["dir", "--project", "my-proj"], CLAUDE_CODE_SESSION_ID=SID_A,
                        CLAUDE_PROJECT_DIR=self.proj)
        out = r.stdout
        self.assertEqual(out.splitlines()[0], self.snaps)
        self.assertRegex(out, r"snapshot_path: .*SESSION-SUMMARY-\d{8}-\d{6}-my-proj\.md")
        self.assertIn(f"session_id: {SID_A}", out)
        self.assertIn(f"newest of project my-proj; the snapshot that opened this session wins): {old}", out)
        self.assertNotIn("git:", out, "the test project is not a git repo")
        r = self.run_py("bin/save-clear", ["dir", "--project", "new-one"])
        self.assertIn("): null", r.stdout)

    def py(self, code, *args):
        """Run `code` with lib/ and bin/save-clear-idle importable, in this test's environment.
        `args` reach the code as ARGS (a JSON list): the idle script parses sys.argv when imported."""
        pre = ("import importlib.machinery, importlib.util, json, os, sys\n"
               "ARGS = json.loads(os.environ['TEST_ARGS'])\n"
               f"sys.path.insert(0, {os.path.join(ROOT, 'lib')!r})\n"
               f"ld = importlib.machinery.SourceFileLoader('idle', {os.path.join(ROOT, 'bin', 'save-clear-idle')!r})\n"
               "idle = importlib.util.module_from_spec(importlib.util.spec_from_loader('idle', ld))\n"
               "ld.exec_module(idle)\n"
               "import common\n")
        r = subprocess.run([PY, "-c", pre + code], capture_output=True, text=True, encoding="utf-8",
                           cwd=self.proj, env=dict(self.env, TEST_ARGS=json.dumps(args)), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_number_zero_and_false_in_the_file_are_values(self):
        self.config(context_cap_tokens=0, idle_minutes=0, publish_link=False)
        out = self.py("print(common.setting('context_cap_tokens', '150000'), common.setting('idle_minutes', '50'),"
                      " common.setting('publish_link', 'x'))")
        self.assertEqual(out, "0 0 false", "0 = off must not fall back to the default")

    def test_saved_plugin_option_wins_over_env_var_in_bash(self):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "config.json"), "w") as f:
            json.dump({"language": "from-plugin-option"}, f)
        out = self.py("print(common.setting('language'))")
        env_out = subprocess.run([PY, "-c", f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'lib')!r}); "
                                  "import common; print(common.setting('language'))"], capture_output=True, text=True,
                                 env=dict(self.env, SAVE_CLEAR_LANGUAGE="from-env"), timeout=60).stdout.strip()
        self.assertEqual((out, env_out), ("from-plugin-option", "from-plugin-option"))

    def test_image_and_text_starting_with_lt_are_the_users_messages(self):
        tp = os.path.join(self.t, "t.jsonl")
        img = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}]
        with open(tp, "w", encoding="utf-8") as f:
            for c in (img, "<3 thanks", "<task-notification>done</task-notification>",
                      "<command-name>/model</command-name>", "<system-reminder>x</system-reminder>"):
                f.write(json.dumps({"type": "user", "timestamp": iso(5), "message": {"role": "user", "content": c}}) + "\n")
        out = self.py("print(json.dumps(common.user_messages_since(ARGS[0], 0)))", tp)
        self.assertEqual(json.loads(out), ["[image]", "<3 thanks"])

    def test_queued_message_made_of_blocks_does_not_crash(self):
        tp = os.path.join(self.t, "t.jsonl")
        prompt = [{"type": "text", "text": "look at this"}, {"type": "image", "source": {"type": "base64", "data": "AAAA"}}]
        with open(tp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": iso(5),
                                "message": {"content": [{"type": "text", "text": "x" * 900}]}}) + "\n")
            f.write(json.dumps({"type": "attachment", "timestamp": iso(6),
                                "attachment": {"type": "queued_command", "prompt": prompt}}) + "\n")
        out = self.py("print(json.dumps(common.user_messages_since(ARGS[0], 0)))", tp)
        self.assertEqual(json.loads(out), ["look at this"])
        self.assertEqual(self.py("print(common.reply_chars(ARGS[0]))", tp), "0", "it starts a new turn")

    def test_short_custom_resume_message_does_not_hide_the_users_own_words(self):
        self.config(resume_message="go on")
        tp = os.path.join(self.t, "t.jsonl")
        with open(tp, "w", encoding="utf-8") as f:
            for txt in ("go on", "go on with the refactor, please"):
                f.write(json.dumps({"type": "user", "timestamp": iso(5), "message": {"role": "user", "content": txt}}) + "\n")
        out = self.py("print(json.dumps(common.user_messages_since(ARGS[0], 0)))", tp)
        self.assertEqual(json.loads(out), ["go on with the refactor, please"])
        out = self.py("print(common.is_resume_text('go on'), common.is_resume_text('  go   on '),"
                      " common.is_resume_text(ARGS[0][:30] + ' extra'))", RESUME_MSG)
        self.assertEqual(out, "True True True", "the exact custom text and the default's start still count")

    def test_idle_finds_a_custom_resume_message_with_quotes(self):
        custom = 'Say "resumed" then go on'
        self.config(resume_message=custom)
        lines = [json.dumps({"type": "user", "message": {"role": "user", "content": custom}}),
                 json.dumps({"type": "user", "message": {"role": "user", "content": custom + " and more"}})]
        out = self.py("c = common.resume_msg(); print([idle.is_resume_request(l, c) for l in ARGS])", *lines)
        self.assertEqual(out, "[True, False]")

    def test_extra_steps_from_a_file_and_bad_config(self):
        steps = os.path.join(self.t, "steps.md")
        with open(steps, "w", encoding="utf-8") as f:
            f.write("1. Passo próprio do usuário\n2. Outro passo\n")
        self.config(extra_steps=steps)
        r = self.run_py("bin/save-clear", ["dir"])
        self.assertIn("extra steps", r.stdout)
        self.assertIn("2. Outro passo", r.stdout)
        with open(self.env["SAVE_CLEAR_CONFIG"], "w") as f:
            f.write("{not json")
        r = self.run_py("bin/save-clear", ["dir"])
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("extra steps", r.stdout)

    def test_on_save_output_is_appended_once(self):
        self.config(on_save_command=self.cmd)
        snap = self.snapshot()
        r = self.arm(snap, HOOK_PRINT="## Open pages (restart first)|- /tmp/page.html")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("on_save_command: added 2 line(s)", r.stdout)
        self.assertIn("auto-resume armed", r.stdout)
        with open(snap, encoding="utf-8") as f:
            body = f.read()
        self.assertIn("we were testing\n\n## Open pages (restart first)\n- /tmp/page.html\n", body)
        [call] = self.hook_calls()
        self.assertEqual((call["SAVE_CLEAR_EVENT"], call["SAVE_CLEAR_SNAPSHOT"], call["SAVE_CLEAR_SESSION_ID"]),
                         ("save", snap, SID_A))
        self.assertEqual(call["CLAUDE_PID"], "4242", "the script can find the session's own processes")
        self.arm(snap, HOOK_PRINT="## Open pages (restart first)|- /tmp/page.html")
        with open(snap, encoding="utf-8") as f:
            self.assertEqual(f.read().count("## Open pages"), 1, "not appended twice")

    def test_failing_on_save_never_blocks_the_arm(self):
        self.config(on_save_command=self.cmd)
        snap = self.snapshot()
        r = self.arm(snap, HOOK_PRINT="half output", HOOK_EXIT="3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exited 3", r.stdout)
        with open(snap, encoding="utf-8") as f:
            self.assertNotIn("half output", f.read())
        self.config(on_save_command=os.path.join(self.t, "missing-program"))
        r = self.arm(snap)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("failed to run", r.stdout)
        self.assertIn("auto-resume armed", r.stdout)

    def test_on_resume_output_and_language_reach_the_new_session(self):
        self.config(on_resume_command=self.cmd, language="Portuguese")
        snap = self.snapshot()
        self.arm(snap)
        out = self.start(CLAUDE_PID=4242, HOOK_PRINT="Run the page poll again in the background.")
        ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Write your replies in Portuguese.", ctx)
        self.assertNotIn("the language the user writes in", ctx)
        self.assertIn("Run the page poll again in the background.", ctx)
        self.assertLess(ctx.index("page poll again"), ctx.index("we were testing"), "before the summary")
        [call] = self.hook_calls()
        self.assertEqual((call["SAVE_CLEAR_EVENT"], call["SAVE_CLEAR_SNAPSHOT"], call["SAVE_CLEAR_SESSION_ID"],
                          call["SAVE_CLEAR_PREVIOUS_SESSION_ID"]), ("resume", snap, SID_NEW, SID_A))

    def test_without_language_the_reply_follows_the_user(self):
        snap = self.snapshot()
        self.arm(snap)
        out = self.start(CLAUDE_PID=4242)
        ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Write your replies in the language the user writes in", ctx)
        self.assertNotIn("Write your replies in Portuguese", ctx)

    def test_failing_on_resume_still_delivers_the_summary(self):
        self.config(on_resume_command=self.cmd)
        self.arm(self.snapshot())
        out = self.start(CLAUDE_PID=4242, HOOK_PRINT="should not show", HOOK_EXIT="1")
        ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("we were testing", ctx)
        self.assertNotIn("should not show", ctx)

    def test_custom_resume_message_is_not_a_user_message(self):
        self.config(resume_message=PT_RESUME)
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as f:
            json.dump({"session_id": SID_A, "mode": "manual-test", "target": "", "key": SID_A,
                       "ts": int(time.time() * 1000)}, f)
        tp = os.path.join(self.proj, "t.jsonl")
        with open(tp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "user", "timestamp": iso(1),
                                "message": {"role": "user", "content": PT_RESUME}}) + "\n")
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp})
        self.assertNotIn('"block"', r.stdout, "the resume request does not hold the clear")

    def test_relay_sends_the_custom_resume_message(self):
        self.config(resume_message=PT_RESUME)
        self.run_py("bin/save-clear-relay", ["setup", RELAY_ID])
        self.run_py("bin/save-clear-relay", ["request"], CLAUDE_CODE_HOST_SESSION_ID=APP)
        d = os.path.join(self.state, "relay-inbox")
        [name] = [n for n in os.listdir(d) if n.endswith(".json")]
        with open(os.path.join(d, name), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["message"], PT_RESUME)

    def test_pre_clear_runs_before_clear_session_goes_through(self):
        self.config(pre_clear_command=self.cmd)
        hook = {"tool_input": {"session_id": "self"}, "session_id": SID_A,
                "transcript_path": os.path.join(self.proj, "none.jsonl")}
        r = self.run_py("hooks/clear_guard.py", stdin=hook, CLAUDE_CODE_HOST_SESSION_ID=APP, HOOK_PRINT="noise")
        self.assertEqual(r.stdout, "", "the command's output never reaches the hook output")
        [call] = self.hook_calls()
        self.assertEqual((call["SAVE_CLEAR_EVENT"], call["SAVE_CLEAR_MODE"], call["SAVE_CLEAR_TARGET"],
                          call["SAVE_CLEAR_SESSION_ID"]), ("pre_clear", "app", APP, SID_A))

    def test_pre_clear_not_run_when_the_clear_is_held(self):
        self.config(pre_clear_command=self.cmd)
        tp = os.path.join(self.proj, "t.jsonl")
        skill = "Base directory for this skill: /x/plugins/save-clear/skills/save-clear\n..."
        with open(tp, "w") as f:
            for e in ({"type": "user", "timestamp": iso(-60), "message": {"role": "user", "content": skill}},
                      {"type": "user", "timestamp": iso(-30), "message": {"role": "user", "content": "wait, X"}}):
                f.write(json.dumps(e) + "\n")
        r = self.run_py("hooks/clear_guard.py", stdin={"tool_input": {"session_id": "self"}, "transcript_path": tp})
        self.assertIn("deny", r.stdout)
        self.assertEqual(self.hook_calls(), [])


class NotifySuccess(Base):
    """notify_success: on (default) sends success and failure notices; off sends only failures."""

    def notices(self, value):
        out = os.path.join(self.t, "notices.txt")
        if os.path.exists(out):
            os.remove(out)
        script = os.path.join(self.t, "notify.py")
        with open(script, "w") as f:
            f.write(f"import sys\nopen({out!r}, 'a').write(sys.argv[1] + '\\n')\n")
        with open(self.env["SAVE_CLEAR_CONFIG"], "w") as f:
            json.dump({"notify_command": f"{PY} {script}", "notify_success": value}, f)
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from common import notify; "
                "notify('ok', success=True); notify('failed')")
        e = dict(self.env)
        subprocess.run([PY, "-c", code, os.path.join(ROOT, "lib")], env=e, cwd=self.proj, timeout=60, check=True)
        return open(out).read().split() if os.path.exists(out) else []

    def test_default_sends_both(self):
        for value in (None, "", "on", "typo"):
            self.assertEqual(self.notices(value), ["ok", "failed"], value)

    def test_off_sends_only_failures(self):
        for value in ("off", "false", "no", "0", "OFF"):
            self.assertEqual(self.notices(value), ["failed"], value)


class KillBackgroundTasks(Base):
    """kill_background_tasks: off (default) changes nothing; on asks Claude to stop this session's tasks."""
    LINE = "kill_background_tasks: on"

    def setUp(self):
        super().setUp()
        home = os.path.join(self.t, "home")  # nothing here may reach the real home folder
        os.makedirs(home)
        self.env.update(HOME=home, USERPROFILE=home)

    def write_cfg(self, value):
        with open(self.env["SAVE_CLEAR_CONFIG"], "w") as f:
            json.dump({"kill_background_tasks": value}, f)

    def write_flag(self, **extra):
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        f = {"session_id": SID_A, "mode": "manual-test", "target": "", "key": SID_A, "ts": int(time.time() * 1000)}
        f.update(extra)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as fh:
            json.dump(f, fh)

    def stop(self, **env):
        return self.run_py("hooks/stop.py", stdin={"session_id": SID_A}, **env)

    def test_dir_prints_nothing_new_when_absent_null_or_off(self):
        base = self.run_py("bin/save-clear", ["dir"])
        self.assertEqual(base.returncode, 0, base.stderr)
        self.assertNotIn("kill_background_tasks", base.stdout)
        for value in (None, "", "off", False):
            self.write_cfg(value)
            r = self.run_py("bin/save-clear", ["dir"])
            self.assertEqual((r.returncode, r.stdout), (0, base.stdout), value)

    def test_dir_prints_the_instruction_when_on(self):
        for env, cfg in (({"SAVE_CLEAR_KILL_BACKGROUND_TASKS": "on"}, None),
                         ({"CLAUDE_PLUGIN_OPTION_KILL_BACKGROUND_TASKS": "true"}, None), ({}, "on"), ({}, True)):
            if cfg is not None:
                self.write_cfg(cfg)
            r = self.run_py("bin/save-clear", ["dir"], **env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(self.LINE, r.stdout, (env, cfg))
            self.assertIn("TaskStop", r.stdout)
            self.assertIn("## Stopped background tasks", r.stdout)
            self.assertIn("Never stop anything this session did not start", r.stdout)

    def test_bad_values_are_off_and_never_crash(self):
        for value in ("maybe", 5, ["on"], {"x": 1}):
            self.write_cfg(value)
            r = self.run_py("bin/save-clear", ["dir"])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn(self.LINE, r.stdout, value)
            self.write_flag(busy_rearm=True)
            r = self.stop()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn('"decision": "block"', r.stdout, value)
        with open(self.env["SAVE_CLEAR_CONFIG"], "w") as f:
            f.write("{not json")
        self.assertEqual(self.run_py("bin/save-clear", ["dir"]).returncode, 0)

    def test_app_mode_reminder_only_when_on(self):
        env = dict(CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="claude-desktop")
        self.assertNotIn(self.LINE, self.run_py("bin/save-clear", ["arm-clear"], **env).stdout)
        r = self.run_py("bin/save-clear", ["arm-clear"], SAVE_CLEAR_KILL_BACKGROUND_TASKS="on", **env)
        self.assertIn("mode=app", r.stdout)
        self.assertIn(self.LINE, r.stdout)
        self.assertIn("before calling clear_session", r.stdout)

    def test_manual_mode_has_no_reminder(self):
        # The user types /clear; nothing waits for the session to be idle, so nothing to stop.
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli",
                        TERM_PROGRAM="Apple_Terminal", CLAUDE_PID=os.getpid(), SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        self.assertIn("mode=manual", r.stdout)
        self.assertNotIn(self.LINE, r.stdout)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_armed_terminal_clear_reminds_before_ending_the_turn(self):
        env = dict(CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_JOB_DIR=os.path.join(self.t, "jobs", "j1"),
                   CLAUDE_CODE_ENTRYPOINT="cli")
        off = self.run_py("bin/save-clear", ["arm-clear"], **env)
        self.assertIn("mode=bg", off.stdout)
        self.assertNotIn(self.LINE, off.stdout)
        on = self.run_py("bin/save-clear", ["arm-clear"], SAVE_CLEAR_KILL_BACKGROUND_TASKS="on", **env).stdout
        self.assertIn(self.LINE, on)
        self.assertLess(on.index(self.LINE), on.index("end the turn now"))

    def test_stop_hook_unchanged_when_off(self):
        self.write_flag(busy_rearm=True)
        r = self.stop()
        self.assertNotIn('"decision": "block"', r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "consumed as today")

    def test_stop_hook_asks_once_after_a_busy_rearm(self):
        self.write_flag(busy_rearm=True)
        r = self.stop(SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("TaskStop", out["reason"])
        self.assertIn("## Stopped background tasks", out["reason"])
        with open(self.flag_path(f"clear/{SID_A}.json")) as f:
            self.assertTrue(json.load(f)["bg_asked"], "flag kept, marked as asked")
        r = self.stop(SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        self.assertNotIn('"decision": "block"', r.stdout, "asked only once")
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))

    def test_stop_hook_does_not_ask_without_a_busy_rearm(self):
        self.write_flag()
        r = self.stop(SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        self.assertNotIn('"decision": "block"', r.stdout)

    def test_user_message_still_comes_first(self):
        self.write_flag(busy_rearm=True)
        tp = os.path.join(self.proj, "t.jsonl")
        with open(tp, "w") as f:
            f.write(json.dumps({"type": "user", "timestamp": iso(1),
                                "message": {"role": "user", "content": "one more thing"}}) + "\n")
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp},
                        SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        reason = json.loads(r.stdout)["reason"]
        self.assertIn("one more thing", reason)
        self.assertNotIn("TaskStop", reason)

    def test_message_rearm_drops_the_busy_marker(self):
        # The helper saw "busy" because the user typed after the save; Claude answers and re-arms.
        self.write_flag(busy_rearm=True)
        self.assertEqual(self.run_py("bin/save-clear", ["rearm", SID_A]).returncode, 0)
        with open(self.flag_path(f"clear/{SID_A}.json")) as f:
            self.assertNotIn("busy_rearm", json.load(f))
        r = self.stop(SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        self.assertNotIn('"decision": "block"', r.stdout, "no request to stop tasks after a message round")

    def test_stop_hook_names_this_sessions_snapshot(self):
        snap = self.snapshot()
        self.arm(snap)
        self.write_flag(busy_rearm=True)
        reason = json.loads(self.stop(SAVE_CLEAR_KILL_BACKGROUND_TASKS="on").stdout)["reason"]
        self.assertIn(f"Then add to the snapshot {snap} a section", reason)

    def test_resume_ignores_a_none_section_and_accepts_a_suffix(self):
        cases = {"## Stopped background tasks\nnone\n": False,
                 "## Stopped background tasks\n- None.\n\n## Next\nx\n": False,
                 "## Stopped background tasks (none)\n": False,
                 "## Stopped background tasks\n": False,
                 "## Stopped background tasks (2)\n- b1x2: tail -f app.log\n": True,
                 "## Stopped background tasks:\n- b1x2: tail -f app.log (restart)\n## Next\n": True}
        for body, named in cases.items():
            self.arm(self.snapshot("# Session\n## Last topic\nx\n" + body))
            ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertEqual("stopped background tasks before the /clear" in ctx, named, body)

    def test_resume_names_the_stopped_tasks_only_if_listed(self):
        plain = self.snapshot()
        self.arm(plain)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("stopped background tasks", ctx)
        snap = self.snapshot("# Session\n## Last topic\nx\n## Stopped background tasks\n- b1x2: tail -f app.log (restart)\n")
        self.arm(snap)
        ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("stopped background tasks before the /clear", ctx)
        self.assertIn("tail -f app.log", ctx)


def turn_end(pending, offset_s=0):
    """The record Claude Code writes when a turn ends (2.1.322), with background subagents still running."""
    e = {"type": "system", "subtype": "turn_duration", "durationMs": 1000, "timestamp": iso(offset_s)}
    if pending:
        e["pendingBackgroundAgentCount"] = pending
    return e


def notification(task_id, summary, offset_s=1, status="completed"):
    return {"type": "user", "timestamp": iso(offset_s), "message": {"role": "user", "content": (
        f"<task-notification>\n<task-id>{task_id}</task-id>\n<tool-use-id>toolu_x</tool-use-id>\n"
        f"<status>{status}</status>\n<summary>{summary}</summary>\n</task-notification>")}}


class Subagents(Base):
    """Background subagents survive a terminal /clear: they never hold it, are never stopped, and the new
    conversation is told how to read their results (seen on 12/11/2026: subagents stopped mid-work, results
    lost). The desktop app is different: see AppClearWaitsForSubagents."""
    PANE_PID = 4242

    def setUp(self):
        super().setUp()
        home = os.path.join(self.t, "home")
        os.makedirs(home)
        self.env.update(HOME=home, USERPROFILE=home)

    def transcript(self, *entries):
        p = os.path.join(self.proj, "t.jsonl")
        with open(p, "w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return p

    def write_flag(self, **extra):
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        f = {"session_id": SID_A, "mode": "manual-test", "target": "", "key": SID_A,
             "ts": int(time.time() * 1000) - 5000}
        f.update(extra)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as fh:
            json.dump(f, fh)
        return f

    def read_flag(self):
        with open(self.flag_path(f"clear/{SID_A}.json")) as f:
            return json.load(f)

    def stop(self, tp, **env):
        return self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp}, **env)

    def common(self, expr):
        code = f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'lib')!r}); import common; print({expr})"
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_turn_over_comes_from_the_last_turn_end(self):
        user = {"type": "user", "timestamp": iso(), "message": {"role": "user", "content": "hi"}}
        cases = [((user, turn_end(2)), "(True, 2)"), ((user, turn_end(0)), "(True, 0)"), ((turn_end(2), user), "(False, 0)"),
                 ((turn_end(3), {"type": "attachment", "timestamp": iso()}), "(True, 3)"),
                 ((turn_end(1), dict(user, isSidechain=True)), "(True, 1)"), ((), "(False, 0)")]
        for entries, want in cases:
            tp = self.transcript(*entries)
            self.assertEqual(self.common(f"common.turn_over({tp!r})"), want, entries)

    def test_reports_keep_only_subagents_after_the_save(self):
        tp = self.transcript(notification("aold", 'Agent "old one" completed', offset_s=-120),
                             notification("b123", 'Background command "sleep 5" completed'),
                             notification("a456", 'Agent "fix the bug" completed'),
                             notification("a789", 'Agent "vision" was stopped', status="killed"))
        since = int(time.time() * 1000) - 60000
        out = self.common(f"[r[0] + ':' + r[1] for r in common.subagent_reports_since({tp!r}, {since})]")
        self.assertEqual(out, "['a456:completed', 'a789:killed']")

    def test_prompt_is_the_input_box_not_the_command_menu(self):
        # Seen live (2.1.322): after typing /clear, the menu under the box marks its item with the same sign.
        b = "\x1b[38;5;244m" + "\u2500" * 40
        screen = "\n".join(["\u276f old message in the history", b, "\u276f /clear", b,
                             "  \u276f /clear        Start a new session with empty context",
                             "    /save-clear:save-clear   (save-clear) End-of-session ritual"])
        self.assertEqual(self.common(f"common.prompt_block({screen!r}) + '|' + str(common.prompt_is({screen!r}, '/clear'))"),
                         "/clear|True")
        self.assertEqual(self.common("common.prompt_block('\\x1b[0m\\n\u276f draft\\n')"), "draft", "old layout")

    def test_stop_tasks_instruction_never_includes_subagents(self):
        self.assertIn("Never stop a subagent", self.common("common.stop_tasks_instruction('Now,')"))

    def run_helper(self, *entries, **flag_extra):
        fake = os.path.join(self.t, "fake_claude.sh")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\necho '" + json.dumps([{"kind": "interactive", "pid": self.PANE_PID, "sessionId": SID_A,
                                                       "status": "busy", "cwd": self.proj}]) + "'\n")
        os.chmod(fake, 0o755)
        tp = self.transcript(*entries)
        flag = {"session_id": SID_A, "mode": "tmux", "target": "%7", "key": SID_A,
                "ts": int(time.time() * 1000) - 60000}
        flag.update(flag_extra)
        r = self.run_py("bin/save-clear-send", ["tmux", "%7", SID_A, json.dumps(flag), tp], SAVE_CLEAR_CLAUDE=fake,
                        FAKE_TMUX_PANES=f"{self.PANE_PID} %7", SAVE_CLEAR_START_DELAY="0", SAVE_CLEAR_MAX_WAIT="30",
                        SAVE_CLEAR_DRY_RUN="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.flag_path("save-clear.log")) as fh:
            return fh.read()

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_helper_clears_at_once_while_subagents_run(self):
        user = {"type": "user", "timestamp": iso(-120), "message": {"role": "user", "content": "go"}}
        log = self.run_helper(user, turn_end(2, -110))
        self.assertIn("background work still running (2 subagent(s)): it survives the /clear", log)
        self.assertIn("would type ('-l', '/clear')", log)
        self.assertNotIn("re-armed", log)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_turn_starting_before_enter_erases_the_typed_clear(self):
        # A subagent's result starts a turn between typing /clear and pressing Enter: the helper must
        # not press Enter into that turn; it erases /clear and re-arms.
        fake = os.path.join(self.t, "fake_claude.py")
        idle = json.dumps([{"kind": "interactive", "pid": self.PANE_PID, "sessionId": SID_A, "status": "idle"}])
        with open(fake, "w") as f:
            f.write(f"#!{PY}\nimport os\nc = os.path.join({self.t!r}, 'agent-calls')\n"
                    "n = (len(open(c).read()) if os.path.exists(c) else 0) + 1\nopen(c, 'a').write('x')\n"
                    f"print({idle!r} if n <= 2 else {idle!r}.replace('idle', 'busy'))\n")
        os.chmod(fake, 0o755)
        tp = self.transcript(notification("a456", 'Agent "fix" completed', offset_s=-120))
        flag = {"session_id": SID_A, "mode": "tmux", "target": "%7", "key": SID_A, "ts": int(time.time() * 1000) - 60000}
        r = self.run_py("bin/save-clear-send", ["tmux", "%7", SID_A, json.dumps(flag), tp], SAVE_CLEAR_CLAUDE=fake,
                        FAKE_TMUX_PANES=f"{self.PANE_PID} %7", SAVE_CLEAR_START_DELAY="0", SAVE_CLEAR_MAX_WAIT="30")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.t, "tmux-calls.jsonl")) as fh:
            keys = [a for a in (json.loads(l) for l in fh) if a and a[0] == "send-keys"]
        flat = [k for a in keys for k in a]
        self.assertIn("/clear", flat)
        self.assertIn("BSpace", flat)
        self.assertNotIn("Enter", flat, "Enter never pressed into the running turn")
        with open(os.path.join(self.t, "draft.txt")) as fh:
            self.assertEqual(fh.read(), "", "the typed /clear was erased")
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "re-armed for the next end of turn")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_helper_asks_to_record_a_result_that_came_after_the_save(self):
        # Seen live: the result's turn ran while the helper held the flag, so no Stop hook caught it.
        user = {"type": "user", "timestamp": iso(-120), "message": {"role": "user", "content": "go"}}
        log = self.run_helper(user, turn_end(1, -110), notification("a883", 'Agent "fetch title" completed', offset_s=-5),
                              turn_end(0, -3))
        self.assertIn("subagent result after the save (a883)", log)
        self.assertIn("rearm " + SID_A + " --subagents", log)
        self.assertNotIn("would type ('-l', '/clear')", log)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_helper_clears_while_only_a_background_command_runs(self):
        # Seen live: a subagent put its work in a background shell and reported early; no subagent is
        # pending, but the shell keeps the session "busy" after the turn ended.
        user = {"type": "user", "timestamp": iso(-120), "message": {"role": "user", "content": "go"}}
        log = self.run_helper(user, turn_end(0, -110))
        self.assertIn("would type ('-l', '/clear')", log)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_helper_never_types_into_an_open_permission_prompt(self):
        # Seen live: a background subagent's permission prompt makes the session "waiting"; typing
        # would answer it. The turn's end record says the turn is over, which must not override that.
        fake = os.path.join(self.t, "fake_claude.sh")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\necho '" + json.dumps([{"kind": "interactive", "pid": self.PANE_PID, "sessionId": SID_A,
                                                       "status": "waiting"}]) + "'\n")
        os.chmod(fake, 0o755)
        tp = self.transcript({"type": "user", "timestamp": iso(-120), "message": {"role": "user", "content": "go"}},
                             turn_end(1, -110))
        flag = {"session_id": SID_A, "mode": "tmux", "target": "%7", "key": SID_A, "ts": int(time.time() * 1000) - 60000}
        r = self.run_py("bin/save-clear-send", ["tmux", "%7", SID_A, json.dumps(flag), tp], SAVE_CLEAR_CLAUDE=fake,
                        FAKE_TMUX_PANES=f"{self.PANE_PID} %7", SAVE_CLEAR_START_DELAY="0", SAVE_CLEAR_MAX_WAIT="3",
                        SAVE_CLEAR_DRY_RUN="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.flag_path("save-clear.log")) as fh:
            log = fh.read()
        self.assertIn("a permission prompt or question is open", log)
        self.assertNotIn("would type", log)
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "re-armed after the wait")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_helper_still_waits_when_really_busy(self):
        # Busy with no subagent pending (a turn is running): nothing typed, re-armed as busy.
        log = self.run_helper({"type": "user", "timestamp": iso(-120), "message": {"role": "user", "content": "go"}})
        self.assertNotIn("would type", log)
        self.assertIn("re-armed (the session went back to work", log)
        self.assertTrue(self.read_flag().get("busy_rearm"))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_helper_re_arms_only_once(self):
        # 0.19.0: the second time the session is found busy, the helper gives up (it used to re-arm 5 times).
        log = self.run_helper({"type": "user", "timestamp": iso(-120), "message": {"role": "user", "content": "go"}},
                              rearms=1)
        self.assertIn("gave up (the session went back to work", log)
        self.assertIn("no loop", log)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "not re-armed a second time")

    def test_stop_hook_asks_to_record_a_result_after_the_save(self):
        self.write_flag(busy_rearm=True)
        tp = self.transcript(turn_end(1, -3), notification("a456", 'Agent "fix the bug" completed'))
        out = json.loads(self.stop(tp, SAVE_CLEAR_KILL_BACKGROUND_TASKS="on").stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("a456", out["reason"])
        self.assertIn("## After the save", out["reason"])
        self.assertIn(f"rearm {SID_A} --subagents", out["reason"])
        self.assertNotIn("TaskStop", out["reason"])
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "flag kept")

    def test_rearm_for_subagents_keeps_the_users_rounds(self):
        self.write_flag(deltas=2)
        r = self.run_py("bin/save-clear", ["rearm", SID_A, "--subagents"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("subagent results", r.stdout)
        f = self.read_flag()
        self.assertEqual((f.get("deltas"), f.get("agent_rounds")), (2, 1))
        tp = self.transcript(notification("a456", 'Agent "fix the bug" completed', offset_s=-30))
        out = self.stop(tp).stdout
        self.assertNotIn('"decision": "block"', out, "a result recorded before the re-arm is not asked again")

    def test_background_command_results_do_not_block(self):
        self.write_flag()
        tp = self.transcript(notification("b123", 'Background command "sleep 5" completed'))
        self.assertNotIn('"decision": "block"', self.stop(tp).stdout)

    def test_user_message_round_also_names_subagent_results(self):
        self.write_flag()
        tp = self.transcript(notification("a456", 'Agent "fix the bug" completed'),
                             {"type": "user", "timestamp": iso(2), "message": {"role": "user", "content": "status?"}})
        reason = json.loads(self.stop(tp).stdout)["reason"]
        self.assertIn("status?", reason)
        self.assertIn("a456", reason)

    def test_resume_names_running_subagents_only_if_listed(self):
        for body, named in (("## Running subagents\nnone\n", False), ("", False),
                            ("## Running subagents\n- a4be7f19: vision, worktree ~/wt/v, brief /tmp/b.md\n", True)):
            self.arm(self.snapshot("# Session\n## Last topic\nx\n" + body))
            ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertEqual("each result arrives in THIS conversation as a task notification" in ctx, named, body)

    def test_resume_names_open_requests_only_if_listed(self):
        cfg = os.path.join(self.t, "cfg")
        os.makedirs(os.path.join(cfg, "projects", "p"))
        with open(os.path.join(cfg, "projects", "p", SID_A + ".jsonl"), "w") as f:  # a request needs its message
            f.write(json.dumps({"type": "user", "uuid": "0000000a-0000", "timestamp": "2026-03-04T12:00:00.000Z",
                                "message": {"content": "pro rata in the calculator"}}) + "\n")
        for body, named in (("## Requests not done yet\nnone\n", False), ("", False),
                            ('## Requests not done yet\n- "pro rata in the calculator" | 2026-03-04 | u-0000000a | not started\n', True)):
            self.arm(self.snapshot("# Session\n## Last topic\nx\n" + body), CLAUDE_CONFIG_DIR=cfg)
            ctx = json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertEqual("The user asked for things that are not done yet" in ctx, named, body)

    def ctx_for(self, body):
        self.arm(self.snapshot("# Session\n## Last topic\nx\n" + body))
        return json.loads(self.start(CLAUDE_PID=4242).stdout)["hookSpecificOutput"]["additionalContext"]

    def test_resume_shows_answers_given_during_the_save(self):
        marker = "wiped those answers from the screen"
        ctx = self.ctx_for("## Answers given during the save\n- User: 1\n  Answer: option 1 chosen\n")
        self.assertIn(marker, ctx)
        self.assertIn("erased from the screen by the /clear", ctx)
        for body in ("", "## Answers given during the save\nnone\n"):
            self.assertNotIn(marker, self.ctx_for(body), body)
            self.assertNotIn("may hold answers", self.ctx_for(body), body)

    def test_resume_after_the_save_section_asks_to_show_user_answers(self):
        ctx = self.ctx_for("## After the save\n- User: also rename it. Answer: done\n")
        self.assertIn("may hold answers to messages the user sent during the save", ctx)
        self.assertNotIn("may hold answers", self.ctx_for("## After the save\nnone\n"))

    def test_resume_first_turn_has_no_question_dialog(self):
        ctx = self.ctx_for("")
        self.assertIn("NO AskUserQuestion", ctx)
        self.assertIn("do not ask it now", ctx.lower())


class AppClearWaitsForSubagents(Base):
    """Desktop app: clear_session ends the session's process, so a background subagent still at work dies
    with it (seen on 22/11/2026, Claude Code 2.1.330: four subagents stopped mid-work, results lost). The
    clear waits for them; the next session is told about any that a clear cut off anyway."""

    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.t, "cfg")
        self.projdir = os.path.join(self.cfg, "projects", "-tmp-project")
        os.makedirs(self.projdir)
        # This session's process started 10 minutes ago.
        self.sessions = os.path.join(self.t, "app-sessions")
        os.makedirs(self.sessions)
        self.env.update(CLAUDE_CONFIG_DIR=self.cfg, SAVE_CLEAR_APP_SESSIONS=self.sessions,
                        SAVE_CLEAR_PROCESS_START_MS=str(int(time.time() * 1000) - 600000))

    def app_row(self, **fields):
        """The desktop app's JSON for this app session (APP)."""
        row = {"sessionId": APP, "cliSessionId": SID_A, "isArchived": False}
        row.update(fields)
        with open(os.path.join(self.sessions, APP + ".json"), "w") as f:
            json.dump(row, f)

    def transcript(self, sid, *entries):
        tp = os.path.join(self.projdir, sid + ".jsonl")
        with open(tp, "w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return tp

    def add(self, tp, *entries):
        with open(tp, "a") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def agent(self, aid, sid=SID_A, age_s=0, **meta):
        """Claude Code's files for one subagent: agent-<id>.meta.json and agent-<id>.jsonl, last written age_s ago."""
        d = os.path.join(self.projdir, sid, "subagents")
        os.makedirs(d, exist_ok=True)
        m = {"agentType": "general-purpose", "description": f"job {aid}", "requestShape": "background"}
        m.update(meta)
        t = time.time() - age_s
        for name, body in ((f"agent-{aid}.meta.json", json.dumps(m)), (f"agent-{aid}.jsonl", "{}\n")):
            p = os.path.join(d, name)
            with open(p, "w") as f:
                f.write(body)
            os.utime(p, (t, t))

    def guard(self, tp, sid=SID_A, **env):
        r = self.run_py("hooks/clear_guard.py", stdin={"tool_input": {"session_id": "self"}, "transcript_path": tp,
                                                       "session_id": sid}, **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def stop(self, tp, sid=SID_A):
        return self.run_py("hooks/stop.py", stdin={"session_id": sid, "transcript_path": tp}).stdout.strip()

    def held(self, sid=SID_A):
        return os.path.exists(os.path.join(self.state, "app-wait", sid + ".json"))

    def test_guard_holds_while_a_subagent_runs_then_lets_the_clear_through(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("a111", description="build the thing")
        out = self.guard(tp)
        self.assertEqual(out["permissionDecision"], "deny")
        reason = out["permissionDecisionReason"]
        self.assertIn('a111 ("build the thing")', reason)
        self.assertIn("ends this session's process", reason)
        self.assertIn("## After the save", reason)
        self.assertTrue(self.held())
        self.assertEqual(self.guard(tp)["permissionDecision"], "deny", "held as long as it runs, not just once")
        self.agent("a111", description="build the thing", finished=True)
        self.add(tp, notification("a111", 'Agent "build the thing" completed'))
        self.assertIsNone(self.guard(tp), "finished and read: the clear goes through")
        self.assertFalse(self.held(), "hold dropped")
        with open(self.flag_path("save-clear.log")) as f:
            self.assertIn("held, 1 subagent(s) still pending: a111", f.read())

    def test_ended_foreground_and_older_process_subagents_do_not_hold(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("aold", age_s=3600)               # never finished, last active before this process started
        self.agent("afin", finished=True, age_s=300)
        self.agent("astop", stoppedByUser=True)
        self.agent("afg", requestShape="foreground")
        self.agent("anote", age_s=60)                # no "finished" in its meta, but its notification is here
        self.add(tp, notification("anote", 'Agent "job anote" completed', offset_s=-30))
        self.assertIsNone(self.guard(tp))
        self.assertFalse(self.held())

    def test_a_result_not_read_yet_holds_the_clear(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("a222", finished=True)            # finished a moment ago
        out = self.guard(tp)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("its result is not in this conversation yet", out["permissionDecisionReason"])
        text = notification("a222", 'Agent "job a222" completed')["message"]["content"]
        self.add(tp, {"type": "attachment", "timestamp": iso(), "attachment": {"type": "queued_command", "prompt": text}},
                 {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(), "content": text})
        self.assertIsNone(self.guard(tp), "only a result on its way: denied once, the next call goes through")
        self.assertFalse(self.held())
        self.agent("a223", finished=True)
        self.assertEqual(self.guard(tp)["permissionDecision"], "deny")
        self.add(tp, {"type": "queue-operation", "operation": "remove", "timestamp": iso(), "content":
                      notification("a223", 'Agent "job a223" completed')["message"]["content"]})
        self.assertIsNone(self.guard(tp), "read mid-turn: the clear goes through")

    def test_a_hand_back_counts_as_read(self):
        # Seen in a terminal on 2.1.330: the final report arrives as a hand-back message, and the task
        # notification stays queued until the next request reads it.
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("a123", finished=True)
        self.add(tp, {"type": "user", "isMeta": True, "timestamp": iso(),
                      "origin": {"kind": "peer", "from": "a123", "handback": True},
                      "message": {"role": "user", "content": 'Another Claude session sent a message:\n'
                                  '<agent-message from="a123">\n  done\n</agent-message>'}})
        self.assertIsNone(self.guard(tp), "a hand-back is neither a pending result nor a message from the user")
        self.assertFalse(self.held())

    def test_ps_elapsed_time_parsing(self):
        code = (f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'lib')!r}); import common; "
                "print([common._etime_seconds(t) for t in ('05:07', '04:05:07', '1-02:03:04', '', 'x')])")
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(r.stdout.strip(), "[307, 14707, 93784, None, None]", r.stderr)

    def test_unknown_process_start_falls_back_to_recent_activity(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("a333", age_s=60)
        self.assertEqual(self.guard(tp, SAVE_CLEAR_PROCESS_START_MS="unknown")["permissionDecision"], "deny")
        self.agent("a333", age_s=3 * 3600)
        self.assertIsNone(self.guard(tp, SAVE_CLEAR_PROCESS_START_MS="unknown"))

    def test_user_messages_are_still_held_once_after_the_wait(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL,
                             {"type": "user", "timestamp": iso(-20), "message": {"role": "user", "content": "also do Z"}})
        self.agent("a999")
        self.assertIn("still at work", self.guard(tp)["permissionDecisionReason"])
        self.agent("a999", finished=True, age_s=300)
        out = self.guard(tp)
        self.assertIn("also do Z", out["permissionDecisionReason"], "the message check runs once none is pending")
        self.assertIsNone(self.guard(tp))

    def test_stop_hook_waits_then_asks_once_to_finish_the_clear(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("a444")
        self.guard(tp)
        self.assertEqual(self.stop(tp), "", "still running: the turn ends quietly")
        self.assertTrue(self.held())
        self.agent("a444", finished=True)
        self.add(tp, notification("a444", 'Agent "job a444" completed'))
        out = json.loads(self.stop(tp))
        self.assertEqual(out["decision"], "block")
        self.assertIn("a444", out["reason"])
        self.assertIn("save-clear-relay", out["reason"])
        self.assertIn('call clear_session with session_id "self"', out["reason"])
        self.assertFalse(self.held())
        self.assertEqual(self.stop(tp), "", "asked once")

    def test_stop_hook_forgets_an_old_hold(self):
        os.makedirs(os.path.join(self.state, "app-wait"))
        with open(os.path.join(self.state, "app-wait", SID_A + ".json"), "w") as f:
            json.dump({"session_id": SID_A, "ts": int(time.time() * 1000) - 13 * 3600 * 1000, "agents": ["a1"]}, f)
        self.assertEqual(self.stop(self.transcript(SID_A)), "")
        self.assertFalse(self.held())

    def test_t3_waits_for_running_subagents(self):
        # T3 Code keeps the old thread's process: its subagents report there, never to the new thread.
        marker = os.path.join(self.t, "t3-started")
        cli = os.path.join(self.t, "t3cli")
        with open(cli, "w") as f:
            f.write(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
        os.chmod(cli, 0o755)
        self.transcript(SID_A)
        self.agent("a777-job", description="long research")
        self.arm(self.snapshot())
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_ENTRYPOINT="t3-code", T3CODE_THREAD_ID="mcp:x",
                        T3CODE_CLI_PATH=cli, CLAUDE_CODE_SESSION_ID=SID_A)
        self.assertIn("mode=t3-wait", r.stdout)
        self.assertIn("a777-job", r.stdout)
        self.assertFalse(os.path.exists(marker), "no new thread while a subagent works")

    def test_arm_clear_in_the_app_waits_for_running_subagents(self):
        self.transcript(SID_A)
        app = dict(CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_HOST_SESSION_ID=APP)
        r = self.run_py("bin/save-clear", ["arm-clear"], **app)
        self.assertIn("save-clear-relay request", r.stdout, "nothing running: the usual app steps")
        self.assertFalse(self.held())
        self.agent("a555", description="long research")
        r = self.run_py("bin/save-clear", ["arm-clear"], **app)
        self.assertIn('subagents running: 1 (a555 ("long research"))', r.stdout)
        self.assertNotIn("save-clear-relay request", r.stdout)
        self.assertTrue(self.held())

    def session_start(self, start_ms=None):
        hook = {"session_id": SID_NEW, "source": "clear", "cwd": self.proj,
                "transcript_path": os.path.join(self.projdir, SID_NEW + ".jsonl")}
        env = {"CLAUDE_PID": 4242}
        if start_ms is not None:
            env["SAVE_CLEAR_PROCESS_START_MS"] = str(start_ms)
        r = self.run_py("hooks/session_start.py", stdin=hook, **env)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_resume_names_subagents_a_clear_cut_off(self):
        self.transcript(SID_A)
        self.agent("a666", age_s=30, description="apply to job")  # last active before the new process started
        self.agent("a777-job", finished=True, age_s=40)
        self.agent("aolder", age_s=7200)                         # died long ago and not in the snapshot
        self.arm(self.snapshot())
        ctx = self.session_start(int(time.time() * 1000) - 5000)
        self.assertIn("stopped mid-work", ctx)
        self.assertIn('a666 ("apply to job"', ctx)
        self.assertIn(os.path.join(self.projdir, SID_A, "subagents", "agent-a666.jsonl"), ctx)
        self.assertNotIn("a777-job", ctx)
        self.assertNotIn("aolder", ctx)

    def test_resume_in_the_same_process_does_not_warn(self):
        # Terminal: the /clear keeps the process, so its subagents are alive and report later.
        self.transcript(SID_A)
        self.agent("a888", age_s=30)
        self.arm(self.snapshot())
        self.assertNotIn("stopped mid-work", self.session_start())

    def test_a_held_clear_takes_its_resume_request_out_of_the_relay_queue(self):
        # Step 8 queues the resume before clear_session; a denied clear never happens, so the relay must not
        # deliver it (60 s later without an app log, into a session that was never cleared).
        self.run_py("bin/save-clear-relay", ["setup", RELAY_ID])
        self.run_py("bin/save-clear-relay", ["request"], CLAUDE_CODE_HOST_SESSION_ID=APP)
        inbox = os.path.join(self.state, "relay-inbox")
        self.assertEqual(len([n for n in os.listdir(inbox) if n.endswith(".json")]), 1)
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("ah1")
        self.assertEqual(self.guard(tp, CLAUDE_CODE_HOST_SESSION_ID=APP)["permissionDecision"], "deny")
        self.assertEqual([n for n in os.listdir(inbox) if n.endswith(".json")], [])
        self.assertEqual(len([n for n in os.listdir(os.path.join(inbox, "out")) if n.endswith(".held")]), 1)
        # Claude calls clear_session again without a new `request`: the held one goes back to the queue.
        self.agent("ah1", finished=True, age_s=300)
        self.assertIsNone(self.guard(tp, CLAUDE_CODE_HOST_SESSION_ID=APP))
        queued = [n for n in os.listdir(inbox) if n.endswith(".json")]
        self.assertEqual(len(queued), 1)
        with open(os.path.join(inbox, queued[0])) as f:
            self.assertGreater(json.load(f)["created"], time.time() - 30, "as if made at the real clear")

    def test_arm_clear_outside_the_desktop_app_does_not_hold(self):
        # IDE / SDK sessions are mode=app too, but have no clear_session (no local_ host id).
        self.transcript(SID_A)
        self.agent("ai1")
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_ENTRYPOINT="claude-vscode",
                        CLAUDE_CODE_SESSION_ID=SID_A)
        self.assertIn("mode=app", r.stdout)
        self.assertNotIn("subagents running", r.stdout)
        self.assertFalse(self.held())

    def test_stop_hook_does_not_clear_when_the_user_wrote_after_the_hold(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("au1")
        self.guard(tp)
        self.assertTrue(self.held())
        self.agent("au1", finished=True)
        self.add(tp, notification("au1", 'Agent "job au1" completed'),
                 {"type": "user", "timestamp": iso(2), "message": {"role": "user", "content": "now look at Y"}})
        out = json.loads(self.stop(tp))
        self.assertNotIn("decision", out, "no forced clear over the user's new conversation")
        self.assertIn("you wrote since", out["systemMessage"])
        self.assertFalse(self.held())

    def test_a_hung_subagent_does_not_hold_forever(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        two_h = str(int(time.time() * 1000) - 2 * 3600 * 1000)
        self.agent("ah2", age_s=40 * 60)  # no write for 40 min, in this process
        self.assertIsNone(self.guard(tp, SAVE_CLEAR_PROCESS_START_MS=two_h))
        self.agent("ah2", age_s=10 * 60)
        self.assertEqual(self.guard(tp, SAVE_CLEAR_PROCESS_START_MS=two_h)["permissionDecision"], "deny")
        # A hold older than APP_WAIT_MAX_AGE_MS, made in this process: the guard lets the clear through anyway.
        with open(os.path.join(self.state, "app-wait", SID_A + ".json"), "w") as f:
            json.dump({"session_id": SID_A, "ts": int(time.time() * 1000) - 13 * 3600 * 1000, "agents": ["ah2"]}, f)
        self.assertIsNone(self.guard(tp, SAVE_CLEAR_PROCESS_START_MS=str(int(time.time() * 1000) - 14 * 3600 * 1000)))
        self.assertFalse(self.held())

    def test_only_reporting_subagents_do_not_stall_the_stop_hook(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("ar1")
        self.guard(tp)
        self.agent("ar1", finished=True)  # finished, result not read: the turn must still be asked to clear
        out = json.loads(self.stop(tp))
        self.assertEqual(out["decision"], "block")
        self.assertIn("ar1", out["reason"])

    def test_an_expired_hold_restarts_its_clock(self):
        os.makedirs(os.path.join(self.state, "app-wait"))
        path = os.path.join(self.state, "app-wait", SID_A + ".json")
        old = int(time.time() * 1000) - 13 * 3600 * 1000
        with open(path, "w") as f:
            json.dump({"session_id": SID_A, "ts": old, "agents": ["a0"]}, f)
        self.transcript(SID_A)
        self.agent("ae1")
        self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_ENTRYPOINT="claude-desktop",
                    CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_HOST_SESSION_ID=APP)
        with open(path) as f:
            hold = json.load(f)
        self.assertGreater(hold["ts"], old + 3600 * 1000)
        self.assertEqual(hold["agents"], ["ae1"])

    def test_relay_does_not_resend_an_old_request_after_a_newer_one_was_delivered(self):
        self.run_py("bin/save-clear-relay", ["setup", RELAY_ID])
        inbox = os.path.join(self.state, "relay-inbox")
        os.makedirs(os.path.join(inbox, "out"))
        now = time.time()
        old = {"to": APP, "message": "m", "due": 0, "after_clear": None, "why": "save-clear", "created": now - 100}
        new = dict(old, created=now - 10)
        with open(os.path.join(inbox, f"{int((now - 100) * 1000)}-save-clear-11111111.json"), "w") as f:
            json.dump(old, f)  # handed back to the inbox after a lost ack
        with open(os.path.join(inbox, "out", f"{int((now - 10) * 1000)}-save-clear-11111111.json"), "w") as f:
            json.dump(new, f)  # already delivered
        r = self.run_py("bin/save-clear-relay", ["listen"], SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        self.assertEqual(r.stdout.count("JOB "), 0, r.stdout)
        self.assertEqual(len([n for n in os.listdir(os.path.join(inbox, "out")) if n.endswith(".replaced")]), 1)

    def test_a_subagent_stopped_with_taskstop_is_not_running(self):
        # Seen on 23/11/2026: TaskStop leaves a meta with no "finished" and no "stoppedByUser"; the
        # subagent's transcript ends with "[Request interrupted by user for tool use]".
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("ats", description="Consertar save-clear")
        with open(os.path.join(self.projdir, SID_A, "subagents", "agent-ats.jsonl"), "w") as f:
            f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}}) + "\n")
            f.write(json.dumps({"type": "user", "timestamp": iso(), "message": {"role": "user", "content": [
                {"type": "text", "text": "[Request interrupted by user for tool use]"}]}}) + "\n")
        self.assertIsNone(self.guard(tp))
        self.assertFalse(self.held())

    def test_a_compaction_summary_is_not_a_message_from_the_user(self):
        tp = self.transcript(SID_A, ClearGuard.SKILL,
                             {"type": "user", "isCompactSummary": True, "timestamp": iso(), "message": {
                                 "role": "user", "content": "This session is being continued from a previous "
                                 "conversation that ran out of context."}})
        self.assertIsNone(self.guard(tp))

    def test_a_hold_left_by_an_earlier_process_is_dropped_without_asking(self):
        # The app quit during the wait: the held subagents died with that process. The session resumed in a
        # new process must not be told they are done and asked to clear.
        os.makedirs(os.path.join(self.state, "app-wait"))
        with open(os.path.join(self.state, "app-wait", SID_A + ".json"), "w") as f:
            json.dump({"session_id": SID_A, "ts": int(time.time() * 1000) - 20 * 60 * 1000, "agents": ["a1"]}, f)
        self.assertEqual(self.stop(self.transcript(SID_A)), "")
        self.assertFalse(self.held())

    def test_cut_off_warning_includes_a_subagent_that_wrote_just_before_the_new_process(self):
        self.transcript(SID_A)
        self.agent("a5s", age_s=3, description="still streaming")
        self.arm(self.snapshot())
        self.assertIn('a5s ("still streaming"', self.session_start(int(time.time() * 1000) - 1000))

    def test_kill_background_tasks_line_waits_for_the_real_clear(self):
        with open(self.env["SAVE_CLEAR_CONFIG"], "w") as f:
            json.dump({"kill_background_tasks": "on"}, f)
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("ak1")
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_ENTRYPOINT="claude-desktop",
                        CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertIn("subagents running", r.stdout)
        self.assertNotIn("kill_background_tasks: on", r.stdout, "a held subagent may need those tasks")
        self.agent("ak1", finished=True)
        self.add(tp, notification("ak1", 'Agent "job ak1" completed'))
        self.assertIn("kill_background_tasks: on", json.loads(self.stop(tp))["reason"])

    def test_relay_keeps_the_remote_control_step_of_a_replaced_request(self):
        self.run_py("bin/save-clear-relay", ["setup", RELAY_ID])
        inbox = os.path.join(self.state, "relay-inbox")
        os.makedirs(inbox, exist_ok=True)
        now = time.time()
        old = {"to": APP, "message": "m", "due": 0, "after_clear": APP, "why": "save-clear", "created": now - 60,
               "rc_on": True}
        new = dict(old, created=now - 5)
        new.pop("rc_on")
        with open(os.path.join(inbox, f"{int((now - 60) * 1000)}-save-clear-11111111.json"), "w") as f:
            json.dump(old, f)
        with open(os.path.join(inbox, f"{int((now - 5) * 1000)}-save-clear-11111111.json"), "w") as f:
            json.dump(new, f)
        with open(self.env["SAVE_CLEAR_APP_LOG"], "w") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f" [info] Clearing session {APP}\n")
        r = self.run_py("bin/save-clear-relay", ["listen"], SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        self.assertEqual(r.stdout.count("JOB "), 1, r.stdout)
        self.assertIn(f"RCON {APP}", r.stdout)

    def test_relay_delivers_only_the_newest_resume_request(self):
        relay = lambda *a, **e: self.run_py("bin/save-clear-relay", a, **e)  # noqa: E731
        relay("setup", RELAY_ID)
        relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)  # before the hold
        time.sleep(0.05)
        relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)  # after the wait, right before the real clear
        inbox = os.path.join(self.state, "relay-inbox")
        self.assertEqual(len([n for n in os.listdir(inbox) if n.endswith(".json")]), 2)
        with open(self.env["SAVE_CLEAR_APP_LOG"], "w") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f" [info] Clearing session {APP}\n")
        r = relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1")
        self.assertEqual(r.stdout.count("JOB "), 1, r.stdout)
        self.assertEqual([n for n in os.listdir(inbox) if n.endswith(".json")], [])
        self.assertEqual(len([n for n in os.listdir(os.path.join(inbox, "out")) if n.endswith(".replaced")]), 1)

    def test_a_subagent_continued_after_its_result_holds_again(self):
        # Seen on 23/11/2026 in real files: a subagent continued with SendMessage (or resumed by the user)
        # keeps "finished": true in its meta and its first notification in the transcript, and works again.
        tp = self.transcript(SID_A, ClearGuard.SKILL,
                             notification("ar1", 'Agent "job ar1" completed', offset_s=-60))
        self.agent("ar1", finished=True, age_s=-1)       # written after its result: at work again
        out = self.guard(tp)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("still at work", out["permissionDecisionReason"])
        self.assertIn("ar1", out["permissionDecisionReason"])
        # It ends again: a new notification, queued but not read yet, is the newest one.
        self.agent("ar1", finished=True, age_s=1)
        text = notification("ar1", 'Agent "job ar1" completed')["message"]["content"]
        self.add(tp, {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(), "content": text})
        out = self.guard(tp)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("its result is not in this conversation yet", out["permissionDecisionReason"],
                      "an older result that was read does not count for the newest one")
        self.add(tp, notification("ar1", 'Agent "job ar1" completed', offset_s=2))
        self.assertIsNone(self.guard(tp), "the newest result was read: the clear goes through")
        self.assertFalse(self.held())

    def test_a_foreground_subagent_continued_after_its_result_holds(self):
        # Seen on 2.1.299: a foreground subagent returned, Claude sent it more work with SendMessage, and it ran
        # on after the turn (meta still "foreground") until a task notification.
        def result(tool_id, offset_s):
            return {"type": "user", "timestamp": iso(offset_s), "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": "done"}]}]}}
        tp = self.transcript(SID_A, ClearGuard.SKILL, result("toolu_fg1", -60), result("toolu_fg2", 0))
        self.agent("afg1", requestShape="foreground", toolUseId="toolu_fg1", age_s=-1)
        self.agent("afg2", requestShape="foreground", toolUseId="toolu_fg2", age_s=1)  # returned, done
        self.agent("afg3", requestShape="foreground", toolUseId="toolu_fg3")             # still in its turn
        out = self.guard(tp)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("afg1", out["permissionDecisionReason"])
        self.assertNotIn("afg2", out["permissionDecisionReason"])
        self.assertNotIn("afg3", out["permissionDecisionReason"])
        self.agent("afg1", requestShape="foreground", toolUseId="toolu_fg1", age_s=1)
        self.add(tp, notification("afg1", 'Agent "job afg1" finished'))
        self.assertIsNone(self.guard(tp), "it reported and the result was read")

    def test_a_subagent_of_the_conversation_before_a_typed_clear_holds(self):
        # A /clear typed in the app keeps the process (SessionStart source "clear", seen on 11/11/2026); the
        # app's JSON still names the earlier conversation (cliSessionId) and its subagents run on.
        tp = self.transcript(SID_NEW, ClearGuard.SKILL)
        self.transcript(SID_A)
        self.agent("aprev", sid=SID_A, description="started before the /clear")
        self.assertIsNone(self.guard(tp, sid=SID_NEW, CLAUDE_CODE_HOST_SESSION_ID=APP), "no app JSON: not seen")
        self.app_row(cliSessionId=SID_A)
        out = self.guard(tp, sid=SID_NEW, CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn('aprev ("started before the /clear")', out["permissionDecisionReason"])
        self.assertTrue(self.held(SID_NEW))
        app = dict(CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_SESSION_ID=SID_NEW,
                   CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertIn("subagents running: 1 (aprev", self.run_py("bin/save-clear", ["arm-clear"], **app).stdout)
        # Its result reaches the new conversation: done.
        self.agent("aprev", sid=SID_A, finished=True, age_s=1)
        self.add(tp, notification("aprev", 'Agent "started before the /clear" completed'))
        self.assertIsNone(self.guard(tp, sid=SID_NEW, CLAUDE_CODE_HOST_SESSION_ID=APP))

    def test_a_session_started_from_remote_control_is_not_held(self):
        # The app never lets a tool clear it (RC-LOCKED: "You can /clear now."), and the /clear the user types
        # keeps the process and its subagents: waiting would be for nothing.
        self.transcript(SID_A)
        self.agent("arc1")
        self.app_row(remoteControlSpawn={"ccrSessionId": "cse_x"})
        app = dict(CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_SESSION_ID=SID_A,
                   CLAUDE_CODE_HOST_SESSION_ID=APP)
        r = self.run_py("bin/save-clear", ["arm-clear"], **app)
        self.assertNotIn("subagents running", r.stdout)
        self.assertIn("save-clear-relay request", r.stdout, "the usual app steps (the relay says RC-LOCKED)")
        self.assertFalse(self.held())
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.assertIsNone(self.guard(tp, CLAUDE_CODE_HOST_SESSION_ID=APP))
        self.assertFalse(self.held())

    def test_a_direct_call_after_the_hold_with_remote_control_on_goes_through(self):
        self.app_row(remoteControlUserEnabled=True)
        tp = self.transcript(SID_A, ClearGuard.SKILL)
        self.agent("arc2")
        reason = self.guard(tp, CLAUDE_CODE_HOST_SESSION_ID=APP)["permissionDecisionReason"]
        self.assertNotIn("Remote Control", reason)
        self.agent("arc2", finished=True, age_s=300)
        self.assertIsNone(self.guard(tp, CLAUDE_CODE_HOST_SESSION_ID=APP))
        self.assertFalse(self.held())


EXAMPLE = os.path.join(ROOT, "config.example.json")
SETTINGS_DUMP = """
import json, sys
sys.path.insert(0, {lib!r})
import common as c
print(json.dumps({{"settings": {{n: c.setting(n) for n in c.OPTIONS}}, "snapshot_dir": c.snapshot_dir(),
    "publish_link": c.publish_link(), "language": c.language(), "extra_steps": c.extra_steps(),
    "resume_msg": c.resume_msg()}}, sort_keys=True))
"""


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class SeedConfig(Base):
    """The plugin creates ~/.config/save-clear/config.json by itself on first run (install runs no hook)."""

    def setUp(self):
        super().setUp()
        self.cfg = self.env["SAVE_CLEAR_CONFIG"]
        self.home = os.path.join(self.t, "home")
        os.makedirs(self.home)

    def dump(self, **env):
        r = subprocess.run([PY, "-c", SETTINGS_DUMP.format(lib=os.path.join(ROOT, "lib"))], capture_output=True,
                           text=True, encoding="utf-8", env=dict(self.env, **env), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_example_lists_every_option_at_the_plugin_default(self):
        with open(EXAMPLE, encoding="utf-8") as f:
            example = json.load(f)
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
            user_config = json.load(f)["userConfig"]
        keys = {k for k in example if not k.startswith("_")}
        self.assertEqual(keys, set(user_config), "one key per plugin option")
        self.assertEqual(set(example["_doc"]) - {"about"}, keys, "a short doc line per option")
        self.assertEqual({example[k] for k in keys}, {None}, "every option null: the seed pins no default")
        for k, v in user_config.items():  # each note names the default the plugin falls back to
            if v.get("default"):
                self.assertIn(str(v["default"]), example["_doc"][k], k)

    def test_seeded_file_follows_a_changed_built_in_default(self):
        """Whatever default the code passes wins over a seeded file, so a later default change reaches it."""
        self.env.pop("SAVE_CLEAR_SNAPSHOT_DIR")  # only the seeded file and the code's default are left
        self.start(source="startup")
        self.assertEqual(read_bytes(self.cfg), read_bytes(EXAMPLE))
        code = (f"import json, sys; sys.path.insert(0, {os.path.join(ROOT, 'lib')!r}); import common as c; "
                "print(json.dumps({n: c.setting(n, 'NEW-DEFAULT-' + n) for n in c.OPTIONS}))")
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True, encoding="utf-8", env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got, {n: "NEW-DEFAULT-" + n for n in got})

    def test_missing_file_is_created_by_session_start_with_defaults(self):
        nested = os.path.join(self.t, "new", "dir", "config.json")
        self.env["SAVE_CLEAR_CONFIG"] = nested
        r = self.start(source="startup")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""), "silent")
        self.assertEqual(read_bytes(nested), read_bytes(EXAMPLE))

    def test_missing_file_is_created_by_the_command_too(self):
        r = self.run_py("bin/save-clear", ["status"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read_bytes(self.cfg), read_bytes(EXAMPLE))

    def test_existing_file_is_never_touched(self):
        for body in (b'{"language": "Portuguese"}', b"{not json", b""):
            with open(self.cfg, "wb") as f:
                f.write(body)
            before = os.stat(self.cfg).st_mtime_ns
            self.start(source="startup")
            self.run_py("bin/save-clear", ["dir"])
            self.assertEqual(read_bytes(self.cfg), body)
            self.assertEqual(os.stat(self.cfg).st_mtime_ns, before)

    def test_xdg_and_home_are_respected(self):
        self.env.pop("SAVE_CLEAR_CONFIG")
        self.env.pop("XDG_CONFIG_HOME", None)  # some CI runners set it
        xdg = os.path.join(self.t, "xdg")
        self.start(source="startup", HOME=self.home, USERPROFILE=self.home, XDG_CONFIG_HOME=xdg)
        self.assertEqual(read_bytes(os.path.join(xdg, "save-clear", "config.json")), read_bytes(EXAMPLE))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config")), "XDG_CONFIG_HOME wins over ~/.config")
        self.start(source="startup", HOME=self.home, USERPROFILE=self.home)
        self.assertEqual(read_bytes(os.path.join(self.home, ".config", "save-clear", "config.json")),
                         read_bytes(EXAMPLE))

    def test_relative_path_is_not_seeded_into_the_project(self):
        r = self.start(source="startup", SAVE_CLEAR_CONFIG="rel-config.json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(os.listdir(self.proj), [])

    def test_unwritable_place_never_breaks_the_session(self):
        blocker = os.path.join(self.t, "a-file")
        with open(blocker, "w") as f:
            f.write("x")
        self.env["SAVE_CLEAR_CONFIG"] = os.path.join(blocker, "sub", "config.json")  # parent is a file
        self.arm(self.snapshot())
        r = self.start(CLAUDE_PID=4242)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("we were testing", json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.run_py("bin/save-clear", ["dir"]).returncode, 0)
        if os.name != "nt" and os.geteuid() != 0:  # a read-only folder (root and Windows ignore the mode)
            ro = os.path.join(self.t, "ro")
            os.makedirs(ro)
            os.chmod(ro, 0o500)
            try:
                r = self.start(source="startup", SAVE_CLEAR_CONFIG=os.path.join(ro, "config.json"))
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                self.assertEqual(os.listdir(ro), [])
            finally:
                os.chmod(ro, 0o700)

    def test_seeded_file_behaves_like_no_file(self):
        env = dict(HOME=self.home, USERPROFILE=self.home)
        self.env.pop("SAVE_CLEAR_SNAPSHOT_DIR")
        without = self.dump(**env)
        self.assertFalse(os.path.exists(self.cfg))
        self.start(source="startup", **env)
        self.assertEqual(read_bytes(self.cfg), read_bytes(EXAMPLE))
        seeded = self.dump(**env)
        self.assertEqual(seeded, without)
        # plugin options (/config) and env vars still win over the seeded defaults
        on = self.dump(CLAUDE_PLUGIN_OPTION_PUBLISH_LINK="on", CLAUDE_PLUGIN_OPTION_LANGUAGE="German", **env)
        self.assertEqual((on["publish_link"], on["language"]), (True, "German"))
        self.assertTrue(self.dump(SAVE_CLEAR_PUBLISH_LINK="on", **env)["publish_link"])
        # the hooks that read numeric options: same result with and without the file
        for script in ("hooks/context_cap.py",):
            hook = {"session_id": SID_A, "transcript_path": os.path.join(self.proj, "none.jsonl")}
            a = self.run_py(script, stdin=hook, **env)
            os.remove(self.cfg)
            b = self.run_py(script, stdin=hook, SAVE_CLEAR_CONFIG="/nonexistent/x.json", **env)
            self.assertEqual((a.returncode, a.stdout), (b.returncode, b.stdout))


class RcIdleOff(Base):
    """The relay turns Remote Control off for sessions idle past `rc_idle_off_hours`."""

    def relay(self, *args, **env):
        return self.run_py("bin/save-clear-relay", args, **env)
    IDLE = "local_33333333-3333-3333-3333-333333333333"      # RC on, last message 30 h ago
    NEVER = "local_44444444-4444-4444-4444-444444444444"     # RC on, no message, created 48 h ago
    RECENT = "local_55555555-5555-5555-5555-555555555555"    # RC on, last message 1 h ago
    RC_OFF = "local_66666666-6666-6666-6666-666666666666"    # RC off, idle
    KEPT = "local_77777777-7777-7777-7777-777777777777"      # RC on, idle, in the keep-on file
    GONE = "local_88888888-8888-8888-8888-888888888888"      # RC on, idle, archived

    def setUp(self):
        super().setUp()
        t = os.path.dirname(self.state)
        self.sessions = os.path.join(t, "app-sessions", "acct", "org")
        os.makedirs(self.sessions)
        now_ms = time.time() * 1000
        h = 3600 * 1000
        rows = [(self.IDLE, True, now_ms - 30 * h, now_ms - 60 * h, False),
                (self.NEVER, True, None, now_ms - 48 * h, False),
                (self.RECENT, True, now_ms - 1 * h, now_ms - 60 * h, False),
                (self.RC_OFF, False, now_ms - 30 * h, now_ms - 60 * h, False),
                (self.KEPT, True, now_ms - 30 * h, now_ms - 60 * h, False),
                (self.GONE, True, now_ms - 30 * h, now_ms - 60 * h, True),
                (RELAY_ID, True, now_ms - 30 * h, now_ms - 60 * h, False)]
        for sid, rc, last, created, gone in rows:
            row = {"sessionId": sid, "title": sid[-4:], "remoteControlUserEnabled": rc,
                   "createdAt": created, "isArchived": gone}
            if last is not None:
                row["latestUserFrameAt"] = last
            with open(os.path.join(self.sessions, sid + ".json"), "w") as f:
                json.dump(row, f)
        keep = os.path.join(t, "keep-on.json")
        with open(keep, "w") as f:
            json.dump({"session_ids": [self.KEPT]}, f)
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "relay.json"), "w") as f:
            json.dump({"local_id": RELAY_ID}, f)
        self.env.update(SAVE_CLEAR_APP_SESSIONS=os.path.dirname(os.path.dirname(self.sessions)),
                        SAVE_CLEAR_RC_KEEP_ON=keep, SAVE_CLEAR_RC_IDLE_OFF_HOURS="24")

    def test_dry_run_lists_only_idle_sessions_with_rc_on(self):
        r = self.relay("rc-sweep", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got["rc_idle_off_hours"], 24.0)
        self.assertEqual(sorted(c["id"] for c in got["candidates"]), sorted([self.IDLE, self.NEVER]))
        self.assertFalse(os.path.exists(os.path.join(self.state, "rc-off.json")))

    def test_sweep_hands_out_once_until_acked(self):
        first = self.relay("rc-sweep")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.count("RCOFF "), 2)
        self.assertIn(f"session_id={self.IDLE} enabled=false", first.stdout)
        self.assertIn(f"rc-ack {self.NEVER} ok", first.stdout)
        again = self.relay("rc-sweep")
        self.assertEqual(again.stdout.strip(), "NONE")           # handed out, not acked yet
        self.assertEqual(self.relay("rc-ack", self.IDLE, "ok").returncode, 0)
        third = self.relay("rc-sweep")
        self.assertEqual(third.stdout.count("RCOFF "), 1)         # acked, still on: handed again
        self.assertIn(self.IDLE, third.stdout)

    def test_off_when_the_setting_is_empty(self):
        self.env["SAVE_CLEAR_RC_IDLE_OFF_HOURS"] = ""
        r = self.relay("rc-sweep")
        self.assertTrue(r.stdout.startswith("OFF"), r.stdout)
        self.assertEqual(json.loads(self.relay("rc-sweep", "--dry-run").stdout)["candidates"], [])

    def test_rc_ack_needs_an_id_and_a_result(self):
        self.assertEqual(self.relay("rc-ack", "nope", "ok").returncode, 1)
        self.assertEqual(self.relay("rc-ack", self.IDLE, "maybe").returncode, 1)


class RcClear(Base):
    """A session with Remote Control on keeps it on through the clear. The relay turns it on only for
    `job --rc-on` and for requests queued by an older save-clear."""

    def relay(self, *args, **env):
        return self.run_py("bin/save-clear-relay", args, **env)

    def setUp(self):
        super().setUp()
        t = os.path.dirname(self.state)
        self.sessions = os.path.join(t, "app-sessions", "acct", "org")
        os.makedirs(self.sessions)
        self.env.update(SAVE_CLEAR_APP_SESSIONS=os.path.dirname(os.path.dirname(self.sessions)),
                        SAVE_CLEAR_APP_LOG=os.path.join(t, "main.log"))
        self.relay("setup", RELAY_ID)

    def app_row(self, **fields):
        row = {"sessionId": APP, "title": "app", "isArchived": False}
        row.update(fields)
        with open(os.path.join(self.sessions, APP + ".json"), "w") as f:
            json.dump(row, f)

    def heartbeat(self):
        with open(os.path.join(self.state, "relay-listener.alive"), "w") as f:
            f.write(f"{os.getpid()} {int(time.time())}\n")

    def test_listener_writes_its_caps(self):
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="0.5")
        self.assertEqual(r.stdout.strip(), "IDLE")
        with open(os.path.join(self.state, "relay-listener.caps")) as f:
            self.assertIn("rcon", f.read())

    def job(self):
        d = os.path.join(self.state, "relay-inbox")
        [name] = [f for f in os.listdir(d) if f.endswith(".json")]
        with open(os.path.join(d, name)) as f:
            return json.load(f)

    def assert_kept_on(self, r):
        self.assertIn("RC-ON", r.stdout)
        self.assertIn("never call set_remote_control", r.stdout)
        self.assertNotIn("enabled=false", r.stdout)
        self.assertNotIn("rc_on", self.job())

    def test_rc_on_and_listening_keeps_it_on(self):
        self.app_row(remoteControlUserEnabled=True)
        self.heartbeat()
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_kept_on(r)

    def test_rc_on_with_the_relay_not_listening_keeps_it_on(self):
        self.app_row(remoteControlUserEnabled=True)
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assert_kept_on(r)

    def test_a_refused_clear_never_turns_remote_control_on_by_timeout(self):
        self.app_row(remoteControlUserEnabled=True)
        self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        with open(self.env["SAVE_CLEAR_APP_LOG"], "w") as f:
            f.write("2026-01-01 00:00:00 [info] nothing\n")
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="1",
                       SAVE_CLEAR_RELAY_RC_MAX="0")
        self.assertEqual(r.stdout.strip(), "IDLE")
        self.assertNotIn("rc_on", self.job())

    def test_started_from_remote_control_is_locked(self):
        self.app_row(remoteControlUserEnabled=None, remoteControlSpawn={"ccrSessionId": "cse_x"})
        self.heartbeat()
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertIn("RC-LOCKED", r.stdout)
        self.assertFalse(self.job().get("rc_on"))

    def test_rc_off_prints_nothing_about_it(self):
        self.app_row(remoteControlUserEnabled=False)
        self.heartbeat()
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("RC-", r.stdout)

    def test_listener_turns_it_back_on_after_the_resume(self):
        self.relay("job", "--to", APP, "--message", "hello", "--after-clear", APP, "--rc-on")
        with open(self.env["SAVE_CLEAR_APP_LOG"], "w") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f" [info] Clearing session {APP}\n")
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="2")
        self.assertIn("TEXT: hello", r.stdout)
        self.assertIn(f"RCON {APP}: after the send_message", r.stdout)
        self.assertIn(f"session_id={APP} enabled=true", r.stdout)
        self.assertLess(r.stdout.index("TEXT: hello"), r.stdout.index("RCON "))

    def test_no_clear_turns_it_back_on_without_a_resume(self):
        self.relay("job", "--to", APP, "--message", "hello", "--after-clear", APP, "--rc-on")
        with open(self.env["SAVE_CLEAR_APP_LOG"], "w") as f:
            f.write("2026-01-01 00:00:00 [info] nothing\n")
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="2",
                       SAVE_CLEAR_RELAY_RC_MAX="0")
        self.assertIn(f"RCON {APP}: call", r.stdout)
        self.assertNotIn("TEXT: hello", r.stdout)
        self.assertNotIn("send_message session_id", r.stdout)
        # the resume still waits for the clear, without the rc_on mark
        resume = self.job()
        self.assertEqual((resume["message"], resume["after_clear"]), ("hello", APP))
        self.assertNotIn("rc_on", resume)
        with open(self.env["SAVE_CLEAR_APP_LOG"], "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + f" [info] Clearing session {APP}\n")
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="2",
                       SAVE_CLEAR_RELAY_RC_MAX="0")
        self.assertIn("TEXT: hello", r.stdout)
        self.assertNotIn("RCON", r.stdout)

    def test_rc_on_with_the_relay_off(self):
        self.app_row(remoteControlUserEnabled=True)
        self.relay("off")
        r = self.relay("request", CLAUDE_CODE_HOST_SESSION_ID=APP)
        self.assertEqual(r.returncode, 3)
        self.assertIn("RC-ON", r.stdout)
        self.assertNotIn("enabled=false", r.stdout)

    def test_job_without_rc_on_has_no_rcon(self):
        self.relay("job", "--to", APP, "--message", "hello")
        r = self.relay("listen", SAVE_CLEAR_RELAY_POLL="0.2", SAVE_CLEAR_RELAY_MAXWAIT="2")
        self.assertIn("TEXT: hello", r.stdout)
        self.assertNotIn("RCON", r.stdout)

    def test_rc_on_ack(self):
        self.assertEqual(self.relay("rc-on-ack", "nope", "ok").returncode, 1)
        self.assertEqual(self.relay("rc-on-ack", APP, "maybe").returncode, 1)
        self.assertEqual(self.relay("rc-on-ack", APP, "ok").returncode, 0)
        with open(os.path.join(self.state, "relay.log")) as f:
            self.assertIn(f"rc on ok: {APP}", f.read())

    def test_rules_allow_turning_on_only_the_rcon_session(self):
        out = self.relay("rules").stdout
        self.assertIn("RCON <id>", out)
        self.assertIn("rc-on-ack", out)


T3_OLD = "mcp:11111111-2222-4333-8444-555555555555"
T3_NEW = "mcp:99999999-8888-4777-8666-555555555555"
FAKE_T3 = r'''
import json, os, sys
log = os.environ["FAKE_T3_LOG"]
args = sys.argv[1:]
if args[:2] == ["thread", "show"]:
    print(json.dumps({"thread": {"threadId": args[-1], "title": "Fix the parser",
                                 "providerInstanceId": "claudeAgent", "model": "claude-test-1"}}))
    sys.exit(0)
if args[:2] == ["thread", "start"]:
    stdin = sys.stdin.read() if args[-1] == "-" else ""
    with open(log, "a") as f:
        f.write(json.dumps({"argv": args, "stdin": stdin}) + "\n")
    if os.environ.get("FAKE_T3_FAIL"):
        print("Pass modelSelection: the project has no default model.", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"threadId": os.environ["FAKE_T3_NEW"], "projectId": "p1", "runId": "r1"}))
    sys.exit(0)
sys.exit(2)
'''


class T3Code(Base):
    """T3 Code (pingdotgg/t3code) runs claude in SDK mode with no tty: a clear there is a new thread."""

    def setUp(self):
        super().setUp()
        self.t3log = os.path.join(self.t, "t3-calls.jsonl")
        script = os.path.join(self.t, "fake_t3.py")
        with open(script, "w") as f:
            f.write(FAKE_T3)
        self.cli = os.path.join(self.t, "t3cli")
        with open(self.cli, "w") as f:
            f.write(f'#!/bin/sh\nexec "{PY}" "{script}" "$@"\n')
        os.chmod(self.cli, 0o755)
        self.t3 = dict(CLAUDE_CODE_ENTRYPOINT="t3-code", T3CODE_THREAD_ID=T3_OLD, T3CODE_CLI_PATH=self.cli,
                       FAKE_T3_LOG=self.t3log, FAKE_T3_NEW=T3_NEW, CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_PID=4242,
                       CLAUDE_PROJECT_DIR=self.proj)

    def calls(self):
        if not os.path.exists(self.t3log):
            return []
        with open(self.t3log) as f:
            return [json.loads(ln) for ln in f if ln.strip()]

    def entries(self):
        return json.loads(self.run_py("bin/save-clear", ["status"]).stdout)["resume"]

    def test_detection(self):
        from unittest import mock
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        import common
        t3 = {"CLAUDE_CODE_ENTRYPOINT": "t3-code", "T3CODE_THREAD_ID": T3_OLD}
        with mock.patch.dict(os.environ, {"SAVE_CLEAR_UNDER_TERMINAL": "0", "SAVE_CLEAR_NESTED_CLAUDE": "0"}):
            self.assertTrue(common.t3_session(t3))
            self.assertTrue(common.t3_session(dict(t3, TMUX_PANE="%3")), "a pane wins only once arm-clear proves it")
            self.assertFalse(common.t3_session({"CLAUDE_CODE_ENTRYPOINT": "t3-code"}), "no thread id")
            self.assertFalse(common.t3_session({"T3CODE_THREAD_ID": T3_OLD}), "cli entrypoint")
            self.assertFalse(common.t3_session({"CLAUDE_CODE_ENTRYPOINT": "claude-desktop",
                                                "T3CODE_THREAD_ID": T3_OLD}), "the Claude desktop app")
        with mock.patch.dict(os.environ, {"SAVE_CLEAR_UNDER_TERMINAL": "1", "SAVE_CLEAR_NESTED_CLAUDE": "0"}):
            self.assertFalse(common.t3_session(t3), "a terminal claude that inherited T3's variables")
        with mock.patch.dict(os.environ, {"SAVE_CLEAR_UNDER_TERMINAL": "0", "SAVE_CLEAR_NESTED_CLAUDE": "1"}):
            self.assertFalse(common.t3_session(t3), "a claude -p started by the T3 session's tools")
        self.assertEqual(common.t3_cli({"T3CODE_CLI_PATH": self.cli, "PATH": ""}), self.cli)
        self.assertEqual(common.t3_cli({"T3CODE_CLI_PATH": "/nonexistent/t3", "PATH": self.fakebin}), "")

    def test_start_command(self):
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        import common
        self.assertEqual(common.t3_start_command("t3", "/p", "", "T (continued)", "claudeAgent", "m1"),
                         ["t3", "thread", "start", "--json", "--title", "T (continued)",
                          "--provider", "claudeAgent", "--model", "m1", "/p", "-"])
        self.assertEqual(common.t3_start_command("t3", "/p", "", "", "claudeAgent", ""),
                         ["t3", "thread", "start", "--json", "/p", "-"], "provider without model is left out")

    @unittest.skipIf(sys.platform == "win32", "the fake t3 CLI is a shell script")
    def test_clear_starts_a_new_thread_that_takes_the_summary(self):
        snap = self.snapshot()
        self.assertEqual(self.arm(snap, **self.t3).returncode, 0)
        r = self.run_py("bin/save-clear", ["arm-clear"], TMUX_PANE="%0", **self.t3)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"mode=t3 target={T3_NEW}", r.stdout)
        self.assertNotIn("clear_session", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "nothing typed into a pane")
        [call] = self.calls()
        self.assertEqual(call["argv"], ["thread", "start", "--json", "--title", "Fix the parser (continued)",
                                        "--provider", "claudeAgent", "--model", "claude-test-1", self.proj, "-"])
        self.assertTrue(call["stdin"].startswith(RESUME_MSG[:20]), "counts as the resume request, not the user")
        self.assertIn(snap, call["stdin"], "fallback: the new thread can read the snapshot itself")
        [e] = self.entries()
        self.assertEqual(e["t3_thread"], T3_NEW)
        # Another T3 thread in the same folder, or the old thread's process, does not take it.
        t3_other = dict(CLAUDE_CODE_ENTRYPOINT="t3-code", T3CODE_THREAD_ID="mcp:other", CLAUDE_PID=7)
        self.assertEqual(self.start(source="startup", sid=SID_B, **t3_other).stdout.strip(), "")
        self.assertEqual(self.start(source="clear", CLAUDE_PID=4242, T3CODE_THREAD_ID=T3_OLD).stdout.strip(), "")
        new = dict(CLAUDE_CODE_ENTRYPOINT="t3-code", T3CODE_THREAD_ID=T3_NEW, CLAUDE_PID=8)
        out = self.start(source="startup", cwd=self.t, **new).stdout
        self.assertIn("we were testing", out)
        self.assertEqual(self.entries(), [], "delivered once")

    @unittest.skipIf(sys.platform == "win32", "the fake t3 CLI is a shell script")
    def test_failed_start_falls_back_to_manual_never_app(self):
        self.arm(self.snapshot(), **self.t3)
        r = self.run_py("bin/save-clear", ["arm-clear"], FAKE_T3_FAIL="1", CLAUDE_CODE_HOST_SESSION_ID=APP, **self.t3)
        self.assertIn("mode=manual", r.stdout)
        self.assertIn("no default model", r.stdout, "the CLI's reason is shown")
        self.assertNotIn("mode=app", r.stdout)
        self.assertNotIn("t3_thread", self.entries()[0], "the entry is unbound again")

    def test_missing_cli_or_resume_is_manual(self):
        r = self.run_py("bin/save-clear", ["arm-clear"], **dict(self.t3, T3CODE_CLI_PATH="/nonexistent/t3",
                                                                 PATH=self.fakebin))
        self.assertIn("mode=manual", r.stdout)
        self.assertIn("CLI was not found", r.stdout)
        r = self.run_py("bin/save-clear", ["arm-clear"], **self.t3)
        self.assertIn("mode=manual", r.stdout)
        self.assertIn("no armed resume", r.stdout)
        self.assertEqual(self.calls(), [], "no thread started without a summary to hand over")

    @unittest.skipIf(sys.platform == "win32" or not os.path.exists("/bin/bash"), "needs ps and bash")
    def test_nested_claude_from_the_process_tree(self):
        # bash started with argv[0] "claude" stands in for claude (python cannot: a macOS framework build
        # re-execs itself and loses argv[0]); "; true" keeps bash from exec-ing its child.
        # Counted relative to the start: the test itself may run under a real claude.
        import shlex
        probe = shlex.join([PY, "-c", f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'lib')!r}); "
                                      "import common; print(common.claude_ancestors())"])
        as_claude = lambda cmd: f"(exec -a claude /bin/bash -c {shlex.quote(cmd + '; true')}); true"  # noqa: E731
        run = lambda cmd: subprocess.run(["/bin/bash", "-c", cmd], capture_output=True, text=True,  # noqa: E731
                                         timeout=60).stdout.strip()
        base = int(run(probe))
        self.assertEqual((run(as_claude(probe)), run(as_claude(as_claude(probe)))), (str(base + 1), str(base + 2)))

    def test_inherited_t3_variables_do_not_start_a_thread(self):
        self.arm(self.snapshot(), **self.t3)
        for extra in ({"SAVE_CLEAR_NESTED_CLAUDE": "1"}, {"SAVE_CLEAR_UNDER_TERMINAL": "1", "TMUX_PANE": "%0"}):
            r = self.run_py("bin/save-clear", ["arm-clear"], **dict(self.t3, **extra))
            self.assertNotIn("mode=t3", r.stdout, extra)
        self.assertEqual(self.calls(), [], "no thread started from a child or a pane")

    def test_relay_refuses_t3_sessions(self):
        r = self.run_py("bin/save-clear-relay", ["request"], CLAUDE_CODE_HOST_SESSION_ID=APP, **self.t3)
        self.assertEqual(r.returncode, 4)
        self.assertIn("T3 Code", r.stderr)


class AppHost(unittest.TestCase):
    """An app host id inherited by a terminal session (tmux server started from an app session) is ignored."""

    def test_app_host_ignored_under_a_terminal(self):
        from unittest import mock
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        import common
        env = {"CLAUDE_CODE_HOST_SESSION_ID": "local_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"}
        with mock.patch.dict(os.environ, {"SAVE_CLEAR_UNDER_TERMINAL": "1"}):
            self.assertIsNone(common.app_host(env))
        with mock.patch.dict(os.environ, {"SAVE_CLEAR_UNDER_TERMINAL": "0"}):
            self.assertEqual(common.app_host(env), env["CLAUDE_CODE_HOST_SESSION_ID"])


LOAD = ("import importlib.machinery, importlib.util, json, os, sys\n"
        "def load(rel):\n"
        "    ld = importlib.machinery.SourceFileLoader('m_' + os.path.basename(rel).replace('-', '_'),\n"
        "                                              os.path.join(sys.argv[1], rel))\n"
        "    m = importlib.util.module_from_spec(importlib.util.spec_from_loader(ld.name, ld))\n"
        "    ld.exec_module(m)\n"
        "    return m\n")

DIALOG = (" ☐ save-clear\n"
          "Clear the conversation now? It goes ahead by itself in 6 s (0.2 0.3 0.4 3 5).\n"
          "❯ 1. Go ahead\n"
          "     Clear now.\n"
          "  2. Wait\n"
          "     I am still reading.\n"
          "  3. Type something.\n"
          "────────────────────────────\n"
          "  4. Chat about this\n"
          "Enter to select · ↑/↓ to navigate · Esc to cancel\n")


def asking(t, question=DIALOG.splitlines()[1], options=("Go ahead", "Wait"), header="save-clear", **more):
    """Write the transcript of test t's session: its newest message is the call of AskUserQuestion for DIALOG."""
    cfg = os.path.join(t.t, "config")
    os.makedirs(os.path.join(cfg, "projects", "p"), exist_ok=True)
    t.env["CLAUDE_CONFIG_DIR"] = cfg
    q = {"question": question, "header": header, "options": [{"label": o} for o in options]}
    rows = [human("save-clear", -5), {"type": "assistant", "timestamp": iso(), "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "AskUserQuestion", "input": {"questions": [q]}}]}}, {"type": "last-prompt"}]
    with open(os.path.join(cfg, "projects", "p", SID_A + ".jsonl"), "w") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows + list(more.get("then", ()))))


class CheckRetry(Base):
    """`arm-clear` tries the target check again when the session list cannot be read (a busy machine)."""

    def run_check(self, answers):
        code = LOAD + (
            "m = load('bin/save-clear')\n"
            "answers = json.loads(sys.argv[2]); calls = []\n"
            "class R:\n"
            "    def __init__(self, rc, out): self.returncode, self.stdout = rc, out\n"
            "def fake(cmd, **kw):\n"
            "    calls.append(cmd)\n"
            "    a = answers[min(len(calls), len(answers)) - 1]\n"
            "    if a == 'hang':\n"
            "        raise m.subprocess.TimeoutExpired(cmd, 30)\n"
            "    return R(a[0], a[1])\n"
            "m.subprocess.run = fake\n"
            "rc, out = m.check('tmux', '%7', 'sid')\n"
            "print(json.dumps({'rc': rc, 'out': out, 'calls': len(calls)}))\n")
        r = subprocess.run([PY, "-c", code, ROOT, json.dumps(answers)], capture_output=True, text=True,
                           encoding="utf-8", env=self.env, cwd=self.proj, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_slow_session_list_is_tried_again(self):
        busy = [2, "refused: cannot-list in target %7"]
        got = self.run_check([busy, busy, [0, "ok: target runs this session"]])
        self.assertEqual((got["rc"], got["calls"]), (0, 3))
        with open(os.path.join(self.state, "save-clear.log"), encoding="utf-8") as f:
            self.assertIn("answered on try 3", f.read())

    def test_it_gives_up_after_three_tries(self):
        got = self.run_check([[2, "refused: cannot-list in target %7"]])
        self.assertEqual((got["rc"], got["calls"]), (2, 3))
        self.assertIn("cannot-list", got["out"])

    def test_a_check_that_hangs_is_tried_again_and_never_raises(self):
        got = self.run_check(["hang", [0, "ok: target runs this session"]])
        self.assertEqual((got["rc"], got["calls"]), (0, 2))
        got = self.run_check(["hang"])
        self.assertEqual((got["rc"], got["calls"]), (2, 3))
        self.assertIn("did not answer", got["out"])

    def test_a_real_refusal_is_not_tried_again(self):
        # Another session runs in the target (exit 1): a fact about the target, not a slow list.
        got = self.run_check([[1, "refused: target %7 runs session bbbbbbbb, not aaaaaaaa"]])
        self.assertEqual((got["rc"], got["calls"]), (1, 1))
        got = self.run_check([[2, "refused: usage --check <tmux|iterm> <target> <session_id>"]])
        self.assertEqual((got["rc"], got["calls"]), (2, 1))


class ConfirmBeforeClear(Base):
    """The `confirm_seconds` option: ask "clear now?" before the automatic /clear."""

    def arm_tmux(self, args=(), **env):
        """`save-clear arm-clear` in a tmux pane whose check passes; the helper start is only recorded."""
        code = LOAD + (
            "m = load('bin/save-clear')\n"
            "m.check = lambda *a: (0, 'ok: target runs this session')\n"
            "started, real = [], m.subprocess.Popen\n"
            "def popen(cmd, *a, **kw):\n"   # subprocess.run goes through Popen too: only the helper is faked
            "    if any('save-clear-confirm' in str(c) for c in cmd):\n"
            "        return started.append(cmd)\n"
            "    return real(cmd, *a, **kw)\n"
            "m.subprocess.Popen = popen\n"
            "rc = m.cmd_arm_clear(json.loads(sys.argv[2]))\n"
            "print('STARTED=' + json.dumps(started))\n"
            "sys.exit(rc)\n")
        e = dict(self.env, CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli", TMUX_PANE="%7")
        e.update({k: str(v) for k, v in env.items()})
        r = subprocess.run([PY, "-c", code, ROOT, json.dumps(list(args))], capture_output=True, text=True,
                           encoding="utf-8", env=e, cwd=self.proj, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        started = json.loads(r.stdout.split("STARTED=")[-1])
        return r.stdout.split("STARTED=")[0], started

    def test_the_option_reads_seconds_defaults_to_6_and_0_is_off(self):
        code = ("import json, os, sys\n"
                "sys.path.insert(0, os.path.join(sys.argv[1], 'lib'))\n"
                "import common\n"
                "print(common.confirm_seconds())\n")
        for raw, want in (("6", 6.0), ("6,5", 6.5), ("0.5", 0.5), ("0", 0.0), ("", 6.0), ("-3", 0.0),
                          ("soon", 6.0), ("nan", 6.0), ("99999", 300.0)):
            r = subprocess.run([PY, "-c", code, ROOT], capture_output=True, text=True, encoding="utf-8",
                               env=dict(self.env, SAVE_CLEAR_CONFIRM_SECONDS=raw), cwd=self.proj, timeout=60)
            self.assertEqual(float(r.stdout.strip()), want, f"{raw!r}: {r.stdout}{r.stderr}")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_on_by_default(self):
        out, started = self.arm_tmux()
        self.assertIn("mode=tmux", out)
        self.assertIn("confirm: 6 s", out)
        self.assertNotIn("end the turn now with one short line", out)
        [cmd] = started
        self.assertEqual((os.path.basename(cmd[1]), cmd[2:]), ("save-clear-confirm", ["%7", "6", SID_A]))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_clear_needs_link(self):
        flag = self.flag_path(f"clear/{SID_A}.json")
        on = dict(SAVE_CLEAR_CLEAR_NEEDS_LINK="on", SAVE_CLEAR_CONFIRM_SECONDS="0")
        snap = self.snapshot()
        self.arm(snap)
        out, started = self.arm_tmux(**on)
        self.assertIn("mode=held", out)
        self.assertEqual((started, os.path.exists(flag)), ([], False), "no link: nothing armed")
        with open(snap, encoding="utf-8") as f:
            body = f.read()
        with open(snap, "w", encoding="utf-8") as f:
            f.write("---\nsummary_url: https://example.com/a\n---\n" + body)
        self.assertIn("mode=tmux", self.arm_tmux(**on)[0])
        self.assertTrue(os.path.exists(flag), "with a link it is armed")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_clear_needs_link_is_off_by_default_and_now_skips_it(self):
        self.arm(self.snapshot())
        self.assertIn("mode=tmux", self.arm_tmux(SAVE_CLEAR_CONFIRM_SECONDS="0")[0])
        self.assertIn("mode=tmux", self.arm_tmux(["--now"], SAVE_CLEAR_CLEAR_NEEDS_LINK="on")[0])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_zero_turns_the_question_off(self):
        out, started = self.arm_tmux(SAVE_CLEAR_CONFIRM_SECONDS="0")
        self.assertIn("mode=tmux", out)
        self.assertNotIn("confirm:", out)
        self.assertIn("end the turn now", out)
        self.assertEqual(started, [])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_tmux_session_is_told_to_ask_first_and_the_helper_starts(self):
        out, started = self.arm_tmux(SAVE_CLEAR_CONFIRM_SECONDS="6")
        self.assertIn("mode=tmux", out)
        line = next(ln for ln in out.splitlines() if ln.startswith("confirm:"))
        self.assertIn("confirm: 6 s", line)
        self.assertIn('header exactly "save-clear"', line)
        self.assertIn("AskUserQuestion", line)
        self.assertIn(" disarm`", line)
        self.assertNotIn("end the turn now with one short line", out, "the question comes first")
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "armed: 'go ahead' needs nothing else")
        [cmd] = started
        self.assertEqual((os.path.basename(cmd[1]), cmd[2:]), ("save-clear-confirm", ["%7", "6", SID_A]))

    def test_an_old_installed_copy_starts_the_newest_confirm_helper(self):
        # A long session keeps the copy it started with (15/12: 0.28.1), whose helper did not know Claude
        # Code's newer drawing of the question. The newest installed copy's helper is the one started.
        cache = os.path.join(self.t, "cache", "save-clear")
        for v in ("0.28.1", "0.28.10", "0.28.9"):
            os.makedirs(os.path.join(cache, v, "bin"))
            shutil.copytree(os.path.join(ROOT, "lib"), os.path.join(cache, v, "lib"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            with open(os.path.join(cache, v, "bin", "save-clear-confirm"), "w") as f:
                f.write("")
        os.makedirs(os.path.join(cache, "0.29.0", "bin"))  # no helper in it: skipped
        code = ("import os, sys\n"
                "sys.path.insert(0, os.path.join(sys.argv[1], 'lib'))\n"
                "import common\n"
                "print(common.newest_bin('save-clear-confirm'))\n")
        for here, want in (("0.28.1", "0.28.10"), ("0.28.10", "0.28.10")):
            r = subprocess.run([PY, "-c", code, os.path.join(cache, here)], capture_output=True, text=True,
                               encoding="utf-8", env=self.env, timeout=60)
            self.assertEqual(r.stdout.strip(), os.path.join(cache, want, "bin", "save-clear-confirm"), r.stderr)
        r = subprocess.run([PY, "-c", code, ROOT], capture_output=True, text=True, encoding="utf-8",
                           env=self.env, timeout=60)
        self.assertEqual(r.stdout.strip(), os.path.join(ROOT, "bin", "save-clear-confirm"), "a checkout uses its own")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_now_skips_the_question(self):
        out, started = self.arm_tmux(["--now"], SAVE_CLEAR_CONFIRM_SECONDS="6")
        self.assertNotIn("confirm:", out)
        self.assertIn("end the turn now", out)
        self.assertEqual(started, [])
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_stopping_background_tasks_waits_for_the_answer(self):
        out, _ = self.arm_tmux(SAVE_CLEAR_CONFIRM_SECONDS="6", SAVE_CLEAR_KILL_BACKGROUND_TASKS="on")
        line = next(ln for ln in out.splitlines() if ln.startswith("confirm:"))
        self.assertIn("TaskStop", line)
        self.assertLess(line.index("Answer 1"), line.index("TaskStop"), "tasks are stopped only on 'go ahead'")
        self.assertEqual(out.count("TaskStop"), line.count("TaskStop"), "no second, unconditional reminder")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_background_job_and_app_never_ask(self):
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli",
                        CLAUDE_JOB_DIR=os.path.join(self.t, "jobs", "j1"), SAVE_CLEAR_CONFIRM_SECONDS="6")
        self.assertIn("mode=bg", r.stdout)
        self.assertNotIn("confirm:", r.stdout)
        r = self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A,
                        CLAUDE_CODE_ENTRYPOINT="claude-desktop", SAVE_CLEAR_CONFIRM_SECONDS="6")
        self.assertIn("mode=app", r.stdout)
        self.assertNotIn("confirm:", r.stdout)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_disarm_takes_the_request_back_and_the_stop_hook_does_nothing(self):
        env = dict(CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli")
        self.arm_tmux(SAVE_CLEAR_CONFIRM_SECONDS="6")
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))
        r = self.run_py("bin/save-clear", ["disarm"], **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Disarmed", r.stdout)
        self.assertIn("arm-clear --now", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))
        tp = os.path.join(self.proj, "t.jsonl")
        open(tp, "w").close()
        r = self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp}, **env)
        self.assertEqual(r.stdout.strip(), "", "nothing armed: the Stop hook starts no helper")

    def test_disarm_with_nothing_armed_is_harmless(self):
        r = self.run_py("bin/save-clear", ["disarm"], CLAUDE_CODE_SESSION_ID=SID_B)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No /clear request", r.stdout)

    def test_disarm_leaves_another_sessions_request_alone(self):
        job = dict(CLAUDE_JOB_DIR=os.path.join(self.t, "jobs", "jobA"), CLAUDE_CODE_ENTRYPOINT="cli")
        self.run_py("bin/save-clear", ["arm-clear"], CLAUDE_CODE_SESSION_ID=SID_A, **job)
        before = json.loads(self.run_py("bin/save-clear", ["status"]).stdout)["clear"]
        self.run_py("bin/save-clear", ["disarm"], CLAUDE_CODE_SESSION_ID=SID_B)
        self.assertEqual(json.loads(self.run_py("bin/save-clear", ["status"]).stdout)["clear"], before)


class ConfirmHelper(Base):
    """bin/save-clear-confirm: presses Enter on the question only when nobody answered it."""

    def show(self, text):
        with open(os.path.join(self.t, "screen.txt"), "w", encoding="utf-8") as f:
            f.write(text)

    def helper(self, secs, **env):
        asking(self)
        e = dict(self.env, SAVE_CLEAR_CONFIRM_POLL="0.05")
        e.update({k: str(v) for k, v in env.items()})
        return subprocess.Popen([PY, os.path.join(ROOT, "bin", "save-clear-confirm"), "%7", str(secs), SID_A],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, cwd=self.proj)

    def done(self, p):
        _, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)

    def enters(self):
        p = os.path.join(self.t, "tmux-calls.jsonl")
        if not os.path.exists(p):
            return 0
        with open(p) as f:
            return sum(1 for ln in f if json.loads(ln)[:1] == ["send-keys"] and "Enter" in json.loads(ln))

    def logged(self):
        p = os.path.join(self.state, "save-clear.log")
        if not os.path.exists(p):
            return ""
        with open(p, encoding="utf-8") as f:
            return f.read()

    def test_dialog_is_found_by_its_header_and_options(self):
        code = LOAD + (
            "m = load('bin/save-clear-confirm')\n"
            "print(json.dumps([m.dialog(t) for t in json.loads(sys.stdin.read())]))\n")
        above = "⏺ Bash(save-clear arm-clear)\n  ⎿ save-clear: mode=tmux target=%7 entrypoint=cli\n     confirm: 6 s. Ask first.\n\n"
        moved = DIALOG.replace("❯ 1. Go ahead", "  1. Go ahead").replace("  2. Wait", "❯ 2. Wait")
        typed = DIALOG.replace("3. Type something.", "3. not yet")
        other = DIALOG.replace("☐ save-clear", "☐ Deploy")
        texts = [above + DIALOG + "\n 05:41:07  ctx 81%\n", above + DIALOG + "\n 05:41:09  ctx 81%\n",
                 above + moved, above + typed, above + other, above + "❯ \n",
                 "\x1b[1m ☐ save-clear\x1b[0m\n\x1b[36m❯ 1. Go ahead\x1b[0m\n  2. Wait\n"]
        r = subprocess.run([PY, "-c", code, ROOT], input=json.dumps(texts), capture_output=True, text=True,
                           encoding="utf-8", env=self.env, cwd=self.proj, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        a, b, mv, ty, ot, none, ansi = json.loads(r.stdout)
        self.assertTrue(a.startswith(" ☐ save-clear") and a.endswith("4. Chat about this"), a)
        self.assertEqual(a, b, "a clock below the question is not a change")
        self.assertNotEqual(a, mv, "moving the selection is a change")
        self.assertNotEqual(a, ty, "typing an answer is a change")
        self.assertEqual((ot, none), ("", ""), "another question, or no dialog: not ours")
        self.assertEqual(ansi, " ☐ save-clear\n❯ 1. Go ahead\n  2. Wait")

    def test_dialog_is_found_with_the_ask_label_header(self):
        # Claude Code 2.1.346 draws the header as "  Ask · save-clear" (no ☐). Before 0.28.3 the helper
        # never saw the question then (log: "the question did not show up in 300 s").
        code = LOAD + (
            "m = load('bin/save-clear-confirm')\n"
            "print(json.dumps([m.dialog(t) for t in json.loads(sys.stdin.read())]))\n")
        ask = DIALOG.replace(" ☐ save-clear", "  Ask · save-clear")
        mention = "  Ask · Deploy\n❯ 1. Go\n  2. Wait\n"
        r = subprocess.run([PY, "-c", code, ROOT], input=json.dumps([ask, mention]), capture_output=True,
                           text=True, encoding="utf-8", env=self.env, cwd=self.proj, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertTrue(got[0].startswith("  Ask · save-clear"), got[0])
        self.assertEqual(got[1], "")

    def test_dialog_is_found_beside_a_side_pane(self):
        # A mod panel drawn to the right of the chat shares the screen rows: the header row reads
        # " ☐ save-clear   │? A154 ...". Before 0.20.1 the helper never saw the question there and the
        # dialog stayed open forever (log: "the question did not show up in 300 s").
        code = LOAD + (
            "m = load('bin/save-clear-confirm')\n"
            "print(json.dumps([m.dialog(t) for t in json.loads(sys.stdin.read())]))\n")
        side = ["? A154 The hook is in the", "folder.  25/11-13:31", "[ Right ] [ Wrong ] Change…", "",
                "? A155 Limit stays 3.", "  why: you chose it.", "[ Right ] [ Wrong ] Change…", ""]
        rows = ("✻ Worked for 24m 30s\n\n" + DIALOG).splitlines()

        def beside(panel):
            return "\n".join(r.ljust(81) + "│" + panel[i % len(panel)] for i, r in enumerate(rows)) + "\n"

        later = side[1:] + side[:1]  # the panel scrolls or gets a new item while the question waits
        r = subprocess.run([PY, "-c", code, ROOT], input=json.dumps([DIALOG, beside(side), beside(later)]),
                           capture_output=True, text=True, encoding="utf-8", env=self.env, cwd=self.proj,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        plain, a, b = json.loads(r.stdout)
        self.assertTrue(plain)
        self.assertEqual(a, plain.rstrip(), "the side pane is cut off; the question is found")
        self.assertEqual(a, b, "the side pane changing is not the user answering")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_no_answer_presses_enter_once_beside_a_side_pane(self):
        self.show("\n".join(r.ljust(81) + "│? A1 note" for r in DIALOG.splitlines()) + "\n")
        p = self.helper(0.4)
        self.done(p)
        self.assertEqual(self.enters(), 1)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_no_answer_presses_enter_once(self):
        self.show(DIALOG)
        p = self.helper(0.4)
        self.done(p)
        self.assertEqual(self.enters(), 1)
        self.assertIn("picked the first option", self.logged())
        # the log says when the question showed up and how long it stayed, so the real wait can be measured
        self.assertIn("the question is on the screen", self.logged())
        self.assertRegex(self.logged(), r"was on the screen for \d+\.\d s")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_an_answer_before_the_wait_ends_presses_nothing(self):
        self.show(DIALOG)
        p = self.helper(5)
        time.sleep(1.0)
        os.unlink(os.path.join(self.t, "screen.txt"))  # answered (from a phone, say): the dialog closes
        self.done(p)
        self.assertEqual(self.enters(), 0)
        self.assertIn("the user answered", self.logged())

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_a_moved_selection_presses_nothing(self):
        self.show(DIALOG)
        p = self.helper(6)
        time.sleep(2.5)  # past the settle time: a change now is the user
        self.show(DIALOG.replace("❯ 1. Go ahead", "  1. Go ahead").replace("  2. Wait", "❯ 2. Wait"))
        self.done(p)
        self.assertEqual(self.enters(), 0)
        self.assertIn("the dialog changed", self.logged())

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_a_question_that_never_shows_up_presses_nothing(self):
        p = self.helper(0.2, SAVE_CLEAR_CONFIRM_APPEAR="0.5")
        self.done(p)
        self.assertEqual(self.enters(), 0)
        self.assertIn("did not show up", self.logged())

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_the_wait_starts_when_the_question_shows_up(self):
        p = self.helper(0.4, SAVE_CLEAR_CONFIRM_APPEAR="20")
        time.sleep(1.5)
        self.assertEqual(self.enters(), 0, "nothing on screen yet")
        self.show(DIALOG)
        self.done(p)
        self.assertEqual(self.enters(), 1)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_a_newer_helper_takes_over_the_pane(self):
        self.show(DIALOG)
        old = self.helper(3)
        time.sleep(1.0)
        new = self.helper(3)
        self.done(old)
        self.done(new)
        self.assertEqual(self.enters(), 1, "one Enter, from the newer helper")
        self.assertIn("a newer helper watches this pane", self.logged())


class DraftDuringTheClear(Base):
    """Text in the prompt, or another dialog, while the helpers press keys (input box of tests/fake_tmux.py)."""
    PID = 4242
    ASKS = "Save and clear now? It goes ahead by itself in 0.3 s."
    QUESTION = ["  Ask \u00b7 save-clear", "", "  " + ASKS, "  \u276f 1. go ahead", "       saves, then clears", "    2. wait", "    3. Type something else"]
    PERMISSION = ["  Bash command", "  rm -rf build", "  Do you want to proceed?", "  \u276f 1. Yes", "    2. No"]

    box, tui = IdleTrigger.box, IdleTrigger.tui

    def log_text(self):
        return read_text(os.path.join(self.state, "save-clear.log"))

    def confirm(self, *sid, **asked):
        asking(self, **dict({"question": self.ASKS, "options": ("go ahead", "wait")}, **asked))
        return self.run_py("bin/save-clear-confirm", ["%7", "0.3", *(sid or [SID_A])], SAVE_CLEAR_CONFIRM_POLL="0.05",
                           SAVE_CLEAR_CONFIRM_APPEAR="0.5")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_the_question_is_answered_only_when_enter_answers_it(self):
        for name, v, answered in (
                ("question alone", {}, True),
                ("draft", {"prompt": "SECRET"}, False),  # Claude Code keeps the keyboard in the prompt (seen live)
                ("draft with only blank rows on the screen", {"prompt": "SECRET\n\n", "rows": 2}, False),
                ("second option selected", {"dialog": [ln.replace("\u276f 1", "  1").replace("  2", "\u276f 2") for ln in self.QUESTION]}, False),
                ("a permission prompt below it", {"above": self.QUESTION + [""] * 20, "dialog": self.PERMISSION}, False),
                ("one without numbers", {"above": self.QUESTION + [""] * 20, "dialog": ["  Trust this?", "  \u276f Yes", "    No"]}, False)):
            with self.subTest(name):
                shutil.rmtree(self.state, ignore_errors=True)
                self.box(**dict({"dialog": self.QUESTION}, **v))
                before = self.tui()
                self.assertEqual(self.confirm().returncode, 0)
                if answered:
                    self.assertTrue(self.tui().get("answered"))
                else:
                    self.assertEqual(self.tui(), before)
                    self.assertIn("nothing pressed", self.log_text())
                self.assertNotIn("SECRET", self.log_text())

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_only_the_question_in_the_transcript_is_answered(self):
        delete = ["  Ask \u00b7 save-clear", "  Delete the project?", "  \u276f 1. Yes", "    2. No"]
        named = ["  Bash command", "  save-clear", "  Do you want to proceed?", "  \u276f 1. Yes", "    2. No"]
        answer = {"type": "user", "timestamp": iso(), "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]}}
        bash = {"type": "assistant", "timestamp": iso(), "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {}}]}}
        for name, dialog, asked, pressed in (
                ("ours", self.QUESTION, {}, True),
                ("a Bash prompt with our name in the command", named, {}, False),
                ("a Bash prompt, and the transcript says so", named, {"then": [answer, bash]}, False),
                ("our question was already answered", self.QUESTION, {"then": [answer]}, False),
                ("another question with our header", delete, {"question": "Delete the project?", "options": ("Yes", "No")}, False),
                ("another question on the screen", delete, {}, False),
                ("other options", self.QUESTION, {"options": ("delete", "wait")}, False)):
            with self.subTest(name):
                shutil.rmtree(self.state, ignore_errors=True)
                self.box(dialog=dialog)
                out = IdleTrigger.notify_file(self)
                if os.path.exists(out):
                    os.unlink(out)
                self.assertEqual(self.confirm(**asked).returncode, 0)
                self.assertEqual(bool(self.tui().get("answered")), pressed, self.log_text())
                self.assertEqual(len(read_text(out).splitlines()), 0 if pressed else 1, "told once")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_an_older_save_clear_does_not_pass_the_session(self):
        d = self.env["SAVE_CLEAR_SESSIONS_DIR"]
        os.makedirs(d)
        for pane, pressed in (("%77", False), ("%7", True)):
            with open(os.path.join(d, "1.json"), "w") as f:
                json.dump({"pid": os.getpid(), "sessionId": SID_A, "tmux": "main:@1." + pane}, f)
            self.box(dialog=self.QUESTION)
            asking(self, question=self.ASKS, options=("go ahead", "wait"))
            self.run_py("bin/save-clear-confirm", ["%7", "0.3"], SAVE_CLEAR_CONFIRM_POLL="0.05")
            self.assertEqual(bool(self.tui().get("answered")), pressed)

    def send(self, status="idle"):
        fake = os.path.join(self.t, "claude-agents")
        with open(fake, "w") as f:  # the process moves to a new session id once /clear was submitted
            f.write(f"#!{PY}\nimport json\nt = json.load(open({os.path.join(self.t, 'tui.json')!r}))\n"
                    f"sid = {SID_NEW!r} if '/clear' in t.get('submitted', []) else {SID_A!r}\n"
                    f"print(json.dumps([{{'kind': 'interactive', 'pid': {self.PID}, 'sessionId': sid, 'status': {status!r}}}]))\n")
        os.chmod(fake, 0o755)
        d = self.env["SAVE_CLEAR_SESSIONS_DIR"]
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{self.PID}.json"), "w") as f:  # a silent background shell
            json.dump({"sessionId": SID_A, "status": "shell"}, f)
        flag = json.dumps({"session_id": SID_A, "mode": "tmux", "target": "%7", "ts": int(time.time() * 1000)})
        return self.run_py("bin/save-clear-send", ["tmux", "%7", SID_A, flag, ""], SAVE_CLEAR_CLAUDE=fake,
                           SAVE_CLEAR_START_DELAY="0", FAKE_TMUX_PANES=f"{self.PID} %7", SAVE_CLEAR_MAX_WAIT="1")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_the_clear_never_submits_a_draft_or_logs_it(self):
        for name, v in (("plain", {"prompt": "SECRET"}), ("first rows blank", {"prompt": "\n\nSECRET"}),
                        ("only blank rows on the screen", {"prompt": "SECRET\n\n", "rows": 2}),
                        ("typed meanwhile", {"intrude": " SECRET"}),
                        ("under a table", {"above": ["\u2502 column 1          \u2502 column 2"] * 15, "prompt": " " * 18 + "SECRET\n"}),
                        ("after something like a terminal reply", {"prompt": "12;40R\nSECRET"}),
                        ("blank row, reply, text", {"prompt": "\n12;40R\nSECRET"}),
                        ("only new lines", {"prompt": "\n\n"})):
            with self.subTest(name):
                shutil.rmtree(self.state, ignore_errors=True)
                self.box(**v)
                self.send()
                self.assertNotIn("submitted", self.tui())
                self.assertNotIn("SECRET", self.log_text())
                if "intrude" not in v:
                    self.assertEqual(self.tui()["prompt"], v["prompt"], "no key at all")

    def resume(self, message, changes="", **v):
        """The resume request after a manual /clear. changes: Python run inside each `claude agents` call, v = tui.json."""
        fake = os.path.join(self.t, "claude-agents")
        p = os.path.join(self.t, "tui.json")
        with open(fake, "w") as f:
            f.write(f"#!{PY}\nimport json\np = {p!r}\nv = json.load(open(p))\n{changes or 'pass'}\n"
                    f"print(json.dumps([{{'kind': 'interactive', 'pid': {self.PID}, 'sessionId': {SID_A!r}, 'status': 'idle'}}]))\n")
        os.chmod(fake, 0o755)
        self.box(**v)
        out = IdleTrigger.notify_file(self)
        flag = json.dumps({"ts": int(time.time() * 1000) - 50000, "resume": True, "followup": True})
        self.run_py("bin/save-clear-send", ["tmux", "%7", SID_A, flag, ""], SAVE_CLEAR_CLAUDE=fake,
                    SAVE_CLEAR_START_DELAY="0", FAKE_TMUX_PANES=f"{self.PID} %7", SAVE_CLEAR_RESUME_MESSAGE=message)
        return self.tui(), self.log_text() + read_text(out)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_enter_is_never_pressed_twice_for_the_resume_request(self):
        t, log = self.resume("go on", stash="go on")
        self.assertEqual((t["submitted"], t["prompt"]), (["go on"], "go on"), "the user's own draft, back from the stash")
        self.assertIn("left for the user", log)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_enter_needs_the_typed_text_to_the_letter_and_nothing_is_quoted(self):
        for name, change, v in (("other spaces", "if v['prompt']: v['prompt'] = 'S E C R E T task info'; json.dump(v, open(p, 'w'))", {}),
                                ("more text", "", {"intrude": " private"}), ("a new line", "", {"intrude": "\n"})):
            with self.subTest(name):
                shutil.rmtree(self.state, ignore_errors=True)
                t, log = self.resume("SECRET task info", change, **v)
                self.assertNotIn("submitted", t)
                self.assertIn("Enter not sent", log)
                for word in ("SECRET", "S E C", "private"):
                    self.assertNotIn(word, log)

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_a_silent_background_shell_does_not_hold_the_clear(self):
        self.box()
        self.send(status="busy")  # what `claude agents` says for it
        self.assertEqual(self.tui()["submitted"][0], "/clear", self.log_text())

    def test_the_input_box_is_read_beside_a_side_pane(self):
        sys.path.insert(0, os.path.join(ROOT, "lib"))
        from common import prompt_block
        rows = ["\u23fa earlier", "", "\u2500" * 40, "\u276f first line", "", "  third line", "\u2500" * 40, "  auto mode on"]
        screen = "\x1b[0m" + "\n".join(r.ljust(40) + "\u2502 A12 note" for r in rows)
        self.assertEqual(prompt_block(screen), "first line third line")
        hint = screen.replace("first line", "\x1b[2mTry this\x1b[0m  ").replace("third line", "          ")
        self.assertEqual(prompt_block(hint), "")
        # as 2.1.358 draws it: the panel stops above the box, which is as wide as the window
        chat = ["some reply".ljust(40) + "\u2502 A12 note"] * 20
        box = ["\u2500" * 50 + " name \u2500", "\u276f\u00a0", "\u2500" * 57, "  auto mode on"]
        self.assertEqual(prompt_block("\n".join(chat + box)), "")
        box[1] = "\u276f " + " " * 45 + "text under the panel"
        self.assertEqual(prompt_block("\n".join(chat + box)), "text under the panel")
        # a border in the text rows only is the user's text
        box[1] = "\u276f ".ljust(40) + "\u2502 mine"
        self.assertIn("mine", prompt_block("\n".join(chat + box)))


def text_reply(text, offset_s=0):
    return {"type": "assistant", "timestamp": iso(offset_s), "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}


def human(text, offset_s=0):
    return {"type": "user", "timestamp": iso(offset_s), "message": {"role": "user", "content": text}}


class NotWhileReading(Base):
    """0.19.0 (review item S04): the automatic save-clear no longer wipes a reply the user is reading, no
    longer jumps ahead of a queued message, re-arms at most once, and asks "clear now?" before the save."""

    def transcript(self, *rows, tokens=160000):
        p = os.path.join(self.proj, "t.jsonl")
        with open(p, "w") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": iso(-600), "message": {"usage": {
                "input_tokens": 10, "cache_read_input_tokens": tokens - 10}}}) + "\n")
            for r in rows:
                f.write(json.dumps(r) + "\n")
        return p

    def cap(self, tp, last="", **env):
        return self.run_py("hooks/context_cap.py",
                           stdin={"session_id": SID_A, "transcript_path": tp, "last_assistant_message": last},
                           CLAUDE_CODE_ENTRYPOINT="cli", **env)

    def write_flag(self, **extra):
        os.makedirs(self.flag_path("clear"), exist_ok=True)
        f = {"session_id": SID_A, "mode": "manual-test", "target": "", "key": SID_A,
             "ts": int(time.time() * 1000) - 5000}
        f.update(extra)
        with open(self.flag_path(f"clear/{SID_A}.json"), "w") as fh:
            json.dump(f, fh)

    def stop(self, tp, **env):
        return self.run_py("hooks/stop.py", stdin={"session_id": SID_A, "transcript_path": tp}, **env)

    def common(self, expr, tp):
        code = (f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'lib')!r}); import common; "
                f"print(repr({expr}))")
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True, encoding="utf-8",
                           env=dict(self.env, TP=tp), cwd=self.proj, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return ast.literal_eval(r.stdout.strip())

    # ----- 1) not right after a long reply, not while a message waits in the queue -----

    def test_queue_is_rebuilt_from_the_queue_records(self):
        q = lambda c, op="enqueue", **kw: dict({"type": "queue-operation", "operation": op, "timestamp": iso(),
                                               "content": c}, **kw)
        tp = self.transcript(q("first"), {"type": "queue-operation", "operation": "dequeue", "timestamp": iso()},
                             q("<task-notification>x</task-notification>"), q("second"), q("third"),
                             q("third", "remove", reason="absorbed_mid_turn"))
        self.assertEqual(self.common("common.queued_user_messages(__import__('os').environ['TP'])", tp), ["second"])
        tp = self.transcript(q("first"), {"type": "queue-operation", "operation": "popAll", "timestamp": iso()})
        self.assertEqual(self.common("common.queued_user_messages(__import__('os').environ['TP'])", tp), [])
        # An item that left with no record made the next dequeues take the wrong ones (Meridian, 16/12/2026):
        # a queued text that later shows up as the user's message was delivered.
        deq = {"type": "queue-operation", "operation": "dequeue", "timestamp": iso()}
        tp = self.transcript(q("stale, never recorded as gone"), q("ahh abriu"), q("pode postar no discord"),
                             deq, deq, human("ahh abriu\npode postar no discord", -10))
        self.assertEqual(self.common("common.queued_user_messages(__import__('os').environ['TP'])", tp), [])
        tp = self.transcript(q("stale"), q("still waiting"), deq)
        self.assertEqual(self.common("common.queued_user_messages(__import__('os').environ['TP'])", tp),
                         ["still waiting"])

    def test_reply_chars_count_only_since_the_users_last_message(self):
        tp = self.transcript(human("old", -50), text_reply("x" * 5000, -40), human("new", -30),
                             text_reply("y" * 700, -20), {"type": "user", "timestamp": iso(-10), "message": {
                                 "content": [{"type": "tool_result", "content": "z" * 9000}]}},
                             text_reply("w" * 300, -5))
        self.assertEqual(self.common("common.reply_chars(__import__('os').environ['TP'])", tp), 1000)

    def test_cap_does_not_ask_while_a_message_waits_in_the_queue(self):
        tp = self.transcript(human("go", -60), text_reply("done", -50),
                             {"type": "queue-operation", "operation": "enqueue", "timestamp": iso(-5),
                              "content": "and one more thing"})
        self.assertEqual(self.cap(tp).stdout, "", "answering the queued message comes first")
        with open(tp, "a") as f:
            f.write(json.dumps({"type": "queue-operation", "operation": "dequeue", "timestamp": iso()}) + "\n")
        self.assertIn('"block"', self.cap(tp).stdout, "asked once the queue is empty")

    def test_cap_waits_after_a_long_reply_at_most_3_turns(self):
        tp = self.transcript(human("explain it all", -60), text_reply("long " * 400, -50))
        for i in range(3):
            self.assertEqual(self.cap(tp).stdout, "", f"long reply {i + 1}: the user is reading")
        self.assertIn('"block"', self.cap(tp).stdout, "the 4th long turn in a row asks anyway")
        with open(self.flag_path("save-clear.log")) as f:
            self.assertIn("this reply is long", f.read())

    def test_cap_waits_after_a_long_reply_however_far_over_the_limit(self):
        rows = (human("explain it all", -60), text_reply("long " * 400, -50))
        self.assertEqual(self.cap(self.transcript(*rows, tokens=300000)).stdout, "", "the user is reading")

    def test_cap_counts_a_reply_the_transcript_does_not_have_yet(self):
        tp = self.transcript(human("explain it all", -60), text_reply("ok", -50))
        self.assertEqual(self.cap(tp, last="long " * 400).stdout, "", "length from the hook input")
        self.assertIn('"block"', self.cap(tp, last="ok").stdout)

    def test_cap_asks_after_a_short_reply(self):
        tp = self.transcript(human("explain it all", -60), text_reply("long " * 400, -50))
        self.assertEqual(self.cap(tp).stdout, "")
        tp = self.transcript(human("ok, thanks", -10), text_reply("You are welcome.", -5))
        out = json.loads(self.cap(tp).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn('save-clear" ask`', out["reason"], "step 0 asks first")
        self.assertFalse(os.path.exists(self.flag_path(f"cap/{SID_A}.defer")), "the wait count starts over")

    def test_long_reply_threshold_can_change(self):
        tp = self.transcript(human("hi", -60), text_reply("x" * 400, -50))
        self.assertIn('"block"', self.cap(tp).stdout)
        os.unlink(self.flag_path(f"cap/{SID_A}.json"))
        self.assertEqual(self.cap(tp, SAVE_CLEAR_LONG_REPLY_CHARS="300").stdout, "")

    def test_stop_hook_counts_a_message_queued_before_the_save(self):
        tp = self.transcript({"type": "queue-operation", "operation": "enqueue", "timestamp": iso(-120),
                              "content": "do not clear yet, answer this first"})
        self.write_flag()
        out = json.loads(self.stop(tp).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("answer this first", out["reason"])

    def test_long_answer_after_the_save_is_not_wiped(self):
        self.write_flag(deltas=1, rearms=1)
        tp = self.transcript(human("one more thing", -60), text_reply("detail " * 400, -30))
        r = self.stop(tp)
        self.assertNotIn('"block"', r.stdout)
        self.assertIn("not cleared - the last answer is long", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "called off, not started")

    def test_short_answer_after_the_save_clears(self):
        self.write_flag(deltas=1, rearms=1)
        tp = self.transcript(human("one more thing", -60), text_reply("Done.", -30))
        self.assertIn("automatic /clear as soon as the session is free", self.stop(tp).stdout)

    # ----- 2) re-armed at most once -----

    def test_rearm_works_once_then_calls_the_clear_off(self):
        self.write_flag()
        r = self.run_py("bin/save-clear", ["rearm", SID_A])
        self.assertIn("round 1", r.stdout)
        with open(self.flag_path(f"clear/{SID_A}.json")) as f:
            self.assertEqual(json.load(f)["rearms"], 1)
        r = self.run_py("bin/save-clear", ["rearm", SID_A])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not re-armed", r.stdout)
        self.assertIn("no loop", r.stdout)
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")))

    def test_subagent_rearm_is_outside_the_single_rearm(self):
        # 0.20.0: a subagent result neither uses up nor is refused by the single re-arm.
        self.write_flag(rearms=1)
        r = self.run_py("bin/save-clear", ["rearm", SID_A, "--subagents"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("re-armed", r.stdout)
        self.assertNotIn("not re-armed", r.stdout)
        with open(self.flag_path(f"clear/{SID_A}.json")) as fh:
            f = json.load(fh)
        self.assertEqual((f.get("rearms"), f.get("agent_rounds")), (1, 1))
        self.write_flag()
        self.run_py("bin/save-clear", ["rearm", SID_A, "--subagents"])
        with open(self.flag_path(f"clear/{SID_A}.json")) as fh:
            self.assertEqual(json.load(fh).get("rearms", 0), 0, "not counted")

    def test_second_message_after_the_save_is_recorded_without_re_arming(self):
        self.write_flag(rearms=1, deltas=1)
        tp = self.transcript(human("and also this", 1))
        out = json.loads(self.stop(tp).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("and also this", out["reason"])
        self.assertIn("## After the save", out["reason"])
        self.assertIn("Do not re-arm", out["reason"])
        self.assertNotIn(" rearm ", out["reason"])
        self.assertFalse(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "called off: no loop")
        self.assertEqual(self.stop(tp).stdout.strip(), "", "nothing left to block on the next stop")

    def test_subagent_result_after_a_re_arm_still_re_arms(self):
        # 0.20.0: subagents are outside the single re-arm.
        self.write_flag(rearms=1)
        tp = self.transcript(notification("a456", 'Agent "fix the bug" completed'))
        out = json.loads(self.stop(tp).stdout)
        self.assertIn("a456", out["reason"])
        self.assertIn(f"rearm {SID_A} --subagents", out["reason"])
        self.assertNotIn("Do not re-arm", out["reason"])
        self.assertTrue(os.path.exists(self.flag_path(f"clear/{SID_A}.json")), "flag kept")

    def test_long_reply_default_is_800_characters(self):
        tp = self.transcript(human("hi", -60), text_reply("x" * 900, -50))
        self.assertEqual(self.cap(tp).stdout, "", "900 chars: the user is reading")
        tp = self.transcript(human("hi", -60), text_reply("x" * 700, -50))
        self.assertIn('"block"', self.cap(tp).stdout, "700 chars: short enough")

    # ----- 3) "clear now?" before the save -----

    def ask(self, aged_ms=0, **env):
        """`save-clear ask` in a tmux pane whose check passes; the helper start is only recorded."""
        code = LOAD + (
            "m = load('bin/save-clear')\n"
            "m.check = lambda *a: (0, 'ok: target runs this session')\n"
            "started, real = [], m.subprocess.Popen\n"
            "def popen(cmd, *a, **kw):\n"
            "    if any('save-clear-confirm' in str(c) for c in cmd):\n"
            "        return started.append(cmd)\n"
            "    return real(cmd, *a, **kw)\n"
            "m.subprocess.Popen = popen\n"
            "rc = m.main(json.loads(sys.argv[2]))\n"
            "print('STARTED=' + json.dumps(started))\n"
            "sys.exit(rc)\n")
        e = dict(self.env, CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli", TMUX_PANE="%7")
        e.update({k: str(v) for k, v in env.items()})
        out = {}
        for cmd in (["ask"], ["arm-clear"]):
            if cmd == ["arm-clear"] and aged_ms:  # the user answered the question hours after it was asked
                mark = os.path.join(self.state, "asked", SID_A + ".json")
                with open(mark, encoding="utf-8") as f:
                    m = json.load(f)
                m["ts"] -= aged_ms
                with open(mark, "w", encoding="utf-8") as f:
                    json.dump(m, f)
            r = subprocess.run([PY, "-c", code, ROOT, json.dumps(cmd)], capture_output=True, text=True,
                               encoding="utf-8", env=e, cwd=self.proj, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            out[cmd[0]] = (r.stdout.split("STARTED=")[0], json.loads(r.stdout.split("STARTED=")[-1]))
        return out

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_ask_comes_before_the_save_and_arm_clear_does_not_ask_again(self):
        out = self.ask()
        text, started = out["ask"]
        line = next(ln for ln in text.splitlines() if ln.startswith("ask:"))
        self.assertIn("Before saving anything", line)
        self.assertIn('header exactly "save-clear"', line)
        self.assertIn("do NOT arm any clear, but still save", line)
        self.assertNotIn("save nothing", line)
        [cmd] = started
        self.assertEqual((os.path.basename(cmd[1]), cmd[2:]), ("save-clear-confirm", ["%7", "6", SID_A]))
        text, started = out["arm-clear"]
        self.assertIn("mode=tmux", text)
        self.assertNotIn("confirm:", text, "asked once, before the save")
        self.assertIn("end the turn now", text)
        self.assertEqual(started, [], "no second helper")
        self.assertFalse(os.path.exists(os.path.join(self.state, "asked", SID_A + ".json")), "mark used up")

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_arm_clear_does_not_ask_again_when_the_first_answer_took_hours(self):
        # 15/12: the question stayed open 3.5 h; the old 20-minute limit made arm-clear ask a second time.
        out = self.ask(aged_ms=4 * 3600 * 1000)
        text, started = out["arm-clear"]
        self.assertNotIn("confirm:", text)
        self.assertEqual(started, [])

    @unittest.skipIf(NO_TMUX, NO_TMUX_WHY)
    def test_ask_with_the_question_off_goes_straight_to_the_save(self):
        out = self.ask(SAVE_CLEAR_CONFIRM_SECONDS="0")
        self.assertIn("no question here (confirm_seconds is 0)", out["ask"][0])
        self.assertEqual(out["ask"][1], [])

    def test_ask_outside_tmux_or_in_the_app_asks_nothing(self):
        r = self.run_py("bin/save-clear", ["ask"], CLAUDE_CODE_SESSION_ID=SID_A, CLAUDE_CODE_ENTRYPOINT="cli")
        self.assertIn("no question here (not in a tmux pane)", r.stdout)
        r = self.run_py("bin/save-clear", ["ask"], CLAUDE_CODE_SESSION_ID=SID_A,
                        CLAUDE_CODE_ENTRYPOINT="claude-desktop", TMUX_PANE="%3")
        self.assertIn("no question here", r.stdout, "an inherited pane that the check cannot prove asks nothing")
        self.assertFalse(os.path.exists(os.path.join(self.state, "asked")))

    def test_cap_and_skill_point_to_step_0(self):
        with open(os.path.join(ROOT, "skills", "save-clear", "SKILL.md"), encoding="utf-8") as f:
            skill = f.read()
        self.assertIn("0. **Save-and-clear mode only: ask first.**", skill)
        self.assertIn("save-clear ask", skill)


if __name__ == "__main__":
    unittest.main()
