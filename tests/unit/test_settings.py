# settings.py: defaults, load/merge/corruption, atomic save, legacy import, validation (SPEC 4.1, 7, 10).
import json
import os
import unittest

from hal_sim import HAL
from petfeeder import settings as S
from petfeeder.settings import Settings
from tmp_kit import tmpdir


def exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def read(path):
    with open(path, "rb") as f:
        return f.read()


def write(path, data):
    with open(path, "w") as f:
        f.write(data)


LEGACY = {
    "motor_type": "stepper",
    "pins": {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 5},
    "stepper": {"step_delay_us": 1200},
    "feed": {"feed_degrees": 1080, "feed_reverse": False, "cooldown_s": 30,
             "antijam_back_deg": 0, "antijam_every_deg": 180},
    "wifi": {"ssid": "PERIQUITO", "password": "periquito2024"},
    "telegram": {"token": "123:abc", "allowed_chat_ids": [1]},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tmpdir("settings")
        self.hal = HAL(self.dir)
        self.path = self.hal.path("settings.json")
        self.s = Settings(self.hal)

    def reload(self):
        s = Settings(self.hal)
        s.load()
        return s

    def put(self, obj):
        write(self.path, json.dumps(obj))

    def on_disk(self):
        with open(self.path) as f:
            return json.load(f)


class DefaultsTest(Base):
    def test_min_valid_is_2026(self):
        self.assertEqual(S.MIN_VALID, 1767225600)

    def test_defaults_match_the_schema(self):
        d = S.defaults()
        self.assertEqual(d["v"], 1)
        self.assertEqual(d["wifi"], {"ssid": "", "password": ""})
        self.assertEqual((d["pet"], d["tz"], d["tz_offset_min"]), ("", "", 0))
        self.assertEqual((d["pin_salt"], d["pin_hash"], d["sessions"]), ("", "", []))
        self.assertEqual(d["portion_size"], 8)
        self.assertEqual(d["schedule"], {"on": True, "feeds": []})
        self.assertEqual(d["motor"], {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
                                      "antijam_back_deg": 30, "antijam_every_deg": 45, "cooldown_s": 30})
        self.assertEqual(d["hw"], {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 5,
                                   "deg_per_size": 90, "watchdog_s": 60})
        self.assertIsNone(d["notice"])
        self.assertEqual(len(d), 13)

    def test_defaults_are_fresh_each_time(self):
        a = S.defaults()
        a["motor"]["step_delay_us"] = 4000
        a["schedule"]["feeds"].append({"t": 1, "p": 1, "on": True})
        a["sessions"].append("x")
        b = S.defaults()
        self.assertEqual(b["motor"]["step_delay_us"], 1600)
        self.assertEqual(b["schedule"]["feeds"], [])
        self.assertEqual(b["sessions"], [])
        self.assertIsNot(Settings(self.hal).data, Settings(self.hal).data)

    def test_first_boot_uses_defaults_and_writes_nothing(self):
        self.s.load()
        self.assertEqual(self.s.data, S.defaults())
        self.assertFalse(self.s.configured)
        self.assertEqual(os.listdir(self.dir), [])

    def test_configured_needs_wifi_and_pin(self):
        s = self.s
        self.assertFalse(s.configured)
        s.data["wifi"]["ssid"] = "PERIQUITO"
        self.assertFalse(s.configured)
        s.data["pin_hash"] = "ab12"
        self.assertTrue(s.configured)
        s.data["wifi"]["ssid"] = ""
        self.assertFalse(s.configured)


class LoadSaveTest(Base):
    def test_save_is_atomic_and_round_trips(self):
        s = self.s
        s.data["pet"] = "Milo"
        s.data["schedule"]["feeds"] = [{"t": 420, "p": 2, "on": True}]
        s.data["sessions"] = ["aa", "bb"]
        s.save()
        self.assertEqual(os.listdir(self.dir), ["settings.json"])      # no .tmp left behind
        self.assertEqual(self.on_disk(), s.data)
        self.assertEqual(self.reload().data, s.data)

    def test_save_replaces_a_stale_tmp(self):
        write(self.path + ".tmp", "{half a file")
        self.s.data["pet"] = "Milo"
        self.s.save()
        self.assertFalse(exists(self.path + ".tmp"))
        self.assertEqual(self.reload().data["pet"], "Milo")

    def test_failed_save_leaves_the_old_file_intact(self):
        self.s.data["pet"] = "Milo"
        self.s.save()
        before = read(self.path)
        os.mkdir(self.path + ".tmp")                                   # the write to .tmp fails
        self.s.data["pet"] = "Rex"
        with self.assertRaises(OSError):
            self.s.save()
        self.assertEqual(read(self.path), before)                      # only a finished file is renamed in

    def test_missing_keys_filled_unknown_keys_kept(self):
        self.put({"pet": "Milo", "motor": {"step_delay_us": 2000, "future_knob": 3},
                  "future": {"x": [1, 2]}, "hw": {"led": 2}})
        s = self.reload()
        d = s.data
        self.assertEqual(d["pet"], "Milo")
        self.assertEqual(d["motor"]["step_delay_us"], 2000)
        self.assertEqual(d["motor"]["cooldown_s"], 30)                 # filled
        self.assertEqual(d["motor"]["future_knob"], 3)                 # kept
        self.assertEqual(d["future"], {"x": [1, 2]})
        self.assertEqual(d["hw"]["led"], 2)
        self.assertEqual(d["hw"]["in1"], 19)
        self.assertEqual(d["portion_size"], 8)
        self.assertEqual(d["schedule"], {"on": True, "feeds": []})
        s.save()                                                       # and they survive a save
        again = self.reload().data
        self.assertEqual(again["future"], {"x": [1, 2]})
        self.assertEqual(again["motor"]["future_knob"], 3)

    def test_load_does_not_rewrite_a_valid_file(self):
        self.put({"pet": "Milo", "wifi": {"ssid": "PERIQUITO", "password": "periquito2024"}})
        before = read(self.path)
        self.reload()
        self.assertEqual(read(self.path), before)
        self.assertEqual(os.listdir(self.dir), ["settings.json"])

    def test_load_replaces_previous_state(self):
        self.s.data["pet"] = "Ghost"
        self.s.load()                                                  # no file
        self.assertEqual(self.s.data["pet"], "")

    def test_corrupt_file_is_set_aside(self):
        write(self.path, '{"pet": "Mil')
        s = self.reload()
        self.assertEqual(s.data, S.defaults())
        self.assertFalse(exists(self.path))
        self.assertEqual(read(self.hal.path("settings.bad")), b'{"pet": "Mil')

    def test_empty_file_is_corrupt(self):
        write(self.path, "")
        self.assertEqual(self.reload().data, S.defaults())
        self.assertTrue(exists(self.hal.path("settings.bad")))

    def test_json_that_is_not_an_object_is_corrupt(self):
        for text in ("[1, 2]", '"hello"', "7", "null"):
            write(self.path, text)
            s = self.reload()
            self.assertEqual(s.data, S.defaults())
            self.assertFalse(exists(self.path))
            self.assertEqual(read(self.hal.path("settings.bad")), text.encode())   # replaces the older .bad

    def test_unreadable_file_is_set_aside(self):
        os.mkdir(self.path)                                            # open() fails with EISDIR
        s = self.reload()
        self.assertEqual(s.data, S.defaults())
        self.assertFalse(exists(self.path))
        self.assertTrue(exists(self.hal.path("settings.bad")))

    def test_settings_work_after_corruption(self):
        write(self.path, "garbage")
        s = self.reload()
        self.assertIsNone(s.apply({"pet": "Milo"}))
        self.assertEqual(self.reload().data["pet"], "Milo")

    def test_wrong_types_fall_back_to_defaults(self):
        self.put({"pet": 5, "tz": None, "tz_offset_min": "x", "portion_size": True, "sessions": "abc",
                  "wifi": "home", "motor": {"reverse": 1, "step_delay_us": 1500.5, "antijam_on": "no"},
                  "schedule": [], "hw": {"in1": "19", "deg_per_size": 90.0}, "notice": 3,
                  "pin_hash": ["x"]})
        d = self.reload().data
        self.assertEqual(d, S.defaults())

    def test_one_wrong_typed_key_does_not_discard_the_file(self):
        # Throwing the whole file away would forget the WiFi, the PIN and the schedule:
        # the feeder would reopen as an unprotected setup AP and stop feeding.
        good = {"wifi": {"ssid": "PERIQUITO", "password": "periquito2024"}, "pin_salt": "00", "pin_hash": "ff",
                "pet": "Milo", "tz": "America/Guayaquil", "tz_offset_min": -300, "portion_size": 5,
                "schedule": {"on": True, "feeds": [{"t": 420, "p": 2, "on": True}]},
                "motor": {"cooldown_s": 45}}
        for bad in ({"pet": 5}, {"tz": None}, {"schedule": {"on": True, "feeds": 3}},
                    {"sessions": "abc"}, {"motor": {"reverse": "yes", "cooldown_s": 45}}):
            src = json.loads(json.dumps(good))
            for k in bad:
                src[k] = bad[k]
            self.put(src)
            s = self.reload()
            d = s.data
            label = repr(bad)
            self.assertTrue(s.configured, label)
            self.assertEqual(d["wifi"], good["wifi"], label)
            self.assertEqual((d["pin_salt"], d["pin_hash"]), ("00", "ff"), label)
            self.assertEqual((d["tz_offset_min"], d["portion_size"], d["motor"]["cooldown_s"]), (-300, 5, 45), label)
            # only the bad value fell back to its default
            self.assertEqual(d["pet"], "" if "pet" in bad else "Milo", label)
            self.assertEqual(d["tz"], "" if "tz" in bad else "America/Guayaquil", label)
            self.assertEqual(d["schedule"]["feeds"], [] if "schedule" in bad else good["schedule"]["feeds"], label)
            self.assertEqual(d["sessions"], [], label)
            self.assertEqual(d["motor"]["reverse"], False, label)
            self.assertEqual(os.listdir(self.dir), ["settings.json"], label)       # not set aside as settings.bad

    def test_out_of_range_values_fall_back(self):
        self.put({"portion_size": 500, "tz_offset_min": 9000, "pet": "x" * 40, "tz": "z" * 65,
                  "motor": {"step_delay_us": 10, "cooldown_s": -5, "antijam_every_deg": 9999,
                            "antijam_back_deg": 181}})
        d = self.reload().data
        self.assertEqual(d["portion_size"], 8)
        self.assertEqual(d["tz_offset_min"], 0)
        self.assertEqual(d["pet"], "x" * 24)
        self.assertEqual(d["tz"], "")
        self.assertEqual(d["motor"], S.motor_defaults())

    def test_loaded_backoff_never_exceeds_every(self):
        self.put({"motor": {"antijam_back_deg": 120, "antijam_every_deg": 60}})
        m = self.reload().data["motor"]
        self.assertEqual((m["antijam_back_deg"], m["antijam_every_deg"]), (60, 60))

    def test_loaded_schedule_is_cleaned(self):
        feeds = [{"t": 900, "p": 2, "on": True}, {"t": 420, "p": 1, "on": False}, {"t": 900, "p": 5, "on": True},
                 {"t": 2000, "p": 1, "on": True}, "junk", {"t": 60, "p": 9, "on": True}, {"t": 30, "p": 1}]
        self.put({"schedule": {"on": False, "feeds": feeds}})
        sch = self.reload().data["schedule"]
        self.assertEqual(sch["on"], False)
        self.assertEqual(sch["feeds"], [{"t": 420, "p": 1, "on": False}, {"t": 900, "p": 2, "on": True}])

    def test_loaded_schedule_keeps_at_most_six(self):
        self.put({"schedule": {"on": True, "feeds": [{"t": i * 60, "p": 1, "on": True} for i in range(9)]}})
        self.assertEqual(len(self.reload().data["schedule"]["feeds"]), 6)

    def test_valid_notice_and_sessions_survive(self):
        self.put({"notice": "clock_reset", "sessions": ["a1", "b2"], "pin_salt": "00", "pin_hash": "ff"})
        d = self.reload().data
        self.assertEqual(d["notice"], "clock_reset")
        self.assertEqual(d["sessions"], ["a1", "b2"])
        self.assertEqual((d["pin_salt"], d["pin_hash"]), ("00", "ff"))


class LegacyImportTest(Base):
    def legacy(self, **over):
        cfg = json.loads(json.dumps(LEGACY))            # deep copy
        for k in over:
            if over[k] is None:
                cfg.pop(k, None)
            else:
                cfg[k] = over[k]
        write(self.hal.path("config.json"), json.dumps(cfg))
        return cfg

    def old_file(self):
        with open(self.hal.path("config.json")) as f:
            return json.load(f)

    def test_imports_the_template_values(self):
        self.legacy()
        s = self.reload()
        d = s.data
        self.assertEqual(d["hw"], S.defaults()["hw"])
        # step delay: the old loop cost about 400 us per half-step on top of its 1200
        self.assertEqual(d["motor"], {"reverse": False, "step_delay_us": 1600, "antijam_on": False,
                                      "antijam_back_deg": 0, "antijam_every_deg": 180, "cooldown_s": 30})
        self.assertEqual(d["portion_size"], 6)          # 1080 deg = 2 portions of 6 * 90
        self.assertEqual(self.on_disk(), d)             # written, so the import happens once

    def test_wifi_is_not_imported(self):
        self.legacy()
        s = self.reload()
        self.assertEqual(s.data["wifi"], {"ssid": "", "password": ""})
        self.assertFalse(s.configured)
        self.assertNotIn(b"periquito2024", read(self.path))

    def test_old_file_loses_its_secrets(self):
        self.legacy()
        self.reload()
        old = self.old_file()
        self.assertNotIn("wifi", old)
        self.assertNotIn("telegram", old)
        self.assertEqual(old["pins"], LEGACY["pins"])
        self.assertEqual(old["feed"], LEGACY["feed"])
        self.assertEqual(old["stepper"], LEGACY["stepper"])
        self.assertEqual(old["motor_type"], "stepper")
        raw = read(self.hal.path("config.json"))
        self.assertNotIn(b"periquito2024", raw)
        self.assertNotIn(b"123:abc", raw)
        self.assertEqual(sorted(os.listdir(self.dir)), ["config.json", "settings.json"])    # no .tmp

    def test_old_file_without_secrets_is_left_alone(self):
        self.legacy(wifi=None, telegram=None)
        before = read(self.hal.path("config.json"))
        self.reload()
        self.assertEqual(read(self.hal.path("config.json")), before)

    def test_custom_values(self):
        self.legacy(pins={"in1": 13, "in2": 12, "in3": 14, "in4": 27, "led": 2, "button": 0},
                    stepper={"step_delay_us": 2000},
                    feed={"feed_degrees": 720, "feed_reverse": True, "cooldown_s": 45,
                          "antijam_back_deg": 20, "antijam_every_deg": 90})
        d = self.reload().data
        hw = d["hw"]
        self.assertEqual((hw["in1"], hw["in2"], hw["in3"], hw["in4"], hw["led"]), (13, 12, 14, 27, 2))
        self.assertNotIn("button", hw)
        self.assertEqual((hw["deg_per_size"], hw["watchdog_s"]), (90, 60))
        self.assertEqual(d["motor"], {"reverse": True, "step_delay_us": 2400, "antijam_on": True,
                                      "antijam_back_deg": 20, "antijam_every_deg": 90, "cooldown_s": 45})
        self.assertEqual(d["portion_size"], 4)

    def test_values_are_clamped(self):
        self.legacy(stepper={"step_delay_us": 200},
                    feed={"feed_degrees": 100000, "cooldown_s": 9999, "antijam_back_deg": 500,
                          "antijam_every_deg": 5})
        d = self.reload().data
        m = d["motor"]
        self.assertEqual(m["step_delay_us"], 900)       # 200 + 400, then clamped
        self.assertEqual(m["cooldown_s"], 600)
        self.assertEqual(m["antijam_every_deg"], 15)
        self.assertEqual(m["antijam_back_deg"], 15)     # 500 -> 180 -> clamped to every
        self.assertTrue(m["antijam_on"])
        self.assertEqual(d["portion_size"], 20)

    def test_values_are_clamped_low_and_high(self):
        self.legacy(stepper={"step_delay_us": 99999},
                    feed={"feed_degrees": 10, "cooldown_s": -3, "antijam_back_deg": -4,
                          "antijam_every_deg": 5000})
        d = self.reload().data
        m = d["motor"]
        self.assertEqual(m["step_delay_us"], 5000)      # clamped after the 400 was added
        self.assertEqual(m["cooldown_s"], 0)
        self.assertEqual(m["antijam_every_deg"], 720)
        self.assertEqual(m["antijam_back_deg"], 0)
        self.assertFalse(m["antijam_on"])
        self.assertEqual(d["portion_size"], 1)

    def test_step_delay_gets_the_old_loop_overhead_added(self):
        self.assertEqual(S.LEGACY_STEP_US, 400)
        for old, new in ((1200, 1600), (1200.0, 1600), (900, 1300), (600, 1000), (499, 900),
                         (4600, 5000), (4601, 5000), (4800, 5000)):
            self.legacy(stepper={"step_delay_us": old})
            os.remove(self.path) if exists(self.path) else None
            self.assertEqual(self.reload().data["motor"]["step_delay_us"], new, "old %r" % (old,))
        # nothing to import: the new default, with nothing added
        self.legacy(stepper={})
        os.remove(self.path)
        self.assertEqual(self.reload().data["motor"]["step_delay_us"], 1600)
        # and the old file keeps its own value, so a repeated import adds the 400 once
        self.legacy(stepper={"step_delay_us": 1200})
        os.remove(self.path)
        self.reload()
        self.assertEqual(self.old_file()["stepper"], {"step_delay_us": 1200})

    def test_backoff_clamped_to_every(self):
        self.legacy(feed={"antijam_back_deg": 150, "antijam_every_deg": 100})
        m = self.reload().data["motor"]
        self.assertEqual((m["antijam_back_deg"], m["antijam_every_deg"], m["antijam_on"]), (100, 100, True))

    def test_portion_size_rounding(self):
        for deg, size in ((720, 4), (1080, 6), (800, 4), (1000, 6), (180, 1), (3600, 20), (3601, 20)):
            self.legacy(feed={"feed_degrees": deg})
            os.remove(self.path) if exists(self.path) else None
            self.assertEqual(self.reload().data["portion_size"], size, "feed_degrees %d" % deg)

    def test_missing_sections_keep_defaults(self):
        write(self.hal.path("config.json"), json.dumps({"wifi": {"ssid": "x", "password": "y"}}))
        s = self.reload()
        self.assertEqual(s.data, S.defaults())
        self.assertTrue(exists(self.path))
        self.assertEqual(self.old_file(), {})

    def test_odd_types_are_ignored(self):
        self.legacy(pins={"in1": "19", "in2": 99, "in3": True, "led": 4},
                    stepper="fast",
                    feed={"feed_degrees": "many", "feed_reverse": 1, "cooldown_s": 20.0,
                          "antijam_back_deg": None, "antijam_every_deg": [1]})
        d = self.reload().data
        self.assertEqual(d["hw"], {"in1": 19, "in2": 21, "in3": 22, "in4": 23, "led": 4,
                                   "deg_per_size": 90, "watchdog_s": 60})
        want = S.motor_defaults()
        want["cooldown_s"] = 20
        self.assertEqual(d["motor"], want)
        self.assertEqual(d["portion_size"], 8)

    def test_secrets_are_dropped_before_settings_are_saved(self):
        self.legacy()
        s = Settings(self.hal)
        order = []
        real = s._write

        def spy(name, obj):
            order.append((name, "wifi" in obj and obj["wifi"].get("password") == "periquito2024"))
            real(name, obj)

        s._write = spy
        s.load()
        # config.json is rewritten first; a reset after it finds no settings.json and imports again
        self.assertEqual(order, [("config.json", False), ("settings.json", False)])

    def test_interrupted_first_boot_leaves_no_secrets_and_imports_again(self):
        self.legacy(stepper={"step_delay_us": 2000})
        s = Settings(self.hal)

        def reset():
            raise KeyboardInterrupt()                   # serial Ctrl-C, or think "power cut", at the save

        s.save = reset
        with self.assertRaises(KeyboardInterrupt):
            s.load()
        self.assertFalse(exists(self.path))             # the import did not finish...
        raw = read(self.hal.path("config.json"))
        self.assertNotIn(b"periquito2024", raw)         # ...but the secrets are already gone
        self.assertNotIn(b"123:abc", raw)
        d = self.reload().data                          # next boot: the import simply runs again
        self.assertEqual(d["motor"]["step_delay_us"], 2400)
        self.assertEqual(d["portion_size"], 6)
        self.assertEqual(self.on_disk(), d)

    def test_secrets_are_dropped_even_if_settings_cannot_be_saved(self):
        self.legacy()
        os.mkdir(self.path + ".tmp")                    # the write of settings.json fails
        s = self.reload()
        self.assertEqual(s.data, S.defaults())          # import failed: defaults, and the boot goes on
        self.assertFalse(exists(self.path))
        old = self.old_file()
        self.assertEqual(sorted(old), ["feed", "motor_type", "pins", "stepper"])
        os.rmdir(self.path + ".tmp")
        self.assertEqual(self.reload().data["portion_size"], 6)      # retried on the next boot

    def test_import_goes_on_when_the_old_file_cannot_be_rewritten(self):
        self.legacy()
        before = read(self.hal.path("config.json"))
        os.mkdir(self.hal.path("config.json.tmp"))      # the rewrite fails
        d = self.reload().data
        self.assertEqual(d["portion_size"], 6)
        self.assertEqual(self.on_disk(), d)
        self.assertEqual(read(self.hal.path("config.json")), before)
        os.rmdir(self.hal.path("config.json.tmp"))

    def test_infinite_and_nan_values_are_ignored(self):
        self.assertIsNone(S._num(float("inf")))
        self.assertIsNone(S._num(float("-inf")))
        self.assertIsNone(S._num(float("nan")))
        self.assertEqual((S._num(1200.0), S._num(-3.9), S._num(7)), (1200, -3, 7))
        self.assertIsNone(S._num(True))
        # JSON has no infinity, but "1e999" parses as one: it must not make the import
        # raise (it would raise again on every boot and never get anything imported)
        write(self.hal.path("config.json"),
              '{"stepper": {"step_delay_us": 1e999}, "wifi": {"ssid": "PERIQUITO", "password": "periquito2024"},'
              ' "feed": {"feed_degrees": 1e999, "cooldown_s": -1e999, "antijam_back_deg": 1e400,'
              ' "antijam_every_deg": 90, "feed_reverse": true}}')
        d = self.reload().data
        want = S.motor_defaults()
        want["reverse"] = True
        want["antijam_every_deg"] = 90
        self.assertEqual(d["motor"], want)
        self.assertEqual(d["portion_size"], 8)
        self.assertEqual(self.on_disk(), d)             # imported, once
        self.assertNotIn(b"periquito2024", read(self.hal.path("config.json")))

    def test_absurd_feed_degrees_are_clamped_not_fatal(self):
        for text, size in (("1" + "0" * 400, 20), ("-1" + "0" * 400, 1), ("1e300", 20), ("-1e300", 1)):
            write(self.hal.path("config.json"), '{"feed": {"feed_degrees": %s}}' % text)
            os.remove(self.path) if exists(self.path) else None
            self.assertEqual(self.reload().data["portion_size"], size, text[:8])
            self.assertTrue(exists(self.path), text[:8])

    def test_import_happens_only_once(self):
        self.legacy()
        self.reload()
        self.legacy(feed={"feed_degrees": 180})         # a later edit of the old file is ignored
        self.assertEqual(self.reload().data["portion_size"], 6)

    def test_existing_settings_win_over_legacy(self):
        self.put({"portion_size": 3})
        self.legacy()
        before = read(self.hal.path("config.json"))
        self.assertEqual(self.reload().data["portion_size"], 3)
        self.assertEqual(read(self.hal.path("config.json")), before)   # untouched, secrets and all

    def test_corrupt_legacy_file_never_raises(self):
        for text in ("{nope", "[1]", ""):
            write(self.hal.path("config.json"), text)
            s = self.reload()
            self.assertEqual(s.data, S.defaults())
            self.assertEqual(read(self.hal.path("config.json")), text.encode())


class ApplyTest(Base):
    def test_accepts_every_listed_key(self):
        patch = {"pet": "  Milo ", "tz": "America/Guayaquil", "tz_offset_min": -300, "portion_size": 12,
                 "motor": {"reverse": True, "step_delay_us": 900, "antijam_on": True,
                           "antijam_back_deg": 45, "antijam_every_deg": 45, "cooldown_s": 0}}
        self.assertIsNone(self.s.apply(patch))
        d = self.reload().data                           # saved
        self.assertEqual(d["pet"], "Milo")               # trimmed
        self.assertEqual((d["tz"], d["tz_offset_min"], d["portion_size"]), ("America/Guayaquil", -300, 12))
        self.assertEqual(d["motor"], patch["motor"])

    def test_partial_motor_patch_keeps_the_rest(self):
        self.assertIsNone(self.s.apply({"motor": {"cooldown_s": 600}}))
        want = S.motor_defaults()
        want["cooldown_s"] = 600
        self.assertEqual(self.reload().data["motor"], want)

    def test_limits_are_inclusive(self):
        ok = ({"portion_size": 1}, {"portion_size": 20}, {"tz_offset_min": -720}, {"tz_offset_min": 840},
              {"pet": "x" * 24}, {"pet": "Ñandú \U0001F408"}, {"tz": ""}, {"tz": "z" * 64},
              {"motor": {"step_delay_us": 900}}, {"motor": {"step_delay_us": 5000}},
              {"motor": {"antijam_every_deg": 720}}, {"motor": {"antijam_back_deg": 0}},
              {"motor": {"antijam_every_deg": 180, "antijam_back_deg": 180}},
              {"motor": {"antijam_back_deg": 0, "antijam_every_deg": 15}},
              {"motor": {"cooldown_s": 0}}, {"motor": {"cooldown_s": 600}}, {"motor": {}}, {})
        for patch in ok:
            self.assertIsNone(self.s.apply(patch), repr(patch))

    def bad(self, patch, field):
        before = json.dumps(self.s.data)
        self.assertEqual(self.s.apply(patch), field, repr(patch))
        self.assertEqual(json.dumps(self.s.data), before, "mutated by %r" % (patch,))

    def test_rejects_non_dict_bodies(self):
        for body in ([], [{"pet": "Milo"}], "pet", None, 7, True, 1.5):
            self.bad(body, "body")

    def test_rejects_unlisted_keys(self):
        for k in ("wifi", "hw", "pin_hash", "pin_salt", "sessions", "schedule", "notice", "v", "Pet", "clock"):
            self.bad({k: "x"}, k)
        self.bad({"pet": "Milo", "wifi": {"ssid": "x"}}, "wifi")

    def test_rejects_unlisted_motor_keys_by_bare_name(self):
        self.bad({"motor": {"speed": 1}}, "speed")
        self.bad({"motor": {"cooldown_s": 10, "in1": 4}}, "in1")
        self.bad({"motor": []}, "motor")
        self.bad({"motor": "fast"}, "motor")
        self.bad({"motor": None}, "motor")

    def test_pet_rules(self):
        for v in ("", "   ", "x" * 25, 5, None, True, ["Milo"]):
            self.bad({"pet": v}, "pet")

    def test_tz_rules(self):
        for v in ("z" * 65, 5, None, False):
            self.bad({"tz": v}, "tz")

    def test_integer_fields_are_strict(self):
        for k, lo, hi in (("tz_offset_min", -720, 840), ("portion_size", 1, 20)):
            for v in (lo - 1, hi + 1, True, False, float(lo), "5", None, [5]):
                self.bad({k: v}, k)

    def test_motor_integer_fields_are_strict(self):
        for k, lo, hi in (("step_delay_us", 900, 5000), ("antijam_back_deg", 0, 180),
                          ("antijam_every_deg", 15, 720), ("cooldown_s", 0, 600)):
            for v in (lo - 1, hi + 1, True, float(hi), "30", None):
                self.bad({"motor": {k: v}}, k)

    def test_motor_bool_fields_are_strict(self):
        for k in ("reverse", "antijam_on"):
            for v in (1, 0, "true", None):
                self.bad({"motor": {k: v}}, k)

    def test_backoff_may_not_exceed_every(self):
        self.bad({"motor": {"antijam_back_deg": 60, "antijam_every_deg": 45}}, "antijam_back_deg")
        self.bad({"motor": {"antijam_back_deg": 46}}, "antijam_back_deg")       # stored every = 45
        self.bad({"motor": {"antijam_every_deg": 29}}, "antijam_back_deg")      # stored back = 30
        self.assertIsNone(self.s.apply({"motor": {"antijam_every_deg": 30}}))
        self.assertIsNone(self.s.apply({"motor": {"antijam_back_deg": 100, "antijam_every_deg": 100}}))

    def test_all_or_nothing(self):
        self.bad({"pet": "Milo", "portion_size": 99}, "portion_size")
        self.bad({"portion_size": 5, "motor": {"cooldown_s": 10, "step_delay_us": 1}}, "step_delay_us")
        self.assertFalse(exists(self.path))              # nothing was saved either

    def test_no_change_no_flash_write(self):
        self.assertIsNone(self.s.apply({}))
        self.assertIsNone(self.s.apply({"portion_size": 8, "motor": {"cooldown_s": 30}}))
        self.assertFalse(exists(self.path))
        self.assertIsNone(self.s.apply({"portion_size": 9}))
        self.assertTrue(exists(self.path))


class ScheduleTest(Base):
    def f(self, t, p=2, on=True):
        return {"t": t, "p": p, "on": on}

    def test_valid_schedule_is_sorted_and_saved(self):
        r = self.s.set_schedule(False, [self.f(1110), self.f(420, 1), self.f(750, 5, False)])
        self.assertIsNone(r)
        sch = self.reload().data["schedule"]
        self.assertEqual(sch, {"on": False, "feeds": [self.f(420, 1), self.f(750, 5, False), self.f(1110)]})

    def test_limits(self):
        self.assertIsNone(self.s.set_schedule(True, [self.f(0, 1), self.f(1439, 5)]))
        self.assertIsNone(self.s.set_schedule(True, []))
        self.assertEqual(self.s.data["schedule"]["feeds"], [])

    def test_six_is_the_maximum(self):
        six = [self.f(i * 100) for i in range(6)]
        self.assertIsNone(self.s.set_schedule(True, six))
        self.assertEqual(self.s.set_schedule(True, six + [self.f(700)]), ("too_many", 6))
        self.assertEqual(len(self.s.data["schedule"]["feeds"]), 6)
        self.assertEqual(S.MAX_FEEDS, 6)

    def test_duplicate_time_reports_the_second_entry(self):
        r = self.s.set_schedule(True, [self.f(420), self.f(750), self.f(420, 3, False)])
        self.assertEqual(r, ("duplicate_time", 2))
        self.assertEqual(self.s.data["schedule"]["feeds"], [])
        self.assertFalse(exists(self.path))

    def test_invalid_entries_report_their_index(self):
        bad = ({"t": -1, "p": 2, "on": True}, {"t": 1440, "p": 2, "on": True}, {"t": 60, "p": 0, "on": True},
               {"t": 60, "p": 6, "on": True}, {"t": 60, "p": 2, "on": 1}, {"t": 60, "p": 2},
               {"p": 2, "on": True}, {"t": 60, "on": True}, {"t": 60, "p": 2, "on": True, "x": 1},
               {"t": 60.0, "p": 2, "on": True}, {"t": True, "p": 2, "on": True}, {"t": "60", "p": 2, "on": True},
               {"t": 60, "p": 2.0, "on": True}, {"t": 60, "p": True, "on": True}, [60, 2, True], "07:00", None)
        for entry in bad:
            self.assertEqual(self.s.set_schedule(True, [self.f(420), entry]), ("invalid", 1), repr(entry))
        self.assertEqual(self.s.data["schedule"]["feeds"], [])

    def test_invalid_body(self):
        for on in (1, 0, "true", None):
            self.assertEqual(self.s.set_schedule(on, []), ("invalid", -1))
        for feeds in (None, {}, "x", 5, (self.f(1),)):
            self.assertEqual(self.s.set_schedule(True, feeds), ("invalid", -1))

    def test_stored_entries_are_copies(self):
        entry = self.f(420)
        self.s.set_schedule(True, [entry])
        entry["p"] = 5
        self.assertEqual(self.s.data["schedule"]["feeds"][0]["p"], 2)


class ResetTest(Base):
    def fill(self):
        s = self.s
        d = s.data
        d["wifi"] = {"ssid": "PERIQUITO", "password": "periquito2024"}
        d["pin_salt"] = "0011223344556677"
        d["pin_hash"] = "ab" * 32
        d["sessions"] = ["aa" * 16, "bb" * 16]
        d["pet"] = "Milo"
        d["tz"] = "America/Guayaquil"
        d["tz_offset_min"] = -300
        d["portion_size"] = 11
        d["notice"] = "clock_reset"
        s.set_schedule(True, [{"t": 420, "p": 2, "on": True}])
        s.apply({"motor": {"reverse": True, "step_delay_us": 3000, "cooldown_s": 5}})
        return s

    def test_restore_motor(self):
        s = self.fill()
        s.restore_motor()
        d = self.reload().data
        self.assertEqual(d["motor"], S.motor_defaults())
        self.assertEqual((d["pet"], d["portion_size"]), ("Milo", 11))
        self.assertTrue(s.configured)

    def test_access_reset_clears_only_access(self):
        s = self.fill()
        self.assertTrue(s.configured)
        s.access_reset()
        self.assertFalse(s.configured)
        d = self.reload().data                           # saved
        self.assertEqual(d["wifi"], {"ssid": "", "password": ""})
        self.assertEqual((d["pin_salt"], d["pin_hash"], d["sessions"]), ("", "", []))
        self.assertEqual((d["pet"], d["tz"], d["tz_offset_min"], d["portion_size"]),
                         ("Milo", "America/Guayaquil", -300, 11))
        self.assertEqual(d["schedule"], {"on": True, "feeds": [{"t": 420, "p": 2, "on": True}]})
        self.assertEqual((d["motor"]["reverse"], d["motor"]["step_delay_us"], d["motor"]["cooldown_s"]),
                         (True, 3000, 5))
        raw = read(self.path)
        self.assertNotIn(b"periquito2024", raw)
        self.assertNotIn(b"abab", raw)

    def test_access_reset_removes_stale_copies(self):
        s = self.fill()
        write(self.hal.path("settings.bad"), '{"wifi": {"password": "periquito2024"}}')
        write(self.path + ".tmp", '{"wifi": {"password": "periquito2024"}}')
        write(self.hal.path("feedlog.bin"), "log")
        s.access_reset()
        self.assertEqual(sorted(os.listdir(self.dir)), ["feedlog.bin", "settings.json"])    # the log stays

    def test_access_reset_without_stale_copies(self):
        self.fill().access_reset()
        self.assertEqual(os.listdir(self.dir), ["settings.json"])


class ValidatorsTest(unittest.TestCase):
    def test_validate_pet(self):
        self.assertEqual(S.validate_pet("Milo"), "Milo")
        self.assertEqual(S.validate_pet("  Sir Fluff \n"), "Sir Fluff")
        self.assertEqual(S.validate_pet("x" * 24), "x" * 24)
        self.assertEqual(S.validate_pet(" " + "x" * 24 + " "), "x" * 24)
        self.assertEqual(S.validate_pet("Ñ"), "Ñ")
        for bad in ("", " \t ", "x" * 25, None, 5, True, b"Milo", ["M"]):
            self.assertIsNone(S.validate_pet(bad), repr(bad))

    def test_validate_pin(self):
        for good in ("0000", "1234", "9999"):
            self.assertTrue(S.validate_pin(good))
        for bad in ("", "123", "12345", "12a4", " 123", "12.4", "-123", "١٢٣٤",
                    1234, None, True, b"1234", ["1", "2", "3", "4"]):
            self.assertFalse(S.validate_pin(bad), repr(bad))

    def test_validate_wifi(self):
        self.assertIsNone(S.validate_wifi("PERIQUITO", "periquito2024"))
        self.assertIsNone(S.validate_wifi("Cafe Libre", ""))                 # open network
        self.assertIsNone(S.validate_wifi("x", "12345678"))
        self.assertIsNone(S.validate_wifi("x" * 32, "p" * 63))
        self.assertIsNone(S.validate_wifi("ñ" * 16, "12345678"))        # 32 bytes
        for ssid in ("", "x" * 33, "ñ" * 17, None, 5, b"home"):
            self.assertEqual(S.validate_wifi(ssid, "12345678"), "ssid", repr(ssid))
        for pw in ("1234567", "p" * 64, "x", None, 12345678, True):
            self.assertEqual(S.validate_wifi("home", pw), "password", repr(pw))
        self.assertEqual(S.validate_wifi("", "short"), "ssid")               # ssid is reported first
