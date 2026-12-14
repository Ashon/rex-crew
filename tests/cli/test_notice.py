"""The mail notice a report types into the leader's prompt, against the fake
Rex: never into text the user is writing (the screens of tests/fixtures/vt,
real panes), never into a leader that is busy, and not again until the leader
has had a turn or enough time has passed. Also the reports an older rex-crew
left pending in the log, which the next send files in the mailbox."""

import hashlib
import json
import os
import unittest

from cli.harness import both_paths
from cli.test_send import AT, SendCase

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")


def prompt_cases():
    with open(os.path.join(FIXTURES, "pure", "prompt_input.json"), encoding="utf-8") as f:
        return json.load(f)["cases"]


def read_vt(name):
    with open(os.path.join(FIXTURES, "vt", name), encoding="utf-8", newline="") as f:
        return f.read()


class NoticeCase(SendCase):

    def setUp(self):
        super().setUp()
        self.tab()
        self.notice_text = "[mail] %%d new from %%s: run `%s mail next`" % self.cli_name

    def told(self):
        return self.pane("leader")["pastes"]

    def mail_state(self):
        return self.read_json(self.state_home, "projects", "demo.mail.json")

    def later(self, seconds):
        clock = self.clock()
        clock["wall"] += seconds
        clock["mono"] += seconds
        self.write_json(self.env["REX_CREW_TEST_CLOCK"], clock)


@both_paths
class LeaderTypingTest(NoticeCase):

    def test_every_screen(self):
        """A notice is typed unless the input box holds text."""
        for n, case in enumerate(prompt_cases(), 1):
            with self.subTest(case=case["name"]):
                pane = self.pane("leader")
                pane["pastes"], pane["keys"] = [], []
                if case["screen"] is None:
                    pane.pop("vt", None)
                else:
                    pane["vt"] = read_vt(case["screen"])
                # A fresh mailbox each time: no notice is owed to an older one.
                for name in ("demo.mail.jsonl", "demo.mail.json"):
                    path = os.path.join(self.state_home, "projects", name)
                    if os.path.exists(path):
                        os.remove(path)
                r = self.report("report %d" % n)
                self.assertEqual(r.code, 0, r)
                self.assertEqual(len(self.mailbox()), 1)       # filed either way
                if case["want"] == "text":
                    self.assertEqual((self.told(), self.pane("leader")["keys"]), ([], []))
                    self.assertFalse(os.path.exists(os.path.join(
                        self.state_home, "projects", "demo.mail.json")))
                else:
                    self.assertEqual(self.told(), [self.notice_text % (1, "dev")])
                    self.assertEqual(self.pane("leader")["keys"], ["enter"])

    def test_it_comes_once_the_box_is_empty_again(self):
        self.pane("leader")["vt"] = read_vt("02-text.vt")
        self.report("one")
        self.report("two", sender="rev")
        self.assertEqual(self.told(), [])
        self.pane("leader")["vt"] = read_vt("01-empty-input.vt")
        self.report("three")
        self.assertEqual(self.told(), [self.notice_text % (3, "dev, rev")])
        self.assertEqual(self.mail_state()["notice"], {
            "at": AT, "time": 1767323045.0, "seq": 3, "count": 3, "reads": 0, "seen": False,
            "repeats": 0})

    def test_an_agent_with_no_input_marker_is_told_anyway(self):
        # Only Claude Code's box is known; a codex leader can't be read.
        self.edit_crew("demo", lambda c: c["leader"].update(agent="codex"))
        self.pane("leader")["vt"] = read_vt("02-text.vt")
        self.report("one")
        self.assertEqual(len(self.told()), 1)

    def test_a_screen_that_cant_be_read(self):
        # Nothing says the user is typing: the notice goes in.
        self.pane("leader")["vt"] = read_vt("02-text.vt")
        self.pane("leader")["fails"] = ["format"]
        r = self.report("one")
        self.assertEqual((r.code, r.err), (0, ""), r)
        self.assertEqual(len(self.told()), 1)


@both_paths
class WhenTest(NoticeCase):

    def test_not_into_a_shell_or_a_closed_pane(self):
        del self.pane("leader")["process"]
        self.report("one")
        self.assertEqual((self.told(), self.pane("leader")["line"]), ([], ""))
        del self.fake_rex().blocks[self.b["leader"]]
        r = self.report("two")
        self.assertEqual((r.code, r.err), (0, ""), r)
        self.assertEqual(len(self.mailbox()), 2)

    def test_an_agent_that_reports_no_state(self):
        self.pane("leader")["status"] = []
        self.report("one")                       # Claude Code reports one: it isn't ready
        self.assertEqual(self.told(), [])
        self.edit_crew("demo", lambda c: c.update(
            agents={"mine": {"start": ["mine"]}}, leader={"agent": "mine"}))
        self.report("two")                       # a custom agent may never report
        self.assertEqual(self.told(), [self.notice_text % (2, "dev")])

    def test_a_plain_shell_leader(self):
        self.edit_crew("demo", lambda c: c["leader"].update(agent="shell"))
        self.report("one")
        self.assertEqual((self.told(), self.pane("leader")["typed"]), ([], []))

    def test_again_after_two_five_then_ten_minutes(self):
        self.report("one")
        told = [1]
        for wait, again in ((119, False), (1, True), (299, False), (1, True), (599, False),
                            (1, True), (599, False), (1, True)):
            self.later(wait)
            self.report("more")
            if again:
                told.append(len(self.mailbox()))
            self.assertEqual([int(t.split()[1]) for t in self.told()], told, (wait, again))
        self.assertEqual(self.mail_state()["notice"]["repeats"], 4)

    def test_new_mail_after_the_leader_had_a_turn(self):
        self.report("one")
        self.report("two")
        self.assertEqual(len(self.told()), 1)
        # The leader's state changed after the notice: it saw it.
        self.pane("leader")["status"] = [{"state": "idle", "app": "claude",
                                         "updated_at": "2026-01-02T03:05:00Z"}]
        self.report("three")
        self.assertEqual(self.told()[1:], [self.notice_text % (3, "dev")])
        notice = self.mail_state()["notice"]
        self.assertEqual((notice["seq"], notice["count"], notice["seen"], notice["repeats"]),
                         (3, 3, False, 0))

    def test_after_the_leader_read_some(self):
        self.report("one")
        self.report("two")
        self.ok("-p", "demo", "mail", "next")
        self.assertEqual(len(self.told()), 1)
        self.report("three", sender="rev")
        self.assertEqual(self.told()[1:], [self.notice_text % (2, "dev, rev")])
        self.assertEqual(self.mail_state()["notice"]["reads"], 1)

    def test_a_send_to_a_member_says_nothing_of_the_mail(self):
        # Only a message to the leader looks at its mailbox; the relay does the rest.
        self.pane("leader")["status"] = [{"state": "working"}]
        self.report("one")
        self.pane("leader")["status"] = [{"state": "idle"}]
        self.send("dev", "hi")
        self.assertEqual(self.told(), [])


@both_paths
class OlderPendingReportsTest(NoticeCase):
    """An older rex-crew kept reports to the leader as pending log entries and
    typed them in. The next send files them in the mailbox, once each."""

    def write_log(self, *entries):
        path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    def test_filed_first_in_their_order(self):
        old = [{"id": "aaaa1111", "at": "2025-12-31T10:00:00Z", "from": "dev", "to": "leader",
                "text": "[from dev] done: été", "status": "pending",
                "reason": "agent is busy"},
               {"at": "2025-12-31T10:01:00Z", "from": "rev", "to": "leader",
                "text": "no id 한글", "status": "pending"},
               {"id": "cccc3333", "at": "2025-12-31T10:02:00Z", "from": "rex-crew",
                "to": "leader", "text": "/compact", "status": "pending", "control": True},
               {"id": "dddd4444", "at": "2025-12-31T10:03:00Z", "from": "leader", "to": "dev",
                "text": "[from leader] hi", "status": "delivered"}]
        self.write_log(*old)
        self.pane("leader")["status"] = [{"state": "working"}]   # the control entry waits
        r = self.report("new")
        self.assertIn("(mailbox #3;", r.out)
        no_id = hashlib.sha1(json.dumps(
            ["2025-12-31T10:01:00Z", "rev", "no id 한글"]).encode()).hexdigest()[:12]
        box = self.mailbox()
        self.assertEqual(box[:2], [
            {"seq": 1, "id": box[0]["id"], "at": AT, "from": "dev", "text": "done: été",
             "src": "log:aaaa1111", "sent_at": "2025-12-31T10:00:00Z", "via": "migrated"},
            {"seq": 2, "id": box[1]["id"], "at": AT, "from": "rev", "text": "no id 한글",
             "src": "log:" + no_id, "sent_at": "2025-12-31T10:01:00Z", "via": "migrated"}])
        self.assertEqual(box[2]["text"], "new")
        log = self.log()
        self.assertEqual(log[0], {"id": "aaaa1111", "at": "2025-12-31T10:00:00Z", "from": "dev",
                                  "to": "leader", "text": "[from dev] done: été",
                                  "status": "mailed", "mail": 1, "mailed_at": AT})
        self.assertEqual((log[1]["status"], log[1]["mail"]), ("mailed", 2))
        self.assertEqual(log[2]["status"], "pending")
        self.assertEqual(log[3], old[3])
        self.assertEqual([(e["status"], e.get("mail")) for e in log[4:]], [("mailed", 3)])

    def test_one_already_filed_isnt_filed_again(self):
        # A crash after filing, before the log was rewritten.
        self.write_log({"id": "aaaa1111", "at": "2025-12-31T10:00:00Z", "from": "dev",
                        "to": "leader", "text": "[from dev] done", "status": "pending"})
        path = os.path.join(self.state_home, "projects", "demo.mail.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"seq": 4, "id": "x", "at": "2025-12-31T10:00:01Z", "from": "dev",
                                "text": "done", "src": "log:aaaa1111", "via": "migrated"}) + "\n")
            # The same id from someone else, or with another text, is another message.
            f.write(json.dumps({"seq": 5, "id": "y", "from": "rev", "text": "done",
                                "src": "log:aaaa1111"}) + "\n")
        self.send("dev", "hi")
        self.assertEqual([m["seq"] for m in self.mailbox()], [4, 5])
        self.assertEqual((self.log()[0]["status"], self.log()[0]["mail"]), ("mailed", 4))

    def test_without_rex_too(self):
        self.write_log({"id": "aaaa1111", "at": "2025-12-31T10:00:00Z", "from": "dev",
                        "to": "leader", "text": "old", "status": "pending"})
        self.env["REX_BIN"] = self.path("no-rex")
        r = self.report("new")
        self.assertIn("(mailbox #2;", r.out)
        self.assertEqual([m["text"] for m in self.mailbox()], ["old", "new"])


@both_paths
class NotAsRexCrewWritesThemTest(NoticeCase):
    """A notice record, an agent's time or an input marker of another shape
    than rex-crew and Rex write: each of these was a traceback."""

    def fresh_mailbox(self):
        for name in ("demo.mail.jsonl", "demo.mail.json"):
            path = os.path.join(self.state_home, "projects", name)
            if os.path.exists(path):
                os.remove(path)
        self.pane("leader")["pastes"], self.pane("leader")["keys"] = [], []

    def test_a_notice_record_that_isnt_one(self):
        """As if no notice had been typed: the leader is told, and the record
        is written anew."""
        for notice in ("typed", 5, ["x"], True):
            with self.subTest(notice=notice):
                self.fresh_mailbox()
                self.write_json(os.path.join(self.state_home, "projects", "demo.mail.json"),
                                {"upto": 0, "notice": notice})
                r = self.report("one")
                self.assertEqual((r.code, r.err), (0, ""), r)
                self.assertEqual(self.told(), [self.notice_text % (1, "dev")])
                notice = self.mail_state()["notice"]
                self.assertEqual(list(notice),
                                 ["at", "time", "seq", "count", "reads", "seen", "repeats"])
                self.assertEqual([notice[k] for k in ("seq", "count", "reads", "seen", "repeats")],
                                 [1, 1, 0, False, 0])
                # Typed 0.6 s (Claude Code's submit delay) before now.
                self.assertAlmostEqual(notice["time"], self.clock()["wall"] - 0.6, places=6)

    def test_a_mailbox_changed_by_hand(self):
        """Senders that aren't text are one when Python's == says so (1, 1.0
        and true), and the next message counts on from the last number, also
        past 2**63."""
        self.fresh_mailbox()
        with open(os.path.join(self.state_home, "projects", "demo.mail.jsonl"), "w") as f:
            for seq, sender in ((10 ** 19 - 2, 1), (10 ** 19 - 1, 1.0), (10 ** 19, True)):
                f.write(json.dumps({"seq": seq, "id": "x", "at": "2026-01-02T03:04:00Z",
                                    "from": sender, "text": "t"}) + "\n")
        r = self.report("one")
        self.assertEqual((r.code, r.err), (0, ""), r)
        self.assertEqual(self.mailbox()[-1]["seq"], 10 ** 19 + 1)
        self.assertEqual(self.told(), [self.notice_text % (4, "1, dev")])
        self.assertEqual(self.mail_state()["notice"]["seq"], 10 ** 19 + 1)

    def test_counts_and_a_time_of_another_type_read_as_none(self):
        """"reads", "seq" and "repeats" that aren't whole numbers (0 or more)
        and a "time" that isn't a number are 0: the notice is long ago, so it
        is said again, as the first repeat."""
        for notice in ({"time": "x", "reads": "y", "repeats": -9, "seq": [1]},
                       {"time": True, "reads": 1.5, "repeats": "2", "seq": None, "seen": 0},
                       {"time": None, "reads": -1, "repeats": 2.0, "seq": "1"}):
            with self.subTest(notice=notice):
                self.fresh_mailbox()
                self.pane("leader")["status"] = [{"state": "idle"}]   # no time: not seen
                self.write_json(os.path.join(self.state_home, "projects", "demo.mail.json"),
                                {"notice": notice})
                r = self.report("one")
                self.assertEqual((r.code, r.err), (0, ""), r)
                self.assertEqual(len(self.told()), 1)
                self.assertEqual((self.mail_state()["notice"]["repeats"],
                                  self.mail_state()["notice"]["seen"]), (1, False))

    def test_a_time_from_the_agent_that_is_no_time(self):
        self.report("one")
        for at in ("2026-13-45T25:61:61Z", "2026-02-30T00:00:00Z", "0000-01-01T00:00:00Z",
                   "2026-01-02T03:04:60Z", 5, ["x"]):
            with self.subTest(at=at):
                self.pane("leader")["status"] = [{"state": "idle", "updated_at": at}]
                r = self.report("more")
                self.assertEqual((r.code, r.err), (0, ""), r)
                # Nothing says the leader had a turn since: no second notice.
                self.assertEqual(len(self.told()), 1)
                self.assertFalse(self.mail_state()["notice"]["seen"])

    def test_an_input_marker_that_isnt_text(self):
        """No way to tell whether the user is typing: the notice goes in."""
        for marker in (5, ["\u276f"], True, {}):
            with self.subTest(marker=marker):
                self.fresh_mailbox()
                self.edit_crew("demo", lambda c: c.update(
                    agents={"claude": {"input_marker": marker}}))
                self.pane("leader")["vt"] = read_vt("02-text.vt")
                r = self.report("one")
                self.assertEqual((r.code, r.err), (0, ""), r)
                self.assertEqual(len(self.told()), 1)


if __name__ == "__main__":
    unittest.main()
