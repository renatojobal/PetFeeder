// kit.mjs -- what every scenario gets: its own simulator, a phone-sized page, a shared clock and a few checks.
import { writeFileSync } from "node:fs";
import path from "node:path";
import { METRICS, metricsIgnore } from "./metrics.mjs";
import { Sim, until } from "./sim.mjs";

export { until };
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// 2027-06-09 08:00:00 in the feeder's zone, a Wednesday. The feeder and the page ("the phone") both live at
// this test time, so dates and times on screen are the same on every run.
export const T0 = 1812546000;
export const TZ = "America/Guayaquil", OFF = -300;
export const WIFI = "PERIQUITO", WIFI_PW = "periquito2024", PIN = "4821", PET = "Milo";
// The page ignores taps on a button that came up under the finger less than 0.6 s ago (fresh() in app.js: the
// confirming button of a dialog, Back on a PIN screen, Stop where the page's own Feed button just was). A
// person reads such a button first; a scenario that presses one waits this long (w.read()).
export const TAP_MS = 700;

export function ok(cond, what) {
  if (!cond) throw new Error("expected " + what);
}
// JSON with the keys of every object in order, so two equal objects give the same text.
function canon(v) {
  return JSON.stringify(v, (k, x) => x && typeof x === "object" && !Array.isArray(x) ? Object.fromEntries(Object.keys(x).sort().map((n) => [n, x[n]])) : x);
}
export function eq(actual, expected, what) {
  const a = canon(actual), e = canon(expected);
  if (a !== e) throw new Error((what || "value") + ": expected " + e + ", got " + a);
}
export function has(text, part, what) {
  if (!String(text).includes(part)) throw new Error((what || "text") + ": expected to contain " + JSON.stringify(part) + ", got " + JSON.stringify(String(text).slice(0, 400)));
}
export function lacks(text, part, what) {
  if (String(text).includes(part)) throw new Error((what || "text") + ": must not contain " + JSON.stringify(part));
}

export class World {
  constructor(browser, port, name, outDir, opts) {
    this.browser = browser;
    this.name = name;
    this.outDir = outDir;
    this.sim = new Sim(port, opts);
    this.pages = [];
    this.steps = [];
    this.verbose = !!process.env.UI_VERBOSE;
  }
  // A line in the scenario's story; the last ones are printed when it fails.
  step(text) {
    this.steps.push(text);
    if (this.verbose) console.log("      . " + text);
  }
  // A new phone: its own browser context (storage) and a clock that agrees with the feeder's.
  async openPage(opts = {}) {
    const page = await this.browser.newPage(Object.assign({ outDir: this.outDir, scale: Number(process.env.UI_SCALE || 1) }, opts));
    let now = T0;
    try { const s = await this.sim.http("GET", "/api/state", undefined, this.sim.token, 0); if (s.status === 200 && s.data.clock_ok) now = s.data.now; } catch (e) {}
    await page.setClock(now);
    this.pages.push(page);
    if (!this.page) this.page = page;
    return page;
  }
  // Time passes for the feeder and for every phone.
  async advance(seconds) {
    await this.sim.advance(seconds);
    for (const p of this.pages) if (!p.closed) await p.shiftClock(seconds);
  }
  // A screenshot of the first page; with UI_METRICS=1 also the numbers design.mjs compares with the design file.
  async shot(name, opts) {
    // No screen may be wider than the phone.
    const wide = await this.page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (wide > 0) throw new Error("the page scrolls sideways by " + wide + " px at " + JSON.stringify(name));
    const file = await this.page.screenshot(name, opts);
    if (process.env.UI_METRICS) writeFileSync(file.replace(/\.png$/, ".json"), JSON.stringify(await this.page.evaluate(METRICS, "body", metricsIgnore)));
    return file;
  }

  // First power-on and the wizard, done over the API: the feeder ends up on the home WiFi with a PIN,
  // and this.sim.token is a session of the test itself (not the page's).
  async provision(setup = {}) {
    const sim = this.sim;
    await sim.start("--reset-cause", "power", "--rtc-lost");
    await sim.ok("POST", "/api/setup", Object.assign({ ssid: WIFI, password: WIFI_PW, pet: PET, tz: TZ, tz_offset_min: OFF, pin: PIN, now: T0 }, setup), 202, null);
    await sim.advance(2);                       // the attempt starts 1 s after the 202
    await until("run mode", async () => (await sim.hello()).mode === "run");
    await sim.wifi({ via_ap: false });          // from here on every client is a phone on the home WiFi
    sim.token = (await sim.ok("POST", "/api/unlock", { pin: PIN }, 200, null)).token;
    // The scheduler starts counting at its first tick with a known clock (alive.bin appears then);
    // moving time before that would move its starting point too.
    await until("the scheduler", () => sim.hasFile("alive.bin"));
  }
  // Opens the app on a page and types the PIN; ends on Home.
  async unlock(page = this.page, pin = PIN) {
    await page.goto(this.sim.origin + "/");
    await page.waitFor("h1 >> Enter the PIN");
    await page.type(".pin input", pin);
    await page.waitFor(".bottom-nav");
  }
  // The time a person takes to read a button that has just appeared (see TAP_MS).
  read() { return sleep(TAP_MS); }
  async tab(name, page = this.page) {
    await page.click(".bottom-nav a >> " + name);
    await page.waitFor('.bottom-nav a[aria-current="page"] >> ' + name);
  }
  async finish() {
    const errors = [];
    this.pages.forEach((p, i) => p.errors.forEach((e) => errors.push("page " + (i + 1) + ": " + e)));
    for (const p of this.pages) await p.close().catch(() => {});
    await this.sim.dispose();
    if (errors.length) throw new Error("JavaScript errors:\n      " + errors.join("\n      "));
  }
  async abort() {
    for (const p of this.pages) await p.close().catch(() => {});
    try { await this.sim.dispose(); } catch (e) { return e.message; }
    return "";
  }
  failShot() { return this.page ? this.page.screenshot(path.join(this.outDir, "FAILED.png")).catch(() => null) : null; }
}
