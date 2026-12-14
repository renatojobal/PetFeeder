# The rig of the scheduler tests (test_schedule, test_schedule_offset): time helpers, a
# recording feeder and one "boot" of a Scheduler on the simulator HAL. It has no tests of its
# own. It is named test_* so that tests/run_unit.py unloads it after each module like any
# test module: it holds test_feeder's fakes, and with those kept loaded the suite would not
# fit the 400 KB heap of the second unit stage (SPEC 2.1).
import asyncio
import struct

import tmp_kit
from hal_sim import HAL
from petfeeder.schedule import Scheduler
from test_feeder import FakeClock, FakeLog, FakeSettings    # the same service fakes

MID = 1796256000          # 2026-12-03 00:00:00 UTC
EST = -300
EDT = -240


def at(h, m, s=0, day=0, off=EST):
    """Unix time of a local wall-clock time, `day` days after 2026-12-03."""
    return MID + day * 86400 + h * 3600 + m * 60 + s - off * 60


def feeds(*items):
    return [{"t": i[0], "p": i[1], "on": True} for i in items]


def read_alive(hal):
    try:
        with open(hal.path("alive.bin"), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    return struct.unpack("<I", raw)[0] if len(raw) == 4 else ("bad", raw)


def write_alive(hal, ts):
    with open(hal.path("alive.bin"), "wb") as f:
        f.write(struct.pack("<I", ts))


def run(coro):
    asyncio.new_event_loop()      # MicroPython has one global loop: start each test clean
    return asyncio.run(coro)


class FakeFeeder:
    """Feeder per SPEC 13.1, recording start() calls. `hold` keeps it busy after a start."""

    def __init__(self, hal):
        self.hal = hal
        self.busy = False
        self.hold = False
        self.calls = []               # (portions, source, sched_ts)
        self.alive_at_start = []      # what alive.bin held when start() was called
        self.on_stop = None

    def start(self, portions, source, size=None, sched_ts=0):
        if self.busy:
            return "busy"
        self.calls.append((portions, source, sched_ts))
        self.alive_at_start.append(read_alive(self.hal))
        self.busy = self.hold
        return None


class Rig:
    """One "boot": a HAL on a data dir plus a Scheduler. The log survives reboots."""

    def __init__(self, name, when, items=(), log=None, wipe=True, off=EST):
        self.name = name
        self.dir = tmp_kit.tmpdir(name) if wipe else tmp_kit.path(name)
        self.hal = HAL(self.dir)
        self.hal.set_time(when)
        self.settings = FakeSettings()
        self.settings.data["tz_offset_min"] = off
        self.settings.data["schedule"]["feeds"] = feeds(*items)
        self.clock = FakeClock(self.hal, self.settings)
        self.log = log if log is not None else FakeLog()
        self.feeder = FakeFeeder(self.hal)
        self.sched = Scheduler(self.hal, self.settings, self.clock, self.feeder, self.log)

    def reboot(self, when):
        return Rig(self.name, when, log=self.log, wipe=False,
                   items=[(f["t"], f["p"]) for f in self.settings.data["schedule"]["feeds"]],
                   off=self.settings.data["tz_offset_min"])

    def tick(self):
        self.sched.tick()

    def step(self, seconds, every=60):
        """Let `seconds` pass, ticking every `every` seconds (as the 1 s loop would)."""
        left = seconds
        while left > 0:
            n = every if left > every else left
            self.hal.advance(n)
            self.sched.tick()
            left -= n

    def missed(self):
        return [tuple(r[1:]) for r in self.log.rows]
