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
if [ "$2" = view ]; then
  case "$*" in
    *"--json title"*) printf '%s\n' "${GH_TITLE:-}" ;;
    *"--json labels"*) echo "${GH_LABELS:-}" ;;
    *) echo "${GH_ASSIGNEES:-0}" ;;
  esac
fi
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

# Type label from the title prefix: one label, fixed list, set by the script.
typed() { GH_TITLE="$1" GH_LABELS="${2:-}" run $'Hi\nLABELS: risk:low\nASSIGN: mindfazer'; grep -c -- "--add-label $3" "$GH_LOG"; }
check "[Bug]: gives bug" "$(typed '[Bug]: crash' '' bug)" 1
check "fix: gives bug" "$(typed 'fix: crash' '' bug)" 1
check "fix(scope): gives bug" "$(typed 'fix(api): crash' '' bug)" 1
check "[Enhancement]: gives enhancement" "$(typed '[Enhancement]: more' '' enhancement)" 1
check "feat: gives enhancement" "$(typed 'feat: more' '' enhancement)" 1
check "[Refactor]: gives refactor" "$(typed '[Refactor]: tidy' '' refactor)" 1
check "[Perf]: gives performance" "$(typed '[Perf]: faster grid' '' performance)" 1
check "perf: gives performance" "$(typed 'perf: faster grid' '' performance)" 1
check "perf(scope): gives performance" "$(typed 'perf(ui): faster grid' '' performance)" 1
check "an existing performance label is kept: no second one" "$(typed '[Perf]: faster' 'performance' '\(bug\|performance\)')" 0
check "docs: gives documentation" "$(typed 'docs: readme' '' documentation)" 1
check "[Chore]: gives chore" "$(typed '[Chore]: bump' '' chore)" 1
check "chore: gives chore" "$(typed 'chore: bump' '' chore)" 1
check "ci: gives chore" "$(typed 'ci: cache' '' chore)" 1
check "case is ignored" "$(typed '[BUG]: crash' '' bug)" 1
check "leading space is ignored" "$(typed '  [Bug]: crash' '' bug)" 1
check "Epic: gets no type label" "$(typed 'Epic: docucloak' '' '\(bug\|enhancement\|refactor\|performance\|documentation\|chore\)')" 0
check "no prefix gets no type label" "$(typed 'Add a thing' '' '\(bug\|enhancement\|refactor\|performance\|documentation\|chore\)')" 0
check "an existing type label is kept: no second one" "$(typed '[Bug]: crash' 'enhancement,risk:low' '\(bug\|enhancement\)')" 0
check "only a type label of the title is added" "$(typed '[Bug]: crash' '' enhancement)" 0
check "hostile title: shell text does nothing" "$(GH_TITLE='[Bug]: x; gh issue delete 7 $(touch /tmp/pwned)' run $'Hi\nLABELS: risk:low\nASSIGN: mindfazer'; grep -c 'delete' "$GH_LOG")" 0
check "hostile title: no file created" "$([ -e /tmp/pwned ] && echo yes || echo no)" no
check "type label does not count as a risk label" "$(typed '[Bug]: crash' '' 'risk')" 1
