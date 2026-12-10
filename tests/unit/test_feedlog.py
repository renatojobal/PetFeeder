# feedlog.py: the 200-entry ring on flash with its RAM mirror (SPEC 4.2).
import os
import struct
import unittest

from hal_sim import HAL
from petfeeder import feedlog
from petfeeder.feedlog import FeedLog
from tmp_kit import tmpdir

T0 = 1796313600
FMT = "<IIhBBBBH"


def crc(rec):
    return (sum(rec[:14]) & 0xFFFF) ^ 0xA55A


def record(seq, ts=T0, off=-300, req=2, x10=20, src=0, st=0):
    body = struct.pack("<IIhBBBB", seq, ts, off, req, x10, src, st)
    return body + struct.pack("<H", crc(body))


class CountingLog(FeedLog):
    """Counts how many row tuples the read calls build."""
    built = 0

    def _row(self, o):
        self.built += 1
        return FeedLog._row(self, o)


class FeedLogTest(unittest.TestCase):
    def setUp(self):
        self.dir = tmpdir("feedlog")
        self.hal = HAL(self.dir)
        self.path = self.hal.path("feedlog.bin")
        self.log = FeedLog(self.hal)
        self.log.load()

    def raw(self):
        with open(self.path, "rb") as f:
            return f.read()

    def put(self, data):
        with open(self.path, "wb") as f:
            f.write(data)

    def reload(self, cls=FeedLog):
        log = cls(self.hal)
        log.load()
        return log

    def fill(self, n, log=None):
        log = log or self.log
        for i in range(n):
            log.append(T0 + i * 60, -300, 1 + i % 5, 10 * (1 + i % 5), i % 3, 0)
        return log

    def seqs(self, rows):
        return [r[0] for r in rows]

    def everything(self, log):
        return log.page(None, 500)[0]

    # -- empty ---------------------------------------------------------------
    def test_empty_log(self):
        log = self.log
        self.assertEqual((log.count, log.last_seq), (0, 0))
        self.assertEqual(log.page(), ([], False))
        self.assertEqual(log.page(10, 5), ([], False))
        self.assertEqual(log.since(0), [])
        self.assertEqual(os.listdir(self.dir), [])          # load() creates nothing

    # -- append / record format ----------------------------------------------
    def test_append_returns_monotonic_seq_from_one(self):
        log = self.log
        self.assertEqual(log.append(T0, -300, 2, 20, 0, 0), 1)
        self.assertEqual(log.append(T0 + 1, -300, 1, 0, 1, 2), 2)
        self.assertEqual(log.append(T0 + 2, 60, 5, 50, 2, 1), 3)
        self.assertEqual((log.count, log.last_seq), (3, 3))

    def test_row_is_the_seven_tuple(self):
        self.log.append(T0, -300, 2, 15, 1, 3)
        rows, more = self.log.page()
        self.assertEqual(rows, [(1, T0, -300, 2, 15, 1, 3)])
        self.assertFalse(more)

    def test_record_bytes_on_disk(self):
        self.log.append(T0, -300, 2, 20, 1, 0)
        raw = self.raw()
        self.assertEqual(len(raw), 16)
        self.assertEqual(raw, record(1, T0, -300, 2, 20, 1, 0))
        seq, ts, off, req, x10, src, st, c = struct.unpack(FMT, raw)
        self.assertEqual((seq, ts, off, req, x10, src, st), (1, T0, -300, 2, 20, 1, 0))
        self.assertEqual(c, (sum(raw[:14]) & 0xFFFF) ^ 0xA55A)

    def test_file_grows_one_record_at_a_time(self):
        for n in range(1, 6):
            self.log.append(T0 + n, 0, 1, 10, 0, 0)
            self.assertEqual(len(self.raw()), 16 * n)

    def test_status_values_and_is_missed(self):
        # the numbers are the on-flash format and the API's "st"/"why": they never change
        self.assertEqual((feedlog.ST_OK, feedlog.ST_STOPPED, feedlog.ST_MISSED, feedlog.ST_ERROR), (0, 1, 2, 3))
        self.assertEqual((feedlog.ST_SKIP_STOP, feedlog.ST_SKIP_BUSY, feedlog.ST_SKIP_CLOCK), (4, 5, 6))
        self.assertEqual([st for st in range(-1, 10) if feedlog.is_missed(st)], [2, 4, 5, 6])
        for st in (0, 1, 3, 7, 255):
            self.assertIs(feedlog.is_missed(st), False, "status %d" % st)
        self.assertIs(feedlog.is_missed(5), True)

    def test_every_missed_reason_round_trips(self):
        for st in (2, 4, 5, 6):
            self.log.append(T0 + st, -300, 2, 0, 1, st)
        log = self.reload()
        self.assertEqual([r[6] for r in log.page(None, 10)[0]], [6, 5, 4, 2])
        raw = self.raw()
        self.assertEqual([raw[i * 16 + 13] for i in range(4)], [2, 4, 5, 6])    # one status byte per record

    def test_field_extremes_round_trip(self):
        log = self.log
        log.append(4000000000, 840, 5, 50, 2, 3)            # ts above 2^31, largest offset
        log.append(T0, -720, 1, 0, 0, 2)
        want = [(2, T0, -720, 1, 0, 0, 2), (1, 4000000000, 840, 5, 50, 2, 3)]
        self.assertEqual(log.page()[0], want)
        self.assertEqual(self.reload().page()[0], want)

    def test_append_touches_exactly_one_slot(self):
        self.fill(10)
        before = self.raw()
        self.log.append(T0, 0, 1, 10, 0, 0)
        after = self.raw()
        self.assertEqual(after[:160], before)
        self.assertEqual(len(after), 176)

    # -- page ------------------------------------------------------------------
    def test_page_is_newest_first_with_more_flag(self):
        self.fill(7)
        rows, more = self.log.page(None, 3)
        self.assertEqual(self.seqs(rows), [7, 6, 5])
        self.assertTrue(more)
        rows, more = self.log.page(5, 3)
        self.assertEqual(self.seqs(rows), [4, 3, 2])
        self.assertTrue(more)
        rows, more = self.log.page(2, 3)
        self.assertEqual(self.seqs(rows), [1])
        self.assertFalse(more)
        self.assertEqual(self.log.page(1, 3), ([], False))

    def test_page_exact_fit_has_no_more(self):
        self.fill(6)
        rows, more = self.log.page(None, 6)
        self.assertEqual(self.seqs(rows), [6, 5, 4, 3, 2, 1])
        self.assertFalse(more)
        rows, more = self.log.page(4, 3)
        self.assertEqual((self.seqs(rows), more), ([3, 2, 1], False))

    def test_page_default_limit_is_50(self):
        self.fill(60)
        rows, more = self.log.page()
        self.assertEqual(self.seqs(rows), list(range(60, 10, -1)))
        self.assertTrue(more)

    def test_page_before_seq_beyond_the_end(self):
        self.fill(4)
        self.assertEqual(self.seqs(self.log.page(1000, 10)[0]), [4, 3, 2, 1])
        self.assertEqual(self.log.page(0, 10), ([], False))
        self.assertEqual(self.log.page(None, 0), ([], True))

    def test_paging_walks_the_whole_log_once(self):
        self.fill(230)
        seen = []
        before = None
        while True:
            rows, more = self.log.page(before, 50)
            seen += self.seqs(rows)
            if not more:
                break
            before = rows[-1][0]
        self.assertEqual(seen, list(range(230, 30, -1)))

    # -- since -----------------------------------------------------------------
    def test_since_filters_by_ts_in_ascending_seq_order(self):
        log = self.log
        for ts in (T0 + 100, T0 - 5, T0 + 50, T0, T0 - 1, T0 + 86400):
            log.append(ts, 0, 1, 10, 0, 0)
        rows = log.since(T0)
        self.assertEqual(self.seqs(rows), [1, 3, 4, 6])
        self.assertEqual([r[1] for r in rows], [T0 + 100, T0 + 50, T0, T0 + 86400])
        self.assertEqual(self.seqs(log.since(T0 + 86401)), [])
        self.assertEqual(self.seqs(log.since(0)), [1, 2, 3, 4, 5, 6])
        self.assertEqual(self.seqs(log.since(-500)), [1, 2, 3, 4, 5, 6])

    def test_since_ts_boundaries_across_the_16_bit_halves(self):
        log = self.log
        base = 0x6B120000                                   # low half 0: ts-1 differs in the high half
        for ts in (base - 1, base, base + 1, base + 0xFFFF, base + 0x10000):
            log.append(ts, 0, 1, 10, 0, 0)
        self.assertEqual(self.seqs(log.since(base - 1)), [1, 2, 3, 4, 5])
        self.assertEqual(self.seqs(log.since(base)), [2, 3, 4, 5])
        self.assertEqual(self.seqs(log.since(base + 1)), [3, 4, 5])
        self.assertEqual(self.seqs(log.since(base + 2)), [4, 5])
        self.assertEqual(self.seqs(log.since(base + 0x10000)), [5])
        self.assertEqual(self.seqs(log.since(base + 0x10001)), [])
        self.assertEqual(log.since(1 << 33), [])

    def test_since_keeps_the_newest_limit(self):
        self.fill(40)
        rows = self.log.since(T0)
        self.assertEqual(self.seqs(rows), list(range(11, 41)))          # default limit 30
        self.assertEqual(self.seqs(self.log.since(T0, 3)), [38, 39, 40])
        self.assertEqual(self.seqs(self.log.since(T0 + 37 * 60, 30)), [38, 39, 40])

    def test_reads_build_tuples_only_for_returned_rows(self):
        log = self.fill(200, CountingLog(self.hal))
        log.since(T0 + 197 * 60)
        self.assertEqual(log.built, 3)
        log.built = 0
        rows, more = log.page(150, 10)
        self.assertEqual((len(rows), more, log.built), (10, True, 10))

    # -- update ----------------------------------------------------------------
    def test_update_rewrites_the_slot_in_place(self):
        log = self.fill(5)
        seq = log.append(T0 + 999, -300, 3, 0, 1, 3)        # write-ahead row of a feed
        log.append(T0 + 1000, -300, 1, 10, 0, 0)
        before = self.raw()
        log.update(seq, 20, 1)
        after = self.raw()
        self.assertEqual(log.page(seq + 1, 1)[0], [(seq, T0 + 999, -300, 3, 20, 1, 1)])
        self.assertEqual(len(after), len(before))
        o = (seq - 1) * 16
        self.assertEqual(after[:o], before[:o])
        self.assertEqual(after[o + 16:], before[o + 16:])
        self.assertEqual(after[o:o + 16], record(seq, T0 + 999, -300, 3, 20, 1, 1))     # crc redone
        self.assertEqual((log.count, log.last_seq), (7, 7))
        self.assertEqual(self.everything(self.reload()), self.everything(log))

    def test_update_several_times(self):
        log = self.log
        seq = log.append(T0, 0, 3, 0, 0, 3)
        for x10 in (10, 20, 30):
            log.update(seq, x10, 3)
            self.assertEqual(self.reload().page()[0], [(1, T0, 0, 3, x10, 0, 3)])
        log.update(seq, 30, 0)
        self.assertEqual(self.reload().page()[0], [(1, T0, 0, 3, 30, 0, 0)])

    def test_update_of_an_evicted_seq_is_a_noop(self):
        log = self.fill(205)                                # seq 1..5 have been overwritten
        rows = self.everything(log)
        before = self.raw()
        for seq in (1, 5):
            log.update(seq, 50, 1)
        self.assertEqual(self.raw(), before)
        self.assertEqual(self.everything(log), rows)

    def test_update_of_an_unknown_seq_is_a_noop(self):
        log = self.fill(3)
        before = self.raw()
        for seq in (0, -1, 4, 203, 999):
            log.update(seq, 50, 1)
        self.assertEqual(self.raw(), before)
        self.assertEqual(self.seqs(self.everything(log)), [3, 2, 1])
        self.assertEqual((log.count, log.last_seq), (3, 3))

    # -- ring ------------------------------------------------------------------
    def test_wraps_past_200_entries(self):
        log = self.fill(450)
        self.assertEqual((log.count, log.last_seq), (200, 450))
        self.assertEqual(len(self.raw()), 3200)
        rows = self.everything(log)
        self.assertEqual(self.seqs(rows), list(range(450, 250, -1)))
        self.assertEqual(rows[0][1], T0 + 449 * 60)
        self.assertEqual(rows[-1][1], T0 + 250 * 60)
        self.assertEqual(self.seqs(log.since(0, 500)), list(range(251, 451)))
        self.assertEqual(log.page(251, 10), ([], False))    # older ones are gone

    def test_slot_is_seq_minus_one_mod_200(self):
        log = self.fill(203)
        raw = self.raw()
        self.assertEqual(struct.unpack_from("<I", raw, 0)[0], 201)
        self.assertEqual(struct.unpack_from("<I", raw, 2 * 16)[0], 203)
        self.assertEqual(struct.unpack_from("<I", raw, 3 * 16)[0], 4)
        self.assertEqual(struct.unpack_from("<I", raw, 199 * 16)[0], 200)

    def test_wrapped_write_stays_in_place(self):
        log = self.fill(200)
        before = self.raw()
        log.append(T0, 0, 1, 10, 0, 0)                      # seq 201 -> slot 0
        after = self.raw()
        self.assertEqual(len(after), 3200)
        self.assertEqual(after[16:], before[16:])
        self.assertNotEqual(after[:16], before[:16])

    # -- reload ----------------------------------------------------------------
    def test_reload_from_disk(self):
        log = self.fill(37)
        log.update(30, 5, 1)
        again = self.reload()
        self.assertEqual((again.count, again.last_seq), (37, 37))
        self.assertEqual(self.everything(again), self.everything(log))
        self.assertEqual(again.append(T0, 0, 1, 10, 0, 0), 38)

    def test_reload_after_wrap(self):
        log = self.fill(317)
        again = self.reload()
        self.assertEqual((again.count, again.last_seq), (200, 317))
        self.assertEqual(self.everything(again), self.everything(log))
        self.assertEqual(again.append(T0, 0, 1, 10, 0, 0), 318)
        self.assertEqual(self.seqs(again.page(None, 2)[0]), [318, 317])

    def test_load_twice_gives_the_same_state(self):
        log = self.fill(12)
        rows = self.everything(log)
        log.load()
        self.assertEqual((log.count, log.last_seq), (12, 12))
        self.assertEqual(self.everything(log), rows)
        os.remove(self.path)
        log.load()                                          # and the mirror really is re-read
        self.assertEqual((log.count, log.last_seq, self.everything(log)), (0, 0, []))

    # -- corruption ------------------------------------------------------------
    def test_torn_slot_is_ignored(self):
        self.fill(10)
        raw = bytearray(self.raw())
        raw[4 * 16 + 5] ^= 0x40                             # one flipped bit in seq 5
        self.put(raw)
        log = self.reload()
        self.assertEqual((log.count, log.last_seq), (9, 10))
        self.assertEqual(self.seqs(self.everything(log)), [10, 9, 8, 7, 6, 4, 3, 2, 1])
        self.assertEqual(self.seqs(log.since(0)), [1, 2, 3, 4, 6, 7, 8, 9, 10])
        log.update(5, 50, 0)                                # the torn record cannot be updated back to life
        self.assertEqual(self.raw(), bytes(raw))

    def test_every_single_byte_is_covered_by_the_crc(self):
        self.fill(1)
        good = self.raw()
        for i in range(16):
            raw = bytearray(good)
            raw[i] ^= 0x01
            self.put(raw)
            self.assertEqual(self.reload().count, 0, "byte %d" % i)

    def test_torn_newest_slot_reuses_its_seq(self):
        self.fill(6)
        raw = bytearray(self.raw())
        for i in range(5 * 16 + 8, 6 * 16):                 # the power failed half way through seq 6
            raw[i] = 0xFF
        self.put(raw)
        log = self.reload()
        self.assertEqual((log.count, log.last_seq), (5, 5))
        self.assertEqual(log.append(T0 + 7, 0, 2, 20, 0, 0), 6)
        self.assertEqual(self.seqs(self.everything(self.reload())), [6, 5, 4, 3, 2, 1])

    def test_blank_and_garbage_files(self):
        for data in (bytes(3200), b"\xff" * 3200, b"\xa5" * 1000, b"x", b""):
            self.put(data)
            log = self.reload()
            self.assertEqual((log.count, log.last_seq), (0, 0))
            self.assertEqual(log.page(), ([], False))
            self.assertEqual(log.since(0), [])

    def test_truncated_file(self):
        self.fill(10)
        self.put(self.raw()[:3 * 16 + 7])                   # seq 4 is cut in half
        log = self.reload()
        self.assertEqual((log.count, log.last_seq), (3, 3))
        self.assertEqual(log.append(T0, 0, 1, 10, 0, 0), 4)
        self.assertEqual(self.seqs(self.everything(self.reload())), [4, 3, 2, 1])

    def test_short_file_is_extended_as_needed(self):
        self.fill(10)
        self.put(self.raw()[:16])                           # only seq 1 reached the flash
        self.log.append(T0, 0, 1, 10, 0, 0)                 # the running feeder writes seq 11 -> slot 10
        raw = self.raw()
        self.assertEqual(len(raw), 11 * 16)
        self.assertEqual(raw[16:160], bytes(144))           # padding, never a valid record
        log = self.reload()
        self.assertEqual(self.seqs(self.everything(log)), [11, 1])
        self.assertEqual((log.count, log.last_seq), (2, 11))

    def test_missing_file_is_recreated_mid_run(self):
        self.fill(3)
        os.remove(self.path)
        self.log.append(T0, 0, 1, 10, 0, 0)
        self.assertEqual(len(self.raw()), 64)
        self.assertEqual(self.seqs(self.everything(self.reload())), [4])

    def test_record_in_the_wrong_slot_is_ignored(self):
        self.put(record(1) + record(7) + record(3))         # seq 7 does not belong in slot 1
        log = self.reload()
        self.assertEqual(self.seqs(self.everything(log)), [3, 1])
        self.assertEqual((log.count, log.last_seq), (2, 3))

    def test_seq_zero_is_never_a_record(self):
        self.put(record(0) + record(2))
        log = self.reload()
        self.assertEqual(self.seqs(self.everything(log)), [2])

    def test_highest_seq_wins_and_stale_slots_are_dropped(self):
        # slot 0 still holds seq 1 although the log has moved on to seq 405 (its overwrites were lost)
        data = bytearray(3200)
        data[0:16] = record(1)
        for seq in (403, 404, 405):
            o = ((seq - 1) % 200) * 16
            data[o:o + 16] = record(seq)
        self.put(data)
        log = self.reload()
        self.assertEqual((log.count, log.last_seq), (3, 405))
        self.assertEqual(self.seqs(self.everything(log)), [405, 404, 403])
        self.assertEqual(self.seqs(log.since(0)), [403, 404, 405])
        self.assertEqual(log.append(T0, 0, 1, 10, 0, 0), 406)

    def test_file_longer_than_the_ring_is_tolerated(self):
        self.fill(3)
        self.put(self.raw() + bytes(3200 - 48) + record(999) * 4)
        log = self.reload()
        self.assertEqual((log.count, log.last_seq), (3, 3))

    def test_write_failure_keeps_the_mirror_and_never_raises(self):
        log = self.fill(2)
        self.hal._dir = self.dir + "/missing"               # every open() fails from now on
        self.assertEqual(log.append(T0, 0, 1, 10, 0, 0), 3)
        log.update(3, 5, 1)
        self.assertEqual(log.write_errors, 2)
        self.assertEqual(log.page(None, 1)[0], [(3, T0, 0, 1, 5, 0, 1)])
        self.assertEqual((log.count, log.last_seq), (3, 3))
