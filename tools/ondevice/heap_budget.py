# heap_budget.py -- on-device check: Python heap in use after boot with AP + STA up.
#
# NOT RUN ON HARDWARE YET (written without the board).
# Run:  ESP_RUN_TIMEOUT=90 tools/espctl.py run tools/ondevice/heap_budget.py --fresh
#
# It starts the real firmware (app.build + app.main) with boot count 3: a recovery boot,
# which is setup mode with the feeder's own AP up and the STA interface active, the most
# memory-hungry state. settings.json is not modified. Every 5 s it collects and prints
# gc.mem_alloc().
#
# What to watch:
#   - RESULT: the worst gc.mem_alloc() must be <= 75 KB (76800 bytes), SPEC 2.1.
#   - For the number under load, join PetFeeder-XXXX with a phone while it runs and open
#     the page: the worst value must still fit.
#   - gc.mem_free() is printed too; it includes memory shared with WiFi, so it is context only.
#   - The firmware arms its watchdog here: the board restarts by itself within a minute
#     after the script ends (or run `tools/espctl.py reset`).
import asyncio
import gc

from petfeeder.hal_esp32 import HAL
from petfeeder import app

BOOT_COUNT = 3                  # 3 = recovery (AP + STA). Use 0 to measure a normal boot.
BUDGET = 75 * 1024
SAMPLES = 8

hal = HAL()
gc.collect()
print("before build: alloc %d free %d" % (gc.mem_alloc(), gc.mem_free()))
ctx = app.build(hal, BOOT_COUNT)
gc.collect()
print("after build:  alloc %d free %d" % (gc.mem_alloc(), gc.mem_free()))


async def watch():
    worst = 0
    for i in range(SAMPLES):
        await asyncio.sleep(5)
        gc.collect()
        used = gc.mem_alloc()
        worst = max(worst, used)
        print("t=%2d s  mode=%s ap=%s sta=%s  alloc %d  free %d" % (
            (i + 1) * 5, ctx.wifi.mode, ctx.wifi.ap_up, ctx.wifi.sta_up, used, gc.mem_free()))
    return worst


async def go():
    task = asyncio.create_task(app.main(ctx))
    worst = await watch()
    task.cancel()
    return worst


worst = asyncio.run(go())
hal.stepper_release()
line = "heap_budget: worst gc.mem_alloc() %d bytes, budget %d -> %s" % (
    worst, BUDGET, "PASS" if worst <= BUDGET else "FAIL")
print("RESULT " + line)
with open("/ondevice.log", "a") as f:
    f.write(line + "\n")
