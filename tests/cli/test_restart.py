"""`restart`: the command typed for each kind of agent (resume, resume the
latest, start anew), and what the state and the log record. Refusals over a
busy agent are in test_background_tasks.py, stopping it in
test_write_commands.py."""

import json
import os
import shlex
import unittest

from cli.harness import both_paths, python_differs, target, usage_error_key
from cli.test_write_commands import FakeTabCase

CODEX = ["--approve-for-me", "-c", "sandbox_workspace_write.network_access=true"]
CODEX_LINE = ["-c", 'tui.status_line=["thread-title","run-state","model-with-reasoning",'
              '"context-remaining","git-branch"]']
CLAUDE = ["--permission-mode", "auto"]


class RestartCase(FakeTabCase):
    CREW = ("dev:claude", "rev:codex", "oc:opencode", "sh:shell")

    def setUp(self):
        super().setUp()
        self.root = self.init_crew(crew=self.CREW)
        self.up()
        self.virtual_clock()  # stop_agent's waits cost nothing
        self.seeded_ids()
        self.cli = "%s -p %s" % (shlex.quote(target()), shlex.quote(
            os.path.dirname(self.home_crew_path("demo"))))

    def restart(self, *args):
        """The command line `restart` says it typed, as argv; the same line
        is what the pane ran last."""
        r = self.ok("restart", *args, cwd=self.root)
        name = args[0]
        self.assertEqual(r.err, "")
        self.assertTrue(r.out.startswith("restarted %s: " % name) and r.out.endswith("\n"), r.out)
        line = r.out[len("restarted %s: " % name):-1]
        self.assertEqual(self.pane(name)["ran"][-1], line)
        self.assertEqual(self.pane(name)["keys"][-3:], ["ctrl+e", "ctrl+u", "enter"])
        return shlex.split(line)

    def settings(self, name):
        """The --settings JSON of a Claude Code pane."""
        settings = {"statusLine": {"type": "command", "command": target() + " statusline --claude",
                                   "padding": 0, "refreshInterval": 5}}
        if name != "leader":
            settings["promptSuggestionEnabled"] = False
        return json.dumps(settings, separators=(",", ":"))

    def prompt(self, name):
        if name == "leader":
            return ("You lead the rex-crew project 'demo'. You orchestrate: every piece of work "
                    "goes to a crew member, and you don't do it yourself. Run `%s brief leader` "
                    "now and follow it." % self.cli)
        return ("You are crew member '%s' of the rex-crew project 'demo'. Run `%s brief %s` now "
                "and follow it. Tasks from the leader arrive later as new messages."
                % (name, self.cli, name))

    def slot(self, name):
        st = self.state("demo")
        return st["leader"] if name == "leader" else st["crew"][name]

    def set_slot(self, name, **fields):
        def change(st):
            slot = st["leader"] if name == "leader" else st["crew"][name]
            for key, value in fields.items():
                if value is None:
                    slot.pop(key, None)
                else:
                    slot[key] = value
        self.edit_state("demo", change)

    def log(self):
        path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f]


@both_paths
class WhatIsTypedTest(RestartCase):

    def test_claude_code(self):
        start = ["claude"] + CLAUDE + ["-n", "demo/dev", "--settings", self.settings("dev")]
        # No session was learned and Claude Code has no "resume the latest":
        # a new session, with the first prompt.
        self.assertEqual(self.restart("dev"), start + [self.prompt("dev")])
        self.assertNotIn("session", self.slot("dev"))
        # The session Rex reports for the pane is learned first, then resumed.
        self.pane("dev")["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S1"]}]
        resume = ["claude", "--resume", "S1"] + CLAUDE + ["-n", "demo/dev", "--settings",
                                                           self.settings("dev")]
        self.assertEqual(self.restart("dev"), resume)
        self.assertEqual(self.slot("dev")["session"], "S1")
        # --fresh: a new session, and the old one is forgotten.
        self.pane("dev")["resume"] = []
        self.assertEqual(self.restart("dev", "--fresh"), start + [self.prompt("dev")])
        self.assertNotIn("session", self.slot("dev"))

    def test_the_leader(self):
        # Its pane was a shell (`up` adopted it): nothing to stop.
        argv = self.restart("leader")
        self.assertEqual(argv, ["claude"] + CLAUDE + ["-n", "demo/leader", "--settings",
                                                       self.settings("leader"),
                                                       self.prompt("leader")])
        self.assertEqual(self.pane("leader")["keys"], ["ctrl+e", "ctrl+u", "enter"])
        self.assertEqual(self.slot("leader")["launched"], {"effort": None, "model": None})

    def test_codex(self):
        # `up` started it, and left the command that names its session to
        # wait for the agent.
        queued = self.log()
        self.assertEqual([(e["to"], e["text"], e["status"]) for e in queued],
                         [("rev", "/rename demo/rev", "pending")])
        # It ran before and its session isn't known: the latest one, which
        # has its name.
        self.assertEqual(self.restart("rev"), ["codex", "resume", "--last"] + CODEX + CODEX_LINE)
        self.assertEqual(self.log(), queued)
        # A known session by its id.
        self.set_slot("rev", session="R1")
        self.assertEqual(self.restart("rev"), ["codex", "resume", "R1"] + CODEX + CODEX_LINE)
        self.assertEqual(self.slot("rev")["session"], "R1")
        self.assertEqual(self.log(), queued)
        # A new one: the command that names it waits in place of the old.
        self.assertEqual(self.restart("rev", "--fresh"),
                         ["codex"] + CODEX + CODEX_LINE + [self.prompt("rev")])
        self.assertNotIn("session", self.slot("rev"))
        # (The clock: a second on from 03:04:05, the two waits of half a
        # second after ctrl+c in the restarts above.)
        waiting = {"id": self.seeded_id("test", 1, 4), "at": "2026-01-02T03:04:06Z",
                   "from": "rex-crew", "to": "rev", "text": "/rename demo/rev",
                   "status": "pending", "control": True}
        self.assertEqual(self.log(), [waiting])
        self.assertEqual([list(e) for e in self.log()],
                         [["id", "at", "from", "to", "text", "status", "control"]])
        # Again: the one that waits is replaced, not joined.
        self.restart("rev", "--fresh")
        self.assertEqual([dict(e, at="") for e in self.log()],
                         [dict(waiting, id=self.seeded_id("test", 2, 4), at="")])

    def test_a_rename_that_waits_leaves_the_others_alone(self):
        path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        others = [{"id": "a", "to": "rev", "text": "hi", "status": "pending"},
                  {"id": "b", "to": "dev", "text": "/x", "status": "pending", "control": True},
                  {"id": "c", "to": "rev", "text": "/y", "status": "delivered", "control": True},
                  {"id": "d", "to": "rev", "text": "/z", "status": "pending", "control": True}]
        with open(path, "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in others)
        self.restart("rev", "--fresh")
        log = self.log()
        self.assertEqual(log[:3], others[:3])
        self.assertEqual([(e["to"], e["text"]) for e in log[3:]], [("rev", "/rename demo/rev")])

    def test_opencode(self):
        first = self.slot("oc")["session"]
        self.assertTrue(first.startswith("ses_rc"), first)
        # Its session is the one rex-crew gave it: resumed by the same words.
        self.assertEqual(self.restart("oc"), ["opencode", "--auto", "--session", first])
        self.assertEqual(self.slot("oc")["session"], first)
        new = "ses_rc" + self.seeded_id("test", 1, 12)
        self.assertEqual(self.restart("oc", "--fresh"),
                         ["opencode", "--auto", "--session", new, "--prompt", self.prompt("oc")])
        self.assertEqual(self.slot("oc")["session"], new)
        self.assertEqual(self.restart("oc"), ["opencode", "--auto", "--session", new])

    def test_a_plain_shell(self):
        before = self.slot("sh")
        r = self.ok("restart", "sh", cwd=self.root)
        self.assertEqual((r.out, r.err), ("restarted sh: (shell)\n", ""))
        self.assertEqual((self.pane("sh")["keys"], self.pane("sh")["ran"]), ([], []))
        self.assertEqual(self.slot("sh"), before)

    def test_what_the_state_records(self):
        self.edit_crew("demo", lambda cfg: cfg["crew"][0].update(effort="high", model="opus"))
        self.set_slot("dev", session="S0", agent=None, started_at=None, launched=None)
        argv = self.restart("dev")
        self.assertEqual(argv[:3], ["claude", "--resume", "S0"])
        self.assertEqual(argv[-4:], ["--effort", "high", "--model", "opus"])
        slot = self.slot("dev")
        self.assertEqual(list(slot), ["block_id", "session", "agent", "started_at", "launched"])
        self.assertEqual((slot["agent"], slot["started_at"], slot["launched"]),
                         ("claude", "2026-01-02T03:04:05Z", {"effort": "high", "model": "opus"}))

    def test_a_session_of_another_agent_isnt_resumed(self):
        # A re-crew changed the member's agent: what the slot holds is the
        # old agent's session.
        self.set_slot("dev", session="CODEX-1", agent="codex")
        argv = self.restart("dev")
        self.assertEqual(argv[:1] + argv[-1:], ["claude", self.prompt("dev")])
        self.assertNotIn("--resume", argv)
        slot = self.slot("dev")
        self.assertEqual(slot["agent"], "claude")
        self.assertNotIn("session", slot)

    def test_the_members_own_arguments_come_last(self):
        self.edit_crew("demo", lambda cfg: cfg["crew"][0].update(
            args=["--verbose", "it's", "", "a b"], effort="low"))
        argv = self.restart("dev", "--fresh")
        self.assertEqual(argv[-7:], ["--effort", "low", "--verbose", "it's", "", "a b",
                                     self.prompt("dev")])


@both_paths
class PresetsTest(RestartCase):
    CREW = ("dev:claude",)

    SET = {"effort": "high", "model": "m1"}

    def agent(self, member=None, **preset):
        def change(cfg):
            cfg.setdefault("agents", {})["mine"] = preset
            cfg["crew"] = [dict({"name": "dev", "agent": "mine", "cwd": "sub"}, **(member or {}))]
        self.edit_crew("demo", change)

    def test_what_goes_in_the_braces(self):
        self.agent(self.SET, prompt="none",
                   start=["mine", "{project}", "{name}", "{root}", "{cwd}", "{session}|",
                          "{effort}/{model}", "{{name}}", "{{{name}}}"])
        self.assertEqual(self.restart("dev", "--fresh"),
                         ["mine", "demo", "dev", self.root, os.path.join(self.root, "sub"), "|",
                          "high/m1", "{name}", "{dev}"])

    def test_braces_around_anything_else_stay_as_written(self):
        odd = ["{nope}", "{name} {nope}", "{}", "{0}", "{ name }", "{name", "name}", "{",
               '{"a": 1}']
        self.agent(start=["mine"] + odd, prompt="none")
        self.assertEqual(self.restart("dev", "--fresh"), ["mine"] + odd)

    @python_differs("restart-preset-format-spec")
    def test_braces_with_more_than_a_name(self):
        odd = ["{name!r}", "{name:>8}", "{name[0]}", "{name.x}", "a{name}b{name!s}"]
        self.agent(start=["mine"] + odd, prompt="none")
        self.assertEqual(self.restart("dev", "--fresh"), ["mine"] + odd)

    def test_how_the_first_prompt_is_passed(self):
        self.agent(start=["mine"])
        self.assertEqual(self.restart("dev", "--fresh"), ["mine", self.prompt("dev")])
        self.agent(start=["mine"], prompt="--ask")
        self.assertEqual(self.restart("dev", "--fresh"), ["mine", "--ask", self.prompt("dev")])
        self.agent(start=["mine"], prompt="none")
        self.assertEqual(self.restart("dev", "--fresh"), ["mine"])

    def test_settings_by_the_presets_own_arguments(self):
        self.agent(self.SET, start=["mine"], prompt="none", statusline=["--line", "{name}"],
                   effort_args=["-e{effort}"], model_args=["--model", "{model}", "{effort}"])
        # Each template knows its own setting only.
        self.assertEqual(self.restart("dev", "--fresh"),
                         ["mine", "--line", "dev", "-ehigh", "--model", "m1", "{effort}"])

    def test_settings_the_agent_cant_take_are_left_out_with_a_warning(self):
        self.agent(self.SET, start=["mine"], prompt="none", efforts=["low", "max"],
                   effort_args=["-e", "{effort}"])
        r = self.ok("restart", "dev", "--fresh", cwd=self.root)
        self.assertEqual(r.out, "restarted dev: mine\n")
        self.assertEqual(r.err, "rex-crew: warning: demo/dev: mine takes effort low, max, not "
                                "'high'; started without it\n"
                                "rex-crew: warning: demo/dev: mine has no model option; 'm1' is "
                                "ignored\n")

    def test_a_raw_argument_that_sets_it_too_wins(self):
        def change(cfg):
            cfg["crew"] = [{"name": "dev", "agent": "claude", "effort": "low",
                            "args": ["--effort=high", "-x"]}]
        self.edit_crew("demo", change)
        r = self.ok("restart", "dev", "--fresh", cwd=self.root)
        argv = shlex.split(r.out[len("restarted dev: "):-1])
        self.assertEqual(argv[-3:-1], ["--effort=high", "-x"])
        self.assertNotIn("low", argv)
        self.assertEqual(r.err, "rex-crew: warning: demo/dev: \"args\" sets the effort too "
                                "(--effort=high); using that and not effort 'low'. Remove it "
                                "from args to use the setting\n")

    def test_resume_and_the_latest(self):
        self.agent(start=["mine"], resume=["mine", "-r", "{session}"],
                   resume_last=["mine", "--last"], prompt="none")
        self.set_slot("dev", session=None, agent="mine")
        self.assertEqual(self.restart("dev"), ["mine", "--last"])
        self.set_slot("dev", session="S9")
        self.assertEqual(self.restart("dev"), ["mine", "-r", "S9"])
        # Without "resume", a known session still goes by the latest.
        self.agent(start=["mine"], resume_last=["mine", "--last"], prompt="none")
        self.assertEqual(self.restart("dev"), ["mine", "--last"])
        # Neither: started anew, and the session is forgotten.
        self.agent(start=["mine"], prompt="none")
        self.assertEqual(self.restart("dev"), ["mine"])
        self.assertNotIn("session", self.slot("dev"))

    def test_an_agent_nobody_defined(self):
        self.edit_crew("demo", lambda cfg: cfg["crew"][0].update(agent="ghost"))
        r = self.fails("restart", "dev", "--force", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: unknown agent 'ghost'; define it under \"agents\" in "
                                "%s\n" % self.home_crew_path("demo"))


@both_paths
class RefusalsTest(RestartCase):

    def test_nobody_of_that_name(self):
        calls = len(self.rex_calls())
        for name, shown in (("nobody", "'nobody'"), ("", "''"),
                            (os.fsdecode(b"caf\xe9"), "'caf\\udce9'")):
            with self.subTest(name=name):
                r = self.fails("restart", name, cwd=self.root)
                self.assertEqual((r.out, r.err),
                                 ("", "rex-crew: no crew member named %s\n" % shown))
        self.assertEqual(len(self.rex_calls()), calls)

    def test_a_member_that_cant_be_started(self):
        self.edit_crew("demo", lambda cfg: cfg["crew"][0].update(agent=5))
        keys = list(self.pane("dev")["keys"])
        r = self.fails("restart", "dev", "--force", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: %s: crew member dev's \"agent\" must be a non-empty "
                                "string, not 5\n" % self.home_crew_path("demo"))
        self.assertEqual(self.pane("dev")["keys"], keys)   # before its agent is stopped

    def test_an_agent_that_isnt_text(self):
        # Refused before anything is stopped, named as crew.json has it (also
        # without --force, where a busy agent is asked about first).
        for agent, shown in ((5, "5"), (None, "None"), (1.5, "1.5")):
            with self.subTest(agent=agent):
                self.edit_crew("demo", lambda cfg: cfg["crew"][0].update(agent=agent))
                keys = list(self.pane("dev")["keys"])
                r = self.fails("restart", "dev", cwd=self.root)
                self.assertEqual(r.err, "rex-crew: %s: crew member dev's \"agent\" must be a "
                                        "non-empty string, not %s\n"
                                        % (self.home_crew_path("demo"), shown))
                self.assertEqual(self.pane("dev")["keys"], keys)

    def test_no_rex(self):
        no_rex = self.path("no-rex")
        r = self.fails("restart", "dev", cwd=self.root, env={"REX_BIN": no_rex})
        self.assertEqual((r.out, r.err), ("", "rex-crew: can't run rex at %s: "
                                          "No such file or directory\n" % os.path.realpath(no_rex)))

    def test_help_and_usage(self):
        out = self.ok("restart", "-h", cwd=self.root).out
        self.assertEqual(out.replace("optional arguments:", "options:"),
                         "usage: rex-crew restart [-h] [--fresh] [--force] name\n\n"
                         "restart the agent in a member's pane\n\n"
                         "positional arguments:\n  name        crew name or `leader`\n\n"
                         "options:\n  -h, --help  show this help message and exit\n"
                         "  --fresh     start a new session\n"
                         "  --force     restart even a working agent, or one with background "
                         "tasks\n")
        for args, error in (([], "the following arguments are required:"),
                            (["dev", "rev"], "unrecognized arguments: rev"),
                            (["dev", "--fres"], "unrecognized arguments: --fres")):
            with self.subTest(args=args):
                r = self.fails("restart", *args, cwd=self.root, code=2)
                self.assertIn(error, usage_error_key(r.err)["error"])


if __name__ == "__main__":
    unittest.main()
