"""The harness keeps every test away from the real Rex, crews and homes."""

import json
import os
import subprocess
import unittest

from cli.harness import CliCase, GUARD_EXIT, both_paths, target


@both_paths
class IsolationTest(CliCase):

    def test_no_real_environment_reaches_the_child(self):
        # Whatever this process has (a crew pane's REX_BLOCK, a real server),
        # the child's environment is built from nothing.
        saved = {k: os.environ.get(k) for k in ("REX_BLOCK", "REX_SERVER", "REX_CREW_PROJECT",
                                                 "REX_CREW_NAME", "REX_SESSION")}
        os.environ.update(REX_BLOCK="block:real", REX_SERVER="unix:///nowhere",
                          REX_CREW_PROJECT="real", REX_CREW_NAME="dev", REX_SESSION="session:real")
        try:
            r = self.ok("whoami", "--json")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(r.json(), {"block_id": None, "project": None, "name": None})
        for key in self.env:
            self.assertFalse(key.startswith("REX_") and key not in (
                "REX_BIN", "REX_CREW_HOME", "REX_CREW_CONFIG_HOME", "REX_CREW_HOSTS",
                "REX_CREW_TEST_NO_DETACH", "REX_CREW_TEST_REX_LOG", "REX_CREW_TEST_FAKES",
                "REX_CREW_TEST_BREW_PREFIXES"), key)
        for key in ("HOME", "REX_CREW_HOME", "REX_CREW_CONFIG_HOME", "CLAUDE_CONFIG_DIR",
                    "CODEX_HOME", "XDG_CONFIG_HOME"):
            self.assertTrue(self.env[key].startswith(self.base), key)

    def test_rex_is_a_guard_until_a_test_sets_one_up(self):
        root = self.init_crew()
        r = self.fails("status", cwd=root)
        self.assertIn("fake rex: no Rex is set up for this test", r.err)
        self.assertEqual(self.rex_calls(), [{"argv": ["api", "call", "session.list", "{}"],
                                             "guard": True}])

    def test_nothing_lands_in_the_real_homes(self):
        real_crews = os.path.expanduser("~/.config/rex-crew/crews")
        before = sorted(os.listdir(real_crews)) if os.path.isdir(real_crews) else None
        self.init_crew("zz-harness-guard")
        after = sorted(os.listdir(real_crews)) if os.path.isdir(real_crews) else None
        self.assertEqual(before, after)
        self.assertTrue(os.path.isfile(self.home_crew_path("zz-harness-guard")))
        real_registry = os.path.expanduser("~/.local/state/rex-crew/projects.json")
        if os.path.exists(real_registry):
            with open(real_registry) as f:
                self.assertNotIn("zz-harness-guard", json.load(f))

    def test_git_sees_no_real_config_and_no_network(self):
        root = self.project_dir("repo")
        git = lambda *a: subprocess.run(("git",) + a, cwd=root, env=self.env,
                                        capture_output=True, text=True)
        self.assertEqual(git("config", "--list", "--show-origin").stdout, "")
        self.assertNotEqual(git("rev-parse", "--git-dir").returncode, 0)  # no repo above
        r = git("ls-remote", "ssh://example.invalid/x.git")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.ssh_calls()[0]["guard"], True)
        self.assertEqual(self.rex_calls(), [])

    def test_the_build_under_test(self):
        r = self.ok("version")
        self.assertRegex(r.out, r"^rex-crew \d+\.\d+\.\d+\n$")
        self.assertTrue(os.path.isfile(target()))


if __name__ == "__main__":
    unittest.main()
