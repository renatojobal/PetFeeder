// 2. The PIN screen: tries left, the lock that grows with every further wrong PIN, unlocking, and the token
// that survives a reload.
import { PIN, PET, eq, ok, has, lacks, until } from "../lib/kit.mjs";

export default async function (w) {
  const sim = w.sim;
  await w.provision();
  const page = await w.openPage();

  w.step("the PIN screen");
  await page.goto(sim.origin + "/");
  await page.waitFor("h1 >> Enter the PIN");
  has(await page.text(".lead"), "To feed " + PET + " from this phone. You only do this once.");
  has(await page.text(".pin-msg"), "Use the number keys");
  await w.shot("pin-empty");

  w.step("wrong PINs count down");
  for (const left of [4, 3, 2, 1]) {
    await page.type(".pin input", "0000");
    await page.waitFor(".pin-msg.err >> That PIN isn't right. " + left + (left === 1 ? " try" : " tries") + " left.");
    eq(await page.attr(".pin input", "value"), "", "the cells are emptied after a wrong PIN");
    if (left === 4) await w.shot("pin-wrong");
  }

  w.step("the fifth one locks the PIN for a minute");
  await page.type(".pin input", "0000");
  await page.waitFor(".callout.warning >> Too many wrong tries");
  // No feed time exists yet, so the note says nothing about a schedule (it used to say "keeps running").
  eq(await page.text(".callout.warning"), "Too many wrong tries The PIN is locked. Each new lock lasts longer than the last.");
  lacks(await page.bodyText(), "one minute", "the screen names no fixed time (the feeder decides how long)");
  const msg = await page.text(".pin-msg");
  ok(/^You can try again in 0:5\d$|^You can try again in 1:00$/.test(msg), "a countdown, got " + JSON.stringify(msg));
  eq(await page.attr(".pin input", "disabled"), true, "the PIN input is off while locked");
  const lock = (await sim.hello()).lock_s;
  ok(lock > 50 && lock <= 60, "the feeder is locked too (" + lock + " s)");
  await w.shot("pin-locked");

  w.step("a reload keeps the lock on screen; with a feed time on the feeder the note says the schedule keeps running");
  await sim.ok("PUT", "/api/schedule", { on: true, feeds: [{ t: 750, p: 2, on: true }] });
  await page.reload();
  await page.waitFor(".callout.warning >> Too many wrong tries");
  has(await page.text(".callout.warning"), "The PIN is locked. Each new lock lasts longer than the last. " + PET + "'s schedule keeps running.");
  has(await page.text(".pin-msg"), "You can try again in ");

  w.step("the countdown runs");
  await w.advance(30);
  await page.waitFor(".pin-msg >> You can try again in 0:2");

  w.step("after the minute one more wrong PIN locks again, for two minutes this time");
  await w.advance(31);
  await page.waitFor(".pin-msg >> Use the number keys");
  ok(!(await page.exists(".callout.warning")), "the lock notice is gone");
  await page.type(".pin input", "0000");
  await page.waitFor(".callout.warning >> Too many wrong tries");
  const msg2 = await page.text(".pin-msg");
  ok(/^You can try again in 1:5\d$|^You can try again in 2:00$/.test(msg2), "a two-minute countdown, got " + JSON.stringify(msg2));
  const lock2 = (await sim.hello()).lock_s;
  ok(lock2 > 110 && lock2 <= 120, "the feeder's second lock lasts two minutes (" + lock2 + " s)");
  eq(await page.attr(".pin input", "disabled"), true, "the PIN input is off again");
  await w.shot("pin-locked-again");
  await w.advance(61);
  await page.waitFor(".pin-msg >> You can try again in 0:5");          // still locked after what the first lock lasted
  eq(await page.attr(".pin input", "disabled"), true, "still locked after one minute");

  w.step("after the two minutes the right PIN opens Home");
  await w.advance(60);
  await page.waitFor(".pin-msg >> Use the number keys");
  ok(!(await page.exists(".callout.warning")), "the lock notice is gone");
  await page.type(".pin input", PIN);
  await page.waitFor(".bottom-nav");
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  const token = await page.evaluate(() => localStorage.getItem("petfeeder.token"));
  ok(/^[0-9a-f]{32}$/.test(token), "a session token in localStorage, got " + token);
  ok(sim.saved().sessions.includes(token), "the token is one of the feeder's sessions");
  await w.shot("home-unlocked");

  w.step("a reload stays unlocked");
  await page.reload();
  await page.waitFor("h1 >> " + PET + " hasn't eaten yet today");
  ok(!(await page.exists("h1 >> Enter the PIN")), "no PIN screen after the reload");
  eq(await page.evaluate(() => localStorage.getItem("petfeeder.token")), token, "the same token");

  w.step("a token the feeder no longer knows leads back to the PIN screen");
  await page.evaluate(() => localStorage.setItem("petfeeder.token", "00000000000000000000000000000000"));
  await page.reload();
  await page.waitFor("h1 >> Enter the PIN");

  w.step("Forgot the PIN explains the triple power cycle");
  await page.click("button >> I forgot the PIN");
  await page.waitFor("h1 >> Forgot the PIN");
  has(await page.text(".howto"), "Unplug the feeder, plug it back in and wait about 2 seconds. Do this 3 times in a row.");
  has(await page.text(".howto"), "PetFeeder-3F2A");
  await w.shot("forgot");
  await page.click('[aria-label="Back"]');
  await page.waitFor("h1 >> Enter the PIN");
  await until("the lock counter to be clear", async () => (await sim.hello()).lock_s === 0);
}
