"""`rex-crew close`, the paths test_close.py leaves open: its usage errors,
the rest of the reasons a project isn't quiet, --json, a tab that won't
close (an older Rex, a pane that refuses), and other hosts' odd answers."""

import json
import os
import unittest

from cli.harness import both_paths
from cli.test_close import CloseCase


@both_paths
class CloseArgumentsTest(CloseCase):

    def test_one_project_unless_idle(self):
        self.tab()
        r = self.fails("close", "demo", "web")
        self.assertEqual(r.err, "rex-crew: name one project, or pass --idle to close several\n")
        r = self.fails("close", "--all-hosts", "demo")
        self.assertEqual(r.err, "rex-crew: --all-hosts goes with --idle\n")
        self.assertEqual(self.closed_windows(), [])


@both_paths
class QuietReasonsTest(CloseCase):

    def reasons(self, *args):
        r = self.fails("close", "demo", *args)
        self.assertEqual(r.out, "")
        return r.err.splitlines()[1:]

    def test_background_tasks(self):
        # Idle, but Claude Code's task records say what closing would kill.
        blocks = self.tab()
        task = {"state": "working", "app": "claude-code", "updated_at": "2026-01-02T03:04:05Z"}
        status = [{"state": "idle", "app": "claude-code", "updated_at": "2026-01-02T03:04:09Z"},
                  dict(task, id="b0"), dict(task, id="b1")]
        self.fake_rex().blocks[blocks["dev"]]["status"] = status
        self.assertEqual(self.reasons(), ["  dev: 2 background tasks running"])
        self.fake_rex().blocks[blocks["dev"]]["status"] = status[:2]
        self.assertEqual(self.reasons(), ["  dev: 1 background task running"])

    def test_messages_waiting_and_the_outbox(self):
        blocks = self.tab()
        self.busy(blocks, "dev", state="blocked", msg="Allow Bash?")
        self.fails("-p", "demo", "send", "dev", "later", env={"REX_BLOCK": blocks["leader"]},
                   code=3)
        self.busy(blocks, "dev", state="idle")
        box = os.path.join(self.registry()["demo"]["root"], ".rex-crew", "outbox", "demo")
        self.write_json(os.path.join(box, "00000000000000000001-m1.json"),
                        {"id": "m1", "from": "dev", "to": "rev", "text": "hi"})
        self.assertEqual(self.reasons(), [
            "  dev: 1 message(s) waiting for delivery",
            "  1 message(s) in the outbox, not yet delivered"])

    def test_recrew_work_left_for_later(self):
        self.tab()
        self.edit_state("demo", lambda s: s.update(recrew_pending={
            "rev": {"action": "restart", "since": "2026-01-02T03:04:05Z"},
            "gone": {"action": "close", "since": "2026-01-02T03:04:05Z"}}))
        self.assertEqual(self.reasons(), ["  rev: re-crew pending (restart)",
                                          "  gone: re-crew pending"])

    def test_what_counts_as_quiet(self):
        # A stopped agent, a plain shell pane running a command, and a done one.
        blocks = self.tab("demo", ("dev:claude", "rev:codex", "sh:shell"))
        rex = self.fake_rex()
        rex.blocks[blocks["dev"]]["process"] = {"foreground": {"argv0": "-zsh", "pid": 9}}
        self.busy(blocks, "rev", state="done")
        rex.blocks[blocks["sh"]]["process"] = {"foreground": {"argv0": "make", "pid": 10}}
        r = self.ok("close", "demo")
        self.assertEqual(r.out, "closed demo; `rex-crew open demo` brings it back\n")


@both_paths
class CloseJsonTest(CloseCase):

    def test_closed(self):
        self.tab()
        self.assertEqual(self.ok("close", "demo", "--json").json(), {
            "dry_run": False, "projects": [{"name": "demo", "status": "closed", "reasons": []}]})
        self.assertEqual(self.ok("close", "demo", "--json").json(), {
            "dry_run": False, "projects": [{"name": "demo", "status": "not open",
                                            "reasons": []}]})

    def test_refused(self):
        blocks = self.tab()
        self.busy(blocks, "dev")
        r = self.fails("close", "demo", "--json")
        self.assertEqual(json.loads(r.out), {"dry_run": False, "projects": [
            {"name": "demo", "status": "skipped", "reasons": ["dev: working"]}]})
        self.assertEqual(r.err, "rex-crew: demo isn't quiet\n")

    def test_its_own_tab(self):
        blocks = self.tab()
        wid = self.window_of(blocks)
        r = self.ok("close", "--json", env={"REX_BLOCK": blocks["leader"]},
                    cwd=self.registry()["demo"]["root"])
        self.assertEqual(r.json(), {"dry_run": False, "projects": [
            {"name": "demo", "status": "closed", "reasons": []}]})
        self.assertEqual(self.closed_windows(), [wid])


@both_paths
class CloseFailsTest(CloseCase):

    def older_rex(self, *refusing):
        rex = self.fake_rex()
        rex.extra["unsupported"] = ["session.close_window"]
        for b in refusing:
            rex.blocks[b]["fails"] = ["close"]
        rex.save()

    def test_an_older_rex_closes_pane_by_pane(self):
        blocks = self.tab()
        self.older_rex()
        r = self.ok("close", "demo", env={"REX_BLOCK": blocks["leader"]},
                    cwd=self.registry()["demo"]["root"])
        self.assertEqual(r.out, "closed demo; `rex-crew open demo` brings it back\n")
        self.fake_rex().load()
        self.assertEqual(self.fake_rex().get("closed"), sorted(
            b for b in blocks.values() if b != blocks["leader"]) + [blocks["leader"]])

    def test_a_tab_that_wont_close(self):
        blocks = self.tab()
        self.older_rex(blocks["dev"])
        r = self.fails("close", "demo")
        self.assertEqual(r.out, "not closed demo: rex api call -s: error: unknown method "
                         "session.close_window; error: fake rex: close fails here\n")
        self.assertEqual(r.err, "rex-crew: 1 tab(s) not closed\n")
        self.assertIn("closed_at", self.state("demo"))

    def test_its_own_tab_that_wont_close(self):
        blocks = self.tab()
        self.older_rex(blocks["leader"])
        r = self.fails("close", env={"REX_BLOCK": blocks["leader"]},
                       cwd=self.registry()["demo"]["root"])
        self.assertEqual(r.out, "closed demo; `rex-crew open demo` brings it back\n")
        self.assertEqual(r.err, "rex-crew: couldn't close demo's tab: rex api call -s: error: "
                         "unknown method session.close_window; error: fake rex: close fails "
                         "here\n")

    def test_idle_naming_a_crew_that_isnt_there(self):
        self.tab()
        r = self.fails("close", "--idle", "demo", "ghost")
        self.assertEqual(r.out.splitlines(), [
            "closed demo; `rex-crew open demo` brings it back",
            "not closed ghost: no project named 'ghost'; run `rex-crew projects` to list them"])
        self.assertEqual(r.err, "rex-crew: 1 tab(s) not closed\n")


@both_paths
class CloseOtherHostsTest(CloseCase):

    def test_answers_that_arent_a_result(self):
        self.tab()
        rex = self.fake_rex()
        rex.remotes = {
            "text.ts.net": {"answers": {"whoami": {"host_id": "t"},
                                        "do crew_close": {"result": "not json"}}},
            "list.ts.net": {"answers": {"whoami": {"host_id": "l"},
                                        "do crew_close": {"result": "[1]"}}},
            "bare.ts.net": {"answers": {"whoami": {"host_id": "b"}, "do crew_close": [1]}},
            "none.ts.net": {"answers": {"whoami": {"host_id": "n"},
                                        "do crew_close": {"result": json.dumps(
                                            {"dry_run": True, "projects": []})}}}}
        rex.save()
        hosts = {"REX_CREW_HOSTS": "text.ts.net list.ts.net bare.ts.net none.ts.net"}
        r = self.ok("close", "--idle", "--dry-run", "--all-hosts", env=hosts)
        self.assertEqual(r.out.splitlines(), [
            "would close demo",
            "skipped host text.ts.net: crew_close's answer isn't JSON",
            "skipped host list.ts.net: crew_close's answer isn't JSON",
            "skipped host bare.ts.net: crew_close's answer isn't JSON",
            "no open crew tabs on none"])
        res = self.ok("close", "--idle", "--dry-run", "--all-hosts", "--json", env=hosts).json()
        self.assertEqual(res["hosts"], [
            {"host": "text.ts.net", "error": "crew_close's answer isn't JSON"},
            {"host": "list.ts.net", "error": "crew_close's answer isn't JSON"},
            {"host": "bare.ts.net", "error": "crew_close's answer isn't JSON"},
            {"dry_run": True, "projects": [], "host": "none.ts.net"}])


if __name__ == "__main__":
    unittest.main()
