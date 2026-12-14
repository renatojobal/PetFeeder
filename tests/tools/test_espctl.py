#!/usr/bin/env python3
"""Host-side test of tools/espctl.py: no board, no serial port.

    python3 tests/tools/test_espctl.py [tools-dir]

espctl is driven against rawrepl_emu.py, a raw-REPL emulator running on the MicroPython
unix port, through pipes. What is checked is the end of a deploy (review finding ESP-4):
boot.bin is zeroed and THEN the firmware is restarted with machine.reset(); success is
reported only after the firmware's boot line came back; a board that stays silent or
crashes at boot is exit 1 with a clear message; a wedged serial adapter (termios.error)
is one line and exit 1. Takes about 5 s (two cases wait out a 1 s boot timeout).
"""
import atexit, contextlib, io, os, select, shutil, subprocess, sys, tempfile, termios
HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools")
MICROPYTHON = os.environ.get("MICROPYTHON", "micropython")
TMP = tempfile.mkdtemp(prefix="petfeeder-espctl-")
atexit.register(shutil.rmtree, TMP, True)
BOARD = os.path.join(TMP, "board")
LOCAL = os.path.join(TMP, "local")
LOG = os.path.join(TMP, "emu.log")
for d in (BOARD, LOCAL):
    os.makedirs(d)
os.environ["ESP_REMOTE_ROOT"] = BOARD + "/"
os.environ["EMU_ROOT"] = BOARD + "/"
os.environ["EMU_LOG"] = LOG
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)
import espctl
espctl.WDT_ARMED_MS = 1 << 62      # the unix port has no machine.WDT
HAS_RESET = hasattr(espctl.Board, "restart")
CLI = getattr(espctl, "cli", None)

class PipeSerial:
    closed = 0
    def __init__(self):
        self.p = subprocess.Popen([MICROPYTHON, os.path.join(HERE, "rawrepl_emu.py")],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    def read(self, n):
        r, _, _ = select.select([self.p.stdout], [], [], 0.05)
        return os.read(self.p.stdout.fileno(), n) if r else b""
    def write(self, data):
        self.p.stdin.write(data)
    def reset_input_buffer(self):
        while self.read(4096):
            pass
    def close(self):
        PipeSerial.closed += 1
        self.p.stdin.close(); self.p.wait(5)

def put(rel, data, root=LOCAL):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)

def boot_bin():
    return open(os.path.join(BOARD, "boot.bin"), "rb").read()

def events():
    return [eval(l) for l in open(LOG).read().splitlines()] if os.path.exists(LOG) else []

espctl.open_port = lambda port: PipeSerial()
_real_enter = espctl.Board.enter_raw
espctl.Board.enter_raw = lambda self, boot_wait=0: _real_enter(self, 0)

def run(mode, *argv):
    """(exit code, stdout, stderr, snippets the board executed in order)"""
    os.environ["EMU_BOOT"] = mode
    if os.path.exists(LOG):
        os.remove(LOG)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = (CLI or espctl.main)(list(argv))
        except SystemExit as e:
            rc = e.code
        except Exception as e:                       # what the __main__ handler would not catch
            rc = "UNCAUGHT %s: %s" % (type(e).__name__, e)
    return rc, out.getvalue(), err.getvalue(), events()

def index(ev, needle):
    hits = [i for i, e in enumerate(ev) if needle in e]
    assert hits, "%r never reached the board; got %r" % (needle, ev)
    return hits[-1]

put("main.py", b"print('main')\n")
put("petfeeder/__init__.mpy", b"M\x06\x03" + os.urandom(60))
put("petfeeder/motor.mpy", os.urandom(3000))

print("--- 1. sync --reset: uploads, zeroes boot.bin, THEN machine.reset(), success after the boot line")
put("boot.bin", b"\x02", BOARD)
rc, out, err, ev = run("ok", "sync", LOCAL, "--delete-stale", "--reset")
print("   rc=%r" % rc); print("   " + out.strip().replace("\n", "\n   "))
assert rc == 0, (rc, out, err)
z, r, b = index(ev, "boot.bin"), index(ev, "machine.reset()"), index(ev, "BOOT old=")
assert z < r < b, "order wrong: zero=%d reset=%d boot=%d" % (z, r, b)
assert ev[b] == "BOOT old=0", "boot.bin was not zero when the firmware restarted: %r" % ev[b]
assert r == len(ev) - 2, "something was sent to the board after machine.reset(): %r" % ev[r:]
assert "LEAVE_RAW" not in ev
assert "boot.bin zeroed" in out and "firmware restarted and running (boot count 0)" in out, out
assert out.index("boot.bin zeroed") < out.index("firmware restarted")
assert boot_bin() == b"\x00"

print("--- 2. sync without --reset: board left at the REPL, no machine.reset(), stderr says so")
rc, out, err, ev = run("ok", "sync", LOCAL, "--delete-stale")
assert rc == 0 and not [e for e in ev if "machine.reset()" in e] and ev[-1] == "LEAVE_RAW", (rc, ev)
assert "firmware restarted" not in out and "NOT running" in err, (out, err)
print("   rc=0, stderr: " + err.strip())

print("--- 3. sync --reset, the boot line never arrives: exit 1, clear message, no 'done'")
espctl.BOOT_TIMEOUT = 1.0
for mode in ("silent", "crash"):
    put("boot.bin", b"\x01", BOARD)
    rc, out, err, ev = run(mode, "sync", LOCAL, "--reset")
    print("   [%s] rc=%r stderr: %s" % (mode, rc, err.strip().replace("\n", "\n      ")))
    assert rc == 1, rc
    assert "firmware restarted" not in out, out
    assert "did NOT start" in err and "not running" in err, err
    assert index(ev, "boot.bin") < index(ev, "machine.reset()")
    assert boot_bin() == b"\x00"
    if mode == "crash":
        assert "ImportError" in err, "the board's traceback must be shown"

print("--- 4. reset: zeroes boot.bin, THEN machine.reset(), success only after the boot line")
espctl.BOOT_TIMEOUT = 10
put("boot.bin", b"\x02", BOARD)                 # two counted power-ons (this session's port open is one)
rc, out, err, ev = run("ok", "reset")
print("   rc=%r stdout: %s" % (rc, out.strip()))
assert rc == 0 and "firmware restarted and running (boot count 0)" in out, (rc, out, err)
z, r, b = index(ev, "boot.bin"), index(ev, "machine.reset()"), index(ev, "BOOT old=")
assert z < r < b and ev[b] == "BOOT old=0", ev
assert boot_bin() == b"\x00"

print("--- 5. reset, the boot line never arrives: exit 1 and no success message")
espctl.BOOT_TIMEOUT = 1.0
rc, out, err, ev = run("silent", "reset")
print("   rc=%r stdout=%r stderr: %s" % (rc, out.strip(), err.strip().replace("\n", "\n      ")))
assert rc == 1 and out.strip() == "" and "did NOT start" in err, (rc, out, err)

print("--- 6. reset counted as a power-on after all: still success, with a note")
espctl.BOOT_TIMEOUT = 10
put("boot.bin", b"\x00", BOARD)
rc, out, err, ev = run("counted", "reset")
assert rc == 0 and "boot count 1" in out and "counted as a power-on" in out, (rc, out, err)
print("   " + out.strip().replace("\n", "\n   "))

print("--- 7. the port is closed in every case; sync --reset --dry-run opens no port")
n = PipeSerial.closed
rc, out, err, ev = run("ok", "sync", LOCAL, "--reset", "--dry-run")
assert rc == 0 and PipeSerial.closed == n and "main.py" in out and ev == [], (rc, out, ev)
assert n == 7, n                                 # one close per session above

print("--- 8. wedged port (termios.error on open): one line and exit 1, for every command")
def wedged(port):
    raise termios.error(22, "Invalid argument")
espctl.open_port = wedged
for argv in (["reset"], ["sync", LOCAL, "--reset"], ["cat", "x"]):
    rc, out, err, ev = run("ok", *argv)
    print("   %-8s rc=%r stderr: %s" % (argv[0], rc, err.strip().splitlines()[0] if err.strip() else ""))
    assert rc == 1 and "Invalid argument" in err and "unplug the USB cable" in err, (rc, err)
print("ran 8 espctl cases, all ok")
