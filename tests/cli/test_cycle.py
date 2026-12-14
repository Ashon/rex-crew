"""`cycle next|prev`: the order of the open crew tabs (this machine's by
name, then each host's in `rex hosts` order), the tab it goes to from the
focused pane or session, how it shows it (focus here, the Rex app switched
there), and with --app (the Next/Previous keys) the tabs the app can't show:
skipped with a notice, a host that doesn't answer remembered for a while, a
refusal asked again next time. Other hosts' tabs come from a fresh cache
here; how the cache is used and refreshed is CycleCacheTest's
(test_background.py)."""

import json
import os
import unittest

from cli.harness import CliCase, both_paths

NOW = 1767323045.0
APP = {"client_id": "client:app-1", "info": {"kind": "app", "label": "Mac"},
       "session_ids": []}
THERE = {"client_id": "client:there-9", "info": {"kind": "app", "label": "Mac"}}
SLOW = "could not list the Rex apps on pro: error: no route"


def far(name, host, short, session, window, blocks):
    return {"name": name, "host": host, "host_name": short, "label": "%s · %s" % (name, short),
            "tab": {"session_id": session, "window_id": window, "blocks": blocks}}


class CycleCase(CliCase):

    def setUp(self):
        super().setUp()
        self.virtual_clock(wall=NOW)
        self.root = self.init_crew("demo", crew=("dev:shell",))
        self.init_crew("alpha", crew=())
        self.init_crew("closed", crew=())
        self.tabs = {"demo": self.crew_tab("demo"), "alpha": self.crew_tab("alpha")}
        self.hosts({"pro.ts.net": [far("q", "pro.ts.net", "pro", "rs", "rq", ["blk-q"]),
                                   far("p", "pro.ts.net", "pro", "rs", "rp", ["blk-p"])],
                    "air.ts.net": [far("z", "air.ts.net", "air", "as", "az", ["blk-z"])]})
        rex = self.fake_rex()
        rex.answers["client ls"] = {"clients": [APP]}
        for host in ("pro.ts.net", "air.ts.net"):
            rex.remotes[host] = {"answers": {"client ls": {"clients": [THERE]}}}
        rex.save()

    def hosts(self, rows, order=None, at=NOW):
        self.write_json(os.path.join(self.state_home, "cycle-hosts.json"), {
            "at": at, "hosts": order or list(rows), "rows": rows, "skipped": []})

    def cycle(self, *args, block=None, code=0):
        env = {"REX_BLOCK": block} if block else {}
        if code:
            return self.fails("cycle", *args, cwd=self.root, env=env, code=code)
        return self.ok("cycle", *args, cwd=self.root, env=env)

    def result(self, *args, block=None):
        return json.loads(self.cycle(*args, "--json", block=block).out)

    def selected(self, host=None):
        rex = self.fake_rex()
        world = rex.remotes[host] if host else rex.extra
        return world.get("selected") or []


@both_paths
class OrderTest(CycleCase):

    def test_round_the_open_tabs(self):
        lead = self.tabs["demo"]["leader"]
        order = []
        block = lead
        for _ in range(6):
            out = self.result("next", "--no-focus", block=block)
            order.append(out["target"]["label"])
            block = (out["target"]["host"] and
                     {"q": "blk-q", "p": "blk-p", "z": "blk-z"}[out["target"]["name"]]
                     or self.tabs[out["target"]["name"]]["leader"])
        self.assertEqual(order, ["p · pro", "q · pro", "z · air",
                                 "alpha · local", "demo · local", "p · pro"])
        out = self.result("prev", "--no-focus", block="blk-p")
        self.assertEqual((out["from"], out["target"]["label"], out["index"], out["count"]),
                         ("p · pro", "demo · local", 1, 5))
        self.assertEqual(out["hosts_age"], 0.0)

    def test_the_hosts_order_comes_from_the_list(self):
        rows = {"pro.ts.net": [far("p", "pro.ts.net", "pro", "rs", "rp", ["blk-p"])],
                "air.ts.net": [far("z", "air.ts.net", "air", "as", "az", ["blk-z"])]}
        self.hosts(rows, order=["air.ts.net", "gone.ts.net", "pro.ts.net"], at=NOW - 3.04)
        out = self.result("prev", "--no-focus")  # no pane of a tab: prev is the last
        self.assertEqual((out["from"], out["target"]["label"], out["hosts_age"]),
                         (None, "p · pro", 3.0))
        out = self.result("next", "--no-focus", "--no-hosts")
        self.assertEqual((out["target"]["label"], out["count"], out["hosts_age"]),
                         ("alpha · local", 2, None))

    def test_json(self):
        out = self.result("next", "--no-focus", block=self.tabs["alpha"]["leader"])
        st = self.state("demo")
        rex = self.fake_rex()
        window = rex.blocks[st["leader"]["block_id"]]["window_id"]
        self.assertEqual(out, {
            "target": {"name": "demo", "host": None, "host_name": "local",
                       "label": "demo · local", "session_id": rex.windows[window]["session_id"],
                       "window_id": window},
            "from": "alpha · local", "index": 1, "count": 5, "hosts_age": 0.0})

    def test_the_session_names_the_tab_when_no_pane_does(self):
        out = self.result("next", "--no-focus", "--session", "as", block="blk-p")
        self.assertEqual((out["from"], out["target"]["label"]), ("z · air", "alpha · local"))
        # Two tabs in the session: no current tab.
        out = self.result("prev", "--no-focus", "--session", "rs")
        self.assertEqual((out["from"], out["target"]["label"]), (None, "z · air"))
        # --block wins over the session.
        out = self.result("next", "--no-focus", "--session", "as", "--block", "blk-q")
        self.assertEqual(out["from"], "q · pro")

    def test_nothing_open(self):
        os.remove(os.path.join(self.state_home, "cycle-hosts.json"))
        self.ok("down", cwd=self.root)
        rex = self.fake_rex()
        rex.blocks.clear()
        rex.save()
        r = self.cycle("next", "--no-hosts")
        self.assertEqual((r.out, r.err), ("no crew project tab is open\n", ""))

    def test_which_way(self):
        r = self.cycle(code=1)
        self.assertEqual(r.err, "rex-crew: say which way: `rex-crew cycle next` or "
                                "`rex-crew cycle prev`\n")
        r = self.cycle("up", code=2)
        self.assertIn("argument direction: invalid choice: 'up'", r.err)


@both_paths
class ShowTest(CycleCase):

    def test_a_tab_here_is_focused_and_the_app_switched(self):
        r = self.cycle("next", block=self.tabs["alpha"]["leader"])
        self.assertEqual((r.out, r.err), ("demo · local (2 of 5)\n", ""))
        st = self.state("demo")
        rex = self.fake_rex()
        window = rex.blocks[st["leader"]["block_id"]]["window_id"]
        self.assertEqual(rex.extra.get("focused"), window)
        (sel,) = self.selected()
        self.assertEqual((sel["client"], json.loads(sel["args"][1])["window_id"]),
                         ("client:app-1", window))

    def test_another_hosts_tab(self):
        r = self.cycle("next", block=self.tabs["demo"]["leader"])
        self.assertEqual((r.out, r.err), ("p · pro (3 of 5)\n", ""))
        self.assertEqual(self.selected("pro.ts.net"), [{"client": "client:there-9", "args": [
            "--args", '{"session_id": "rs", "window_id": "rp"}']}])
        self.assertIsNone(self.fake_rex().extra.get("focused"))

    def test_an_app_that_cant(self):
        rex = self.fake_rex()
        rex.remotes["pro.ts.net"]["answers"]["client ls"] = {"clients": []}
        rex.save()
        r = self.cycle("next", "--json", block=self.tabs["demo"]["leader"])
        out = json.loads(r.out)
        why = "this Rex app isn't connected to pro; connect to it in the app"
        self.assertEqual((out["switched"], out["switch_error"]), (False, why))
        r = self.cycle("next", block=self.tabs["demo"]["leader"])
        self.assertEqual((r.out, r.err), ("p · pro (3 of 5)\n", "rex-crew: %s\n" % why))

    def test_a_named_client(self):
        r = self.cycle("next", "--client", "client:mine", "--json",
                       block=self.tabs["alpha"]["leader"])
        self.assertTrue(json.loads(r.out)["switched"])
        self.assertEqual([s["client"] for s in self.selected()], ["client:mine"])
        # Another host's tab: the named app isn't asked from here.
        r = self.cycle("next", "--client", "client:mine", block=self.tabs["demo"]["leader"])
        self.assertEqual(self.selected("pro.ts.net"), [])


@both_paths
class AppKeysTest(CycleCase):
    """--app, as the Next/Previous keys run it (with --no-focus: the action
    shows a tab here itself)."""

    def keys(self, *args, block=None):
        return self.result(*args, "--app", "--no-focus", block=block)

    def test_another_hosts_tab_when_the_app_can(self):
        out = self.keys("next", block=self.tabs["demo"]["leader"])
        self.assertEqual((out["target"]["label"], out["switched"]), ("p · pro", True))
        self.assertNotIn("notice", out)
        self.assertEqual(len(self.selected("pro.ts.net")), 1)

    def test_a_tab_here_needs_no_asking(self):
        out = self.keys("next", block=self.tabs["alpha"]["leader"])
        self.assertEqual((out["target"]["label"], out["switched"]), ("demo · local", False))
        self.assertEqual(self.selected(), [])

    def test_a_host_that_refuses_is_skipped_and_asked_again_next_time(self):
        rex = self.fake_rex()
        rex.remotes["pro.ts.net"]["answers"]["client ls"] = {"clients": []}
        rex.save()
        out = self.keys("next", block=self.tabs["demo"]["leader"])
        why = "this Rex app isn't connected to pro; connect to it in the app"
        self.assertEqual((out["target"]["label"], out["switched"]), ("z · air", True))
        self.assertEqual(out["skipped"], {"pro": why})
        self.assertEqual(out["notice"], "skipped pro's tabs (p, q): " + why)
        calls = [c["argv"] for c in self.rex_calls()
                 if c["argv"][:2] == ["-S", "pro.ts.net"] and "ls" in c["argv"]]
        self.assertEqual(len(calls), 1)  # once per host
        r = self.cycle("next", "--app", "--no-focus", block=self.tabs["demo"]["leader"])
        self.assertEqual((r.out, r.err), ("z · air (5 of 5)\n", "rex-crew: skipped pro's "
                                          "tabs (p, q): " + why + "\n"))
        self.assertFalse(os.path.exists(os.path.join(self.state_home, "cycle-slow-hosts.json")))

    def test_a_host_that_doesnt_answer_is_remembered_for_two_minutes(self):
        rex = self.fake_rex()
        rex.remotes["pro.ts.net"]["answers"]["client ls"] = {"code": 1, "err": "error: no route"}
        rex.save()
        self.keys("next", block=self.tabs["demo"]["leader"])
        slow = os.path.join(self.state_home, "cycle-slow-hosts.json")
        self.assertEqual(self.read_json(slow), {"pro.ts.net": {"at": NOW, "why": SLOW}})
        rex = self.fake_rex()
        rex.remotes["pro.ts.net"]["answers"]["client ls"] = {"clients": [THERE]}
        rex.save()
        calls = len(self.rex_calls())
        out = self.keys("next", block=self.tabs["demo"]["leader"])
        self.assertEqual(out["target"]["label"], "z · air")
        self.assertEqual(out["skipped"], {"pro": SLOW})
        self.assertEqual([c for c in self.rex_calls()[calls:] if "pro.ts.net" in c["argv"]], [])
        self.virtual_clock(wall=NOW + 121)
        out = self.keys("next", block=self.tabs["demo"]["leader"])
        self.assertEqual((out["target"]["label"], out["switched"]), ("p · pro", True))
        self.assertEqual(self.read_json(slow), {})  # it answered: forgotten

    def test_no_app_here(self):
        rex = self.fake_rex()
        rex.answers["client ls"] = {"clients": []}
        rex.save()
        out = self.keys("prev", block=self.tabs["alpha"]["leader"])
        self.assertEqual(out["skipped"], {"air": "no Rex app is connected",
                                          "pro": "no Rex app is connected"})
        self.assertEqual(out["notice"], "skipped air's tab (z): no Rex app is connected; "
                                        "pro's tabs (p, q): no Rex app is connected")
        self.assertEqual(out["target"]["label"], "demo · local")

    def test_the_only_crew_tab_stays(self):
        self.hosts({})
        os.remove(os.path.join(self.state_home, "projects", "alpha.json"))
        r = self.cycle("next", "--app", "--no-focus", block=self.tabs["demo"]["leader"])
        self.assertEqual((r.out, r.err), ("this is the only crew tab\n", ""))
        out = self.keys("next", block=self.tabs["demo"]["leader"])
        self.assertEqual((out["target"], out["stay"], out["switched"]), (None, True, False))

    def test_nothing_it_can_show(self):
        self.hosts({"pro.ts.net": [far("p", "pro.ts.net", "pro", "rs", "rp", ["blk-p"])]})
        os.remove(os.path.join(self.state_home, "projects", "alpha.json"))
        rex = self.fake_rex()
        rex.remotes["pro.ts.net"]["answers"]["client ls"] = {"clients": []}
        rex.save()
        r = self.cycle("next", "--app", "--no-focus", block=self.tabs["demo"]["leader"])
        self.assertEqual((r.out, r.err), (
            "can't show pro's tab (p): this Rex app isn't connected to pro; connect to it in "
            "the app\n", ""))


if __name__ == "__main__":
    unittest.main()
