# sim.py -- runs the real firmware on localhost with the simulator HAL (SPEC section 14).
#
#   micropython sim/sim.py --port 8080 --data-dir /tmp/petfeeder-sim
#                          [--reset-cause power|soft|wdt] [--motor-speed N] [--rtc-lost]
#
# Extra routes for tests and for playing with the UI (public, never on the device):
#   POST /sim/time  {advance_s}    move now() and ticks_ms() forward together
#   POST /sim/wifi  {networks?, passwords?, link?, ntp?, via_ap?}    fake radio / fake NTP
#   GET  /sim/motor                {fwd, back, released}  (a feed counts in `back` unless
#                                  motor.reverse is set: the dispense direction is -1)
#   GET  /sim/ticks                {sched, house}  how often the scheduler loop and the
#                                  housekeeping loop have run since this process started;
#                                  a test waits for "one more" instead of sleeping
#
# hal.reboot() ends the process with exit code 75; sim/run.sh starts it again on the same
# data dir. Killing the process is a power cut: start it again with --reset-cause power
# --rtc-lost. Without --rtc-lost the clock survives a restart, like the RTC of the board
# survives a soft reset (the offset is kept in <data-dir>/sim-rtc.txt).
import asyncio
import os
import sys

HERE = sys.argv[0].rpartition("/")[0] or "."
ROOT = HERE + "/.."
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT + "/micropython")

from hal_sim import HAL  # noqa: E402

RTC_FILE = "sim-rtc.txt"
USAGE = ("usage: micropython sim/sim.py [--port N] [--data-dir DIR] "
         "[--reset-cause power|soft|wdt] [--motor-speed N] [--rtc-lost]")


class SimHAL(HAL):
    """hal_sim plus a clock that survives a restart of the process."""

    def load_rtc(self, lost):
        if lost:
            self._save_rtc()               # the year-2000 clock is what a later soft restart finds
            return
        try:
            with open(self.path(RTC_FILE)) as f:
                self._t_off = int(f.read())
        except (OSError, ValueError):
            pass

    def _save_rtc(self):
        with open(self.path(RTC_FILE), "w") as f:
            f.write(str(self._t_off))

    def set_time(self, unix):
        super().set_time(unix)
        self._save_rtc()

    def advance(self, seconds):
        super().advance(seconds)
        self._save_rtc()


def parse_args(argv):
    opts = {"port": 8080, "data_dir": "/tmp/petfeeder-sim", "reset_cause": "soft",
            "motor_speed": 1.0, "rtc_lost": False}
    i = 0
    try:
        while i < len(argv):
            a = argv[i]
            if a == "--rtc-lost":
                opts["rtc_lost"] = True
            elif a == "--port":
                i += 1
                opts["port"] = int(argv[i])
            elif a == "--data-dir":
                i += 1
                opts["data_dir"] = argv[i]
            elif a == "--reset-cause":
                i += 1
                if argv[i] not in ("power", "soft", "wdt"):
                    raise ValueError(a)
                opts["reset_cause"] = argv[i]
            elif a == "--motor-speed":
                i += 1
                opts["motor_speed"] = float(argv[i])
                if opts["motor_speed"] <= 0:
                    raise ValueError(a)
            else:
                raise ValueError(a)
            i += 1
    except (ValueError, IndexError):
        print(USAGE)
        sys.exit(2)
    return opts


def mkdirs(path):
    cur = ""
    for part in path.split("/"):
        cur += part
        if part and part != ".":
            try:
                os.mkdir(cur)
            except OSError:
                pass                       # already there (or not ours to create)
        cur += "/"


def count_ticks(ctx):
    """Count the iterations of the two once-per-second loops (GET /sim/ticks). A loop
    cannot be in the middle of an iteration while a request is handled, so the next
    count a test sees is an iteration that began after everything it had set up."""
    counts = {"sched": 0, "house": 0}

    def wrap(obj, key):
        tick = obj.tick

        def counted():
            tick()
            counts[key] += 1
        obj.tick = counted                 # the loops call self.tick()

    wrap(ctx.sched, "sched")
    wrap(ctx.house, "house")
    return counts


def add_sim_routes(ctx):
    hal = ctx.hal
    ticks = count_ticks(ctx)

    def bad(field):
        return 400, {"error": "invalid", "field": field}

    def body(req):
        try:
            return req.json()
        except ValueError:
            return {} if not req.body else None

    def sim_time(req):
        b = body(req)
        if b is None:
            return bad("body")
        adv = b.get("advance_s", 0)
        if type(adv) is not int or adv < 0:
            return bad("advance_s")
        if adv:
            hal.advance(adv)
        return 200, {"now": hal.now()}

    def sim_wifi(req):
        b = body(req)
        if b is None:
            return bad("body")
        nets = b.get("networks")
        if nets is not None:
            if not isinstance(nets, list):
                return bad("networks")
            for n in nets:
                if not (isinstance(n, dict) and isinstance(n.get("ssid"), str)
                        and type(n.get("rssi")) is int and type(n.get("secure")) is bool):
                    return bad("networks")
            hal.networks = nets
        if "passwords" in b:
            if not isinstance(b["passwords"], dict):
                return bad("passwords")
            hal.passwords = b["passwords"]
        for key, attr in (("link", "link"), ("ntp", "ntp_up")):
            if key in b:
                if type(b[key]) is not bool:
                    return bad(key)
                setattr(hal, attr, b[key])
        if "via_ap" in b:                  # true / false / null (null = "whenever the AP is up")
            if b["via_ap"] is not None and type(b["via_ap"]) is not bool:
                return bad("via_ap")
            hal.via_ap = b["via_ap"]
        return 200, {"link": hal.link, "ntp": hal.ntp_up, "via_ap": hal.via_ap,
                     "ap": hal.ap_on, "sta": hal.sta_connected}

    def sim_motor(req):
        return 200, {"fwd": hal.fwd, "back": hal.back, "released": hal.released}

    ctx.api.add_route("POST", "/sim/time", sim_time, "public")
    ctx.api.add_route("POST", "/sim/wifi", sim_wifi, "public")
    def sim_ticks(req):
        return 200, ticks

    ctx.api.add_route("GET", "/sim/motor", sim_motor, "public")
    ctx.api.add_route("GET", "/sim/ticks", sim_ticks, "public")


def main():
    opts = parse_args(sys.argv[1:])
    mkdirs(opts["data_dir"])
    hal = SimHAL(opts["data_dir"], http_port=opts["port"], reset_cause=opts["reset_cause"],
                 motor_speed=opts["motor_speed"], rtc_lost=opts["rtc_lost"],
                 ui_path=ROOT + "/micropython/www/index.html.gz")
    hal.load_rtc(opts["rtc_lost"])
    # Same order as main.py on the board: the boot counter first, then the app.
    from petfeeder import bootcount
    n = bootcount.bump(hal)
    from petfeeder import app
    ctx = app.build(hal, n)
    add_sim_routes(ctx)
    print("PetFeeder simulator: http://localhost:%d/  (data dir %s, boot count %d, %s mode%s)" % (
        opts["port"], opts["data_dir"], n, ctx.wifi.mode, ", recovery" if ctx.recovery else ""))
    try:
        asyncio.run(app.main(ctx))
    except KeyboardInterrupt:
        hal.stepper_release()
        print("simulator stopped")


main()
