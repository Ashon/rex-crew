"""What rex prints is read as UTF-8 whatever it holds: a pane's screen, a
label or another host's answer with bytes that aren't UTF-8 shows U+FFFD in
their place, never a traceback, and \\r\\n or a lone \\r reads as \\n. (The
pure fixture rex_text.json pins the decoding byte by byte; this pins that the
commands use it.) The rex here is a shell script: the fake Rex speaks only
JSON text."""

import os
import unittest

from cli.harness import CliCase, both_paths

STUB = r"""#!/bin/sh
case " $* " in
*" capture "*block:gone*) printf 'Error: block \377 is gone\r\nmore\r\n' >&2; exit 1 ;;
*" capture "*) printf 'ok \377\376 line  \r\nnext\rcaf\351\r\n   \r\n\r\n' ;;
*" session.list "*) printf '{"sessions": [{"session_id": "s\377"}]}\r\n' ;;
*" session.list_blocks "*)
    printf '{"blocks": [{"block_id": "block:x", "window_id": "w\351", "label": "dev \377"}]}' ;;
*" crew_projects "*)
    printf '{"host_id": "h-\377", "projects": [{"name": "p\377", "root": "/r\351", "crew": ["a\200"]}]}' ;;
*" crew_overview "*)
    printf '{"host_id": "h-\377", "overview": [{"name": "o\377", "tab": true, "crew": []}]}' ;;
*" whoami "*) printf '{"host_id": "here-\377"}\r\n' ;;
*) printf 'stub rex: no answer for %s\n' "$*" >&2; exit 2 ;;
esac
"""


@both_paths
class RexTextTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.edit_state("demo", lambda s: s.update(
            leader={"block_id": "block:x"},
            crew={"dev": {"block_id": "block:x"}, "rev": {"block_id": "block:gone"}}))
        rex = self.path("stub-rex")
        with open(rex, "w") as f:
            f.write(STUB)
        os.chmod(rex, 0o755)
        self.env["REX_BIN"] = rex

    def test_a_screen(self):
        r = self.ok("peek", "dev", cwd=self.root)
        self.assertEqual((r.out, r.err), ("ok �� line\nnext\ncaf�\n", ""))
        self.assertEqual(self.ok("peek", "dev", "-n", "1", cwd=self.root).out, "caf�\n")

    def test_an_error_from_rex(self):
        r = self.fails("peek", "rev", cwd=self.root)
        self.assertEqual((r.out, r.err), (
            "", "rex-crew: rex capture -s block:gone: Error: block � is gone\nmore\n"))

    def test_tabs(self):
        r = self.ok("projects", "--tabs", "--json", cwd=self.root)
        self.assertEqual([(x["name"], x["tab"]) for x in r.json()], [
            ("demo", {"session_id": "s�", "window_id": "w�", "blocks": ["block:x"]})])
        self.assertEqual(r.err, "")

    def test_another_hosts_projects(self):
        r = self.ok("projects", "--host", "far.ts.net", "--json", cwd=self.root)
        self.assertEqual(r.json(), [{"name": "p�", "root": "/r�", "crew": ["a�"],
                                     "host": "far.ts.net", "host_name": "far",
                                     "label": "p� · far"}])
        self.assertEqual(r.err, "")

    def test_another_hosts_overview(self):
        r = self.ok("overview", "--all-hosts", "--json", cwd=self.root,
                    env={"REX_CREW_HOSTS": "far.ts.net"})
        self.assertEqual([(x["name"], x["host_name"]) for x in r.json()],
                         [("demo", "local"), ("o�", "far")])
        self.assertEqual(r.err, "")


if __name__ == "__main__":
    unittest.main()
