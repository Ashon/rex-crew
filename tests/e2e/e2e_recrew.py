#!/usr/bin/env python3
"""E2E: `recrew` on a throwaway Rex server with stand-in agents. A plan adds,
removes and changes members: idle ones restart at once (sessions resumed),
working ones are left pending until --apply-pending or the relay, a role-only
change is told in one message, and an agent can become a plain shell.
Run with no REX_* set: python3 tests/e2e/e2e_recrew.py [--keep]"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from throwaway import Throwaway  # noqa: E402

t = Throwaway("recrew")
t.env["REX_CREW_NO_RELAY"] = "1"  # the relay runs only when the test says
with t:
    root = os.path.join(t.dir, "proj")
    os.makedirs(os.path.join(root, "sub"))
    fake = t.agent_preset(effort_args=["--effort", "{effort}"], efforts=["low", "medium", "high"],
                          model_args=["--model", "{model}"])
    for n, st in (("leader", "idle"), ("idle1", "idle"), ("busy1", "working"),
                  ("busy2", "working"), ("roleonly", "idle"), ("gone", "idle"),
                  ("newbie", "idle")):
        t.set_state(n, st)
    cfgdir = t.write_crew("rce", {
        "project": "rce", "root": root, "agents": {"fake": fake}, "leader": {"agent": "fake"},
        "notes": "kept",
        "crew": [{"name": "idle1", "agent": "fake", "role": "one", "effort": "low"},
                 {"name": "busy1", "agent": "fake", "role": "two", "effort": "low"},
                 {"name": "busy2", "agent": "fake", "role": "three"},
                 {"name": "roleonly", "agent": "fake", "role": "role A"},
                 {"name": "gone", "agent": "fake", "role": "leaving"}]})
    crew_json = os.path.join(cfgdir, "crew.json")

    def crew(*a, **kw):
        return t.crew("-p", "rce", *a, **kw)

    p = crew("open", "rce", "--no-focus")
    t.check("crew opened", p.returncode == 0, p.stdout + p.stderr)
    members = ("idle1", "busy1", "busy2", "roleonly", "gone")
    t.check("all agents started", t.wait_for(lambda: all(t.argv(n) for n in members), 20),
            {n: t.argv(n) for n in members})
    time.sleep(1.5)
    gone_block = t.state("rce")["crew"]["gone"]["block_id"]
    plan = {"crew": [{"name": "idle1", "effort": "high"},
                     {"name": "busy1", "model": "m1"},
                     {"name": "busy2", "effort": "medium"},
                     {"name": "roleonly", "role": "role B"},
                     {"name": "newbie", "agent": "fake", "role": "new one", "effort": "medium"}]}
    planfile = os.path.join(t.dir, "plan.json")
    with open(planfile, "w") as f:
        json.dump(plan, f)
    before = open(crew_json).read()
    p = crew("recrew", "--plan", planfile, "--dry-run")
    out = p.stdout
    t.check("dry run: changes nothing", p.returncode == 0 and open(crew_json).read() == before,
            p.stderr)
    t.check("dry run: + newbie", re.search(r"\+ newbie\s+fake\s+effort medium \(member\)", out), out)
    t.check("dry run: - gone", re.search(
        r"- gone\s+removed; its pane closes with --close when idle \(now idle\)", out), out)
    t.check("dry run: idle1 restarts now", re.search(
        r"~ idle1\s+effort low -> high; restart now, session resumed", out), out)
    t.check("dry run: busy1 pending", re.search(
        r"~ busy1\s+model - -> m1; restart pending \(now working\)", out), out)
    t.check("dry run: roleonly told", re.search(
        r"r roleonly\s+role: role A -> role B; told in one message", out), out)

    p = crew("recrew", "--plan", "-", "--close", stdin=json.dumps(plan))
    cfgnow = json.load(open(crew_json))
    t.check("applied: crew.json written, unknown key kept",
            [m["name"] for m in cfgnow["crew"]] == ["idle1", "busy1", "busy2", "roleonly", "newbie"]
            and cfgnow["notes"] == "kept", cfgnow)
    t.check("idle1 restarted with effort high",
            t.wait_for(lambda: len(t.argv("idle1")) == 2, 15)
            and t.argv("idle1")[1] == ["--effort", "high"], t.argv("idle1"))
    t.check("busy1/busy2 left alone, pending",
            len(t.argv("busy1")) == 1 and len(t.argv("busy2")) == 1
            and "restart pending: busy1 (now working)" in p.stdout
            and "restart pending: busy2 (now working)" in p.stdout, p.stdout)
    t.check("roleonly not restarted, told once", len(t.argv("roleonly")) == 1 and t.wait_for(
        lambda: t.got("roleonly").count("Your role in the crew changed") == 1, 10), t.got("roleonly"))
    t.check("roleonly's message names the new role", "role B" in t.got("roleonly"), t.got("roleonly"))
    t.check("newbie opened and started",
            t.wait_for(lambda: t.argv("newbie") == [["--effort", "medium"]], 15), t.argv("newbie"))
    t.check("gone's pane closed", gone_block not in t.R("block", "ls", "--json").stdout
            and "closed gone's pane" in p.stdout, p.stdout)
    st = crew("status").stdout
    t.check("status shows pending and effort",
            "restart pending" in st and re.search(r"idle1\s.*high", st), st)

    # busy1 goes idle: --apply-pending.
    t.set_state("busy1", "idle")
    time.sleep(1)
    p = crew("recrew", "--apply-pending")
    t.check("apply-pending restarted busy1 with model m1", "restarted busy1" in p.stdout
            and t.wait_for(lambda: len(t.argv("busy1")) == 2, 10)
            and t.argv("busy1")[1] == ["--effort", "low", "--model", "m1"], t.argv("busy1"))
    t.check("busy2 still pending (still working)",
            "still pending: restart busy2 (now working)" in p.stdout, p.stdout)
    # busy2 goes idle: the relay does it.
    t.set_state("busy2", "idle")
    time.sleep(1)
    p = crew("relay", "--once")
    t.check("the relay restarted busy2", t.wait_for(lambda: len(t.argv("busy2")) == 2, 10)
            and t.argv("busy2")[1] == ["--effort", "medium"], (t.argv("busy2"), p.stdout, p.stderr))
    t.check("nothing pending any more", "recrew_pending" not in t.state("rce"))

    # busy1 becomes a plain shell pane while its agent works.
    t.set_state("busy1", "working")
    time.sleep(1)
    plan2 = {"crew": [{"name": "idle1"}, {"name": "busy1", "agent": "shell"}, {"name": "busy2"},
                      {"name": "roleonly"}, {"name": "newbie"}]}
    p = crew("recrew", "--plan", "-", "--dry-run", stdin=json.dumps(plan2))
    t.check("dry run: settings will be dropped", "its effort and model will be dropped" in p.stdout,
            p.stdout)
    t.check("dry run: busy1's agent stops once idle", re.search(
        r"~ busy1\s+agent fake -> shell.*its agent stops once idle \(now working\), then it stays "
        r"a plain shell", p.stdout), p.stdout)
    typed_before = t.got("busy1")
    p = crew("recrew", "--plan", "-", stdin=json.dumps(plan2))
    t.check("apply: busy1 pending, as the dry run said",
            "agent stop pending: busy1 (now working)" in p.stdout, p.stdout)
    st = crew("status").stdout
    t.check("status: [agent stop pending: re-crew]",
            re.search(r"busy1\s.*\[agent stop pending: re-crew\]", st), st)
    p2 = crew("recrew", "--apply-pending")
    t.check("apply-pending while busy: still pending",
            "still pending: agent stop busy1 (now working)" in p2.stdout, p2.stdout)
    t.set_state("busy1", "idle")
    time.sleep(1)
    p = crew("recrew", "--apply-pending")
    t.check("apply-pending stopped busy1's agent", "stopped the old agent of busy1" in p.stdout,
            p.stdout)
    t.check("busy1 not restarted, nothing typed",
            len(t.argv("busy1")) == 2 and t.got("busy1") == typed_before,
            (t.argv("busy1"), t.got("busy1")))
    st = crew("status").stdout
    t.check("status: busy1 is a shell pane, effort/model -",
            re.search(r"busy1\s+shell\s+open\s+shell\s+-\s+-", st), st)
    t.check("nothing pending after the stop", "recrew_pending" not in t.state("rce"))
sys.exit(t.finish())
