# clock.py: civil-date math, phone time rules, NTP client and its retry schedule (SPEC section 5).
import asyncio
import json
import os
import struct
import time
import unittest

from hal_sim import HAL
from petfeeder import clock as C
from petfeeder import dns
from petfeeder.clock import Clock
from petfeeder.settings import Settings, MIN_VALID
from tmp_kit import tmpdir

NTP_DELTA = 2208988800
T = 1796313600                # 2026-12-03 16:00:00 UTC
HOUR = 3600


def run(coro):
    asyncio.new_event_loop()
    return asyncio.run(coro)


def ntp_packet(unix, first=0x24, req=None):
    """A server reply. `req` is the request it answers: its transmit timestamp (the
    client's nonce) comes back as the originate timestamp. None = a reply to nobody."""
    p = bytearray(48)
    p[0] = first
    if req is not None:
        p[24:32] = req[40:48]
    struct.pack_into("!I", p, 40, (unix + NTP_DELTA) & 0xFFFFFFFF)
    return bytes(p)


def dns_answer(q, ip=(203, 0, 113, 7)):
    return (q[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00" + q[12:]
            + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + bytes(ip))


class Sock:
    """Scripted UDP socket: `on_send(sock, data)` queues replies; `lag` empty polls come first."""

    def __init__(self, on_send=None, lag=0, errno=11):
        self.on_send = on_send
        self.lag = lag
        self.errno = errno
        self.sent = []
        self.queue = []
        self.polls = 0
        self.closed = False

    def sendto(self, data, addr):
        self.sent.append((bytes(data), addr))
        if self.on_send:
            self.on_send(self, bytes(data))
        return len(data)

    def recvfrom(self, n):
        self.polls += 1
        if self.lag > 0:
            self.lag -= 1
            raise OSError(self.errno)
        if not self.queue:
            raise OSError(self.errno)
        return self.queue.pop(0), None

    def close(self):
        self.closed = True


def good_server(unix):
    def on_send(sock, data):
        sock.queue.append(ntp_packet(unix, req=data) if len(data) == 48 else dns_answer(data))
    return on_send


class Base(unittest.TestCase):
    rtc_lost = False

    def setUp(self):
        self.hal = HAL(tmpdir("clock"), rtc_lost=self.rtc_lost)
        self.settings = Settings(self.hal)
        self.clock = Clock(self.hal, self.settings)
        self.clock.tick_ms = 2
        self.path = self.hal.path("settings.json")

    def saved(self):
        try:
            with open(self.path) as f:
                return json.load(f)
        except OSError:
            return None

    def near(self, a, b, msg=""):
        self.assertAlmostEqual(a, b, delta=2, msg=msg)

    def use(self, sock):
        """Route the firmware's UDP traffic through a scripted socket and a fake resolver."""
        self.hal.udp_socket = lambda server=False: sock
        self.hal.dns_server = lambda: "192.168.1.1"
        self.hal.sockaddr = lambda ip, port: (ip, port)
        return sock

    def online(self):
        """Home WiFi up, with the simulator's in-process DNS + NTP answering."""
        hal = self.hal
        hal.connect_ms = 0
        hal.sta_connect("PERIQUITO", "periquito2024")
        self.assertEqual(hal.sta_status(), "connected")
        hal.ntp_up = True

    def sync(self):
        return run(self.clock.ntp_sync())


class CivilTest(unittest.TestCase):
    def test_known_dates(self):
        known = ((1970, 1, 1, 0), (1970, 1, 2, 1), (1969, 12, 31, -1), (2000, 2, 29, 11016), (2000, 3, 1, 11017),
                 (2024, 2, 29, 19782), (2026, 1, 1, 20454), (2026, 12, 3, 20790), (2100, 2, 28, 47540),
                 (2100, 3, 1, 47541), (1900, 1, 1, -25567))
        for y, m, d, n in known:
            self.assertEqual(C.days_from_civil(y, m, d), n, "%d-%d-%d" % (y, m, d))
            self.assertEqual(C.civil_from_days(n), (y, m, d), str(n))

    def test_min_valid_is_2026_01_01(self):
        self.assertEqual(C.days_from_civil(2026, 1, 1) * 86400, MIN_VALID)

    def consecutive(self, first, days):
        prev = C.civil_from_days(first)
        for n in range(first + 1, first + days):
            y, m, d = C.civil_from_days(n)
            if C.days_from_civil(y, m, d) != n:
                self.fail("round trip broke at day %d" % n)
            py, pm, pd = prev
            ok = ((y, m, d) == (py, pm, pd + 1) or ((y, m) == (py, pm + 1) and d == 1 and pd >= 28)
                  or (y == py + 1 and m == 1 and d == 1 and pm == 12 and pd == 31))
            if not ok:
                self.fail("%r does not follow %r" % ((y, m, d), prev))
            prev = (y, m, d)

    def test_every_day_follows_the_previous_one(self):
        self.consecutive(C.days_from_civil(2025, 12, 1), 366 * 5)      # the feeder's first years
        self.consecutive(C.days_from_civil(2099, 12, 1), 366 * 2)      # 2100 is not a leap year
        self.consecutive(C.days_from_civil(1999, 12, 1), 500)          # 2000 is

    def test_round_trip_over_a_wide_range(self):
        for n in range(-150000, 150000, 97):
            y, m, d = C.civil_from_days(n)
            self.assertTrue(1 <= m <= 12 and 1 <= d <= 31, str(n))
            self.assertEqual(C.days_from_civil(y, m, d), n)

    def test_agrees_with_the_host_calendar(self):
        for n in range(-800, 60000, 13):
            self.assertEqual(C.civil_from_days(n), time.gmtime(n * 86400)[:3], str(n))

    def test_leap_years(self):
        for y, leap in ((1900, False), (2000, True), (2024, True), (2026, False), (2100, False), (2400, True)):
            self.assertEqual(C.days_from_civil(y, 3, 1) - C.days_from_civil(y, 2, 28), 2 if leap else 1, str(y))


class ClockBasicsTest(Base):
    def test_valid_rtc_is_trusted_at_boot(self):
        c = self.clock
        self.assertTrue(c.ok)
        self.assertEqual(c.source, "rtc")
        self.assertIsNone(c.last_ntp_ticks)
        self.assertIsNone(c.on_offset_change)

    def test_power_on_rtc_is_not_trusted(self):
        c = Clock(HAL(tmpdir("clock"), rtc_lost=True), self.settings)
        self.assertFalse(c.ok)
        self.assertEqual(c.source, "none")

    def test_trust_boundary_is_strictly_later_than_min_valid(self):
        self.hal.now = lambda: MIN_VALID
        self.assertFalse(Clock(self.hal, self.settings).ok)
        self.hal.now = lambda: MIN_VALID + 1
        self.assertTrue(Clock(self.hal, self.settings).ok)

    def test_now_is_the_hal_clock_uncached(self):
        self.near(self.clock.now(), self.hal.now())
        self.hal.advance(5000)
        self.near(self.clock.now(), self.hal.real_now() + 5000)
        self.hal.set_time(T)
        self.near(self.clock.now(), T)

    def test_set(self):
        c = Clock(HAL(tmpdir("clock"), rtc_lost=True), self.settings)
        c.set(T, "phone")
        self.assertTrue(c.ok)
        self.assertEqual(c.source, "phone")
        self.near(c.hal.now(), T)
        c.set(T + 50, "ntp")
        self.assertEqual(c.source, "ntp")
        self.near(c.now(), T + 50)

    def test_local_time(self):
        d = self.settings.data
        d["tz_offset_min"] = -300
        self.assertEqual(self.clock.local(T), (2026, 12, 3, 11, 0, 0))
        self.assertEqual(self.clock.local(T + 13 * HOUR + 62), (2026, 12, 4, 0, 1, 2))
        d["tz_offset_min"] = 0
        self.assertEqual(self.clock.local(T), (2026, 12, 3, 16, 0, 0))
        d["tz_offset_min"] = 840
        self.assertEqual(self.clock.local(T), (2026, 12, 4, 6, 0, 0))
        d["tz_offset_min"] = -720
        self.assertEqual(self.clock.local(T), (2026, 12, 3, 4, 0, 0))
        d["tz_offset_min"] = 345                                    # Kathmandu
        self.assertEqual(self.clock.local(T + 59), (2026, 12, 3, 21, 45, 59))

    def test_local_time_defaults_to_now(self):
        self.hal.set_time(T + 30)
        y, mo, d, h, mi, s = self.clock.local()
        self.assertEqual((y, mo, d, h, mi), (2026, 12, 3, 16, 0))
        self.assertTrue(30 <= s <= 32)

    def test_day_start(self):
        d = self.settings.data
        d["tz_offset_min"] = -300
        midnight = 1796274000                                       # 2026-12-03 00:00 local = 05:00 UTC
        self.assertEqual(self.clock.day_start(T), midnight)
        self.assertEqual(self.clock.day_start(midnight), midnight)  # "at or before"
        self.assertEqual(self.clock.day_start(midnight - 1), midnight - 86400)
        self.assertEqual(self.clock.day_start(midnight + 86399), midnight)
        self.assertEqual(self.clock.day_start(midnight + 86400), midnight + 86400)
        self.assertEqual(self.clock.local(self.clock.day_start(T)), (2026, 12, 3, 0, 0, 0))
        d["tz_offset_min"] = 840
        self.assertEqual(self.clock.day_start(T), 1796292000)       # already Dec 4 there
        self.assertEqual(self.clock.local(1796292000), (2026, 12, 4, 0, 0, 0))
        d["tz_offset_min"] = 0
        self.assertEqual(self.clock.day_start(T), T - 16 * HOUR)

    def test_day_start_defaults_to_now(self):
        self.hal.set_time(T)
        self.assertEqual(self.clock.day_start(), T - 16 * HOUR)

    def test_check_time(self):
        self.assertIsNone(C.check_time(T, -300))
        self.assertIsNone(C.check_time(MIN_VALID, -720))
        self.assertIsNone(C.check_time(T, 840))
        for now in (MIN_VALID - 1, 0, -5, 1 << 40, float(T), str(T), None, True):
            self.assertEqual(C.check_time(now, 0), "now", repr(now))
        for off in (-721, 841, 60.0, "60", None, False):
            self.assertEqual(C.check_time(T, off), "tz_offset_min", repr(off))


class PhoneTimeUnknownClockTest(Base):
    rtc_lost = True

    def test_applied_without_a_token_while_the_clock_is_unknown(self):
        c = self.clock
        self.assertTrue(c.phone_time(T, "America/Guayaquil", -300, False))
        self.assertTrue(c.ok)
        self.assertEqual(c.source, "phone")
        self.near(self.hal.now(), T)

    def test_applied_with_a_token_while_the_clock_is_unknown(self):
        self.assertTrue(self.clock.phone_time(T, "", 0, True))
        self.near(self.hal.now(), T)

    def test_invalid_values_are_never_applied(self):
        c = self.clock
        for now, off in ((MIN_VALID - 1, 0), (0, 0), (T, 841), (T, -721), (float(T), 0), (T, 1.5), (None, 0), (T, None)):
            self.assertFalse(c.phone_time(now, "", off, True), repr((now, off)))
            self.assertFalse(c.ok)
        self.assertEqual(self.settings.data["tz_offset_min"], 0)
        self.assertIsNone(self.saved())

    def test_no_notice_without_a_schedule(self):
        self.clock.phone_time(T, "", 0, False)
        self.assertIsNone(self.settings.data["notice"])
        self.assertIsNone(self.saved())                             # nothing changed: no flash write

    def test_clock_reset_notice_when_scheduled_feeds_were_paused(self):
        self.settings.set_schedule(True, [{"t": 420, "p": 2, "on": False}, {"t": 1110, "p": 2, "on": True}])
        self.assertTrue(self.clock.phone_time(T, "", 0, False))
        self.assertEqual(self.settings.data["notice"], "clock_reset")
        self.assertEqual(self.saved()["notice"], "clock_reset")     # saved

    def test_no_notice_when_the_schedule_is_off(self):
        self.settings.set_schedule(False, [{"t": 420, "p": 2, "on": True}])
        self.clock.phone_time(T, "", 0, True)
        self.assertIsNone(self.settings.data["notice"])
        self.assertIsNone(self.saved()["notice"])

    def test_no_notice_when_no_feed_is_enabled(self):
        self.settings.set_schedule(True, [{"t": 420, "p": 2, "on": False}])
        self.clock.phone_time(T, "", 0, True)
        self.assertIsNone(self.settings.data["notice"])

    def test_no_notice_when_ntp_sets_the_clock(self):
        self.settings.set_schedule(True, [{"t": 420, "p": 2, "on": True}])
        self.online()
        self.assertTrue(self.sync())
        self.assertIsNone(self.settings.data["notice"])
        self.assertFalse(self.clock.phone_time(self.hal.now(), "", 0, True))    # already ok: no transition
        self.assertIsNone(self.settings.data["notice"])

    def test_dst_offset_follows_an_anonymous_phone_only_with_the_time(self):
        d = self.settings.data
        d["tz"] = "Europe/Madrid"
        d["tz_offset_min"] = 60
        calls = []
        self.clock.on_offset_change = lambda a, b: calls.append((a, b))
        self.assertTrue(self.clock.phone_time(T, "Europe/Madrid", 120, False))  # applied -> trusted
        self.assertEqual(d["tz_offset_min"], 120)
        self.assertEqual(calls, [(60, 120)])
        self.assertFalse(self.clock.phone_time(T, "Europe/Madrid", 60, False))  # clock ok now: ignored
        self.assertEqual(d["tz_offset_min"], 120)
        self.assertEqual(calls, [(60, 120)])
        self.assertEqual(self.saved()["tz_offset_min"], 120)


class PhoneTimeTest(Base):
    def test_ignored_without_a_token_once_the_clock_is_ok(self):
        c = self.clock
        before = self.hal.now()
        self.assertFalse(c.phone_time(before + 5000, "", 0, False))
        self.near(self.hal.now(), before)
        self.assertEqual(c.source, "rtc")

    def test_token_corrects_a_drifted_clock_when_ntp_never_worked(self):
        c = self.clock
        now = self.hal.now()
        self.assertTrue(c.phone_time(now + 500, "", 0, True))
        self.near(self.hal.now(), now + 500)
        self.assertEqual(c.source, "phone")
        self.assertTrue(c.phone_time(self.hal.now() - 500, "", 0, True))        # backwards too
        self.near(self.hal.now(), now)

    def test_small_differences_are_left_alone(self):
        c = self.clock
        for delta in (0, 60, -60, 115, -115):
            now = self.hal.now()
            self.assertFalse(c.phone_time(now + delta, "", 0, True), str(delta))
            self.near(self.hal.now(), now)
        self.assertEqual(c.source, "rtc")
        self.assertTrue(c.phone_time(self.hal.now() + 125, "", 0, True))
        self.assertTrue(c.phone_time(self.hal.now() - 125, "", 0, True))

    def test_recent_ntp_beats_the_phone_for_24_hours(self):
        c = self.clock
        self.online()
        self.assertTrue(self.sync())
        self.assertFalse(c.phone_time(self.hal.now() + 5000, "", 0, True))
        self.assertEqual(c.source, "ntp")
        self.hal.advance(24 * HOUR - 60)
        self.assertFalse(c.phone_time(self.hal.now() + 5000, "", 0, True))
        self.hal.advance(120)                                       # no NTP success in the last 24 h
        now = self.hal.now()
        self.assertTrue(c.phone_time(now + 5000, "", 0, True))
        self.assertEqual(c.source, "phone")
        self.near(self.hal.now(), now + 5000)

    def test_stale_ntp_stamp_is_forgotten(self):
        c = self.clock
        c.last_ntp_ticks = self.hal.ticks_ms()
        self.hal.advance(25 * HOUR)
        self.assertTrue(c.phone_time(self.hal.now() + 5000, "", 0, True))
        self.assertIsNone(c.last_ntp_ticks)                         # cannot look fresh again after a ticks wrap
        c.last_ntp_ticks = self.hal.ticks_ms() + 10 ** 7            # a stamp from "the future" is not trusted
        self.assertTrue(c.phone_time(self.hal.now() + 5000, "", 0, True))

    def test_dst_same_zone_new_offset(self):
        d = self.settings.data
        d["tz"] = "America/New_York"
        d["tz_offset_min"] = -300
        calls = []
        self.clock.on_offset_change = lambda a, b: calls.append((a, b, self.saved()["tz_offset_min"]))
        applied = self.clock.phone_time(self.hal.now(), "America/New_York", -240, True)
        self.assertFalse(applied)                                   # the time itself was fine
        self.assertEqual(d["tz_offset_min"], -240)
        self.assertEqual(calls, [(-300, -240, -240)])               # told after the save
        self.assertEqual(self.saved()["tz"], "America/New_York")
        self.clock.phone_time(self.hal.now(), "America/New_York", -240, True)   # nothing new
        self.assertEqual(len(calls), 1)

    def test_dst_together_with_a_time_correction(self):
        d = self.settings.data
        d["tz"] = "America/New_York"
        d["tz_offset_min"] = -240
        calls = []
        self.clock.on_offset_change = lambda a, b: calls.append((a, b))
        now = self.hal.now()
        self.assertTrue(self.clock.phone_time(now + 3600, "America/New_York", -300, True))
        self.near(self.hal.now(), now + 3600)
        self.assertEqual(calls, [(-240, -300)])
        self.assertEqual(self.saved()["tz_offset_min"], -300)

    def test_dst_without_a_listener(self):
        self.settings.data["tz"] = "Europe/Madrid"
        self.clock.phone_time(self.hal.now(), "Europe/Madrid", 60, True)
        self.assertEqual(self.settings.data["tz_offset_min"], 60)

    def test_a_different_zone_changes_nothing(self):
        d = self.settings.data
        d["tz"] = "America/New_York"
        d["tz_offset_min"] = -300
        calls = []
        self.clock.on_offset_change = lambda a, b: calls.append((a, b))
        for tz in ("Europe/Madrid", "", "america/new_york", None, 5):
            self.clock.phone_time(self.hal.now(), tz, 60, True)
        self.assertEqual((d["tz"], d["tz_offset_min"]), ("America/New_York", -300))
        self.assertEqual(calls, [])
        self.assertIsNone(self.saved())

    def test_same_zone_same_offset_writes_nothing(self):
        d = self.settings.data
        d["tz"] = "America/Guayaquil"
        d["tz_offset_min"] = -300
        self.clock.phone_time(self.hal.now(), "America/Guayaquil", -300, True)
        self.assertIsNone(self.saved())

    def test_anonymous_client_cannot_shift_the_offset_while_the_clock_is_ok(self):
        d = self.settings.data
        d["tz"] = "America/New_York"
        d["tz_offset_min"] = -300
        calls = []
        self.clock.on_offset_change = lambda a, b: calls.append((a, b))
        self.assertFalse(self.clock.phone_time(self.hal.now(), "America/New_York", 840, False))
        self.assertEqual(d["tz_offset_min"], -300)
        self.assertEqual(calls, [])
        self.assertIsNone(self.saved())

    def test_invalid_offset_is_never_stored(self):
        d = self.settings.data
        d["tz"] = "X"
        self.assertFalse(self.clock.phone_time(self.hal.now(), "X", 900, True))
        self.assertEqual(d["tz_offset_min"], 0)

    def test_no_notice_when_an_ok_clock_is_corrected(self):
        self.settings.set_schedule(True, [{"t": 420, "p": 2, "on": True}])
        self.assertTrue(self.clock.phone_time(self.hal.now() + 5000, "", 0, True))
        self.assertIsNone(self.settings.data["notice"])


class NtpSyncTest(Base):
    rtc_lost = True

    def test_sync_against_the_simulator(self):
        hal, c = self.hal, self.clock
        self.online()
        hal.ntp_offset = 7200
        socks = []
        real = hal.udp_socket

        def udp_socket(server=False):
            socks.append(real(server))
            return socks[-1]
        hal.udp_socket = udp_socket
        k0 = hal.ticks_ms()
        self.assertTrue(self.sync())
        self.assertTrue(c.ok)
        self.assertEqual(c.source, "ntp")
        self.near(hal.now(), hal.real_now() + 7200)
        self.assertEqual(hal.udp_sent, [len(dns.build_query("pool.ntp.org", 1)), 48])
        self.assertEqual(len(socks), 1)
        self.assertTrue(socks[0].closed)
        self.assertTrue(0 <= hal.ticks_diff(c.last_ntp_ticks, k0) < 1000)

    def test_packets_and_addresses(self):
        s = self.use(Sock(good_server(T)))
        self.assertTrue(self.sync())
        (q, q_addr), (n, n_addr) = s.sent
        self.assertEqual(q_addr, ("192.168.1.1", 53))               # the router's resolver
        self.assertEqual(q[2:], dns.build_query("pool.ntp.org", 0)[2:])
        self.assertEqual(n_addr, ("203.0.113.7", 123))              # the address that came back
        self.assertEqual(len(n), 48)
        self.assertEqual(n[0], 0x1B)
        self.assertEqual(n[1:40], bytes(39))                        # only the transmit timestamp is set
        self.assertTrue(s.closed)

    def test_request_carries_a_random_nonce(self):
        seen = []
        for _ in range(6):
            s = self.use(Sock(good_server(T)))
            self.assertTrue(self.sync())
            seen.append(s.sent[1][0][40:48])
        self.assertEqual([len(n) for n in seen], [8] * 6)
        self.assertEqual(len(set(seen)), 6)
        self.assertNotIn(bytes(8), seen)

    def test_reply_that_does_not_echo_the_nonce_is_ignored(self):
        # Anyone on the LAN can send a datagram to the feeder: without the echo a made-up
        # "it is yesterday" would set the clock and make the feed times come round again.
        c = self.clock
        c.ntp_timeout_ms = 30

        def spoof(sock, data):
            if len(data) != 48:
                sock.queue.append(dns_answer(data))
                return
            wrong = bytearray(data)
            wrong[47] ^= 1                                          # one bit off is not an echo
            sock.queue += [ntp_packet(T - 86400), ntp_packet(T - 86400, req=bytes(48)),
                           ntp_packet(T - 86400, req=bytes(wrong))]
        s = self.use(Sock(spoof))
        self.assertFalse(self.sync())
        self.assertEqual(s.queue, [])                               # all three were read and dropped
        self.assertFalse(c.ok)
        self.assertEqual(c.source, "none")
        self.assertIsNone(c.last_ntp_ticks)

    def test_the_echoing_reply_wins_over_a_spoofed_one(self):
        def both(sock, data):
            if len(data) == 48:
                sock.queue += [ntp_packet(T - 86400), ntp_packet(T + 3, req=data)]
            else:
                sock.queue.append(dns_answer(data))
        self.use(Sock(both))
        self.assertTrue(self.sync())
        self.near(self.hal.now(), T + 3)

    def test_sim_reply_without_the_echo_is_ignored(self):
        self.online()
        self.hal.ntp_echo = False                                   # the simulator plays the spoofer
        self.clock.ntp_timeout_ms = 20
        self.assertFalse(self.sync())
        self.assertFalse(self.clock.ok)
        self.assertEqual(self.hal.udp_sent[-1], 48)                 # the request did go out
        self.hal.ntp_echo = True
        self.assertTrue(self.sync())
        self.assertEqual(self.clock.source, "ntp")

    def test_query_ids_are_random(self):
        ids = []
        for _ in range(6):
            s = self.use(Sock(good_server(T)))
            self.sync()
            ids.append(s.sent[0][0][:2])
        self.assertGreater(len(set(ids)), 1)

    def test_ntp_seconds_are_since_1900(self):
        self.use(Sock(good_server(1800000000)))
        self.assertTrue(self.sync())
        self.near(self.hal.now(), 1800000000)

    def test_ntp_era_rollover_in_2036(self):
        self.use(Sock(good_server(2100000000)))                     # 2036-07: the 32-bit counter wrapped
        self.assertTrue(self.sync())
        self.near(self.hal.now(), 2100000000)

    def test_replies_are_polled_for(self):
        for errno in (11, 35, 110):                                 # EAGAIN differs per port
            self.setUp()
            s = self.use(Sock(good_server(T), lag=4, errno=errno))
            self.assertTrue(self.sync())
            self.near(self.hal.now(), T)
            self.assertGreaterEqual(s.polls, 6)

    def test_defaults_are_50_ms_polls_for_2_s(self):
        c = Clock(self.hal, self.settings)
        self.assertEqual((c.tick_ms, c.ntp_timeout_ms), (50, 2000))

    def test_no_resolver_is_a_failure(self):
        made = []
        self.hal.udp_socket = lambda server=False: made.append(1)
        self.assertIsNone(self.hal.dns_server())                    # STA down
        self.assertFalse(self.sync())
        self.assertEqual(made, [])
        self.assertFalse(self.clock.ok)
        self.assertIsNone(self.clock.last_ntp_ticks)

    def test_dns_timeout(self):
        c = self.clock
        c.ntp_timeout_ms = 30
        s = self.use(Sock())
        self.assertFalse(self.sync())
        self.assertEqual(len(s.sent), 1)                            # never got to the NTP exchange
        self.assertGreater(s.polls, 3)
        self.assertTrue(s.closed)
        self.assertFalse(c.ok)
        self.assertEqual(c.source, "none")
        self.assertIsNone(c.last_ntp_ticks)

    def test_ntp_timeout(self):
        c = self.clock
        c.ntp_timeout_ms = 30

        def dns_only(sock, data):
            if len(data) != 48:
                sock.queue.append(dns_answer(data))
        s = self.use(Sock(dns_only))
        self.assertFalse(self.sync())
        self.assertEqual(len(s.sent), 2)
        self.assertTrue(s.closed)
        self.assertFalse(c.ok)

    def test_timeout_follows_the_hal_clock(self):
        c = self.clock                                              # default 2 s per exchange
        s = self.use(Sock())

        async def main():
            task = asyncio.create_task(c.ntp_sync())
            await asyncio.sleep_ms(30)
            self.assertFalse(task.done())
            self.assertFalse(s.closed)
            self.hal.advance(1)
            await asyncio.sleep_ms(10)
            self.assertFalse(task.done())                           # 1 s is not enough
            self.hal.advance(1)
            return await asyncio.wait_for_ms(task, 500)
        self.assertFalse(run(main()))
        self.assertTrue(s.closed)

    def test_sim_internet_down(self):
        self.online()
        self.hal.ntp_up = False
        self.clock.ntp_timeout_ms = 20
        self.assertFalse(self.sync())
        self.assertFalse(self.clock.ok)

    def test_stray_and_invalid_packets_are_ignored(self):
        def noisy(sock, data):
            if len(data) == 48:
                sock.queue += [b"", b"short", ntp_packet(T, req=data)[:47],
                               ntp_packet(T, 0x1B, req=data),                              # not a server reply
                               ntp_packet(-NTP_DELTA, req=data), ntp_packet(1577836800, req=data),   # zero stamp; 2020
                               ntp_packet(T + 5),                                          # not our nonce
                               ntp_packet(T + 9, req=data)]
            else:
                other = bytearray(dns_answer(data))
                other[1] ^= 0xFF                                    # reply to somebody else's query
                sock.queue += [bytes(other), b"\x00" * 5, dns_answer(data)[:20], dns_answer(data)]
        s = self.use(Sock(noisy))
        self.assertTrue(self.sync())
        self.near(self.hal.now(), T + 9)
        self.assertEqual(s.queue, [])

    def test_only_invalid_ntp_replies_time_out(self):
        self.clock.ntp_timeout_ms = 30

        def bad(sock, data):
            sock.queue.append(ntp_packet(1577836800, req=data) if len(data) == 48 else dns_answer(data))
        self.use(Sock(bad))
        self.assertFalse(self.sync())
        self.assertFalse(self.clock.ok)

    def test_send_error_is_a_failure_and_the_socket_is_closed(self):
        def boom(sock, data):
            raise OSError(113)
        s = self.use(Sock(boom))
        self.assertFalse(self.sync())
        self.assertTrue(s.closed)
        s2 = self.use(Sock(good_server(T)))                         # and the next attempt is not blocked
        self.assertTrue(self.sync())
        self.assertTrue(s2.closed)

    def test_socket_creation_error_is_a_failure(self):
        def no_socket(server=False):
            raise OSError(23)
        self.hal.dns_server = lambda: "192.168.1.1"
        self.hal.udp_socket = no_socket
        self.assertFalse(self.sync())
        self.assertFalse(self.clock.ok)

    def test_socket_is_closed_when_the_sync_is_cancelled(self):
        s = self.use(Sock())

        async def main():
            try:
                await asyncio.wait_for_ms(self.clock.ntp_sync(), 30)
            except asyncio.TimeoutError:
                return "cancelled"
        self.assertEqual(run(main()), "cancelled")
        self.assertTrue(s.closed)
        s2 = self.use(Sock(good_server(T)))
        self.assertTrue(self.sync())                                # not stuck in "syncing"
        self.assertTrue(s2.closed)

    def test_only_one_sync_at_a_time(self):
        s = self.use(Sock(good_server(T), lag=5))

        async def main():
            return await asyncio.gather(self.clock.ntp_sync(), self.clock.ntp_sync())
        self.assertEqual(run(main()), [True, False])
        self.assertEqual(len(s.sent), 2)

    def test_resync_steps_an_ok_clock(self):
        self.use(Sock(good_server(T)))
        self.assertTrue(self.sync())
        first = self.clock.last_ntp_ticks
        self.hal.advance(100)
        self.use(Sock(good_server(T + 5000)))
        self.assertTrue(self.sync())
        self.near(self.hal.now(), T + 5000)
        self.assertGreaterEqual(self.hal.ticks_diff(self.clock.last_ntp_ticks, first), 100000)

    def test_failure_keeps_the_previous_success_stamp(self):
        self.use(Sock(good_server(T)))
        self.sync()
        stamp = self.clock.last_ntp_ticks
        self.hal.dns_server = lambda: None
        self.assertFalse(self.sync())
        self.assertEqual(self.clock.last_ntp_ticks, stamp)
        self.assertTrue(self.clock.ok)
        self.assertEqual(self.clock.source, "ntp")


class NtpDueTest(Base):
    rtc_lost = True

    def fail_once(self):
        self.hal.dns_server = lambda: None
        self.assertFalse(self.sync())

    def succeed_once(self):
        self.use(Sock(good_server(self.hal.real_now())))
        self.assertTrue(self.sync())

    def due_after(self, seconds):
        """Not due one second early, due once `seconds` have passed since the last attempt."""
        c = self.clock
        self.assertFalse(c.ntp_due(False))
        self.hal.advance(seconds - 1)
        self.assertFalse(c.ntp_due(False), "due before %d s" % seconds)
        self.hal.advance(1)
        self.assertTrue(c.ntp_due(False), "not due after %d s" % seconds)
        self.assertTrue(c.ntp_due(False))                           # stays due until an attempt runs

    def test_nothing_is_due_before_the_link_comes_up(self):
        c = self.clock
        self.assertFalse(c.ntp_due(False))
        self.hal.advance(48 * HOUR)
        self.assertFalse(c.ntp_due(False))
        ok = Clock(HAL(tmpdir("clock")), self.settings)
        self.assertFalse(ok.ntp_due(False))

    def test_link_up_is_due_at_once_and_latched(self):
        c = self.clock
        self.assertTrue(c.ntp_due(True))
        self.assertTrue(c.ntp_due(False))                           # e.g. skipped while a feed was running
        self.hal.advance(500)
        self.assertTrue(c.ntp_due(False))
        self.succeed_once()
        self.assertFalse(c.ntp_due(False))

    def test_every_6_hours_after_a_success(self):
        c = self.clock
        c.ntp_due(True)
        self.succeed_once()
        self.due_after(6 * HOUR)
        self.succeed_once()
        self.due_after(6 * HOUR)

    def test_10_minutes_after_a_failure_when_the_clock_is_ok(self):
        c = self.clock
        c.ntp_due(True)
        self.succeed_once()
        self.hal.advance(6 * HOUR)
        self.assertTrue(c.ntp_due(False))
        self.fail_once()
        self.due_after(600)
        self.fail_once()
        self.due_after(600)                                         # no backoff once the clock is known
        self.succeed_once()
        self.due_after(6 * HOUR)

    def test_rtc_clock_failure_retries_after_10_minutes(self):
        hal = HAL(tmpdir("clock"))                                  # soft reset: RTC kept
        self.hal = hal
        self.clock = Clock(hal, self.settings)
        self.assertTrue(self.clock.ntp_due(True))
        self.fail_once()
        self.due_after(600)

    def test_backoff_while_the_clock_is_unknown(self):
        c = self.clock
        self.assertTrue(c.ntp_due(True))
        for wait in (30, 60, 120, 120, 120):
            self.fail_once()
            self.assertFalse(c.ok)
            self.due_after(wait)

    def test_link_up_restarts_the_backoff(self):
        c = self.clock
        c.ntp_due(True)
        for _ in range(4):
            self.fail_once()
        self.assertFalse(c.ntp_due(False))
        self.assertTrue(c.ntp_due(True))                            # the link came back
        self.fail_once()
        self.due_after(30)

    def test_phone_time_switches_to_the_10_minute_retry(self):
        c = self.clock
        c.ntp_due(True)
        self.fail_once()
        self.fail_once()
        self.fail_once()
        self.assertTrue(c.phone_time(T, "", 0, False))              # the clock is known now
        self.due_after(600)

    def test_success_after_failures_returns_to_6_hours(self):
        c = self.clock
        c.ntp_due(True)
        self.fail_once()
        self.fail_once()
        self.succeed_once()
        self.due_after(6 * HOUR)

    def test_not_due_while_a_sync_is_running(self):
        c = self.clock
        c.ntp_timeout_ms = 40
        self.use(Sock())
        seen = []

        async def main():
            task = asyncio.create_task(c.ntp_sync())
            await asyncio.sleep_ms(10)
            seen.append(c.ntp_due(False))
            seen.append(c.ntp_due(True))                            # remembered for after this attempt
            await task
            seen.append(c.ntp_due(False))
        run(main())
        self.assertEqual(seen, [False, False, True])

    def test_timeout_counts_as_an_attempt(self):
        c = self.clock
        c.ntp_timeout_ms = 20
        self.use(Sock())
        c.ntp_due(True)
        self.assertFalse(self.sync())
        self.due_after(30)
