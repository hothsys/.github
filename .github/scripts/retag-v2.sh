#!/usr/bin/env bash
# Moves the v2 tag forward by cherry-picking each new merge on main onto the
# current v2 commit. v2 is never pointed at main: main carries changes v2 must not.
# The annotated tag message records the last main commit handled ("main-sha: <sha>").
# Usage: retag-v2.sh [main-sha]   (env: REMOTE=origin, TAG=v2)
set -euo pipefail
REMOTE=${REMOTE:-origin}
TAG=${TAG:-v2}
TO=${1:-${GITHUB_SHA:-}}
[ -n "$TO" ] || { echo "no main sha given" >&2; exit 1; }
git fetch -q --force --no-tags "$REMOTE" "+refs/tags/$TAG:refs/tags/$TAG"
old_obj=$(git rev-parse "refs/tags/$TAG")
old=$(git rev-parse "$TAG^{commit}")
base=$(git tag -l --format='%(contents)' "$TAG" | sed -n 's/^main-sha: //p' | head -1)
if [ -n "$base" ] && git merge-base --is-ancestor "$base" "$TO" 2>/dev/null; then
  list=$(git rev-list --first-parent --reverse "$base..$TO")
else
  list=$TO
fi
[ -n "$list" ] || { echo "Nothing new on main since the last retag."; exit 0; }
git config user.name mindfazer
git config user.email tunpao@mail.instinct.com
git checkout -q --detach "$old"
for c in $list; do
  opt=()
  [ "$(git rev-list --no-walk --count --merges "$c")" = 1 ] && opt=(-m 1)
  if ! git cherry-pick -x "${opt[@]}" "$c" >/dev/null 2>&1; then
    if git diff --quiet HEAD && git diff --cached --quiet; then
      git cherry-pick --skip >/dev/null 2>&1 || git cherry-pick --abort 2>/dev/null || true
      echo "Skipped $c: already in $TAG."
      continue
    fi
    git cherry-pick --abort 2>/dev/null || true
    echo "Cherry-pick of $c onto $TAG conflicts. $TAG is unchanged; a human must retag." >&2
    exit 1
  fi
  echo "Picked $c"
done
new=$(git rev-parse HEAD)
if [ "$new" = "$old" ]; then echo "$TAG already has everything."; exit 0; fi
git tag -a -f -m "$TAG" -m "main-sha: $TO" "$TAG" "$new"
git push -q --force-with-lease="refs/tags/$TAG:$old_obj" "$REMOTE" "refs/tags/$TAG"
got=$(git ls-remote "$REMOTE" "refs/tags/$TAG^{}" | cut -f1)
[ "$got" = "$new" ] || { echo "$TAG did not move to $new, got $got" >&2; exit 1; }
echo "$TAG now points at $new (main $TO)."
