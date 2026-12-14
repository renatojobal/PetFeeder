// 10. Feeds at their edges: a double tap, an answer that gets lost, Stop turning into Feed under a finger, a
// feed the feeder forgot in a restart, and a test feed this page load did not start.
import { PET, eq, ok, has, until, sleep } from "../lib/kit.mjs";

export const options = { speed: 4 };        // one portion (8192 half-steps) takes about 2.5 s

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();
  const feedOn = () => until("Feed to be switched on", async () => (await page.attr("button.feed", "disabled")) === false && (await page.text("button.feed")) === "Feed " + PET + " now");
  const rows = async () => (await sim.logRows()).length;
  // The pause that follows shows that the page has seen the feed end (the message of the feed before may still be up).
  const ended = async () => {
    await page.waitFor("button.feed >> Ready in 0:", { timeout: 10000 });
    has(await page.text(".snackbar"), PET + " got 1 portion");
  };
  const noSnack = async (part, what) => ok(!(await page.exists(".snackbar >> " + part)), what);

  w.step("a double tap on Feed now: the second tap finds a busy button, not an error");
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  await page.click('[aria-label="One portion less"]');
  eq(await page.text(".stepper .val"), "1");
  const at = await page.center("button.feed");
  let release = await page.hold("/api/state$");                 // the state that follows the tap is slow to arrive
  await page.clickAt(at.x, at.y);
  await until("the feed to start", async () => (await sim.state()).feed.state === "feeding");
  await sleep(200);                                             // the 202 is back by now, the new state is not
  eq(await page.evaluate(() => { const b = document.querySelector("button.feed"); return [b.textContent, b.classList.contains("is-loading")]; }),
    ["Feed " + PET + " now", true], "the button is still Feed, and busy, until the new state is drawn");
  await page.clickAt(at.x, at.y);                               // the second tap
  await sleep(200);
  await release(true);
  await page.waitFor("button >> Stop");
  await noSnack("The feeder is busy", "no 'busy with another feed' for the owner's own feed");
  // A third tap, a moment after Stop took the button's place: it was aimed at Feed, so it must not stop the feed.
  await sleep(300);
  await page.clickAt(at.x, at.y);
  await sleep(300);
  ok(!page.requests.includes("POST /api/stop"), "the late tap of a double tap did not press Stop");
  await ended();
  eq(await rows(), 1, "one feed was given");
  eq((await sim.logRows())[0].st, 0, "and it ran to its end");

  w.step("the answer to Feed now gets lost: the feed runs, and the page does not say it couldn't start");
  await w.advance(31);                                          // past the pause between feeds
  await feedOn();
  release = await page.hold("/api/feed$");
  await page.click("button.feed");
  await until("the answer to be waiting", () => release.held() > 0);
  await release.lose();
  await release(true);
  await page.waitFor("button >> Stop");
  await sleep(300);
  await noSnack("Couldn't start the feed", "no error over a feed that is running");
  eq((await sim.state()).feed.state, "feeding", "the feeder is feeding");
  await ended();
  eq(await rows(), 2, "two feeds so far");

  w.step("a Feed now that never reaches the feeder: the page looks first, then says so");
  await w.advance(31);
  await feedOn();
  const stop = await page.fail("/api/feed$");
  await page.click("button.feed");
  await page.waitFor(".snackbar >> Couldn't start the feed. The feeder didn't answer.");
  await stop();
  eq([await rows(), (await sim.state()).feed.state], [2, "idle"], "no feed was started");
  await feedOn();

  w.step("no pause between feeds: Stop turns into Feed on the same spot, and a tap aimed at Stop must not feed again");
  await sim.ok("PUT", "/api/settings", { motor: { cooldown_s: 0 } });
  await page.click("button.feed");
  await page.waitFor("button >> Stop");
  const spot = await page.center("button >> Stop");
  // Runs in the page, so it sees the new button within a few milliseconds of the swap.
  const swapped = await page.evaluate(() => new Promise((done) => {
    const t = setInterval(() => {
      const b = document.querySelector("button.feed");
      if (!b || b.textContent.indexOf("Stop") >= 0) return;
      clearInterval(t);
      const r = b.getBoundingClientRect();
      done({ label: b.textContent, disabled: b.disabled, x: r.left + r.width / 2, y: r.top + r.height / 2 });
    }, 5);
  }));
  await page.clickAt(spot.x, spot.y);                           // the tap that was meant for Stop
  ok(Math.abs(swapped.x - spot.x) < 2 && Math.abs(swapped.y - spot.y) < 2, "Feed is on the very spot where Stop was: " + JSON.stringify([spot, swapped]));
  await sleep(500);
  eq([await rows(), (await sim.state()).feed.state], [3, "idle"], "the late tap started nothing");
  eq([swapped.label, swapped.disabled], ["Feed " + PET + " now", true], "the Feed button that takes Stop's place starts switched off");
  await until("Feed to come back on after about a second", async () => (await page.attr("button.feed", "disabled")) === false, 3000);
  eq(await page.text("button.feed"), "Feed " + PET + " now");

  w.step("Stop is never held back: a feed started from another phone can be stopped the moment it shows");
  await sim.ok("POST", "/api/feed", { portions: 5 }, 202);
  await page.click("button >> Stop");
  await page.waitFor(".snackbar >> Stopped. " + PET + " got about", { timeout: 5000 });
  has(await page.text(".snackbar"), "of 5 portions.");
  eq(await rows(), 4);

  w.step("the feeder restarts in the middle of a scheduled feed: the page reports that feed, not an older one");
  let st = await sim.state();
  const local = st.now + st.off * 60, t = (Math.floor(local % 86400 / 60) + 1) % 1440;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t, p: 5, on: true }] });
  await sim.tick();
  await w.advance(60 - local % 60);
  await page.waitFor(".feedstatus >> feed · 5 portions", { timeout: 10000 });
  await until("some food", async () => (await sim.state()).feed.pct >= 10, 10000);
  await sim.kill();                                             // a watchdog reset: the clock survives
  await sim.start("--reset-cause", "wdt");
  st = await sim.state();
  eq([st.feed.state, st.feed.source, st.feed.started], ["idle", 0, 0], "the restarted feeder has forgotten the feed");
  eq(st.today.map((r) => [r.src, r.st]).pop(), [1, 3], "its log row says 'interrupted'");
  await page.waitFor(".snackbar >> The feed stopped because of a problem. " + PET + " got about", { timeout: 12000 });
  has(await page.text(".snackbar"), "of 5 portions.");
  await page.waitFor(".today .list-item >> Stopped by a problem");
  await w.shot("home-after-restart");
  await sim.tick(2);
  eq([await rows(), (await sim.motor()).back], [5, 0], "the interrupted feed is not started again");

  w.step("Portion size after a reload in the middle of a test: 'Test done', without a size this page cannot know");
  await w.tab("Settings");
  await page.click("a.list-item >> Portion size");
  await page.waitFor(".topbar h1 >> Portion size");
  await page.setValue('.slider input[type="range"]', 20);       // 20 x 1024 half-steps: about 10 s here
  await page.click("button >> Test feed 1 portion");
  await page.waitFor("button >> Stop test");
  await page.reload();
  await page.waitFor("button >> Stop test");                    // the test is still running after the reload
  await page.waitFor(".callout.success >> Test done", { timeout: 20000 });
  eq(await page.text(".callout.success strong"), "Test done", "the title names no size");
  await w.shot("portion-tested-elsewhere");
}
