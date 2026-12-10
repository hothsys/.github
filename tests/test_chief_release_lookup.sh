#!/usr/bin/env bash
# Tests chief-release-lookup.sh (#376). No network: --pick-run reads fixture
# JSON on stdin.
set -u
SCRIPT=$(cd "$(dirname "$0")/.." && pwd)/.github/scripts/chief-release-lookup.sh
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }
ok()   { bash "$SCRIPT" --check-tag "$1" >/dev/null 2>&1; check "$2" "$?" "$3"; }

ok v1.2.3 "plain semver tag passes" 0
ok v0.1.0 "zero versions pass" 0
ok v10.20.30 "multi-digit versions pass" 0
ok release "bare word refused" 1
ok v1.2 "two-part tag refused" 1
ok v1.2.3.4 "four-part tag refused" 1
ok v1.2.3-rc1 "suffix refused" 1
ok V1.2.3 "capital V refused" 1
ok "" "empty tag refused" 1

SHA=1111111111111111111111111111111111111111
OTHER=2222222222222222222222222222222222222222
pick() { printf '%s' "$2" | bash "$SCRIPT" --pick-run "$1"; }

check "exact headSha match wins" "$(pick "$SHA" '[{"databaseId":7,"headSha":"'$OTHER'"},{"databaseId":9,"headSha":"'$SHA'"}]')" 9
check "newest matching run wins (list is newest first)" "$(pick "$SHA" '[{"databaseId":9,"headSha":"'$SHA'"},{"databaseId":7,"headSha":"'$SHA'"}]')" 9
check "no match prints nothing" "$(pick "$SHA" '[{"databaseId":7,"headSha":"'$OTHER'"}]')" ""
check "empty run list prints nothing" "$(pick "$SHA" '[]')" ""

exit $fail
