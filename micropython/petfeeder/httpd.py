# httpd.py -- minimal async HTTP/1.1 server (SPEC 2.1 limits, interface 13.1).
#
# Generic: it knows nothing about the app. One request per connection, at most 4 at a
# time, each parsed inside one of 4 preallocated 2 KB buffers. dispatch(req) is a plain
# function returning (status, payload, headers); everything else is handled here.
# payload: dict/list -> JSON, None -> empty body, ("file", path, etag) -> the gzipped UI
# file, str -> an HTML page.
import asyncio
import gc
import json
import os
import sys

MAX_ACTIVE = 4
BUF_SIZE = 2048        # limit for the header section and, separately, for the body
CHUNK = 1024           # file streaming chunk
MAX_QUERY = 8          # query pairs kept per request (the API reads three: fresh, before, limit)

_REASONS = {200: "OK", 202: "Accepted", 302: "Found", 304: "Not Modified", 400: "Bad Request",
            401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
            409: "Conflict", 413: "Payload Too Large", 415: "Unsupported Media Type",
            429: "Too Many Requests", 431: "Request Header Fields Too Large",
            500: "Internal Server Error"}
_HEX = "0123456789abcdefABCDEF"
_WANTED = (b"host", b"authorization", b"content-type", b"content-length", b"transfer-encoding",
           b"if-none-match")


def _unquote(s):
    """Minimal query decoding: '+' and %XX. Anything malformed is kept as it came."""
    if "%" not in s and "+" not in s:
        return s
    parts = s.replace("+", " ").split("%")
    out = bytearray(parts[0].encode())
    for p in parts[1:]:
        if len(p) >= 2 and p[0] in _HEX and p[1] in _HEX:
            out.append(int(p[:2], 16))
            out.extend(p[2:].encode())
        else:
            out.extend(b"%")
            out.extend(p.encode())
    try:
        return str(out, "utf-8")
    except UnicodeError:
        return s


class Request:
    def __init__(self):
        self.method = ""
        self.path = ""
        self.query = {}
        self.host = ""
        self.token = None
        self.ctype = ""          # media type only, lower case; "" when the header is absent
        self.body = b""
        self.via_ap = False
        self.inm = None

    def json(self):
        obj = json.loads(self.body)        # ValueError on bad JSON, also on an empty body
        if not isinstance(obj, dict):
            raise ValueError("object expected")
        return obj


class Server:
    def __init__(self, hal, dispatch):
        self.hal = hal
        self.dispatch = dispatch
        self.recv_ms = 5000      # the whole request must be in by then
        self.total_ms = 20000    # ... and the whole exchange finished by then
        self.linger_ms = 200     # see _linger
        self._free = [bytearray(BUF_SIZE) for _ in range(MAX_ACTIVE)]
        self._chunk = bytearray(CHUNK)

    async def run(self):
        srv = await asyncio.start_server(self._client, "0.0.0.0", self.hal.HTTP_PORT)
        try:
            await srv.wait_closed()        # runs until this task is cancelled
        finally:
            srv.close()

    async def _client(self, r, w):
        if not self._free:
            # All 4 slots busy: hang up without reading, the UI retries on its own.
            await self._close(w)
            return
        buf = self._free.pop()
        try:
            req = Request()
            err = await asyncio.wait_for_ms(self._receive(r, w, buf, req), self.recv_ms)
            await asyncio.wait_for_ms(self._respond(r, w, buf, req, err), self.total_ms - self.recv_ms)
        except (OSError, asyncio.TimeoutError):
            pass                # too slow or gone: nothing useful left to say
        except Exception as e:
            sys.print_exception(e)
        finally:
            self._free.append(buf)
            await self._close(w)
            gc.collect()

    async def _close(self, w):
        try:
            w.close()
            await w.wait_closed()
        except Exception:
            pass

    # -- request ----------------------------------------------------------------
    async def _receive(self, r, w, buf, req):
        """Fill `req` from the socket. Returns 0, or the status httpd answers by itself."""
        mv = memoryview(buf)
        n = 0
        end = -1
        while end < 0:
            if n >= BUF_SIZE:
                return 431
            got = await r.readinto(mv[n:])
            if got == 0:
                raise OSError("closed")
            if got:
                start = max(0, n - 3)
                n += got
                end = buf.find(b"\r\n\r\n", start, n)
        try:
            clen = self._parse(buf, mv, end, req)
        except ValueError:      # includes UnicodeError
            return 400
        if clen < 0:
            return -clen
        req.via_ap = bool(self.hal.is_ap_peer(w.get_extra_info("peername")))
        # body: whatever came with the head moves to the front, the rest is read behind it
        have = min(n - (end + 4), clen)
        if have > 0:
            mv[0:have] = mv[end + 4:end + 4 + have]
        while have < clen:
            got = await r.readinto(mv[have:clen])
            if got == 0:
                raise OSError("closed")
            have += got or 0
        if clen:
            req.body = bytes(mv[:clen])
        return 0

    def _parse(self, buf, mv, end, req):
        """Request line + headers (buf[:end]). Returns Content-Length, or minus an HTTP status."""
        eol = buf.find(b"\r\n", 0, end + 2)
        line = str(mv[:eol], "utf-8").split(" ")
        if len(line) != 3 or not line[0] or not line[1].startswith("/"):
            return -400
        req.method = line[0]
        target = line[1]
        q = target.find("?")
        if q >= 0:
            # Bounded: this runs before auth and `req` lives until the body is in, so a
            # head stuffed with hundreds of pairs must not become a dict that large. The
            # rest of a long query is ignored, never refused (captive clients send any URL).
            pairs = target[q + 1:].split("&", MAX_QUERY)
            if len(pairs) > MAX_QUERY:
                pairs.pop()                # the unsplit tail
            for pair in pairs:
                if pair:
                    eq = pair.find("=")
                    if eq < 0:
                        req.query[_unquote(pair)] = ""
                    else:
                        req.query[_unquote(pair[:eq])] = _unquote(pair[eq + 1:])
            target = target[:q]
        req.path = target
        # only the few headers we care about are turned into objects
        clen = 0
        chunked = False
        pos = eol + 2
        while pos < end:
            eol = buf.find(b"\r\n", pos, end + 2)
            colon = buf.find(b":", pos, eol)
            if colon > pos:
                name = bytes(mv[pos:colon]).lower()
                if name in _WANTED:
                    val = str(mv[colon + 1:eol], "utf-8").strip()
                    if name == b"host":
                        val = val.lower()
                        port = val.rfind(":")
                        req.host = val[:port] if port >= 0 else val
                    elif name == b"authorization":
                        if val[:7].lower() == "bearer ":
                            req.token = val[7:].strip() or None
                    elif name == b"content-type":
                        req.ctype = val.split(";")[0].strip().lower()
                    elif name == b"content-length":
                        if not val.isdigit():
                            return -400
                        clen = int(val)
                    elif name == b"transfer-encoding":
                        chunked = True
                    else:
                        req.inm = val
            pos = eol + 2
        if req.method == "OPTIONS":
            return -405
        if chunked:
            return -400
        if clen > BUF_SIZE:
            return -413
        if clen and req.ctype != "application/json":
            return -415
        return clen

    # -- response ---------------------------------------------------------------
    async def _respond(self, r, w, buf, req, err):
        if err:
            body = json.dumps({"error": _REASONS[err].lower().replace(" ", "_")})
            await self._send(w, err, body, None)
            await self._linger(r, buf)
            return
        ctype = "application/json"
        try:
            status, payload, headers = self.dispatch(req)
            if isinstance(payload, str):
                ctype = "text/html; charset=utf-8"     # a ready-made page, sent as it is
            elif payload is not None and not isinstance(payload, tuple):
                payload = json.dumps(payload)
        except Exception as e:
            sys.print_exception(e)
            status, payload, headers = 500, '{"error": "internal"}', None
        if isinstance(payload, tuple):
            await self._send_file(w, req, payload[1], payload[2], headers)
        else:
            await self._send(w, status, payload, headers, ctype)

    def _head(self, status, headers, length):
        head = "HTTP/1.1 %d %s\r\nConnection: close\r\nContent-Length: %d\r\n" % (
            status, _REASONS.get(status, "OK"), length)
        if headers:
            for k in headers:
                head += "%s: %s\r\n" % (k, headers[k])
        return head

    async def _send(self, w, status, body, headers, ctype="application/json"):
        """`body` is the finished text (JSON unless `ctype` says otherwise) or None. One write, one drain."""
        if body is None:
            out = (self._head(status, headers, 0) + "\r\n").encode()
        else:
            body = body.encode()
            out = (self._head(status, headers, len(body))
                   + "Content-Type: " + ctype + "\r\n\r\n").encode() + body
        w.write(out)
        await w.drain()

    async def _send_file(self, w, req, path, etag, headers):
        tag = '"%s"' % etag.strip('"')
        cache = "ETag: %s\r\nCache-Control: no-cache\r\n" % tag
        if req.inm is not None and (tag in req.inm or req.inm == etag):
            w.write((self._head(304, headers, 0) + cache + "\r\n").encode())
            await w.drain()
            return
        try:
            size = os.stat(path)[6]
            f = open(path, "rb")
        except OSError:
            await self._send(w, 404, '{"error": "not_found"}', None)
            return
        try:
            w.write((self._head(200, headers, size) + cache
                     + "Content-Type: text/html; charset=utf-8\r\nContent-Encoding: gzip\r\n\r\n").encode())
            await w.drain()
            # One chunk buffer for every connection: Stream.write() either sends at once
            # or copies what is left, so nothing of ours is referenced across the await.
            mv = memoryview(self._chunk)
            while True:
                n = f.readinto(self._chunk)
                if not n:
                    break
                w.write(mv[:n])
                await w.drain()
        finally:
            f.close()

    async def _linger(self, r, buf):
        # We answered without reading the whole request. Closing a socket that still has
        # unread input makes the TCP stack send a reset, which can destroy the answer on
        # its way to the client, so swallow what is left for a moment first.
        try:
            for _ in range(16):
                if not await asyncio.wait_for_ms(r.readinto(buf), self.linger_ms):
                    break
        except Exception:
            pass


def serve(hal, dispatch):
    """Coroutine: serve HTTP on hal.HTTP_PORT until cancelled."""
    return Server(hal, dispatch).run()
