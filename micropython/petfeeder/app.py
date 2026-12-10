# app.py -- wiring and supervision (SPEC section 13).
#
# build() constructs every service around the injected HAL and connects their callbacks;
# nothing here is a module-level singleton, so the simulator and the tests build as many
# feeders as they like. main() runs the long-lived tasks under a supervisor: a task that
# dies is printed and started again 2 s later, because a feeder must never stay dead.
import asyncio
import gc
import sys

from . import bootcount, dns, httpd, led
from .api import Api, armed
from .auth import Auth
from .clock import Clock
from .feeder import Feeder
from .feedlog import FeedLog
from .motor import Motor
from .schedule import Scheduler
from .settings import Settings
from .wifi import Wifi

WDT_ARM_MS = 5000         # late enough for a serial Ctrl-C during a deploy to land first
BOOT_OK_MS = 6000         # a boot that lives this long is not part of a triple power-cycle
ACK_MS = 2000             # solid LED at the start of a recovery boot
STAMP_MAX_MS = 30000      # the watchdog is fed only while the scheduler loop is this fresh
RECOVERY_IDLE_S = 600     # recovery without any HTTP request for this long: back to normal
restart_ms = 2000         # pause before a dead task is started again
tick_ms = 100             # how often that pause is checked; tests lower both


class Ctx:
    """The service container: hal, settings, clock, log, motor, feeder, sched, wifi, auth,
    api, recovery (plus house, the housekeeping object)."""


def _commit(ctx, pending):
    # Setup connected (SPEC 13.1): the pending answers become the settings. set_pin()
    # makes a new salt and hash, drops every session and does the one save.
    d = ctx.settings.data
    sched = ctx.sched
    tz = d["tz"]                              # as they were: the scheduler is told below
    off = d["tz_offset_min"]
    now = pending.get("now")
    if now is not None and not ctx.clock.ok:
        # Completing setup is an owner act: the phone's time, which an anonymous request
        # may not apply while feeds are scheduled, is applied now, as old as it has become
        # (age_s: counted by wifi.py step by step, so it is right after any number of days).
        ctx.clock.set(now + pending.get("age_s", 0), "phone")
        if armed(d):
            d["notice"] = "clock_reset"       # scheduled feeds were paused meanwhile
    d["wifi"]["ssid"] = pending["ssid"]
    d["wifi"]["password"] = pending["password"]
    d["pet"] = pending["pet"]
    d["tz"] = pending["tz"]
    d["tz_offset_min"] = pending["tz_offset_min"]
    ctx.auth.set_pin(pending["pin"])
    ctx.recovery = False
    # A new offset moves every feed time. Same zone (DST): the watermark stays fixed in
    # local time, so no feed repeats and a skipped one is logged. Another zone: start over.
    if pending["tz"] != tz:
        sched.resync()
    elif pending["tz_offset_min"] != off:
        sched.offset_changed(off, pending["tz_offset_min"])


def build(hal, boot_count):
    ctx = Ctx()
    ctx.hal = hal
    s = ctx.settings = Settings(hal)
    s.load()
    # Three power-ons in a row = "I forgot the PIN": this boot ignores the saved WiFi and
    # PIN without touching them. Meaningless (and never timed out) on an unconfigured feeder.
    ctx.recovery = boot_count >= 3 and s.configured
    hal.led_init(s.data["hw"]["led"])
    ctx.clock = Clock(hal, s)
    ctx.log = FeedLog(hal)
    ctx.log.load()
    ctx.motor = Motor(hal, s)             # also sets up the stepper pins
    ctx.feeder = Feeder(hal, s, ctx.clock, ctx.log, ctx.motor)
    ctx.sched = Scheduler(hal, s, ctx.clock, ctx.feeder, ctx.log)
    ctx.wifi = Wifi(hal, s, ctx.recovery)
    ctx.auth = Auth(hal, s)
    ctx.clock.on_offset_change = ctx.sched.offset_changed
    ctx.feeder.on_stop = ctx.sched.cancel_pending
    ctx.wifi.busy_check = lambda: ctx.feeder.busy
    ctx.wifi.on_commit = lambda pending: _commit(ctx, pending)
    ctx.wifi.on_ap_down = ctx.auth.drop_volatile
    ctx.api = Api(ctx)
    ctx.house = House(ctx)
    return ctx


class House:
    """Housekeeping: the once-per-second chores that belong to no single service."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.tick_ms = 1000
        self._t0 = ctx.hal.ticks_ms()     # "boot" for the timers below
        self._early = True                # some one-time chore is still waiting
        self._armed = False
        self._cleared = False
        self._ack = ctx.recovery
        self._sta = False                 # wifi.sta_up at the last tick (NTP trigger edge)
        self._led = led.ACK if self._ack else led.pick(ctx.wifi.mode, False, False)
        ctx.hal.led_pattern(self._led)

    async def run(self):
        while True:
            self.tick()
            await asyncio.sleep_ms(self.tick_ms)

    def tick(self):
        ctx = self.ctx
        hal = ctx.hal
        wifi = ctx.wifi
        now = hal.ticks_ms()
        if self._early:
            up = hal.ticks_diff(now, self._t0)
            if not self._armed and up >= WDT_ARM_MS:
                self._armed = True
                wd = ctx.settings.data["hw"]["watchdog_s"]
                if wd > 0:                # 0 = no watchdog
                    hal.wdt_start(wd * 1000)
            if not self._cleared and up >= BOOT_OK_MS:
                self._cleared = True
                bootcount.clear(hal)
            if up >= ACK_MS:
                self._ack = False
            self._early = not (self._armed and self._cleared)
        # A stuck scheduler means no more feeds: let the watchdog restart the feeder.
        if hal.ticks_diff(now, ctx.sched.stamp) < STAMP_MAX_MS:
            hal.wdt_feed()
        # NTP: when the link comes up, then on the clock's own timers; never during a feed.
        # ntp_due() latches the edge, so a tick skipped because of a feed loses nothing.
        sta = wifi.sta_up
        due = ctx.clock.ntp_due(sta and not self._sta)
        self._sta = sta
        if due and sta and not ctx.feeder.busy:
            asyncio.create_task(self._ntp())
        code = led.ACK if self._ack else led.pick(wifi.mode, sta, ctx.feeder.busy)
        if code != self._led:
            self._led = code
            hal.led_pattern(code)
        gc.collect()
        # A PIN lock that has run out is forgotten here, not by the next request: its stamp
        # must never get one tick period old (12 days), where it would read as a new lock.
        ctx.auth.lock_s()
        if ctx.recovery and not ctx.feeder.busy and wifi.idle_s() >= RECOVERY_IDLE_S:
            # Nobody came: a false trigger. The restart is a soft one, so the next boot is
            # a normal one with the old WiFi and PIN.
            print("app: recovery timed out, restarting")
            hal.stepper_release()
            hal.reboot()

    async def _ntp(self):
        try:
            await self.ctx.clock.ntp_sync()
        except Exception as e:
            sys.print_exception(e)


async def _supervise(ctx, name, start):
    hal = ctx.hal
    while True:
        try:
            await start()
            print("app: task %s ended" % name)
        except Exception as e:            # cancellation is not an Exception and passes through
            print("app: task %s died" % name)
            sys.print_exception(e)
        # Whatever broke must not leave the coils energised (a feed that is still running
        # simply energises them again with its next burst).
        hal.stepper_release()
        t0 = hal.ticks_ms()
        while 0 <= hal.ticks_diff(hal.ticks_ms(), t0) < restart_ms:
            await asyncio.sleep_ms(tick_ms)


async def main(ctx):
    hal = ctx.hal
    wifi = ctx.wifi
    jobs = (("wifi", wifi.run),
            ("http", lambda: httpd.serve(hal, ctx.api.dispatch)),
            ("dns", lambda: dns.serve(hal, wifi)),
            ("sched", ctx.sched.run),
            ("house", ctx.house.run))
    await asyncio.gather(*[_supervise(ctx, name, start) for name, start in jobs])


def run(hal, boot_count):
    asyncio.run(main(build(hal, boot_count)))
