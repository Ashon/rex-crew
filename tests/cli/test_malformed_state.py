"""rex-crew's own files in a shape it never writes (a hand edit, a crash, an
older or newer version): each read as far as it makes sense, never a
traceback. Each case here was a crash before phase 1 part 4 (the standing
rule: a crash is a bug, fixed in Python, matched by the native side)."""

import json
import os

from cli.harness import SLOW, CliCase, both_paths


@both_paths
class MalformedStateTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.virtual_clock()
        self.blocks = self.crew_tab()
        self.projects = os.path.join(self.state_home, "projects")
        self.ok("status", cwd=self.root)  # the snapshot the leader's line needs for counts

    def put(self, name, text):
        path = os.path.join(self.projects, name) if "/" not in name else name
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def clean(self, *args, **kw):
        kw.setdefault("cwd", self.root)
        r = self.run_cli(*args, **kw)
        self.assertNotIn("Traceback", r.err)
        return r

    def test_a_registry_that_isnt_an_object(self):
        self.put(os.path.join(self.state_home, "projects.json"), "[1, 2]")
        self.assertEqual(self.clean("overview").lines()[0][:20].strip(), "demo")  # the home crew
        self.assertEqual(self.clean("projects").code, 0)
        self.assertEqual(self.clean("whoami", env={"REX_BLOCK": self.blocks["dev"]}).out,
                         "not a rex-crew pane\n")  # the registry was how panes are found

    def test_registry_entries_of_another_shape(self):
        repo = self.project_dir("repo")
        self.ok("init", "--name", "repo", "--crew", "dev:claude", "--in-repo", cwd=repo)
        reg = self.read_json(self.state_home, "projects.json")
        for entry in ("x", {"root": 5, "config": 7}, {"root": repo, "config": [1]}):
            with self.subTest(entry=entry):
                self.write_json(os.path.join(self.state_home, "projects.json"),
                                dict(reg, repo=entry))
                r = self.clean("-p", "repo", "status")
                if entry == "x" or entry["root"] == 5:
                    self.assertEqual(r.err, "rex-crew: no project named 'repo'; run "
                                            "`rex-crew projects` to list them\n")
                else:  # its root still finds the crew.json
                    self.assertEqual(r.code, 0, r.err)
                self.assertEqual(self.clean("overview").code, 0)

    def test_project_state_of_another_shape(self):
        for text in ('[1]', '{"crew": [1]}', '{"crew": {"dev": "x"}, "leader": "y"}',
                     '{"crew": {}, "leader": [1]}'):
            with self.subTest(text=text):
                self.put("demo.json", text)
                env = {"REX_BLOCK": self.blocks["dev"]}
                # Its panes are no longer known: the state was how they were.
                self.assertEqual(self.clean("statusline", env=env).out, "")
                self.assertEqual(self.clean("whoami", env=env).out, "not a rex-crew pane\n")
                self.assertEqual(self.clean("overview").code, 0)
                if SLOW:
                    self.assertEqual(self.clean("-p", "demo", "statusline", "dev").code, 0)
                    self.assertEqual(self.clean("projects").code, 0)

    def test_mail_state_of_another_shape(self):
        for i in range(3):
            self.ok("report", "--from", "dev", "note %d" % i, cwd=self.root)
        for st, unread in (({"upto": "x", "extra": 5}, 3), ({"upto": 1.5, "extra": ["a", None, 3]}, 2),
                           ({"upto": True, "reads": "many"}, 3), ({"upto": 1, "extra": [2]}, 1)):
            with self.subTest(st=st):
                self.put("demo.mail.json", json.dumps(st))
                line = self.clean("-p", "demo", "statusline", "leader").out
                self.assertIn("✉ %d unread" % unread, line)
                self.assertIn("· ✉ %d" % unread, self.clean("overview").lines()[0])
        self.assertEqual(self.clean("mail", "next").code, 0)  # writes the state back, cleaned
        self.assertEqual(self.read_json(self.projects, "demo.mail.json")["extra"], [])

    def test_mailbox_lines_without_a_whole_number_seq(self):
        self.ok("report", "--from", "dev", "real", cwd=self.root)
        with open(os.path.join(self.projects, "demo.mail.jsonl"), "a") as f:
            f.write('{"seq": Infinity}\n{"seq": "4"}\n{"seq": 2.5}\n{"seq": true}\n[1]\n"s"\n')
        self.assertIn("✉ 1 unread", self.clean("-p", "demo", "statusline", "leader").out)
        r = self.clean("mail")
        self.assertEqual(r.code, 0, r.err)
        self.assertEqual([m["text"] for m in self.clean("mail", "all", "--json").json()], ["real"])

    def set_dev(self, **fields):
        """dev's crew.json entry with fields set (written as is)."""
        path = self.home_crew_path("demo")
        cfg = self.crew_json("demo")
        for m in cfg["crew"]:
            if m["name"] == "dev":
                m.update(fields)
        self.write_json(path, cfg)
        return path

    def messaging_works(self):
        """One command of each family reads the file: messaging, status,
        brief, the status line (every command of each with --slow)."""
        env = {"REX_BLOCK": self.blocks["dev"]}
        r = self.clean("send", "--from", "leader", "dev", "hi")
        self.assertEqual(r.code, 0, r)
        self.assertEqual(self.clean("status").code, 0)
        self.assertEqual(self.clean("brief", "dev").code, 0)
        self.assertEqual(self.clean("statusline", "--claude", env=env, stdin="{}").code, 0)
        if not SLOW:
            return
        self.assertEqual(self.clean("report", "--from", "dev", "done").code, 0)
        self.assertEqual(self.clean("send", "--from", "dev", "rev", "ping").code, 0)
        self.assertEqual(self.clean("mail").code, 0)
        self.assertEqual(self.clean("-p", "demo", "statusline", "dev").code, 0)
        self.assertEqual(self.clean("statusline", env=env).code, 0)

    def test_a_role_that_isnt_a_string_reads_as_text(self):
        for role, shown in ((["line one", "line two"], "line one line two"), (5, None),
                            ({"a": 1}, None), (["x", 1], None)):
            with self.subTest(role=role):
                path = self.set_dev(role=role)
                self.messaging_works()
                line = self.clean("-p", "demo", "statusline", "dev").out
                if shown:
                    self.assertIn("· " + shown, line)
                else:
                    self.assertNotIn("· 5", line)
                # A command that writes crew.json keeps the role as written.
                self.ok("set", "--for", "dev", "effort", "high", cwd=self.root)
                dev = [m for m in self.read_json(path)["crew"] if m["name"] == "dev"][0]
                self.assertEqual((dev["role"], dev["effort"]), (role, "high"))

    def test_a_bad_agent_or_cwd_blocks_only_starting_its_pane(self):
        for fields, why in (({"agent": ""}, '"agent" must be a non-empty string, not \'\''),
                            ({"agent": 5}, '"agent" must be a non-empty string, not 5'),
                            ({"agent": ["claude"]}, '"agent" must be a non-empty string, '
                                                    "not ['claude']"),
                            ({"cwd": 5}, '"cwd" must be a string, not 5')):
            with self.subTest(fields=fields):
                path = self.set_dev(**fields)
                self.messaging_works()
                # Starting dev's pane or agent refuses, in one line.
                r = self.clean("restart", "dev", "--force")
                self.assertEqual((r.code, r.err), (1, "rex-crew: %s: crew member dev's %s\n"
                                                   % (path, why)))
                self.assertEqual(self.clean("restart", "rev", "--force").code, 0)  # the others start
                # A command that writes crew.json keeps the field as written.
                self.ok("set", "--for", "dev", "effort", "high", cwd=self.root)
                dev = [m for m in self.read_json(path)["crew"] if m["name"] == "dev"][0]
                self.assertEqual({k: dev[k] for k in fields}, fields)
                self.set_dev(agent="claude", cwd=None)

    def test_add_sets_a_field_even_to_what_the_bad_one_read_as(self):
        # `add dev --agent claude` is how a bad "agent" is repaired. It said
        # "updated" and left the file as it was, when the new value was what
        # the bad one had been read as.
        for fields, option, value in (({"agent": 5}, "--agent", "claude"),
                                      ({"agent": ""}, "--agent", "claude"),
                                      ({"agent": 5}, "--agent", "codex"),
                                      ({"role": ["a", "b"]}, "--role", "a b"),
                                      ({"role": 5}, "--role", ""),
                                      ({"cwd": 5}, "--cwd", "sub")):
            with self.subTest(fields=fields, value=value):
                path = self.set_dev(**fields)
                self.ok("add", "dev", option, value, cwd=self.root)
                dev = [m for m in self.read_json(path)["crew"] if m["name"] == "dev"][0]
                self.assertEqual(dev[option[2:]], value)
                self.set_dev(agent="claude", cwd=None, role="")
        # A field the command doesn't name stays as written.
        path = self.set_dev(agent=5, cwd=7, role=["a"])
        self.ok("add", "dev", "--effort", "high", cwd=self.root)
        dev = [m for m in self.read_json(path)["crew"] if m["name"] == "dev"][0]
        self.assertEqual((dev["agent"], dev["cwd"], dev["role"]), (5, 7, ["a"]))
        self.ok("add", "dev", "--role", "x", cwd=self.root)
        dev = [m for m in self.read_json(path)["crew"] if m["name"] == "dev"][0]
        self.assertEqual((dev["agent"], dev["cwd"], dev["role"]), (5, 7, "x"))
        self.set_dev(agent="claude", cwd=None, role="")

    def test_a_bad_leader_agent_reads_as_the_one_started(self):
        path = self.home_crew_path("demo")
        for agent in (None, 5, ""):
            with self.subTest(agent=agent):
                self.write_json(path, dict(self.crew_json("demo"), leader={"agent": agent}))
                self.messaging_works()
                self.assertEqual(self.clean("-p", "demo", "statusline", "leader").code, 0)
                self.ok("set", "--for", "dev", "effort", "high", cwd=self.root)
                self.assertEqual(self.read_json(path)["leader"], {"agent": agent})

    def test_a_bad_field_refuses_open_before_any_pane_opens(self):
        self.ok("down", cwd=self.root)
        path = self.set_dev(cwd=["x"])
        calls = len(self.rex_calls())
        r = self.clean("open")
        self.assertEqual((r.code, r.err), (1, "rex-crew: %s: crew member dev's \"cwd\" must be a "
                                              "string, not ['x']\n" % path))
        self.assertFalse([c for c in self.rex_calls()[calls:] if "new_window" in json.dumps(c)])
        self.set_dev(cwd=None)
        self.assertEqual(self.clean("open").code, 0)

    def test_a_bad_leader_agent_refuses_opening_the_tab_and_up_lead(self):
        path = self.home_crew_path("demo")
        rex = self.fake_rex()
        rex.load()
        rex.blocks.clear()  # the whole tab is gone: open makes the leader's pane too
        rex.save()
        self.write_json(path, dict(self.crew_json("demo"), leader={"agent": 5}))
        calls = len(self.rex_calls())
        r = self.clean("open")
        self.assertEqual((r.code, r.err), (1, "rex-crew: %s: leader's \"agent\" must be a "
                                              "non-empty string, not 5\n" % path))
        self.assertFalse([c for c in self.rex_calls()[calls:] if "new_window" in json.dumps(c)])
        # Adopting this pane as the leader starts no leader agent: fine.
        rex.load()
        here = rex.block(rex.window(rex.session("mine"), "mine"), "shell")
        rex.save()
        self.assertEqual(self.clean("up", env={"REX_BLOCK": here}).code, 0)
        # --lead starts one in this pane: refused before the tab changes.
        rex.load()
        other = rex.block(rex.window(rex.session("other"), "other"), "shell")
        rex.save()
        calls = len(self.rex_calls())
        r = self.clean("up", "--lead", "--force", env={"REX_BLOCK": other})
        self.assertEqual((r.code, r.err), (1, "rex-crew: %s: leader's \"agent\" must be a "
                                              "non-empty string, not 5\n" % path))
        self.assertEqual(self.rex_calls()[calls:], [c for c in self.rex_calls()[calls:]
                                                    if "close" not in json.dumps(c) and
                                                    "split" not in json.dumps(c)])

    def test_up_refuses_moving_a_member_it_couldnt_start_again(self):
        # The leader moving to another tab closes the crew's panes there and
        # opens them again here: a member that couldn't start stops it first.
        path = self.set_dev(cwd=5)
        rex = self.fake_rex()
        rex.load()
        here = rex.block(rex.window(rex.session("mine"), "mine"), "shell")
        rex.save()
        calls = len(self.rex_calls())
        r = self.clean("up", "--force", env={"REX_BLOCK": here})
        self.assertEqual((r.code, r.err), (1, "rex-crew: %s: crew member dev's \"cwd\" must be "
                                              "a string, not 5\n" % path))
        self.assertFalse([c for c in self.rex_calls()[calls:] if "close" in json.dumps(c)])

    def test_names_that_arent_strings_are_refused(self):
        path = self.home_crew_path("demo")
        cfg = self.crew_json("demo")
        self.write_json(path, dict(cfg, crew=[{"name": 5}]))
        self.assertEqual(self.clean("-p", "demo", "config").err,
                         "rex-crew: %s: bad crew name 5 (use a-z, 0-9, - and _; not all, crew, "
                         "leader, user)\n" % path)
        repo = self.project_dir("repo")
        self.ok("init", "--name", "repo", "--crew", "dev:claude", "--in-repo", cwd=repo)
        repo_cfg = os.path.join(repo, ".rex-crew", "crew.json")
        base = self.read_json(repo_cfg)
        for project in (5, ["x"], True):
            with self.subTest(project=project):
                self.write_json(repo_cfg, dict(base, project=project))
                self.assertEqual(self.clean("config", cwd=repo).err,
                                 "rex-crew: %s: bad project name %r\n" % (repo_cfg, project))
        for project in (0, False, [], ""):  # nothing set: named after the folder
            with self.subTest(project=project):
                self.write_json(repo_cfg, dict(base, project=project))
                self.assertEqual(self.clean("config", cwd=repo).code, 0)
