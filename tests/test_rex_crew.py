"""Unit tests for the pure functions of bin/rex-crew.

Run from the repository root:

    python3 -m unittest discover -s tests -v

Only the standard library is used. State lives in a throwaway REX_CREW_HOME
and Rex is replaced by fakes wherever a pane would be touched. Two classes
run outside commands: RexConfigCheckTest runs `rex config check` (it loads a
file and changes nothing; skipped when no Rex CLI is found), and InstallShTest
runs install.sh in a temporary HOME with stand-ins for `claude` and `rex`.
"""

import argparse
import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import itertools
import hashlib
import json
import marshal
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Home crews live in REX_CREW_CONFIG_HOME: never the user's ~/.config/rex-crew.
# TempHomeCase gives each test its own; this covers the rest of the run.
import atexit
_CONFIG_HOME = tempfile.mkdtemp(prefix="rex-crew-config-home-")
os.environ["REX_CREW_CONFIG_HOME"] = _CONFIG_HOME
# No other hosts unless a test names them: never the user's `rex hosts`.
os.environ["REX_CREW_HOSTS"] = ""
atexit.register(shutil.rmtree, _CONFIG_HOME, True)
_loader = importlib.machinery.SourceFileLoader("rex_crew", os.path.join(ROOT, "bin", "rex-crew"))
_spec = importlib.util.spec_from_loader("rex_crew", _loader)
rc = importlib.util.module_from_spec(_spec)
_loader.exec_module(rc)

# Nothing may read the user's real host list or start a real background
# refresh by accident (that reaches real hosts): a test mocks these, or calls
# the originals on purpose.
REAL_REX_HOSTS = rc.rex_hosts
REAL_REFRESH_IN_BACKGROUND = rc.refresh_in_background


def _unmocked(name):
    def guard(*args, **kwargs):
        raise AssertionError("rc.%s called without a mock" % name)
    return guard


rc.rex_hosts = _unmocked("rex_hosts")
# A worktree shares this repo's .git: nothing may update or reload from it.
REAL_CHECKOUT_ROOT = rc.checkout_root
rc.checkout_root = _unmocked("checkout_root")
rc.refresh_in_background = _unmocked("refresh_in_background")

BASE_CONFIG = {
    "project": "demo",
    "leader": {"agent": "claude"},
    "crew": [
        {"name": "alpha", "agent": "opencode", "role": "r1"},
        {"name": "bob", "agent": "claude", "args": ["--model", "haiku"]},
        {"name": "term", "agent": "shell"},
    ],
}


def copy_config(config=None):
    """A deep-enough copy of the sample config to mutate freely."""
    return json.loads(json.dumps(BASE_CONFIG if config is None else config))


def write_config(root, config):
    """Write .rex-crew/crew.json into root and return root."""
    cfg_dir = os.path.join(root, rc.CONFIG_DIR)
    os.makedirs(cfg_dir, exist_ok=True)
    with open(os.path.join(cfg_dir, rc.CONFIG_FILE), "w") as f:
        json.dump(config, f)
    return root


def rex_cli_path():
    """The Rex CLI that rex-crew would use, or None."""
    try:
        found = rc.find_rex()
    except rc.CrewError:
        return None
    found = shutil.which(found) or found
    return found if os.access(found, os.X_OK) else None


@contextlib.contextmanager
def mock_attr(obj, name, value):
    """Replace obj.name for the duration of a with block."""
    saved = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield value
    finally:
        setattr(obj, name, saved)


@contextlib.contextmanager
def mock_env(env):
    """Run with os.environ replaced by env."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


AGENT_CONFIG_VARS = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "XDG_CONFIG_HOME")


class TempHomeCase(unittest.TestCase):
    """Base case: rex-crew's state directory is a temporary one."""

    def setUp(self):
        self._saved_home = os.environ.get("REX_CREW_HOME")
        self._saved_config_home = os.environ.get("REX_CREW_CONFIG_HOME")
        self.home = tempfile.mkdtemp(prefix="rex-crew-home-")
        self.config_home = tempfile.mkdtemp(prefix="rex-crew-config-home-")
        os.environ["REX_CREW_HOME"] = self.home
        os.environ["REX_CREW_CONFIG_HOME"] = self.config_home
        # The agents' own settings (~/.claude, ~/.codex, ~/.config/opencode)
        # would show as user defaults: point them at an empty place.
        self.agent_home = tempfile.mkdtemp(prefix="rex-crew-agents-")
        self._saved_agent_env = {v: os.environ.get(v) for v in AGENT_CONFIG_VARS}
        for var in AGENT_CONFIG_VARS:
            os.environ[var] = os.path.join(self.agent_home, var.lower())
        rc._WARNED.clear()

    def tearDown(self):
        for var, saved in [("REX_CREW_HOME", self._saved_home),
                           ("REX_CREW_CONFIG_HOME", self._saved_config_home)] + \
                sorted(self._saved_agent_env.items()):
            if saved is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = saved
        shutil.rmtree(self.agent_home, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.config_home, ignore_errors=True)

    def make_project(self, config=None):
        """A Project in a temporary directory with the given (or sample) config."""
        root = tempfile.mkdtemp(prefix="rex-crew-proj-")
        self.addCleanup(shutil.rmtree, root, True)
        write_config(root, copy_config(config))
        return rc.Project(root)


# ---------------------------------------------------------------------------
# Small helpers


class SlugifyTest(unittest.TestCase):
    def test_lowercase_and_dashes(self):
        self.assertEqual(rc.slugify("My Project!"), "my-project")

    def test_empty_falls_back(self):
        self.assertEqual(rc.slugify(""), "project")
        self.assertEqual(rc.slugify("!!!"), "project")
        self.assertEqual(rc.slugify(" -- "), "project")

    def test_keeps_allowed_characters(self):
        self.assertEqual(rc.slugify("a_b-c9"), "a_b-c9")

    def test_truncated_to_32(self):
        slug = rc.slugify("x" * 60)
        self.assertEqual(slug, "x" * 32)
        self.assertEqual(len(slug), 32)


class ShellJoinTest(unittest.TestCase):
    def test_round_trip_through_shlex(self):
        argv = ["echo", "a b", "it's"]
        joined = rc.shell_join(argv)
        self.assertIsInstance(joined, str)
        self.assertEqual(shlex.split(joined), argv)

    def test_metacharacters_are_quoted(self):
        argv = ["echo", "a;b", "$HOME", "*", "a|b"]
        self.assertEqual(shlex.split(rc.shell_join(argv)), argv)


class ShortTest(unittest.TestCase):
    def test_collapses_whitespace(self):
        self.assertEqual(rc.short("  a \tb\n c  ", 20), "a b c")

    def test_none_is_empty(self):
        self.assertEqual(rc.short(None, 5), "")

    def test_short_text_untouched(self):
        self.assertEqual(rc.short("abcde", 5), "abcde")

    def test_elided_to_exact_width(self):
        out = rc.short("abcdefghij", 5)
        self.assertEqual(out, "abcd\u2026")
        self.assertEqual(len(out), 5)


class IsShellProcessTest(unittest.TestCase):
    def test_no_foreground_is_a_shell(self):
        self.assertTrue(rc.is_shell_process(None))
        self.assertTrue(rc.is_shell_process({}))
        self.assertTrue(rc.is_shell_process({"foreground": None}))
        self.assertTrue(rc.is_shell_process({"foreground": {}}))

    def test_login_shell_by_argv0(self):
        self.assertTrue(rc.is_shell_process({"foreground": {"argv0": "-zsh"}}))

    def test_shell_by_name_only(self):
        self.assertTrue(rc.is_shell_process({"foreground": {"name": "bash"}}))

    def test_agent_by_argv0(self):
        self.assertFalse(rc.is_shell_process(
            {"foreground": {"argv0": "claude", "name": "2.1.346"}}))
        self.assertFalse(rc.is_shell_process(
            {"foreground": {"argv0": "opencode", "name": "x"}}))

    def test_agent_path_basename(self):
        self.assertFalse(rc.is_shell_process(
            {"foreground": {"argv0": "/usr/local/bin/codex"}}))


class FillTest(unittest.TestCase):
    def test_fills_known_keys(self):
        self.assertEqual(rc.fill(["{project}/{name}"], {"project": "demo", "name": "bob"}),
                         ["demo/bob"])

    def test_unknown_key_left_alone(self):
        self.assertEqual(rc.fill(["{nope}"], {"project": "demo"}), ["{nope}"])

    def test_mixed_and_plain(self):
        self.assertEqual(rc.fill(["-n", "{project}/{name}", "plain"], {"project": "d", "name": "a"}),
                         ["-n", "d/a", "plain"])

    def test_empty_argv(self):
        self.assertEqual(rc.fill([], {"project": "demo"}), [])


# ---------------------------------------------------------------------------
# Layout


class LayoutTest(unittest.TestCase):
    def test_block_node_uses_terminal_flavor(self):
        node = rc.block_node("bob", "/work", {"REX_CREW_NAME": "bob"})
        self.assertEqual(node["block"]["flavor"], rc.TERMINAL_FLAVOR)
        self.assertEqual(node["block"]["label"], "bob")
        self.assertEqual(node["block"]["options"], {"cwd": "/work",
                                                    "env": {"REX_CREW_NAME": "bob"}})

    def test_stack_of_one_is_the_node(self):
        a = rc.block_node("a", "/w", {})
        self.assertEqual(rc.stack([a]), a)

    def test_stack_of_three(self):
        a, b, c = "a", "b", "c"
        tree = rc.stack([a, b, c])
        self.assertEqual(tree["split"]["direction"], "vertical")
        self.assertEqual(tree["split"]["ratio"], round(1.0 / 3, 4))
        self.assertEqual(tree["split"]["ratio"], 0.3333)
        self.assertEqual(tree["split"]["before"], a)
        self.assertEqual(tree["split"]["after"], rc.split_node("vertical", b, c, 0.5))

    def test_crew_area_up_to_max_stack_is_a_stack(self):
        nodes = [rc.block_node(str(i), "/w", {}) for i in range(rc.MAX_STACK)]
        self.assertEqual(rc.crew_area(nodes), rc.stack(nodes))
        self.assertEqual(rc.crew_area([nodes[0]]), nodes[0])

    def test_crew_area_splits_into_two_columns(self):
        nodes = [rc.block_node(str(i), "/w", {}) for i in range(5)]
        tree = rc.crew_area(nodes)
        self.assertEqual(tree["split"]["direction"], "horizontal")
        self.assertEqual(tree["split"]["ratio"], 0.5)
        self.assertEqual(tree["split"]["before"], rc.stack(nodes[:3]))
        self.assertEqual(tree["split"]["after"], rc.stack(nodes[3:]))


# ---------------------------------------------------------------------------
# Sessions and agent commands


class SessionFromCommandTest(unittest.TestCase):
    def test_flag_value(self):
        cmd = ["claude", "--resume", "U", "--model", "x"]
        self.assertEqual(rc.session_from_command(cmd, "--resume"), "U")

    def test_missing_flag(self):
        self.assertIsNone(rc.session_from_command(["claude", "--model", "x"], "--resume"))

    def test_flag_last_element(self):
        self.assertIsNone(rc.session_from_command(["claude", "--resume"], "--resume"))

    def test_no_command(self):
        self.assertIsNone(rc.session_from_command(None, "--resume"))
        self.assertIsNone(rc.session_from_command([], "--resume"))

    def test_first_flag_wins(self):
        cmd = ["claude", "--resume", "U", "--", "--resume", "V"]
        self.assertEqual(rc.session_from_command(cmd, "--resume"), "U")


def config_with_codex():
    cfg = copy_config()
    cfg["crew"].append({"name": "carol", "agent": "codex"})
    return cfg


class ArgvTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project(config_with_codex())

    def test_start_argv_claude(self):
        member = self.project.member("bob")
        argv = rc.start_argv(self.project, member)
        self.assertEqual(argv[0], "claude")
        self.assertIn("--permission-mode", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertIn("-n", argv)
        self.assertEqual(argv[argv.index("-n") + 1], "demo/bob")
        self.assertIsInstance(argv[-1], str)
        self.assertIn("brief bob", argv[-1])

    def test_start_argv_claude_without_prompt(self):
        member = self.project.member("bob")
        argv = rc.start_argv(self.project, member, prompt=False)
        self.assertNotIn("brief bob", " ".join(argv))

    def test_start_argv_opencode_assigned_session(self):
        member = self.project.member("alpha")
        argv = rc.start_argv(self.project, member, session="ses_x")
        self.assertEqual(argv[0], "opencode")
        self.assertIn("--session", argv)
        self.assertEqual(argv[argv.index("--session") + 1], "ses_x")
        self.assertEqual(argv[-2], "--prompt")
        self.assertIsInstance(argv[-1], str)
        self.assertIn("brief alpha", argv[-1])

    def test_start_argv_shell_is_none(self):
        member = self.project.member("term")
        self.assertIsNone(rc.start_argv(self.project, member))

    def test_resume_argv_with_session(self):
        member = self.project.member("bob")
        argv = rc.resume_argv(self.project, member, "U")
        self.assertIn("--resume", argv)
        self.assertEqual(argv[argv.index("--resume") + 1], "U")
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")

    def test_resume_argv_no_session_claude_is_none(self):
        # claude has no resume_last preset, so an unknown session cannot resume.
        member = self.project.member("bob")
        self.assertIsNone(rc.resume_argv(self.project, member, None))

    def test_resume_argv_no_session_codex_uses_last(self):
        member = self.project.member("carol")
        argv = rc.resume_argv(self.project, member, None)
        self.assertEqual(argv[0], "codex")
        self.assertIn("resume", argv)
        self.assertEqual(argv[argv.index("resume") + 1], "--last")

    def test_resume_argv_codex_with_session(self):
        member = self.project.member("carol")
        argv = rc.resume_argv(self.project, member, "S")
        self.assertEqual(argv[argv.index("resume") + 1], "S")

    def test_resume_argv_shell_is_none(self):
        self.assertIsNone(rc.resume_argv(self.project, self.project.member("term"), None))

    def test_new_assigned_session_prefix(self):
        session = rc.new_assigned_session(self.project.preset("opencode"))
        self.assertTrue(session.startswith("ses_rc"))


# ---------------------------------------------------------------------------
# Config validation and Project


class ValidateConfigTest(unittest.TestCase):
    PATH = "demo/.rex-crew/crew.json"

    def test_bad_name(self):
        with self.assertRaises(rc.CrewError):
            rc.validate_config({"crew": [{"name": "Bad Name"}]}, self.PATH)

    def test_reserved_name(self):
        with self.assertRaises(rc.CrewError):
            rc.validate_config({"crew": [{"name": "leader"}]}, self.PATH)

    def test_duplicate_name(self):
        cfg = {"crew": [{"name": "alpha"}, {"name": "alpha"}]}
        with self.assertRaises(rc.CrewError):
            rc.validate_config(cfg, self.PATH)

    def test_missing_name(self):
        with self.assertRaises(rc.CrewError):
            rc.validate_config({"crew": [{"agent": "claude"}]}, self.PATH)

    def test_defaults_are_filled(self):
        cfg = rc.validate_config({"crew": [{"name": "alpha"}]}, self.PATH)
        self.assertEqual(cfg["crew"][0]["agent"], "claude")
        self.assertEqual(cfg["version"], 1)
        self.assertEqual(cfg["leader"], {"agent": "claude"})

    def test_existing_agent_kept(self):
        cfg = rc.validate_config({"crew": [{"name": "alpha", "agent": "opencode"}]}, self.PATH)
        self.assertEqual(cfg["crew"][0]["agent"], "opencode")

    def test_not_an_object(self):
        with self.assertRaises(rc.CrewError):
            rc.validate_config([], self.PATH)

    def test_crew_must_be_a_list(self):
        with self.assertRaises(rc.CrewError):
            rc.validate_config({"crew": {"alpha": {}}}, self.PATH)


class ProjectTest(TempHomeCase):
    def test_name_from_config(self):
        project = self.make_project()
        self.assertEqual(project.name, "demo")

    def test_name_falls_back_to_directory(self):
        root = tempfile.mkdtemp(prefix="My App-")
        self.addCleanup(shutil.rmtree, root, True)
        cfg = copy_config()
        del cfg["project"]
        write_config(root, cfg)
        self.assertEqual(rc.Project(root).name, rc.slugify(os.path.basename(root)))

    def test_leader_ratio_clamped_high(self):
        cfg = copy_config()
        cfg["layout"] = {"leader_ratio": 5}
        self.assertEqual(self.make_project(cfg).leader_ratio(), 0.9)

    def test_leader_ratio_clamped_low(self):
        cfg = copy_config()
        cfg["layout"] = {"leader_ratio": 0.01}
        self.assertEqual(self.make_project(cfg).leader_ratio(), 0.1)

    def test_leader_ratio_garbage(self):
        cfg = copy_config()
        cfg["layout"] = {"leader_ratio": "x"}
        self.assertEqual(self.make_project(cfg).leader_ratio(), 0.5)

    def test_leader_ratio_default(self):
        self.assertEqual(self.make_project().leader_ratio(), rc.DEFAULT_LEADER_RATIO)

    def test_leader_ratio_string_number(self):
        cfg = copy_config()
        cfg["layout"] = {"leader_ratio": "0.3"}
        self.assertEqual(self.make_project(cfg).leader_ratio(), 0.3)

    def test_member_cwd_default_is_root(self):
        project = self.make_project()
        self.assertEqual(project.member_cwd(project.member("bob")), project.root)

    def test_member_cwd_relative(self):
        cfg = copy_config()
        cfg["crew"][0]["cwd"] = "packages/./api"
        project = self.make_project(cfg)
        self.assertEqual(project.member_cwd(project.member("alpha")),
                         os.path.normpath(os.path.join(project.root, "packages/api")))

    def test_cli(self):
        project = self.make_project()
        cli = project.cli()
        self.assertTrue(cli.startswith(rc.cli_name() + " -p "), cli)
        self.assertIn(os.path.realpath(project.root), cli)
        self.assertIn(cli, rc.initial_prompt(project, project.member("bob")))


    def test_preset_override(self):
        cfg = copy_config()
        cfg["agents"] = {"claude": {"submit_delay": 2}}
        project = self.make_project(cfg)
        preset = project.preset("claude")
        self.assertEqual(preset["submit_delay"], 2)
        self.assertEqual(preset["start"][0], "claude")  # the rest is kept

    def test_preset_new_agent(self):
        cfg = copy_config()
        cfg["agents"] = {"myagent": {"start": ["my", "--agent"], "prompt": "none",
                                     "session": "none"}}
        project = self.make_project(cfg)
        self.assertEqual(project.preset("myagent")["start"], ["my", "--agent"])

    def test_preset_unknown_agent(self):
        with self.assertRaises(rc.CrewError):
            self.make_project().preset("nope")

    def test_bad_project_name(self):
        cfg = copy_config()
        cfg["project"] = "Bad Name"
        root = tempfile.mkdtemp(prefix="rex-crew-proj-")
        self.addCleanup(shutil.rmtree, root, True)
        write_config(root, cfg)
        with self.assertRaises(rc.CrewError):
            rc.Project(root)

    def test_members_and_slots(self):
        project = self.make_project()
        self.assertEqual([m["name"] for m in project.members()], ["alpha", "bob", "term"])
        self.assertIsNone(project.member("nobody"))
        self.assertEqual(project.leader_cfg()["name"], "leader")
        self.assertEqual(project.leader_cfg()["agent"], "claude")
        self.assertEqual(project.slot("leader"), {})
        self.assertEqual(project.outbox(),
                         os.path.join(project.root, rc.CONFIG_DIR, rc.OUTBOX_DIR))

    def test_save_state_uses_temporary_home(self):
        project = self.make_project()
        project.slot("bob")["block_id"] = "B"
        project.save_state()
        self.assertEqual(project.state_path,
                         os.path.join(self.home, "projects", "demo.json"))
        self.assertTrue(os.path.isfile(project.state_path))
        with open(project.state_path) as f:
            self.assertEqual(json.load(f)["crew"]["bob"]["block_id"], "B")


# ---------------------------------------------------------------------------
# Home crews: crew definitions in REX_CREW_CONFIG_HOME/crews/NAME


class HomeCrewCase(TempHomeCase):
    def setUp(self):
        super().setUp()
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-ws-"))
        self.addCleanup(shutil.rmtree, self.base, True)

    def dir(self, *parts):
        path = os.path.join(self.base, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def home_crew(self, name, root, **extra):
        cfg = copy_config()
        cfg.pop("project")
        cfg["root"] = root
        cfg.update(extra)
        path = rc.home_config_path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(cfg, f)
        return path

    def repo_crew(self, root, name="repo"):
        cfg = copy_config()
        cfg["project"] = name
        write_config(root, cfg)
        return rc.repo_config_path(root)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def in_dir(self, path):
        saved = os.getcwd()
        os.chdir(path)
        self.addCleanup(os.chdir, saved)


class ConfigHomeTest(unittest.TestCase):
    def test_env_and_xdg(self):
        with mock_env({"REX_CREW_CONFIG_HOME": "/x/conf", "HOME": "/h"}):
            self.assertEqual(rc.crews_dir(), "/x/conf/crews")
        with mock_env({"XDG_CONFIG_HOME": "/xdg", "HOME": "/h"}):
            self.assertEqual(rc.config_home(), "/xdg/rex-crew")
        with mock_env({"HOME": "/h"}):
            self.assertEqual(rc.config_home(), "/h/.config/rex-crew")


class HomeResolutionTest(HomeCrewCase):
    def test_home_crew_from_its_root_and_below(self):
        root = self.dir("app")
        path = self.home_crew("app", root)
        self.assertEqual(rc.find_crew_config(root), path)
        self.assertEqual(rc.find_crew_config(self.dir("app", "src", "deep")), path)
        self.assertIsNone(rc.find_crew_config(self.base))

    def test_deepest_home_root_wins(self):
        outer = self.home_crew("outer", self.dir("mono"))
        inner = self.home_crew("inner", self.dir("mono", "svc"))
        self.assertEqual(rc.find_crew_config(self.dir("mono", "svc", "x")), inner)
        self.assertEqual(rc.find_crew_config(self.dir("mono", "web")), outer)

    def test_nearest_wins_between_repo_and_home(self):
        # A repo crew at the top, a home crew for a subdirectory, and the reverse.
        top_repo = self.repo_crew(self.dir("r1"))
        sub_home = self.home_crew("sub", self.dir("r1", "sub"))
        self.assertEqual(rc.find_crew_config(self.dir("r1", "sub", "x")), sub_home)
        self.assertEqual(rc.find_crew_config(self.dir("r1", "other")), top_repo)
        self.home_crew("top", self.dir("r2"))
        sub_repo = self.repo_crew(self.dir("r2", "sub"), name="subrepo")
        self.assertEqual(rc.find_crew_config(self.dir("r2", "sub", "y")), sub_repo)

    def test_same_root_uses_the_repo_crew_and_warns_once(self):
        root = self.dir("both")
        repo = self.repo_crew(root)
        self.home_crew("both", root)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(rc.find_crew_config(root), repo)
            self.assertEqual(rc.find_crew_config(self.dir("both", "x")), repo)
        self.assertEqual(err.getvalue().count("warning"), 1, err.getvalue())
        self.assertIn("using the repo crew", err.getvalue())
        self.assertIn("both", err.getvalue())

    def test_two_home_crews_on_one_root_are_ambiguous(self):
        root = self.dir("dup")
        self.home_crew("one", root)
        self.home_crew("two", root)
        with self.assertRaises(rc.CrewError) as e:
            rc.find_crew_config(root)
        self.assertIn("one, two", str(e.exception))
        self.assertIn("-p NAME", str(e.exception))

    def test_symlinks_resolve(self):
        real = self.dir("real")
        link = os.path.join(self.base, "link")
        os.symlink(real, link)
        path = self.home_crew("viaroot", link)  # root written through the link
        self.assertEqual(rc.find_crew_config(real), path)
        self.assertEqual(rc.find_crew_config(os.path.join(link, "sub")), path)
        self.assertEqual(rc.Project(config_path=path).root, real)

    def test_unreadable_or_rootless_home_crews_are_ignored(self):
        bad = rc.home_config_path("bad")
        os.makedirs(os.path.dirname(bad))
        with open(bad, "w") as f:
            f.write("{nope")
        noroot = self.home_crew("noroot", None)
        self.assertEqual(sorted(rc.home_crews()), ["bad", "noroot"])
        self.assertIsNone(rc.home_crews()["noroot"]["root"])
        self.assertIsNone(rc.find_crew_config(self.base))
        with self.assertRaises(rc.CrewError) as e:
            rc.Project(config_path=noroot)
        self.assertIn('needs "root"', str(e.exception))


class HomeProjectTest(HomeCrewCase):
    def test_home_project(self):
        root = self.dir("svc")
        project = rc.Project(config_path=self.home_crew("svc", root))
        self.assertEqual((project.kind, project.name, project.root), ("home", "svc", root))
        self.assertEqual(project.brief_path, os.path.join(rc.crews_dir(), "svc", "brief.md"))
        self.assertEqual(project.selector(), os.path.join(rc.crews_dir(), "svc"))
        self.assertIn("-p %s" % shlex.quote(project.selector()), project.cli())
        self.assertEqual(project.where(), "home crew, %s" % project.config_path)
        repo = self.make_project()
        self.assertEqual((repo.kind, repo.selector()), ("repo", repo.root))

    def test_project_key_must_match_the_folder(self):
        path = self.home_crew("svc", self.dir("svc"), project="other")
        with self.assertRaises(rc.CrewError) as e:
            rc.Project(config_path=path)
        self.assertIn("named after its folder", str(e.exception))
        self.home_crew("same", self.dir("same"), project="same")
        self.assertEqual(rc.load_project_by_name("same").name, "same")

    def test_absolute_member_cwd(self):
        other_repo = self.dir("other-repo")
        cfg_crew = [{"name": "far", "agent": "codex", "cwd": other_repo},
                    {"name": "near", "agent": "claude", "cwd": "sub"}]
        project = rc.Project(config_path=self.home_crew("span", self.dir("main"),
                                                        crew=cfg_crew))
        self.assertEqual(project.member_cwd(project.member("far")), other_repo)
        self.assertEqual(project.member_cwd(project.member("near")),
                         os.path.join(self.base, "main", "sub"))
        # A member working outside the root queues messages in its own directory,
        # always in a subfolder named after the project.
        far_box = os.path.join(other_repo, rc.CONFIG_DIR, rc.OUTBOX_DIR, "span")
        near_box = os.path.join(project.outbox(), "span")
        self.assertEqual(project.outbox_for("far"), far_box)
        self.assertEqual(project.outbox_for("near"), near_box)
        self.assertEqual(project.outbox_for("leader"), near_box)
        self.assertEqual(project.outboxes(), [project.outbox(), near_box, far_box])
        rc.write_outbox(project, "far", ["leader"], "from far")
        rc.write_outbox(project, "near", ["leader"], "from near")
        files = rc.outbox_files(project)
        self.assertEqual([os.path.dirname(f) for f in files], [far_box, near_box])
        # Folders made only for the outbox are kept out of git.
        for folder in (os.path.join(other_repo, rc.CONFIG_DIR),
                       os.path.join(self.base, "main", rc.CONFIG_DIR)):
            with open(os.path.join(folder, ".gitignore")) as f:
                self.assertEqual(f.read(), rc.OUTBOX_ONLY_IGNORE)

    def test_crews_sharing_a_directory_keep_their_messages_apart(self):
        # "far" of crew span works in the root of crew other: both relays read
        # that directory's outbox, and each only sees its own subfolder.
        shared = self.dir("shared")
        other = rc.Project(config_path=self.home_crew("other", shared))
        span = rc.Project(config_path=self.home_crew(
            "span", self.dir("main"), crew=[{"name": "far", "agent": "codex", "cwd": shared}]))
        rc.write_outbox(span, "far", ["leader"], "for span")
        rc.write_outbox(other, "alpha", ["leader"], "for other")
        self.assertEqual([rc.read_json(f)["text"] for f in rc.outbox_files(span)], ["for span"])
        self.assertEqual([rc.read_json(f)["text"] for f in rc.outbox_files(other)],
                         ["for other"])

    def test_messages_queued_by_older_versions_are_still_read(self):
        project = self.make_project()
        os.makedirs(project.outbox())
        legacy = os.path.join(project.outbox(), "00000000000000000001-old1.json")
        with open(legacy, "w") as f:
            json.dump({"from": "alpha", "to": "leader", "text": "old layout"}, f)
        rc.write_outbox(project, "alpha", ["leader"], "new layout")
        files = rc.outbox_files(project)
        self.assertEqual(files[0], legacy)
        self.assertEqual(os.path.dirname(files[1]), os.path.join(project.outbox(), project.name))

    def test_out_of_reach_message_names_the_senders_outbox(self):
        far = self.dir("far")
        project = rc.Project(config_path=self.home_crew(
            "span", self.dir("main"), crew=[{"name": "fx", "agent": "codex", "cwd": far}]))

        class Down(object):
            def __init__(self):
                raise rc.CrewError("rex unreachable")

        with mock_attr(rc, "Rex", Down):
            results = rc.send_message(project, "fx", ["leader"], "hi")
        self.assertEqual(results[0][1], "mailed")  # the mailbox needs no Rex
        self.assertEqual(rc.read_mail(project)[0]["text"], "hi")

        def unwritable(*a, **k):
            raise OSError("read-only")

        with mock_attr(rc, "Rex", Down), mock_attr(rc, "mail_message", unwritable):
            results = rc.send_message(project, "fx", ["leader"], "hi")
        self.assertEqual(results[0][1], "outbox")
        self.assertIn(project.outbox_for("fx"), results[0][2])
        self.assertTrue(project.outbox_for("fx").startswith(far))

    def test_repo_crew_gitignore_is_left_alone(self):
        project = self.make_project()
        ignore = os.path.join(project.root, rc.CONFIG_DIR, ".gitignore")
        rc.write_outbox(project, "alpha", ["leader"], "hi")
        self.assertFalse(os.path.exists(ignore))  # crew.json is there; init writes its own

    def test_pane_env_carries_the_config_home(self):
        project = rc.Project(config_path=self.home_crew("svc", self.dir("svc")))
        self.assertEqual(rc.pane_env(project, "alpha")["REX_CREW_CONFIG_HOME"],
                         self.config_home)


class HomeSelectionTest(HomeCrewCase):
    def test_p_by_name_path_and_crew_folder(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        for explicit in ("svc", root, os.path.join(root, "x"), os.path.dirname(path)):
            if explicit.endswith("x"):
                os.makedirs(explicit, exist_ok=True)
            self.assertEqual(rc.resolve_project(explicit).config_path, path, explicit)

    def test_p_by_name_for_registered_repo_crews(self):
        project = self.make_project()
        rc.register(project.name, project.root, project.config_path)
        self.assertEqual(rc.resolve_project(project.name).config_path, project.config_path)

    def test_from_the_working_directory(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        self.in_dir(self.dir("svc", "deep"))
        env = {k: v for k, v in os.environ.items() if k not in ("REX_BLOCK", "REX_CREW_PROJECT")}
        with mock_env(env):
            self.assertEqual(rc.resolve_project().config_path, path)

    def test_no_crew_message(self):
        with self.assertRaises(rc.CrewError) as e:
            rc.resolve_project(self.dir("nothing"))
        self.assertIn("no home crew", str(e.exception))
        self.assertIn(rc.crews_dir(), str(e.exception))

    def test_registry_and_name_uniqueness(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        rc.register("svc", root, path)
        self.assertEqual(rc.load_registry()["svc"], {"root": root, "config": path})
        other = self.dir("elsewhere")
        self.repo_crew(other, name="svc")
        with self.assertRaises(rc.CrewError) as e:
            rc.register("svc", other, rc.repo_config_path(other))
        self.assertIn("home crew", str(e.exception))

    def test_moved_registry_entries_still_load(self):
        # The registry points at a crew.json that moved to the repo.
        root = self.dir("svc")
        self.repo_crew(root, name="svc")
        rc.write_json(rc.registry_path(), {"svc": {"root": root, "config": "/gone/crew.json"}})
        self.assertEqual(rc.load_project_by_name("svc").kind, "repo")


class CrewsDirPathTest(HomeCrewCase):
    """-p with a path inside the home crews folder never walks up out of it."""

    def test_deleted_home_crew_fails_clearly(self):
        path = self.home_crew("gone", self.dir("gone"))
        folder = os.path.dirname(path)
        shutil.rmtree(folder)
        for explicit in (folder, os.path.join(folder, "sub")):
            with self.assertRaises(rc.CrewError) as e:
                rc.resolve_project(explicit)
            self.assertIn("home crew 'gone' is gone", str(e.exception))

    def test_after_move_to_repo_the_old_path_still_finds_the_crew(self):
        root = self.dir("proj")
        self.repo_crew(root, name="proj")
        self.assertEqual(self.cli("-p", root, "move", "--to-home")[0], 0)
        baked = rc.resolve_project("proj").selector()  # what panes were given
        self.assertEqual(self.cli("-p", "proj", "move", "--to-repo")[0], 0)
        self.assertFalse(os.path.exists(baked))
        project = rc.resolve_project(baked)
        self.assertEqual((project.kind, project.config_path),
                         ("repo", rc.repo_config_path(root)))

    def test_crews_folder_inside_a_repo_crew_never_resolves_to_it(self):
        repo = self.dir("outer")
        self.repo_crew(repo, name="outer")
        nested = os.path.join(repo, "conf")
        os.environ["REX_CREW_CONFIG_HOME"] = nested  # tearDown puts it back
        os.makedirs(os.path.join(nested, "crews", "ghost"))
        for explicit in (os.path.join(nested, "crews", "ghost"), os.path.join(nested, "crews")):
            with self.assertRaises(rc.CrewError) as e:
                rc.resolve_project(explicit)
            self.assertRegex(str(e.exception), "names no crew|is gone")
        self.in_dir(os.path.join(nested, "crews", "ghost"))
        env = {k: v for k, v in os.environ.items() if k not in ("REX_BLOCK", "REX_CREW_PROJECT")}
        with mock_env(env), self.assertRaises(rc.CrewError):
            rc.resolve_project()
        # Outside the crews folder, the repo crew is still found as usual.
        self.assertEqual(rc.resolve_project(os.path.join(repo, "conf")).name, "outer")

    def test_cwd_in_the_crews_folder_falls_back_to_the_pane_project(self):
        root = self.dir("proj")
        self.home_crew("proj", root)
        ghost = os.path.join(rc.crews_dir(), "ghost")
        os.makedirs(ghost)
        self.in_dir(ghost)
        env = {k: v for k, v in os.environ.items() if k not in ("REX_BLOCK", "REX_CREW_PROJECT")}
        with mock_env(dict(env, REX_CREW_PROJECT="proj")):
            self.assertEqual(rc.resolve_project().name, "proj")
        with mock_env(dict(env, REX_CREW_PROJECT="nope")), self.assertRaises(rc.CrewError) as e:
            rc.resolve_project()
        self.assertIn("home crew 'ghost' is gone", str(e.exception))
        # A folder that does name a crew still wins over the env.
        os.chdir(os.path.join(rc.crews_dir(), "proj"))  # in_dir's cleanup restores the cwd
        self.home_crew("other", self.dir("other"))
        with mock_env(dict(env, REX_CREW_PROJECT="other")):
            self.assertEqual(rc.resolve_project().name, "proj")

    def test_crews_dir_name(self):
        self.assertEqual(rc.crews_dir_name(os.path.join(rc.crews_dir(), "a1", "x")), "a1")
        self.assertIsNone(rc.crews_dir_name(rc.crews_dir()))
        self.assertIsNone(rc.crews_dir_name(os.path.join(rc.crews_dir(), ".moving-x")))
        self.assertIs(rc.crews_dir_name(self.base), False)


class HomeInitTest(HomeCrewCase):
    def test_init_makes_a_home_crew_by_default(self):
        root = self.dir("newproj")
        code, out, err = self.cli("init", "--root", root, "--crew", "a:codex")
        self.assertEqual(code, 0, err)
        path = rc.home_config_path("newproj")
        self.assertIn(path, out)
        self.assertIn("home crew", out)
        cfg = rc.read_json(path)
        self.assertEqual((cfg["root"], cfg["project"]), (root, "newproj"))
        self.assertEqual(cfg["crew"][0]["agent"], "codex")
        self.assertFalse(os.path.exists(os.path.join(root, rc.CONFIG_DIR)))  # repo untouched
        self.assertEqual(rc.load_registry()["newproj"]["config"], path)
        # Again: refused, then --force.
        code, _, err = self.cli("init", "--root", root)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertEqual(self.cli("init", "--root", root, "--force")[0], 0)

    def test_init_in_repo(self):
        root = self.dir("repoproj")
        code, out, err = self.cli("init", "--in-repo", "--root", root)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.isfile(rc.repo_config_path(root)))
        self.assertTrue(os.path.isfile(os.path.join(root, rc.CONFIG_DIR, ".gitignore")))
        self.assertNotIn("root", rc.read_json(rc.repo_config_path(root)))
        self.assertFalse(os.path.exists(rc.home_config_path("repoproj")))
        self.assertIn("repo crew", out)

    def test_init_refusals(self):
        root = self.dir("taken")
        self.repo_crew(root, name="taken")
        code, _, err = self.cli("init", "--root", root)
        self.assertEqual(code, 1)
        self.assertIn("move --to-home", err)  # a repo crew would win there
        other = self.dir("other")
        self.assertEqual(self.cli("init", "--root", other)[0], 0)
        code, _, err = self.cli("init", "--root", other, "--name", "second")
        self.assertIn("already works in", err)  # one home crew per directory
        code, _, err = self.cli("init", "--in-repo", "--root", self.dir("x"), "--name", "other")
        self.assertIn("already used by", err)  # names are unique across both kinds
        code, _, err = self.cli("init", "--root", self.dir("y"), "--name", "Bad Name")
        self.assertIn("bad project name", err)
        code, _, err = self.cli("init", "--in-repo", "--root", other, "--name", "fresh")
        self.assertEqual(code, 1)
        self.assertIn("move --to-repo", err)  # a home crew works there already
        self.assertFalse(os.path.exists(rc.repo_config_path(other)))


class MoveTest(HomeCrewCase):
    def setUp(self):
        super().setUp()
        self.root = self.dir("proj")
        self.cfg_path = self.repo_crew(self.root, name="proj")
        self.brief = os.path.join(self.root, rc.CONFIG_DIR, "brief.md")
        with open(self.brief, "w") as f:
            f.write("Notes ✓ for the crew\n")
        with open(os.path.join(self.root, rc.CONFIG_DIR, ".gitignore"), "w") as f:
            f.write("outbox/\n")
        self.original = rc.read_json(self.cfg_path)

    def test_round_trip(self):
        code, out, err = self.cli("-p", self.root, "move", "--to-home")
        self.assertEqual(code, 0, err)
        home = rc.home_config_path("proj")
        cfg = rc.read_json(home)
        self.assertEqual(cfg.pop("root"), self.root)
        self.assertEqual(cfg, self.original)
        with open(os.path.join(os.path.dirname(home), "brief.md")) as f:
            self.assertEqual(f.read(), "Notes ✓ for the crew\n")
        self.assertFalse(os.path.exists(self.cfg_path))
        self.assertFalse(os.path.exists(self.brief))
        self.assertTrue(os.path.exists(os.path.join(self.root, rc.CONFIG_DIR, ".gitignore")))
        self.assertEqual(rc.resolve_project(self.root).kind, "home")
        self.assertEqual(rc.load_registry()["proj"]["config"], home)
        self.assertFalse([n for n in os.listdir(rc.crews_dir()) if n.startswith(".")])
        self.assertIn("removed %s" % self.cfg_path, out)
        # And back.
        code, out, err = self.cli("-p", "proj", "move", "--to-repo")
        self.assertEqual(code, 0, err)
        self.assertEqual(rc.read_json(self.cfg_path), self.original)
        with open(self.brief) as f:
            self.assertEqual(f.read(), "Notes ✓ for the crew\n")
        self.assertFalse(os.path.exists(os.path.dirname(home)))
        self.assertEqual(rc.resolve_project(self.root).kind, "repo")
        self.assertEqual(rc.load_registry()["proj"]["config"], self.cfg_path)

    def test_refuses_to_overwrite_home(self):
        os.makedirs(os.path.join(rc.crews_dir(), "proj"))
        code, _, err = self.cli("-p", self.root, "move", "--to-home")
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertEqual(rc.read_json(self.cfg_path), self.original)  # nothing lost
        self.assertTrue(os.path.isfile(self.brief))

    def test_refuses_to_overwrite_repo(self):
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        with open(self.brief, "w") as f:
            f.write("someone else's brief\n")
        code, _, err = self.cli("-p", "proj", "move", "--to-repo")
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertTrue(os.path.isfile(rc.home_config_path("proj")))  # nothing lost
        self.assertFalse(os.path.exists(self.cfg_path))
        with open(self.brief) as f:
            self.assertEqual(f.read(), "someone else's brief\n")

    def test_a_running_relay_follows_the_move(self):
        before = rc.resolve_project(self.root)
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        after = rc.reload_project(before)
        self.assertEqual((after.kind, after.name, after.root), ("home", "proj", self.root))
        self.assertEqual(rc.reload_project(after).config_path, after.config_path)

    def test_wrong_direction_and_flags(self):
        code, _, err = self.cli("-p", self.root, "move", "--to-repo")
        self.assertIn("already a repo crew", err)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            rc.build_parser().parse_args(["move"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            rc.build_parser().parse_args(["move", "--to-home", "--to-repo"])

    def test_to_repo_keeps_crew_json_visible_to_git(self):
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        ignore = os.path.join(self.root, rc.CONFIG_DIR, ".gitignore")
        os.remove(ignore)
        project = rc.load_project_by_name("proj")
        rc.write_outbox(project, "alpha", ["leader"], "queued while at home")
        with open(ignore) as f:
            self.assertEqual(f.read(), rc.OUTBOX_ONLY_IGNORE)
        self.assertEqual(self.cli("-p", "proj", "move", "--to-repo")[0], 0)
        with open(ignore) as f:
            self.assertEqual(f.read(), rc.REPO_CREW_IGNORE)
        # A .gitignore the user wrote is left alone.
        self.assertEqual(self.cli("-p", "proj", "move", "--to-home")[0], 0)
        with open(ignore, "w") as f:
            f.write("mine\n")
        self.assertEqual(self.cli("-p", "proj", "move", "--to-repo")[0], 0)
        with open(ignore) as f:
            self.assertEqual(f.read(), "mine\n")

    def test_to_repo_names_files_left_in_the_home_folder(self):
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        folder = os.path.join(rc.crews_dir(), "proj")
        with open(os.path.join(folder, "notes.txt"), "w") as f:
            f.write("mine")
        code, out, err = self.cli("-p", "proj", "move", "--to-repo")
        self.assertEqual(code, 0, err)
        self.assertIn("kept %s: it still holds notes.txt" % folder, out)
        self.assertTrue(os.path.isfile(os.path.join(folder, "notes.txt")))

    def test_without_brief(self):
        os.remove(self.brief)
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        self.assertFalse(os.path.exists(os.path.join(rc.crews_dir(), "proj", "brief.md")))
        self.assertEqual(self.cli("-p", "proj", "move", "--to-repo")[0], 0)
        self.assertFalse(os.path.exists(self.brief))

    def test_a_failed_check_keeps_the_original(self):
        real = rc.Project

        def broken(*a, **k):
            p = real(*a, **k)
            if p.kind == "home":
                p.root = "/somewhere/else"
            return p

        with mock_attr(rc, "Project", broken):
            code, _, err = self.cli("-p", self.root, "move", "--to-home")
        self.assertEqual(code, 1)
        self.assertIn("repo copy was kept", err)
        self.assertEqual(rc.read_json(self.cfg_path), self.original)


@unittest.skipUnless(shutil.which("git"), "no git")
class MoveGitTest(HomeCrewCase):
    """A round trip leaves `git status` as it was."""

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root] + list(args), capture_output=True,
                              text=True, check=True).stdout

    def setUp(self):
        super().setUp()
        self.root = self.dir("gitproj")
        self.git("init", "-q")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                 "--allow-empty", "-m", "base")

    def status(self):
        return self.git("status", "--short", "--untracked-files=all")

    def test_round_trip_from_home_is_clean(self):
        self.home_crew("gitproj", self.root)
        project = rc.load_project_by_name("gitproj")
        rc.write_outbox(project, "alpha", ["leader"], "queued")
        self.assertEqual(self.status(), "")
        self.assertEqual(self.cli("-p", "gitproj", "move", "--to-repo")[0], 0)
        self.assertIn(".rex-crew/crew.json", self.status())  # committable
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        self.assertEqual(self.status(), "")
        with open(os.path.join(self.root, rc.CONFIG_DIR, ".gitignore")) as f:
            self.assertEqual(f.read(), rc.OUTBOX_ONLY_IGNORE)

    def test_round_trip_without_an_outbox_is_clean(self):
        self.home_crew("gitproj", self.root)
        self.assertEqual(self.cli("-p", "gitproj", "move", "--to-repo")[0], 0)
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        self.assertEqual(self.status(), "")

    def test_a_tracked_gitignore_is_left_alone(self):
        self.repo_crew(self.root, name="gitproj")
        ignore = os.path.join(self.root, rc.CONFIG_DIR, ".gitignore")
        with open(ignore, "w") as f:
            f.write(rc.REPO_CREW_IGNORE)
        self.git("add", ".rex-crew")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "crew")
        self.assertEqual(self.cli("-p", self.root, "move", "--to-home")[0], 0)
        with open(ignore) as f:
            self.assertEqual(f.read(), rc.REPO_CREW_IGNORE)
        self.assertEqual(self.status(), " D .rex-crew/crew.json\n")  # for the user to commit

    def test_warns_when_git_would_ignore_crew_json(self):
        self.home_crew("gitproj", self.root)
        with open(os.path.join(self.root, ".gitignore"), "w") as f:
            f.write(".rex-crew/\n")
        code, out, err = self.cli("-p", "gitproj", "move", "--to-repo")
        self.assertEqual(code, 0, err)
        self.assertIn("warning: git ignores", out)


class HomeRelayTest(HomeCrewCase):
    def test_relay_once_reads_a_home_crews_outbox(self):
        project = rc.Project(config_path=self.home_crew("svc", self.dir("svc")))
        rc.write_outbox(project, "alpha", ["leader"], "hello")
        os.makedirs(os.path.join(self.home, "projects"), exist_ok=True)
        handled = []

        def fake_process(rex, proj, world):
            handled.append((proj.kind, len(rc.outbox_files(proj))))
            return 0

        class NoRex(object):
            def __init__(self):
                self.bin = "rex"

        with mock_attr(rc, "Rex", NoRex), mock_attr(rc, "World", lambda rex: None), \
                mock_attr(rc, "process_outbox", fake_process), \
                mock_attr(rc, "flush_pending", lambda *a: None), \
                mock_attr(rc, "sync_sessions", lambda *a: False), \
                mock_attr(rc, "project_window", lambda *a: None):
            code, _, err = self.cli("-p", project.selector(), "relay", "--once")
        self.assertEqual(code, 0, err)
        self.assertEqual(handled, [("home", 1)])


class HomeOutputTest(HomeCrewCase):
    def test_config_says_where(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        code, out, err = self.cli("-p", "svc", "config")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["root"], root)  # stdout stays JSON
        self.assertIn("home crew, %s" % path, err)
        self.assertEqual(self.cli("-p", "svc", "config", "--path")[1].strip(), path)

    def test_projects_lists_both_kinds(self):
        home_root = self.dir("svc")
        home = self.home_crew("svc", home_root)
        repo_root = self.dir("rp")
        repo = self.repo_crew(repo_root, name="rp")
        rc.register("rp", repo_root, repo)
        code, out, _ = self.cli("projects", "--json")
        rows = {r["name"]: r for r in json.loads(out)}
        self.assertEqual((rows["svc"]["kind"], rows["svc"]["config_path"], rows["svc"]["root"]),
                         ("home", home, home_root))
        self.assertEqual((rows["rp"]["kind"], rows["rp"]["config_path"]), ("repo", repo))
        self.assertTrue(rows["svc"]["config"] and rows["rp"]["config"])
        self.assertEqual(rows["svc"]["crew"], ["alpha", "bob", "term"])
        _, text, _ = self.cli("projects")
        self.assertIn("defined in %s" % home, text)
        self.assertRegex(text, r"svc\s+home\s+%s" % re.escape(home_root))

    def test_briefs(self):
        root = self.dir("svc")
        path = self.home_crew("svc", root)
        with open(os.path.join(os.path.dirname(path), "brief.md"), "w") as f:
            f.write("HOME NOTES")
        _, lead, _ = self.cli("-p", "svc", "brief", "leader")
        self.assertIn("Crew definition: %s (home crew" % path, lead)
        self.assertIn("HOME NOTES", lead)
        self.assertNotIn(".rex-crew", lead)
        _, member, _ = self.cli("-p", "svc", "brief", "alpha")
        self.assertIn("HOME NOTES", member)
        self.assertNotIn(".rex-crew", member)
        self.assertIn("-p %s" % os.path.dirname(path), member)


# ---------------------------------------------------------------------------
# Effort and model settings


class SettingsCase(TempHomeCase):
    def project_with(self, crew, defaults=None, leader=None, agents=None):
        cfg = {"project": "demo", "leader": leader or {"agent": "claude"}, "crew": crew}
        if defaults is not None:
            cfg["defaults"] = defaults
        if agents:
            cfg["agents"] = agents
        return self.make_project(cfg)

    def warnings(self, fn, *a):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = fn(*a)
        return out, err.getvalue()

    def start(self, project, name, session=None):
        member = project.leader_cfg() if name == "leader" else project.member(name)
        return self.warnings(rc.start_argv, project, member, session, False)

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class SettingsMappingTest(SettingsCase):
    def test_claude(self):
        p = self.project_with([{"name": "c", "agent": "claude", "effort": "high",
                                "model": "opus"}])
        argv, err = self.start(p, "c")
        self.assertIn(["--effort", "high"], [argv[i:i + 2] for i in range(len(argv))])
        self.assertIn(["--model", "opus"], [argv[i:i + 2] for i in range(len(argv))])
        self.assertEqual(err, "")

    def test_codex(self):
        p = self.project_with([{"name": "x", "agent": "codex", "effort": "xhigh",
                                "model": "gpt-6"}])
        argv, _ = self.start(p, "x")
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertEqual(argv[argv.index('model_reasoning_effort="xhigh"') - 1], "-c")
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6")

    def test_resume_carries_them(self):
        p = self.project_with([{"name": "c", "agent": "claude", "effort": "low"},
                               {"name": "x", "agent": "codex", "model": "gpt-6"}])
        argv = rc.resume_argv(p, p.member("c"), "sess-1")
        self.assertEqual(argv[:3], ["claude", "--resume", "sess-1"])
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        argv = rc.resume_argv(p, p.member("x"), None)  # codex resume --last
        self.assertEqual(argv[:3], ["codex", "resume", "--last"])
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6")

    def test_opencode_and_shell_ignore_them(self):
        p = self.project_with([{"name": "o", "agent": "opencode", "effort": "high",
                                "model": "a/b"}, {"name": "t", "agent": "shell"}],
                              defaults={"effort": "medium"})
        argv, err = self.start(p, "o")
        self.assertNotIn("high", argv)
        self.assertIn("opencode has no effort option", err)
        self.assertIn("opencode has no model option", err)
        # An inherited default is skipped without a warning.
        q = self.project_with([{"name": "o", "agent": "opencode"}],
                              defaults={"effort": "medium"})
        argv, err = self.start(q, "o")
        self.assertEqual(err, "")

    def test_custom_agents(self):
        agents = {"mine": {"start": ["mine", "--think={effort}", "--llm", "{model}"],
                           "prompt": "none"},
                  "flagged": {"start": ["fl"], "prompt": "none",
                              "effort_args": ["-e", "{effort}"], "efforts": ["a", "b"]},
                  "plain": {"start": ["plain"], "prompt": "none"}}
        p = self.project_with([{"name": "m", "agent": "mine", "effort": "deep"},
                               {"name": "f", "agent": "flagged", "effort": "b"},
                               {"name": "g", "agent": "flagged", "effort": "zzz"},
                               {"name": "q", "agent": "plain", "model": "x"}],
                              defaults={"model": {"mine": "big"}}, agents=agents)
        self.assertEqual(self.start(p, "m")[0], ["mine", "--think=deep", "--llm", "big"])
        self.assertEqual(self.start(p, "f")[0], ["fl", "-e", "b"])
        argv, err = self.start(p, "g")
        self.assertEqual(argv, ["fl"])
        self.assertIn("takes effort a, b, not 'zzz'", err)
        argv, err = self.start(p, "q")
        self.assertEqual(argv, ["plain"])
        self.assertIn("plain has no model option", err)

    def test_an_agent_override_can_change_the_levels(self):
        agents = {"claude": {"efforts": ["low", "medium", "high", "xhigh", "max", "turbo"]}}
        p = self.project_with([{"name": "c", "agent": "claude", "effort": "turbo"}],
                              agents=agents)
        self.assertIn("turbo", self.start(p, "c")[0])


class SettingsDefaultsTest(SettingsCase):
    def test_member_overrides_the_default(self):
        p = self.project_with([{"name": "a", "agent": "claude"},
                               {"name": "b", "agent": "claude", "effort": "max"}],
                              defaults={"effort": "medium", "model": "sonnet"})
        self.assertEqual(rc.member_setting(p, p.member("a"), "effort"),
                         ("medium", "crew default"))
        self.assertEqual(rc.member_setting(p, p.member("b"), "effort"), ("max", "own"))
        argv = self.start(p, "b")[0]
        self.assertEqual(argv[argv.index("--effort") + 1], "max")
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")

    def test_defaults_skip_the_leader(self):
        p = self.project_with([], defaults={"effort": "medium"},
                              leader={"agent": "claude", "model": "opus"})
        argv = self.start(p, "leader")[0]
        self.assertNotIn("--effort", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_a_raw_arg_wins_with_a_warning(self):
        p = self.project_with([{"name": "b", "agent": "claude", "effort": "low",
                                "model": "opus", "args": ["--effort=high", "--model", "x"]},
                               {"name": "x", "agent": "codex", "effort": "low",
                                "args": ["-c", "model_reasoning_effort=high"]}])
        argv, err = self.start(p, "b")
        self.assertEqual(argv.count("--model"), 1)
        self.assertNotIn("low", argv)
        self.assertIn("--effort=high", argv)
        self.assertIn('"args" sets the effort too (--effort=high)', err)
        self.assertIn('"args" sets the model too (--model)', err)
        argv, err = self.start(p, "x")
        self.assertNotIn('model_reasoning_effort="low"', argv)
        self.assertIn("model_reasoning_effort=high", err)

    def test_validation(self):
        for bad in ({"defaults": []}, {"defaults": {"effort": 3}},
                    {"leader": {"agent": "claude", "model": ""}}):
            cfg = {"crew": []}
            cfg.update(bad)
            with self.assertRaises(rc.CrewError):
                rc.validate_config(cfg, "x")

    def test_summary(self):
        p = self.project_with([{"name": "a", "agent": "claude"},
                               {"name": "o", "agent": "opencode", "effort": "high"},
                               {"name": "r", "agent": "claude", "args": ["--effort", "low"]}],
                              defaults={"effort": "medium"})
        lines = "\n".join(rc.settings_summary(p))
        self.assertRegex(lines, r"leader\s+claude\s+effort -, model -")
        self.assertIn("effort medium (crew default)", lines)
        self.assertIn("effort high (ignored by opencode)", lines)
        self.assertIn("effort medium (crew default) (overridden by args)", lines)


class SettingsModelPerAgentTest(SettingsCase):
    def mixed(self, defaults=None, leader="claude"):
        return self.project_with([{"name": "c1", "agent": "claude"},
                                  {"name": "c2", "agent": "claude", "model": "haiku"},
                                  {"name": "x1", "agent": "codex"}],
                                 defaults=defaults, leader={"agent": leader})

    def test_a_default_model_reaches_only_its_agent(self):
        p = self.mixed({"model": {"claude": "opus", "codex": "gpt-6"}})
        self.assertEqual(rc.member_setting(p, p.member("c1"), "model"),
                         ("opus", "crew default"))
        self.assertEqual(rc.member_setting(p, p.member("c2"), "model"), ("haiku", "own"))
        self.assertEqual(rc.member_setting(p, p.member("x1"), "model"),
                         ("gpt-6", "crew default"))
        q = self.mixed({"model": {"claude": "opus"}})
        argv = self.start(q, "x1")[0]
        self.assertNotIn("-m", argv)  # codex never gets a claude model
        self.assertNotIn("opus", argv)

    def test_an_old_flat_default_counts_for_the_leaders_agent(self):
        p = self.mixed({"model": "opus"})
        self.assertEqual(rc.member_setting(p, p.member("c1"), "model")[0], "opus")
        self.assertIsNone(rc.member_setting(p, p.member("x1"), "model")[0])
        q = self.mixed({"model": "gpt-6"}, leader="codex")
        self.assertEqual(rc.member_setting(q, q.member("x1"), "model")[0], "gpt-6")
        self.assertIsNone(rc.member_setting(q, q.member("c1"), "model")[0])

    def test_validation(self):
        for bad in ({"model": {"claude": ""}}, {"model": {"claude": 3}}, {"model": []}):
            with self.assertRaises(rc.CrewError):
                rc.validate_config({"crew": [], "defaults": bad}, "x")
        rc.validate_config({"crew": [], "defaults": {"model": {"claude": "opus"}}}, "x")

    def test_set_model_says_who_it_reaches(self):
        p = self.mixed()
        code, out, err = self.cli("-p", p.root, "set", "model", "opus")
        self.assertEqual(code, 0, err)
        self.assertIn("crew default model: opus, for claude members: c1; c2 keep their own",
                      out)
        self.assertEqual(rc.read_json(p.config_path)["defaults"], {"model": {"claude": "opus"}})
        code, out, _ = self.cli("-p", p.root, "set", "model", "gpt-6", "--agent", "codex")
        self.assertIn("for codex members: x1", out)
        self.assertEqual(rc.read_json(p.config_path)["defaults"]["model"],
                         {"claude": "opus", "codex": "gpt-6"})
        code, out, _ = self.cli("-p", p.root, "set", "model", "default", "--agent", "claude")
        self.assertEqual(rc.read_json(p.config_path)["defaults"]["model"], {"codex": "gpt-6"})
        self.cli("-p", p.root, "set", "model", "default", "--agent", "codex")
        self.assertNotIn("defaults", rc.read_json(p.config_path))

    def test_set_model_upgrades_an_old_flat_default(self):
        p = self.mixed({"model": "opus"})
        self.cli("-p", p.root, "set", "model", "gpt-6", "--agent", "codex")
        self.assertEqual(rc.read_json(p.config_path)["defaults"]["model"],
                         {"claude": "opus", "codex": "gpt-6"})

    def test_set_model_refusals_and_notes(self):
        p = self.mixed()
        code, _, err = self.cli("-p", p.root, "set", "model", "x", "--agent", "opencode")
        self.assertIn("opencode has no model option", err)
        code, _, err = self.cli("-p", p.root, "set", "model", "x", "--agent", "nope")
        self.assertIn("unknown agent 'nope'", err)
        code, _, err = self.cli("-p", p.root, "set", "model", "m", "--agent", "shell")
        self.assertEqual(code, 1)
        self.assertIn("shell has no model option", err)
        code, _, err = self.cli("-p", p.root, "set", "effort", "high", "--agent", "codex")
        self.assertIn("--agent goes with model", err)
        code, _, err = self.cli("-p", p.root, "set", "model", "x", "--for", "c1",
                                "--agent", "codex")
        self.assertIn("--for already names who", err)

    def test_effort_default_checked_against_the_leader_too(self):
        p = self.project_with([], leader={"agent": "claude"})
        code, _, err = self.cli("-p", p.root, "set", "effort", "hihg")
        self.assertEqual(code, 1)
        self.assertIn("no agent of this crew takes effort 'hihg'", err)
        self.assertNotIn("defaults", rc.read_json(p.config_path))
        # Taken by some agent: kept, with a note for the others.
        q = self.mixed()
        code, out, _ = self.cli("-p", q.root, "set", "effort", "ultra")
        self.assertEqual(code, 0)
        self.assertIn("claude doesn't take effort 'ultra'", out)
        # A shell-only crew has nothing to check against: kept.
        r = self.project_with([{"name": "t", "agent": "shell"}], leader={"agent": "shell"})
        self.assertEqual(self.cli("-p", r.root, "set", "effort", "anything")[0], 0)


class SettingsCliTest(SettingsCase):
    def setUp(self):
        super().setUp()
        self.p = self.project_with([{"name": "dev", "agent": "claude"},
                                    {"name": "cx", "agent": "codex"},
                                    {"name": "oc", "agent": "opencode"}])
        self.root = self.p.root

    def cfg(self):
        return rc.read_json(self.p.config_path)

    def test_add_sets_and_clears(self):
        code, out, err = self.cli("-p", self.root, "add", "dev", "--effort", "medium",
                                  "--model", "sonnet")
        self.assertEqual(code, 0, err)
        self.assertIn("takes effect on `rex-crew restart dev`", out)
        dev = self.cfg()["crew"][0]
        self.assertEqual((dev["effort"], dev["model"]), ("medium", "sonnet"))
        self.assertEqual(self.cli("-p", self.root, "add", "dev", "--effort", "default")[0], 0)
        self.assertNotIn("effort", self.cfg()["crew"][0])
        self.assertEqual(self.cfg()["crew"][0]["model"], "sonnet")
        code, out, err = self.cli("-p", self.root, "add", "new1", "--effort", "high")
        self.assertIn("Run `rex-crew up`", out)
        self.assertEqual(self.cfg()["crew"][-1]["effort"], "high")

    def test_add_validates_per_agent(self):
        code, _, err = self.cli("-p", self.root, "add", "dev", "--effort", "ultra")
        self.assertEqual(code, 1)
        self.assertIn("claude takes effort low, medium, high, xhigh, max", err)
        self.assertEqual(self.cli("-p", self.root, "add", "cx", "--effort", "ultra")[0], 0)
        code, out, _ = self.cli("-p", self.root, "add", "oc", "--effort", "high")
        self.assertEqual(code, 0)
        self.assertIn("note: opencode has no effort option", out)
        # Switching agent re-checks a kept setting.
        code, _, err = self.cli("-p", self.root, "add", "cx", "--agent", "claude")
        self.assertEqual(code, 1)
        self.assertIn("not 'ultra'", err)

    def test_add_warns_about_raw_args(self):
        self.cli("-p", self.root, "add", "dev", "--arg=--effort", "--arg=low")
        code, out, _ = self.cli("-p", self.root, "add", "dev", "--effort", "high")
        self.assertEqual(code, 0)
        self.assertIn('"args" sets the effort too (--effort)', out)

    def test_set_default_leader_and_member(self):
        code, out, err = self.cli("-p", self.root, "set", "effort", "medium")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.cfg()["defaults"], {"effort": "medium"})
        self.assertIn("crew default effort: medium", out)
        self.assertIn("note: opencode has no effort option", out)
        self.assertRegex(out, r"dev\s+claude\s+effort medium \(crew default\)")
        code, out, _ = self.cli("-p", self.root, "set", "model", "opus", "--for", "leader")
        self.assertEqual(self.cfg()["leader"]["model"], "opus")
        self.assertIn("a running leader is not changed", out)
        code, out, _ = self.cli("-p", self.root, "set", "effort", "max", "--for", "dev")
        self.assertEqual(self.cfg()["crew"][0]["effort"], "max")
        self.assertIn("restart dev", out)
        # A crew-wide level one agent doesn't take is a note, not an error.
        code, out, _ = self.cli("-p", self.root, "set", "effort", "ultra")
        self.assertEqual(code, 0)
        self.assertIn("claude doesn't take effort 'ultra'", out)
        self.assertEqual(self.cli("-p", self.root, "set", "effort", "default")[0], 0)
        self.assertEqual(self.cli("-p", self.root, "set", "model", "default")[0], 0)
        self.assertNotIn("defaults", self.cfg())  # emptied defaults go away
        code, _, err = self.cli("-p", self.root, "set", "effort", "low", "--for", "nobody")
        self.assertIn("no crew member 'nobody'", err)
        code, _, err = self.cli("-p", self.root, "set", "effort", "nope", "--for", "leader")
        self.assertEqual(code, 1)

    def test_config_shows_effective_settings(self):
        self.cli("-p", self.root, "set", "effort", "medium")
        code, out, err = self.cli("-p", self.root, "config")
        json.loads(out)  # stdout stays JSON
        self.assertRegex(err, r"#\s+dev\s+claude\s+effort medium \(crew default\), model -")

    def test_init_sets_defaults(self):
        root = tempfile.mkdtemp(prefix="rex-crew-init-")
        self.addCleanup(shutil.rmtree, root, True)
        code, out, err = self.cli("init", "--root", root, "--name", "eff", "--crew",
                                  "a:claude", "--effort", "high", "--model", "sonnet")
        self.assertEqual(code, 0, err)
        self.assertEqual(rc.read_json(rc.home_config_path("eff"))["defaults"],
                         {"effort": "high", "model": {"claude": "sonnet"}})
        self.assertIn("default model sonnet for claude members: a", out)

    def test_an_undefined_agent_doesnt_break_config_or_set(self):
        p = self.project_with([{"name": "u", "agent": "ghost", "effort": "high"},
                               {"name": "c", "agent": "claude"}],
                              leader={"agent": "phantom"})
        code, out, err = self.cli("-p", p.root, "config")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["crew"][0]["agent"], "ghost")  # JSON still printed
        self.assertRegex(err, r"u\s+ghost\s+effort high \(agent not defined\)")
        code, out, err = self.cli("-p", p.root, "set", "effort", "medium")
        self.assertEqual(code, 0, err)
        self.assertEqual(rc.read_json(p.config_path)["defaults"], {"effort": "medium"})
        self.assertRegex(out, r"c\s+claude\s+effort medium \(crew default\)")
        code, out, err = self.cli("-p", p.root, "set", "model", "m", "--for", "c")
        self.assertEqual(code, 0, err)

    def test_init_with_an_unknown_leader_agent_and_defaults(self):
        root = tempfile.mkdtemp(prefix="rex-crew-init-")
        self.addCleanup(shutil.rmtree, root, True)
        code, out, err = self.cli("init", "--root", root, "--name", "foo1", "--leader", "foo",
                                  "--effort", "high", "--model", "m1")
        self.assertEqual(code, 0, err)
        self.assertIn("'foo' is not a built-in agent", err)  # a note, as without --effort
        self.assertEqual(rc.read_json(rc.home_config_path("foo1"))["defaults"],
                         {"effort": "high", "model": {"foo": "m1"}})

    def test_init_refuses_an_effort_no_agent_takes(self):
        root = tempfile.mkdtemp(prefix="rex-crew-init-")
        self.addCleanup(shutil.rmtree, root, True)
        code, _, err = self.cli("init", "--root", root, "--name", "typo", "--effort", "hihg")
        self.assertEqual(code, 1)
        self.assertIn("no agent of this crew takes effort 'hihg' (claude: low, medium", err)
        self.assertFalse(os.path.exists(rc.home_config_path("typo")))  # nothing written


# ---------------------------------------------------------------------------
# A relay restarts itself when rex-crew is upgraded


class RelayCodeWatchTest(TempHomeCase):
    def script(self, text):
        with open(self.path, "w") as f:
            f.write(text)
        st = os.stat(self.path)
        self.bump += 1  # make each write visible even within one mtime tick
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + self.bump * 10 ** 6))

    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.home, "rex-crew")
        self.bump = 0
        self.script("x = 1\n")
        self.said = []

    def test_waits_for_the_file_to_settle(self):
        watch = rc.CodeWatch(self.path)
        self.assertFalse(watch.changed(self.said.append))  # unchanged
        self.script("x = 2\n")
        self.assertFalse(watch.changed(self.said.append))  # just changed: wait
        self.script("x = 3\n")
        self.assertFalse(watch.changed(self.said.append))  # still changing
        self.assertTrue(watch.changed(self.said.append))   # settled
        self.assertEqual(self.said, [])

    def test_broken_code_keeps_the_running_relay(self):
        watch = rc.CodeWatch(self.path)
        self.script("def broken(:\n")
        self.assertFalse(watch.changed(self.said.append))
        self.assertFalse(watch.changed(self.said.append))
        self.assertFalse(watch.changed(self.said.append))  # logged once only
        self.assertEqual(len(self.said), 1)
        self.assertIn("doesn't load", self.said[0])
        self.script("x = 4\n")  # fixed
        watch.changed(self.said.append)
        self.assertTrue(watch.changed(self.said.append))

    def test_code_that_fails_at_import_keeps_the_running_relay(self):
        watch = rc.CodeWatch(self.path)
        self.script("raise SystemExit('boom at import')\n")  # compiles, can't run
        self.assertFalse(watch.changed(self.said.append))
        self.assertFalse(watch.changed(self.said.append))
        self.assertFalse(watch.changed(self.said.append))  # logged once only
        self.assertEqual(len(self.said), 1, self.said)
        self.assertIn("`version` exited 1: boom at import", self.said[0])
        self.assertIn("keeping the running relay", self.said[0])
        self.script("import sys\nsys.exit(0)\n")  # a working version again
        watch.changed(self.said.append)
        self.assertTrue(watch.changed(self.said.append))

    def test_the_smoke_test_is_short(self):
        self.assertLessEqual(rc.RELAY_CODE_SMOKE, 5)  # the relay waits for it

    def test_smoke_test_runs_version_with_this_python(self):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw.get("timeout")))
            return subprocess.CompletedProcess(argv, 0, "0.2.0\n", "")

        with mock_attr(rc.subprocess, "run", run):
            self.assertIsNone(rc.smoke_test("/x/rex-crew"))
        self.assertEqual(calls, [([sys.executable, "/x/rex-crew", "version"],
                                  rc.RELAY_CODE_SMOKE)])

        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

        with mock_attr(rc.subprocess, "run", slow):
            self.assertIn("took over", rc.smoke_test("/x/rex-crew"))

        def missing(argv, **kw):
            raise OSError("no python")

        with mock_attr(rc.subprocess, "run", missing):
            self.assertIn("can't run it", rc.smoke_test("/x/rex-crew"))

    def test_the_real_script_passes_its_smoke_test(self):
        self.assertIsNone(rc.smoke_test(os.path.join(ROOT, "bin", "rex-crew")))

    def test_a_missing_file_is_not_a_change(self):
        watch = rc.CodeWatch(self.path)
        os.remove(self.path)
        self.assertFalse(watch.changed(self.said.append))
        self.assertFalse(watch.changed(self.said.append))

    def test_restart_execs_the_same_command(self):
        calls = []
        lock = open(os.path.join(self.home, "lock"), "a")
        with mock_attr(rc.os, "execv", lambda exe, argv: calls.append((exe, argv))), \
                mock_attr(rc.sys, "argv", ["/x/rex-crew", "-p", "/r", "relay"]):
            rc.restart_relay(lock, self.said.append)
        self.assertEqual(calls, [(sys.executable,
                                  [sys.executable, "/x/rex-crew", "-p", "/r", "relay"])])
        self.assertTrue(lock.closed)
        self.assertIn("restarting the relay", self.said[0])

    def test_restart_with_this_python_gone(self):
        # A Homebrew Python removed under a running relay: Homebrew's bin/python3.
        prefix = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-hb-"))
        self.addCleanup(shutil.rmtree, prefix, True)
        os.makedirs(os.path.join(prefix, "bin"))
        linked = os.path.join(prefix, "bin", "python3")
        real = sys.executable
        os.symlink(real, linked)
        gone = os.path.join(prefix, "opt", "python@3.15", "bin", "python3.15")
        calls = []
        lock = open(os.path.join(self.home, "lock"), "a")
        with mock_attr(rc.os, "execv", lambda exe, argv: calls.append((exe, argv))), \
                mock_attr(rc.sys, "argv", ["/x/rex-crew", "-p", "/r", "relay"]), \
                mock_attr(rc.sys, "executable", gone):
            rc.restart_relay(lock, self.said.append)
            self.assertEqual(rc.self_python(), linked)
        self.assertEqual(calls, [(linked, [linked, "/x/rex-crew", "-p", "/r", "relay"])])
        # Neither there: /usr/bin/python3, then python3 on PATH, each only if
        # it runs Python 3.8 or later.
        os.remove(linked)
        tried = []

        def usable(path):
            tried.append(path)
            return path == ok[0]

        with mock_attr(rc.sys, "executable", gone), mock_attr(rc, "usable_python", usable), \
                mock_attr(rc.shutil, "which", lambda name: "/path/python3"):
            ok = ["/usr/bin/python3"]
            self.assertEqual(rc.self_python(), "/usr/bin/python3")
            ok = ["/path/python3"]
            tried[:] = []
            self.assertEqual(rc.self_python(), "/path/python3")
            self.assertEqual(tried, [gone, "/usr/bin/python3", "/path/python3"])
            ok = [None]
            self.assertEqual(rc.self_python(), gone)  # nothing better: as it was

    def test_usable_python_wants_3_8(self):
        self.assertTrue(rc.usable_python(sys.executable))
        self.assertFalse(rc.usable_python(os.path.join(self.home, "missing")))
        old = os.path.join(self.home, "python2")
        with open(old, "w") as f:
            f.write("#!/bin/sh\nexit 1\n")  # what an old Python's version check exits with
        os.chmod(old, 0o755)
        self.assertFalse(rc.usable_python(old))
        # macOS without developer tools: /usr/bin/python3 would open an
        # install dialog, so it isn't even run.
        ran = []

        def run(argv, **kw):
            ran.append(argv[0])
            return subprocess.CompletedProcess(argv, 2 if argv[0] == "xcode-select" else 0)

        with mock_attr(rc.sys, "platform", "darwin"), mock_attr(rc.os.path, "exists", lambda p: True), \
                mock_attr(rc.subprocess, "run", run):
            self.assertFalse(rc.usable_python("/usr/bin/python3"))
        self.assertEqual(ran, ["xcode-select"])

    def test_a_keg_only_python_is_written_down_as_its_opt_path(self):
        prefix = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-hb-"))
        self.addCleanup(shutil.rmtree, prefix, True)
        cellar = os.path.join(prefix, "Cellar", "python@3.12", "3.12.9", "bin")
        opt = os.path.join(prefix, "opt", "python@3.12", "bin")
        for d in (cellar, opt):
            os.makedirs(d)
            open(os.path.join(d, "python3.12"), "w").close()
        # Not linked into bin/: the opt path, which outlives patch upgrades.
        self.assertEqual(rc.lasting_python(os.path.join(cellar, "python3.12")),
                         os.path.join(opt, "python3.12"))
        os.makedirs(os.path.join(prefix, "bin"))
        open(os.path.join(prefix, "bin", "python3"), "w").close()
        self.assertEqual(rc.lasting_python(os.path.join(cellar, "python3.12")),
                         os.path.join(prefix, "bin", "python3"))

    def test_the_relay_restarts_between_ticks(self):
        project = self.make_project()
        os.makedirs(os.path.join(self.home, "projects"), exist_ok=True)
        events = []

        class Watch(object):
            checks = 0

            def changed(self, say):
                Watch.checks += 1
                return Watch.checks == 2

        def tick(rex, proj, world):
            events.append("tick")
            return 0

        class NoRex(object):
            def __init__(self):
                self.bin = "rex"

        clock = [1000.0]

        def sleep(seconds):
            clock[0] += rc.RELAY_CODE_CHECK

        with mock_attr(rc, "Rex", NoRex), mock_attr(rc, "World", lambda rex: None), \
                mock_attr(rc, "process_outbox", tick), \
                mock_attr(rc, "flush_pending", lambda *a: None), \
                mock_attr(rc, "sync_sessions", lambda *a: False), \
                mock_attr(rc, "project_window", lambda *a: ("s", "w")), \
                mock_attr(rc, "write_snapshot", lambda *a: None), \
                mock_attr(rc, "member_rows", lambda *a: []), \
                mock_attr(rc, "CodeWatch", Watch), \
                mock_attr(rc, "restart_relay", lambda lock, say: events.append("restart")), \
                mock_attr(rc.time, "time", lambda: clock[0]), \
                mock_attr(rc.time, "sleep", sleep), \
                contextlib.redirect_stdout(io.StringIO()):
            rc.main(["-p", project.root, "relay"])
        self.assertEqual(events, ["tick", "restart"])  # never in the middle of a tick

    def test_once_never_restarts(self):
        project = self.make_project()
        os.makedirs(os.path.join(self.home, "projects"), exist_ok=True)

        class Boom(object):
            def changed(self, say):
                raise AssertionError("checked in --once")

        class NoRex(object):
            def __init__(self):
                self.bin = "rex"

        with mock_attr(rc, "Rex", NoRex), mock_attr(rc, "World", lambda rex: None), \
                mock_attr(rc, "process_outbox", lambda *a: 0), \
                mock_attr(rc, "flush_pending", lambda *a: None), \
                mock_attr(rc, "sync_sessions", lambda *a: False), \
                mock_attr(rc, "project_window", lambda *a: None), \
                mock_attr(rc, "CodeWatch", Boom):
            self.assertEqual(rc.main(["-p", project.root, "relay", "--once"]), 0)


class NormalizeLuaListsTest(unittest.TestCase):
    def test_empty_tables_become_lists(self):
        out = rc.normalize_lua_lists({"session_id": "s", "added": {}, "moved": ["a"],
                                      "notes": {}, "problems": {}, "skipped": {},
                                      "future_list": {}, "statusline": None,
                                      "created_window": False})
        self.assertEqual(out, {"session_id": "s", "added": [], "moved": ["a"], "started": [],
                               "notes": [], "problems": [], "skipped": [],
                               "future_list": [], "statusline": None,
                               "created_window": False})

    def test_numbered_objects_become_lists_in_order(self):
        out = rc.normalize_lua_lists({"skipped": {"2": "b", "1": "a", "10": "c"}})
        self.assertEqual(out["skipped"], ["a", "b", "c"])
        self.assertEqual(rc.normalize_lua_lists({"notes": {"x": "n"}})["notes"], ["n"])

    def test_open_remote_uses_it(self):
        reply = {"session_id": "s", "window_id": "w", "added": {}, "notes": {},
                 "started": [{"name": "a", "command": "x"}]}
        out = io.StringIO()
        args = rc.build_parser().parse_args(["open", "--host", "h", "p", "--no-focus",
                                             "--json"])
        with mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "check_not_this_machine", lambda *a: None), \
                mock_attr(rc, "host_action", lambda *a, **k: reply), \
                contextlib.redirect_stdout(out):
            rc.cmd_open_remote(args)
        got = json.loads(out.getvalue())
        self.assertEqual((got["added"], got["notes"], got["moved"], got["host"]),
                         ([], [], [], "h"))


def tab_row(name, host=None, session="s1", window=None, blocks=()):
    row = rc.label_row({"name": name, "crew": [], "config": True}, host)
    row["tab"] = {"session_id": session, "window_id": window or ("w-" + name),
                  "blocks": list(blocks)}
    return row


class CycleOrderTest(unittest.TestCase):
    def tabs(self):
        local = [tab_row("zeta", blocks=["b-z"]), tab_row("alpha", blocks=["b-a"]),
                 dict(tab_row("closed"), tab=None)]
        remote = [tab_row("mid", "pro.ts.net", "rs1", blocks=["b-m"]),
                  tab_row("beta", "air.ts.net", "rs2", blocks=["b-b"]),
                  tab_row("aaa", "pro.ts.net", "rs3", blocks=["b-aa"]),
                  dict(tab_row("shut", "pro.ts.net"), tab=None)]
        return rc.tab_order(local, remote)

    def test_this_machine_first_then_hosts_in_order_by_name(self):
        self.assertEqual([r["label"] for r in self.tabs()],
                         ["alpha \u00b7 local", "zeta \u00b7 local", "aaa \u00b7 pro",
                          "mid \u00b7 pro", "beta \u00b7 air"])

    def test_wraps_around_both_ends(self):
        self.assertEqual(rc.cycle_target(self.tabs(), "next", 4), 0)
        self.assertEqual(rc.cycle_target(self.tabs(), "prev", 0), 4)
        self.assertEqual(rc.cycle_target(self.tabs(), "next", 1), 2)
        self.assertEqual(rc.cycle_target(self.tabs(), "prev", 3), 2)

    def test_no_current_tab(self):
        self.assertEqual(rc.cycle_target(self.tabs(), "next", None), 0)
        self.assertEqual(rc.cycle_target(self.tabs(), "prev", None), 4)
        self.assertIsNone(rc.cycle_target([], "next", None))
        one = self.tabs()[:1]
        self.assertEqual(rc.cycle_target(one, "next", 0), 0)

    def test_current_tab_from_the_focused_pane(self):
        tabs = self.tabs()
        self.assertEqual(rc.current_tab(tabs, "b-m"), 3)  # a pane on the Pro
        self.assertEqual(rc.current_tab(tabs, "b-z", "rs2"), 1)  # the pane wins
        self.assertIsNone(rc.current_tab(tabs, "b-other"))

    def test_a_spare_tab_in_a_crew_tabs_session_is_not_current(self):
        # A shell tab beside the project's tab in session rs2: the session
        # holds one crew tab, but the focused pane isn't in it.
        tabs = self.tabs()
        cur = rc.current_tab(tabs, "b-shell", "rs2")
        self.assertIsNone(cur)
        self.assertEqual(rc.cycle_target(tabs, "next", cur), 0)
        self.assertEqual(rc.cycle_target(tabs, "prev", cur), 4)  # beta itself, not skipped

    def test_current_tab_from_the_session(self):
        tabs = self.tabs()
        self.assertEqual(rc.current_tab(tabs, None, "rs2"), 4)
        self.assertIsNone(rc.current_tab(tabs, None, "s1"))  # two tabs: can't tell
        self.assertIsNone(rc.current_tab(tabs, None, None))

    def test_open_tab_lists_the_windows_panes(self):
        class World(object):
            blocks = {"b1": {"session_id": "s", "window_id": "w"},
                      "b2": {"session_id": "s", "window_id": "w"},
                      "b3": {"session_id": "s", "window_id": "other"}}

        class Project(object):
            pass

        with mock_attr(rc, "project_window", lambda p, w: ("s", "w")):
            self.assertEqual(rc.open_tab(Project(), World()),
                             {"session_id": "s", "window_id": "w", "blocks": ["b1", "b2"]})
        with mock_attr(rc, "project_window", lambda p, w: None):
            self.assertIsNone(rc.open_tab(Project(), World()))


class CycleCacheTest(TempHomeCase):
    def write_cache(self, age, rows=None):
        os.makedirs(rc.state_home(), exist_ok=True)
        rc.write_json(rc.cycle_cache_path(), {
            "at": 1000.0 - age, "hosts": ["pro.ts.net", "air.ts.net"],
            "rows": rows if rows is not None else {
                "air.ts.net": [tab_row("b", "air.ts.net")],
                "pro.ts.net": [tab_row("a", "pro.ts.net")]}})

    def remote(self, on_refresh=None, wait=None):
        calls = []

        def bg():
            calls.append("bg")
            if on_refresh:
                on_refresh()

        with mock_attr(rc, "refresh_in_background", bg), \
                mock_attr(rc, "refresh_cycle_cache", lambda *a, **k: self.fail("inline refresh")), \
                mock_attr(rc, "CYCLE_WAIT", rc.CYCLE_WAIT if wait is None else wait):
            t0 = time.monotonic()
            rows, age = rc.remote_tab_rows("rex", now=1000.0)
            self.took = time.monotonic() - t0
        return [r["label"] for r in rows], age, calls

    def test_fresh_list_is_used_as_is(self):
        self.write_cache(5)
        labels, age, calls = self.remote()
        self.assertEqual(labels, ["a \u00b7 pro", "b \u00b7 air"])  # `rex hosts` order
        self.assertEqual((age, calls), (5, []))

    def test_older_list_is_used_and_refreshed_in_the_background(self):
        self.write_cache(rc.CYCLE_FRESH + 1)
        labels, age, calls = self.remote()
        self.assertEqual(len(labels), 2)
        self.assertEqual(calls, ["bg"])
        self.assertLess(self.took, 0.5)

    def test_no_list_waits_briefly_for_the_background_refresh(self):
        labels, age, calls = self.remote(on_refresh=lambda: self.write_cache(0))
        self.assertEqual((len(labels), age, calls), (2, 0, ["bg"]))
        self.assertLess(self.took, 1.0)

    def test_the_wait_is_capped(self):
        self.assertLessEqual(rc.CYCLE_WAIT, 2.0)
        labels, age, calls = self.remote(wait=0.3)  # the refresh never lands
        self.assertEqual((labels, age, calls), ([], None, ["bg"]))
        self.assertLess(self.took, 0.6)

    def test_a_too_old_list_is_still_better_than_none(self):
        self.write_cache(rc.CYCLE_KEEP + 1)
        labels, age, calls = self.remote(wait=0.3)
        self.assertEqual((len(labels), calls), (2, ["bg"]))
        # ...and a refresh that lands in time replaces it.
        labels, age, calls = self.remote(on_refresh=lambda: self.write_cache(0, rows={}))
        self.assertEqual((labels, age), ([], 0))

    def test_refresh_skips_hosts_that_dont_answer(self):
        seen = {}

        def fake(rex_bin, hosts=None, timeout=None, fetch=None, include_local=True, tabs=False):
            seen.update(hosts=hosts, timeout=timeout, local=include_local, tabs=tabs)
            return ([tab_row("p", "pro.ts.net")],
                    [{"host": "air.ts.net", "reason": "air.ts.net: no answer within 1.5s"}])

        with mock_attr(rc, "all_host_rows", fake), mock_attr(time, "time", lambda: 1000.0):
            cache = rc.refresh_cycle_cache("rex", 1.5, ["local", "pro.ts.net", "air.ts.net"])
        self.assertEqual(seen, {"hosts": ["local", "pro.ts.net", "air.ts.net"], "timeout": 1.5,
                                "local": False, "tabs": True})
        self.assertEqual(cache["hosts"], ["pro.ts.net", "air.ts.net"])
        self.assertEqual(list(cache["rows"]), ["pro.ts.net"])
        self.assertEqual(rc.read_json(rc.cycle_cache_path(), None)["at"], 1000.0)
        rows, _ = rc.remote_tab_rows("rex", now=1001.0)
        self.assertEqual([r["label"] for r in rows], ["p \u00b7 pro"])

    def test_one_refresh_at_a_time(self):
        os.makedirs(rc.state_home(), exist_ok=True)
        with open(rc.cycle_cache_path() + ".lock", "a") as held:
            rc.fcntl.flock(held, rc.fcntl.LOCK_EX)
            with mock_attr(rc, "all_host_rows", lambda *a, **k: self.fail("asked")):
                self.assertIsNone(rc.refresh_cycle_cache("rex", 1, ["pro.ts.net"]))


class CycleCommandTest(TempHomeCase):
    def run_cycle(self, argv, local, remote, env=None):
        calls = []
        out, err = io.StringIO(), io.StringIO()
        with mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "local_project_rows", lambda tabs=False: local), \
                mock_attr(rc, "remote_tab_rows", lambda rex_bin: (remote, 3.04)), \
                mock_attr(rc, "Rex", lambda: "REX"), \
                mock_attr(rc, "focus", lambda *a: calls.append(("focus",) + a)), \
                mock_attr(rc, "switch_app", lambda *a: calls.append(("switch",) + a)), \
                mock_env(env or {}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(["cycle"] + argv)
        return code, out.getvalue(), calls

    def rows(self):
        local = [{"name": "b", "crew": [], "config": True,
                  "tab": {"session_id": "s1", "window_id": "w1", "blocks": ["blk-b"]}},
                 {"name": "a", "crew": [], "config": True, "tab": None}]
        return local, [tab_row("p", "pro.ts.net", "rs", "rw", ["blk-p"])]

    def test_json_without_focus(self):
        local, remote = self.rows()
        code, out, calls = self.run_cycle(["next", "--json", "--no-focus", "--block", "blk-b"],
                                          local, remote)
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertEqual(res["from"], "b \u00b7 local")
        self.assertEqual(res["target"], {"name": "p", "host": "pro.ts.net", "host_name": "pro",
                                         "label": "p \u00b7 pro", "session_id": "rs",
                                         "window_id": "rw"})
        self.assertEqual((res["index"], res["count"], res["hosts_age"]), (1, 2, 3.0))
        self.assertEqual(calls, [])

    APP = {"client_id": "client:air", "info": {"kind": "app", "label": "Air"}}

    def run_app(self, argv, local, remote, answers=None, slow=False, app=APP):
        """answers: host -> why (None: it switched). Returns (code, result,
        hosts asked, local app lookups)."""
        asked, looked = [], []

        def find_app(rex_bin, client=None, session=None, timeout=10.0):
            looked.append((client, session))
            return (app, None) if app else (None, "no Rex app is connected")

        def show(rex_bin, the_app, host, sid, wid, timeout=10.0):
            asked.append((host, sid, wid, the_app["client_id"]))
            why = (answers or {}).get(host)
            return why, bool(why and slow)

        out = io.StringIO()
        with mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "local_project_rows", lambda tabs=False: local), \
                mock_attr(rc, "remote_tab_rows", lambda rex_bin: (remote, 1.0)), \
                mock_attr(rc, "focus", lambda *a: self.fail("focused from the CLI")), \
                mock_attr(rc, "local_app", find_app), mock_attr(rc, "show_tab", show), \
                contextlib.redirect_stdout(out):
            code = rc.main(["cycle"] + argv + ["--json", "--no-focus", "--app"])
        return code, json.loads(out.getvalue()), asked, looked

    def one_here(self):
        return [{"name": "b", "crew": [], "config": True,
                 "tab": {"session_id": "s1", "window_id": "w1", "blocks": ["blk-b"]}}]

    def two_on_pro(self):
        return [tab_row("p", "pro.ts.net", "rs", "rw", ["blk-p"]),
                tab_row("q", "pro.ts.net", "rs", "rq", ["blk-q"])]

    def test_app_skips_a_host_that_refuses_and_says_so_briefly(self):
        why = "the Rex app didn't switch to it: Remote Control is off"
        code, res, asked, looked = self.run_app(
            ["next", "--block", "blk-b", "--session", "s1", "--client", "client:air"],
            self.one_here(), self.two_on_pro(), {"pro.ts.net": why})
        self.assertEqual(code, 0)
        self.assertIsNone(res["target"])
        self.assertEqual(asked, [("pro.ts.net", "rs", "rw", "client:air")])  # once per host
        self.assertEqual(looked, [("client:air", "s1")])  # the action's app, looked up once
        self.assertEqual(res["notice"], "can't show pro's tabs (p, q): Remote Control is off")
        self.assertNotIn("stay", res)
        # A refusal is quick and may be lifted any moment: asked again next time.
        code, res, asked, _ = self.run_app(["prev", "--block", "blk-b"], self.one_here(),
                                           self.two_on_pro(), {})
        self.assertEqual(len(asked), 1)
        self.assertEqual((res["target"]["name"], res["switched"]), ("q", True))

    def test_app_remembers_only_a_host_that_doesnt_answer(self):
        why = "could not list the Rex apps on pro: no answer within 3s"
        code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], self.one_here(),
                                           self.two_on_pro(), {"pro.ts.net": why}, slow=True)
        self.assertEqual(len(asked), 1)
        code, res, asked, looked = self.run_app(["next", "--block", "blk-b"], self.one_here(),
                                                self.two_on_pro(), {})
        self.assertEqual((asked, looked), ([], []))  # skipped without asking
        self.assertIn("no answer", res["notice"])
        with mock_attr(rc.time, "time", lambda: 10 ** 10):  # long after: asked again
            code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], self.one_here(),
                                               self.two_on_pro(), {})
        self.assertEqual(res["target"]["name"], "p")
        # A switch that works forgets the host's entry.
        rc.mark_slow("pro.ts.net", "slow")
        self.assertIsNotNone(rc.cycle_slow("pro.ts.net"))
        with mock_attr(rc, "cycle_slow", lambda h, now=None: None):
            self.run_app(["next", "--block", "blk-b"], self.one_here(), self.two_on_pro(), {})
        self.assertIsNone(rc.cycle_slow("pro"))  # it answered: the keys ask it again

    def test_app_stops_asking_when_the_time_is_up(self):
        remote = self.two_on_pro() + [tab_row("r", "far.ts.net", "fs", "fw", ["blk-r"])]
        with mock_attr(rc, "CYCLE_BUDGET", 0.0):
            code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], self.one_here(),
                                               remote, {})
        self.assertEqual(asked, [])
        self.assertIn("no time left", res["notice"])
        self.assertIn("far's tab (r)", res["notice"])

    def test_app_stays_put_on_the_only_crew_tab(self):
        code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], self.one_here(), [])
        self.assertEqual((res["target"], res.get("stay"), asked), (None, True, []))
        self.assertNotIn("notice", res)

    def test_app_goes_on_to_a_tab_here(self):
        local = [{"name": "a", "crew": [], "config": True,
                  "tab": {"session_id": "s0", "window_id": "w0", "blocks": ["blk-a"]}}] + \
            self.one_here()
        remote = [tab_row("p", "pro.ts.net", "rs", "rw", ["blk-p"])]
        code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], local, remote,
                                           {"pro.ts.net": "Remote Control is off"})
        self.assertEqual(res["target"]["name"], "a")  # past pro's tab, round to a
        self.assertFalse(res["switched"])
        self.assertEqual(res["notice"], "skipped pro's tab (p): Remote Control is off")

    def test_app_switches_to_another_hosts_tab_when_it_may(self):
        remote = [tab_row("p", "pro.ts.net", "rs", "rw", ["blk-p"])]
        code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], self.one_here(),
                                           remote, {})
        self.assertEqual((res["target"]["name"], res["switched"]), ("p", True))
        self.assertNotIn("notice", res)
        # A tab here needs no asking: the action shows it.
        code, res, asked, looked = self.run_app(["next", "--block", "blk-p"], self.one_here(),
                                                remote, {"pro.ts.net": "x"})
        self.assertEqual((res["target"]["name"], res["switched"], asked, looked),
                         ("b", False, [], []))

    def test_app_without_an_app_says_why(self):
        code, res, asked, _ = self.run_app(["next", "--block", "blk-b"], self.one_here(),
                                           self.two_on_pro(), {}, app=None)
        self.assertEqual(asked, [])
        self.assertEqual(res["notice"], "can't show pro's tabs (p, q): no Rex app is connected")

    def test_wraps_to_this_machine_and_focuses_it(self):
        local, remote = self.rows()
        env = dict(os.environ, REX_BLOCK="blk-p")  # this pane is the Pro's tab
        code, out, calls = self.run_cycle(["next"], local, remote, env)
        self.assertEqual(out, "b \u00b7 local (1 of 2)\n")
        self.assertEqual(calls, [("focus", "REX", "s1", "w1", None),
                                 ("switch", "rex", None, "s1", "w1")])

    def test_switches_the_app_to_another_hosts_tab(self):
        local, remote = self.rows()
        code, out, calls = self.run_cycle(["prev", "--block", "blk-b"], local, remote)
        self.assertEqual(calls, [("switch", "rex", "pro.ts.net", "rs", "rw")])

    def test_nothing_open(self):
        code, out, calls = self.run_cycle(["next", "--no-hosts"], [], [])
        self.assertEqual((code, out, calls), (0, "no crew project tab is open\n", []))

    def test_direction_is_needed(self):
        code, out, calls = self.run_cycle([], [], [])
        self.assertEqual(code, 1)


class AddCrewPanesTest(TempHomeCase):
    """New crew panes split next to a pane in the target window only."""

    class Rex(object):
        def __init__(self):
            self.calls = []

        def api(self, method, params=None, session=None, check=True):
            self.calls.append((method, params, session))
            return {"block_ids": ["block:new"]}

    class World(object):
        def __init__(self, blocks):
            self.blocks = blocks

        def alive(self, b):
            return bool(b) and b in self.blocks

    def split(self, alpha_window):
        p = self.make_project()
        p.state["leader"] = {"block_id": "block:lead"}
        p.state["crew"] = {"alpha": {"block_id": "block:a"}}
        world = self.World({"block:lead": {"session_id": "s-new", "window_id": "w-new"},
                            "block:a": {"session_id": "s-x", "window_id": alpha_window}})
        rex = self.Rex()
        bob = [m for m in p.members() if m["name"] == "bob"]
        rc.add_crew_panes(rex, p, world, "s-new", "w-new", bob)
        (method, params, session), = rex.calls
        self.assertEqual((method, session), ("session.new_split", "s-new"))
        self.assertEqual(world.blocks["block:new"]["window_id"], "w-new")
        self.assertEqual(p.slot("bob")["block_id"], "block:new")
        return params

    def test_a_crew_pane_left_in_another_tab_is_not_the_anchor(self):
        params = self.split("w-old")  # alpha's pane didn't close during adopt
        self.assertEqual((params["anchor_id"], params["direction"]), ("block:lead", "horizontal"))

    def test_a_crew_pane_in_the_window_is(self):
        params = self.split("w-new")
        self.assertEqual((params["anchor_id"], params["direction"]), ("block:a", "vertical"))


class BlockTargetTest(unittest.TestCase):
    def test_every_block_command_names_the_blocks_session(self):
        calls = []

        class FakeRex(rc.Rex):
            def __init__(self):
                self.bin = "rex"

            def run(self, args, input_text=None, check=True):
                calls.append(list(args))
                return subprocess.CompletedProcess(args, 0, "{}", "")

        rex = FakeRex()
        b = "block:01-x"
        rex.process(b)
        rex.type_text(b, "hi")
        rex.key(b, "enter")
        for argv in calls:
            i = argv.index("-b")
            self.assertEqual(argv[i - 2:i + 2], ["-s", b, "-b", b], argv)
        self.assertEqual(len(calls), 3)
        self.assertIsNone(rex.close_block(b))
        self.assertEqual(calls[-1], ["block", "close", "-s", b, b])


class CloseFailureTest(TempHomeCase):
    """A pane that didn't close stays in its slot, and the command says so."""

    class Rex(object):
        def __init__(self):
            self.closed = []

        def close_block(self, block):
            self.closed.append(block)
            return 'block target "%s" not found' % block

    def project(self):
        p = self.make_project()
        p.state["crew"] = {"alpha": {"block_id": "block:a"}, "bob": {"block_id": "block:b"}}
        p.save_state()
        return p

    def test_down_keeps_the_slot_and_fails(self):
        p = self.project()
        rex = self.Rex()

        class World(object):
            def __init__(self, r):
                self.blocks = {"block:a": {}, "block:b": {}}

            def alive(self, b):
                return b in self.blocks

        out, err = io.StringIO(), io.StringIO()
        with mock_attr(rc, "Rex", lambda: rex), mock_attr(rc, "World", World), \
                mock_attr(rc, "sync_sessions", lambda *a: False), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(["-p", p.root, "down", "alpha"])
        self.assertEqual(code, 1)
        self.assertNotIn("closed alpha", out.getvalue())
        self.assertIn("couldn't close alpha (block:a): block target", err.getvalue())
        self.assertIn("alpha still open", err.getvalue())
        state = rc.read_json(p.state_path)
        self.assertEqual(state["crew"]["alpha"]["block_id"], "block:a")  # not orphaned

    def test_remove_reports_the_open_pane(self):
        p = self.project()
        rex = self.Rex()
        err = io.StringIO()
        with mock_attr(rc, "Rex", lambda: rex), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            code = rc.main(["-p", p.root, "remove", "alpha", "--close"])
        self.assertEqual(code, 1)
        self.assertEqual(rex.closed, ["block:a"])
        self.assertIn("its pane block:a is still open", err.getvalue())


class CliNameTest(unittest.TestCase):
    """How briefs and prompts spell the rex-crew command."""

    SCRIPT = os.path.realpath(os.path.join(ROOT, "bin", "rex-crew"))

    def setUp(self):
        self._saved_path = os.environ.get("PATH")
        self.addCleanup(os.environ.__setitem__, "PATH", self._saved_path or "")
        self.tmp = tempfile.mkdtemp(prefix="rex-crew-path-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def bin_dir(self, *parts):
        d = os.path.join(self.tmp, *parts)
        os.makedirs(d)
        os.symlink(self.SCRIPT, os.path.join(d, "rex-crew"))
        return d

    def test_bare_name_when_path_finds_this_script(self):
        os.environ["PATH"] = os.pathsep.join([self.bin_dir("bin"), "/usr/bin"])
        self.assertEqual(rc.cli_name(), "rex-crew")

    def test_full_path_when_not_on_path(self):
        os.environ["PATH"] = "/usr/bin:/bin"
        self.assertEqual(rc.cli_name(), shlex.quote(self.SCRIPT))

    def test_claude_plugin_bin_does_not_count(self):
        # Claude Code adds a plugin's bin/ to PATH for its own tools only.
        os.environ["PATH"] = self.bin_dir(".claude", "plugins", "cache", "bin")
        self.assertEqual(rc.cli_name(), shlex.quote(self.SCRIPT))

    def test_another_rex_crew_first_on_path(self):
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        with open(os.path.join(other, "rex-crew"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(other, "rex-crew"), 0o755)
        os.environ["PATH"] = os.pathsep.join([other, self.bin_dir("bin")])
        self.assertEqual(rc.cli_name(), shlex.quote(self.SCRIPT))


# ---------------------------------------------------------------------------
# Messages


class FormatMessageTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()

    def test_plain_shell_gets_the_raw_text(self):
        self.assertEqual(rc.format_message(self.project, "alpha", "term", "ls -la"), "ls -la")
        self.assertTrue(rc.is_plain_shell(self.project, "term"))
        self.assertFalse(rc.is_plain_shell(self.project, "bob"))

    def test_leader_gets_no_hint(self):
        self.assertEqual(rc.format_message(self.project, "alpha", "leader", "hi"),
                         "[from alpha] hi")

    def test_hint_from_leader(self):
        out = rc.format_message(self.project, "leader", "alpha", "hi")
        self.assertTrue(out.startswith("[from leader] hi"), out)
        self.assertIn("report --from alpha", out)

    def test_hint_from_user(self):
        out = rc.format_message(self.project, "user", "alpha", "hi")
        self.assertIn("report --from alpha", out)

    def test_hint_from_crew_member(self):
        out = rc.format_message(self.project, "bob", "alpha", "hi")
        self.assertTrue(out.startswith("[from bob] hi"), out)
        self.assertIn("send bob --from alpha", out)
        self.assertIn(self.project.cli(), out)

    def test_text_is_stripped(self):
        self.assertEqual(rc.format_message(self.project, "alpha", "leader", "  hi \n"),
                         "[from alpha] hi")


# ---------------------------------------------------------------------------
# Outbox


class OutboxTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()
        self._saved_time = rc.time.time
        clock = itertools.count(1700000000)
        rc.time.time = lambda: next(clock)
        self.addCleanup(setattr, rc.time, "time", self._saved_time)

    def test_two_messages_in_written_order(self):
        rc.write_outbox(self.project, "alpha", ["leader"], "first")
        rc.write_outbox(self.project, "bob", ["leader"], "second")
        names = rc.outbox_files(self.project)
        self.assertEqual(len(names), 2)
        self.assertEqual(names, sorted(names))
        for name, sender, text in zip(names, ["alpha", "bob"], ["first", "second"]):
            with open(os.path.join(self.project.outbox(), name)) as f:
                msg = json.load(f)
            self.assertEqual(msg["from"], sender)
            self.assertEqual(msg["to"], "leader")
            self.assertEqual(msg["text"], text)
            self.assertIn("id", msg)
            self.assertIn("at", msg)

    def test_one_file_per_target(self):
        rc.write_outbox(self.project, "alpha", ["leader", "bob"], "hi")
        self.assertEqual(len(rc.outbox_files(self.project)), 2)

    def test_hidden_files_are_skipped(self):
        os.makedirs(self.project.outbox(), exist_ok=True)
        with open(os.path.join(self.project.outbox(), ".0000-hidden.json"), "w") as f:
            f.write("{}")
        with open(os.path.join(self.project.outbox(), "notes.txt"), "w") as f:
            f.write("x")
        rc.write_outbox(self.project, "alpha", ["leader"], "hi")
        names = rc.outbox_files(self.project)
        self.assertEqual(len(names), 1)
        self.assertFalse([n for n in names if n.startswith(".")])

    def test_empty_outbox(self):
        self.assertEqual(rc.outbox_files(self.project), [])

    def test_text_is_stripped(self):
        rc.write_outbox(self.project, "alpha", ["leader"], "  padded  ")
        with open(os.path.join(self.project.outbox(), rc.outbox_files(self.project)[0])) as f:
            self.assertEqual(json.load(f)["text"], "padded")


class FakeWorld(object):
    """A World over a fixed set of live blocks; every pane runs claude."""

    def __init__(self, blocks):
        self.blocks = set(blocks)
        self.forgotten = []

    def alive(self, block):
        return bool(block) and block in self.blocks

    def proc(self, block):
        return {"foreground": {"argv0": "claude", "name": "x"}}

    def forget(self, block):
        self.forgotten.append(block)


class FakeRex(object):
    """Records the pane writes instead of talking to Rex."""

    def __init__(self, state=None):
        self.pastes = []
        self.keys = []
        self.typed = []
        self.closed = []
        self._state = state

    screen = None  # the leader's screen as `format vt` gives it

    def screen_vt(self, block):
        return self.screen

    def program_state(self, block, session=None):
        return self._state

    def paste(self, block, text):
        self.pastes.append((block, text))

    def type_text(self, block, text):
        self.typed.append((block, text))

    def key(self, block, key):
        self.keys.append((block, key))

    def close_block(self, block):
        self.closed.append(block)


class ProcessOutboxTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()
        self.project.state["leader"] = {"block_id": "L"}
        blocks = {"alpha": "A", "bob": "B", "term": "T"}
        for member in self.project.members():
            self.project.state["crew"][member["name"]] = {
                "block_id": blocks[member["name"]]}
        self.rex = FakeRex()
        self.world = FakeWorld(["L", "A", "B", "T"])
        self._saved_sleep = rc.time.sleep
        rc.time.sleep = lambda seconds: None
        self._clock = itertools.count(1700000000)
        self._saved_time = rc.time.time
        rc.time.time = lambda: next(self._clock)

    def tearDown(self):
        rc.time.sleep = self._saved_sleep
        rc.time.time = self._saved_time
        TempHomeCase.tearDown(self)

    def test_delivers_to_the_leader(self):
        rc.write_outbox(self.project, "alpha", ["leader"], "done")
        delivered = rc.process_outbox(self.rex, self.project, self.world)
        self.assertEqual(delivered, 1)
        self.assertEqual(self.rex.pastes, [])  # into the mailbox, not the prompt
        self.assertEqual(rc.outbox_files(self.project), [])
        mail = rc.read_mail(self.project)
        self.assertEqual([(m["seq"], m["from"], m["text"], m["via"]) for m in mail],
                         [(1, "alpha", "done", "outbox")])
        entries = rc.read_log(self.project)
        self.assertEqual(len(entries), 1)
        self.assertEqual((entries[0]["status"], entries[0]["mail"]), ("mailed", 1))
        self.assertEqual(entries[0]["via"], "outbox")

    def test_unknown_sender_is_rejected(self):
        rc.write_outbox(self.project, "mallory", ["leader"], "hi")
        delivered = rc.process_outbox(self.rex, self.project, self.world)
        self.assertEqual(delivered, 0)
        self.assertEqual(self.rex.pastes, [])
        self.assertEqual(rc.outbox_files(self.project), [])
        entries = rc.read_log(self.project)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["status"], "rejected")
        self.assertEqual(entries[0]["from"], "mallory")
        self.assertIn("mallory", entries[0]["reason"])

    def test_plain_shell_target_is_rejected(self):
        rc.write_outbox(self.project, "alpha", ["term"], "ls -la")
        delivered = rc.process_outbox(self.rex, self.project, self.world)
        self.assertEqual(delivered, 0)
        self.assertEqual(self.rex.pastes, [])
        self.assertEqual(self.rex.typed, [])
        self.assertEqual(rc.outbox_files(self.project), [])
        entries = rc.read_log(self.project)
        self.assertEqual(entries[0]["status"], "rejected")
        self.assertEqual(entries[0]["to"], "term")

    def test_unknown_recipient_is_rejected(self):
        rc.write_outbox(self.project, "alpha", ["ghost"], "hi")
        self.assertEqual(rc.process_outbox(self.rex, self.project, self.world), 0)
        self.assertEqual(rc.read_log(self.project)[0]["status"], "rejected")

    def test_leader_may_write_to_the_shell_pane_directly(self):
        # Only the outbox path rejects a shell pane; try_deliver may type it.
        ok, reason = rc.try_deliver(self.rex, self.project, self.world, "term", "ls -la")
        self.assertTrue(ok)
        self.assertIsNone(reason)
        self.assertEqual(self.rex.typed, [("T", "ls -la")])

    def test_stuck_target_is_not_retried_and_stays_queued(self):
        rc.write_outbox(self.project, "alpha", ["bob"], "one")
        rc.write_outbox(self.project, "bob", ["bob"], "two")
        self.world.blocks.discard("B")  # bob's pane is closed
        self.assertEqual(rc.process_outbox(self.rex, self.project, self.world), 0)
        self.assertEqual(len(rc.outbox_files(self.project)), 2)
        self.assertEqual(self.rex.pastes, [])
        self.assertEqual(rc.read_log(self.project), [])

    def test_empty_message_is_rejected(self):
        os.makedirs(self.project.outbox(), exist_ok=True)
        path = os.path.join(self.project.outbox(), "00000000000000000001-dead.json")
        with open(path, "w") as f:
            json.dump({"id": "dead", "at": rc.now_iso(), "from": "alpha", "to": "leader",
                       "text": "   "}, f)
        self.assertEqual(rc.process_outbox(self.rex, self.project, self.world), 0)
        self.assertEqual(rc.outbox_files(self.project), [])
        self.assertEqual(rc.read_log(self.project)[0]["status"], "rejected")


# ---------------------------------------------------------------------------
# Rex.program_state


class ProgramStateTest(unittest.TestCase):
    def rex_for(self, data):
        rex = rc.Rex.__new__(rc.Rex)  # no find_rex(), no subprocess
        rex.block_call = lambda block, method: data
        return rex

    def test_no_records(self):
        self.assertIsNone(self.rex_for({"records": []}).program_state("B"))
        self.assertIsNone(self.rex_for({}).program_state("B"))
        self.assertIsNone(self.rex_for(None).program_state("B"))

    def test_root_record(self):
        rex = self.rex_for({"records": [{"state": "working", "updated_at": "1"}]})
        state = rex.program_state("B")
        self.assertEqual(state["state"], "working")
        self.assertIsNone(state["msg"])
        self.assertIsNone(state["app"])

    def test_latest_root_record_wins(self):
        rex = self.rex_for({"records": [
            {"state": "working", "updated_at": "1"},
            {"state": "idle", "updated_at": "2"},
        ]})
        self.assertEqual(rex.program_state("B")["state"], "idle")

    def test_other_session_record_means_idle(self):
        rex = self.rex_for({"records": [
            {"id": "OTHER", "state": "working", "updated_at": "2", "app": "opencode"},
            {"state": "working", "updated_at": "1"},
        ]})
        state = rex.program_state("B", "S")
        self.assertEqual(state["state"], "idle")
        self.assertIsNone(state["msg"])
        self.assertEqual(state["app"], "opencode")

    def test_own_session_record_wins(self):
        rex = self.rex_for({"records": [
            {"id": "OTHER", "state": "working", "updated_at": "9"},
            {"id": "S", "state": "blocked", "msg": "m", "updated_at": "2"},
            {"id": "S", "state": "blocked", "msg": "m", "updated_at": "1"},
        ]})
        state = rex.program_state("B", "S")
        self.assertEqual(state["state"], "blocked")
        self.assertEqual(state["msg"], "m")

    def test_title_is_used_as_msg(self):
        rex = self.rex_for({"records": [{"state": "blocked", "title": "t", "updated_at": "1"}]})
        self.assertEqual(rex.program_state("B")["msg"], "t")


# ---------------------------------------------------------------------------
# Codex rollout files


class FindCodexSessionTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self._saved_codex_home = os.environ.get("CODEX_HOME")
        self.codex_home = tempfile.mkdtemp(prefix="codex-home-")
        os.environ["CODEX_HOME"] = self.codex_home
        self.cwd = tempfile.mkdtemp(prefix="codex-cwd-")
        self.since = (datetime.datetime.now(datetime.timezone.utc)
                      - datetime.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def tearDown(self):
        if self._saved_codex_home is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = self._saved_codex_home
        shutil.rmtree(self.codex_home, ignore_errors=True)
        shutil.rmtree(self.cwd, ignore_errors=True)
        TempHomeCase.tearDown(self)

    def write_rollout(self, sid, cwd, day=None, name="rollout-x.jsonl"):
        day = day or datetime.datetime.now(datetime.timezone.utc).date()
        directory = os.path.join(self.codex_home, "sessions", "%04d" % day.year,
                                 "%02d" % day.month, "%02d" % day.day)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, name)
        meta = {"type": "session_meta", "payload": {
            "id": sid, "cwd": cwd, "timestamp": "2026-01-01T00:00:01Z"}}
        with open(path, "w") as f:
            f.write(json.dumps(meta) + "\n")
        return path

    def test_finds_the_session(self):
        self.write_rollout("A", self.cwd)
        self.assertEqual(rc.find_codex_session(self.cwd, self.since, set()), "A")

    def test_taken_session_is_skipped(self):
        self.write_rollout("A", self.cwd)
        self.assertIsNone(rc.find_codex_session(self.cwd, self.since, {"A"}))

    def test_other_cwd_is_skipped(self):
        other = tempfile.mkdtemp(prefix="codex-cwd-")
        self.addCleanup(shutil.rmtree, other, True)
        self.write_rollout("A", other)
        self.assertIsNone(rc.find_codex_session(self.cwd, self.since, set()))

    def test_bad_since(self):
        self.write_rollout("A", self.cwd)
        self.assertIsNone(rc.find_codex_session(self.cwd, "not-a-date", set()))
        self.assertIsNone(rc.find_codex_session(self.cwd, None, set()))

    def test_earliest_session_wins(self):
        self.write_rollout("LATE", self.cwd, name="rollout-b.jsonl")
        path = self.write_rollout("EARLY", self.cwd, name="rollout-a.jsonl")
        with open(path) as f:
            meta = json.loads(f.readline())
        meta["payload"]["timestamp"] = "2025-01-01T00:00:01Z"
        with open(path, "w") as f:
            f.write(json.dumps(meta) + "\n")
        self.assertEqual(rc.find_codex_session(self.cwd, self.since, set()), "EARLY")

    def test_unreadable_file_is_skipped(self):
        path = self.write_rollout("A", self.cwd)
        with open(path, "w") as f:
            f.write("not json\n")
        self.assertIsNone(rc.find_codex_session(self.cwd, self.since, set()))

    def test_no_sessions_dir(self):
        self.assertIsNone(rc.find_codex_session(self.cwd, self.since, set()))


# ---------------------------------------------------------------------------
# Status lines


def snapshot(members, outbox=0):
    return {"time": rc.time.time(), "outbox": outbox, "members": members}


class RowStateTest(unittest.TestCase):
    def row(self, **kw):
        base = {"pane": "open", "running": True, "state": None}
        base.update(kw)
        return base

    def test_missing_pane(self):
        self.assertEqual(rc.row_state(self.row(pane="missing")), "-")

    def test_not_running(self):
        self.assertEqual(rc.row_state(self.row(running=False)), "stopped")

    def test_reported_state(self):
        self.assertEqual(rc.row_state(self.row(state="blocked")), "blocked")

    def test_running_without_state(self):
        self.assertEqual(rc.row_state(self.row()), "running")


class StatuslineTextTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()
        self.snap = snapshot([
            {"name": "leader", "state": "idle", "pending": 0},
            {"name": "alpha", "state": "working", "pending": 2},
            {"name": "bob", "state": "blocked", "pending": 0},
            {"name": "term", "state": "shell", "pending": 0},
        ])

    def test_leader_full(self):
        line = rc.statusline_text(self.project, "leader", None, False, self.snap)
        self.assertTrue(line.startswith("◆ demo · leader · repo crew │ "))
        self.assertIn("alpha ● working", line)
        self.assertIn("bob ! blocked", line)
        self.assertIn("term ▪", line)
        self.assertTrue(line.endswith(" 2 queued"))

    def test_leader_counts_outbox(self):
        self.snap["outbox"] = 1
        line = rc.statusline_text(self.project, "leader", None, False, self.snap)
        self.assertTrue(line.endswith(" 3 queued"))

    def test_member_line(self):
        line = rc.statusline_text(self.project, "alpha", None, False, self.snap)
        self.assertEqual(line, "◇ demo · alpha (crew) · r1 │ leader ○ │ ✉ 2 waiting")

    def test_narrow_widths_pick_shorter_forms(self):
        wide = rc.statusline_text(self.project, "leader", 200, False, self.snap)
        for width in (60, 40, 24, 12):
            line = rc.statusline_text(self.project, "leader", width, False, self.snap)
            self.assertLessEqual(len(line), max(width - 4, 10))
            self.assertLessEqual(len(line), len(wide))
        self.assertEqual(rc.statusline_text(self.project, "leader", 24, False, self.snap),
                         "◆ demo · leader")

    def test_no_snapshot(self):
        line = rc.statusline_text(self.project, "leader", None, False, None)
        self.assertIn("crew status starting", line)
        self.assertNotIn("●", line)
        self.assertEqual(rc.statusline_text(self.project, "bob", None, False, None),
                         "◇ demo · bob (crew) │ leader")

    def test_color(self):
        plain = rc.statusline_text(self.project, "leader", None, False, self.snap)
        colored = rc.statusline_text(self.project, "leader", None, True, self.snap)
        self.assertIn("\033[", colored)
        self.assertEqual(rc.re.sub(r"\033\[[0-9;]*m", "", colored), plain)


class SnapshotTest(TempHomeCase):
    def test_round_trip_and_staleness(self):
        project = self.make_project()
        rows = [{"name": "leader", "agent": "claude", "pane": "open", "running": True,
                 "state": "idle", "msg": None, "pending": 0}]
        rc.write_snapshot(project, rows, "window:1")
        snap = rc.read_snapshot(project)
        self.assertEqual(snap["members"][0]["state"], "idle")
        snap["time"] -= rc.SNAPSHOT_FRESH + 1
        rc.write_json(rc.snapshot_path(project), snap)
        self.assertIsNone(rc.read_snapshot(project))

    def test_missing_or_bad_snapshot(self):
        project = self.make_project()
        self.assertIsNone(rc.read_snapshot(project))
        os.makedirs(os.path.dirname(rc.snapshot_path(project)), exist_ok=True)
        with open(rc.snapshot_path(project), "w") as f:
            f.write("[]")
        self.assertIsNone(rc.read_snapshot(project))


class ClaudeConfigDirCase(TempHomeCase):
    """A crew project, and Claude Code's config folder in a temporary place."""

    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()
        self.config_dir = tempfile.mkdtemp(prefix="rex-crew-claude-")
        self.addCleanup(shutil.rmtree, self.config_dir, True)
        self._saved = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = self.config_dir

    def tearDown(self):
        if self._saved is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = self._saved
        TempHomeCase.tearDown(self)

    def write_settings(self, path, command):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rc.write_json(path, {"statusLine": {"type": "command", "command": command}})

    def info(self):
        return {"workspace": {"project_dir": self.project.root}, "cwd": self.project.root}


class ClaudeStatuslineTest(ClaudeConfigDirCase):

    def test_start_argv_passes_settings(self):
        argv = rc.start_argv(self.project, self.project.member("bob"))
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertIn(rc.CLAUDE_STATUSLINE_MARK, settings["statusLine"]["command"])
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")

    def settings_of(self, argv):
        return json.loads(argv[argv.index("--settings") + 1])

    def test_crew_members_start_without_prompt_suggestions(self):
        bob = self.project.member("bob")
        self.assertIs(self.settings_of(rc.start_argv(self.project, bob))
                      ["promptSuggestionEnabled"], False)
        self.assertIs(self.settings_of(rc.resume_argv(self.project, bob, "sess-1"))
                      ["promptSuggestionEnabled"], False)

    def test_leader_keeps_prompt_suggestions(self):
        leader = dict(self.project.leader_cfg(), name="leader")
        for argv in (rc.start_argv(self.project, leader),
                     rc.resume_argv(self.project, leader, "sess-1")):
            settings = self.settings_of(argv)
            self.assertNotIn("promptSuggestionEnabled", settings)
            self.assertIn("statusLine", settings)

    def test_overridden_claude_preset_still_gets_the_setting(self):
        cfg = copy_config()
        cfg["agents"] = {"claude": {"start": ["claude", "--model", "opus"]}}
        root = tempfile.mkdtemp(prefix="rex-crew-proj-")
        self.addCleanup(shutil.rmtree, root, True)
        project = rc.Project(write_config(root, cfg))
        argv = rc.start_argv(project, project.member("bob"))
        self.assertEqual(argv[:3], ["claude", "--model", "opus"])
        self.assertIs(self.settings_of(argv)["promptSuggestionEnabled"], False)

    def test_base_command_from_user_settings(self):
        self.write_settings(os.path.join(self.config_dir, "settings.json"), "mine.sh")
        self.assertEqual(rc.claude_base_command(self.info()), "mine.sh")

    def test_project_settings_win_and_ours_is_skipped(self):
        self.write_settings(os.path.join(self.config_dir, "settings.json"), "mine.sh")
        self.write_settings(os.path.join(self.project.root, ".claude", "settings.json"),
                            "team.sh")
        self.write_settings(os.path.join(self.project.root, ".claude", "settings.local.json"),
                            "rex-crew " + rc.CLAUDE_STATUSLINE_MARK)
        self.assertEqual(rc.claude_base_command(self.info()), "team.sh")

    def test_no_base_command(self):
        self.assertIsNone(rc.claude_base_command(self.info()))

    def test_install_and_remove_project_statusline(self):
        path = rc.project_statusline_path(self.project)
        os.makedirs(os.path.dirname(path))
        rc.write_json(path, {"permissions": {"allow": ["Bash(ls)"]}})
        note = rc.install_project_statusline(self.project)
        self.assertIn("added", note)
        settings = rc.read_json(path)
        self.assertEqual(settings["statusLine"], rc.claude_statusline_setting())
        self.assertEqual(settings["permissions"], {"allow": ["Bash(ls)"]})
        self.assertIsNone(rc.install_project_statusline(self.project))  # already there
        self.assertTrue(rc.remove_project_statusline(self.project))
        self.assertEqual(rc.read_json(path), {"permissions": {"allow": ["Bash(ls)"]}})
        self.assertFalse(rc.remove_project_statusline(self.project))

    def test_remove_deletes_file_it_alone_made(self):
        rc.install_project_statusline(self.project)
        self.assertTrue(rc.remove_project_statusline(self.project))
        self.assertFalse(os.path.exists(rc.project_statusline_path(self.project)))

    def test_foreign_statusline_is_kept(self):
        path = rc.project_statusline_path(self.project)
        self.write_settings(path, "theirs.sh")
        note = rc.install_project_statusline(self.project)
        self.assertIn("kept", note)
        self.assertEqual(rc.read_json(path)["statusLine"]["command"], "theirs.sh")
        self.assertFalse(rc.remove_project_statusline(self.project))

    def test_invalid_settings_are_left_alone(self):
        path = rc.project_statusline_path(self.project)
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as f:
            f.write("{oops")
        self.assertIn("isn't valid JSON", rc.install_project_statusline(self.project))
        with open(path) as f:
            self.assertEqual(f.read(), "{oops")


class ClaudeLinesTest(ClaudeConfigDirCase):
    """`rex-crew statusline --claude`: the crew line and Claude Code's own facts."""

    INFO = {"model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
            "effort": {"level": "high"},
            "context_window": {"used_percentage": 36.4, "current_usage": {
                "input_tokens": 4000, "cache_creation_input_tokens": 10000,
                "cache_read_input_tokens": 130000}}}

    def setUp(self):
        ClaudeConfigDirCase.setUp(self)
        rc.write_json(rc.snapshot_path(self.project), dict(snapshot([
            {"name": "leader", "state": "idle", "pending": 0},
            {"name": "alpha", "state": "working", "pending": 1},
            {"name": "bob", "state": "idle", "pending": 0},
            {"name": "term", "state": "shell", "pending": 0}]), time=time.time()))
        self.base_calls = []

    def run_line(self, name, info=None, raw=None, columns=None, extra=()):
        data = raw if raw is not None else json.dumps(
            info if info is not None else dict(self.INFO, cwd=self.project.root))
        out = io.StringIO()
        env = dict(os.environ)
        env.pop("COLUMNS", None)
        if columns:
            env["COLUMNS"] = str(columns)
        argv = ["statusline", "--claude"] + list(extra)
        if name:
            argv = ["-p", self.project.root] + argv + [name]
        with mock_env(env), mock_attr(sys, "stdin", io.StringIO(data)), \
                mock_attr(rc, "ensure_relay", lambda *a, **k: self.fail("started a relay")), \
                mock_attr(rc, "claude_base_lines",
                          lambda d: self.base_calls.append(d) or ["BASE LINE"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = rc.main(argv)
        self.assertIn(code, (0, None))
        return [rc.re.sub(r"\033\[[0-9;]*m", "", l) for l in out.getvalue().splitlines()]

    def test_leader(self):
        lines = self.run_line("leader")
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("◆ demo · leader · repo crew │ alpha ● working"))
        self.assertTrue(lines[0].endswith(" 1 queued"))
        self.assertEqual(lines[1], "Opus 5.5 · effort high · ctx 36% (144k)")
        self.assertEqual(self.base_calls, [])  # the user's own command doesn't run

    def test_member_with_its_own_directory(self):
        sub = os.path.join(self.project.root, "pkg", "web")
        os.makedirs(sub)
        info = {"model": {"display_name": "Haiku 5.5"}, "effort": {"level": "low"},
                "workspace": {"current_dir": sub}, "context_window": {"used_percentage": 85}}
        lines = self.run_line("bob", info)
        self.assertEqual(lines, ["◇ demo · bob (crew) │ leader ○",
                                 "Haiku 5.5 · effort low · ctx 85% · pkg/web"])

    def test_effort_only_from_claude_code(self):
        # A model without effort.level doesn't take one: the crew's setting
        # isn't shown in its place.
        cfg = copy_config()
        cfg["crew"][1]["effort"] = "high"
        cfg["defaults"] = {"effort": "high"}
        write_config(self.project.root, cfg)
        info = {"model": {"display_name": "Haiku 5.5"}, "context_window": {"used_percentage": 3}}
        self.assertEqual(self.run_line("bob", info)[1], "Haiku 5.5 · ctx 3%")

    def test_context_color(self):
        out = io.StringIO()
        variants = rc.info_variants({"context_window": {"used_percentage": 90}})
        self.assertEqual(variants[0], [("ctx 90%", "31")])
        self.assertEqual(rc.info_variants({"context_window": {"used_percentage": 10}})[0],
                         [("ctx 10%", "32")])

    def test_width(self):
        wide = self.run_line("leader", columns=200)
        for columns in (80, 50, 36, 24):
            lines = self.run_line("leader", columns=columns)
            self.assertEqual(len(lines), 2, columns)
            for line in lines:
                self.assertLessEqual(len(line), max(columns - 4, 10), (columns, line))
        self.assertEqual(self.run_line("leader", columns=30)[1], "Opus 5.5 · high · ctx 36%")
        self.assertEqual(self.run_line("leader", columns=24)[1], "Opus 5.5 · ctx 36%")

    def test_missing_or_bad_json(self):
        for raw in ("", "{oops", "[1, 2]", json.dumps({"model": None, "effort": "x",
                                                       "context_window": {
                                                           "used_percentage": None,
                                                           "current_usage": None}})):
            lines = self.run_line("leader", raw=raw)
            self.assertEqual(len(lines), 1, raw)  # the crew line; nothing to add
            self.assertTrue(lines[0].startswith("◆ demo · leader"))
        # Crew settings don't make a line of their own.
        cfg = copy_config()
        cfg["leader"].update(model="opus", effort="high")
        write_config(self.project.root, cfg)
        self.assertEqual(len(self.run_line("leader", raw="")), 1)
        self.assertEqual(len(self.run_line("leader", {"effort": {"level": "high"},
                                                      "cwd": "/elsewhere"})), 1)

    def test_deeply_nested_json_never_fails(self):
        raw = "[" * 100000 + "]" * 100000
        self.assertEqual(len(self.run_line("leader", raw=raw)), 1)
        raw = '{"model": ' + "[" * 100000 + "]" * 100000 + "}"
        self.assertEqual(len(self.run_line("leader", raw=raw)), 1)

    def test_bad_context_figures(self):
        for pct, shown in ((float("nan"), None), (float("inf"), None), (-5, "ctx 0%"),
                           (1e300, "ctx 100%"), (250, "ctx 100%"), (True, None), ("40", None)):
            parts = rc.info_variants({"model": {"display_name": "M"},
                                      "context_window": {"used_percentage": pct}})[0]
            text = "".join(t for t, _ in parts)
            self.assertEqual(text, "M" + (" · " + shown if shown else ""), pct)
        raw = '{"model": {"display_name": "M"}, "context_window": {"used_percentage": NaN}}'
        self.assertEqual(self.run_line("leader", raw=raw)[1], "M")

    def test_wide_characters_count_twice(self):
        self.assertEqual(rc.text_width("ab"), 2)
        self.assertEqual(rc.text_width("프로젝트"), 8)
        self.assertEqual(rc.text_width("ｆｕｌｌ"), 8)
        self.assertEqual(rc.text_width("◆ ● ✓"), 5)  # narrow or ambiguous: one column
        sub = os.path.join(self.project.root, "문서", "설계")
        os.makedirs(sub)
        info = dict(self.INFO, workspace={"current_dir": sub})
        for columns in (60, 50, 40, 30, 20):
            for line in self.run_line("leader", info, columns=columns):
                self.assertLessEqual(rc.text_width(line), max(columns - 4, 10), (columns, line))
        self.assertIn("문서/설계", self.run_line("leader", info, columns=80)[1])
        cut = rc.cut_to_width("가나다라마바", 7)
        self.assertEqual((cut, rc.text_width(cut)), ("가나다…", 7))

    def test_a_pane_outside_the_crew(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        env.update(REX_CREW_HOME=self.home, REX_CREW_CONFIG_HOME=self.config_home)
        with mock_env(env):
            lines = self.run_line(None, dict(self.INFO, cwd="/srv/app"))
        self.assertEqual(lines, ["Opus 5.5 · effort high · ctx 36% (144k) · /srv/app"])

    def set_crew_base(self, value):
        cfg = copy_config()
        cfg["statusline"] = {"base": value}
        write_config(self.project.root, cfg)

    def test_base_show_and_run(self):
        self.set_crew_base("show")
        lines = self.run_line("bob")
        self.assertEqual((len(lines), lines[-1], len(self.base_calls)), (3, "BASE LINE", 1))
        self.set_crew_base("run")
        lines = self.run_line("bob")
        self.assertEqual((len(lines), len(self.base_calls)), (2, 2))  # ran, not shown
        self.assertNotIn("BASE LINE", lines)
        self.set_crew_base(False)
        self.run_line("bob")
        self.assertEqual(len(self.base_calls), 2)
        self.assertEqual(len(self.run_line("bob", extra=["--base", "show"])), 3)

    def test_machine_setting_and_crew_override(self):
        rc.write_json(rc.user_config_path(), {"statusline": {"base": "run"}})
        self.run_line("bob")
        self.assertEqual(len(self.base_calls), 1)
        self.set_crew_base(False)  # the crew's say wins
        self.run_line("bob")
        self.assertEqual(len(self.base_calls), 1)
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        env.update(REX_CREW_HOME=self.home, REX_CREW_CONFIG_HOME=self.config_home)
        with mock_env(env):
            self.run_line(None)  # a pane outside any crew follows this machine
        self.assertEqual(len(self.base_calls), 2)

    def test_set_base_machine_never_replaces_a_bad_config(self):
        path = rc.user_config_path()
        for body in ("{oops", "[1]"):
            with open(path, "w") as f:
                f.write(body)
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = rc.main(["statusline", "--set-base", "run", "--machine"])
            self.assertEqual(code, 1)
            self.assertIn("fix or remove %s" % path, err.getvalue())
            with open(path) as f:
                self.assertEqual(f.read(), body)
        if os.geteuid() != 0:  # root reads it anyway
            with open(path, "w") as f:
                f.write('{"keep": 1}')
            os.chmod(path, 0)  # rmtree removes it anyway: that takes the folder's mode
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rc.main(["statusline", "--set-base", "run", "--machine"]), 1)
            os.chmod(path, 0o600)
            self.assertEqual(rc.read_json(path), {"keep": 1})

    def test_machine_needs_set_base(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = rc.main(["-p", self.project.root, "statusline", "--machine"])
        self.assertEqual(code, 1)
        self.assertIn("--machine goes with --set-base", err.getvalue())

    def test_bad_base_value_is_refused(self):
        self.set_crew_base("always")
        with self.assertRaises(rc.CrewError):
            rc.Project(self.project.root)
        rc.write_json(rc.user_config_path(), {"statusline": {"base": "always"}})
        self.assertIsNone(rc.base_mode(None))  # a bad machine setting is just off

    def test_set_base(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc.main(["-p", self.project.root, "statusline", "--set-base", "run"])
            self.assertEqual(rc.Project(self.project.root).config["statusline"], {"base": "run"})
            rc.main(["-p", self.project.root, "statusline", "--set-base", "off"])
            self.assertEqual(rc.Project(self.project.root).config["statusline"], {"base": False})
            rc.main(["-p", self.project.root, "statusline", "--set-base", "default"])
            self.assertNotIn("statusline", rc.Project(self.project.root).config)
            rc.main(["statusline", "--set-base", "show", "--machine"])
            self.assertEqual(rc.read_json(rc.user_config_path()), {"statusline": {"base": "show"}})
            rc.main(["statusline", "--set-base", "default", "--machine"])
            self.assertEqual(rc.read_json(rc.user_config_path()), {})
        self.assertIn("in the background", out.getvalue())

    def test_base_command_runs_with_rex_crew_statusline_set(self):
        cache = os.path.join(self.home, "sl", "x.json")
        os.makedirs(os.path.dirname(cache))
        with open(cache + ".in", "w") as f:
            f.write("{}")
        args = types.SimpleNamespace(claude_refresh=cache, key="k",
                                     base_command='echo "crew=$REX_CREW_STATUSLINE"')
        rc.claude_base_refresh(args)
        self.assertEqual(rc.read_json(cache)["lines"], ["crew=1"])


class EnvIdentityTest(TempHomeCase):
    """REX_CREW_PROJECT/NAME leak into panes started by a process from a crew pane
    (a Rex server started there, say): a Rex pane is only who its block says."""

    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()
        self.project.state["leader"] = {"block_id": "block:lead"}
        self.project.state["crew"] = {"alpha": {"block_id": "block:alpha"}}
        self.project.save_state()
        rc.register("demo", self.project.root, self.project.config_path)
        self.assertEqual(rc.identify_block("block:alpha"), ("demo", "alpha"))

    def env(self, block=None, project="demo", name="alpha"):
        env = {k: v for k, v in os.environ.items()
               if k not in ("REX_BLOCK", "REX_CREW_PROJECT", "REX_CREW_NAME")}
        if block:
            env["REX_BLOCK"] = block
        if project:
            env["REX_CREW_PROJECT"] = project
        if name:
            env["REX_CREW_NAME"] = name
        return mock_env(env)

    def test_trusted_without_a_pane(self):
        with self.env():
            self.assertEqual(rc.env_identity(), ("demo", "alpha"))
            self.assertEqual(rc.caller_identity(self.project), "alpha")
        with self.env(name=None):
            self.assertEqual(rc.env_identity(), ("demo", None))
            self.assertEqual(rc.caller_identity(self.project), "user")

    def test_a_pane_that_isnt_the_member_is_not_trusted(self):
        # The Pro's case: a new pane got riftlancer/design from the server.
        for block in ("block:somewhere-else", "block:lead"):
            with self.env(block=block):
                self.assertIsNone(rc.env_identity(), block)
        with self.env(block="block:somewhere-else"):
            self.assertEqual(rc.caller_identity(self.project), "user")  # not signed as alpha
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc.main(["whoami", "--json"])
            self.assertEqual(json.loads(out.getvalue())["name"], None)
            args = types.SimpleNamespace(project=None, name=None)
            self.assertIsNone(rc.statusline_identity(args))
        with self.env(block="block:lead"):  # the leader's pane, alpha's leaked env
            self.assertEqual(rc.caller_identity(self.project), "leader")

    def test_the_members_own_pane_agrees(self):
        with self.env(block="block:alpha"):
            self.assertEqual(rc.env_identity(), ("demo", "alpha"))
            self.assertEqual(rc.caller_identity(self.project), "alpha")

    def test_unreadable_state_trusts_the_env(self):
        # A pane can't be told apart when the state can't be read: the env
        # counts, as without REX_BLOCK. (Missing state is not unreadable.)
        if os.geteuid() == 0:
            self.skipTest("root reads it anyway")
        projects = os.path.join(rc.state_home(), "projects")
        for path, mode in ((projects, 0), (rc.registry_path(), 0),
                           (os.path.join(projects, "demo.json"), 0)):
            os.chmod(path, mode)
            try:
                with self.env(block="block:somewhere-else"):
                    self.assertEqual(rc.env_identity(), ("demo", "alpha"), path)
            finally:
                os.chmod(path, 0o755 if path == projects else 0o644)
        with self.env(block="block:somewhere-else"):
            self.assertIsNone(rc.env_identity())  # readable again: the block decides
        os.remove(rc.registry_path())  # not there at all is not unreadable
        with self.env(block="block:somewhere-else"):
            self.assertIsNone(rc.env_identity())

    def test_project_isnt_taken_from_a_leaked_env(self):
        elsewhere = tempfile.mkdtemp(prefix="rex-crew-nowhere-")
        self.addCleanup(shutil.rmtree, elsewhere, True)
        saved = os.getcwd()
        os.chdir(elsewhere)
        self.addCleanup(os.chdir, saved)
        with self.env():
            self.assertEqual(rc.resolve_project().name, "demo")
        with self.env(block="block:somewhere-else"):
            with self.assertRaises(rc.CrewError):
                rc.resolve_project()


def git_in(root, *argv):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", "-C", root] + list(argv), env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(shutil.which("git"), "no git")
class UpdatePlanTest(TempHomeCase):
    """`rex-crew update` against a clone of a throwaway repo, never this checkout."""

    def setUp(self):
        TempHomeCase.setUp(self)
        self.tmp = tempfile.mkdtemp(prefix="rex-crew-upd-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.origin = os.path.join(self.tmp, "origin.git")
        self.seed = os.path.join(self.tmp, "seed")
        self.work = os.path.join(self.tmp, "work")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.seed], check=True)
        self.write(self.seed, "bin/rex-crew", 'VERSION = "1.0.0"\n')
        self.write(self.seed, "skills/crew-lead/SKILL.md", "one\n")
        self.write(self.seed, "rex/rex_crew.lua", "-- lua\n")
        git_in(self.seed, "add", "-A")
        git_in(self.seed, "commit", "-qm", "one")
        git_in(self.seed, "remote", "add", "origin", self.origin)
        git_in(self.seed, "push", "-q", "-u", "origin", "main")
        subprocess.run(["git", "clone", "-q", self.origin, self.work], check=True)

    def write(self, root, rel, text):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def push(self, files, msg="two"):
        for rel, text in files.items():
            self.write(self.seed, rel, text)
        git_in(self.seed, "add", "-A")
        git_in(self.seed, "commit", "-qm", msg)
        git_in(self.seed, "push", "-q")

    def head(self):
        return git_in(self.work, "rev-parse", "HEAD")

    lua = {"stale": False, "why": None}

    def update(self, **kw):
        steps = []
        with mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "lua_staleness", lambda b, r: self.lua), \
                mock_attr(rc, "reload_rex", lambda b, r: steps.append("reload") or
                          {"ok": True, "generation": 7, "diagnostics": []}), \
                mock_attr(rc, "schedule_reload", lambda: steps.append("later")), \
                mock_attr(rc, "claude_plugin_step", lambda r, **k: steps.append("claude") or
                          {"installed": False}), \
                mock_attr(rc, "relay_restarts", lambda p, since, wait=0: steps.append("relays")
                          or []), \
                mock_attr(rc, "known_projects", lambda: []):
            res = rc.update_here(root=self.work, **kw)
        return res, steps

    def test_up_to_date(self):
        res, steps = self.update()
        self.assertEqual((res["status"], res["old_version"], steps), ("up to date", "1.0.0", []))
        self.assertIn("up to date", rc.update_summary(res)[0])

    def test_up_to_date_but_rex_runs_an_older_lua(self):
        self.lua = {"stale": True, "why": "the rex_crew.lua Rex runs is older than x"}
        res, steps = self.update()
        self.assertEqual((res["status"], steps), ("up to date", ["reload"]))
        self.assertEqual(res["reload"]["why"], self.lua["why"])
        text = "\n".join(rc.update_summary(res))
        self.assertIn("older than x, so:", text)
        self.assertIn("Rex config reloaded (generation 7)", text)
        res, steps = self.update(check=True)
        self.assertEqual(steps, [])  # --check only says so
        self.assertIn("would reload Rex: the rex_crew.lua Rex runs is older", res["notes"][0])
        res, steps = self.update(reload_later=True)
        self.assertEqual((steps, res["reload"]["scheduled"]), (["later"], True))  # crew_update

    def test_up_to_date_and_current_lua_means_no_reload(self):
        res, steps = self.update()
        self.assertEqual((steps, res.get("reload"), res["notes"]), ([], None, []))
        self.lua = {"stale": None, "why": "can't list Rex's actions"}
        res, steps = self.update()
        self.assertEqual(steps, [])
        self.assertIn("couldn't tell whether Rex runs the current rex_crew.lua", res["notes"][0])

    def test_a_refusal_only_mentions_an_older_lua(self):
        self.lua = {"stale": True, "why": "Rex runs a rex_crew.lua from before this version"}
        git_in(self.work, "checkout", "-q", "-b", "pro-wip")
        res = self.refused("has no upstream")
        text = "\n".join(rc.update_summary(res))
        self.assertIn("from before this version; `rex config reload` applies", text)

    def test_check_reports_without_changing(self):
        self.push({"bin/rex-crew": 'VERSION = "1.1.0"\n'})
        before = self.head()
        res, steps = self.update(check=True)
        self.assertEqual(res["status"], "would update")
        self.assertEqual((res["old_version"], res["new_version"]), ("1.0.0", "1.1.0"))
        self.assertEqual(res["files"], ["bin/rex-crew"])
        self.assertEqual(len(res["commits"]), 1)
        self.assertEqual((self.head(), steps), (before, []))
        self.assertIn("would update", rc.update_summary(res)[0])

    def test_update_applies(self):
        self.push({"bin/rex-crew": 'VERSION = "1.1.0"\n', "skills/crew-lead/SKILL.md": "two\n"})
        res, steps = self.update()
        self.assertEqual(res["status"], "updated")
        self.assertEqual(self.head(), res["new"])
        self.assertEqual(steps, ["reload", "claude", "relays"])
        self.assertTrue(any("new skills" in n for n in res["needs"]))
        text = "\n".join(rc.update_summary(res))
        self.assertIn("1.0.0 -> 1.1.0", text)
        self.assertIn("Rex config reloaded (generation 7), no problems", text)
        self.assertIn("still needs a restart", text)

    def test_no_relay_check_without_new_relay_code(self):
        self.push({"rex/rex_crew.lua": "-- new\n"})
        res, steps = self.update(reload_later=True)
        self.assertEqual(steps, ["claude", "later"])  # no relay wait; the reload comes last
        self.assertEqual(res["reload"], {"scheduled": True})
        self.assertEqual(res["needs"], [])

    def refused(self, why):
        before = self.head()
        res, steps = self.update()
        self.assertEqual(res["status"], "refused")
        self.assertIn(why, res["reason"])
        self.assertEqual((self.head(), steps), (before, []))
        return res

    def test_dirty_tree_is_refused(self):
        self.push({"bin/rex-crew": 'VERSION = "1.1.0"\n'})
        self.write(self.work, "skills/crew-lead/SKILL.md", "local edit\n")
        self.refused("uncommitted changes")

    def test_untracked_files_dont_block(self):
        self.write(self.work, "notes.txt", "mine\n")
        res, _ = self.update()
        self.assertEqual(res["status"], "up to date")

    def test_branch_without_upstream_is_refused(self):
        git_in(self.work, "checkout", "-q", "-b", "pro-wip")
        res = self.refused("has no upstream")
        self.assertIn("git merge origin/main", res["reason"])

    def test_detached_head_is_refused(self):
        git_in(self.work, "checkout", "-q", "--detach")
        self.refused("detached HEAD")

    def test_not_a_checkout_is_refused(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        with self.assertRaises(rc.UpdateRefused):
            rc.plan_update(plain)

    def test_diverged_is_refused(self):
        self.push({"bin/rex-crew": 'VERSION = "1.1.0"\n'})
        self.write(self.work, "local.txt", "x\n")
        git_in(self.work, "add", "-A")
        git_in(self.work, "commit", "-qm", "local")
        self.refused("not a fast-forward")

    def test_local_commits_only(self):
        self.write(self.work, "local.txt", "x\n")
        git_in(self.work, "add", "-A")
        git_in(self.work, "commit", "-qm", "local")
        res, steps = self.update()
        self.assertEqual(res["status"], "up to date")
        self.assertIn("1 commit(s) not in origin/main", res["notes"][0])

    def test_cli_exit_status_and_json(self):
        git_in(self.work, "checkout", "-q", "-b", "pro-wip")
        out, err = io.StringIO(), io.StringIO()
        with mock_attr(rc, "checkout_root", lambda: self.work), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(["update", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "refused")
        self.assertIn("didn't go through", err.getvalue())


def lua_token(fp, path):
    """The keyword rex_crew.lua's fingerprint() makes (unsafe bytes %-escaped)."""
    where = re.sub(rb"[^A-Za-z0-9/._~-]", lambda m: b"%%%02X" % m.group(0)[0],
                   path.encode("utf-8")).decode("ascii")
    return "rexcrew-lua:%s@%s" % (fp, where)


class LuaStalenessTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.root = tempfile.mkdtemp(prefix="rex-crew co-")  # a space, like Application Support
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "rex"))
        self.lua = os.path.join(self.root, "rex", "rex_crew.lua")
        self.write(self.lua, "-- version one, rexcrew-lua\n")

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def staleness(self, actions, code=0):
        env = {k: v for k, v in os.environ.items()
               if k not in ("REX_CREW_SERVER_INSTANCE", "REX_SERVER")}
        with mock_env(env), mock_attr(rc, "run_rex", lambda b, argv, t: (
                code, json.dumps({"actions": actions}), "")), \
                mock_attr(rc, "rex_config_path", lambda: "/nowhere/rex/init.lua"):
            return rc.lua_staleness("rex", self.root)

    def crew_open(self, token, source=None):
        kw = "rex-crew crew open" + (" " + token if token else "")
        return [{"name": "crew_open", "keywords": kw,
                 "source": (self.lua if source is None else source) + ":233"}]

    def test_fingerprint_is_adler32_and_size(self):
        data = b"-- version one, rexcrew-lua\n"
        self.assertEqual(rc.lua_fingerprint(self.lua), "%08x-%d" % (zlib_adler32(data), len(data)))
        self.assertIsNone(rc.lua_fingerprint(self.lua + ".missing"))

    def test_token_parses_back(self):
        token = lua_token("0000abcd-12", "/a b/rex_crew.lua")
        self.assertIn("%20", token)
        self.assertEqual(rc.parse_lua_mark("x " + token + " y"), ("0000abcd-12", "/a b/rex_crew.lua"))
        self.assertIsNone(rc.parse_lua_mark("x y"))

    def test_same_file(self):
        out = self.staleness(self.crew_open(lua_token(rc.lua_fingerprint(self.lua), self.lua)))
        self.assertEqual(out, {"stale": False, "why": None})

    def test_file_changed_on_disk(self):
        token = lua_token(rc.lua_fingerprint(self.lua), self.lua)
        self.write(self.lua, "-- version two, rexcrew-lua\n")
        out = self.staleness(self.crew_open(token))
        self.assertTrue(out["stale"])
        self.assertIn("older than " + self.lua, out["why"])

    def test_the_file_the_module_names_wins_over_a_relative_source(self):
        # A module next to the server's init.lua: Rex says "rex_crew.lua:257",
        # which this CLI can't place; the module's own path settles it.
        beside = os.path.join(self.root, "conf")
        os.makedirs(beside)
        other = os.path.join(beside, "rex_crew.lua")
        self.write(other, "-- the copy Rex runs, rexcrew-lua\n")
        token = lua_token(rc.lua_fingerprint(other), other)
        out = self.staleness(self.crew_open(token, "rex_crew.lua"))
        self.assertEqual(out["stale"], False)  # not the checkout's (different) file
        self.write(other, "-- the copy, changed, rexcrew-lua\n")
        out = self.staleness(self.crew_open(token, "rex_crew.lua"))
        self.assertTrue(out["stale"])
        self.assertIn(other, out["why"])

    def test_a_relative_source_that_cant_be_placed_is_cant_tell(self):
        fp = rc.lua_fingerprint(self.lua)
        out = self.staleness(self.crew_open("rexcrew-lua:" + fp, "rex_crew.lua"))
        self.assertIsNone(out["stale"])  # never the checkout's file instead
        self.assertIn("can't tell which file", out["why"])
        out = self.staleness(self.crew_open("rexcrew-lua:%s@rel/rex_crew.lua" % fp,
                                            "rex_crew.lua"))
        self.assertIsNone(out["stale"])  # a relative path from the module too
        out = self.staleness(self.crew_open("rexcrew-lua:" + fp, ""))
        self.assertEqual(out["stale"], False)  # no source at all: the checkout's file

    def test_relative_source_below_this_init_lua(self):
        conf = os.path.join(self.root, "conf")
        os.makedirs(os.path.join(conf, "rc", "rex"))
        other = os.path.join(conf, "rc", "rex", "rex_crew.lua")
        self.write(other, "-- a copy\n")
        env = {k: v for k, v in os.environ.items() if k != "REX_CREW_SERVER_INSTANCE"}
        actions = self.crew_open("rexcrew-lua:" + rc.lua_fingerprint(other), "rc/rex/rex_crew.lua")
        with mock_env(env), mock_attr(rc, "run_rex", lambda b, argv, t: (
                0, json.dumps({"actions": actions}), "")), \
                mock_attr(rc, "rex_config_path", lambda: os.path.join(conf, "init.lua")):
            out = rc.lua_staleness("rex", self.root)
        self.assertEqual(out["stale"], False)

    def test_module_from_before_fingerprints(self):
        # The file Rex read it from has fingerprints now: not loaded yet.
        self.assertTrue(self.staleness(self.crew_open(None))["stale"])
        # A copy without them (rexd's): update never refreshes it; a note only.
        self.write(self.lua, "-- an old copy\n")
        out = self.staleness(self.crew_open(None))
        self.assertIsNone(out["stale"])
        self.assertIn("update doesn't refresh", out["why"])
        out = self.staleness(self.crew_open(None, "rex_crew.lua"))  # can't be placed
        self.assertIsNone(out["stale"])

    def test_cant_tell(self):
        self.assertIsNone(self.staleness(self.crew_open("rexcrew-lua:none@" + self.lua))["stale"])
        self.assertIsNone(self.staleness([])["stale"])  # rex-crew not loaded: install.sh
        self.assertIsNone(self.staleness([], code=1)["stale"])

    def test_another_server_is_refused(self):
        with mock_env(dict(os.environ, REX_CREW_SERVER_INSTANCE="i-1")), \
                mock_attr(rc, "run_rex", lambda b, argv, t: (0, json.dumps({"instance_id": "x"}),
                                                              "")):
            out = rc.lua_staleness("rex", self.root)
        self.assertIsNone(out["stale"])
        self.assertIn("refusing", out["why"])


def zlib_adler32(data):
    import zlib
    return zlib.adler32(data) & 0xffffffff


class UpdateStepsTest(TempHomeCase):
    def test_reload_and_where_rex_loads_from(self):
        root = "/src/rex-crew"
        answers = {
            "config": (0, json.dumps({"generation": 4, "diagnostics": []}), ""),
            "actions": (0, json.dumps({"actions": [
                {"name": "crew_open", "source": root + "/rex/rex_crew.lua:320"}]}), "")}
        with mock_attr(rc, "run_rex", lambda b, argv, t: answers[argv[0]]), \
                mock_attr(os.path, "realpath", lambda p: p):
            out = rc.reload_rex("rex", root)
        self.assertEqual((out["ok"], out["generation"], out["note"]), (True, 4, None))
        answers["actions"] = (0, json.dumps([{"name": "crew_open",
                                              "source": "/rexd/plugins/x/rex/rex_crew.lua:9"}]),
                              "")
        answers["config"] = (1, json.dumps({"generation": 5, "diagnostics": [
            {"severity": "error", "message": "boom"}]}), "")
        with mock_attr(rc, "run_rex", lambda b, argv, t: answers[argv[0]]), \
                mock_attr(os.path, "realpath", lambda p: p):
            out = rc.reload_rex("rex", root)
        self.assertFalse(out["ok"])
        self.assertIn("not from this checkout", out["note"])
        self.assertIn("boom", "\n".join(rc.update_summary({
            "status": "updated", "reload": out, "files": [], "commits": []})))
        answers["actions"] = (0, json.dumps([{"name": "crew_open",
                                              "source": "rex-crew/rex/rex_crew.lua:9"}]), "")
        with mock_attr(rc, "run_rex", lambda b, argv, t: answers[argv[0]]), \
                mock_attr(os.path, "realpath", lambda p: p):
            self.assertIsNone(rc.reload_rex("rex", root)["note"])  # relative to init.lua
        answers["actions"] = (0, json.dumps({"actions": []}), "")
        with mock_attr(rc, "run_rex", lambda b, argv, t: answers[argv[0]]):
            self.assertIn("install.sh --rex", rc.reload_rex("rex", root)["note"])

    def stub_claude(self, entries):
        d = tempfile.mkdtemp(prefix="rex-crew-claude-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "claude")
        with open(path, "w") as f:
            f.write("#!%s\nimport json, sys\nargs = sys.argv[1:]\n"
                    "open(%r, 'a').write(' '.join(args) + '\\n')\n"
                    "if args[:3] == ['plugin', 'list', '--json']:\n"
                    "    print(json.dumps(%s))\n" % (sys.executable, path + ".log",
                                                     json.dumps(entries)))
        os.chmod(path, 0o755)
        return path

    def calls(self, claude):
        try:
            with open(claude + ".log") as f:
                return [l.strip() for l in f if not l.startswith("plugin list")]
        except OSError:
            return []

    def test_claude_plugin(self):
        root = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-co-"))
        self.addCleanup(shutil.rmtree, root, True)
        entry = {"id": "rex-crew@rex-crew", "version": "0.3.0", "readFromFolder": root,
                 "folderVersion": "0.3.0"}
        claude = self.stub_claude([entry])
        res = rc.claude_plugin_step(root, claude=claude)
        self.assertEqual((res["installed"], res["updated"], self.calls(claude)), (True, False, []))
        claude = self.stub_claude([dict(entry, folderVersion="0.4.0")])
        self.assertIn("would run", rc.claude_plugin_step(root, check=True, claude=claude)["note"])
        res = rc.claude_plugin_step(root, claude=claude)
        self.assertEqual((res["updated"], res["version"]), (True, "0.4.0"))
        self.assertEqual(self.calls(claude), ["plugin update rex-crew@rex-crew"])
        claude = self.stub_claude([dict(entry, readFromFolder="/elsewhere")])
        self.assertIn("not this checkout", rc.claude_plugin_step(root, claude=claude)["note"])
        self.assertEqual(self.calls(claude), [])
        claude = self.stub_claude([{"id": "rex-crew@mine", "version": "0.3.0"}])  # a copy
        self.assertTrue(rc.claude_plugin_step(root, claude=claude)["updated"])
        self.assertEqual(self.calls(claude), ["plugin marketplace update mine",
                                              "plugin update rex-crew@mine"])
        claude = self.stub_claude([{"id": "other@x"}])
        self.assertEqual(rc.claude_plugin_step(root, claude=claude), {"installed": False})
        with mock_attr(shutil, "which", lambda n: None):
            self.assertEqual(rc.claude_plugin_step(root), {"installed": False})

    def test_relay_restarts(self):
        class P(object):
            def __init__(self, name):
                self.name = name

        logs = {"a": ["2026-01-01T00:00:00Z relay 1: rex-crew changed on disk; restarting x",
                      "2026-01-02T00:00:05Z relay 1: rex-crew changed on disk; restarting the "
                      "relay with the new code"],
                "b": ["2026-01-02T00:00:05Z relay 2: new code in x doesn't load (boom); keeping"],
                "c": ["2026-01-01T00:00:00Z relay 3: rex-crew changed on disk; restarting old"]}
        os.makedirs(os.path.join(rc.state_home(), "projects"))
        for n, lines in logs.items():
            with open(os.path.join(rc.state_home(), "projects", n + ".relay.log"), "w") as f:
                f.write("\n".join(lines) + "\n")
        running = {"a": True, "b": True, "c": True, "d": False}
        with mock_attr(rc, "relay_running", lambda p: running[p.name]):
            out = rc.relay_restarts([P(n) for n in "abcd"], "2026-01-02T00:00:00Z", wait=0,
                                    sleep=lambda s: None)
        self.assertEqual([(r["project"], r["status"]) for r in out],
                         [("a", "restarted"), ("b", "rejected"), ("c", "unconfirmed"),
                          ("d", "not running")])

    def test_restart_idle_members(self):
        project = self.make_project()
        rows = [{"name": "leader", "pane": "open", "running": True, "state": "idle"},
                {"name": "alpha", "pane": "open", "running": True, "state": "idle"},
                {"name": "bob", "pane": "open", "running": True, "state": "working"},
                {"name": "term", "pane": "open", "running": True, "state": "shell",
                 "shell": True}]
        done = []
        fake = types.SimpleNamespace(bin="rex", program_state=lambda b, s: {"state": "idle"})
        with mock_attr(rc, "Rex", lambda: fake), \
                mock_attr(rc, "World", lambda r: None), \
                mock_attr(rc, "member_rows", lambda r, p, w: [dict(x) for x in rows]), \
                mock_attr(rc, "restart_member", lambda r, p, w, m, fresh=False:
                          done.append(m["name"])), \
                mock_attr(rc, "ensure_relay", lambda *a: None):
            restarted, skipped = rc.restart_idle_members([project])
            self.assertEqual(done, ["alpha"])  # never the leader, a busy member or a shell
            self.assertEqual({s["name"]: s["reason"] for s in skipped},
                             {"bob": "working", "term": "a plain shell"})
            done[:] = []
            restarted, skipped = rc.restart_idle_members([project], me=("demo", "alpha"))
            self.assertEqual(done, [])  # not the pane running the update
            self.assertIn({"project": "demo", "name": "alpha", "reason": "this pane"}, skipped)

    def test_update_on_host(self):
        calls = []
        replies = [{"result": json.dumps({"status": "updated", "reload": {"scheduled": True},
                                          "old": "a" * 40, "new": "b" * 40, "files": [],
                                          "commits": ["x"], "old_version": "1",
                                          "new_version": "2"})},
                   {"result": json.dumps({"scheduled_at": 1, "done": False})},
                   {"result": json.dumps({"done": True, "ok": True, "generation": 9,
                                          "diagnostics": []})}]

        def action(rex_bin, host, name, args=None, timeout=None):
            calls.append((host, name, args))
            return replies[len(calls) - 1]

        with mock_attr(rc, "host_action", action):
            res = rc.update_on_host("rex", "pro.ts.net", False, True, False,
                                    sleep=lambda s: None)
        self.assertEqual(calls[0], ("pro.ts.net", "crew_update",
                                    {"check": False, "restart_idle": True, "all_projects": True}))
        self.assertEqual([c[2] for c in calls[1:]], [{"reload_report": True}] * 2)
        self.assertEqual((res["host"], res["reload"]["generation"]), ("pro.ts.net", 9))
        self.assertIn("pro: rex-crew updated", rc.update_summary(res)[0])

        def old_host(*a, **k):
            raise rc.CrewError("pro.ts.net: no crew_update action there (rex-crew is missing "
                               "or older than this one)")

        with mock_attr(rc, "host_action", old_host):
            res = rc.update_on_host("rex", "pro.ts.net", False, False, False)
        self.assertEqual(res["status"], "error")
        self.assertIn("older than this one", rc.update_summary(res)[0])

    def test_hosts_honor_rex_crew_hosts(self):
        seen = []
        with mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "rex_hosts", lambda *a: ["h1.ts.net", "h2.ts.net"]), \
                mock_attr(rc, "update_here", lambda *a, **k: {"status": "up to date",
                                                              "old": "c" * 40,
                                                              "old_version": "1"}), \
                mock_attr(rc, "update_on_host", lambda b, h, *a: seen.append(h) or
                          {"host": h, "status": "refused", "reason": "branch pro-wip has no "
                           "upstream"}), \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            code = rc.main(["update", "--all-hosts"])
        self.assertEqual((seen, code), (["h1.ts.net", "h2.ts.net"], 1))
        self.assertIn("h1: rex-crew not updated: branch pro-wip has no upstream", out.getvalue())


class PinnedServerTest(TempHomeCase):
    def whoami(self, instance):
        calls = []

        def fake(rex_bin, argv, timeout):
            calls.append(argv)
            if argv[0] == "whoami":
                return 0, json.dumps({"instance_id": instance}), ""
            return 0, json.dumps({"generation": 2, "diagnostics": []}), ""
        return fake, calls

    def test_outside_an_action_nothing_is_checked(self):
        fake, calls = self.whoami("x")
        env = {k: v for k, v in os.environ.items() if k != "REX_CREW_SERVER_INSTANCE"}
        with mock_env(env), mock_attr(rc, "run_rex", fake):
            rc.check_pinned_server("rex")
        self.assertEqual(calls, [])

    def test_the_server_that_asked(self):
        fake, calls = self.whoami("inst-1")
        with mock_env(dict(os.environ, REX_CREW_SERVER_INSTANCE="inst-1")), \
                mock_attr(rc, "run_rex", fake):
            rc.check_pinned_server("rex")
            out = rc.reload_rex("rex", "/nowhere")
        self.assertIsNone(out["error"])
        self.assertIn(["config", "reload", "--json"], calls)

    def test_another_server_is_never_reloaded(self):
        fake, calls = self.whoami("the-real-one")
        with mock_env(dict(os.environ, REX_CREW_SERVER_INSTANCE="inst-1",
                           REX_SERVER="unix:///real.sock")), mock_attr(rc, "run_rex", fake):
            with self.assertRaises(rc.CrewError) as e:
                rc.check_pinned_server("rex")
            self.assertIn("not the one that ran this action", str(e.exception))
            out = rc.reload_rex("rex", "/nowhere")
            with self.assertRaises(rc.CrewError):
                rc.Rex()  # crew_projects --tabs and the rest go through Rex()
        self.assertFalse(out["ok"])
        self.assertIn("refusing", out["error"])
        self.assertNotIn(["config", "reload", "--json"], calls)


class OutlivingEnvTest(TempHomeCase):
    def test_detached_children_drop_the_instance_pin(self):
        seen = []

        def popen(argv, **kw):
            seen.append(kw.get("env"))
            return types.SimpleNamespace(pid=0)

        project = self.make_project()
        os.makedirs(os.path.join(rc.state_home(), "projects"), exist_ok=True)
        env = dict(os.environ, REX_CREW_SERVER_INSTANCE="i-1", REX_SERVER="unix:///x.sock")
        env.pop("REX_CREW_NO_RELAY", None)
        with mock_env(env), mock_attr(subprocess, "Popen", popen), \
                mock_attr(rc, "relay_running", lambda p: False):
            rc.ensure_relay(project, "rex")
            REAL_REFRESH_IN_BACKGROUND()
        self.assertEqual(len(seen), 2)
        for e in seen:
            self.assertNotIn("REX_CREW_SERVER_INSTANCE", e)
            self.assertEqual(e["REX_SERVER"], "unix:///x.sock")  # the socket path survives
        self.assertNotIn("REX_BLOCK", seen[0])


class UpdateSafetyTest(TempHomeCase):
    def test_git_cant_prompt(self):
        seen = []

        def fake_run(argv, **kw):
            seen.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, "", "")

        env = {k: v for k, v in os.environ.items() if k not in ("GIT_SSH_COMMAND", "GIT_SSH")}
        with mock_env(env), mock_attr(subprocess, "run", fake_run):
            rc.git("/repo", "fetch", "origin")
        argv, kw = seen[-1]
        self.assertEqual(argv[-2:], ["fetch", "origin"])
        self.assertTrue(kw["start_new_session"])
        self.assertEqual(kw["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(kw["env"]["GIT_SSH_COMMAND"], "ssh -o BatchMode=yes")
        with mock_env(dict(env, GIT_SSH_COMMAND="ssh -i key")), \
                mock_attr(subprocess, "run", fake_run):
            rc.git("/repo", "fetch")
        self.assertEqual(seen[-1][1]["env"]["GIT_SSH_COMMAND"], "ssh -i key")

        def own_ssh(argv, **kw):
            seen.append((argv, kw))
            out = "ssh -i mine" if "core.sshCommand" in argv else ""
            return subprocess.CompletedProcess(argv, 0, out, "")

        with mock_env(env), mock_attr(subprocess, "run", own_ssh):
            rc.git("/repo", "fetch")
        self.assertNotIn("GIT_SSH_COMMAND", seen[-1][1]["env"])  # core.sshCommand rules

    def test_action_budget_fits_the_lua_limit(self):
        a = rc.UPDATE_ACTION_LIMITS
        self.assertLess(a["fetch"] + a["plugin_list"] + 2 * a["plugin"] + a["relays"], 220)
        with open(os.path.join(ROOT, "rex", "rex_crew.lua")) as f:
            self.assertIn("crew(argv, 220, true)", f.read())
        seen = {}
        with mock_attr(rc, "plan_update", lambda root, fetch=True, fetch_timeout=0:
                       seen.update(fetch=fetch_timeout) or {
                           "old": "a", "new": "b", "files": ["bin/rex-crew"], "commits": [],
                           "branch": "main", "upstream": "origin/main", "ahead": 0}), \
                mock_attr(rc, "git", lambda *a, **k: (0, "", "")), \
                mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "schedule_reload", lambda: None), \
                mock_attr(rc, "claude_plugin_step", lambda r, limits=None:
                          seen.update(plugin=limits["plugin"]) or {}), \
                mock_attr(rc, "relay_restarts", lambda p, since, wait=0:
                          seen.update(relays=wait) or []), \
                mock_attr(rc, "known_projects", lambda: []):
            rc.update_here(root="/r", reload_later=True)
        self.assertEqual(seen, {"fetch": 60, "plugin": 40, "relays": 10})

    def test_summary_names_the_folder_claude_reads(self):
        res = {"status": "updated", "root": "/src/rex-crew", "files": [], "commits": [],
               "claude_plugin": {"installed": True, "id": "rex-crew@rex-crew",
                                 "folder": "/elsewhere/rex-crew"}}
        text = "\n".join(rc.update_summary(res))
        self.assertIn("reads /elsewhere/rex-crew", text)
        self.assertNotIn("reads this checkout", text)
        res["claude_plugin"]["folder"] = "/src/rex-crew"
        self.assertIn("reads this checkout", "\n".join(rc.update_summary(res)))

    def test_member_busy_by_restart_time_is_left_alone(self):
        project = self.make_project()
        project.state["crew"] = {"alpha": {"block_id": "b-a", "session": "s"}}
        project.save_state()
        rows = [{"name": "leader", "pane": "open", "running": True, "state": "idle"},
                {"name": "alpha", "pane": "open", "running": True, "state": "idle"}]
        done = []
        fake = types.SimpleNamespace(bin="rex", program_state=lambda b, s: {"state": "working"})
        with mock_attr(rc, "Rex", lambda: fake), mock_attr(rc, "World", lambda r: None), \
                mock_attr(rc, "member_rows", lambda r, p, w: [dict(x) for x in rows]), \
                mock_attr(rc, "restart_member", lambda *a, **k: done.append(1)), \
                mock_attr(rc, "ensure_relay", lambda *a: None):
            restarted, skipped = rc.restart_idle_members([project])
        self.assertEqual((done, restarted), ([], []))
        self.assertEqual(skipped, [{"project": "demo", "name": "alpha", "reason": "now working"}])


class PaneEnvTest(TempHomeCase):
    def test_opencode_member_loads_plugin(self):
        project = self.make_project()
        env = rc.pane_env(project, "alpha")
        self.assertEqual(env["REX_CREW_NAME"], "alpha")
        config = json.loads(env["OPENCODE_CLI_CONFIG_CONTENT"])
        plugin = config["plugins"][0]
        self.assertTrue(os.path.isfile(os.path.join(plugin["package"], "tui.tsx")))
        self.assertTrue(plugin["options"]["cli"].endswith("rex-crew"))

    def test_other_members_get_no_plugin(self):
        project = self.make_project()
        self.assertNotIn("OPENCODE_CLI_CONFIG_CONTENT", rc.pane_env(project, "bob"))
        self.assertNotIn("OPENCODE_CLI_CONFIG_CONTENT", rc.pane_env(project, "leader"))


class CodexLaunchTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project(config_with_codex())
        self.member = self.project.member("carol")

    def test_new_member_starts_and_queues_rename(self):
        slot = self.project.slot("carol")
        argv = rc.agent_argv(self.project, self.member, slot)
        self.assertEqual(argv[:2], ["codex", "--approve-for-me"])
        self.assertIn(rc.CODEX_STATUS_LINE, argv)
        controls = [e for e in rc.read_log(self.project) if e.get("control")]
        self.assertEqual([(e["to"], e["text"], e["status"]) for e in controls],
                         [("carol", "/rename demo/carol", "pending")])
        rc.agent_argv(self.project, self.member, {}, fresh=True)
        self.assertEqual(len([e for e in rc.read_log(self.project) if e.get("control")]), 1)

    def test_member_that_ran_before_resumes_last(self):
        slot = {"started_at": "2026-01-01T00:00:00Z"}
        argv = rc.agent_argv(self.project, self.member, slot)
        self.assertEqual(argv[:3], ["codex", "resume", "--last"])
        self.assertEqual([e for e in rc.read_log(self.project) if e.get("control")], [])

    def test_control_waits_for_idle_and_is_typed(self):
        self.project.slot("carol")["block_id"] = "b1"
        rc.queue_control(self.project, "carol", "/rename demo/carol")
        world = FakeWorld(["b1"])
        busy = FakeRex(state={"state": "working"})
        self.assertEqual(rc.flush_pending(busy, self.project, world), 0)
        self.assertEqual(busy.typed, [])
        idle = FakeRex(state={"state": "idle"})
        self.assertEqual(rc.flush_pending(idle, self.project, world), 1)
        self.assertEqual(idle.typed, [("b1", "/rename demo/carol")])
        self.assertEqual(idle.pastes, [])

    def test_pending_control_does_not_hold_messages(self):
        self.project.slot("carol")["block_id"] = "b1"
        rc.queue_control(self.project, "carol", "/rename demo/carol")
        rc.log_message(self.project, {"id": "m1", "at": rc.now_iso(), "from": "leader",
                                      "to": "carol", "text": "task", "status": "pending"})
        fake = FakeRex(state={"state": "working"})
        self.assertEqual(rc.flush_pending(fake, self.project, FakeWorld(["b1"])), 1)
        self.assertEqual(fake.pastes, [("b1", "task")])

    def test_codex_without_state_is_not_ready(self):
        self.project.slot("carol")["block_id"] = "b1"
        fake = FakeRex(state=None)
        ok, reason = rc.try_deliver(fake, self.project, FakeWorld(["b1"]), "carol", "hi")
        self.assertFalse(ok)
        self.assertIn("isn't ready", reason)
        self.assertEqual(fake.pastes, [])
        self.project.slot("bob")["block_id"] = "b2"
        ok, _ = rc.try_deliver(fake, self.project, FakeWorld(["b2"]), "bob", "hi")
        self.assertTrue(ok)  # Claude Code needs no reported state


class MailboxTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(["-p", self.project.root] + list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_numbered_in_order(self):
        for i, who in enumerate(["alpha", "bob", "alpha"]):
            rc.mail_message(self.project, who, " msg %d \n" % i)
        mail = rc.read_mail(self.project)
        self.assertEqual([(m["seq"], m["from"], m["text"]) for m in mail],
                         [(1, "alpha", "msg 0"), (2, "bob", "msg 1"), (3, "alpha", "msg 2")])
        self.assertEqual(len({m["id"] for m in mail}), 3)
        self.assertTrue(all(rc.iso_time(m["at"]) for m in mail))
        self.assertEqual((rc.last_mail_seq(self.project), rc.unread_mail_count(self.project)),
                         (3, 3))
        self.assertEqual(oct(os.stat(rc.mail_path(self.project)).st_mode & 0o777), "0o600")

    def test_concurrent_senders_keep_arrival_order(self):
        senders, each = 8, 25
        script = ("import importlib.machinery, importlib.util, sys\n"
                  "l = importlib.machinery.SourceFileLoader('rc', %r)\n"
                  "sp = importlib.util.spec_from_loader('rc', l)\n"
                  "rc = importlib.util.module_from_spec(sp); l.exec_module(rc)\n"
                  "p = rc.Project(%r)\n"
                  "for i in range(%d):\n"
                  "    rc.mail_message(p, sys.argv[1], '%%s %%d ' %% (sys.argv[1], i) + 'x' * 3000)\n"
                  % (os.path.join(ROOT, "bin", "rex-crew"), self.project.root, each))
        procs = [subprocess.Popen([sys.executable, "-c", script, "s%d" % n], env=os.environ)
                 for n in range(senders)]
        self.assertEqual([p.wait(120) for p in procs], [0] * senders)
        with open(rc.mail_path(self.project), "rb") as f:
            lines = f.read().split(b"\n")
        self.assertEqual(lines[-1], b"")
        mail = [json.loads(l) for l in lines[:-1]]  # every line whole
        self.assertEqual([m["seq"] for m in mail], list(range(1, senders * each + 1)))
        for n in range(senders):
            mine = [int(m["text"].split()[1]) for m in mail if m["from"] == "s%d" % n]
            self.assertEqual(mine, list(range(each)))  # each sender's order is kept
        self.assertEqual(rc.last_mail_seq(self.project), senders * each)

    def test_a_line_cut_short_is_skipped(self):
        rc.mail_message(self.project, "alpha", "one")
        with open(rc.mail_path(self.project), "a") as f:
            f.write('{"seq": 2, "from": "bob", "te')  # a crash mid-write
        self.assertEqual(rc.last_mail_seq(self.project), 1)
        rc.mail_message(self.project, "bob", "two")
        self.assertEqual([(m["seq"], m["text"]) for m in rc.read_mail(self.project)],
                         [(1, "one"), (2, "two")])
        with mock_attr(rc, "MAIL_TAIL_CHUNK", 7):  # lines longer than a chunk
            self.assertEqual(rc.last_mail_seq(self.project), 2)

    def test_next_reads_one_at_a_time(self):
        rc.mail_message(self.project, "alpha", "first\nsecond line")
        rc.mail_message(self.project, "bob", "other")
        code, out, _ = self.cli("mail")
        self.assertEqual(code, 0)
        self.assertIn("2 unread", out)
        self.assertIn("#1", out)
        self.assertIn("alpha: first second line", out)
        code, out, _ = self.cli("mail", "next")
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("[from alpha] #1 20"), lines[0])
        self.assertEqual(lines[1:3], ["first", "second line"])
        self.assertIn("1 more unread", out)
        self.assertEqual(rc.unread_mail_count(self.project), 1)
        code, out, _ = self.cli("mail", "next", "--json")
        data = json.loads(out)
        self.assertEqual((data["message"]["from"], data["message"]["text"], data["unread"]),
                         ("bob", "other", 0))
        code, out, _ = self.cli("mail", "next")
        self.assertEqual(out.strip(), "no unread mail")
        self.assertIsNone(json.loads(self.cli("mail", "next", "--json")[1])["message"])
        self.assertEqual(json.loads(self.cli("mail", "--json")[1]),
                         {"unread": 0, "messages": []})

    def test_read_by_number_and_history(self):
        for i in range(4):
            rc.mail_message(self.project, "alpha", "m%d" % i)
        code, out, _ = self.cli("mail", "read", "#3")
        self.assertIn("m2", out)
        self.assertEqual(rc.mail_state(self.project)["extra"], [3])
        msg_id = rc.read_mail(self.project)[0]["id"]
        self.cli("mail", "read", msg_id)
        st = rc.mail_state(self.project)
        self.assertEqual((st["upto"], st["extra"]), (1, [3]))
        self.assertEqual([m["seq"] for m in rc.unread_mail(self.project)], [2, 4])
        self.assertEqual(rc.unread_mail_count(self.project), 2)
        self.assertEqual(rc.take_mail(self.project)[0]["seq"], 2)  # oldest unread
        st = rc.mail_state(self.project)
        self.assertEqual((st["upto"], st["extra"]), (3, []))
        history = json.loads(self.cli("mail", "all", "--json")[1])
        self.assertEqual([(m["seq"], m["read"]) for m in history],
                         [(1, True), (2, True), (3, True), (4, False)])
        out = self.cli("mail", "all")[1]
        self.assertIn("* #4", out)
        self.assertIn("  #1", out)
        code, _, err = self.cli("mail", "read", "99")
        self.assertNotEqual(code, 0)
        self.assertIn("no message 99", err)
        code, _, err = self.cli("mail", "read")
        self.assertNotEqual(code, 0)

    def test_pending_messages_move_to_the_mailbox(self):
        old = [{"id": "a1", "at": "2026-01-01T00:00:00Z", "from": "alpha", "to": "leader",
                "text": "[from alpha] old report", "status": "pending", "reason": "busy"},
               {"id": "a2", "at": "2026-01-01T00:00:01Z", "from": "leader", "to": "bob",
                "text": "a task", "status": "pending"},
               {"id": "a3", "at": "2026-01-01T00:00:02Z", "from": "bob", "to": "leader",
                "text": "[from bob] second", "status": "pending"},
               {"id": "a4", "at": "2026-01-01T00:00:03Z", "from": "rex-crew", "to": "leader",
                "text": "/reload-plugins", "status": "pending", "control": True},
               {"id": "a5", "at": "2026-01-01T00:00:04Z", "from": "alpha", "to": "leader",
                "text": "[from alpha] long ago", "status": "delivered"}]
        rc.rewrite_log(self.project, old)
        rc.flush_pending(FakeRex(), self.project, FakeWorld([]))
        mail = rc.read_mail(self.project)
        self.assertEqual([(m["seq"], m["from"], m["text"], m["sent_at"], m["via"]) for m in mail],
                         [(1, "alpha", "old report", "2026-01-01T00:00:00Z", "migrated"),
                          (2, "bob", "second", "2026-01-01T00:00:02Z", "migrated")])
        log = {e["id"]: e for e in rc.read_log(self.project)}
        self.assertEqual(len(log), 5)  # nothing added, nothing lost
        self.assertEqual((log["a1"]["status"], log["a1"]["mail"]), ("mailed", 1))
        self.assertNotIn("reason", log["a1"])
        self.assertEqual(log["a2"]["status"], "pending")  # tasks to members stay
        self.assertEqual(log["a4"]["status"], "pending")  # and agent commands
        self.assertEqual(log["a5"]["status"], "delivered")
        rc.flush_pending(FakeRex(), self.project, FakeWorld([]))
        self.assertEqual(len(rc.read_mail(self.project)), 2)  # only once

    def test_a_retry_after_a_crash_files_nothing_twice(self):
        # Migration: filed, then the log rewrite failed.
        rc.rewrite_log(self.project, [{"id": "p1", "at": "2026-01-01T00:00:00Z", "from": "alpha",
                                        "to": "leader", "text": "[from alpha] old",
                                        "status": "pending"}])

        def crash(*a):
            raise OSError("crash")

        with mock_attr(rc, "rewrite_log", crash):
            with self.assertRaises(OSError):
                rc.migrate_log_to_mail(self.project)
        self.assertEqual(rc.read_log(self.project)[0]["status"], "pending")
        rc.migrate_log_to_mail(self.project)
        self.assertEqual([m["src"] for m in rc.read_mail(self.project)], ["log:p1"])
        self.assertEqual(rc.read_log(self.project)[0]["status"], "mailed")
        # Outbox: filed, then the file couldn't be removed.
        rc.write_outbox(self.project, "alpha", ["leader"], "from the outbox")
        real_remove = os.remove
        with mock_attr(os, "remove", crash):
            with self.assertRaises(OSError):
                rc.process_outbox(FakeRex(), self.project, FakeWorld([]))
        self.assertEqual(len(rc.outbox_files(self.project)), 1)
        with mock_attr(os, "remove", real_remove):
            rc.process_outbox(FakeRex(), self.project, FakeWorld([]))
        self.assertEqual(rc.outbox_files(self.project), [])
        self.assertEqual([m["text"] for m in rc.read_mail(self.project)],
                         ["old", "from the outbox"])
        # A send whose log entry can't be written is still one filed message,
        # not also an outbox copy.

        class Down(object):
            def __init__(self):
                raise rc.CrewError("rex unreachable")

        with mock_attr(rc, "log_message", crash), mock_attr(rc, "Rex", Down), \
                mock_attr(rc, "ensure_relay", lambda *a: False):
            results = rc.send_message(self.project, "alpha", ["leader"], "logless")
        self.assertEqual(results[0][1], "mailed")
        self.assertEqual(rc.outbox_files(self.project), [])
        self.assertEqual([m["text"] for m in rc.read_mail(self.project)],
                         ["old", "from the outbox", "logless"])

    def test_source_ids_are_found_only_near_the_end(self):
        rc.mail_message(self.project, "alpha", "x", src="outbox:a")
        self.assertEqual(rc.mail_message(self.project, "alpha", "x", src="outbox:a")["seq"], 1)
        self.assertEqual(rc.mail_message(self.project, "alpha", "y")["seq"], 2)  # no src: always
        with mock_attr(rc, "MAIL_SRC_SCAN", 10):  # long gone: not looked for
            self.assertEqual(rc.mail_message(self.project, "alpha", "x", src="outbox:a")["seq"],
                             3)

    def test_a_message_longer_than_the_look_back_is_found(self):
        big = "x" * 3000
        rc.mail_message(self.project, "alpha", "small", src="outbox:s")
        rc.mail_message(self.project, "alpha", big, src="outbox:big")
        with mock_attr(rc, "MAIL_SRC_SCAN", 100), mock_attr(rc, "MAIL_TAIL_CHUNK", 64):
            self.assertEqual(rc.mail_message(self.project, "alpha", big, src="outbox:big")["seq"],
                             2)
            self.assertEqual(rc.mail_message(self.project, "alpha", "small",
                                             src="outbox:s")["seq"], 3)  # out of reach
        self.assertEqual(len(rc.read_mail(self.project)), 3)

    def test_a_shared_source_id_with_other_content_is_filed(self):
        rc.mail_message(self.project, "alpha", "one", src="log:abcd")
        self.assertEqual(rc.mail_message(self.project, "bob", "one", src="log:abcd")["seq"], 2)
        self.assertEqual(rc.mail_message(self.project, "alpha", "two", src="log:abcd")["seq"], 3)
        # A retry of each still finds its own copy.
        self.assertEqual(rc.mail_message(self.project, "alpha", "one\n", src="log:abcd")["seq"], 1)
        self.assertEqual(rc.mail_message(self.project, "bob", "one", src="log:abcd")["seq"], 2)
        self.assertEqual(len(rc.read_mail(self.project)), 3)

    def test_relay_files_older_pending_reports_before_the_outbox(self):
        rc.rewrite_log(self.project, [{"id": "p1", "at": "2026-01-01T00:00:00Z", "from": "bob",
                                        "to": "leader", "text": "[from bob] earlier",
                                        "status": "pending"}])
        rc.write_outbox(self.project, "alpha", ["leader"], "later")
        os.makedirs(os.path.join(rc.state_home(), "projects"), exist_ok=True)
        rex = FakeRex({"state": "working"})
        rex.bin = "rex"
        with mock_attr(rc, "Rex", lambda: rex), mock_attr(rc, "World", lambda r: FakeWorld([])), \
                mock_attr(rc, "sync_sessions", lambda *a: False), \
                mock_attr(rc, "project_window", lambda *a: None):
            code, _, err = self.cli("relay", "--once")
        self.assertEqual(code, 0, err)
        self.assertEqual([(m["seq"], m["text"]) for m in rc.read_mail(self.project)],
                         [(1, "earlier"), (2, "later")])

    def test_status_shows_an_agent_without_state(self):
        project = self.project
        project.state["leader"] = {"block_id": "L"}
        project.save_state()
        rows = rc.member_rows(FakeRex(None), project, FakeWorld(["L"]))
        self.assertIs(rows[0]["state_reported"], False)
        rows = rc.member_rows(FakeRex({"state": "idle"}), project, FakeWorld(["L"]))
        self.assertIs(rows[0]["state_reported"], True)
        self.assertIsNone(rows[1]["state_reported"])  # no pane

    def test_status_line_and_status_count_unread(self):
        rc.mail_message(self.project, "alpha", "x")
        rc.mail_message(self.project, "bob", "y")
        snap = {"members": [{"name": "leader", "state": "idle"}]}
        line = "".join(t for t, _ in rc.statusline_variants(self.project, "leader", snap)[0])
        self.assertIn("✉ 2 unread", line)
        rc.take_mail(self.project)
        line = "".join(t for t, _ in rc.statusline_variants(self.project, "leader", snap)[0])
        self.assertIn("✉ 1 unread", line)
        rc.take_mail(self.project)
        line = "".join(t for t, _ in rc.statusline_variants(self.project, "leader", snap)[0])
        self.assertNotIn("✉", line)

    def test_log_shows_the_mail_number(self):
        rc.mail_message(self.project, "alpha", "x")
        out = self.cli("log")[1]
        self.assertIn("alpha -> leader: x  [mail #1]", out)


class MailNoticeTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project()
        self.project.state["leader"] = {"block_id": "L"}
        self.rex = FakeRex({"state": "idle"})
        self.world = FakeWorld(["L"])
        self.clock = [1700000000.0]
        self.addCleanup(setattr, rc.time, "time", rc.time.time)
        self.addCleanup(setattr, rc.time, "sleep", rc.time.sleep)
        rc.time.time = lambda: self.clock[0]
        rc.time.sleep = lambda s: None

    def state(self, state, at=None):
        self.rex._state = {"state": state, "at": at}

    def notify(self):
        before = len(self.rex.pastes)
        typed = rc.notify_leader(self.rex, self.project, self.world)
        self.assertEqual(typed, len(self.rex.pastes) > before)
        return self.rex.pastes[-1][1] if typed else None

    def mail(self, who="alpha"):
        self.clock[0] += 1
        rc.mail_message(self.project, who, "report")

    def test_nothing_without_mail(self):
        self.assertIsNone(self.notify())

    def test_one_notice_for_an_idle_leader(self):
        self.mail("alpha")
        self.mail("bob")
        self.mail("alpha")
        text = self.notify()
        self.assertEqual(text, "[mail] 3 new from alpha, bob: run `%s mail next`"
                         % self.project.cli())
        self.assertEqual(self.rex.keys[-1], ("L", "enter"))
        self.assertIsNone(self.notify())  # not again while nothing changed

    # The bottom of a Claude Code screen as Rex's `format vt` gives it, the
    # cursor last (row;col), as captured from a real one.
    RULE = "\x1b[38;2;136;136;136m" + "\u2500" * 40 + "\x1b[0m"

    def screen(self, line, col, more=()):
        rows = ["\x1b[1m\u273b\x1b[0m Worked for 3s", "", self.RULE, line] + list(more) + \
            [self.RULE, "  \x1b[2mrex-crew \u00b7 leader\x1b[0m"]
        row = 4 + len(more) if more and col < 0 else 4
        return "\r\n".join(rows) + "\x1b[%d;%dH" % (row, abs(col))

    def test_reads_the_leaders_input_line(self):
        empty = "\u276f\u00a0"
        cases = [
            (self.screen(empty, 3), "empty"),
            (self.screen("\u276f\u00a0hello", 8), "text"),
            (self.screen("\u276f\u00a0hello", 3), "text"),  # caret back at the start
            # a suggested prompt is dim: not the user's
            (self.screen("\u276f\u00a0\x1b[2mTry \"fix lint errors\"\x1b[0m", 3), "empty"),
            (self.screen("\u276f\u00a0line one", -9, ["line two"]), "text"),  # caret on line 2
            ("no cursor here", None), (None, None), ("", None),
            # a dialog (dashed lines, no input box around the cursor)
            ("Do you want to proceed?\r\n \u276f 1. Yes\r\n  2. No\r\n" + "\u254c" * 30
             + "\x1b[2;2H", None),
            # a long input scrolled inside the box: the marker is off screen
            (self.screen("more of a long message", 23).replace(
                self.RULE, "\u2500" * 10 + " \u2191 4 more " + "\u2500" * 10, 1), "text"),
            # the session's name in the top rule (`claude -n proj/leader`)
            (self.screen("\u276f\u00a0", 3).replace(
                self.RULE, "\u2500" * 30 + " demo/leader \u2500", 1), "empty"),
            (self.screen("\u276f\u00a0hi", 5).replace(
                self.RULE, "\u2500" * 30 + " demo/leader \u2500", 1), "text"),
            (self.screen("! git status", 13), "text"),     # shell mode
            (self.screen("# remember this", 16), "text"),  # memory mode
            # colours aren't dim: 38;5;2 and 38;2;r;g;b and the colon form
            (self.screen("\u276f\u00a0\x1b[38;5;2mgreen words\x1b[0m", 3), "text"),
            (self.screen("\u276f\u00a0\x1b[38;2;2;2;2mrgb words\x1b[0m", 3), "text"),
            (self.screen("\u276f\u00a0\x1b[38:2::2:2:2mcolon words\x1b[0m", 3), "text"),
            # a dim suggestion with a colour too
            (self.screen("\u276f\u00a0\x1b[2;38;5;245mTry \"x\"\x1b[0m", 3), "empty"),
            (self.screen("\u276f\u00a0\x1b[38;2;153;153;153;2mTry \"x\"\x1b[0m", 3), "empty"),
        ]
        for vt, want in cases:
            self.assertEqual(rc.prompt_input(vt, "\u276f"), want, repr(vt))

    def test_no_notice_while_the_user_types_to_the_leader(self):
        self.mail()
        self.rex.screen = self.screen("\u276f\u00a0please also che", 18)
        self.assertIsNone(self.notify())
        self.assertNotIn("notice", rc.mail_state(self.project))  # nothing recorded
        self.rex.screen = self.screen("\u276f\u00a0", 3)  # sent: the line is empty
        self.assertTrue(self.notify().startswith("[mail] 1 new"))
        # A screen it can't read (Rex didn't answer, a dialog) doesn't hold it back.
        self.mail()
        self.clock[0] += 3600
        self.rex.screen = None
        self.assertIsNotNone(self.notify())

    def test_agents_without_an_input_marker_arent_read(self):
        self.project.config["leader"] = {"agent": "codex"}
        self.mail()
        self.rex.screen = self.screen("\u276f\u00a0typing", 9)
        self.assertIsNotNone(self.notify())

    def test_never_into_a_busy_blocked_or_failed_leader(self):
        self.mail()
        for st in ("working", "blocked", "error"):
            self.state(st)
            self.assertIsNone(self.notify())
        self.state("done")
        self.assertIsNotNone(self.notify())

    def test_a_leader_that_reports_no_state(self):
        self.project.config["agents"] = {"mine": {"start": ["mine"], "prompt": "positional",
                                                  "session": "none"}}
        self.project.config["leader"] = {"agent": "mine"}
        self.mail()
        self.rex._state = None  # a custom agent: same rules, no state needed
        self.assertIsNotNone(self.notify())
        self.mail()
        self.assertIsNone(self.notify())  # one per batch still
        self.clock[0] += 120
        self.assertTrue(self.notify().startswith("[mail] 2 new"))  # repeated after a while

    def test_an_agent_that_always_reports_isnt_ready_without_state(self):
        self.project.config["leader"] = {"agent": "codex"}  # status_required
        self.mail()
        self.rex._state = None
        self.assertIsNone(self.notify())
        self.state("idle")
        self.assertIsNotNone(self.notify())

    def test_claude_and_opencode_without_state_arent_ready(self):
        # Both report their state whenever they run: none means a startup
        # question or a crash, not an agent that never reports.
        for agent in ("claude", "opencode"):
            self.project.config["leader"] = {"agent": agent}
            self.mail()
            self.rex._state = None
            self.assertIsNone(self.notify(), agent)
        self.project.config["agents"] = {"claude": {"submit_delay": 0.1}}  # an override keeps it
        self.project.config["leader"] = {"agent": "claude"}
        self.assertIsNone(self.notify())
        self.state("idle")
        self.assertIsNotNone(self.notify())

    def test_a_failing_flush_after_filing_is_only_a_warning(self):
        rex = self.rex

        def broken(*a):
            raise rc.CrewError("rex went away")

        with mock_attr(rc, "Rex", lambda: rex), mock_attr(rc, "World", lambda r: self.world), \
                mock_attr(rc, "ensure_relay", lambda *a: False), \
                mock_attr(rc, "flush_pending", broken):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                results = rc.send_message(self.project, "alpha", ["leader"], "done")
            self.assertEqual(results, [("leader", "mailed", "#1")])
            self.assertIn("older pending messages weren't retried (rex went away)",
                          err.getvalue())
            self.assertEqual(len(rc.read_mail(self.project)), 1)
            # Without a message filed, the failure is the send's.
            with self.assertRaises(rc.CrewError):
                rc.send_message(self.project, "leader", ["alpha"], "go")

    def notices_over(self, seconds, step=10):
        count = 0
        for _ in range(seconds // step):
            self.clock[0] += step
            count += self.notify() is not None
        return count

    def test_a_notice_seen_but_not_acted_on_is_repeated_with_backoff(self):
        self.mail()
        self.assertIsNotNone(self.notify())
        self.state("working")
        self.notify()  # the leader took it...
        self.state("idle")  # ...and let it be
        self.clock[0] += 110
        self.assertIsNone(self.notify())
        self.clock[0] += 10  # 2 minutes
        self.assertIsNotNone(self.notify())
        self.assertEqual(rc.mail_state(self.project)["notice"]["repeats"], 1)
        self.clock[0] += 290
        self.assertIsNone(self.notify())
        self.clock[0] += 10  # 5 more minutes
        self.assertIsNotNone(self.notify())
        self.clock[0] += 590
        self.assertIsNone(self.notify())
        self.clock[0] += 10  # 10 more
        self.assertIsNotNone(self.notify())
        self.assertEqual(self.notices_over(3600), 6)  # then every 10 minutes: no storm

    def test_a_swallowed_notice_is_repeated_too(self):
        self.mail()
        self.assertIsNotNone(self.notify())  # the state never changes after it
        # Repeats at 2, 7, 17, 27, 37, 47 and 57 minutes.
        self.assertEqual(self.notices_over(3600), 7)

    def test_reading_resets_the_backoff(self):
        self.mail()
        self.mail()
        self.notify()
        self.clock[0] += 120
        self.assertIsNotNone(self.notify())  # a repeat
        rc.take_mail(self.project)
        self.assertIsNotNone(self.notify())  # it read one: at once
        self.assertEqual(rc.mail_state(self.project)["notice"]["repeats"], 0)
        self.clock[0] += 119
        self.assertIsNone(self.notify())
        self.clock[0] += 1
        self.assertIsNotNone(self.notify())

    def test_not_while_the_count_only_grows(self):
        self.mail()
        self.assertIsNotNone(self.notify())
        self.mail()  # arrives before the leader's turn started: same batch
        self.assertIsNone(self.notify())
        self.state("working")  # the leader takes the notice...
        self.mail()
        self.assertIsNone(self.notify())  # ...and is busy
        self.state("idle")  # its turn ended without reading anything
        text = self.notify()  # new mail since a notice it has seen
        self.assertTrue(text.startswith("[mail] 3 new"), text)

    def test_again_after_the_leader_read_something(self):
        self.mail()
        self.mail()
        self.assertIsNotNone(self.notify())
        rc.take_mail(self.project)  # it read one and ended its turn
        self.assertTrue(self.notify().startswith("[mail] 1 new"))
        self.assertIsNone(self.notify())

    def test_seen_and_no_new_mail_means_no_repeat(self):
        self.mail()
        self.assertIsNotNone(self.notify())
        self.state("working")
        self.assertIsNone(self.notify())
        self.state("idle")
        self.assertIsNone(self.notify())  # it chose not to read it; the count shows it

    def test_seen_from_the_state_record_time(self):
        self.mail()
        self.assertIsNotNone(self.notify())
        self.mail()
        later = datetime.datetime.fromtimestamp(self.clock[0] + 5, datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.123456789Z")
        self.state("idle", at=later)  # a turn came and went between two looks
        self.assertIsNotNone(self.notify())

    def test_unread_mail_from_before_is_not_seen_by_old_record_time(self):
        self.mail()
        self.assertIsNotNone(self.notify())
        self.mail()
        self.state("idle", at="2020-01-01T00:00:00Z")
        self.assertIsNone(self.notify())

    def test_not_into_a_dead_pane_or_a_shell(self):
        self.mail()
        self.assertIsNone(rc.notify_leader(self.rex, self.project, FakeWorld([])) or None)
        world = FakeWorld(["L"])
        world.proc = lambda b: {"foreground": {"argv0": "zsh", "name": "zsh"}}
        self.assertFalse(rc.notify_leader(self.rex, self.project, world))
        self.assertEqual(self.rex.pastes, [])

    def test_iso_time(self):
        self.assertEqual(rc.iso_time("1970-01-01T00:00:10Z"), 10.0)
        self.assertAlmostEqual(rc.iso_time("1970-01-01T00:00:10.5Z"), 10.5)
        self.assertEqual(rc.iso_time("1970-01-01T01:00:10+01:00"), 10.0)
        self.assertIsNone(rc.iso_time("yesterday"))

    def test_a_failing_notice_is_only_a_warning(self):
        rex = self.rex

        def broken(*a):
            raise OSError("disk full")

        with mock_attr(rc, "Rex", lambda: rex), mock_attr(rc, "World", lambda r: self.world), \
                mock_attr(rc, "ensure_relay", lambda *a: False), \
                mock_attr(rc, "notify_leader", broken):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                results = rc.send_message(self.project, "alpha", ["leader"], "done")
        self.assertEqual(results, [("leader", "mailed", "#1")])
        self.assertIn("warning: the leader wasn't told about its mail yet (disk full)",
                      err.getvalue())

    def test_report_files_it_and_tells_an_idle_leader(self):
        self.project.state["crew"]["alpha"] = {"block_id": "A"}
        self.project.save_state()
        rex = self.rex
        with mock_attr(rc, "Rex", lambda: rex), mock_attr(rc, "World", lambda r: self.world), \
                mock_attr(rc, "ensure_relay", lambda *a: False):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = rc.main(["-p", self.project.root, "report", "--from", "alpha", "done"])
        self.assertEqual(code, 0)
        self.assertIn("delivered to leader (mailbox #1", out.getvalue())
        self.assertEqual(rc.read_mail(self.project)[0]["text"], "done")
        self.assertEqual(rex.pastes, [("L", "[mail] 1 new from alpha: run `%s mail next`"
                                       % self.project.cli())])
        self.assertNotIn("[from alpha]", "".join(t for _, t in rex.pastes))


class LeaderBriefMailTest(TempHomeCase):
    def test_brief_says_how_to_read_mail(self):
        project = self.make_project()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc.main(["-p", project.root, "brief", "leader"])
        text = out.getvalue()
        self.assertIn("mail next", text)
        self.assertIn("one message at a time", text)
        self.assertNotIn("report back by typing into your prompt", text)


class ServerIsLocalTest(unittest.TestCase):
    """reload_rex and lua_staleness only act on this machine's Rex."""

    def check(self, server, ids, instance=None):
        calls = []

        def run_rex(b, argv, t, env=None):
            env = os.environ if env is None else env
            calls.append(env.get("REX_SERVER"))
            if "REX_SERVER" not in env:  # this machine's own server: never started by asking
                self.assertIn("--autostart=false", argv)
            hid = ids.get(env.get("REX_SERVER"))
            return (0, json.dumps({"host_id": hid}), "") if hid else (1, "", "connection refused")

        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        if server is not None:
            env["REX_SERVER"] = server
        if instance:
            env["REX_CREW_SERVER_INSTANCE"] = instance
        with mock_env(env), mock_attr(rc, "run_rex", run_rex):
            try:
                rc.check_server_is_local("rex", timeout=1)
                return None, calls
            except rc.CrewError as e:
                return str(e), calls

    def test_unix_socket_unset_and_pinned_need_no_lookup(self):
        for server in ("unix:///tmp/rex.sock", "/tmp/rex.sock", None, ""):
            self.assertEqual(self.check(server, {}), (None, []))
        self.assertEqual(self.check("tcp://far:1", {}, instance="i-1"), (None, []))

    def test_loopback_addresses_are_this_machine(self):
        # host_id is per server: a second server here answers with its own.
        for server in ("http://127.0.0.1:7000", "tcp://127.8.9.10:1", "http://[::1]:7000",
                       "http://localhost:7000", "localhost:7000", "127.0.0.1:7000",
                       "http://LOCALHOST"):
            self.assertEqual(self.check(server, {server: "h-other", None: "h-me"}), (None, []),
                             server)
        for server in ("http://128.0.0.1:7000", "http://10.0.0.5:7000", "http://pro.ts.net:7000",
                       "http://localhost.evil.com:1", "http://[::2]:7000", "http://["):
            err, calls = self.check(server, {server: "h-other", None: "h-me"})
            self.assertIsNotNone(err, server)
            self.assertTrue(calls, server)

    def test_same_host_id_is_this_machine(self):
        err, calls = self.check("tcp://me.ts.net:7000", {"tcp://me.ts.net:7000": "h-me",
                                                         None: "h-me"})
        self.assertIsNone(err)
        self.assertEqual(calls, ["tcp://me.ts.net:7000", None])  # then without REX_SERVER

    def test_another_host_or_no_answer_is_skipped(self):
        err, _ = self.check("tcp://pro:7000", {"tcp://pro:7000": "h-pro", None: "h-me"})
        self.assertIn("answers as host h-pro, not this machine (h-me)", err)
        err, _ = self.check("tcp://pro:7000", {None: "h-me"})
        self.assertIn("no answer from it", err)
        err, _ = self.check("tcp://pro:7000", {"tcp://pro:7000": "h-pro"})
        self.assertIn("no answer from this machine's own server", err)

    def test_reload_and_staleness_skip_another_machine(self):
        def refuse(b, timeout=None):
            raise rc.CrewError("REX_SERVER=tcp://pro:7000 answers as host h-pro")

        ran = []
        env = {k: v for k, v in os.environ.items() if k != "REX_CREW_SERVER_INSTANCE"}
        with mock_env(env), mock_attr(rc, "check_server_is_local", refuse), \
                mock_attr(rc, "run_rex", lambda *a, **k: ran.append(a) or (0, "{}", "")):
            out = rc.reload_rex("rex", ROOT)
            st = rc.lua_staleness("rex", ROOT)
        self.assertEqual(ran, [])  # nothing reloaded, nothing listed
        self.assertFalse(out["ok"])
        self.assertIn("answers as host h-pro", out["error"])
        self.assertIsNone(st["stale"])
        self.assertIn("answers as host h-pro", st["why"])


class FakeRexCli(object):
    """Stands in for rc.Rex in install-rex: records commands, runs nothing.

    `config check` fails for what fail_checks names: "init" (init.lua, always),
    "init-new" (init.lua once it has rex-crew lines) and "probe" (the temporary
    file that loads the module on its own).
    """

    bin = "/Applications/Rex.app/Contents/MacOS/rex"

    def __init__(self, init_path, fail_checks=()):
        self.init_path = init_path
        self.fail_checks = set(fail_checks)
        self.calls = []
        self.probes = []

    def run(self, args, input_text=None, check=True):
        self.calls.append(list(args))
        code = 0
        if args[:2] == ["config", "check"]:
            path = args[2]
            if path == self.init_path:
                with open(path) as f:
                    ours = rc.LUA_MARKER in f.read()
                failing = "init" in self.fail_checks or ("init-new" in self.fail_checks and ours)
                code = 1 if failing else 0
            else:
                with open(path) as f:
                    self.probes.append(f.read())
                code = 1 if "probe" in self.fail_checks else 0
        return types.SimpleNamespace(returncode=code, stdout="", stderr="")

    def reloads(self):
        return [c for c in self.calls if c[:2] == ["config", "reload"]]


OLD_MODULE = (
    "-- rex-crew integration for Rex.\n"
    "--\n"
    "-- `rex-crew install-rex` copies this file to Rex's config directory as\n"
    "-- rex_crew.lua, fills in the paths below, and loads it from init.lua.\n"
    "local PYTHON = \"/usr/bin/python3\"\n"
    "local CLI = \"/old/rex-crew/bin/rex-crew\"\n"
)
USER_INIT = '-- my keys\nrex.bind("cmd+d", "pane.split", { direction = "right" })\n'
LOADER_LINES = len(rc.rex_loader_lines("/x/rex", "python3", "rex"))


class InstallRexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rex-crew-config-")
        self.conf = os.path.join(self.tmp, "rex")
        self.init = os.path.join(self.conf, "init.lua")
        self._saved = {k: os.environ.get(k) for k in ("REX_CONFIG", "XDG_CONFIG_HOME")}
        os.environ["REX_CONFIG"] = self.init
        self._saved_rex = rc.Rex
        self.fake = FakeRexCli(self.init)
        rc.Rex = lambda: self.fake

    def tearDown(self):
        rc.Rex = self._saved_rex
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def install(self, uninstall=False, no_reload=False, skip_without_rex=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc.cmd_install_rex(argparse.Namespace(uninstall=uninstall, no_reload=no_reload,
                                                  skip_without_rex=skip_without_rex))
        return out.getvalue()

    def managed(self, text):
        return [ln for ln in text.splitlines() if rc.LUA_MARKER in ln]

    def test_reinstall_keeps_the_users_setup_options(self):
        self.write(self.init, USER_INIT)
        self.install()
        text = self.read(self.init)
        ours = 'rex_bin = %s' % rc.lua_quote(self.fake.bin)
        self.assertIn(ours + " }", text)
        # The user adds options to the managed setup{} line by hand.
        text = text.replace(ours + " }", ours + ', key = "ctrl+alt+p", hosts = false, x = 3 }')
        self.write(self.init, text)
        self.install()
        again = self.read(self.init)
        self.assertIn(ours + ', key = "ctrl+alt+p", hosts = false, x = 3 }', again)
        self.assertEqual(again.count('key = "ctrl+alt+p"'), 1)
        self.install()  # stable
        self.assertEqual(self.read(self.init), again)

    def test_user_setup_options(self):
        line = ('  local ok, err = pcall(function() require("rex_crew").setup{ python = "/p", '
                'rex_bin = "/r \\"q\\"", key = "a, b", hosts = false } end) ' + rc.LUA_MARKER)
        self.assertEqual(rc.user_setup_options("x\n" + line + "\n"),
                         ['key = "a, b"', "hosts = false"])
        self.assertEqual(rc.user_setup_options("no managed lines"), [])
        odd = line.replace("hosts = false", "hosts = { 1 }")
        self.assertEqual(rc.user_setup_options(odd), ['key = "a, b"', "hosts = { 1 }"])

    def setup_line(self, body):
        return ('  local ok, err = pcall(function() require("rex_crew").setup{ %s } end) %s'
                % (body, rc.LUA_MARKER))

    def options(self, body):
        said = []
        found = rc.user_setup_options(self.setup_line(body), warn=said.append)
        return found, said

    def test_setup_options_keep_everything_readable(self):
        found, said = self.options(
            "python = '/p', key = 'alt+cmd+o'; hosts = {\"pro\", 'air', n = 2}, "
            "timeout = 1.5, n = -3, e = 1e3, h = 0x1F, off = false, x = nil, ")
        self.assertEqual(found, ["key = 'alt+cmd+o'", "hosts = {\"pro\", 'air', n = 2}",
                                 "timeout = 1.5", "n = -3", "e = 1e3", "h = 0x1F",
                                 "off = false", "x = nil"])
        self.assertEqual(said, [])

    def test_setup_options_drop_and_name_what_they_cant_keep(self):
        found, said = self.options(
            "a = 1.2.3, key = 'k', b = ., c = os.getenv(\"X\"), d = {f()}, 5, "
            "e == 1, hosts = { 'x' }")
        self.assertEqual(found, ["key = 'k'", "hosts = { 'x' }"])
        self.assertEqual(len(said), 6, said)
        for piece in ("a = 1.2.3", "b = .", 'c = os.getenv(\"X\")', "d = {f()}", "'5'",
                      "e == 1"):
            self.assertTrue(any(piece.strip("'") in w for w in said), (piece, said))

    def test_setup_options_unbalanced(self):
        found, said = self.options("key = 'open, hosts = {1")
        self.assertEqual(found, [])
        self.assertIn("unbalanced", said[0])

    def test_setup_options_warn_on_stderr_by_default(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc.user_setup_options(self.setup_line("x = 1.2.3"))
        self.assertIn("rex-crew: dropped a setup option from init.lua it can't keep: "
                      "'x = 1.2.3'", err.getvalue())

    def test_a_homebrew_python_is_written_down_as_homebrews_bin_python3(self):
        prefix = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-hb-"))
        self.addCleanup(shutil.rmtree, prefix, True)
        versioned = os.path.join(prefix, "opt", "python@3.15", "bin", "python3.15")
        cellar = os.path.join(prefix, "Cellar", "python@3.15", "3.15.3", "Frameworks",
                              "Python.framework", "Versions", "3.15", "bin", "python3.15")
        for path in (versioned, cellar):
            self.assertEqual(rc.homebrew_python_prefix(path), prefix)
            self.assertEqual(rc.lasting_python(path), path)  # no bin/python3: as is
        os.makedirs(os.path.join(prefix, "bin"))
        linked = os.path.join(prefix, "bin", "python3")
        with open(linked, "w") as f:
            f.write("")
        self.assertEqual(rc.lasting_python(versioned), linked)
        self.assertEqual(rc.lasting_python(cellar), linked)
        for other in ("/usr/bin/python3", "/Applications/Xcode.app/Contents/Developer/usr/bin/"
                      "python3", sys.executable):
            if rc.homebrew_python_prefix(other) is None:
                self.assertEqual(rc.lasting_python(other), other)
        self.write(self.init, USER_INIT)
        with mock_attr(rc.sys, "executable", versioned):
            self.install()
        text = self.read(self.init)
        self.assertIn("python = %s" % rc.lua_quote(linked), text)
        self.assertNotIn("python3.15", text)

    def test_config_path_follows_rex(self):
        self.assertEqual(rc.rex_config_path(), self.init)
        del os.environ["REX_CONFIG"]
        os.environ["XDG_CONFIG_HOME"] = self.tmp
        self.assertEqual(rc.rex_config_path(), os.path.join(self.tmp, "rex", "init.lua"))

    def test_install_appends_loader_lines(self):
        self.write(self.init, USER_INIT)
        self.install()
        text = self.read(self.init)
        self.assertTrue(text.startswith(USER_INIT))
        lines = self.managed(text)
        self.assertEqual(text[len(USER_INIT):], "\n".join(lines) + "\n")
        lua_dir = os.path.join(ROOT, "rex")
        self.assertEqual(rc.rex_lua_dir(), os.path.realpath(lua_dir))
        self.assertIn(rc.lua_quote(rc.rex_lua_dir() + "/?.lua;"), text)
        setup = rc.rex_setup_call(rc.sys.executable, self.fake.bin)
        self.assertIn('python = %s' % rc.lua_quote(rc.sys.executable), setup)  # not resolved
        self.assertIn("pcall(function() %s end)" % setup, text)
        self.assertIn("package.path = path", text)  # put back after the require
        self.assertEqual(self.read(self.init + ".rex-crew.bak"), USER_INIT)
        # The module was checked on its own, without the pcall, then init.lua.
        self.assertEqual(len(self.fake.probes), 1)
        self.assertIn(setup, self.fake.probes[0])
        self.assertNotIn("pcall", self.fake.probes[0])
        self.assertIn(["config", "check", self.init], self.fake.calls)
        self.assertEqual(self.fake.reloads(), [["config", "reload", "--autostart=false"]])

    def test_install_creates_the_config(self):
        out = self.install(no_reload=True)
        self.assertEqual(len(self.managed(self.read(self.init))), LOADER_LINES)
        self.assertFalse(os.path.exists(self.init + ".rex-crew.bak"))
        self.assertEqual(self.fake.reloads(), [])
        self.assertIn("now loads", out)

    def test_reinstall_changes_nothing(self):
        self.write(self.init, USER_INIT)
        self.install()
        first = self.read(self.init)
        os.remove(self.init + ".rex-crew.bak")
        out = self.install()
        self.assertEqual(self.read(self.init), first)
        self.assertFalse(os.path.exists(self.init + ".rex-crew.bak"))
        self.assertEqual(len(self.fake.reloads()), 1)  # only the first install reloaded
        self.assertIn("already loads", out)

    def test_migrates_the_old_install(self):
        old_line = 'pcall(require, "rex_crew") -- rex-crew: managed line\n'
        self.write(self.init, USER_INIT + old_line)
        old_module = os.path.join(self.conf, "rex_crew.lua")
        self.write(old_module, OLD_MODULE)
        self.install()
        text = self.read(self.init)
        self.assertFalse(os.path.exists(old_module))
        self.assertNotIn(old_line, text)
        self.assertTrue(text.startswith(USER_INIT))
        self.assertEqual(len(self.managed(text)), LOADER_LINES)
        self.assertEqual(self.read(self.init + ".rex-crew.bak"), USER_INIT + old_line)

    def test_keeps_a_rex_crew_lua_that_is_not_ours(self):
        mine = os.path.join(self.conf, "rex_crew.lua")
        self.write(mine, "-- my own notes about rex-crew\n")
        self.install()
        self.assertEqual(self.read(mine), "-- my own notes about rex-crew\n")

    def test_uninstall_leaves_init_as_it_was(self):
        self.write(self.init, USER_INIT)
        self.install()
        self.install(uninstall=True)
        self.assertEqual(self.read(self.init), USER_INIT)
        out = self.install(uninstall=True)
        self.assertEqual(self.read(self.init), USER_INIT)
        self.assertIn("has no rex-crew lines", out)

    def test_backup_keeps_the_first_version(self):
        self.write(self.init, USER_INIT)
        self.install()
        self.install(uninstall=True)
        self.write(self.init, USER_INIT + "-- edited later\n")
        self.install()
        self.assertEqual(self.read(self.init + ".rex-crew.bak"), USER_INIT)

    def test_moved_checkout(self):
        gone = os.path.join(self.tmp, "gone", "rex")
        stale = USER_INIT + "\n".join(rc.rex_loader_lines(gone, None, "rex")) + "\n"
        self.write(self.init, stale)
        problem = rc.rex_loader_problem(self.init)
        self.assertIn(os.path.join(gone, "rex_crew.lua"), problem)
        self.assertIn("is gone", problem)
        out = self.install()
        self.assertIn("checkout that is gone", out)
        self.assertIsNone(rc.rex_loader_problem(self.init))
        self.assertNotIn(gone, self.read(self.init))

    def test_loader_problem(self):
        self.assertIsNone(rc.rex_loader_problem(self.init))  # no init.lua
        self.write(self.init, USER_INIT)
        self.assertIsNone(rc.rex_loader_problem(self.init))  # no rex-crew lines
        old_line = 'pcall(require, "rex_crew") -- rex-crew: managed line\n'
        self.write(self.init, USER_INIT + old_line)
        self.assertIn("is gone", rc.rex_loader_problem(self.init))
        self.write(os.path.join(self.conf, "rex_crew.lua"), OLD_MODULE)
        self.assertIsNone(rc.rex_loader_problem(self.init))
        self.install()
        self.assertIsNone(rc.rex_loader_problem(self.init))

    def test_uninstall_removes_the_old_install(self):
        self.write(self.init, USER_INIT + 'pcall(require, "rex_crew") -- rex-crew: managed line\n')
        old_module = os.path.join(self.conf, "rex_crew.lua")
        self.write(old_module, OLD_MODULE)
        self.install(uninstall=True)
        self.assertEqual(self.read(self.init), USER_INIT)
        self.assertFalse(os.path.exists(old_module))

    def test_uninstall_works_without_rex(self):
        self.write(self.init, USER_INIT)
        self.install()

        def no_rex():
            raise rc.CrewError("the rex command was not found")
        rc.Rex = no_rex
        self.install(uninstall=True)
        self.assertEqual(self.read(self.init), USER_INIT)

    def test_without_rex(self):
        self.write(self.init, USER_INIT)

        def no_rex():
            raise rc.CrewError("the rex command was not found")
        rc.Rex = no_rex
        with self.assertRaises(rc.CrewError):
            self.install()
        self.assertIn("skipped", self.install(skip_without_rex=True))
        self.assertEqual(self.read(self.init), USER_INIT)

    def test_existing_errors_change_nothing(self):
        self.write(self.init, USER_INIT)
        self.fake.fail_checks.add("init")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(rc.CrewError) as cm:
                self.install()
        self.assertIn("already reports errors", str(cm.exception))
        self.assertEqual(self.read(self.init), USER_INIT)
        self.assertFalse(os.path.exists(self.init + ".rex-crew.bak"))
        self.assertEqual(self.fake.probes, [])

    def test_failed_check_puts_init_back(self):
        self.write(self.init, USER_INIT)
        self.fake.fail_checks.add("init-new")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(rc.CrewError) as cm:
                self.install()
        self.assertIn("put back", str(cm.exception))
        self.assertEqual(self.read(self.init), USER_INIT)
        self.assertEqual(self.fake.reloads(), [])

    def test_failed_check_of_a_new_config_removes_it(self):
        self.fake.fail_checks.add("init-new")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(rc.CrewError):
                self.install()
        self.assertFalse(os.path.exists(self.init))

    def test_broken_module_changes_nothing(self):
        self.write(self.init, USER_INIT)
        self.fake.fail_checks.add("probe")
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(rc.CrewError):
                self.install()
        self.assertEqual(self.read(self.init), USER_INIT)
        self.assertFalse(os.path.exists(self.init + ".rex-crew.bak"))
        # Only the check of the file as it was, before the module's.
        self.assertEqual(self.fake.calls.count(["config", "check", self.init]), 1)

    def test_find_rex_never_starts_the_app(self):
        saved = (os.environ.get("REX_BIN"), os.environ.get("PATH"), rc.os.access)
        seen = []

        def access(path, mode):
            seen.append(path)
            return False
        try:
            os.environ.pop("REX_BIN", None)
            os.environ["PATH"] = ""
            rc.os.access = access
            with self.assertRaises(rc.CrewError):
                rc.find_rex()
        finally:
            rc.os.access = saved[2]
            for key, value in (("REX_BIN", saved[0]), ("PATH", saved[1])):
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertIn("/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex",
                      seen)
        for path in seen:
            self.assertFalse(path.lower().endswith("rex.app/contents/macos/rex"), path)

    def test_lua_quote(self):
        self.assertEqual(rc.lua_quote('a "b" \\c\nd'), '"a \\"b\\" \\\\c\\nd"')


class VersionTest(unittest.TestCase):
    def manifest(self):
        with open(os.path.join(ROOT, "rex-plugin.toml")) as f:
            return f.read()

    def toml_string(self, text, key):
        m = re.search(r'^%s\s*=\s*"([^"]*)"\s*$' % re.escape(key), text, re.M)
        self.assertIsNotNone(m, "rex-plugin.toml has no %s" % key)
        return m.group(1)

    def test_versions_match(self):
        for rel in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
            with open(os.path.join(ROOT, rel)) as f:
                self.assertEqual(json.load(f)["version"], rc.VERSION, rel)
        self.assertEqual(self.toml_string(self.manifest(), "version"), rc.VERSION)

    def test_rexd_manifest(self):
        text = self.manifest()
        self.assertRegex(self.toml_string(text, "id"), r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
        config = self.toml_string(text, "config")
        self.assertTrue(os.path.isfile(os.path.join(ROOT, config)), config)
        with open(os.path.join(ROOT, config)) as f:
            self.assertIn("/rex/rex_crew.lua", f.read())


# ---------------------------------------------------------------------------
# Other hosts


def lua_table_json(rows):
    """crew_projects' answer as `rex do --json` prints it."""
    return {"host_id": "host-remote", "projects": json.dumps(rows)}


class HostShortTest(unittest.TestCase):
    def test_names(self):
        cases = {
            "ashons-macbook-pro-rex.tailaec86.ts.net": "ashons-macbook-pro-rex",
            "devbox": "devbox",
            "ssh://alice@devbox.lan:2222": "devbox",
            "https://studio.example.com": "studio",
            "10.0.0.5": "10.0.0.5",
            "10.0.0.5:7297": "10.0.0.5",
            "[fe80::1]:7297": "[fe80::1]",
            "unix:///tmp/rex/other.sock": "other.sock",
        }
        for label, want in cases.items():
            self.assertEqual(rc.host_short(label), want, label)


class LabelRowTest(unittest.TestCase):
    def test_local_and_remote(self):
        row = {"name": "rex-crew", "root": "/r", "config": True, "crew": []}
        local = rc.label_row(row)
        self.assertIsNone(local["host"])
        self.assertEqual(local["host_name"], "local")
        self.assertEqual(local["label"], "rex-crew \u00b7 local")
        remote = rc.label_row(row, "macbook-pro.tail.ts.net")
        self.assertEqual(remote["host"], "macbook-pro.tail.ts.net")
        self.assertEqual(remote["label"], "rex-crew \u00b7 macbook-pro")
        self.assertNotIn("host", row)  # the input row is left alone
        self.assertIsNone(rc.label_row(row, "local")["host"])


class ParseRemoteProjectsTest(unittest.TestCase):
    def test_json_text(self):
        host_id, rows = rc.parse_remote_projects(lua_table_json([{"name": "a"}, {"x": 1}]))
        self.assertEqual(host_id, "host-remote")
        self.assertEqual(rows, [{"name": "a"}])

    def test_empty_shapes(self):
        for projects in ("", "[]", [], {}):
            self.assertEqual(rc.parse_remote_projects({"projects": projects})[1], [])

    def test_bad_answers(self):
        for answer in (None, "x", {"projects": "not json"}, {"projects": 3}):
            with self.assertRaises(rc.CrewError):
                rc.parse_remote_projects(answer)


class HostActionTest(unittest.TestCase):
    def run_with(self, answer):
        calls = []

        def fake(rex_bin, argv, timeout):
            calls.append((argv, timeout))
            return answer

        with mock_attr(rc, "run_rex", fake):
            try:
                return rc.host_action("rex", "devbox", "crew_projects", {"a": 1}, timeout=2), calls
            except rc.CrewError as e:
                return e, calls

    def test_argv_and_result(self):
        result, calls = self.run_with((0, '{"ok": 1}', ""))
        self.assertEqual(result, {"ok": 1})
        argv, timeout = calls[0]
        self.assertEqual(argv[:4], ["-S", "devbox", "--timeout", "2s"])
        self.assertIn("crew_projects", argv)
        self.assertEqual(argv[argv.index("--origin") + 1], "api")
        self.assertEqual(json.loads(argv[argv.index("--args") + 1]), {"a": 1})
        self.assertGreater(timeout, 2)  # rex gets to say why before we kill it

    def test_no_rex_crew_there(self):
        err, _ = self.run_with((1, "", 'Error: no action named "crew_projects". Run "rex '
                                'actions" to list them.'))
        self.assertIsInstance(err, rc.CrewError)
        self.assertIn("no crew_projects action there", str(err))

    def test_unreachable_and_timeout(self):
        err, _ = self.run_with((4, "", "Error: connecting to Rex server: probing\nmore"))
        self.assertEqual(str(err), "devbox: connecting to Rex server: probing")
        err, _ = self.run_with((None, "", "no answer within 4s"))
        self.assertEqual(str(err), "devbox: no answer within 4s")

    def test_not_json(self):
        err, _ = self.run_with((0, "hello", ""))
        self.assertIsInstance(err, rc.CrewError)


class RunRexTest(unittest.TestCase):
    def test_timeout_and_missing_binary(self):
        code, out, err = rc.run_rex(sys.executable, ["-c", "import time; time.sleep(5)"], 0.2)
        self.assertIsNone(code)
        self.assertIn("no answer", err)
        code, _, err = rc.run_rex("/nonexistent/rex", ["x"], 1)
        self.assertIsNone(code)
        self.assertTrue(err)

    def test_exit_status(self):
        code, out, err = rc.run_rex(sys.executable, ["-c", "print('hi')"], 5)
        self.assertEqual((code, out, err), (0, "hi\n", ""))
        code, _, err = rc.run_rex(sys.executable, ["-c", "import sys; sys.exit('bad')"], 5)
        self.assertEqual((code, err), (1, "bad"))


class RexHostsTest(unittest.TestCase):
    def setUp(self):
        # These read `rex hosts` itself, so REX_CREW_HOSTS must be unset.
        env = {k: v for k, v in os.environ.items() if k != "REX_CREW_HOSTS"}
        cm = mock_env(env)
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def test_labels(self):
        out = json.dumps({"hosts": [{"label": "a"}, {"label": "b"}, {"label": "a"}, {}, "x"]})
        with mock_attr(rc, "run_rex", lambda *a: (0, out, "")):
            self.assertEqual(REAL_REX_HOSTS("rex"), ["a", "b"])
        # What Rex 1.0.1 prints.
        out = json.dumps({"home": {"label": "", "this_machine": True}, "hosts": [
            {"host": {"label": "pro.ts.net", "endpoints": ["https://pro.ts.net"]},
             "from": "home", "held": False}], "warnings": []})
        with mock_attr(rc, "run_rex", lambda *a: (0, out, "")):
            self.assertEqual(REAL_REX_HOSTS("rex"), ["pro.ts.net"])
        with mock_attr(rc, "run_rex", lambda *a: (1, "", "boom")):
            self.assertEqual(REAL_REX_HOSTS("rex"), [])
        with mock_attr(rc, "run_rex", lambda *a: (0, "nope", "")):
            self.assertEqual(REAL_REX_HOSTS("rex"), [])

    def test_override(self):
        with mock_attr(rc, "run_rex", lambda *a: self.fail("ran rex hosts")):
            with mock_env(dict(os.environ, REX_CREW_HOSTS="unix:///t/r.sock, pro.ts.net air")):
                self.assertEqual(REAL_REX_HOSTS("rex"), ["unix:///t/r.sock", "pro.ts.net", "air"])
            with mock_env(dict(os.environ, REX_CREW_HOSTS="")):
                self.assertEqual(REAL_REX_HOSTS("rex"), [])  # no other hosts


class AllHostRowsTest(TempHomeCase):
    def setUp(self):
        super().setUp()
        project = self.make_project()
        project.save_state()
        rc.register(project.name, project.root)

    def rows(self, fetch, hosts, me="host-local", timeout=1.0):
        with mock_attr(rc, "local_host_id", lambda *a: me):
            return rc.all_host_rows("rex", hosts=hosts, timeout=timeout, fetch=fetch)

    def test_local_first_then_hosts_in_order(self):
        answers = {
            "b.example": ("host-b", [{"name": "old", "updated_at": "2026-01-01T00:00:00Z"},
                                     {"name": "new", "updated_at": "2026-02-01T00:00:00Z"}]),
            "a.example": ("host-a", [{"name": "solo"}]),
        }
        rows, skipped = self.rows(lambda h: answers[h], ["b.example", "a.example"])
        self.assertEqual([r["label"] for r in rows],
                         ["demo \u00b7 local", "new \u00b7 b", "old \u00b7 b", "solo \u00b7 a"])
        self.assertEqual(skipped, [])

    def test_failures_are_skipped(self):
        def fetch(h):
            if h == "down":
                raise rc.CrewError("down: connection refused")
            if h == "weird":
                raise RuntimeError("bug")
            return ("host-ok", [{"name": "p"}])

        rows, skipped = self.rows(fetch, ["down", "ok", "weird"])
        self.assertEqual([r["label"] for r in rows], ["demo \u00b7 local", "p \u00b7 ok"])
        self.assertEqual([s["host"] for s in skipped], ["down", "weird"])
        self.assertIn("connection refused", skipped[0]["reason"])

    def test_slow_host_is_skipped_quickly(self):
        import threading
        release = threading.Event()
        self.addCleanup(release.set)

        def fetch(h):
            if h == "slow":
                release.wait(30)
            return ("host-" + h, [{"name": h + "-proj"}])

        started = time.monotonic()
        rows, skipped = self.rows(fetch, ["slow", "fast"], timeout=0.2)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual([r["name"] for r in rows], ["demo", "fast-proj"])
        self.assertEqual(skipped[0]["host"], "slow")
        self.assertIn("no answer", skipped[0]["reason"])

    def test_this_machine_under_another_label_is_left_out(self):
        rows, _ = self.rows(lambda h: ("host-local", [{"name": "dup"}]), ["me.ts.net"])
        self.assertEqual([r["name"] for r in rows], ["demo"])

    def test_no_hosts_and_local_label(self):
        rows, skipped = self.rows(lambda h: self.fail("asked " + h), ["local"])
        self.assertEqual(([r["name"] for r in rows], skipped), (["demo"], []))
        with mock_attr(rc, "rex_hosts", lambda *a: []):
            rows, _ = self.rows(lambda h: self.fail("asked"), None)
        self.assertEqual([r["host_name"] for r in rows], ["local"])

    def test_without_local(self):
        with mock_attr(rc, "local_host_id", lambda *a: None):
            rows, _ = rc.all_host_rows("rex", hosts=["h"], include_local=False,
                                       fetch=lambda h: ("x", [{"name": "p"}]))
        self.assertEqual([r["label"] for r in rows], ["p \u00b7 h"])


class OverviewTest(TempHomeCase):
    """`rex-crew overview`: every crew and its state, attention first."""

    # name -> (tab open, {member: state}, unread mail)
    CREWS = {
        "calm": (True, {"leader": "idle", "a": "idle", "b": "idle"}, 0),
        "busy": (True, {"leader": "working", "a": "working", "b": "idle"}, 0),
        "stuck": (True, {"leader": "idle", "a": "blocked", "b": "working"}, 0),
        "shut": (False, {}, 0),
        "mail": (True, {"leader": "idle", "a": "done", "b": "idle"}, 2),
    }

    def setUp(self):
        super().setUp()
        self.projects = {}
        for name, (open_, states, _) in self.CREWS.items():
            cfg = copy_config()
            cfg["project"] = name
            cfg["crew"] = [{"name": "a", "agent": "claude"}, {"name": "b", "agent": "claude"}]
            project = self.make_project(cfg)
            project.save_state()
            rc.register(project.name, project.root)
            self.projects[name] = project
            if open_:
                rows = [{"name": m, "agent": "claude", "pane": "open", "running": True,
                         "state": st, "msg": None, "pending": 0} for m, st in states.items()]
                rc.write_snapshot(project, rows, "window:" + name)
        tabs = {n: {"session_id": "s", "window_id": "window:" + n, "blocks": []}
                for n, (open_, _, _) in self.CREWS.items() if open_}
        mail = {n: m for n, (_, _, m) in self.CREWS.items()}
        for name, value in (("Rex", lambda: object()), ("World", lambda rex: object()),
                            ("open_tab", lambda project, world: tabs.get(project.name)),
                            ("unread_mail_count", lambda project: mail.get(project.name, 0)),
                            ("local_host_id", lambda *a: "host-local")):
            patcher = mock_attr(rc, name, value)
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)

    def test_attention_first_then_working_idle_not_open(self):
        rows = rc.overview_rows()
        self.assertEqual([r["name"] for r in rows], ["mail", "stuck", "busy", "calm", "shut"])
        self.assertEqual([r["group"] for r in rows],
                         ["attention", "attention", "working", "idle", "not open"])
        text = {r["name"]: r["text"] for r in rows}
        self.assertEqual(text["stuck"], "1 working \u00b7 1 blocked")
        self.assertEqual(text["busy"], "1 working \u00b7 1 idle")
        self.assertEqual(text["calm"], "2 idle")
        self.assertEqual(text["mail"], "1 done \u00b7 1 idle \u00b7 \u2709 2")
        self.assertEqual(text["shut"], "not open")
        self.assertTrue(all(r["host"] is None and r["host_name"] == "local" for r in rows))
        self.assertEqual(rows[0]["crew"], ["a", "b"])

    def test_unread_mail_ranks_a_closed_tab_with_attention(self):
        self.CREWS = dict(self.CREWS)
        mail = {"shut": 1, "mail": 2}
        with mock_attr(rc, "unread_mail_count", lambda project: mail.get(project.name, 0)):
            rows = rc.overview_rows()
        self.assertEqual([(r["name"], r["group"]) for r in rows][:3],
                         [("mail", "attention"), ("shut", "attention"), ("stuck", "attention")])
        shut = [r for r in rows if r["name"] == "shut"][0]
        self.assertEqual(shut["text"], "not open \u00b7 \u2709 1")
        # Without mail a closed tab stays last.
        rows = rc.overview_rows()
        self.assertEqual(rows[-1]["name"], "shut")
        # A remote row says the same.
        row = rc.overview_finish({"name": "p", "tab": False, "mail": 3, "counts": {}})
        self.assertEqual((row["group"], row["text"]), ("attention", "not open \u00b7 \u2709 3"))

    def test_a_blocked_leader_needs_attention(self):
        project = self.projects["calm"]
        rc.write_snapshot(project, [{"name": "leader", "agent": "claude", "pane": "open",
                                     "running": True, "state": "blocked", "msg": None,
                                     "pending": 0}], "window:calm")
        row = [r for r in rc.overview_rows() if r["name"] == "calm"][0]
        self.assertEqual((row["group"], row["text"]), ("attention", "leader blocked"))

    def remote(self, name, group_state):
        return {"name": name, "root": "/r/" + name, "kind": "home", "crew": ["x", "y"],
                "tab": True, "counts": {group_state: 1}, "mail": 0, "leader": "idle"}

    def test_hosts_sorted_into_the_same_groups(self):
        answers = {"pro.ts.net": ("host-pro", [self.remote("far", "blocked"),
                                               self.remote("near", "working")])}
        rows = rc.overview_rows("rex", ["pro.ts.net"], fetch=lambda h: answers[h])
        self.assertEqual([(r["name"], r["host_name"]) for r in rows],
                         [("mail", "local"), ("stuck", "local"), ("far", "pro"),
                          ("busy", "local"), ("near", "pro"), ("calm", "local"),
                          ("shut", "local")])
        far = [r for r in rows if r["name"] == "far"][0]
        self.assertEqual(far["host"], "pro.ts.net")
        self.assertFalse(far["stale"])

    def test_slow_hosts_share_the_budget_and_show_their_last_answer(self):
        import threading
        release = threading.Event()
        self.addCleanup(release.set)
        slow = set()

        def fetch(h):
            if h in slow:
                release.wait(30)
                raise rc.CrewError("late")
            return ("host-" + h, [self.remote(h + "-proj", "working")])

        rc.overview_rows("rex", ["a", "b"], fetch=fetch)  # both answer: cached
        slow.update(["a", "b", "c"])
        started = time.monotonic()
        rows = rc.overview_rows("rex", ["a", "b", "c"], budget=0.3, fetch=fetch)
        self.assertLess(time.monotonic() - started, 1.5)  # one budget, not one each
        by = {r["host_name"]: r for r in rows if r["host"]}
        self.assertTrue(by["a"]["stale"])
        self.assertTrue(by["a"]["text"].endswith("(stale)"), by["a"]["text"])
        self.assertIn("no answer within", by["a"]["stale_why"])
        self.assertEqual(by["a"]["name"], "a-proj")
        self.assertEqual((by["c"]["text"], by["c"]["group"]), ("host not answering", "host"))
        self.assertEqual(rows[-1]["host_name"], "c")  # after every crew

    def test_a_down_host_keeps_its_cache_and_a_very_old_cache_is_dropped(self):
        rc.overview_rows("rex", ["a"], fetch=lambda h: ("host-a", [self.remote("p", "idle")]),
                         now=1000.0)

        def down(h):
            raise rc.CrewError("a: connection refused")

        rows = rc.overview_rows("rex", ["a"], fetch=down, now=2000.0)
        row = [r for r in rows if r["host"]][0]
        self.assertEqual((row["name"], row["stale"]), ("p", True))
        self.assertIn("connection refused", row["stale_why"])
        rows = rc.overview_rows("rex", ["a"], fetch=down, now=1000.0 + rc.OVERVIEW_KEEP + 1)
        row = [r for r in rows if r["host"]][0]
        self.assertEqual(row["text"], "host not answering")

    def test_this_machine_under_another_name_is_left_out(self):
        rows = rc.overview_rows("rex", ["me.ts.net", "local"],
                                fetch=lambda h: ("host-local", [self.remote("dup", "idle")]))
        self.assertEqual([r for r in rows if r["host"]], [])

    def test_host_overview_parses_the_actions_answer(self):
        answer = {"host_id": "h1", "overview": json.dumps([self.remote("p", "idle"), {"x": 1}])}
        with mock_attr(rc, "host_action", lambda *a, **k: answer):
            self.assertEqual(rc.host_overview("rex", "pro", 1.0)[1][0]["name"], "p")
            self.assertEqual(len(rc.host_overview("rex", "pro", 1.0)[1]), 1)
        with mock_attr(rc, "host_action", lambda *a, **k: {"overview": {}}):
            self.assertEqual(rc.host_overview("rex", "pro", 1.0), (None, []))
        with mock_attr(rc, "host_action", lambda *a, **k: {"overview": "not json"}):
            with self.assertRaises(rc.CrewError):
                rc.host_overview("rex", "pro", 1.0)

    def test_an_older_host_shows_plain_rows_from_crew_projects(self):
        calls = []

        def action(rex_bin, host, name, args=None, timeout=None):
            calls.append((name, args))
            if name == "crew_overview":
                raise rc.CrewError("%s: no crew_overview action there (rex-crew is missing or "
                                   "older than this one)" % host)
            return {"host_id": "h-old", "projects": json.dumps([
                {"name": "up", "root": "/u", "crew": ["a"], "config": True,
                 "tab": {"session_id": "s", "window_id": "w", "blocks": []}},
                {"name": "down", "root": "/d", "crew": ["b"], "config": True, "tab": None},
                {"name": "broken", "config": False}])}

        with mock_attr(rc, "host_action", action):
            rows = rc.overview_rows("rex", ["old.ts.net"])
        self.assertEqual(calls, [("crew_overview", None), ("crew_projects", {"tabs": True})])
        far = [(r["name"], r["group"], r["text"]) for r in rows if r["host"]]
        self.assertEqual(far, [("up", "open", "open"), ("down", "not open", "not open")])
        names = [r["name"] for r in rows]
        self.assertLess(names.index("calm"), names.index("up"))  # after the idle crews
        self.assertLess(names.index("up"), names.index("shut"))
        # A host so old it reports no tabs.
        with mock_attr(rc, "host_action", lambda *a, **k: (_ for _ in ()).throw(
                rc.CrewError("x: no crew_overview action there")) if a[2] == "crew_overview"
                else {"host_id": "h", "projects": [{"name": "p", "config": True}]}):
            row = [r for r in rc.overview_rows("rex", ["x"]) if r["host"]][0]
        self.assertEqual((row["group"], row["text"]), ("open", "tab unknown"))

    def test_other_host_errors_dont_fall_back(self):
        calls = []

        def action(rex_bin, host, name, args=None, timeout=None):
            calls.append(name)
            raise rc.CrewError("%s: connection refused" % host)

        with mock_attr(rc, "host_action", action):
            rows = rc.overview_rows("rex", ["h"])
        self.assertEqual(calls, ["crew_overview"])
        self.assertEqual([r["text"] for r in rows if r["host"]], ["host not answering"])

    def test_without_a_snapshot_it_asks_rex(self):
        os.remove(rc.snapshot_path(self.projects["busy"]))
        rows = [{"name": "leader", "pane": "open", "running": True, "state": "idle"},
                {"name": "a", "pane": "open", "running": False, "state": None},
                {"name": "b", "pane": "missing", "running": False, "state": None}]
        with mock_attr(rc, "member_rows", lambda rex, project, world: rows):
            row = [r for r in rc.overview_rows() if r["name"] == "busy"][0]
        self.assertEqual((row["group"], row["text"]), ("idle", "1 stopped"))

    def test_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc.main(["overview", "--json"])
        self.assertEqual(json.loads(out.getvalue())[0]["name"], "mail")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc.main(["overview"])
        self.assertIn("\u2709 2", out.getvalue())


class HostProjectsTest(unittest.TestCase):
    def test_host_id_from_the_action_or_from_whoami(self):
        asked = []
        with mock_attr(rc, "host_action", lambda *a, **k: lua_table_json([{"name": "p"}])), \
                mock_attr(rc, "server_host_id", lambda b, h=None, t=None: asked.append(h)):
            self.assertEqual(rc.host_projects("rex", "pro")[0], "host-remote")
        self.assertEqual(asked, [])
        old = {"projects": "[]"}  # an older rex_crew.lua: no host_id
        with mock_attr(rc, "host_action", lambda *a, **k: old), \
                mock_attr(rc, "server_host_id", lambda b, h=None, t=None: "id-of-" + h):
            self.assertEqual(rc.host_projects("rex", "pro"), ("id-of-pro", []))

    def test_server_host_id(self):
        seen = []

        def fake(rex_bin, argv, timeout):
            seen.append(argv)
            return 0, json.dumps({"host_id": "abc"}), ""

        with mock_attr(rc, "run_rex", fake):
            self.assertEqual(rc.server_host_id("rex", "pro", 2), "abc")
            self.assertEqual(rc.server_host_id("rex", None, 2), "abc")
        self.assertEqual(seen[0][:2], ["-S", "pro"])
        self.assertEqual(seen[1][0], "--timeout")
        with mock_attr(rc, "run_rex", lambda *a: (1, "", "down")):
            self.assertIsNone(rc.server_host_id("rex", "pro"))


@unittest.skipUnless(rex_cli_path(), "no Rex CLI found")
class RexServerTest(unittest.TestCase):
    """rex_crew.lua's actions in a throwaway Rex server, called as another host."""

    @classmethod
    def setUpClass(cls):
        cls.rex = rex_cli_path()
        cls.tmp = tempfile.mkdtemp(prefix="rcs-")
        cls.home = os.path.join(cls.tmp, "home")
        cls.sock = os.path.join(cls.tmp, "r.sock")
        cls.addr = "unix://" + cls.sock
        init = os.path.join(cls.tmp, "init.lua")
        with open(init, "w") as f:
            f.write("\n".join(rc.rex_loader_lines(rc.rex_lua_dir(), sys.executable, cls.rex))
                    + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        # The server's rex-crew must not see the user's home crews either. Its
        # REX_SERVER names a server that isn't there: what rex-crew runs from
        # an action must reach this server all the same (rex_crew.lua pins it).
        env.update(REX_CREW_HOME=cls.home, REX_SERVER="unix://%s/decoy.sock" % cls.tmp,
                   REX_CREW_CONFIG_HOME=os.path.join(cls.home, "config"), REX_CREW_HOSTS="")
        cls.log = open(os.path.join(cls.tmp, "server.log"), "w")
        cls.proc = subprocess.Popen(
            [cls.rex, "server", "run", "--listen", cls.addr, "--config", init,
             "--state-dir", os.path.join(cls.tmp, "state"), "--restore=false",
             "--log-level", "warn"], env=env, stdout=cls.log, stderr=cls.log,
            stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if rc.server_host_id(cls.rex, cls.addr, 2):
                return
            time.sleep(0.2)
        cls.tearDownClass()
        raise unittest.SkipTest("the throwaway Rex server didn't start")

    @classmethod
    def tearDownClass(cls):
        subprocess.run([cls.rex, "-S", cls.addr, "--autostart=false", "server", "stop"],
                       capture_output=True, timeout=20)
        try:
            cls.proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.log.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def new_session(self, label):
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        out = subprocess.run([self.rex, "-S", self.addr, "new", label, "--json"], env=env,
                             capture_output=True, text=True, timeout=20, check=True).stdout
        sid = json.loads(out)["session_id"]
        self.addCleanup(subprocess.run, [self.rex, "-S", self.addr, "kill", sid],
                        env=env, capture_output=True, timeout=20)
        return json.loads(out)["initial_windows"][0]["block_ids"][0]

    def test_blocks_of_another_session_are_reachable(self):
        # A pane in session A (REX_BLOCK) works with a crew pane in session B:
        # `rex-crew -p OTHER status` from another project's tab.
        mine, theirs = self.new_session("rc-a"), self.new_session("rc-b")
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        env.update(REX_SERVER=self.addr, REX_BLOCK=mine)
        with mock_env(env):
            rex = rc.Rex()
            proc = rex.process(theirs)
            self.assertIsNotNone(proc, "block call found no block in the other session")
            self.assertTrue(proc.get("foreground") or proc.get("child"), proc)
            rex.type_text(theirs, "echo cross-session-$((6*7))")
            rex.key(theirs, "enter")
            deadline = time.monotonic() + 10
            seen = ""
            while time.monotonic() < deadline and "cross-session-42" not in seen:
                time.sleep(0.2)
                seen = rex.run(["capture"] + rc.block_target(theirs) + ["--trim"]).stdout
            self.assertIn("cross-session-42", seen)
            # The plain -b form is what failed.
            old = rex.run(["block", "call", "-b", theirs, "process"], check=False)
            self.assertNotEqual(old.returncode, 0)
            old = rex.run(["block", "close", theirs], check=False)
            self.assertNotEqual(old.returncode, 0)
            self.assertIsNone(rex.close_block(theirs))  # closes it from the other session

    def stale_pin_crew(self, name):
        crew_dir = os.path.join(self.home, "config", "crews", name)
        os.makedirs(crew_dir, exist_ok=True)
        self.addCleanup(shutil.rmtree, crew_dir, True)
        root = tempfile.mkdtemp(prefix="rc-pin-", dir=self.tmp)
        with open(os.path.join(crew_dir, "crew.json"), "w") as f:
            json.dump({"project": name, "root": root, "crew": []}, f)
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        os.makedirs(os.path.join(self.home, "projects"), exist_ok=True)
        # An instance id from before a Rex restart, inherited from an action.
        env.update(REX_SERVER=self.addr, REX_CREW_SERVER_INSTANCE="instance-before-restart",
                   REX_CREW_HOME=self.home, REX_CREW_CONFIG_HOME=os.path.join(self.home, "config"),
                   REX_CREW_HOSTS="", REX_BIN=self.rex)
        return env

    def test_a_relay_outlives_its_actions_instance_pin(self):
        env = self.stale_pin_crew("stalepin")
        cli = [sys.executable, os.path.join(ROOT, "bin", "rex-crew"), "-p", "stalepin"]
        # The pin is live: a plain command with the stale id refuses...
        p = subprocess.run(cli + ["status"], env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("refusing", p.stderr)
        # ...but a relay (also a re-exec'd one, which keeps its environment) doesn't.
        p = subprocess.run(cli + ["relay", "--once"], env=env, capture_output=True, text=True,
                           timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("refusing", p.stderr + p.stdout)
        # A relay ensure_relay starts runs on, without the pin in its environment.
        project = rc.Project(config_path=os.path.join(self.home, "config", "crews", "stalepin",
                                                      "crew.json"))
        with mock_env(env):
            self.assertTrue(rc.ensure_relay(project, self.rex))
            log = os.path.join(rc.state_home(), "projects", "stalepin.relay.log")
            text = ""
            for _ in range(50):
                time.sleep(0.2)
                with open(log) as f:
                    text = f.read()
                if "started for" in text:
                    break
            time.sleep(1.5)  # a refusing relay would be dead by now
            alive = rc.relay_running(project)
        pid = int(re.search(r"relay (\d+): started", text).group(1))
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            pass
        self.assertTrue(alive, text)
        self.assertNotIn("refusing", text)

    def test_actions_reach_the_server_that_ran_them(self):
        # A home crew on the throwaway server whose leader pane is open there:
        # crew_projects{tabs} only finds the tab if its rex-crew asks this
        # server, not the decoy REX_SERVER the server inherited.
        block = self.new_session("rc-pin")
        crew_dir = os.path.join(self.home, "config", "crews", "pinned")
        os.makedirs(crew_dir, exist_ok=True)
        self.addCleanup(shutil.rmtree, crew_dir, True)
        self.addCleanup(lambda: os.path.exists(os.path.join(self.home, "projects", "pinned.json"))
                        and os.remove(os.path.join(self.home, "projects", "pinned.json")))
        with open(os.path.join(crew_dir, "crew.json"), "w") as f:
            json.dump({"project": "pinned", "root": self.tmp, "crew": []}, f)
        os.makedirs(os.path.join(self.home, "projects"), exist_ok=True)
        with open(os.path.join(self.home, "projects", "pinned.json"), "w") as f:
            json.dump({"leader": {"block_id": block}, "crew": {}}, f)
        _, rows = rc.host_projects(self.rex, self.addr, timeout=20, tabs=True)
        tab = [r for r in rows if r["name"] == "pinned"][0]["tab"]
        self.assertIsNotNone(tab)
        self.assertIn(block, tab["blocks"])

    def test_loaded_lua_fingerprints_itself_like_python(self):
        # The Lua Adler-32 in rex_crew.lua against zlib's, on this very file.
        env = {k: v for k, v in os.environ.items() if not k.startswith("REX_")}
        with mock_env(dict(env, REX_SERVER=self.addr)):
            out = rc.lua_staleness(self.rex, ROOT)
            actions = rc.rex_actions(self.rex)
        mark = [a for a in actions if a["name"] == "crew_open"][0]["keywords"]
        path = os.path.join(rc.rex_lua_dir(), "rex_crew.lua")
        self.assertEqual(rc.parse_lua_mark(mark), (rc.lua_fingerprint(path), path))
        self.assertEqual(out, {"stale": False, "why": None})

    def test_crew_projects_reports_the_servers_host_id(self):
        host_id, rows = rc.host_projects(self.rex, self.addr, timeout=10)
        self.assertEqual(rows, [])
        self.assertTrue(host_id)
        self.assertEqual(host_id, rc.server_host_id(self.rex, self.addr))
        # The answer as it comes back, before any fallback to whoami.
        raw = rc.host_action(self.rex, self.addr, "crew_projects", timeout=10)
        self.assertEqual(raw.get("host_id"), host_id)

    def test_a_host_answering_as_this_machine_is_skipped(self):
        me = rc.server_host_id(self.rex, self.addr)
        with mock_attr(rc, "local_host_id", lambda *a: me), \
                mock_attr(rc, "local_project_rows", lambda tabs=False: []):
            rows, skipped = rc.all_host_rows(self.rex, hosts=[self.addr], timeout=10)
        self.assertEqual(rows, [])
        self.assertIn("answered as this machine", skipped[0]["reason"])

    def test_open_refuses_this_machine(self):
        me = rc.server_host_id(self.rex, self.addr)
        with mock_attr(rc, "local_host_id", lambda *a: me):
            real = rc.server_host_id
            fake = lambda b, h=None, t=rc.HOST_TIMEOUT: me if h is None else real(b, h, t)
            with mock_attr(rc, "server_host_id", fake), self.assertRaises(rc.CrewError) as e:
                rc.check_not_this_machine(self.rex, self.addr, 10)
        self.assertIn("answered as this machine", str(e.exception))
        rc.check_not_this_machine(self.rex, self.addr, 10)  # a different server is fine


class ProjectsCommandTest(TempHomeCase):
    def run_cli(self, argv, rows=None, skipped=()):
        seen = {}

        def fake(rex_bin, hosts=None, timeout=None, fetch=None, include_local=True,
                 tabs=False):
            seen.update(hosts=hosts, timeout=timeout, include_local=include_local)
            return list(rows or []), list(skipped)

        out, err = io.StringIO(), io.StringIO()
        with mock_attr(rc, "all_host_rows", fake), mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "rex_hosts", lambda *a: ["pro", "air"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(argv)
        return code, out.getvalue(), err.getvalue(), seen

    def test_all_hosts_json(self):
        rows = [rc.label_row({"name": "p", "root": "/r", "config": True, "crew": ["a"]}, "h.x")]
        code, out, err, seen = self.run_cli(
            ["projects", "--all-hosts", "--json", "--timeout", "1.5"], rows,
            [{"host": "d", "reason": "d: down"}])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["label"], "p \u00b7 h")
        self.assertIn("skipped d: down", err)
        self.assertEqual(seen, {"hosts": ["pro", "air"], "timeout": 1.5, "include_local": True})

    def test_all_hosts_and_named_hosts_merge(self):
        _, _, _, seen = self.run_cli(["projects", "--all-hosts", "--host", "air",
                                      "--host", "extra"])
        self.assertEqual(seen["hosts"], ["pro", "air", "extra"])
        self.assertTrue(seen["include_local"])

    def test_timeout_must_be_positive_and_finite(self):
        for bad in ("0", "-1", "inf", "nan", "soon"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                rc.build_parser().parse_args(["projects", "--timeout", bad])
            self.assertIn("--timeout", err.getvalue(), bad)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                rc.build_parser().parse_args(["open", "--host", "h", "p", "--timeout", bad])
        self.assertEqual(rc.build_parser().parse_args(["projects", "--timeout", "0.5"]).timeout,
                         0.5)

    def test_host_option(self):
        _, out, _, seen = self.run_cli(["projects", "--host", "a", "--host", "b"])
        self.assertEqual(seen["hosts"], ["a", "b"])
        self.assertFalse(seen["include_local"])
        self.assertIn("no projects yet", out)
        _, _, _, seen = self.run_cli(["projects", "--host", "local", "--host", "b"])
        self.assertTrue(seen["include_local"])

    def test_plain_projects_unchanged(self):
        code, out, _, seen = self.run_cli(["projects", "--json"])
        self.assertEqual((code, json.loads(out), seen), (0, [], {}))


class AppSwitchTest(unittest.TestCase):
    AIR = {"client_id": "client:air-local", "connection_state": "connected",
           "info": {"kind": "app", "label": "Air"}, "session_ids": ["session:mine"]}
    OTHER = {"client_id": "client:other", "connection_state": "connected",
             "info": {"kind": "app", "label": "Studio"}, "session_ids": ["session:x"]}
    CLI = {"client_id": "client:cli", "info": {"kind": "cli"}}

    def test_app_clients(self):
        self.assertEqual(rc.app_clients({"clients": [self.AIR, self.CLI]}), [self.AIR])
        gone = dict(self.AIR, connection_state="disconnected")
        self.assertEqual(rc.app_clients({"clients": [gone]}), [])

    def test_pick_local_app(self):
        apps = [self.AIR, self.OTHER]
        self.assertIs(rc.pick_local_app(apps, "session:mine"), self.AIR)
        self.assertIsNone(rc.pick_local_app(apps, None))
        self.assertIs(rc.pick_local_app([self.OTHER], None), self.OTHER)
        self.assertIs(rc.pick_local_app(apps, None, "Studio"), self.OTHER)
        self.assertIs(rc.pick_local_app(apps, None, "air-local"), self.AIR)
        self.assertIsNone(rc.pick_local_app(apps, None, "nope"))
        # A suffix two apps share picks neither; a short one picks nothing.
        twin = dict(self.OTHER, client_id="client:bob-local")
        self.assertIsNone(rc.pick_local_app([self.AIR, twin], None, "-local"))
        self.assertIs(rc.pick_local_app([self.AIR, twin], None, "air-local"), self.AIR)
        self.assertIsNone(rc.pick_local_app(apps, None, "cal"))
        # Exact ID or label wins over a suffix, and a shared label picks nothing.
        self.assertIs(rc.pick_local_app(apps, None, "client:other"), self.OTHER)
        same_label = dict(self.OTHER, info={"kind": "app", "label": "Air"})
        self.assertIsNone(rc.pick_local_app([self.AIR, same_label], None, "Air"))

    def test_same_app_on_host(self):
        remote_air = dict(self.AIR, client_id="client:air-remote")
        self.assertIs(rc.same_app_on_host([self.OTHER, remote_air], self.AIR), remote_air)
        self.assertIsNone(rc.same_app_on_host([self.OTHER], self.AIR))

    def switch(self, answers, client=None, host="pro", session=None):
        calls = []

        def fake(rex_bin, argv, timeout):
            calls.append(argv)
            for match, answer in answers:
                if all(m in argv for m in match):
                    return answer
            raise AssertionError("unexpected rex %s" % argv)

        env = dict(os.environ)
        env.pop("REX_BLOCK", None)
        with mock_attr(rc, "run_rex", fake), mock_env(env):
            return rc.switch_app("rex", host, "session:r", "window:r", client,
                                 session=session), calls

    def ls(self, *clients):
        return (0, json.dumps({"clients": list(clients)}), "")

    def test_local_server_switches(self):
        note, calls = self.switch([
            (["client", "ls"], self.ls(self.AIR, self.CLI)),
            (["session.select"], (0, "", "")),
        ], host=None)
        self.assertIsNone(note)
        select = calls[-1]
        self.assertEqual(select[:2], ["-C", "client:air-local"])
        self.assertEqual(json.loads(select[select.index("--args") + 1]),
                         {"session_id": "session:r", "window_id": "window:r"})

    def test_another_hosts_tab_goes_only_through_the_apps_connection_there(self):
        # This server doesn't have that session: the app would answer "Go to
        # Session could not be completed".
        remote_air = dict(self.AIR, client_id="client:air-remote")
        note, calls = self.switch([
            (["-S", "pro", "client", "ls"], self.ls(remote_air)),
            (["client", "ls"], self.ls(self.AIR)),
            (["-S", "pro", "-C", "client:air-remote"], (0, "", "")),
        ])
        self.assertIsNone(note)
        self.assertEqual(calls[-1][:4], ["-S", "pro", "-C", "client:air-remote"])
        self.assertFalse([c for c in calls if "session.select" in c and "-S" not in c])

    def test_picks_the_app_by_the_callers_session(self):
        both = [dict(self.AIR, session_ids=["session:mine"]), self.OTHER]
        note, calls = self.switch([
            (["client", "ls"], self.ls(*both)),
            (["session.select"], (0, "", "")),
        ], host=None, session="session:mine")
        self.assertIsNone(note)
        self.assertEqual(calls[-1][:2], ["-C", "client:air-local"])

    def test_reports_why_it_did_not_switch(self):
        remote_air = dict(self.AIR, client_id="client:air-remote")
        note, _ = self.switch([
            (["-S", "pro", "client", "ls"], self.ls(remote_air)),
            (["client", "ls"], self.ls(self.AIR)),
            (["session.select"], (1, "", "Error: Remote Control is off")),
        ])
        self.assertEqual(note, "the Rex app didn't switch to it: Remote Control is off")
        note, _ = self.switch([
            (["-S", "pro", "client", "ls"], self.ls()),
            (["client", "ls"], self.ls(self.AIR)),
        ])
        self.assertIn("isn't connected to pro", note)
        note, _ = self.switch([
            (["-S", "pro", "client", "ls"], (1, "", "Error: host unreachable")),
            (["client", "ls"], self.ls(self.AIR)),
        ])
        self.assertIn("could not list the Rex apps on pro", note)
        note, _ = self.switch([(["client", "ls"], self.ls(self.AIR, self.OTHER))])
        self.assertIn("--client", note)
        note, _ = self.switch([(["client", "ls"], self.ls())])
        self.assertIn("no Rex app", note)
        note, _ = self.switch([(["client", "ls"], self.ls(self.AIR))], client="zzz")
        self.assertIn("zzz", note)


class OpenRemoteTest(TempHomeCase):
    def run_cli(self, argv, result=None, note=None, there="id-there"):
        calls = {}

        def action(rex_bin, host, name, args=None, timeout=None):
            calls["action"] = (host, name, args, timeout)
            return result

        def switch(rex_bin, host, sid, wid, client=None, timeout=10.0):
            calls["switch"] = (host, sid, wid, client)
            return note

        def host_id(rex_bin, host=None, timeout=None):
            calls.setdefault("host_ids", []).append(host)
            return "id-here" if host is None else (there or None)

        out, err = io.StringIO(), io.StringIO()
        with mock_attr(rc, "host_action", action), mock_attr(rc, "switch_app", switch), \
                mock_attr(rc, "find_rex", lambda: "rex"), \
                mock_attr(rc, "server_host_id", host_id), \
                mock_attr(rc, "run_rex", lambda *a: (1, "", "Error: no such host")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(argv)
        return code, out.getvalue(), err.getvalue(), calls

    RESULT = {"project": "p", "session_id": "session:r", "window_id": "window:r",
              "created_window": False, "added": {}, "started": {}}

    def test_opens_and_switches(self):
        rc.mark_slow("pro", "no answer within 3s")  # an earlier key press timed out
        code, out, err, calls = self.run_cli(["open", "--host", "pro", "p", "--json"],
                                             self.RESULT)
        self.assertEqual(code, 0, err)
        self.assertEqual(calls["action"][:3], ("pro", "crew_open", {"project": "p"}))
        self.assertAlmostEqual(calls["action"][3], rc.OPEN_TIMEOUT, delta=0.5)
        self.assertIsNone(rc.cycle_slow("pro"))  # it answered: the keys ask it again
        self.assertEqual(calls["switch"], ("pro", "session:r", "window:r", None))
        data = json.loads(out)
        self.assertEqual((data["host"], data["switched"]), ("pro", True))
        # Empty Lua tables ({}) come out as lists, like a local open.
        self.assertEqual((data["added"], data["moved"], data["started"]), ([], [], []))

    def test_refuses_a_host_that_is_this_machine(self):
        code, out, err, calls = self.run_cli(["open", "--host", "pro", "p"], self.RESULT,
                                             there="id-here")
        self.assertEqual(code, 1)
        self.assertIn("answered as this machine", err)
        self.assertNotIn("action", calls)  # nothing was opened anywhere
        self.assertEqual(out, "")

    def test_unreachable_host_is_an_error_before_opening(self):
        code, _, err, calls = self.run_cli(["open", "--host", "pro", "p"], self.RESULT,
                                           there=None)
        self.assertEqual(code, 1)
        self.assertIn("pro: no such host", err)
        self.assertNotIn("action", calls)

    def test_no_focus_and_timeout(self):
        code, out, _, calls = self.run_cli(
            ["open", "--host", "pro", "p", "--no-focus", "--timeout", "9"], self.RESULT)
        self.assertEqual(code, 0)
        self.assertNotIn("switch", calls)
        self.assertAlmostEqual(calls["action"][3], 9.0, delta=0.5)
        self.assertIn("project p on pro: tab window:r", out)

    def test_switch_failure_is_a_warning(self):
        code, out, err, _ = self.run_cli(["open", "--host", "pro", "p", "--json"], self.RESULT,
                                         note="needs Remote Control")
        self.assertEqual(code, 0)
        self.assertIn("needs Remote Control", err)
        res = json.loads(out)
        self.assertEqual(res["switch_error"], "opened, but needs Remote Control")
        self.assertEqual((res["switch_why"], res["host_name"]), ("needs Remote Control", "pro"))

    def test_errors(self):
        code, _, err, _ = self.run_cli(["open", "--host", "pro"])
        self.assertEqual(code, 1)
        self.assertIn("name the project", err)
        code, _, err, _ = self.run_cli(["open", "--host", "pro", "p", "--fresh"])
        self.assertIn("--fresh", err)
        code, _, err, _ = self.run_cli(["open", "--host", "pro", "p"], result={"x": 1})
        self.assertIn("returned no tab", err)

    def test_local_host_is_a_local_open(self):
        args = rc.build_parser().parse_args(["open", "--host", "local", "p"])
        self.assertTrue(rc.is_local_host(args.host))


def rex_cli():
    """The Rex CLI that rex-crew would use, or None."""
    try:
        found = rc.find_rex()
    except rc.CrewError:
        return None
    found = shutil.which(found) or found
    return found if os.access(found, os.X_OK) else None


@unittest.skipUnless(rex_cli(), "no Rex CLI found")
class RexConfigCheckTest(unittest.TestCase):
    """The loader lines as Rex itself loads them, with `rex config check`."""

    USER = 'rex.action{ name = "user_%s", title = "User %s", run = function() end }\n'

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rex-crew-lua-")
        self.rex = rex_cli()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, body):
        path = os.path.join(self.tmp, "init.lua")
        with open(path, "w") as f:
            f.write(self.USER % ("before", "before") + body + self.USER % ("after", "after"))
        p = subprocess.run([self.rex, "config", "check", "--json", "--autostart=false", path],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        report = json.loads(p.stdout)
        actions = [a["name"] for a in report["actions"]]
        rules = sorted(r["name"] for r in report["resume_rules"] if "rexcrew" in r["name"])
        # The user's own lines load whatever happens to rex-crew's.
        self.assertIn("user_before", actions)
        self.assertIn("user_after", actions)
        self.assertEqual(actions.count("crew_open"), 1, actions)
        return report, rules

    def loader(self, lua_dir):
        return "\n".join(rc.rex_loader_lines(lua_dir, sys.executable, self.rex)) + "\n"

    def test_loads_in_place(self):
        report, rules = self.check(self.loader(rc.rex_lua_dir()))
        self.assertEqual(rules, ["rexcrew_codex", "rexcrew_opencode"])
        self.assertEqual(report["diagnostics"], [])

    def test_moved_checkout(self):
        report, rules = self.check(self.loader(os.path.join(self.tmp, "gone", "rex")))
        self.assertEqual(rules, [])  # only the stand-in action, which reports the error
        self.assertEqual(report["diagnostics"], [])

    def test_broken_module(self):
        broken = os.path.join(self.tmp, "broken", "rex")
        os.makedirs(broken)
        with open(os.path.join(broken, "rex_crew.lua"), "w") as f:
            f.write('error("broken on purpose")\n')
        report, rules = self.check(self.loader(broken))
        self.assertEqual(rules, [])
        self.assertEqual(report["diagnostics"], [])

    def rexd(self, options="{}"):
        """What rexd's index does for the plugin, with this checkout as its folder."""
        return ('rexd = { plugin = { id = "ashon.rex-crew", version = %s, dir = %s, '
                'options = %s } }\ndofile(%s)\n' % (
                    rc.lua_quote(rc.VERSION), rc.lua_quote(os.path.dirname(rc.rex_lua_dir())),
                    options,
                    rc.lua_quote(os.path.join(rc.rex_lua_dir(), "config.lua"))))

    def crew_open_source(self, report):
        return [a["source"] for a in report["actions"] if a["name"] == "crew_open"][0]

    def test_rexd_with_a_stale_init_lua_block(self):
        # rexd loaded rex-crew; init.lua still loads a checkout that is gone.
        report, rules = self.check(self.rexd() + self.loader(os.path.join(self.tmp, "gone", "rex")))
        self.assertIn("rex_crew.lua", self.crew_open_source(report))  # not the stand-in
        self.assertEqual(rules, ["rexcrew_codex", "rexcrew_opencode"])
        self.assertEqual(report["diagnostics"], [])  # no "already defined"

    def test_rexd_and_init_lua_both(self):
        rexd = self.rexd()
        for body in (rexd + self.loader(rc.rex_lua_dir()), self.loader(rc.rex_lua_dir()) + rexd):
            report, rules = self.check(body)
            self.assertEqual(rules, ["rexcrew_codex", "rexcrew_opencode"])
            self.assertEqual(report["diagnostics"], [])  # no "already defined" warning


    def test_defines_list_action_and_binds_the_picker(self):
        report, _ = self.check(self.loader(rc.rex_lua_dir()))
        names = [a["name"] for a in report["actions"]]
        for name in ("crew_projects", "crew_overview", "crew_next", "crew_prev"):
            self.assertIn(name, names)
        open_args = [a for a in report["actions"] if a["name"] == "crew_open"][0]["args"]
        self.assertIn("host", json.dumps(open_args))
        self.assertEqual(report["bindings"], 1)  # shift+cmd+k: the picker, nothing else
        self.assertEqual(report["diagnostics"], [])
        update = [a for a in report["actions"] if a["name"] == "crew_update"][0]["args"]
        for arg in ("check", "restart_idle", "all_projects", "reload_report"):
            self.assertIn(arg, json.dumps(update))
        lists = [a for a in report["actions"] if a["name"] == "crew_projects"][0]["args"]
        self.assertIn("tabs", json.dumps(lists))

    def test_key_option(self):
        for options, count in (('{ key = "none" }', 0), ('{ key = "" }', 0),
                               ('{ key = "ctrl+shift+o" }', 1), ('{ hosts = "false" }', 1),
                               ('{ key = "alt+cmd+o" }', 1),  # the old key, when asked for
                               ('{ next_key = false, prev_key = "none" }', 1),
                               ('{ key = "off", next_key = "", prev_key = "0" }', 0),
                               ('{ next_key = "ctrl+alt+n", prev_key = "ctrl+alt+p" }', 3)):
            report, _ = self.check(self.rexd(options))
            self.assertEqual(report["bindings"], count, options)
            self.assertEqual(report["diagnostics"], [], options)

    def crew_open_description(self, report, name="crew_open"):
        return [a for a in report["actions"] if a["name"] == name][0].get(
            "description") or ""

    def test_a_cycle_key_on_rex_crews_own_key_is_skipped(self):
        # prev_key set to what crew_open already binds: the second one gives way.
        report, _ = self.check(self.rexd('{ prev_key = "cmd+shift+k" }'))
        self.assertEqual(report["bindings"], 1)
        self.assertIn("already bound to crew_open", self.crew_open_description(report, "crew_prev"))
        self.assertNotIn("already bound", self.crew_open_description(report, "crew_next"))

    def test_leaves_a_key_the_user_bound_alone(self):
        # The default key, written another way, already bound by the user.
        user = 'rex.bind("Cmd+Shift+K", "pane.split", { direction = "down" })\n'
        report, _ = self.check(user + self.loader(rc.rex_lua_dir()))
        self.assertEqual(report["bindings"], 1)  # only the user's
        self.assertIn("already bound to pane.split", self.crew_open_description(report))
        self.assertIn("key = ...", self.crew_open_description(report))
        # A sequence that starts with the key counts too.
        report, _ = self.check('rex.bind("shift+cmd+k>x", "pane.zoom")\n'
                               + self.loader(rc.rex_lua_dir()))
        self.assertEqual(report["bindings"], 1)
        # The user's alt+cmd+o (the old default) leaves the new default free.
        report, _ = self.check('rex.bind("alt+cmd+o", "pane.split", { direction = "down" })\n'
                               + self.loader(rc.rex_lua_dir()))
        self.assertEqual(report["bindings"], 2)
        self.assertNotIn("already bound", self.crew_open_description(report))

    def test_default_key_is_free_in_the_users_init_lua(self):
        path = os.path.expanduser("~/.config/rex/init.lua")
        if not os.path.isfile(path):
            self.skipTest("no ~/.config/rex/init.lua")
        with open(path) as f:
            keys = re.findall(r'rex\.bind\("([^"]+)"', f.read())
        norm = lambda k: "+".join(sorted(k.lower().replace("option", "alt").split("+")))
        self.assertNotIn(norm("shift+cmd+k"), [norm(k) for k in keys])


STUB_CLAUDE = r"""#!%s
# Stand-in for `claude plugin ...`: keeps marketplaces and plugins in a file.
import json, os, sys
home = os.environ["HOME"]
path = os.path.join(home, "claude-state.json")
try:
    with open(path) as f:
        state = json.load(f)
except (OSError, ValueError):
    state = {"marketplaces": {}, "plugins": []}
args = sys.argv[1:]
with open(os.path.join(home, "claude-calls.log"), "a") as f:
    f.write(" ".join(args) + "\n")
mk = state["marketplaces"]

def done(code=0):
    with open(path, "w") as f:
        json.dump(state, f)
    sys.exit(code)

if args[:3] == ["plugin", "marketplace", "list"]:
    print(json.dumps([{"name": n, "source": "directory", "path": p, "installLocation": p}
                      for n, p in mk.items()]))
    done()
if args[:3] == ["plugin", "marketplace", "add"]:
    if "rex-crew" in mk and os.environ.get("STUB_CLAUDE_OLD_ADD"):
        sys.exit("marketplace rex-crew already exists")  # older Claude Code
    mk["rex-crew"] = args[3]
    done()
if args[:3] == ["plugin", "marketplace", "update"]:
    done(0 if args[3] in mk else 1)
if args[:3] == ["plugin", "marketplace", "remove"]:
    if args[3] not in mk:
        done(1)
    del mk[args[3]]
    state["plugins"] = [p for p in state["plugins"] if not p.endswith("@" + args[3])]
    done()
if args[:2] == ["plugin", "install"]:
    if os.environ.get("STUB_CLAUDE_INSTALL_FAIL") or args[2].split("@")[1] not in mk:
        sys.exit("install failed")
    if args[2] not in state["plugins"]:
        state["plugins"].append(args[2])
    done()
if args[:2] == ["plugin", "uninstall"]:
    if args[2] not in state["plugins"]:
        done(1)
    state["plugins"].remove(args[2])
    done()
sys.exit("unexpected: " + " ".join(args))
"""

STUB_REX = """#!/bin/sh
# Stand-in for the rex CLI: every config check passes, nothing runs.
echo "$*" >> "$HOME/rex-calls.log"
exit 0
"""


class LauncherTest(unittest.TestCase):
    """bin/rex-crew run as a command: /bin/sh starts Python with a launcher
    that keeps the compiled code in a cache keyed on the file's content."""

    SCRIPT = os.path.realpath(os.path.join(ROOT, "bin", "rex-crew"))

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rex-crew-launch-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        os.symlink(sys.executable, os.path.join(bindir, "python3"))  # the python3 it starts
        self.cache = os.path.join(self.tmp, "cache")
        self.env = dict(os.environ, PATH=bindir + os.pathsep + os.environ.get("PATH", ""),
                        XDG_CACHE_HOME=self.cache)

    def run_cli(self, script, *argv, stdin="", cwd=None, env=None):
        return subprocess.run([script] + list(argv), input=stdin, capture_output=True,
                              text=True, cwd=cwd or self.tmp, env=env or self.env, timeout=60)

    def cached(self):
        d = os.path.join(self.cache, "rex-crew", "code")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def key(self, path):
        with open(path, "rb") as f:
            source = f.read()
        return hashlib.sha256(source + sys.version.encode()).hexdigest()[:40]

    def copy(self, edit=None):
        path = os.path.join(self.tmp, "rex-crew")
        with open(self.SCRIPT) as f:
            text = f.read()
        if edit:
            text = edit(text)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o755)
        return path

    def test_runs_and_keeps_the_code_by_content(self):
        p = self.run_cli(self.SCRIPT, "version")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "rex-crew %s" % rc.VERSION), p.stderr)
        self.assertEqual(self.cached(), [self.key(self.SCRIPT)])
        # The next run loads the cache: what is there is what runs.
        path = os.path.join(self.cache, "rex-crew", "code", self.key(self.SCRIPT))
        with open(path, "wb") as f:
            marshal.dump(compile("print('from the cache')", "x", "exec"), f)
        self.assertEqual(self.run_cli(self.SCRIPT, "version").stdout, "from the cache\n")
        # A changed file is another key: never the old code.
        changed = self.copy(lambda t: t + "\n# changed\n")
        p = self.run_cli(changed, "version")
        self.assertEqual(p.stdout.strip(), "rex-crew %s" % rc.VERSION)
        self.assertEqual(len(self.cached()), 2)
        self.assertNotIn(".tmp", "".join(self.cached()))

    def test_without_a_writable_cache_it_still_runs(self):
        with open(os.path.join(self.tmp, "not-a-dir"), "w") as f:
            f.write("")
        env = dict(self.env, XDG_CACHE_HOME=os.path.join(self.tmp, "not-a-dir"))
        p = self.run_cli(self.SCRIPT, "version", env=env)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "rex-crew %s" % rc.VERSION), p.stderr)
        # A cache file that isn't code is compiled over.
        os.makedirs(os.path.join(self.cache, "rex-crew", "code"))
        with open(os.path.join(self.cache, "rex-crew", "code", self.key(self.SCRIPT)), "w") as f:
            f.write("garbage")
        p = self.run_cli(self.SCRIPT, "version")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "rex-crew %s" % rc.VERSION), p.stderr)

    def test_old_entries_go_and_no_bytecode_means_no_cache(self):
        folder = os.path.join(self.cache, "rex-crew", "code")
        os.makedirs(folder)
        old, recent = os.path.join(folder, "old"), os.path.join(folder, "recent")
        for path, age in ((old, 40), (recent, 5)):
            open(path, "w").close()
            then = time.time() - age * 86400
            os.utime(path, (then, then))
        self.run_cli(self.SCRIPT, "version")
        self.assertEqual(self.cached(), sorted(["recent", self.key(self.SCRIPT)]))
        shutil.rmtree(folder)
        env = dict(self.env, PYTHONDONTWRITEBYTECODE="1")
        p = self.run_cli(self.SCRIPT, "version", env=env)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "rex-crew %s" % rc.VERSION), p.stderr)
        self.assertEqual(self.cached(), [])

    def plant(self, folder):
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, self.key(self.SCRIPT))
        with open(path, "wb") as f:
            marshal.dump(compile("print('planted')", "x", "exec"), f)
        os.chmod(path, 0o600)
        return path

    def test_a_cache_others_can_write_to_runs_nothing(self):
        folder = os.path.join(self.cache, "rex-crew", "code")
        entry = self.plant(folder)
        self.assertEqual(self.run_cli(self.SCRIPT, "version").stdout, "planted\n")  # ours: used
        for mode in (0o770, 0o707):  # the folder writable by the group, by anyone
            os.chmod(folder, mode)
            p = self.run_cli(self.SCRIPT, "version")
            self.assertEqual(p.stdout.strip(), "rex-crew %s" % rc.VERSION, p.stderr)
        os.chmod(folder, 0o700)
        self.plant(folder)
        os.chmod(entry, 0o666)  # the entry writable by others
        self.assertEqual(self.run_cli(self.SCRIPT, "version").stdout.strip(),
                         "rex-crew %s" % rc.VERSION)
        # A symlinked folder or entry isn't followed.
        shutil.rmtree(os.path.join(self.cache, "rex-crew"))
        elsewhere = os.path.join(self.tmp, "elsewhere")
        self.plant(elsewhere)
        os.makedirs(os.path.join(self.cache, "rex-crew"))
        os.symlink(elsewhere, folder)
        self.assertEqual(self.run_cli(self.SCRIPT, "version").stdout.strip(),
                         "rex-crew %s" % rc.VERSION)
        os.remove(folder)
        os.makedirs(folder, mode=0o700)
        os.symlink(os.path.join(elsewhere, self.key(self.SCRIPT)),
                   os.path.join(folder, self.key(self.SCRIPT)))
        self.assertEqual(self.run_cli(self.SCRIPT, "version").stdout.strip(),
                         "rex-crew %s" % rc.VERSION)

    def test_the_cache_folder_is_private(self):
        self.run_cli(self.SCRIPT, "version")
        folder = os.path.join(self.cache, "rex-crew", "code")
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        entry = os.path.join(folder, self.key(self.SCRIPT))
        self.assertEqual(stat.S_IMODE(os.stat(entry).st_mode), 0o600)

    def test_the_prelude_is_clean_sh(self):
        shellcheck = shutil.which("shellcheck")
        if not shellcheck:
            self.skipTest("no shellcheck")
        with open(self.SCRIPT) as f:
            lines = f.read().splitlines(True)
        end = lines.index("' \"$0\" \"$@\"\n") + 1
        p = subprocess.run([shellcheck, "-s", "sh", "-"], input="".join(lines[:end]),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_the_current_directory_shadows_nothing(self):
        work = os.path.join(self.tmp, "work")
        os.makedirs(work)
        for mod in ("json", "argparse", "hashlib", "marshal"):
            with open(os.path.join(work, mod + ".py"), "w") as f:
                f.write("raise SystemExit('shadowed by %s')\n" % mod)
        p = self.run_cli(self.SCRIPT, "version", cwd=work)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "rex-crew %s" % rc.VERSION), p.stderr)

    def test_runs_as_a_direct_run_would(self):
        main = 'if __name__ == "__main__":\n    sys.exit(main())'
        probe = self.copy(lambda t: t.replace(main, (
            'if __name__ == "__main__":\n'
            '    print(json.dumps([sys.argv, __file__, __name__, sys.stdin.read(),\n'
            '                      os.path.realpath(sys.path[0])]))\n'
            '    sys.exit(int(sys.argv[2]) if len(sys.argv) > 2 else 0)')))
        link = os.path.join(self.tmp, "bin", "rex-crew")
        os.symlink(probe, link)
        p = self.run_cli(link, "a b", "3", stdin="from stdin")
        self.assertEqual(p.returncode, 3, p.stderr)
        argv, file, name, stdin, path0 = json.loads(p.stdout)
        self.assertEqual(argv, [link, "a b", "3"])
        self.assertEqual((file, name, stdin), (link, "__main__", "from stdin"))
        self.assertEqual(path0, os.path.realpath(self.tmp))  # the script's own folder

    def test_errors_and_exit_codes_pass_through(self):
        p = self.run_cli(self.SCRIPT, "no-such-command")
        self.assertEqual(p.returncode, 2)
        self.assertIn("invalid choice", p.stderr)
        # Tracebacks name the file and its real lines.
        broken = self.copy(lambda t: t.replace('def cmd_version(args):\n',
                                               'def cmd_version(args):\n    1 / 0\n'))
        p = self.run_cli(broken, "version")
        self.assertNotEqual(p.returncode, 0)
        with open(broken) as f:
            line = f.read().splitlines().index("    1 / 0") + 1
        self.assertIn('File "%s", line %d, in cmd_version' % (broken, line), p.stderr)

    def test_python_runs_it_directly_too(self):
        p = subprocess.run([sys.executable, self.SCRIPT, "version"], capture_output=True,
                           text=True, env=self.env, timeout=60)
        self.assertEqual(p.stdout.strip(), "rex-crew %s" % rc.VERSION)
        self.assertEqual(self.cached(), [])  # no launcher, no cache


class InstallShTest(unittest.TestCase):
    """install.sh in a temporary HOME, with stand-ins for claude and rex."""

    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-install-"))
        self.root = os.path.realpath(ROOT)
        stubs = os.path.join(self.home, "stubs")
        os.makedirs(stubs)
        for name, text in (("claude", STUB_CLAUDE % sys.executable), ("rex", STUB_REX)):
            with open(os.path.join(stubs, name), "w") as f:
                f.write(text)
            os.chmod(os.path.join(stubs, name), 0o755)
        self.init = os.path.join(self.home, ".config", "rex", "init.lua")
        self.env = {
            "HOME": self.home,
            "PATH": stubs + ":/usr/bin:/bin:/usr/sbin:/sbin",
            "REX_CONFIG": self.init,
            "REX_CREW_HOME": os.path.join(self.home, "state"),
            "REX_CREW_CONFIG_HOME": os.path.join(self.home, "crew-config"),
            "TMPDIR": tempfile.gettempdir(),
        }

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_sh(self, *args, **env):
        e = dict(self.env)
        e.update(env)
        return subprocess.run(["sh", os.path.join(self.root, "install.sh")] + list(args),
                              env=e, cwd=self.home, capture_output=True, text=True,
                              timeout=120)

    def claude_state(self):
        path = os.path.join(self.home, "claude-state.json")
        if not os.path.exists(path):
            return {"marketplaces": {}, "plugins": []}
        with open(path) as f:
            return json.load(f)

    def set_claude_state(self, marketplaces, plugins):
        with open(os.path.join(self.home, "claude-state.json"), "w") as f:
            json.dump({"marketplaces": marketplaces, "plugins": plugins}, f)

    def lines(self, name):
        try:
            with open(os.path.join(self.home, name)) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def read(self, path):
        with open(path) as f:
            return f.read()

    def link(self, rel):
        return os.readlink(os.path.join(self.home, rel))

    def test_fresh_install_then_again(self):
        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.link(".local/bin/rex-crew"),
                         os.path.join(self.root, "bin", "rex-crew"))
        for skill in ("crew-setup", "crew-lead", "crew-recrew"):
            self.assertEqual(self.link(".agents/skills/" + skill),
                             os.path.join(self.root, "skills", skill))
        self.assertEqual(self.claude_state(), {"marketplaces": {"rex-crew": self.root},
                                               "plugins": ["rex-crew@rex-crew"]})
        text = self.read(self.init)
        self.assertIn(rc.lua_quote(os.path.join(self.root, "rex") + "/?.lua;"), text)
        self.assertIn("config reload --autostart=false", self.lines("rex-calls.log"))

        p = self.run_sh()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.read(self.init), text)
        self.assertIn("already loads", p.stdout)
        self.assertEqual(self.lines("rex-calls.log").count("config reload --autostart=false"), 1)
        self.assertNotIn("plugin marketplace remove rex-crew", self.lines("claude-calls.log"))

    def test_from_homebrews_pkgshare(self):
        prefix = os.path.join(self.home, "brew")
        make_keg(prefix, "1.0.0")
        share = os.path.join(prefix, "opt", "rex-crew", "share", "rex-crew")
        p = subprocess.run(["sh", os.path.join(share, "install.sh")], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Homebrew puts rex-crew on PATH", p.stdout)
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".local/bin/rex-crew")))
        for skill in ("crew-setup", "crew-lead"):
            self.assertEqual(self.link(".agents/skills/" + skill),
                             os.path.join(share, "skills", skill))
        self.assertEqual(self.claude_state()["marketplaces"], {"rex-crew": share})
        text = self.read(self.init)
        self.assertIn(rc.lua_quote(os.path.join(share, "rex") + "/?.lua;"), text)
        self.assertNotIn("Cellar", text + p.stdout)
        # Run again (the same opt path): nothing moves.
        p = subprocess.run(["sh", os.path.join(share, "install.sh")], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("marketplace remove rex-crew", self.lines("claude-calls.log"))
        # A link left from a checkout install shadows Homebrew's: said, not removed.
        os.makedirs(os.path.join(self.home, ".local/bin"))
        os.symlink(os.path.join(self.root, "bin", "rex-crew"),
                   os.path.join(self.home, ".local/bin/rex-crew"))
        p = subprocess.run(["sh", os.path.join(share, "install.sh"), "--bin"], env=self.env,
                           cwd=self.home, capture_output=True, text=True, timeout=120)
        self.assertIn("comes before Homebrew's on PATH; remove it to use Homebrew's: rm ", p.stdout)
        self.assertTrue(os.path.islink(os.path.join(self.home, ".local/bin/rex-crew")))

    def test_checkout_install_says_homebrews_is_installed(self):
        prefix = os.path.join(self.home, "brew")
        make_keg(prefix, "1.0.0")
        stub = os.path.join(self.home, "stubs", "brew")
        with open(stub, "w") as f:
            f.write("#!/bin/sh\n[ \"$1\" = --prefix ] && echo %s\n" % prefix)
        os.chmod(stub, 0o755)
        p = self.run_sh("--bin")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Homebrew's rex-crew is installed too", p.stdout)
        self.assertEqual(self.link(".local/bin/rex-crew"),
                         os.path.join(self.root, "bin", "rex-crew"))

    def test_failed_step_keeps_going(self):
        p = self.run_sh(STUB_CLAUDE_INSTALL_FAIL="1")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("claude plugin install rex-crew@rex-crew` failed", p.stderr)
        self.assertIn(rc.LUA_MARKER, self.read(self.init))  # --rex still ran

    def test_unwritable_bin_dir_keeps_going(self):
        blocker = os.path.join(self.home, "not-a-dir")
        with open(blocker, "w") as f:
            f.write("")
        p = self.run_sh("--bin", "--skills", REX_CREW_BIN_DIR=os.path.join(blocker, "bin"))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("bin: could not link", p.stderr)
        self.assertTrue(os.path.islink(os.path.join(self.home, ".agents/skills/crew-lead")))

    def test_uninstall(self):
        self.assertEqual(self.run_sh().returncode, 0)
        other = os.path.join(self.home, "other-checkout", "skills", "crew-lead")
        os.makedirs(other)
        crew_lead = os.path.join(self.home, ".agents", "skills", "crew-lead")
        os.remove(crew_lead)
        os.symlink(other, crew_lead)
        p = self.run_sh("--uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".local/bin/rex-crew")))
        self.assertFalse(os.path.lexists(os.path.join(self.home, ".agents/skills/crew-setup")))
        self.assertEqual(os.readlink(crew_lead), other)  # another checkout's link stays
        self.assertIn("kept %s" % crew_lead, p.stdout)
        self.assertEqual(self.claude_state(), {"marketplaces": {}, "plugins": []})
        self.assertNotIn(rc.LUA_MARKER, self.read(self.init))

    def test_uninstall_keeps_another_checkouts_plugin(self):
        other = os.path.join(self.home, "other-checkout")
        os.makedirs(other)
        self.set_claude_state({"rex-crew": other}, ["rex-crew@rex-crew"])
        p = self.run_sh("--uninstall")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.claude_state()["plugins"], ["rex-crew@rex-crew"])
        self.assertIn("kept the Claude plugin", p.stdout)

    def moved_clone(self, **env):
        old = os.path.join(self.home, "old-clone")
        os.makedirs(old)
        self.set_claude_state({"rex-crew": old}, ["rex-crew@rex-crew"])
        p = self.run_sh("--claude", **env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("marketplace rex-crew moved from %s to %s" % (old, self.root), p.stdout)
        self.assertEqual(self.claude_state(), {"marketplaces": {"rex-crew": self.root},
                                               "plugins": ["rex-crew@rex-crew"]})
        return self.lines("claude-calls.log")

    def test_moved_clone_switches_the_marketplace(self):
        calls = self.moved_clone()  # Claude Code that points the marketplace on add
        self.assertNotIn("plugin marketplace remove rex-crew", calls)

    def test_moved_clone_with_an_older_claude(self):
        calls = self.moved_clone(STUB_CLAUDE_OLD_ADD="1")  # add fails while it exists
        self.assertIn("plugin marketplace remove rex-crew", calls)
        self.assertIn("plugin marketplace add %s" % self.root, calls)



# ---------------------------------------------------------------------------
# Re-crew


class RecrewRex(FakeRex):
    """FakeRex with a state per pane."""

    def __init__(self, states):
        FakeRex.__init__(self)
        self.states = states
        self.bin = "rex"

    def program_state(self, block, session=None):
        st = self.states.get(block)
        return {"state": st} if st else None

    def close_block(self, block):
        self.closed.append(block)
        return None


class RecrewWorld(FakeWorld):
    """FakeWorld whose panes run what `procs` says (default claude)."""

    def __init__(self, blocks, procs=None):
        FakeWorld.__init__(self, blocks)
        self.procs = procs or {}

    def proc(self, block):
        return {"foreground": {"argv0": self.procs.get(block, "claude"), "name": "x"}}


class RecrewTest(TempHomeCase):
    CONFIG = {
        "project": "demo",
        "leader": {"agent": "claude"},
        "notes": "a key rex-crew doesn't know",
        "crew": [
            {"name": "dev", "agent": "claude", "role": "builds things", "x-mine": 1},
            {"name": "rev", "agent": "claude", "role": "reviews"},
            {"name": "docs", "agent": "claude", "role": "writes docs"},
            {"name": "old", "agent": "claude", "role": "retiring"},
        ],
    }

    def setUp(self):
        TempHomeCase.setUp(self)
        self.project = self.make_project(self.CONFIG)
        self.project.state["leader"] = {"block_id": "L"}
        for name, block in (("dev", "D"), ("rev", "R"), ("docs", "O"), ("old", "X")):
            self.project.state["crew"][name] = {"block_id": block, "session": "s-" + name,
                                                "agent": "claude"}
        self.project.save_state()
        self.addCleanup(setattr, rc.time, "sleep", rc.time.sleep)
        rc.time.sleep = lambda s: None

    def plan(self, **changes):
        crew = [{"name": "dev", "effort": "high"},          # idle: restarts now
                {"name": "rev", "model": "opus"},           # busy: restart pending
                {"name": "docs", "role": "writes and checks docs"},  # role only
                {"name": "qa", "agent": "codex", "role": "tests", "effort": "medium"}]
        plan = {"crew": crew}
        plan.update(changes)
        return plan

    def test_plan_keeps_what_it_doesnt_name(self):
        cfg, notes = rc.plan_config(self.project, self.plan())
        self.assertEqual(cfg["notes"], "a key rex-crew doesn't know")
        dev = cfg["crew"][0]
        self.assertEqual((dev["role"], dev["x-mine"], dev["effort"]),
                         ("builds things", 1, "high"))
        self.assertEqual([m["name"] for m in cfg["crew"]], ["dev", "rev", "docs", "qa"])
        self.assertEqual(notes, [])
        # null clears a key; the leader and defaults sections set or clear.
        self.project.config["crew"][0]["model"] = "sonnet"
        cfg, _ = rc.plan_config(self.project, {
            "crew": [{"name": "dev", "model": None}],
            "defaults": {"effort": "medium"}, "leader": {"effort": "low"}})
        self.assertNotIn("model", cfg["crew"][0])
        self.assertEqual((cfg["defaults"], cfg["leader"]["effort"]), ({"effort": "medium"}, "low"))
        cfg2, _ = rc.plan_config(rc.project_with_config(self.project, cfg),
                                 {"crew": [{"name": "dev"}], "defaults": {"effort": None}})
        self.assertNotIn("defaults", cfg2)

    def test_plan_refuses_mistakes_before_anything_changes(self):
        bad = [
            ({"crew": [{"name": "dev", "efort": "high"}]}, "unknown key"),
            ({"crew": [{"name": "dev"}, {"name": "dev"}]}, "twice"),
            ({"crew": [{"name": "leader"}]}, "bad member name"),
            ({"crew": [{"name": "dev", "effort": "huge"}]}, "takes effort"),
            ({"crew": [{"name": "dev", "args": "--x"}]}, "list of strings"),
            ({"crew": [{"name": "dev"}], "defaults": {"agent": "x"}}, "defaults takes"),
            ({"crew": [{"name": "dev", "agent": "nosuch"}]}, "nosuch"),
        ]
        for plan, msg in bad:
            with self.assertRaises(rc.CrewError) as e:
                rc.plan_config(self.project, plan)
            self.assertIn(msg, str(e.exception), plan)
        self.assertEqual(len(json.load(open(self.project.config_path))["crew"]), 4)

    def test_plan_notes_the_costliest_effort(self):
        _, notes = rc.plan_config(self.project, {"crew": [{"name": "dev", "effort": "max"}]})
        self.assertEqual(notes, ["dev runs at effort max, the costliest; keep it only if asked"])

    def test_diff(self):
        plan = self.plan()
        plan["crew"][0]["cwd"] = "sub"
        plan["leader"] = {"model": "opus"}
        cfg, _ = rc.plan_config(self.project, plan)
        d = rc.recrew_diff(self.project, cfg)
        self.assertEqual([a["name"] for a in d["added"]], ["qa"])
        self.assertEqual(d["added"][0]["effort"], ("medium", "member"))
        self.assertEqual(d["removed"], ["old"])
        dev, rev = d["changed"]
        self.assertEqual(dev["fields"]["effort"], [None, "high"])
        self.assertTrue(dev["fresh"])  # its folder changed: a session begun elsewhere
        self.assertEqual(dev["cd"], os.path.join(self.project.root, "sub"))
        self.assertEqual((rev["fields"], rev["fresh"]), ({"model": [None, "opus"]}, False))
        self.assertEqual(d["role"], [{"name": "docs", "role": ["writes docs",
                                                                "writes and checks docs"]}])
        self.assertEqual(d["leader"], {"model": [None, "opus"]})
        # A crew default reaches every member that doesn't set its own.
        cfg, _ = rc.plan_config(self.project, {"crew": [{"name": "dev"}, {"name": "rev",
                                                                          "effort": "low"}],
                                               "defaults": {"effort": "medium"}})
        d = rc.recrew_diff(self.project, cfg)
        self.assertEqual([(c["name"], c["fields"]) for c in d["changed"]],
                         [("dev", {"effort": [None, "medium"]}),
                          ("rev", {"effort": [None, "low"]})])

    def apply(self, plan, states, close=False, procs=None):
        rex = RecrewRex(states)
        world = RecrewWorld(["L", "D", "R", "O", "X"], procs)
        with self.project.lock():
            cfg, _ = rc.plan_config(self.project, plan)
            d = rc.recrew_diff(self.project, cfg)
            with mock_attr(rc, "learn_session", lambda *a: False), \
                    mock_attr(rc, "stop_agent", lambda *a: True), \
                    mock_attr(rc, "open_new_members", lambda r, p, w, names: (names, names, [])):
                res = rc.apply_recrew(rex, self.project, world, cfg, d, close=close)
            self.project.save_state()
        return rex, res

    def test_apply_restarts_the_idle_and_leaves_the_busy(self):
        rc.log_message(self.project, {"id": "m1", "from": "dev", "to": "old",
                                      "text": "please look at x", "status": "pending"})
        rex, res = self.apply(self.plan(), {"D": "idle", "R": "working", "O": "idle",
                                            "X": "idle"})
        saved = json.load(open(self.project.config_path))
        self.assertEqual(saved["notes"], "a key rex-crew doesn't know")
        self.assertEqual([m["name"] for m in saved["crew"]], ["dev", "rev", "docs", "qa"])
        # dev: idle, restarted with its session resumed and the new effort.
        self.assertEqual([(r["name"], r["fresh"]) for r in res["restarted"]], [("dev", False)])
        typed = [t for b, t in rex.typed if b == "D"]
        self.assertEqual(len(typed), 1)
        self.assertIn("--resume s-dev", typed[0])
        self.assertIn("--effort high", typed[0])
        # rev: working, left as pending.
        self.assertEqual(res["pending"], [{"name": "rev", "action": "restart",
                                           "state": "working"}])
        self.assertNotIn("R", [b for b, _ in rex.typed])
        self.assertEqual(self.project.state["recrew_pending"]["rev"]["action"], "restart")
        # docs: told, not restarted.
        self.assertEqual([n for n, _ in res["tell"]], ["docs"])
        self.assertIn("writes and checks docs", res["tell"][0][1])
        self.assertNotIn("O", [b for b, _ in rex.typed + rex.keys])
        # qa: opened.
        self.assertEqual(res["opened"], ["qa"])
        # old: removed; without --close the pane stays; its message is kept, reported.
        self.assertEqual(rex.closed, [])
        self.assertEqual(res["left_open"][0]["name"], "old")
        self.assertNotIn("old", self.project.state["crew"])
        self.assertEqual(res["orphaned"], [{"to": "old", "id": "m1", "from": "dev",
                                            "text": "please look at x"}])
        entry = [e for e in rc.read_log(self.project) if e.get("id") == "m1"][0]
        self.assertEqual(entry["status"], "orphaned")

        # rev goes idle: --apply-pending (or the relay) restarts it.
        rex.states["R"] = "done"
        with self.project.lock():
            with mock_attr(rc, "learn_session", lambda *a: False), \
                    mock_attr(rc, "stop_agent", lambda *a: True):
                done, waiting, tell = rc.apply_recrew_pending(
                    rex, self.project, RecrewWorld(["L", "D", "R", "O"]))
            self.project.save_state()
        self.assertEqual([(d["name"], d["action"]) for d in done], [("rev", "restart")])
        self.assertEqual((waiting, tell), ([], []))
        typed = [t for b, t in rex.typed if b == "R"]
        self.assertIn("--resume s-rev", typed[0])
        self.assertIn("--model opus", typed[0])
        self.assertNotIn("recrew_pending", self.project.state)

    def test_close_removed_members_only_when_idle(self):
        rex, res = self.apply({"crew": [{"name": "dev"}, {"name": "rev"}]},
                              {"D": "idle", "R": "idle", "O": "idle", "X": "working"},
                              close=True)
        self.assertEqual((rex.closed, res["closed"]), (["O"], ["docs"]))
        self.assertEqual(res["pending"], [{"name": "old", "action": "close",
                                           "state": "working"}])
        self.assertEqual(self.project.state["crew"]["old"]["block_id"], "X")  # until it closes
        rex.states["X"] = "idle"
        with self.project.lock():
            done, waiting, _ = rc.apply_recrew_pending(rex, self.project,
                                                       RecrewWorld(["L", "D", "R", "X"]))
            self.project.save_state()
        self.assertEqual(done, [{"name": "old", "action": "close"}])
        self.assertEqual(rex.closed, ["O", "X"])
        self.assertNotIn("old", self.project.state["crew"])

    def test_an_agent_change_starts_a_new_session(self):
        rex, res = self.apply({"crew": [{"name": "dev", "agent": "codex"}, {"name": "rev"},
                                        {"name": "docs"}, {"name": "old"}]},
                              {"D": "done"})
        self.assertEqual([(r["name"], r["fresh"]) for r in res["restarted"]], [("dev", True)])
        typed = [t for b, t in rex.typed if b == "D"][0]
        self.assertTrue(typed.startswith("codex"), typed)
        self.assertNotIn("s-dev", typed)

    def test_a_busy_agent_change_forgets_the_old_session_at_once(self):
        rex, res = self.apply({"crew": [{"name": "dev", "agent": "codex"}, {"name": "rev"},
                                        {"name": "docs"}, {"name": "old"}]},
                              {"D": "blocked"})
        self.assertEqual(res["pending"][0]["state"], "blocked")
        self.assertNotIn("session", self.project.state["crew"]["dev"])
        # Even if the old session comes back (the relay learns it from the old
        # agent) and `up` starts the pane, the other agent's session isn't resumed.
        slot = {"session": "s-dev", "agent": "claude", "block_id": "D"}
        argv = rc.agent_argv(self.project, self.project.member("dev"), slot)
        self.assertNotIn("s-dev", argv)
        self.assertEqual(slot["agent"], "codex")

    def test_a_shell_pane_starts_with_the_new_settings(self):
        rex, res = self.apply({"crew": [{"name": "dev", "effort": "low"}, {"name": "rev"},
                                        {"name": "docs"}, {"name": "old"}]},
                              {}, procs={"D": "zsh"})
        self.assertEqual([r["name"] for r in res["restarted"]], ["dev"])
        self.assertIn("--effort low", [t for b, t in rex.typed if b == "D"][0])

    def test_without_rex_only_the_config_changes(self):
        with self.project.lock():
            cfg, _ = rc.plan_config(self.project, self.plan())
            d = rc.recrew_diff(self.project, cfg)
            res = rc.apply_recrew(None, self.project, None, cfg, d)
            self.project.save_state()
        self.assertEqual(len(json.load(open(self.project.config_path))["crew"]), 4)
        self.assertEqual(sorted(self.project.state["recrew_pending"]), ["dev", "rev"])
        self.assertIn("Rex is out of reach", res["notes"][0])

    def cli(self, *argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()

        def no_rex():
            raise rc.CrewError("Rex isn't running")
        with mock_attr(rc, "Rex", no_rex), mock_attr(sys, "stdin", io.StringIO(stdin or "")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(["-p", self.project.root] + list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_changes_nothing(self):
        before = open(self.project.config_path).read()
        code, out, err = self.cli("recrew", "--plan", "-", "--dry-run",
                                  stdin=json.dumps(self.plan()))
        self.assertEqual(code, 0, err)
        self.assertEqual(open(self.project.config_path).read(), before)
        self.assertIn("re-crew demo (dry run; nothing changed):", out)
        self.assertRegex(out, r"\+ qa\s+codex\s+effort medium \(member\)")
        self.assertRegex(out, r"- old\s+removed")
        self.assertRegex(out, r"~ dev\s+effort - -> high; restart pending \(now unknown\), "
                              r"session resumed")
        self.assertRegex(out, r"r docs\s+role: writes docs -> writes and checks docs; told")
        code, out, _ = self.cli("recrew", "--plan", "-", "--dry-run", "--json",
                                stdin=json.dumps(self.plan()))
        self.assertEqual(json.loads(out)["diff"]["removed"], ["old"])

    def test_cli_without_rex_writes_the_config(self):
        path = os.path.join(self.project.root, "plan.json")
        json.dump(self.plan(), open(path, "w"))
        code, out, err = self.cli("recrew", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual([m["name"] for m in json.load(open(self.project.config_path))["crew"]],
                         ["dev", "rev", "docs", "qa"])
        self.assertIn("Rex is out of reach", out)
        code, out, err = self.cli("recrew", "--plan", "-", stdin="not json")
        self.assertEqual(code, 1)
        self.assertIn("not valid JSON", err)

    def shell_project(self):
        cfg = json.loads(json.dumps(self.CONFIG))
        cfg["crew"].append({"name": "term", "agent": "shell", "role": "runs `make`"})
        self.project = self.make_project(cfg)
        self.project.state["leader"] = {"block_id": "L"}
        for name, block in (("dev", "D"), ("rev", "R"), ("docs", "O"), ("old", "X")):
            self.project.state["crew"][name] = {"block_id": block, "agent": "claude"}
        # A shell pane's slot records no agent: launch never starts one there.
        self.project.state["crew"]["term"] = {"block_id": "T"}
        self.project.save_state()

    def test_a_plain_shell_member_is_never_typed_into(self):
        self.shell_project()
        crew = [{"name": n} for n in ("dev", "rev", "docs", "old")]
        # A role with backticks and $(...): told to an agent it would be text;
        # typed into a shell it would run. The crew default effort doesn't
        # concern a shell either.
        plan = {"crew": crew + [{"name": "term", "role": "`touch /tmp/x` $(id)", "cwd": "sub"}],
                "defaults": {"effort": "high"}}
        rex = RecrewRex({"D": "idle", "R": "idle", "O": "idle", "X": "idle"})
        world = RecrewWorld(["L", "D", "R", "O", "X", "T"], {"T": "zsh"})
        with self.project.lock():
            cfg, _ = rc.plan_config(self.project, plan)
            d = rc.recrew_diff(self.project, cfg)
            self.assertEqual([c["name"] for c in d["changed"]], ["dev", "rev", "docs", "old",
                                                                 "term"])
            self.assertEqual(set(d["changed"][-1]["fields"]), {"cwd"})  # not the effort
            with mock_attr(rc, "learn_session", lambda *a: False), \
                    mock_attr(rc, "stop_agent", lambda *a: True):
                res = rc.apply_recrew(rex, self.project, world, cfg, d)
        self.assertNotIn("T", [b for b, _ in rex.typed + rex.pastes + rex.keys])
        self.assertNotIn("term", [n for n, _ in res["tell"]])
        self.assertTrue(any("term is a plain shell pane" in n for n in res["notes"]))
        # A shell pane busy with a command isn't ready for anything.
        world.procs["T"] = "make"
        self.assertEqual(rc.recrew_state(rex, world, self.project, "term"), "working")
        world.procs["T"] = "zsh"
        self.assertEqual(rc.recrew_state(rex, world, self.project, "term"), "shell")
        # Role only: no message either.
        with self.project.lock():
            cfg, _ = rc.plan_config(self.project, {"crew": crew + [{"name": "term",
                                                                     "role": "$(id)"}]})
            d = rc.recrew_diff(self.project, cfg)
            res = rc.apply_recrew(rex, self.project, world, cfg, d)
        self.assertEqual(res["tell"], [])
        lines = "\n".join(rc.recrew_lines(self.project, d, {}, [], True))
        self.assertIn("a plain shell pane: no message", lines)

    def to_shell(self, states, procs=None):
        """Re-crew dev (claude) into a plain shell pane; (rex, res, dry-run text)."""
        crew = [{"name": "dev", "agent": "shell"}] + [{"name": n} for n in ("rev", "docs", "old")]
        rex = RecrewRex(states)
        world = RecrewWorld(["L", "D", "R", "O", "X"], procs)
        stopped = []
        with self.project.lock():
            cfg, _ = rc.plan_config(self.project, {"crew": crew})
            d = rc.recrew_diff(self.project, cfg)
            dry = {n: rc.recrew_state(rex, world, self.project, n) for n in ["dev"]}
            text = "\n".join(rc.recrew_lines(self.project, d, dry, [], True))
            with mock_attr(rc, "learn_session", lambda *a: False), \
                    mock_attr(rc, "stop_agent", lambda r, b, p: stopped.append(b) or True):
                res = rc.apply_recrew(rex, self.project, world, cfg, d)
            self.project.save_state()
        res["_stopped_blocks"] = stopped
        res["_dry"] = dry
        return rex, world, res, text

    def test_an_agent_made_a_shell_is_stopped_once_idle(self):
        rex, world, res, text = self.to_shell({"D": "idle"})
        self.assertIn("its agent stops now, then it stays a plain shell", text)
        self.assertEqual(res["stopped"], ["dev"])
        self.assertEqual(res["_stopped_blocks"], ["D"])
        self.assertEqual(res["pending"], [])
        self.assertNotIn("D", [b for b, _ in rex.typed + rex.pastes])  # nothing typed
        slot = self.project.slot("dev")
        self.assertEqual(slot["agent"], "shell")
        self.assertNotIn("session", slot)
        # From now on it's a plain shell pane like any other.
        self.assertIsNone(rc.old_agent_in_pane(self.project, "dev"))
        world.procs["D"] = "make"
        self.assertEqual(rc.recrew_state(rex, world, self.project, "dev"), "working")

    def test_a_busy_agent_made_a_shell_stops_later(self):
        rex, world, res, text = self.to_shell({"D": "working"})
        self.assertEqual(res["_dry"], {"dev": "working"})
        self.assertIn("its agent stops once idle (now working)", text)
        self.assertEqual(res["pending"], [{"name": "dev", "action": "restart", "state": "working"}])
        # The apply judges the pane as the dry run did.
        self.assertEqual(rc.recrew_state(rex, world, self.project, "dev"), "working")
        rex.states["D"] = "idle"
        stopped = []
        with self.project.lock(), mock_attr(rc, "learn_session", lambda *a: False), \
                mock_attr(rc, "stop_agent", lambda r, b, p: stopped.append(b) or True):
            done, waiting, tell = rc.apply_recrew_pending(rex, self.project, world)
        self.assertEqual((done, waiting, tell), ([{"name": "dev", "action": "stop"}], [], []))
        self.assertEqual(stopped, ["D"])
        self.assertEqual(rc.recrew_done_text(done[0]), "stopped the old agent of dev")
        self.assertEqual(rc.recrew_done_text({"name": "dev", "action": "exited"}),
                         "the old agent of dev has exited")

    def test_a_pane_that_reports_nothing_is_left_to_the_user(self):
        # The old agent reports no state (or something else runs there now).
        rex, world, res, text = self.to_shell({}, procs={"D": "vim"})
        self.assertIn("reports no state: stop it yourself", text)
        self.assertEqual(res["pending"], [{"name": "dev", "action": "restart", "state": "unknown"}])
        self.assertTrue(any("stop it yourself" in n for n in res["notes"]))
        self.assertEqual(res["_stopped_blocks"], [])
        # Once the user stops it, the pane is a shell and the entry clears.
        world.procs["D"] = "zsh"
        with self.project.lock():
            done, waiting, _ = rc.apply_recrew_pending(rex, self.project, world)
        self.assertEqual((done, waiting), ([{"name": "dev", "action": "exited"}], []))
        self.assertEqual(self.project.slot("dev")["agent"], "shell")
        # An agent the user starts there later is theirs: never stopped.
        world.procs["D"], rex.states["D"] = "claude", "idle"
        self.assertEqual(rc.recrew_state(rex, world, self.project, "dev"), "working")
        self.assertNotIn("recrew_pending", self.project.state)

    def test_a_member_made_a_shell_drops_its_agents_settings(self):
        self.project.config["crew"][0].update(effort="high", model="opus", args=["--x"])
        cfg, notes = rc.plan_config(self.project, {"crew": [{"name": "dev", "agent": "shell"}]})
        dev = cfg["crew"][0]
        self.assertEqual((dev["agent"], dev["role"], dev["x-mine"]), ("shell", "builds things", 1))
        for key in ("effort", "model", "args"):
            self.assertNotIn(key, dev)
        self.assertEqual(notes, ["dev is a plain shell pane now: its effort, model and args "
                                 "were dropped"])
        # Another agent keeps them.
        cfg, notes = rc.plan_config(self.project, {"crew": [{"name": "dev", "agent": "codex"}]})
        self.assertEqual(cfg["crew"][0]["model"], "opus")

    def test_an_agent_that_already_exited(self):
        rex, world, res, text = self.to_shell({}, procs={"D": "zsh"})
        self.assertIn("its agent has exited already", text)
        self.assertEqual((res["exited"], res["stopped"], res["_stopped_blocks"]),
                         (["dev"], [], []))

    def test_once_the_shell_prompt_is_seen_the_slot_forgets_the_agent(self):
        rex, world, res, text = self.to_shell({"D": "working"})
        self.assertEqual(rc.recrew_pending_label(self.project, "dev", "restart"), "agent stop")
        rows = rc.member_rows(rex, self.project, world)
        self.assertEqual([r["recrew_pending"] for r in rows if r["name"] == "dev"], ["agent stop"])
        # The agent exits; any look at the pane (a relay tick) sees the prompt.
        world.procs["D"] = "zsh"
        with self.project.lock():
            self.assertEqual(rc.recrew_state(rex, world, self.project, "dev"), "shell")
            self.project.save_state()  # as apply-pending and the relay do
        self.assertEqual(self.project.slot("dev")["agent"], "shell")
        self.assertIsNone(rc.old_agent_in_pane(self.project, "dev"))
        # The user starts an agent before the pending entry is handled: left alone.
        world.procs["D"], rex.states["D"] = "claude", "idle"
        stopped = []
        with self.project.lock(), mock_attr(rc, "stop_agent",
                                            lambda r, b, p: stopped.append(b) or True):
            done, waiting, _ = rc.apply_recrew_pending(rex, self.project, world)
        self.assertEqual((done, stopped), ([], []))
        self.assertEqual(waiting, [{"name": "dev", "action": "restart", "state": "working"}])

    def test_the_dry_run_says_will_be_dropped(self):
        self.project.config["crew"][0].update(effort="high")
        plan = {"crew": [{"name": "dev", "agent": "shell"}]}
        _, notes = rc.plan_config(self.project, plan, dry_run=True)
        self.assertEqual(notes, ["dev is a plain shell pane now: its effort will be dropped"])
        _, notes = rc.plan_config(self.project, plan)
        self.assertEqual(notes, ["dev is a plain shell pane now: its effort was dropped"])

    def test_plain_shell_members_show_no_effort_or_model(self):
        self.shell_project()
        self.project.config["defaults"] = {"effort": "medium", "model": "opus"}
        term = self.project.member("term")
        for key in ("effort", "model"):
            self.assertEqual(rc.effective_setting(self.project, term, key),
                             (None, "plain shell", None))
            self.assertEqual(rc.setting_text(*rc.effective_setting(self.project, term, key)), "-")
        line = [l for l in rc.settings_summary(self.project) if l.startswith("term")][0]
        self.assertTrue(line.rstrip().endswith("effort -, model -"), line)
        rows = rc.member_rows(RecrewRex({}), self.project,
                              RecrewWorld(["L", "D", "R", "O", "X", "T"], {"T": "zsh"}))
        row = [r for r in rows if r["name"] == "term"][0]
        self.assertEqual((row["effort"]["value"], row["model"]["value"]), (None, None))
        dev = [r for r in rows if r["name"] == "dev"][0]
        self.assertEqual(dev["effort"], {"value": "medium", "source": "defaults"})

    def test_a_setting_the_agent_doesnt_take_is_no_change(self):
        self.project.config["agents"] = {"oc": {"start": ["opencode"]}}  # no effort, no model
        self.project.config["crew"].append({"name": "helper", "agent": "oc"})
        self.project.state["crew"]["helper"] = {"block_id": "H", "agent": "oc"}
        self.project.save_config()
        self.project.save_state()
        crew = [{"name": n} for n in ("dev", "rev", "docs", "old", "helper")]
        cfg, _ = rc.plan_config(self.project, {"crew": crew, "defaults": {"effort": "medium",
                                                                          "model": "opus"}})
        d = rc.recrew_diff(self.project, cfg)
        self.assertEqual([c["name"] for c in d["changed"]], ["dev", "rev", "docs", "old"])
        self.assertIn("helper", d["same"])
        new = rc.project_with_config(self.project, cfg)
        helper = new.member("helper")
        self.assertEqual(rc.effective_setting(new, helper, "effort"), (None, "not taken", None))
        self.assertEqual(rc.setting_text(*rc.effective_setting(new, helper, "model")), "-")
        self.assertEqual(rc.effective_setting(new, new.member("dev"), "effort")[:2],
                         ("medium", "defaults"))
        lines = "\n".join(rc.recrew_lines(new, d, {}, [], True))
        self.assertIn("= helper       unchanged", lines)

    def recrew_cli(self, window):
        plan = os.path.join(self.home, "plan.json")
        with open(plan, "w") as f:
            json.dump({"crew": [{"name": n} for n in ("dev", "rev", "docs", "old")],
                       "leader": {"effort": "low"}}, f)
        relays = []
        out = io.StringIO()
        with mock_attr(rc, "Rex", lambda: RecrewRex({})), \
                mock_attr(rc, "World", lambda rex: RecrewWorld(["L", "D", "R", "O", "X"])), \
                mock_attr(rc, "project_window", lambda project, world: window), \
                mock_attr(rc, "ensure_relay", lambda project, rex_bin=None: relays.append(project.name)), \
                mock_attr(rc, "caller_identity", lambda project: "user"), \
                contextlib.redirect_stdout(out):
            rc.main(["-p", self.project.root, "recrew", "--plan", plan])
        return relays, out.getvalue()

    def test_no_relay_after_a_recrew_without_a_tab(self):
        relays, out = self.recrew_cli(None)
        self.assertEqual(relays, [])
        self.assertIn("re-crew demo", out)
        relays, _ = self.recrew_cli(("session:1", "window:1"))
        self.assertEqual(relays, ["demo"])

    def test_status_marks_a_setting_that_waits_for_a_restart(self):
        slot = self.project.slot("dev")
        argv = rc.agent_argv(self.project, self.project.member("dev"), slot)
        self.assertTrue(argv)
        self.assertEqual(slot["launched"], {"effort": None, "model": None})
        self.project.config["leader"]["effort"] = "medium"
        self.project.config["crew"][0]["effort"] = "high"   # dev, after a re-crew
        self.project.config["crew"][1]["effort"] = "low"    # rev: running with --effort low
        self.project.state["crew"]["rev"].pop("launched", None)
        rex, world = RecrewRex({}), RecrewWorld(["L", "D", "R", "O", "X"])
        commands = {"R": "claude --resume s-rev --effort low -n demo/rev"}
        world.proc = lambda block: {"foreground": {"argv0": "claude", "name": "x", "pid": block}}
        with mock_attr(rc, "process_command", lambda pid: commands.get(pid, "claude")), \
                mock_attr(rc, "agent_own_default", lambda project, member, key: (
                    ("xhigh", "~/.claude/settings.json") if key == "effort" else (None, None))):
            rows = {r["name"]: r for r in rc.member_rows(rex, self.project, world)}
        # The leader started before rex-crew recorded it, without --effort: the
        # agent's own default, xhigh.
        self.assertEqual(rows["leader"]["effort"]["running"], "xhigh")
        self.assertEqual(rc.setting_cell(rows["leader"]["effort"]), "medium, xhigh until restart")
        self.assertEqual(rows["dev"]["effort"]["running"], None)   # recorded at launch
        self.assertEqual(rc.setting_cell(rows["dev"]["effort"]), "high, default until restart")
        self.assertNotIn("running", rows["rev"]["effort"])         # --effort low, as set
        self.assertEqual(rc.setting_cell(rows["rev"]["effort"]), "low")
        self.assertNotIn("running", rows["docs"]["effort"])        # xhigh either way
        self.assertNotIn("running", rows["leader"]["model"])

    def test_status_reads_each_command_line_once_and_keeps_it(self):
        for name in ("dev", "rev", "docs", "old"):
            self.project.state["crew"][name].pop("launched", None)
        self.project.state["leader"].pop("launched", None)
        self.project.save_state()
        self.project.config["crew"][0]["effort"] = "high"
        rex, world = RecrewRex({}), RecrewWorld(["L", "D", "R", "O", "X"])
        pids = {"L": 10, "D": 11, "R": 12, "O": 13, "X": 14}
        world.proc = lambda block: {"foreground": {"argv0": "claude", "name": "x",
                                                   "pid": pids[block]}}
        calls = []

        def ps(pid):
            calls.append(pid)
            return "claude --resume s --effort low" if pid == 11 else "claude --resume s"

        own = lambda project, member, key: ("xhigh", "~/.claude/settings.json") \
            if key == "effort" else (None, None)
        with mock_attr(rc, "process_command", ps), mock_attr(rc, "agent_own_default", own):
            learned = {}
            rows = {r["name"]: r for r in rc.member_rows(rex, self.project, world, learned)}
            self.assertEqual(sorted(calls), [10, 11, 12, 13, 14])  # one ps per member
            self.assertEqual(rc.setting_cell(rows["dev"]["effort"]), "high, low until restart")
            self.assertNotIn("running", rows["rev"]["effort"])
            rc.remember_launched(self.project, learned)
            saved = json.load(open(self.project.state_path))["crew"]["dev"]["launched"]
            self.assertEqual(saved, {"pid": 11, "effort": "low", "model": None})
            # The next look reads nothing: the records are kept.
            calls[:] = []
            learned = {}
            rows = {r["name"]: r for r in rc.member_rows(rex, self.project, world, learned)}
            self.assertEqual((calls, learned), ([], {}))
            self.assertEqual(rc.setting_cell(rows["dev"]["effort"]), "high, low until restart")
            # Restarted by hand (a new pid): read again.
            pids["D"] = 21
            learned = {}
            rc.member_rows(rex, self.project, world, learned)
            self.assertEqual((calls, list(learned)), ([21], ["dev"]))

    def test_a_launch_record_gets_its_pid_at_the_first_look(self):
        slot = self.project.slot("dev")
        rc.agent_argv(self.project, self.project.member("dev"), slot)
        proc = {"foreground": {"pid": 42}}
        with mock_attr(rc, "process_command", lambda pid: self.fail("read")):
            rec, new = rc.launched_record(self.project, self.project.member("dev"), slot, proc)
        self.assertEqual((rec, new), ({"effort": None, "model": None, "pid": 42}, True))
        slot["launched"] = rec
        with mock_attr(rc, "process_command", lambda pid: self.fail("read")):
            self.assertEqual(rc.launched_record(self.project, self.project.member("dev"), slot,
                                                proc), (rec, False))
        # No pid and nothing recorded: nothing to say.
        slot.pop("launched")
        self.assertEqual(rc.launched_record(self.project, self.project.member("dev"), slot,
                                            {"foreground": {}}), (None, False))

    def test_remember_launched_skips_a_pane_that_moved(self):
        rc.remember_launched(self.project, {"dev": ("OTHER", {"pid": 1, "effort": "low"}),
                                            "rev": ("R", {"pid": 2, "effort": "low"})})
        state = json.load(open(self.project.state_path))["crew"]
        self.assertNotIn("launched", state["dev"])
        self.assertEqual(state["rev"]["launched"], {"pid": 2, "effort": "low"})

    def test_flag_values(self):
        self.assertEqual(rc.flag_value("claude --effort high -n x", ["--effort"]), "high")
        self.assertEqual(rc.flag_value("claude --effort=max", ["--effort"]), "max")
        self.assertEqual(rc.flag_value('codex -c model_reasoning_effort="low" resume',
                                       ["model_reasoning_effort"]), "low")
        self.assertIsNone(rc.flag_value("claude --resume x", ["--effort"]))

    def test_settings_files_that_arent_utf8_dont_break_anything(self):
        claude_dir = os.environ["CLAUDE_CONFIG_DIR"]
        os.makedirs(claude_dir)
        with open(os.path.join(claude_dir, "settings.json"), "wb") as f:
            f.write(b'{"effortLevel": "\xff\xfe"}')
        codex = os.environ["CODEX_HOME"]
        os.makedirs(codex)
        with open(os.path.join(codex, "config.toml"), "wb") as f:
            f.write(b'model_reasoning_effort = "high"\n# \xff\xfe\n')
        self.assertEqual(rc.effective_setting(self.project, self.project.member("dev"),
                                              "effort")[:2], (None, "agent default"))
        self.assertTrue(rc.settings_summary(self.project))
        self.project.config["crew"][0]["agent"] = "codex"
        self.assertEqual(rc.effective_setting(self.project, self.project.member("dev"),
                                              "effort")[:2], ("high", "user default"))

    def test_a_removed_member_can_still_report(self):
        self.apply({"crew": [{"name": "dev"}, {"name": "rev"}, {"name": "docs"}]},
                   {"X": "working"})
        self.assertIn("old", self.project.state["recrew_removed"])
        rc.write_outbox(self.project, "old", ["leader"], "finished x before I left")
        rc.write_outbox(self.project, "old", ["dev"], "over to you")
        rc.write_outbox(self.project, "dev", ["old"], "thanks")
        rc.write_outbox(self.project, "stranger", ["leader"], "hi")
        with self.project.lock():
            rc.process_outbox(RecrewRex({}), self.project, RecrewWorld(["L", "D"]))
        mail = rc.read_mail(self.project)
        self.assertEqual([(m["from"], m["text"]) for m in mail],
                         [("old (removed)", "finished x before I left")])
        log = {(e["from"], e["to"]): e for e in rc.read_log(self.project)}
        self.assertEqual(log[("old", "dev")]["status"], "rejected")
        self.assertIn("left the crew", log[("old", "dev")]["reason"])
        self.assertEqual(log[("dev", "old")]["status"], "orphaned")
        self.assertEqual(log[("stranger", "leader")]["status"], "rejected")

    def test_one_failing_pending_member_doesnt_restart_the_others_again(self):
        self.project.state["recrew_pending"] = {
            "dev": {"action": "restart", "fresh": False},
            "rev": {"action": "restart", "fresh": False}}
        self.project.save_state()
        rex = RecrewRex({"D": "idle", "R": "idle"})
        real = rc.recrew_restart

        def restart(rex_, project, world, member, fresh=False, cd=None):
            if member["name"] == "rev":
                raise RuntimeError("boom")
            return real(rex_, project, world, member, fresh, cd)
        with self.project.lock():
            with mock_attr(rc, "recrew_restart", restart), \
                    mock_attr(rc, "learn_session", lambda *a: False), \
                    mock_attr(rc, "stop_agent", lambda *a: True):
                done, waiting, _ = rc.apply_recrew_pending(rex, self.project,
                                                           RecrewWorld(["L", "D", "R"]))
        self.assertEqual([d["name"] for d in done], ["dev"])
        self.assertEqual(waiting, [{"name": "rev", "action": "restart",
                                    "state": "failed: boom"}])
        on_disk = json.load(open(self.project.state_path))
        self.assertEqual(list(on_disk["recrew_pending"]), ["rev"])  # dev is saved as done

    def test_the_plan_goes_onto_the_config_as_it_is_now(self):
        path = os.path.join(self.project.root, "plan.json")
        json.dump({"crew": [{"name": "dev"}]}, open(path, "w"))
        real = rc.read_plan

        def late_write(p):
            cfg = json.load(open(self.project.config_path))
            cfg["late"] = "written meanwhile"
            json.dump(cfg, open(self.project.config_path, "w"))
            return real(p)
        with mock_attr(rc, "read_plan", late_write):
            code, out, err = self.cli("recrew", "--plan", path)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.load(open(self.project.config_path))["late"], "written meanwhile")

    def test_status_and_config_show_where_settings_come_from(self):
        claude_dir = os.environ["CLAUDE_CONFIG_DIR"]
        os.makedirs(claude_dir)
        json.dump({"effortLevel": "xhigh"}, open(os.path.join(claude_dir, "settings.json"), "w"))
        self.project.config["crew"][1]["effort"] = "low"
        self.project.config["defaults"] = {"model": {"claude": "sonnet"}}
        self.assertEqual(rc.effective_setting(self.project, self.project.member("dev"),
                                              "effort")[:2], ("xhigh", "user default"))
        self.assertEqual(rc.effective_setting(self.project, self.project.member("rev"),
                                              "effort")[:2], ("low", "member"))
        self.assertEqual(rc.effective_setting(self.project, self.project.member("dev"),
                                              "model")[:2], ("sonnet", "defaults"))
        self.assertEqual(rc.effective_setting(self.project, self.project.leader_cfg(),
                                              "model")[:2], (None, "agent default"))
        summary = "\n".join(rc.settings_summary(self.project))
        self.assertRegex(summary, r"dev\s+claude\s+effort xhigh \(from .*settings\.json\)")


# ---------------------------------------------------------------------------
# Homebrew installs


PKGSHARE = ("rex", "skills", ".claude-plugin", ".codex-plugin", ".agents", "rex-plugin.toml",
            "install.sh", "README.md")


def make_keg(prefix, version, root=ROOT, opt=True):
    """A Homebrew keg of this checkout as the formula installs it, in
    prefix/Cellar/rex-crew/VERSION; opt/rex-crew points at it if opt.
    Returns the keg's bin/rex-crew."""
    keg = os.path.join(prefix, "Cellar", "rex-crew", version)
    share = os.path.join(keg, "share", "rex-crew")
    os.makedirs(os.path.join(keg, "bin"))
    os.makedirs(share)
    shutil.copy2(os.path.join(root, "bin", "rex-crew"), os.path.join(keg, "bin", "rex-crew"))
    for part in PKGSHARE:
        src = os.path.join(root, part)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(share, part))
        elif os.path.exists(src):
            shutil.copy2(src, os.path.join(share, part))
    os.makedirs(os.path.join(prefix, "opt"), exist_ok=True)
    os.makedirs(os.path.join(prefix, "bin"), exist_ok=True)
    if opt:
        link = os.path.join(prefix, "opt", "rex-crew")
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(os.path.join("..", "Cellar", "rex-crew", version), link)
        bin_link = os.path.join(prefix, "bin", "rex-crew")
        if os.path.lexists(bin_link):
            os.remove(bin_link)
        os.symlink(os.path.join("..", "Cellar", "rex-crew", version, "bin", "rex-crew"), bin_link)
    return os.path.join(keg, "bin", "rex-crew")


def load_script(path, name):
    """bin/rex-crew loaded from another place (a keg), as its own module."""
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.rex_hosts = _unmocked("rex_hosts")
    mod.refresh_in_background = _unmocked("refresh_in_background")
    return mod


STUB_BREW = r"""#!/bin/sh
# Stand-in brew: logs its arguments; `outdated` prints $STUB_BREW_OUTDATED;
# `upgrade` points opt/rex-crew at $STUB_BREW_NEW (a keg made beforehand).
printf '%s\n' "$*" >> "$STUB_BREW_LOG"
case $1 in
    update) exit ${STUB_BREW_UPDATE_EXIT:-0} ;;
    outdated)
        if [ -n "${STUB_BREW_OUTDATED:-}" ]; then
            printf '%s\n' "$STUB_BREW_OUTDATED"
        else
            printf '%s\n' '{"formulae":[],"casks":[]}'
        fi ;;
    upgrade)
        [ -n "$STUB_BREW_FAIL" ] && { echo "Error: no bottle" >&2; exit 1; }
        prefix=$(cd "$(dirname "$0")/.." && pwd -P)
        rm -f "$prefix/opt/rex-crew"
        ln -s "../Cellar/rex-crew/$STUB_BREW_NEW" "$prefix/opt/rex-crew" ;;
esac
"""


class BrewTest(TempHomeCase):
    def setUp(self):
        TempHomeCase.setUp(self)
        self.prefix = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-brew-"))
        self.addCleanup(shutil.rmtree, self.prefix, True)
        self.script = make_keg(self.prefix, "1.0.0")
        self.opt = os.path.join(self.prefix, "opt", "rex-crew")
        self.share = os.path.join(self.opt, "share", "rex-crew")
        self.log = os.path.join(self.prefix, "brew.log")
        with open(os.path.join(self.prefix, "bin", "brew"), "w") as f:
            f.write(STUB_BREW)
        os.chmod(os.path.join(self.prefix, "bin", "brew"), 0o755)
        self.saved_env = {k: os.environ.get(k) for k in (
            "STUB_BREW_LOG", "STUB_BREW_OUTDATED", "STUB_BREW_NEW", "STUB_BREW_FAIL", "PATH")}
        self.addCleanup(self.restore_env)
        os.environ["STUB_BREW_LOG"] = self.log

    def restore_env(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def keg_module(self):
        return load_script(self.script, "rex_crew_keg_%d" % id(self))

    def brew_calls(self):
        try:
            with open(self.log) as f:
                return f.read().splitlines()
        except OSError:
            return []

    def test_finds_the_keg_and_writes_only_opt_paths(self):
        info = rc.brew_keg(self.script)
        self.assertEqual((info["prefix"], info["version"]), (self.prefix, "1.0.0"))
        self.assertEqual(info["share"], self.share)
        self.assertEqual(info["bin"], os.path.join(self.opt, "bin", "rex-crew"))
        self.assertIsNone(rc.brew_keg(os.path.join(ROOT, "bin", "rex-crew")))  # a checkout
        mod = self.keg_module()
        self.assertEqual(mod.package_root(), self.share)
        self.assertEqual(mod.rex_lua_dir(), os.path.join(self.share, "rex"))
        self.assertEqual(mod.stable_script(), info["bin"])
        self.assertEqual(mod.CodeWatch().path, info["bin"])
        self.assertNotIn("Cellar", mod.opencode_cli_config())
        self.assertIn(os.path.join(self.share, "rex", "opencode"), mod.opencode_cli_config())
        lines = "\n".join(mod.rex_loader_lines(mod.rex_lua_dir(), None, "rex"))
        self.assertIn(os.path.join(self.share, "rex") + "/?.lua;", lines)
        self.assertNotIn("Cellar", lines)
        with mock_env({"PATH": "/nowhere"}):
            self.assertEqual(mod.cli_name(), shlex.quote(info["bin"]))

    def test_without_opt_the_keg_itself(self):
        os.remove(self.opt)
        info = rc.brew_keg(self.script)
        self.assertEqual(info["share"], os.path.join(info["keg"], "share", "rex-crew"))

    def test_relay_notices_a_brew_upgrade(self):
        make_keg(self.prefix, "1.1.0", opt=False)
        with open(os.path.join(self.prefix, "Cellar", "rex-crew", "1.1.0", "bin",
                               "rex-crew"), "a") as f:
            f.write("\n# 1.1.0\n")
        mod = self.keg_module()
        watch = mod.CodeWatch()
        said = []
        self.assertFalse(watch.changed(said.append))
        os.remove(self.opt)
        os.symlink(os.path.join("..", "Cellar", "rex-crew", "1.1.0"), self.opt)
        self.assertFalse(watch.changed(said.append))  # settling
        self.assertTrue(watch.changed(said.append), said)
        # and it comes back by the opt path, never the versioned one
        calls = []
        with mock_attr(mod.os, "execv", lambda exe, argv: calls.append(argv)), \
                mock_attr(mod.sys, "argv", [self.script, "-p", "x", "relay"]):
            mod.restart_relay(io.StringIO(), lambda text: None)
        self.assertEqual(calls[0][1:], [os.path.join(self.opt, "bin", "rex-crew"),
                                        "-p", "x", "relay"])

    def update(self, mod, **kw):
        after = []
        with mock_attr(mod, "find_rex", lambda: (_ for _ in ()).throw(mod.CrewError("no rex"))), \
                mock_attr(mod, "after_update", lambda *a, **k: after.append(a)):
            res = mod.update_here(**kw)
        return res, after

    def test_update_up_to_date(self):
        res, after = self.update(self.keg_module())
        self.assertEqual((res["status"], res["install"], res["old_version"]),
                         ("up to date", "homebrew", "1.0.0"))
        self.assertEqual(self.brew_calls(), ["update --quiet", "outdated --json=v2 rex-crew"])
        self.assertEqual(after, [])
        self.assertEqual(rc.update_summary(res)[0], "rex-crew 1.0.0 (Homebrew) is up to date")

    def outdated(self, new):
        os.environ["STUB_BREW_OUTDATED"] = json.dumps({"formulae": [
            {"name": "rex-crew", "installed_versions": ["1.0.0"], "current_version": new}],
            "casks": []})

    def test_update_check_runs_brew_outdated_only(self):
        self.outdated("1.1.0")
        res, after = self.update(self.keg_module(), check=True)
        self.assertEqual((res["status"], res["old_version"], res["new_version"]),
                         ("would update", "1.0.0", "1.1.0"))
        self.assertNotIn("upgrade rex-crew", self.brew_calls())
        self.assertEqual(rc.update_summary(res)[0], "rex-crew would update (Homebrew): "
                                                    "1.0.0 -> 1.1.0")

    def test_update_upgrades_then_does_the_rest(self):
        make_keg(self.prefix, "1.1.0", opt=False)
        skill = os.path.join(self.prefix, "Cellar", "rex-crew", "1.1.0", "share", "rex-crew",
                             "skills", "crew-lead", "SKILL.md")
        with open(skill, "a") as f:
            f.write("\nnew\n")
        self.outdated("1.1.0")
        os.environ["STUB_BREW_NEW"] = "1.1.0"
        res, after = self.update(self.keg_module())
        self.assertEqual(self.brew_calls(), ["update --quiet", "outdated --json=v2 rex-crew",
                                             "upgrade rex-crew"])
        self.assertEqual((res["status"], res["old_version"], res["new_version"]),
                         ("updated", "1.0.0", "1.1.0"))
        (args,) = after
        self.assertEqual(args[1:4][:3], (self.share, True, True))  # root, new bin, new skills
        self.assertEqual(rc.update_summary(dict(res, reload={}))[0],
                         "rex-crew updated by Homebrew: 1.0.0 -> 1.1.0")

    def test_in_an_action_brew_steps_share_one_deadline(self):
        self.outdated("1.1.0")
        mod = self.keg_module()
        clock = [0.0]
        timeouts = []
        real = mod.run_brew

        def timed(brew_bin, argv, timeout):
            timeouts.append((argv[0], timeout))
            clock[0] += {"update": 30, "outdated": 25}.get(argv[0], 1)  # slow brew
            return real(brew_bin, argv, timeout)

        with mock_attr(mod, "run_brew", timed), mock_attr(mod.time, "monotonic", lambda: clock[0]):
            res, after = self.update(mod, reload_later=True)
        limits = mod.UPDATE_ACTION_LIMITS
        self.assertEqual(timeouts[0], ("update", limits["brew_update"]))
        self.assertEqual(timeouts[1], ("outdated", limits["brew"] - 30))
        self.assertEqual(timeouts[2], ("upgrade", limits["brew"] - 55))
        self.assertLessEqual(30 + 25 + timeouts[2][1], limits["brew"])
        # With brew past the deadline before upgrading: no upgrade started.
        clock[0], timeouts[:] = 0.0, []
        with mock_attr(mod, "run_brew", lambda b, argv, t: (
                timeouts.append(argv[0]), clock.__setitem__(0, clock[0] + 45),
                real(b, argv, t))[2]), \
                mock_attr(mod.time, "monotonic", lambda: clock[0]):
            res, after = self.update(mod, reload_later=True)
        self.assertEqual(timeouts, ["update", "outdated"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("run `rex-crew update` there", res["reason"])

    def test_action_limits_fit_crew_update(self):
        a = rc.UPDATE_ACTION_LIMITS
        after = a["plugin_list"] + 2 * a["plugin"] + a["relays"]
        self.assertLess(a["brew"] + after, 220)
        self.assertLess(a["fetch"] + after, 220)
        with open(os.path.join(ROOT, "rex", "rex_crew.lua")) as f:
            self.assertIn("crew(argv, 220, true)", f.read())

    def test_update_failure(self):
        self.outdated("1.1.0")
        os.environ["STUB_BREW_FAIL"] = "1"
        res, after = self.update(self.keg_module())
        self.assertEqual(res["status"], "failed")
        self.assertIn("Error: no bottle", res["reason"])
        self.assertEqual(after, [])

    def test_a_link_before_homebrews_on_path(self):
        local = os.path.join(self.home, "local-bin")
        os.makedirs(local)
        os.symlink(os.path.join(ROOT, "bin", "rex-crew"), os.path.join(local, "rex-crew"))
        os.environ["PATH"] = "%s:%s/bin:/usr/bin:/bin" % (local, self.prefix)
        note = self.keg_module().shadow_note()
        self.assertIn("comes before Homebrew's rex-crew on PATH", note)
        self.assertIn("rm %s" % shlex.quote(os.path.join(local, "rex-crew")), note)
        res, _ = self.update(self.keg_module())
        self.assertIn(note, res["notes"])
        os.environ["PATH"] = "%s/bin:%s:/usr/bin" % (self.prefix, local)
        self.assertIsNone(self.keg_module().shadow_note())

    def test_a_checkout_says_homebrews_is_installed_too(self):
        brewed = os.path.join(self.opt, "bin", "rex-crew")
        note = rc.moving_to_brew_note(brewed)
        self.assertIn("Homebrew's rex-crew is installed too", note)
        self.assertIn("rex-crew install-rex", note)
        self.assertIn("claude plugin marketplace add %s" % rc.home_short(self.share), note)
        self.assertNotIn("Cellar", note)
        with mock_attr(rc, "brew_install_elsewhere", lambda: brewed), \
                mock_attr(rc, "checkout_root", lambda: self.prefix), \
                mock_attr(rc, "plan_update", lambda *a, **k: (_ for _ in ()).throw(
                    rc.UpdateRefused("stop here"))), \
                mock_attr(rc, "find_rex", lambda: (_ for _ in ()).throw(rc.CrewError("x"))):
            res = rc.update_here()
        self.assertEqual(res["status"], "refused")
        self.assertIn(note, res["notes"])


if __name__ == "__main__":
    unittest.main()
