// run.mjs -- UI end-to-end tests: the built web UI in headless Chrome against the real firmware in the simulator.
//
//   node tests/e2e/ui/run.mjs [filter]      # filter = part of a scenario's file name, e.g. "schedule"
//   UI_VERBOSE=1 ...                         # print every step
//   UI_SCALE=2 ...                           # sharper screenshots
//
// No dependencies: Chrome is driven over the DevTools Protocol with Node's own WebSocket (lib/cdp.mjs).
// Each scenario gets a simulator of its own (ports 18400-18499, fresh data dir) and a 390 x 844 page whose
// clock is moved together with the feeder's. Screenshots go to tests/e2e/ui/out/<scenario>/.
// page.hold() and page.fail() (lib/cdp.mjs) hold back, lose or refuse single requests for the race cases.
// A scenario fails on a failed check, on any JavaScript error in the page, and on a crash in the simulator log.
import { readdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { launchChrome } from "./lib/cdp.mjs";
import { World } from "./lib/kit.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT = path.join(HERE, "out");
const filter = process.argv[2] || "";
const LIMIT_S = Number(process.env.UI_TIMEOUT || 120);

const files = readdirSync(path.join(HERE, "scenarios")).filter((f) => /^\d\d-.*\.mjs$/.test(f)).sort();
const picked = files.filter((f) => f.includes(filter));
if (!picked.length) {
  console.log("no scenario matches " + JSON.stringify(filter));
  process.exit(2);
}

const started = Date.now();
const browser = await launchChrome();
let failed = 0;
try {
  for (const file of picked) {
    const name = file.replace(/\.mjs$/, "");
    const mod = await import(pathToFileURL(path.join(HERE, "scenarios", file)).href);
    const outDir = path.join(OUT, name);
    rmSync(outDir, { recursive: true, force: true });
    // Two ports per scenario file, by its number: 01 -> 18402, 02 -> 18404, ...
    const world = new World(browser, 18400 + 2 * Number(name.slice(0, 2)), name, outDir, mod.options);
    const t = Date.now();
    try {
      // A scenario takes 5 to 20 s; one that hangs must not hold up the rest.
      let timer;
      await Promise.race([mod.default(world), new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("the scenario did not finish within " + LIMIT_S + " s")), LIMIT_S * 1000); })]).finally(() => clearTimeout(timer));
      await world.finish();
      console.log("ok    " + name + "  (" + ((Date.now() - t) / 1000).toFixed(1) + " s)");
    } catch (e) {
      failed++;
      await world.failShot();
      const simFail = await world.abort();
      console.log("FAIL  " + name + "  (" + ((Date.now() - t) / 1000).toFixed(1) + " s)");
      console.log("      " + (e && e.message ? e.message : e));
      if (e && e.stack && process.env.UI_VERBOSE) console.log(e.stack.split("\n").filter((l) => /^\s+at /.test(l)).slice(0, 4).join("\n"));
      world.steps.slice(-4).forEach((s) => console.log("      step: " + s));
      world.pages.forEach((p) => p.errors.forEach((x) => console.log("      page error: " + x)));
      if (simFail) console.log("      " + simFail.replace(/\n/g, "\n      "));
    }
  }
} finally {
  await browser.close();
}
console.log("ran " + picked.length + " scenarios, failed " + failed + " (" + Math.round((Date.now() - started) / 1000) + " s), screenshots in " + path.relative(process.cwd(), OUT));
process.exit(failed ? 1 : 0);
