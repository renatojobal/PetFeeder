# PetFeeder firmware spec (v2: local web app)

Status: reviewed twice (six-lens review, 56 verified findings folded in; second round 2026-12-03, whose fixes and
the former "Differences from SPEC.md" list of API.md are folded in; third round the same day: "Feed by hand" on the
feeder's own network, sections 7 and 11, and the fixes of its review). This document is normative for the build: where
it and the code disagree, that is a bug in one of them. Nothing has run on the ESP32 yet; what is still open or has
to be verified on the board is listed in section 15.
Product decisions: `docs/design/brief.md`. UI reference: `docs/design/design.html` (source `docs/design/src/gen.py`).

## 1. Goals and non-goals

Goals
- A feeder that a non-technical person sets up from a phone: join the feeder's own WiFi, pick the home WiFi, name the pet, choose a PIN.
- Feed on demand and on a daily schedule, with a register of every feed.
- Portion size tunable from the UI (no reflashing, no editing JSON).
- Same hardware: ESP32-WROOM-32 (4 MB, no PSRAM), 28BYJ-48 stepper via ULN2003, status LED. No button.
- Everything testable on a computer without the board.

Non-goals
- No Telegram, no cloud, no remote access outside the home WiFi.
- No OTA update, no multi-pet, no food-level sensing.
- No HTTPS (plain HTTP on the LAN, protected by a PIN).

Safety priorities, in order: never over-feed; never silently stop feeding; never lose the owner's access.

## 2. Runtime and repository layout

MicroPython v1.28 on the ESP32 (`ESP32_GENERIC`). The firmware is plain Python built on `asyncio`.
All hardware and OS access goes through one injected **HAL** object so the identical code runs on
the MicroPython **unix port** (the simulator and the tests). CPython is used only for host tools.

```
micropython/                 device filesystem root (what gets uploaded)
  main.py                    boot entry: HAL, boot counter FIRST, then petfeeder.app
  petfeeder/
    __init__.py              VERSION = "2.0.0"
    app.py                   build(hal, boot_count) -> ctx; main(ctx) coroutine; run(hal, boot_count)
    hal_esp32.py             the only file that imports machine / network / esp32
    bootcount.py             triple power-cycle counter (imports nothing else from the package)
    settings.py              settings.json: defaults, load, atomic save, validation, legacy import
    clock.py                 wall clock state, timezone math, async NTP
    feedlog.py               200-entry ring log on flash with a RAM mirror
    motor.py                 stepper motion plan + async runner
    feeder.py                feed service: start/stop/progress/cooldown/logging
    schedule.py              due/missed computation + scheduler task (sole owner of alive.bin)
    wifi.py                  WiFi manager state machine (setup / run / fallback)
    dns.py                   captive-portal DNS responder + DNS packet helpers (shared with NTP lookup)
    auth.py                  PIN, lockout, session tokens
    httpd.py                 minimal async HTTP/1.1 server (generic, knows nothing about the app)
    api.py                   dispatcher: captive redirect, auth, route table; the access routes
                             (page, hello, PIN, time, WiFi, setup)
    api_data.py              the token-only data routes (state, feeding, schedule, log, settings)
    led.py                   status LED codes + selection rule
  www/index.html.gz          built UI (generated, committed so a deploy needs no build step)
web/
  src/index.html, app.css, app.js, icons.js
  build.py                   inlines + minifies + gzips web/src -> micropython/www/index.html.gz
sim/
  hal_sim.py                 HAL for the unix port: fake motor, fake WiFi, movable clock, data dir
  sim.py                     runs the real firmware on localhost with hal_sim (+ /sim/* control routes)
  run.sh                     restarts sim.py when the firmware "reboots"
tests/
  shim/unittest.py           tiny unittest subset so tests run under MicroPython
  run_unit.py                unit test runner (micropython tests/run_unit.py [filter])
  unit/test_*.py             module tests (MicroPython unix port)
  unit/tmp_kit.py            per-run scratch directory and ports shared by the unit tests
  e2e/test_api.py            CPython: boots sim.py as a subprocess, drives the HTTP API
  e2e/ui/                    Node (no deps): drives headless Chrome over CDP against the sim
  tools/test_espctl.py       CPython: tools/espctl.py against an emulated raw REPL (no serial port)
  run.sh                     runs everything
tools/
  espctl.py                  serial driver + `sync` (many files, one session)
  deploy.sh                  build UI, mpy-cross, upload, reset
  ondevice/                  on-device checks (need the board)
docs/firmware/               SPEC.md (this), API.md
```

The old `micropython/{bot,config,wifi,motor,led}.py`, `config.json.default`, `test_motor_*.py` and
`micropython/tools/` are removed or moved. Telegram and `requests` are gone.

### 2.1 Memory, size and latency rules
ESP32 without PSRAM: the Python heap starts at 56 KB and grows by taking blocks from the ESP-IDF heap that WiFi and
lwIP also use; `gc.mem_free()` includes that shared memory.
- Modules stay small (target < 300 lines each) and are deployed precompiled: `mpy-cross -march=xtensawin`
  (needed for `@micropython.native`; must emit the firmware's .mpy version, v6.3 for v1.28). `deploy.sh --py`
  uploads sources instead. `espctl sync` deletes the other flavour of every file it uploads (x.mpy removes x.py and
  the reverse) and removes files under `petfeeder/` that are not in the upload set.
- No module-level big literals. No per-request allocations proportional to the log size.
- HTTP server limits:
  - At most 4 active handlers. A connection accepted while 4 are active is closed immediately without being read
    (the UI treats that like any failed poll and retries).
  - Deadlines with `asyncio.wait_for`: the complete request (line, headers, body) must arrive within 5 s of accept; the
    whole exchange must finish within 20 s. On timeout or any exception the socket is closed in `finally`.
  - The request head and body are read with bounded `read()` calls into a preallocated 2 KB buffer until CRLFCRLF plus
    `Content-Length`; `readline()` is never used. Header section > 2048 bytes -> 431. `Content-Length` > 2048 -> 413
    before the body is read. A body with `Transfer-Encoding: chunked` -> 400. A request with a body must have
    `Content-Type: application/json`, otherwise 415. `OPTIONS` -> 405. No `Access-Control-*` headers are ever sent.
  - At most 8 query pairs of a request are kept (`httpd.MAX_QUERY`; the API reads three). The rest of a longer query
    string is ignored, never refused: captive-portal probes send any URL.
  - JSON responses are built completely and sent with one write + one drain. Only the UI file is streamed (1024-byte chunks).
  - `Connection: close` always.
  - The 4 request buffers and the 1 KB file chunk buffer are allocated once at startup and reused.
- `gc.collect()` after each HTTP response and once per housekeeping tick.
- Budget, checked by a `tools/ondevice` script after boot with AP+STA up: `gc.mem_alloc()` <= 75 KB.
  `tests/run.sh` runs the unit tests and the simulator with `micropython -X heapsize=400k` so a gross overrun fails on the host.
- The UI is one pre-gzipped file served with `Content-Encoding: gzip`; target < 40 KB gzipped. Its `ETag` is the first
  8 hex chars of the sha256 of the file, computed by the firmware on the first `GET /` after boot and then kept;
  `If-None-Match` hit -> 304. If the file is missing (the UI was never built) `GET /` answers 200 with a short
  uncompressed HTML page that says so.

## 3. HAL interface

`sim/hal_sim.py` is the reference implementation; `hal_esp32.py` mirrors it. The HAL is an instance passed to every
service. Only primitives live here, never policy. Constructing the HAL must be cheap (no radio activation).

```
# identity / platform
hal.IS_SIM: bool
hal.HTTP_PORT: int            # 80 on device, configurable in sim
hal.DNS_PORT: int             # 53 on device; 0 = captive DNS disabled (sim default)
hal.UI_PATH: str              # device "/www/index.html.gz"; sim <repo>/micropython/www/index.html.gz
hal.device_id() -> str        # 4 uppercase hex chars from the MAC, e.g. "3F2A"
hal.reset_cause() -> str      # "power" | "soft" | "wdt" | "other"   ("power" includes brown-out and EN-pin resets;
                              # an EN reset -- reset button, CH340 auto-reset on a serial-port open -- loses the RTC
                              # like the plug, a brown-out keeps it)
hal.reboot() -> None          # device: machine.reset(); sim: exits the process with code 75
hal.free_mem() -> int

# time
hal.now() -> int              # Unix seconds (1970 epoch), whatever the RTC currently says
hal.set_time(unix: int) -> None
hal.ticks_ms() -> int; hal.ticks_diff(a, b) -> int     # monotonic milliseconds
hal.sleep_ms(ms)              # blocking, rarely used

# files: data files only (settings.json, feedlog.bin, alive.bin, boot.bin, legacy config.json)
hal.path(name) -> str         # full path for open()/os.rename()/os.remove()

# stepper
hal.stepper_init(in1, in2, in3, in4) -> None
hal.step_burst(direction: int, count: int, delay_us: int) -> None   # blocking: `count` half-steps
hal.stepper_release() -> None                                       # all coils off

# led
hal.led_init(pin) -> None
hal.led_pattern(code: int) -> None     # codes in led.py; timer driven on device

# watchdog
hal.wdt_start(timeout_ms) -> None      # no-op in sim
hal.wdt_feed() -> None

# wifi
hal.wifi_init(hostname) -> None        # hostname/mDNS, STA interface active, driver options (see notes)
hal.wifi_scan() -> list[(ssid: str, rssi: int, secure: bool)] | None   # blocking 2-4 s; None if the driver refused
hal.sta_connect(ssid, password) -> None    # starts exactly ONE attempt, replacing any attempt in progress
hal.sta_disconnect() -> None               # cancels the attempt / drops the link; status becomes "idle"
hal.sta_status() -> str      # scoped to the current attempt: "idle" | "connecting" | "connected" |
                             # "wrong_password" | "not_found" | "failed"; terminal values stay until the next
                             # sta_connect() or sta_disconnect()
hal.sta_ip() -> str | None
hal.ap_start(ssid) -> None   # open AP, 192.168.4.1
hal.ap_stop() -> None
hal.ap_ip() -> str           # "192.168.4.1"
hal.is_ap_peer(peername) -> bool   # is this accepted connection coming through the feeder's own AP?
hal.local_hosts() -> list[str]     # extra Host header values that are "us" (sim: "localhost", "127.0.0.1")
hal.dns_server() -> str | None     # resolver handed out by the home router (for the NTP lookup)
hal.udp_socket(server=False) -> socket   # new non-blocking UDP socket; server=True for the captive DNS responder
hal.sockaddr(ip, port) -> address        # value accepted by bind()/sendto() on this port (unix needs getaddrinfo)

# randomness
hal.random_bytes(n) -> bytes
```

Clock rule for everything built on the HAL: every policy duration (grace, pending timeout, lockout, cooldown, fallback
timers, retry periods, NTP periods, alive.bin period) is a comparison against `hal.now()` or `hal.ticks_ms()` inside a
loop that wakes at least once per second. Never a single long `asyncio.sleep`. `clock.now()` returns `hal.now()` uncached.
This is what lets the simulator move time.

ESP32 mapping notes (`hal_esp32.py`)
- `now()` = `time.time() + 946684800` (ESP32 port epoch is 2000-01-01). `set_time` writes `machine.RTC().datetime((y, mo, d, wd, h, mi, s, 0))`.
- `wifi_init`: `network.hostname(name)`, then `sta.active(True)`, then `sta.config(reconnects=0, pm=network.WLAN.PM_NONE)`.
  The port otherwise reconnects forever in C, which starves the AP, makes scans return empty and masks failure codes.
  All retries are owned by `wifi.py`.
- `sta_connect`: `sta.disconnect()` (ignore OSError), short pause, sample `sta.status()` (the driver does not clear
  its last failure code on connect), then `sta.connect()`; record the kick time. If `connect()` raises OSError the
  attempt is reported as "failed".
- `sta_status`: no attempt -> idle. `sta.isconnected()` -> connected. Otherwise, with code = `sta.status()`:
  `STAT_IDLE`, `STAT_CONNECTING`, or a code equal to the one sampled before the kick during the first 12 s -> connecting;
  15, 202, 204 -> wrong_password; 201, 210, 211, 212 -> not_found; any other code -> failed. An attempt still
  "connecting" 15 s after the kick -> failed.
- `wifi_scan`: SSIDs arrive as bytes; each entry is decoded in its own try/except; hidden (empty) SSIDs and SSIDs that are
  not valid UTF-8 are dropped; one bad entry never fails the scan. Any OSError -> None.
- `step_burst`: tight loop over the 8-entry half-step table with `time.sleep_us(delay_us)`, `@micropython.native`.
  The sleep is exactly `delay_us`; what a step costs on top (pin writes, the yield between bursts) is not compensated
  and only enters the time estimates (`motor.STEP_OVERHEAD_US`, section 6.1).
- `is_ap_peer`: peer IP starts with "192.168.4.".
- `dns_server`: `network.ipconfig("dns")`.
- AP and STA can be active together (the AP follows the STA channel when the STA connects, which briefly drops AP clients).

Simulator notes (`hal_sim.py`)
- `now()` and `ticks_ms()` are real time plus offsets the test can move together (`advance(seconds)`).
- Fake WiFi: a configurable network list (including an undecodable SSID and one containing HTML), per-SSID passwords,
  a `link` flag; reproduces the attempt-scoped status, `wifi_scan()` returning None while an attempt is in flight, and
  realistic attempt durations (scaled).
- Fake motor: counts forward/backward half-steps and the released flag; `step_burst` sleeps `count * delay_us / motor_speed`.
- `udp_socket()` (client) returns an in-process fake that answers the DNS and NTP packets when `ntp_up` is set (the
  NTP reply echoes the request's transmit timestamp as its originate timestamp unless the test clears `ntp_echo`);
  `udp_socket(server=True)` is a real socket. A non-blocking `recvfrom` with nothing to read raises OSError (errno 11 on
  the ESP32, 35 on macOS): treat any OSError there as "no data yet".
- `is_ap_peer` returns a test-controlled flag (default: true while the AP is up).

## 4. Persistent data

JSON files are written atomically: write `<name>.tmp`, flush, `os.rename` over the target.

### 4.1 `settings.json`
```json
{
  "v": 1,
  "wifi": {"ssid": "", "password": ""},
  "pet": "",
  "tz": "", "tz_offset_min": 0,
  "pin_salt": "", "pin_hash": "",
  "sessions": [],
  "portion_size": 8,
  "schedule": {"on": true, "feeds": []},
  "motor": {"reverse": false, "step_delay_us": 1600, "antijam_on": false,
            "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30},
  "hw": {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 5, "deg_per_size": 90, "watchdog_s": 60},
  "notice": null
}
```
- `configured` := `wifi.ssid != ""` and `pin_hash != ""`.
- `schedule.feeds`: list of `{"t": 0..1439 (minutes after local midnight), "p": 1..5, "on": bool}`, max 6, unique `t`, sorted by `t`.
- `portion_size` 1..20. One portion turns the auger `portion_size * hw.deg_per_size` degrees (default 8 * 90 = 720).
- `motor.step_delay_us` 900..5000, default 1600 (an estimate of the pace the old firmware really stepped at, see the
  legacy import below and section 15); `antijam_every_deg` 15..720; `antijam_back_deg` 0..180 and `<= antijam_every_deg`
  (so total travel is at most 3x the forward travel); `cooldown_s` 0..600.
- `pet`: 1..24 characters after trimming. `tz`: 0..64 characters. `tz_offset_min`: -720..840.
- `wifi.ssid` 1..32 bytes; `wifi.password` "" (open network) or 8..63 characters.
- `sessions`: up to 16 hex tokens in least-recently-used order (section 8).
- Unknown keys are preserved on load; missing keys are filled from defaults.
- A corrupt or unreadable file is renamed to `settings.bad` and defaults are used. A file that parses but has a key of
  the wrong type keeps everything else: only that key falls back to its default, and the file is not set aside.
- Rule: whoever mutates `settings.data` calls `settings.save()` before returning to its caller (exception: the session
  LRU reorder, which is RAM-only until the next save). `save()` is synchronous; there is no concurrency inside it.

Legacy import (one time, when `settings.json` does not exist and the old `config.json` does):
1. `config.json` is parsed. If it has a `wifi` or `telegram` key, it is rewritten (atomically) without them **before**
   anything else is written: a reset between the two writes then repeats the import instead of leaving the secrets on
   flash. If that rewrite fails the import goes on (one printed line).
2. Copy `pins.*` -> `hw.*`, `stepper.step_delay_us` **+ 400** (`settings.LEGACY_STEP_US`: the old firmware's
   interpreted loop cost about 0.4 ms per half-step on top of its setting, 12288 half-steps took about 20 s at 1200; the
   HAL now sleeps exactly `step_delay_us`), `feed.feed_reverse` -> `motor.reverse`, `feed.cooldown_s`,
   `feed.antijam_every_deg`, `feed.antijam_back_deg` (clamped to every; `> 0` also sets `antijam_on`), and
   `portion_size = clamp(round(feed_degrees / 2 / 90), 1, 20)` (the old single feed becomes the default 2 portions).
   All values are clamped into the ranges above (the step delay after the addition); values that are not numbers,
   including `inf` and `nan`, are ignored.
3. `settings.json` is saved.
WiFi credentials are NOT imported: the feeder must go through setup so a PIN exists. A legacy file that cannot be
parsed is left alone and defaults are used.

### 4.2 `feedlog.bin` (ring of 200 fixed 16-byte records)
Record `<IIhBBBBH`: `seq` u32 (starts at 1, monotonic), `ts` u32 Unix seconds, `tz_offset_min` i16, `requested` u8
(portions asked, 1..5), `given_x10` u8 (portions given * 10), `source` u8, `status` u8, `crc` u16 (sum of the first
14 bytes & 0xFFFF, xor 0xA55A).
- `source`: 0 manual, 1 schedule, 2 test (shown as "Fed by hand").
- `status` (constants `feedlog.ST_*`):

  | Value | Constant | Meaning |
  |---|---|---|
  | 0 | `ST_OK` | given completely |
  | 1 | `ST_STOPPED` | the owner pressed Stop while it ran |
  | 2 | `ST_MISSED` | scheduled feed not given: the feeder was off, or did not know the time |
  | 3 | `ST_ERROR` | interrupted by an error or a reset; also the write-ahead value while a feed runs |
  | 4 | `ST_SKIP_STOP` | scheduled feed not given: the owner pressed Stop while it was queued |
  | 5 | `ST_SKIP_BUSY` | scheduled feed not given: the feeder stayed busy until the queue entry expired |
  | 6 | `ST_SKIP_CLOCK` | scheduled feed not given: the clock or the timezone offset jumped forward past it |

  `feedlog.is_missed(status)` is true for 2, 4, 5 and 6: one "missed" with four reasons, and the only
  test for "not given" anywhere in the firmware. The HTTP API sends all four as `st: 2` plus `why` (section 10.4).
- Slot = `(seq - 1) % 200`. On boot the file is read once into a 3200-byte RAM mirror; records with a bad crc are
  ignored; the highest `seq` wins. All reads are served from the mirror. A write updates the mirror and exactly one
  slot of the file in place (`r+b`; the file is created/extended as needed).
- A row is the tuple `(seq, ts, off, req, x10, src, st)`.
- `append(ts, off, req, x10, src, st) -> seq`
- `update(seq, x10, st) -> None` rewrites that slot in place (no-op if the slot no longer holds `seq`).
- `page(before_seq=None, limit=50) -> (rows, more)`, newest first (by seq).
- `since(ts, limit=30) -> rows`: the newest `limit` records with `ts >= ts`, in ascending seq order.
- `.count`, `.last_seq`, `.write_errors` (file writes that failed; the mirror is still updated). Read calls must not
  build tuples for non-matching records.

### 4.3 `alive.bin` and `boot.bin`
- `alive.bin`: 4 bytes: the scheduler's persisted watermark: `last_check_ts`, held below every occurrence that is
  still queued (where the present offset places it). Read and written only by `schedule.py` (section 6.4).
- `boot.bin`: 1 byte power-cycle counter (section 9).

## 5. Time

- Every stored or transmitted timestamp is Unix seconds UTC. Local time = `ts + tz_offset_min * 60`.
- `clock.ok` is false after a power-on until the time is set. At boot, if `hal.now()` is later than 2026-01-01
  (`MIN_VALID = 1767225600`) the RTC is trusted (`source = "rtc"`; it survives soft, watchdog and brown-out resets).
- `clock.source`: `"none" | "rtc" | "ntp" | "phone"`.
- NTP is a coroutine with no blocking `getaddrinfo`: send an A query for `pool.ntp.org` to `hal.dns_server()` over
  `hal.udp_socket()` (packet code shared with `dns.py`), poll for the reply with `asyncio.sleep_ms(50)` for up to 2 s,
  then do the 48-byte NTP exchange the same way (2 s). Any timeout or missing resolver is a failure.
  The request's transmit timestamp is 8 random bytes (`hal.random_bytes`), and a reply is accepted only if its
  originate timestamp (bytes 24..31) equals them; every other packet is a stray and the wait goes on. This stops a
  device on the LAN from setting the clock with a blind reply; somebody who can read the request still can (section 15).
  Schedule (driven by housekeeping, never while a feed is running): when the STA link comes up, then every 6 hours; on
  failure retry after 10 minutes; while `clock.ok` is false retry after 30 s, 60 s, then every 2 minutes.
- Phone time (`POST /api/time {now, tz, tz_offset_min}`), sent by the UI whenever it holds an accepted token and
  (a) the page loads, (b) the tab becomes visible again, or (c) a `GET /api/state` response has `clock_ok = false`;
  the setup wizard and the fallback screen also send it on load.
  - Validation (`clock.check_time`, then `tz`): `now` not an integer, earlier than `MIN_VALID` or later than
    `MAX_VALID` (2100-01-01, 4102444800); `tz_offset_min` outside -720..840; `tz` not a string of at most 64 characters
    -> 400 `{error:"invalid", field}`.
  - **Armed** := `schedule.on` is true and at least one feed has `on` true (`schedule.armed(settings.data)`, also
    reachable as `api.armed`; `hello.armed` reports it). Whoever sets
    an unknown clock decides when the scheduled feeds fire (a time just before a feed that was already given would
    repeat it), so:
  - Without a valid session the time is applied only while `clock.ok` is false **and the schedule is not armed**.
    When it is armed the answer is still 200 `{clock_ok: <current>, applied: false}` (no 401: the route stays public
    outside run mode) and nothing changes, the offset included. This holds in setup, fallback, the AP tail and recovery
    boots, and for the `now` of `POST /api/setup`.
  - With a valid session it is applied when `clock.ok` is false, or when there was no NTP success in the last 24 hours
    (including never since boot) and the difference exceeds 120 s.
  - Setup commit (section 13.1): completing setup is an owner act. If the clock is still not ok when the feeder has
    joined the WiFi with the new credentials, the `now` of that setup request plus the age of the pending setup is
    applied (`source = "phone"`); when the schedule is armed the notice below is set. The age is summed by
    `wifi.step()` from its per-step tick differences (like `offline_s`), never taken as one `ticks_diff` over the
    whole wait: on the ESP32 the tick counter wraps every 12.4 days, and a setup can stay pending for longer.
  - Timezone: when the request's `tz` equals the stored `tz` and the offset differs (DST), `tz_offset_min` is updated,
    saved, and the scheduler is told (`sched.offset_changed(old, new)`), but only for a request with a valid session or
    one whose `now` was just applied: a stranger on the feeder's own network cannot shift the schedule. A different
    `tz` only changes settings through `PUT /api/settings`.
  - Recovery boot (section 9): that boot never writes `settings.json`, so the phone time only sets the clock in RAM
    (same "armed" and 120 s rules); the offset and the notice are left alone until the setup commit.
- `clock.py` has its own civil-date math (`days_from_civil`, `civil_from_days`); it never relies on `time.localtime`.
- When the clock goes from not-ok to ok through the phone (a request, or the setup commit) while the schedule is armed,
  `settings.notice` is set to `"clock_reset"` (the Home info banner). `POST /api/notice/dismiss` clears it.
- Consequence for the UI: after a power cut without internet, a feeder with an armed schedule stays without a clock, and
  its scheduled feeds stay paused, until NTP works, a request with a session sends the time, or a setup commit does.

## 6. Feeding

### 6.1 Motion plan (`motor.py`, pure and unit tested)
- `STEPS_PER_REV = 4096` half-steps. `net_steps = portions * size * deg_per_size * 4096 // 360`.
- Dispense direction is `-1`, or `+1` when `motor.reverse` (same convention as the old firmware).
- Anti-jam (when `antijam_on` and `antijam_back_deg > 0`): after every `antijam_every_deg` of forward travel, except
  after the last segment, back off `antijam_back_deg` and re-advance the same amount. Net travel is unchanged.
- `plan(net_steps, every_steps, back_steps)` yields `(sign, count, is_progress)` segments (`sign` +1 forward / -1 back
  relative to the dispense direction; wiggle segments have `is_progress = False`).
- `total_steps(net_steps, every_steps, back_steps)` = forward + 2 * back per wiggle (for time estimates).
- `STEP_OVERHEAD_US = 150`: the time one half-step costs on top of `step_delay_us` (pin writes, the yield between
  bursts). One named constant, used for every time estimate (`sec_per_size`, the feeder's first ETA) and nowhere in the
  motion itself. It is an estimate, to be measured on the board with `tools/ondevice/motor_spin.py` (section 15).
- `sec_per_size(motor_cfg, deg_per_size) -> float`: seconds of motor time per unit of portion size:
  `total_steps(net_steps_for(1, 20, deg_per_size), every, back) / 20 * (step_delay_us + STEP_OVERHEAD_US) / 1e6`, i.e.
  the average over a size-20 portion, so the anti-jam wiggles of a real portion are counted. Exact with anti-jam off
  (default settings: 1024 * 1750 / 1e6 = 1.792); with anti-jam on it can read up to about 40 % high for small sizes
  with widely spaced wiggles. Display only.

### 6.2 Runner
- `async Motor.run(net_steps, on_progress=None) -> int` executes the plan in time-bounded bursts through `hal.step_burst`:
  `count = max(1, min(40, 10000 // step_delay_us))` half-steps (about 10 ms; 6 steps at the default 1600 us), then
  `await asyncio.sleep_ms(0)`. Every scheduling step of any other task waits one burst, which is why bursts are short.
- A stop request (`request_stop()`) is honoured between bursts. Coils are always released in `finally`.
- Returns the net forward steps done. `on_progress(done_net, total_net)` is called at most every 250 ms.
- Acceptance (on device): `POST /api/stop` is answered within 300 ms during a feed.

### 6.3 Feed service (`feeder.py`)
- States: `idle`, `feeding`, `cooldown`.
- `start(portions, source, size=None, sched_ts=0)` returns `None` on success or an error code: `"busy"` (a feed is
  running) or `"cooldown"` (source manual and test only; scheduled feeds ignore the cooldown).
  `size=None` uses `settings.portion_size`; the test feed passes the unsaved slider value.
- Write-ahead logging: when a feed starts, one record is appended with `status = 3`, `given_x10 = 0`; the same slot is
  updated in place each time another whole portion has been dispensed and on completion (final status ok / stopped /
  error, `given_x10 = round(requested * 10 * progress)`). A reset in the middle of a feed therefore leaves an honest row.
  `ts` = start time for manual and test; `ts = sched_ts` (the scheduled occurrence) for source schedule.
- After any feed ends, the cooldown (`motor.cooldown_s`) starts (it is counted from the end of the feed, not from
  its start).
- If the feed task cannot be created (out of memory), `start()` clears `busy` again and re-raises; the write-ahead row
  stays "interrupted, 0 given" and the cooldown of the previous feed keeps running. The scheduler retries a scheduled
  occurrence on its next tick.
- `stop()` requests a stop of the running feed (any source) and calls `on_stop` (wired to `sched.cancel_pending()`),
  so pressing Stop never lets a queued scheduled feed start right after.
- `status()` -> `{"state", "source" (int, 4.2), "portions", "pct" 0..100, "eta_s", "cooldown_s", "started", "sched_ts"}`.
  In idle and cooldown, `source`, `portions`, `started`, `sched_ts` describe the last feed since boot (0 if none).
  `cooldown_s` is the pause left from the last feed that ended, rounded up, whatever the state: while a scheduled feed
  runs inside the pause of an earlier feed it is > 0 with `state == "feeding"`. Clients use it only when the state is
  `"cooldown"`. Until progress has been measured, `eta_s` comes from the motion plan and `STEP_OVERHEAD_US`.
- Any exception in the motion task releases the coils, finalises the log row with status error and returns to idle.

### 6.4 Scheduler (`schedule.py`)
Pure function `due(feeds, last_check_ts, now_ts, offset_min)` -> list of `(occ_ts, t, p)` sorted by `occ_ts`, for enabled
feeds whose most recent occurrence `occ_ts <= now_ts` satisfies `occ_ts > last_check_ts`. At most one occurrence per feed time.

`last_check_ts` (the watermark: every occurrence at or before it has been dealt with) and the pending queue live on the
Scheduler object (a restarted task keeps them). The queue is RAM only. `alive.bin` is the persisted watermark; only
`schedule.py` reads or writes it.

The watermark exists to protect what was dealt with, and nothing is dealt with while the schedule is not armed
(section 5: off, or no enabled feed). The scheduler therefore remembers `_seen`: the watermark as it was on the last
tick with an armed schedule (at boot: the value step 1 starts from, since what happened before a reset is unknown;
RAM only). Whatever lies between `_seen` and the watermark was reached while no feed could fire.

The task loop runs every second and stamps `hal.ticks_ms()` on every iteration, also while `clock.ok` is false
(housekeeping feeds the watchdog only while that stamp is fresh, section 13). While `clock.ok`:
1. First time after the clock became ok: `last_check_ts` = the value of `alive.bin` if it exists and
   `saved - now <= 7200`, else `now`. The watermark never moves back at boot: a saved value up to 2 hours ahead of the
   clock is kept and waited out by step 2, exactly like a backward step while running (the clock restored after a reset
   may be behind; a DST fall-back puts the watermark an hour ahead on purpose). Accepted trade-off: feed times between
   `now` and such a saved watermark are neither given nor logged.
2. If `now < last_check_ts`: do nothing this tick, with two exceptions. `last_check_ts - now > 7200` (the clock was
   badly wrong): `last_check_ts = now`. Otherwise, if `_seen < last_check_ts`: `last_check_ts = max(now, _seen)`,
   written to `alive.bin` at once. That second case is a clock (or offset) that ran ahead while the schedule was not
   armed and has been put right: a wrong time from a phone without a session, which section 5 allows exactly then.
   Keeping the watermark there would skip, without a row, the feeds armed afterwards. The watermark never moves
   backwards otherwise: with an armed schedule `_seen` follows it tick by tick, so this is the old rule unchanged.
3. `for occ in due(...)`: if `schedule.on` is false -> ignore. Else if `now - occ_ts <= 120` -> add to the pending
   queue (once); else -> log it as not given (`x10 = 0`, `ts = occ_ts`, source 1) with the reason as the status:
   - 6 (`ST_SKIP_CLOCK`) when the clock or the offset jumped over it while the feeder was running: `offset_changed()`
     moved the watermark back since the previous tick (spring forward), or the wall clock moved at least 2 s more
     than the monotonic clock since the previous tick and the feed would have been in time without that step;
   - 2 (`ST_MISSED`) otherwise: the feeder was off, had no clock, or its loop stalled. The first tick after a boot
     always logs 2.
4. `last_check_ts = now`; if the schedule is armed on this tick, `_seen = now` as well.
5. Pending queue (used when the feeder is busy; its 10-minute bound is separate from the 120 s grace): for the oldest
   entry, re-check that `schedule.on` is true and that an enabled feed with that `t` still exists, otherwise drop it
   silently. If it has been waiting 10 minutes since `occ_ts`: log it as not given with status 5 (`ST_SKIP_BUSY`), or
   6 when a clock step of this tick is what made it that old. If the feeder is busy: wait. Otherwise persist
   `alive.bin` (step 6, covering this occurrence), then `feeder.start(p, 1, sched_ts=occ_ts)`; if the feeder refuses,
   the entry stays queued.
6. `alive.bin` is written: (a) immediately before a scheduled feed starts (step 5); (b) after any tick that logged a
   not-given row; (c) every 5 minutes; (d) by `resync()`, `offset_changed()` and `cancel_pending()`; never before
   step 1 has run. The value written is the watermark with two corrections:
   - it is never at or past an occurrence that is still queued (`occ_ts - 1` at most, the minimum over the whole
     queue, which can be out of order after an offset change or a clock step). After a reset such an occurrence is
     looked at again: fed if it is still within the grace, logged as missed (status 2) otherwise. It does not vanish;
   - it is never below an occurrence that was handed to the feeder: the write before a start is at least that
     `occ_ts` (also when the clock reads earlier, after a step back), and later writes of the same boot keep it there.

   Both corrections use the place of an occurrence **under the present offset**: for an entry that was queued, or an
   occurrence that was started, before an `offset_changed()`, that is `occ_ts` plus the shift (see there). The entry
   itself keeps its `occ_ts` (the queue's 10-minute bound, the log row and `sched_ts` use it).

   **An occurrence that was started is never started again after a reset.** Where the two corrections pull in
   opposite directions, this rule wins over "never skip".
   A write that fails (flash error) is printed, counted in `sched.alive_errors` and retried at the 5-minute pace;
   feeding goes on, but the guarantee across a reset is then gone until a write succeeds.

Known windows (accepted): `alive.bin` is written a few milliseconds before the feeder's write-ahead log row, so a
power cut exactly between the two loses that occurrence without a row. A later feed time that was logged as missed
while an older one is still queued is logged as missed once more after a reset (a duplicate row, never a second feed);
that includes the feed times a spring-forward jumped over while a feed was queued. After an offset change with a
feed queued and a reset before it starts, the queued feed time is dealt with where the new offset places it: after a
fall-back it is given when its local time comes round (an hour later), after a spring-forward it is logged as missed.

Other entry points
- Clock steps (NTP, phone time) and schedule saves do **not** touch `last_check_ts`. After a forward step `due()` fires
  what is at most 120 s old and logs the rest as not given (status 6 where the step is what made it late, step 3). After a backward step of at most 2 hours
  nothing fires until the clock has caught up with the watermark as it was when the schedule was last armed (step 2);
  a larger one re-arms every feed time (section 15).
- `offset_changed(old_min, new_min)` (DST arriving from the phone, or a setup commit in the same zone):
  `last_check_ts += (old_min - new_min) * 60`, keeping the watermark fixed in local time, and `alive.bin` is written;
  with rule 2 a fall-back cannot repeat a local feed time and a spring-forward turns skipped local times into normal
  `due()` results (too late ones are logged with status 6). The same shift is applied to `_seen`, to the newest
  occurrence started since boot, and to the place of every queue entry as step 6 sees it, so that what `alive.bin`
  holds is right under the new offset too: otherwise a reset while a feed is still queued would repeat the feeds of
  the last hour (fall-back) or lose the queued one without a row (spring-forward). Before the first tick
  (`last_check_ts` is still None: the clock was unknown after a power cut) the shift is applied to the value in
  `alive.bin`, if the file exists.
- `resync()`: `last_check_ts = _seen = now`, written to `alive.bin`; a no-op before the first tick. Called for an explicit
  timezone change: `PUT /api/settings` with another `tz` or `tz_offset_min`, and a setup commit with another `tz`.
- `cancel_pending()` (the owner pressed Stop): logs every queued occurrence as not given with status 4
  (`ST_SKIP_STOP`), empties the queue and writes `alive.bin` at once with a value that covers them, so a reset does
  not bring a cancelled feed back inside its grace.

## 7. WiFi and onboarding (`wifi.py`, `dns.py`)

Modes (exposed as `hello.mode`)
- `setup`: not configured, or the recovery flag is set (section 9). AP `PetFeeder-<ID>` (open) is up, captive DNS runs,
  no automatic STA attempts.
- `run`: configured; STA connecting or connected.
- `fallback`: configured but the STA link has been down for 120 s. The AP comes up (the portal shows the "can't
  connect" screen) while the feeder keeps trying the saved network.

STA policy (all retries are `wifi.py`'s; one `hal.sta_connect` is one attempt)
- `run`: attempt every 15 s while not connected; an attempt that ends or reaches 12 s is cancelled with `hal.sta_disconnect()`.
- `fallback`: one attempt every 60 s, cancelled after 10 s if not connected, regardless of client traffic (the AP glitches
  during an attempt). Attempts are suspended only while a WiFi re-pick is in progress: from a successful `POST /api/unlock`
  by an AP client until `POST /api/wifi/connect` reaches a terminal state, at most 5 minutes. `POST /api/wifi/retry` ends
  the suspension and forces one attempt (not if one started less than 15 s ago); with `{"force": false}` it only
  ends the suspension, and the next attempt comes at the 60 s pace (`wifi.retry(force)`). Every AP unlock counts as
  the start of a re-pick; the page sends the retry when the PIN was asked for something else (the clock, a feed by
  hand: section 11).
- Leaving `fallback`: when the link is back the mode is `run`; the AP is stopped 30 s later (5 minutes later if the link
  came back through `POST /api/wifi/connect`).
- The AP is never stopped while a feed is running. A shutdown countdown (of either length) that has less than 10 s
  left while `busy_check()` is true is set back to 10 s (`AP_FEED_MS`) on every step, so the AP, and with it the
  volatile tokens (section 8), outlive a running feed by at least 10 s. The feed may have been started over the
  AP ("Feed by hand", section 11): Stop has to stay in reach of that phone, and its session dies with the AP.
- A connect job (`POST /api/setup`, `POST /api/wifi/connect`) that starts while an AP shutdown countdown is running
  cancels the countdown, so the AP and the caller's volatile token survive the attempt. On success the 5-minute tail
  starts. After a failure the AP stays up to show the result until the saved network is connected again (30 s tail
  from then) or, with the router gone, fallback keeps it.
- Scan: on entering setup mode the feeder scans once **before** `hal.ap_start()` and keeps the result. `scan(fresh)`
  returns the kept result if it is younger than 5 minutes and `fresh` is false. A radio scan runs only if the last one is
  older than 10 s, no feed is running and no connect attempt is in flight (when the STA is not connected, `wifi.py` calls
  `hal.sta_disconnect()` first); otherwise, or when the driver returns None, the kept list is returned (possibly empty).
  Results are de-duplicated by SSID (strongest wins), sorted by signal, max 15.

Setup connect
- `POST /api/setup` validates all fields, keeps the body as the **pending setup** in RAM (replacing any previous one),
  starts counting its age (section 5) and schedules the attempt to start 1 s after the 202 has been
  written. `now` is applied at once only if `clock.ok` is false and the phone-time rule of section 5 allows it (a
  session, or no armed schedule); otherwise it waits for the commit.
  While a pending setup exists, `POST /api/setup` also accepts just `{ssid, password}` (retry with other credentials;
  the pet, timezone, PIN and `now` of the pending setup are kept, and its age goes on counting).
- Attempts are repeated inside a 30 s window. Result (`GET /api/wifi/status`, `hello.connect`): `connecting`;
  `connected` (+ `ip`); `wrong_password` as soon as two consecutive attempts end in wrong_password; `not_found` after two
  consecutive not_found; `failed` at the 30 s limit. `idle` before any attempt.
- On `connected` the firmware commits by itself, independent of any client poll (section 13.1): the clock if it is
  still unknown, wifi, pet, tz, tz_offset_min, PIN (new salt and hash, all sessions dropped), one settings save,
  recovery flag cleared, the scheduler told about a changed offset or zone, mode `run`. The AP is stopped 5 minutes
  later so the Done screen survives the channel change and a reopened portal.
- On `wrong_password`, `not_found` or `failed` the attempt is cancelled with `hal.sta_disconnect()`, the mode stays
  `setup`, nothing is written to flash.
- `POST /api/wifi/connect` (token; run or fallback, 409 `{error:"mode"}` in setup): same attempt logic. The new
  credentials replace the saved ones only on `connected`; on failure the saved network keeps being retried.
- `wifi.status()` (`GET /api/wifi/status`) describes, in this order: a running connect job (its `ssid`); the result of
  a failed job, until the next `POST /api/setup`, `POST /api/wifi/connect` or `POST /api/wifi/retry` (also if the feeder
  has meanwhile gone back to the saved network); otherwise the saved network and the feeder's own last attempt at it
  (`idle` only before any attempt, as on a fresh feeder).
- mDNS: hostname `petfeeder` -> `http://petfeeder.local/`. The Connecting and Done screens show it; Done also shows the IP.

Captive portal
- `dns.py`: UDP responder on `hal.DNS_PORT`, answers every A query with `hal.ap_ip()` while the AP is up.
- While the AP is up, a request **from an AP peer** (`req.via_ap`, i.e. `hal.is_ap_peer`) whose `Host` (lower-cased,
  `:port` removed) is not one of `{ap_ip, sta_ip, "petfeeder.local", "petfeeder"} + hal.local_hosts()` gets
  `302 Location: http://<ap_ip>/`, before routing and auth. Clients on the home WiFi are never Host-checked (the AP
  address is of no use to them), and there is no Host check at all while the AP is down.

**Access reset** (`settings.access_reset()`): clear `wifi`, `pin_salt`, `pin_hash`, `sessions`; delete `settings.bad` and
`settings.json.tmp` if present; keep pet, timezone, portion size, schedule, motor settings and the log. It is performed
only by `POST /api/wifi/reset` (authenticated), followed by a reboot into setup mode.

## 8. Auth (`auth.py`)

- PIN: exactly 4 digits. Stored as `sha256(salt + pin)` hex with a random 8-byte salt (hex).
- Lockout (RAM only, global): the 5th consecutive wrong PIN starts a 60 s lock. When the lock expires the counter is
  not cleared: each further wrong PIN locks again at once, and each lock without a correct PIN in between lasts twice
  as long as the one before (60, 120, 240 ... s) up to a cap of 3600 s. A correct PIN (an unlock, or the `current` of
  a PIN change) ends the series: the counter starts over and the next lock is a 60 s one. A reboot resets it as well. While
  locked, no PIN is looked at, the right one included. `lock_s()`, `hello.lock_s` and every `locked` answer give the
  real remaining seconds of the current lock. A lock that has run out is forgotten by housekeeping within a second
  (section 13), not only by the next request: its tick stamp must not get one counter period old (12.4 days on the
  ESP32), where it would read as a new lock. The same counter and lock apply to the `current` check of
  `POST /api/pin`. The lock affects only these two PIN checks, never other token-authenticated requests.
  (Guessing all 10000 PINs over the network takes more than a year this way. What is not covered: section 15.)
- Session token: 16 random bytes hex, issued by `/api/unlock`, sent as `Authorization: Bearer <token>`.
  - Up to 16 persisted tokens. A token that authenticates a request is moved to the end of the list in RAM; the order is
    written only when settings are saved for another reason. When full, the first (least recently used) one is dropped.
  - A token issued to an AP client is volatile: kept in RAM only, never written to `settings.sessions`, and it dies when
    the AP stops or on reboot. (The AP is not stopped during a feed, section 7.)
- Changing the PIN keeps the caller's token and drops all others.
- The Auth column of the table in section 10 is normative for which routes are public in which mode.
- No response ever contains `wifi.password`, `pin_salt`, `pin_hash`, `sessions` or `hw`.

## 9. Boot counter and recovery (`bootcount.py`)

`main.py` builds the HAL and calls `bootcount.bump(hal)` before importing the rest of the package (the write must
happen within 1.5 s of power-on).
- `bump(hal) -> int`: if `hal.reset_cause() == "power"` and `hal.now() < MIN_VALID` (RTC lost: a power-on, or an
  EN-pin reset, which the ESP32 cannot tell from the plug; a "power" boot with a still-valid clock, such as a
  brown-out after the time was set, is not counted) increment `boot.bin`, otherwise set it to 0. Returns the new
  count; when it reaches 3 it writes 0 and returns 3. The reset button and the CH340 auto-reset on every serial-port
  open are EN resets: three of them, each within about 6 s of the one before, start a recovery boot too.
- `clear(hal)`: called by `app` after 6 s of uptime; sets the counter to 0 (written only if non-zero).
- Count 3 = **recovery**: this boot runs in setup mode **without modifying settings.json** (a RAM flag overrides
  `configured`; no STA attempts are made; the LED acknowledges with 2 s of solid light). A `POST /api/setup` that
  connects commits the new WiFi and PIN as in first setup. If no HTTP request has been received for 10 minutes, the
  feeder reboots, which returns it to run mode with the old settings. A false trigger is therefore harmless.
  - A token saved before the recovery keeps working on the token routes; `POST /api/unlock` answers 409.
  - Time in a recovery boot: no STA, so no NTP. With an armed schedule the clock stays unknown, and scheduled feeds
    stay paused, until the setup commit or a request with an old session sets it (section 5); nothing of that is
    written to `settings.json` before the commit.
- `tools/espctl.py`: every session zeroes `boot.bin` before it ends (its own port opens must never add up).
  `espctl sync --reset` and `espctl reset` then restart the firmware with `machine.reset()` (not counted, clock kept)
  and report success only after the firmware's boot line (`petfeeder: boot count N, ...`, printed by `main.py`) came
  back; that text is a contract between `main.py` and `espctl.py`.

## 10. HTTP API

JSON in, JSON out. Errors: `{"error": "<code>", ...}` with a 4xx status. Routes marked token return 401
`{"error":"auth"}` without a valid token, in every mode. "AP up" = setup, fallback, or the tail after either.
`docs/firmware/API.md` is the client-facing reference of the same routes, with real exchanges.

Order of checks for every request: captive redirect (section 7), unknown path -> 404 `{error:"not_found"}`, known path
with another method -> 405 `{error:"method_not_allowed"}`, auth -> 401, then the route's own checks.

Bodies are validated strictly on **every** route that reads one: the body must be a JSON object (else 400
`{error:"invalid", field:"body"}`), a key the route does not know is refused by name (400 `{error:"invalid",
field:"<key>"}`), an integer must be a JSON integer (no float, string or bool) and a bool must be a bool.

| Method + path | Auth | Request | Response |
|---|---|---|---|
| `GET /` | public | | UI (gzip), `ETag`, `Cache-Control: no-cache` |
| `GET /api/hello` | public | | see 10.3 |
| `POST /api/unlock` | public | `{pin}` | `{token}` / 401 `{error:"wrong_pin", tries_left}` / 429 `{error:"locked", lock_s}` / 409 `{error:"mode"}` in setup / 400 `{error:"invalid", field}` (bad body, unknown key, `pin` not a string; not counted as a try) |
| `POST /api/time` | token; public in setup and fallback | `{now, tz, tz_offset_min}` | `{clock_ok, applied}` (section 5; without a session and with an armed schedule always `applied: false`) / 400 `{error:"invalid", field}` |
| `GET /api/wifi/scan[?fresh=1]` | token; public in setup | | `{networks:[{ssid, rssi, secure}]}` |
| `POST /api/setup` | public, setup only (else 409 `{error:"mode"}`) | `{ssid, password, pet, tz, tz_offset_min, pin, now}` or `{ssid, password}` when a pending setup exists | 202 `{}` / 400 `{error:"invalid", field}` |
| `POST /api/wifi/connect` | token | `{ssid, password}` | 202 `{}` / 400 `{error:"invalid", field}` / 409 `{error:"mode"}` in setup |
| `POST /api/wifi/retry` | token; public in fallback | none, or `{force?}` (bool, default true; section 7) | 202 `{}` / 400 `{error:"invalid", field}` |
| `GET /api/wifi/status` | token; public while the AP is up | | `{state, ssid, ip, host}` |
| `POST /api/wifi/reset` | token | | 200 `{}`, then access reset + reboot after 1 s |
| `GET /api/state` | token | | see 10.1 |
| `POST /api/feed` | token | `{portions}` 1..5 | 202 `{}` / 409 `{error:"busy"}` / 409 `{error:"cooldown", cooldown_s}` / 400 invalid |
| `POST /api/test-feed` | token | `{size}` 1..20 | same as feed (1 portion at `size`, source test) |
| `POST /api/stop` | token | | 200 `{}` |
| `GET /api/schedule` | token | | `{on, feeds:[{t,p,on}], max:6}` |
| `PUT /api/schedule` | token | `{on, feeds}` | 200 same shape / 400 `{error:"duplicate_time"|"too_many"|"invalid", index}` (`index: -1` for a wrong type of `on` or `feeds`, `index: 6` for `too_many`) / 400 `{error:"invalid", field}` for a bad body or an unknown top-level key |
| `GET /api/log?before=<seq>&limit=<n>` | token | | `{entries:[row], more}` newest first (rows: 10.4). `limit` outside 1..50, or a `before` that is not a positive integer of at most 9 digits -> 400 `{error:"invalid", field}` (refused, not clamped) |
| `GET /api/settings` | token | | see 10.2 |
| `PUT /api/settings` | token | partial `{pet?, tz?, tz_offset_min?, portion_size?, motor?:{...}}` | 200, same body as GET / 400 `{error:"invalid", field}` |
| `POST /api/settings/restore-motor` | token | | 200, same body as GET |
| `POST /api/pin` | token | `{current, new}` | 200 `{}` / 403 `{error:"wrong_pin", tries_left}` / 429 `{error:"locked", lock_s}` / 400 `{error:"invalid", field}` (`new` not 4 digits, `current` not a string, bad body, unknown key; checked before the PIN, so never a try) |
| `POST /api/notice/dismiss` | token | | 200 `{}` |

`PUT /api/settings` accepts only the listed keys (`motor`: only its six keys); any other key -> 400
`{error:"invalid", field}`. A change of `tz` or `tz_offset_min` through this route calls `sched.resync()`.
`/api/setup` field rules: ssid 1..32 bytes; password "" or 8..63 characters; pet and pin as in 4.1 and 8.
Unknown path -> 404 `{error:"not_found"}`; known path with another method -> 405.

### 10.1 `GET /api/state`
```json
{
  "now": 1796313600, "off": -300, "clock_ok": true, "pet": "Milo",
  "feed": {"state": "idle", "source": 0, "portions": 2, "pct": 0, "eta_s": 0, "cooldown_s": 0, "started": 0, "sched_ts": 0},
  "sched": {"on": true, "feeds": [[420, 2], [750, 2], [1110, 2]]},
  "today": [{"seq": 41, "ts": 1796295600, "off": -300, "req": 2, "x10": 20, "src": 1, "st": 0},
            {"seq": 42, "ts": 1796308200, "off": -300, "req": 2, "x10": 0, "src": 1, "st": 2, "why": 1}],
  "notice": null,
  "version": "2.0.0"
}
```
- `sched.feeds`: enabled feeds only, `[t, p]`, sorted. The UI derives "next feed", upcoming rows and planned portions.
- `today`: `log.since(local midnight, 30)` as rows (10.4); the UI sorts by `ts`. While the clock is not ok, `today`
  is `[]`.
- `feed`: `feeder.status()` (section 6.3). `cooldown_s` can be > 0 while `state` is `"feeding"`; it means "paused"
  only when `state` is `"cooldown"`.
- The UI polls every 2 s (every 1 s while `feed.state == "feeding"`), paused while the tab is hidden.

### 10.2 `GET /api/settings`
```json
{
  "pet": "Milo", "tz": "America/Guayaquil", "tz_offset_min": -300,
  "clock": {"ok": true, "now": 1796313600, "source": "ntp"},
  "portion_size": 8, "sec_per_size": 1.792,
  "motor": {"reverse": false, "step_delay_us": 1600, "antijam_on": false, "antijam_back_deg": 30,
            "antijam_every_deg": 45, "cooldown_s": 30},
  "wifi": {"ssid": "PERIQUITO", "ip": "192.168.1.223", "host": "petfeeder.local"},
  "version": "2.0.0", "id": "3F2A"
}
```
The UI shows `round(size * sec_per_size)` as "about N seconds of food". `sec_per_size` is not rounded by the firmware
(section 6.1 for what it is).

### 10.3 `GET /api/hello`
```json
{
  "mode": "run", "pet": "Milo", "authed": false, "lock_s": 0, "clock_ok": true, "armed": true,
  "ap_ssid": "PetFeeder-3F2A", "wifi_ssid": "PERIQUITO", "offline_s": null, "via_ap": false,
  "connect": null, "host": "petfeeder.local", "version": "2.0.0", "id": "3F2A"
}
```
- `authed`: whether the bearer token sent with this request is valid. `lock_s`: seconds of PIN lock remaining (0 = none;
  up to 3600, section 8).
- `clock_ok`: false means scheduled feeds are paused. With an armed schedule it only becomes true through NTP, a
  `POST /api/time` with a session, or a setup commit (section 5).
- `armed`: the schedule is armed (section 5). The screens that have no state yet (fallback, PIN) say "the schedule
  is still running" only while `armed` and `clock_ok` are both true.
- `pet`: "" when never set. `wifi_ssid`: the saved network, "" when none.
- `offline_s`: seconds since the STA link was lost (monotonic), null when the link is up or was never needed (setup).
- `via_ap`: this request came through the feeder's AP.
- `connect`: only for AP clients: the last connect attempt `{state, ssid, ip}` (setup or re-pick), kept until the AP stops
  or a new attempt starts; null otherwise.

### 10.4 Log rows (`GET /api/log` entries and `state.today`)
`{"seq", "ts", "off", "req", "x10", "src", "st"}` from the record of section 4.2, with one translation: the four
"not given" statuses (2, 4, 5, 6) are all sent as `"st": 2`, and only those rows carry one more key, `"why"`:

| `why` | On-flash status | Meaning |
|---|---|---|
| 0 | 2 | the feeder was off, or did not know the time |
| 1 | 4 | Stop was pressed while the feed was waiting for the feeder to become free |
| 2 | 5 | the feeder stayed busy for 10 minutes |
| 3 | 6 | the clock or the timezone offset jumped forward past it |

(`why = 0` for status 2, `status - 3` otherwise.) Rows with `st` 0, 1 or 3 have no `why` key.

## 11. UI (web/src)

Single page, vanilla JS, hash routes, no dependencies, system fonts, icons inlined (Lucide 0.460 paths, only the ones
used). Visual source of truth: `docs/design/tokens.json`, `docs/design/src/components.css`, `docs/design/src/app.css`,
and the screens/states/copy in `docs/design/src/gen.py`.

Rules
- Device-supplied strings (SSIDs, pet name) are inserted with `textContent` / `value`, never `innerHTML`.
- The token lives in `localStorage` under one key; every storage access is wrapped in try/catch and falls back to an
  in-memory variable (captive-portal sheets may forbid storage).
- Boot: `GET /api/hello`, then, in this order:
  1. `connect.state == "connected"` -> Done screen. `connect.state` is a failure -> wizard WiFi step with the matching
     error (fields are retyped after a reload). `connect.state == "connecting"` -> Connecting screen.
  2. `mode == "setup"` -> wizard (pet name prefilled from `hello.pet`). Sends `POST /api/time`.
  3. `mode == "fallback"` and `via_ap` -> fallback screen (below). Sends `POST /api/time`; while `hello.clock_ok` is
     false the screen is drawn only once that request has been answered, so it knows whether the clock was taken.
  4. otherwise PIN screen unless `authed`; once authed: `POST /api/time`, then the tabs.
- A 401 on any route but `POST /api/unlock` and `POST /api/time` means the session is gone (PIN changed elsewhere,
  access reset, a volatile token whose AP stopped): the stored token is dropped and the page starts again from Boot.
- Fallback screen (a configured feeder that cannot reach its WiFi, seen on its own network). Three actions, in this
  order: "Choose WiFi again" (filled, the screen's one primary button), "Try <ssid> again" (outline), "Feed <pet> by
  hand" (text button with the `hand` icon; see "Feed by hand" below).
  - With an armed schedule the `POST /api/time` of Boot is answered `applied: false` (section 5), so the time is
    sent **again right after every successful unlock** on this screen. While `hello.clock_ok` is false the screen
    does not claim that the schedule keeps running: the scheduled feeds are paused until the PIN has been entered
    (or the internet is back), and an info notice "Schedule paused" offers "Enter PIN". Nor does it claim so while
    `hello.armed` is false (no feed time, or the schedule is switched off).
  - It polls `GET /api/hello` every 3 s, whichever button was used or none. `mode == "run"` -> Done screen with
    `hello.wifi_ssid`; `GET /api/wifi/status` is read once for the IP and used only if it says `connected` (after a
    failed re-pick it still describes that attempt, section 7; the IP line is then left out). `mode == "setup"` ->
    Boot. Still `fallback`: `authed` is taken over (does this page still have a session?), and a changed `clock_ok`
    redraws the screen, so the "Schedule paused" notice goes or comes back.
  - "Try <ssid> again": `POST /api/wifi/retry` without a body. The button is busy for 15 s; "Still can't connect to
    <ssid>." is said only when the feeder itself answered `fallback` at the end of them.
  - "Enter PIN" (in the "Schedule paused" notice): PIN screen with the lead "To set the feeder's clock and restart
    <pet>'s schedule."; after the unlock the time, then `POST /api/wifi/retry` without a body (the unlock suspended
    the feeder's tries, section 7, and no WiFi is being chosen), then the fallback screen again.
  - "Choose WiFi again": always the PIN first, also on a phone that has a session (anyone near the feeder can join
    its open network, and the unlock is what suspends the feeder's own tries, section 7). Then the time, the WiFi
    step and Connecting, without the step counter. A failed re-pick returns to the fallback screen with the reason.
  - A PIN screen opened from this screen has a Back to it. An unlock there does not replace a stored token that the
    feeder still accepts (`hello.authed`): the new one is volatile (section 8), and the phone must not be asked for
    the PIN again once it is back on the home WiFi.
- PIN lock: the waiting time shown comes from `lock_s` (60 s the first time, then 120, 240 ... up to 3600 s, section 8),
  both in the countdown and in the text; nothing says "one minute".
- Log and Home rows with `st == 2` (not given) say why, from `why` (10.4): 0 the feeder was off or had no clock, 1 Stop
  was pressed while it waited, 2 the feeder was busy with another feed, 3 the clock or the timezone changed past it.
- Connecting: poll `GET /api/wifi/status` every 2 s with a 4 s timeout; failed polls are not errors. After 45 s without
  a terminal state show: "Join PetFeeder-XXXX again, or if your phone is back on your home WiFi open petfeeder.local".
  An answered state `idle` is never given while an attempt runs or after one ended: the feeder restarted and forgot
  the attempt -> Boot.
- When the Done screen is shown to an AP client the "Open PetFeeder" button is not rendered; the screen is terminal there.
- Reset WiFi: after the dialog and a successful `POST /api/wifi/reset` the stored token is dropped and the screen "The
  feeder is switching to setup mode" is shown. It has no button. It names `http://192.168.4.1/` and polls
  `GET /api/hello` every 3 s without showing failures: an answer with `mode == "setup"` opens the wizard; an answer
  in another mode more than 20 s after the reset -> Boot.
- "Can't reach the feeder": two consecutive failed polls show the banner, keep the last data ("as of <time>") and disable actions.
  The fallback screen does the same with its `GET /api/hello` polls: after two without an answer it shows the note
  of direct Home ("If your home WiFi is back, the feeder has switched this network off...") and switches its three
  buttons off until hello answers again.
- A request without an answer is unknown, never "failed": it may have arrived. After a `PUT /api/schedule` without
  an answer the schedule is read again (spinner meanwhile); nothing is said if the change is there, otherwise
  "Couldn't save the change. The feeder didn't answer." with "Try again", which applies the change to the schedule
  as it is then. After a `POST /api/feed` or `/api/test-feed` without an answer a state poll comes first;
  "Couldn't start the feed. The feeder didn't answer." is said only if no feed is running or has run since the tap.
- The feed-ended message ("<pet> got N portions", "Stopped. <pet> got about x of N portions.", "The feed stopped
  because of a problem. ...") is written from the feed's own log row in `state.today`. Without that row nothing is
  said.
- "The schedule is still running" / "keeps running" / "Scheduled feeds still run on their own" (fallback screen, PIN
  lock note, Home's unreachable banner) are said only when a scheduled feed can really fire: `armed` and `clock_ok`
  from hello, or `clock_ok` and `sched.on` with at least one feed from the last state.
- A tap that was aimed at something else must not act (the second tap of a double tap lands about 0.3 s after the
  first, on whatever is under the finger by then):
  - `fresh(fn)`: a handler that ignores taps for the first 600 ms after it was made. Used for the confirming button
    of every dialog (on short screens it opens over the row that was tapped: Reset WiFi, Restore defaults), for Back
    on a PIN screen (it sits where the fallback screen's last button was), and for Stop in the two cases below.
  - Stop is otherwise never held back. The two exceptions: it has just replaced this page's own busy Feed (or Test)
    button, and the first draw of direct Home (below). A feed this page did not just start (scheduled, another
    phone) can be stopped the moment Stop shows.
  - Feed (and Test) stay switched off for 1 s after Stop turned into them, and Feed for 1 s after the first state of
    direct Home is drawn (`S.held`).
- "Feed by hand" (fallback screen -> **direct Home**: only Home, on the feeder's own network, while the home WiFi is
  down). Feeding needs no WiFi, only the PIN.
  - Label: "Feed <pet> by hand"; without a pet name, or with one longer than 12 characters, "Feed by hand". Home's
    "Feed <pet> now" follows the same rule (one helper, `feedLabel`).
  - The PIN is asked only when `hello.authed` is false: PIN screen with the lead "To feed <pet> from this phone.",
    Back to the fallback screen, the lock note and "I forgot the PIN" as elsewhere. A session the page already has
    is used as it is: one from "Enter PIN", from a re-pick, from an earlier feed by hand, or the token this phone
    got on the home WiFi.
  - On the way in: `POST /api/time` with the session, and its answer is awaited (this also restarts a schedule
    that a lost clock had paused). After a PIN entered for it the page then sends `POST /api/wifi/retry
    {"force": false}` (the unlock suspended the feeder's tries, section 7; an attempt forced now would disturb the
    network the owner is about to feed over); with a session it already had, it sends no retry at all. Then direct
    Home.
  - Direct Home is Home's own code (`homeScreen()`, no second copy of the feed logic): headline, portion dots,
    Today, feed panel, Stop, the pause after a feed and every message are Home's. What differs: no tab bar; the top
    bar is Back + "Feed by hand" (the headline stays the screen's `h1`); an info callout directly under the top bar,
    "Connected straight to the feeder" / "Your home WiFi is down. You can feed <pet> and stop a feed from here.
    Everything else comes back with the WiFi."; no "Open schedule" link; no "The clock was reset by a power cut"
    notice (`state.notice` stays set on the feeder for the real Home); the feed panel is pinned 12 px above the
    bottom edge instead of above the tabs. Hash routes are ignored while it is open: whatever the address says,
    the screen is Home, and it has no way into Schedule, Log or Settings.
  - The feed panel comes up where the "Feed by hand" button was, hence the two tap rules above.
  - It polls `GET /api/state` as Home does, and `GET /api/hello` every 3 s. While hello says `fallback` nothing
    changes. Once it says `run` (the feeder is on the home WiFi again and will switch this network off):
    `GET /api/wifi/status` is read once for the IP, and the callout says "Your home WiFi is back. You can still
    stop this feed from here. When it's done, switch your phone back to <ssid>." The screen stays as long as
    `feed.state` is `"feeding"` or a Feed tap is still being answered, because Stop exists on this screen only
    (the firmware keeps the AP up for it, section 7). The first state poll begun after that hello answer that
    shows no running feed leads to the Done screen; a feed-ended message that is on screen at that moment is
    repeated there.
  - Back leads to the fallback screen. It is switched off while a feed runs (Stop exists on this screen only), and
    allowed again if the feeder is unreachable.
  - "Can't reach the feeder" has its own text here: "If your home WiFi is back, the feeder has switched this
    network off. Switch your phone back to <ssid> and open petfeeder.local. If not, check that the feeder is plugged
    in and that your phone is still on PetFeeder-XXXX." A 401 leads to Boot, as everywhere.
- Short screens: with a viewport up to 600 px high the Home feed panel is not pinned (`position: static`); it is the
  last thing on the page. Direct Home follows the same rule.
- Every change of route, and the entry into direct Home, puts the focus on the new screen's `h1` without scrolling,
  unless the screen has placed the focus itself.

Deviations from the design file agreed in this spec (the design source is updated to match)
- Advanced: step delay range is 900 to 5000. Anti-jam copy: "Short back-and-forth moves while feeding, to shake loose
  stuck kibble". When anti-jam is on, two more fields: "Back off (degrees)" and "Every (degrees of travel)". One more
  field: "Pause between feeds (seconds)".
- Timezone is display-only ("Taken from your phone"); Pet and time shows a "Use this phone's timezone" action when the
  phone's zone differs from the stored one. Clock line: "set from the internet" (ntp), "set from your phone" (phone),
  "kept since the last restart" (rtc), "not set yet" (none).
- Fallback: "Choose WiFi again" asks for the PIN first, then shows only the WiFi step and Connecting; a failed
  re-pick returns to the fallback screen with the reason. The screen follows `GET /api/hello`, not `wifi/status`,
  and shows the Done screen as soon as the feeder is back on its WiFi, whichever button was used or none (rules
  above). The callout shows "Offline since <phone time - offline_s>".
- Fallback: a third action, "Feed <pet> by hand" (confirmed by Ren, 2026-12-03), opens Home without the tabs on the
  feeder's own network: the "Feed by hand" rule above. In the design file: Setup, "WiFi lost (fallback)" and Home,
  "Feed by hand (direct Home)".
- Fallback after a power cut: the "Schedule paused" notice with "Enter PIN", and the schedule sentence only while a
  scheduled feed can really fire (rules above).
- Reset WiFi screen ("The feeder is switching to setup mode"): no button; it names `http://192.168.4.1/` and opens
  the setup steps by itself.
- PIN lock notice: "The PIN is locked. Each new lock lasts longer than the last." No fixed time is named.
- Missed rows carry one of four second lines: "The feeder was off", "Skipped · you pressed Stop", "Skipped · another
  feed was running", "Skipped · the clock changed" (10.4).
- Connecting also shows "If this page closes, join <ssid> and open petfeeder.local".
- Networks with `secure: false` show no lock and skip the password step.
- Portion size: while `feed.state == "cooldown"` the Test button is disabled, reads "Ready in m:ss" with the same footnote
  as Home. The screen polls `GET /api/state` while open. "Test done at size N" names a size only for a test this
  page load started; otherwise "Test done".
- Short screens (viewport up to 600 px high): the Home feed panel is not pinned, it is the last thing on the page.
- A log entry with status 3 is rendered like "stopped early" with second line "Stopped by a problem".
- Scheduled feed rows use `sched_ts` for their time ("6:30 PM feed"), even if the motor started later.
- Forgot-PIN copy: "Unplug the feeder, plug it back in and wait about 2 seconds. Do this 3 times in a row." Recovery keeps
  the old WiFi and PIN until the new setup succeeds.
- Reset WiFi dialog and recovery: the wizard is prefilled with the pet name; the PIN is always chosen again.

## 12. Status LED (`led.py`)

Codes: `SETUP = 0` slow double blink, `CONNECTING = 1` 5 Hz, `READY = 2` 100 ms blip every 3 s, `FEEDING = 3` solid,
`ERROR = 4` 10 Hz (fallback), `ACK = 5` solid (recovery acknowledged, first 2 s).
`led.pick(wifi_mode, sta_up, feeding) -> code` with priority FEEDING > ERROR (fallback) > SETUP > CONNECTING (run, link down) > READY.
Housekeeping calls it once per second and calls `hal.led_pattern(code)` on change.

## 13. Wiring and supervision (`app.py`)

`main.py` (device) / `sim.py`: `hal = HAL(...)`; `n = bootcount.bump(hal)`; `ctx = app.build(hal, n)`; `asyncio.run(app.main(ctx))`.

`build(hal, boot_count) -> ctx`: no module-level singletons. `ctx` has attributes `hal, settings, clock, log, motor,
feeder, sched, wifi, auth, api, recovery (bool)`. Wiring: `clock.on_offset_change = sched.offset_changed`,
`feeder.on_stop = sched.cancel_pending`, `wifi.busy_check = feeder.busy`, `wifi.on_commit = the setup commit`,
`wifi.on_ap_down = auth.drop_volatile`.

Tasks started by `main(ctx)`: wifi manager, HTTP server, captive DNS, scheduler, housekeeping. A task that dies with an
exception is logged (`print`) and restarted after 2 s; the motor is released first.

Housekeeping (once per second)
- `hal.wdt_feed()` only if the scheduler's stamp is less than 30 s old. The watchdog is started 5 s after boot with
  `hw.watchdog_s * 1000` (so a serial Ctrl-C during a deploy lands before it is armed); `watchdog_s = 0` disables it.
- `bootcount.clear(hal)` once, 6 s after boot.
- NTP per section 5 (`clock.ntp_due(edge)`: `wifi.sta_up` rising, then the timers; skipped while `feeder.busy`, the
  trigger stays latched).
- LED per section 12. `gc.collect()`. `auth.lock_s()`, which forgets a PIN lock that has run out (section 8).
- Recovery timeout: reboot after 10 minutes without an HTTP request while the recovery flag is set.
- Drops volatile tokens when the AP goes down.

### 13.1 Service interfaces (normative)

```
Settings(hal)
  .data: dict                         # schema 4.1
  load() -> None                      # file, legacy import or defaults; never raises
  save() -> None                      # synchronous, atomic
  .configured: bool                   # property
  apply(patch) -> None | str          # PUT /api/settings body; on success mutates + saves; else the offending field
  set_schedule(on, feeds) -> None | (code, index)   # validates, sorts, saves
  restore_motor() -> None             # motor block back to defaults, saves
  access_reset() -> None              # section 7, saves
  module level: validate_pet(s) -> str | None (clean value), validate_pin(s) -> bool,
                validate_wifi(ssid, password) -> None | field, MIN_VALID, MAX_FEEDS, LEGACY_STEP_US (4.1)

Clock(hal, settings)
  .ok: bool   .source: str   .last_ntp_ticks: int | None
  now() -> int                        # hal.now()
  set(unix, source) -> None
  phone_time(now, tz, off, authed) -> bool          # section 5; returns applied. The "armed" rule for requests
                                                    # without a session is enforced by its caller (api.py)
  ntp_due(sta_up_edge: bool) -> bool                # should housekeeping start ntp_sync() now (section 5 timers)
  async ntp_sync() -> bool
  local(ts=None) -> (y, mo, d, h, mi, s)
  day_start(ts=None) -> int           # UTC timestamp of the local midnight at or before ts
  .on_offset_change = None            # callable(old_min, new_min), wired to sched.offset_changed
  module level: days_from_civil(y, m, d), civil_from_days(n), check_time(now, off) -> None | field, MAX_VALID

FeedLog(hal)                          # section 4.2
  load(), append(...), update(seq, x10, st), page(before_seq, limit), since(ts, limit), .count, .last_seq,
  .write_errors
  module level: ST_OK, ST_STOPPED, ST_MISSED, ST_ERROR, ST_SKIP_STOP, ST_SKIP_BUSY, ST_SKIP_CLOCK, is_missed(status)

Motor(hal, settings)
  async run(net_steps, on_progress=None) -> int     request_stop()     .running: bool
  module level: plan(), total_steps(), net_steps_for(portions, size, deg_per_size), wiggle_steps(motor_cfg),
                sec_per_size(motor_cfg, deg_per_size), STEPS_PER_REV, STEP_OVERHEAD_US (6.1)

Feeder(hal, settings, clock, log, motor)
  start(portions, source, size=None, sched_ts=0) -> None | "busy" | "cooldown"    # raises if the task cannot be
                                                                                  # created (busy is cleared first)
  stop() -> bool                      # True if a feed was running
  status() -> dict     .busy: bool    .on_stop = None

Scheduler(hal, settings, clock, feeder, log)
  async run()     resync()     offset_changed(old_min, new_min)     cancel_pending()
  .stamp: int (ticks of the last loop iteration)     .last_check_ts: int | None     .pending: list of (occ_ts, t, p)
  .alive_errors: int (alive.bin writes that failed)
  module level: due(feeds, last_check_ts, now_ts, offset_min)
                armed(settings_data) -> bool   # schedule.on and at least one enabled feed (section 5)

Wifi(hal, settings, recovery=False)
  .mode: "setup" | "run" | "fallback"   .ap_up: bool   .sta_up: bool   .recovery: bool
  .ap_ssid: str ("PetFeeder-<ID>")      .connect_result: {"state", "ssid", "ip"} | None   (hello.connect)
  async run()
  scan(fresh=False) -> list[(ssid, rssi, secure)]
  begin_setup(pending: dict) -> None           # setup mode; pending holds the validated POST /api/setup body
                                               # (or just {ssid, password} to retry the pending one)
  begin_connect(ssid, password) -> None        # run / fallback re-pick
  has_pending() -> bool
  retry(force=True) -> None                    # ends a suspension; force: one attempt now (section 7)
  suspend_retries() -> None                    # AP-client unlock in fallback (max 5 minutes)
  status() -> {"state", "ssid", "ip", "host"}
  offline_s() -> int | None
  touch() -> None                              # called by api for every HTTP request (recovery timeout)
  idle_s() -> int                              # seconds since the last touch()
  .busy_check = None                           # callable() -> bool, wired to feeder.busy (no scans during a feed;
                                               # the AP is not stopped during one, section 7)
  .on_commit = None                            # callable(pending): app commits the settings and the PIN;
                                               # pending["age_s"] = seconds since that setup request arrived
  .on_ap_down = None                           # callable(): app drops volatile tokens

Auth(hal, settings)
  check(token) -> bool
  unlock(pin, volatile=False) -> (token, None) | (None, ("wrong_pin", tries_left)) | (None, ("locked", lock_s))
  change_pin(current, new, keep_token) -> None | ("wrong_pin", tries_left) | ("locked", lock_s) | ("invalid", "new")
  set_pin(pin) -> None                # new salt + hash, drops every session, saves settings
  lock_s() -> int                     # real seconds left of the current lock (60, 120, 240 ... 3600 s long)
  drop_volatile() -> None

httpd.serve(hal, dispatch) -> coroutine
  Request: .method .path (no query) .query (dict, at most 8 pairs) .host (lower, no port) .token (str | None)
           .ctype .body (bytes) .authed (set by Api.dispatch)
           .via_ap (bool) .inm (If-None-Match or None) .json() -> dict (raises ValueError)
  dispatch(req) -> (status, payload, headers | None)
           payload: dict/list -> JSON; None -> empty body; ("file", path, etag) -> gzip UI file
  httpd answers 400/405/413/415/431 itself and never raises to the caller.

Api(ctx)
  dispatch(req)                       # captive redirect, auth, routing, handlers
  add_route(method, path, handler, auth)       # auth: "public" | "token" | a callable(ctx) -> bool meaning public-now
                                               # handler(req) -> (status, payload) or (status, payload, headers)
  module level: armed                          # schedule.armed, imported here for app.py

dns.serve(hal, wifi) -> coroutine     # answers only while wifi.ap_up
dns.build_query(name, qid) / dns.parse_a_reply(buf, qid) -> ip | None     # used by clock.ntp_sync
```

Setup commit (`on_commit`, defined in `app.py`), in this order:
1. If `clock.ok` is false and the pending setup has `now`: `clock.set(now + age_s, "phone")`, where `age_s` is the
   age of the pending setup as `wifi.py` counted it (section 5; right after any number of days); if the schedule is
   armed, `notice = "clock_reset"`. A clock that is already known is never moved here.
2. Set `settings.data` wifi, pet, tz, tz_offset_min from the pending setup, then `auth.set_pin(pin)` (which does the
   one save, the notice included); clear the recovery flag.
3. Tell the scheduler what the commit did to the feed times: another `tz` name -> `sched.resync()`; the same name with
   another offset (DST passed while the feeder was off or in recovery) -> `sched.offset_changed(old, new)`, so a feed
   already given under the old offset is not repeated and one that the change jumped over is logged.

## 14. Testing

- Unit tests (MicroPython unix port, `tests/unit`): settings validation / legacy import / corruption; clock math, phone
  time rules, NTP with fake sockets; feed log ring, crc, torn slot, update; motion plan; feeder state machine incl.
  write-ahead rows; scheduler due / missed / DST fall-back and spring-forward / backward clock steps / reset mid-feed does
  not re-fire / two boots within 5 minutes produce one missed row / pending queue rules; auth lockout and LRU; HTTP
  parsing limits (idle socket closed at the deadline, 3000 bytes without a newline -> 431, 5th connection closed);
  wifi manager transitions (two-strike wrong password, stale status, fallback retries under continuous requests,
  scan during an attempt); boot counter (recovery leaves settings.json byte-identical). What depends on the tick
  counter wrapping (the age of a pending setup, an expired PIN lock) runs on `api_kit.WrapHAL`, the simulator HAL
  with the 30-bit counter of the ESP32.
  Every run uses its own scratch directory (`/tmp/petfeeder-test-<random>/`, removed at the end) and its own block of
  ports, both from `tests/unit/tmp_kit.py`, so two runs at the same time do not disturb each other.
- API e2e (`tests/e2e/test_api.py`): the real firmware in the simulator with a test-controlled clock; full setup flow,
  unlock and the escalating lockout, feed/stop/cooldown, schedule firing and missed feeds with their reason,
  power-off simulation (restart on the same data dir), a reset in the middle of a scheduled feed (not fed again, the
  next day's occurrence fires), Stop cancelling a queued scheduled feed, phone time with and without a session after
  a power cut in fallback and in recovery, triple power-cycle recovery, log paging, settings validation, access
  reset. One simulator per test class on the next free port of 18300-18399; a port that already answers is refused;
  the simulator and its data dir are removed by a class cleanup, also when the class setup failed. Waiting for the
  scheduler or the housekeeping loop is a poll of `GET /sim/ticks`, not a sleep.
- Deploy tool (`tests/tools/test_espctl.py`): `tools/espctl.py` against an emulated raw REPL over pipes: `boot.bin`
  zeroed before the restart, success only after the firmware's boot line, a silent or crashing board and a wedged
  serial adapter are exit 1.
- UI e2e (`tests/e2e/ui`): headless Chrome over CDP against the simulator: setup wizard, PIN, feed now + stop, schedule
  add/remove/undo, log, settings, fallback and feed by hand, double taps (scenario 16: real taps at one point, on
  short screens too); screenshots for visual comparison with the design. A scenario that presses a button guarded by
  `fresh()` (section 11) waits `w.read()` first, as a person would.
- On-device checks in `tools/ondevice/` (need the board): motor spin, heap budget, stop latency, wrong password is
  reported within 30 s and the correct one then connects, power-on to `boot.bin` written < 1.5 s.

Simulator surface (`sim/sim.py`)
- `micropython sim/sim.py --port 8080 --data-dir <dir> [--reset-cause power|soft|wdt] [--motor-speed N] [--rtc-lost]`
- `POST /sim/time {advance_s}`: shifts `now()` and `ticks_ms()` together (no `clock.set()`).
- `POST /sim/wifi {networks?, passwords?, link?, ntp?, via_ap?}`: fake radio and fake NTP control.
- `GET /sim/motor` -> `{fwd, back, released}`.
- `GET /sim/ticks` -> `{sched, house}`: iterations of the scheduler loop and of the housekeeping loop since the process
  started. A test that has just moved the time waits for the count to grow instead of sleeping.
- `hal.reboot()` exits the process with code 75; `sim/run.sh` and the test harness restart it on the same data dir.
  Killing and restarting the process is also how power-off and the triple power-cycle are simulated.

## 15. Known limitations / to verify on the board

Nothing in this document has run on the ESP32 yet. Open, in the order of the safety priorities:

Not built (accepted for now)
- **No guard against a large backward clock step.** A step back of more than 2 hours moves the watermark back
  (6.4 step 2) and re-arms every feed time. NTP replies must echo a random nonce, which stops blind spoofing, but
  somebody who can read the request, or a session that sends a wrong phone time, can still repeat a feed.
- **Clock after an unclean reset.** After a watchdog, panic or brown-out reset the ESP32 restores RC-oscillator time,
  which can be minutes off until NTP corrects it. Clock ahead: a feed time it has already passed is logged as missed
  and not given (a real skip, but a logged one). Clock behind: nothing is fed twice (6.4 step 1).
- **Brown-out boots are counted before the first time sync.** Between a power-on and the first NTP or phone time the
  RTC reads year 2000, so two supply sags in a row in that window make the third boot a recovery boot (10 minutes
  without the saved WiFi; scheduled feeds wait). It heals itself; RTC memory could tell the two apart.
- **The setup, fallback and tail AP is open.** The home WiFi password, the PIN and the session token cross the air in
  clear text while a phone uses the feeder's own network; anyone in radio range can read them. A per-device WPA2 key
  needs a label on the device.
- **AP subnet 192.168.4.x clashes with home LANs that use it** (eero's default). While the AP is up, home-WiFi clients
  are then taken for AP clients (temporary tokens, the Done screen) and the feeder may ask its own captive DNS for
  the NTP server. It ends when the AP stops; the fix is another AP subnet.
- **PIN lock:** one wrong PIN per hour from anybody on the network keeps new unlocks and PIN changes locked (issued
  tokens keep working; the triple power-cycle is the way out). The series is RAM only: a restart gives five tries again.
- **One long `%XX` query pair** still makes a large short-lived allocation while the request line is parsed.
- **A wrong time taken without a session, with the schedule switched on before the clock is put right.** While the
  schedule is not armed anybody on the feeder's open network may set an unknown clock (section 5). If that clock is
  up to 2 hours ahead and the schedule is then armed *before* a session corrects the time, the tick in between has
  seen an armed schedule, the watermark stays where the wrong clock put it (6.4 step 2), and feed times up to that
  point are neither given nor logged. The page cannot produce this order (every way into it with a session
  sends the time first, and only then is there a schedule screen); an API client can. Giving the watermark up here
  as well would mean moving it back over a stretch in which the schedule was armed, which is what "never
  double-feed" forbids without knowing that nothing was fed in it. The same holds for a feeder that has never
  written `alive.bin` (a power cut within the first second after setup): its first watermark counts as armed.
- **Double taps.** The page ignores taps on a button for its first 600 ms where it came up under a finger (section
  11). A second tap later than that is taken as meant; so is every tap on a button that did not just appear.
- **Feed by hand, small things.** (a) The fallback screen learns that its session is gone from its 3 s hello poll.
  A tap on "Feed by hand" inside that gap opens direct Home, the first state poll answers 401 and the page is back
  on the fallback screen; the next tap asks for the PIN. (b) A phone that sits on the fallback screen (not in
  direct Home) when the home WiFi returns during a scheduled feed is taken to the Done screen, which has no Stop;
  the fallback screen never had one. (c) On a short phone (320 x 568) with a full Today list the feed panel of
  direct Home is below the fold: the short-screen rule of Home applies, so Feed needs a scroll there.

To measure on the board
- **Step timing.** `step_delay_us = 1600`, the `+ 400` of the legacy import and `STEP_OVERHEAD_US = 150` are estimates.
  Run `tools/ondevice/motor_spin.py` with a loaded hopper: it reports the real overhead and warns below the pace the
  old firmware ran at. The estimate is exact at one step delay only (the yield cost is per burst, not per step).
- **Deploy and restart.** `espctl reset` must print boot count 0 (`machine.reset()` not reported as a power-on); the
  10 s boot timeout must cover a `--py` deploy; whether closing the serial port resets the board once more.
- **Heap.** `gc.mem_alloc() <= 75 KB` with AP and STA up (2.1), stop latency under 300 ms (6.2), `boot.bin` written
  within 1.5 s (9): the scripts in `tools/ondevice/`.
- **`alive.bin` before the log row.** A power cut in the few milliseconds between the two writes loses one scheduled
  feed without a row (6.4).
- **What a connection attempt does to a client of the feeder's own network.** In fallback the feeder tries the saved
  WiFi once a minute for up to 10 s, and the AP is expected to stall meanwhile; nothing off the board can show how
  badly. The page no longer forces an attempt when "Feed by hand" opens (section 11), but one of the regular ones
  can still fall on a tap on Feed or Stop: measure how long a request of an AP client is held up during an attempt,
  and whether the page's 4 s timeout covers it.
- **The tick counter wraps every 12.4 days.** The two places that were wrong across a wrap (setup commit, PIN lock)
  are tested on the simulator with a 30-bit counter (`WrapHAL`), not on the board.
