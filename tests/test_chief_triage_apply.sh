#!/usr/bin/env bash
# Tests for chief-triage-apply.sh. No network: gh is a stub that logs its arguments.
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$GH_LOG"
if [ "$2" = view ]; then echo "${GH_ASSIGNEES:-0}"; fi
STUB
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" GITHUB_REPOSITORY=o/r GH_LOG="$tmp/log"
fails=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (got '$2', want '$3')"; fails=$((fails+1)); fi; }
run() { rm -f "$GH_LOG"; touch "$GH_LOG"; printf '%s' "$1" > "$tmp/raw"; bash "$root/.github/scripts/chief-triage-apply.sh" 7 "$tmp/raw" "$tmp/body" >/dev/null 2>&1; }
edits() { grep -c 'issue edit' "$GH_LOG"; }

run $'Goal: x.\n\n## Action Items\n- [ ] @mindfazer: start\n\nLABELS: risk:low,agent:mindfazer,status:ready\nASSIGN: mindfazer'
check "three labels are added" "$(grep -c -- '--add-label' "$GH_LOG")" 3
check "assignee is added when none" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "trailer lines are removed from the body" "$(cat "$tmp/body")" $'Goal: x.\n\n## Action Items\n- [ ] @mindfazer: start'

GH_ASSIGNEES=1 run $'Hi\nLABELS: risk:low\nASSIGN: VetchTheSpy'
check "existing assignee is kept" "$(grep -c -- '--add-assignee' "$GH_LOG")" 0
run $'Hi\nLABELS: risk:low,bug,admin,risk:high'
check "unlisted labels and a second risk label are dropped" "$(grep -c -- '--add-label' "$GH_LOG")" 1
run $'Hi\nASSIGN: someone-else'
check "unlisted assignee is dropped" "$(edits)" 0
run $'Hi\nLABELS: risk:low; gh issue delete 7'
check "shell text in a label does nothing" "$(grep -c 'delete' "$GH_LOG")" 0
run 'Just a reply'
check "no trailer means no edits" "$(edits)" 0
check "no trailer keeps the body" "$(cat "$tmp/body")" 'Just a reply'
bash "$root/.github/scripts/chief-triage-apply.sh" '7; x' "$tmp/raw" "$tmp/body" >/dev/null 2>&1; check "non-numeric number is refused" "$?" 2
bash "$root/.github/scripts/chief-triage-apply.sh" 7 "$tmp/nope" "$tmp/body" >/dev/null 2>&1; check "missing file is refused" "$?" 2
[ "$fails" -eq 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
