"""The known Python differences (cli/known_differences.py) and how a test
uses them: @python_differs(KEY) and self.python_differs(KEY) run a case only
where its command runs natively."""

import json
import os
import re
import shutil
import tempfile
import unittest

from cli import harness, known_differences, test_golden
from cli.harness import CliCase, python_differs

KEY = "overview-mailbox-unreadable"  # about `overview`


class ListTest(unittest.TestCase):

    def test_every_entry_names_a_command_and_says_why_in_one_line(self):
        with open(harness.BODY, encoding="utf-8") as f:
            commands = set(re.findall(r'\badd\("([a-z-]+)", cmd_', f.read()))
        self.assertIn("overview", commands)
        for key, (command, why) in known_differences.PYTHON_KNOWN_DIFFERENCES.items():
            with self.subTest(key=key):
                self.assertRegex(key, r"^[a-z0-9-]+$")
                self.assertIn(command, commands)
                self.assertTrue(why.strip())
                self.assertNotIn("\n", why)

    def test_a_key_it_doesnt_have(self):
        with self.assertRaisesRegex(KeyError, "'nope' isn't in tests/cli/known_differences.py"):
            known_differences.entry("nope")
        with self.assertRaises(KeyError):  # where the decorator is used: at import
            python_differs("nope")


def probe_class():
    """A CliCase whose build is a file the test writes, and no homes (made
    here, so the loader doesn't collect it as a test)."""

    class Probe(CliCase):
        built = None

        def setUp(self):
            pass

        def build(self):
            return self.built

        @python_differs(KEY)
        def test_only_native(self):
            pass
    return Probe



class WhereItRunsTest(unittest.TestCase):

    def setUp(self):
        self.Probe = probe_class()
        self.folder = tempfile.mkdtemp(prefix="rex-crew-known-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.addCleanup(harness._PORTED.clear)

    def stub(self, ported=None):
        """A stub of a release with a REX_CREW_PORTED list (0.5.x), or with
        none (phase 8 on: every command native)."""
        path = os.path.join(self.folder, "rex-crew-%d" % len(os.listdir(self.folder)))
        with open(path, "w") as f:
            f.write('#!/bin/sh\n# python3\n')
            if ported is not None:
                f.write('REX_CREW_PORTED="%s"\n' % ported)
        return path

    def native(self):
        path = os.path.join(self.folder, "rex-crew-native")
        with open(path, "wb") as f:
            f.write(b"\xcf\xfa\xed\xfe binary")
        return path

    def run_probe(self, build):
        self.Probe.built = build
        result = unittest.TestResult()
        self.Probe("test_only_native").run(result)
        return result

    def test_on_python_it_skips_with_the_why(self):
        for ported in ("", "version status", "overviews"):
            with self.subTest(ported=ported):
                result = self.run_probe(self.stub(ported))
                why = known_differences.entry(KEY)[1]
                self.assertEqual([r for _, r in result.skipped],
                                 ["known Python difference (%s): %s" % (KEY, why)])
                probe = self.Probe("test_only_native")
                self.assertTrue(probe.python_differs(KEY))
                self.assertFalse(probe.runs_natively("overview"))

    def test_under_impl_python_it_skips(self):
        probe = self.Probe("test_only_native")
        probe.built, probe.env = self.stub(), {"REX_CREW_IMPL": "python"}
        self.assertTrue(probe.python_differs(KEY))
        self.assertFalse(probe.runs_natively("overview"))

    def test_where_the_command_is_native_it_runs(self):
        for build in (self.stub("overview"), self.stub("version overview status"), self.stub(),
                      self.native()):
            with self.subTest(build=os.path.basename(build)):
                result = self.run_probe(build)
                self.assertEqual((result.testsRun, result.skipped, result.failures), (1, [], []))
                self.assertFalse(self.Probe("test_only_native").python_differs(KEY))


class GoldenCaseTest(unittest.TestCase):
    """A golden case with "known": KEY isn't compared where its command runs
    on Python (cli/test_golden.py)."""

    def run_fixture(self, case):
        folder = tempfile.mkdtemp(prefix="rex-crew-known-")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "probe.json")
        with open(path, "w") as f:
            json.dump({"crew": {"name": "demo", "crew": ["dev:claude"]}, "tab": None,
                       "cases": [dict(case, name="probe", args=["overview"])]}, f)
        golden = test_golden.GoldenTest("test_there_are_files")
        golden.setUp()
        try:
            golden.run_file(path)
            return golden
        finally:
            golden.doCleanups()

    def test_not_compared_on_python(self):
        case = {"known": KEY, "code": 0, "out": "what only native prints\n"}
        probe = test_golden.GoldenTest("test_there_are_files")
        if probe.python_differs(KEY):
            self.run_fixture(case)  # passes: not compared
        else:
            with self.assertRaises(AssertionError):
                self.run_fixture(case)

    def test_a_key_it_doesnt_have(self):
        with self.assertRaisesRegex(KeyError, "'nope'"):
            self.run_fixture({"known": "nope", "out": "x"})


if __name__ == "__main__":
    unittest.main()
