// 8. Fallback: the home WiFi is gone for two minutes, the feeder opens its own network, and the phone
// picks a new WiFi from there.
import { PET, PIN, WIFI, eq, ok, has, until } from "../lib/kit.mjs";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();                                            // this phone is signed in on the home WiFi
  const lanToken = await page.evaluate(() => localStorage.getItem("petfeeder.token"));

  w.step("the router disappears; two minutes later the feeder opens its own WiFi");
  await sim.wifi({ link: false, via_ap: null });               // null: whoever connects while the AP is up is an AP client
  await until("the feeder to notice", async () => (await sim.hello()).offline_s !== null);
  await w.advance(121);
  await until("fallback mode", async () => (await sim.hello()).mode === "fallback");

  w.step("the phone joins PetFeeder-3F2A and opens the page");
  await page.reload();
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  // This feeder has no feed time, so nothing is said about a schedule (with one: scenarios 12 to 15).
  eq(await page.text(".lead"), "It keeps trying on its own.");
  ok(!(await page.exists(".callout.info")), "no 'Schedule paused' notice: the feeder knows the time");
  ok(/^Offline since 8:0\d AM/.test(await page.text(".callout.warning")), "the callout says since when: " + await page.text(".callout.warning"));
  has(await page.text(".callout.warning"), "If you changed your router or password, choose the WiFi again.");
  ok(!(await page.exists(".bottom-nav")), "no tabs on the fallback screen");
  await w.shot("fallback");

  w.step("Try again: still no luck");
  await page.click("button >> Try " + WIFI + " again");
  await until("the button to show it is busy", () => page.evaluate(() => !!document.querySelector(".btn.is-loading")));
  await page.shiftClock(16);                                   // the phone waits 15 s for the link
  await page.waitFor(".snackbar >> Still can't connect to " + WIFI + ".", { timeout: 8000 });
  eq((await sim.hello()).mode, "fallback");

  w.step("the feeder stops answering: the screen says so and switches its buttons off");
  await page.waitFor(".snackbar", { gone: true, timeout: 8000 });
  const foot = () => page.evaluate(() => Array.from(document.querySelectorAll(".foot .btn")).map((b) => b.disabled));
  let silent = await page.fail("/api/");                       // nothing reaches the feeder any more
  await page.waitFor(".callout.error >> Can't reach the feeder", { timeout: 12000 });
  eq(await page.text(".callout.error"), "Can't reach the feeder If your home WiFi is back, the feeder has switched this network off. Switch your phone back to " + WIFI +
    " and open petfeeder.local. If not, check that the feeder is plugged in and that your phone is still on PetFeeder-3F2A.");
  eq(await foot(), [true, true, true], "the three buttons are off");
  eq(await page.evaluate(() => { const c = document.querySelector(".callout.error"), h = document.querySelector("h1"); return c.previousElementSibling.contains(h); }), true, "the note comes right after the heading");
  await w.shot("fallback-unreachable");
  await silent();
  await page.waitFor(".callout.error", { gone: true, timeout: 8000 });
  eq(await foot(), [false, false, false], "and on again once the feeder answers");

  w.step("Try again, and the feeder goes silent: nothing is claimed about its WiFi");
  await page.click("button >> Try " + WIFI + " again");
  await until("the button to show it is busy", () => page.evaluate(() => !!document.querySelector(".btn.is-loading")));
  silent = await page.fail("/api/");
  await page.shiftClock(16);
  await until("the button to stop being busy", () => page.evaluate(() => !document.querySelector(".btn.is-loading")), 8000);
  ok(!(await page.exists(".snackbar >> Still can't connect")), "no 'Still can't connect' without an answer from the feeder");
  await page.waitFor(".callout.error >> Can't reach the feeder", { timeout: 8000 });
  await silent();
  await page.waitFor(".callout.error", { gone: true, timeout: 8000 });

  w.step("Choose WiFi again asks for the PIN first");
  await page.click("button >> Choose WiFi again");
  await page.waitFor("h1 >> Enter the PIN");
  has(await page.text(".lead"), "To change the feeder's WiFi.");
  await w.shot("fallback-pin");
  await w.read();
  await page.click("button >> Back");
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  await page.click("button >> Choose WiFi again");
  await page.type(".pin input", "0000");
  await page.waitFor(".pin-msg.err >> That PIN isn't right. 4 tries left.");
  await page.type(".pin input", PIN);

  w.step("the WiFi step, without the wizard's step counter");
  await page.waitFor("h1 >> Connect the feeder to your WiFi");
  has(await page.text(".eyebrow"), "PetFeeder setup");
  ok(!(await page.exists(".steps")), "no 'Step n of 4' in a re-pick");
  await page.waitFor("button.list-item >> VECINOS");
  await w.shot("repick-list");

  w.step("a wrong password for the new WiFi comes back to the fallback screen");
  await sim.wifi({ link: true, networks: [{ ssid: "VECINOS", rssi: -50, secure: true }, { ssid: "Cafe Libre", rssi: -70, secure: false }] });
  await page.click("button.list-item >> VECINOS");
  await page.waitFor("h1 >> Password for VECINOS");
  await page.type(".field input", "not-the-password");
  await page.click("button >> Next");
  await page.waitFor("h1 >> Connecting to VECINOS");
  ok(!(await page.exists(".steps")), "no step counter on Connecting either");
  await page.waitFor(".callout.error >> VECINOS didn't accept the password", { timeout: 10000 });
  await page.waitFor("h1 >> The feeder can't connect to " + WIFI);
  eq(sim.saved().wifi.ssid, WIFI, "the saved network is kept after a failed re-pick");
  await w.shot("repick-wrong-password");

  w.step("again with the right password: Connecting, then Done");
  await page.click("button >> Choose WiFi again");
  await page.waitFor("h1 >> Enter the PIN");
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> Connect the feeder to your WiFi");
  await page.click("button >> Scan again");
  await page.waitFor("button.list-item >> " + WIFI, { gone: true, timeout: 8000 });   // the old router is gone from the list
  await page.click("button.list-item >> VECINOS");
  await page.type(".field input", "vecinos123");
  await page.click("button >> Next");
  await page.waitFor("h1 >> Connecting to VECINOS");
  await page.waitFor("h1 >> " + PET + "'s feeder is ready", { timeout: 10000 });
  has(await page.text(".lead"), "It's now on VECINOS");
  has(await page.text(".addr"), "petfeeder.local");
  has(await page.text(".addr"), "192.168.1.223");
  ok(!(await page.exists("button >> Open PetFeeder")), "no Open button on the feeder's own network");
  await w.shot("repick-done");
  const h = await sim.hello();
  eq([h.mode, h.wifi_ssid, h.offline_s], ["run", "VECINOS", null], "hello after the re-pick");
  eq(sim.saved().wifi, { ssid: "VECINOS", password: "vecinos123" }, "the new network is saved");

  w.step("a reload on the feeder's network still shows Done");
  await page.reload();
  await page.waitFor("h1 >> " + PET + "'s feeder is ready");

  w.step("back on the home WiFi the phone is still signed in");
  await sim.wifi({ via_ap: false });
  await page.reload();
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  eq(await page.evaluate(() => localStorage.getItem("petfeeder.token")), lanToken, "the phone kept its own session");
  await w.shot("home-again");
}
