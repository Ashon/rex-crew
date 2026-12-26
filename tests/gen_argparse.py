#!/usr/bin/env python3
"""Write tests/fixtures/pure/argparse.json: what real argparse parsers, built
as bin/rex-crew builds its own, make of each command line. rust/src/args.rs
is checked against it (cargo test), and tests/test_fixtures.py checks it on
every Python.

    /usr/bin/python3 tests/gen_argparse.py --other PYTHON3.12

Run it with Python 3.9 (the native side follows 3.9's reading); --other is a
later Python. Cases both read alike go to "cases", the rest to "cases_3_9".
A command's spec is its native parser, its file's spec() (rust/src/cmd/), as
`libexec/rex-crew-native --specs` prints it: build first (rust/install-native).
cargo test (cmd::tests) checks that the fixture holds exactly these, so a
command added, removed or given new options needs this run again, and command
lines for it in ARGV below.

    /usr/bin/python3 tests/gen_argparse.py --fuzz OUT.json N SEED
    REX_CREW_ARGPARSE_FIXTURE=OUT.json cargo test args::tests::fixture

writes N random command lines with 3.9's answers, for a wider comparison.
"""

import json
import os
import random
import subprocess
import sys

START = os.getcwd()
TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TESTS)
os.chdir(TESTS)
import test_fixtures as tf  # noqa: E402


def usage(spec):
    top, sp = tf.argparse_parser(dict(spec, usage=""))
    return tf.usage_line(sp)

SPECS = {}
def spec(command, args, exclusive=None):
    s = {"command": command, "usage": "", "args": args}
    if exclusive:
        s["exclusive"] = exclusive
    s["usage"] = usage(s)
    SPECS[command] = s
    return s

# The commands' parsers, from the native build itself.
from cli import native  # noqa: E402
NATIVE = native.native_bin()
_why = native.stale(NATIVE)
if _why:
    sys.exit("%s: run rust/install-native first" % _why)
# --specs reads nothing, but it runs as tests/guard.py wants every start: with
# a home of its own, a rex that isn't the real one and no real REX_* variables.
import tempfile  # noqa: E402
with tempfile.TemporaryDirectory(prefix="rex-crew-specs-") as _home:
    SPECS.update(json.loads(subprocess.run(
        [NATIVE, "--specs"], capture_output=True, check=True, text=True,
        env={"HOME": _home, "PATH": "/usr/bin:/bin", "REX_BIN": "/usr/bin/false"}).stdout))
# Made-up parsers, for the shapes those lack.
spec("many", [{"pos": "first"}, {"pos": "rest", "nargs": "+"}, {"opt": ["--x"], "flag": True},
              {"opt": ["-1", "--one"], "flag": True}, {"opt": ["-v"], "flag": True},
              {"opt": ["-w"], "flag": True}, {"opt": ["-o", "--out"]}])

BAD = {"hex": "61ff62"}
ARGV = {
 "log": [[], ["-n", "5"], ["-n5"], ["-n=5"], ["--lines", "5"], ["--lines=5"], ["--lines=-3"],
         ["-n", "-3"], ["-n", "-3.5"], ["-n", "+7"], ["-n", " 8 "], ["-n", "1_000"], ["-n", "1__0"],
         ["-n", "_1"], ["-n", "0x10"], ["-n", "5.0"], ["-n", ""], ["-n="], ["-n"], ["-n", "--json"],
         ["-n", "x"], ["-n", "\u0663"], ["-n", "\u0661\u0662"], ["-n", "\uff15"], ["-n", "\u00b2"],
         ["-n", "99999999999999999999999"], ["-n", "-99999999999999999999999"],
         ["-n", "1", "-n", "2"], ["-n", "1", "--lines", "x"], ["--json", "--pending", "--json"],
         ["--json=1"], ["--json="], ["--jso"], ["--line", "5"], ["--lines5"], ["-j"],
         ["extra"], ["extra", "--json"], ["--json", "extra", "more"], ["--", "--json"],
         ["--json", "--"], ["--", "-n", "5"], ["-n", "--", "5"], ["-h"], ["--help"], ["-hh"],
         ["-hn5"], ["-hn"], ["-hx"], ["-h=x"], ["--help=x"], ["-n", "x", "-h"], ["-h", "-n", "x"],
         ["--bogus", "-h"], ["-n", "-h"], ["--", "-h"], ["-nh"], ["-n5h"], ["-p", "x"],
         ["--project", "x"], ["a b"], ["-a b"], ["--json x"], ["-n", "a b"], ["-n", "-a b"],
         ["-n", BAD], [BAD], ["--" + "x" * 3 + "=1"], ["-"], ["-n", "-"], [""], ["-n", "5", ""],
         ["-5"], ["-.5"], ["-5x"], ["-n", "-5x"], ["--pending=--json"], ["-n", "5", "6"],
         ["--lines", "=5"], ["-n", "٥٠"], ["-n", "1e3"], ["-n", "１２"], ["-n", "\t9\n"],
         ["-n", "\u00a05"], ["-n", "5\u3000"], ["-n", "5 6"], ["-n", "--5"], ["-n", "+-5"],
         ["-n", "- 5"], ["-n", "00012"], ["-n", "-0"], ["-n", "1_"], ["-n", "1_2_3"]],
 "whoami": [[], ["--json"], ["--json", "--json"], ["x"], ["--json", "x"], ["-h"], ["--nope"],
            ["--", "--json"], ["--json=true"], ["-j"], ["--JSON"]],
 "config": [[], ["--path"], ["--path", "x"], ["x", "--path"], ["--pat"], ["-h", "--nope"]],
 "brief": [[], ["dev"], ["dev", "rev"], ["--", "dev"], ["--"], ["--", "--", "x"], ["--", "--"],
           ["--", "-h"], ["-h"], ["dev", "-h"], ["-x"], ["-x", "dev"], ["dev", "-x"], ["-1"],
           ["-1.5"], ["-x y"], [""], [BAD], ["--name", "dev"], ["dev", "--"], ["--", "dev", "--"],
           ["dev", "--", "rev"], ["a", "b", "c"]],
 "peek": [[], ["dev"], ["dev", "-n", "5"], ["-n", "5", "dev"], ["-n5", "dev", "--compact"],
          ["dev", "rev"], ["-n", "5"], ["--compact"], ["dev", "-n"], ["dev", "-n", "x"],
          ["-n", "x"], ["--", "dev"], ["--", "-n"], ["dev", "--", "-n", "5"], ["-n", "5", "--", "dev"],
          ["dev", "--compact=1"], ["--nope"], ["--nope", "dev"], ["-h"], ["-1"], ["-n", "-1", "-2"],
          ["-n", "-1", "--", "-2"], [BAD], ["dev", "-n", BAD], ["-n", "x", "--nope"],
          ["--nope", "-n", "x"]],
 "mail": [[], ["list"], ["next"], ["read", "5"], ["read"], ["all", "-n", "3"], ["all", "5", "6"],
          ["--json", "read", "5"], ["read", "--json", "5"], ["read", "5", "--json"],
          ["--json"], ["nope"], ["nope", "5"], ["5"], ["read", "#5"], ["-n", "3", "all"],
          ["all", "-n"], ["-n", "x", "nope"], ["nope", "-n", "x"], ["--", "read", "5"],
          ["read", "--", "5"], ["read", "--", "-5"], ["read", "-5"], ["--", "nope"], ["LIST"],
          ["lis"], [""], [BAD], ["read", BAD], ["-h"], ["nope", "-h"], ["read", "5", "-h"],
          ["--json", "--", "read"], ["list", "--json", "--", "5"], ["read", "", "x"],
          ["--", "--"], ["--", "read", "--"], ["read", "-n", "2", "7"]],
 "projects": [[], ["--host", "a"], ["--host", "a", "--host", "b"], ["--host=a", "--host", "local"],
              ["--host"], ["--host", "--json"], ["--host", ""], ["--host", BAD],
              ["--timeout", "2"], ["--timeout", "0.5"], ["--timeout", "0"], ["--timeout", "-1"],
              ["--timeout", "x"], ["--timeout", "inf"], ["--timeout", "nan"], ["--timeout", "1e2"],
              ["--timeout", " 3 "], ["--timeout", "1_0"], ["--timeout", "Infinity"],
              ["--timeout", "-0"], ["--timeout", "1e400"], ["--timeout", "1e-400"],
              ["--timeout", ".5"], ["--timeout", "5."], ["--timeout", "0x10"], ["--timeout", ""],
              ["--timeout", BAD], ["--timeout", "x y"], ["--timeout", "١٢"], ["--timeout", "+2"],
              ["--timeout"], ["--timeout=2", "--timeout=3"], ["--all-hosts", "--tabs", "--json"],
              ["extra"], ["--nope"], ["--tab"], ["--all-hosts=1"], ["-h"], ["--timeout", "it's"],
              ["--timeout", "a\"b'c"], ["--timeout", "a\\b"], ["--timeout", "\x07"]],
 "init": [[], ["--crew"], ["--crew", "a"], ["--crew", "a:claude", "b:codex", "c"],
          ["--crew", "a", "--name", "x", "b"], ["--crew", "a", "--crew", "b"],
          ["--crew", "--force"], ["--crew=a", "b"], ["--crew="], ["--crew", "--", "a"],
          ["--crew", "a", "--", "b"], ["--crew", "-1"], ["--crew", "-x"], ["--crew", "a b"],
          ["--crew", BAD], ["--name", "x", "--name", "y"], ["--name"], ["--name", ""],
          ["--name", "--force"], ["--name=--force"], ["--name", "-1"], ["--name", "-x y"],
          ["--name", "-x"], ["--leader", "codex", "--root", "/r", "--effort", "high", "--model", "m",
                             "--in-repo", "--force"], ["x"], ["--in-repo", "x"], ["--crew", "a", "-h"],
          ["--nope", "--crew", "a"], ["--name", BAD], ["--root=" ], ["--effort=a=b"]],
 "add": [[], ["dev"], ["dev", "--role", "Tests things"], ["--role", "r", "dev"],
         ["dev", "--arg=--verbose", "--arg", "x y", "--arg=-c"], ["dev", "--arg", "--verbose"],
         ["dev", "--arg", "-1"], ["dev", "--arg"], ["dev", "--arg="], ["dev", "rev"],
         ["--agent", "codex"], ["dev", "--json"], ["dev", "--agent"], ["--", "dev"],
         ["--", "--role"], ["dev", "--role", BAD], [BAD], ["dev", "--role", ""],
         ["dev", "--effort", "default", "--model", ""], ["dev", "--role=a", "--role=b"],
         ["a b"], ["-x"], ["--nope", "dev"], ["dev", "--", "--role", "x"], ["--role", "--", "dev"]],
 "set": [[], ["effort"], ["effort", "high"], ["model", "opus", "--for", "dev"],
         ["--for", "dev", "model", "opus"], ["effort", "--for", "dev", "high"],
         ["effort", "high", "--for=leader", "--agent", "codex"],
         ["model", "opus", "--machine"], ["--machine", "model", "opus", "--for", "leader"],
         ["model", "opus", "--machine=x"], ["model", "x", "--force", "--for", "dev"],
         ["--forc", "model", "x"], ["colour", "red"], ["colour"],
         ["effort", "high", "low"], ["effort", "high", "--for"], ["EFFORT", "x"], ["eff", "x"],
         ["effort", ""], ["effort", BAD], [BAD, "x"], ["--", "effort", "-x"], ["effort", "-x"],
         ["effort", "-1"], ["effort", "--", "-x"], ["model", "a b"], ["-h"], ["colour", "-h"],
         ["effort", "high", "--nope"], ["it's", "x"], ["a\"b", "x"], ["a b c d", "x"],
         ["", "x"], ["effort", "x", "--for", ""], ["--for", "a", "--for", "b", "model", "m"]],
 "move": [[], ["--to-home"], ["--to-repo"], ["--to-home", "--to-repo"], ["--to-repo", "--to-home"],
          ["--to-home", "--to-home"], ["--to-home", "now"], ["now"], ["--to-home=1"], ["--to"],
          ["-h"], ["--nope"], ["--to-home", "--nope"], ["--", "--to-home"], ["now", "-h"]],
 "remove": [[], ["dev"], ["dev", "--close"], ["--close", "dev"], ["--close"], ["dev", "rev"],
            ["dev", "--close", "rev"], ["--", "dev"], ["--", "--close"], [BAD], ["dev", "--clos"]],
 "statusline": [[], ["dev"], ["--claude", "--color", "--width", "80"], ["--base", "show"],
                ["--base", "nope"], ["--base"], ["--set-base", "default", "--machine"],
                ["--set-base", "x y"], ["--width", "x"], ["--width", "-5"], ["--key", BAD],
                ["--base-command", "a b", "--key=k", "--claude-refresh", "/p"], ["--key"],
                ["dev", "rev"], ["--base=run", "dev", "--remove"], ["--base", BAD],
                ["--base", ""], ["--base", "SHOW"], ["--set-base=off", "--set-base=run"]],
 "overview": [[], ["--json", "--all-hosts"], ["--budget", "1.5"], ["--budget", "0"],
              ["--budget", "abc"], ["--budget"], ["--budget=2", "x"], ["--tasks", "--all-hosts"]],
 "down": [[], ["a"], ["a", "b", "c"], ["--", "a", "-b"], ["a", "--", "b"], ["-x"], ["a", "-x", "b"],
          ["-h"], ["--"], ["a", "--"], ["--", "--"], ["-1", "-2"]],
 "close": [[], ["a", "--idle"], ["--idle", "a", "b"], ["a", "--force", "b"], ["--", "--idle"],
           ["a", "b", "--all-hosts", "--force"], ["--nope", "a"], ["--all", "a"],
           ["--dry-run", "--json"], ["--timeout", "5", "a"], ["a", "--timeout=0"],
           ["a", "--timeout"], ["--timeout", "a", "b"]],
 "many": [[], ["a"], ["a", "b"], ["a", "b", "c"], ["a", "--x", "b"], ["--x", "a", "b"],
          ["a", "b", "--x", "c"], ["-1", "a", "b"], ["a", "-1", "b"], ["a", "b", "-1"], ["a", "-2"],
          ["a", "-2", "-1"], ["a", "--", "-2"], ["-vw", "a", "b"], ["-wv1", "a", "b"],
          ["-vx", "a", "b"], ["-v1w", "a", "b"], ["-vo", "f", "a", "b"], ["-vof", "a", "b"],
          ["-vo=f", "a", "b"], ["-ov", "a", "b"], ["-o", "-1", "a", "b"], ["-o", "-2", "a", "b"],
          ["-o=-2", "a", "b"], ["-o-2", "a", "b"], ["--out", "-2", "a", "b"], ["--out=-2", "a", "b"],
          ["-v=w", "a", "b"], ["-vv", "a", "b"], ["-vh", "a", "b"],
          ["--one", "a", "b"], ["-1x", "a", "b"], ["-1v", "a", "b"], ["-h=", "a", "b"],
          ["--", "a", "--", "b"], ["a", "--", "--", "b"], ["--", "--", "a", "b"],
          ["a", "b", "--", "c", "--x"], ["a", "--", "b", "--", "c"], ["-o"], ["-o", "--", "a", "b"],
          ["a", "-o"], ["-w=v", "a", "b"], ["-1=2", "a", "b"], ["-12", "a", "b"]],
}

# The two whose options may come after the positionals too (intermixed).
ARGV["send"] = [
    [], ["dev"], ["dev", "hi"], ["dev", "hi", "there"], ["dev", "hi there"], ["dev,rev", "hi"],
    ["all", "hi"], ["--from", "me", "dev", "hi"], ["dev", "--from", "me", "hi"],
    ["dev", "hi", "--from", "me"], ["dev", "hi", "--from", "me", "there"],
    ["dev", "hi", "--from=me", "there", "--force"], ["--force", "dev", "hi"],
    ["dev", "--force", "hi"], ["dev", "hi", "--force"], ["--force"], ["--from", "me"],
    ["--from"], ["dev", "--from"], ["dev", "hi", "--from"], ["--from", "--force", "dev"],
    ["--from=", "dev", "hi"], ["--from", "", "dev", "hi"], ["--from", "a", "--from", "b", "dev"],
    ["dev", "--from", "a", "x", "--from", "b", "y"], ["--force", "--force", "dev", "x"],
    ["--force=1", "dev"], ["--fro", "me", "dev"], ["--from", "-1", "dev", "x"],
    ["--from", "-x", "dev"], ["--from=-x", "dev", "hi"], ["dev", "-x"], ["dev", "hi", "-x"],
    ["dev", "hi", "-x", "there"], ["-x", "dev", "hi"], ["dev", "-1"], ["dev", "-1", "2"],
    ["dev", "-.5"], ["dev", "- x"], ["dev", "-x y"], ["dev", "--x y"], ["dev", "-"],
    ["-", "hi"], ["dev", ""], ["", "hi"], ["dev", "--nope"], ["dev", "--nope=1", "hi"],
    ["dev", "hi", "--nope", "--from", "me"], ["dev", "--", "-x"], ["dev", "--", "--from", "me"],
    ["--", "dev", "hi"], ["dev", "hi", "--"], ["dev", "--from", "me", "--", "-x"],
    ["dev", "hi", "--from", "me", "--", "-x"], ["--from", "me", "--", "dev", "-x", "--force"],
    ["dev", "--", "--"], ["--", "--"], ["--"], ["dev", "hi", "--", "--force"],
    ["--from", "--", "dev"], ["--from=--", "dev", "hi"], ["-h"], ["dev", "-h"],
    ["dev", "hi", "--help"], ["dev", "--", "-h"], ["-hx", "dev"], ["dev", "hi", "-h=x"],
    ["--from", "me", "-h"], ["--from", "-h"], ["-f", "dev"], ["-p", "x", "dev"],
    ["dev", "--project", "x"], [BAD, "hi"], ["dev", BAD], ["dev", "--from", BAD, "hi"],
    ["dev", {"hex": "2d2dff"}], ["dev", {"hex": "2dff"}], ["dev", "a=b"], ["dev", "--from=a=b"],
    ["dev", "=", "x"], ["dev", "--=", "x"], ["dev", "---"], ["dev", "it's", "\u0663"],
]
ARGV["report"] = [
    [], ["done"], ["all", "done"], ["done", "and", "more"], ["--from", "dev", "done"],
    ["done", "--from", "dev"], ["done", "--from", "dev", "more"], ["done", "--from=dev"],
    ["--from"], ["done", "--from"], ["--from", "dev"], ["--from=", "done"], ["--force", "done"],
    ["done", "--force"], ["done", "-x"], ["-x"], ["-x", "done"], ["done", "-1"], ["-1"],
    ["- done"], ["-x y", "z"], ["done", "--nope", "--from", "dev"], ["--", "-x"],
    ["done", "--", "-x", "--from", "dev"], ["--from", "dev", "--", "-x", "y"], ["--"],
    ["--", "--"], ["done", "--", "--"], ["--from", "--", "done"], ["-h"], ["done", "-h"],
    ["done", "--help"], ["--", "-h"], ["-hx"], ["--from", "a", "--from", "b", "x"], [BAD],
    ["--from", BAD, "x"], [""], ["", ""], ["-"], ["--from", "-1", "x"], ["--from", "-x", "y"],
]

ARGV["log"] += [["-n=--"], ["--lines=--"], ["-n--"], ["-n", "--"]]
ARGV["init"] += [["--name=--"], ["--crew=--"], ["--crew=--", "a"], ["--name", "--"],
                 ["--name=--", "--", "--name"]]
ARGV["add"] += [["dev", "--role=--"], ["dev", "--arg=--"], ["dev", "--arg=--", "--arg=x"],
                ["dev", "--role", "--"], ["--", "--"], ["--role=--", "--", "dev"],
                ["dev", "--model", "x", "--force"], ["--force=x", "dev"]]
ARGV["set"] += [["effort", "x", "--for=--"], ["effort", "--"], ["--", "effort", "--"],
                ["effort", "--", "--"], ["--", "--", "x"], ["--", "effort", "--", "--"]]
ARGV["remove"] += [["dev", "--", "--"], ["--", "--"], ["--", "--", "--"]]
ARGV["peek"] += [["--", "--"], ["-n", "2", "--", "--"]]
ARGV["many"] += [["--", "a", "--"], ["a", "--", "--"], ["--", "--", "--"]]
ARGV["statusline"] += [["--base=--"], ["--key=--"], ["--width=--"]]
ARGV["projects"] += [["--timeout=--"], ["--host=--"]]
ARGV["cycle"] = [[], ["next"], ["prev", "--app", "--no-focus"], ["up"], [""], ["nex"],
                 ["--refresh"], ["next", "prev"], ["--block", "b", "--session", "s", "next"],
                 ["next", "--block"], ["--client=c", "--json", "prev"], ["--", "next"],
                 ["next", "--no-hosts", "-h"], [BAD]]
ARGV["relay"] = [[], ["--once"], ["--once", "--once"], ["--onc"], ["--once=x"], ["x"],
                 ["--", "--once"], ["-h"], ["--once", "-h"], [BAD]]
ARGV["recrew"] = [[], ["--plan", "p.json"], ["--plan", "-", "--dry-run", "--json"], ["--plan"],
                  ["--plan=-"], ["--plan", "--dry-run"], ["--apply-pending", "--json"],
                  ["--apply", "x"], ["--close", "--close"], ["--pla", "p"], ["x"],
                  ["--plan", "a", "--plan", "b"], ["--", "--plan"], ["-h"], ["--plan", BAD],
                  ["--plan", "p.json", "--force"], ["--force=x"]]
ARGV["open"] = [[], ["p"], ["--host", "h", "p", "--no-focus"], ["p", "--host=local"],
                ["--host", "h", "p", "--timeout", "2.5"], ["--host", "h", "p", "--timeout", "0"],
                ["--host", "h", "p", "--timeout", "-1"], ["--host", "h", "p", "--timeout", "inf"],
                ["--host", "h", "p", "--timeout", "nan"], ["--host", "h", "p", "--timeout", "x"],
                ["--host", "h", "p", "--timeout", ""], ["--timeout"], ["--timeout=--"],
                ["--session", "s", "--client", "c", "--fresh", "--json", "p"], ["p", "q"],
                ["p", "--member", "dev"], ["--member"], ["--host"], ["--host", BAD, "p"], ["--", "-p"], ["-h"]]
# The commands whose parsers came after build_parser() was read (porter2).
ARGV["install-rex"] = [[], ["--uninstall"], ["--no-reload", "--skip-without-rex"],
                       ["--uninstall", "--uninstall"], ["--uninst"], ["--uninstall=1"], ["x"],
                       ["--no-reload", "x"], ["-h"], ["--nope"]]
ARGV["status"] = [[], ["--json"], ["--js"], ["--json=1"], ["x"], ["--json", "x"], ["-h"],
                  ["--", "--json"], ["--tasks"], ["--tasks", "--json"], ["--task"]]
ARGV["restart"] = [[], ["dev"], ["dev", "--fresh"], ["--force", "dev"], ["--fresh", "--force",
                   "dev"], ["dev", "rev"], ["--", "--fresh"], ["--fresh"], ["dev", "--fre"],
                   ["-h", "dev"], [BAD], ["--", "--"], ["--stale"], ["--stale", "--dry-run"],
                   ["--all", "--leaders", "--all-projects", "--json"], ["--stale", "--all-hosts"],
                   ["--stale", "dev"], ["--all-project"], ["--stale=x"]]
ARGV["mcp"] = [[], ["-h"], ["x"], ["--stdio"]]
ARGV["up"] = [[], ["--force", "--fresh", "--lead", "--json"], ["--lead"], ["x"], ["--le"],
              ["--json=1"], ["-h"], ["--lead", "--lead"]]
ARGV["update"] = [[], ["--check"], ["--host", "a", "--host", "b"], ["--host=a"], ["--host"],
                  ["--host", BAD], ["--all-hosts", "--timeout", "30"], ["--timeout", "0"],
                  ["--timeout", "-1"], ["--timeout", "x"], ["--timeout=1.5"], ["--timeout", ""],
                  ["--timeout", "inf"], ["--timeout", "nan"], ["--timeout=--"],
                  ["--reload-later", "--json"], ["--reload-now"], ["--reload-report"],
                  ["--reload"], ["--restart-idle", "--all-projects"], ["x"], ["-h"],
                  ["--check", "--", "x"]]

ABOUT = (
    "argparse_case(spec name, argv) in tests/test_fixtures.py: what the parsers bin/rex-crew "
    "builds for one command (described in \"specs\", close to its add_argument calls) make of "
    "argv. \"values\" is the namespace; {\"help\": true} is -h (exit 0); a usage error "
    "(exit 2) is what usage_error_key() keeps: the usage lines and the error's first five "
    "words. An argument or value with bytes that aren't UTF-8 is {\"hex\"}. \"cases\" hold on "
    "every Python; \"cases_3_9\" are the ones Python 3.9 reads its own way (interleaved "
    "optional positionals, a second \"--\", letters after a short flag, and some of what an "
    "intermixed parser, \"send\" and \"report\", is given): the native side "
    "follows 3.9 (rust/src/args.rs), so cargo test replays both lists, and the Python test "
    "checks cases_3_9 only on 3.9. Generated from real argparse. A spec named after a command "
    "is that command's own parser as the native build makes it (`rex-crew-native --specs`; "
    "cargo test checks the fixture holds exactly those); \"many\" is made up, for the shapes "
    "those lack.")


def shown(argv):
    return " ".join(("\\x" + a["hex"]) if isinstance(a, dict) else
                    json.dumps(a, ensure_ascii=False)
                    if (not a or a != a.strip() or len(a.split()) != 1) else a for a in argv)


def answers():
    cases, names = [], set()
    for command, argvs in ARGV.items():
        seen = set()
        for argv in argvs:
            if json.dumps(argv) in seen:
                continue
            seen.add(json.dumps(argv))
            name = ("%s %s" % (command, shown(argv))).rstrip()
            assert name not in names, name
            names.add(name)
            cases.append({"name": name, "args": [command, argv],
                          "want": tf.argparse_case(SPECS[command], argv)})
    return cases


COMMON = ["--", "--", "-", "", "a", "b", "dev", "5", "-5", "-1", "-2", "-.5", "x y", "-x y", "-h",
          "--help", "-hh", "-hx", "-h=x", "-h=", "-hh=", "--help=1", "--help=", "--nope", "--nope=1", "-z", "=", "a=b",
          "--", "-n", "-n5", "-n=5", "-nx", "--=", "---", "-=", "--x", "it's", "٣",
          {"hex": "ff"}, {"hex": "2d2dff"}, {"hex": "2dff"}, "-é", "--é", "list", "read", "effort",
          "show", "0", "1e3", "inf", "nan", "-0", "+3", " 7 ", "1_0"]


def fuzz(out, n, seed):
    rnd = random.Random(seed)
    cases = []
    for i in range(n):
        name = rnd.choice(sorted(SPECS))
        spec = SPECS[name]
        pool = list(COMMON)
        for a in spec["args"]:
            for f in a.get("opt", []):
                # A short flag with "=" and nothing after it is left out: there the
                # Python's guard names -h, the only short flag rex-crew has ("-h=" is
                # in the pool).
                short_flag = len(f) == 2 and a.get("flag")
                pool += [f, f, f + "=v", f + "=5", f + "=--", f[:-1], f + "x", f + "=-1"]
                pool += [] if short_flag else [f + "="]
                if len(f) == 2:
                    pool += [f + "5", f + "h", f + f[1], "-h" + f[1], "-h" + f[1] + "5", f + "-"]
            pool += a.get("choices", [])
        argv = [rnd.choice(pool) for _ in range(rnd.choice([0, 1, 1, 2, 2, 3, 3, 4, 5, 6]))]
        cases.append({"name": "%d %s %s" % (i, name, json.dumps(argv, ensure_ascii=False)),
                      "args": [name, argv], "want": tf.argparse_case(spec, argv)})
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"function": "argparse", "specs": SPECS, "cases": cases, "cases_3_9": []}, f,
                  ensure_ascii=False)
    print(len(cases), "cases in", out)


def main():
    if "--dump" in sys.argv:
        json.dump({c["name"]: c["want"] for c in answers()}, sys.stdout)
        return
    if sys.version_info[:2] != (3, 9):
        sys.exit("run this with Python 3.9; --other names the later Python")
    if "--fuzz" in sys.argv:
        at = sys.argv.index("--fuzz")
        fuzz(os.path.abspath(os.path.join(START, sys.argv[at + 1])), int(sys.argv[at + 2]),
             int(sys.argv[at + 3]))
        return
    other = sys.argv[sys.argv.index("--other") + 1]
    theirs = json.loads(subprocess.run([other, os.path.abspath(__file__), "--dump"],
                                       capture_output=True, check=True, text=True).stdout)
    cases = answers()
    same = [c for c in cases if theirs.get(c["name"]) == c["want"]]
    only = [c for c in cases if theirs.get(c["name"]) != c["want"]]
    def one_per_line(items, last):
        return ",\n".join("  " + json.dumps(i, ensure_ascii=False) for i in items) + last

    with open(os.path.join("fixtures", "pure", "argparse.json"), "w", encoding="utf-8") as f:
        f.write('{\n "function": "argparse",\n "about": %s,\n "specs": {\n'
                % json.dumps(ABOUT, ensure_ascii=False))
        f.write(",\n".join("  %s: %s" % (json.dumps(k), json.dumps(v, ensure_ascii=False))
                           for k, v in SPECS.items()))
        f.write('\n },\n "cases": [\n' + one_per_line(same, '\n ],\n "cases_3_9": [\n')
                + one_per_line(only, "\n ]\n}\n"))
    print(len(same), "cases;", len(only), "only as 3.9 reads them:", [c["name"] for c in only])


if __name__ == "__main__":
    main()
