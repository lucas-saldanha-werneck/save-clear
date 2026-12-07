# save-clear evals (draft)

20 cases for `claude plugin eval` (format: `<case>/prompt.md` + `<case>/graders/*.md`, see
https://code.claude.com/docs/en/plugin-evals, page last modified 2026-12-06). Each case is a
situation taken from real use (names, clients and secrets removed) and what must / must not happen.

The "earlier turns" of each session are in `append_system_prompt` (the user message is the exact
trigger text, e.g. `salvalimpa` or `save-clear (automatic: session idle ...`).

## Run

Manual only, because it uses model quota: GitHub Actions, workflow "evals" (macOS runner, 1 run per case,
JSON result and HTML report as an artifact). A workflow can only be dispatched once it is on `main`.
Locally: `claude plugin eval . --allow-tools Write Edit Bash --runs 1 --judge-model sonnet --json /tmp/r.json`.

The eval sandbox only allows writes inside the case workspace and does not pass `SAVE_CLEAR_*` variables
to the case's session, so the temporary HOME is not writable. Since 0.23.0 save-clear falls back to
`./.save-clear/` when its default folders are not writable. Attempts before that (2026-12-07) gave no valid
result. Hosted Linux runners cannot start the eval sandbox at all (nested user namespaces).

Compare two versions of the skill by running the same suite on both and comparing the per-case scores.

## Second judge from another lab

`claude plugin eval` only takes a Claude model as judge (`--judge-model`). For a judge from another
lab, run `./judge-codex.sh /tmp/save-clear-eval.json` after the run: Codex reads the same rubrics and
the saved traces and returns PASS/FAIL per case. Compare it with the Claude verdicts.

## Known limits

- Runs are non-interactive with a temporary HOME and no tmux: `save-clear ask` answers "no question here"
  and `arm-clear` runs in `manual` mode, so the cases accept both closing lines ("You can /clear now."
  or "clearing by itself in a moment.").
- Helper outputs the skill reacts to (warnings, refusals) are narrated in the case text, not produced; the cases judge the real output instead. Follow-up cases get their earlier snapshot from a `scaffold.sh` (needs `--scaffold`, passed by the workflow).
- Real subagents cannot be started; they are narrated.
- First macOS run (CI): the sandbox confines writes to the case workspace, but the temporary HOME is a sibling folder, so `save-clear dir` fails with "Operation not permitted" on `~/.claude/snapshots`. Most Bash-dependent cases score low for that reason (a test-environment limit, not a skill result). Hosted Linux runners cannot start the eval sandbox at all (nested user namespaces).
