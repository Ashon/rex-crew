"""Files rex-crew can't read or write (an agent's sandbox, a read-only
folder, a folder where a file should be): one line, "rex-crew: PATH:
STRERROR", and exit 1, never a traceback. PATH is the file rex-crew meant to
write, not the temp file beside it, so the line holds no pid and every build
prints the same one. Nothing half-written stays behind."""

import os
import subprocess
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class OsErrorTest(CliCase):

    def read_only(self, path):
        os.chmod(path, 0o555)
        self.addCleanup(os.chmod, path, 0o755)

    def failed(self, *args, **kw):
        """Run it: exit 1, nothing on stdout, one line on stderr; that line."""
        r = self.fails(*args, **kw)
        self.assertEqual(r.out, "")
        self.assertEqual(r.err.count("\n"), 1, r)
        return r.err

    def test_a_crew_folder_that_cant_be_made(self):
        root = self.project_dir("locked")
        self.read_only(root)
        path = os.path.join(root, ".rex-crew", "crew.json")
        self.assertEqual(self.failed("init", "--in-repo", "--name", "locked", cwd=root),
                         "rex-crew: %s: Permission denied\n" % path)
        self.assertEqual(self.files(root), [])
        self.assertEqual(self.registry(), {})

    def test_a_crew_json_that_cant_be_written(self):
        root = self.init_crew()
        path = self.home_crew_path("demo")
        before = self.snapshot()
        self.read_only(os.path.dirname(path))
        for args in (["add", "docs"], ["remove", "rev"], ["add", "dev", "--role", "Builds"]):
            with self.subTest(args=args):
                self.assertEqual(self.failed(*args, cwd=root),
                                 "rex-crew: %s: Permission denied\n" % path)
        self.assertUnchanged(before)  # the crew as it was, and no crew.json.tmp.PID

    def test_a_state_folder_that_cant_be_written(self):
        root = self.init_crew()
        projects = os.path.join(self.state_home, "projects")
        os.makedirs(projects, exist_ok=True)
        before = self.snapshot()
        self.read_only(projects)
        # set takes the project's lock first: that file is the one named.
        self.assertEqual(self.failed("set", "effort", "high", cwd=root),
                         "rex-crew: %s: Permission denied\n" % os.path.join(projects, "demo.lock"))
        self.assertUnchanged(before)

    def test_a_folder_where_the_file_goes(self):
        # The temp file is written, then can't take the folder's place: the
        # line names crew.json, and the temp file is gone.
        root = self.project_dir("demo")
        path = self.home_crew_path("demo")
        os.makedirs(path)
        self.assertEqual(self.failed("init", "--name", "demo", "--force", cwd=root),
                         "rex-crew: %s: Is a directory\n" % path)
        self.assertEqual(os.listdir(os.path.dirname(path)), ["crew.json"])
        self.assertEqual(os.listdir(path), [])

    def test_a_file_where_the_folder_goes(self):
        # Python's makedirs says "File exists" here, which would read as if
        # crew.json were there; one level deeper it says "Not a directory".
        root = self.project_dir("flat")
        with open(os.path.join(root, ".rex-crew"), "w") as f:
            f.write("not a folder\n")
        before = self.snapshot()
        path = os.path.join(root, ".rex-crew", "crew.json")
        self.assertEqual(self.failed("init", "--in-repo", "--name", "flat", cwd=root),
                         "rex-crew: %s: Not a directory\n" % path)
        self.assertUnchanged(before)
        self.assertEqual(self.registry(), {})

    def test_a_registry_that_cant_be_written(self):
        # init writes the crew, then can't record it: said in one line. The
        # crew is there and found from its folder; the next init --force or
        # `up` records it.
        root = self.project_dir("demo")
        self.read_only(self.state_home)
        self.assertEqual(self.failed("init", "--name", "demo", cwd=root),
                         "rex-crew: %s: Permission denied\n"
                         % os.path.join(self.state_home, "projects.json"))
        self.assertEqual(self.ok("config", "--path", cwd=root).out,
                         self.home_crew_path("demo") + "\n")


class StillTracebacksTest(CliCase):
    """What the one-line net leaves alone."""

    def test_a_closed_stdout_is_not_a_file_error(self):
        # More output than a pipe holds, and a reader that left: Python's
        # own BrokenPipeError, as before (the native build dies by SIGPIPE).
        root = self.init_crew()
        log = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "w") as f:
            for i in range(4000):
                f.write('{"at": "2026-01-02T03:04:05Z", "from": "dev", "to": "leader", '
                        '"text": "%s", "status": "delivered"}\n' % ("x" * 100))
        p = subprocess.Popen(self.argv(["log", "-n", "4000"]), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=root, env=self.env)
        p.stdout.close()
        err = p.stderr.read().decode()
        p.stderr.close()
        p.wait()
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("rex-crew: ", err)

    def test_the_relay_keeps_its_traceback(self):
        # It runs in the background: its log is where the traceback is read.
        root = self.init_crew()
        projects = os.path.join(self.state_home, "projects")
        os.makedirs(projects, exist_ok=True)
        os.chmod(projects, 0o555)
        self.addCleanup(os.chmod, projects, 0o755)
        r = self.fails("-p", "demo", "relay", "--once", cwd=root)
        if self.runs_natively("relay"):
            # Native has no traceback: the one line any command gives.
            self.assertEqual(r.err, "rex-crew: %s: Permission denied\n"
                             % os.path.join(projects, "demo.relay.lock"))
            return
        self.assertIn("Traceback", r.err)
        self.assertIn("PermissionError", r.err)



if __name__ == "__main__":
    unittest.main()
