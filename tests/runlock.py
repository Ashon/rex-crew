"""One test run on this machine at a time: tests/run.py and tests/parity.py
take this lock (flock on a file in the temp folder, which every session of
one user shares) for their whole run, and a second run waits for it.
Several suites at once oversubscribe the CPUs (each black-box test starts
several processes), and every one of them gets slower than in turn.

    REX_CREW_TEST_LOCK=PATH   another lock file (a separate queue)
    REX_CREW_TEST_LOCK=off    no lock (the run doesn't wait, nor make others wait)

A targeted run (run.py given test ids, parity.py -k) takes a lock of its
own (PATH.targeted): it never waits behind a full suite, only behind
another targeted run. So at most one full and one targeted run at once.

A run started under one that holds the lock (its children inherit
REX_CREW_TEST_LOCK_HELD) doesn't take it again: it would wait for itself.
"""

import contextlib
import fcntl
import os
import sys
import tempfile
import time

HELD = "REX_CREW_TEST_LOCK_HELD"


def lock_path(targeted=False):
    path = os.environ.get("REX_CREW_TEST_LOCK")
    if path == "off":
        return None
    path = path or os.path.join(tempfile.gettempdir(), "rex-crew-tests.lock")
    return path + ".targeted" if targeted else path


@contextlib.contextmanager
def machine_lock(what, targeted=False):
    """Hold the machine's test lock while the block runs; what (say
    "run.py -j 3 cli") is shown to the runs that wait for it. targeted:
    the queue of runs given test ids."""
    path = lock_path(targeted)
    if path is None or os.environ.get(HELD):
        yield
        return
    try:
        f = open(path, "a+")
    except OSError as e:  # a sandbox without the temp folder: run unlocked
        print("%s: no test lock (%s: %s); running anyway" % (what, path, e.strerror),
              file=sys.stderr)
        yield
        return
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.seek(0)
            holder = f.read().strip() or "another run"
            print("%s: waiting for %s (%s)" % (what, holder, path), file=sys.stderr, flush=True)
            t0 = time.monotonic()
            fcntl.flock(f, fcntl.LOCK_EX)
            print("%s: waited %.0fs" % (what, time.monotonic() - t0), file=sys.stderr, flush=True)
        f.seek(0)
        f.truncate()
        f.write("pid %d in %s since %s: %s\n" % (
            os.getpid(), os.getcwd(), time.strftime("%H:%M:%S"), what))
        f.flush()
        os.environ[HELD] = "1"
        try:
            yield
        finally:
            del os.environ[HELD]
            f.seek(0)
            f.truncate()
