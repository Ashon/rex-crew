"""Home crews and repo crews, black-box: which crew a command finds from where,
`-p` by name, path and crew folder, `init`, and what `config`, `projects` and
`brief` say about a home crew. Converted from HomeResolutionTest,
HomeSelectionTest, CrewsDirPathTest, HomeInitTest and HomeOutputTest."""

import json
import os
import re
import shutil
import unittest

from cli.harness import CliCase, both_paths

SAMPLE_CREW = [
    {"name": "alpha", "agent": "opencode", "role": "r1"},
    {"name": "bob", "agent": "claude", "args": ["--model", "haiku"]},
    {"name": "term", "agent": "shell"},
]


class HomeCrewCliCase(CliCase):
    """Crews written as files, the way a user's machine has them."""

    def dir(self, *parts):
        path = os.path.join(self.work, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def home_crew(self, name, root, **extra):
        cfg = {"leader": {"agent": "claude"}, "crew": SAMPLE_CREW, "root": root}
        cfg.update(extra)
        path = self.home_crew_path(name)
        self.write_json(path, cfg)
        return path

    def repo_crew(self, root, name="repo", register=False):
        """A repo crew; register=True makes it with `init --in-repo` first, which
        records it in the registry (only init, move and up do)."""
        if register:
            self.ok("init", "--in-repo", "--root", root, "--name", name)
        path = os.path.join(root, ".rex-crew", "crew.json")
        self.write_json(path, {"project": name, "leader": {"agent": "claude"},
                               "crew": SAMPLE_CREW})
        return path

    def found(self, cwd=None, project=None, **kw):
        """The crew.json a command uses, from cwd or with -p project."""
        args = (["-p", project] if project is not None else []) + ["config", "--path"]
        return self.ok(*args, cwd=cwd, **kw).out.strip()

    def not_found(self, cwd=None, project=None, **kw):
        args = (["-p", project] if project is not None else []) + ["config", "--path"]
        return self.fails(*args, cwd=cwd, **kw).err


class HomeResolutionTest(HomeCrewCliCase):
    def test_home_crew_from_its_root_and_below(self):
        root = self.dir("app")
        path = self.home_crew("app", root)
        self.assertEqual(self.found(root), path)
        self.assertEqual(self.found(self.dir("app", "src", "deep")), path)
        self.assertIn("no rex-crew project here", self.not_found(self.work))

    def test_deepest_home_root_wins(self):
        outer = self.home_crew("outer", self.dir("mono"))
        inner = self.home_crew("inner", self.dir("mono", "svc"))
        self.assertEqual(self.found(self.dir("mono", "svc", "x")), inner)
        self.assertEqual(self.found(self.dir("mono", "web")), outer)

    def test_nearest_wins_between_repo_and_home(self):
        top_repo = self.repo_crew(self.dir("r1"))
        sub_home = self.home_crew("sub", self.dir("r1", "sub"))
        self.assertEqual(self.found(self.dir("r1", "sub", "x")), sub_home)
        self.assertEqual(self.found(self.dir("r1", "other")), top_repo)
        self.home_crew("top", self.dir("r2"))
        sub_repo = self.repo_crew(self.dir("r2", "sub"), name="subrepo")
        self.assertEqual(self.found(self.dir("r2", "sub", "y")), sub_repo)

    def test_same_root_uses_the_repo_crew_and_warns(self):
        root = self.dir("both")
        repo = self.repo_crew(root)
        self.home_crew("both", root)
        for cwd in (root, self.dir("both", "x")):
            r = self.ok("config", "--path", cwd=cwd)
            self.assertEqual(r.out.strip(), repo)
            self.assertEqual(r.err.count("warning"), 1, r)
            self.assertIn("using the repo crew", r.err)
            self.assertIn("the home crew both", r.err)

    def test_two_home_crews_on_one_root_are_ambiguous(self):
        root = self.dir("dup")
        self.home_crew("one", root)
        self.home_crew("two", root)
        err = self.not_found(root)
        self.assertIn("one, two", err)
        self.assertIn("-p NAME", err)

    def test_symlinks_resolve(self):
        real = self.dir("real")
        link = os.path.join(self.work, "link")
        os.symlink(real, link)
        path = self.home_crew("viaroot", link)  # root written through the link
        self.assertEqual(self.found(real), path)
        self.assertEqual(self.found(self.dir("link", "sub")), path)
        brief = self.ok("-p", "viaroot", "brief", "leader").lines()
        self.assertIn("Project root: %s" % real, brief)

    def test_unreadable_or_rootless_home_crews_are_ignored(self):
        bad = self.home_crew_path("bad")
        os.makedirs(os.path.dirname(bad))
        with open(bad, "w") as f:
            f.write("{nope")
        self.home_crew("noroot", None)
        rows = {r["name"]: r for r in self.ok("projects", "--json").json()}
        self.assertEqual(sorted(rows), ["bad", "noroot"])
        self.assertEqual(rows["noroot"]["root"], "")
        self.assertIn("no rex-crew project here", self.not_found(self.work))
        self.assertIn('a home crew needs "root"', self.not_found(project="noroot"))


class HomeSelectionTest(HomeCrewCliCase):
    def test_p_by_name_path_and_crew_folder(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        for explicit in ("svc", root, self.dir("svc", "x"), os.path.dirname(path)):
            self.assertEqual(self.found(project=explicit), path, explicit)

    def test_p_by_name_for_registered_repo_crews(self):
        root = self.dir("rp")
        self.repo_crew(root, name="rp", register=True)
        self.assertEqual(self.found(self.work, project="rp"),
                         os.path.join(root, ".rex-crew", "crew.json"))

    def test_from_the_working_directory(self):
        path = self.home_crew("svc", self.dir("svc"))
        self.assertEqual(self.found(self.dir("svc", "deep")), path)

    def test_no_crew_message(self):
        err = self.not_found(project=self.dir("nothing"))
        self.assertIn("no home crew", err)
        self.assertIn(os.path.join(self.config_home, "crews"), err)

    def test_registry_and_name_uniqueness(self):
        root = self.dir("svc")
        self.ok("init", "--root", root, "--name", "svc")
        path = self.home_crew_path("svc")
        self.assertEqual(self.registry()["svc"], {"root": root, "config": path})
        r = self.fails("init", "--in-repo", "--root", self.dir("elsewhere"), "--name", "svc")
        self.assertIn("the project name 'svc' is already used by %s" % path, r.err)

    def test_moved_registry_entries_still_load(self):
        # The registry points at a crew.json that moved to the repo.
        root = self.dir("svc")
        repo = self.repo_crew(root, name="svc")
        self.write_json(os.path.join(self.state_home, "projects.json"),
                        {"svc": {"root": root, "config": "/gone/crew.json"}})
        self.assertEqual(self.found(self.work, project="svc"), repo)
        self.assertEqual(self.ok("-p", "svc", "config").err.splitlines()[0],
                         "# repo crew, %s" % repo)


class CrewsDirPathTest(HomeCrewCliCase):
    """-p with a path inside the home crews folder never walks up out of it."""

    def test_deleted_home_crew_fails_clearly(self):
        path = self.home_crew("gone", self.dir("gone"))
        folder = os.path.dirname(path)
        shutil.rmtree(folder)
        for explicit in (folder, os.path.join(folder, "sub")):
            self.assertIn("home crew 'gone' is gone", self.not_found(project=explicit))

    def test_after_move_to_repo_the_old_path_still_finds_the_crew(self):
        root = self.dir("proj")
        self.repo_crew(root, name="proj")
        self.ok("-p", root, "move", "--to-home")
        baked = os.path.dirname(self.home_crew_path("proj"))  # what panes were given
        self.ok("-p", "proj", "move", "--to-repo")
        self.assertFalse(os.path.exists(baked))
        repo = os.path.join(root, ".rex-crew", "crew.json")
        self.assertEqual(self.found(project=baked), repo)
        self.assertEqual(self.ok("-p", baked, "config").err.splitlines()[0],
                         "# repo crew, %s" % repo)

    def test_crews_folder_inside_a_repo_crew_never_resolves_to_it(self):
        repo = self.dir("outer")
        self.repo_crew(repo, name="outer")
        nested = os.path.join(repo, "conf")
        env = {"REX_CREW_CONFIG_HOME": nested}
        ghost = os.path.join(nested, "crews", "ghost")
        os.makedirs(ghost)
        for explicit in (ghost, os.path.join(nested, "crews")):
            self.assertRegex(self.not_found(project=explicit, env=env), "names no crew|is gone")
        self.not_found(ghost, env=env)
        # Outside the crews folder, the repo crew is still found as usual.
        self.assertEqual(self.found(project=nested, env=env),
                         os.path.join(repo, ".rex-crew", "crew.json"))

    def test_a_crew_mid_move_is_never_found(self):
        # A move writes the crew to crews/.moving-NAME first: hidden folders
        # are not crews, even with a root, from that root or by name or path.
        root = self.dir("mv")
        hidden = os.path.join(self.config_home, "crews", ".moving-x")
        self.write_json(os.path.join(hidden, "crew.json"),
                        {"root": root, "crew": SAMPLE_CREW})
        self.assertIn("no rex-crew project here", self.not_found(root))
        self.assertIn("names no crew", self.not_found(hidden))
        self.assertIn("no project named '.moving-x'", self.not_found(project=".moving-x"))
        self.assertIn("names no crew", self.not_found(project=hidden))
        self.assertNotIn(".moving-x", [r["name"] for r in self.ok("projects", "--json").json()])

    def test_cwd_in_the_crews_folder_falls_back_to_the_pane_project(self):
        path = self.home_crew("proj", self.dir("proj"))
        ghost = os.path.join(self.config_home, "crews", "ghost")
        os.makedirs(ghost)
        self.assertEqual(self.found(ghost, env={"REX_CREW_PROJECT": "proj"}), path)
        err = self.not_found(ghost, env={"REX_CREW_PROJECT": "nope"})
        self.assertIn("home crew 'ghost' is gone", err)
        # A folder that does name a crew still wins over the env.
        self.home_crew("other", self.dir("other"))
        self.assertEqual(self.found(os.path.dirname(path), env={"REX_CREW_PROJECT": "other"}),
                         path)


@both_paths
class HomeInitTest(HomeCrewCliCase):
    def test_init_makes_a_home_crew_by_default(self):
        root = self.dir("newproj")
        r = self.ok("init", "--root", root, "--crew", "a:codex")
        path = self.home_crew_path("newproj")
        self.assertIn(path, r.out)
        self.assertIn("home crew", r.out)
        cfg = self.crew_json("newproj")
        self.assertEqual((cfg["root"], cfg["project"]), (root, "newproj"))
        self.assertEqual(cfg["crew"][0]["agent"], "codex")
        self.assertEqual(self.files(root), [])  # repo untouched
        self.assertEqual(self.registry()["newproj"]["config"], path)
        # Again: refused, then --force.
        self.assertIn("already exists", self.fails("init", "--root", root).err)
        self.ok("init", "--root", root, "--force")

    def test_init_in_repo(self):
        root = self.dir("repoproj")
        r = self.ok("init", "--in-repo", "--root", root)
        self.assertEqual(self.files(root), [".rex-crew/.gitignore", ".rex-crew/crew.json"])
        self.assertNotIn("root", self.read_json(root, ".rex-crew", "crew.json"))
        self.assertFalse(os.path.exists(self.home_crew_path("repoproj")))
        self.assertIn("repo crew", r.out)

    def test_init_refusals(self):
        root = self.dir("taken")
        self.repo_crew(root, name="taken")
        self.assertIn("move --to-home", self.fails("init", "--root", root).err)
        other = self.dir("other")
        self.ok("init", "--root", other)
        r = self.fails("init", "--root", other, "--name", "second")
        self.assertIn("already works in", r.err)  # one home crew per directory
        r = self.fails("init", "--in-repo", "--root", self.dir("x"), "--name", "other")
        self.assertIn("already used by", r.err)  # names are unique across both kinds
        r = self.fails("init", "--root", self.dir("y"), "--name", "Bad Name")
        self.assertIn("bad project name", r.err)
        r = self.fails("init", "--in-repo", "--root", other, "--name", "fresh")
        self.assertIn("move --to-repo", r.err)  # a home crew works there already
        self.assertFalse(os.path.exists(os.path.join(other, ".rex-crew", "crew.json")))


class HomeOutputTest(HomeCrewCliCase):
    def test_config_says_where(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        r = self.ok("-p", "svc", "config")
        self.assertEqual(json.loads(r.out)["root"], root)  # stdout stays JSON
        self.assertIn("home crew, %s" % path, r.err)
        self.assertEqual(self.found(project="svc"), path)

    def test_projects_lists_both_kinds(self):
        home_root = self.dir("svc")
        home = self.home_crew("svc", home_root)
        repo_root = self.dir("rp")
        repo = self.repo_crew(repo_root, name="rp", register=True)
        rows = {r["name"]: r for r in self.ok("projects", "--json").json()}
        self.assertEqual((rows["svc"]["kind"], rows["svc"]["config_path"], rows["svc"]["root"]),
                         ("home", home, home_root))
        self.assertEqual((rows["rp"]["kind"], rows["rp"]["config_path"]), ("repo", repo))
        self.assertTrue(rows["svc"]["config"] and rows["rp"]["config"])
        self.assertEqual(rows["svc"]["crew"], ["alpha", "bob", "term"])
        text = self.ok("projects").out
        self.assertIn("defined in %s" % home, text)
        self.assertRegex(text, r"svc\s+home\s+%s" % re.escape(home_root))

    def test_briefs(self):
        path = self.home_crew("svc", self.dir("svc"))
        with open(os.path.join(os.path.dirname(path), "brief.md"), "w") as f:
            f.write("HOME NOTES")
        lead = self.ok("-p", "svc", "brief", "leader").out
        self.assertIn("Crew definition: %s (home crew" % path, lead)
        self.assertIn("HOME NOTES", lead)
        self.assertNotIn(".rex-crew", lead)
        member = self.ok("-p", "svc", "brief", "alpha").out
        self.assertIn("HOME NOTES", member)
        self.assertNotIn(".rex-crew", member)
        self.assertIn("-p %s" % os.path.dirname(path), member)
        self.assertEqual(self.rex_calls(), [])


if __name__ == "__main__":
    unittest.main()
