#!/usr/bin/env bash
# Apply the assignee a triage reply asks for, plus one type label from the issue title, then write the reply
# text without the trailer lines (empty unless the reply asked a question, so nothing is posted). The model has a read-only token, so it asks for
# changes with trailer lines: "ASSIGN: login" and "PRIORITY: x". A legacy "LABELS: a,b"
# line is still read, but needs-human is the only label it can apply: risk is the
# gate's call on the PR, never triage's guess on the issue. Each value is
# checked against a fixed list here; anything else is dropped with a warning.
# Needs GH_TOKEN (write) and GITHUB_REPOSITORY.
# Usage: chief-triage-apply.sh <issue-number> <raw-reply-file> <body-out-file>
set -uo pipefail
num="$1"; raw="$2"; out="$3"
case "$num" in ''|*[!0-9]*) echo "::error::numeric issue number needed" >&2; exit 2 ;; esac
[ -f "$raw" ] || { echo "::error::no reply file" >&2; exit 2; }
# The keys may come wrapped in markdown (**ASSIGN:** login or **ASSIGN: login**): strip the
# wrapper characters before and after the key and at the end of the value.
key() { grep -E "^[[:space:]>*_\`]*$1:" "$raw" | tail -1 | sed -E "s/^[[:space:]>*_\`]*$1:[*_\` ]*//; s/[[:space:]*_\`]*\$//"; }
labels="$(key LABELS)"
assign="$(key ASSIGN)"
priority="$(key PRIORITY)"
grep -vE '^[[:space:]>*_`]*(LABELS|ASSIGN|PRIORITY):' "$raw" | sed -e :a -e '/^[[:space:]]*$/{$d;N;ba' -e '}' > "$out"
owned="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json assignees --jq '.assignees | length' 2>/dev/null || echo 0)"
needs=0
IFS=',' read -ra want <<< "$labels"
for l in "${want[@]}"; do
  l="$(printf '%s' "$l" | tr -d '[:space:]')"
  [ -n "$l" ] || continue
  case "$l" in
    needs-human) needs=1 ;;
    risk:low|risk:medium|risk:high) echo "::warning::risk labels are the gate's call on the PR, not triage's; $l dropped" ;;
    *) echo "::warning::label not on the allowed list was dropped"; continue ;;
  esac
done
[ "$needs" = 0 ] || gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label needs-human >/dev/null || echo "::warning::could not add needs-human"
# One type label from the issue title prefix, set here and not by the model. Fixed list; an issue that
# already has a type label keeps it, and an epic or an unknown prefix gets none.
title="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json title --jq .title 2>/dev/null | head -1 | tr 'A-Z' 'a-z')"
title="${title#"${title%%[![:space:]]*}"}"
case "$title" in
  "[bug]"*|fix:*|fix\(*) type=bug ;;
  "[enhancement]"*|feat:*|feat\(*) type=enhancement ;;
  "[refactor]"*|refactor:*|refactor\(*) type=refactor ;;
  "[perf]"*|perf:*|perf\(*) type=performance ;;
  docs:*|docs\(*) type=documentation ;;
  "[chore]"*|chore:*|chore\(*|ci:*|ci\(*) type=chore ;;
  *) type="" ;;
esac
if [ -n "$type" ]; then
  have="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json labels --jq '[.labels[].name] | join(",")' 2>/dev/null || echo "")"
  case ",$have," in
    *,bug,*|*,enhancement,*|*,refactor,*|*,performance,*|*,documentation,*|*,chore,*) ;;
    *) gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label "$type" >/dev/null || echo "::warning::could not add $type" ;;
  esac
fi
assigned=0
if [ -n "$assign" ]; then
  case "$assign" in
    mindfazer|VetchTheSpy)
      if [ "$owned" = 0 ]; then
        if gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-assignee "$assign" >/dev/null; then
          assigned=1
        else
          echo "::warning::could not assign"
        fi
      fi ;;
    *) echo "::warning::assignee not on the allowed list was dropped" ;;
  esac
fi
# Priority: validated against the fixed list and written to the board Priority
# issue field only when empty (chief-priority.py), so a value the Boss set always wins.
# A failed write is a warning, never a triage failure: priority is skipped, not blocking.
case "$priority" in
  "") ;;
  high|normal|low)
    python3 "$(dirname "$0")/chief-priority.py" --repo "$GITHUB_REPOSITORY" --issue "$num" --priority "$priority"       || echo "::warning::priority write failed for #$num; skipped, not blocking triage" ;;
  *) echo "::warning::priority not on the allowed list (high, normal, low) was dropped" ;;
esac
# The one needs-human case: the model cannot tell what the issue needs, so it
# leaves ASSIGN out and asks one plain question, which is the reply text. Only
# a question is posted; any other reply is not posted.
if [ "$needs" = 0 ] && [ "$assigned" = 0 ] && [ "$owned" = 0 ] && [ -z "$assign" ] && [ -s "$out" ]; then
  needs=1
  gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label needs-human >/dev/null || echo "::warning::could not add needs-human"
fi
[ "$needs" = 1 ] || : > "$out"
# An issue is never left unowned. A reply with no ASSIGN line and no question
# (malformed) gets the default assignee and fails the step visibly, instead of
# needs-human. An outage fallback assigns the same default in the workflow.
if [ "$needs" = 0 ] && [ "$assigned" = 0 ] && [ "$owned" = 0 ]; then
  echo "::error::triage reply for #$num has no ASSIGN line and no question; assigning the default (mindfazer)"
  gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-assignee mindfazer >/dev/null || echo "::warning::could not assign mindfazer"
  exit 1
fi
exit 0
