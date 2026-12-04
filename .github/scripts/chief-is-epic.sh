#!/usr/bin/env bash
# Exit 0 when the issue is an epic or a parent, 1 otherwise.
# Shared by reusable-chief-triage.yml and reusable-chief-sweep.yml.
# Needs GH_TOKEN and GITHUB_REPOSITORY. Usage: chief-is-epic.sh <issue-number>
set -uo pipefail
num="$1"
title="$(gh issue view "$num" --repo "$GITHUB_REPOSITORY" --json title --jq .title)"
total="$(gh api "repos/$GITHUB_REPOSITORY/issues/$num" --jq '.sub_issues_summary.total // 0')"
# "Epic:" titles, themed sub-epics ("<repo>: Core", "<repo>: Performance 2", ...), any issue with sub-issues.
[[ "$title" == Epic:* ]] && exit 0
[[ "$title" =~ ^[A-Za-z0-9._-]+:\ (Core|Performance|CI\ /\ Tests|Security|Docs|Maintenance|UX\ /\ UI|Build\ /\ Release|Triage\ /\ Other)(\ [0-9]+)?$ ]] && exit 0
[ "${total:-0}" -gt 0 ] && exit 0
exit 1
