"""`rex-crew update` when nothing new came in: Claude Code's record of the
plugin is still brought in step (a checkout someone committed in, a plain
`brew upgrade`). The update runs against a throwaway clone or a fake keg
(REX_CREW_TEST_SELF), never this checkout or a real Homebrew."""

import json
import os
import subprocess
import unittest

from cli.harness import CliCase

ID = "rex-crew@rex-crew"


class UpdatePluginCase(CliCase):

    def git(self, cwd, *args):
        # The harness env: no system or user git config, no ssh.
        return subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t"]
                              + list(args), capture_output=True, text=True, check=True,
                              env=self.env).stdout

    def package(self, root, version):
        """The files update reads in a checkout or a keg's share folder."""
        os.makedirs(os.path.join(root, "bin"), exist_ok=True)
        with open(os.path.join(root, "bin", "rex-crew"), "w") as f:
            f.write('VERSION = "%s"\n' % version)
        self.write_json(os.path.join(root, ".claude-plugin", "plugin.json"),
                        {"name": "rex-crew", "version": version})
        os.makedirs(os.path.join(root, "rex"), exist_ok=True)
        with open(os.path.join(root, "rex", "rex_crew.lua"), "w") as f:
            f.write("-- lua\n")

    def plugin_record(self, version, folder=None):
        entry = {"id": ID, "version": version, "scope": "user", "enabled": True}
        if folder:
            entry.update(readFromFolder=folder, folderVersion="0.4.4")
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"],
                                     "out": json.dumps([entry]) + "\n"},
                          {"argv": ["plugin"], "out": "ok\n"})

    def plugin_calls(self):
        return [c["argv"] for c in self.calls("claude")
                if c["argv"] != ["plugin", "list", "--json"]]


class UpToDateCheckoutTest(UpdatePluginCase):

    def setUp(self):
        super().setUp()
        self.fake_rex()
        origin, seed = self.path("origin.git"), self.path("seed")
        self.root = self.path("checkout")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True,
                       env=self.env)
        subprocess.run(["git", "init", "-q", "-b", "main", seed], check=True, env=self.env)
        self.package(seed, "0.4.4")
        self.git(seed, "add", "-A")
        self.git(seed, "commit", "-qm", "0.4.4")
        self.git(seed, "push", "-q", "file://" + origin, "main")
        subprocess.run(["git", "clone", "-q", "file://" + origin, self.root], check=True,
                       env=self.env, capture_output=True)
        self.env["REX_CREW_TEST_SELF"] = os.path.join(self.root, "bin", "rex-crew")

    def test_a_lagging_record_is_brought_in_step(self):
        self.plugin_record("0.3.0", folder=self.root)
        r = self.ok("update")
        head = self.git(self.root, "rev-parse", "--short=7", "HEAD").strip()
        self.assertIn("rex-crew is up to date (%s, 0.4.4)" % head, r.out)  # the clone's
        self.assertIn("  Claude Code plugin %s: reads this checkout; recorded version brought "
                      "to 0.4.4" % ID, r.out)
        self.assertEqual(self.plugin_calls(), [["plugin", "update", ID]])

    def test_a_current_record_is_left_alone(self):
        self.plugin_record("0.4.4", folder=self.root)
        r = self.ok("update")
        self.assertNotIn("Claude Code plugin", r.out)
        self.assertEqual(self.plugin_calls(), [])

    def test_check_only_says_so(self):
        self.plugin_record("0.3.0", folder=self.root)
        r = self.ok("update", "--check")
        self.assertIn("  note: would run `claude plugin update %s`" % ID, r.out)
        self.assertEqual(self.plugin_calls(), [])

    def test_without_claude_nothing_is_said(self):
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
        r = self.ok("update")
        self.assertNotIn("plugin", r.out)
        self.assertNotIn("Homebrew", r.out)  # whatever this machine has installed

    def test_homebrews_rex_crew_installed_too_is_noted(self):
        self.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
        prefix = self.path("other-homebrew")
        cli = os.path.join(prefix, "opt", "rex-crew", "bin", "rex-crew")
        os.makedirs(os.path.dirname(cli))
        with open(cli, "w") as f:
            f.write("#!/bin/sh\n")
        self.env["REX_CREW_TEST_BREW_PREFIXES"] = os.pathsep.join([self.path("none"), prefix])
        r = self.ok("update")
        self.assertIn("  Homebrew's rex-crew is installed too (%s), but this checkout runs, "
                      "which this update keeps current." % cli, r.out)
        self.assertIn("`claude plugin marketplace add %s`" % os.path.join(
            prefix, "opt", "rex-crew", "share", "rex-crew"), r.out)


class UpToDateHomebrewTest(UpdatePluginCase):

    def setUp(self):
        super().setUp()
        self.fake_rex()
        prefix = self.path("homebrew")
        keg = os.path.join(prefix, "Cellar", "rex-crew", "0.4.4")
        self.package(os.path.join(keg, "share", "rex-crew"), "0.4.4")
        os.makedirs(os.path.join(prefix, "opt"))
        os.symlink(os.path.join("..", "Cellar", "rex-crew", "0.4.4"),
                   os.path.join(prefix, "opt", "rex-crew"))
        self.share = os.path.join(prefix, "opt", "rex-crew", "share", "rex-crew")
        self.env["REX_CREW_TEST_SELF"] = os.path.join(keg, "bin", "rex-crew")
        self.fake_command("brew", {"argv": ["update"], "out": ""},
                          {"argv": ["outdated"], "out": json.dumps(
                              {"formulae": [], "casks": []}) + "\n"})

    def test_a_lagging_copy_is_updated(self):
        self.plugin_record("0.4.3")
        r = self.ok("update")
        self.assertIn("rex-crew 0.4.4 (Homebrew) is up to date", r.out)
        self.assertIn("  Claude Code plugin %s: installed as a copy; recorded version brought "
                      "to 0.4.4" % ID, r.out)
        self.assertEqual(self.plugin_calls(), [["plugin", "marketplace", "update", "rex-crew"],
                                               ["plugin", "update", ID]])
        self.assertEqual([c["argv"][:1] for c in self.calls("brew")], [["update"], ["outdated"]])

    def test_a_record_reading_the_share_folder(self):
        self.plugin_record("0.3.0", folder=self.share)
        r = self.ok("update")
        self.assertIn("  Claude Code plugin %s: reads this checkout; recorded version brought "
                      "to 0.4.4" % ID, r.out)
        self.assertEqual(self.plugin_calls(), [["plugin", "update", ID]])

    def test_a_current_copy_is_left_alone(self):
        self.plugin_record("0.4.4")
        r = self.ok("update")
        self.assertEqual(r.out.splitlines()[0], "rex-crew 0.4.4 (Homebrew) is up to date")
        self.assertNotIn("Claude Code plugin", r.out)
        self.assertEqual(self.plugin_calls(), [])


if __name__ == "__main__":
    unittest.main()
