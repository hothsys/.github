#!/usr/bin/env bash
# Tests release-smoke-test.sh (#576) on fixture archives. No network: the
# good fixture serves HTTP on a loopback port, the broken ones must fail
# visibly. Runs on the macos runner in test-release-smoke-test.yml and on
# ubuntu in the chief script tests.
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SCRIPT="$ROOT/.github/scripts/release-smoke-test.sh"
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: got [$2] want [$3]"; fail=1; fi; }

WORK=$(mktemp -d "${TMPDIR:-/tmp}/release-smoke-test.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
PORT=18099

# Good fixture: executable launcher serving the extracted directory.
mkdir -p "$WORK/good/static"
cat >"$WORK/good/server.sh" <<EOF
#!/bin/sh
exec python3 -m http.server $PORT --bind 127.0.0.1
EOF
chmod +x "$WORK/good/server.sh"
echo '<h1>fixture</h1>' >"$WORK/good/static/index.html"
echo 'fixture app' >"$WORK/good/app.py"
(cd "$WORK/good" && zip -q -r "$WORK/good.zip" server.sh app.py static)

# Broken fixture: the launcher never made it into the zip (the #576
# failure mode: sweepr #83, docucloak #86, matrix #114, frayme #94).
(cd "$WORK/good" && zip -q -r "$WORK/no-launcher.zip" app.py static)

# Broken fixture: launcher present but its executable bit was lost.
mkdir -p "$WORK/no-exec"
cp "$WORK/good/server.sh" "$WORK/good/app.py" "$WORK/no-exec/"
chmod -x "$WORK/no-exec/server.sh"
(cd "$WORK/no-exec" && zip -q -r "$WORK/no-exec.zip" server.sh app.py)

# Broken fixture: launcher runs, then dies before serving anything.
mkdir -p "$WORK/dies"
printf '#!/bin/sh\necho boom >&2\nexit 3\n' >"$WORK/dies/server.sh"
chmod +x "$WORK/dies/server.sh"
echo 'fixture app' >"$WORK/dies/app.py"
(cd "$WORK/dies" && zip -q -r "$WORK/dies.zip" server.sh app.py)

run() {
  # Prints combined output; exit code is the script's.
  bash "$SCRIPT" "$@" 2>&1
}

out=$(run --archive "$WORK/good.zip" --launcher server.sh \
  --expected app.py --expected static/index.html \
  --health-url "http://127.0.0.1:$PORT/static/index.html" --timeout 30)
check "good artifact passes end to end" "$?" 0
case "$out" in *"release smoke test passed"*) check "good artifact reports pass" yes yes ;; *) check "good artifact reports pass" "$out" yes ;; esac

out=$(run --archive "$WORK/good.zip" --launcher server.sh \
  --health-command "curl -fsS http://127.0.0.1:$PORT/ >/dev/null" --timeout 30)
check "health command passes" "$?" 0

out=$(run --archive "$WORK/good.zip" --launcher server.sh --settle 3)
check "process check passes with no health check" "$?" 0

out=$(run --archive "$WORK/no-launcher.zip" --launcher server.sh --expected app.py)
check "missing launcher fails" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero
case "$out" in *"manifest check failed"*"server.sh"*) check "missing launcher fails at manifest" yes yes ;; *) check "missing launcher fails at manifest" "$out" yes ;; esac

out=$(run --archive "$WORK/good.zip" --launcher server.sh --expected missing.txt)
check "missing expected file fails" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero

out=$(run --archive "$WORK/no-exec.zip" --launcher server.sh)
check "non-executable launcher fails" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero
case "$out" in *"not executable"*) check "non-executable launcher named" yes yes ;; *) check "non-executable launcher named" "$out" yes ;; esac

out=$(run --archive "$WORK/dies.zip" --launcher server.sh \
  --health-url "http://127.0.0.1:$PORT/" --timeout 30)
check "process dying before health fails" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero
case "$out" in *boom*) check "launch log shown on failure" yes yes ;; *) check "launch log shown on failure" "$out" yes ;; esac

out=$(run --archive "$WORK/good.zip" --launcher server.sh \
  --health-url "http://127.0.0.1:1/" --timeout 2)
check "health check timing out fails" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero

out=$(run --archive "$WORK/good.zip" --launcher ../server.sh)
check "launcher escaping the artifact refused" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero

out=$(run --archive "$WORK/missing.zip" --launcher server.sh)
check "missing archive fails" "$([ "$?" -ne 0 ] && echo nonzero)" nonzero

# The good fixture's server must be gone after shutdown: the port is free
# for the next run and no fixture process lingers.
if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/" >/dev/null 2>&1; then
  check "server shut down after the test" "still serving" "shut down"
else
  check "server shut down after the test" "shut down" "shut down"
fi

exit $fail
