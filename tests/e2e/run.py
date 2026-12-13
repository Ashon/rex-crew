#!/usr/bin/env python3
"""Run the E2E scripts (tests/e2e/e2e_*.py) one after another, before a
release; not in CI. Each starts its own throwaway Rex server with every REX_*
variable removed, checks with `rex whoami` that it reaches that server and
nothing else, and stops it and any relay it started when done (see
throwaway.py). They need the rex CLI and take a few minutes.

    python3 tests/e2e/run.py               # all of them
    python3 tests/e2e/run.py mail close    # names containing "mail" or "close"
    REX_CREW_TEST_BIN=... python3 tests/e2e/run.py

Exit status: 0 when every script passed.
"""

import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv):
    names = sorted(n for n in os.listdir(HERE) if n.startswith("e2e_") and n.endswith(".py"))
    wanted = [a for a in argv if not a.startswith("-")]
    if wanted:
        names = [n for n in names if any(w in n for w in wanted)]
    if not names:
        print("e2e: nothing matches", file=sys.stderr)
        return 1
    env = {k: v for k, v in os.environ.items() if not k.startswith("REX_") or k == "REX_CREW_TEST_BIN"}
    failed = []
    for n in names:
        t0 = time.monotonic()
        print("=== %s" % n, flush=True)
        code = subprocess.call([sys.executable, os.path.join(HERE, n)]
                               + [a for a in argv if a.startswith("-")], env=env)
        print("=== %s: %s (%.0fs)\n" % (n, "ok" if code == 0 else "FAILED", time.monotonic() - t0),
              flush=True)
        if code:
            failed.append(n)
    print("e2e: %d of %d passed%s" % (len(names) - len(failed), len(names),
                                      "; failed: " + ", ".join(failed) if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
