// 16. The second tap of a double tap lands on whatever has come up under the finger by then. It must not
// confirm a dialog that opened over the row that was tapped (short screens), close the PIN screen again, or
// press the Feed or Stop button of direct Home, which sits where "Feed by hand" was.
import { PET, PIN, WIFI, eq, ok, has, until, sleep } from "../lib/kit.mjs";

// Slow enough for a scheduled feed of five portions to be running while the page is looked at (about 40 s).
export const options = { speed: 2 };

const DIRECT = ".callout.info.banner >> Connected straight to the feeder";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const since = (page, mark) => page.requests.slice(mark);
  // The middle of what the two elements share on screen, if a tap there presses `over` (which is on top):
  // where the second tap of a double tap on `under` lands on `over`. null when there is no such point.
  const shared = (page, under, over) => page.evaluate((u, o) => {
    const top = document.querySelector(o), a = document.querySelector(u).getBoundingClientRect(), b = top.getBoundingClientRect();
    const x = (Math.max(a.left, b.left) + Math.min(a.right, b.right)) / 2, y = (Math.max(a.top, b.top) + Math.min(a.bottom, b.bottom)) / 2;
    const hit = document.elementFromPoint(x, y);
    return a.left <= x && x <= a.right && a.top <= y && y <= a.bottom && hit && top.contains(hit) ? { x, y } : null;
  }, under, over);
  const doubleTap = async (page, at, gap) => {
    await page.clickAt(at.x, at.y);
    await sleep(gap);
    await page.clickAt(at.x, at.y);
  };

  for (const [width, height] of [[390, 664], [320, 568]]) {
    const size = width + "x" + height;
    w.step("Reset WiFi at " + size + ": the dialog's confirming button opens over the row");
    const page = w.page = await w.openPage({ width, height });
    await w.unlock(page);
    await w.tab("Settings", page);
    await page.click("button.list-item >> Reset WiFi");
    await page.waitFor(".dialog h2 >> Reset WiFi?");
    const spot = await shared(page, "button.danger-row", ".dialog .btn.danger");
    ok(spot, "at " + size + " a part of the row lies under 'Reset WiFi' in the dialog");
    await page.click(".dialog button >> Keep WiFi");
    await page.waitFor(".dialog", { gone: true });
    let mark = page.requests.length;
    await doubleTap(page, spot, 300);
    await sleep(500);
    ok(!since(page, mark).includes("POST /api/wifi/reset"), "the second tap did not confirm the reset");
    ok(await page.exists(".dialog h2 >> Reset WiFi?"), "the dialog is still open, waiting for an answer");
    eq([(await sim.hello()).mode, sim.saved().wifi.ssid], ["run", WIFI], "the feeder still has its WiFi and PIN");
    await page.click(".dialog button >> Keep WiFi");
    await page.waitFor(".dialog", { gone: true });

    if (height === 568) {
      w.step("Restore defaults at " + size + ": the same, and the button works once it has been on screen for a moment");
      await sim.ok("PUT", "/api/settings", { motor: { reverse: true } });
      await page.click("a.list-item >> Advanced");
      await page.waitFor(".callout.warning >> For tinkering only");
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      const open = await page.evaluate(() => { const b = Array.from(document.querySelectorAll("main .btn.text")).pop(); b.id = "restore"; const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; });
      await page.clickAt(open.x, open.y);
      await page.waitFor(".dialog h2 >> Restore motor defaults?");
      const over = await shared(page, "#restore", ".dialog .btn.danger");
      ok(over, "at " + size + " a part of the button lies under 'Restore defaults' in the dialog");
      await page.click(".dialog button >> Keep my values");
      await page.waitFor(".dialog", { gone: true });
      mark = page.requests.length;
      await doubleTap(page, over, 300);
      await sleep(500);
      ok(!since(page, mark).includes("POST /api/settings/restore-motor"), "the second tap did not restore the defaults");
      eq((await sim.settings()).motor.reverse, true, "the motor direction is as the owner set it");
      ok(await page.exists(".dialog h2 >> Restore motor defaults?"), "the dialog is still open");
      await page.click(".dialog button >> Restore defaults");       // by now it has been there long enough to be meant
      await page.waitFor(".snackbar >> Defaults restored");
      eq((await sim.settings()).motor.reverse, false);
    }
    await page.close();
  }

  w.step("the router disappears; a phone that was never signed in opens the fallback screen");
  await sim.wifi({ link: false, via_ap: null });
  await until("the feeder to notice", async () => (await sim.hello()).offline_s !== null);
  await w.advance(121);
  await until("fallback mode", async () => (await sim.hello()).mode === "fallback");
  const page = w.page = await w.openPage();
  await page.goto(sim.origin + "/");
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  const hand = await page.center("button >> Feed " + PET + " by hand");

  w.step("a double tap on Feed by hand, without a session: the PIN screen stays (Back is where the button was)");
  await doubleTap(page, hand, 300);
  await sleep(400);
  ok(await page.exists("h1 >> Enter the PIN"), "the PIN screen is still there");
  eq(await page.evaluate((p) => document.elementFromPoint(p.x, p.y).textContent, hand), "Back", "Back is under that spot");
  await page.type(".pin input", PIN);
  await page.waitFor(DIRECT);
  await until("Feed to be on", async () => (await page.attr("button.feed", "disabled")) === false);
  await page.click('.topbar [aria-label="Back"]');
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);

  w.step("with a session no PIN screen comes in between: the second tap finds direct Home's Feed button, held");
  let mark = page.requests.length;
  await page.clickAt(hand.x, hand.y);
  // Runs in the page: what is under the finger from the moment the feed panel is there.
  const under = await page.evaluate((p) => new Promise((done) => {
    const t = setInterval(() => {
      const b = document.querySelector("button.feed");
      if (!b) return;
      clearInterval(t);
      const top = document.elementFromPoint(p.x, p.y);
      done({ hit: b === top || b.contains(top), label: b.textContent, disabled: b.disabled });
    }, 5);
  }), hand);
  eq(under, { hit: true, label: "Feed " + PET + " now", disabled: true }, "Feed now is under the spot of Feed by hand, and starts switched off");
  await sleep(600);
  await page.clickAt(hand.x, hand.y);                           // the second tap, or an impatient one
  await sleep(300);
  ok(!since(page, mark).includes("POST /api/feed"), "no feed was asked for: " + since(page, mark).filter((r) => r !== "GET /api/hello"));
  eq([(await sim.state()).feed.state, (await sim.motor()).back, (await sim.logRows()).length], ["idle", 0, 0], "the feeder gave nothing");
  await until("Feed to come on about a second after the screen is there", async () => (await page.attr("button.feed", "disabled")) === false, 3000);
  await page.click('.topbar [aria-label="Back"]');
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);

  w.step("a scheduled feed is running: the second tap finds Stop there, and must not cut that feed short");
  const st = await sim.state();
  const local = st.now + st.off * 60, t = (Math.floor(local % 86400 / 60) + 1) % 1440;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t, p: 5, on: true }] });
  await sim.tick();
  await w.advance(60 - local % 60);
  await until("the scheduled feed to run", async () => (await sim.state()).feed.state === "feeding", 10000);
  mark = page.requests.length;
  await doubleTap(page, hand, 400);
  await page.waitFor("button >> Stop");
  ok(await page.evaluate((p) => { const b = document.querySelector("button.feed"), top = document.elementFromPoint(p.x, p.y); return b === top || b.contains(top); }, hand), "Stop is under the spot of Feed by hand");
  await sleep(300);
  ok(!since(page, mark).includes("POST /api/stop"), "the second tap did not stop the scheduled feed");
  const f = (await sim.state()).feed;
  eq([f.state, f.source, f.portions], ["feeding", 1, 5], "it is still running");
  has(await page.text(".feedstatus"), "feed · 5 portions");
  await w.shot("direct-home-scheduled-feed");

  w.step("Stop works as soon as it can have been meant");
  await w.read();
  await page.click("button >> Stop");
  await page.waitFor(".snackbar >> Stopped. " + PET + " got about", { timeout: 5000 });
  eq((await sim.logRows()).map((r) => [r.req, r.src, r.st]), [[5, 1, 1]], "one row: the scheduled feed, stopped by the owner");
}
