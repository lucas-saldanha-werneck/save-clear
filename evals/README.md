# save-clear evals (draft)

20 cases for `claude plugin eval` (format: `<case>/prompt.md` + `<case>/graders/*.md`, see
https://code.claude.com/docs/en/plugin-evals, page last modified 2026-12-06). Each case is a
situation taken from real use (names, clients and secrets removed) and what must / must not happen.

The "earlier turns" of each session are in `append_system_prompt` (the user message is the exact
trigger text, e.g. `salvalimpa` or `save-clear (automatic: session idle ...`).

## Run (not run yet)

    claude plugin eval . --allow-tools Write Edit "Bash(python3 *)" "Bash(ls *)" "Bash(cat *)" \
      --runs 3 --judge-model sonnet --report /tmp/save-clear-eval.html --json /tmp/save-clear-eval.json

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
