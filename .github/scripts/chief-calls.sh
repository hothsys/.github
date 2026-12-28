#!/usr/bin/env bash
# Count the model requests a chief job makes, for the weekly measurement.
# Usage: chief-calls.sh add <opencode-log.jsonl>   one opencode run: one request per
#          step_start event, and at least one (a failed run still asked).
#        chief-calls.sh total                      print n=<sum> for GITHUB_OUTPUT
# Best effort: it never fails the job.
set -uo pipefail
file="${CHIEF_CALLS_FILE:-/tmp/chief-calls}"
case "${1:-}" in
  add)
    n="$(jq -R -r 'fromjson? | select(.type == "step_start") | 1' "${2:-/dev/null}" 2>/dev/null | wc -l | tr -d '[:space:]')"
    [ "${n:-0}" -gt 0 ] || n=1
    echo "$n" >> "$file" || true
    ;;
  total)
    echo "n=$(awk '{s += $1} END {print s + 0}' "$file" 2>/dev/null || echo 0)"
    ;;
  *) echo "usage: chief-calls.sh add <log> | total" >&2 ;;
esac
exit 0
