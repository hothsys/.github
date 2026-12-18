#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
wf=.github/workflows/reusable-chief-digest.yml
d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
sed -n '/# find-labeled-digest:begin/,/# find-labeled-digest:end/p' "$wf" | sed 's/^          //' > "$d/find.sh"
cat > "$d/gh" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
day=$(TZ=America/New_York date +%F)
case "$1 $2" in
  'api repos/hothsys/.github/issues?state=all&per_page=100')
    if [[ "$SCENARIO" == list-failure ]]; then exit 1; fi
    if [[ "$SCENARIO" == existing ]]; then
      printf '42\t%s Factory Digest\ttrue\n' "$day"
    elif [[ "$SCENARIO" == unlabeled ]]; then
      printf '42\t%s Factory Digest\tfalse\n' "$day"
    elif [[ -f "$CREATED" ]]; then
      [[ "$SCENARIO" != post-create-list-failure ]] || exit 1
      [[ "$SCENARIO" != scan-lag ]] || exit 0
      if [[ "$SCENARIO" == race-* && ! -f "$SCAN_DELAY" ]]; then
        touch "$SCAN_DELAY"
        exit 0
      fi
      printf '42\t%s Factory Digest\ttrue\n' "$day"
      if [[ "$SCENARIO" == race-* ]]; then
        printf '43\t%s Factory Digest\ttrue\n' "$day"
      fi
    fi ;;
  'api repos/hothsys/.github/issues/42'|'api repos/hothsys/.github/issues/43')
    n=${2##*/}
    echo "$n" >> "$READS"
    [[ "$SCENARIO" != direct-error ]] || exit 4
    title="$day Factory Digest"; label=digest
    [[ "$SCENARIO" != direct-wrong-title ]] || title='Different issue'
    [[ "$SCENARIO" != direct-unlabeled ]] || label=bug
    if [[ "$SCENARIO" == race-winner-mismatch && "$n" == 42 ]]; then label=bug; fi
    jq -nc --argjson n "$n" --arg t "$title" --arg l "$label" '{number:$n,title:$t,labels:[{name:$l}]}' ;;
  'issue create')
    printf '%s\n' "$*" >> "$ATTEMPTS"
    [[ " $* " == *' --label digest '* ]] || exit 2
    [[ "$SCENARIO" != create-failed ]] || exit 1
    touch "$CREATED"
    n=42
    [[ "$SCENARIO" != race-loser && "$SCENARIO" != race-winner-mismatch ]] || n=43
    echo "https://github.com/hothsys/.github/issues/$n" ;;
  'issue close') echo "$3" >> "$CLOSED" ;;
  *) exit 3 ;;
esac
MOCK
chmod +x "$d/gh"
printf '#!/bin/sh\nexit 0\n' > "$d/sleep"; chmod +x "$d/sleep"
export PATH="$d:$PATH" GITHUB_ENV="$d/env" BOSS_LOGIN=fixture CREATED="$d/created" ATTEMPTS="$d/attempts"
export READS="$d/reads" CLOSED="$d/closed" SCAN_DELAY="$d/delayed"
check() {
  local scenario=$1 expected_status=$2 expected_attempts=$3 expected_reads=${4:-} expected_close=${5:-} status=0
  : > "$GITHUB_ENV"; : > "$ATTEMPTS"; : > "$READS"; : > "$CLOSED"
  rm -f "$CREATED" "$SCAN_DELAY"
  SCENARIO="$scenario" bash "$d/find.sh" > "$d/log" 2>&1 || status=$?
  [[ "$status" == "$expected_status" && $(wc -l < "$ATTEMPTS") == "$expected_attempts" && $(paste -sd, "$READS") == "$expected_reads" && $(paste -sd, "$CLOSED") == "$expected_close" ]] || { echo "$scenario failed"; cat "$d/log" "$ATTEMPTS" "$READS" "$CLOSED"; return 1; }
  if [[ "$expected_status" == 0 ]]; then
    grep -qx 'DIGEST_ISSUE_NUMBER=42' "$GITHUB_ENV"
  else
    [[ ! -s "$GITHUB_ENV" ]]
  fi
}
check scan-lag 0 1 42
check existing 0 0 42
check create-ok 0 1 42
check create-failed 1 1
check unlabeled 1 0
check list-failure 1 0
check post-create-list-failure 1 1 42
check direct-error 1 1 42
check direct-wrong-title 1 1 42
check direct-unlabeled 1 1 42
check race-winner 0 1 42
check race-loser 0 1 43,42 43
check race-winner-mismatch 1 1 43,42
for n in reusable-chief-triage reusable-chief-respond chief-digest-guard; do
  grep -q "contains(github.event.issue.labels.\*.name, 'digest')" ".github/workflows/$n.yml"
done
if grep -R -nE 'ends[wW]ith.*Factory Digest' .github/scripts .github/workflows; then exit 1; fi
echo 'Label-only Digest fixtures passed.'
