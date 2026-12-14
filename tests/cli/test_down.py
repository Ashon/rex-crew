"""`down`: the crew's panes close, the leader's stays, and the state keeps
everything but the panes."""

import fcntl
import os
import unittest

from cli.harness import both_paths, usage_error_key
from cli.test_status_rows import RowsCase


@both_paths
class DownTest(RowsCase):
    CREW = ("dev:claude", "rev:codex", "sh:shell")

    def closes(self):
        return [c["argv"] for c in self.rex_calls() if c["argv"][:2] == ["block", "close"]]

    def close(self, name):
        return ["block", "close", "-s", self.b[name], self.b[name]]

    def panes(self):
        """The members whose panes are still open in the fake Rex."""
        open_ = self.fake_rex().blocks
        return [name for name in ["leader"] + [c.split(":")[0] for c in self.CREW]
                if self.b[name] in open_]

    def test_every_crew_pane_closes_and_the_leader_stays(self):
        self.set_slot("dev", session="S", launched={"pid": 1, "effort": "high", "model": None})
        r = self.ok("-p", "demo", "down")
        self.assertEqual((r.out, r.err), ("closed dev\nclosed rev\nclosed sh\n", ""))
        self.assertEqual(self.closes(), [self.close("dev"), self.close("rev"), self.close("sh")])
        self.assertEqual(self.panes(), ["leader"])
        st = self.state("demo")
        self.assertEqual(st["leader"]["block_id"], self.b["leader"])
        for name in ("dev", "rev", "sh"):
            self.assertNotIn("block_id", st["crew"][name])
        # Everything else about a member is kept: `open` starts it again.
        self.assertEqual(st["crew"]["dev"]["session"], "S")
        self.assertEqual(st["crew"]["dev"]["launched"],
                         {"pid": 1, "effort": "high", "model": None})
        # Again: nothing is open, nothing is said.
        r = self.ok("-p", "demo", "down")
        self.assertEqual((r.out, r.err), ("", ""))
        self.assertEqual(len(self.closes()), 3)

    def test_only_the_named_ones_in_the_order_given(self):
        r = self.ok("-p", "demo", "down", "sh", "dev")
        self.assertEqual((r.out, r.err), ("closed sh\nclosed dev\n", ""))
        self.assertEqual(self.closes(), [self.close("sh"), self.close("dev")])
        self.assertEqual(self.panes(), ["leader", "rev"])
        self.assertEqual(self.slot("rev")["block_id"], self.b["rev"])

    def test_names_that_are_nobodys(self):
        # The leader, a stranger, the same name twice: passed over, not errors.
        before = self.state("demo")
        r = self.ok("-p", "demo", "down", "leader", "ghost", "dev", "dev", "")
        self.assertEqual((r.out, r.err), ("closed dev\n", ""))
        self.assertEqual(self.panes(), ["leader", "rev", "sh"])
        st = self.state("demo")
        self.assertEqual(sorted(st["crew"]), sorted(before["crew"]))
        self.assertEqual(st["leader"], before["leader"])

    def test_a_pane_that_is_gone_already(self):
        rex = self.fake_rex()
        del rex.blocks[self.b["rev"]]
        rex.save()
        r = self.ok("-p", "demo", "down")
        self.assertEqual((r.out, r.err), ("closed dev\nclosed sh\n", ""))
        self.assertNotIn("block_id", self.slot("rev"))
        self.assertEqual(self.closes(), [self.close("dev"), self.close("sh")])

    def test_a_pane_that_wont_close(self):
        self.pane("dev")["fails"] = ["close"]
        self.pane("sh")["fails"] = ["close"]
        r = self.fails("-p", "demo", "down")
        self.assertEqual(r.out, "closed rev\n")
        self.assertEqual(r.err,
                         "rex-crew: couldn't close dev (%s): error: fake rex: close fails here\n"
                         "rex-crew: couldn't close sh (%s): error: fake rex: close fails here\n"
                         "rex-crew: dev, sh still open\n" % (self.b["dev"], self.b["sh"]))
        # They run on, so they stay in the state; the one that closed doesn't.
        self.assertEqual(self.slot("dev")["block_id"], self.b["dev"])
        self.assertEqual(self.slot("sh")["block_id"], self.b["sh"])
        self.assertNotIn("block_id", self.slot("rev"))
        self.assertEqual(self.panes(), ["leader", "dev", "sh"])
        # The crew's lock is let go after the failure too.
        with open(os.path.join(self.state_home, "projects", "demo.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_sessions_are_learned_before_the_panes_go(self):
        self.pane("dev")["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S1"]}]
        self.ok("-p", "demo", "down", "dev")
        self.assertEqual(self.slot("dev")["session"], "S1")

    def test_pane_ids_that_arent_as_rex_crew_writes_them(self):
        self.set_slot("dev", block_id=5)
        self.set_slot("rev", block_id=["x"])
        self.set_slot("sh", block_id="")
        r = self.ok("-p", "demo", "down")
        self.assertEqual((r.out, r.err), ("", ""))
        self.assertEqual(self.closes(), [])
        for name in ("dev", "rev", "sh"):
            self.assertNotIn("block_id", self.slot(name))

    def test_a_name_that_isnt_utf8(self):
        # The state's names are text: this one is nobody's.
        r = self.ok("-p", "demo", "down", os.fsdecode(b"caf\xe9 \xff"), "rev")
        self.assertEqual((r.out, r.err), ("closed rev\n", ""))
        self.assertEqual(self.panes(), ["leader", "dev", "sh"])

    def test_no_rex(self):
        before = self.state("demo")
        no_rex = self.path("no-rex")
        r = self.fails("-p", "demo", "down", env={"REX_BIN": no_rex})
        self.assertEqual((r.out, r.err), ("", "rex-crew: can't run rex at %s: "
                                          "No such file or directory\n" % os.path.realpath(no_rex)))
        self.assertEqual(self.state("demo"), before)

    def test_help_and_usage(self):
        out = self.ok("-p", "demo", "down", "-h").out
        self.assertEqual(out.replace("optional arguments:", "options:"),
                         "usage: rex-crew down [-h] [names ...]\n\n"
                         "close crew panes (the leader pane stays)\n\n"
                         "positional arguments:\n  names       crew names (default: all)\n\n"
                         "options:\n  -h, --help  show this help message and exit\n")
        r = self.fails("-p", "demo", "down", "--nope", code=2)
        self.assertEqual(usage_error_key(r.err)["error"],
                         "rex-crew: error: unrecognized arguments: --nope")
        self.assertEqual(self.rex_calls(), [])


if __name__ == "__main__":
    unittest.main()
