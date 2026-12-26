"""`overview`: every crew project and its state, this machine's and (with
--all-hosts) each host's, as phase 1 ports it (docs/design/rust-port.md row 1).
The exact lines and JSON rows are pinned here; slow, dead, older and
look-alike hosts come from the fake Rex's remotes, and the stale rows from
overview-hosts.json."""

import json
import os
import time

from cli.harness import CliCase
from cli.test_background_tasks import screen

NOW = 1767323045.0  # the virtual clock
DAY = 86400


def line(name, host, text):
    return "%-20s %-14s %s" % (name, host, text)


def crew_line(names):
    return line("", "", "crew: " + ", ".join(names))


class OverviewCase(CliCase):

    def setUp(self):
        super().setUp()
        self.virtual_clock()
        self.rex = self.fake_rex()

    def tab(self, name, states):
        """An open tab for name, its panes in these states."""
        blocks = self.crew_tab(name)
        for member, state in states.items():
            self.rex.blocks[blocks[member]]["status"] = [{"state": state, "updated_at": "1"}]
        return blocks

    def window_of(self, blocks):
        return self.rex.blocks[blocks["leader"]]["window_id"]

    def snapshot(self, name, window_id, states):
        self.write_json(os.path.join(self.state_home, "projects", name + ".status.json"),
                        {"at": "2026-01-02T03:04:05Z", "time": NOW, "window_id": window_id,
                         "outbox": 0, "mail": 0,
                         "members": [{"name": n, "agent": "claude", "state": s, "msg": None,
                                      "pending": 0} for n, s in states.items()]})

    def mail(self, name, n):
        root = os.path.join(self.work, name)
        for i in range(n):
            self.ok("report", "--from", "dev", "note %d" % i, cwd=root)

    def overview(self, *args, **env):
        return self.ok("overview", *args, env=env)

    def cache_path(self):
        return os.path.join(self.state_home, "overview-hosts.json")


class LocalOverviewTest(OverviewCase):

    def test_no_projects(self):
        self.assertEqual(self.overview().out,
                         "no projects yet; run `rex-crew init` in a project root\n")
        self.assertEqual(self.overview("--json").json(), [])

    def test_states_groups_and_order(self):
        for name in ("alpha", "beta", "delta", "eps", "gamma", "zeta"):
            self.init_crew(name, crew=("dev:claude", "rev:claude", "ops:claude"))
        # alpha: the relay's snapshot of its tab; the leader is blocked.
        a = self.tab("alpha", {"leader": "idle", "dev": "idle", "rev": "idle", "ops": "idle"})
        self.snapshot("alpha", self.window_of(a), {"leader": "blocked", "dev": "running",
                                                   "rev": "shell", "ops": "-"})
        # beta: no snapshot, so Rex is asked. The leader isn't counted, but
        # its "working" makes the group.
        self.tab("beta", {"leader": "working", "dev": "working", "rev": "idle", "ops": "error"})
        # eps: a snapshot of another (older) tab: Rex is asked.
        self.tab("eps", {"leader": "idle", "dev": "working", "rev": "idle", "ops": "idle"})
        self.snapshot("eps", "window:old", {"leader": "blocked", "dev": "blocked"})
        # zeta: open and quiet.
        self.tab("zeta", {"leader": "idle", "dev": "done", "rev": "idle", "ops": "stopped"})
        # gamma: closed, with mail waiting; delta: closed.
        self.mail("gamma", 2)
        self.mail("zeta", 1)
        crew = ["dev", "rev", "ops"]
        self.assertEqual(self.overview().lines(), [
            line("alpha", "local", "leader blocked · 1 working · 1 idle"), crew_line(crew),
            line("beta", "local", "1 working · 1 idle · 1 error"), crew_line(crew),
            line("gamma", "local", "closed · ✉ 2"), crew_line(crew),
            line("zeta", "local", "1 done · 1 idle · 1 stopped · ✉ 1"), crew_line(crew),
            line("eps", "local", "1 working · 2 idle"), crew_line(crew),
            line("delta", "local", "closed"), crew_line(crew)])

    def test_a_mailbox_it_cant_read_is_no_mail(self):
        # It was a traceback (IsADirectoryError from unread_mail_count).
        self.init_crew("alpha")
        self.init_crew("beta")
        self.mail("beta", 1)
        os.makedirs(os.path.join(self.state_home, "projects", "alpha.mail.jsonl"))
        self.assertEqual(self.overview().lines(), [
            line("beta", "local", "closed · ✉ 1"), crew_line(["dev", "rev"]),
            line("alpha", "local", "closed"), crew_line(["dev", "rev"])])

    def test_json_rows(self):
        root = self.init_crew("alpha")
        self.tab("alpha", {"leader": "working", "dev": "idle", "rev": "blocked"})
        self.mail("alpha", 1)
        row, = self.overview("--json").json()
        self.assertEqual(row, {
            "name": "alpha", "root": root, "kind": "home", "crew": ["dev", "rev"], "tab": True,
            "counts": {"idle": 1, "blocked": 1}, "mail": 1, "leader": "working",
            "host": None, "host_name": "local", "label": "alpha · local",
            "group": "attention", "text": "1 blocked · 1 idle · ✉ 1", "tasks": 0,
            "members": [{"name": "leader", "state": "working", "tasks": []},
                        {"name": "dev", "state": "idle", "tasks": []},
                        {"name": "rev", "state": "blocked", "tasks": []}]})

    def side_work(self, block):
        self.rex.blocks[block]["status"] = [
            {"state": "idle", "app": "claude-code", "updated_at": "2026-01-02T03:04:04Z"},
            {"id": "b5deyikff", "state": "working", "app": "claude-code", "title": "Run it",
             "updated_at": "2026-01-02T03:03:20Z"},
            {"id": "a8f6dcb1eee07e677", "state": "working", "app": "claude-code",
             "title": "Map the parser", "updated_at": "2026-01-02T02:44:05Z"}]

    TREE = ["  leader             idle",
            "  dev                idle",
            "    subagent  Map the parser  20m",
            "    shell     Run it  45s",
            "  rev                working"]

    def test_side_work(self):
        self.init_crew("alpha")
        self.init_crew("beta")
        blocks = self.tab("alpha", {"leader": "idle", "dev": "idle", "rev": "working"})
        self.side_work(blocks["dev"])
        text = "1 working · 1 idle · 2 tasks"
        # By default only the count.
        self.assertEqual(self.overview().lines(), [
            line("alpha", "local", text), crew_line(["dev", "rev"]),
            line("beta", "local", "closed"), crew_line(["dev", "rev"])])
        # --tasks: crew > member > task; a closed crew has no members to ask.
        tree = [line("alpha", "local", text)] + self.TREE + [
            line("beta", "local", "closed"), crew_line(["dev", "rev"])]
        self.assertEqual(self.overview("--tasks").lines(), tree)
        # With the snapshot `status` and the relay write, too: it has the
        # count, and Rex is asked for the titles, of dev alone.
        self.ok("-p", "alpha", "status")
        self.assertEqual(self.overview("--tasks").lines(), tree)
        def asked():
            return len([c for c in self.rex_calls() if "program_status" in c["argv"]])
        before = asked()
        self.assertEqual(self.overview().lines()[0], line("alpha", "local", text))
        self.assertEqual(asked(), before)
        row = json.loads(self.overview("--json").out)[0]
        self.assertEqual(asked(), before + 1)
        self.assertEqual(row["members"][1]["tasks"], [
            {"id": "a8f6dcb1eee07e677", "title": "Map the parser", "kind": "subagent",
             "since": "2026-01-02T02:44:05Z", "elapsed": "20m"},
            {"id": "b5deyikff", "title": "Run it", "kind": "shell",
             "since": "2026-01-02T03:03:20Z", "elapsed": "45s"}])
        # Rex doesn't answer for it: what the snapshot has.
        self.rex.blocks[blocks["dev"]]["fails"] = ["program_status"]
        self.assertEqual(self.overview("--tasks").lines()[:5], [
            line("alpha", "local", text)] + self.TREE[:2] + [
            "    subagent  (no title)", "    shell     (no title)"])

    def test_a_count_from_the_screen(self):
        # No task records (an older Claude Code): a waiting restart has the
        # count from its screen, and every form of overview says the same.
        self.init_crew("alpha")
        blocks = self.tab("alpha", {"leader": "idle", "dev": "idle", "rev": "working"})
        dev = self.rex.blocks[blocks["dev"]]
        dev["status"] = [{"state": "idle", "app": "claude-code"}]
        dev["vt"] = screen("22-claude-idle-three-shells.vt")
        self.edit_state("alpha", lambda st: st.update(recrew_pending={
            "dev": {"action": "restart"}}))
        text = "1 working · 1 idle · 3 tasks"
        for snapshot in (False, True):
            with self.subTest(snapshot=snapshot):
                if snapshot:
                    self.ok("-p", "alpha", "status")
                self.assertEqual(self.overview().lines()[0], line("alpha", "local", text))
                self.assertEqual(self.overview("--tasks").lines(), [
                    line("alpha", "local", text), "  leader             idle",
                    "  dev                idle", "  rev                working"])
                row, = json.loads(self.overview("--json").out)
                self.assertEqual((row["tasks"], row["text"]), (3, text))

    def test_a_repo_crew_and_one_whose_config_is_gone(self):
        repo = self.project_dir("repo")
        self.ok("init", "--name", "repo", "--crew", "dev:claude", "--in-repo", cwd=repo)
        gone = self.project_dir("gone")
        self.ok("init", "--name", "gone", "--crew", "dev:claude", "--in-repo", cwd=gone)
        os.remove(os.path.join(gone, ".rex-crew", "crew.json"))
        rows = self.overview("--json").json()
        self.assertEqual([(r["name"], r["kind"], r["text"]) for r in rows],
                         [("repo", "repo", "closed")])

    def test_rex_out_of_reach_shows_every_tab_closed(self):
        # A rex that fails, and one that can't run at all: a REX_BIN naming a
        # file that's gone (a traceback before 1-2b), not executable, a folder.
        self.init_crew("alpha")
        self.tab("alpha", {"leader": "working"})
        noexec = self.path("noexec")
        with open(noexec, "w") as f:
            f.write("")
        for rex in ("/usr/bin/false", self.path("gone"), noexec, self.work):
            with self.subTest(rex=rex):
                r = self.ok("overview", env={"REX_BIN": rex})
                self.assertEqual(r.lines()[0], line("alpha", "local", "closed"))


class RexThatCantRunTest(CliCase):
    """Commands that need Rex say so in one line when REX_BIN can't run."""

    def test_one_line_error(self):
        root = self.init_crew()
        gone = self.path("gone")
        for args, why in ((["status"], "No such file or directory"),):
            with self.subTest(args=args):
                r = self.run_cli(*args, cwd=root, env={"REX_BIN": gone})
                self.assertEqual((r.code, r.out, r.err),
                                 (1, "", "rex-crew: can't run rex at %s: %s\n" % (gone, why)))
        r = self.run_cli("status", cwd=root, env={"REX_BIN": self.work})
        self.assertEqual(r.err, "rex-crew: can't run rex at %s: Permission denied\n" % self.work)


class HostsOverviewTest(OverviewCase):
    """--all-hosts, the hosts from REX_CREW_HOSTS."""

    ROWS = [{"name": "api", "root": "/srv/api", "kind": "repo", "crew": ["dev"], "tab": True,
             "counts": {"working": 1}, "mail": 0, "leader": "idle",
             # what the host's own overview added: recomputed here
             "host": None, "host_name": "local", "label": "api · local", "group": "idle",
             "text": "stale text"},
            {"name": "ml", "root": "/srv/ml", "kind": "home", "crew": ["trainer", "eval"],
             "tab": False, "counts": {}, "mail": 3, "leader": None}]

    def setUp(self):
        super().setUp()
        self.init_crew("demo")

    def remote(self, host, answers):
        self.rex.remotes[host] = {"answers": answers}

    def hosts(self, *hosts, budget=None, args=("overview",)):
        argv = list(args) + ["--all-hosts"] + (["--budget", str(budget)] if budget else [])
        return self.run_cli(*argv, env={"REX_CREW_HOSTS": " ".join(hosts)})

    def test_a_host_that_answers(self):
        self.remote("new.ts.net", {"do crew_overview": {"host_id": "h-new",
                                                        "overview": json.dumps(self.ROWS)}})
        r = self.hosts("new.ts.net")
        self.assertEqual(r.code, 0, r.err)
        self.assertEqual(r.lines(), [
            line("ml", "new", "closed · ✉ 3"), crew_line(["trainer", "eval"]),
            line("api", "new", "1 working"), crew_line(["dev"]),
            line("demo", "local", "closed"), crew_line(["dev", "rev"])])
        api = [x for x in self.hosts("new.ts.net", args=("overview", "--json")).json()
               if x["name"] == "api"][0]
        self.assertEqual((api["host"], api["host_name"], api["label"], api["stale"],
                          api["host_order"], api["group"]),
                         ("new.ts.net", "new", "api · new", False, 1, "working"))
        # The answer is kept for when the host doesn't answer: the fields
        # overview uses (the host's own labels and text are recomputed).
        keep = ("name", "root", "kind", "crew", "tab", "counts", "mail", "leader")
        self.assertEqual(self.read_json(self.cache_path()),
                         {"new.ts.net": {"at": NOW, "rows": [{k: r[k] for k in keep}
                                                             for r in self.ROWS]}})
        self.assertEqual([c["argv"] for c in self.rex_calls() if "-S" in c["argv"]][0],
                         ["-S", "new.ts.net", "--timeout", "1.5s", "do", "crew_overview",
                          "--origin", "api", "--json"])

    def test_a_hosts_side_work(self):
        members = [{"name": "leader", "state": "idle", "tasks": []},
                   {"name": "de\x1bv", "state": "working", "tasks": [
                       {"title": "Train\nit", "kind": "shell", "since": "2026-01-02T01:04:05Z"},
                       "junk", {"title": 5}]},
                   {"state": "idle"}, 7]
        self.remote("new.ts.net", {"do crew_overview": {"host_id": "h-new", "overview": [
            {"name": "ml", "crew": ["dev"], "tab": True, "counts": {"working": 1},
             "leader": "idle", "tasks": 2, "members": members}]}})
        r = self.hosts("new.ts.net", args=("overview", "--tasks"))
        self.assertEqual(r.lines()[:5], [
            line("ml", "new", "1 working · 2 tasks"),
            "  leader             idle",
            "  de v               working",
            "    shell     Train it  2h00m",
            "    task      (no title)"])
        # Kept for when the host is away: only how many.
        row, = self.read_json(self.cache_path())["new.ts.net"]["rows"]
        self.assertEqual(row["tasks"], 2)
        self.assertNotIn("members", row)

    def test_answers_in_other_shapes(self):
        self.remote("a.ts.net", {"do crew_overview": {"host_id": "h-a", "overview": self.ROWS}})
        self.remote("b.ts.net", {"do crew_overview": {"host_id": "h-b", "overview": {}}})
        self.remote("c.ts.net", {"do crew_overview": {"overview": [{"name": "x", "tab": True},
                                                                  {"tab": True}, "junk"]}})
        r = self.hosts("a.ts.net", "b.ts.net", "c.ts.net")
        self.assertEqual([l for l in r.lines() if not l.lstrip().startswith("crew:")], [
            line("ml", "a", "closed · ✉ 3"),
            line("api", "a", "1 working"),
            line("x", "c", "open"),
            line("demo", "local", "closed")])

    def test_an_older_host_lists_its_projects_plain(self):
        self.remote("old.ts.net", {
            "do crew_overview": {"code": 1, "err": "error: no action named crew_overview"},
            "do crew_projects": {"host_id": "h-old", "projects": [
                {"name": "p-open", "tab": {"window_id": "w"}, "crew": ["a"]},
                {"name": "p-closed", "tab": None},
                {"name": "p-unknown"},
                {"name": "p-gone", "config": False}]}})
        r = self.hosts("old.ts.net")
        self.assertEqual(r.lines(), [
            line("p-open", "old", "open"), crew_line(["a"]),
            line("p-unknown", "old", "tab unknown"),
            line("demo", "local", "closed"), crew_line(["dev", "rev"]),
            line("p-closed", "old", "closed")])
        self.assertEqual([c["argv"][4:] for c in self.rex_calls() if "-S" in c["argv"]],
                         [["do", "crew_overview", "--origin", "api", "--json"],
                          ["do", "crew_projects", "--origin", "api", "--json",
                           "--args", '{"tabs": true}']])

    def test_this_machine_under_another_name_is_left_out(self):
        self.remote("self.ts.net", {"do crew_overview": {"host_id": "fake-host",
                                                         "overview": self.ROWS}})
        self.assertEqual(self.hosts("self.ts.net").lines(), [
            line("demo", "local", "closed"), crew_line(["dev", "rev"])])
        self.assertFalse(os.path.exists(self.cache_path()))
        # "local" (and "") in the list is this machine too: never asked.
        self.assertEqual(self.hosts("local").lines()[0], line("demo", "local", "closed"))

    def test_a_dead_host_without_a_last_answer(self):
        r = self.hosts("gone.ts.net")
        self.assertEqual(r.lines(), [line("demo", "local", "closed"), crew_line(["dev", "rev"]),
                                     line("gone", "gone", "host not answering")])
        row = self.hosts("gone.ts.net", args=("overview", "--json")).json()[1]
        self.assertEqual(row, {"name": "gone", "error": "host not answering",
                               "why": "gone.ts.net: fake rex: gone.ts.net: host unreachable", "crew": [],
                               "host": "gone.ts.net", "host_name": "gone",
                               "label": "gone · gone", "host_order": 1, "group": "host",
                               "text": "host not answering"})

    def test_a_dead_host_shows_its_last_answer_for_a_week(self):
        for age, stale in ((0, True), (7 * DAY - 1, True), (7 * DAY, False), (-1, False)):
            with self.subTest(age=age):
                cache = {"gone.ts.net": {"at": NOW - age, "rows": self.ROWS},
                         "other.ts.net": {"at": 1, "rows": []}}
                self.write_json(self.cache_path(), cache)
                rows = self.hosts("gone.ts.net", args=("overview", "--json")).json()
                gone = [(r["name"], r["text"], r.get("stale"), r.get("stale_why"))
                        for r in rows if r["host"]]
                why = "gone.ts.net: fake rex: gone.ts.net: host unreachable"
                if stale:
                    self.assertEqual(gone, [("ml", "closed · ✉ 3 (stale)", True, why),
                                            ("api", "1 working (stale)", True, why)])
                else:
                    self.assertEqual(gone, [("gone", "host not answering", None, None)])
                self.assertEqual(self.read_json(self.cache_path()), cache)  # left alone

    def test_a_slow_host_is_cut_off_at_the_budget(self):
        self.remote("slow.ts.net", {"do crew_overview": {
            "sleep": 3, "then": {"host_id": "h-slow", "overview": self.ROWS}}})
        self.remote("fast.ts.net", {"do crew_overview": {"host_id": "h-fast",
                                                         "overview": [self.ROWS[0]]}})
        started = time.monotonic()
        rows = self.hosts("slow.ts.net", "fast.ts.net", budget=0.5,
                          args=("overview", "--json")).json()
        self.assertNotIn(["hosts", "--json"], [c["argv"] for c in self.rex_calls()])
        self.assertLess(time.monotonic() - started, 2.5)  # never waits for it
        self.assertEqual([(r["name"], r["host_name"], r["text"], r.get("why")) for r in rows], [
            ("api", "fast", "1 working", None),
            ("demo", "local", "closed", None),
            ("slow", "slow", "host not answering", "slow.ts.net: no answer within 0.5s")])
        self.assertEqual(list(self.read_json(self.cache_path())), ["fast.ts.net"])

    def test_slow_hosts_share_one_budget_and_show_their_last_answer(self):
        for h in ("a", "b"):
            self.remote(h + ".ts.net", {"do crew_overview": {
                "host_id": "h-" + h, "overview": [dict(self.ROWS[0], name=h + "-proj")]}})
        self.hosts("a.ts.net", "b.ts.net")  # both answer: kept
        for h in ("a", "b", "c"):
            self.remote(h + ".ts.net", {"do crew_overview": {
                "sleep": 3, "then": {"host_id": "h-" + h, "overview": []}}})
        started = time.monotonic()
        rows = self.hosts("a.ts.net", "b.ts.net", "c.ts.net", budget=0.3,
                          args=("overview", "--json")).json()
        self.assertLess(time.monotonic() - started, 2.5)  # one budget, not one each
        self.assertEqual([(r["name"], r["host_name"], r["text"], r.get("stale_why"))
                          for r in rows], [
            ("a-proj", "a", "1 working (stale)", "a.ts.net: no answer within 0.3s"),
            ("b-proj", "b", "1 working (stale)", "b.ts.net: no answer within 0.3s"),
            ("demo", "local", "closed", None),
            ("c", "c", "host not answering", None)])  # after every crew

    def test_other_host_errors_dont_fall_back(self):
        self.remote("h.ts.net", {"do crew_overview": {"code": 1,
                                                      "err": "error: connection refused"}})
        rows = self.hosts("h.ts.net", args=("overview", "--json")).json()
        self.assertEqual([(r["name"], r["text"], r.get("why")) for r in rows if r["host"]],
                         [("h", "host not answering", "h.ts.net: connection refused")])
        self.assertEqual([c["argv"][4:6] for c in self.rex_calls() if "-S" in c["argv"]],
                         [["do", "crew_overview"]])  # crew_projects isn't asked

    def test_answers_that_arent_overviews(self):
        for answer, why in (
                ({"host_id": "h", "overview": "not json"},
                 "bad.ts.net: crew_overview returned something that isn't JSON"),
                ({"host_id": "h", "overview": 7}, "bad.ts.net: unexpected answer from crew_overview"),
                ([1], "bad.ts.net: unexpected answer from crew_overview"),
                ({"code": 1, "err": "error: boom\nmore"}, "bad.ts.net: boom"),
                ({"code": 0, "out": "nope"},
                 "bad.ts.net: crew_overview returned something that isn't JSON")):
            with self.subTest(answer=answer):
                self.remote("bad.ts.net", {"do crew_overview": answer})
                row = self.hosts("bad.ts.net", args=("overview", "--json")).json()[-1]
                self.assertEqual((row["text"], row["why"]), ("host not answering", why))

    def test_the_hosts_come_from_rex_hosts_without_the_override(self):
        self.remote("a.ts.net", {"do crew_overview": {"host_id": "h-a", "overview": []}})
        self.rex.answers["hosts"] = {"hosts": [
            {"host": {"label": "b.ts.net"}, "from": "home"},  # Rex 1.0 nests each host
            {"label": "a.ts.net"}, {"label": "a.ts.net"}, {"label": ""}, "junk"]}
        rows = self.run_cli("overview", "--all-hosts", "--budget", "0.7", "--json",
                            env={"REX_CREW_HOSTS": None}).json()
        self.assertEqual([(r["name"], r.get("why")) for r in rows], [
            ("demo", None), ("b", "b.ts.net: fake rex: b.ts.net: host unreachable")])
        self.assertIn(["hosts", "--json"], [c["argv"] for c in self.rex_calls()])
        asked = sorted(c["argv"][1] for c in self.rex_calls() if c["argv"][:1] == ["-S"])
        self.assertEqual(asked, ["a.ts.net", "b.ts.net"])
        self.assertEqual([c["argv"][2:4] for c in self.rex_calls() if c["argv"][:1] == ["-S"]],
                         [["--timeout", "0.7s"]] * 2)

    def test_rex_hosts_failing_means_no_hosts(self):
        for answer in ({"code": 1, "err": "boom"}, {"code": 0, "out": "not json"}, [1]):
            with self.subTest(answer=answer):
                self.rex.answers["hosts"] = answer
                r = self.run_cli("overview", "--all-hosts", env={"REX_CREW_HOSTS": None})
                self.assertEqual(r.lines(), [line("demo", "local", "closed"),
                                             crew_line(["dev", "rev"])])

    def test_columns_pad_by_characters_and_long_names_push_on(self):
        # %-20s and %-14s count code points, not terminal columns.
        long_host = "a-really-long-hostname.ts.net"
        self.remote(long_host, {"do crew_overview": {"host_id": "h", "overview": [
            {"name": "프로젝트", "tab": True, "counts": {"idle": 1}, "crew": ["개발"]},
            {"name": "a-project-name-over-twenty", "tab": True, "counts": {"idle": 2}}]}})
        self.assertEqual(self.hosts(long_host).out.splitlines()[:3], [
            "a-project-name-over-twenty a-really-long-hostname 2 idle",
            "프로젝트                 a-really-long-hostname 1 idle",
            "                                    crew: 개발"])

    BROKEN = ["junk", None, {"tab": True}, {"name": 5}, {"name": ""},
              {"name": "odd", "root": 7, "kind": ["x"], "crew": [1, "a", None], "tab": 1,
               "counts": {"working": "2", "idle": 1, "done": True, "blocked": 1.5},
               "mail": "2", "leader": 3, "plain": "yes", "extra": {"x": 1}},
              {"name": "zz", "crew": "a,b", "counts": [1], "mail": True, "tab": "no"}]
    CLEAN = [{"name": "odd", "root": None, "kind": None, "crew": ["a"], "tab": True,
              "counts": {"idle": 1}, "mail": 0, "leader": None},
             {"name": "zz", "root": None, "kind": None, "crew": [], "tab": True,
              "counts": {}, "mail": 0, "leader": None}]

    def test_rows_of_the_wrong_shape_are_cleaned_up(self):
        # Another host's rex-crew may be older, newer or broken: a row
        # without a name goes, a field of the wrong type is left out.
        self.remote("odd.ts.net", {"do crew_overview": {"host_id": "h", "overview": self.BROKEN}})
        r = self.hosts("odd.ts.net")
        self.assertEqual(r.lines()[:4], [line("odd", "odd", "1 idle"), crew_line(["a"]),
                                         line("zz", "odd", "open"),
                                         line("demo", "local", "closed")])
        self.assertEqual(self.read_json(self.cache_path())["odd.ts.net"]["rows"], self.CLEAN)

    def test_a_cache_of_the_wrong_shape_is_never_shown(self):
        why = "gone.ts.net: fake rex: gone.ts.net: host unreachable"
        for entry, shown in (
                ("x", []), ([], []), ({"rows": []}, []), ({"at": "soon", "rows": []}, []),
                ({"at": str(NOW), "rows": self.ROWS}, []), ({"at": True, "rows": []}, []),
                ({"at": None, "rows": []}, []), ({"at": NOW, "rows": 5}, []),
                ({"at": NOW, "rows": {}}, []), ({"at": NOW, "rows": "ab"}, []),
                ({"at": NOW - 5, "rows": self.BROKEN}, ["odd", "zz"]),
                ({"at": int(NOW), "rows": []}, None)):
            with self.subTest(entry=entry):
                self.write_json(self.cache_path(), {"gone.ts.net": entry})
                rows = [r for r in self.hosts("gone.ts.net", args=("overview", "--json")).json()
                        if r["host"]]
                if shown is None:  # a list it kept, with nothing in it
                    self.assertEqual(rows, [])
                elif shown:
                    self.assertEqual([(r["name"], r["stale"], r["stale_why"]) for r in rows],
                                     [(n, True, why) for n in shown])
                else:
                    self.assertEqual([(r["name"], r["text"]) for r in rows],
                                     [("gone", "host not answering")])

    def test_a_cache_that_isnt_a_json_object_is_no_cache(self):
        # Our own cache, best effort: the dead host's row, and the next good
        # answer rewrites the file.
        self.remote("new.ts.net", {"do crew_overview": {"host_id": "h-new",
                                                        "overview": [self.ROWS[0]]}})
        for text in (b"{nope", b"[1]", b'{"x": "\xff"}'):  # the last isn't UTF-8
            with self.subTest(text=text):
                with open(self.cache_path(), "wb") as f:
                    f.write(text)
                r = self.hosts("gone.ts.net")
                self.assertEqual((r.code, r.err), (0, ""))
                self.assertEqual(r.lines()[-1], line("gone", "gone", "host not answering"))
                with open(self.cache_path(), "rb") as f:
                    self.assertEqual(f.read(), text)  # nothing new to write
                r = self.hosts("new.ts.net", "gone.ts.net")
                self.assertEqual(r.lines()[0], line("api", "new", "1 working"))
                self.assertEqual(list(self.read_json(self.cache_path())), ["new.ts.net"])

    def test_hosts_sort_by_group_then_host_order(self):
        self.remote("b.ts.net", {"do crew_overview": {"host_id": "h-b", "overview": [
            {"name": "b-attn", "tab": True, "counts": {"blocked": 1}},
            {"name": "b-idle", "tab": True, "counts": {"idle": 1}}]}})
        self.remote("a.ts.net", {"do crew_overview": {"host_id": "h-a", "overview": [
            {"name": "a-attn", "tab": True, "leader": "error"},
            {"name": "a-work", "tab": True, "leader": "working"}]}})
        self.tab("demo", {"leader": "working"})
        rows = self.hosts("b.ts.net", "a.ts.net", "x.ts.net",
                          args=("overview", "--json")).json()
        self.assertEqual([(r["name"], r["group"]) for r in rows], [
            ("b-attn", "attention"), ("a-attn", "attention"), ("demo", "working"),
            ("a-work", "working"), ("b-idle", "idle"), ("x", "host")])
        self.assertEqual([r["text"] for r in rows][:2], ["1 blocked", "leader error"])
