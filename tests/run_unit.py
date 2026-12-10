# Runs tests/unit/test_*.py under the MicroPython unix port:
#
#   micropython tests/run_unit.py            # everything
#   micropython tests/run_unit.py clock      # only modules/tests whose name contains "clock"
#
# Run it from the repository root. Each test module is unloaded after its run, so the whole
# suite also fits in the small heap of `micropython -X heapsize=400k` (SPEC 2.1).
import gc
import os
import sys

ROOT = "."
for p in ("tests/unit", "tests/shim", "sim", "micropython"):
    sys.path.insert(0, ROOT + "/" + p)

import tmp_kit   # noqa: E402  (tests/unit: this run's scratch directory and ports)
import unittest  # noqa: E402  (the shim in tests/shim)

only = sys.argv[1] if len(sys.argv) > 1 else None
stats = {"run": 0, "failed": 0, "skipped": 0, "errors": []}
names = sorted(f[:-3] for f in os.listdir(ROOT + "/tests/unit") if f.startswith("test_") and f.endswith(".py"))


def run_one(name):
    gc.collect()
    mod = None
    try:
        mod = __import__(name)
    except Exception as e:  # an import error is a failure of the whole module
        stats["failed"] += 1
        stats["errors"].append((name + " (import)", e))
    if mod is not None:
        before = stats["run"]
        unittest.run_module(mod, stats, only)
        if stats["run"] > before:
            print("%-28s %d tests" % (name, stats["run"] - before))
        mod = None
    # Forget the test modules (one may have imported another) before compiling the next.
    for m in list(sys.modules):
        if m.startswith("test_"):
            del sys.modules[m]


try:
    for name in names:
        run_one(name)
finally:
    tmp_kit.cleanup()        # also after Ctrl-C: nothing of this run stays in /tmp

for label, e in stats["errors"]:
    print("\nFAIL", label)
    sys.print_exception(e)
print("\nran %d, failed %d, skipped %d" % (stats["run"], stats["failed"], stats["skipped"]))
sys.exit(1 if stats["failed"] else 0)
