"""The relay (rust-port.md row 4), against the fake Rex: what one pass does
(`relay --once`: the outbox delivered or filed, rejected or left waiting;
older reports in the log moved to the mailbox; the status snapshot), and
the loop around it: its log lines, a stop request, another relay holding
the lock, the panes gone, a tick that fails. Every message is delivered or
filed once, never lost: a pass that can't deliver leaves the file."""

import fcntl
import json
import os
import re
import shutil
import unittest

from cli import native
from cli.harness import python_runnable, source_build, target
from cli.test_send import AT, SendCase

PID = re.compile(r"^(\S+) relay \d+: ", re.M)


class RelayCase(SendCase):

    def setUp(self):
        super().setUp()
        # The relay is started once the project has state (the Python opens
        # its lock file there without making the folder).
        os.makedirs(os.path.join(self.state_home, "projects"), exist_ok=True)

    def box(self, base=None):
        return os.path.join(base or self.root, ".rex-crew", "outbox", "demo")

    def queue(self, sender, to, text, n=1, box=None, at=AT, raw=None):
        """A message file as write_outbox() leaves it: NAME is the time in
        microseconds and the id."""
        box = box or self.box()
        os.makedirs(box, exist_ok=True)
        mid = "m%03d" % n
        path = os.path.join(box, "%020d-%s.json" % (1767323045000000 + n, mid))
        with open(path, "w", encoding="utf-8") as f:
            if raw is not None:
                f.write(raw)
            else:
                json.dump({"id": mid, "at": at, "from": sender, "to": to, "text": text}, f,
                          ensure_ascii=False)
        return path

    def relay(self, *args, code=0, **kw):
        r = self.run_cli("-p", "demo", "relay", *args, cwd=self.root, **kw)
        self.assertEqual(r.code, code, r)
        return r

    def said(self, r):
        """The relay's log lines, with its pid left out."""
        return PID.sub(r"\1 relay PID: ", r.out).splitlines()

    def entries(self):
        return [{k: e.get(k) for k in ("from", "to", "status", "via", "reason")}
                for e in self.log() or []]


class OutboxTest(RelayCase):

    def test_a_message_for_a_member_is_typed_and_logged(self):
        self.tab()
        path = self.queue("dev", "rev", "  look at this  ")
        r = self.relay("--once")
        self.assertEqual((r.out, r.err), ("", ""))
        self.assertFalse(os.path.exists(path))
        (entry,) = self.log()
        self.assertEqual({k: entry[k] for k in ("id", "at", "from", "to", "via", "status")},
                         {"id": "m001", "at": AT, "from": "dev", "to": "rev", "via": "outbox",
                          "status": "delivered"})
        self.assertTrue(entry["text"].startswith("[from dev] look at this\n"), entry)
        self.assertEqual(self.pane("rev")["pastes"], [entry["text"]])

    def test_a_report_for_the_leader_is_filed_once(self):
        self.tab()
        path = self.queue("dev", "leader", "done with it")
        content = open(path, encoding="utf-8").read()
        self.relay("--once")
        self.assertFalse(os.path.exists(path))
        (mail,) = self.mailbox()
        self.assertEqual({k: mail.get(k) for k in ("seq", "from", "text", "via", "src")},
                         {"seq": 1, "from": "dev", "text": "done with it", "via": "outbox",
                          "src": "outbox:m001"})
        # The same file again (a pass cut short before it was removed): it
        # isn't filed twice.
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        self.relay("--once")
        self.assertEqual(len(self.mailbox()), 1)
        self.assertFalse(os.path.exists(path))

    def test_what_it_turns_down(self):
        self.tab()
        cases = [("dev", "rev", "   ", None, "empty or unreadable message"),
                 (None, None, None, "{not json", "empty or unreadable message"),
                 ("stranger", "dev", "hi", None, "unknown sender 'stranger'"),
                 ("dev", "nobody", "hi", None, "unknown recipient 'nobody'"),
                 ("dev", "sh", "ls", None,
                  "a plain shell pane only takes commands from the leader or the user")]
        paths = [self.queue(s, t, x, n=i + 1, raw=raw) for i, (s, t, x, raw, _) in
                 enumerate(cases)]
        self.relay("--once")
        self.assertEqual([os.path.exists(p) for p in paths], [False] * len(paths))
        self.assertEqual([(e["status"], e["reason"]) for e in self.log()],
                         [("rejected", why) for *_, why in cases])
        self.assertEqual([e["via"] for e in self.log()], ["outbox"] * len(cases))

    def test_a_member_that_cant_take_it_keeps_its_messages(self):
        self.tab()
        self.pane("rev")["status"] = [{"state": "blocked", "msg": "Allow Bash?"}]
        waiting = [self.queue("dev", "rev", "one", n=1), self.queue("dev", "rev", "two", n=2)]
        done = self.queue("rev", "dev", "three", n=3)
        self.relay("--once")
        self.assertEqual([os.path.exists(p) for p in waiting + [done]], [True, True, False])
        self.assertEqual(self.entries(), [{"from": "rev", "to": "dev", "status": "delivered",
                                           "via": "outbox", "reason": None}])
        self.pane("rev")["status"] = [{"state": "idle"}]
        self.relay("--once")
        self.assertEqual([os.path.exists(p) for p in waiting], [False, False])
        self.assertEqual([e["status"] for e in self.log()], ["delivered"] * 3)

    def test_without_a_tab_messages_wait_and_reports_are_filed(self):
        self.fake_rex()  # a Rex without the project's tab
        member = self.queue("dev", "rev", "later", n=1)
        report = self.queue("rev", "leader", "now", n=2)
        self.relay("--once")
        self.assertEqual((os.path.exists(member), os.path.exists(report)), (True, False))
        self.assertEqual([m["text"] for m in self.mailbox()], ["now"])
        self.assertEqual([(e["from"], e["status"], e["mail"]) for e in self.log()],
                         [("rev", "mailed", 1)])

    def test_members_a_recrew_removed(self):
        self.tab()
        self.edit_state("demo", lambda s: s.update(recrew_removed={"old": {"agent": "claude"}}))
        self.queue("old", "leader", "last words", n=1)
        self.queue("old", "dev", "psst", n=2)
        self.queue("dev", "old", "bye", n=3)
        self.relay("--once")
        self.assertEqual([m["from"] for m in self.mailbox()], ["old (removed)"])
        self.assertEqual([(e["status"], e.get("reason")) for e in self.log()], [
            ("mailed", None),
            ("rejected", "old left the crew (re-crew); only its reports to the leader are taken"),
            ("orphaned", "old left the crew (re-crew); not delivered")])

    def test_every_outbox_it_reads(self):
        # The root's own outbox (older versions), and a member's working
        # folder outside the root (a sandbox writes only there).
        away = self.project_dir("away")
        self.edit_crew("demo", lambda c: c["crew"][1].update(cwd=away))
        self.tab()
        old = self.queue("dev", "leader", "from an old version", n=1,
                         box=os.path.join(self.root, ".rex-crew", "outbox"))
        far = self.queue("rev", "leader", "from away", n=2, box=self.box(away))
        self.relay("--once")
        self.assertEqual([m["text"] for m in self.mailbox()],
                         ["from an old version", "from away"])
        self.assertEqual((os.path.exists(old), os.path.exists(far)), (False, False))


class TickTest(RelayCase):

    def test_the_status_snapshot(self):
        self.tab()
        snap = os.path.join(self.state_home, "projects", "demo.status.json")
        self.relay("--once")
        data = self.read_json(snap)
        self.assertEqual(list(data), ["at", "time", "window_id", "outbox", "mail", "members"])
        self.assertEqual([m["name"] for m in data["members"]], ["leader", "dev", "rev", "sh"])

    def test_no_snapshot_without_a_tab(self):
        self.relay("--once")
        self.assertFalse(os.path.exists(
            os.path.join(self.state_home, "projects", "demo.status.json")))

    def test_older_reports_in_the_log_go_to_the_mailbox_first(self):
        self.tab()
        older = {"id": "p1", "at": "2026-01-01T00:00:00Z", "from": "dev", "to": "leader",
                 "text": "from the log", "status": "pending"}
        path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(older) + "\n")
        self.queue("rev", "leader", "from the outbox")
        self.relay("--once")
        self.assertEqual([m["text"] for m in self.mailbox()],
                         ["from the log", "from the outbox"])

    def test_json_that_isnt_a_message(self):
        self.tab()
        os.makedirs(self.box(), exist_ok=True)
        for n, body in enumerate(([1, 2], "text", {"from": "dev", "to": "rev", "text": 5})):
            with open(os.path.join(self.box(), "%020d-x.json" % n), "w") as f:
                json.dump(body, f)
        self.queue("dev", "rev", "and then this", n=9)
        self.relay("--once")
        self.assertEqual([(e["status"], e.get("reason")) for e in self.log()],
                         [("rejected", "empty or unreadable message")] * 3
                         + [("delivered", None)])
        self.assertEqual(os.listdir(self.box()), [])


class RecrewPendingTest(RelayCase):
    """What a re-crew left for later (state "recrew_pending"), applied by the
    relay once each member is idle: restarts, closes, the role note, and
    entries that turned moot."""

    def pending(self, **entries):
        self.edit_state("demo", lambda s: s.update(recrew_pending=entries))

    def left(self):
        return self.state("demo").get("recrew_pending")

    def test_an_idle_member_is_restarted(self):
        self.tab()
        self.pending(dev={"action": "restart", "since": AT, "fresh": False, "cd": None})
        r = self.relay("--once")
        self.assertEqual(self.said(r), ["%s relay PID: re-crew: restarted dev" % AT])
        self.assertIsNone(self.left())
        self.assertEqual(self.pane("dev")["ran"][-1].split()[0], "claude")
        self.assertEqual(self.pane("rev")["ran"][1:], [])

    def test_a_busy_member_waits(self):
        self.tab()
        self.pane("dev")["status"] = [{"state": "working"}]
        entry = {"action": "restart", "since": AT, "fresh": True, "cd": None, "role": True}
        self.pending(dev=entry)
        r = self.relay("--once")
        self.assertEqual((self.said(r), self.left()), ([], {"dev": entry}))
        self.assertEqual(self.pane("dev")["ran"], [])

    def test_the_role_note_follows_a_restart(self):
        self.tab()
        self.edit_crew("demo", lambda c: c["crew"][0].update(role="Reviews the docs"))
        self.pending(dev={"action": "restart", "since": AT, "fresh": False, "cd": None,
                          "role": True})
        self.relay("--once")
        (note,) = self.pane("dev")["pastes"]
        self.assertTrue(note.startswith("[from leader] Your role in the crew changed. It is now: "
                                        "Reviews the docs\n"), note)
        self.assertEqual([(e["from"], e["to"], e["status"]) for e in self.log()],
                         [("leader", "dev", "delivered")])

    def test_a_fresh_restart_needs_no_role_note(self):
        self.tab()
        self.pending(dev={"action": "restart", "since": AT, "fresh": True, "cd": None,
                          "role": True})
        r = self.relay("--once")
        self.assertEqual(self.said(r), ["%s relay PID: re-crew: restarted dev" % AT])
        self.assertEqual(self.pane("dev")["pastes"], [])

    def test_a_removed_member_is_closed_when_idle(self):
        self.tab()
        rex = self.fake_rex()
        old = rex.block(rex.blocks[self.b["dev"]]["window_id"], "old", agent="claude",
                        state="idle", block_id="block:demo-old")
        rex.save()
        self.edit_state("demo", lambda s: s["crew"].update(old={"block_id": old}))
        self.pending(old={"action": "close", "since": AT, "block_id": old})
        r = self.relay("--once")
        self.assertEqual(self.said(r), ["%s relay PID: re-crew: closed old" % AT])
        self.assertNotIn(old, self.fake_rex().blocks)
        self.assertNotIn("old", self.state("demo")["crew"])
        self.assertIsNone(self.left())

    def test_entries_that_turned_moot(self):
        self.tab()
        self.edit_state("demo", lambda s: s["crew"].update(gone={"block_id": "block:nowhere"}))
        self.pending(dev={"action": "close", "since": AT, "block_id": self.b["dev"]},
                     gone={"action": "close", "since": AT, "block_id": "block:nowhere"},
                     ghost={"action": "restart", "since": AT})
        r = self.relay("--once")
        # dev was added back: nothing to close; gone's pane is gone; ghost
        # isn't in the crew.
        self.assertEqual((self.said(r), self.left()), ([], None))
        self.assertIn(self.b["dev"], self.fake_rex().blocks)
        self.assertNotIn("gone", self.state("demo")["crew"])

    def test_pending_work_of_another_shape(self):
        self.tab()
        self.edit_state("demo", lambda s: s.update(recrew_pending=["dev"]))
        self.queue("dev", "rev", "still delivered")
        r = self.relay("--once")
        self.assertEqual((r.code, self.said(r), self.left()), (0, [], None))
        self.assertEqual([e["status"] for e in self.log()], ["delivered"])
        self.pending(dev="restart", rev={"action": "restart", "since": AT})
        r = self.relay("--once")
        self.assertEqual([ln.split(" ", 1)[1] for ln in self.said(r)],
                         ["relay PID: re-crew: restarted rev"])
        self.assertIsNone(self.left())
        self.assertEqual(self.pane("dev")["ran"], [])

    def test_one_members_trouble_stays_its_own(self):
        self.tab()
        self.edit_crew("demo", lambda c: c["crew"][0].update(agent="nosuch"))
        self.pending(dev={"action": "restart", "since": AT, "fresh": False, "cd": None},
                     rev={"action": "restart", "since": AT, "fresh": False, "cd": None})
        r = self.relay("--once")
        # The rest of the pass then fails on dev's agent too, as any command
        # would.
        self.assertEqual([ln.split(" ", 1)[1] for ln in self.said(r)], [
            "relay PID: re-crew: restarted rev",
            "relay PID: error: unknown agent 'nosuch'; define it under \"agents\" in %s"
            % self.home_crew_path("demo")])
        self.assertEqual(list(self.left()), ["dev"])
        self.assertEqual(self.pane("dev")["ran"], [])


class LoopTest(RelayCase):

    def stop_path(self):
        return os.path.join(self.state_home, "projects", "demo.relay.stop")

    def test_a_stop_request(self):
        self.tab()
        os.makedirs(os.path.dirname(self.stop_path()), exist_ok=True)
        open(self.stop_path(), "w").close()
        r = self.relay()
        self.assertEqual(self.said(r), [
            "%s relay PID: started for %s" % (AT, self.root),
            "%s relay PID: stopping: `rex-crew close` asked" % AT])
        self.assertFalse(os.path.exists(self.stop_path()))
        self.assertEqual(self.rex_calls(), [])  # nothing done first

    def test_another_relay_serves_it(self):
        self.tab()
        lock_path = os.path.join(self.state_home, "projects", "demo.relay.lock")
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        with open(lock_path, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            r = self.relay()
            self.assertEqual((r.out, r.err), ("", ""))
            self.assertEqual(self.rex_calls(), [])
            # A single pass runs anyway.
            path = self.queue("dev", "leader", "hello")
            self.relay("--once")
            self.assertFalse(os.path.exists(path))

    def test_the_panes_gone(self):
        self.fake_rex()  # a Rex without the project's tab
        r = self.relay()
        lines = self.said(r)
        self.assertEqual(lines[0], "%s relay PID: started for %s" % (AT, self.root))
        self.assertEqual(lines[1:], ["%s relay PID: the project's panes are gone; stopping"
                                     % lines[-1].split()[0]])
        # Checked every 10 s, six times: about a minute.
        waited = self.clock()["mono"] - 1000.0
        self.assertGreaterEqual(waited, 50)
        self.assertLess(waited, 70)

    def test_a_tick_that_fails(self):
        # Rex answers what isn't JSON: each tick fails, and after six the
        # relay takes the panes for gone.
        rex = self.path("bad-rex")
        with open(rex, "w") as f:
            f.write("#!/bin/sh\necho 'not json'\n")
        os.chmod(rex, 0o755)
        r = self.relay(env={"REX_BIN": rex})
        lines = self.said(r)
        errors = [ln for ln in lines if " relay PID: error: " in ln]
        self.assertEqual(len(errors), 6, lines)
        self.assertTrue(errors[0].endswith(
            ": error: rex api call session.list: the answer isn't JSON: not json"), errors[0])
        self.assertTrue(lines[-1].endswith("the project's panes are gone; stopping"))
        waited = self.clock()["mono"] - 1000.0
        self.assertGreaterEqual(waited, 25)  # five seconds after each
        self.assertLess(waited, 40)


# Both a shell script and a Python file that compiles: `version` fails with
# "boom" (the shell runs it), so a relay watching it keeps running.
BROKEN = '#!/bin/sh\n"exec" "sh" "-c" "echo boom >&2; exit 1"\n'


class CodeWatchTest(RelayCase):
    """A relay sees its rex-crew replaced on disk (an upgrade): once the file
    has settled, it runs the new `version`, then restarts itself with the new
    code, between ticks; new code that doesn't run is logged once and the
    running relay carries on. The relay runs from a private copy of the
    build, which the test replaces."""

    def setUp(self):
        super().setUp()
        if not python_runnable(target()):
            self.skipTest("the build under test is a native binary, not a stub")
        self.staged = native.stage(source_build(), self.path("install"))
        with open(self.staged, encoding="utf-8") as f:
            self.code = f.read()
        self.bump = 0
        self.tab()

    def build(self):
        # The setup's own runs (init) use the build under test.
        return getattr(self, "staged", None) or super().build()

    def replace(self, text):
        """A new file in its place, as an upgrade writes it."""
        tmp = self.staged + ".new"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o755)
        os.replace(tmp, self.staged)

    def lines(self, p):
        return PID.sub(r"\1 relay PID: ", self.background_output(p)).splitlines()

    def stop(self, p):
        open(os.path.join(self.state_home, "projects", "demo.relay.stop"), "w").close()
        p.wait(30)

    def test_new_code_restarts_the_relay(self):
        p = self.start_cli("-p", "demo", "relay", cwd=self.root)
        self.wait_until(lambda: self.lines(p), what="the relay's first line")
        self.replace(self.code + "\n# a new version\n")
        restarted = "rex-crew changed on disk; restarting the relay with the new code"
        self.wait_until(lambda: sum(" started for " in ln for ln in self.lines(p)) == 2,
                        what="the relay to restart")
        self.stop(p)
        said = [ln.split(" ", 1)[1] for ln in self.lines(p)]
        self.assertEqual(said, ["relay PID: started for %s" % self.root,
                                "relay PID: %s" % restarted,
                                "relay PID: started for %s" % self.root,
                                "relay PID: stopping: `rex-crew close` asked"])
        pids = set(re.findall(r" relay (\d+): ", self.background_output(p)))
        self.assertEqual(len(pids), 1)  # the same process, its code replaced

    def test_new_code_that_doesnt_run_is_kept_out(self):
        p = self.start_cli("-p", "demo", "relay", cwd=self.root)
        self.wait_until(lambda: self.lines(p), what="the relay's first line")
        self.replace(BROKEN)
        refused = ("relay PID: new code in %s doesn't load (`version` exited 1: boom); "
                   "keeping the running relay" % os.path.realpath(self.staged))
        self.wait_until(lambda: any(refused in ln for ln in self.lines(p)),
                        what="the relay to turn the new code down")
        # The same file stays turned down: once in the log, however often
        # it is checked (every 5 s).
        clock = self.clock()["mono"]
        self.wait_until(lambda: self.clock()["mono"] > clock + 12, what="two more checks")
        self.replace(self.code + "\n# fixed\n")
        self.wait_until(lambda: sum(" started for " in ln for ln in self.lines(p)) == 2,
                        what="the relay to restart")
        self.stop(p)
        said = [ln.split(" ", 1)[1] for ln in self.lines(p)]
        self.assertEqual(said.count(refused), 1, said)
        self.assertIn("relay PID: rex-crew changed on disk; restarting the relay with the new "
                      "code", said)


    def test_a_new_native_binary(self):
        # `install-native` replaces only libexec/rex-crew-native: a native
        # relay watches it too, and runs it before it restarts on it.
        binary = os.path.join(os.path.dirname(os.path.dirname(self.staged)), "libexec",
                              "rex-crew-native")
        p = self.start_cli("-p", "demo", "relay", cwd=self.root)
        self.wait_until(lambda: self.lines(p), what="the relay's first line")
        tmp = binary + ".new"
        with open(tmp, "w") as f:
            f.write("#!/bin/sh\necho 'dyld: missing symbol' >&2\nexit 134\n")
        os.chmod(tmp, 0o755)
        saved = binary + ".old"
        os.link(binary, saved)
        os.replace(tmp, binary)
        refused = ("relay PID: new code in %s doesn't load (`version` exited 134: dyld: "
                   "missing symbol); keeping the running relay" % binary)
        self.wait_until(lambda: any(refused in ln for ln in self.lines(p)),
                        what="the relay to turn the new binary down")
        shutil.copy2(saved, tmp)  # a new file: a new inode, as install-native writes it
        os.replace(tmp, binary)
        self.wait_until(lambda: sum(" started for " in ln for ln in self.lines(p)) == 2,
                        what="the relay to restart")
        self.stop(p)
        said = [ln.split(" ", 1)[1] for ln in self.lines(p)]
        self.assertEqual(said, ["relay PID: started for %s" % self.root, refused,
                                "relay PID: rex-crew changed on disk; restarting the relay "
                                "with the new code",
                                "relay PID: started for %s" % self.root,
                                "relay PID: stopping: `rex-crew close` asked"])

    def native_binary(self):
        return os.path.join(os.path.dirname(os.path.dirname(self.staged)), "libexec",
                            "rex-crew-native")

    def test_the_native_binary_gone_for_a_while(self):
        # update removes the binary, then builds the new one: the relay waits
        # for it rather than restart into the Python on the way.
        binary = self.native_binary()
        p = self.start_cli("-p", "demo", "relay", cwd=self.root)
        self.wait_until(lambda: self.lines(p), what="the relay's first line")
        saved = binary + ".old"
        os.rename(binary, saved)
        clock = self.clock()["mono"]
        self.wait_until(lambda: self.clock()["mono"] > clock + 12, what="two more checks")
        self.assertEqual(len(self.lines(p)), 1, self.lines(p))
        shutil.copy2(saved, binary)
        self.wait_until(lambda: sum(" started for " in ln for ln in self.lines(p)) == 2,
                        what="the relay to restart")
        self.stop(p)
        said = [ln.split(" ", 1)[1] for ln in self.lines(p)]
        self.assertEqual(said, ["relay PID: started for %s" % self.root,
                                "relay PID: rex-crew changed on disk; restarting the relay "
                                "with the new code",
                                "relay PID: started for %s" % self.root,
                                "relay PID: stopping: `rex-crew close` asked"])

    def test_a_new_stub_without_the_native_binary(self):
        # A failed build leaves a new stub with no binary to run: it can't
        # answer `version`, so the relay keeps running until there is one.
        binary = self.native_binary()
        p = self.start_cli("-p", "demo", "relay", cwd=self.root)
        self.wait_until(lambda: self.lines(p), what="the relay's first line")
        saved = binary + ".old"
        os.rename(binary, saved)
        self.replace(self.code + "\n# a new version\n")
        refused = ("relay PID: new code in %s doesn't load (`version` exited 127: rex-crew: "
                   "no native build at " % os.path.realpath(self.staged))
        self.wait_until(lambda: any(refused in ln for ln in self.lines(p)),
                        what="the relay to turn the new stub down")
        shutil.copy2(saved, binary)
        self.wait_until(lambda: sum(" started for " in ln for ln in self.lines(p)) == 2,
                        what="the relay to restart")
        self.stop(p)
        said = [ln.split(" ", 1)[1] for ln in self.lines(p)]
        self.assertIn("relay PID: rex-crew changed on disk; restarting the relay with the new "
                      "code", said)


    def test_the_stub_becomes_the_binary(self):
        # The first brew upgrade to 0.9.1: the keg's bin/rex-crew, a stub
        # beside libexec/rex-crew-native, becomes the binary itself, and
        # libexec/ is gone. The relay restarts into it.
        binary = self.native_binary()
        p = self.start_cli("-p", "demo", "relay", cwd=self.root)
        self.wait_until(lambda: self.lines(p), what="the relay's first line")
        tmp = self.staged + ".new"
        shutil.copy2(binary, tmp)
        os.replace(tmp, self.staged)
        os.remove(binary)
        self.wait_until(lambda: sum(" started for " in ln for ln in self.lines(p)) == 2,
                        what="the relay to restart")
        self.stop(p)
        said = [ln.split(" ", 1)[1] for ln in self.lines(p)]
        self.assertEqual(said, ["relay PID: started for %s" % self.root,
                                "relay PID: rex-crew changed on disk; restarting the relay "
                                "with the new code",
                                "relay PID: started for %s" % self.root,
                                "relay PID: stopping: `rex-crew close` asked"])
        pids = set(re.findall(r" relay (\d+): ", self.background_output(p)))
        self.assertEqual(len(pids), 1)  # the same process, now the binary

class FailedModelTest(RelayCase):
    """A model the agent couldn't start with: Claude Code and Codex don't
    exit, they fail the first turn and wait in the state "error" (the texts
    of tests/fixtures/vt/41 and 43, from real agents). The relay marks it,
    restarts the member once without it, as its failed start was (resumed,
    or a new session), and tells the leader; never the leader itself."""

    MSG = ("There's an issue with the selected model (claude-bogus-9). It may not exist or "
           "you may not have access to it. Run /model to pick a different model.")

    def setUp(self):
        super().setUp()
        self.tab()
        self.edit_crew("demo", lambda c: c["crew"][0].update(model="claude-bogus-9"))
        self.slot("dev", launched={"effort": None, "model": "claude-bogus-9"},
                  started_fresh=False, session="S1")

    def slot(self, name, **fields):
        def change(st):
            (st["leader"] if name == "leader" else st["crew"][name]).update(fields)
        self.edit_state("demo", change)

    def dev(self):
        return self.state("demo")["crew"]["dev"]

    def told(self):
        return [m for m in self.mailbox() or [] if m.get("from") == "rex-crew"]

    def test_a_resumed_start_is_resumed_without_it(self):
        self.pane("dev")["status"] = [{"state": "error", "msg": self.MSG}]
        r = self.relay("--once")
        ran = self.pane("dev")["ran"][-1]
        self.assertTrue(ran.startswith("claude --resume S1 "), ran)
        self.assertNotIn("--model", ran)
        self.assertEqual(self.dev()["model_failed"]["model"], "claude-bogus-9")
        self.assertIsNone(self.dev()["launched"]["model"])
        (note,) = self.told()
        self.assertTrue(note["text"].startswith(
            "dev's agent couldn't use model claude-bogus-9 (\"issue with the selected model\"). "
            "rex-crew restarted it without it, on the agent's own default, its session resumed: "
            "claude --resume S1 "), note["text"])
        self.assertIn("set model MODEL --for dev", note["text"])
        self.assertIn("model failed: dev's agent couldn't use model claude-bogus-9",
                      "\n".join(self.said(r)))
        # Once: a status still saying "error" doesn't restart it again.
        count = len(self.pane("dev")["ran"])
        self.relay("--once")
        self.assertEqual((len(self.pane("dev")["ran"]), len(self.told())), (count, 1))
        status = self.run_cli("-p", "demo", "status", cwd=self.root).out
        self.assertIn("[model failed: claude-bogus-9]", status)
        # Left out on purpose: not "until restart", so restart --stale leaves it.
        self.assertNotIn("until restart", status)
        stale = self.run_cli("-p", "demo", "restart", "--stale", "--dry-run", cwd=self.root).out
        self.assertNotIn("dev:", stale)

    def test_a_fresh_start_starts_fresh(self):
        self.slot("dev", started_fresh=True)
        self.pane("dev")["status"] = [{"state": "error", "msg": self.MSG}]
        self.relay("--once")
        ran = self.pane("dev")["ran"][-1]
        self.assertNotIn("--resume", ran)
        self.assertNotIn("--model", ran)
        self.assertIn("brief dev", ran)  # its first prompt again
        self.assertIn("a new session", self.told()[0]["text"])

    def test_codex_says_it_on_its_screen(self):
        self.edit_crew("demo", lambda c: c["crew"][1].update(model="gpt-bogus"))
        self.slot("rev", launched={"effort": None, "model": "gpt-bogus"}, started_fresh=False)
        here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "fixtures", "vt", "43-codex-model-error.vt")
        with open(here) as f:
            self.pane("rev")["vt"] = f.read()
        self.pane("rev")["status"] = [{"state": "error", "msg": ""}]
        self.relay("--once")
        self.assertNotIn("-m gpt-bogus", self.pane("rev")["ran"][-1])
        self.assertTrue(self.told()[0]["text"].startswith(
            "rev's agent couldn't use model gpt-bogus (on its screen)."), self.told())

    def test_other_errors_and_the_leader_are_left_alone(self):
        self.pane("dev")["status"] = [{"state": "error", "msg": "API Error: 529 overloaded"}]
        self.slot("leader", launched={"effort": None, "model": "claude-bogus-9"})
        self.pane("leader")["status"] = [{"state": "error", "msg": self.MSG}]
        self.relay("--once")
        self.assertEqual((self.pane("dev")["ran"], self.pane("leader")["ran"]), ([], []))
        self.assertNotIn("model_failed", self.dev())
        self.assertEqual(self.told(), [])

    def test_a_changed_setting_clears_the_mark(self):
        self.slot("dev", model_failed={"model": "claude-bogus-9", "at": AT})
        restart = ["-p", "demo", "restart", "dev", "--force"]
        self.run_cli(*restart, cwd=self.root)
        self.assertNotIn("--model", self.pane("dev")["ran"][-1])  # still left out
        self.assertIn("model_failed", self.dev())
        # The same model set again: tried once more.
        self.run_cli("-p", "demo", "set", "model", "claude-bogus-9", "--for", "dev", "--force",
                     cwd=self.root)
        self.assertNotIn("model_failed", self.dev())
        self.run_cli(*restart, cwd=self.root)
        self.assertIn("--model claude-bogus-9", self.pane("dev")["ran"][-1])
        self.slot("dev", model_failed={"model": "claude-bogus-9", "at": AT})
        self.run_cli("-p", "demo", "set", "model", "opus", "--for", "dev", cwd=self.root)
        self.run_cli(*restart, cwd=self.root)
        self.assertIn("--model opus", self.pane("dev")["ran"][-1])
        self.assertNotIn("model_failed", self.dev())
        self.assertEqual(self.dev()["launched"]["model"], "opus")


if __name__ == "__main__":
    unittest.main()
