# schedule.py -- daily schedule: what is due, what was missed, and the scheduler task.
#
# The scheduler keeps a watermark (last_check_ts): every scheduled occurrence at or
# before it has been dealt with (started, queued, or logged as missed). The watermark
# is persisted in alive.bin, which only this file reads or writes, so that a reset
# never repeats a feed and a power cut shows up in the log as missed feeds.
# The queue lives in RAM only, so the value on flash stays below every occurrence that
# is still queued: after a reset such an occurrence is looked at again (fed if it is
# still within the grace, logged as missed otherwise) instead of vanishing.
# The watermark protects what was dealt with, so it only has to stay where the schedule
# was armed (on, with an enabled feed): the part of it that was reached while nothing
# could fire (_seen marks where that part begins) is given up when the clock steps back.
# Late feeds are never given: more than 120 s late means "missed".
import asyncio
import struct

from .feedlog import ST_MISSED, ST_SKIP_STOP, ST_SKIP_BUSY, ST_SKIP_CLOCK

GRACE_S = 120         # an occurrence at most this old is still fed
PENDING_S = 600       # a queued occurrence (feeder busy) is given up after this
BAD_CLOCK_S = 7200    # watermark this far in the future = the clock had been badly wrong
ALIVE_MS = 300000     # alive.bin refresh period
_JUMP_S = 2           # a clock step smaller than this is rounding, not a step


def armed(d):
    """Is there anything to fire? (settings data: schedule on and at least one enabled feed)"""
    sch = d["schedule"]
    if sch["on"]:
        for f in sch["feeds"]:
            if f["on"]:
                return True
    return False


def due(feeds, last_check_ts, now_ts, offset_min):
    """Enabled feeds whose most recent occurrence (<= now_ts) is newer than last_check_ts,
    as (occ_ts, t, p) sorted by occ_ts. At most one occurrence per feed time."""
    off = offset_min * 60
    local = now_ts + off
    midnight = local - local % 86400
    out = []
    for f in feeds:
        if not f["on"]:
            continue
        occ = midnight + f["t"] * 60
        if occ > local:
            occ -= 86400
        occ -= off
        if occ > last_check_ts:
            out.append((occ, f["t"], f["p"]))
    out.sort()
    return out


class Scheduler:
    def __init__(self, hal, settings, clock, feeder, log):
        self.hal = hal
        self.settings = settings
        self.clock = clock
        self.feeder = feeder
        self.log = log
        self.tick_ms = 1000
        self.stamp = hal.ticks_ms()   # ticks of the last loop iteration (watchdog gate)
        self.last_check_ts = None     # None until the first tick with a valid clock
        self.pending = []             # (occ_ts, t, p) waiting for the feeder, oldest first
        self.alive_errors = 0         # alive.bin writes that failed
        self._alive_t = None          # ticks of the last alive.bin write (or failed attempt)
        self._fed = 0                 # newest occurrence handed to the feeder since boot
        self._now = 0                 # clock and ticks of the previous tick: together they
        self._tick = 0                # tell a clock step from time that really passed
        self._shift = False           # the offset sprang forward since the last tick
        self._seen = 0                # the watermark at the last tick with an armed schedule (or at boot)
        self._held = {}               # queue entry -> its occurrence as a later offset change places it

    async def run(self):
        while True:
            self.tick()
            await asyncio.sleep_ms(self.tick_ms)

    def tick(self):
        """One loop iteration (SPEC 6.4 steps 1-6)."""
        hal = self.hal
        stamp = hal.ticks_ms()
        self.stamp = stamp
        if not self.clock.ok:
            return
        now = self.clock.now()
        d = self.settings.data
        sch = d["schedule"]
        missed = False
        jump = 0
        if self.last_check_ts is None:
            # Never move the watermark back at boot: a saved value up to BAD_CLOCK_S ahead
            # is kept and waited out below, exactly like a backward step while running
            # (the clock restored after a reset may be behind; DST fall-back puts the
            # watermark an hour ahead on purpose). Trusting "now" instead feeds twice.
            saved = self._load_alive()
            # What this boot cannot know it takes as dealt with: _seen starts at the watermark.
            self.last_check_ts = self._seen = saved if saved is not None and saved - now <= BAD_CLOCK_S else now
        else:
            # Seconds the wall clock moved beyond what the monotonic clock saw pass.
            jump = now - self._now - hal.ticks_diff(stamp, self._tick) // 1000
        self._now = now
        self._tick = stamp
        last = self.last_check_ts
        if now < last:
            # The clock stepped back (or DST fell back): wait for it to catch up, so
            # nothing fires twice. Only a badly wrong clock moves the watermark back.
            if last - now > BAD_CLOCK_S:
                self.last_check_ts = now
                if self._seen > now:
                    self._seen = now
            elif self._seen < last:
                # The watermark ran ahead of _seen while nothing was armed (a wrong time or
                # offset from a phone without a session, since put right): no feed can have
                # been given in that stretch, so it protects nothing. Kept, it would skip
                # the feeds armed since then without a row.
                self.last_check_ts = self._seen if self._seen > now else now
                missed = True         # write it down: a reset must not bring the old value back
        else:
            if armed(d):
                for occ in due(sch["feeds"], last, now, d["tz_offset_min"]):
                    late = now - occ[0]
                    if late <= GRACE_S:
                        if occ not in self.pending:
                            self.pending.append(occ)
                    else:
                        # Why it is late: the clock or the offset jumped over it while the
                        # feeder was running, or (anything else) the feeder was not.
                        if self._shift or (jump >= _JUMP_S and late - jump <= GRACE_S):
                            self._missed(occ, ST_SKIP_CLOCK)
                        else:
                            self._missed(occ, ST_MISSED)
                        missed = True
                self._seen = now
            self._shift = False
            self.last_check_ts = now
        if self._pump(now, sch, jump):
            missed = True
        if missed or self._alive_t is None or hal.ticks_diff(stamp, self._alive_t) >= ALIVE_MS:
            self._persist(self.last_check_ts)

    def resync(self):
        """Explicit timezone change: start over from now, nothing fires for the past."""
        if self.last_check_ts is not None:
            self.last_check_ts = self._seen = self.clock.now()
            self._persist(self.last_check_ts)

    def offset_changed(self, old_min, new_min):
        """DST: keep the watermark fixed in local time."""
        shift = (old_min - new_min) * 60
        if self.last_check_ts is None:
            # Before the first tick (the clock was unknown after a power cut): the
            # watermark is still on flash only. Shift it there, or a feed given under
            # the old offset would be given again when its local time comes round.
            saved = self._load_alive()
            if saved is not None:
                self._save_alive(saved + shift)
                self._alive_t = None  # the first tick still writes what it decides on
            return
        self.last_check_ts += shift
        self._seen += shift
        # What is queued, and what was started, keeps its local time as well. alive.bin is
        # held below (and kept above) those places, not the ones of the old offset: a reset
        # while the entry is still queued would otherwise repeat the feeds of the last hour
        # (fall back) or lose the queued one without a row (spring forward).
        held = {}
        for occ in self.pending:
            held[occ] = self._key(occ) + shift
        self._held = held
        if self._fed:
            self._fed += shift
        if shift < 0:
            self._shift = True        # spring forward: what the next tick finds late was jumped over
        self._persist(self.last_check_ts)

    def cancel_pending(self):
        """Log every queued occurrence as skipped (the owner pressed Stop)."""
        q = self.pending
        if not q:
            return
        top = self.last_check_ts
        while q:
            self._missed(q[0], ST_SKIP_STOP)
            k = self._key(q[0])
            if k > top:
                top = k
            q.pop(0)
        self._held = {}
        # Persist at once: a reset must not bring a cancelled feed back inside its grace.
        self._persist(top)

    # -- internals ------------------------------------------------------------
    def _pump(self, now, sch, jump=0):
        """Step 5: start, drop or expire queued occurrences. True if a row was logged."""
        q = self.pending
        missed = False
        while q:
            occ = q[0]
            feed = None
            if sch["on"]:
                for f in sch["feeds"]:
                    if f["t"] == occ[1] and f["on"]:
                        feed = f
                        break
            if feed is None:
                pass                  # removed, disabled or schedule off: drop silently
            elif now - occ[0] >= PENDING_S:
                # The feeder stayed busy for the whole wait, unless a clock step ate it.
                if jump >= _JUMP_S and now - jump - occ[0] < PENDING_S:
                    self._missed(occ, ST_SKIP_CLOCK)
                else:
                    self._missed(occ, ST_SKIP_BUSY)
                missed = True
            elif self.feeder.busy:
                break
            else:
                # Persist BEFORE the motor moves: an occurrence that was started is never
                # started again after a reset. The value covers this occurrence but stays
                # below the ones still queued behind it.
                self._persist(self.last_check_ts, occ)
                k = self._key(occ)
                if k > self._fed:
                    self._fed = k
                if self.feeder.start(feed["p"], 1, sched_ts=occ[0]) is not None:
                    break
            q.pop(0)
            self._held.pop(occ, None)
        return missed

    def _key(self, occ):
        """Where the present offset places a queue entry: its occ_ts, unless the offset
        changed while it was queued (offset_changed)."""
        return self._held.get(occ, occ[0])

    def _missed(self, occ, st):
        self.log.append(occ[0], self.settings.data["tz_offset_min"], occ[2], 0, 1, st)

    def _persist(self, ts, started=None):
        """Write the watermark `ts` to alive.bin, held below every occurrence that is
        still queued. `started` is the queue entry about to be handed to the feeder:
        the value written is never below it."""
        lo = ts
        for occ in self.pending:
            k = self._key(occ)
            if occ is not started and k <= lo:
                lo = k - 1
        # Never double-feed beats never skip: the value always covers the occurrence
        # being started (also when the clock reads earlier than it, after a step back),
        # and holding it below the queue never uncovers one started earlier (the queue
        # can be out of order after an offset change or a clock step).
        if started is not None:
            k = self._key(started)
            if lo < k:
                lo = k
        if lo < self._fed <= ts:
            lo = self._fed
        self._save_alive(lo)

    def _load_alive(self):
        try:
            with open(self.hal.path("alive.bin"), "rb") as f:
                b = f.read(4)
        except OSError:
            return None
        if len(b) != 4:
            return None
        return struct.unpack("<I", b)[0]

    def _save_alive(self, ts):
        # A flash error must not stop scheduled feeding: without the file only the
        # protection across a reset is lost. The attempt is stamped either way, so a
        # broken file is retried at the normal pace, not on every tick.
        try:
            with open(self.hal.path("alive.bin"), "wb") as f:
                f.write(struct.pack("<I", ts))
        except OSError as e:
            self.alive_errors += 1
            print("schedule: alive.bin write failed:", repr(e))
        self._alive_t = self.hal.ticks_ms()
