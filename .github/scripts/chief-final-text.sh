#!/usr/bin/env bash
# Print the model's final reply from an `opencode run --format json` log.
# The reply is the text of the last "text" event. Exit 1 when the log has an
# error event or no text. Never prints anything else from the log.
# Usage: chief-final-text.sh <log.jsonl>
#        chief-final-text.sh --error <log.jsonl>   prints "error <name> <status>" only
set -uo pipefail
if [ "$1" = "--error" ]; then
  jq -R -r 'fromjson? | select(.type == "error") | "error \(.error.name // "unknown" | tostring | .[0:40]) \(.error.data.statusCode // "-" | tostring | .[0:6])"' "$2" | head -n 1
  exit 0
fi
log="$1"
if jq -R 'fromjson? | select(.type == "error")' "$log" | grep -q .; then exit 1; fi
text="$(jq -R -r 'fromjson? | select(.type == "text") | .part.text // empty | @json' "$log" | tail -n 1)"
[ -n "$text" ] || exit 1
printf '%s' "$text" | jq -r .
