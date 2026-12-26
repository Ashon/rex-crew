"""`recrew` pinned from outside, before it is ported (docs/design/rust-port.md,
phase 7): what a plan may hold and how a bad one is refused (before anything
changes), what the dry run says, and what applying it does to the running
crew: restart now or leave pending, open, close, hold, tell. The dry run's
exact text and JSON are goldens (tests/fixtures/cli/recrew.json); a member
idle with background tasks is test_background_tasks.py."""

import json
import os
import subprocess

from cli import test_write_commands as w
from cli.harness import Result


class RecrewCase(w.FakeTabCase):

    CREW = ("dev:claude", "rev:codex", "oc:opencode", "sh:shell")

    def setUp(self):
        super().setUp()
        self.root = self.init_crew(crew=self.CREW)
        self.up()
        self.virtual_clock()

    def plan(self, data, name="plan.json"):
        path = self.path(name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def recrew(self, *args, ok=True, **kw):
        run = self.ok if ok else self.fails
        return run("recrew", *args, cwd=self.root, **kw)

    def set_status(self, member, state, msg=None):
        self.pane(member)["status"] = [{"state": state, "msg": msg, "updated_at": "1"}]

    def members(self):
        return [m["name"] for m in self.crew_json("demo")["crew"]]

    def member(self, name):
        return [m for m in self.crew_json("demo")["crew"] if m["name"] == name][0]

    def log(self):
        return self.ok("log", "--json", "-n", "0", cwd=self.root).json()

    def run_bytes(self, args, data):
        """run_cli with stdin as bytes (run_cli's is text)."""
        argv = self.argv(args)
        p = subprocess.run(argv, input=data, capture_output=True, cwd=self.root,
                           env=dict(self.base_env(), **self.env), timeout=60)
        return Result(argv, p.returncode, p.stdout.decode(), p.stderr.decode())


class PlanRefusalTest(RecrewCase):
    """A bad plan is refused in one line, and nothing changes: not crew.json,
    not the state, not a pane."""

    def assertRefused(self, plan, err, *extra):
        before, calls = self.snapshot(), len(self.rex_calls())
        r = self.recrew("--plan", plan if plan == "-" else self.plan(plan), *extra, ok=False)
        self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % err))
        self.assertUnchanged(before)
        typed = [c["argv"][:2] for c in self.rex_calls()[calls:]]
        self.assertNotIn(["block", "send"], typed)
        return r

    def test_member_names(self):
        bad = "(a-z, 0-9, - and _; not all, crew, leader, user)"
        for name, shown in (("", "''"), ("Dev", "'Dev'"), ("leader", "'leader'"),
                            ("all", "'all'"), ("d v", "'d v'")):
            with self.subTest(name=name):
                self.assertRefused({"crew": [{"name": name}]},
                                   "plan: bad member name %s %s" % (shown, bad))
        self.assertRefused({"crew": [{"name": "dev"}, {"name": "dev"}]},
                           "plan: dev appears twice")
        shape = "plan: each member is a JSON object with a \"name\" (a string)"
        for spec in ({"name": 5}, {"name": ["dev"]}, {"name": None}, {"agent": "codex"}, "dev",
                     ["dev"]):
            with self.subTest(spec=spec):
                self.assertRefused({"crew": [spec]}, shape)

    def test_member_keys(self):
        self.assertRefused({"crew": [{"name": "dev", "brief": "x", "tab": 1}]},
                           "plan: dev has unknown key(s) brief, tab (it takes agent, role, "
                           "effort, model, cwd, args)")
        for key in ("agent", "effort", "model", "cwd"):
            with self.subTest(key=key):
                self.assertRefused({"crew": [{"name": "dev", key: 5}]},
                                   "plan: dev's %s must be a string" % key)
        for args in ("--x", [1], ["a", None]):
            self.assertRefused({"crew": [{"name": "dev", "args": args}]},
                               "plan: dev's args must be a list of strings")

    def test_a_role_must_be_a_string(self):
        # It was written to crew.json as it came (5, a list, an object).
        for role in (5, ["a", "b"], {"x": 1}, True):
            with self.subTest(role=role):
                self.assertRefused({"crew": [{"name": "dev", "role": role}]},
                                   "plan: dev's role must be a string")

    def test_sections(self):
        self.assertRefused({"crew": [], "defaults": ["x"]}, "plan: 'defaults' must be an object")
        self.assertRefused({"crew": [], "leader": {"agent": "codex"}},
                           "plan: leader takes effort, model, not agent")
        self.assertRefused({"crew": [], "defaults": {"effort": "high", "cwd": "/"}},
                           "plan: defaults takes effort, model, not cwd")

    def test_settings_crew_json_would_refuse(self):
        config = self.registry()["demo"]["config"]
        self.assertRefused({"crew": [{"name": "dev", "effort": "huge"}]},
                           "claude takes effort low, medium, high, xhigh, max, not 'huge'")
        r = self.assertRefused({"crew": [{"name": "dev", "agent": "nope"}]},
                               "unknown agent 'nope'; define it under \"agents\" in %s"
                               % config)
        self.assertEqual(r.err.count("\n"), 1)
        r = self.recrew("--plan", self.plan({"crew": [], "defaults": {"effort": 5}}), ok=False)
        self.assertTrue(r.err.startswith("rex-crew: %s: defaults's 'effort' must be a"
                                         % config), r.err)
        self.assertEqual(r.err.count("\n"), 1)

    def test_not_a_plan(self):
        shape = ("the plan is a JSON object with \"crew\": a list of members ({\"name\", "
                 "\"agent\", \"role\", \"effort\", \"model\", \"cwd\"})")
        for plan in ([1], {"crew": {"dev": {}}}, {"members": []}, "null"):
            self.assertRefused(plan, shape)
        r = self.recrew("--plan", self.plan("{\"crew\": [}"), ok=False)
        self.assertTrue(r.err.startswith("rex-crew: the plan is not valid JSON: "), r.err)
        self.assertEqual(r.err.count("\n"), 1)

    def test_a_plan_that_isnt_utf8(self):
        # From a file it was a UnicodeDecodeError traceback (the locale's
        # encoding); from stdin it got as far as the name check.
        path = self.path("plan.json")
        with open(path, "wb") as f:
            f.write(b'{"crew": [{"name": "dev", "role": "caf\xe9"}]}')
        before = self.snapshot()
        for args, data in ((["--plan", path], b""),
                           (["--plan", "-"], b'{"crew": [{"name": "d\xffv"}]}'),
                           (["--plan", "-"], b'{"crew": [{"name": "dev", "role": "\xe9"}]}')):
            r = self.run_bytes(["recrew"] + args + ["--dry-run"], data)
            self.assertEqual((r.code, r.out, r.err),
                             (1, "", "rex-crew: the plan isn't valid UTF-8\n"))
            r = self.run_bytes(["recrew"] + args, data)
            self.assertEqual((r.code, r.err), (1, "rex-crew: the plan isn't valid UTF-8\n"))
        self.assertUnchanged(before)

    def test_utf8_from_stdin_and_a_file_alike(self):
        plan = {"crew": [{"name": "dev", "role": "café ☕"}, {"name": "rev"}, {"name": "oc"},
                         {"name": "sh"}]}
        data = json.dumps(plan, ensure_ascii=False).encode("utf-8")
        r = self.run_bytes(["recrew", "--plan", "-", "--dry-run"], data)
        self.assertEqual(r.code, 0, r)
        self.assertIn("  r dev          role: (none) -> café ☕; told in one message", r.out)
        path = self.path("plan.json")
        with open(path, "wb") as f:
            f.write(data)
        self.assertEqual(self.recrew("--plan", path, "--dry-run").out, r.out)

    def test_no_plan(self):
        for args in ([], ["--plan", ""]):  # an empty --plan is none
            r = self.recrew(*args, ok=False)
            self.assertEqual(r.err, "rex-crew: give the new crew with --plan FILE (- for "
                                    "stdin), or --apply-pending\n")
        missing = self.path("nope.json")
        r = self.recrew("--plan", missing, ok=False)
        self.assertEqual(r.err, "rex-crew: can't read the plan %s: [Errno 2] No such file or "
                                "directory: '%s'\n" % (missing, missing))
        r = self.recrew("--plan", self.base, ok=False)
        self.assertTrue(r.err.startswith("rex-crew: can't read the plan %s: " % self.base),
                        r.err)


class PlanToConfigTest(RecrewCase):
    """What the plan writes to crew.json."""

    def test_left_out_keeps_null_clears_and_unknown_keys_stay(self):
        def change(c):
            c.update(brief="the brief", mine={"a": 1})
            c["crew"][0].update(model="opus", effort="high", mine=2, role="builds")
        self.edit_crew("demo", change)
        self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "effort": None, "role": None},
            {"name": "rev", "model": "", "args": []},
            {"name": "oc"}, {"name": "sh"}]}))
        cfg = self.crew_json("demo")
        self.assertEqual((cfg["brief"], cfg["mine"]), ("the brief", {"a": 1}))
        self.assertEqual(self.member("dev"), {"name": "dev", "agent": "claude", "role": "",
                                              "model": "opus", "mine": 2})
        self.assertEqual(self.member("rev"), {"name": "rev", "agent": "codex", "role": ""})
        self.assertEqual(self.members(), ["dev", "rev", "oc", "sh"])

    def test_the_plans_order_and_a_new_members_defaults(self):
        self.recrew("--plan", self.plan({"crew": [{"name": "qa"}, {"name": "sh"},
                                                  {"name": "dev"}]}))
        self.assertEqual(self.members(), ["qa", "sh", "dev"])
        self.assertEqual(self.member("qa"), {"name": "qa", "agent": "claude", "role": ""})

    def test_defaults_and_the_leader(self):
        self.recrew("--plan", self.plan({"crew": [{"name": "dev"}],
                                         "defaults": {"effort": "high"},
                                         "leader": {"model": "opus"}}))
        cfg = self.crew_json("demo")
        self.assertEqual(cfg["defaults"], {"effort": "high"})
        self.assertEqual(cfg["leader"], {"agent": "claude", "model": "opus"})
        self.recrew("--plan", self.plan({"crew": [{"name": "dev"}],
                                         "defaults": {"effort": None},
                                         "leader": {"model": ""}}))
        cfg = self.crew_json("demo")
        self.assertNotIn("defaults", cfg)
        self.assertEqual(cfg["leader"], {"agent": "claude"})

    def test_a_plain_shell_drops_what_only_an_agent_takes(self):
        self.edit_crew("demo", lambda c: c["crew"][0].update(model="opus", args=["--x"]))
        plan = self.plan({"crew": [{"name": "dev", "agent": "shell"}]})
        r = self.recrew("--plan", plan, "--dry-run")
        self.assertIn("  note: dev is a plain shell pane now: its model and args will be dropped",
                      r.out)
        r = self.recrew("--plan", plan)
        self.assertIn("  note: dev is a plain shell pane now: its model and args were dropped",
                      r.out)
        self.assertEqual(self.member("dev"), {"name": "dev", "agent": "shell", "role": ""})

    def test_args_crew_json_holds_that_arent_strings(self):
        # A crew.json edited by hand: shown as JSON (shell words were a traceback).
        self.edit_crew("demo", lambda c: c["crew"][0].update(args=[1, "--x"]))
        r = self.recrew("--plan", self.plan({"crew": [{"name": "dev", "args": ["--model", "haiku"]},
                                                      {"name": "rev"}, {"name": "oc"},
                                                      {"name": "sh"}]}), "--dry-run")
        self.assertIn('  ~ dev          args [1, "--x"] -> --model haiku; restart now, session '
                      "resumed\n", r.out)
        self.assertEqual(r.err, "")

    def test_the_dry_run_changes_nothing(self):
        self.set_status("rev", "working")
        before = self.snapshot()
        self.recrew("--plan", self.plan({"crew": [{"name": "dev", "model": "opus"},
                                                  {"name": "qa"}]}), "--dry-run", "--close")
        self.assertUnchanged(before)
        self.assertEqual([len(self.pane(n)["ran"]) for n in ("dev", "rev", "oc")], [1, 1, 1])


class ApplyTest(RecrewCase):
    """Bringing the running crew in line."""

    def test_restart_now_when_idle_pending_when_working(self):
        self.set_status("rev", "working", "tests")
        self.edit_state("demo", lambda st: st["crew"]["dev"].update(session="S1"))
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "model": "opus"}, {"name": "rev", "effort": "high"},
            {"name": "oc"}, {"name": "sh"}]}))
        cli = self.registry()["demo"]["config"]
        self.assertEqual(r.lines()[:3], [
            "re-crew demo:", "  restarted dev",
            "  restart pending: rev (now working); `%s -p %s recrew --apply-pending` or the "
            "relay does it once idle" % (self.build(), os.path.dirname(cli))])
        dev = self.launched("dev")
        self.assertEqual((dev[0], dev[dev.index("--resume") + 1]), ("claude", "S1"))
        self.assertEqual(dev[dev.index("--model") + 1], "opus")
        self.assertEqual(len(self.pane("rev")["ran"]), 1)  # nothing typed into rev
        self.assertEqual(self.state("demo")["recrew_pending"], {"rev": {
            "action": "restart", "since": "2026-01-02T03:04:05Z", "fresh": False, "cd": None,
            "role": None}})
        # Still working: still pending. Idle: restarted.
        r = self.recrew("--apply-pending")
        self.assertEqual(r.out, "still pending: restart rev (now working)\n")
        self.set_status("rev", "idle")
        r = self.recrew("--apply-pending")
        self.assertEqual(r.out, "restarted rev\n")
        self.assertIn('model_reasoning_effort="high"', " ".join(self.launched("rev")))
        self.assertNotIn("recrew_pending", self.state("demo"))
        self.assertEqual(self.recrew("--apply-pending").out, "nothing pending\n")

    def test_apply_pending_as_json(self):
        self.set_status("rev", "blocked")
        self.recrew("--plan", self.plan({"crew": [{"name": "dev"}, {"name": "rev", "model": "o3"},
                                                  {"name": "oc"}, {"name": "sh"}]}))
        self.assertEqual(self.recrew("--apply-pending", "--json").json(), {
            "done": [], "pending": [{"name": "rev", "action": "restart", "state": "blocked"}]})
        self.set_status("rev", "done")
        out = self.recrew("--apply-pending", "--json").json()
        self.assertEqual(out["pending"], [])
        self.assertEqual([(d["name"], d["action"], d["fresh"]) for d in out["done"]],
                         [("rev", "restart", False)])
        self.assertTrue(out["done"][0]["command"].startswith("codex resume --last "), out)

    def test_another_agent_or_folder_is_a_new_session(self):
        pkg = os.path.join(self.root, "pkg")
        os.makedirs(pkg)
        self.edit_state("demo", lambda st: st["crew"]["dev"].update(session="S1"))
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "cwd": "pkg"}, {"name": "rev", "agent": "claude"},
            {"name": "oc"}, {"name": "sh"}]}))
        self.assertIn("  restarted dev (new session)", r.lines())
        self.assertIn("  restarted rev (new session)", r.lines())
        self.assertEqual(self.pane("dev")["ran"][-2], "cd " + pkg)
        self.assertNotIn("--resume", self.launched("dev"))
        self.assertEqual(self.launched("rev")[0], "claude")
        self.assertNotIn("session", self.state("demo")["crew"]["dev"])

    def test_role_alone_is_one_message(self):
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "role": "builds it"}, {"name": "rev"}, {"name": "oc"},
            {"name": "sh", "role": "runs things"}]}))
        self.assertEqual(len(self.pane("dev")["ran"]), 1)  # not restarted
        self.assertIn("  told dev about its new role (delivered)", r.lines())
        self.assertIn("  note: sh is a plain shell pane: its new role is in crew.json; no "
                      "message, which the shell would run", r.lines())
        told = [e for e in self.log() if e["to"] == "dev"]
        self.assertEqual(len(told), 1)
        self.assertIn("Your role in the crew changed. It is now: builds it\nYour brief (`",
                      told[0]["text"])
        self.assertEqual([e for e in self.log() if e["to"] == "sh"], [])

    def test_a_restart_with_a_new_role_tells_it_after(self):
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "role": "reviews", "model": "opus"}, {"name": "rev"},
            {"name": "oc"}, {"name": "sh"}]}))
        self.assertEqual(r.lines()[1:3], ["  restarted dev", "  told dev about its new role "
                                                            "(delivered)"])
        # A new session reads its role in its brief: no message.
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "role": "leads", "agent": "codex", "model": None}, {"name": "rev"},
            {"name": "oc"}, {"name": "sh"}]}))
        self.assertIn("  restarted dev (new session)", r.lines())
        self.assertNotIn("told dev", r.out)

    def test_new_members_open_as_up_would(self):
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev"}, {"name": "rev"}, {"name": "oc"}, {"name": "sh"},
            {"name": "qa", "agent": "codex", "role": "QA"}]}))
        self.assertIn("  opened qa", r.lines())
        qa = self.pane("qa")
        self.assertEqual((qa["window_id"], qa["label"]), ("window:work-1", "qa"))
        self.assertEqual(self.launched("qa")[0], "codex")
        self.assertEqual([len(self.pane(n)["ran"]) for n in ("dev", "rev", "oc")], [1, 1, 1])

    def test_removed_without_close_stays_open(self):
        block = self.state("demo")["crew"]["oc"]["block_id"]
        r = self.recrew("--plan", self.plan({"crew": [{"name": "dev"}, {"name": "rev"},
                                                      {"name": "sh"}]}))
        self.assertIn("  oc's pane %s is left open: without --close the pane stays" % block,
                      r.lines())
        self.assertIn(block, self.fake_rex().blocks)
        self.assertNotIn("oc", self.state("demo")["crew"])
        self.assertIn("oc", self.state("demo")["recrew_removed"])

    def test_close_closes_the_idle_and_waits_for_the_busy(self):
        self.set_status("rev", "working", "tests")
        oc, rev = (self.state("demo")["crew"][n]["block_id"] for n in ("oc", "rev"))
        r = self.recrew("--plan", self.plan({"crew": [{"name": "dev"}, {"name": "sh"}]}),
                        "--close")
        self.assertIn("  closed oc's pane", r.lines())
        self.assertIn("  close pending: rev (now working); `", r.out)
        blocks = self.fake_rex().blocks
        self.assertNotIn(oc, blocks)
        self.assertIn(rev, blocks)
        self.assertEqual(self.state("demo")["recrew_pending"]["rev"]["action"], "close")
        self.assertEqual(self.recrew("--apply-pending").out,
                         "still pending: close rev (now working)\n")
        self.set_status("rev", "idle")
        self.assertEqual(self.recrew("--apply-pending").out, "closed rev\n")
        self.assertNotIn(rev, self.fake_rex().blocks)
        self.assertNotIn("rev", self.state("demo")["crew"])

    def test_added_back_before_it_closed(self):
        self.set_status("rev", "working")
        block = self.state("demo")["crew"]["rev"]["block_id"]
        self.recrew("--plan", self.plan({"crew": [{"name": "dev"}]}), "--close")
        r = self.recrew("--plan", self.plan({"crew": [{"name": "dev"}, {"name": "rev"}]}))
        self.assertNotIn("opened rev", r.out)  # its pane is still there
        self.assertEqual(self.state("demo")["crew"]["rev"]["block_id"], block)
        # The close left pending is moot now: dropped, the pane stays.
        self.set_status("rev", "idle")
        self.assertEqual(self.recrew("--apply-pending").out, "nothing pending\n")
        self.assertNotIn("recrew_pending", self.state("demo"))
        self.assertIn(block, self.fake_rex().blocks)

    def test_messages_for_a_removed_member_are_held(self):
        self.set_status("rev", "blocked")  # waiting on the user: messages wait too
        self.fails("send", "--from", "dev", "rev", "please   look\nat this", cwd=self.root,
                   code=3)
        r = self.recrew("--plan", self.plan({"crew": [{"name": "dev"}, {"name": "oc"},
                                                      {"name": "sh"}]}))
        self.assertIn("  held for rev (removed), from dev: [from dev] please look at this "
                      "(Reply with: ", r.out)
        held = [e for e in self.log() if e["to"] == "rev" and e["from"] == "dev"]
        self.assertEqual([(e["status"], e["reason"]) for e in held],
                         [("orphaned", "rev left the crew (re-crew); not delivered")])

    def test_a_shell_member_gets_an_agent_or_an_agent_becomes_a_shell(self):
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "agent": "shell"}, {"name": "rev"}, {"name": "oc"},
            {"name": "sh", "agent": "claude"}]}))
        self.assertIn("  stopped dev's agent: a plain shell pane now", r.lines())
        self.assertIn("  restarted sh (new session)", r.lines())
        self.assertIn("ctrl+c", self.pane("dev")["keys"])
        self.assertEqual(self.launched("sh")[0], "claude")

    def test_json(self):
        self.set_status("rev", "working")
        out = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "model": "opus"}, {"name": "rev", "effort": "low"},
            {"name": "sh", "role": "x"}, {"name": "qa"}]}), "--json", "--close").json()
        self.assertEqual(sorted(out), ["closed", "diff", "exited", "left_open", "notes",
                                       "opened", "orphaned", "pending", "restarted", "started",
                                       "stopped", "told"])
        self.assertEqual([r["name"] for r in out["restarted"]], ["dev"])
        self.assertEqual(out["pending"], [{"name": "rev", "action": "restart",
                                           "state": "working"}])
        self.assertEqual((out["closed"], out["opened"], out["started"], out["told"]),
                         (["oc"], ["qa"], ["qa"], []))
        self.assertEqual(sorted(out["diff"]), ["added", "changed", "leader", "removed", "role",
                                               "same"])

    def test_rex_out_of_reach_writes_the_config_and_leaves_the_rest(self):
        # The rex CLI reaches another server than the one this runs for.
        env = {"REX_CREW_SERVER_INSTANCE": "another-instance"}
        r = self.recrew("--plan", self.plan({"crew": [
            {"name": "dev", "model": "opus"}, {"name": "rev"}, {"name": "sh"},
            {"name": "qa"}]}), env=env)
        lines = r.lines()
        self.assertIn("  restart pending: dev (now unknown); `", r.out)
        self.assertIn("  note: Rex is out of reach: crew.json is written; changed members "
                      "restart with `rex-crew recrew --apply-pending`, new ones open with "
                      "`rex-crew up` or `open`", lines)
        self.assertEqual(self.members(), ["dev", "rev", "sh", "qa"])
        self.assertEqual(len(self.pane("dev")["ran"]), 1)
        self.assertNotIn("qa", self.state("demo")["crew"])
        self.assertNotIn("oc", self.state("demo")["crew"])
        self.assertEqual(self.state("demo")["recrew_pending"]["dev"]["action"], "restart")
        # --apply-pending needs Rex.
        r = self.recrew("--apply-pending", env=env, ok=False)
        self.assertEqual(r.err.count("\n"), 1, r)
        self.assertEqual(self.recrew("--apply-pending").out, "restarted dev\n")

    def test_a_rex_that_cant_run_is_one_line_and_nothing_written(self):
        before = self.snapshot()
        env = {"REX_BIN": self.path("no-rex")}
        for extra in ([], ["--dry-run"], ["--apply-pending"]):
            args = extra if extra == ["--apply-pending"] else \
                ["--plan", self.plan({"crew": [{"name": "dev", "model": "opus"}]})] + extra
            r = self.recrew(*args, env=env, ok=False)
            self.assertEqual(r.err, "rex-crew: can't run rex at %s: No such file or "
                                    "directory\n" % self.path("no-rex"))
        self.assertUnchanged(before)


class ModelCheckTest(RecrewCase):

    def test_a_model_the_plan_changes(self):
        def odd(c):
            c["crew"][0]["model"] = "my-proxy-model"  # taken with --force once
        self.edit_crew("demo", odd)
        before = self.crew_json("demo")
        keep = [{"name": "dev"}, {"name": "rev"}, {"name": "oc"}, {"name": "sh"}]
        self.recrew("--plan", self.plan({"crew": keep}), "--dry-run")
        bad = [{"name": "dev"}, {"name": "rev", "model": "opus"}, {"name": "oc"}, {"name": "sh"}]
        for args in (["--dry-run"], []):
            with self.subTest(args=args):
                r = self.recrew("--plan", self.plan({"crew": bad}), *args, ok=False)
                self.assertTrue(r.err.startswith("rex-crew: plan: rev: 'opus' isn't a model codex "
                                                 "knows"), r.err)
        new = keep + [{"name": "qa", "agent": "claude", "model": "opsu"}]
        r = self.recrew("--plan", self.plan({"crew": new}), "--dry-run", ok=False)
        self.assertTrue(r.err.startswith("rex-crew: plan: qa: 'opsu' isn't"), r.err)
        r = self.recrew("--plan", self.plan({"crew": keep, "leader": {"model": "opsu"}}),
                        "--dry-run", ok=False)
        self.assertTrue(r.err.startswith("rex-crew: plan: leader: 'opsu' isn't"), r.err)
        self.assertEqual(self.crew_json("demo"), before)
        self.recrew("--plan", self.plan({"crew": bad}), "--dry-run", "--force")
