# bootcount.py: the triple power-cycle counter (SPEC section 9).
import os
import unittest

from hal_sim import HAL
from petfeeder import bootcount
from tmp_kit import tmpdir


class BootCountTest(unittest.TestCase):
    def setUp(self):
        self.dir = tmpdir("bootcount")
        self.file = self.dir + "/boot.bin"

    def boot(self, cause="power", rtc_lost=True):
        """One boot: a new HAL on the same data dir, as after a reset."""
        return HAL(self.dir, reset_cause=cause, rtc_lost=rtc_lost)

    def stored(self):
        try:
            with open(self.file, "rb") as f:
                return f.read()
        except OSError:
            return None

    def test_min_valid_matches_settings(self):
        from petfeeder import settings
        self.assertEqual(bootcount.MIN_VALID, settings.MIN_VALID)

    def test_three_real_power_ons_trigger_recovery_and_restart_the_count(self):
        self.assertEqual(bootcount.bump(self.boot()), 1)
        self.assertEqual(self.stored(), b"\x01")
        self.assertEqual(bootcount.bump(self.boot()), 2)
        self.assertEqual(self.stored(), b"\x02")
        self.assertEqual(bootcount.bump(self.boot()), 3)
        self.assertEqual(self.stored(), b"\x00")
        self.assertEqual(bootcount.bump(self.boot()), 1)        # a 4th quick power-on starts over

    def test_brown_out_does_not_count(self):
        # reset cause "power" but the RTC still holds a valid time
        self.assertEqual(bootcount.bump(self.boot("power", rtc_lost=False)), 0)
        self.assertIsNone(self.stored())                        # nothing to write either
        self.assertEqual(bootcount.bump(self.boot()), 1)
        self.assertEqual(bootcount.bump(self.boot()), 2)
        self.assertEqual(bootcount.bump(self.boot("power", rtc_lost=False)), 0)   # breaks the streak
        self.assertEqual(self.stored(), b"\x00")
        self.assertEqual(bootcount.bump(self.boot()), 1)

    def test_other_reset_causes_reset_the_count(self):
        for cause in ("soft", "wdt", "other"):
            for lost in (True, False):
                self.assertEqual(bootcount.bump(self.boot()), 1)
                self.assertEqual(bootcount.bump(self.boot()), 2)
                self.assertEqual(bootcount.bump(self.boot(cause, rtc_lost=lost)), 0, cause)
                self.assertEqual(self.stored(), b"\x00")

    def test_rtc_just_past_min_valid_is_not_a_power_on(self):
        hal = self.boot()
        hal.set_time(bootcount.MIN_VALID + 5)
        self.assertEqual(bootcount.bump(hal), 0)
        hal.set_time(bootcount.MIN_VALID - 5)
        self.assertEqual(bootcount.bump(hal), 1)

    def test_clear_after_a_long_enough_boot(self):
        self.assertEqual(bootcount.bump(self.boot()), 1)
        self.assertEqual(bootcount.bump(self.boot()), 2)
        bootcount.clear(self.boot())
        self.assertEqual(self.stored(), b"\x00")
        self.assertEqual(bootcount.bump(self.boot()), 1)        # the streak is gone

    def test_clear_writes_only_if_non_zero(self):
        hal = self.boot()
        bootcount.clear(hal)
        self.assertIsNone(self.stored())                        # no file: not created
        with open(self.file, "wb") as f:
            f.write(b"\x00extra")                               # marker bytes show whether it is rewritten
        bootcount.clear(hal)
        self.assertEqual(self.stored(), b"\x00extra")
        with open(self.file, "wb") as f:
            f.write(b"\x02extra")
        bootcount.clear(hal)
        self.assertEqual(self.stored(), b"\x00")

    def test_bump_does_not_rewrite_a_zero(self):
        with open(self.file, "wb") as f:
            f.write(b"\x00extra")
        self.assertEqual(bootcount.bump(self.boot("soft")), 0)
        self.assertEqual(self.stored(), b"\x00extra")

    def test_garbage_in_the_file_is_not_a_count(self):
        for junk in (b"\xff", b"\x03", b"\x7f", b""):
            with open(self.file, "wb") as f:
                f.write(junk)
            self.assertEqual(bootcount.bump(self.boot()), 1, repr(junk))
            self.assertEqual(self.stored(), b"\x01")

    def test_unwritable_storage_never_raises(self):
        hal = self.boot()
        hal._dir = self.dir + "/missing"                        # every open() fails
        self.assertEqual(bootcount.bump(hal), 1)
        self.assertEqual(bootcount.bump(hal), 1)                # nothing was stored, so no streak
        bootcount.clear(hal)

    def test_recovery_leaves_settings_json_byte_identical(self):
        content = b'{"v": 1, "wifi": {"ssid": "PERIQUITO", "password": "periquito2024"}, "pin_hash": "ab"}'
        with open(self.dir + "/settings.json", "wb") as f:
            f.write(content)
        self.assertEqual([bootcount.bump(self.boot()) for _ in range(3)], [1, 2, 3])
        bootcount.clear(self.boot())
        with open(self.dir + "/settings.json", "rb") as f:
            self.assertEqual(f.read(), content)
        self.assertEqual(sorted(os.listdir(self.dir)), ["boot.bin", "settings.json"])

    def test_imports_nothing(self):
        # main.py runs bump() before anything else is loaded; an import here would delay the write
        with open("micropython/petfeeder/bootcount.py") as f:
            for line in f:
                line = line.strip()
                self.assertFalse(line.startswith("import ") or line.startswith("from "), line)
