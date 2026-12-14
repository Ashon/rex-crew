#!/usr/bin/env python3
"""Write tests/fixtures/pure/argparse.json: what real argparse parsers, built
as bin/rex-crew builds its own, make of each command line. rust/src/args.rs
is checked against it (cargo test), and tests/test_fixtures.py checks it on
every Python.

    /usr/bin/python3 tests/gen_argparse.py --other PYTHON3.12

Run it with Python 3.9 (the native side follows 3.9's reading); --other is a
later Python. Cases both read alike go to "cases", the rest to "cases_3_9".
Add a spec and its command lines below when a command has a shape these
don't cover.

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
    return sp.format_usage().rstrip("\n")

SPECS = {}
def spec(command, args, exclusive=None):
    s = {"command": command, "usage": "", "args": args}
    if exclusive:
        s["exclusive"] = exclusive
    s["usage"] = usage(s)
    SPECS[command] = s
    return s

spec("log", [{"opt": ["-n", "--lines"], "type": "int", "default": 20},
             {"opt": ["--pending"], "flag": True}, {"opt": ["--json"], "flag": True}])
spec("whoami", [{"opt": ["--json"], "flag": True}])
spec("config", [{"opt": ["--path"], "flag": True}])
spec("brief", [{"pos": "name", "nargs": "?"}])
spec("peek", [{"pos": "name"}, {"opt": ["-n", "--lines"], "type": "int", "default": 40},
              {"opt": ["--compact"], "flag": True}])
spec("mail", [{"pos": "action", "nargs": "?", "choices": ["list", "next", "read", "all"]},
              {"pos": "id", "nargs": "?"},
              {"opt": ["-n", "--lines"], "type": "int", "default": 50},
              {"opt": ["--json"], "flag": True}])
spec("projects", [{"opt": ["--all-hosts"], "flag": True},
                  {"opt": ["--host"], "append": True, "metavar": "HOST"},
                  {"opt": ["--timeout"], "type": "positive_seconds", "default": 8.0},
                  {"opt": ["--tabs"], "flag": True}, {"opt": ["--json"], "flag": True}])
spec("init", [{"opt": ["--in-repo"], "flag": True}, {"opt": ["--name"]},
              {"opt": ["--leader"], "default": "claude"},
              {"opt": ["--crew"], "nargs": "*", "metavar": "NAME:AGENT"},
              {"opt": ["--root"]}, {"opt": ["--force"], "flag": True},
              {"opt": ["--effort"]}, {"opt": ["--model"]}])
spec("add", [{"pos": "name"}, {"opt": ["--agent"]}, {"opt": ["--role"]}, {"opt": ["--cwd"]},
             {"opt": ["--arg"], "append": True}, {"opt": ["--effort"]}, {"opt": ["--model"]}])
spec("set", [{"pos": "key", "choices": ["effort", "model"]}, {"pos": "value"},
             {"opt": ["--for"], "dest": "target", "metavar": "NAME"}, {"opt": ["--agent"]}])
spec("move", [{"opt": ["--to-home"], "flag": True}, {"opt": ["--to-repo"], "flag": True}],
     exclusive=[["--to-home", "--to-repo"]])
spec("remove", [{"pos": "name"}, {"opt": ["--close"], "flag": True}])
spec("statusline", [{"pos": "name", "nargs": "?"}, {"opt": ["--claude"], "flag": True},
                    {"opt": ["--base"], "choices": ["show", "run"]},
                    {"opt": ["--set-base"], "choices": ["show", "run", "off", "default"]},
                    {"opt": ["--machine"], "flag": True}, {"opt": ["--color"], "flag": True},
                    {"opt": ["--width"], "type": "int"}, {"opt": ["--remove"], "flag": True},
                    {"opt": ["--claude-refresh"], "hidden": True},
                    {"opt": ["--key"], "hidden": True},
                    {"opt": ["--base-command"], "hidden": True}])
spec("overview", [{"opt": ["--json"], "flag": True}, {"opt": ["--all-hosts"], "flag": True},
                  {"opt": ["--budget"], "type": "positive_seconds", "default": 3.0}])
spec("down", [{"pos": "names", "nargs": "*"}])
spec("close", [{"pos": "names", "nargs": "*", "metavar": "PROJECT"},
               {"opt": ["--all"], "flag": True}, {"opt": ["--force"], "flag": True}])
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
         ["effort", "high", "--for=leader", "--agent", "codex"], ["colour", "red"], ["colour"],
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
              ["--budget", "abc"], ["--budget"], ["--budget=2", "x"]],
 "down": [[], ["a"], ["a", "b", "c"], ["--", "a", "-b"], ["a", "--", "b"], ["-x"], ["a", "-x", "b"],
          ["-h"], ["--"], ["a", "--"], ["--", "--"], ["-1", "-2"]],
 "close": [[], ["a", "--all"], ["--all", "a", "b"], ["a", "--force", "b"], ["--", "--all"],
           ["a", "b", "--all", "--force"], ["--nope", "a"]],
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

ARGV["log"] += [["-n=--"], ["--lines=--"], ["-n--"], ["-n", "--"]]
ARGV["init"] += [["--name=--"], ["--crew=--"], ["--crew=--", "a"], ["--name", "--"],
                 ["--name=--", "--", "--name"]]
ARGV["add"] += [["dev", "--role=--"], ["dev", "--arg=--"], ["dev", "--arg=--", "--arg=x"],
                ["dev", "--role", "--"], ["--", "--"], ["--role=--", "--", "dev"]]
ARGV["set"] += [["effort", "x", "--for=--"], ["effort", "--"], ["--", "effort", "--"],
                ["effort", "--", "--"], ["--", "--", "x"], ["--", "effort", "--", "--"]]
ARGV["remove"] += [["dev", "--", "--"], ["--", "--"], ["--", "--", "--"]]
ARGV["peek"] += [["--", "--"], ["-n", "2", "--", "--"]]
ARGV["many"] += [["--", "a", "--"], ["a", "--", "--"], ["--", "--", "--"]]
ARGV["statusline"] += [["--base=--"], ["--key=--"], ["--width=--"]]
ARGV["projects"] += [["--timeout=--"], ["--host=--"]]

ABOUT = (
    "argparse_case(spec name, argv) in tests/test_fixtures.py: what the parsers bin/rex-crew "
    "builds for one command (described in \"specs\", close to its add_argument calls) make of "
    "argv. \"values\" is the namespace; {\"help\": true} is -h (exit 0); a usage error "
    "(exit 2) is what usage_error_key() keeps: the usage lines and the error's first five "
    "words. An argument or value with bytes that aren't UTF-8 is {\"hex\"}. \"cases\" hold on "
    "every Python; \"cases_3_9\" are the ones Python 3.9 reads its own way (interleaved "
    "optional positionals, a second \"--\", letters after a short flag): the native side "
    "follows 3.9 (rust/src/args.rs), so cargo test replays both lists, and the Python test "
    "checks cases_3_9 only on 3.9. Generated from real argparse; \"many\" and \"down\" and "
    "\"close\" are there for the shapes phase 2's commands don't have.")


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
