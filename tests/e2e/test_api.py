#!/usr/bin/env python3
"""API end-to-end tests: the real firmware in the simulator, driven over HTTP (SPEC 14).

    python3 tests/e2e/test_api.py            # everything (about a minute)
    python3 tests/e2e/test_api.py -k Feed    # one scenario

Every scenario starts sim/sim.py (MicroPython unix port, 400 KB heap like the unit tests)
on a fresh temporary data dir and its own port (the next free one of 18300-18399; a port
that already answers is refused, so a stale simulator is never tested by mistake). The
simulator is killed and the data dir removed when the class ends, also when its setup
failed. Time is test-controlled: the feeder boots with a lost clock, gets a fixed time
from the setup call and is moved with POST /sim/time; "wait for the scheduler" is a poll
of GET /sim/ticks, never a sleep. A killed process is a power cut; exit code 75 is
hal.reboot().
"""
import gzip
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MICROPYTHON = os.environ.get("MICROPYTHON", "micropython")
HEAP = os.environ.get("SIM_HEAP", "400k")
T0 = 1812535200                 # 2027-06-09 10:00:00 UTC = 05:00 in the feeder's zone below
TZ, OFF = "America/Guayaquil", -300
WIFI, WIFI_PW, PIN = "PERIQUITO", "periquito2024", "4821"
SECRET_KEYS = {"password", "pin_salt", "pin_hash", "sessions", "hw"}
_ports = iter(range(18300, 18400))


def port_answers(port):
    """Is something accepting connections on this localhost port?"""
    s = socket.socket()
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def free_port():
    """The next port of the range that nobody is bound to (another run may hold some)."""
    for port in _ports:
        s = socket.socket()
        try:
            s.bind(("", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    raise AssertionError("no free port left in 18300-18399")


def keys_of(obj, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            keys_of(v, out)
    elif isinstance(obj, list):
        for v in obj:
            keys_of(v, out)
    return out


class SimCase(unittest.TestCase):
    """One simulator per test class; the test methods of a class run in name order and
    build on each other (they are steps of one scenario)."""
    MOTOR_SPEED = "20"

    @classmethod
    def setUpClass(cls):
        cls.proc = None
        cls.out = None
        cls.token = None
        cls.port = free_port()
        cls.tmp = tempfile.mkdtemp(prefix="petfeeder-e2e-")
        # Registered before anything can fail: unittest skips tearDownClass when a
        # setUpClass raises (a subclass's start() or provision(), say), but it still runs
        # the class cleanups. Without this a failed setup left the simulator running on
        # its port and the data dir behind, and the next run tested that stale process.
        cls.addClassCleanup(cls.discard)
        cls.data = os.path.join(cls.tmp, "data")
        cls.log_path = os.path.join(cls.tmp, "sim.log")

    @classmethod
    def discard(cls):
        cls.kill()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def tearDownClass(cls):
        cls.kill()
        with open(cls.log_path) as f:
            log = f.read()
        # The firmware must get through every scenario without a crash or a restarted task.
        # (The data dir is removed by discard(), which runs after this.)
        if "Traceback" in log or "died" in log or "MemoryError" in log:
            raise AssertionError("the simulator log of %s shows a failure:\n%s" % (cls.__name__, log[-3000:]))

    # -- process ----------------------------------------------------------------
    @classmethod
    def start(cls, *args, wait=True):
        assert cls.proc is None or cls.proc.poll() is not None, "simulator already running"
        if port_answers(cls.port):
            # wait_http() would be satisfied by whoever that is, while our own simulator
            # cannot bind: every test of the class would then run against the wrong feeder.
            raise AssertionError("port %d already answers before the simulator was started: "
                                 "a stale simulator of an earlier run? (pkill -f sim/sim.py)" % cls.port)
        cmd = [MICROPYTHON, "-X", "heapsize=" + HEAP, "sim/sim.py", "--port", str(cls.port),
               "--data-dir", cls.data, "--motor-speed", cls.MOTOR_SPEED] + list(args)
        cls.out = open(cls.log_path, "a")
        cls.out.write("--- start %s\n" % " ".join(args))
        cls.out.flush()
        cls.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=cls.out, stderr=subprocess.STDOUT)
        if wait:
            cls.wait_http()

    @classmethod
    def wait_http(cls):
        end = time.time() + 5
        while time.time() < end:
            if cls.proc.poll() is not None:
                raise AssertionError("the simulator exited with %s at start" % cls.proc.returncode)
            try:
                if cls.http("GET", "/api/hello")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.03)
        raise AssertionError("the simulator did not answer on port %d" % cls.port)

    @classmethod
    def kill(cls):
        """Power cut."""
        if cls.proc is not None:
            if cls.proc.poll() is None:
                cls.proc.kill()
            cls.proc.wait()
            cls.proc = None
        if cls.out is not None:
            cls.out.close()
            cls.out = None

    @classmethod
    def wait_exit(cls, timeout=6):
        code = cls.proc.wait(timeout=timeout)
        cls.out.close()
        cls.out = None
        cls.proc = None
        return code

    # -- http -------------------------------------------------------------------
    @classmethod
    def http(cls, method, path, body=None, token=None, headers=None, raw=False):
        """One request. Returns (status, parsed JSON or bytes, headers dict)."""
        h = {"Host": "localhost:%d" % cls.port}
        if token:
            h["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=5)
        try:
            conn.request(method, path, body=data, headers=h)
            resp = conn.getresponse()
            payload = resp.read()
            heads = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
        finally:
            conn.close()
        if heads.get("connection") != "close":
            raise AssertionError("%s %s: no Connection: close" % (method, path))
        if any(k.startswith("access-control") for k in heads):
            raise AssertionError("%s %s: CORS header" % (method, path))
        if not raw and heads.get("content-type") == "application/json":
            payload = json.loads(payload)
            leaked = keys_of(payload, set()) & SECRET_KEYS
            if leaked or WIFI_PW in json.dumps(payload):
                raise AssertionError("%s %s leaks %s" % (method, path, leaked or "the WiFi password"))
        return status, payload, heads

    @classmethod
    def get(cls, path, token="", **kw):
        return cls.http("GET", path, token=cls.token if token == "" else token, **kw)

    @classmethod
    def post(cls, path, body=None, token="", **kw):
        return cls.http("POST", path, body, cls.token if token == "" else token, **kw)

    @classmethod
    def put(cls, path, body, token=""):
        return cls.http("PUT", path, body, cls.token if token == "" else token)

    @staticmethod
    def ok(result, status=200):
        """The payload of an answer that must have this status."""
        if result[0] != status:
            raise AssertionError("expected %d, got %d %r" % (status, result[0], result[1]))
        return result[1]

    # -- simulator controls and helpers -----------------------------------------
    @classmethod
    def advance(cls, seconds):
        return cls.ok(cls.http("POST", "/sim/time", {"advance_s": seconds}))["now"]

    @classmethod
    def sim_wifi(cls, **kw):
        return cls.ok(cls.http("POST", "/sim/wifi", kw))

    @classmethod
    def motor(cls):
        return cls.ok(cls.http("GET", "/sim/motor"))

    @classmethod
    def tick(cls, loop="sched", n=1):
        """Wait until the scheduler loop ("house": the housekeeping loop) has run `n` more
        times. Both run once per second; an iteration counted after this call began after
        it, so whatever the loop does about the time just set has happened by then."""
        start = cls.ok(cls.http("GET", "/sim/ticks"))[loop]
        cls.until("%d more %s tick(s)" % (n, loop),
                  lambda: cls.ok(cls.http("GET", "/sim/ticks"))[loop] >= start + n, timeout=10 + 2 * n)

    @staticmethod
    def until(what, probe, timeout=6.0):
        """Poll `probe()` until it returns something truthy; that value is the result."""
        end = time.time() + timeout
        while True:
            try:
                got = probe()
            except OSError:
                got = None
            if got:
                return got
            if time.time() > end:
                raise AssertionError("timed out waiting for " + what)
            time.sleep(0.05)

    @classmethod
    def hello(cls, **kw):
        return cls.ok(cls.http("GET", "/api/hello", **kw))

    @classmethod
    def state(cls):
        return cls.ok(cls.get("/api/state"))

    @classmethod
    def log_rows(cls):
        return cls.ok(cls.get("/api/log"))["entries"]

    @classmethod
    def saved(cls):
        with open(os.path.join(cls.data, "settings.json")) as f:
            return json.load(f)

    @classmethod
    def saved_bytes(cls):
        with open(os.path.join(cls.data, "settings.json"), "rb") as f:
            return f.read()

    @staticmethod
    def setup_body(**kw):
        body = {"ssid": WIFI, "password": WIFI_PW, "pet": "Milo", "tz": TZ, "tz_offset_min": OFF,
                "pin": PIN, "now": T0}
        body.update(kw)
        return body

    @classmethod
    def provision(cls):
        """First power-on, wizard, home WiFi joined; leaves cls.token (a LAN token)."""
        cls.start("--reset-cause", "power", "--rtc-lost")
        cls.ok(cls.http("POST", "/api/setup", cls.setup_body()), 202)
        cls.advance(2)                                 # the attempt starts 1 s after the 202
        cls.until("run mode", lambda: cls.hello()["mode"] == "run")
        cls.sim_wifi(via_ap=False)                     # from here on we are a phone on the home WiFi
        cls.token = cls.ok(cls.http("POST", "/api/unlock", {"pin": PIN}))["token"]
        # The scheduler starts counting at its first tick with a known clock (alive.bin
        # appears then); a test that moves time before that would move its starting point too.
        cls.until("the scheduler", lambda: os.path.exists(os.path.join(cls.data, "alive.bin")))


class Test1Setup(SimCase):
    """Out of the box: the wizard, a wrong password, then the firmware-side commit."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.start("--reset-cause", "power", "--rtc-lost")

    def test_01_hello_page_and_portal(self):
        h = self.hello()
        self.assertEqual((h["mode"], h["pet"], h["authed"], h["clock_ok"], h["wifi_ssid"]), ("setup", "", False, False, ""))
        self.assertEqual((h["ap_ssid"], h["via_ap"], h["connect"], h["offline_s"]), ("PetFeeder-3F2A", True, None, None))
        self.assertEqual((h["host"], h["version"], h["id"], h["lock_s"]), ("petfeeder.local", "2.0.0", "3F2A", 0))
        self.assertIs(h["armed"], False)                               # no feed time yet: no schedule to speak of
        # the page: gzip, ETag = first 8 hex chars of the file's sha256, revalidation
        st, page, heads = self.http("GET", "/", raw=True)
        with open(os.path.join(ROOT, "micropython/www/index.html.gz"), "rb") as f:
            built = f.read()
        self.assertEqual((st, page), (200, built))
        self.assertEqual(heads["content-encoding"], "gzip")
        self.assertEqual(heads["cache-control"], "no-cache")
        self.assertEqual(heads["etag"], '"%s"' % hashlib.sha256(built).hexdigest()[:8])
        self.assertIn(b"<html", gzip.decompress(page)[:200].lower())
        st, page, _ = self.http("GET", "/", raw=True, headers={"If-None-Match": heads["etag"]})
        self.assertEqual((st, page), (304, b""))
        # captive portal: any other name leads to the feeder
        for path, host in (("/generate_204", "connectivitycheck.gstatic.com"), ("/hotspot-detect.html", "captive.apple.com"),
                           ("/api/state", "example.com")):
            st, _, heads = self.http("GET", path, headers={"Host": host})
            self.assertEqual((st, heads["location"]), (302, "http://192.168.4.1/"))
        self.assertEqual(self.http("GET", "/api/hello", headers={"Host": "192.168.4.1"})[0], 200)

    def test_02_wizard_data_and_closed_routes(self):
        nets = self.ok(self.http("GET", "/api/wifi/scan"))["networks"]
        self.assertEqual(nets[0], {"ssid": "PERIQUITO", "rssi": -48, "secure": True})
        self.assertEqual([n["ssid"] for n in nets], ["PERIQUITO", "VECINOS", "Cafe Libre", "<img src=x onerror=1>"])
        self.assertEqual(self.ok(self.http("GET", "/api/wifi/status"))["state"], "idle")
        for method, path in (("GET", "/api/state"), ("GET", "/api/settings"), ("GET", "/api/log"),
                             ("POST", "/api/feed"), ("POST", "/api/wifi/reset"), ("POST", "/api/wifi/connect")):
            st, body, _ = self.http(method, path, {} if method == "POST" else None)
            self.assertEqual((st, body), (401, {"error": "auth"}), path)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[:2], (409, {"error": "mode"}))
        self.assertEqual(self.http("GET", "/api/nope")[:2], (404, {"error": "not_found"}))
        self.assertEqual(self.http("DELETE", "/api/hello")[0], 405)
        # the wizard sends the phone's time when it loads: accepted because the clock is unknown
        self.assertEqual(self.ok(self.http("POST", "/api/time", {"now": T0, "tz": TZ, "tz_offset_min": OFF})),
                         {"clock_ok": True, "applied": True})
        self.assertEqual(self.ok(self.http("POST", "/api/time", {"now": T0 + 7200, "tz": TZ, "tz_offset_min": OFF})),
                         {"clock_ok": True, "applied": False})
        self.assertTrue(self.hello()["clock_ok"])

    def test_03_setup_validation(self):
        for change, field in (({"ssid": ""}, "ssid"), ({"password": "short"}, "password"), ({"pet": " "}, "pet"),
                              ({"pin": "12345"}, "pin"), ({"pin": 4821}, "pin"), ({"now": 5}, "now"),
                              ({"tz_offset_min": 9999}, "tz_offset_min"), ({"extra": 1}, "extra")):
            st, body, _ = self.http("POST", "/api/setup", self.setup_body(**change))
            self.assertEqual((st, body), (400, {"error": "invalid", "field": field}))
        st, body, _ = self.http("POST", "/api/setup", {"ssid": WIFI, "password": WIFI_PW})
        self.assertEqual((st, body["field"]), (400, "pet"))            # short form without a pending setup
        self.assertEqual(self.http("POST", "/api/setup", b"{not json")[1], {"error": "invalid", "field": "body"})
        st, body, _ = self.http("POST", "/api/setup", b"{}", headers={"Content-Type": "text/plain"})
        self.assertEqual(st, 415)
        self.assertFalse(os.path.exists(os.path.join(self.data, "settings.json")))

    def test_04_wrong_password_is_reported_and_nothing_is_saved(self):
        self.ok(self.post("/api/setup", self.setup_body(password="not-the-password"), token=None), 202)
        self.assertEqual(self.ok(self.http("GET", "/api/wifi/status"))["state"], "connecting")
        self.assertEqual(self.hello()["connect"], {"state": "connecting", "ssid": WIFI, "ip": None})
        st = self.until("wrong_password", lambda: (lambda s: s if s["state"] != "connecting" else None)(
            self.ok(self.http("GET", "/api/wifi/status"))))
        self.assertEqual(st, {"state": "wrong_password", "ssid": WIFI, "ip": None, "host": "petfeeder.local"})
        h = self.hello()
        self.assertEqual((h["mode"], h["wifi_ssid"]), ("setup", ""))
        self.assertEqual(h["connect"], {"state": "wrong_password", "ssid": WIFI, "ip": None})
        self.assertFalse(os.path.exists(os.path.join(self.data, "settings.json")))

    def test_05_retry_with_the_right_password_commits_by_itself(self):
        # the short form reuses the pet, timezone and PIN of the pending setup
        self.ok(self.http("POST", "/api/setup", {"ssid": WIFI, "password": WIFI_PW}), 202)
        # no status polling here: the commit must not depend on a client
        path = os.path.join(self.data, "settings.json")
        self.until("settings.json", lambda: os.path.exists(path))
        d = self.saved()
        self.assertEqual((d["wifi"], d["pet"], d["tz"], d["tz_offset_min"]),
                         ({"ssid": WIFI, "password": WIFI_PW}, "Milo", TZ, OFF))
        self.assertEqual((len(d["pin_salt"]), len(d["pin_hash"]), d["sessions"]), (16, 64, []))
        self.assertEqual(d["pin_hash"], hashlib.sha256((d["pin_salt"] + PIN).encode()).hexdigest())
        h = self.hello()
        self.assertEqual((h["mode"], h["pet"], h["wifi_ssid"], h["via_ap"]), ("run", "Milo", WIFI, True))
        self.assertEqual(h["connect"], {"state": "connected", "ssid": WIFI, "ip": "192.168.1.223"})
        self.assertEqual(self.ok(self.http("GET", "/api/wifi/status")),
                         {"state": "connected", "ssid": WIFI, "ip": "192.168.1.223", "host": "petfeeder.local"})
        self.assertEqual(self.http("POST", "/api/setup", self.setup_body())[:2], (409, {"error": "mode"}))

    def test_06_ap_client_token_dies_with_the_setup_network(self):
        ap_token = self.ok(self.http("POST", "/api/unlock", {"pin": PIN}))["token"]     # still on the feeder's AP
        self.assertEqual(self.http("GET", "/api/state", token=ap_token)[0], 200)
        self.assertEqual(self.saved()["sessions"], [])                                 # volatile: not on flash
        self.assertEqual(self.http("GET", "/x", headers={"Host": "example.com"})[0], 302)   # the portal, for AP clients
        self.sim_wifi(via_ap=False)
        lan_token = self.ok(self.http("POST", "/api/unlock", {"pin": PIN}))["token"]
        self.assertEqual(self.saved()["sessions"], [lan_token])
        self.assertIsNone(self.hello()["connect"])                                     # only AP clients see it
        # a phone on the home WiFi is never Host-checked, also while the feeder's AP is still up
        self.assertEqual(self.http("GET", "/x", headers={"Host": "example.com"})[0], 404)
        self.assertEqual(self.http("GET", "/api/hello", headers={"Host": "feeder.lan"})[0], 200)
        self.sim_wifi(via_ap=None)
        self.advance(301)                                                              # the AP's 5 minutes are over
        self.until("AP down", lambda: not self.hello()["via_ap"])
        self.assertEqual(self.http("GET", "/api/state", token=ap_token)[0], 401)
        self.assertEqual(self.http("GET", "/api/state", token=lan_token)[0], 200)
        self.assertEqual(self.http("GET", "/api/wifi/status")[0], 401)
        self.assertEqual(self.http("GET", "/x", headers={"Host": "example.com"})[0], 404)   # no portal in run mode
        h = self.hello(token=lan_token)
        self.assertEqual((h["authed"], h["mode"], h["offline_s"]), (True, "run", None))


class Test2Access(SimCase):
    """PIN: unlock, the shared lockout, changing it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def test_01_unlock_and_lockout(self):
        for left in (4, 3, 2, 1):
            self.assertEqual(self.http("POST", "/api/unlock", {"pin": "0000"})[:2],
                             (401, {"error": "wrong_pin", "tries_left": left}))
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": "0000"})[:2], (429, {"error": "locked", "lock_s": 60}))
        st, body, _ = self.http("POST", "/api/unlock", {"pin": PIN})
        self.assertEqual((st, body["error"]), (429, "locked"))
        self.assertTrue(55 <= self.hello()["lock_s"] <= 60)
        self.assertEqual(self.get("/api/state")[0], 200)               # the lock never touches a token
        self.advance(61)
        self.assertEqual(self.hello()["lock_s"], 0)
        # one more wrong PIN locks again at once, and for twice as long (60, 120, 240 ... 3600 s)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": "1111"})[:2], (429, {"error": "locked", "lock_s": 120}))
        self.assertTrue(115 <= self.hello()["lock_s"] <= 120)
        self.advance(61)
        st, body, _ = self.http("POST", "/api/unlock", {"pin": PIN})   # the second lock is not over after a minute
        self.assertEqual((st, body["error"]), (429, "locked"))
        self.assertTrue(54 <= body["lock_s"] <= 59)                    # ... and the answer says how long is really left
        self.assertTrue(54 <= self.hello()["lock_s"] <= 59)
        self.advance(60)
        tok = self.ok(self.http("POST", "/api/unlock", {"pin": PIN}))["token"]
        self.assertEqual(self.hello(token=tok)["authed"], True)
        # the correct PIN ended the series: four tries again, and the next lock is a first one
        for left in (4, 3, 2, 1):
            self.assertEqual(self.http("POST", "/api/unlock", {"pin": "1111"})[1]["tries_left"], left)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": "1111"})[:2], (429, {"error": "locked", "lock_s": 60}))
        self.advance(61)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[0], 200)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": "1111"})[1]["tries_left"], 4)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": 1234})[:2], (400, {"error": "invalid", "field": "pin"}))

    def test_02_change_pin(self):
        other = self.ok(self.http("POST", "/api/unlock", {"pin": PIN}))["token"]
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": "0000"})[1]["tries_left"], 4)
        self.assertEqual(self.post("/api/pin", {"current": "0000", "new": "2468"})[:2],
                         (403, {"error": "wrong_pin", "tries_left": 3}))        # same counter as unlock
        self.assertEqual(self.post("/api/pin", {"current": PIN, "new": "24680"})[:2],
                         (400, {"error": "invalid", "field": "new"}))
        self.assertEqual(self.post("/api/pin", {"current": PIN, "new": "2468"})[:2], (200, {}))
        self.assertEqual(self.get("/api/state")[0], 200)               # the caller stays signed in
        self.assertEqual(self.get("/api/state", token=other)[0], 401)  # everybody else is out
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[0], 401)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": "2468"})[0], 200)


class Test3Feed(SimCase):
    """Feed now: progress, busy, stop, cooldown, test feed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def test_01_time_and_idle_state(self):
        s = self.state()
        self.assertEqual(sorted(s), ["clock_ok", "feed", "notice", "now", "off", "pet", "sched", "today", "version"])
        self.assertEqual((s["clock_ok"], s["off"], s["pet"], s["today"], s["notice"]), (True, OFF, "Milo", [], None))
        self.assertTrue(T0 <= s["now"] <= T0 + 30)                     # the wizard's `now` set the clock
        self.assertEqual(s["feed"]["state"], "idle")
        self.assertEqual(self.ok(self.get("/api/settings"))["clock"]["source"], "phone")
        # a phone that disagrees by more than 2 minutes wins while NTP has not worked
        self.assertFalse(self.ok(self.post("/api/time", {"now": s["now"] + 60, "tz": TZ, "tz_offset_min": OFF}))["applied"])
        self.assertTrue(self.ok(self.post("/api/time", {"now": s["now"] + 600, "tz": TZ, "tz_offset_min": OFF}))["applied"])
        self.assertTrue(abs(self.state()["now"] - (s["now"] + 600)) <= 3)
        self.assertEqual(self.http("POST", "/api/time", {"now": T0, "tz": TZ, "tz_offset_min": OFF})[0], 401)
        self.assertEqual(self.post("/api/time", {"now": 12, "tz": TZ, "tz_offset_min": OFF})[1],
                         {"error": "invalid", "field": "now"})

    def test_02_feed_progress_busy_and_stop(self):
        for body in ({"portions": 0}, {"portions": 6}, {"portions": "2"}, {}):
            self.assertEqual(self.post("/api/feed", body)[:2], (400, {"error": "invalid", "field": "portions"}))
        self.assertEqual(self.motor(), {"fwd": 0, "back": 0, "released": True})
        self.ok(self.post("/api/feed", {"portions": 5}), 202)          # about 2.5 s at this motor speed
        s = self.state()
        self.assertEqual((s["feed"]["state"], s["feed"]["source"], s["feed"]["portions"]), ("feeding", 0, 5))
        self.assertEqual(len(s["today"]), 1)
        self.assertEqual((s["today"][0]["st"], s["today"][0]["req"], s["today"][0]["src"]), (3, 5, 0))   # write-ahead row
        self.assertEqual(self.post("/api/feed", {"portions": 1})[:2], (409, {"error": "busy"}))
        self.assertEqual(self.post("/api/test-feed", {"size": 4})[:2], (409, {"error": "busy"}))
        first = self.until("progress", lambda: self.state()["feed"]["pct"])
        later = self.until("more progress", lambda: (lambda p: p if p > first else 0)(self.state()["feed"]["pct"]))
        self.assertTrue(0 < first < later < 100)
        self.assertFalse(self.motor()["released"])
        t = time.time()
        self.assertEqual(self.post("/api/stop")[:2], (200, {}))
        self.assertLess(time.time() - t, 0.3)                          # SPEC 6.2 acceptance, on the simulator
        s = self.until("the feed to end", lambda: (lambda s: s if s["feed"]["state"] != "feeding" else None)(self.state()))
        self.assertEqual(s["feed"]["state"], "cooldown")
        row = s["today"][0]
        self.assertEqual((row["st"], row["req"]), (1, 5))              # stopped early
        self.assertTrue(0 < row["x10"] < 50)
        m = self.motor()
        self.assertTrue(m["released"])
        self.assertTrue(0 < m["back"] < 5 * 8192)                      # dispense direction is -1
        self.assertEqual(m["fwd"], 0)

    def test_03_cooldown_then_a_complete_feed(self):
        st, body, _ = self.post("/api/feed", {"portions": 1})
        self.assertEqual((st, body["error"]), (409, "cooldown"))
        self.assertTrue(20 <= body["cooldown_s"] <= 30)
        self.assertEqual(self.post("/api/test-feed", {"size": 4})[1]["error"], "cooldown")
        self.advance(31)
        self.assertEqual(self.state()["feed"]["state"], "idle")
        before = self.motor()["back"]
        self.ok(self.post("/api/feed", {"portions": 1}), 202)
        s = self.until("the feed to end", lambda: (lambda s: s if s["feed"]["state"] != "feeding" else None)(self.state()))
        self.assertEqual((s["today"][-1]["st"], s["today"][-1]["x10"], s["today"][-1]["req"]), (0, 10, 1))
        self.assertEqual(self.motor()["back"] - before, 8192)          # 8 x 90 degrees
        rows = self.log_rows()
        self.assertEqual([(r["seq"], r["st"]) for r in rows], [(2, 0), (1, 1)])

    def test_04_test_feed_and_no_pause(self):
        self.ok(self.put("/api/settings", {"motor": {"cooldown_s": 0}}))
        for body in ({"size": 0}, {"size": 21}, {"size": 2.5}):
            self.assertEqual(self.post("/api/test-feed", body)[:2], (400, {"error": "invalid", "field": "size"}))
        before = self.motor()["back"]
        self.ok(self.post("/api/test-feed", {"size": 2}), 202)
        self.until("the test feed", lambda: self.state()["feed"]["state"] == "idle")
        self.assertEqual(self.motor()["back"] - before, 2 * 1024)
        row = self.log_rows()[0]
        self.assertEqual((row["src"], row["req"], row["x10"], row["st"]), (2, 1, 10, 0))
        self.assertEqual(self.ok(self.get("/api/settings"))["portion_size"], 8)     # the slider value is not saved
        self.ok(self.post("/api/feed", {"portions": 1}), 202)                       # no pause any more
        self.until("the feed", lambda: self.state()["feed"]["state"] == "idle")


class Test4Schedule(SimCase):
    """The daily schedule: firing on time, a power cut, the missed feed, NTP."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def test_01_scheduled_feed_fires_on_time(self):
        cls = type(self)
        s = self.state()
        local = s["now"] + OFF * 60
        minute = local % 86400 // 60
        cls.t_a, cls.t_b = (minute + 2) % 1440, (minute + 12) % 1440
        wait = cls.t_a * 60 - local % 86400
        cls.occ_a = s["now"] + wait
        cls.occ_b = cls.occ_a + 600
        feeds = [{"t": cls.t_b, "p": 3, "on": True}, {"t": cls.t_a, "p": 2, "on": True}]
        body = self.ok(self.put("/api/schedule", {"on": True, "feeds": feeds}))
        self.assertEqual((body["on"], body["max"], [f["t"] for f in body["feeds"]]), (True, 6, sorted((cls.t_a, cls.t_b))))
        self.assertEqual(self.ok(self.get("/api/schedule")), body)
        self.assertEqual(sorted(self.state()["sched"]["feeds"]), sorted([[cls.t_a, 2], [cls.t_b, 3]]))
        self.advance(wait - 20)
        self.tick()                                                    # a scheduler tick: nothing is due yet
        self.assertEqual(self.log_rows(), [])
        self.advance(18)                                               # 2 s before the feed time
        row = self.until("the scheduled feed", lambda: (self.log_rows() or [None])[0], timeout=8)
        self.assertEqual((row["src"], row["req"], row["ts"]), (1, 2, cls.occ_a))       # filed under its time
        s = self.until("the feed to end", lambda: (lambda s: s if s["feed"]["state"] != "feeding" else None)(self.state()))
        self.assertEqual((s["feed"]["source"], s["feed"]["sched_ts"], s["feed"]["portions"]), (1, cls.occ_a, 2))
        self.assertTrue(cls.occ_a <= s["feed"]["started"] <= cls.occ_a + 5)
        rows = self.log_rows()
        self.assertEqual([(r["src"], r["st"], r["x10"]) for r in rows], [(1, 0, 20)])
        self.assertEqual(self.motor()["back"], 2 * 8192)

    def test_02_power_cut_then_the_missed_feed_is_logged_once(self):
        cls = type(self)
        self.kill()                                                    # power off before feed B
        self.start("--reset-cause", "power", "--rtc-lost")
        s = self.state()                                               # the LAN token survived on flash
        self.assertEqual((s["clock_ok"], s["today"], s["notice"]), (False, [], None))
        self.assertLess(s["now"], 1767225600)
        self.assertEqual(self.ok(self.get("/api/settings"))["clock"], {"ok": False, "now": s["now"], "source": "none"})
        self.advance(30)
        self.tick()
        self.assertEqual(len(self.log_rows()), 1)                      # no clock: the schedule waits
        # the phone brings the time back, 5 minutes after feed B was due
        now = cls.occ_b + 300
        self.assertEqual(self.ok(self.post("/api/time", {"now": now, "tz": TZ, "tz_offset_min": OFF})),
                         {"clock_ok": True, "applied": True})
        rows = self.until("the missed row", lambda: (lambda r: r if len(r) > 1 else None)(self.log_rows()))
        # missed, and why: 0 = the feeder was off or did not know the time
        self.assertEqual(rows[0], {"seq": 2, "ts": cls.occ_b, "off": OFF, "req": 3, "x10": 0, "src": 1, "st": 2, "why": 0})
        self.assertNotIn("why", rows[1])                               # only missed rows carry a reason
        self.tick()
        rows = self.log_rows()
        self.assertEqual([r["ts"] for r in rows], [cls.occ_b, cls.occ_a])       # A was not fed a second time
        self.assertEqual(self.motor()["back"], 0)                      # and nothing was fed late
        s = self.state()
        self.assertEqual(s["notice"], "clock_reset")
        self.assertEqual([(r["st"], r.get("why")) for r in s["today"]], [(0, None), (2, 0)])
        self.assertEqual(self.post("/api/notice/dismiss")[:2], (200, {}))
        self.assertIsNone(self.state()["notice"])
        self.assertIsNone(self.saved()["notice"])

    def test_03_schedule_off_and_validation(self):
        cls = type(self)
        bad = (({"on": True, "feeds": [{"t": 60, "p": 1, "on": True}, {"t": 60, "p": 2, "on": True}]}, "duplicate_time", 1),
               ({"on": True, "feeds": [{"t": i, "p": 1, "on": True} for i in range(7)]}, "too_many", 6),
               ({"on": True, "feeds": [{"t": 1440, "p": 1, "on": True}]}, "invalid", 0),
               ({"on": True, "feeds": [{"t": 60, "p": 9, "on": True}]}, "invalid", 0),
               ({"on": 1, "feeds": []}, "invalid", -1))
        for body, code, index in bad:
            self.assertEqual(self.put("/api/schedule", body)[:2], (400, {"error": code, "index": index}))
        self.assertEqual(len(self.ok(self.get("/api/schedule"))["feeds"]), 2)
        # master switch off: a feed time passes and nothing happens, not even a missed row
        now = self.state()["now"]
        t_c = ((now + OFF * 60) % 86400 // 60 + 1) % 1440
        self.ok(self.put("/api/schedule", {"on": False, "feeds": [{"t": t_c, "p": 1, "on": True}]}))
        self.assertEqual(self.state()["sched"], {"on": False, "feeds": [[t_c, 1]]})
        self.advance(70)
        self.tick()
        self.assertEqual(len(self.log_rows()), 2)
        self.assertEqual(self.motor()["back"], 0)

    def test_04_ntp_takes_over_when_the_internet_is_back(self):
        self.assertEqual(self.ok(self.get("/api/settings"))["clock"]["source"], "phone")
        self.sim_wifi(ntp=True)
        self.advance(601)                                              # the retry after a failed attempt
        clock = self.until("NTP", lambda: (lambda c: c if c["source"] == "ntp" else None)(
            self.ok(self.get("/api/settings"))["clock"]))
        self.assertTrue(abs(clock["now"] - time.time()) < 5)           # the fake server serves the real time
        # with NTP fresh, the phone no longer overrides the clock
        self.assertFalse(self.ok(self.post("/api/time", {"now": T0, "tz": TZ, "tz_offset_min": OFF}))["applied"])


class Test5Recovery(SimCase):
    """Forgot the PIN: three power-cycles in a row; and what a false trigger does."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def boot_bin(self):
        with open(os.path.join(self.data, "boot.bin"), "rb") as f:
            return f.read()

    def power_cycle(self):
        self.kill()
        self.start("--reset-cause", "power", "--rtc-lost")

    def test_01_two_cycles_and_a_normal_boot_are_not_recovery(self):
        self.ok(self.put("/api/schedule", {"on": True, "feeds": [{"t": 480, "p": 2, "on": True}]}))
        type(self).before = self.saved_bytes()
        self.assertEqual(self.boot_bin(), b"\x01")                     # the first power-on (provision)
        self.power_cycle()
        self.assertEqual((self.boot_bin(), self.hello()["mode"]), (b"\x02", "run"))
        self.advance(7)                                                # this boot lives longer than 6 s
        self.until("the counter to clear", lambda: self.boot_bin() == b"\x00", timeout=3)
        self.power_cycle()
        self.assertEqual((self.boot_bin(), self.hello()["mode"]), (b"\x01", "run"))
        # a restart that is not a power-on (watchdog, crash) breaks the row as well
        self.kill()
        self.start("--reset-cause", "wdt")
        self.assertEqual((self.boot_bin(), self.hello()["mode"]), (b"\x00", "run"))
        self.power_cycle()
        self.assertEqual((self.boot_bin(), self.hello()["mode"]), (b"\x01", "run"))

    def test_02_third_cycle_is_recovery_and_keeps_the_settings(self):
        self.power_cycle()
        self.assertEqual(self.boot_bin(), b"\x02")
        self.power_cycle()
        self.assertEqual(self.boot_bin(), b"\x00")                     # third in a row: counter restarts
        h = self.hello()
        self.assertEqual((h["mode"], h["pet"], h["wifi_ssid"], h["via_ap"], h["offline_s"]),
                         ("setup", "Milo", WIFI, True, None))
        with open(self.log_path) as f:
            self.assertIn("recovery", f.read().splitlines()[-1])
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[:2], (409, {"error": "mode"}))
        self.assertEqual(self.ok(self.http("GET", "/api/wifi/status"))["state"], "idle")    # no STA attempt
        self.assertTrue(self.ok(self.http("GET", "/api/wifi/scan"))["networks"])
        # The wizard loads and sends the time. A feed is scheduled, so whoever sets the clock
        # decides when it fires: without a session the time is not applied (still a 200).
        now = {"now": T0 + 3600, "tz": TZ, "tz_offset_min": OFF + 60}
        self.assertEqual(self.ok(self.http("POST", "/api/time", now)), {"clock_ok": False, "applied": False})
        self.assertFalse(self.hello()["clock_ok"])
        self.assertEqual(self.get("/api/state")[0], 200)               # an old token still works
        # ... and with it the time is taken, in memory only: this boot never writes the settings
        self.assertEqual(self.ok(self.post("/api/time", now)), {"clock_ok": True, "applied": True})
        s = self.state()
        self.assertEqual((s["clock_ok"], s["off"], s["notice"]), (True, OFF, None))
        self.assertTrue(abs(s["now"] - (T0 + 3600)) <= 5)
        self.assertEqual(self.saved_bytes(), self.before)

    def test_03_nobody_comes_and_the_feeder_returns_to_normal(self):
        self.advance(590)
        self.tick("house")
        self.assertIsNone(self.proc.poll())                            # the last request was just now
        self.http("POST", "/sim/time", {"advance_s": 601})             # 10 minutes of silence
        self.assertEqual(self.wait_exit(), 75)                         # hal.reboot()
        self.assertEqual(self.saved_bytes(), self.before)
        self.start()                                                   # what run.sh does: a soft restart
        h = self.hello()
        self.assertEqual((h["mode"], h["wifi_ssid"], h["pet"]), ("run", WIFI, "Milo"))
        self.assertEqual(self.get("/api/state")[0], 200)
        self.sim_wifi(via_ap=False)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[0], 200)       # the old PIN still works

    def test_04_recovery_then_a_new_setup_replaces_wifi_and_pin(self):
        for _ in range(3):
            self.power_cycle()
        h = self.hello()
        self.assertEqual((h["mode"], h["clock_ok"]), ("setup", False))
        body = self.setup_body(ssid="VECINOS", password="vecinos123", pin="9753", pet="Luna", now=T0 + 7200)
        self.ok(self.http("POST", "/api/setup", body), 202)
        # A feed is scheduled and nobody has proved to be the owner yet: the wizard's time waits ...
        self.assertFalse(self.hello()["clock_ok"])
        self.advance(2)
        self.until("run mode", lambda: self.hello()["mode"] == "run")
        # ... until the feeder has joined the WiFi with the new credentials. Completing setup
        # is an owner act: the time is applied then, as old as it has become meanwhile.
        h = self.hello()
        self.assertTrue(h["clock_ok"])
        d = self.saved()
        self.assertEqual(d["notice"], "clock_reset")                   # scheduled feeds were paused meanwhile
        self.assertEqual((d["wifi"]["ssid"], d["pet"], d["sessions"]), ("VECINOS", "Luna", []))
        self.assertEqual(d["schedule"]["feeds"], [{"t": 480, "p": 2, "on": True}])     # the rest is kept
        self.assertEqual(self.get("/api/state")[0], 401)               # old sessions are gone
        self.sim_wifi(via_ap=False)
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[0], 401)
        tok = self.ok(self.http("POST", "/api/unlock", {"pin": "9753"}))["token"]
        s = self.ok(self.get("/api/state", token=tok))
        self.assertTrue(T0 + 7202 <= s["now"] <= T0 + 7215)            # the 2 s of waiting were added
        self.assertEqual(s["notice"], "clock_reset")
        self.advance(700)                                              # recovery is over: no idle restart
        self.tick("house")
        self.assertIsNone(self.proc.poll())


class Test6Fallback(SimCase):
    """The home WiFi disappears: fallback AP, retries, choosing the WiFi again."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def go_fallback(self):
        self.sim_wifi(link=False, via_ap=None)
        self.until("the link to drop", lambda: self.hello()["offline_s"] is not None)
        self.advance(120)
        return self.until("fallback", lambda: (lambda h: h if h["mode"] == "fallback" else None)(self.hello()))

    def test_01_link_drops_then_fallback_after_two_minutes(self):
        self.sim_wifi(via_ap=None)                                     # AP client whenever the AP is up
        self.advance(301)                                              # the setup AP is gone by now
        self.until("AP down", lambda: not self.hello()["via_ap"])
        self.assertEqual(self.http("GET", "/api/wifi/status")[0], 401)
        self.sim_wifi(link=False)
        h = self.until("the link to drop", lambda: (lambda h: h if h["offline_s"] is not None else None)(self.hello()))
        self.assertEqual((h["mode"], h["via_ap"]), ("run", False))
        self.advance(100)
        time.sleep(0.6)
        self.assertEqual(self.hello()["mode"], "run")                  # not yet
        self.advance(21)
        h = self.until("fallback", lambda: (lambda h: h if h["mode"] == "fallback" else None)(self.hello()))
        self.assertEqual((h["via_ap"], h["wifi_ssid"], h["pet"], h["authed"]), (True, WIFI, "Milo", False))
        self.assertTrue(120 <= h["offline_s"] <= 130)
        # what the "can't connect" screen may do without a PIN
        st = self.ok(self.http("GET", "/api/wifi/status"))
        self.assertEqual((st["ssid"], st["ip"]), (WIFI, None))
        self.assertIn(st["state"], ("failed", "not_found", "connecting"))
        self.assertEqual(self.ok(self.http("POST", "/api/time", {"now": T0, "tz": TZ, "tz_offset_min": OFF}))["applied"], False)
        self.assertEqual(self.http("POST", "/api/wifi/retry")[:2], (202, {}))
        # "go on trying, but not this second" (the page, after a PIN that was not for a WiFi re-pick)
        self.assertEqual(self.http("POST", "/api/wifi/retry", {"force": False})[:2], (202, {}))
        self.assertEqual(self.http("POST", "/api/wifi/retry", {"force": "no"})[:2], (400, {"error": "invalid", "field": "force"}))
        self.assertIs(self.hello()["armed"], bool([f for f in self.ok(self.get("/api/schedule"))["feeds"] if f["on"]]))
        for method, path in (("GET", "/api/state"), ("GET", "/api/wifi/scan"), ("POST", "/api/wifi/connect"),
                             ("POST", "/api/feed"), ("POST", "/api/wifi/reset")):
            self.assertEqual(self.http(method, path, {} if method == "POST" else None)[0], 401, path)
        self.assertEqual(self.http("GET", "/", headers={"Host": "example.com"})[0], 302)     # the portal is back
        self.assertEqual(self.get("/api/state")[0], 200)               # feeding goes on, the token still works

    def test_02_the_wifi_comes_back_by_itself(self):
        self.sim_wifi(link=True)
        self.advance(61)                                               # the next automatic attempt
        h = self.until("run mode", lambda: (lambda h: h if h["mode"] == "run" else None)(self.hello()))
        self.assertEqual((h["offline_s"], h["via_ap"]), (None, True))  # the AP stays for another 30 s
        self.assertEqual(self.ok(self.http("GET", "/api/wifi/status"))["state"], "connected")
        self.advance(31)
        self.until("AP down", lambda: not self.hello()["via_ap"])

    def test_03_repick_wrong_password_keeps_the_saved_network(self):
        self.go_fallback()
        ap_token = self.ok(self.http("POST", "/api/unlock", {"pin": PIN}))["token"]     # "Choose WiFi again" asks for the PIN
        self.assertEqual(self.saved()["sessions"], [self.token])       # an AP token is never stored
        nets = self.ok(self.http("GET", "/api/wifi/scan?fresh=1", token=ap_token))["networks"]
        self.assertIn("VECINOS", [n["ssid"] for n in nets])
        self.sim_wifi(link=True)                                       # the router is there, with a new name
        self.assertEqual(self.http("POST", "/api/wifi/connect", {"ssid": "VECINOS", "password": "x"}, ap_token)[:2],
                         (400, {"error": "invalid", "field": "password"}))
        self.ok(self.http("POST", "/api/wifi/connect", {"ssid": "VECINOS", "password": "wrong-password"}, ap_token), 202)
        st = self.until("wrong_password", lambda: (lambda s: s if s["state"] != "connecting" else None)(
            self.ok(self.http("GET", "/api/wifi/status"))))
        self.assertEqual((st["state"], st["ssid"]), ("wrong_password", "VECINOS"))
        h = self.hello()
        self.assertEqual((h["mode"], h["wifi_ssid"]), ("fallback", WIFI))
        self.assertEqual(h["connect"], {"state": "wrong_password", "ssid": "VECINOS", "ip": None})
        self.assertEqual(self.saved()["wifi"]["ssid"], WIFI)
        type(self).ap_token = ap_token

    def test_04_repick_with_the_right_password(self):
        self.ok(self.http("POST", "/api/wifi/connect", {"ssid": "VECINOS", "password": "vecinos123"}, self.ap_token), 202)
        self.advance(2)
        h = self.until("run mode", lambda: (lambda h: h if h["mode"] == "run" else None)(self.hello()))
        self.assertEqual((h["wifi_ssid"], h["offline_s"]), ("VECINOS", None))
        self.assertEqual(h["connect"], {"state": "connected", "ssid": "VECINOS", "ip": "192.168.1.223"})
        self.assertEqual(self.saved()["wifi"], {"ssid": "VECINOS", "password": "vecinos123"})
        self.assertEqual(self.ok(self.get("/api/settings"))["wifi"],
                         {"ssid": "VECINOS", "ip": "192.168.1.223", "host": "petfeeder.local"})
        self.advance(301)                                              # Done screen time is over
        self.until("AP down", lambda: not self.hello()["via_ap"])
        self.assertEqual(self.http("GET", "/api/state", token=self.ap_token)[0], 401)
        self.assertEqual(self.get("/api/state")[0], 200)


class Test7LogAndSettings(SimCase):
    """Log paging and the settings screens."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def test_01_log_paging(self):
        self.assertEqual(self.ok(self.get("/api/log")), {"entries": [], "more": False})
        minute = (self.state()["now"] + OFF * 60) % 86400 // 60
        feeds = [{"t": (minute + 10 + i) % 1440, "p": 1 + i % 5, "on": True} for i in range(6)]
        self.ok(self.put("/api/schedule", {"on": True, "feeds": feeds}))
        for n in (6, 12):                                              # each lost day leaves 6 missed rows
            self.advance(86400)
            self.until("missed rows", lambda: len(self.log_rows()) == n)
        page = self.ok(self.get("/api/log?limit=5"))
        self.assertEqual(([e["seq"] for e in page["entries"]], page["more"]), ([12, 11, 10, 9, 8], True))
        self.assertEqual(sorted(page["entries"][0]), ["off", "req", "seq", "src", "st", "ts", "why", "x10"])
        self.assertTrue(all((e["st"], e["why"], e["src"], e["x10"], e["off"]) == (2, 0, 1, 0, OFF) for e in page["entries"]))
        page = self.ok(self.get("/api/log?limit=5&before=8"))
        self.assertEqual(([e["seq"] for e in page["entries"]], page["more"]), ([7, 6, 5, 4, 3], True))
        page = self.ok(self.get("/api/log?before=3&limit=50"))
        self.assertEqual(([e["seq"] for e in page["entries"]], page["more"]), ([2, 1], False))
        ts = [e["ts"] for e in self.ok(self.get("/api/log"))["entries"]]
        self.assertEqual(ts, sorted(ts, reverse=True))
        for query, field in (("limit=51", "limit"), ("limit=0", "limit"), ("limit=x", "limit"), ("before=0", "before"),
                             ("before=abc", "before")):
            self.assertEqual(self.get("/api/log?" + query)[:2], (400, {"error": "invalid", "field": field}))
        self.assertEqual(self.state()["today"], [])                    # those were all before today
        self.advance(1200)                                             # past today's six feed times
        self.until("today's missed rows", lambda: len(self.log_rows()) == 18)
        today = self.state()["today"]
        self.assertEqual([r["seq"] for r in today], [13, 14, 15, 16, 17, 18])       # only today's rows on Home
        self.assertEqual(self.motor()["back"], 0)                      # a missed feed is never given late

    def test_02_settings_shape_and_update(self):
        s = self.ok(self.get("/api/settings"))
        self.assertEqual(sorted(s), ["clock", "id", "motor", "pet", "portion_size", "sec_per_size", "tz",
                                     "tz_offset_min", "version", "wifi"])
        self.assertEqual((s["pet"], s["tz"], s["tz_offset_min"], s["portion_size"]), ("Milo", TZ, OFF, 8))
        self.assertEqual(s["motor"], {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
                                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30})
        self.assertEqual(s["wifi"], {"ssid": WIFI, "ip": "192.168.1.223", "host": "petfeeder.local"})
        self.assertAlmostEqual(s["sec_per_size"], 1.792, places=3)     # 1024 half-steps x (1600 + 150) us
        s = self.ok(self.put("/api/settings", {"pet": " Luna ", "portion_size": 3, "tz": "Europe/Madrid",
                                               "tz_offset_min": 120, "motor": {"reverse": True, "antijam_on": True}}))
        self.assertEqual((s["pet"], s["portion_size"], s["tz"], s["tz_offset_min"]), ("Luna", 3, "Europe/Madrid", 120))
        self.assertEqual((s["motor"]["reverse"], s["motor"]["antijam_on"], s["motor"]["step_delay_us"]), (True, True, 1600))
        self.assertGreater(s["sec_per_size"], 1.792)                   # the wiggle takes time
        self.assertEqual(self.ok(self.get("/api/settings")), s)
        d = self.saved()
        self.assertEqual((d["pet"], d["portion_size"], d["tz_offset_min"]), ("Luna", 3, 120))
        self.assertEqual((self.hello()["pet"], self.state()["off"]), ("Luna", 120))
        self.tick()                                                    # the zone change fires nothing old
        self.assertEqual(len(self.log_rows()), 18)

    def test_03_settings_validation(self):
        before = self.ok(self.get("/api/settings"))
        bad = (({"pet": ""}, "pet"), ({"pet": "x" * 25}, "pet"), ({"portion_size": 0}, "portion_size"),
               ({"portion_size": 21}, "portion_size"), ({"portion_size": "8"}, "portion_size"),
               ({"tz_offset_min": -721}, "tz_offset_min"), ({"tz": 3}, "tz"), ({"hw": {"in1": 2}}, "hw"),
               ({"wifi": {"ssid": "x", "password": ""}}, "wifi"), ({"pin_hash": "00"}, "pin_hash"),
               ({"motor": {"step_delay_us": 899}}, "step_delay_us"), ({"motor": {"step_delay_us": 5001}}, "step_delay_us"),
               ({"motor": {"antijam_back_deg": 60}}, "antijam_back_deg"), ({"motor": {"cooldown_s": 601}}, "cooldown_s"),
               ({"motor": {"watchdog_s": 0}}, "watchdog_s"), ({"motor": 5}, "motor"),
               ({"pet": "Nube", "motor": {"reverse": "yes"}}, "reverse"))
        for body, field in bad:
            self.assertEqual(self.put("/api/settings", body)[:2], (400, {"error": "invalid", "field": field}))
        self.assertEqual(self.http("PUT", "/api/settings", b"[1]", self.token)[1], {"error": "invalid", "field": "body"})
        self.assertEqual(self.ok(self.get("/api/settings")), before)   # all or nothing
        self.assertEqual(self.http("PUT", "/api/settings", {"pet": "Nube"})[0], 401)

    def test_04_feed_uses_the_new_settings_and_restore(self):
        self.ok(self.post("/api/feed", {"portions": 1}), 202)
        self.until("the feed", lambda: self.state()["feed"]["state"] != "feeding")
        m = self.motor()
        self.assertEqual(m["fwd"] - m["back"], 3 * 1024)               # size 3, reversed, wiggles cancel out
        self.assertGreater(m["back"], 0)                               # the anti-jam back-offs
        s = self.ok(self.post("/api/settings/restore-motor"))
        self.assertEqual(s["motor"], {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
                                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30})
        self.assertEqual((s["portion_size"], s["pet"]), (3, "Luna"))
        self.assertEqual(self.saved()["motor"]["reverse"], False)


class Test8AccessReset(SimCase):
    """Settings > Reset WiFi: forget WiFi and PIN, keep the pet's data, restart into setup."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def test_01_reset_then_setup_mode_with_the_pet_kept(self):
        feeds = [{"t": 420, "p": 2, "on": True}]
        self.ok(self.put("/api/schedule", {"on": True, "feeds": feeds}))
        self.ok(self.put("/api/settings", {"portion_size": 11}))
        self.ok(self.post("/api/feed", {"portions": 1}), 202)
        self.until("the feed", lambda: self.state()["feed"]["state"] != "feeding")
        self.assertEqual(self.http("POST", "/api/wifi/reset")[0], 401)
        t = time.time()
        self.assertEqual(self.post("/api/wifi/reset")[:2], (200, {}))  # the answer comes first
        self.assertTrue(self.saved()["pin_hash"])
        self.assertEqual(self.wait_exit(), 75)                         # ... the restart about 1 s later
        self.assertTrue(0.5 <= time.time() - t <= 3.0)
        d = self.saved()
        self.assertEqual((d["wifi"], d["pin_salt"], d["pin_hash"], d["sessions"]), ({"ssid": "", "password": ""}, "", "", []))
        self.assertEqual((d["pet"], d["tz"], d["portion_size"], d["schedule"]["feeds"]), ("Milo", TZ, 11, feeds))
        self.assertFalse(os.path.exists(os.path.join(self.data, "settings.json.tmp")))
        self.start()                                                   # soft restart, the clock survives
        h = self.hello()
        self.assertEqual((h["mode"], h["pet"], h["wifi_ssid"], h["clock_ok"], h["authed"]), ("setup", "Milo", "", True, False))
        self.assertEqual(self.get("/api/state")[0], 401)               # the old token is gone
        self.assertEqual(self.http("POST", "/api/unlock", {"pin": PIN})[0], 409)
        # the wizard again: the log and the schedule are still there afterwards
        self.ok(self.http("POST", "/api/setup", self.setup_body(pin="1357", now=T0 + 999999)), 202)
        self.advance(2)
        self.until("run mode", lambda: self.hello()["mode"] == "run")
        self.sim_wifi(via_ap=False)
        type(self).token = self.ok(self.http("POST", "/api/unlock", {"pin": "1357"}))["token"]
        self.assertEqual(len(self.log_rows()), 1)
        self.assertEqual(self.ok(self.get("/api/schedule"))["feeds"], feeds)
        self.assertTrue(abs(self.state()["now"] - T0) < 120)           # a known clock is not replaced by setup


class Test9MidFeed(SimCase):
    """A slow motor, so things can happen in the middle of a feed: a reset, and Stop while
    a scheduled feed is waiting behind a manual one."""
    MOTOR_SPEED = "2"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def feeding(self, source, pct=1):
        return self.until("the feed to be under way", lambda: (lambda s: s if s["feed"]["state"] == "feeding"
                          and s["feed"]["source"] == source and s["feed"]["pct"] >= pct else None)(self.state()), timeout=15)

    def test_01_reset_in_the_middle_of_a_scheduled_feed_does_not_feed_again(self):
        # The top safety rule end to end (real Scheduler + Feeder + FeedLog + alive.bin across
        # a killed process): an occurrence that was started is never started again.
        now = self.state()["now"]
        local = now + OFF * 60
        t = (local % 86400 // 60 + 1) % 1440
        occ = now + 60 - local % 60
        self.ok(self.put("/api/schedule", {"on": True, "feeds": [{"t": t, "p": 5, "on": True}]}))
        self.advance(occ - now - 1)
        s = self.feeding(1, pct=10)                                    # 5 portions take about 33 s here
        self.assertEqual((s["feed"]["sched_ts"], s["feed"]["portions"]), (occ, 5))
        self.assertTrue(0 < self.motor()["back"] < 5 * 8192)
        self.kill()                                                    # reset in the middle of the feed
        self.start("--reset-cause", "wdt")                             # the clock survives: still inside the 120 s grace
        self.tick(n=2)
        s = self.state()
        self.assertTrue(s["clock_ok"])
        self.assertTrue(occ <= s["now"] <= occ + 110)                  # only alive.bin keeps the feed from starting again
        self.assertEqual(s["feed"]["state"], "idle")
        row = {"seq": 1, "ts": occ, "off": OFF, "req": 5, "src": 1, "st": 3}         # the honest write-ahead row
        self.assertEqual([{k: r[k] for k in row} for r in s["today"]], [row])
        self.assertTrue(s["today"][0]["x10"] < 50)
        self.assertEqual(self.motor(), {"fwd": 0, "back": 0, "released": True})      # this boot has not moved the motor
        self.advance(100)                                              # to the end of the grace and past it
        self.tick(n=2)
        self.advance(60)
        self.tick(n=2)
        self.assertEqual([(r["seq"], r["st"]) for r in self.log_rows()], [(1, 3)])   # no second feed, no "missed" row either
        self.assertEqual(self.motor()["back"], 0)
        # ... and the schedule is not stuck: the next day's occurrence fires
        self.advance(occ + 86400 - self.state()["now"] - 1)
        s = self.feeding(1)
        self.assertEqual(s["feed"]["sched_ts"], occ + 86400)
        rows = self.log_rows()
        self.assertEqual([(r["seq"], r["ts"], r["src"]) for r in rows], [(2, occ + 86400, 1), (1, occ, 1)])
        self.assertGreater(self.motor()["back"], 0)
        self.assertEqual(self.post("/api/stop")[:2], (200, {}))
        self.until("the feed to end", lambda: self.state()["feed"]["state"] != "feeding")

    def test_02_stop_also_cancels_the_scheduled_feed_that_was_waiting(self):
        self.advance(31)                                               # the pause after the feed above
        self.until("idle", lambda: self.state()["feed"]["state"] == "idle")
        before = len(self.log_rows())
        now = self.state()["now"]
        local = now + OFF * 60
        t = (local % 86400 // 60 + 1) % 1440
        occ = now + 60 - local % 60
        self.ok(self.put("/api/schedule", {"on": True, "feeds": [{"t": t, "p": 2, "on": True}]}))
        self.ok(self.post("/api/feed", {"portions": 5}), 202)          # by hand: the feeder is busy for a while
        self.feeding(0)
        self.advance(occ - self.state()["now"] + 1)                    # the scheduled time comes while it runs
        self.tick(n=2)
        s = self.state()
        self.assertEqual((s["feed"]["state"], s["feed"]["source"]), ("feeding", 0))
        self.assertEqual(len(self.log_rows()), before + 1)             # queued, nothing logged for it yet
        self.assertEqual(self.post("/api/stop")[:2], (200, {}))
        rows = self.until("both rows", lambda: (lambda r: r if len(r) == before + 2 and r[1]["st"] != 3 else None)(self.log_rows()))
        # the queued feed is logged as missed, with the reason: 1 = Stop was pressed
        self.assertEqual(rows[0], {"seq": before + 2, "ts": occ, "off": OFF, "req": 2, "x10": 0, "src": 1, "st": 2, "why": 1})
        self.assertEqual((rows[1]["src"], rows[1]["st"], rows[1]["req"]), (0, 1, 5))
        self.assertNotIn("why", rows[1])
        self.assertEqual(self.state()["today"][-1], rows[0])           # Home gets the same row
        back = self.motor()["back"]
        self.tick(n=2)                                                 # and nothing starts right after the Stop
        s = self.state()
        self.assertEqual((s["feed"]["state"], s["feed"]["source"]), ("cooldown", 0))
        self.assertEqual((len(self.log_rows()), self.motor()["back"]), (before + 2, back))
        self.kill()                                                    # a reset must not bring the cancelled feed back
        self.start("--reset-cause", "wdt")
        self.tick(n=2)
        self.assertEqual((len(self.log_rows()), self.motor()["back"]), (before + 2, 0))


class Test10PowerCutOffline(SimCase):
    """After a power cut without internet nobody but the owner may set the clock while
    feeds are scheduled: whoever sets it decides when they fire."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provision()

    def test_01_fallback_takes_the_time_only_with_the_pin(self):
        now = self.state()["now"]
        local = now + OFF * 60
        t = (local % 86400 // 60 + 30) % 1440
        occ = now + 1800 - local % 60
        self.ok(self.put("/api/schedule", {"on": True, "feeds": [{"t": t, "p": 2, "on": True}]}))
        self.kill()                                                    # power cut ...
        self.start("--reset-cause", "power", "--rtc-lost")
        self.sim_wifi(link=False, via_ap=None)                         # ... and the router is not back
        self.until("the link to drop", lambda: self.hello()["offline_s"] is not None)
        self.advance(121)
        h = self.until("fallback", lambda: (lambda h: h if h["mode"] == "fallback" else None)(self.hello()))
        self.assertEqual((h["clock_ok"], h["authed"], h["via_ap"]), (False, False, True))
        before = self.saved_bytes()
        # Anybody can join the open network. A time just before the feed would fire it now,
        # and the offset would move every feed time: neither is taken without a session.
        early = {"now": occ - 3, "tz": TZ, "tz_offset_min": OFF + 60}
        self.assertEqual(self.ok(self.http("POST", "/api/time", early)), {"clock_ok": False, "applied": False})
        self.tick(n=2)
        self.assertFalse(self.hello()["clock_ok"])
        self.assertEqual(self.saved_bytes(), before)
        self.assertEqual(self.motor()["back"], 0)
        # The owner enters the PIN on the feeder's network; the page then sends the time again.
        ap_token = self.ok(self.http("POST", "/api/unlock", {"pin": PIN}))["token"]
        self.assertEqual(self.ok(self.http("GET", "/api/state", token=ap_token))["today"], [])
        good = {"now": now + 300, "tz": TZ, "tz_offset_min": OFF}
        self.assertEqual(self.ok(self.http("POST", "/api/time", good, ap_token)), {"clock_ok": True, "applied": True})
        s = self.ok(self.http("GET", "/api/state", token=ap_token))
        self.assertEqual((s["clock_ok"], s["off"], s["notice"], s["today"]), (True, OFF, "clock_reset", []))
        self.assertTrue(now + 300 <= s["now"] <= now + 310)
        self.tick(n=2)
        self.assertEqual((self.log_rows(), self.motor()["back"]), ([], 0))      # nothing was due, nothing was missed
        # and the schedule runs again, offline: the feed fires at its time
        self.advance(occ - s["now"] - 3)
        row = self.until("the scheduled feed", lambda: (self.log_rows() or [None])[0], timeout=10)
        self.assertEqual((row["ts"], row["src"], row["req"]), (occ, 1, 2))
        self.until("the feed to end", lambda: self.state()["feed"]["state"] != "feeding")
        self.assertEqual((self.log_rows()[0]["st"], self.motor()["back"]), (0, 2 * 8192))


class Test0Harness(unittest.TestCase):
    """The harness itself: a class whose setup fails must not leave a simulator or a data
    dir behind, and a port that already answers is refused."""

    def test_failed_class_setup_is_cleaned_up_and_a_busy_port_is_refused(self):
        seen = {}

        class Failing(SimCase):
            @classmethod
            def setUpClass(cls):
                super().setUpClass()
                cls.start("--reset-cause", "power", "--rtc-lost")
                seen.update(proc=cls.proc, tmp=cls.tmp, port=cls.port)
                # A second class on the same port (what a stale simulator used to cause):
                # refused, instead of running its tests against this simulator.
                other = type("Other", (SimCase,), {})
                SimCase.setUpClass.__func__(other)
                other.port = cls.port
                try:
                    other.start("--reset-cause", "power", "--rtc-lost")
                    seen["second"] = "started"
                except AssertionError as e:
                    seen["second"] = str(e)
                finally:
                    seen["other_tmp"] = other.tmp
                    other.doClassCleanups()
                raise RuntimeError("stands for: provision() timed out on a loaded machine")

            def test_x(self):
                seen["ran"] = True

        with open(os.devnull, "w") as null:
            res = unittest.TextTestRunner(stream=null, verbosity=0).run(
                unittest.defaultTestLoader.loadTestsFromTestCase(Failing))
        self.assertEqual((len(res.errors), res.testsRun, "ran" in seen), (1, 0, False))
        self.assertIn("already answers", seen["second"])
        self.assertIsNotNone(seen["proc"].poll())                      # the simulator was killed
        self.assertFalse(port_answers(seen["port"]))
        self.assertFalse(os.path.exists(seen["tmp"]))                  # and its data dir removed
        self.assertFalse(os.path.exists(seen["other_tmp"]))


if __name__ == "__main__":
    os.chdir(ROOT)
    unittest.main(verbosity=2)
