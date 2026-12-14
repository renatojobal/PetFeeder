# stop_latency.py -- on-device check: POST /api/stop is answered quickly during a feed.
#
# NOT RUN ON HARDWARE YET (written without the board).
# Needs a feeder that has been set up (WiFi + PIN). Put the PIN below, then run:
#   ESP_RUN_TIMEOUT=90 tools/espctl.py run tools/ondevice/stop_latency.py --fresh
#
# It starts the real firmware, then acts as its own HTTP client over the loopback
# interface: unlock, POST /api/feed (5 portions), poll /api/hello while the motor runs,
# and after 2 s POST /api/stop, timing every exchange.
#
# What to watch:
#   - THE MOTOR RUNS FOR ABOUT 2 SECONDS and food comes out; a "stopped early" row is
#     added to the feed log.
#   - RESULT: /api/stop answered in < 300 ms (SPEC 6.2), and the motor stops when it is.
#   - The hello round trips during the feed show how long any request waits behind the
#     motor bursts; they should be well under 300 ms too.
#   - Loopback leaves out the radio. For the over-the-air number see the curl recipe in
#     tools/ondevice/README.md.
#   - The board restarts by itself within a minute afterwards (watchdog), or run
#     `tools/espctl.py reset`.
import asyncio
import json
import time

from petfeeder.hal_esp32 import HAL
from petfeeder import app

PIN = "0000"                    # <- the feeder's PIN
LIMIT_MS = 300


async def http(method, path, body=None, token=None):
    """One request to our own server. Returns (status, json payload, milliseconds)."""
    t0 = time.ticks_ms()
    reader, writer = await asyncio.open_connection("127.0.0.1", 80)
    head = "%s %s HTTP/1.1\r\nHost: petfeeder.local\r\nConnection: close\r\n" % (method, path)
    if token:
        head += "Authorization: Bearer %s\r\n" % token
    data = "" if body is None else json.dumps(body)
    if body is not None:
        head += "Content-Type: application/json\r\nContent-Length: %d\r\n" % len(data)
    writer.write((head + "\r\n" + data).encode())
    await writer.drain()
    resp = b""
    while True:
        chunk = await reader.read(512)
        if not chunk:
            break
        resp += chunk
    ms = time.ticks_diff(time.ticks_ms(), t0)
    writer.close()
    await writer.wait_closed()
    status = int(resp.split(b" ", 2)[1])
    payload = resp.split(b"\r\n\r\n", 1)[1]
    return status, (json.loads(payload) if payload else {}), ms


async def check(ctx):
    await asyncio.sleep(3)                                  # let the server come up
    status, body, ms = await http("POST", "/api/unlock", {"pin": PIN})
    if status != 200:
        return "could not unlock (%d %s): set PIN in this script; the feeder must be set up" % (status, body)
    token = body["token"]
    status, body, ms = await http("POST", "/api/feed", {"portions": 5}, token)
    print("POST /api/feed -> %d in %d ms" % (status, ms))
    if status != 202:
        return "feed did not start (%d %s)" % (status, body)
    worst = 0
    for _ in range(6):
        await asyncio.sleep_ms(300)
        status, body, ms = await http("GET", "/api/hello")
        worst = max(worst, ms)
        print("GET /api/hello during the feed -> %d in %d ms" % (status, ms))
    status, body, stop_ms = await http("POST", "/api/stop", None, token)
    print("POST /api/stop -> %d in %d ms, feeder busy right after: %s" % (status, stop_ms, ctx.feeder.busy))
    await asyncio.sleep(1)
    print("feed status: %s" % ctx.feeder.status())
    ok = status == 200 and stop_ms < LIMIT_MS and not ctx.feeder.busy
    return "stop answered in %d ms (limit %d), worst hello %d ms -> %s" % (
        stop_ms, LIMIT_MS, worst, "PASS" if ok else "FAIL")


async def go(ctx):
    task = asyncio.create_task(app.main(ctx))
    try:
        return await check(ctx)
    finally:
        ctx.feeder.stop()
        await asyncio.sleep_ms(200)
        task.cancel()


hal = HAL()
line = "stop_latency: " + asyncio.run(go(app.build(hal, 0)))
hal.stepper_release()
print("RESULT " + line)
with open("/ondevice.log", "a") as f:
    f.write(line + "\n")
