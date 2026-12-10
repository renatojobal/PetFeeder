# app.py: the wiring done by build(), housekeeping (SPEC 13) and task supervision.
import asyncio
import json

import tmp_kit
from api_kit import ApiCase, PIN, T0, WIFI_PW, WrapHAL, run, tmpdir
from hal_sim import HAL
from petfeeder import app, feedlog, led


class BuildTest(ApiCase):
    name = "app-build"

    def test_ctx_has_every_service(self):
        ctx = self.make("setup")
        for name in ("hal", "settings", "clock", "log", "motor", "feeder", "sched", "wifi", "auth", "api", "recovery"):
            self.assertTrue(hasattr(ctx, name), name)
        self.assertIs(ctx.hal, self.hal)
        self.assertIs(ctx.api.ctx, ctx)
        self.assertEqual(self.hal.pins, (19, 21, 22, 23))          # stepper and LED come from settings hw
        self.assertEqual(self.hal.led_pin, 5)
        self.assertEqual(self.hal.led_code, led.SETUP)
        self.assertTrue(self.hal.released)
        self.assertIsNone(self.hal.wdt_timeout)                    # not armed by build

    def test_hw_pins_from_settings(self):
        self.make("run")
        d = self.ctx.settings.data
        d["hw"].update({"in1": 13, "in2": 12, "in3": 14, "in4": 27, "led": 2})
        self.ctx.settings.save()
        app.build(self.hal, 0)
        self.assertEqual((self.hal.pins, self.hal.led_pin), ((13, 12, 14, 27), 2))

    def test_callbacks_are_wired(self):
        ctx = self.make("tail")
        ctx.sched.tick()
        mark = ctx.sched.last_check_ts
        ctx.clock.on_offset_change(-300, -240)                     # -> sched.offset_changed
        self.assertEqual(ctx.sched.last_check_ts, mark - 3600)
        ctx.sched.pending.append((T0 - 5, 300, 2))
        ctx.feeder.on_stop()                                       # -> sched.cancel_pending
        self.assertEqual(ctx.sched.pending, [])
        self.assertEqual(ctx.log.page(None, 1)[0][0][5:], (1, feedlog.ST_SKIP_STOP))   # logged as missed (Stop)
        self.assertFalse(ctx.wifi.busy_check())
        ctx.feeder.busy = True
        self.assertTrue(ctx.wifi.busy_check())                     # no radio scan during a feed
        ctx.feeder.busy = False
        ap_token = self.token(via_ap=True)
        self.assertTrue(ctx.auth.check(ap_token))
        ctx.wifi._ap_stop()
        self.assertFalse(ctx.auth.check(ap_token))                 # volatile tokens die with the AP

    def test_recovery_needs_three_power_cycles_and_a_configured_feeder(self):
        self.make("run")
        with open(self.hal.path("settings.json"), "rb") as f:
            before = f.read()
        for boot, want in ((0, False), (1, False), (2, False), (3, True)):
            ctx = app.build(self.hal, boot)
            self.assertEqual((ctx.recovery, ctx.wifi.recovery), (want, want))
            self.assertEqual(ctx.wifi.mode, "setup" if want else "run")
        self.assertEqual(self.hal.led_code, led.ACK)
        kicks = self.hal.sta_kicks
        ctx.wifi.step()
        self.hal.advance(30)
        ctx.wifi.step()
        self.assertEqual(self.hal.sta_kicks, kicks)                # no STA attempt in recovery
        with open(self.hal.path("settings.json"), "rb") as f:
            self.assertEqual(f.read(), before)                     # byte-identical
        fresh = app.build(HAL(tmpdir("app-fresh")), 3)             # nothing to recover on a new feeder
        self.assertEqual((fresh.recovery, fresh.wifi.mode, self.hal.led_code), (False, "setup", led.ACK))
        self.assertEqual(fresh.hal.led_code, led.SETUP)

    def test_commit_writes_everything_with_one_save(self):
        ctx = self.make("run", boot=3)
        old_token = "ab" * 16
        ctx.settings.data["sessions"].append(old_token)
        saves = []
        real_save = ctx.settings.save

        def save():
            saves.append(1)
            real_save()
        ctx.settings.save = save
        pending = {"ssid": "VECINOS", "password": "vecinos123", "pet": "Luna", "tz": "Europe/Madrid",
                   "tz_offset_min": 120, "pin": "2468"}
        ctx.wifi.on_commit(pending)
        self.assertEqual(len(saves), 1)
        self.assertFalse(ctx.recovery)
        with open(self.hal.path("settings.json")) as f:
            d = json.load(f)
        self.assertEqual((d["wifi"], d["pet"], d["tz"], d["tz_offset_min"], d["sessions"]),
                         ({"ssid": "VECINOS", "password": "vecinos123"}, "Luna", "Europe/Madrid", 120, []))
        self.assertFalse(ctx.auth.check(old_token))
        self.assertEqual(ctx.auth.unlock(PIN)[1][0], "wrong_pin")
        self.assertIsNotNone(ctx.auth.unlock("2468")[0])


class CommitScheduleTest(ApiCase):
    """FS-2: the setup commit writes tz / tz_offset_min, which moves every feed time, so
    it has to tell the scheduler like the two other writers do (POST /api/time: DST in
    the same zone -> offset_changed; PUT /api/settings: explicit change -> resync)."""
    name = "app-commit"
    FEED = [{"t": 302, "p": 2, "on": True}]                    # 05:02 local; T0 is 05:00 at -300
    STEPS = 2 * 8 * 90 * 4096 // 360

    def pending(self, tz="America/Guayaquil", off=-300):
        return {"ssid": "PERIQUITO", "password": WIFI_PW, "pet": "Milo", "tz": tz, "tz_offset_min": off, "pin": "2468"}

    def to(self, ts):
        """Run the scheduler up to the wall-clock time `ts`; the log, newest first."""
        return self.pump(ts - self.hal.now())

    def setup_request(self, now, off):
        body = self.pending(off=off)
        body["now"] = now
        self.assertEqual(self.call("POST", "/api/setup", body)[:2], (202, {}))
        self.hal.advance(2)
        self.ctx.wifi.step()
        self.ctx.wifi.step()
        self.assertEqual((self.ctx.wifi.mode, self.ctx.recovery), ("run", False))
        self.assertEqual(self.ctx.settings.data["tz_offset_min"], off)

    def test_same_zone_clocks_back_does_not_repeat_the_feed(self):
        ctx = self.make("run", sched=self.FEED)
        given = [(1, T0 + 120, 20, 1, 0)]
        self.assertEqual(self.to(T0 + 125), given)                 # 05:02 at -300
        self.to(T0 + 1320)                                         # 05:22
        mark = ctx.sched.last_check_ts
        ctx.wifi.on_commit(self.pending(off=-360))                 # the wizard brings the winter offset: 04:22
        self.assertEqual(ctx.sched.last_check_ts, mark + 3600)     # the watermark stays put in local time
        self.assertEqual(self.to(T0 + 3725), given)                # 05:02 again, at -360: not fed again
        self.assertEqual(self.hal.back, self.STEPS)
        self.assertEqual(self.to(T0 + 5000), given)
        self.assertEqual(self.to(T0 + 3725 + 86400)[0], (2, T0 + 3720 + 86400, 20, 1, 0))     # tomorrow as usual
        self.assertEqual(ctx.log.count, 2)

    def test_same_zone_clocks_forward_logs_the_feed_that_was_jumped_over(self):
        ctx = self.make("run", sched=self.FEED)
        self.assertEqual(self.to(T0 + 10), [])                     # 05:00:10, the feed is two minutes away
        mark = ctx.sched.last_check_ts
        ctx.wifi.on_commit(self.pending(off=-240))                 # summer offset: it is 06:00:10
        self.assertEqual(ctx.sched.last_check_ts, mark - 3600)
        rows = self.to(T0 + 15)
        self.assertEqual([(r[0], r[1], r[2], r[3]) for r in rows], [(1, T0 + 120 - 3600, 0, 1)])
        self.assertTrue(feedlog.is_missed(rows[0][4]))             # never silently skipped
        self.assertEqual(len(self.to(T0 + 600)), 1)                # 05:02 at the old offset means nothing now
        self.assertEqual(self.hal.back, 0)
        self.assertEqual(self.to(T0 + 125 - 3600 + 86400)[0], (2, T0 + 120 - 3600 + 86400, 20, 1, 0))

    def test_another_zone_starts_over_from_now(self):
        ctx = self.make("run", sched=self.FEED)
        self.assertEqual(self.to(T0 + 10), [])
        ctx.wifi.on_commit(self.pending(tz="Europe/Madrid", off=120))      # 12:00 there; 05:02 was 7 h ago
        self.assertAlmostEqual(ctx.sched.last_check_ts, T0 + 10, delta=2)   # resync, not a 7 h shift
        self.assertEqual(self.to(T0 + 600), [])                    # no row for a feed that was never due here
        self.assertEqual(self.hal.back, 0)
        nxt = T0 + 120 - 420 * 60 + 86400                          # the next 05:02 in Madrid
        self.assertEqual(self.to(nxt - 5), [])
        self.assertEqual(self.to(nxt + 5), [(1, nxt, 20, 1, 0)])

    def test_unchanged_zone_and_offset_leave_the_watermark_alone(self):
        ctx = self.make("run", sched=self.FEED)
        self.to(T0 + 10)
        ctx.sched.last_check_ts = T0 - 5000                        # pretend it is old
        ctx.wifi.on_commit(self.pending())
        self.assertEqual(ctx.sched.last_check_ts, T0 - 5000)

    def test_recovery_setup_after_dst_ended_does_not_repeat_the_feed(self):
        # The reviewers' scenario: forgot-PIN recovery (three power cycles, clock unknown)
        # with a stored summer offset; the wizard's phone brings the winter one.
        self.make("run", sched=self.FEED)
        given = [(1, T0 + 120, 20, 1, 0)]
        self.assertEqual(self.to(T0 + 125), given)
        self.to(T0 + 725)                                          # alive.bin: 05:12
        ctx = self.power_cut(link=True, boot=3)
        self.assertTrue(ctx.recovery)
        self.setup_request(T0 + 1500, -360)                        # 05:25 by the old offset, really 04:25
        self.assertEqual((ctx.clock.ok, ctx.clock.source), (True, "phone"))
        self.assertEqual(self.to(T0 + 3725), given)                # 05:02 at -360 comes round: not again
        self.assertEqual(self.hal.back, 0)
        self.assertEqual(self.to(T0 + 5000), given)
        self.assertEqual(self.to(T0 + 3725 + 86400)[0], (2, T0 + 3720 + 86400, 20, 1, 0))

    def test_recovery_setup_after_dst_began_logs_the_feed_that_fell_in_the_gap(self):
        self.make("run", sched=self.FEED)
        self.hal.set_time(T0 - 4000)                               # 03:53 at -300, really 04:53
        self.to(T0 - 3400)                                         # alive.bin: 04:03 at -300 = 05:03 at -240
        ctx = self.power_cut(link=True, boot=3)
        self.setup_request(T0 - 3000, -240)                        # 05:10: the 05:02 feed is 8 minutes gone
        rows = self.to(T0 - 2990)
        self.assertEqual([(r[0], r[1], r[2], r[3]) for r in rows], [(1, T0 + 120 - 3600, 0, 1)])
        self.assertTrue(feedlog.is_missed(rows[0][4]))
        self.assertEqual(self.hal.back, 0)
        self.assertEqual(len(self.to(T0 + 600)), 1)


class HouseTest(ApiCase):
    name = "app-house"

    def test_watchdog_is_armed_after_5_s_and_fed_while_the_scheduler_lives(self):
        ctx = self.make("run")
        house = ctx.house
        self.assertEqual(house.tick_ms, 1000)
        self.hal.advance(4)
        ctx.sched.tick()
        house.tick()
        self.assertIsNone(self.hal.wdt_timeout)
        self.hal.advance(2)
        ctx.sched.tick()
        house.tick()
        self.assertEqual(self.hal.wdt_timeout, 60000)              # hw.watchdog_s * 1000
        feeds = self.hal.wdt_feeds
        self.assertGreater(feeds, 0)
        self.hal.advance(29)
        house.tick()
        self.assertEqual(self.hal.wdt_feeds, feeds + 1)            # stamp 29 s old: still fresh
        self.hal.advance(2)
        house.tick()
        house.tick()
        self.assertEqual(self.hal.wdt_feeds, feeds + 1)            # scheduler stuck: let the dog bite
        ctx.sched.tick()
        house.tick()
        self.assertEqual(self.hal.wdt_feeds, feeds + 2)

    def test_expired_pin_lock_is_forgotten_before_its_stamp_gets_a_tick_period_old(self):
        # RR-NET-3: only a request used to clear the stamp of a lock that had run out. Left
        # alone for one tick period (12.4 days on the board) it read as a fresh lock again.
        self.hal_cls = WrapHAL
        ctx = self.make("run")
        house = ctx.house
        for _ in range(5):
            self.assertIsNone(ctx.auth.unlock("0000")[0])
        self.assertEqual(ctx.auth.lock_s(), 60)
        self.hal.advance(30)
        house.tick()
        self.assertEqual(ctx.auth.lock_s(), 30)                    # a lock that still runs is left alone
        self.hal.advance(31)
        house.tick()                                               # housekeeping, no request at all
        self.assertIsNone(ctx.auth._lock_at)
        left = WrapHAL.PERIOD // 1000 - 61 + 20                    # 20 s into the next tick period
        while left > 0:
            n = 86400 if left > 86400 else left
            self.hal.advance(n)
            house.tick()
            left -= n
        self.assertEqual(self.call("GET", "/api/hello")[1]["lock_s"], 0)
        self.assertEqual(self.call("POST", "/api/unlock", {"pin": PIN})[0], 200)

    def test_scheduler_stamps_even_without_a_clock(self):
        ctx = self.make("run", rtc_lost=True)
        self.hal.advance(40)
        ctx.house.tick()
        self.assertEqual(self.hal.wdt_feeds, 0)
        ctx.sched.tick()
        ctx.house.tick()
        self.assertEqual(self.hal.wdt_feeds, 1)

    def test_watchdog_zero_disables_it(self):
        ctx = self.make("run")
        ctx.settings.data["hw"]["watchdog_s"] = 0
        self.hal.advance(10)
        ctx.house.tick()
        self.hal.advance(10)
        ctx.house.tick()
        self.assertIsNone(self.hal.wdt_timeout)

    def test_boot_counter_is_cleared_once_after_6_s(self):
        ctx = self.make("run")
        path = self.hal.path("boot.bin")

        def stored():
            with open(path, "rb") as f:
                return f.read()

        with open(path, "wb") as f:
            f.write(b"\x02")
        self.hal.advance(5)
        ctx.house.tick()
        self.assertEqual(stored(), b"\x02")
        self.hal.advance(1)
        ctx.house.tick()
        self.assertEqual(stored(), b"\x00")
        with open(path, "wb") as f:                                # only once per boot
            f.write(b"\x01")
        self.hal.advance(60)
        ctx.house.tick()
        self.assertEqual(stored(), b"\x01")

    def test_ntp_runs_when_the_link_comes_up(self):
        ctx = self.make("setup", rtc_lost=True)
        ctx.settings.data["wifi"] = {"ssid": "PERIQUITO", "password": WIFI_PW}
        ctx.auth.set_pin(PIN)
        ctx = self.ctx = app.build(self.hal, 0)                    # run mode, clock unknown
        ctx.clock.tick_ms = 2
        self.hal.ntp_up = True
        self.hal.ntp_offset = 5000

        async def body():
            ctx.house.tick()                                       # link still down: nothing to do
            await asyncio.sleep_ms(10)
            self.assertEqual(self.hal.udp_sent, [])
            ctx.wifi.step()
            ctx.wifi.step()
            self.assertTrue(ctx.wifi.sta_up)
            ctx.house.tick()
            await asyncio.sleep_ms(40)
            self.assertEqual((ctx.clock.ok, ctx.clock.source), (True, "ntp"))
            self.assertAlmostEqual(self.hal.now(), self.hal.real_now() + 5000, delta=3)
            sent = len(self.hal.udp_sent)
            ctx.house.tick()                                       # no edge, not due: no second sync
            await asyncio.sleep_ms(20)
            self.assertEqual(len(self.hal.udp_sent), sent)
            self.hal.advance(6 * 3600 + 5)                         # the 6-hour refresh
            ctx.house.tick()
            await asyncio.sleep_ms(40)
            self.assertGreater(len(self.hal.udp_sent), sent)
        run(body())

    def test_ntp_is_not_tried_while_the_link_is_down(self):
        ctx = self.make("run", rtc_lost=True)
        ctx.clock.tick_ms = 2
        ctx.clock.ntp_timeout_ms = 10
        ctx.house._sta = False

        async def body():
            ctx.house.tick()                                       # link up, no internet: one failed attempt
            await asyncio.sleep_ms(60)
            self.assertEqual((ctx.clock.ok, ctx.clock._fails), (False, 1))
            self.hal.link = False
            ctx.wifi.step()
            self.assertFalse(ctx.wifi.sta_up)
            self.hal.advance(31)                                   # the 30 s retry is due, but there is no link
            ctx.house.tick()
            await asyncio.sleep_ms(40)
            self.assertEqual(ctx.clock._fails, 1)
            self.hal.link = True
            self.hal.ntp_up = True
            ctx.wifi.step()
            ctx.wifi.step()
            self.assertTrue(ctx.wifi.sta_up)
            ctx.house.tick()                                       # link back: at once
            await asyncio.sleep_ms(60)
            self.assertEqual(ctx.clock.source, "ntp")
        run(body())

    def test_ntp_waits_for_the_feed_to_end(self):
        ctx = self.make("run", rtc_lost=True)
        ctx.clock.tick_ms = 2
        self.hal.ntp_up = True
        ctx.house._sta = False                                     # the link came up during a feed

        async def body():
            ctx.feeder.busy = True
            ctx.house.tick()
            ctx.house.tick()
            await asyncio.sleep_ms(30)
            self.assertEqual(self.hal.udp_sent, [])
            self.assertEqual(self.hal.led_code, led.FEEDING)
            ctx.feeder.busy = False
            ctx.house.tick()                                       # the edge was latched, not lost
            await asyncio.sleep_ms(40)
            self.assertEqual(ctx.clock.source, "ntp")
        run(body())

    def test_led_follows_the_state_and_is_only_written_on_change(self):
        ctx = self.make("run")
        writes = []
        real = self.hal.led_pattern

        def pattern(code):
            writes.append(code)
            real(code)
        self.hal.led_pattern = pattern
        house = ctx.house
        house.tick()
        house.tick()
        self.assertEqual(writes, [led.READY])
        ctx.feeder.busy = True
        house.tick()
        ctx.feeder.busy = False
        self.hal.link = False
        ctx.wifi.step()
        house.tick()
        house.tick()
        self.hal.advance(121)
        ctx.wifi.step()
        ctx.sched.tick()
        house.tick()
        self.assertEqual(writes, [led.READY, led.FEEDING, led.CONNECTING, led.ERROR])

    def test_recovery_shows_ack_for_2_s_then_setup(self):
        ctx = self.make("run", boot=3)
        self.assertEqual(self.hal.led_code, led.ACK)
        self.hal.advance(1)
        ctx.house.tick()
        self.assertEqual(self.hal.led_code, led.ACK)
        self.hal.advance(1)
        ctx.house.tick()
        self.assertEqual(self.hal.led_code, led.SETUP)

    def test_recovery_reboots_after_10_minutes_without_a_request(self):
        ctx = self.make("run", boot=3)
        with open(self.hal.path("settings.json"), "rb") as f:
            before = f.read()
        self.hal.advance(599)
        ctx.house.tick()
        self.assertEqual(self.hal.reboots, 0)
        self.call("GET", "/api/hello")                             # a request restarts the 10 minutes
        self.hal.advance(599)
        ctx.house.tick()
        self.assertEqual(self.hal.reboots, 0)
        self.hal.advance(2)
        ctx.feeder.busy = True                                     # never in the middle of a feed
        ctx.house.tick()
        self.assertEqual(self.hal.reboots, 0)
        ctx.feeder.busy = False
        ctx.house.tick()
        self.assertEqual(self.hal.reboots, 1)
        with open(self.hal.path("settings.json"), "rb") as f:
            self.assertEqual(f.read(), before)                     # the false trigger changed nothing
        again = app.build(self.hal, 0)                             # and the next boot is a normal one
        self.assertEqual((again.wifi.mode, again.recovery), ("run", False))

    def test_no_idle_reboot_outside_recovery(self):
        for mode in ("setup", "run", "fallback"):
            ctx = self.make(mode)
            self.hal.advance(3600)
            ctx.house.tick()
            self.assertEqual(self.hal.reboots, 0)

    def test_setup_commit_ends_the_recovery_timeout(self):
        ctx = self.make("run", boot=3)
        ctx.wifi.on_commit({"ssid": "VECINOS", "password": "vecinos123", "pet": "Luna", "tz": "",
                            "tz_offset_min": 0, "pin": "2468"})
        self.hal.advance(3600)
        ctx.house.tick()
        self.assertEqual(self.hal.reboots, 0)


class SuperviseTest(ApiCase):
    name = "app-main"

    def setUp(self):
        self.saved = (app.restart_ms, app.tick_ms)
        app.tick_ms = 5

    def tearDown(self):
        app.restart_ms, app.tick_ms = self.saved

    def test_defaults(self):
        self.assertEqual(self.saved, (2000, 100))

    def test_dead_task_is_logged_released_and_restarted_after_2_s(self):
        ctx = self.make("run")
        starts = []

        async def flaky():
            starts.append(self.hal.ticks_ms())
            if len(starts) == 1:
                self.hal.released = False                          # as if it died with the coils on
                raise OSError(5)
            if len(starts) == 2:
                return                                             # a task that just ends is restarted too
            await asyncio.sleep(3600)

        async def body():
            task = asyncio.create_task(app._supervise(ctx, "flaky", flaky))
            await asyncio.sleep_ms(30)
            self.assertEqual(len(starts), 1)
            self.assertTrue(self.hal.released)                     # coils off before anything else
            self.hal.advance(1)
            await asyncio.sleep_ms(30)
            self.assertEqual(len(starts), 1)                       # not yet: 2 s
            self.hal.advance(1)
            await asyncio.sleep_ms(30)
            self.assertEqual(len(starts), 2)
            self.hal.advance(2)
            await asyncio.sleep_ms(30)
            self.assertEqual(len(starts), 3)
            self.assertGreaterEqual(self.hal.ticks_diff(starts[1], starts[0]), 2000)
            task.cancel()
            await asyncio.sleep_ms(20)
            self.assertTrue(task.done())                           # cancellation is not swallowed
        run(body())
        self.assertEqual(len(starts), 3)

    def test_main_runs_every_task_and_serves_the_api(self):
        ctx = self.make("run", sched=[{"t": 302, "p": 1, "on": True}])     # 05:02 local, T0 is 05:00
        port = self.hal.HTTP_PORT = tmp_kit.port()
        ctx.wifi.tick_ms = ctx.sched.tick_ms = ctx.house.tick_ms = 10
        got = {}

        async def get(path):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(b"GET " + path + b" HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await w.drain()
            data = b""
            while True:
                chunk = await r.read(512)
                if not chunk:
                    break
                data += chunk
            w.close()
            await w.wait_closed()
            return data

        async def body():
            task = asyncio.create_task(app.main(ctx))
            await asyncio.sleep_ms(80)
            got["hello"] = await get(b"/api/hello")
            self.hal.advance(125)                                  # to 05:02:05: the scheduled feed fires
            await asyncio.sleep_ms(60)
            await ctx.feeder.wait()
            await asyncio.sleep_ms(40)
            got["stamp_age"] = self.hal.ticks_diff(self.hal.ticks_ms(), ctx.sched.stamp)
            task.cancel()
            await asyncio.sleep_ms(30)
            got["done"] = task.done()
            try:                                                   # the port is free again
                await get(b"/api/hello")
                got["closed"] = False
            except OSError:
                got["closed"] = True
        run(body())
        head, _, payload = got["hello"].partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 200 OK"))
        self.assertEqual(json.loads(payload)["mode"], "run")
        self.assertEqual(self.hal.hostname, "petfeeder")           # wifi task
        self.assertTrue(ctx.wifi.sta_up)
        self.assertEqual(self.hal.led_code, led.READY)             # housekeeping
        self.assertEqual(self.hal.wdt_timeout, 60000)
        self.assertLess(got["stamp_age"], 1000)                    # scheduler
        row = ctx.log.page(None, 5)[0][0]
        self.assertEqual((row[3], row[4], row[5], row[6]), (1, 10, 1, 0))
        self.assertEqual(row[1], T0 + 120)                         # filed under the occurrence
        self.assertTrue(got["done"])
        self.assertTrue(got["closed"])

    def test_run_is_build_plus_main(self):
        calls = []
        real = (app.build, app.main)

        def build(hal, n):
            calls.append(("build", hal, n))
            return "ctx"

        async def main(ctx):
            calls.append(("main", ctx))
        app.build, app.main = build, main
        try:
            asyncio.new_event_loop()
            app.run("hal", 2)
        finally:
            app.build, app.main = real
        self.assertEqual(calls, [("build", "hal", 2), ("main", "ctx")])
