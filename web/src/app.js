// PetFeeder web UI: one page, hash routes, no dependencies. It talks only to the feeder's own HTTP API
// (docs/firmware/SPEC.md sections 10 and 11). Screens, states and copy follow docs/design/src/gen.py.
// Plain ES5 syntax plus Promise and fetch, and no template literals, so web/build.py can strip it safely.
(function () {
"use strict";

var $root = document.getElementById("app"), $ov = document.getElementById("ov"), $sn = document.getElementById("sn");
var TOKEN_KEY = "petfeeder.token";
var DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
var MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
var NO_ANSWER = "The feeder didn't answer.";

// S: what the feeder last told us. W: the setup wizard's answers. view: redraws the current tab screen.
// S.direct: Home is open on the feeder's own network, without the tabs ("Feed by hand" on the fallback screen).
var S = { hello: null, st: null, fails: 0, offline: false, app: false, busy: false, portions: 2, sched: null, schedOk: null, schedSeq: 0, cfg: null, log: null, logV: 0, timeAt: 0, cdEnd: 0, lockEnd: 0,
  pollN: 0, wait: [], held: false };
var W = null, view = null;
// gen changes with every screen, appGen with every entry into the tabs: late timers and replies compare and drop out.
var gen = 0, appGen = 0;

// ---------- DOM helpers ----------
// Strings always become text nodes, so names coming from the feeder (SSIDs, pet name) are never parsed as HTML.
function add(el, c) {
  if (c == null || c === false || c === "") return;
  if (Array.isArray(c)) c.forEach(function (x) { add(el, x); });
  else el.appendChild(c.nodeType ? c : document.createTextNode(String(c)));
}
function h(tag, attrs) {
  var el = document.createElement(tag), k, v, i;
  for (k in attrs) {
    v = attrs[k];
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked" || k === "disabled" || k === "hidden" || k === "readOnly") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (i = 2; i < arguments.length; i++) add(el, arguments[i]);
  return el;
}
function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
function ic(name) {
  var s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("class", "ic");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICONS[name];
  return s;
}
function art(full) {
  var s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("class", "art");
  s.setAttribute("viewBox", "0 0 160 120");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = '<ellipse cx="80" cy="58" rx="56" ry="14" style="fill:var(--color-primary-container)"/><path d="M24 58c0 26 22 40 56 40s56-14 56-40" style="fill:var(--color-surface-container-high)"/>' +
    (full ? '<g style="fill:var(--color-primary)"><circle cx="62" cy="54" r="7"/><circle cx="82" cy="50" r="7"/><circle cx="100" cy="56" r="7"/></g>' : "");
  return s;
}
function mount(cls, kids) {
  gen++;
  $root.className = "app" + (cls ? " " + cls : "");
  clear($root);
  add($root, kids);
  window.scrollTo(0, 0);
}
// Rebuilds a part of a screen only when its key changes, so a poll never replaces a button under a finger.
function keyed(host, key, build) {
  if (host._k === key) return;
  var a = document.activeElement, f = a && host.contains(a) && a.getAttribute("data-f");
  host._k = key;
  clear(host);
  add(host, build());
  if (f) { a = host.querySelector('[data-f="' + f + '"]'); if (a) a.focus(); }
}
function ref(host, name) { return host.querySelector('[data-r="' + name + '"]'); }
function later(ms, fn) { var g = gen; return setTimeout(function () { if (g === gen) fn(); }, ms); }
// The second tap of a double tap lands a third of a second after the first, on whatever is under the finger
// by then. A button that has just taken the place of another one, or opened on top of it, therefore ignores
// taps for its first moment (nobody reads a button and means it that fast). fresh(fn) is fn with that pause.
var TAP_MS = 600;
function upMs() { return window.performance && performance.now ? performance.now() : Date.now(); }
function fresh(fn) { var t = upMs(); return function (e) { if (upMs() - t >= TAP_MS) fn(e); }; }
function every(ms, fn) { var g = gen, t = setInterval(function () { if (g !== gen) clearInterval(t); else fn(); }, ms); }

// ---------- formatting ----------
var H12 = (function () {
  try {
    var o = new Intl.DateTimeFormat(undefined, { hour: "numeric" }).resolvedOptions();
    if (o.hourCycle) return o.hourCycle === "h12" || o.hourCycle === "h11";
    if (o.hour12 != null) return o.hour12;
  } catch (e) {}
  return !/13/.test(new Date(2020, 0, 1, 13).toLocaleTimeString());
})();
function two(n) { return (n < 10 ? "0" : "") + n; }
function hm(hh, mm) { return H12 ? ((hh + 11) % 12 + 1) + ":" + two(mm) + (hh < 12 ? " AM" : " PM") : two(hh) + ":" + two(mm); }
// Feeder time: shift by the feeder's own offset and read the UTC fields, so the phone's zone never leaks in.
function fmtTime(ts, off) { var d = new Date((ts + off * 60) * 1000); return hm(d.getUTCHours(), d.getUTCMinutes()); }
function fmtMin(t) { return hm(Math.floor(t / 60), t % 60); }
function dayNo(ts, off) { return Math.floor((ts + off * 60) / 86400); }
function fmtDay(day) { var d = new Date(day * 86400000); return DAYS[d.getUTCDay()] + ", " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()]; }
function mss(s) { s = Math.max(0, Math.ceil(s)); return Math.floor(s / 60) + ":" + two(s % 60); }
function count(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }
// Portions given, to the nearest half ("1", "1 1/2" shown with the half sign); never "0" when something did come out.
function qty(x10) {
  var v = Math.round(x10 / 5);
  if (!v && x10 > 0) v = 1;
  return (v >> 1 || !(v & 1) ? String(v >> 1) : "") + (v & 1 ? "\u00bd" : "");
}
function given(x10) { return qty(x10) + " portion" + (x10 > 12 || x10 === 0 ? "s" : ""); }
function phoneTz() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; } }
function phoneOff() { return -new Date().getTimezoneOffset(); }
function gmt(off) { var a = Math.abs(off); return "GMT" + (off < 0 ? "-" : "+") + Math.floor(a / 60) + (a % 60 ? ":" + two(a % 60) : ""); }
function tzLabel(tz, off) { return tz ? tz + " (" + gmt(off) + ")" : gmt(off); }
function tzShort(tz, off) { return tz ? tz.slice(tz.lastIndexOf("/") + 1).replace(/_/g, " ") + " time" : gmt(off); }
function bytes(s) { try { return new TextEncoder().encode(s).length; } catch (e) { return unescape(encodeURIComponent(s)).length; } }
function pet() { return (S.st && S.st.pet) || (S.hello && S.hello.pet) || ""; }
function pets() { var n = pet(); return n ? n + "'s" : "The"; }
// A button to feed: with the pet's name while that fits one line of a small phone.
function feedLabel(name, how) { return "Feed " + (name && name.length <= 12 ? name + " " : "") + how; }
function apName() { return (S.hello && S.hello.ap_ssid) || "PetFeeder"; }
function hostName() { return (S.hello && S.hello.host) || "petfeeder.local"; }

// ---------- token storage and API ----------
// Captive-portal sheets may forbid storage: the token then lives in memory for this page load only.
var memToken = null;
function getToken() { try { return localStorage.getItem(TOKEN_KEY) || memToken; } catch (e) { return memToken; } }
function setToken(t) {
  memToken = t;
  try { if (t) localStorage.setItem(TOKEN_KEY, t); else localStorage.removeItem(TOKEN_KEY); } catch (e) {}
}
// Never rejects: resolves to {ok, status, data}; status 0 means no answer within the timeout.
function api(method, path, body, ms) {
  var ctl = window.AbortController ? new AbortController() : null, tok = getToken(), timer;
  var opt = { method: method, headers: {}, cache: "no-store" };
  if (tok) opt.headers.Authorization = "Bearer " + tok;
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  if (ctl) opt.signal = ctl.signal;
  var timeout = new Promise(function (res) {
    timer = setTimeout(function () { if (ctl) ctl.abort(); res({ ok: false, status: 0, data: {} }); }, ms || 4000);
  });
  var req = fetch(path, opt).then(function (r) {
    return r.text().then(function (t) {
      var d = null;
      try { d = t ? JSON.parse(t) : null; } catch (e) {}
      return { ok: r.ok, status: r.status, data: d && typeof d === "object" ? d : {} };
    });
  }).catch(function () { return { ok: false, status: 0, data: {} }; });
  return Promise.race([req, timeout]).then(function (r) {
    clearTimeout(timer);
    // The token stopped being valid (PIN changed elsewhere, access reset, AP token expired): start over from hello.
    // The caller's screen is about to be replaced, so its promise is left pending on purpose.
    if (r.status === 401 && path !== "/api/unlock" && path !== "/api/time") { setToken(null); boot(); return new Promise(function () {}); }
    return r;
  });
}
// The feeder may refuse the time: after a power cut, with feed times waiting, it takes it only from a phone that
// has shown the PIN (SPEC 5). Its answer says whether its clock is set now; then() runs once that is known.
function sendTime(force, then) {
  var n = Date.now();
  if (!force && n - S.timeAt < 10000) return;
  S.timeAt = n;
  api("POST", "/api/time", { now: Math.floor(n / 1000), tz: phoneTz(), tz_offset_min: phoneOff() }).then(function (r) {
    if (r.ok && S.hello) S.hello.clock_ok = !!r.data.clock_ok;
    if (then) then();
  });
}

// ---------- snackbar, sheet and dialog ----------
var snTimer = 0;
function hideSnack() { clearTimeout(snTimer); clear($sn); }
// Sits just above whatever is pinned to the bottom of this screen.
function placeSnack() {
  var gap = 16, vh = window.innerHeight;
  // On a short screen the feed panel scrolls with the page: below the fold it is not in the way.
  [].forEach.call($root.querySelectorAll(".feedpanel:not([hidden]), .foot, .bottom-nav"), function (p) {
    var top = p.getBoundingClientRect().top;
    if (top < vh) gap = Math.max(gap, vh - top + 6);
  });
  $sn.style.bottom = Math.min(gap, vh - 80) + "px";
}
function snack(msg, label, fn) {
  hideSnack();
  placeSnack();
  // The poll that brought this message may still redraw the screen (the feed panel changes its height).
  setTimeout(placeSnack, 0);
  add($sn, h("div", { class: "snackbar" }, h("span", { class: "msg" }, msg),
    label && h("button", { type: "button", class: "btn text", onclick: function () { hideSnack(); fn(); } }, label)));
  snTimer = setTimeout(hideSnack, label ? 8000 : 4500);
}
function saveFailed(retry) { snack("Couldn't save the change. " + NO_ANSWER, "Try again", retry); }

var ovBack = null;
function closeOverlay() {
  if ($ov.hidden) return;
  $ov.hidden = true;
  clear($ov);
  $root.inert = false;
  document.body.classList.remove("noscroll");
  if (ovBack && document.contains(ovBack)) ovBack.focus();
  ovBack = null;
}
// Puts the focus on the part of the screen a change left the user at (the parts are marked with data-f).
function focusF(name) { var el = $root.querySelector('[data-f="' + name + '"]'); if (el) el.focus(); }
function openOverlay(node, first) {
  closeOverlay();
  ovBack = document.activeElement;
  $ov.appendChild(node);
  $ov.hidden = false;
  $root.inert = true;
  document.body.classList.add("noscroll");
  (first || node.querySelector("button, input")).focus();
}
document.addEventListener("keydown", function (e) {
  if ($ov.hidden) return;
  if (e.key === "Escape") return closeOverlay();
  if (e.key !== "Tab") return;
  // Keep the focus inside the open sheet or dialog.
  var f = $ov.querySelectorAll("button:not([disabled]), input:not([disabled])"), a = document.activeElement;
  if (!f.length) return;
  if (e.shiftKey && a === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
  else if (!e.shiftKey && a === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
});
// The confirming button can lie over the row or button that opened the dialog (short screens): a double tap
// there must not confirm, so that button starts with the pause of fresh().
function dialog(title, text, keep, act, fn) {
  var no = btn(keep, "text", closeOverlay);
  openOverlay(h("div", { class: "overlay", role: "presentation" },
    h("div", { class: "dialog", role: "alertdialog", "aria-modal": "true", "aria-label": title }, h("h2", null, title), h("p", null, text),
      h("div", { class: "actions" }, no, btn(act, "danger", fresh(function () { closeOverlay(); fn(); }))))), no);
}

// ---------- shared pieces ----------
function btn(label, cls, fn, icon) { return h("button", { type: "button", class: "btn " + (cls || ""), onclick: fn }, icon && ic(icon), label); }
function setBusy(b, on) { b.classList.toggle("is-loading", on); b.setAttribute("aria-busy", on ? "true" : "false"); }
function isBusy(b) { return b.classList.contains("is-loading"); }
function callout(kind, icon, title, text, action, cls) {
  return h("div", { class: "callout " + kind + " " + (cls || ""), role: kind === "error" ? "alert" : "status" }, ic(icon),
    h("div", { class: "body" }, h("strong", null, title), text, action));
}
function waitBlock(text) { return h("div", { class: "stack center wait" }, h("div", { class: "spinner" }), text && h("p", { class: "muted" }, text)); }
var fieldNo = 0;
// A labelled input. setErr() switches it to the error look (border, icon, text) and moves the focus there.
function field(o) {
  var id = "f" + (++fieldNo), k;
  var inp = h("input", { id: id, type: o.type || "text", "aria-describedby": id + "h", readOnly: !!o.readOnly });
  for (k in o.attrs) inp.setAttribute(k, o.attrs[k]);
  inp.value = o.value == null ? "" : o.value;
  var help = h("div", { class: "help", id: id + "h" }, o.help);
  var box = h("div", { class: "field" + (o.readOnly ? " is-readonly" : "") }, h("label", { for: id }, o.label), h("div", { class: "control" }, inp), help);
  inp.addEventListener("input", function () { if (box.classList.contains("is-error")) box.setErr(""); });
  if (o.onenter) inp.addEventListener("keydown", function (e) { if (e.key === "Enter") o.onenter(); });
  box.inp = inp;
  box.setHelp = function (t) { o.help = t; if (!box.classList.contains("is-error")) { clear(help); add(help, t); } };
  box.setErr = function (msg) {
    box.classList.toggle("is-error", !!msg);
    if (msg) inp.setAttribute("aria-invalid", "true"); else inp.removeAttribute("aria-invalid");
    clear(help);
    add(help, msg ? [ic("circle-alert"), msg] : o.help);
    if (msg) inp.focus();
  };
  return box;
}
// Four cells driven by one invisible numeric input lying over them.
function pinBox(o) {
  var cells = [0, 1, 2, 3].map(function () { return h("span"); });
  var inp = h("input", { type: "text", inputmode: "numeric", pattern: "[0-9]*", maxlength: "4", autocomplete: "off", "aria-label": "PIN, 4 digits" });
  var box = h("div", { class: "pin" }, cells, inp);
  function draw() {
    var n = inp.value.length;
    cells.forEach(function (c, i) { c.className = i < n ? "on" : i === n && !inp.disabled ? "cur" : ""; });
  }
  inp.addEventListener("input", function () {
    inp.value = inp.value.replace(/\D/g, "").slice(0, 4);
    box.classList.remove("is-error");
    draw();
    if (inp.value.length === 4 && o.onfull) o.onfull(inp.value);
  });
  if (o.onenter) inp.addEventListener("keydown", function (e) { if (e.key === "Enter") o.onenter(); });
  box.inp = inp;
  box.reset = function (err) { inp.value = ""; box.classList.toggle("is-error", !!err); draw(); };
  box.lock = function (on) { inp.disabled = on; draw(); };
  draw();
  return box;
}
function pinMsg(text) { return h("p", { class: "pin-msg", "aria-live": "polite" }, text); }
function setPinMsg(el, text, err) { el.className = "pin-msg" + (err ? " err" : ""); clear(el); add(el, [err && ic("circle-alert"), text]); }
// Portions 1 to 5; the end buttons switch off at the limits. Updated in place so the value is announced.
function stepper(get, set) {
  var val = h("span", { class: "val num", "aria-live": "polite" });
  var less = h("button", { type: "button", class: "icon-btn", "aria-label": "One portion less", onclick: function () { move(-1); } }, ic("minus"));
  var more = h("button", { type: "button", class: "icon-btn", "aria-label": "One portion more", onclick: function () { move(1); } }, ic("plus"));
  function draw() { var v = get(); val.textContent = v; less.disabled = v <= 1; more.disabled = v >= 5; }
  function move(d) { set(Math.min(5, Math.max(1, get() + d))); draw(); }
  draw();
  return h("div", { class: "stepper" }, less, val, more);
}
function portionRow(get, set) { return h("div", { class: "portion" }, h("span", { class: "plabel" }, "Portions"), stepper(get, set)); }
var TABS = [["house", "Home", "#/"], ["calendar-clock", "Schedule", "#/schedule"], ["history", "Log", "#/log"], ["settings", "Settings", "#/settings"]];
function nav(cur) {
  return h("nav", { class: "bottom-nav", "aria-label": "Main" }, TABS.map(function (t, i) {
    return h("a", { href: t[2], "aria-current": i === cur ? "page" : null }, h("span", { class: "ind" }, ic(t[0])), t[1]);
  }));
}
function rootBar(title) { return h("header", { class: "topbar root" }, h("h1", { class: "title" }, title)); }
// tag: "span" where the screen's h1 is its own headline (direct Home).
function backBar(title, to, tag) {
  var b = typeof to === "string" ? h("a", { class: "icon-btn", href: to, "aria-label": "Back" }, ic("arrow-left"))
    : h("button", { type: "button", class: "icon-btn", "aria-label": "Back", onclick: to }, ic("arrow-left"));
  return h("header", { class: "topbar" }, b, h(tag || "h1", { class: "title" }, title));
}

// ---------- boot (SPEC 11) ----------
function leaveApp() {
  S.app = false;
  appGen++;
  clearTimeout(S.pt);
  clearTimeout(S.heldT);
  S.busy = S.held = S.direct = S.fresh = S.own = false;
  S.back = null;
  S.wait = [];
  view = null;
  closeOverlay();
  hideSnack();
}
function boot(quiet) {
  leaveApp();
  if (!quiet) mount("", h("div", { class: "screen-error" }, h("div", { class: "spinner" })));
  var g = gen;
  api("GET", "/api/hello").then(function (r) {
    if (g !== gen) return;
    if (!r.ok || !r.data.mode) {
      if (!quiet) mount("", h("div", { class: "screen-error" }, ic("wifi-off"), h("h2", null, "Can't reach the feeder"),
        h("p", null, "Check that it's plugged in and that your phone is on your home WiFi. Trying again every few seconds.")));
      return later(3000, function () { boot(true); });
    }
    S.hello = r.data;
    if (r.data.lock_s > 0) S.lockEnd = Date.now() + r.data.lock_s * 1000;
    start();
  });
}
function start() {
  var H = S.hello, c = H.connect || {}, cs = c.state;
  var bad = cs === "wrong_password" || cs === "not_found" || cs === "failed";
  if (cs === "connected") return doneScreen(c.ssid, c.ip, H.host);
  if (cs === "connecting") {
    W = newWiz();
    W.ssid = c.ssid;
    W.repick = H.mode !== "setup";
    connecting();
    return pollConnect(Date.now());
  }
  if (H.mode === "setup") {
    sendTime(true);
    W = newWiz();
    if (!bad) return wizScan();
    // A reload after a failed attempt: the wizard's answers are gone, so say what happened and start at step 1.
    W.ssid = c.ssid;
    W.fail = cs;
    return cs === "wrong_password" ? wizPassword(wrongPw()) : wizScan();
  }
  if (H.mode === "fallback" && H.via_ap) {
    // With the clock lost the screen has to know whether the feeder took the time before it says anything
    // about the schedule, so it waits for that answer (the spinner of boot() is still up).
    if (H.clock_ok) sendTime(true);
    else { var g = gen; return sendTime(true, function () { if (g === gen) fallback(bad ? c : null); }); }
    return fallback(bad ? c : null);
  }
  if (H.authed) return startApp();
  pinScreen(startApp);
}

// ---------- setup wizard ----------
var WIFI_T = "Connect the feeder to your WiFi", WIFI_L = "Pick your home WiFi. The feeder uses it so you can reach it from your phone.";
function newWiz() { return { nets: null, ssid: "", password: "", secure: true, show: false, pet: S.hello.pet || "", pin: "", repick: false, fail: null }; }
// The re-pick from the fallback screen reuses the WiFi and Connecting steps without the "Step n of 4" header.
function stepNo(n) { return W.repick ? 0 : n; }
function wizFrame(step, title, lead, body, foot, banner) {
  mount("wizard", [
    step ? h("div", { class: "steps", role: "img", "aria-label": "Step " + step + " of 4" }, [1, 2, 3, 4].map(function (i) { return h("span", { class: i <= step ? "on" : "" }); })) : null,
    h("main", { class: "content" }, h("div", null, h("p", { class: "eyebrow" }, step ? "Step " + step + " of 4" : "PetFeeder setup"), h("h1", null, title), h("p", { class: "lead" }, lead)), banner, body),
    foot && h("div", { class: "foot" }, foot)]);
}
function wizScan(fresh) {
  wizFrame(stepNo(1), WIFI_T, WIFI_L, waitBlock("Looking for WiFi networks\u2026"));
  var g = gen;
  // A fresh scan blocks the feeder for 2 to 4 seconds, so this one request gets a longer timeout.
  api("GET", "/api/wifi/scan" + (fresh ? "?fresh=1" : ""), undefined, 10000).then(function (r) {
    if (g !== gen) return;
    W.nets = Array.isArray(r.data.networks) ? r.data.networks : [];
    wizList();
    if (!r.ok) snack(NO_ANSWER + " Scan again.");
  });
}
function toList() { if (W.nets) wizList(); else wizScan(); }
function wizList() {
  var other = btn("My WiFi isn't listed", "text block", wizOther);
  var back = W.repick && btn("Back", "text block", function () { fallback(); });
  var note = W.fail && W.fail !== "wrong_password" ? callout("error", "wifi-off", "Couldn't connect to " + W.ssid, "The signal is too weak here. Move the feeder closer to your router or choose another WiFi.") : null;
  function again(cls) { return btn("Scan again", cls + " block", function () { wizScan(true); }, "rotate-cw"); }
  if (!W.nets.length) {
    return wizFrame(stepNo(1), WIFI_T, WIFI_L, h("div", { class: "empty inset" }, ic("wifi-off"), h("h2", null, "No WiFi found"),
      h("p", null, "Move the feeder closer to your router, then scan again. The feeder only sees 2.4 GHz networks.")), [again(""), other, back], note);
  }
  wizFrame(stepNo(1), WIFI_T, WIFI_L, h("div", { class: "group" }, h("ul", { class: "list" }, W.nets.map(function (n) {
    var bars = n.rssi >= -60 ? "wifi" : n.rssi >= -75 ? "wifi-high" : "wifi-low";
    return h("li", null, h("button", { type: "button", class: "list-item", onclick: function () { pick(n); } }, ic(bars),
      h("span", { class: "text" }, h("span", { class: "truncate" }, String(n.ssid))),
      n.secure ? ic("lock") : null, h("span", { class: "sr" }, n.secure ? "Needs a password" : "No password")));
  }))), [other, again("outline"), back], note);
}
function pick(n) {
  W.ssid = String(n.ssid);
  W.secure = !!n.secure;
  W.password = "";
  W.fail = null;
  // Open networks have no password step.
  if (W.secure) wizPassword(); else afterWifi();
}
function pwErr(p) { return p.length < 8 ? "WiFi passwords have at least 8 characters" : p.length > 63 ? "WiFi passwords have at most 63 characters" : ""; }
function wrongPw() { return W.ssid + " didn't accept this password. Check capital letters and try again."; }
var PW_ATTRS = { autocomplete: "off", autocapitalize: "none", autocorrect: "off", spellcheck: "false", maxlength: "63" };
function wizPassword(err) {
  var f = field({ label: "WiFi password", type: W.show ? "text" : "password", value: W.password, help: "At least 8 characters", attrs: PW_ATTRS, onenter: next });
  var show = h("label", { class: "check" }, h("input", { type: "checkbox", checked: W.show, onchange: function (e) { W.show = e.target.checked; f.inp.type = W.show ? "text" : "password"; } }), "Show password");
  function next() {
    var e = pwErr(f.inp.value);
    if (e) return f.setErr(e);
    W.password = f.inp.value;
    W.fail = null;
    afterWifi();
  }
  // Everything else is already answered when the feeder refused the password, so the button goes straight back to connecting.
  wizFrame(stepNo(1), "Password for " + W.ssid, "It's usually on a sticker on your router.", [f, show],
    [btn(err && (W.pin || W.repick) ? "Try again" : "Next", "block", next), btn("Choose another WiFi", "text block", toList)]);
  if (err) f.setErr(err); else f.inp.focus();
}
function wizOther() {
  var name = field({ label: "WiFi name", help: "Capital letters matter", attrs: { autocomplete: "off", autocapitalize: "none", autocorrect: "off", spellcheck: "false", maxlength: "32" }, onenter: next });
  var pw = field({ label: "Password", type: "password", help: "Leave it empty if the WiFi has no password", attrs: PW_ATTRS, onenter: next });
  function next() {
    var s = name.inp.value, p = pw.inp.value;
    if (!s) return name.setErr("Type the name of your WiFi");
    if (bytes(s) > 32) return name.setErr("WiFi names are at most 32 characters long");
    if (p && pwErr(p)) return pw.setErr(pwErr(p));
    W.ssid = s;
    W.password = p;
    W.secure = !!p;
    W.fail = null;
    afterWifi();
  }
  wizFrame(stepNo(1), WIFI_T, "Type the name exactly as it appears on your other devices.", [name, pw],
    [btn("Next", "block", next), btn("Choose another WiFi", "text block", toList)]);
  name.inp.focus();
}
function afterWifi() {
  if (W.repick) submitWifi("/api/wifi/connect", { ssid: W.ssid, password: W.secure ? W.password : "" });
  else if (W.pin) submitSetup();
  else wizPet();
}
function wizPet(err) {
  var f = field({ label: "Pet's name", value: W.pet, help: "Up to 24 characters", attrs: { maxlength: "24", autocomplete: "off" }, onenter: next });
  function next() {
    var v = f.inp.value.trim();
    if (!v) return f.setErr("Enter your pet's name, for example Milo");
    W.pet = v;
    if (W.pin) submitSetup(); else wizPin();
  }
  wizFrame(2, "Who is this feeder for?", "The name appears in the app. The timezone keeps feed times right.",
    [f, field({ label: "Timezone", value: tzLabel(phoneTz(), phoneOff()), help: "Taken from your phone", readOnly: true })], btn("Next", "block", next));
  if (err) f.setErr(err); else f.inp.focus();
}
function wizPin() {
  var msg = pinMsg("Use the number keys");
  // The short wait lets the fourth dot show before the screen changes.
  var box = pinBox({ onfull: function (v) { later(180, function () { wizPin2(v); }); }, onenter: next });
  function next() { if (box.inp.value.length === 4) wizPin2(box.inp.value); else setPinMsg(msg, "Type all 4 digits", true); }
  W.pin = "";
  wizFrame(3, "Choose a PIN", "4 digits. Each phone asks for it once, so guests on your WiFi can't feed " + W.pet + " or change settings.", [box, msg], btn("Next", "block", next));
  box.inp.focus();
}
function wizPin2(first, err) {
  var msg = pinMsg("");
  var box = pinBox({ onfull: function (v) { if (v !== first) wizPin2(first, true); else setPinMsg(msg, ""); }, onenter: next });
  function next() {
    var v = box.inp.value;
    if (v.length < 4) return setPinMsg(msg, "Type all 4 digits", true);
    if (v !== first) return wizPin2(first, true);
    W.pin = v;
    submitSetup();
  }
  wizFrame(3, "Repeat the PIN", "Type the same 4 digits again to make sure.", [box, msg],
    [btn("Finish setup", "block", next), err && btn("Start over with a new PIN", "text block", wizPin)]);
  if (err) { box.reset(true); setPinMsg(msg, "Those didn't match. Type your PIN again.", true); }
  box.inp.focus();
}
function submitSetup() {
  submitWifi("/api/setup", { ssid: W.ssid, password: W.secure ? W.password : "", pet: W.pet, tz: phoneTz(), tz_offset_min: phoneOff(), pin: W.pin, now: Math.floor(Date.now() / 1000) });
}
function submitWifi(path, body) {
  connecting();
  var g = gen;
  api("POST", path, body).then(function (r) {
    if (g !== gen) return;
    if (r.ok) return pollConnect(Date.now());
    if (r.status === 409) return boot();
    var f = r.status === 400 ? String(r.data.field) : "";
    if (f === "ssid") { wizOther(); return snack("The feeder can't use this WiFi name. Check it and try again."); }
    if (f === "password") return wizPassword("The feeder can't use this password. Check it and try again.");
    if (f === "pet") return wizPet("The feeder can't use this name. Try a shorter one.");
    if (f === "pin") { wizPin(); return snack("The feeder didn't accept this PIN. Choose another."); }
    if (W.repick) return fallback({ state: "", ssid: W.ssid });
    retryScreen(r.status ? "The feeder didn't accept the setup" : "The feeder didn't answer",
      r.status ? "Check the date and time on your phone, then try again." : "Check that your phone is still on " + apName() + ", then try again.");
  });
}
function connecting() {
  W.late = h("div", { "aria-live": "polite" });
  wizFrame(stepNo(4), "Connecting to " + W.ssid, "This takes up to 30 seconds. Keep this page open.",
    [waitBlock("Joining your WiFi\u2026"), h("p", { class: "footnote" }, "If this page closes, join " + W.ssid + " and open " + hostName()), W.late]);
}
// The attempt starts a second after the 202, so the first look comes 2 s later. Polls that fail are not errors:
// the feeder's own WiFi drops for a moment when it joins the home network.
function pollConnect(t0) {
  later(2000, function () {
    var g = gen;
    api("GET", "/api/wifi/status").then(function (r) {
      if (g !== gen) return;
      var s = r.ok ? r.data.state : "";
      if (s === "connected") return doneScreen(r.data.ssid || W.ssid, r.data.ip, r.data.host);
      if (s === "wrong_password" || s === "not_found" || s === "failed") return connectFailed(s);
      // "idle" is never answered while an attempt runs or after one ended: the feeder restarted and forgot it.
      if (s === "idle") return boot();
      if (Date.now() - t0 > 45000 && !W.late.firstChild) {
        add(W.late, callout("info", "wifi", "Still waiting for the feeder", "Join " + apName() + " again, or if your phone is back on your home WiFi open " + hostName()));
      }
      pollConnect(t0);
    });
  });
}
function connectFailed(s) {
  if (W.repick) return fallback({ state: s, ssid: W.ssid });
  W.fail = s;
  if (s === "wrong_password") return wizPassword(wrongPw());
  if (!W.pin) return toList();
  retryScreen("The signal is too weak here", "Move the feeder closer to your router or choose another WiFi.");
}
function retryScreen(title, text) {
  wizFrame(4, "Couldn't connect to " + W.ssid, "Your settings are saved, so you don't have to type them again.", null,
    [btn("Try again", "block", submitSetup), btn("Choose another WiFi", "outline block", toList)], callout("error", "wifi-off", title, text));
}
function doneScreen(ssid, ip, host) {
  var name = (W && W.pet) || S.hello.pet;
  host = host || hostName();
  leaveApp();
  // On the feeder's own network there is nothing to open yet: the phone has to change WiFi first.
  mount("wizard", [h("main", { class: "content center" }, art(true),
    h("div", null, h("h1", null, (name ? name + "'s feeder" : "The feeder") + " is ready"), h("p", { class: "lead" }, "It's now on " + ssid + " and this setup network will switch off.")),
    h("div", { class: "group pad wide" }, h("ol", { class: "howto" }, h("li", null, "Switch your phone back to ", h("strong", null, ssid), "."), h("li", null, "Open this address and save it to your home screen:")),
      h("div", { class: "addr" }, h("strong", null, host), ip && h("span", { class: "muted" }, "If that doesn't open, use " + ip)))),
    !S.hello.via_ap && h("div", { class: "foot" }, btn("Open PetFeeder", "block", function () { boot(); }))]);
}

// ---------- fallback: configured, but the home WiFi is gone ----------
function fallback(fail) {
  var H = S.hello, ssid = H.wifi_ssid, until = 0, err = null, paused = !H.clock_ok, whose = H.pet ? H.pet + "'s" : "the";
  var since = new Date(Date.now() - (H.offline_s || 0) * 1000), lost = 0, gone = null;
  if (fail) {
    err = fail.state === "wrong_password" ? callout("error", "circle-alert", fail.ssid + " didn't accept the password", "Check capital letters, then choose the WiFi again.")
      : fail.state ? callout("error", "wifi-off", "Couldn't connect to " + fail.ssid, "The signal is too weak here. Move the feeder closer to your router or choose another WiFi.")
      : callout("error", "wifi-off", "The feeder didn't answer", "Check that your phone is still on " + apName() + ", then try again.");
  }
  var again = btn("Try " + ssid + " again", "outline block", function () {
    if (until) return;
    until = Date.now() + 15000;
    setBusy(again, true);
    api("POST", "/api/wifi/retry");
  });
  function here() { fallback(); }
  // Feeding needs no WiFi, only the PIN. The time goes out with the session first (that also restarts a
  // schedule paused by a lost clock). pin: the PIN was just entered on the feeder's own network, which pauses
  // its tries at the saved WiFi (SPEC 7); no WiFi is being chosen here, so the feeder is told to go on with
  // them, at their usual pace: an attempt forced now would disturb this network just when Feed or Stop is
  // needed. Without the PIN nothing was paused and nothing is sent.
  function byHand(pin) {
    var g = gen;
    sendTime(true, function () {
      if (g !== gen) return;
      if (pin) api("POST", "/api/wifi/retry", { force: false });
      startApp(true);
    });
  }
  var hand = btn(feedLabel(H.pet, "by hand"), "text block", function () {
    if (isBusy(hand)) return;
    // A session this page already has (from the clock, a WiFi re-pick or an earlier feed) is enough.
    if (!H.authed) return pinScreen(function () { byHand(true); }, here, "To feed " + (H.pet || "your pet") + " from this phone.");
    setBusy(hand, true);
    byHand();
  }, "hand");
  function setClock() {
    pinScreen(function () {
      var g = gen;
      // The time goes out again, now with the session the PIN gave. Entering the PIN on the feeder's own
      // network also pauses its tries at the saved WiFi (SPEC 7); no WiFi is being chosen here, so ask for one.
      sendTime(true, function () {
        if (g !== gen) return;
        api("POST", "/api/wifi/retry");
        fallback();
      });
    }, here, "To set the feeder's clock and restart " + whose + " schedule.");
  }
  var choose = btn("Choose WiFi again", "block", function () {
    // Always through the PIN: unlocking from the feeder's own network is what pauses its retries (SPEC 7).
    // The session it gives is also what lets this phone set a clock that was lost in a power cut.
    pinScreen(function () { sendTime(true); W = newWiz(); W.repick = true; wizScan(); }, here);
  });
  var head = h("div", null, h("p", { class: "eyebrow" }, "PetFeeder setup"), h("h1", null, "The feeder can't connect to " + ssid),
    // The schedule is only said to be running when there is one that can fire (hello.armed) and the feeder
    // has its clock: without it no scheduled feed is given (SPEC 5).
    h("p", { class: "lead" }, "It keeps trying on its own." + (paused || !H.armed ? "" : " " + (H.pet ? H.pet + "'s schedule" : "The schedule") + " is still running.")));
  var main = h("main", { class: "content" }, head, err,
    paused && callout("info", "clock", "Schedule paused", "The feeder lost its clock in the power cut. Enter your PIN to set it from this phone and restart " + whose + " schedule.",
      h("div", null, btn("Enter PIN", "text", setClock))),
    callout("warning", "wifi-off", H.offline_s == null ? "Offline" : "Offline since " + hm(since.getHours(), since.getMinutes()),
      "If your WiFi is down, there's nothing to do: the feeder reconnects when it's back. If you changed your router or password, choose the WiFi again."));
  mount("wizard", [main, h("div", { class: "foot" }, choose, again, hand)]);
  // The feeder has stopped answering (two looks in a row): on its own network the likeliest reason is a good
  // one, the same as on direct Home. The buttons would only fail, so they are off until it answers again.
  function reach(up) {
    lost = up ? 0 : lost + 1;
    if (up ? !gone : gone || lost < 2) return;
    [choose, again, hand].forEach(function (b) { b.disabled = !up; });
    if (up) { main.removeChild(gone); gone = null; return; }
    gone = callout("error", "wifi-off", "Can't reach the feeder", "If your home WiFi is back, the feeder has switched this network off. Switch your phone back to " +
      ssid + " and open " + hostName() + ". If not, check that the feeder is plugged in and that your phone is still on " + apName() + ".");
    main.insertBefore(gone, head.nextSibling);
  }
  var g = gen;
  // hello has the last word on the link and the clock: wifi/status may still describe a failed re-pick long
  // after the feeder went back to the saved network by itself.
  every(3000, function () {
    api("GET", "/api/hello").then(function (r) {
      if (g !== gen) return;
      var up = r.ok && !!r.data.mode;
      reach(up);
      if (up && r.data.mode === "run") return linkBack(r.data, g);
      if (up && r.data.mode !== "fallback") return boot();
      // Whether this page still has a session ("Feed by hand" asks for the PIN only without one).
      if (up) H.authed = r.data.authed;
      // The clock was set meanwhile (another phone, or this one's PIN): the notice goes, or comes back.
      if (up && !r.data.clock_ok !== paused) { S.hello = r.data; return fallback(fail); }
      // "Still can't connect" is the feeder's word: without an answer nothing is known about its WiFi.
      if (until && Date.now() > until) { until = 0; setBusy(again, false); if (up) snack("Still can't connect to " + ssid + "."); }
    });
  });
}
// The feeder is back on the saved network. wifi/status adds the address, unless it still holds a failed re-pick.
function linkBack(H, g) {
  api("GET", "/api/wifi/status").then(function (r) {
    if (g !== gen) return;
    var st = r.ok && r.data.state === "connected" ? r.data : {};
    S.hello = H;
    doneScreen(H.wifi_ssid, st.ip, st.host);
  });
}

// ---------- PIN ----------
// How long a lock lasts is the feeder's business (60 s at first, longer every time, SPEC 8): the screens count
// down what it reports and name no fixed time. The schedule is only said to keep running when it does: there
// is a feed time that can fire, and the feeder has its clock.
function lockNote(sched, running) {
  return callout("warning", "lock", "Too many wrong tries", "The PIN is locked. Each new lock lasts longer than the last." + (running ? " " + sched + " keeps running." : ""));
}
// From a state answer: is there a scheduled feed that the feeder will give by itself?
function schedRuns(st) { return !!(st && st.clock_ok && st.sched.on && st.sched.feeds.length); }
// lead: the line under the title when the PIN is asked for something else than opening the app.
function pinScreen(then, back, lead) {
  var name = S.hello.pet, msg = pinMsg("Use the number keys"), warn = h("div", { class: "wide" }), pending = false, wasLocked = false, shown = "";
  var box = pinBox({ onfull: submit });
  function tick() {
    var left = (S.lockEnd - Date.now()) / 1000, t;
    if (left > 0) {
      if (!wasLocked) {
        wasLocked = true;
        box.reset();
        box.lock(true);
        add(warn, lockNote(name ? name + "'s schedule" : "The schedule", S.hello.clock_ok && S.hello.armed));
      }
      t = "You can try again in " + mss(left);
      // Written only when it changes: the line is a live region.
      if (t !== shown) setPinMsg(msg, shown = t);
    } else if (wasLocked) {
      wasLocked = false;
      clear(warn);
      box.lock(false);
      setPinMsg(msg, shown = "Use the number keys");
      box.inp.focus();
    }
  }
  function submit(v) {
    if (pending) return;
    pending = true;
    var g = gen;
    api("POST", "/api/unlock", { pin: v }).then(function (r) {
      if (g !== gen) return;
      pending = false;
      if (r.ok && r.data.token) {
        // On the feeder's own network the new session dies with that network (SPEC 8), so a phone that was
        // already signed in keeps the one it has: it must not be asked for the PIN again back on the home WiFi.
        if (!(back && S.hello.authed && getToken())) setToken(r.data.token);
        S.hello.authed = true;
        S.lockEnd = 0;
        return then();
      }
      if (r.status === 409) return boot();
      box.reset(r.status === 401);
      var n = r.data.tries_left;
      if (r.status === 401) setPinMsg(msg, "That PIN isn't right." + (n > 0 ? " " + count(n, n === 1 ? "try" : "trie") + " left." : ""), true);
      else if (r.status === 429) { S.lockEnd = Date.now() + (r.data.lock_s || 60) * 1000; tick(); }
      else setPinMsg(msg, "Couldn't reach the feeder. Try again.", true);
    });
  }
  mount("wizard", [h("main", { class: "content center" }, warn, h("span", { class: "avatar" }, ic("paw-print")),
    h("div", null, h("h1", null, "Enter the PIN"), h("p", { class: "lead" }, lead || (back ? "To change the feeder's WiFi." : "To feed " + (name || "your pet") + " from this phone. You only do this once."))), box, msg),
    // Back sits where the button that led here was (the fallback screen's last one): see fresh().
    h("div", { class: "foot" }, btn("I forgot the PIN", "text block", function () { forgot(then, back, lead); }), back && btn("Back", "text block", fresh(back)))]);
  every(500, tick);
  tick();
  if (!wasLocked) box.inp.focus();
}
function forgot(then, back, lead) {
  mount("", [backBar("Forgot the PIN", function () { pinScreen(then, back, lead); }), h("main", { class: "content page" },
    h("p", { class: "flat" }, "You can set a new PIN at the feeder itself. This needs no tools and keeps " + (S.hello.pet ? S.hello.pet + "'s" : "the") + " schedule and log."),
    h("div", { class: "group pad" }, h("ol", { class: "howto" },
      h("li", null, "Unplug the feeder, plug it back in and wait about 2 seconds. Do this ", h("strong", null, "3 times in a row"), "."),
      h("li", null, "On your phone, join the WiFi named ", h("strong", null, apName()), "."),
      h("li", null, "Follow the setup steps to choose your WiFi and a new PIN."))),
    h("p", { class: "footnote" }, "The old WiFi and PIN keep working until the new setup is finished."))]);
}

// ---------- the tabs: polling and routes ----------
// direct: only Home, on the feeder's own network while the home WiFi is down (the time has just been sent).
function startApp(direct) {
  leaveApp();
  S.app = true;
  S.direct = S.h1 = !!direct;
  // Direct Home opens under the finger that tapped "Feed by hand", with its feed panel on that very spot.
  // Feed starts held (as after a feed, see gotState) and is let go a second after the first state is drawn;
  // S.fresh tells the panel that this is that first draw.
  S.held = S.fresh = !!direct;
  S.st = null;
  S.fails = 0;
  S.offline = false;
  S.sched = S.cfg = S.log = null;
  if (!direct) sendTime(true);
  route();
  poll();
  // Counts the cooldown down between polls and asks again the moment it should be over.
  var a = appGen, t = setInterval(function () {
    if (a !== appGen) return clearInterval(t);
    if (!S.st || S.st.feed.state !== "cooldown" || document.hidden) return;
    if (S.cdEnd <= Date.now() && Date.now() - S.stAt > 900) poll();
    refresh();
  }, 500);
  if (direct) watchLink(a);
}
// Direct Home keeps the fallback screen's watch on hello. Still in fallback: S.hello stays fresh for the way
// Back. On the saved WiFi again: S.back holds what the Done screen needs (wifi/status adds the address), and
// poll() leaves for it once no feed is running. S.backN: only a poll that began after this counts as "now".
function watchLink(a) {
  var t = setInterval(function () {
    if (a !== appGen) return clearInterval(t);
    api("GET", "/api/hello").then(function (r) {
      if (a !== appGen || !r.ok || !r.data.mode) return;
      if (r.data.mode !== "run") { S.back = null; if (r.data.mode === "fallback") S.hello = r.data; return; }
      if (S.back) return;
      S.back = [r.data, {}];
      S.backN = S.pollN;
      api("GET", "/api/wifi/status").then(function (x) {
        if (a === appGen && S.back && x.ok && x.data.state === "connected") S.back[1] = x.data;
      });
    });
  }, 3000);
}
function refresh() { if (S.app && view) view(); }
function poll() {
  if (!S.app || document.hidden) return;
  // A poll already on its way may predate what just happened: follow it with another one at once.
  if (S.busy) { S.again = true; return; }
  clearTimeout(S.pt);
  S.busy = true;
  S.again = false;
  var a = appGen, n = ++S.pollN;
  api("GET", "/api/state").then(function (r) {
    if (a !== appGen) return;
    var ok = !!(r.ok && r.data.feed), due = [], rest = [];
    S.busy = false;
    if (ok) gotState(r.data);
    // Two polls in a row without an answer: keep the last data on screen and say so.
    else if (++S.fails >= 2) S.offline = true;
    refresh();
    S.wait.forEach(function (w) { (w.n < n ? due : rest).push(w); });
    S.wait = rest;
    due.forEach(function (w) { w.fn(ok); });
    // Direct Home, and the feeder is back on the home WiFi: its own network goes away soon, so the Done screen
    // takes over. Never from a feed that is running or being started: Stop has to stay where it is.
    if (S.back && ok && n > S.backN && r.data.feed.state !== "feeding" && !$root.querySelector(".is-loading")) {
      // How the feed just went (said a moment ago, or right now) stays readable on the next screen.
      var m = $sn.querySelector(".msg"), b = S.back;
      m = m && !$sn.querySelector("button") && m.textContent;
      S.hello = b[0];
      doneScreen(b[0].wifi_ssid, b[1].ip, b[1].host);
      if (m) snack(m);
      return;
    }
    S.pt = setTimeout(poll, S.again ? 0 : S.st && S.st.feed.state === "feeding" ? 1000 : 2000);
  });
}
// Runs fn(ok) once a poll that began after this call has been answered and drawn (ok: the feeder answered).
function afterPoll(fn) {
  S.wait.push({ n: S.pollN, fn: fn });
  poll();
}
function gotState(d) {
  var prev = S.st && S.st.feed, f = d.feed, end;
  if (!Array.isArray(d.today)) d.today = [];
  if (!d.sched || !Array.isArray(d.sched.feeds)) d.sched = { on: false, feeds: [] };
  S.st = d;
  S.stAt = Date.now();
  S.fails = 0;
  S.offline = false;
  if (!d.clock_ok) sendTime();
  // "Got it" hides the notice at once; a poll that was already on its way must not bring it back.
  if (!d.notice) S.noticeGone = false;
  end = f.state === "cooldown" ? Date.now() + f.cooldown_s * 1000 : 0;
  if (!end || Math.abs(end - S.cdEnd) > 1500) S.cdEnd = end;
  if (!prev || f.state === "feeding") return;
  if (prev.state === "feeding") {
    // Stop has just turned into Feed (or Test) on the same spot: for a second that button stays off, so a
    // tap that was aimed at Stop cannot start another feed. Stop itself is never held back.
    S.held = true;
    clearTimeout(S.heldT);
    S.heldT = setTimeout(function () { S.held = false; refresh(); }, 1000);
    // The feed that was seen running, not what the feeder reports now: after a restart it has forgotten it.
    feedEnded(d, prev);
  } else if (f.started && (f.started !== prev.started || f.sched_ts !== prev.sched_ts)) feedEnded(d, f);   // came and went between two polls
}
// The log row of a feed: its source and its time (a scheduled feed is filed under its feed time). Rows of feeds
// that were not given never match; the newest wins if there are two.
function feedRow(d, f) {
  var ts = f.source === 1 ? f.sched_ts : f.started, row = null;
  d.today.forEach(function (e) { if (e.src === f.source && e.ts === ts && e.st !== 2 && (!row || e.seq > row.seq)) row = e; });
  return row;
}
// Tells how the feed that just ended went, from its own log row. Without that row nothing is said: guessing
// "it finished" would be wrong after a Stop, a restart of the feeder or a lost clock.
function feedEnded(d, f) {
  var row = feedRow(d, f), name = pet() || "Your pet", n;
  if (f.source === 2) { S.test = { ok: !!row && row.st === 0, size: S.testSize || 0 }; S.testSize = 0; return; }
  if (!row) return;
  n = count(row.req, "portion");
  if (row.st === 0) snack(name + " got " + n);
  else if (row.st === 1) snack("Stopped. " + name + " got about " + qty(row.x10) + " of " + n + ".");
  else snack("The feed stopped because of a problem. " + name + " got about " + qty(row.x10) + " of " + n + ".");
}
function stopFeed() {
  api("POST", "/api/stop").then(function (r) {
    if (r.ok) poll(); else snack("Couldn't stop the feed. " + NO_ANSWER, "Try again", stopFeed);
  });
}
// Shared by Home and Portion size: fills the "x seconds left" line and the bar of a running feed.
function drawProgress(host, f) {
  var bar = host.querySelector(".bar"), pct = Math.max(0, Math.min(100, Math.round(f.pct)));
  // Long feeds (big portions, anti-jam on) run for minutes: "859 seconds" reads badly.
  var s = Math.ceil(f.eta_s), left = s >= 90 ? count(Math.round(s / 60), "minute") : count(s, "second");
  ref(host, "left").textContent = f.eta_s > 0 ? "About " + left + " left" : "Almost done";
  bar.setAttribute("aria-valuenow", pct);
  bar.firstChild.style.width = pct + "%";
}
function progress(title) {
  return [h("div", { class: "feedstatus" }, h("strong", null, title), h("span", { class: "muted", "data-r": "left" })),
    h("div", { class: "bar", role: "progressbar", "aria-label": "Feed progress", "aria-valuemin": "0", "aria-valuemax": "100" }, h("span"))];
}
function banner(box, home) {
  // Direct Home keeps to feeding: the clock notice waits on the feeder for the real Home.
  var D = S.direct, notice = home && !D && !S.offline && S.st && S.st.notice === "clock_reset" && !S.noticeGone;
  keyed(box, S.offline ? "off" + schedRuns(S.st) : notice ? "clock" : D ? "direct" + !!S.back : "", function () {
    if (S.offline) {
      // On the feeder's own network the likeliest reason is a good one: the home WiFi is back and the feeder
      // has switched its network off. "Check your home WiFi" would point the wrong way here.
      return callout("error", "wifi-off", "Can't reach the feeder", D ? "If your home WiFi is back, the feeder has switched this network off. Switch your phone back to " +
        S.hello.wifi_ssid + " and open " + hostName() + ". If not, check that the feeder is plugged in and that your phone is still on " + apName() + "."
        : "Check that it's plugged in and that your phone is on your home WiFi. Trying again every few seconds." +
        (home && schedRuns(S.st) ? " Scheduled feeds still run on their own." : ""), null, "banner");
    }
    if (notice) {
      return callout("info", "clock", "The clock was reset by a power cut", "Scheduled feeds were paused until now. The time has been set from your phone, so the schedule is running again.",
        h("div", null, btn("Got it", "text", function () { S.noticeGone = true; refresh(); api("POST", "/api/notice/dismiss"); })), "banner");
    }
    if (D) {
      // S.back: the feeder is on the home WiFi again and this screen only waits for the running feed.
      return callout("info", "wifi", "Connected straight to the feeder", S.back ? "Your home WiFi is back. You can still stop this feed from here. When it's done, switch your phone back to " +
        S.back[0].wifi_ssid + "." : "Your home WiFi is down. You can feed " + (pet() || "your pet") +
        " and stop a feed from here. Everything else comes back with the WiFi.", null, "banner");
    }
  });
}
var ROUTES = { "": homeScreen, "schedule": scheduleScreen, "log": logScreen, "settings": settingsScreen, "settings/portion": portionScreen,
  "settings/pet": petScreen, "settings/pin": pinChange, "settings/advanced": advancedScreen };
function route() {
  // Direct Home is the only screen there is on the feeder's own network, whatever the address says.
  var p = S.direct ? "" : location.hash.replace(/^#\/?/, "").replace(/\/$/, "");
  closeOverlay();
  // A message about the screen being left would lie over this one's buttons.
  hideSnack();
  view = null;
  view = (ROUTES.hasOwnProperty(p) ? ROUTES[p] : homeScreen)() || null;
  refresh();
  focusH1();
  if (S.flash) { snack(S.flash); S.flash = ""; }
}
// The link or button that led here is gone with the old screen. The focus goes to the new screen's heading,
// which is also what a screen reader then reads, unless the screen has put it somewhere itself.
// Returns whether the screen has its heading yet.
function focusH1() {
  var h1 = $root.querySelector("h1");
  if (h1 && !$root.contains(document.activeElement)) { h1.setAttribute("tabindex", "-1"); h1.focus({ preventScroll: true }); }
  return !!h1;
}
function go(hash, flash) {
  S.flash = flash || "";
  if (location.hash === hash) route(); else location.hash = hash;
}
window.addEventListener("hashchange", function () { if (S.app && !S.direct) route(); });
document.addEventListener("visibilitychange", function () { if (!document.hidden && S.app) { sendTime(true); poll(); } });
// A part of a screen that waits for its own GET: spinner, or a way to ask again.
function loader(what, failed, retry) {
  return failed ? h("div", { class: "empty" }, ic("wifi-off"), h("h2", null, "Couldn't load " + what), h("p", null, NO_ANSWER + " Check that it's plugged in."), btn("Try again", "outline", retry)) : waitBlock();
}

// ---------- Home ----------
// Why a scheduled feed was not given (row.why, SPEC 10.4); a row without the key is "the feeder was off".
var WHY = ["The feeder was off", "Skipped \u00b7 you pressed Stop", "Skipped \u00b7 another feed was running", "Skipped \u00b7 the clock changed"];
function why(e) { return WHY[e.why] || WHY[0]; }
// Turns the state into today's rows and totals. Planned = what was asked for today plus what is still to come.
function todayModel(st) {
  var f = st.feed, feeding = f.state === "feeding", top = 0, logged = {}, m = { rows: [], fed: 0, x10: 0, planned: 0, last: null, approx: false, next: null };
  var es = st.today.slice().sort(function (a, b) { return a.ts - b.ts || a.seq - b.seq; });
  es.forEach(function (e) { if (e.seq > top) top = e.seq; });
  es.forEach(function (e) {
    // The write-ahead row of the feed that is running right now is not a problem and not yet a feed.
    var live = feeding && e.st === 3 && e.seq === top, t = fmtTime(e.ts, e.off), by = e.src === 1 ? "Scheduled" : "Fed by hand";
    if (e.src === 1) logged[e.ts] = 1;
    m.planned += e.req;
    if (live) return m.rows.push([t, count(e.req, "portion"), by + " \u00b7 feeding now", "later"]);
    if (e.st === 2) return m.rows.push([t, "Missed", why(e), "missed"]);
    if (e.x10 > 0) { m.fed++; m.x10 += e.x10; m.last = e; }
    if (e.st === 0) return m.rows.push([t, count(e.req, "portion"), by, "done"]);
    m.approx = true;
    m.rows.push([t, "About " + qty(e.x10) + " of " + count(e.req, "portion"), e.st === 1 ? "Stopped early" : "Stopped by a problem", "stopped"]);
  });
  var l = st.now + st.off * 60, day0 = st.now - ((l % 86400) + 86400) % 86400;
  if (st.clock_ok && st.sched.on) st.sched.feeds.forEach(function (p) {
    var occ = day0 + p[0] * 60;
    // Still to come today, or due a moment ago and waiting for the running feed to end.
    if (logged[occ] || !(occ > st.now || (feeding && occ > st.now - 600))) return;
    m.planned += p[1];
    m.rows.push([fmtMin(p[0]), count(p[1], "portion"), "Scheduled", m.next == null ? "next" : "later"]);
    if (m.next == null) m.next = p[0];
  });
  return m;
}
function todayRow(r) {
  var k = r[3];
  return h("li", { class: "list-item" + (k === "next" || k === "later" ? " next" : k === "missed" ? " missed" : "") }, h("span", { class: "time num" }, r[0]),
    h("span", { class: "text" }, h("span", null, r[1]), h("span", null, r[2])),
    k === "done" ? ic("check") : k === "next" ? h("span", { class: "tag next-tag" }, "Next") : k === "missed" ? ic("circle-alert") : k === "stopped" ? ic("square") : null);
}
function homeScreen() {
  var D = S.direct, conn = h("span"), ban = h("div"), hero = h("section", { class: "hero" }), today = h("div"), panel = h("section", { class: "feedpanel", hidden: true });
  // Direct: Back to the fallback screen instead of the tabs. The headline below stays the screen's one h1.
  // Not while a feed runs: Stop is on this screen only (the fallback screen has none, and once the home WiFi is
  // back it leads on to a screen without any button). The control is switched off in drawPanel as well.
  function running() { return !!S.st && S.st.feed.state === "feeding" && !S.offline; }
  var bar = D ? backBar("Feed by hand", function () { if (running()) return; leaveApp(); fallback(); focusH1(); }, "span")
    : h("header", { class: "topbar root" }, h("span", { class: "title" }, "PetFeeder"), conn);
  mount("home" + (D ? " direct" : ""), [bar, ban, h("main", { class: "content" }, hero, today), panel, !D && nav(0)]);
  function feed(b) {
    if (isBusy(b)) return;
    var was = S.st && S.st.feed.started;
    setBusy(b, true);
    S.own = true;
    api("POST", "/api/feed", { portions: S.portions }).then(function (r) {
      var e = r.data.error;
      if (r.status && !r.ok && e !== "cooldown") snack(e === "busy" ? "The feeder is busy with another feed." : "The feeder didn't accept this feed.");
      // The button stays busy until the state that follows this answer is on screen: a second tap before that
      // would be refused as "busy" because of the owner's own feed.
      afterPoll(function (ok) {
        var f = S.st && S.st.feed;
        setBusy(b, false);
        S.own = false;
        // No answer is not "not started": complain only if no feed is running or has run since the tap.
        if (!r.status && !(ok && f && (f.state === "feeding" || f.started !== was))) snack("Couldn't start the feed. " + NO_ANSWER);
      });
    });
  }
  return function () {
    var st = S.st, name = pet();
    keyed(conn, S.offline ? "off" : "on", function () {
      conn.className = "conn" + (S.offline ? " off" : "");
      return S.offline ? [ic("wifi-off"), "Not connected"] : [ic("wifi"), hostName()];
    });
    banner(ban, true);
    if (!st) return keyed(hero, "wait", function () { return S.offline ? null : waitBlock(); });
    // Until the clock is set (this page sets it within a poll or two) the feeder cannot say what happened today.
    if (!st.clock_ok && !S.offline) { keyed(hero, "clock", function () { return waitBlock("Setting the feeder's clock\u2026"); }); keyed(today, "", function () {}); }
    else drawToday(st, name);
    drawPanel(st, name);
    // Direct Home is entered before its headline exists (route() found none): the focus goes there now.
    if (S.h1 && focusH1()) S.h1 = false;
  };
  function drawToday(st, name) {
    var m = todayModel(st), d = new Date((st.now + st.off * 60) * 1000);
    var got = Math.round(m.x10 / 10), plan = Math.min(40, Math.max(got, m.planned));
    var sub = m.fed ? (m.approx ? "About " : "") + given(m.x10) + " so far \u00b7 " + (S.offline ? "as of " + fmtTime(st.now, st.off) : "last at " + fmtTime(m.last.ts, m.last.off))
      : S.offline ? "As of " + fmtTime(st.now, st.off) : m.next != null ? "First feed at " + fmtMin(m.next) : st.sched.on ? "No more feeds planned today" : "";
    keyed(hero, JSON.stringify([d.getUTCDate(), name, m.fed, got, plan, sub]), function () {
      var who = name || "Your pet", times = m.fed === 1 ? "once" : m.fed === 2 ? "twice" : m.fed + " times";
      return [h("p", { class: "eyebrow" }, DAYS[d.getUTCDay()] + ", " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()]),
        m.fed ? h("h1", null, who + " was fed ", h("em", null, times), " today") : h("h1", null, who + " hasn't eaten yet today"),
        plan ? h("div", { class: "kibbles", role: "img", "aria-label": got + " of " + plan + " planned portions given" },
          Array.apply(null, Array(plan)).map(function (_, i) { return h("span", { class: i < got ? "" : "off" }); })) : null,
        h("p", { class: "sub" }, sub)];
    });
    keyed(today, JSON.stringify([m.rows, st.sched.on, name]), function () {
      if (!m.rows.length && st.sched.on) return null;
      return h("section", { class: "today" }, h("h2", { class: "sec" }, "Today"), m.rows.length ? h("ul", { class: "list" }, m.rows.map(todayRow)) : null,
        !st.sched.on && [h("p", { class: "sub" }, "The schedule is off, so " + (name || "your pet") + " is only fed when you tap Feed now."), !D && h("a", { class: "btn text", href: "#/schedule" }, "Open schedule")]);
    });
  }
  function drawPanel(st, name) {
    // Stop stays available while a feed runs, reachable or not: it is the only safeguard against a mistaken tap.
    var f = st.feed, mode = f.state === "feeding" ? "feeding" : S.offline ? "off" : f.state === "cooldown" ? "cooldown" : "idle";
    var label = feedLabel(name, "now");
    panel.hidden = false;
    keyed(panel, mode + (mode === "feeding" ? [f.source, f.portions, f.sched_ts] : label), function () {
      if (mode === "feeding") {
        // Stop is never held back, except for the blink of fresh() where it has just come up under a finger
        // that was aimed at something else: it replaced this page's own busy Feed button (the second tap of
        // a double tap would end the feed at nothing), or direct Home has just opened ("Feed by hand" was here).
        return [progress(f.source === 1 ? fmtTime(f.sched_ts, st.off) + " feed \u00b7 " + count(f.portions, "portion") + "\u2026" : (f.source === 2 ? "Testing " : "Feeding ") + count(f.portions, "portion") + "\u2026"),
          btn("Stop", "block danger feed", S.own || S.fresh ? fresh(stopFeed) : stopFeed, "square")];
      }
      var b = h("button", { type: "button", class: "btn block feed", "data-f": "feed", disabled: mode !== "idle", onclick: function () { feed(b); } }, ic("paw-print"), h("span", { "data-r": "lbl" }, label));
      return [portionRow(function () { return S.portions; }, function (v) { S.portions = v; }), b,
        mode === "cooldown" ? h("p", { class: "footnote" }, "A short pause between feeds protects the motor.") : mode === "off" ? h("p", { class: "footnote" }, "Feed now works again once the feeder is reachable.") : null];
    });
    if (mode === "feeding") drawProgress(panel, f);
    if (mode === "cooldown") ref(panel, "lbl").textContent = "Ready in " + mss((S.cdEnd - Date.now()) / 1000);
    // In place, never by rebuilding: the button may be under a finger (see gotState for the hold).
    if (mode === "idle") panel.querySelector('[data-f="feed"]').disabled = S.held;
    if (D) bar.firstChild.disabled = running();
    // The first draw of direct Home (see startApp): from here the hold on Feed has one more second.
    if (S.fresh) {
      S.fresh = false;
      clearTimeout(S.heldT);
      S.heldT = setTimeout(function () { S.held = false; refresh(); }, 1000);
    }
  }
}

// ---------- Schedule ----------
// then(): runs when the answer is in, whatever it was, unless something newer has replaced this request.
function loadSched(then) {
  var a = appGen, seq = S.schedSeq;
  S.schedErr = false;
  api("GET", "/api/schedule").then(function (r) {
    // A change made while this was on its way is newer than the answer.
    if (a !== appGen || seq !== S.schedSeq) return;
    if (r.ok && Array.isArray(r.data.feeds)) S.sched = S.schedOk = r.data; else S.schedErr = true;
    refresh();
    if (then) then();
  });
}
function schedMsg(r) {
  return r.data.error === "duplicate_time" ? "There's already a feed at that time." : r.data.error === "too_many" ? "You have all 6 feed times. Remove one to add another." : "The feeder didn't accept this change.";
}
// A feed is known by its time (the feeder allows one feed per time). S.sched is replaced by every answer of
// the feeder, so neither the object of a feed nor its place in the list says which feed is meant.
function feedAt(sc, t) {
  for (var i = 0; i < sc.feeds.length; i++) if (sc.feeds[i].t === t) return i;
  return -1;
}
function byTime(a, b) { return a.t - b.t; }
function schedSig(sc) { return JSON.stringify([!!sc.on, sc.feeds.slice().sort(byTime).map(function (x) { return [x.t, x.p, !!x.on]; })]); }
var SCHED_GONE = "This feed time has changed. Check the list and try again.";
// The feed that a change was about is not in the schedule any more (removed or moved from another phone):
// nothing is sent, the screen shows what the feeder has.
function schedGone() {
  S.schedSeq++;
  loadSched();
  snack(SCHED_GONE);
}
// A PUT without an answer may still have reached the feeder, so it is neither "saved" nor "not saved". Nothing
// is shown as fact until the feeder has said what it holds; only then the change is confirmed or offered again.
function schedUnknown(change, done, sent) {
  S.schedSeq++;
  S.sched = null;
  refresh();
  loadSched(function () {
    if (S.sched && schedSig(S.sched) === schedSig(sent)) { if (done) done(); return; }
    saveFailed(function () { changeSched(change, done); });
  });
}
// Applies a change at once and takes it back if the feeder refuses. change(sc) builds the whole new schedule
// from the one given, or returns null when its feed is gone: a retry therefore starts from the schedule as it
// is then, never from a list captured earlier.
// Changes can overlap (two switches flipped quickly). Each PUT carries the whole schedule as the screen shows it,
// so only the answer to the newest one may replace what is on screen: an older answer would bring a switch
// back for a moment, and the next tap would then save that stale list.
function changeSched(change, done) {
  var next, seq;
  // Asked for while the schedule is being read again (Undo or Try again in a message): read first.
  if (!S.sched) return loadSched(function () { if (S.sched) changeSched(change, done); });
  next = change(S.sched);
  if (!next) return schedGone();
  seq = ++S.schedSeq;
  S.sched = { on: next.on, feeds: next.feeds, max: S.sched.max };
  refresh();
  api("PUT", "/api/schedule", next).then(function (r) {
    var ok = r.ok && Array.isArray(r.data.feeds);
    if (ok) S.schedOk = r.data;
    if (seq !== S.schedSeq) { if (ok && done) done(); return; }
    if (ok) { S.sched = r.data; refresh(); if (done) done(); return; }
    if (r.status !== 400) return schedUnknown(change, done, next);
    S.sched = S.schedOk;                    // refused: back to what the feeder last confirmed
    refresh();
    snack(schedMsg(r));
  });
}
// t0: the time of the feed to edit, or -1 for a new one.
function feedSheet(t0) {
  var k = t0 < 0 ? -1 : feedAt(S.sched, t0), cur = k < 0 ? null : S.sched.feeds[k], p = cur ? cur.p : 1, t = cur ? cur.t : 720, st = S.st;
  if (t0 >= 0 && !cur) return;
  // A new feed time starts at the next full hour on the feeder's clock.
  if (!cur && st && st.clock_ok) t = (Math.floor(((st.now + st.off * 60) % 86400 + 86400) % 86400 / 3600) + 1) % 24 * 60;
  var f = field({ label: "Time", type: "time", value: two(Math.floor(t / 60)) + ":" + two(t % 60), help: "Every day at this time", onenter: save });
  var saveB = btn("Save", "block", save), title = cur ? "Edit feed time" : "Add a feed time";
  // The edit as a change of whatever the schedule is by then: the feed is looked up by its time again.
  function edit(nt, np) {
    return function (sc) {
      var feeds = sc.feeds.slice(), i = cur ? feedAt(sc, cur.t) : -1;
      if (cur && i < 0) return null;
      if (cur) feeds[i] = { t: nt, p: np, on: feeds[i].on }; else feeds.push({ t: nt, p: np, on: true });
      feeds.sort(byTime);
      return { on: sc.on, feeds: feeds };
    };
  }
  function save() {
    var m = /^(\d\d):(\d\d)/.exec(f.inp.value), nt, change, next, seq;
    if (isBusy(saveB)) return;
    if (!m) return f.setErr("Pick a time for this feed");
    nt = Number(m[1]) * 60 + Number(m[2]);
    change = edit(nt, p);
    next = S.sched && change(S.sched);
    if (!next) { closeOverlay(); return schedGone(); }
    setBusy(saveB, true);
    // An answer that is still on its way (a switch flipped just before, the list loading) is older than this.
    seq = ++S.schedSeq;
    api("PUT", "/api/schedule", next).then(function (r) {
      setBusy(saveB, false);
      if (r.ok && Array.isArray(r.data.feeds)) {
        S.schedOk = r.data;
        if (seq === S.schedSeq) S.sched = r.data;
        closeOverlay();
        refresh();
        // The row that opened the sheet was rebuilt, under its new time if that changed.
        return focusF("row" + nt);
      }
      if (r.data.error === "duplicate_time") return f.setErr("There's already a feed at " + fmtMin(nt) + ". Pick another time.");
      if (r.status === 400 && r.data.error !== "too_many") return f.setErr("The feeder can't use this time. Pick another one.");
      closeOverlay();
      if (r.status === 400) return snack(schedMsg(r));
      if (seq === S.schedSeq) schedUnknown(change, null, next);
    });
  }
  function remove() {
    var ct = cur.t;
    closeOverlay();
    // Reversible, so no confirmation. Undo puts back this one feed: switches flipped since then stay as they are.
    changeSched(function (sc) {
      return feedAt(sc, ct) < 0 ? null : { on: sc.on, feeds: sc.feeds.filter(function (x) { return x.t !== ct; }) };
    }, function () {
      snack(fmtMin(ct) + " feed removed", "Undo", function () {
        changeSched(function (sc) {
          return { on: sc.on, feeds: sc.feeds.filter(function (x) { return x.t !== ct; }).concat([cur]).sort(byTime) };
        });
      });
    });
    // Its row is gone; the button that adds one is the nearest thing left.
    focusF("add");
  }
  var sheet = h("div", { class: "sheet stack", role: "dialog", "aria-modal": "true", "aria-label": title }, h("h2", null, title), f,
    portionRow(function () { return p; }, function (v) { p = v; }), saveB, btn("Cancel", "text block", closeOverlay),
    cur && btn("Remove this feed time", "danger-text block", remove, "trash-2"));
  openOverlay(h("div", { class: "overlay sheet-overlay", onclick: function (e) { if (e.target === e.currentTarget) closeOverlay(); } }, sheet), f.inp);
}
function scheduleScreen() {
  var ban = h("div"), main = h("main", { class: "content page" });
  mount("", [rootBar("Schedule"), ban, main, nav(1)]);
  loadSched();
  return function () {
    var sc = S.sched, off = S.offline, name = pet() || "your pet";
    banner(ban);
    main.className = "content page" + (off && sc ? " is-dim" : "");
    if (off && sc) main.setAttribute("aria-disabled", "true"); else main.removeAttribute("aria-disabled");
    if (!sc) return keyed(main, "load" + S.schedErr, function () { return loader("the schedule", S.schedErr, function () { loadSched(); }); });
    keyed(main, JSON.stringify(sc) + off + name, function () {
      var feeds = sc.feeds, max = sc.max || 6, on = feeds.filter(function (x) { return x.on; }), sum = 0;
      on.forEach(function (x) { sum += x.p; });
      if (!feeds.length) {
        return h("div", { class: "empty" }, art(false), h("h2", null, "No feed times yet"),
          h("p", null, "Add the times " + name + " should eat and the feeder takes care of it every day, even when your phone is away."),
          h("button", { type: "button", class: "btn", "data-f": "add", disabled: off, onclick: function () { feedSheet(-1); } }, "Add a feed time"));
      }
      return [h("div", { class: "group" }, h("div", { class: "list-item" },
          h("span", { class: "text" }, h("span", null, "Feed on schedule"), h("span", null, !sc.on ? "Off. " + (pet() || "Your pet") + " is only fed when you tap Feed now."
            : on.length ? count(on.length, "feed") + ", " + count(sum, "portion") + " a day" : "No feed time is switched on")),
          h("label", { class: "switch" }, h("input", { type: "checkbox", checked: !!sc.on, disabled: off, "aria-label": "Feed on schedule", "data-f": "on",
            onchange: function (e) { var v = e.target.checked; changeSched(function (c) { return { on: v, feeds: c.feeds }; }); } })))),
        h("div", null, h("h2", { class: "sec" }, feeds.length + " of " + max + " feed times"), h("div", { class: "group" }, h("ul", { class: "list" }, feeds.map(function (x) {
          var t = fmtMin(x.t);
          return h("li", { class: "list-item" + (sc.on ? "" : " is-dim") },
            h("button", { type: "button", class: "text rowbtn", disabled: off, "data-f": "row" + x.t, "aria-label": "Edit the " + t + " feed, " + count(x.p, "portion"), onclick: function () { feedSheet(x.t); } },
              h("span", { class: "time num" }, t), h("span", null, count(x.p, "portion") + " \u00b7 every day")),
            h("label", { class: "switch" }, h("input", { type: "checkbox", checked: !!x.on, disabled: off, "aria-label": t + " feed on", "data-f": "sw" + x.t, onchange: function (e) {
              var v = e.target.checked;
              changeSched(function (c) {
                return feedAt(c, x.t) < 0 ? null : { on: c.on, feeds: c.feeds.map(function (y) { return y.t === x.t ? { t: y.t, p: y.p, on: v } : y; }) };
              });
            } })));
        })))),
        h("button", { type: "button", class: "btn outline block", "data-f": "add", disabled: off || feeds.length >= max, onclick: function () { feedSheet(-1); } }, ic("plus"), "Add a feed time"),
        feeds.length >= max && h("p", { class: "footnote" }, "You have all " + max + " feed times. Remove one to add another.")];
    });
  };
}

// ---------- Log ----------
function loadLog(older) {
  var L = S.log || (S.log = { entries: [], more: false, state: "load", busy: false }), a = appGen;
  if (L.busy) return;
  L.busy = true;
  var low = L.entries.reduce(function (m, e) { return Math.min(m, e.seq); }, Infinity);
  api("GET", "/api/log?limit=50" + (older && L.entries.length ? "&before=" + low : "")).then(function (r) {
    if (a !== appGen) return;
    L.busy = false;
    var es = r.data.entries, min, rest;
    if (!r.ok || !Array.isArray(es)) {
      L.state = L.entries.length ? "ok" : "err";
      if (older) snack("Couldn't load older feeds. " + NO_ANSWER);
    } else if (older) {
      L.entries = L.entries.concat(es);
      L.more = !!r.data.more;
      L.state = "ok";
    } else {
      // A refresh of the newest page keeps the older pages that were already loaded.
      min = es.reduce(function (m, e) { return Math.min(m, e.seq); }, Infinity);
      rest = L.entries.filter(function (e) { return e.seq < min; });
      if (!rest.length) L.more = !!r.data.more;
      L.entries = es.concat(rest);
      L.state = "ok";
    }
    S.logV++;
    refresh();
  });
}
function logRow(e, live) {
  var by = e.src === 1 ? "Scheduled" : "Fed by hand", kind = e.src === 1 ? "calendar-clock" : "hand", a = count(e.req, "portion"), b = by;
  if (live) b = by + " \u00b7 feeding now";
  else if (e.st === 2) { kind = "circle-alert"; a = "Missed \u00b7 " + a; b = why(e); }
  else if (e.st !== 0) { kind = "square"; a = "About " + qty(e.x10) + " of " + a; b = e.st === 1 ? by + " \u00b7 stopped early" : "Stopped by a problem"; }
  return h("li", { class: "list-item" + (e.st === 2 ? " missed" : "") }, h("span", { class: "row-icon" }, ic(kind)),
    h("span", { class: "text" }, h("span", null, a), h("span", null, b)), h("span", { class: "num muted" }, fmtTime(e.ts, e.off)));
}
function logScreen() {
  var ban = h("div"), main = h("main", { class: "content page" });
  mount("", [rootBar("Log"), ban, main, nav(2)]);
  S.log = null;
  loadLog();
  return function () {
    var L = S.log, st = S.st, feeding = st && st.feed.state === "feeding", top = 0, sig = "";
    var today = st && st.clock_ok ? dayNo(st.now, st.off) : dayNo(Date.now() / 1000, phoneOff());
    banner(ban);
    // The state poll carries today's rows: when its newest one changes, the first page is fetched again.
    if (st) {
      st.today.forEach(function (e) { if (e.seq >= top) { top = e.seq; sig = e.seq + "." + e.x10 + "." + e.st; } });
      if (L.sig == null) L.sig = sig;
      else if (sig !== L.sig && !L.busy && L.state === "ok") { L.sig = sig; loadLog(); }
    }
    if (L.state !== "ok") return keyed(main, L.state, function () { return loader("the log", L.state === "err", function () { L.state = "load"; refresh(); loadLog(); }); });
    keyed(main, [S.logV, feeding, today, pet()].join(), function () {
      var es = L.entries.slice().sort(function (a, b) { return b.ts - a.ts || b.seq - a.seq; }), out = [], cur = null;
      if (!es.length) {
        return h("div", { class: "empty" }, art(true), h("h2", null, "No feeds yet"),
          h("p", null, "Every feed shows up here with its time and size, so you always know if " + (pet() || "your pet") + " has eaten."), h("a", { class: "btn", href: "#/" }, "Go to Home"));
      }
      top = es.reduce(function (m, e) { return Math.max(m, e.seq); }, 0);
      // Each entry is placed on the day it had in the feeder's zone at that moment (its own offset).
      es.forEach(function (e) {
        var day = dayNo(e.ts, e.off), live = feeding && e.st === 3 && e.seq === top;
        if (!cur || cur.day !== day) out.push(cur = { day: day, rows: [], fed: 0, x10: 0, missed: 0, approx: false });
        cur.rows.push(logRow(e, live));
        if (live) return;
        if (e.st === 2) cur.missed++;
        else if (e.x10 > 0) { cur.fed++; cur.x10 += e.x10; }
        if (e.st === 1 || e.st === 3) cur.approx = true;
      });
      return [out.map(function (g) {
        var name = g.day === today ? "Today" : g.day === today - 1 ? "Yesterday" : fmtDay(g.day);
        var sum = (g.fed ? count(g.fed, "feed") : "No feeds") + " \u00b7 " + (g.missed ? g.missed + " missed" : (g.approx ? "about " : "") + given(g.x10));
        return h("section", { class: "log-day" }, h("div", { class: "day-head" }, h("strong", null, name), h("span", null, sum)), h("div", { class: "group" }, h("ul", { class: "list" }, g.rows)));
      }),
        L.more ? h("button", { type: "button", class: "btn text block", "data-f": "more", onclick: function () { loadLog(true); } }, "Show older feeds")
        : es.length >= 20 ? h("p", { class: "footnote" }, "That's everything. The feeder keeps the last 200 feeds.") : null];
    });
  };
}

// ---------- Settings ----------
// rebuild: the screen is a form waiting for the settings, so it is built again once they are here.
function loadCfg(rebuild) {
  var a = appGen, g = gen;
  S.cfgErr = false;
  api("GET", "/api/settings").then(function (r) {
    if (a !== appGen) return;
    var ok = r.ok && !!r.data.motor;
    if (ok) S.cfg = r.data; else S.cfgErr = !S.cfg;
    if (g !== gen) return;
    if (ok && rebuild) route(); else refresh();
  });
}
// The sub-screens are forms: built once from the loaded settings, never rebuilt by a poll.
function subScreen(title, build) {
  var ban = h("div"), main = h("main", { class: "content page" }), foot = h("div", { class: "foot" }), draw = null;
  mount("", [backBar(title, "#/settings"), ban, main, foot]);
  if (S.cfg) draw = build(main, foot); else loadCfg(true);
  return function () {
    banner(ban);
    if (!S.cfg) keyed(main, "load" + S.cfgErr, function () { return loader("the settings", S.cfgErr, function () { loadCfg(true); }); });
    else if (draw) draw();
  };
}
function saveCfg(b, patch, msg, onBad) {
  if (isBusy(b)) return;
  setBusy(b, true);
  api("PUT", "/api/settings", patch).then(function (r) {
    setBusy(b, false);
    if (r.ok) {
      if (r.data.motor) S.cfg = r.data;
      if (patch.pet) { S.hello.pet = patch.pet; if (S.st) S.st.pet = patch.pet; }
      return go("#/settings", msg || "Saved");
    }
    if (r.status === 400) { if (!onBad || !onBad(String(r.data.field))) snack("The feeder didn't accept these values."); }
    else saveFailed(function () { saveCfg(b, patch, msg, onBad); });
  });
}
function navRow(title, value, href) {
  return h("li", null, h("a", { class: "list-item", href: href }, h("span", { class: "text" }, h("span", null, title), h("span", { class: "truncate" }, value)), ic("chevron-right")));
}
// After Reset WiFi the feeder leaves the home network, so this page has nothing left to show and usually cannot
// reach it any more (an address on the home network is no use on the feeder's own). It keeps this text and
// looks quietly: only a feeder that answers in setup mode leads on, to the wizard.
function resetting() {
  var ap = apName(), g, t0 = Date.now();
  mount("", h("div", { class: "screen-error" }, ic("power"), h("h2", null, "The feeder is switching to setup mode"),
    h("p", null, "In a few seconds it opens its own WiFi named " + ap + ". Join it on your phone to choose your WiFi and a new PIN."),
    h("p", null, "If the setup steps don't open by themselves, open ", h("strong", null, "http://192.168.4.1/"), " once your phone is on " + ap + ".")));
  g = gen;
  every(3000, function () {
    api("GET", "/api/hello").then(function (r) {
      if (g !== gen || !r.ok || !r.data.mode) return;
      // For the first second the feeder still answers from the home network, about to restart.
      if (r.data.mode === "setup") { S.hello = r.data; start(); }
      else if (Date.now() - t0 > 20000) boot();
    });
  });
}
function settingsScreen() {
  var ban = h("div"), main = h("main", { class: "content page" });
  mount("", [rootBar("Settings"), ban, main, nav(3)]);
  // Refreshes in the background: the list is shown from the last copy meanwhile.
  loadCfg();
  function reset() {
    var c = S.cfg;
    dialog("Reset WiFi?", "The feeder forgets " + c.wifi.ssid + " and opens its own PetFeeder network so you can set it up again. You'll also choose a new PIN. " + pets() + " schedule and log are kept.",
      "Keep WiFi", "Reset WiFi", function () {
        api("POST", "/api/wifi/reset").then(function (r) {
          if (!r.ok) return snack("Couldn't reset the WiFi. " + NO_ANSWER);
          setToken(null);
          leaveApp();
          resetting();
        });
      });
  }
  return function () {
    var c = S.cfg;
    banner(ban);
    if (!c) return keyed(main, "load" + S.cfgErr, function () { return loader("the settings", S.cfgErr, function () { loadCfg(); }); });
    keyed(main, JSON.stringify(c) + S.offline, function () {
      var w = c.wifi || {}, secs = Math.round(c.portion_size * c.sec_per_size);
      return [h("div", { class: "group" }, h("ul", { class: "list" },
          navRow("Portion size", "Size " + c.portion_size + " \u00b7 about " + count(secs, "second") + " of food", "#/settings/portion"),
          navRow("Pet and time", c.pet + " \u00b7 " + tzShort(c.tz, c.tz_offset_min), "#/settings/pet"),
          navRow("Change PIN", "Keeps guests from feeding", "#/settings/pin"))),
        h("div", { class: "group" }, h("ul", { class: "list" }, navRow("Advanced", "Motor direction, speed, anti-jam", "#/settings/advanced"),
          h("li", null, h("button", { type: "button", class: "list-item danger-row", "data-f": "reset", disabled: S.offline, onclick: reset },
            h("span", { class: "text" }, h("span", null, "Reset WiFi"), h("span", { class: "truncate" }, "Connected to " + w.ssid)), ic("wifi"))))),
        h("p", { class: "footnote" }, ["PetFeeder " + c.version, w.host, w.ip].filter(Boolean).join(" \u00b7 "))];
    });
  };
}
function portionScreen() {
  S.test = null;
  // The size belongs to a test this page started; one that is still running keeps it across a visit elsewhere.
  if (!(S.st && S.st.feed.state === "feeding" && S.st.feed.source === 2)) S.testSize = 0;
  return subScreen("Portion size", function (main, foot) {
    var c = S.cfg, size = c.portion_size, val = h("span", { class: "sizeval num" }), secs = h("span"), mid = h("div"), test = h("div", { class: "stack" });
    var range = h("input", { type: "range", min: "1", max: "20", step: "1", value: size, "aria-label": "Portion size, 1 to 20", oninput: function () { size = Number(range.value); show(); } });
    var save = btn("Save portion size", "block", function () { saveCfg(save, { portion_size: size }); });
    function show() {
      var t = "About " + count(Math.round(size * c.sec_per_size), "second") + " of food";
      val.textContent = size;
      secs.textContent = t;
      range.setAttribute("aria-valuetext", "Size " + size + ". " + t);
    }
    function run(b) {
      if (isBusy(b)) return;
      var was = S.st && S.st.feed.started;
      setBusy(b, true);
      S.own = true;
      S.test = null;
      S.testSize = size;
      // The test uses the slider's value as it is now, saved or not.
      api("POST", "/api/test-feed", { size: size }).then(function (r) {
        var e = r.data.error;
        if (r.status && !r.ok) {
          S.testSize = 0;
          if (e !== "cooldown") snack(e === "busy" ? "The feeder is busy with another feed." : "The feeder didn't accept this test.");
        }
        // Busy until the next state is drawn, and no complaint about a lost answer if the test runs: as on Home.
        afterPoll(function (ok) {
          var f = S.st && S.st.feed;
          setBusy(b, false);
          S.own = false;
          if (!r.status && !(ok && f && (f.state === "feeding" || f.started !== was))) snack("Couldn't start the test. " + NO_ANSWER);
        });
      });
    }
    add(main, [h("p", { class: "muted flat" }, "Put a bowl under the feeder, run a test and adjust until one portion looks right. Every feed gives 1 to 5 of these portions."),
      h("div", { class: "group pad" }, h("div", { class: "portion" }, h("span", { class: "plabel" }, "One portion"), val),
        h("div", { class: "slider" }, range, h("div", { class: "ends" }, h("span", null, "Smaller"), secs, h("span", null, "Bigger")))), mid]);
    add(foot, [test, save]);
    show();
    return function () {
      var f = S.st ? S.st.feed : { state: "idle" }, testing = f.state === "feeding" && f.source === 2;
      var mode = testing ? "test" : S.offline ? "off" : f.state === "feeding" ? "busy" : f.state === "cooldown" ? "cooldown" : "idle";
      keyed(mid, testing ? "run" : S.test && S.test.ok ? "done" + S.test.size : "", function () {
        if (testing) return h("div", { class: "group pad" }, progress("Testing 1 portion\u2026"));
        // The size is only known for a test this page started (not after a reload, not for another phone's test).
        if (S.test && S.test.ok) return callout("success", "check", "Test done" + (S.test.size ? " at size " + S.test.size : ""), "Too little? Slide to a bigger size and test again. Looks right? Save it.");
      });
      keyed(test, mode, function () {
        // As on Home: Stop has just replaced this page's own busy Test button.
        if (testing) return btn("Stop test", "danger block", S.own ? fresh(stopFeed) : stopFeed, "square");
        var b = h("button", { type: "button", class: "btn secondary block", "data-f": "test", disabled: mode !== "idle", onclick: function () { run(b); } }, ic("paw-print"), h("span", { "data-r": "lbl" }, "Test feed 1 portion"));
        return [b, mode === "cooldown" ? h("p", { class: "footnote" }, "A short pause between feeds protects the motor.")
          : mode === "busy" ? h("p", { class: "footnote" }, "A feed is running. You can test when it's done.")
          : mode === "off" ? h("p", { class: "footnote" }, "Testing works again once the feeder is reachable.") : null];
      });
      if (testing) drawProgress(mid, f);
      if (mode === "cooldown") ref(test, "lbl").textContent = "Ready in " + mss((S.cdEnd - Date.now()) / 1000);
      if (mode === "idle") test.querySelector('[data-f="test"]').disabled = S.held;
    };
  });
}
var CLOCK = { ntp: "set from the internet", phone: "set from your phone", rtc: "kept since the last restart" };
function petScreen() {
  return subScreen("Pet and time", function (main, foot) {
    var c = S.cfg, tz = c.tz, off = c.tz_offset_min, ck = c.clock || {}, mine = h("div");
    var name = field({ label: "Pet's name", value: c.pet, help: "Up to 24 characters", attrs: { maxlength: "24", autocomplete: "off" }, onenter: submit });
    var zone = field({ label: "Timezone", value: tzLabel(tz, off), readOnly: true,
      help: ck.ok && CLOCK[ck.source] ? "The feeder's clock shows " + fmtTime(S.st ? S.st.now : ck.now, off) + ", " + CLOCK[ck.source] + "." : "The feeder's clock is not set yet." });
    var save = btn("Save", "block", submit);
    function submit() {
      var v = name.inp.value.trim(), patch = { pet: v };
      if (!v) return name.setErr("Enter your pet's name, for example Milo");
      if (tz !== c.tz || off !== c.tz_offset_min) { patch.tz = tz; patch.tz_offset_min = off; }
      saveCfg(save, patch, "", function (f) { if (f === "pet") { name.setErr("The feeder can't use this name. Try a shorter one."); return true; } });
    }
    function offer() {
      // The zone only changes when asked: a phone on holiday must not move the feed times by itself.
      var differs = phoneTz() && tz ? phoneTz() !== tz : phoneOff() !== off;
      clear(mine);
      if (differs) add(mine, callout("info", "clock", "This phone is on " + tzLabel(phoneTz(), phoneOff()), "Feed times follow the feeder's timezone.",
        h("div", null, btn("Use this phone's timezone", "text", function () {
          tz = phoneTz();
          off = phoneOff();
          zone.inp.value = tzLabel(tz, off);
          zone.setHelp("Taken from your phone. Save to apply.");
          offer();
        }))));
    }
    add(main, [name, zone, mine]);
    add(foot, save);
    offer();
  });
}
function pinChange() {
  return subScreen("Change PIN", function (main, foot) {
    var attrs = { inputmode: "numeric", pattern: "[0-9]*", maxlength: "4", autocomplete: "off" }, warn = h("div"), end = 0;
    var cur = field({ label: "Current PIN", type: "password", attrs: attrs, onenter: submit });
    var a = field({ label: "New PIN", type: "password", help: "4 digits", attrs: attrs, onenter: submit });
    var b = field({ label: "Repeat new PIN", type: "password", attrs: attrs, onenter: submit });
    var save = h("button", { type: "button", class: "btn block", onclick: submit }, "Change PIN");
    function ok(v) { return /^\d{4}$/.test(v); }
    function tick() {
      if (!end) return;
      var left = (end - Date.now()) / 1000;
      save.disabled = left > 0;
      save.textContent = left > 0 ? "Try again in " + mss(left) : "Change PIN";
      if (left <= 0) { end = 0; clear(warn); }
    }
    function submit() {
      if (isBusy(save) || end) return;
      if (!ok(cur.inp.value)) return cur.setErr("Type your current PIN, 4 digits");
      if (!ok(a.inp.value)) return a.setErr("The new PIN needs exactly 4 digits");
      if (a.inp.value !== b.inp.value) return b.setErr("The two new PINs don't match. Type the same 4 digits twice.");
      setBusy(save, true);
      api("POST", "/api/pin", { current: cur.inp.value, "new": a.inp.value }).then(function (r) {
        var n = r.data.tries_left;
        setBusy(save, false);
        if (r.ok) return go("#/settings", "PIN changed");
        if (r.status === 403) return cur.setErr("That isn't the current PIN." + (n > 0 ? " " + count(n, n === 1 ? "try" : "trie") + " left." : ""));
        if (r.status === 400) return a.setErr("The feeder can't use this PIN. Choose another 4 digits.");
        if (r.status !== 429) return snack("Couldn't change the PIN. " + NO_ANSWER);
        end = Date.now() + (r.data.lock_s || 60) * 1000;
        cur.setErr("");
        add(warn, lockNote(pets() + " schedule", schedRuns(S.st)));
        tick();
      });
    }
    add(main, [warn, cur, a, b]);
    add(foot, save);
    every(500, tick);
  });
}
function advancedScreen() {
  return subScreen("Advanced", function (main, foot) {
    var num = { inputmode: "numeric", pattern: "[0-9]*", maxlength: "4", autocomplete: "off" }, more = h("div", { class: "stack" });
    var rev = h("input", { type: "checkbox", "aria-label": "Reverse motor direction" }), jam = h("input", { type: "checkbox", "aria-label": "Anti-jam wiggle", onchange: function () { more.hidden = !jam.checked; } });
    var delay = field({ label: "Step delay (microseconds)", help: "900 to 5000. Higher is slower, smoother and stronger.", attrs: num });
    var back = field({ label: "Back off (degrees)", help: "0 to 180, and not more than the travel below.", attrs: num });
    var each = field({ label: "Every (degrees of travel)", help: "15 to 720. How far the feeder turns between two wiggles.", attrs: num });
    var pause = field({ label: "Pause between feeds (seconds)", help: "0 to 600. Protects the motor after each feed.", attrs: num });
    var save = btn("Save", "block", submit);
    function fill() {
      var m = S.cfg.motor;
      rev.checked = !!m.reverse;
      jam.checked = !!m.antijam_on;
      more.hidden = !m.antijam_on;
      delay.inp.value = m.step_delay_us;
      back.inp.value = m.antijam_back_deg;
      each.inp.value = m.antijam_every_deg;
      pause.inp.value = m.cooldown_s;
      [delay, back, each, pause].forEach(function (f) { f.setErr(""); });
    }
    // Returns the number, or null after marking the field.
    function read(f, lo, hi) {
      var v = f.inp.value.trim(), n = Number(v);
      if (/^\d+$/.test(v) && n >= lo && n <= hi) return n;
      f.setErr("Type a whole number from " + lo + " to " + hi);
      return null;
    }
    function submit() {
      var m = S.cfg.motor, d = read(delay, 900, 5000), e = m.antijam_every_deg, k = m.antijam_back_deg, p;
      if (d == null) return;
      if (jam.checked) {
        k = read(back, 0, 180);
        if (k == null) return;
        e = read(each, 15, 720);
        if (e == null) return;
        if (k > e) return back.setErr("Back off can't be more than the travel between wiggles");
      }
      p = read(pause, 0, 600);
      if (p == null) return;
      saveCfg(save, { motor: { reverse: rev.checked, step_delay_us: d, antijam_on: jam.checked, antijam_back_deg: k, antijam_every_deg: e, cooldown_s: p } }, "", function (f) {
        var bad = f.indexOf("step_delay") >= 0 ? delay : f.indexOf("back") >= 0 ? back : f.indexOf("every") >= 0 ? each : f.indexOf("cooldown") >= 0 ? pause : null;
        if (bad) bad.setErr("The feeder can't use this value");
        return !!bad;
      });
    }
    function toggle(inp, title, text) {
      return h("li", { class: "list-item" }, h("span", { class: "text" }, h("span", null, title), h("span", null, text)), h("label", { class: "switch" }, inp));
    }
    add(more, [back, each]);
    add(main, [callout("warning", "triangle-alert", "For tinkering only", "The defaults suit the standard motor. Change these if the feeder turns the wrong way or jams."),
      h("div", { class: "group" }, h("ul", { class: "list" }, toggle(rev, "Reverse motor direction", "Turn on if food moves back into the hopper"),
        toggle(jam, "Anti-jam wiggle", "Short back-and-forth moves while feeding, to shake loose stuck kibble"))),
      delay, more, pause,
      btn("Restore defaults", "text block", function () {
        dialog("Restore motor defaults?", "Direction, anti-jam wiggle, step delay and pause go back to the standard values. Portion size, schedule and log stay as they are.", "Keep my values", "Restore defaults", function () {
          api("POST", "/api/settings/restore-motor").then(function (r) {
            if (!r.ok || !r.data.motor) return snack("Couldn't restore the defaults. " + NO_ANSWER);
            S.cfg = r.data;
            fill();
            snack("Defaults restored");
          });
        });
      })]);
    add(foot, save);
    fill();
  });
}

boot();
})();
