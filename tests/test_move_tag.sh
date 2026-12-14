#!/usr/bin/env bash
# Runs move-tag.sh against a local bare remote.
set -u
SCRIPT=$(cd "$(dirname "$0")/.." && pwd)/.github/scripts/move-tag.sh
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
git init -q --bare -b main "$D/remote.git"
git clone -q "$D/remote.git" "$D/w" 2>/dev/null; cd "$D/w"; git checkout -q -b main 2>/dev/null
c() { echo "$1" > "$1"; git add "$1"; git commit -qm "$1"; git rev-parse HEAD; }
c1=$(c a); git tag v2; git push -q origin main v2
c2=$(c b); c3=$(c c); git push -q origin main
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }
tagat() { git -C "$D/remote.git" rev-parse "v2^{commit}"; }
run() { rm -rf "$D/r"; git clone -q "$D/remote.git" "$D/r" 2>/dev/null; (cd "$D/r" && bash "$SCRIPT" "$@" >"$D/out" 2>&1); }
run v2 "$c2"; check "moves forward" "$(tagat)" "$c2"
run v2 "$c3"; check "moves forward again" "$(tagat)" "$c3"
run v2 "$c3"; rc=$?; check "same sha is a no-op" "$rc$(tagat)" "0$c3"
run v2 "$c2"; rc=$?; check "older sha never moves it backward" "$rc$(tagat)" "0$c3"
run v9 "$c3"; rc=$?; check "missing tag is refused, not created" "$([ $rc -ne 0 ] && echo refused)$(git -C "$D/remote.git" tag -l v9)" refused
# A divergent tag must stay pinned even as new commits land on main.
git checkout -q -b side "$c1"; s=$(c side); git push -q origin side
run v2 "$s"; rc=$?; check "non-main target refused" "$([ "$rc" -ne 0 ] && echo refused)$(tagat)" "refused$c3"
git push -q -f origin "$s:refs/tags/v2"
run v2 "$c3"; rc=$?; check "divergent tag stays pinned" "$rc$(tagat)" "1$s"
git checkout -q main
c4=$(c d); git push -q origin main
run v2 "$c4"; rc=$?; check "next main push still leaves divergent tag pinned" "$rc$(tagat)" "1$s"
# An annotated tag is compared by the commit it points to, not its tag object.
git tag -a -f v2 "$c3" -m "annotated v2" > /dev/null
git push -q -f origin v2
run v2 "$c4"; rc=$?; check "annotated tag moves along verified ancestry" "$rc$(tagat)" "0$c4"
# A tag pointing at a non-commit object has no usable ancestry.
blob=$(git rev-parse "$c4:d")
git push -q -f origin "$blob:refs/tags/v2"
run v2 "$c4"; rc=$?; check "non-commit tag is refused" "$(test "$rc" -ne 0 && echo refused)$(git -C "$D/remote.git" rev-parse refs/tags/v2)" "refused$blob"
exit $fail
