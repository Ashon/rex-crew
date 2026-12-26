"""`restart`: the command typed for each kind of agent (resume, resume the
latest, start anew), and what the state and the log record. Refusals over a
busy agent are in test_background_tasks.py, stopping it in
test_write_commands.py."""

import json
import os
import shlex
import unittest

from cli.harness import target, usage_error_key
from cli.test_notice import read_vt
from cli.test_write_commands import FakeTabCase

CODEX = ["--approve-for-me", "-c", "sandbox_workspace_write.network_access=true"]
CODEX_LINE = ["-c", 'tui.status_line=["thread-title","run-state","model-with-reasoning",'
              '"context-remaining","git-branch"]']
CLAUDE = ["--permission-mode", "auto"]


def claude_mcp():
    """rex-crew's MCP server for a Claude Code pane: first among the extra
    arguments, since --mcp-config takes every word up to the next option."""
    server = {"command": target(), "args": ["mcp"]}
    return ["--mcp-config", json.dumps({"mcpServers": {"rex-crew": server}},
                                       separators=(",", ":"))]


def codex_mcp():
    """rex-crew's MCP server for a Codex pane, with the variables Codex
    doesn't pass a server of its own accord."""
    names = ["REX_SERVER", "REX_BLOCK", "REX_SESSION", "REX_BIN", "REX_CREW_PROJECT",
             "REX_CREW_NAME", "REX_CREW_HOME", "REX_CREW_CONFIG_HOME", "REX_CREW_HOSTS"]
    return ["-c", "mcp_servers.rex-crew.command=" + json.dumps(target()),
            "-c", 'mcp_servers.rex-crew.args=["mcp"]',
            "-c", "mcp_servers.rex-crew.env_vars=" + json.dumps(names, separators=(",", ":"))]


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


class WhatIsTypedTest(RestartCase):

    def test_claude_code(self):
        start = ["claude"] + CLAUDE + ["-n", "demo/dev"] + claude_mcp() + [
            "--settings", self.settings("dev")]
        # No session was learned and Claude Code has no "resume the latest":
        # a new session, with the first prompt.
        self.assertEqual(self.restart("dev"), start + [self.prompt("dev")])
        self.assertNotIn("session", self.slot("dev"))
        # The session Rex reports for the pane is learned first, then resumed.
        self.pane("dev")["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S1"]}]
        resume = ["claude", "--resume", "S1"] + CLAUDE + ["-n", "demo/dev"] + claude_mcp() + [
            "--settings", self.settings("dev")]
        self.assertEqual(self.restart("dev"), resume)
        self.assertEqual(self.slot("dev")["session"], "S1")
        # --fresh: a new session, and the old one is forgotten.
        self.pane("dev")["resume"] = []
        self.assertEqual(self.restart("dev", "--fresh"), start + [self.prompt("dev")])
        self.assertNotIn("session", self.slot("dev"))

    def test_the_leader(self):
        # Its pane was a shell (`up` adopted it): nothing to stop.
        argv = self.restart("leader")
        self.assertEqual(argv, ["claude"] + CLAUDE + ["-n", "demo/leader"] + claude_mcp() + [
            "--settings", self.settings("leader"), self.prompt("leader")])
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
        self.assertEqual(self.restart("rev"), ["codex", "resume", "--last"] + CODEX + codex_mcp() + CODEX_LINE)
        self.assertEqual(self.log(), queued)
        # A known session by its id.
        self.set_slot("rev", session="R1")
        self.assertEqual(self.restart("rev"), ["codex", "resume", "R1"] + CODEX + codex_mcp() + CODEX_LINE)
        self.assertEqual(self.slot("rev")["session"], "R1")
        self.assertEqual(self.log(), queued)
        # A new one: the command that names it waits in place of the old.
        self.assertEqual(self.restart("rev", "--fresh"),
                         ["codex"] + CODEX + codex_mcp() + CODEX_LINE + [self.prompt("rev")])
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

    def test_without_the_mcp_server(self):
        """crew.json "mcp": false starts agents without rex-crew's MCP tools;
        OpenCode never gets them (its MCP servers run in its shared service,
        which can't tell its panes apart)."""
        self.edit_crew("demo", lambda c: c.update(mcp=False))
        self.assertEqual(self.restart("dev", "--fresh"),
                         ["claude"] + CLAUDE + ["-n", "demo/dev", "--settings",
                                                self.settings("dev"), self.prompt("dev")])
        self.set_slot("rev", session="R1")
        self.assertEqual(self.restart("rev"), ["codex", "resume", "R1"] + CODEX + CODEX_LINE)
        self.assertNotIn("--mcp-config", self.restart("oc"))
        self.edit_crew("demo", lambda c: c.update(mcp="no"))
        r = self.run_cli("restart", "dev", cwd=self.root)
        self.assertEqual(r.code, 1)
        self.assertIn('"mcp" is true or false', r.err)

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
        # (started_fresh was written by `up` already, so it keeps its place.)
        self.assertEqual(list(slot), ["block_id", "started_fresh", "session", "agent",
                                      "started_at", "launched"])
        self.assertEqual((slot["agent"], slot["started_at"], slot["launched"],
                          slot["started_fresh"]),
                         ("claude", "2026-01-02T03:04:05Z", {"effort": "high", "model": "opus"},
                          False))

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
        self.assertEqual(out.replace("optional arguments:", "options:"), (
            "usage: rex-crew restart [-h] [--fresh] [--force] [--stale] [--all] [--leaders]\n"
            "                        [--all-projects] [--all-hosts] [--dry-run] [--json]\n"
            "                        [name]\n\n"
            "restart the agent in a member's pane\n\n"
            "positional arguments:\n  name            crew name or `leader`\n\n"
            "options:\n  -h, --help      show this help message and exit\n"
            "  --fresh         start a new session\n"
            "  --force         restart even a working agent, or one with background tasks\n"
            "  --stale         instead of a name: every member on an older model than its\n"
            "                  setting starts now, or whose setting changed since it\n"
            "                  started, each once it is idle\n"
            "  --all           instead of a name: every running agent, each once it is idle\n"
            "  --leaders       with --stale or --all: the leaders too, each only right now\n"
            "                  if it is idle with no draft (else how to restart it by hand)\n"
            "  --all-projects  with --stale or --all: every crew on this machine\n"
            "  --all-hosts     with --stale or --all: every crew here and on every host in\n"
            "                  `rex hosts`\n"
            "  --dry-run       with --stale or --all: say who, change nothing\n"
            "  --json          with --stale or --all: print the result as JSON\n"))
        for args, error in ((["dev", "rev"], "unrecognized arguments: rev"),
                            (["dev", "--fres"], "unrecognized arguments: --fres")):
            with self.subTest(args=args):
                r = self.fails("restart", *args, cwd=self.root, code=2)
                self.assertIn(error, usage_error_key(r.err)["error"])
        for args, error in (
                ([], "name a member (or `leader`), or pass --stale or --all"),
                (["dev", "--stale"], "give a name, or --stale or --all, not both"),
                (["--stale", "--force"], "--force goes with a name"),
                (["dev", "--dry-run"], "--dry-run goes with --stale or --all"),
                (["dev", "--all-hosts"], "--all-hosts goes with --stale or --all")):
            with self.subTest(args=args):
                r = self.fails("restart", *args, cwd=self.root, code=1)
                self.assertTrue(r.err.startswith("rex-crew: " + error), r.err)



class StaleTest(RestartCase):
    """restart --stale / --all: members on an older model than their setting
    starts now, or whose setting changed since they started, restarted each
    once it is idle (the re-crew's pending list), sessions resumed."""

    T1, T2 = "2026-01-02T03:00:00Z", "2026-01-02T03:01:00Z"

    def setUp(self):
        super().setUp()
        def opus(c):
            c["crew"][0]["model"] = "opus"
        self.edit_crew("demo", opus)
        self.set_slot("dev", started_at=self.T1,
                      launched={"pid": self.fake_rex().pid(self.b("dev")), "effort": None,
                                "model": "opus"})
        self.write_json(os.path.join(self.state_home, "models.json"), {
            "running": {"demo/dev": {"id": "claude-opus-5-5", "name": "Opus 5.5",
                                     "started_id": "claude-opus-5-5", "started_at": self.T1}},
            "newest": {"claude": {"opus": {"id": "claude-opus-5-6", "name": "Opus 5.6",
                                           "started_at": self.T2}}}})

    def b(self, name):
        return self.slot(name)["block_id"]

    def state_of(self, name, state):
        rex = self.fake_rex()
        rex.blocks[self.b(name)]["status"] = [{"state": state, "msg": "", "updated_at": "9"}]
        rex.save()

    def pending(self):
        return self.state("demo").get("recrew_pending", {})

    def test_dry_run(self):
        ran = len(self.pane("dev")["ran"])
        r = self.ok("restart", "--stale", "--dry-run", cwd=self.root)
        self.assertEqual(r.out, "project demo:\n"
                                "  dev: would restart (runs Opus 5.5; its setting starts Opus 5.6 "
                                "now)\n"
                                "(dry run: nothing was restarted)\n")
        self.assertEqual(len(self.pane("dev")["ran"]), ran)
        self.assertEqual(self.pending(), {})

    def test_an_idle_one_now(self):
        self.state_of("dev", "idle")
        r = self.ok("restart", "--stale", cwd=self.root)
        lines = r.out.splitlines()
        self.assertEqual(lines[0], "project demo:")
        self.assertTrue(lines[1].startswith("  dev: restarted: claude "), lines)
        self.assertTrue(lines[1].endswith(" (runs Opus 5.5; its setting starts Opus 5.6 now)"),
                        lines)
        self.assertEqual(len(lines), 2)
        self.assertIn("--model opus", self.pane("dev")["ran"][-1])
        self.assertEqual(self.pending(), {})
        self.assertNotEqual(self.slot("dev")["started_at"], self.T1)

    def test_a_busy_one_once_idle(self):
        self.state_of("dev", "working")
        ran = len(self.pane("dev")["ran"])
        r = self.ok("restart", "--stale", "--json", cwd=self.root)
        self.assertEqual(r.json(), {"dry_run": False, "projects": [{"name": "demo", "members": [
            {"name": "dev", "why": ["runs Opus 5.5; its setting starts Opus 5.6 now"],
             "action": "pending", "state": "working"}]}]})
        self.assertEqual(len(self.pane("dev")["ran"]), ran)
        self.assertEqual(self.pending()["dev"]["action"], "restart")
        self.assertIs(self.pending()["dev"]["fresh"], False)
        self.state_of("dev", "idle")
        self.ok("recrew", "--apply-pending", cwd=self.root)  # what the relay does each tick
        self.assertEqual(self.pending(), {})
        self.assertEqual(len(self.pane("dev")["ran"]), ran + 1)

    def test_a_setting_changed_since_it_started(self):
        def gpt(c):
            c["crew"][1]["model"] = "gpt-6"
        self.edit_crew("demo", gpt)
        self.set_slot("rev", launched={"pid": self.fake_rex().pid(self.b("rev")),
                                       "effort": None, "model": None})
        out = self.ok("restart", "--stale", "--dry-run", cwd=self.root).out
        self.assertIn("  rev: would restart (model gpt-6, started with default)\n", out)

    def test_a_switched_one_is_left_alone(self):
        def switched(m):
            m["running"]["demo/dev"]["id"] = "claude-sonnet-5-5"
        self.edit_json(os.path.join(self.state_home, "models.json"), switched)
        self.assertEqual(self.ok("restart", "--stale", "--dry-run", cwd=self.root).out,
                         "project demo:\n  nothing to restart\n(dry run: nothing was restarted)\n")

    def test_all_and_the_leaders(self):
        out = self.ok("restart", "--all", "--dry-run", cwd=self.root).out
        names = [l.split(":")[0].strip() for l in out.splitlines()[1:-1]]
        self.assertEqual(names, ["dev", "rev", "oc"])  # running agents; not sh, not the leader
        self.leader_runs_claude()
        out = self.ok("restart", "--all", "--leaders", "--dry-run", cwd=self.root).out
        self.assertEqual([l.split(":")[0].strip() for l in out.splitlines()[1:-1]],
                         ["leader", "dev", "rev", "oc"])

    def leader_runs_claude(self):
        rex = self.fake_rex()
        rex.blocks[self.b("leader")]["process"] = dict(rex.blocks[self.b("dev")]["process"])
        rex.save()

    def test_a_leader_is_never_queued(self):
        self.leader_runs_claude()
        self.state_of("leader", "working")
        r = self.ok("restart", "--all", "--leaders", "--json", cwd=self.root).json()
        leader = r["projects"][0]["members"][0]
        self.assertEqual(leader, {"name": "leader", "why": [], "action": "by hand",
                                  "hold": "it is working",
                                  "command": self.cli + " restart leader"})
        self.assertNotIn("leader", self.pending())
        out = self.ok("restart", "--all", "--leaders", "--fresh", cwd=self.root).out
        self.assertIn("  leader: restart it by hand (it is working): `%s restart leader --fresh`\n"
                      % self.cli, out)
        self.assertNotIn("leader", self.pending())

    def hold(self, **env):
        r = self.ok("restart", "--all", "--leaders", "--json", cwd=self.root, env=env).json()
        leader = r["projects"][0]["members"][0]
        self.assertEqual(leader["name"], "leader")
        return leader.get("hold")

    def leader_screen(self, vt):
        rex = self.fake_rex()
        rex.blocks[self.b("leader")]["vt"] = read_vt(vt)
        rex.save()

    def test_a_leader_restarts_only_when_clearly_safe(self):
        self.leader_runs_claude()
        self.state_of("leader", "idle")
        self.leader_screen("02-text.vt")  # a draft at its prompt
        self.assertEqual(self.hold(), "its prompt may hold a draft")
        self.leader_screen("06-no-cursor.vt")  # can't tell
        self.assertEqual(self.hold(), "its prompt may hold a draft")
        self.leader_screen("01-empty-input.vt")
        self.assertEqual(self.hold(REX_BLOCK=self.b("leader")), "this command runs in its pane")
        for state in ("blocked", "working", "unknown"):
            with self.subTest(state=state):
                self.state_of("leader", state)
                self.assertEqual(self.hold(), "it is " + state)
        self.state_of("leader", "idle")
        ran = len(self.pane("leader")["ran"])
        r = self.ok("restart", "--all", "--leaders", "--json", cwd=self.root).json()
        leader = r["projects"][0]["members"][0]
        self.assertEqual(leader["action"], "restarted")
        self.assertEqual(len(self.pane("leader")["ran"]), ran + 1)
        self.assertEqual(self.pane("leader")["ran"][-1], leader["command"])

    def test_a_codex_leader_is_always_by_hand(self):
        def codex(c):
            c["leader"] = {"agent": "codex"}
        self.edit_crew("demo", codex)
        rex = self.fake_rex()
        rex.blocks[self.b("leader")]["process"] = dict(rex.blocks[self.b("rev")]["process"])
        rex.save()
        self.state_of("leader", "idle")
        self.leader_screen("01-empty-input.vt")
        self.assertEqual(self.hold(), "its prompt may hold a draft")  # it has no input marker

    def test_all_projects_and_other_hosts(self):
        res = {"dry_run": True, "projects": [{"name": "api", "members": [
            {"name": "w", "why": ["runs Opus 5.5; its setting starts Opus 5.6 now"],
             "action": "would restart", "state": "idle"}]}]}
        rex = self.fake_rex()
        rex.remotes = {
            "new.ts.net": {"answers": {"whoami": {"host_id": "new-host"},
                                       "do crew_restart": {"result": json.dumps(res)}}},
            "old.ts.net": {"answers": {"whoami": {"host_id": "old-host"}, "do crew_restart": {
                "code": 1, "err": "error: no action named crew_restart"}}},
            "self.ts.net": {"answers": {"whoami": {"host_id": "fake-host"}}}}
        rex.save()
        hosts = {"REX_CREW_HOSTS": "new.ts.net old.ts.net self.ts.net"}
        r = self.ok("restart", "--stale", "--all-hosts", "--dry-run", cwd=self.path("."),
                    env=hosts)
        self.assertEqual(r.out.splitlines(), [
            "project demo:",
            "  dev: would restart (runs Opus 5.5; its setting starts Opus 5.6 now)",
            "new: project api:",
            "  w: would restart (runs Opus 5.5; its setting starts Opus 5.6 now)",
            "skipped host old.ts.net: no crew_restart action there (rex-crew is missing or "
            "older than this one)",
            "skipped host self.ts.net: it answered as this machine's own Rex server (its "
            "address may not answer); this machine's crews are above",
            "(dry run: nothing was restarted)"])
        self.fake_rex().load()
        self.assertEqual([d["argv"][-1] for d in self.fake_rex().get("remote_do")], [
            '{"all": false, "leaders": false, "fresh": false, "dry_run": true}'] * 2)


if __name__ == "__main__":
    unittest.main()
