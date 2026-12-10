#!/usr/bin/env bash
# run.sh -- runs every test of the firmware and prints a short summary.
#
#   tests/run.sh
#
# 1. unit tests on the MicroPython unix port
# 2. the same with a 400 KB heap, so a gross memory overrun fails on the host (SPEC 2.1)
# 3. API end-to-end tests: the firmware in the simulator, driven over HTTP (CPython)
# 4. the deploy tool (tools/espctl.py) against an emulated board, no serial port
# 5. UI end-to-end tests, if tests/e2e/ui/run.sh exists (headless Chrome)
#
# Every stage runs even if an earlier one failed; the exit code is non-zero if any did.
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
MICROPYTHON="${MICROPYTHON:-micropython}"
LOG="$(mktemp -t petfeeder-tests)"
trap 'rm -f "$LOG"' EXIT

failed=0
summary=""

stage() {
  local name="$1"; shift
  echo "== $name"
  local start=$SECONDS line
  if "$@" >"$LOG" 2>&1; then
    line="$(grep -E '^(ran [0-9]+|Ran [0-9]+ tests)' "$LOG" | tail -1)"
    summary+="$(printf 'ok    %-28s %s (%ss)' "$name" "${line:-done}" "$((SECONDS - start))")"$'\n'
  else
    cat "$LOG"
    line="$(grep -E '^(ran [0-9]+|FAILED|Ran [0-9]+ tests)' "$LOG" | tail -1)"
    summary+="$(printf 'FAIL  %-28s %s (%ss)' "$name" "${line:-see the output above}" "$((SECONDS - start))")"$'\n'
    failed=1
  fi
}

stage "unit"                 "$MICROPYTHON" tests/run_unit.py
stage "unit, 400 KB heap"    "$MICROPYTHON" -X heapsize=400k tests/run_unit.py
stage "API e2e (simulator)"  python3 tests/e2e/test_api.py
stage "deploy tool (emulated)" python3 -B tests/tools/test_espctl.py
if [ -f tests/e2e/ui/run.sh ]; then
  stage "UI e2e (headless Chrome)" bash tests/e2e/ui/run.sh
else
  summary+="skip  UI e2e                       tests/e2e/ui/run.sh does not exist yet"$'\n'
fi

echo
echo "== summary"
printf '%s' "$summary"
if [ "$failed" -ne 0 ]; then
  echo "FAILED"
  exit 1
fi
echo "all green"
