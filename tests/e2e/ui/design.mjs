// design.mjs -- screenshots of the design file's phone frames, for a side-by-side look at the real UI.
//
//   node tests/e2e/ui/design.mjs [link ...]     # default: every design state a scenario passes through
//   node tests/e2e/ui/design.mjs home/home/missed=05-log/02-home-power-cut.png
//
// Writes tests/e2e/ui/out/design/<page>-<screen>-<state>.png (390 x 844, the same size as the scenario
// screenshots) and, when the paired scenario screenshot exists, out/compare/<same name>.png with the
// design on the left and the real page on the right. After a run with UI_METRICS=1 it also prints, per pair,
// the elements whose size, position, type or colour differ from the design (lib/metrics.mjs). design.html loads its icon font from a CDN, so this one needs the internet; it is a tool
// for the visual pass and not part of run.sh.
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { launchChrome } from "./lib/cdp.mjs";
import { METRICS, diff, metricsIgnore } from "./lib/metrics.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DESIGN = path.resolve(HERE, "../../../docs/design/design.html");
// design deep link -> the scenario screenshot that shows the same screen (after tests/e2e/ui/run.sh)
const PAIRS = {
  "home/home/normal": "04-schedule/13-home-scheduled-done.png", "home/home/feeding": "03-home/01-feeding.png",
  "schedule/list/loaded": "04-schedule/04-loaded.png", "schedule/list/sheet": "04-schedule/02-sheet-add.png",
  "log/log/loaded": "05-log/03-three-days.png", "settings/main/loaded": "06-settings/01-settings.png",
  "settings/portion/idle": "06-settings/02-portion.png", "setup/wifi/list": "01-setup/01-wifi-list.png",
  "setup/pin/enter": "01-setup/06-pin.png", "access/pin/empty": "02-pin/01-pin-empty.png", "setup/done/done": "01-setup/08-done.png",
  // the other states the scenarios pass through
  "home/home/done": "03-home/02-fed-cooldown.png", "home/home/stopped": "03-home/03-stopped-early.png",
  "home/home/scheduled": "04-schedule/12-home-scheduled-feeding.png", "home/home/none": "04-schedule/11-home-next.png",
  "home/home/sched-off": "04-schedule/10-home-schedule-off.png", "home/home/power-cut": "05-log/02-home-power-cut.png",
  "home/home/unreachable": "07-unreachable/01-home-unreachable.png", "schedule/list/empty": "04-schedule/01-empty.png",
  "schedule/list/off": "04-schedule/09-off.png", "schedule/list/edit": "04-schedule/05-sheet-edit.png",
  "schedule/list/deleted": "04-schedule/06-removed-undo.png", "log/log/empty": "05-log/01-empty.png",
  "settings/portion/testing": "06-settings/03-portion-testing.png", "settings/portion/tested": "06-settings/04-portion-tested.png",
  "settings/pet/pristine": "06-settings/05-pet.png", "settings/pin/wrong": "06-settings/07-pin-wrong-current.png",
  "settings/advanced/loaded": "06-settings/08-advanced.png", "settings/advanced/restore": "06-settings/11-restore-dialog.png",
  "settings/main/reset": "06-settings/12-reset-dialog.png", "shell/restart/restarting": "06-settings/13-restarting.png",
  "setup/wifi/none": "06-settings/14-wizard-no-wifi.png", "setup/connecting/out-of-reach": "06-settings/16-wizard-out-of-reach.png",
  "setup/wifi/short": "01-setup/02-password-too-short.png", "setup/wifi/wrong": "01-setup/05-wrong-password.png",
  "setup/pet/pristine": "01-setup/03-pet.png", "setup/pin/mismatch": "01-setup/07-pin-mismatch.png",
  "setup/connecting/connecting": "01-setup/04-connecting.png", "setup/fallback/lost": "13-feed-by-hand/01-fallback.png",
  "access/pin/wrong": "02-pin/02-pin-wrong.png", "access/pin/locked": "02-pin/03-pin-locked.png", "access/pin/forgot": "02-pin/06-forgot.png",
  // states added with the second review round
  "setup/fallback/paused": "12-power-cut/01-fallback-clock-lost.png", "setup/fallback/clock-pin": "12-power-cut/02-fallback-clock-pin.png",
  "setup/done/back": "12-power-cut/04-back-by-itself.png", "home/home/skipped": "11-skipped/02-home-skipped.png", "log/log/skipped": "11-skipped/03-log-skipped.png",
  "access/pin/locked-again": "02-pin/04-pin-locked-again.png", "settings/portion/tested-elsewhere": "10-feed-edges/02-portion-tested-elsewhere.png",
  "schedule/list/changed-elsewhere": "04-schedule/07-changed-elsewhere.png", "schedule/list/save-failed": "04-schedule/08-not-saved.png",
  // "Feed by hand" on the feeder's own network (scenarios 13 and 08). The can't connect screen with its three
  // actions is setup/fallback/lost above when feeds are scheduled, setup/fallback/no-schedule when none is.
  "setup/fallback/no-schedule": "08-fallback/01-fallback.png", "setup/fallback/unreachable": "08-fallback/02-fallback-unreachable.png",
  "setup/fallback/feed-pin": "13-feed-by-hand/02-pin.png", "home/direct/opened": "13-feed-by-hand/03-direct-home.png",
  "home/direct/fed": "13-feed-by-hand/04-direct-fed.png", "home/direct/feeding": "13-feed-by-hand/05-direct-feeding.png",
  "home/direct/wifi-back": "13-feed-by-hand/06-direct-link-back-feeding.png", "setup/done/after-feed": "13-feed-by-hand/07-done-after-feed.png",
  // short phones: these two design states are drawn in a 320 x 568 frame, like the screenshots
  "home/home/short": "09-small-phone/02-home.png", "home/direct/short": "15-feed-by-hand-small/03-direct-home.png",
};
const args = process.argv.slice(2).map((l) => l.replace(/^#/, ""));
// "link=scenario/shot.png" pairs another screenshot with a design state
args.forEach((a, i) => { const k = a.indexOf("="); if (k > 0) { PAIRS[a.slice(0, k)] = a.slice(k + 1); args[i] = a.slice(0, k); } });
const links = args.length ? args : Object.keys(PAIRS);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await launchChrome({ width: 1400, height: 1000 });
try {
  const page = await browser.newPage({ width: 1400, height: 1000, mobile: false, scale: Number(process.env.UI_SCALE || 1) });
  for (const link of links) {
    // A fresh load per link: the viewer then shows exactly this state, with its overlays as designed.
    await page.goto("about:blank");
    await page.goto(pathToFileURL(DESIGN).href + "#" + link);
    await page.waitFor(".v-frame");
    for (let i = 0; i < 100 && !(await page.evaluate(() => !!window.lucide && !document.querySelector("i[data-lucide]"))); i++) await sleep(50);
    const [pg, screen, state] = link.split("/");
    const clip = await page.evaluate((pg, screen, state) => {
      const s = document.querySelector('.v-page[data-page="' + pg + '"] .v-screen[data-screen="' + screen + '"]');
      const frame = s && s.querySelector(".v-frame"), st = frame && frame.querySelector('.v-state[data-state="' + state + '"]');
      if (!st || st.hidden) return null;
      // The viewer's own sticky toolbar would lie over the top of the frame.
      document.querySelectorAll(".v-toolbar").forEach((n) => { n.style.visibility = "hidden"; });
      frame.style.border = "0";
      frame.style.borderRadius = "0";
      frame.scrollIntoView({ block: "start" });
      const b = frame.getBoundingClientRect();
      return { x: b.left + scrollX, y: b.top + scrollY, width: b.width, height: b.height };
    }, pg, screen, state);
    if (!clip) { console.log("not found: #" + link); process.exitCode = 1; continue; }
    const file = await page.screenshot(path.join(HERE, "out", "design", link.replace(/\//g, "-") + ".png"), { clip });
    console.log(path.relative(process.cwd(), file));
    const shot = PAIRS[link] && path.join(HERE, "out", PAIRS[link]);
    // With the numbers of a UI_METRICS=1 run next to the screenshot: what differs in size, position and type.
    const nums = shot && shot.replace(/\.png$/, ".json");
    if (nums && existsSync(nums)) {
      const sel = '.v-page[data-page="' + pg + '"] .v-screen[data-screen="' + screen + '"] .v-state[data-state="' + state + '"]';
      const d = diff(await page.evaluate(METRICS, sel, metricsIgnore), JSON.parse(readFileSync(nums, "utf8")));
      console.log("  " + d.matched + " elements compared (design " + d.design + ", page " + d.app + ")" + d.lines.map((l) => "\n    " + l).join("") +
        (d.missing.length ? "\n    only in the design: " + d.missing.join(", ") : "") + (d.extra.length ? "\n    only in the page: " + d.extra.join(", ") : ""));
    }
    // Design on the left, the real page on the right, in one picture.
    if (shot && existsSync(shot)) {
      const img = (f) => '<img src="' + pathToFileURL(f).href + '" style="width:390px;display:block">';
      const html = path.join(HERE, "out", "compare", "pair.html");
      mkdirSync(path.dirname(html), { recursive: true });
      writeFileSync(html, '<body style="margin:0;display:flex;gap:10px;align-items:flex-start;background:#444">' + img(file) + img(shot) + "</body>");
      await page.goto(pathToFileURL(html).href);
      await page.evaluate(() => Promise.all(Array.from(document.images).map((i) => i.decode())));
      const h = await page.evaluate(() => document.body.scrollHeight);
      await page.screenshot(path.join(HERE, "out", "compare", link.replace(/\//g, "-") + ".png"), { clip: { x: 0, y: 0, width: 790, height: h } });
      rmSync(html);
    }
  }
} finally {
  await browser.close();
}
