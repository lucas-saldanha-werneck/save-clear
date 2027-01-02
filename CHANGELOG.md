# Changelog

Versions are the `version` in `.claude-plugin/plugin.json`. Newest first.

## 0.33.0 (2027-01-02)

Idle trigger:

- Fix: the clock is the last message of the conversation (or a compaction), not the transcript file's time. Claude Code adds bookkeeping records to the file for hours, so an idle session looked active until Claude Code compacted it, and the same skip was logged again and again.
- A run waits up to 105 seconds for a session that is about to reach the limit, so it acts on the minute.
- Fix: a session with only silent background shells (a server, a listener) was skipped without a word, because `claude agents` calls it `busy`. The `/clear` helper knows the difference too.
- A subagent that did not report yet holds the save, however long it has been silent. So does a dialog, a message of yours in the queue, output still being written, a key pressed in the last minute, or a status this version does not know.
- Clock, work, keys and pane are checked again right before typing and right before Enter. Once the pane is not this session's any more, no key is sent, not even to erase.
- A draft in the prompt (also one put aside with Ctrl+S) or an open dialog: no key is pressed, one notification per idle stretch.
- Every session past the limit that is not asked gets one log line per reason and idle stretch. A session open in several processes is looked at in each of them.
- Megabytes of bookkeeping after the last reply no longer hide the context size or an earlier request.

Every helper that presses keys:

- Fix: a draft whose first rows are blank, or a tall one showing only blank rows, looked like an empty prompt.
- Fix: the "clear now?" helper pressed Enter with a draft in the prompt, which sent the draft, or on another dialog that looked like the question (a Bash prompt whose command was `save-clear`). It now needs the question in the session's transcript, alone on the screen, with its first option selected. Otherwise it leaves it to you and notifies once.
- Fix: Enter is never pressed a second time for the resume request. A draft with the same words, back from Claude Code's stash, was sent.
- Fix: a prompt whose first row looked like a terminal's reply lost characters from its end. Only a prompt with that one row is erased.
- Before Enter the prompt must hold the typed text to the letter. Different spaces or an extra line used to pass.
- The log no longer holds text from the prompt or from your messages, and only you can read the file.

Summaries:

- "TODO correct typo", "confirmed: started and is still running", "em aberto", "en espera" and the like keep a request open. "hecho todo" closes it, "no he hecho todo" does not.

## 0.32.1 (2027-01-02)

- Unfinished statuses such as "still open", "started working on it" or "TODO add tests" keep a request open. When a status is unclear, the item stays listed: an item that comes back is marked, one that closes by mistake is lost.
- "Server started successfully", "verified that the tests still pass" and the Spanish "todo funciona" close it.

## 0.32.0 (2027-01-02)

- Each open request and each "always" rule now travels with its own case-sensitive quote. Request bullets count under any subheading in the request list. The script marks anything it puts back.
- A "What was done" entry can cite evidence or close several items. Each needs its id and identifying words from the request or button answer outside the question. Exact quotes distinguish punctuation and can wrap onto another line even with a pipe. Negated, doubtful or unfinished statuses ("not done", "maybe", "in progress") keep items open; an explanation after "done" does not. The check names missing task rules without restoring them.
- Completion checks use transcripts already read for proof when checking for id collisions. They no longer read the rest of the history just to close a current request.
- Two optional sections keep Claude's unfinished promises and recent answers or test results. The script fills in ids, carries missing notes forward and shows them in `dir --project`. The resume names promises separately from your requests.
- With no current transcript, or when a search limit leaves a listed line unproven, the summary says `quotes_checked: no`. Unchecked requests stay visible and unproven rules go to "Not confirmed by the user". If the check fails, the script warns you and recovers earlier lists where possible.
- Rewrites preserve subheadings, tables and unrecognized notes. Settled results keep code such as `user->login()` intact before the spaced arrow. Long filenames and spaces inside promises no longer interfere with saving.

## 0.31.0 (2026-12-31)

- Standing rules and open requests now come from what you really said, checked by script. Before, a summary written after a compaction took them from the compaction's summary and each save copied the rules of the save before, so a guess of Claude, or an answer about one task, became "the user's rule, always".
- New `save-clear messages`: your real messages (typed, queued, button answers) from the transcript, in pages, each with date and id. Works across a compaction.
- `arm-resume` checks each rule and request: your exact words, date, message id and, for a rule, its scope. A line that fails is named with its fix and the resume is not armed; on the third try the script moves what still fails to `## Not confirmed by the user` and arms, so a save is never blocked. "always" needs words that say so.
- Lines carried from earlier summaries are checked in the transcripts they came from. Summaries from before this version are looked up on the next save. A proven request or "always" rule that vanished is put back; an unproven one no longer is.
- The summary says whether the session compacted, and one that names a `COMPACT-SUMMARY-*` file is refused.
- `dir --project` uses the snapshot that opened the session as `previous_snapshot` and marks its rules and requests `proven` or `NOT proven`.
- The resume tells the next session that only the quoted lines are your rules, and that the quote wins over the rule next to it.
- Limits: a quote proves the words, not the meaning; Claude Code's own compaction is not controlled. See the README.

## 0.30.0 (2026-12-31)

- New option `clear_needs_link` (off by default): the automatic `/clear` happens only when the summary has a link (`summary_url:`) to go back to. Without one the summary is still saved, the conversation stays on the screen, and the reply says why.
- Fix: the automatic save could ask "clear now?" right after a long reply. The Stop hook counted the reply from the transcript, which can still lack it at that moment; it now also reads the length from the hook input.
- Change: a long reply again delays the request up to 3 turns, however far over the limit (undoes 0.29.1). If Claude Code compacts before the save, raise its auto-compact window or lower `context_cap_tokens`.
- Fix: the "pending questions" message after a resume was dropped when another Stop hook sent the session back to work. It now waits for that turn to end (15 minutes at most).

## 0.29.1 (2026-12-30)

- Fix: a long reply no longer delays the "save now" request once the context is 15% over the limit. Before, it could wait 3 turns in a row, and a session grew from 258k to 347k tokens and was compacted before it was saved.

## 0.29.0 (2026-12-30)

- New: the summary keeps a list of what you asked for and is not done yet (`## Requests not done yet`), in your own words. It is carried from summary to summary: an item leaves only when it is done, with proof, or when you cancel it. Before, a request could be read, written down and then lost at the next clear (30/12: asked at 08:15, forgotten, asked again at 17:43).
- `save-clear dir --project` prints the open requests of the previous summary, and the resume tells Claude to name each open request.
- `arm-resume` puts a request back on the list by itself when its words are nowhere in the new summary, and prints a `check:` line about it (also when the section is missing). It never stops the save or the clear.
- Fix: a message with an image, sent while Claude was working, broke the Stop hook (`'list' object has no attribute 'strip'`), so the automatic clear did not happen (6 times on 28 and 30/12).

## 0.28.10 (2026-12-24)

- Change (desktop app): save-clear no longer turns Remote Control off to clear a session. Turning it back on now opens a confirmation dialog on the computer, so with nobody there it stayed off. `request` queues the resume, prints `RC-ON`, and the session calls `clear_session` with Remote Control on; if the app refuses, Remote Control stays on and the reply is "You can /clear now." `RC-OFF-SELF` and `RC-KEEP` are gone: with nothing to turn back on, a relay that is not listening is handled like any other session. Requests queued by an older version still get Remote Control turned back on. That the app accepts this comes from reading its code (19.39161.7); not tried live.

## 0.28.9 (2026-12-22)

- Change: when the relay was turned off with `save-clear-relay off`, the reply now says so, with the day it was turned off, and offers to turn it on. Before, it only said "You can /clear now", so a relay left off for weeks looked like a save-clear that did not work.

## 0.28.8 (2026-12-19)

- Change: when the automatic save-clear asks "clear now?" and the answer is "wait" (or anything but "go ahead", or the question times out unseen), it still saves the memory and the summary; it only skips the clear. Before, it saved nothing, so a full session could end with nothing saved (3 sessions on 13-14/12). The question text, step 0 of the skill and the context-limit hook say the same now.

## 0.28.7 (2026-12-17)

- New: after a /clear you type yourself in a terminal (tmux), the summary shows up by itself. Before, it was loaded but waited for your next message ("Send any message (e.g. ok) to see it"), so it looked like it had not come in. The SessionStart hook hands the resume request to the same helper the automatic clear uses (this session in the pane, idle, empty prompt, you wrote nothing). The automatic clear leaves a marker right before its /clear, so the request is never typed twice. The desktop app and the phone are unchanged.

## 0.28.6 (2026-12-17)

- Fix: a message the user sent long before the save no longer calls the automatic /clear off as "arrived after the save", and typing "save-clear" again no longer hits the same wall. The waiting-queue check rebuilt Claude Code's queue from its records; when one item left the queue with no record, each later "dequeue" took the wrong item and an already-read message stayed "waiting" forever (seen 16/12, read 25 min before the save). A queued text that later shows up as the user's message now counts as delivered.

## 0.28.5 (2026-12-15)

- Fix: the "clear now?" question still went unanswered in long sessions ("the question did not show up in 300 s", 5 times on 15/12 after 0.28.3). Claude Code keeps the plugin copy a session started with, so those sessions ran the 0.28.1/0.28.2 helper, which did not know the "Ask · save-clear" header; the question was on the screen every time. `save-clear` now starts the confirm helper from the newest installed copy, and that log line names the helper's version.
- Fix: the background mode (`claude --bg`) now erases the terminal's DA1/DA2 answer (`?64;1;2;4;6;17;18;21;22;52c>64;2500;0c`) from the prompt with the same strict rule as 0.28.4, instead of treating it as a draft.

## 0.28.4 (2026-12-15)

- Fix: the automatic /clear no longer waits forever when the prompt holds only the terminal's own answer to "who are you?" (text like `?64;1;2;4;6;17;18;21;22;52c>64;2500;0c`, which lands there when a terminal answers late, for example after tmux or iTerm re-attached on a busy Mac). That text is not a draft: save-clear (and the idle trigger) now erase it, only when the whole prompt matches the strict DA/cursor-report shape, and carry on. Any other text is still treated as the user's draft and never touched.

## 0.28.3 (2026-12-15)

- Fix: the "save and clear now? It goes ahead by itself in 10 s" question stayed open until the user answered. Claude Code 2.1.346 draws the question's header as "Ask · save-clear" (not " ☐ save-clear"), the helper only knew the second form and logged "the question did not show up in 300 s" (59 times). It now accepts both.

## 0.28.2 (2026-12-15)

- Fix: the user was asked twice ("save and clear now?" before the save, "clear now?" after it). The mark that tells `arm-clear` the question was already asked expired after 20 minutes; if the user took longer to answer the first question (3.5 h on 15/12) the second one came. The mark now lasts 12 h, and an `ask` that asks nothing removes it.

## 0.28.1 (2026-12-14)

- Fix: a message that only asks for the save-clear ("save-clear", "salvalimpa", "save and clear", "checkpoint") no longer counts as "a message after the save". With `arm-clear --now` the user's own request fell inside the 15 s margin, blocked the Stop hook, counted again after the re-arm and the automatic clear was called off.
- The helper's "waiting: draft" log line now shows the text it saw in the prompt, so a 20-minute draft wait can be explained.

## 0.28.0 (2026-12-11)

- Snapshot keeps standing rules: new `## Standing rules of this session` section (each rule one line with its scope, earlier rules carried over) so privacy, never-close and style rules survive the clear.
- Snapshot front matter carries `transcript:` (the .jsonl of the cleared session); `save-clear dir --project` prints it.

## 0.27.0 (2026-12-07)

- Fix: git state and other environment notes go only in the snapshot, never in the reply; unchecked items or an open question take at most one short line before the closing line, in the user's language; the fixed form also applies after a subagent result.
- Evals: the rubrics accept one short line before the closing line and still fail extra paragraphs.

## 0.26.0 (2026-12-07)

- Fix: notes (git state, running subagent, warnings, open questions) go before the closing line of the save reply, never after it, and the reply opens with the fixed form; the resume reply is the last topic plus one short paragraph; the verify step reads the snapshot back with Read.
- Evals: `message-after-save-add-only-new` and `subagent-result-before-clear` load the skill first, and the prompt's `rearm` runs with the scaffolded session id (the eval session has its own).

## 0.25.0 (2026-12-07)

- Fix: the reply of the save ends at the closing line ("You can /clear now." / "clearing by itself in a moment."): no extra paragraphs, no repeating an open question; and it is written in the user's language (or the `language:` line of `save-clear dir`).
- Evals: three follow-up cases (`message-after-save-add-only-new`, `second-rearm-called-off`, `subagent-result-before-clear`) now get a scaffold that creates the earlier snapshot and the pending clear on disk (the workflow passes `--scaffold`); `arm-resume-warning-not-delivered` judges the real helper output instead of a narrated warning; the `table-numbers-kept` grader also accepts "Plano M".

## 0.24.0 (2026-12-07)

- Fix: the 0.23.0 fallback also covers the state folder when it comes from the plugin data folder (`CLAUDE_PLUGIN_DATA`) or the saved pointer, not only the default under your home. If that folder cannot be written (for example the lock file of `arm-resume` in a sandboxed run), state goes to `./.save-clear/state` and `save-clear dir` prints a `note:` line. A `SAVE_CLEAR_STATE_DIR` you set is never replaced.

## 0.23.0 (2026-12-07)

- Fix: when the default folders under your home (`~/.claude/snapshots`, `~/.claude/state/save-clear`) cannot be written (a sandboxed run, a read-only home), save-clear now falls back to `./.save-clear/` in the working directory and `save-clear dir` prints a `note:` line saying so. Nothing changes when the default folder works, or when you set `snapshot_dir` / `SAVE_CLEAR_STATE_DIR` yourself.
- New: `.github/workflows/evals.yml`, a manual-only (`workflow_dispatch`) run of the `evals/` suite on a macOS runner with one run per case; it needs the repository secret `CLAUDE_CODE_OAUTH_TOKEN`.

## 0.22.0 (2026-12-07)

- New: `evals/`, a draft suite of 20 cases for `claude plugin eval` (situations from real use, with what must and must not happen), plus `evals/judge-codex.sh` for a second judge from another lab. Local-only: not run in CI. The eval sandbox currently blocks the snapshot write (see `evals/README.md`), so there is no valid result yet.
- SKILL.md frontmatter `version` now matches the plugin version.

## 0.21.0 (2026-12-06)

Shorter skill, same behaviour. The SKILL.md went from 21,603 to about 10,200 characters: duplicate sections (the summary list before the steps, Purpose, Prerequisites, Limitations, Examples) are gone, and the fixed parts moved into the scripts.

- `save-clear dir --project <slug>` also prints `snapshot_path`, `session_id`, `previous_snapshot` (newest snapshot of that project) and `git: <hash> clean|dirty`. Plain `save-clear dir` prints the same as before.
- `save-clear-relay ensure` and `request` now end every refusal with a `NEXT:` line saying what to do or tell the user, so the skill no longer lists each exit code. Exit codes are unchanged.
- Step numbers are unchanged (the hooks still point to step 8).

## 0.20.1 (2026-11-29)

- Fix: the "clear now?" question stayed open forever when a side pane (a mod panel such as assumptions or plan) was drawn beside the chat. The panel's text shares the screen rows, so the header row was not " ☐ save-clear" alone and the helper logged "the question did not show up in 300 s". The helper now cuts each row at the side pane's border before it looks for the question, and a change in the panel no longer counts as the user answering.

## 0.20.0 (2026-11-28)

Three limits of 0.19.0 changed, as decided by the maintainer.

- A "long reply" now starts at 800 characters (was 1500, `SAVE_CLEAR_LONG_REPLY_CHARS`): the context-limit hook waits after it, and a long answer after a post-save message calls the clear off.
- The "clear now?" question comes back after the context grows another 25k tokens (was 50k).
- Subagents are outside the single re-arm: a subagent result after the save is recorded and re-armed with `save-clear rearm <id> --subagents` even when the request was re-armed once already, and does not use up the single re-arm. Their own limit stays (20 rounds, `agent_rounds`).

## 0.19.0 (2026-11-28)

The automatic save-clear no longer wipes a reply you are still reading, and no longer loops. Why: in 4 sessions the clear came while the user was reading a long answer ("enquanto estou lendo o texto grande a sessão faz o save-clear"), jumped ahead of a message waiting in the queue ("nao faça o clear agora, prioridade na resposta do meu prompt"), re-armed 5 times in a row, and the 6-second "clear now?" question only showed up after the whole save.

- Not right after a long reply, not ahead of a queued message. The context-limit hook (`hooks/context_cap.py`) does not ask for a save-clear while a message from you waits in Claude Code's queue (rebuilt from the transcript's `queue-operation` records, new `queued_user_messages`), nor right after a long reply (1500 characters or more of Claude's text since your last message, `SAVE_CLEAR_LONG_REPLY_CHARS`): it asks at the end of a shorter turn, at most 3 turns later. The Stop hook and the helper also count a message queued before the save. After a message round, a long answer calls the clear off instead of wiping it.
- Re-armed at most once. The automatic `/clear` is re-armed at most once in all (`MAX_REARMS`), whatever the reason: the helper finding the session busy (it used to re-arm up to 5 times), a message after the save (up to 3 rounds before) or a subagent result (up to 20). The next time the clear is called off: the Stop hook blocks once so Claude records what came after under `## After the save`, without re-arming; `save-clear rearm` refuses a second re-arm the same way; the helper gives up and notifies.
- "Clear now?" before the save. New `save-clear ask`, the skill's new step 0 in save-and-clear mode: in tmux it starts the 6-second helper and tells Claude to ask before anything is saved. "Wait" saves nothing and clears nothing; "go ahead" (or no answer) runs the save, and `arm-clear` does not ask again (a mark in `state/asked/`, valid 20 minutes). The context-limit request now points to step 0. Without step 0, `arm-clear` still asks after the save as in 0.18.

## 0.18.1 (2026-11-26)

- `bin/save-clear-confirm` logs the moment the question shows up on the screen (seconds after the arm) and, when it goes ahead by itself, how long the question was on the screen. Why: a user felt the wait was shorter than the setting, and the log only had the arm time and the Enter time, so the real wait could not be measured.

## 0.18.0 (2026-11-26)

- New option `confirm_seconds` (on by default, 6 seconds; `0` turns it off; terminal sessions in tmux only, not the desktop app): before the automatic `/clear`, Claude asks "clear now?" with AskUserQuestion. With no answer after that many seconds, the new helper `bin/save-clear-confirm` presses Enter in the pane, which picks "go ahead"; "wait" runs the new `save-clear disarm`, which keeps the conversation on screen with the summary saved. `save-clear arm-clear --now` skips the question (the user just asked for the clear). Why: an automatic clear wiped the screen while the user was still reading a long answer. Claude Code's own question timeout does not fit: 60 s at least, and never with Remote Control connected.
- `save-clear arm-clear` tries the target check again (3 times in all) when the session list cannot be read (`cannot-list`: `claude agents --json` too slow on a busy machine) or the check does not answer in 30 s. Before, one slow moment turned the automatic `/clear` into "type /clear yourself" (seen on 23/11/2026 with a load average of 156), and a check that hung ended `arm-clear` with a traceback.
- The Stop hook now logs when it drops a clear request older than 15 minutes (it used to drop it silently).

## 0.17.2 (2026-11-25)

- T3 Code (github.com/pingdotgg/t3code) support. T3 runs Claude Code in SDK mode (`CLAUDE_CODE_ENTRYPOINT=t3-code`, `T3CODE_THREAD_ID`, no tty), so `arm-clear` used to pick the desktop app mode and point Claude at the app relay and `clear_session`, which do not exist there. Now `arm-clear` picks a `t3` mode: it starts a new thread in the same project with the T3 CLI (`t3 thread start`, same provider and model as the current thread) and binds the summary to that thread id, so only that thread's SessionStart takes it. The first message is the resume request plus the snapshot path, as a fallback. A missing or failing CLI gives `manual` with the reason, never the app mode. Subagents still running hold the move (`t3-wait`): their results can only reach the old thread.
- T3 variables are ignored when inherited: under a terminal (a tmux pane or T3's own terminal), or in a `claude` started by another `claude` (`claude -p`, a robot). A tmux pane wins only when its check proves it runs this session, as with an inherited desktop app entrypoint.
- The desktop app relay refuses T3 sessions (`request` exit 4, `ensure` exit 5).

## 0.17.1 (2026-11-23)

Fixes from the review of 0.17.0 (desktop app subagent hold):

- A subagent continued after its result (`SendMessage`, or resumed from its transcript view) was taken for finished: its meta keeps `finished: true` and its first notification stays in the transcript, so the clear could stop it mid-work and the next resume did not list it. It now counts as at work when its transcript was written more than 10 seconds after its newest notification, and its result counts as read only when the newest notification was read (seen in real files: 101 of 112 subagents with several notifications worked between them).
- A foreground subagent continued with `SendMessage` after its tool result runs on after the turn with its meta still `foreground` (seen on 2.1.299). It now counts the same way, from its tool result.
- A `/clear` typed in the app keeps the process (SessionStart `clear`, seen twice on 11/11/2026), so subagents of the earlier conversation run on under the earlier session id. The hold now checks that conversation too (the app's session file still names it in `cliSessionId`).
- A session started from Remote Control no longer waits: the app never lets a tool clear it (`RC-LOCKED`) and the `/clear` typed there keeps the process, so the hold only delayed "You can /clear now." and forced an extra turn.
- When Claude calls `clear_session` on its own after a hold, with Remote Control on (the hold asked to turn it back on), the guard refuses once and asks for the relay steps again, so `RC-OFF-SELF` comes back. Before, the call went through with Remote Control on and the app did not clear.

## 0.17.0 (2026-11-23)

- Desktop app: the automatic clear no longer stops background subagents. `clear_session` ends the session's process when the turn ends (the new session starts with SessionStart `startup`), and every subagent still running died with it (seen on Claude Code 2.1.330: four subagents stopped mid-work, their results lost). Now `save-clear arm-clear` and the clear-guard hook check the session's subagents (Claude Code's `agent-<id>.meta.json`: not finished, not stopped, active since this process started; or finished less than 2 minutes ago with a result Claude has not read yet) and hold the clear while any is at work. At the end of the first turn with none left, the Stop hook asks Claude once to finish the clear. A hold older than 12 hours is dropped.
- The relay delivers only the newest resume request of a session, so asking again after the wait does not send the resume twice.
- The resume names the subagents a clear cut off anyway (never finished, last active before the new process started), with their transcripts, and asks Claude to check how far each one got and start it again when the work is still needed.
- Terminal: unchanged. A typed or automatic `/clear` keeps the process, so subagents keep running and report to the new conversation (checked again on 2.1.330).
- Skill and README: subagents survive the clear in a terminal only; in the desktop app the clear waits for them.
- Review fixes before release: only desktop app sessions (a `local_` host id) wait, not IDE or SDK sessions; a held clear takes its resume request out of the relay queue, and puts it back when the clear goes through; the Stop hook does not force the clear when the user wrote after the hold (it shows a note instead) or when the hold was left by an earlier process; a subagent with no write for 30 minutes, or stopped with TaskStop (its transcript ends with "[Request interrupted by user"), no longer counts as running; a finished subagent whose result was not read holds the clear only once; a hold older than 12 hours lets the clear through in the guard too. Hand-backs and compaction summaries no longer count as messages sent during the save. The `kill_background_tasks` line now comes right before the real clear, not at the start of the wait.
- Relay: an older resume request is retired before it can start its Remote Control timer, and passes its Remote Control step to the newer one; a request already claimed or delivered counts as newer, so an old one handed back is not sent twice. After `claude plugin update` the listener restarts from the newest installed version by itself, a newer listener replaces an older one, and app sessions wake the relay with the new rules while an older listener runs.

## 0.16.1 (2026-11-15)

- Without the `language` option, the resume now tells Claude to reply in the language the user writes in (the snapshot's language), not in English because the resume message is in English. The skill also says to write the snapshot in the user's language when no language is set. With `language` set, nothing changes.

## 0.16.0 (2026-11-15)

- The relay now wakes itself after the Claude app quits or restarts (before, its listener stayed dead until someone typed a wake message into it, and the resume and "pending questions" messages were lost). The SessionStart hook of any app session runs the new `save-clear-relay wake-claim`; when the listener has been dead for 5 minutes and the relay is usable, that session is told, silently, to make one `send_message` to the relay with the wake text. One wake per 10-minute cool-down (atomic claim, stamp file `relay-wake.stamp`), never from the relay session itself, never in terminal sessions, never when the relay is off or archived.

## 0.15.0 (2026-11-14)

- The questions now come right after the summary, with nothing typed by you. If a decision is waiting, Claude runs `save-clear decision-waiting` in the resume turn (it sets a flag in the session's resume-turn marker). When that turn ends, a Stop hook deletes the marker (so turn 2 may ask) and sends a second message, "save-clear: pending questions", once: in a terminal through `save-clear-send` (same checks as the resume message: right session, idle, empty prompt, Enter re-checked), in the app through the relay. Not sent when no decision is waiting, when you wrote something after the resume, or when the target is not proven. Claude then asks with AskUserQuestion.
- The 2nd message is never counted as one of your own messages.

## 0.14.2 (2026-11-14)

- The first turn after a resume can no longer call AskUserQuestion (or a wrap_up with a question): a PreToolUse hook denies it and asks Claude to write the summary as text and ask in the next turn. SessionStart writes a marker per session; the user's next prompt (not the resume message) lifts it, so Stop-hook continuations stay covered. A marker older than 12 h is ignored.

## 0.14.1 (2026-11-13)

- Skill: add version and tags, a Purpose section, Prerequisites, Limitations and Troubleshooting; SkillEvaluator badges in the README.
- README: demo GIF and badges; add SECURITY.md and this CHANGELOG.

## 0.14.0 (2026-11-13)

- Show answers given during the save in the new session; no question dialog in the first resume turn.

## 0.13.2 (2026-11-13)

- Skill: add author metadata, Instructions and Examples sections (docs only).

## 0.13.1 (2026-11-12)

- Fix invalid YAML in SKILL.md frontmatter (quote description as folded block).

## 0.13.0 (2026-11-12)

- Run save-clear automatically at 150k tokens instead of 300k.

## 0.12.0 (2026-11-12)

- Clear right away while subagents run; handle results and prompts at the clear.

## 0.11.0 (2026-11-12)

- Wait for running subagents instead of stopping them before the automatic /clear.

## 0.10.5 (2026-11-12)

- Clear guard: an image-only message, or one starting with `<` that is not a Claude Code tag, counts as the user's message; a broken line no longer lets the clear through.
- PreCompact backup is private (0600), written atomically, 10 newest kept.
- Relay: one listener on Windows too; warns when the app log is missing.
- install.sh: quoted cron line, state folder created, interval must divide the hour.

## 0.10.4 (2026-11-11)

- Ignore an inherited app host id in terminal sessions.

## 0.10.3 (2026-11-11)

- Auto /clear in tmux even with an inherited app entrypoint.

## 0.10.2 (2026-11-11)

- Point to the catalog repo's new name, `lucas-tools`.

## 0.10.1 (2026-11-11)

- Turn Remote Control off only for a listener that turns it back on.
- Keep the resume when Remote Control comes back on its own; RC-KEEP when the relay is off; fresher heartbeat.

## 0.10.0 (2026-11-11)

- Desktop app: clear a session whose Remote Control is on.

## 0.9.1 (2026-11-11)

- Catalog renamed to `lucas-tools`.

## 0.9.0 (2026-11-11)

- Relay turns idle Remote Control off (`rc_idle_off_hours`).

## 0.8.1 (2026-11-10)

- Idle trigger: do not ask the same session again until the user writes.

## 0.8.0 (2026-11-09)

- Desktop app relay sets itself up after install.

## 0.7.3 (2026-11-09)

- Short description, catalog install steps, settings headings in the README.

## 0.7.2 (2026-11-09)

- `notify_success` option: notify only on failures when off.

## 0.7.1 (2026-11-08)

- State folder: ignore another plugin's `CLAUDE_PLUGIN_DATA`.

## 0.7.0 (2026-11-08)

- `kill_background_tasks` option: stop this session's leftover background tasks before the automatic /clear.
- `kill_background_tasks`: review fixes.

## 0.6.0 (2026-11-08)

- Config options: language, resume text, extra steps, on-save/pre-clear/on-resume commands, `~/.config` file.
- Create `~/.config/save-clear/config.json` on first run from `config.example.json`; seeded options are null so they follow later defaults.
- Config file: 0 and false are values; a short custom `resume_message` no longer hides the user's words.
- Seed: skip a relative config path (it would land in the project folder).

## 0.5.0 (2026-11-08)

- Idle trigger: a session idle for N minutes runs save-clear by itself (opt-in).
- Idle trigger: fixes from code review.

## 0.4.1 (2026-11-08)

- Windows: UTF-8 output and files; skip tmux-only tests there.

## 0.4.0 (2026-11-08)

- Queued messages count as messages after the save; the helper checks for a new message right before pressing Enter on /clear.
- Resume is handed only to a session with a stable owner (process, app session or job), not by folder and age.
- Context cap: no second ask right after a save; asks again after the context drops below the limit.

## 0.3.0 (2026-11-08)

- Ask for save-clear when the context passes a token limit (default 300k, option `context_cap_tokens`).

## 0.2.0 (2026-11-08)

- Lock the resume queue; one automatic /clear request per session; check the pane before each Enter.
- Desktop app: optional relay session that sends the resume after `clear_session`.
- iTerm2 without tmux no longer types /clear; Claude asks the user to type it.

## 0.1.0 (2026-11-08)

- Save the session, clear the context by itself, resume from the summary.
