"""Fake commands (claude, brew, xcode-select) and the work rex-crew leaves to
a detached process (status line refresh, cycle cache), run on demand."""

import json
import os
import shutil
import subprocess
import unittest

from cli.harness import CliCase, both_paths, session_dir

APP = {"client_id": "client:app-1", "connection_state": "connected",
       "info": {"kind": "app", "label": "Mac"}, "session_ids": []}


class FakeCommandsTest(CliCase):

    def run_fake(self, name, *args):
        p = subprocess.run([name] + list(args), env=self.env, capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def test_they_shadow_the_real_ones(self):
        path = self.env["PATH"]
        for name in ("claude", "brew", "xcode-select"):
            self.assertEqual(shutil.which(name, path=path),
                             os.path.join(session_dir(), "bin", name))

    def test_defaults_rules_and_records(self):
        self.assertEqual(self.run_fake("xcode-select", "-p"),
                         (0, "/Library/Developer/CommandLineTools\n", ""))
        self.assertEqual(self.run_fake("claude", "plugin", "list", "--json"),
                         (2, "", "fake claude: unsupported: plugin list --json\n"))
        self.fake_command("claude", {"argv": ["plugin", "list"], "out": "[]\n"},
                          {"argv": ["plugin"], "code": 1, "err": "nope\n"})
        self.assertEqual(self.run_fake("claude", "plugin", "list", "--json"), (0, "[]\n", ""))
        self.assertEqual(self.run_fake("claude", "plugin", "install", "x"), (1, "", "nope\n"))
        self.fake_command("xcode-select", {"argv": ["-p"], "code": 2, "err": "no CLT\n"})
        self.assertEqual(self.run_fake("xcode-select", "-p")[0], 2)  # newest rule first
        self.assertEqual([c["argv"] for c in self.calls("claude")],
                         [["plugin", "list", "--json"]] * 2 + [["plugin", "install", "x"]])
        with self.assertRaises(ValueError):
            self.fake_command("osascript")


@both_paths
class StatuslineRefreshTest(CliCase):

    def test_the_users_own_line_comes_from_a_background_refresh(self):
        self.write_json(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"),
                        {"statusLine": {"type": "command",
                                        "command": "printf 'base line\\n'; echo $REX_CREW_STATUSLINE"}})
        data = json.dumps({"session_id": "s1", "cwd": self.work,
                           "model": {"id": "claude-opus-5-5", "display_name": "Opus"}})
        first = self.ok("statusline", "--claude", "--base", "show", stdin=data)
        self.assertEqual(len(first.lines()), 1)  # nothing cached yet: never waits for it
        refresh, = self.detached()
        cache = os.path.join(self.state_home, "statusline", "s1.json")
        self.assertEqual(refresh["argv"][:3], ["statusline", "--claude-refresh", cache])
        self.assertEqual(refresh["argv"][-2:], ["--base-command",
                                                "printf 'base line\\n'; echo $REX_CREW_STATUSLINE"])
        self.assertEqual(self.read_json(cache + ".in"), json.loads(data))
        self.run_detached(refresh)
        self.assertEqual(self.read_json(cache)["lines"], ["base line", "1"])
        second = self.ok("statusline", "--claude", "--base", "show", stdin=data)
        self.assertEqual(second.lines()[1:], ["base line", "1"])
        self.assertEqual(len(self.detached()), 1)  # fresh: no second refresh
        self.assertEqual(self.rex_calls(), [])


class CycleTest(CliCase):

    def test_cycle_switches_the_app_and_refreshes_in_the_background(self):
        root = self.init_crew()
        b = self.crew_tab()
        rex = self.fake_rex()
        rex.answers["client ls"] = {"clients": [APP]}
        r = self.ok("cycle", "next", cwd=root, env={"REX_BLOCK": b["leader"]})
        self.assertEqual(r.out, "demo · local (1 of 1)\n")
        self.assertEqual(r.err, "")
        sid = rex.sessions[0]["session_id"]
        self.assertEqual(rex.get("focused"), "window:demo-1")
        selected, = rex.get("selected")
        self.assertEqual((selected["client"], selected["args"][0]), ("client:app-1", "--args"))
        self.assertEqual(json.loads(selected["args"][1]),
                         {"session_id": sid, "window_id": "window:demo-1"})
        refresh, = self.detached()
        self.assertEqual(refresh["argv"], ["cycle", "--refresh"])
        # The refresh caches the other hosts' tabs: one answers, one doesn't.
        rex.remotes["pro"] = {"answers": {"do crew_projects": {"host_id": "pro-host", "projects": [
            {"name": "far", "root": "/w/far", "crew": ["a"], "config": True,
             "tab": {"session_id": "rs", "window_id": "rw", "blocks": ["rb"]}}]}}}
        self.run_detached(refresh, env={"REX_CREW_HOSTS": "pro,gone"})
        cache = self.read_json(self.state_home, "cycle-hosts.json")
        self.assertEqual(cache["hosts"], ["pro", "gone"])
        self.assertEqual([(r["name"], r["tab"]["window_id"]) for r in cache["rows"]["pro"]],
                         [("far", "rw")])
        self.assertEqual(cache["skipped"], [{"host": "gone",
                                             "reason": "gone: fake rex: gone: host unreachable"}])
        self.assertEqual(len(self.detached()), 1)

    def test_no_app(self):
        root = self.init_crew()
        b = self.crew_tab()
        r = self.ok("cycle", "next", cwd=root, env={"REX_BLOCK": b["leader"]})
        self.assertEqual(r.err, "rex-crew: no Rex app is connected\n")


if __name__ == "__main__":
    unittest.main()
