"""The determinism hooks: no-ops unless a test sets them."""

import json
import os
import time
import unittest

from cli.harness import CliCase


def mailbox(case, name="demo"):
    path = os.path.join(case.state_home, "projects", name + ".mail.jsonl")
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


class HooksTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()

    def test_without_hooks_time_and_ids_are_real(self):
        self.ok("report", "--from", "dev", "one", cwd=self.root)
        msg = mailbox(self)[0]
        self.assertRegex(msg["id"], r"^[0-9a-f]{8}$")
        self.assertRegex(msg["src"], r"^send:[0-9a-f]{32}$")
        at = time.mktime(time.strptime(msg["at"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        self.assertLess(abs(at - time.time()), 120)

    def test_a_virtual_clock_and_seeded_ids(self):
        self.virtual_clock()
        self.seeded_ids("s")
        self.ok("report", "--from", "dev", "one", cwd=self.root)
        self.ok("report", "--from", "dev", "two", cwd=self.root)
        first, second = mailbox(self)
        self.assertEqual((first["at"], second["at"]), ("2026-01-02T03:04:05Z",) * 2)
        # Ids come in the order they are taken, across processes.
        ids = [self.seeded_id("s", n, nb) for n, nb in ((1, 16), (2, 4), (3, 16), (4, 4))]
        self.assertEqual((first["src"], first["id"]), ("send:" + ids[0], ids[1]))
        self.assertEqual((second["src"], second["id"]), ("send:" + ids[2], ids[3]))

    def test_a_sleep_advances_the_clock(self):
        # update --reload-now waits 2 s before it reloads: on the virtual
        # clock, which moves by exactly those 2 s, without really waiting.
        # A real 2 s sleep can't end in under 2 s, however idle the
        # machine; load only adds time. So of up to three runs, the best
        # is under 2 s: one load spike doesn't fail it, a real sleep fails
        # all three.
        self.virtual_clock()
        best = None
        for runs in range(1, 4):
            start = time.monotonic()
            self.ok("update", "--reload-now", cwd=self.root)
            took = time.monotonic() - start
            best = took if best is None else min(best, took)
            self.assertEqual(self.clock()["wall"], 1767323045.0 + 2 * runs)
            if best < 2.0:
                break
        self.assertLess(best, 2.0, "it really slept: %.2f s at best of %d runs" % (best, runs))

    def test_a_stepping_clock(self):
        self.virtual_clock(step=1.0)
        self.ok("report", "--from", "dev", "one", cwd=self.root)
        self.assertGreater(self.clock()["wall"], 1767323045.0)


if __name__ == "__main__":
    unittest.main()
