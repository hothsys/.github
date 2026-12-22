#!/usr/bin/env bash
# Tests push-checks-status.sh (#704). No network: fixture workflow-run
# listings on stdin, one JSON object per page.
set -u
SCRIPT=$(cd "$(dirname "$0")/.." && pwd)/.github/scripts/push-checks-status.sh
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }

run() { # id name status conclusion [event] [branch]
  printf '{"id":%s,"name":"%s","status":"%s","conclusion":%s,"event":"%s","head_branch":"%s"}' \
    "$1" "$2" "$3" "$4" "${5:-push}" "${6:-main}"
}
page() { # total rows...
  local total=$1; shift
  local rows
  rows=$(IFS=,; echo "$*")
  printf '{"total_count":%s,"workflow_runs":[%s]}' "$total" "$rows"
}
status() { printf '%s\n' "$1" | bash "$SCRIPT"; }

GREEN_TESTS=$(run 1 'Chief script tests' completed '"success"')
GREEN_LINT=$(run 2 'Lint' completed '"success"')
GREEN_SHELL=$(run 3 'Shell lint' completed '"success"')

check "all expected checks green is ready" \
  "$(status "$(page 3 "$GREEN_TESTS" "$GREEN_LINT" "$GREEN_SHELL")")" "0 0 3 0"
check "pending test run waits" \
  "$(status "$(page 3 "$(run 1 'Chief script tests' in_progress null)" "$GREEN_LINT" "$GREEN_SHELL")")" "1 0 3 1"
check "failed test run blocks" \
  "$(status "$(page 3 "$(run 1 'Chief script tests' completed '"failure"')" "$GREEN_LINT" "$GREEN_SHELL")")" "0 1 3 1"
check "cancelled run blocks" \
  "$(status "$(page 4 "$GREEN_TESTS" "$GREEN_LINT" "$GREEN_SHELL" "$(run 4 'Other' completed '"cancelled"')")")" "0 1 4 0"
check "skipped and neutral runs do not block" \
  "$(status "$(page 5 "$GREEN_TESTS" "$GREEN_LINT" "$GREEN_SHELL" "$(run 4 'Other' completed '"skipped"')" "$(run 5 'More' completed '"neutral"')")")" "0 0 5 0"
check "expected checks not registered yet waits" \
  "$(status "$(page 1 "$GREEN_LINT")")" "0 0 1 2"
check "empty listing waits for expected checks" \
  "$(status "$(page 0)")" "0 0 0 3"
check "skipped expected check is not green" \
  "$(status "$(page 3 "$(run 1 'Chief script tests' completed '"skipped"')" "$GREEN_LINT" "$GREEN_SHELL")")" "0 0 3 1"

# The waiter itself and the approval-gated deploy never count, and runs
# that were not a push to main are not this commit's push checks.
check "move tag, deploy, and non-push runs are ignored" \
  "$(status "$(page 7 "$GREEN_TESTS" "$GREEN_LINT" "$GREEN_SHELL" \
    "$(run 4 'Move tag' in_progress null)" \
    "$(run 5 'deploy-worker' waiting null)" \
    "$(run 6 'Chief script tests' completed '"failure"' workflow_dispatch main)" \
    "$(run 7 'Lint' completed '"failure"' push feature)")")" "0 0 3 0"

check "complete listing can span pages" \
  "$(status "$(page 3 "$GREEN_TESTS" "$GREEN_LINT") $(page 3 "$GREEN_SHELL")")" "0 0 3 0"

TMP_OUTPUT=$(mktemp)
trap 'rm -f "$TMP_OUTPUT"' EXIT
reject() {
  if printf '%s\n' "$2" | bash "$SCRIPT" >"$TMP_OUTPUT" 2>&1; then
    check "$1" success failure
  else
    check "$1" failure failure
  fi
}
reject "partial listing does not prove checks are done" "$(page 3 "$GREEN_TESTS")"
reject "duplicate run IDs do not prove completeness" \
  "$(page 2 "$GREEN_TESTS" "$GREEN_TESTS")"
reject "missing conclusion field is not confirmation" \
  '{"total_count":1,"workflow_runs":[{"id":1,"name":"Lint","status":"completed","event":"push","head_branch":"main"}]}'
reject "empty response is not an empty listing" ''
reject "an error payload does not promote" '{"message":"forbidden"}'

exit $fail
