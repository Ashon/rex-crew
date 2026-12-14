"""`rex-crew update` on other hosts (--host, --all-hosts: their crew_update
action, then its reload's report) and --restart-idle (the idle crew members
restarted once new skills came in), pinned from outside with the native
build (docs/design/rust-port.md, phase 6, the last part). The local update
runs on test_update_git.py's throwaway clone, never this checkout."""

import json

from cli import test_write_commands as w
from cli.harness import CliCase, both_paths
from cli.test_background_tasks import claude
from cli.test_update_git import RELOADED, UpdateGitCase

PRO = "pro.ts.net"
NO_ACTION = "no crew_update action there (rex-crew is missing or older than this one)"
LEFT_ALONE = ("  still needs a restart: agents that should use the new skills: a Claude Code, "
              "Codex or OpenCode session loads them when it starts (or /reload-plugins in "
              "Claude Code); busy members and the leader were left alone")


def result(value):
    """What `rex do crew_update --json` prints: the action's result, as text."""
    return {"result": json.dumps(value)}


UPDATED = {"status": "updated", "reload": {"scheduled": True}, "old": "a" * 40, "new": "b" * 40,
           "files": [], "commits": ["x"], "old_version": "1", "new_version": "2"}
UPDATED_LINE = "pro: rex-crew updated: aaaaaaa -> bbbbbbb (1 -> 2), 1 commit(s), 0 file(s)"
UP_TO_DATE = {"status": "up to date", "old": "c" * 40, "old_version": "1"}


def asked(check=False, restart_idle=False, all_projects=False):
    return json.dumps({"check": check, "restart_idle": restart_idle,
                       "all_projects": all_projects})


@both_paths
class UpdateHostTest(CliCase):
    """--host alone: nothing is updated here, so no checkout is needed."""

    def setUp(self):
        super().setUp()
        self.rex = self.fake_rex()
        self.virtual_clock()  # the waits for a reload report cost nothing

    def host(self, name=PRO, *answers):
        """name's crew_update answers, one per call (the last one again)."""
        self.rex.remotes[name] = {"answers": {"do crew_update": {"seq": list(answers)}}}

    def host_calls(self):
        return [c["argv"] for c in self.rex_calls() if c["argv"][:1] == ["-S"]]

    def asks(self, host=PRO):
        """The --args of each crew_update call to host."""
        return [c[-1] for c in self.host_calls() if c[1] == host]

    def test_an_update_there_waits_for_its_reload(self):
        self.host(PRO, result(UPDATED), result({"scheduled_at": 1, "done": False}),
                  result({"done": True, "ok": True, "generation": 9, "diagnostics": []}))
        r = self.ok("update", "--host", PRO)
        self.assertEqual(r.lines(), [UPDATED_LINE,
                                     "  Rex config reloaded (generation 9), no problems",
                                     "  relays: no new relay code"])
        self.assertEqual(r.err, "")
        report = '{"reload_report": true}'
        self.assertEqual(self.host_calls(), [
            ["-S", PRO, "--timeout", "240s", "do", "crew_update", "--origin", "api", "--json",
             "--args", asked()],
            ["-S", PRO, "--timeout", "15s", "do", "crew_update", "--origin", "api", "--json",
             "--args", report],
            ["-S", PRO, "--timeout", "15s", "do", "crew_update", "--origin", "api", "--json",
             "--args", report]])
        self.assertEqual(self.clock()["mono"], 1002.0)  # a second before each report

    def test_json_is_a_list_once_a_host_is_named(self):
        self.host(PRO, result(UPDATED), result({"done": True, "ok": True, "generation": 9}))
        r = self.ok("update", "--host", PRO, "--json")
        self.assertEqual(r.json(), [dict(UPDATED, host=PRO,
                                         reload={"ok": True, "generation": 9})])

    def test_check_there(self):
        self.host(PRO, result(dict(UPDATED, status="would update", reload=None,
                                   commits=["c1 one", "c2 two"])))
        r = self.ok("update", "--host", PRO, "--check", "--timeout", "30")
        self.assertEqual(r.lines(), [UPDATED_LINE.replace("updated:", "would update:")
                                     .replace("1 commit(s)", "2 commit(s)"),
                                     "  c1 one", "  c2 two"])
        self.assertEqual(self.host_calls(), [
            ["-S", PRO, "--timeout", "30s", "do", "crew_update", "--origin", "api", "--json",
             "--args", asked(check=True)]])

    def test_restart_idle_there_covers_every_project(self):
        # There is no current project on the other host.
        self.host(PRO, result(UP_TO_DATE))
        r = self.ok("update", "--host", PRO, "--restart-idle")
        self.assertEqual(r.lines(), ["pro: rex-crew is up to date (ccccccc, 1)"])
        self.assertEqual(self.asks(), [asked(restart_idle=True, all_projects=True)])
        self.ok("update", "--host", PRO, "--all-projects")
        self.assertEqual(self.asks()[1:], [asked(all_projects=True)])

    def test_a_host_without_crew_update(self):
        self.host(PRO, {"code": 1, "err": "error: no action named crew_update\nmore\n"})
        r = self.fails("update", "--host", PRO, code=1)
        self.assertEqual(r.out, "pro: rex-crew not updated: %s: %s\n" % (PRO, NO_ACTION))
        self.assertEqual(r.err, "rex-crew: 1 of 1 update(s) didn't go through\n")

    def test_a_host_that_cant_be_reached(self):
        r = self.fails("update", "--host", PRO, code=1)
        self.assertEqual(r.out, "pro: rex-crew not updated: %s: fake rex: %s: host "
                                "unreachable\n" % (PRO, PRO))

    def test_a_failed_action_says_why(self):
        for err, why in (("Error:  it broke\n", "it broke"), ("", "exit status 3")):
            with self.subTest(err=err):
                self.host(PRO, {"code": 3, "err": err})
                r = self.fails("update", "--host", PRO, code=1)
                self.assertEqual(r.out, "pro: rex-crew not updated: %s: %s\n" % (PRO, why))

    def test_an_answer_that_isnt_an_update(self):
        for answer in ({"result": "nope"}, {"result": "[1]"}, {"result": 7}, {"ok": True},
                       ["a list"], {"code": 0, "out": "  \n"}):
            with self.subTest(answer=answer):
                self.host(PRO, answer)
                r = self.fails("update", "--host", PRO, code=1)
                self.assertEqual(r.out, "pro: rex-crew not updated: crew_update's answer "
                                        "isn't JSON\n")
        self.host(PRO, {"code": 0, "out": "not json\n"})
        r = self.fails("update", "--host", PRO, code=1)
        self.assertEqual(r.out, "pro: rex-crew not updated: %s: crew_update returned "
                                "something that isn't JSON\n" % PRO)

    def test_no_reload_report(self):
        # Reports that aren't done, that fail, or that aren't JSON are asked
        # for again, for 22 seconds (a second apart).
        self.host(PRO, result(UPDATED), result({"done": False}), {"code": 1, "err": "busy"},
                  {"result": "{"}, {"result": ""}, {"ok": True}, result(["done"]),
                  result({"done": 0}))
        r = self.ok("update", "--host", PRO)
        self.assertEqual(r.lines()[:2], [UPDATED_LINE,
                                         "  Rex config reload: no reload report within 20s"])
        self.assertEqual(len(self.asks()), 1 + 22)
        self.assertEqual(self.clock()["mono"], 1022.0)

    def test_a_report_keeps_what_it_says(self):
        rep = {"done": True, "ok": False, "diagnostics": [{"message": "line 3: bad"}, "odd"],
               "note": "see the log"}
        self.host(PRO, result(UPDATED), result(rep))
        r = self.ok("update", "--host", PRO, "--json")
        self.assertEqual(r.json()[0]["reload"], {"ok": False, "diagnostics": rep["diagnostics"],
                                                 "note": "see the log"})
        self.host(PRO, result(UPDATED), result(rep))
        r = self.ok("update", "--host", PRO)
        self.assertEqual(r.lines()[1:3], ["  Rex config reload: line 3: bad; odd",
                                          "  note: see the log"])

    def test_several_hosts_each_say_theirs(self):
        self.host(PRO, result(UP_TO_DATE))
        self.host("air.ts.net", {"code": 1, "err": "error: unknown action crew_update"})
        r = self.fails("update", "--host", PRO, "--host", "air.ts.net", code=1)
        self.assertEqual(r.lines(), ["pro: rex-crew is up to date (ccccccc, 1)",
                                     "air: rex-crew not updated: air.ts.net: " + NO_ACTION])
        self.assertEqual(r.err, "rex-crew: 1 of 2 update(s) didn't go through\n")
        r = self.fails("update", "--host", PRO, "--host", "air.ts.net", "--json", code=1)
        self.assertEqual([(x["host"], x["status"]) for x in r.json()],
                         [(PRO, "up to date"), ("air.ts.net", "error")])

    def test_a_host_named_twice_is_updated_twice(self):
        self.host(PRO, result(UP_TO_DATE))
        r = self.ok("update", "--host", PRO, "--host", PRO)
        self.assertEqual(r.lines(), ["pro: rex-crew is up to date (ccccccc, 1)"] * 2)
        self.assertEqual(len(self.asks()), 2)

    def test_a_native_build_that_failed_there(self):
        broken = dict(UP_TO_DATE, native={"error": "cargo failed", "log": "/x/native.log"})
        self.host(PRO, result(broken))
        r = self.fails("update", "--host", PRO, code=1)
        self.assertEqual(r.err, "rex-crew: the native build failed\n")
        self.host("air.ts.net", result(UP_TO_DATE))
        r = self.fails("update", "--host", PRO, "--host", "air.ts.net", code=1)
        self.assertEqual(r.err, "rex-crew: the native build failed on 1 of 2\n")


@both_paths
class UpdateHereAndThereTest(UpdateGitCase):
    """--all-hosts, and --host local: this machine's update (the clone) with
    the others'."""

    def setUp(self):
        super().setUp()
        self.rex.remotes[PRO] = {"answers": {"do crew_update": result(UP_TO_DATE)}}

    def test_all_hosts_is_here_then_every_other(self):
        here = "rex-crew is up to date (%s, 0.4.4)" % self.short()
        self.env["REX_CREW_HOSTS"] = "local %s" % PRO
        r = self.update("--all-hosts")
        self.assertEqual(r.lines(), [here, "pro: rex-crew is up to date (ccccccc, 1)"])
        self.env["REX_CREW_HOSTS"] = "%s,local" % PRO
        r = self.update("--all-hosts", "--json")
        self.assertEqual([x.get("host") for x in r.json()], [None, PRO])

    def test_all_hosts_from_rex_hosts(self):
        self.rex.answers["hosts"] = {"hosts": [{"label": PRO}, {"label": "air.ts.net"}]}
        del self.env["REX_CREW_HOSTS"]
        r = self.update("--all-hosts", "--host", PRO, "--host", "local", code=1)
        self.assertEqual(r.lines()[1:], ["pro: rex-crew is up to date (ccccccc, 1)",
                                         "air: rex-crew not updated: air.ts.net: fake rex: "
                                         "air.ts.net: host unreachable"])
        self.assertEqual(r.err, "rex-crew: 1 of 3 update(s) didn't go through\n")

    def test_host_local_is_this_machine_alone(self):
        r = self.update("--host", "local", "--json")
        self.assertEqual(r.json()[0]["status"], "up to date")
        self.assertEqual(len(r.json()), 1)  # a list: a host was named
        self.assertEqual([c for c in self.rex_calls() if c["argv"][:1] == ["-S"]], [])

    def test_a_refusal_here_and_an_update_there(self):
        self.git(self.root, "checkout", "-q", "--detach")
        r = self.update("--host", "local", "--host", PRO, code=1)
        self.assertEqual(r.lines()[1:], ["pro: rex-crew is up to date (ccccccc, 1)"])
        self.assertTrue(r.lines()[0].startswith("rex-crew not updated: "), r.out)
        self.assertEqual(r.err, "rex-crew: 1 of 2 update(s) didn't go through\n")


@both_paths
class RestartIdleTest(UpdateGitCase, w.FakeTabCase):
    """--restart-idle after new skills came in: the crew members that are
    idle or done are restarted; the leader, busy members, plain shells and
    the pane running the update are left alone."""

    CREW = ("dev:claude", "rev:codex", "sh:shell")

    def setUp(self):
        super().setUp()
        self.crew_root = self.init_crew(crew=self.CREW)
        self.up()
        self.status("dev", [{"state": "idle", "updated_at": "1"}])
        self.status("rev", [{"state": "working", "updated_at": "1"}])
        self.skills()

    def skills(self, text="two\n"):
        """New skills upstream."""
        self.push("skills", {"skills/crew-lead/SKILL.md": text})

    def status(self, member, records, name="demo"):
        self.pane(member, name)["status"] = records

    def ran(self, name="demo"):
        return {m: len(self.pane(m, name)["ran"]) for m in ("leader",) + tuple(
            c.split(":")[0] for c in (self.CREW if name == "demo" else ("ann:claude",)))}

    def restart_idle(self, *args, cwd=None, **kw):
        return self.ok("update", "--restart-idle", *args, cwd=cwd or self.crew_root, **kw)

    def test_the_idle_ones_are_restarted(self):
        before = self.ran()
        r = self.restart_idle()
        self.assertEqual(r.lines()[1:], [RELOADED, "  relays: no new relay code",
                                         "  restarted idle members: demo/dev", LEFT_ALONE])
        after = self.ran()
        self.assertEqual({m: after[m] - before[m] for m in after},
                         {"leader": 0, "dev": 1, "rev": 0, "sh": 0})
        self.assertIn("claude", self.launched("dev")[0])

    def test_json_says_who_and_why_not(self):
        r = self.restart_idle("--json")
        self.assertEqual(r.json()["restarted"], [{"project": "demo", "name": "dev"}])
        self.assertEqual(r.json()["not_restarted"], [
            {"project": "demo", "name": "rev", "reason": "working"},
            {"project": "demo", "name": "sh", "reason": "a plain shell"}])

    def test_background_tasks_hold_a_restart(self):
        self.status("dev", claude("idle", None, "working"))
        r = self.restart_idle("--json")
        self.assertEqual(r.json()["restarted"], [])
        self.assertIn({"project": "demo", "name": "dev", "reason": "background tasks"},
                      r.json()["not_restarted"])
        self.skills("three\n")
        r = self.restart_idle()
        self.assertIn("  restarted idle members: none", r.lines())

    def test_not_the_pane_running_it(self):
        me = self.state("demo")["crew"]["dev"]["block_id"]
        r = self.restart_idle("--json", env={"REX_BLOCK": me})
        self.assertEqual(r.json()["restarted"], [])
        self.assertIn({"project": "demo", "name": "dev", "reason": "this pane"},
                      r.json()["not_restarted"])

    def test_done_is_quiet_too_and_odd_states_are_kept(self):
        self.status("dev", [{"state": "done", "updated_at": "1"}])
        self.status("rev", [{"state": "blocked", "msg": "a question", "updated_at": "1"}])
        r = self.restart_idle("--json")
        self.assertEqual(r.json()["restarted"], [{"project": "demo", "name": "dev"}])
        self.assertIn({"project": "demo", "name": "rev", "reason": "blocked"},
                      r.json()["not_restarted"])

    def test_a_closed_pane_isnt_running(self):
        self.status("rev", [{"state": "idle", "updated_at": "1"}])
        rev = self.state("demo")["crew"]["rev"]["block_id"]
        del self.fake_rex().blocks[rev]
        r = self.restart_idle("--json")
        self.assertIn({"project": "demo", "name": "rev", "reason": "not running"},
                      r.json()["not_restarted"])

    def test_every_project_with_all_projects(self):
        other = self.init_crew("other", crew=("ann:claude",))
        rex = self.fake_rex()  # a shell pane of its own: `up` goes by the pane's tab
        rex.block(rex.window(rex.session("side"), "side"), "term", block_id="block:side")
        self.ok("up", cwd=other, env={"REX_BLOCK": "block:side"})
        self.status("ann", [{"state": "idle", "updated_at": "1"}], name="other")
        r = self.restart_idle("--json", cwd=other)
        self.assertEqual(r.json()["restarted"], [{"project": "other", "name": "ann"}])
        self.skills("three\n")
        self.status("dev", [{"state": "idle", "updated_at": "1"}])
        self.status("ann", [{"state": "idle", "updated_at": "1"}], name="other")
        r = self.restart_idle("--all-projects", "--json", cwd=self.path())
        self.assertEqual(r.json()["restarted"], [{"project": "demo", "name": "dev"},
                                                 {"project": "other", "name": "ann"}])

    def test_no_current_project_is_a_note(self):
        # The update itself went through.
        r = self.restart_idle(cwd=self.path())
        notes = [line for line in r.lines() if line.startswith("  note: ")]
        self.assertEqual(len(notes), 1, r.out)
        self.assertTrue(notes[0].startswith("  note: restarting idle members failed: "), notes)
        self.assertNotIn("restarted idle members", r.out)
        self.assertIn(LEFT_ALONE, r.lines())

    def test_without_new_skills_nobody_is_restarted(self):
        self.update()  # the skills, without --restart-idle
        self.push("code")  # bin/rex-crew only
        before = self.ran()
        r = self.restart_idle("--json")
        self.assertNotIn("restarted", r.json())
        self.assertEqual(self.ran(), before)
