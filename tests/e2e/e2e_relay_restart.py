#!/usr/bin/env python3
"""E2E: a relay restarts on new code through the stub (rust-port.md 6.1,
phase 0c). The relay runs from a temp copy of the package (the stub, its
libexec/ and rex/), whose stub this script then changes. CodeWatch must
smoke-test the new stub as a command, then re-exec it as a command (no
REX_CREW_PYTHON any more, since 0.6.x): the same pid, logging "started for" again, the
stub's sh part in between, and the copy's native build running it.
Run with no REX_* set: python3 tests/e2e/e2e_relay_restart.py [--keep]"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.abspath(os.environ.get("REX_CREW_TEST_BIN")
                         or os.path.join(HERE, "..", "..", "bin", "rex-crew"))
keg = tempfile.mkdtemp(prefix="rex-crew-e2e-restart-keg-")
COPY = os.path.join(keg, "bin", "rex-crew")
NATIVE = os.path.join(keg, "libexec", "rex-crew-native")
os.makedirs(os.path.dirname(COPY))
shutil.copyfile(SOURCE, COPY)
os.chmod(COPY, 0o755)
shutil.copytree(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(SOURCE))),
                             "libexec"), os.path.dirname(NATIVE))
os.environ["REX_CREW_TEST_BIN"] = COPY  # throwaway's BIN: the copy

sys.path.insert(0, HERE)
from throwaway import AGENT, Throwaway  # noqa: E402

t = Throwaway("restart")


def make_crew(name, members):
    root = os.path.join(t.dir, name)
    os.makedirs(root)
    run = [sys.executable, AGENT, t.dir, "%s-{name}" % name, "{session}"]
    fake = {"start": run, "resume": run, "prompt": "none", "session": "assigned",
            "session_prefix": "ses_e2e", "reports_state": True}
    t.write_crew(name, {"root": root, "agents": {"fake": fake}, "leader": {"agent": "fake"},
                        "crew": [{"name": m, "agent": "fake"} for m in members]})
    for m in ["leader"] + members:
        t.set_state("%s-%s" % (name, m), "idle")
    return root


def relay_log():
    path = os.path.join(t.home, "projects", "rs.relay.log")
    return open(path).read() if os.path.exists(path) else ""


def ps(*args):
    return subprocess.run(["ps"] + list(args), capture_output=True, text=True).stdout


def runs_native(cmd):
    """The relay's command line: the copy's native build (by the stub's
    bin/../libexec path), running relay."""
    return os.path.realpath(cmd.split(" ", 1)[0]) == os.path.realpath(NATIVE) and " relay" in cmd


try:
    with t:
        make_crew("rs", ["dev"])
        p = t.crew("open", "rs", "--no-focus")
        t.check("open rs", p.returncode == 0, p.stdout + p.stderr)
        t.check("relay started", t.wait_for(lambda: t.relay_pids("rs"), 15), relay_log())
        pid = max(t.relay_pids("rs") or {0})
        cmd = ps("-o", "command=", "-p", str(pid))
        t.check("the relay runs the copy's native build",
                runs_native(cmd), cmd)
        env = ps("eww", "-o", "command=", "-p", str(pid))
        t.check("no REX_CREW_PYTHON (the Python is gone)", "REX_CREW_PYTHON=" not in env,
                env[-400:])

        time.sleep(1)
        with open(COPY, "a") as f:
            f.write("\n# changed by e2e_relay_restart\n")
        restarted = t.wait_for(lambda: len(re.findall(r"relay %d: started" % pid,
                                                      relay_log())) >= 2, 30)
        log = relay_log()
        t.check("the relay restarted on the new code", restarted
                and "rex-crew changed on disk; restarting the relay" in log, log[-1500:])
        t.check("the smoke test passed (nothing rejected)", "doesn't load" not in log,
                log[-1500:])
        t.check("same pid, still alive", t.alive(pid) and t.relay_pids("rs") == {pid},
                (t.relay_pids("rs"), log[-800:]))
        cmd = ps("-o", "command=", "-p", str(pid))
        t.check("and again", runs_native(cmd), cmd)
        # Delivery still works after the restart.
        p = t.crew("-p", "rs", "send", "--from", "leader", "dev", "after the restart")
        t.check("send after the restart", p.returncode == 0, p.stdout + p.stderr)
finally:
    if not t.keep:
        shutil.rmtree(keg, ignore_errors=True)
sys.exit(t.finish())
