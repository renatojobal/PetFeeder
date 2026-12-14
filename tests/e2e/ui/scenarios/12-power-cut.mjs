// 12. A power cut with the router still down: the feeder has lost its clock, comes up on its own network and
// takes the time only from a phone that has shown the PIN. Until then the schedule is paused, and the screen
// says so instead of "the schedule is still running".
import { PET, PIN, WIFI, eq, ok, has, lacks, until } from "../lib/kit.mjs";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  let st = await sim.state();
  const before = st.now, local = st.now + st.off * 60, t = (Math.floor(local % 86400 / 60) + 30) % 1440, occ = st.now + 1800 - local % 60;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t, p: 2, on: true }] });      // a feed half an hour from now
  await sim.tick();

  // The power goes, comes back, and the router does not: after two minutes the feeder opens its own network.
  const powerCut = async () => {
    await sim.kill();
    await sim.start("--reset-cause", "power", "--rtc-lost");
    await sim.wifi({ link: false, via_ap: null });
    await until("the feeder to notice", async () => (await sim.hello()).offline_s !== null);
    await sim.advance(121);
    await until("fallback mode", async () => (await sim.hello()).mode === "fallback");
    eq((await sim.hello()).clock_ok, false, "the clock is lost");
  };

  w.step("after the power cut a phone that was never signed in opens the page on the feeder's network");
  await powerCut();
  const page = await w.openPage();
  await page.setClock(before + 130);                            // the phone knows what time it is
  await page.goto(sim.origin + "/");
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  eq(await page.text(".lead"), "It keeps trying on its own.", "nothing is said about a schedule that is not running");
  lacks(await page.bodyText(), "is still running");
  await page.waitFor(".callout.info >> Schedule paused");
  has(await page.text(".callout.info"), "The feeder lost its clock in the power cut. Enter your PIN to set it from this phone and restart " + PET + "'s schedule.");
  ok(/^Offline since \d+:\d\d [AP]M/.test(await page.text(".callout.warning")), "the offline notice is still there: " + await page.text(".callout.warning"));
  eq((await sim.hello()).clock_ok, false, "the time of a phone without the PIN was not taken");
  await w.shot("fallback-clock-lost");

  w.step("Enter PIN: the phone's time is taken and the notice goes");
  await page.click(".callout.info button >> Enter PIN");
  await page.waitFor("h1 >> Enter the PIN");
  eq(await page.text(".lead"), "To set the feeder's clock and restart " + PET + "'s schedule.");
  await w.shot("fallback-clock-pin");
  await w.read();
  await page.click("button >> Back");
  await page.waitFor(".callout.info >> Schedule paused");
  await page.click(".callout.info button >> Enter PIN");
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  await page.waitFor(".callout.info", { gone: true });
  eq(await page.text(".lead"), "It keeps trying on its own. " + PET + "'s schedule is still running.");
  await w.shot("fallback-clock-set");
  const h = await sim.hello();
  eq([h.mode, h.clock_ok], ["fallback", true], "the feeder knows the time again");
  st = await sim.state();
  ok(Math.abs(st.now - (before + 130)) < 30, "it is the phone's time (" + (st.now - before) + " s after the cut)");
  eq([st.notice, st.today], ["clock_reset", []], "the owner will be told on Home; nothing was due meanwhile");

  w.step("the schedule runs again, offline: the feed is given at its time");
  await sim.tick();
  await w.advance(occ - st.now - 2);
  const row = await until("the scheduled feed", async () => (await sim.logRows())[0], 10000);
  eq([row.ts, row.src, row.req], [occ, 1, 2], "the row of the feed");
  await until("the feed to end", async () => (await sim.state()).feed.state !== "feeding");
  eq([(await sim.logRows())[0].st, (await sim.motor()).back], [0, 2 * 8192], "it was given in full");

  w.step("a second power cut: 'Choose WiFi again' asks for the PIN too, and that sets the clock as well");
  await powerCut();
  await page.reload();                                          // the session from before died with the feeder's network
  await page.waitFor(".callout.info >> Schedule paused");
  await page.click("button >> Choose WiFi again");
  await page.waitFor("h1 >> Enter the PIN");
  eq(await page.text(".lead"), "To change the feeder's WiFi.");
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> Connect the feeder to your WiFi");
  await until("the clock to be set after the PIN", async () => (await sim.hello()).clock_ok === true);

  w.step("a wrong password for another WiFi, then the old router comes back by itself: the screen notices");
  await sim.wifi({ link: true, networks: [{ ssid: "VECINOS", rssi: -50, secure: true }] });
  await page.click("button >> Scan again");
  await page.waitFor("button.list-item >> " + WIFI, { gone: true, timeout: 8000 });
  await page.click("button.list-item >> VECINOS");
  await page.type(".field input", "not-the-password");
  await page.click("button >> Next");
  await page.waitFor(".callout.error >> VECINOS didn't accept the password", { timeout: 10000 });
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  ok(!(await page.exists(".callout.info")), "the clock stays set: no 'Schedule paused' on the way back");
  await sim.wifi({ networks: [{ ssid: WIFI, rssi: -48, secure: true }, { ssid: "VECINOS", rssi: -50, secure: true }] });
  await sim.advance(61);                                        // the feeder tries the saved network once a minute
  await until("the link to be back", async () => (await sim.hello()).mode === "run");
  const status = await sim.ok("GET", "/api/wifi/status", undefined, 200, null);
  eq([status.state, status.ssid], ["wrong_password", "VECINOS"], "wifi/status still describes the failed attempt");
  await page.waitFor("h1 >> " + PET + "'s feeder is ready", { timeout: 8000 });
  has(await page.text(".lead"), "It's now on " + WIFI);
  has(await page.text(".addr"), "petfeeder.local");
  lacks(await page.bodyText(), "VECINOS");
  await w.shot("back-by-itself");
}
