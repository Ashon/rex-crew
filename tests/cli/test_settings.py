"""Effort and model settings as `set`, `add`, `init` and `config` show and
write them. Converted from SettingsCliTest, SettingsDefaultsTest and
SettingsModelPerAgentTest (the parts visible through the CLI)."""

import os
import unittest

from cli.harness import CliCase


class SettingsCliCase(CliCase):
    def project_with(self, crew, defaults=None, leader=None, agents=None, name="proj"):
        """A repo crew in its own folder; returns the folder."""
        root = self.project_dir(name)
        cfg = {"project": name, "leader": leader or {"agent": "claude"}, "crew": crew}
        if defaults is not None:
            cfg["defaults"] = defaults
        if agents:
            cfg["agents"] = agents
        self.write_json(os.path.join(root, ".rex-crew", "crew.json"), cfg)
        return root

    def cfg(self, root):
        return self.read_json(root, ".rex-crew", "crew.json")

    def summary(self, root):
        """config's per-pane settings lines (stderr), as one text."""
        return self.ok("-p", root, "config").err


class SettingsDefaultsTest(SettingsCliCase):
    def test_member_overrides_the_default(self):
        root = self.project_with([{"name": "a", "agent": "claude"},
                                  {"name": "b", "agent": "claude", "effort": "max"}],
                                 defaults={"effort": "medium", "model": "sonnet"})
        text = self.summary(root)
        self.assertRegex(text, r"#\s+a\s+claude\s+effort medium \(crew default\), "
                               r"model sonnet \(crew default\)")
        self.assertRegex(text, r"#\s+b\s+claude\s+effort max, model sonnet \(crew default\)")

    def test_defaults_skip_the_leader(self):
        root = self.project_with([], defaults={"effort": "medium"},
                                 leader={"agent": "claude", "model": "opus"})
        self.assertRegex(self.summary(root), r"#\s+leader\s+claude\s+effort -, model opus")

    def test_a_raw_arg_wins(self):
        root = self.project_with([{"name": "b", "agent": "claude", "effort": "low",
                                   "model": "opus", "args": ["--effort=high", "--model", "x"]}])
        text = self.summary(root)
        self.assertRegex(text, r"#\s+b\s+claude\s+effort low \(overridden by args\), "
                               r"model opus \(overridden by args\)")

    def test_validation(self):
        for bad in ({"defaults": []}, {"defaults": {"effort": 3}},
                    {"leader": {"agent": "claude", "model": ""}}):
            cfg = {"project": "proj", "crew": []}
            cfg.update(bad)
            root = self.project_dir("proj")
            self.write_json(os.path.join(root, ".rex-crew", "crew.json"), cfg)
            r = self.fails("-p", root, "config")
            self.assertTrue(r.err.startswith("rex-crew: "), r)

    def test_summary(self):
        root = self.project_with([{"name": "a", "agent": "claude"},
                                  {"name": "o", "agent": "opencode", "effort": "high"},
                                  {"name": "r", "agent": "claude", "args": ["--effort", "low"]}],
                                 defaults={"effort": "medium"})
        text = self.summary(root)
        self.assertRegex(text, r"leader\s+claude\s+effort -, model -")
        self.assertIn("effort medium (crew default)", text)
        self.assertIn("effort high (ignored by opencode)", text)
        self.assertIn("effort medium (crew default) (overridden by args)", text)


class SettingsModelPerAgentTest(SettingsCliCase):
    def mixed(self, defaults=None, leader="claude"):
        return self.project_with([{"name": "c1", "agent": "claude"},
                                  {"name": "c2", "agent": "claude", "model": "haiku"},
                                  {"name": "x1", "agent": "codex"}],
                                 defaults=defaults, leader={"agent": leader})

    def test_a_default_model_reaches_only_its_agent(self):
        text = self.summary(self.mixed({"model": {"claude": "opus", "codex": "gpt-6"}}))
        self.assertRegex(text, r"#\s+c1\s+claude\s+effort -, model opus \(crew default\)")
        self.assertRegex(text, r"#\s+c2\s+claude\s+effort -, model haiku\n")
        self.assertRegex(text, r"#\s+x1\s+codex\s+effort -, model gpt-6 \(crew default\)")
        text = self.summary(self.mixed({"model": {"claude": "opus"}}))
        self.assertRegex(text, r"#\s+x1\s+codex\s+effort -, model -")  # never a claude model

    def test_an_old_flat_default_counts_for_the_leaders_agent(self):
        text = self.summary(self.mixed({"model": "opus"}))
        self.assertRegex(text, r"#\s+c1\s+claude\s+effort -, model opus")
        self.assertRegex(text, r"#\s+x1\s+codex\s+effort -, model -")
        text = self.summary(self.mixed({"model": "gpt-6"}, leader="codex"))
        self.assertRegex(text, r"#\s+x1\s+codex\s+effort -, model gpt-6")
        self.assertRegex(text, r"#\s+c1\s+claude\s+effort -, model -")

    def test_validation(self):
        for bad in ({"model": {"claude": ""}}, {"model": {"claude": 3}}, {"model": []}):
            root = self.project_with([], defaults=bad)
            self.fails("-p", root, "config")
        self.ok("-p", self.project_with([], defaults={"model": {"claude": "opus"}}), "config")

    def test_set_model_says_who_it_reaches(self):
        root = self.mixed()
        r = self.ok("-p", root, "set", "model", "opus")
        self.assertIn("crew default model: opus, for claude members: c1; c2 keep their own",
                      r.out)
        self.assertEqual(self.cfg(root)["defaults"], {"model": {"claude": "opus"}})
        r = self.ok("-p", root, "set", "model", "gpt-6", "--agent", "codex")
        self.assertIn("for codex members: x1", r.out)
        self.assertEqual(self.cfg(root)["defaults"]["model"], {"claude": "opus", "codex": "gpt-6"})
        self.ok("-p", root, "set", "model", "default", "--agent", "claude")
        self.assertEqual(self.cfg(root)["defaults"]["model"], {"codex": "gpt-6"})
        self.ok("-p", root, "set", "model", "default", "--agent", "codex")
        self.assertNotIn("defaults", self.cfg(root))

    def test_set_model_upgrades_an_old_flat_default(self):
        root = self.mixed({"model": "opus"})
        self.ok("-p", root, "set", "model", "gpt-6", "--agent", "codex")
        self.assertEqual(self.cfg(root)["defaults"]["model"], {"claude": "opus", "codex": "gpt-6"})

    def test_set_model_refusals_and_notes(self):
        root = self.mixed()
        r = self.fails("-p", root, "set", "model", "x", "--agent", "opencode")
        self.assertIn("opencode has no model option", r.err)
        r = self.fails("-p", root, "set", "model", "x", "--agent", "nope")
        self.assertIn("unknown agent 'nope'", r.err)
        r = self.fails("-p", root, "set", "model", "m", "--agent", "shell")
        self.assertIn("shell has no model option", r.err)
        r = self.fails("-p", root, "set", "effort", "high", "--agent", "codex")
        self.assertIn("--agent goes with model", r.err)
        r = self.fails("-p", root, "set", "model", "x", "--for", "c1", "--agent", "codex")
        self.assertIn("--for already names who", r.err)
        self.assertNotIn("defaults", self.cfg(root))

    def test_effort_default_checked_against_the_leader_too(self):
        root = self.project_with([], leader={"agent": "claude"}, name="lone")
        r = self.fails("-p", root, "set", "effort", "hihg")
        self.assertIn("no agent of this crew takes effort 'hihg'", r.err)
        self.assertNotIn("defaults", self.cfg(root))
        # Taken by some agent: kept, with a note for the others.
        r = self.ok("-p", self.mixed(), "set", "effort", "ultra")
        self.assertIn("claude doesn't take effort 'ultra'", r.out)
        # A shell-only crew has nothing to check against: kept.
        shell = self.project_with([{"name": "t", "agent": "shell"}], leader={"agent": "shell"},
                                  name="sh")
        self.ok("-p", shell, "set", "effort", "anything")


class MachineDefaultsTest(SettingsCliCase):
    """`set ... --machine`: this machine's defaults in config.json, for every
    crew: "defaults" for crew members (after the crew's own), "leader" for
    leaders (after the leader's own)."""

    def machine(self):
        path = os.path.join(self.config_home, "config.json")
        return self.read_json(path) if os.path.exists(path) else None

    def test_set_outside_any_crew(self):
        r = self.ok("set", "model", "opus", "--machine", cwd=self.path("."))
        self.assertEqual(r.out, "machine default model: opus, for claude crew members of every "
                                "crew on this machine (%s), where the crew and the member set "
                                "none. Running agents pick it up when they restart.\n"
                         % os.path.join(self.config_home, "config.json"))
        self.assertEqual(self.machine(), {"defaults": {"model": {"claude": "opus"}}})
        self.ok("set", "model", "gpt-6", "--machine", "--agent", "codex")
        self.ok("set", "effort", "high", "--machine")
        self.ok("set", "model", "opus", "--machine", "--for", "leader")
        self.ok("set", "effort", "max", "--for", "leader", "--machine")
        self.assertEqual(self.machine(), {
            "defaults": {"model": {"claude": "opus", "codex": "gpt-6"}, "effort": "high"},
            "leader": {"model": {"claude": "opus"}, "effort": "max"}})

    def test_the_order(self):
        self.ok("set", "model", "opus", "--machine")
        self.ok("set", "effort", "high", "--machine")
        self.ok("set", "model", "sonnet", "--machine", "--for", "leader")
        root = self.project_with([{"name": "a", "agent": "claude"},
                                  {"name": "b", "agent": "claude", "model": "haiku"},
                                  {"name": "c", "agent": "codex"}])
        text = self.summary(root)
        self.assertRegex(text, r"#\s+leader\s+claude\s+effort -, model sonnet \(machine default\)")
        self.assertRegex(text, r"#\s+a\s+claude\s+effort high \(machine default\), "
                               r"model opus \(machine default\)")
        self.assertRegex(text, r"#\s+b\s+claude\s+effort high \(machine default\), model haiku")
        self.assertRegex(text, r"#\s+c\s+codex\s+effort high \(machine default\), model -")
        # A crew default wins over the machine's.
        self.ok("-p", root, "set", "model", "fable")
        self.assertRegex(self.summary(root), r"#\s+a\s+claude\s+effort high \(machine "
                                             r"default\), model fable \(crew default\)")

    def test_clearing_keeps_the_rest(self):
        self.ok("statusline", "--set-base", "show", "--machine")
        self.ok("set", "model", "opus", "--machine")
        self.ok("set", "model", "gpt-6", "--machine", "--agent", "codex")
        self.ok("set", "model", "default", "--machine")
        self.assertEqual(self.machine(), {"statusline": {"base": "show"},
                                          "defaults": {"model": {"codex": "gpt-6"}}})
        r = self.ok("set", "model", "default", "--machine", "--agent", "codex")
        self.assertIn("model: cleared,", r.out)
        self.assertEqual(self.machine(), {"statusline": {"base": "show"}})

    def test_refusals_and_notes(self):
        for args, error in (
                (["model", "opus", "--for", "dev"], "--machine sets this machine's default for "
                                                    "crew members, or with --for leader"),
                (["effort", "high", "--agent", "codex"], "--agent goes with model"),
                (["effort", "loud"], "no agent takes effort 'loud' (claude: low, medium"),
                (["model", "x", "--agent", "opencode"], "opencode has no model option")):
            with self.subTest(args=args):
                r = self.fails("set", *args, "--machine")
                self.assertIn(error, r.err)
        self.assertIsNone(self.machine())
        r = self.ok("set", "effort", "ultra", "--machine")
        self.assertIn("note: claude doesn't take effort 'ultra'; its agents start without it",
                      r.out)
        r = self.ok("set", "model", "m", "--machine", "--agent", "mine")
        self.assertIn("note: mine isn't a built-in agent; it reaches the crews that define it",
                      r.out)

    def test_a_file_that_isnt_an_object_is_left_alone(self):
        path = os.path.join(self.config_home, "config.json")
        os.makedirs(self.config_home, exist_ok=True)
        with open(path, "w") as f:
            f.write("[1]")
        r = self.fails("set", "model", "opus", "--machine")
        self.assertEqual(r.err, "rex-crew: %s isn't a JSON object; fix or remove %s\n"
                         % (path, path))
        with open(path) as f:
            self.assertEqual(f.read(), "[1]")


class SettingsCliTest(SettingsCliCase):
    def setUp(self):
        super().setUp()
        self.root = self.project_with([{"name": "dev", "agent": "claude"},
                                       {"name": "cx", "agent": "codex"},
                                       {"name": "oc", "agent": "opencode"}])

    def crew(self):
        return self.cfg(self.root)["crew"]

    def test_add_sets_and_clears(self):
        r = self.ok("-p", self.root, "add", "dev", "--effort", "medium", "--model", "sonnet")
        self.assertIn("takes effect on `rex-crew restart dev`", r.out)
        self.assertEqual((self.crew()[0]["effort"], self.crew()[0]["model"]), ("medium", "sonnet"))
        self.ok("-p", self.root, "add", "dev", "--effort", "default")
        self.assertNotIn("effort", self.crew()[0])
        self.assertEqual(self.crew()[0]["model"], "sonnet")
        r = self.ok("-p", self.root, "add", "new1", "--effort", "high")
        self.assertIn("Run `rex-crew up`", r.out)
        self.assertEqual(self.crew()[-1]["effort"], "high")

    def test_add_validates_per_agent(self):
        r = self.fails("-p", self.root, "add", "dev", "--effort", "ultra")
        self.assertIn("claude takes effort low, medium, high, xhigh, max", r.err)
        self.ok("-p", self.root, "add", "cx", "--effort", "ultra")
        r = self.ok("-p", self.root, "add", "oc", "--effort", "high")
        self.assertIn("note: opencode has no effort option", r.out)
        # Switching agent re-checks a kept setting.
        r = self.fails("-p", self.root, "add", "cx", "--agent", "claude")
        self.assertIn("not 'ultra'", r.err)
        self.assertEqual(self.crew()[1]["agent"], "codex")

    def test_add_warns_about_raw_args(self):
        self.ok("-p", self.root, "add", "dev", "--arg=--effort", "--arg=low")
        r = self.ok("-p", self.root, "add", "dev", "--effort", "high")
        self.assertIn('"args" sets the effort too (--effort)', r.out)

    def test_set_default_leader_and_member(self):
        r = self.ok("-p", self.root, "set", "effort", "medium")
        self.assertEqual(self.cfg(self.root)["defaults"], {"effort": "medium"})
        self.assertIn("crew default effort: medium", r.out)
        self.assertIn("note: opencode has no effort option", r.out)
        self.assertRegex(r.out, r"dev\s+claude\s+effort medium \(crew default\)")
        r = self.ok("-p", self.root, "set", "model", "opus", "--for", "leader")
        self.assertEqual(self.cfg(self.root)["leader"]["model"], "opus")
        self.assertIn("a running leader is not changed", r.out)
        r = self.ok("-p", self.root, "set", "effort", "max", "--for", "dev")
        self.assertEqual(self.crew()[0]["effort"], "max")
        self.assertIn("restart dev", r.out)
        # A crew-wide level one agent doesn't take is a note, not an error.
        r = self.ok("-p", self.root, "set", "effort", "ultra")
        self.assertIn("claude doesn't take effort 'ultra'", r.out)
        self.ok("-p", self.root, "set", "effort", "default")
        self.ok("-p", self.root, "set", "model", "default")
        self.assertNotIn("defaults", self.cfg(self.root))  # emptied defaults go away
        r = self.fails("-p", self.root, "set", "effort", "low", "--for", "nobody")
        self.assertIn("no crew member 'nobody'", r.err)
        self.fails("-p", self.root, "set", "effort", "nope", "--for", "leader")

    def test_config_shows_effective_settings(self):
        self.ok("-p", self.root, "set", "effort", "medium")
        r = self.ok("-p", self.root, "config")
        r.json()  # stdout stays JSON
        self.assertRegex(r.err, r"#\s+dev\s+claude\s+effort medium \(crew default\), model -")

    def test_init_sets_defaults(self):
        root = self.project_dir("eff")
        r = self.ok("init", "--root", root, "--name", "eff", "--crew", "a:claude",
                    "--effort", "high", "--model", "sonnet")
        self.assertEqual(self.crew_json("eff")["defaults"],
                         {"effort": "high", "model": {"claude": "sonnet"}})
        self.assertIn("default model sonnet for claude members: a", r.out)

    def test_an_undefined_agent_doesnt_break_config_or_set(self):
        root = self.project_with([{"name": "u", "agent": "ghost", "effort": "high"},
                                  {"name": "c", "agent": "claude"}],
                                 leader={"agent": "phantom"}, name="odd")
        r = self.ok("-p", root, "config")
        self.assertEqual(r.json()["crew"][0]["agent"], "ghost")  # JSON still printed
        self.assertRegex(r.err, r"u\s+ghost\s+effort high \(agent not defined\)")
        r = self.ok("-p", root, "set", "effort", "medium")
        self.assertEqual(self.cfg(root)["defaults"], {"effort": "medium"})
        self.assertRegex(r.out, r"c\s+claude\s+effort medium \(crew default\)")
        self.ok("-p", root, "set", "model", "sonnet", "--for", "c")

    def test_init_with_an_unknown_leader_agent_and_defaults(self):
        root = self.project_dir("foo1")
        r = self.ok("init", "--root", root, "--name", "foo1", "--leader", "foo",
                    "--effort", "high", "--model", "m1")
        self.assertIn("'foo' is not a built-in agent", r.err)  # a note, as without --effort
        self.assertEqual(self.crew_json("foo1")["defaults"],
                         {"effort": "high", "model": {"foo": "m1"}})

    def test_init_refuses_an_effort_no_agent_takes(self):
        root = self.project_dir("typo")
        r = self.fails("init", "--root", root, "--name", "typo", "--effort", "hihg")
        self.assertIn("no agent of this crew takes effort 'hihg' (claude: low, medium", r.err)
        self.assertFalse(os.path.exists(self.home_crew_path("typo")))  # nothing written
        self.assertEqual(self.rex_calls(), [])



class ModelCheckTest(SettingsCliCase):
    """A model Claude Code or Codex doesn't seem to know is refused unless
    --force: by set (a member, the leader, a crew default, the machine) and
    by recrew (only for a model the plan changes)."""

    WHY = ("'opsu' isn't a model claude knows: it takes an alias (opus, sonnet, haiku, fable, "
           "opusplan; each may end in [1m]) or a model id such as claude-opus-5-5; check "
           "the name, or pass --force to use it anyway (a model the agent doesn't have fails "
           "when it starts)")

    def test_set(self):
        root = self.project_with([{"name": "a", "agent": "claude"},
                                  {"name": "c", "agent": "codex"}])
        before = self.cfg(root)
        for args in (["--for", "a"], ["--for", "leader"], [], ["--agent", "claude"]):
            with self.subTest(args=args):
                r = self.fails("set", "model", "opsu", *args, cwd=root, code=1)
                self.assertEqual(r.err, "rex-crew: %s\n" % self.WHY)
        r = self.fails("set", "model", "opsu", "--machine", cwd=root, code=1)
        self.assertEqual(r.err, "rex-crew: %s\n" % self.WHY)
        r = self.fails("set", "model", "opus", "--for", "c", cwd=root, code=1)
        self.assertTrue(r.err.startswith("rex-crew: 'opus' isn't a model codex knows: it takes an "
                                         "OpenAI model id such as gpt-5.5"), r.err)
        self.assertEqual(self.cfg(root), before)
        self.assertFalse(os.path.exists(os.path.join(self.config_home, "config.json")))
        self.ok("set", "model", "opsu", "--for", "a", "--force", cwd=root)
        self.ok("set", "model", "local-llm", "--for", "c", "--force", cwd=root)
        self.ok("set", "model", "claude-opus-5-6[1m]", "--for", "leader", cwd=root)
        self.ok("set", "model", "o4-mini", "--agent", "codex", cwd=root)
        self.ok("set", "model", "default", "--for", "a", cwd=root)  # clearing is never checked
        cfg = self.cfg(root)
        self.assertEqual((cfg["crew"][1]["model"], cfg["leader"]["model"],
                          cfg["defaults"]["model"]), ("local-llm", "claude-opus-5-6[1m]",
                                                      {"codex": "o4-mini"}))
        self.assertNotIn("model", cfg["crew"][0])

    def test_add_and_init(self):
        root = self.project_with([{"name": "a", "agent": "claude", "model": "opus"}])
        before = self.cfg(root)
        r = self.fails("add", "b", "--model", "opsu", cwd=root, code=1)
        self.assertEqual(r.err, "rex-crew: %s\n" % self.WHY)
        # An agent change that keeps a model the new agent doesn't know.
        r = self.fails("add", "a", "--agent", "codex", cwd=root, code=1)
        self.assertTrue(r.err.startswith("rex-crew: 'opus' isn't a model codex knows"), r.err)
        self.assertEqual(self.cfg(root), before)
        self.ok("add", "a", "--agent", "codex", "--model", "gpt-5.5", cwd=root)
        self.ok("add", "b", "--model", "opsu", "--force", cwd=root)
        self.ok("add", "c", "--agent", "codex", "--role", "x", cwd=root)  # no model: nothing to check
        self.assertEqual([m.get("model") for m in self.cfg(root)["crew"]],
                         ["gpt-5.5", "opsu", None])
        here = self.project_dir("fresh")
        r = self.fails("init", "--root", here, "--name", "fresh", "--model", "opsu", code=1)
        self.assertEqual(r.err, "rex-crew: %s\n" % self.WHY)
        self.assertFalse(os.path.exists(self.home_crew_path("fresh")))
        self.ok("init", "--root", here, "--name", "fresh", "--model", "opsu", "--force")
        self.assertEqual(self.crew_json("fresh")["defaults"], {"model": {"claude": "opsu"}})
        r = self.fails("init", "--root", self.project_dir("cx"), "--name", "cx", "--leader",
                       "codex", "--model", "sonnet", code=1)
        self.assertTrue(r.err.startswith("rex-crew: 'sonnet' isn't a model codex knows"), r.err)

    def test_a_custom_agent_is_never_checked(self):
        root = self.project_with([{"name": "m", "agent": "mine"}],
                                 agents={"mine": {"start": ["mine"], "model_args": ["-m", "{model}"]}})
        self.ok("set", "model", "whatever-1", "--for", "m", cwd=root)


if __name__ == "__main__":
    unittest.main()
