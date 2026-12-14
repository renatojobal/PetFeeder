// 5. Log: empty on a new feeder, then three days of feeds grouped by day, with a feed missed in a power cut.
import { PET, eq, ok, has, until } from "../lib/kit.mjs";

const idle = (sim) => until("the feed to end", async () => (await sim.state()).feed.state !== "feeding", 10000);

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();

  w.step("a new feeder has an empty log");
  await w.tab("Log");
  await page.waitFor(".empty h2 >> No feeds yet");
  has(await page.text(".empty p"), "so you always know if " + PET + " has eaten");
  await w.shot("empty");
  await page.click(".empty a >> Go to Home");
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");

  w.step("Wednesday: one portion by hand");
  await sim.ok("POST", "/api/feed", { portions: 1 }, 202);
  await idle(sim);

  w.step("Thursday: the 8:10 feed runs on schedule");
  await w.advance(86400);
  await sim.tick();                          // a scheduler tick first: a feed time added in the same second as
                                             // the jump would count as missed on Wednesday
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t: 490, p: 2, on: true }] });
  let st = await sim.state();
  await w.advance(490 * 60 - (st.now + st.off * 60) % 86400 - 2);
  await until("the scheduled feed", async () => (await sim.logRows()).some((r) => r.src === 1 && r.st === 0), 10000);

  w.step("Friday 8:05: a feed by hand, stopped early");
  st = await sim.state();
  await w.advance(86400 + 485 * 60 - (st.now + st.off * 60) % 86400);
  await sim.ok("POST", "/api/feed", { portions: 5 }, 202);
  await until("some food", async () => (await sim.state()).feed.pct >= 15);
  await sim.ok("POST", "/api/stop", undefined);
  await idle(sim);
  await sim.tick();                          // one scheduler tick, so its watermark is past 8:05

  w.step("the power goes off before 8:10 and comes back at 8:40");
  await sim.kill();
  await page.waitFor(".callout.banner >> Can't reach the feeder", { timeout: 10000 });
  await sim.start("--reset-cause", "power", "--rtc-lost");
  eq((await sim.state()).clock_ok, false, "the clock is lost after the power cut");
  await page.shiftClock(35 * 60);
  await page.reload();                       // the phone brings the time back

  w.step("Home tells about the power cut and the missed feed");
  await page.waitFor(".callout.info >> The clock was reset by a power cut", { timeout: 8000 });
  await page.waitFor(".today .list-item.missed >> 8:10 AM");
  has(await page.text(".today .list-item.missed"), "Missed");
  has(await page.text(".today .list-item.missed"), "The feeder was off");
  await page.waitFor("h1 >> " + PET + " was fed once today");
  await w.shot("home-power-cut");
  await page.click(".callout.info button >> Got it");
  await page.waitFor(".callout.info", { gone: true });
  await until("the notice to be cleared on the feeder", async () => (await sim.state()).notice === null);

  w.step("the log groups the feeds by day");
  await w.tab("Log");
  await page.waitFor(".log-day");
  const days = await page.evaluate(() => Array.from(document.querySelectorAll(".log-day")).map((d) => ({
    name: d.querySelector(".day-head strong").textContent, sum: d.querySelector(".day-head span").textContent,
    rows: Array.from(d.querySelectorAll(".list-item")).map((r) => r.innerText.replace(/\s*\n\s*/g, " | ").trim()) })));
  eq(days.map((d) => d.name), ["Today", "Yesterday", "Wednesday, 9 June"], "day headers");
  eq(days[0].sum, "1 feed · 1 missed", "Friday's summary");
  eq(days[0].rows.length, 2, "Friday's rows");
  eq(days[0].rows[0], "Missed · 2 portions | The feeder was off | 8:10 AM", "the missed row");
  ok(/^About (½|1|1½|2|2½|3) of 5 portions \| Fed by hand · stopped early \| 8:05 AM$/.test(days[0].rows[1]), "the stopped row, got " + days[0].rows[1]);
  eq(days[1], { name: "Yesterday", sum: "1 feed · 2 portions", rows: ["2 portions | Scheduled | 8:10 AM"] }, "Thursday");
  eq(days[2], { name: "Wednesday, 9 June", sum: "1 feed · 1 portion", rows: ["1 portion | Fed by hand | 8:00 AM"] }, "Wednesday");
  eq(await page.count(".log-day .list-item.missed"), 1, "one row marked as missed");
  await w.shot("three-days", { full: true });

  w.step("the feeder logged the missed feed once, with its reason");
  await sim.tick();
  const rows = await sim.logRows();
  eq(rows.map((r) => [r.src, r.st, r.req]), [[1, 2, 2], [0, 1, 5], [1, 0, 2], [0, 0, 1]], "log rows, newest first");
  eq(rows.map((r) => r.why), [0, undefined, undefined, undefined], "only the missed row carries a reason: 0, the feeder was off");
}
