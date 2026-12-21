#!/usr/bin/env bash
# Helpers for the release reusable (#376). No network in these modes, so the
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
#
#   chief-release-lookup.sh --pick-artifact NAME
#       Read the successful run's artifact pages on stdin. Print the exact live
#       artifact ID, print nothing if missing/expired, or fail on incomplete data.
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
    jq -sr --arg sha "$sha" '
      if length != 1 or (.[0] | type != "array") then error("invalid build-run listing")
      elif any(.[0][]; type != "object" or (.headSha | type != "string")) then
        error("invalid build-run record")
      else
        [.[0][] | select(.headSha == $sha)]
        | if length == 0 then empty
          elif (.[0].databaseId | type == "number" and . > 0 and floor == .) then
            .[0].databaseId
          else error("invalid tested build run ID") end
      end
    '
    ;;
  --pick-artifact)
    name="${2:-}"
    if [ -z "$name" ]; then
      echo "usage: chief-release-lookup.sh --pick-artifact NAME" >&2
      exit 2
    fi
    jq -sr --arg name "$name" '
      def valid_record:
        (.id | type == "number" and . > 0 and floor == .)
        and (.name | type == "string") and (.expired | type == "boolean");
      if length == 0 or any(.[]; type != "object"
          or (.total_count | type != "number") or (.artifacts | type != "array")) then
        error("invalid artifact listing")
      else
        (.[0].total_count) as $count
        | [.[] | .artifacts[]] as $rows
        | if any(.[]; .total_count != $count) or ($rows | length) != $count then
            error("incomplete artifact listing")
          elif any($rows[]; type != "object" or (valid_record | not)) then
            error("invalid artifact metadata")
          elif ([$rows[].id] | unique | length) != $count then
            error("duplicate artifact records")
          else
            [$rows[] | select(.name == $name and (.expired | not))]
            | if length > 1 then error("multiple live artifacts match the requested name")
              else .[0].id // empty end
          end
      end
    '
    ;;
  *)
    echo "usage: chief-release-lookup.sh --check-tag TAG | --pick-run SHA | --pick-artifact NAME" >&2
    exit 2
    ;;
esac
