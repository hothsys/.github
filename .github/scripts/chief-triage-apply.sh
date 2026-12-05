#!/usr/bin/env bash
# Apply the labels and assignee a triage reply asks for, then write the reply
# text without those lines. The model has a read-only token, so it asks for
# changes with two last lines: "LABELS: a,b" and "ASSIGN: login". Each value is
# checked against a fixed list here; anything else is dropped with a warning.
# Needs GH_TOKEN (write) and GITHUB_REPOSITORY.
# Usage: chief-triage-apply.sh <issue-number> <raw-reply-file> <body-out-file>
set -uo pipefail
num="$1"; raw="$2"; out="$3"
case "$num" in ''|*[!0-9]*) echo "::error::numeric issue number needed" >&2; exit 2 ;; esac
[ -f "$raw" ] || { echo "::error::no reply file" >&2; exit 2; }
labels="$(grep -E '^LABELS:' "$raw" | tail -1 | sed 's/^LABELS:[[:space:]]*//; s/[[:space:]]*$//')"
assign="$(grep -E '^ASSIGN:' "$raw" | tail -1 | sed 's/^ASSIGN:[[:space:]]*//; s/[[:space:]]*$//')"
grep -vE '^(LABELS|ASSIGN):' "$raw" | sed -e :a -e '/^[[:space:]]*$/{$d;N;ba' -e '}' > "$out"
risk=0; agent=0
IFS=',' read -ra want <<< "$labels"
for l in "${want[@]}"; do
  l="$(printf '%s' "$l" | tr -d '[:space:]')"
  [ -n "$l" ] || continue
  case "$l" in
    risk:low|risk:medium|risk:high) risk=$((risk+1)); [ "$risk" -le 1 ] || { echo "::warning::second risk label dropped"; continue; } ;;
    agent:mindfazer|agent:vetch) agent=$((agent+1)); [ "$agent" -le 1 ] || { echo "::warning::second agent label dropped"; continue; } ;;
    status:ready|needs-human) ;;
    *) echo "::warning::label not on the allowed list was dropped"; continue ;;
  esac
  gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label "$l" >/dev/null || echo "::warning::could not add $l"
done
if [ -n "$assign" ]; then
  case "$assign" in
    mindfazer|VetchTheSpy)
      have="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json assignees --jq '.assignees | length' 2>/dev/null || echo 1)"
      if [ "$have" = 0 ]; then gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-assignee "$assign" >/dev/null || echo "::warning::could not assign"; fi ;;
    *) echo "::warning::assignee not on the allowed list was dropped" ;;
  esac
fi
exit 0
