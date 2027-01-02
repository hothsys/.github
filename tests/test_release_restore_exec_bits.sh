#!/usr/bin/env bash
# Tests release-restore-exec-bits.sh (#820): a tracked executable that
# lost its bit in the downloaded build artifact must come out of the
# release ZIP executable. No network: a fixture repo stands in for the
# tagged commit and a plain folder for the downloaded artifact.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SCRIPT="$ROOT/.github/scripts/release-restore-exec-bits.sh"
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }
executable() { if [ -x "$1" ]; then echo yes; else echo no; fi; }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# The tagged commit: launchers tracked executable, including one with a
# space in its name and one inside an .app bundle, plus a plain file
# and an executable that never ships in the artifact.
repo="$WORK/repo"
mkdir -p "$repo/Frayme.app/Contents/MacOS" "$repo/sub"
printf '#!/bin/sh\n' > "$repo/server.sh"
printf '#!/bin/sh\n' > "$repo/my launcher.sh"
printf 'binary\n' > "$repo/Frayme.app/Contents/MacOS/Frayme"
printf '#!/bin/sh\n' > "$repo/sub/tool.sh"
printf 'plain\n' > "$repo/app.py"
printf '#!/bin/sh\n' > "$repo/not-shipped.sh"
chmod +x "$repo/server.sh" "$repo/my launcher.sh" \
  "$repo/Frayme.app/Contents/MacOS/Frayme" "$repo/sub/tool.sh" \
  "$repo/not-shipped.sh"
git -C "$repo" init -q
git -C "$repo" config user.name Fixture
git -C "$repo" config user.email fixture@example.invalid
git -C "$repo" add -A
git -C "$repo" commit -qm fixture
git -C "$repo" tag v1.2.3

# The downloaded artifact: same relative paths, every bit dropped, the
# unshipped executable absent, and a generated file the commit does not
# track at all.
asset="$WORK/release-asset"
mkdir -p "$asset/Frayme.app/Contents/MacOS" "$asset/sub"
for f in server.sh "my launcher.sh" Frayme.app/Contents/MacOS/Frayme sub/tool.sh app.py; do
  cp "$repo/$f" "$asset/$f"
  chmod 644 "$asset/$f"
done
printf 'generated\n' > "$asset/generated.sh"
chmod 644 "$asset/generated.sh"
check "fixture artifact starts without executable bits" "$(executable "$asset/server.sh")" no

out=$(cd "$repo" && bash "$SCRIPT" "$asset" v1.2.3)
status=$?
check "restore succeeds with a shipped subset present" "$status" 0
check "tracked launcher is executable again" "$(executable "$asset/server.sh")" yes
check "tracked path with spaces is executable again" "$(executable "$asset/my launcher.sh")" yes
check "tracked .app bundle binary is executable again" \
  "$(executable "$asset/Frayme.app/Contents/MacOS/Frayme")" yes
check "tracked nested script is executable again" "$(executable "$asset/sub/tool.sh")" yes
check "plain tracked file stays non-executable" "$(executable "$asset/app.py")" no
check "untracked generated file stays non-executable" "$(executable "$asset/generated.sh")" no
case "$out" in
  *"restored executable bits on 4 file(s)"*) check "only shipped executables counted" yes yes ;;
  *) check "only shipped executables counted" "$out" "restored executable bits on 4 file(s)" ;;
esac

# The packed ZIP itself must carry the bit, which is the user-visible
# failure in #820: check the stored Unix mode of each entry.
(cd "$asset" && zip -q -r "$WORK/packed.zip" server.sh "my launcher.sh" \
  Frayme.app sub app.py generated.sh)
zip_modes=$(python3 - "$WORK/packed.zip" <<'PYEOF'
import stat
import sys
import zipfile

with zipfile.ZipFile(sys.argv[1]) as archive:
    for info in archive.infolist():
        if info.is_dir():
            continue
        mode = info.external_attr >> 16
        print(f"{info.filename} {'x' if mode & stat.S_IXUSR else '-'}")
PYEOF
)
for entry in "server.sh x" "my launcher.sh x" \
  "Frayme.app/Contents/MacOS/Frayme x" "sub/tool.sh x" \
  "app.py -" "generated.sh -"; do
  case "$zip_modes" in
    *"$entry"*) check "zip entry mode: $entry" yes yes ;;
    *) check "zip entry mode: $entry" "$zip_modes" "$entry" ;;
  esac
done

# A commit that cannot be listed stops the pack instead of shipping an
# unchecked ZIP, and so does a missing asset folder.
(cd "$repo" && bash "$SCRIPT" "$asset" no-such-ref >/dev/null 2>&1)
check "unreadable commit is refused" "$([ "$?" -ne 0 ] && echo refused)" refused
(cd "$repo" && bash "$SCRIPT" "$WORK/missing" v1.2.3 >/dev/null 2>&1)
check "missing asset folder is refused" "$([ "$?" -ne 0 ] && echo refused)" refused

# The workflow must run the restore in the ZIP branch before zipping,
# or the helper never protects a real release.
pack=$(sed -n '/- name: Pack the assets/,/- name: Create or update the release/p' \
  "$ROOT/.github/workflows/reusable-release.yml")
restore_line=$(printf '%s\n' "$pack" | grep -n 'release-restore-exec-bits.sh' | head -1 | cut -d: -f1)
zip_line=$(printf '%s\n' "$pack" | grep -n 'zip -q -r' | head -1 | cut -d: -f1)
if [ -n "$restore_line" ] && [ -n "$zip_line" ] && [ "$restore_line" -lt "$zip_line" ]; then
  check "pack step restores bits before zipping" yes yes
else
  check "pack step restores bits before zipping" "restore=$restore_line zip=$zip_line" "restore before zip"
fi

exit $fail
