"""Two things Python 3.9's argparse does to a command line and later Pythons
don't, which bin/rex-crew's GuardedParser reads as the later ones do (and the
native side's args.rs with it): "-h=" was a traceback, and a "--" that is
itself the value (an option's own, or a positional's one word) became an empty
list."""

import unittest

from cli.harness import CliCase, both_paths, usage_error_key


@both_paths
class GuardedArgumentsTest(CliCase):

    def test_help_with_an_equals_sign(self):
        root = self.init_crew()
        for args, usage in ((["-h="], "usage: rex-crew [-h] [-p PROJECT] COMMAND ..."),
                            (["log", "-h="],
                             "usage: rex-crew log [-h] [-n LINES] [--pending] [--json]"),
                            (["version", "-h="], "usage: rex-crew version [-h]"),
                            (["mail", "list", "-hh="], None),
                            (["send", "dev", "-h=", "hello"], None)):
            with self.subTest(args=args):
                r = self.run_cli(*args, cwd=root)
                self.assertEqual((r.code, r.out), (2, ""), r)
                self.assertNotIn("Traceback", r.err)
                key = usage_error_key(r.err)
                self.assertEqual(key["error"].partition(": error: ")[2],
                                 "argument -h/--help: ignored explicit argument")
                if usage:
                    self.assertEqual(key["usage"], usage)
        # After "--" it is a word like any other.
        r = self.fails("brief", "--", "-h=", cwd=root)
        self.assertEqual(r.err, "rex-crew: no crew member named '-h='\n")
        self.assertEqual(self.rex_calls(), [])

    def test_two_dashes_as_an_options_own_value(self):
        root = self.init_crew()
        # The text "--", not an empty list.
        self.ok("add", "dev", "--role=--", "--arg=--", cwd=root)
        dev = self.crew_json("demo")["crew"][0]
        self.assertEqual((dev["role"], dev["args"]), ("--", ["--"]))
        r = self.run_cli("log", "-n=--", cwd=root)
        self.assertEqual((r.code, r.out), (2, ""), r)
        self.assertEqual(usage_error_key(r.err)["error"],
                         "rex-crew log: error: argument -n/--lines: invalid int value:")
        r = self.fails("set", "model", "x", "--for=--", cwd=root)
        self.assertEqual(r.err, "rex-crew: no crew member '--'\n")
        r = self.fails("init", "--root", self.project_dir("other"), "--name=--")
        self.assertEqual(r.err, "rex-crew: bad project name '--' (use a-z, 0-9, - and _)\n")
        # The same for a positional whose one word is a "--" after the first.
        r = self.fails("set", "--", "effort", "--", cwd=root)
        self.assertIn("rex-crew: no agent of this crew takes effort '--' (claude: ", r.err)
        # Between the words, "--" still only ends the options.
        self.ok("add", "--role=--", "--", "qa", cwd=root)
        self.assertEqual(self.crew_json("demo")["crew"][-1]["role"], "--")


if __name__ == "__main__":
    unittest.main()
