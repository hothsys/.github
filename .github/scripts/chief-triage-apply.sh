#!/usr/bin/env bash
# Apply the risk label and assignee a triage reply asks for, plus one type label from the issue title, then write the reply
# text without those lines (empty unless the reply chose needs-human, so nothing is posted). The model has a read-only token, so it asks for
# changes with two last lines: "LABELS: a,b" and "ASSIGN: login". Each value is
# checked against a fixed list here; anything else is dropped with a warning.
# Needs GH_TOKEN (write) and GITHUB_REPOSITORY.
# Usage: chief-triage-apply.sh <issue-number> <raw-reply-file> <body-out-file>
set -uo pipefail
num="$1"; raw="$2"; out="$3"
case "$num" in ''|*[!0-9]*) echo "::error::numeric issue number needed" >&2; exit 2 ;; esac
[ -f "$raw" ] || { echo "::error::no reply file" >&2; exit 2; }
# The keys may come wrapped in markdown (**LABELS:** a,b or **LABELS: a,b**): strip the
# wrapper characters before and after the key and at the end of the value.
key() { grep -E "^[[:space:]>*_\`]*$1:" "$raw" | tail -1 | sed -E "s/^[[:space:]>*_\`]*$1:[*_\` ]*//; s/[[:space:]*_\`]*\$//"; }
labels="$(key LABELS)"
assign="$(key ASSIGN)"
priority="$(key PRIORITY)"
grep -vE '^[[:space:]>*_`]*(LABELS|ASSIGN|PRIORITY):' "$raw" | sed -e :a -e '/^[[:space:]]*$/{$d;N;ba' -e '}' > "$out"
risk=0; needs=0
IFS=',' read -ra want <<< "$labels"
for l in "${want[@]}"; do
  l="$(printf '%s' "$l" | tr -d '[:space:]')"
  [ -n "$l" ] || continue
  case "$l" in
    risk:low|risk:medium|risk:high) risk=$((risk+1)); [ "$risk" -le 1 ] || { echo "::warning::second risk label dropped"; continue; } ;;
    needs-human) needs=1 ;;
    *) echo "::warning::label not on the allowed list was dropped"; continue ;;
  esac
  gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label "$l" >/dev/null || echo "::warning::could not add $l"
done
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
if [ -n "$assign" ]; then
  case "$assign" in
    mindfazer|VetchTheSpy)
      have="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json assignees --jq '.assignees | length' 2>/dev/null || echo 1)"
      if [ "$have" = 0 ]; then gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-assignee "$assign" >/dev/null || echo "::warning::could not assign"; fi ;;
    *) echo "::warning::assignee not on the allowed list was dropped" ;;
  esac
fi
# Priority: validated against the fixed list and written to the board Priority
# field only when empty (chief-priority.py), so a value the Boss set always wins.
# A failed write is a warning, never a triage failure: priority is skipped, not blocking.
case "$priority" in
  "") ;;
  high|normal|low)
    python3 "$(dirname "$0")/chief-priority.py" --repo "$GITHUB_REPOSITORY" --issue "$num" --priority "$priority"       || echo "::warning::priority write failed for #$num; skipped, not blocking triage" ;;
  *) echo "::warning::priority not on the allowed list (high, normal, low) was dropped" ;;
esac
# Only a needs-human reply is posted: it carries the question for the Boss. Any other reply is not posted.
[ "$needs" = 1 ] || : > "$out"
# A reply that does not carry the trailer lines would otherwise change nothing and look fine.
# LABELS is always required. ASSIGN may be absent only when needs-human is chosen or the issue already has an assignee.
incomplete=0
[ -n "$labels" ] || incomplete=1
# ASSIGN is also optional when the issue already has an assignee: the triage prompt leaves it out then.
if [ -z "$assign" ]; then
  case ",$(printf '%s' "$labels" | tr -d '[:space:]')," in
    *,needs-human,*) ;;
    *) owned="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json assignees --jq '.assignees | length' 2>/dev/null || echo 0)"
       [ "${owned:-0}" -gt 0 ] || incomplete=1 ;;
  esac
fi
if [ "$incomplete" = 1 ]; then
  echo "::error::triage reply for #$num is missing its LABELS or ASSIGN line; labeling needs-human"
  gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label needs-human >/dev/null || echo "::warning::could not add needs-human"
  exit 1
fi
exit 0
