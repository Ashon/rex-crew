"""The project's lock (state_home()/projects/NAME.lock, flock): a command
that changes the crew waits for whoever holds it, the Python or the native
build, and goes on when it is let go."""

import os
import subprocess
import sys
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class ProjectLockTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.lock = os.path.join(self.state_home, "projects", "demo.lock")

    def held(self):
        """Another process holds the lock until the test ends or kills it."""
        os.makedirs(os.path.dirname(self.lock), exist_ok=True)
        p = subprocess.Popen([sys.executable, "-c", (
            "import fcntl, sys, time\n"
            "f = open(sys.argv[1], 'w'); fcntl.flock(f, fcntl.LOCK_EX)\n"
            "print('locked', flush=True); time.sleep(120)"), self.lock],
            stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.addCleanup(p.stdout.close)
        self.assertEqual(p.stdout.readline().strip(), "locked")
        return p

    def test_set_waits_for_the_lock(self):
        path = self.home_crew_path("demo")
        holder = self.held()
        p = self.start_cli("set", "effort", "high", cwd=self.root)
        with self.assertRaises(subprocess.TimeoutExpired):
            p.wait(timeout=1.5)
        self.assertNotIn("defaults", self.read_json(path))
        holder.kill()
        self.assertEqual(p.wait(timeout=60), 0)
        self.assertEqual(self.read_json(path)["defaults"], {"effort": "high"})
        self.assertIn("crew default effort: high, for crew members: ", self.background_output(p))

    def test_the_lock_is_let_go(self):
        # After a change, and after one that was refused under the lock.
        self.ok("set", "effort", "high", cwd=self.root)
        self.fails("set", "--for", "nobody", "effort", "high", cwd=self.root)
        self.fails("set", "effort", "no-such-level", cwd=self.root)
        import fcntl
        with open(self.lock, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if someone still held it
        self.ok("set", "effort", "default", cwd=self.root)


if __name__ == "__main__":
    unittest.main()
