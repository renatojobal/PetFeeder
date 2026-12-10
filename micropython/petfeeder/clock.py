# clock.py -- wall clock state, timezone math and the async NTP client (SPEC section 5).
#
# Every timestamp is Unix seconds UTC; local time is ts + tz_offset_min * 60. The ESP32
# has no battery: after a power-on the clock is unknown (ok = False) until NTP or the
# owner's phone sets it. All time comes from the injected HAL, never from `time`, and
# the civil-date math is our own, so the same code runs on the simulator.
import asyncio
import struct

from . import dns
from .settings import MIN_VALID

MAX_VALID = 4102444800        # 2100-01-01: later than this is a broken phone, not a time
NTP_HOST = "pool.ntp.org"
_NTP_DELTA = 2208988800       # seconds from 1900 (NTP) to 1970 (Unix)
_DAY_MS = 86400000


def days_from_civil(y, m, d):
    """Days since 1970-01-01 of the proleptic Gregorian date y-m-d."""
    if m <= 2:
        y -= 1
    era = y // 400
    yoe = y - era * 400
    doy = (153 * (m - 3 if m > 2 else m + 9) + 2) // 5 + d - 1
    return era * 146097 + yoe * 365 + yoe // 4 - yoe // 100 + doy - 719468


def civil_from_days(n):
    """(y, m, d) for a day count since 1970-01-01."""
    z = n + 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    return (yoe + era * 400 + (1 if m <= 2 else 0), m, d)


def check_time(now, off):
    """Validation of POST /api/time: None, or the offending field."""
    if type(now) is not int or now < MIN_VALID or now > MAX_VALID:
        return "now"
    if type(off) is not int or off < -720 or off > 840:
        return "tz_offset_min"
    return None


def _ntp_unix(data, nonce):
    # Transmit timestamp of a server reply as Unix seconds, or None. A server copies
    # the request's transmit timestamp into its originate field (bytes 24..31); ours
    # is random, so a reply that does not echo it answers somebody else's question.
    if len(data) < 48 or data[0] & 0x07 != 4 or data[24:32] != nonce:
        return None
    secs = struct.unpack_from("!I", data, 40)[0]
    if secs == 0:
        return None
    if secs < 0x80000000:      # NTP era 1 (after 2036-02-07): the counter has wrapped
        secs += 0x100000000
    unix = secs - _NTP_DELTA
    return unix if unix > MIN_VALID else None


class Clock:
    def __init__(self, hal, settings):
        self.hal = hal
        self.settings = settings
        # The RTC survives soft, watchdog and brown-out resets; a power-on leaves it at 2000.
        self.ok = hal.now() > MIN_VALID
        self.source = "rtc" if self.ok else "none"
        self.last_ntp_ticks = None
        self.on_offset_change = None
        self.tick_ms = 50              # NTP reply poll period
        self.ntp_timeout_ms = 2000     # per exchange (DNS lookup, then NTP)
        self._syncing = False
        self._want = False             # link came up: sync as soon as possible
        self._try_ticks = None         # when the last attempt ended
        self._fails = 0                # consecutive failed attempts

    def now(self):
        return self.hal.now()

    def set(self, unix, source):
        self.hal.set_time(unix)
        self.ok = True
        self.source = source

    def local(self, ts=None):
        if ts is None:
            ts = self.hal.now()
        ts += self.settings.data["tz_offset_min"] * 60
        y, mo, d = civil_from_days(ts // 86400)
        s = ts % 86400
        return (y, mo, d, s // 3600, s // 60 % 60, s % 60)

    def day_start(self, ts=None):
        if ts is None:
            ts = self.hal.now()
        off = self.settings.data["tz_offset_min"] * 60
        loc = ts + off
        return loc - loc % 86400 - off

    # -- phone time ---------------------------------------------------------
    def _ntp_recent(self):
        t = self.last_ntp_ticks
        if t is None:
            return False
        age = self.hal.ticks_diff(self.hal.ticks_ms(), t)
        if 0 <= age < _DAY_MS:
            return True
        # Forget a stale success: ticks wrap after ~12 days on the ESP32 and the old
        # stamp would look fresh again.
        self.last_ntp_ticks = None
        return False

    def phone_time(self, now, tz, off, authed):
        """POST /api/time (already validated by the API). Returns whether the time was applied."""
        if check_time(now, off) is not None:
            return False
        d = self.settings.data
        was_ok = self.ok
        applied = not was_ok
        if was_ok and authed and not self._ntp_recent():
            diff = now - self.hal.now()
            applied = diff > 120 or diff < -120
        if applied:
            self.set(now, "phone")
        dirty = False
        old = d["tz_offset_min"]
        # DST: same zone, new offset. An anonymous AP client may not move the schedule
        # while the clock is fine, so this needs a token or a request we just trusted.
        shifted = (authed or applied) and tz == d["tz"] and off != old
        if shifted:
            d["tz_offset_min"] = off
            dirty = True
        if applied and not was_ok and d["notice"] != "clock_reset":
            sch = d["schedule"]
            if sch["on"]:
                for f in sch["feeds"]:
                    if f["on"]:
                        # scheduled feeds were paused while the time was unknown: tell the owner
                        d["notice"] = "clock_reset"
                        dirty = True
                        break
        if dirty:
            self.settings.save()
        if shifted and self.on_offset_change:
            self.on_offset_change(old, off)
        return applied

    # -- NTP ----------------------------------------------------------------
    def ntp_due(self, sta_up_edge):
        """Should housekeeping start ntp_sync() now? Called about once per second.

        Link up -> at once. Afterwards every 6 h; 10 min after a failure; and while the
        clock is unknown 30 s, 60 s, then every 2 min after each failed attempt.
        """
        hal = self.hal
        recent = self._ntp_recent()        # also ages out a stale success
        if sta_up_edge:
            self._want = True              # latched until ntp_sync() actually runs
            self._fails = 0
        if self._syncing:
            return False
        if self._want:
            return True
        if self._try_ticks is None:
            return False                   # never tried: wait for the link
        since = hal.ticks_diff(hal.ticks_ms(), self._try_ticks)
        if since < 0:
            return True
        if not self.ok:
            f = self._fails
            return since >= (30000 if f <= 1 else 60000 if f == 2 else 120000)
        if self._fails:
            return since >= 600000
        return not recent or hal.ticks_diff(hal.ticks_ms(), self.last_ntp_ticks) >= 21600000

    async def _ask(self, sock, packet, addr, qid):
        # Send one datagram and poll for its answer: an IP when qid is given (DNS),
        # else Unix seconds (NTP, matched by the nonce in the request). None on timeout.
        hal = self.hal
        sock.sendto(packet, addr)
        t0 = hal.ticks_ms()
        while True:
            try:
                data = sock.recvfrom(512)[0]
            except OSError:
                data = None                # nothing yet (the errno differs per port)
            if data:
                r = _ntp_unix(data, packet[40:48]) if qid is None else dns.parse_a_reply(data, qid)
                if r is not None:
                    return r               # anything else is a stray packet: keep waiting
            if hal.ticks_diff(hal.ticks_ms(), t0) >= self.ntp_timeout_ms:
                return None
            await asyncio.sleep_ms(self.tick_ms)

    async def ntp_sync(self):
        """One NTP attempt (resolve, then query). Sets the clock and returns True on success."""
        if self._syncing:
            return False
        self._syncing = True
        self._want = False
        hal = self.hal
        sock = None
        done = False
        try:
            server = hal.dns_server()
            if server:
                sock = hal.udp_socket()
                b = hal.random_bytes(2)
                qid = b[0] << 8 | b[1]
                ip = await self._ask(sock, dns.build_query(NTP_HOST, qid), hal.sockaddr(server, 53), qid)
                if ip:
                    # LI 0, version 3, mode 3 (client); the transmit timestamp is a nonce
                    req = b"\x1b" + bytes(39) + bytes(hal.random_bytes(8))
                    unix = await self._ask(sock, req, hal.sockaddr(ip, 123), None)
                    if unix:
                        self.set(unix, "ntp")
                        self.last_ntp_ticks = hal.ticks_ms()
                        done = True
        except OSError as e:
            print("ntp:", repr(e))         # no route, socket trouble: a failure like a timeout
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self._syncing = False
            self._try_ticks = hal.ticks_ms()
            if done:
                self._fails = 0
            elif self._fails < 9:
                self._fails += 1
        return done
