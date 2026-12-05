#!/usr/bin/env bash
# Tests for chief-post.sh and chief-final-text.sh. No network: gh is a stub that
# records the comment body it was asked to post.
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
# gh issue comment N --repo R --body-file F
while [ $# -gt 0 ]; do
  if [ "$1" = "--body-file" ]; then cp "$2" "$GH_POSTED"; fi
  shift
done
STUB
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" GITHUB_REPOSITORY=o/r GH_POSTED="$tmp/posted"
fails=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (got '$2', want '$3')"; fails=$((fails+1)); fi; }

post() { rm -f "$GH_POSTED"; printf '%s' "$1" > "$tmp/reply"; bash "$root/.github/scripts/chief-post.sh" 7 "$tmp/reply" >/dev/null 2>&1; }
posted_kind() { if [ ! -f "$GH_POSTED" ]; then echo none; elif grep -q 'withheld' "$GH_POSTED"; then echo fixed; else echo reply; fi; }

post $'Goal: fix the thing.\n\n## Action Items\n- [ ] @mindfazer: start'
check "clean reply is posted as is" "$(posted_kind)" reply
check "clean reply text is unchanged" "$(cat "$GH_POSTED")" $'Goal: fix the thing.\n\n## Action Items\n- [ ] @mindfazer: start'

post "token is ghs_$(printf 'a%.0s' $(seq 1 30))"
check "app token is withheld" "$(posted_kind)" fixed
post "key sk-or-v1-$(printf 'b%.0s' $(seq 1 20))"
check "openrouter key is withheld" "$(posted_kind)" fixed
post $'declare -x HOME="/home/runner"\ndeclare -x PATH="/usr/bin"'
check "environment dump is withheld" "$(posted_kind)" fixed
post $'ONE=1\nTWO=2\nTHREE=3'
check "three NAME=value lines are withheld" "$(posted_kind)" fixed
post "AI_APICallError: Model not found"
check "model error text is withheld" "$(posted_kind)" fixed
post "$(printf 'A%.0s' $(seq 1 100))"
check "long blob is withheld" "$(posted_kind)" fixed
post "$(printf 'word %.0s' $(seq 1 1000))"
check "over-long reply is withheld" "$(posted_kind)" fixed
post ""
check "empty reply posts the fixed line" "$(posted_kind)" fixed
if grep -q 'ghs_' "$GH_POSTED" 2>/dev/null; then echo "FAIL fixed line leaked the reply"; fails=$((fails+1)); fi

ft="$root/.github/scripts/chief-final-text.sh"
printf '%s\n' '{"type":"step_start"}' '{"type":"text","part":{"text":"first"}}' '{"type":"text","part":{"text":"Goal: x\n\n## Action Items\n- [ ] y"}}' '{"type":"step_finish"}' > "$tmp/ok.jsonl"
check "final text is the last text event" "$(bash "$ft" "$tmp/ok.jsonl")" $'Goal: x\n\n## Action Items\n- [ ] y'
printf '%s\n' '{"type":"text","part":{"text":"partial"}}' '{"type":"error","error":{"name":"APIError"}}' > "$tmp/err.jsonl"
bash "$ft" "$tmp/err.jsonl" >/dev/null; check "error event gives exit 1" "$?" 1
printf '%s\n' '{"type":"step_start"}' 'not json' > "$tmp/none.jsonl"
bash "$ft" "$tmp/none.jsonl" >/dev/null; check "no text gives exit 1" "$?" 1

[ "$fails" -eq 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
