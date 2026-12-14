"""tests/runlock.py: one test run on this machine at a time."""

import os
import subprocess
import sys
import tempfile
import time
import unittest

import guard  # noqa: F401  (no build is started on the user's own home)

HERE = os.path.dirname(os.path.abspath(__file__))

HOLD = """
import sys, time
sys.path.insert(0, %r)
from runlock import machine_lock
with machine_lock(sys.argv[1], targeted=sys.argv[3:] == ["targeted"]):
    print("in", flush=True)
    time.sleep(float(sys.argv[2]))
print("out", flush=True)
""" % HERE


class MachineLockTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, REX_CREW_TEST_LOCK=os.path.join(self.tmp.name, "lock"))
        self.env.pop("REX_CREW_TEST_LOCK_HELD", None)  # run.py holds it around this test

    def hold(self, what, seconds, targeted=False, **env):
        p = subprocess.Popen([sys.executable, "-c", HOLD, what, str(seconds)] +
                             (["targeted"] if targeted else []),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=dict(self.env, **env))
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.stdout.close)
        return p

    def test_a_second_run_waits_for_the_first(self):
        first = self.hold("first", 1.5)
        self.assertEqual(first.stdout.readline(), "in\n")  # it holds the lock
        t0 = time.monotonic()
        second = self.hold("second", 0)
        out, err = second.communicate(timeout=30)
        first.communicate(timeout=30)
        self.assertEqual(out, "in\nout\n")
        self.assertGreater(time.monotonic() - t0, 0.5)
        self.assertIn("second: waiting for pid %d in " % first.pid, err)
        self.assertIn(": first (", err)
        self.assertIn("second: waited ", err)

    def test_a_targeted_run_queues_apart_from_full_runs(self):
        full = self.hold("full", 30)
        self.addCleanup(full.kill)
        self.assertEqual(full.stdout.readline(), "in\n")
        first = self.hold("first", 1.5, targeted=True)
        self.addCleanup(first.kill)
        self.assertEqual(first.stdout.readline(), "in\n")  # not behind the full run
        out, err = self.hold("second", 0, targeted=True).communicate(timeout=30)
        self.assertEqual(out, "in\nout\n")
        self.assertIn("second: waiting for pid %d in " % first.pid, err)  # behind the first

    def test_off_and_a_nested_run_dont_wait(self):
        first = self.hold("first", 30)
        self.addCleanup(first.kill)
        self.assertEqual(first.stdout.readline(), "in\n")
        for env in ({"REX_CREW_TEST_LOCK": "off"}, {"REX_CREW_TEST_LOCK_HELD": "1"}):
            with self.subTest(env=env):
                out, err = self.hold("second", 0, **env).communicate(timeout=10)
                self.assertEqual((out, err), ("in\nout\n", ""))

    def test_a_lock_it_cant_open_runs_unlocked(self):
        path = os.path.join(self.tmp.name, "no", "such", "lock")
        out, err = self.hold("solo", 0, REX_CREW_TEST_LOCK=path).communicate(timeout=10)
        self.assertEqual(out, "in\nout\n")
        self.assertEqual(err, "solo: no test lock (%s: No such file or directory); "
                         "running anyway\n" % path)

    def test_the_lock_file_is_emptied_after(self):
        self.hold("first", 0).communicate(timeout=10)
        with open(self.env["REX_CREW_TEST_LOCK"]) as f:
            self.assertEqual(f.read(), "")


if __name__ == "__main__":
    unittest.main()
