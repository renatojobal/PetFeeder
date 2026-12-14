// 14. Feed by hand after a power cut with the router still down: the feeder has lost its clock and its schedule
// is paused. The PIN typed for "Feed by hand" sets the clock from the phone like "Enter PIN" does, so the
// schedule runs again, and a scheduled feed that comes while direct Home is open shows there with its Stop.
import { PET, PIN, WIFI, eq, ok, has, lacks, until } from "../lib/kit.mjs";

// Slow enough to see the scheduled feed on the page: two portions take about 11 s.
export const options = { speed: 3 };

const DIRECT = ".callout.info.banner >> Connected straight to the feeder";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  let st = await sim.state();
  const before = st.now, local = st.now + st.off * 60, t = (Math.floor(local % 86400 / 60) + 30) % 1440, occ = st.now + 1800 - local % 60;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t, p: 2, on: true }] });      // a feed half an hour from now
  await sim.tick();

  w.step("a power cut, the router stays down: the feeder comes up on its own network without its clock");
  await sim.kill();
  await sim.start("--reset-cause", "power", "--rtc-lost");
  await sim.wifi({ link: false, via_ap: null });
  await until("the feeder to notice", async () => (await sim.hello()).offline_s !== null);
  await sim.advance(121);
  await until("fallback mode", async () => (await sim.hello()).mode === "fallback");
  const page = await w.openPage();
  await page.setClock(before + 130);                            // the phone knows what time it is
  await page.goto(sim.origin + "/");
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  await page.waitFor(".callout.info >> Schedule paused");
  eq(await page.text(".lead"), "It keeps trying on its own.");
  eq((await sim.hello()).clock_ok, false, "the time of a phone without the PIN was not taken");
  ok(await page.exists("button >> Feed " + PET + " by hand"), "Feed by hand is offered next to the notice");
  await w.shot("fallback-clock-lost");

  w.step("Feed by hand + PIN: the clock is set before Home opens");
  const mark = page.requests.length;
  await page.click("button >> Feed " + PET + " by hand");
  await page.waitFor("h1 >> Enter the PIN");
  await page.type(".pin input", PIN);
  await page.waitFor(DIRECT);
  eq((await sim.hello()).clock_ok, true, "the feeder knows the time when direct Home opens");
  eq(page.requests.slice(mark).filter((r) => r !== "GET /api/hello").slice(0, 4), ["POST /api/unlock", "POST /api/time", "POST /api/wifi/retry", "GET /api/state"], "requests after the PIN");
  st = await sim.state();
  ok(Math.abs(st.now - (before + 130)) < 30, "it is the phone's time (" + (st.now - before) + " s after the cut)");
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  has(await page.text(".hero .sub"), "First feed at 8:30 AM");
  has(await page.text(".today .list-item.next"), "8:30 AM");
  lacks(await page.bodyText(), "Setting the feeder's clock");
  // The notice about the reset clock is Home's to show once the WiFi is back; here it would be a second box.
  lacks(await page.bodyText(), "The clock was reset by a power cut");
  eq(st.notice, "clock_reset", "the notice waits on the feeder");
  await w.shot("direct-home-clock-set");

  w.step("Back: the fallback screen no longer says the schedule is paused");
  await page.click('.topbar [aria-label="Back"]');
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  ok(!(await page.exists(".callout.info")), "no 'Schedule paused' notice any more");
  eq(await page.text(".lead"), "It keeps trying on its own. " + PET + "'s schedule is still running.");
  await w.shot("fallback-clock-set");

  w.step("the schedule runs again: the 8:30 feed comes while direct Home is open, with Stop");
  await page.click("button >> Feed " + PET + " by hand");
  await page.waitFor(DIRECT);
  ok(!(await page.exists("h1 >> Enter the PIN")), "no PIN the second time");
  await sim.tick();
  await w.advance(occ - st.now - 2);
  const row = await until("the scheduled feed", async () => (await sim.logRows())[0], 10000);
  eq([row.ts, row.src, row.req], [occ, 1, 2], "the row of the feed");
  await page.waitFor(".feedstatus >> 8:30 AM feed · 2 portions");
  ok(await page.exists("button >> Stop"), "Stop is there for a scheduled feed too");
  await w.shot("direct-scheduled-feeding");
  await until("the feed to end", async () => (await sim.state()).feed.state !== "feeding", 30000);
  eq([(await sim.logRows())[0].st, (await sim.motor()).back], [0, 2 * 8192], "it was given in full");
  await page.waitFor("h1 >> " + PET + " was fed once today", { timeout: 8000 });
  has(await page.text(".today .list-item"), "Scheduled");
  await page.waitFor("button.feed >> Ready in 0:");              // the pause after a feed holds for a feed by hand too
  eq(await page.attr("button.feed", "disabled"), true, "Feed is off during the pause");
}
