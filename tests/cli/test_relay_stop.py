"""A relay stuck on old code (rust-port.md 6.3): its log says new code
doesn't load, with no restart since. ensure_relay (here through `report`)
and every `update` stop it, under the project lock, and start the current
code; anything else about the running relay is left alone. The relay is a
stand-in process holding the relay lock, with a relay's command line."""

import json
import os
import signal
import subprocess
import sys
import unittest

from cli.harness import CliCase
from cli import test_update  # not its classes: discovery would run them twice

# Holds the relay lock (argv[1]) like a relay, until it is signalled.
HOLDER = ("import fcntl, sys, time\n"
          "f = open(sys.argv[1], 'a')\n"
          "fcntl.flock(f, fcntl.LOCK_EX)\n"
          "print('locked', flush=True)\n"
          "time.sleep(120)\n")
STUCK = ("2026-01-02T03:04:06Z relay %d: new code in /x/bin/rex-crew doesn't load "
         "(`version` exited 1: boom); keeping the running relay\n")


class StuckRelayCase(CliCase):

    def setUp(self):
        super().setUp()
        self.fake_rex()
        self.root = self.init_crew()
        self.selector = os.path.dirname(self.home_crew_path("demo"))
        self.projects = os.path.join(self.state_home, "projects")
        os.makedirs(self.projects, exist_ok=True)

    def relay(self, argv_tail=None):
        """A stand-in relay holding the lock; its pid."""
        lock = os.path.join(self.projects, "demo.relay.lock")
        tail = ["-p", self.selector, "relay"] if argv_tail is None else argv_tail
        p = subprocess.Popen([sys.executable, "-c", HOLDER, lock] + tail,
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end, p)
        self.assertEqual(p.stdout.readline(), "locked\n")
        self.holder = p
        # What ps says about it (ps is the fake: it answers from the world).
        self.fake_rex().ps[str(p.pid)] = " ".join(
            [sys.executable, "-c", "<the loader>", "/x/bin/rex-crew"] + tail)
        return p.pid

    def end(self, p):
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdout.close()

    def log(self, *lines):
        with open(os.path.join(self.projects, "demo.relay.log"), "a") as f:
            f.writelines(lines)

    def started(self, pid):
        return "2026-01-02T03:04:05Z relay %d: started for %s\n" % (pid, self.root)

    def relay_starts(self):
        return [d for d in self.detached() if d["argv"][-1:] == ["relay"]]

    def stopped(self):
        try:
            return self.holder.wait(10) == -signal.SIGTERM
        except subprocess.TimeoutExpired:
            return False


class EnsureRelayTest(StuckRelayCase):

    def report(self):
        return self.ok("report", "--from", "dev", "hi", cwd=self.root)

    def test_a_stuck_relay_is_stopped_and_started_again(self):
        pid = self.relay()
        self.log(self.started(pid), STUCK % pid)
        self.report()
        self.assertTrue(self.stopped(), "the stuck relay got SIGTERM")
        self.assertEqual(self.relay_starts(), [{"argv": ["-p", self.selector, "relay"],
                                                "cwd": self.root}])

    def test_a_relay_that_restarted_since_is_left_alone(self):
        pid = self.relay()
        self.log(self.started(pid), STUCK % pid,
                 "2026-01-02T03:04:07Z relay %d: rex-crew changed on disk; restarting the "
                 "relay with the new code\n" % pid, self.started(pid))
        self.report()
        self.assertIsNone(self.holder.poll())
        self.assertEqual(self.relay_starts(), [])

    def test_a_healthy_relay_is_left_alone(self):
        pid = self.relay()
        self.log(self.started(pid))
        self.report()
        self.assertIsNone(self.holder.poll())
        self.assertEqual(self.relay_starts(), [])

    def test_a_process_that_isnt_this_relay_is_never_signalled(self):
        # The log's pid is a process holding the lock, but ps doesn't show it
        # as this project's relay: another crew's, or a pid reused.
        for tail in (["-p", "/elsewhere", "relay"], ["-p", self.selector, "status"], None):
            with self.subTest(tail=tail):
                pid = self.relay(tail or [])
                if tail is None:  # gone from ps (exited, a pid not visible here)
                    del self.fake_rex().ps[str(pid)]
                self.log(self.started(pid), STUCK % pid)
                self.report()
                self.assertIsNone(self.holder.poll())
                self.assertEqual(self.relay_starts(), [])
                self.end(self.holder)

    def test_the_status_line_never_stops_one(self):
        # statusline starts a missing relay, but never waits on one.
        pid = self.relay()
        self.log(self.started(pid), STUCK % pid)
        self.ok("statusline", "--claude", stdin="{}", cwd=self.root,
                env={"REX_CREW_PROJECT": "demo", "REX_CREW_NAME": "dev"})
        self.assertIsNone(self.holder.poll())


class UpdateStopsStuckRelaysTest(test_update.UpToDateCheckoutTest, StuckRelayCase):
    """Every `update`, "up to date" included, against the throwaway clone."""

    def setUp(self):
        # Through the MRO, StuckRelayCase.setUp makes the crew, then the
        # throwaway clone is made (self.root becomes the clone).
        super().setUp()
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})

    def test_update_restarts_a_stuck_relay(self):
        pid = self.relay()
        self.log(self.started(pid), STUCK % pid)
        r = self.ok("update")
        self.assertIn("  relay stuck on old code: demo restarted", r.out)
        self.assertTrue(self.stopped())
        self.assertEqual(len(self.relay_starts()), 1)

    def test_update_json_says_so(self):
        pid = self.relay()
        self.log(self.started(pid), STUCK % pid)
        res = self.ok_json("update", "--json")
        self.assertEqual(res["stuck_relays"], [{"project": "demo", "status": "restarted"}])

    def test_nothing_stuck_adds_nothing(self):
        self.log(self.started(self.relay()))
        res = self.ok_json("update", "--json")
        self.assertNotIn("stuck_relays", res)

    def test_check_touches_nothing(self):
        pid = self.relay()
        self.log(self.started(pid), STUCK % pid)
        self.ok("update", "--check")
        self.assertIsNone(self.holder.poll())

    def ok_json(self, *args):
        return json.loads(self.ok(*args).out)

    # The plugin tests of the base class run once, in test_update.
    test_a_lagging_record_is_brought_in_step = None
    test_a_current_record_is_left_alone = None
    test_check_only_says_so = None
    test_without_claude_nothing_is_said = None
    test_homebrews_rex_crew_installed_too_is_noted = None


if __name__ == "__main__":
    unittest.main()
