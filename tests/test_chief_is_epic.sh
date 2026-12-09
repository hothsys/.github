#!/usr/bin/env bash
# Tests for chief-is-epic.sh (hothsys/.github#378). No network: gh is a stub that
# answers issue view with GH_TITLE and the api call with GH_TOTAL.
set -uo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
if [ "$1" = issue ]; then printf '%s\n' "${GH_TITLE:-}"; fi
if [ "$1" = api ]; then printf '%s\n' "${GH_TOTAL:-0}"; fi
STUB
chmod +x "$tmp/bin/gh"
export PATH="$tmp/bin:$PATH" GITHUB_REPOSITORY=o/r
fails=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1 (got '$2', want '$3')"; fails=$((fails+1)); fi; }
run() { GH_TITLE="$1" GH_TOTAL="${2:-0}" bash "$root/.github/scripts/chief-is-epic.sh" 7 >/dev/null 2>&1; echo $?; }

check "an Epic: title is an epic" "$(run 'Epic: rewrite the scanner')" 0
check "an Epic: title with no space still counts" "$(run 'Epic:thing')" 0
check "a themed sub-epic (Core) is an epic" "$(run 'matrix: Core')" 0
check "a themed sub-epic with a number is an epic" "$(run 'frayme: Performance 2')" 0
check "CI / Tests is an epic" "$(run 'delta: CI / Tests')" 0
check "Security is an epic" "$(run 'sweepr: Security')" 0
check "Docs is an epic" "$(run 'fotonervic: Docs')" 0
check "Maintenance is an epic" "$(run 'matrix: Maintenance')" 0
check "UX / UI is an epic" "$(run 'sweepr: UX / UI')" 0
check "Build / Release is an epic" "$(run 'delta: Build / Release 3')" 0
check "Triage / Other is an epic" "$(run 'matrix: Triage / Other')" 0
check "an unknown theme is a plain issue" "$(run 'matrix: Random')" 1
check "a theme without the number space is a plain issue" "$(run 'matrix: Core2')" 1
check "a plain issue is not an epic" "$(run '[Bug]: the scan hangs')" 1
check "a plain title with sub-issues is a parent" "$(run '[Bug]: the scan hangs' 2)" 0
check "no sub-issues: not a parent" "$(run '[Bug]: the scan hangs' 0)" 1
check "a lowercase epic: title is a plain issue" "$(run 'epic: rewrite')" 1
echo "$fails failure(s)"
[ "$fails" = 0 ]
