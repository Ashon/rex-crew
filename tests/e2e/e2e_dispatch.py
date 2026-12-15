#!/usr/bin/env python3
"""E2E: the third entry path of the native dispatch (rust-port.md 6.1), the
Lua. A copy of the stub sits in a temp keg beside a stand-in
libexec/rex-crew-native; rex_crew.lua is loaded from it on a throwaway Rex
server, first as an older install-rex wrote it (python = ..., so Rex runs
`python3 bin/rex-crew`, and the stub's Python part execs the native build),
then with no python (Rex runs the file, and the sh part does). crew_update
and crew_overview must both reach the stand-in, with the Lua's argv.
tests/cli/test_dispatch.py covers the command and `python3 FILE` paths.
Run with no REX_* set: python3 tests/e2e/e2e_dispatch.py [--keep]"""

import json
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from throwaway import BIN, LUA_DIR, Throwaway  # noqa: E402

NATIVE = """#!/bin/sh
printf '%%s\\n' "$*" >> %s
printf '{"native": true}\\n'
"""


def make_keg(t):
    """A keg in t.dir: bin/rex-crew and the stand-in."""
    keg = os.path.join(t.dir, "keg")
    os.makedirs(os.path.join(keg, "bin"))
    os.makedirs(os.path.join(keg, "libexec"))
    cli = os.path.join(keg, "bin", "rex-crew")
    shutil.copy2(BIN, cli)
    log = os.path.join(t.dir, "native.log")
    native = os.path.join(keg, "libexec", "rex-crew-native")
    with open(native, "w") as f:
        f.write(NATIVE % log)
    os.chmod(native, 0o755)
    return cli, log


def run(label, python):
    t = Throwaway("dispatch-" + label)
    cli, log = make_keg(t)
    setup = 'cli = "%s", rex_bin = "%%s", key = false, hosts = false' % cli
    if python:
        setup = 'python = "%s", ' % sys.executable + setup
    t.init_lua_text = ('package.path = "%s/?.lua;" .. package.path\n'
                       'require("rex_crew").setup{ %s }\n' % (LUA_DIR, setup)) % t.rex
    with t:
        p = t.R("do", "crew_update", "--origin", "api", "--json", "--args", '{"check": true}',
                timeout=60)
        res = json.loads(p.stdout or "{}").get("result") if p.returncode == 0 else None
        t.check("%s: crew_update reached the native side" % label,
                res is not None and json.loads(res) == {"native": True}, (p.stdout, p.stderr))
        got = open(log).read() if os.path.exists(log) else ""
        t.check("%s: with the Lua's argv" % label,
                got == "update --json --reload-later --check\n", got)
        t.R("do", "crew_overview", "--origin", "api", "--json", timeout=60)
        lines = open(log).read().splitlines() if os.path.exists(log) else []
        t.check("%s: crew_overview reached the native side too" % label,
                len(lines) == 2 and lines[1].startswith("overview"), lines)
    return t.finish()


if __name__ == "__main__":
    sys.exit(run("python", True) | run("file", False))
