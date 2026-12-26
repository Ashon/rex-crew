"""The shared golden fixtures (tests/fixtures), read by `cargo test`.

pure/NAME.json is {"function", "about", "cases": [...]}: inputs to one of the
native build's pure functions and what the frozen Python gave for them, checked
against both until the Python was removed (0.6.x). vt/*.vt are raw `format vt`
screens. What is left here is the fixtures' own bookkeeping (each table names
its function, a cargo test reads it, every screen is used) and argparse.json,
whose oracle is real argparse rather than the Python: the specs, the native
commands' own parsers (`rex-crew-native --specs`; cargo test checks the fixture
holds exactly those), built with the frozen Python's parser classes (copied
below), must still give each case's answer and each spec's usage.
"""

import argparse
import contextlib
import io
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
RUST = os.path.join(ROOT, "rust", "src")
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # cli.harness, also when this is run without tests/run.py

import guard  # noqa: E402,F401  (no build is started on the user's own home)


def load(name):
    with open(os.path.join(FIXTURES, "pure", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


# -- the argparse oracle ---------------------------------------------------------
# The frozen Python's own parser classes (libexec/rex-crew.py as of 0.6.0), as
# they were: the native front (cli.rs) and args.rs follow what these do.

def positive_seconds(text):
    """argparse type: a finite number of seconds above zero."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number of seconds" % text)
    if not (0 < value < float("inf")):
        raise argparse.ArgumentTypeError("seconds must be a finite number above 0, not %r"
                                         % text)
    return value


class FixedWidthHelp(argparse.HelpFormatter):
    """Usage and help wrapped for an 80-column terminal, whatever $COLUMNS or
    the terminal says: argparse's own width when it finds neither. The text
    is then the same in a pane of any width, in a pipe, and from the native
    build, which doesn't re-wrap."""

    def __init__(self, prog, **kw):
        kw["width"] = 78
        super().__init__(prog, **kw)


class GuardedParser(argparse.ArgumentParser):
    """argparse, without two things Python 3.9's does and later ones don't:
    a crash on "-h=" (it indexes the empty text after the "="; -h is the only
    short flag rex-crew has), and a "--" that is itself the value stored as
    an empty list: an option's own (--role=--), or the one word of a
    positional after the "--" that ends the options (`set -- effort --`).
    There the value is the text "--"."""

    def __init__(self, *args, **kw):
        kw.setdefault("formatter_class", FixedWidthHelp)
        super().__init__(*args, **kw)

    def _get_values(self, action, arg_strings):
        if arg_strings == ["--"] and (action.nargs is None or
                                      (action.option_strings and action.nargs == "*")):
            value = self._get_value(action, "--")
            self._check_value(action, value)
            return value if action.nargs is None else [value]
        return super()._get_values(action, arg_strings)

    def parse_known_args(self, args=None, namespace=None):
        try:
            return self.guarded_parse(args, namespace)
        except IndexError:
            # Only that crash: any other IndexError is a bug to see.
            if "-h=" not in (sys.argv[1:] if args is None else args):
                raise
            self.error("argument -h/--help: ignored explicit argument ''")

    def guarded_parse(self, args, namespace):
        return super().parse_known_args(args, namespace)


class CrewParser(GuardedParser):
    """A subcommand parser. With intermixed set, options may come after the
    positionals too: `send NAME --from ME "msg"` (agents type it that way)
    works like `send --from ME NAME "msg"`. Plain argparse takes NAME, gives the
    message nothing, then rejects "msg" as an unrecognized argument."""

    intermixed = False

    def guarded_parse(self, args, namespace):
        # A "--" (before a message word that starts with "-") gets the plain
        # parser: Python 3.9's intermixed parser drops it.
        if not self.intermixed or "--" in (args or ()):
            return super().guarded_parse(args, namespace)
        # parse_known_intermixed_args calls parse_known_args itself on older
        # Pythons: the flag is off for those inner calls.
        self.intermixed = False
        try:
            return self.parse_known_intermixed_args(args, namespace)
        finally:
            self.intermixed = True


ARGPARSE_TYPES = {"int": int, "positive_seconds": positive_seconds}


def argparse_parser(spec):
    """The parsers the frozen Python's build_parser() made for one command
    described by spec: {"command", "usage", "args": [{"opt": [flags], or
    "pos": name, and "flag", "append", "nargs", "type", "choices", "default",
    "dest", "metavar", "hidden"}], "exclusive": [[flags of a required
    group]], "intermixed": True for a parser that takes its options after
    the positionals too}. Returns (top, sub)."""
    top = GuardedParser(prog="rex-crew", allow_abbrev=False)
    top.add_argument("-p", "--project")
    subs = top.add_subparsers(dest="command", metavar="COMMAND", parser_class=CrewParser)
    sp = subs.add_parser(spec["command"], allow_abbrev=False)
    sp.intermixed = bool(spec.get("intermixed"))
    groups = {}
    for flags in spec.get("exclusive", []):
        group = sp.add_mutually_exclusive_group(required=True)
        groups.update((flag, group) for flag in flags)
    for arg in spec["args"]:
        kw = {}
        if arg.get("flag"):
            kw["action"] = "store_true"
        if arg.get("append"):
            kw["action"] = "append"
        if arg.get("type"):
            kw["type"] = ARGPARSE_TYPES[arg["type"]]
        if arg.get("hidden"):
            kw["help"] = argparse.SUPPRESS
        for key in ("nargs", "choices", "default", "dest", "metavar"):
            if key in arg:
                kw[key] = arg[key]
        if "pos" in arg:
            sp.add_argument(arg["pos"], **kw)
        else:
            groups.get(arg["opt"][0], sp).add_argument(*arg["opt"], **kw)
    return top, sp


@contextlib.contextmanager
def eighty_columns():
    """argparse wraps its usage to the terminal's width: 80 here, whatever
    the terminal the tests run in."""
    was = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = "80"
    try:
        yield
    finally:
        if was is None:
            del os.environ["COLUMNS"]
        else:
            os.environ["COLUMNS"] = was


def usage_line(parser):
    with eighty_columns():
        return parser.format_usage().rstrip("\n")


def argparse_bytes(value):
    """Text as the fixture holds it: itself, or {"hex"} when it has bytes
    that aren't UTF-8 (argv's surrogates)."""
    if isinstance(value, list):
        return [argparse_bytes(v) for v in value]
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return {"hex": value.encode("utf-8", "surrogateescape").hex()}
    return value


def argparse_case(command, argv):
    """What the parser for one of argparse.json's specs makes of argv (its items text, or {"hex"} for other
    bytes): {"values"}, {"help": True}, or for a usage error (exit 2) what
    usage_error_key() keeps of it."""
    from cli.harness import usage_error_key
    spec = load("argparse")["specs"][command] if isinstance(command, str) else command
    top, sp = argparse_parser(spec)
    usage = usage_line(sp)
    if usage != spec["usage"]:
        return {"usage is": usage}
    argv = [bytes.fromhex(a["hex"]).decode("utf-8", "surrogateescape") if isinstance(a, dict)
            else a for a in argv]
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), eighty_columns():
            ns = top.parse_args([spec["command"]] + argv)
    except SystemExit as e:
        if e.code == 0:
            return {"help": True}
        return usage_error_key(err.getvalue().encode("utf-8", "backslashreplace").decode("utf-8"))
    values = dict(vars(ns))
    del values["command"], values["project"]
    return {"values": {k: argparse_bytes(v) for k, v in values.items()}}




def pure_names():
    return sorted(n[:-5] for n in os.listdir(os.path.join(FIXTURES, "pure"))
                  if n.endswith(".json"))


def rust_readers():
    """The Rust sources that read fixtures, by their text."""
    found = {}
    for top, _, files in os.walk(RUST):
        for n in files:
            if n.endswith(".rs"):
                with open(os.path.join(top, n), encoding="utf-8") as f:
                    text = f.read()
                if "fixtures" in text:
                    found[os.path.relpath(os.path.join(top, n), RUST)] = text
    return found


class PureFixturesTest(unittest.TestCase):

    def test_every_table_names_its_function(self):
        names = pure_names()
        self.assertIn("slugify", names)
        for name in names:
            with self.subTest(fixture=name):
                fixture = load(name)
                self.assertEqual(fixture["function"], name)
                self.assertTrue(fixture.get("cases") or name == "cycle", name)

    def test_every_table_is_read_by_a_cargo_test(self):
        # By name: "pure/NAME.json" spelled out, or fixture("NAME") with the
        # folder in a helper (start.rs, timefmt.rs...).
        readers = rust_readers()
        for name in pure_names():
            with self.subTest(fixture=name):
                pattern = re.compile(r'pure/%s\.json|\(\s*"%s"\s*\)' % (re.escape(name),
                                                                        re.escape(name)))
                self.assertTrue([f for f, text in readers.items() if pattern.search(text)],
                                "no cargo test reads pure/%s.json" % name)

    def test_argparse_cases(self):
        """Real argparse, as the specs build it, still says what the fixture
        says (the native side is checked against the same cases by cargo)."""
        cases = load("argparse")["cases"]
        self.assertGreaterEqual(len(cases), 100)
        for case in cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(argparse_case(*case["args"]), case["want"])

    def test_argparse_as_3_9_reads_it(self):
        """The cases only Python 3.9 reads this way: the native side follows it."""
        cases = load("argparse")["cases_3_9"]
        self.assertGreaterEqual(len(cases), 14)
        if sys.version_info[:2] != (3, 9):
            self.skipTest("these are Python 3.9's readings")
        for case in cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(argparse_case(*case["args"]), case["want"])

    def test_every_screen_is_used(self):
        used = {c.get("screen") for name in ("prompt_input", "background_on_screen",
                                             "model_error")
                for c in load(name)["cases"]}
        files = {n for n in os.listdir(os.path.join(FIXTURES, "vt")) if n.endswith(".vt")}
        self.assertEqual(files, used - {None})


if __name__ == "__main__":
    unittest.main()
