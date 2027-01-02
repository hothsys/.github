#!/usr/bin/env bash
# Restore executable bits the build artifact lost (#820).
#
#   release-restore-exec-bits.sh ASSET_ROOT [COMMIT]
#
# Run from the tagged commit's checkout. Downloading a build artifact
# drops file permissions, so a launcher the tagged commit tracks as
# executable (mode 100755) arrives in ASSET_ROOT as a plain file and
# would ship in the release ZIP without its executable bit. For every
# 100755 path in COMMIT (default HEAD, the tagged checkout) that exists
# as a regular file at the same relative path under ASSET_ROOT, set the
# executable bit again before packing. Tracked executables that are not
# shipped in the artifact are skipped, as are symlinks (chmod would
# follow them out of the asset folder). Files the commit does not track
# as executable are left alone, so a generated file never gains a bit
# here. Exits nonzero when ASSET_ROOT or COMMIT cannot be read, so the
# pack step stops instead of shipping a ZIP it could not check.
set -u

root="${1:-}"
commit="${2:-HEAD}"
if [ -z "$root" ]; then
  echo "usage: release-restore-exec-bits.sh ASSET_ROOT [COMMIT]" >&2
  exit 2
fi
if [ ! -d "$root" ]; then
  echo "asset root '$root' is not a directory; refusing to pack unchecked" >&2
  exit 1
fi

listing="$(mktemp)"
trap 'rm -f "$listing"' EXIT
# -z keeps paths with spaces or newlines intact; each record is
# "mode type oid<TAB>path" terminated by NUL.
if ! git ls-tree -r -z "$commit" > "$listing"; then
  echo "could not list tracked files at '$commit'; refusing to pack unchecked" >&2
  exit 1
fi

restored=0
while IFS= read -r -d '' entry; do
  mode="${entry%% *}"
  [ "$mode" = 100755 ] || continue
  path="${entry#*$'\t'}"
  target="$root/$path"
  if [ -L "$target" ]; then
    echo "skipping symlink at tracked executable path: $path"
    continue
  fi
  # Not every tracked executable ships; only restore what is present.
  [ -f "$target" ] || continue
  chmod a+x "$target"
  echo "restored executable bit: $path"
  restored=$((restored + 1))
done < "$listing"

echo "restored executable bits on $restored file(s) under $root"
