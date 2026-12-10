# Status LED codes and the selection rule (SPEC section 12).
import unittest

from petfeeder import led


class LedTest(unittest.TestCase):
    def test_codes(self):
        self.assertEqual((led.SETUP, led.CONNECTING, led.READY, led.FEEDING, led.ERROR, led.ACK),
                         (0, 1, 2, 3, 4, 5))

    def test_ready_and_connecting(self):
        self.assertEqual(led.pick("run", True, False), led.READY)
        self.assertEqual(led.pick("run", False, False), led.CONNECTING)

    def test_setup_beats_link_state(self):
        self.assertEqual(led.pick("setup", False, False), led.SETUP)
        self.assertEqual(led.pick("setup", True, False), led.SETUP)

    def test_fallback_is_error(self):
        self.assertEqual(led.pick("fallback", False, False), led.ERROR)
        # an attempt that just connected, mode not yet back to run: still the error pattern
        self.assertEqual(led.pick("fallback", True, False), led.ERROR)

    def test_feeding_beats_everything(self):
        for mode in ("setup", "run", "fallback"):
            for up in (True, False):
                self.assertEqual(led.pick(mode, up, True), led.FEEDING)

    def test_full_priority_table(self):
        # FEEDING > ERROR (fallback) > SETUP > CONNECTING (run, link down) > READY
        want = {
            ("setup", False): led.SETUP, ("setup", True): led.SETUP,
            ("run", False): led.CONNECTING, ("run", True): led.READY,
            ("fallback", False): led.ERROR, ("fallback", True): led.ERROR,
        }
        for key in want:
            self.assertEqual(led.pick(key[0], key[1], False), want[key])

    def test_pick_never_returns_ack(self):
        # ACK is shown by the app for the first 2 s of a recovery boot, not by pick()
        for mode in ("setup", "run", "fallback"):
            for up in (True, False):
                for feeding in (True, False):
                    self.assertNotEqual(led.pick(mode, up, feeding), led.ACK)
