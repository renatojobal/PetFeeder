# auth.py -- PIN check, wrong-PIN lockout and session tokens (SPEC section 8).
#
# The PIN is stored as sha256(salt + pin) in settings; the lockout counter and the tokens
# handed to AP clients live in RAM only. Persisted tokens are settings.data["sessions"] in
# least-recently-used order (first = next to be dropped).
#
# Lockout: the 5th consecutive wrong PIN locks for 60 s. Until a correct PIN is given every
# further wrong PIN locks again, each time twice as long (120 s, 240 s, ...) up to one hour,
# so guessing a 4-digit PIN over the network takes more than a year instead of a week.
import binascii
import hashlib

MAX_TRIES = 5          # the 5th consecutive wrong PIN locks
LOCK_MS = 60000        # the first lock of a series
LOCK_MAX_MS = 3600000  # ... which doubles with every further lock, up to this
MAX_SESSIONS = 16


def _valid_pin(pin):
    return isinstance(pin, str) and len(pin) == 4 and pin.isdigit()


def _hash(salt, pin):
    return binascii.hexlify(hashlib.sha256((salt + pin).encode()).digest()).decode()


class Auth:
    def __init__(self, hal, settings):
        self.hal = hal
        self.settings = settings
        self._wrong = 0            # consecutive wrong PINs; survives the end of a lock
        self._lock_at = None       # ticks when the current lock started
        self._lock_ms = 0          # its length; kept after it ends (the next one doubles it)
        self._volatile = set()     # tokens of AP clients: never written to flash

    # -- sessions -------------------------------------------------------------
    def check(self, token):
        if not token or not isinstance(token, str):
            return False
        if token in self._volatile:
            return True
        sessions = self.settings.data["sessions"]
        if token not in sessions:
            return False
        # Most recently used goes last. RAM only: the order reaches flash with the next save.
        if sessions[-1] != token:
            sessions.remove(token)
            sessions.append(token)
        return True

    def _issue(self, volatile):
        token = binascii.hexlify(self.hal.random_bytes(16)).decode()
        if volatile:
            self._volatile.add(token)
            return token
        sessions = self.settings.data["sessions"]
        sessions.append(token)
        while len(sessions) > MAX_SESSIONS:
            sessions.pop(0)
        self.settings.save()
        return token

    def drop_volatile(self):
        self._volatile = set()

    # -- lockout --------------------------------------------------------------
    def lock_s(self):
        if self._lock_at is None:
            return 0
        left = self._lock_ms - self.hal.ticks_diff(self.hal.ticks_ms(), self._lock_at)
        if left <= 0 or left > self._lock_ms:  # expired (or the tick counter wrapped)
            self._lock_at = None
            return 0
        return (left + 999) // 1000

    def _verify(self, pin):
        """None when `pin` is right, else the ("locked", s) / ("wrong_pin", n) error."""
        left = self.lock_s()
        if left:
            return ("locked", left)            # not even looked at while locked
        d = self.settings.data
        if _valid_pin(pin) and d["pin_hash"] and _hash(d["pin_salt"], pin) == d["pin_hash"]:
            self._wrong = self._lock_ms = 0    # the series starts over
            return None
        self._wrong += 1
        if self._wrong >= MAX_TRIES:
            # The counter is deliberately left alone when the lock ends, so after the
            # first lock every single wrong PIN locks again, and for twice as long.
            ms = self._lock_ms * 2 if self._lock_ms else LOCK_MS
            self._lock_ms = ms if ms < LOCK_MAX_MS else LOCK_MAX_MS
            self._lock_at = self.hal.ticks_ms()
            return ("locked", self._lock_ms // 1000)
        return ("wrong_pin", MAX_TRIES - self._wrong)

    # -- PIN ------------------------------------------------------------------
    def unlock(self, pin, volatile=False):
        err = self._verify(pin)
        if err is not None:
            return (None, err)
        return (self._issue(volatile), None)

    def _store_pin(self, pin):
        d = self.settings.data
        d["pin_salt"] = binascii.hexlify(self.hal.random_bytes(8)).decode()
        d["pin_hash"] = _hash(d["pin_salt"], pin)

    def set_pin(self, pin):
        self._store_pin(pin)
        self.settings.data["sessions"] = []
        self._volatile = set()
        self.settings.save()

    def change_pin(self, current, new, keep_token):
        if not _valid_pin(new):
            return ("invalid", "new")
        err = self._verify(current)
        if err is not None:
            return err
        kept_volatile = keep_token in self._volatile
        kept = keep_token in self.settings.data["sessions"]
        self._store_pin(new)
        self.settings.data["sessions"] = [keep_token] if kept else []
        self._volatile = set()
        if kept_volatile:
            self._volatile.add(keep_token)
        self.settings.save()
        return None
