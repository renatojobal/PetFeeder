#!/usr/bin/env python3
"""Reset-tolerant serial driver for a CH340 ESP32 running MicroPython (host tool, CPython).

mpremote's raw-REPL handshake races the CH340 auto-reset on port open and fails with
"could not enter raw repl". This waits for boot, enters the raw REPL deliberately, and
then puts files, runs scripts or syncs a whole directory in ONE serial session.

One session matters: every port open is a power-on reset for the board (the CH340 pulses
EN, the RTC is lost), and three of those in a row, each less than about 6 s after the one
before, put the firmware in recovery mode (SPEC section 9). Every session therefore ends
by zeroing boot.bin.

A session interrupts the firmware (Ctrl-C) and leaves the board at the REPL: main.py is
NOT running afterwards. `reset` and `sync --reset` start it again from inside the session
with machine.reset() (a software reset: not counted by the boot counter, and the clock is
kept) and only report success once the firmware has printed its "petfeeder: boot count"
line. Without that line they exit 1: the feeder is not running.

Usage:
    espctl.py [--port P] put   <local> <remote>
    espctl.py [--port P] run   <local_script> [--fresh]
    espctl.py [--port P] cat   <remote>
    espctl.py [--port P] sync  <local_dir> [--delete-stale] [--reset] [--dry-run]
    espctl.py [--port P] reset

Port: --port, else $ESP_PORT, else /dev/cu.usbserial-0001. Needs pyserial (the mpremote
pipx venv has it: ~/.local/pipx/venvs/mpremote/bin/python tools/espctl.py ...).
"""
import argparse
import base64
import hashlib
import os
import sys
import time

try:
    import termios                      # pyserial lets termios.error out of Serial(); it is not an OSError
    PORT_ERRORS = (OSError, termios.error)
except ImportError:                     # no termios on Windows
    termios = None
    PORT_ERRORS = (OSError,)

BAUD = 115200
CHUNK = 1024                  # raw bytes per write on the board (base64 in transit)
WDT_ARMED_MS = 4500           # the firmware arms its watchdog 5 s after boot
BOOT_LINE = b"petfeeder: boot count "     # printed by micropython/main.py once the boot counter is done
BOOT_TIMEOUT = 10             # seconds from machine.reset() to that line (a normal boot needs about 1)
REMOTE_ROOT = os.environ.get("ESP_REMOTE_ROOT", "/")      # only changed by the off-device test

# Data files that belong to the feeder, never to a deploy.
PROTECTED = ("settings.json", "config.json", "feedlog.bin", "alive.bin", "boot.bin", "settings.bad")

# Helpers defined once per sync session on the board.
HELPERS = r'''
import os, gc, binascii, hashlib
def _h(p):
    try:
        f = open(p, "rb")
    except OSError:
        return "-"
    h = hashlib.sha256()
    b = bytearray(512)
    while True:
        n = f.readinto(b)
        if not n:
            break
        h.update(memoryview(b)[:n])
    f.close()
    return binascii.hexlify(h.digest()).decode()
def _mk(p):
    i = p.find("/", 1)
    while i > 0:
        try:
            os.mkdir(p[:i])
        except OSError:
            pass
        i = p.find("/", i + 1)
def _rm(p):
    try:
        os.remove(p)
        return 1
    except OSError:
        return 0
def _ls(d):
    out = []
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        p = d + "/" + n
        if os.stat(p)[0] & 0x4000:
            out.extend(_ls(p))
        else:
            out.append(p)
    return out
def _mv(t, p):
    try:
        os.rename(t, p)
    except OSError:
        os.remove(p)
        os.rename(t, p)
gc.collect()
'''


class BoardError(RuntimeError):
    pass


class Board:
    """Raw-REPL conversation over a serial-like object (read / write / reset_input_buffer)."""

    def __init__(self, ser):
        self.s = ser
        self.buf = bytearray()

    def read_until(self, marker, timeout, echo=False):
        """Bytes received before `marker` (which is consumed); the rest stays buffered."""
        end = time.time() + timeout
        shown = 0
        while True:
            i = self.buf.find(marker)
            limit = i if i >= 0 else max(shown, len(self.buf) - len(marker) + 1)
            if echo and limit > shown:
                sys.stdout.buffer.write(bytes(self.buf[shown:limit]))
                sys.stdout.buffer.flush()
                shown = limit
            if i >= 0:
                out = bytes(self.buf[:i])
                del self.buf[:i + len(marker)]
                return out
            if time.time() > end:
                raise TimeoutError("timed out waiting for %r; got: %r" % (marker, bytes(self.buf[-120:])))
            chunk = self.s.read(256)
            if chunk:
                self.buf.extend(chunk)

    def send(self, data):
        # Paced like mpremote: the board has no flow control on its REPL UART.
        for i in range(0, len(data), 256):
            self.s.write(data[i:i + 256])
            time.sleep(0.01)

    def flush_input(self):
        self.s.reset_input_buffer()
        del self.buf[:]

    def enter_raw(self, boot_wait=1.5):
        # The board resets when the port opens; let it finish booting.
        time.sleep(boot_wait)
        self.flush_input()
        for _ in range(3):
            self.s.write(b"\r\x03\x03")   # Ctrl-C twice: interrupt anything running
            time.sleep(0.2)
            self.flush_input()
            self.s.write(b"\r\x01")       # Ctrl-A: enter raw REPL
            try:
                self.read_until(b"raw REPL; CTRL-B to exit\r\n>", 3)
                return
            except TimeoutError:
                time.sleep(0.5)
        raise BoardError("could not enter raw REPL: no answer from the board, so nothing was done on it "
                         "(wrong port, or no MicroPython on the board?)")

    def soft_reset(self):
        """Fresh interpreter (clean heap, sockets closed) without running main.py."""
        self.s.write(b"\x03\x04")       # Ctrl-C drops any stray input, Ctrl-D on an empty line reboots
        self.read_until(b"soft reboot\r\n", 10)
        self.read_until(b"raw REPL; CTRL-B to exit\r\n>", 10)

    def exec(self, code, stream=False, timeout=60):
        """Run `code`; returns its stdout as text. Raw-REPL reply: OK <stdout> \\x04 <stderr> \\x04 >"""
        self.send(code.encode("utf-8") + b"\x04")
        try:
            self.read_until(b"OK", 10)
        except TimeoutError as e:
            raise BoardError("no OK from board: %s" % e)
        out = self.read_until(b"\x04", timeout, echo=stream)
        err = self.read_until(b"\x04", 10).decode("utf-8", "replace").strip()
        self.read_until(b">", 5)
        if err:
            raise BoardError("board raised:\n" + err)
        return out.decode("utf-8", "replace")

    def leave_raw(self):
        self.s.write(b"\r\x02")           # Ctrl-B: back to the friendly REPL

    def guard_watchdog(self):
        """If the interrupted firmware may have armed its watchdog, give this session 10 minutes."""
        up = int(self.exec("import time\nprint(time.ticks_ms())").strip())
        if up > WDT_ARMED_MS:
            self.exec("import machine\nmachine.WDT(timeout=600000)")
            print("note: the board had been up %.1f s, so its watchdog may be armed; it now has "
                  "10 minutes and will restart the board when it expires" % (up / 1000))

    def zero_bootcount(self):
        self.exec("with open(%r, 'wb') as _f:\n _f.write(b'\\x00')" % (REMOTE_ROOT + "boot.bin"))

    def restart(self, timeout=None):
        """machine.reset() from the raw REPL, then wait until main.py is running again.

        The chip resets while it executes the line, so the raw-REPL reply is not awaited
        (Board.exec would time out). The proof is the firmware's own boot line; returns
        the boot count it printed (None if that part was garbled). Call zero_bootcount()
        first: the port open that started this session was a counted power-on."""
        self.flush_input()
        self.send(b"import machine\nmachine.reset()\x04")
        try:
            self.read_until(BOOT_LINE, BOOT_TIMEOUT if timeout is None else timeout)
        except TimeoutError:
            tail = bytes(self.buf[-400:]).decode("utf-8", "replace").strip()
            raise BoardError(
                "the firmware did NOT start: no %r line within %d s of machine.reset().\n"
                "The feeder is not running (no feeds, no web page). Unplug it and plug it back in; if it "
                "still does not start, read the console (mpremote connect <port> repl).\n"
                "Last output from the board: %s"
                % (BOOT_LINE.decode().strip(), BOOT_TIMEOUT if timeout is None else timeout, tail or "(nothing)"))
        try:
            return int(self.read_until(b"\n", 2).split(b",")[0])
        except (TimeoutError, ValueError):
            return None


def collect(local_dir):
    """[(relative posix path, absolute local path)] for everything worth uploading."""
    out = []
    for base, dirs, files in os.walk(local_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__")
        for name in sorted(files):
            if name.startswith(".") or name.endswith((".pyc", ".tmp")):
                continue
            full = os.path.join(base, name)
            rel = os.path.relpath(full, local_dir).replace(os.sep, "/")
            if rel in PROTECTED:
                print("skip  %-28s (feeder data, never uploaded)" % rel)
                continue
            out.append((rel, full))
    return out


def other_flavour(rel):
    if rel.endswith(".mpy"):
        return rel[:-4] + ".py"
    if rel.endswith(".py"):
        return rel[:-3] + ".mpy"
    return None


def upload(board, rel, data):
    """Write one file in chunks to <name>.tmp, rename it into place, verify its sha256."""
    path = REMOTE_ROOT + rel
    board.exec("_mk(%r)\n_f = open(%r, 'wb')" % (path, path + ".tmp"))
    for i in range(0, len(data), CHUNK):
        b64 = base64.b64encode(data[i:i + CHUNK]).decode()
        board.exec("_f.write(binascii.a2b_base64(%r))" % b64)
    got = board.exec("_f.close()\n_mv(%r, %r)\nprint(_h(%r))" % (path + ".tmp", path, path)).strip()
    if got != hashlib.sha256(data).hexdigest():
        raise BoardError("%s: checksum mismatch after upload" % rel)


def sync(board, local_dir, delete_stale=False):
    """Make the board's copy of every file under local_dir identical; see the module docstring."""
    files = collect(local_dir)
    if not files:
        raise BoardError("nothing to upload in %s" % local_dir)
    board.exec(HELPERS)
    remote = board.exec("for _p in %r:\n print(_h(_p))" % [REMOTE_ROOT + r for r, _ in files]).split()
    if len(remote) != len(files):
        raise BoardError("unexpected reply to the checksum query")
    sent = same = 0
    for (rel, full), have in zip(files, remote):
        with open(full, "rb") as f:
            data = f.read()
        if have == hashlib.sha256(data).hexdigest():
            same += 1
            continue
        print("put   %-28s %6d bytes" % (rel, len(data)))
        upload(board, rel, data)
        sent += 1
    keep = set(rel for rel, _ in files)
    # The other flavour of an uploaded module would shadow it (x.py wins over x.mpy).
    doomed = set(o for o in (other_flavour(r) for r in keep) if o and o not in keep)
    if delete_stale and any(r.startswith("petfeeder/") for r in keep):
        listing = board.exec("for _p in _ls(%r):\n print(_p)" % (REMOTE_ROOT + "petfeeder"))
        for path in listing.split():
            rel = path[len(REMOTE_ROOT):]
            if rel not in keep:
                doomed.add(rel)
    removed = 0
    if doomed:
        paths = [REMOTE_ROOT + r for r in sorted(doomed)]
        gone = board.exec("for _p in %r:\n print(_rm(_p))" % paths).split()
        for rel, flag in zip(sorted(doomed), gone):
            if flag == "1":
                print("del   %s" % rel)
                removed += 1
    board.zero_bootcount()
    print("sync: %d uploaded, %d unchanged, %d removed, boot.bin zeroed" % (sent, same, removed))


def open_port(port):
    import serial                       # pyserial; imported late so --dry-run works without it
    return serial.Serial(port, BAUD, timeout=0.2)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Serial driver for the PetFeeder ESP32 (MicroPython).")
    ap.add_argument("--port", default=os.environ.get("ESP_PORT", "/dev/cu.usbserial-0001"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("put", help="copy one file to the board")
    p.add_argument("local")
    p.add_argument("remote")
    p = sub.add_parser("run", help="run a local script on the board, streaming its output")
    p.add_argument("script")
    p.add_argument("--fresh", action="store_true", help="soft-reset first (clean heap, main.py not run)")
    p = sub.add_parser("cat", help="print a file from the board")
    p.add_argument("remote")
    p = sub.add_parser("sync", help="upload a directory tree in one session")
    p.add_argument("local_dir")
    p.add_argument("--delete-stale", action="store_true",
                   help="also remove files under petfeeder/ on the board that are not in local_dir")
    p.add_argument("--reset", action="store_true",
                   help="then restart the firmware (machine.reset()) and wait for its boot line")
    p.add_argument("--dry-run", action="store_true", help="list what would be uploaded; no serial port")
    sub.add_parser("reset", help="zero boot.bin, restart the firmware and wait for its boot line")
    args = ap.parse_args(argv)

    if args.cmd == "sync" and args.dry_run:
        for rel, full in collect(args.local_dir):
            print("%-28s %6d bytes" % (rel, os.path.getsize(full)))
        return 0
    restart = args.cmd == "reset" or (args.cmd == "sync" and args.reset)

    s = open_port(args.port)
    try:
        board = Board(s)
        board.enter_raw()
        zeroed = False
        try:
            if args.cmd == "sync" or (args.cmd == "run" and args.fresh):
                board.soft_reset()
            board.guard_watchdog()
            if args.cmd == "put":
                board.exec(HELPERS)
                with open(args.local, "rb") as f:
                    data = f.read()
                upload(board, args.remote.lstrip("/"), data)
                print("wrote %s (%d bytes)" % (args.remote, len(data)))
            elif args.cmd == "cat":
                board.exec("with open(%r) as _f:\n for _l in _f:\n  print(_l, end='')" % args.remote,
                           stream=True)
            elif args.cmd == "run":
                with open(args.script) as f:
                    code = f.read()
                timeout = int(os.environ.get("ESP_RUN_TIMEOUT", "60"))
                board.exec(code, stream=True, timeout=timeout)
            elif args.cmd == "sync":
                sync(board, args.local_dir, args.delete_stale)
                zeroed = True
            elif args.cmd == "reset":
                board.zero_bootcount()    # the port open above was a counted power-on
                zeroed = True
        finally:
            if not zeroed:                # also after a failed command: this boot must not count
                try:
                    board.zero_bootcount()
                except (BoardError, TimeoutError) + PORT_ERRORS:
                    pass
        if restart:
            # Only after boot.bin is zero. A software reset from the session that already works,
            # instead of a second port open (which may wedge the CH340, or not pulse EN at all).
            count = board.restart()
            print("reset: firmware restarted and running (boot count %s)" % ("?" if count is None else count))
            if count:
                print("note: boot count %d means this restart was counted as a power-on; 0 was expected "
                      "after machine.reset()" % count)
        else:
            board.leave_raw()
            print("note: the board is at the REPL, the firmware is NOT running; start it with: "
                  "espctl.py reset", file=sys.stderr)
    finally:
        s.close()
    return 0


def cli(argv=None):
    """main() with its errors as one line on stderr and exit code 1."""
    try:
        return main(argv)
    except (BoardError, TimeoutError) + PORT_ERRORS as e:
        print("espctl: %s" % e, file=sys.stderr)
        if termios is not None and isinstance(e, termios.error):
            print("espctl: the serial adapter refused the port settings. On this CH340 that happens after "
                  "quick open/close cycles: unplug the USB cable, plug it back in and retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(cli())
