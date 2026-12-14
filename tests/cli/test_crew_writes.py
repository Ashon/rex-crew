"""What `init`, `add`, `set` and `remove` write, byte for byte, and what they
refuse before writing. Their words are the goldens' (init.json,
add-remove.json, set.json); this pins the files, the option values a JSON
file can't hold, and `remove --close` against the fake Rex."""

import json
import os
import unittest

from cli.harness import CliCase, both_paths

NEW_CREW = """{
  "version": 1,
  "project": "%s",
  "leader": {
    "agent": "claude"
  },
  "layout": {
    "leader_ratio": 0.5
  },
  "brief": "",
  "crew": [
    {
      "name": "dev",
      "agent": "claude",
      "role": ""
    }
  ]%s
}
"""


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


@both_paths
class WrittenFilesTest(CliCase):

    def registry_text(self):
        return read(os.path.join(self.state_home, "projects.json"))

    def test_a_home_crew(self):
        root = self.project_dir("프로젝트 ✓")
        self.ok("init", "--name", "uni", "--crew", "dev", cwd=root)
        path = self.home_crew_path("uni")
        self.assertEqual(read(path), NEW_CREW % ("uni", ',\n  "root": "%s"' % root))
        self.assertEqual(self.registry_text(), (
            '{\n  "uni": {\n    "root": "%s",\n    "config": "%s"\n  }\n}\n' % (root, path)))
        # Nothing else: no folder in the root, no state yet, no temp file.
        self.assertEqual(self.files(root), [])
        self.assertEqual(self.files(os.path.dirname(path)), ["crew.json"])
        self.assertEqual(sorted(os.listdir(self.state_home)), ["projects.json"])

    def test_a_repo_crew(self):
        root = self.project_dir("rp")
        self.ok("init", "--in-repo", "--crew", "dev", cwd=root)
        path = os.path.join(root, ".rex-crew", "crew.json")
        self.assertEqual(read(path), NEW_CREW % ("rp", ""))
        self.assertEqual(self.files(root), [".rex-crew/.gitignore", ".rex-crew/crew.json"])
        self.assertEqual(read(os.path.join(root, ".rex-crew", ".gitignore")),
                         "# Messages waiting for the rex-crew relay\noutbox/\n")
        self.assertEqual(json.loads(self.registry_text()), {"rp": {"root": root, "config": path}})
        self.assertFalse(os.path.exists(os.path.join(self.config_home, "crews")))

    def test_the_registry_keeps_its_order_and_other_keys(self):
        b = self.init_crew("b-first")
        a = self.init_crew("a-second")
        self.assertEqual(list(json.loads(self.registry_text())), ["b-first", "a-second"])
        before = self.registry_text()
        self.ok("add", "x", cwd=a)          # the entry is as it was: not written again
        self.ok("set", "effort", "high", cwd=b)
        self.assertEqual(self.registry_text(), before)

    def test_add_set_and_remove_keep_what_they_dont_know(self):
        root = self.init_crew()
        path = self.home_crew_path("demo")
        cfg = {"x-first": {"한글": ["✓", 1.5, None]}, "version": 1, "project": "demo",
               "crew": [{"x-note": "keep me", "name": "dev", "agent": "claude", "role": "",
                         "z": [1, {"a": 1e22}]},
                        {"name": "rev", "agent": "codex", "role": "리뷰"}],
               "leader": {"agent": "claude", "x": True}, "root": root, "x-last": 1e-7}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)   # one line, ASCII escapes: rewritten in rex-crew's shape
        self.ok("add", "dev", "--role", "Builds ✓", cwd=root)
        cfg["crew"][0]["role"] = "Builds ✓"
        self.assertEqual(read(path), json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        self.ok("set", "effort", "high", cwd=root)
        cfg["defaults"] = {"effort": "high"}      # a new key goes last
        self.assertEqual(read(path), json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        self.ok("set", "model", "opus", "--for", "leader", cwd=root)
        cfg["leader"]["model"] = "opus"
        self.ok("add", "qa", "--agent", "codex", "--arg=-c", "--arg", "a b", cwd=root)
        cfg["crew"].append({"name": "qa", "agent": "codex", "role": "", "args": ["-c", "a b"]})
        self.ok("remove", "rev", cwd=root)
        del cfg["crew"][1]
        self.assertEqual(read(path), json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        self.assertEqual(self.files(os.path.dirname(path)), ["crew.json"])

    def test_a_refused_change_writes_nothing(self):
        root = self.init_crew()
        self.ok("set", "effort", "high", cwd=root)    # the state folder and lock are there
        before = self.snapshot()
        for args in (["add", "Bad Name"], ["add", "new", "--agent", "nosuch"],
                     ["add", "dev", "--effort", "loud"], ["add", "new", "--effort", "loud"],
                     ["set", "effort", "loud"], ["set", "effort", "loud", "--for", "dev"],
                     ["set", "model", "x", "--for", "nobody"],
                     ["set", "model", "x", "--for", "dev", "--agent", "codex"],
                     ["remove", "nobody"], ["remove", "leader"],
                     ["init"], ["init", "--name", "other"], ["init", "--in-repo"],
                     ["init", "--force", "--effort", "loud"],
                     ["init", "--force", "--crew", "a", "a"]):
            with self.subTest(args=args):
                r = self.fails(*args, cwd=root)
                self.assertEqual(r.out, "")
                self.assertUnchanged(before)


@both_paths
class NonUtf8ValuesTest(CliCase):
    """An option value with bytes that aren't UTF-8 can't go into crew.json
    (each was a traceback, some after half the work): refused in one line
    that names the option, before anything is written."""

    BAD = b"a\xffb".decode("utf-8", "surrogateescape")

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.other = self.project_dir("other")
        self.before = self.snapshot()

    def refused(self, what, *args):
        r = self.fails(*args, cwd=self.root)
        self.assertEqual((r.out, r.err), ("", "rex-crew: %s isn't valid UTF-8\n" % what))
        self.assertUnchanged(self.before)

    def test_add(self):
        for option in ("--role", "--cwd", "--arg", "--effort", "--model"):
            with self.subTest(option=option):
                self.refused(option, "add", "new", option, self.BAD)
                self.refused(option, "add", "dev", option + "=" + self.BAD)
        self.refused("--arg", "add", "dev", "--arg", "fine", "--arg", self.BAD)
        # The first one, in this order, whatever the order given.
        self.refused("--role", "add", "dev", "--model", self.BAD, "--role", self.BAD)

    def test_set(self):
        for args in (["set", "model", self.BAD], ["set", "effort", self.BAD],
                     ["set", "model", self.BAD, "--for", "dev"],
                     ["set", "model", self.BAD, "--agent", "codex"]):
            with self.subTest(args=args[:2] + args[3:]):
                self.refused("the value", *args)

    def test_init(self):
        for option in ("--leader", "--effort", "--model"):
            with self.subTest(option=option):
                self.refused(option, "init", "--root", self.other, option, self.BAD)
        self.refused("--crew", "init", "--root", self.other, "--crew", "a:claude", "b:" + self.BAD)
        self.refused("--crew", "init", "--root", self.other, "--crew", self.BAD)
        self.refused("--root", "init", "--root", os.path.join(self.other, self.BAD))
        self.refused("--root", "init", "--in-repo", "--root", os.path.join(self.other, self.BAD))
        self.refused("--root", "init", "--force", "--root", self.BAD, "--leader", self.BAD)

    def test_the_order_of_the_checks(self):
        """Two problems at once: which one is named. The native side keeps
        this order."""
        def says(err, *args):
            r = self.fails(*args, cwd=self.root)
            self.assertEqual((r.out, r.err), ("", "rex-crew: %s\n" % err))
            self.assertUnchanged(self.before)
        utf8 = "%s isn't valid UTF-8"
        # add: the name, then the values, then the agent and its settings.
        says("bad crew name 'Bad Name'", "add", "Bad Name", "--role", self.BAD)
        says(utf8 % "--role", "add", "new", "--role", self.BAD, "--agent", "nosuch")
        says(utf8 % "--model", "add", "dev", "--model", self.BAD, "--effort", "loud")
        # set: the project, then the value, then who it is for.
        says("no project named 'nope'; run `rex-crew projects` to list them",
             "-p", "nope", "set", "model", self.BAD)
        says(utf8 % "the value", "set", "model", self.BAD, "--for", "nobody")
        says(utf8 % "the value", "set", "model", self.BAD, "--for", "dev", "--agent", "codex")
        says(utf8 % "the value", "set", "effort", self.BAD, "--agent", "codex")
        # init: the options, then the root, then the name and everything else.
        says(utf8 % "--model", "init", "--root", self.other, "--model", self.BAD, "--name",
             "Bad Name")
        says(utf8 % "--root", "init", "--root", os.path.join(self.other, self.BAD), "--name",
             "Bad Name")
        says(utf8 % "--leader", "init", "--leader", self.BAD)   # before "already exists"
        says(utf8 % "--effort", "init", "--root", self.other, "--effort", self.BAD, "--crew",
             "a", "a")

    def test_names_keep_their_own_errors(self):
        for args, err in (
                (["add", self.BAD], "bad crew name 'a\\udcffb'"),
                (["add", "new", "--agent", self.BAD], None),
                (["remove", self.BAD], "no crew member named 'a\\udcffb'"),
                (["set", "model", "x", "--for", self.BAD], "no crew member 'a\\udcffb'"),
                (["init", "--root", self.other, "--name", self.BAD],
                 "bad project name 'a\\udcffb' (use a-z, 0-9, - and _)")):
            with self.subTest(args=args[:2]):
                r = self.fails(*args, cwd=self.root)
                if err is None:
                    self.assertTrue(r.err.startswith("rex-crew: unknown agent 'a\\udcffb'; "), r)
                else:
                    self.assertEqual(r.err, "rex-crew: %s\n" % err)
                self.assertUnchanged(self.before)


class RemoveCloseTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.blocks = self.crew_tab()

    def test_remove_keeps_the_pane(self):
        r = self.ok("remove", "rev", cwd=self.root)
        self.assertEqual((r.out, r.err), ("removed rev\n", ""))
        self.assertEqual([m["name"] for m in self.crew_json("demo")["crew"]], ["dev"])
        self.assertEqual(sorted(self.state("demo")["crew"]), ["dev"])   # forgotten
        rex = self.fake_rex()
        self.assertIn(self.blocks["rev"], rex.blocks)                     # still open
        self.assertEqual(self.rex_calls(), [])

    def test_close(self):
        r = self.ok("remove", "rev", "--close", cwd=self.root)
        self.assertEqual((r.out, r.err), ("removed rev\n", ""))
        rex = self.fake_rex()
        self.assertNotIn(self.blocks["rev"], rex.blocks)
        self.assertIn(self.blocks["dev"], rex.blocks)
        self.assertEqual([c["argv"] for c in self.rex_calls()],
                         [["block", "close", "-s", self.blocks["rev"], self.blocks["rev"]]])
        self.assertEqual(sorted(self.state("demo")["crew"]), ["dev"])

    def test_close_a_pane_that_is_gone(self):
        rex = self.fake_rex()
        del rex.blocks[self.blocks["rev"]]
        rex.save()
        r = self.fails("remove", "rev", "--close", cwd=self.root)
        # Removed from the crew all the same; the pane is what the error is about.
        self.assertEqual(r.out, "removed rev\n")
        self.assertTrue(r.err.startswith("rex-crew: but its pane %s is still open: "
                                         % self.blocks["rev"]), r)
        self.assertEqual(r.err.count("\n"), 1)
        self.assertEqual([m["name"] for m in self.crew_json("demo")["crew"]], ["dev"])
        self.assertEqual(sorted(self.state("demo")["crew"]), ["dev"])

    def test_close_with_a_pane_id_that_isnt_text(self):
        # Each was a traceback before: no pane to close, so none is asked for.
        for block in (5, ["block:x"], True, {"id": "block:x"}, "", None):
            with self.subTest(block=block):
                self.ok("add", "tmp", "--agent", "shell", cwd=self.root)
                st = self.state("demo")
                st["crew"]["tmp"] = {"block_id": block, "agent": "shell"}
                self.write_json(os.path.join(self.state_home, "projects", "demo.json"), st)
                r = self.run_cli("remove", "tmp", "--close", cwd=self.root)
                self.assertEqual((r.code, r.out, r.err), (0, "removed tmp\n", ""))
                self.assertEqual(sorted(self.state("demo")["crew"]), ["dev", "rev"])
        self.assertEqual(self.rex_calls(), [])

    def test_close_without_rex(self):
        self.env["REX_BIN"] = os.path.join(self.base, "no-such-rex")
        r = self.fails("remove", "dev", "--close", cwd=self.root)
        self.assertEqual(r.out, "")
        self.assertEqual(r.err.count("\n"), 1, r)
        # The crew.json is written before rex is looked for: dev is gone from it.
        self.assertEqual([m["name"] for m in self.crew_json("demo")["crew"]], ["rev"])


if __name__ == "__main__":
    unittest.main()
