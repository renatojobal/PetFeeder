# Shared helpers of the API / app unit tests: a real feeder (every service, wired by
# app.build) on the simulator HAL, driven through Api.dispatch without any socket.
import asyncio
import json
import os
import time
import unittest

from hal_sim import HAL
from tmp_kit import tmpdir  # noqa: F401  (test_app imports it from here)
from petfeeder import app, httpd
from petfeeder.auth import Auth
from petfeeder.settings import Settings

WIFI_PW = "periquito2024"
PIN = "4821"
T0 = 1812535200              # 2027-06-09 10:00:00 UTC, well after MIN_VALID


class WrapHAL(HAL):
    """The simulator HAL with the tick counter of the ESP32: 30 bits, so it wraps every
    12.4 days and ticks_diff() is only right for spans under half of that."""
    PERIOD = 1 << 30

    def ticks_ms(self):
        return (time.ticks_ms() + self._tick_off) % self.PERIOD

    def ticks_diff(self, a, b):
        half = self.PERIOD // 2
        return (a - b + half) % self.PERIOD - half


def run(coro):
    asyncio.new_event_loop()
    return asyncio.run(coro)


def keys_of(obj, out):
    """Every dict key anywhere inside a JSON value."""
    if isinstance(obj, dict):
        for k in obj:
            out.add(k)
            keys_of(obj[k], out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            keys_of(v, out)
    return out


class ApiCase(unittest.TestCase):
    """make() builds a feeder in the wanted mode; call() is one request through dispatch.
    Every answer is checked for secrets on the way (SPEC 8, last rule)."""
    name = "api"
    hal_cls = HAL                 # WrapHAL in the tests about a tick counter that wraps

    def new_hal(self, data_dir, speed, rtc_lost):
        hal = self.hal = self.hal_cls(data_dir, motor_speed=speed, rtc_lost=rtc_lost)
        hal.connect_ms = 0
        hal.scan_ms = 0
        hal.reboots = 0

        def reboot():
            hal.reboots += 1
        hal.reboot = reboot
        return hal

    def power_cut(self, link=False, boot=1):
        """The same feeder after a power cut: flash kept, RAM and RTC lost. With the home
        router still down (link=False) a configured feeder is walked into fallback."""
        old = self.hal
        hal = self.new_hal(old._dir, old.motor_speed, True)
        hal.link = link
        ctx = self.ctx = app.build(hal, boot)
        self.api = ctx.api
        self.tokens = set()
        ctx.wifi.step()
        if ctx.wifi.mode == "setup":
            return ctx
        if link:
            ctx.wifi.step()
            self.assertTrue(ctx.wifi.sta_up)
        else:
            hal.advance(121)
            ctx.wifi.step()
            self.assertEqual((ctx.wifi.mode, ctx.wifi.ap_up), ("fallback", True))
        self.assertFalse(ctx.clock.ok)
        return ctx

    def make(self, mode="run", boot=0, rtc_lost=False, speed=100000, sched=None):
        hal = self.new_hal(tmpdir(self.name), speed, rtc_lost)
        if not rtc_lost:
            hal.set_time(T0)
        if mode != "setup" or boot >= 3:
            s = Settings(hal)
            s.load()
            s.data["wifi"] = {"ssid": "PERIQUITO", "password": WIFI_PW}
            s.data["pet"] = "Milo"
            s.data["tz"] = "America/Guayaquil"
            s.data["tz_offset_min"] = -300
            if sched is not None:
                s.data["schedule"]["feeds"] = sched
            Auth(hal, s).set_pin(PIN)
        ctx = self.ctx = app.build(hal, boot)
        self.api = ctx.api
        self.tokens = set()
        ctx.wifi.step()                            # radio init; setup: scan + AP
        if ctx.recovery or mode == "setup":
            self.assertEqual((ctx.wifi.mode, ctx.wifi.ap_up), ("setup", True))
            return ctx
        if mode in ("run", "tail"):
            ctx.wifi.step()
            self.assertTrue(ctx.wifi.sta_up)
        if mode in ("fallback", "tail"):
            hal.link = False
            ctx.wifi.step()
            hal.advance(121)
            ctx.wifi.step()
            self.assertEqual(ctx.wifi.mode, "fallback")
        if mode == "tail":                         # link back: run mode, AP still up for a while
            hal.link = True
            hal.advance(61)
            ctx.wifi.step()
            ctx.wifi.step()
            self.assertEqual((ctx.wifi.mode, ctx.wifi.ap_up), ("run", True))
        return ctx

    def req(self, method, path, body=None, token=None, host="petfeeder.local", via_ap=None, query=None):
        r = httpd.Request()
        r.method = method
        r.path = path
        r.host = host
        r.token = token
        if query:
            r.query = query
        if body is not None:
            r.ctype = "application/json"
            r.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        r.via_ap = self.hal.is_ap_peer(None) if via_ap is None else via_ap
        return r

    def call(self, method, path, body=None, token=None, **kw):
        out = self.api.dispatch(self.req(method, path, body, token, **kw))
        self.assertEqual(len(out), 3)
        status, payload, headers = out
        if isinstance(payload, (dict, list)):
            self.no_secrets(path, payload)
        return status, payload, headers

    def no_secrets(self, path, payload):
        d = self.ctx.settings.data
        text = json.dumps(payload)
        for k in ("password", "pin_salt", "pin_hash", "sessions", "hw", "in1", "watchdog_s"):
            self.assertNotIn(k, keys_of(payload, set()), "%s leaks the key %s" % (path, k))
        for secret in (d["wifi"]["password"], d["pin_salt"], d["pin_hash"], WIFI_PW):
            if secret:
                self.assertNotIn(secret, text, "%s leaks a secret" % path)
        if path != "/api/unlock":
            for t in list(d["sessions"]) + list(self.ctx.auth._volatile):
                self.assertNotIn(t, text, "%s leaks a session token" % path)

    def pump(self, seconds):
        """A scheduler tick, another one `seconds` later, then any feed it started runs
        out. Returns the feed log, newest first, as (seq, ts, x10, src, st)."""
        ctx = self.ctx

        async def body():
            ctx.sched.tick()
            self.hal.advance(seconds)
            ctx.sched.tick()
            await asyncio.sleep_ms(0)
            await ctx.feeder.wait()
            await asyncio.sleep_ms(0)
        run(body())
        return [(r[0], r[1], r[4], r[5], r[6]) for r in ctx.log.page(None, 50)[0]]

    def token(self, via_ap=False):
        st, p, _ = self.call("POST", "/api/unlock", {"pin": PIN}, via_ap=via_ap)
        self.assertEqual(st, 200)
        self.tokens.add(p["token"])
        return p["token"]
