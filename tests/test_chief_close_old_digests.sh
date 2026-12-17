#!/usr/bin/env bash
# Runs the close-old-digests block of reusable-chief-digest.yml against a fake gh.
set -u
cd "$(dirname "$0")/.."
WF=.github/workflows/reusable-chief-digest.yml
D=$(mktemp -d); trap 'rm -rf "$D"' EXIT
sed -n '/close-old-digests:begin/,/close-old-digests:end/p' "$WF" | sed 's/^ *//' > "$D/block.sh"
cat > "$D/gh" <<'EOF'
#!/usr/bin/env bash
if [ "$1" = api ]; then
  # Apply the actual workflow query, so a changed TSV shape reaches the parser.
  [[ "$2" == *'labels=digest'* && "$4" == --jq ]] || exit 2
  jq -r "$5" <<'JSON'
[
  {"number":353,"title":"2026-12-06 Factory Digest","labels":[{"name":"digest"}]},
  {"number":340,"title":"2026-12-05 Factory Digest","labels":[{"name":"digest"}]},
  {"number":339,"title":"Factory Digest","labels":[{"name":"digest"}]},
  {"number":338,"title":"2026-12-04 Factory Digest extra","labels":[{"name":"digest"}]},
  {"number":337,"title":"2026-12-03 Factory Digest","labels":[{"name":"digest"}]},
  {"number":336,"title":"2026-12-02 Factory Digest","labels":[]}
]
JSON
elif [ "$1" = issue ] && [ "$2" = close ]; then
  echo "$3" >> "$GH_LOG"
  [ "$3" = 337 ] && exit 1
fi
exit 0
EOF
chmod +x "$D/gh"
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }
export GH_LOG="$D/log" PATH="$D:$PATH"
: > "$GH_LOG"; num=353 bash -e -o pipefail "$D/block.sh" > "$D/out" 2>&1; rc=$?
check "exit code 0 even when one close fails" "$rc" 0
check "closes older labeled dated digests; ignores today, odd titles, and unlabeled rows" "$(tr '\n' ' ' < "$GH_LOG")" "340 337 "
check "reports the failed close" "$(grep -c 'could not close #337' "$D/out")" 1
exit $fail
