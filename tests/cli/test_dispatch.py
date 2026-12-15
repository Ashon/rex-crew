"""The front of bin/rex-crew (docs/design/rust-port.md 6.1, phase 8): every
command goes to ../libexec/rex-crew-native beside the file's real path, from
the sh part (run as a command, also through symlinks) and from the Python
part (run as `python3 bin/rex-crew`, as an old Lua or relay does).
REX_CREW_IMPL=python runs the frozen Python, ../libexec/rex-crew.py, instead.
With no native build it says how to get one, on one line. Most of these
tests run a copy of the stub beside a stand-in native binary that says what
it got."""

import os
import re
import shutil
import subprocess
import sys
import unittest

from cli import native
from cli.harness import BODY, CliCase, source_build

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
        self.body = os.path.join(self.tree, "libexec", "rex-crew.py")
        os.makedirs(os.path.dirname(self.bin))
        os.makedirs(os.path.dirname(self.native))
        self.write(self.bin, read(source_build()), 0o755)
        self.write(self.native, NATIVE, 0o755)
        shutil.copy2(BODY, self.body)
        self.version = VERSION_RE.search(read(BODY)).group(1)
        # Run as a command with REX_CREW_IMPL=python, the sh part starts
        # Python through this shim, so a test sees which part ran.
        self.python_log = self.path("python-started")
        self.shim = self.path("python-shim")
        self.write(self.shim, '#!/bin/sh\necho started >> "%s"\nexec "%s" "$@"\n'
                   % (self.python_log, sys.executable), 0o755)

    def write(self, path, text, mode):
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def run_as(self, how, *args, env=None, script=None):
        """Run the copy as a command or as `python3 FILE`."""
        script = script or self.bin
        argv = [script] if how == "command" else [sys.executable, script]
        full = dict(self.env)
        full["REX_CREW_PYTHON"] = self.shim
        full.update(env or {})
        if os.path.exists(self.python_log):
            os.remove(self.python_log)
        p = subprocess.run(argv + list(args), capture_output=True, text=True, env=full,
                           cwd=self.work, timeout=60)
        return p.returncode, p.stdout, p.stderr

    def python_started(self):
        return os.path.exists(self.python_log)

    def python_version(self):
        return (0, "rex-crew %s\n" % self.version, "")

    def assert_no_native_build(self, result):
        code, out, err = result
        self.assertEqual((code, out), (127, ""))
        self.assertEqual(err.count("\n"), 1, err)
        self.assertTrue(err.startswith("rex-crew: no native build at "), err)
        self.assertIn(os.path.join("libexec", "rex-crew-native"), err)
        # It names the fix (porter2): build it, or run the Python meanwhile.
        self.assertIn("rust/install-native", err)
        self.assertIn("REX_CREW_IMPL=python", err)

    # -- the shipped stub and native build -------------------------------------

    def test_the_native_build_has_every_command(self):
        # The gate (rust-port.md 6.1): every command argparse knows in the
        # frozen Python is in the native build, so nothing needs the Python.
        python = subprocess.run([sys.executable, source_build(), "no-such-command"],
                                capture_output=True, text=True, cwd=self.work,
                                env=dict(self.env, REX_CREW_IMPL="python"))
        self.assertEqual(python.returncode, 2, python.stderr)
        built = subprocess.run([native.native_bin(), "--native"], capture_output=True,
                               text=True, env=self.env).stdout.split()
        self.assertEqual(sorted(built), choices(python.stderr))

    def test_the_stub_and_the_frozen_python_are_one_version(self):
        # bin/release and build.rs read the stub's VERSION; the Python says
        # its own. They are one release.
        stub = VERSION_RE.findall(read(source_build()))
        self.assertEqual(stub, VERSION_RE.findall(read(BODY))[:1])
        self.assertEqual(len(stub), 1)

    def test_the_shipped_stub_runs_the_native_build(self):
        shutil.copy2(native.native_bin(), self.native)
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version"), self.python_version())
                code, out, err = self.run_as(how, "no-such-command")
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("usage: rex-crew"), err)
                self.assertIn("no-such-command", err)
                self.assertFalse(self.python_started())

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
                self.assertEqual(self.run_as(how, "version"), self.python_version())
                self.assertEqual(self.run_as(how, "whoami"), (0, "not a rex-crew pane\n", ""))
                code, out, err = self.run_as(how, "status", "--help")
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.startswith("usage: rex-crew status"), out)
                self.assertFalse(self.python_started())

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
                    self.assertFalse(self.python_started())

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
                    impl = self.run_as(how, "version", script=link,
                                       env={"REX_CREW_IMPL": "python"})
                    self.assertEqual(impl, self.python_version())

    # -- REX_CREW_IMPL=python ----------------------------------------------------

    def test_impl_python_runs_the_frozen_python(self):
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version", env={"REX_CREW_IMPL": "python"}),
                                 self.python_version())
                if how == "command":
                    self.assertTrue(self.python_started(), "REX_CREW_PYTHON ran it")
                code, out, err = self.run_as(how, "no-such-command",
                                             env={"REX_CREW_IMPL": "python"})
                self.assertEqual((code, out), (2, ""))
                self.assertIn("invalid choice: 'no-such-command'", err)

    def test_impl_python_needs_no_native_build(self):
        os.remove(self.native)
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version", env={"REX_CREW_IMPL": "python"}),
                                 self.python_version())

    def test_impl_python_runs_it_as_the_stub(self):
        # The frozen Python's __file__ is the stub's path: what it finds
        # beside itself (../rex, ../libexec) is the package's, and so is the
        # command it starts again (self_command).
        self.write(self.body, 'import os, sys\n'
                   'if os.environ.get("REX_CREW_TEST_PROBE"):\n'
                   '    print(__file__, sys.flags.utf8_mode)\n'
                   '    sys.exit(0)\n' + read(self.body), 0o644)
        for how in ("command", "python"):
            with self.subTest(how=how):
                code, out, err = self.run_as(how, "version", env={"REX_CREW_IMPL": "python",
                                                                  "REX_CREW_TEST_PROBE": "1"})
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, "%s 1\n" % self.bin)

    def test_other_impl_values_run_native(self):
        for value in ("", "native", "Python"):
            with self.subTest(value=value):
                self.assertEqual(self.run_as("command", "version",
                                             env={"REX_CREW_IMPL": value}),
                                 (0, "native: [version]\n", ""))

    # -- no native build -----------------------------------------------------------

    def test_no_native_build_says_how_to_get_one(self):
        os.remove(self.native)
        for how in ("command", "python"):
            for args in (["version"], ["whoami"], []):
                with self.subTest(how=how, args=args):
                    self.assert_no_native_build(self.run_as(how, *args))
                    self.assertFalse(self.python_started(), "nothing ran in Python")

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
