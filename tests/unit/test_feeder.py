# Feed service state machine (SPEC 6.3): busy / cooldown, write-ahead log rows, stop,
# status, errors. Real HAL simulator and real Motor; small fakes for the other services.
import asyncio
import unittest

import tmp_kit
from hal_sim import HAL
from petfeeder.feeder import Feeder
from petfeeder.motor import Motor

T0 = 1796313600           # the "now" of the SPEC examples


class FakeSettings:
    """settings.data shaped like SPEC 4.1 (portion_size 1 keeps test feeds short)."""

    def __init__(self):
        self.saves = 0
        self.data = {
            "v": 1,
            "wifi": {"ssid": "PERIQUITO", "password": "periquito2024"},
            "pet": "Milo",
            "tz": "America/Guayaquil", "tz_offset_min": -300,
            "pin_salt": "", "pin_hash": "",
            "sessions": [],
            "portion_size": 1,
            "schedule": {"on": True, "feeds": []},
            "motor": {"reverse": False, "step_delay_us": 1200, "antijam_on": False,
                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30},
            "hw": {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 5, "deg_per_size": 90,
                   "watchdog_s": 60},
            "notice": None,
        }

    def save(self):
        self.saves += 1


class FakeClock:
    """Clock per SPEC 13.1: now() is hal.now(). `pin` freezes it for exact assertions."""

    def __init__(self, hal, settings):
        self.hal = hal
        self.settings = settings
        self.ok = True
        self.source = "ntp"
        self.pin = None

    def now(self):
        return self.hal.now() if self.pin is None else self.pin


class FakeLog:
    """FeedLog per SPEC 4.2, in RAM, recording every append/update call."""

    def __init__(self):
        self.rows = []            # [seq, ts, off, req, x10, src, st]
        self.calls = []
        self.last_seq = 0
        self.fail = False

    @property
    def count(self):
        return len(self.rows)

    def load(self):
        pass

    def append(self, ts, off, req, x10, src, st):
        if self.fail:
            raise OSError(5)
        self.last_seq += 1
        self.rows.append([self.last_seq, ts, off, req, x10, src, st])
        self.calls.append(("append", ts, off, req, x10, src, st))
        return self.last_seq

    def update(self, seq, x10, st):
        if self.fail:
            raise OSError(5)
        self.calls.append(("update", seq, x10, st))
        for r in self.rows:
            if r[0] == seq:
                r[4] = x10
                r[6] = st

    def since(self, ts, limit=30):
        return [tuple(r) for r in self.rows if r[1] >= ts][-limit:]

    def page(self, before_seq=None, limit=50):
        rows = [tuple(r) for r in self.rows if before_seq is None or r[0] < before_seq]
        rows.reverse()
        return rows[:limit], len(rows) > limit


def run(coro):
    asyncio.new_event_loop()      # MicroPython has one global loop: start each test clean
    return asyncio.run(coro)


class Rig:
    def __init__(self):
        self.hal = HAL(tmp_kit.path("feeder"), motor_speed=1000000)     # never written to
        self.hal.set_time(T0)
        self.settings = FakeSettings()
        self.clock = FakeClock(self.hal, self.settings)
        self.clock.pin = T0
        self.log = FakeLog()
        self.motor = Motor(self.hal, self.settings)
        self.motor.progress_ms = 0            # report every burst: test feeds last milliseconds
        self.feeder = Feeder(self.hal, self.settings, self.clock, self.log, self.motor)
        self.stops = 0

    def count_stops(self):
        def on_stop():
            self.stops += 1
        self.feeder.on_stop = on_stop

    async def feed(self, *args, **kwargs):
        err = self.feeder.start(*args, **kwargs)
        await self.feeder.wait()
        return err

    async def until_pct(self, pct):
        while self.feeder.status()["pct"] < pct:
            await asyncio.sleep_ms(0)


class StartTest(unittest.TestCase):
    def test_idle_status_before_any_feed(self):
        r = Rig()
        self.assertFalse(r.feeder.busy)
        self.assertEqual(r.feeder.status(), {
            "state": "idle", "source": 0, "portions": 0, "pct": 0, "eta_s": 0,
            "cooldown_s": 0, "started": 0, "sched_ts": 0})

    def test_start_logs_ahead_and_is_busy_at_once(self):
        r = Rig()

        async def main():
            self.assertIsNone(r.feeder.start(2, 0))
            # nothing has been awaited yet: the row is on flash before the motor moves
            self.assertTrue(r.feeder.busy)
            self.assertEqual(r.hal.bursts, 0)
            self.assertEqual(r.log.calls, [("append", T0, -300, 2, 0, 0, 3)])
            self.assertEqual(r.feeder.status()["state"], "feeding")
            await r.feeder.wait()

        run(main())
        self.assertFalse(r.feeder.busy)
        self.assertEqual(r.log.rows, [[1, T0, -300, 2, 20, 0, 0]])
        self.assertEqual(r.log.calls[-1], ("update", 1, 20, 0))
        self.assertEqual((r.hal.back, r.hal.fwd), (2048, 0))
        self.assertTrue(r.hal.released)

    def test_busy_while_a_feed_runs_for_every_source(self):
        r = Rig()

        async def main():
            self.assertIsNone(r.feeder.start(3, 0))
            await r.until_pct(10)
            self.assertEqual(r.feeder.start(1, 0), "busy")
            self.assertEqual(r.feeder.start(1, 2, size=4), "busy")
            self.assertEqual(r.feeder.start(1, 1, sched_ts=T0), "busy")
            await r.feeder.wait()

        run(main())
        self.assertEqual(r.log.count, 1)              # refused feeds leave no row
        self.assertEqual(r.hal.back, 3072)

    def test_whole_portions_update_the_same_row(self):
        r = Rig()
        run(r.feed(3, 0))
        self.assertEqual(r.log.calls, [
            ("append", T0, -300, 3, 0, 0, 3),
            ("update", 1, 10, 3),                     # still "interrupted" until the end
            ("update", 1, 20, 3),
            ("update", 1, 30, 0),
        ])

    def test_single_portion_writes_only_start_and_end(self):
        r = Rig()
        run(r.feed(1, 0))
        self.assertEqual(r.log.calls, [("append", T0, -300, 1, 0, 0, 3), ("update", 1, 10, 0)])

    def test_size_defaults_to_portion_size(self):
        r = Rig()
        r.settings.data["portion_size"] = 3
        run(r.feed(1, 0))
        self.assertEqual(r.hal.back, 3072)

    def test_test_feed_uses_the_given_size(self):
        r = Rig()
        r.settings.data["portion_size"] = 3
        run(r.feed(1, 2, size=5))
        self.assertEqual(r.hal.back, 5120)
        self.assertEqual(r.log.rows, [[1, T0, -300, 1, 10, 2, 0]])
        self.assertEqual(r.feeder.status()["source"], 2)

    def test_deg_per_size_and_direction_come_from_settings(self):
        r = Rig()
        r.settings.data["hw"]["deg_per_size"] = 45
        r.settings.data["motor"]["reverse"] = True
        run(r.feed(2, 0))
        self.assertEqual((r.hal.back, r.hal.fwd), (0, 1024))

    def test_anti_jam_keeps_the_net_travel(self):
        r = Rig()
        r.settings.data["motor"]["antijam_on"] = True
        run(r.feed(2, 0))
        self.assertEqual(r.hal.back - r.hal.fwd, 2048)
        self.assertEqual(r.hal.fwd, 3 * 341)
        self.assertEqual(r.log.rows, [[1, T0, -300, 2, 20, 0, 0]])

    def test_manual_ts_is_the_start_time_and_off_the_current_offset(self):
        r = Rig()
        r.settings.data["tz_offset_min"] = 120
        r.clock.pin = None
        r.hal.set_time(T0 + 500)
        run(r.feed(1, 0))
        row = r.log.rows[0]
        self.assertAlmostEqual(row[1], T0 + 500, delta=2)
        self.assertEqual(row[2], 120)
        self.assertAlmostEqual(r.feeder.status()["started"], T0 + 500, delta=2)
        self.assertEqual(r.feeder.status()["sched_ts"], 0)

    def test_scheduled_ts_is_the_occurrence(self):
        r = Rig()
        run(r.feed(2, 1, sched_ts=T0 - 90))
        self.assertEqual(r.log.rows, [[1, T0 - 90, -300, 2, 20, 1, 0]])
        st = r.feeder.status()
        self.assertEqual((st["source"], st["portions"], st["started"], st["sched_ts"]),
                         (1, 2, T0, T0 - 90))

    def test_ts_is_clock_now_even_when_the_clock_is_not_ok(self):
        r = Rig()
        r.clock.ok = False
        r.clock.pin = 946684900                       # year 2000: RTC lost
        run(r.feed(1, 0))
        self.assertEqual(r.log.rows, [[1, 946684900, -300, 1, 10, 0, 0]])
        self.assertEqual(r.feeder.status()["started"], 946684900)

    def test_a_log_that_cannot_be_written_does_not_stop_the_feed(self):
        r = Rig()
        r.log.fail = True
        self.assertIsNone(run(r.feed(2, 0)))
        self.assertEqual(r.hal.back, 2048)
        self.assertFalse(r.feeder.busy)
        self.assertEqual(r.feeder.status()["state"], "cooldown")

    def test_wait_returns_at_once_when_nothing_runs(self):
        r = Rig()
        run(r.feeder.wait())                          # idle
        run(r.feed(1, 0))
        self.assertEqual(r.feeder.status()["state"], "cooldown")
        run(r.feeder.wait())                          # cooldown is not "running"


class CooldownTest(unittest.TestCase):
    def test_cooldown_starts_when_the_feed_ends(self):
        r = Rig()
        real = r.motor.run

        async def slow(net_steps, on_progress=None):
            done = await real(net_steps, on_progress)
            r.hal.advance(40)                         # the feed "took" 40 s: longer than the pause itself
            return done

        r.motor.run = slow
        run(r.feed(3, 0))
        st = r.feeder.status()
        self.assertEqual((st["state"], st["cooldown_s"]), ("cooldown", 30))      # the whole pause is still ahead
        self.assertEqual(r.feeder.start(1, 0), "cooldown")
        r.hal.advance(31)
        self.assertEqual(r.feeder.status()["state"], "idle")

    def test_cooldown_counts_down_on_the_monotonic_clock(self):
        r = Rig()
        run(r.feed(1, 0))
        st = r.feeder.status()
        self.assertEqual((st["state"], st["cooldown_s"], st["pct"], st["eta_s"]), ("cooldown", 30, 0, 0))
        self.assertFalse(r.feeder.busy)               # cooldown is not busy (NTP, scans, schedule)
        r.hal.set_time(T0 + 5000)                     # a wall-clock step must not end the pause
        r.hal.advance(0.5)
        self.assertEqual(r.feeder.status()["cooldown_s"], 30)        # 29.5 s left: rounded up
        r.hal.advance(29)
        st = r.feeder.status()
        self.assertEqual((st["state"], st["cooldown_s"]), ("cooldown", 1))
        self.assertEqual(r.feeder.start(1, 0), "cooldown")
        r.hal.advance(1)
        st = r.feeder.status()
        self.assertEqual((st["state"], st["cooldown_s"]), ("idle", 0))

    def test_manual_and_test_feeds_are_refused_during_cooldown(self):
        r = Rig()
        run(r.feed(1, 0))
        self.assertEqual(r.feeder.start(1, 0), "cooldown")
        self.assertEqual(r.feeder.start(1, 2, size=3), "cooldown")
        self.assertEqual(r.log.count, 1)
        self.assertFalse(r.feeder.busy)
        r.hal.advance(31)
        self.assertIsNone(run(r.feed(1, 0)))
        self.assertEqual(r.log.count, 2)

    def test_scheduled_feed_ignores_the_cooldown(self):
        r = Rig()
        run(r.feed(1, 0))
        self.assertEqual(r.feeder.status()["state"], "cooldown")
        self.assertIsNone(run(r.feed(2, 1, sched_ts=T0)))
        self.assertEqual(r.log.rows[1], [2, T0, -300, 2, 20, 1, 0])

    def test_cooldown_follows_every_kind_of_feed(self):
        for source in (0, 1, 2):
            r = Rig()
            run(r.feed(1, source, sched_ts=T0 if source == 1 else 0))
            self.assertEqual(r.feeder.status()["state"], "cooldown")
            self.assertEqual(r.feeder.start(1, 0), "cooldown")

    def test_cooldown_restarts_after_a_scheduled_feed_inside_it(self):
        r = Rig()
        r.feeder.tick_ms = 20                         # the first feed's watcher wakes after the second feed

        async def main():
            await r.feed(1, 0)
            r.hal.advance(25)
            await r.feed(1, 1, sched_ts=T0)
            r.hal.advance(10)                         # 35 s after the first, 10 s after the second
            await asyncio.sleep_ms(50)                # the stale watcher must leave the new pause alone
            return r.feeder.status()

        st = run(main())
        self.assertEqual(st["state"], "cooldown")
        self.assertIn(st["cooldown_s"], (19, 20))

    def test_cooldown_zero_means_no_pause(self):
        r = Rig()
        r.settings.data["motor"]["cooldown_s"] = 0
        run(r.feed(1, 0))
        self.assertEqual(r.feeder.status()["state"], "idle")
        self.assertIsNone(run(r.feed(1, 0)))

    def test_cooldown_length_comes_from_settings(self):
        r = Rig()
        r.settings.data["motor"]["cooldown_s"] = 600
        run(r.feed(1, 0))
        self.assertEqual(r.feeder.status()["cooldown_s"], 600)
        r.hal.advance(599)
        self.assertEqual(r.feeder.start(1, 0), "cooldown")
        r.hal.advance(2)
        self.assertEqual(r.feeder.status()["state"], "idle")

    def test_end_stamp_is_forgotten_after_the_cooldown(self):
        # otherwise a ticks_ms wrap-around days later could look like a new cooldown
        r = Rig()
        r.feeder.tick_ms = 1

        async def main():
            await r.feed(1, 0)
            self.assertIsNotNone(r.feeder._end)
            r.hal.advance(31)
            for _ in range(5):
                await asyncio.sleep_ms(1)

        run(main())
        self.assertIsNone(r.feeder._end)
        self.assertEqual(r.feeder.status()["state"], "idle")


class StopTest(unittest.TestCase):
    def test_stop_mid_feed(self):
        r = Rig()
        r.count_stops()

        async def main():
            r.feeder.start(4, 0)
            await r.until_pct(30)
            self.assertTrue(r.feeder.stop())
            await r.feeder.wait()

        run(main())
        done = r.hal.back
        self.assertGreater(done, 1024)
        self.assertLess(done, 2048)                   # stopped within a few bursts
        row = r.log.rows[0]
        self.assertEqual(row[6], 1)                   # stopped early
        self.assertEqual(row[4], (40 * done * 2 + 4096) // (2 * 4096))
        self.assertIn(("update", 1, 10, 3), r.log.calls)
        self.assertEqual(r.stops, 1)
        self.assertTrue(r.hal.released)
        self.assertFalse(r.motor.running)
        self.assertEqual(r.feeder.status()["state"], "cooldown")

    def test_stop_with_nothing_running_still_calls_on_stop(self):
        r = Rig()
        r.count_stops()
        self.assertFalse(r.feeder.stop())
        self.assertEqual(r.stops, 1)
        self.assertEqual(r.log.count, 0)
        # and it does not poison the next feed
        run(r.feed(1, 0))
        self.assertEqual(r.log.rows[0][4:], [10, 0, 0])

    def test_stop_without_on_stop_wired(self):
        r = Rig()
        self.assertFalse(r.feeder.stop())

    def test_stop_before_the_motor_took_a_step(self):
        r = Rig()
        r.count_stops()

        async def main():
            r.feeder.start(2, 0)
            self.assertTrue(r.feeder.stop())          # same turn: the feed task has not run yet
            await r.feeder.wait()

        run(main())
        self.assertEqual(r.hal.bursts, 0)
        self.assertEqual(r.log.rows, [[1, T0, -300, 2, 0, 0, 1]])
        self.assertEqual(r.stops, 1)
        self.assertFalse(r.feeder.busy)

    def test_stop_ends_a_scheduled_feed_too(self):
        r = Rig()

        async def main():
            r.feeder.start(5, 1, sched_ts=T0)
            await r.until_pct(50)
            self.assertTrue(r.feeder.stop())
            await r.feeder.wait()

        run(main())
        self.assertEqual((r.log.rows[0][5], r.log.rows[0][6]), (1, 1))
        self.assertLess(r.hal.back, 5120)

    def test_given_is_rounded_to_a_tenth_of_a_portion(self):
        f = Rig().feeder
        f._portions, f._total = 3, 1000
        want = {0: 0, 16: 0, 17: 1, 349: 10, 350: 11, 500: 15, 999: 30, 1000: 30}
        for done in want:
            f._done = done
            self.assertEqual(f._x10(), want[done], "done %d" % done)


class StatusTest(unittest.TestCase):
    def test_fields_and_progress_while_feeding(self):
        r = Rig()
        seen = []

        async def main():
            r.feeder.start(2, 0)
            while r.feeder.busy:
                seen.append(r.feeder.status())
                await asyncio.sleep_ms(0)

        run(main())
        keys = ["cooldown_s", "eta_s", "pct", "portions", "sched_ts", "source", "started", "state"]
        last = -1
        for st in seen:
            self.assertEqual(sorted(st.keys()), keys)
            self.assertEqual((st["state"], st["source"], st["portions"], st["started"], st["sched_ts"]),
                             ("feeding", 0, 2, T0, 0))
            self.assertTrue(isinstance(st["pct"], int) and isinstance(st["eta_s"], int))
            self.assertTrue(0 <= st["pct"] <= 100)
            self.assertGreaterEqual(st["pct"], last)
            self.assertGreaterEqual(st["eta_s"], 0)
            self.assertEqual(st["cooldown_s"], 0)
            last = st["pct"]
        self.assertEqual(seen[0]["pct"], 0)
        self.assertGreaterEqual(last, 99)
        after = r.feeder.status()
        self.assertEqual(sorted(after.keys()), keys)
        # idle/cooldown describe the last feed since boot
        self.assertEqual((after["state"], after["source"], after["portions"], after["pct"], after["eta_s"],
                          after["started"], after["sched_ts"]), ("cooldown", 0, 2, 0, 0, T0, 0))

    def test_status_describes_the_latest_feed(self):
        r = Rig()
        r.settings.data["motor"]["cooldown_s"] = 0
        run(r.feed(1, 0))
        r.clock.pin = T0 + 700
        run(r.feed(3, 1, sched_ts=T0 + 660))
        st = r.feeder.status()
        self.assertEqual((st["state"], st["source"], st["portions"], st["started"], st["sched_ts"]),
                         ("idle", 1, 3, T0 + 700, T0 + 660))
        self.assertEqual([row[0] for row in r.log.rows], [1, 2])

    def test_eta_from_the_plan_then_from_the_measured_rate(self):
        r = Rig()
        r.settings.data["portion_size"] = 8           # 8192 steps = 1024 bursts
        orig = r.hal.step_burst

        def slow(direction, count, delay_us):
            orig(direction, count, delay_us)
            r.hal.advance(0.01)                       # each burst "takes" 10 ms: 10.24 s in all

        r.hal.step_burst = slow
        seen = {}

        async def main():
            r.feeder.start(1, 0)
            seen["start"] = r.feeder.status()["eta_s"]
            await r.until_pct(50)
            seen["half"] = r.feeder.status()
            await r.until_pct(90)
            seen["late"] = r.feeder.status()
            await r.feeder.wait()

        run(main())
        self.assertEqual(seen["start"], 12)           # 8192 steps * (1200 + 150) us, rounded up
        self.assertEqual(seen["half"]["pct"], 50)
        self.assertIn(seen["half"]["eta_s"], (5, 6))  # 5.12 s of motor time left
        self.assertIn(seen["late"]["eta_s"], (1, 2))


    def test_plan_eta_uses_the_motor_overhead_estimate(self):
        r = Rig()
        r.settings.data["portion_size"] = 20

        async def main():
            r.feeder.start(5, 0)
            eta = r.feeder.status()["eta_s"]          # before the motor moved: straight from the plan
            r.feeder.stop()
            await r.feeder.wait()
            return eta

        # 102400 steps * (1200 + motor.STEP_OVERHEAD_US) us = 138.24 s
        self.assertEqual(run(main()), 139)

    def test_plan_eta_counts_the_anti_jam_wiggles(self):
        r = Rig()
        r.settings.data["portion_size"] = 8
        r.settings.data["motor"]["antijam_on"] = True     # 15 wiggles of 2 * 341 steps in 8192

        async def main():
            r.feeder.start(1, 0)
            eta = r.feeder.status()["eta_s"]
            r.feeder.stop()
            await r.feeder.wait()
            return eta

        self.assertEqual(run(main()), 25)             # (8192 + 15 * 682) * 1350 us = 24.87 s


class ErrorTest(unittest.TestCase):
    def break_motor_at(self, r, n):
        orig = r.hal.step_burst
        count = [0]

        def boom(direction, steps, delay_us):
            count[0] += 1
            if count[0] == n:
                raise ValueError("driver")
            orig(direction, steps, delay_us)

        r.hal.step_burst = boom
        return orig

    def test_exception_finalises_the_row_as_error(self):
        r = Rig()
        orig = self.break_motor_at(r, 160)            # after 159 bursts = 1272 of 2048 steps
        run(r.feed(2, 0))
        self.assertEqual(r.hal.back, 1272)
        self.assertEqual(r.log.calls, [
            ("append", T0, -300, 2, 0, 0, 3),
            ("update", 1, 10, 3),
            ("update", 1, 12, 3),                     # round(2 * 10 * 1272 / 2048)
        ])
        self.assertTrue(r.hal.released)
        self.assertFalse(r.feeder.busy)
        self.assertFalse(r.motor.running)
        self.assertNotEqual(r.feeder.status()["state"], "feeding")
        # the service keeps working afterwards
        r.hal.step_burst = orig
        r.hal.advance(31)
        self.assertIsNone(run(r.feed(1, 0)))
        self.assertEqual(r.log.rows[1], [2, T0, -300, 1, 10, 0, 0])

    def test_error_on_the_first_burst(self):
        r = Rig()
        self.break_motor_at(r, 1)
        run(r.feed(1, 0))
        self.assertEqual(r.log.rows, [[1, T0, -300, 1, 0, 0, 3]])
        self.assertTrue(r.hal.released)
        self.assertFalse(r.feeder.busy)

    def failing_start(self, r, *args, **kwargs):
        """start() while the event loop cannot create the feed task (heap exhausted)."""
        real = asyncio.create_task

        def no_memory(coro):
            raise MemoryError("memory allocation failed")

        asyncio.create_task = no_memory
        try:
            with self.assertRaises(MemoryError):
                r.feeder.start(*args, **kwargs)
        finally:
            asyncio.create_task = real

    def test_a_feed_task_that_cannot_be_created_does_not_leave_the_feeder_busy(self):
        r = Rig()

        async def main():
            self.failing_start(r, 2, 1, sched_ts=T0)
            self.assertFalse(r.feeder.busy)
            self.assertEqual(r.feeder.status()["state"], "idle")
            await asyncio.wait_for_ms(r.feeder.wait(), 50)            # wait() is not stuck either
            # the write-ahead row tells the truth: interrupted, nothing given
            self.assertEqual(r.log.rows, [[1, T0, -300, 2, 0, 1, 3]])
            self.assertEqual(r.hal.bursts, 0)
            # the scheduler tries the same occurrence again on its next tick
            self.assertIsNone(await r.feed(2, 1, sched_ts=T0))

        run(main())
        self.assertEqual(r.log.rows[1], [2, T0, -300, 2, 20, 1, 0])
        self.assertEqual(r.hal.back, 2048)
        self.assertFalse(r.feeder.busy)

    def test_a_failed_start_keeps_the_running_cooldown_and_its_watcher(self):
        r = Rig()
        r.feeder.tick_ms = 1

        async def main():
            await r.feed(1, 0)
            r.hal.advance(10)
            self.failing_start(r, 1, 1, sched_ts=T0)
            st = r.feeder.status()
            self.assertEqual((st["state"], st["cooldown_s"]), ("cooldown", 20))
            self.assertEqual(r.feeder.start(1, 0), "cooldown")        # the pause still protects
            r.hal.advance(21)
            for _ in range(5):
                await asyncio.sleep_ms(1)

        run(main())
        self.assertIsNone(r.feeder._end)              # the first feed's watcher was not orphaned
        self.assertEqual(r.feeder.status()["state"], "idle")

    def test_cancelled_feed_task_leaves_an_honest_row(self):
        r = Rig()

        async def main():
            r.feeder.start(4, 0)
            await r.until_pct(30)
            r.feeder._task.cancel()
            await r.feeder.wait()

        run(main())
        self.assertEqual((r.log.rows[0][4], r.log.rows[0][6]), (12, 3))
        self.assertTrue(r.hal.released)
        self.assertFalse(r.feeder.busy)

    def test_reset_mid_feed_leaves_the_write_ahead_row(self):
        # the process dies: nothing after the last whole-portion update reaches the log
        r = Rig()

        async def main():
            r.feeder.start(3, 0)
            await r.until_pct(70)

        run(main())                                   # abandoned mid-feed, like a power cut
        self.assertEqual(r.log.rows, [[1, T0, -300, 3, 20, 0, 3]])
