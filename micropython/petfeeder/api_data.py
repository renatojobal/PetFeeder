# api_data.py -- the token-only data routes of the HTTP API (SPEC 10): state, feeding,
# schedule, log, settings, notice. Split from api.py only to keep both modules small;
# api.py owns the dispatcher and registers these through DataRoutes(api).
from . import VERSION
from . import feedlog as _feedlog
from . import motor as _motor
from . import settings as _settings
from .wifi import HOST

_MOTOR_KEYS = ("reverse", "step_delay_us", "antijam_on", "antijam_back_deg", "antijam_every_deg",
               "cooldown_s")


def bad(field):
    return 400, {"error": "invalid", "field": field}


def body(req, keys):
    """The JSON object of the request, or (a str) the name of the offending field."""
    try:
        b = req.json()
    except ValueError:
        return "body"
    for k in b:
        if k not in keys:
            return str(k)
    return b


def _int(v, lo, hi):
    return type(v) is int and lo <= v <= hi        # a bool is not an int here


def _qint(s):
    return int(s) if s and len(s) <= 9 and s.isdigit() else None


def _row(r):
    st = r[6]
    d = {"seq": r[0], "ts": r[1], "off": r[2], "req": r[3], "x10": r[4], "src": r[5], "st": st}
    if _feedlog.is_missed(st):
        # One "missed" for the UI, and the reason next to it: 0 the feeder was off or had
        # no clock, 1 Stop was pressed, 2 it stayed busy, 3 the clock jumped past it.
        d["st"] = _feedlog.ST_MISSED
        d["why"] = 0 if st == _feedlog.ST_MISSED else st - 3
    return d


class DataRoutes:
    def __init__(self, api):
        self.ctx = api.ctx
        r = api.add_route
        r("GET", "/api/state", self._state, "token")
        r("POST", "/api/feed", self._feed, "token")
        r("POST", "/api/test-feed", self._test_feed, "token")
        r("POST", "/api/stop", self._stop, "token")
        r("GET", "/api/schedule", self._get_schedule, "token")
        r("PUT", "/api/schedule", self._put_schedule, "token")
        r("GET", "/api/log", self._log, "token")
        r("GET", "/api/settings", self._get_settings, "token")
        r("PUT", "/api/settings", self._put_settings, "token")
        r("POST", "/api/settings/restore-motor", self._restore_motor, "token")
        r("POST", "/api/notice/dismiss", self._dismiss, "token")

    # -- feeding ----------------------------------------------------------------
    def _state(self, req):
        ctx = self.ctx
        d = ctx.settings.data
        sch = d["schedule"]
        ok = ctx.clock.ok
        today = ctx.log.since(ctx.clock.day_start(), 30) if ok else ()
        return 200, {
            "now": ctx.clock.now(), "off": d["tz_offset_min"], "clock_ok": ok, "pet": d["pet"],
            "feed": ctx.feeder.status(),
            "sched": {"on": sch["on"], "feeds": [[f["t"], f["p"]] for f in sch["feeds"] if f["on"]]},
            "today": [_row(r) for r in today],
            "notice": d["notice"], "version": VERSION}

    def _start(self, portions, source, size):
        feeder = self.ctx.feeder
        err = feeder.start(portions, source, size)
        if err is None:
            return 202, {}
        if err == "cooldown":
            return 409, {"error": err, "cooldown_s": feeder.status()["cooldown_s"]}
        return 409, {"error": err}

    def _feed(self, req):
        b = body(req, ("portions",))
        if isinstance(b, str):
            return bad(b)
        if not _int(b.get("portions"), 1, 5):
            return bad("portions")
        return self._start(b["portions"], 0, None)

    def _test_feed(self, req):
        b = body(req, ("size",))
        if isinstance(b, str):
            return bad(b)
        if not _int(b.get("size"), 1, 20):
            return bad("size")
        return self._start(1, 2, b["size"])     # one portion at the unsaved slider value

    def _stop(self, req):
        self.ctx.feeder.stop()
        return 200, {}

    # -- schedule and log -------------------------------------------------------
    def _schedule(self):
        sch = self.ctx.settings.data["schedule"]
        return {"on": sch["on"], "max": _settings.MAX_FEEDS,
                "feeds": [{"t": f["t"], "p": f["p"], "on": f["on"]} for f in sch["feeds"]]}

    def _get_schedule(self, req):
        return 200, self._schedule()

    def _put_schedule(self, req):
        b = body(req, ("on", "feeds"))
        if isinstance(b, str):
            return bad(b)
        err = self.ctx.settings.set_schedule(b.get("on"), b.get("feeds"))
        if err is not None:
            return 400, {"error": err[0], "index": err[1]}
        return 200, self._schedule()

    def _log(self, req):
        q = req.query
        before = None
        limit = 50
        if "before" in q:
            before = _qint(q["before"])
            if before is None or before < 1:
                return bad("before")
        if "limit" in q:
            limit = _qint(q["limit"])
            if limit is None or not 1 <= limit <= 50:
                return bad("limit")
        rows, more = self.ctx.log.page(before, limit)
        return 200, {"entries": [_row(r) for r in rows], "more": more}

    # -- settings ---------------------------------------------------------------
    def _settings(self):
        ctx = self.ctx
        d = ctx.settings.data
        m = d["motor"]
        clock = ctx.clock
        return {
            "pet": d["pet"], "tz": d["tz"], "tz_offset_min": d["tz_offset_min"],
            "clock": {"ok": clock.ok, "now": clock.now(), "source": clock.source},
            "portion_size": d["portion_size"],
            "sec_per_size": _motor.sec_per_size(m, d["hw"]["deg_per_size"]),
            "motor": {k: m[k] for k in _MOTOR_KEYS},
            "wifi": {"ssid": d["wifi"]["ssid"], "ip": ctx.hal.sta_ip() if ctx.wifi.sta_up else None,
                     "host": HOST},
            "version": VERSION, "id": ctx.hal.device_id()}

    def _get_settings(self, req):
        return 200, self._settings()

    def _put_settings(self, req):
        ctx = self.ctx
        try:
            patch = req.json()
        except ValueError:
            return bad("body")
        d = ctx.settings.data
        tz = d["tz"]
        off = d["tz_offset_min"]
        f = ctx.settings.apply(patch)
        if f is not None:
            return bad(f)
        if d["tz"] != tz or d["tz_offset_min"] != off:
            ctx.sched.resync()              # an explicit timezone change never fires old feeds
        return 200, self._settings()

    def _restore_motor(self, req):
        self.ctx.settings.restore_motor()
        return 200, self._settings()

    def _dismiss(self, req):
        s = self.ctx.settings
        if s.data["notice"] is not None:
            s.data["notice"] = None
            s.save()
        return 200, {}
