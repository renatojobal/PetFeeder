# Design brief: PetFeeder

Status: iterating (full design v1 published, waiting for feedback)
Artifacts: options https://claude.ai/artifact/FsDYzVhux4GGv4G2TdFwJU · design https://claude.ai/artifact/2BqDfPymizR6jRfdq8ZjjB

## Product
- What it is: a local web app served by the ESP32 pet feeder itself. Set up the feeder on home WiFi, feed on demand, run a daily schedule, and see how many times the pet was fed.
- Users and context of use: household members, non-technical, on a phone browser on the home WiFi. Short sessions (a few seconds: check, feed, close).
- Platforms / viewports: phone only (desktop shows a centered phone-width column)
- Themes: dark only
- Accessibility target: WCAG 2.2 AA
- Implementation target (for platform conventions): plain HTML/CSS/JS, one small page served from ESP32 flash. No CDN, no web fonts, no images beyond inline SVG.

## Mood and brand
- Feels like: open, the three directions each take a different mood (warm and friendly / calm and minimal / playful and bold)
- Must not feel like:
- Fixed brand assets: none
- References and what's liked about each:
- Density:

## Content
- Language / locale: English only; time format follows the phone (12/24h)
- Voice and tone: plain, informal, short sentences, addresses the user as "you", uses the pet's name
- Sample data domain: one cat named Milo, dry kibble

## Screen inventory
| Feature | Screen | Primary action / question | Notes (data, destructive actions, offline) |
|---|---|---|---|
| Setup | Captive portal wizard | Connect the feeder to home WiFi | On the feeder's own PetFeeder-XXXX network. Steps: pick WiFi + password, pet name, timezone, set PIN, done (shows petfeeder.local + IP). Wrong password / network not found errors. |
| Navigation | Bottom tab bar | Move between Home, Schedule, Log, Settings | Four tabs, hidden during setup and PIN entry. |
| Access | PIN entry | Unlock this phone | Once per phone. Wrong PIN error. |
| Home | Home | Feed now | "Fed N times today", next scheduled feed, portion stepper 1 to 5, one tap feeds immediately (no confirm), large Stop while feeding, cooldown state, clock-unknown notice. |
| Home | Feed by hand (direct Home) | Feed now while the home WiFi is down | On the feeder's own PetFeeder-XXXX network, reached from the "can't connect" screen. Home without the tabs: Back, an info callout, and the same feed panel with Stop. PIN first unless the phone already has a session. |
| Schedule | Schedule list + edit | Turn the schedule on and set feed times | Master on/off. Up to 6 daily feeds: time, portions (1 to 5), own on/off. Delete a feed. Waiting state when clock unknown. |
| Log | Feed log | When and how much was the pet fed? | Grouped by day with a header like "Today · 3 feeds, 5 portions". Last ~200 entries: time, portions, source (manual / scheduled / missed). Empty state. |
| Settings | Settings | Tune the portion size | Base portion size + Test feed, pet name, timezone/clock, change PIN, Reset WiFi (destructive), Advanced: motor direction, step delay, anti-jam wiggle. |

## State plan (phase 3)
Tiers refer to the error framework: T1 field error, T3 snackbar, T4 inline banner, T5 screen error, T6 blocking dialog.

| Screen | States |
|---|---|
| Setup · WiFi | Scanning · networks found · none found (Scan again) · other network (type the name) · password entry · password too short (T1) |
| Setup · Pet and time | Pristine (timezone prefilled from the phone) · name missing (T1) · long name |
| Setup · PIN | Enter · confirm · PINs don't match (T1) |
| Setup · Connecting | Connecting · wrong password (back to password, T1) · network out of reach (T4, Try again / Choose another) |
| Setup · Done | Address petfeeder.local + IP, "switch your phone back to home WiFi" · on the feeder's own network (no button) · saved WiFi came back (no IP line) · after a feed by hand (T3 about the feed repeated) |
| Setup · Fallback | Feeder lost its WiFi: "Can't connect to PERIQUITO" (T4) with three actions: Choose WiFi again (PIN first), Try again, Feed Milo by hand; schedule keeps running · nothing scheduled (no sentence about the schedule) · clock lost in a power cut: "Schedule paused" (T4 info, Enter PIN) and its PIN step · PIN to feed by hand · can't reach the feeder (T4 error, the three buttons off) · Ready when the saved WiFi comes back by itself |
| PIN entry | Empty · wrong PIN (T1, attempts left) · locked (T4, countdown from the feeder: 1 minute, then twice as long each time, up to 60) · locked again · locked while the clock is not set · forgot PIN help |
| Home | Normal · feeding by hand (progress, Stop) · scheduled feed running · stopped early (T3) · feed done (T3) · cooldown (button disabled with countdown) · nothing fed yet today · 1 feed (singular) · schedule off (no next feed) · missed feed today · skipped feeds (three reasons) · after a power cut (T4 info) · can't reach feeder (T4, Feed disabled) · long pet name · short phone (feed panel not pinned) |
| Home · Feed by hand | Ready (no tabs, T4 info "Connected straight to the feeder") · just opened (Feed off for 1 second) · feeding (Stop, Back off) · just fed (T3, pause) · WiFi back during a feed (callout says so, Stop stays) · can't reach the feeder (T4 with its own text) · short phone |
| Schedule | Loaded · empty (first feed time) · schedule off (list dimmed) · full, 6 of 6 (Add disabled with reason) · add/edit sheet · duplicate time (T1) · deleted (T3 Undo) · couldn't save (T3 Retry) · changed on another phone (T3) |
| Log | Loaded, grouped by day · empty · day with missed feeds · day with skipped feeds · 1 feed (singular) · long list with end note ("Older feeds aren't kept") |
| Settings | Main list · saved (T3) |
| Settings · Portion size | Size control + Test feed · test running (Stop) · test done at size N · test done, size not known · pause after a feed |
| Settings · Pet, time | Name edit, name missing (T1) · timezone |
| Settings · Change PIN | Pristine · wrong current PIN (T1) · mismatch (T1) · locked (T4, button counts down) · changed (T3) |
| Settings · Reset WiFi | T6 dialog, names the consequence, "Keep WiFi" / "Reset WiFi" |
| Settings · Advanced | Motor direction · step delay · anti-jam wiggle · Restore defaults (T6) |
| App shell | Bottom tabs · can't reach feeder banner · feeder switching to setup mode (T5, no button, names http://192.168.4.1/) |

## Key flows to make clickable
- Setup wizard from WiFi list to Done
- PIN entry → Home → Feed now → feeding → done; Stop while feeding
- Schedule: add a feed time, delete with Undo, master switch off
- Settings → Portion size → Test feed; Reset WiFi dialog
- Bottom tabs between Home, Schedule, Log, Settings
- WiFi lost → Feed Milo by hand → PIN → Feed by hand → Feed now → feeding → WiFi back → Ready

## Decisions log
- 2026-12-03 · No Telegram, no cloud, home WiFi only · simplicity; the web page is the only interface
- 2026-12-03 · PIN protects the web page, entered once per phone · stop guests/kids feeding or changing settings
- 2026-12-03 · Amount is set in "portions" (base size tuned once with Test feed) · friendlier than turns, more honest than grams
- 2026-12-03 · Feed now always available; schedule has a master on/off; up to 6 daily feeds · user chooses manual, automatic or both
- 2026-12-03 · Missed scheduled feeds are always skipped and logged as missed · never feed late
- 2026-12-03 · Setup fallback: feeder reopens its own WiFi after ~2 min without connection; Reset WiFi in settings · no physical button
- 2026-12-03 · English only, dark only, phone only · Ren's choice; keeps the page small
- 2026-12-03 · One pet name, asked in setup · personal copy
- 2026-12-03 · Portions per feed 1 to 5; Feed now acts immediately with Stop · PIN already guards access
- 2026-12-03 · Brief and screen inventory confirmed by Ren · approval gate passed
- 2026-12-03 · Log grouped by day with daily totals · answers "how many times a day"
- 2026-12-03 · Forgot PIN: power-cycle the feeder 3 times to reopen setup mode (new WiFi + PIN, schedule and log kept) · no button on the hardware; needs physical access
- 2026-12-03 · "Clock not set" is not a Home/Schedule banner: opening the page sets the clock from the phone, so the visible state is an info banner after a power cut ("scheduled feeds were paused") · the banner would otherwise never be seen
- 2026-12-03 · Feed button uses the pet's name up to 12 characters, otherwise "Feed now" · long names break the button
- 2026-12-03 · Source files: src/gen.py generates src/pages/*.html; edit gen.py, not the pages · keeps 60+ states consistent
- 2026-12-03 · Design source updated to the firmware spec (docs/firmware/SPEC.md section 11, "Deviations"); the lines below are those changes, one each · the spec review changed behaviour after design v1
- 2026-12-03 · Advanced: step delay range is 900 to 5000 (standard value 1200) · the range the firmware accepts
- 2026-12-03 · Advanced: anti-jam copy is "Short back-and-forth moves while feeding, to shake loose stuck kibble" · the wiggle happens during the feed, not before it
- 2026-12-03 · Advanced: "Back off (degrees)" and "Every (degrees of travel)" appear while anti-jam is on; new states "Anti-jam off" and "Back off too large" (T1) · both values are tunable and back off may not exceed the travel
- 2026-12-03 · Advanced: new field "Pause between feeds (seconds)", 0 to 600; Restore defaults also resets the pause · the cooldown is a motor setting
- 2026-12-03 · Timezone is display-only ("Taken from your phone") in setup and in Pet and time; read-only field style added · the feeder stores the phone's zone and offset, it has no timezone list to pick from
- 2026-12-03 · Pet and time offers "Use this phone's timezone" when the phone's zone differs; applied on Save · a phone on holiday must not move the feed times by itself
- 2026-12-03 · Clock line names where the time came from: "set from the internet", "set from your phone", "kept since the last restart", "not set yet" · explains a wrong clock without a separate screen
- 2026-12-03 · Fallback: "Choose WiFi again" asks for the PIN first, then shows only the WiFi step and Connecting, without the step counter · the feeder's own network is open to anyone nearby; pet, timezone and PIN are not asked again
- 2026-12-03 · Fallback: after either button the page keeps checking the feeder; connected shows the Ready screen, a failed re-pick returns to the fallback screen with the reason; "Try again" has a busy state and a "Still can't connect" snackbar · the screen must never leave the user guessing
- 2026-12-03 · Fallback callout "Offline since" is the phone's time minus how long the feeder has been offline · the feeder's own clock may not be set
- 2026-12-03 · Connecting shows "If this page closes, join <WiFi> and open petfeeder.local", and after 45 seconds a "Still waiting for the feeder" hint · phones close the sign-in sheet when the feeder changes network
- 2026-12-03 · Ready screen has no "Open PetFeeder" button while the phone is still on the feeder's own network · nothing can open until the phone changes WiFi
- 2026-12-03 · Open networks show no lock and skip the password step; "My WiFi isn't listed" says to leave the password empty for an open network · no password to ask for
- 2026-12-03 · Portion size: new cooldown state, Test button disabled and reading "Ready in m:ss" with the same footnote as Home; the screen keeps polling the feeder while open · the pause after a feed applies to test feeds too
- 2026-12-03 · A log entry with status 3 (error or interrupted) is drawn like "stopped early" with the second line "Stopped by a problem", on Home and in the Log · an honest row after a restart or motor fault, without a new visual style
- 2026-12-03 · Scheduled feed rows and the feeding panel use the scheduled time ("6:30 PM feed") even if the motor started later · the owner thinks in feed times
- 2026-12-03 · Forgot-PIN copy: "Unplug the feeder, plug it back in and wait about 2 seconds. Do this 3 times in a row."; footnote says the old WiFi and PIN keep working until the new setup is finished · matches the timing the firmware needs; recovery erases nothing by itself
- 2026-12-03 · After Reset WiFi or a forgot-PIN recovery the wizard opens with the pet's name filled in; the PIN is always chosen again · the name is kept, the PIN is the thing being replaced
- 2026-12-03 · Settings footer shows the firmware version (PetFeeder 2.0.0) · it is the value the feeder reports
- 2026-12-03 · Design source updated to the second review round of the firmware and the page (SPEC sections 5, 8, 10.4 and 11); the lines below are those changes, one each · behaviour changed after the first build of the page
- 2026-12-03 · A scheduled feed that was not given is one "Missed" row whose second line says why: "The feeder was off", "Skipped · you pressed Stop", "Skipped · another feed was running", "Skipped · the clock changed"; new states "Skipped feeds" on Home and in the Log; day totals count all four as missed · the owner should see whether the feeder was off or something skipped the feed
- 2026-12-03 · PIN lock notice names no time: "The PIN is locked. Each new lock lasts longer than the last."; the countdown shows what the feeder reports (1 minute, then twice as long each time, up to 60:00); new states "Locked again" and, on Change PIN, "Locked" with the countdown on the button · supersedes "locked for 1 minute": the lock now escalates
- 2026-12-03 · Nothing says the schedule keeps running while the feeder's clock is not set: the lock notice drops that sentence (state "Locked, clock not set") and so does the fallback lead · without a clock no scheduled feed is given
- 2026-12-03 · Fallback after a power cut: info callout "Schedule paused" with the action "Enter PIN", then a PIN step with the lead "To set the feeder's clock and restart Milo's schedule." · a feeder with feed times takes the time only from a phone that knows the PIN, because whoever sets the clock decides when feeds fire and the feeder's own network is open
- 2026-12-03 · Fallback: the page asks the feeder every 3 seconds and shows the Ready screen as soon as it is back on its WiFi, with or without a button press; the IP line is left out when the feeder cannot report this connection's address (state "Ready, the saved WiFi came back") · supersedes "after either button the page keeps checking"
- 2026-12-03 · Reset WiFi screen: the "Show the setup steps" button is gone; a second paragraph names http://192.168.4.1/ and the page opens the setup steps by itself once the feeder answers in setup mode · the button led nowhere while the phone was still on the home WiFi
- 2026-12-03 · Portion size: "Test done" without a size when this page did not start the test (reload during a test, or another phone's test); "Test done at size N" otherwise · the slider may not show the size that was tested
- 2026-12-03 · Advanced: the standard step delay is 1600 (was 1200); the "about N seconds" examples follow it (size 6 is about 11 seconds) · the firmware now waits exactly the step delay, so the old number would run the motor faster than it ever ran
- 2026-12-03 · Schedule: a sheet belongs to its feed time, not to a row position; new snackbar "This feed time has changed. Check the list and try again." (state "Changed on another phone"); "Couldn't save the change" only after the list was read again and the change is not there · a request without an answer may still have arrived
- 2026-12-03 · A feed-ended snackbar is written from the feed's own log row and is not shown without that row · "Milo got N portions" without the row would be a guess
- 2026-12-03 · Design source updated to the third round ("Feed by hand" and the double-tap fixes, SPEC sections 7 and 11); the lines below are those changes, one each · a new feature and a review after the second build of the page
- 2026-12-03 · "Feed by hand": the "can't connect" screen gets a third action, "Feed Milo by hand" (text button with the hand icon, below the filled and the outline button), which opens Home without the tabs on the feeder's own network; confirmed by Ren · feeding must not depend on the home WiFi, and the router being down is exactly when the owner stands at the feeder with a phone
- 2026-12-03 · Feed by hand asks for the PIN (lead "To feed Milo from this phone.") unless this phone already has a session, from the home WiFi or from an earlier PIN on this network · the PIN boundary stays where it is; a phone the feeder knows is not asked twice
- 2026-12-03 · Feed by hand is Home itself minus what needs the WiFi: no tabs, no "Open schedule" link, no clock notice; top bar Back + "Feed by hand"; standing info callout "Connected straight to the feeder"; feed panel pinned 12 px above the bottom edge · one feed logic, and nothing on the screen leads somewhere that dies when this network switches off
- 2026-12-03 · WiFi back during a feed: Feed by hand stays until the feed is over, the callout reads "Your home WiFi is back. You can still stop this feed from here. When it's done, switch your phone back to PERIQUITO.", Back is off while a feed runs; the Ready screen that follows repeats the message about the feed (state "Ready, after a feed by hand") · Stop exists on this screen only and is never taken away from a running feed
- 2026-12-03 · Double taps: Feed is off for the first second of Feed by hand (state "Just opened"); Stop that has just replaced the page's own Feed, the confirming button of a dialog and Back on a PIN screen ignore taps for their first 0.6 seconds · they come up under the finger that tapped something else, and the second tap of a double tap must not feed, stop, reset or go back
- 2026-12-03 · "Can't reach the feeder" on the feeder's own network has its own text ("If your home WiFi is back, the feeder has switched this network off. …"), on Feed by hand and on the "can't connect" screen, which switches its three buttons off meanwhile (state "Can't reach the feeder") · there the likeliest reason is a good one, and "check your home WiFi" would point the wrong way
- 2026-12-03 · The sentences about the schedule ("is still running", "keeps running", "Scheduled feeds still run on their own") appear only when a scheduled feed can really fire: schedule on, at least one feed time, clock set; new state "Can't connect, nothing scheduled" · supersedes the clock-only rule of the second round
- 2026-12-03 · "Feed Milo by hand" uses the pet's name up to 12 characters, otherwise "Feed by hand" · the rule Feed now already had; a long name wrapped the button
- 2026-12-03 · Short phones (screen up to 600 px high): the feed panel is not pinned but the last thing on the page; states "Short phone" on Home and on Feed by hand, drawn in a 320 x 568 frame · a pinned panel left one row of Today in view; on Feed by hand with a full list this puts Feed below the fold, which is accepted
- 2026-12-03 · Design CSS: the overlay and the skeleton no longer use the `inset` shorthand; the icon button has a disabled style (Back while a feed runs) · same CSS as the product, which refuses `inset` for older phones

## Options history
- Round 1: A Warm Bowl (warm charcoal + apricot, rounded, sentence headline), B Quiet Appliance (cool graphite + mint, monospace numbers, hairlines), C Dinner Bell (ink violet + lime + coral, serif numerals) → A Warm Bowl chosen by Ren (2026-12-03), no remix
- Note: all type is system font stacks (no web fonts on the ESP32). Icons are Lucide in the design file; the product will inline the few SVGs it uses.

## Open questions
- None. (The two CSS points of the second round, the `inset` shorthand and the short-phone rule, are done: see the decisions log.)
