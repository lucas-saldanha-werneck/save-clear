#!/bin/sh
# Second opinion on a `claude plugin eval --json` result, judged by Codex (OpenAI) instead of Claude.
# Usage: ./judge-codex.sh result.json [traces-dir] [out.json]
# result.json layout (checked on the 2026-12-07 CI run): .cases[] = {name, graders[], arms.with[0] = {score, graders[], tracePath}}.
# traces-dir (optional) holds one <eval-folder>.jsonl per run, the name taken from tracePath (/private/tmp/<folder>/out/trace.jsonl);
# when present, the case's tool calls and final reply go to the judge.
set -eu
RES=${1:?result json}; TRACES=${2:-}; OUT=${3:-codex-verdicts.json}
HERE=$(cd "$(dirname "$0")" && pwd)
SCHEMA=$(mktemp); trap 'rm -f "$SCHEMA"' EXIT
cat > "$SCHEMA" <<'J'
{"type":"object","additionalProperties":false,"required":["cases"],"properties":{"cases":{"type":"array","items":{"type":"object","additionalProperties":false,"required":["case","verdict","reason"],"properties":{"case":{"type":"string"},"verdict":{"type":"string","enum":["PASS","FAIL"]},"reason":{"type":"string"}}}}}}
J
{
  echo "You are a strict judge. For each case you get the rubrics (PASS/FAIL conditions, in the grader files) and what the run did"
  echo "(tool calls, final reply). Judge only against the rubrics, ignoring the tool-permission errors of the test sandbox."
  echo "Answer one verdict and one short reason per case."
  for d in "$HERE"/*/; do
    [ -f "$d/prompt.md" ] || continue
    echo "=== CASE $(basename "$d")"; cat "$d"/graders/*.md
  done
  echo "=== RUNS"
  python3 -I - "$RES" "$TRACES" <<'P'
import json, os, sys
d = json.load(open(sys.argv[1])); tr = sys.argv[2]
for c in d["cases"]:
    r = c["arms"]["with"][0]
    print("=== RUN", c["name"], "score", round(r["score"], 2), "turns", r["turns"])
    for g in r["graders"]:
        print("  grader", g["name"], "passed" if g["passed"] else "failed", "-", g["explanation"][:120])
    f = os.path.join(tr, (r.get("tracePath") or "").split("/")[3] + ".jsonl") if tr and r.get("tracePath") else ""
    if f and os.path.exists(f):
        last = ""
        for l in open(f):
            o = json.loads(l); m = o.get("message")
            if not isinstance(m, dict) or not isinstance(m.get("content"), list): continue
            for x in m["content"]:
                if not isinstance(x, dict): continue
                if x.get("type") == "tool_use": print("  CALL", x["name"], json.dumps(x["input"])[:400])
                if x.get("type") == "text" and o.get("type") == "assistant": last = x["text"]
        print("  FINAL REPLY:", last[:1500])
P
} | codex exec --skip-git-repo-check --sandbox read-only --output-schema "$SCHEMA" -o "$OUT" -
echo "wrote $OUT"
