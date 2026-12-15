#!/usr/bin/env python3
"""E2E (real Rex, no server): rex-crew's init.lua lines as Rex itself loads
them, with `rex config check --autostart=false`. It needs the rex CLI, so it
runs before releases with the other E2E scripts, not in CI.
Run: python3 tests/e2e/e2e_config_check.py"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

# Never this pane's Rex: no REX_* reaches rex or rex-crew from here.
for _k in [k for k in os.environ if k.startswith("REX_")]:
    del os.environ[_k]
os.environ["REX_CREW_HOSTS"] = ""

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BUILD = os.path.realpath(os.environ.get("REX_CREW_TEST_BIN")
                         or os.path.join(ROOT, "bin", "rex-crew"))
LUA_DIR = os.path.join(os.path.dirname(os.path.dirname(BUILD)), "rex")  # rex_lua_dir()
with open(BUILD) as _f:
    VERSION = re.search(r'^VERSION = "([^"]+)"$', _f.read(), re.M).group(1)
MARKER = "-- rex-crew: managed line"
APP_CLI = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"  # rex.rs


def rex_cli():
    """The Rex CLI where rex-crew's find_rex() looks (REX_BIN aside: no REX_*
    is set here), or None."""
    for found in (shutil.which("rex"), "/Applications/" + APP_CLI,
                  os.path.expanduser("~/Applications/" + APP_CLI)):
        if found and os.access(found, os.X_OK):
            return found
    return None


def lua_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def written_loader_lines(rex):
    """The lines `install-rex --no-reload` writes into an init.lua (REX_CONFIG,
    in a temporary home): the build's own loader for LUA_DIR."""
    home = tempfile.mkdtemp(prefix="rex-crew-lua-home-")
    try:
        init = os.path.join(home, "init.lua")
        env = {"PATH": "/usr/bin:/bin", "HOME": home, "REX_CONFIG": init, "REX_BIN": rex,
               "REX_CREW_HOME": os.path.join(home, "state"),
               "REX_CREW_CONFIG_HOME": os.path.join(home, "config"), "REX_CREW_HOSTS": ""}
        p = subprocess.run([BUILD, "install-rex", "--no-reload"], capture_output=True,
                           text=True, env=env, timeout=60)
        if p.returncode != 0:
            raise AssertionError("install-rex: %s%s" % (p.stdout, p.stderr))
        with open(init) as f:
            return [line for line in f.read().splitlines() if line.endswith(MARKER)]
    finally:
        shutil.rmtree(home, ignore_errors=True)


@unittest.skipUnless(rex_cli(), "no Rex CLI found")
class RexConfigCheckTest(unittest.TestCase):
    """The loader lines as Rex itself loads them, with `rex config check`."""

    USER = 'rex.action{ name = "user_%s", title = "User %s", run = function() end }\n'

    @classmethod
    def setUpClass(cls):
        cls.rex = rex_cli()
        cls.lines = written_loader_lines(cls.rex)
        assert any(lua_quote(LUA_DIR + "/?.lua;") in l for l in cls.lines), cls.lines

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rex-crew-lua-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, body):
        path = os.path.join(self.tmp, "init.lua")
        with open(path, "w") as f:
            f.write(self.USER % ("before", "before") + body + self.USER % ("after", "after"))
        p = subprocess.run([self.rex, "config", "check", "--json", "--autostart=false", path],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        report = json.loads(p.stdout)
        actions = [a["name"] for a in report["actions"]]
        rules = sorted(r["name"] for r in report["resume_rules"] if "rexcrew" in r["name"])
        # The user's own lines load whatever happens to rex-crew's.
        self.assertIn("user_before", actions)
        self.assertIn("user_after", actions)
        self.assertEqual(actions.count("crew_open"), 1, actions)
        return report, rules

    def loader(self, lua_dir):
        """The build's loader lines, pointed at lua_dir."""
        here, there = lua_quote(LUA_DIR + "/?.lua;"), lua_quote(lua_dir + "/?.lua;")
        return "\n".join(l.replace(here, there) for l in self.lines) + "\n"

    def test_loads_in_place(self):
        report, rules = self.check(self.loader(LUA_DIR))
        self.assertEqual(rules, ["rexcrew_codex", "rexcrew_opencode"])
        self.assertEqual(report["diagnostics"], [])

    def test_moved_checkout(self):
        report, rules = self.check(self.loader(os.path.join(self.tmp, "gone", "rex")))
        self.assertEqual(rules, [])  # only the stand-in action, which reports the error
        self.assertEqual(report["diagnostics"], [])

    def test_broken_module(self):
        broken = os.path.join(self.tmp, "broken", "rex")
        os.makedirs(broken)
        with open(os.path.join(broken, "rex_crew.lua"), "w") as f:
            f.write('error("broken on purpose")\n')
        report, rules = self.check(self.loader(broken))
        self.assertEqual(rules, [])
        self.assertEqual(report["diagnostics"], [])

    def rexd(self, options="{}"):
        """What rexd's index does for the plugin, with this checkout as its folder."""
        return ('rexd = { plugin = { id = "ashon.rex-crew", version = %s, dir = %s, '
                'options = %s } }\ndofile(%s)\n' % (
                    lua_quote(VERSION), lua_quote(os.path.dirname(LUA_DIR)),
                    options,
                    lua_quote(os.path.join(LUA_DIR, "config.lua"))))

    def crew_open_source(self, report):
        return [a["source"] for a in report["actions"] if a["name"] == "crew_open"][0]

    def test_rexd_with_a_stale_init_lua_block(self):
        # rexd loaded rex-crew; init.lua still loads a checkout that is gone.
        report, rules = self.check(self.rexd() + self.loader(os.path.join(self.tmp, "gone", "rex")))
        self.assertIn("rex_crew.lua", self.crew_open_source(report))  # not the stand-in
        self.assertEqual(rules, ["rexcrew_codex", "rexcrew_opencode"])
        self.assertEqual(report["diagnostics"], [])  # no "already defined"

    def test_rexd_and_init_lua_both(self):
        rexd = self.rexd()
        for body in (rexd + self.loader(LUA_DIR), self.loader(LUA_DIR) + rexd):
            report, rules = self.check(body)
            self.assertEqual(rules, ["rexcrew_codex", "rexcrew_opencode"])
            self.assertEqual(report["diagnostics"], [])  # no "already defined" warning


    def test_defines_list_action_and_binds_the_picker(self):
        report, _ = self.check(self.loader(LUA_DIR))
        names = [a["name"] for a in report["actions"]]
        for name in ("crew_projects", "crew_overview", "crew_next", "crew_prev"):
            self.assertIn(name, names)
        open_args = [a for a in report["actions"] if a["name"] == "crew_open"][0]["args"]
        self.assertIn("host", json.dumps(open_args))
        self.assertEqual(report["bindings"], 1)  # shift+cmd+k: the picker, nothing else
        self.assertEqual(report["diagnostics"], [])
        update = [a for a in report["actions"] if a["name"] == "crew_update"][0]["args"]
        for arg in ("check", "restart_idle", "all_projects", "reload_report"):
            self.assertIn(arg, json.dumps(update))
        lists = [a for a in report["actions"] if a["name"] == "crew_projects"][0]["args"]
        self.assertIn("tabs", json.dumps(lists))

    def test_key_option(self):
        for options, count in (('{ key = "none" }', 0), ('{ key = "" }', 0),
                               ('{ key = "ctrl+shift+o" }', 1), ('{ hosts = "false" }', 1),
                               ('{ key = "alt+cmd+o" }', 1),  # the old key, when asked for
                               ('{ next_key = false, prev_key = "none" }', 1),
                               ('{ key = "off", next_key = "", prev_key = "0" }', 0),
                               ('{ next_key = "ctrl+alt+n", prev_key = "ctrl+alt+p" }', 3)):
            report, _ = self.check(self.rexd(options))
            self.assertEqual(report["bindings"], count, options)
            self.assertEqual(report["diagnostics"], [], options)

    def crew_open_description(self, report, name="crew_open"):
        return [a for a in report["actions"] if a["name"] == name][0].get(
            "description") or ""

    def test_a_cycle_key_on_rex_crews_own_key_is_skipped(self):
        # prev_key set to what crew_open already binds: the second one gives way.
        report, _ = self.check(self.rexd('{ prev_key = "cmd+shift+k" }'))
        self.assertEqual(report["bindings"], 1)
        self.assertIn("already bound to crew_open", self.crew_open_description(report, "crew_prev"))
        self.assertNotIn("already bound", self.crew_open_description(report, "crew_next"))

    def test_leaves_a_key_the_user_bound_alone(self):
        # The default key, written another way, already bound by the user.
        user = 'rex.bind("Cmd+Shift+K", "pane.split", { direction = "down" })\n'
        report, _ = self.check(user + self.loader(LUA_DIR))
        self.assertEqual(report["bindings"], 1)  # only the user's
        self.assertIn("already bound to pane.split", self.crew_open_description(report))
        self.assertIn("key = ...", self.crew_open_description(report))
        # A sequence that starts with the key counts too.
        report, _ = self.check('rex.bind("shift+cmd+k>x", "pane.zoom")\n'
                               + self.loader(LUA_DIR))
        self.assertEqual(report["bindings"], 1)
        # The user's alt+cmd+o (the old default) leaves the new default free.
        report, _ = self.check('rex.bind("alt+cmd+o", "pane.split", { direction = "down" })\n'
                               + self.loader(LUA_DIR))
        self.assertEqual(report["bindings"], 2)
        self.assertNotIn("already bound", self.crew_open_description(report))

    def test_default_key_is_free_in_the_users_init_lua(self):
        path = os.path.expanduser("~/.config/rex/init.lua")
        if not os.path.isfile(path):
            self.skipTest("no ~/.config/rex/init.lua")
        with open(path) as f:
            keys = re.findall(r'rex\.bind\("([^"]+)"', f.read())
        norm = lambda k: "+".join(sorted(k.lower().replace("option", "alt").split("+")))
        self.assertNotIn(norm("shift+cmd+k"), [norm(k) for k in keys])


if __name__ == "__main__":
    unittest.main()
