# tmp_kit.py -- per-run scratch directories and ports for the unit tests.
#
# Every run of tests/run_unit.py gets one directory, /tmp/petfeeder-test-<random>/, with a
# sub-directory per test rig, and its own block of 100 localhost ports. Two runs at the
# same time (two terminals, CI next to a local run) therefore cannot delete each other's
# settings.json / feedlog.bin / alive.bin or talk to each other's servers. run_unit.py
# removes the directory when the run ends, so nothing piles up in /tmp.
#
# This module is not named test_*: run_unit.py keeps it loaded between test modules, which
# is what makes the directory and the port block one per run.
import os
import socket

_tok = os.urandom(3)
ROOT = "/tmp/petfeeder-test-%02x%02x%02x" % (_tok[0], _tok[1], _tok[2])
PORT0 = 20000 + ((_tok[0] << 8 | _tok[1]) % 300) * 100       # 20000, 20100 ... 49900
PORTS = 100
_used = [0]


def _wipe(d):
    """Empty the directory `d` (files and sub-directories)."""
    for name in os.listdir(d):
        p = d + "/" + name
        try:
            os.remove(p)
        except OSError:                    # a directory (some tests put one where a file belongs)
            _wipe(p)
            os.rmdir(p)


def path(name):
    """Where the rig `name` of this run lives. Nothing is created or deleted."""
    return ROOT + "/" + name


def tmpdir(name):
    """An empty data directory for the rig `name`: created, or wiped if it exists."""
    for d in (ROOT, path(name)):
        try:
            os.mkdir(d)
        except OSError:
            pass
    _wipe(path(name))
    return path(name)


def cleanup():
    """Remove everything this run created. Safe to call when nothing was created."""
    try:
        _wipe(ROOT)
        os.rmdir(ROOT)
    except OSError:
        pass


def _free(port, kind):
    s = socket.socket(socket.AF_INET, kind)
    try:
        s.bind(socket.getaddrinfo("0.0.0.0", port)[0][-1])
        return True
    except OSError:
        return False
    finally:
        s.close()


def port(udp=False):
    """A localhost port of this run's block that nobody is bound to right now. Each call
    hands out the next one, so a test never meets the leftovers of the test before it."""
    kind = socket.SOCK_DGRAM if udp else socket.SOCK_STREAM
    for _ in range(PORTS):
        p = PORT0 + _used[0] % PORTS
        _used[0] += 1
        if _free(p, kind):
            return p
    raise OSError("tmp_kit: no free port in %d..%d" % (PORT0, PORT0 + PORTS - 1))
