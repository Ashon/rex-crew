"""The parity runner finds differences: builds that differ on purpose (copies
of the frozen Python, libexec/rex-crew.py, with one change) must be reported,
and an unchanged copy at another path must not be."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import guard  # noqa: F401  (no build is started on the user's own home)
import parity
from cli import harness


def body_text(old=None, new=None):
    """The frozen Python's source, with old replaced by new."""
    with open(harness.BODY) as f:
        text = f.read()
    if old is not None:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return text


def build_copy(folder, name, old=None, new=None):
    """The frozen Python copied to folder/name/rex-crew, a build of its own
    (it is still the whole Python script, run in Python with no native build
    beside it), with old replaced by new."""
    text = body_text()
    if old is not None:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    path = os.path.join(folder, name, "rex-crew")
    os.makedirs(os.path.dirname(path))
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return parity.Side(path, name)


class ParityRunnerTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-parity-test-"))
        cls.a = parity.Side(harness.DEFAULT_BIN, "A")
        cls.copy = build_copy(cls.tmp, "copy")
        cls.indent = build_copy(cls.tmp, "indent", "json.dump(data, f, indent=2, ensure_ascii=False)",
                                "json.dump(data, f, indent=1, ensure_ascii=False)")
        cls.text = build_copy(cls.tmp, "text", '"from": sender, "text": text.strip()}',
                              '"from": sender, "text": text.strip() + "."}')
        cls.gaps = build_copy(cls.tmp, "gaps", 'msg = {"seq": last_mail_seq(project) + 1',
                              'msg = {"seq": last_mail_seq(project) + 2')
        cls.unended = build_copy(cls.tmp, "unended",
                                 'data = (json.dumps(msg, ensure_ascii=False) + "\\n").encode("utf-8")',
                                 'data = json.dumps(msg, ensure_ascii=False).encode("utf-8")')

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

    def test_without_the_shared_path_a_cut_path_differs(self):
        # `log` cuts long lines with "…", in the middle of the build's path,
        # where {bin} can't be written: hence each side's build at one path.
        found = self.diff(parity.send_through_the_fake, self.copy, stage=False)
        self.assertTrue(any("(log): stdout differs" in p for p in found), found)

    def test_place_copies_a_native_binary_beside_the_build(self):
        native = os.path.join(self.tmp, "native-side", "libexec", "rex-crew-native")
        side = build_copy(os.path.join(self.tmp, "native-side"), "bin")
        os.makedirs(os.path.dirname(native))
        with open(native, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(native, 0o755)
        stage = os.path.join(self.tmp, "placed", "bin", "rex-crew")
        side.place(stage)
        there = os.path.join(self.tmp, "placed", "libexec", "rex-crew-native")
        self.assertTrue(os.access(stage, os.X_OK) and os.access(there, os.X_OK))
        self.copy.place(stage)  # a side without one: none is left behind
        self.assertFalse(os.path.exists(there))

    def test_place_copies_the_rex_folder(self):
        # package_root() is the build's ../.. outside Homebrew: rex_crew.lua
        # and the OpenCode plugin must be found at the stage as beside the build.
        stage = os.path.join(self.tmp, "placed-rex", "bin", "rex-crew")
        self.a.place(stage)
        lua = os.path.join(self.tmp, "placed-rex", "rex", "rex_crew.lua")
        with open(lua) as f, open(os.path.join(harness.ROOT, "rex", "rex_crew.lua")) as g:
            self.assertEqual(f.read(), g.read())
        self.assertFalse(os.path.islink(os.path.dirname(lua)))
        # The staged build itself finds it: rex_lua_dir() is the stage's rex/.
        probe = ("import importlib.machinery as m, importlib.util as u, sys\n"
                 "l = m.SourceFileLoader('rc', sys.argv[1])\n"
                 "rc = u.module_from_spec(u.spec_from_loader('rc', l)); l.exec_module(rc)\n"
                 "print(rc.rex_lua_dir())\n")
        # The build's code in a process of its own: a home of its own too.
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        env.update(HOME=self.tmp, REX_BIN=os.path.join(self.tmp, "no-rex"))
        body = os.path.join(self.tmp, "placed-rex", "libexec", "rex-crew.py")
        found = subprocess.run([sys.executable, "-c", probe, body], capture_output=True,
                               text=True, env=env, check=True).stdout.strip()
        self.assertEqual(os.path.realpath(found), os.path.dirname(lua))
        self.copy.place(stage)  # a copy without rex/: none is left behind
        self.assertFalse(os.path.exists(os.path.dirname(lua)))

    def test_an_impl_python_side_runs_the_frozen_python(self):
        # IMPL=python:BUILD runs the stub with REX_CREW_IMPL=python: the
        # Python beside it, here with one change, which must show.
        root = os.path.join(self.tmp, "impl")
        stub = os.path.join(root, "bin", "rex-crew")
        os.makedirs(os.path.dirname(stub))
        os.makedirs(os.path.join(root, "libexec"))
        shutil.copy2(harness.DEFAULT_BIN, stub)
        with open(os.path.join(root, "libexec", "rex-crew.py"), "w") as f:
            f.write(body_text('"from": sender, "text": text.strip()}',
                              '"from": sender, "text": text.strip() + "."}'))
        side = parity.Side(parity.IMPL_PYTHON + stub, "frozen")
        self.assertTrue(side.impl_python)
        self.assertEqual(side.build, stub)
        found = self.diff(parity.mail_report_and_log, side)
        self.assertTrue(any("demo.mail.jsonl: different contents" in p for p in found), found)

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
        found = parity.contention(self.a, self.unended, 2, self.folder())
        self.assertEqual(found, ["the mailbox doesn't end in a newline"])

    def test_rex_calls_and_background_starts_are_compared(self):
        run = {"steps": [], "tree": {}, "rex": [{"argv": ["send"]}], "detached": [],
               "error": None}
        other = dict(run, rex=[{"argv": ["send-key"]}], detached=[{"argv": ["relay"]}])
        found = parity.compare(run, other)
        self.assertEqual([p.split("\n")[0] for p in found],
                         ["rex calls differ", "background starts differ: A [], B [{'argv': ['relay']}]"])


class KnownDifferenceTest(unittest.TestCase):
    """A step run with known=KEY may differ, and so may all that follows it."""

    def run_of(self, *steps, tree=None, error=None):
        return {"steps": [{"side": "A", "args": [args], "code": code, "out": out, "err": "",
                           "known": known} for args, code, out, known in steps],
                "tree": tree or {}, "rex": [], "detached": [], "error": error}

    def test_from_the_known_step_on_nothing_is_compared(self):
        a = self.run_of(("one", 0, "x", None), ("two", 0, "ok", "overview-mailbox-unreadable"),
                        ("three", 0, "y", None), tree={"f": b"a"})
        b = self.run_of(("one", 0, "x", None), ("two", 1, "", "overview-mailbox-unreadable"),
                        ("three", 1, "z", None), tree={"f": b"b", "g": b""},
                        error="AssertionError: later")
        self.assertEqual(parity.compare(a, b), [])
        self.assertEqual(parity.known_step(a, b), (1, "overview-mailbox-unreadable"))

    def test_what_came_before_it_still_counts(self):
        a = self.run_of(("one", 0, "x", None), ("two", 0, "", "overview-mailbox-unreadable"))
        b = self.run_of(("one", 0, "y", None), ("two", 1, "", "overview-mailbox-unreadable"))
        found = parity.compare(a, b)
        self.assertEqual(len(found), 1)
        self.assertIn("step 1 (one): stdout differs", found[0])

    def test_without_a_known_step_everything_counts(self):
        a = self.run_of(("one", 0, "x", None), tree={"f": b"a"})
        b = self.run_of(("one", 0, "x", None), tree={"f": b"b"})
        self.assertEqual(parity.known_step(a, b), None)
        self.assertTrue(parity.compare(a, b))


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
