"""`send` and `report` against the fake Rex: what is pasted into which pane,
what the message log, the leader's mailbox and the outbox hold afterwards,
and what a message that can't be delivered yet says. One virtual clock and
seeded ids, so every file is compared whole."""

import json
import os
import shlex
import stat
import subprocess
import unittest

from cli.harness import CliCase, Result, both_paths, target

AT = "2026-01-02T03:04:05Z"


class SendCase(CliCase):
    CREW = ("dev:claude", "rev:codex", "sh:shell")

    def setUp(self):
        super().setUp()
        self.virtual_clock()
        self.seeded_ids()
        self.root = self.init_crew("demo", self.CREW)
        # How a message tells its reader to answer: this build (it isn't on
        # PATH here) and the crew's folder.
        self.cli_name = "%s -p %s" % (shlex.quote(target()), shlex.quote(
            os.path.dirname(self.home_crew_path("demo"))))

    def tab(self, **kw):
        self.b = self.crew_tab("demo", **kw)
        return self.b

    def pane(self, member):
        return self.fake_rex().blocks[self.b[member]]

    def send(self, *args, sender="leader", **kw):
        return self.run_cli("-p", "demo", "send", "--from", sender, *args, **kw)

    def report(self, *args, sender="dev", **kw):
        return self.run_cli("-p", "demo", "report", "--from", sender, *args, **kw)

    def lines(self, name):
        path = os.path.join(self.state_home, "projects", name)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def log(self):
        return self.lines("demo.log.jsonl")

    def mailbox(self):
        return self.lines("demo.mail.jsonl")

    def queued(self, box=None):
        """The outbox's files as (name, content), oldest first; every name."""
        box = box or os.path.join(self.root, ".rex-crew", "outbox", "demo")
        if not os.path.isdir(box):
            return None
        return [(n, self.read_json(box, n) if n.endswith(".json") else None)
                for n in sorted(os.listdir(box))]

    def hint_from_leader(self, to):
        return '\n(When done or blocked, run: %s report --from %s "<summary>")' % (
            self.cli_name, to)

    def hint_from(self, sender, to):
        return '\n(Reply with: %s send --from %s %s "<message>")' % (self.cli_name, to, sender)


@both_paths
class SendToMembersTest(SendCase):

    def test_pasted_then_entered_and_logged(self):
        self.tab()
        r = self.send("dev", "look", "at  the tests ")
        self.assertEqual((r.code, r.out, r.err), (0, "delivered to dev\n", ""))
        body = "[from leader] look at  the tests" + self.hint_from_leader("dev")
        self.assertEqual(self.pane("dev")["pastes"], [body])
        self.assertEqual(self.pane("dev")["keys"], ["enter"])
        self.assertEqual(self.pane("dev")["typed"], [])
        self.assertEqual(self.log(), [
            {"id": self.seeded_id("test", 1, 4), "at": AT, "from": "leader", "to": "dev",
             "text": body, "status": "delivered"}])
        self.assertEqual(list(self.log()[0]), ["id", "at", "from", "to", "text", "status"])
        self.assertIsNone(self.mailbox())
        self.assertIsNone(self.queued())
        self.assertEqual(self.pane("rev")["pastes"], [])

    def test_the_hint_names_who_to_answer(self):
        self.tab()
        self.send("dev", "from the user", sender="user")
        self.send("dev", "from a member", sender="rev")
        self.send("rev", "from someone unknown", sender="nobody")
        self.assertEqual(self.pane("dev")["pastes"], [
            "[from user] from the user" + self.hint_from_leader("dev"),
            "[from rev] from a member" + self.hint_from("rev", "dev")])
        self.assertEqual(self.pane("rev")["pastes"], [
            "[from nobody] from someone unknown" + self.hint_from("nobody", "rev")])

    def test_the_sender_is_this_pane_by_default(self):
        self.tab()
        r = self.run_cli("-p", "demo", "send", "dev", "hi", env={"REX_BLOCK": self.b["rev"]})
        self.assertEqual((r.code, r.out), (0, "delivered to dev\n"), r)
        self.assertEqual(self.pane("dev")["pastes"],
                         ["[from rev] hi" + self.hint_from("rev", "dev")])

    def test_a_plain_shell_pane_runs_the_text(self):
        self.tab()
        r = self.send("sh", " make", "test ")
        self.assertEqual((r.code, r.out), (0, "delivered to sh\n"), r)
        # Typed and entered, not pasted, with no "[from ...]" and no hint.
        pane = self.pane("sh")
        self.assertEqual((pane["typed"], pane["pastes"], pane["keys"]),
                         (["make test"], [], ["enter"]))
        self.assertEqual(self.log()[0]["text"], "make test")

    def test_all_is_every_agent_but_the_sender(self):
        self.tab()
        r = self.send("all", "stand-up", sender="dev")
        self.assertEqual((r.code, r.out), (0, "delivered to rev\n"), r)
        r = self.send("all", "stand-up")
        self.assertEqual((r.code, r.out), (0, "delivered to dev\ndelivered to rev\n"), r)
        self.assertEqual(self.pane("sh")["ran"], [])
        self.assertEqual([e["to"] for e in self.log()], ["rev", "dev", "rev"])

    def test_a_comma_list(self):
        self.tab()
        r = self.send("rev,,dev,rev", "two of you")
        self.assertEqual((r.code, r.out),
                         (0, "delivered to rev\ndelivered to dev\ndelivered to rev\n"), r)
        self.assertEqual(len(self.pane("rev")["pastes"]), 2)
        self.assertEqual(len(self.pane("dev")["pastes"]), 1)

    def test_nobody_to_send_to(self):
        self.tab()
        before = self.snapshot()
        for to in ("", ",", ",,"):
            with self.subTest(to=to):
                r = self.send(to, "hi", sender="dev")
                self.assertEqual((r.code, r.out, r.err), (0, "", ""), r)
        # Nothing but the relay it makes sure of (its log is opened to start it).
        self.assertEqual(self.changes(before), {
            "added": ["state/projects/demo.relay.log"], "removed": [], "changed": []})
        crew = os.path.dirname(self.home_crew_path("demo"))
        self.assertEqual([d["argv"] for d in self.detached()], [["-p", crew, "relay"]] * 3)

    def test_someone_who_isnt_in_the_crew(self):
        self.tab()
        before = self.snapshot()
        r = self.send("dev,ghost", "hi")
        self.assertEqual((r.code, r.out), (1, ""), r)
        self.assertEqual(r.err, "rex-crew: no crew member named 'ghost' (crew: dev, rev, sh)\n")
        self.assertUnchanged(before)
        self.assertEqual(self.pane("dev")["pastes"], [])

    def test_an_empty_message(self):
        self.tab()
        before = self.snapshot()
        for args, stdin in ((["dev", " ", "\t"], ""), (["dev"], ""), (["dev"], " \n\n")):
            with self.subTest(args=args, stdin=stdin):
                r = self.send(*args, stdin=stdin)
                self.assertEqual((r.code, r.out, r.err), (1, "", "rex-crew: empty message\n"), r)
        self.assertUnchanged(before)

    def test_the_message_from_stdin(self):
        self.tab()
        r = self.send("dev", stdin="\n first line\r\nsecond\rthird \n\n")
        self.assertEqual((r.code, r.out), (0, "delivered to dev\n"), r)
        self.assertEqual(self.pane("dev")["pastes"], [
            "[from leader] first line\nsecond\nthird" + self.hint_from_leader("dev")])


@both_paths
class NotDeliveredYetTest(SendCase):
    RETRY = "the project's relay retries it every few seconds (`rex-crew log --pending`)\n"

    def pending(self, reason, *args, **kw):
        r = self.send("dev", "hi", *args, **kw)
        self.assertEqual((r.code, r.err), (3, ""), r)
        self.assertEqual(r.out, "not delivered to dev yet: %s\n%s" % (reason, self.RETRY))
        entry = self.log()[-1]
        self.assertEqual((entry["status"], entry["reason"]), ("pending", reason))
        self.assertEqual(list(entry), ["id", "at", "from", "to", "text", "status", "reason"])
        self.assertEqual(self.pane("dev")["pastes"], [])
        return entry

    def test_no_pane(self):
        self.tab()
        del self.fake_rex().blocks[self.b["dev"]]
        r = self.send("dev", "hi")
        self.assertEqual(r.code, 3, r)
        self.assertEqual(r.out, "not delivered to dev yet: pane is not open (run `rex-crew open`)\n"
                         + self.RETRY)
        self.assertEqual(self.log()[-1]["status"], "pending")

    def test_a_shell_where_the_agent_was(self):
        self.tab(running=False)
        self.pending("agent is not running in the pane (run `rex-crew open` or "
                     "`rex-crew restart dev`)")
        self.assertEqual(self.pane("dev")["ran"], [])

    def test_an_agent_waiting_on_the_user(self):
        self.tab()
        self.pane("dev")["status"] = [{"state": "blocked", "msg": "Allow Bash?"}]
        self.pending("agent is waiting on the user (Allow Bash?)")
        self.pane("dev")["status"] = [{"state": "blocked"}]
        self.pending("agent is waiting on the user (blocked)")

    def test_force_sends_to_a_waiting_agent(self):
        self.tab()
        self.pane("dev")["status"] = [{"state": "blocked", "msg": "Allow Bash?"}]
        r = self.send("dev", "--force", "hi")
        self.assertEqual((r.code, r.out), (0, "delivered to dev\n"), r)
        self.assertEqual(len(self.pane("dev")["pastes"]), 1)

    def test_an_agent_that_must_report_a_state_first(self):
        self.tab()
        self.pane("rev")["status"] = []   # codex: status_required
        self.pane("dev")["status"] = []   # claude: sent to anyway
        r = self.send("rev,dev", "hi")
        self.assertEqual(r.code, 3, r)
        self.assertEqual(r.out, "not delivered to rev yet: agent isn't ready yet (it may be asking "
                         "you something in its pane)\ndelivered to dev\n" + self.RETRY)
        self.assertEqual(self.pane("rev")["pastes"], [])
        r = self.send("rev", "--force", "hi again")
        self.assertEqual((r.code, r.out), (0, "delivered to rev\n"), r)

    def test_older_ones_go_first_once_the_agent_takes_them(self):
        self.tab()
        self.pane("dev")["status"] = [{"state": "blocked", "msg": "?"}]
        self.send("dev", "one")
        self.send("dev", "two")
        self.send("rev", "for rev")
        self.assertEqual(self.pane("dev")["pastes"], [])
        self.pane("dev")["status"] = [{"state": "idle"}]
        r = self.send("dev", "three")
        self.assertEqual((r.code, r.out), (0, "delivered to dev\n"), r)
        self.assertEqual([p.split("\n")[0] for p in self.pane("dev")["pastes"]],
                         ["[from leader] one", "[from leader] two", "[from leader] three"])
        log = self.log()
        self.assertEqual([(e["to"], e["status"]) for e in log],
                         [("dev", "delivered"), ("dev", "delivered"), ("rev", "delivered"),
                          ("dev", "delivered")])
        # Each paste is followed by the agent's submit delay (0.6 s) before
        # enter: four of them so far, on the tests' clock.
        self.assertEqual([e.get("delivered_at") for e in log],
                         ["2026-01-02T03:04:06Z", "2026-01-02T03:04:06Z", None, None])
        self.assertAlmostEqual(self.clock()["wall"], 1767323045.0 + 4 * 0.6, places=3)
        self.assertEqual(log[0]["reason"], "agent is waiting on the user (?)")  # kept
        self.assertNotIn("delivered_at", log[3])

    def test_a_stuck_one_holds_the_next_for_the_same_agent_only(self):
        self.tab()
        for name in ("dev", "rev"):
            self.pane(name)["status"] = [{"state": "blocked", "msg": "?"}]
        self.send("dev", "one")
        self.send("rev", "for rev")
        self.send("dev", "two")
        self.pane("rev")["status"] = [{"state": "idle"}]
        calls = len(self.rex_calls())
        r = self.send("sh", "true")
        self.assertEqual((r.code, r.out), (0, "delivered to sh\n"), r)
        self.assertEqual([(e["to"], e["status"]) for e in self.log()],
                         [("dev", "pending"), ("rev", "delivered"), ("dev", "pending"),
                          ("sh", "delivered")])
        self.assertEqual(self.pane("dev")["pastes"], [])
        # dev's state was asked for once: its second message waits behind the first.
        asked = [c["argv"] for c in self.rex_calls()[calls:]
                 if "program_status" in " ".join(c["argv"]) and self.b["dev"] in c["argv"]]
        self.assertEqual(len(asked), 1, asked)


@both_paths
class ReportTest(SendCase):

    def test_filed_in_the_mailbox_and_the_leader_is_told(self):
        self.tab()
        r = self.report("done:", "all green ")
        self.assertEqual((r.code, r.err), (0, ""), r)
        self.assertEqual(r.out, "delivered to leader (mailbox #1; the leader reads it when its "
                         "turn is over)\n")
        box = self.mailbox()
        self.assertEqual(box, [{"seq": 1, "id": self.seeded_id("test", 2, 4), "at": AT,
                                "from": "dev", "text": "done: all green",
                                "src": "send:" + self.seeded_id("test", 1, 16)}])
        self.assertEqual(list(box[0]), ["seq", "id", "at", "from", "text", "src"])
        self.assertEqual(self.log(), [{"id": box[0]["id"], "at": AT, "from": "dev",
                                       "to": "leader", "text": "done: all green",
                                       "status": "mailed", "mail": 1}])
        self.assertEqual(self.pane("leader")["pastes"],
                         ["[mail] 1 new from dev: run `%s mail next`" % self.cli_name])
        self.assertEqual(self.pane("leader")["keys"], ["enter"])
        path = os.path.join(self.state_home, "projects", "demo.mail.jsonl")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, "rb") as f:
            self.assertTrue(f.read().endswith(b"\"}\n"))

    def test_send_leader_is_a_report(self):
        self.tab()
        r = self.send("leader,dev", "to both", sender="rev")
        self.assertEqual(r.code, 0, r)
        self.assertEqual(r.out, "delivered to leader (mailbox #1; the leader reads it when its "
                         "turn is over)\ndelivered to dev\n")
        self.assertEqual([m["text"] for m in self.mailbox()], ["to both"])
        self.assertEqual([(e["to"], e["status"]) for e in self.log()],
                         [("leader", "mailed"), ("dev", "delivered")])

    def test_numbers_go_on_from_the_last_line_that_is_a_message(self):
        self.tab()
        path = os.path.join(self.state_home, "projects", "demo.mail.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b'{"seq": 7, "id": "a", "from": "rev", "text": "old"}\n'
                    b'{"seq": true}\nnot json\n{"seq": 9, "from": "rev", "text": "cut sho')
        r = self.report("next")
        self.assertIn("(mailbox #8;", r.out)
        with open(path, "rb") as f:
            lines = f.read().split(b"\n")
        # A line of its own, after the one a crash cut short.
        self.assertEqual(lines[3], b'{"seq": 9, "from": "rev", "text": "cut sho')
        self.assertEqual(json.loads(lines[4])["seq"], 8)
        self.assertEqual(lines[5:], [b""])

    def test_a_busy_leader_isnt_told(self):
        self.tab()
        for st in ({"state": "working"}, {"state": "blocked", "msg": "?"}, {"state": "failed"}):
            self.pane("leader")["status"] = [st]
            r = self.report("done")
            self.assertEqual(r.code, 0, r)
        self.assertEqual(self.pane("leader")["pastes"], [])
        self.assertEqual(len(self.mailbox()), 3)

    def test_one_notice_for_what_came_since(self):
        self.tab()
        self.report("one")
        self.report("two", sender="rev")
        self.report("three")
        # The leader hasn't had a turn since the first notice: no second one yet.
        self.assertEqual(self.pane("leader")["pastes"],
                         ["[mail] 1 new from dev: run `%s mail next`" % self.cli_name])
        notice = self.read_json(self.state_home, "projects", "demo.mail.json")["notice"]
        self.assertEqual(notice, {"at": AT, "time": 1767323045.0, "seq": 1, "count": 1,
                                  "reads": 0, "seen": False, "repeats": 0})

    def test_no_rex_still_files_it(self):
        r = self.report("done")   # no fake rex: REX_BIN leads nowhere
        self.assertEqual((r.code, r.err), (0, ""), r)
        self.assertEqual(r.out, "delivered to leader (mailbox #1; the leader reads it when its "
                         "turn is over)\n")
        self.assertEqual([m["text"] for m in self.mailbox()], ["done"])
        self.assertIsNone(self.queued())


@both_paths
class OutboxTest(SendCase):
    """With no Rex to reach (an agent's sandbox), a message waits as a file in
    the project for the relay."""

    def test_one_file_per_recipient(self):
        r = self.send("dev,rev", " hi ", "there ", sender="sh")
        box = os.path.join(self.root, ".rex-crew", "outbox", "demo")
        why = "Rex is out of reach from here; the project's relay delivers it from " + box
        self.assertEqual((r.code, r.err), (0, ""), r)
        self.assertEqual(r.out, "queued for dev: %s\nqueued for rev: %s\n" % (why, why))
        ids = [self.seeded_id("test", n, 4) for n in (1, 2)]
        stamp = "%020d" % 1767323045000000
        self.assertEqual(self.queued(), [
            ("%s-%s.json" % (stamp, ids[0]),
             {"id": ids[0], "at": AT, "from": "sh", "to": "dev", "text": "hi  there"}),
            ("%s-%s.json" % (stamp, ids[1]),
             {"id": ids[1], "at": AT, "from": "sh", "to": "rev", "text": "hi  there"})])
        with open(os.path.join(box, self.queued()[0][0]), "rb") as f:
            self.assertEqual(f.read(), ('{"id": "%s", "at": "%s", "from": "sh", "to": "dev", '
                                        '"text": "hi  there"}' % (ids[0], AT)).encode())
        self.assertIsNone(self.log())

    def test_the_folder_is_kept_out_of_git(self):
        self.send("dev", "hi")
        ignore = os.path.join(self.root, ".rex-crew", ".gitignore")
        with open(ignore) as f:
            self.assertEqual(f.read(), "# rex-crew's message outbox; nothing here belongs "
                             "in git\n*\n")
        with open(ignore, "w") as f:
            f.write("mine\n")
        self.send("dev", "again")
        with open(ignore) as f:
            self.assertEqual(f.read(), "mine\n")

    def test_an_outbox_that_cant_be_written(self):
        os.chmod(self.root, 0o555)
        self.addCleanup(os.chmod, self.root, 0o755)
        r = self.send("dev", "hi")
        self.assertEqual((r.code, r.out), (1, ""), r)
        self.assertEqual(r.err.count("\n"), 1, r)
        self.assertIn("rex-crew: Rex is out of reach (", r.err)
        self.assertIn(") and %s is not writable (" % os.path.join(
            self.root, ".rex-crew", "outbox", "demo"), r.err)

    def test_a_mailbox_that_cant_be_written_sends_the_report_to_the_outbox(self):
        self.report("first")
        projects = os.path.join(self.state_home, "projects")
        os.chmod(os.path.join(projects, "demo.mail.jsonl"), 0o400)
        os.chmod(projects, 0o555)
        self.addCleanup(os.chmod, projects, 0o755)
        r = self.report("second")
        self.assertEqual(r.code, 0, r)
        self.assertIn("queued for leader: ", r.out)
        self.assertEqual([m["text"] for m in self.mailbox()], ["first"])
        self.assertEqual([(m["from"], m["to"], m["text"]) for _, m in self.queued()],
                         [("dev", "leader", "second")])


@both_paths
class NotUtf8Test(SendCase):
    """A message or a sender with bytes that aren't UTF-8 is refused in one
    line, before anything is written (this was a traceback, with a
    half-written file left in the outbox)."""

    BAD = os.fsdecode(b"caf\xe9 \xff")

    def refused(self, r, what):
        self.assertEqual((r.code, r.out, r.err),
                         (1, "", "rex-crew: %s isn't valid UTF-8\n" % what), r)

    def test_with_no_rex(self):
        before = self.snapshot()
        self.refused(self.send("dev", "hi", self.BAD), "the message")
        self.refused(self.report("done", self.BAD), "the message")
        self.refused(self.send("dev", "hi", sender=self.BAD), "--from")
        self.refused(self.report("hi", sender=self.BAD), "--from")
        self.assertUnchanged(before)
        self.assertIsNone(self.queued())

    def test_with_rex(self):
        self.tab()
        before = self.snapshot()
        self.refused(self.send("dev,leader", self.BAD), "the message")
        self.refused(self.report(self.BAD), "the message")
        self.assertUnchanged(before)
        self.assertEqual(self.pane("dev")["pastes"], [])

    def test_from_stdin(self):
        before = self.snapshot()
        for cmd in (["send", "--from", "leader", "dev"], ["report", "--from", "dev"]):
            r = self.run_bytes(["-p", "demo"] + cmd, b"caf\xe9 \xff\n")
            self.refused(r, "the message")
        self.assertUnchanged(before)

    def test_a_recipient(self):
        r = self.send("dev," + self.BAD, "hi")
        self.assertEqual((r.code, r.out), (1, ""), r)
        self.assertEqual(r.err, "rex-crew: no crew member named 'caf\\udce9 \\udcff' "
                         "(crew: dev, rev, sh)\n")

    def run_bytes(self, args, data):
        """run_cli with stdin as bytes (run_cli's is text)."""
        argv = self.argv(args)
        p = subprocess.run(argv, input=data, capture_output=True, cwd=self.work,
                           env=dict(self.base_env(), **self.env), timeout=60)
        return Result(argv, p.returncode, p.stdout.decode(), p.stderr.decode())


if __name__ == "__main__":
    unittest.main()
