// cdp.mjs -- headless Chrome driven over the Chrome DevTools Protocol, with nothing but Node.
//
// launchChrome() starts one browser for the whole run. browser.newPage() opens a page in its own
// browser context (its own localStorage) and returns a Page with the helpers the scenarios use:
// goto, reload, waitFor, click, type, setValue, text, evaluate, screenshot.
//
// Every page records JavaScript errors (uncaught exceptions, console.error, a request to a foreign
// origin, an unexpected alert). Failed HTTP requests are expected in some scenarios (a wrong PIN is
// a 401, a dead feeder is a refused connection) and are kept apart in page.netErrors. page.requests lists
// every request the page sent ("POST /api/unlock"), in order, for the scenarios that check a sequence.
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Every process this run starts (Chrome, simulators): none may outlive it, however it ends.
export const children = {
  list: new Set(),
  add(proc) {
    this.list.add(proc);
    proc.once("exit", () => this.list.delete(proc));
    return proc;
  },
  killAll() { for (const p of this.list) try { p.kill("SIGKILL"); } catch (e) {} },
};
process.on("exit", () => children.killAll());
for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, () => process.exit(130));

// One WebSocket to one CDP target: numbered commands, events by name.
class Conn {
  constructor(ws) {
    this.ws = ws;
    this.next = 1;
    this.pending = new Map();
    this.handlers = new Map();
    ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id) {
        const p = this.pending.get(msg.id);
        if (!p) return;
        this.pending.delete(msg.id);
        if (msg.error) p.reject(new Error(p.method + ": " + msg.error.message));
        else p.resolve(msg.result);
      } else for (const fn of this.handlers.get(msg.method) || []) fn(msg.params);
    });
    ws.addEventListener("close", () => {
      for (const p of this.pending.values()) p.reject(new Error(p.method + ": the connection to Chrome closed"));
      this.pending.clear();
    });
  }
  static open(url) {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(url);
      ws.addEventListener("open", () => resolve(new Conn(ws)));
      ws.addEventListener("error", () => reject(new Error("cannot connect to " + url)));
    });
  }
  // Never hangs: a closed connection or a command Chrome does not answer within 30 s is an error.
  send(method, params = {}) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      if (this.ws.readyState !== WebSocket.OPEN) return reject(new Error(method + ": the connection to Chrome is closed"));
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(method + ": no answer from Chrome within 30 s")); }, 30000);
      const settle = (fn) => (v) => { clearTimeout(timer); fn(v); };
      this.pending.set(id, { resolve: settle(resolve), reject: settle(reject), method });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  on(event, fn) {
    if (!this.handlers.has(event)) this.handlers.set(event, []);
    this.handlers.get(event).push(fn);
  }
  once(event, timeout, what) {
    return new Promise((resolve, reject) => {
      const list = this.handlers.get(event) || this.handlers.set(event, []).get(event);
      const timer = setTimeout(() => { drop(); reject(new Error("timed out waiting for " + (what || event))); }, timeout);
      const fn = (params) => { drop(); resolve(params); };
      const drop = () => { clearTimeout(timer); const i = list.indexOf(fn); if (i >= 0) list.splice(i, 1); };
      list.push(fn);
    });
  }
  close() { try { this.ws.close(); } catch (e) {} }
}

export async function launchChrome({ width = 390, height = 844 } = {}) {
  if (!existsSync(CHROME)) throw new Error("Chrome not found at " + CHROME + " (set CHROME=/path/to/chrome)");
  const dir = mkdtempSync(path.join(os.tmpdir(), "petfeeder-chrome-"));
  // Port 0: Chrome picks a free one and writes it to DevToolsActivePort in its profile directory.
  const proc = children.add(spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + dir,
    "--window-size=" + width + "," + height, "--no-first-run", "--no-default-browser-check", "--disable-extensions",
    "--disable-background-networking", "--disable-sync", "--disable-component-update", "--hide-scrollbars", "--mute-audio",
    "--lang=en-US", "--force-color-profile=srgb",
    // Pages that are not in front must keep their timers: every scenario page polls the feeder.
    "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
    "about:blank"], { stdio: "ignore" }));
  const portFile = path.join(dir, "DevToolsActivePort");
  const end = Date.now() + 15000;
  while (!existsSync(portFile) || readFileSync(portFile, "utf8").split("\n").length < 2) {
    if (proc.exitCode !== null) throw new Error("Chrome exited with " + proc.exitCode + " at start");
    if (Date.now() > end) { proc.kill("SIGKILL"); throw new Error("Chrome did not open its debugging port"); }
    await sleep(50);
  }
  const [port, wsPath] = readFileSync(portFile, "utf8").trim().split("\n");
  const conn = await Conn.open("ws://127.0.0.1:" + port + wsPath);
  return new Browser(proc, dir, Number(port), conn, width, height);
}

class Browser {
  constructor(proc, dir, port, conn, width, height) {
    Object.assign(this, { proc, dir, port, conn, width, height, pages: [] });
  }
  // opts: width, height, scale (device pixel ratio), timezone, locale, outDir, name
  async newPage(opts = {}) {
    const { browserContextId } = await this.conn.send("Target.createBrowserContext");
    const { targetId } = await this.conn.send("Target.createTarget", { url: "about:blank", browserContextId, newWindow: true });
    const conn = await Conn.open("ws://127.0.0.1:" + this.port + "/devtools/page/" + targetId);
    const page = new Page(this, conn, targetId, browserContextId, Object.assign({ width: this.width, height: this.height }, opts));
    await page.init();
    this.pages.push(page);
    return page;
  }
  async close() {
    for (const p of this.pages) p.conn.close();
    try { await Promise.race([this.conn.send("Browser.close"), sleep(2000)]); } catch (e) {}
    this.conn.close();
    if (this.proc.exitCode === null) {
      await Promise.race([new Promise((r) => this.proc.once("exit", r)), sleep(3000)]);
      if (this.proc.exitCode === null) this.proc.kill("SIGKILL");
    }
    rmSync(this.dir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
}

// Runs inside the page. spec: {css, text}. Returns the first visible match, preferring an exact text match
// and, for a search by text alone, the innermost element that holds the text.
function FIND(spec) {
  const norm = (s) => s.replace(/\s+/g, " ").trim();
  const visible = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
  let list = Array.from(document.querySelectorAll(spec.css || "body *")).filter(visible);
  if (spec.text == null) return list[0] || null;
  const want = norm(spec.text);
  list = list.filter((el) => norm(el.innerText || el.textContent || "").includes(want));
  if (!spec.css) list = list.filter((el) => !list.some((other) => other !== el && el.contains(other)));
  return list.find((el) => norm(el.innerText || el.textContent || "") === want) || list[0] || null;
}

// "css", "css >> text" or "text=some words"
function parse(sel) {
  if (typeof sel !== "string") return sel;
  if (sel.startsWith("text=")) return { text: sel.slice(5) };
  const i = sel.indexOf(" >> ");
  return i < 0 ? { css: sel } : { css: sel.slice(0, i), text: sel.slice(i + 4) };
}

export class Page {
  constructor(browser, conn, targetId, contextId, opts) {
    Object.assign(this, { browser, conn, targetId, contextId, opts });
    this.errors = [];        // fatal: JavaScript errors and things the UI must never do
    this.netErrors = [];     // failed requests, for the scenarios that expect them
    this.requests = [];      // every request the page sent, in order: "POST /api/unlock"
    this.origin = null;      // set by goto(): requests anywhere else are errors
    this.clockOffset = 0;    // ms added to the page's Date
    this.clockScript = null;
    this.rewrites = [];
    this.holding = null;
    this.failing = null;
    this.shots = 0;
  }
  async init() {
    const c = this.conn, o = this.opts;
    c.on("Runtime.exceptionThrown", (p) => {
      const d = p.exceptionDetails;
      this.errors.push("uncaught: " + ((d.exception && (d.exception.description || d.exception.value)) || d.text) + " (" + (d.url || "") + ":" + d.lineNumber + ")");
    });
    c.on("Runtime.consoleAPICalled", (p) => {
      if (p.type !== "error" && p.type !== "assert") return;
      this.errors.push("console." + p.type + ": " + p.args.map((a) => a.value !== undefined ? String(a.value) : a.description || a.type).join(" "));
    });
    c.on("Log.entryAdded", (p) => {
      const e = p.entry;
      if (e.level !== "error") return;
      (e.source === "network" ? this.netErrors : this.errors).push(e.source + ": " + e.text + (e.url ? " (" + e.url + ")" : ""));
    });
    c.on("Network.requestWillBeSent", (p) => {
      const url = p.request.url;
      if (/^https?:/.test(url)) this.requests.push(p.request.method + " " + new URL(url).pathname);
      if (this.origin && !url.startsWith(this.origin + "/") && !/^(data|about|blob):/.test(url)) this.errors.push("request to a foreign origin: " + url);
    });
    c.on("Page.javascriptDialogOpening", (p) => {
      this.errors.push("unexpected " + p.type + " dialog: " + p.message);
      c.send("Page.handleJavaScriptDialog", { accept: false }).catch(() => {});
    });
    c.on("Fetch.requestPaused", (p) => this.onPaused(p));
    await c.send("Page.enable");
    await c.send("Runtime.enable");
    await c.send("Log.enable");
    await c.send("Network.enable");
    await c.send("Emulation.setDeviceMetricsOverride", { width: o.width, height: o.height, deviceScaleFactor: o.scale || 1, mobile: o.mobile !== false });
    await c.send("Emulation.setTouchEmulationEnabled", { enabled: false });
    await c.send("Emulation.setTimezoneOverride", { timezoneId: o.timezone || "America/Guayaquil" });
    await c.send("Emulation.setLocaleOverride", { locale: o.locale || "en-US" });
  }

  // -- the phone's clock --------------------------------------------------------
  // The page's Date is the real clock plus an offset, so the "phone" can live at the simulator's test time.
  async setClock(unixSeconds) { await this.applyClock(unixSeconds * 1000 - Date.now()); }
  async shiftClock(seconds) { await this.applyClock(this.clockOffset + seconds * 1000); }
  async applyClock(offsetMs) {
    this.clockOffset = offsetMs;
    const src = "(function(){var R=window.__RealDate||(window.__RealDate=Date),off=" + Math.round(offsetMs) + ";" +
      "function D(){var a=arguments;if(!(this instanceof D))return new R(R.now()+off).toString();" +
      "return a.length?new(Function.prototype.bind.apply(R,[null].concat([].slice.call(a)))):new R(R.now()+off)}" +
      "D.prototype=R.prototype;D.now=function(){return R.now()+off};D.UTC=R.UTC;D.parse=R.parse;window.Date=D})()";
    if (this.clockScript) await this.conn.send("Page.removeScriptToEvaluateOnNewDocument", { identifier: this.clockScript });
    this.clockScript = (await this.conn.send("Page.addScriptToEvaluateOnNewDocument", { source: src })).identifier;
    await this.conn.send("Runtime.evaluate", { expression: src });
  }

  // -- navigation ---------------------------------------------------------------
  async goto(url) {
    const u = new URL(url);
    if (u.protocol.startsWith("http")) this.origin = u.origin;
    const loaded = this.conn.once("Page.loadEventFired", 10000, "the page to load: " + url);
    loaded.catch(() => {});
    const r = await this.conn.send("Page.navigate", { url });
    if (r.errorText) throw new Error("goto " + url + ": " + r.errorText);
    if (r.loaderId) await loaded;          // no loaderId: only the #hash changed
  }
  async reload() {
    const loaded = this.conn.once("Page.loadEventFired", 10000, "the page to reload");
    await this.conn.send("Page.reload", { ignoreCache: false });
    await loaded;
  }

  // -- scripting ----------------------------------------------------------------
  // evaluate("expression") or evaluate(function, arg, ...): the function runs in the page.
  async evaluate(fn, ...args) {
    const expression = typeof fn === "function" ? "(" + fn.toString() + ")(" + args.map((a) => JSON.stringify(a)).join(",") + ")" : fn;
    const r = await this.conn.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) {
      const d = r.exceptionDetails;
      throw new Error("evaluate failed: " + ((d.exception && d.exception.description) || d.text));
    }
    return r.result.value;
  }
  // Calls fn(element, ...args) in the page for the first visible match of sel; null when there is none.
  async probe(sel, fn, ...args) {
    const expr = "(function(){var el=(" + FIND.toString() + ")(" + JSON.stringify(parse(sel)) + ");if(!el)return null;" +
      "return {v:(" + fn.toString() + ")(el" + args.map((a) => "," + JSON.stringify(a)).join("") + ")}})()";
    return this.evaluate(expr);
  }
  async exists(sel) { return (await this.probe(sel, () => true)) !== null; }
  async count(css) { return this.evaluate((c) => Array.from(document.querySelectorAll(c)).filter((el) => el.getClientRects().length > 0).length, css); }
  async bodyText() { return this.evaluate(() => document.body.innerText); }

  // Waits until sel is visible ({gone: true}: until it is not). Returns when it is.
  async waitFor(sel, { timeout = 6000, gone = false } = {}) {
    const end = Date.now() + timeout;
    for (;;) {
      let found = false;
      try { found = await this.exists(sel); } catch (e) { if (!/context|navigat|Cannot find/i.test(e.message)) throw e; }
      if (found !== gone) return;
      if (Date.now() > end) {
        let seen = "";
        try { seen = (await this.bodyText()).replace(/\s+/g, " ").slice(0, 600); } catch (e) {}
        throw new Error("timed out after " + timeout + " ms waiting for " + JSON.stringify(sel) + (gone ? " to go away" : "") + "\n      on screen: " + seen);
      }
      await sleep(40);
    }
  }
  async text(sel, opts) {
    await this.waitFor(sel, opts);
    const r = await this.probe(sel, (el) => (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim());
    return r ? r.v : "";
  }
  async attr(sel, name) {
    await this.waitFor(sel);
    const r = await this.probe(sel, (el, n) => (n in el ? el[n] : el.getAttribute(n)), name);
    return r ? r.v : null;
  }

  // -- input --------------------------------------------------------------------
  // A real mouse click in the middle of the element. Fails when something else would receive it.
  async click(sel, opts) {
    await this.waitFor(sel, opts);
    const r = await this.probe(sel, (el) => {
      el.scrollIntoView({ block: "center", inline: "center" });
      const b = el.getBoundingClientRect(), x = b.left + b.width / 2, y = b.top + b.height / 2;
      const top = document.elementFromPoint(x, y);
      const label = top && top.closest("label");
      const ok = top && (el === top || el.contains(top) || (label && label.contains(el)));
      const name = (n) => n ? n.tagName.toLowerCase() + (n.className && n.className.baseVal === undefined ? "." + String(n.className).trim().replace(/\s+/g, ".") : "") : "nothing";
      return { x, y, ok, hit: name(top), disabled: !!el.disabled };
    });
    if (!r) throw new Error("click: " + JSON.stringify(sel) + " disappeared");
    if (r.v.disabled) throw new Error("click: " + JSON.stringify(sel) + " is disabled");
    if (!r.v.ok) throw new Error("click: " + JSON.stringify(sel) + " is covered by " + r.v.hit);
    const { x, y } = r.v;
    await this.conn.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
    await this.conn.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
    await this.conn.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
  }
  // A tap at a point of the screen, whatever is there by now (click() refuses when the element is covered or
  // disabled; this is for the tap that lands a moment after the screen changed).
  async clickAt(x, y) {
    for (const type of ["mouseMoved", "mousePressed", "mouseReleased"]) await this.conn.send("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
  }
  // The middle of the first visible match, for clickAt().
  async center(sel) {
    await this.waitFor(sel);
    const r = await this.probe(sel, (el) => { const b = el.getBoundingClientRect(); return { x: b.left + b.width / 2, y: b.top + b.height / 2 }; });
    if (!r) throw new Error("center: " + JSON.stringify(sel) + " disappeared");
    return r.v;
  }
  // Focuses the input, replaces what is in it and types the text one key at a time.
  async type(sel, text, { clear = true } = {}) {
    await this.waitFor(sel);
    const r = await this.probe(sel, (el, wipe) => {
      el.focus();
      if (wipe && el.value) { el.value = ""; el.dispatchEvent(new Event("input", { bubbles: true })); }
      return document.activeElement === el;
    }, clear);
    if (!r || !r.v) throw new Error("type: cannot focus " + JSON.stringify(sel));
    for (const ch of text) await this.conn.send("Input.insertText", { text: ch });
  }
  // For controls a keyboard does not fill in one go (time, range): sets the value and fires the events.
  async setValue(sel, value) {
    await this.waitFor(sel);
    await this.probe(sel, (el, v) => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, v);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }, String(value));
  }
  async press(key) {
    const codes = { Enter: 13, Escape: 27, Tab: 9 };
    const p = { key, code: key, windowsVirtualKeyCode: codes[key], nativeVirtualKeyCode: codes[key] };
    await this.conn.send("Input.dispatchKeyEvent", Object.assign({ type: "rawKeyDown" }, p));
    if (key === "Enter") await this.conn.send("Input.dispatchKeyEvent", Object.assign({ type: "char", text: "\r" }, p));
    await this.conn.send("Input.dispatchKeyEvent", Object.assign({ type: "keyUp" }, p));
  }

  // -- requests -----------------------------------------------------------------
  // Lets a test change the body of matching requests on their way to the feeder: fn(bodyText) -> new bodyText.
  async rewrite(urlPattern, fn) {
    this.rewrites.push({ re: new RegExp(urlPattern), fn });
    await this.conn.send("Fetch.enable", { patterns: [{ urlPattern: "*", requestStage: "Request" }] });
  }
  async stopRewriting() {
    this.rewrites = [];
    await this.conn.send("Fetch.disable");
  }
  // Holds back the feeder's answers to matching requests (a slow network); method: only "GET", "PUT", ...
  // The returned function lets the oldest held answer through; called with true it lets all of them through
  // and stops holding. Its .lose() drops the oldest held answer instead: the feeder has acted on the request,
  // the phone never hears about it. Its .held() says how many answers are waiting.
  async hold(urlPattern, method) {
    const hold = this.holding = { re: new RegExp(urlPattern), method, ids: [] };
    await this.conn.send("Fetch.enable", { patterns: [{ urlPattern: "*", requestStage: "Response" }] });
    const pass = (id) => this.conn.send("Fetch.continueRequest", { requestId: id }).catch(() => {});
    const release = async (all) => {
      if (!all) return hold.ids.length ? pass(hold.ids.shift()) : null;
      this.holding = null;
      await Promise.all(hold.ids.splice(0).map(pass));
      await this.conn.send("Fetch.disable");
    };
    release.lose = () => hold.ids.length ? this.conn.send("Fetch.failRequest", { requestId: hold.ids.shift(), errorReason: "ConnectionAborted" }) : null;
    release.held = () => hold.ids.length;
    return release;
  }
  // Makes matching requests fail before they leave the phone: the feeder never sees them. With `answer` (an
  // object) they are answered 200 with that JSON instead, as if the feeder had said so. The returned
  // function ends it; its .hits() says how many requests were caught so far. Not to be combined with hold()
  // or rewrite() (one interception at a time).
  async fail(urlPattern, method, answer) {
    const rule = this.failing = { re: new RegExp(urlPattern), method, answer, hits: 0 };
    await this.conn.send("Fetch.enable", { patterns: [{ urlPattern: "*", requestStage: "Request" }] });
    const stop = async () => {
      this.failing = null;
      await this.conn.send("Fetch.disable");
    };
    stop.hits = () => rule.hits;
    return stop;
  }
  onPaused(p) {
    const match = (rule) => rule && rule.re.test(p.request.url) && (!rule.method || rule.method === p.request.method);
    if (p.responseStatusCode !== undefined || p.responseErrorReason !== undefined) {      // an answer on its way back
      if (match(this.holding)) this.holding.ids.push(p.requestId);
      else this.conn.send("Fetch.continueRequest", { requestId: p.requestId }).catch(() => {});
      return;
    }
    if (match(this.failing)) {
      const a = this.failing.answer;
      this.failing.hits++;
      if (a) this.conn.send("Fetch.fulfillRequest", { requestId: p.requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
        body: Buffer.from(JSON.stringify(a), "utf8").toString("base64") }).catch(() => {});
      else this.conn.send("Fetch.failRequest", { requestId: p.requestId, errorReason: "ConnectionRefused" }).catch(() => {});
      return;
    }
    const rule = this.rewrites.find((r) => r.re.test(p.request.url));
    const params = { requestId: p.requestId };
    if (rule && p.request.postData != null) params.postData = Buffer.from(rule.fn(p.request.postData), "utf8").toString("base64");
    this.conn.send("Fetch.continueRequest", params).catch(() => {});
  }

  // -- output -------------------------------------------------------------------
  // screenshot("name") numbers the file inside the page's output directory; an absolute path is used as is.
  async screenshot(name, { full = false, clip = null } = {}) {
    let file = name;
    if (!path.isAbsolute(name)) {
      this.shots++;
      file = path.join(this.opts.outDir || ".", String(this.shots).padStart(2, "0") + "-" + name + ".png");
    }
    mkdirSync(path.dirname(file), { recursive: true });
    const params = { format: "png", captureBeyondViewport: full || !!clip };
    if (clip) params.clip = Object.assign({ scale: 1 }, clip);
    else if (full) {
      const m = await this.conn.send("Page.getLayoutMetrics");
      params.clip = { x: 0, y: 0, width: m.cssContentSize.width, height: m.cssContentSize.height, scale: 1 };
    }
    const r = await this.conn.send("Page.captureScreenshot", params);
    writeFileSync(file, Buffer.from(r.data, "base64"));
    return file;
  }
  async close() {
    if (this.closed) return;
    this.closed = true;
    this.conn.close();
    try { await this.browser.conn.send("Target.closeTarget", { targetId: this.targetId }); } catch (e) {}
    try { await this.browser.conn.send("Target.disposeBrowserContext", { browserContextId: this.contextId }); } catch (e) {}
    const i = this.browser.pages.indexOf(this);
    if (i >= 0) this.browser.pages.splice(i, 1);
  }
}
