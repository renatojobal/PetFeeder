# Scheduler (SPEC 6.4), the parts about a watermark that has to move with something else:
# DST (offset_changed, also while a feed waits in the queue) and a clock that ran ahead while
# the schedule was not armed.
#
# The rig is test_schedule_rig's. These classes live in a file of their own because one
# module with all the scheduler tests no longer compiled in the 400 KB heap of the second unit
# stage (SPEC 2.1).
import unittest

from test_schedule_rig import EDT, EST, Rig, at, feeds, read_alive


class DstTest(unittest.TestCase):
    def test_fall_back_does_not_repeat_a_local_time(self):
        r = Rig("dst-back", at(1, 29, 55, off=EDT), [(90, 2), (115, 1)], off=EDT)   # 01:30 and 01:55
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(1, 30, off=EDT))])
        r.step(20 * 60)                                               # 01:50:05 EDT
        mark = r.sched.last_check_ts
        # the phone reports the new offset: it is 00:50:05 EST now
        r.settings.data["tz_offset_min"] = EST
        r.sched.offset_changed(EDT, EST)
        self.assertEqual(r.sched.last_check_ts, mark + 3600)          # same local time as before
        r.step(45 * 60, every=20)                                     # 01:35:05 EST: 01:30 came round again
        self.assertEqual(len(r.feeder.calls), 1)
        self.assertEqual(r.log.rows, [])
        r.step(30 * 60, every=20)                                     # 02:05 EST
        # 01:55 had not happened before the change, so it is fed once
        self.assertEqual(r.feeder.calls[1:], [(1, 1, at(1, 55, off=EST))])
        self.assertEqual(r.log.rows, [])
        r.step(86400, every=30)                                       # next night: both, once each
        self.assertEqual(r.feeder.calls[2:], [(2, 1, at(1, 30, day=1, off=EST)),
                                              (1, 1, at(1, 55, day=1, off=EST))])

    def test_spring_forward_does_not_silently_drop(self):
        r = Rig("dst-fwd", at(1, 59, 0, off=EST), [(150, 2), (189, 1)], off=EST)    # 02:30 and 03:09
        r.tick()
        r.step(11 * 60)                                               # 02:10 EST
        self.assertEqual((r.feeder.calls, r.log.rows), ([], []))
        mark = r.sched.last_check_ts
        # the phone reports the new offset: it is 03:10 EDT now, 02:30 never existed for the feeder
        r.settings.data["tz_offset_min"] = EDT
        r.sched.offset_changed(EST, EDT)
        self.assertEqual(r.sched.last_check_ts, mark - 3600)
        r.tick()
        self.assertEqual(r.missed(), [(at(2, 30, off=EDT), EDT, 2, 0, 1, 6)])      # too late: logged (6: jumped over)
        self.assertEqual(r.feeder.calls, [(1, 1, at(3, 9, off=EDT))])              # 60 s late: fed
        r.step(600)
        self.assertEqual((len(r.log.rows), len(r.feeder.calls)), (1, 1))

    def test_spring_forward_survives_a_reset(self):
        r = Rig("dst-fwd-reset", at(1, 59, 0, off=EST), [(150, 2)], off=EST)
        r.tick()
        r.step(11 * 60)
        r.settings.data["tz_offset_min"] = EDT
        r.sched.offset_changed(EST, EDT)                              # persisted at once
        b = r.reboot(at(3, 11, off=EDT))
        b.tick()
        self.assertEqual(b.missed(), [(at(2, 30, off=EDT), EDT, 2, 0, 1, 2)])

    def test_fall_back_survives_a_reset(self):
        r = Rig("dst-back-reset", at(1, 44, 55, off=EDT), [(105, 2)], off=EDT)     # 01:45
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(1, 45, off=EDT))])
        r.step(5 * 60)                                                # 01:50 EDT
        r.settings.data["tz_offset_min"] = EST
        r.sched.offset_changed(EDT, EST)                              # watermark an hour ahead, persisted
        b = r.reboot(at(0, 52, off=EST))                              # any restart inside the repeated hour
        b.tick()
        self.assertGreater(b.sched.last_check_ts, at(1, 45, off=EST))
        b.step(70 * 60, every=20)                                     # 02:02 EST: 01:45 came round again
        self.assertEqual((b.feeder.calls, b.log.rows), ([], []))
        b.step(86400, every=30)
        self.assertEqual(b.feeder.calls, [(2, 1, at(1, 45, day=1, off=EST))])

    # -- the offset changes while a scheduled feed waits for the feeder (RR-SCHED-1) ----
    def test_fall_back_with_a_feed_queued_survives_a_reset(self):
        r = Rig("dst-back-queued", at(7, 29, 55, off=EDT), [(450, 1), (474, 1)], off=EDT)   # 07:30 and 07:54
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(1, 1, at(7, 30, off=EDT))])
        r.step(23 * 60 + 35)                                          # 07:53:40
        r.feeder.busy = True                                          # a feed by hand is running
        r.step(30, every=1)                                           # 07:54:10: 07:54 waits
        self.assertEqual(r.sched.pending, [(at(7, 54, off=EDT), 474, 1)])
        r.settings.data["tz_offset_min"] = EST
        r.sched.offset_changed(EDT, EST)                              # it is 06:54:10 EST now
        # held below 07:54 as the new offset places it: the hour that repeats stays covered
        self.assertEqual(read_alive(r.hal), at(7, 54, off=EST) - 1)
        r.step(5, every=1)
        self.assertEqual(read_alive(r.hal), at(7, 54, off=EST) - 1)
        b = r.reboot(r.hal.now() + 5)                                 # reset while it still waits
        b.tick()
        b.step(45 * 60, every=20)                                     # 07:39 EST: 07:30 came round again
        self.assertEqual((b.feeder.calls, b.log.rows), ([], []))      # ...and is not given twice
        b.step(30 * 60, every=20)                                     # 08:09 EST
        self.assertEqual(b.feeder.calls, [(1, 1, at(7, 54, off=EST))])   # the one that was lost with the queue
        self.assertEqual(b.log.rows, [])

    def test_spring_forward_with_a_feed_queued_survives_a_reset(self):
        r = Rig("dst-fwd-queued", at(6, 56, 40, off=EST), [(417, 1)], off=EST)     # 06:57
        r.tick()
        r.feeder.busy = True
        r.step(30, every=1)                                           # 06:57:10: it waits
        self.assertEqual(r.sched.pending, [(at(6, 57, off=EST), 417, 1)])
        r.settings.data["tz_offset_min"] = EDT
        r.sched.offset_changed(EST, EDT)                              # it is 07:57:10 EDT now
        self.assertEqual(read_alive(r.hal), at(6, 57, off=EDT) - 1)
        r.step(5, every=1)
        self.assertEqual(read_alive(r.hal), at(6, 57, off=EDT) - 1)
        b = r.reboot(r.hal.now() + 5)
        b.tick()
        b.step(600, every=20)
        self.assertEqual(b.feeder.calls, [])                          # an hour late by the new offset
        self.assertEqual(b.missed(), [(at(6, 57, off=EDT), EDT, 1, 0, 1, 2)])     # but it did not vanish

    def test_offset_change_with_a_feed_queued_and_no_reset_feeds_it_once(self):
        for name, old, new in (("dst-back-queued-run", EDT, EST), ("dst-fwd-queued-run", EST, EDT)):
            r = Rig(name, at(6, 56, 40, off=old), [(417, 1)], off=old)
            r.tick()
            r.feeder.busy = True
            r.step(30, every=1)
            r.settings.data["tz_offset_min"] = new
            r.sched.offset_changed(old, new)
            r.step(60, every=1)
            r.feeder.busy = False
            r.step(1)
            self.assertEqual(r.feeder.calls, [(1, 1, at(6, 57, off=old))], name)
            self.assertEqual((r.sched.pending, r.sched._held), ([], {}), name)
            # what was written before the start covers 06:57 under the new offset as well
            self.assertGreaterEqual(r.feeder.alive_at_start[0], at(6, 57, off=new), name)
            b = r.reboot(r.hal.now() + 5)
            b.tick()
            b.step(2 * 3600, every=20)
            self.assertEqual((b.feeder.calls, b.log.rows), ([], []), name)

    def test_fall_back_keeps_alive_above_what_was_started_under_the_old_offset(self):
        # An older entry is still queued (out of order). Holding alive.bin below it must not
        # uncover 07:30, which was given under the old offset and comes round again at 07:30 EST.
        r = Rig("dst-back-floor", at(7, 29, 55, off=EDT), [(440, 1), (450, 1)], off=EDT)    # 07:20 and 07:30
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(1, 1, at(7, 30, off=EDT))])
        r.feeder.busy = True
        r.sched.pending.append((at(7, 20, off=EDT), 440, 1))
        r.settings.data["tz_offset_min"] = EST
        r.sched.offset_changed(EDT, EST)
        self.assertEqual(read_alive(r.hal), at(7, 30, off=EST))
        b = r.reboot(r.hal.now() + 5)
        b.tick()
        b.step(3700, every=20)                                        # past 07:30 EST
        self.assertEqual(b.feeder.calls, [])

    def test_stop_after_an_offset_change_covers_the_cancelled_feed(self):
        r = Rig("dst-fwd-queued-stop", at(6, 56, 40, off=EST), [(417, 1), (460, 1)], off=EST)  # 06:57, 07:40
        r.tick()
        r.feeder.busy = True
        r.step(30, every=1)
        r.settings.data["tz_offset_min"] = EDT
        r.sched.offset_changed(EST, EDT)                              # 07:57:10 EDT: 07:40 was jumped over
        r.sched.cancel_pending()                                      # Stop, before the next tick
        self.assertEqual(r.sched._held, {})
        self.assertEqual(r.missed(), [(at(6, 57, off=EST), EDT, 1, 0, 1, 4)])
        b = r.reboot(r.hal.now() + 5)
        b.tick()
        # the cancelled one stays cancelled; the one the offset jumped over still gets its row
        self.assertEqual(b.feeder.calls, [])
        self.assertEqual(b.missed()[1:], [(at(7, 40, off=EDT), EDT, 1, 0, 1, 2)])

    def test_offset_change_before_the_first_tick_shifts_the_saved_watermark(self):
        r = Rig("dst-early", at(8, 29, 55, off=EDT), [(510, 2)], off=EDT)          # 08:30
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 30, off=EDT))])
        saved = read_alive(r.hal)
        b = r.reboot(946684900)                                       # power cut: the clock is unknown
        b.clock.ok = False
        b.tick()
        # the phone gets there before NTP: it sets the time and reports the winter offset
        b.hal.set_time(at(7, 45, off=EST))
        b.clock.ok = True
        b.settings.data["tz_offset_min"] = EST
        b.sched.offset_changed(EDT, EST)
        self.assertIsNone(b.sched.last_check_ts)                      # still not initialised...
        self.assertEqual(read_alive(b.hal), saved + 3600)             # ...but the file moved with the offset
        b.tick()
        self.assertEqual(b.sched.last_check_ts, saved + 3600)
        self.assertEqual(read_alive(b.hal), saved + 3600)
        b.step(50 * 60, every=20)                                     # 08:35 EST: 08:30 came round again
        self.assertEqual((b.feeder.calls, b.log.rows), ([], []))
        b.step(86400, every=30)
        self.assertEqual(b.feeder.calls, [(2, 1, at(8, 30, day=1, off=EST))])


class UnarmedTest(unittest.TestCase):
    """The watermark only has to stay where the schedule was armed (RR-NET-1)."""

    def unarmed_rig(self, name, wrong_by):
        """A feeder with the schedule switched off whose first clock after a power cut is
        `wrong_by` seconds off (set by a phone without a session), then put right."""
        r = Rig(name, at(4, 0), [(330, 1)])                           # 05:30
        r.settings.data["schedule"]["on"] = False
        r.tick()
        r.step(600)
        self.assertEqual(read_alive(r.hal), at(4, 10))
        b = r.reboot(at(5, 0) + wrong_by)                             # power cut; it is 05:00
        b.settings.data["schedule"]["on"] = False
        b.tick()
        b.step(2, every=1)
        b.hal.set_time(at(5, 0, 3))                                   # the owner's phone corrects it
        b.tick()
        return b

    def test_watermark_reached_while_unarmed_gives_way_to_a_corrected_clock(self):
        b = self.unarmed_rig("unarmed-ahead", 5400)
        self.assertEqual(b.sched.last_check_ts, at(5, 0, 3))          # not 06:30: nothing was armed meanwhile
        self.assertEqual(read_alive(b.hal), at(5, 0, 3))              # and a reset does not bring 06:30 back
        b.settings.data["schedule"]["on"] = True                      # the owner switches the schedule on
        b.step(31 * 60, every=5)
        self.assertEqual(b.feeder.calls, [(1, 1, at(5, 30))])         # 05:30 is given, at its time
        self.assertEqual(b.log.rows, [])
        b.step(2 * 3600, every=20)
        self.assertEqual(len(b.feeder.calls), 1)

    def test_schedule_switched_on_before_the_clock_is_corrected(self):
        # The other order: the tick between the two has seen an armed schedule, so the watermark
        # stays (SPEC 15); whatever happens, nothing is given twice.
        r = Rig("unarmed-ahead-armed-first", at(4, 0), [(330, 1)])
        r.settings.data["schedule"]["on"] = False
        r.tick()
        b = r.reboot(at(5, 0) + 5400)
        b.settings.data["schedule"]["on"] = False
        b.tick()
        b.settings.data["schedule"]["on"] = True
        b.step(1)
        mark = b.sched.last_check_ts
        b.hal.set_time(at(5, 0, 3))
        b.tick()
        self.assertEqual(b.sched.last_check_ts, mark)

    def test_clock_behind_while_unarmed_is_corrected_cleanly(self):
        b = self.unarmed_rig("unarmed-behind", -1800)
        b.settings.data["schedule"]["on"] = True
        b.step(31 * 60, every=5)
        self.assertEqual((b.feeder.calls, b.log.rows), ([(1, 1, at(5, 30))], []))

    def test_no_enabled_feed_counts_as_unarmed(self):
        r = Rig("unarmed-no-feed", at(4, 0))                          # schedule on, but no feed time at all
        r.tick()
        r = r.reboot(at(5, 0) + 5400)
        r.tick()
        r.step(2, every=1)
        r.hal.set_time(at(5, 0, 3))
        r.tick()
        self.assertEqual(r.sched.last_check_ts, at(5, 0, 3))
        r.settings.data["schedule"]["feeds"] = feeds((330, 1))        # the first feed time is added
        r.step(31 * 60, every=5)
        self.assertEqual((r.feeder.calls, r.log.rows), ([(1, 1, at(5, 30))], []))

    def test_wrong_offset_while_unarmed_gives_way_when_it_is_corrected(self):
        r = Rig("unarmed-offset", at(5, 0), [(330, 1)])
        r.settings.data["schedule"]["on"] = False
        r.tick()
        r.step(2, every=1)
        for old, new in ((EST, EDT), (EDT, EST)):                     # a stranger's offset, then the owner's
            r.settings.data["tz_offset_min"] = new
            r.sched.offset_changed(old, new)
            r.step(1)
        self.assertEqual(r.sched.last_check_ts, r.hal.now())          # not an hour ahead
        r.settings.data["schedule"]["on"] = True
        r.step(31 * 60, every=5)
        self.assertEqual((r.feeder.calls, r.log.rows), ([(1, 1, at(5, 30))], []))

    def test_switching_the_schedule_off_and_on_does_not_release_a_held_watermark(self):
        # Armed, fed, clock stepped back: the hold is what stops a second feed. Toggling the
        # schedule (or the feed) while it lasts must not end it.
        r = Rig("step-toggle", at(7, 59, 50), [(480, 2)])
        r.tick()
        r.step(15, every=1)                                           # 08:00:05
        self.assertEqual(r.feeder.calls, [(2, 1, at(8, 0))])
        mark = r.sched.last_check_ts
        r.hal.set_time(r.hal.now() - 150)                             # 07:57:35: 08:00 comes round again
        r.tick()
        for on in (False, True):
            r.settings.data["schedule"]["on"] = on
            r.step(2, every=1)
            self.assertEqual(r.sched.last_check_ts, mark)
        r.step(400, every=1)
        self.assertEqual(len(r.feeder.calls), 1)
        self.assertEqual(r.log.rows, [])

    def test_fall_back_while_the_schedule_is_off_keeps_what_was_fed_before(self):
        r = Rig("dst-back-off", at(1, 29, 55, off=EDT), [(90, 2)], off=EDT)        # 01:30
        r.tick()
        r.step(10, every=1)
        self.assertEqual(r.feeder.calls, [(2, 1, at(1, 30, off=EDT))])
        r.step(60)                                                    # 01:31:05, the last armed tick
        r.settings.data["schedule"]["on"] = False
        r.step(19 * 60)                                               # 01:50:05 EDT
        r.settings.data["tz_offset_min"] = EST
        r.sched.offset_changed(EDT, EST)                              # 00:50:05 EST
        r.step(60)
        self.assertEqual(r.sched.last_check_ts, at(1, 31, 5, off=EST))   # back to where it was armed, no further
        r.settings.data["schedule"]["on"] = True
        r.step(45 * 60, every=20)                                     # 01:36 EST: 01:30 came round again
        self.assertEqual(len(r.feeder.calls), 1)
        self.assertEqual(r.log.rows, [])
