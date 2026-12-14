# settings.py -- settings.json: defaults, load, atomic save, validation, legacy import.
#
# One Settings object owns the dict described in SPEC 4.1. Whoever mutates
# settings.data calls save() before returning to its caller. Validation is strict on
# purpose (a bool is not an int, a float is not an int): everything that reaches the
# motor or the scheduler has passed through here.
import json
import os

MIN_VALID = 1767225600        # 2026-01-01 UTC: any clock earlier than this is "not set"
MAX_FEEDS = 6
NAME = "settings.json"
LEGACY = "config.json"
# The old firmware stepped in an interpreted loop that cost about 0.4 ms per half-step
# on top of its step_delay_us (12288 half-steps took about 20 s at 1200). The HAL now
# sleeps exactly step_delay_us, so an imported value gets that time added back.
LEGACY_STEP_US = 400

# Integer fields that carry a range (SPEC 4.1); the motor keys are used bare.
_RANGES = {
    "portion_size": (1, 20),
    "tz_offset_min": (-720, 840),
    "step_delay_us": (900, 5000),
    "antijam_back_deg": (0, 180),
    "antijam_every_deg": (15, 720),
    "cooldown_s": (0, 600),
}
_MOTOR_INTS = ("step_delay_us", "antijam_back_deg", "antijam_every_deg", "cooldown_s")
_MOTOR_BOOLS = ("reverse", "antijam_on")


def motor_defaults():
    return {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
            "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30}


def defaults():
    """A fresh settings dict; never shared, so callers may mutate it."""
    return {
        "v": 1,
        "wifi": {"ssid": "", "password": ""},
        "pet": "",
        "tz": "", "tz_offset_min": 0,
        "pin_salt": "", "pin_hash": "",
        "sessions": [],
        "portion_size": 8,
        "schedule": {"on": True, "feeds": []},
        "motor": motor_defaults(),
        "hw": {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 5,
               "deg_per_size": 90, "watchdog_s": 60},
        "notice": None,
    }


def _int_ok(v, key):
    lo, hi = _RANGES[key]
    return type(v) is int and lo <= v <= hi


def validate_pet(s):
    """Returns the trimmed name (1..24 characters) or None."""
    if not isinstance(s, str):
        return None
    s = s.strip()
    return s if 1 <= len(s) <= 24 else None


def validate_pin(s):
    if not isinstance(s, str) or len(s) != 4:
        return False
    for c in s:
        if c not in "0123456789":      # str.isdigit() is not trusted with non-ASCII digits
            return False
    return True


def validate_wifi(ssid, password):
    """Returns None when both are acceptable, else "ssid" or "password"."""
    if not isinstance(ssid, str) or not 1 <= len(ssid.encode()) <= 32:
        return "ssid"
    if not isinstance(password, str) or not (password == "" or 8 <= len(password) <= 63):
        return "password"
    return None


def _feed_ok(f):
    return (isinstance(f, dict)
            and type(f.get("t")) is int and 0 <= f["t"] <= 1439
            and type(f.get("p")) is int and 1 <= f["p"] <= 5
            and type(f.get("on")) is bool)


def _merge(base, src):
    # Lay the loaded dict over fresh defaults. Unknown keys are kept; a value whose
    # type does not match its default is dropped so the default survives.
    for k in src:
        v = src[k]
        if k in base:
            b = base[k]
            if isinstance(b, dict):
                if isinstance(v, dict):
                    _merge(b, v)
                continue
            if b is not None and type(v) is not type(b):
                continue
        base[k] = v
    return base


def _sanitize(d):
    # Out-of-range values in a hand-edited file fall back to their defaults.
    dm = motor_defaults()
    m = d["motor"]
    for k in _MOTOR_INTS:
        if not _int_ok(m[k], k):
            m[k] = dm[k]
    if m["antijam_back_deg"] > m["antijam_every_deg"]:
        m["antijam_back_deg"] = m["antijam_every_deg"]
    if not _int_ok(d["portion_size"], "portion_size"):
        d["portion_size"] = 8
    if not _int_ok(d["tz_offset_min"], "tz_offset_min"):
        d["tz_offset_min"] = 0
    if len(d["pet"]) > 24:
        d["pet"] = d["pet"][:24]
    if len(d["tz"]) > 64:
        d["tz"] = ""
    if d["notice"] is not None and not isinstance(d["notice"], str):
        d["notice"] = None
    feeds = []
    seen = set()
    for f in d["schedule"]["feeds"]:
        if _feed_ok(f) and f["t"] not in seen and len(feeds) < MAX_FEEDS:
            seen.add(f["t"])
            feeds.append(f)
    feeds.sort(key=lambda f: f["t"])
    d["schedule"]["feeds"] = feeds


def _num(v):
    # Legacy values may be floats ("step_delay_us": 1200.0); None when not a number.
    # inf and nan (JSON "1e999") are not numbers either: int() would raise on them.
    if type(v) is int:
        return v
    return int(v) if type(v) is float and v - v == 0 else None


def _clamped(v, key):
    lo, hi = _RANGES[key]
    return lo if v < lo else hi if v > hi else v


class Settings:
    def __init__(self, hal):
        self.hal = hal
        self.data = defaults()

    @property
    def configured(self):
        d = self.data
        return d["wifi"]["ssid"] != "" and d["pin_hash"] != ""

    # -- load / save --------------------------------------------------------
    def load(self):
        self.data = defaults()
        path = self.hal.path(NAME)
        try:
            os.stat(path)
        except OSError:
            try:
                self._import_legacy()
            except Exception as e:      # a broken legacy file must not stop the boot
                print("settings: legacy import failed:", repr(e))
                self.data = defaults()
            return
        try:
            with open(path) as f:
                src = json.load(f)
            if not isinstance(src, dict):
                raise ValueError("not an object")
            _merge(self.data, src)
            _sanitize(self.data)
        except Exception as e:
            print("settings: corrupt file, using defaults:", repr(e))
            self.data = defaults()
            self._remove("settings.bad")
            try:
                os.rename(path, self.hal.path("settings.bad"))
            except OSError:
                pass

    def save(self):
        self._write(NAME, self.data)

    def _write(self, name, obj):
        path = self.hal.path(name)
        with open(path + ".tmp", "w") as f:
            json.dump(obj, f)
            f.flush()
        os.rename(path + ".tmp", path)

    def _remove(self, name):
        try:
            os.remove(self.hal.path(name))
        except OSError:
            pass

    def _import_legacy(self):
        # One-time import of the old firmware's config.json (it is not read again once
        # settings.json exists).
        try:
            with open(self.hal.path(LEGACY)) as f:
                old = json.load(f)
        except OSError:
            return                      # no legacy file: plain first boot
        if not isinstance(old, dict):
            return
        if "wifi" in old or "telegram" in old:
            # The secrets are not carried over; drop them from the old file too, and do
            # it BEFORE settings.json exists: a reset between the two writes then just
            # repeats the import, instead of leaving the secrets on flash for good.
            old.pop("wifi", None)
            old.pop("telegram", None)
            try:
                self._write(LEGACY, old)
            except OSError as e:
                print("settings: could not rewrite config.json:", repr(e))
        d = self.data
        m = d["motor"]
        pins = old.get("pins")
        if isinstance(pins, dict):
            for k in ("in1", "in2", "in3", "in4", "led"):
                if type(pins.get(k)) is int and 0 <= pins[k] <= 39:
                    d["hw"][k] = pins[k]
        feed = old.get("feed")
        feed = dict(feed) if isinstance(feed, dict) else {}
        st = old.get("stepper")
        if isinstance(st, dict):
            feed["step_delay_us"] = st.get("step_delay_us")
        for k in _MOTOR_INTS:
            v = _num(feed.get(k))
            if v is not None:
                if k == "step_delay_us":
                    v += LEGACY_STEP_US
                m[k] = _clamped(v, k)
        if m["antijam_back_deg"] > m["antijam_every_deg"]:
            m["antijam_back_deg"] = m["antijam_every_deg"]
        if _num(feed.get("antijam_back_deg")) is not None:
            m["antijam_on"] = m["antijam_back_deg"] > 0
        if type(feed.get("feed_reverse")) is bool:
            m["reverse"] = feed["feed_reverse"]
        v = _num(feed.get("feed_degrees"))
        if v is not None:
            # the old single feed becomes the default 2 portions (bounded first: an
            # absurd integer must not overflow the float division)
            v = 0 if v < 0 else 7200 if v > 7200 else v
            d["portion_size"] = _clamped(int(round(v / 2 / 90)), "portion_size")
        self.save()

    # -- mutations ----------------------------------------------------------
    def apply(self, patch):
        """PUT /api/settings: all-or-nothing. Returns None, or the offending field."""
        if not isinstance(patch, dict):
            return "body"
        for k in patch:
            if k not in ("pet", "tz", "tz_offset_min", "portion_size", "motor"):
                return str(k)
        d = self.data
        pet = None
        if "pet" in patch:
            pet = validate_pet(patch["pet"])
            if pet is None:
                return "pet"
        if "tz" in patch and not (isinstance(patch["tz"], str) and len(patch["tz"]) <= 64):
            return "tz"
        for k in ("tz_offset_min", "portion_size"):
            if k in patch and not _int_ok(patch[k], k):
                return k
        pm = patch.get("motor", {})
        if not isinstance(pm, dict):
            return "motor"
        for k in pm:
            if k not in _MOTOR_INTS and k not in _MOTOR_BOOLS:
                return str(k)
        for k in _MOTOR_BOOLS:
            if k in pm and type(pm[k]) is not bool:
                return k
        for k in _MOTOR_INTS:
            if k in pm and not _int_ok(pm[k], k):
                return k
        m = d["motor"]
        # cross-field rule, checked on the result of the merge
        if pm.get("antijam_back_deg", m["antijam_back_deg"]) > pm.get("antijam_every_deg", m["antijam_every_deg"]):
            return "antijam_back_deg"
        changed = False
        for k in patch:
            if k == "motor":
                for mk in pm:
                    if m[mk] != pm[mk]:
                        m[mk] = pm[mk]
                        changed = True
            else:
                v = pet if k == "pet" else patch[k]
                if d[k] != v:
                    d[k] = v
                    changed = True
        if changed:
            self.save()
        return None

    def set_schedule(self, on, feeds):
        """PUT /api/schedule. Returns None, or (code, index) with index -1 for the body itself."""
        if type(on) is not bool or not isinstance(feeds, list):
            return ("invalid", -1)
        if len(feeds) > MAX_FEEDS:
            return ("too_many", MAX_FEEDS)
        out = []
        for i in range(len(feeds)):
            f = feeds[i]
            if not _feed_ok(f) or len(f) != 3:
                return ("invalid", i)
            for g in out:
                if g["t"] == f["t"]:
                    return ("duplicate_time", i)
            out.append({"t": f["t"], "p": f["p"], "on": f["on"]})
        out.sort(key=lambda f: f["t"])
        sch = self.data["schedule"]
        sch["on"] = on
        sch["feeds"] = out
        self.save()
        return None

    def restore_motor(self):
        self.data["motor"] = motor_defaults()
        self.save()

    def access_reset(self):
        """Forget the WiFi network, the PIN and every session; keep everything else."""
        d = self.data
        d["wifi"] = {"ssid": "", "password": ""}
        d["pin_salt"] = ""
        d["pin_hash"] = ""
        d["sessions"] = []
        self.save()
        # stale copies could still hold the old password or PIN hash
        self._remove("settings.bad")
        self._remove(NAME + ".tmp")
