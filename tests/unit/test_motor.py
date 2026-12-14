# Motion plan (pure functions) and the async runner against the simulator's fake stepper
# (SPEC 6.1 and 6.2).
import asyncio
import unittest

import tmp_kit
from hal_sim import HAL
from petfeeder import motor
from petfeeder.motor import Motor


class FakeSettings:
    def __init__(self):
        self.data = {
            "motor": {"reverse": False, "step_delay_us": 1200, "antijam_on": False,
                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30},
            "hw": {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 5, "deg_per_size": 90,
                   "watchdog_s": 60},
        }


def run(coro):
    asyncio.new_event_loop()      # MicroPython has one global loop: start each test clean
    return asyncio.run(coro)


def make():
    hal = HAL(tmp_kit.path("motor"), motor_speed=1000000)       # never written to
    st = FakeSettings()
    return hal, st, Motor(hal, st)


def spy_on(hal):
    """Record every hal.step_burst call as (direction, count, delay_us)."""
    calls = []
    orig = hal.step_burst

    def spy(direction, count, delay_us):
        calls.append((direction, count, delay_us))
        orig(direction, count, delay_us)

    hal.step_burst = spy
    return calls


class PlanTest(unittest.TestCase):
    def test_net_steps_for(self):
        self.assertEqual(motor.STEPS_PER_REV, 4096)
        self.assertEqual(motor.net_steps_for(1, 8, 90), 8192)       # default portion: 2 turns
        self.assertEqual(motor.net_steps_for(2, 8, 90), 16384)
        self.assertEqual(motor.net_steps_for(1, 1, 90), 1024)
        self.assertEqual(motor.net_steps_for(5, 20, 90), 102400)
        self.assertEqual(motor.net_steps_for(1, 1, 1), 11)          # floor of 11.37

    def test_plan_without_antijam_is_one_segment(self):
        self.assertEqual(list(motor.plan(8192, 0, 0)), [(1, 8192, True)])
        self.assertEqual(list(motor.plan(8192, 512, 0)), [(1, 8192, True)])
        self.assertEqual(list(motor.plan(8192, 0, 341)), [(1, 8192, True)])
        self.assertEqual(list(motor.plan(0, 512, 341)), [])

    def test_plan_with_antijam(self):
        self.assertEqual(list(motor.plan(1200, 512, 341)), [
            (1, 512, True), (-1, 341, False), (1, 341, False),
            (1, 512, True), (-1, 341, False), (1, 341, False),
            (1, 176, True),
        ])

    def test_no_wiggle_after_the_last_segment(self):
        # travel that is an exact multiple of the interval must not end on a wiggle
        self.assertEqual(list(motor.plan(1024, 512, 341)), [
            (1, 512, True), (-1, 341, False), (1, 341, False), (1, 512, True),
        ])
        self.assertEqual(list(motor.plan(512, 512, 341)), [(1, 512, True)])
        self.assertEqual(list(motor.plan(100, 512, 341)), [(1, 100, True)])

    def test_plan_invariants_for_many_combinations(self):
        for net in (0, 1, 7, 512, 1024, 1025, 4096, 8192):
            for every in (0, 1, 170, 512, 1024, 9000):
                for back in (0, 1, 341, 512):
                    signed = total = progress = 0
                    last = None
                    for seg in motor.plan(net, every, back):
                        sign, count, is_progress = seg
                        self.assertGreater(count, 0)
                        self.assertIn(sign, (1, -1))
                        if last is not None and last[0] == -1:
                            # a back-off is always undone by the same amount
                            self.assertEqual(seg, (1, last[1], False))
                        if sign == -1:
                            self.assertEqual((count, is_progress), (back, False))
                        signed += sign * count
                        total += count
                        if is_progress:
                            progress += count
                        last = seg
                    label = "net=%d every=%d back=%d" % (net, every, back)
                    self.assertEqual(signed, net, label)            # net travel is unchanged
                    self.assertEqual(progress, net, label)
                    self.assertEqual(total, motor.total_steps(net, every, back), label)
                    if net:
                        self.assertTrue(last[2], label)              # ends on real travel

    def test_total_steps(self):
        self.assertEqual(motor.total_steps(8192, 0, 0), 8192)
        self.assertEqual(motor.total_steps(8192, 512, 341), 8192 + 2 * 341 * 15)
        self.assertEqual(motor.total_steps(1024, 512, 341), 1024 + 2 * 341)
        self.assertEqual(motor.total_steps(512, 512, 341), 512)
        self.assertEqual(motor.total_steps(0, 512, 341), 0)

    def test_total_travel_is_at_most_three_times_forward(self):
        # back <= every (settings rule) bounds the motor time
        for net in (1, 500, 8192, 102400):
            for every in (170, 512, 8192):
                self.assertLessEqual(motor.total_steps(net, every, every), 3 * net)

    def test_wiggle_steps(self):
        cfg = FakeSettings().data["motor"]
        self.assertEqual(motor.wiggle_steps(cfg), (0, 0))            # antijam_on false
        cfg["antijam_on"] = True
        self.assertEqual(motor.wiggle_steps(cfg), (512, 341))        # 45 and 30 degrees
        cfg["antijam_back_deg"] = 0
        self.assertEqual(motor.wiggle_steps(cfg), (0, 0))            # on, but nothing to back off

    def test_sec_per_size(self):
        self.assertEqual(motor.STEP_OVERHEAD_US, 150)                # an estimate until measured on the board
        cfg = FakeSettings().data["motor"]
        # without anti-jam it is exact: 1024 half-steps per unit of size
        self.assertAlmostEqual(motor.sec_per_size(cfg, 90), 1024 * 1350 / 1000000, places=6)
        cfg["step_delay_us"] = 5000
        self.assertAlmostEqual(motor.sec_per_size(cfg, 90), 1024 * 5150 / 1000000, places=6)
        cfg["antijam_on"] = True                                     # 45 / 30 degrees
        # the average over a size-20 portion: 20480 steps forward and 39 wiggles of 2 * 341
        self.assertAlmostEqual(motor.sec_per_size(cfg, 90), (20480 + 39 * 682) / 20 * 5150 / 1000000, places=6)
        self.assertTrue(isinstance(motor.sec_per_size(cfg, 90), float))
        self.assertAlmostEqual(motor.sec_per_size(cfg, 45), (10240 + 19 * 682) / 20 * 5150 / 1000000, places=6)

    def test_sec_per_size_follows_the_real_plan_with_antijam(self):
        # The page shows round(size * sec_per_size). Counting the wiggles of a size-1
        # plan (one or none) under-reported a real portion by up to 2.9 times.
        for back, every in ((30, 45), (90, 90), (180, 180)):
            for size in (8, 20):
                cfg = FakeSettings().data["motor"]
                cfg["antijam_on"] = True
                cfg["antijam_back_deg"], cfg["antijam_every_deg"] = back, every
                w = motor.wiggle_steps(cfg)
                real = motor.total_steps(motor.net_steps_for(1, size, 90), w[0], w[1]) * 1350 / 1000000
                shown = size * motor.sec_per_size(cfg, 90)
                label = "back=%d every=%d size=%d: %.1f s shown, %.1f s real" % (back, every, size, shown, real)
                self.assertLess(abs(shown - real), 0.13 * real, label)


class RunnerTest(unittest.TestCase):
    def test_constructor_sets_up_the_pins_and_is_idle(self):
        hal, st, m = make()
        self.assertEqual(hal.pins, (19, 21, 22, 23))
        self.assertFalse(m.running)
        self.assertTrue(hal.released)

    def test_plain_run_dispenses_backwards_by_convention(self):
        hal, st, m = make()
        done = run(m.run(1024))
        self.assertEqual(done, 1024)
        self.assertEqual((hal.back, hal.fwd), (1024, 0))             # dispense direction is -1
        self.assertTrue(hal.released)
        self.assertFalse(m.running)

    def test_reverse_flips_the_direction(self):
        hal, st, m = make()
        st.data["motor"]["reverse"] = True
        self.assertEqual(run(m.run(1024)), 1024)
        self.assertEqual((hal.back, hal.fwd), (0, 1024))

    def test_net_travel_for_many_settings(self):
        # (reverse, antijam_on, every_deg, back_deg, step_delay_us, portions, size)
        combos = (
            (False, False, 45, 30, 1200, 1, 1),
            (False, True, 45, 30, 1200, 1, 8),
            (True, True, 45, 30, 1200, 2, 3),
            (False, True, 15, 15, 900, 1, 4),
            (False, True, 720, 180, 5000, 3, 8),
            (True, True, 90, 90, 2500, 1, 5),
            (False, True, 45, 0, 1200, 1, 8),        # on, but back 0 = no wiggle
            (False, False, 45, 30, 3000, 5, 2),
            (False, True, 50, 7, 1700, 1, 7),        # nothing divides evenly
        )
        for c in combos:
            hal, st, m = make()
            cfg = st.data["motor"]
            cfg["reverse"], cfg["antijam_on"] = c[0], c[1]
            cfg["antijam_every_deg"], cfg["antijam_back_deg"], cfg["step_delay_us"] = c[2], c[3], c[4]
            net = motor.net_steps_for(c[5], c[6], 90)
            every, back = motor.wiggle_steps(cfg)
            done = run(m.run(net))
            self.assertEqual(done, net, str(c))
            ahead, behind = (hal.fwd, hal.back) if c[0] else (hal.back, hal.fwd)
            self.assertEqual(ahead - behind, net, str(c))                              # net travel
            self.assertEqual(ahead + behind, motor.total_steps(net, every, back), str(c))
            if c[1] and c[3] > 0 and net > every:
                self.assertGreater(behind, 0, str(c))                                  # it did wiggle
            else:
                self.assertEqual(behind, 0, str(c))
            self.assertTrue(hal.released)

    def test_burst_size_formula(self):
        # count = max(1, min(40, 10000 // step_delay_us)): about 10 ms per burst
        want = {900: 11, 1200: 8, 2500: 4, 5000: 2, 250: 40, 100: 40, 20000: 1}
        for delay in want:
            hal, st, m = make()
            st.data["motor"]["step_delay_us"] = delay
            calls = spy_on(hal)
            run(m.run(101))
            burst = want[delay]
            counts = [c[1] for c in calls]
            self.assertEqual(sum(counts), 101)
            tail = 101 % burst or burst
            self.assertEqual(counts, [burst] * ((101 - tail) // burst) + [tail], "delay %d" % delay)
            for c in calls:
                self.assertEqual((c[0], c[2]), (-1, delay))

    def test_bursts_do_not_run_past_a_segment(self):
        hal, st, m = make()
        cfg = st.data["motor"]
        cfg["antijam_on"] = True                     # every 512, back 341 (not a multiple of 8)
        calls = spy_on(hal)
        run(m.run(1024))
        # replay the bursts: each plan segment is covered exactly, in order, in its direction
        i = 0
        for sign, count, _ in motor.plan(1024, 512, 341):
            while count > 0:
                self.assertEqual(calls[i][0], -sign)
                self.assertLessEqual(calls[i][1], min(8, count))
                count -= calls[i][1]
                i += 1
        self.assertEqual(i, len(calls))

    def test_yields_to_other_tasks_after_every_burst(self):
        hal, st, m = make()
        turns = [0]

        async def other():
            while True:
                turns[0] += 1
                await asyncio.sleep_ms(0)

        async def main():
            t = asyncio.create_task(other())
            await m.run(800)
            t.cancel()

        run(main())
        self.assertEqual(hal.bursts, 100)
        self.assertGreaterEqual(turns[0], 99)

    def test_stop_is_honoured_before_the_next_burst(self):
        hal, st, m = make()
        m.progress_ms = 0

        def progress(done, total):
            if done >= 400:
                m.request_stop()

        done = run(m.run(8192, progress))
        self.assertEqual(done, 400)
        self.assertEqual((hal.back, hal.fwd), (400, 0))
        self.assertTrue(hal.released)
        self.assertFalse(m.running)
        # the stop request does not leak into the next run
        self.assertEqual(run(m.run(1024)), 1024)

    def test_stop_from_another_task(self):
        hal, st, m = make()
        state = {}

        async def main():
            t = asyncio.create_task(m.run(80000))
            for _ in range(20):
                await asyncio.sleep_ms(0)
            state["running"] = m.running
            state["energised"] = not hal.released
            m.request_stop()
            return await t

        done = run(main())
        self.assertTrue(state["running"])
        self.assertTrue(state["energised"])
        self.assertGreater(done, 0)
        self.assertLess(done, 400)                   # ended within a burst or two of the request
        self.assertEqual(done, hal.back)
        self.assertTrue(hal.released)

    def test_stop_before_run_is_forgotten(self):
        hal, st, m = make()
        m.request_stop()                             # nothing running: must not cancel the next feed
        self.assertEqual(run(m.run(64)), 64)

    def test_stop_during_a_wiggle_reports_forward_progress(self):
        hal, st, m = make()
        st.data["motor"]["antijam_on"] = True
        orig = hal.step_burst

        def spy(direction, count, delay_us):
            orig(direction, count, delay_us)
            if direction > 0:                        # first back-off burst
                m.request_stop()

        hal.step_burst = spy
        done = run(m.run(8192))
        self.assertEqual(done, 512)                  # the travel that pushed food out
        self.assertEqual((hal.back, hal.fwd), (512, 8))
        self.assertTrue(hal.released)

    def test_zero_steps(self):
        hal, st, m = make()
        self.assertEqual(run(m.run(0)), 0)
        self.assertEqual(hal.bursts, 0)
        self.assertTrue(hal.released)

    def test_coils_released_when_the_driver_raises(self):
        hal, st, m = make()
        orig = hal.step_burst
        n = [0]

        def boom(direction, count, delay_us):
            n[0] += 1
            if n[0] == 5:
                raise ValueError("driver")
            orig(direction, count, delay_us)

        hal.step_burst = boom
        with self.assertRaises(ValueError):
            run(m.run(1024))
        self.assertEqual(hal.back, 32)
        self.assertTrue(hal.released)
        self.assertFalse(m.running)

    def test_coils_released_when_the_progress_callback_raises(self):
        hal, st, m = make()
        m.progress_ms = 0

        def progress(done, total):
            raise KeyError("callback")

        with self.assertRaises(KeyError):
            run(m.run(1024, progress))
        self.assertEqual(hal.back, 8)
        self.assertTrue(hal.released)
        self.assertFalse(m.running)

    def test_coils_released_on_cancellation(self):
        hal, st, m = make()
        state = {}

        async def main():
            t = asyncio.create_task(m.run(800000))
            for _ in range(5):
                await asyncio.sleep_ms(0)
            state["energised"] = not hal.released
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                state["cancelled"] = True

        run(main())
        self.assertTrue(state["energised"])
        self.assertTrue(state.get("cancelled"))
        self.assertTrue(hal.released)
        self.assertFalse(m.running)
        self.assertLess(hal.back, 800000)

    def test_progress_reports(self):
        hal, st, m = make()
        m.progress_ms = 0
        seen = []
        run(m.run(240, lambda done, total: seen.append((done, total))))
        self.assertEqual(seen, [(8 * i, 240) for i in range(1, 31)])

    def test_progress_is_throttled_to_250_ms(self):
        hal, st, m = make()
        self.assertEqual(m.progress_ms, 250)
        orig = hal.step_burst

        def slow(direction, count, delay_us):
            orig(direction, count, delay_us)
            hal.advance(0.1)                         # every burst "takes" 100 ms

        hal.step_burst = slow
        seen = []
        run(m.run(240, lambda done, total: seen.append(done)))      # 30 bursts = 3 s
        self.assertEqual(len(seen), 10)              # every third burst
        self.assertEqual(seen[0], 24)
        for i in range(1, len(seen)):
            self.assertGreater(seen[i], seen[i - 1])

    def test_progress_counts_only_forward_travel(self):
        hal, st, m = make()
        st.data["motor"]["antijam_on"] = True
        m.progress_ms = 0
        seen = []
        run(m.run(1024, lambda done, total: seen.append(done)))
        self.assertEqual(seen[-1], 1024)
        self.assertEqual(max(seen), 1024)
        for i in range(1, len(seen)):
            self.assertGreaterEqual(seen[i], seen[i - 1])            # flat during a wiggle
        self.assertGreater(seen.count(512), 80)      # 2 * 341 steps of wiggle at 8 per burst

    def test_settings_are_read_again_for_every_run(self):
        hal, st, m = make()
        calls = spy_on(hal)
        run(m.run(16))
        self.assertEqual(calls, [(-1, 8, 1200), (-1, 8, 1200)])
        # a settings save may replace the whole block
        st.data["motor"] = {"reverse": True, "step_delay_us": 2500, "antijam_on": False,
                            "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30}
        del calls[:]
        run(m.run(8))
        self.assertEqual(calls, [(1, 4, 2500), (1, 4, 2500)])
