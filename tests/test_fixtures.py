"""The shared golden fixtures (tests/fixtures): pure functions' inputs and the
outputs bin/rex-crew gives, read here and, after the port, by `cargo test`.

pure/NAME.json is {"function", "about", "cases": [{"name", "args", "want"}]};
the case passes when NAME(*args) == want. A few files need an adapter (below).
vt/*.vt are raw `format vt` screens, read as UTF-8 with nothing translated.
"""

import argparse
import contextlib
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIXTURES = os.path.join(HERE, "fixtures")
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # cli.harness, also when this is run without tests/run.py

import guard  # noqa: E402,F401  (no build is started on the user's own home)

os.environ.setdefault("REX_CREW_HOSTS", "")
# The frozen Python (bin/rex-crew runs it under REX_CREW_IMPL=python).
rc = SourceFileLoader("rexcrew_fixtures",
                      os.path.join(ROOT, "libexec", "rex-crew.py")).load_module()


def load(name):
    with open(os.path.join(FIXTURES, "pure", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def read_vt(name):
    if name is None:
        return None
    with open(os.path.join(FIXTURES, "vt", name), encoding="utf-8", newline="") as f:
        return f.read()


def program_state(answer, session):
    rex = rc.Rex.__new__(rc.Rex)  # no find_rex(), no subprocess
    rex.block_call = lambda block, method: answer
    return rex.program_state("B", session)


def iso_time(text):
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=datetime.timezone.utc).timestamp()


def find_codex_session_case(case, now):
    """Write the case's rollout files under a temporary CODEX_HOME and ask
    find_codex_session, with the clock at `now`."""
    base = tempfile.mkdtemp(prefix="rex-crew-codex-")
    saved = os.environ.get("CODEX_HOME"), rc.TEST_CLOCK
    try:
        places = {"{work}": os.path.join(base, "work"), "{other}": os.path.join(base, "other"),
                  "{link}": os.path.join(base, "link")}
        os.makedirs(places["{work}"])
        os.makedirs(places["{other}"])
        os.symlink(places["{work}"], places["{link}"])

        def fill(text):
            for k, v in places.items():
                text = text.replace(k, v)
            return text

        home = os.path.join(base, "codex")
        os.makedirs(home)
        for f in case["files"]:
            path = os.path.join(home, f["path"])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as out:
                out.write(fill(f["text"]))
            t = iso_time(f.get("mtime", now))
            os.utime(path, (t, t))
        clock = os.path.join(base, "clock.json")
        with open(clock, "w") as out:
            json.dump({"wall": iso_time(now), "mono": 0}, out)
        os.environ["CODEX_HOME"] = home
        rc.TEST_CLOCK = clock
        return rc.find_codex_session(fill(case["cwd"]), case["since"], set(case["taken"]))
    finally:
        if saved[0] is None:
            os.environ.pop("CODEX_HOME", None)
        else:
            os.environ["CODEX_HOME"] = saved[0]
        rc.TEST_CLOCK = saved[1]
        shutil.rmtree(base, True)


def user_setup_options_case(text):
    """{marker} in the text stands for LUA_MARKER; warnings are collected."""
    warned = []
    if text is not None:
        text = text.replace("{marker}", rc.LUA_MARKER)
    return {"found": rc.user_setup_options(text, warn=warned.append), "warned": warned}


def rex_text(hex_bytes):
    """rex_text() of the bytes the hex stands for."""
    return rc.rex_text(bytes.fromhex(hex_bytes))


ARGPARSE_TYPES = {"int": int, "positive_seconds": rc.positive_seconds}


def argparse_parser(spec):
    """The parsers bin/rex-crew's build_parser() would make for one command
    described by spec: {"command", "usage", "args": [{"opt": [flags], or
    "pos": name, and "flag", "append", "nargs", "type", "choices", "default",
    "dest", "metavar", "hidden"}], "exclusive": [[flags of a required
    group]], "intermixed": True for a parser that takes its options after
    the positionals too}. Returns (top, sub)."""
    top = rc.GuardedParser(prog="rex-crew", allow_abbrev=False)
    top.add_argument("-p", "--project")
    subs = top.add_subparsers(dest="command", metavar="COMMAND", parser_class=rc.CrewParser)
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


def real_subparsers():
    """bin/rex-crew's own subcommand parsers, by name."""
    top = rc.build_parser()
    return next(a for a in top._actions if isinstance(a, argparse._SubParsersAction)).choices


def argparse_spec_of(command):
    """The spec (as argparse_parser() takes it) of one of bin/rex-crew's own
    subcommands, read from build_parser(): what argparse.json's specs with a
    real command's name must equal, so the fixture can't drift from the
    parsers it stands for. Raises for a parser with something a spec can't
    say."""
    sp = real_subparsers()[command]
    args = []
    for action in sp._actions:
        if isinstance(action, argparse._HelpAction):
            continue
        arg = {"opt": list(action.option_strings)} if action.option_strings \
            else {"pos": action.dest}
        if isinstance(action, argparse._StoreTrueAction):
            arg["flag"] = True
        elif isinstance(action, argparse._AppendAction):
            arg["append"] = True
        elif type(action) is not argparse._StoreAction:
            raise ValueError("%s: %s has no spec" % (command, type(action).__name__))
        if action.nargs is not None and not arg.get("flag"):
            arg["nargs"] = action.nargs
        if action.type is not None:
            arg["type"] = next(k for k, v in ARGPARSE_TYPES.items() if v is action.type)
        if action.choices is not None:
            arg["choices"] = list(action.choices)
        if action.default is not None and not arg.get("flag"):
            arg["default"] = action.default
        if action.option_strings:
            longs = [o for o in action.option_strings if o.startswith("--")]
            if action.dest != (longs or action.option_strings)[0].lstrip("-").replace("-", "_"):
                arg["dest"] = action.dest
        if action.metavar is not None:
            arg["metavar"] = action.metavar
        if action.help == argparse.SUPPRESS:
            arg["hidden"] = True
        if action.required and action.option_strings or getattr(action, "const", None) not in (
                None, True):
            raise ValueError("%s: %s has no spec" % (command, action.dest))
        args.append(arg)
    spec = {"command": command, "usage": usage_line(sp), "args": args}
    groups = [[a.option_strings[0] for a in g._group_actions]
              for g in sp._mutually_exclusive_groups]
    if any(not g.required for g in sp._mutually_exclusive_groups):
        raise ValueError("%s: a group that isn't required has no spec" % command)
    if groups:
        spec["exclusive"] = groups
    if sp.intermixed:
        spec["intermixed"] = True
    return spec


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


JSON_SHAPES = {"pretty": {"indent": 2, "ensure_ascii": False}, "compact": {"ensure_ascii": False},
               "compact-ascii": {}, "tight-ascii": {"separators": (",", ":")}}


def json_dumps(value, shape, sort_keys):
    """json.dumps in one of the four shapes bin/rex-crew writes."""
    return json.dumps(value, sort_keys=sort_keys, **JSON_SHAPES[shape])


def now_iso(ts):
    """now_iso() with the clock at ts."""
    saved = rc.wall
    rc.wall = lambda: ts
    try:
        return rc.now_iso()
    finally:
        rc.wall = saved


def parse_iso(text):
    """parse_iso(), as seconds since the epoch."""
    d = rc.parse_iso(text)
    return None if d is None else int(d.timestamp())


def posixpath(function, path):
    """os.path.FUNCTION(path), for the native side's own paths.rs."""
    return getattr(os.path, function)(path)


ADAPTERS = {
    "json_dumps": json_dumps,
    "py_repr": repr,
    "posixpath": posixpath,
    "now_iso": now_iso,
    "parse_iso": parse_iso,
    "program_state": program_state,
    "user_setup_options": user_setup_options_case,
    "prompt_input": None,  # its cases name a screen file: see test_prompt_input
    "background_on_screen": None,  # the same: see test_background_on_screen
    "cycle": None,         # a file of its own shape: see test_cycle
    "find_codex_session": None,  # a tree of files per case: see test_find_codex_session
    "rex_text": rex_text,
    "argparse": argparse_case,
}


class PureFixturesTest(unittest.TestCase):

    def test_every_table(self):
        names = sorted(n[:-5] for n in os.listdir(os.path.join(FIXTURES, "pure"))
                       if n.endswith(".json"))
        self.assertIn("slugify", names)
        for name in names:
            if name in ADAPTERS and ADAPTERS[name] is None:
                continue
            fixture = load(name)
            self.assertEqual(fixture["function"], name)
            fn = ADAPTERS.get(name) or getattr(rc, name)
            for case in fixture["cases"]:
                with self.subTest(fixture=name, case=case["name"]):
                    self.assertEqual(fn(*case["args"]), case["want"])

    def test_argparse_specs_are_the_real_parsers(self):
        """A spec named after one of bin/rex-crew's commands is that command's
        own parser, option for option; the others are made-up shapes."""
        specs = load("argparse")["specs"]
        real = [name for name in specs if name in real_subparsers()]
        self.assertGreater(len(real), 10)
        for name in real:
            with self.subTest(command=name):
                self.assertEqual(specs[name], argparse_spec_of(name))

    def test_argparse_as_3_9_reads_it(self):
        """The cases only Python 3.9 reads this way: the native side follows it."""
        cases = load("argparse")["cases_3_9"]
        self.assertGreaterEqual(len(cases), 14)
        if sys.version_info[:2] != (3, 9):
            self.skipTest("these are Python 3.9's readings")
        for case in cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(argparse_case(*case["args"]), case["want"])

    def test_prompt_input(self):
        cases = load("prompt_input")["cases"]
        self.assertGreaterEqual(len(cases), 19)
        for case in cases:
            with self.subTest(case=case["name"]):
                self.assertEqual(rc.prompt_input(read_vt(case["screen"]), case["marker"]),
                                 case["want"])

    def test_background_on_screen(self):
        for case in load("background_on_screen")["cases"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(rc.background_on_screen(read_vt(case["screen"])), case["want"])

    def test_every_screen_is_used(self):
        used = {c["screen"] for name in ("prompt_input", "background_on_screen")
                for c in load(name)["cases"]}
        files = {n for n in os.listdir(os.path.join(FIXTURES, "vt")) if n.endswith(".vt")}
        self.assertEqual(files, used - {None})

    def test_cycle(self):
        fx = load("cycle")

        def rows(spec):
            out = []
            for name, host, session, blocks, is_open in spec:
                r = rc.label_row({"name": name, "crew": [], "config": True}, host)
                r["tab"] = {"session_id": session, "window_id": "w-" + name,
                            "blocks": blocks} if is_open else None
                out.append(r)
            return out

        tabs = rc.tab_order(rows(fx["local"]), rows(fx["remote"]))
        self.assertEqual([r["label"] for r in tabs], fx["order"])
        for case in fx["current_tab"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(rc.current_tab(tabs, *case["args"]), case["want"])
        which = {"all": tabs, "none": [], "first": tabs[:1]}
        for case in fx["cycle_target"]:
            with self.subTest(case=case["name"]):
                tabs_for, direction, current = case["args"]
                self.assertEqual(rc.cycle_target(which[tabs_for], direction, current),
                                 case["want"])

    def test_find_codex_session(self):
        fx = load("find_codex_session")
        self.assertGreaterEqual(len(fx["cases"]), 7)
        for case in fx["cases"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(find_codex_session_case(case, fx["now"]), case["want"])


if __name__ == "__main__":
    unittest.main()
