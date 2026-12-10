# boot_time.py -- on-device check: is boot.bin written early enough after power-on?
#
# NOT RUN ON HARDWARE YET (written without the board).
# Run:  tools/espctl.py run tools/ondevice/boot_time.py        (WITHOUT --fresh)
#
# How it works: opening the serial port resets the board through the EN pin, main.py runs,
# and espctl interrupts it 1.5 s later. main.py leaves two globals behind, `n` (the boot
# count) and `boot_ms` (hal.ticks_ms() right after bootcount.bump() returned); this script
# runs in the same namespace and reads them.
#
# What to watch:
#   - boot_ms <= 900. The interpreter clock starts after the ROM and the second-stage
#     bootloader, which take another 0.3 to 0.6 s (the last "I (NNN) boot:" line of the
#     serial boot log is that offset). offset + boot_ms must stay under 1500 ms (SPEC 9).
#   - reset cause "power" and a year-2000 clock: the port-open reset is a real power-on for
#     the boot counter, which is why every espctl session ends by zeroing boot.bin.
#   - Measure the .mpy deploy (tools/deploy.sh without --py): compiling sources at boot is slower.
import time

try:
    ms, count = boot_ms, n          # noqa: F821 - globals left by main.py
except NameError:
    ms = None

if ms is None:
    line = "boot_time: FAIL, main.py had not finished bootcount.bump() 1.5 s after the reset"
else:
    try:
        with open("/boot.bin", "rb") as f:
            stored = f.read()
    except OSError:
        stored = None
    print("boot count %d, boot.bin on flash = %r" % (count, stored))
    print("reset cause %s, clock %d (946684800 = year 2000 = RTC lost)" % (hal.reset_cause(), hal.now()))  # noqa: F821
    print("interpreter uptime now: %d ms" % time.ticks_ms())
    line = "boot_time: boot.bin written at %d ms (limit 900, plus the bootloader offset) -> %s" % (
        ms, "PASS" if ms <= 900 else "FAIL")
print("RESULT " + line)
with open("/ondevice.log", "a") as f:
    f.write(line + "\n")
