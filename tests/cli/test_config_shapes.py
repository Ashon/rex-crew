"""crew.json fields of another type than rex-crew writes, where `config` and
`set` read them: "agents" and its entries, a preset's argv, effort levels and
flags, a member's "args". Each was a traceback before phase 2 part 1a. They
read as not given: what refuses a field is the command that needs it (a
pane's start), not every command that loads the crew."""

import unittest

from cli.harness import CliCase, both_paths


def row(name, agent, effort="-", model="-"):
    return "%-12s %-9s effort %s, model %s" % (name, agent, effort, model)


@both_paths
class ConfigShapesTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew(crew=("dev:claude", "rev:codex", "sh:shell"))
        self.edit_crew("demo", lambda c: c["crew"][0].update(
            effort="max", args=["--model", "haiku", "--effort=low"]))
        self.base = self.crew_json("demo")

    def summary(self, **change):
        """config's lines about each pane, with these keys changed."""
        cfg = dict(self.base, **change)
        self.write_json(self.home_crew_path("demo"), cfg)
        r = self.ok("config", cwd=self.root)
        self.assertEqual(r.json(), cfg)   # stdout: the file as it is, whatever its shapes
        lines = r.err.splitlines()
        self.assertEqual(lines[0], "# home crew, %s" % self.home_crew_path("demo"))
        return [l[4:] for l in lines[1:]]

    def rows(self, dev):
        return [row("leader", "claude"), dev, row("rev", "codex"), row("sh", "shell")]

    def with_args(self, args):
        return self.summary(crew=[dict(self.base["crew"][0], args=args)] + self.base["crew"][1:])

    OVERRIDDEN = row("dev", "claude", "max (overridden by args)")
    PLAIN = row("dev", "claude", "max")

    def test_as_written(self):
        self.assertEqual(self.summary(), self.rows(self.OVERRIDDEN))

    def test_agents_that_arent_an_object(self):
        for agents in (["claude"], "claude", 7, True, 1.5):
            with self.subTest(agents=agents):
                self.assertEqual(self.summary(agents=agents), self.rows(self.OVERRIDDEN))

    def test_an_agent_that_isnt_an_object(self):
        for entry in ("claude", 5, ["claude"], True):
            with self.subTest(entry=entry):
                self.assertEqual(self.summary(agents={"claude": entry, "codex": entry}),
                                 self.rows(self.OVERRIDDEN))

    def test_preset_fields_of_another_type(self):
        for preset in ({"start": "claude"}, {"start": 5}, {"start": [5, "claude"]},
                       {"start": {"a": 1}}, {"resume": 5, "resume_last": "x"},
                       {"efforts": 5}, {"efforts": "low"}, {"efforts": {"low": 1}},
                       {"effort_args": "x", "model_args": 5}):
            with self.subTest(preset=preset):
                self.assertEqual(self.summary(agents={"claude": preset}),
                                 self.rows(self.OVERRIDDEN))
        # Flags that aren't a list of strings name no flag: nothing in "args" overrides.
        for flags in ({"a": 1}, "--effort", 5, [5, None]):
            with self.subTest(flags=flags):
                self.assertEqual(self.summary(agents={"claude": {"effort_flags": flags}}),
                                 self.rows(self.PLAIN))
        # In a list, the strings count.
        self.assertEqual(self.summary(agents={"claude": {"effort_flags": [5, "--effort"]}}),
                         self.rows(self.OVERRIDDEN))

    def test_effort_levels_keep_their_strings(self):
        self.summary(agents={"claude": {"efforts": ["low", 7, "max", None]}})
        r = self.fails("set", "effort", "high", "--for", "dev", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: claude takes effort low, max, not 'high'\n")
        self.summary(agents={"claude": {"efforts": 5}})    # no levels: any is taken
        self.ok("set", "effort", "anything", "--for", "dev", cwd=self.root)

    def test_member_args_of_another_type(self):
        for args in ("--effort=low", 5, {"--effort": "low"}, True, None, [5, None, ["--effort"]]):
            with self.subTest(args=args):
                self.assertEqual(self.with_args(args), self.rows(self.PLAIN))
        self.assertEqual(self.with_args([5, "--model", None, "--effort=x"]),
                         self.rows(self.OVERRIDDEN))
        # set says what it read, and leaves "args" as it found them.
        self.with_args("--effort=low")
        r = self.ok("set", "effort", "high", "--for", "dev", cwd=self.root)
        self.assertEqual(r.lines()[0], "dev effort: high. It takes effect on `rex-crew restart dev`.")
        self.assertEqual(self.crew_json("demo")["crew"][0]["args"], "--effort=low")


if __name__ == "__main__":
    unittest.main()
