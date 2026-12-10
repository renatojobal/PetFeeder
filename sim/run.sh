#!/usr/bin/env bash
# run.sh -- runs the simulator and starts it again whenever the firmware "reboots".
#
#   sim/run.sh                                  # http://localhost:8080/, data in /tmp/petfeeder-sim
#   sim/run.sh --port 8081 --data-dir /tmp/x --motor-speed 10
#   sim/run.sh --reset-cause power --rtc-lost   # first start is a power-on with a lost clock
#
# hal.reboot() exits sim.py with code 75. That is a soft reset, so the restart drops
# --rtc-lost and --reset-cause: the clock survives and the boot does not count as a power-on.
# The heap is the small one the tests use, so a gross memory overrun shows up here too
# (SIM_HEAP=4m sim/run.sh ... to lift it).
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MICROPYTHON="${MICROPYTHON:-micropython}"
HEAP="${SIM_HEAP:-400k}"

args=("$@")
while true; do
  "$MICROPYTHON" -X "heapsize=$HEAP" "$ROOT/sim/sim.py" ${args[@]+"${args[@]}"}
  code=$?
  [ "$code" -eq 75 ] || exit "$code"
  echo "sim: the firmware rebooted, starting it again"
  next=()
  skip=0
  for a in ${args[@]+"${args[@]}"}; do
    if [ "$skip" -eq 1 ]; then skip=0; continue; fi
    case "$a" in
      --rtc-lost) ;;
      --reset-cause) skip=1 ;;
      *) next+=("$a") ;;
    esac
  done
  args=(${next[@]+"${next[@]}"})
done
