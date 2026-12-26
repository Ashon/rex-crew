"""`statusline` beyond what it prints (the goldens, tests/fixtures/cli/
statusline-*.json, pin the text): the relay it starts when the snapshot is
stale, the background refresh of the user's own status line (its cache key,
lock and pruning), and the files --set-base and --remove change."""

import fcntl
import hashlib
import json
import os

from cli.harness import CliCase

NOW = 1767323045.0
BASE = "printf 'one\\n'; printf 'two\\n'; echo \"$REX_CREW_STATUSLINE\"; cat >/dev/null"


def base_key(command, columns, info, size=0):
    """The cache key, as bin/rex-crew computes it (Python's float repr included)."""
    model = info.get("model")
    return hashlib.sha1(json.dumps(
        [command, info.get("transcript_path") or "", size, columns, info.get("rate_limits"),
         model.get("id") if isinstance(model, dict) else None],
        sort_keys=True, default=str).encode()).hexdigest()


class CrewLineRelayTest(CliCase):
    """A status line with no current snapshot starts the project's relay
    (Rex restarted, nothing started it), and never waits on one."""

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.virtual_clock()
        self.blocks = self.crew_tab()
        self.snap = os.path.join(self.state_home, "projects", "demo.status.json")
        self.selector = os.path.join(self.config_home, "crews", "demo")  # a home crew's

    def snapshot(self, age):
        self.write_json(self.snap, {"time": NOW - age, "window_id": "w", "outbox": 0,
                                    "mail": 0, "members": []})

    def relay_starts(self):
        return [d["argv"] for d in self.detached() if d["argv"][-1:] == ["relay"]]

    def line(self, **env):
        return self.ok("statusline", env=dict({"REX_BLOCK": self.blocks["dev"]}, **env))

    def test_a_current_snapshot_starts_nothing(self):
        self.snapshot(20)
        self.line()
        self.assertEqual(self.detached(), [])

    def test_a_stale_snapshot_starts_the_relay(self):
        self.snapshot(21)
        stop = os.path.join(self.state_home, "projects", "demo.relay.stop")
        with open(stop, "w") as f:
            f.write("{}")
        r = self.line()
        self.assertEqual(r.out, "◇ demo · dev (crew) │ leader\n")
        self.assertEqual(self.relay_starts(), [["-p", self.selector, "relay"]])
        start, = self.detached()
        self.assertEqual(start["cwd"], self.root)
        self.assertFalse(os.path.exists(stop))  # whoever starts one wants the project served

    def test_none_without_a_snapshot_either(self):
        self.line()
        self.line(REX_CREW_NO_RELAY="1")
        self.assertEqual(self.relay_starts(), [["-p", self.selector, "relay"]])

    def test_a_running_relay_is_left_alone(self):
        lock = os.path.join(self.state_home, "projects", "demo.relay.lock")
        with open(lock, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.line()
            self.line(COLUMNS="30")
        self.assertEqual(self.relay_starts(), [])


class CrewLineOddFilesTest(CliCase):
    """The crew line from files of another shape than rex-crew writes: a
    snapshot's parts read as absent (no traceback), and a mailbox it can't
    read falls back to the snapshot's count."""

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.virtual_clock()
        self.blocks = self.crew_tab()
        self.snap = os.path.join(self.state_home, "projects", "demo.status.json")

    def lines(self, **snap):
        self.write_json(self.snap, dict({"time": NOW, "window_id": "w"}, **snap))
        return [self.ok("statusline", env={"REX_BLOCK": self.blocks[who]}).out
                for who in ("leader", "dev")]

    def test_parts_of_another_shape_read_as_absent(self):
        plain = ["◆ demo · leader · home crew │ dev  rev\n", "◇ demo · dev (crew) │ leader\n"]
        for members in ("x", {"a": 1}, [1], None, [{"name": ["dev"], "state": "idle"}]):
            with self.subTest(members=members):
                self.assertEqual(self.lines(members=members), plain)
        for state in (["idle"], {"a": 1}, 5, True):
            with self.subTest(state=state):
                self.assertEqual(self.lines(members=[{"name": "dev", "state": state},
                                                     {"name": "leader", "state": state}]),
                                 plain)
        for bad in ("x", 2.5, [1], True, 1e300):
            with self.subTest(count=bad):
                self.assertEqual(self.lines(members=[{"name": "dev", "state": "idle",
                                                      "pending": bad}],
                                            outbox=bad, mail=bad),
                                 ["◆ demo · leader · home crew │ dev ○  rev\n",
                                  "◇ demo · dev (crew) │ leader\n"])
        # The last record of a name wins; whole counts add up.
        self.assertEqual(self.lines(members=[{"name": "dev", "state": "idle", "pending": 9},
                                             {"name": "dev", "state": "blocked", "pending": 2},
                                             {"name": "leader", "state": "working",
                                              "pending": 1}],
                                    outbox=-1),
                         ["◆ demo · leader · home crew │ dev ! blocked  rev │ 2 queued\n",
                          "◇ demo · dev (crew) │ leader ● working │ ✉ 2 waiting\n"])

    def test_side_work_is_a_count_next_to_the_state(self):
        members = [{"name": "leader", "state": "idle", "background": 1},
                   {"name": "dev", "state": "working", "background": 2,
                    "tasks": [{"title": "x"}, {}]}]
        self.assertEqual(self.lines(members=members),
                         ["◆ demo · leader · home crew │ dev ● working +2  rev\n",
                          "◇ demo · dev (crew) │ leader ○ +1\n"])
        for bad in ("2", 2.5, [1], None, 0, -1):
            with self.subTest(count=bad):
                self.assertEqual(self.lines(members=[{"name": "dev", "state": "idle",
                                                      "background": bad, "tasks": 5}])[0],
                                 "◆ demo · leader · home crew │ dev ○  rev\n")

    def test_a_time_it_cant_read_is_no_snapshot(self):
        # A 400-digit "time" was an OverflowError traceback in the Python: the strict
        # JSON reader refuses it (past 64 bits), so the snapshot is unreadable.
        starting = ["◆ demo · leader · home crew │ dev  rev │ crew status starting…\n",
                    "◇ demo · dev (crew) │ leader\n"]
        for time in (10 ** 400, float("nan"), float("inf"), "nan", True, "x", None):
            with self.subTest(time=time):
                self.assertEqual(self.lines(time=time, members=[{"name": "dev",
                                                                 "state": "idle"}]),
                                 starting)

    def test_a_mailbox_it_cant_read_shows_the_snapshots_count(self):
        os.makedirs(os.path.join(self.state_home, "projects", "demo.mail.jsonl"))
        leader, _ = self.lines(members=[], mail=3)
        self.assertEqual(leader, "◆ demo · leader · home crew │ dev  rev │ ✉ 3 unread\n")


class BaseRefreshTest(CliCase):
    """--claude with the user's own status line: the cache, its key and the
    background refresh (rust-port.md 4.5: the key hashes Claude's floats as
    Python prints them, so Python and native panes share one entry)."""

    INFO = {"session_id": "s 1", "model": {"id": "m-1", "display_name": "M"},
            "rate_limits": {"a": {"used_percentage": 12.5, "big": 1e16, "small": 1e-05,
                                  "neg": -0.0, "whole": 3.0, "third": 1 / 3}}}

    def setUp(self):
        super().setUp()
        self.virtual_clock()
        self.write_json(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"),
                        {"statusLine": {"type": "command", "command": BASE}})
        self.cache = os.path.join(self.state_home, "statusline", "s_1.json")

    def run_line(self, info=None, **env):
        data = json.dumps(info or self.INFO)
        return self.ok("statusline", "--claude", "--base", "show", stdin=data,
                       env=dict({"COLUMNS": "100"}, **env)), data

    def refreshes(self):
        return [d["argv"] for d in self.detached() if "--claude-refresh" in d["argv"]]

    def test_the_key(self):
        r, data = self.run_line()
        self.assertEqual(r.out, "M\n")  # nothing cached yet
        key = base_key(BASE, "100", self.INFO)
        self.assertEqual(self.refreshes(), [["statusline", "--claude-refresh", self.cache,
                                             "--key", key, "--base-command", BASE]])
        with open(self.cache + ".in") as f:
            self.assertEqual(f.read(), data)  # Claude's JSON, byte for byte

    def test_the_transcript_size_and_no_columns_are_in_the_key(self):
        transcript = self.path("t.jsonl")
        with open(transcript, "w") as f:
            f.write("x" * 1234)
        info = dict(self.INFO, transcript_path=transcript)
        self.ok("statusline", "--claude", "--base", "show", stdin=json.dumps(info))
        key = base_key(BASE, None, info, size=1234)
        self.assertEqual(self.refreshes()[0][4], key)

    def test_the_key_hashes_non_ascii_as_python_escapes_it(self):
        # json.dumps(sort_keys=True) escapes everything past ASCII, lowercase,
        # an astral character as a surrogate pair; serde_json writes UTF-8.
        command = "printf '한글 🙂\\n'"
        self.write_json(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"),
                        {"statusLine": {"type": "command", "command": command}})
        folder = self.path("김")
        os.makedirs(folder)
        transcript = os.path.join(folder, "t.jsonl")
        with open(transcript, "w") as f:
            f.write("xy")
        info = {"session_id": "s1", "transcript_path": transcript,
                "model": {"id": "modèle-🙂", "display_name": "M"},
                "rate_limits": {"é": 1.0, "z": 2, "a": {"ü": 0.5, "u": None}}}
        self.ok("statusline", "--claude", "--base", "show", stdin=json.dumps(info),
                env={"COLUMNS": "100"})
        text = ('["printf \'\\ud55c\\uae00 \\ud83d\\ude42\\\\n\'", %s, 2, "100", '
                '{"a": {"u": null, "\\u00fc": 0.5}, "z": 2, "\\u00e9": 1.0}, '
                '"mod\\u00e8le-\\ud83d\\ude42"]'
                % json.dumps(transcript))
        self.assertEqual(json.dumps([command, transcript, 2, "100", info["rate_limits"],
                                     info["model"]["id"]], sort_keys=True), text)
        key = hashlib.sha1(text.encode()).hexdigest()
        self.assertEqual(self.refreshes()[0][4], key)

    def test_a_fresh_cache_is_shown_and_not_refreshed(self):
        key = base_key(BASE, "100", self.INFO)
        self.write_json(self.cache, {"key": key, "time": NOW - 119, "lines": ["a", "b"]})
        r, _ = self.run_line()
        self.assertEqual(r.out, "M\na\nb\n")
        self.assertEqual(self.refreshes(), [])

    def test_a_stale_or_other_key_cache_is_shown_and_refreshed(self):
        key = base_key(BASE, "100", self.INFO)
        for cached in ({"key": key, "time": NOW - 120, "lines": ["old"]},
                       {"key": "other", "time": NOW, "lines": ["old"]},
                       {"key": key, "time": "soon", "lines": ["old"]}):
            with self.subTest(cached=cached):
                self.write_json(self.cache, cached)
                before = len(self.refreshes())
                r, _ = self.run_line()
                self.assertEqual(r.lines(), ["M", "old"])
                self.assertEqual(len(self.refreshes()), before + 1)

    def test_fresh_lines_that_arent_a_list_show_nothing(self):
        key = base_key(BASE, "100", self.INFO)
        self.write_json(self.cache, {"key": key, "time": NOW, "lines": "not a list"})
        r, _ = self.run_line()
        self.assertEqual(r.out, "M\n")
        self.assertEqual(self.refreshes(), [])  # fresh is the key and the time only

    def test_a_running_refresh_isnt_started_twice(self):
        os.makedirs(os.path.dirname(self.cache))
        with open(self.cache + ".lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_line()
            refresh = self.refreshes()
            # The refresh itself, run while another holds the lock, does nothing.
            self.ok("statusline", "--claude-refresh", self.cache, "--key", "k",
                    "--base-command", BASE)
        self.assertEqual(refresh, [])
        self.assertFalse(os.path.exists(self.cache))

    def test_the_refresh_runs_the_command_and_prunes_old_files(self):
        self.run_line()
        refresh, = [d for d in self.detached() if "--claude-refresh" in d["argv"]]
        folder = os.path.dirname(self.cache)
        old, recent = os.path.join(folder, "old.json"), os.path.join(folder, "recent.json")
        for path, age in ((old, 7 * 86400 + 60), (recent, 7 * 86400 - 60)):
            with open(path, "w") as f:
                f.write("{}")
            os.utime(path, (NOW - age, NOW - age))
        self.run_detached(refresh)
        got = self.read_json(self.cache)
        self.assertEqual(got, {"key": base_key(BASE, "100", self.INFO), "time": NOW,
                               "lines": ["one", "two", "1"]})
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(recent))

    def test_a_command_that_never_reads_its_input(self):
        # Claude's JSON is the command's stdin; one that exits without
        # reading it (more than a pipe holds) must still be cached, not end
        # the refresh (a native SIGPIPE would, rust-port.md 5.3 item 8).
        os.makedirs(os.path.dirname(self.cache))
        with open(self.cache + ".in", "w") as f:
            json.dump(dict(self.INFO, pad="x" * (1 << 20)), f)
        r = self.ok("statusline", "--claude-refresh", self.cache, "--key", "k",
                    "--base-command", "echo base-statusline")
        self.assertEqual((r.out, r.err), ("", ""))
        self.assertEqual(self.read_json(self.cache)["lines"], ["base-statusline"])

    def test_claudes_json_goes_to_the_command_byte_for_byte(self):
        # CRLF between the tokens too: it reaches the command as it came.
        data = json.dumps(self.INFO, indent=1).replace("\n", "\r\n")
        self.ok("statusline", "--claude", "--base", "show", stdin=data.encode(),
                env={"COLUMNS": "100"})
        self.assertEqual(self.refreshes()[0][4], base_key(BASE, "100", self.INFO))
        with open(self.cache + ".in", "rb") as f:
            self.assertEqual(f.read(), data.encode())

    def test_input_that_isnt_utf8_is_no_input(self):
        data = b'{"session_id": "s 1", "model": {"display_name": "M\xff"}}'
        r = self.ok("statusline", "--claude", "--base", "show", stdin=data,
                    env={"COLUMNS": "100"})
        self.assertEqual((r.out, r.err), ("", ""))  # no model line: no JSON
        cache = os.path.join(self.state_home, "statusline", "none.json")
        self.assertEqual(self.refreshes(), [["statusline", "--claude-refresh", cache,
                                             "--key", base_key(BASE, "100", {}),
                                             "--base-command", BASE]])
        with open(cache + ".in", "rb") as f:
            self.assertEqual(f.read(), b"")

    def test_a_transcript_path_that_isnt_text_is_none(self):
        # Python's os.path.getsize() takes an int as a file descriptor.
        for path in (0, 1, True, [1], {"a": 1}, 1.5):
            with self.subTest(path=path):
                info = dict(self.INFO, transcript_path=path)
                before = len(self.refreshes())
                self.ok("statusline", "--claude", "--base", "show", stdin=json.dumps(info),
                        env={"COLUMNS": "100"})
                self.assertEqual(self.refreshes()[before][4],
                                 base_key(BASE, "100", dict(self.INFO, transcript_path="")))

    def test_output_that_isnt_utf8_is_shown_with_replacement_characters(self):
        os.makedirs(os.path.dirname(self.cache))
        r = self.ok("statusline", "--claude-refresh", self.cache, "--key", "k",
                    "--base-command", "printf 'a\\377b\\r\\nc\\360\\200\\200d\\re\\n'")
        self.assertEqual((r.out, r.err), ("", ""))
        self.assertEqual(self.read_json(self.cache)["lines"],
                         ["a\ufffdb", "c\ufffd\ufffd\ufffdd", "e"])

    def test_a_failing_or_silent_command_caches_no_lines(self):
        os.makedirs(os.path.dirname(self.cache))  # the status line makes it first
        for command in ("exit 3", "true", "printf '\\n\\n'", "printf 'a\\n\\nb\\n\\n'"):
            with self.subTest(command=command):
                self.ok("statusline", "--claude-refresh", self.cache, "--key", "k",
                        "--base-command", command)
                want = ["a", "", "b"] if command.startswith("printf 'a") else []
                self.assertEqual(self.read_json(self.cache)["lines"], want)


class SetBaseTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.user_config = os.path.join(self.config_home, "config.json")

    def test_the_crews_setting(self):
        for mode, want in (("show", "show"), ("run", "run"), ("off", False)):
            self.ok("statusline", "--set-base", mode, cwd=self.root)
            self.assertEqual(self.crew_json("demo")["statusline"], {"base": want})
        self.ok("statusline", "--set-base", "default", cwd=self.root)
        self.assertNotIn("statusline", self.crew_json("demo"))

    def test_the_machines_setting_keeps_other_keys(self):
        self.write_json(self.user_config, {"other": 1, "statusline": {"keep": True}})
        self.ok("statusline", "--set-base", "run", "--machine")
        self.assertEqual(self.read_json(self.user_config),
                         {"other": 1, "statusline": {"keep": True, "base": "run"}})
        self.ok("statusline", "--set-base", "default", "--machine")
        self.assertEqual(self.read_json(self.user_config), {"other": 1, "statusline": {"keep": True}})
        os.remove(self.user_config)
        self.ok("statusline", "--set-base", "show", "--machine")
        self.ok("statusline", "--set-base", "default", "--machine")
        self.assertEqual(self.read_json(self.user_config), {})

    def test_a_bad_machine_config_is_never_replaced(self):
        for text in ("not json", "[1]"):
            with self.subTest(text=text):
                with open(self.user_config, "w") as f:
                    f.write(text)
                r = self.fails("statusline", "--set-base", "show", "--machine")
                self.assertEqual(r.err, "rex-crew: %s isn't a JSON object; fix or remove %s\n"
                                 % (self.user_config, self.user_config))
                with open(self.user_config) as f:
                    self.assertEqual(f.read(), text)
