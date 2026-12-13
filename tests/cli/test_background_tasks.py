"""A Claude Code member that is idle but still runs background tasks (shells,
subagents) isn't restarted "when idle": a re-crew keeps its restart pending
until they're gone, and `status` says why. Claude Code reports each task as
a program_status record with an id, next to its root record; an older one
shows them only in its footer (tests/fixtures/vt/2*.vt, a real pane)."""

import json
import os

from cli import test_write_commands as w
from cli.harness import both_paths

VT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "fixtures", "vt")


def screen(name):
    with open(os.path.join(VT, name), encoding="utf-8", newline="") as f:
        return f.read()


def claude(root_state, root_msg, *tasks):
    """Claude Code's program_status records: the root, then one per task."""
    return [{"state": root_state, "msg": root_msg, "app": "claude-code",
             "updated_at": "2026-01-02T03:04:09Z"}] + \
        [{"id": "b%d" % i, "state": st, "app": "claude-code", "title": "a shell",
          "updated_at": "2026-01-02T03:04:05Z"} for i, st in enumerate(tasks)]


@both_paths
class BackgroundTasksTest(w.FakeTabCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.up()
        self.virtual_clock()
        self.edit_state("demo", lambda st: st["crew"]["dev"].update(session="S1"))
        self.plan = self.path("plan.json")
        with open(self.plan, "w") as f:
            json.dump({"crew": [{"name": "dev", "agent": "claude", "model": "opus"},
                                {"name": "rev", "agent": "codex"}]}, f)

    def set_dev(self, status, vt=""):
        pane = self.pane("dev")
        pane["status"], pane["vt"] = status, vt

    def recrew(self):
        return self.ok("recrew", "--plan", self.plan, cwd=self.root)

    def assertPending(self, why):
        ran = list(self.pane("dev")["ran"])
        r = self.recrew()
        self.assertIn("restart pending: dev (now %s)" % why, r.out)
        self.assertEqual(self.pane("dev")["ran"], ran)  # nothing typed: not restarted
        self.assertEqual(list(self.state("demo")["recrew_pending"]), ["dev"])
        return ran

    def dev_row(self):
        return [line for line in self.ok("status", cwd=self.root).lines()
                if line.startswith("dev ")][0]

    def test_shells_left_running_keep_the_restart_pending(self):
        self.set_dev(claude("working", "2 shells still running", "working", "working"))
        ran = self.assertPending("background tasks")
        row = self.dev_row()
        self.assertIn(" idle ", row)  # the turn is over: messages still go in
        self.assertIn("[restart pending: background tasks] 2 shells still running", row)
        r = self.ok("recrew", "--apply-pending", cwd=self.root)
        self.assertEqual(r.out, "still pending: restart dev (now background tasks)\n")
        self.assertEqual(self.pane("dev")["ran"], ran)
        # The tasks finish: the next try restarts it.
        self.set_dev(claude("idle", None, "done", "done"))
        r = self.ok("recrew", "--apply-pending", cwd=self.root)
        self.assertTrue(r.out.startswith("restarted dev"), r.out)
        self.assertGreater(len(self.pane("dev")["ran"]), len(ran))
        self.assertIn("opus", self.launched("dev"))
        self.assertNotIn("recrew_pending", self.state("demo"))
        self.assertNotIn("pending:", self.dev_row())

    def test_a_task_record_isnt_another_session(self):
        # Mid-turn with a background shell: the task's id is no session, so
        # dev is working (it read as idle and was restarted mid-edit).
        self.set_dev(claude("working", "Editing harness.py", "working"))
        self.assertPending("working")
        row = self.dev_row()
        self.assertIn(" working ", row)
        self.assertIn("[restart pending: re-crew] Editing harness.py", row)

    def test_the_footer_counts_without_task_records(self):
        self.set_dev(claude("idle", None), screen("22-claude-idle-three-shells.vt"))
        self.assertPending("background tasks")
        self.assertIn("[restart pending: background tasks]", self.dev_row())
        self.set_dev(claude("idle", None), screen("20-claude-working-no-background.vt"))
        r = self.ok("recrew", "--apply-pending", cwd=self.root)
        self.assertTrue(r.out.startswith("restarted dev"), r.out)

    def test_idle_without_tasks_restarts_now(self):
        self.set_dev(claude("idle", None, "done"), screen("20-claude-working-no-background.vt"))
        r = self.recrew()
        self.assertIn("restarted dev", r.out)
        self.assertIn("opus", self.launched("dev"))
        self.assertNotIn("recrew_pending", self.state("demo"))

    def test_dry_run_says_why(self):
        self.set_dev(claude("working", "1 shell still running", "working"))
        r = self.ok("recrew", "--plan", self.plan, "--dry-run", cwd=self.root)
        self.assertIn("restart pending (now background tasks)", r.out)

    # -- an explicit restart --------------------------------------------------

    def assertRefused(self, why):
        ran, keys = list(self.pane("dev")["ran"]), list(self.pane("dev")["keys"])
        r = self.fails("restart", "dev", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: dev %s; use --force to restart anyway\n" % why)
        self.assertEqual((self.pane("dev")["ran"], self.pane("dev")["keys"]), (ran, keys))

    def test_restart_refuses_a_working_member(self):
        self.set_dev(claude("working", "Editing harness.py"))
        self.assertRefused("is working (Editing harness.py)")
        self.set_dev(claude("working", "Editing harness.py", "working"))
        self.assertRefused("is working (Editing harness.py)")

    def test_restart_refuses_background_tasks(self):
        self.set_dev(claude("working", "2 shells still running", "working", "working"))
        self.assertRefused("has 2 background tasks running")
        self.set_dev(claude("idle", None), screen("21-claude-working-one-shell.vt"))
        self.assertRefused("has 1 background task running")

    def test_force_restarts_anyway(self):
        self.set_dev(claude("working", "Editing harness.py", "working"))
        old = self.pane("dev")["process"]["foreground"]["pid"]
        r = self.ok("restart", "dev", "--force", cwd=self.root)
        self.assertTrue(r.out.startswith("restarted dev: claude"), r.out)
        self.assertNotEqual(self.pane("dev")["process"]["foreground"]["pid"], old)

    def test_idle_done_and_stopped_restart_as_before(self):
        for status in (claude("idle", None, "done"), claude("done", None), [{"state": "blocked"}]):
            self.set_dev(status)
            r = self.ok("restart", "dev", cwd=self.root)
            self.assertTrue(r.out.startswith("restarted dev: claude"), r.out)
        # stopped: the agent exited, the pane is a shell
        self.pane("dev")["process"] = {"foreground": {"pid": 1, "argv0": "-zsh", "name": "zsh"}}
        self.set_dev(claude("working", "stale"))
        r = self.ok("restart", "dev", cwd=self.root)
        self.assertTrue(r.out.startswith("restarted dev: claude"), r.out)

    # -- close --idle -----------------------------------------------------------

    def test_close_idle_waits_for_background_tasks(self):
        self.edit_state("demo", lambda st: st["crew"]["rev"].update(session="S2"))
        wid = self.fake_rex().blocks[self.state("demo")["crew"]["dev"]["block_id"]]["window_id"]
        self.set_dev(claude("working", "2 shells still running", "working", "working"))
        why = "skipped demo: dev: 2 background tasks running\n"
        self.assertEqual(self.ok("close", "--idle", "--dry-run").out, why)
        self.assertEqual(self.ok("close", "--idle").out, why)
        self.set_dev(claude("idle", None), screen("21-claude-working-one-shell.vt"))
        self.assertEqual(self.ok("close", "--idle").out,
                         "skipped demo: dev: 1 background task running\n")
        self.assertIn(wid, self.fake_rex().windows)
        self.set_dev(claude("working", "Editing bin/rex-crew", "working"))
        self.assertEqual(self.ok("close", "--idle", "--dry-run").out,
                         "skipped demo: dev: working (Editing bin/rex-crew)\n")
        self.set_dev(claude("idle", None, "done"), screen("20-claude-working-no-background.vt"))
        self.assertEqual(self.ok("close", "--idle", "--dry-run").out, "would close demo\n")
