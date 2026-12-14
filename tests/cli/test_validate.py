"""A crew.json rex-crew refuses, and the defaults it fills in, seen through
`config`. Converted from ValidateConfigTest."""

import os
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class ValidateConfigTest(CliCase):
    def setUp(self):
        super().setUp()
        self.root = self.project_dir("demo")
        self.path = os.path.join(self.root, ".rex-crew", "crew.json")

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(text)

    def refused(self, text):
        """Write text as crew.json; `config` must exit 1 and print nothing."""
        self.write(text)
        r = self.fails("-p", self.root, "config")
        self.assertEqual(r.out, "")
        prefix = "rex-crew: %s" % self.path
        self.assertTrue(r.err.startswith(prefix), r)
        self.assertEqual(r.err.count("\n"), 1, r)
        return r.err[len(prefix):].rstrip("\n")

    def test_bad_name(self):
        self.assertEqual(self.refused('{"crew": [{"name": "Bad Name"}]}'),
                         ": bad crew name 'Bad Name' (use a-z, 0-9, - and _; "
                         "not all, crew, leader, user)")

    def test_reserved_name(self):
        self.assertIn("bad crew name 'leader'", self.refused('{"crew": [{"name": "leader"}]}'))

    def test_duplicate_name(self):
        self.assertEqual(self.refused('{"crew": [{"name": "alpha"}, {"name": "alpha"}]}'),
                         ": crew name 'alpha' appears twice")

    def test_missing_name(self):
        self.assertIn("bad crew name None", self.refused('{"crew": [{"agent": "claude"}]}'))

    def test_defaults_are_filled(self):
        self.write('{"crew": [{"name": "alpha"}]}')
        r = self.ok("-p", self.root, "config")
        cfg = r.json()
        self.assertEqual(cfg["crew"][0]["agent"], "claude")
        self.assertEqual(cfg["version"], 1)
        self.assertEqual(cfg["leader"], {"agent": "claude"})
        self.assertIn("#   alpha        claude    effort -, model -", r.err.splitlines())

    def test_existing_agent_kept(self):
        self.write('{"crew": [{"name": "alpha", "agent": "opencode"}]}')
        self.assertEqual(self.ok("-p", self.root, "config").json()["crew"][0]["agent"],
                         "opencode")

    def test_not_an_object(self):
        self.assertEqual(self.refused('[1]'), " must hold a JSON object")
        self.assertEqual(self.refused('"crew"'), " must hold a JSON object")

    def test_crew_must_be_a_list(self):
        self.assertEqual(self.refused('{"crew": {"alpha": {}}}'), ': "crew" must be a list')

    def test_not_json(self):
        self.assertIn("is not valid JSON", self.refused("{nope"))
        self.assertEqual(self.rex_calls(), [])

    def test_not_utf8(self):
        # A traceback (UnicodeDecodeError) before 1-2b.
        self.write("")
        with open(self.path, "wb") as f:
            f.write(b'{"crew": [], "x": "\xff"}')
        r = self.fails("-p", self.root, "config")
        self.assertEqual(r.out, "")
        self.assertTrue(r.err.startswith("rex-crew: %s is not valid JSON: " % self.path), r)
        self.assertEqual(r.err.count("\n"), 1, r)


if __name__ == "__main__":
    unittest.main()
