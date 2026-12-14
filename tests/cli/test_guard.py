"""tests/guard.py: a test can't start rex-crew, the native binary or
install.sh with the user's home, the real Rex or the real REX_* variables,
whatever it uses to start it. Nothing is started here: the paths don't
exist, so a refusal that came too late would be a FileNotFoundError."""

import json
import os
import pathlib
import pwd
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import guard
from cli.harness import DEFAULT_BIN, CliCase

NOWHERE = "/nonexistent-for-the-guard"
BUILD = NOWHERE + "/bin/rex-crew"
NATIVE = NOWHERE + "/libexec/rex-crew-native"
PYTHON = NOWHERE + "/python3"
SAFE = {"PATH": "/usr/bin:/bin", "HOME": NOWHERE + "/home", "REX_BIN": NOWHERE + "/rex"}
TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL = "HOME is the real home"


class GuardCase(unittest.TestCase):

    def setUp(self):
        # Whatever this suite was started with (a decoy HOME, none at all):
        # here the real home is the passwd entry's, and it is this process's.
        self.home = pwd.getpwuid(os.getuid()).pw_dir
        patch = mock.patch.dict(os.environ, {"HOME": self.home})
        patch.start()
        self.addCleanup(patch.stop)

    def refused(self, why, call, *args, **kw):
        with self.assertRaises(guard.RealEnvironment) as caught:
            call(*args, **kw)
        self.assertIn("refusing to start", str(caught.exception))
        self.assertIn(why, str(caught.exception))

    def started(self, call, *args, **kw):
        """Let through: the guard has nothing against it, so it gets as far
        as finding out that the program isn't there."""
        with self.assertRaises(OSError):
            call(*args, **kw)


class GuardTest(GuardCase):

    def test_it_is_in_place_in_every_test_process(self):
        self.assertTrue(guard.installed())
        before = (subprocess.Popen.__init__, os.system, os.execv, os.posix_spawn, os.spawnv)
        guard.install()     # again: nothing is wrapped twice
        self.assertEqual((subprocess.Popen.__init__, os.system, os.execv, os.posix_spawn,
                          os.spawnv), before)
        # Each way into the tests imports it, before it changes os.environ.
        probe = "import %s, guard, subprocess; assert guard.installed()"
        subprocess.run([sys.executable, "-c", probe % "cli"], cwd=TESTS, check=True)
        # tests/cli/ has it from its package; every module beside it must
        # import it itself (a new one is found here by its name).
        beside = sorted(n for n in os.listdir(TESTS) if re.match(r"test_\w+\.py$", n))
        self.assertIn("test_rex_crew.py", beside)
        for name in beside + ["parity.py"]:
            with open(os.path.join(TESTS, name)) as f:
                source = f.read()
            at = re.search(r"^import guard\b", source, re.M)
            self.assertTrue(at, "%s doesn't import guard" % name)
            self.assertNotIn("os.environ[", source[:at.start()], name)
            self.assertNotIn("os.environ.", source[:at.start()], name)
        # It isn't an Exception: `except Exception` can't make it a pass.
        self.assertFalse(issubclass(guard.RealEnvironment, Exception))

    def test_no_home_or_the_real_one(self):
        for env, why in ((dict(SAFE, HOME=None), "HOME isn't set"),
                         (dict(SAFE, HOME=""), "HOME isn't set"), (None, REAL),
                         (dict(os.environ), REAL), (dict(SAFE, HOME=self.home + "/"), REAL)):
            env = env and {k: v for k, v in env.items() if v is not None}
            for argv in ([NATIVE, "send", "dev", "hi"], [BUILD, "status"],
                         [PYTHON, BUILD, "status"], [PYTHON, "-X", "utf8", BUILD, "status"],
                         ["python3.13t", "-B", "-W", "error", BUILD],
                         ["/bin/sh", NOWHERE + "/install.sh", "--rex"],
                         ["/bin/sh", "-c", '"$0" version', NATIVE],
                         ["/bin/sh", "-c", "%s version | cat" % BUILD],
                         ["bash", "-lc", "cd /tmp;%s>/dev/null" % BUILD],
                         ["sh", "-o", "errexit", NOWHERE + "/install.sh"],
                         ["/usr/bin/env", "X=1", BUILD, "version"],
                         ["/usr/bin/time", BUILD], ["arch", "-arm64", NATIVE, "version"],
                         [PYTHON, "-c", "import runpy; runpy.run_path(%r)" % BUILD],
                         [PYTHON, "-c", "import sys", BUILD], [PYTHON, "-m", "runpy", BUILD],
                         ["tool", "--bin=%s" % NATIVE],
                         [NATIVE.encode(), b"send", b"hi\xff"], (BUILD, "status"),
                         iter([BUILD, "status"]), pathlib.Path(BUILD), [pathlib.Path(BUILD)]):
                with self.subTest(env=env and sorted(env), argv=argv):
                    self.refused(why, subprocess.run, argv, env=env, capture_output=True)

    def test_every_way_to_start_a_process(self):
        none = {k: v for k, v in SAFE.items() if k != "HOME"}
        self.refused("HOME isn't set", subprocess.Popen, [BUILD], env=none)
        self.refused("HOME isn't set", subprocess.Popen, args=[BUILD], env=none)
        self.refused(REAL, subprocess.check_output, [BUILD, "version"])
        self.refused(REAL, subprocess.check_call, [BUILD, "version"])
        self.refused(REAL, subprocess.getoutput, "%s version" % BUILD)
        self.refused(REAL, subprocess.call, "%s version" % BUILD, shell=True)
        self.refused(REAL, os.system, "%s version" % NATIVE)
        self.refused(REAL, os.popen, "true;%s version" % BUILD)
        self.refused(REAL, os.execv, BUILD, [BUILD, "version"])
        self.refused(REAL, os.execvp, BUILD, [BUILD, "version"])
        self.refused(REAL, os.execl, NATIVE, NATIVE, "version")
        self.refused("HOME isn't set", os.execve, BUILD, [BUILD, "version"], none)
        self.refused("HOME isn't set", os.execve, path=BUILD, argv=[BUILD], env=none)
        self.refused("HOME isn't set", os.execvpe, BUILD, [BUILD, "version"], none)
        self.refused("HOME isn't set", os.posix_spawn, NATIVE, [NATIVE, "version"], none)
        self.refused("HOME isn't set", os.posix_spawnp, NATIVE, [NATIVE, "version"], none)
        self.refused("HOME isn't set", os.spawnve, os.P_WAIT, BUILD, [BUILD, "version"], none)
        self.refused("HOME isn't set", os.spawnvpe, os.P_WAIT, BUILD, [BUILD], none)
        self.refused(REAL, os.spawnv, os.P_WAIT, NATIVE, [NATIVE, "version"])
        self.refused(REAL, os.spawnvp, os.P_WAIT, NATIVE, [NATIVE, "version"])
        self.refused(REAL, os.spawnl, os.P_WAIT, NATIVE, NATIVE, "version")
        # The program apart from what its argv calls it.
        self.refused(REAL, subprocess.run, ["anything", "version"], executable=NATIVE)
        self.refused(REAL, subprocess.run, ["anything", BUILD], executable=PYTHON)
        self.refused(REAL, os.execv, PYTHON, ["python3", BUILD])
        self.refused(REAL, os.execv, NATIVE, ["anything", "version"])
        # shell=True with a list: sh -c ITEM0 ITEM1...
        self.refused(REAL, subprocess.run, ["%s version" % BUILD, "x"], shell=True)
        self.refused(REAL, subprocess.run, ['"$0" version', BUILD], shell=True)
        # Positional arguments: executable, shell and env.
        self.refused(REAL, subprocess.Popen, ["x"], -1, NATIVE)
        self.refused(REAL, subprocess.Popen, "%s version" % BUILD, -1, None, None, None, None,
                     None, True, True)
        self.refused("HOME isn't set", subprocess.Popen, [BUILD], -1, None, None, None, None,
                     None, True, False, None, none)

    def test_a_forked_child_says_so_and_ends(self):
        # Raising in the child would leave a second test runner behind.
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.dup2(w, 2)
                os.execv(BUILD, [BUILD, "version"])
            finally:
                os._exit(3)     # not reached: the guard ends the child itself
        os.close(w)
        with os.fdopen(r) as f:
            said = f.read()
        self.assertEqual(os.waitpid(pid, 0)[1] >> 8, 97)
        self.assertIn("refusing to start %s version: %s" % (BUILD, REAL), said)

    def test_variables_of_the_real_environment(self):
        real = {"REX_SERVER": "unix:///real/server.sock", "REX_BLOCK": "block:real",
                "REX_SESSION": "session:real", "REX_CONFIG": "/real/init.lua",
                "REX_CREW_HOME": "/real/state", "REX_CREW_HOSTS": "pro",
                "REX_CREW_SERVER_INSTANCE": "abc", "REX_CREW_SOMETHING_NEW": "1"}
        with mock.patch.object(guard, "REAL_VARS", real):
            for name, value in real.items():
                with self.subTest(name=name):
                    self.refused("%s comes from the real environment" % name, subprocess.run,
                                 [BUILD, "status"], env=dict(SAFE, **{name: value}))
                    # A value of the test's own is what tests are made of. (A
                    # path from the root: the tests may run inside the home.)
                    self.started(subprocess.run, [BUILD, "status"],
                                 env=dict(SAFE, **{name: "/a-test-value"}))
            # Every reason is named, not only the first.
            both = dict(SAFE, REX_BLOCK="block:real", REX_CREW_HOME="/real/state")
            self.refused("REX_BLOCK comes from the real environment (block:real); "
                         "REX_CREW_HOME comes from the real environment (/real/state)",
                         subprocess.run, [BUILD], env=both)

    def test_what_counts_as_real(self):
        homes, names, rex = guard._real({
            "HOME": "/a/decoy", "REX_SERVER": "s", "REX_BLOCK": "", "REX_CREW_HOME": "h",
            "REX_CREW_HOSTS": "x.invalid", "REX_CREW_TEST_NATIVE": "send",
            "REX_CREW_TEST_BIN": "/x", "REX_BIN": "/rex", "REX_CREW_NAME": "dev",
            "REX_CREW_PROJECT": "demo", "REX_CREW_IMPL": "python", "REX_CREW_NO_RELAY": "1",
            "REX_CREW_PYTHON": "/p", "PATH": NOWHERE})
        # The passwd entry's home, also when HOME is a decoy; and that decoy.
        self.assertEqual(homes, {os.path.realpath(self.home), "/a/decoy"})
        self.assertIn(os.path.realpath(self.home), guard.REAL_HOMES)
        # Not the suite's own knobs, not what is set to nothing, and not the
        # variables that are words: a member called "dev" tests one.
        self.assertEqual(names, {"REX_SERVER": "s", "REX_CREW_HOME": "h",
                                 "REX_CREW_HOSTS": "x.invalid"})
        self.assertIsNone(rex)
        # Read when the tests started, not when asked.
        with mock.patch.dict(os.environ, {"REX_BLOCK": "block:of-a-test"}):
            self.assertNotEqual(guard.REAL_VARS.get("REX_BLOCK"), "block:of-a-test")

    def test_a_worker_is_told_what_the_run_started_from(self):
        # tests/run.py lists the tests by importing them, test_rex_crew.py
        # changes HOME and REX_SERVER when imported, and the workers inherit
        # that: what was real comes with it.
        probe = ("import guard, json; print(json.dumps([sorted(guard.REAL_HOMES), "
                 "guard.REAL_VARS, guard.REAL_REX]))")
        # (A folder that exists: Apple's python3 keeps its bytecode under HOME.)
        made = tempfile.TemporaryDirectory()
        self.addCleanup(made.cleanup)
        env = dict(os.environ, HOME=made.name, REX_SERVER="unix:///made/on/the/way.sock",
                   REX_BLOCK="block:made-on-the-way")
        out = subprocess.run([sys.executable, "-c", probe], cwd=TESTS, env=env, check=True,
                             capture_output=True, text=True).stdout
        self.assertEqual(json.loads(out),
                         [sorted(guard.REAL_HOMES), guard.REAL_VARS, guard.REAL_REX])
        # The first process of a run reads its own.
        del env[guard.HANDED]
        homes, names, _ = json.loads(subprocess.run(
            [sys.executable, "-c", probe], cwd=TESTS, env=env, check=True, capture_output=True,
            text=True).stdout)
        self.assertIn(os.path.realpath(made.name), homes)
        self.assertEqual(names["REX_BLOCK"], "block:made-on-the-way")

    def test_folders_inside_the_real_home(self):
        for name in guard.FOLDERS:
            with self.subTest(name=name):
                self.refused("%s is inside the real home" % name, subprocess.run, [BUILD],
                             env=dict(SAFE, **{name: os.path.join(self.home, ".x", "y")}))
                self.started(subprocess.run, [BUILD],
                             env=dict(SAFE, **{name: tempfile.gettempdir() + "/x"}))
        self.assertFalse(guard.in_home(self.home + "-other/x"))
        # A folder that isn't given from the root counts from where the tests
        # run: inside the home when the checkout is.
        here = {os.path.realpath(os.getcwd())}
        with mock.patch.object(guard, "REAL_HOMES", here):
            self.refused("REX_CREW_HOME is inside the real home (state)", subprocess.run,
                         [BUILD], env=dict(SAFE, HOME="/a-home", REX_CREW_HOME="state"))
        if not guard.in_home(os.getcwd()):
            self.started(subprocess.run, [BUILD], env=dict(SAFE, REX_CREW_HOME="state"))

    def test_the_real_rex(self):
        # Without REX_BIN or REX_SERVER a build looks on PATH, then in
        # /Applications: only a rex of the test's own on PATH will do.
        why = "neither REX_BIN nor REX_SERVER is set"
        env = {k: v for k, v in SAFE.items() if k != "REX_BIN"}
        self.refused(why, subprocess.run, [BUILD], env=env)
        self.refused(why, subprocess.run, [BUILD], env=dict(env, PATH=""))
        self.started(subprocess.run, [BUILD], env=dict(env, REX_SERVER="unix:///tmp/x.sock"))
        with tempfile.TemporaryDirectory() as tmp:
            rex = os.path.join(tmp, "rex")
            with open(rex, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(rex, 0o755)
            self.started(subprocess.run, [BUILD], env=dict(env, PATH=tmp + ":/usr/bin"))
            # REX_CREW_TEST_REX_CANDIDATES is no rex of the test's own: only the
            # native build reads it, and the guard can't tell which side runs.
            self.refused(why, subprocess.run, [BUILD], env=dict(
                env, PATH="/usr/bin:/bin", REX_CREW_TEST_REX_CANDIDATES=rex))
            with mock.patch.object(guard, "REAL_REX", os.path.realpath(rex)):
                self.refused(why, subprocess.run, [BUILD], env=dict(env, PATH=tmp))
                # REX_BIN naming the real rex is no better than finding it,
                # unless the server is the test's own.
                named = "REX_BIN is the real rex"
                link = os.path.join(tmp, "link")
                os.symlink(rex, link)
                for path in (rex, link):
                    self.refused(named, subprocess.run, [BUILD], env=dict(env, REX_BIN=path))
                    self.started(subprocess.run, [BUILD], env=dict(
                        env, REX_BIN=path, REX_SERVER="unix:///tmp/x.sock"))
            self.started(subprocess.run, [BUILD], env=dict(env, REX_BIN=rex))
        self.refused("REX_BIN is the real rex", subprocess.run, [BUILD],
                     env=dict(env, REX_BIN="/Applications/Rex.app/Contents/MacOS/rex"))
        self.started(subprocess.run, [BUILD], env=dict(env, REX_BIN="/nowhere/no-rex"))

    def test_a_command_line_that_sets_its_own_environment(self):
        why = "sets its own environment"
        for argv in (["env", "-i", "PATH=/usr/bin:/bin", NATIVE, "send", "dev", "hi"],
                     ["/usr/bin/env", "-u", "HOME", BUILD], ["env", "HOME=/tmp/x", BUILD],
                     ["sh", "-c", "HOME= %s status" % BUILD],
                     ["sh", "-c", "unset HOME; %s status" % BUILD],
                     ["sh", "-c", "env -i %s status" % BUILD]):
            with self.subTest(argv=argv):
                self.refused(why, subprocess.run, argv, env=SAFE)
        self.refused(why, os.system, "env -u HOME %s" % BUILD)

    def test_a_build_by_another_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = os.path.join(tmp, "rex-crew")
            open(build, "w").close()
            link, other = os.path.join(tmp, "chain"), os.path.join(tmp, "rex-crew-0.9")
            os.symlink(build, link)
            open(other, "w").close()
            self.assertTrue(guard.named(link))          # a link to one
            self.assertFalse(guard.named(other))
            with mock.patch.dict(os.environ, {"REX_CREW_TEST_BIN": other}):
                self.assertTrue(guard.named(other))     # the build under test
            # A folder called rex-crew (a checkout) isn't a build.
            folder = os.path.join(tmp, "checkout", "rex-crew")
            os.makedirs(folder)
            self.assertFalse(guard.named(folder))
            self.assertFalse(guard.is_rex_crew(["ls", folder]))
            self.assertFalse(guard.is_rex_crew(["sh", "-c", "ls %s/bin" % folder]))
        self.assertTrue(guard.named("rex-crew"))        # found on PATH: never looked up

    def test_a_home_and_a_rex_of_its_own_are_let_through(self):
        for argv in ([BUILD, "status"], [NATIVE, "version"], [PYTHON, BUILD],
                     ["/usr/bin/env", "X=1", BUILD, "version"]):
            with self.subTest(argv=argv):
                self.assertEqual(guard.problems(SAFE), [])
                guard.check(argv, SAFE)
        self.started(subprocess.run, [BUILD, "status"], env=SAFE)
        self.started(subprocess.run, [BUILD],
                     env={os.fsencode(k): os.fsencode(v) for k, v in SAFE.items()})

    def test_other_programs_are_none_of_its_business(self):
        for argv in (["true"], ["ls", DEFAULT_BIN], ["otool", "-L", NATIVE], ["cp", BUILD, "x"],
                     ["git", "-C", NOWHERE + "/rex-crew-test-x/a b", "status"],
                     [PYTHON, "-c", "pass"], [PYTHON, "-m", "unittest", "cli.test_guard"],
                     ["/bin/sh", "-c", "ls /tmp/rex-crew-test-abc1/work >/dev/null 2>&1"],
                     ["/bin/sh", "-c", "ls /src/rex-crew/tests"], [PYTHON, "x-rex-crew.py"]):
            with self.subTest(argv=argv):
                self.assertFalse(guard.is_rex_crew(argv))
        subprocess.run(["true"], check=True)    # with the real HOME: not asked


class HarnessTest(CliCase):

    def test_the_harness_passes_it(self):
        self.assertEqual(guard.problems(self.env), [])
        self.ok("version")

    def test_a_test_that_drops_its_home_is_stopped(self):
        del self.env["HOME"]
        with self.assertRaises(guard.RealEnvironment):
            self.run_cli("version")
        self.env["HOME"] = pwd.getpwuid(os.getuid()).pw_dir
        with self.assertRaises(guard.RealEnvironment):
            self.run_cli("version")


if __name__ == "__main__":
    unittest.main()
