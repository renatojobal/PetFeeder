// 13. Feed by hand while the home WiFi is down: from the fallback screen, on the feeder's own network, with the PIN.
// Only Home is there (no tabs), Stop works, and when the WiFi comes back in the middle of a feed, Stop stays
// until the feed is over.
import { PET, PIN, WIFI, eq, ok, has, lacks, until } from "../lib/kit.mjs";

// Slow enough to press Stop, and for the WiFi to come back in the middle of a feed: one portion takes about
// 8 s, the five of the last feed 40 s.
export const options = { speed: 2 };

const DIRECT = ".callout.info.banner >> Connected straight to the feeder";
// What the page sent since request number `from`, without the polls of the screen before.
const sent = (page, from) => page.requests.slice(from).filter((r) => r !== "GET /api/hello");

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t: 750, p: 2, on: true }, { t: 1110, p: 2, on: true }] });

  w.step("the router disappears; the feeder opens its own WiFi and a phone that was never signed in joins it");
  await sim.wifi({ link: false, via_ap: null });
  await until("the feeder to notice", async () => (await sim.hello()).offline_s !== null);
  await w.advance(121);
  await until("fallback mode", async () => (await sim.hello()).mode === "fallback");
  const page = await w.openPage();
  await page.goto(sim.origin + "/#/schedule");                  // an address with a tab in it, typed by hand
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  ok(!(await page.exists(".bottom-nav")), "no tabs on the fallback screen, whatever the address says");
  eq(await page.evaluate(() => Array.from(document.querySelectorAll(".foot .btn")).map((b) => [b.innerText.trim(), b.className])),
    [["Choose WiFi again", "btn block"], ["Try " + WIFI + " again", "btn outline block"], ["Feed " + PET + " by hand", "btn text block"]],
    "the WiFi fix stays the one filled button; feeding by hand is the quietest of the three");
  await w.shot("fallback");

  w.step("Feed by hand asks for the PIN; Back returns to the fallback screen");
  await page.click("button >> Feed " + PET + " by hand");
  await page.waitFor("h1 >> Enter the PIN");
  eq(await page.text(".lead"), "To feed " + PET + " from this phone.");
  await w.shot("pin");
  await w.read();
  await page.click("button >> Back");
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  await page.click("button >> Feed " + PET + " by hand");
  await page.type(".pin input", "0000");
  await page.waitFor(".pin-msg.err >> That PIN isn't right. 4 tries left.");
  let mark = page.requests.length;
  const retries = [];
  await page.rewrite("/api/wifi/retry$", (body) => { retries.push(body); return body; });
  await page.type(".pin input", PIN);

  w.step("direct Home: the feed panel, no tabs, and a note on why");
  await page.waitFor(DIRECT);
  eq(await page.text(".callout.info.banner"), "Connected straight to the feeder Your home WiFi is down. You can feed " + PET +
    " and stop a feed from here. Everything else comes back with the WiFi.");
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  eq(sent(page, mark).slice(0, 4), ["POST /api/unlock", "POST /api/time", "POST /api/wifi/retry", "GET /api/state"],
    "after the PIN: the time with the session, then the feeder's own WiFi tries resume, then Home");
  await page.stopRewriting();
  eq(retries, ['{"force":false}'], "the tries resume at their usual pace: no attempt is forced while the owner is about to feed over this network");
  ok(!(await page.exists(".bottom-nav")), "no tabs on direct Home");
  eq(await page.count("#app a"), 0, "no link into Schedule, Log or Settings");
  eq(await page.text(".topbar .title"), "Feed by hand");
  ok(await page.exists('.topbar [aria-label="Back"]'), "a Back control in the top bar");
  eq(await page.count("h1"), 1, "one heading: the headline");
  await until("the focus on the headline", () => page.evaluate(() => document.activeElement.tagName === "H1"));
  eq(await page.count(".today .list-item"), 2, "today's two feed times are listed");
  has(await page.text(".today .list-item.next"), "12:30 PM");
  eq(await page.evaluate(() => { const r = document.querySelector(".callout.banner").getBoundingClientRect(), t = document.querySelector(".topbar").getBoundingClientRect(); return Math.round(r.top - t.bottom); }), 0,
    "the note sits directly under the top bar");
  const geo = await page.evaluate(() => { const p = document.querySelector(".feedpanel").getBoundingClientRect(); return { h: innerHeight, bottom: Math.round(p.bottom), position: getComputedStyle(document.querySelector(".feedpanel")).position }; });
  eq([geo.position, geo.h - geo.bottom], ["sticky", 12], "the feed panel is pinned to the bottom edge, where the tabs would be");
  await w.shot("direct-home");

  w.step("the address still names a tab, and changing it by hand opens none");
  eq(await page.evaluate(() => location.hash), "#/schedule");
  for (const hash of ["#/settings", "#/log", "#/settings/advanced"]) {
    await page.evaluate((x) => { location.hash = x; }, hash);
    await page.evaluate(() => new Promise((r) => setTimeout(r, 150)));
    ok(!(await page.exists(".bottom-nav")) && await page.exists(DIRECT) && await page.exists("h1 >> " + PET + " hasn't eaten yet today"), "still direct Home at " + hash);
  }

  w.step("feed 1 portion: the motor turns one portion and Today has the row");
  eq(await sim.motor(), { fwd: 0, back: 0, released: true }, "motor before");
  await until("Feed to be on (it starts held for a second on this screen)", async () => (await page.attr("button.feed", "disabled")) === false);
  eq(await page.attr('.topbar [aria-label="Back"]', "disabled"), false, "Back is on while nothing runs");
  eq(await page.text(".stepper .val"), "2", "portions start at 2");
  await page.click('[aria-label="One portion less"]');
  eq(await page.text(".stepper .val"), "1");
  await page.click("button >> Feed " + PET + " now");
  await page.waitFor(".feedstatus >> Feeding 1 portion");
  await page.waitFor("button >> Stop");
  await page.waitFor(".snackbar >> " + PET + " got 1 portion", { timeout: 20000 });
  eq(await sim.motor(), { fwd: 0, back: 8192, released: true }, "motor after 1 portion");
  await page.waitFor("h1 >> " + PET + " was fed once today");
  const row = await page.text(".today .list-item");
  has(row, "1 portion");
  has(row, "Fed by hand");
  eq(await page.count(".today .list-item"), 3, "the feed and the two still to come");
  await page.waitFor("button.feed >> Ready in 0:");
  eq(await page.attr("button.feed", "disabled"), true, "Feed is off during the pause");
  has(await page.text(".feedpanel .footnote"), "A short pause between feeds protects the motor.");
  const snack = await page.evaluate(() => { const s = document.querySelector(".snackbar").getBoundingClientRect(), p = document.querySelector(".feedpanel").getBoundingClientRect(); return [Math.round(s.bottom), Math.round(p.top)]; });
  ok(snack[0] <= snack[1], "the message sits above the feed panel: " + snack);
  await w.shot("direct-fed");
  eq((await sim.logRows()).map((r) => [r.req, r.x10, r.src, r.st]), [[1, 10, 0, 0]], "the log has the feed");

  w.step("a second feed, stopped with Stop");
  await page.waitFor(".snackbar", { gone: true, timeout: 8000 });
  await w.advance(31);
  await page.waitFor("button.feed >> Feed " + PET + " now");
  await until("Feed to be on again", async () => (await page.attr("button.feed", "disabled")) === false);
  for (let i = 0; i < 4; i++) await page.click('[aria-label="One portion more"]');
  await page.click("button >> Feed " + PET + " now");
  await page.waitFor(".feedstatus >> Feeding 5 portions");
  await until("some food", async () => (await sim.state()).feed.pct >= 8);
  ok(!(await page.exists(".stepper")), "no portion stepper while feeding");
  has(await page.text(".today"), "Fed by hand · feeding now");
  eq(await page.attr('.topbar [aria-label="Back"]', "disabled"), true, "no way Back while a feed runs: Stop is on this screen only");
  await w.shot("direct-feeding");
  await page.click("button >> Stop");
  await page.waitFor(".snackbar >> Stopped. " + PET + " got about", { timeout: 5000 });
  await page.waitFor(".today .list-item >> Stopped early");
  let m = await sim.motor();
  ok(m.released && m.fwd === 0 && m.back > 8192 && m.back < 6 * 8192, "a partial feed, then released: " + JSON.stringify(m));
  const afterSecond = m.back;
  eq((await sim.logRows()).map((r) => [r.req, r.src, r.st]), [[5, 0, 1], [1, 0, 0]], "the log has both feeds");

  w.step("Back leads to the fallback screen; Feed by hand again asks for no PIN");
  await until("Back to be on again", async () => (await page.attr('.topbar [aria-label="Back"]', "disabled")) === false);
  await page.click('.topbar [aria-label="Back"]');
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  ok(!(await page.exists(".bottom-nav")) && !(await page.exists(".feedpanel")), "the fallback screen, nothing of Home");
  eq(await page.evaluate(() => document.activeElement.tagName), "H1", "the focus is on the heading");
  has(await page.text(".lead"), PET + "'s schedule is still running.");
  mark = page.requests.length;
  await page.click("button >> Feed " + PET + " by hand");
  await page.waitFor(DIRECT);
  await page.waitFor("h1 >> " + PET + " was fed twice today");
  const again = sent(page, mark);
  lacks(again.join(), "/api/unlock", "requests on the way back in");
  eq(again.slice(0, 2), ["POST /api/time", "GET /api/state"], "the session of before is used again");
  lacks(again.join(), "/api/wifi/retry", "no PIN was entered, so nothing was paused: the feeder's WiFi is left alone");
  ok(!(await page.exists("h1 >> Enter the PIN")), "no PIN screen");

  w.step("a third feed; the router comes back while it runs: Stop stays");
  await w.advance(31);
  await page.waitFor("button.feed >> Feed " + PET + " now");
  await until("Feed to be on again", async () => (await page.attr("button.feed", "disabled")) === false);
  eq(await page.text(".stepper .val"), "5");
  await page.click("button >> Feed " + PET + " now");
  await page.waitFor(".feedstatus >> Feeding 5 portions");
  await sim.wifi({ link: true });
  mark = page.requests.length;
  // The feeder tries the saved network once a minute. That it does so now, less than five minutes after the
  // PIN was entered on its own network, is the work of the page's POST /api/wifi/retry.
  await w.advance(61);
  await until("the link to be back", async () => (await sim.hello()).mode === "run");
  // The page has seen it once it has asked for the address, and has had a look at the feed after that.
  await until("the page to notice", () => { const r = page.requests.slice(mark), i = r.indexOf("GET /api/wifi/status"); return i >= 0 && r.slice(i).filter((x) => x === "GET /api/state").length >= 2; }, 15000);
  eq((await sim.state()).feed.state, "feeding", "the feed is still running");
  ok(await page.exists("button >> Stop") && await page.exists(DIRECT), "direct Home with Stop is still on screen");
  ok(!(await page.exists("h1 >> " + PET + "'s feeder is ready")), "the Done screen waits for the feed");
  await page.waitFor(".callout.info.banner >> Your home WiFi is back.");
  eq(await page.text(".callout.info.banner"), "Connected straight to the feeder Your home WiFi is back. You can still stop this feed from here. When it's done, switch your phone back to " + WIFI + ".");
  await w.shot("direct-link-back-feeding");

  w.step("Back does not lead away from a running feed (it used to end on a screen without Stop)");
  eq(await page.attr('.topbar [aria-label="Back"]', "disabled"), true, "Back is off");
  const backAt = await page.center('.topbar [aria-label="Back"]');
  await page.clickAt(backAt.x, backAt.y);
  await page.evaluate(() => new Promise((r) => setTimeout(r, 4500)));         // longer than the fallback screen's look at hello
  ok(await page.exists("button >> Stop") && await page.exists(DIRECT), "still direct Home, with Stop");
  ok(!(await page.exists("h1 >> " + PET + "'s feeder is ready")) && !(await page.exists("h1 >> The feeder can't connect to " + WIFI)), "neither the fallback nor the Done screen");
  eq((await sim.state()).feed.state, "feeding", "the feed is still running");

  w.step("the feeder's own network outlives its 30 seconds while the feed runs");
  await w.advance(31);
  mark = page.requests.length;
  await until("two more looks at the feed", () => page.requests.slice(mark).filter((x) => x === "GET /api/state").length >= 2);
  eq((await sim.wifi({})).ap, true, "the feeder's network is still up");
  ok(await page.exists("button >> Stop") && !(await page.exists("h1 >> Enter the PIN")), "Stop is still there, the session too");
  eq((await sim.state()).feed.state, "feeding", "the feed is still running");

  w.step("Stop works; then the Done screen says where to go, and how the feed went");
  await page.click("button >> Stop");
  await page.waitFor("h1 >> " + PET + "'s feeder is ready", { timeout: 8000 });
  has(await page.text(".lead"), "It's now on " + WIFI);
  has(await page.text(".addr"), "petfeeder.local");
  has(await page.text(".addr"), "192.168.1.223");
  has(await page.text(".snackbar"), "Stopped. " + PET + " got about");
  ok(!(await page.exists("button >> Open PetFeeder")) && !(await page.exists(".feedpanel")), "the Done screen of the feeder's own network");
  await w.shot("done-after-feed");
  m = await sim.motor();
  ok(m.released && m.fwd === 0 && m.back > afterSecond && m.back < afterSecond + 5 * 8192, "the third feed was cut short: " + JSON.stringify(m));
  eq((await sim.logRows()).map((r) => [r.req, r.src, r.st]), [[5, 0, 1], [5, 0, 1], [1, 0, 0]], "the log has all three");

  w.step("with the feed over, the feeder's own network switches off");
  await w.advance(11);
  await until("the feeder's network to go", async () => (await sim.wifi({})).ap === false);
}
