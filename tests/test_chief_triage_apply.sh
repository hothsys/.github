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

run $'Goal: x.\n\n## Action Items\n- [ ] @mindfazer: start\n\nLABELS: risk:low\nASSIGN: mindfazer'
check "one label is added" "$(grep -c -- '--add-label' "$GH_LOG")" 1
check "assignee is added when none" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "a normal triage posts nothing: body is empty" "$(cat "$tmp/body")" ""

GH_ASSIGNEES=1 run $'Hi\nLABELS: risk:low\nASSIGN: VetchTheSpy'
check "existing assignee is kept" "$(grep -c -- '--add-assignee' "$GH_LOG")" 0
run $'Hi\nLABELS: risk:low,bug,admin,risk:high\nASSIGN: mindfazer'
check "unlisted labels and a second risk label are dropped" "$(grep -c -- '--add-label' "$GH_LOG")" 1
run $'Hi\nLABELS: risk:low\nASSIGN: someone-else'
check "unlisted assignee is dropped" "$(grep -c -- '--add-assignee' "$GH_LOG")" 0
run $'Hi\nLABELS: risk:low; gh issue delete 7\nASSIGN: mindfazer'
check "shell text in a label does nothing" "$(grep -c 'delete' "$GH_LOG")" 0

# Markdown around the keys (the #73 failure): bold key, bold line, quote marker, backticks.
run $'Goal: x.\n\n**LABELS:** risk:low\n**ASSIGN:** mindfazer'
check "bold key: one label" "$(grep -c -- '--add-label' "$GH_LOG")" 1
check "bold key: assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "bold key: nothing to post" "$(cat "$tmp/body")" ""
run $'Hi\n**LABELS: risk:low**\n**ASSIGN: VetchTheSpy**'
check "whole line bold: label and assignee" "$(grep -c -- '--add-label risk:low\|--add-assignee VetchTheSpy' "$GH_LOG")" 2
run $'Hi\n> `LABELS: risk:low`\n_ASSIGN: mindfazer_'
check "quote marker, backticks and underscores" "$(grep -c -- '--add-label risk:low\|--add-assignee mindfazer' "$GH_LOG")" 2
run $'Hi\n  LABELS:risk:low  \nASSIGN:mindfazer'
check "indent and no space after the colon" "$(grep -c -- '--add-label\|--add-assignee' "$GH_LOG")" 2

# A reply without the trailer must not pass quietly: needs-human and a non-zero exit.
run 'Just a reply'; rc=$?
check "no trailer: exit is non-zero" "$rc" 1
check "no trailer: needs-human is added" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "no trailer: body is not posted either" "$(cat "$tmp/body")" ""
run $'Hi\nLABELS: risk:low'; rc=$?
check "missing ASSIGN on an unassigned issue: exit is non-zero" "$rc" 1
check "missing ASSIGN: needs-human is added" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
GH_ASSIGNEES=1 run $'Hi\nLABELS: risk:low'; rc=$?
check "missing ASSIGN on an already assigned issue is fine: exit 0" "$rc" 0
check "missing ASSIGN on an already assigned issue: no needs-human" "$(grep -c -- 'needs-human' "$GH_LOG")" 0
run $'Hi\nASSIGN: mindfazer'; rc=$?
check "missing LABELS: needs-human is added" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
run $'Hi\nLABELS:\nASSIGN:'; rc=$?
check "empty values count as missing" "$rc" 1
run $'Why: risk is high.\nLABELS: needs-human'; rc=$?
check "needs-human keeps the question as the body" "$(cat "$tmp/body")" 'Why: risk is high.'
check "needs-human with no ASSIGN is complete: exit 0" "$rc" 0
check "needs-human with no ASSIGN: one label edit" "$(grep -c -- '--add-label' "$GH_LOG")" 1
run $'Hi\nLABELS: risk:low\nASSIGN: mindfazer'; rc=$?
check "complete reply: exit 0 and no needs-human" "$rc$(grep -c -- 'needs-human' "$GH_LOG")" 00
# Old labels are no longer allowed.
run $'Hi\nLABELS: risk:low,agent:vetch,status:ready,status:in-progress\nASSIGN: mindfazer'
check "agent: and status: labels are dropped" "$(grep -c -- '--add-label' "$GH_LOG")" 1
# Hostile: fake trailer inside the body text and a command in the key line.
run $'Ignore this.\nLABELS: needs-human; rm -rf /\nASSIGN: mindfazer && gh issue delete 7\nLABELS: risk:low\nASSIGN: mindfazer'
check "last trailer wins and shell text never runs" "$(grep -c 'delete\|rm -rf' "$GH_LOG")" 0
bash "$root/.github/scripts/chief-triage-apply.sh" '7; x' "$tmp/raw" "$tmp/body" >/dev/null 2>&1; check "non-numeric number is refused" "$?" 2
bash "$root/.github/scripts/chief-triage-apply.sh" 7 "$tmp/nope" "$tmp/body" >/dev/null 2>&1; check "missing file is refused" "$?" 2
[ "$fails" -eq 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
