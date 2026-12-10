// 11. Scheduled feeds that were not given, each with its reason on Home and in the Log: Stop pressed while the
// feed was waiting, the feeder busy for ten minutes, the clock set forward past the feed time.
import { PET, TZ, OFF, eq, ok, has, until } from "../lib/kit.mjs";

export const options = { speed: 4 };        // one portion takes about 2.5 s, five about 12 s

// A feed time (minutes of the day) as the page writes it for this test's 12-hour phone.
const clock = (t) => ((Math.floor(t / 60) + 11) % 12 + 1) + ":" + String(t % 60).padStart(2, "0") + (t < 720 ? " AM" : " PM");

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  // The minute of the day on the feeder's clock, and the seconds left in it.
  const minute = async () => { const s = await sim.state(), l = s.now + s.off * 60; return { m: Math.floor(l % 86400 / 60), left: 60 - l % 60, now: s.now }; };
  const missed = (text) => page.waitFor(".today .list-item.missed >> " + text, { timeout: 8000 });

  w.step("two feed times a minute apart; Stop during the first one skips the second");
  let c = await minute();
  const t1 = c.m + 1, t2 = c.m + 2;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t: t1, p: 5, on: true }, { t: t2, p: 2, on: true }] });
  await sim.tick();
  await w.advance(c.left);                                      // the first feed time
  await page.waitFor(".feedstatus >> " + clock(t1) + " feed · 5 portions", { timeout: 10000 });
  await w.advance(60);                                          // the second one comes while the first still runs
  await sim.tick(2);
  eq((await sim.logRows()).length, 1, "the second feed is waiting: nothing is logged for it yet");
  await until("some food", async () => (await sim.state()).feed.pct >= 10);
  await page.click("button >> Stop");
  // The message is about the feed that was stopped, not about the newer row of the one that was skipped.
  await page.waitFor(".snackbar >> Stopped. " + PET + " got about", { timeout: 5000 });
  has(await page.text(".snackbar"), "of 5 portions.");
  await missed("Skipped · you pressed Stop");
  const row = await page.text(".today .list-item.missed");
  has(row, clock(t2));
  has(row, "Missed");
  has(await page.text(".today .list-item >> " + clock(t1)), "Stopped early");
  await w.shot("home-skipped-stop");
  let rows = await sim.logRows();
  eq(rows.map((r) => [r.src, r.st, r.why, r.req]), [[1, 2, 1, 2], [1, 1, undefined, 5]], "the feeder's rows: skipped by Stop, stopped early");

  w.step("a long feed by hand keeps the feeder busy for ten minutes: the feed that waited is skipped");
  await w.advance(31);                                          // past the pause between feeds
  await until("idle", async () => (await sim.state()).feed.state === "idle");
  c = await minute();
  const t3 = c.m + 1;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t: t3, p: 1, on: true }] });
  await sim.tick();
  await sim.ok("POST", "/api/feed", { portions: 5 }, 202);
  await w.advance(c.left + 1);                                  // the feed time comes while the feeder is busy
  await sim.tick(2);
  await w.advance(601);                                         // ten minutes later it still is
  await sim.tick(2);
  eq((await sim.state()).feed.state, "feeding", "the feed by hand is still running");
  await missed("Skipped · another feed was running");
  has(await page.text(".today .list-item.missed >> " + clock(t3)), "Missed");
  await sim.ok("POST", "/api/stop", undefined);
  await until("the feed by hand to end", async () => (await sim.state()).feed.state !== "feeding");

  w.step("the clock is set forward past a feed time: skipped, and the row says the clock changed");
  await sim.tick();
  c = await minute();
  const t4 = c.m + 10;
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t: t4, p: 1, on: true }] });
  await sim.tick();
  const turned = (await sim.motor()).back;
  // Another phone of the owner's corrects a clock that was half an hour slow.
  eq(await sim.ok("POST", "/api/time", { now: c.now + 1800, tz: TZ, tz_offset_min: OFF }), { clock_ok: true, applied: true }, "the new time is taken");
  await page.shiftClock(1800);
  await sim.tick(2);
  await missed("Skipped · the clock changed");
  has(await page.text(".today .list-item.missed >> " + clock(t4)), "Missed");
  eq([(await sim.motor()).back, (await sim.state()).feed.state === "feeding"], [turned, false], "nothing is fed late");
  await page.waitFor(".snackbar", { gone: true, timeout: 8000 });
  await w.shot("home-skipped", { full: true });

  w.step("the Log gives the same reasons and counts every one as missed");
  await w.tab("Log");
  await page.waitFor(".log-day");
  const day = await page.evaluate(() => ({ sum: document.querySelector(".day-head span").textContent,
    rows: Array.from(document.querySelectorAll(".log-day .list-item")).map((r) => r.innerText.replace(/\s*\n\s*/g, " | ").trim()) }));
  eq(day.rows.filter((r) => r.startsWith("Missed")), [
    "Missed · 1 portion | Skipped · the clock changed | " + clock(t4),
    "Missed · 1 portion | Skipped · another feed was running | " + clock(t3),
    "Missed · 2 portions | Skipped · you pressed Stop | " + clock(t2)], "the three rows that were not given, newest first");
  eq(day.sum, "2 feeds · 3 missed", "the day's summary");
  eq(await page.count(".log-day .list-item.missed"), 3, "rows marked as missed");
  await w.shot("log-skipped");
  rows = await sim.logRows();
  eq(rows.filter((r) => r.st === 2).map((r) => r.why), [3, 2, 1], "the reasons as the feeder sends them");
  ok(rows.every((r) => r.st === 2 || !("why" in r)), "no other row carries a reason");
}
