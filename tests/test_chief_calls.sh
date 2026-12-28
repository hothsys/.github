#!/usr/bin/env bash
# Tests for chief-calls.sh. No network.
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export CHIEF_CALLS_FILE="$tmp/calls"
calls() { bash "$root/.github/scripts/chief-calls.sh" "$@"; }
fails=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (got '$2', want '$3')"; fails=$((fails+1)); fi; }

check "a job with no model run counts nothing" "$(calls total)" "n=0"
printf '%s\n' '{"type":"step_start"}' 'not json' '{"type":"step_start"}' '{"type":"step_finish"}' > "$tmp/two"
calls add "$tmp/two"
check "each step is one request" "$(calls total)" "n=2"
printf '%s\n' '{"type":"error"}' > "$tmp/err"
calls add "$tmp/err"
calls add "$tmp/missing"
check "a failed run still counts once" "$(calls total)" "n=4"
echo "$fails failure(s)"
[ "$fails" = 0 ]
