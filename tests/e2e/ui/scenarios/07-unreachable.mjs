// 7. "Can't reach the feeder": the feeder goes away while Home is open, and comes back.
import { PET, eq, ok, has, until } from "../lib/kit.mjs";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const feeds = [{ t: 1110, p: 2, on: true }];
  await sim.ok("PUT", "/api/schedule", { on: true, feeds });
  const page = await w.openPage();
  await w.unlock();
  await sim.ok("POST", "/api/feed", { portions: 1 }, 202);
  await page.waitFor("h1 >> " + PET + " was fed once today", { timeout: 8000 });
  await w.advance(31);                                         // past the pause between feeds
  await page.waitFor("button.feed >> Feed " + PET + " now");
  eq(await page.attr("button.feed", "disabled"), false, "Feed is on while the feeder answers");
  ok(!(await page.exists(".callout.banner")), "no banner while the feeder answers");

  w.step("the feeder disappears");
  await sim.kill();
  await page.waitFor(".callout.error.banner >> Can't reach the feeder", { timeout: 12000 });
  has(await page.text(".callout.error.banner"), "Check that it's plugged in and that your phone is on your home WiFi. Trying again every few seconds. Scheduled feeds still run on their own.");
  has(await page.text(".conn.off"), "Not connected");
  eq(await page.attr("button.feed", "disabled"), true, "Feed is off");
  has(await page.text(".feedpanel .footnote"), "Feed now works again once the feeder is reachable.");
  has(await page.text(".hero .sub"), "as of 8:0");              // the last data stays, with its time
  has(await page.text("h1"), PET + " was fed once today");
  await w.shot("home-unreachable");

  w.step("the other tabs say so too and switch their controls off");
  await w.tab("Settings");
  await page.waitFor(".callout.error.banner >> Can't reach the feeder");
  await page.waitFor(".empty h2 >> Couldn't load the settings");
  await w.shot("settings-unreachable");
  await w.tab("Home");
  await page.waitFor(".callout.error.banner >> Can't reach the feeder");
  ok(page.netErrors.length > 0, "the failed polls were seen as network errors");

  w.step("the feeder is back: the banner goes away");
  await sim.start();                                           // a restart that keeps the clock
  await page.waitFor(".callout.error.banner", { gone: true, timeout: 10000 });
  has(await page.text(".conn"), "petfeeder.local");
  await page.waitFor("button.feed >> Feed " + PET + " now");
  eq(await page.attr("button.feed", "disabled"), false, "Feed is on again");
  has(await page.text(".hero .sub"), "last at 8:0");
  await w.shot("home-back");

  w.step("and it feeds again");
  await page.click("button.feed");
  await page.waitFor(".snackbar >> " + PET + " got 2 portions", { timeout: 10000 });
  await page.waitFor("h1 >> " + PET + " was fed twice today");

  w.step("with the schedule switched off, the banner does not say that scheduled feeds still run");
  await sim.ok("PUT", "/api/schedule", { on: false, feeds });
  await page.waitFor(".today .sub >> The schedule is off");
  await sim.kill();
  await page.waitFor(".callout.error.banner >> Can't reach the feeder", { timeout: 12000 });
  eq(await page.text(".callout.error.banner"), "Can't reach the feeder Check that it's plugged in and that your phone is on your home WiFi. Trying again every few seconds.");
  await sim.start();
  await page.waitFor(".callout.error.banner", { gone: true, timeout: 10000 });
}
