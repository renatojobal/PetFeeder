# Scheduler (SPEC 6.4): due(), grace and missed feeds, the pending queue, the persisted
# watermark (alive.bin), clock steps and DST. Time only moves through the simulator HAL.
#
# Tests drive Scheduler.tick() (one loop iteration) directly; the run() loop itself is
# covered at the end, together with the real Feeder and Motor.
import asyncio
import os
import unittest

from petfeeder.feeder import Feeder
from petfeeder.motor import Motor
from petfeeder.schedule import Scheduler, due
from test_feeder import FakeLog
from test_schedule_rig import EDT, EST, FakeFeeder, Rig, at, feeds, read_alive, run, write_alive


class DueTest(unittest.TestCase):
    def test_due_between_watermark_and_now(self):
        fs = feeds((480, 2), (1080, 1))
        self.assertEqual(due(fs, at(7, 59), at(8, 0, 30), EST), [(at(8, 0), 480, 2)])
        self.assertEqual(due(fs, at(8, 0, 30), at(17, 59, 59), EST), [])
        self.assertEqual(due(fs, at(8, 0, 30), at(18, 0), EST), [(at(18, 0), 1080, 1)])

    def test_boundaries(self):
        fs = feeds((480, 2))
        occ = at(8, 0)
        self.assertEqual(due(fs, occ - 1, occ, EST), [(occ, 480, 2)])     # occ == now counts
        self.assertEqual(due(fs, occ - 1, occ - 1, EST), [])              # not yet
        self.assertEqual(due(fs, occ, occ + 50, EST), [])                 # occ == watermark: dealt with
        self.assertEqual(due(fs, occ - 86400, occ - 1, EST), [])          # yesterday's is not newer

    def test_disabled_feeds_are_skipped(self):
        fs = feeds((480, 2), (485, 3))
        fs[0]["on"] = False
        self.assertEqual(due(fs, at(7, 0), at(9, 0), EST), [(at(8, 5), 485, 3)])
        self.assertEqual(due([], at(7, 0), at(9, 0), EST), [])

    def test_at_most_one_occurrence_per_feed_time(self):
        fs = feeds((480, 2), (1080, 1))
        got = due(fs, at(7, 0), at(12, 0, day=5), EST)
        # only the most recent of each, oldest first: yesterday evening, then this morning
        self.assertEqual(got, [(at(18, 0, day=4), 1080, 1), (at(8, 0, day=5), 480, 2)])

    def test_midnight_wrap(self):
        fs = feeds((0, 1), (1, 2), (1439, 3))
        self.assertEqual(due(fs, at(23, 58), at(0, 1, 30, day=1), EST), [
            (at(23, 59), 1439, 3), (at(0, 0, day=1), 0, 1), (at(0, 1, day=1), 1, 2)])
        self.assertEqual(due(fs, at(23, 59), at(0, 0, 59, day=1), EST), [(at(0, 0, day=1), 0, 1)])

    def test_timezone_offsets(self):
        fs = feeds((480, 2))
        for off in (-720, -300, 0, 330, 840):
            occ = at(8, 0, off=off)
            self.assertEqual(due(fs, occ - 10, occ + 10, off), [(occ, 480, 2)], "offset %d" % off)
            self.assertEqual(due(fs, occ - 10, occ - 1, off), [], "offset %d" % off)
        # the same instant is 08:00 in one zone only
        self.assertEqual(due(fs, at(8, 0) - 10, at(8, 0) + 10, EDT), [])

    def test_inputs_are_not_modified(self):
        fs = feeds((1080, 1), (480, 2))
        due(fs, at(7, 0), at(12, 0, day=1), EST)
        self.assertEqual(fs, feeds((1080, 1), (480, 2)))


class FireAndMissTest(unittest.TestCase):
    def test_fires_at_its_time(self):
        r = Rig("sched-fire", at(7, 59, 50), [(480, 2)])
        r.tick()
        self.assertEqual(r.feeder.calls, [])
        r.step(15, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])          # source 1, ts = the occurrence
        r.step(600)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])          # once
        self.assertEqual(r.log.rows, [])

    def test_fires_late_but_within_grace(self):
        r = Rig("sched-grace", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.hal.advance(110)                                            # the loop was held up 100 s
        r.tick()
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        self.assertEqual(r.log.rows, [])

    def test_logs_missed_beyond_grace(self):
        r = Rig("sched-missed", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.hal.advance(140)                                            # 130 s late
        r.tick()
        self.assertEqual(r.feeder.calls, [])                          # never fed late
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 2)])
        r.step(300)
        self.assertEqual(len(r.log.rows), 1)                          # logged once

    def test_grace_is_exactly_120_seconds(self):
        for late, fed in ((120, True), (121, False)):
            r = Rig("sched-edge", at(7, 59), [(480, 2)])
            r.clock.pin = at(7, 59)
            r.tick()
            r.clock.pin = at(8, 0) + late
            r.tick()
            self.assertEqual(len(r.feeder.calls), 1 if fed else 0, "late %d" % late)
            self.assertEqual(len(r.log.rows), 0 if fed else 1, "late %d" % late)

    def test_missed_row_carries_the_current_offset(self):
        r = Rig("sched-off", at(7, 0, off=120), [(480, 3)], off=120)
        r.tick()
        r.hal.advance(2 * 3600)
        r.tick()
        self.assertEqual(r.missed(), [(at(8, 0, off=120), 120, 3, 0, 1, 2)])

    def test_schedule_off_ignores_occurrences(self):
        r = Rig("sched-off-switch", at(7, 59, 50), [(480, 2), (485, 1)])
        r.settings.data["schedule"]["on"] = False
        r.tick()
        r.step(60, every=5)                                           # 08:00 passes
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))
        r.settings.data["schedule"]["on"] = True                      # switching on does not catch up
        r.tick()
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))
        r.step(300, every=5)                                          # 08:05 fires normally
        self.assertEqual(r.feeder.calls, [(1, 1, at(8, 5))])
        self.assertEqual(r.log.rows, [])

    def test_schedule_off_logs_nothing_as_missed(self):
        r = Rig("sched-off-gap", at(7, 0), [(480, 2)])
        r.settings.data["schedule"]["on"] = False
        r.tick()
        b = r.reboot(at(9, 0))                                        # power cut over 08:00
        b.settings.data["schedule"]["on"] = False
        b.tick()
        b.hal.set_time(at(8, 10, day=1))                              # and a clock step over the next one
        b.tick()
        self.assertEqual((b.feeder.calls, b.log.rows), ([], []))

    def test_disabled_feed_is_ignored(self):
        r = Rig("sched-feed-off", at(7, 59, 50), [(480, 2)])
        r.settings.data["schedule"]["feeds"][0]["on"] = False
        r.tick()
        r.step(3600)
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))

    def test_midnight_wrap(self):
        r = Rig("sched-midnight", at(23, 58, 55), [(0, 1), (1, 2), (1439, 3)])
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(3, 1, at(23, 59))])
        r.step(60, every=5)
        self.assertEqual(r.feeder.calls[1:], [(1, 1, at(0, 0, day=1))])
        r.step(60, every=5)
        self.assertEqual(r.feeder.calls[2:], [(2, 1, at(0, 1, day=1))])
        r.step(86400 - 120, every=30)                                 # and again the next night
        self.assertEqual(r.feeder.calls[3:], [(3, 1, at(23, 59, day=1))])
        self.assertEqual(r.log.rows, [])

    def test_fires_every_day(self):
        r = Rig("sched-daily", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.step(3 * 86400, every=30)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0, day=d)) for d in (0, 1, 2)])
        self.assertEqual(r.log.rows, [])

    def test_two_feeds_one_minute_apart(self):
        r = Rig("sched-two", at(7, 59, 50), [(480, 2), (481, 1)])
        r.tick()
        r.step(15, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        r.step(60, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0)), (1, 1, at(8, 1))])
        self.assertEqual(r.log.rows, [])

    def test_feed_time_added_for_later_today_fires(self):
        r = Rig("sched-add", at(7, 0), [])
        r.tick()
        r.step(600)
        # a schedule save does not touch the watermark
        r.settings.data["schedule"]["feeds"] = feeds((440, 1), (400, 4))   # 07:20, and 06:40 (past)
        r.step(900, every=5)
        self.assertEqual(r.feeder.calls, [(1, 1, at(7, 20))])
        self.assertEqual(r.log.rows, [])                              # the past one is not "missed"


class PendingTest(unittest.TestCase):
    def busy_rig(self, name, items=((480, 2),)):
        r = Rig(name, at(7, 59, 50), items)
        r.tick()
        r.feeder.busy = True                                          # a manual feed is running
        r.step(15, every=1)                                           # 08:00:05
        return r

    def test_busy_feeder_queues_then_starts_when_free(self):
        r = self.busy_rig("pend-start")
        self.assertEqual(r.feeder.calls, [])
        self.assertEqual(r.sched.pending, [(at(8, 0), 480, 2)])
        r.step(200, every=5)                                          # beyond the 120 s grace: still queued
        self.assertEqual(r.sched.pending, [(at(8, 0), 480, 2)])
        self.assertEqual(r.log.rows, [])
        r.feeder.busy = False
        r.step(1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        self.assertEqual(r.sched.pending, [])
        self.assertEqual(r.log.rows, [])

    def test_pending_expires_after_ten_minutes(self):
        r = self.busy_rig("pend-expire")
        r.step(535, every=5)                                          # 08:09:00
        self.assertEqual(len(r.sched.pending), 1)
        self.assertEqual(r.log.rows, [])
        r.step(70, every=5)                                           # 08:10:10
        self.assertEqual(r.sched.pending, [])
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 5)])   # 5: the feeder stayed busy
        r.feeder.busy = False
        r.step(60, every=5)
        self.assertEqual(r.feeder.calls, [])                          # not fed late
        self.assertEqual(len(r.log.rows), 1)
        self.assertGreaterEqual(read_alive(r.hal), at(8, 10))         # persisted with the missed row

    def test_pending_bound_is_exactly_ten_minutes(self):
        for waited, gone in ((599, False), (600, True)):
            r = Rig("pend-edge", at(7, 59), [(480, 2)])
            r.clock.pin = at(7, 59)
            r.tick()
            r.feeder.busy = True
            r.clock.pin = at(8, 0, 5)
            r.tick()
            r.clock.pin = at(8, 0) + waited
            r.tick()
            self.assertEqual(len(r.sched.pending), 0 if gone else 1, "waited %d" % waited)
            self.assertEqual(len(r.log.rows), 1 if gone else 0, "waited %d" % waited)

    def test_expired_entry_is_missed_even_if_the_feeder_just_got_free(self):
        r = self.busy_rig("pend-late-free")
        r.hal.advance(700)
        r.feeder.busy = False
        r.tick()
        self.assertEqual(r.feeder.calls, [])
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 5)])

    def test_clock_step_while_queued_is_logged_as_a_clock_skip(self):
        r = self.busy_rig("pend-clock")
        r.hal.set_time(r.hal.now() + 900)                             # NTP: the clock was 15 min slow
        r.tick()
        self.assertEqual(r.sched.pending, [])
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 6)])   # 6, not "busy": 5 s in the queue
        r.feeder.busy = False
        r.step(60, every=5)
        self.assertEqual(r.feeder.calls, [])

    def test_pending_dropped_silently_when_the_feed_time_was_removed(self):
        r = self.busy_rig("pend-removed")
        r.settings.data["schedule"]["feeds"] = feeds((600, 1))
        r.feeder.busy = False
        r.step(5)
        self.assertEqual((r.feeder.calls, r.log.rows, r.sched.pending), ([], [], []))

    def test_pending_dropped_silently_when_the_feed_time_was_disabled(self):
        r = self.busy_rig("pend-disabled")
        r.settings.data["schedule"]["feeds"][0]["on"] = False
        r.step(5)                                                     # dropped even while still busy
        self.assertEqual(r.sched.pending, [])
        r.feeder.busy = False
        r.settings.data["schedule"]["feeds"][0]["on"] = True          # switching back on does not revive it
        r.step(5)
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))

    def test_pending_dropped_silently_when_the_schedule_was_turned_off(self):
        r = self.busy_rig("pend-sched-off")
        r.settings.data["schedule"]["on"] = False
        r.feeder.busy = False
        r.step(5)
        self.assertEqual((r.feeder.calls, r.log.rows, r.sched.pending), ([], [], []))

    def test_pending_uses_the_portions_saved_meanwhile(self):
        r = self.busy_rig("pend-portions")
        r.settings.data["schedule"]["feeds"][0]["p"] = 1              # edited while it waited
        r.feeder.busy = False
        r.step(5)
        self.assertEqual(r.feeder.calls, [(1, 1, at(8, 0))])

    def test_two_feeds_one_minute_apart_with_a_long_first_feed(self):
        r = Rig("pend-two", at(7, 59, 50), [(480, 5), (481, 1)])
        r.feeder.hold = True                                          # each feed keeps the motor busy
        r.tick()
        r.step(15, every=1)
        self.assertEqual(r.feeder.calls, [(5, 1, at(8, 0))])
        r.step(60, every=1)                                           # 08:01 arrives during the first
        self.assertEqual(r.sched.pending, [(at(8, 1), 481, 1)])
        r.step(30, every=1)
        self.assertEqual(len(r.feeder.calls), 1)
        r.feeder.busy = False                                         # first feed done
        r.step(1)
        self.assertEqual(r.feeder.calls, [(5, 1, at(8, 0)), (1, 1, at(8, 1))])
        self.assertEqual((r.sched.pending, r.log.rows), ([], []))

    def test_two_occurrences_in_one_tick_start_in_order(self):
        r = Rig("pend-order", at(7, 59, 50), [(481, 1), (480, 5)])    # unsorted on purpose
        r.feeder.hold = True
        r.tick()
        r.hal.advance(100)                                            # 08:01:30: both inside the grace
        r.tick()
        self.assertEqual(r.feeder.calls, [(5, 1, at(8, 0))])
        self.assertEqual(r.sched.pending, [(at(8, 1), 481, 1)])
        r.step(3, every=1)
        self.assertEqual(len(r.feeder.calls), 1)
        r.feeder.busy = False
        r.step(1)
        self.assertEqual(r.feeder.calls[1:], [(1, 1, at(8, 1))])

    def test_cancel_pending_logs_missed_and_empties_the_queue(self):
        r = self.busy_rig("pend-cancel", items=((480, 2), (481, 3)))
        r.step(60, every=5)
        self.assertEqual(len(r.sched.pending), 2)
        r.sched.cancel_pending()
        self.assertEqual(r.sched.pending, [])
        # status 4: skipped because the owner pressed Stop
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 4), (at(8, 1), EST, 3, 0, 1, 4)])
        self.assertGreaterEqual(read_alive(r.hal), at(8, 1))
        r.feeder.busy = False
        r.step(120, every=5)
        self.assertEqual(r.feeder.calls, [])                          # Stop: nothing starts right after
        self.assertEqual(len(r.log.rows), 2)
        # and a reset right after Stop does not bring the feeds back
        b = r.reboot(at(8, 1, 40))
        b.tick()
        self.assertEqual(b.feeder.calls, [])
        self.assertEqual(len(r.log.rows), 2)

    def test_cancel_pending_with_an_empty_queue_does_nothing(self):
        r = Rig("pend-cancel-empty", at(7, 0), [(480, 2)])
        r.sched.cancel_pending()                                      # before initialisation
        self.assertIsNone(read_alive(r.hal))
        r.tick()
        before = read_alive(r.hal)
        r.hal.advance(30)
        r.sched.cancel_pending()
        self.assertEqual((r.log.rows, read_alive(r.hal)), ([], before))


class AliveTest(unittest.TestCase):
    def test_tick_period_and_stamp(self):
        r = Rig("alive-stamp", at(7, 0))
        self.assertEqual(r.sched.tick_ms, 1000)
        self.assertIsNone(r.sched.last_check_ts)
        r.clock.ok = False
        before = r.sched.stamp
        r.hal.advance(5)
        r.tick()                                                      # stamps although the clock is not ok
        self.assertGreaterEqual(r.hal.ticks_diff(r.sched.stamp, before), 5000)
        r.clock.ok = True
        before = r.sched.stamp
        r.hal.advance(5)
        r.tick()
        self.assertGreaterEqual(r.hal.ticks_diff(r.sched.stamp, before), 5000)

    def test_alive_is_never_written_before_initialisation(self):
        r = Rig("alive-none", 946684900, [(480, 2)])                  # power-on RTC: year 2000
        r.clock.ok = False
        r.tick()
        r.step(1200)                                                  # well past the 5 minute period
        r.sched.resync()
        r.sched.offset_changed(EST, EDT)
        r.sched.cancel_pending()
        self.assertIsNone(r.sched.last_check_ts)
        self.assertEqual(os.listdir(r.dir), [])
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))
        # the phone sets the clock: the watermark starts now, nothing is invented for the past
        r.hal.set_time(at(9, 0))
        r.clock.ok = True
        r.tick()
        self.assertAlmostEqual(r.sched.last_check_ts, at(9, 0), delta=2)
        self.assertEqual(read_alive(r.hal), r.sched.last_check_ts)
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))

    def test_alive_is_four_bytes_little_endian(self):
        r = Rig("alive-format", at(7, 0))
        r.clock.pin = 0x6B1A2C3D
        r.tick()
        with open(r.hal.path("alive.bin"), "rb") as f:
            self.assertEqual(f.read(), b"\x3d\x2c\x1a\x6b")

    def test_alive_is_refreshed_every_five_minutes(self):
        r = Rig("alive-period", at(7, 0), [(480, 2)])
        r.tick()
        first = read_alive(r.hal)
        self.assertAlmostEqual(first, at(7, 0), delta=2)
        r.step(290, every=10)
        self.assertEqual(read_alive(r.hal), first)                    # not on every tick
        r.step(20, every=10)
        second = read_alive(r.hal)
        self.assertAlmostEqual(second, at(7, 5), delta=12)
        self.assertGreater(second, first)
        r.step(280, every=10)
        self.assertEqual(read_alive(r.hal), second)

    def test_watermark_comes_from_alive_after_a_power_cut(self):
        r = Rig("alive-gap", at(7, 0), [(480, 2)])
        r.tick()                                                      # alive.bin = 07:00, then power is lost
        b = r.reboot(at(9, 0))
        b.tick()
        self.assertEqual(b.feeder.calls, [])
        self.assertEqual(b.missed(), [(at(8, 0), EST, 2, 0, 1, 2)])
        self.assertAlmostEqual(read_alive(b.hal), at(9, 0), delta=2)  # written with the missed row

    def test_occurrence_during_a_short_outage_is_still_fed(self):
        r = Rig("alive-short", at(7, 59, 0), [(480, 2)])
        r.tick()
        b = r.reboot(at(8, 0, 40))                                    # back 40 s after the feed time
        b.tick()
        self.assertEqual(b.feeder.calls, [(2, 1, at(8, 0))])
        self.assertEqual(b.log.rows, [])

    def test_alive_far_in_the_future_is_ignored(self):
        r = Rig("alive-future", at(7, 0), [(480, 2)])
        write_alive(r.hal, at(7, 0) + 100000)                         # more than a day off: garbage
        r.tick()
        self.assertAlmostEqual(r.sched.last_check_ts, at(7, 0), delta=2)
        r.step(3700)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])

    def test_alive_up_to_two_hours_ahead_is_kept(self):
        # The watermark never moves back at boot. The price: feed times inside the gap
        # are not given (and not logged), exactly as after a backward step while running.
        r = Rig("alive-ahead", at(7, 0), [(480, 2), (540, 1)])        # 08:00 and 09:00
        write_alive(r.hal, at(7, 0) + 5400)                           # 08:30
        r.tick()
        self.assertEqual(r.sched.last_check_ts, at(7, 0) + 5400)
        self.assertEqual(read_alive(r.hal), at(7, 0) + 5400)          # and the first write keeps it
        r.step(3700)                                                  # 08:01:40
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))
        r.step(3600)                                                  # 09:01:40: past the watermark
        self.assertEqual(r.feeder.calls, [(1, 1, at(9, 0))])
        self.assertEqual(r.log.rows, [])

    def test_saved_watermark_bound_is_exactly_two_hours(self):
        for ahead, kept in ((7200, True), (7201, False)):
            r = Rig("alive-edge", at(7, 0), [(480, 2)])
            r.clock.pin = at(7, 0)
            write_alive(r.hal, at(7, 0) + ahead)
            r.tick()
            self.assertEqual(r.sched.last_check_ts, at(7, 0) + (ahead if kept else 0), "ahead %d" % ahead)

    def test_reset_with_the_clock_behind_does_not_fire_again(self):
        # Watchdog, panic or brown-out reset: the ESP32 restores a clock that may be
        # behind. A watermark later than "now" must survive, or 08:00 is fed twice.
        r = Rig("alive-behind", at(7, 59, 50), [(480, 2)])
        r.feeder.hold = True
        r.tick()
        r.step(15, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        saved = read_alive(r.hal)
        self.assertGreaterEqual(saved, at(8, 0))
        b = r.reboot(at(7, 59, 35))                                   # the restored clock is 30 s slow
        b.tick()
        self.assertEqual(b.sched.last_check_ts, saved)
        self.assertEqual(read_alive(b.hal), saved)
        b.step(300, every=1)                                          # 08:00 comes round on the slow clock
        self.assertEqual((b.feeder.calls, b.log.rows), ([], []))
        b.step(86400, every=30)                                 # tomorrow it feeds as usual
        self.assertEqual(b.feeder.calls, [(2, 1, at(8, 0, day=1))])

    def queued_rig(self, name):
        """08:00 is queued behind a long manual feed and the 5 minute refresh has come."""
        r = Rig(name, at(7, 55, 1), [(480, 2)])
        r.tick()                                                      # alive.bin = 07:55:01
        r.feeder.busy = True
        r.step(305, every=1)                                          # 08:00:06
        self.assertEqual(r.sched.pending, [(at(8, 0), 480, 2)])
        self.assertGreater(r.sched.last_check_ts, at(8, 0))           # in RAM the watermark has moved on
        return r

    def test_alive_never_passes_a_queued_occurrence(self):
        r = self.queued_rig("alive-queued")
        self.assertEqual(read_alive(r.hal), at(8, 0) - 1)             # refreshed, but held below 08:00
        b = r.reboot(at(8, 0, 16))                                    # reset while it waits, inside the grace
        b.tick()
        self.assertEqual(b.feeder.calls, [(2, 1, at(8, 0))])          # the queue was lost, the feed is not
        self.assertEqual(b.log.rows, [])

    def test_queued_occurrence_lost_in_a_long_reset_is_logged(self):
        r = self.queued_rig("alive-queued-late")
        b = r.reboot(at(8, 5))                                        # back too late to feed
        b.tick()
        self.assertEqual(b.feeder.calls, [])
        self.assertEqual(b.missed(), [(at(8, 0), EST, 2, 0, 1, 2)])   # never silently

    def test_every_alive_write_stays_below_the_queue(self):
        r = self.queued_rig("alive-queued-all")
        r.sched.resync()                                              # timezone picked
        self.assertEqual(read_alive(r.hal), at(8, 0) - 1)
        r.sched.offset_changed(EDT, EST)                              # fall back: watermark an hour ahead
        self.assertGreater(r.sched.last_check_ts, at(8, 59))
        self.assertEqual(read_alive(r.hal), at(8, 0) + 3600 - 1)      # below 08:00 as the new offset places it
        r.settings.data["schedule"]["feeds"] = feeds((480, 2), (300, 1))
        r.sched.pending.append((at(5, 0), 300, 1))                    # an older entry, queued out of order
        r.sched.resync()
        self.assertEqual(read_alive(r.hal), at(5, 0) - 1)             # below the oldest, wherever it sits

    def test_alive_stays_below_the_second_of_two_queued(self):
        r = Rig("alive-two-queued", at(7, 59, 50), [(480, 5), (481, 1), (482, 1)])
        r.feeder.hold = True                                          # each feed keeps the motor busy
        r.tick()
        r.step(15, every=1)
        self.assertEqual(r.feeder.calls, [(5, 1, at(8, 0))])
        r.step(120, every=1)                                          # 08:02:05: two more wait
        self.assertEqual(r.sched.pending, [(at(8, 1), 481, 1), (at(8, 2), 482, 1)])
        r.feeder.busy = False                                         # the long feed is done
        r.step(1)
        self.assertEqual(r.feeder.calls[1:], [(1, 1, at(8, 1))])
        self.assertEqual(r.sched.pending, [(at(8, 2), 482, 1)])
        # written before the start: covers 08:01, not the 08:02 that still waits
        self.assertEqual(r.feeder.alive_at_start[1], at(8, 2) - 1)
        b = r.reboot(at(8, 2, 20))                                    # reset during the 08:01 feed
        b.tick()
        self.assertEqual(b.feeder.calls, [(1, 1, at(8, 2))])          # 08:02 is given, 08:01 not again
        self.assertEqual(b.log.rows, [])

    def test_alive_always_covers_a_started_occurrence(self):
        # Out of order (possible after an offset change or a clock step): holding the
        # value below what still waits must never uncover what was started.
        r = Rig("alive-floor", at(8, 1, 30), [(480, 2), (481, 1)])
        r.clock.pin = at(8, 1, 30)
        r.tick()
        r.feeder.hold = True
        r.sched.pending[:] = [(at(8, 1), 481, 1), (at(8, 0), 480, 2)]
        r.tick()
        self.assertEqual(r.feeder.calls, [(1, 1, at(8, 1))])
        self.assertEqual(r.feeder.alive_at_start, [at(8, 1)])         # not 07:59:59
        self.assertEqual(r.sched.pending, [(at(8, 0), 480, 2)])
        r.sched.resync()                                              # nor on any later write
        self.assertEqual(read_alive(r.hal), at(8, 1))

    def test_unwritable_alive_file_does_not_stop_feeding(self):
        r = Rig("alive-broken", at(7, 59, 50), [(480, 2)])
        os.mkdir(r.hal.path("alive.bin"))                             # every write fails (EISDIR)
        try:
            r.tick()
            self.assertEqual(r.sched.alive_errors, 1)
            r.step(5, every=1)
            self.assertEqual(r.sched.alive_errors, 1)                 # not retried on every tick
            r.step(10, every=1)
            self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])      # fed all the same
            self.assertEqual(r.sched.alive_errors, 2)                 # the write before the start was tried
            r.feeder.busy = True
            r.step(86400, every=30)                                   # tomorrow's 08:00 waits...
            r.sched.cancel_pending()                                  # ...and Stop does not raise either
            r.sched.resync()
            r.sched.offset_changed(EST, EDT)
            self.assertEqual(r.missed(), [(at(8, 0, day=1), EST, 2, 0, 1, 4)])
            self.assertEqual(len(r.feeder.calls), 1)
        finally:
            os.rmdir(r.hal.path("alive.bin"))

    def test_torn_alive_file_is_ignored(self):
        r = Rig("alive-torn", at(9, 0), [(480, 2)])
        with open(r.hal.path("alive.bin"), "wb") as f:
            f.write(b"\x01\x02")
        r.tick()
        self.assertAlmostEqual(r.sched.last_check_ts, at(9, 0), delta=2)
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))
        self.assertEqual(read_alive(r.hal), r.sched.last_check_ts)    # rewritten whole

    def test_alive_is_written_before_the_feed_starts(self):
        r = Rig("alive-before", at(7, 59), [(480, 2)])
        r.clock.pin = at(7, 59)
        r.tick()
        self.assertEqual(read_alive(r.hal), at(7, 59))
        r.clock.pin = at(8, 0, 7)
        r.tick()
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        # FakeFeeder read the file inside start(): the occurrence was already covered
        self.assertEqual(r.feeder.alive_at_start, [at(8, 0, 7)])

    def test_reset_mid_feed_does_not_fire_again(self):
        log = FakeLog()
        r = Rig("alive-refire", at(7, 59, 50), [(480, 2)], log=log)
        r.feeder.hold = True
        r.tick()
        r.step(15, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])          # motor running... and the board resets
        b = r.reboot(at(8, 0, 20))                                    # still inside the 120 s grace
        b.tick()
        b.step(300, every=5)
        self.assertEqual(b.feeder.calls, [])
        self.assertEqual(log.rows, [])                                # and not "missed" either
        b.step(86400 - 300, every=30)                                 # tomorrow it feeds as usual
        self.assertEqual(b.feeder.calls, [(2, 1, at(8, 0, day=1))])

    def test_one_missed_row_per_feed_time_after_a_long_gap(self):
        r = Rig("alive-days", at(7, 0), [(480, 2), (1080, 1), (720, 3)])
        r.settings.data["schedule"]["feeds"][2]["on"] = False
        r.tick()
        b = r.reboot(at(12, 0, day=3))                                # three days without power
        b.settings.data["schedule"]["feeds"][2]["on"] = False
        b.tick()
        self.assertEqual(b.feeder.calls, [])
        self.assertEqual(b.missed(), [(at(18, 0, day=2), EST, 1, 0, 1, 2),
                                      (at(8, 0, day=3), EST, 2, 0, 1, 2)])
        b.step(600)
        self.assertEqual(len(b.log.rows), 2)

    def test_two_boots_within_five_minutes_log_one_missed_row(self):
        r = Rig("alive-twice", at(7, 0), [(480, 2)])
        r.tick()
        b1 = r.reboot(at(9, 0))
        b1.tick()
        b1.step(60, every=5)
        self.assertEqual(len(r.log.rows), 1)
        b2 = b1.reboot(at(9, 3))                                      # before any 5 minute refresh
        b2.tick()
        b2.step(60, every=5)
        b3 = b2.reboot(at(9, 4, 30))
        b3.tick()
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 2)])
        self.assertEqual(b1.feeder.calls + b2.feeder.calls + b3.feeder.calls, [])

    def test_restarted_task_keeps_watermark_and_queue(self):
        r = Rig("alive-restart", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.feeder.busy = True
        r.step(15, every=1)
        # the supervisor restarts run() on the same object: nothing is re-read or lost
        write_alive(r.hal, at(6, 0))
        r.tick()
        self.assertEqual(r.sched.pending, [(at(8, 0), 480, 2)])
        self.assertGreater(r.sched.last_check_ts, at(8, 0))
        self.assertEqual(r.log.rows, [])


class ClockStepTest(unittest.TestCase):
    def fired_rig(self, name):
        r = Rig(name, at(7, 59, 50), [(480, 2)])
        r.tick()
        r.step(15, every=1)                                           # 08:00:05
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        return r

    def test_one_second_backward_step_does_not_fire_again(self):
        r = Rig("step-1s", at(7, 59, 58), [(480, 2)])
        r.tick()
        for _ in range(6):                                            # tick every second across 08:00
            r.step(1)
            if r.feeder.calls:
                break
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        mark = r.sched.last_check_ts
        r.hal.set_time(r.hal.now() - 1)
        r.tick()
        self.assertEqual(r.sched.last_check_ts, mark)                 # the watermark never moves back
        r.step(10, every=1)
        self.assertEqual(len(r.feeder.calls), 1)
        self.assertEqual(r.log.rows, [])

    def test_150_second_backward_step_does_not_fire_again(self):
        r = self.fired_rig("step-150s")
        mark = r.sched.last_check_ts
        r.hal.set_time(r.hal.now() - 150)                             # 07:57:35: 08:00 comes round again
        r.tick()
        self.assertEqual(r.sched.last_check_ts, mark)
        r.step(400, every=1)
        self.assertEqual(len(r.feeder.calls), 1)
        self.assertEqual(r.log.rows, [])
        self.assertGreater(r.sched.last_check_ts, mark)               # and it carries on afterwards
        r.step(86400 - 200, every=30)
        self.assertEqual(r.feeder.calls[1:], [(2, 1, at(8, 0, day=1))])

    def test_backward_step_while_a_feed_waits_does_not_strand_it(self):
        r = Rig("step-pending", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.feeder.busy = True
        r.step(15, every=1)
        r.hal.set_time(r.hal.now() - 150)
        r.feeder.busy = False
        r.tick()
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        r.step(400, every=1)
        self.assertEqual(len(r.feeder.calls), 1)                      # and 08:00 does not fire twice
        # alive.bin covers the occurrence even though the clock now reads earlier
        self.assertGreaterEqual(r.feeder.alive_at_start[0], at(8, 0))

    def stepped_back_while_queued(self, name):
        r = Rig(name, at(7, 59, 50), [(480, 2)])
        r.tick()
        r.feeder.busy = True
        r.step(15, every=1)                                           # 08:00:05, queued
        r.hal.set_time(r.hal.now() - 3 * 3600)                        # the clock had been 3 hours ahead
        r.tick()
        self.assertAlmostEqual(r.sched.last_check_ts, at(5, 0, 5), delta=2)
        self.assertEqual(r.sched.pending, [(at(8, 0), 480, 2)])
        return r

    def test_start_after_a_big_backward_step_still_covers_the_occurrence(self):
        r = self.stepped_back_while_queued("step-back-start")
        r.feeder.busy = False
        r.tick()
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        self.assertEqual(r.feeder.alive_at_start, [at(8, 0)])         # the occurrence, not the earlier "now"
        b = r.reboot(at(8, 0, 40))                                    # reset, and the clock is right again
        b.tick()
        b.step(300, every=5)
        self.assertEqual((b.feeder.calls, b.log.rows), ([], []))

    def test_stop_after_a_big_backward_step_still_covers_the_occurrence(self):
        r = self.stepped_back_while_queued("step-back-stop")
        r.sched.cancel_pending()
        self.assertEqual(read_alive(r.hal), at(8, 0))
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 4)])
        b = r.reboot(at(8, 0, 40))
        b.tick()
        b.step(300, every=5)
        self.assertEqual(b.feeder.calls, [])                          # the cancelled feed stays cancelled
        self.assertEqual(len(b.log.rows), 1)

    def test_badly_wrong_clock_resets_the_watermark(self):
        r = self.fired_rig("step-bad")
        r.hal.set_time(at(5, 0))                                      # the clock had been 3 hours ahead
        r.tick()
        self.assertAlmostEqual(r.sched.last_check_ts, at(5, 0), delta=2)
        self.assertEqual(len(r.feeder.calls), 1)
        self.assertEqual(r.log.rows, [])
        r.step(1800)
        self.assertAlmostEqual(r.sched.last_check_ts, at(5, 30), delta=2)

    def test_two_hours_back_is_not_yet_badly_wrong(self):
        r = self.fired_rig("step-2h")
        mark = r.sched.last_check_ts
        r.hal.set_time(r.hal.now() - 7000)
        r.tick()
        r.step(600)
        self.assertEqual(r.sched.last_check_ts, mark)

    def test_forward_step_beyond_grace_logs_missed(self):
        r = Rig("step-fwd", at(7, 50), [(480, 2), (1080, 1)])
        r.tick()
        r.hal.set_time(at(8, 10))                                     # NTP: the clock was 20 min slow
        r.tick()
        self.assertEqual(r.feeder.calls, [])
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 6)])   # 6: the clock jumped past it
        self.assertAlmostEqual(read_alive(r.hal), at(8, 10), delta=2)

    def test_forward_step_is_blamed_only_for_what_it_caused(self):
        r = Rig("step-fwd-mixed", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.hal.advance(200)                                            # the loop really stood still 200 s...
        r.hal.set_time(r.hal.now() + 100)                             # ...and the clock was stepped as well
        r.tick()
        # 290 s late, 190 s of it without the step: the feed was lost anyway (status 2)
        self.assertEqual(r.missed(), [(at(8, 0), EST, 2, 0, 1, 2)])
        self.assertEqual(r.feeder.calls, [])

    def test_forward_step_within_grace_fires(self):
        r = Rig("step-fwd-ok", at(7, 50), [(480, 2)])
        r.tick()
        r.hal.set_time(at(8, 1))
        r.tick()
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        self.assertEqual(r.log.rows, [])

    def test_resync_starts_over_from_now(self):
        r = Rig("step-resync", at(7, 50), [(480, 2)])
        r.tick()
        # the owner picks another timezone: local time jumps over 08:00
        r.hal.set_time(at(8, 1))
        r.sched.resync()
        self.assertAlmostEqual(r.sched.last_check_ts, at(8, 1), delta=2)
        self.assertEqual(read_alive(r.hal), r.sched.last_check_ts)
        r.tick()
        r.step(600)
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))      # neither fed nor "missed"


class LoopTest(unittest.TestCase):
    """The run() task with the real Feeder and Motor."""

    def rig(self, name, when, items):
        r = Rig(name, when, items)
        r.hal.motor_speed = 1000000
        r.motor = Motor(r.hal, r.settings)
        r.feeder = Feeder(r.hal, r.settings, r.clock, r.log, r.motor)
        r.sched = Scheduler(r.hal, r.settings, r.clock, r.feeder, r.log)
        r.sched.tick_ms = 1
        r.feeder.on_stop = r.sched.cancel_pending
        return r

    async def settle(self, r, rows):
        """Wait (a few real milliseconds at most) for `rows` finished log rows."""
        for _ in range(2000):
            if len(r.log.rows) >= rows and not r.feeder.busy:
                return
            await asyncio.sleep_ms(1)
        self.fail("scheduler loop did not get there")

    def test_loop_feeds_on_time_and_keeps_stamping(self):
        r = self.rig("loop-fire", at(7, 59, 50), [(480, 2)])

        async def main():
            task = asyncio.create_task(r.sched.run())
            await asyncio.sleep_ms(5)
            self.assertEqual(r.log.rows, [])
            before = r.sched.stamp
            r.hal.advance(15)
            await self.settle(r, 1)
            self.assertGreaterEqual(r.hal.ticks_diff(r.sched.stamp, before), 15000)
            r.hal.advance(60)
            await asyncio.sleep_ms(10)
            task.cancel()
            # a restarted task carries on from the same watermark
            task = asyncio.create_task(r.sched.run())
            r.hal.advance(60)
            await asyncio.sleep_ms(10)
            task.cancel()

        run(main())
        self.assertEqual(r.log.rows, [[1, at(8, 0), EST, 2, 20, 1, 0]])
        self.assertEqual(r.hal.back, 2048)
        self.assertTrue(r.hal.released)

    def test_loop_stamps_while_the_clock_is_not_ok(self):
        r = self.rig("loop-noclock", 946684900, [(480, 2)])
        r.clock.ok = False

        async def main():
            task = asyncio.create_task(r.sched.run())
            await asyncio.sleep_ms(5)
            before = r.sched.stamp
            r.hal.advance(40)
            await asyncio.sleep_ms(5)
            task.cancel()
            return r.hal.ticks_diff(r.sched.stamp, before)

        self.assertGreaterEqual(run(main()), 40000)
        self.assertEqual(os.listdir(r.dir), [])

    def test_scheduled_feed_waits_for_a_manual_feed_and_ignores_its_cooldown(self):
        r = self.rig("loop-busy", at(7, 59, 50), [(480, 1)])
        r.sched.tick()

        async def main():
            r.hal.advance(15)
            self.assertIsNone(r.feeder.start(3, 0))                   # by hand, just as 08:00 arrives
            r.sched.tick()
            self.assertEqual(r.sched.pending, [(at(8, 0), 480, 1)])
            await r.feeder.wait()
            self.assertEqual(r.feeder.status()["state"], "cooldown")
            r.sched.tick()
            self.assertTrue(r.feeder.busy)
            self.assertEqual(r.feeder.status()["sched_ts"], at(8, 0))
            await r.feeder.wait()

        run(main())
        self.assertEqual([row[3:] for row in r.log.rows], [[3, 30, 0, 0], [1, 10, 1, 0]])
        self.assertEqual(r.log.rows[1][1], at(8, 0))
        self.assertEqual(r.sched.pending, [])

    def test_stop_cancels_the_queued_scheduled_feed(self):
        r = self.rig("loop-stop", at(7, 59, 50), [(480, 1)])
        r.motor.progress_ms = 0
        r.sched.tick()

        async def main():
            r.hal.advance(15)
            r.feeder.start(5, 0)
            r.sched.tick()
            self.assertEqual(len(r.sched.pending), 1)
            while r.feeder.status()["pct"] < 20:
                await asyncio.sleep_ms(0)
            self.assertTrue(r.feeder.stop())                          # on_stop -> cancel_pending
            await r.feeder.wait()
            r.sched.tick()
            await asyncio.sleep_ms(2)

        run(main())
        self.assertFalse(r.feeder.busy)
        self.assertEqual(r.sched.pending, [])
        self.assertEqual(len(r.log.rows), 2)
        self.assertEqual((r.log.rows[0][5], r.log.rows[0][6]), (0, 1))            # manual, stopped
        self.assertEqual(r.log.rows[1][1:], [at(8, 0), EST, 1, 0, 1, 4])          # scheduled, skipped by Stop
        self.assertLess(r.hal.back, 5120)
