# On-device checks

Scripts for the checks that need the real board (SPEC section 14). They are run over
serial with `tools/espctl.py run`; nothing here is uploaded by `tools/deploy.sh`.

**None of these scripts, nor `micropython/petfeeder/hal_esp32.py`, has been run on
hardware yet**: they were written with the board disconnected, against the MicroPython
v1.28 esp32 sources. Expect to fix small things on the first run.

## Before you start

- Deploy the firmware first: `tools/deploy.sh` (the scripts import `petfeeder.*` from the board).
- espctl needs pyserial; use the mpremote pipx venv python:
  `PY=~/.local/pipx/venvs/mpremote/bin/python`
- Port: `--port /dev/cu.usbserial-XXXX` or `ESP_PORT=...` (default `/dev/cu.usbserial-0001`).
- `--fresh` soft-resets the board first (clean heap, sockets closed, `main.py` not started).
- `espctl run` streams the output, and that stream has been flaky on long runs. Every script
  therefore also appends its `RESULT` line to `/ondevice.log` on the board:
  `$PY tools/espctl.py cat ondevice.log`
- Every espctl session interrupts the firmware and leaves the board at the REPL: **the feeder
  is not running after a check**. `$PY tools/espctl.py reset` returns it to normal operation:
  it zeroes `boot.bin`, restarts the firmware with `machine.reset()` from inside its session
  and prints `reset: firmware restarted and running` only after the firmware's own
  `petfeeder: boot count` line has come back. If it exits with an error instead, the feeder is
  not running: unplug it and plug it back in.

### Opening the serial port restarts the board

On this board every serial-port open (espctl, `mpremote`, any serial monitor, some hosts
probing a new USB device) pulses EN through the CH340. For the ESP32 an EN reset is the
same as pulling the plug: the clock is lost and the boot counter counts a power-on. **Three
opens in a row, each within about 6 s of the one before, start a recovery boot** (SPEC 9):
the setup WiFi comes up, the saved WiFi and PIN are ignored and scheduled feeds wait until
the feeder restarts by itself after 10 minutes without a page request. One exception: a phone
that still has a session from before sets the clock when it opens the setup page, and
scheduled feeds then run again. Nothing is erased.

- espctl zeroes `boot.bin` at the end of each session, so its own opens never add up.
- A serial monitor does not: open it once and leave it open; do not reconnect in quick
  succession. The same goes for the board's EN button (three quick presses = recovery).
- After any port open the feeder has no clock until it has reached the home WiFi again.

## The checks

| Script | Command | Acceptance |
|---|---|---|
| `motor_spin.py` | `ESP_RUN_TIMEOUT=120 $PY tools/espctl.py run tools/ondevice/motor_spin.py --fresh` | ULN2003 LEDs light A, B, C, D one at a time; the shaft turns one revolution each way, then one more in the dispense direction, smoothly and without buzzing, **also with a loaded hopper**; all LEDs off at the end. The timing is reported, not judged: see "Step timing" below |
| `boot_time.py` | `$PY tools/espctl.py run tools/ondevice/boot_time.py` (no `--fresh`) | `boot.bin` written at `boot_ms` <= 900 ms of interpreter time; bootloader offset + `boot_ms` < 1500 ms (SPEC 9) |
| `heap_budget.py` | `ESP_RUN_TIMEOUT=90 $PY tools/espctl.py run tools/ondevice/heap_budget.py --fresh` | worst `gc.mem_alloc()` <= 75 KB (76800 bytes) with AP + STA up (SPEC 2.1) |
| `stop_latency.py` | set `PIN` in the script, then `ESP_RUN_TIMEOUT=90 $PY tools/espctl.py run tools/ondevice/stop_latency.py --fresh` | `POST /api/stop` answered in < 300 ms during a feed (SPEC 6.2); the motor stops |
| `wifi_check.py` | `ESP_RUN_TIMEOUT=120 $PY tools/espctl.py run tools/ondevice/wifi_check.py --fresh` | two wrong-password attempts both report `wrong_password`, the second verdict < 30 s after the first attempt started; the right password then reports `connected` in < 15 s; an unknown network reports `not_found` (SPEC 7, 14) |

Each script starts with a comment that says what to watch while it runs.

`stop_latency.py` and `wifi_check.py` need a feeder that has been through setup
(`settings.json` with the home network, and a PIN). `stop_latency.py` runs the motor for
about two seconds: food comes out.

### Step timing: run `motor_spin.py` with a loaded hopper before trusting scheduled feeds

The firmware steps the motor faster than the old one did at the same setting: its step
loop is native and sleeps exactly `motor.step_delay_us` per half-step, while the old
interpreted loop added about 0.4 ms of its own (about 1.63 ms per half-step at its 1200 us
setting). That is why the default is now 1600 us and why an imported old setting gets
400 us added. None of this has been measured on the board yet, and the motor has no
feedback: **a stalled auger looks like a normal feed to the firmware** (the log says "ok",
no food came out).

So, before leaving the feeder alone with a schedule:

1. Run `motor_spin.py` once empty (wiring and direction).
2. Fill the hopper, put the bowl under the chute and run it again. It turns three
   revolutions (one of them backwards) and food comes out. Watch the shaft: it must turn
   all the way, smoothly. Buzzing, stuttering or a shaft that stops means the step delay is
   too short for the load: raise **Settings → Advanced → step delay** and run it again.
   The printed times are the same whether the shaft turns or not.
3. Read the `== measured` block:
   - `in-burst overhead`: time per half-step inside `hal.step_burst` minus the step delay
     (expected well under 100 us; about 6.6 to 7.0 s per revolution at 1600 us). A `WARNING`
     line appears when the motor is stepped faster than the old firmware ever ran it.
   - `feed-average overhead`: the same through `Motor.run`, the way a feed runs (about
     7.2 s per revolution at 1600 us if the shipped estimate of 150 us is right).
   - `STEP_OVERHEAD_US = N`: put that value into `micropython/petfeeder/motor.py`
     (`STEP_OVERHEAD_US`, an estimate until this has been run), run the tests and deploy.
     It is the constant behind every "about N seconds" the page shows. Take it from a run at
     the default 1600 us: the yield between bursts is paid once per burst, so the per-step
     figure changes with the step delay.
4. Then feed once from the page with the hopper loaded and compare the time it took with
   the estimate that was shown.

### Stop latency over the air

`stop_latency.py` measures over the loopback interface. For the number a phone would see,
use a computer on the home WiFi (use the feeder's IP: `petfeeder.local` adds mDNS lookup time):

```sh
IP=192.168.1.223; PIN=1234
TOKEN=$(curl -s -X POST -H 'Content-Type: application/json' -d "{\"pin\":\"$PIN\"}" http://$IP/api/unlock \
        | python3 -c 'import sys, json; print(json.load(sys.stdin)["token"])')
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"portions":5}' http://$IP/api/feed
sleep 2
curl -s -o /dev/null -w 'stop answered in %{time_total} s\n' -X POST -H "Authorization: Bearer $TOKEN" http://$IP/api/stop
```

Acceptance: under 0.300 s.

### Boot time from the firmware log

Every boot prints `petfeeder: boot count N, counter done at X ms` on the serial console, so the
same number can be read with any serial monitor after pressing EN or plugging the board in
(both count as a power-on, and so did opening the monitor: see above).
The second-stage bootloader lines (`I (NNN) boot: ...`) just before it carry the offset to add.

## What else to verify by hand on the first flash

These are the `hal_esp32.py` behaviours that no script covers:

- LED patterns (SPEC 12): setup = slow double blink, connecting = 5 Hz, ready = short blip
  every 3 s, feeding = solid, fallback = 10 Hz, recovery = solid for 2 s. The LED is
  assumed to be active-high on `hw.led`.
- Captive portal: a phone that joins `PetFeeder-XXXX` gets the feeder (192.168.4.1) as DNS
  server and opens the setup page by itself. This relies on the ESP-IDF DHCP server
  offering the AP address as DNS, which is its default.
- `http://petfeeder.local/` resolves once the feeder is on the home WiFi (mDNS).
- Triple power-cycle recovery with the real plug (unplug, plug, wait 2 s, three times).
- The watchdog: with `hw.watchdog_s` = 60 the board must keep running for more than a
  minute (it is being fed), and must restart if the firmware hangs.
- The clock survives `machine.reset()` and a watchdog reset, and is lost on a power cut,
  on an EN reset and on every serial-port open (`boot_time.py` prints the reset cause and
  the year: expect "power" and 2000 after a port open).
- `espctl reset` and `espctl sync --reset` report boot count 0: `machine.reset()` must not
  be counted as a power-on. Whether closing the port afterwards pulses EN once more on this
  CH340 is not known yet (if it does, the feeder restarts once more and comes back without
  a clock until NTP; watch the LED after a deploy).
- `mpy-cross` 1.29 output (mpy v6.3, `-march=xtensawin`) loads on the v1.28 firmware,
  including the `@micropython.native` step loop.
