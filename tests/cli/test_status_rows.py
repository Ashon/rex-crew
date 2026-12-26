"""What `status` reads into its rows and learns on the way: each agent's
session (Claude Code's from Rex's resume record, Codex's from its rollout
files), what a running agent was started with (its command line, once),
where an effort or model comes from, a re-crew that waits, and the warning
about init.lua lines that load nothing. All against the fake rex."""

import json
import os
import unittest

from cli.harness import usage_error_key
from cli.test_send import SendCase

VT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "fixtures", "vt")
SINCE = "2026-01-02T03:03:05Z"     # a minute before the virtual clock
MARKER = " -- rex-crew: managed line"


class RowsCase(SendCase):
    CREW = ("dev:claude", "rev:codex", "qa:codex", "oc:opencode", "sh:shell")

    def setUp(self):
        super().setUp()
        self.tab()

    def rows(self):
        data = self.ok("-p", "demo", "status", "--json").json()
        return {m["name"]: m for m in data["members"]}

    def table(self):
        """The table's lines by member name, and the lines after it."""
        lines = self.ok("-p", "demo", "status").lines()
        at = [i for i, l in enumerate(lines) if l.startswith("NAME ")][0]
        names = ["leader"] + [c.split(":")[0] for c in self.CREW]
        return dict(zip(names, lines[at + 1:])), lines[at + 1 + len(names):]

    def cells(self, line):
        """A table line's STATE, EFFORT, MODEL and DETAIL (cells that fit
        their columns)."""
        return line[32:41].rstrip(), line[42:58].rstrip(), line[59:73].rstrip(), line[99:]

    def runs_cell(self, line):
        return line[74:98].rstrip()

    def slot(self, name):
        st = self.state("demo")
        return st["leader"] if name == "leader" else st["crew"][name]

    def set_slot(self, name, **fields):
        def change(st):
            (st["leader"] if name == "leader" else st["crew"][name]).update(fields)
        self.edit_state("demo", change)

    def rollout(self, name, sid, day="2026/01/02", ts="2026-01-02T03:00:00Z", raw=None, **payload):
        path = os.path.join(self.env["CODEX_HOME"], "sessions", day, "rollout-%s.jsonl" % name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        meta = {"type": "session_meta",
                "payload": dict({"id": sid, "cwd": self.root, "timestamp": ts}, **payload)}
        with open(path, "wb") as f:
            f.write(raw if raw is not None else
                    (json.dumps(meta) + "\n" + '{"type": "turn"}\n').encode())
        return path

    def no_rollouts(self):
        base = os.path.join(self.env["CODEX_HOME"], "sessions")
        for folder, _, names in os.walk(base):
            for name in names:
                os.unlink(os.path.join(folder, name))


class SessionsTest(RowsCase):

    def test_claude_codes_session_is_the_resume_record_rex_chose(self):
        self.pane("dev")["resume"] = [
            {"chosen": False, "command": ["claude", "--resume", "OLD"]},
            {"chosen": True, "command": ["claude", "--resume", "S1", "--model", "x"]}]
        self.pane("leader")["resume"] = [
            {"chosen": True, "reported_command": ["claude", "--resume", "L1"]}]
        rows = self.rows()
        self.assertEqual((rows["leader"]["session"], rows["dev"]["session"]), ("L1", "S1"))
        self.assertEqual((self.slot("leader")["session"], self.slot("dev")["session"]),
                         ("L1", "S1"))
        # A record without the flag, or with nothing after it, changes nothing.
        self.pane("dev")["resume"] = [{"chosen": True, "command": ["claude", "--resume"]}]
        self.pane("leader")["resume"] = [{"chosen": True, "command": ["claude", "-r", "L2"]}]
        self.rows()
        self.assertEqual((self.slot("leader")["session"], self.slot("dev")["session"]),
                         ("L1", "S1"))
        # A newer one replaces it.
        self.pane("dev")["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S2"]}]
        self.assertEqual(self.rows()["dev"]["session"], "S2")

    def test_a_pane_back_at_its_shell_keeps_what_was_learned(self):
        self.set_slot("dev", session="S1")
        self.pane("dev")["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S9"]}]
        self.pane("dev")["process"] = {"foreground": {"argv0": "-zsh", "name": "zsh", "pid": 7}}
        self.assertEqual(self.rows()["dev"]["session"], "S1")
        self.assertEqual(self.slot("dev")["session"], "S1")

    def test_codexs_session_is_its_first_rollout_since_the_pane_started(self):
        self.set_slot("rev", started_at=SINCE)
        self.set_slot("qa", started_at=SINCE)
        self.rollout("b", "LATER", ts="2026-01-02T03:03:30Z")
        self.rollout("a", "FIRST", ts="2026-01-02T03:03:10Z")
        self.rollout("c", "ELSEWHERE", ts="2026-01-02T03:03:00Z", cwd=self.path("other"))
        rows = self.rows()
        # rev takes the first; qa, read after it, the next one not taken.
        self.assertEqual((rows["rev"]["session"], rows["qa"]["session"]), ("FIRST", "LATER"))
        self.assertEqual((self.slot("rev")["session"], self.slot("qa")["session"]),
                         ("FIRST", "LATER"))
        # Once it has one, the files aren't asked again.
        self.rollout("0", "NEWER", ts="2026-01-02T03:03:06Z")
        self.assertEqual(self.rows()["rev"]["session"], "FIRST")

    def test_both_builds_read_the_clock_as_often(self):
        # Every read moves the tests' clock on, so one read more or less in
        # one build would shift every later time between the two. The lookup
        # reads it twice; saving what it found accounts for the rest.
        self.set_slot("rev", started_at=SINCE)
        self.rollout("a", "FIRST", ts="2026-01-02T03:03:10Z")
        self.virtual_clock(step=1.0)
        self.rows()
        with_lookup = self.clock()["wall"]
        self.assertEqual(self.slot("rev")["session"], "FIRST")
        self.virtual_clock(step=1.0)
        self.rows()                        # rev has its session: no lookup
        self.assertEqual(with_lookup - self.clock()["wall"], 4.0)

    def test_the_leaders_session_is_taken_too(self):
        self.set_slot("leader", session="FIRST")
        self.set_slot("rev", started_at=SINCE)
        self.rollout("a", "FIRST", ts="2026-01-02T03:03:10Z")
        self.assertIsNone(self.rows()["rev"]["session"])
        self.rollout("b", "LATER", ts="2026-01-02T03:03:30Z")
        self.assertEqual(self.rows()["rev"]["session"], "LATER")

    def test_which_rollouts_count(self):
        # No start time recorded: nothing to look from.
        old = self.rollout("a", "A")
        self.assertIsNone(self.rows()["rev"]["session"])
        # Written well before the pane started (5 s of grace).
        self.set_slot("rev", started_at=SINCE)
        os.utime(old, (1767322979, 1767322979))     # 03:02:59Z
        self.assertIsNone(self.rows()["rev"]["session"])
        os.utime(old, (1767322981, 1767322981))     # 03:03:01Z
        self.assertEqual(self.rows()["rev"]["session"], "A")

    def test_equal_timestamps_go_by_the_path(self):
        self.set_slot("rev", started_at=SINCE)
        for name in ("m", "b", "x"):
            self.rollout(name, name.upper())
        self.assertEqual(self.rows()["rev"]["session"], "B")

    def test_the_local_days_folder_is_read_too(self):
        # 03:04:05Z is still the day before in Honolulu.
        self.set_slot("rev", started_at="2025-12-30T10:00:00Z")
        self.rollout("a", "LOCAL", day="2026/01/01")
        data = self.ok("-p", "demo", "status", "--json", env={"TZ": "Pacific/Honolulu"}).json()
        self.assertEqual(data["members"][2]["session"], "LOCAL")

    def test_a_home_with_brackets_in_its_name(self):
        self.set_slot("rev", started_at=SINCE)
        home = self.path("co[d]ex*")
        self.env["CODEX_HOME"] = home
        self.rollout("a", "A")
        self.assertEqual(self.rows()["rev"]["session"], "A")


class LaunchRecordsTest(RowsCase):

    def ps(self, member, command):
        rex = self.fake_rex()
        pid = str(rex.pid(self.b[member]))
        if command is None:
            rex.ps.pop(pid, None)
        else:
            rex.ps[pid] = command
        return int(pid)

    def test_read_once_from_the_command_line(self):
        dev = self.ps("dev", "claude --effort high --model=opus --resume S")
        rev = self.ps("rev", "codex -c model_reasoning_effort=\"high\" -m 'gpt-6' resume X")
        qa = self.ps("qa", "codex --model")
        rows = self.rows()
        self.assertEqual(self.slot("dev")["launched"],
                         {"pid": dev, "effort": "high", "model": "opus"})
        self.assertEqual(self.slot("rev")["launched"],
                         {"pid": rev, "effort": "high", "model": "gpt-6"})
        # A flag with nothing after it gives nothing.
        self.assertEqual(self.slot("qa")["launched"], {"pid": qa, "effort": None, "model": None})
        # OpenCode's preset names no flags; a plain shell pane has no record.
        self.assertEqual(list(self.slot("oc")["launched"]), ["pid"])
        self.assertNotIn("launched", self.slot("sh"))
        self.assertEqual(rows["dev"]["effort"],
                         {"value": None, "source": "agent default", "running": "high"})
        self.assertEqual(rows["rev"]["model"],
                         {"value": None, "source": "agent default", "running": "gpt-6"})
        self.assertEqual(rows["qa"]["model"], {"value": None, "source": "agent default"})
        # The record answers from then on: no ps.
        asked = len(self.ps_calls())
        self.assertEqual(asked, 5)      # leader, dev, rev, qa, oc
        self.ps("dev", "claude --effort low")
        self.assertEqual(self.rows()["dev"]["effort"]["running"], "high")
        self.assertEqual(len(self.ps_calls()), asked)

    def test_another_pid_is_read_again(self):
        self.ps("dev", "claude --effort high")
        self.rows()
        self.pane("dev")["process"]["foreground"]["pid"] = 4242
        self.fake_rex().ps["4242"] = "claude --effort low"
        self.assertEqual(self.rows()["dev"]["effort"]["running"], "low")
        self.assertEqual(self.slot("dev")["launched"],
                         {"pid": 4242, "effort": "low", "model": None})

    def test_what_rex_crew_recorded_at_launch_gets_its_pid(self):
        dev = self.ps("dev", "claude --effort low")
        self.set_slot("dev", launched={"effort": "max", "pid": None, "model": "opus"})
        rows = self.rows()
        self.assertEqual(rows["dev"]["effort"]["running"], "max")
        self.assertEqual(self.slot("dev")["launched"],
                         {"effort": "max", "pid": dev, "model": "opus"})
        self.assertEqual(list(self.slot("dev")["launched"]), ["effort", "pid", "model"])
        self.assertNotIn(str(dev), [c["argv"][-1] for c in self.ps_calls()])

    def test_a_command_line_that_isnt_utf8(self):
        # A process is started with any bytes, and ps prints them: each run
        # that isn't UTF-8 reads as U+FFFD, as in rex's own output. (It was
        # no command line at all, so no record.)
        dev = self.ps("dev", {"hex": b"claude --effort hi\xffgh --model \xe9 x\r\n".hex()})
        rows = self.rows()
        self.assertEqual(self.slot("dev")["launched"],
                         {"pid": dev, "effort": "hi\ufffdgh", "model": "\ufffd"})
        self.assertEqual(rows["dev"]["effort"]["running"], "hi\ufffdgh")

    def test_no_command_line_no_record(self):
        self.ps("dev", None)
        rows = self.rows()
        self.assertNotIn("launched", self.slot("dev"))
        self.assertEqual(rows["dev"]["effort"], {"value": None, "source": "agent default"})

    def test_a_pane_that_changed_hands_meanwhile_isnt_recorded(self):
        # The record is saved for the block it was read from.
        self.ps("dev", "claude --effort high")
        self.rows()
        self.assertEqual(self.slot("dev")["launched"]["effort"], "high")

    def test_the_agents_own_default_when_the_command_line_has_no_flag(self):
        user = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json")
        self.write_json(user, {"effortLevel": "high", "model": "opus"})
        dev = self.ps("dev", "claude --model sonnet")
        rows = self.rows()
        self.assertEqual(self.slot("dev")["launched"],
                         {"pid": dev, "effort": "high", "model": "sonnet"})
        self.assertEqual(rows["dev"]["effort"],
                         {"value": "high", "source": "user default", "from": user})
        self.assertEqual(rows["dev"]["model"], {"value": "opus", "source": "user default",
                                                "from": user, "running": "sonnet"})


class RunningModelTest(RowsCase):
    """RUNS: the model a Claude Code pane actually runs, from what its status
    line was given (`statusline --claude`), and "(stale)" when its setting
    started a newer one since (models.json, this machine's)."""

    T1, T2, T3 = "2026-01-02T03:00:00Z", "2026-01-02T03:01:00Z", "2026-01-02T03:02:00Z"

    def setUp(self):
        super().setUp()
        self.models = os.path.join(self.state_home, "models.json")
        def opus(c):
            c["leader"]["model"] = "opus"
            c["crew"][0]["model"] = "opus"
        self.edit_crew("demo", opus)

    def started(self, name, at, model="opus"):
        pid = self.fake_rex().pid(self.b[name])
        self.set_slot(name, started_at=at, launched={"pid": pid, "effort": None, "model": model})

    def line(self, name, model_id, display):
        info = {"session_id": "s", "model": {"id": model_id, "display_name": display}}
        return self.ok("-p", "demo", "statusline", "--claude", name,
                       stdin=json.dumps(info), env={"COLUMNS": "100"})

    def saved(self):
        with open(self.models) as f:
            return json.load(f)

    def test_what_a_pane_runs(self):
        self.started("dev", self.T1)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        saved = self.saved()
        self.assertEqual({k: v for k, v in saved["running"]["demo/dev"].items() if k != "seen_at"},
                         {"id": "claude-opus-5-5", "name": "Opus 5.5",
                          "started_id": "claude-opus-5-5", "started_at": self.T1})
        self.assertEqual(saved["newest"], {"claude": {"opus": {
            "id": "claude-opus-5-5", "name": "Opus 5.5", "started_at": self.T1}}})
        self.assertEqual(self.rows()["dev"]["model"]["runs"],
                         {"id": "claude-opus-5-5", "name": "Opus 5.5"})
        lines, after = self.table()
        self.assertEqual(self.runs_cell(lines["dev"]), "Opus 5.5")
        self.assertEqual(self.runs_cell(lines["rev"]), "-")  # Codex: not known (yet)
        self.assertNotIn("runs", self.rows()["leader"]["model"])  # its line hasn't run
        self.assertFalse([l for l in after if l.startswith(("* = ", "~ = "))])

    def test_only_a_change_is_written(self):
        self.started("dev", self.T1)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        before = os.stat(self.models).st_mtime_ns, self.saved()
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        self.assertEqual((os.stat(self.models).st_mtime_ns, self.saved()), before)

    def test_a_newer_start_makes_an_older_one_stale(self):
        self.started("dev", self.T1)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        self.started("leader", self.T2)
        self.line("leader", "claude-opus-5-6", "Opus 5.6")
        rows = self.rows()
        self.assertEqual(rows["dev"]["model"]["runs"], {
            "id": "claude-opus-5-5", "name": "Opus 5.5",
            "newest": {"id": "claude-opus-5-6", "name": "Opus 5.6"}})
        self.assertNotIn("newest", rows["leader"]["model"]["runs"])
        lines, after = self.table()
        self.assertEqual(self.runs_cell(lines["dev"]), "Opus 5.5 *")
        self.assertEqual(self.runs_cell(lines["leader"]), "Opus 5.6")
        note = [l for l in after if l.startswith("* = ")]
        self.assertEqual(len(note), 1, after)
        self.assertTrue(note[0].startswith("* = stale: started before its model setting moved on "
                                           "(opus now starts claude-opus-5-6); `"), note)
        self.assertTrue(note[0].endswith(" restart --stale` moves it once idle, with its "
                                         "session"), note)
        # A pane started earlier that reports late doesn't take it back.
        self.started("dev", "2026-01-02T02:00:00Z")
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        self.assertEqual(self.saved()["newest"]["claude"]["opus"]["id"], "claude-opus-5-6")

    def test_a_restart_forgets_what_it_ran(self):
        self.started("dev", self.T1)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        self.started("dev", self.T3)  # restarted; its line hasn't run yet
        self.assertNotIn("runs", self.rows()["dev"]["model"])
        self.line("dev", "claude-opus-5-6", "Opus 5.6")
        self.assertEqual(self.rows()["dev"]["model"]["runs"]["id"], "claude-opus-5-6")

    def test_no_model_is_the_default(self):
        def no_model(c):
            del c["crew"][0]["model"]
        self.edit_crew("demo", no_model)
        self.started("dev", self.T1, model=None)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        self.assertEqual(list(self.saved()["newest"]["claude"]), ["(default)"])
        self.assertEqual(self.rows()["dev"]["model"]["runs"]["id"], "claude-opus-5-5")

    def test_a_model_switched_in_the_session(self):
        self.started("dev", self.T1)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        self.started("leader", self.T2)
        self.line("leader", "claude-opus-5-6", "Opus 5.6")
        self.line("dev", "claude-sonnet-5-5", "Sonnet 5.5")  # /model in dev's session
        saved = self.saved()
        self.assertEqual((saved["running"]["demo/dev"]["id"],
                          saved["running"]["demo/dev"]["started_id"]),
                         ("claude-sonnet-5-5", "claude-opus-5-5"))
        self.assertEqual(saved["newest"]["claude"]["opus"]["id"], "claude-opus-5-6")
        self.assertEqual(self.rows()["dev"]["model"]["runs"],
                         {"id": "claude-sonnet-5-5", "name": "Sonnet 5.5", "switched": True})
        lines, after = self.table()
        self.assertEqual(self.runs_cell(lines["dev"]), "Sonnet 5.5 ~")
        self.assertIn("~ = switched to another model inside the session (/model); left as it is",
                      after)
        self.assertFalse([l for l in after if l.startswith("* = ")])

    def test_no_launch_record_no_verdict(self):
        self.started("leader", self.T2)
        self.line("leader", "claude-opus-5-6", "Opus 5.6")
        self.set_slot("dev", started_at=self.T1)  # an agent rex-crew didn't start
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        rex = self.fake_rex()
        rex.ps.pop(str(rex.pid(self.b["dev"])), None)  # its command line can't be read
        rex.save()
        self.assertEqual(self.rows()["dev"]["model"]["runs"],
                         {"id": "claude-opus-5-5", "name": "Opus 5.5"})

    def test_gone_panes_are_dropped(self):
        self.started("dev", self.T1)
        self.line("dev", "claude-opus-5-5", "Opus 5.5")
        def gone(m):
            m["running"]["demo/left"] = {"id": "x", "started_at": ""}
            m["running"]["elsewhere/dev"] = {"id": "x", "started_at": ""}
        self.edit_json(self.models, gone)
        self.started("leader", self.T2)
        self.line("leader", "claude-opus-5-6", "Opus 5.6")
        self.assertEqual(sorted(self.saved()["running"]), ["demo/dev", "demo/leader"])

    def test_outside_a_crew_nothing_is_written(self):
        info = {"model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"}}
        self.ok("statusline", "--claude", stdin=json.dumps(info), cwd=self.path("."))
        self.assertFalse(os.path.exists(self.models))


class CellsTest(RowsCase):

    def test_where_a_setting_comes_from(self):
        user = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json")
        self.write_json(user, {"model": "opus"})

        def change(c):
            c["leader"]["effort"] = "max"
            c["crew"][0]["model"] = "haiku"
            c["defaults"] = {"effort": "low", "model": {"codex": "gpt-6"}}
        self.edit_crew("demo", change)
        # The leader and dev run with what is set; rev was started before.
        rex = self.fake_rex()
        rex.ps[str(rex.pid(self.b["leader"]))] = "claude --effort max"
        rex.ps[str(rex.pid(self.b["dev"]))] = "claude --effort low --model haiku"
        self.set_slot("rev", launched={"pid": self.fake_rex().pid(self.b["rev"]),
                                       "effort": "high", "model": None})
        rows = self.rows()
        self.assertEqual(rows["leader"]["effort"], {"value": "max", "source": "leader"})
        self.assertEqual(rows["leader"]["model"],
                         {"value": "opus", "source": "user default", "from": user})
        self.assertEqual(rows["dev"]["effort"], {"value": "low", "source": "defaults"})
        self.assertEqual(rows["dev"]["model"], {"value": "haiku", "source": "member"})
        self.assertEqual(rows["rev"]["effort"],
                         {"value": "low", "source": "defaults", "running": "high"})
        self.assertEqual(rows["rev"]["model"],
                         {"value": "gpt-6", "source": "defaults", "running": None})
        self.assertEqual(rows["oc"]["effort"], {"value": None, "source": "not taken"})
        self.assertEqual(rows["oc"]["model"], {"value": None, "source": "not taken"})
        self.assertEqual(rows["qa"]["model"], {"value": "gpt-6", "source": "defaults",
                                               "running": None})
        self.assertEqual(rows["sh"]["effort"], {"value": None, "source": "plain shell"})
        self.assertEqual(rows["sh"]["model"], {"value": None, "source": "plain shell"})
        table, after = self.table()
        self.assertEqual(self.cells(table["leader"])[1:3], ("max", "opus (user)"))
        self.assertEqual(self.cells(table["dev"])[1:3], ("low (defaults)", "haiku"))
        self.assertEqual(table["rev"], "rev          codex     open     idle      "
                         "low, high until restart gpt-6, default until restart -                        ")
        self.assertEqual(self.cells(table["oc"])[1:3], ("-", "-"))
        self.assertEqual(self.cells(table["sh"])[1:3], ("-", "-"))
        self.assertEqual(after, [
            "(user) = the agent's own default, from %s; set one with `%s set effort LEVEL "
            "[--for NAME]` or `%s recrew`" % (user, self.cli_name, self.cli_name)])

    def test_the_detail(self):
        self.edit_crew("demo", lambda c: c["crew"][0].update(role="builds  the\tthing"))
        self.pane("leader")["status"] = [{"state": "working", "msg": "x" * 61}]
        self.pane("rev")["status"] = []
        self.pane("qa")["status"] = [{"state": "blocked", "msg": " Allow\n  this? "}]
        self.pane("sh")["process"] = {"foreground": {"argv0": "-zsh", "name": "zsh", "pid": 7}}
        table, after = self.table()
        self.assertEqual(self.cells(table["leader"])[::3], ("working", "x" * 59 + "…"))
        self.assertEqual(self.cells(table["dev"])[::3], ("idle", "builds the thing"))
        self.assertEqual(self.cells(table["rev"])[::3], ("running", "[agent reports no state]"))
        self.assertEqual(self.cells(table["qa"])[::3], ("blocked", "Allow this?"))
        self.assertEqual(self.cells(table["sh"])[::3], ("shell", ""))
        self.assertEqual(after, [])
        rows = self.rows()
        self.assertEqual([(n, r["running"], r.get("shell"), r["state"], r["state_reported"])
                          for n, r in rows.items()],
                         [("leader", True, False, "working", True),
                          ("dev", True, False, "idle", True),
                          ("rev", True, False, None, False),
                          ("qa", True, False, "blocked", True),
                          ("oc", True, False, "idle", True),
                          ("sh", True, True, "shell", None)])
        self.assertEqual(list(rows["dev"]), [
            "name", "agent", "role", "block_id", "pane", "running", "state", "msg", "session",
            "state_reported", "pending", "effort", "model", "shell"])

    def test_a_re_crew_that_waits(self):
        def screen(name):
            with open(os.path.join(VT, name), encoding="utf-8", newline="") as f:
                return f.read()
        self.edit_state("demo", lambda st: st.update(recrew_pending={
            "dev": {"action": "restart"}, "rev": {"action": "close"},
            "sh": {"action": "restart"}, "gone": {"action": "close"}}))
        self.pane("dev")["status"] = [{"state": "working", "msg": "busy", "app": "claude-code"}]
        table, _ = self.table()
        self.assertEqual(self.cells(table["dev"])[3], "[restart pending: re-crew] busy")
        self.assertEqual(self.cells(table["rev"])[3], "[close pending: re-crew]")
        # A plain shell pane has no agent to start again.
        self.assertEqual(self.cells(table["sh"])[3], "[agent stop pending: re-crew]")
        self.assertEqual(self.cells(table["qa"])[3], "")
        # Idle, and its background tasks are what it waits for: by Claude
        # Code's task records, else by its footer.
        self.pane("dev")["status"] = [
            {"state": "idle", "app": "claude-code", "updated_at": "2026-01-02T03:04:09Z"},
            {"id": "b0", "state": "working", "app": "claude-code",
             "updated_at": "2026-01-02T03:04:05Z"}]
        self.assertEqual(self.cells(self.table()[0]["dev"])[3],
                         "[restart pending: background tasks]")
        row = self.rows()["dev"]
        self.assertEqual((row["recrew_pending"], row["background"]), ("restart", 1))
        self.assertEqual(list(row)[-4:], ["recrew_pending", "shell", "background", "tasks"])
        self.assertEqual(row["tasks"], [{"id": "b0", "since": "2026-01-02T03:04:05Z"}])
        self.pane("dev")["status"] = [{"state": "idle", "app": "claude-code"}]
        self.pane("dev")["vt"] = screen("22-claude-idle-three-shells.vt")
        self.assertEqual(self.rows()["dev"]["background"], 3)
        self.assertNotIn("tasks", self.rows()["dev"])  # the footer has only the count
        self.assertEqual(self.cells(self.table()[0]["dev"])[3],
                         "[restart pending: background tasks]")
        self.pane("dev")["vt"] = screen("20-claude-working-no-background.vt")
        self.assertNotIn("background", self.rows()["dev"])
        # Without a wait the screen isn't read.
        self.edit_state("demo", lambda st: st.update(recrew_pending={}))
        self.pane("dev")["vt"] = screen("22-claude-idle-three-shells.vt")
        self.assertNotIn("background", self.rows()["dev"])

    TASKS = [
        {"state": "working", "msg": "Editing", "app": "claude-code",
         "updated_at": "2026-01-02T03:04:04Z"},
        {"id": "b5deyikff", "state": "working", "app": "claude-code",
         "title": "Run the\x1b[31m tests\u202e " + "x" * 80,
         "updated_at": "2026-01-02T12:03:20.5+09:00"},
        {"id": "bold00000", "state": "done", "app": "claude-code", "title": "over"},
        {"id": "a8f6dcb1eee07e677", "state": "working", "app": "claude-code",
         "title": "Map the parser", "updated_at": "2026-01-02T01:59:05.1Z"},
        {"id": "w1", "state": "working", "app": "claude-code"}]

    def test_side_work(self):
        self.pane("dev")["status"] = self.TASKS
        table, _ = self.table()
        self.assertEqual(self.cells(table["dev"])[3], "[3 tasks] Editing")
        row = self.rows()["dev"]
        self.assertEqual(row["background"], 3)
        title = "Run the [31m tests " + "x" * 80
        # The longest running first; what isn't known is left out.
        self.assertEqual(row["tasks"], [
            {"id": "a8f6dcb1eee07e677", "title": "Map the parser", "kind": "subagent",
             "since": "2026-01-02T01:59:05Z"},
            {"id": "b5deyikff", "title": title, "kind": "shell",
             "since": "2026-01-02T03:03:20Z"},
            {"id": "w1"}])
        plain = self.ok("-p", "demo", "status").lines()
        lines = self.ok("-p", "demo", "status", "--tasks").lines()
        at = [i for i, l in enumerate(lines) if l.startswith("dev ")][0]
        self.assertEqual(lines[at + 1:at + 4], [
            "    subagent  Map the parser  1h05m",
            "    shell     " + title[:59] + "…  45s",
            "    task      (no title)"])
        # The rest is the table as it was; no other member has any.
        self.assertEqual(lines[:at + 1] + lines[at + 4:], plain)

    def test_another_agents_records_are_no_tasks(self):
        self.pane("oc")["status"] = [
            {"id": "ses_a", "state": "working", "app": "opencode", "title": "x"}]
        self.assertNotIn("tasks", self.rows()["oc"])
        self.assertNotIn("background", self.rows()["oc"])

    def test_the_tab_without_the_leaders_pane(self):
        rex = self.fake_rex()
        other = rex.window(rex.blocks[self.b["dev"]]["session_id"]
                           if "session_id" in rex.blocks[self.b["dev"]] else
                           rex.windows[rex.blocks[self.b["dev"]]["window_id"]]["session_id"],
                           "other")
        first = rex.blocks[self.b["dev"]]["window_id"]
        del rex.blocks[self.b["leader"]]
        rex.blocks[self.b["sh"]]["window_id"] = other
        data = self.ok("-p", "demo", "status", "--json").json()
        self.assertEqual(data["window_id"], first)      # where most of its panes are
        for name in ("dev", "rev", "qa"):
            rex.blocks[self.b[name]]["window_id"] = other
        data = self.ok("-p", "demo", "status", "--json").json()
        self.assertEqual(data["window_id"], other)


class LoaderWarningTest(RowsCase):

    def setUp(self):
        super().setUp()
        self.init_lua = os.path.join(self.env["XDG_CONFIG_HOME"], "rex", "init.lua")
        os.makedirs(os.path.dirname(self.init_lua))
        self.gone = self.path("gone")
        self.here = self.path("here")
        os.makedirs(self.here)
        open(os.path.join(self.here, "rex_crew.lua"), "w").close()

    def warnings(self, text, **env):
        with open(self.init_lua, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode())
        data = self.ok("-p", "demo", "status", "--json", env=env).json()
        out = self.ok("-p", "demo", "status", env=env).out
        found = data.get("warnings")
        if found is None:
            self.assertNotIn("warning: ", out)
            return None
        self.assertEqual(list(data)[-1], "warnings")
        self.assertEqual(out.split("\nwarning: ", 1)[1], found[0] + "\n")
        self.assertEqual(len(found), 1)
        return found[0]

    def says(self, module, init=None):
        return ("%s loads %s, which is gone, so Rex has no \"Crew: Open Project…\" action or "
                "resume rules; run `install.sh --rex` (or `rex-crew install-rex`) from the "
                "rex-crew checkout you use now" % (init or self.init_lua, module))

    def loader(self, folder):
        return '  package.path = "%s/?.lua;" .. path%s\n' % (folder, MARKER)

    def test_no_file_or_no_lines_of_ours(self):
        os.rmdir(os.path.dirname(self.init_lua))
        self.assertNotIn("warnings", self.ok("-p", "demo", "status", "--json").json())
        os.makedirs(os.path.dirname(self.init_lua))
        self.assertIsNone(self.warnings("print(1)\n"))
        self.assertIsNone(self.warnings(""))

    def test_the_folder_it_loads_from(self):
        self.assertIsNone(self.warnings("do\n" + self.loader(self.here) + "end" + MARKER + "\n"))
        self.assertEqual(self.warnings("do\n" + self.loader(self.gone) + "end" + MARKER + "\n"),
                         self.says(self.gone + "/rex_crew.lua"))
        # A folder that is there without the module in it.
        os.makedirs(self.gone)
        self.assertEqual(self.warnings(self.loader(self.gone)),
                         self.says(self.gone + "/rex_crew.lua"))
        # The first of our lines that names a folder counts.
        self.assertIsNone(self.warnings(self.loader(self.here) + self.loader(self.gone)))
        # A line without our marker isn't ours.
        self.assertIsNone(self.warnings('  package.path = "%s/?.lua;" .. path\n' % self.gone))

    def test_the_one_line_of_old_versions(self):
        line = 'require("rex_crew").setup{}' + MARKER + "\n"
        beside = os.path.join(os.path.dirname(self.init_lua), "rex_crew.lua")
        self.assertEqual(self.warnings(line), self.says(beside))
        open(beside, "w").close()
        self.assertIsNone(self.warnings(line))

    def test_the_folders_name_as_lua_wrote_it(self):
        odd = self.path('o"d\\d')
        os.makedirs(odd)
        quoted = odd.replace("\\", "\\\\").replace('"', '\\"')
        self.assertEqual(self.warnings(self.loader(quoted)), self.says(odd + "/rex_crew.lua"))
        open(os.path.join(odd, "rex_crew.lua"), "w").close()
        self.assertIsNone(self.warnings(self.loader(quoted)))
        # \n is a newline, another escaped character itself.
        self.assertEqual(self.warnings(self.loader(self.gone + "\\n\\x")),
                         self.says(self.gone + "\nx/rex_crew.lua"))
        # A second assignment on the line; the first doesn't end as ours do.
        self.assertEqual(
            self.warnings('package.path = "a" package.path = "%s/?.lua;" .. path%s\n'
                          % (self.gone, MARKER)), self.says(self.gone + "/rex_crew.lua"))
        # An escaped slash isn't the one before ?.lua: no folder named, so
        # the old place counts.
        beside = os.path.join(os.path.dirname(self.init_lua), "rex_crew.lua")
        self.assertEqual(self.warnings('package.path = "%s\\/?.lua;" .. path%s\n'
                                       % (self.gone, MARKER)), self.says(beside))

    def test_line_ends_and_bytes(self):
        self.assertEqual(self.warnings("x\r" + self.loader(self.gone).rstrip("\n") + "\rmore"),
                         self.says(self.gone + "/rex_crew.lua"))
        self.assertEqual(self.warnings("x\r\n" + self.loader(self.gone).replace("\n", "\r\n")),
                         self.says(self.gone + "/rex_crew.lua"))
        # Not UTF-8: not read (Rex wouldn't load it either).
        self.assertIsNone(self.warnings(b"\xff\n" + self.loader(self.gone).encode()))
        os.unlink(self.init_lua)
        os.mkdir(self.init_lua)
        self.assertNotIn("warnings", self.ok("-p", "demo", "status", "--json").json())

    def test_rex_config_names_the_file(self):
        mine = self.path("my-init.lua")
        with open(mine, "w") as f:
            f.write(self.loader(self.gone))
        data = self.ok("-p", "demo", "status", "--json", env={"REX_CONFIG": mine}).json()
        self.assertEqual(data["warnings"], [self.says(self.gone + "/rex_crew.lua", mine)])
        # Empty: as not set.
        self.assertIsNone(self.warnings("print(1)\n", REX_CONFIG=""))


class NotAsRexCrewWritesThemTest(RowsCase):
    """State, log and Codex files changed by hand, and presets of another
    shape: each was a traceback."""

    def test_a_re_crew_wait_that_isnt_a_record(self):
        base = self.state("demo")
        for odd in (5, "x", True, ["dev"]):
            with self.subTest(recrew_pending=odd):
                self.write_state("demo", dict(base, recrew_pending=odd))
                rows = self.rows()
                self.assertFalse([n for n, r in rows.items() if "recrew_pending" in r])
                self.table()
                # status saved the state (launch records): the odd part is gone.
                self.assertNotIn("recrew_pending", self.state("demo"))
        self.write_state("demo", dict(base, recrew_pending={
            "dev": 5, "rev": {"action": "close"}, "qa": {}, "oc": {"action": 5}}))
        rows = self.rows()
        self.assertNotIn("recrew_pending", rows["dev"])
        self.assertEqual(rows["rev"]["recrew_pending"], "close")
        self.assertIsNone(rows["qa"]["recrew_pending"])
        self.assertEqual(rows["oc"]["recrew_pending"], 5)
        table, _ = self.table()
        self.assertEqual(self.cells(table["dev"])[3], "")
        self.assertEqual(self.cells(table["qa"])[3], "")
        self.assertEqual(self.cells(table["oc"])[3], "[5 pending: re-crew]")
        self.assertEqual(self.state("demo")["recrew_pending"],
                         {"rev": {"action": "close"}, "qa": {}, "oc": {"action": 5}})

    def test_sessions_that_arent_text(self):
        self.set_slot("leader", session={"a": 1})
        self.set_slot("dev", session=["a"])
        self.set_slot("qa", session=5)
        self.set_slot("rev", started_at=SINCE)
        self.rollout("a", "A")
        rows = self.rows()
        self.assertEqual([rows[n]["session"] for n in ("leader", "dev", "rev", "qa")],
                         [{"a": 1}, ["a"], "A", 5])

    def test_a_start_time_that_isnt_one(self):
        self.rollout("a", "A")
        for odd in (5, True, ["x"], {"a": 1}, "yesterday", "", None):
            with self.subTest(started_at=odd):
                self.set_slot("rev", started_at=odd)
                self.assertIsNone(self.rows()["rev"]["session"])

    def test_a_pending_entry_for_nobody(self):
        path = os.path.join(self.state_home, "projects", "demo.log.jsonl")
        with open(path, "w") as f:
            for entry in ({"status": "pending"}, {"status": "pending", "to": None},
                          {"status": "pending", "to": ["dev"], "text": "x"},
                          {"status": "pending", "to": "dev", "text": 5}):
                f.write(json.dumps(entry) + "\n")
        self.pane("dev")["status"] = [{"state": "working"}]
        rows = self.rows()
        self.assertEqual([r["pending"] for r in rows.values()], [0, 1, 0, 0, 0, 0])
        self.assertEqual(len(self.log()), 4)

    def test_rollouts_of_another_shape(self):
        self.set_slot("rev", started_at=SINCE)
        good = {"id": "A", "cwd": self.root, "timestamp": "2026-01-02T03:03:10Z"}

        def meta(**payload):
            return json.dumps({"type": "session_meta", "payload": dict(good, **payload)}).encode()
        none = [b"[]", b"5", b"null", b'"x"', b"", b"\n" + meta(),
                b'{"type": "session_meta"}', b'{"type": "session_meta", "payload": "x"}',
                b'{"type": "session_meta", "payload": [1]}',
                json.dumps({"type": 5, "payload": good}).encode(),
                meta(cwd=5), meta(cwd=["a"]), meta(cwd="a\x00b"), meta(cwd=self.path("other")),
                meta(id=["a"]), meta(id=5), meta(id={"a": 1}), meta(id=""), meta(id=None),
                meta(id=5, session_id="S"),
                meta().replace(b'"A"', b'"\xff"'),              # not UTF-8
                meta()[:-1],                                      # cut short
                b"\xef\xbb\xbf" + meta()]                        # a byte order mark
        for raw in none:
            with self.subTest(raw=raw):
                self.no_rollouts()
                self.rollout("a", None, raw=raw)
                self.assertIsNone(self.rows()["rev"]["session"])
                self.assertNotIn("session", self.slot("rev"))
        found = [(meta(), "A"), (meta(id=None, session_id="S"), "S"),
                 (meta() + b"\r\n" + b"\xff\n", "A"),            # only its first line is read
                 (b" " + meta() + b" \r\n", "A"),
                 (meta(timestamp=5), "A"), (meta(timestamp=None), "A")]
        for raw, want in found:
            with self.subTest(raw=raw):
                self.no_rollouts()
                self.set_slot("rev", session=None)
                self.rollout("a", None, raw=raw)
                self.assertEqual(self.rows()["rev"]["session"], want)
        # A timestamp that isn't text sorts as none: before every real one.
        self.no_rollouts()
        self.set_slot("rev", session=None)
        self.rollout("a", None, raw=meta(id="REAL"))
        self.rollout("b", None, raw=meta(id="ODD", timestamp=["2020"]))
        self.assertEqual(self.rows()["rev"]["session"], "ODD")

    def test_preset_flags_of_another_shape(self):
        rex = self.fake_rex()
        rex.ps[str(rex.pid(self.b["dev"]))] = "claude --effort high --model=opus e x"
        for flags, want in ((5, None), (True, None), ("--effort", None), ({"--effort": 1}, None),
                            ([5, None, "--effort"], "high"), ([["--effort"]], None),
                            (["e"], "x"), ([], None)):
            with self.subTest(effort_flags=flags):
                self.edit_crew("demo", lambda c: c.update(
                    agents={"claude": {"effort_flags": flags}}))
                self.set_slot("dev", launched=None)
                self.rows()
                rec = self.slot("dev")["launched"]
                self.assertEqual(rec.get("effort"), want)
                self.assertEqual("effort" in rec, bool(want))
                self.assertEqual(rec["model"], "opus")


class LeaderFolderTest(RowsCase):

    def test_a_leader_cwd_that_isnt_text(self):
        # Nothing cleans the leader's "cwd" on reading; looking up the effort
        # Claude Code itself falls back to went through it (a traceback).
        plain = self.rows()["leader"]
        for cwd in (5, ["a"], {"a": 1}, True, ""):
            with self.subTest(cwd=cwd):
                self.edit_crew("demo", lambda cfg, cwd=cwd: cfg["leader"].update(cwd=cwd))
                self.assertEqual(self.rows()["leader"], plain)
                self.assertEqual(self.read_json(self.registry()["demo"]["config"])
                                 ["leader"]["cwd"], cwd)


class ArgumentsTest(RowsCase):

    USAGE = "usage: rex-crew status [-h] [--json] [--tasks]"

    def test_help(self):
        out = self.ok("-p", "demo", "status", "-h").out
        # 3.9 heads them "optional arguments:".
        self.assertEqual(out.replace("optional arguments:", "options:"),
                         self.USAGE + "\n\nshow each member's pane and what its agent is doing\n\n"
                         "options:\n  -h, --help  show this help message and exit\n  --json\n"
                         "  --tasks     also a line for each background shell and subagent a "
                         "Claude Code\n              member runs: what it is, its title and for "
                         "how long\n")
        self.assertEqual(self.rex_calls(), [])

    def test_usage_errors(self):
        r = self.fails("-p", "demo", "status", "--json=1", code=2)
        self.assertEqual(usage_error_key(r.err), {
            "usage": self.USAGE,
            "error": "rex-crew status: error: argument --json: ignored explicit argument"})
        # --js: an option isn't known by its first letters (allow_abbrev=False).
        for extra in (["x"], ["--nope"], ["--json", "x"], ["--js"]):
            with self.subTest(extra=extra):
                r = self.fails("-p", "demo", "status", *extra, code=2)
                self.assertEqual(r.out, "")
                self.assertEqual(usage_error_key(r.err)["error"],
                                 "rex-crew: error: unrecognized arguments: " + extra[-1])
        self.assertEqual(self.rex_calls(), [])


if __name__ == "__main__":
    unittest.main()
