# motor_spin.py -- on-device check: stepper wiring, direction, and the MEASURED step timing.
#
# NOT RUN ON HARDWARE YET (written without the board).
# Run:  ESP_RUN_TIMEOUT=120 tools/espctl.py run tools/ondevice/motor_spin.py --fresh
# Run it twice: once empty (wiring), once WITH A LOADED HOPPER and a bowl under the chute.
# Three revolutions in total, about 25 s at the default step delay; food comes out.
#
# What to watch:
#   1. Coil by coil: the four LEDs on the ULN2003 board light ONE AT A TIME in the order
#      A, B, C, D (IN1..IN4), 0.6 s each. A LED that stays dark or lights out of order means
#      that wire is on another GPIO than hw.in1..in4 in settings.json says.
#   2. The shaft turns one full revolution in the dispense direction, pauses, then one back.
#      Buzzing without turning = coil order wrong. Nothing at all = no 5 V on the ULN2003
#      or no common ground.
#   3. One more revolution in the dispense direction through Motor.run, the way a feed runs.
#   4. WITH THE HOPPER LOADED: the shaft must keep turning smoothly through all three
#      revolutions. A motor that buzzes, stutters or stops is stepped too fast for the
#      load: raise Advanced > step delay. The firmware cannot see a stall (no feedback),
#      and the times printed here are the same whether the shaft turns or not.
#   5. After "released" all four LEDs are off (coils must never stay energised).
#
# What it measures (it reports, it does not pass or fail the numbers):
#   - in-burst overhead: time per half-step inside hal.step_burst minus step_delay_us.
#     hal.step_burst sleeps exactly step_delay_us, so this is the cost of the pin writes.
#     Expected well under 100 us: about 6.6 to 7.0 s per revolution at the default 1600 us.
#   - feed-average overhead: the same through Motor.run (short bursts, a yield to the event
#     loop after each). THIS is the number for motor.STEP_OVERHEAD_US, the constant behind
#     every "about N seconds" the firmware shows. The firmware ships with an estimate of
#     150 us (about 7.2 s per revolution at 1600 us); put the printed value in its place.
#     The other tasks of the running firmware add a little: time a real test feed as well.
import asyncio
import json
import time

from machine import Pin
from petfeeder.hal_esp32 import HAL
from petfeeder import motor

STEPS_PER_REV = 4096
CHUNK = 512                     # half-steps per hal.step_burst call in part 2 (0.8 s at 1600 us)
# The old firmware's interpreted loop: 12288 half-steps in about 20 s at its 1200 us setting.
# Nothing faster than this has been run on this feeder under load.
OLD_PERIOD_US = 1630

hw = {"in1": 19, "in2": 21, "in3": 22, "in4": 23}
# Same values as settings.motor_defaults(); settings.py is not imported so that nothing
# here can touch settings.json or the legacy config.json.
mcfg = {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
        "antijam_back_deg": 30, "antijam_every_deg": 45}
try:
    with open("/settings.json") as f:
        cfg = json.load(f)
    hw = {k: cfg["hw"][k] for k in hw}
    mcfg = {k: cfg["motor"][k] for k in mcfg}
except (OSError, ValueError, KeyError, TypeError):
    print("no usable settings.json: default pins and step delay")
pins = [hw[k] for k in ("in1", "in2", "in3", "in4")]
delay_us = mcfg["step_delay_us"]
dispense = 1 if mcfg["reverse"] else -1
assumed = getattr(motor, "STEP_OVERHEAD_US", None)
print("pins IN1..IN4 = %s, step delay %d us, dispense direction %d" % (pins, delay_us, dispense))


class _Settings:                # the two sections Motor reads
    def __init__(self):
        self.data = {"hw": hw, "motor": mcfg}


print("== 1. coil by coil")
for i in range(4):
    p = Pin(pins[i], Pin.OUT, value=1)
    print("  IN%d (GPIO %d) on -> LED %s" % (i + 1, pins[i], "ABCD"[i]))
    time.sleep_ms(600)
    p.value(0)
    time.sleep_ms(200)

hal = HAL()
hal.stepper_init(pins[0], pins[1], pins[2], pins[3])
burst_over = []
feed_over = None
feed_steps = 0
try:
    print("== 2. one revolution each way inside hal.step_burst (no event loop)")
    for direction in (dispense, -dispense):
        t0 = time.ticks_us()
        for _ in range(STEPS_PER_REV // CHUNK):
            hal.step_burst(direction, CHUNK, delay_us)
        us = time.ticks_diff(time.ticks_us(), t0)
        per = us // STEPS_PER_REV
        burst_over.append(per - delay_us)
        print("  direction %+d: %d ms per revolution, %d us per half-step = step delay %+d us"
              % (direction, us // 1000, per, per - delay_us))
        time.sleep_ms(500)

    m = motor.Motor(hal, _Settings())
    per_burst = max(1, min(40, 10000 // delay_us))          # the burst size Motor.run picks
    every, back = motor.wiggle_steps(mcfg)
    feed_steps = motor.total_steps(STEPS_PER_REV, every, back)
    print("== 3. one revolution through Motor.run (bursts of %d half-steps, %d in total%s)"
          % (per_burst, feed_steps, " with the anti-jam wiggle" if back else ""))
    calls = [0]

    def on_progress(done, total):
        calls[0] += 1

    t0 = time.ticks_us()
    done = asyncio.run(m.run(STEPS_PER_REV, on_progress))
    us = time.ticks_diff(time.ticks_us(), t0)
    if done == STEPS_PER_REV:
        per = us // feed_steps
        feed_over = per - delay_us
        print("  %d ms, %d us per half-step = step delay %+d us (%d progress callbacks)"
              % (us // 1000, per, feed_over, calls[0]))
    else:
        print("  Motor.run stopped at %d of %d half-steps: no feed-average number" % (done, STEPS_PER_REV))
finally:
    hal.stepper_release()
    print("released")

print("== measured")
in_burst = sum(burst_over) // len(burst_over) if burst_over else None
if in_burst is not None:
    print("  in-burst overhead:     %d us per half-step" % in_burst)
    fastest = delay_us + min(burst_over)
    if fastest < OLD_PERIOD_US:
        print("  WARNING: %d us per half-step is FASTER than the old firmware ever stepped this motor "
              "(about %d us). Check it with a loaded hopper, or raise Advanced > step delay."
              % (fastest, OLD_PERIOD_US))
if feed_over is None or feed_over < 0:
    line = "motor_spin: NO usable feed-average overhead at %d us (in-burst %s, feed average %s)" % (
        delay_us, in_burst, feed_over)
else:
    value = (feed_over + 5) // 10 * 10
    print("  feed-average overhead: %d us per half-step" % feed_over)
    if in_burst is not None:
        print("  (the yield between bursts costs about %d us per burst of %d; the constant is exact "
              "only at this step delay)" % ((feed_over - in_burst) * per_burst, per_burst))
    print("  -> put this in micropython/petfeeder/motor.py:  STEP_OVERHEAD_US = %d   (the firmware on "
          "the board has %s)" % (value, assumed))
    if delay_us != 1600:
        print("  measured at %d us, not at the default 1600 us: prefer a run at the default for the constant"
              % delay_us)
    line = "motor_spin: step delay %d us, in-burst %+d us, feed average %+d us per half-step -> " \
           "STEP_OVERHEAD_US = %d (firmware has %s)" % (delay_us, in_burst, feed_over, value, assumed)
print("RESULT " + line + "; watch the shaft and the LEDs for the rest")
with open("/ondevice.log", "a") as f:
    f.write(line + "\n")
