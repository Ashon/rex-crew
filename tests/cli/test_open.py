"""`open`: a project's tab opened from nothing (the session it goes in, the
layout Rex is asked for), repaired, and shown (focus, --client); and
`open --host` on another Rex host: what it asks the host, how this Rex app
is switched to the tab there, and why it says it couldn't."""

import json
import os
import unittest

from cli.harness import usage_error_key
from cli.test_up import FLAVOR, UpCase, split

APP = {"client_id": "client:local-1234", "info": {"kind": "app", "label": "Mac"},
       "session_ids": ["session:fake-main-1"]}
REMOTE_APP = {"client_id": "client:remote-5678", "info": {"kind": "app", "label": "Mac"}}
OPENED = {"project": "demo", "root": "/there/demo", "session_id": "session:there",
          "window_id": "window:there", "created_window": True, "statusline": {},
          "added": {"1": "dev", "2": "rev"}, "moved": {},
          "started": {"2": {"name": "rev", "command": "codex resume"},
                      "1": {"name": "dev", "command": "claude --resume S1"}}}


class OpenCase(UpCase):

    def open(self, *args, code=0, **kw):
        if code:
            return self.fails("open", *args, cwd=self.root, code=code, **kw)
        return self.ok("open", *args, cwd=self.root, **kw)


class OpenHereTest(OpenCase):

    def setUp(self):
        super().setUp()
        rex = self.fake_rex()
        rex.blocks.pop(self.here)   # no pane of ours: open makes the whole tab
        rex.save()

    def test_a_tab_from_nothing(self):
        r = self.open()
        rex = self.fake_rex()
        st = self.state("demo")
        window = st["window_id"]
        # Panes of a new tab aren't "added"; the leader's agent starts in its
        # (dev and rev are plain shells).
        self.assertEqual(r.lines()[0], "project demo: opened new tab %s" % window)
        self.assertTrue(r.lines()[1].startswith("  started leader       claude "), r.out)
        self.assertEqual(len(r.lines()), 3)  # and the crew status line
        (session, payload), = self.api("session.new_window")
        self.assertEqual(session, st["session_id"])
        lead = {"block": {"flavor": FLAVOR, "label": "leader",
                          "options": {"cwd": self.root, "env": self.pane_env("leader")}}}
        self.assertEqual(payload, {"window_label": "demo", "focus": True, "layout": split(
            "horizontal", 0.5, lead, split("vertical", 0.5, self.node("dev"), self.node("rev")))})
        self.assertEqual(self.api("session.focus_window"), [(session, {"window_id": window})])
        self.assertEqual(rex.extra.get("focused"), window)
        self.assertEqual(self.launched("leader")[:2], ["claude", "--permission-mode"])
        self.assertEqual(self.pane("leader")["label"], "leader")

    def test_no_focus(self):
        self.open("--no-focus")
        (_, payload), = self.api("session.new_window")
        self.assertFalse(payload["focus"])
        self.assertEqual(self.api("session.focus_window"), [])

    def test_the_session_it_goes_in(self):
        rex = self.fake_rex()
        rex.load()
        other = rex.session("other")
        mine = rex.block(rex.window(other, "w"), "shell")
        rex.save()
        self.open("--no-focus", env={"REX_BLOCK": mine})
        self.assertEqual(self.api("session.new_window")[0][0], other)
        self.ok("down", cwd=self.root)
        rex = self.fake_rex()
        rex.load()
        for b in [b for b, v in rex.blocks.items() if v.get("label") == "leader"]:
            del rex.blocks[b]
        rex.save()
        calls = len(self.rex_calls())
        self.open("--no-focus", "--session", "session:nowhere")
        # A session Rex doesn't have: Rex's first (not the one the state names).
        first = self.fake_rex().sessions[0]["session_id"]
        self.assertNotEqual(first, other)
        self.assertEqual(self.api("session.new_window", calls)[0][0], first)

    def test_a_new_rex_session_when_there_is_none(self):
        rex = self.fake_rex()
        rex.load()
        rex.sessions.clear()
        rex.windows.clear()
        rex.save()
        self.open("--no-focus")
        (created,) = [p for _, p in self.api("session.create")]
        self.assertEqual(created, {"label": "demo"})
        session = self.api("session.new_window")[0][0]
        self.assertEqual(self.state("demo")["session_id"], session)

    def test_repaired(self):
        self.open("--no-focus")
        rex = self.fake_rex()
        rex.load()
        del rex.blocks[self.slot("rev")["block_id"]]
        rex.save()
        r = self.open("--no-focus")
        self.assertEqual(r.lines(), ["project demo: tab %s" % self.state("demo")["window_id"],
                                     "  added panes: rev"])

    def test_by_name_from_anywhere(self):
        r = self.ok("open", "demo", "--no-focus", cwd=self.work)
        self.assertTrue(r.out.startswith("project demo: opened new tab "), r.out)
        r = self.fails("open", "nope", "--no-focus", cwd=self.work)
        self.assertIn("nope", r.err)

    def test_an_app_switched_to_it(self):
        self.open("--client", "client:mine")
        st = self.state("demo")
        self.assertEqual(self.fake_rex().extra.get("selected"), [{
            "client": "client:mine",
            "args": ["session_id=" + st["session_id"], "window_id=" + st["window_id"]]}])

    def test_a_members_pane(self):
        self.open("--member", "dev")  # the tab isn't there yet
        rex = self.fake_rex()
        self.assertEqual((rex.extra.get("focused"), rex.extra.get("focused_block")),
                         (self.state("demo")["window_id"], self.slot("dev")["block_id"]))
        for name in ("rev", "leader"):
            out = json.loads(self.open("--member", name, "--json").out)
            self.assertEqual(out["member"], name)
            self.assertEqual(self.api("session.focus_block")[-1], (
                self.state("demo")["session_id"], {"block_id": self.slot(name)["block_id"]}))
        # One that is gone: made again, and gone to.
        rex = self.fake_rex()
        rex.load()
        gone = self.slot("rev")["block_id"]
        del rex.blocks[gone]
        rex.save()
        self.open("--member", "rev")
        now = self.fake_rex().extra.get("focused_block")
        self.assertEqual(now, self.slot("rev")["block_id"])
        self.assertNotEqual(now, gone)

    def test_a_members_pane_refused(self):
        for args, why in ((["--member", "nobody"], "no crew member named 'nobody'"),
                          (["--member", "dev", "--no-focus"],
                           "--member and --no-focus don't work together")):
            with self.subTest(args=args):
                r = self.open(*args, code=1)
                self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % why))
        self.assertEqual(self.api("session.new_window"), [])  # nothing was opened

    def test_json(self):
        r = self.open("--no-focus", "--json")
        out = json.loads(r.out)
        self.assertEqual(list(out), ["project", "root", "session_id", "window_id",
                                     "created_window", "statusline", "added", "moved",
                                     "started"])
        self.assertEqual((out["created_window"], out["added"], out["moved"]),
                         (True, [], []))
        self.assertEqual([s["name"] for s in out["started"]], ["leader"])


class RemoteCase(OpenCase):

    def remote(self, **answers):
        rex = self.fake_rex()
        rex.load()
        rex.remotes["pro.tail.ts.net"] = {"answers": dict({
            "whoami": {"host_id": "host:pro"}, "do crew_open": OPENED,
            "client ls": {"clients": [REMOTE_APP]}}, **answers)}
        rex.answers["client ls"] = {"clients": [APP]}
        rex.save()

    def open_there(self, *args, code=0):
        return self.open("--host", "pro.tail.ts.net", *args, code=code, cwd=self.work)

    def open(self, *args, code=0, cwd=None, **kw):
        if code:
            return self.fails("open", *args, cwd=cwd or self.root, code=code, **kw)
        return self.ok("open", *args, cwd=cwd or self.root, **kw)

    def selected(self):
        rex = self.fake_rex()
        return rex.remotes["pro.tail.ts.net"].get("selected")

    def asked(self):
        return self.fake_rex().extra.get("remote_do")


class OpenThereTest(RemoteCase):

    def test_opened_and_shown(self):
        self.remote()
        slow = os.path.join(self.state_home, "cycle-slow-hosts.json")
        self.write_json(slow, {"pro.tail.ts.net": {"at": 1, "why": "x"}, "b": {"at": 2}})
        r = self.open_there("demo")
        self.assertEqual((r.out, r.err), (
            "project demo on pro.tail.ts.net: opened new tab window:there\n"
            "  added panes: dev, rev\n"
            "  started dev          claude --resume S1\n"
            "  started rev          codex resume\n", ""))
        self.assertEqual(self.asked(), [{"host": "pro.tail.ts.net", "argv": [
            "crew_open", "--origin", "api", "--json", "--args", '{"project": "demo"}']}])
        self.assertEqual(self.selected(), [{"client": "client:remote-5678", "args": [
            "--args", '{"session_id": "session:there", "window_id": "window:there"}']}])
        self.assertEqual(self.read_json(slow), {"b": {"at": 2}})  # it answers again

    def test_json(self):
        self.remote()
        out = json.loads(self.open_there("demo", "--json").out)
        self.assertEqual(out, dict(OPENED, statusline=[], added=["dev", "rev"], moved=[],
                                   started=[OPENED["started"]["1"], OPENED["started"]["2"]],
                                   host="pro.tail.ts.net", switched=True))
        self.assertEqual(list(out)[-2:], ["host", "switched"])

    def test_a_members_pane_there(self):
        # The host goes to the pane and says so; the app here is switched to the tab.
        self.remote(**{"do crew_open": dict(OPENED, member="dev")})
        r = self.open_there("demo", "--member", "dev")
        self.assertEqual(r.err, "")
        self.assertEqual(self.asked()[0]["argv"][-1], '{"project": "demo", "member": "dev"}')
        self.assertEqual(len(self.selected()), 1)
        # With --no-focus the host still goes there; no app is touched.
        self.remote(**{"do crew_open": dict(OPENED, member="dev")})
        calls = len(self.rex_calls())
        r = self.open_there("demo", "--member", "dev", "--no-focus")
        self.assertEqual(r.err, "")
        self.assertEqual(self.asked()[-1]["argv"][-1], '{"project": "demo", "member": "dev"}')
        self.assertIsNone(self.selected())
        self.assertEqual([c for c in self.rex_calls()[calls:]
                          if "client" in c["argv"] or "-C" in c["argv"]], [])
        # An older rex-crew there opens the crew and doesn't look at "member".
        self.remote()
        r = self.open_there("demo", "--member", "dev", "--json")
        self.assertEqual(r.err, "rex-crew: opened, but not at dev's pane: rex-crew on pro is "
                                "older than this one\n")
        self.assertNotIn("member", json.loads(r.out))
        self.assertTrue(json.loads(r.out)["switched"])

    def test_not_shown(self):
        self.remote()
        self.ok("open", "--host", "pro.tail.ts.net", "demo", "--no-focus", cwd=self.work)
        self.assertIsNone(self.selected())
        for change, why, short in (
                (lambda rex: rex.answers.update({"client ls": {"clients": []}}),
                 "no Rex app is connected", "no Rex app is connected"),
                (lambda rex: rex.answers.update({"client ls": {"clients": [APP, dict(
                    APP, client_id="client:other-0000", session_ids=[])]}}),
                 "2 Rex apps are connected; pass --client to choose one",
                 "2 Rex apps are connected; pass --client to choose one"),
                (lambda rex: rex.remotes["pro.tail.ts.net"]["answers"].update(
                    {"client ls": {"clients": [dict(REMOTE_APP, info={"kind": "app",
                                                                      "label": "Other"})]}}),
                 "this Rex app isn't connected to pro; connect to it in the app",
                 "this Rex app isn't connected to pro; connect to it in the app"),
                (lambda rex: rex.remotes["pro.tail.ts.net"]["answers"].update(
                    {"client ls": {"code": 1, "err": "error: denied\nmore"}}),
                 "could not list the Rex apps on pro: error: denied",
                 "could not list the Rex apps on pro: error: denied")):
            with self.subTest(why=why):
                self.remote()
                rex = self.fake_rex()
                rex.load()
                change(rex)
                rex.save()
                r = self.open_there("demo", "--json")
                self.assertEqual(r.err, "rex-crew: opened, but %s\n" % why)
                out = json.loads(r.out)
                self.assertEqual({k: out[k] for k in list(out)[-5:]}, {
                    "host": "pro.tail.ts.net", "switched": False, "switch_why": short,
                    "host_name": "pro", "switch_error": "opened, but " + why})

    def test_the_app_named(self):
        self.remote()
        r = self.open_there("demo", "--client", "nobody")
        self.assertEqual(r.err, "rex-crew: opened, but no Rex app 'nobody' here\n")
        r = self.open_there("demo", "--client", "client:gone-abcdef123")
        self.assertEqual(r.err, "rex-crew: opened, but no Rex app …def123 here\n")
        r = self.open_there("demo", "--client", "1234")
        self.assertEqual(r.err, "")

    def test_what_it_refuses(self):
        self.remote()
        for args, err in (
                ([], "name the project to open on pro.tail.ts.net (see `rex-crew projects "
                     "--host pro.tail.ts.net`)"),
                (["demo", "--fresh"], "--fresh and --session don't work with --host; run "
                                      "`rex-crew open` on that host instead"),
                (["demo", "--session", "s"], "--fresh and --session don't work with --host; "
                                             "run `rex-crew open` on that host instead")):
            with self.subTest(args=args):
                r = self.open_there(*args, code=1)
                self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % err))
        self.assertIsNone(self.asked())

    def test_hosts_that_fail(self):
        for answers, err in (
                ({"whoami": {"host_id": "fake-host"}},
                 "pro.tail.ts.net answered as this machine's own Rex server (its address may "
                 "not answer, and Rex fell back to this one); nothing was opened. For a "
                 "project here, run `rex-crew open NAME`"),
                ({"whoami": {"code": 1, "err": "Error:  no route\nx"}},
                 "pro.tail.ts.net: no route"),
                ({"do crew_open": {}}, "pro.tail.ts.net: crew_open returned no tab"),
                ({"do crew_open": {"session_id": ""}},
                 "pro.tail.ts.net: crew_open returned no tab"),
                ({"do crew_open": {"code": 1, "err": "error: no action named crew_open"}},
                 "pro.tail.ts.net: no crew_open action there (rex-crew is missing or older "
                 "than this one)"),
                ({"do crew_open": {"code": 1, "err": "error: no rex-crew project named "
                                                     "'demo'"}},
                 "pro.tail.ts.net: no rex-crew project named 'demo'")):
            with self.subTest(answers=answers):
                self.remote(**answers)
                r = self.open_there("demo", code=1)
                self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % err))
        r = self.open("--host", "nowhere", "demo", code=1, cwd=self.work)
        self.assertEqual(r.err, "rex-crew: nowhere: fake rex: nowhere: host unreachable\n")

    def test_local_is_here(self):
        self.remote()
        r = self.open("--host", "local", "--no-focus")
        self.assertTrue(r.out.startswith("project demo: "), r.out)
        self.assertIsNone(self.asked())

    def test_timeouts(self):
        for bad, why in (("0", "seconds must be a finite number above 0, not '0'"),
                         ("-1", "seconds must be a finite number above 0, not '-1'"),
                         ("inf", "seconds must be a finite number above 0, not 'inf'"),
                         ("nan", "seconds must be a finite number above 0, not 'nan'"),
                         ("x", "'x' is not a number of seconds")):
            with self.subTest(bad=bad):
                r = self.open_there("demo", "--timeout", bad, code=2)
                self.assertTrue(r.err.endswith(": argument --timeout: %s\n" % why), r.err)
                self.assertTrue(usage_error_key(r.err)["usage"].startswith(
                    "usage: rex-crew open "), r.err)
        self.remote()
        self.open_there("demo", "--timeout", "2.5")
        argv = self.asked()[0]["argv"]
        self.assertEqual(argv[:4], ["crew_open", "--origin", "api", "--json"])


class ArgumentsTest(OpenCase):

    def test_help(self):
        out = self.ok("open", "-h", cwd=self.root).out
        self.assertEqual(out.replace("optional arguments:", "options:"), (
            "usage: rex-crew open [-h] [--session SESSION] [--client CLIENT] [--no-focus]\n"
            "                     [--member NAME] [--fresh] [--host HOST]\n"
            "                     [--timeout TIMEOUT] [--json]\n"
            "                     [name]\n\n"
            "open or repair a project's tab and go to it\n\n"
            "positional arguments:\n"
            "  name               project name (see `rex-crew projects`)\n\n"
            "options:\n"
            "  -h, --help         show this help message and exit\n"
            "  --session SESSION  Rex session for a new tab (default: this pane's)\n"
            "  --client CLIENT    Rex app to switch to the tab (needs Remote Control)\n"
            "  --no-focus\n"
            "  --member NAME      go to this member's pane (or `leader`) in the tab\n"
            "  --fresh            start new agent sessions\n"
            "  --host HOST        open it on this Rex host (see `rex hosts`) and switch\n"
            "                     this Rex app to it; `local` is this machine\n"
            "  --timeout TIMEOUT  seconds to wait for the host (default: 60)\n"
            "  --json\n"))
        for args, error in ((["a", "b"], "unrecognized arguments: b"),
                            (["--host"], "argument --host: expected one argument")):
            with self.subTest(args=args):
                r = self.fails("open", *args, cwd=self.root, code=2)
                self.assertIn(error, usage_error_key(r.err)["error"] + r.err)


if __name__ == "__main__":
    unittest.main()
