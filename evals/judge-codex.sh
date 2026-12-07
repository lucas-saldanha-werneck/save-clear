#!/bin/sh
# Second opinion on a `claude plugin eval --json` result, judged by Codex (OpenAI) instead of Claude.
# Usage: ./judge-codex.sh result.json [out.json]   DRAFT: not run yet; the JSON layout was not checked.
set -eu
RES=${1:?result json}; OUT=${2:-codex-verdicts.json}
HERE=$(cd "$(dirname "$0")" && pwd)
SCHEMA=$(mktemp); trap 'rm -f "$SCHEMA"' EXIT
cat > "$SCHEMA" <<'J'
{"type":"object","additionalProperties":false,"required":["cases"],"properties":{"cases":{"type":"array","items":{"type":"object","additionalProperties":false,"required":["case","verdict","reason"],"properties":{"case":{"type":"string"},"verdict":{"type":"string","enum":["PASS","FAIL"]},"reason":{"type":"string"}}}}}}
J
{
  echo "You are a strict judge. For each case below you get the rubrics (PASS/FAIL conditions) and the saved run results."
  echo "Judge the runs only against the rubrics. Answer one verdict and one short reason per case."
  for d in "$HERE"/*/; do
    [ -f "$d/prompt.md" ] || continue
    echo "=== CASE $(basename "$d")"; cat "$d"/graders/*.md
  done
  echo "=== RUN RESULTS"; cat "$RES"
} | codex exec --skip-git-repo-check --sandbox read-only --output-schema "$SCHEMA" -o "$OUT" -
echo "wrote $OUT"
