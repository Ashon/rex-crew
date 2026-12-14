#!/usr/bin/env python3
"""Run the test suite in parallel: each test class in a process of its own,
N at a time, with one summary at the end. The same tests as
`python3 -m unittest discover -s tests`, in a fraction of the time.

    python3 tests/run.py                 # every test, one worker per CPU
    python3 tests/run.py -j 4 cli        # 4 workers; only ids containing "cli"
    REX_CREW_TEST_BIN=... python3 tests/run.py cli     # the CLI suite against a build
    python3 tests/run.py --native "version" cli       # those commands natively (cli/native.py)

The environment is passed on as it is (REX_CREW_TEST_BIN, REX_CREW_HOSTS, a
decoy HOME). Every test makes its own temp folders, so classes never share
files. Exit status: 0 when every class passed.

One full run at a time on this machine: a second run.py or parity.py waits
for the first (tests/runlock.py; REX_CREW_TEST_LOCK=off runs without the
lock). A run given test ids (or parity -k) queues separately, so a targeted
run never waits behind a full suite: at most one of each runs at once.

    python3 tests/run.py --durations 20    # also the 20 slowest tests
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from runlock import machine_lock  # noqa: E402

# Workers: one per CPU. Alone on an idle 8-core Mac, a full python3 run
# (1217 tests) took 348 s at -j 2, 250 at 3, 220 at 4, 187 at 6 and 166 at 8:
# more is faster. What overloads the machine is several runs at once, which
# the lock below prevents.
DEFAULT_JOBS = os.cpu_count() or 4


def classes(filters):
    """Test ids grouped by class: [("module.Class", [ids...])], biggest first."""
    sys.path.insert(0, HERE)
    suite = unittest.defaultTestLoader.discover(HERE, top_level_dir=HERE)
    groups = {}

    def walk(s):
        for t in s:
            if isinstance(t, unittest.TestSuite):
                walk(t)
            else:
                tid = t.id()
                if filters and not any(f in tid for f in filters):
                    continue
                if tid.startswith("unittest.loader."):  # a module that didn't import
                    groups.setdefault(tid, []).append(tid)
                    continue
                groups.setdefault(tid.rsplit(".", 1)[0], []).append(tid)
    walk(suite)
    return sorted(groups.items(), key=lambda kv: -len(kv[1]))


SUMMARY = re.compile(r"^Ran (\d+) tests? in")
COUNTS = re.compile(r"(failures|errors|skipped|expected failures|unexpected successes)=(\d+)")


def run_class(name, ids, python, whole):
    """whole: run the class (no filter); else only its matching ids. The
    class runs as `python -m unittest` would, through timedunit.py, which
    also times each test."""
    t0 = time.monotonic()
    names = [ids[0].split(".")[-1]] if name.startswith("unittest.loader.") else \
        ([name] if whole else ids)
    fd, times = tempfile.mkstemp(prefix="rex-crew-durations-", suffix=".json")
    os.close(fd)
    try:
        p = subprocess.run([python, os.path.join(HERE, "timedunit.py")] + names, cwd=HERE,
                           capture_output=True, text=True,
                           env=dict(os.environ, REX_CREW_TEST_DURATIONS=times))
        try:
            with open(times) as f:
                durations = [(tid if tid != "(outside tests)" else name + " (outside tests)", s)
                             for tid, s in json.load(f)]
        except (OSError, ValueError):
            durations = []
    finally:
        os.remove(times)
    out = p.stderr + p.stdout
    ran = 0
    counts = {}
    for line in out.splitlines():
        m = SUMMARY.match(line)
        if m:
            ran = int(m.group(1))
        if line.startswith(("OK", "FAILED")):
            counts = {k: int(v) for k, v in COUNTS.findall(line)}
    return {"name": name, "code": p.returncode, "ran": ran, "counts": counts, "out": out,
            "time": time.monotonic() - t0, "durations": durations}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("filters", nargs="*", help="only test ids containing one of these")
    ap.add_argument("-j", type=int, default=DEFAULT_JOBS,
                    help="workers (default: %(default)s)")
    ap.add_argument("--python", default=sys.executable, help="the Python to run tests with")
    ap.add_argument("-v", action="store_true", help="print every class as it finishes")
    ap.add_argument("--durations", type=int, default=0, metavar="N",
                    help="also print the N slowest tests (and the time outside tests)")
    ap.add_argument("--native", metavar="COMMANDS",
                    help="run these commands (space-separated) on the native build: sets "
                    "REX_CREW_TEST_NATIVE (see cli/native.py)")
    ap.add_argument("--slow", action="store_true",
                    help="also the exhaustive sweeps (REX_CREW_TEST_SLOW=1): every command "
                    "per malformed file, every width per help text; the daily run on main")
    args = ap.parse_args(argv)
    if args.slow:
        os.environ["REX_CREW_TEST_SLOW"] = "1"  # the workers inherit it
    if args.native:
        os.environ["REX_CREW_TEST_NATIVE"] = args.native  # the workers inherit it
    groups = classes(args.filters)
    if not groups:
        print("run: no test matches", file=sys.stderr)
        return 1
    words = argv if argv is not None else sys.argv[1:]
    with machine_lock("run.py %s(-j %d)" % ("".join(w + " " for w in words), args.j),
                      targeted=bool(args.filters)):
        return run_groups(groups, args)


def run_groups(groups, args):
    t0 = time.monotonic()
    results = []
    with ThreadPoolExecutor(max_workers=args.j) as pool:
        futures = [pool.submit(run_class, name, ids, args.python, not args.filters)
                   for name, ids in groups]
        for f in futures:
            r = f.result()
            results.append(r)
            if args.v or r["code"]:
                print("%s %s (%d, %.1fs)" % ("ok  " if not r["code"] else "FAIL", r["name"],
                                             r["ran"], r["time"]), flush=True)
    total = sum(r["ran"] for r in results)
    sums = {}
    for r in results:
        for k, v in r["counts"].items():
            sums[k] = sums.get(k, 0) + v
    bad = [r for r in results if r["code"]]
    for r in bad:
        print("\n" + "=" * 70 + "\n" + r["name"] + "\n" + r["out"].rstrip())
    if args.durations > 0:
        slow = sorted((d for r in results for d in r["durations"]), key=lambda d: -d[1])
        print("\nSlowest %d:" % min(args.durations, len(slow)))
        for tid, s in slow[:args.durations]:
            print("%7.2fs  %s" % (s, tid))
    extra = ", ".join("%s=%d" % kv for kv in sorted(sums.items()))
    print("\nRan %d tests in %d classes in %.1fs (%d workers)" % (
        total, len(results), time.monotonic() - t0, args.j))
    print("%s%s" % ("FAILED" if bad else "OK", " (%s)" % extra if extra else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
