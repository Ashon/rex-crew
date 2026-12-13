#!/usr/bin/env python3
"""E2E: the third entry path of the native dispatch (rust-port.md 6.1), the
Lua. A copy of the build whose REX_CREW_PORTED names `update` sits in a temp
keg beside a stand-in libexec/rex-crew-native; rex_crew.lua is loaded from
it on a throwaway Rex server, first as install-rex writes it (python = ...,
so Rex runs `python3 bin/rex-crew`, and main() dispatches), then with no
python (Rex runs the file, and the sh prelude dispatches). crew_update must
reach the stand-in; crew_overview (not listed) must stay in Python.
tests/cli/test_dispatch.py covers the command and `python3 FILE` paths.
Run with no REX_* set: python3 tests/e2e/e2e_dispatch.py [--keep]"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from throwaway import BIN, LUA_DIR, Throwaway  # noqa: E402

NATIVE = """#!/bin/sh
printf '%%s\\n' "$*" >> %s
printf '{"native": true}\\n'
"""


def make_keg(t):
    """A keg in t.dir: bin/rex-crew with `update` listed, and the stand-in."""
    keg = os.path.join(t.dir, "keg")
    os.makedirs(os.path.join(keg, "bin"))
    os.makedirs(os.path.join(keg, "libexec"))
    with open(BIN) as f:
        source, n = re.subn(r'^REX_CREW_PORTED="[^"]*"$', 'REX_CREW_PORTED="update"', f.read(),
                            flags=re.M)
    assert n == 1, "the build has one REX_CREW_PORTED line"
    cli = os.path.join(keg, "bin", "rex-crew")
    with open(cli, "w") as f:
        f.write(source)
    os.chmod(cli, 0o755)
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
        p = t.R("do", "crew_overview", "--origin", "api", "--json", timeout=60)
        rows = json.loads(json.loads(p.stdout or "{}").get("overview") or "null") \
            if p.returncode == 0 else None
        t.check("%s: crew_overview stayed in Python" % label, rows == [], (p.stdout, p.stderr))
        t.check("%s: and never touched the native side" % label,
                open(log).read() == got if os.path.exists(log) else not got)
    return t.finish()


if __name__ == "__main__":
    sys.exit(run("python", True) | run("file", False))
