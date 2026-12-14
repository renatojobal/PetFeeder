"""Generates the round-1 option token files and the comparison page source."""
import json, os
here = os.path.dirname(os.path.abspath(__file__))
SEM = {
 "red": {"100": "#fde3e1", "300": "#f4a29b", "800": "#7a1810", "900": "#4d0f0a"},
 "amber": {"100": "#fdf0d0", "300": "#f2c46b", "800": "#6b4a07", "900": "#3d2a04"},
 "green": {"100": "#dcf3e2", "300": "#86d19c", "800": "#1d5631", "900": "#10331c"},
 "blue": {"100": "#dde9fb", "300": "#93b8ef", "800": "#1b3f73", "900": "#0f2645"},
}
def roles(p, extra=None):
    r = {"background": "{neutral.950}", "on-background": "{neutral.100}", "surface": "{neutral.900}", "on-surface": "{neutral.100}",
     "on-surface-variant": "{neutral.300}", "surface-container": "{neutral.850}", "surface-container-high": "{neutral.800}",
     "outline": "{neutral.400}", "outline-variant": "{neutral.700}",
     "primary": "{%s.300}" % p, "on-primary": "{%s.900}" % p, "primary-container": "{%s.800}" % p, "on-primary-container": "{%s.100}" % p,
     "error": "{red.300}", "on-error": "{red.900}", "error-container": "{red.800}", "on-error-container": "{red.100}",
     "warning-container": "{amber.800}", "on-warning-container": "{amber.100}", "success-container": "{green.800}", "on-success-container": "{green.100}",
     "info-container": "{blue.800}", "on-info-container": "{blue.100}",
     "inverse-surface": "{neutral.100}", "on-inverse-surface": "{neutral.900}", "inverse-primary": "{%s.600}" % p,
     "focus-ring": "{%s.200}" % p, "scrim": "#000000"}
    r.update(extra or {}); return r
def T(font, size, line, weight, tracking=0): return {"font": font, "size": size, "line": line, "weight": weight, "tracking": tracking}
ELEV = {"dark": {"1": "0 1px 2px rgba(0,0,0,.5)", "2": "0 4px 12px rgba(0,0,0,.55)", "3": "0 10px 30px rgba(0,0,0,.6)"}}
SPACE = {"1": 4, "2": 8, "3": 12, "4": 16, "5": 20, "6": 24, "8": 32, "10": 40, "12": 48}
SYS = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
CONTRAST = [{"fg": "on-surface-variant", "bg": ["surface-container", "surface-container-high"], "use": "text"},
            {"fg": "primary", "bg": ["background", "surface-container"], "use": "text"}]
OPTS = {
 "a": {"meta": {"name": "Warm Bowl", "rationale": "Warm and friendly: feels like a household product that knows your cat.", "themes": ["dark"]},
  "primitives": {"color": dict(SEM, neutral={"100": "#f2e9df", "300": "#cdbfb1", "400": "#a59687", "700": "#4b4037", "800": "#342b24", "850": "#29221c", "900": "#201a15", "950": "#17120e"},
     apricot={"100": "#fde6d0", "200": "#f9cfa8", "300": "#f4b27a", "600": "#96500f", "800": "#6a3d14", "900": "#3f2209"})},
  "color": {"dark": roles("apricot")}, "contrast": CONTRAST,
  "font": {"display": {"family": "ui-rounded", "fallback": "'SF Pro Rounded', " + SYS}, "body": {"family": "system-ui", "fallback": SYS}},
  "type": {"display": T("display", 34, 40, 700, -0.3), "headline": T("display", 24, 30, 700), "title": T("display", 18, 24, 700), "title-sm": T("body", 16, 22, 600),
           "body": T("body", 16, 24, 400), "body-sm": T("body", 14, 20, 400), "label": T("body", 14, 20, 600, 0.1), "caption": T("body", 12, 16, 500, 0.2)},
  "space": SPACE, "radius": {"sm": 8, "md": 14, "lg": 20, "xl": 28, "full": 9999}, "size": {"control": 52, "touch": 48}, "elevation": ELEV,
  "icons": {"set": "lucide", "version": "0.460.0", "stroke": 2}},
 "b": {"meta": {"name": "Quiet Appliance", "rationale": "Calm and minimal: reads like the display of a well-made appliance, numbers first.", "themes": ["dark"]},
  "primitives": {"color": dict(SEM, neutral={"100": "#e6eaee", "300": "#b6c0ca", "400": "#8d98a3", "700": "#363d44", "800": "#23282d", "850": "#1b1f23", "900": "#15181b", "950": "#0f1113"},
     mint={"100": "#dcf3e8", "200": "#b7e4d0", "300": "#8fd3b6", "600": "#1a6e50", "800": "#1c4a39", "900": "#0e2d22"})},
  "color": {"dark": roles("mint")}, "contrast": CONTRAST,
  "font": {"display": {"family": "ui-monospace", "fallback": "'SF Mono', Menlo, Consolas, 'Roboto Mono', monospace"}, "body": {"family": "system-ui", "fallback": SYS}},
  "type": {"display": T("display", 40, 44, 500, -1), "headline": T("body", 22, 28, 500), "title": T("body", 16, 24, 600, 0.6), "title-sm": T("body", 15, 22, 600),
           "body": T("body", 15, 22, 400), "body-sm": T("body", 13, 18, 400), "label": T("body", 12, 16, 600, 0.9), "caption": T("body", 12, 16, 500, 0.6)},
  "space": SPACE, "radius": {"sm": 2, "md": 4, "lg": 6, "xl": 8, "full": 9999}, "size": {"control": 48, "touch": 48}, "elevation": ELEV,
  "icons": {"set": "lucide", "version": "0.460.0", "stroke": 1.5}},
 "c": {"meta": {"name": "Dinner Bell", "rationale": "Playful and bold: big serif numerals and a loud lime accent make feeding time an event.", "themes": ["dark"]},
  "primitives": {"color": dict(SEM, neutral={"100": "#ece9f8", "300": "#c4bee0", "400": "#9d96bd", "700": "#3f3860", "800": "#2a2542", "850": "#201c33", "900": "#181527", "950": "#110f1a"},
     lime={"100": "#f3fbc8", "200": "#e6f78f", "300": "#d7f25a", "600": "#5d7010", "800": "#48560c", "900": "#2a3305"},
     coral={"300": "#ff9d82", "900": "#4a1408"})},
  "color": {"dark": roles("lime", {"tertiary": "{coral.300}", "on-tertiary": "{coral.900}"})},
  "contrast": CONTRAST + [{"fg": "tertiary", "bg": ["background", "surface-container"], "use": "text"}],
  "font": {"display": {"family": "ui-serif", "fallback": "'New York', 'Iowan Old Style', Georgia, 'Noto Serif', serif"}, "body": {"family": "system-ui", "fallback": SYS}},
  "type": {"display": T("display", 44, 46, 700, -0.5), "headline": T("display", 26, 30, 700), "title": T("body", 20, 26, 700), "title-sm": T("body", 16, 22, 700),
           "body": T("body", 17, 26, 400), "body-sm": T("body", 15, 22, 400), "label": T("body", 15, 20, 700), "caption": T("body", 13, 18, 600)},
  "space": SPACE, "radius": {"sm": 8, "md": 14, "lg": 22, "xl": 32, "full": 9999}, "size": {"control": 56, "touch": 48}, "elevation": ELEV,
  "icons": {"set": "lucide", "version": "0.460.0", "stroke": 2.25}},
}
for k, v in OPTS.items():
    json.dump(v, open(f"{here}/option-{k}.tokens.json", "w"), indent=1)

HERO = {
 "a": '''<section class="hero"><p class="eyebrow">Thursday, 3 December</p><h1>Milo was fed <em>3 times</em> today</h1>
  <div class="kibbles" role="img" aria-label="5 of 7 planned portions given"><span></span><span></span><span></span><span></span><span></span><span class="off"></span><span class="off"></span></div>
  <p class="sub">5 portions so far · last at 4:10 PM</p></section>''',
 "b": '''<section class="hero"><p class="eyebrow">Milo · Thu 3 Dec</p>
  <dl class="stats"><div><dt>Feeds today</dt><dd class="num">3</dd></div><div><dt>Portions</dt><dd class="num">5</dd></div><div><dt>Next feed</dt><dd class="num">6:30<small>PM</small></dd></div></dl></section>''',
 "c": '''<section class="hero"><div class="bignum num" aria-hidden="true">3</div>
  <div><p class="eyebrow">Thu 3 Dec</p><h1>meals for Milo today</h1><p class="sub">5 portions · last at 4:10 PM</p></div></section>''',
}
STEPPER = '''<div class="stepper"><button class="icon-btn" aria-label="One portion less"><i data-icon="minus"></i></button><span class="val num" aria-live="polite">2</span><button class="icon-btn" aria-label="One portion more"><i data-icon="plus"></i></button></div>'''
SEG = '<div class="seg5" role="group" aria-label="Portions">' + "".join(f'<button aria-pressed="{"true" if n == 2 else "false"}">{n}</button>' for n in range(1, 6)) + "</div>"
PORTION = {"a": STEPPER, "b": SEG, "c": STEPPER}
def row(t, a, b, right, cls=""):
    return f'<li class="list-item {cls}"><span class="time num">{t}</span><span class="text"><span>{a}</span><span>{b}</span></span>{right}</li>'
TODAY = '<section class="today"><h2 class="sec">Today</h2><ul class="list">' + \
  row("7:00 AM", "2 portions", "Scheduled", '<i data-icon="check"></i>') + row("12:30 PM", "2 portions", "Scheduled", '<i data-icon="check"></i>') + \
  row("4:10 PM", "1 portion", "Fed by hand", '<i data-icon="check"></i>') + row("6:30 PM", "2 portions", "Scheduled", '<span class="tag next-tag">Next</span>', "next") + "</ul></section>"
NAV = '<nav class="bottom-nav" aria-label="Main">' + "".join(
  f'<a href="#"{" aria-current=page" if i == 0 else ""}><span class="ind"><i data-icon="{ic}"></i></span>{l}</a>'
  for i, (ic, l) in enumerate([("house", "Home"), ("calendar-clock", "Schedule"), ("history", "Log"), ("settings", "Settings")])) + "</nav>"
def screen(o, feeding=False):
    if feeding:
        panel = '''<section class="feedpanel"><div class="feedstatus"><strong>Feeding 2 portions…</strong><span class="muted">About 20 seconds left</span></div>
        <div class="bar" role="progressbar" aria-valuenow="45" aria-valuemin="0" aria-valuemax="100"><span style="width:45%"></span></div>
        <button class="btn block danger feed"><i data-icon="square"></i> Stop</button></section>'''
    else:
        panel = f'''<section class="feedpanel"><div class="portion"><span class="plabel">Portions</span>{PORTION[o]}</div>
        <button class="btn block feed"><i data-icon="paw-print"></i> Feed Milo now</button></section>'''
    return f'''<div class="app home"><header class="topbar"><span class="title">PetFeeder</span><span class="conn"><i data-icon="wifi"></i> petfeeder.local</span></header>
    <main class="content">{HERO[o]}{TODAY}</main>{panel}{NAV}</div>'''
COMPONENTS = '''
<div class="spec-col"><button class="btn block">Feed Milo now</button><button class="btn secondary block">Test feed</button><button class="btn outline block">Add a feed time</button>
 <div class="row"><button class="btn text">Cancel</button><button class="btn danger">Stop</button><button class="btn" disabled>Save</button></div>
 <div class="row"><button class="chip is-selected">Scheduled</button><button class="chip">By hand</button><button class="chip">Missed</button></div></div>
<div class="spec-col"><div class="field"><label>Home WiFi</label><div class="control"><input value="PERIQUITO"></div></div>
 <div class="field is-error"><label>WiFi password</label><div class="control"><input type="password" value="hunter2hunter"></div><span class="help">That password didn't work. Check it and try again.</span></div>
 <div class="card"><ul class="list"><li class="list-item" style="padding-left:0;padding-right:0"><span class="text"><span class="num">7:00 AM</span><span>2 portions · every day</span></span><label class="switch"><input type="checkbox" checked aria-label="7:00 AM feed on"></label></li>
 <li class="list-item" style="padding-left:0;padding-right:0"><span class="text"><span class="num">10:00 PM</span><span>1 portion · every day</span></span><label class="switch"><input type="checkbox" aria-label="10:00 PM feed on"></label></li></ul></div></div>
<div class="spec-col"><div class="callout warning"><i data-icon="clock-alert"></i><div class="body"><strong>The clock isn't set</strong>The schedule is paused until the feeder gets the time from the internet.</div></div>
 <div class="callout error"><i data-icon="circle-alert"></i><div class="body"><strong>12:30 PM feed was missed</strong>The feeder was switched off.</div></div>
 <div class="snackbar-host spec-static"><div class="snackbar"><span class="msg">Milo got 2 portions</span><button class="btn text">OK</button></div></div></div>
<div class="spec-col"><div class="dialog"><h2>Reset WiFi?</h2><p>The feeder will forget your home WiFi and open its own PetFeeder network so you can set it up again. The schedule and log are kept.</p>
 <div class="actions"><button class="btn text">Cancel</button><button class="btn danger">Reset WiFi</button></div></div></div>'''
INFO = {"a": ("Warm Bowl", "Warm and friendly. Feels like a household product that knows your cat: a sentence instead of a number, soft shapes, apricot on warm charcoal.", "warm, soft, personal", "rounded system font on iPhone, system sans elsewhere"),
        "b": ("Quiet Appliance", "Calm and minimal. Reads like the display of a well-made appliance: numbers first, hairlines instead of cards, one quiet mint accent.", "calm, precise, quiet", "system monospace for numbers, system sans for text"),
        "c": ("Dinner Bell", "Playful and bold. A huge serif numeral and a loud lime accent turn feeding time into an event; the boldest of the three.", "bold, playful, loud", "system serif for display, system sans for text")}
ICONS = "house,calendar-clock,history,settings,paw-print,minus,plus,square,wifi,check,clock-alert,circle-alert"
out = ['<title>PetFeeder Directions</title>']
out += [f'<!-- tokens: ../option-{k}.tokens.json scope=.opt-{k} id=opt-{k} -->' for k in "abc"]
out += ['<style><!-- include: viewer.css --></style>', '<style><!-- include: components.css --></style>', '<style><!-- include: options.css --></style>',
        '<script>window.DESIGN = { app: "PetFeeder · Round 1", mode: "options", themes: ["dark"] };</script>', '<div class="v-options">']
for k in "abc":
    n, why, mood, typ = INFO[k]
    out.append(f'''<section class="v-option opt-{k}" data-tokens="opt-{k}" id="opt-{k}"><header><h2>{k.upper()} · {n}</h2><p>{why}</p>
<p class="v-label">Mood: {mood} · Type: {typ} · Icons: Lucide</p></header>
<div class="v-section"><h2>Signature screen: Home, idle and while feeding</h2><div class="v-pair">
<div class="v-frame" data-viewport="phone">{screen(k)}</div><div class="v-frame" data-viewport="phone">{screen(k, True)}</div></div></div>
<div class="v-section"><h2>Core components</h2><div class="v-specimen app">{COMPONENTS}</div></div>
<div class="v-section"><h2>Color</h2><div data-render="primitives"></div><div data-render="roles"></div></div>
<div class="v-section"><h2>Contrast (WCAG 2.2 AA)</h2><div data-render="contrast"></div></div>
<div class="v-section"><h2>Typography</h2><div class="v-card" data-render="type" data-sample="Milo was fed 3 times today"></div></div>
<div class="v-section"><h2>Shape, elevation, icons</h2><div data-render="radius"></div><div data-render="elevation"></div><div data-render="icons" data-names="{ICONS}"></div></div>
</section>''')
out.append('<section class="v-section" id="compare"><h2>Side by side</h2><div class="v-pair">' + "".join(
    f'<div class="opt-{k}" data-tokens="opt-{k}"><p class="v-label">{k.upper()} · {INFO[k][0]}</p><div class="v-frame" data-viewport="phone">{screen(k)}</div></div>' for k in "abc") + '</div></section>')
out += ['</div>', '<script><!-- include: viewer.js --></script>']
open(f"{here}/src/index.html", "w").write("\n".join(out))
