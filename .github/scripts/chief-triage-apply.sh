#!/usr/bin/env bash
# Apply the assignee a triage reply asks for, plus one type label from the issue title, then write the reply
# text without the trailer lines (empty unless the reply asked a question, so nothing is posted). The model has a read-only token, so it asks for
# changes with trailer lines: "ASSIGN: login", "PRIORITY: x" and "REASON: why".
# A legacy "LABELS: a,b"
# line is still read, but needs-human is the only label it can apply: risk is the
# gate's call on the PR, never triage's guess on the issue. Each value is
# checked against a fixed list here; anything else is dropped with a warning.
# Needs GH_TOKEN (write) and GITHUB_REPOSITORY.
# Usage: chief-triage-apply.sh <issue-number> <raw-reply-file> <body-out-file>
set -uo pipefail
num="$1"; raw="$2"; out="$3"
case "$num" in ''|*[!0-9]*) echo "::error::numeric issue number needed" >&2; exit 2 ;; esac
[ -f "$raw" ] || { echo "::error::no reply file" >&2; exit 2; }
# The keys may come wrapped in markdown (**ASSIGN:** login or **ASSIGN: login**) or as
# list items (- **ASSIGN: login**, 1. ASSIGN: login): strip the list marker and the
# wrapper characters before and after the key and at the end of the value.
pre='^[[:space:]>*_`]*([-*+]|[0-9]+[.)])?[[:space:]>*_`]*(\[[ xX]\])?[[:space:]>*_`]*'
key() { grep -E "${pre}$1:" "$raw" | tail -1 | sed -E "s/${pre}$1:[*_\` ]*//; s/[[:space:]*_\`]*\$//"; }
labels="$(key LABELS)"
# The model sometimes adds one parenthetical explanation after a trailer value.
# Strip only that exact shape from an otherwise single token; the fixed
# allowlists below still decide whether the remaining token is valid.
trailer_token() { printf '%s' "$1" | sed -E 's/^([a-zA-Z0-9-]+)[[:blank:]]+\([^()]+\)$/\1/'; }
assign="$(trailer_token "$(key ASSIGN)")"
priority="$(trailer_token "$(key PRIORITY)")"
reason="$(key REASON)"
grep -vE "${pre}(LABELS|ASSIGN|PRIORITY|REASON):" "$raw" | sed -e :a -e '/^[[:space:]]*$/{$d;N;ba' -e '}' > "$out"
# The reason is posted only after a confirmed assignment (below), cleaned to one
# short plain line: no mentions, links or markdown, capped at 200 characters.
reason="$(printf '%s' "$reason" | sed -E 's/\[([^]]*)\]\([^)]*\)/\1/g; s#https?://[^[:space:]]+##g; s/@([A-Za-z0-9-]+)/\1/g; s/^#+[[:space:]]*//; s/[#*_`]//g; s/[[:space:]]+/ /g; s/^ //; s/ $//' | cut -c1-200)"
case "$reason" in *[![:space:]]*) ;; *) reason="" ;; esac
# Only a single short plain question for the owner is ever posted from the reply text.
is_question() {
  local text lines
  text="$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$out" | grep -v '^$' || true)"
  lines="$(printf '%s' "$text" | grep -c . || true)"
  [ "$lines" = 1 ] && [ "${#text}" -le 300 ] || return 1
  case "$text" in *'?' ) ;; *) return 1 ;; esac
  case "$text" in *'@'*|*'http'*|'#'*|*'|'*) return 1 ;; esac
  printf '%s' "$text" > "$out"
}
if ! owned="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json assignees --jq '.assignees | length' 2>/dev/null)" || [[ ! "$owned" =~ ^[0-9]+$ ]]; then
  : > "$out"
  echo "::error::could not verify the current assignees" >&2
  exit 1
fi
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
# Balance: a new issue goes to whichever agent has fewer open assigned issues in the
# org's public repos. The model's size choice stands only on a tie. Counts are read
# live for each issue, so a batch splits as it goes. An unreadable count changes nothing.
open_assigned() {
  local repos repo n total=0
  repos="$(gh api --paginate "orgs/${GITHUB_REPOSITORY%%/*}/repos?type=public&per_page=100" \
    --jq '.[] | select(.archived | not) | .full_name' 2>/dev/null)" || return 1
  [ -n "$repos" ] || return 1
  for repo in $repos; do
    n="$(gh api --paginate "repos/$repo/issues?state=open&assignee=$1&per_page=100" \
      --jq '.[] | select(.pull_request == null) | .number' 2>/dev/null)" || return 1
    total=$((total + $(printf '%s' "$n" | grep -c '^[0-9]')))
  done
  echo "$total"
}
if [ "$owned" = 0 ] && { [ "$assign" = mindfazer ] || [ "$assign" = VetchTheSpy ]; }; then
  if mine="$(open_assigned mindfazer)" && theirs="$(open_assigned VetchTheSpy)"; then
    pick="$assign"
    [ "$mine" -ge "$theirs" ] || pick=mindfazer
    [ "$theirs" -ge "$mine" ] || pick=VetchTheSpy
    if [ "$pick" != "$assign" ]; then
      assign="$pick"
      reason="Fewer open issues (mindfazer $mine, VetchTheSpy $theirs)."
    fi
  else
    echo "::warning::could not count open assigned issues; keeping the size-based choice"
  fi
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
# issue field only when empty (chief.py priority), so a value the Boss set always wins.
# A failed write is a warning, never a triage failure: priority is skipped, not blocking.
case "$priority" in
  "") ;;
  high|normal|low)
    python3 "$(dirname "$0")/chief.py" priority --repo "$GITHUB_REPOSITORY" --issue "$num" --priority "$priority" \
      || echo "::warning::priority write failed for #$num; skipped, not blocking triage" ;;
  *) echo "::warning::priority not on the allowed list (high, normal, low) was dropped" ;;
esac
# The one needs-human case: the model cannot tell what the issue needs, so it
# leaves ASSIGN out and asks one plain question, which is the reply text. Only
# a single short plain question is posted; any other unparsable reply is not
# posted and falls through to the default assignee below.
if [ "$needs" = 0 ] && [ "$assigned" = 0 ] && [ "$owned" = 0 ] && [ -z "$assign" ] && [ -s "$out" ] && is_question; then
  needs=1
  gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-label needs-human >/dev/null || echo "::warning::could not add needs-human"
fi
# Notify only after a new, allowlisted assignment succeeds. The board recognizes
# this notice, with the bot identity and run marker, as a Ready spec signal.
if [ "$needs" = 1 ]; then
  :
elif [ "$assigned" = 1 ] && [ "$owned" = 0 ]; then
  if [ -n "$reason" ]; then
    printf 'Assigned to @%s: %s\n' "$assign" "$reason" > "$out"
  else
    printf 'Assigned to @%s.\n' "$assign" > "$out"
  fi
else
  : > "$out"
fi
# An issue is never left unowned. A reply with no ASSIGN line and no question
# (malformed) gets the default assignee and fails the step visibly, instead of
# needs-human. An outage fallback assigns the same default in the workflow.
if [ "$needs" = 0 ] && [ "$assigned" = 0 ] && [ "$owned" = 0 ]; then
  echo "::error::triage reply for #$num has no ASSIGN line and no question; assigning the default (mindfazer)"
  if gh issue edit "$num" --repo "$GITHUB_REPOSITORY" --add-assignee mindfazer >/dev/null; then
    python3 "$(dirname "$0")/chief.py" triage-recovery record "$num" || echo "::warning::could not record incomplete triage"
  else
    echo "::warning::could not assign mindfazer"
  fi
  exit 1
fi
exit 0
