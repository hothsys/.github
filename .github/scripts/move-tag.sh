#!/usr/bin/env bash
# Moves an existing tag to a commit on main, never backward.
# Usage: move-tag.sh TAG SHA   (env: REMOTE=origin)
set -euo pipefail
TAG=$1
SHA=$2
REMOTE=${REMOTE:-origin}
git fetch -q --no-tags "$REMOTE" refs/heads/main
main_sha=$(git rev-parse FETCH_HEAD)
if ! git merge-base --is-ancestor "$SHA" "$main_sha"; then
  echo 'Refusing promotion: target is not on main.' >&2
  exit 1
fi
current=$(git ls-remote --refs "$REMOTE" "refs/tags/$TAG" | awk 'END{print $1}')
if [ -z "$current" ]; then
  echo "tag $TAG does not exist yet, refusing to create it" >&2
  exit 1
fi
if [ "$current" = "$SHA" ]; then
  echo "Tag $TAG already points at $SHA, nothing to do."
  exit 0
fi
git fetch -q --no-tags "$REMOTE" "refs/tags/$TAG:refs/tags/$TAG" --force
if git merge-base --is-ancestor "$SHA" "$TAG^{commit}"; then
  echo "Tag $TAG is already ahead of $SHA, not moving it backward."
  exit 0
fi
git tag -f "$TAG" "$SHA"
git push --force-with-lease="refs/tags/$TAG:$current" "$REMOTE" "refs/tags/$TAG"
moved=$(git ls-remote "$REMOTE" "refs/tags/$TAG" | cut -f1)
if [ "$moved" != "$SHA" ]; then
  echo "tag $TAG did not move to $SHA, got $moved" >&2
  exit 1
fi
echo "Tag $TAG now points at $SHA."
