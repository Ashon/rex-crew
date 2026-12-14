"""Commands that change Rex (up, open, restart, send through the relay),
against the fake: what they create, type and record."""

import os
import re
import shlex
import shutil
import subprocess
import sys
import unittest

from cli.harness import CliCase, both_paths, target


class FakeTabCase(CliCase):

    def shell_pane(self, label="term"):
        """A shell pane in a session of its own, where `up` runs."""
        rex = self.fake_rex()
        if "block:me" not in rex.blocks:
            rex.block(rex.window(rex.session("main"), "work"), label, block_id="block:me")
        return "block:me"

    def up(self, name="demo", *args, **kw):
        root = self.registry()[name]["root"]
        return self.ok("up", *args, cwd=root, env={"REX_BLOCK": self.shell_pane()}, **kw)

    def pane(self, member, name="demo"):
        st = self.state(name)
        b = st["leader" if member == "leader" else "crew"]
        b = b["block_id"] if member == "leader" else b[member]["block_id"]
        return self.fake_rex().blocks[b]

    def launched(self, member, name="demo"):
        """The last command line typed and run in member's pane, as argv."""
        ran = self.pane(member, name)["ran"]
        return shlex.split(ran[-1]) if ran else None


def pairs(argv):
    return [argv[i:i + 2] for i in range(len(argv) - 1)]


def native_python(path):
    """The Python the native build starts the relay with (selfstart.rs
    self_python(), design 6.1): the first that runs Python 3.8 or later of
    Homebrew's bin/python3, its newest opt/python@3.X, /usr/bin/python3 (on
    macOS only with developer tools) and python3 on PATH."""
    brew = ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew")
    found = [os.path.join(p, "bin", "python3") for p in brew]
    for p in brew:
        opt = os.path.join(p, "opt")
        kegs = []
        for name in os.listdir(opt) if os.path.isdir(opt) else []:
            m = re.match(r"^python@3\.(\d+)$", name)
            bin_ = os.path.join(opt, name, "bin", "python3")
            if m and os.path.isfile(bin_):
                kegs.append((int(m.group(1)), bin_))
        if kegs:
            found.append(max(kegs)[1])
    found.append("/usr/bin/python3")
    on_path = shutil.which("python3", path=path or "")
    if on_path:
        found.append(on_path)

    def developer_tools():
        link = "/var/db/xcode_select_link"
        chosen = os.environ.get("DEVELOPER_DIR") or (
            os.readlink(link) if os.path.islink(link) else None)
        dirs = [chosen] if chosen else [d for d in (
            "/Applications/Xcode.app/Contents/Developer", "/Library/Developer/CommandLineTools")
            if os.path.isdir(d)][:1]
        return any(os.path.isfile(os.path.join(d, "usr", "bin", "python3")) for d in dirs)

    for c in dict.fromkeys(found):
        if not os.path.exists(c):
            continue
        if c == "/usr/bin/python3" and sys.platform == "darwin" and not developer_tools():
            continue
        if subprocess.run([c, "-c", "import sys; sys.exit(sys.version_info < (3, 8))"],
                          stdin=subprocess.DEVNULL).returncode == 0:
            return c
    return "python3"


# Both ways on every run: what only the stub's start path computes (the hints'
# cli_name(), the detached argv) is checked here against the python3 path.
@both_paths(always=True)
class UpTest(FakeTabCase):

    def test_up_from_a_shell_pane(self):
        root = self.init_crew()
        r = self.up()
        lines = r.lines()
        self.assertEqual(lines[:2], ["project demo: tab window:work-1", "  added panes: dev, rev"])
        self.assertTrue(lines[2].startswith("  started dev          claude --permission-mode auto"))
        self.assertTrue(lines[3].startswith("  started rev          codex --approve-for-me"))
        self.assertEqual(lines[4], "  crew status line: added to .claude/settings.local.json")
        self.assertEqual(r.err, "")
        rex = self.fake_rex()
        # This pane became the leader; the crew split in beside it.
        st = self.state("demo")
        self.assertEqual(st["leader"]["block_id"], "block:me")
        self.assertEqual(rex.blocks["block:me"]["label"], "leader")
        self.assertEqual(rex.blocks["block:me"]["ran"], [])  # up doesn't start the leader
        for name in ("dev", "rev"):
            pane = self.pane(name)
            self.assertEqual((pane["window_id"], pane["label"], pane["cwd"]),
                             ("window:work-1", name, root))
            self.assertEqual(pane["env"], {"REX_CREW_PROJECT": "demo", "REX_CREW_NAME": name,
                                           "REX_CREW_HOME": self.state_home,
                                           "REX_CREW_CONFIG_HOME": self.config_home})
            self.assertEqual(pane["keys"], ["ctrl+e", "ctrl+u", "enter"])
            self.assertEqual(st["crew"][name]["agent"], self.launched(name)[0])
        dev = self.launched("dev")
        self.assertEqual(dev[:5], ["claude", "--permission-mode", "auto", "-n", "demo/dev"])
        self.assertIn("brief dev` now and follow it", dev[-1])
        # The registry, and the relay it would start.
        self.assertEqual(self.registry(), {"demo": {"root": root,
                                                    "config": self.home_crew_path("demo")}})
        self.assertEqual(self.detached(), [{"argv": ["-p", os.path.dirname(
            self.home_crew_path("demo")), "relay"], "cwd": root}])
        if self.mode == "python" and not self.runs_natively("up"):
            # The interpreter it runs under, passed on.
            self.assertEqual(self.detached_pythons(), [self.interpreter or sys.executable])
        elif self.runs_natively("up"):
            # The native build has none: it picks one as design 6.1 says.
            self.assertEqual(self.detached_pythons(), [native_python(self.env.get("PATH"))])

    def test_up_again_changes_nothing_in_rex(self):
        self.init_crew()
        self.up()
        writes = len(self.rex_calls())
        r = self.up()
        self.assertIn("  every pane is already running", r.lines())
        self.assertEqual([len(self.pane(n)["ran"]) for n in ("dev", "rev")], [1, 1])
        typed = [c["argv"][0] for c in self.rex_calls()[writes:]]
        self.assertNotIn("send", typed)

    def test_up_needs_a_pane(self):
        root = self.init_crew()
        self.fake_rex()
        r = self.fails("up", cwd=root)
        self.assertIn("`rex-crew up` must run inside a Rex pane", r.err)
        r = self.fails("up", cwd=root, env={"REX_BLOCK": "block:gone"})
        self.assertEqual(r.err, "rex-crew: this pane (block:gone) is not open in Rex\n")


class OpenTest(FakeTabCase):

    def test_open_creates_a_session_and_starts_the_leader(self):
        root = self.init_crew()
        rex = self.fake_rex()
        r = self.ok("open", cwd=root)
        self.assertEqual(r.lines()[0], "project demo: opened new tab window:fake-demo-2")
        self.assertEqual([s["label"] for s in rex.sessions], ["demo"])
        self.assertEqual(rex.get("focused"), "window:fake-demo-2")
        self.assertEqual([b["label"] for b in rex.blocks.values()], ["leader", "dev", "rev"])
        self.assertEqual(self.launched("leader")[:5],
                         ["claude", "--permission-mode", "auto", "-n", "demo/leader"])


class RestartTest(FakeTabCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.up()
        self.virtual_clock()  # stop_agent's waits cost nothing

    def test_restart_stops_the_agent_and_starts_it_again(self):
        old_pid = self.pane("dev")["process"]["foreground"]["pid"]
        r = self.ok("restart", "dev", cwd=self.root)
        self.assertTrue(r.out.startswith("restarted dev: claude --permission-mode auto"))
        pane = self.pane("dev")
        self.assertEqual(pane["keys"][3:], ["ctrl+c", "ctrl+e", "ctrl+u", "enter"])
        self.assertEqual(pane["ran"][0], pane["ran"][1])
        self.assertNotEqual(pane["process"]["foreground"]["pid"], old_pid)

    def test_an_agent_that_wont_stop(self):
        self.pane("dev")["stubborn"] = True
        r = self.fails("restart", "dev", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: could not stop the agent in dev's pane\n")
        # three ctrl+c, then signals to its pid, which is no real process
        self.assertEqual(self.pane("dev")["keys"][3:], ["ctrl+c"] * 3)
        self.assertEqual(len(self.pane("dev")["ran"]), 1)

    def test_no_pane(self):
        del self.fake_rex().blocks[self.state("demo")["crew"]["rev"]["block_id"]]
        self.assertEqual(self.fails("restart", "rev", cwd=self.root).err,
                         "rex-crew: rev has no open pane; run `rex-crew open`\n")
        self.assertEqual(self.fails("restart", "nobody", cwd=self.root).err,
                         "rex-crew: no crew member named 'nobody'\n")


class AgentSettingsTest(FakeTabCase):
    """Effort and model reach the start command as each agent spells them
    (from SettingsModelPerAgentTest and friends, now through up and open)."""

    def crew(self, crew, defaults=None, leader=None):
        self.init_crew(crew=())
        self.fake_rex()

        def change(cfg):
            cfg["crew"] = crew
            if defaults is not None:
                cfg["defaults"] = defaults
            if leader is not None:
                cfg["leader"] = leader
        self.edit_crew("demo", change)

    def test_claude_and_codex_spellings(self):
        self.crew([{"name": "c", "agent": "claude", "effort": "high", "model": "opus"},
                   {"name": "x", "agent": "codex", "effort": "xhigh", "model": "gpt-6"}])
        r = self.up()
        self.assertEqual(r.err, "")
        c, x = self.launched("c"), self.launched("x")
        self.assertIn(["--effort", "high"], pairs(c))
        self.assertIn(["--model", "opus"], pairs(c))
        self.assertIn(["-c", 'model_reasoning_effort="xhigh"'], pairs(x))
        self.assertIn(["-m", "gpt-6"], pairs(x))

    def test_crew_defaults_skip_the_leader(self):
        self.crew([{"name": "c", "agent": "claude"}], defaults={"effort": "medium"},
                  leader={"agent": "claude", "model": "opus"})
        self.ok("open", cwd=self.registry()["demo"]["root"])
        lead = self.launched("leader")
        self.assertNotIn("--effort", lead)
        self.assertIn(["--model", "opus"], pairs(lead))
        self.assertIn(["--effort", "medium"], pairs(self.launched("c")))

    def test_a_raw_arg_wins_with_a_warning(self):
        self.crew([{"name": "b", "agent": "claude", "effort": "low", "model": "opus",
                    "args": ["--effort=high", "--model", "x"]},
                   {"name": "x", "agent": "codex", "effort": "low",
                    "args": ["-c", "model_reasoning_effort=high"]}])
        r = self.up()
        b, x = self.launched("b"), self.launched("x")
        self.assertEqual(b.count("--model"), 1)
        self.assertNotIn("low", b)
        self.assertIn("--effort=high", b)
        self.assertNotIn('model_reasoning_effort="low"', x)
        self.assertIn('"args" sets the effort too (--effort=high)', r.err)
        self.assertIn('"args" sets the model too (--model)', r.err)
        self.assertIn("model_reasoning_effort=high", r.err)

    def test_a_default_model_reaches_only_its_agent(self):
        self.crew([{"name": "c1", "agent": "claude"}, {"name": "x1", "agent": "codex"}],
                  defaults={"model": {"claude": "opus"}})
        self.up()
        self.assertIn(["--model", "opus"], pairs(self.launched("c1")))
        x = self.launched("x1")
        self.assertNotIn("-m", x)  # codex never gets a claude model
        self.assertNotIn("opus", x)


class RelayFollowsMoveTest(FakeTabCase):

    def test_a_relay_keeps_serving_a_crew_that_moved(self):
        root = self.init_crew()
        self.up()
        self.virtual_clock()  # the relay's waits: 1 ms real each
        relay = self.start_cli("-p", os.path.dirname(self.home_crew_path("demo")), "relay",
                               cwd=root)
        self.wait_until(lambda: "started for" in self.background_output(relay),
                        what="the relay to start")
        r = self.ok("move", "--to-repo", cwd=root)
        self.assertTrue(os.path.isfile(os.path.join(root, ".rex-crew", "crew.json")))
        self.assertFalse(os.path.exists(self.home_crew_path("demo")))
        # A member whose sandbox can't reach Rex: the message waits in the
        # outbox, and the relay delivers it from the crew's new home.
        guard = os.path.join(os.path.dirname(self.env["REX_BIN"]), "rex")
        r = self.ok("send", "--from", "dev", "rev", "please review", cwd=root,
                    env={"REX_BIN": guard, "REX_CREW_NAME": "dev", "REX_CREW_PROJECT": "demo"})
        self.assertIn("outbox", r.out)
        self.wait_until(lambda: self.pane("rev")["pastes"], what="delivery to rev")
        self.assertIn("please review", self.pane("rev")["pastes"][0])
        self.assertEqual(self.pane("rev")["keys"][-1], "enter")
        self.assertIsNone(relay.poll(), self.background_output(relay))


class ProjectStatuslineTest(FakeTabCase):
    """The crew status line `up` puts in .claude/settings.local.json when a
    member runs Claude Code, and `statusline --remove`."""

    def settings(self):
        return os.path.join(self.root, ".claude", "settings.local.json")

    def setUp(self):
        FakeTabCase.setUp(self)
        self.root = self.init_crew()

    def note(self, r):
        found = [l for l in r.lines() if ".claude/settings.local.json" in l]
        return found[0] if found else None

    def remove(self):
        return self.ok("statusline", "--remove", cwd=self.root).out

    def test_added_beside_other_settings_then_removed(self):
        self.write_json(self.settings(), {"permissions": {"allow": ["Bash(ls)"]}})
        self.assertEqual(self.note(self.up()),
                         "  crew status line: added to .claude/settings.local.json")
        # The whole setting: the build's own path (no rex-crew on the test
        # PATH), padding 0 and a 5 s refreshInterval.
        self.assertEqual(self.read_json(self.settings())["statusLine"], {
            "type": "command",
            "command": shlex.quote(os.path.realpath(self.build())) + " statusline --claude",
            "padding": 0, "refreshInterval": 5})
        self.assertEqual(self.read_json(self.settings())["permissions"], {"allow": ["Bash(ls)"]})
        self.assertIsNone(self.note(self.up()))  # already there
        self.assertEqual(self.remove(), "removed the crew status line from %s\n" % self.settings())
        self.assertEqual(self.read_json(self.settings()), {"permissions": {"allow": ["Bash(ls)"]}})
        self.assertEqual(self.remove(), "no crew status line to remove\n")

    def test_remove_deletes_a_file_it_alone_made(self):
        self.up()
        self.remove()
        self.assertFalse(os.path.exists(self.settings()))
        self.assertTrue(os.path.isdir(os.path.dirname(self.settings())))

    def test_a_foreign_status_line_is_kept(self):
        self.write_json(self.settings(), {"statusLine": {"type": "command", "command": "theirs.sh"}})
        self.assertIn("kept", self.note(self.up()))
        self.assertEqual(self.read_json(self.settings())["statusLine"]["command"], "theirs.sh")
        self.assertEqual(self.remove(), "no crew status line to remove\n")
        self.assertEqual(self.read_json(self.settings())["statusLine"]["command"], "theirs.sh")

    def test_invalid_settings_are_left_alone(self):
        os.makedirs(os.path.dirname(self.settings()))
        with open(self.settings(), "w") as f:
            f.write("{oops")
        self.assertIn("isn't valid JSON", self.note(self.up()))
        with open(self.settings()) as f:
            self.assertEqual(f.read(), "{oops")

    def test_no_claude_member_no_status_line(self):
        def codex_only(cfg):
            cfg["leader"]["agent"] = "codex"
            for m in cfg["crew"]:
                m["agent"] = "codex"
        self.edit_crew("demo", codex_only)
        self.assertIsNone(self.note(self.up()))
        self.assertFalse(os.path.exists(self.settings()))


if __name__ == "__main__":
    unittest.main()
