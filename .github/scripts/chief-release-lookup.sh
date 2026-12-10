#!/usr/bin/env bash
# Helpers for the release reusable (#376). No network in either mode, so the
# whole thing is testable:
#
#   chief-release-lookup.sh --check-tag TAG
#       Exit 0 when TAG is a semver release tag (v1.2.3), else exit 1 with a
#       clear message on stderr.
#
#   chief-release-lookup.sh --pick-run SHA
#       Read `gh run list --json databaseId,headSha` output on stdin and print
#       the databaseId of the first run whose headSha is exactly SHA (the list
#       comes newest first). Prints nothing when no run matches: a tag can
#       point at a commit whose only runs are older or failed.
set -u

mode="${1:-}"
case "$mode" in
  --check-tag)
    tag="${2:-}"
    if printf '%s' "$tag" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+$'; then
      exit 0
    fi
    echo "tag '$tag' is not a semver release tag (want v1.2.3 shape); refusing to release" >&2
    exit 1
    ;;
  --pick-run)
    sha="${2:-}"
    if [ -z "$sha" ]; then
      echo "usage: chief-release-lookup.sh --pick-run SHA" >&2
      exit 2
    fi
    jq -r --arg sha "$sha" '[.[] | select(.headSha == $sha)] | .[0].databaseId // empty'
    ;;
  *)
    echo "usage: chief-release-lookup.sh --check-tag TAG | --pick-run SHA" >&2
    exit 2
    ;;
esac
