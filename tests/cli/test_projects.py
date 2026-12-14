"""`projects`: this machine's crews, and with --host/--all-hosts each host's,
line for line and row for row, as phase 2 ports it (docs/design/rust-port.md
row 2). Other hosts are the fake Rex's remotes: dead, slow, older, this
machine under another name, and ones that answer rows of another shape.
Converted from ProjectsCommandTest, AllHostRowsTest, HostProjectsTest,
ParseRemoteProjectsTest, HostActionTest and RexHostsTest."""

import json
import os
import time
import unittest

from cli.harness import CliCase, both_paths

NONE_YET = "no projects yet; run `rex-crew init` in a project root\n"


def local_lines(name, kind, root, crew, path, flag=""):
    return ["%-20s %-4s %s  crew: %s%s" % (name, kind, root, ", ".join(crew) or "-", flag),
            "%-20s      defined in %s" % ("", path)]


def host_line(name, host, kind, root, crew, flag=""):
    return "%-20s %-16s %-4s %s  crew: %s%s" % (name, host, kind, root,
                                                ", ".join(crew) or "-", flag)


class ProjectsCase(CliCase):

    def updated(self, name, at):
        """The project's state says it was last updated at `at`."""
        self.edit_state(name, lambda s: s.update(updated_at=at))

    def remote(self, host, answer, **more):
        self.fake_rex().remotes[host] = {"answers": dict({"do crew_projects": answer}, **more)}

    def projects(self, *args, hosts=None, **kw):
        env = {} if hosts is None else {"REX_CREW_HOSTS": " ".join(hosts)}
        return self.ok("projects", *args, env=env, **kw)

    def host_calls(self):
        """The calls to other hosts and whoami, sorted: they run at once."""
        return sorted(c["argv"] for c in self.rex_calls())


@both_paths
class LocalProjectsTest(ProjectsCase):

    def test_no_projects(self):
        self.assertEqual(self.projects().out, NONE_YET)
        self.assertEqual(self.projects("--json").out, "[]\n")
        self.assertEqual(self.rex_calls(), [])

    def test_home_and_repo_crews_newest_first(self):
        demo = self.init_crew()
        repo = self.project_dir("rp")
        self.ok("init", "--in-repo", "--name", "rp", "--crew", "solo:shell", cwd=repo)
        empty = self.init_crew("a-crew-with-a-name-past-20", crew=())
        never = self.init_crew("never-up")  # no state: last, by name order among those
        self.updated("demo", "2026-01-01T00:00:00Z")
        self.updated("rp", "2026-02-01T00:00:00Z")
        self.updated("a-crew-with-a-name-past-20", "2026-01-15T00:00:00Z")
        repo_path = os.path.join(repo, ".rex-crew", "crew.json")
        r = self.projects()
        self.assertEqual(r.lines(),
                         local_lines("rp", "repo", repo, ["solo"], repo_path) +
                         local_lines("a-crew-with-a-name-past-20", "home", empty, [],
                                     self.home_crew_path("a-crew-with-a-name-past-20")) +
                         local_lines("demo", "home", demo, ["dev", "rev"],
                                     self.home_crew_path("demo")) +
                         local_lines("never-up", "home", never, ["dev", "rev"],
                                     self.home_crew_path("never-up")))
        self.assertEqual(r.err, "")
        rows = self.projects("--json")
        self.assertEqual(rows.json(), [
            {"name": "rp", "root": repo, "config": True, "crew": ["solo"], "kind": "repo",
             "config_path": repo_path, "updated_at": "2026-02-01T00:00:00Z"},
            {"name": "a-crew-with-a-name-past-20", "root": empty, "config": True, "crew": [],
             "kind": "home", "config_path": self.home_crew_path("a-crew-with-a-name-past-20"),
             "updated_at": "2026-01-15T00:00:00Z"},
            {"name": "demo", "root": demo, "config": True, "crew": ["dev", "rev"],
             "kind": "home", "config_path": self.home_crew_path("demo"),
             "updated_at": "2026-01-01T00:00:00Z"},
            {"name": "never-up", "root": never, "config": True, "crew": ["dev", "rev"],
             "kind": "home", "config_path": self.home_crew_path("never-up"),
             "updated_at": None}])
        # As Python prints it: indent 2, keys in this order.
        self.assertTrue(rows.out.startswith('[\n  {\n    "name": "rp",\n    "root": '), rows.out)
        self.assertTrue(rows.out.endswith('    "updated_at": null\n  }\n]\n'), rows.out)
        self.assertEqual(self.rex_calls(), [])

    def test_a_crew_whose_config_is_gone_or_broken(self):
        gone = self.project_dir("gone")
        self.ok("init", "--in-repo", "--name", "gone", cwd=gone)
        gone_path = os.path.join(gone, ".rex-crew", "crew.json")
        os.remove(gone_path)
        broken = self.init_crew("broken")
        with open(self.home_crew_path("broken"), "w") as f:
            f.write('{"crew": [{"name": "Bad Name"}], "root": "%s"}' % broken)
        notjson = self.init_crew("notjson")
        with open(self.home_crew_path("notjson"), "w") as f:
            f.write("{nope")
        self.assertEqual(self.projects().lines(),
                         local_lines("broken", "home", broken, [],
                                     self.home_crew_path("broken"), "  (config missing)") +
                         local_lines("gone", "repo", gone, [], gone_path,
                                     "  (config missing)") +
                         local_lines("notjson", "home", "", [],
                                     self.home_crew_path("notjson"), "  (config missing)"))
        rows = {r["name"]: r for r in self.projects("--json").json()}
        self.assertEqual([(r["config"], r["crew"], r["root"]) for r in
                          (rows["broken"], rows["gone"], rows["notjson"])],
                         [(False, [], broken), (False, [], gone), (False, [], "")])

    def test_non_ascii_stays_as_it_is(self):
        root = os.path.join(self.work, "프로젝트 ✓")
        os.makedirs(root)
        self.ok("init", "--name", "uni", "--root", root)
        r = self.projects("--json")
        self.assertIn('"root": "%s"' % root, r.out)
        self.assertEqual(self.projects().lines()[0],
                         "%-20s %-4s %s  crew: -" % ("uni", "home", root))

    def test_tabs(self):
        self.init_crew()
        self.init_crew("closed")
        self.updated("closed", "2026-01-01T00:00:00Z")
        b = self.crew_tab()
        self.updated("demo", "2026-02-01T00:00:00Z")
        rex = self.fake_rex()
        window = rex.blocks[b["leader"]]["window_id"]
        session = rex.windows[window]["session_id"]
        rows = self.projects("--tabs", "--json").json()
        self.assertEqual([(r["name"], r["tab"]) for r in rows], [
            ("demo", {"session_id": session, "window_id": window,
                      "blocks": sorted(b.values())}),
            ("closed", None)])
        self.assertEqual(list(rows[0]), ["name", "root", "config", "crew", "kind",
                                         "config_path", "updated_at", "tab"])
        # Rex is read, never written to; the text is the same with --tabs.
        calls = [c["argv"] for c in self.rex_calls()]
        self.assertEqual({tuple(c[:2]) for c in calls}, {("api", "call")})
        self.assertEqual({a for c in calls for a in c if a.startswith("session.")},
                         {"session.list", "session.list_blocks"})
        self.assertEqual(self.projects("--tabs").out, self.projects().out)

    def test_tabs_with_rex_out_of_reach(self):
        self.init_crew()  # the guard rex: no server answers
        r = self.projects("--tabs", "--json")
        self.assertEqual([(x["name"], x["tab"]) for x in r.json()], [("demo", None)])
        self.assertEqual(r.err, "")

    def test_usage_errors(self):
        # A word or option it doesn't have is the top parser's error; a
        # missing value is its own.
        for args, usage in ((["extra"], "usage: rex-crew [-h]"),
                            (["--nope"], "usage: rex-crew [-h]"),
                            (["--timeout"], "usage: rex-crew projects [-h]"),
                            (["--host"], "usage: rex-crew projects [-h]")):
            with self.subTest(args=args):
                r = self.fails("projects", *args, code=2)
                self.assertTrue(r.err.startswith(usage), r)
                self.assertEqual(r.out, "")

    def test_timeout_must_be_positive_and_finite(self):
        for bad in ("0", "-1", "inf", "nan", "soon", "", "-0.0"):
            with self.subTest(bad=bad):
                r = self.fails("projects", "--timeout", bad, code=2)
                self.assertIn("argument --timeout:", r.err)
        self.init_crew()
        for good in ("0.5", "1e3", " 2 ", "1_0", "0x", "٣"):  # what Python's float() takes
            with self.subTest(good=good):
                r = self.run_cli("projects", "--timeout", good)
                self.assertEqual(r.code, 2 if good == "0x" else 0, r)


STUB_REX = """#!/bin/sh
case " $* " in
*" session.list "*) printf '%s' "$SESSIONS" ;;
*" session.list_blocks "*) printf '%s' "$BLOCKS" ;;
*) printf 'stub rex: no answer for %s\\n' "$*" >&2; exit 2 ;;
esac
"""


@both_paths
class RexAnswersTest(ProjectsCase):
    """--tabs with a rex that exits 0 and prints something that is no answer
    (a JSONDecodeError traceback before 2-1a): as when rex is out of reach,
    no tab is known to be open. The fake Rex only answers well, so rex here
    is a shell script."""

    BLOCKS = '{"blocks": [{"block_id": "block:lead", "window_id": "window:w"}]}'

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.edit_state("demo", lambda s: s.update(leader={"block_id": "block:lead"}))
        rex = self.path("stub-rex")
        with open(rex, "w") as f:
            f.write(STUB_REX)
        os.chmod(rex, 0o755)
        self.env["REX_BIN"] = rex

    def tab(self, sessions, blocks=BLOCKS):
        r = self.projects("--tabs", "--json", env={"SESSIONS": sessions, "BLOCKS": blocks})
        self.assertEqual(r.err, "")
        return r.json()[0]["tab"]

    def projects(self, *args, env=None):
        return self.ok("projects", *args, env=env)

    def test_answers_that_are_answers(self):
        open_tab = {"session_id": "s1", "window_id": "window:w", "blocks": ["block:lead"]}
        self.assertEqual(self.tab('{"sessions": [{"session_id": "s1"}]}'), open_tab)
        self.assertEqual(self.tab('  {"sessions": [{"session_id": "s1"}]}\r\n\n'), open_tab)
        self.assertIsNone(self.tab(""))             # nothing: no sessions
        self.assertIsNone(self.tab("  \n"))
        self.assertIsNone(self.tab("{}"))
        self.assertIsNone(self.tab('{"sessions": [{"session_id": "s1"}]}', ""))

    def test_answers_that_arent(self):
        for sessions in ("hello, not JSON", '{"sessions": [', "[1, 2]", "5", '"text"', "null",
                         "true", '{"sessions": []} trailing'):
            with self.subTest(sessions=sessions):
                self.assertIsNone(self.tab(sessions))
        # The blocks of a session are asked without insisting: that session has none.
        for blocks in ("nope", "[1]", "7", "null"):
            with self.subTest(blocks=blocks):
                self.assertIsNone(self.tab('{"sessions": [{"session_id": "s1"}]}', blocks))

    def test_the_line_where_rex_is_needed(self):
        # A command that can't go on without the answer says so in one line.
        r = self.fails("status", cwd=self.root,
                       env={"SESSIONS": "hello, " + "not JSON " * 20, "BLOCKS": ""})
        self.assertEqual((r.out, r.err), (
            "", "rex-crew: rex api call session.list: the answer isn't JSON: hello, "
                + ("not JSON " * 20)[:72] + "…\n"))


@both_paths
class HostProjectsTest(ProjectsCase):

    ROWS = [{"name": "api", "root": "/srv/api", "config": True, "crew": ["dev", "rev"],
             "kind": "repo", "config_path": "/srv/api/.rex-crew/crew.json",
             "updated_at": "2026-01-01T00:00:00Z"},
            {"name": "ml", "root": "/srv/ml", "config": True, "crew": [], "kind": "home",
             "config_path": "/home/u/.config/rex-crew/crews/ml/crew.json",
             "updated_at": "2026-02-01T00:00:00Z"},
            {"name": "lost", "root": "/srv/lost", "config": False, "crew": [], "kind": "repo",
             "config_path": "/srv/lost/.rex-crew/crew.json", "updated_at": None}]

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.fake_rex()

    def local_row(self):
        return {"name": "demo", "root": self.root, "config": True, "crew": ["dev", "rev"],
                "kind": "home", "config_path": self.home_crew_path("demo"),
                "updated_at": None, "host": None, "host_name": "local",
                "label": "demo · local"}

    def test_one_host(self):
        self.remote("pro.ts.net", {"host_id": "h-pro", "projects": self.ROWS})
        r = self.projects("--host", "pro.ts.net")
        self.assertEqual(r.lines(), [
            host_line("ml", "pro", "home", "/srv/ml", []),
            host_line("api", "pro", "repo", "/srv/api", ["dev", "rev"]),
            host_line("lost", "pro", "repo", "/srv/lost", [], "  (config missing)")])
        self.assertEqual(r.err, "")
        self.assertEqual(self.host_calls(), [
            ["--timeout", "3s", "whoami", "--json"],
            ["-S", "pro.ts.net", "--timeout", "3s", "do", "crew_projects", "--origin", "api",
             "--json"]])
        rows = self.projects("--host", "pro.ts.net", "--json").json()
        self.assertEqual(rows, [dict(row, host="pro.ts.net", host_name="pro",
                                     label="%s · pro" % row["name"])
                                for row in (self.ROWS[1], self.ROWS[0], self.ROWS[2])])

    def test_local_among_the_named_hosts(self):
        self.remote("pro.ts.net", {"host_id": "h-pro", "projects": [self.ROWS[0]]})
        r = self.projects("--host", "pro.ts.net", "--host", "local")
        self.assertEqual(r.lines(), [
            host_line("demo", "local", "home", self.root, ["dev", "rev"]),
            host_line("api", "pro", "repo", "/srv/api", ["dev", "rev"])])
        rows = self.projects("--host", "local", "--json").json()
        self.assertEqual(rows, [self.local_row()])
        # Only this machine: no other host is asked, nor who this one is.
        self.assertEqual(len(self.rex_calls()), 2)

    def test_all_hosts_and_named_ones_merge(self):
        self.remote("b.ts.net", {"host_id": "h-b", "projects": [dict(self.ROWS[0], name="bee")]})
        self.remote("a.ts.net", {"host_id": "h-a", "projects": [dict(self.ROWS[0], name="ay")]})
        self.remote("extra", {"host_id": "h-x", "projects": json.dumps(
            [dict(self.ROWS[0], name="ex")])})  # the Lua answers JSON text
        r = self.projects("--all-hosts", "--host", "a.ts.net", "--host", "extra",
                          hosts=["b.ts.net", "a.ts.net"])
        self.assertEqual([l.split()[:2] for l in r.lines()],
                         [["demo", "local"], ["bee", "b"], ["ay", "a"], ["ex", "extra"]])
        self.assertEqual(r.err, "")

    def test_the_hosts_come_from_rex_hosts_without_the_override(self):
        self.remote("a.ts.net", {"host_id": "h-a", "projects": [self.ROWS[0]]})
        self.fake_rex().answers["hosts"] = {"hosts": [
            {"host": {"label": "b.ts.net"}, "from": "home"},  # Rex 1.0 nests each host
            {"label": "a.ts.net"}, {"label": "a.ts.net"}, {"label": ""}, "junk"]}
        r = self.run_cli("projects", "--all-hosts", "--timeout", "0.5",
                         env={"REX_CREW_HOSTS": None})
        self.assertEqual(r.code, 0, r)
        self.assertEqual([l.split()[:2] for l in r.lines()], [["demo", "local"], ["api", "a"]])
        self.assertEqual(r.err, "rex-crew: skipped b.ts.net: fake rex: b.ts.net: host "
                                "unreachable\n")
        self.assertEqual(self.host_calls(), [
            ["--timeout", "0.5s", "whoami", "--json"],
            ["-S", "a.ts.net", "--timeout", "0.5s", "do", "crew_projects", "--origin", "api",
             "--json"],
            ["-S", "b.ts.net", "--timeout", "0.5s", "do", "crew_projects", "--origin", "api",
             "--json"],
            ["hosts", "--json"]])

    def test_rex_hosts_that_fails_means_no_other_hosts(self):
        for answer in ({"code": 1, "err": "boom"}, {"code": 0, "out": "nope"}, [1, "x"],
                       {"hosts": {"label": "a"}}):
            with self.subTest(answer=answer):
                self.fake_rex().answers["hosts"] = answer
                r = self.run_cli("projects", "--all-hosts", "--json",
                                 env={"REX_CREW_HOSTS": None})
                self.assertEqual((r.code, r.json(), r.err), (0, [self.local_row()], ""))

    def test_hosts_that_are_skipped(self):
        self.remote("ok.ts.net", {"host_id": "h-ok", "projects": [self.ROWS[0]]})
        self.remote("old.ts.net", {"code": 1, "err": 'Error: no action named "crew_projects". '
                                   'Run "rex actions" to list them.'})
        self.remote("self.ts.net", {"host_id": "fake-host", "projects": self.ROWS})
        self.remote("fail.ts.net", {"code": 4, "err": "Error: connecting to Rex server: "
                                    "probing\nmore"})
        self.remote("text.ts.net", {"code": 0, "out": "hello"})
        self.remote("list.ts.net", [1])
        self.remote("num.ts.net", {"host_id": "h", "projects": 3})
        self.remote("str.ts.net", {"host_id": "h", "projects": "not json"})
        self.remote("quiet.ts.net", {"code": 3})
        hosts = ["gone.ts.net", "ok.ts.net", "old.ts.net", "self.ts.net", "fail.ts.net",
                 "text.ts.net", "list.ts.net", "num.ts.net", "str.ts.net", "quiet.ts.net"]
        want = [
            "gone.ts.net: fake rex: gone.ts.net: host unreachable",
            "old.ts.net: no crew_projects action there (rex-crew is missing or older than "
            "this one)",
            "self.ts.net: answered as this machine",
            "fail.ts.net: connecting to Rex server: probing",
            "text.ts.net: crew_projects returned something that isn't JSON",
            "list.ts.net: unexpected answer from crew_projects",
            "num.ts.net: unexpected answer from crew_projects",
            "str.ts.net: crew_projects returned something that isn't JSON",
            "quiet.ts.net: exit status 3"]
        r = self.projects("--all-hosts", hosts=hosts)
        self.assertEqual(r.lines(), [host_line("demo", "local", "home", self.root, ["dev", "rev"]),
                                     host_line("api", "ok", "repo", "/srv/api", ["dev", "rev"])])
        self.assertEqual(r.err.splitlines(), ["rex-crew: skipped " + w for w in want])
        r = self.projects("--all-hosts", "--json", hosts=hosts)
        self.assertEqual([x["label"] for x in r.json()], ["demo · local", "api · ok"])
        self.assertEqual(r.err.splitlines(), ["rex-crew: skipped " + w for w in want])

    def test_an_older_host_is_asked_who_it_is(self):
        # No host_id in the answer: `rex -S HOST whoami` says. This one turns
        # out to be this machine (the fake's own host_id).
        self.remote("alias.ts.net", {"projects": self.ROWS})
        self.remote("other.ts.net", {"projects": [self.ROWS[0]]},
                    whoami={"host_id": "h-other"})
        r = self.projects("--host", "alias.ts.net", "--host", "other.ts.net")
        self.assertEqual(r.lines(), [host_line("api", "other", "repo", "/srv/api",
                                               ["dev", "rev"])])
        self.assertEqual(r.err, "rex-crew: skipped alias.ts.net: answered as this machine\n")
        self.assertIn(["-S", "alias.ts.net", "--timeout", "3s", "whoami", "--json"],
                      self.host_calls())

    def test_a_host_that_cant_say_who_it_is(self):
        # Neither the answer nor `rex -S HOST whoami` names it (that fails, or
        # answers without a host_id): its projects are listed, and so is this
        # machine's when `rex whoami` here fails too.
        for whoami in ({"code": 1, "err": "error: no route"}, {"instance_id": "i"}, {}):
            with self.subTest(whoami=whoami):
                self.remote("quiet.ts.net", {"projects": [self.ROWS[0]]}, whoami=whoami)
                r = self.projects("--host", "quiet.ts.net")
                self.assertEqual((r.lines(), r.err), ([host_line(
                    "api", "quiet", "repo", "/srv/api", ["dev", "rev"])], ""))
        rex = self.fake_rex()
        rex.answers["whoami"] = {"code": 1, "err": "error: down"}
        self.remote("quiet.ts.net", {"host_id": "fake-host", "projects": [self.ROWS[0]]})
        r = self.projects("--host", "quiet.ts.net", "--json")
        self.assertEqual(([row["label"] for row in r.json()], r.err), (["api \u00b7 quiet"], ""))

    def test_a_slow_host_is_skipped(self):
        self.remote("slow.ts.net", {"sleep": 6, "then": {"host_id": "h", "projects": self.ROWS}})
        self.remote("fast.ts.net", {"host_id": "h-fast", "projects": [self.ROWS[0]]})
        started = time.monotonic()
        r = self.projects("--timeout", "0.4", "--host", "slow.ts.net", "--host", "fast.ts.net")
        self.assertLess(time.monotonic() - started, 5.5)  # rex gets timeout + 2 s to say why
        self.assertEqual(r.lines(), [host_line("api", "fast", "repo", "/srv/api",
                                               ["dev", "rev"])])
        self.assertEqual(r.err, "rex-crew: skipped slow.ts.net: no answer within 2s\n")

    def test_no_projects_on_the_hosts(self):
        for answer in ("", "[]", [], {}):  # an empty Lua table comes back as {}
            with self.subTest(answer=answer):
                self.remote("pro.ts.net", {"host_id": "h-pro", "projects": answer})
                r = self.projects("--host", "pro.ts.net")
                self.assertEqual((r.out, r.err), (NONE_YET, ""))
                self.assertEqual(self.projects("--host", "pro.ts.net", "--json").out, "[]\n")

    def test_tabs_are_asked_for(self):
        tab = {"session_id": "session:1", "window_id": "window:2", "blocks": ["block:3"]}
        self.remote("pro.ts.net", {"host_id": "h-pro",
                                   "projects": [dict(self.ROWS[0], tab=tab), self.ROWS[1]]})
        rows = self.projects("--tabs", "--host", "pro.ts.net", "--json").json()
        self.assertEqual([r.get("tab", "absent") for r in rows], ["absent", tab])
        self.assertIn(["-S", "pro.ts.net", "--timeout", "3s", "do", "crew_projects",
                       "--origin", "api", "--json", "--args", '{"tabs": true}'],
                      self.host_calls())

    def test_rows_of_another_shape(self):
        # Another host's rex-crew may be older, newer or broken (each row was
        # a traceback before 2-1a). Rows without a name that is a string are
        # dropped; a field of another type prints as if it weren't there;
        # --json passes the rows on as they came.
        odd = [{"name": "bare"},
               {"name": "typed", "root": 5, "crew": "a,b", "config": 0, "kind": ["x"],
                "updated_at": 7},
               {"name": "mixed", "root": "/r", "crew": ["a", 1, None, "b"], "kind": "",
                "config": None, "updated_at": "2026-03-01T00:00:00Z", "extra": {"k": [1.5]}},
               {"name": ""}, {"name": 5}, {"name": ["x"]}, {"root": "/r"}, "junk", None, 3]
        self.remote("odd.ts.net", {"host_id": "h-odd", "projects": odd})
        r = self.projects("--host", "odd.ts.net")
        self.assertEqual(r.lines(), [
            host_line("mixed", "odd", "?", "/r", ["a", "b"], "  (config missing)"),
            host_line("bare", "odd", "?", "", []),
            host_line("typed", "odd", "?", "", [], "  (config missing)")])
        self.assertEqual(r.err, "")
        rows = self.projects("--host", "odd.ts.net", "--json").json()
        self.assertEqual(rows, [dict(row, host="odd.ts.net", host_name="odd",
                                     label="%s · odd" % row["name"])
                                for row in (odd[2], odd[0], odd[1])])

    def test_host_names(self):
        # The short name of each kind of label (host_short).
        labels = {"ashons-mbp.tailnet.ts.net": "ashons-mbp", "10.0.0.7": "10.0.0.7",
                  "ssh://me@box.example:2222/x": "box", "unix:///tmp/rex/r.sock": "r.sock",
                  "[fe80::1]:22": "[fe80::1]", "fe80::1": "fe80::1", "plain": "plain"}
        for label in labels:
            self.remote(label, {"host_id": "h-" + label, "projects": [{"name": "p"}]})
        rows = self.projects("--json", *[a for l in labels for a in ("--host", l)]).json()
        self.assertEqual({r["host"]: r["host_name"] for r in rows}, labels)


if __name__ == "__main__":
    unittest.main()
