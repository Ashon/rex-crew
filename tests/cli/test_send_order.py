"""`send` and `report` take their options before or after the positionals:
agents type `send NAME --from ME "msg"` as often as `send --from ME NAME "msg"`.
With no Rex to reach, `send` queues in the project's outbox and `report` goes
to the leader's mailbox, so both are visible as files."""

import json
import os
import shlex
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class SendOrderTest(CliCase):
    def setUp(self):
        super().setUp()
        self.root = self.init_crew("demo", ("dev:claude", "rev:codex"))
        self.outbox = os.path.join(self.root, ".rex-crew", "outbox", "demo")

    def queued(self):
        """The outbox messages, oldest first, as (from, to, text)."""
        rows = []
        for name in sorted(os.listdir(self.outbox)):
            if name.endswith(".json"):
                m = self.read_json(self.outbox, name)
                rows.append((m["from"], m["to"], m["text"]))
        return rows

    def mailbox(self):
        with open(os.path.join(self.state_home, "projects", "demo.mail.jsonl")) as f:
            return [(m["from"], m["text"]) for m in map(json.loads, f)]

    def test_send_options_before_or_after_the_name(self):
        for argv in (["send", "--from", "rev", "dev", "hi", "there"],
                     ["send", "dev", "--from", "rev", "hi", "there"],
                     ["send", "dev", "hi", "there", "--from", "rev"],
                     ["send", "dev", "--force", "--from", "rev", "hi", "there"]):
            r = self.ok("-p", "demo", *argv)
            self.assertIn("queued for dev", r.out, argv)
        self.assertEqual(self.queued(), [("rev", "dev", "hi there")] * 4)

    def test_report_options_before_or_after_the_message(self):
        self.ok("-p", "demo", "report", "--from", "dev", "done: x")
        self.ok("-p", "demo", "report", "done: y", "--from", "dev")
        self.assertEqual(self.mailbox(), [("dev", "done: x"), ("dev", "done: y")])

    def test_a_double_dash_still_ends_the_options(self):
        # The only way to send a message word that starts with "-".
        self.ok("-p", "demo", "send", "--from", "rev", "--", "dev", "-x")
        self.ok("-p", "demo", "send", "--from", "rev", "dev", "--", "-y")
        self.assertEqual(self.queued(), [("rev", "dev", "-x"), ("rev", "dev", "-y")])
        self.ok("-p", "demo", "report", "--from", "dev", "--", "-x")
        self.ok("-p", "demo", "report", "--from", "dev", "--", "--force", "y")
        self.assertEqual(self.mailbox(), [("dev", "-x"), ("dev", "--force y")])

    def test_unknown_options_still_fail(self):
        r = self.fails("-p", "demo", "send", "dev", "--bogus", "x", code=2)
        self.assertIn("unrecognized arguments: --bogus", r.err)
        self.assertFalse(os.path.exists(self.outbox))

    def test_the_command_a_member_brief_gives_works(self):
        brief = self.ok("-p", "demo", "brief", "rev").lines()
        i = brief.index("- To ask another member directly:")
        line = brief[i + 1].strip()
        self.assertRegex(line, r' send --from rev NAME "<message>"$')
        argv = shlex.split(line)
        self.assertEqual(os.path.basename(argv[0]), "rex-crew")
        argv = [{"NAME": "dev", "<message>": "a question"}.get(a, a) for a in argv[1:]]
        self.ok(*argv)
        self.assertEqual(self.queued(), [("rev", "dev", "a question")])


if __name__ == "__main__":
    unittest.main()
