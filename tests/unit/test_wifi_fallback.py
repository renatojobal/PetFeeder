# WiFi manager, fallback mode: the feeder's own network while the home WiFi is gone, the retries of the
# saved network, the WiFi re-pick and the end of the AP (SPEC section 7).
#
# The harness (WifiBase) is test_wifi's. This class lives in a file of its own because one module with all
# the WiFi tests no longer compiled in the 400 KB heap of the second unit stage (SPEC 2.1).
import json

from test_wifi import HANG, SAVED, WifiBase


class WifiFallbackTest(WifiBase):
    def test_fallback_after_the_link_has_been_down_120s(self):
        async def body():
            self.hal.link = False
            await self.ticks()
            for _ in range(7):
                await self.fwd(17)                       # 119 s, retrying every 15 s
            self.mode("run")
            self.ap(False)
            self.kicks(8)
            self.assertTrue(119 <= self.w.offline_s() <= 120)
            await self.fwd(1.5)
            self.mode("fallback")
            self.ap(True)
            self.assertTrue(self.hal.ap_on)
            self.assertEqual(self.hal.ap_ssid, "PetFeeder-3F2A")
            self.assertGreaterEqual(self.w.offline_s(), 120)
            self.assertEqual(self.ap_downs, 0)
        self.go(body)

    def test_fallback_also_after_a_link_that_worked(self):
        async def body():
            await self.ticks()
            await self.fwd(1)
            self.up(True)
            await self.fwd(500)
            self.hal.link = False
            await self.ticks()
            await self.fwd(118)
            self.mode("run")
            await self.fwd(3)
            self.mode("fallback")
            self.assertTrue(120 <= self.w.offline_s() <= 122)
        self.go(body)

    def test_one_attempt_a_minute_under_continuous_requests(self):
        async def body():
            kicks = await self.into_fallback()
            for i in range(120):                         # 4 minutes with a request every 2 s
                self.w.touch()
                await self.fwd(2, 2)
                self.assertLessEqual(self.w.idle_s(), 2)
            self.kicks(kicks + 4)
            self.assertEqual(self.trying() or SAVED, SAVED)
            self.mode("fallback")
            self.ap(True)
            self.assertGreaterEqual(self.w.offline_s(), 360)
        self.go(body)

    def test_fallback_attempt_is_cancelled_after_10s(self):
        async def body():
            kicks = await self.into_fallback()
            self.hal.connect_ms = HANG
            await self.fwd(58)
            self.kicks(kicks)
            await self.fwd(2)
            self.kicks(kicks + 1)
            await self.fwd(9)
            self.radio("connecting")
            await self.fwd(1.5)
            self.radio("idle")
            await self.fwd(48)
            self.kicks(kicks + 1)
            await self.fwd(2)
            self.kicks(kicks + 2)
        self.go(body)

    def test_link_back_returns_to_run_and_the_ap_stops_30s_later(self):
        async def body():
            await self.into_fallback()
            self.hal.link = True
            await self.fwd(60)
            await self.fwd(1)
            self.mode("run")
            self.up(True)
            self.assertIsNone(self.w.offline_s())
            self.ap(True)
            await self.fwd(28)
            self.ap(True)
            self.assertEqual(self.ap_downs, 0)
            await self.fwd(2)
            self.ap(False)
            self.assertFalse(self.hal.ap_on)
            self.assertEqual(self.ap_downs, 1)
            self.assertEqual(self.s.saves, 0)
        self.go(body)

    def test_retry_forces_one_attempt_unless_one_started_under_15s_ago(self):
        async def body():
            kicks = await self.into_fallback()           # an attempt started about 1 s ago
            self.w.retry()
            await self.fwd(12)
            self.w.retry()
            self.kicks(kicks)  # ignored twice
            await self.fwd(3)
            self.w.retry()
            self.kicks(kicks + 1)      # started on the spot
            self.tries(SAVED)
            self.state("connecting")
            self.w.retry()
            await self.fwd(1)
            self.w.retry()
            self.kicks(kicks + 1)
            self.state("not_found")
            # the forced attempt restarts the one-a-minute rhythm
            await self.fwd(57)
            self.kicks(kicks + 1)
            await self.fwd(3)
            self.kicks(kicks + 2)
        self.go(body)

    def test_retry_that_connects_reports_connected(self):
        async def body():
            kicks = await self.into_fallback()
            self.hal.link = True
            await self.fwd(20)
            self.w.retry()
            self.kicks(kicks + 1)
            self.state("connecting")
            await self.fwd(1)
            self.assertEqual(self.w.status(), {"state": "connected", "ssid": "PERIQUITO",
                                               "ip": "192.168.1.223", "host": "petfeeder.local"})
            self.mode("run")
            await self.fwd(28)
            self.ap(True)
            await self.fwd(2)
            self.ap(False)
        self.go(body)

    def test_suspend_pauses_the_retries_for_at_most_five_minutes(self):
        async def body():
            kicks = await self.into_fallback()
            self.w.suspend_retries()
            for _ in range(9):
                await self.fwd(33)                       # 297 s
                self.w.touch()
            self.kicks(kicks)
            self.mode("fallback")
            await self.fwd(4)                            # 301 s: the suspension is over
            self.kicks(kicks + 1)
            await self.fwd(60)
            self.kicks(kicks + 2)
        self.go(body)

    def test_suspend_cancels_the_attempt_in_flight_and_retry_still_works(self):
        async def body():
            kicks = await self.into_fallback()
            self.hal.connect_ms = HANG
            await self.fwd(60)
            self.kicks(kicks + 1)
            self.radio("connecting")
            self.w.suspend_retries()
            self.radio("idle")
            await self.fwd(100)
            self.kicks(kicks + 1)
            self.w.retry()                               # an explicit "Try again" is not suspended
            self.kicks(kicks + 2)
            await self.fwd(50)
            self.kicks(kicks + 2)
            await self.fwd(50)
            self.kicks(kicks + 3)                        # ... and it ends the suspension: a minute later, the next
        self.go(body)

    def test_retry_ends_the_suspension(self):
        # An AP unlock that is no WiFi re-pick ("Enter PIN" for the clock, "Feed by hand") is followed by
        # POST /api/wifi/retry: the once-a-minute tries go on from there, not five minutes later.
        async def body():
            kicks = await self.into_fallback()           # an attempt started about 1 s ago
            self.w.suspend_retries()
            self.w.retry()
            self.kicks(kicks)                            # under 15 s: no attempt now ...
            self.assertIsNone(self.w._susp)
            await self.fwd(57)
            self.kicks(kicks)
            await self.fwd(3)
            self.kicks(kicks + 1)                        # ... but the next one comes at its usual time
            self.w.suspend_retries()
            await self.fwd(20)
            self.w.retry()                               # 20 s after the last attempt: tried on the spot
            self.kicks(kicks + 2)
            await self.fwd(61)
            self.kicks(kicks + 3)
            self.mode("fallback")
        self.go(body)

    def test_retry_without_force_only_ends_the_suspension(self):
        async def body():
            kicks = await self.into_fallback()
            await self.fwd(20)
            self.w.suspend_retries()
            self.w.retry(False)                          # 20 s after the last attempt, and still none now
            self.assertIsNone(self.w._susp)
            self.kicks(kicks)
            await self.fwd(37)
            self.kicks(kicks)
            await self.fwd(3)
            self.kicks(kicks + 1)                        # a minute after the one before: the usual pace
            self.mode("fallback")
        self.go(body)

    def test_the_ap_tail_waits_for_a_running_feed(self):
        # A feed started from the feeder's own network: the phone's session and its Stop button
        # live only as long as the AP does.
        async def body():
            busy = [True]
            self.w.busy_check = lambda: busy[0]
            await self.into_tail(25)
            busy[0] = False                              # a feed that ends early in the tail changes nothing
            await self.fwd(23)
            self.assertEqual(self.w._ap_off[1], 30000)
            busy[0] = True                               # one that runs into its end keeps the AP up
            for _ in range(12):
                await self.fwd(15)                       # three minutes
                self.ap(True)
            self.assertEqual(self.ap_downs, 0)
            self.mode("run")
            busy[0] = False
            await self.fwd(9)
            self.ap(True)                                # ... and 10 s longer, to read how the feed ended
            await self.fwd(2)
            self.ap(False)
            self.assertEqual(self.ap_downs, 1)
        self.go(body)

    def test_suspend_outside_fallback_does_nothing(self):
        async def body():
            self.hal.link = False
            await self.ticks()
            self.w.suspend_retries()
            await self.fwd(16)
            await self.fwd(16)
            self.kicks(3)
            self.mode("run")
        self.go(body)

    def test_failed_repick_ends_the_suspension_and_keeps_the_saved_credentials(self):
        before = json.dumps(self.s.data)

        async def body():
            kicks = await self.into_fallback()
            self.w.suspend_retries()
            await self.fwd(40)
            self.hal.link = True                         # the router is back, the typed password is wrong
            self.w.begin_connect("PERIQUITO", "typo-typo")
            self.assertEqual(self.w.connect_result, {"state": "connecting", "ssid": "PERIQUITO", "ip": None})
            await self.attempt()
            await self.attempt()
            self.kicks(kicks + 2)
            self.state("wrong_password")
            self.assertEqual(self.w.connect_result, {"state": "wrong_password", "ssid": "PERIQUITO", "ip": None})
            self.mode("fallback")
            self.assertEqual(json.dumps(self.s.data), before)
            self.assertEqual(self.s.saves, 0)
            # terminal state reached: the saved network is tried again within the minute
            await self.fwd(57)
            self.kicks(kicks + 2)
            await self.fwd(3)
            self.kicks(kicks + 3)
            self.tries(SAVED)
            await self.fwd(1)
            self.up(True)
            self.mode("run")
            self.assertEqual(self.w.connect_result["state"], "wrong_password")   # kept until the AP stops
            await self.fwd(31)
            self.ap(False)
            self.assertIsNone(self.w.connect_result)
        self.go(body)
        self.assertEqual(json.dumps(self.s.data), before)

    def test_repick_success_saves_and_the_ap_stays_five_minutes(self):
        async def body():
            await self.into_fallback()
            self.hal.link = True
            self.w.suspend_retries()
            self.w.begin_connect("VECINOS", "vecinos123")
            await self.fwd(1.1)
            self.tries(("VECINOS", "vecinos123"))
            self.assertEqual(self.s.saves, 0)
            await self.fwd(1)
            self.assertEqual(self.s.data["wifi"], {"ssid": "VECINOS", "password": "vecinos123"})
            self.assertEqual(self.s.saves, 1)
            self.mode("run")
            self.up(True)
            self.assertEqual(self.w.connect_result, {"state": "connected", "ssid": "VECINOS", "ip": "192.168.1.223"})
            await self.fwd(298)
            self.ap(True)
            self.assertEqual(self.ap_downs, 0)
            await self.fwd(3)
            self.ap(False)
            self.assertEqual(self.ap_downs, 1)
            self.assertIsNone(self.w.connect_result)
        self.go(body)

    async def into_tail(self, left):
        """Fallback, the saved network returns, and the 30 s AP tail has `left` seconds to go."""
        await self.into_fallback()
        self.hal.link = True
        await self.fwd(60)
        await self.fwd(1)
        self.mode("run")
        self.ap(True)
        self.assertEqual(self.w._ap_off[1], 30000)
        await self.fwd(30 - left)
        self.ap(True)

    def test_repick_started_during_the_30s_tail_keeps_the_ap_until_it_connects(self):
        # NS-3: the old countdown used to stop the AP (and drop the caller's token) mid-job
        async def body():
            await self.into_tail(4)
            self.hal.connect_ms = 6000                   # a real association takes a few seconds
            self.w.begin_connect("VECINOS", "vecinos123")
            self.assertEqual(self.w.connect_result, {"state": "connecting", "ssid": "VECINOS", "ip": None})
            await self.fwd(1.1)
            self.tries(("VECINOS", "vecinos123"))
            await self.fwd(4)                            # the 30 s are over, the job is not
            self.ap(True)
            self.assertEqual(self.ap_downs, 0)
            self.assertEqual(self.w.connect_result["state"], "connecting")
            self.state("connecting")
            await self.fwd(3)
            self.up(True)
            self.assertEqual(self.s.data["wifi"], {"ssid": "VECINOS", "password": "vecinos123"})
            self.assertEqual(self.w.connect_result, {"state": "connected", "ssid": "VECINOS", "ip": "192.168.1.223"})
            self.assertEqual(self.ap_downs, 0)
            await self.fwd(297)                          # the Done screen gets its five minutes
            self.ap(True)
            await self.fwd(4)
            self.ap(False)
            self.assertEqual(self.ap_downs, 1)
        self.go(body)

    def test_repick_that_fails_during_the_30s_tail_keeps_the_ap_to_show_it(self):
        before = json.dumps(self.s.data)

        async def body():
            await self.into_tail(4)
            kicks = self.hal.sta_kicks
            self.w.begin_connect("VECINOS", "nope12345")
            await self.attempt()
            await self.attempt()
            self.kicks(kicks + 2)
            self.state("wrong_password")
            await self.fwd(5)                            # well past the old 30 s countdown
            self.ap(True)
            self.assertEqual(self.ap_downs, 0)
            self.assertEqual(self.w.connect_result, {"state": "wrong_password", "ssid": "VECINOS", "ip": None})
            self.up(False)                               # the job had replaced the old link
            await self.fwd(10)
            await self.fwd(1)
            self.kicks(kicks + 3)                        # 15 s after the job's last attempt: the saved one
            self.up(True)
            self.mode("run")
            self.ap(True)
            await self.fwd(28)                           # ... and its return starts a normal 30 s tail
            self.ap(True)
            self.assertEqual(self.w.connect_result["state"], "wrong_password")
            await self.fwd(3)
            self.ap(False)
            self.assertEqual(self.ap_downs, 1)
            self.assertIsNone(self.w.connect_result)
        self.go(body)
        self.assertEqual(json.dumps(self.s.data), before)

    def test_failed_repick_during_the_tail_with_the_router_gone_ends_in_fallback(self):
        async def body():
            await self.into_tail(4)
            self.w.begin_connect("VECINOS", "nope12345")
            await self.attempt()
            self.hal.link = False                        # the home router dies again meanwhile
            await self.attempt()
            await self.attempt()
            self.assertEqual(self.w.connect_result["state"], "not_found")
            for _ in range(9):
                await self.fwd(15)
            self.mode("fallback")
            self.ap(True)                                # never went down in between
            self.assertEqual(self.ap_downs, 0)
        self.go(body)

    def test_retry_clears_a_stale_connect_result(self):
        async def body():
            await self.into_fallback()
            self.w.begin_connect("NOWHERE", "whatever1")
            await self.attempt()
            await self.attempt()
            self.assertEqual(self.w.connect_result["state"], "not_found")
            self.assertEqual(self.w.status()["ssid"], "NOWHERE")
            self.w.retry()
            self.assertIsNone(self.w.connect_result)
            self.assertEqual(self.w.status()["ssid"], "PERIQUITO")
        self.go(body)
