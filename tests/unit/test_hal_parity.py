# The ESP32 HAL cannot run on the unix port (it imports machine / network and uses
# @micropython.native), so it is checked two ways without the board:
#   1. parity: both HAL sources are read as text and compared (names, parameters, constants),
#      and every `hal.<name>` the firmware uses must exist in the ESP32 HAL;
#   2. behaviour: the hal_esp32.py source is executed with the native decorator stripped and
#      fake `time`, `machine` and `network` modules, so every ESP32 mapping note of SPEC
#      section 3 is exercised with a scripted driver and a movable clock.
import gc
import os
import sys
import time
import unittest

import micropython

SIM = "sim/hal_sim.py"
ESP = "micropython/petfeeder/hal_esp32.py"
SPEC = "docs/firmware/SPEC.md"
FW_DIR = "micropython/petfeeder"
SIM_ONLY = ("advance", "real_now")      # simulator test hooks, not part of the contract
IDENT = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"


def read(path):
    gc.collect()                    # the suite runs in a 400 KB heap: make room first
    with open(path) as f:
        return f.read()


def lines(path):
    """The lines of a file, one at a time (never the whole file in RAM)."""
    with open(path) as f:
        for line in f:
            yield line.rstrip("\n")


def hal_class(path):
    """(methods {name: "a, b=1"}, attributes set) of `class HAL` in a source file."""
    methods, attrs, inside, pending = {}, set(), False, None
    for line in lines(path):
        if line.startswith("class "):
            inside = line.startswith("class HAL")
            continue
        if not inside:
            continue
        if pending is not None:
            pending += " " + line.strip()
        elif line.startswith("    def "):
            pending = line.strip()
        elif line.startswith("    ") and line[4:5] in IDENT and "=" in line:
            attrs.add(line.split("=")[0].strip())            # class-level constant
        elif line.strip().startswith("self.") and "=" in line:
            name = line.strip()[5:].split("=")[0].strip()
            if name and all(c in IDENT for c in name):
                attrs.add(name)
        if pending is not None and pending.endswith(":"):
            name = pending[4:pending.index("(")]
            params = pending[pending.index("(") + 1:pending.rindex(")")]
            params = [p.strip() for p in params.split(",")][1:]   # drop self
            methods[name] = ", ".join(params)
            pending = None
    return methods, attrs


def hal_uses(source_lines):
    """Names used as `hal.<name>` / `_hal.<name>` in firmware source (comments ignored)."""
    out = set()
    for line in source_lines:
        line = line.split("#")[0]
        i = line.find("hal.")
        while i >= 0:
            j = i
            while j > 0 and line[j - 1] in IDENT:
                j -= 1
            k = i + 4
            while k < len(line) and line[k] in IDENT:
                k += 1
            if line[j:i + 3] in ("hal", "_hal") and k > i + 4:
                out.add(line[i + 4:k])
            i = line.find("hal.", i + 4)
    return out


class HalParityTest(unittest.TestCase):
    def setUp(self):
        self.sim_m, self.sim_a = hal_class(SIM)
        self.esp_m, self.esp_a = hal_class(ESP)

    def public(self, names):
        return sorted(n for n in names if not n.startswith("_") and n not in SIM_ONLY)

    def test_parser_sees_the_reference_hal(self):
        self.assertEqual(self.sim_m["step_burst"], "direction, count, delay_us")
        self.assertEqual(self.sim_m["udp_socket"], "server=False")
        self.assertEqual(self.sim_m["device_id"], "")
        self.assertIn("UI_PATH", self.sim_a)
        self.assertGreater(len(self.public(self.sim_m)), 30)

    def test_every_sim_method_exists_with_the_same_parameters(self):
        for name in self.public(self.sim_m):
            self.assertIn(name, self.esp_m, "hal_esp32.HAL lacks %s()" % name)
            self.assertEqual(self.esp_m[name], self.sim_m[name], "parameters of %s()" % name)

    def test_esp32_has_no_public_method_the_simulator_lacks(self):
        for name in self.public(self.esp_m):
            self.assertIn(name, self.sim_m, "%s() exists only on the ESP32" % name)

    def test_contract_attributes(self):
        # Firmware-facing attributes are the upper-case ones; the simulator's lower-case
        # fields are its fake radio / fake motor state.
        want = [a for a in self.public(self.sim_a) if a.upper() == a]
        self.assertEqual(want, ["DNS_PORT", "HTTP_PORT", "IS_SIM", "UI_PATH"])
        for a in want:
            self.assertIn(a, self.esp_a)
        self.assertEqual(self.public(self.esp_a), want, "public state on the ESP32 HAL")

    def test_spec_section_3_names_exist_in_both(self):
        block, inside = [], False
        for line in lines(SPEC):
            if line.startswith("## 3. HAL interface"):
                inside = True
            elif line.startswith("Clock rule for everything"):
                break
            elif inside and "hal." in line:
                block.append(line)
        names = hal_uses(block)
        self.assertGreater(len(names), 30)
        for n in sorted(names):
            for known, where in ((self.sim_m, SIM), (self.esp_m, ESP)):
                self.assertTrue(n in known or n.upper() == n, "%s missing in %s" % (n, where))

    def test_firmware_only_uses_what_the_esp32_hal_offers(self):
        files = [FW_DIR + "/" + f for f in os.listdir(FW_DIR) if f.endswith(".py")]
        files.append("micropython/main.py")
        allowed = set(self.public(self.esp_m)) | set(self.public(self.esp_a))
        for path in sorted(files):
            if path == ESP:
                continue
            for name in sorted(hal_uses(lines(path))):
                self.assertIn(name, allowed, "%s uses hal.%s" % (path, name))

    def test_only_the_hal_imports_hardware_modules(self):
        for f in sorted(os.listdir(FW_DIR)) + ["../main.py"]:
            if not f.endswith(".py") or f == "hal_esp32.py":
                continue
            for line in lines(FW_DIR + "/" + f):
                words = line.split("#")[0].replace(",", " ").split()
                if words and words[0] in ("import", "from"):
                    for banned in ("machine", "network", "esp32", "time", "utime"):
                        self.assertNotIn(banned, words[1:2] if words[0] == "from" else words[1:],
                                         "%s: %s" % (f, line.strip()))


# ---- fakes for the behavioural half ---------------------------------------------------

LOG = []            # (what, args...) in call order, shared by all fakes


class FakeTime:
    def __init__(self):
        self.reset()

    def reset(self):
        self.secs = 850000000       # seconds since 2000, like the ESP32 port
        self.ms = 5000
        self.snap = None            # callable run on every sleep_us (captures the coils)

    def gmtime(self, secs=0):
        return time.gmtime(secs + 946684800)[:8]

    def time(self):
        return self.secs

    def ticks_ms(self):
        return self.ms

    def ticks_diff(self, a, b):
        return a - b

    def sleep_ms(self, ms):
        LOG.append(("sleep_ms", ms))

    def sleep_us(self, us):
        if self.snap:
            self.snap(us)


class FakePin:
    OUT = 1

    def __init__(self, n, mode=None, value=None):
        self.n = n
        self.v = value
        LOG.append(("pin", n, mode, value))

    def __call__(self, v):
        self.v = v


class FakeTimer:
    PERIODIC = 1

    def __init__(self, n):
        LOG.append(("timer", n))

    def init(self, period=0, mode=0, callback=None):
        self.callback = callback
        LOG.append(("timer.init", period, mode))

    def deinit(self):
        LOG.append(("timer.deinit",))


class FakeWDT:
    def __init__(self, timeout=0):
        LOG.append(("wdt", timeout))

    def feed(self):
        LOG.append(("wdt.feed",))


class FakeRTC:
    def datetime(self, t):
        LOG.append(("rtc", t))


class FakeMachine:
    PWRON_RESET, HARD_RESET, WDT_RESET, DEEPSLEEP_RESET, SOFT_RESET = 1, 2, 3, 4, 5
    Pin, Timer, WDT, RTC = FakePin, FakeTimer, FakeWDT, FakeRTC
    cause = 1

    def reset_cause(self):
        return self.cause

    def reset(self):
        LOG.append(("reset",))

    def unique_id(self):
        return b"\x24\x6f\x28\xaa\xbb\xcc"


class FakeWLAN:
    PM_NONE = 0
    drv = None                       # the FakeNetwork that owns the scripted driver state

    def __init__(self, if_id):
        self.if_id = if_id
        LOG.append(("wlan", if_id))

    def active(self, on=None):
        LOG.append(("active", self.if_id, on))

    def config(self, *args, **kw):
        if args:
            return b"\x24\x6f\x28\x01\x3f\x2a"
        LOG.append(("config", self.if_id, sorted(kw.items())))

    def disconnect(self):
        LOG.append(("disconnect",))
        if self.drv.fail_disconnect:
            raise OSError("Wifi Not Started")

    def connect(self, ssid, key):
        LOG.append(("connect", ssid, key))
        if self.drv.fail_connect:
            raise OSError("Wifi Internal Error")

    def status(self):
        return self.drv.code

    def isconnected(self):
        return self.drv.up

    def ifconfig(self):
        return ("192.168.1.223", "255.255.255.0", "192.168.1.1", self.drv.if_dns)

    def scan(self):
        LOG.append(("scan",))
        if self.drv.scan is None:
            raise OSError("Wifi Internal State Error")
        return self.drv.scan


class FakeNetwork:
    STA_IF, AP_IF, AUTH_OPEN = 0, 1, 0
    STAT_IDLE, STAT_CONNECTING, STAT_GOT_IP = 1000, 1001, 1010
    WLAN = FakeWLAN

    def __init__(self):
        FakeWLAN.drv = self
        self.reset()

    def reset(self):
        self.code = 1000
        self.up = False
        self.fail_connect = False
        self.fail_disconnect = False
        self.scan = []
        self.dns = "192.168.1.1"     # None = ipconfig() not available
        self.if_dns = "192.168.1.254"

    def hostname(self, name):
        LOG.append(("hostname", name))

    def ipconfig(self, key):
        if self.dns is None:
            raise ValueError("unexpected key")
        return self.dns


class Env:
    """hal_esp32.py loaded once against the fakes; fresh() gives a new HAL on clean fakes."""
    one = None

    def __init__(self):
        self.time, self.machine, self.network = FakeTime(), FakeMachine(), FakeNetwork()
        fakes = {"time": self.time, "machine": self.machine, "network": self.network}
        saved = {}
        for name in fakes:
            saved[name] = sys.modules.get(name)
            sys.modules[name] = fakes[name]
        try:
            self.ns = {"__name__": "hal_esp32_under_test"}
            exec("".join(ln + "\n" for ln in lines(ESP) if ln.strip() != "@micropython.native"), self.ns)
        finally:
            for name in saved:
                if saved[name] is None:
                    del sys.modules[name]
                else:
                    sys.modules[name] = saved[name]

    def fresh(self):
        self.time.reset()
        self.network.reset()
        self.machine.cause = 1
        del LOG[:]
        return self.ns["HAL"]()


def env():
    if Env.one is None:
        Env.one = Env()
    return Env.one


def logged(what):
    return [e for e in LOG if e[0] == what]


class HalEsp32Test(unittest.TestCase):
    def setUp(self):
        self.env = env()
        self.hal = self.env.fresh()
        self.t = self.env.time
        self.net = self.env.network

    # -- platform / time ----------------------------------------------------
    def test_constants_and_cheap_constructor(self):
        hal = self.hal
        self.assertEqual((hal.IS_SIM, hal.HTTP_PORT, hal.DNS_PORT), (False, 80, 53))
        self.assertEqual(hal.UI_PATH, "/www/index.html.gz")
        self.assertEqual(hal.path("settings.json"), "/settings.json")
        self.assertEqual(LOG, [], "the constructor must not touch radio, pins or timers")
        self.assertEqual(hal.local_hosts(), [])
        self.assertEqual(hal.ap_ip(), "192.168.4.1")
        self.assertEqual(len(hal.random_bytes(8)), 8)
        self.assertGreater(hal.free_mem(), 0)

    def test_device_id_is_four_upper_hex_from_the_sta_mac(self):
        self.assertEqual(self.hal.device_id(), "3F2A")
        self.assertEqual(logged("wlan"), [("wlan", 0)])
        self.assertEqual(logged("active"), [], "reading the MAC must not start the radio")

    def test_reset_cause_mapping(self):
        m = self.env.machine
        for cause, want in ((m.PWRON_RESET, "power"), (m.SOFT_RESET, "soft"), (m.WDT_RESET, "wdt"),
                            (m.HARD_RESET, "other"), (m.DEEPSLEEP_RESET, "other"), (0, "other")):
            m.cause = cause
            self.assertEqual(self.hal.reset_cause(), want)
        self.hal.reboot()
        self.assertEqual(LOG, [("reset",)])

    def test_now_adds_the_2000_epoch_offset(self):
        self.assertEqual(self.env.ns["_EPOCH"], 946684800)
        self.t.secs = 0
        self.assertEqual(self.hal.now(), 946684800)
        self.t.secs = 850000000
        self.assertEqual(self.hal.now(), 1796684800)

    def test_set_time_writes_the_rtc_tuple_in_rtc_order(self):
        self.hal.set_time(1796313600)                     # 2026-12-03 16:00:00 UTC, a Thursday
        self.assertEqual(LOG, [("rtc", (2026, 12, 3, 3, 16, 0, 0, 0))])
        del LOG[:]
        self.hal.set_time(1798761599)                     # 2026-12-31 23:59:59 UTC
        self.assertEqual(LOG[0][1][:3] + LOG[0][1][4:], (2026, 12, 31, 23, 59, 59, 0))

    def test_ticks_and_sleep_go_through_time(self):
        self.t.ms = 777
        self.assertEqual(self.hal.ticks_ms(), 777)
        self.assertEqual(self.hal.ticks_diff(900, 777), 123)
        self.hal.sleep_ms(20)
        self.assertEqual(LOG, [("sleep_ms", 20)])

    # -- stepper ------------------------------------------------------------
    def coil_trace(self):
        trace = []
        coils = self.hal._coils
        self.t.snap = lambda us: trace.append((coils[0].v, coils[1].v, coils[2].v, coils[3].v, us))
        return trace

    def test_step_burst_walks_the_half_step_table(self):
        hal = self.hal
        hal.stepper_init(19, 21, 22, 23)
        self.assertEqual([e[1:] for e in logged("pin")], [(19, 1, 0), (21, 1, 0), (22, 1, 0), (23, 1, 0)])
        table = [(1, 0, 0, 0), (1, 1, 0, 0), (0, 1, 0, 0), (0, 1, 1, 0),      # the old motor.py _SEQ
                 (0, 0, 1, 0), (0, 0, 1, 1), (0, 0, 0, 1), (1, 0, 0, 1)]
        trace = self.coil_trace()
        hal.step_burst(1, 8, 1200)
        self.assertEqual([s[:4] for s in trace], table[1:] + table[:1])
        self.assertEqual([s[4] for s in trace], [1200] * 8)
        del trace[:]
        hal.step_burst(-1, 3, 900)                        # backwards, continuing from the same phase
        self.assertEqual([s[:4] for s in trace], [table[7], table[6], table[5]])
        del trace[:]
        hal.step_burst(1, 2, 900)                         # phase is kept across bursts
        self.assertEqual([s[:4] for s in trace], [table[6], table[7]])
        hal.stepper_release()
        self.assertEqual([p.v for p in hal._coils], [0, 0, 0, 0])

    def test_stepper_calls_before_init_are_harmless(self):
        self.hal.step_burst(1, 8, 1200)
        self.hal.stepper_release()
        self.assertEqual(LOG, [])

    # -- led / watchdog -----------------------------------------------------
    def test_led_patterns(self):
        level = self.env.ns["_led_level"]

        def wave(code, ticks):
            return "".join(str(level(code, c)) for c in range(1, ticks + 1))
        self.assertEqual(wave(3, 8), "11111111")                      # FEEDING solid
        self.assertEqual(wave(5, 8), "11111111")                      # ACK solid
        self.assertEqual(wave(1, 8), "01100110")                      # CONNECTING: 200 ms period
        self.assertEqual(wave(4, 8), "10101010")                      # ERROR: 100 ms period
        ready = wave(2, 120)                                          # READY: 100 ms every 3 s
        self.assertEqual((ready.count("1"), ready[58:62], ready[118:120]), (4, "0110", "01"))
        setup = wave(0, 80)                                           # SETUP: double blink / 2 s
        self.assertEqual(setup[:40], setup[40:])
        self.assertEqual(setup[:12], "110001110000")
        self.assertEqual(setup.count("1"), 12)
        self.assertEqual(wave(9, 4), "0000")

    def test_led_timer_drives_the_pin_without_allocating(self):
        hal = self.hal
        hal.led_pattern(3)                                # before led_init: must not fail
        hal.led_init(5)
        self.assertEqual(LOG, [("pin", 5, 1, 0), ("timer", 0), ("timer.init", 50, 1)])
        cb = hal._led_timer.callback
        micropython.heap_lock()
        try:
            cb(None)
            on = hal._led.v
            hal.led_pattern(4)
            cb(None)
            cb(None)
        finally:
            micropython.heap_unlock()
        self.assertEqual((on, hal._led.v), (1, 0))
        hal.led_init(5)                                   # a restarted task re-inits cleanly
        self.assertEqual(len(logged("timer.deinit")), 1)

    def test_watchdog(self):
        hal = self.hal
        hal.wdt_feed()                                    # not started: no-op
        hal.wdt_start(0)                                  # watchdog_s = 0 never arms it
        self.assertEqual(LOG, [])
        hal.wdt_start(60000)
        hal.wdt_feed()
        self.assertEqual(LOG, [("wdt", 60000), ("wdt.feed",)])

    # -- wifi ---------------------------------------------------------------
    def test_wifi_init_order(self):
        self.hal.wifi_init("petfeeder")
        self.assertEqual(LOG[:4], [("hostname", "petfeeder"), ("wlan", 0), ("active", 0, True),
                                   ("config", 0, [("pm", 0), ("reconnects", 0)])])
        # the radio survives a soft reset: a leftover link and AP are dropped
        self.assertEqual(LOG[4:], [("disconnect",), ("wlan", 1), ("active", 1, False)])
        self.assertEqual(self.hal.sta_status(), "idle")

    def kick(self, stale=1000, ssid="PERIQUITO", password="periquito2024"):
        self.net.code = stale
        self.net.up = False
        del LOG[:]
        self.hal.sta_connect(ssid, password)

    def test_connect_is_disconnect_pause_sample_connect(self):
        self.assertEqual(self.hal.sta_status(), "idle")
        self.assertIsNone(self.hal.sta_ip())
        self.net.fail_disconnect = True                   # OSError from disconnect() is ignored
        self.kick()
        self.assertEqual(LOG, [("wlan", 0), ("disconnect",), ("sleep_ms", 150),
                               ("connect", "PERIQUITO", "periquito2024")])
        self.assertEqual(self.hal.sta_status(), "connecting")
        self.net.code = 1001
        self.assertEqual(self.hal.sta_status(), "connecting")
        self.net.up = True
        self.assertEqual(self.hal.sta_status(), "connected")
        self.assertEqual(self.hal.sta_ip(), "192.168.1.223")

    def test_failure_codes(self):
        for code, want in ((15, "wrong_password"), (202, "wrong_password"), (204, "wrong_password"),
                           (201, "not_found"), (210, "not_found"), (211, "not_found"),
                           (212, "not_found"), (200, "failed"), (2, "failed"), (203, "failed")):
            self.kick()
            self.net.code = code
            self.assertEqual(self.hal.sta_status(), want, "code %d" % code)

    def test_stale_code_is_not_believed_for_12_seconds(self):
        self.kick(stale=201)                              # left over from the previous attempt
        self.assertEqual(self.hal.sta_status(), "connecting")
        self.t.ms += 11900
        self.assertEqual(self.hal.sta_status(), "connecting")
        self.t.ms += 200
        self.assertEqual(self.hal.sta_status(), "not_found")
        self.kick(stale=201)                              # a different code is believed at once
        self.net.code = 15
        self.assertEqual(self.hal.sta_status(), "wrong_password")
        self.kick(stale=201)                              # and success beats the stale code
        self.net.up = True
        self.assertEqual(self.hal.sta_status(), "connected")

    def test_attempt_still_connecting_after_15_seconds_fails(self):
        for code in (1000, 1001):
            self.kick()
            self.net.code = code
            self.t.ms += 14900
            self.assertEqual(self.hal.sta_status(), "connecting")
            self.t.ms += 200
            self.assertEqual(self.hal.sta_status(), "failed")

    def test_terminal_value_stays_until_the_next_connect_or_disconnect(self):
        self.kick()
        self.net.code = 202
        self.assertEqual(self.hal.sta_status(), "wrong_password")
        self.net.code = 1001
        self.net.up = True                                # whatever the driver says afterwards
        self.assertEqual(self.hal.sta_status(), "wrong_password")
        self.assertIsNone(self.hal.sta_ip())
        self.kick(stale=202)                              # the next attempt starts clean
        self.assertEqual(self.hal.sta_status(), "connecting")
        self.hal.sta_disconnect()
        self.assertEqual(self.hal.sta_status(), "idle")
        self.assertEqual(LOG[-1], ("disconnect",))

    def test_connect_error_and_link_loss_are_failed(self):
        self.net.fail_connect = True
        self.kick()
        self.assertEqual(self.hal.sta_status(), "failed")
        self.net.fail_connect = False
        self.kick()
        self.net.up = True
        self.assertEqual(self.hal.sta_status(), "connected")
        self.net.up = False
        self.net.code = 201                               # whatever reason the link dropped with
        self.assertEqual(self.hal.sta_status(), "failed")
        self.assertIsNone(self.hal.dns_server())

    def test_scan_decoding(self):
        self.net.scan = [(b"PERIQUITO", b"\x00" * 6, 6, -48, 3, False),
                         (b"Cafe Libre", b"\x00" * 6, 1, -70, 0, False),
                         (b"caf\xe9", b"\x00" * 6, 1, -77, 3, False),       # not UTF-8
                         (b"", b"\x00" * 6, 1, -50, 3, False),              # hidden
                         (None, 1),                                         # garbage entry
                         ("niño".encode(), b"\x00" * 6, 11, -60, 4, False)]
        self.assertEqual(self.hal.wifi_scan(), [("PERIQUITO", -48, True), ("Cafe Libre", -70, False),
                                                ("niño", -60, True)])
        self.net.scan = None                              # the driver raises OSError
        self.assertIsNone(self.hal.wifi_scan())
        self.net.scan = []                                # v1.28: a refused scan comes back empty
        self.assertIsNone(self.hal.wifi_scan())
        self.net.scan = [(b"", b"\x00" * 6, 1, -50, 3, False)]
        self.assertEqual(self.hal.wifi_scan(), [])        # a real scan with nothing usable

    def test_scan_is_refused_while_an_attempt_is_in_flight(self):
        self.kick()
        self.assertIsNone(self.hal.wifi_scan())
        self.assertEqual(logged("scan"), [])
        self.net.up = True
        self.net.scan = [(b"VECINOS", b"\x00" * 6, 1, -61, 3, False)]
        self.assertEqual(self.hal.wifi_scan(), [("VECINOS", -61, True)])   # connected: allowed

    def test_ap_and_ap_peers(self):
        hal = self.hal
        self.assertFalse(hal.is_ap_peer(("192.168.4.2", 50000)))      # AP down: nobody is an AP peer
        hal.ap_start("PetFeeder-3F2A")
        self.assertEqual(LOG, [("wlan", 1), ("active", 1, True),
                               ("config", 1, [("authmode", 0), ("ssid", "PetFeeder-3F2A")])])
        self.assertEqual(logged("active")[-1], ("active", 1, True))
        self.assertTrue(hal.is_ap_peer(("192.168.4.2", 50000)))
        self.assertFalse(hal.is_ap_peer(("192.168.1.40", 50000)))
        self.assertFalse(hal.is_ap_peer(("192.168.40.2", 50000)))
        self.assertTrue(hal.is_ap_peer(b"\x10\x02\xc3\x50\xc0\xa8\x04\x02" + bytes(8)))
        self.assertFalse(hal.is_ap_peer(b"\x10\x02\xc3\x50\xc0\xa8\x01\x28" + bytes(8)))
        self.assertFalse(hal.is_ap_peer(None))
        self.assertFalse(hal.is_ap_peer(b""))
        hal.ap_stop()
        self.assertEqual(LOG[-1], ("active", 1, False))
        self.assertFalse(hal.is_ap_peer(("192.168.4.2", 50000)))

    def test_dns_server(self):
        self.assertIsNone(self.hal.dns_server())          # no link, no resolver
        self.kick()
        self.net.up = True
        self.assertEqual(self.hal.dns_server(), "192.168.1.1")
        self.net.dns = None                               # ipconfig("dns") unavailable
        self.assertEqual(self.hal.dns_server(), "192.168.1.254")
        self.net.dns = "0.0.0.0"
        self.assertEqual(self.hal.dns_server(), "192.168.1.254")
        self.net.if_dns = "0.0.0.0"
        self.assertIsNone(self.hal.dns_server())

    def test_udp_socket_is_non_blocking(self):
        s = self.hal.udp_socket(server=True)
        try:
            s.bind(self.hal.sockaddr("127.0.0.1", 0))
            with self.assertRaises(OSError):
                s.recvfrom(64)
        finally:
            s.close()
        self.hal.udp_socket().close()


# ---- main.py: executed with a fake HAL, boot counter and app --------------------------

class FakeBootHal:
    def ticks_ms(self):
        return 412

    def stepper_release(self):
        LOG.append(("release",))

    def sleep_ms(self, ms):
        LOG.append(("sleep_ms", ms))

    def reboot(self):
        LOG.append(("reboot",))


class FakeHalModule:
    def HAL(self):
        LOG.append(("hal",))
        return FakeBootHal()


class FakeBootcount:
    def bump(self, hal):
        LOG.append(("bump",))
        return 2


class FakeApp:
    error = None

    def run(self, hal, n):
        LOG.append(("run", n))
        if self.error is not None:
            raise self.error


class FakeSys:
    def print_exception(self, e):
        LOG.append(("traceback", type(e)))


def fake_print(*args):
    LOG.append(("print", args[0]))


class MainPyTest(unittest.TestCase):
    RESTART = [("release",), ("print", "petfeeder: restarting in 5 s"), ("sleep_ms", 5000), ("reboot",)]

    def boot(self, error=None):
        """Run micropython/main.py against fakes; returns the exception that escaped it (or None)."""
        import petfeeder
        app = FakeApp()
        app.error = error
        fakes = {"petfeeder.hal_esp32": FakeHalModule(), "petfeeder.bootcount": FakeBootcount(),
                 "petfeeder.app": app, "sys": FakeSys()}
        saved = {}
        for name in fakes:
            attr = name.split(".")[-1]
            saved[name] = (sys.modules.get(name), getattr(petfeeder, attr, None))
            sys.modules[name] = fakes[name]
            if name != "sys":
                setattr(petfeeder, attr, fakes[name])
        del LOG[:]
        escaped = None
        try:
            exec(read("micropython/main.py"), {"__name__": "__main__", "print": fake_print})
        except BaseException as e:
            escaped = e
        finally:
            for name in saved:
                attr = name.split(".")[-1]
                for holder, key, old in ((sys.modules, name, saved[name][0]),
                                         (petfeeder.__dict__, attr, saved[name][1])):
                    if old is not None:
                        holder[key] = old
                    elif key in holder and (name != "sys" or holder is sys.modules):
                        del holder[key]
        return escaped

    def test_boot_counter_is_bumped_before_the_app_is_imported(self):
        src = read("micropython/main.py")
        self.assertLess(src.index("bootcount.bump(hal)"), src.index("import app"))
        self.assertLess(src.index("HAL()"), src.index("bootcount.bump(hal)"))
        self.assertIsNone(self.boot())
        self.assertEqual(LOG[:4], [("hal",), ("bump",),
                                   ("print", "petfeeder: boot count 2, counter done at 412 ms"), ("run", 2)])

    def test_app_returning_restarts_the_feeder(self):
        self.assertIsNone(self.boot())
        self.assertEqual(LOG[4:], [("print", "petfeeder: app returned")] + self.RESTART)

    def test_crash_is_printed_then_coils_released_and_reset_after_a_delay(self):
        for error in (ValueError("boom"), MemoryError(), OSError(5), ImportError("no app")):
            self.assertIsNone(self.boot(error))
            self.assertEqual(LOG[4:], [("traceback", type(error))] + self.RESTART)

    def test_ctrl_c_lands_in_the_repl_with_the_coils_off(self):
        escaped = self.boot(KeyboardInterrupt())
        self.assertTrue(isinstance(escaped, KeyboardInterrupt))
        self.assertEqual(LOG[4:], [("release",)])
