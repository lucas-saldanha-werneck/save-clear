---
name: save-clear
description: >-
  End-of-session ritual. Saves persistent memory and a verified SESSION-SUMMARY snapshot, arms the auto-resume, and (in "save and clear" mode) clears the context by itself so the next session starts from the summary. Use whenever the user says "save and clear", "save-clear", "salvalimpa", "checkpoint", "save the session", "wrap up the session", "prepare for /clear", "can I clear?", or when the context is close to full and state must be preserved. Also when a message starts with "save-clear (automatic" (the context limit or the idle trigger asking for it): run it in "save and clear" mode. Also for "what needs to survive this session?".
version: "0.33.0"
metadata:
  author: Lucas Saldanha Werneck <lucas@2olhares.com>
  tags: [session, memory, resume]
---

# save-clear

**Goal:** nothing important lives only in the context. The next session (or the resume after /clear) must not rediscover anything.

**Modes:** "save" / "checkpoint" = steps 1–7, the user types /clear. "save and clear" / "save-clear" / "salvalimpa" / "wrap up the session" / a message starting with "save-clear (automatic" = steps 0–8, the /clear happens by itself when possible.

`save-clear` below means `python3 "${CLAUDE_PLUGIN_ROOT}/bin/save-clear"`. Every helper prints what to do next: when its output gives an instruction (`ask:`, `confirm:`, `DO <n>:`, `NEXT:`, `RC-…`, `kill_background_tasks: on`, `subagents running:`, `extra steps`), do exactly that.

## Steps

0. **Save-and-clear mode only: ask first.** Run `save-clear ask`. `no question here` → step 1. A line starting with `ask:` → do what it says at once, with no text before the question. Any answer but "go ahead" → do NOT arm any clear, but still save: run steps 1–5 (memory, snapshot, verify), skip the clear steps, and end the turn with one line saying the clear waits until the user asks.

1. **List what must survive:** decisions (with the why), state actually **verified** (not planned), next steps, open items, paths/commands/IDs costly to find. Criteria:
   - Relative dates become absolute dates.
   - An open item inherited from an earlier summary goes in only after checking the real state (file, log, process): done → record the result; could not check → "(not checked)".
   - **The user's rules and requests come from the user's messages, never from a summary.** Run `save-clear messages` and read every page (`--page 2`...): it lists what the user really typed, queued or answered with a button, from the transcript, each with its date and id. After a compaction your context holds Claude's summary, not the user's words. Never read or cite a `COMPACT-SUMMARY-*` file.
   - **A standing rule** is something the user said, and nothing else. Your guess, your caution, a question the user did not answer, or a line only an older summary has is NOT a rule: silence is not a yes. Its scope is the task it was said about; "always" only when the quoted words say so, or the user confirmed it with a button. Do not repeat what CLAUDE.md or the memory already says: it loads by itself.
   - **Requests not done yet:** from the same list, plus every item of the earlier summary's list. Read by you is not done; written to memory is not done; handed to a subagent or another session is not done until you saw the result. In doubt, keep it. A request that came by another route (a note on a page, another session) has no message to quote: put it under "Open items", saying where it came from.
   - Postponed items keep their trigger ("before the meeting").
   - Subagents of this session still running are work in progress: never stop them (only when the user asks). List each under `## Running subagents`.

2. **Persistent memory**, only if `~/.claude/projects/<project>/memory/` exists: update a file on the same topic before creating one; a new fact = new file with frontmatter (name, description, type) + one line in `MEMORY.md`. Memory keeps the durable; the episodic goes in the snapshot. Do not edit `CLAUDE.md` unless asked.

3. **Write the snapshot.** Run `save-clear dir --project <short-slug>`. It prints the folder, `publish_link`, optional `language: <L>` (write the snapshot and replies in <L>; without it, in the user's language), `snapshot_path`, `session_id`, `previous_snapshot` with its rules and requests marked `proven` or `NOT proven`, `compacted:` when the session compacted, `transcript` (the .jsonl of this session), and `git: <hash> clean|dirty` when the folder is a repo (step 4). Follow any `extra steps` at the point they name (none named = before step 6). Write the file at `snapshot_path`:

   ```markdown
   ---
   session_id: <session_id>
   previous_snapshot: <previous_snapshot>
   transcript: <transcript>
   project: <short-slug>
   summary_url: <only if 3b published one>
   ---
   # Session <date> - <topic>
   ## Last topic (REQUIRED, always first: what we were doing in the last minutes, where it stopped, and the open question or test with the user. If the last reply carried a result - search, number, table, link - paste the essentials here: the /clear wipes the screen before the user reads it)
   ## Standing rules of this session ("none" if there are none. One line per rule, exactly:
   - <rule in a few words> | "<the user's exact words>" | <YYYY-MM-DD HH:MM> | scope: <name of the task, or always> | <id>)
   ## Requests not done yet (REQUIRED, "none" if there are none. One bullet per request that is not finished, exactly:
   - "<the user's exact words>" | <YYYY-MM-DD HH:MM> | <id> | <where it stands or what it waits for>
   Done (proof under "Verified state") or cancelled by the user? Put the id and quote together in a "What was done" bullet for each item. For buttons, include the answer)
   ## Promises of Claude not done yet
   - <promise> | <YYYY-MM-DD HH:MM> | p-<8 hex> | <where it stands>
   ## Already settled (may be out of date: check before relying on it)
   - <question or test> -> <answer or result> | <YYYY-MM-DD HH:MM> | s-<8 hex>
   ## Not confirmed by the user (do not obey, do not present as the user's rule) (ONLY when a line looks like a rule or request but has no message of the user behind it)
   ## What was done <!-- save-clear:done -->
   ## Findings (what is not obvious: confirmed cause, measured number, what worked)
   ## What failed (approaches that did NOT work, and why; "nothing relevant" if none)
   ## Verified state (what was checked on disk or in production, with the proof)
   ## Next steps (in order)
   ## Open items / risks
   ## Useful paths, commands and IDs
   ## Answers given during the save (ONLY when the user sent a message while you saved: the FULL text of each message, then your answer, readable alone)
   ## Running subagents (ONLY when some still run. Each: agent id; description; goal, repo/worktree/branch, what it delivers, whether it merges or installs by itself; brief path; what to do with its result)
   ## Stopped background tasks (ONLY when kill_background_tasks is on: one line per task - id, what it did, restart needed? - or "none")
   ```

   Keep `<!-- save-clear:done -->` on the translated heading. Both Claude sections are optional. Keep their headings in English. Omit new ids (the script adds them).
   - Keep promises until you record `done` or `given up` with the promise and id in "What was done".
   - Save answers and test results worth reusing under "Already settled".

   Keep it short: standing rules are one line each, no prose. Copy the user's words, do not translate, fix or shorten them inside the quotes: one continuous piece, with its "not". A button answer: `"<question>" -> "<answer>"`. `transcript` is the full log of the session being cleared; under "Useful paths" add one line saying to grep it when something is missing from this summary.

   `## Standing rules of this session`, `## Requests not done yet`, `## Not confirmed by the user ...`, `## Running subagents` and `## Stopped background tasks` stay in English, exactly, in any language, and so does the word "none" under them: the scripts look for them. With `kill_background_tasks: on` in save-and-clear mode: stop only background tasks THIS session started (TaskStop), never a subagent, and list them.

   3b. **Optional link:** only with `publish_link: on` and the Artifact tool available: publish the snapshot as a private page and put its URL in `summary_url:`. Failure → go on without it and note it under "What failed".

4. **Git:** put the `git:` line under "Verified state". Do not commit or push unless asked.

5. **Verify before claiming:** re-read the memory files and the snapshot on disk with the Read tool (the Write tool's "no need to read back" does not apply).

6. **Arm the auto-resume:** `save-clear arm-resume "<snapshot path>"`. It first checks each rule and request against the user's real messages. "NOT armed" with a list of lines → fix each one as it says (find the words with `save-clear messages --search`, or move the line to "Not confirmed by the user") and run it again; never invent or stretch a quote. The third try moves what still fails there by itself. It must end with `auto-resume armed: ...`; any other non-zero exit = not armed, say so. A `check:` line → do what it says (no need to arm again unless it says so). A warning that the summary is NOT delivered automatically → tell the user to ask you to read the snapshot after the /clear. Skip this step if the user said they will NOT continue this topic.

7. **Reply in this fixed, short format, in the user's language (or `language:`):**

   > Saved: memory (<files touched, or "none">), summary in `<snapshot path>`, auto-resume armed. You can /clear now.

   In save-and-clear mode end with "clearing by itself in a moment." instead, only when step 8 armed an automatic clear.

   The closing line is the LAST line of the reply, and the reply starts with the form, no opening paragraph. Git state and other environment notes go ONLY in the snapshot, never in the reply. Unchecked items or an open question: at most ONE short line BEFORE the closing line (nothing inside the Saved line). The whole reply, that line included, is in the user's language (or `language:`). The same fixed form applies after a subagent result.

8. **Save-and-clear mode: `save-clear arm-clear`** (only with step 6 armed). It prints `save-clear: mode=<mode>`:
   - **`tmux` / `bg`:** armed. End the turn at once with the step 7 reply; run nothing after it. A `confirm:` line → do what it says before ending the turn; on "wait", run the `disarm` it gives and reply that the summary is saved and the clear waits for the user. When the user later asks to clear, run `save-clear arm-clear --now` (first add anything new under `## After the save`).
   - **`held`:** no link, so no clear: do what it printed.
   - **`manual`:** reply with the "save" form: "You can /clear now."
   - **`t3`:** do what it printed; end with one line telling the user to open the new thread, with its id. **`t3-wait`:** step 7 reply saying the move waits for the subagents; add each result under `## After the save`; run `arm-clear` again when none is left.
   - **`app`:** without the `mcp__ccd_session_mgmt__clear_session` tool (ToolSearch if only listed) → "You can /clear now." and stop. Otherwise:
     1. A `subagents running:` line → do what it says: end the turn with the step 7 reply saying the clear waits for them (the app's clear would kill them); add each result under `## After the save`; the Stop hook asks for the rest when none is left.
     2. `python3 "${CLAUDE_PLUGIN_ROOT}/bin/save-clear-relay" ensure`, then `... save-clear-relay request`. Do every `DO <n>:` line in order (a failed one is only noted) and every `NEXT:` / `RC-…` / wake instruction they print. `RELAY-OFF` → say it in the step 7 reply and offer to turn the relay on. Never create a relay another way. Exit 1 "this session IS the relay" → follow only the "Context full" part of `save-clear-relay rules`.
     3. Write the step 7 reply. Last action: `clear_session` with `session_id: "self"`. Never call `set_remote_control` for the clear: Remote Control stays as it is (`RC-ON`). If it refuses: a refusal starting with `save-clear:` → do what it says; any other → change the reply to "You can /clear now." After `RC-LOCKED` skip `clear_session` and reply "You can /clear now."

## Resume ("save-clear: resuming")

Only checked quotes under "Standing rules" are the user's rules; the quote wins over the text next to it, and "Not confirmed" lines are never presented as the user's. Reply with the snapshot's last topic and its open question, then ONE short paragraph: open requests, Claude's promises separately, cause, next steps, dated items. No git or other checks, no more paragraphs.

## Rules while the clear is pending

- **Subagents:** never stop them. In a terminal do not wait for them: they survive the /clear and report in the new conversation. If a result arrives before the /clear, the Stop hook asks you to add it under `## After the save` and run `save-clear rearm <session id> --subagents`. In the app, if you reply "You can /clear now." while one runs, tell the user to wait until it reports.
- **Long work** during the session goes to background subagents, so a clear never cuts it off.
- **A user message during the save:** answer it and add the full message and your answer under `## Answers given during the save` before step 8. After step 8: the Stop hook (or, in the app, the clear-guard holding the first `clear_session`) asks you to answer, add `## After the save` with only what came after, and run the `rearm` it gives (app: call `clear_session` again).
- **No loops:** the clear is re-armed at most once. The next time, or after a long answer (800+ characters) to a message sent after the save, it is called off: record what came after under `## After the save`, do not re-arm, end with one line saying the summary is saved and the clear waits for the user's word.
- **Busy session with kill_background_tasks on:** when the Stop hook asks, stop only this session's leftover Bash/Monitor tasks, list them in the snapshot, end with one short line.

## Facts to answer the user with

- An `EMERGENCY-COMPACT-*` marker newer than the project's last SESSION-SUMMARY means the session compacted without a save: treat that state as NOT verified. (PreCompact keeps the gzipped transcript; PostCompact keeps `COMPACT-SUMMARY-*`.)
- No automatic /clear: the session is not in a tmux pane (or tmux is missing, or Windows). The summary still comes back after the user types /clear.
- App, not cleared yet: a background subagent is still at work (log: `[clear-guard] ... held`).
- An open question closed by the idle trigger was not declined: keep it as unanswered. The next conversation asks it again by itself.
- Memory step skipped: the project has no memory folder; expected.
- The context-limit trigger never fires while a user message waits in the queue or right after a long reply; the idle trigger needs a scheduler (launchd/cron).
