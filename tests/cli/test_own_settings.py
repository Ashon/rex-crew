"""What `config` says an agent falls back to when the crew sets no effort or
model: Claude Code's settings files, Codex's config.toml, OpenCode's config,
read as agent_own_default() reads them. A file that can't be used is no
setting, never an error."""

import os
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class OwnSettingsTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew(crew=("dev:claude", "rev:codex", "oc:opencode", "sh:shell"))
        self.user = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json")
        self.toml = os.path.join(self.env["CODEX_HOME"], "config.toml")
        self.opencode = os.path.join(self.env["XDG_CONFIG_HOME"], "opencode")

    def rows(self, **env):
        """config's "effort ..., model ..." for each pane, by name."""
        r = self.ok("config", cwd=self.root, env=env)
        lines = r.err.splitlines()
        self.assertEqual(lines[0], "# home crew, %s" % self.home_crew_path("demo"))
        return {l[4:16].strip(): l[27:] for l in lines[1:]}

    def write_bytes(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)

    def test_nothing_set(self):
        self.assertEqual(self.rows(), dict.fromkeys(("leader", "dev", "rev", "oc", "sh"),
                                                    "effort -, model -"))

    def test_claudes_files_in_order(self):
        team = os.path.join(self.root, ".claude", "settings.json")
        local = os.path.join(self.root, ".claude", "settings.local.json")
        self.write_json(self.user, {"effortLevel": "high", "model": "opus"})
        want = "effort high (from %s), model opus (from %s)" % (self.user, self.user)
        rows = self.rows()
        self.assertEqual((rows["leader"], rows["dev"]), (want, want))
        self.assertEqual((rows["rev"], rows["sh"]), ("effort -, model -",) * 2)
        self.write_json(team, {"effortLevel": "low"})
        self.assertEqual(self.rows()["dev"],
                         "effort low (from %s), model opus (from %s)" % (team, self.user))
        # An empty value is no value: the next file's counts.
        self.write_json(local, {"model": "haiku", "effortLevel": ""})
        self.assertEqual(self.rows()["dev"],
                         "effort low (from %s), model haiku (from %s)" % (team, local))

    def test_the_crews_own_setting_comes_first(self):
        self.write_json(self.user, {"effortLevel": "high", "model": "opus"})
        def change(c):
            c["crew"][0]["effort"] = "max"
            c["defaults"] = {"model": {"claude": "sonnet"}}
        self.edit_crew("demo", change)
        rows = self.rows()
        self.assertEqual(rows["dev"], "effort max, model sonnet (crew default)")
        self.assertEqual(rows["leader"], "effort high (from %s), model opus (from %s)"
                         % (self.user, self.user))

    def test_values_that_arent_text(self):
        for value in (5, True, None, ["high"], {"a": 1}, "", 1.5):
            with self.subTest(value=value):
                self.write_json(self.user, {"effortLevel": value, "model": value})
                self.assertEqual(self.rows()["dev"], "effort -, model -")

    def test_files_that_cant_be_used(self):
        team = os.path.join(self.root, ".claude", "settings.json")
        self.write_json(self.user, {"effortLevel": "high"})
        want = "effort high (from %s), model -" % self.user
        for data in (b"{not json", b'{"effortLevel": "a\xffb"}', b'["effortLevel"]', b'"low"',
                     b"", b"null"):
            with self.subTest(data=data):
                self.write_bytes(team, data)
                self.assertEqual(self.rows()["dev"], want)
        os.remove(team)
        os.mkdir(team)   # a folder where the file would be
        self.assertEqual(self.rows()["dev"], want)

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_a_file_that_cant_be_read(self):
        self.write_json(self.user, {"effortLevel": "high"})
        os.chmod(self.user, 0)
        self.addCleanup(os.chmod, self.user, 0o600)
        self.write_bytes(self.toml, b'model = "gpt-6"\n')
        os.chmod(self.toml, 0)
        self.addCleanup(os.chmod, self.toml, 0o600)
        rows = self.rows()
        self.assertEqual((rows["dev"], rows["rev"]), ("effort -, model -",) * 2)

    def test_the_home_folder_as_a_tilde(self):
        mine = os.path.join(self.home, ".claude", "settings.json")
        self.write_json(mine, {"effortLevel": "high"})
        # No CLAUDE_CONFIG_DIR: ~/.claude.
        self.assertEqual(self.rows(CLAUDE_CONFIG_DIR="")["dev"],
                         "effort high (from ~/.claude/settings.json), model -")
        # A member's own folder, written with a tilde or from the root.
        self.write_json(os.path.join(self.home, "w", ".claude", "settings.local.json"),
                        {"model": "opus"})
        self.write_json(os.path.join(self.root, "sub", ".claude", "settings.json"),
                        {"model": "haiku"})
        for cwd, where in (("~/w", "~/w/.claude/settings.local.json"),
                           ("sub", os.path.join(self.root, "sub", ".claude", "settings.json")),
                           ("sub/../sub/.", os.path.join(self.root, "sub", ".claude",
                                                         "settings.json"))):
            with self.subTest(cwd=cwd):
                self.edit_crew("demo", lambda c: c["crew"][0].update(cwd=cwd))
                self.assertEqual(self.rows()["dev"].partition(", ")[2],
                                 "model %s (from %s)" % ("opus" if "~" in cwd else "haiku", where))

    def test_codexs_config(self):
        at = " (from %s)" % self.toml
        for text, effort, model in (
                (b'model = "gpt-6"\nmodel_reasoning_effort = "high"\n', "high", "gpt-6"),
                (b'  model="gpt-6"   # mine\n', None, "gpt-6"),
                (b'model\t=\t"t" #\n', None, "t"),
                (b"model = 'gpt-6'\n", None, None),          # only double quotes
                (b"model = gpt-6\n", None, None),
                (b'model = "a" b\n', None, None),
                (b'model = "a""\n', None, None),
                (b'model_provider = "x"\n', None, None),
                (b'xmodel = "x"\n', None, None),
                (b'model = ""\nmodel = "later"\n', None, "later"),  # empty: not set
                (b'model = "one"\nmodel = "two"\n', None, "one"),
                # Only the top: a [table] ends it.
                (b'[profiles.x]\nmodel = "gpt-6"\n', None, None),
                (b'model_reasoning_effort = "low"\n  [t]\nmodel = "gpt-6"\n', "low", None),
                (b'# [not a table]\nmodel = "gpt-6"\n', None, "gpt-6"),
                # Lines as str.splitlines() ends them; spaces as str.isspace() has them.
                (b'model = "gpt-6"\r\nmodel_reasoning_effort = "low"\r\n', "low", "gpt-6"),
                (b'model = "gpt-6"\rmodel_reasoning_effort = "low"', "low", "gpt-6"),
                (b'model = "x"\x0cmodel_reasoning_effort = "low"\n', "low", "x"),
                ('model = "x" model_reasoning_effort = "low"\n'.encode(), "low", "x"),
                (b'model = "x"\x1fmodel_reasoning_effort = "low"\n', None, None),
                (' model　=\x1f"nb"\n'.encode(), None, "nb"),
                ('﻿model = "bom"\n'.encode(), None, None),
                ('model = "모델"\n'.encode(), None, "모델"),
                # Bytes that aren't UTF-8 are replaced, not refused.
                (b'# \xff\nmodel = "gpt-6"\n', None, "gpt-6"),
                (b'model = "a\xffb"\n', None, "a�b"),
                (b"", None, None)):
            with self.subTest(text=text):
                self.write_bytes(self.toml, text)
                self.assertEqual(self.rows()["rev"], "effort %s, model %s" % (
                    effort + at if effort else "-", model + at if model else "-"))
        os.remove(self.toml)
        os.mkdir(self.toml)
        self.assertEqual(self.rows()["rev"], "effort -, model -")

    def test_codexs_home(self):
        mine = os.path.join(self.home, ".codex", "config.toml")
        self.write_bytes(mine, b'model = "gpt-6"\n')
        self.assertEqual(self.rows()["rev"], "effort -, model -")
        self.assertEqual(self.rows(CODEX_HOME="")["rev"],
                         "effort -, model gpt-6 (from ~/.codex/config.toml)")

    def test_opencodes_config(self):
        first = os.path.join(self.opencode, "opencode.json")
        second = os.path.join(self.opencode, "config.json")
        self.write_json(second, {"model": "a/b", "effort": "high", "effortLevel": "high"})
        # OpenCode takes no effort: none is looked for.
        self.assertEqual(self.rows()["oc"], "effort -, model a/b (from %s)" % second)
        self.write_json(first, {"model": 5})
        self.assertEqual(self.rows()["oc"], "effort -, model a/b (from %s)" % second)
        self.write_json(first, {"model": "c/d"})
        self.assertEqual(self.rows()["oc"], "effort -, model c/d (from %s)" % first)
        mine = os.path.join(self.home, ".config", "opencode", "opencode.json")
        self.write_json(mine, {"model": "e/f"})
        self.assertEqual(self.rows(XDG_CONFIG_HOME="")["oc"],
                         "effort -, model e/f (from ~/.config/opencode/opencode.json)")

    def test_which_program_an_agent_is(self):
        """By the agent's name, else by the program its preset starts."""
        self.write_json(self.user, {"model": "opus"})
        self.write_bytes(self.toml, b'model = "gpt-6"\n')
        self.write_json(os.path.join(self.opencode, "opencode.json"), {"model": "c/d"})
        claude, codex, oc = ("model %s (from %s)" % pair for pair in (
            ("opus", self.user), ("gpt-6", self.toml),
            ("c/d", os.path.join(self.opencode, "opencode.json"))))
        for agent, start, want in (
                ("claude-fast", ["claude", "--fast"], claude),
                ("mine", ["/opt/bin/codex-nightly", "x"], codex),
                ("mine", ["bin/opencode"], oc),
                ("mine", ["claude"], claude),
                ("codex-x", ["claude"], codex),            # the name first
                ("mine", ["claudette"], "model -"),
                ("claudette", ["run"], "model -"),
                ("mine", ["env", "claude"], "model -"),
                ("mine", [5, "claude"], "model -"),
                ("mine", "claude", "model -"),
                ("mine", [], "model -"),
                # Nobody defined it: by its name alone.
                ("codex-none", None, codex),
                ("nobody", None, "model -")):
            with self.subTest(agent=agent, start=start):
                def change(c):
                    c["crew"][0]["agent"] = agent
                    c["agents"] = {} if start is None else {agent: {"start": start}}
                self.edit_crew("demo", change)
                row = self.rows()["dev"]
                # A start that isn't a list of words takes no effort or model.
                self.assertEqual(row.partition(", ")[2], want)


if __name__ == "__main__":
    unittest.main()
