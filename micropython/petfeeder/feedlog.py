# feedlog.py -- the feed register: a ring of 200 fixed 16-byte records on flash (SPEC 4.2).
#
# The whole file is mirrored in RAM (3200 bytes) at boot and every read is served from
# the mirror. A write changes the mirror and exactly one 16-byte slot of the file, in
# place, so a reset in the middle of a write can tear at most that one record; its crc
# then fails and the slot is ignored on the next boot.
#
# Record "<IIhBBBBH": seq, ts, tz_offset_min, requested, given_x10, source, status, crc.
# A row is the tuple (seq, ts, off, req, x10, src, st).
import struct

SLOTS = 200
SIZE = 16
NAME = "feedlog.bin"
_FMT = "<IIhBBBBH"

# The status byte. Four of the values mean "this scheduled feed was not given" and
# differ only in the reason; is_missed() is the one test for all of them.
ST_OK = 0
ST_STOPPED = 1        # the owner pressed Stop while it ran
ST_MISSED = 2         # the feeder was off, or its clock was not known
ST_ERROR = 3          # interrupted; also the write-ahead value while a feed runs
ST_SKIP_STOP = 4      # the owner pressed Stop while it was queued
ST_SKIP_BUSY = 5      # the feeder stayed busy until the queue entry expired
ST_SKIP_CLOCK = 6     # the clock or the timezone offset jumped forward past it


def is_missed(status):
    return status == ST_MISSED or ST_SKIP_STOP <= status <= ST_SKIP_CLOCK


def _u8(v):
    return 0 if v < 0 else 255 if v > 255 else int(v)


class FeedLog:
    def __init__(self, hal):
        self.hal = hal
        self._buf = bytearray(SLOTS * SIZE)
        self.count = 0
        self.last_seq = 0
        self.write_errors = 0

    # -- record helpers (plain ints only: nothing here allocates) -----------
    def _seq(self, o):
        b = self._buf
        return b[o] | b[o + 1] << 8 | b[o + 2] << 16 | b[o + 3] << 24

    def _crc(self, o):
        b = self._buf
        s = 0
        for i in range(o, o + 14):
            s += b[i]
        return (s & 0xFFFF) ^ 0xA55A

    def _seal(self, o):
        c = self._crc(o)
        self._buf[o + 14] = c & 0xFF
        self._buf[o + 15] = c >> 8

    def _row(self, o):
        return struct.unpack_from(_FMT, self._buf, o)[:7]

    # -- disk ---------------------------------------------------------------
    def load(self):
        buf = self._buf
        n = 0
        try:
            with open(self.hal.path(NAME), "rb") as f:
                n = f.readinto(buf)
        except OSError:
            pass                              # no file yet: empty log
        for i in range(n, len(buf)):
            buf[i] = 0
        last = 0
        for slot in range(SLOTS):
            o = slot * SIZE
            seq = self._seq(o)
            if (seq and (seq - 1) % SLOTS == slot
                    and (buf[o + 14] | buf[o + 15] << 8) == self._crc(o)):
                if seq > last:
                    last = seq
            else:
                self._wipe(o)                 # empty, torn or misplaced: not a record
        count = 0
        for o in range(0, SLOTS * SIZE, SIZE):
            seq = self._seq(o)
            if seq and seq + SLOTS <= last:
                self._wipe(o)                 # left behind by a write that never reached flash
            elif seq:
                count += 1
        self.count = count
        self.last_seq = last

    def _wipe(self, o):
        buf = self._buf
        for i in range(o, o + SIZE):
            buf[i] = 0

    def _flush(self, o):
        # One slot, in place. The file grows record by record; it is padded with zeros
        # only if it is shorter than expected (zeros never pass the crc).
        path = self.hal.path(NAME)
        try:
            try:
                f = open(path, "r+b")
            except OSError:
                f = open(path, "w+b")
            try:
                end = f.seek(0, 2)
                if end < o:
                    f.write(bytes(o - end))
                else:
                    f.seek(o)
                f.write(memoryview(self._buf)[o:o + SIZE])
            finally:
                f.close()
        except OSError as e:
            # The mirror stays authoritative until the next boot; feeding goes on.
            self.write_errors += 1
            print("feedlog: write failed:", repr(e))

    # -- writes -------------------------------------------------------------
    def append(self, ts, off, req, x10, src, st):
        seq = self.last_seq + 1
        o = ((seq - 1) % SLOTS) * SIZE
        if self._seq(o) == 0:
            self.count += 1
        struct.pack_into(_FMT, self._buf, o, seq, ts & 0xFFFFFFFF, off,
                         req & 0xFF, _u8(x10), src & 0xFF, st & 0xFF, 0)
        self._seal(o)
        self.last_seq = seq
        self._flush(o)
        return seq

    def update(self, seq, x10, st):
        if seq < 1:
            return
        o = ((seq - 1) % SLOTS) * SIZE
        if self._seq(o) != seq:
            return                            # evicted (or never written): nothing to update
        self._buf[o + 11] = _u8(x10)
        self._buf[o + 13] = st & 0xFF
        self._seal(o)
        self._flush(o)

    # -- reads (mirror only) ------------------------------------------------
    def page(self, before_seq=None, limit=50):
        """(rows, more): up to `limit` rows with seq < before_seq, newest first."""
        s = self.last_seq
        if before_seq is not None and before_seq - 1 < s:
            s = before_seq - 1
        lo = self.last_seq - SLOTS
        rows = []
        while s > lo and s > 0:
            o = ((s - 1) % SLOTS) * SIZE
            if self._seq(o) == s:
                if len(rows) >= limit:
                    return rows, True
                rows.append(self._row(o))
            s -= 1
        return rows, False

    def since(self, ts, limit=30):
        """The newest `limit` rows with row.ts >= ts, in ascending seq order."""
        if ts < 0:
            ts = 0
        hi = ts >> 16
        lo = ts & 0xFFFF
        b = self._buf
        rows = []
        s = self.last_seq
        stop = s - SLOTS
        while s > stop and s > 0 and len(rows) < limit:
            o = ((s - 1) % SLOTS) * SIZE
            if self._seq(o) == s:
                # ts compared in two 16-bit halves: a full u32 would be a heap integer on the ESP32
                h = b[o + 6] | b[o + 7] << 8
                if h > hi or (h == hi and (b[o + 4] | b[o + 5] << 8) >= lo):
                    rows.append(self._row(o))
            s -= 1
        rows.reverse()
        return rows
