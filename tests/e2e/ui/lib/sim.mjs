// sim.mjs -- one simulator process (the real firmware on the MicroPython unix port) for a scenario.
//
// Same rules as tests/e2e/test_api.py: a fresh temporary data dir, a 400 KB heap, a killed process is
// a power cut, exit code 75 is hal.reboot(). The /sim/* routes script the radio and the clock.
import { spawn } from "node:child_process";
import { closeSync, existsSync, mkdirSync, mkdtempSync, openSync, readFileSync, rmSync, writeSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { children } from "./cdp.mjs";

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const MICROPYTHON = process.env.MICROPYTHON || "micropython";
const HEAP = process.env.SIM_HEAP || "400k";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class Sim {
  constructor(port, { speed = 20 } = {}) {
    this.port = port;
    this.speed = speed;
    this.origin = "http://127.0.0.1:" + port;
    this.tmp = mkdtempSync(path.join(os.tmpdir(), "petfeeder-ui-"));
    this.data = path.join(this.tmp, "data");
    this.logPath = path.join(this.tmp, "sim.log");
    this.proc = null;
    this.exit = null;
    this.token = null;
    mkdirSync(this.data);
  }

  // -- process ------------------------------------------------------------------
  async start(...args) {
    if (this.proc) throw new Error("the simulator is already running");
    const out = openSync(this.logPath, "a");
    writeSync(out, "--- start " + args.join(" ") + "\n");
    const proc = children.add(spawn(MICROPYTHON, ["-X", "heapsize=" + HEAP, "sim/sim.py", "--port", String(this.port), "--data-dir", this.data,
      "--motor-speed", String(this.speed), ...args], { cwd: ROOT, stdio: ["ignore", out, out] }));
    closeSync(out);
    this.proc = proc;
    this.exit = new Promise((resolve) => proc.once("exit", (code, signal) => resolve(code === null ? signal : code)));
    const end = Date.now() + 6000;
    for (;;) {
      if (proc.exitCode !== null) throw new Error("the simulator exited with " + proc.exitCode + " at start:\n" + this.log().slice(-1500));
      try { if ((await this.http("GET", "/api/hello", undefined, null, 0)).status === 200) return; } catch (e) {}
      if (Date.now() > end) throw new Error("the simulator did not answer on port " + this.port);
      await sleep(30);
    }
  }
  // Power cut.
  async kill() {
    if (!this.proc) return;
    if (this.proc.exitCode === null && this.proc.signalCode === null) this.proc.kill("SIGKILL");
    await this.exit;
    this.proc = null;
  }
  // Waits for the firmware to end the process by itself and returns the exit code.
  async waitExit(timeout = 6000) {
    const code = await Promise.race([this.exit, sleep(timeout).then(() => "timeout")]);
    if (code === "timeout") throw new Error("the simulator did not exit within " + timeout + " ms");
    this.proc = null;
    return code;
  }
  log() { try { return readFileSync(this.logPath, "utf8"); } catch (e) { return ""; } }
  // The firmware must get through a scenario without a crash or a restarted task.
  async dispose() {
    await this.kill();
    const log = this.log();
    rmSync(this.tmp, { recursive: true, force: true });
    if (/Traceback|died|MemoryError/.test(log)) throw new Error("the simulator log shows a failure:\n" + log.slice(-3000));
  }
  hasFile(name) { return existsSync(path.join(this.data, name)); }
  saved() { return JSON.parse(readFileSync(path.join(this.data, "settings.json"), "utf8")); }

  // -- http ---------------------------------------------------------------------
  // One request -> {status, data}. The feeder serves 4 connections at a time and drops the fifth unread,
  // and the page under test is polling too, so a connection that fails is tried again.
  async http(method, pathname, body, token = this.token, retries = 4) {
    const headers = {};
    if (token) headers.Authorization = "Bearer " + token;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    for (let i = 0; ; i++) {
      try {
        const r = await fetch("http://127.0.0.1:" + this.port + pathname, { method, headers,
          body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(5000) });
        const text = await r.text();
        let data = null;
        try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
        return { status: r.status, data };
      } catch (e) {
        if (i >= retries) throw new Error(method + " " + pathname + ": " + (e.cause ? e.cause.message || e.cause.code : e.message));
        await sleep(60);
      }
    }
  }
  // The payload of an answer that must have this status.
  async ok(method, pathname, body, status = 200, token = this.token) {
    const r = await this.http(method, pathname, body, token);
    if (r.status !== status) throw new Error(method + " " + pathname + ": expected " + status + ", got " + r.status + " " + JSON.stringify(r.data));
    return r.data;
  }
  get(pathname) { return this.ok("GET", pathname); }
  hello() { return this.ok("GET", "/api/hello", undefined, 200, null); }
  state() { return this.get("/api/state"); }
  settings() { return this.get("/api/settings"); }
  async logRows() { return (await this.get("/api/log")).entries; }
  motor() { return this.ok("GET", "/sim/motor", undefined, 200, null); }
  wifi(change) { return this.ok("POST", "/sim/wifi", change, 200, null); }
  async advance(seconds) { return (await this.ok("POST", "/sim/time", { advance_s: seconds }, 200, null)).now; }
  // Waits until the scheduler loop has run n more times (it runs once a second). An iteration counted after
  // this call began after it, so whatever the scheduler does about the time or the schedule just set is done.
  async tick(n = 1) {
    const ticks = async () => (await this.ok("GET", "/sim/ticks", undefined, 200, null)).sched;
    const start = await ticks();
    await until(n + " more scheduler tick(s)", async () => (await ticks()) >= start + n, 4000 + 2000 * n);
  }
}

// Polls probe() until it returns something truthy; that value is the result.
export async function until(what, probe, timeout = 6000) {
  const end = Date.now() + timeout;
  for (;;) {
    let got = null, err = null;
    try { got = await probe(); } catch (e) { err = e; }
    if (got) return got;
    if (Date.now() > end) throw new Error("timed out after " + timeout + " ms waiting for " + what + (err ? " (" + err.message + ")" : ""));
    await sleep(50);
  }
}
