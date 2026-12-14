// 3. Home: Feed now with its progress, the pause between feeds, Stop, and what Today says afterwards.
import { PET, eq, ok, has, until } from "../lib/kit.mjs";

// Slow enough to watch: one portion (8192 half-steps) takes about 2.5 s.
export const options = { speed: 4 };

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();

  w.step("Home before any feed");
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  has(await page.text(".hero .eyebrow"), "Wednesday, 9 June");
  has(await page.text(".conn"), "petfeeder.local");
  eq(await page.text(".stepper .val"), "2", "portions start at 2");
  await page.click('[aria-label="One portion more"]');
  eq(await page.text(".stepper .val"), "3");
  await page.click('[aria-label="One portion less"]');
  eq(await page.text(".stepper .val"), "2");
  eq(await sim.motor(), { fwd: 0, back: 0, released: true }, "motor before");

  w.step("Feed now with 2 portions: progress and Stop");
  await page.click("button >> Feed " + PET + " now");
  await page.waitFor(".feedstatus >> Feeding 2 portions");
  await page.waitFor("button >> Stop");
  await until("the bar to move", async () => Number(await page.attr(".bar", "ariaValueNow")) > 0);
  ok(/About \d+ seconds? left|Almost done/.test(await page.text(".feedstatus")), "time left under the title");
  ok(!(await page.exists(".stepper")), "no portion stepper while feeding");
  has(await page.text(".today"), "Fed by hand · feeding now");
  await w.shot("feeding");
  ok(!(await sim.motor()).released, "coils energised while feeding");

  w.step("it finishes: snackbar, pause, Today and the headline");
  await page.waitFor(".snackbar >> " + PET + " got 2 portions", { timeout: 10000 });
  await page.waitFor("button.feed >> Ready in 0:");
  eq(await page.attr("button.feed", "disabled"), true, "Feed is off during the pause");
  has(await page.text(".feedpanel .footnote"), "A short pause between feeds protects the motor.");
  await page.waitFor("h1 >> " + PET + " was fed once today");
  has(await page.text(".hero .sub"), "2 portions so far · last at 8:0");
  const row = await page.text(".today .list-item");
  has(row, "2 portions");
  has(row, "Fed by hand");
  eq(await page.count(".today .list-item"), 1, "rows in Today");
  eq(await page.count(".kibbles span:not(.off)"), 2, "filled kibbles");
  await w.shot("fed-cooldown");
  eq(await sim.motor(), { fwd: 0, back: 2 * 8192, released: true }, "motor after 2 portions");   // dispense direction is -1
  let rows = await sim.logRows();
  eq(rows.map((r) => [r.req, r.x10, r.src, r.st]), [[2, 20, 0, 0]], "log after the first feed");

  w.step("the pause counts down and ends");
  await w.advance(20);
  await page.waitFor("button.feed >> Ready in 0:0");
  await w.advance(11);
  await page.waitFor("button.feed >> Feed " + PET + " now");
  eq(await page.attr("button.feed", "disabled"), false);

  w.step("Feed 5 portions, then Stop");
  for (let i = 0; i < 3; i++) await page.click('[aria-label="One portion more"]');
  eq(await page.text(".stepper .val"), "5");
  eq(await page.attr('[aria-label="One portion more"]', "disabled"), true, "5 is the most");
  await page.click("button >> Feed " + PET + " now");
  await page.waitFor(".feedstatus >> Feeding 5 portions");
  await until("some food", async () => (await sim.state()).feed.pct >= 8);
  await page.click("button >> Stop");
  await page.waitFor(".snackbar >> Stopped. " + PET + " got about", { timeout: 5000 });
  has(await page.text(".snackbar"), "of 5 portions.");
  await page.waitFor(".today .list-item >> Stopped early");
  ok(/About (½|1|1½|2|2½|3) of 5 portions/.test(await page.text(".today .list-item >> Stopped early")), "the stopped row says how much");
  await page.waitFor("h1 >> " + PET + " was fed twice today");
  has(await page.text(".hero .sub"), "About ");
  await w.shot("stopped-early");

  w.step("the motor did what the log says and is released");
  const m = await sim.motor();
  ok(m.released, "coils released after Stop");
  eq(m.fwd, 0, "no steps in the wrong direction");
  ok(m.back > 2 * 8192 && m.back < 7 * 8192, "a partial feed, got " + m.back + " half-steps");
  rows = await sim.logRows();
  eq([rows[0].req, rows[0].src, rows[0].st], [5, 0, 1], "the newest log row is 'stopped early'");
  ok(rows[0].x10 > 0 && rows[0].x10 < 50, "given_x10 of the stopped feed: " + rows[0].x10);
  ok(Math.abs((m.back - 2 * 8192) / 8192 * 10 - rows[0].x10) <= 10, "log (" + rows[0].x10 + ") and motor (" + (m.back - 2 * 8192) + ") agree");
  eq((await sim.state()).feed.state, "cooldown");

  w.step("a long day: the feed panel and the tabs stay in reach while Today scrolls");
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [600, 720, 840, 960, 1080, 1200].map((t) => ({ t, p: 2, on: true })) });
  await page.waitFor(".today .list-item >> 8:00 PM");
  eq(await page.count(".today .list-item"), 8, "two feeds done and six to come");
  has(await page.text(".today .list-item.next"), "10:00 AM");
  const box = () => page.evaluate(() => {
    const r = (s) => { const b = document.querySelector(s).getBoundingClientRect(); return { top: Math.round(b.top), bottom: Math.round(b.bottom) }; };
    const rows = document.querySelectorAll(".today .list-item");
    return { h: innerHeight, scroll: document.documentElement.scrollHeight, nav: r(".bottom-nav"), panel: r(".feedpanel"), top: r(".topbar"),
      last: Math.round(rows[rows.length - 1].getBoundingClientRect().bottom) };
  });
  let b = await box();
  ok(b.scroll > b.h, "the page is longer than the screen (" + b.scroll + ")");
  eq(b.nav.bottom, b.h, "the tabs sit on the bottom edge");
  ok(b.panel.bottom <= b.nav.top && b.panel.top > b.h / 2, "the feed panel sits right above the tabs: " + JSON.stringify(b.panel));
  await w.shot("long-day");
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  b = await box();
  eq(b.nav.bottom, b.h, "the tabs stay on the bottom edge when scrolled");
  ok(b.panel.bottom <= b.nav.top, "the feed panel stays above the tabs when scrolled");
  ok(b.last <= b.panel.top, "the last row can be scrolled clear of the feed panel (row ends at " + b.last + ", panel starts at " + b.panel.top + ")");
  eq(b.top.top, 0, "the top bar stays on the top edge");
  await w.shot("long-day-scrolled");
}
