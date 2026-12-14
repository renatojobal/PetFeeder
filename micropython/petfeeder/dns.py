# dns.py -- captive-portal DNS responder + the DNS packet helpers shared with the NTP lookup.
#
# While the feeder's own AP is up, every name a phone asks for resolves to the feeder, which
# is what makes the phone open the setup page by itself. The same packet code builds the one
# A query clock.ntp_sync() sends to the home router (no blocking getaddrinfo on the ESP32).
import asyncio

tick_ms = 100                 # poll period of the responder; tests lower it
TTL = 60
_MAX_PER_TICK = 8             # packets answered per wake-up, so a flood cannot starve the feed


def build_query(name, qid):
    """A recursive A/IN query for `name` with the 16-bit id `qid`."""
    q = bytearray(12)
    q[0] = (qid >> 8) & 0xFF
    q[1] = qid & 0xFF
    q[2] = 0x01                # RD
    q[5] = 1                   # one question
    for label in name.split("."):
        if label:
            b = label.encode()
            q.append(len(b))
            q.extend(b)
    q.extend(b"\x00\x00\x01\x00\x01")
    return bytes(q)


def _skip_name(buf, i):
    # Index just past the name starting at i, or -1 if it runs off the packet.
    n = len(buf)
    while i < n:
        c = buf[i]
        if c == 0:
            return i + 1
        if c & 0xC0 == 0xC0:   # compression pointer: two bytes, ends the name
            return i + 2 if i + 2 <= n else -1
        if c & 0xC0:
            return -1
        i += 1 + c
    return -1


def parse_a_reply(buf, qid):
    """The first IPv4 address ("a.b.c.d") in a reply to query `qid`, or None."""
    n = len(buf)
    if n < 12 or buf[0] != (qid >> 8) & 0xFF or buf[1] != qid & 0xFF:
        return None
    if not buf[2] & 0x80 or buf[3] & 0x0F:      # not a reply, or an error rcode
        return None
    i = 12
    for _ in range(buf[4] << 8 | buf[5]):
        i = _skip_name(buf, i)
        if i < 0 or i + 4 > n:
            return None
        i += 4
    for _ in range(buf[6] << 8 | buf[7]):
        i = _skip_name(buf, i)
        if i < 0 or i + 10 > n:
            return None
        rdlen = buf[i + 8] << 8 | buf[i + 9]
        if i + 10 + rdlen > n:
            return None
        # CNAME records come first when pool.ntp.org is an alias: skip to the A record
        if buf[i] == 0 and buf[i + 1] == 1 and buf[i + 2] == 0 and buf[i + 3] == 1 and rdlen == 4:
            return "%d.%d.%d.%d" % (buf[i + 10], buf[i + 11], buf[i + 12], buf[i + 13])
        i += 10 + rdlen
    return None


def build_reply(query, ip4):
    """Captive answer to `query` (bytes): one A record `ip4` (4 bytes), or None to stay silent.

    Only standard queries with exactly one question are answered. A question that is not
    A/IN (AAAA, HTTPS, ...) gets the same header with zero answers, so the phone falls back
    to the A lookup at once instead of waiting for a timeout.
    """
    n = len(query)
    if n < 17 or query[2] & 0xF8 or query[4] != 0 or query[5] != 1:
        return None                              # a response, another opcode, or not 1 question
    end = 12
    while end < n and query[end]:
        if query[end] & 0xC0:
            return None                          # no compression in a question
        end += 1 + query[end]
    end += 5                                     # root label + qtype + qclass
    if end > n:
        return None
    a = query[end - 4] == 0 and query[end - 3] == 1 and query[end - 2] == 0 and query[end - 1] == 1
    r = bytearray(query[:end])                   # id + question; EDNS extras are dropped
    r[2] = 0x84 | (query[2] & 0x01)              # QR, AA, RD as asked
    r[3] = 0x80                                  # RA, rcode 0
    r[6] = r[8] = r[9] = r[10] = r[11] = 0
    r[7] = 1 if a else 0
    if a:
        # name = pointer to the question, type A, class IN, ttl, rdlength 4
        r.extend(b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00")
        r.append(TTL)
        r.extend(b"\x00\x04")
        r.extend(ip4)
    return bytes(r)


def _close(sock):
    try:
        sock.close()
    except OSError:
        pass


async def serve(hal, wifi):
    """Captive DNS task: bound only while wifi.ap_up (and never when hal.DNS_PORT is 0)."""
    sock = None
    ip4 = None
    failed_at = None           # ticks of the last bind failure (retried every 2 s)
    try:
        while True:
            if wifi.ap_up and hal.DNS_PORT:
                if sock is None and (failed_at is None
                                     or hal.ticks_diff(hal.ticks_ms(), failed_at) >= 2000):
                    try:
                        sock = hal.udp_socket(server=True)
                        sock.bind(hal.sockaddr("0.0.0.0", hal.DNS_PORT))
                        ip4 = bytes([int(x) for x in hal.ap_ip().split(".")])
                        failed_at = None
                    except OSError as e:
                        print("dns: bind failed:", repr(e))
                        if sock is not None:
                            _close(sock)
                        sock = None
                        failed_at = hal.ticks_ms()
                if sock is not None:
                    for _ in range(_MAX_PER_TICK):
                        try:
                            data, addr = sock.recvfrom(512)
                        except OSError:
                            break                # nothing (more) to read
                        reply = build_reply(data, ip4)
                        if reply is not None:
                            try:
                                sock.sendto(reply, addr)
                            except OSError:
                                pass             # the client went away; it will ask again
            elif sock is not None:
                _close(sock)
                sock = None
            await asyncio.sleep_ms(tick_ms)
    finally:
        if sock is not None:
            _close(sock)
