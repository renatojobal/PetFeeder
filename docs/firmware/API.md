# PetFeeder HTTP API

The feeder's web page talks to the firmware through this API. Anything on the same network
can use it too: a script, `curl`, a home-automation rule.

This reference describes what the code does (`micropython/petfeeder/api.py`, `api_data.py`
and `httpd.py`, firmware 2.0.0). The examples are real exchanges with the firmware running
in the simulator (`sim/run.sh`); nothing here has been checked on the ESP32 yet. The design
rules behind it are in [SPEC.md](SPEC.md), which is the normative document: the two agree
(the list of differences this file used to end with has been folded into the SPEC).

- [Basics](#basics)
- [Modes and who may call what](#modes-and-who-may-call-what)
- [Errors](#errors)
- [Page and hello](#page-and-hello)
- [PIN and sessions](#pin-and-sessions)
- [Clock](#clock)
- [WiFi and setup](#wifi-and-setup)
- [Feeding](#feeding)
- [Schedule](#schedule)
- [Log](#log)
- [Settings](#settings)
- [Simulator-only routes](#simulator-only-routes)

## Basics

| | |
|---|---|
| Base URL | `http://petfeeder.local/` or `http://<feeder IP>/` on the home WiFi; `http://192.168.4.1/` on the feeder's own `PetFeeder-XXXX` network; `http://localhost:8080/` in the simulator |
| Transport | Plain HTTP/1.1, port 80. No HTTPS. Every answer has `Connection: close`: one request per connection |
| Bodies | JSON objects in, JSON out (`Content-Type: application/json`). The order of keys in an answer is not fixed |
| Auth | `Authorization: Bearer <token>`; the token comes from `POST /api/unlock`. The word `Bearer` is matched without regard to case |
| Time | Unix seconds, UTC, everywhere. Local time is `ts + off * 60` where `off` is a timezone offset in minutes |

Limits of the server (it is a microcontroller):

- A request with a body must send `Content-Type: application/json` (parameters after `;` are
  ignored) and a `Content-Length`. Without the content type the answer is 415.
- The request line plus headers may be at most 2048 bytes (431 beyond that) and the body at
  most 2048 bytes (413). `Transfer-Encoding: chunked` is refused with 400.
- At most 8 query parameters of a request are looked at; the rest of a longer query string
  is ignored (not refused), so put the ones that matter first.
- At most 4 requests are handled at a time. A fifth connection is closed without an answer:
  retry it.
- The whole request must arrive within 5 seconds and the whole exchange must finish within
  20 seconds, or the connection is closed without an answer.
- No `Access-Control-*` headers are ever sent, and `OPTIONS` is answered 405, so a page from
  another origin cannot call the API from a browser.
- A body sent to a route that takes none (`POST /api/stop`, for example) is ignored, but it
  still has to pass the checks above.

## Modes and who may call what

The feeder is always in one of three modes, reported as `mode` by `GET /api/hello`:

| Mode | When | Feeder's own WiFi (`PetFeeder-XXXX`) |
|---|---|---|
| `setup` | No WiFi and PIN saved yet, or a recovery boot (three power-cycles) | up |
| `run` | Set up; connected or connecting to the home WiFi | down, except for a while after setup or after the WiFi came back (see below) |
| `fallback` | Set up, but the home WiFi has been unreachable for 2 minutes | up |

"AP up" below means the feeder's own network is on: always in `setup` and `fallback`, and in
`run` for 5 minutes after a setup or a WiFi re-pick connected, or 30 seconds after the link
came back by itself in `fallback`. A feed that is running holds the network up: it does not
switch off during a feed, nor in the 10 seconds after one that ran into the end of those 30
seconds or 5 minutes. A phone that started a feed over the feeder's own network ("Feed by
hand") therefore keeps its temporary token, and with it `POST /api/stop`, until the feed is
over.

| Route | `setup` | `run` | `fallback` |
|---|---|---|---|
| `GET /` | public | public | public |
| `GET /api/hello` | public | public | public |
| `POST /api/unlock` | 409 `mode` | public | public |
| `POST /api/time` | public (*) | token | public (*) |
| `GET /api/wifi/scan` | public | token | token |
| `POST /api/setup` | public | 409 `mode` | 409 `mode` |
| `POST /api/wifi/connect` | token, then 409 `mode` | token | token |
| `POST /api/wifi/retry` | token (does nothing) | token | public |
| `GET /api/wifi/status` | public | token; public while the AP is up | public |
| `POST /api/wifi/reset` | token | token | token |
| `POST /api/pin` | token | token | token |
| `GET /api/state` | token | token | token |
| `POST /api/feed`, `POST /api/test-feed`, `POST /api/stop` | token | token | token |
| `GET /api/schedule`, `PUT /api/schedule` | token | token | token |
| `GET /api/log` | token | token | token |
| `GET /api/settings`, `PUT /api/settings`, `POST /api/settings/restore-motor` | token | token | token |
| `POST /api/notice/dismiss` | token | token | token |

"token" means: without a valid token the answer is `401 {"error": "auth"}`, before the body
is looked at. A valid token is accepted on every route, public or not.

(*) Public means the request is answered, not that the time is taken: while feeds are
scheduled, `POST /api/time` without a token answers `200` with `"applied": false`. See
[Clock](#clock).

In a recovery boot the mode is `setup` but the old settings are still there, so a token
saved by a phone before the recovery keeps working on the token routes, while
`POST /api/unlock` answers 409.

### Order of checks

1. Captive redirect (only for clients of the feeder's own network, see below).
2. Unknown path: `404 {"error": "not_found"}`.
3. Known path, other method: `405 {"error": "method_not_allowed"}` (this includes `HEAD`).
4. Auth: `401 {"error": "auth"}`.
5. The route's own checks (mode, body, values), in the order given for each route.

### Captive redirect

For a client of the feeder's own network (`via_ap` in `GET /api/hello`), every request whose
`Host` header (lower-cased, port removed) is not `petfeeder.local`, `petfeeder`,
`192.168.4.1` or the feeder's address on the home WiFi is answered with `302`,
`Location: http://192.168.4.1/` and an empty body, whatever the path or method. This is what
makes a phone open the setup page by itself. The simulator also accepts `localhost` and
`127.0.0.1`.

```
GET /generate_204        Host: connectivitycheck.gstatic.com      (phone on PetFeeder-3F2A)
302   Location: http://192.168.4.1/

GET /generate_204        Host: connectivitycheck.gstatic.com      (phone on the home WiFi)
404   {"error": "not_found"}
```

Clients on the home WiFi are never redirected, whatever `Host` they send, also while the
feeder's own network is still up. While it is down nobody is.

## Errors

Errors are JSON objects with an `error` code and a 4xx status (500 for a bug).

| Status | Body | Meaning |
|---|---|---|
| 400 | `{"error": "invalid", "field": "<name>"}` | A value was refused. `field` is the offending key; `"body"` when the body is missing, is not JSON or is not an object; the name of the key itself when the body has a key the route does not know |
| 400 | `{"error": "invalid" \| "too_many" \| "duplicate_time", "index": n}` | `PUT /api/schedule` only, see there |
| 400 | `{"error": "bad_request"}` | Malformed request line, bad `Content-Length`, or a chunked body |
| 401 | `{"error": "auth"}` | Token missing or not valid |
| 401 | `{"error": "wrong_pin", "tries_left": n}` | `POST /api/unlock`: wrong PIN |
| 403 | `{"error": "wrong_pin", "tries_left": n}` | `POST /api/pin`: wrong current PIN |
| 404 | `{"error": "not_found"}` | Unknown path |
| 405 | `{"error": "method_not_allowed"}` | Known path with another method; any `OPTIONS` request |
| 409 | `{"error": "mode"}` | The route does not exist in the current mode |
| 409 | `{"error": "busy"}` | A feed is already running |
| 409 | `{"error": "cooldown", "cooldown_s": n}` | The pause after the last feed has `n` seconds left |
| 413 | `{"error": "payload_too_large"}` | `Content-Length` over 2048 |
| 415 | `{"error": "unsupported_media_type"}` | A body without `Content-Type: application/json` |
| 429 | `{"error": "locked", "lock_s": n}` | Too many wrong PINs; try again in `n` seconds |
| 431 | `{"error": "request_header_fields_too_large"}` | Request line plus headers over 2048 bytes |
| 500 | `{"error": "internal"}` | A handler raised; the traceback is on the serial console |

Strictness: an integer must be a JSON integer. `2.0`, `"2"` and `true` are refused where a
number is expected, and `1` is refused where `true`/`false` is expected.

No answer ever contains the WiFi password, the PIN salt or hash, the session list or the
hardware pin numbers.

## Page and hello

### `GET /`

The web page: one gzipped HTML file. It is always sent with `Content-Encoding: gzip`,
whatever `Accept-Encoding` says.

```
GET /
200   Content-Type: text/html; charset=utf-8
      Content-Encoding: gzip
      ETag: "474afcea"
      Cache-Control: no-cache
      Content-Length: 26642

GET /        If-None-Match: "474afcea"
304   ETag: "474afcea"
      Cache-Control: no-cache
```

The `ETag` is the first 8 hex characters of the file's SHA-256, computed on the first
request after boot. If the page was never built (no `www/index.html.gz` on the feeder) the
answer is a short uncompressed HTML page, status 200, that says so.

### `GET /api/hello`

What the page asks first. Public in every mode.

```json
{
  "mode": "run", "pet": "Milo", "authed": false, "lock_s": 0, "clock_ok": true, "armed": true,
  "ap_ssid": "PetFeeder-3F2A", "wifi_ssid": "PERIQUITO", "offline_s": null, "via_ap": false,
  "connect": null, "host": "petfeeder.local", "version": "2.0.0", "id": "3F2A"
}
```

| Field | |
|---|---|
| `mode` | `"setup"`, `"run"` or `"fallback"` |
| `pet` | The pet's name; `""` if never set. Kept through a WiFi reset |
| `authed` | Whether the token sent with this request is valid |
| `lock_s` | Seconds the PIN is still locked; 0 = not locked. A lock lasts 60 seconds the first time and up to 3600 later, see [PIN and sessions](#pin-and-sessions) |
| `clock_ok` | Whether the feeder knows the time. Scheduled feeds wait while it is false. While feeds are scheduled it becomes true only through internet time, a `POST /api/time` with a token, or a completed setup |
| `armed` | Whether feeds are scheduled: the schedule's master switch is on and at least one feed time is enabled. A page may say "the schedule is still running" only while `armed` and `clock_ok` are both true |
| `ap_ssid` | Name of the feeder's own network (`PetFeeder-` + `id`) |
| `wifi_ssid` | The saved home network; `""` when none |
| `offline_s` | Seconds since the home WiFi link was lost; `null` while the link is up and in `setup` |
| `via_ap` | This request came through the feeder's own network |
| `connect` | Only for clients on the feeder's own network: the last connect attempt started by `POST /api/setup` or `POST /api/wifi/connect`, as `{"state", "ssid", "ip"}`. Kept until the AP goes down, a new attempt starts, `POST /api/wifi/retry` is called or the feeder enters `fallback`. `null` otherwise |
| `host` | Always `"petfeeder.local"` |
| `version`, `id` | Firmware version; 4 hex characters from the MAC address |

A fresh feeder answers:

```json
{"mode": "setup", "pet": "", "authed": false, "lock_s": 0, "clock_ok": false, "armed": false,
 "ap_ssid": "PetFeeder-3F2A", "wifi_ssid": "", "offline_s": null, "via_ap": true,
 "connect": null, "host": "petfeeder.local", "version": "2.0.0", "id": "3F2A"}
```

## PIN and sessions

The PIN is exactly 4 digits. Wrong tries are counted in one counter shared by
`POST /api/unlock` and the `current` check of `POST /api/pin`:

- Tries 1 to 4 answer `wrong_pin` with `tries_left` 4, 3, 2, 1.
- The 5th consecutive wrong PIN answers `429 locked` with `lock_s: 60`. While locked, every
  PIN is refused with 429 and the seconds that really remain, the right one included.
- When the lock ends the counter is not cleared: each further wrong PIN locks again at
  once, and every lock lasts twice as long as the one before: 60, 120, 240 seconds and so
  on, up to one hour (`lock_s: 3600`).
- A correct PIN (an unlock, or the `current` of a PIN change) ends the series: four wrong
  tries are free again and the next lock is a 60 second one. So does a restart of the
  feeder (the counter is not stored).
- The lock affects only these two PIN checks. Requests with a valid token keep working.
- A page should take the waiting time from `lock_s` (in the 429 or in `GET /api/hello`),
  never assume one minute.

### `POST /api/unlock`

Trades the PIN for a session token. Public; answers `409 {"error": "mode"}` in `setup`.

```
POST /api/unlock   {"pin": "4821"}
200   {"token": "f0e7be687ce57db74d94014f29ae27fe"}

POST /api/unlock   {"pin": "0000"}
401   {"error": "wrong_pin", "tries_left": 4}

POST /api/unlock   {"pin": "0000"}        (5th wrong try in a row)
429   {"error": "locked", "lock_s": 60}

POST /api/unlock   {"pin": "4821"}        (the right PIN, while locked)
429   {"error": "locked", "lock_s": 60}

POST /api/unlock   {"pin": "0000"}        (61 seconds later: one more wrong try)
429   {"error": "locked", "lock_s": 120}

POST /api/unlock   {"pin": "0000"}        (after those 120 seconds: and one more)
429   {"error": "locked", "lock_s": 240}

POST /api/unlock   {"pin": 1234}
400   {"error": "invalid", "field": "pin"}
```

- `pin` must be a JSON string. A missing or non-string `pin`, an unknown key or a bad body is
  a 400 and does not count as a try. A string that is not 4 digits (`"12"`) counts as a
  wrong PIN.
- The token is 32 hex characters. The feeder keeps up to 16 tokens across restarts; when a
  17th is issued the least recently used one stops working.
- A token issued to a client on the feeder's own network is temporary: it is never written
  to flash and stops working when that network switches off or the feeder restarts. The
  network does not switch off while a feed runs (see
  [Modes](#modes-and-who-may-call-what)).
- In `fallback`, an unlock from the feeder's own network also pauses the feeder's own
  reconnect attempts for up to 5 minutes, so a WiFi re-pick is not disturbed. A page that
  asked for the PIN for another reason ends the pause with `POST /api/wifi/retry`: with no
  body after "Enter PIN" (the clock), with `{"force": false}` before feeding by hand.

### `POST /api/pin`

Changes the PIN. Token.

```
POST /api/pin   {"current": "4821", "new": "1111"}
200   {}

POST /api/pin   {"current": "0000", "new": "1111"}
403   {"error": "wrong_pin", "tries_left": 4}

POST /api/pin   {"current": "4821", "new": "11"}
400   {"error": "invalid", "field": "new"}
```

Checks, in order: body and unknown keys (400), `current` is a string (400, field
`current`), `new` is 4 digits (400, field `new`), the lock (429 `locked`), `current` is right
(403 `wrong_pin`). A refused `new` therefore never costs a try.

On success the caller's token stays valid and every other token is dropped: all other phones
have to enter the new PIN.

## Clock

The ESP32 has no battery. After a power cut the feeder does not know the time until it
reaches the internet (NTP) or a phone tells it.

### `POST /api/time`

The phone's time and timezone. Token in `run`; in `setup` and `fallback` it is answered
without a token too, but see below for when the time is then taken.

```
POST /api/time   {"now": 1796313600, "tz": "America/Guayaquil", "tz_offset_min": -300}
200   {"clock_ok": true, "applied": true}
```

| Field | Rule |
|---|---|
| `now` | Integer, Unix seconds, from 1767225600 (2026-01-01) to 4102444800 (2100-01-01) |
| `tz` | String of at most 64 characters, the phone's zone name; may be `""` |
| `tz_offset_min` | Integer, -720 to 840: minutes to add to UTC to get the phone's local time |

All three are required. A refused value answers `400 {"error": "invalid", "field": ...}`;
they are checked in the order `now`, `tz_offset_min`, `tz`.

`applied` says whether the feeder's clock was set from `now`; `clock_ok` is the state of
the clock after the request.

| The feeder's clock | The request | Applied? |
|---|---|---|
| unknown | has a token | yes |
| unknown | no token, no feed is scheduled | yes |
| unknown | no token, feeds are scheduled | **no**: `{"clock_ok": false, "applied": false}` |
| known | no token | no |
| known | has a token | only if there was no successful internet time sync in the last 24 hours and `now` differs from the feeder's clock by more than 120 seconds |

"Feeds are scheduled" means the schedule's master switch is on and at least one feed time
is enabled. The reason for that row: whoever sets an unknown clock decides when the
scheduled feeds fire, and the feeder's own network is open. After a power cut without
internet (the `fallback` screen):

```
POST /api/time   {"now": 1812622280, "tz": "America/Guayaquil", "tz_offset_min": -300}      (no token)
200   {"clock_ok": false, "applied": false}

POST /api/unlock   {"pin": "4821"}
200   {"token": "..."}

POST /api/time   {"now": 1812622280, "tz": "America/Guayaquil", "tz_offset_min": -300}      (with the token)
200   {"clock_ok": true, "applied": true}
```

So a page that shows the fallback screen must send the time again once the PIN has been
entered, and must not promise that the schedule keeps running while `clock_ok` is false
(or while `hello.armed` is false: then there is no schedule to run).

A wrong time or offset that was taken without a token (possible only while no feed is
scheduled) does no lasting harm: once a request with a token has put the clock right, feed
times that are scheduled from then on fire at their real time.

Two side effects, both saved to flash:

- Daylight saving: when `tz` equals the saved zone name and `tz_offset_min` differs from
  the saved offset, the saved offset is updated and the scheduler shifts with it. This
  happens only for a request with a token, or for one whose `now` was just applied. A
  different `tz` never changes the saved zone here; that takes `PUT /api/settings`.
- When this request is what brings the clock from unknown to known, and feeds are
  scheduled, `notice` in `GET /api/state` becomes `"clock_reset"`.

In a recovery boot neither side effect happens (that boot does not write settings): the
clock is set in memory only, under the same rules as in the table.

## WiFi and setup

### `GET /api/wifi/scan`

The networks the feeder can see. Public in `setup`, token otherwise. `?fresh=1` asks for a
new scan.

```json
{"networks": [
  {"ssid": "PERIQUITO", "rssi": -48, "secure": true},
  {"ssid": "VECINOS", "rssi": -61, "secure": true},
  {"ssid": "Cafe Libre", "rssi": -70, "secure": false}
]}
```

Strongest first, one entry per name, at most 15. `secure: false` is an open network (connect
with `"password": ""`). Hidden networks and names that are not valid UTF-8 are left out.
SSIDs are arbitrary text from strangers: never insert them into a page as HTML.

A radio scan blocks the feeder for 2 to 4 seconds, so the list is cached. Without `fresh`
the cached list is returned if it is under 5 minutes old. A new scan runs only if the last
one is more than 10 seconds old, no feed is running and no connect attempt is in flight;
otherwise the cached list comes back, possibly empty.

### `POST /api/setup`

First-time setup (and setup after a WiFi reset or in a recovery boot). Public, `setup` mode
only: in any other mode the answer is `409 {"error": "mode"}`.

```
POST /api/setup
{"ssid": "PERIQUITO", "password": "periquito2024", "pet": "Milo",
 "tz": "America/Guayaquil", "tz_offset_min": -300, "pin": "4821", "now": 1796313600}
202   {}
```

| Field | Rule |
|---|---|
| `ssid` | String, 1 to 32 bytes in UTF-8 |
| `password` | String: `""` for an open network, else 8 to 63 characters |
| `pet` | String, 1 to 24 characters after trimming spaces (stored trimmed) |
| `tz`, `tz_offset_min`, `now` | As in `POST /api/time` |
| `pin` | String of exactly 4 digits |

Checked in the order `ssid`, `password`, `pet`, `tz`, `now`, `tz_offset_min`, `pin`; the
first refused one is named in `400 {"error": "invalid", "field": ...}`.

What 202 means: the answers are kept in memory as the pending setup and one second later
the feeder starts trying to join the network. The WiFi, pet, timezone and PIN are not saved
yet. `now` is applied to the clock at once only if the feeder does not know the time and no
feed is scheduled (the rule of `POST /api/time`; on a new feeder nothing is scheduled). On a
feeder that kept its schedule (after a WiFi reset or in a recovery boot) it waits: when the
feeder has joined the network and saves the setup, `now` plus the seconds that have passed
since the request is applied, if the clock is still unknown then, and `notice` becomes
`"clock_reset"` (the feeder counts those seconds itself, so this is right however long the
pending setup has waited, days included). A clock that is already known is never changed by setup. Follow the
attempt with `GET /api/wifi/status`:

```
GET /api/wifi/status
200   {"state": "connecting", "ssid": "PERIQUITO", "ip": null, "host": "petfeeder.local"}
...
200   {"state": "connected", "ssid": "PERIQUITO", "ip": "192.168.1.223", "host": "petfeeder.local"}
```

- The feeder keeps trying for up to 30 seconds. The result is `connected`, or
  `wrong_password` / `not_found` as soon as two attempts in a row end that way, or `failed`
  at the 30 second limit.
- On `connected` the feeder saves everything by itself (WiFi, pet, timezone, a new PIN hash;
  all older tokens dropped) and switches to `run`. It does not wait for anybody to poll.
  Its own network stays up for 5 more minutes. If the new timezone offset differs from the
  saved one, no feed time that was already given is given again, and one that the change
  jumped over is logged as missed.
- On a failure nothing is saved and the mode stays `setup`.

While the pending setup exists, the WiFi can be retried with just the two WiFi fields:

```
POST /api/setup   {"ssid": "PERIQUITO", "password": "periquito2024"}
202   {}
```

The short form is accepted only while a pending setup exists; otherwise it is refused as an
incomplete body (`400`, field `pet`). A full body always replaces the pending setup.

The feeder's own network changes radio channel when the feeder joins the home network, so a
poll or two may fail around that moment. Treat failed polls as "ask again".

### `POST /api/wifi/connect`

Moves a feeder that is already set up to another network (or to a new password). Token.
In `setup` mode the answer is `409 {"error": "mode"}`.

```
POST /api/wifi/connect   {"ssid": "VECINOS", "password": "vecinos123"}
202   {}

POST /api/wifi/connect   {"ssid": "VECINOS", "password": "x"}
400   {"error": "invalid", "field": "password"}
```

Both fields are required, with the rules of `POST /api/setup`. The attempt works like the
setup attempt (starts one second after the 202, up to 30 seconds, same result states in
`GET /api/wifi/status`), with these differences:

- One second after the 202 the feeder leaves the network it is on. A client on the home
  WiFi loses contact until the feeder is back on a network the client can reach.
- The saved network is replaced only on `connected`. After a failure the feeder goes back to
  the saved network on its own.
- If the feeder's own network was about to switch off (the 30 seconds or 5 minutes after a
  connect), the attempt cancels that: the network, and a temporary token issued on it, stay
  until the attempt has succeeded (then 5 more minutes) or, after a failure, until 30
  seconds after the feeder is back on the saved network.

### `POST /api/wifi/retry`

"Try the saved network again now." Token; public in `fallback`. Answers `202 {}`.

```
POST /api/wifi/retry                        (no body: one attempt now)
202   {}

POST /api/wifi/retry   {"force": false}     (only end the pause; no attempt now)
202   {}
```

The body is optional. If there is one it must be a JSON object with at most the key
`force` (a bool, default `true`); anything else answers `400 {"error": "invalid", "field": ...}`.

- With `force` true or no body: if the link is down, no attempt is running and the last
  attempt started at least 15 seconds ago, one attempt starts at once. The feeder's own
  network is disturbed while an attempt runs (up to 10 seconds in `fallback`).
- It ends the pause of the feeder's own tries that an unlock from its own network started
  (see `POST /api/unlock`). With `"force": false` that is all it does: the next try comes at
  the usual pace, one minute after the one before. A page uses this after a PIN that was
  not entered to choose another WiFi (to feed by hand, to set the clock) when the owner is
  about to use the feeder's own network.
- It also clears the result of a failed `POST /api/wifi/connect`, so `GET /api/wifi/status`
  and `hello.connect` report the saved network again.
- It does nothing in `setup` mode or while a connect attempt from `POST /api/setup` or
  `POST /api/wifi/connect` is running.

### `GET /api/wifi/status`

Token; public while the AP is up.

```json
{"state": "connected", "ssid": "PERIQUITO", "ip": "192.168.1.223", "host": "petfeeder.local"}
```

| `state` | |
|---|---|
| `idle` | Nothing has been tried yet (a fresh feeder in `setup`) |
| `connecting` | An attempt is running |
| `connected` | The link is up; `ip` is the feeder's address on that network |
| `wrong_password` | The network refused the password |
| `not_found` | The network was not seen |
| `failed` | Any other failure, or the time limit |

Which attempt it describes:

1. While a connect requested through `POST /api/setup` or `POST /api/wifi/connect` is
   running: that attempt, with its `ssid`.
2. After such a connect failed: its result and `ssid`, until the next `POST /api/setup`,
   `POST /api/wifi/connect` or `POST /api/wifi/retry`. This stays so even if the feeder has
   meanwhile gone back to the saved network; `mode` and `offline_s` in `GET /api/hello` tell
   whether the link is up.
3. Otherwise: the saved network (`ssid` is `""` when there is none) and how the feeder's
   last own attempt at it went. In `fallback` this is typically `not_found` or `failed`.

`ip` is `null` unless the state is `connected`.

### `POST /api/wifi/reset`

Makes the feeder forget the home WiFi and the PIN. Token.

```
POST /api/wifi/reset
200   {}
```

About one second after the answer the feeder clears the WiFi name and password, the PIN and
every session token, switches the motor off and restarts in `setup` mode. The pet's name,
timezone, portion size, schedule, motor settings and the log are kept. A second call inside
that second answers 200 and changes nothing. A feed that is running is cut off by the
restart; its log row keeps status 3.

## Feeding

### `GET /api/state`

Everything the Home screen shows. Token. The page asks for it every 2 seconds, every second
during a feed.

```json
{
  "now": 1796314635, "off": -300, "clock_ok": true, "pet": "Milo",
  "feed": {"state": "cooldown", "source": 2, "portions": 1, "pct": 0, "eta_s": 0,
           "cooldown_s": 30, "started": 1796314634, "sched_ts": 0},
  "sched": {"on": true, "feeds": [[420, 2], [1110, 2]]},
  "today": [
    {"seq": 1, "ts": 1796314601, "off": -300, "req": 2, "x10": 2, "src": 0, "st": 1},
    {"seq": 2, "ts": 1796314634, "off": -300, "req": 1, "x10": 10, "src": 2, "st": 0}
  ],
  "notice": null,
  "version": "2.0.0"
}
```

| Field | |
|---|---|
| `now`, `off` | The feeder's clock (Unix seconds) and its saved timezone offset in minutes |
| `clock_ok` | False while the feeder does not know the time |
| `feed.state` | `"idle"`, `"feeding"` or `"cooldown"` (the pause after a feed) |
| `feed.source` | 0 by hand, 1 schedule, 2 test feed |
| `feed.portions` | Portions asked for |
| `feed.pct`, `feed.eta_s` | Progress 0 to 100 and estimated seconds left; both 0 unless feeding |
| `feed.cooldown_s` | Seconds of pause left from the last feed that ended, rounded up. It means "paused" only while `feed.state` is `"cooldown"`: a scheduled feed ignores the pause, and while it runs inside the pause of an earlier feed the state is `"feeding"` with `cooldown_s` above 0. Ignore the value in any other state |
| `feed.started` | When the motor started (Unix seconds) |
| `feed.sched_ts` | For a scheduled feed, the scheduled moment it belongs to; else 0 |
| `sched.on` | The schedule's master switch |
| `sched.feeds` | Enabled feed times only, as `[minutes after local midnight, portions]`, sorted |
| `today` | Log entries since local midnight, oldest first, at most the newest 30. `[]` while `clock_ok` is false. Fields as in `GET /api/log`, `why` included |
| `notice` | `null`, or `"clock_reset"`: the clock was lost in a power cut and has just been set from a phone, by a request or by completing setup, while feeds were scheduled (cleared by `POST /api/notice/dismiss`) |

In `idle` and `cooldown`, `source`, `portions`, `started` and `sched_ts` describe the last
feed since the feeder started (all 0 if there was none).

While a feed runs its log entry is already in `today` with `st: 3` and the portions given so
far; it gets its final status when the feed ends.

### `POST /api/feed`

Feeds now. Token.

```
POST /api/feed   {"portions": 2}
202   {}

POST /api/feed   {"portions": 1}          (while a feed is running)
409   {"error": "busy"}

POST /api/feed   {"portions": 1}          (during the pause after a feed)
409   {"error": "cooldown", "cooldown_s": 30}

POST /api/feed   {"portions": 0}
400   {"error": "invalid", "field": "portions"}
```

`portions` is an integer from 1 to 5. 202 means the feed has started; follow it in
`GET /api/state`. The size of one portion is the saved `portion_size`.

### `POST /api/test-feed`

Feeds one portion at a size that has not been saved, to try a portion size. Token.

```
POST /api/test-feed   {"size": 3}
202   {}
```

`size` is an integer from 1 to 20. Same answers as `POST /api/feed` (`busy`, `cooldown`,
400 with field `size`). The feed is logged with `src: 2`; the page shows it as fed by hand.

### `POST /api/stop`

Stops the feed that is running, whoever started it. Token. Always `200 {}`, also when
nothing is running. The motor stops within one short burst of steps; the log entry gets
status 1 and the portions given so far. A scheduled feed that was waiting for the feeder to
become free is cancelled too and logged as missed with `"why": 1`, so nothing starts right
after a Stop:

```
POST /api/stop
200   {}

GET /api/log
200   {"entries": [{"seq": 2, "ts": 1812535680, "off": -300, "req": 2, "x10": 0, "src": 1, "st": 2, "why": 1},
                   {"seq": 1, "ts": 1812535627, "off": -300, "req": 5, "x10": 2, "src": 0, "st": 1}],
       "more": false}
```

## Schedule

Up to 6 daily feed times. A feed time is `{"t": minutes after local midnight (0 to 1439),
"p": portions (1 to 5), "on": true|false}`.

### `GET /api/schedule`

```json
{"on": true, "max": 6,
 "feeds": [{"t": 420, "p": 2, "on": true}, {"t": 750, "p": 1, "on": false}, {"t": 1110, "p": 2, "on": true}]}
```

`on` is the master switch; `max` is the limit of feed times.

### `PUT /api/schedule`

Replaces the whole schedule. Token. Both `on` and `feeds` are required.

```
PUT /api/schedule
{"on": true, "feeds": [{"t": 1110, "p": 2, "on": true}, {"t": 420, "p": 2, "on": true}]}
200   {"on": true, "max": 6, "feeds": [{"t": 420, "p": 2, "on": true}, {"t": 1110, "p": 2, "on": true}]}
```

The answer is the saved schedule, sorted by time. Errors, all 400:

| Body | When |
|---|---|
| `{"error": "invalid", "field": "body"}` | Not a JSON object |
| `{"error": "invalid", "field": "<key>"}` | A top-level key other than `on` and `feeds` |
| `{"error": "invalid", "index": -1}` | `on` is not `true`/`false`, or `feeds` is not a list (or one of them is missing) |
| `{"error": "too_many", "index": 6}` | More than 6 feed times |
| `{"error": "invalid", "index": i}` | Feed `i` (counted from 0) is not exactly `{t, p, on}` with values in range |
| `{"error": "duplicate_time", "index": i}` | Feed `i` has the same `t` as an earlier one |

A scheduled feed that is more than 2 minutes late (the feeder was off, or the clock was not
set) is never given late: it is logged as missed. If the feeder is busy with another feed
at that moment, the scheduled one waits for up to 10 minutes and is then logged as missed
as well. Each missed entry says why, see `why` under [Log](#log).

## Log

### `GET /api/log`

The feed log, newest first. Token. The feeder keeps the last 200 entries.

```
GET /api/log?limit=1
200   {"entries": [{"seq": 2, "ts": 1796314634, "off": -300, "req": 1, "x10": 10, "src": 2, "st": 0}],
       "more": true}

GET /api/log?before=2&limit=5
200   {"entries": [{"seq": 1, "ts": 1796314601, "off": -300, "req": 2, "x10": 2, "src": 0, "st": 1}],
       "more": false}
```

| Query | |
|---|---|
| `limit` | 1 to 50, default 50. Anything else: `400 {"error": "invalid", "field": "limit"}` |
| `before` | A `seq`; only older entries are returned. A positive integer of at most 9 digits; anything else: 400, field `before` |

To page, pass the smallest `seq` you have as `before` while `more` is true.

| Entry field | |
|---|---|
| `seq` | Entry number, counting up from 1, never reused |
| `ts` | Unix seconds: when the feed started. For a scheduled or missed feed, the scheduled moment |
| `off` | The timezone offset in minutes that was in force, so old entries keep their local time |
| `req` | Portions asked for (1 to 5) |
| `x10` | Portions given, times 10 (`15` = one and a half) |
| `src` | 0 by hand, 1 schedule, 2 test feed |
| `st` | 0 complete; 1 stopped early; 2 missed (a scheduled feed that was not given); 3 ended by an error, or cut off by a restart or power cut. A feed that is running right now also shows 3 until it ends |
| `why` | Only on entries with `st: 2`, never on the others: why the feed was not given. 0 the feeder was off or did not know the time; 1 Stop was pressed while the feed was waiting for the feeder to become free; 2 the feeder stayed busy with another feed for 10 minutes; 3 the clock or the timezone offset jumped forward past the feed time |

```
GET /api/log?limit=2          (a day without power after the Stop above)
200   {"entries": [{"seq": 3, "ts": 1812622080, "off": -300, "req": 2, "x10": 0, "src": 1, "st": 2, "why": 0},
                   {"seq": 2, "ts": 1812535680, "off": -300, "req": 2, "x10": 0, "src": 1, "st": 2, "why": 1}],
       "more": true}
```

## Settings

### `GET /api/settings`

Token.

```json
{
  "pet": "Milo", "tz": "America/Guayaquil", "tz_offset_min": -300,
  "clock": {"ok": true, "now": 1812535204, "source": "phone"},
  "portion_size": 8, "sec_per_size": 1.792,
  "motor": {"reverse": false, "step_delay_us": 1600, "antijam_on": false,
            "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30},
  "wifi": {"ssid": "PERIQUITO", "ip": "192.168.1.223", "host": "petfeeder.local"},
  "version": "2.0.0", "id": "3F2A"
}
```

| Field | |
|---|---|
| `clock.source` | Where the time came from: `"ntp"` (internet), `"phone"`, `"rtc"` (kept through a restart without power loss), `"none"` (not set) |
| `portion_size` | 1 to 20. One portion turns the auger `portion_size` x 90 degrees |
| `sec_per_size` | Estimated seconds of motor time per unit of portion size with the current motor settings (not rounded). The page shows `round(portion_size * sec_per_size)` as "about N seconds of food". It is the average over a size-20 portion: exact with anti-jam off (1024 half-steps x (`step_delay_us` + 150) microseconds, 1.792 by default), and with anti-jam on it can read high for small sizes with widely spaced wiggles. The 150 microseconds per step are themselves an estimate until measured on the board |
| `wifi.ip` | The feeder's address on the home WiFi; `null` while the link is down |

### `PUT /api/settings`

Changes some settings. Token. Send only the keys to change; the answer is the full
`GET /api/settings` body after the change.

```
PUT /api/settings   {"pet": "Luna", "portion_size": 6}
200   { ...same shape as GET /api/settings... }

PUT /api/settings   {"motor": {"antijam_on": true, "step_delay_us": 1500}}
200   { ... }

PUT /api/settings   {"motor": {"step_delay_us": 899}}
400   {"error": "invalid", "field": "step_delay_us"}
```

| Key | Rule |
|---|---|
| `pet` | String, 1 to 24 characters after trimming |
| `tz` | String, at most 64 characters |
| `tz_offset_min` | Integer, -720 to 840 |
| `portion_size` | Integer, 1 to 20 |
| `motor.reverse` | `true`/`false`: turn the auger the other way |
| `motor.step_delay_us` | Integer, 900 to 5000, default 1600: microseconds per half-step; higher is slower and stronger |
| `motor.antijam_on` | `true`/`false`: back-and-forth moves during a feed |
| `motor.antijam_back_deg` | Integer, 0 to 180, and not more than `antijam_every_deg` |
| `motor.antijam_every_deg` | Integer, 15 to 720: travel between two wiggles |
| `motor.cooldown_s` | Integer, 0 to 600: pause after a feed during which feeds by hand are refused |

The change is all or nothing: if any value is refused, nothing is saved. `field` in the 400
names the offending key. For keys inside `motor` it is the bare key (`step_delay_us`, not
`motor.step_delay_us`); `motor` itself when `motor` is not an object; `antijam_back_deg`
when the back-off would exceed the travel after the change; `body` when the body is not a
JSON object. Any key not in the table is refused by name (`{"wifi": ...}` answers field
`wifi`). An empty object is accepted and changes nothing.

Changing `tz` or `tz_offset_min` here restarts the scheduler's bookkeeping from the current
moment: no feed time that the change moved into the past is fed or logged as missed.

### `POST /api/settings/restore-motor`

Puts the six `motor` values back to the defaults shown above. Token. Answers 200 with the
full `GET /api/settings` body. Portion size, schedule and log are not touched.

### `POST /api/notice/dismiss`

Clears `notice` in `GET /api/state`. Token. `200 {}`, also when there was no notice.

## Simulator-only routes

`sim/sim.py` adds four public routes for tests and for trying the page on a computer. They
do not exist on the feeder.

| Route | Body | Answer |
|---|---|---|
| `POST /sim/time` | `{"advance_s": n}` (n >= 0) | `{"now": ...}`. Moves the feeder's clock and its timers forward together |
| `POST /sim/wifi` | any of `{"networks": [{"ssid", "rssi", "secure"}], "passwords": {"<ssid>": "<password>"}, "link": bool, "ntp": bool, "via_ap": true \| false \| null}` | `{"link", "ntp", "via_ap", "ap", "sta"}`. `link`: is the home router reachable; `ntp`: does internet time answer; `via_ap`: treat requests as coming through the feeder's own network (`null` = whenever that network is up) |
| `GET /sim/motor` | | `{"fwd", "back", "released"}`: half-steps counted in each direction and whether the coils are off. A normal feed counts in `back` |
| `GET /sim/ticks` | | `{"sched": n, "house": m}`: how often the scheduler loop and the housekeeping loop (both once per second) have run since the simulator started. After moving the time, wait for the count to grow instead of sleeping |

The simulated radio starts with the networks `PERIQUITO` (password `periquito2024`),
`VECINOS` (`vecinos123`) and the open network `Cafe Libre`.
