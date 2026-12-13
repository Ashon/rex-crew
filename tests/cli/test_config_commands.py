"""Commands that only read and write crew config, run as a user would."""

import os
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class InitTest(CliCase):

    def test_a_home_crew(self):
        root = self.project_dir("demo")
        r = self.ok("init", "--name", "demo", "--crew", "dev:claude", "rev:codex", cwd=root)
        path = self.home_crew_path("demo")
        self.assertEqual(r.out, "created %s (home crew 'demo' for %s, leader claude, 2 crew)\n"
                         % (path, root))
        self.assertEqual(self.crew_json("demo"), {
            "version": 1, "project": "demo", "leader": {"agent": "claude"},
            "layout": {"leader_ratio": 0.5}, "brief": "",
            "crew": [{"name": "dev", "agent": "claude", "role": ""},
                     {"name": "rev", "agent": "codex", "role": ""}],
            "root": root})
        self.assertEqual(self.registry(), {"demo": {"root": root, "config": path}})
        self.assertEqual(self.files(root), [])  # a home crew leaves the project alone
        self.assertEqual(self.rex_calls(), [])

    def test_an_existing_crew_needs_force(self):
        root = self.init_crew()
        r = self.fails("init", "--name", "demo", cwd=root)
        self.assertEqual(r.err, "rex-crew: %s already exists (pass --force to overwrite)\n"
                         % self.home_crew_path("demo"))
        self.ok("init", "--name", "demo", "--force", cwd=root)
        self.assertEqual(self.crew_json("demo")["crew"], [])

    def test_a_repo_crew(self):
        root = self.project_dir("repo")
        r = self.ok("init", "--in-repo", "--name", "repo", "--effort", "medium", cwd=root)
        self.assertIn("(repo crew 'repo' for %s, leader claude, 0 crew)" % root, r.out)
        self.assertEqual(self.files(root), [".rex-crew/.gitignore", ".rex-crew/crew.json"])
        with open(os.path.join(root, ".rex-crew", ".gitignore")) as f:
            self.assertEqual(f.read(), "# Messages waiting for the rex-crew relay\noutbox/\n")
        cfg = self.read_json(root, ".rex-crew", "crew.json")
        self.assertEqual((cfg["project"], cfg.get("defaults")), ("repo", {"effort": "medium"}))
        self.assertEqual(self.registry()["repo"]["config"],
                         os.path.join(root, ".rex-crew", "crew.json"))


class MembersTest(CliCase):  # command path only: InitTest covers python3 FILE

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()

    def test_add_and_remove(self):
        r = self.ok("add", "docs", "--agent", "claude", "--role", "Docs", "--effort", "low",
                    cwd=self.root)
        self.assertEqual(r.out, "added crew member docs (claude). Run `rex-crew up` to start it.\n")
        self.assertEqual(self.crew_json("demo")["crew"][-1],
                         {"name": "docs", "agent": "claude", "role": "Docs", "effort": "low"})
        self.assertEqual(self.ok("remove", "docs", cwd=self.root).out, "removed docs\n")
        self.assertEqual([m["name"] for m in self.crew_json("demo")["crew"]], ["dev", "rev"])
        r = self.fails("remove", "nobody", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: no crew member named 'nobody'\n")

    def test_a_fourth_agent_gets_a_note(self):
        # A custom agent counts even though rex-crew doesn't track its session.
        cfg = self.crew_json("demo")
        cfg["agents"] = {"aider": {"start": ["aider", "--yes-always"], "session": "none"}}
        self.write_json(self.home_crew_path("demo"), cfg)
        self.ok("add", "logs", "--agent", "shell", cwd=self.root)  # a shell doesn't count
        r = self.ok("add", "pair", "--agent", "aider", cwd=self.root)  # the third agent
        self.assertEqual(r.lines(), ["added crew member pair (aider). Run `rex-crew up` to "
                                     "start it."])
        r = self.ok("add", "qa", "--agent", "codex", cwd=self.root)
        self.assertEqual(r.lines(), [
            "added crew member qa (codex). Run `rex-crew up` to start it.",
            "  note: 4 agents in the crew now. Past 3, coordination usually costs more than it "
            "adds on coding work: give each extra one its own parallel area (a directory or a "
            "worktree with --cwd), or keep the work with fewer members"])
        r = self.ok("add", "qa", "--role", "Tests", cwd=self.root)  # a change: no note
        self.assertEqual(len(r.lines()), 1)

    def test_set_effort_and_model(self):
        self.ok("add", "docs", "--agent", "claude", "--effort", "low", cwd=self.root)
        r = self.ok("set", "effort", "medium", cwd=self.root)
        self.assertEqual(r.lines(), [
            "crew default effort: medium, for crew members: dev, rev; docs keep their own. "
            "They pick it up on `rex-crew restart NAME`.",
            "  leader       claude    effort -, model -",
            "  dev          claude    effort medium (crew default), model -",
            "  rev          codex     effort medium (crew default), model -",
            "  docs         claude    effort low, model -"])
        r = self.ok("set", "model", "sonnet", "--for", "dev", cwd=self.root)
        self.assertEqual(r.lines()[0], "dev model: sonnet. It takes effect on `rex-crew restart dev`.")
        cfg = self.crew_json("demo")
        self.assertEqual(cfg["defaults"], {"effort": "medium"})
        self.assertEqual(cfg["crew"][0], {"name": "dev", "agent": "claude", "role": "",
                                          "model": "sonnet"})
        self.ok("set", "model", "default", "--for", "dev", cwd=self.root)
        self.assertNotIn("model", self.crew_json("demo")["crew"][0])

    def test_config_and_its_path(self):
        r = self.ok("config", cwd=self.root)
        self.assertEqual(r.json(), self.crew_json("demo"))  # stdout: the crew.json alone
        self.assertEqual(r.err.splitlines()[0], "# home crew, %s" % self.home_crew_path("demo"))
        self.assertIn("#   dev          claude    effort -, model -", r.err.splitlines())
        self.assertEqual(self.ok("config", "--path", cwd=self.root).out,
                         self.home_crew_path("demo") + "\n")

    def test_a_crew_is_found_by_name_from_anywhere(self):
        elsewhere = self.project_dir("elsewhere")
        self.assertEqual(self.ok("-p", "demo", "config", "--path", cwd=elsewhere).out,
                         self.home_crew_path("demo") + "\n")
        r = self.fails("config", cwd=elsewhere)
        self.assertIn("rex-crew:", r.err)

    def test_brief(self):
        r = self.ok("brief", "dev", cwd=self.root)
        self.assertEqual(r.lines()[0], "# rex-crew brief: you are crew member 'dev' of project 'demo'")
        self.assertIn("Project root: %s" % self.root, r.lines())
        self.assertIn("- rev (codex): -", r.lines())
        self.assertNotIn("- dev (claude): -", r.lines())


@both_paths
class UsageTest(CliCase):

    def test_unknown_command_and_missing_arguments(self):
        r = self.fails("nosuch", code=2)
        self.assertTrue(r.err.startswith("usage: rex-crew [-h] [-p PROJECT] COMMAND ...\n"), r)
        self.assertIn("invalid choice: 'nosuch'", r.err)
        r = self.fails("set", "effort", code=2)
        self.assertIn("the following arguments are required: value", r.err)
        self.assertEqual(r.out, "")

    def test_outside_a_crew_pane(self):
        self.assertEqual(self.ok("whoami").out, "not a rex-crew pane\n")


class NoAbbreviationsTest(CliCase):
    """Options are taken only by their full names (allow_abbrev=False), as
    the native build takes them: --proj isn't --project."""

    def test_prefixes_are_refused(self):
        root = self.init_crew()
        for args in (["--proj", "demo", "config"], ["config", "--pat"],
                     ["report", "--fr", "dev", "hi"], ["set", "effort", "high", "--fo", "dev"],
                     ["mail", "--js"]):
            with self.subTest(args=args):
                r = self.run_cli(*args, cwd=root)
                self.assertEqual(r.code, 2, r)
                self.assertTrue(r.err.startswith("usage: rex-crew"), r)
        self.assertEqual(self.mail_count(), 0)  # the report never went

    def test_full_names_still_work(self):
        root = self.init_crew()
        self.ok("--project", "demo", "config", "--path", cwd=root)
        self.ok("report", "--from", "dev", "hi", cwd=root)
        self.assertEqual(self.mail_count(), 1)

    def mail_count(self):
        path = os.path.join(self.state_home, "projects", "demo.mail.jsonl")
        if not os.path.exists(path):
            return 0
        with open(path) as f:
            return len(f.read().splitlines())


if __name__ == "__main__":
    unittest.main()
