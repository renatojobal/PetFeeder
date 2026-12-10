# Api.dispatch against the real services on the simulator HAL: routing, the auth matrix
# of SPEC 10 per mode, the captive redirect, hello, PIN / sessions, time, setup and WiFi.
# (State, feeding, schedule, log and settings are in test_api_data.py.)
import asyncio
import binascii
import hashlib
import json

from api_kit import ApiCase, PIN, T0, WIFI_PW, WrapHAL, run
from petfeeder import app

SETUP = {"ssid": "PERIQUITO", "password": WIFI_PW, "pet": " Milo ", "tz": "America/Guayaquil",
         "tz_offset_min": -300, "pin": "1379", "now": T0 + 50}

# (method, path, modes in which it answers without a token); "ap" = whenever the AP is up
ROUTES = (
    ("GET", "/", "all"), ("GET", "/api/hello", "all"), ("POST", "/api/unlock", "all"),
    ("POST", "/api/time", ("setup", "fallback")), ("GET", "/api/wifi/scan", ("setup",)),
    ("POST", "/api/setup", "all"), ("POST", "/api/wifi/connect", ()),
    ("POST", "/api/wifi/retry", ("fallback",)), ("GET", "/api/wifi/status", ("setup", "fallback", "tail")),
    ("POST", "/api/wifi/reset", ()), ("GET", "/api/state", ()), ("POST", "/api/feed", ()),
    ("POST", "/api/test-feed", ()), ("POST", "/api/stop", ()), ("GET", "/api/schedule", ()),
    ("PUT", "/api/schedule", ()), ("GET", "/api/log", ()), ("GET", "/api/settings", ()),
    ("PUT", "/api/settings", ()), ("POST", "/api/settings/restore-motor", ()), ("POST", "/api/pin", ()),
    ("POST", "/api/notice/dismiss", ()),
)


class AuthMatrixTest(ApiCase):
    name = "api-auth"

    def matrix(self, mode, token=None):
        """Every route once with an empty body; returns {(method, path): status}."""
        out = {}
        for method, path, _ in ROUTES:
            body = None if method == "GET" else {}
            out[(method, path)] = self.call(method, path, body, token, via_ap=False)[0]
        return out

    def check_public(self, mode, token=None):
        got = self.matrix(mode, token)
        for method, path, public in ROUTES:
            want_open = public == "all" or mode in public
            is_401 = got[(method, path)] == 401
            self.assertEqual(is_401, not want_open, "%s %s in %s -> %d" % (method, path, mode, got[(method, path)]))

    def test_route_table_is_exactly_the_one_of_spec_10(self):
        self.make("run")
        have = sorted((m, p) for p in self.api._routes for m in self.api._routes[p])
        self.assertEqual(have, sorted((m, p) for m, p, _ in ROUTES))
        self.assertEqual(len(have), 22)

    def test_setup_mode_without_token(self):
        self.make("setup")
        self.check_public("setup")

    def test_run_mode_without_token(self):
        self.make("run")
        self.assertFalse(self.ctx.wifi.ap_up)
        self.check_public("run")

    def test_run_mode_with_the_ap_tail_without_token(self):
        self.make("tail")
        self.check_public("tail")
        self.ctx.wifi._ap_stop()                     # AP gone: wifi/status needs the token again
        self.assertEqual(self.call("GET", "/api/wifi/status")[0], 401)

    def test_fallback_without_token(self):
        self.make("fallback")
        self.check_public("fallback")

    def test_unknown_token_counts_as_no_token(self):
        self.make("run")
        self.check_public("run", token="00112233445566778899aabbccddeeff")
        st, p, _ = self.call("GET", "/api/state", token="nope")
        self.assertEqual((st, p), (401, {"error": "auth"}))

    def test_a_near_miss_token_is_no_token(self):
        # FS-7: the bearer token must match exactly, persisted (LAN) and volatile (AP) alike
        self.make("tail")
        for via_ap in (False, True):
            tok = self.token(via_ap=via_ap)
            self.assertEqual(self.call("GET", "/api/state", token=tok, via_ap=via_ap)[0], 200)
            for bad in (tok[:8], tok[:-1], tok + "0", tok[1:], tok + tok, " " + tok):
                st, p, _ = self.call("GET", "/api/state", token=bad, via_ap=via_ap)
                self.assertEqual((st, p), (401, {"error": "auth"}), bad)
                self.assertFalse(self.call("GET", "/api/hello", token=bad, via_ap=via_ap)[1]["authed"])
            if tok.upper() != tok:
                self.assertEqual(self.call("POST", "/api/feed", {"portions": 1}, tok.upper(), via_ap=via_ap)[0], 401)
        self.assertFalse(self.ctx.feeder.busy)

    def test_a_valid_token_opens_every_route_in_every_mode(self):
        for mode, boot in (("run", 0), ("fallback", 0), ("tail", 0), ("run", 3)):
            ctx = self.make(mode, boot=boot)
            if boot == 3:
                self.assertEqual(ctx.wifi.mode, "setup")          # recovery: old tokens still work
                ctx.auth.settings.data["sessions"].append("feedfacefeedfacefeedfacefeedface")
                tok = "feedfacefeedfacefeedfacefeedface"
            else:
                tok = self.token()
            got = self.matrix(mode, tok)
            for key in got:
                self.assertNotEqual(got[key], 401, "%s %s with a token in %s" % (key[0], key[1], mode))
            # with empty bodies nothing was started, except the reset task of this route
            self.assertFalse(ctx.feeder.busy)
            self.assertEqual(got[("POST", "/api/wifi/reset")], 200)
            self.assertIsNotNone(self.api._reset)
            asyncio.new_event_loop()                 # drops that task before it can fire

    def test_unknown_path_is_404_and_wrong_method_is_405(self):
        self.make("run")
        tok = self.token()
        for t in (None, tok):
            self.assertEqual(self.call("GET", "/api/nope", token=t)[:2], (404, {"error": "not_found"}))
            self.assertEqual(self.call("GET", "/index.html", token=t)[0], 404)
            self.assertEqual(self.call("POST", "/api/state", {}, token=t)[0], 405)
            self.assertEqual(self.call("GET", "/api/feed", token=t)[0], 405)
            self.assertEqual(self.call("DELETE", "/api/schedule", token=t)[0], 405)
            self.assertEqual(self.call("HEAD", "/", token=t)[0], 405)

    def test_add_route_public_token_and_conditional(self):
        ctx = self.make("run")
        flag = [False]
        self.api.add_route("GET", "/x/public", lambda r: (200, {"a": 1}), "public")
        self.api.add_route("GET", "/x/token", lambda r: (200, {"a": 2}, {"X-Y": "z"}), "token")
        self.api.add_route("GET", "/x/cond", lambda r: (200, None), lambda c: c is ctx and flag[0])
        self.assertEqual(self.call("GET", "/x/public"), (200, {"a": 1}, None))
        self.assertEqual(self.call("GET", "/x/token")[0], 401)
        self.assertEqual(self.call("GET", "/x/token", token=self.token()), (200, {"a": 2}, {"X-Y": "z"}))
        self.assertEqual(self.call("GET", "/x/cond")[0], 401)
        flag[0] = True
        self.assertEqual(self.call("GET", "/x/cond"), (200, None, None))
        self.assertEqual(self.call("POST", "/x/cond", {})[0], 405)


class CaptiveTest(ApiCase):
    name = "api-captive"

    def test_foreign_host_is_redirected_while_the_ap_is_up(self):
        ctx = self.make("setup")
        for path in ("/", "/generate_204", "/hotspot-detect.html", "/api/state", "/api/hello"):
            for host in ("connectivitycheck.gstatic.com", "captive.apple.com", "example.com", "", "10.0.0.7"):
                st, p, h = self.call("GET", path, host=host)
                self.assertEqual((st, p, h), (302, None, {"Location": "http://192.168.4.1/"}))
        for host in ("192.168.4.1", "petfeeder.local", "petfeeder", "localhost", "127.0.0.1"):
            self.assertEqual(self.call("GET", "/api/hello", host=host)[0], 200)
        self.assertTrue(ctx.wifi.ap_up)
        # the rule is about the AP's own clients: nobody else can be captive (SPEC 7, NS-K5)
        self.assertEqual(self.call("GET", "/api/hello", host="example.com", via_ap=True)[0], 302)
        self.assertEqual(self.call("GET", "/api/hello", host="example.com", via_ap=False)[0], 200)

    def test_sta_ip_is_ours_during_fallback_tail(self):
        self.make("tail")
        self.assertEqual(self.hal.sta_ip(), "192.168.1.223")
        self.assertEqual(self.call("GET", "/api/hello", host="192.168.1.223", via_ap=True)[0], 200)
        self.assertEqual(self.call("GET", "/api/hello", host="192.168.1.99", via_ap=True)[0], 302)

    def test_home_wifi_clients_are_not_redirected_while_the_ap_is_up(self):
        # NS-K5: during the AP tail a LAN client that used a router-given name got a
        # 302 to 192.168.4.1, which it cannot reach, for every path and with a token.
        ctx = self.make("tail")
        tok = self.token(via_ap=False)
        self.assertTrue(ctx.wifi.ap_up)
        to_page = (302, None, {"Location": "http://192.168.4.1/"})
        for host in ("petfeeder.lan", "petfeeder.local.", "petfeeder.fritz.box", "evil.example", ""):
            self.assertEqual(self.call("GET", "/api/state", token=tok, host=host, via_ap=False)[0], 200, host)
            self.assertEqual(self.call("GET", "/", host=host, via_ap=False)[0], 200, host)
            self.assertEqual(self.call("GET", "/nope", host=host, via_ap=False)[0], 404, host)
            self.assertEqual(self.call("GET", "/api/state", host=host, via_ap=False)[0], 401, host)   # auth still rules
            # the same name from a phone on our AP still leads to the page, token or not
            self.assertEqual(self.call("GET", "/api/state", token=tok, host=host, via_ap=True), to_page, host)
            self.assertEqual(self.call("GET", "/nope", host=host, via_ap=True), to_page, host)

    def test_no_host_check_once_the_ap_is_down(self):
        self.make("run")
        for host in ("example.com", "", "192.168.1.223", "feeder.lan"):
            self.assertEqual(self.call("GET", "/api/hello", host=host)[0], 200)
            self.assertEqual(self.call("GET", "/nope", host=host)[0], 404)
            # ... whatever the address looks like (a home LAN may use 192.168.4.x too)
            self.assertEqual(self.call("GET", "/api/hello", host=host, via_ap=True)[0], 200)

    def test_every_request_touches_the_wifi_idle_timer(self):
        ctx = self.make("setup")
        for args in (("GET", "/api/hello"), ("GET", "/nope"), ("GET", "/api/state")):
            self.hal.advance(50)
            self.assertGreaterEqual(ctx.wifi.idle_s(), 50)
            self.call(*args)
            self.assertLess(ctx.wifi.idle_s(), 5)
        self.hal.advance(50)
        self.call("GET", "/", host="example.com")       # the redirect counts too
        self.assertLess(ctx.wifi.idle_s(), 5)


class HelloTest(ApiCase):
    name = "api-hello"
    KEYS = ["ap_ssid", "armed", "authed", "clock_ok", "connect", "host", "id", "lock_s", "mode", "offline_s",
            "pet", "version", "via_ap", "wifi_ssid"]

    def test_fresh_feeder_in_setup(self):
        self.make("setup", rtc_lost=True)
        st, p, _ = self.call("GET", "/api/hello")
        self.assertEqual(st, 200)
        self.assertEqual(sorted(p), self.KEYS)
        self.assertEqual(p, {"mode": "setup", "pet": "", "authed": False, "lock_s": 0, "clock_ok": False, "armed": False,
                             "ap_ssid": "PetFeeder-3F2A", "wifi_ssid": "", "offline_s": None, "via_ap": True,
                             "connect": None, "host": "petfeeder.local", "version": "2.0.0", "id": "3F2A"})

    def test_run_mode_and_authed(self):
        self.make("run")
        p = self.call("GET", "/api/hello")[1]
        self.assertEqual((p["mode"], p["pet"], p["wifi_ssid"], p["clock_ok"]), ("run", "Milo", "PERIQUITO", True))
        self.assertEqual((p["authed"], p["via_ap"], p["offline_s"], p["connect"]), (False, False, None, None))
        self.assertTrue(self.call("GET", "/api/hello", token=self.token())[1]["authed"])
        self.assertFalse(self.call("GET", "/api/hello", token="bad")[1]["authed"])

    def test_armed_says_whether_any_scheduled_feed_can_fire(self):
        # RW-7: the screens that say "the schedule is still running" need to know there is one
        ctx = self.make("fallback", sched=[{"t": 480, "p": 2, "on": True}])
        sch = ctx.settings.data["schedule"]
        self.assertIs(self.call("GET", "/api/hello")[1]["armed"], True)
        sch["on"] = False
        self.assertIs(self.call("GET", "/api/hello")[1]["armed"], False)
        sch["on"] = True
        sch["feeds"][0]["on"] = False
        self.assertIs(self.call("GET", "/api/hello")[1]["armed"], False)
        sch["feeds"] = []
        self.assertIs(self.call("GET", "/api/hello")[1]["armed"], False)

    def test_lock_seconds(self):
        self.make("run")
        for _ in range(5):
            self.call("POST", "/api/unlock", {"pin": "0000"})
        p = self.call("GET", "/api/hello")[1]
        self.assertTrue(55 <= p["lock_s"] <= 60)
        self.hal.advance(61)
        self.assertEqual(self.call("GET", "/api/hello")[1]["lock_s"], 0)

    def test_fallback_reports_offline_seconds(self):
        self.make("fallback")
        p = self.call("GET", "/api/hello")[1]
        self.assertEqual((p["mode"], p["via_ap"], p["wifi_ssid"]), ("fallback", True, "PERIQUITO"))
        self.assertTrue(120 <= p["offline_s"] <= 125)

    def test_connect_is_only_shown_to_ap_clients(self):
        ctx = self.make("setup")
        self.assertEqual(self.call("POST", "/api/setup", SETUP)[0], 202)
        p = self.call("GET", "/api/hello", via_ap=True)[1]
        self.assertEqual(p["connect"], {"state": "connecting", "ssid": "PERIQUITO", "ip": None})
        self.assertIsNone(self.call("GET", "/api/hello", via_ap=False)[1]["connect"])
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        p = self.call("GET", "/api/hello", via_ap=True)[1]
        self.assertEqual(p["connect"], {"state": "connected", "ssid": "PERIQUITO", "ip": "192.168.1.223"})
        self.assertEqual((p["mode"], p["pet"]), ("run", "Milo"))

    def test_recovery_is_setup_mode_with_the_old_names(self):
        ctx = self.make("run", boot=3)
        self.assertTrue(ctx.recovery)
        p = self.call("GET", "/api/hello")[1]
        self.assertEqual((p["mode"], p["pet"], p["wifi_ssid"], p["offline_s"]), ("setup", "Milo", "PERIQUITO", None))


class PinTest(ApiCase):
    name = "api-pin"

    def test_unlock_validation_and_mode(self):
        self.make("run")
        for body, field in ((b"{nope", "body"), (b"[1]", "body"), ({}, "pin"), ({"pin": 4821}, "pin"),
                            ({"pin": None}, "pin"), ({"pin": PIN, "x": 1}, "x")):
            self.assertEqual(self.call("POST", "/api/unlock", body)[:2], (400, {"error": "invalid", "field": field}))
        self.assertEqual(self.call("POST", "/api/unlock")[:2], (400, {"error": "invalid", "field": "body"}))
        self.assertEqual(self.ctx.auth._wrong, 0)        # malformed requests are not PIN attempts
        self.make("setup")
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": PIN})[:2], (409, {"error": "mode"}))
        self.make("run", boot=3)                         # recovery: the old PIN opens nothing
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": PIN})[:2], (409, {"error": "mode"}))

    def test_wrong_pins_then_lock_then_unlock(self):
        self.make("run")
        for left in (4, 3, 2, 1):
            self.assertEqual(self.call("POST", "/api/unlock", {"pin": "0000"})[:2],
                             (401, {"error": "wrong_pin", "tries_left": left}))
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "12"})[:2], (429, {"error": "locked", "lock_s": 60}))
        st, p, _ = self.call("POST", "/api/unlock", {"pin": PIN})       # right PIN, but locked
        self.assertEqual((st, p["error"]), (429, "locked"))
        self.hal.advance(61)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "0000"})[:2],       # locks again at once,
                         (429, {"error": "locked", "lock_s": 120}))                   # for twice as long
        self.hal.advance(61)
        st, p, _ = self.call("POST", "/api/unlock", {"pin": PIN})
        self.assertEqual((st, p["error"]), (429, "locked"))
        self.assertTrue(55 <= p["lock_s"] <= 59, p)                                   # what is really left
        self.assertEqual(self.call("GET", "/api/hello")[1]["lock_s"], p["lock_s"])
        self.hal.advance(60)
        tok = self.token()
        self.assertEqual(len(tok), 32)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "0000"})[1]["tries_left"], 4)

    def test_lan_token_is_persisted_and_ap_token_is_volatile(self):
        ctx = self.make("tail")
        lan = self.token(via_ap=False)
        ap = self.token(via_ap=True)
        with open(self.hal.path("settings.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved["sessions"], [lan])
        self.assertEqual(self.call("GET", "/api/state", token=ap)[0], 200)
        self.hal.advance(31)
        ctx.wifi.step()                                  # AP tail over: on_ap_down drops the AP tokens
        self.assertFalse(ctx.wifi.ap_up)
        self.assertEqual(self.call("GET", "/api/state", token=ap)[0], 401)
        self.assertEqual(self.call("GET", "/api/state", token=lan)[0], 200)

    def test_ap_unlock_in_fallback_suspends_the_retries(self):
        ctx = self.make("fallback")
        self.assertIsNone(ctx.wifi._susp)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "0000"}, via_ap=True)[0], 401)
        self.assertIsNone(ctx.wifi._susp)                # only a successful unlock does it
        self.token(via_ap=True)
        self.assertIsNotNone(ctx.wifi._susp)
        kicks = self.hal.sta_kicks
        self.hal.advance(200)
        ctx.wifi.step()
        self.assertEqual(self.hal.sta_kicks, kicks)      # no automatic attempt while re-picking
        self.assertEqual(ctx.settings.data["sessions"], [])

    def test_lan_unlock_does_not_suspend(self):
        ctx = self.make("fallback")
        self.token(via_ap=False)
        self.assertIsNone(ctx.wifi._susp)

    def test_change_pin_validation(self):
        self.make("run")
        tok = self.token()
        for body, field in ((b"x", "body"), ({}, "current"), ({"current": 4821, "new": "1111"}, "current"),
                            ({"current": PIN}, "new"), ({"current": PIN, "new": "12345"}, "new"),
                            ({"current": PIN, "new": "12a4"}, "new"), ({"current": PIN, "new": 1234}, "new"),
                            ({"current": "0000", "new": "abcd"}, "new"), ({"current": PIN, "new": "1111", "z": 0}, "z")):
            self.assertEqual(self.call("POST", "/api/pin", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        self.assertEqual(self.ctx.auth._wrong, 0)        # an invalid new PIN spends no try
        self.assertEqual(self.call("POST", "/api/pin", {"current": PIN, "new": "1111"})[0], 401)

    def test_change_pin_shares_the_lockout_with_unlock(self):
        self.make("run")
        tok = self.token()
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "0000"})[1]["tries_left"], 4)
        self.assertEqual(self.call("POST", "/api/pin", {"current": "0000", "new": "1111"}, tok)[:2],
                         (403, {"error": "wrong_pin", "tries_left": 3}))
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "0000"})[1]["tries_left"], 2)
        self.assertEqual(self.call("POST", "/api/pin", {"current": "9999", "new": "1111"}, tok)[1]["tries_left"], 1)
        self.assertEqual(self.call("POST", "/api/pin", {"current": "9999", "new": "1111"}, tok)[:2],
                         (429, {"error": "locked", "lock_s": 60}))
        self.assertEqual(self.call("POST", "/api/pin", {"current": PIN, "new": "1111"}, tok)[0], 429)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": PIN})[0], 429)
        # the lock is about the PIN only: the token keeps working
        self.assertEqual(self.call("GET", "/api/state", token=tok)[0], 200)
        self.assertEqual(self.call("POST", "/api/stop", token=tok)[0], 200)
        self.hal.advance(61)
        self.assertEqual(self.call("POST", "/api/pin", {"current": PIN, "new": "1111"}, tok)[:2], (200, {}))

    def test_change_pin_keeps_the_caller_and_drops_the_others(self):
        self.make("run")
        mine = self.token()
        other = self.token()
        old_hash = self.ctx.settings.data["pin_hash"]
        self.assertEqual(self.call("POST", "/api/pin", {"current": PIN, "new": "7777"}, mine)[:2], (200, {}))
        self.assertNotEqual(self.ctx.settings.data["pin_hash"], old_hash)
        self.assertEqual(self.call("GET", "/api/state", token=mine)[0], 200)
        self.assertEqual(self.call("GET", "/api/state", token=other)[0], 401)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": PIN})[0], 401)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "7777"})[0], 200)


class TimeTest(ApiCase):
    name = "api-time"

    def body(self, **kw):
        b = {"now": T0 + 5000, "tz": "America/Guayaquil", "tz_offset_min": -300}
        b.update(kw)
        return b

    def test_validation(self):
        self.make("run")
        tok = self.token()
        bad = ((b"", "body"), (b"nope", "body"), ({}, "now"), (self.body(now=1767225599), "now"),
               (self.body(now="1800000000"), "now"), (self.body(now=1800000000.5), "now"),
               (self.body(now=True), "now"), (self.body(now=4102444801), "now"),
               (self.body(tz_offset_min=-721), "tz_offset_min"), (self.body(tz_offset_min=841), "tz_offset_min"),
               (self.body(tz_offset_min="0"), "tz_offset_min"), (self.body(tz=5), "tz"),
               (self.body(tz="x" * 65), "tz"), (self.body(extra=1), "extra"),
               ({"now": T0, "tz_offset_min": 0}, "tz"))
        for body, field in bad:
            self.assertEqual(self.call("POST", "/api/time", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        self.assertAlmostEqual(self.hal.now(), T0, delta=5)       # nothing was applied

    def test_setup_applies_only_while_the_clock_is_unknown(self):
        ctx = self.make("setup", rtc_lost=True)
        self.assertEqual(self.call("POST", "/api/time", self.body())[:2], (200, {"clock_ok": True, "applied": True}))
        self.assertEqual(ctx.clock.source, "phone")
        self.assertAlmostEqual(self.hal.now(), T0 + 5000, delta=5)
        self.assertEqual(self.call("POST", "/api/time", self.body(now=T0 + 90000))[:2],
                         (200, {"clock_ok": True, "applied": False}))
        self.assertAlmostEqual(self.hal.now(), T0 + 5000, delta=5)

    def test_token_applies_a_big_difference_without_recent_ntp(self):
        ctx = self.make("run")
        tok = self.token()
        self.assertFalse(self.call("POST", "/api/time", self.body(now=T0 + 100), tok)[1]["applied"])
        self.assertTrue(self.call("POST", "/api/time", self.body(now=T0 + 500), tok)[1]["applied"])
        self.assertAlmostEqual(self.hal.now(), T0 + 500, delta=5)
        ctx.clock.last_ntp_ticks = self.hal.ticks_ms()             # NTP worked a moment ago
        self.assertFalse(self.call("POST", "/api/time", self.body(now=T0 + 9000), tok)[1]["applied"])
        self.assertEqual(self.call("POST", "/api/time", self.body(now=T0 + 9000))[0], 401)

    def test_fallback_is_public_but_cannot_move_a_good_clock(self):
        self.make("fallback")
        st, p, _ = self.call("POST", "/api/time", self.body(now=T0 + 90000, tz_offset_min=-240))
        self.assertEqual((st, p), (200, {"clock_ok": True, "applied": False}))
        self.assertEqual(self.ctx.settings.data["tz_offset_min"], -300)

    def test_dst_offset_reaches_the_scheduler(self):
        ctx = self.make("run")
        tok = self.token()
        ctx.sched.tick()
        mark = ctx.sched.last_check_ts
        st, p, _ = self.call("POST", "/api/time", self.body(now=T0, tz_offset_min=-240), tok)
        self.assertEqual((st, p["applied"]), (200, False))
        self.assertEqual(ctx.settings.data["tz_offset_min"], -240)
        self.assertEqual(ctx.sched.last_check_ts, mark - 3600)     # watermark fixed in local time
        # another zone name changes nothing: that is PUT /api/settings
        self.call("POST", "/api/time", self.body(now=T0, tz="Europe/Madrid", tz_offset_min=120), tok)
        self.assertEqual((ctx.settings.data["tz"], ctx.settings.data["tz_offset_min"]), ("America/Guayaquil", -240))

    def test_clock_reset_notice_when_the_schedule_was_waiting(self):
        ctx = self.make("run", rtc_lost=True, sched=[{"t": 480, "p": 2, "on": True}])
        tok = self.token()
        self.assertIsNone(ctx.settings.data["notice"])
        self.assertTrue(self.call("POST", "/api/time", self.body(), tok)[1]["applied"])
        self.assertEqual(ctx.settings.data["notice"], "clock_reset")
        self.assertEqual(self.call("GET", "/api/state", token=tok)[1]["notice"], "clock_reset")

    def test_recovery_sets_the_clock_without_writing_settings(self):
        ctx = self.make("run", boot=3, rtc_lost=True, sched=[{"t": 480, "p": 2, "on": False}])
        with open(self.hal.path("settings.json"), "rb") as f:
            before = f.read()
        st, p, _ = self.call("POST", "/api/time", self.body(tz_offset_min=-240))
        self.assertEqual((st, p), (200, {"clock_ok": True, "applied": True}))
        self.assertAlmostEqual(self.hal.now(), T0 + 5000, delta=5)
        self.assertFalse(self.call("POST", "/api/time", self.body(now=T0 + 90000))[1]["applied"])
        with open(self.hal.path("settings.json"), "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual((ctx.settings.data["notice"], ctx.settings.data["tz_offset_min"]), (None, -300))

    # -- NS-1 / contract C2: without a session the clock is set only while nothing can fire --
    FEED = [{"t": 302, "p": 2, "on": True}]                       # 05:02 local = T0 + 120
    STEPS = 2 * 8 * 90 * 4096 // 360                              # two default portions

    def saved(self):
        with open(self.hal.path("settings.json"), "rb") as f:
            return f.read()

    def test_anonymous_time_cannot_repeat_a_feed_already_given(self):
        # Attack (a): power cut, RTC lost, router still down -> open AP. A stranger sets
        # the clock to 20 s before a feed that was given hours ago.
        self.make("run", sched=self.FEED)
        self.assertEqual(self.pump(125), [(1, T0 + 120, 20, 1, 0)])
        self.assertEqual(self.hal.back, self.STEPS)
        self.pump(3 * 3600)                                       # the feeder lives on for three hours
        ctx = self.power_cut()
        before = self.saved()
        self.assertEqual(self.call("GET", "/api/hello")[1]["authed"], False)
        st, p, _ = self.call("POST", "/api/time", self.body(now=T0 + 100))
        self.assertEqual((st, p), (200, {"clock_ok": False, "applied": False}))     # public, but not obeyed
        self.assertEqual(self.pump(25), [(1, T0 + 120, 20, 1, 0)])                   # no second feed
        self.assertEqual((self.hal.back, self.hal.fwd), (0, 0))
        self.assertEqual((ctx.clock.ok, ctx.clock.source), (False, "none"))
        self.assertEqual(self.saved(), before)
        self.assertEqual(self.call("POST", "/api/time", self.body(now=T0 + 100, tz_offset_min=-240))[1]["applied"], False)
        self.assertEqual(self.pump(200), [(1, T0 + 120, 20, 1, 0)])

    def test_anonymous_time_cannot_fire_a_feed_early(self):
        # Attack (b): the same stranger picks 20 s before a feed that is three hours away;
        # it used to be given at once and again at its real time after the clock was put right.
        ctx = self.make("fallback", rtc_lost=True, sched=[{"t": 482, "p": 2, "on": True}])     # 08:02 = T0 + 10920
        before = self.saved()
        body = {"now": T0 + 10900, "tz": "America/Guayaquil", "tz_offset_min": 840}
        st, p, _ = self.call("POST", "/api/time", body)
        self.assertEqual((st, p), (200, {"clock_ok": False, "applied": False}))
        self.assertEqual(self.pump(25), [])
        self.assertEqual(self.hal.back, 0)
        self.assertEqual(self.saved(), before)                    # nor did it move the timezone offset
        self.assertEqual((ctx.settings.data["tz_offset_min"], ctx.settings.data["notice"]), (-300, None))
        # the owner unlocks on the fallback screen: that phone's time counts
        tok = self.token(via_ap=True)
        st, p, _ = self.call("POST", "/api/time", self.body(now=T0), tok)
        self.assertEqual((st, p), (200, {"clock_ok": True, "applied": True}))
        self.assertEqual(ctx.settings.data["notice"], "clock_reset")
        self.assertEqual(self.pump(10900), [])
        self.assertEqual(self.pump(25), [(1, T0 + 10920, 20, 1, 0)])                 # once, at its real time
        self.assertEqual(self.pump(300), [(1, T0 + 10920, 20, 1, 0)])
        self.assertEqual(self.hal.back, self.STEPS)

    def test_anonymous_time_still_applies_while_no_feed_is_armed(self):
        idle = (None, [], [{"t": 302, "p": 2, "on": False}])
        for sched in idle:
            ctx = self.make("fallback", rtc_lost=True, sched=sched)
            self.assertEqual(self.call("POST", "/api/time", self.body())[:2], (200, {"clock_ok": True, "applied": True}))
            self.assertEqual(ctx.clock.source, "phone")
            self.assertAlmostEqual(self.hal.now(), T0 + 5000, delta=5)
            self.assertEqual(self.pump(200), [])
        # an enabled feed under a schedule that is switched off cannot fire either
        ctx = self.make("fallback", rtc_lost=True, sched=self.FEED)
        ctx.settings.data["schedule"]["on"] = False
        self.assertEqual(self.call("POST", "/api/time", self.body(now=T0 + 100))[1], {"clock_ok": True, "applied": True})
        self.assertEqual(self.pump(200), [])
        self.assertEqual(self.hal.back, 0)

    def unarmed_cut(self):
        """A feeder whose schedule is switched off, after a power cut with the router gone:
        fallback, no clock. Returns a function giving the true time."""
        ctx = self.make("run", sched=[{"t": 330, "p": 2, "on": True}])     # 05:30 local = T0 + 1800
        ctx.settings.data["schedule"]["on"] = False
        ctx.settings.save()
        self.pump(60)                                              # alive.bin: T0 + 60
        self.power_cut()
        hal = self.hal
        t0 = hal.ticks_ms()
        return lambda: T0 + 300 + hal.ticks_diff(hal.ticks_ms(), t0) // 1000

    def test_wrong_anonymous_time_while_unarmed_does_not_hide_feeds_armed_later(self):
        # RR-NET-1. Nobody needs a session to set an unknown clock while nothing is armed. A
        # stranger sets it 90 minutes ahead (or an offset an hour off); the owner unlocks, the
        # page corrects it, the owner switches the schedule on: 05:30 used to be skipped
        # without a row, because the watermark stayed where the wrong clock had put it.
        sched = {"on": True, "feeds": [{"t": 330, "p": 2, "on": True}]}
        for wrong_now, wrong_off, fixed in ((5400, -300, True), (0, -240, False)):
            true_now = self.unarmed_cut()
            ctx = self.ctx
            st, p, _ = self.call("POST", "/api/time", self.body(now=true_now() + wrong_now, tz_offset_min=wrong_off))
            self.assertEqual((st, p), (200, {"clock_ok": True, "applied": True}))
            self.assertEqual(self.pump(2), [])
            tok = self.token(via_ap=True)
            st, p, _ = self.call("POST", "/api/time", self.body(now=true_now()), tok)
            self.assertEqual((st, p), (200, {"clock_ok": True, "applied": fixed}))
            self.assertEqual(self.pump(1), [])
            self.assertEqual(ctx.settings.data["tz_offset_min"], -300)
            self.assertAlmostEqual(ctx.clock.now(), true_now(), delta=2)
            self.assertAlmostEqual(ctx.sched.last_check_ts, ctx.clock.now(), delta=2)    # not 90 / 60 minutes ahead
            self.assertEqual(self.call("PUT", "/api/schedule", sched, tok)[0], 200)
            self.assertEqual(self.pump(T0 + 1800 - true_now() - 10), [])
            self.assertEqual(self.pump(25), [(1, T0 + 1800, 20, 1, 0)])                  # given, at its time
            self.assertEqual(self.pump(2 * 3600), [(1, T0 + 1800, 20, 1, 0)])            # and only once
            self.assertEqual(self.hal.back, self.STEPS)

    def test_token_time_still_applies_with_feeds_armed(self):
        for mode in ("run", "fallback"):
            ctx = self.make(mode, rtc_lost=True, sched=self.FEED)
            tok = self.token(via_ap=mode == "fallback")
            if mode == "fallback":
                self.assertEqual(self.call("POST", "/api/time", self.body())[1], {"clock_ok": False, "applied": False})
            self.assertEqual(self.call("POST", "/api/time", self.body(), tok)[:2], (200, {"clock_ok": True, "applied": True}))
            self.assertAlmostEqual(self.hal.now(), T0 + 5000, delta=5)
            self.assertEqual(ctx.settings.data["notice"], "clock_reset")

    def test_recovery_with_feeds_armed_takes_the_time_only_from_a_session(self):
        # NS-K7: three power cycles open setup mode, not the scheduler
        ctx = self.make("run", boot=3, rtc_lost=True, sched=self.FEED)
        ctx.settings.data["sessions"].append("ab" * 16)
        ctx.settings.save()
        before = self.saved()
        self.assertTrue(ctx.recovery)
        st, p, _ = self.call("POST", "/api/time", self.body(now=T0 + 100, tz_offset_min=-240))
        self.assertEqual((st, p), (200, {"clock_ok": False, "applied": False}))
        self.assertEqual(self.pump(25), [])
        self.assertEqual(self.hal.back, 0)
        st, p, _ = self.call("POST", "/api/time", self.body(now=T0, tz_offset_min=-240), "ab" * 16)
        self.assertEqual((st, p), (200, {"clock_ok": True, "applied": True}))
        self.assertAlmostEqual(self.hal.now(), T0, delta=5)
        self.assertEqual(self.saved(), before)                    # still nothing written in recovery
        self.assertEqual((ctx.settings.data["notice"], ctx.settings.data["tz_offset_min"]), (None, -300))


class SetupTest(ApiCase):
    name = "api-setup"

    def body(self, **kw):
        b = dict(SETUP)
        b.update(kw)
        return b

    def test_every_field_is_validated(self):
        ctx = self.make("setup")
        bad = ((b"", "body"), (b"{", "body"), (self.body(ssid=""), "ssid"), (self.body(ssid="x" * 33), "ssid"),
               (self.body(ssid="ñ" * 17), "ssid"), (self.body(ssid=7), "ssid"),
               (self.body(password="1234567"), "password"), (self.body(password="p" * 64), "password"),
               (self.body(password=None), "password"), (self.body(pet="   "), "pet"),
               (self.body(pet="x" * 25), "pet"), (self.body(pet=3), "pet"), (self.body(tz=None), "tz"),
               (self.body(tz="z" * 65), "tz"), (self.body(tz_offset_min=900), "tz_offset_min"),
               (self.body(tz_offset_min=1.5), "tz_offset_min"), (self.body(now=1000), "now"),
               (self.body(now="now"), "now"), (self.body(pin="12a4"), "pin"), (self.body(pin="123"), "pin"),
               (self.body(pin=1379), "pin"), (self.body(pin="12345"), "pin"), (self.body(hw={}), "hw"),
               ({"ssid": "PERIQUITO", "password": WIFI_PW}, "pet"))       # the short form needs a pending setup
        for body, field in bad:
            self.assertEqual(self.call("POST", "/api/setup", body)[:2], (400, {"error": "invalid", "field": field}))
        self.assertFalse(ctx.wifi.has_pending())
        self.assertEqual(self.call("GET", "/api/wifi/status")[1]["state"], "idle")

    def test_only_in_setup_mode(self):
        for mode in ("run", "fallback"):
            self.make(mode)
            self.assertEqual(self.call("POST", "/api/setup", SETUP)[:2], (409, {"error": "mode"}))
            self.assertEqual(self.call("POST", "/api/setup", SETUP, self.token())[:2], (409, {"error": "mode"}))

    def test_setup_applies_the_time_and_commits_on_connect(self):
        ctx = self.make("setup", rtc_lost=True)
        self.assertEqual(self.call("POST", "/api/setup", SETUP)[:2], (202, {}))
        self.assertTrue(ctx.clock.ok)                              # `now` applied at once
        self.assertAlmostEqual(self.hal.now(), T0 + 50, delta=5)
        self.assertTrue(ctx.wifi.has_pending())
        self.assertFalse(ctx.settings.configured)                  # nothing committed yet
        self.assertEqual(self.call("GET", "/api/wifi/status")[1],
                         {"state": "connecting", "ssid": "PERIQUITO", "ip": None, "host": "petfeeder.local"})
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        d = ctx.settings.data
        self.assertEqual((ctx.wifi.mode, d["pet"], d["tz"], d["tz_offset_min"]), ("run", "Milo", "America/Guayaquil", -300))
        self.assertEqual(d["wifi"], {"ssid": "PERIQUITO", "password": WIFI_PW})
        with open(self.hal.path("settings.json")) as f:
            self.assertEqual(json.load(f), d)                      # committed to flash, no client needed
        st = self.call("GET", "/api/wifi/status")[1]
        self.assertEqual((st["state"], st["ip"]), ("connected", "192.168.1.223"))
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": PIN})[0], 401)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "1379"})[0], 200)
        self.assertEqual(self.call("POST", "/api/setup", SETUP)[0], 409)

    def retained(self):
        """Setup mode with a schedule to protect: access reset, then a power cut (RTC lost)."""
        ctx = self.make("run", sched=[{"t": 302, "p": 2, "on": True}])     # 05:02 local = T0 + 120
        ctx.settings.access_reset()
        ctx = self.power_cut(link=True)                              # the router is fine, the feeder forgot it
        self.assertEqual((ctx.wifi.mode, ctx.clock.ok, ctx.recovery), ("setup", False, False))
        return ctx

    def test_setup_with_feeds_armed_applies_the_time_only_at_the_commit(self):
        # contract C2: the `now` of an anonymous setup request waits until the feeder has
        # joined the WiFi with those credentials; then it is applied, as old as it has become
        ctx = self.retained()
        self.assertEqual(self.call("POST", "/api/time", {"now": T0 + 100, "tz": "America/Guayaquil",
                                                         "tz_offset_min": -300})[1], {"clock_ok": False, "applied": False})
        self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 100))[:2], (202, {}))
        self.assertFalse(ctx.clock.ok)                             # not at the request
        ctx.sched.tick()
        self.assertIsNone(ctx.sched.last_check_ts)
        self.assertEqual(ctx.log.count, 0)
        self.hal.advance(7)
        ctx.wifi.step()
        self.assertFalse(ctx.clock.ok)                             # nor while it is connecting
        ctx.wifi.step()
        self.assertEqual((ctx.wifi.mode, ctx.clock.ok, ctx.clock.source), ("run", True, "phone"))
        self.assertAlmostEqual(self.hal.now(), T0 + 107, delta=2)  # now + the 7 s it waited
        with open(self.hal.path("settings.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved, ctx.settings.data)
        self.assertEqual(saved["notice"], "clock_reset")          # the schedule had been paused
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "1379"})[0], 200)

    def test_short_form_retry_keeps_the_time_of_the_first_request(self):
        ctx = self.retained()
        self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 100, password="wrongwrong"))[0], 202)
        for _ in range(8):
            self.hal.advance(2)
            ctx.wifi.step()
        self.assertEqual(self.call("GET", "/api/wifi/status")[1]["state"], "wrong_password")
        self.assertFalse(ctx.clock.ok)
        self.hal.advance(44)                                       # 60 s since the first request
        self.assertEqual(self.call("POST", "/api/setup", {"ssid": "PERIQUITO", "password": WIFI_PW})[0], 202)
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual((ctx.wifi.mode, ctx.clock.ok), ("run", True))
        self.assertAlmostEqual(self.hal.now(), T0 + 162, delta=2)

    def test_setup_commit_is_right_however_old_the_pending_setup_is(self):
        # RR-NET-2: the age of the pending setup used to be one ticks_diff over the whole wait.
        # On the board ticks wrap every 12.4 days: after 6.2 days the time was not applied at
        # all, after 12.4 days it was applied 12.4 days short.
        self.hal_cls = WrapHAL
        for days in (0, 3, 7, 13, 20):
            ctx = self.retained()
            self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 100, password="wrongwrong"))[0], 202)
            for _ in range(8):
                self.hal.advance(2)
                ctx.wifi.step()
            self.assertEqual(self.call("GET", "/api/wifi/status")[1]["state"], "wrong_password")
            for _ in range(days * 4):                              # the wizard stays open that long
                self.hal.advance(21600)
                ctx.wifi.step()
            self.assertFalse(ctx.clock.ok)
            self.assertEqual(self.call("POST", "/api/setup", {"ssid": "PERIQUITO", "password": WIFI_PW})[0], 202)
            self.hal.advance(2)
            ctx.wifi.step()
            ctx.wifi.step()
            self.assertEqual((ctx.wifi.mode, ctx.clock.ok, ctx.clock.source), ("run", True, "phone"), days)
            self.assertAlmostEqual(self.hal.now(), T0 + 100 + 18 + days * 86400, delta=2)
            self.assertEqual(ctx.settings.data["notice"], "clock_reset")

    def test_a_new_full_setup_request_starts_its_age_over(self):
        ctx = self.retained()
        self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 100, password="wrongwrong"))[0], 202)
        for _ in range(8):
            self.hal.advance(2)
            ctx.wifi.step()
        self.hal.advance(3600)                                     # an hour later the wizard is run again
        ctx.wifi.step()
        self.hal.advance(5)                                        # (the request falls between two steps)
        self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 4000))[0], 202)
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual((ctx.wifi.mode, ctx.clock.ok), ("run", True))
        self.assertAlmostEqual(self.hal.now(), T0 + 4002, delta=1)

    def test_setup_commit_never_moves_a_clock_that_is_known(self):
        ctx = self.retained()
        self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 100))[0], 202)
        self.assertFalse(ctx.clock.ok)
        ctx.clock.set(T0 + 5000, "ntp")                            # something trusted got there first
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual((ctx.wifi.mode, ctx.clock.source), ("run", "ntp"))
        self.assertAlmostEqual(self.hal.now(), T0 + 5002, delta=2)
        self.assertIsNone(ctx.settings.data["notice"])

    def test_recovery_setup_with_feeds_armed_applies_the_time_at_the_commit(self):
        ctx = self.make("run", boot=3, rtc_lost=True, sched=[{"t": 302, "p": 2, "on": True}])
        self.assertEqual(self.call("POST", "/api/setup", self.body(now=T0 + 100))[0], 202)
        self.assertFalse(ctx.clock.ok)
        self.hal.advance(3)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual((ctx.recovery, ctx.clock.ok, ctx.clock.source), (False, True, "phone"))
        self.assertAlmostEqual(self.hal.now(), T0 + 103, delta=2)
        self.assertEqual(ctx.settings.data["notice"], "clock_reset")

    def test_wrong_password_then_retry_with_the_short_form(self):
        ctx = self.make("setup")
        self.assertEqual(self.call("POST", "/api/setup", self.body(password="wrongwrong"))[0], 202)
        for _ in range(8):                                         # two attempts, both wrong_password
            self.hal.advance(2)
            ctx.wifi.step()
        self.assertEqual(self.call("GET", "/api/wifi/status")[1]["state"], "wrong_password")
        self.assertEqual(self.call("GET", "/api/hello")[1]["connect"],
                         {"state": "wrong_password", "ssid": "PERIQUITO", "ip": None})
        self.assertFalse(ctx.settings.configured)
        self.assertEqual(ctx.wifi.mode, "setup")
        self.assertEqual(self.call("POST", "/api/setup", {"ssid": "PERIQUITO", "password": "short"})[1]["field"], "password")
        self.assertEqual(self.call("POST", "/api/setup", {"ssid": "PERIQUITO", "password": WIFI_PW})[0], 202)
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual((ctx.wifi.mode, ctx.settings.data["pet"]), ("run", "Milo"))
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "1379"})[0], 200)

    def test_recovery_setup_replaces_wifi_and_pin_and_ends_recovery(self):
        ctx = self.make("run", boot=3)
        old = ctx.settings.data["pin_hash"]
        self.assertEqual(self.call("POST", "/api/setup", self.body(ssid="VECINOS", password="vecinos123"))[0], 202)
        self.assertEqual(ctx.settings.data["pin_hash"], old)      # untouched until it connects
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertFalse(ctx.recovery)
        self.assertFalse(ctx.wifi.recovery)
        self.assertEqual((ctx.wifi.mode, ctx.settings.data["wifi"]["ssid"]), ("run", "VECINOS"))
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": "1379"}, via_ap=False)[0], 200)


class WifiTest(ApiCase):
    name = "api-wifi"

    def test_scan_shape_and_fresh(self):
        self.make("setup")
        st, p, _ = self.call("GET", "/api/wifi/scan")
        self.assertEqual(st, 200)
        self.assertEqual(p["networks"][0], {"ssid": "PERIQUITO", "rssi": -48, "secure": True})
        names = [n["ssid"] for n in p["networks"]]
        self.assertEqual(names, ["PERIQUITO", "VECINOS", "Cafe Libre", "<img src=x onerror=1>"])
        self.assertFalse(p["networks"][2]["secure"])
        count = self.hal.scan_count
        self.call("GET", "/api/wifi/scan")
        self.call("GET", "/api/wifi/scan", query={"fresh": "0"})
        self.assertEqual(self.hal.scan_count, count)               # kept list
        self.hal.advance(11)
        self.call("GET", "/api/wifi/scan", query={"fresh": "1"})
        self.assertEqual(self.hal.scan_count, count + 1)

    def test_connect_validation_and_mode(self):
        self.make("run")
        tok = self.token()
        for body, field in ((b"", "body"), ({}, "ssid"), ({"ssid": "", "password": ""}, "ssid"),
                            ({"ssid": "A", "password": "short"}, "password"), ({"ssid": "A"}, "password"),
                            ({"ssid": "A", "password": "", "pin": "1111"}, "pin")):
            self.assertEqual(self.call("POST", "/api/wifi/connect", body, tok)[:2],
                             (400, {"error": "invalid", "field": field}))
        self.assertEqual(self.call("GET", "/api/wifi/status", token=tok)[1],
                         {"state": "connected", "ssid": "PERIQUITO", "ip": "192.168.1.223", "host": "petfeeder.local"})
        self.make("run", boot=3)                                   # recovery is setup mode: use /api/setup
        self.ctx.settings.data["sessions"].append("ab" * 16)
        self.assertEqual(self.call("POST", "/api/wifi/connect", {"ssid": "A", "password": ""}, "ab" * 16)[:2],
                         (409, {"error": "mode"}))

    def test_repick_replaces_the_saved_network_only_on_success(self):
        ctx = self.make("fallback")
        tok = self.token(via_ap=True)
        self.hal.link = True
        self.assertEqual(self.call("POST", "/api/wifi/connect", {"ssid": "VECINOS", "password": "badbadbad"}, tok)[:2],
                         (202, {}))
        self.assertEqual(self.call("GET", "/api/wifi/status")[1]["state"], "connecting")
        for _ in range(8):
            self.hal.advance(2)
            ctx.wifi.step()
        self.assertEqual(self.call("GET", "/api/wifi/status")[1],
                         {"state": "wrong_password", "ssid": "VECINOS", "ip": None, "host": "petfeeder.local"})
        self.assertEqual(ctx.settings.data["wifi"]["ssid"], "PERIQUITO")
        self.assertEqual(self.call("POST", "/api/wifi/connect", {"ssid": "Cafe Libre", "password": ""}, tok)[0], 202)
        self.hal.advance(2)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual(ctx.wifi.mode, "run")
        with open(self.hal.path("settings.json")) as f:
            self.assertEqual(json.load(f)["wifi"], {"ssid": "Cafe Libre", "password": ""})
        self.assertEqual(self.call("GET", "/api/hello")[1]["connect"]["state"], "connected")

    def test_retry_forces_an_attempt_in_fallback(self):
        ctx = self.make("fallback")
        ctx.wifi.step()
        kicks = self.hal.sta_kicks
        self.hal.advance(20)
        self.assertEqual(self.call("POST", "/api/wifi/retry")[:2], (202, {}))
        self.assertEqual(self.hal.sta_kicks, kicks + 1)
        self.assertEqual(self.call("POST", "/api/wifi/retry")[:2], (202, {}))     # too soon: ignored
        self.assertEqual(self.hal.sta_kicks, kicks + 1)

    def test_retry_without_force_ends_the_pause_but_starts_no_attempt(self):
        # RW-6: "Feed by hand" after the PIN. The unlock from the feeder's own network paused the
        # tries at the saved WiFi; the page ends that pause without asking for an attempt at the
        # very moment the owner wants to feed over that network.
        ctx = self.make("fallback")
        ctx.wifi.step()
        self.hal.advance(20)
        tok = self.token(via_ap=True)
        self.assertIsNotNone(ctx.wifi._susp)
        kicks = self.hal.sta_kicks
        for body, field in ((b"{", "body"), (b"[]", "body"), ({"force": 0}, "force"), ({"force": "no"}, "force"),
                            ({"force": None}, "force"), ({"now": False}, "now")):
            self.assertEqual(self.call("POST", "/api/wifi/retry", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        self.assertIsNotNone(ctx.wifi._susp)
        self.assertEqual(self.call("POST", "/api/wifi/retry", {"force": False}, tok)[:2], (202, {}))
        self.assertIsNone(ctx.wifi._susp)
        self.assertEqual(self.hal.sta_kicks, kicks)                # 20 s after the last one, and still none
        ctx.wifi.step()
        self.assertEqual(self.hal.sta_kicks, kicks)
        self.hal.advance(41)                                       # the minute since the last attempt is over
        ctx.wifi.step()
        self.assertEqual(self.hal.sta_kicks, kicks + 1)            # the usual pace, not five minutes later
        self.hal.advance(20)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual(self.call("POST", "/api/wifi/retry", {"force": True})[:2], (202, {}))
        self.assertEqual(self.hal.sta_kicks, kicks + 2)            # with force (or no body): on the spot
        self.hal.advance(20)
        ctx.wifi.step()
        ctx.wifi.step()
        self.assertEqual(self.call("POST", "/api/wifi/retry", {})[:2], (202, {}))
        self.assertEqual(self.hal.sta_kicks, kicks + 3)

    def test_reset_answers_first_then_forgets_access_and_reboots(self):
        ctx = self.make("run", sched=[{"t": 480, "p": 2, "on": True}])
        tok = self.token()
        self.assertEqual(self.call("POST", "/api/wifi/reset")[0], 401)

        async def body():
            self.assertEqual(self.call("POST", "/api/wifi/reset", token=tok)[:2], (200, {}))
            self.assertEqual(self.call("POST", "/api/wifi/reset", token=tok)[:2], (200, {}))   # one task only
            await asyncio.sleep_ms(120)
            self.assertTrue(ctx.settings.configured)               # still inside the second
            self.assertEqual(self.hal.reboots, 0)
            self.assertEqual(self.call("GET", "/api/state", token=tok)[0], 200)
            self.hal.advance(1)
            await asyncio.sleep_ms(120)
        run(body())
        self.assertEqual(self.hal.reboots, 1)
        self.assertTrue(self.hal.released)
        with open(self.hal.path("settings.json")) as f:
            saved = json.load(f)
        self.assertEqual((saved["wifi"], saved["pin_hash"], saved["pin_salt"], saved["sessions"]),
                         ({"ssid": "", "password": ""}, "", "", []))
        self.assertEqual((saved["pet"], saved["tz"], saved["schedule"]["feeds"]),
                         ("Milo", "America/Guayaquil", [{"t": 480, "p": 2, "on": True}]))
        # what the next boot does with that file: setup mode, pet kept
        ctx2 = app.build(self.hal, 0)
        self.assertEqual((ctx2.wifi.mode, ctx2.settings.data["pet"]), ("setup", "Milo"))


class UiFileTest(ApiCase):
    name = "api-ui"

    def test_ui_file_with_an_etag_computed_once(self):
        self.make("run")
        path = self.hal.path("ui.gz")
        with open(path, "wb") as f:
            f.write(b"\x1f\x8b" + bytes(range(256)) * 9)
        self.hal.UI_PATH = path
        with open(path, "rb") as f:
            want = binascii.hexlify(hashlib.sha256(f.read()).digest()).decode()[:8]
        st, p, h = self.call("GET", "/")
        self.assertEqual((st, p, h), (200, ("file", path, want), None))
        with open(path, "wb") as f:
            f.write(b"changed")
        self.assertEqual(self.call("GET", "/")[1], ("file", path, want))     # not hashed again

    def test_missing_ui_is_a_small_html_page(self):
        self.make("run")
        self.hal.UI_PATH = self.hal.path("nope.gz")
        st, p, h = self.call("GET", "/")
        self.assertEqual(st, 200)
        self.assertTrue(isinstance(p, str))
        self.assertIn("not built", p)
        self.assertLess(len(p), 400)
        with open(self.hal.UI_PATH, "wb") as f:                    # appears later: picked up
            f.write(b"ui")
        self.assertEqual(self.call("GET", "/")[1][0], "file")

    def test_the_real_ui_path_of_the_simulator(self):
        self.make("setup")
        self.assertEqual(self.hal.UI_PATH, "micropython/www/index.html.gz")
        st, p, _ = self.call("GET", "/", host="192.168.4.1")
        self.assertEqual((st, p[0], len(p[2])), (200, "file", 8))
