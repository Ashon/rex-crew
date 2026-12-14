"""`move --to-home` and `move --to-repo`, black-box: the files each direction
leaves, refusals that lose nothing, and `git status` around a round trip.
Converted from MoveTest and MoveGitTest."""

import os
import shutil
import subprocess
import unittest

from cli.harness import CliCase, both_paths

SAMPLE_CREW = [
    {"name": "alpha", "agent": "opencode", "role": "r1"},
    {"name": "bob", "agent": "claude", "args": ["--model", "haiku"]},
    {"name": "term", "agent": "shell"},
]

# What rex-crew writes as .rex-crew/.gitignore: for a home crew's outbox only,
# and for a repo crew (crew.json stays visible to git).
OUTBOX_ONLY_IGNORE = "# rex-crew's message outbox; nothing here belongs in git\n*\n"
REPO_CREW_IGNORE = "# Messages waiting for the rex-crew relay\noutbox/\n"


class MoveCase(CliCase):
    def repo_crew(self, root, name):
        path = os.path.join(root, ".rex-crew", "crew.json")
        self.write_json(path, {"project": name, "leader": {"agent": "claude"},
                               "crew": SAMPLE_CREW})
        return path

    def home_crew(self, name, root):
        path = self.home_crew_path(name)
        self.write_json(path, {"leader": {"agent": "claude"}, "crew": SAMPLE_CREW, "root": root})
        return path

    def read(self, path):
        with open(path) as f:
            return f.read()

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def queue_outbox(self, project):
        """A message the relay would deliver: with no Rex to reach, `send`
        queues it in the project's outbox (and writes its .gitignore)."""
        r = self.ok("-p", project, "send", "alpha", "queued")
        self.assertIn("queued for alpha", r.out)

    def kind(self, project):
        return self.ok("-p", project, "config").err.splitlines()[0].split(",")[0]


@both_paths
class MoveTest(MoveCase):
    def setUp(self):
        super().setUp()
        self.root = self.project_dir("proj")
        self.cfg_path = self.repo_crew(self.root, "proj")
        self.dot = os.path.join(self.root, ".rex-crew")
        self.brief = os.path.join(self.dot, "brief.md")
        self.write(self.brief, "Notes ✓ for the crew\n")
        self.write(os.path.join(self.dot, ".gitignore"), "outbox/\n")
        self.original = self.read_json(self.cfg_path)
        self.home = self.home_crew_path("proj")

    def test_round_trip(self):
        r = self.ok("-p", self.root, "move", "--to-home")
        cfg = self.read_json(self.home)
        self.assertEqual(cfg.pop("root"), self.root)
        self.assertEqual(cfg, self.original)
        self.assertEqual(self.read(os.path.join(os.path.dirname(self.home), "brief.md")),
                         "Notes ✓ for the crew\n")
        self.assertEqual(self.files(self.root), [".rex-crew/.gitignore"])
        self.assertEqual(self.kind(self.root), "# home crew")
        self.assertEqual(self.registry()["proj"]["config"], self.home)
        crews = os.path.join(self.config_home, "crews")
        self.assertFalse([n for n in os.listdir(crews) if n.startswith(".")])
        self.assertIn("removed %s" % self.cfg_path, r.out)
        # And back.
        self.ok("-p", "proj", "move", "--to-repo")
        self.assertEqual(self.read_json(self.cfg_path), self.original)
        self.assertEqual(self.read(self.brief), "Notes ✓ for the crew\n")
        self.assertFalse(os.path.exists(os.path.dirname(self.home)))
        self.assertEqual(self.kind(self.root), "# repo crew")
        self.assertEqual(self.registry()["proj"]["config"], self.cfg_path)

    def test_refuses_to_overwrite_home(self):
        os.makedirs(os.path.dirname(self.home))
        r = self.fails("-p", self.root, "move", "--to-home")
        self.assertIn("already exists", r.err)
        self.assertEqual(self.read_json(self.cfg_path), self.original)  # nothing lost
        self.assertTrue(os.path.isfile(self.brief))

    def test_refuses_to_overwrite_repo(self):
        self.ok("-p", self.root, "move", "--to-home")
        self.write(self.brief, "someone else's brief\n")
        r = self.fails("-p", "proj", "move", "--to-repo")
        self.assertIn("already exists", r.err)
        self.assertTrue(os.path.isfile(self.home))  # nothing lost
        self.assertFalse(os.path.exists(self.cfg_path))
        self.assertEqual(self.read(self.brief), "someone else's brief\n")

    def test_commands_follow_the_move(self):
        # What a running relay does after a move, as far as the CLI shows it:
        # the old selectors still find the moved crew.
        self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(self.ok("-p", self.root, "config", "--path").out.strip(), self.home)
        self.assertEqual(self.ok("-p", "proj", "config", "--path").out.strip(), self.home)

    def test_wrong_direction_and_flags(self):
        r = self.fails("-p", self.root, "move", "--to-repo")
        self.assertIn("already a repo crew", r.err)
        self.fails("-p", self.root, "move", code=2)
        r = self.fails("-p", self.root, "move", "--to-home", "--to-repo", code=2)
        self.assertIn("not allowed with argument", r.err)
        self.assertEqual(self.read_json(self.cfg_path), self.original)

    def test_to_repo_keeps_crew_json_visible_to_git(self):
        self.ok("-p", self.root, "move", "--to-home")
        ignore = os.path.join(self.dot, ".gitignore")
        os.remove(ignore)
        self.queue_outbox("proj")
        self.assertEqual(self.read(ignore), OUTBOX_ONLY_IGNORE)
        self.ok("-p", "proj", "move", "--to-repo")
        self.assertEqual(self.read(ignore), REPO_CREW_IGNORE)
        # A .gitignore the user wrote is left alone.
        self.ok("-p", "proj", "move", "--to-home")
        self.write(ignore, "mine\n")
        self.ok("-p", "proj", "move", "--to-repo")
        self.assertEqual(self.read(ignore), "mine\n")

    def test_to_repo_names_files_left_in_the_home_folder(self):
        self.ok("-p", self.root, "move", "--to-home")
        folder = os.path.dirname(self.home)
        self.write(os.path.join(folder, "notes.txt"), "mine")
        r = self.ok("-p", "proj", "move", "--to-repo")
        self.assertIn("kept %s: it still holds notes.txt" % folder, r.out)
        self.assertTrue(os.path.isfile(os.path.join(folder, "notes.txt")))

    def test_without_brief(self):
        os.remove(self.brief)
        self.ok("-p", self.root, "move", "--to-home")
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.home), "brief.md")))
        self.ok("-p", "proj", "move", "--to-repo")
        self.assertFalse(os.path.exists(self.brief))
        self.assertEqual(self.rex_calls(), [])


@both_paths
class MoveTakenBackTest(MoveCase):
    """A step that fails after the new copy was checked: what was done is
    taken back, and one line says nothing was moved. Before, the crew was
    left in both places, and the repo's copy is the one that wins: a failed
    `move --to-repo` changed which crew.json was live."""

    def setUp(self):
        super().setUp()
        self.root = self.project_dir("proj")
        self.dot = os.path.join(self.root, ".rex-crew")
        self.home = self.home_crew_path("proj")

    def cant_change(self, path):
        mode = os.stat(path).st_mode & 0o777
        os.chmod(path, mode & 0o555)
        self.addCleanup(lambda: os.path.exists(path) and os.chmod(path, mode))
        return mode

    def home_one(self):
        self.home_crew("proj", self.root)
        self.write(os.path.join(os.path.dirname(self.home), "brief.md"), "Notes\n")
        self.ok("-p", "proj", "config")
        return self.snapshot()

    def repo_one(self):
        path = self.repo_crew(self.root, "proj")
        self.write(os.path.join(self.dot, "brief.md"), "Notes\n")
        self.write(os.path.join(self.dot, ".gitignore"), REPO_CREW_IGNORE)
        self.ok("-p", self.root, "config")
        return path, self.snapshot()

    def refused(self, before, *args):
        r = self.fails(*args)
        self.assertEqual(r.out, "")
        self.assertEqual(r.err.count("\n"), 1, r)
        self.assertUnchanged(before)
        return r.err

    def test_to_repo_with_a_folder_where_gitignore_goes(self):
        before = self.home_one()
        ignore = os.path.join(self.dot, ".gitignore")
        os.makedirs(ignore)
        err = self.refused(before, "-p", "proj", "move", "--to-repo")
        self.assertEqual(err, "rex-crew: %s: Is a directory; nothing was moved\n" % ignore)
        self.assertEqual(os.listdir(self.dot), [".gitignore"])   # no crew.json, no brief.md
        self.assertEqual(self.ok("-p", "proj", "config", "--path").out, self.home + "\n")
        os.rmdir(ignore)
        self.ok("-p", "proj", "move", "--to-repo")                # and it can be done after all
        self.assertEqual(self.kind(self.root), "# repo crew")

    def test_to_repo_when_the_home_copy_cant_be_removed(self):
        before = self.home_one()
        mode = self.cant_change(os.path.dirname(self.home))
        err = self.refused(before, "-p", "proj", "move", "--to-repo")
        self.assertEqual(err, "rex-crew: %s: Permission denied; nothing was moved\n" % self.home)
        self.assertFalse(os.path.exists(self.dot))                # the folder it made, too
        self.assertEqual(self.ok("-p", "proj", "config", "--path").out, self.home + "\n")
        os.chmod(os.path.dirname(self.home), mode)
        self.ok("-p", "proj", "move", "--to-repo")

    def test_to_home_when_the_repo_copy_cant_be_removed(self):
        path, before = self.repo_one()
        mode = self.cant_change(self.dot)
        err = self.refused(before, "-p", self.root, "move", "--to-home")
        self.assertEqual(err, "rex-crew: %s: Permission denied; nothing was moved\n" % path)
        self.assertFalse(os.path.exists(os.path.dirname(self.home)))   # or a retry would refuse
        os.chmod(self.dot, mode)
        self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(self.kind("proj"), "# home crew")

    def test_to_home_when_its_gitignore_cant_be_rewritten(self):
        # The last file step: crew.json and brief.md were already removed, and come back.
        path, before = self.repo_one()
        ignore = os.path.join(self.dot, ".gitignore")
        self.cant_change(ignore)
        err = self.refused(before, "-p", self.root, "move", "--to-home")
        self.assertEqual(err, "rex-crew: %s: Permission denied; nothing was moved\n" % ignore)
        self.assertFalse(os.path.exists(os.path.dirname(self.home)))
        self.assertEqual(self.ok("-p", self.root, "config", "--path").out, path + "\n")

    def test_when_the_registry_cant_be_written(self):
        before = self.home_one()
        registry = os.path.join(self.state_home, "projects.json")
        if not os.path.exists(registry):
            self.write_json(registry, {})
            before = self.snapshot()
        os.makedirs(os.path.join(self.state_home, "projects"), exist_ok=True)  # for the lock
        self.cant_change(self.state_home)       # projects.json.tmp.PID can't be made
        err = self.refused(before, "-p", "proj", "move", "--to-repo")
        self.assertEqual(err, "rex-crew: %s: Permission denied; nothing was moved\n" % registry)
        self.assertFalse(os.path.exists(self.dot))
        self.assertTrue(os.path.isfile(self.home))


@unittest.skipUnless(shutil.which("git"), "no git")
class MoveGitTest(MoveCase):
    """A round trip leaves `git status` as it was (a real git, in a temp repo)."""

    def git(self, *args):
        # The harness env: no system or user git config, no ssh, no climbing out.
        return subprocess.run(["git", "-C", self.root] + list(args), capture_output=True,
                              text=True, check=True, env=self.env).stdout

    def setUp(self):
        super().setUp()
        self.root = self.project_dir("gitproj")
        self.git("init", "-q")
        self.commit("base", "--allow-empty")

    def commit(self, message, *extra):
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", *extra,
                 "-m", message)

    def status(self):
        return self.git("status", "--short", "--untracked-files=all")

    def test_round_trip_from_home_is_clean(self):
        self.home_crew("gitproj", self.root)
        self.queue_outbox("gitproj")
        self.assertEqual(self.status(), "")
        self.ok("-p", "gitproj", "move", "--to-repo")
        self.assertIn(".rex-crew/crew.json", self.status())  # committable
        self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(self.status(), "")
        self.assertEqual(self.read(os.path.join(self.root, ".rex-crew", ".gitignore")),
                         OUTBOX_ONLY_IGNORE)

    def test_a_gitignore_that_isnt_utf8_is_the_users_own(self):
        """Read as text, such a file was a traceback in the middle of a move:
        to home after the repo copy was gone and before the registry knew of
        the new one; to the repo with both copies there. It is the user's
        file: kept as it is, and the move goes through."""
        self.home_crew("gitproj", self.root)
        ignore = os.path.join(self.root, ".rex-crew", ".gitignore")
        theirs = b"# caf\xe9\n*.tmp\n"
        os.makedirs(os.path.dirname(ignore), exist_ok=True)
        for there, back in ((["-p", "gitproj", "move", "--to-repo"], "repo crew"),
                            (["-p", self.root, "move", "--to-home"], "home crew")):
            with self.subTest(to=back):
                with open(ignore, "wb") as f:
                    f.write(theirs)
                r = self.ok(*there)
                self.assertEqual(r.err, "")
                self.assertTrue(r.out.startswith("moved crew gitproj to %s, " % back), r)
                with open(ignore, "rb") as f:
                    self.assertEqual(f.read(), theirs)
                self.assertEqual(self.kind("gitproj"), "# " + back)

    def test_line_ends_dont_make_its_own_gitignore_the_users(self):
        self.home_crew("gitproj", self.root)
        ignore = os.path.join(self.root, ".rex-crew", ".gitignore")
        os.makedirs(os.path.dirname(ignore), exist_ok=True)
        with open(ignore, "wb") as f:
            f.write(OUTBOX_ONLY_IGNORE.replace("\n", "\r\n").encode())
        self.ok("-p", "gitproj", "move", "--to-repo")
        self.assertEqual(self.read(ignore), REPO_CREW_IGNORE)
        with open(ignore, "wb") as f:
            f.write(REPO_CREW_IGNORE.replace("\n", "\r").encode())
        self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(self.read(ignore), OUTBOX_ONLY_IGNORE)

    def test_round_trip_without_an_outbox_is_clean(self):
        self.home_crew("gitproj", self.root)
        self.ok("-p", "gitproj", "move", "--to-repo")
        self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(self.status(), "")

    def test_git_words_that_arent_utf8(self):
        """Only git's exit status is read. Its words were decoded too, so a
        git that complains in other bytes was a traceback."""
        self.home_crew("gitproj", self.root)
        with open(os.path.join(self.root, ".git", "config"), "ab") as f:
            f.write(b"[core]\n\tautocrlf = a\xffb\n")
        said = subprocess.run(["git", "-C", self.root, "ls-files"], capture_output=True,
                              env=self.env)
        self.assertEqual((said.returncode, b"a\xffb" in said.stderr), (128, True), said)
        r = self.ok("-p", "gitproj", "move", "--to-repo")
        self.assertEqual(r.err, "")
        self.assertTrue(r.out.startswith("moved crew gitproj to repo crew, "), r)
        r = self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(r.err, "")
        self.assertTrue(r.out.startswith("moved crew gitproj to home crew, "), r)

    def test_a_tracked_gitignore_is_left_alone(self):
        self.repo_crew(self.root, "gitproj")
        ignore = os.path.join(self.root, ".rex-crew", ".gitignore")
        self.write(ignore, REPO_CREW_IGNORE)
        self.git("add", ".rex-crew")
        self.commit("crew")
        self.ok("-p", self.root, "move", "--to-home")
        self.assertEqual(self.read(ignore), REPO_CREW_IGNORE)
        self.assertEqual(self.status(), " D .rex-crew/crew.json\n")  # for the user to commit

    def test_warns_when_git_would_ignore_crew_json(self):
        self.home_crew("gitproj", self.root)
        self.write(os.path.join(self.root, ".gitignore"), ".rex-crew/\n")
        r = self.ok("-p", "gitproj", "move", "--to-repo")
        self.assertIn("warning: git ignores", r.out)


if __name__ == "__main__":
    unittest.main()
