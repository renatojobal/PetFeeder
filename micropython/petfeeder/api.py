# api.py -- the HTTP API: route table, captive redirect, auth and the handlers (SPEC 8 and 10).
#
# dispatch(req) is what httpd calls for every request. Handlers are plain functions of
# the request returning (status, payload) or (status, payload, headers); they validate
# every body strictly and never put a secret (WiFi password, PIN salt/hash, sessions,
# hw pins) into an answer. A route is "public", "token", or public only while a
# condition holds (a callable taking ctx), which is how the setup wizard and the
# "can't connect" screen work before anybody has a token.
#
# This file has the dispatcher and the routes about access (page, hello, PIN, time,
# WiFi, setup); the token-only data routes live in api_data.py to keep both files small.
import asyncio
import binascii
import hashlib

from . import VERSION
from . import clock as _clock
from . import settings as _settings
from .api_data import DataRoutes, bad as _bad, body as _body
from .schedule import armed   # "would a clock set start scheduled feeds?"; app.py takes it from here
from .wifi import HOST

_NOT_BUILT = ("<!doctype html><meta charset=utf-8><title>PetFeeder</title>"
              "<p>The PetFeeder page is not built yet. Run <code>python3 web/build.py</code> "
              "and deploy again.</p>")


def _tz_ok(tz):
    return isinstance(tz, str) and len(tz) <= 64


def _pin_err(err, wrong_status):
    if err[0] == "locked":
        return 429, {"error": "locked", "lock_s": err[1]}
    return wrong_status, {"error": "wrong_pin", "tries_left": err[1]}


# "public while ..." conditions of the Auth column in SPEC 10
def _in_setup(ctx):
    return ctx.wifi.mode == "setup"


def _not_run(ctx):
    return ctx.wifi.mode != "run"


def _in_fallback(ctx):
    return ctx.wifi.mode == "fallback"


def _ap_up(ctx):
    return ctx.wifi.ap_up


class Api:
    def __init__(self, ctx):
        self.ctx = ctx
        self.reset_ms = 1000          # /api/wifi/reset: delay between the answer and the reboot
        self._routes = {}             # path -> {method: (handler, auth)}
        self._etag = None             # of the UI file, computed on first use
        self._reset = None            # the pending access-reset task
        r = self.add_route
        r("GET", "/", self._ui, "public")
        r("GET", "/api/hello", self._hello, "public")
        r("POST", "/api/unlock", self._unlock, "public")
        r("POST", "/api/pin", self._pin, "token")
        r("POST", "/api/time", self._time, _not_run)
        r("GET", "/api/wifi/scan", self._scan, _in_setup)
        r("POST", "/api/setup", self._setup, "public")
        r("POST", "/api/wifi/connect", self._connect, "token")
        r("POST", "/api/wifi/retry", self._retry, _in_fallback)
        r("GET", "/api/wifi/status", self._wifi_status, _ap_up)
        r("POST", "/api/wifi/reset", self._wifi_reset, "token")
        DataRoutes(self)              # state, feeding, schedule, log, settings

    def add_route(self, method, path, handler, auth):
        """auth: "public" | "token" | callable(ctx) -> bool ("public right now")."""
        m = self._routes.get(path)
        if m is None:
            m = self._routes[path] = {}
        m[method] = (handler, auth)

    def dispatch(self, req):
        ctx = self.ctx
        wifi = ctx.wifi
        hal = ctx.hal
        wifi.touch()
        # Captive portal: for a client of our own AP, any name that is not ours leads to
        # the page. Home-WiFi clients are never Host-checked (192.168.4.1 is no use to them).
        if wifi.ap_up and req.via_ap:
            h = req.host
            if not (h == "petfeeder.local" or h == "petfeeder" or h == hal.ap_ip()
                    or (h and h == hal.sta_ip()) or h in hal.local_hosts()):
                return 302, None, {"Location": "http://%s/" % hal.ap_ip()}
        methods = self._routes.get(req.path)
        if methods is None:
            return 404, {"error": "not_found"}, None
        route = methods.get(req.method)
        if route is None:
            return 405, {"error": "method_not_allowed"}, None
        handler, auth = route
        req.authed = ctx.auth.check(req.token)
        if not req.authed and auth != "public" and (auth == "token" or not auth(ctx)):
            return 401, {"error": "auth"}, None
        out = handler(req)
        if len(out) == 2:
            return out[0], out[1], None
        return out

    # -- page and hello ---------------------------------------------------------
    def _ui(self, req):
        path = self.ctx.hal.UI_PATH
        if self._etag is None:
            try:
                h = hashlib.sha256()
                buf = bytearray(512)
                with open(path, "rb") as f:
                    while True:
                        n = f.readinto(buf)
                        if not n:
                            break
                        h.update(memoryview(buf)[:n])
                self._etag = binascii.hexlify(h.digest()).decode()[:8]
            except OSError:
                return 200, _NOT_BUILT
        return 200, ("file", path, self._etag)

    def _hello(self, req):
        ctx = self.ctx
        wifi = ctx.wifi
        d = ctx.settings.data
        return 200, {
            "mode": wifi.mode, "pet": d["pet"], "authed": req.authed, "lock_s": ctx.auth.lock_s(),
            "clock_ok": ctx.clock.ok, "armed": armed(d), "ap_ssid": wifi.ap_ssid, "wifi_ssid": d["wifi"]["ssid"],
            "offline_s": wifi.offline_s(), "via_ap": req.via_ap,
            "connect": wifi.connect_result if req.via_ap else None,
            "host": HOST, "version": VERSION, "id": ctx.hal.device_id()}

    # -- PIN and sessions -------------------------------------------------------
    def _unlock(self, req):
        ctx = self.ctx
        if ctx.wifi.mode == "setup":
            return 409, {"error": "mode"}
        b = _body(req, ("pin",))
        if isinstance(b, str):
            return _bad(b)
        if not isinstance(b.get("pin"), str):
            return _bad("pin")
        # A token handed out over our own AP dies with the AP (SPEC 8).
        token, err = ctx.auth.unlock(b["pin"], req.via_ap)
        if err is not None:
            return _pin_err(err, 401)
        if req.via_ap:
            ctx.wifi.suspend_retries()      # fallback: the owner is about to re-pick the WiFi
        return 200, {"token": token}

    def _pin(self, req):
        b = _body(req, ("current", "new"))
        if isinstance(b, str):
            return _bad(b)
        if not isinstance(b.get("current"), str):
            return _bad("current")
        err = self.ctx.auth.change_pin(b["current"], b.get("new"), req.token)
        if err is None:
            return 200, {}
        if err[0] == "invalid":
            return _bad(err[1])
        return _pin_err(err, 403)

    # -- time -------------------------------------------------------------------
    def _may_set(self, req):
        # Whoever sets an unknown clock decides when the scheduled feeds fire (a time just
        # before a feed that was already given repeats it). Without a session that is
        # only allowed while there is nothing to fire; in every mode, recovery included.
        return req.authed or not armed(self.ctx.settings.data)

    def _phone(self, now, tz, off, authed):
        ctx = self.ctx
        clock = ctx.clock
        if not ctx.recovery:
            return clock.phone_time(now, tz, off, authed)
        # A recovery boot must leave settings.json alone (SPEC 9): set only the clock,
        # without the DST offset or the notice that phone_time() would save.
        if clock.ok:
            diff = now - clock.now()
            if not authed or -120 <= diff <= 120:
                return False
        clock.set(now, "phone")
        return True

    def _time(self, req):
        b = _body(req, ("now", "tz", "tz_offset_min"))
        if isinstance(b, str):
            return _bad(b)
        f = _clock.check_time(b.get("now"), b.get("tz_offset_min"))
        if f is not None:
            return _bad(f)
        if not _tz_ok(b.get("tz")):
            return _bad("tz")
        applied = self._may_set(req) and self._phone(b["now"], b["tz"], b["tz_offset_min"], req.authed)
        return 200, {"clock_ok": self.ctx.clock.ok, "applied": applied}

    # -- wifi and setup ---------------------------------------------------------
    def _scan(self, req):
        nets = self.ctx.wifi.scan(req.query.get("fresh") == "1")
        return 200, {"networks": [{"ssid": n[0], "rssi": n[1], "secure": n[2]} for n in nets]}

    def _setup(self, req):
        ctx = self.ctx
        wifi = ctx.wifi
        if wifi.mode != "setup":
            return 409, {"error": "mode"}
        b = _body(req, ("ssid", "password", "pet", "tz", "tz_offset_min", "pin", "now"))
        if isinstance(b, str):
            return _bad(b)
        f = _settings.validate_wifi(b.get("ssid"), b.get("password"))
        if f is not None:
            return _bad(f)
        if len(b) == 2 and wifi.has_pending():
            wifi.begin_setup(b)             # same pet / PIN, other credentials
            return 202, {}
        pet = _settings.validate_pet(b.get("pet"))
        if pet is None:
            return _bad("pet")
        if not _tz_ok(b.get("tz")):
            return _bad("tz")
        f = _clock.check_time(b.get("now"), b.get("tz_offset_min"))
        if f is not None:
            return _bad(f)
        if not _settings.validate_pin(b.get("pin")):
            return _bad("pin")
        if not ctx.clock.ok and self._may_set(req):
            self._phone(b["now"], b["tz"], b["tz_offset_min"], False)
        # `now` travels with the pending setup, and wifi.py counts how old it gets: if the
        # clock is still unknown when the feeder has joined the WiFi, the commit applies it
        # (app.py).
        wifi.begin_setup({"ssid": b["ssid"], "password": b["password"], "pet": pet, "tz": b["tz"],
                          "tz_offset_min": b["tz_offset_min"], "pin": b["pin"], "now": b["now"]})
        return 202, {}

    def _connect(self, req):
        wifi = self.ctx.wifi
        if wifi.mode == "setup":
            return 409, {"error": "mode"}
        b = _body(req, ("ssid", "password"))
        if isinstance(b, str):
            return _bad(b)
        f = _settings.validate_wifi(b.get("ssid"), b.get("password"))
        if f is not None:
            return _bad(f)
        wifi.begin_connect(b["ssid"], b["password"])
        return 202, {}

    def _retry(self, req):
        # {"force": false}: only go on trying (ends the pause an unlock from the feeder's own
        # network started) without an attempt right now. No body: "Try again", one attempt.
        force = True
        if req.body:
            b = _body(req, ("force",))
            if isinstance(b, str):
                return _bad(b)
            force = b.get("force", True)
            if type(force) is not bool:
                return _bad("force")
        self.ctx.wifi.retry(force)
        return 202, {}

    def _wifi_status(self, req):
        return 200, self.ctx.wifi.status()

    def _wifi_reset(self, req):
        if self._reset is None:
            self._reset = asyncio.create_task(self._do_reset())
        return 200, {}

    async def _do_reset(self):
        # The answer has to leave first; then forget WiFi + PIN and restart into setup.
        ctx = self.ctx
        hal = ctx.hal
        try:
            t0 = hal.ticks_ms()
            while 0 <= hal.ticks_diff(hal.ticks_ms(), t0) < self.reset_ms:
                await asyncio.sleep_ms(50)
            ctx.settings.access_reset()
        finally:
            self._reset = None
        hal.stepper_release()
        hal.reboot()
