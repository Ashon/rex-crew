"""The parity runner finds differences: builds that differ on purpose (copies
of bin/rex-crew with one change) must be reported, and an unchanged copy at
another path must not be."""

import os
import shutil
import stat
import tempfile
import unittest

import parity
from cli import harness


def build_copy(folder, name, old=None, new=None):
    """bin/rex-crew copied to folder/name/rex-crew, with old replaced by new."""
    with open(harness.DEFAULT_BIN) as f:
        text = f.read()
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

    def diff(self, fn, *sides):
        ref = parity.run(fn, (self.a,), self.folder())
        self.assertIsNone(ref["error"])
        return parity.compare(ref, parity.run(fn, sides, self.folder()))

    def test_an_unchanged_copy_matches(self):
        # Its path differs: normalization turns both into {bin}.
        for fn in (parity.init_and_config, parity.mail_report_and_log,
                   parity.status_and_statusline):
            with self.subTest(scenario=fn.__name__):
                self.assertEqual(self.diff(fn, self.copy), [])
                self.assertEqual(self.diff(fn, self.copy, self.a), [])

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
