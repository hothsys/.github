#!/usr/bin/env bash
# Runs the real model loop from reusable-chief-sweep.yml and reusable-chief-triage.yml under
# `bash -e` with a fake opencode, gh and timeout. Proves a timed-out or rate-limited model
# does not end the step: the next model runs, and the sweep records the failed attempt.
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
fails=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (got '$2', want '$3')"; fails=$((fails+1)); fi; }

extract() { python3 - "$1" > "$2" <<'PY'
import sys, yaml
wf = yaml.safe_load(open(sys.argv[1]))
for job in wf["jobs"].values():
    for step in job.get("steps", []):
        if step.get("name") == "Run opencode":
            print(step["run"]); sys.exit(0)
sys.exit("no Run opencode step")
PY
}
extract "$root/.github/workflows/reusable-chief-sweep.yml" "$tmp/sweep.sh" || { echo "FAIL extract sweep"; exit 1; }
extract "$root/.github/workflows/reusable-chief-triage.yml" "$tmp/triage.sh" || { echo "FAIL extract triage"; exit 1; }

extract "$root/.github/workflows/reusable-chief-respond.yml" "$tmp/respond.sh" || { echo "FAIL extract respond"; exit 1; }

mkdir -p "$tmp/bin" "$tmp/ws/.chief-src"
ln -s "$root/.github" "$tmp/ws/.chief-src/.github"
printf '%s\n' 'Pinned test charter.' > "$tmp/ws/.chief-src/AGENTS.md"
printf '%s\n' 'Repo-local test guidance.' > "$tmp/ws/AGENTS.md"
# timeout: drop the duration and run the command (the fake opencode returns 124 itself).
cat > "$tmp/bin/timeout" <<'STUB'
#!/usr/bin/env bash
shift; exec "$@"
STUB
# opencode: behaviour per model from $BEHAVE ("model=hang|429|ok" lines); logs each model tried.
cat > "$tmp/bin/opencode" <<'STUB'
#!/usr/bin/env bash
while [ "$1" != "-m" ]; do shift; done; m="$2"
echo "$m" >> "$TRIED"
jq -er --arg m "$m" --arg charter "$GITHUB_WORKSPACE/.chief-src/AGENTS.md" \
  '.small_model == $m and .instructions == [$charter] and .permission["*"] == "deny" and .permission.bash["*"] == "deny" and (.permission.bash | length > 1)' <<<"${OPENCODE_CONFIG_CONTENT:-}" > "$CONFIG_RESULT" || true
printf '%s\n' "${OPENCODE_DISABLE_PROJECT_CONFIG:-}" > "$CONFIG_DISABLE"
b="$(grep "^$m=" "$BEHAVE" | cut -d= -f2)"
case "$b" in
  hang) exit 124 ;;
  429) echo '{"type":"error","error":{"name":"APIError","data":{"statusCode":429}}}'; exit 1 ;;
  ok) echo '{"type":"text","part":{"text":"Goal: x.\nLABELS: risk:low\nASSIGN: mindfazer"}}'; exit 0 ;;
esac
exit 1
STUB
cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
case "$*" in
  "api repos/o/r/issues?"*) printf '%s\n' '[{"number":5,"state":"open","title":"Fixture","labels":[],"assignees":[],"user":{"login":"maintainer-fixture"},"author_association":"MEMBER","created_at":"2026-01-01"}]' ;;
  "issue view"*"--json title"*) echo "Some title" ;;
  "issue view"*) echo "Some body" ;;
  "api"*) echo 0 ;;
esac
exit 0
STUB
chmod +x "$tmp/bin/"*
run() { # script, behaviours...
  local script="$1"; shift
  : > "$tmp/tried"; : > "$tmp/attempts"; : > "$tmp/out"; : > "$tmp/config-result"; : > "$tmp/config-disable"
  printf '%s\n' "$@" > "$tmp/behave"
  rm -rf /tmp/chief-out
  (cd "$tmp/ws" && env PATH="$tmp/bin:$PATH" TRIED="$tmp/tried" BEHAVE="$tmp/behave" GITHUB_WORKSPACE="$tmp/ws" \
     CONFIG_RESULT="$tmp/config-result" CONFIG_DISABLE="$tmp/config-disable" NUMBER=5 COMMENT_AUTHOR=maintainer-fixture COMMENT_BODY=Fixture GITHUB_REPOSITORY=o/r GITHUB_OUTPUT="$tmp/gho" MODELS=m1:free,m2:free,m3:free OPENROUTER_API_KEY=x GH_TOKEN=x \
     bash -e "$script" > "$tmp/out" 2>&1)
  local r=$?; [ -n "${DEBUG:-}" ] && tail -15 "$tmp/out" >&2; echo $r
}
# The sweep step reads and writes /tmp/backlog-attempts; keep the real file out of the test.
sed -i "s#/tmp/backlog-attempts#$tmp/attempts#g" "$tmp/sweep.sh"
tried() { tr '\n' ' ' < "$tmp/tried" | sed 's/ $//'; }

echo "== sweep"
rc="$(run "$tmp/sweep.sh" m1:free=hang m2:free=hang m3:free=hang)"
check "all models hang: every model is tried" "$(tried)" "m1:free m2:free m3:free"
check "all models hang: step fails" "$rc" 1
check "all models hang: attempt recorded for #5" "$(awk '{print $1}' "$tmp/attempts")" 5
rc="$(run "$tmp/sweep.sh" m1:free=hang m2:free=ok m3:free=ok)"
check "first hangs, second answers: stops at the second" "$(tried)" "m1:free m2:free"
check "first hangs, second answers: step passes" "$rc" 0
check "first hangs, second answers: reply written" "$(ls /tmp/chief-out 2>/dev/null)" "reply-5.md"
check "first hangs, second answers: nothing recorded" "$(wc -c < "$tmp/attempts" | tr -d ' ')" 0
rc="$(run "$tmp/sweep.sh" m1:free=429 m2:free=429 m3:free=ok)"
check "two rate limits then ok: third model answers" "$(tried)" "m1:free m2:free m3:free"
check "two rate limits then ok: step passes" "$rc" 0

echo "== triage"
rc="$(run "$tmp/triage.sh" m1:free=hang m2:free=ok m3:free=ok)"
check "first hangs, second answers: stops at the second" "$(tried)" "m1:free m2:free"
check "first hangs, second answers: step passes" "$rc" 0
rc="$(run "$tmp/triage.sh" m1:free=429 m2:free=hang m3:free=429)"
check "all fail on transient errors: every model is tried" "$(tried)" "m1:free m2:free m3:free"
check "all fail on transient errors: step fails" "$rc" 1

echo "== charter selection"
for job in respond triage sweep; do
  rc="$(run "$tmp/$job.sh" m1:free=ok)"
  check "$job passes the checkout-pinned charter and exact selected model" "$(cat "$tmp/config-result")" true
  check "$job disables caller-local instructions" "$(cat "$tmp/config-disable")" 1
  mv "$tmp/ws/.chief-src/AGENTS.md" "$tmp/held-charter"
  rc="$(run "$tmp/$job.sh" m1:free=ok)"
  check "$job fails when the pinned charter is absent" "$rc" 1
  check "$job never launches a model with no pinned charter" "$(tried)" ""
  mv "$tmp/held-charter" "$tmp/ws/.chief-src/AGENTS.md"
done

[ "$fails" -eq 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
