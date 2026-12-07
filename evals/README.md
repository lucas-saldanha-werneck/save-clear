# save-clear evals (draft)

20 cases for `claude plugin eval` (format: `<case>/prompt.md` + `<case>/graders/*.md`, see
https://code.claude.com/docs/en/plugin-evals, page last modified 2026-12-06). Each case is a
situation taken from real use (names, clients and secrets removed) and what must / must not happen.

The "earlier turns" of each session are in `append_system_prompt` (the user message is the exact
trigger text, e.g. `salvalimpa` or `save-clear (automatic: session idle ...`).

## Status: local-only suite, not run in CI

Run it by hand, only when you want to (it uses model quota):

    claude plugin eval . --allow-tools Write Edit Bash --runs 1 --judge-model sonnet \
      --report /tmp/save-clear-eval.html --json /tmp/save-clear-eval.json

**Known blocker (attempts on 2026-12-07 gave no valid result):** the `claude plugin eval` sandbox only
allows writes inside the case workspace, not in the run's temporary HOME, and it does not pass
`SAVE_CLEAR_*` environment variables to the case's session. So `save-clear dir` cannot create the
snapshot folder (`PermissionError: Operation not permitted`) and every case that needs Bash scores low
for that reason, not because of the skill. Hosted Linux CI runners cannot start the eval sandbox at all
(nested user namespaces); on macOS runners it starts but hits the write block above. A GitHub workflow
was tried and removed.

Compare two versions of the skill by running the same suite on both and comparing the per-case scores.

## Second judge from another lab

`claude plugin eval` only takes a Claude model as judge (`--judge-model`). For a judge from another
lab, run `./judge-codex.sh /tmp/save-clear-eval.json` after the run: Codex reads the same rubrics and
the saved traces and returns PASS/FAIL per case. Compare it with the Claude verdicts.

## Known limits

- Runs are non-interactive with a temporary HOME and no tmux: `save-clear ask` answers "no question here"
  and `arm-clear` runs in `manual` mode, so the cases accept both closing lines ("You can /clear now."
  or "clearing by itself in a moment.").
- Helper outputs the skill reacts to (warnings, refusals) are narrated in the case text, not produced.
- Real subagents cannot be started; they are narrated.
- First macOS run (CI): the sandbox confines writes to the case workspace, but the temporary HOME is a sibling folder, so `save-clear dir` fails with "Operation not permitted" on `~/.claude/snapshots`. Most Bash-dependent cases score low for that reason (a test-environment limit, not a skill result). Hosted Linux runners cannot start the eval sandbox at all (nested user namespaces).
