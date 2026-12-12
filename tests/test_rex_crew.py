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
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_loader = importlib.machinery.SourceFileLoader("rex_crew", os.path.join(ROOT, "bin", "rex-crew"))
_spec = importlib.util.spec_from_loader("rex_crew", _loader)
rc = importlib.util.module_from_spec(_spec)
_loader.exec_module(rc)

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


class TempHomeCase(unittest.TestCase):
    """Base case: rex-crew's state directory is a temporary one."""

    def setUp(self):
        self._saved_home = os.environ.get("REX_CREW_HOME")
        self.home = tempfile.mkdtemp(prefix="rex-crew-home-")
        os.environ["REX_CREW_HOME"] = self.home

    def tearDown(self):
        if self._saved_home is None:
            os.environ.pop("REX_CREW_HOME", None)
        else:
            os.environ["REX_CREW_HOME"] = self._saved_home
        shutil.rmtree(self.home, ignore_errors=True)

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
        self.assertEqual(self.rex.pastes, [("L", "[from alpha] done")])
        self.assertEqual(self.rex.keys, [("L", "enter")])
        self.assertEqual(rc.outbox_files(self.project), [])
        entries = rc.read_log(self.project)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["status"], "delivered")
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
        self.assertTrue(line.startswith("◆ demo · leader │ "))
        self.assertIn("alpha ● working", line)
        self.assertIn("bob ! blocked", line)
        self.assertIn("term ▪", line)
        self.assertTrue(line.endswith("✉ 2 queued"))

    def test_leader_counts_outbox(self):
        self.snap["outbox"] = 1
        line = rc.statusline_text(self.project, "leader", None, False, self.snap)
        self.assertTrue(line.endswith("✉ 3 queued"))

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


class ClaudeStatuslineTest(TempHomeCase):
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

    def test_start_argv_passes_settings(self):
        argv = rc.start_argv(self.project, self.project.member("bob"))
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertIn(rc.CLAUDE_STATUSLINE_MARK, settings["statusLine"]["command"])
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")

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

    def rexd(self):
        """What rexd's index does for the plugin, with this checkout as its folder."""
        return ('rexd = { plugin = { id = "ashon.rex-crew", version = %s, dir = %s, '
                'options = {} } }\ndofile(%s)\n' % (
                    rc.lua_quote(rc.VERSION), rc.lua_quote(os.path.dirname(rc.rex_lua_dir())),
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
        for skill in ("crew-setup", "crew-lead"):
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


if __name__ == "__main__":
    unittest.main()
