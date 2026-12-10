# Minimal unittest subset for the MicroPython unix port, so the firmware tests run on the
# same interpreter family as the ESP32. Only what tests/unit uses; not a general replacement.


class SkipTest(Exception):
    pass


class _Raises:
    def __init__(self, exc):
        self.expected = exc
        self.exception = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, tb):
        if exc_type is None:
            raise AssertionError("%r not raised" % (self.expected,))
        if issubclass(exc_type, self.expected):
            self.exception = exc_value
            return True
        return False


class TestCase:
    def setUp(self):
        pass

    def tearDown(self):
        pass

    def skipTest(self, reason):
        raise SkipTest(reason)

    def fail(self, msg=""):
        raise AssertionError(msg)

    def assertTrue(self, x, msg=""):
        if not x:
            raise AssertionError(msg or "%r is not true" % (x,))

    def assertFalse(self, x, msg=""):
        if x:
            raise AssertionError(msg or "%r is not false" % (x,))

    def assertEqual(self, a, b, msg=""):
        if not a == b:
            raise AssertionError(msg or "%r != %r" % (a, b))

    def assertNotEqual(self, a, b, msg=""):
        if a == b:
            raise AssertionError(msg or "%r == %r" % (a, b))

    def assertIs(self, a, b, msg=""):
        if a is not b:
            raise AssertionError(msg or "%r is not %r" % (a, b))

    def assertIsNot(self, a, b, msg=""):
        if a is b:
            raise AssertionError(msg or "%r is %r" % (a, b))

    def assertIsNone(self, x, msg=""):
        if x is not None:
            raise AssertionError(msg or "%r is not None" % (x,))

    def assertIsNotNone(self, x, msg=""):
        if x is None:
            raise AssertionError(msg or "unexpectedly None")

    def assertIn(self, a, b, msg=""):
        if a not in b:
            raise AssertionError(msg or "%r not in %r" % (a, b))

    def assertNotIn(self, a, b, msg=""):
        if a in b:
            raise AssertionError(msg or "%r in %r" % (a, b))

    def assertGreater(self, a, b, msg=""):
        if not a > b:
            raise AssertionError(msg or "%r not > %r" % (a, b))

    def assertGreaterEqual(self, a, b, msg=""):
        if not a >= b:
            raise AssertionError(msg or "%r not >= %r" % (a, b))

    def assertLess(self, a, b, msg=""):
        if not a < b:
            raise AssertionError(msg or "%r not < %r" % (a, b))

    def assertLessEqual(self, a, b, msg=""):
        if not a <= b:
            raise AssertionError(msg or "%r not <= %r" % (a, b))

    def assertAlmostEqual(self, a, b, places=7, msg="", delta=None):
        if delta is not None:
            ok = abs(a - b) <= delta
        else:
            ok = round(abs(a - b), places) == 0
        if not ok:
            raise AssertionError(msg or "%r != %r (almost)" % (a, b))

    def assertRaises(self, exc, func=None, *args, **kwargs):
        if func is None:
            return _Raises(exc)
        try:
            func(*args, **kwargs)
        except exc:
            return None
        raise AssertionError("%r not raised" % (exc,))


def run_module(mod, stats, only=None):
    """Run every TestCase in `mod`. stats = {"run","failed","skipped","errors":[...]}"""
    for cname in sorted(dir(mod)):
        cls = getattr(mod, cname)
        if not (isinstance(cls, type) and issubclass(cls, TestCase) and cls is not TestCase):
            continue
        for mname in sorted(dir(cls)):
            if not mname.startswith("test"):
                continue
            label = "%s.%s.%s" % (mod.__name__, cname, mname)
            if only and only not in label:
                continue
            inst = cls()
            stats["run"] += 1
            try:
                inst.setUp()
                try:
                    getattr(inst, mname)()
                finally:
                    inst.tearDown()
            except SkipTest:
                stats["skipped"] += 1
            except Exception as e:  # noqa: BLE001 - a test runner reports everything
                stats["failed"] += 1
                stats["errors"].append((label, e))


def main():
    import sys
    mod = sys.modules["__main__"]
    stats = {"run": 0, "failed": 0, "skipped": 0, "errors": []}
    run_module(mod, stats)
    for label, e in stats["errors"]:
        print("FAIL", label)
        sys.print_exception(e)
    print("ran %d, failed %d, skipped %d" % (stats["run"], stats["failed"], stats["skipped"]))
    if stats["failed"]:
        sys.exit(1)
