#!/usr/bin/env bash
# deploy.sh -- build, stage and upload the PetFeeder firmware, then restart it.
#
# Steps: build the UI (if web/build.py exists), stage the device filesystem in build/fs
# (main.py as source, petfeeder/*.py precompiled to .mpy, www/index.html.gz), upload it
# with ONE `espctl sync --reset` session: the same session restarts the firmware and
# waits for its boot line, so "done" means the feeder is running again.
#
# Usage:
#   tools/deploy.sh                 # build, upload, restart the firmware
#   tools/deploy.sh --py            # upload petfeeder/*.py as sources (readable tracebacks, more RAM)
#   tools/deploy.sh --port /dev/cu.usbserial-XXXX
#   tools/deploy.sh --no-reset      # leave the board at the REPL afterwards (the feeder is NOT running)
#   tools/deploy.sh --dry-run       # stage only; print the file list and sizes
#
# Feeder data (settings.json, feedlog.bin, alive.bin, the legacy config.json) is never
# staged and never uploaded. build/ is generated output and must be git-ignored.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

SRC="micropython"
STAGE="build/fs"
MPY=1
RESET=1
DRY=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --py)       MPY=0 ;;
    --no-reset) RESET=0 ;;
    --dry-run)  DRY=1 ;;
    --port)     [ "$#" -ge 2 ] || { echo "deploy: --port needs a value" >&2; exit 2; }
                export ESP_PORT="$2"; shift ;;
    -h|--help)  sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)          echo "deploy: unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
export ESP_PORT="${ESP_PORT:-/dev/cu.usbserial-0001}"

# espctl needs pyserial; the system python3 usually lacks it, but the mpremote
# pipx venv has it. Prefer that; fall back to python3 if the path is gone.
PY="${PY:-$HOME/.local/pipx/venvs/mpremote/bin/python}"
[ -x "$PY" ] || PY="python3"

# 1. UI
if [ -f web/build.py ]; then
  echo "== building the UI"
  python3 web/build.py
fi

# 2. stage
if [ "$MPY" -eq 1 ]; then
  command -v mpy-cross >/dev/null || { echo "deploy: mpy-cross not found (install it or use --py)" >&2; exit 1; }
  # The board runs MicroPython v1.28, which loads .mpy version 6.3 only.
  mpy-cross --version | grep -q "mpy v6\.3" || {
    echo "deploy: mpy-cross must emit mpy v6.3 for MicroPython v1.28 (got: $(mpy-cross --version)); use --py" >&2
    exit 1
  }
fi
echo "== staging into $STAGE"
rm -rf "$ROOT/build/fs"
mkdir -p "$STAGE/petfeeder" "$STAGE/www"
cp "$SRC/main.py" "$STAGE/main.py"            # main.py must stay a .py: it is what the board runs at boot
shopt -s nullglob
for f in "$SRC"/petfeeder/*.py; do
  name="$(basename "$f" .py)"
  if [ "$MPY" -eq 1 ]; then
    # -s keeps the short source name in tracebacks; xtensawin is needed for @micropython.native
    mpy-cross -march=xtensawin -s "petfeeder/$name.py" "$f" -o "$STAGE/petfeeder/$name.mpy"
  else
    cp "$f" "$STAGE/petfeeder/$name.py"
  fi
done
shopt -u nullglob
if [ -f "$SRC/www/index.html.gz" ]; then
  cp "$SRC/www/index.html.gz" "$STAGE/www/index.html.gz"
else
  echo "warning: $SRC/www/index.html.gz is missing (UI not built yet): the board will have no UI" >&2
  rmdir "$STAGE/www"
fi

echo "== files"
"$PY" tools/espctl.py sync "$STAGE" --dry-run
echo "total: $(find "$STAGE" -type f -exec cat {} + | wc -c | tr -d ' ') bytes"

if [ "$DRY" -eq 1 ]; then
  echo "dry run: nothing uploaded"
  exit 0
fi

# 3. upload and restart in ONE serial session. --reset restarts the firmware from inside
# that session (machine.reset(): not counted by the boot counter, the clock is kept) and
# fails, which stops this script, if the firmware's boot line does not come back.
echo "== uploading to $ESP_PORT"
if [ "$RESET" -eq 1 ]; then
  "$PY" tools/espctl.py sync "$STAGE" --delete-stale --reset
  echo "done: the feeder is running the new firmware."
else
  "$PY" tools/espctl.py sync "$STAGE" --delete-stale
  echo "done: uploaded. The board is at the REPL and the feeder is NOT running (--no-reset)."
  echo "start it with:  $PY tools/espctl.py reset   (or unplug it and plug it back in)"
fi
echo "watch the log live with:  mpremote connect $ESP_PORT repl   (exit: Ctrl-])"
# Opening the serial port is not free on this board: the CH340 pulses EN, which the ESP32
# cannot tell from the plug (the clock is lost too). Keep this note next to the hint above.
echo "note: every serial-port open (mpremote, a serial monitor, espctl) restarts the board and counts as a"
echo "      power-on. Three opens in a row, each within about 6 s of the one before, start a recovery boot:"
echo "      the setup WiFi comes up, the saved WiFi and PIN are ignored and scheduled feeds wait until the"
echo "      feeder restarts by itself (10 minutes without a page request), unless a phone that still has a"
echo "      session from before opens the setup page: that sets the clock, and scheduled feeds run again."
echo "      Open the console once and leave it open; do not reconnect in quick succession."
