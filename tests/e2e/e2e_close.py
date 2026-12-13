#!/usr/bin/env python3
"""E2E: `close` on a throwaway Rex server with rex_crew.lua loaded. A busy
crew is refused (one line per reason); a quiet one closes, its relay stops
and its sessions stay, and `open` resumes them; --idle closes only the quiet
projects; the crew_close action answers other hosts; and a close run from
the project's own tab closes that tab last, after writing its output.
Run with no REX_* set: python3 tests/e2e/e2e_close.py [--keep]"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from throwaway import AGENT, BIN, LUA_DIR, Throwaway  # noqa: E402

lua = ('package.path = "%s/?.lua;" .. package.path\nrequire("rex_crew").setup{ python = "%s", '
       'cli = "%s", rex_bin = "%%s", key = false, hosts = false }\n' % (LUA_DIR, sys.executable, BIN))
t = Throwaway("close")
t.init_lua_text = lua % t.rex


def make_crew(name, members):
    root = os.path.join(t.dir, name)
    os.makedirs(root)
    run = [sys.executable, AGENT, t.dir, "%s-{name}" % name, "{session}"]
    fake = {"start": run, "resume": run, "prompt": "none", "session": "assigned",
            "session_prefix": "ses_e2e", "reports_state": True}
    t.write_crew(name, {"root": root, "agents": {"fake": fake}, "leader": {"agent": "fake"},
                        "crew": [{"name": m, "agent": "shell" if m == "term" else "fake"}
                                 for m in members]})
    for m in ["leader"] + members:
        t.set_state("%s-%s" % (name, m), "idle")
    return root


def relay_pid(project):
    found = t.relay_pids(project)
    return max(found) if found else None


with t:
    make_crew("cz", ["dev", "rev", "term"])
    p = t.crew("open", "cz", "--no-focus")
    t.check("open cz", p.returncode == 0, p.stdout + p.stderr)
    agents = ("leader", "dev", "rev")
    t.check("agents started", t.wait_for(lambda: all(t.argv("cz-" + n) for n in agents), 20),
            {n: t.argv("cz-" + n) for n in agents})
    sessions = {n: t.argv("cz-" + n)[0][0] for n in agents}
    t.check("each agent has an assigned session",
            all(s.startswith("ses_e2e") for s in sessions.values()), sessions)
    t.check("its relay runs", t.wait_for(lambda: t.alive(relay_pid("cz")), 10))
    wid = t.state("cz")["window_id"]
    time.sleep(1.5)

    # Busy: refused, one line per reason.
    t.set_state("cz-dev", "working")
    time.sleep(1)
    p = t.crew("close", "cz")
    t.check("busy: refused with exit 1", p.returncode == 1, p.stdout + p.stderr)
    t.check("busy: names dev", "  dev: working" in p.stderr.splitlines(), p.stderr)
    t.check("busy: tab still open", wid in t.windows())
    p = t.crew("close", "--dry-run", "cz")
    t.check("dry run while busy: refused too, nothing closed",
            p.returncode == 1 and wid in t.windows(), p.stdout + p.stderr)

    # Quiet: closes, the relay stops, sessions stay.
    t.set_state("cz-dev", "idle")
    time.sleep(1)
    rpid = relay_pid("cz")
    p = t.crew("close", "cz")
    t.check("quiet: closed", p.returncode == 0 and p.stdout.startswith("closed cz;"),
            p.stdout + p.stderr)
    t.check("quiet: the window is gone", wid not in t.windows(), t.windows())
    t.check("quiet: the relay stopped", t.wait_for(lambda: not t.alive(rpid), 3), rpid)
    t.check("relay log says why", "stopping: `rex-crew close` asked" in
            open(os.path.join(t.home, "projects", "cz.relay.log")).read())
    s = t.state("cz")
    t.check("sessions kept in the state", s["leader"].get("session") == sessions["leader"] and
            all(s["crew"][n].get("session") == sessions[n] for n in ("dev", "rev")), s)
    ov = json.loads(t.crew("overview", "--json").stdout)
    t.check("overview: closed", [(r["name"], r["text"]) for r in ov] == [("cz", "closed")], ov)

    # Reopen: the same sessions resume.
    p = t.crew("open", "cz", "--no-focus")
    t.check("reopen", p.returncode == 0, p.stdout + p.stderr)
    t.check("reopen: every agent resumed its session",
            t.wait_for(lambda: all(len(t.argv("cz-" + n)) == 2 for n in sessions), 20)
            and all(t.argv("cz-" + n)[1][0] == sessions[n] for n in sessions),
            {n: t.argv("cz-" + n) for n in sessions})
    t.check("reopen: the relay runs again",
            t.wait_for(lambda: t.alive(relay_pid("cz")) and relay_pid("cz") != rpid, 10))
    time.sleep(1.5)

    # --idle with a second, busy project.
    make_crew("wb", ["api"])
    p = t.crew("open", "wb", "--no-focus")
    t.check("open wb", p.returncode == 0, p.stdout + p.stderr)
    t.wait_for(lambda: t.argv("wb-api"), 20)
    time.sleep(1.5)
    t.set_state("wb-api", "working")
    time.sleep(1)
    p = t.crew("close", "--idle", "--dry-run")
    t.check("idle dry run", p.stdout.splitlines() == ["would close cz", "skipped wb: api: working"],
            p.stdout + p.stderr)
    p = t.crew("close", "--idle")
    lines = p.stdout.splitlines()
    t.check("idle: closes cz, skips wb", p.returncode == 0 and lines[0].startswith("closed cz;")
            and lines[1] == "skipped wb: api: working", p.stdout + p.stderr)
    t.check("idle: wb's tab still open", t.state("wb")["window_id"] in t.windows())

    # The Lua action other hosts call.
    t.set_state("wb-api", "idle")
    time.sleep(1)
    p = t.R("do", "crew_close", "--origin", "api", "--json", "--args", '{"dry_run": true}')
    res = json.loads(json.loads(p.stdout or "{}").get("result") or "null") if p.returncode == 0 else None
    t.check("crew_close action: dry run JSON", res == {"dry_run": True, "projects": [
        {"name": "wb", "status": "would close", "reasons": []}]}, (p.stdout, p.stderr, res))

    # Run from a shell pane of cz: the other tab first, its own tab last.
    t.crew("open", "cz", "--no-focus")
    t.wait_for(lambda: all(len(t.argv("cz-" + n)) == 3 for n in sessions), 20)
    time.sleep(1.5)
    wb_wid = t.state("wb")["window_id"]
    s = t.state("cz")
    term, cz_wid = s["crew"]["term"]["block_id"], s["window_id"]
    out = os.path.join(t.dir, "own.out")
    t.type_into(term, "%s > %s 2>&1; echo done >> %s"
                % (t.pane_command("close", "--idle", "cz", "wb"), out, out))
    t.check("own tab: both tabs closed",
            t.wait_for(lambda: not ({cz_wid, wb_wid} & t.windows()), 20),
            (t.windows(), open(out).read() if os.path.exists(out) else "no output"))
    text = open(out).read() if os.path.exists(out) else ""
    t.check("own tab: output written before the pane went, own project last",
            re.match(r"closed wb; .*\nclosed cz; ", text), text)
    t.check("own tab: closed before the shell got to `echo done`", "done" not in text, text)
sys.exit(t.finish())
