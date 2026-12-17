#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
wf=.github/workflows/reusable-chief-digest.yml
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
sed -n '/# find-labeled-digest:begin/,/# find-labeled-digest:end/p' "$wf" | sed 's/^          //' > "$d/find.sh"
cat > "$d/gh" <<'MOCK'
#!/usr/bin/env bash
case "$1 $2" in
  'api repos/hothsys/.github/issues?state=all&per_page=100')
    if [[ "$SCENARIO" == list-failure ]]; then exit 1; fi
    if [[ "$SCENARIO" == existing || -f "$CREATED" ]]; then
      printf '42\t%s Factory Digest\ttrue\n' "$(TZ=America/New_York date +%F)"
    elif [[ "$SCENARIO" == unlabeled ]]; then
      printf '42\t%s Factory Digest\tfalse\n' "$(TZ=America/New_York date +%F)"
    fi ;;
  'issue create')
    printf '%s\n' "$*" >> "$ATTEMPTS"
    [[ " $* " == *' --label digest '* ]] || exit 2
    [[ "$SCENARIO" == create-ok ]] || exit 1
    touch "$CREATED"
    echo 'https://github.com/hothsys/.github/issues/42' ;;
  *) exit 3 ;;
esac
MOCK
chmod +x "$d/gh"
export PATH="$d:$PATH" GITHUB_ENV="$d/env" BOSS_LOGIN=fixture CREATED="$d/created" ATTEMPTS="$d/attempts"
check() {
  local scenario=$1 expected_status=$2 expected_attempts=$3 status=0
  : > "$GITHUB_ENV"; : > "$ATTEMPTS"; rm -f "$CREATED"
  SCENARIO="$scenario" bash "$d/find.sh" > "$d/log" 2>&1 || status=$?
  [[ "$status" == "$expected_status" && $(wc -l < "$ATTEMPTS") == "$expected_attempts" ]] || { cat "$d/log" "$ATTEMPTS"; return 1; }
  if [[ "$expected_status" == 0 ]]; then
    grep -qx 'DIGEST_ISSUE_NUMBER=42' "$GITHUB_ENV"
  else
    [[ ! -s "$GITHUB_ENV" ]]
  fi
}
check existing 0 0
check create-ok 0 1
check create-failed 1 1
check unlabeled 1 0
check list-failure 1 0
for n in reusable-chief-triage reusable-chief-respond chief-digest-guard; do
  grep -q "contains(github.event.issue.labels.\*.name, 'digest')" ".github/workflows/$n.yml"
done
if grep -R -nE 'ends[wW]ith.*Factory Digest' .github/scripts .github/workflows; then exit 1; fi
echo 'Label-only Digest fixtures passed.'
