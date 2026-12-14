"""The server an action names (REX_CREW_SERVER_INSTANCE): a command that
talks to Rex first makes sure the rex CLI reaches that server, and refuses
with one line when it doesn't, whatever `rex whoami` answers."""

import os
import unittest

from cli.harness import CliCase, both_paths


@both_paths
class PinnedServerTest(CliCase):

    def setUp(self):
        super().setUp()
        self.root = self.init_crew()
        self.blocks = self.crew_tab()
        self.rex = self.fake_rex()
        self.rex.blocks[self.blocks["dev"]]["screen"] = "one\ntwo\n"

    def peek(self, instance="fake-instance", **env):
        return self.run_cli("peek", "dev", cwd=self.root,
                            env=dict({"REX_CREW_SERVER_INSTANCE": instance}, **env))

    def asked(self):
        return [call["argv"] for call in self.rex_calls()]

    def refusal(self, reached, server="unset", want="fake-instance"):
        return ("rex-crew: the rex CLI reaches server %s (REX_SERVER=%s), not the one that ran "
                "this action (%s); refusing to act on it\n" % (reached, server, want))

    def test_the_server_it_names(self):
        r = self.peek()
        self.assertEqual((r.code, r.out, r.err), (0, "one\ntwo\n", ""))
        self.assertEqual(self.asked()[0], ["whoami", "--json"])
        # Outside an action nothing is asked.
        r = self.peek(instance="")
        self.assertEqual((r.code, r.out), (0, "one\ntwo\n"))
        self.assertNotIn(["whoami", "--json"], self.asked()[2:])

    def test_another_server(self):
        r = self.peek(instance="other")
        self.assertEqual((r.code, r.out, r.err),
                         (1, "", self.refusal("fake-instance", want="other")))
        r = self.peek(instance="other", REX_SERVER="unix:///tmp/x.sock")
        self.assertEqual(r.err, self.refusal("fake-instance", "unix:///tmp/x.sock", "other"))
        # Nothing else was asked of Rex.
        self.assertEqual(self.asked(), [["whoami", "--json"]] * 2)

    def test_answers_that_name_no_server(self):
        for answer, reached in (
                ({"host_id": "h"}, "?(no answer)"),
                ({"instance_id": None}, "?(no answer)"),
                ({"instance_id": ""}, "?(no answer)"),
                ({"instance_id": 0}, "?(no answer)"),
                ({"instance_id": 5}, "5"),
                ({"instance_id": ["fake-instance"]}, "['fake-instance']"),
                ({"instance_id": True}, "True"),
                # Not an object: each was a traceback before.
                (["fake-instance"], "?(no answer)"),
                ("fake-instance", "?(no answer)"),
                (7, "?(no answer)"),
                (None, "?(no answer)"),
                ({"code": 0, "out": "not json", "err": ""}, "?(no answer)"),
                ({"code": 0, "out": "", "err": ""}, "?(no answer)"),
                ({"code": 0, "out": "", "err": "a warning\n"}, "?(no answer)"),
                # rex failed: what it said, first line only.
                ({"code": 1, "out": "", "err": "\n no server at all \nsecond line\n"},
                 "?(no server at all )"),
                ({"code": 1, "out": "said on stdout\nmore", "err": " \n"}, "?(said on stdout)"),
                ({"code": 3, "out": "", "err": ""}, "?(exit status 3)"),
                ({"code": 1, "out": '{"instance_id": "fake-instance"}', "err": "no"}, "?(no)")):
            with self.subTest(answer=answer):
                self.rex.answers["whoami"] = answer
                r = self.peek()
                self.assertEqual((r.code, r.out, r.err), (1, "", self.refusal(reached)))

    def test_a_rex_that_cant_run(self):
        gone = self.path("no-such-rex")
        r = self.peek(REX_BIN=gone)
        self.assertEqual((r.code, r.out, r.err), (1, "", self.refusal(
            "?([Errno 2] No such file or directory: %r)" % gone)))
        plain = self.path("plain-file")
        with open(plain, "w") as f:
            f.write("not a program\n")
        r = self.peek(REX_BIN=plain)
        self.assertEqual((r.code, r.out, r.err), (1, "", self.refusal(
            "?([Errno 13] Permission denied: %r)" % plain)))
        # Without an action's server, the same rex is the usual error.
        r = self.peek(instance="", REX_BIN=gone)
        self.assertEqual((r.code, r.out, r.err), (
            1, "", "rex-crew: can't run rex at %s: No such file or directory\n" % gone))


if __name__ == "__main__":
    unittest.main()
