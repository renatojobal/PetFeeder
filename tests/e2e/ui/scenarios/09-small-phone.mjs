// 9. A small phone (320 x 568): every screen fits the width, the tabs stay in reach, and on Home the feed panel
// gives the screen to Today's list instead of covering most of it.
import { PET, eq, ok, until } from "../lib/kit.mjs";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [600, 750, 840, 960, 1110, 1200].map((t) => ({ t, p: 2, on: true })) });
  await sim.ok("POST", "/api/feed", { portions: 1 }, 202);
  await until("the feed to end", async () => (await sim.state()).feed.state !== "feeding");
  const page = await w.openPage({ width: 320, height: 568 });

  // Nothing wider than the screen, nothing cut off at its right edge.
  const fits = async (what) => {
    const r = await page.evaluate(() => {
      const wide = Array.from(document.querySelectorAll("#app *, #ov *, #sn *")).filter((el) => el.getClientRects().length && !el.closest(".sr") && el.getBoundingClientRect().right > innerWidth + 0.5);
      return { scroll: document.documentElement.scrollWidth, width: innerWidth, wide: wide.slice(0, 3).map((el) => el.tagName.toLowerCase() + "." + String(el.className.baseVal === undefined ? el.className : "")) };
    });
    ok(r.scroll <= r.width && !r.wide.length, what + " to fit 320 px (page " + r.scroll + " px wide, sticking out: " + r.wide.join(", ") + ")");
    await w.shot(what.replace(/ /g, "-"));
  };

  w.step("PIN and Home");
  await page.goto(sim.origin + "/");
  await page.waitFor("h1 >> Enter the PIN");
  await fits("pin");
  await page.type(".pin input", "4821");
  await page.waitFor("h1 >> " + PET + " was fed once today");
  await page.waitFor(".today .list-item >> 6:30 PM");
  await fits("home");
  const box = () => page.evaluate(() => {
    const r = (s) => document.querySelector(s).getBoundingClientRect();
    const rows = Array.from(document.querySelectorAll(".today .list-item")).map((el) => Math.round(el.getBoundingClientRect().bottom));
    const sn = document.querySelector(".snackbar");
    return { h: innerHeight, nav: Math.round(r(".bottom-nav").bottom), navTop: Math.round(r(".bottom-nav").top), panelTop: Math.round(r(".feedpanel").top),
      panelBottom: Math.round(r(".feedpanel").bottom), position: getComputedStyle(document.querySelector(".feedpanel")).position, rows,
      snack: sn ? [Math.round(sn.getBoundingClientRect().top), Math.round(sn.getBoundingClientRect().bottom)] : null };
  });
  let b = await box();
  eq(b.nav, b.h, "the tabs sit on the bottom edge");
  eq(b.position, "static", "on a short screen the feed panel is part of the page, not pinned over it");
  eq(b.rows.length, 7, "one feed done and six to come");
  // Pinned, the panel (156 px) left 58 px of this screen to the list: one row.
  ok(b.rows.filter((y) => y <= b.navTop).length >= 3, "Today's rows fill the screen down to the tabs: " + JSON.stringify(b));
  ok(b.panelTop >= b.rows[6] && b.panelTop >= b.h, "the feed panel comes after the last row, below the fold: " + JSON.stringify(b));

  w.step("a message appears above the tabs while the feed panel is out of view");
  await w.advance(31);                                          // past the pause after the first feed
  await sim.ok("POST", "/api/feed", { portions: 1 }, 202);
  await page.waitFor(".snackbar >> " + PET + " got 1 portion", { timeout: 8000 });
  b = await box();
  ok(b.snack[0] >= 0 && b.snack[1] <= b.navTop, "the message is on screen and clear of the tabs: " + JSON.stringify(b));
  await w.shot("home-message");

  w.step("at the end of the page the feed panel is whole, above the tabs");
  await page.waitFor(".snackbar", { gone: true, timeout: 8000 });
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  b = await box();
  eq(b.nav, b.h, "the tabs stay on the bottom edge when scrolled");
  ok(b.panelTop > 0 && b.panelBottom <= b.navTop, "the whole feed panel is on screen above the tabs: " + JSON.stringify(b));
  await w.shot("home-scrolled");

  w.step("Schedule and its sheet");
  await w.tab("Schedule", page);
  await page.waitFor(".rowbtn >> 12:30 PM");
  await fits("schedule");
  await page.click(".rowbtn >> 12:30 PM");
  await page.waitFor(".sheet h2 >> Edit feed time");
  await fits("schedule sheet");
  const sheet = await page.evaluate(() => { const r = document.querySelector(".sheet").getBoundingClientRect(); return [Math.round(r.top), Math.round(r.bottom), innerHeight]; });
  ok(sheet[0] >= 0 && sheet[1] <= sheet[2], "the sheet is inside the screen: " + sheet);
  await page.click(".sheet button >> Cancel");

  w.step("Log and Settings with every sub-screen");
  await w.tab("Log", page);
  await page.waitFor(".log-day");
  await fits("log");
  await w.tab("Settings", page);
  await page.waitFor("a.list-item >> Portion size");
  await fits("settings");
  for (const [row, mark] of [["Portion size", ".slider"], ["Pet and time", ".field.is-readonly"], ["Change PIN", ".field"], ["Advanced", ".callout.warning"]]) {
    await page.click("a.list-item >> " + row);
    await page.waitFor(mark);
    await fits("settings " + row.toLowerCase());
    await page.click('[aria-label="Back"]');
    await page.waitFor("a.list-item >> Portion size");
  }
  await page.click("button.list-item >> Reset WiFi");
  await page.waitFor(".dialog h2 >> Reset WiFi?");
  await fits("reset dialog");
  await page.click(".dialog button >> Keep WiFi");
}
