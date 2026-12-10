# WiFi manager: setup / run / fallback transitions, connect jobs, scan rules (SPEC section 7).
# The fallback-mode tests are in test_wifi_fallback.py, which uses this file's harness.
#
# Time is moved with hal.advance(); the manager runs as a real task with tick_ms = 0 and the
# tests wait for a number of state machine passes, never for wall-clock time.
import asyncio
import json
import unittest

from hal_sim import HAL
from petfeeder.wifi import Wifi

SAVED = ("PERIQUITO", "periquito2024")
HANG = 10000000          # connect_ms that never resolves within a test


class FakeSettings:
    def __init__(self, configured=True):
        self.data = {
            "v": 1, "wifi": {"ssid": "", "password": ""}, "pet": "", "tz": "", "tz_offset_min": 0,
            "pin_salt": "", "pin_hash": "", "sessions": [], "portion_size": 8,
            "schedule": {"on": True, "feeds": []}, "notice": None,
        }
        if configured:
            self.data["wifi"] = {"ssid": SAVED[0], "password": SAVED[1]}
            self.data["pin_salt"] = "00" * 8
            self.data["pin_hash"] = "ab" * 32
        self.saves = 0

    @property
    def configured(self):
        return self.data["wifi"]["ssid"] != "" and self.data["pin_hash"] != ""

    def save(self):
        self.saves += 1


def pending(ssid=SAVED[0], password=SAVED[1]):
    return {"ssid": ssid, "password": password, "pet": "Milo", "tz": "America/Guayaquil",
            "tz_offset_min": -300, "pin": "1234", "now": 1796313600}


class WifiBase(unittest.TestCase):
    configured = True
    recovery = False

    def setUp(self):
        self.hal = HAL("/nonexistent-wifi-test")
        self.hal.connect_ms = 300
        self.hal.scan_ms = 0
        self.s = FakeSettings(self.configured)
        self.w = Wifi(self.hal, self.s, self.recovery)
        self.assertEqual(self.w.tick_ms, 250)
        self.w.tick_ms = 0
        self.n = 0
        self.commits = []
        self.ap_downs = 0
        self.w.on_commit = self.commit
        self.w.on_ap_down = self.ap_down
        step = self.w.step

        def counted():
            step()
            self.n += 1
        self.w.step = counted

    def commit(self, p):
        # what app.py does: settings from the pending setup, then auth.set_pin() saves once
        self.commits.append(dict(p))
        self.s.data["wifi"] = {"ssid": p["ssid"], "password": p["password"]}
        self.s.data["pin_hash"] = "cd" * 32
        self.s.save()

    def ap_down(self):
        self.ap_downs += 1

    def go(self, body):
        asyncio.new_event_loop()

        async def main():
            task = asyncio.create_task(self.w.run())
            try:
                await body()
            finally:
                task.cancel()
        asyncio.run(main())

    async def ticks(self, n=3):
        target = self.n + n
        while self.n < target:
            await asyncio.sleep_ms(0)

    async def fwd(self, seconds, n=3):
        self.hal.advance(seconds)
        await self.ticks(n)

    # assertions used all over, kept short
    def kicks(self, n):
        self.assertEqual(self.hal.sta_kicks, n)

    def state(self, want):
        self.assertEqual(self.w.status()["state"], want)

    def mode(self, want):
        self.assertEqual(self.w.mode, want)

    def radio(self, want):
        self.assertEqual(self.hal.sta_status(), want)

    def ap(self, want):
        self.assertEqual((self.w.ap_up, self.hal.ap_on), (want, want))

    def up(self, want):
        self.assertEqual(self.w.sta_up, want)

    def tries(self, want):
        self.assertEqual(self.hal._attempt[:2] if self.hal._attempt else None, want)

    async def attempt(self):
        """A connect job's next attempt: let it start (1 s delay or pause), then let it end."""
        await self.fwd(1.1)
        await self.fwd(1)

    def script(self, results):
        """Make the fake radio end the next attempts with these results, in order."""
        self.hal._resolve = lambda ssid, password: results.pop(0)

    def trying(self):
        return self.hal._attempt[:2] if self.hal._attempt else None

    async def into_fallback(self):
        """Boot with the router gone and walk into fallback; returns right after a retry started."""
        self.hal.link = False
        await self.ticks()
        await self.fwd(121)
        self.mode("fallback")
        k = self.hal.sta_kicks
        while self.hal.sta_kicks == k:
            await self.fwd(5)
        await self.fwd(1)                    # that attempt has ended (not_found)
        return self.hal.sta_kicks


class WifiSetupModeTest(WifiBase):
    configured = False

    def test_scans_once_before_the_ap_starts_and_never_connects(self):
        seen = []
        ap_start = self.hal.ap_start
        wifi_init = self.hal.wifi_init

        def spy_ap(ssid):
            seen.append(("ap", self.hal.scan_count))
            ap_start(ssid)

        def spy_init(name):
            seen.append(("init", name))
            wifi_init(name)
        self.hal.ap_start = spy_ap
        self.hal.wifi_init = spy_init
        self.mode("setup")           # known before the task runs
        self.state("idle")

        async def body():
            await self.ticks()
            self.assertEqual(seen, [("init", "petfeeder"), ("ap", 1)])
            self.ap(True)
            self.assertTrue(self.hal.ap_on)
            self.assertEqual(self.hal.ap_ssid, "PetFeeder-3F2A")
            self.assertEqual(self.w.ap_ssid, "PetFeeder-3F2A")
            for _ in range(20):
                await self.fwd(30)
            self.kicks(0)
            self.assertEqual(self.hal.scan_count, 1)
            self.mode("setup")
            self.up(False)
            self.ap(True)
            self.assertIsNone(self.w.offline_s())
            self.assertIsNone(self.w.connect_result)
            self.assertFalse(self.w.has_pending())
            self.assertEqual(self.w.status(), {"state": "idle", "ssid": "", "ip": None, "host": "petfeeder.local"})
            self.w.retry()                               # nothing saved to retry in setup
            self.w.begin_connect("VECINOS", "vecinos123")   # re-pick is for run / fallback only
            await self.fwd(5)
            self.kicks(0)
        self.go(body)
        self.go(body)                                    # a restarted task does not init twice
        self.assertEqual(len(seen), 2)

    def test_setup_connect_commits_and_the_ap_stops_five_minutes_later(self):
        async def body():
            await self.ticks()
            p = pending()
            self.w.begin_setup(p)
            self.assertTrue(self.w.has_pending())
            self.state("connecting")
            self.assertEqual(self.w.connect_result, {"state": "connecting", "ssid": "PERIQUITO", "ip": None})
            await self.fwd(0.8)
            self.kicks(0)      # the attempt starts 1 s after the request
            await self.fwd(0.3)
            self.kicks(1)
            self.tries(SAVED)
            self.assertEqual(self.commits, [])
            await self.fwd(1)
            self.assertEqual(self.commits, [p])
            self.assertEqual(self.commits[0]["age_s"], 2)    # how old the request (and its `now`) is by then
            self.assertEqual(self.s.saves, 1)
            self.mode("run")
            self.up(True)
            self.assertFalse(self.w.has_pending())
            self.assertIsNone(self.w.offline_s())
            self.assertEqual(self.w.status(), {"state": "connected", "ssid": "PERIQUITO",
                                               "ip": "192.168.1.223", "host": "petfeeder.local"})
            self.assertEqual(self.w.connect_result, {"state": "connected", "ssid": "PERIQUITO", "ip": "192.168.1.223"})
            self.ap(True)
            await self.fwd(298)
            self.ap(True)
            self.assertEqual(self.ap_downs, 0)
            self.assertIsNotNone(self.w.connect_result)
            await self.fwd(3)
            self.ap(False)
            self.assertFalse(self.hal.ap_on)
            self.assertEqual(self.ap_downs, 1)
            self.assertIsNone(self.w.connect_result)
            self.kicks(1)
            self.assertEqual(len(self.commits), 1)
            self.state("connected")
        self.go(body)

    def test_two_consecutive_wrong_passwords_fail_the_setup(self):
        async def body():
            await self.ticks()
            self.w.begin_setup(pending(password="not-the-one"))
            await self.fwd(1.1)
            self.kicks(1)
            await self.fwd(1)                            # first wrong_password: not believed yet
            self.state("connecting")
            self.assertEqual(self.w.connect_result["state"], "connecting")
            self.kicks(1)
            await self.fwd(1.1)
            self.kicks(2)
            self.state("connecting")
            await self.fwd(1)                            # second in a row
            self.assertEqual(self.w.status(), {"state": "wrong_password", "ssid": "PERIQUITO", "ip": None,
                                               "host": "petfeeder.local"})
            self.assertEqual(self.w.connect_result, {"state": "wrong_password", "ssid": "PERIQUITO", "ip": None})
            self.radio("idle")     # cancelled with sta_disconnect
            self.mode("setup")
            self.ap(True)
            self.up(False)
            self.assertTrue(self.w.has_pending())
            self.assertEqual((self.commits, self.s.saves), ([], 0))
            for _ in range(10):
                await self.fwd(30)
            self.kicks(2)      # no automatic attempts in setup
            self.state("wrong_password")
            self.ap(True)
        self.go(body)

    def test_two_consecutive_not_found_fail_the_setup(self):
        async def body():
            await self.ticks()
            self.w.begin_setup(pending(ssid="NOWHERE"))
            await self.attempt()
            self.state("connecting")
            await self.attempt()
            self.state("not_found")
            self.assertEqual(self.w.status()["ssid"], "NOWHERE")
            self.assertEqual(self.w.connect_result["state"], "not_found")
            self.kicks(2)
            self.mode("setup")
            self.assertEqual(self.s.saves, 0)
        self.go(body)

    def test_single_not_found_followed_by_success_connects(self):
        async def body():
            await self.ticks()
            self.script(["not_found", "connected"])
            self.w.begin_setup(pending())
            await self.attempt()
            self.state("connecting")
            self.assertEqual(self.commits, [])
            await self.fwd(1.1)
            self.hal.sta_connected = True                # what the scripted "connected" stands for
            await self.fwd(1)
            self.state("connected")
            self.mode("run")
            self.assertEqual(len(self.commits), 1)
            self.kicks(2)
        self.go(body)

    def test_strikes_must_be_consecutive_and_of_the_same_kind(self):
        async def body():
            await self.ticks()
            self.script(["wrong_password", "failed", "wrong_password", "not_found", "wrong_password",
                         "not_found", "not_found"])
            self.w.begin_setup(pending())
            await self.fwd(1.1)
            for kicks in range(1, 7):
                self.kicks(kicks)
                await self.fwd(1)                        # attempt ends
                self.assertEqual(self.w.status()["state"], "connecting", kicks)
                await self.fwd(1.1)                      # pause, next attempt
            self.kicks(7)
            await self.fwd(1)
            self.state("not_found")
        self.go(body)

    def test_hanging_attempts_are_cancelled_at_12s_and_the_job_fails_at_30s(self):
        async def body():
            await self.ticks()
            self.hal.connect_ms = HANG
            self.w.begin_setup(pending())
            await self.fwd(1.1)                          # window opens with the first attempt
            await self.fwd(11)
            self.radio("connecting")
            await self.fwd(1.5)                          # 12.5 s
            self.radio("idle")
            self.kicks(1)
            await self.fwd(1)                            # 13.5 s: second attempt
            self.kicks(2)
            await self.fwd(12.5)                         # 26 s: cancelled again
            self.radio("idle")
            await self.fwd(1.1)                          # 27.1 s: third
            self.kicks(3)
            await self.fwd(2)                            # 29.1 s
            self.state("connecting")
            await self.fwd(1.5)                          # 30.6 s
            self.state("failed")
            self.assertEqual(self.w.connect_result, {"state": "failed", "ssid": "PERIQUITO", "ip": None})
            self.radio("idle")
            self.mode("setup")
            self.assertTrue(self.w.has_pending())
            self.assertEqual((self.commits, self.s.saves), ([], 0))
            await self.fwd(60)
            self.kicks(3)
        self.go(body)

    def test_quick_failures_are_repeated_until_the_30s_limit(self):
        async def body():
            await self.ticks()
            self.script(["failed"] * 40)
            self.w.begin_setup(pending())
            await self.fwd(1.1)
            for _ in range(28):
                await self.fwd(1)
                self.state("connecting")
            self.assertGreater(self.hal.sta_kicks, 5)
            await self.fwd(2.5)
            self.state("failed")
            kicks = self.hal.sta_kicks
            await self.fwd(30)
            self.kicks(kicks)
        self.go(body)

    def test_retry_with_other_credentials_merges_into_the_pending_setup(self):
        async def body():
            await self.ticks()
            self.w.begin_setup(pending(password="not-the-one"))
            await self.attempt()
            await self.attempt()
            self.state("wrong_password")
            # stale state never leaks: the new request reads "connecting" at once ...
            self.w.begin_setup({"ssid": "PERIQUITO", "password": "also-wrong"})
            self.state("connecting")
            self.assertEqual(self.w.connect_result, {"state": "connecting", "ssid": "PERIQUITO", "ip": None})
            await self.fwd(1.1)
            self.tries(("PERIQUITO", "also-wrong"))
            await self.fwd(1)
            # ... and its first wrong_password is strike one again, not strike three
            self.state("connecting")
            await self.attempt()
            self.state("wrong_password")
            self.kicks(4)
            self.w.begin_setup({"ssid": "PERIQUITO", "password": "periquito2024"})
            await self.attempt()
            self.state("connected")
            want = pending()
            age = self.commits[0].pop("age_s")           # counted from the first request, not from the retries
            self.assertTrue(8 <= age <= 40, age)
            self.assertEqual(self.commits, [want])       # pet, tz, pin kept from the first request
            self.assertFalse(self.w.has_pending())
        self.go(body)

    def test_a_full_setup_body_replaces_the_pending_one(self):
        async def body():
            await self.ticks()
            self.hal.connect_ms = HANG
            first = pending(ssid="VECINOS", password="vecinos123")
            first["pet"] = "Rex"
            self.w.begin_setup(first)
            await self.fwd(1.1)
            self.tries(("VECINOS", "vecinos123"))
            self.hal.connect_ms = 300
            self.w.begin_setup(pending())                # while the first attempt is in flight
            self.radio("idle")
            self.assertEqual(self.w.connect_result["ssid"], "PERIQUITO")
            await self.fwd(0.8)
            self.kicks(1)
            await self.fwd(0.3)
            self.tries(SAVED)
            await self.fwd(1)
            self.assertEqual(len(self.commits), 1)
            self.assertEqual(self.commits[0]["pet"], "Milo")
        self.go(body)


class WifiRecoveryTest(WifiBase):
    recovery = True

    def test_recovery_forces_setup_and_leaves_settings_untouched(self):
        before = json.dumps(self.s.data)
        self.assertTrue(self.s.configured)
        self.mode("setup")
        self.assertTrue(self.w.recovery)

        async def body():
            await self.ticks()
            self.ap(True)
            for _ in range(22):
                await self.fwd(30)                       # past the 10 minute recovery timeout
            self.kicks(0)
            self.mode("setup")
            self.assertTrue(self.w.recovery)
            self.assertIsNone(self.w.offline_s())
            self.w.retry()
            await self.fwd(1)
            self.kicks(0)
            self.assertGreaterEqual(self.w.idle_s(), 660)
        self.go(body)
        self.assertEqual(json.dumps(self.s.data), before)
        self.assertEqual(self.s.saves, 0)

    def test_failed_setup_in_recovery_keeps_the_old_settings(self):
        before = json.dumps(self.s.data)

        async def body():
            await self.ticks()
            self.w.begin_setup(pending(ssid="VECINOS", password="wrong-wrong"))
            await self.attempt()
            await self.attempt()
            self.state("wrong_password")
            self.assertTrue(self.w.recovery)
            self.mode("setup")
            await self.fwd(120)
            self.kicks(2)
        self.go(body)
        self.assertEqual(json.dumps(self.s.data), before)
        self.assertEqual(self.s.saves, 0)

    def test_successful_setup_clears_the_recovery_flag(self):
        async def body():
            await self.ticks()
            self.w.begin_setup(pending(ssid="VECINOS", password="vecinos123"))
            await self.attempt()
            self.assertFalse(self.w.recovery)
            self.mode("run")
            self.assertEqual(self.commits[0]["ssid"], "VECINOS")
            self.assertEqual(self.w.status()["ssid"], "VECINOS")
        self.go(body)


class WifiRunModeTest(WifiBase):
    def test_connects_to_the_saved_network_at_boot(self):
        self.mode("run")
        self.state("idle")

        async def body():
            await self.ticks()
            self.assertEqual(self.hal.hostname, "petfeeder")
            self.kicks(1)
            self.tries(SAVED)
            self.state("connecting")
            self.assertEqual(self.w.offline_s(), 0)
            self.up(False)
            await self.fwd(1)
            self.up(True)
            self.assertIsNone(self.w.offline_s())
            self.assertEqual(self.w.status(), {"state": "connected", "ssid": "PERIQUITO",
                                               "ip": "192.168.1.223", "host": "petfeeder.local"})
            for _ in range(10):
                await self.fwd(30)
            self.kicks(1)
            self.mode("run")
            self.ap(False)
            self.assertEqual(self.hal.scan_count, 0)     # the boot scan is for setup mode only
            self.assertIsNone(self.w.connect_result)
            self.assertEqual(self.s.saves, 0)
        self.go(body)

    def test_attempt_every_15s_cancelled_at_12s(self):
        async def body():
            self.hal.connect_ms = HANG
            await self.ticks()
            self.kicks(1)
            await self.fwd(11)
            self.radio("connecting")
            await self.fwd(1.5)                          # 12.5 s
            self.radio("idle")
            self.state("failed")
            await self.fwd(2)                            # 14.5 s
            self.kicks(1)
            await self.fwd(1)                            # 15.5 s
            self.kicks(2)
            self.state("connecting")
            await self.fwd(14)
            self.kicks(2)
            await self.fwd(1.5)
            self.kicks(3)
            self.mode("run")
        self.go(body)

    def test_attempt_that_ends_early_is_cancelled_and_retried_at_15s(self):
        async def body():
            self.hal.link = False
            await self.ticks()
            await self.fwd(1)
            self.radio("idle")      # ended not_found -> sta_disconnect
            self.state("not_found")
            await self.fwd(13)
            self.kicks(1)
            self.hal.link = True
            await self.fwd(1.5)
            self.kicks(2)
            await self.fwd(1)
            self.up(True)
            self.state("connected")
        self.go(body)

    def test_lost_link_is_noticed_and_retried_at_once(self):
        async def body():
            await self.ticks()
            await self.fwd(1)
            self.up(True)
            await self.fwd(3600)
            self.hal.link = False
            await self.ticks()
            self.up(False)
            self.assertEqual(self.w.offline_s(), 0)
            self.kicks(2)      # no 15 s wait after a drop
            self.assertNotEqual(self.w.status()["state"], "connected")
            self.assertIsNone(self.w.status()["ip"])
            await self.fwd(10)
            self.assertTrue(10 <= self.w.offline_s() <= 11)
            self.hal.link = True
            await self.fwd(6)
            self.kicks(3)
            await self.fwd(1)
            self.up(True)
            self.assertIsNone(self.w.offline_s())
            self.mode("run")
            self.ap(False)
        self.go(body)

    def test_touch_and_idle_s(self):
        self.assertEqual(self.w.idle_s(), 0)
        self.hal.advance(599)
        self.assertEqual(self.w.idle_s(), 599)
        self.hal.advance(1)
        self.assertEqual(self.w.idle_s(), 600)
        self.w.touch()
        self.assertEqual(self.w.idle_s(), 0)

    def test_repick_failure_keeps_the_saved_network(self):
        before = json.dumps(self.s.data)

        async def body():
            await self.ticks()
            await self.fwd(1)
            self.up(True)
            self.w.begin_connect("VECINOS", "bad-bad-bad")
            self.state("connecting")
            self.assertEqual(self.w.status()["ssid"], "VECINOS")
            self.assertIsNone(self.w.connect_result)     # no AP, so no AP client to tell
            await self.fwd(0.8)
            self.assertTrue(self.hal.sta_connected)      # link kept while the 202 goes out
            self.kicks(1)
            await self.fwd(0.3)
            self.tries(("VECINOS", "bad-bad-bad"))
            self.up(False)
            await self.fwd(1)
            await self.attempt()
            self.state("wrong_password")
            self.kicks(3)
            self.assertEqual(json.dumps(self.s.data), before)
            self.assertEqual(self.s.saves, 0)
            # the saved network keeps being retried, on the normal 15 s rhythm
            await self.fwd(15)
            self.kicks(4)
            self.tries(SAVED)
            await self.fwd(1)
            self.up(True)
            # the failure stays readable for the page that asked, now back on the old network
            self.assertEqual(self.w.status(), {"state": "wrong_password", "ssid": "VECINOS", "ip": None,
                                               "host": "petfeeder.local"})
            self.w.retry()
            self.state("connected")
            self.assertEqual(self.w.status()["ssid"], "PERIQUITO")
            self.kicks(4)      # retry while connected starts nothing
            self.mode("run")
            self.ap(False)
        self.go(body)
        self.assertEqual(json.dumps(self.s.data), before)

    def test_repick_success_replaces_and_saves_the_credentials(self):
        async def body():
            await self.ticks()
            await self.fwd(1)
            self.w.begin_connect("VECINOS", "vecinos123")
            await self.fwd(1.1)
            self.assertEqual(self.s.data["wifi"], {"ssid": SAVED[0], "password": SAVED[1]})
            await self.fwd(1)
            self.assertEqual(self.s.data["wifi"], {"ssid": "VECINOS", "password": "vecinos123"})
            self.assertEqual(self.s.saves, 1)
            self.assertEqual(self.commits, [])           # on_commit is for setup only
            self.up(True)
            self.mode("run")
            self.ap(False)
            self.assertEqual(self.w.status()["ssid"], "VECINOS")
            self.state("connected")
            self.w.begin_setup(pending())                # setup is refused outside setup mode
            await self.fwd(5)
            self.kicks(2)
            self.assertFalse(self.w.has_pending())
        self.go(body)


class WifiSetupTailTest(WifiBase):
    configured = False

    def test_link_lost_during_the_ap_tail_ends_in_fallback_with_the_ap_kept(self):
        async def body():
            await self.ticks()
            self.w.begin_setup(pending())
            await self.attempt()
            self.assertEqual(self.w.connect_result["state"], "connected")
            await self.fwd(60)
            self.hal.link = False
            await self.ticks()
            for _ in range(8):
                await self.fwd(16)
            self.mode("fallback")
            self.assertIsNone(self.w.connect_result)     # "connected" would be a lie now
            await self.fwd(400)                          # past the 5 minute tail
            self.ap(True)
            self.assertEqual(self.ap_downs, 0)
        self.go(body)


    def test_link_flap_during_the_tail_does_not_shorten_it(self):
        async def body():
            await self.ticks()
            self.w.begin_setup(pending())
            await self.fwd(1.1)
            await self.fwd(1)                            # connected: the 5 minute tail starts
            await self.fwd(60)
            self.hal.link = False
            await self.ticks()
            await self.fwd(1)
            self.hal.link = True
            await self.fwd(15)
            await self.fwd(1)
            self.up(True)               # back after about 17 s
            await self.fwd(60)                           # a 30 s countdown would have ended by now
            self.ap(True)
            await self.fwd(150)
            self.ap(True)
            await self.fwd(15)                           # 5 minutes after the setup connected
            self.ap(False)
            self.assertEqual(self.ap_downs, 1)
        self.go(body)


class WifiScanTest(WifiBase):
    configured = False

    def test_results_are_deduplicated_sorted_and_capped(self):
        async def body():
            await self.ticks()
            nets = self.w.scan()
            self.assertEqual(nets, [("PERIQUITO", -48, True), ("VECINOS", -61, True), ("Cafe Libre", -70, False),
                                    ("<img src=x onerror=1>", -75, True)])
            for i in range(20):
                self.hal.networks.append({"ssid": "net%02d" % i, "rssi": -90 + i, "secure": True})
            self.hal.networks.append({"ssid": "VECINOS", "rssi": -30, "secure": True})   # stronger duplicate, later
            await self.fwd(11)
            nets = self.w.scan(True)
            self.assertEqual(len(nets), 15)
            self.assertEqual(nets[0], ("VECINOS", -30, True))
            self.assertEqual(nets[1], ("PERIQUITO", -48, True))
            self.assertEqual([n[0] for n in nets].count("VECINOS"), 1)
            self.assertEqual([n[1] for n in nets], sorted([n[1] for n in nets], reverse=True))
            self.assertNotIn("net00", [n[0] for n in nets])
        self.go(body)

    def test_cache_and_rate_limit(self):
        async def body():
            await self.ticks()
            self.assertEqual(self.hal.scan_count, 1)     # the boot scan
            kept = self.w.scan()
            self.assertEqual(self.hal.scan_count, 1)
            self.assertIs(self.w.scan(True), kept)       # last scan younger than 10 s
            self.assertEqual(self.hal.scan_count, 1)
            await self.fwd(9)
            self.w.scan(True)
            self.assertEqual(self.hal.scan_count, 1)
            await self.fwd(2)
            self.w.scan(True)
            self.assertEqual(self.hal.scan_count, 2)
            await self.fwd(297)
            self.w.scan()                                # younger than 5 minutes: kept
            self.assertEqual(self.hal.scan_count, 2)
            await self.fwd(4)
            self.w.scan()                                # older: a radio scan even without fresh
            self.assertEqual(self.hal.scan_count, 3)
        self.go(body)

    def test_no_radio_scan_while_feeding(self):
        async def body():
            await self.ticks()
            await self.fwd(400)
            busy = [True]
            self.w.busy_check = lambda: busy[0]
            self.assertEqual(len(self.w.scan(True)), 4)
            self.assertEqual(len(self.w.scan()), 4)
            self.assertEqual(self.hal.scan_count, 1)
            busy[0] = False
            self.w.scan()
            self.assertEqual(self.hal.scan_count, 2)
        self.go(body)

    def test_driver_refusal_keeps_the_old_list(self):
        async def body():
            await self.ticks()
            kept = self.w.scan()
            await self.fwd(400)
            self.hal.wifi_scan = lambda: None
            self.assertEqual(self.w.scan(True), kept)
            self.assertEqual(len(kept), 4)
        self.go(body)

    def test_nothing_kept_yet_is_an_empty_list(self):
        self.hal.wifi_scan = lambda: None

        async def body():
            await self.ticks()
            self.ap(True)                # a refused boot scan does not block the AP
            self.assertEqual(self.w.scan(), [])
            self.assertEqual(self.w.scan(True), [])
        self.go(body)

    def test_scan_during_a_setup_connect_returns_the_kept_list(self):
        async def body():
            await self.ticks()
            await self.fwd(400)
            self.hal.connect_ms = HANG
            self.w.begin_setup(pending())
            self.assertEqual(len(self.w.scan(True)), 4)  # already while the attempt is only scheduled
            await self.fwd(1.1)
            self.radio("connecting")
            self.assertEqual(len(self.w.scan(True)), 4)
            self.assertEqual(len(self.w.scan()), 4)
            self.assertEqual(self.hal.scan_count, 1)
            self.radio("connecting")       # the attempt was not disturbed
        self.go(body)


class WifiScanRunModeTest(WifiBase):
    def spy(self):
        calls = []
        disconnect = self.hal.sta_disconnect
        scan = self.hal.wifi_scan

        def spy_disconnect():
            calls.append("disconnect")
            disconnect()

        def spy_scan():
            calls.append("scan")
            return scan()
        self.hal.sta_disconnect = spy_disconnect
        self.hal.wifi_scan = spy_scan
        return calls

    def test_scan_during_a_background_attempt_returns_the_kept_list(self):
        async def body():
            self.hal.connect_ms = HANG
            await self.ticks()
            self.radio("connecting")
            calls = self.spy()
            self.assertEqual(self.w.scan(True), [])
            self.assertEqual(self.w.scan(), [])
            self.assertEqual(calls, [])
            self.radio("connecting")
        self.go(body)

    def test_scan_while_offline_disconnects_first(self):
        async def body():
            self.hal.link = False
            await self.ticks()
            await self.fwd(1)                            # attempt over, next one in 14 s
            calls = self.spy()
            self.assertEqual(len(self.w.scan()), 4)
            self.assertEqual(calls, ["disconnect", "scan"])
        self.go(body)

    def test_scan_while_connected_keeps_the_link(self):
        async def body():
            await self.ticks()
            await self.fwd(1)
            calls = self.spy()
            self.assertEqual(len(self.w.scan()), 4)
            self.assertEqual(calls, ["scan"])
            await self.ticks()
            self.up(True)
            self.kicks(1)
        self.go(body)
