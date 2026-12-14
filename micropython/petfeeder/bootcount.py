# bootcount.py -- triple power-cycle counter (SPEC section 9).
#
# main.py calls bump() right after building the HAL, before the rest of the package is
# imported, so the write lands well inside the 1.5 s the owner waits between unplugging.
# Three power-ons in a row (each cut before app calls clear() at 6 s) mean
# "I forgot the PIN": bump() returns 3 and the boot runs in recovery.
#
# What counts as a power-on: the plug, and also the EN pin. On the ESP32 an EN reset (the
# board's reset button, and the CH340 auto-reset on EVERY serial-port open) resets the RTC
# domain and reports the same cause as the plug, so the two cannot be told apart. Three
# port opens or three button presses inside the 6 s window therefore start a recovery boot
# as well. Recovery changes no setting by itself and ends after 10 minutes without a page
# request (scheduled feeds wait meanwhile); tools/espctl.py zeroes boot.bin at the end of
# each of its sessions so that its own port opens never add up.
#
# Imports nothing from the package on purpose (keeps the first flash write early).

MIN_VALID = 1767225600        # same value as settings.MIN_VALID; duplicated to avoid the import
NAME = "boot.bin"


def _read(hal):
    try:
        with open(hal.path(NAME), "rb") as f:
            b = f.read(1)
    except OSError:
        return 0
    n = b[0] if b else 0
    return n if n < 3 else 0      # anything else is garbage, not a count


def _write(hal, n):
    try:
        with open(hal.path(NAME), "wb") as f:
            f.write(bytes((n,)))
    except OSError:
        pass                      # a failed write only costs the recovery gesture


def bump(hal):
    """Count this boot. Returns the new count; 3 means recovery (and the counter restarts)."""
    old = _read(hal)
    # A power-on loses the RTC, and so does an EN reset (reset button, serial-port open):
    # both report "power" with a clock before 2026 and both count. Only a "power" boot
    # that still has a valid clock (the brown-out case of SPEC 9) does not count.
    if hal.reset_cause() == "power" and hal.now() < MIN_VALID:
        n = old + 1
        _write(hal, 0 if n >= 3 else n)
        return n
    if old:
        _write(hal, 0)
    return 0


def clear(hal):
    """The boot survived long enough: forget the count (flash is touched only if needed)."""
    if _read(hal):
        _write(hal, 0)
