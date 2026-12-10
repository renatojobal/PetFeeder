# tmp_kit.py: the unit tests' scratch directories and ports are per run (two runs at the
# same time must not share files or servers) and every test module goes through it.
import os
import socket
import unittest

import tmp_kit


class TmpKitTest(unittest.TestCase):
    def test_directories_live_under_one_root_of_this_run(self):
        d = tmp_kit.tmpdir("kit")
        self.assertEqual(d, tmp_kit.ROOT + "/kit")
        self.assertEqual(d, tmp_kit.path("kit"))
        self.assertTrue(tmp_kit.ROOT.startswith("/tmp/petfeeder-test-"))
        self.assertEqual(len(tmp_kit.ROOT), len("/tmp/petfeeder-test-") + 6)      # a random suffix
        self.assertEqual(os.listdir(d), [])

    def test_tmpdir_wipes_files_and_directories_and_path_does_not(self):
        d = tmp_kit.tmpdir("kit")
        with open(d + "/settings.json", "w") as f:
            f.write("{}")
        os.mkdir(d + "/alive.bin")                    # a directory where a file belongs
        with open(d + "/alive.bin/x", "w") as f:
            f.write("x")
        self.assertEqual(tmp_kit.path("kit"), d)      # what a "reboot" on the same data uses
        self.assertEqual(sorted(os.listdir(d)), ["alive.bin", "settings.json"])
        self.assertEqual(tmp_kit.tmpdir("kit"), d)
        self.assertEqual(os.listdir(d), [])

    def test_cleanup_removes_the_whole_root_and_is_harmless_twice(self):
        tmp_kit.tmpdir("kit")                         # makes sure the real root exists
        real = tmp_kit.ROOT
        tmp_kit.ROOT = real + "/kit-root"             # a root of our own inside it
        try:
            d = tmp_kit.tmpdir("a")
            with open(d + "/feedlog.bin", "w") as f:
                f.write("x")
            os.mkdir(tmp_kit.tmpdir("b") + "/sub")
            tmp_kit.cleanup()
            tmp_kit.cleanup()
        finally:
            tmp_kit.ROOT = real
        self.assertNotIn("kit-root", os.listdir(real))

    def test_ports_come_from_this_runs_block_and_are_never_repeated(self):
        got = [tmp_kit.port(), tmp_kit.port(udp=True), tmp_kit.port()]
        self.assertEqual(len(set(got)), 3)
        for p in got:
            self.assertTrue(tmp_kit.PORT0 <= p < tmp_kit.PORT0 + tmp_kit.PORTS, p)
        self.assertTrue(20000 <= tmp_kit.PORT0 <= 49900)

    def test_a_port_somebody_else_holds_is_skipped(self):
        nxt = tmp_kit.PORT0 + tmp_kit._used[0] % tmp_kit.PORTS
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(socket.getaddrinfo("0.0.0.0", nxt)[0][-1])
            s.listen(1)
            got = tmp_kit.port()
        finally:
            s.close()
        self.assertNotEqual(got, nxt)
        self.assertTrue(tmp_kit.PORT0 <= got < tmp_kit.PORT0 + tmp_kit.PORTS)

    def test_no_test_module_has_a_fixed_directory_or_port_of_its_own(self):
        # The names every run used to share: /tmp/petfeeder-test-<rig> and ports 182xx.
        for name in sorted(os.listdir("tests/unit")):
            if not name.endswith(".py") or name in ("tmp_kit.py", "test_tmp_kit.py"):
                continue
            with open("tests/unit/" + name) as f:
                for line in f:                        # line by line: the 400 KB heap run
                    for bad in ("/tmp/", "petfeeder-test", "= [18200]", "18261", "def tmpdir("):
                        self.assertNotIn(bad, line, "%s still has %r" % (name, bad))
