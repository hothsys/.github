#!/usr/bin/env bash
# Release smoke test (#576): verify a published release artifact actually
# runs, not just that the source tree passed CI.
#
#   release-smoke-test.sh --archive PATH --launcher PATH [options]
#
# Checks, in order, failing visibly (non-zero exit, ::error:: on Actions) at
# the first problem:
#   1. Manifest: the launcher and every --expected path are in the archive,
#      and no archive entry escapes the extraction directory.
#   2. Clean unzip into a fresh directory; the launcher (and every
#      --executable path) is present, not a symlink, and executable.
#   3. Launch: run the launcher (or --launch-command) from the extracted
#      directory and wait for --health-url or --health-command to pass, or
#      for the process to stay up --settle seconds when neither is given.
#   4. Shutdown: stop the process and confirm it is gone.
#
# The reusable workflow (reusable-release-smoke-test.yml) downloads the
# published artifact and calls this; tests call it directly on fixture
# archives, so no network is needed here. Bash 3.2 compatible: macOS
# runners ship /bin/bash 3.2.
set -u

archive=""
launcher=""
health_url=""
health_command=""
launch_command=""
work_dir=""
timeout_seconds=60
settle_seconds=5
launcher_executable=1
expected=()
executable=()
pid=""
launch_log=""
health_log=""

usage() {
  echo "usage: release-smoke-test.sh --archive PATH --launcher PATH [--expected PATH]... [--executable PATH]... [--health-url URL | --health-command CMD] [--launch-command CMD] [--timeout SECONDS] [--settle SECONDS] [--work-dir DIR] [--launcher-not-executable]" >&2
}

dump_logs() {
  local log
  for log in "$launch_log" "$health_log"; do
    if [ -n "$log" ] && [ -s "$log" ]; then
      echo "--- last lines of $log"
      tail -n 50 "$log"
      echo "--- end of $log"
    fi
  done
}

die() {
  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    echo "::error::$*"
  else
    echo "error: $*" >&2
  fi
  dump_logs
  exit 1
}

alive() {
  local state
  [ -n "$pid" ] || return 1
  state=$(ps -p "$pid" -o state= 2>/dev/null) || return 1
  case "$state" in
    "" | *Z*) return 1 ;;
    *) return 0 ;;
  esac
}

shutdown_app() {
  local waited=0
  [ -n "$pid" ] || return 0
  if alive; then
    # Children first: a launcher script that spawned the real server and
    # waited on it must not leave the server holding its port.
    pkill -P "$pid" 2>/dev/null || true
    kill "$pid" 2>/dev/null || true
    while alive && [ "$waited" -lt 5 ]; do
      sleep 1
      waited=$((waited + 1))
    done
    if alive; then
      pkill -9 -P "$pid" 2>/dev/null || true
      kill -9 "$pid" 2>/dev/null || true
    fi
  fi
  wait "$pid" 2>/dev/null || true
  pid=""
}

trap shutdown_app EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

check_relative() {
  # $1 = label, $2 = path inside the archive. Reject anything that could
  # point outside the extracted tree.
  case "$2" in
    "" | /* | .. | ../* | */.. | */../*)
      die "$1 path '$2' must be a relative path inside the artifact"
      ;;
  esac
}

while [ $# -gt 0 ]; do
  case "$1" in
    --archive) archive="${2:-}"; shift 2 ;;
    --launcher) launcher="${2:-}"; shift 2 ;;
    --expected) expected+=("${2:-}"); shift 2 ;;
    --executable) executable+=("${2:-}"); shift 2 ;;
    --health-url) health_url="${2:-}"; shift 2 ;;
    --health-command) health_command="${2:-}"; shift 2 ;;
    --launch-command) launch_command="${2:-}"; shift 2 ;;
    --timeout) timeout_seconds="${2:-}"; shift 2 ;;
    --settle) settle_seconds="${2:-}"; shift 2 ;;
    --work-dir) work_dir="${2:-}"; shift 2 ;;
    --launcher-not-executable) launcher_executable=0; shift ;;
    -h | --help) usage; exit 0 ;;
    *) usage; die "unknown argument: $1" ;;
  esac
done

[ -n "$archive" ] || { usage; die "--archive is required"; }
[ -f "$archive" ] || die "archive not found: $archive"
check_relative launcher "$launcher"
if [ -n "$health_url" ] && [ -n "$health_command" ]; then
  die "pass only one of --health-url and --health-command"
fi
case "$timeout_seconds" in
  '' | *[!0-9]*) die "--timeout must be a whole number of seconds, got '$timeout_seconds'" ;;
esac
case "$settle_seconds" in
  '' | *[!0-9]*) die "--settle must be a whole number of seconds, got '$settle_seconds'" ;;
esac
for path in ${expected[@]+"${expected[@]}"} ${executable[@]+"${executable[@]}"}; do
  check_relative expected "$path"
done

# Absolute paths before any cd, so relative inputs keep meaning what the
# caller meant.
archive="$(cd "$(dirname "$archive")" && pwd)/$(basename "$archive")"

case "$archive" in
  *.zip) archive_kind=zip ;;
  *.tar.gz | *.tgz) archive_kind=tar ;;
  *) die "unsupported archive type: $archive (want .zip, .tar.gz or .tgz)" ;;
esac

# 1. Manifest, from the archive listing before anything is extracted.
if [ "$archive_kind" = zip ]; then
  listing=$(unzip -Z1 "$archive") || die "cannot list archive contents: $archive"
else
  listing=$(tar -tzf "$archive") || die "cannot list archive contents: $archive"
fi
listing=$(printf '%s\n' "$listing" | sed 's|^\./||')

while IFS= read -r entry; do
  case "$entry" in
    /* | .. | ../* | */.. | */../*)
      die "archive entry escapes the extraction directory: $entry"
      ;;
  esac
done <<EOF
$listing
EOF

in_manifest() {
  printf '%s\n' "$listing" | grep -Fxq "$1" ||
    printf '%s\n' "$listing" | grep -Fxq "$1/"
}

for path in "$launcher" ${expected[@]+"${expected[@]}"} ${executable[@]+"${executable[@]}"}; do
  in_manifest "$path" || die "manifest check failed: '$path' is not in $(basename "$archive")"
done
echo "manifest ok: launcher and expected files present in $(basename "$archive")"

# 2. Clean extraction, then presence and executable bits on disk (the
# listing alone does not prove the bits survived packing).
if [ -z "$work_dir" ]; then
  work_dir=$(mktemp -d "${TMPDIR:-/tmp}/release-smoke.XXXXXX") ||
    die "cannot create a clean work directory"
else
  mkdir -p "$work_dir" || die "cannot create work directory: $work_dir"
  if [ -n "$(ls -A "$work_dir")" ]; then
    die "work directory is not clean (not empty): $work_dir"
  fi
  work_dir="$(cd "$work_dir" && pwd)"
fi
extract_dir="$work_dir/extracted"
mkdir "$extract_dir" || die "cannot create extraction directory: $extract_dir"
launch_log="$work_dir/launch.log"
health_log="$work_dir/health.log"

if [ "$archive_kind" = zip ]; then
  unzip -q -o "$archive" -d "$extract_dir" || die "cannot unzip $archive"
else
  tar -xzf "$archive" -C "$extract_dir" || die "cannot extract $archive"
fi

check_extracted() {
  # $1 = path, $2 = 1 when it must be executable.
  if [ -L "$extract_dir/$1" ]; then
    die "'$1' is a symlink in the extracted artifact; refusing to trust it"
  fi
  [ -e "$extract_dir/$1" ] || die "'$1' missing after extraction"
  if [ "$2" = 1 ] && [ ! -x "$extract_dir/$1" ]; then
    die "'$1' is not executable in the extracted artifact"
  fi
}

check_extracted "$launcher" "$launcher_executable"
for path in ${expected[@]+"${expected[@]}"}; do
  check_extracted "$path" 0
done
for path in ${executable[@]+"${executable[@]}"}; do
  check_extracted "$path" 1
done
echo "extract ok: clean directory $extract_dir, executable bits set"

# 3. Launch from the extracted directory, as a user unpacking the release
# would, and wait for health.
cd "$extract_dir" || die "cannot enter extraction directory: $extract_dir"
if [ -n "$launch_command" ]; then
  sh -c "$launch_command" >"$launch_log" 2>&1 &
else
  "./$launcher" >"$launch_log" 2>&1 &
fi
pid=$!
echo "launched pid $pid; waiting for health (timeout ${timeout_seconds}s)"

health_ok() {
  if [ -n "$health_url" ]; then
    curl -fsS --max-time 2 -o /dev/null "$health_url" >>"$health_log" 2>&1
  elif [ -n "$health_command" ]; then
    sh -c "$health_command" >>"$health_log" 2>&1
  else
    return 1
  fi
}

if [ -z "$health_url" ] && [ -z "$health_command" ]; then
  sleep "$settle_seconds"
  alive || die "process exited within ${settle_seconds}s of launch (no health check configured)"
  echo "health ok: process still up after ${settle_seconds}s (process check)"
else
  deadline=$((SECONDS + timeout_seconds))
  while :; do
    alive || die "process exited before becoming healthy"
    if health_ok; then
      alive || die "process exited as the health check passed"
      echo "health ok"
      break
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      die "health check did not pass within ${timeout_seconds}s"
    fi
    sleep 1
  done
fi

# 4. Shutdown, and prove the process is gone rather than assuming kill
# worked.
launched_pid="$pid"
shutdown_app
pid="$launched_pid"
if alive; then
  die "process $launched_pid did not shut down"
fi
pid=""
echo "shutdown ok: process $launched_pid stopped"
echo "release smoke test passed: $(basename "$archive")"
