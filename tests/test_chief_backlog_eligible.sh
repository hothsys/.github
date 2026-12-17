#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
select_issues() { bash "$root/.github/scripts/chief-backlog-eligible.sh"; }
export TRUSTED_ACTORS='["invited-fixture"]'
fixtures='[
  {"number":1,"title":"Report","author_association":"NONE","user":{"login":"public-fixture"}},
  {"number":2,"title":"Report","author_association":"MEMBER","user":{"login":"member-fixture"}},
  {"number":3,"title":"Report","author_association":"NONE","user":{"login":"invited-fixture"}},
  {"number":4,"title":"Report","author_association":"OWNER","user":{"login":"owner-fixture"},"assignees":[{}]},
  {"number":5,"title":"Report","author_association":"OWNER","user":{"login":"owner-fixture"},"state":"closed"},
  {"number":6,"title":"Report","author_association":"COLLABORATOR","user":{"login":"collaborator-fixture"}},
  {"number":7,"title":"Report","author_association":"MEMBER","user":{"login":"admiral-worlock[bot]"}},
  {"number":8,"title":"Fix Factory Digest","author_association":"MEMBER","user":{"login":"member-fixture"}},
  {"number":9,"title":"Label controls this","author_association":"MEMBER","user":{"login":"member-fixture"},"labels":[{"name":"digest"}]}
]'
page=$(jq 'map({state:"open", labels:[], assignees:[], created_at:"2026-01-01"} + .)' <<< "$fixtures")
[[ $(select_issues <<< "$page") == $'2\n3\n6\n8' ]]
[[ -z $(jq '.[0]' <<< "$page" | select_issues) ]]
[[ $(jq '.[1]' <<< "$page" | select_issues) == 2 ]]
echo 'Backlog trust and write recheck fixtures passed.'
