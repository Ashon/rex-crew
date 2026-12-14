"""The fake rex, the fake ps and the file helpers behave as the tests expect."""

import json
import os
import subprocess
import unittest

from cli.harness import CliCase, session_dir


class FakeRexTest(CliCase):

    def rex(self, *args):
        self.fake_rex().save()
        p = subprocess.run([self.env["REX_BIN"]] + list(args), env=self.env,
                           capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr

    def test_discovery(self):
        rex = self.fake_rex()
        sid = rex.session("main")
        wid = rex.window(sid, "demo")
        b = rex.block(wid, "dev", agent="claude", state="working", msg="tests")
        rex.block(wid, "gone", block_id="block:x")
        code, out, _ = self.rex("api", "call", "session.list", "{}")
        self.assertEqual((code, json.loads(out)),
                         (0, {"sessions": [{"session_id": sid, "label": "main"}]}))
        for target in (sid, b):  # a block id names its session
            code, out, _ = self.rex("api", "call", "-s", target, "session.list_blocks", "{}")
            blocks = json.loads(out)["blocks"]
            self.assertEqual([x["block_id"] for x in blocks], [b, "block:x"])
            self.assertEqual(blocks[0], {"block_id": b, "window_id": wid, "label": "dev",
                                         "placement": "placed"})
        code, _, err = self.rex("api", "call", "-s", "session:nope", "session.list_blocks", "{}")
        self.assertEqual(code, 1)

    def test_block_calls(self):
        rex = self.fake_rex()
        wid = rex.window(rex.session(), "demo")
        b = rex.block(wid, "dev", agent="codex", state="idle", screen="hello\n")
        sh = rex.block(wid, "term")
        call = lambda block, method: json.loads(
            self.rex("block", "call", "-s", block, "-b", block, method)[1])
        self.assertEqual(call(b, "process")["foreground"],
                         {"argv0": "codex", "name": "codex", "pid": rex.pid(b)})
        self.assertEqual(call(sh, "process"), {"foreground": {"argv0": "-zsh", "name": "zsh"}})
        self.assertEqual(call(b, "program_status")["records"][0]["state"], "idle")
        self.assertEqual(call(sh, "program_resume_records"), {"records": []})
        self.assertEqual(call(b, "format"), {"content": "hello\n"})
        self.assertEqual(self.rex("capture", "-s", b, "-b", b, "--trim", "--unwrap")[1], "hello\n")
        code, _, err = self.rex("block", "call", "-s", "block:no", "-b", "block:no", "process")
        self.assertEqual((code, err), (1, "error: block not found: block:no\n"))

    def test_a_block_is_found_only_in_its_session(self):
        rex = self.fake_rex()
        b = rex.block(rex.window(rex.session("one"), "w"), "dev")
        other = rex.block(rex.window(rex.session("two"), "w"), "x")
        self.assertEqual(self.rex("block", "call", "-s", b, "-b", b, "process")[0], 0)
        # -b alone looks in the caller's session (REX_BLOCK's), as Rex does
        self.assertEqual(self.rex("block", "call", "-b", b, "process")[0], 1)
        self.env["REX_BLOCK"] = other
        self.assertEqual(self.rex("capture", "-b", b, "--trim")[0], 1)
        self.env["REX_BLOCK"] = b
        self.assertEqual(self.rex("capture", "-b", b, "--trim")[0], 0)
        sid = rex.sessions[1]["session_id"]
        self.assertEqual(self.rex("block", "call", "-s", sid, "-b", b, "process")[0], 1)

    def test_close_window(self):
        rex = self.fake_rex()
        sid = rex.session()
        wid, other = rex.window(sid, "demo"), rex.window(sid, "web")
        a, b = rex.block(wid, "leader"), rex.block(wid, "dev")
        keep = rex.block(other, "x")
        payload = json.dumps({"session_id": sid, "window_id": wid})
        self.assertEqual(self.rex("api", "call", "-s", sid, "session.close_window", payload)[0], 0)
        rex.load()
        self.assertEqual((list(rex.windows), list(rex.blocks)), ([other], [keep]))
        self.assertEqual(rex.get("closed_windows"), [wid])
        code, _, err = self.rex("api", "call", "-s", sid, "session.close_window", payload)
        self.assertEqual((code, err), (1, "error: window not found: %s\n" % wid))

    def test_a_pane_that_wont_close(self):
        rex = self.fake_rex()
        sid = rex.session()
        b = rex.block(rex.window(sid, "demo"), "dev")
        rex.blocks[b]["fails"] = ["close"]
        rex.save()
        self.assertEqual(self.rex("block", "close", "-s", b, b),
                         (1, "", "error: fake rex: close fails here\nand a second line\n"))
        rex.load()
        self.assertIn(b, rex.blocks)
        self.assertIsNone(rex.get("closed"))
        rex.blocks[b]["fails"] = []
        rex.save()
        self.assertEqual(self.rex("block", "close", "-s", b, b)[0], 0)
        rex.load()
        self.assertEqual((list(rex.blocks), rex.get("closed")), ([], [b]))

    def test_fake_pids_are_never_real(self):
        self.init_crew()
        b = self.crew_tab()
        rex = self.fake_rex()
        pids = [rex.pid(x) for x in b.values()]
        self.assertTrue(all(p > 2 ** 22 for p in pids), pids)
        self.assertTrue(all(int(p) > 2 ** 22 for p in rex.ps), rex.ps)

    def test_answers_hosts_and_unsupported_calls(self):
        rex = self.fake_rex()
        self.assertEqual(json.loads(self.rex("whoami", "--json")[1])["instance_id"], "fake-instance")
        rex.answers["hosts"] = {"hosts": [{"label": "pro"}]}
        rex.answers["actions"] = {"code": 3, "out": "", "err": "boom"}
        self.assertEqual(json.loads(self.rex("hosts", "--json")[1]), {"hosts": [{"label": "pro"}]})
        self.assertEqual(self.rex("actions", "--json"), (3, "", "boom\n"))
        rex.remotes["pro"] = {"answers": {"whoami": {"host_id": "pro-host"}}}
        out = self.rex("-S", "pro", "--timeout", "2s", "whoami", "--json")[1]
        self.assertEqual(json.loads(out), {"host_id": "pro-host"})
        self.assertEqual(self.rex("-S", "far", "whoami", "--json")[0], 1)
        code, _, err = self.rex("api", "call", "session.nothing", "{}")
        self.assertEqual((code, err), (2, "fake rex: unsupported: api call session.nothing {}\n"))
        self.assertEqual(self.rex_calls()[-1]["argv"], ["api", "call", "session.nothing", "{}"])

    def test_ps_answers_only_for_the_worlds_pids(self):
        ps = os.path.join(session_dir(), "bin", "ps")
        run = lambda pid: subprocess.run([ps, "-o", "command=", "-p", str(pid)], env=self.env,
                                         capture_output=True, text=True)
        self.assertEqual(run(os.getpid()).returncode, 1)  # a real process: not seen
        rex = self.fake_rex()
        b = rex.block(rex.window(rex.session(), "w"), "dev", agent="claude",
                      command="claude --effort high")
        rex.save()
        self.assertEqual(run(rex.pid(b)).stdout, "claude --effort high\n")
        self.assertEqual(self.ps_calls()[-1]["argv"], ["-o", "command=", "-p", str(rex.pid(b))])
        # A command line of any bytes.
        rex.ps[str(rex.pid(b))] = {"hex": b"claude \xff".hex()}
        rex.save()
        p = subprocess.run([ps, "-o", "command=", "-p", str(rex.pid(b))], env=self.env,
                           capture_output=True)
        self.assertEqual(p.stdout, b"claude \xff\n")


class WorldEditsTest(CliCase):

    def test_edits_survive_a_wait(self):
        self.init_crew()
        b = self.crew_tab()
        self.ok("status", cwd=self.registry()["demo"]["root"])
        self.fake_rex().blocks[b["dev"]]["stubborn"] = True
        self.wait_until(lambda: True)
        self.assertTrue(self.fake_rex().blocks[b["dev"]]["stubborn"])


class FileHelpersTest(CliCase):

    def test_snapshot_changes_and_edits(self):
        root = self.init_crew()
        before = self.snapshot()
        self.edit_crew("demo", lambda c: c["crew"].append({"name": "x", "agent": "claude"}))
        self.edit_state("demo", lambda s: s.update(note=1))
        self.assertEqual(self.changes(before), {
            "added": ["state/projects/demo.json"], "removed": [],
            "changed": ["config/crews/demo/crew.json"]})
        self.assertEqual(self.state("demo"), {"crew": {}, "note": 1})
        self.assertUnchanged(self.snapshot())
        # a snapshot of other roots is compared over those roots
        part = self.snapshot(self.config_home)
        self.edit_state("demo", lambda s: s.update(note=2))
        self.assertUnchanged(part)
        self.edit_crew("demo", lambda c: c.update(brief="x"))
        self.assertEqual(self.changes(part)["changed"], ["config/crews/demo/crew.json"])
        self.assertEqual(os.path.basename(root), "demo")


if __name__ == "__main__":
    unittest.main()
