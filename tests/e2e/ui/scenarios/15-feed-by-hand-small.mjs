// 15. Feed by hand on a small phone (320 x 568): the fallback screen with its third action, the PIN and direct
// Home fit the width, and the feed panel follows Today's list instead of covering it. Then what direct Home
// says when the feeder stops answering, a long pet name, and a session that ends.
import { PET, PIN, WIFI, eq, ok, has, lacks, until } from "../lib/kit.mjs";

const DIRECT = ".callout.info.banner >> Connected straight to the feeder";
const LONG = "Sir Barkley Fluffington";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const feeds = [600, 750, 840, 960, 1110, 1200].map((t) => ({ t, p: 2, on: true }));
  await sim.ok("PUT", "/api/schedule", { on: true, feeds });
  await sim.wifi({ link: false, via_ap: null });
  await until("the feeder to notice", async () => (await sim.hello()).offline_s !== null);
  await w.advance(121);
  await until("fallback mode", async () => (await sim.hello()).mode === "fallback");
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
  const box = () => page.evaluate(() => {
    const r = (s) => document.querySelector(s).getBoundingClientRect();
    const rows = Array.from(document.querySelectorAll(".today .list-item")).map((el) => Math.round(el.getBoundingClientRect().bottom));
    const sn = document.querySelector(".snackbar");
    return { h: innerHeight, scroll: document.documentElement.scrollHeight, y: Math.round(scrollY), panelTop: Math.round(r(".feedpanel").top), panelBottom: Math.round(r(".feedpanel").bottom),
      position: getComputedStyle(document.querySelector(".feedpanel")).position, rows, snack: sn ? [Math.round(sn.getBoundingClientRect().top), Math.round(sn.getBoundingClientRect().bottom)] : null };
  });

  w.step("the fallback screen with three actions, and the PIN");
  await page.goto(sim.origin + "/");
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  await fits("fallback");
  const foot = await page.evaluate(() => { const b = document.querySelector(".foot .btn.text").getBoundingClientRect(); return [Math.round(b.bottom), document.documentElement.scrollHeight]; });
  ok(foot[0] <= foot[1], "the third action is on the page: " + foot);
  await page.click("button >> Feed " + PET + " by hand");
  await page.waitFor("h1 >> Enter the PIN");
  await fits("pin");
  await page.type(".pin input", PIN);

  w.step("direct Home: Today's rows first, the feed panel after the last one");
  await page.waitFor(DIRECT);
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  await page.waitFor(".today .list-item >> 8:00 PM");
  await until("the focus on the headline", () => page.evaluate(() => document.activeElement.tagName === "H1"));
  eq(await page.evaluate(() => scrollY), 0, "taking the focus did not scroll the page");
  await fits("direct home");
  let b = await box();
  ok(!(await page.exists(".bottom-nav")), "no tabs");
  eq(b.position, "static", "on a short screen the feed panel is part of the page, not pinned over it");
  eq(b.rows.length, 6, "six feed times to come");
  ok(b.panelTop >= b.rows[5] && b.panelTop >= b.h, "the feed panel comes after the last row, below the fold: " + JSON.stringify(b));
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  b = await box();
  ok(b.panelTop > 0 && b.panelBottom <= b.h, "at the end of the page the whole feed panel is on screen: " + JSON.stringify(b));
  eq(b.y + b.h, b.scroll, "and it is the last thing on the page");
  await fits("direct home scrolled");

  w.step("a feed from there: the message stays clear of the feed panel");
  await until("Feed to be on (it starts held for a second on this screen)", async () => (await page.attr("button.feed", "disabled")) === false);
  await page.click('[aria-label="One portion less"]');
  await page.click("button >> Feed " + PET + " now");
  await page.waitFor(".snackbar >> " + PET + " got 1 portion", { timeout: 10000 });
  b = await box();
  ok(b.snack[0] >= 0 && b.snack[1] <= b.panelTop, "the message is on screen, above the feed panel: " + JSON.stringify(b));
  eq(await sim.motor(), { fwd: 0, back: 8192, released: true }, "one portion was given");
  await fits("direct home message");
  await page.waitFor(".snackbar", { gone: true, timeout: 8000 });

  w.step("with the schedule off, Today explains it but offers no way into Schedule");
  await sim.ok("PUT", "/api/schedule", { on: false, feeds });
  await page.waitFor(".today .sub >> The schedule is off, so " + PET + " is only fed when you tap Feed now.");
  eq(await page.count("#app a"), 0, "no link on direct Home");
  lacks(await page.bodyText(), "Open schedule");
  await sim.ok("PUT", "/api/schedule", { on: true, feeds });

  w.step("the feeder stops answering: the message points to the home WiFi and petfeeder.local");
  await page.evaluate(() => window.scrollTo(0, 0));
  const stop = await page.fail("/api/");
  await page.waitFor(".callout.error.banner >> Can't reach the feeder", { timeout: 15000 });
  eq(await page.text(".callout.error.banner"), "Can't reach the feeder If your home WiFi is back, the feeder has switched this network off. Switch your phone back to " + WIFI +
    " and open petfeeder.local. If not, check that the feeder is plugged in and that your phone is still on PetFeeder-3F2A.");
  lacks(await page.bodyText(), "your phone is on your home WiFi");
  ok(!(await page.exists(".callout.info")), "'Connected straight to the feeder' gives way to it");
  eq(await page.attr("button.feed", "disabled"), true, "Feed is off");
  has(await page.text(".feedpanel .footnote"), "Feed now works again once the feeder is reachable.");
  ok(!(await page.exists(".bottom-nav")), "still no tabs");
  await fits("direct home unreachable");
  await stop();
  await page.waitFor(DIRECT, { timeout: 10000 });
  ok(!(await page.exists(".callout.error")), "the note is back once the feeder answers");

  w.step("a pet with a long name; after a reload the session of this phone is still good");
  await sim.ok("PUT", "/api/settings", { pet: LONG });
  await page.reload();
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  has(await page.text(".lead"), LONG + "'s schedule is still running.");
  eq(await page.text(".foot .btn.text"), "Feed by hand", "a name this long is left out of the button, as on Home");
  await fits("fallback long name");
  await page.click("button >> Feed by hand");
  await page.waitFor(DIRECT);
  ok(!(await page.exists("h1 >> Enter the PIN")), "no PIN after the reload");
  has(await page.text(".callout.info.banner"), "You can feed " + LONG + " and stop a feed from here.");
  await page.waitFor("h1 >> " + LONG + " was fed once today");
  await w.advance(31);                                          // past the pause after the feed
  await page.waitFor("button.feed >> Feed now");
  await fits("direct home long name");

  w.step("the session ends (the feeder restarted): the page starts over and asks for the PIN");
  await sim.kill();
  await sim.start();                                            // a restart that keeps the clock; the router is back
  await page.waitFor("h1 >> Enter the PIN", { timeout: 15000 });
  has(await page.text(".lead"), "To feed " + LONG + " from this phone. You only do this once.");
  ok(!(await page.exists(".feedpanel")) && !(await page.exists(DIRECT)), "direct Home is gone");
}
