#!/usr/bin/env bash
# Runs retag-v2.sh against a local bare remote with merge commits on main.
set -u
SCRIPT=$(cd "$(dirname "$0")/.." && pwd)/.github/scripts/retag-v2.sh
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
git init -q --bare -b main "$D/remote.git"
git clone -q "$D/remote.git" "$D/w" 2>/dev/null; cd "$D/w"
git checkout -q -b main 2>/dev/null
echo a > a; echo b > b; git add .; git commit -qm init
git tag -a -m v2 v2; git push -q origin main v2
merge() { # name file content
  git checkout -q -b "$1"; echo "$3" > "$2"; git add "$2"; git commit -qm "change $1"
  git checkout -q main; git merge -q --no-ff -m "Merge pull request $1" "$1"
}
run() { rm -rf "$D/r"; git clone -q "$D/remote.git" "$D/r"; (cd "$D/r" && git fetch -q origin main && env -u GIT_COMMITTER_NAME -u GIT_COMMITTER_EMAIL -u GIT_AUTHOR_NAME -u GIT_AUTHOR_EMAIL bash "$SCRIPT" "$1" >"$D/out" 2>&1); }
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }
peel() { git -C "$D/remote.git" rev-parse "v2^{commit}"; }
files() { git -C "$D/remote.git" ls-tree -r --name-only "v2^{commit}" | tr '\n' ' '; }

merge p1 a one; merge p2 c two; git push -q origin main
run "$(git rev-parse main)"; check "no marker: only the given merge is picked" "$(files)" "a b c "
merge p3 d three; git push -q origin main
run "$(git rev-parse main)"
check "next merge is picked" "$(files)" "a b c d "
check "v2 is an annotated tag" "$(git -C "$D/remote.git" cat-file -t v2)" tag
check "tag message records main sha" "$(git -C "$D/remote.git" tag -l --format='%(contents)' v2 | grep -c "^main-sha: $(git rev-parse main)$")" 1
check "tagger is mindfazer" "$(git -C "$D/remote.git" for-each-ref --format='%(taggername)' refs/tags/v2)" mindfazer
before=$(peel)
run "$(git rev-parse main)"; check "rerun on the same sha is a no-op" "$(peel)" "$before"
merge p4 e four; merge p5 f five; git push -q origin main
run "$(git rev-parse main)"; check "a missed run is caught up in order" "$(files)" "a b c d e f "
check "v2 never equals main" "$([ "$(peel)" != "$(git rev-parse main)" ] && echo yes)" yes
merge p6 a clash; git push -q origin main
git clone -q "$D/remote.git" "$D/c"
(cd "$D/c" && git checkout -q --detach "$(git rev-parse "v2^{commit}" 2>/dev/null || git ls-remote origin 'refs/tags/v2^{}' | cut -f1)" 2>/dev/null; git fetch -q origin tag v2 2>/dev/null; git checkout -q --detach v2 && echo other > a && git commit -qam "v2 side" && git tag -a -f -m v2 -m "main-sha: $(git -C "$D/w" rev-parse HEAD~1)" v2 && git push -q -f origin v2)
before=$(peel)
run "$(git rev-parse main)"; rc=$?
check "conflict exits non-zero" "$([ $rc -ne 0 ] && echo yes)" yes
check "conflict leaves v2 untouched" "$(peel)" "$before"
exit $fail
