#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
wf=.github/workflows/reusable-chief-digest.yml
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
sed -n '/# digest-activity:begin/,/# digest-activity:end/p' "$wf" | sed -n '/        run: |/,$p' | sed '1d; /# digest-activity:end/d; s/^          //' > "$d/activity.sh"
cat > "$d/gh" <<'MOCK'
#!/usr/bin/env bash
if [[ "$2" != *'/issues?'* ]]; then printf '%s\n' "$VISIBILITY"; exit; fi
if [[ "${MODE:-}" == failed ]]; then printf '0\n'; exit 1; fi
if [[ "${MODE:-}" == filter ]]; then jq -er "$5" <<< "$COUNTS"; exit $?; fi
printf '%s' "$COUNTS"
MOCK
chmod +x "$d/gh"
export PATH="$d:$PATH" GITHUB_REPOSITORY=hothsys/test GITHUB_OUTPUT="$d/output"
check() {
  local want_status=$1 want=$2 visibility=$3 counts=$4 mode=${5:-ok} status=0
  : > "$GITHUB_OUTPUT"
  VISIBILITY="$visibility" COUNTS="$counts" MODE="$mode" bash "$d/activity.sh" > "$d/log" 2>&1 || status=$?
  [[ "$status" == "$want_status" && $(cat "$GITHUB_OUTPUT") == "$want" ]] || { cat "$d/log" "$GITHUB_OUTPUT"; return 1; }
}
check 0 $'publish=true\nactive=false' public $'0\n0\n'
check 0 $'publish=true\nactive=true' public $'0\n2\n'
check 0 '' private '' failed
check 0 '' internal '' failed
check 1 '' unknown ''
check 1 '' public ''
check 1 '' public $'0\ninvalid\n'
check 1 '' public $'0\n' failed
check 0 $'publish=true\nactive=false' public '[{"title":"Arbitrary labeled title","labels":[{"name":"digest"}]}]' filter
check 0 $'publish=true\nactive=true' public '[{"title":"Fix Factory Digest","labels":[]}]' filter
check 5 '' public '[{"title":"Incomplete record"}]' filter
grep -A3 'name: Pick the model list' "$wf" | grep -q "outputs.active == 'true'"
grep -q "vars.FACTORY_PAUSED != 'true'" "$wf"
echo 'Digest activity fixtures passed.'
