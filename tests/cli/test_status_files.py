"""What `status` does besides printing: it retries pending messages, counts
the outbox and the leader's unread mail, and writes the snapshot the status
line reads (whole, on one virtual clock)."""

import os
import unittest

from cli.test_send import AT, SendCase

HEADER = "%-12s %-9s %-8s %-9s %-16s %-14s %-24s %s" % ("NAME", "AGENT", "PANE", "STATE",
                                                       "EFFORT", "MODEL", "RUNS", "DETAIL")


class StatusFilesTest(SendCase):

    def status(self, *args):
        return self.ok("-p", "demo", "status", *args)

    def snapshot_file(self):
        return self.read_json(self.state_home, "projects", "demo.status.json")

    def test_the_snapshot(self):
        self.tab()
        self.pane("dev")["status"] = [{"state": "working", "msg": "tests", "updated_at": "2"}]
        self.pane("rev")["status"] = [{"state": "blocked", "msg": "Allow?", "updated_at": "2"}]
        self.send("rev", "one")
        self.send("rev", "two")
        self.pane("leader")["status"] = [{"state": "working"}]
        self.report("done")
        self.report("more", sender="rev")
        self.ok("-p", "demo", "mail", "next")
        del self.fake_rex().blocks[self.b["sh"]]
        self.status()
        snap = self.snapshot_file()
        self.assertEqual(list(snap), ["at", "time", "window_id", "outbox", "mail", "members"])
        self.assertEqual(snap, {
            "at": AT, "time": 1767323045.0, "window_id": self.pane("dev")["window_id"],
            "outbox": 0, "mail": 1,
            "members": [
                {"name": "leader", "agent": "claude", "state": "working", "msg": None,
                 "pending": 0},
                {"name": "dev", "agent": "claude", "state": "working", "msg": "tests",
                 "pending": 0},
                {"name": "rev", "agent": "codex", "state": "blocked", "msg": "Allow?",
                 "pending": 2},
                {"name": "sh", "agent": "shell", "state": "-", "msg": None, "pending": 0}]})

    def test_the_lines_above_and_the_pending_count(self):
        self.tab()
        self.pane("rev")["status"] = [{"state": "blocked", "msg": "Allow?", "updated_at": "2"}]
        self.send("rev", "one")
        self.pane("leader")["status"] = [{"state": "working"}]
        self.report("done")
        self.report("more")
        fake = self.env["REX_BIN"]
        self.env["REX_BIN"] = self.path("no-rex")     # as from a sandbox
        self.send("dev", "queued", sender="rev")
        self.env["REX_BIN"] = fake
        r = self.status()
        lines = r.lines()
        self.assertEqual(lines[1], "tab %s  relay stopped  outbox 1 waiting"
                         % self.pane("dev")["window_id"])
        self.assertEqual(lines[2], "leader mail: 2 unread (`%s mail next`)" % self.cli_name)
        self.assertEqual(lines[3], HEADER)
        self.assertEqual(lines[6].split(None, 7)[3:], ["blocked", "-", "-", "-",
                                                       "[1 pending] Allow?"])
        data = self.status("--json").json()
        self.assertEqual(list(data), ["project", "root", "window_id", "session_id", "relay",
                                      "outbox", "mail", "members"])
        self.assertEqual((data["relay"], data["outbox"], data["mail"]), (False, 1, 2))
        self.assertEqual([m["pending"] for m in data["members"]], [0, 0, 1, 0])

    def test_messages_an_older_version_queued_right_in_the_roots_outbox(self):
        self.tab()
        root = self.registry()["demo"]["root"]
        legacy = os.path.join(root, ".rex-crew", "outbox")
        os.makedirs(os.path.join(legacy, "demo"), exist_ok=True)
        for name in ("1.json", "2.json", ".3.json", "4.txt"):
            self.write_json(os.path.join(legacy, name), {"to": "dev", "text": "old"})
        self.write_json(os.path.join(legacy, "demo", "5.json"), {"to": "dev", "text": "new"})
        r = self.status()
        self.assertEqual(r.lines()[1], "tab %s  relay stopped  outbox 3 waiting"
                         % self.pane("dev")["window_id"])
        self.assertEqual(self.status("--json").json()["outbox"], 3)
        self.assertEqual(self.snapshot_file()["outbox"], 3)

    def test_it_retries_what_is_pending(self):
        self.tab()
        self.pane("dev")["status"] = [{"state": "blocked", "msg": "?"}]
        self.send("dev", "one")
        self.send("dev", "two")
        self.pane("dev")["status"] = [{"state": "idle"}]
        r = self.status()
        self.assertEqual([p.split("\n")[0] for p in self.pane("dev")["pastes"]],
                         ["[from leader] one", "[from leader] two"])
        self.assertEqual([e["status"] for e in self.log()], ["delivered", "delivered"])
        self.assertNotIn("pending", r.out)
        self.assertEqual(self.snapshot_file()["members"][1]["pending"], 0)

    def test_it_never_types_the_mail_notice(self):
        self.tab()
        self.pane("leader")["status"] = [{"state": "working"}]
        self.report("done")
        self.pane("leader")["status"] = [{"state": "idle"}]
        self.status()
        self.assertEqual(self.pane("leader")["pastes"], [])

    def test_no_tab_no_snapshot(self):
        self.fake_rex()
        self.status()
        self.assertFalse(os.path.exists(os.path.join(self.state_home, "projects",
                                                     "demo.status.json")))
        self.assertEqual(self.detached(), [])


if __name__ == "__main__":
    unittest.main()
