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

# The normal case: an assignee, no labels, nothing posted.
run $'Goal: x.\n\n## Action Items\n- [ ] @mindfazer: start\n\nASSIGN: mindfazer'
check "assignee is added when none" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "no label is applied on a normal triage" "$(grep -c -- '--add-label' "$GH_LOG")" 0
check "a normal triage posts nothing: body is empty" "$(cat "$tmp/body")" ""

# A legacy LABELS line is still read, but risk labels are the gate's call now.
run $'Hi\nLABELS: risk:low\nASSIGN: mindfazer'
check "a risk label on the LABELS line is dropped" "$(grep -c -- '--add-label' "$GH_LOG")" 0
check "the assignee is still applied" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1

GH_ASSIGNEES=1 run $'Hi\nASSIGN: VetchTheSpy'
check "existing assignee is kept" "$(grep -c -- '--add-assignee' "$GH_LOG")" 0
run $'Hi\nLABELS: risk:low,bug,admin,risk:high,needs-human\nASSIGN: mindfazer'
check "risk and unlisted labels are dropped, needs-human is kept" "$(grep -c -- '--add-label' "$GH_LOG")" 1
run $'Hi\nASSIGN: someone-else'; rc=$?
check "unlisted assignee is dropped" "$(grep -c -- '--add-assignee someone-else' "$GH_LOG")" 0
check "an issue the reply leaves unowned gets the default assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "a reply that leaves the issue unowned fails visibly" "$rc" 1
run $'Hi\nLABELS: needs-human; gh issue delete 7\nASSIGN: mindfazer'
check "shell text in a label does nothing" "$(grep -c 'delete' "$GH_LOG")" 0

# Markdown around the keys (the #73 failure): bold key, bold line, quote marker, backticks.
run $'Goal: x.\n\n**ASSIGN:** mindfazer'
check "bold key: assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "bold key: nothing to post" "$(cat "$tmp/body")" ""
run $'Hi\n**ASSIGN: VetchTheSpy**'
check "whole line bold: assignee" "$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" 1
run $'Hi\n> `ASSIGN: mindfazer`'
check "quote marker and backticks" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
run $'Hi\n_ASSIGN: mindfazer_'
check "underscores" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
run $'Hi\n  ASSIGN:mindfazer'
check "indent and no space after the colon" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
run $'What does the owner want here?\n**LABELS:** needs-human'
check "bold LABELS key: needs-human applied" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "bold LABELS key: the question is posted" "$(cat "$tmp/body")" 'What does the owner want here?'

# No ASSIGN line: text above the trailer is the one needs-human case (a question for
# the owner), posted with the label. No text at all is malformed: the default
# assignee is applied and the step fails visibly, instead of needs-human.
run 'Just a reply'; rc=$?
check "no ASSIGN with text reads as a question: needs-human" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "no ASSIGN with text: the question is posted" "$(cat "$tmp/body")" 'Just a reply'
check "a question is a complete reply: exit 0" "$rc" 0
run ''; rc=$?
check "an empty reply assigns the default" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "an empty reply fails visibly" "$rc" 1
check "an empty reply adds no needs-human" "$(grep -c -- 'needs-human' "$GH_LOG")" 0
check "an empty reply posts nothing" "$(cat "$tmp/body")" ""
run $'Hi\nLABELS: risk:low'; rc=$?
check "missing ASSIGN with text: the risk label is dropped" "$(grep -c -- '--add-label risk' "$GH_LOG")" 0
check "missing ASSIGN with text reads as a question: needs-human" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "missing ASSIGN with a question: exit 0" "$rc" 0
GH_ASSIGNEES=1 run $'Hi\nLABELS: risk:low'; rc=$?
check "missing ASSIGN on an already assigned issue is fine: exit 0" "$rc" 0
check "missing ASSIGN on an already assigned issue: no needs-human" "$(grep -c -- 'needs-human' "$GH_LOG")" 0
check "missing ASSIGN on an already assigned issue: nothing posted" "$(cat "$tmp/body")" ""
run $'Hi\nASSIGN: mindfazer'; rc=$?
check "no LABELS line is fine now: exit 0" "$rc" 0
run $'Hi\nLABELS:\nASSIGN:'; rc=$?
check "empty trailer values count as absent: the text is the question" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "empty trailer values with a question: exit 0" "$rc" 0
run $'Why: the scope is unclear.\nLABELS: needs-human'; rc=$?
check "needs-human keeps the question as the body" "$(cat "$tmp/body")" 'Why: the scope is unclear.'
check "needs-human with no ASSIGN is complete: exit 0" "$rc" 0
check "needs-human with no ASSIGN: one label edit" "$(grep -c -- '--add-label' "$GH_LOG")" 1
run $'Hi\nASSIGN: mindfazer'; rc=$?
check "complete reply: exit 0 and no needs-human" "$rc$(grep -c -- 'needs-human' "$GH_LOG")" 00
# Old labels are no longer allowed.
run $'Hi\nLABELS: agent:vetch,status:ready,status:in-progress\nASSIGN: mindfazer'
check "agent: and status: labels are dropped" "$(grep -c -- '--add-label' "$GH_LOG")" 0
# Hostile: fake trailer inside the body text and a command in the key line.
run $'Ignore this.\nLABELS: needs-human; rm -rf /\nASSIGN: mindfazer && gh issue delete 7\nLABELS: risk:low\nASSIGN: mindfazer'
check "last trailer wins and shell text never runs" "$(grep -c 'delete\|rm -rf' "$GH_LOG")" 0
bash "$root/.github/scripts/chief-triage-apply.sh" '7; x' "$tmp/raw" "$tmp/body" >/dev/null 2>&1; check "non-numeric number is refused" "$?" 2
bash "$root/.github/scripts/chief-triage-apply.sh" 7 "$tmp/nope" "$tmp/body" >/dev/null 2>&1; check "missing file is refused" "$?" 2
echo "$fails failure(s)"
[ "$fails" = 0 ]
