// metrics.mjs -- numbers behind a screenshot: where the classed elements of a screen are and how their text is
// set, so the real page can be compared with the design file by more than the eye.
//
// METRICS runs in the page (the design viewer or the app). diff() pairs elements by tag + classes + order of
// appearance and lists what differs. The two pages never hold the same content, so vertical positions are
// only compared up to the first element whose size differs.

// Utility classes and state flags the two sources do not share.
const IGNORE = ["num", "truncate", "wide", "flat", "stack", "muted", "ic", "lucide", "is-loading", "v-state", "inset", "page", "center", "rowbtn", "sr", "pad", "layer"];

export function METRICS(rootSel, ignore) {
  const root = document.querySelector(rootSel), o = root.getBoundingClientRect(), out = [], seen = {};
  const px = (n) => Math.round(n * 10) / 10;
  for (const el of root.querySelectorAll("*")) {
    if (el.closest("[hidden]") || el.closest(".sr") || !el.getClientRects().length) continue;
    const svg = el.tagName.toLowerCase() === "svg";
    if (el.closest("svg") && !svg) continue;
    let cls = svg ? [] : String(el.className && el.className.baseVal === undefined ? el.className : "").split(/\s+/).filter((c) => c && !ignore.includes(c) && !c.startsWith("lucide"));
    const own = Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!cls.length && !svg && !own) continue;
    // A row that acts is a link in one source and a button in the other: the same thing to the eye.
    const tag = el.tagName.toLowerCase().replace(/^(a|button)$/, "act");
    // Elements without a class of their own (icons, bare text) are named after their parent.
    const up = el.parentElement, upCls = String(up.className && up.className.baseVal === undefined ? up.className : "").split(/\s+/).filter((c) => c && !ignore.includes(c)).sort().join(".");
    const base = tag + (cls.length ? "." + cls.sort().join(".") : "<" + up.tagName.toLowerCase().replace(/^(a|button)$/, "act") + (upCls ? "." + upCls : "") + ">");
    seen[base] = (seen[base] || 0) + 1;
    const b = el.getBoundingClientRect(), s = getComputedStyle(el);
    out.push({ key: base + "#" + seen[base], x: px(b.left - o.left), y: px(b.top - o.top + root.scrollTop), w: px(b.width), h: px(b.height),
      font: s.fontWeight + " " + s.fontSize + "/" + s.lineHeight + " " + s.fontFamily.split(",")[0].replace(/["']/g, ""), ls: s.letterSpacing,
      color: s.color, bg: s.backgroundColor, radius: s.borderTopLeftRadius, text: own ? el.textContent.trim().slice(0, 30) : "" });
  }
  return out;
}
export const metricsIgnore = IGNORE;

export function diff(design, app) {
  const lines = [], byKey = new Map(app.map((m) => [m.key, m]));
  let yOk = true, matched = 0;
  for (const d of design) {
    const a = byKey.get(d.key);
    if (!a) continue;
    matched++;
    const bad = [];
    for (const k of ["font", "ls", "color", "bg", "radius"]) {
      // text styles only matter where there is text; colours everywhere
      if ((k === "font" || k === "ls") && !d.text && !a.text) continue;
      if (d[k] !== a[k]) bad.push(k + " " + d[k] + " -> " + a[k]);
    }
    const same = d.text === a.text;
    if (Math.abs(d.x - a.x) > 1 && (same || !d.text)) bad.push("x " + d.x + " -> " + a.x);
    if (Math.abs(d.h - a.h) > 1) bad.push("h " + d.h + " -> " + a.h);
    if (Math.abs(d.w - a.w) > 1 && (same || !d.text)) bad.push("w " + d.w + " -> " + a.w);
    if (yOk && Math.abs(d.y - a.y) > 1) bad.push("y " + d.y + " -> " + a.y);
    if (Math.abs(d.h - a.h) > 1 || Math.abs(d.y - a.y) > 1) yOk = false;
    if (bad.length) lines.push(d.key + (d.text ? " \"" + d.text + "\"" : "") + ": " + bad.join("; "));
  }
  // Kinds of element that only one side has at all (whatever their number).
  const kinds = (list) => new Set(list.map((m) => m.key.replace(/#\d+$/, "")));
  const dk = kinds(design), ak = kinds(app);
  const only = (a, b) => Array.from(a).filter((k) => !b.has(k));
  return { lines, matched, design: design.length, app: app.length, missing: only(dk, ak), extra: only(ak, dk) };
}
