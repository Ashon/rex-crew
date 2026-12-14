"""JSON both sides read alike (the leader, 2026-12-14): bin/rex-crew's
json_loads() and the native jsonfmt::loads() refuse NaN and Infinity, a
number that overflows (a float beyond f64, an integer beyond 64 bits), a
lone surrogate and nesting deeper than 127, and read the integer -0 as 0. A
whole file that holds one is "PATH is not valid JSON" (one line, exit 1); a
line file (the log, a mailbox) skips that line."""

import json
import os

from cli.harness import CliCase, both_paths

REFUSED = {
    "NaN": '{"n": NaN}',
    "Infinity": '{"n": -Infinity}',
    "a float beyond f64": '{"n": 1e400}',
    "an integer beyond 64 bits": '{"n": 18446744073709551616}',
    "a negative one": '{"n": -9223372036854775809}',
    "an integer past Python's digit limit": '{"n": %s}' % ("9" * 5000),
    "a lone surrogate": '{"n": "\\ud800"}',
    "a lone surrogate key": '{"\\udc00": 1}',
    "nesting deeper than 127": '{"n": %s1%s}' % ("[" * 127, "]" * 127),
    # json.loads keeps a repeated key's last value; what the first held is refused all the same.
    "a lone surrogate in a repeated key's first value": '{"n": "\\ud800", "n": 1}',
    "nesting in a repeated key's first value": '{"n": %s1%s, "n": 1}' % ("[" * 130, "]" * 130),
}


@both_paths
class StrictJsonTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.log_path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)

    def entry(self, n, extra=""):
        return ('{"at": "2026-01-02T03:%02d:00Z", "from": "leader", "to": "dev", '
                '"text": "task %d", "status": "delivered"%s}\n' % (n, n, extra))

    def test_log_lines_it_refuses_are_skipped(self):
        lines = [self.entry(1)]
        for i, text in enumerate(REFUSED.values(), 2):
            lines.append(self.entry(i, ", " + text[1:-1]))
        lines.append(self.entry(20, ', "n": -0, "m": [-0, -0.0], "deep": %s1%s'
                                % ("[" * 126, "]" * 126)))
        with open(self.log_path, "w") as f:
            f.write("".join(lines))
        entries = self.ok("log", "--json", cwd=self.root).json()
        self.assertEqual([e["text"] for e in entries], ["task 1", "task 20"])
        self.assertEqual((entries[1]["n"], entries[1]["m"]), (0, [0, -0.0]))
        self.assertIn('"n": 0,', self.ok("log", "--json", cwd=self.root).out)

    def test_a_crew_json_it_refuses_is_one_line(self):
        path = os.path.join(self.config_home, "crews", "demo", "crew.json")
        with open(path) as f:
            good = json.load(f)
        for why, text in REFUSED.items():
            with self.subTest(why):
                with open(path, "w") as f:
                    f.write(json.dumps(good)[:-1] + ", " + text[1:])
                r = self.fails("-p", os.path.dirname(path), "config")
                self.assertIn(" %s is not valid JSON: " % path, r.err)
                self.assertEqual(len(r.err.splitlines()), 1, r)
        with open(path, "w") as f:
            f.write(json.dumps(good)[:-1] + ', "n": -0}')
        self.ok("-p", os.path.dirname(path), "config")
