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

check "exact headSha match wins" "$(pick "$SHA" '[{"databaseId":7,"headSha":"'$OTHER'","event":"push","headBranch":"main"},{"databaseId":9,"headSha":"'$SHA'","event":"push","headBranch":"main"}]')" 9
check "newest matching run wins (list is newest first)" "$(pick "$SHA" '[{"databaseId":9,"headSha":"'$SHA'","event":"push","headBranch":"main"},{"databaseId":7,"headSha":"'$SHA'","event":"push","headBranch":"main"}]')" 9
check "no match prints nothing" "$(pick "$SHA" '[{"databaseId":7,"headSha":"'$OTHER'","event":"push","headBranch":"main"}]')" ""
check "empty run list prints nothing" "$(pick "$SHA" '[]')" ""
check "pull request run never supplies the artifact" "$(pick "$SHA" '[{"databaseId":9,"headSha":"'$SHA'","event":"pull_request","headBranch":"feature"}]')" ""
check "tag push run never supplies the artifact" "$(pick "$SHA" '[{"databaseId":9,"headSha":"'$SHA'","event":"push","headBranch":"v1.2.3"}]')" ""
check "other branch push run never supplies the artifact" "$(pick "$SHA" '[{"databaseId":9,"headSha":"'$SHA'","event":"push","headBranch":"feature"}]')" ""
check "main push run wins over a newer tag push run" "$(pick "$SHA" '[{"databaseId":11,"headSha":"'$SHA'","event":"push","headBranch":"v1.2.3"},{"databaseId":9,"headSha":"'$SHA'","event":"push","headBranch":"main"}]')" 9
check "push run wins over a newer pull request run" "$(pick "$SHA" '[{"databaseId":11,"headSha":"'$SHA'","event":"pull_request","headBranch":"feature"},{"databaseId":9,"headSha":"'$SHA'","event":"push","headBranch":"main"}]')" 9

# Only a tagged commit that is part of main may publish (#700).
on_main() { if printf '%s' "$2" | bash "$SCRIPT" --check-on-main "$1" >/dev/null 2>&1; then got=0; else got=1; fi; check "$3" "$got" "$4"; }
on_main "$SHA" '{"status":"identical","merge_base_commit":{"sha":"'$SHA'"}}' "tag on the main tip passes" 0
on_main "$SHA" '{"status":"behind","merge_base_commit":{"sha":"'$SHA'"}}' "tag on an older main commit passes" 0
on_main "$SHA" '{"status":"ahead","merge_base_commit":{"sha":"'$OTHER'"}}' "unmerged branch tag is refused" 1
on_main "$SHA" '{"status":"diverged","merge_base_commit":{"sha":"'$OTHER'"}}' "diverged tag is refused" 1
on_main "$SHA" '{"status":"behind","merge_base_commit":{"sha":"'$OTHER'"}}' "merge base mismatch is refused" 1
on_main "$SHA" '{"status":"behind"}' "missing merge base is refused" 1
on_main "$SHA" '{"message":"forbidden"}' "error payload is refused" 1
on_main "$SHA" '' "empty comparison is refused" 1

TMP_OUTPUT=$(mktemp)
trap 'rm -f "$TMP_OUTPUT"' EXIT
if pick "$SHA" '' >"$TMP_OUTPUT" 2>&1; then
  check "missing run data is not a confirmed no-build result" success failure
else
  check "missing run data is not a confirmed no-build result" failure failure
fi

# The API returns one JSON object per page; confirm the full listing before fallback.
artifact() { printf '%s\n' "$1" | bash "$SCRIPT" --pick-artifact 'delta mac'; }
select_artifact() {
  if value=$(artifact "$2"); then check "$1" "$value" "$3"; else check "$1" lookup-failed "$3"; fi
}
select_artifact "live exact artifact selected by ID" '{"total_count":2,"artifacts":[{"id":7,"name":"other","expired":false},{"id":9,"name":"delta mac","expired":false}]}' 9
select_artifact "empty listing proves artifact is missing" '{"total_count":0,"artifacts":[]}' ""
select_artifact "expired exact artifact does not select another name" '{"total_count":2,"artifacts":[{"id":7,"name":"other","expired":false},{"id":9,"name":"delta mac","expired":true}]}' ""
select_artifact "complete listing can span pages" '{"total_count":2,"artifacts":[{"id":7,"name":"other","expired":false}]} {"total_count":2,"artifacts":[{"id":9,"name":"delta mac","expired":false}]}' 9
reject() {
  if artifact "$2" >"$TMP_OUTPUT" 2>&1; then check "$1" success failure; else check "$1" failure failure; fi
}
reject "partial listing does not mean missing" '{"total_count":2,"artifacts":[{"id":7,"name":"other","expired":false}]}'
reject "duplicate listed IDs do not prove completeness" '{"total_count":2,"artifacts":[{"id":7,"name":"other","expired":false},{"id":7,"name":"other","expired":false}]}'
reject "multiple live artifacts with the intended name are ambiguous" '{"total_count":2,"artifacts":[{"id":7,"name":"delta mac","expired":false},{"id":9,"name":"delta mac","expired":false}]}'
reject "missing expiration metadata is not confirmation" '{"total_count":1,"artifacts":[{"id":9,"name":"delta mac"}]}'
reject "empty response is not an empty listing" ''
reject "an error payload does not trigger a fallback" '{"message":"forbidden"}'

exit $fail
