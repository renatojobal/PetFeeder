# main.py -- boot entry of the feeder (docs/firmware/SPEC.md sections 9 and 13).
#
# Order matters: the power-cycle counter has to be on flash within 1.5 s of power-on, so it
# is bumped before the rest of the package (the slow imports) is loaded.
from petfeeder.hal_esp32 import HAL

hal = HAL()
try:
    from petfeeder import bootcount
    n = bootcount.bump(hal)
    boot_ms = hal.ticks_ms()            # read back by tools/ondevice/boot_time.py
    # tools/espctl.py waits for this exact prefix after a restart ("petfeeder: boot count ",
    # then the number up to the first comma): `espctl reset` and deploy.sh fail without it.
    print("petfeeder: boot count %d, counter done at %d ms" % (n, boot_ms))
    from petfeeder import app
    app.run(hal, n)
    print("petfeeder: app returned")
except KeyboardInterrupt:
    # Serial Ctrl-C (a deploy): coils off, then fall through to the REPL.
    hal.stepper_release()
    raise
except Exception as e:
    import sys
    sys.print_exception(e)

# Only reached when the app crashed or returned: a feeder must never stay dead.
# hal.reboot() is a software reset, which the boot counter does not count.
hal.stepper_release()
print("petfeeder: restarting in 5 s")
hal.sleep_ms(5000)
hal.reboot()
