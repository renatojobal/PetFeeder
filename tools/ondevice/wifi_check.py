# wifi_check.py -- on-device check: the HAL's attempt-scoped WiFi status on the real driver.
#
# NOT RUN ON HARDWARE YET (written without the board).
# Needs settings.json with the saved home network (a feeder that has been set up).
# Run:  ESP_RUN_TIMEOUT=120 tools/espctl.py run tools/ondevice/wifi_check.py --fresh
#
# It talks to hal_esp32 directly (the firmware is not running) and replays what wifi.py
# does during setup: scan, two attempts with a WRONG password one second apart, then the
# right password, then a network that does not exist. Every status change is printed
# with its time and the raw driver code, so a wrong mapping in hal_esp32.sta_status()
# can be read straight off the output.
#
# What to watch:
#   - Wrong password: both attempts end in "wrong_password" and the second verdict arrives
#     less than 30 s after the first attempt started (SPEC 7 / 14). The second attempt is
#     expected to sit in "connecting" for 12 s: the driver still shows the old failure code.
#     If the raw code is not 15, 202 or 204 the result is "failed": note the code.
#   - Right password: "connected" within 15 s, an IP address and a DNS server are printed.
#   - Unknown network: "not_found" (raw 201) within about 5 s.
#   - Scan: the home network is in the list. The line "raw sta.scan() during an attempt"
#     is informational: it shows what the driver itself does mid-connect (expected: an
#     empty list or an OSError), which is why hal.wifi_scan() answers None in that state.
import json
import time

import network
from petfeeder.hal_esp32 import HAL

hal = HAL()
sta = network.WLAN(network.STA_IF)
results = []


def attempt(label, ssid, password, probe_scan=False, limit_ms=20000):
    print("-- %s" % label)
    t0 = time.ticks_ms()
    hal.sta_connect(ssid, password)
    last = None
    while True:
        status = hal.sta_status()
        ms = time.ticks_diff(time.ticks_ms(), t0)
        if status != last:
            print("   %6d ms  %-15s raw %d" % (ms, status, sta.status()))
            last = status
        if status != "connecting" or ms > limit_ms:
            return status, ms
        if probe_scan and ms > 1000:
            probe_scan = False
            try:
                raw = "%d entries" % len(sta.scan())
            except OSError as e:
                raw = repr(e)
            print("   raw sta.scan() during an attempt -> %s; hal.wifi_scan() -> %s" % (raw, hal.wifi_scan()))
        time.sleep_ms(100)


def verdict(name, ok, detail):
    results.append("%s %s (%s)" % (name, "PASS" if ok else "FAIL", detail))
    print("   => " + results[-1])


def main():
    try:
        with open("/settings.json") as f:
            wifi = json.load(f)["wifi"]
        ssid, password = wifi["ssid"], wifi["password"]
    except (OSError, ValueError, KeyError):
        ssid = ""
    if not ssid:
        results.append("SKIPPED: no saved network in settings.json")
        return
    print("device id %s, home network %r" % (hal.device_id(), ssid))
    hal.wifi_init("petfeeder")

    print("-- scan")
    t0 = time.ticks_ms()
    nets = hal.wifi_scan()
    print("   %d networks in %d ms" % (len(nets or ()), time.ticks_diff(time.ticks_ms(), t0)))
    verdict("scan", nets is not None and ssid in [n[0] for n in nets], "home network listed")

    if password:
        t0 = time.ticks_ms()
        first, _ = attempt("wrong password, attempt 1", ssid, password + "x")
        hal.sta_disconnect()
        time.sleep_ms(1000)
        second, _ = attempt("wrong password, attempt 2", ssid, password + "x", probe_scan=True)
        total = time.ticks_diff(time.ticks_ms(), t0)
        hal.sta_disconnect()
        verdict("wrong_password", first == second == "wrong_password" and total < 30000,
                "%s, %s, %d ms in total" % (first, second, total))
    else:
        print("-- open network: no wrong-password check")

    status, ms = attempt("right password", ssid, password)
    print("   ip %s, dns %s" % (hal.sta_ip(), hal.dns_server()))
    verdict("connect", status == "connected" and ms < 15000 and hal.dns_server() is not None,
            "%s in %d ms" % (status, ms))
    hal.sta_disconnect()
    time.sleep_ms(1000)

    status, ms = attempt("network that does not exist", "petfeeder-no-such-net", "whatever1")
    hal.sta_disconnect()
    verdict("not_found", status == "not_found", "%s in %d ms" % (status, ms))


main()
print("RESULT wifi_check: " + "; ".join(results))
with open("/ondevice.log", "a") as f:
    f.write("wifi_check: " + "; ".join(results) + "\n")
