# motor.py -- motion plan and async runner for the feeder auger.
#
# A 28BYJ-48 stepper behind a ULN2003 board turns the auger. A feed is measured in
# half-steps (a fixed rotation), never in wall-clock time: a stepper only moves while
# it is stepped, so stretching a feed in time must not change how far the auger turns.
#
# The plan is pure (plan / total_steps / net_steps_for / sec_per_size) so it can be
# tested without hardware. Motor.run() executes it in short blocking bursts through
# hal.step_burst() and yields to the event loop between them.
import asyncio

# Half-steps per full revolution of the OUTPUT shaft (the 28BYJ-48 is ~64:1 geared).
STEPS_PER_REV = 4096

# Per half-step time on top of step_delay_us (pin writes, the yield between bursts),
# used for time estimates only: hal.step_burst() sleeps exactly step_delay_us per step.
# An estimate, to be measured on the board with tools/ondevice/motor_spin.py.
STEP_OVERHEAD_US = 150

# sec_per_size() averages over a portion this large (the largest portion_size), so the
# anti-jam wiggles of a real portion are counted; a size-1 plan has one or none.
_EST_SIZE = 20


def net_steps_for(portions, size, deg_per_size):
    """Net forward half-steps for `portions` portions of `size` (settings.portion_size)."""
    return portions * size * deg_per_size * STEPS_PER_REV // 360


def wiggle_steps(motor_cfg):
    """(every_steps, back_steps) of the anti-jam wiggle; (0, 0) when it is off."""
    back = motor_cfg["antijam_back_deg"] * STEPS_PER_REV // 360
    if not motor_cfg["antijam_on"] or back <= 0:
        return 0, 0
    return max(1, motor_cfg["antijam_every_deg"] * STEPS_PER_REV // 360), back


def plan(net_steps, every_steps, back_steps):
    """Yield (sign, count, is_progress) segments. sign is relative to the dispense
    direction (+1 forward, -1 back). every_steps <= 0 or back_steps <= 0 = no wiggle."""
    wiggle = every_steps > 0 and back_steps > 0
    done = 0
    while done < net_steps:
        seg = net_steps - done
        if wiggle and seg > every_steps:
            seg = every_steps
        yield 1, seg, True
        done += seg
        # Position-neutral wiggle between segments, never after the last one.
        if wiggle and done < net_steps:
            yield -1, back_steps, False
            yield 1, back_steps, False


def total_steps(net_steps, every_steps, back_steps):
    """Half-steps actually stepped: forward travel plus 2 * back per wiggle."""
    if net_steps <= 0:
        return 0
    if every_steps <= 0 or back_steps <= 0:
        return net_steps
    return net_steps + 2 * back_steps * ((net_steps - 1) // every_steps)


def sec_per_size(motor_cfg, deg_per_size):
    """Seconds of motor time per unit of portion size (the UI multiplies by the size).
    Exact with anti-jam off; with it on, the average over a size-20 portion."""
    every, back = wiggle_steps(motor_cfg)
    steps = total_steps(net_steps_for(1, _EST_SIZE, deg_per_size), every, back)
    return steps * (motor_cfg["step_delay_us"] + STEP_OVERHEAD_US) / (1000000 * _EST_SIZE)


class Motor:
    def __init__(self, hal, settings):
        self.hal = hal
        self.settings = settings
        self.running = False
        self.progress_ms = 250        # on_progress is called at most this often
        self._stop = False
        hw = settings.data["hw"]
        hal.stepper_init(hw["in1"], hw["in2"], hw["in3"], hw["in4"])

    def request_stop(self):
        """Ask the current run to end; honoured before its next burst."""
        self._stop = True

    async def run(self, net_steps, on_progress=None):
        """Turn the auger `net_steps` half-steps forward (plus anti-jam wiggles).
        Returns the forward (progress) steps done, which is less than net_steps only
        after request_stop(). on_progress(done_net, total_net) is throttled."""
        hal = self.hal
        cfg = self.settings.data["motor"]         # re-read every run: Advanced is live
        delay = cfg["step_delay_us"]
        fwd = 1 if cfg["reverse"] else -1         # which way dispenses (old firmware convention)
        # About 10 ms of blocking per burst: every other task waits one burst.
        burst = max(1, min(40, 10000 // delay))
        every, back = wiggle_steps(cfg)
        done = 0
        self._stop = False
        self.running = True
        last = hal.ticks_ms()
        try:
            for sign, count, progress in plan(net_steps, every, back):
                while count > 0:
                    if self._stop:
                        return done
                    n = burst if count > burst else count
                    hal.step_burst(fwd * sign, n, delay)
                    count -= n
                    if progress:
                        done += n
                    if on_progress is not None:
                        t = hal.ticks_ms()
                        if hal.ticks_diff(t, last) >= self.progress_ms:
                            last = t
                            on_progress(done, net_steps)
                    await asyncio.sleep_ms(0)
            return done
        finally:
            # Also on exceptions and cancellation: never leave the coils energised.
            hal.stepper_release()
            self.running = False
