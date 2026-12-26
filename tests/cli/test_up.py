"""`up`: the panes it opens beside this one (the layout Rex is asked for,
the environment each pane gets), leading from a second tab, panes started
again, the crew status line in the project's Claude Code settings, and
--lead. The first `up` from a shell is in test_write_commands.py."""

import json
import os
import subprocess
import unittest

from cli.harness import target, usage_error_key
from cli.test_write_commands import FakeTabCase

FLAVOR = "com.superlogical.terminal.shell"
SETTINGS = os.path.join(".claude", "settings.local.json")
SHELL = {"foreground": {"argv0": "-zsh", "name": "zsh"}}


class UpCase(FakeTabCase):
    CREW = ("dev:shell", "rev:shell")

    def setUp(self):
        super().setUp()
        self.root = self.init_crew(crew=self.CREW)
        self.here = self.shell_pane()
        self.seeded_ids()

    def run_up(self, *args, block=None, code=0):
        env = {"REX_BLOCK": block or self.here}
        if code:
            return self.fails("up", *args, cwd=self.root, env=env, code=code)
        return self.ok("up", *args, cwd=self.root, env=env)

    def api(self, method, since=0):
        """(session, payload) of each `rex api call METHOD` since call number since."""
        found = []
        for call in self.rex_calls()[since:]:
            argv = call["argv"]
            if argv[:2] != ["api", "call"] or method not in argv:
                continue
            session = argv[argv.index("-s") + 1] if "-s" in argv else None
            found.append((session, json.loads(argv[argv.index(method) + 1])))
        return found

    def session_of(self, block):
        rex = self.fake_rex()
        return rex.windows[rex.blocks[block]["window_id"]]["session_id"]

    def pane_env(self, name, **extra):
        env = {"REX_CREW_PROJECT": "demo", "REX_CREW_NAME": name,
               "REX_CREW_HOME": self.state_home, "REX_CREW_CONFIG_HOME": self.config_home}
        env.update(extra)
        return env

    def node(self, name, **env):
        return {"block": {"flavor": FLAVOR, "label": name,
                          "options": {"cwd": self.root, "env": self.pane_env(name, **env)}}}

    def other_tab(self):
        """A shell pane in another tab of the same session."""
        rex = self.fake_rex()
        rex.load()
        window = rex.window(self.session_of(self.here), "elsewhere")
        block = rex.block(window, "shell")
        rex.save()
        return block

    def slot(self, name):
        st = self.state("demo")
        return st["leader"] if name == "leader" else st["crew"][name]


def split(direction, ratio, before, after):
    return {"split": {"direction": direction, "ratio": ratio, "before": before, "after": after}}


class LayoutTest(UpCase):

    def test_the_crew_splits_in_beside_this_pane(self):
        self.run_up()
        self.assertEqual(self.api("session.new_window"), [])
        self.assertEqual(self.api("session.new_split"), [(self.session_of(self.here), {
            "anchor_id": self.here, "direction": "horizontal", "side": "after", "ratio": 0.5,
            "layout": split("vertical", 0.5, self.node("dev"), self.node("rev"))})])

    def test_five_and_more_make_two_columns(self):
        for name in ("qa", "ops", "doc"):
            self.ok("add", name, "--agent", "shell", cwd=self.root)
        self.run_up()
        names = ("dev", "rev", "qa", "ops", "doc")
        (_, payload), = self.api("session.new_split")
        n = {name: self.node(name) for name in names}
        self.assertEqual(payload["layout"], split(
            "horizontal", 0.5,
            split("vertical", 0.3333, n["dev"], split("vertical", 0.5, n["rev"], n["qa"])),
            split("vertical", 0.5, n["ops"], n["doc"])))
        self.assertEqual([self.pane(name)["label"] for name in names], list(names))

    def test_members_added_later_stack_under_the_last(self):
        self.run_up()
        rev = self.slot("rev")["block_id"]
        for name in ("qa", "ops"):
            self.ok("add", name, "--agent", "shell", cwd=self.root)
        calls = len(self.rex_calls())
        r = self.run_up()
        self.assertIn("  added panes: qa, ops", r.lines())
        self.assertEqual(self.api("session.new_split", calls), [(self.session_of(self.here), {
            "anchor_id": rev, "direction": "vertical", "side": "after", "ratio": 0.3333,
            "layout": split("vertical", 0.5, self.node("qa"), self.node("ops"))})])
        self.ok("add", "doc", "--agent", "shell", cwd=self.root)
        calls = len(self.rex_calls())
        self.run_up()
        (_, payload), = self.api("session.new_split", calls)
        self.assertEqual((payload["anchor_id"], payload["ratio"], payload["layout"]),
                         (self.slot("ops")["block_id"], 0.5, self.node("doc")))

    def test_the_leader_ratio(self):
        for ratio, want in ((0.3, 0.3), ("0.25", 0.25), (" 1_0 ", 0.9), (2, 0.9), (0, 0.1),
                            (-1, 0.1), (True, 0.9), (0.123456, 0.1235), ("x", 0.5),
                            (None, 0.5), ([0.3], 0.5), ("nan", 0.1), ("-inf", 0.1)):
            with self.subTest(ratio=ratio):
                self.edit_crew("demo", lambda c: c.update(layout={"leader_ratio": ratio}))
                self.ok("down", cwd=self.root)
                calls = len(self.rex_calls())
                self.run_up()
                (_, payload), = self.api("session.new_split", calls)
                self.assertEqual(payload["ratio"], want)
        self.edit_crew("demo", lambda c: c.update(layout={}))
        self.ok("down", cwd=self.root)
        calls = len(self.rex_calls())
        self.run_up()
        self.assertEqual(self.api("session.new_split", calls)[0][1]["ratio"], 0.5)

    def test_a_layout_of_another_shape(self):
        for layout in (5, "x", [0.3], True):
            with self.subTest(layout=layout):
                self.edit_crew("demo", lambda c: c.update(layout=layout))
                self.ok("down", cwd=self.root)
                calls = len(self.rex_calls())
                self.run_up()
                self.assertEqual(self.api("session.new_split", calls)[0][1]["ratio"], 0.5)

    def test_each_pane_gets_the_presets_environment(self):
        self.edit_crew("demo", lambda c: c.update(agents={"mine": {
            "start": [], "env": {"MINE": "{name} of {project} in {cwd}", "EMPTY": "",
                                 "REX_CREW_NAME": "over", "BRACES": "{nobody}"}}}))
        self.ok("add", "qa", "--agent", "mine", cwd=self.root)
        self.run_up()
        self.assertEqual(self.pane("qa")["env"], {
            "REX_CREW_PROJECT": "demo", "REX_CREW_NAME": "over",
            "REX_CREW_HOME": self.state_home, "REX_CREW_CONFIG_HOME": self.config_home,
            "MINE": "qa of demo in %s" % self.root, "BRACES": "{nobody}"})
        self.assertEqual(self.pane("dev")["env"], self.pane_env("dev"))

    def test_preset_environment_values_that_arent_text(self):
        self.edit_crew("demo", lambda c: c.update(agents={"mine": {
            "start": [], "env": {"A": 5, "B": None, "C": ["x"], "D": "d"}}}))
        self.ok("add", "qa", "--agent", "mine", cwd=self.root)
        self.run_up()
        self.assertEqual(self.pane("qa")["env"], self.pane_env("qa", D="d"))

    def test_a_member_that_cant_be_started_opens_no_pane(self):
        self.ok("add", "qa", "--agent", "shell", cwd=self.root)
        self.edit_crew("demo", lambda c: c["crew"][2].update(cwd=5))
        calls = len(self.rex_calls())
        r = self.run_up(code=1)
        self.assertEqual(r.err, "rex-crew: %s: crew member qa's \"cwd\" must be a string, "
                                "not 5\n" % self.home_crew_path("demo"))
        self.assertEqual(self.api("session.new_split", calls), [])


class LeadFromHereTest(UpCase):

    def test_the_state_this_pane_gets(self):
        self.run_up()
        lead = self.slot("leader")
        self.assertEqual(list(lead), ["block_id", "agent", "adopted", "started_at"])
        self.assertEqual(lead["block_id"], self.here)
        self.assertEqual((lead["agent"], lead["adopted"]), ("claude", True))
        st = self.state("demo")
        self.assertEqual((st["session_id"], st["window_id"]),
                         (self.session_of(self.here), self.fake_rex().blocks[self.here]["window_id"]))

    def test_a_second_tab_is_refused(self):
        self.run_up()
        other = self.other_tab()
        calls = len(self.rex_calls())
        r = self.run_up(block=other, code=2)
        window = self.fake_rex().blocks[self.here]["window_id"]
        self.assertEqual((r.out, r.err), (
            "", "rex-crew: project 'demo' already has a leader pane in another tab (%s); run "
                "`rex-crew open demo` to go there, or `rex-crew -p demo up --force` to lead from "
                "here\n" % window))
        self.assertEqual([c for c in self.rex_calls()[calls:] if "close" in c["argv"]
                          or "session.new_split" in c["argv"]], [])
        self.assertEqual(self.slot("leader")["block_id"], self.here)

    def test_force_moves_the_crew_to_this_tab(self):
        self.run_up()
        self.edit_state("demo", lambda st: st["leader"].update(session="S1", extra=1))
        old = {name: self.slot(name)["block_id"] for name in ("dev", "rev")}
        other = self.other_tab()
        r = self.run_up("--force", block=other)
        self.assertEqual(r.lines()[:3], [
            "project demo: tab %s" % self.fake_rex().blocks[other]["window_id"],
            "  moved here from the old tab: dev, rev", "  added panes: dev, rev"])
        rex = self.fake_rex()
        self.assertEqual(sorted(rex.extra.get("closed", [])), sorted(old.values()))
        for name in ("dev", "rev"):
            self.assertEqual(self.pane(name)["window_id"], rex.blocks[other]["window_id"])
        lead = self.slot("leader")
        self.assertEqual(list(lead), ["session", "block_id", "agent", "adopted", "started_at"])
        self.assertEqual((lead["session"], lead["block_id"]), ("S1", other))

    def test_a_pane_that_wont_move(self):
        self.run_up()
        rex = self.fake_rex()
        rex.load()
        rex.blocks[self.slot("dev")["block_id"]]["fails"] = ["close"]
        rex.save()
        dev = self.slot("dev")["block_id"]
        other = self.other_tab()
        r = self.run_up("--force", block=other)
        self.assertEqual(r.err, "rex-crew: couldn't move dev's pane here: error: fake rex: close "
                                "fails here\n")
        self.assertIn("  moved here from the old tab: rev", r.lines())
        self.assertIn("  added panes: rev", r.lines())
        self.assertEqual(self.slot("dev")["block_id"], dev)

    def test_from_a_crew_members_pane(self):
        self.run_up()
        r = self.run_up(block=self.slot("dev")["block_id"], code=1)
        self.assertEqual((r.out, r.err), ("", "rex-crew: this pane is crew member 'dev' of "
                                              "'demo'; run it from the leader pane\n"))

    def test_labels_and_the_tab_name_put_back(self):
        self.run_up()
        rex = self.fake_rex()
        rex.load()
        rex.blocks[self.slot("dev")["block_id"]]["label"] = "renamed"
        rex.save()
        calls = len(self.rex_calls())
        r = self.run_up()
        self.assertEqual(r.lines()[1:], ["  every pane is already running"])
        session = self.session_of(self.here)
        window = self.fake_rex().blocks[self.here]["window_id"]
        self.assertEqual(self.api("session.set_window_label", calls),
                         [(session, {"window_id": window, "label": "demo"})])
        dev = self.slot("dev")["block_id"]
        self.assertEqual(self.api("session.set_block_label", calls),
                         [(dev, {"block_id": dev, "label": "dev"})])
        self.assertEqual(self.pane("dev")["label"], "dev")

    def test_json(self):
        r = self.run_up("--json")
        window = self.fake_rex().blocks[self.here]["window_id"]
        self.assertEqual(r.out, json.dumps({
            "project": "demo", "root": self.root, "session_id": self.session_of(self.here),
            "window_id": window, "created_window": False,
            "statusline": "crew status line: added to .claude/settings.local.json",
            "added": ["dev", "rev"], "moved": [], "started": []}, indent=2) + "\n")


class StartedAgainTest(UpCase):
    CREW = ("dev:claude", "rev:shell")

    def test_a_pane_back_at_its_shell(self):
        self.run_up()
        first = self.launched("dev")
        rex = self.fake_rex()
        rex.load()
        rex.blocks[self.slot("dev")["block_id"]]["process"] = SHELL
        rex.save()
        r = self.run_up()
        self.assertEqual(r.lines()[1][:len("  started dev          claude")],
                         "  started dev          claude")
        self.assertEqual(len(self.pane("dev")["ran"]), 2)
        self.assertEqual(self.launched("dev")[:5], first[:5])
        self.assertEqual(self.fake_rex().blocks[self.here]["ran"], [])  # never the leader


class StatusLineTest(UpCase):
    CREW = ("dev:claude",)

    def settings_path(self):
        return os.path.join(self.root, SETTINGS)

    def wanted(self):
        return {"type": "command", "command": target() + " statusline --claude",
                "padding": 0, "refreshInterval": 5}

    def test_added_once(self):
        lines = self.run_up().lines()
        self.assertEqual(lines[-1], "  crew status line: added to .claude/settings.local.json")
        self.assertEqual(self.read_json(self.settings_path()), {"statusLine": self.wanted()})
        self.assertNotIn("crew status line", self.run_up().out)

    def test_an_equal_one_counts(self):
        wanted = dict(self.wanted(), padding=0.0, refreshInterval=5.0)
        self.write_json(self.settings_path(), {"model": "m", "statusLine": wanted})
        self.assertNotIn("crew status line", self.run_up().out)
        self.assertEqual(self.read_json(self.settings_path()), {"model": "m", "statusLine": wanted})

    def test_what_it_leaves_alone(self):
        theirs = {"type": "command", "command": "my-line"}
        kept = ("  kept the statusLine already in .claude/settings.local.json, so Claude Code "
                "panes started outside rex-crew won't show the crew line")
        for text, note in (
                ('{"statusLine": %s}' % json.dumps(theirs), kept),
                ('{"statusLine": {}}', None),
                ('{"statusLine": {"command": 5}}', kept),
                ("[1]", "  left .claude/settings.local.json alone: it doesn't hold a JSON object"),
                ("{nope", "  left .claude/settings.local.json alone: it isn't valid JSON")):
            with self.subTest(text=text):
                os.makedirs(os.path.dirname(self.settings_path()), exist_ok=True)
                with open(self.settings_path(), "w") as f:
                    f.write(text)
                lines = self.run_up().lines()
                if note:
                    self.assertEqual(lines[-1], note)
                    with open(self.settings_path()) as f:
                        self.assertEqual(f.read(), text)
                else:
                    self.assertEqual(lines[-1], "  crew status line: added to "
                                                ".claude/settings.local.json")

    def test_an_older_crew_line_is_replaced(self):
        self.write_json(self.settings_path(), {"statusLine": {
            "type": "command", "command": "old-rex-crew statusline --claude --x", "padding": 1}})
        self.assertEqual(self.run_up().lines()[-1],
                         "  crew status line: added to .claude/settings.local.json")
        self.assertEqual(self.read_json(self.settings_path()), {"statusLine": self.wanted()})

    def test_a_status_line_of_another_shape(self):
        kept = ("  kept the statusLine already in .claude/settings.local.json, so Claude Code "
                "panes started outside rex-crew won't show the crew line")
        for line in ("x", ["statusline --claude"], 5):
            with self.subTest(line=line):
                self.write_json(self.settings_path(), {"statusLine": line})
                self.assertEqual(self.run_up().lines()[-1], kept)

    def test_kept_out_of_git(self):
        git = ["git", "-C", self.root]
        subprocess.run(git + ["init", "-q"], check=True)
        self.run_up()
        with open(os.path.join(self.root, ".git", "info", "exclude")) as f:
            self.assertEqual(f.read().splitlines()[-1], "/.claude/settings.local.json")
        # Ignored already: nothing more.
        os.remove(self.settings_path())
        self.run_up()
        with open(os.path.join(self.root, ".git", "info", "exclude")) as f:
            self.assertEqual(f.read().count("/.claude/settings.local.json"), 1)

    def test_none_without_claude_code(self):
        def no_claude(c):
            c["crew"][0]["agent"] = "shell"
            c["leader"] = {"agent": "codex"}
        self.edit_crew("demo", no_claude)
        self.assertNotIn("crew status line", self.run_up().out)
        self.assertFalse(os.path.exists(self.settings_path()))


class LeadTest(UpCase):

    def test_the_leader_starts_in_this_terminal(self):
        self.fake_command("claude", {"argv": [], "out": "the leader runs\n", "code": 3})
        r = self.run_up("--lead", code=3)
        self.assertEqual(r.lines()[0], "project demo: tab %s"
                         % self.fake_rex().blocks[self.here]["window_id"])
        self.assertEqual(r.lines()[-1], "the leader runs")
        argv = self.calls("claude")[-1]["argv"]
        self.assertEqual(argv[:4], ["--permission-mode", "auto", "-n", "demo/leader"])
        lead = self.slot("leader")
        self.assertEqual(lead["agent"], "claude")
        self.assertIn("launched", lead)

    def test_in_the_projects_folder(self):
        self.edit_crew("demo", lambda c: c.update(leader={"agent": "here"},
                                                  agents={"here": {"start": ["sh", "-c", "pwd"]}}))
        r = self.run_up("--lead")
        self.assertEqual(os.path.realpath(r.lines()[-1]), os.path.realpath(self.root))

    def test_the_leader_knows_who_it_is(self):
        # As in the leader pane open makes: REX_CREW_PROJECT and
        # REX_CREW_NAME (whoami, and a bare `rex-crew` from its shell tool
        # prints the help), and its preset's env.
        show = 'printf "%s|%s|%s\\n" "$REX_CREW_PROJECT" "$REX_CREW_NAME" "$FROM_PRESET"'
        self.edit_crew("demo", lambda c: c.update(
            leader={"agent": "here"},
            agents={"here": {"start": ["sh", "-c", show], "env": {"FROM_PRESET": "yes"}}}))
        r = self.run_up("--lead")
        self.assertEqual(r.lines()[-1], "demo|leader|yes")

    def test_a_leader_that_wont_start(self):
        self.edit_crew("demo", lambda c: c.update(leader={"agent": "gone"},
                                                  agents={"gone": {"start": ["no-such-agent"]}}))
        r = self.run_up("--lead", code=1)
        self.assertTrue(r.out.startswith("project demo: tab "), r.out)
        self.assertEqual(r.err, "rex-crew: could not start the leader (no-such-agent): "
                                "[Errno 2] No such file or directory\n")

    def test_a_shell_leader_starts_nothing(self):
        self.edit_crew("demo", lambda c: c.update(leader={"agent": "shell"}))
        r = self.run_up("--lead")
        self.assertEqual(r.lines()[1:], ["  added panes: dev, rev"])


class BareTest(UpCase):
    """`rex-crew` alone (or with -p PROJECT) is `rex-crew up --lead` (the
    user's decision, 2026-12-16), from a plain terminal only: an agent's tool
    shell (no terminal) or a pane rex-crew started gets the help, as before,
    so an agent that types `rex-crew` can't start a second leader. -h is
    still the help."""

    HELP = ("usage: rex-crew [-h] [-p PROJECT] COMMAND ...\n\n"
            "Run an agent crew (leader + crew panes) in one Rex tab per project.\n\n"
            "With no COMMAND, rex-crew runs `up --lead`: from a plain terminal in Rex, it\n"
            "opens the crew's panes beside it and starts the leader agent there.\n")

    def run_bare(self, *args, block=None, code=0, cwd=None, env=None):
        """From a terminal, as a user types it."""
        full = {"REX_BLOCK": block or self.here}
        full.update(env or {})
        r = self.run_cli(*args, cwd=cwd or self.root, env=full, tty=True)
        self.assertEqual(r.code, code, r)
        return r

    def test_it_is_up_lead(self):
        self.fake_command("claude", {"argv": [], "out": "the leader runs\n", "code": 3})
        r = self.run_bare(code=3)
        self.assertEqual(r.lines()[:2], ["project demo: tab %s"
                                         % self.fake_rex().blocks[self.here]["window_id"],
                                         "  added panes: dev, rev"])
        self.assertEqual(r.lines()[-1], "the leader runs")
        argv = self.calls("claude")[-1]["argv"]
        self.assertEqual(argv[:4], ["--permission-mode", "auto", "-n", "demo/leader"])
        self.assertIn("launched", self.slot("leader"))

    def test_with_a_project(self):
        self.edit_crew("demo", lambda c: c.update(leader={"agent": "shell"}))
        for args in (["-p", "demo"], ["--project=demo"], ["-pdemo"]):
            with self.subTest(args=args):
                r = self.run_bare(*args, cwd=self.work)
                self.assertEqual(r.lines()[0], "project demo: tab %s"
                                 % self.fake_rex().blocks[self.here]["window_id"])
                self.assertEqual(self.slot("leader")["block_id"], self.here)

    def test_not_from_an_agent_or_a_crew_pane(self):
        # An agent's tool shell: no terminal (stdin, stdout or both are
        # pipes); or a pane rex-crew started (REX_CREW_NAME), even on a
        # terminal. The help on stdout, why on stderr, exit 2, and nothing
        # started.
        self.fake_command("claude", {"argv": [], "out": "the leader runs\n"})
        calls = len(self.rex_calls())
        refused = ("rex-crew: with no COMMAND, rex-crew runs `up --lead` only from a plain "
                   "terminal, and this isn't one (no terminal, or a pane rex-crew started); "
                   "give a COMMAND\n")
        for how, run in (
                ("pipes", lambda: self.fails(cwd=self.root, env={"REX_BLOCK": self.here},
                                             code=2)),
                ("pipes, -p", lambda: self.fails("-p", "demo", env={"REX_BLOCK": self.here},
                                                 code=2)),
                ("a leader pane", lambda: self.run_bare(env={"REX_CREW_NAME": "leader"},
                                                        code=2)),
                ("a member's pane", lambda: self.run_bare(env={"REX_CREW_NAME": "dev"},
                                                          code=2))):
            with self.subTest(how):
                r = run()
                self.assertEqual((r.out, r.err), (self.HELP, refused))
        self.assertEqual(self.rex_calls()[calls:], [])
        self.assertEqual(self.calls("claude"), [])

    def test_another_tab_leads(self):
        self.edit_crew("demo", lambda c: c.update(leader={"agent": "shell"}))
        self.run_bare()
        window = self.fake_rex().blocks[self.here]["window_id"]
        r = self.run_bare(block=self.other_tab(), code=2)
        self.assertEqual((r.out, r.err), (
            "", "rex-crew: project 'demo' already has a leader pane in another tab (%s); run "
                "`rex-crew open demo` to go there, or `rex-crew -p demo up --lead --force` to "
                "lead from here\n" % window))

    def test_outside_rex_and_without_a_crew(self):
        r = self.run_cli(cwd=self.root, tty=True)
        self.assertEqual((r.code, r.out, r.err), (1, "", "rex-crew: `rex-crew up` (and `rex-crew` "
                                                  "alone) must run inside a Rex pane (REX_BLOCK "
                                                  "is not set); use `rex-crew open` from "
                                                  "elsewhere\n"))
        r = self.run_bare(cwd=self.work, code=1)
        self.assertEqual((r.out, r.err), ("", "rex-crew: no rex-crew project here: run "
                                          "`rex-crew init` in the directory the crew works in, "
                                          "or pass --project NAME\n"))

    def test_help_and_errors_stay(self):
        calls = len(self.rex_calls())
        for args in (["-h"], ["--help"], ["-p", "demo", "-h"]):
            with self.subTest(args=args):
                self.assertEqual(self.run_bare(*args).out, self.HELP)
        for args, error in ((["help"], "argument COMMAND: invalid choice: 'help'"),
                            (["nope"], "argument COMMAND: invalid choice: 'nope'"),
                            (["-x"], "unrecognized arguments: -x"),
                            (["-p"], "argument -p/--project: expected one argument")):
            with self.subTest(args=args):
                r = self.run_bare(*args, code=2)
                self.assertIn(error, usage_error_key(r.err)["error"])
        self.assertEqual(self.rex_calls()[calls:], [])  # none of them started anything


class ArgumentsTest(UpCase):

    def test_help_and_usage(self):
        out = self.ok("up", "-h", cwd=self.root).out
        self.assertEqual(out.replace("optional arguments:", "options:"),
                         "usage: rex-crew up [-h] [--force] [--fresh] [--lead] [--json]\n\n"
                         "lead from this pane: open crew panes beside it and start them\n\n"
                         "options:\n  -h, --help  show this help message and exit\n"
                         "  --force     lead from this pane even if another tab leads the "
                         "project\n"
                         "  --fresh     start new agent sessions\n"
                         "  --lead      then start the leader agent in this terminal (from a "
                         "plain\n              shell)\n"
                         "  --json\n")
        for args, error in ((["dev"], "unrecognized arguments: dev"),
                            (["--lea"], "unrecognized arguments: --lea")):
            with self.subTest(args=args):
                r = self.fails("up", *args, cwd=self.root, code=2)
                self.assertIn(error, usage_error_key(r.err)["error"])

    def test_no_rex(self):
        no_rex = self.path("no-rex")
        r = self.fails("up", cwd=self.root, env={"REX_BIN": no_rex, "REX_BLOCK": self.here})
        self.assertEqual((r.out, r.err), ("", "rex-crew: can't run rex at %s: "
                                          "No such file or directory\n" % os.path.realpath(no_rex)))


if __name__ == "__main__":
    unittest.main()
