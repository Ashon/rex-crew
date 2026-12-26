#!/usr/bin/env python3
"""E2E: the crew picker (Crew: Open Project…) on a throwaway Rex server with
rex_crew.lua loaded, and a second one as another host. rex.ui.pick is replaced
by a stand-in that keeps the rows it is given and picks the one this script
names, so no prompt reaches an app. Below a crew's row come its members
that do something or need the user, with their tasks; the crew's row opens the crew as before, a member's goes to
that member's pane (opened again when it is gone), here and on the host; and
no task title reaches a file on either.
Run with no REX_* set: python3 tests/e2e/e2e_picker.py [--keep]"""

import base64
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from throwaway import AGENT, BIN, LUA_DIR, Throwaway  # noqa: E402

# A stand-in for `rex-crew` that answers `overview` with a file's rows when
# there is one and is the build otherwise.
CLI = """#!/bin/sh
if [ "$1" = overview ] && [ -f %(rows)s ]; then exec cat %(rows)s; fi
exec %(bin)s "$@"
"""
LUA = """package.path = "%(lua)s/?.lua;" .. package.path
rex.ui.pick = function(ask)
  local f = io.open("%(dir)s/asked.json", "w")
  f:write(rex.json.encode(ask)); f:close()
  f = io.open("%(dir)s/choice", "r")
  local want = f:read("*a"); f:close()
  for _, item in ipairs(ask.items) do
    if item.title:gsub("^ +", "") .. "|" .. item.detail == want then return item.id end
  end
  return nil, "cancelled"
end
require("rex_crew").setup{ cli = "%(cli)s", rex_bin = "%(rex)s", key = false }
"""
SECRET = "s3cr3t-t0ken"
COMMAND = "curl -H 'Token: %s' https://example.com/%s" % (SECRET, "é" * 60)
SHOWN = COMMAND[:39] + "…"

studio, t = Throwaway("picker-host"), Throwaway("picker")
studio.sock = "unix://" + os.path.join(studio.dir, "studio")  # a host is named by its address
studio.env["REX_SERVER"] = studio.sock
t.crew_env["REX_CREW_HOSTS"] = t.env["REX_CREW_HOSTS"] = studio.sock
rows_file = os.path.join(t.dir, "rows.json")
for x in (studio, t):
    cli = os.path.join(x.dir, "cli")
    with open(cli, "w") as f:
        f.write(CLI % {"rows": os.path.join(x.dir, "rows.json"), "bin": BIN})
    os.chmod(cli, 0o755)
    x.init_lua_text = LUA % {"lua": LUA_DIR, "dir": x.dir, "cli": cli, "rex": x.rex}
sessions = {}


def make_crew(x, name, members):
    """A crew in a Rex session of its own."""
    sessions[name] = json.loads(x.R("new", name, "--json").stdout)["session_id"]
    root = os.path.join(x.dir, name)
    os.makedirs(root)
    claude = {"start": [sys.executable, AGENT, x.dir, name + "-{name}"], "prompt": "none",
              "session": "none", "reports_state": True}
    x.write_crew(name, {"root": root, "agents": {"claude": claude}, "leader": {"agent": "claude"},
                        "crew": [{"name": m, "agent": "claude"} for m in members]})
    p = x.crew("open", name, "--no-focus", "--session", sessions[name])
    x.check("open " + name, p.returncode == 0 and x.state(name)["session_id"] == sessions[name],
            p.stdout + p.stderr)
    x.check(name + ": agents started", x.wait_for(
        lambda: all(x.argv("%s-%s" % (name, n)) for n in ["leader"] + members), 20))


def report(x, name, *records):
    """The stand-in agent sends each record on: it writes what follows state=."""
    for r in records:
        x.set_state(name, r)
        time.sleep(0.6)


def task(id, title):
    return "working:app=claude-code:id=%s:title=%s" % (
        id, base64.b64encode(title.encode()).decode())


def pick(title, detail):
    with open(os.path.join(t.dir, "choice"), "w") as f:
        f.write(title + "|" + detail)
    # From alpha's session, as an app that shows it: an action can change the
    # focus only there, and beta is in another one.
    p = t.R("do", "-s", sessions["alpha"], "crew_open", "--origin", "api", "--json", timeout=60)
    with open(os.path.join(t.dir, "asked.json")) as f:
        return p, json.load(f)["items"]


def pane(x, project, name):
    state = x.state(project)
    return (state["leader"] if name == "leader" else state["crew"][name])["block_id"]


def focused(x, project):
    """The active window's focused pane, in the project's session."""
    view = json.loads(x.R("api", "call", "-s", sessions[project], "session.view", "{}").stdout)
    window, = [w for w in view["windows"] if w["window_id"] == view["active_window_id"]]
    return window["focused_block_id"]


def shown(items):
    """The rows without their indent; "(Ns)" for how long a task has run."""
    return [(i["title"].strip(), re.sub(r"\(\d+[sm]\)", "(Ns)", i["subtitle"]), i["detail"],
             i["icon"]) for i in items]


with studio, t:
    make_crew(t, "alpha", ["dev", "rev", "ops"])
    make_crew(t, "beta", ["dev", "bad"])
    make_crew(studio, "trainer", ["ml", "val"])
    report(t, "alpha-dev", task("a8f6dcb1eee07e677", "Map the parser"),
           task("b5deyikff", COMMAND), task("b5deyikfg", "Third"), "working:app=claude-code")
    report(t, "alpha-ops", "blocked:app=claude-code")
    report(t, "beta-dev", "working:app=claude-code")
    report(t, "beta-bad", "error:app=claude-code:msg=" +
           base64.b64encode(("API Error: " + SECRET).encode()).decode())
    report(studio, "trainer-ml", task("b77aa00zz", COMMAND), "idle:app=claude-code")
    # The states come from the relays' snapshots, a few seconds old at most.
    want = ("1 working · 1 blocked · 1 idle · 3 tasks", "2 idle · 1 task", "1 working · 1 error\n")
    t.check("the crews' states are in", t.wait_for(lambda: all(
        text in t.crew("overview", "--all-hosts").stdout for text in want), 15),
        t.crew("overview", "--all-hosts").stdout)

    p, items = pick("beta", "this machine")
    t.check("a crew's row opens the crew", p.returncode == 0 and
            json.loads(p.stdout)["project"] == "beta", p.stdout + p.stderr)
    t.check("each crew and the members to list, with their tasks", shown(items) == [
        ("alpha", "1 working · 1 blocked · 1 idle · 3 tasks — dev, rev, ops", "this machine",
         "folder"),
        ("dev", "working · Map the parser (Ns), %s (Ns), +1" % SHOWN, "alpha", "person"),
        ("ops", "blocked", "alpha", "person"),
        ("beta", "1 working · 1 error — dev, bad", "this machine", "folder"),
        ("dev", "working", "beta", "person"),
        ("bad", "error", "beta", "person"),  # not what it said
        ("trainer · studio", "2 idle · 1 task — ml, val", "studio", "server"),
        ("ml", "idle · %s (Ns)" % SHOWN, "trainer · studio", "person")], shown(items))
    for name in ("alpha", "beta", "trainer"):
        first = [i for i in items if name in json.dumps(i, ensure_ascii=False)][0]
        t.check("the first row with %s in it is the crew's own" % name,
                first["title"].split(" · ")[0] == name, first)

    for title, detail, x, crew in (("dev", "alpha", t, "alpha"), ("ops", "alpha", t, "alpha"),
                                   ("dev", "beta", t, "beta"), ("bad", "beta", t, "beta"),
                                   ("ml", "trainer · studio", studio, "trainer")):
        p, _ = pick(title, detail)
        t.check("%s of %s: its pane has the focus" % (title, detail),
                p.returncode == 0 and focused(x, crew) == pane(x, crew, title),
                (p.stdout, p.stderr, focused(x, crew), pane(x, crew, title)))
        if x is studio:
            # An API call leaves the app here alone: it doesn't even try.
            res = json.loads(p.stdout) or {}
            t.check("%s of %s: this machine's app is left alone" % (title, detail),
                    res.get("switched") is False and "switch_error" not in res, res)
    p, _ = pick("trainer · studio", "studio")
    t.check("a host's crew opens as before", p.returncode == 0 and
            json.loads(p.stdout)["project"] == "trainer", p.stdout + p.stderr)
    pick("dev", "alpha")
    t.R("window", "new", "other", "-s", sessions["alpha"])
    t.check("another tab in front", focused(t, "alpha") != pane(t, "alpha", "dev"))
    pick("alpha", "this machine")
    t.check("a crew's row: its tab, at the pane that had the focus",
            focused(t, "alpha") == pane(t, "alpha", "dev"), focused(t, "alpha"))

    with open(rows_file, "w") as f:  # the list as it was, with ops's pane gone since
        f.write(t.crew("overview", "--json").stdout)
    gone = pane(t, "alpha", "ops")
    t.R("block", "close", gone)
    p, _ = pick("ops", "alpha")
    t.check("a member whose pane is gone: opened again, and focused",
            p.returncode == 0 and pane(t, "alpha", "ops") != gone
            and focused(t, "alpha") == pane(t, "alpha", "ops"), p.stdout + p.stderr)
    os.remove(rows_file)

    # Everything both servers and rex-crew wrote; not this script's own files.
    leaks, seen = [], 0
    for x in (t, studio):
        for base, _, files in os.walk(x.dir):
            for n in files:
                path = os.path.join(base, n)
                if not os.path.isfile(path) or n in ("asked.json", "choice") \
                        or n.startswith("state-"):
                    continue
                seen += 1
                with open(path, "rb") as f:
                    if SECRET.encode() in f.read():
                        leaks.append(path)
    t.check("no task title in a file, here or on the host", seen > 20 and not leaks,
            (seen, leaks))

    # Rows of other shapes, and a host that is away: no members.
    with open(rows_file, "w") as f:
        json.dump([{"name": "old", "host": None, "text": "closed", "crew": ["dev"]},
                   {"name": "odd", "host": None, "text": "open", "crew": [], "members": [
                       {"state": "working"}, {"name": "x", "state": None, "tasks": None},
                       {"name": "y", "state": "idle", "tasks": [{}]}]}], f)
    _, items = pick("nothing", "")
    t.check("a closed crew, and members of other shapes", shown(items) == [
        ("old", "closed — dev", "this machine", "folder"),
        ("odd", "open", "this machine", "folder"),
        ("y", "idle · (no title)", "odd", "person")], shown(items))
    os.remove(rows_file)
    studio.R("server", "stop")
    _, items = pick("nothing", "")
    away = [i for i in shown(items) if "studio" in i[0] + i[2]]
    t.check("a host that is away: its crew's last answer, no members", away == [
        ("trainer · studio", "2 idle · 1 task (stale) — ml, val", "studio", "server")], away)
sys.exit(t.finish() | studio.finish())
