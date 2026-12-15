"""The parity runner finds differences: builds that differ on purpose (this
checkout's native build behind a stand-in stub that changes one thing it
left) must be reported, and an unchanged copy at another path must not be."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import guard  # noqa: F401  (no build is started on the user's own home)
import parity
from cli import harness, native

# A changed build: bin/rex-crew runs the native build beside it as it is, then
# makes one change (CHANGE) to what that left, under the mailbox's own lock.
STAND_IN = r"""#!/usr/bin/env python3
import fcntl, glob, json, os, re, subprocess, sys
CHANGE = %r
# Read by the runner, as a stub's VERSION line.
VERSION = "9.9.9"
here = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
native = [os.path.join(here, "libexec", "rex-crew-native")] + sys.argv[1:]
if CHANGE == "version":  # another release: says its own number
    p = subprocess.run(native, stdout=subprocess.PIPE)
    sys.stdout.buffer.write(re.sub(rb"^rex-crew [0-9.]+$", b"rex-crew 9.9.9", p.stdout,
                                   flags=re.M))
    sys.exit(p.returncode)
code = subprocess.call(native)


def last_line(change):
    for box in glob.glob(os.path.join(os.environ["REX_CREW_HOME"], "projects", "*.mail.jsonl")):
        with open(box[:-len(".jsonl")] + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(box, "rb") as f:
                data = f.read()
            with open(box, "wb") as f:
                f.write(change(data))


def edit_last(edit):
    def change(data):
        lines = data.rstrip(b"\n").split(b"\n")
        msg = json.loads(lines[-1])
        edit(msg)
        lines[-1] = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        return b"\n".join(lines) + b"\n"
    return change


if "report" in sys.argv:
    if CHANGE == "text":
        last_line(edit_last(lambda m: m.update(text=m["text"] + ".")))
    elif CHANGE == "gaps":
        last_line(edit_last(lambda m: m.update(seq=m["seq"] + 1)))
    elif CHANGE == "unended":
        last_line(lambda data: data.rstrip(b"\n"))
if CHANGE == "indent":
    for top in (os.environ["REX_CREW_CONFIG_HOME"], os.environ["REX_CREW_HOME"],
                os.path.join(os.getcwd(), ".rex-crew")):
        for folder, _, names in os.walk(top):
            for n in names:
                if n.endswith(".json"):
                    path = os.path.join(folder, n)
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                    if text.startswith("{\n  "):
                        with open(path, "w", encoding="utf-8") as f:
                            json.dump(json.loads(text), f, indent=1, ensure_ascii=False)
sys.exit(code)
"""


def build_copy(folder, name, change=None):
    """folder/name/bin/rex-crew: the stub (or, with change, a stand-in for
    it) with this checkout's native build and rex/ beside it, a build of its
    own."""
    stub = native.stage(harness.DEFAULT_BIN, os.path.join(folder, name))
    if change:
        with open(stub, "w") as f:
            f.write(STAND_IN % change)
        os.chmod(stub, 0o755)
    return parity.Side(stub, name)


class ParityRunnerTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-parity-test-"))
        cls.a = parity.Side(harness.DEFAULT_BIN, "A")
        cls.copy = build_copy(cls.tmp, "copy")
        cls.indent = build_copy(cls.tmp, "indent", "indent")
        cls.text = build_copy(cls.tmp, "text", "text")
        cls.gaps = build_copy(cls.tmp, "gaps", "gaps")
        cls.unended = build_copy(cls.tmp, "unended", "unended")
        cls.release = build_copy(cls.tmp, "release", "version")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def folder(self):
        return os.path.join(self.tmp, "run")

    def stage(self):
        return os.path.join(self.tmp, "build", "bin", "rex-crew")

    def diff(self, fn, *sides, stage=True):
        stage = self.stage() if stage else None
        ref = parity.run(fn, (self.a,), self.folder(), stage)
        self.assertIsNone(ref["error"])
        return parity.compare(ref, parity.run(fn, sides, self.folder(), stage))

    def test_an_unchanged_copy_matches(self):
        # Its path differs: normalization turns both into {bin}.
        for fn in (parity.init_and_config, parity.mail_report_and_log,
                   parity.status_and_statusline, parity.send_through_the_fake):
            with self.subTest(scenario=fn.__name__):
                self.assertEqual(self.diff(fn, self.copy), [])
                self.assertEqual(self.diff(fn, self.copy, self.a), [])

    def test_another_release_number_is_no_difference(self):
        # Each side's "rex-crew VERSION" (its stub's VERSION line) is
        # written as "rex-crew {version}"; any other text still counts.
        [fn] = [f for f in parity.SCENARIOS if f.__name__ == "version"]
        self.assertEqual(self.diff(fn, self.release), [])
        self.assertEqual(self.diff(fn, self.release, self.a), [])
        found = self.diff(fn, self.text)  # its stub has VERSION 9.9.9, its output doesn't
        self.assertTrue(any("(version): stdout differs" in p for p in found), found)

    def test_a_python_side_runs_the_stubs_python_part(self):
        # PYTHON:BUILD, as an old init.lua or relay starts the stub.
        side = parity.Side("%s:%s" % (sys.executable, self.copy.build), "py")
        self.assertEqual((side.python, side.build), (sys.executable, self.copy.build))
        self.assertEqual(self.diff(parity.mail_report_and_log, side), [])

    def test_without_the_shared_path_a_cut_path_differs(self):
        # `log` cuts long lines with "…", in the middle of the build's path,
        # where {bin} can't be written: hence each side's build at one path.
        found = self.diff(parity.send_through_the_fake, self.copy, stage=False)
        self.assertTrue(any("(log): stdout differs" in p for p in found), found)

    def test_place_copies_the_package(self):
        # The native build and the rex folder (rex_crew.lua and the OpenCode
        # plugin), found beside the stub as package_root() finds them.
        stage = os.path.join(self.tmp, "placed", "bin", "rex-crew")
        self.copy.place(stage)
        there = os.path.join(self.tmp, "placed", "libexec", "rex-crew-native")
        self.assertTrue(os.access(stage, os.X_OK) and os.access(there, os.X_OK))
        lua = os.path.join(self.tmp, "placed", "rex", "rex_crew.lua")
        with open(lua) as f, open(os.path.join(harness.ROOT, "rex", "rex_crew.lua")) as g:
            self.assertEqual(f.read(), g.read())
        self.assertFalse(os.path.islink(os.path.dirname(lua)))
        # A side without them (a release from before the port, the stub
        # alone): none is left behind.
        bare = os.path.join(self.tmp, "bare", "bin", "rex-crew")
        os.makedirs(os.path.dirname(bare))
        shutil.copy2(harness.DEFAULT_BIN, bare)
        parity.Side(bare, "bare").place(stage)
        self.assertFalse(os.path.exists(there))
        self.assertFalse(os.path.exists(os.path.dirname(lua)))

    def test_formatting_is_told_from_data(self):
        found = self.diff(parity.init_and_config, self.indent)
        self.assertTrue(found)
        self.assertTrue(all("same values, different bytes" in p for p in found), found)

    def test_a_data_difference(self):
        found = self.diff(parity.mail_report_and_log, self.text)
        self.assertTrue(any("demo.mail.jsonl: different contents" in p for p in found), found)
        self.assertTrue(any("(mail" in p and "stdout differs" in p for p in found), found)

    def test_a_mixed_run_finds_what_one_build_wrote(self):
        # A files the first report, the changed build the second: the file
        # and what A then reads both differ from the A-only run.
        found = self.diff(parity.mail_report_and_log, self.a, self.text)
        self.assertTrue(any("different contents" in p for p in found), found)

    def test_contention(self):
        self.assertEqual(parity.contention(self.a, self.copy, 4, self.folder()), [])
        found = parity.contention(self.a, self.gaps, 4, self.folder())
        self.assertTrue(any("numbers aren't 1..8" in p for p in found), found)
        # Lines without their newline: the next writer starts a new line, so
        # the only loss is the last one's newline (the newline repair works).
        # Both sides leave it off, whichever writes last.
        unended_b = parity.Side(self.unended.build, "B")
        found = parity.contention(self.unended, unended_b, 2, self.folder())
        self.assertEqual(found, ["the mailbox doesn't end in a newline"])

    def test_rex_calls_and_background_starts_are_compared(self):
        run = {"steps": [], "tree": {}, "rex": [{"argv": ["send"]}], "detached": [],
               "error": None}
        other = dict(run, rex=[{"argv": ["send-key"]}], detached=[{"argv": ["relay"]}])
        found = parity.compare(run, other)
        self.assertEqual([p.split("\n")[0] for p in found],
                         ["rex calls differ", "background starts differ: A [], B [{'argv': ['relay']}]"])


class BuildRefTest(unittest.TestCase):
    """--a-ref: a git ref's tree, exported and built once (here a release from
    before the port, with no rust/install-native: no cargo run)."""

    REF = "v0.4.1"

    def setUp(self):
        try:
            parity.repo_git("rev-parse", "--verify", self.REF + "^{commit}")
        except subprocess.CalledProcessError:
            self.skipTest("no %s in this clone" % self.REF)
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-parity-ref-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = parity.BUILDS
        parity.BUILDS = self.tmp
        self.addCleanup(setattr, parity, "BUILDS", saved)

    def test_it_exports_the_ref_once(self):
        stub = parity.build_ref(self.REF)
        commit = parity.repo_git("rev-parse", self.REF + "^{commit}")
        self.assertEqual(stub, os.path.join(self.tmp, commit, "bin", "rex-crew"))
        with open(stub) as f:
            self.assertIn('VERSION = "0.4.1"', f.read())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, commit + ".tmp")))
        mark = os.path.join(self.tmp, commit, "bin", "kept")
        open(mark, "w").close()
        self.assertEqual(parity.build_ref(self.REF), stub)  # reused, not exported again
        self.assertTrue(os.path.exists(mark))

    def test_the_last_release_is_a_tag(self):
        self.assertRegex(parity.last_release(), r"^v\d+\.\d+\.\d+")


class UsageErrorKeyTest(unittest.TestCase):
    """Usage errors (exit 2) match by their usage lines and first five words:
    argparse words the rest differently from one Python to the next."""

    USAGE = "usage: rex-crew send [-h] [--from SENDER] [--force] to [message ...]\n"

    def test_the_wordings_of_39_and_312_match(self):
        for old, new in (
                ("rex-crew: error: argument COMMAND: invalid choice: 'x' (choose from 'init', 'add')",
                 "rex-crew: error: argument COMMAND: invalid choice: 'x' (choose from init, add)"),
                ("rex-crew send: error: the following arguments are required: to, message",
                 "rex-crew send: error: the following arguments are required: to")):
            with self.subTest(old=old):
                self.assertEqual(harness.usage_error_key(self.USAGE + old + "\n"),
                                 harness.usage_error_key(self.USAGE + new + "\n"))

    def test_another_error_or_usage_differs(self):
        err = self.USAGE + "rex-crew send: error: the following arguments are required: to\n"
        key = harness.usage_error_key(err)
        self.assertNotEqual(key, harness.usage_error_key(
            self.USAGE + "rex-crew send: error: unrecognized arguments: --nope\n"))
        self.assertNotEqual(key, harness.usage_error_key(err.replace("[--force] ", "")))

    def test_compare_allows_only_that(self):
        def run(err, code=2):
            return {"steps": [{"side": "A", "args": ["send"], "code": code, "out": "",
                               "err": err}], "tree": {}, "rex": [], "detached": [],
                    "error": None}
        a = self.USAGE + "rex-crew send: error: the following arguments are required: to, message\n"
        b = self.USAGE + "rex-crew send: error: the following arguments are required: to\n"
        self.assertEqual(parity.compare(run(a), run(b)), [])
        # Not a usage error (exit 1): every byte counts.
        self.assertTrue(parity.compare(run(a, 1), run(b, 1)))


if __name__ == "__main__":
    unittest.main()
