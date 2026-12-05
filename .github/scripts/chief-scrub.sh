#!/usr/bin/env bash
# Delete bot comments on an issue or PR that look like a model error dump or
# a runner environment dump. Run after EVERY model attempt, success or not.
# Needs GH_TOKEN and GITHUB_REPOSITORY. Usage: chief-scrub.sh <number> <exit-code>
# After a successful run (exit code 0) only secret and env patterns match, so a
# normal proposal that mentions an error is kept.
# Never prints comment bodies.
set -uo pipefail
num="$1"
rc="${2:-1}"
since="$(date -u -d '30 minutes ago' +%Y-%m-%dT%H:%M:%SZ)"
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/chief-patterns.sh"
pat="$CHIEF_SECRET_PAT"
fail="$CHIEF_FAIL_PAT"
[ "$rc" -ne 0 ] && pat="$pat|$fail"
failed=0
for kind in issues pulls; do
  # A plain issue has no pulls endpoint (404), which is expected; a failed issues
  # listing is a real failure and must be visible.
  if ! list="$(gh api "repos/$GITHUB_REPOSITORY/$kind/$num/comments?per_page=100&since=$since" \
    --jq '.[] | select(.user.login == "admiral-worlock[bot]") | [.id, .body] | @tsv' 2>/dev/null)"; then
    if [ "$kind" = issues ]; then echo "Could not list issue comments on #$num to scrub." >&2; failed=1; fi
    continue
  fi
  printf '%s\n' "$list" | while IFS=$'\t' read -r id body; do
    [ -n "$id" ] || continue
    if printf '%s' "$body" | grep -qE "$pat"; then
      echo "Deleting bot comment $id from #$num (matched a failure or secret pattern)"
      gh api -X DELETE "repos/$GITHUB_REPOSITORY/$kind/comments/$id" >/dev/null || true
    fi
  done
done
exit "$failed"
