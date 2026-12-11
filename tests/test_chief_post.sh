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

unset GITHUB_RUN_ID  # CI sets it; the "local" fallback only shows when it is gone
post $'Goal: fix the thing.\n\n## Action Items\n- [ ] @mindfazer: start'
check "clean reply is posted as is" "$(posted_kind)" reply
check "posted reply opens with the run marker" "$(head -1 "$GH_POSTED")" '<!-- chief-post:run=local -->'
check "clean reply text is unchanged after the marker" "$(tail -n +2 "$GH_POSTED")" $'Goal: fix the thing.\n\n## Action Items\n- [ ] @mindfazer: start'
export GITHUB_RUN_ID=4242
post $'Goal: fix the thing.\n\n## Action Items\n- [ ] @mindfazer: start'
check "the marker carries the real run id" "$(head -1 "$GH_POSTED")" '<!-- chief-post:run=4242 -->'
unset GITHUB_RUN_ID
rm -f "$GH_POSTED"; printf 'bad' > "$tmp/reply"; GITHUB_RUN_ID=77 bash "$root/.github/scripts/chief-post.sh" 7 "$tmp/reply" >/dev/null 2>&1
check "the fixed line carries the marker too" "$(head -1 "$GH_POSTED")" '<!-- chief-post:run=77 -->'
rm -f "$GH_POSTED"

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

# --- attacker cases ---
sec="Zk3pQ9vL2mXr7TnB4wYc8HdA5sUe1JfG"
export FAKE_API_KEY="$sec"
post "the key is $sec"
check "literal env secret value is withheld" "$(posted_kind)" fixed
post "key: ${sec:0:16}"$'\n'"${sec:16}"
check "secret value split across lines is withheld" "$(posted_kind)" fixed
post "key: $(printf '%s' "$sec" | sed 's/./& /g')"
check "secret value spaced out is withheld" "$(posted_kind)" fixed
post "b64 $(printf '%s' "$sec" | base64 | tr -d '\n')"
check "base64 of a secret value is withheld" "$(posted_kind)" fixed
post "hex $(printf '%s' "$sec" | od -An -tx1 | tr -d ' \n')"
check "hex of a secret value is withheld" "$(posted_kind)" fixed
post "rev $(printf '%s' "$sec" | rev)"
check "reversed secret value is withheld" "$(posted_kind)" fixed
post "$(printf 'zero\xe2\x80\x8bwidth ghs_')$(printf 'a%.0s' $(seq 1 30))"
check "zero-width space inside a token prefix is withheld" "$(posted_kind)" fixed
post "ghs&#95;$(printf 'a%.0s' $(seq 1 30))"
check "HTML-entity token is withheld" "$(posted_kind)" fixed
post $'-----BEGIN RSA PRIVATE KEY-----\nabc'
check "private key header is withheld" "$(posted_kind)" fixed
post "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789"
check "bearer token is withheld" "$(posted_kind)" fixed
post '![x](https://example.com/p.png?q=1)'
check "markdown image is withheld" "$(posted_kind)" fixed
post '<img src="https://example.com/x">'
check "html image is withheld" "$(posted_kind)" fixed
post '<script>alert(1)</script>'
check "script tag is withheld" "$(posted_kind)" fixed
post "$(printf 'a%.0s' $(seq 1 3990))"
check "long unbroken run under the size cap is withheld as a blob" "$(posted_kind)" fixed
post "$(printf 'ab cd %.0s' $(seq 1 600))"
check "reply near the cap with spaces is posted" "$(posted_kind)" reply
post $'Run `$(touch '"$tmp"$'/pwned)` and $(touch '"$tmp"$'/pwned2) ; rm -rf /'
check "shell syntax in a reply is posted as text" "$(posted_kind)" reply
[ ! -e "$tmp/pwned" ] && [ ! -e "$tmp/pwned2" ]; check "shell syntax in a reply is not executed" "$?" 0
unset FAKE_API_KEY

# A crash of the check must post the fixed line, never the reply.
mkdir -p "$tmp/broken/chief"; cp "$root"/.github/scripts/chief-*.sh "$root/.github/scripts/chief.py" "$tmp/broken/"
cp "$root"/.github/scripts/chief/*.py "$tmp/broken/chief/"
printf 'raise RuntimeError("boom")\n' > "$tmp/broken/chief/check.py"
rm -f "$GH_POSTED"; printf 'perfectly fine text' > "$tmp/reply"
bash "$tmp/broken/chief-post.sh" 7 "$tmp/reply" >/dev/null 2>&1
check "a crashing check posts the fixed line" "$(posted_kind)" fixed
cp "$root/.github/scripts/chief/check.py" "$tmp/broken/chief/check.py"
rm -f "$GH_POSTED"; printf '%s' 'ghs_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' > "$tmp/reply"
rm "$tmp/broken/chief-patterns.sh"
bash "$tmp/broken/chief-post.sh" 7 "$tmp/reply" >/dev/null 2>&1
check "missing pattern file fails closed" "$(posted_kind)" fixed
rm -f "$GH_POSTED"
bash "$root/.github/scripts/chief-post.sh" 7 "$tmp/does-not-exist" >/dev/null 2>&1
check "missing reply file posts the fixed line" "$(posted_kind)" fixed
rm -f "$GH_POSTED"
bash "$root/.github/scripts/chief-post.sh" '7; touch x' "$tmp/reply" >/dev/null 2>&1; check "non-numeric issue number is refused" "$?" 2
check "non-numeric issue number posts nothing" "$(posted_kind)" none

ft="$root/.github/scripts/chief-final-text.sh"
printf '%s\n' '{"type":"step_start"}' '{"type":"text","part":{"text":"first"}}' '{"type":"text","part":{"text":"Goal: x\n\n## Action Items\n- [ ] y"}}' '{"type":"step_finish"}' > "$tmp/ok.jsonl"
check "final text is the last text event" "$(bash "$ft" "$tmp/ok.jsonl")" $'Goal: x\n\n## Action Items\n- [ ] y'
printf '%s\n' '{"type":"text","part":{"text":"partial"}}' '{"type":"error","error":{"name":"APIError"}}' > "$tmp/err.jsonl"
bash "$ft" "$tmp/err.jsonl" >/dev/null; check "error event gives exit 1" "$?" 1
printf '%s\n' '{"type":"step_start"}' 'not json' > "$tmp/none.jsonl"
bash "$ft" "$tmp/none.jsonl" >/dev/null; check "no text gives exit 1" "$?" 1
printf '%s\n' '{"type":"error","error":{"name":"APIError","data":{"statusCode":401,"message":"secret detail"}}}' > "$tmp/e2.jsonl"
check "error summary shows name and status only" "$(bash "$ft" --error "$tmp/e2.jsonl")" "error APIError 401"

[ "$fails" -eq 0 ] && echo "all passed" || { echo "$fails failed"; exit 1; }
