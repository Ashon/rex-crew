"""The determinism hooks: no-ops unless a test sets them."""

import io
import json
import os
import re
import tokenize
import time
import unittest

from cli.harness import CliCase, both_paths, python_runnable, source_build, target


def mailbox(case, name="demo"):
    path = os.path.join(case.state_home, "projects", name + ".mail.jsonl")
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


@both_paths
class HooksTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()

    def test_without_hooks_time_and_ids_are_real(self):
        self.ok("report", "--from", "dev", "one", cwd=self.root)
        msg = mailbox(self)[0]
        self.assertRegex(msg["id"], r"^[0-9a-f]{8}$")
        self.assertRegex(msg["src"], r"^send:[0-9a-f]{32}$")
        at = time.mktime(time.strptime(msg["at"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        self.assertLess(abs(at - time.time()), 120)

    def test_a_virtual_clock_and_seeded_ids(self):
        self.virtual_clock()
        self.seeded_ids("s")
        self.ok("report", "--from", "dev", "one", cwd=self.root)
        self.ok("report", "--from", "dev", "two", cwd=self.root)
        first, second = mailbox(self)
        self.assertEqual((first["at"], second["at"]), ("2026-01-02T03:04:05Z",) * 2)
        # Ids come in the order they are taken, across processes.
        ids = [self.seeded_id("s", n, nb) for n, nb in ((1, 16), (2, 4), (3, 16), (4, 4))]
        self.assertEqual((first["src"], first["id"]), ("send:" + ids[0], ids[1]))
        self.assertEqual((second["src"], second["id"]), ("send:" + ids[2], ids[3]))

    def test_a_sleep_advances_the_clock(self):
        # update --reload-now waits 2 s before it reloads: on the virtual clock.
        # That it doesn't also really wait is NapInProcessTest's: timed here,
        # a loaded machine's start-up time can pass for a 2 s wait.
        self.virtual_clock()
        self.ok("update", "--reload-now", cwd=self.root)
        self.assertEqual(self.clock()["wall"], 1767323045.0 + 2)

    def test_a_stepping_clock(self):
        self.virtual_clock(step=1.0)
        self.ok("report", "--from", "dev", "one", cwd=self.root)
        self.assertGreater(self.clock()["wall"], 1767323045.0)


class NapInProcessTest(unittest.TestCase):
    """nap() on the virtual clock advances it without waiting. It is timed in
    this process, so no process start-up is in the time: 30 s of naps against
    a 5 s bound is generous on a loaded machine and still catches a real
    sleep."""

    def test_a_long_nap_returns_at_once(self):
        import importlib.machinery
        import importlib.util
        import tempfile
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        loader = importlib.machinery.SourceFileLoader(
            "rex_crew_nap", os.path.join(root, "bin", "rex-crew"))
        rc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(rc)
        with tempfile.TemporaryDirectory() as tmp:
            clock = os.path.join(tmp, "clock.json")
            with open(clock, "w") as f:
                json.dump({"wall": 1767323045.0, "mono": 1000.0}, f)
            rc.TEST_CLOCK = clock
            start = time.monotonic()
            for _ in range(3):
                rc.nap(10)
            self.assertLess(time.monotonic() - start, 5)
            self.assertEqual((rc.wall(), rc.mono()), (1767323045.0 + 30, 1000.0 + 30))


class HookCoverageTest(CliCase):
    """Every clock read, sleep, random id and detached process in bin/rex-crew
    goes through the hooks (nothing to run: it reads the source)."""

    RAW = re.compile(
        r"\btime\.(time|monotonic|sleep|perf_counter|process_time|time_ns|monotonic_ns)\b"
        r"|\bsecrets\.|\bdatetime\.(datetime\.)?(now|utcnow|today)\b"
        r"|\bdatetime\.date\.today\b|\bfrom\s+(time|datetime|secrets|random|uuid)\s+import\b"
        r"|\bos\.urandom\b|\bimport\s+(random|uuid)\b|\b(random|uuid)\."
        r"|\bsubprocess\.Popen\b|\bos\.(fork|spawn\w*|posix_spawn\w*)\b")

    def code_lines(self, source):
        """The source line by line with comments removed (a # inside a string stays)."""
        lines = source.splitlines()
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                row, col = tok.start
                lines[row - 1] = lines[row - 1][:col]
        return lines

    def raw_calls(self, source, skip=None):
        lines = self.code_lines(source)
        return [(i + 1, l.strip()) for i, l in enumerate(lines)
                if not (skip and skip[0] <= i < skip[1]) and self.RAW.search(l)]

    def test_no_raw_calls_outside_the_hooks(self):
        if not python_runnable(source_build()):
            self.skipTest("not the Python script")
        with open(source_build()) as f:
            source = f.read()
        lines = source.splitlines()
        start = lines.index("# Clock, sleep and random ids")
        end = next(i for i in range(start, len(lines)) if lines[i].startswith("def now_iso("))
        self.assertEqual(self.raw_calls(source, (start, end)), [])

    def test_the_scan_itself(self):
        source = ('x = time.perf_counter()\n'
                  'y = "#" + str(os.urandom(4))\n'
                  '# time.sleep(1) in a comment\n'
                  'from time import monotonic\n'
                  'z = datetime.datetime.utcnow()\n'
                  'ok = wall()  # time.time()\n')
        self.assertEqual([n for n, _ in self.raw_calls(source)], [1, 2, 4, 5])


if __name__ == "__main__":
    unittest.main()
