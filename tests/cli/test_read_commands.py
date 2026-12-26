"""Commands that read Rex (status, peek, overview, whoami), against the fake."""

import os
import unittest

from cli.harness import CliCase

HEADER = ("NAME         AGENT     PANE     STATE     EFFORT           MODEL          RUNS                     "
          "DETAIL")


class StatusTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()

    def test_a_running_crew(self):
        b = self.crew_tab()
        rex = self.fake_rex()
        rex.blocks[b["dev"]]["status"] = [{"state": "working", "msg": "running tests",
                                          "updated_at": "2"}]
        before = self.snapshot()
        r = self.ok("status", cwd=self.root)
        self.assertEqual(r.lines(), [
            "project demo  root %s" % self.root,
            "tab window:demo-1  relay stopped",
            HEADER,
            "leader       claude    open     idle      -                -              -                        ",
            "dev          claude    open     working   -                -              -                        "
            "running tests",
            "rev          codex     open     idle      -                -              -                        "])
        # status reads Rex and the agents' command lines, never writes to a pane
        self.assertEqual({tuple(c["argv"][:2]) for c in self.rex_calls()},
                         {("api", "call"), ("block", "call")})
        self.assertEqual(sorted(c["argv"][-1] for c in self.ps_calls()),
                         [str(rex.pid(b[n])) for n in ("leader", "dev", "rev")])
        # it records what each agent was started with, writes a snapshot for
        # the status line and starts the relay (its log opened); the crew
        # config is left alone
        self.assertEqual(self.changes(before), {
            "added": ["state/projects/demo.relay.log", "state/projects/demo.status.json"],
            "removed": [], "changed": ["state/projects/demo.json"]})
        crew_dir = os.path.dirname(self.home_crew_path("demo"))  # the relay's -p
        self.assertEqual(self.detached(), [{"argv": ["-p", crew_dir, "relay"], "cwd": self.root}])
        self.assertEqual(self.state("demo")["crew"]["dev"]["launched"],
                         {"pid": rex.pid(b["dev"]), "effort": None, "model": None})

    def test_settings_read_from_the_running_command_line(self):
        b = self.crew_tab()
        rex = self.fake_rex()
        rex.ps[str(rex.pid(b["dev"]))] = "claude --effort high --model opus"
        dev = self.ok("status", "--json", cwd=self.root).json()["members"][1]
        self.assertEqual((dev["effort"], dev["model"]),
                         ({"value": None, "source": "agent default", "running": "high"},
                          {"value": None, "source": "agent default", "running": "opus"}))
        self.assertIn("-, high until restart", self.ok("status", cwd=self.root).lines()[4])

    def test_closed_and_stopped_panes(self):
        b = self.crew_tab()
        rex = self.fake_rex()
        del rex.blocks[b["rev"]]
        rex.blocks[b["dev"]].update(process=None, status=[])
        rex.blocks[b["leader"]]["status"] = [{"state": "blocked", "msg": "needs approval",
                                             "updated_at": "3"}]
        r = self.ok("status", cwd=self.root)
        self.assertEqual(r.lines()[3:], [
            "leader       claude    open     blocked   -                -              -                        "
            "needs approval",
            "dev          claude    open     stopped   -                -              -                        ",
            "rev          codex     missing  -         -                -              -                        "])
        members = self.ok("status", "--json", cwd=self.root).json()["members"]
        self.assertEqual([(m["pane"], m["running"], m["state"]) for m in members],
                         [("open", True, "blocked"), ("open", False, None),
                          ("missing", False, None)])

    def test_no_tab(self):
        self.fake_rex()
        r = self.ok("status", cwd=self.root)
        self.assertEqual(r.lines()[1], "tab not open (run `rex-crew open demo`)  relay stopped")
        self.assertEqual([l.split()[2] for l in r.lines()[3:]], ["missing"] * 3)

    def test_rex_not_answering(self):
        self.fake_rex()  # then back to the guard: a server that doesn't answer
        self.env["REX_BIN"] = os.path.join(os.path.dirname(self.env["REX_BIN"]), "rex")
        r = self.fails("status", cwd=self.root)
        self.assertEqual(r.err, "rex-crew: rex api call session.list: "
                                "fake rex: no Rex is set up for this test\n")


class PeekTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()

    def test_peek(self):
        b = self.crew_tab()
        rex = self.fake_rex()
        rex.blocks[b["rev"]]["screen"] = "line1\n\nline2\n   \n\n"
        self.assertEqual(self.ok("peek", "rev", cwd=self.root).out, "line1\n\nline2\n")
        self.assertEqual(self.ok("peek", "rev", "--compact", cwd=self.root).out, "line1\nline2\n")
        rex.blocks[b["dev"]]["screen"] = "\n".join("l%d" % i for i in range(30))
        self.assertEqual(self.ok("peek", "dev", "--lines", "3", cwd=self.root).out,
                         "l27\nl28\nl29\n")
        self.assertEqual(self.rex_calls()[-1]["argv"],
                         ["capture", "-s", b["dev"], "-b", b["dev"], "--trim", "--unwrap"])

    def test_errors(self):
        self.fake_rex()
        self.assertEqual(self.fails("peek", "dev", cwd=self.root).err,
                         "rex-crew: dev has no pane yet\n")
        self.assertEqual(self.fails("peek", "nobody", cwd=self.root).err,
                         "rex-crew: no crew member named 'nobody'\n")
        self.edit_state("demo", lambda s: s["crew"].setdefault("dev", {}).update(
            block_id="block:closed"))
        r = self.fails("peek", "dev", cwd=self.root)
        self.assertIn("block not found: block:closed", r.err)


class OverviewAndWhoamiTest(CliCase):

    def test_overview(self):
        root = self.init_crew()
        b = self.crew_tab()
        self.fake_rex().blocks[b["dev"]]["status"] = [{"state": "working", "updated_at": "2"}]
        self.assertEqual(self.ok("overview", cwd=root).lines(), [
            "demo                 local          1 working · 1 idle",
            "                                    crew: dev, rev"])
        row = self.ok("overview", "--json", cwd=root).json()[0]
        self.assertEqual((row["name"], row["host_name"], row["text"]),
                         ("demo", "local", "1 working · 1 idle"))

    def test_whoami_in_a_crew_pane(self):
        root = self.init_crew()
        b = self.crew_tab()
        self.assertEqual(self.ok("whoami", cwd=root, env={"REX_BLOCK": b["dev"]}).out,
                         "dev in project demo\n")
        self.assertEqual(self.ok("whoami", "--json", env={"REX_BLOCK": b["leader"]}).json(),
                         {"block_id": b["leader"], "project": "demo", "name": "leader"})
        self.assertEqual(self.ok("whoami", env={"REX_BLOCK": "block:other"}).out,
                         "not a rex-crew pane\n")

    def test_whoami_with_a_project_that_doesnt_exist(self):
        # REX_CREW_PROJECT without a pane is trusted only for a project that
        # exists (it answered "dev in project nope" before 0c).
        self.init_crew()
        env = {"REX_CREW_PROJECT": "nope", "REX_CREW_NAME": "dev"}
        want = "rex-crew: no project named 'nope'; run `rex-crew projects` to list them\n"
        for args in (["whoami"], ["whoami", "--json"]):
            with self.subTest(args=args):
                r = self.run_cli(*args, env=env)
                self.assertEqual((r.code, r.out, r.err), (1, "", want))
        # One that exists still answers.
        self.assertEqual(self.ok("whoami", env={"REX_CREW_PROJECT": "demo",
                                                "REX_CREW_NAME": "dev"}).out,
                         "dev in project demo\n")

    def test_whoami_trusts_the_env_when_the_state_cant_be_read(self):
        # A sandbox that hides rex-crew's state: no telling whether the
        # project exists, so the env is the answer, as before.
        self.init_crew()
        projects = os.path.join(self.state_home, "projects")
        os.makedirs(projects, exist_ok=True)
        os.chmod(projects, 0)
        self.addCleanup(os.chmod, projects, 0o755)
        self.assertEqual(self.ok("whoami", env={"REX_CREW_PROJECT": "nope",
                                                "REX_CREW_NAME": "dev"}).out,
                         "dev in project nope\n")


if __name__ == "__main__":
    unittest.main()
