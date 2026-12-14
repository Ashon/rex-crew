"""The native build (rust/, installed as libexec/rex-crew-native by
rust/install-native) against the stub it was built from, and through the real
dispatch (cli/native.py). Skipped when there is no native build: without
cargo the stub runs everything in Python."""

import os
import re
import subprocess
import sys
import unittest

from cli import native
from cli.harness import DEFAULT_BIN, CliCase, both_paths, usage_error_key

NATIVE = native.native_bin()

# What the binary is run with here: no home, state, crews or rex of the
# user's. Without HOME it would look the user's home up, and a command that
# is native by now would read (or, as `send`, write to) a real crew.
BARE = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent-home",
        "REX_CREW_HOME": "/nonexistent-state", "REX_CREW_CONFIG_HOME": "/nonexistent-config",
        "XDG_CONFIG_HOME": "/nonexistent-xdg-config", "XDG_STATE_HOME": "/nonexistent-xdg-state",
        "REX_BIN": "/nonexistent-rex", "REX_CREW_HOSTS": ""}


def read(path):
    with open(path) as f:
        return f.read()


@unittest.skipUnless(os.access(NATIVE, os.X_OK), "no native build (rust/install-native)")
class NativeBinaryTest(unittest.TestCase):

    def run_native(self, *args, env=None):
        return subprocess.run([NATIVE] + list(args), capture_output=True, text=True,
                              env=env or BARE, cwd="/", timeout=30)

    def test_it_was_built_from_this_stub(self):
        # build.rs compiles in the stub's VERSION and REX_CREW_PORTED: a
        # binary built from another checkout or release says so here.
        stub = read(DEFAULT_BIN)
        version = re.search(r'^VERSION = "([^"]+)"', stub, re.M).group(1)
        self.assertEqual(self.run_native("version").stdout, "rex-crew %s\n" % version)
        self.assertEqual(self.run_native("--ported").stdout.split(), native.ported_line(stub))

    def test_it_runs_every_command_the_stub_sends_it(self):
        # A command in PORTED that the binary doesn't run would reach the
        # refusal (exit 1) in every pane.
        ported = set(self.run_native("--ported").stdout.split())
        native = set(self.run_native("--native").stdout.split())
        self.assertLessEqual(ported, native)

    def test_help_flags_as_argparse_reads_them(self):
        # -h then more letters, --help=X, and -h among a subcommand's
        # arguments: what Python 3.9's argparse does, by exit code and usage
        # key (3.12 shows the help for -hz, -hzp and a subcommand's -hz: the
        # native side follows 3.9, so those are compared only there).
        same = ["-hp version", "-hpx version", "-hh version", "-hpx", "-hp=x version", "-hp",
                "-hp -x", "-h=x", "-h-p", "--help=x", "--help=", "-p x --help=1", "-p x -h",
                "version -h=x", "version --help=1", "version -h -hz", "version -hh",
                "version extra -h", "version -- -h"]
        only_39 = ["-hz version", "-hzp version", "version -hz", "version extra -hz",
                   "version -hz -h"]
        for args in same + (only_39 if sys.version_info[:2] == (3, 9) else []):
            with self.subTest(args=args):
                python = subprocess.run([sys.executable, DEFAULT_BIN] + args.split(),
                                        capture_output=True, text=True,
                                        env={"PATH": "/usr/bin:/bin", "REX_CREW_IMPL": "python",
                                             "REX_CREW_HOME": "/nonexistent-state",
                                             "REX_CREW_CONFIG_HOME": "/nonexistent-config"})
                got = self.run_native(*args.split())
                self.assertEqual(got.returncode, python.returncode)
                if got.returncode == 2:
                    self.assertEqual(usage_error_key(got.stderr), usage_error_key(python.stderr))
                else:
                    self.assertEqual(got.stdout.split("\n")[0], python.stdout.split("\n")[0])

    def test_bytes_that_arent_utf8(self):
        # Python decodes argv with surrogateescape and prints \udcXX.
        for args in ([b"version", b"\xff"], [b"recrew", b"--plan", b"p\xff"], [b"n\xffpe"]):
            with self.subTest(args=args):
                python = subprocess.run([sys.executable.encode(), DEFAULT_BIN.encode()] + args,
                                        capture_output=True, env={"PATH": "/usr/bin:/bin",
                                                                  "REX_CREW_IMPL": "python",
                                                                  "REX_CREW_HOME": "/nonexistent-state",
                                                                  "REX_CREW_CONFIG_HOME": "/nonexistent-config"})
                got = subprocess.run([NATIVE.encode()] + args, capture_output=True,
                                     env=BARE, cwd="/")
                if args[0] == b"recrew":  # refused before any of its arguments are read
                    self.assertEqual(got.returncode, 1)
                    continue
                self.assertEqual(got.returncode, python.returncode)
                self.assertEqual(usage_error_key(got.stderr.decode()),
                                 usage_error_key(python.stderr.decode()))

    def test_a_reader_that_goes_away(self):
        # SIGPIPE's default: an exit by signal, nothing printed (no panic).
        p = subprocess.run(["/bin/sh", "-c", '(sleep 0.3; "$0" version; echo "exit $?" >&2) | true',
                            NATIVE], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.stderr, "exit 141\n")

    def test_an_unported_command_is_refused_whole(self):
        # recrew: the last command to be ported (docs/design/rust-port.md).
        p = self.run_native("recrew", "--plan", "-")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, "")
        self.assertEqual(p.stderr, "rex-crew: `recrew` isn't in the native build yet; "
                         "REX_CREW_IMPL=python runs it\n")

    def test_it_knows_the_same_commands(self):
        # argparse lists the subcommands in an "invalid choice" error (3.9
        # quotes them, 3.12 doesn't): the native table must name the same.
        def choices(err):
            return re.findall(r"[a-z-]+", err.split("choose from", 1)[1])
        python = subprocess.run([sys.executable, DEFAULT_BIN, "nope"], capture_output=True,
                                text=True, env={"PATH": "/usr/bin:/bin", "REX_CREW_IMPL": "python"})
        got = self.run_native("nope")
        self.assertEqual((got.returncode, python.returncode), (2, 2))
        self.assertEqual(choices(got.stderr), choices(python.stderr))

    def test_it_links_only_the_systems_libraries(self):
        # libSystem, and libiconv (the libc crate links it on Apple targets):
        # both in every macOS, nothing to install.
        out = subprocess.run(["otool", "-L", NATIVE], capture_output=True, text=True).stdout
        libs = [l.split()[0] for l in out.splitlines()[1:] if l.strip()]
        self.assertIn("/usr/lib/libSystem.B.dylib", libs)
        self.assertLessEqual(set(libs), {"/usr/lib/libSystem.B.dylib", "/usr/lib/libiconv.2.dylib"})


@unittest.skipUnless(os.access(NATIVE, os.X_OK), "no native build (rust/install-native)")
@both_paths
class NativeVersionTest(CliCase):
    """`version` on the native side, through a staged stub that ports it,
    next to the same commands on the Python side."""

    def setUp(self):
        super().setUp()
        self.staged = native.stage(DEFAULT_BIN, ["version"], self.path("build"))

    def both(self, *args):
        python = self.run_cli(*args, env={"REX_CREW_IMPL": "python"})
        got = self.run_cli(*args)
        return python, got

    def build(self):
        return getattr(self, "staged", None) or super().build()

    def test_version_matches_python(self):
        for args in (["version"], ["-p", "x", "version"], ["--project=x", "version"],
                     ["-px", "version"]):
            python, got = self.both(*args)
            self.assertEqual((got.code, got.out, got.err), (python.code, python.out, python.err),
                             args)

    def test_it_runs_natively(self):
        # A stand-in proves the dispatch reached the native side.
        fake = self.path("fake-native")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\necho from-native\n")
        os.chmod(fake, 0o755)
        os.replace(fake, os.path.join(self.path("build"), "libexec", "rex-crew-native"))
        self.assertEqual(self.run_cli("version").out, "from-native\n")
        version = re.search(r'^VERSION = "([^"]+)"', read(DEFAULT_BIN), re.M).group(1)
        self.assertEqual(self.run_cli("version", env={"REX_CREW_IMPL": "python"}).out,
                         "rex-crew %s\n" % version)  # the Python side, as before

    def test_usage_errors_match_by_their_key(self):
        python, got = self.both("version", "extra")
        self.assertEqual((got.code, got.out), (2, ""))
        self.assertEqual(usage_error_key(got.err), usage_error_key(python.err))
