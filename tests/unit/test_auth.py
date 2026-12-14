# Auth: PIN hashing, lockout counter, session tokens (SPEC section 8, interface 13.1).
import binascii
import hashlib
import unittest

from hal_sim import HAL
from petfeeder.auth import Auth


class FakeSettings:
    def __init__(self):
        self.data = {
            "v": 1, "wifi": {"ssid": "", "password": ""}, "pet": "", "tz": "", "tz_offset_min": 0,
            "pin_salt": "", "pin_hash": "", "sessions": [], "portion_size": 8,
            "schedule": {"on": True, "feeds": []}, "notice": None,
        }
        self.saves = 0

    @property
    def configured(self):
        return self.data["wifi"]["ssid"] != "" and self.data["pin_hash"] != ""

    def save(self):
        self.saves += 1


class AuthBase(unittest.TestCase):
    def setUp(self):
        self.hal = HAL("/nonexistent-auth-test")
        self.s = FakeSettings()
        self.a = Auth(self.hal, self.s)
        self.a.set_pin("1234")
        self.s.saves = 0

    def wrong(self, n):
        out = None
        for _ in range(n):
            out = self.a.unlock("0000")
        return out


class AuthPinTest(AuthBase):
    def test_pin_is_stored_as_salted_sha256(self):
        d = self.s.data
        self.assertEqual(len(d["pin_salt"]), 16)                 # 8 random bytes, hex
        self.assertEqual(len(binascii.unhexlify(d["pin_salt"])), 8)
        want = binascii.hexlify(hashlib.sha256((d["pin_salt"] + "1234").encode()).digest()).decode()
        self.assertEqual(d["pin_hash"], want)
        self.assertNotIn("1234", d["pin_hash"])

    def test_set_pin_uses_a_new_salt_every_time(self):
        salt, digest = self.s.data["pin_salt"], self.s.data["pin_hash"]
        self.a.set_pin("1234")
        self.assertNotEqual(self.s.data["pin_salt"], salt)
        self.assertNotEqual(self.s.data["pin_hash"], digest)

    def test_set_pin_drops_every_session_and_saves_once(self):
        t1, _ = self.a.unlock("1234")
        t2, _ = self.a.unlock("1234", True)
        self.s.saves = 0
        self.a.set_pin("9999")
        self.assertEqual(self.s.saves, 1)
        self.assertEqual(self.s.data["sessions"], [])
        self.assertFalse(self.a.check(t1))
        self.assertFalse(self.a.check(t2))
        self.assertEqual(self.a.unlock("1234")[1], ("wrong_pin", 4))
        self.assertIsNotNone(self.a.unlock("9999")[0])

    def test_unlock_with_no_pin_set_is_a_wrong_pin(self):
        a = Auth(self.hal, FakeSettings())
        self.assertEqual(a.unlock("0000"), (None, ("wrong_pin", 4)))
        self.assertEqual(a.unlock(""), (None, ("wrong_pin", 3)))

    def test_malformed_pin_counts_as_wrong(self):
        self.assertEqual(self.a.unlock(None), (None, ("wrong_pin", 4)))
        self.assertEqual(self.a.unlock(1234), (None, ("wrong_pin", 3)))
        self.assertEqual(self.a.unlock("12345"), (None, ("wrong_pin", 2)))
        self.assertEqual(self.a.unlock("12a4"), (None, ("wrong_pin", 1)))


class AuthLockoutTest(AuthBase):
    def test_tries_left_counts_down_and_fifth_wrong_locks(self):
        for left in (4, 3, 2, 1):
            self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", left)))
            self.assertEqual(self.a.lock_s(), 0)
        self.assertEqual(self.a.unlock("0000"), (None, ("locked", 60)))
        self.assertEqual(self.a.lock_s(), 60)

    def test_correct_pin_is_refused_while_locked(self):
        self.wrong(5)
        self.hal.advance(20)
        token, err = self.a.unlock("1234")
        self.assertIsNone(token)
        self.assertEqual(err[0], "locked")
        self.assertTrue(39 <= err[1] <= 40, err)
        self.assertEqual(self.s.data["sessions"], [])

    def test_attempts_while_locked_do_not_extend_the_lock(self):
        self.wrong(5)
        self.hal.advance(30)
        self.assertEqual(self.wrong(3)[1][0], "locked")
        self.assertTrue(29 <= self.a.lock_s() <= 30)
        self.hal.advance(31)
        self.assertEqual(self.a.lock_s(), 0)

    def test_counter_survives_the_lock_each_further_wrong_pin_locks_again(self):
        self.wrong(5)
        self.hal.advance(61)
        self.assertEqual(self.a.lock_s(), 0)
        self.assertEqual(self.a.unlock("0000"), (None, ("locked", 120)))     # one wrong PIN is enough now
        self.hal.advance(119)
        self.assertEqual(self.a.unlock("1234")[1][0], "locked")
        self.hal.advance(2)
        self.assertIsNotNone(self.a.unlock("1234")[0])

    def test_each_further_lock_doubles_up_to_one_hour(self):
        # NS-2: a flat 60 s lock gave 1445 guesses a day, the whole PIN space in a week
        self.assertEqual(self.wrong(5), (None, ("locked", 60)))
        waited = 0
        for want in (120, 240, 480, 960, 1920, 3600, 3600, 3600):
            left = self.a.lock_s()
            self.hal.advance(left - 1)
            self.assertEqual(self.a.lock_s(), 1)                 # the real remaining time of this lock
            self.assertEqual(self.a.unlock("1234")[1], ("locked", 1))
            self.hal.advance(1)
            waited += left
            self.assertEqual(self.a.lock_s(), 0)
            self.assertEqual(self.a.unlock("0000"), (None, ("locked", want)))
            self.assertEqual(self.a.lock_s(), want)
        self.assertEqual(waited, 60 + 120 + 240 + 480 + 960 + 1920 + 3600 + 3600)
        self.assertEqual(self.a.change_pin("1234", "4321", None), ("locked", 3600))

    def test_lock_s_and_locked_answers_report_the_current_lock(self):
        self.wrong(5)
        self.hal.advance(61)
        self.wrong(1)                                            # 120 s
        self.hal.advance(121)
        self.wrong(1)                                            # 240 s
        self.hal.advance(100)
        self.assertEqual(self.a.lock_s(), 140)
        self.assertEqual(self.a.unlock("1234"), (None, ("locked", 140)))
        self.assertEqual(self.a.change_pin("1234", "4321", None), ("locked", 140))
        self.hal.advance(139)
        self.assertEqual(self.a.lock_s(), 1)
        self.hal.advance(1)
        self.assertEqual(self.a.lock_s(), 0)

    def test_correct_pin_ends_the_series(self):
        self.wrong(5)
        self.hal.advance(61)
        self.wrong(1)
        self.hal.advance(121)
        self.assertEqual(self.wrong(1), (None, ("locked", 240)))
        self.hal.advance(241)
        self.assertIsNotNone(self.a.unlock("1234")[0])           # unlock resets it
        for left in (4, 3, 2, 1):
            self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", left)))
        self.assertEqual(self.a.unlock("0000"), (None, ("locked", 60)))
        self.hal.advance(61)
        self.assertEqual(self.wrong(1), (None, ("locked", 120)))
        self.hal.advance(121)
        self.assertIsNone(self.a.change_pin("1234", "4321", None))   # ... and so does a PIN change
        self.assertEqual(self.wrong(5), (None, ("locked", 60)))

    def test_series_is_ram_only(self):
        self.wrong(5)
        self.hal.advance(61)
        self.assertEqual(self.wrong(1), (None, ("locked", 120)))
        self.assertEqual(self.s.saves, 0)                        # no flash write per wrong guess
        again = Auth(self.hal, self.s)                           # a reboot
        self.assertEqual(again.lock_s(), 0)
        self.assertEqual(again.unlock("0000"), (None, ("wrong_pin", 4)))

    def test_tick_wrap_guard_follows_the_current_lock_length(self):
        # A remaining time longer than the lock itself can only come from a tick counter
        # that wrapped: the lock is over. The bound is this lock's length, not the first one's.
        self.wrong(5)
        self.hal.advance(61)
        self.assertEqual(self.wrong(1), (None, ("locked", 120)))
        self.hal.advance(10)
        self.assertEqual(self.a.lock_s(), 110)                   # more than 60 left is not a wrap
        self.a._lock_at = self.hal.ticks_ms() + 5000             # "started in the future"
        self.assertEqual(self.a.lock_s(), 0)
        self.assertIsNone(self.a._lock_at)
        self.assertEqual(self.a.unlock("0000"), (None, ("locked", 240)))     # the series goes on
        self.a._lock_at = self.hal.ticks_ms() + 1
        self.assertIsNotNone(self.a.unlock("1234")[0])

    def test_correct_pin_resets_the_counter(self):
        self.wrong(3)
        self.assertIsNotNone(self.a.unlock("1234")[0])
        self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", 4)))
        # ... and also after a lock has expired
        self.wrong(4)
        self.assertEqual(self.a.lock_s(), 60)
        self.hal.advance(61)
        self.assertIsNotNone(self.a.unlock("1234")[0])
        self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", 4)))

    def test_lock_does_not_affect_token_checks(self):
        token, _ = self.a.unlock("1234")
        self.wrong(5)
        self.assertGreater(self.a.lock_s(), 0)
        self.assertTrue(self.a.check(token))

    def test_lock_s_rounds_up_and_reaches_zero(self):
        self.wrong(5)
        self.hal.advance(59)
        self.assertEqual(self.a.lock_s(), 1)
        self.hal.advance(1)
        self.assertEqual(self.a.lock_s(), 0)


class AuthSessionTest(AuthBase):
    def test_unlock_issues_a_persisted_token_and_saves(self):
        token, err = self.a.unlock("1234")
        self.assertIsNone(err)
        self.assertEqual(len(token), 32)                         # 16 random bytes, hex
        self.assertEqual(len(binascii.unhexlify(token)), 16)
        self.assertEqual(self.s.data["sessions"], [token])
        self.assertEqual(self.s.saves, 1)
        self.assertTrue(self.a.check(token))
        other, _ = self.a.unlock("1234")
        self.assertNotEqual(other, token)

    def test_check_rejects_unknown_and_empty_tokens(self):
        self.a.unlock("1234")
        self.assertFalse(self.a.check(None))
        self.assertFalse(self.a.check(""))
        self.assertFalse(self.a.check("00" * 16))
        self.assertFalse(self.a.check(123))

    def test_a_token_must_match_exactly(self):
        # FS-7: a prefix, a truncated, an extended or a re-cased token is not a token
        for volatile in (False, True):
            valid, _ = self.a.unlock("1234", volatile)
            self.assertTrue(self.a.check(valid))
            before = list(self.s.data["sessions"])
            near = [valid[:8], valid[:16], valid[:-1], valid[1:], valid + "0", "0" + valid, valid + valid,
                    valid.upper(), " " + valid, valid + " ", valid[:-1] + ("0" if valid[-1] != "0" else "1")]
            for bad in near:
                if bad != valid:                                 # .upper() of an all-digit token
                    self.assertFalse(self.a.check(bad), (volatile, bad))
            self.assertFalse(self.a.check(valid.encode()))
            self.assertEqual(self.s.data["sessions"], before)    # and none of them touched the list
            self.assertTrue(self.a.check(valid))

    def test_volatile_token_never_reaches_settings(self):
        token, err = self.a.unlock("1234", True)
        self.assertIsNone(err)
        self.assertEqual(len(token), 32)
        self.assertEqual(self.s.data["sessions"], [])
        self.assertEqual(self.s.saves, 0)
        self.assertTrue(self.a.check(token))
        self.assertEqual(self.s.data["sessions"], [])            # check() does not persist it either

    def test_drop_volatile_kills_only_ap_tokens(self):
        keep, _ = self.a.unlock("1234")
        gone, _ = self.a.unlock("1234", True)
        self.a.drop_volatile()
        self.assertFalse(self.a.check(gone))
        self.assertTrue(self.a.check(keep))

    def test_sixteen_tokens_then_the_least_recently_used_is_dropped(self):
        tokens = [self.a.unlock("1234")[0] for _ in range(16)]
        self.assertEqual(self.s.data["sessions"], tokens)
        self.s.saves = 0
        self.assertTrue(self.a.check(tokens[0]))                 # moved to the end, in RAM only
        self.assertEqual(self.s.saves, 0)
        self.assertEqual(self.s.data["sessions"], tokens[1:] + [tokens[0]])
        newest, _ = self.a.unlock("1234")
        sessions = self.s.data["sessions"]
        self.assertEqual(len(sessions), 16)
        self.assertEqual(sessions[-1], newest)
        self.assertFalse(self.a.check(tokens[1]))                # was least recently used
        self.assertTrue(self.a.check(tokens[0]))
        self.assertTrue(self.a.check(tokens[2]))

    def test_check_of_the_newest_token_keeps_the_order(self):
        tokens = [self.a.unlock("1234")[0] for _ in range(3)]
        self.assertTrue(self.a.check(tokens[2]))
        self.assertEqual(self.s.data["sessions"], tokens)

    def test_volatile_tokens_do_not_use_persisted_slots(self):
        tokens = [self.a.unlock("1234")[0] for _ in range(16)]
        ap = self.a.unlock("1234", True)[0]
        self.assertEqual(self.s.data["sessions"], tokens)
        self.assertTrue(self.a.check(ap))
        self.assertTrue(self.a.check(tokens[0]))


class AuthChangePinTest(AuthBase):
    def test_change_keeps_the_caller_and_drops_all_others(self):
        mine, _ = self.a.unlock("1234")
        other, _ = self.a.unlock("1234")
        ap, _ = self.a.unlock("1234", True)
        salt = self.s.data["pin_salt"]
        self.s.saves = 0
        self.assertIsNone(self.a.change_pin("1234", "4321", mine))
        self.assertEqual(self.s.saves, 1)
        self.assertEqual(self.s.data["sessions"], [mine])
        self.assertNotEqual(self.s.data["pin_salt"], salt)
        self.assertTrue(self.a.check(mine))
        self.assertFalse(self.a.check(other))
        self.assertFalse(self.a.check(ap))
        self.assertEqual(self.a.unlock("1234")[1], ("wrong_pin", 4))
        self.assertIsNotNone(self.a.unlock("4321")[0])

    def test_volatile_caller_stays_volatile(self):
        other, _ = self.a.unlock("1234")
        ap, _ = self.a.unlock("1234", True)
        self.assertIsNone(self.a.change_pin("1234", "4321", ap))
        self.assertEqual(self.s.data["sessions"], [])
        self.assertTrue(self.a.check(ap))
        self.assertFalse(self.a.check(other))
        self.a.drop_volatile()
        self.assertFalse(self.a.check(ap))

    def test_wrong_current_shares_the_counter_with_unlock(self):
        mine, _ = self.a.unlock("1234")
        self.wrong(2)
        self.assertEqual(self.a.change_pin("0000", "4321", mine), ("wrong_pin", 2))
        self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", 1)))
        self.assertEqual(self.a.change_pin("0000", "4321", mine), ("locked", 60))
        self.assertEqual(self.a.unlock("1234")[1][0], "locked")
        # a locked change is refused even with the right current PIN, and changes nothing
        self.assertEqual(self.a.change_pin("1234", "4321", mine)[0], "locked")
        self.hal.advance(61)
        self.assertEqual(self.a.unlock("4321")[1], ("locked", 120))   # still the old PIN; one wrong locks again
        self.hal.advance(121)
        self.assertIsNotNone(self.a.unlock("1234")[0])
        self.assertTrue(self.a.check(mine))

    def test_correct_current_resets_the_counter(self):
        mine, _ = self.a.unlock("1234")
        self.wrong(3)
        self.assertIsNone(self.a.change_pin("1234", "4321", mine))
        self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", 4)))

    def test_invalid_new_pin_changes_nothing_and_costs_no_try(self):
        mine, _ = self.a.unlock("1234")
        digest = self.s.data["pin_hash"]
        self.s.saves = 0
        for bad in ("123", "12345", "abcd", "", None, 1234):
            self.assertEqual(self.a.change_pin("1234", bad, mine), ("invalid", "new"))
            self.assertEqual(self.a.change_pin("0000", bad, mine), ("invalid", "new"))
        self.assertEqual(self.s.data["pin_hash"], digest)
        self.assertEqual(self.s.saves, 0)
        self.assertEqual(self.a.unlock("0000"), (None, ("wrong_pin", 4)))
