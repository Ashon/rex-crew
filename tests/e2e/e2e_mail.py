#!/usr/bin/env python3
"""E2E: the leader's mailbox on a throwaway Rex server. 30 reports from three
concurrent senders while the leader works are filed 1..31 in order (after an
old pending report, migrated first); the relay types one notice when the
leader goes idle, none while it works or is blocked, and a new one only after
it read something; the status line and status count what is unread.
Run with no REX_* set: python3 tests/e2e/e2e_mail.py [--keep]"""

import json
import os
import shlex
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from throwaway import AGENT, Throwaway  # noqa: E402

t = Throwaway("mail")
with t:
    d = json.loads(t.R("new", "mail-e2e", "--json").stdout)
    lead = d["initial_windows"][0]["block_ids"][0]
    t.set_state("leader", "working")
    t.type_into(lead, " ".join(shlex.quote(a) for a in (sys.executable, AGENT, t.dir, "leader")))
    root = os.path.join(t.dir, "proj")
    os.makedirs(root)
    fake = t.agent_preset()
    t.write_crew("mailtest", {"project": "mailtest", "root": root, "agents": {"fake": fake},
                              "leader": {"agent": "fake"},
                              "crew": [{"name": "alpha", "agent": "fake", "role": "a"},
                                       {"name": "bob", "agent": "fake", "role": "b"}]})
    projects = os.path.join(t.home, "projects")
    os.makedirs(projects)
    with open(os.path.join(projects, "mailtest.json"), "w") as f:
        json.dump({"leader": {"block_id": lead}, "crew": {}}, f)
    # An older rex-crew left a report pending for the leader.
    with open(os.path.join(projects, "mailtest.log.jsonl"), "w") as f:
        f.write(json.dumps({"id": "old1", "at": "2026-12-01T00:00:00Z", "from": "bob",
                            "to": "leader", "text": "[from bob] left over from before",
                            "status": "pending"}) + "\n")
    time.sleep(1)

    def rc(*a, **kw):
        return t.crew("-p", "mailtest", *a, **kw)

    def got():
        return t.got("leader").splitlines()

    def set_state(st):
        t.set_state("leader", st)
        time.sleep(0.6)  # the stand-in reports it to Rex

    # 1. Many senders at once while the leader works; the first report starts
    # the project's relay, as in real use.
    script = ("import subprocess, sys\nfor i in range(10):\n"
              "    p = subprocess.run(%r + ['-p', 'mailtest', 'report', '--from', sys.argv[1],"
              " '%%s report %%d' %% (sys.argv[1], i)], capture_output=True, text=True)\n"
              "    assert p.returncode == 0 and 'delivered to leader (mailbox #' in p.stdout,"
              " p.stdout + p.stderr\n" % t.crew_argv())
    senders = [subprocess.Popen([sys.executable, "-c", script, who], env=t.env)
               for who in ("alpha", "bob", "alpha")]
    t.check("30 reports from 3 concurrent senders all went through",
            [p.wait(180) for p in senders] == [0, 0, 0])
    time.sleep(4)
    mail = json.loads(rc("mail", "all", "-n", "0", "--json").stdout)
    t.check("mailbox numbered 1..31 in order", [m["seq"] for m in mail] == list(range(1, 32)),
            [m["seq"] for m in mail])
    t.check("the old pending report was migrated first",
            mail[0]["from"] == "bob" and mail[0]["text"] == "left over from before"
            and mail[0]["via"] == "migrated", mail[0])
    alpha = [int(m["text"].split()[-1]) for m in mail if m["from"] == "alpha"]
    t.check("every alpha report is there once per sender",
            sorted(alpha) == sorted(list(range(10)) * 2), alpha)
    t.check("nothing typed into the busy leader", got() == [], got())
    # 2. The leader goes idle: one notice.
    set_state("idle")
    t.check("a notice reached the idle leader", t.wait_for(lambda: len(got()) >= 1, 15))
    time.sleep(7)
    g = got()
    t.check("exactly one notice", len(g) == 1 and g[0].startswith("[mail] 31 new from bob, alpha: run `")
            and g[0].endswith(" mail next`"), g)
    # 3. More mail while the notice is unseen: no repeat.
    rc("report", "--from", "alpha", "one more")
    time.sleep(7)
    t.check("no second notice while the first is unseen and nothing was read", len(got()) == 1, got())
    # 4. The leader reads two, then idles again.
    set_state("working")
    n1 = rc("mail", "next").stdout
    n2 = rc("mail", "next").stdout
    t.check("mail next #1", n1.startswith("[from bob] #1 ") and "left over from before" in n1
            and "31 more unread" in n1, n1)
    t.check("mail next #2 is the next one",
            n2.startswith("[from alpha] #2 ") or n2.startswith("[from bob] #2 "), n2)
    time.sleep(4)
    t.check("nothing typed while it works", len(got()) == 1, got())
    set_state("idle")
    t.check("a new notice after it read something", t.wait_for(lambda: len(got()) >= 2, 15)
            and got()[1].startswith("[mail] 30 new"), got())
    # 5. Blocked: never.
    set_state("blocked")
    rc("mail", "next")
    time.sleep(7)
    t.check("nothing typed into a blocked leader", len(got()) == 2, got())
    set_state("idle")
    t.check("notice once unblocked", t.wait_for(lambda: len(got()) >= 3, 15)
            and got()[2].startswith("[mail] 29 new"), got())
    # 6. The status line, status and the list.
    sl = rc("statusline", "--width", "200", env={"REX_BLOCK": lead})
    t.check("leader status line counts unread", "✉ 29 unread" in sl.stdout, sl.stdout)
    st = json.loads(rc("status", "--json").stdout)
    t.check("status --json mail", st.get("mail") == 29, st.get("mail"))
    lst = json.loads(rc("mail", "--json").stdout)
    t.check("mail list: oldest unread is #4",
            lst["unread"] == 29 and lst["messages"][0]["seq"] == 4, lst["messages"][:1])
    log = open(os.path.join(projects, "mailtest.log.jsonl")).read()
    t.check("no pending leader messages left in the log", '"status": "pending"' not in log)
    t.check("one relay ran, started by the first report", len(t.relay_pids("mailtest")) == 1,
            t.relay_pids("mailtest"))
sys.exit(t.finish())
