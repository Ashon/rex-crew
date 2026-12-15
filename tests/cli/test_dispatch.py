"""The front of bin/rex-crew (docs/design/rust-port.md 6.1): commands in
REX_CREW_PORTED go to libexec/rex-crew-native, from the sh prelude (run as a
command, also through symlinks) and from main() (run as `python3
bin/rex-crew`, as an old Lua or relay does). The shipped list names every
command; most of these tests run a copy of the build whose list names
`version` and `update`, beside a stand-in native binary that says what it
got."""

import os
import re
import shutil
import stat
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
PORTED_RE = re.compile(r'^REX_CREW_PORTED="([^"]*)"$', re.M)


def read(path):
    with open(path) as f:
        return f.read()


class DispatchTest(CliCase):

    def setUp(self):
        super().setUp()
        self.tree = self.path("keg")
        self.bin = os.path.join(self.tree, "bin", "rex-crew")
        self.native = os.path.join(self.tree, "libexec", "rex-crew-native")
        os.makedirs(os.path.dirname(self.bin))
        os.makedirs(os.path.dirname(self.native))
        source, n = PORTED_RE.subn('REX_CREW_PORTED="version update"', read(source_build()))
        self.assertEqual(n, 1, "the build has one REX_CREW_PORTED line")
        self.write(self.bin, source, 0o755)
        self.write(self.native, NATIVE, 0o755)
        self.version = re.search(r'^VERSION = "([^"]+)"', source, re.M).group(1)
        # Run as a command, the prelude starts Python through this shim, so a
        # test sees whether the sh side exec'd the native binary itself.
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

    def test_the_shipped_list_is_what_the_native_build_runs(self):
        # One list (rust-port.md 6.1): the native build has every command it
        # names, and compiled in the same list.
        shipped = PORTED_RE.findall(read(source_build()))
        self.assertEqual(len(shipped), 1)
        self.assertTrue(shipped[0].split(), "the switch: PORTED names commands")
        built = native.native_bin()
        def ask(flag):
            return subprocess.run([built, flag], capture_output=True, text=True,
                                  env=self.env).stdout
        self.assertEqual(sorted(set(shipped[0].split()) - set(ask("--native").split())), [])
        self.assertEqual(ask("--ported"), shipped[0] + "\n")

    def test_every_command_is_native(self):
        # Phase 8's gate (rust-port.md 8): the shipped list names every
        # command argparse knows, and the native build runs each of them.
        # Until PORTED itself goes with the Python body.
        shipped = sorted(PORTED_RE.search(read(source_build())).group(1).split())
        python = subprocess.run([sys.executable, source_build(), "no-such-command"],
                                capture_output=True, text=True,
                                env=dict(self.env, REX_CREW_IMPL="python"), cwd=self.work)
        self.assertEqual(python.returncode, 2, python.stderr)
        argparse = sorted(re.findall(r"[a-z-]+", python.stderr.split("choose from", 1)[1]))
        built = subprocess.run([native.native_bin(), "--native"], capture_output=True,
                               text=True, env=self.env).stdout.split()
        self.assertEqual(shipped, argparse)
        self.assertEqual(sorted(built), argparse)

    def test_the_shipped_list_dispatches(self):
        # The real build beside a native binary: its listed commands go there,
        # and since every command is listed (update was the last), a name
        # that isn't one goes to the Python, which says so.
        source = read(source_build())
        self.write(self.bin, source, 0o755)
        for how in ("command", "python"):
            with self.subTest(how=how):
                for name in PORTED_RE.search(source).group(1).split():
                    self.assertEqual(self.run_as(how, name), (0, "native: [%s]\n" % name, ""))
                code, out, err = self.run_as(how, "no-such-command")
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("usage: rex-crew"), err)
                self.assertIn("no-such-command", err)

    def test_a_native_build_without_the_command_hands_it_to_python(self):
        # A checkout pulled but not rebuilt: its PORTED names a command the
        # binary doesn't have (REX_CREW_TEST_HIDE_COMMAND hides recrew from it:
        # every real command is native now). The Python runs it, without
        # sending it back.
        shutil.copy2(native.native_bin(), self.native)
        source = PORTED_RE.sub('REX_CREW_PORTED="version recrew"', read(source_build()))
        self.write(self.bin, source, 0o755)
        hide = {"REX_CREW_TEST_HIDE_COMMAND": "recrew"}
        python = self.run_as("command", "recrew", "--help", env={"REX_CREW_IMPL": "python"})
        self.assertEqual(python[0], 0)
        self.assertTrue(python[1].startswith("usage: rex-crew recrew"), python)
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "recrew", "--help", env=hide), python)
                self.assertTrue(self.python_started(), "the Python ran it")
                self.assertEqual(self.run_as(how, "version", env=hide)[1],
                                 "rex-crew %s\n" % self.version)
        # Forced native, it is refused whole as before.
        code, out, err = self.run_as("command", "recrew", "--help",
                                     env=dict(hide, REX_CREW_IMPL="native"))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("`recrew` isn't in the native build yet", err)

    def test_an_older_native_build_runs_a_newer_stubs_commands(self):
        # A checkout pulled while its build failed: update keeps the old
        # build (only rust/install-native's rename replaces it), so it must
        # run under the newer stub, with no refusal over the version.
        shutil.copy2(native.native_bin(), self.native)
        source, n = re.subn(r'^VERSION = "[^"]+"', 'VERSION = "99.0.0"', read(source_build()),
                            flags=re.M)
        self.assertEqual(n, 1)
        self.write(self.bin, source, 0o755)
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version"),
                                 (0, "rex-crew %s\n" % self.version, ""))
                self.assertEqual(self.run_as(how, "whoami"), (0, "not a rex-crew pane\n", ""))
                code, out, err = self.run_as(how, "status", "--help")
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.startswith("usage: rex-crew status"), out)
                self.assertFalse(self.python_started(), "the old build ran it")

    def test_a_ported_command_runs_native(self):
        for how in ("command", "python"):
            for args in (["version"], ["-p", "demo", "version"], ["--project", "x", "update",
                                                                   "--json"],
                         ["--project=x", "version", "extra words"]):
                with self.subTest(how=how, args=args):
                    want = "native:%s\n" % "".join(" [%s]" % a for a in args)
                    self.assertEqual(self.run_as(how, *args), (0, want, ""))
                    if how == "command":
                        self.assertFalse(self.python_started(), "the sh side didn't exec")

    def test_other_commands_stay_python(self):
        for how in ("command", "python"):
            for args in (["whoami"], ["-p", "version", "whoami"], ["--help"]):
                with self.subTest(how=how, args=args):
                    code, out, err = self.run_as(how, *args)
                    self.assertNotIn("native:", out)
                    self.assertEqual(err, "")
                    if how == "command":
                        self.assertTrue(self.python_started())
        self.assertEqual(self.run_as("command", "whoami"), (0, "not a rex-crew pane\n", ""))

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
                    if how == "command":
                        self.assertFalse(self.python_started(), "the sh side didn't exec")

    def test_impl_python_runs_everything_in_python(self):
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "version", env={"REX_CREW_IMPL": "python"}),
                                 self.python_version())

    def test_impl_native_runs_everything_native(self):
        for how in ("command", "python"):
            with self.subTest(how=how):
                self.assertEqual(self.run_as(how, "whoami", env={"REX_CREW_IMPL": "native"}),
                                 (0, "native: [whoami]\n", ""))
                if how == "command":
                    self.assertFalse(self.python_started())

    def test_impl_native_without_the_binary_fails(self):
        os.remove(self.native)
        for how in ("command", "python"):
            with self.subTest(how=how):
                code, out, err = self.run_as(how, "version", env={"REX_CREW_IMPL": "native"})
                self.assertEqual((code, out), (126, ""))
                self.assertIn("rex-crew-native", err)

    def test_a_native_binary_that_cant_run_leaves_it_to_python(self):
        # Not executable: both sides run the command in Python.
        os.chmod(self.native, 0o644)
        for how in ("command", "python"):
            with self.subTest(how=how, native="not executable"):
                self.assertEqual(self.run_as(how, "version"), self.python_version())
        # Missing: the same.
        os.remove(self.native)
        for how in ("command", "python"):
            with self.subTest(how=how, native="missing"):
                self.assertEqual(self.run_as(how, "version"), self.python_version())

    def test_a_failed_exec_from_python_falls_back(self):
        # Executable but not a program the system can start (the wrong
        # architecture, say): os.execv fails and Python runs the command. The
        # sh path can't fall back once it has exec'd; each install checks the
        # binary with `version` first (rust-port.md 6.1).
        with open(self.native, "wb") as f:
            f.write(b"\xca\xfe\xba\xbe" + b"\0" * 60)
        os.chmod(self.native, 0o755)
        self.assertEqual(self.run_as("python", "version"), self.python_version())

    def test_the_python_named_by_rex_crew_python_runs_the_rest(self):
        # An unported command started from a minimal PATH (Rex's action
        # environment) gets the Python the native side passes on.
        self.assertEqual(self.run_as("command", "whoami", env={"PATH": "/nonexistent"}),
                         (0, "not a rex-crew pane\n", ""))
        self.assertTrue(self.python_started())

if __name__ == "__main__":
    unittest.main()
