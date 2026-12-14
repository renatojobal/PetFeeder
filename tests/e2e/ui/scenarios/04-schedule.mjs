// 4. Schedule: add, duplicate, edit, remove + Undo, the master switch, and a feed that fires on the feeder's clock.
// In between, the races: answers that arrive while the sheet is open, answers that get lost, changes from another phone.
import { PET, eq, ok, has, until, sleep } from "../lib/kit.mjs";

export const options = { speed: 4 };       // a scheduled feed of 2 portions lasts about 5 s, long enough to see it

async function feeds(sim) { return (await sim.get("/api/schedule")).feeds.map((f) => [f.t, f.p, f.on]); }
const put = (sim, list) => sim.ok("PUT", "/api/schedule", { on: true, feeds: list.map(([t, p]) => ({ t, p, on: true })) });
// Where the focus is: the data-f mark of a control, or tag and text.
const focus = (page) => page.evaluate(() => { const a = document.activeElement; return a.getAttribute("data-f") || a.tagName + " " + a.textContent; });
// Opens the Schedule tab again and taps a row while the list's answer is held back, then lets the answer in:
// the sheet is open on a row of the old list, and the list under it has just been replaced.
async function openStale(w, page, row) {
  const release = await page.hold("/api/schedule$");
  await w.tab("Schedule");                                     // the rows of the last visit are shown at once
  await page.click(".rowbtn >> " + row);
  await page.waitFor(".sheet h2 >> Edit feed time");
  await until("the list's answer to be waiting", () => release.held() > 0);
  await release(true);
  await sleep(200);
}

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();
  await w.unlock();

  w.step("empty schedule");
  await w.tab("Schedule");
  await page.waitFor(".empty h2 >> No feed times yet");
  eq(await focus(page), "H1 Schedule", "a tab change puts the focus on the new screen's heading");
  has(await page.text(".empty p"), "Add the times " + PET + " should eat");
  await w.shot("empty");

  w.step("add 8:10 AM with 2 portions");
  await page.click(".empty button >> Add a feed time");
  await page.waitFor(".sheet h2 >> Add a feed time");
  eq(await page.attr('.sheet input[type="time"]', "value"), "09:00", "a new feed starts at the next full hour");
  eq(await page.text(".sheet .stepper .val"), "1");
  await page.setValue('.sheet input[type="time"]', "08:10");
  await page.click('.sheet [aria-label="One portion more"]');
  await w.shot("sheet-add");
  await page.click(".sheet button >> Save");
  await page.waitFor(".sheet", { gone: true });
  await page.waitFor(".rowbtn >> 8:10 AM");
  has(await page.text(".rowbtn >> 8:10 AM"), "2 portions · every day");
  has(await page.text(".sec"), "1 of 6 feed times");
  has(await page.text(".group >> Feed on schedule"), "1 feed, 2 portions a day");
  eq(await feeds(sim), [[490, 2, true]], "schedule on the feeder");

  w.step("the same time again is refused on the Time field");
  await page.click("button >> Add a feed time");
  await page.waitFor(".sheet h2 >> Add a feed time");
  await page.setValue('.sheet input[type="time"]', "08:10");
  await page.click(".sheet button >> Save");
  has(await page.text(".sheet .field.is-error .help"), "There's already a feed at 8:10 AM. Pick another time.");
  await w.shot("sheet-duplicate");
  await page.setValue('.sheet input[type="time"]', "18:30");
  await page.click(".sheet button >> Save");
  await page.waitFor(".rowbtn >> 6:30 PM");
  has(await page.text(".sec"), "2 of 6 feed times");
  has(await page.text(".group >> Feed on schedule"), "2 feeds, 3 portions a day");
  await w.shot("loaded");

  w.step("edit 6:30 PM into 7:00 PM with 3 portions");
  await page.click(".rowbtn >> 6:30 PM");
  await page.waitFor(".sheet h2 >> Edit feed time");
  eq(await page.attr('.sheet input[type="time"]', "value"), "18:30");
  await page.setValue('.sheet input[type="time"]', "19:00");
  await page.click('.sheet [aria-label="One portion more"]');
  await page.click('.sheet [aria-label="One portion more"]');
  await w.shot("sheet-edit");
  await page.click(".sheet button >> Save");
  await page.waitFor(".rowbtn >> 7:00 PM");
  has(await page.text(".rowbtn >> 7:00 PM"), "3 portions · every day");
  ok(!(await page.exists(".rowbtn >> 6:30 PM")), "the old time is gone");
  eq(await feeds(sim), [[490, 2, true], [1140, 3, true]], "after the edit");
  eq(await focus(page), "row1140", "after Save the focus is on the row of the edited feed, under its new time");

  w.step("remove it, then Undo");
  await page.click(".rowbtn >> 7:00 PM");
  await page.click(".sheet button >> Remove this feed time");
  await page.waitFor(".snackbar >> 7:00 PM feed removed");
  await page.waitFor(".rowbtn >> 7:00 PM", { gone: true });
  eq(await feeds(sim), [[490, 2, true]], "after the removal");
  eq(await focus(page), "add", "after Remove the focus is on 'Add a feed time'");
  await w.shot("removed-undo");
  await page.click(".snackbar button >> Undo");
  await page.waitFor(".rowbtn >> 7:00 PM");
  await until("the feed to be back on the feeder", async () => (await feeds(sim)).length === 2);
  eq(await feeds(sim), [[490, 2, true], [1140, 3, true]], "after Undo");

  w.step("a row tapped while the list is still loading: Remove takes away that feed, not nothing");
  await w.tab("Home");
  await openStale(w, page, "8:10 AM");
  await page.click(".sheet button >> Remove this feed time");
  await page.waitFor(".snackbar >> 8:10 AM feed removed");
  await page.waitFor(".rowbtn >> 8:10 AM", { gone: true });
  await until("the feed to be gone on the feeder", async () => (await feeds(sim)).length === 1);
  eq(await feeds(sim), [[1140, 3, true]], "8:10 AM was removed on the feeder, as the message says");
  await page.click(".snackbar button >> Undo");
  await page.waitFor(".rowbtn >> 8:10 AM");
  await until("the feed to be back on the feeder", async () => (await feeds(sim)).length === 2);

  w.step("another phone removed an earlier feed meanwhile: Save changes the feed that was opened, not its neighbour");
  await put(sim, [[420, 1], [490, 2], [1140, 3]]);
  await w.tab("Home");
  await w.tab("Schedule");
  await page.waitFor(".rowbtn >> 7:00 AM");                    // this phone has seen three feed times
  await w.tab("Home");
  await put(sim, [[490, 2], [1140, 3]]);                       // the other phone removes 7:00 AM
  await openStale(w, page, "8:10 AM");
  await page.setValue('.sheet input[type="time"]', "09:00");
  await page.click(".sheet button >> Save");
  await page.waitFor(".sheet", { gone: true });
  await page.waitFor(".rowbtn >> 9:00 AM");
  eq(await feeds(sim), [[540, 2, true], [1140, 3, true]], "8:10 AM became 9:00 AM and 7:00 PM is untouched");
  eq(await focus(page), "row540", "the focus is on the 9:00 AM row");

  w.step("the feed was removed on another phone while its sheet was open: Save writes nothing and says so");
  await w.tab("Home");
  await put(sim, [[1140, 3]]);                                 // the other phone removes 9:00 AM
  await openStale(w, page, "9:00 AM");
  await page.setValue('.sheet input[type="time"]', "10:00");
  await page.click(".sheet button >> Save");
  await page.waitFor(".snackbar >> This feed time has changed. Check the list and try again.");
  await page.waitFor(".sheet", { gone: true });
  await page.waitFor(".rowbtn >> 9:00 AM", { gone: true });
  await sleep(200);
  eq(await feeds(sim), [[1140, 3, true]], "nothing was written over the feed that is left");
  eq(await page.count(".rowbtn"), 1, "the list shows what the feeder has");
  await w.shot("changed-elsewhere");
  await put(sim, [[490, 2], [1140, 3]]);                       // back to the two feeds of this story
  await w.tab("Home");
  await w.tab("Schedule");
  await page.waitFor(".rowbtn >> 8:10 AM");

  w.step("Save while the list is still loading: the list's late answer must not put the old time back");
  await w.tab("Home");
  const late = await page.hold("/api/schedule$", "GET");
  await w.tab("Schedule");
  await page.click(".rowbtn >> 8:10 AM");
  await page.setValue('.sheet input[type="time"]', "08:20");
  await page.click(".sheet button >> Save");
  await page.waitFor(".rowbtn >> 8:20 AM");
  await until("the list's answer to be waiting", () => late.held() > 0);
  await late(true);                                            // it was asked for before the save: it still says 8:10
  await sleep(200);
  eq([await page.exists(".rowbtn >> 8:20 AM"), await page.exists(".rowbtn >> 8:10 AM")], [true, false], "the saved time stays on screen");
  eq(await feeds(sim), [[500, 2, true], [1140, 3, true]], "and it is what the feeder has");
  await page.click(".rowbtn >> 8:20 AM");
  await page.setValue('.sheet input[type="time"]', "08:10");
  await page.click(".sheet button >> Save");
  await page.waitFor(".rowbtn >> 8:10 AM");
  await until("8:10 AM to be back on the feeder", async () => (await feeds(sim))[0][0] === 490);

  w.step("switches flipped faster than the feeder answers: a late answer must not bring one back");
  const release = await page.hold("/api/schedule$");
  const on810 = () => page.attr('input[aria-label="8:10 AM feed on"]', "checked");
  await page.click('input[aria-label="7:00 PM feed on"]');
  await until("7:00 PM off on the feeder", async () => (await feeds(sim))[1][2] === false);
  await page.click('input[aria-label="8:10 AM feed on"]');
  await until("8:10 AM off on the feeder", async () => (await feeds(sim))[0][2] === false);
  await page.waitFor(".group >> No feed time is switched on");
  await release();                                             // the answer to the first change arrives only now
  await sleep(150);
  eq(await on810(), false, "8:10 AM stays off on screen when the older answer arrives");
  await page.click('input[aria-label="8:10 AM feed on"]');      // the next tap must build on what the screen shows
  await until("8:10 AM on again on the feeder", async () => (await feeds(sim))[0][2] === true);
  await release(true);
  await page.waitFor(".group >> 1 feed, 2 portions a day");
  await sleep(300);
  eq([await on810(), await page.attr('input[aria-label="7:00 PM feed on"]', "checked")], [true, false], "the switches after all answers are in");
  eq(await feeds(sim), [[490, 2, true], [1140, 3, false]], "no change was lost: 8:10 AM on, 7:00 PM off");

  w.step("the answer to a change gets lost: the page asks the feeder what it has, and it has the change");
  const master = () => page.attr('input[aria-label="Feed on schedule"]', "checked");
  const held = await page.hold("/api/schedule$", "PUT");
  await page.click('input[aria-label="Feed on schedule"]');     // off
  await until("the change to be on the feeder", async () => (await sim.get("/api/schedule")).on === false);
  await until("its answer to be waiting", () => held.held() > 0);
  await held.lose();
  await held(true);
  await sleep(400);
  await page.waitFor(".group >> Off. " + PET + " is only fed when you tap Feed now.");
  eq(await master(), false, "the switch shows what the feeder has: off");
  ok(!(await page.exists(".snackbar")), "no error message for a change that was saved");

  w.step("a change never reaches the feeder: the page says so, and Try again keeps what was changed since");
  const stop = await page.fail("/api/schedule$", "PUT");
  await page.click('input[aria-label="Feed on schedule"]');     // on again, but this one does not get through
  await page.waitFor(".snackbar >> Couldn't save the change. The feeder didn't answer.");
  await page.waitFor(".group >> Off. " + PET + " is only fed when you tap Feed now.");
  eq([await master(), (await sim.get("/api/schedule")).on], [false, false], "the switch is back to what the feeder has");
  await w.shot("not-saved");
  await stop();
  await page.click('input[aria-label="7:00 PM feed on"]');      // another change goes through meanwhile
  await until("7:00 PM on on the feeder", async () => (await feeds(sim))[1][2] === true);
  await page.click(".snackbar button >> Try again");
  await until("the schedule to be on on the feeder", async () => (await sim.get("/api/schedule")).on === true);
  await page.waitFor(".group >> 2 feeds, 5 portions a day");
  eq(await feeds(sim), [[490, 2, true], [1140, 3, true]], "Try again did not take back the 7:00 PM change");
  await page.click('input[aria-label="7:00 PM feed on"]');      // and off again, as the story goes on
  await page.waitFor(".group >> 1 feed, 2 portions a day");
  await until("7:00 PM off on the feeder", async () => (await feeds(sim))[1][2] === false);

  w.step("master switch off: Home says so");
  await page.click('input[aria-label="Feed on schedule"]');
  await page.waitFor(".group >> Off. " + PET + " is only fed when you tap Feed now.");
  eq((await sim.get("/api/schedule")).on, false, "schedule.on");
  await w.shot("off");
  await w.tab("Home");
  await page.waitFor(".today >> The schedule is off, so " + PET + " is only fed when you tap Feed now.");
  ok(!(await page.exists(".today .list-item")), "no upcoming rows while the schedule is off");
  await w.shot("home-schedule-off");
  await page.click(".today a >> Open schedule");
  await page.waitFor(".topbar h1 >> Schedule");

  w.step("back on: Home shows the next feed");
  await page.click('input[aria-label="Feed on schedule"]');
  await page.waitFor(".group >> 1 feed, 2 portions a day");
  await w.tab("Home");
  await page.waitFor(".today .list-item >> 8:10 AM");
  has(await page.text(".today .list-item >> 8:10 AM"), "2 portions");
  has(await page.text(".today .list-item >> 8:10 AM"), "Next");
  has(await page.text(".hero .sub"), "First feed at 8:10 AM");
  eq(await page.count(".today .list-item"), 1, "the feed that is switched off is not listed");
  await w.shot("home-next");

  w.step("the feeder's clock reaches 8:10 and it feeds by itself");
  const st = await sim.state();
  const wait = 490 * 60 - (st.now + st.off * 60) % 86400;
  ok(wait > 60 && wait < 600, "8:10 is still ahead (" + wait + " s)");
  await w.advance(wait - 2);
  await page.waitFor(".feedstatus >> 8:10 AM feed · 2 portions", { timeout: 10000 });
  await page.waitFor("button >> Stop");
  has(await page.text(".today"), "Scheduled · feeding now");
  await w.shot("home-scheduled-feeding");
  await page.waitFor(".snackbar >> " + PET + " got 2 portions", { timeout: 12000 });
  await page.waitFor("h1 >> " + PET + " was fed once today");
  const row = await page.text(".today .list-item >> 8:10 AM");
  has(row, "2 portions");
  has(row, "Scheduled");
  ok(!row.includes("Next") && !row.includes("feeding now"), "the row is a finished feed: " + row);
  has(await page.text(".hero .sub"), "2 portions so far · last at 8:10 AM");
  await w.shot("home-scheduled-done");
  const rows = await sim.logRows();
  eq(rows.map((r) => [r.req, r.x10, r.src, r.st]), [[2, 20, 1, 0]], "the log has one scheduled feed");
  eq((rows[0].ts + rows[0].off * 60) % 86400, 490 * 60, "filed under 8:10, its scheduled time");
  eq(await sim.motor(), { fwd: 0, back: 2 * 8192, released: true }, "motor after the scheduled feed");
}
