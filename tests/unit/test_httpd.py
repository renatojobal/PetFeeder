# httpd over real sockets on the unix port: parsing, the SPEC 2.1 limits, responses.
import asyncio
import binascii
import hashlib
import json
import os
import time
import unittest

from hal_sim import HAL
from petfeeder import httpd
from tmp_kit import port as free_port, tmpdir


def make_file(path, size):
    with open(path, "wb") as f:
        block = bytes(((i * 7 + i // 251) & 0xFF) for i in range(1000))
        left = size
        while left > 0:
            f.write(block[:left])
            left -= len(block)


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(512)
            if not chunk:
                break
            h.update(chunk)
    return binascii.hexlify(h.digest())


async def read_all(r, limit_ms=3000):
    out = b""
    try:
        while True:
            chunk = await asyncio.wait_for_ms(r.read(4096), limit_ms)
            if not chunk:
                break
            out += chunk
    except OSError:
        pass                    # reset by the server counts as closed
    return out


async def close(w):
    try:
        w.close()
        await w.wait_closed()
    except OSError:
        pass


class Reply:
    def __init__(self, raw):
        self.raw = raw
        head, _, self.body = raw.partition(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        self.status = int(lines[0].split(" ")[1]) if raw else 0
        self.reason = lines[0].split(" ", 2)[2] if raw else ""
        self.headers = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            self.headers[k.lower()] = v.strip()

    def json(self):
        return json.loads(self.body)


class HttpdBase(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.hal = HAL("/nonexistent-httpd-test", http_port=self.port)
        self.reqs = []
        self.reply = (200, {"ok": True}, None)
        self.srv = None

    def dispatch(self, req):
        self.reqs.append(req)
        if callable(self.reply):
            return self.reply(req)
        return self.reply

    def go(self, body):
        """Run `body()` (a coroutine function) against a live server on self.port."""
        asyncio.new_event_loop()
        self.srv = httpd.Server(self.hal, self.dispatch)
        self.assertEqual(self.srv.linger_ms, 200)
        self.srv.linger_ms = 20                                  # keeps the 4xx tests quick

        async def main():
            task = asyncio.create_task(self.srv.run())
            await asyncio.sleep_ms(10)
            try:
                await body()
            finally:
                task.cancel()
                await asyncio.sleep_ms(10)

        asyncio.run(main())

    async def open(self):
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def ask(self, *parts):
        """Send the parts as separate TCP writes, return the parsed reply."""
        r, w = await self.open()
        for i, p in enumerate(parts):
            if i:
                await asyncio.sleep_ms(30)
            w.write(p)
            await w.drain()
        rep = Reply(await read_all(r))
        await close(w)
        return rep


class HttpdRequestTest(HttpdBase):
    def test_get_with_query_and_headers(self):
        async def body():
            rep = await self.ask(b"GET /api/log?before=41&limit=10&name=a%20b+c%C3%A9&flag&x=1&x=2 HTTP/1.1\r\n"
                                 b"Host: PetFeeder.LOCAL:8080\r\nUser-Agent: test\r\n"
                                 b"Authorization: Bearer abc123def\r\nIf-None-Match: \"zz\"\r\n\r\n")
            self.assertEqual(rep.status, 200)
            self.assertEqual(rep.reason, "OK")
            self.assertEqual(rep.json(), {"ok": True})
            self.assertEqual(rep.headers["content-type"], "application/json")
            self.assertEqual(int(rep.headers["content-length"]), len(rep.body))
            self.assertEqual(rep.headers["connection"], "close")
            for name in rep.headers:
                self.assertFalse(name.startswith("access-control"), name)
        self.go(body)
        self.assertEqual(len(self.reqs), 1)
        req = self.reqs[0]
        self.assertEqual(req.method, "GET")
        self.assertEqual(req.path, "/api/log")
        self.assertEqual(req.query, {"before": "41", "limit": "10", "name": "a b cé", "flag": "", "x": "2"})
        self.assertEqual(req.host, "petfeeder.local")
        self.assertEqual(req.token, "abc123def")
        self.assertEqual(req.inm, '"zz"')
        self.assertEqual(req.body, b"")
        self.assertEqual(req.ctype, "")
        self.assertIs(req.via_ap, False)

    def test_defaults_without_optional_headers(self):
        async def body():
            await self.ask(b"GET / HTTP/1.1\r\nHost: 192.168.4.1\r\n\r\n")
            await self.ask(b"GET /x HTTP/1.0\r\n\r\n")
        self.go(body)
        req = self.reqs[0]
        self.assertEqual((req.path, req.query, req.host), ("/", {}, "192.168.4.1"))
        self.assertIsNone(req.token)
        self.assertIsNone(req.inm)
        self.assertEqual(self.reqs[1].host, "")

    def test_bearer_token_parsing(self):
        async def body():
            await self.ask(b"GET / HTTP/1.1\r\nauthorization:   bearer   tok1  \r\n\r\n")
            await self.ask(b"GET / HTTP/1.1\r\nAuthorization: Basic dXNlcg==\r\n\r\n")
            await self.ask(b"GET / HTTP/1.1\r\nAuthorization: Bearer \r\n\r\n")
        self.go(body)
        self.assertEqual([r.token for r in self.reqs], ["tok1", None, None])

    def test_via_ap_comes_from_the_hal(self):
        async def body():
            await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.hal.via_ap = True
            await self.ask(b"GET / HTTP/1.1\r\n\r\n")
        self.go(body)
        self.assertEqual([r.via_ap for r in self.reqs], [False, True])

    def test_post_json_body_split_across_writes(self):
        payload = b'{"ssid": "PERIQUITO", "password": "periquito2024", "pin": "1234"}'
        head = ("POST /api/setup HTTP/1.1\r\nHost: 192.168.4.1\r\nContent-Type: application/json\r\n"
                "Content-Length: %d\r\n\r\n" % len(payload)).encode()

        async def body():
            rep = await self.ask(head[:20], head[20:] + payload[:7], payload[7:30], payload[30:])
            self.assertEqual(rep.status, 200)
            rep = await self.ask(head + payload)                 # and all in one segment
            self.assertEqual(rep.status, 200)
            rep = await self.ask(head[:-2], b"\r\n", payload)    # terminator split from the head
            self.assertEqual(rep.status, 200)
        self.go(body)
        self.assertEqual(len(self.reqs), 3)
        for req in self.reqs:
            self.assertEqual(req.method, "POST")
            self.assertEqual(req.body, payload)
            self.assertEqual(req.ctype, "application/json")
            self.assertEqual(req.json()["ssid"], "PERIQUITO")

    def test_json_must_be_an_object(self):
        req = httpd.Request()
        for bad in (b"", b"{", b"[1, 2]", b'"x"', b"12"):
            req.body = bad
            with self.assertRaises(ValueError):
                req.json()
        req.body = b'{"a": [1]}'
        self.assertEqual(req.json(), {"a": [1]})

    def test_body_without_json_content_type_is_415(self):
        async def body():
            rep = await self.ask(b"POST /api/feed HTTP/1.1\r\nContent-Length: 2\r\n\r\n{}")
            self.assertEqual(rep.status, 415)
            rep = await self.ask(b"POST /api/feed HTTP/1.1\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\n{}")
            self.assertEqual(rep.status, 415)
            self.assertEqual(len(self.reqs), 0)
            rep = await self.ask(b"POST /api/feed HTTP/1.1\r\nContent-Type: Application/JSON; charset=utf-8\r\n"
                                 b"Content-Length: 2\r\n\r\n{}")
            self.assertEqual(rep.status, 200)
            # no body at all needs no content type
            rep = await self.ask(b"POST /api/stop HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
            self.assertEqual(rep.status, 200)
            rep = await self.ask(b"POST /api/stop HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
        self.go(body)
        self.assertEqual([r.body for r in self.reqs], [b"{}", b"", b""])


class HttpdLimitsTest(HttpdBase):
    def test_oversized_header_is_431_and_the_server_survives(self):
        async def body():
            rep = await self.ask(b"A" * 3000)
            self.assertEqual(rep.status, 431)
            self.assertEqual(rep.headers["connection"], "close")
            self.assertIn("error", rep.json())
            rep = await self.ask(b"GET /" + b"a" * 4000 + b" HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertEqual(rep.status, 431)
            self.assertEqual(len(self.reqs), 0)
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
        self.go(body)

    def test_query_keeps_the_first_pairs_and_a_long_url_is_never_refused(self):
        # NS-4: 655 two-character keys fit in one 2 KB head; parsed before auth, they
        # used to become a 655-entry dict that lives until the body has arrived.
        letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        many = "&".join(letters[i // 52] + letters[i % 52] for i in range(640))
        head = ("POST /api/unlock?" + many + " HTTP/1.1\r\nContent-Type: application/json\r\n"
                "Content-Length: 2\r\n\r\n").encode()
        self.assertGreater(len(head), 1900)
        self.assertLess(len(head), 2048)

        async def body():
            rep = await self.ask(head, b"{}")            # the body comes later: req is held meanwhile
            self.assertEqual(rep.status, 200)
            rep = await self.ask(b"GET /log?limit=3&before=9&a=1&b=2&c&d=4&&fresh=1&late=x&limit=50 HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
            rep = await self.ask(b"GET /generate_204?" + b"x" * 1900 + b" HTTP/1.1\r\nHost: a.b\r\n\r\n")
            self.assertEqual(rep.status, 200)            # one huge pair: kept, not a 400
        self.go(body)
        first, second, third = self.reqs
        self.assertEqual(httpd.MAX_QUERY, 8)
        self.assertEqual((first.path, first.body), ("/api/unlock", b"{}"))
        self.assertEqual(sorted(first.query), ["aa", "ab", "ac", "ad", "ae", "af", "ag", "ah"])
        # the 8 first pairs count (an empty one included); what follows is ignored, also a repeat
        self.assertEqual(second.query, {"limit": "3", "before": "9", "a": "1", "b": "2", "c": "", "d": "4",
                                        "fresh": "1"})
        self.assertEqual((third.path, len(third.query)), ("/generate_204", 1))

    def test_header_section_of_exactly_2048_bytes_is_accepted(self):
        def req(total):
            fixed = b"GET /edge HTTP/1.1\r\nX-Pad: \r\n\r\n"
            return fixed[:-4] + b"p" * (total - len(fixed)) + b"\r\n\r\n"

        async def body():
            self.assertEqual(len(req(2048)), 2048)
            rep = await self.ask(req(2048))
            self.assertEqual(rep.status, 200)
            rep = await self.ask(req(2049))
            self.assertEqual(rep.status, 431)
        self.go(body)
        self.assertEqual([r.path for r in self.reqs], ["/edge"])

    def test_content_length_over_2048_is_413_before_the_body(self):
        async def body():
            # only the head is sent: the answer must not wait for a body
            rep = await self.ask(b"POST /api/x HTTP/1.1\r\nContent-Type: application/json\r\nContent-Length: 5000\r\n\r\n")
            self.assertEqual(rep.status, 413)
            rep = await self.ask(b"POST /api/x HTTP/1.1\r\nContent-Type: application/json\r\nContent-Length: 2049\r\n\r\n"
                                 + b"x" * 2049)
            self.assertEqual(rep.status, 413)
            self.assertEqual(len(self.reqs), 0)
        self.go(body)

    def test_body_of_exactly_2048_bytes_with_a_full_size_head(self):
        payload = b'{"a": "' + b"y" * (2048 - 9) + b'"}'
        head = b"POST /big HTTP/1.1\r\nContent-Type: application/json\r\nContent-Length: 2048\r\nX-Pad: "
        head += b"p" * (2048 - len(head) - 4) + b"\r\n\r\n"

        async def body():
            self.assertEqual((len(head), len(payload)), (2048, 2048))
            rep = await self.ask(head + payload)
            self.assertEqual(rep.status, 200)
            rep = await self.ask(head, payload[:100], payload[100:])
            self.assertEqual(rep.status, 200)
        self.go(body)
        self.assertEqual([r.body == payload for r in self.reqs], [True, True])

    def test_chunked_and_malformed_requests_are_400(self):
        async def body():
            rep = await self.ask(b"POST /api/x HTTP/1.1\r\nContent-Type: application/json\r\n"
                                 b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")
            self.assertEqual(rep.status, 400)
            for bad in (b"GARBAGE\r\n\r\n", b"GET /\r\n\r\n", b"GET nopath HTTP/1.1\r\n\r\n", b"\r\n\r\n",
                        b"GET /\xff\xfe HTTP/1.1\r\n\r\n",
                        b"POST / HTTP/1.1\r\nContent-Length: abc\r\n\r\n",
                        b"POST / HTTP/1.1\r\nContent-Length: -5\r\n\r\n"):
                rep = await self.ask(bad)
                self.assertEqual(rep.status, 400, bad)
            self.assertEqual(len(self.reqs), 0)
        self.go(body)

    def test_options_is_405_without_cors_headers(self):
        async def body():
            rep = await self.ask(b"OPTIONS /api/feed HTTP/1.1\r\nOrigin: http://evil.example\r\n"
                                 b"Access-Control-Request-Method: POST\r\n\r\n")
            self.assertEqual(rep.status, 405)
            for name in rep.headers:
                self.assertFalse(name.startswith("access-control"), name)
            self.assertEqual(len(self.reqs), 0)
        self.go(body)

    def test_idle_socket_is_closed_at_the_receive_deadline(self):
        async def body():
            self.assertEqual((self.srv.recv_ms, self.srv.total_ms), (5000, 20000))
            self.srv.recv_ms = 100
            for first in (b"", b"GET / HTTP/1.1\r\nHost: x\r\n", b"POST / HTTP/1.1\r\nContent-Type: application/json\r\n"
                          b"Content-Length: 10\r\n\r\n{"):
                r, w = await self.open()
                t0 = time.ticks_ms()
                if first:
                    w.write(first)
                    await w.drain()
                data = await read_all(r)
                took = time.ticks_diff(time.ticks_ms(), t0)
                self.assertEqual(data, b"")
                self.assertTrue(80 <= took < 1500, took)
                await close(w)
            self.assertEqual(len(self.srv._free), 4)             # every slot came back
            self.assertEqual(len(self.reqs), 0)
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
        self.go(body)

    def test_fifth_concurrent_connection_is_closed_unread(self):
        async def body():
            self.srv.recv_ms = 2000
            held = []
            for _ in range(4):
                held.append(await self.open())
            await asyncio.sleep_ms(30)
            self.assertEqual(len(self.srv._free), 0)
            r5, w5 = await self.open()
            t0 = time.ticks_ms()
            data = await read_all(r5)
            self.assertEqual(data, b"")
            self.assertLess(time.ticks_diff(time.ticks_ms(), t0), 500)
            await close(w5)
            # the four that were let in are still served
            for r, w in held:
                w.write(b"GET /held HTTP/1.1\r\n\r\n")
                await w.drain()
                self.assertEqual(Reply(await read_all(r)).status, 200)
                await close(w)
            await asyncio.sleep_ms(20)
            self.assertEqual(len(self.srv._free), 4)
            rep = await self.ask(b"GET /after HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
        self.go(body)
        self.assertEqual([r.path for r in self.reqs], ["/held"] * 4 + ["/after"])

    def test_buffers_are_allocated_once_and_reused(self):
        async def body():
            before = sorted(id(b) for b in self.srv._free)
            chunk = id(self.srv._chunk)
            self.assertEqual([len(b) for b in self.srv._free], [2048] * 4)
            self.assertEqual(len(self.srv._chunk), 1024)
            for _ in range(6):
                await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            await self.ask(b"A" * 3000)
            self.assertEqual(sorted(id(b) for b in self.srv._free), before)
            self.assertEqual(id(self.srv._chunk), chunk)
        self.go(body)

    def test_client_that_hangs_up_early_frees_its_slot(self):
        async def body():
            for _ in range(6):
                r, w = await self.open()
                w.write(b"GET / HTT")
                await w.drain()
                await close(w)
            await asyncio.sleep_ms(50)
            self.assertEqual(len(self.srv._free), 4)
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
        self.go(body)

    def test_cancelling_serve_closes_the_listening_socket(self):
        async def body():
            pass
        self.go(body)

        async def again():
            try:
                rep = await self.ask(b"GET /dead HTTP/1.1\r\n\r\n")
                self.assertEqual(rep.raw, b"")                    # nobody is listening any more
            except OSError:
                pass
            task = asyncio.create_task(httpd.serve(self.hal, self.dispatch))    # same port binds again
            await asyncio.sleep_ms(10)
            rep = await self.ask(b"GET /again HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
            task.cancel()
            await asyncio.sleep_ms(10)
        asyncio.new_event_loop()
        asyncio.run(again())
        self.assertEqual(self.reqs[0].path, "/again")


class HttpdResponseTest(HttpdBase):
    def test_empty_payload_and_extra_headers(self):
        self.reply = (302, None, {"Location": "http://192.168.4.1/"})

        async def body():
            rep = await self.ask(b"GET /generate_204 HTTP/1.1\r\nHost: connectivitycheck.gstatic.com\r\n\r\n")
            self.assertEqual(rep.status, 302)
            self.assertEqual(rep.reason, "Found")
            self.assertEqual(rep.headers["location"], "http://192.168.4.1/")
            self.assertEqual(rep.headers["content-length"], "0")
            self.assertEqual(rep.headers["connection"], "close")
            self.assertNotIn("content-type", rep.headers)
            self.assertEqual(rep.body, b"")
        self.go(body)
        self.assertEqual(self.reqs[0].host, "connectivitycheck.gstatic.com")

    def test_list_payload_statuses_and_utf8_length(self):
        async def body():
            self.reply = (202, [1, {"pet": "Miló"}], None)
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual((rep.status, rep.reason), (202, "Accepted"))
            self.assertEqual(rep.json(), [1, {"pet": "Miló"}])
            self.assertEqual(int(rep.headers["content-length"]), len(rep.body))
            self.reply = (429, {"error": "locked", "lock_s": 60}, None)
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual((rep.status, rep.reason), (429, "Too Many Requests"))
            self.assertEqual(rep.json(), {"error": "locked", "lock_s": 60})
            self.reply = (418, {}, None)                         # not in the table: default phrase
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual((rep.status, rep.reason), (418, "OK"))
        self.go(body)

    def test_str_payload_is_sent_as_an_html_page(self):
        self.reply = (200, "<p>Miló</p>", None)

        async def body():
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
            self.assertEqual(rep.headers["content-type"], "text/html; charset=utf-8")
            self.assertEqual(rep.body, "<p>Miló</p>".encode())
            self.assertEqual(int(rep.headers["content-length"]), len(rep.body))
            self.reply = (200, {"a": "<p>"}, None)                # JSON stays JSON
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.headers["content-type"], "application/json")
        self.go(body)

    def test_dispatch_exception_is_500_and_the_server_survives(self):
        def boom(req):
            if req.path == "/boom":
                raise RuntimeError("test: dispatch failed on purpose")
            if req.path == "/bad":
                return 200                                       # not the (status, payload, headers) tuple
            return 200, {"ok": True}, None
        self.reply = boom

        async def body():
            for path in (b"/boom", b"/bad"):
                rep = await self.ask(b"GET " + path + b" HTTP/1.1\r\n\r\n")
                self.assertEqual(rep.status, 500)
                self.assertEqual(rep.json(), {"error": "internal"})
            rep = await self.ask(b"GET /fine HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 200)
            self.assertEqual(len(self.srv._free), 4)
        self.go(body)


class HttpdFileTest(HttpdBase):
    def setUp(self):
        super().setUp()
        self.dir = tmpdir("httpd")
        self.path = self.dir + "/ui.gz"
        self.reply = lambda req: (200, ("file", self.path, "ab12cd34"), None)

    def tearDown(self):
        try:
            os.remove(self.path)
        except OSError:
            pass

    async def fetch(self):
        """GET / with the body hashed as it arrives: (reply without body, body size, sha256)."""
        r, w = await self.open()
        w.write(b"GET / HTTP/1.1\r\nHost: petfeeder.local\r\n\r\n")
        await w.drain()
        head = b""
        in_body = False
        size = 0
        h = hashlib.sha256()
        try:
            while True:
                chunk = await asyncio.wait_for_ms(r.read(512), 3000)
                if not chunk:
                    break
                if not in_body:
                    head += chunk
                    cut = head.find(b"\r\n\r\n")
                    if cut < 0:
                        continue
                    in_body = True
                    chunk = head[cut + 4:]
                    head = head[:cut + 4]
                size += len(chunk)
                h.update(chunk)
        except OSError:
            pass
        await close(w)
        return Reply(head), size, binascii.hexlify(h.digest())

    def test_file_larger_than_one_chunk_is_streamed_intact(self):
        async def body():
            for size in (2500, 1024, 5000, 1):
                make_file(self.path, size)
                rep, got, sha = await self.fetch()
                self.assertEqual(rep.status, 200)
                self.assertEqual(rep.headers["content-encoding"], "gzip")
                self.assertEqual(rep.headers["content-type"], "text/html; charset=utf-8")
                self.assertEqual(rep.headers["etag"], '"ab12cd34"')
                self.assertEqual(rep.headers["cache-control"], "no-cache")
                self.assertEqual(rep.headers["connection"], "close")
                self.assertEqual(int(rep.headers["content-length"]), size)
                self.assertEqual(got, size)
                self.assertEqual(sha, file_sha(self.path))
        self.go(body)

    def test_concurrent_downloads_share_the_chunk_buffer_safely(self):
        make_file(self.path, 30000)                              # 30 chunks each, interleaved
        want = file_sha(self.path)
        got = []

        async def one():
            rep, size, sha = await self.fetch()
            got.append((rep.status, size, sha == want))

        async def body():
            await asyncio.gather(one(), one(), one())
        self.go(body)
        self.assertEqual(got, [(200, 30000, True)] * 3)

    def test_304_when_if_none_match_matches(self):
        make_file(self.path, 3000)

        async def body():
            for inm in (b'"ab12cd34"', b'W/"ab12cd34"', b'"other", "ab12cd34"'):
                rep = await self.ask(b"GET / HTTP/1.1\r\nIf-None-Match: " + inm + b"\r\n\r\n")
                self.assertEqual(rep.status, 304, inm)
                self.assertEqual(rep.body, b"")
                self.assertEqual(rep.headers["etag"], '"ab12cd34"')
                self.assertEqual(rep.headers["cache-control"], "no-cache")
                self.assertNotIn("content-encoding", rep.headers)
            rep = await self.ask(b'GET / HTTP/1.1\r\nIf-None-Match: "ffffffff"\r\n\r\n')
            self.assertEqual(rep.status, 200)
            self.assertEqual(len(rep.body), 3000)
            self.assertEqual(self.reqs[-1].inm, '"ffffffff"')
        self.go(body)

    def test_missing_file_is_404(self):
        async def body():
            rep = await self.ask(b"GET / HTTP/1.1\r\n\r\n")
            self.assertEqual(rep.status, 404)
            self.assertEqual(rep.json(), {"error": "not_found"})
        self.go(body)

    def test_stalled_download_is_cut_at_the_exchange_deadline(self):
        size = 8 * 1024 * 1024                                   # far more than the socket buffers hold
        make_file(self.path, size)

        async def body():
            self.srv.recv_ms = 100
            self.srv.total_ms = 250                              # 150 ms left for the answer
            r, w = await self.open()
            w.write(b"GET / HTTP/1.1\r\n\r\n")
            await w.drain()
            await asyncio.sleep_ms(400)                          # do not read: the server blocks in drain()
            self.assertEqual(len(self.srv._free), 4)             # ... and has given up by now
            total = 0
            try:
                while True:
                    chunk = await asyncio.wait_for_ms(r.read(4096), 2000)
                    if not chunk:
                        break
                    total += len(chunk)
            except OSError:
                pass
            self.assertLess(total, size)
            await close(w)
        self.go(body)
