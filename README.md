# PetFeeder

A 3D-printed automatic pet feeder built around an ESP32. It serves its own small web page on
your home WiFi: open it on your phone to feed your pet now, set daily feed times and see
when and how much it was fed. No app, no account, no cloud.

The ESP32 runs MicroPython. The firmware lives in [`micropython/`](micropython/), the web
page in [`web/`](web/).

> Fork of [hardrive9000/PetFeeder](https://github.com/hardrive9000/PetFeeder) (hardware, 3D
> parts, schematics). The firmware here is a separate MicroPython project. Version 2 replaces
> the earlier Telegram bot with the local web page described below.

**Status: the firmware has been tested in the simulator and not yet on the board.** All the
logic (feeding, schedule, WiFi setup, PIN, log, the web page) runs and is tested on a
computer against a simulated ESP32. The one file that talks to the real hardware,
`micropython/petfeeder/hal_esp32.py`, was written with the board disconnected, and so were
the deploy tool and the on-device checks. Expect to fix small things on the first flash, run
the checks in [`tools/ondevice/README.md`](tools/ondevice/README.md) before trusting it with
your pet's meals, and read [Known limitations](#known-limitations).

## What it does

- **Feed now** from the phone: 1 to 5 portions, one tap, with a Stop button while it runs.
- **Daily schedule**: up to 6 feed times, each with its own number of portions. The feeder
  runs the schedule by itself; no phone has to be around.
- **Log**: the last 200 feeds, grouped by day, including missed and stopped ones.
- **Portion size** set from the page with a Test feed button. No reflashing, no editing files.
- **Setup from the phone**: the feeder opens its own WiFi, you pick your home WiFi, name your
  pet and choose a PIN.
- **PIN**: each phone enters it once. It keeps guests on your WiFi from feeding or changing
  settings.
- **Status LED** that shows what the feeder is doing.

## Hardware

- **ESP32 DevKit V1** (WROOM-32, 4 MB flash). The earlier firmware was verified on an
  ESP32-D0WD-V3.
- **28BYJ-48 stepper motor + ULN2003 driver board** (5 V). The motor is geared (about 64:1),
  so the auger turns at about 10 to 15 RPM: lots of torque, deliberately slow. A stepper only
  moves while it is driven, which is why the firmware measures a feed in steps, not seconds.
- Red **status LED** + resistor (100 to 330 ohm), and a **470 to 1000 µF** capacitor across
  the ULN2003 `+`/`−` supply to absorb the coil-current spikes.
- **Power:** the ULN2003 needs a solid **5 V**. The ESP32 `5V`/`VIN` pin (off USB) works for
  testing; a separate 5 V supply is better. **The ESP32 GND and the motor-supply GND must be
  common**, or the motor won't move.
- No button: everything is done from the phone, or by unplugging the feeder (see
  [Forgot the PIN](#forgot-the-pin)).
- Wiring diagram in [`Schematic/`](Schematic/) (`pet_feeder_stepper_schematic.png`).

### Pin map

The four stepper pins go to the ULN2003 board's `IN1` to `IN4` **in order**. A wrong order
makes the motor buzz instead of turning.

| GPIO | Role |
| ---- | ---- |
| 19 (`D19`) | ULN2003 `IN1` |
| 21 (`D21`) | ULN2003 `IN2` |
| 22 (`D22`) | ULN2003 `IN3` |
| 23 (`D23`) | ULN2003 `IN4` |
| 5  (`D5`)  | Status LED (lit when the pin is high) |

These are the defaults. There is no screen to change them: if you wire other pins, change
the `hw` block in `defaults()` in `micropython/petfeeder/settings.py` before the first
deploy. Pins from an old `config.json` are taken over automatically (see
[Upgrading](#upgrading-from-the-telegram-version)).

### 3D-printed parts

In [`3D/`](3D/): `MainBody`, `Hopper`, `LeadScrew_Top` / `LeadScrew_Bottom` (the auger),
`MotorMount`, `Elbow`. (`ServoMount` / `ServoShim` are from the upstream servo build and are
unused with the stepper.)

## Putting the firmware on the board

### 1. Tools on your computer

```sh
brew install micropython         # the MicroPython unix port and mpy-cross
pipx install esptool             # flashes MicroPython onto the ESP32
pipx install mpremote            # serial console; its Python also has the pyserial that tools/espctl.py needs
export ESP_PORT=/dev/cu.usbserial-XXXX          # your board's port: ls /dev/cu.usb*
PY=~/.local/pipx/venvs/mpremote/bin/python      # the Python to run tools/espctl.py with (used below)
```

### 2. Flash MicroPython (once; this wipes the board)

The firmware is written for **MicroPython v1.28** (`ESP32_GENERIC`). Download that build from
https://micropython.org/download/ESP32_GENERIC/ and write it:

```sh
esptool --port "$ESP_PORT" flash-id                 # confirm the chip is an ESP32
esptool --port "$ESP_PORT" erase-flash
esptool --port "$ESP_PORT" --baud 460800 write-flash -z 0x1000 ESP32_GENERIC-<date>-v1.28.<n>.bin
```

### 3. Deploy the feeder firmware

```sh
tools/deploy.sh                                # build, upload, restart the firmware and wait until it runs
tools/deploy.sh --port /dev/cu.usbserial-XXXX  # another serial port (default: $ESP_PORT, else /dev/cu.usbserial-0001)
tools/deploy.sh --py                           # upload the Python sources instead of compiled .mpy files
tools/deploy.sh --no-reset                     # upload only: the board stays at the REPL, the feeder is NOT running
tools/deploy.sh --dry-run                      # build and stage, print the file list; nothing is uploaded
```

What it does:

1. Builds the web page into one gzipped file (`web/build.py` writes
   `micropython/www/index.html.gz`).
2. Stages the board's files in `build/fs` (git-ignored): `main.py` as source,
   `micropython/petfeeder/*.py` compiled with `mpy-cross` (less memory used on the board), and
   the page. It prints the file list and the total size.
3. Uploads `build/fs` in **one** serial session
   (`tools/espctl.py sync build/fs --delete-stale --reset`). Files that did not change are
   skipped, so a second deploy is quick; every uploaded file is checked against its checksum;
   modules under `petfeeder/` that are no longer part of the firmware are removed from the
   board.
4. Restarts the firmware from inside that session and waits for the line the firmware prints
   when it boots (`petfeeder: boot count ...`). `done: the feeder is running the new firmware.`
   is printed only after that line came back. If it does not come within 10 seconds, the
   script stops with an error and shows the board's last output: **the feeder is then not
   running**. Unplug it and plug it back in, and read the console if it still does not start.

Options and related commands:

- `--dry-run` does steps 1 and 2 and stops: it builds the page, fills `build/fs`, prints the
  file list and opens no serial port.
- `--no-reset` skips step 4. The upload interrupts the firmware, so afterwards the board sits
  at the MicroPython prompt: no feeds, no web page. Start it with `$PY tools/espctl.py reset`
  or by unplugging it and plugging it back in.
- `$PY tools/espctl.py reset` restarts the firmware without the plug: it clears the
  power-cycle counter (see below), restarts the board with `machine.reset()` (a software
  restart, which does not count as a power-on) and reports
  `reset: firmware restarted and running` only after the firmware's boot line came back.
  Otherwise it exits with an error and the feeder is not running. Every other espctl command
  (`put`, `run`, `cat`, `sync` without `--reset`) leaves the board at the prompt with the
  firmware stopped: run `reset` when you are done.
- `--py` is for debugging: tracebacks show real line numbers, at the cost of more RAM. It is
  also the way out if your `mpy-cross` does not emit the `.mpy` version the board loads
  (v6.3; the script checks and tells you).
- The feeder's own data (`settings.json`, the feed log, an old `config.json`) is never
  uploaded, overwritten or deleted by a deploy.
- Run the same command again after changing the firmware or the page. There is no update
  over WiFi.

**Every opening of the serial port restarts the board.** The USB chip (CH340) pulses the
ESP32's reset line when a program opens the port, and the ESP32 cannot tell that from the
plug being pulled: the feeder loses its clock (until it has reached the internet again) and
counts one power-on. **Three openings in a row, each within about 6 seconds of the one
before, are the [forgot-PIN gesture](#forgot-the-pin)**: the feeder starts in setup mode,
ignores the saved WiFi and PIN for that boot, and scheduled feeds wait until it restarts by
itself after 10 minutes without a page request. Nothing is erased. So:

- To watch the feeder's log over USB: `mpremote connect "$ESP_PORT" repl` (exit with
  Ctrl-]). Open it once and leave it open; do not reconnect in quick succession.
- `tools/deploy.sh` and `tools/espctl.py` clear the counter at the end of each session, so
  their own openings never add up.
- A deploy opens the port too. After it the feeder has to get the time again: from the
  internet, or from a phone (see "The clock" in [Daily use](#daily-use)). Until then
  scheduled feeds wait.

On the first flash, go through [`tools/ondevice/README.md`](tools/ondevice/README.md): motor
spin and step timing (with a loaded hopper), memory budget, stop latency, WiFi errors and
boot time, plus a short list of things to check by eye.

## First-time setup (from your phone)

1. **Plug the feeder in.** The LED shows a slow double blink: it is waiting to be set up.
2. **Join the WiFi named `PetFeeder-XXXX`** on your phone (no password; `XXXX` is four
   characters that belong to your board). The setup page opens by itself. If it doesn't, open
   `http://192.168.4.1/`.
3. **Pick your home WiFi** and type its password. If it is not in the list, tap "My WiFi
   isn't listed" and type its name. Only 2.4 GHz networks are visible to the feeder.
4. **Name your pet.** The timezone is taken from your phone.
5. **Choose a 4-digit PIN** and type it a second time.
6. **Wait while the feeder connects** (up to 30 seconds). If the password was wrong you are
   taken back to the password step; nothing else has to be typed again.
7. The last screen shows the feeder's address. **Switch your phone back to your home WiFi and
   open `http://petfeeder.local/`**, enter the PIN, and save the page to your home screen.

The `PetFeeder-XXXX` network stays on for five more minutes and then switches off. Other
phones in the house just open `petfeeder.local` and enter the PIN once.

The setup network has no password, so do the setup when nobody you don't trust is within
WiFi range: see [Security notes](#security-notes).

## Daily use

The page has four tabs.

**Home.** Shows how many times your pet was fed today and what comes next. Choose 1 to 5
portions and tap **Feed now**; it starts at once. While it runs, the button becomes **Stop**.
After a feed the button rests for 30 seconds ("Ready in 0:25") to protect the motor.

**Schedule.** One switch for the whole schedule, and up to 6 feed times a day, each with its
own portions and its own switch. The same times repeat every day. A scheduled feed is never
given late: a feed time that the feeder notices more than two minutes after it has passed
(it was unplugged, or did not know the time) is skipped. A feed time that comes while
another feed is running waits its turn, for at most 10 minutes. A feed that was not given
shows up as *Missed*, with the reason on the second line:

| Second line | What happened |
| ----------- | ------------- |
| The feeder was off | It was unplugged at that time, or it was on but did not know the time (see "The clock" below) |
| Skipped · you pressed Stop | The feed was waiting for another feed to end, and you pressed Stop. Stop cancels the waiting feed too |
| Skipped · another feed was running | The feeder stayed busy with other feeds for 10 minutes |
| Skipped · the clock changed | The feeder's time or timezone jumped forward past the feed time |

**Log.** Every feed with its time and size, grouped by day, with the day's totals. Missed
feeds (with the same reasons) and feeds that were stopped are listed as such. The feeder
keeps the last 200.

**Settings.**

- **Portion size.** Put a bowl under the feeder, tap **Test feed 1 portion**, look at what
  came out, move the slider (1 to 20) and test again until one portion looks right. Then
  **Save**. Every feed gives 1 to 5 of these portions. Size 8 (the default) is two full turns
  of the auger, about 14 seconds by the firmware's own estimate.
- **Pet and time.** The pet's name. The timezone is shown, not typed; if your phone is in
  another timezone the screen offers "Use this phone's timezone".
- **Change PIN.** Other phones will have to enter the new PIN.
- **Advanced.** For tinkering: reverse the motor direction (if food moves back into the
  hopper), step delay (900 to 5000 microseconds per half-step, standard 1600; higher is
  slower and stronger; if the motor buzzes, stutters or stalls with food in the hopper,
  raise it), the anti-jam wiggle (short back-and-forth moves during a feed to shake loose
  stuck kibble), and the pause between feeds. "Restore defaults" brings the standard values
  back.
- **Reset WiFi.** See [Moving house](#moving-house-or-a-new-router).

**When the WiFi is down.** The feeder does not need WiFi to feed. **Scheduled feeds keep
running on their own as long as the feeder knows the time**, and it does unless the power
went out as well (see "The clock" below). What stops working is the page at
`petfeeder.local`. To feed by hand anyway:

1. **Join the WiFi named `PetFeeder-XXXX`** on your phone. The feeder opens it after 2
   minutes without its WiFi (the LED blinks very fast).
2. The page opens by itself and says "The feeder can't connect to …". If it doesn't open, go
   to `http://192.168.4.1/`.
3. Tap **Feed … by hand**, the last of the three buttons.
4. **Enter the PIN.** A phone that has entered it before is not asked again.
5. You get Home without the tabs: choose the portions and tap **Feed now**. **Stop** works
   as always. The arrow at the top leads back.

Opening this screen also sets the feeder's clock from your phone, so a schedule that a
power cut had paused runs again. The Schedule, Log and Settings tabs come back with the
WiFi. When the WiFi returns the feeder switches `PetFeeder-XXXX` off again, but never in the
middle of a feed: Stop stays within reach until the feed is over, and the page then tells
you to switch your phone back to your home WiFi.

**The clock.** The ESP32 has no battery, so after a power cut the feeder does not know the
time, and **scheduled feeds are paused until it does**. Feed times that pass meanwhile are
logged as missed. The clock comes back in one of these ways:

- **From the internet**, a few seconds after the feeder is back on your WiFi. Nothing to do.
- **From a phone that has entered the PIN**, when the WiFi works but the internet does not:
  the phone sets the clock just by opening the page. If feed times are switched on, Home
  then shows "The clock was reset by a power cut".
- **Power cut while the WiFi is down** (the router is off too, for example): after 2 minutes
  the feeder opens `PetFeeder-XXXX`. Join it; the page says "The feeder can't connect to …"
  and, if feed times are switched on, shows the notice **Schedule paused**. Tap **Enter
  PIN** and type the PIN: the clock is set from your phone and the schedule runs again,
  still without WiFi. (**Feed … by hand** on the same screen sets the clock too.)

A feeder that has feed times switched on takes the time only from a phone that knows the
PIN: whoever sets an unknown clock decides when the next feeds fire. (With no feed time
switched on there is nothing to protect, and any phone on the feeder's own network may set
the clock.)

**Wrong PIN.** Five wrong PINs in a row lock the PIN for one minute. After that every
further wrong PIN locks it again at once, each time for twice as long (2, 4, 8 … minutes) up
to one hour. The page counts the wait down. The right PIN, typed once a lock is over, ends
it and the count starts again. Phones that are already unlocked keep working during a lock,
and the schedule keeps running. The lock is one for the whole feeder: someone on your WiFi
who keeps typing wrong PINs can keep new phones out. The way out is at the feeder. If you
know the PIN, unplug the feeder and plug it back in once: the lock is not kept over a
restart. If you don't, see the next section.

## Forgot the PIN

You need to be at the feeder. No tools.

1. **Unplug the feeder, plug it back in and wait about 2 seconds. Do this 3 times in a row.**
   After the third time leave it plugged in. The LED stays on for 2 seconds to confirm.
2. On your phone, join the WiFi named `PetFeeder-XXXX`.
3. Go through the setup again: choose your WiFi and a new PIN.

The schedule, the log and the portion size are kept. The old WiFi and PIN keep working until
the new setup is finished: if nobody opens the setup page for 10 minutes, the feeder restarts
and carries on as before. While it waits in setup mode it is not on your WiFi and does not
know the time, so scheduled feeds are paused (a phone that was unlocked before sets the clock
when it opens the setup page).

The board's reset button counts exactly like the plug, and so does every opening of the USB
serial port (see [Deploy](#3-deploy-the-feeder-firmware)): three of those in quick succession
start the same thing. It is harmless, since nothing is erased and it ends by itself, but for
those 10 minutes the feeder is off your WiFi.

## Moving house, or a new router

- **Before you move** (the page still opens): **Settings → Reset WiFi**. The feeder forgets
  the WiFi and the PIN and opens `PetFeeder-XXXX` again; the page says "The feeder is
  switching to setup mode". Join `PetFeeder-XXXX`: the setup steps open by themselves, and if
  they don't, open `http://192.168.4.1/`. Set it up at the new place as in
  [First-time setup](#first-time-setup-from-your-phone). The pet's name, the schedule, the
  portion size and the log are kept.
- **Already moved, or the router or its password changed:** after 2 minutes without its WiFi
  the feeder opens `PetFeeder-XXXX` again (the LED blinks very fast). Join it; the page says
  "The feeder can't connect to …". Tap **Choose WiFi again**, enter the PIN and pick the new
  WiFi. Entering the PIN there also sets the feeder's clock, which it lost when it was
  unplugged for the move.
- **Just an outage?** Nothing to do. The feeder keeps trying and reconnects when the WiFi is
  back. The schedule keeps running without WiFi as long as the feeder stays powered, and you
  can still feed by hand from your phone: see "When the WiFi is down" in
  [Daily use](#daily-use). If the power went out as well, the schedule is paused until the
  clock is set: see "The clock" there.

## Status LED

| Pattern | Meaning |
| ------- | ------- |
| Two short flashes every 2 seconds | Waiting to be set up; `PetFeeder-XXXX` is open |
| Fast blink (5 per second) | Connecting to the home WiFi |
| A short blip every 3 seconds | Connected and idle |
| Solid on | Feeding |
| Very fast blink (10 per second) | Home WiFi lost for more than 2 minutes; `PetFeeder-XXXX` is open. The schedule still runs if the feeder knows the time |
| Solid for 2 seconds right after plugging in | Forgot-PIN restart recognised (3 power-cycles) |

## Limits

- **2.4 GHz WiFi only.** The ESP32 does not see 5 GHz networks.
- **Home WiFi only.** There is no cloud and no way to reach the feeder from outside your
  network.
- **`petfeeder.local` does not open on some older Android phones.** Use the feeder's IP
  address instead: it is shown on the last setup screen and at the bottom of Settings.
  Reserving that address for the feeder in your router keeps it from changing.
- **One feeder per name.** Every feeder calls itself `petfeeder.local`; with two on the same
  network, use their IP addresses.
- **The clock needs the internet or a phone with the PIN** after a power cut; scheduled feeds
  wait until then (see [Daily use](#daily-use)).
- **16 phones.** The feeder remembers 16 unlocked phones. One more pushes out the phone that
  used the page longest ago, which then enters the PIN again.
- Portions are an amount of auger travel, not grams. The motor has no feedback: the feeder
  cannot tell whether the hopper is empty or the auger is stuck, and the log says "fed"
  either way.

## Security notes

The PIN keeps guests and children on your WiFi from feeding or changing settings. It is not
protection against someone who sets out to break in.

- **The setup network is open and the page is plain HTTP.** While a phone talks to the feeder
  over `PetFeeder-XXXX` (first-time setup, the setup after a forgotten PIN or Reset WiFi,
  "Choose WiFi again", and "Feed by hand" or "Enter PIN" while the WiFi is down), **what you
  type crosses the air unencrypted: the PIN, and during a setup or a WiFi change your home
  WiFi password**, and so does the key that phone gets after the PIN. Anyone within WiFi
  range with the right software can read them. Do these steps when nobody you don't trust is
  in range. The network switches off by itself: five minutes after a setup or a WiFi change,
  30 seconds after the feeder found its WiFi again on its own (it waits for a running feed
  to end first).
- **Whoever joins a feeder that was never set up can set it up.** Later, changing the WiFi
  from that network always asks for the PIN.
- **On your home WiFi** the page is plain HTTP too: it is as private as your WiFi, which is
  fine at home and not meant for a shared or public network.
- **The PIN has 4 digits.** The lock described under [Daily use](#daily-use) makes guessing
  slow (all 10000 would take more than a year), not impossible.
- **Hands on the feeder win.** Three power-cycles let anybody at the feeder choose a new WiFi
  and PIN. That is the forgot-PIN way out, by design.
- **Secrets of the old firmware** (WiFi password, Telegram token) are removed from the board
  by the upgrade, see [Upgrading](#upgrading-from-the-telegram-version).

## Known limitations

From section 15 of [`docs/firmware/SPEC.md`](docs/firmware/SPEC.md). **Nothing has run on the
ESP32 yet**; everything below is known from the simulator and from reading the code.

Not built (accepted for now):

- **A clock that jumps back more than 2 hours can repeat feeds.** Such a step makes every
  feed time of the day due again. The feeder only accepts internet time that answers its own
  request, but someone on your network who can read that request, or an unlocked phone whose
  own clock is badly wrong, can still cause it.
- **The clock can be minutes off after a crash.** After a watchdog, crash or brown-out
  restart the ESP32 keeps a rough time until the internet corrects it. If that time is
  ahead, a feed time can be logged as missed and not given. If it is behind, nothing is fed
  twice.
- **Two power dips right after a power-on can start the forgot-PIN mode.** Until the clock
  has been set, a brown-out counts like the plug, so a power-on followed by two quick dips is
  taken for the forgot-PIN gesture: 10 minutes off your WiFi with scheduled feeds waiting. It
  ends by itself.
- **The feeder's own WiFi is open**: see [Security notes](#security-notes). A password per
  device would need a label on the device.
- **Home networks that use 192.168.4.x** (the default of some mesh routers) clash with the
  feeder's own network. While `PetFeeder-XXXX` is on, phones on your home WiFi are then
  treated like phones on the feeder's network (they see the "is ready" screen and get a key
  that expires with that network), and the feeder may fail to get internet time. It ends when
  `PetFeeder-XXXX` switches off.
- **PIN lock.** One wrong PIN an hour from anybody on your WiFi keeps the PIN locked for new
  phones and for Change PIN. Unlocked phones keep working; the way out is at the feeder (see
  "Wrong PIN" in [Daily use](#daily-use)). A restart gives five tries again.
- **Memory.** One very long encoded parameter in a web address still makes the feeder
  allocate a large block for a moment.
- **A power cut in the few milliseconds between two writes** at the start of a scheduled feed
  loses that feed without a row in the log.
- **Double taps.** A button that has just appeared under your finger ignores taps for a
  moment (0.6 seconds for Stop, for the confirming button of a dialog and for Back on a PIN
  screen; 1 second for Feed). A second tap later than that is taken as meant.
- **Feed by hand on a short phone.** With a full list of today's feeds the Feed button is
  below the edge of the screen: scroll down. And a phone that sits on "The feeder can't
  connect to …" (not in Feed by hand) when the WiFi returns during a scheduled feed is taken
  to the "is ready" screen, which has no Stop.
- **A wrong time sent by a script.** While no feed time is switched on, anything on the
  feeder's own network may set an unknown clock. If a script sets it up to 2 hours ahead and
  feed times are then switched on before an unlocked phone has corrected it, the feed times
  up to that wrong time are neither given nor logged. The page cannot do this: it sends the
  right time before it shows the schedule.

To measure on the board:

- **Step timing.** The standard step delay (1600), the 400 added to an imported old setting
  and the time estimates ("about N seconds") are estimates. `tools/ondevice/motor_spin.py`
  with a loaded hopper reports the real numbers and warns when the motor is stepped faster
  than the old firmware ever ran it.
- **Deploy and restart.** `espctl reset` must report boot count 0 (a software restart must
  not count as a power-on); the 10 second wait must be long enough for a `--py` deploy; and
  it is not known whether closing the serial port restarts the board once more.
- **Memory, Stop and boot time.** At most 75 KB of heap in use with both WiFi sides up, Stop
  answered within 0.3 seconds during a feed, the power-cycle counter written within 1.5
  seconds of power-on: the scripts in `tools/ondevice/`.
- **Feed by hand while the feeder tries its WiFi.** While the WiFi is down the feeder tries
  it once a minute for up to 10 seconds, and its own network is expected to stall
  meanwhile. How long a tap on Feed or Stop is held up then can only be measured on the
  board. Also to check there: that Stop still works more than 30 seconds after the WiFi
  came back during a feed, and that the "is ready" screen follows when the feed ends.
- **Uptime counter.** The ESP32's millisecond counter starts over every 12.4 days. The two
  places that depended on it (a setup left waiting for days, a PIN lock that has run out)
  are tested on a simulated counter only.

## Upgrading from the Telegram version

Version 2 has no Telegram bot and no `config.json` to edit. `/feed`, `/stop` and `/status`
became the Home tab; the WiFi and the allow-list became the phone setup and the PIN.

1. If the board runs an older MicroPython, update it to v1.28 (step 2 above). Note that
   `erase-flash` also removes the old `config.json` from the board; see below.
2. Run `tools/deploy.sh`.
3. **Check the motor with food in the hopper before you rely on the schedule** (see below).
4. Set the feeder up from your phone, then run one **Test feed** (Settings → Portion size)
   with the hopper loaded and watch that food comes out.

**What is taken over from the old `config.json`.** On its first start the new firmware looks
for the old file on the board and imports the motor tuning from it:

| Old setting | Becomes |
| ----------- | ------- |
| `pins.in1` to `in4`, `pins.led` | The pin map |
| `stepper.step_delay_us` | Step delay, **plus 400** (1200 becomes 1600), kept within 900 to 5000 |
| `feed.feed_reverse` | Reverse motor direction |
| `feed.cooldown_s` | Pause between feeds |
| `feed.antijam_every_deg`, `feed.antijam_back_deg` | The anti-jam wiggle (switched on if the back-off was above 0) |
| `feed.feed_degrees` | Portion size, so that **2 portions equal one old `/feed`** (1080° becomes size 6) |

**The step delay means something else now.** The old firmware's step loop needed about 0.4
milliseconds of its own on top of the setting; the new one waits exactly the step delay. The
same number would therefore turn the motor clearly faster than before, with less torque. That
is why an imported value gets 400 added and why the standard value is now 1600 instead of 1200.
Both numbers are estimates that have not been measured on the board, and the motor has no
feedback: **an auger that stalls looks like a normal feed in the log, and no food comes
out.** So, after the deploy and with food in the hopper and a bowl under the chute:

```sh
ESP_RUN_TIMEOUT=120 $PY tools/espctl.py run tools/ondevice/motor_spin.py --fresh
$PY tools/espctl.py reset        # the check leaves the firmware stopped: start it again
```

The check turns the auger three revolutions (one of them backwards), so food comes out. The
shaft must turn smoothly all the way. If it buzzes, stutters or stops, raise **Settings →
Advanced → step delay** and run it again. The details are under "Step timing" in
[`tools/ondevice/README.md`](tools/ondevice/README.md).

**What is not taken over.** The WiFi name and password, the Telegram token and the chat ids.
The feeder has to go through the phone setup so that a PIN exists. **Before it imports
anything**, the firmware rewrites the `config.json` on the board **without its `wifi` and
`telegram` sections**, so those secrets no longer sit on the feeder (if that write fails, a
line on the serial console says so and the import goes on).

Good to know:

- If you erased the flash while updating MicroPython, the old file is gone from the board.
  To still get the import, put your local copy back **before the first deploy**:
  `$PY tools/espctl.py put micropython/config.json config.json`, then `tools/deploy.sh`.
  The import only happens on a feeder that has no settings yet.
- `tools/deploy.sh` never uploads `config.json`. Your local `micropython/config.json` (it is
  git-ignored) still contains your WiFi password and the bot token: delete it when you are
  done, and revoke the bot token with BotFather if you no longer use the bot.
- Without an erase, the old firmware's files (`bot.py`, `config.py`, `lib/requests`, ...) stay
  on the board. They are not used.

## Working on it without the board

Everything except the hardware layer runs on a computer with the MicroPython unix port.

### Simulator

```sh
brew install micropython     # if not installed yet
sim/run.sh                   # then open http://localhost:8080/
```

This runs the real firmware with a fake motor and a fake WiFi radio, and serves the real
page. A new simulator starts in setup mode, like a new feeder. Its fake radio sees the
networks `PERIQUITO` (password `periquito2024`), `VECINOS` (`vecinos123`) and the open
network `Cafe Libre`.

After the setup the page stays on "… is ready": the simulator treats your browser as a phone
that is still on the feeder's own WiFi. To become a phone on the home WiFi, run this and
reload the page:

```sh
curl -X POST -H 'Content-Type: application/json' -d '{"via_ap": false}' http://localhost:8080/sim/wifi
```

More:

- `sim/run.sh --port 8081 --data-dir /tmp/other --motor-speed 10` (motor 10 times faster).
  The data (settings, log) is kept in `/tmp/petfeeder-sim` unless you say otherwise; delete
  that folder to start from a new feeder.
- `sim/run.sh --reset-cause power --rtc-lost` starts like a feeder that was just plugged in,
  with no idea of the time.
- `POST /sim/time {"advance_s": 3600}` moves the feeder's clock forward;
  `POST /sim/wifi {"link": false}` takes the home WiFi away. See
  [`docs/firmware/API.md`](docs/firmware/API.md#simulator-only-routes).
- When the firmware restarts itself (Reset WiFi, for example), `run.sh` starts it again.
- After changing `web/src`, rebuild the page with `python3 web/build.py`.

### Tests

```sh
tests/run.sh
```

runs, in this order, and prints a summary (about seven minutes; every stage runs even if an
earlier one failed):

1. the unit tests on the MicroPython unix port (`micropython tests/run_unit.py`): 661 tests,
   a few seconds;
2. the same with a 400 KB heap, so a gross memory overrun fails on the computer;
3. the API end-to-end tests: the firmware in the simulator, driven over HTTP
   (`python3 tests/e2e/test_api.py`): 33 tests, a little over a minute;
4. the deploy tool against an emulated board, without a serial port
   (`python3 -B tests/tools/test_espctl.py`): 8 cases;
5. the UI end-to-end tests: the page in headless Chrome against the simulator
   (`tests/e2e/ui/run.sh`; needs Node 22 or newer and Google Chrome). 16 scenarios, about
   five minutes; screenshots land in `tests/e2e/ui/out/`. It first runs the self-test of the
   page's minifier (`python3 web/build.py --self-test`) and refuses to start when
   `micropython/www/index.html.gz` was not built from the current `web/src`.

The summary of a green run (2026-12-03, on a Mac):

```
== summary
ok    unit                         ran 661, failed 0, skipped 0 (7s)
ok    unit, 400 KB heap            ran 661, failed 0, skipped 0 (7s)
ok    API e2e (simulator)          Ran 33 tests in 74.283s (75s)
ok    deploy tool (emulated)       ran 8 espctl cases, all ok (7s)
ok    UI e2e (headless Chrome)     ran 16 scenarios, failed 0 (312 s), screenshots in tests/e2e/ui/out (312s)
all green
```

To run part of the unit tests, give a piece of a test's name:
`micropython tests/run_unit.py test_schedule`. The same works for the UI scenarios:
`tests/e2e/ui/run.sh schedule`. The unit tests of the 400 KB stage are compiled on that
small heap too, so a test file that has grown large is split rather than extended
(`test_wifi.py` and `test_wifi_fallback.py`; `test_schedule.py`, `test_schedule_offset.py`
and their shared `test_schedule_rig.py`).

`web/build.py` refuses two things in the page's sources instead of guessing: JavaScript
template literals, and the CSS `inset` shorthand (older phones ignore it, and the sheet and
the dialogs depend on it).

None of these touch the board. The checks that need it are in
[`tools/ondevice/`](tools/ondevice/README.md).

## Repository layout

```
micropython/            what gets uploaded to the board
  main.py               boot entry: hardware layer, power-cycle counter, then the app
  petfeeder/            the firmware package
    app.py              builds the services, runs and supervises the tasks
    hal_esp32.py        the only file that touches the hardware (pins, WiFi, clock)
    settings.py         settings.json: defaults, validation, import of the old config.json
    clock.py            time, timezone math, internet time (NTP)
    feedlog.py          the 200-entry feed log
    motor.py            stepper motion plan and runner
    feeder.py           one feed at a time: start, stop, progress, pause, logging
    schedule.py         daily schedule: what is due, what was missed
    wifi.py             WiFi manager: setup / run / fallback
    dns.py              makes the phone open the setup page by itself
    auth.py             PIN, lockout, session tokens
    bootcount.py        counts quick power-cycles (forgot PIN)
    led.py              status LED codes
    httpd.py            small HTTP server
    api.py, api_data.py the HTTP API
  www/index.html.gz     the built web page (generated, committed)
web/
  src/                  the page: index.html, app.css, app.js, icons.js
  build.py              builds web/src into micropython/www/index.html.gz
sim/
  hal_sim.py            simulated hardware for the MicroPython unix port
  sim.py, run.sh        the simulator
tests/
  unit/                 unit tests (MicroPython unix port)
  e2e/test_api.py       API tests against the simulator
  e2e/ui/               page tests in headless Chrome against the simulator
  tools/                tests of tools/espctl.py against an emulated board
  run.sh                runs everything
tools/
  deploy.sh             build, compile, upload, restart
  espctl.py             serial helper: sync / put / run / cat / reset
  ondevice/             checks that need the real board
docs/
  firmware/SPEC.md      how the firmware is meant to behave
  firmware/API.md       the HTTP API
  design/               the page's design: design.html, tokens.json, brief.md, src/
3D/                     STL files for the printed parts
Schematic/              wiring diagrams
```

## Credits & license

Fork of [hardrive9000/PetFeeder](https://github.com/hardrive9000/PetFeeder).
Icons in the web page: [Lucide](https://lucide.dev), ISC License.
Licensed under the **Apache License 2.0**. See [`LICENSE`](LICENSE).
