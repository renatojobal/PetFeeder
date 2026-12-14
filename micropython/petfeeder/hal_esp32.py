# hal_esp32.py -- the ESP32 HAL: the only firmware file that imports machine / network / time.
#
# Mirrors sim/hal_sim.py one-to-one (docs/firmware/SPEC.md section 3): same names, same
# signatures, only primitives. Policy (retries, timers, modes) lives in the services.
# Written against the MicroPython v1.28 esp32 port sources and NOT YET RUN ON HARDWARE;
# tools/ondevice/ holds the checks that remain.
import gc
import os
import socket
import time

import machine
import micropython
import network

# 28BYJ-48 half-step sequence for the ULN2003, one byte per phase (bit0 = IN1 .. bit3 = IN4).
# Same order as the table in the old motor.py.
_SEQ = b"\x01\x03\x02\x06\x04\x0c\x08\x09"

# The ESP32 port counts from 2000-01-01; the firmware speaks Unix seconds everywhere.
_EPOCH = 946684800 if time.gmtime(0)[0] == 2000 else 0

_AP_IP = "192.168.4.1"
_AP_NET = "192.168.4."
_LED_TICK_MS = 50
_KICK_PAUSE_MS = 150     # lets the driver deliver the disconnect event before the new connect
_STALE_MS = 12000        # a status code equal to the pre-kick sample is not believed before this
_ATTEMPT_MS = 15000      # an attempt still "connecting" after this is reported as failed


def _led_level(code, c):
    # LED state (0/1) of pattern `code` at 50 ms tick `c`. Ints only: it runs from the timer.
    if code == 3 or code == 5:        # FEEDING / ACK: solid
        return 1
    if code == 1:                     # CONNECTING: 5 Hz
        return (c >> 1) & 1
    if code == 4:                     # ERROR: 10 Hz
        return c & 1
    if code == 2:                     # READY: 100 ms blip every 3 s
        return 1 if c % 60 < 2 else 0
    if code == 0:                     # SETUP: two 150 ms flashes every 2 s
        c %= 40
        return 1 if c < 3 or 6 <= c < 9 else 0
    return 0


class HAL:
    IS_SIM = False
    HTTP_PORT = 80
    DNS_PORT = 53
    UI_PATH = "/www/index.html.gz"

    def __init__(self):
        # Cheap by contract: no radio, no pins, no timers until the *_init calls.
        self._coils = None
        self._idx = 0                        # current phase; kept across bursts
        self._led = None
        self._led_timer = None
        self._led_code = 0
        self._led_tick = 0
        self._led_cb = self._led_on_tick     # bound once so the timer never allocates
        self._wdt = None
        self._sta = None
        self._ap_on = False
        self._id = None
        self._kick = None                    # ticks_ms of the current attempt; None = no attempt
        self._stale = 0                      # sta.status() sampled just before the kick
        self._was_up = False                 # this attempt has been seen connected
        self._res = None                     # latched terminal failure of this attempt

    # -- identity / platform ------------------------------------------------
    def device_id(self):
        if self._id is None:
            try:
                mac = self._wlan().config("mac")
            except (OSError, RuntimeError):
                mac = machine.unique_id()    # the base MAC, which is the STA MAC
            self._id = "%02X%02X" % (mac[4], mac[5])
        return self._id

    def reset_cause(self):
        # PWRON_RESET covers power-on, brown-out and (on the ESP32) the EN pin;
        # machine.reset() and panics report HARD_RESET in v1.28, which is "other" here.
        c = machine.reset_cause()
        if c == machine.PWRON_RESET:
            return "power"
        if c == machine.SOFT_RESET:
            return "soft"
        if c == machine.WDT_RESET:
            return "wdt"
        return "other"

    def reboot(self):
        machine.reset()

    def free_mem(self):
        return gc.mem_free()

    # -- time ---------------------------------------------------------------
    def now(self):
        return time.time() + _EPOCH

    def set_time(self, unix):
        t = time.gmtime(int(unix) - _EPOCH)
        # RTC order is (year, month, day, weekday, hour, minute, second, subsecond)
        machine.RTC().datetime((t[0], t[1], t[2], t[6], t[3], t[4], t[5], 0))

    def ticks_ms(self):
        return time.ticks_ms()

    def ticks_diff(self, a, b):
        return time.ticks_diff(a, b)

    def sleep_ms(self, ms):
        time.sleep_ms(int(ms))

    # -- files --------------------------------------------------------------
    def path(self, name):
        return "/" + name

    # -- stepper ------------------------------------------------------------
    def stepper_init(self, in1, in2, in3, in4):
        out = machine.Pin.OUT
        self._coils = (machine.Pin(in1, out, value=0), machine.Pin(in2, out, value=0),
                       machine.Pin(in3, out, value=0), machine.Pin(in4, out, value=0))

    @micropython.native
    def step_burst(self, direction, count, delay_us):
        if self._coils is None:
            return
        p1, p2, p3, p4 = self._coils
        seq = _SEQ
        sleep_us = time.sleep_us
        step = 1 if direction > 0 else -1
        idx = self._idx
        for _ in range(count):
            idx = (idx + step) & 7
            m = seq[idx]
            p1(m & 1)
            p2((m >> 1) & 1)
            p3((m >> 2) & 1)
            p4(m >> 3)
            sleep_us(delay_us)
        self._idx = idx

    def stepper_release(self):
        for p in self._coils or ():
            p(0)

    # -- led / watchdog -----------------------------------------------------
    def led_init(self, pin):
        if self._led_timer is not None:
            self._led_timer.deinit()
        self._led = machine.Pin(pin, machine.Pin.OUT, value=0)
        self._led_timer = machine.Timer(0)
        self._led_timer.init(period=_LED_TICK_MS, mode=machine.Timer.PERIODIC, callback=self._led_cb)

    def led_pattern(self, code):
        if code != self._led_code:
            self._led_tick = 0               # every pattern starts at its first phase
            self._led_code = code

    def _led_on_tick(self, t):
        c = self._led_tick = (self._led_tick + 1) & 0x3fffffff
        self._led(_led_level(self._led_code, c))

    def wdt_start(self, timeout_ms):
        if timeout_ms > 0:
            self._wdt = machine.WDT(timeout=int(timeout_ms))

    def wdt_feed(self):
        if self._wdt is not None:
            self._wdt.feed()

    # -- wifi ---------------------------------------------------------------
    def _wlan(self):
        if self._sta is None:
            self._sta = network.WLAN(network.STA_IF)
        return self._sta

    def wifi_init(self, hostname):
        network.hostname(hostname)           # also the mDNS name (<hostname>.local)
        sta = self._wlan()
        sta.active(True)
        # reconnects=0: the port otherwise retries forever in C, which starves the AP, empties
        # scans and hides failure codes. pm=PM_NONE: no modem sleep, so requests are not delayed.
        sta.config(reconnects=0, pm=network.WLAN.PM_NONE)
        # The radio survives a soft reset: start from a known state.
        self.sta_disconnect()
        self.ap_stop()

    def wifi_scan(self):
        if self._kick is not None and self.sta_status() == "connecting":
            return None                      # the driver refuses to scan mid-connect
        try:
            found = self._wlan().scan()
        except (OSError, RuntimeError):
            return None
        if not found:
            return None                      # v1.28 reports a refused scan as an empty list
        out = []
        for e in found:
            try:
                ssid = str(e[0], "utf-8")    # raises on SSIDs that are not UTF-8
                if ssid:                     # hidden networks have an empty name
                    out.append((ssid, e[3], e[4] != 0))
            except Exception:
                pass                         # one bad entry never fails the scan
        return out

    def sta_connect(self, ssid, password):
        sta = self._wlan()
        try:
            sta.disconnect()
        except (OSError, RuntimeError):
            pass
        self.sleep_ms(_KICK_PAUSE_MS)
        self._was_up = False
        self._res = None
        try:
            self._stale = sta.status()       # the driver keeps its last failure code across connect()
            sta.connect(ssid, password)
        except (OSError, RuntimeError):
            self._res = "failed"
        self._kick = self.ticks_ms()

    def sta_disconnect(self):
        try:
            self._wlan().disconnect()
        except (OSError, RuntimeError):
            pass
        self._kick = None
        self._res = None

    def sta_status(self):
        if self._kick is None:
            return "idle"
        if self._res is not None:
            return self._res
        sta = self._sta
        if sta.isconnected():
            self._was_up = True
            return "connected"
        code = sta.status()
        age = self.ticks_diff(self.ticks_ms(), self._kick)
        if self._was_up:
            res = "failed"                   # link lost after a successful connect
        elif (code == network.STAT_IDLE or code == network.STAT_CONNECTING
              or (code == self._stale and age < _STALE_MS)):
            if age < _ATTEMPT_MS:
                return "connecting"
            res = "failed"
        elif code in (15, 202, 204):         # handshake timeouts / auth fail
            res = "wrong_password"
        elif code in (201, 210, 211, 212):   # no AP found (plain / security / authmode / rssi)
            res = "not_found"
        else:
            res = "failed"
        self._res = res                      # terminal: stays until the next connect/disconnect
        return res

    def sta_ip(self):
        if self.sta_status() != "connected":
            return None
        return self._sta.ifconfig()[0]

    def ap_start(self, ssid):
        ap = network.WLAN(network.AP_IF)
        ap.active(True)                      # config() needs the interface up
        ap.config(ssid=ssid, authmode=network.AUTH_OPEN)
        self._ap_on = True

    def ap_stop(self):
        network.WLAN(network.AP_IF).active(False)
        self._ap_on = False

    def ap_ip(self):
        return _AP_IP

    def is_ap_peer(self, peername):
        if not self._ap_on:
            return False
        try:
            if isinstance(peername, (bytes, bytearray)):
                # raw sockaddr_in: the IPv4 address sits in bytes 4..7
                return peername[4] == 192 and peername[5] == 168 and peername[6] == 4
            return peername[0].startswith(_AP_NET)   # (ip, port) from accept()
        except Exception:
            return False

    def local_hosts(self):
        return []

    def dns_server(self):
        if self.sta_status() != "connected":
            return None
        try:
            ip = network.ipconfig("dns")
        except Exception:
            ip = None
        if not ip or ip == "0.0.0.0":
            ip = self._sta.ifconfig()[3]     # older way to read the same thing
        return ip if ip and ip != "0.0.0.0" else None

    def sockaddr(self, ip, port):
        return socket.getaddrinfo(ip, port)[0][-1]

    def udp_socket(self, server=False):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setblocking(False)
        return s

    # -- randomness ---------------------------------------------------------
    def random_bytes(self, n):
        return os.urandom(n)
