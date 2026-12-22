#!/usr/bin/env bash
# Summarize the workflow runs a push to main triggered, for the tag
# promotion wait in move-tag.yml (#704). Reads the paginated
# actions/runs response on stdin (one JSON object per page) and prints
# "pending failed total missing":
#
#   pending  runs not completed yet
#   failed   completed runs whose conclusion is not success, neutral,
#            or skipped
#   total    push-to-main runs counted
#   missing  expected checks (Chief script tests, Lint, Shell lint) that
#            have not completed successfully yet, so a fast early poll
#            cannot promote before those runs even register
#
# The Move tag run itself and the deploy-worker run are excluded: the
# first is the waiter, and the second waits on a human environment
# approval, so counting it would stall promotion on an unrelated gate.
# Runs from other events or branches are ignored, because check runs for
# a main commit keep appearing from scheduled and dispatched work long
# after the push. Malformed or incomplete data exits nonzero: promotion
# fails closed rather than guessing.
set -u

jq -sr '
  def valid_record:
    (has("id") and has("name") and has("event") and has("head_branch")
      and has("status") and has("conclusion"))
    and (.id | type == "number" and . > 0 and floor == .)
    and (.name | type == "string")
    and (.event | type == "string")
    and (.head_branch | type == "string")
    and (.status | type == "string")
    and ((.conclusion | type == "string") or .conclusion == null);
  if length == 0 or any(.[]; type != "object"
      or (.total_count | type != "number")
      or (.workflow_runs | type != "array")) then
    error("invalid workflow-run listing")
  else
    (.[0].total_count) as $count
    | [.[] | .workflow_runs[]] as $rows
    | if any(.[]; .total_count != $count) or ($rows | length) != $count then
        error("incomplete workflow-run listing")
      elif any($rows[]; type != "object" or (valid_record | not)) then
        error("invalid workflow-run record")
      elif ([$rows[].id] | unique | length) != $count then
        error("duplicate workflow-run records")
      else
        [$rows[]
          | select(.event == "push" and .head_branch == "main")
          | select(.name != "Move tag" and .name != "deploy-worker")] as $runs
        | (["Chief script tests", "Lint", "Shell lint"]
            | map(. as $name
                | select(any($runs[];
                    .name == $name and .status == "completed"
                    and .conclusion == "success") | not))
            | length) as $missing
        | [
            ([$runs[] | select(.status != "completed")] | length),
            ([$runs[]
              | select(.status == "completed"
                  and .conclusion != "success"
                  and .conclusion != "neutral"
                  and .conclusion != "skipped")] | length),
            ($runs | length),
            $missing
          ]
        | map(tostring) | join(" ")
      end
  end
'
