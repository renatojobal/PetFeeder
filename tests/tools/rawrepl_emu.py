# Raw-REPL emulator for tests/tools/test_espctl.py (runs on the MicroPython unix port and
# talks over stdin/stdout like a board talks over the serial line), with a fake machine.reset().
#   - every executed snippet is appended to $EMU_LOG (one repr per line), so the test can check ORDER
#   - machine.reset() "reboots": depending on $EMU_BOOT it prints the firmware boot line (reading and
#     clearing boot.bin like bootcount.bump does for a non-power reset), nothing, or a traceback.
import os, sys
inp = sys.stdin.buffer
out = sys.stdout.buffer
ROOT = os.getenv("EMU_ROOT")
LOG = os.getenv("EMU_LOG")
MODE = os.getenv("EMU_BOOT") or "ok"


class _Reset(BaseException):
    pass


class _Machine:
    @staticmethod
    def reset():
        raise _Reset()


sys.modules["machine"] = _Machine


def log(what):
    with open(LOG, "a") as f:
        f.write(repr(what) + "\n")


def boot():
    out.write(b"ets Jul 29 2019 12:21:46\r\n\r\nrst:0xc (SW_CPU_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\r\n")
    if MODE == "silent":
        return
    if MODE == "crash":
        out.write(b"Traceback (most recent call last):\r\n  File \"main.py\", line 5, in <module>\r\n"
                  b"ImportError: no module named 'petfeeder.hal_esp32'\r\nMicroPython v1.28.0\r\n>>> ")
        return
    try:
        with open(ROOT + "boot.bin", "rb") as f:
            old = f.read(1)[0]
    except (OSError, IndexError):
        old = 0
    n = 0                                   # reset cause "other": not counted, the count is cleared
    if MODE == "counted":                   # as if the reset had been a power-on after all
        n = old + 1
    with open(ROOT + "boot.bin", "wb") as f:
        f.write(bytes((0 if n >= 3 else n,)))
    log("BOOT old=%d" % old)
    out.write(b"petfeeder: boot count %d, counter done at 412 ms\r\n" % n)


g = {"__name__": "__main__"}
raw = False
buf = bytearray()
while True:
    c = inp.read(1)
    if not c:
        break
    c = c[0]
    if not raw:
        if c == 1:
            raw = True
            buf = bytearray()
            out.write(b"raw REPL; CTRL-B to exit\r\n>")
    elif c == 1:
        out.write(b"raw REPL; CTRL-B to exit\r\n>")
    elif c == 2:
        raw = False
        log("LEAVE_RAW")
        out.write(b"\r\nMicroPython emu\r\n>>> ")
    elif c == 3:
        buf = bytearray()
    elif c == 4 and not buf:
        g = {"__name__": "__main__"}          # soft reset: fresh globals, back in the raw REPL
        log("SOFT_RESET")
        out.write(b"OK\r\nMPY: soft reboot\r\nraw REPL; CTRL-B to exit\r\n>")
    elif c == 4:
        out.write(b"OK")
        code = str(buf, "utf-8")
        log(code[:200])
        buf = bytearray()
        try:
            exec(code, g)
        except _Reset:
            raw = False                       # the chip restarted: no raw-REPL reply at all
            boot()
        except Exception as e:
            out.write(b"\x04")
            sys.print_exception(e, sys.stdout)
            out.write(b"\x04>")
        else:
            out.write(b"\x04\x04>")
    else:
        buf.append(c)
