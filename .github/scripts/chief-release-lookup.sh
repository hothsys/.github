#!/usr/bin/env bash
# Helpers for the release reusable (#376). No network in these modes, so the
# whole thing is testable:
#
#   chief-release-lookup.sh --check-tag TAG
#       Exit 0 when TAG is a semver release tag (v1.2.3), else exit 1 with a
#       clear message on stderr.
#
#   chief-release-lookup.sh --check-on-main SHA
#       Read the compare response for main...SHA on stdin. Exit 0 only when
#       SHA is identical to or behind main and is the merge base, which is
#       exactly the tagged commit being part of main. Anything else, or
#       malformed data, exits nonzero so the release stops.
#
#   chief-release-lookup.sh --pick-run SHA
#       Read `gh run list --json databaseId,headSha,event,headBranch` output
#       on stdin and print the databaseId of the first push-to-main run
#       whose headSha is exactly SHA (the list comes newest first). Pull
#       request runs never count, and neither do tag pushes or other
#       branch pushes for the same commit: only the reviewed main build
#       supplies the published artifact. Prints nothing when no main push
#       run matches.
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
  --check-on-main)
    sha="${2:-}"
    if [ -z "$sha" ]; then
      echo "usage: chief-release-lookup.sh --check-on-main SHA" >&2
      exit 2
    fi
    jq -sr --arg sha "$sha" '
      if length != 1 or (.[0] | type != "object")
          or (.[0].status | type != "string")
          or (.[0].merge_base_commit | type != "object")
          or (.[0].merge_base_commit.sha | type != "string") then
        error("invalid main comparison")
      elif (.[0].status == "identical" or .[0].status == "behind")
          and .[0].merge_base_commit.sha == $sha then
        empty
      elif .[0].status == "ahead" or .[0].status == "diverged"
          or .[0].status == "identical" or .[0].status == "behind" then
        error("tagged commit is not on main; refusing to release")
      else error("invalid main comparison") end
    '
    ;;
  --pick-run)
    sha="${2:-}"
    if [ -z "$sha" ]; then
      echo "usage: chief-release-lookup.sh --pick-run SHA" >&2
      exit 2
    fi
    jq -sr --arg sha "$sha" '
      if length != 1 or (.[0] | type != "array") then error("invalid build-run listing")
      elif any(.[0][]; type != "object" or (.headSha | type != "string")
          or (.event | type != "string")
          or (.headBranch | type != "string")) then
        error("invalid build-run record")
      else
        [.[0][] | select(.headSha == $sha and .event == "push" and .headBranch == "main")]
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
    echo "usage: chief-release-lookup.sh --check-tag TAG | --check-on-main SHA | --pick-run SHA | --pick-artifact NAME" >&2
    exit 2
    ;;
esac
