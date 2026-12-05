#!/usr/bin/env bash
# Post a model-written reply as one bot comment, only if it is clean.
# The model never posts: it writes its reply, and this script is the one place
# that decides whether the text goes out. Text that looks like a secret, a runner
# environment dump or an error dump is dropped and a fixed line is posted instead.
# Needs GH_TOKEN and GITHUB_REPOSITORY. Never prints the reply.
# Usage: chief-post.sh <issue-or-pr-number> <reply-file>
set -uo pipefail
num="$1"
file="$2"
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/chief-patterns.sh"
max=4000
fixed='The reply was withheld because it did not pass the safety check. A person should look at the run.

## Action Items
- [ ] A human picks this up.'
clean=1
[ -s "$file" ] || clean=0
[ "$(wc -c < "$file")" -le "$max" ] || clean=0
grep -qE "$CHIEF_SECRET_PAT|$CHIEF_FAIL_PAT|$CHIEF_BLOB_PAT" "$file" && clean=0
[ "$(grep -cE "$CHIEF_ENVLINE_PAT" "$file")" -lt 3 ] || clean=0
if [ "$clean" -eq 1 ]; then
  gh issue comment "$num" --repo "$GITHUB_REPOSITORY" --body-file "$file" >/dev/null
else
  echo "::warning::Reply for #$num withheld by the safety check."
  printf '%s\n' "$fixed" > "$file.fixed"
  gh issue comment "$num" --repo "$GITHUB_REPOSITORY" --body-file "$file.fixed" >/dev/null
fi
