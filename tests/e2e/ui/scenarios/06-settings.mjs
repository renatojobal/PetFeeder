// 6. Settings: portion size and test feed, pet name, PIN change, Advanced, restore defaults, Reset WiFi.
import { PET, PIN, WIFI, eq, ok, has, lacks, until } from "../lib/kit.mjs";

export const options = { speed: 6 };        // a test feed at size 12 takes about 2.5 s

// The input that belongs to a visible label.
async function field(page, label) {
  const id = await page.evaluate((l) => {
    const el = Array.from(document.querySelectorAll(".field > label")).find((x) => x.textContent.trim() === l && x.getClientRects().length);
    return el ? el.htmlFor : null;
  }, label);
  if (!id) throw new Error("no field labelled " + JSON.stringify(label));
  return "#" + id;
}
const secs = (n) => n + " second" + (n === 1 ? "" : "s");

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();
  let cfg = await sim.settings();
  const sps = cfg.sec_per_size;
  eq(sps, 1.792, "seconds of motor time per size step, with the standard step delay");

  w.step("Settings");
  await w.tab("Settings");
  await page.waitFor("a.list-item >> Portion size");
  has(await page.text("a.list-item >> Portion size"), "Size 8 · about 14 seconds of food");
  eq(await page.evaluate(() => [document.activeElement.tagName, document.activeElement.textContent]), ["H1", "Settings"], "a tab change puts the focus on the new screen's heading");
  has(await page.text("a.list-item >> Pet and time"), PET + " · Guayaquil time");
  has(await page.text("button.list-item >> Reset WiFi"), "Connected to " + WIFI);
  has(await page.text(".content .footnote"), "PetFeeder 2.0.0 · petfeeder.local · 192.168.1.223");
  await w.shot("settings");

  w.step("Portion size: the slider changes the seconds");
  await page.click("a.list-item >> Portion size");
  await page.waitFor(".topbar h1 >> Portion size");
  eq(await page.evaluate(() => [document.activeElement.tagName, document.activeElement.textContent]), ["H1", "Portion size"], "so does opening a sub-screen");
  eq(await page.text(".sizeval"), "8");
  has(await page.text(".slider .ends"), "About " + secs(Math.round(8 * sps)) + " of food");
  await w.shot("portion");
  await page.setValue('.slider input[type="range"]', 12);
  eq(await page.text(".sizeval"), "12");
  has(await page.text(".slider .ends"), "About " + secs(Math.round(12 * sps)) + " of food");
  ok(Math.round(12 * sps) !== Math.round(8 * sps), "the seconds changed with the size");

  w.step("Test feed runs at the slider's size");
  await page.click("button >> Test feed 1 portion");
  await page.waitFor(".feedstatus >> Testing 1 portion");
  await page.waitFor("button >> Stop test");
  await w.shot("portion-testing");
  await page.waitFor(".callout.success >> Test done at size 12", { timeout: 10000 });
  await page.waitFor("button.secondary >> Ready in 0:");
  eq(await page.attr("button.secondary", "disabled"), true, "Test is off during the pause");
  has(await page.text(".foot .footnote"), "A short pause between feeds protects the motor.");
  await w.shot("portion-tested");
  eq(await sim.motor(), { fwd: 0, back: 12 * 1024, released: true }, "motor after the test (size 12 = 12 x 90 degrees)");
  eq((await sim.settings()).portion_size, 8, "a test does not save the size");

  w.step("Save persists the size");
  await page.click("button >> Save portion size");
  await page.waitFor(".snackbar >> Saved");
  await page.waitFor("a.list-item >> Size 12 · about " + secs(Math.round(12 * sps)) + " of food");
  eq((await sim.settings()).portion_size, 12, "portion_size on the feeder");

  w.step("Pet and time: rename");
  await page.click("a.list-item >> Pet and time");
  await page.waitFor(".topbar h1 >> Pet and time");
  const name = await field(page, "Pet's name");
  eq(await page.attr(name, "value"), PET);
  eq(await page.attr(await field(page, "Timezone"), "value"), "America/Guayaquil (GMT-5)");
  has(await page.text(".field.is-readonly .help"), "set from your phone");
  ok(!(await page.exists("button >> Use this phone's timezone")), "no timezone offer when the phone agrees");
  await page.type(name, " ");
  await page.click("button >> Save");
  has(await page.text(".field.is-error .help"), "Enter your pet's name, for example Milo");
  await page.type(name, "Luna");
  await w.shot("pet");
  await page.click("button >> Save");
  await page.waitFor(".snackbar >> Saved");
  await page.waitFor("a.list-item >> Luna · Guayaquil time");
  eq((await sim.settings()).pet, "Luna", "pet on the feeder");
  await w.tab("Home");
  await page.waitFor("h1 >> Luna was fed once today");          // the test feed counts as fed by hand
  await w.advance(31);                                          // past the pause after the test feed
  await page.waitFor("button.feed >> Feed Luna now");
  await w.shot("home-renamed");

  w.step("Change PIN: wrong current PIN, then two new PINs that differ");
  const other = await w.openPage();                             // a second phone, signed in with the old PIN
  await w.unlock(other);
  const otherToken = await other.evaluate(() => localStorage.getItem("petfeeder.token"));
  await w.tab("Settings");
  await page.click("a.list-item >> Change PIN");
  await page.waitFor(".topbar h1 >> Change PIN");
  const cur = await field(page, "Current PIN"), a = await field(page, "New PIN"), b = await field(page, "Repeat new PIN");
  await page.type(cur, "0000");
  await page.type(a, "2468");
  await page.type(b, "2468");
  await page.click("button >> Change PIN");
  has(await page.text(".field.is-error .help"), "That isn't the current PIN. 4 tries left.");
  eq(await page.text(".field.is-error label"), "Current PIN");
  await w.shot("pin-wrong-current");
  await page.type(cur, PIN);
  await page.type(b, "2469");
  await page.click("button >> Change PIN");
  has(await page.text(".field.is-error .help"), "The two new PINs don't match. Type the same 4 digits twice.");
  eq(await page.text(".field.is-error label"), "Repeat new PIN");
  eq((await sim.http("POST", "/api/unlock", { pin: PIN }, null)).status, 200, "the old PIN still works after a mismatch");

  w.step("Change PIN: success signs the other phone out");
  await page.type(b, "2468");
  await page.click("button >> Change PIN");
  await page.waitFor(".snackbar >> PIN changed");
  await page.waitFor("a.list-item >> Change PIN");
  await other.waitFor("h1 >> Enter the PIN", { timeout: 8000 });  // its next poll was refused
  eq((await sim.http("GET", "/api/state", undefined, otherToken)).status, 401, "the other phone's old token");
  eq(await other.evaluate(() => localStorage.getItem("petfeeder.token")), null, "the dead token is forgotten");
  await other.type(".pin input", PIN);
  await other.waitFor(".pin-msg.err >> That PIN isn't right. 4 tries left.");
  await other.type(".pin input", "2468");
  await other.waitFor("h1 >> Luna was fed once today");
  await other.screenshot("second-phone-home");
  await other.close();
  sim.token = (await sim.ok("POST", "/api/unlock", { pin: "2468" }, 200, null)).token;
  await page.reload();                                          // this phone kept its session
  await page.waitFor("a.list-item >> Change PIN");

  w.step("Advanced: checked on the phone, and refused by the feeder");
  await page.click("a.list-item >> Advanced");
  await page.waitFor(".callout.warning >> For tinkering only");
  const delay = await field(page, "Step delay (microseconds)");
  eq(await page.attr(delay, "value"), "1600");
  await w.shot("advanced");
  await page.type(delay, "100");
  await page.click("button >> Save");
  has(await page.text(".field.is-error .help"), "Type a whole number from 900 to 5000");
  // The page only sends values it has checked, so the request is changed on its way: the feeder's own
  // answer (400 invalid, field step_delay_us) has to land on the same field.
  await page.rewrite("/api/settings$", (body) => body.replace('"step_delay_us":1500', '"step_delay_us":100'));
  await page.type(delay, "1500");
  await page.click("button >> Save");
  has(await page.text(".field.is-error .help"), "The feeder can't use this value");
  eq(await page.text(".field.is-error label"), "Step delay (microseconds)");
  await page.stopRewriting();
  await page.type(delay, "1500");                               // typing clears the field's error
  ok(!(await page.exists(".field.is-error")), "the error goes away when the value is edited");
  eq((await sim.settings()).motor.step_delay_us, 1600, "nothing was saved");
  await w.shot("advanced-refused");

  w.step("Advanced: anti-jam fields and Save");
  ok(!(await page.exists(".field label >> Back off (degrees)")), "the anti-jam fields are hidden while it is off");
  await page.click('input[aria-label="Anti-jam wiggle"]');
  const back = await field(page, "Back off (degrees)"), each = await field(page, "Every (degrees of travel)");
  await page.type(back, "60");
  await page.type(each, "45");
  await page.click("button >> Save");
  has(await page.text(".field.is-error .help"), "Back off can't be more than the travel between wiggles");
  await page.type(each, "90");
  await page.click('input[aria-label="Reverse motor direction"]');
  await page.type(await field(page, "Pause between feeds (seconds)"), "10");
  await w.shot("advanced-antijam");
  await page.click("button >> Save");
  await page.waitFor(".snackbar >> Saved");
  eq((await sim.settings()).motor, { reverse: true, step_delay_us: 1500, antijam_on: true, antijam_back_deg: 60, antijam_every_deg: 90, cooldown_s: 10 }, "motor settings on the feeder");

  w.step("Restore defaults asks first");
  await page.click("a.list-item >> Advanced");
  await page.waitFor(".callout.warning >> For tinkering only");
  eq(await page.attr(await field(page, "Step delay (microseconds)"), "value"), "1500");
  await page.click("button >> Restore defaults");
  await page.waitFor(".dialog h2 >> Restore motor defaults?");
  has(await page.text(".dialog p"), "Direction, anti-jam wiggle, step delay and pause go back to the standard values.");
  await w.shot("restore-dialog");
  await page.click(".dialog button >> Keep my values");
  await page.waitFor(".dialog", { gone: true });
  eq((await sim.settings()).motor.step_delay_us, 1500, "Keep my values changes nothing");
  await page.click("button >> Restore defaults");
  await w.read();
  await page.click(".dialog button >> Restore defaults");
  await page.waitFor(".snackbar >> Defaults restored");
  eq(await page.attr(await field(page, "Step delay (microseconds)"), "value"), "1600");
  eq(await page.attr('input[aria-label="Reverse motor direction"]', "checked"), false);
  eq((await sim.settings()).motor, { reverse: false, step_delay_us: 1600, antijam_on: false, antijam_back_deg: 30, antijam_every_deg: 45, cooldown_s: 30 }, "motor defaults on the feeder");
  eq((await sim.settings()).portion_size, 12, "the portion size is kept");

  w.step("Reset WiFi asks first, then the feeder restarts into setup mode");
  await page.click('[aria-label="Back"]');
  await page.click("button.list-item >> Reset WiFi");
  await page.waitFor(".dialog h2 >> Reset WiFi?");
  has(await page.text(".dialog p"), "The feeder forgets " + WIFI + " and opens its own PetFeeder network so you can set it up again. You'll also choose a new PIN. Luna's schedule and log are kept.");
  await w.shot("reset-dialog");
  await page.click(".dialog button >> Keep WiFi");
  await page.waitFor(".dialog", { gone: true });
  eq((await sim.hello()).mode, "run");
  await page.click("button.list-item >> Reset WiFi");
  await w.read();
  await page.click(".dialog button >> Reset WiFi");
  await page.waitFor(".screen-error h2 >> The feeder is switching to setup mode");
  has(await page.text(".screen-error"), "it opens its own WiFi named PetFeeder-3F2A");
  has(await page.text(".screen-error"), "If the setup steps don't open by themselves, open http://192.168.4.1/ once your phone is on PetFeeder-3F2A.");
  await w.shot("restarting");
  // A feeder that is slow to restart still answers from the home network for a moment: played here by an
  // answer made up on the way, since the simulator restarts within a second.
  const before = await sim.hello();
  eq(before.mode, "run", "the feeder answers once more before it restarts");
  const slow = await page.fail("/api/hello$", "GET", before);
  eq(await sim.waitExit(), 75, "exit code of the simulator (hal.reboot)");
  eq(await page.evaluate(() => localStorage.getItem("petfeeder.token")), null, "the session is forgotten");

  w.step("a feeder that has not restarted yet, then one that is away: the page keeps saying what is going on");
  await until("a look that found the feeder still in run mode", () => slow.hits() >= 1, 8000);
  await page.waitFor(".screen-error h2 >> The feeder is switching to setup mode");
  ok(!(await page.exists("h1 >> Enter the PIN")), "an answer from before the restart does not lead to the PIN screen");
  await slow();
  await until("a look that found nothing", () => page.netErrors.some((e) => e.includes("/api/hello")), 8000);
  await page.waitFor(".screen-error h2 >> The feeder is switching to setup mode");
  lacks(await page.bodyText(), "Can't reach the feeder");
  lacks(await page.bodyText(), "your home WiFi");
  ok(!(await page.exists("button")), "no button that leads to an error screen");

  w.step("once the feeder answers in setup mode the wizard opens by itself, with the pet's name kept");
  await sim.start();
  const h = await sim.hello();
  eq([h.mode, h.pet, h.wifi_ssid], ["setup", "Luna", ""], "hello after the reset");
  await page.waitFor("h1 >> Connect the feeder to your WiFi", { timeout: 10000 });
  await page.waitFor("button.list-item >> " + WIFI);

  w.step("no network in reach: the empty state, then Scan again finds them");
  const nets = [{ ssid: WIFI, rssi: -48, secure: true }, { ssid: "Cafe Libre", rssi: -70, secure: false }];
  await sim.wifi({ networks: [] });
  await w.advance(11);                                          // the radio scans at most every 10 s
  await page.click("button >> Scan again");
  await page.waitFor(".empty h2 >> No WiFi found");
  has(await page.text(".empty p"), "The feeder only sees 2.4 GHz networks.");
  await w.shot("wizard-no-wifi");
  await sim.wifi({ networks: nets });
  await w.advance(11);
  await page.click("button >> Scan again");
  await page.waitFor("button.list-item >> Cafe Libre");

  w.step("a typed network name that is not there: the answers are kept for another try");
  await page.click("button >> My WiFi isn't listed");
  await page.click("button >> Next");
  has(await page.text(".field.is-error .help"), "Type the name of your WiFi");
  await page.type(await field(page, "WiFi name"), "Casa Nueva");
  await page.click("button >> Next");
  await page.waitFor("h1 >> Who is this feeder for?");
  eq(await page.attr(await field(page, "Pet's name"), "value"), "Luna", "the wizard is prefilled with the pet's name");
  await w.shot("wizard-after-reset");
  await page.click("button >> Next");
  await page.waitFor("h1 >> Choose a PIN");
  await page.type(".pin input", "1357");
  await page.waitFor("h1 >> Repeat the PIN");
  await page.type(".pin input", "1357");
  await page.click("button >> Finish setup");
  await page.waitFor("h1 >> Couldn't connect to Casa Nueva", { timeout: 12000 });
  has(await page.text(".callout.error"), "The signal is too weak here");
  has(await page.text(".lead"), "Your settings are saved, so you don't have to type them again.");
  await w.shot("wizard-out-of-reach");
  ok(!sim.saved().wifi.ssid, "nothing is saved after the failed attempt");

  w.step("an open network instead: no password step, straight to Connecting and Done");
  await page.click("button >> Choose another WiFi");
  await page.waitFor(".callout.error >> Couldn't connect to Casa Nueva");
  await page.click("button.list-item >> Cafe Libre");
  await page.waitFor("h1 >> Connecting to Cafe Libre");
  await page.waitFor("h1 >> Luna's feeder is ready", { timeout: 12000 });
  has(await page.text(".lead"), "It's now on Cafe Libre");
  await w.shot("wizard-done-again");
  const d = sim.saved();
  eq([d.wifi, d.pet, d.portion_size], [{ ssid: "Cafe Libre", password: "" }, "Luna", 12], "the new setup, with the old settings kept");
  eq((await sim.http("POST", "/api/unlock", { pin: "2468" }, null)).status, 401, "the PIN from before the reset is gone");
  sim.token = (await sim.ok("POST", "/api/unlock", { pin: "1357" }, 200, null)).token;
  eq((await sim.logRows()).length, 1, "the log is kept");
}
