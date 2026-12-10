# feeder.py -- feed service: one feed at a time, write-ahead logging, cooldown.
#
# start() validates nothing about the request (that is the API's job); it only refuses
# while a feed is running or, for feeds started by hand, during the pause after a feed.
# The motion runs in its own task. The log row is written BEFORE the motor moves and
# updated as portions complete, so a reset in the middle of a feed leaves an honest row.
import asyncio

from . import motor as _motor
from .feedlog import ST_OK as _OK, ST_STOPPED as _STOPPED
from .feedlog import ST_ERROR as _ERROR    # also the write-ahead status: "interrupted" until proven otherwise

MANUAL = 0
SCHEDULE = 1
TEST = 2


class Feeder:
    def __init__(self, hal, settings, clock, log, motor):
        self.hal = hal
        self.settings = settings
        self.clock = clock
        self.log = log
        self.motor = motor
        self.on_stop = None           # callable(), wired to sched.cancel_pending
        self.busy = False             # True exactly while a feed is running
        self.tick_ms = 1000           # cooldown watcher period
        self._idle = asyncio.Event()
        self._idle.set()
        self._task = None
        self._gen = 0                # feed counter; tells a stale cooldown watcher to quit
        self._end = None              # ticks when the last feed ended; None = no cooldown
        self._stop = False
        self._seq = 0                 # log row of the current feed (0 = could not be logged)
        self._src = 0
        self._portions = 0
        self._started = 0
        self._sched_ts = 0
        self._done = 0
        self._total = 1
        self._whole = 0               # whole portions already written to the log row
        self._t0 = 0
        self._tp = 0
        self._est_ms = 0

    def start(self, portions, source, size=None, sched_ts=0):
        if self.busy:
            return "busy"
        if source != SCHEDULE and self._cool_ms() > 0:
            return "cooldown"
        hal = self.hal
        d = self.settings.data
        cfg = d["motor"]
        if size is None:
            size = d["portion_size"]
        total = _motor.net_steps_for(portions, size, d["hw"]["deg_per_size"])
        every, back = _motor.wiggle_steps(cfg)
        now = self.clock.now()
        # A scheduled feed is filed under its occurrence, even if the motor starts later.
        ts = sched_ts if source == SCHEDULE else now
        # Until a rate has been measured the ETA comes from the motion plan.
        est = _motor.total_steps(total, every, back) * (cfg["step_delay_us"] + _motor.STEP_OVERHEAD_US) // 1000
        gen = self._gen + 1
        self._seq = self._append(ts, d["tz_offset_min"], portions, source)
        self.busy = True
        self._stop = False
        self._src = source
        self._portions = portions
        self._started = now
        self._sched_ts = sched_ts
        self._done = 0
        self._whole = 0
        self._total = total if total > 0 else 1
        self._t0 = self._tp = hal.ticks_ms()
        self._est_ms = est
        self._idle.clear()
        try:
            self._task = asyncio.create_task(self._run(gen))
        except Exception:
            # No task, no feed (out of memory on the device): only _run() ever clears
            # busy, so undo it here or the feeder would report "feeding" for ever. The
            # write-ahead row stays as it is: interrupted, nothing given.
            self.busy = False
            self._idle.set()
            raise
        self._gen = gen               # only now: the previous feed's cooldown watcher lives on if we failed
        return None

    def stop(self):
        """Stop the running feed, if any. on_stop fires either way so a queued scheduled
        feed cannot start right after the owner pressed Stop."""
        was = self.busy
        if was:
            self._stop = True
            self.motor.request_stop()
        if self.on_stop is not None:
            self.on_stop()
        return was

    async def wait(self):
        """Return once no feed is running (immediately when idle or cooling down)."""
        await self._idle.wait()

    def status(self):
        hal = self.hal
        cool = self._cool_ms()
        pct = 0
        eta = 0
        if self.busy:
            state = "feeding"
            done = self._done
            pct = done * 100 // self._total
            now = hal.ticks_ms()
            if done > 0:
                # measured rate up to the last progress report, minus the time since
                eta = hal.ticks_diff(self._tp, self._t0) * (self._total - done) // done
                eta -= hal.ticks_diff(now, self._tp)
            else:
                eta = self._est_ms - hal.ticks_diff(now, self._t0)
            eta = (eta + 999) // 1000 if eta > 0 else 0
        elif cool > 0:
            state = "cooldown"
        else:
            state = "idle"
        return {"state": state, "source": self._src, "portions": self._portions, "pct": pct,
                "eta_s": eta, "cooldown_s": (cool + 999) // 1000,
                "started": self._started, "sched_ts": self._sched_ts}

    # -- internals ------------------------------------------------------------
    def _cool_ms(self):
        if self._end is None:
            return 0
        left = self.settings.data["motor"]["cooldown_s"] * 1000
        left -= self.hal.ticks_diff(self.hal.ticks_ms(), self._end)
        return left if left > 0 else 0

    def _x10(self):
        # round(requested * 10 * progress) in integers (half rounds up)
        return (self._portions * 20 * self._done + self._total) // (2 * self._total)

    # A log that cannot be written must not stop the pet from being fed.
    def _append(self, ts, off, portions, source):
        try:
            return self.log.append(ts, off, portions, 0, source, _ERROR)
        except Exception as e:
            print("feeder: log append failed:", repr(e))
            return 0

    def _update(self, x10, st):
        if self._seq:
            try:
                self.log.update(self._seq, x10, st)
            except Exception as e:
                print("feeder: log update failed:", repr(e))

    def _progress(self, done, total):
        self._done = done
        self._tp = self.hal.ticks_ms()
        whole = done * self._portions // total
        if whole > self._whole:
            self._whole = whole
            if whole < self._portions:        # the last portion is written by the final update
                self._update(whole * 10, _ERROR)

    async def _run(self, gen):
        st = _ERROR
        try:
            # stop() may land before this task got its first turn
            done = 0 if self._stop else await self.motor.run(self._total, self._progress)
            self._done = done
            st = _OK if done >= self._total else _STOPPED
        except Exception as e:
            print("feeder: feed failed:", repr(e))
        finally:
            # Runs on cancellation too. The coils are released by motor.run itself.
            self._update(self._x10(), st)
            self._end = self.hal.ticks_ms()
            self.busy = False
            self._idle.set()
        # Cooldown watcher: forget the end stamp once the pause is over, so a much later
        # ticks_ms() wrap-around (12 days on the ESP32) can never look like a fresh cooldown.
        while self._gen == gen and self._cool_ms() > 0:
            await asyncio.sleep_ms(self.tick_ms)
        if self._gen == gen:
            self._end = None
