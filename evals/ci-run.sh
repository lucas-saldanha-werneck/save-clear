#!/bin/bash
# Runs inside the privileged container started by .github/workflows/evals.yml.
# Installs the tools, then runs `claude plugin eval` as a normal user. Results go to /out.
set -u
apt-get update -qq && apt-get install -y -qq tmux bubblewrap socat git python3 >/dev/null
npm install -g @anthropic-ai/claude-code >/dev/null 2>&1
id ev >/dev/null 2>&1 || useradd -m ev
rm -rf /home/ev/save-clear && cp -a /src /home/ev/save-clear && chown -R ev /home/ev/save-clear
cat > /home/ev/run.sh <<'IN'
#!/bin/bash
cd /home/ev/save-clear
claude plugin eval . --trust-plugin --no-publish --keep-temp --ablation none \
  --allow-tools Write Edit Bash --runs "${RUNS:-1}" -j 4 --judge-model sonnet \
  --report /out/report.html --json /out/result.json ${CASE:+--case "$CASE"}
IN
chmod +x /home/ev/run.sh
su ev -s /bin/bash -c /home/ev/run.sh
rc=$?
mkdir -p /out/traces
find /tmp -maxdepth 4 -name trace.jsonl -path '*claude-eval-*' | while read -r f; do
  cp "$f" "/out/traces/$(echo "$f" | cut -d/ -f3).jsonl"
done
exit $rc
