#!/usr/bin/env bash
# Post a model-written reply as one bot comment, only if it is clean.
# The model never posts: it writes its reply, and this script is the one place
# that decides whether the text goes out. The check is chief.py check. Anything
# but a clean pass, including a crash of the check, posts a fixed line instead.
# Needs GH_TOKEN, GITHUB_REPOSITORY and the step's own secrets in the environment
# (the check compares the reply with their values). Never prints the reply.
# The reply is passed to gh as a file, never through a shell string.
# Every posted comment opens with a hidden marker, <!-- chief-post:run=<run-id> -->, so
# cleanup can find bot comments by marker and run, never by message text (#489).
# Usage: chief-post.sh <issue-or-pr-number> <reply-file>
set -uo pipefail
num="$1"
file="$2"
case "$num" in ''|*[!0-9]*) echo "::error::chief-post.sh needs a numeric issue number" >&2; exit 2 ;; esac
here="$(cd "$(dirname "$0")" && pwd)"
fixed="$(mktemp)"
printf '%s\n' "<!-- chief-post:run=${GITHUB_RUN_ID:-local} -->" 'The reply was withheld because it did not pass the safety check. A person should look at the run.' '' '## Action Items' '- [ ] A human picks this up.' > "$fixed"
polished="$(mktemp)"
if [ -f "$file" ] && python3 "$here/chief.py" polish < "$file" > "$polished" 2>/dev/null; then
  cp "$polished" "$file"
fi
rm -f "$polished"
if [ -f "$file" ] && reasons="$(python3 "$here/chief.py" check < "$file" 2>/dev/null)"; then
  marked="$(mktemp)"
  printf '<!-- chief-post:run=%s -->\n' "${GITHUB_RUN_ID:-local}" > "$marked"
  cat "$file" >> "$marked"
  gh issue comment "$num" --repo "$GITHUB_REPOSITORY" --body-file "$marked" >/dev/null
  rm -f "$marked"
else
  echo "::warning::Reply for #$num withheld by the safety check (${reasons:-no result})."
  gh issue comment "$num" --repo "$GITHUB_REPOSITORY" --body-file "$fixed" >/dev/null
fi
