#!/usr/bin/env bash
# Select only issues eligible for the same trust check as new-issue triage.
set -euo pipefail
trusted=${TRUSTED_ACTORS:-'[]'}
jq -sr --argjson trusted "$trusted" '
  def eligible:
    .author_association as $association | .user.login as $login |
    .state == "open" and (has("pull_request") | not) and
    ($login != null and $login != "admiral-worlock[bot]") and
    ((["OWNER", "MEMBER", "COLLABORATOR"] | index($association)) != null or
      ($trusted | index($login)) != null) and
    ((.title | endswith("Factory Digest")) | not) and
    (([.labels[].name] | any(. == "digest" or . == "needs-human")) | not) and
    (.assignees | length == 0);
  if ($trusted | type) != "array" then error("trusted actor list must be an array") else . end |
  flatten | map(select(eligible)) | sort_by(.created_at) | .[0:10][] | .number
'
