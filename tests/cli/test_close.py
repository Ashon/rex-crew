"""`rex-crew close`: a quiet project's tab closes, its sessions stay recorded,
and `open` brings it back resumed. Against the fake Rex."""

import json
import os
import subprocess
import sys
import unittest

from cli.harness import both_paths
from cli.test_write_commands import FakeTabCase


class CloseCase(FakeTabCase):

    def tab(self, name="demo", crew=("dev:claude", "rev:codex"), **kw):
        """A running tab for a new crew, every agent's session known (claude's
        from Rex's resume records, codex's from the state). {member: block}."""
        self.init_crew(name, crew)
        blocks = self.crew_tab(name, **kw)
        rex = self.fake_rex()
        st = self.state(name)
        for member, b in blocks.items():
            agent = rex.blocks[b].get("process") and \
                rex.blocks[b]["process"]["foreground"]["argv0"]
            sess = "%s-%s-session" % (name, member)
            if agent == "claude":
                rex.blocks[b]["resume"] = [{"chosen": True,
                                            "command": ["claude", "--resume", sess]}]
            elif agent == "codex":
                st["crew"][member]["session"] = sess
        self.write_state(name, st)
        return blocks

    def window_of(self, blocks):
        return self.fake_rex().blocks[blocks["leader"]]["window_id"]

    def closed_windows(self):
        self.fake_rex().load()
        return self.fake_rex().get("closed_windows") or []

    def busy(self, blocks, member, state="working", msg=None):
        rex = self.fake_rex()
        rex.blocks[blocks[member]]["status"] = [{"state": state, "msg": msg, "app": "x",
                                                 "updated_at": "2026-01-02T03:04:05Z"}]


@both_paths
class CloseTest(CloseCase):

    def test_a_quiet_project_closes_and_keeps_its_sessions(self):
        blocks = self.tab()
        wid = self.window_of(blocks)
        r = self.ok("close", "demo")
        self.assertEqual(r.out, "closed demo; `rex-crew open demo` brings it back\n")
        self.assertEqual(r.err, "")
        self.assertEqual(self.closed_windows(), [wid])
        self.assertEqual(self.fake_rex().windows, {})
        st = self.state("demo")
        self.assertEqual(st["leader"]["session"], "demo-leader-session")
        self.assertEqual(st["crew"]["dev"]["session"], "demo-dev-session")
        self.assertEqual(st["crew"]["rev"]["session"], "demo-rev-session")
        self.assertIn("closed_at", st)
        # The overview shows it closed; closing again only says so.
        row = [x for x in self.ok("overview", "--json").json() if x["name"] == "demo"][0]
        self.assertEqual((row["group"], row["text"]), ("closed", "closed"))
        self.assertEqual(self.ok("close", "demo").out, "demo has no open tab\n")

    def test_a_busy_project_is_refused_with_a_line_per_reason(self):
        blocks = self.tab()
        self.busy(blocks, "dev", msg="running tests")
        self.busy(blocks, "leader", state="blocked")
        r = self.fails("close", "demo")
        self.assertEqual(r.out, "")
        self.assertEqual(r.err.splitlines(), [
            "rex-crew: not closing demo: it isn't quiet (`rex-crew close --force demo` "
            "closes it anyway)",
            "  leader: blocked",
            "  dev: working (running tests)"])
        self.assertEqual(self.closed_windows(), [])
        self.assertNotIn("closed_at", self.state("demo"))

    def test_force_closes_a_busy_project(self):
        blocks = self.tab()
        wid = self.window_of(blocks)
        self.busy(blocks, "dev")
        self.ok("close", "--force", "demo")
        self.assertEqual(self.closed_windows(), [wid])

    def test_unread_mail_and_unknown_sessions_refuse(self):
        blocks = self.tab()
        wid = self.window_of(blocks)
        self.ok("-p", "demo", "report", "--from", "dev", "done: x")
        st = self.state("demo")
        st["crew"]["rev"].pop("session")
        self.write_state("demo", st)
        r = self.fails("close", "demo")
        self.assertEqual(r.err.splitlines()[1:], [
            "  rev: no session id recorded yet, so it would start fresh",
            "  leader: 1 unread mail (`rex-crew mail`)"])
        self.ok("-p", "demo", "mail", "next")  # the leader reads it
        st["crew"]["rev"]["session"] = "found-later"
        self.write_state("demo", st)
        self.ok("close", "demo")
        self.assertEqual(self.closed_windows(), [wid])

    def test_dry_run_closes_nothing(self):
        blocks = self.tab()
        self.assertEqual(self.ok("close", "--dry-run", "demo").out, "would close demo\n")
        self.busy(blocks, "rev")
        r = self.fails("close", "--dry-run", "demo")
        self.assertIn("  rev: working", r.err.splitlines())
        self.assertEqual(self.closed_windows(), [])
        self.assertIn(self.window_of(blocks), self.fake_rex().windows)

    def test_reopen_resumes_every_session(self):
        self.tab()
        self.ok("close", "demo")
        r = self.ok("open", "demo", "--no-focus")
        self.assertTrue(r.out.startswith("project demo: opened new tab "), r.out)
        self.assertEqual(self.launched("leader")[:3], ["claude", "--resume",
                                                       "demo-leader-session"])
        self.assertEqual(self.launched("dev")[:3], ["claude", "--resume", "demo-dev-session"])
        self.assertEqual(self.launched("rev")[:3], ["codex", "resume", "demo-rev-session"])
        self.assertEqual([d["argv"][-1] for d in self.detached()], ["relay"])  # back on


class CloseIdleTest(CloseCase):

    def test_idle_closes_the_quiet_ones_and_says_why_not_the_others(self):
        quiet = self.tab("demo")
        busy = self.tab("web", ("api:claude",))
        quiet_wid = self.window_of(quiet)
        self.init_crew("off", ("x:claude",))  # no tab: not mentioned
        self.busy(busy, "api", msg="deploying")
        self.ok("-p", "web", "report", "--from", "api", "hello")
        r = self.ok("close", "--idle")
        self.assertEqual(r.out.splitlines(), [
            "closed demo; `rex-crew open demo` brings it back",
            "skipped web: api: working (deploying); leader: 1 unread mail (`rex-crew mail`)"])
        self.assertEqual(self.closed_windows(), [quiet_wid])
        self.assertIn(self.window_of(busy), self.fake_rex().windows)
        self.assertNotIn(quiet["leader"], self.fake_rex().blocks)
        self.assertEqual(self.ok("close", "--idle").out, "skipped web: api: working (deploying); "
                         "leader: 1 unread mail (`rex-crew mail`)\n")

    def test_idle_dry_run_and_json(self):
        self.tab("demo")
        r = self.ok("close", "--idle", "--dry-run")
        self.assertEqual(r.out, "would close demo\n")
        res = self.ok("close", "--idle", "--dry-run", "--json").json()
        self.assertEqual(res, {"dry_run": True, "projects": [
            {"name": "demo", "status": "would close", "reasons": []}]})
        self.assertEqual(self.closed_windows(), [])
        self.assertEqual(self.ok("close", "--idle", "--dry-run", "--all-hosts").out,
                         "would close demo\n")  # REX_CREW_HOSTS is empty in tests

    def test_all_hosts_runs_crew_close_there_and_skips_older_hosts(self):
        self.tab("demo")
        rex = self.fake_rex()
        res = {"dry_run": False, "projects": [
            {"name": "api", "status": "closed", "reasons": []},
            {"name": "ml", "status": "skipped", "reasons": ["trainer: working"]}]}
        rex.remotes = {
            "new.ts.net": {"answers": {"whoami": {"host_id": "new-host"},
                                       "do crew_close": {"result": json.dumps(res)}}},
            "old.ts.net": {"answers": {"whoami": {"host_id": "old-host"}, "do crew_close": {
                "code": 1, "err": "error: no action named crew_close"}}},
            "self.ts.net": {"answers": {"whoami": {"host_id": "fake-host"}}}}
        hosts = {"REX_CREW_HOSTS": "new.ts.net old.ts.net self.ts.net gone.ts.net"}
        r = self.ok("close", "--idle", "--all-hosts", env=hosts)
        self.assertEqual(r.out.splitlines(), [
            "closed demo; `rex-crew open demo` brings it back",
            "closed api on new; `rex-crew open api` brings it back",
            "skipped ml on new: trainer: working",
            "skipped host old.ts.net: no crew_close action there (rex-crew is "
            "missing or older than this one)",
            "skipped host self.ts.net: it answered as this machine's own Rex server (its "
            "address may not answer); this machine's tabs are above",
            "skipped host gone.ts.net: fake rex: gone.ts.net: host unreachable"])
        self.fake_rex().load()
        self.assertEqual([(d["host"], d["argv"]) for d in self.fake_rex().get("remote_do")], [
            ("new.ts.net", ["crew_close", "--origin", "api", "--json", "--args",
                            '{"dry_run": false}']),
            ("old.ts.net", ["crew_close", "--origin", "api", "--json", "--args",
                            '{"dry_run": false}'])])

    def test_nothing_open(self):
        self.init_crew("demo")
        self.fake_rex()
        self.assertEqual(self.ok("close", "--idle").out, "no open crew tabs here\n")
        self.assertIn("--all-hosts goes with --idle", self.fails("close", "--all-hosts").err)


class CloseOwnTabTest(CloseCase):
    """The leader closing its own project: everything else first, its own
    tab last, so the output gets out before the pane goes."""

    def test_own_tab_closes_last_and_the_caller_doesnt_count_as_busy(self):
        blocks = self.tab("demo")
        wid = self.window_of(blocks)
        self.busy(blocks, "leader")  # it is busy: running this command
        r = self.ok("close", env={"REX_BLOCK": blocks["leader"]},
                    cwd=self.registry()["demo"]["root"])
        self.assertEqual(r.out, "closed demo; `rex-crew open demo` brings it back\n")
        self.assertEqual(self.closed_windows(), [wid])
        calls = [c["argv"] for c in self.rex_calls()]
        self.assertIn("session.close_window", calls[-1])  # nothing after it

    def test_idle_skips_the_callers_project_unless_named(self):
        own = self.tab("demo")
        other = self.tab("web", ("api:claude",))
        own_wid, other_wid = self.window_of(own), self.window_of(other)
        env = {"REX_BLOCK": own["leader"]}
        r = self.ok("close", "--idle", env=env)
        self.assertEqual(r.out.splitlines(), [
            "skipped demo: this pane's project (name it to close it)",
            "closed web; `rex-crew open web` brings it back"])
        self.assertEqual(self.closed_windows(), [other_wid])
        # Named, it closes, and last of all.
        api_wid = self.window_of(self.tab("api", ("x:claude",)))
        self.ok("close", "--idle", "demo", "api", env=env)
        self.assertEqual(self.closed_windows(), [other_wid, api_wid, own_wid])


class CloseRelayTest(CloseCase):

    def test_close_stops_the_relay_and_open_clears_the_request(self):
        self.tab("demo")
        root = self.registry()["demo"]["root"]
        self.virtual_clock()  # the relay's waits: 1 ms real each
        relay = self.start_cli("-p", "demo", "relay", cwd=root)
        self.wait_until(lambda: "started for" in self.background_output(relay),
                        what="the relay to start")
        # close waits for it in real time.
        r = self.ok("close", "demo", env={"REX_CREW_TEST_CLOCK": None})
        self.assertEqual(r.out, "closed demo; `rex-crew open demo` brings it back\n")
        self.assertIsNotNone(relay.poll())
        self.assertIn("stopping: `rex-crew close` asked", self.background_output(relay))
        stop = os.path.join(self.state_home, "projects", "demo.relay.stop")
        self.assertFalse(os.path.exists(stop))
        # A request a relay never saw is cleared when the next one starts.
        self.write_json(stop, {"at": "old"})
        self.ok("open", "demo", "--no-focus", env={"REX_CREW_NO_RELAY": None})
        self.assertFalse(os.path.exists(stop))
        self.assertEqual(self.detached()[-1]["argv"][-1], "relay")

    def test_a_stop_request_never_outlives_a_reopen(self):
        # A relay that never reads the request (from an older rex-crew, or
        # slow to get to it): it holds the relay lock and nothing else.
        blocks = self.tab("demo")
        lock = os.path.join(self.state_home, "projects", "demo.relay.lock")
        old = subprocess.Popen([sys.executable, "-c", (
            "import fcntl, sys, time\n"
            "f = open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX)\n"
            "print('locked', flush=True); time.sleep(120)"), lock],
            stdout=subprocess.PIPE, text=True)
        self.addCleanup(old.wait)
        self.addCleanup(old.kill)
        self.assertEqual(old.stdout.readline().strip(), "locked")
        self.virtual_clock()  # close's 5 s wait passes at once
        r = self.ok("close", "demo")
        self.assertIn("note: its relay didn't stop yet", r.out)
        stop = os.path.join(self.state_home, "projects", "demo.relay.stop")
        self.assertTrue(os.path.exists(stop))  # for the relay to find later
        # Reopened while that relay still runs: the request goes, so the relay
        # doesn't quit right after; no second relay is started.
        self.ok("open", "demo", "--no-focus")
        self.assertFalse(os.path.exists(stop))
        self.assertEqual(self.detached(), [])
        self.assertIsNone(old.poll())


if __name__ == "__main__":
    unittest.main()
