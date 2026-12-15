"""The native build (rust/, installed as libexec/rex-crew-native by
rust/install-native) against the stub it was built from and what the frozen
Python answered (tests/fixtures/frozen_python_argv.json), and through the real
dispatch (cli/native.py). Skipped when there is no native build."""

import json
import os
import re
import subprocess
import unittest

from cli import native
from cli.harness import DEFAULT_BIN, CliCase, usage_error_key

NATIVE = native.native_bin()

# What the binary is run with here: no home, state, crews or rex of the
# user's. Without HOME it would look the user's home up, and a command that
# is native by now would read (or, as `send`, write to) a real crew.
BARE = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent-home",
        "REX_CREW_HOME": "/nonexistent-state", "REX_CREW_CONFIG_HOME": "/nonexistent-config",
        "XDG_CONFIG_HOME": "/nonexistent-xdg-config", "XDG_STATE_HOME": "/nonexistent-xdg-state",
        "REX_BIN": "/nonexistent-rex", "REX_CREW_HOSTS": ""}
# What the frozen Python (Python 3.9) answered, captured when it was removed.
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "fixtures", "frozen_python_argv.json"), encoding="utf-8") as _f:
    FROZEN = json.load(_f)["cases"]


def frozen(group):
    return [c for c in FROZEN if c["group"] == group]


def read(path):
    with open(path) as f:
        return f.read()


@unittest.skipUnless(os.access(NATIVE, os.X_OK), "no native build (rust/install-native)")
class NativeBinaryTest(unittest.TestCase):

    def run_native(self, *args, env=None):
        return subprocess.run([NATIVE] + list(args), capture_output=True, text=True,
                              env=env or BARE, cwd="/", timeout=30)

    def test_it_was_built_from_this_stub(self):
        # build.rs compiles in the stub's VERSION: a binary built from
        # another checkout or release says so here.
        version = re.search(r'^VERSION = "([^"]+)"', read(DEFAULT_BIN), re.M).group(1)
        self.assertEqual(self.run_native("version").stdout, "rex-crew %s\n" % version)

    def assert_as_frozen(self, case, got_code, got_out, got_err):
        self.assertEqual(got_code, case["code"])
        if got_code == 2:
            self.assertEqual(usage_error_key(got_err), case["usage_key"])
        else:
            self.assertEqual(got_out.split("\n")[0], case["first_line"])

    def test_help_flags_as_argparse_reads_them(self):
        # -h then more letters, --help=X, and -h among a subcommand's
        # arguments: what Python 3.9's argparse did, by exit code and usage
        # key (3.12 shows the help for -hz, -hzp and a subcommand's -hz: the
        # native side follows 3.9).
        cases = frozen("help_flags")
        self.assertGreaterEqual(len(cases), 24)
        for case in cases:
            with self.subTest(args=case["args"]):
                got = self.run_native(*case["args"])
                self.assert_as_frozen(case, got.returncode, got.stdout, got.stderr)

    def test_bytes_that_arent_utf8(self):
        # Python decoded argv with surrogateescape and printed \udcXX.
        for case in frozen("bytes"):
            args = [bytes.fromhex(a) for a in case["args_hex"]]
            with self.subTest(args=args):
                got = subprocess.run([NATIVE.encode()] + args, capture_output=True,
                                     env=BARE, cwd="/")
                self.assert_as_frozen(case, got.returncode,
                                      got.stdout.decode("utf-8", "surrogateescape"),
                                      got.stderr.decode("utf-8", "surrogateescape"))

    def test_a_reader_that_goes_away(self):
        # SIGPIPE's default: an exit by signal, nothing printed (no panic).
        p = subprocess.run(["/bin/sh", "-c", '(sleep 0.3; "$0" version; echo "exit $?" >&2) | true',
                            NATIVE], capture_output=True, text=True, timeout=30, env=BARE,
                           cwd="/")
        self.assertEqual(p.stderr, "exit 141\n")

    def test_it_keeps_every_command_the_python_had(self):
        # argparse lists the subcommands in an "invalid choice" error, in the
        # order they were added: every one the frozen Python had, in its order.
        [case] = [c for c in frozen("usage") if c["args"] == ["nope"]]
        got = self.run_native("nope")
        self.assertEqual(got.returncode, 2)
        listed = re.findall(r"[a-z-]+", got.stderr.split("choose from", 1)[1])
        self.assertEqual([c for c in listed if c in case["choices"]], case["choices"])

    def test_it_links_only_the_systems_libraries(self):
        # libSystem, and libiconv (the libc crate links it on Apple targets):
        # both in every macOS, nothing to install.
        out = subprocess.run(["otool", "-L", NATIVE], capture_output=True, text=True).stdout
        libs = [l.split()[0] for l in out.splitlines()[1:] if l.strip()]
        self.assertIn("/usr/lib/libSystem.B.dylib", libs)
        self.assertLessEqual(set(libs), {"/usr/lib/libSystem.B.dylib", "/usr/lib/libiconv.2.dylib"})


@unittest.skipUnless(os.access(NATIVE, os.X_OK), "no native build (rust/install-native)")
class NativeVersionTest(CliCase):
    """`version` on the native side, through a staged stub."""

    def setUp(self):
        super().setUp()
        self.staged = native.stage(DEFAULT_BIN, self.path("build"))

    def build(self):
        return getattr(self, "staged", None) or super().build()

    def test_version_through_the_stub(self):
        version = re.search(r'^VERSION = "([^"]+)"', read(DEFAULT_BIN), re.M).group(1)
        for args in (["version"], ["-p", "x", "version"], ["--project=x", "version"],
                     ["-px", "version"]):
            got = self.run_cli(*args)
            self.assertEqual((got.code, got.out, got.err), (0, "rex-crew %s\n" % version, ""),
                             args)

    def test_it_runs_natively(self):
        # A stand-in proves the dispatch reached the native side.
        fake = self.path("fake-native")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\necho from-native\n")
        os.chmod(fake, 0o755)
        os.replace(fake, os.path.join(self.path("build"), "libexec", "rex-crew-native"))
        self.assertEqual(self.run_cli("version").out, "from-native\n")

    def test_usage_errors_match_by_their_key(self):
        [case] = [c for c in frozen("usage") if c["args"] == ["version", "extra"]]
        got = self.run_cli("version", "extra")
        self.assertEqual((got.code, got.out), (2, ""))
        self.assertEqual(usage_error_key(got.err), case["usage_key"])
