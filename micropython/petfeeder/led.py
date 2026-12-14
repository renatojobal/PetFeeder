# led.py -- status LED codes and the rule that picks one.
#
# The patterns themselves are drawn by the HAL (hal.led_pattern(code), timer driven on
# the device) so the LED keeps signalling while Python is busy:
#   SETUP       slow double blink   waiting to be set up (own WiFi is open)
#   CONNECTING  5 Hz blink          joining the home WiFi
#   READY       100 ms blip / 3 s   connected and idle
#   FEEDING     solid               a feed is running
#   ERROR       10 Hz blink         home WiFi lost (fallback)
#   ACK         solid               recovery acknowledged (first 2 s of that boot)

SETUP = 0
CONNECTING = 1
READY = 2
FEEDING = 3
ERROR = 4
ACK = 5


def pick(wifi_mode, sta_up, feeding):
    """Code to show. Priority: FEEDING > ERROR > SETUP > CONNECTING > READY."""
    if feeding:
        return FEEDING
    if wifi_mode == "fallback":
        return ERROR
    if wifi_mode == "setup":
        return SETUP
    if not sta_up:
        return CONNECTING
    return READY
