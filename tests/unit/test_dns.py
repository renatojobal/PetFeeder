# dns.py: DNS packet helpers (pure) and the captive responder on a real UDP socket (SPEC 7).
import asyncio
import os
import socket
import unittest

from hal_sim import HAL, FakeUDP
from petfeeder import dns
from tmp_kit import port as free_port, tmpdir

AP_IP = bytes((192, 168, 4, 1))
A_REC = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04"


def query(name, qid, qtype=1, qclass=1):
    q = bytearray(dns.build_query(name, qid))
    q[-3] = qtype
    q[-1] = qclass
    return bytes(q)


def reply(q, answers, flags=b"\x81\x80", count=None):
    """A resolver's reply to query `q` carrying the raw answer records in `answers`."""
    n = len(answers) if count is None else count
    return q[:2] + flags + b"\x00\x01" + bytes((0, n)) + b"\x00\x00\x00\x00" + q[12:] + b"".join(answers)


def a_record(ip, name=b"\xc0\x0c"):
    return name + b"\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04" + bytes(ip)


def cname_record(target=b"\x03ntp\x04pool\xc0\x10"):
    return b"\xc0\x0c\x00\x05\x00\x01\x00\x00\x00\x3c" + bytes((0, len(target))) + target


class BuildQueryTest(unittest.TestCase):
    def test_wire_format(self):
        q = dns.build_query("pool.ntp.org", 0xBEEF)
        self.assertEqual(q, b"\xbe\xef\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
                            b"\x04pool\x03ntp\x03org\x00\x00\x01\x00\x01")
        self.assertTrue(isinstance(q, bytes))

    def test_id_is_16_bits_big_endian(self):
        self.assertEqual(dns.build_query("a.b", 0x0102)[:2], b"\x01\x02")
        self.assertEqual(dns.build_query("a.b", 0)[:2], b"\x00\x00")
        self.assertEqual(dns.build_query("a.b", 0xFFFF)[:2], b"\xff\xff")
        self.assertEqual(dns.build_query("a.b", 0x1FFFF)[:2], b"\xff\xff")      # masked, never an error

    def test_trailing_dot_and_single_label(self):
        self.assertEqual(dns.build_query("pool.ntp.org.", 1), dns.build_query("pool.ntp.org", 1))
        self.assertEqual(dns.build_query("petfeeder", 1)[12:], b"\x09petfeeder\x00\x00\x01\x00\x01")


class ParseReplyTest(unittest.TestCase):
    def setUp(self):
        self.q = dns.build_query("pool.ntp.org", 0x1234)

    def test_round_trip(self):
        r = reply(self.q, [a_record((203, 0, 113, 7))])
        self.assertEqual(dns.parse_a_reply(r, 0x1234), "203.0.113.7")
        self.assertEqual(dns.parse_a_reply(bytearray(r), 0x1234), "203.0.113.7")
        self.assertEqual(dns.parse_a_reply(memoryview(r), 0x1234), "203.0.113.7")

    def test_round_trip_with_the_simulator_resolver(self):
        hal = HAL(tmpdir("dns"))
        hal.ntp_up = hal.sta_connected = True
        s = FakeUDP(hal)
        s.sendto(self.q, None)
        self.assertEqual(dns.parse_a_reply(s.recvfrom(512)[0], 0x1234), "203.0.113.7")

    def test_first_address_wins(self):
        r = reply(self.q, [a_record((1, 2, 3, 4)), a_record((5, 6, 7, 8))])
        self.assertEqual(dns.parse_a_reply(r, 0x1234), "1.2.3.4")
        self.assertEqual(dns.parse_a_reply(reply(self.q, [a_record((0, 0, 0, 255))]), 0x1234), "0.0.0.255")

    def test_wrong_id(self):
        r = reply(self.q, [a_record((203, 0, 113, 7))])
        for qid in (0x1235, 0x3412, 0x0034, 0x1200, 0):
            self.assertIsNone(dns.parse_a_reply(r, qid))

    def test_truncated_at_every_length(self):
        r = reply(self.q, [cname_record(), a_record((203, 0, 113, 7))])
        self.assertEqual(dns.parse_a_reply(r, 0x1234), "203.0.113.7")
        for n in range(len(r)):
            self.assertIsNone(dns.parse_a_reply(r[:n], 0x1234), "cut at %d" % n)

    def test_cname_before_a(self):
        r = reply(self.q, [cname_record(), cname_record(b"\x01x\xc0\x0c"), a_record((198, 51, 100, 9), b"\xc0\x2e")])
        self.assertEqual(dns.parse_a_reply(r, 0x1234), "198.51.100.9")

    def test_answer_with_an_uncompressed_name(self):
        r = reply(self.q, [a_record((9, 9, 9, 9), b"\x04pool\x03ntp\x03org\x00")])
        self.assertEqual(dns.parse_a_reply(r, 0x1234), "9.9.9.9")

    def test_no_usable_answer(self):
        aaaa = b"\xc0\x0c\x00\x1c\x00\x01\x00\x00\x00\x3c\x00\x10" + bytes(16)
        chaos_a = b"\xc0\x0c\x00\x01\x00\x03\x00\x00\x00\x3c\x00\x04\x01\x02\x03\x04"
        odd_len = b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x05\x01\x02\x03\x04\x05"
        self.assertIsNone(dns.parse_a_reply(reply(self.q, []), 0x1234))
        self.assertIsNone(dns.parse_a_reply(reply(self.q, [cname_record()]), 0x1234))
        self.assertIsNone(dns.parse_a_reply(reply(self.q, [aaaa]), 0x1234))
        self.assertIsNone(dns.parse_a_reply(reply(self.q, [chaos_a]), 0x1234))
        self.assertIsNone(dns.parse_a_reply(reply(self.q, [odd_len]), 0x1234))
        self.assertEqual(dns.parse_a_reply(reply(self.q, [aaaa, a_record((7, 7, 7, 7))]), 0x1234), "7.7.7.7")

    def test_a_query_is_not_a_reply(self):
        self.assertIsNone(dns.parse_a_reply(self.q, 0x1234))
        r = reply(self.q, [a_record((1, 2, 3, 4))], flags=b"\x01\x00")          # QR clear
        self.assertIsNone(dns.parse_a_reply(r, 0x1234))

    def test_error_rcode(self):
        for rcode in (1, 2, 3, 5):
            r = reply(self.q, [a_record((1, 2, 3, 4))], flags=bytes((0x81, 0x80 | rcode)))
            self.assertIsNone(dns.parse_a_reply(r, 0x1234))

    def test_answer_count_larger_than_the_packet(self):
        r = reply(self.q, [cname_record()], count=5)
        self.assertIsNone(dns.parse_a_reply(r, 0x1234))
        r = reply(self.q, [a_record((1, 2, 3, 4))], count=5)       # the A record itself is intact
        self.assertEqual(dns.parse_a_reply(r, 0x1234), "1.2.3.4")

    def test_bad_names_never_raise(self):
        head = b"\x12\x34\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
        for tail in (b"\x40abc", b"\x3fshort", b"\xc0", b"\x05ab", b"\x00\x00\x01\x00\x01\x80", b"\x00" * 3):
            self.assertIsNone(dns.parse_a_reply(head + tail, 0x1234), repr(tail))

    def test_random_bytes_never_raise(self):
        for i in range(300):
            junk = bytearray(os.urandom(12 + i % 60))
            junk[0], junk[1] = 0x12, 0x34
            junk[2] |= 0x80
            junk[3] &= 0xF0
            junk[4] = junk[6] = 0
            junk[5] &= 3
            junk[7] &= 3
            r = dns.parse_a_reply(junk, 0x1234)
            self.assertTrue(r is None or len(r.split(".")) == 4)


class BuildReplyTest(unittest.TestCase):
    def test_a_query_gets_one_a_record(self):
        q = dns.build_query("captive.apple.com", 0xABCD)
        r = dns.build_reply(q, AP_IP)
        self.assertEqual(r[:2], b"\xab\xcd")                        # id copied
        self.assertEqual(r[2] & 0x80, 0x80)                         # a response
        self.assertEqual(r[3] & 0x0F, 0)                            # no error
        self.assertEqual(r[4:12], b"\x00\x01\x00\x01\x00\x00\x00\x00")
        self.assertEqual(r[12:len(q)], q[12:])                      # question copied
        self.assertEqual(r[len(q):], A_REC + AP_IP)                 # ttl 60, the feeder's address
        self.assertEqual(dns.parse_a_reply(r, 0xABCD), "192.168.4.1")

    def test_any_name_resolves_to_the_feeder(self):
        for name in ("connectivitycheck.gstatic.com", "x", "petfeeder.local", "a" * 63 + ".example.org"):
            r = dns.build_reply(dns.build_query(name, 7), bytes((10, 0, 0, 1)))
            self.assertEqual(dns.parse_a_reply(r, 7), "10.0.0.1", name)

    def test_recursion_desired_bit_is_echoed(self):
        q = bytearray(dns.build_query("a.b", 1))
        self.assertEqual(dns.build_reply(q, AP_IP)[2] & 0x01, 1)
        q[2] = 0
        self.assertEqual(dns.build_reply(q, AP_IP)[2] & 0x01, 0)

    def test_other_question_types_get_an_empty_answer(self):
        for qtype in (28, 65, 16, 12):                              # AAAA, HTTPS, TXT, PTR
            q = query("captive.apple.com", 0x0102, qtype)
            r = dns.build_reply(q, AP_IP)
            self.assertEqual(r[:2], b"\x01\x02")
            self.assertEqual(r[2] & 0x80, 0x80)
            self.assertEqual(r[3] & 0x0F, 0)
            self.assertEqual(r[4:12], b"\x00\x01\x00\x00\x00\x00\x00\x00")      # no records at all
            self.assertEqual(r[12:], q[12:])
            self.assertIsNone(dns.parse_a_reply(r, 0x0102))
        r = dns.build_reply(query("x.y", 5, 1, 3), AP_IP)           # class CHAOS
        self.assertEqual(r[6:8], b"\x00\x00")

    def test_edns_extras_are_dropped(self):
        q = bytearray(dns.build_query("example.com", 0x0A0B))
        q[11] = 1                                                   # one additional record (OPT)
        q.extend(b"\x00\x00\x29\x10\x00\x00\x00\x00\x00\x00\x00")
        r = dns.build_reply(bytes(q), AP_IP)
        self.assertEqual(r[4:12], b"\x00\x01\x00\x01\x00\x00\x00\x00")
        self.assertEqual(len(r), 12 + 13 + 4 + 16)
        self.assertEqual(dns.parse_a_reply(r, 0x0A0B), "192.168.4.1")

    def test_only_single_question_queries_are_answered(self):
        q = bytearray(dns.build_query("a.b", 1))
        for count in ((0, 0), (0, 2), (1, 1), (0, 255)):
            q[4], q[5] = count
            self.assertIsNone(dns.build_reply(q, AP_IP), repr(count))

    def test_responses_and_other_opcodes_are_ignored(self):
        q = bytearray(dns.build_query("a.b", 1))
        self.assertIsNone(dns.build_reply(dns.build_reply(q, AP_IP), AP_IP))    # never answers an answer
        for flags in (0x80, 0x08, 0x10, 0x28, 0x78):
            q[2] = flags
            self.assertIsNone(dns.build_reply(q, AP_IP), hex(flags))

    def test_malformed_packets_are_ignored(self):
        q = dns.build_query("pool.ntp.org", 0x1234)
        for n in range(len(q)):
            self.assertIsNone(dns.build_reply(q[:n], AP_IP), "cut at %d" % n)
        head = q[:12]
        for tail in (b"\xc0\x0c\x00\x01\x00\x01", b"\x40abcd\x00\x00\x01\x00\x01", b"\x09short\x00\x00\x01\x00\x01",
                     b"\x03abc", b""):
            self.assertIsNone(dns.build_reply(head + tail, AP_IP), repr(tail))
        self.assertIsNone(dns.build_reply(b"", AP_IP))
        self.assertIsNone(dns.build_reply(b"GET / HTTP/1.1\r\n\r\n", AP_IP))

    def test_random_bytes_never_raise(self):
        for i in range(300):
            junk = bytearray(os.urandom(1 + i % 80))
            if len(junk) > 5:
                junk[2] &= 0x01
                junk[4], junk[5] = 0, 1
            r = dns.build_reply(junk, AP_IP)
            self.assertTrue(r is None or r[:2] == bytes(junk[:2]))


class Wifi:
    ap_up = True


class ResponderTest(unittest.TestCase):
    def setUp(self):
        self.port = free_port(udp=True)
        self.hal = HAL(tmpdir("dns"), dns_port=self.port)
        self.wifi = Wifi()
        self.addr = socket.getaddrinfo("127.0.0.1", self.port)[0][-1]
        self.client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.client.setblocking(False)
        self.task = None
        self.old_tick = dns.tick_ms
        dns.tick_ms = 2

    def tearDown(self):
        dns.tick_ms = self.old_tick
        self.client.close()

    def run(self, coro):
        async def wrapped():
            self.task = asyncio.create_task(dns.serve(self.hal, self.wifi))
            try:
                await asyncio.sleep_ms(10)
                await coro
            finally:
                await self.stop()
        asyncio.new_event_loop()
        asyncio.run(wrapped())

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None

    async def ask(self, packet, wait_ms=500):
        """Send one datagram to the responder; the reply, or None after wait_ms."""
        self.client.sendto(packet, self.addr)
        for _ in range(wait_ms // 2):
            try:
                return self.client.recvfrom(512)[0]
            except OSError:
                await asyncio.sleep_ms(2)
        return None

    async def until(self, cond, ms=1000):
        """Wait (up to `ms`) for the responder task to make `cond()` true."""
        for _ in range(ms // 2):
            if cond():
                return True
            await asyncio.sleep_ms(2)
        return False

    def bound(self):
        return not self.port_is_free()

    def port_is_free(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(self.addr)
            return True
        except OSError:
            return False
        finally:
            s.close()

    def test_answers_every_a_query_with_the_ap_address(self):
        async def main():
            for i, name in enumerate(("captive.apple.com", "connectivitycheck.gstatic.com", "example.org")):
                q = dns.build_query(name, 0x4000 + i)
                r = await self.ask(q)
                self.assertIsNotNone(r, name)
                self.assertEqual(dns.parse_a_reply(r, 0x4000 + i), self.hal.ap_ip())
                self.assertEqual(r[12:len(q)], q[12:])
                self.assertEqual(r[len(q):], A_REC + AP_IP)
        self.run(main())

    def test_answers_a_burst_of_queries(self):
        async def main():
            for i in range(20):
                self.client.sendto(dns.build_query("host%d.example" % i, i), self.addr)
            got = {}
            for _ in range(500):
                try:
                    r = self.client.recvfrom(512)[0]
                    got[r[0] << 8 | r[1]] = dns.parse_a_reply(r, r[0] << 8 | r[1])
                except OSError:
                    if len(got) == 20:
                        break
                    await asyncio.sleep_ms(2)
            self.assertEqual(len(got), 20)
            for i in range(20):
                self.assertEqual(got[i], "192.168.4.1")
        self.run(main())

    def test_a_flood_gets_at_most_8_replies_per_wake_up(self):
        # FS-15: the bound that keeps a DNS flood from starving the feed. A fake socket
        # holds 20 queries from the start; wifi.ap_up is read once per wake-up, so it
        # counts them without any timing.
        test = self

        class CountingWifi:
            wakes = 0

            @property
            def ap_up(self):
                CountingWifi.wakes += 1
                return True

        class Flood:
            def __init__(self):
                self.queue = [dns.build_query("host%d.example" % i, i) for i in range(20)]
                self.sent = []                               # (wake-up number, query id)
                self.closed = False

            def bind(self, addr):
                pass

            def recvfrom(self, n):
                if not self.queue:
                    raise OSError(11)
                return self.queue.pop(0), ("192.168.4.2", 5353)

            def sendto(self, data, addr):
                test.assertEqual(dns.parse_a_reply(data, data[0] << 8 | data[1]), "192.168.4.1")
                self.sent.append((CountingWifi.wakes, data[0] << 8 | data[1]))

            def close(self):
                self.closed = True

        sock = Flood()
        self.wifi = CountingWifi()
        self.hal.udp_socket = lambda server=False: sock

        async def main():
            self.assertTrue(await self.until(lambda: len(sock.sent) == 20))
        self.run(main())
        self.assertEqual(dns._MAX_PER_TICK, 8)
        self.assertEqual([q for _, q in sock.sent], list(range(20)))      # in order, none lost
        per_wake = {}
        for wake, _ in sock.sent:
            per_wake[wake] = per_wake.get(wake, 0) + 1
        self.assertEqual([per_wake[w] for w in sorted(per_wake)], [8, 8, 4])
        self.assertEqual(sorted(per_wake), [1, 2, 3])                     # three consecutive wake-ups
        self.assertTrue(sock.closed)

    def test_non_a_question_gets_an_empty_answer(self):
        async def main():
            r = await self.ask(query("captive.apple.com", 9, 28))
            self.assertIsNotNone(r)
            self.assertEqual(r[6:8], b"\x00\x00")
        self.run(main())

    def test_malformed_packets_are_ignored_and_the_responder_survives(self):
        async def main():
            q = dns.build_query("example.org", 0x0101)
            for junk in (b"", b"\x00", b"hello there", q[:14], os.urandom(40), dns.build_reply(q, AP_IP),
                         q[:4] + b"\x00\x02" + q[6:]):
                self.assertIsNone(await self.ask(junk, 30), repr(junk))
            self.assertEqual(dns.parse_a_reply(await self.ask(q), 0x0101), "192.168.4.1")
        self.run(main())

    def test_socket_is_closed_when_the_ap_goes_down_and_reopened_after(self):
        async def main():
            q = dns.build_query("example.org", 0x0202)
            self.assertIsNotNone(await self.ask(q))
            self.assertTrue(self.bound())
            self.wifi.ap_up = False
            self.assertTrue(await self.until(self.port_is_free))    # closed, not just quiet
            self.assertIsNone(await self.ask(q, 40))
            self.wifi.ap_up = True
            self.assertTrue(await self.until(self.bound))
            self.assertEqual(dns.parse_a_reply(await self.ask(q), 0x0202), "192.168.4.1")
        self.run(main())

    def test_not_bound_while_the_ap_is_down(self):
        self.wifi.ap_up = False

        async def main():
            await asyncio.sleep_ms(20)
            self.assertTrue(self.port_is_free())
            self.assertIsNone(await self.ask(dns.build_query("example.org", 3), 30))
        self.run(main())

    def test_socket_is_closed_when_the_task_is_cancelled(self):
        async def main():
            self.assertIsNotNone(await self.ask(dns.build_query("example.org", 4)))
            await self.stop()
            self.assertTrue(self.port_is_free())
        self.run(main())

    def test_port_zero_disables_the_responder(self):
        self.hal.DNS_PORT = 0
        made = []
        real = self.hal.udp_socket

        def udp_socket(server=False):
            made.append(server)
            return real(server)
        self.hal.udp_socket = udp_socket

        async def main():
            await asyncio.sleep_ms(30)
            self.assertEqual(made, [])
        self.run(main())

    def test_uses_the_server_socket_and_ap_address_from_the_hal(self):
        made = []
        real = self.hal.udp_socket

        def udp_socket(server=False):
            made.append(server)
            return real(server)
        self.hal.udp_socket = udp_socket
        self.hal.ap_ip = lambda: "10.9.8.7"

        async def main():
            r = await self.ask(dns.build_query("example.org", 5))
            self.assertEqual(dns.parse_a_reply(r, 5), "10.9.8.7")
            self.assertEqual(made, [True])                  # one real server socket, kept open
        self.run(main())

    def test_bind_failure_is_retried_without_killing_the_task(self):
        squatter = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        squatter.bind(self.addr)

        async def main():
            await asyncio.sleep_ms(20)                      # serve() has failed to bind by now
            squatter.close()
            await asyncio.sleep_ms(30)
            self.assertTrue(self.port_is_free())            # the retry is not due yet (2 s of HAL time)
            self.hal.advance(3)
            self.assertTrue(await self.until(self.bound))
            self.assertEqual(dns.parse_a_reply(await self.ask(dns.build_query("example.org", 6)), 6), "192.168.4.1")
        try:
            self.run(main())
        finally:
            squatter.close()
