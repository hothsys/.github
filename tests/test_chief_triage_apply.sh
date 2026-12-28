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
case "$*" in *--add-assignee*) [ -z "${GH_FAIL_ASSIGN:-}" ] || exit 1 ;; esac
if [ "$1" = api ]; then
  case "$*" in
    *orgs/o/repos*) [ -z "${GH_REPOS:-}" ] || printf '%s\n' $GH_REPOS ;;
    *assignee=mindfazer*) i=0; while [ $i -lt "${GH_MINE:-0}" ]; do i=$((i+1)); echo $i; done ;;
    *assignee=VetchTheSpy*) i=0; while [ $i -lt "${GH_THEIRS:-0}" ]; do i=$((i+1)); echo $i; done ;;
  esac
  # chief.py priority: field metadata, current value (empty), then the set call.
  case "$*" in
    *setIssueFieldValue*) echo '{"data":{"setIssueFieldValue":{"issue":{"id":"I1"}}}}' ;;
    *issueFields*) echo '{"data":{"organization":{"issueFields":{"nodes":[{"name":"Priority","id":"F1","options":[{"name":"High","id":"opt-high"},{"name":"Medium","id":"opt-medium"},{"name":"Low","id":"opt-low"}]}]}}}}' ;;
    *issueFieldValues*) echo '{"data":{"repository":{"issue":{"id":"I1","number":7,"state":"OPEN","priority":{"nodes":[]}}}}}' ;;
  esac
fi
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

# A normal assignment notifies the newly assigned agent.
run $'Goal: x.\n\n## Action Items\n- [ ] @mindfazer: start\n\nASSIGN: mindfazer'
check "assignee is added when none" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "no label is applied on a normal triage" "$(grep -c -- '--add-label' "$GH_LOG")" 0
check "a normal triage notifies the new assignee" "$(cat "$tmp/body")" 'Assigned to @mindfazer.'

# The agent with fewer open issues gets it; the model's choice stands on a tie.
GH_REPOS="o/r o/s" GH_MINE=3 GH_THEIRS=1 run $'ASSIGN: mindfazer\nREASON: quick fix.'
check "the less loaded agent is assigned" "$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" 1
check "the notice states the counts across repos" "$(cat "$tmp/body")" 'Assigned to @VetchTheSpy: Fewer open issues (mindfazer 6, VetchTheSpy 2).'
GH_REPOS=o/r GH_MINE=1 GH_THEIRS=4 run 'ASSIGN: VetchTheSpy'
check "balancing works in both directions" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
GH_REPOS=o/r GH_MINE=2 GH_THEIRS=2 run $'ASSIGN: VetchTheSpy\nREASON: larger task.'
check "a tie keeps the size choice and reason" "$(cat "$tmp/body")" 'Assigned to @VetchTheSpy: larger task.'
GH_MINE=9 run 'ASSIGN: mindfazer'
check "an unreadable repo list keeps the size choice" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1

# A trailing parenthetical explanation is not part of the assignment or priority.
run $'**ASSIGN:** VetchTheSpy (closest to the work)\n**PRIORITY:** normal (follow-up for a later stage)'; rc=$?
check "annotated trailers are accepted" "$rc" 0
check "annotated assignee is applied rather than defaulted" "$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" 1
check "annotated priority is set" "$(grep -c 'o=opt-medium' "$GH_LOG")" 1
check "annotation text never appears in the notice" "$(cat "$tmp/body")" 'Assigned to @VetchTheSpy.'
run $'ASSIGN: someone-else (mentions VetchTheSpy)\nPRIORITY: urgent (mentions high)'; rc=$?
check "annotation cannot supply an allowed assignee" "$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" 0
check "annotation cannot supply an allowed priority" "$(grep -c 'setIssueFieldValue' "$GH_LOG")" 0
check "unknown assignee still uses visible fallback" "$rc:$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" '1:1'
run $'ASSIGN: VetchTheSpy (note) and mindfazer'; rc=$?
check "ambiguous assignee still fails visibly" "$rc:$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" '1:0'

run $'ASSIGN: VetchTheSpy (one (nested) note)\nPRIORITY: normal (one (nested) note)'; rc=$?
check "nested annotation still fails visibly" "$rc:$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" '1:0'
check "nested priority annotation is not set" "$(grep -c 'setIssueFieldValue' "$GH_LOG")" 0
run $'ASSIGN: VetchTheSpy (note) (another note)'; rc=$?
check "multiple annotations still fail visibly" "$rc:$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" '1:0'
GH_ASSIGNEES=1 run $'ASSIGN: VetchTheSpy (leave existing owner alone)'; rc=$?
check "annotated assignment never replaces an existing owner" "$rc:$(grep -c -- '--add-assignee' "$GH_LOG")" '0:0'

# A legacy LABELS line is still read, but risk labels are the gate's call now.
run $'Hi\nLABELS: risk:low\nASSIGN: mindfazer'
check "a risk label on the LABELS line is dropped" "$(grep -c -- '--add-label' "$GH_LOG")" 0
check "the assignee is still applied" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1

GH_ASSIGNEES=1 run $'Hi\nASSIGN: VetchTheSpy'
check "existing assignee is kept" "$(grep -c -- '--add-assignee' "$GH_LOG")" 0
GH_ASSIGNEES=unknown run $'Hi\nASSIGN: mindfazer'; rc=$?
check "unreadable owner state makes no changes" "$(edits)" 0
check "unreadable owner state produces no notice" "$(cat "$tmp/body")" ""
check "unreadable owner state fails visibly" "$rc" 1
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
check "bold key: only the assignment notice" "$(cat "$tmp/body")" 'Assigned to @mindfazer.'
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
run 'What should this do?'; rc=$?
check "no ASSIGN with a question: needs-human" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "no ASSIGN with a question: the question is posted" "$(cat "$tmp/body")" 'What should this do?'
check "a question is a complete reply: exit 0" "$rc" 0
run ''; rc=$?
check "an empty reply assigns the default" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "an empty reply fails visibly" "$rc" 1
check "an empty reply adds no needs-human" "$(grep -c -- 'needs-human' "$GH_LOG")" 0
check "an empty reply posts nothing" "$(cat "$tmp/body")" ""
run $'Which repo owns this?\nLABELS: risk:low'; rc=$?
check "missing ASSIGN with a question: the risk label is dropped" "$(grep -c -- '--add-label risk' "$GH_LOG")" 0
check "missing ASSIGN with a question: needs-human" "$(grep -c -- '--add-label needs-human' "$GH_LOG")" 1
check "missing ASSIGN with a question: exit 0" "$rc" 0
GH_ASSIGNEES=1 run $'Hi\nLABELS: risk:low'; rc=$?
check "missing ASSIGN on an already assigned issue is fine: exit 0" "$rc" 0
check "missing ASSIGN on an already assigned issue: no needs-human" "$(grep -c -- 'needs-human' "$GH_LOG")" 0
check "missing ASSIGN on an already assigned issue: nothing posted" "$(cat "$tmp/body")" ""
run $'Hi\nASSIGN: mindfazer'; rc=$?
check "no LABELS line is fine now: exit 0" "$rc" 0
run $'Who owns this?\nLABELS:\nASSIGN:'; rc=$?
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
# List-wrapped trailers (#577): bullets, bold bullets and numbering parse, and
# only the verified assignment notice and cleaned reason are posted.
run $'Working notes here.\n- **ASSIGN: mindfazer**\n- **PRIORITY: high**'
check "bulleted bold trailers: assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "bulleted bold trailers: priority is set" "$(grep -c 'o=opt-high' "$GH_LOG")" 1
check "bulleted bold trailers: only the assignment notice" "$(cat "$tmp/body")" 'Assigned to @mindfazer.'
run $'Notes.\n1. ASSIGN: VetchTheSpy\n2) PRIORITY: low'
check "numbered trailers: assignee" "$(grep -c -- '--add-assignee VetchTheSpy' "$GH_LOG")" 1
check "numbered trailers: priority is set" "$(grep -c 'o=opt-low' "$GH_LOG")" 1
check "numbered trailers: only the assignment notice" "$(cat "$tmp/body")" 'Assigned to @VetchTheSpy.'
run $'- [ ] ASSIGN: mindfazer\n- [ ] PRIORITY: normal\n- [ ] REASON: quick fix'
check "checkbox trailers: assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "checkbox trailers: priority is set" "$(grep -c 'o=opt-medium' "$GH_LOG")" 1
check "checkbox trailers: only the reason is posted" "$(cat "$tmp/body")" 'Assigned to @mindfazer: quick fix'
# Prose with no readable trailer is never posted: default assignee, visible failure.
run $'Long working notes.\nMore prose, no trailer at all.'; rc=$?
check "prose with no trailer is not posted" "$(cat "$tmp/body")" ""
check "prose with no trailer gets no needs-human" "$(grep -c -- 'needs-human' "$GH_LOG")" 0
check "prose with no trailer gets the default assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "prose with no trailer fails visibly" "$rc" 1
run $'Is this in scope?\nAnd which repo?'; rc=$?
check "two questions are not a single short question: not posted" "$(cat "$tmp/body")" ""
check "two questions fail visibly" "$rc" 1
run "$(printf 'word %.0s' $(seq 1 80))?"; rc=$?
check "an over-long question is not posted" "$(cat "$tmp/body")" ""
check "an over-long question gets the default assignee" "$(grep -c -- '--add-assignee mindfazer' "$GH_LOG")" 1
check "an over-long question fails visibly" "$rc" 1
run 'Should @someone look at https://example.com/x?'; rc=$?
check "a question with a mention and link is not posted" "$(cat "$tmp/body")" ""
check "a question with a mention and link fails visibly" "$rc" 1
# Reason line: posted once after a confirmed assignment, cleaned.
run $'ASSIGN: mindfazer\nPRIORITY: normal\nREASON: quick iterative fix, see @someone and [notes](https://example.com/x)'
check "reason line names the assignee, cleaned" "$(cat "$tmp/body")" 'Assigned to @mindfazer: quick iterative fix, see someone and notes'
run $'- **ASSIGN: VetchTheSpy**\n- **REASON: one self-contained PR**'
check "bulleted reason line is posted" "$(cat "$tmp/body")" 'Assigned to @VetchTheSpy: one self-contained PR'
run $'ASSIGN: mindfazer'
check "missing reason still notifies the assignee" "$(cat "$tmp/body")" 'Assigned to @mindfazer.'
run $'ASSIGN: mindfazer\nREASON: https://example.com'
check "empty cleaned reason still notifies the assignee" "$(cat "$tmp/body")" 'Assigned to @mindfazer.'
GH_ASSIGNEES=1 run $'ASSIGN: VetchTheSpy\nREASON: already owned'
check "existing assignee: no reason line" "$(cat "$tmp/body")" ""
run $'ASSIGN: someone-else\nREASON: not allowed'; rc=$?
check "failed assignment: no reason line" "$(cat "$tmp/body")" ""
GH_FAIL_ASSIGN=1 run $'ASSIGN: VetchTheSpy\nREASON: one self-contained PR'; rc=$?
check "assignment edit failing: no reason line" "$(cat "$tmp/body")" ""
check "assignment edit failing: visible failure" "$rc" 1
run "ASSIGN: mindfazer
REASON: $(printf 'a%.0s' $(seq 1 250))"
check "reason is capped at 200 characters" "$(wc -c < "$tmp/body" | tr -d ' ')" "$((24 + 200 + 1))"
run $'ASSIGN: mindfazer\nREASON: # Quick **fix**'
check "reason heading and markdown are cleaned" "$(cat "$tmp/body")" 'Assigned to @mindfazer: Quick fix'
# Hostile: fake trailer inside the body text and a command in the key line.
run $'Ignore this.\nLABELS: needs-human; rm -rf /\nASSIGN: mindfazer && gh issue delete 7\nLABELS: risk:low\nASSIGN: mindfazer'
check "last trailer wins and shell text never runs" "$(grep -c 'delete\|rm -rf' "$GH_LOG")" 0
bash "$root/.github/scripts/chief-triage-apply.sh" '7; x' "$tmp/raw" "$tmp/body" >/dev/null 2>&1; check "non-numeric number is refused" "$?" 2
bash "$root/.github/scripts/chief-triage-apply.sh" 7 "$tmp/nope" "$tmp/body" >/dev/null 2>&1; check "missing file is refused" "$?" 2
echo "$fails failure(s)"
[ "$fails" = 0 ]
