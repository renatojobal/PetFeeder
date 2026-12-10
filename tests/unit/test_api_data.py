# Api.dispatch, second half: state, feeding, schedule, log, settings, notice, and the
# rule that no answer ever carries a secret. Helpers and the request plumbing: api_kit.py.
import asyncio
import json

from api_kit import ApiCase, PIN, T0, WIFI_PW, keys_of, run
from petfeeder import feedlog, motor

FEED_KEYS = ["cooldown_s", "eta_s", "pct", "portions", "sched_ts", "source", "started", "state"]
ROW_KEYS = ["off", "req", "seq", "src", "st", "ts", "x10"]
STEPS_PER_PORTION = 8 * 90 * 4096 // 360         # default portion_size 8


class StateTest(ApiCase):
    name = "api-state"

    def test_shape(self):
        feeds = [{"t": 420, "p": 2, "on": True}, {"t": 750, "p": 3, "on": False}, {"t": 1110, "p": 1, "on": True}]
        ctx = self.make("run", sched=feeds)
        tok = self.token()
        ctx.log.append(T0 - 3 * 3600, -300, 2, 20, 1, 0)           # 02:00 local today
        ctx.log.append(T0 - 6 * 3600, -300, 2, 0, 1, 2)            # 23:00 local yesterday
        ctx.log.append(T0 - 60, -300, 1, 10, 0, 0)
        st, p, _ = self.call("GET", "/api/state", token=tok)
        self.assertEqual(st, 200)
        self.assertEqual(sorted(p), ["clock_ok", "feed", "notice", "now", "off", "pet", "sched", "today", "version"])
        self.assertAlmostEqual(p["now"], T0, delta=5)
        self.assertEqual((p["off"], p["clock_ok"], p["pet"], p["notice"], p["version"]), (-300, True, "Milo", None, "2.0.0"))
        self.assertEqual(sorted(p["feed"]), FEED_KEYS)
        self.assertEqual(p["feed"], {"state": "idle", "source": 0, "portions": 0, "pct": 0, "eta_s": 0,
                                     "cooldown_s": 0, "started": 0, "sched_ts": 0})
        self.assertEqual(p["sched"], {"on": True, "feeds": [[420, 2], [1110, 1]]})     # enabled only
        self.assertEqual(p["today"], [
            {"seq": 1, "ts": T0 - 3 * 3600, "off": -300, "req": 2, "x10": 20, "src": 1, "st": 0},
            {"seq": 3, "ts": T0 - 60, "off": -300, "req": 1, "x10": 10, "src": 0, "st": 0}])

    def test_missed_rows_carry_the_reason_and_the_other_rows_do_not(self):
        # contract C1: flash keeps four "missed" statuses (2 off, 4 Stop, 5 busy, 6 clock);
        # the API shows all of them as st 2 plus "why" 0..3, on those rows only
        ctx = self.make("run")
        tok = self.token()
        self.assertEqual((feedlog.ST_OK, feedlog.ST_STOPPED, feedlog.ST_MISSED, feedlog.ST_ERROR,
                          feedlog.ST_SKIP_STOP, feedlog.ST_SKIP_BUSY, feedlog.ST_SKIP_CLOCK), (0, 1, 2, 3, 4, 5, 6))
        for i, status in enumerate((0, 1, 2, 3, 4, 5, 6)):
            ctx.log.append(T0 - 70 + i, -300, 2, 0 if feedlog.is_missed(status) else 20, 1, status)
        want = [(1, 0, None), (2, 1, None), (3, 2, 0), (4, 3, None), (5, 2, 1), (6, 2, 2), (7, 2, 3)]
        today = self.call("GET", "/api/state", token=tok)[1]["today"]
        self.assertEqual([(r["seq"], r["st"], r.get("why")) for r in today], want)
        entries = self.call("GET", "/api/log", token=tok)[1]["entries"]
        self.assertEqual([(r["seq"], r["st"], r.get("why")) for r in entries], want[::-1])
        for r in today + entries:
            self.assertEqual(sorted(r), sorted(ROW_KEYS + ["why"]) if r["st"] == 2 else ROW_KEYS, r)
        self.assertEqual(ctx.log.page(None, 1)[0][0][6], 6)        # the register itself keeps the reason

    def test_today_is_empty_while_the_clock_is_unknown(self):
        ctx = self.make("run", rtc_lost=True)
        tok = self.token()
        ctx.log.append(946684900, 0, 1, 10, 0, 0)
        p = self.call("GET", "/api/state", token=tok)[1]
        self.assertEqual((p["clock_ok"], p["today"]), (False, []))

    def test_today_is_capped_at_30_rows(self):
        ctx = self.make("run")
        for i in range(40):
            ctx.log.append(T0 - 400 + i, -300, 1, 10, 0, 0)
        p = self.call("GET", "/api/state", token=self.token())[1]
        self.assertEqual([r["seq"] for r in p["today"]], list(range(11, 41)))


class FeedTest(ApiCase):
    name = "api-feed"

    def test_feed_validation(self):
        ctx = self.make("run")
        tok = self.token()
        for body, field in ((b"", "body"), ({}, "portions"), ({"portions": 0}, "portions"), ({"portions": 6}, "portions"),
                            ({"portions": "2"}, "portions"), ({"portions": True}, "portions"),
                            ({"portions": 2.0}, "portions"), ({"portions": 2, "size": 3}, "size")):
            self.assertEqual(self.call("POST", "/api/feed", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        for body, field in (({}, "size"), ({"size": 0}, "size"), ({"size": 21}, "size"), ({"size": "8"}, "size"),
                            ({"size": 8, "portions": 1}, "portions")):
            self.assertEqual(self.call("POST", "/api/test-feed", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        self.assertFalse(ctx.feeder.busy)
        self.assertEqual(ctx.log.count, 0)

    def test_feed_progress_busy_then_cooldown(self):
        ctx = self.make("run", speed=300)
        tok = self.token()

        async def body():
            self.assertEqual(self.call("POST", "/api/feed", {"portions": 2}, tok)[:2], (202, {}))
            await asyncio.sleep_ms(20)
            p = self.call("GET", "/api/state", token=tok)[1]
            self.assertEqual((p["feed"]["state"], p["feed"]["source"], p["feed"]["portions"]), ("feeding", 0, 2))
            self.assertEqual((p["today"][-1]["st"], p["today"][-1]["req"]), (3, 2))    # write-ahead row
            self.assertEqual(self.call("POST", "/api/feed", {"portions": 1}, tok)[:2], (409, {"error": "busy"}))
            self.assertEqual(self.call("POST", "/api/test-feed", {"size": 3}, tok)[:2], (409, {"error": "busy"}))
            await ctx.feeder.wait()
            p = self.call("GET", "/api/state", token=tok)[1]
            self.assertEqual((p["feed"]["state"], p["today"][-1]["st"], p["today"][-1]["x10"]), ("cooldown", 0, 20))
            st, p, _ = self.call("POST", "/api/feed", {"portions": 1}, tok)
            self.assertEqual((st, p["error"]), (409, "cooldown"))
            self.assertTrue(28 <= p["cooldown_s"] <= 30)
            self.assertEqual(self.call("POST", "/api/test-feed", {"size": 3}, tok)[1]["error"], "cooldown")
            self.hal.advance(31)
            self.assertEqual(self.call("GET", "/api/state", token=tok)[1]["feed"]["state"], "idle")
            self.assertEqual(self.call("POST", "/api/feed", {"portions": 1}, tok)[0], 202)
            await ctx.feeder.wait()
        run(body())
        self.assertEqual(self.hal.back, 3 * STEPS_PER_PORTION)     # dispense direction is -1
        self.assertTrue(self.hal.released)

    def test_test_feed_uses_the_given_size_and_source(self):
        ctx = self.make("run")
        tok = self.token()

        async def body():
            self.assertEqual(self.call("POST", "/api/test-feed", {"size": 3}, tok)[:2], (202, {}))
            await ctx.feeder.wait()
        run(body())
        self.assertEqual(self.hal.back, 3 * 90 * 4096 // 360)
        self.assertEqual(ctx.settings.data["portion_size"], 8)     # the slider value was not saved
        row = self.call("GET", "/api/log", token=tok)[1]["entries"][0]
        self.assertEqual((row["src"], row["req"], row["x10"], row["st"]), (2, 1, 10, 0))

    def test_stop_ends_the_feed_and_cancels_queued_scheduled_feeds(self):
        ctx = self.make("run", speed=100)
        tok = self.token()

        async def body():
            self.assertEqual(self.call("POST", "/api/feed", {"portions": 5}, tok)[0], 202)
            await asyncio.sleep_ms(30)
            ctx.sched.tick()
            ctx.sched.pending.append((T0 - 10, 300, 2))            # a scheduled feed waiting for the feeder
            self.assertEqual(self.call("POST", "/api/stop", token=tok)[:2], (200, {}))
            await ctx.feeder.wait()
        run(body())
        self.assertEqual(ctx.sched.pending, [])
        rows = self.call("GET", "/api/log", token=tok)[1]["entries"]
        self.assertEqual([(r["src"], r["st"]) for r in rows], [(1, 2), (0, 1)])    # missed, then stopped early
        self.assertEqual((rows[0].get("why"), "why" in rows[1]), (1, False))       # ... because of the Stop
        self.assertLess(rows[1]["x10"], 50)
        self.assertEqual(self.call("POST", "/api/stop", token=tok)[:2], (200, {}))   # nothing running: still 200


class ScheduleTest(ApiCase):
    name = "api-sched"

    def test_get_and_put(self):
        ctx = self.make("run")
        tok = self.token()
        self.assertEqual(self.call("GET", "/api/schedule", token=tok)[:2], (200, {"on": True, "feeds": [], "max": 6}))
        body = {"on": False, "feeds": [{"t": 1110, "p": 1, "on": True}, {"t": 420, "p": 5, "on": False}]}
        want = {"on": False, "max": 6, "feeds": [{"t": 420, "p": 5, "on": False}, {"t": 1110, "p": 1, "on": True}]}
        self.assertEqual(self.call("PUT", "/api/schedule", body, tok)[:2], (200, want))
        self.assertEqual(self.call("GET", "/api/schedule", token=tok)[1], want)
        with open(self.hal.path("settings.json")) as f:
            self.assertEqual(json.load(f)["schedule"], {"on": False, "feeds": want["feeds"]})
        self.assertEqual(ctx.settings.data["schedule"]["feeds"], want["feeds"])

    def test_errors(self):
        ctx = self.make("run")
        tok = self.token()
        ok = {"t": 60, "p": 1, "on": True}
        seven = [{"t": i, "p": 1, "on": True} for i in range(7)]
        bad = (({"on": True, "feeds": [ok, {"t": 60, "p": 2, "on": False}]}, "duplicate_time", 1),
               ({"on": True, "feeds": seven}, "too_many", 6),
               ({"on": True, "feeds": [ok, {"t": 1440, "p": 1, "on": True}]}, "invalid", 1),
               ({"on": True, "feeds": [{"t": -1, "p": 1, "on": True}]}, "invalid", 0),
               ({"on": True, "feeds": [ok, ok2(p=0)]}, "invalid", 1),
               ({"on": True, "feeds": [ok, ok2(p=6)]}, "invalid", 1),
               ({"on": True, "feeds": [ok2(on=1)]}, "invalid", 0),
               ({"on": True, "feeds": [ok2(t="07:00")]}, "invalid", 0),
               ({"on": True, "feeds": [ok2(extra=1)]}, "invalid", 0),
               ({"on": True, "feeds": [{"t": 60, "p": 1}]}, "invalid", 0),
               ({"on": True, "feeds": ["x"]}, "invalid", 0),
               ({"on": "yes", "feeds": []}, "invalid", -1),
               ({"feeds": []}, "invalid", -1),
               ({"on": True}, "invalid", -1),
               ({"on": True, "feeds": {}}, "invalid", -1))
        for body, code, index in bad:
            self.assertEqual(self.call("PUT", "/api/schedule", body, tok)[:2], (400, {"error": code, "index": index}))
        for body, field in ((b"", "body"), (b"[]", "body"), ({"on": True, "feeds": [], "max": 9}, "max")):
            self.assertEqual(self.call("PUT", "/api/schedule", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        self.assertEqual(ctx.settings.data["schedule"], {"on": True, "feeds": []})


def ok2(**kw):
    f = {"t": 120, "p": 1, "on": True}
    f.update(kw)
    return f


class LogTest(ApiCase):
    name = "api-log"

    def test_paging_newest_first(self):
        ctx = self.make("run")
        tok = self.token()
        self.assertEqual(self.call("GET", "/api/log", token=tok)[:2], (200, {"entries": [], "more": False}))
        for i in range(120):
            ctx.log.append(T0 + i, -300, 1 + i % 5, 10, i % 3, i % 4)
        st, p, _ = self.call("GET", "/api/log", token=tok)
        self.assertEqual((st, p["more"], len(p["entries"])), (200, True, 50))
        self.assertEqual(sorted(p["entries"][0]), ROW_KEYS)
        self.assertEqual(p["entries"][0], {"seq": 120, "ts": T0 + 119, "off": -300, "req": 5, "x10": 10, "src": 2, "st": 3})
        self.assertEqual(p["entries"][1], {"seq": 119, "ts": T0 + 118, "off": -300, "req": 4, "x10": 10, "src": 1, "st": 2,
                                           "why": 0})
        self.assertEqual([e["seq"] for e in p["entries"]], list(range(120, 70, -1)))
        p = self.call("GET", "/api/log", token=tok, query={"before": "71", "limit": "50"})[1]
        self.assertEqual(([e["seq"] for e in p["entries"]], p["more"]), (list(range(70, 20, -1)), True))
        p = self.call("GET", "/api/log", token=tok, query={"before": "21"})[1]
        self.assertEqual(([e["seq"] for e in p["entries"]], p["more"]), (list(range(20, 0, -1)), False))
        p = self.call("GET", "/api/log", token=tok, query={"limit": "3"})[1]
        self.assertEqual(([e["seq"] for e in p["entries"]], p["more"]), ([120, 119, 118], True))
        p = self.call("GET", "/api/log", token=tok, query={"before": "1"})[1]
        self.assertEqual(p, {"entries": [], "more": False})

    def test_query_validation(self):
        self.make("run")
        tok = self.token()
        for query, field in (({"limit": "51"}, "limit"), ({"limit": "0"}, "limit"), ({"limit": "abc"}, "limit"),
                             ({"limit": ""}, "limit"), ({"limit": "-5"}, "limit"), ({"limit": "5.0"}, "limit"),
                             ({"before": "0"}, "before"), ({"before": "x"}, "before"), ({"before": ""}, "before"),
                             ({"before": "99999999999999999999"}, "before")):
            self.assertEqual(self.call("GET", "/api/log", token=tok, query=query)[:2],
                             (400, {"error": "invalid", "field": field}))


class SettingsTest(ApiCase):
    name = "api-settings"

    def test_get_shape(self):
        self.make("run")
        tok = self.token()
        st, p, _ = self.call("GET", "/api/settings", token=tok)
        self.assertEqual(st, 200)
        self.assertEqual(sorted(p), ["clock", "id", "motor", "pet", "portion_size", "sec_per_size", "tz",
                                     "tz_offset_min", "version", "wifi"])
        self.assertEqual((p["pet"], p["tz"], p["tz_offset_min"], p["portion_size"]), ("Milo", "America/Guayaquil", -300, 8))
        self.assertEqual((p["clock"]["ok"], p["clock"]["source"]), (True, "rtc"))
        self.assertAlmostEqual(p["clock"]["now"], T0, delta=5)
        self.assertEqual(p["motor"], {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
                                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30})
        self.assertEqual(p["wifi"], {"ssid": "PERIQUITO", "ip": "192.168.1.223", "host": "petfeeder.local"})
        self.assertEqual((p["version"], p["id"]), ("2.0.0", "3F2A"))
        self.assertEqual(motor.STEP_OVERHEAD_US, 150)
        self.assertAlmostEqual(p["sec_per_size"], 1024 * 1750 / 1000000, places=4)     # 90 degrees at 1600 + 150 us
        json.dumps(p)                                              # serialisable as it is

    def test_wifi_ip_is_null_while_offline(self):
        self.make("fallback")
        p = self.call("GET", "/api/settings", token=self.token())[1]
        self.assertEqual(p["wifi"], {"ssid": "PERIQUITO", "ip": None, "host": "petfeeder.local"})

    def test_put_partial_updates_and_returns_the_get_body(self):
        ctx = self.make("run")
        tok = self.token()
        st, p, _ = self.call("PUT", "/api/settings", {"pet": "  Luna ", "portion_size": 12,
                                                      "motor": {"antijam_on": True, "cooldown_s": 0}}, tok)
        self.assertEqual((st, p["pet"], p["portion_size"]), (200, "Luna", 12))
        self.assertEqual((p["motor"]["antijam_on"], p["motor"]["cooldown_s"], p["motor"]["step_delay_us"]), (True, 0, 1600))
        self.assertEqual(p, self.call("GET", "/api/settings", token=tok)[1])
        with open(self.hal.path("settings.json")) as f:
            saved = json.load(f)
        self.assertEqual((saved["pet"], saved["portion_size"], saved["motor"]["cooldown_s"]), ("Luna", 12, 0))
        self.assertEqual(self.call("PUT", "/api/settings", {}, tok)[0], 200)
        self.assertEqual(ctx.settings.data["hw"]["in1"], 19)

    def test_put_validation(self):
        ctx = self.make("run")
        tok = self.token()
        before = json.dumps(ctx.settings.data)
        bad = ((b"", "body"), (b"7", "body"), ({"hw": {"in1": 1}}, "hw"), ({"wifi": {"ssid": "x"}}, "wifi"),
               ({"pin_hash": ""}, "pin_hash"), ({"sessions": []}, "sessions"), ({"schedule": {}}, "schedule"),
               ({"notice": None}, "notice"), ({"pet": ""}, "pet"), ({"pet": "x" * 25}, "pet"),
               ({"tz": 5}, "tz"), ({"tz": "z" * 65}, "tz"), ({"tz_offset_min": 841}, "tz_offset_min"),
               ({"tz_offset_min": "0"}, "tz_offset_min"), ({"portion_size": 0}, "portion_size"),
               ({"portion_size": 21}, "portion_size"), ({"portion_size": 8.0}, "portion_size"),
               ({"portion_size": True}, "portion_size"), ({"motor": []}, "motor"),
               ({"motor": {"deg_per_size": 1}}, "deg_per_size"), ({"motor": {"step_delay_us": 899}}, "step_delay_us"),
               ({"motor": {"step_delay_us": 5001}}, "step_delay_us"), ({"motor": {"reverse": 1}}, "reverse"),
               ({"motor": {"antijam_on": "yes"}}, "antijam_on"), ({"motor": {"antijam_back_deg": 181}}, "antijam_back_deg"),
               ({"motor": {"antijam_every_deg": 14}}, "antijam_every_deg"),
               ({"motor": {"antijam_every_deg": 721}}, "antijam_every_deg"),
               ({"motor": {"antijam_back_deg": 46}}, "antijam_back_deg"),          # more than every (45)
               ({"motor": {"cooldown_s": 601}}, "cooldown_s"), ({"motor": {"cooldown_s": -1}}, "cooldown_s"),
               ({"pet": "Luna", "portion_size": 99}, "portion_size"))               # all or nothing
        for body, field in bad:
            self.assertEqual(self.call("PUT", "/api/settings", body, tok)[:2], (400, {"error": "invalid", "field": field}))
        self.assertEqual(json.dumps(ctx.settings.data), before)

    def test_timezone_change_resyncs_the_scheduler_and_nothing_else_does(self):
        ctx = self.make("run")
        tok = self.token()
        ctx.sched.tick()
        ctx.sched.last_check_ts = T0 - 5000                        # pretend the watermark is old
        self.call("PUT", "/api/settings", {"pet": "Luna", "portion_size": 3, "tz": "America/Guayaquil",
                                           "tz_offset_min": -300}, tok)
        self.assertEqual(ctx.sched.last_check_ts, T0 - 5000)
        self.call("PUT", "/api/settings", {"tz_offset_min": -240}, tok)
        self.assertAlmostEqual(ctx.sched.last_check_ts, T0, delta=5)
        ctx.sched.last_check_ts = T0 - 5000
        self.call("PUT", "/api/settings", {"tz": "Europe/Madrid"}, tok)
        self.assertAlmostEqual(ctx.sched.last_check_ts, T0, delta=5)
        ctx.sched.last_check_ts = T0 - 5000
        self.assertEqual(self.call("PUT", "/api/settings", {"tz": 9, "tz_offset_min": 60}, tok)[0], 400)
        self.assertEqual(ctx.sched.last_check_ts, T0 - 5000)

    def test_restore_motor(self):
        ctx = self.make("run")
        tok = self.token()
        self.call("PUT", "/api/settings", {"portion_size": 5, "motor": {"reverse": True, "step_delay_us": 3000,
                                                                        "cooldown_s": 5}}, tok)
        st, p, _ = self.call("POST", "/api/settings/restore-motor", token=tok)
        self.assertEqual(st, 200)
        self.assertEqual(p["motor"], {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
                                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30})
        self.assertEqual(p["portion_size"], 5)                     # only the motor block
        self.assertEqual(p, self.call("GET", "/api/settings", token=tok)[1])
        with open(self.hal.path("settings.json")) as f:
            self.assertEqual(json.load(f)["motor"]["step_delay_us"], 1600)

    def test_notice_dismiss(self):
        ctx = self.make("run")
        tok = self.token()
        ctx.settings.data["notice"] = "clock_reset"
        ctx.settings.save()
        self.assertEqual(self.call("GET", "/api/state", token=tok)[1]["notice"], "clock_reset")
        self.assertEqual(self.call("POST", "/api/notice/dismiss", token=tok)[:2], (200, {}))
        self.assertIsNone(self.call("GET", "/api/state", token=tok)[1]["notice"])
        with open(self.hal.path("settings.json")) as f:
            self.assertIsNone(json.load(f)["notice"])
        self.assertEqual(self.call("POST", "/api/notice/dismiss", token=tok)[:2], (200, {}))


class SecretsTest(ApiCase):
    name = "api-secrets"

    def test_no_answer_of_any_route_carries_a_secret(self):
        # call() checks each answer; here every route is hit, with and without a token,
        # with valid bodies where one exists, in the mode that has the most to leak.
        ctx = self.make("tail", sched=[{"t": 480, "p": 2, "on": True}])
        tok = self.token(via_ap=False)
        self.token(via_ap=True)
        d = ctx.settings.data
        seen = []

        async def body():
            for t in (None, tok):
                for method, path, b in (
                        ("GET", "/api/hello", None), ("POST", "/api/unlock", {"pin": "0000"}),
                        ("POST", "/api/time", {"now": T0 + 9, "tz": d["tz"], "tz_offset_min": -300}),
                        ("GET", "/api/wifi/scan", None), ("GET", "/api/wifi/status", None),
                        ("POST", "/api/setup", {"ssid": "PERIQUITO", "password": WIFI_PW}),
                        ("POST", "/api/wifi/retry", None), ("GET", "/api/state", None),
                        ("POST", "/api/feed", {"portions": 1}), ("POST", "/api/stop", None),
                        ("GET", "/api/schedule", None), ("PUT", "/api/schedule", {"on": True, "feeds": []}),
                        ("GET", "/api/log", None), ("GET", "/api/settings", None),
                        ("PUT", "/api/settings", {"pet": "Luna"}), ("POST", "/api/settings/restore-motor", None),
                        ("POST", "/api/pin", {"current": "0000", "new": "1111"}),
                        ("POST", "/api/notice/dismiss", None),
                        ("POST", "/api/wifi/connect", {"ssid": "PERIQUITO", "password": WIFI_PW})):
                    st, p, _ = self.call(method, path, b, t)
                    seen.append(p)
            await ctx.feeder.wait()
        run(body())
        self.assertEqual(len(seen), 38)
        # the checker itself: it does catch a leak
        self.assertTrue(d["wifi"]["password"] and d["pin_salt"] and d["pin_hash"] and d["sessions"])
        for leak in ({"wifi": d["wifi"]}, {"x": [d["pin_hash"]]}, {"hw": 1}, {"s": d["sessions"][0]}, {"a": {"pin_salt": ""}}):
            with self.assertRaises(AssertionError):
                self.no_secrets("/x", leak)
        self.assertEqual(keys_of({"a": [{"b": 1}], "c": {"d": {}}}, set()), {"a", "b", "c", "d"})
