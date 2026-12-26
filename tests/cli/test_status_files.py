"""What `status` does besides printing: it retries pending messages, counts
the outbox and the leader's unread mail, and writes the snapshot the status
line reads (whole, on one virtual clock)."""

import os
import unittest

from cli.test_relay import RelayCase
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
                {"name": "leader", "agent": "claude", "state": "working",
                 "pending": 0},
                {"name": "dev", "agent": "claude", "state": "working",
                 "pending": 0},
                {"name": "rev", "agent": "codex", "state": "blocked",
                 "pending": 2},
                {"name": "sh", "agent": "shell", "state": "-", "pending": 0}]})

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


class NothingSecretOnDiskTest(RelayCase):
    """A shell started without a description has its whole command as its
    title, and Claude Code's own message can be a command too ("Running
    CMD..."), and so can the question of an agent that waits on the user: none
    may reach the state folder, by any command."""

    SECRET = "s3cr3t-t0ken"

    def on_disk(self):
        found = []
        for folder in (self.state_home, self.config_home):
            for base, _, files in os.walk(folder):
                for name in files:
                    with open(os.path.join(base, name), "rb") as f:
                        if self.SECRET.encode() in f.read():
                            found.append(name)
        return found

    def test_titles_and_messages_stay_off_the_disk(self):
        self.tab()
        command = "curl -H 'Token: %s' https://example.com" % self.SECRET
        tasks = [{"id": "b5deyikff", "state": "working", "app": "claude-code", "title": command,
                  "updated_at": "2026-01-02T03:03:20Z"},
                 {"id": "w1", "state": "working", "app": "claude-code", "title": command}]
        root = {"state": "working", "app": "claude-code", "msg": "Running " + command}
        self.edit_state("demo", lambda st: st.update(recrew_pending={
            "dev": {"action": "restart"}}))
        snap = os.path.join(self.state_home, "projects", "demo.status.json")
        members = [{"name": "dev", "state": "working", "tasks": [{"title": command}]}]
        self.fake_rex().remotes["new.ts.net"] = {"answers": {"do crew_overview": {
            "host_id": "h-new", "overview": [{"name": "ml", "crew": ["dev"], "tab": True,
                                              "counts": {"working": 1}, "tasks": 1,
                                              "members": members}]}}}
        env = {"REX_CREW_HOSTS": "new.ts.net"}
        for records in ([root] + tasks, [dict(root, msg="2 shells still running")] + tasks,
                        tasks):  # mid-turn; the turn over; only its tasks
            with self.subTest(records=len(records)):
                self.pane("dev")["status"] = records
                self.relay("--once")
                self.assertEqual(self.on_disk(), [])
                out = self.ok("-p", "demo", "status", "--tasks").out
                self.assertIn(self.SECRET, out)  # on screen it is shown
                self.assertEqual([m for m in self.read_json(snap)["members"]
                                  if m["name"] == "dev"][0]["tasks"], [{"kind": "shell"}, {}])
                out = self.ok("overview", "--tasks", "--all-hosts", env=env).out
                self.assertEqual(out.count(self.SECRET), 3, out)
                self.ok("overview", "--all-hosts", "--json", env=env)
                self.fails("-p", "demo", "restart", "dev")
                self.send("dev", "hi")
                self.assertEqual(self.on_disk(), [])
        # Asking the user about it: a message waits, and the log says why
        # without the question; `send` and `status` show it.
        why = "agent is waiting on the user"
        self.pane("dev")["status"] = [dict(root, state="blocked", msg="Allow %s?" % command)]
        r = self.send("dev", "waits")
        self.assertEqual(r.code, 3, r)
        self.assertIn("%s (Allow %s?)" % (why, command), r.out)
        self.queue("rev", "dev", "waits too")
        self.relay("--once")
        self.assertIn(self.SECRET, self.ok("-p", "demo", "status", "--json").out)
        self.assertEqual({e["reason"] for e in self.log() if e["status"] == "pending"}, {why})
        self.assertEqual(self.on_disk(), [])
        self.assertNotIn(self.SECRET, self.ok("-p", "demo", "log", "--pending").out)
        # An error that reads like one about its model: the relay restarts it
        # without the model and tells the leader, naming only what matched.
        self.edit_crew("demo", lambda c: c["crew"][0].update(model="opus"))
        self.edit_state("demo", lambda st: st["crew"]["dev"].update(
            launched={"effort": None, "model": "opus"}))
        said = "%s: ~/opus does not exist" % command
        self.pane("dev")["status"] = [{"state": "error", "app": "claude-code", "msg": said}]
        self.assertIn(self.SECRET, self.ok("-p", "demo", "status", "--json").out)
        r = self.relay("--once")
        self.assertIn('model failed: dev\'s agent couldn\'t use model opus ("does not exist")',
                      r.out + r.err)
        self.assertNotIn(self.SECRET, r.out + r.err)  # the relay log
        self.assertIn("does not exist", self.mailbox()[-1]["text"])
        self.assertEqual(self.on_disk(), [])
        # The host is away now: its last answer has the count, no titles.
        del self.fake_rex().remotes["new.ts.net"]
        lines = self.ok("overview", "--tasks", "--all-hosts", env=env).lines()
        self.assertIn("%-20s %-14s %s" % ("ml", "new", "1 working · 1 task (stale)"), lines)


if __name__ == "__main__":
    unittest.main()
