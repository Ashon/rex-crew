"""Fake commands (claude, brew, xcode-select) and the work rex-crew leaves to
a detached process (status line refresh, cycle cache), run on demand."""

import fcntl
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


@both_paths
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


FAR = {"name": "far", "root": "/w/far", "crew": ["a"], "config": True,
       "tab": {"session_id": "rs", "window_id": "rw", "blocks": ["rb"]}}


@both_paths
class CycleCacheTest(CliCase):
    """How `cycle` uses the other hosts' cached tab list: as is while it's
    fresh (15 s), with a background refresh while it's old (600 s), and with
    a capped wait (2 s) for a refresh when there is none or it's too old. A
    refresh that lands during the wait is tested in-process, in
    test_rex_crew.CycleCacheTest."""

    NOW = 1767323045.0

    def setUp(self):
        CliCase.setUp(self)
        self.root = self.init_crew()
        self.blocks = self.crew_tab()
        self.fake_rex().remotes["pro"] = {"answers": {"do crew_projects": {
            "host_id": "pro-host", "projects": [FAR]}}}
        self.virtual_clock(wall=self.NOW)

    def cache_aged(self, age):
        """Write the list with the real refresh, then make it `age` old."""
        self.ok("cycle", "--refresh", env={"REX_CREW_HOSTS": "local,pro"})
        path = os.path.join(self.state_home, "cycle-hosts.json")
        cache = self.read_json(path)
        self.assertEqual(cache["hosts"], ["pro"])  # "local" is never asked
        self.assertEqual([c["argv"] for c in self.rex_calls() if "-S" in c["argv"]],
                         [["-S", "pro", "--timeout", "3s", "do", "crew_projects", "--origin",
                           "api", "--json", "--args", '{"tabs": true}']])
        cache["at"] = self.NOW - age
        self.write_json(path, cache)

    def cycle(self):
        r = self.ok("cycle", "next", "--json", "--no-focus", cwd=self.root,
                    env={"REX_BLOCK": self.blocks["leader"]})
        out = json.loads(r.out)
        return out["count"], out["hosts_age"], [d["argv"] for d in self.detached()]

    def waited(self):
        return self.clock()["mono"] - 1000.0

    def test_a_fresh_list_is_used_as_is(self):
        self.cache_aged(5)
        self.assertEqual(self.cycle(), (2, 5.0, []))
        self.assertEqual(self.waited(), 0)

    def test_an_older_list_is_used_and_refreshed_in_the_background(self):
        self.cache_aged(16)
        self.assertEqual(self.cycle(), (2, 16.0, [["cycle", "--refresh"]]))
        self.assertEqual(self.waited(), 0)

    def test_no_list_waits_at_most_two_seconds(self):
        self.assertEqual(self.cycle(), (1, None, [["cycle", "--refresh"]]))
        self.assertGreaterEqual(self.waited(), 2.0)
        self.assertLess(self.waited(), 2.1)

    def test_a_too_old_list_is_still_better_than_none(self):
        self.cache_aged(601)
        self.assertEqual(self.cycle(), (2, 601.0, [["cycle", "--refresh"]]))
        self.assertGreaterEqual(self.waited(), 2.0)

    def test_a_list_from_the_future_is_waited_on_then_used(self):
        self.cache_aged(-30)
        self.assertEqual(self.cycle(), (2, 0.0, [["cycle", "--refresh"]]))
        self.assertGreaterEqual(self.waited(), 2.0)

    def test_one_refresh_at_a_time(self):
        os.makedirs(self.state_home, exist_ok=True)
        with open(os.path.join(self.state_home, "cycle-hosts.json.lock"), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.ok("cycle", "--refresh", env={"REX_CREW_HOSTS": "pro"})
        self.assertFalse(os.path.exists(os.path.join(self.state_home, "cycle-hosts.json")))
        self.assertEqual([c for c in self.rex_calls() if "-S" in c["argv"]], [])


class BaseCommandTest(CliCase):
    """Which statusLine command is the user's own line: the project's
    settings over the user's, never the crew's own."""

    def setUp(self):
        CliCase.setUp(self)
        self.root = self.init_crew()

    def settings(self, path, command):
        self.write_json(path, {"statusLine": {"type": "command", "command": command}})

    def base_command(self):
        data = json.dumps({"session_id": "s1", "cwd": self.root,
                           "workspace": {"project_dir": self.root}})
        self.ok("statusline", "--claude", "--base", "show", stdin=data)
        found = self.detached()
        return found[0]["argv"][-1] if found else None

    def test_from_the_users_settings(self):
        self.settings(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"), "mine.sh")
        self.assertEqual(self.base_command(), "mine.sh")

    def test_the_projects_settings_win_and_the_crews_own_is_skipped(self):
        self.settings(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"), "mine.sh")
        self.settings(os.path.join(self.root, ".claude", "settings.json"), "team.sh")
        self.settings(os.path.join(self.root, ".claude", "settings.local.json"),
                      "rex-crew statusline --claude")
        self.assertEqual(self.base_command(), "team.sh")

    def test_none(self):
        self.assertIsNone(self.base_command())


if __name__ == "__main__":
    unittest.main()
