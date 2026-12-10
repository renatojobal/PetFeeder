#!/usr/bin/env bash
# run.sh -- UI end-to-end tests: the built web UI in headless Chrome against the firmware in the simulator.
#
#   tests/e2e/ui/run.sh              # the minifier's self-test, then all scenarios (about five minutes)
#   tests/e2e/ui/run.sh schedule     # the scenarios whose file name contains "schedule"
#   UI_VERBOSE=1 tests/e2e/ui/run.sh # print every step
#
# Needs: micropython (unix port), Node 22+ (global WebSocket and fetch; no packages), Google Chrome
# (CHROME=/path/to/chrome for another location). Screenshots land in tests/e2e/ui/out/<scenario>/.
# node tests/e2e/ui/design.mjs adds the design file's frames to out/design/ for a side-by-side look.
set -u

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
cd "$ROOT"

if ! command -v node >/dev/null; then
  echo "node is not installed"
  exit 1
fi
if ! node -e 'process.exit(typeof WebSocket === "function" && typeof fetch === "function" ? 0 : 1)'; then
  echo "this Node ($(node --version)) has no global WebSocket: version 22 or newer is needed"
  exit 1
fi

# The page is only as good as the minifier that packed it: its own cases first (a second, no browser).
if ! python3 -B web/build.py --self-test; then
  echo "web/build.py --self-test failed: a minifier of the page is broken"
  exit 1
fi

# The simulator serves micropython/www/index.html.gz: it must be what web/src builds into, or the test
# would exercise an old page.
if ! python3 - <<'EOF'
import gzip, sys
sys.path.insert(0, "web")
import build
try:
    with open(build.OUT, "rb") as f:
        current = gzip.decompress(f.read())
except OSError:
    current = None
sys.exit(0 if current == build.build() else 1)
EOF
then
  echo "micropython/www/index.html.gz is not built from the current web/src: run  python3 web/build.py"
  exit 1
fi

rm -rf tests/e2e/ui/out
exec node tests/e2e/ui/run.mjs "$@"
