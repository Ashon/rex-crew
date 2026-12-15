"""The plugin manifests that ship beside bin/rex-crew: each carries the
release's version, and rexd's rex-plugin.toml names a config that loads
rex_crew.lua. Moved from tests/test_rex_crew.py's VersionTest when that file
went (phase 8); VERSION is read as rust/build.rs and rust/install-native read
it, so a release bump that misses a manifest fails here."""

import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def read(rel):
    with open(os.path.join(ROOT, rel)) as f:
        return f.read()


def stub_version():
    m = re.search(r'^VERSION = "([^"]*)"$', read("bin/rex-crew"), re.M)
    assert m, "bin/rex-crew has no VERSION = \"...\" line"
    return m.group(1)


class ManifestTest(unittest.TestCase):

    def toml_string(self, text, key):
        m = re.search(r'^%s\s*=\s*"([^"]*)"\s*$' % re.escape(key), text, re.M)
        self.assertIsNotNone(m, "rex-plugin.toml has no %s" % key)
        return m.group(1)

    def test_versions_match(self):
        version = stub_version()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        for rel in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
            self.assertEqual(json.loads(read(rel))["version"], version, rel)
        self.assertEqual(self.toml_string(read("rex-plugin.toml"), "version"), version)

    def test_rexd_manifest(self):
        text = read("rex-plugin.toml")
        self.assertRegex(self.toml_string(text, "id"), r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
        config = self.toml_string(text, "config")
        self.assertTrue(os.path.isfile(os.path.join(ROOT, config)), config)
        self.assertIn("/rex/rex_crew.lua", read(config))


if __name__ == "__main__":
    unittest.main()
