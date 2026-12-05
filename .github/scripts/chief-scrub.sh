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
pat='declare -x |GH_TOKEN=|GITHUB_TOKEN=|OPENROUTER_API_KEY=|ACTIONS_RUNTIME_TOKEN|ghs_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-or-v1-[A-Za-z0-9]{10,}'
fail='APIError|AI_APICallError|Author identity unknown|Model not found|rate-limited upstream|Process completed with exit code|Traceback \(most recent call last\)|##\[error\]'
[ "$rc" -ne 0 ] && pat="$pat|$fail"
for kind in issues pulls; do
  gh api "repos/$GITHUB_REPOSITORY/$kind/$num/comments?per_page=100&since=$since" \
    --jq '.[] | select(.user.login == "admiral-worlock[bot]") | [.id, .body] | @tsv' 2>/dev/null \
  | while IFS=$'\t' read -r id body; do
      if printf '%s' "$body" | grep -qE "$pat"; then
        echo "Deleting bot comment $id from #$num (matched a failure or secret pattern)"
        gh api -X DELETE "repos/$GITHUB_REPOSITORY/$kind/comments/$id" >/dev/null || true
      fi
    done
done
