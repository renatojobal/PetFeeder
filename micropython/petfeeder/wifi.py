# wifi.py -- WiFi manager state machine: setup / run / fallback (SPEC section 7).
#
# Owns every STA retry (the HAL starts exactly one attempt per sta_connect) and the
# feeder's own AP. Two things can drive the radio:
#   - the background policy, which keeps the saved network connected (run / fallback);
#   - a "job": the connect requested by POST /api/setup or POST /api/wifi/connect, which
#     tries other credentials inside a 30 s window and reports a result to the UI.
# step() is one pass of the state machine; run() calls it every tick_ms. Every timer is a
# comparison against hal.ticks_ms().
import asyncio

HOST = "petfeeder.local"
RUN_RETRY_MS = 15000        # run: one attempt every 15 s while the link is down
RUN_LIMIT_MS = 12000        # ... cancelled at 12 s
FALLBACK_AFTER_S = 120      # link down this long -> fallback (AP comes up)
FB_RETRY_MS = 60000         # fallback: one attempt a minute, the AP glitches during each
FB_LIMIT_MS = 10000
SUSPEND_MS = 300000         # longest pause of the fallback retries during a WiFi re-pick
AP_TAIL_MS = 30000          # AP stays this long after the link is back
AP_TAIL_LONG_MS = 300000    # ... or this long after a setup / re-pick, for the Done screen
AP_FEED_MS = 10000          # ... and never less than this after a feed that ran into the countdown
JOB_DELAY_MS = 1000         # lets the 202 leave before the radio changes channel
JOB_WINDOW_MS = 30000
JOB_GAP_MS = 1000           # pause between two attempts of a job
SCAN_KEEP_MS = 300000
SCAN_MIN_MS = 10000
MAX_NETS = 15
_STRIKES = ("wrong_password", "not_found")
_LONG = 1 << 29             # "longer ago than any timer here"


class Wifi:
    def __init__(self, hal, settings, recovery=False):
        self.hal = hal
        self.settings = settings
        self.recovery = recovery
        self.mode = "setup" if recovery or not settings.configured else "run"
        self.ap_ssid = "PetFeeder-" + hal.device_id()
        self.ap_up = self.sta_up = False
        self.tick_ms = 250
        self.busy_check = self.on_commit = self.on_ap_down = None
        self.connect_result = None   # hello.connect: {"state", "ssid", "ip"} of the last job
        self._ready = False
        self._prev = self._touch = hal.ticks_ms()
        self._down_s = self._down_rem = 0    # link down for; summed per step, outlives a ticks wrap
        self._att = None             # ticks when the attempt in flight started
        self._limit = 0              # ... and its age when it gets cancelled
        self._kick_at = None         # ticks of the last sta_connect, whoever asked
        self._last = "idle"          # how the last attempt went
        self._job = None             # None | "setup" | "pick"
        self._jssid = self._jpw = ""
        self._jt0 = self._jwin = self._jgap = None
        self._jprev = None           # previous attempt's wrong_password / not_found
        self._fail = None            # (state, ssid) of a failed job, until the next request
        self._pending = None         # POST /api/setup body, committed when the job connects
        self._pend_s = self._pend_rem = 0    # its age; summed per step like _down_s (outlives a ticks wrap)
        self._susp = None            # ticks when the fallback retries were suspended
        self._ap_off = None          # AP shutdown countdown: (start ticks, length in ms)
        self._nets = []
        self._scan_at = self._scan_try = None    # last good scan / last time the radio was asked

    # -- small helpers ----------------------------------------------------------
    def _ms(self, since):
        if since is None:
            return _LONG
        d = self.hal.ticks_diff(self.hal.ticks_ms(), since)
        return d if d >= 0 else _LONG      # negative = the tick counter wrapped

    def touch(self):
        self._touch = self.hal.ticks_ms()

    def idle_s(self):
        return self._ms(self._touch) // 1000

    def offline_s(self):
        return None if self.mode == "setup" or self.sta_up else self._down_s

    def has_pending(self):
        return self._pending is not None

    def status(self):
        if self._job is not None:
            state, ssid = "connecting", self._jssid
        elif self._fail is not None:
            state, ssid = self._fail
        else:
            state, ssid = self._last, self.settings.data["wifi"]["ssid"]
        ip = self.hal.sta_ip() if state == "connected" and self.sta_up else None
        return {"state": state, "ssid": ssid, "ip": ip, "host": HOST}

    def _kick(self, ssid, password, limit):
        self.hal.sta_connect(ssid, password)
        self._att = self._kick_at = self.hal.ticks_ms()
        self._limit = limit
        self._last = "connecting"

    def _kick_saved(self):
        w = self.settings.data["wifi"]
        self._kick(w["ssid"], w["password"], FB_LIMIT_MS if self.mode == "fallback" else RUN_LIMIT_MS)

    def _link(self, up):
        self.sta_up = up
        self._down_s = self._down_rem = 0
        if up:
            self._att = self._susp = None
            self._last = "connected"
            self.mode = "run"

    def _ap_start(self):
        if not self.ap_up:
            self.hal.ap_start(self.ap_ssid)
            self.ap_up = True
        self._ap_off = None

    def _ap_stop(self):
        self.hal.ap_stop()
        self.ap_up = False
        self._ap_off = None
        self.connect_result = None
        if self.on_ap_down is not None:
            self.on_ap_down()

    # -- scan -------------------------------------------------------------------
    def scan(self, fresh=False):
        if not fresh and self._ms(self._scan_at) < SCAN_KEEP_MS:
            return self._nets
        if (self._ms(self._scan_try) >= SCAN_MIN_MS and self._att is None and self._job is None
                and not (self.busy_check is not None and self.busy_check())):
            self._radio_scan()
        return self._nets

    def _radio_scan(self):
        hal = self.hal
        if not self.sta_up:
            hal.sta_disconnect()           # the driver refuses to scan while it is connecting
        found = hal.wifi_scan()            # blocks 2-4 s on the device
        self._scan_try = hal.ticks_ms()
        if found is None:
            return
        best = {}
        for net in found:
            old = best.get(net[0])
            if old is None or net[1] > old[1]:
                best[net[0]] = net
        self._nets = sorted(best.values(), key=lambda n: (-n[1], n[0]))[:MAX_NETS]
        self._scan_at = self._scan_try

    # -- requests from the API --------------------------------------------------
    def begin_setup(self, pending):
        if self.mode != "setup":
            return
        if self._pending is not None and "pin" not in pending:
            self._pending.update(pending)  # retry of a pending setup with other credentials
        else:
            self._pending = pending
            # Its `now` is as old as the setup: count from here (minus what the step in
            # progress has already seen pass).
            self._pend_s = 0
            self._pend_rem = -self.hal.ticks_diff(self.hal.ticks_ms(), self._prev)
        self._begin("setup", self._pending["ssid"], self._pending["password"])

    def begin_connect(self, ssid, password):
        if self.mode != "setup":
            self._begin("pick", ssid, password)

    def _begin(self, kind, ssid, password):
        if self._att is not None:          # whatever was being tried gives way
            self.hal.sta_disconnect()
            self._att = None
        self._job = kind
        self._jssid, self._jpw = ssid, password
        self._jt0 = self.hal.ticks_ms()
        self._jwin = self._jprev = self._fail = None
        # A job started during an AP tail keeps the AP (and the caller's token): _job_done
        # starts the long tail; after a failure the saved network coming back starts the short one.
        self._ap_off = None
        self.connect_result = {"state": "connecting", "ssid": ssid, "ip": None} if (
            kind == "setup" or self.ap_up) else None

    def retry(self, force=True):
        """Go on trying the saved network. force: one attempt now (unless one started under
        15 s ago); without it the next one comes at the usual pace, so the AP is not disturbed
        at this moment (somebody is about to feed over it)."""
        if self.mode == "setup" or self._job is not None:
            return
        self._fail = None
        self._susp = None            # whoever asks for a try is not picking another WiFi (any more)
        self.connect_result = None
        if force and not self.sta_up and self._att is None and self._ms(self._kick_at) >= RUN_RETRY_MS:
            self._kick_saved()

    def suspend_retries(self):
        if self.mode == "fallback":
            self._susp = self.hal.ticks_ms()
            if self._att is not None and self._job is None:
                self.hal.sta_disconnect()
                self._att = None
                self._last = "failed"

    # -- state machine ----------------------------------------------------------
    async def run(self):
        while True:
            self.step()
            await asyncio.sleep_ms(self.tick_ms)

    def step(self):
        hal = self.hal
        now = hal.ticks_ms()
        dt = hal.ticks_diff(now, self._prev)
        self._prev = now
        if not self._ready:
            hal.wifi_init("petfeeder")
            if self.mode == "setup":
                self._radio_scan()         # once, before the AP exists (SPEC 7)
                self._ap_start()
            self._ready = True
        if self.mode != "setup" and not self.sta_up and dt > 0:
            self._down_rem += dt
            self._down_s += self._down_rem // 1000
            self._down_rem %= 1000
        if self._pending is not None and dt > 0:
            self._pend_rem += dt
            self._pend_s += self._pend_rem // 1000
            self._pend_rem %= 1000
        if self._job is not None:
            self._job_step(now)
        elif self.mode != "setup":
            self._bg_step(now)
        if self._ap_off is not None:
            left = self._ap_off[1] - self._ms(self._ap_off[0])
            if left < AP_FEED_MS and self.busy_check is not None and self.busy_check():
                # A feed may have been started from the AP ("Feed by hand"): Stop must stay in
                # reach of that phone, and its session dies with the AP. The countdown waits.
                self._ap_off = (now, AP_FEED_MS)
            elif left <= 0:
                self._ap_stop()

    def _bg_step(self, now):
        hal = self.hal
        if self.sta_up:
            if hal.sta_status() == "connected":
                return
            self._link(False)
            self._last = "failed"
            hal.sta_disconnect()
        if self.mode == "run" and self._down_s >= FALLBACK_AFTER_S:
            self.mode = "fallback"
            self.connect_result = None
            self._ap_start()
        if self._att is not None:
            st = hal.sta_status()
            if st == "connected":
                self._link(True)
                if self.ap_up and self._ap_off is None:
                    self._ap_off = (now, AP_TAIL_MS)
            elif st != "connecting" or self._ms(self._att) >= self._limit:
                self._last = st if st in _STRIKES else "failed"
                hal.sta_disconnect()
                self._att = None
            return
        fallback = self.mode == "fallback"
        if fallback and self._ms(self._susp) < SUSPEND_MS:
            return
        self._susp = None
        if self._ms(self._kick_at) >= (FB_RETRY_MS if fallback else RUN_RETRY_MS):
            self._kick_saved()

    def _job_step(self, now):
        hal = self.hal
        if self._jwin is None:
            if self._ms(self._jt0) >= JOB_DELAY_MS:
                self._jwin = now
                if self.sta_up:
                    self._link(False)      # the old link is replaced by this attempt
                self._kick(self._jssid, self._jpw, RUN_LIMIT_MS)
            return
        late = self._ms(self._jwin) >= JOB_WINDOW_MS
        if self._att is None:              # between two attempts
            if late:
                self._job_fail("failed")
            elif self._ms(self._jgap) >= JOB_GAP_MS:
                self._kick(self._jssid, self._jpw, RUN_LIMIT_MS)
            return
        st = hal.sta_status()
        if st == "connected":
            self._job_done(now)
        elif st == "connecting" and not late and self._ms(self._att) < self._limit:
            pass
        elif st in _STRIKES and st == self._jprev:
            self._job_fail(st)             # two in a row: believe it
        elif late:
            self._job_fail("failed")
        else:
            self._jprev = st if st in _STRIKES else None
            hal.sta_disconnect()
            self._att = None
            self._jgap = now

    def _job_fail(self, state):
        self.hal.sta_disconnect()
        self._att = self._job = self._susp = None
        self._last = state
        self._fail = (state, self._jssid)
        if self.connect_result is not None:
            self.connect_result = {"state": state, "ssid": self._jssid, "ip": None}

    def _job_done(self, now):
        if self._job == "setup":
            if self.on_commit is not None:
                self._pending["age_s"] = self._pend_s
                self.on_commit(self._pending)
            self._pending = None
            self.recovery = False
        else:
            w = self.settings.data["wifi"]
            w["ssid"], w["password"] = self._jssid, self._jpw
            self.settings.save()
        self._job = None
        self._link(True)
        if self.connect_result is not None:
            self.connect_result = {"state": "connected", "ssid": self._jssid, "ip": self.hal.sta_ip()}
        if self.ap_up:
            self._ap_off = (now, AP_TAIL_LONG_MS)
