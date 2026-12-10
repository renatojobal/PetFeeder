// 1. First-time setup: the wizard from the WiFi list to the Done screen, on the feeder's own network.
import { T0, WIFI, WIFI_PW, PIN, PET, eq, ok, has, lacks, until } from "../lib/kit.mjs";

export default async function (w) {
  const sim = w.sim;
  await sim.start("--reset-cause", "power", "--rtc-lost");
  const page = await w.openPage();
  const url = sim.origin + "/";

  w.step("the WiFi list");
  await page.goto(url);
  await page.waitFor("h1 >> Connect the feeder to your WiFi");
  await page.waitFor("button.list-item >> " + WIFI);
  has(await page.text(".eyebrow"), "Step 1 of 4");
  const nets = await page.evaluate(() => Array.from(document.querySelectorAll(".list button.list-item")).map((b) => ({
    name: b.querySelector(".truncate").textContent, icons: b.querySelectorAll("svg").length, sr: b.querySelector(".sr").textContent })));
  // strongest first, the duplicate folded, the hidden and the undecodable network dropped
  eq(nets.map((n) => n.name), [WIFI, "VECINOS", "Cafe Libre", "<img src=x onerror=1>"], "networks");
  eq(nets.map((n) => n.icons), [2, 2, 1, 2], "icons per row (signal + lock)");       // the open network has no lock
  eq(nets[2].sr, "No password");
  eq(await page.count(".list img"), 0, "an SSID must never become markup");
  has(await page.text("button.list-item >> <img"), "<img src=x onerror=1>");
  await w.shot("wifi-list");

  w.step("a password that is too short never leaves the phone");
  await page.click("button.list-item >> " + WIFI);
  await page.waitFor("h1 >> Password for " + WIFI);
  await page.type(".field input", "short");
  await page.click("button >> Next");
  has(await page.text(".field.is-error .help"), "WiFi passwords have at least 8 characters");
  await w.shot("password-too-short");

  w.step("a wrong password, the pet and the PIN");
  await page.type(".field input", "not-the-password");
  await page.click("button >> Next");
  await page.waitFor("h1 >> Who is this feeder for?");
  eq(await page.attr(".field.is-readonly input", "value"), "America/Guayaquil (GMT-5)", "timezone");
  await page.click("button >> Next");
  has(await page.text(".field.is-error .help"), "Enter your pet's name");
  await page.type(".field input", PET);
  await w.shot("pet");
  await page.click("button >> Next");
  await page.waitFor("h1 >> Choose a PIN");
  has(await page.text(".lead"), "guests on your WiFi can't feed " + PET);
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> Repeat the PIN");
  await page.type(".pin input", PIN);
  await page.click("button >> Finish setup");

  w.step("reload while the feeder is connecting");
  await page.waitFor("h1 >> Connecting to " + WIFI);
  await page.reload();
  await page.waitFor("h1 >> Connecting to " + WIFI);          // hello.connect brought the screen back
  has(await page.text(".footnote"), "If this page closes, join " + WIFI + " and open petfeeder.local");
  await w.shot("connecting");

  w.step("the feeder reports the wrong password on the password field");
  await page.waitFor("h1 >> Password for " + WIFI, { timeout: 10000 });
  has(await page.text(".field.is-error .help"), WIFI + " didn't accept this password. Check capital letters and try again.");
  await w.shot("wrong-password");
  let h = await sim.hello();
  eq([h.mode, h.connect.state, h.wifi_ssid], ["setup", "wrong_password", ""], "hello after the failure");
  ok(!sim.hasFile("settings.json"), "nothing saved after a failed attempt");
  await page.reload();                                         // the failure survives a reload too
  await page.waitFor("h1 >> Password for " + WIFI);
  has(await page.text(".field.is-error .help"), "didn't accept this password");

  w.step("the feeder restarts in the middle of an attempt: the page goes back to the wizard instead of waiting for ever");
  await page.type(".field input", WIFI_PW);
  await page.click("button >> Next");
  await page.waitFor("h1 >> Who is this feeder for?");
  await page.type(".field input", PET);
  await page.click("button >> Next");
  await page.waitFor("h1 >> Choose a PIN");
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> Repeat the PIN");
  await page.type(".pin input", PIN);
  await page.click("button >> Finish setup");
  await page.waitFor("h1 >> Connecting to " + WIFI);
  await sim.kill();                                            // a brown-out while both radios transmit
  await sim.start("--reset-cause", "power", "--rtc-lost");
  h = await sim.hello();
  eq([h.mode, h.connect], ["setup", null], "the restarted feeder knows nothing of the attempt");
  eq((await sim.ok("GET", "/api/wifi/status", undefined, 200, null)).state, "idle", "wifi/status after the restart");
  await page.waitFor("h1 >> Connect the feeder to your WiFi", { timeout: 10000 });
  has(await page.text(".eyebrow"), "Step 1 of 4");
  ok(!sim.hasFile("settings.json"), "nothing was saved by the interrupted attempt");
  await page.click("button.list-item >> " + WIFI);
  await page.waitFor("h1 >> Password for " + WIFI);

  w.step("the right password, the pet name, the PIN with one mismatch");
  await page.type(".field input", WIFI_PW);
  await page.click("button >> Next");
  await page.waitFor("h1 >> Who is this feeder for?");
  await page.type(".field input", PET);
  await page.click("button >> Next");
  await page.waitFor("h1 >> Choose a PIN");
  await w.shot("pin");
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> Repeat the PIN");
  await page.type(".pin input", "1111");
  has(await page.text(".pin-msg.err"), "Those didn't match. Type your PIN again.");
  await page.waitFor("button >> Start over with a new PIN");
  await w.shot("pin-mismatch");
  await page.type(".pin input", PIN);
  await page.click("button >> Finish setup");

  w.step("Connecting, then Done with the address and the IP");
  await page.waitFor("h1 >> Connecting to " + WIFI);
  has(await page.text(".lead"), "This takes up to 30 seconds. Keep this page open.");
  await page.waitFor("h1 >> " + PET + "'s feeder is ready", { timeout: 10000 });
  has(await page.text(".addr"), "petfeeder.local");
  has(await page.text(".addr"), "If that doesn't open, use 192.168.1.223");
  has(await page.text(".lead"), "It's now on " + WIFI);
  ok(!(await page.exists("button >> Open PetFeeder")), "no Open button on the feeder's own network");
  await w.shot("done");

  w.step("the feeder committed by itself");
  h = await sim.hello();
  eq([h.mode, h.pet, h.wifi_ssid, h.connect.state], ["run", PET, WIFI, "connected"], "hello after setup");
  const saved = sim.saved();
  eq([saved.wifi.ssid, saved.pet, saved.tz, saved.tz_offset_min], [WIFI, PET, "America/Guayaquil", -300], "settings.json");
  const now = await sim.advance(0);
  ok(Math.abs(now - T0) < 120, "the feeder's clock was set from the phone (" + now + ")");

  w.step("reload after success: still Done");
  await page.reload();
  await page.waitFor("h1 >> " + PET + "'s feeder is ready");
  has(await page.text(".addr"), "192.168.1.223");

  w.step("back on the home WiFi the same address asks for the PIN, then shows Home");
  await sim.wifi({ via_ap: false });
  await page.reload();
  await page.waitFor("h1 >> Enter the PIN");
  has(await page.text(".lead"), "To feed " + PET + " from this phone. You only do this once.");
  await page.type(".pin input", PIN);
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  lacks(await page.bodyText(), "Can't reach the feeder");
  await until("the page's own session on flash", () => sim.saved().sessions.length === 1);
  await w.shot("home-after-setup");
}
