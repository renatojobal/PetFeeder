"""Generates src/pages/*.html for the PetFeeder design. Edit this file, then run it and rebuild.

    python3 docs/design/src/gen.py
    python3 ~/.claude/skills/ren-design/scripts/design_tools.py build docs/design/src/index.html docs/design/design.html
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))


# ---------- viewer scaffolding ----------
def state(sid, label, trigger, body, note="", cls=""):
    # cls="short": the state is drawn in a 320 x 568 frame with the short-screen rules (see app.css).
    n = f' data-note="{note}"' if note else ""
    return f'<div class="v-state{" " + cls if cls else ""}" data-state="{sid}" data-label="{label}" data-trigger="{trigger}"{n}>{body}</div>'


def screen(sid, title, purpose, *states):
    return f'<article class="v-screen" data-screen="{sid}" data-title="{title}" data-purpose="{purpose}">{"".join(states)}</article>'


def page(pid, title, group, lead, *screens):
    html = f'<section class="v-page" data-page="{pid}" data-title="{title}" data-group="{group}"><h1>{title}</h1><p class="v-lead">{lead}</p>{"".join(screens)}</section>'
    open(f"{HERE}/pages/{pid}.html", "w").write(html)


# ---------- shared pieces ----------
def ic(name):
    return f'<i data-icon="{name}"></i>'


TABS = [("house", "Home", "home/home/normal"), ("calendar-clock", "Schedule", "schedule/list/loaded"),
        ("history", "Log", "log/log/loaded"), ("settings", "Settings", "settings/main/loaded")]


def nav(active):
    items = "".join(
        f'<a href="#" data-goto="{go}"{" aria-current=page" if label == active else ""}><span class="ind">{ic(icon)}</span>{label}</a>'
        for icon, label, go in TABS)
    return f'<nav class="bottom-nav" aria-label="Main">{items}</nav>'


def root_bar(title):
    return f'<header class="topbar root"><h1 class="title">{title}</h1></header>'


def back_bar(title, go):
    return f'<header class="topbar"><button class="icon-btn" aria-label="Back" data-goto="{go}">{ic("arrow-left")}</button><h1 class="title">{title}</h1></header>'


def callout(kind, icon, title, text, action="", cls="banner"):
    role = "alert" if kind == "error" else "status"
    return f'<div class="callout {kind} {cls}" role="{role}">{ic(icon)}<div class="body"><strong>{title}</strong>{text}{action}</div></div>'


def snack(msg, action="", sid="", hidden=False, host=""):
    h = " hidden" if hidden else ""
    i = f' id="{sid}"' if sid else ""
    return f'<div class="snackbar-host {host}"><div class="snackbar"{i} role="status"{h}><span class="msg">{msg}</span>{action}</div></div>'


def dialog(title, text, actions):
    return f'<div class="overlay" data-overlay data-static role="presentation"><div class="dialog" role="alertdialog" aria-label="{title}"><h2>{title}</h2><p>{text}</p><div class="actions">{actions}</div></div></div>'


def stepper(val=2, lo=False, hi=False):
    return (f'<div class="stepper"><button class="icon-btn" aria-label="One portion less"{" disabled" if lo else ""}>{ic("minus")}</button>'
            f'<span class="val num" aria-live="polite">{val}</span>'
            f'<button class="icon-btn" aria-label="One portion more"{" disabled" if hi else ""}>{ic("plus")}</button></div>')


def field(label, value="", help_="", err="", typ="text", extra="", readonly=False):
    cls = "field is-error" if err else ("field is-readonly" if readonly else "field")
    msg = f'<div class="help">{ic("circle-alert")}{err}</div>' if err else (f'<div class="help">{help_}</div>' if help_ else "")
    inv = ' aria-invalid="true"' if err else ""
    # Display-only values (the timezone) keep the field shape but get the quiet outline and text of
    # .field.is-readonly in web/src/app.css; inline here so the design needs no extra stylesheet rule.
    ctl = ' style="box-shadow:inset 0 0 0 1px var(--color-outline-variant)"' if readonly else ""
    ro = ' readonly style="color:var(--color-on-surface-variant)"' if readonly else ""
    return f'<div class="{cls}"><label>{label}</label><div class="control"{ctl}><input type="{typ}" value="{value}"{inv}{ro}{extra}></div>{msg}</div>'


NUM = ' inputmode="numeric"'
TZ = "America/Guayaquil (GMT-5)"


def pin(filled, err=False, cur=True):
    cells = "".join(f'<span class="{"on" if i < filled else ("cur" if cur and i == filled else "")}"></span>' for i in range(4))
    return f'<div class="pin{" is-error" if err else ""}" role="group" aria-label="PIN, 4 digits">{cells}</div>'


def lock_note(sched=True):
    # Exact copy of lockNote() in web/src/app.js. No fixed time: 60 s at first, then twice as long with every new lock,
    # up to one hour. The schedule sentence is left out while the feeder's clock is not set.
    return callout("warning", "lock", "Too many wrong tries", "The PIN is locked. Each new lock lasts longer than the last." + (" Milo's schedule keeps running." if sched else ""), cls="")


BOWL = ('<svg class="art" viewBox="0 0 160 120" aria-hidden="true"><ellipse cx="80" cy="58" rx="56" ry="14" style="fill:var(--color-primary-container)"/>'
        '<path d="M24 58c0 26 22 40 56 40s56-14 56-40" style="fill:var(--color-surface-container-high)"/>'
        '<circle cx="62" cy="54" r="7" style="fill:var(--color-primary)"/><circle cx="82" cy="50" r="7" style="fill:var(--color-primary)"/><circle cx="100" cy="56" r="7" style="fill:var(--color-primary)"/></svg>')
BOWL_EMPTY = ('<svg class="art" viewBox="0 0 160 120" aria-hidden="true"><ellipse cx="80" cy="58" rx="56" ry="14" style="fill:var(--color-primary-container)"/>'
              '<path d="M24 58c0 26 22 40 56 40s56-14 56-40" style="fill:var(--color-surface-container-high)"/></svg>')


# ---------- Home ----------
def trow(t, a, b, kind="done"):
    right = {"done": ic("check"), "next": '<span class="tag next-tag">Next</span>', "missed": ic("circle-alert"), "later": "", "stopped": ic("square")}[kind]
    cls = {"next": "next", "later": "next", "missed": "missed"}.get(kind, "")
    return f'<li class="list-item {cls}"><span class="time num">{t}</span><span class="text"><span>{a}</span><span>{b}</span></span>{right}</li>'


R7 = trow("7:00 AM", "2 portions", "Scheduled")
R12 = trow("12:30 PM", "2 portions", "Scheduled")
R16 = trow("4:10 PM", "1 portion", "Fed by hand")
R18 = trow("6:30 PM", "2 portions", "Scheduled", "next")


def home(headline="Milo was fed <em>3 times</em> today", given=5, planned=7, sub="5 portions so far · last at 4:10 PM", rows=None,
         panel=None, banner="", extra="", conn=True, feed_label="Feed Milo now", today_extra="", direct=False, back=True, held=False):
    # direct: Home on the feeder's own network ("Feed by hand" on the can't connect screen). The same screen
    # without the tabs: Back + "Feed by hand" as the top bar (the headline stays the h1), nothing else differs.
    # back=False: Back is switched off while a feed runs. held: Feed is off for the first second (see the note).
    rows = R7 + R12 + R16 + R18 if rows is None else rows
    kib = "".join("<span></span>" if i < given else '<span class="off"></span>' for i in range(planned))
    link = (f'<span class="conn">{ic("wifi")} petfeeder.local</span>' if conn else f'<span class="conn off">{ic("wifi-off")} Not connected</span>')
    if panel is None:
        tap = "disabled" if held else 'data-state-to="feeding"'
        panel = (f'<section class="feedpanel"><div class="portion"><span class="plabel">Portions</span>{stepper()}</div>'
                 f'<button class="btn block feed" {tap}>{ic("paw-print")} {feed_label}</button></section>')
    today = f'<section class="today"><h2 class="sec">Today</h2><ul class="list">{rows}</ul>{today_extra}</section>' if rows or today_extra else ""
    leave = ' data-goto="setup/fallback/lost"' if back else " disabled"
    bar = (f'<header class="topbar"><button class="icon-btn" aria-label="Back"{leave}>{ic("arrow-left")}</button><span class="title">Feed by hand</span></header>'
           if direct else f'<header class="topbar root"><span class="title">PetFeeder</span>{link}</header>')
    return (f'<div class="app home{" direct" if direct else ""}">{bar}{banner}'
            f'<main class="content"><section class="hero"><p class="eyebrow">Thursday, 3 December</p><h1>{headline}</h1>'
            f'<div class="kibbles" role="img" aria-label="{given} of {planned} planned portions given">{kib}</div><p class="sub">{sub}</p></section>{today}</main>'
            f'{panel}{extra}{"" if direct else nav("Home")}</div>')


def feeding_panel(title, left, pct, to="stopped", done="done"):
    return (f'<section class="feedpanel"><div class="feedstatus"><strong>{title}</strong><span class="muted">{left}</span></div>'
            f'<div class="bar" role="progressbar" aria-valuenow="{pct}" aria-valuemin="0" aria-valuemax="100" data-state-to="{done}"><span style="width:{pct}%"></span></div>'
            f'<button class="btn block danger feed" data-state-to="{to}">{ic("square")} Stop</button></section>')


def wait_panel(label, reason):
    return (f'<section class="feedpanel"><div class="portion"><span class="plabel">Portions</span>{stepper()}</div>'
            f'<button class="btn block feed" disabled>{ic("paw-print")} {label}</button><p class="footnote">{reason}</p></section>')


R_NEW = trow("4:32 PM", "2 portions", "Fed by hand")
# The standing note of direct Home. Exact strings of web/src/app.js (banner()).
DIRECT_NOTE = callout("info", "wifi", "Connected straight to the feeder", "Your home WiFi is down. You can feed Milo and stop a feed from here. Everything else comes back with the WiFi.")
# A scheduled feed that was not given is one "Missed" row; its second line says why (the `why` of the log row,
# SPEC 10.4). Exact strings of web/src/app.js (WHY).
WHY_OFF, WHY_STOP, WHY_BUSY, WHY_CLOCK = "The feeder was off", "Skipped · you pressed Stop", "Skipped · another feed was running", "Skipped · the clock changed"
page("home", "Home", "Features", "The screen people open several times a day. Question: has Milo eaten? Primary action: Feed now.",
     screen("home", "Home", "Shows how often the pet was fed today and what comes next. Primary action: Feed now (one tap, no confirmation).",
            state("normal", "Normal", "Feeder reachable, feeds logged today", home()),
            state("feeding", "Feeding by hand", "Feed now tapped", home(panel=feeding_panel("Feeding 2 portions…", "About 12 seconds left", 45)),
                  "Stop is the only safeguard against a mistaken tap, so it replaces the Feed button in the same place. Tap the progress bar to jump to the finished state."),
            state("done", "Just fed (cooldown)", "Feed finished",
                  home("Milo was fed <em>4 times</em> today", 7, 9, "7 portions so far · last at 4:32 PM", R7 + R12 + R16 + R_NEW + R18,
                       panel=wait_panel("Ready in 0:25", "A short pause between feeds protects the motor."), extra=snack("Milo got 2 portions")),
                  "T3 snackbar confirms the feed. The button is disabled during the cooldown and says why and for how long."),
            state("stopped", "Stopped early", "Stop tapped while feeding",
                  home("Milo was fed <em>4 times</em> today", 6, 9, "About 6 portions so far · last at 4:32 PM",
                       R7 + R12 + R16 + trow("4:32 PM", "About 1 of 2 portions", "Stopped early", "stopped") + R18,
                       panel=wait_panel("Ready in 0:25", "A short pause between feeds protects the motor."), extra=snack("Stopped. Milo got about 1 of 2 portions.")),
                  "T3. The log keeps the partial feed so the daily count stays honest."),
            state("problem", "Stopped by a problem", "The motor failed or the feeder restarted in the middle of a feed",
                  home("Milo was fed <em>4 times</em> today", 6, 9, "About 6 portions so far · last at 4:32 PM",
                       R7 + R12 + R16 + trow("4:32 PM", "About 1 of 2 portions", "Stopped by a problem", "stopped") + R18,
                       panel=wait_panel("Ready in 0:25", "A short pause between feeds protects the motor."), extra=snack("The feed stopped because of a problem. Milo got about 1 of 2 portions.")),
                  "A log entry with status 3 (error or interrupted) looks like a stopped feed with its own second line. Every feed-ended snackbar is written from the feed's own log row: it shows only when this page saw the feed end and finds that row in today's list. A page opened later sees the row alone."),
            state("scheduled", "Scheduled feed running", "A scheduled feed starts while the page is open",
                  home(rows=R7 + R12 + R16 + trow("6:30 PM", "2 portions", "Scheduled · feeding now", "later"), panel=feeding_panel("6:30 PM feed · 2 portions…", "About 17 seconds left", 20)),
                  "The row and the panel name the feed by its scheduled time, even if the motor started a little later (for example after waiting for another feed to end)."),
            state("none", "Nothing fed yet", "Start of the day, no feeds yet",
                  home("Milo hasn't eaten yet today", 0, 6, "First feed at 7:00 AM", trow("7:00 AM", "2 portions", "Scheduled", "next") + trow("12:30 PM", "2 portions", "Scheduled", "later") + trow("6:30 PM", "2 portions", "Scheduled", "later"))),
            state("one", "One feed", "Exactly one feed today", home("Milo was fed <em>once</em> today", 2, 6, "2 portions so far · last at 7:00 AM", R7 + trow("12:30 PM", "2 portions", "Scheduled", "next") + trow("6:30 PM", "2 portions", "Scheduled", "later")),
                  "Singular copy: once, not 1 times."),
            state("sched-off", "Schedule off", "Master schedule switch is off",
                  home("Milo was fed <em>once</em> today", 1, 1, "1 portion so far · last at 4:10 PM", R16,
                       today_extra='<p class="sub">The schedule is off, so Milo is only fed when you tap Feed now.</p><button class="btn text" data-goto="schedule/list/off">Open schedule</button>')),
            state("missed", "Missed feed", "Feeder was unplugged during a scheduled feed",
                  home("Milo was fed <em>twice</em> today", 3, 7, "3 portions so far · last at 4:10 PM", R7 + trow("12:30 PM", "Missed", WHY_OFF, "missed") + R16 + R18),
                  "Missed feeds are never given late. The row says what happened; no banner, because nothing is wrong right now. The feeder was off also covers a feeder that was on but did not know the time."),
            state("skipped", "Skipped feeds", "Scheduled feeds were not given although the feeder was on",
                  home("Milo was fed <em>twice</em> today", 3, 12, "About 3 portions so far · last at 12:28 PM",
                       R7 + trow("12:28 PM", "About 1 of 5 portions", "Stopped early", "stopped") + trow("12:30 PM", "Missed", WHY_STOP, "missed")
                       + trow("3:00 PM", "Missed", WHY_BUSY, "missed") + trow("6:30 PM", "Missed", WHY_CLOCK, "missed")),
                  "Same Missed row, three more second lines. You pressed Stop: the feed was waiting behind the one that was stopped, and Stop cancels it too. Another feed was running: the feeder stayed busy for 10 minutes. The clock changed: the time or the timezone jumped forward past the feed time. All of them count as missed in the totals; the planned dots include them."),
            state("power-cut", "After a power cut", "Feeder restarted without internet time, then this page set the clock",
                  home(banner=callout("info", "clock", "The clock was reset by a power cut", "Scheduled feeds were paused until now. The time has been set from your phone, so the schedule is running again.",
                                      '<div><button class="btn text">Got it</button></div>')),
                  "T4 info banner, dismissible. A phone that has entered the PIN sets the clock just by opening the page, so users only ever see the explanation afterwards. A feeder with feed times takes the time from no other phone; on its own network that is the Schedule paused notice (Setup, WiFi lost)."),
            state("unreachable", "Can't reach the feeder", "Requests to the feeder fail (unplugged, or phone left home WiFi)",
                  home(conn=False, banner=callout("error", "wifi-off", "Can't reach the feeder", "Check that it's plugged in and that your phone is on your home WiFi. Trying again every few seconds. Scheduled feeds still run on their own."),
                       panel=wait_panel("Feed Milo now", "Feed now works again once the feeder is reachable."), sub="5 portions so far · as of 4:12 PM"),
                  "T4 error banner while the condition lasts. Last known data stays visible and is marked with its time. The last sentence is there only when a scheduled feed can really fire: the schedule is on, has a feed time, and the feeder knew the time when it last answered."),
            state("long-name", "Long pet name", "Pet name at the 24 character limit",
                  home("Sir Reginald Fluffington was fed <em>3 times</em> today", feed_label="Feed now"),
                  "The headline wraps. The button uses the name only up to 12 characters, otherwise Feed now."),
            state("short", "Short phone", "Screen up to 600 px high (drawn at 320 x 568)", home(),
                  "On a short screen a pinned feed panel would leave one row of Today in view. There the panel is not pinned: it is the last thing on the page, right after the list, and the page scrolls to it. Scroll the frame to see it.", cls="short"),
            ),
     screen("direct", "Feed by hand (direct Home)", "Home on the feeder's own network while the home WiFi is down, reached with Feed Milo by hand on the can't connect screen. Primary action: Feed now. No tabs: feeding and Stop are all there is.",
            state("idle", "Ready", "Feed Milo by hand tapped (and the PIN entered, on a phone the feeder does not know yet)", home(direct=True, banner=DIRECT_NOTE),
                  "The same Home, built by the same code: headline, portion dots, Today, feed panel, Stop, the pause after a feed and every message. What is missing is everything that needs the WiFi: no tabs, no Open schedule link, no clock notice. The top bar has Back (to the can't connect screen) and the info callout sits directly under it. The feed panel is pinned 12 px above the bottom edge, where the tabs would be. A web address that names another tab is ignored here."),
            state("opened", "Just opened", "The first second on this screen", home(direct=True, banner=DIRECT_NOTE, held=True),
                  "The feed panel comes up exactly where the Feed Milo by hand button was. The second tap of a double tap would feed, so Feed is switched off for one second after the first data is drawn. If a feed is already running, Stop ignores taps for its first 0.6 seconds for the same reason."),
            state("feeding", "Feeding", "Feed now tapped", home(direct=True, back=False, banner=DIRECT_NOTE, panel=feeding_panel("Feeding 2 portions…", "About 12 seconds left", 45, to="fed", done="fed")),
                  "Stop exists on this screen only, so Back is switched off while a feed runs (a scheduled feed too). Tap the progress bar to jump to the finished state."),
            state("fed", "Just fed (pause)", "Feed finished",
                  home("Milo was fed <em>4 times</em> today", 7, 9, "7 portions so far · last at 4:32 PM", R7 + R12 + R16 + R_NEW + R18, direct=True, banner=DIRECT_NOTE,
                       panel=wait_panel("Ready in 0:25", "A short pause between feeds protects the motor."), extra=snack("Milo got 2 portions")),
                  "Same T3 message and the same pause as on Home."),
            state("wifi-back", "WiFi back during a feed", "The feeder reached the home WiFi again while a feed is running",
                  home(direct=True, back=False, banner=callout("info", "wifi", "Connected straight to the feeder", "Your home WiFi is back. You can still stop this feed from here. When it's done, switch your phone back to PERIQUITO."),
                       panel=feeding_panel("Feeding 2 portions…", "About 5 seconds left", 80, to="fed", done="setup/done/after-feed").replace('data-state-to="setup/done/after-feed"', 'data-goto="setup/done/after-feed"')),
                  "The feeder is about to switch its own network off, and the page would normally show the Ready screen at once. It waits: Stop must not be taken away from a running feed, and the feeder keeps this network up until the feed is over (at least 10 seconds longer). The callout says what is going on. When the feed ends the Ready screen follows and repeats the message about the feed. Tap the progress bar to continue the prototype."),
            state("unreachable", "Can't reach the feeder", "Requests to the feeder fail on its own network",
                  home(direct=True, banner=callout("error", "wifi-off", "Can't reach the feeder", "If your home WiFi is back, the feeder has switched this network off. Switch your phone back to PERIQUITO and open petfeeder.local. If not, check that the feeder is plugged in and that your phone is still on PetFeeder-3F2A."),
                       panel=wait_panel("Feed Milo now", "Feed now works again once the feeder is reachable."), sub="5 portions so far · as of 4:12 PM"),
                  "T4 error with its own text: on this network the likeliest reason is a good one, the WiFi is back and the feeder has switched this network off. Check your home WiFi would point the wrong way. Back works again here, also if a feed was running."),
            state("short", "Short phone", "Screen up to 600 px high (drawn at 320 x 568)", home(direct=True, banner=DIRECT_NOTE),
                  "The short-screen rule of Home applies: the panel is the last thing on the page. With the callout and a full Today list, Feed is below the fold here and needs a scroll. Scroll the frame to see it.", cls="short"),
            ))

# ---------- Schedule ----------
def srow(t, portions, on=True, dim=False):
    p = f'{portions} portion{"s" if portions != 1 else ""}'
    return (f'<li class="list-item{" is-dim" if dim else ""}"><a class="text" href="#" data-goto="schedule/list/edit" style="text-decoration:none;color:inherit"><span class="time num">{t}</span><span>{p} · every day</span></a>'
            f'<label class="switch"><input type="checkbox"{" checked" if on else ""} aria-label="{t} feed on"></label></li>')


def master(on=True, summary="3 feeds, 6 portions a day"):
    txt = summary if on else "Off. Milo is only fed when you tap Feed now."
    return (f'<div class="group"><div class="list-item"><span class="text"><span>Feed on schedule</span><span>{txt}</span></span>'
            f'<label class="switch"><input type="checkbox"{" checked" if on else ""} aria-label="Feed on schedule"></label></div></div>')


FEEDS = [("7:00 AM", 2, True), ("12:30 PM", 2, True), ("6:30 PM", 2, True), ("10:00 PM", 1, False)]


def schedule(feeds=FEEDS, on=True, add=True, summary="3 feeds, 6 portions a day", extra="", count=None):
    rows = "".join(srow(t, p, o, dim=not on) for t, p, o in feeds)
    count = count or f"{len(feeds)} of 6 feed times"
    addbtn = (f'<button class="btn outline block" data-goto="schedule/list/sheet">{ic("plus")} Add a feed time</button>' if add else
              f'<button class="btn outline block" disabled>{ic("plus")} Add a feed time</button><p class="footnote">You have all 6 feed times. Remove one to add another.</p>')
    lst = f'<div><h2 class="sec">{count}</h2><div class="group"><ul class="list">{rows}</ul></div></div>' if feeds else ""
    return f'<div class="app">{root_bar("Schedule")}<main class="content page">{master(on, summary)}{lst}{addbtn}</main>{extra}{nav("Schedule")}</div>'


def sheet(title, time, portions, err="", delete=False):
    d = f'<button class="btn danger-text block" data-goto="schedule/list/deleted">{ic("trash-2")} Remove this feed time</button>' if delete else ""
    return (f'<div class="overlay sheet-overlay" data-overlay data-static><div class="sheet stack" role="dialog" aria-label="{title}"><h2 class="t-headline" style="margin:0">{title}</h2>'
            f'{field("Time", time, "Every day at this time", err, "text")}<div class="portion"><span class="plabel">Portions</span>{stepper(portions)}</div>'
            f'<button class="btn block" data-goto="schedule/list/loaded">Save</button><button class="btn text block" data-goto="schedule/list/loaded">Cancel</button>{d}</div></div>')


SIX = FEEDS[:3] + [("3:00 PM", 1, True), ("8:30 PM", 1, True), ("10:00 PM", 1, False)]
page("schedule", "Schedule", "Features", "Daily feed times. The same schedule repeats every day; each feed time can be switched off without deleting it.",
     screen("list", "Schedule", "Primary action: switch the schedule on and set the feed times. Tap a row to edit it.",
            state("loaded", "Loaded", "Schedule on, 4 feed times, one switched off", schedule()),
            state("empty", "No feed times yet", "First visit, nothing scheduled",
                  f'<div class="app">{root_bar("Schedule")}<div class="empty">{BOWL_EMPTY}<h2>No feed times yet</h2><p>Add the times Milo should eat and the feeder takes care of it every day, even when your phone is away.</p>'
                  f'<button class="btn" data-goto="schedule/list/sheet">Add a feed time</button></div>{nav("Schedule")}</div>'),
            state("off", "Schedule off", "Master switch turned off", schedule(on=False), "Feed times stay visible but dimmed, so switching back on restores everything."),
            state("full", "All 6 used", "Six feed times exist", schedule(SIX, add=False, summary="5 feeds, 8 portions a day"), "Add is disabled with the reason and the way out right below it."),
            state("sheet", "Add a feed time", "Add tapped", schedule(extra=sheet("Add a feed time", "3:00 PM", 1))),
            state("edit", "Edit, time already used", "Row tapped, time changed to one that exists",
                  schedule(extra=sheet("Edit feed time", "12:30 PM", 2, "There's already a feed at 12:30 PM. Pick another time.", delete=True)),
                  "T1 on the time field. Removing a feed time is reversible, so it needs no confirmation."),
            state("deleted", "Feed time removed", "Remove tapped in the edit sheet",
                  schedule(FEEDS[:2] + FEEDS[3:], summary="2 feeds, 4 portions a day", extra=snack("6:30 PM feed removed", '<button class="btn text" data-goto="schedule/list/loaded">Undo</button>', host="above-nav")),
                  "T3 with Undo instead of a confirmation dialog."),
            state("save-failed", "Couldn't save", "Feeder didn't answer when saving a change, and the list read again afterwards doesn't have it",
                  schedule(extra=snack("Couldn't save the change. The feeder didn't answer.", '<button class="btn text">Try again</button>', host="above-nav")),
                  "T3 with one action: retry is safe and nothing is lost. A request without an answer may still have arrived, so the page first reads the list again (spinner meanwhile) and says nothing if the change is there. Try again applies the change to the list as it is then. If the feeder stays unreachable the T4 banner from the app shell takes over."),
            state("changed-elsewhere", "Changed on another phone", "Save tapped for a feed time that another phone removed or moved meanwhile",
                  schedule(FEEDS[:2] + FEEDS[3:], summary="2 feeds, 4 portions a day", extra=snack("This feed time has changed. Check the list and try again.", host="above-nav")),
                  "T3, no action. A sheet belongs to its feed time, not to a position in the list: when that time is gone nothing is sent, the sheet closes and the list is read again."),
            ))

# ---------- Log ----------
def lrow(t, a, b, kind):
    icon = {"sched": "calendar-clock", "hand": "hand", "missed": "circle-alert", "stopped": "square"}[kind]
    return f'<li class="list-item{" missed" if kind == "missed" else ""}"><span class="row-icon">{ic(icon)}</span><span class="text"><span>{a}</span><span>{b}</span></span><span class="num muted">{t}</span></li>'


def day(name, summary, rows):
    return f'<section class="log-day"><div class="day-head"><strong>{name}</strong><span>{summary}</span></div><div class="group"><ul class="list">{rows}</ul></div></section>'


L_S = lambda t, p=2: lrow(t, f'{p} portion{"s" if p != 1 else ""}', "Scheduled", "sched")
L_H = lambda t, p=1: lrow(t, f'{p} portion{"s" if p != 1 else ""}', "Fed by hand", "hand")
TODAY = day("Today", "3 feeds · 5 portions", L_H("4:10 PM") + L_S("12:30 PM") + L_S("7:00 AM"))
YDAY = day("Yesterday", "4 feeds · 7 portions", L_S("6:30 PM") + L_H("3:45 PM") + L_S("12:30 PM") + L_S("7:00 AM"))
TUE = day("Tuesday, 1 December", "3 feeds · 6 portions", L_S("6:30 PM") + L_S("12:30 PM") + L_S("7:00 AM"))


def log(body, extra=""):
    return f'<div class="app">{root_bar("Log")}<main class="content page">{body}</main>{extra}{nav("Log")}</div>'


page("log", "Log", "Features", "The register of every feed. Question: when and how much did Milo eat?",
     screen("log", "Feed log", "Read-only. Grouped by day so the daily count is visible without counting rows.",
            state("loaded", "Loaded", "Feeds exist on several days", log(TODAY + YDAY + TUE)),
            state("empty", "Empty", "New feeder, nothing fed yet",
                  f'<div class="app">{root_bar("Log")}<div class="empty">{BOWL}<h2>No feeds yet</h2><p>Every feed shows up here with its time and size, so you always know if Milo has eaten.</p>'
                  f'<button class="btn" data-goto="home/home/normal">Go to Home</button></div>{nav("Log")}</div>'),
            state("missed", "Missed, stopped and interrupted feeds", "Feeder was off for part of a day; one feed was stopped by hand, one by a problem",
                  log(day("Today", "2 feeds · 1 missed", L_H("4:10 PM") + lrow("12:30 PM", "Missed · 2 portions", WHY_OFF, "missed") + L_S("7:00 AM"))
                      + day("Yesterday", "4 feeds · about 6 portions", L_S("6:30 PM") + lrow("3:45 PM", "About 1 of 2 portions", "Fed by hand · stopped early", "stopped")
                            + lrow("12:30 PM", "About 1 of 2 portions", "Stopped by a problem", "stopped") + L_S("7:00 AM"))),
                  "Missed feeds are counted separately in the day header and carry an icon plus text, never color alone. A feed that ended with an error or was cut off by a restart (log status 3) is drawn like a stopped feed, with the second line Stopped by a problem."),
            state("skipped", "Skipped feeds", "Scheduled feeds were not given although the feeder was on",
                  log(day("Today", "2 feeds · 3 missed", lrow("6:30 PM", "Missed · 2 portions", WHY_CLOCK, "missed") + lrow("3:00 PM", "Missed · 1 portion", WHY_BUSY, "missed")
                          + lrow("12:30 PM", "Missed · 2 portions", WHY_STOP, "missed") + lrow("12:28 PM", "About 1 of 5 portions", "Fed by hand · stopped early", "stopped") + L_S("7:00 AM"))),
                  "One Missed row with four possible second lines: The feeder was off, or one of three Skipped reasons. The day header counts all of them as missed."),
            state("one", "One feed", "Exactly one feed logged", log(day("Today", "1 feed · 2 portions", L_S("7:00 AM")))),
            state("end", "End of the list", "Scrolled to the oldest kept feed",
                  log(day("Wednesday, 18 November", "3 feeds · 6 portions", L_S("6:30 PM") + L_S("12:30 PM") + L_S("7:00 AM")) + day("Tuesday, 17 November", "1 feed · 2 portions", L_S("6:30 PM"))
                      + '<p class="footnote">That\'s everything. The feeder keeps the last 200 feeds.</p>'),
                  "The limit is explained where the list stops, so missing older days don't look like a bug."),
            ))

# ---------- Settings ----------
def nrow(title, value, go, icon="chevron-right", cls=""):
    return f'<li><a class="list-item {cls}" href="#" data-goto="{go}"><span class="text"><span>{title}</span><span class="truncate">{value}</span></span>{ic(icon)}</a></li>'


def settings_main(extra=""):
    return (f'<div class="app">{root_bar("Settings")}<main class="content page">'
            f'<div class="group"><ul class="list">{nrow("Portion size", "Size 6 · about 11 seconds of food", "settings/portion/idle")}{nrow("Pet and time", "Milo · Guayaquil time", "settings/pet/pristine")}{nrow("Change PIN", "Keeps guests from feeding", "settings/pin/pristine")}</ul></div>'
            f'<div class="group"><ul class="list">{nrow("Advanced", "Motor direction, speed, anti-jam", "settings/advanced/loaded")}{nrow("Reset WiFi", "Connected to PERIQUITO", "settings/main/reset", "wifi", "danger-row")}</ul></div>'
            f'<p class="footnote">PetFeeder 2.0.0 · petfeeder.local · 192.168.1.223</p></main>{extra}{nav("Settings")}</div>')


def sub(title, body, foot="", extra=""):
    f = f'<div class="wizard"><div class="foot">{foot}</div></div>' if foot else ""
    return f'<div class="app">{back_bar(title, "settings/main/loaded")}<main class="content page">{body}</main>{f}{extra}</div>'


def portion(size=6, secs=11, mid="", testing=False, cooldown=False):
    # Same wording and footnote as the Feed button on Home while the pause after a feed lasts.
    test = (f'<button class="btn danger block" data-state-to="tested">{ic("square")} Stop test</button>' if testing else
            f'<div class="stack"><button class="btn secondary block" disabled>{ic("paw-print")} Ready in 0:25</button><p class="footnote">A short pause between feeds protects the motor.</p></div>' if cooldown else
            f'<button class="btn secondary block" data-state-to="testing">{ic("paw-print")} Test feed 1 portion</button>')
    body = (f'<p class="muted" style="margin:0">Put a bowl under the feeder, run a test and adjust until one portion looks right. Every feed gives 1 to 5 of these portions.</p>'
            f'<div class="group" style="padding:var(--space-4)"><div class="portion"><span class="plabel">One portion</span><span class="sizeval num">{size}</span></div>'
            f'<div class="slider"><input type="range" min="1" max="20" value="{size}" aria-label="Portion size, 1 to 20"><div class="ends"><span>Smaller</span><span>About {secs} seconds of food</span><span>Bigger</span></div></div></div>{mid}')
    return sub("Portion size", body, test + '<button class="btn block" data-goto="settings/main/saved">Save portion size</button>')


TEST_HINT = "Too little? Slide to a bigger size and test again. Looks right? Save it."


def toggle_row(title, text, on):
    return f'<li class="list-item"><span class="text"><span>{title}</span><span>{text}</span></span><label class="switch"><input type="checkbox"{" checked" if on else ""} aria-label="{title}"></label></li>'


def advanced(extra="", jam=True, back="30", back_err=""):
    # The two wiggle fields only exist while the anti-jam switch is on.
    more = (field("Back off (degrees)", back, "0 to 180, and not more than the travel below.", back_err, extra=NUM)
            + field("Every (degrees of travel)", "45", "15 to 720. How far the feeder turns between two wiggles.", extra=NUM)) if jam else ""
    body = (callout("warning", "triangle-alert", "For tinkering only", "The defaults suit the standard motor. Change these if the feeder turns the wrong way or jams.", cls="")
            + f'<div class="group"><ul class="list">{toggle_row("Reverse motor direction", "Turn on if food moves back into the hopper", False)}'
            + f'{toggle_row("Anti-jam wiggle", "Short back-and-forth moves while feeding, to shake loose stuck kibble", jam)}</ul></div>'
            + field("Step delay (microseconds)", "1600", "900 to 5000. Higher is slower, smoother and stronger.", extra=NUM)
            + more
            + field("Pause between feeds (seconds)", "30", "0 to 600. Protects the motor after each feed.", extra=NUM)
            + '<button class="btn text block" data-state-to="restore">Restore defaults</button>')
    return sub("Advanced", body, '<button class="btn block" data-goto="settings/main/saved">Save</button>', extra)


def pet_time(clock="The feeder's clock shows 4:12 PM, set from the internet.", name="Milo", name_err="", zone=TZ, offer=False, save=True):
    # The timezone is display-only. It changes only through the offer below, never by itself.
    mine = callout("info", "clock", "This phone is on Europe/Madrid (GMT+1)", "Feed times follow the feeder's timezone.",
                   '<div><button class="btn text" data-state-to="zone-taken">Use this phone\'s timezone</button></div>', cls="") if offer else ""
    go = ' data-goto="settings/main/saved"' if save else ""
    return sub("Pet and time", field("Pet's name", name, "" if name_err else "Up to 24 characters", name_err) + field("Timezone", zone, clock, readonly=True) + mine,
               f'<button class="btn block"{go}>Save</button>')


page("settings", "Settings", "Features", "Things set once and rarely touched. The portion size is first because it is the one people actually tune.",
     screen("main", "Settings", "Entry list. Most used first; the destructive action is last and visually distinct.",
            state("loaded", "Loaded", "Settings tab opened", settings_main()),
            state("saved", "Saved", "A sub-screen was saved", settings_main(snack("Saved", host="above-nav")), "T3 confirmation after returning from a sub-screen."),
            state("reset", "Reset WiFi (dialog)", "Reset WiFi tapped",
                  settings_main(dialog("Reset WiFi?", "The feeder forgets PERIQUITO and opens its own PetFeeder network so you can set it up again. You'll also choose a new PIN. Milo's schedule and log are kept.",
                                       '<button class="btn text" data-state-to="loaded">Keep WiFi</button><button class="btn danger" data-goto="shell/restart/restarting">Reset WiFi</button>')),
                  "T6: it cuts the connection this page runs on, so it needs a decision. Buttons name the outcome."),
            ),
     screen("portion", "Portion size", "Tune how much food one portion is. Primary action: Save; Test feed is the tool to get there.",
            state("idle", "Adjusting", "Screen opened", portion()),
            state("testing", "Test running", "Test feed tapped", portion(mid='<div class="group" style="padding:var(--space-4)"><div class="feedstatus"><strong>Testing 1 portion…</strong><span class="muted">About 6 seconds left</span></div><div class="bar" style="margin-top:var(--space-3)"><span style="width:40%"></span></div></div>', testing=True),
                  "Test feeds are logged as fed by hand, so the daily count stays true."),
            state("tested", "Test done", "Test feed finished", portion(7, 13, callout("success", "check", "Test done at size 7", TEST_HINT, cls=""), cooldown=True),
                  "Inline success next to the control it refers to, because the user's next step is right there. The pause after a feed applies to tests too, so the Test button counts down before the next try."),
            state("tested-elsewhere", "Test done, size not known", "A test ended that this page did not start: the page was reloaded during the test, or another phone ran it",
                  portion(mid=callout("success", "check", "Test done", TEST_HINT, cls=""), cooldown=True),
                  "The title names a size only for a test this page started with its own slider value. Otherwise it would show this slider's value, which may not be the size that was tested."),
            state("cooldown", "Pause after a feed", "Screen opened less than 30 seconds after any feed", portion(cooldown=True),
                  "While the feeder is in its pause the Test button is disabled and reads Ready in m:ss, with the same footnote as the Feed button on Home. The screen keeps asking the feeder for its state while it is open, so the countdown and a feed started elsewhere show up here."),
            ),
     screen("pet", "Pet and time", "Name used in the app. The timezone the schedule runs in is shown, not typed.",
            state("pristine", "Pristine", "Screen opened", pet_time(),
                  "The timezone is display-only: it was taken from the phone during setup. The line under it says what the feeder's clock shows and where that time came from."),
            state("error", "Name missing", "Saved with an empty name", pet_time(name="", name_err="Enter your pet's name, for example Milo", save=False),
                  "T1. The Save button stays enabled; pressing it explains what's missing."),
            state("clock-phone", "Clock set from the phone", "No internet time since the last power cut; a phone opened the page", pet_time("The feeder's clock shows 4:12 PM, set from your phone.")),
            state("clock-rtc", "Clock kept over a restart", "The feeder restarted without losing power and has not reached the internet yet", pet_time("The feeder's clock shows 4:12 PM, kept since the last restart.")),
            state("clock-none", "Clock not set", "Power came back and neither the internet nor a phone has set the time", pet_time("The feeder's clock is not set yet."),
                  "Rare on this screen: opening the app sets the clock from the phone within a moment."),
            state("other-zone", "Phone in another timezone", "The phone's timezone differs from the feeder's", pet_time(offer=True),
                  "The zone only changes when asked: a phone on holiday must not move the feed times by itself."),
            state("zone-taken", "Phone's timezone taken", "Use this phone's timezone tapped", pet_time(zone="Europe/Madrid (GMT+1)", clock="Taken from your phone. Save to apply."),
                  "Nothing is sent until Save."),
            ),
     screen("pin", "Change PIN", "Replace the 4 digit PIN that unlocks the app on each phone.",
            state("pristine", "Pristine", "Screen opened",
                  sub("Change PIN", field("Current PIN", "", typ="password", extra=' inputmode="numeric"') + field("New PIN", "", "4 digits", typ="password", extra=' inputmode="numeric"') + field("Repeat new PIN", "", typ="password", extra=' inputmode="numeric"'),
                      '<button class="btn block" data-goto="settings/main/saved">Change PIN</button>')),
            state("wrong", "Wrong current PIN", "Current PIN doesn't match",
                  sub("Change PIN", field("Current PIN", "1234", err="That isn't the current PIN", typ="password") + field("New PIN", "4821", "4 digits", typ="password") + field("Repeat new PIN", "4821", typ="password"), '<button class="btn block">Change PIN</button>'), "T1."),
            state("mismatch", "New PINs differ", "Repeat doesn't match",
                  sub("Change PIN", field("Current PIN", "1234", typ="password") + field("New PIN", "4821", "4 digits", typ="password") + field("Repeat new PIN", "4812", err="The two new PINs don't match. Type the same 4 digits twice.", typ="password"), '<button class="btn block">Change PIN</button>'), "T1."),
            state("locked", "Locked", "5 wrong tries at the current PIN",
                  sub("Change PIN", lock_note() + field("Current PIN", "1234", typ="password") + field("New PIN", "4821", "4 digits", typ="password") + field("Repeat new PIN", "4821", typ="password"),
                      '<button class="btn block" disabled>Try again in 0:48</button>'),
                  "The same lock and the same T4 notice as on the PIN screen: wrong tries here and there count together. The button carries the countdown."),
            ),
     screen("advanced", "Advanced", "Motor tuning for people who built or repaired the feeder.",
            state("loaded", "Loaded, anti-jam on", "Screen opened with the anti-jam wiggle switched on", advanced(),
                  "Step delay accepts 900 to 5000; the standard value is 1600. Back off and Every belong to the anti-jam wiggle and appear with its switch."),
            state("jam-off", "Anti-jam off", "Screen opened with the standard values, or the switch turned off", advanced(jam=False),
                  "With the wiggle off its two fields are hidden; their values are kept for the next time."),
            state("back-error", "Back off too large", "Saved with a back off larger than the travel between wiggles",
                  advanced(back="60", back_err="Back off can't be more than the travel between wiggles"),
                  "T1. A number outside its range reads: Type a whole number from 0 to 180."),
            state("restore", "Restore defaults (dialog)", "Restore defaults tapped",
                  advanced(dialog("Restore motor defaults?", "Direction, anti-jam wiggle, step delay and pause go back to the standard values. Portion size, schedule and log stay as they are.",
                                  '<button class="btn text" data-state-to="loaded">Keep my values</button><button class="btn danger" data-state-to="loaded">Restore defaults</button>')),
                  "T6: values that took trial and error to find can't be brought back."),
            ))

# ---------- Setup wizard ----------
def wiz(step, title, lead, body, foot="", banner=""):
    # step 0: the WiFi re-pick from the fallback screen reuses these screens without the "Step n of 4" header.
    dots = "".join(f'<span class="{"on" if i < step else ""}"></span>' for i in range(4))
    head = f'<div class="steps" role="img" aria-label="Step {step} of 4">{dots}</div>' if step else ""
    eyebrow = f"Step {step} of 4" if step else "PetFeeder setup"
    f = f'<div class="foot">{foot}</div>' if foot else ""
    return (f'<div class="app wizard">{head}'
            f'<main class="content"><div><p class="eyebrow">{eyebrow}</p><h1>{title}</h1><p class="lead">{lead}</p></div>{banner}{body}</main>{f}</div>')


def net(name, bars="wifi", go="setup/wifi/password", lock=True):
    # An open network shows no lock and skips the password step.
    return f'<li><a class="list-item" href="#" data-goto="{go}">{ic(bars)}<span class="text"><span class="truncate">{name}</span></span>{ic("lock") if lock else ""}</a></li>'


def nets(pw_go="setup/wifi/password", open_go="setup/pet/pristine"):
    return (net("PERIQUITO", go=pw_go) + net("VECINOS", go=pw_go) + net("Cafe Libre", go=open_go, lock=False)
            + net("Familia Balcazar Jobal 5G Extendida_EXT", "wifi-low", pw_go) + net("NETLIFE-Vecino", "wifi-low", pw_go))


def pin_screen(cells, msg, foot='<button class="btn text block" data-state-to="forgot">I forgot the PIN</button>', banner="", lead="To feed Milo from this phone. You only do this once."):
    return (f'<div class="app wizard"><main class="content center">{banner}<span class="avatar" style="width:64px;height:64px">{ic("paw-print")}</span>'
            f'<div><h1>Enter the PIN</h1><p class="lead">{lead}</p></div>{cells}{msg}</main><div class="foot">{foot}</div></div>')


def connecting(step, ssid, go, late=False):
    wait = callout("info", "wifi", "Still waiting for the feeder", "Join PetFeeder-3F2A again, or if your phone is back on your home WiFi open petfeeder.local", cls="") if late else ""
    return wiz(step, f"Connecting to {ssid}", "This takes up to 30 seconds. Keep this page open.",
               f'<div class="stack center" style="padding:var(--space-8) 0" data-goto="{go}"><div class="spinner"></div><p class="muted" style="margin:0">Joining your WiFi…</p></div>'
               f'<p class="footnote">If this page closes, join {ssid} and open petfeeder.local</p>{wait}')


def done(ap=False, ip=True, extra=""):
    alt = '<span class="muted">If that doesn&#39;t open, use 192.168.1.223</span>' if ip else ""
    foot = ("" if ap else '<div class="foot"><button class="btn block" data-goto="access/pin/empty">Open PetFeeder</button></div>') + extra
    return (f'<div class="app wizard"><main class="content center">{BOWL}<div><h1>Milo\'s feeder is ready</h1><p class="lead">It\'s now on PERIQUITO and this setup network will switch off.</p></div>'
            f'<div class="group" style="padding:var(--space-4);align-self:stretch"><ol class="howto"><li>Switch your phone back to <strong>PERIQUITO</strong>.</li><li>Open this address and save it to your home screen:</li></ol>'
            f'<div class="addr" style="margin-top:var(--space-3)"><strong>petfeeder.local</strong>{alt}</div></div></main>{foot}</div>')


def lost(error="", busy=False, extra="", paused=False, sched=True, gone=False):
    # The "can't connect" screen of a configured feeder, shown on its own network. Three actions: the filled one
    # is the screen's only primary, "Feed Milo by hand" is a text button with the hand icon.
    # sched=False: no feed time, or the schedule is off. gone=True: the feeder stopped answering.
    off = " disabled" if gone else ""
    again = ('<button class="btn outline block is-loading" aria-busy="true" data-state-to="still">Try PERIQUITO again</button>' if busy else
             f'<button class="btn outline block" data-state-to="trying"{off}>Try PERIQUITO again</button>')
    hand = f'<button class="btn text block" data-state-to="feed-pin"{off}>{ic("hand")} Feed Milo by hand</button>'
    if gone:
        error = callout("error", "wifi-off", "Can't reach the feeder", "If your home WiFi is back, the feeder has switched this network off. Switch your phone back to PERIQUITO and open petfeeder.local. If not, check that the feeder is plugged in and that your phone is still on PetFeeder-3F2A.", cls="") + error
    return (f'<div class="app wizard"><main class="content"><div><p class="eyebrow">PetFeeder setup</p><h1>The feeder can\'t connect to PERIQUITO</h1><p class="lead">It keeps trying on its own.{"" if paused or not sched else " Milo&#39;s schedule is still running."}</p></div>'
            + error
            # Without its clock the feeder gives no scheduled feed, so the screen stops saying that it does.
            + (callout("info", "clock", "Schedule paused", "The feeder lost its clock in the power cut. Enter your PIN to set it from this phone and restart Milo's schedule.",
                       '<div><button class="btn text" data-state-to="clock-pin">Enter PIN</button></div>', cls="") if paused else "")
            + callout("warning", "wifi-off", "Offline since 3:40 PM", "If your WiFi is down, there's nothing to do: the feeder reconnects when it's back. If you changed your router or password, choose the WiFi again.", cls="")
            + f'</main><div class="foot"><button class="btn block" data-state-to="pin"{off}>Choose WiFi again</button>{again}{hand}</div>{extra}</div>')


NETS = nets()
OTHER = f'<button class="btn text block" data-state-to="other">My WiFi isn\'t listed</button>'
WIFI_T, WIFI_L = "Connect the feeder to your WiFi", "Pick your home WiFi. The feeder uses it so you can reach it from your phone."
PW_FOOT = '<button class="btn block" data-goto="setup/pet/pristine">Next</button><button class="btn text block" data-state-to="list">Choose another WiFi</button>'
PET_FOOT = '<button class="btn block" data-goto="setup/pin/enter">Next</button>'
page("setup", "Setup", "Features", "First-time setup, shown when the phone joins the feeder's own PetFeeder-3F2A network. Four steps, one decision per screen, no navigation bar.",
     screen("wifi", "1 · WiFi", "Primary action: pick the home WiFi and enter its password.",
            state("list", "Networks found", "Scan finished", wiz(1, WIFI_T, WIFI_L, f'<div class="group"><ul class="list">{NETS}</ul></div>',
                  OTHER + f'<button class="btn outline block" data-state-to="scanning">{ic("rotate-cw")} Scan again</button>'),
                  "Long network names truncate; the lock shows a password is needed. A network without a lock (Cafe Libre) is open: picking it skips the password step and goes straight to step 2."),
            state("scanning", "Scanning", "Wizard opened or Scan again tapped", wiz(1, WIFI_T, WIFI_L, '<div class="stack center" style="padding:var(--space-8) 0" data-state-to="list"><div class="spinner"></div><p class="muted" style="margin:0">Looking for WiFi networks…</p></div>'),
                  "A scan takes a few seconds and the layout isn't known yet, so a spinner with a label."),
            state("none", "No networks found", "Scan found nothing", wiz(1, WIFI_T, WIFI_L, f'<div class="empty" style="padding:var(--space-6) 0">{ic("wifi-off")}<h2>No WiFi found</h2><p>Move the feeder closer to your router, then scan again. The feeder only sees 2.4 GHz networks.</p></div>',
                  f'<button class="btn block" data-state-to="scanning">{ic("rotate-cw")} Scan again</button>' + OTHER)),
            state("other", "Network not listed", "My WiFi isn't listed tapped", wiz(1, WIFI_T, "Type the name exactly as it appears on your other devices.", field("WiFi name", "", "Capital letters matter") + field("Password", "", "Leave it empty if the WiFi has no password", typ="password"), PW_FOOT)),
            state("password", "Password", "Network picked", wiz(1, "Password for PERIQUITO", "It's usually on a sticker on your router.", field("WiFi password", "", "At least 8 characters", typ="password") + '<label class="check"><input type="checkbox"> Show password</label>', PW_FOOT)),
            state("short", "Password too short", "Next tapped with fewer than 8 characters", wiz(1, "Password for PERIQUITO", "It's usually on a sticker on your router.", field("WiFi password", "peri", err="WiFi passwords have at least 8 characters", typ="text") + '<label class="check"><input type="checkbox" checked> Show password</label>', PW_FOOT), "T1."),
            state("wrong", "Wrong password", "The feeder tried to connect and was refused", wiz(1, "Password for PERIQUITO", "It's usually on a sticker on your router.", field("WiFi password", "periquito2024", err="PERIQUITO didn't accept this password. Check capital letters and try again.", typ="text") + '<label class="check"><input type="checkbox" checked> Show password</label>',
                  '<button class="btn block" data-goto="setup/connecting/connecting">Try again</button><button class="btn text block" data-state-to="list">Choose another WiFi</button>'), "T1 on the field that caused it. The user comes back here from the connecting step with everything else kept."),
            ),
     screen("pet", "2 · Pet and time", "Primary action: name the pet. The timezone is taken from the phone and only shown.",
            state("pristine", "Pristine", "Step 2 opened", wiz(2, "Who is this feeder for?", "The name appears in the app. The timezone keeps feed times right.", field("Pet's name", "Milo", "Up to 24 characters") + field("Timezone", TZ, "Taken from your phone", readonly=True), PET_FOOT),
                  "The timezone can't be typed: it is the phone's. When setup runs again after Reset WiFi or a forgotten PIN, the name is already filled in with the one the feeder remembers."),
            state("error", "Name missing", "Next tapped with an empty name", wiz(2, "Who is this feeder for?", "The name appears in the app. The timezone keeps feed times right.", field("Pet's name", "", err="Enter your pet's name, for example Milo") + field("Timezone", TZ, "Taken from your phone", readonly=True), PET_FOOT), "T1."),
            ),
     screen("pin", "3 · PIN", "Primary action: choose a 4 digit PIN.",
            state("enter", "Choose PIN", "Step 3 opened", wiz(3, "Choose a PIN", "4 digits. Each phone asks for it once, so guests on your WiFi can't feed Milo or change settings.", pin(2) + '<p class="pin-msg">Use the number keys</p>', '<button class="btn block" data-state-to="confirm">Next</button>')),
            state("confirm", "Repeat PIN", "4 digits entered", wiz(3, "Repeat the PIN", "Type the same 4 digits again to make sure.", pin(4, cur=False), '<button class="btn block" data-goto="setup/connecting/connecting">Finish setup</button>')),
            state("mismatch", "PINs don't match", "Second entry differs", wiz(3, "Repeat the PIN", "Type the same 4 digits again to make sure.", pin(0, err=True) + f'<p class="pin-msg err">{ic("circle-alert")} Those didn\'t match. Type your PIN again.</p>',
                  '<button class="btn block">Finish setup</button><button class="btn text block" data-state-to="enter">Start over with a new PIN</button>'), "T1 style on the PIN cells: border, icon and text."),
            ),
     screen("connecting", "4 · Connecting", "No action: wait while the feeder joins the home WiFi.",
            state("connecting", "Connecting", "Finish setup tapped", connecting(4, "PERIQUITO", "setup/done/ap"),
                  "Tap the spinner to continue the prototype. A wrong password returns to step 1 with the T1 error. Phones often close the sign-in sheet when the feeder changes network, so the line under the spinner says where to go if that happens."),
            state("late", "Still waiting", "45 seconds without an answer from the feeder", connecting(4, "PERIQUITO", "setup/done/ap", late=True),
                  "The feeder's own WiFi drops for a moment while it joins the home network, so failed checks are not errors. After 45 seconds the page says how to find the feeder again instead of spinning forever."),
            state("out-of-reach", "WiFi out of reach", "Network not found or too weak when connecting",
                  wiz(4, "Couldn't connect to PERIQUITO", "Your settings are saved, so you don't have to type them again.", "",
                      '<button class="btn block" data-state-to="connecting">Try again</button><button class="btn outline block" data-goto="setup/wifi/list">Choose another WiFi</button>',
                      callout("error", "wifi-off", "The signal is too weak here", "Move the feeder closer to your router or choose another WiFi.", cls="")), "T4 inside the step, with the two ways forward as buttons."),
            ),
     screen("done", "Done", "Primary action: open the app on the home WiFi.",
            state("done", "Ready", "Feeder joined the home WiFi; page open on the home WiFi", done(),
                  "The address is the one thing to remember, so it is the largest text. The IP is the fallback for phones that can't open .local names."),
            state("ap", "Ready, still on the feeder's WiFi", "Feeder joined the home WiFi; the phone is still on PetFeeder-3F2A", done(ap=True),
                  "On the feeder's own network there is nothing to open yet, so there is no button: the phone has to change WiFi first. This is the screen setup and the WiFi re-pick normally end on."),
            state("back", "Ready, the saved WiFi came back", "The can't connect screen was open when the feeder reached its saved WiFi again, after a re-pick that had failed",
                  done(ap=True, ip=False),
                  "The IP line is shown only when the feeder reports the address of this connection. After a failed re-pick its WiFi status still describes that attempt, so the line is left out instead of showing nothing useful."),
            state("after-feed", "Ready, after a feed by hand", "The WiFi came back while Feed by hand was open; the running feed has ended",
                  done(ap=True, extra=snack("Milo got 2 portions")),
                  "Feed by hand leaves for this screen only when no feed is running. How that feed went (given, stopped, or stopped by a problem) is said once more here, so it is not lost with the screen that showed it."),
            ),
     screen("fallback", "WiFi lost (fallback)", "Shown on the feeder's own network when a configured feeder can't reach the home WiFi for 2 minutes.",
            state("lost", "Can't connect", "Router changed, moved or switched off", lost(),
                  "T4. Reassures first (schedule still runs), then separates the two causes so nobody re-runs setup during a simple outage. Offline since is the phone's time minus how long the feeder has been offline. The page asks the feeder every 3 seconds and shows the Ready screen as soon as it is back on its WiFi, whichever button was used or none. Three actions, one of them primary: Choose WiFi again (filled), Try again (outline), Feed Milo by hand (text button with the hand icon). A pet name longer than 12 characters is left out of the last one: Feed by hand."),
            state("no-schedule", "Can't connect, nothing scheduled", "The same, on a feeder with no feed time or with the schedule switched off", lost(sched=False),
                  "The sentence about the schedule is there only when a scheduled feed can really fire: the schedule is on, has at least one feed time, and the feeder knows the time."),
            state("feed-pin", "PIN to feed by hand", "Feed Milo by hand tapped on a phone without a session",
                  pin_screen(f'<a href="#" data-goto="home/direct/idle" style="text-decoration:none">{pin(0)}</a>', '<p class="pin-msg">Use the number keys</p>',
                             '<button class="btn text block" data-goto="access/pin/forgot">I forgot the PIN</button><button class="btn text block" data-state-to="lost">Back</button>',
                             lead="To feed Milo from this phone."),
                  "Feeding needs no WiFi, only the PIN. It is asked only when this phone has no session: one from the home WiFi, from Enter PIN, from a WiFi re-pick or from an earlier feed by hand is enough, and the tap then leads straight to Feed by hand. The right PIN also sets the feeder's clock from this phone. Back sits where the Feed Milo by hand button was, so it ignores taps for its first 0.6 seconds. Tap the cells to continue the prototype."),
            state("unreachable", "Can't reach the feeder", "The feeder did not answer two checks in a row", lost(gone=True),
                  "T4 error right after the heading, with the text of Feed by hand: on this network the likeliest reason is that the WiFi is back and the feeder has switched this network off. The three buttons would only fail, so they are off until the feeder answers again. Still can't connect is never said without an answer from the feeder."),
            state("paused", "Clock lost: schedule paused", "Power cut while the WiFi is down; the feeder has feed times switched on and does not know the time",
                  lost(paused=True),
                  "T4 info above the standing warning. A feeder with feed times takes the time only from a phone that has entered the PIN: whoever sets an unknown clock decides when the feeds fire, and this network is open. So the sentence about the schedule is gone and the way to restart it is one tap away."),
            state("clock-pin", "PIN to set the clock", "Enter PIN tapped in the Schedule paused notice",
                  pin_screen(f'<a href="#" data-state-to="lost" style="text-decoration:none">{pin(0)}</a>', '<p class="pin-msg">Use the number keys</p>',
                             '<button class="btn text block" data-goto="access/pin/forgot">I forgot the PIN</button><button class="btn text block" data-state-to="paused">Back</button>',
                             lead="To set the feeder's clock and restart Milo's schedule."),
                  "The lead says what the PIN is for. A right PIN sets the clock from this phone and returns to the can't connect screen, now without the notice and with the schedule sentence back. Tap the cells to continue the prototype."),
            state("trying", "Trying again", "Try PERIQUITO again tapped", lost(busy=True),
                  "The feeder makes one attempt right away. The button stays busy for up to 15 seconds; tap it to see the outcome when the WiFi is still gone."),
            state("still", "Still can't connect", "15 seconds passed without a connection", lost(extra=snack("Still can't connect to PERIQUITO.")), "T3. The screen stays, the feeder keeps trying on its own."),
            state("pin", "PIN before choosing WiFi", "Choose WiFi again tapped",
                  pin_screen(f'<a href="#" data-state-to="repick" style="text-decoration:none">{pin(0)}</a>', '<p class="pin-msg">Use the number keys</p>',
                             '<button class="btn text block" data-goto="access/pin/forgot">I forgot the PIN</button><button class="btn text block" data-state-to="lost">Back</button>',
                             lead="To change the feeder's WiFi."),
                  "Changing the WiFi always asks for the PIN first, also on a phone that was unlocked before: anyone near the feeder can join its open network. Tap the cells to continue the prototype."),
            state("repick", "Choose WiFi again", "PIN accepted",
                  wiz(0, WIFI_T, WIFI_L, f'<div class="group"><ul class="list">{nets("setup/fallback/repick-password", "setup/fallback/repick-connecting")}</ul></div>',
                      f'<button class="btn text block">My WiFi isn\'t listed</button><button class="btn outline block">{ic("rotate-cw")} Scan again</button><button class="btn text block" data-state-to="lost">Back</button>'),
                  "Only the WiFi step and Connecting are shown, without the step counter. Pet name, timezone and PIN stay as they are."),
            state("repick-password", "Password", "Network picked",
                  wiz(0, "Password for VECINOS", "It's usually on a sticker on your router.", field("WiFi password", "", "At least 8 characters", typ="password") + '<label class="check"><input type="checkbox"> Show password</label>',
                      '<button class="btn block" data-state-to="repick-connecting">Next</button><button class="btn text block" data-state-to="repick">Choose another WiFi</button>')),
            state("repick-connecting", "Connecting", "Password entered", connecting(0, "VECINOS", "setup/done/ap"),
                  "On success the Ready screen follows. On failure the page returns to the can't connect screen with the reason, and the feeder goes back to trying PERIQUITO."),
            state("wrong", "New WiFi refused the password", "The re-pick failed with a wrong password",
                  lost(callout("error", "circle-alert", "VECINOS didn't accept the password", "Check capital letters, then choose the WiFi again.", cls="")),
                  "T4 above the standing warning. The saved WiFi is untouched until a new one really connects."),
            state("weak", "New WiFi out of reach", "The re-pick failed because the network was not found or too weak",
                  lost(callout("error", "wifi-off", "Couldn't connect to VECINOS", "The signal is too weak here. Move the feeder closer to your router or choose another WiFi.", cls=""))),
            ))

# ---------- Access (PIN) ----------
page("access", "PIN", "Features", "Asked once per phone, after setup or the first time a new phone opens the app.",
     screen("pin", "PIN entry", "Primary action: type the 4 digits. Unlocks as soon as the fourth digit is right.",
            state("empty", "Empty", "New phone opens petfeeder.local", pin_screen(f'<a href="#" data-goto="home/home/normal" style="text-decoration:none">{pin(0)}</a>', '<p class="pin-msg">Use the number keys</p>'), "Tap the cells to continue the prototype."),
            state("wrong", "Wrong PIN", "4 digits entered, not the PIN", pin_screen(pin(0, err=True), f'<p class="pin-msg err">{ic("circle-alert")} That PIN isn\'t right. 3 tries left.</p>'), "T1. Says how many tries remain before the lock."),
            state("locked", "Locked", "5 wrong tries", pin_screen(pin(0, cur=False), '<p class="pin-msg">You can try again in 0:48</p>', banner=lock_note()),
                  "T4 while the lock lasts, with a countdown. The first lock lasts one minute. The text names no time: the countdown shows what the feeder reports."),
            state("locked-again", "Locked again, for longer", "Another wrong PIN after a lock ran out",
                  pin_screen(pin(0, cur=False), '<p class="pin-msg">You can try again in 1:52</p>', banner=lock_note()),
                  "After a lock every further wrong PIN locks again at once, and each lock lasts twice as long as the one before: 2:00, 4:00, 8:00 and so on, up to 60:00. The right PIN, once the lock is over, starts the count again. While locked no PIN is accepted, the right one included."),
            state("locked-no-clock", "Locked, clock not set", "Locked while the feeder does not know the time",
                  pin_screen(pin(0, cur=False), '<p class="pin-msg">You can try again in 14:07</p>', banner=lock_note(sched=False)),
                  "Without its clock the feeder gives no scheduled feed, so the notice does not say the schedule keeps running. The same notice is shown when there is nothing scheduled: no feed time, or the schedule switched off."),
            state("forgot", "Forgot the PIN", "I forgot the PIN tapped",
                  f'<div class="app">{back_bar("Forgot the PIN", "access/pin/empty")}<main class="content page"><p style="margin:0">You can set a new PIN at the feeder itself. This needs no tools and keeps Milo\'s schedule and log.</p>'
                  f'<div class="group" style="padding:var(--space-4)"><ol class="howto"><li>Unplug the feeder, plug it back in and wait about 2 seconds. Do this <strong>3 times in a row</strong>.</li><li>On your phone, join the WiFi named <strong>PetFeeder-3F2A</strong>.</li><li>Follow the setup steps to choose your WiFi and a new PIN.</li></ol></div>'
                  f'<p class="footnote">The old WiFi and PIN keep working until the new setup is finished.</p></main></div>',
                  "Recovery needs physical access to the feeder, which is what makes the PIN worth having. Nothing is erased by the three restarts: if nobody finishes the setup, the feeder goes back to normal with the old WiFi and PIN after 10 minutes."),
            ))

# ---------- App shell ----------
page("shell", "App shell", "Foundations", "Navigation and the states that can appear on any tab.",
     screen("nav", "Navigation", "Four bottom tabs. Hidden during setup and PIN entry; sub-screens of Settings replace it with a back arrow.",
            state("tabs", "Tab bar", "Any main screen", schedule(), "Tap the tabs to move between the four main screens."),
            state("sub", "Sub-screen", "A Settings row opened", portion(), "Back arrow top left, title, primary action pinned to the bottom, no tab bar."),
            ),
     screen("unreachable", "Can't reach the feeder", "Same banner on every tab while requests fail. Reading stays possible, changing is disabled.",
            state("schedule", "On Schedule", "Feeder unplugged or phone off the home WiFi",
                  f'<div class="app">{root_bar("Schedule")}' + callout("error", "wifi-off", "Can't reach the feeder", "Check that it's plugged in and that your phone is on your home WiFi. Trying again every few seconds.")
                  + f'<main class="content page is-dim" aria-disabled="true">{master()}<div><h2 class="sec">4 of 6 feed times</h2><div class="group"><ul class="list">{"".join(srow(t, p, o) for t, p, o in FEEDS)}</ul></div></div></main>{nav("Schedule")}</div>',
                  "T4. Home shows the same banner (see Home, Can't reach the feeder)."),
            ),
     screen("restart", "Feeder restarting", "After Reset WiFi the feeder leaves the home network, so the page can't continue.",
            state("restarting", "Restarting", "Reset WiFi confirmed",
                  f'<div class="app"><div class="screen-error">{ic("power")}<h2>The feeder is switching to setup mode</h2><p>In a few seconds it opens its own WiFi named PetFeeder-3F2A. Join it on your phone to choose your WiFi and a new PIN.</p>'
                  f'<p data-goto="setup/wifi/scanning">If the setup steps don\'t open by themselves, open <strong>http://192.168.4.1/</strong> once your phone is on PetFeeder-3F2A.</p></div></div>',
                  "T5: this page has nothing left to show, so it explains exactly what to do next. No button: the page looks for the feeder quietly every 3 seconds and opens the setup steps by itself once the feeder answers in setup mode. The address is there for a phone whose page cannot find the feeder on the new network. Tap the second paragraph to continue the prototype. The setup that follows opens with the pet's name already filled in; the PIN is always chosen again."),
            ))

# ---------- Design system ----------
def fig(html, cap, w=""):
    s = f' style="width:{w}px"' if w else ""
    return f"<figure{s}>{html}<figcaption>{cap}</figcaption></figure>"


def sec(title, usage, body, note=""):
    n = f'<p class="v-note">{note}</p>' if note else ""
    return f'<div class="v-section"><h2>{title}</h2><p>{usage}</p><div class="v-specimen app">{body}</div>{n}</div>'


ICONS = "house,calendar-clock,history,settings,paw-print,minus,plus,square,wifi,wifi-off,wifi-low,check,circle-alert,triangle-alert,clock,hand,chevron-right,arrow-left,lock,trash-2,rotate-cw,power"
B = "Feed Milo now"
system = f'''<section class="v-page" data-page="ds" data-title="Design system" data-group="Foundations"><h1>Design system</h1>
<p class="v-lead">Warm Bowl: warm charcoal surfaces with one apricot accent, soft rounded shapes and plain sentences instead of dashboards. Three rules: one obvious action per screen, say it in words a cat owner would use, and never rely on color alone.</p>
<div class="v-section"><h2>Color primitives</h2><p>Raw ramps. Screens only use the semantic roles below.</p><div data-render="primitives"></div></div>
<div class="v-section"><h2>Semantic roles</h2><p>Dark theme only. Raised surfaces get lighter, not darker.</p><div data-render="roles"></div></div>
<div class="v-section"><h2>Contrast (WCAG 2.2 AA)</h2><p>Generated by the build from the tokens: text 4.5:1, large text and UI parts 3:1.</p><div data-render="contrast"></div></div>
<div class="v-section"><h2>Typography</h2><p>System fonts only, because the page is served from the feeder with no internet during setup. Headings use the rounded system face on iPhones and the normal system face elsewhere.</p><div class="v-card" data-render="type" data-sample="Milo was fed 3 times today"></div></div>
<div class="v-section"><h2>Spacing</h2><div class="v-card" data-render="space"></div></div>
<div class="v-section"><h2>Shape</h2><div data-render="radius"></div></div>
<div class="v-section"><h2>Elevation</h2><div data-render="elevation"></div></div>
<div class="v-section"><h2>Icons</h2><p>Lucide, 2px stroke. In the product only these icons are inlined as SVG; nothing loads from the internet.</p><div data-render="icons" data-names="{ICONS}"></div></div>
<div class="v-section"><h2>Illustrations</h2><p>One motif, the bowl, used only in empty states and at the end of setup.</p><div class="v-specimen">{fig(BOWL, "bowl · full")}{fig(BOWL_EMPTY, "bowl · empty")}</div></div>
''' + sec("Button", "One primary button per view. Labels are verbs that say what happens. Red is reserved for Stop and for confirming a destructive dialog.",
          fig(f'<button class="btn">{B}</button>', "primary") + fig(f'<button class="btn is-hover">{B}</button>', "hover") + fig(f'<button class="btn is-focus">{B}</button>', "focus") + fig(f'<button class="btn is-pressed">{B}</button>', "pressed")
          + fig(f'<button class="btn is-loading" aria-busy="true">{B}</button>', "loading") + fig(f'<button class="btn" disabled>{B}</button>', "disabled")
          + fig('<button class="btn secondary">Test feed 1 portion</button>', "secondary") + fig('<button class="btn outline">Add a feed time</button>', "outline") + fig('<button class="btn text">Keep WiFi</button>', "text")
          + fig('<button class="btn danger">Stop</button>', "danger") + fig('<button class="btn danger-text">Remove this feed time</button>', "danger text")
          + fig(f'<button class="btn feed" style="width:320px">{ic("paw-print")} {B}</button>', "feed · 64px, Home only"),
          "Height 52px, feed button 64px. A disabled button always has its reason written under it.") \
  + sec("Icon button and portion stepper", "The stepper sets 1 to 5 portions; the end buttons disable at the limits.",
        fig(f'<button class="icon-btn" aria-label="Back">{ic("arrow-left")}</button>', "icon button · 48px target") + fig(f'<button class="icon-btn" aria-label="Back" disabled>{ic("arrow-left")}</button>', "icon button · disabled") + fig(stepper(2), "stepper") + fig(stepper(1, lo=True), "at minimum") + fig(stepper(5, hi=True), "at maximum"),
        "48px targets with 8px between them. The value is announced politely to screen readers when it changes.") \
  + sec("Text field", "Always a visible label above. Errors replace the helper text and say how to fix it.",
        fig(field("Pet's name", "Milo", "Up to 24 characters"), "default", 280) + fig(field("Pet's name", "Mil", "Up to 24 characters").replace('class="field"', 'class="field is-focus"'), "focus", 280)
        + fig(field("WiFi password", "peri", err="WiFi passwords have at least 8 characters"), "error (T1)", 280) + fig(field("Timezone", "America/Guayaquil").replace('class="field"', 'class="field is-disabled"'), "disabled", 280)
        + fig(field("Timezone", TZ, "Taken from your phone", readonly=True), "read-only · shown, not typed", 280),
        "Height 52px. Error uses a 2px border, an icon and text. Read-only uses a quiet outline and softer text: the value matters, it just isn't typed here.") \
  + sec("PIN cells", "Four cells for setup and unlock. Digits are never shown.", fig(pin(0), "empty, first cell active") + fig(pin(2), "2 digits") + fig(pin(0, err=True), "error"), "One hidden numeric input drives the cells, so the phone shows its number keys.") \
  + sec("Switch, slider, tag", "Switches apply at once. The slider is only used for the portion size.",
        fig('<label class="switch"><input type="checkbox" checked aria-label="on"></label>', "switch · on") + fig('<label class="switch"><input type="checkbox" aria-label="off"></label>', "switch · off")
        + fig('<div class="slider"><input type="range" min="1" max="20" value="6" aria-label="Portion size"><div class="ends"><span>Smaller</span><span>Bigger</span></div></div>', "slider · 48px tall target", 280)
        + fig('<span class="tag next-tag">Next</span>', "tag · next feed") + fig('<div class="kibbles"><span></span><span></span><span></span><span class="off"></span><span class="off"></span></div>', "portion dots · given and planned")) \
  + sec("List rows and groups", "Rows live in rounded groups. A row is either a link with a chevron, a setting with a switch, or a log entry with an icon.",
        fig(f'<div class="group"><ul class="list">{srow("7:00 AM", 2)}{srow("10:00 PM", 1, False)}</ul></div>', "schedule rows", 340)
        + fig(f'<div class="group"><ul class="list">{L_S("7:00 AM")}{L_H("4:10 PM")}{lrow("12:30 PM", "Missed · 2 portions", WHY_OFF, "missed")}{lrow("3:00 PM", "Missed · 1 portion", WHY_STOP, "missed")}{lrow("6:30 PM", "About 1 of 2 portions", "Stopped by a problem", "stopped")}</ul></div>', "log rows: scheduled, by hand, missed (off), missed (skipped), stopped by a problem", 340)
        + fig(f'<div class="group"><ul class="list">{nrow("Portion size", "Size 6 · about 11 seconds of food", "#")}{nrow("Reset WiFi", "Connected to PERIQUITO", "#", "wifi", "danger-row")}</ul></div>', "settings rows, incl. destructive", 340),
        "Rows are at least 56px tall, 64px in groups.") \
  + sec("Navigation", "Bottom tabs on the four main screens; back arrow on sub-screens.", fig(nav("Home"), "bottom tabs · 64px tall") + fig(back_bar("Portion size", "#"), "sub-screen top bar", 358)) \
  + sec("Progress", "Feeds take from a few seconds to more than a minute, so progress is determinate and labelled.",
        fig('<div class="feedstatus"><strong>Feeding 2 portions…</strong><span class="muted">About 12 seconds left</span></div><div class="bar" style="margin-top:8px"><span style="width:45%"></span></div>', "feed progress", 300) + fig('<div class="spinner"></div>', "spinner · unknown duration")) \
  + sec("Empty state", "Explains what will appear and offers the first step.", fig(f'<div class="empty" style="padding:0">{BOWL_EMPTY}<h2>No feed times yet</h2><p>Add the times Milo should eat and the feeder takes care of it every day.</p><button class="btn">Add a feed time</button></div>', "empty", 320)) \
  + f'''<div class="v-section" id="errors"><h2>Error and feedback framework</h2>
<p>Each message has exactly one surface. Decide in this order: 1. Must the user decide before going on, or is it irreversible? Dialog (T6). 2. Tied to one input? Field error (T1). 3. Nothing left to show on the screen? Screen message (T5). 4. A condition that lasts? Banner (T4). 5. Otherwise a snackbar (T3). The form summary (T2) isn't used: no form here is longer than one screen.</p>
<div class="v-specimen app">
{fig(field("WiFi password", "periquito2024", err="PERIQUITO didn't accept this password. Check capital letters and try again."), "T1 · field error", 300)}
{fig('<div class="snackbar-host spec-static"><div class="snackbar"><span class="msg">6:30 PM feed removed</span><button class="btn text">Undo</button></div></div>', "T3 · snackbar, one action at most", 320)}
{fig(callout("error", "wifi-off", "Can't reach the feeder", "Check that it's plugged in and that your phone is on your home WiFi.", cls=""), "T4 · error banner", 320)}
{fig(callout("warning", "lock", "Too many wrong tries", "The PIN is locked. Each new lock lasts longer than the last.", cls=""), "T4 · warning", 320)}
{fig(callout("info", "clock", "The clock was reset by a power cut", "The time has been set from your phone.", cls=""), "T4 · info", 320)}
{fig(callout("info", "clock", "Schedule paused", "The feeder lost its clock in the power cut. Enter your PIN to set it from this phone and restart Milo's schedule.", '<div><button class="btn text">Enter PIN</button></div>', cls=""), "T4 · info with its one action", 320)}
{fig(callout("info", "wifi", "Connected straight to the feeder", "Your home WiFi is down. You can feed Milo and stop a feed from here. Everything else comes back with the WiFi.", cls=""), "T4 · standing info (Feed by hand)", 320)}
{fig(callout("success", "check", "Test done at size 7", "Looks right? Save it.", cls=""), "inline success", 320)}
{fig(f'<div class="screen-error" style="padding:0">{ic("power")}<h2>The feeder is switching to setup mode</h2><p>Join the WiFi named PetFeeder-3F2A to continue.</p></div>', "T5 · screen message", 320)}
{fig('<div class="dialog"><h2>Reset WiFi?</h2><p>The feeder forgets PERIQUITO and opens its own network. Milo&#39;s schedule and log are kept.</p><div class="actions"><button class="btn text">Keep WiFi</button><button class="btn danger">Reset WiFi</button></div></div>', "T6 · blocking dialog", 340)}
</div><p class="v-note">Removing a feed time is reversible, so it uses T3 with Undo. Only Reset WiFi and Restore defaults get a dialog.</p></div></section>'''
open(f"{HERE}/pages/system.html", "w").write(system)
print("pages written")
