"""The front of bin/rex-crew (docs/design/rust-port.md 6.1, phase 8): every
command goes to ../libexec/rex-crew-native beside the file's real path, from
the sh part (run as a command, also through symlinks) and from the Python
part (run as `python3 bin/rex-crew`, as an old Lua or relay does).
With no native build it says how to get one, on one line. Most of these
tests run a copy of the stub beside a stand-in native binary that says what
it got."""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest

from cli import native
from cli.harness import CliCase, source_build

NATIVE = """#!/bin/sh
printf 'native:'
for a in "$@"; do printf ' [%s]' "$a"; done
printf '\\n'
"""
VERSION_RE = re.compile(r'^VERSION = "([^"]+)"$', re.M)


def read(path):
    with open(path) as f:
        return f.read()


def choices(usage_error):
    """The command names an argparse "invalid choice" error lists (quoted
    before Python 3.12, bare after)."""
    return sorted(re.findall(r"[a-z-]+", usage_error.split("choose from", 1)[1]))


class DispatchTest(CliCase):

    def setUp(self):
        super().setUp()
        self.tree = self.path("keg")
        self.bin = os.path.join(self.tree, "bin", "rex-crew")
        self.native = os.path.join(self.tree, "libexec", "rex-crew-native")
        os.makedirs(os.path.dirname(self.bin))
        os.makedirs(os.path.dirname(self.native))
        self.write(self.bin, read(source_build()), 0o755)
        self.write(self.native, NATIVE, 0o755)
        self.version = VERSION_RE.search(read(source_build())).group(1)

    def write(self, path, text, mode):
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def run_as(self, how, *args, env=None, script=None):
        """Run the copy as a command or as `python3 FILE`."""
        script = script or self.bin
        argv = [script] if how == "command" else [sys.executable, script]
        full = dict(self.env)
        full.update(env or {})
        p = subprocess.run(argv + list(args), capture_output=True, text=True, env=full,
                           cwd=self.work, timeout=60)
        return p.returncode, p.stdout, p.stderr

    def version_line(self):
        return (0, "rex-crew %s\n" % self.version, "")

    def assert_no_native_build(self, result):
        code, out, err = result
        self.assertEqual((code, out), (127, ""))
        self.assertEqual(err.count("\n"), 1, err)
        self.assertTrue(err.startswith("rex-crew: no native build at "), err)
        self.assertIn(os.path.join("libexec", "rex-crew-native"), err)
        # It names the fix (porter2).
        self.assertIn("rust/install-native", err)
        self.assertIn("brew reinstall rex-crew", err)

    # -- the shipped stub and native build -------------------------------------

    def test_the_native_build_runs_every_command_it_takes(self):
        # What it runs (--native, its command table) is what its parser takes
        # (the commands an unknown one's usage error lists), and what
        # tests/fixtures/pure/argparse.json holds a spec for (all but version,
        # which takes no arguments): a command added to the build alone shows
        # here, as cargo test's cmd::tests shows one whose options changed.
        unknown = subprocess.run([native.native_bin(), "no-such-command"],
                                 capture_output=True, text=True, cwd=self.work, env=self.env)
        self.assertEqual(unknown.returncode, 2, unknown.stderr)
        built = subprocess.run([native.native_bin(), "--native"], capture_output=True,
                               text=True, env=self.env).stdout.split()
        self.assertEqual(sorted(built), choices(unknown.stderr))
        self.assertIn("relay", built)
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "fixtures", "pure", "argparse.json")) as f:
            held = set(json.load(f)["specs"]) - {"many"}  # "many" is made up
        self.assertEqual(sorted(built), sorted(held | {"version"}))
        specs = json.loads(subprocess.run([native.native_bin(), "--specs"], capture_output=True,
                                          text=True, env=self.env).stdout)
        self.assertEqual(sorted(specs), sorted(held))

    def test_the_stub_and_the_native_build_are_one_version(self):
        # bin/release, build.rs and install-native read the stub's VERSION;
        # the native build says the one it was built with.
        stub = VERSION_RE.findall(read(source_build()))
        self.assertEqual(len(stub), 1)
        built = subprocess.run([native.native_bin(), "version"], capture_output=True,
                               text=True, env=self.env).stdout
        self.assertEqual(built, "rex-crew %s\n" % stub[0])

    def test_the_shipped_stub_runs_the_native_build(self):
        shutil.copy2(native.native_bin(), self.native)
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version"), self.version_line())
                code, out, err = self.run_as(how, "no-such-command")
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("usage: rex-crew"), err)
                self.assertIn("no-such-command", err)

    def test_an_older_native_build_runs_a_newer_stubs_commands(self):
        # A checkout pulled while its build failed: update keeps the old
        # build (only rust/install-native's rename replaces it), so it must
        # run under the newer stub, with no refusal over the version.
        shutil.copy2(native.native_bin(), self.native)
        source, n = VERSION_RE.subn('VERSION = "99.0.0"', read(source_build()))
        self.assertEqual(n, 1)
        self.write(self.bin, source, 0o755)
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version"), self.version_line())
                self.assertEqual(self.run_as(how, "whoami"), (0, "not a rex-crew pane\n", ""))
                code, out, err = self.run_as(how, "status", "--help")
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.startswith("usage: rex-crew status"), out)

    # -- dispatch ----------------------------------------------------------------

    def test_every_command_runs_native(self):
        for how in ("command", "python"):
            for args in (["version"], ["whoami"], ["-p", "demo", "version"],
                         ["--project", "x", "update", "--json"],
                         ["--project=x", "version", "extra words"], ["--help"], [],
                         ["no-such-command"]):
                with self.subTest(how=how, args=args):
                    want = "native:%s\n" % "".join(" [%s]" % a for a in args)
                    self.assertEqual(self.run_as(how, *args), (0, want, ""))

    def test_through_symlinks(self):
        # Homebrew: PREFIX/bin/rex-crew -> ../Cellar/rex-crew/X/bin/rex-crew;
        # ~/.local/bin/rex-crew -> a checkout (absolute); and a chain of both.
        rel = self.path("prefix", "bin", "rex-crew")
        os.makedirs(os.path.dirname(rel))
        os.symlink(os.path.relpath(self.bin, os.path.dirname(rel)), rel)
        absolute = self.path("local", "bin", "rex-crew")
        os.makedirs(os.path.dirname(absolute))
        os.symlink(self.bin, absolute)
        chain = self.path("chain")
        os.symlink(rel, chain)
        for link in (rel, absolute, chain):
            for how in ("command", "python"):
                with self.subTest(link=link, how=how):
                    self.assertEqual(self.run_as(how, "version", script=link),
                                     (0, "native: [version]\n", ""))
        # A bare PATH (a Rex action or launchd job): no readlink on it, and
        # the links still resolve.
        for link in (rel, absolute, chain):
            with self.subTest(link=link, path="/bin"):
                self.assertEqual(self.run_as("command", "version", script=link,
                                             env={"PATH": "/bin"}),
                                 (0, "native: [version]\n", ""))

    def test_rex_crew_impl_means_nothing_now(self):
        # REX_CREW_IMPL=python ran the frozen Python for one release (0.6.0);
        # left set in a shell, it changes nothing.
        for how in ("command", "python"):
            for value in ("python", "native", ""):
                with self.subTest(how=how, value=value):
                    self.assertEqual(self.run_as(how, "version", env={"REX_CREW_IMPL": value}),
                                     (0, "native: [version]\n", ""))

    # -- no native build -----------------------------------------------------------

    def test_no_native_build_says_how_to_get_one(self):
        os.remove(self.native)
        for how in ("command", "python"):
            for args in (["version"], ["whoami"], []):
                with self.subTest(how=how, args=args):
                    self.assert_no_native_build(self.run_as(how, *args))

    def test_a_native_build_that_cant_run(self):
        # Not executable: the same as none.
        os.chmod(self.native, 0o644)
        for how in ("command", "python"):
            with self.subTest(how=how, native="not executable"):
                self.assert_no_native_build(self.run_as(how, "version"))
        # Executable but not a program the system can start (the wrong
        # architecture, say): os.execv fails, and the Python part says so.
        # The sh part's exec fails in sh; each install checks the binary with
        # `version` first (rust-port.md 6.1).
        with open(self.native, "wb") as f:
            f.write(b"\xca\xfe\xba\xbe" + b"\0" * 60)
        os.chmod(self.native, 0o755)
        self.assert_no_native_build(self.run_as("python", "version"))
        code, out, err = self.run_as("command", "version")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")


if __name__ == "__main__":
    unittest.main()
