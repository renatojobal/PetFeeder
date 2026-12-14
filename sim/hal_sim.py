# hal_sim.py -- reference HAL for the MicroPython unix port (simulator and tests).
#
# This file is the executable form of docs/firmware/SPEC.md section 3. The ESP32 HAL
# (micropython/petfeeder/hal_esp32.py) must offer exactly the same attributes and methods.
# Everything here is a primitive; policy lives in the services.
import gc
import os
import socket
import struct
import sys
import time

_NTP_DELTA = 2208988800      # seconds between 1900 (NTP) and 1970 (Unix)
_Y2000 = 946684800           # what a power-on RTC reports


class FakeUDP:
    """Client-side UDP socket that answers DNS A queries and NTP requests in-process."""

    def __init__(self, hal):
        self.hal = hal
        self._reply = None
        self.closed = False

    def setblocking(self, flag):
        pass

    def bind(self, addr):
        pass

    def sendto(self, data, addr):
        hal = self.hal
        hal.udp_sent.append(len(data))
        if not hal.ntp_up or not hal.sta_connected:
            return len(data)                       # packet goes nowhere
        if len(data) == 48:                        # NTP request -> reply with the transmit timestamp
            reply = bytearray(48)
            reply[0] = 0x24
            if hal.ntp_echo:                       # a real server returns the request's transmit
                reply[24:32] = data[40:48]         # timestamp (the client's nonce) as "originate"
            struct.pack_into("!I", reply, 40, hal.real_now() + hal.ntp_offset + _NTP_DELTA)
            self._reply = bytes(reply)
        elif len(data) > 12:                       # DNS query -> one A record
            reply = bytearray(data[:2]) + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
            reply += data[12:]
            reply += b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + bytes((203, 0, 113, 7))
            self._reply = bytes(reply)
        return len(data)

    def recvfrom(self, n):
        if self._reply is None:
            raise OSError(11)                      # EAGAIN: nothing yet
        data, self._reply = self._reply, None
        return data, None

    def close(self):
        self.closed = True


class HAL:
    IS_SIM = True

    def __init__(self, data_dir, http_port=8080, dns_port=0, reset_cause="soft",
                 motor_speed=1.0, rtc_lost=False, ui_path="micropython/www/index.html.gz"):
        self.HTTP_PORT = http_port
        self.DNS_PORT = dns_port
        self.UI_PATH = ui_path
        self._dir = data_dir
        self._reset_cause = reset_cause
        # time: real clock plus offsets a test can move (advance) or the firmware can set (set_time)
        self._t_off = (_Y2000 - int(time.time())) if rtc_lost else 0
        self._tick_off = 0
        # stepper
        self.motor_speed = motor_speed
        self.pins = None
        self.fwd = 0              # half-steps in direction +1
        self.back = 0             # half-steps in direction -1
        self.bursts = 0
        self.released = True
        # led / watchdog
        self.led_pin = None
        self.led_code = None
        self.wdt_timeout = None
        self.wdt_feeds = 0
        # fake radio
        self.hostname = None
        self.networks = [
            {"ssid": "PERIQUITO", "rssi": -48, "secure": True},
            {"ssid": "VECINOS", "rssi": -61, "secure": True},
            {"ssid": "PERIQUITO", "rssi": -80, "secure": True},        # duplicate BSSID, weaker
            {"ssid": "Cafe Libre", "rssi": -70, "secure": False},
            {"ssid": "<img src=x onerror=1>", "rssi": -75, "secure": True},
            {"ssid": b"caf\xe9", "rssi": -77, "secure": True},        # not valid UTF-8: must be dropped
            {"ssid": "", "rssi": -50, "secure": True},                # hidden: must be dropped
        ]
        self.passwords = {"PERIQUITO": "periquito2024", "VECINOS": "vecinos123"}
        self.link = True          # is the home router reachable at all
        self.connect_ms = 300     # how long one attempt takes to resolve
        self.scan_ms = 50
        self.scan_count = 0
        self.sta_kicks = 0
        self.sta_connected = False
        self._attempt = None      # (ssid, password, start_ticks) or None
        self._result = "idle"
        self.ap_on = False
        self.ap_ssid = None
        self.via_ap = None        # None = "AP clients whenever the AP is up"
        # fake internet time
        self.ntp_up = False
        self.ntp_offset = 0
        self.ntp_echo = True      # False: replies do not echo the request (a spoofed answer)
        self.udp_sent = []
        self.rebooted = False

    # -- identity / platform ------------------------------------------------
    def device_id(self):
        return "3F2A"

    def reset_cause(self):
        return self._reset_cause

    def reboot(self):
        self.rebooted = True
        sys.exit(75)

    def free_mem(self):
        return gc.mem_free()

    # -- time ---------------------------------------------------------------
    def real_now(self):
        return int(time.time())

    def now(self):
        return int(time.time()) + self._t_off

    def set_time(self, unix):
        self._t_off = int(unix) - int(time.time())

    def ticks_ms(self):
        return time.ticks_add(time.ticks_ms(), self._tick_off)

    def ticks_diff(self, a, b):
        return time.ticks_diff(a, b)

    def sleep_ms(self, ms):
        time.sleep_ms(int(ms))

    def advance(self, seconds):
        """Test hook: move the wall clock and the monotonic clock forward together."""
        self._t_off += int(seconds)
        self._tick_off += int(seconds * 1000)

    # -- files --------------------------------------------------------------
    def path(self, name):
        return self._dir + "/" + name

    # -- stepper ------------------------------------------------------------
    def stepper_init(self, in1, in2, in3, in4):
        self.pins = (in1, in2, in3, in4)
        self.released = True

    def step_burst(self, direction, count, delay_us):
        if direction > 0:
            self.fwd += count
        else:
            self.back += count
        self.bursts += 1
        self.released = False
        us = int(count * delay_us / self.motor_speed)
        if us > 0:
            time.sleep_us(us)

    def stepper_release(self):
        self.released = True

    # -- led / watchdog -----------------------------------------------------
    def led_init(self, pin):
        self.led_pin = pin

    def led_pattern(self, code):
        self.led_code = code

    def wdt_start(self, timeout_ms):
        self.wdt_timeout = timeout_ms

    def wdt_feed(self):
        self.wdt_feeds += 1

    # -- wifi ---------------------------------------------------------------
    def wifi_init(self, hostname):
        self.hostname = hostname

    def wifi_scan(self):
        if self._attempt is not None and self.sta_status() == "connecting":
            return None                            # the driver refuses to scan mid-connect
        self.scan_count += 1
        time.sleep_ms(self.scan_ms)
        out = []
        for n in self.networks:
            ssid = n["ssid"]
            try:
                if isinstance(ssid, (bytes, bytearray)):
                    ssid = str(ssid, "utf-8")
            except Exception:
                continue
            if not ssid:
                continue
            out.append((ssid, n["rssi"], bool(n["secure"])))
        return out

    def _resolve(self, ssid, password):
        if not self.link:
            return "not_found"
        found = None
        for n in self.networks:
            if isinstance(n["ssid"], str) and n["ssid"] == ssid:
                found = n
                break
        if found is None:
            return "not_found"
        if found["secure"] and self.passwords.get(ssid) != password:
            return "wrong_password"
        if not found["secure"] and password:
            return "failed"
        return "connected"

    def sta_connect(self, ssid, password):
        self.sta_kicks += 1
        self.sta_connected = False
        self._attempt = (ssid, password, self.ticks_ms())
        self._result = "connecting"

    def sta_disconnect(self):
        self._attempt = None
        self.sta_connected = False
        self._result = "idle"

    def sta_status(self):
        if self._attempt is None:
            return "idle"
        ssid, password, start = self._attempt
        if self._result == "connecting":
            if self.ticks_diff(self.ticks_ms(), start) >= self.connect_ms:
                self._result = self._resolve(ssid, password)
                self.sta_connected = self._result == "connected"
        elif self._result == "connected" and not self.link:
            self._result = "failed"                # link lost after a successful connect
            self.sta_connected = False
        return self._result

    def sta_ip(self):
        return "192.168.1.223" if self.sta_status() == "connected" else None

    def ap_start(self, ssid):
        self.ap_on = True
        self.ap_ssid = ssid

    def ap_stop(self):
        self.ap_on = False

    def ap_ip(self):
        return "192.168.4.1"

    def is_ap_peer(self, peername):
        if self.via_ap is not None:
            return self.via_ap
        return self.ap_on

    def local_hosts(self):
        return ["localhost", "127.0.0.1"]

    def dns_server(self):
        return "127.0.0.1" if self.sta_connected else None

    def sockaddr(self, ip, port):
        return socket.getaddrinfo(ip, port)[0][-1]

    def udp_socket(self, server=False):
        if not server:
            return FakeUDP(self)                   # the NTP client talks to the in-process fake
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setblocking(False)
        return s

    # -- randomness ---------------------------------------------------------
    def random_bytes(self, n):
        return os.urandom(n)
