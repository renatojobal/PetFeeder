# The simulator HAL is the reference for the HAL contract (SPEC section 3); pin its behaviour.
import os
import time
import unittest

from hal_sim import HAL
from tmp_kit import tmpdir


class HalSimTest(unittest.TestCase):
    def setUp(self):
        self.hal = HAL(tmpdir("hal"), motor_speed=1000)
        self.hal.connect_ms = 20

    def wait_status(self):
        for _ in range(100):
            s = self.hal.sta_status()
            if s != "connecting":
                return s
            time.sleep_ms(5)
        return "connecting"

    def test_clock_moves(self):
        t0, k0 = self.hal.now(), self.hal.ticks_ms()
        self.hal.advance(3600)
        self.assertGreaterEqual(self.hal.now() - t0, 3600)
        self.assertGreaterEqual(self.hal.ticks_diff(self.hal.ticks_ms(), k0), 3600000)
        self.hal.set_time(1800000000)
        self.assertAlmostEqual(self.hal.now(), 1800000000, delta=1)

    def test_rtc_lost_reports_year_2000(self):
        hal = HAL(tmpdir("hal2"), rtc_lost=True, reset_cause="power")
        self.assertLess(hal.now(), 1767225600)
        self.assertEqual(hal.reset_cause(), "power")

    def test_scan_drops_bad_ssids(self):
        names = [n[0] for n in self.hal.wifi_scan()]
        self.assertIn("PERIQUITO", names)
        self.assertIn("<img src=x onerror=1>", names)
        self.assertNotIn("", names)
        self.assertEqual(len(names), 5)

    def test_attempt_scoped_status(self):
        hal = self.hal
        self.assertEqual(hal.sta_status(), "idle")
        hal.sta_connect("PERIQUITO", "nope-nope")
        self.assertEqual(hal.sta_status(), "connecting")
        self.assertIsNone(hal.wifi_scan())                 # refused mid-connect
        self.assertEqual(self.wait_status(), "wrong_password")
        self.assertEqual(hal.sta_status(), "wrong_password")   # terminal value stays
        hal.sta_connect("PERIQUITO", "periquito2024")
        self.assertEqual(hal.sta_status(), "connecting")       # no stale result from the last attempt
        self.assertEqual(self.wait_status(), "connected")
        self.assertEqual(hal.sta_ip(), "192.168.1.223")
        hal.link = False
        self.assertEqual(hal.sta_status(), "failed")
        hal.sta_disconnect()
        self.assertEqual(hal.sta_status(), "idle")
        hal.sta_connect("NOPE", "x")
        self.assertEqual(self.wait_status(), "not_found")

    def test_motor_counts(self):
        hal = self.hal
        hal.stepper_init(19, 21, 22, 23)
        hal.step_burst(-1, 8, 1200)
        hal.step_burst(1, 3, 1200)
        self.assertEqual((hal.back, hal.fwd, hal.released), (8, 3, False))
        hal.stepper_release()
        self.assertTrue(hal.released)

    def test_fake_ntp(self):
        hal = self.hal
        s = hal.udp_socket()
        with self.assertRaises(OSError):
            s.recvfrom(64)
        hal.sta_connect("PERIQUITO", "periquito2024")
        self.wait_status()
        hal.ntp_up = True
        hal.ntp_offset = 5
        s.sendto(bytearray(48), None)
        data, _ = s.recvfrom(64)
        import struct
        secs = struct.unpack_from("!I", data, 40)[0] - 2208988800
        self.assertAlmostEqual(secs, hal.real_now() + 5, delta=1)
