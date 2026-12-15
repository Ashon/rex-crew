#!/usr/bin/env python3
"""The parity runner: the same scenarios against two builds of rex-crew,
compared byte for byte (docs/design/rust-port.md, section 5.3).

Each scenario runs once per build, in turn, in the same temp folder, under
the virtual clock and the seeded ids. Before each command its side's build is
copied to one path shared by both sides (STAGE: build/bin/rex-crew, with the
build's ../rex and ../libexec/rex-crew-native copied along), so every path a
build prints is the same bytes on both sides, also where output cuts it
short; what remains of a side's own paths is written {bin}/{python}, and
its own release number ("rex-crew X", its stub's VERSION) "rex-crew {version}".
Compared per run:
  - every command's exit code, stdout and stderr (a usage error, exit 2, by
    its usage lines and its first words only: argparse words the rest
    differently in each Python; see harness.usage_error_key());
  - the resulting file tree: the same files, the same bytes (JSON files are
    also compared as parsed values, to tell a formatting difference from a
    data one);
  - the fake Rex's call log, and what would have been started in the
    background (argv cut after the build, as CliCase.detached() does).
Mixed runs alternate the builds command by command (A writes, B reads, and
the reverse), and must match the A-only run. The contention check has N
processes of each build file mail at once: the mailbox must hold every
message, once, on whole lines, with gapless numbers. Then N of each build
read it at once: every message is taken once, and the marks count them all.

A side is a build: a stub (bin/rex-crew) with its package beside it
(../libexec/rex-crew-native, ../rex), as a checkout or a Homebrew keg has it:
    BUILD                 run as a command
    PYTHON:BUILD          run as `PYTHON BUILD` (the stub's Python part, as an
                          old init.lua or relay starts it)
A release regression check: A is an older release, B this checkout. --a-ref
REF builds A from a git ref: its tree, exported (git archive) to
.e2e/parity-builds/COMMIT and built there with its own rust/install-native
(cargo, once; later runs reuse it). Default: A is the newest v* tag before
HEAD, B is bin/rex-crew. The Python the native build replaced was compared
here until 0.6.x, and its answers live on in the goldens and fixtures.

    python3 tests/parity.py                       # every scenario, mixed runs, contention
    python3 tests/parity.py --a-ref v0.6.0        # against a given release
    python3 tests/parity.py --a /opt/homebrew/opt/rex-crew/bin/rex-crew
    python3 tests/parity.py -k mail --no-mixed    # scenarios whose name has "mail"
    python3 tests/parity.py --list

Exit status: 0 when everything matched, 1 when anything differed.
"""

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import guard  # noqa: E402,F401  (no build is started on the user's own home)
from cli import harness  # noqa: E402
from cli.harness import CliCase  # noqa: E402
from runlock import machine_lock  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")

DEFAULT_B = harness.DEFAULT_BIN
BUILDS = os.path.join(harness.ROOT, ".e2e", "parity-builds")


def repo_git(*args):
    return subprocess.run(["git", "-C", harness.ROOT] + list(args), capture_output=True,
                          text=True, check=True).stdout.strip()


def last_release():
    """The newest v* tag before HEAD (HEAD's own when it is one: then its parent's)."""
    return repo_git("describe", "--tags", "--abbrev=0", "--match", "v*", "HEAD^")


def build_ref(ref):
    """bin/rex-crew of a build of git ref: its tree exported to
    BUILDS/COMMIT and its native side built with its own rust/install-native
    (none for a ref from before the port), kept for later runs."""
    commit = repo_git("rev-parse", "--verify", ref + "^{commit}")
    root = os.path.join(BUILDS, commit)
    stub = os.path.join(root, "bin", "rex-crew")
    if os.path.exists(os.path.join(root, ".built")):
        return stub
    print("parity: building %s (%s) in %s" % (ref, commit[:10], root), flush=True)
    tmp = root + ".tmp"
    shutil.rmtree(tmp, True)
    os.makedirs(tmp)
    archive = subprocess.Popen(["git", "-C", harness.ROOT, "archive", commit],
                               stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", tmp], stdin=archive.stdout, check=True)
    archive.stdout.close()
    if archive.wait() != 0:
        raise SystemExit("parity: git archive %s failed" % ref)
    if os.path.exists(os.path.join(tmp, "rust", "install-native")):
        p = subprocess.run([os.path.join(tmp, "rust", "install-native")],
                           capture_output=True, text=True)
        if p.returncode != 0:
            raise SystemExit("parity: building %s failed:\n%s" % (ref, p.stderr[-3000:]))
        shutil.rmtree(os.path.join(tmp, "rust", "target"), True)  # the binary is in libexec/
    open(os.path.join(tmp, ".built"), "w").close()
    shutil.rmtree(root, True)
    os.replace(tmp, root)
    return stub


class Side(object):
    def __init__(self, spec, name):
        self.name, self.spec = name, spec
        python, sep, build = spec.rpartition(":")
        if sep and python and os.path.basename(python).startswith("python"):
            self.python, self.build = python, os.path.abspath(build)
        else:
            self.python, self.build = None, os.path.abspath(spec)
        if not os.path.exists(self.build):
            raise SystemExit("parity: no build at %s" % self.build)
        if self.python and not os.access(self.python, os.X_OK):
            raise SystemExit("parity: no Python at %s" % self.python)

    def __repr__(self):
        return "%s (%s)" % (self.name, self.spec)

    def place(self, path):
        """Copy this build to path, with what its package has beside it:
        ../libexec/rex-crew-native and the ../rex folder (package_root() finds rex_crew.lua and the
        OpenCode plugin there). Each goes by rename, files keep their mode,
        and one this side lacks is removed."""
        here, there = os.path.dirname(self.build), os.path.dirname(path)
        rex_src = os.path.join(here, os.pardir, "rex")
        rex_dst = os.path.normpath(os.path.join(there, os.pardir, "rex"))
        if os.path.isdir(rex_dst):
            shutil.rmtree(rex_dst)
        if os.path.isdir(rex_src):
            shutil.copytree(rex_src, rex_dst + ".tmp")
            os.replace(rex_dst + ".tmp", rex_dst)
        copies = [(self.build, path)]
        for name in ("rex-crew-native", "rex-crew.py"):  # .py: 0.6.0's, beside its stub
            copies.append((os.path.join(here, os.pardir, "libexec", name),
                           os.path.join(there, os.pardir, "libexec", name)))
        for src, dst in copies:
            if not os.path.exists(src):
                if os.path.exists(dst):
                    os.remove(dst)
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            tmp = dst + ".tmp"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)

    def own_paths(self):
        """Strings that name this side itself, to be written as {bin},
        {python} and {version} before comparing: its release's own number
        ("rex-crew X", as `version` prints it) is no regression."""
        found = [(os.path.realpath(self.build), "{bin}"), (self.build, "{bin}")]
        with open(self.build, "rb") as f:
            version = re.search(rb'^VERSION = "([^"]+)"$', f.read(), re.M)
        if version:
            found.append(("rex-crew %s" % version.group(1).decode(), "rex-crew {version}"))
        pythons = {sys.executable, os.path.realpath(sys.executable),
                   os.path.join(harness.session_dir(), "bin", "python3")}
        if self.python:
            pythons |= {self.python, os.path.realpath(self.python)}
        found += [(p, "{python}") for p in pythons]
        return sorted(found, key=lambda pair: -len(pair[0]))


# ---------------------------------------------------------------------------
# A run: one scenario, one sequence of sides


class ParityCase(CliCase):
    """CliCase, in a folder chosen by the runner, switching builds as the
    run's sides say: command k runs on sides[k % len(sides)]."""

    sides = ()
    folder = None
    stage = None    # the shared path each command's build is copied to (Side.place)
    placed = None   # the side whose build is there now
    current = None  # the build the next command runs

    def make_base(self):
        os.makedirs(self.folder)
        return os.path.realpath(self.folder)

    def setUp(self):
        CliCase.setUp(self)
        self.steps = []
        self.virtual_clock()
        self.seeded_ids("parity")

    def side(self):
        return self.sides[len(self.steps) % len(self.sides)]

    def use(self, side):
        build = side.build
        if self.stage:
            if self.placed is not side:
                side.place(self.stage)
                self.placed = side
            build = self.stage
        self.current = build
        self.mode = "python" if side.python else "command"
        self.interpreter = side.python

    def run_cli(self, *args, **kw):
        side = self.side()
        self.use(side)
        r = CliCase.run_cli(self, *args, **kw)
        self.steps.append({"side": side, "args": list(args), "code": r.code,
                           "out": r.out, "err": r.err})
        return r

    def build(self):
        return self.current or CliCase.build(self)

    def run_detached(self, entry, *extra, **kw):
        return CliCase.run_detached(self, entry, *extra, **kw)

    def detached_cut(self):
        """detached() for every side: argv cut after whichever build ran."""
        path = self.env.get("REX_CREW_TEST_NO_DETACH")
        if not path or not os.path.exists(path):
            return []
        builds = {os.path.realpath(s.build) for s in self.sides}
        if self.stage:
            builds.add(os.path.realpath(self.stage))
        out = []
        with open(path) as f:
            for line in f:
                if not line.strip():
                    continue
                d = json.loads(line)
                # The Python a release before 0.6.x's N+1 passed on.
                d.pop("python", None)
                cut = [i for i, a in enumerate(d["argv"]) if os.path.realpath(a) in builds]
                d["argv"] = d["argv"][cut[0] + 1:] if cut else ["<no build in argv>"] + d["argv"]
                out.append(d)
        return out


SKIP_FILES = (".lock",)
SKIP_TOP = ("home/Library", "detached.jsonl", "rex-calls.jsonl", "fakes.json", "clock.json",
            "ids.json")


def tree(base):
    found = {}
    for d, dirs, names in os.walk(base):
        rel_d = os.path.relpath(d, base)
        dirs[:] = [x for x in dirs if os.path.normpath(os.path.join(rel_d, x)) not in SKIP_TOP]
        for n in names:
            rel = os.path.normpath(os.path.join(rel_d, n))
            if rel in SKIP_TOP or n.endswith(SKIP_FILES):
                continue
            path = os.path.join(d, n)
            if os.path.islink(path):
                found[rel] = b"-> " + os.readlink(path).encode()
                continue
            with open(path, "rb") as f:
                found[rel] = f.read()
    return found


def concurrent(call):
    """A rex call made beside others (each host is asked on its own thread,
    and whoami beside them): its place among the calls isn't fixed."""
    argv = call.get("argv") or []
    return "-S" in argv or "whoami" in argv


def calls(path):
    """The rex calls in order, the concurrent ones (sorted) last."""
    if not os.path.exists(path):
        return []
    with open(path) as f:
        found = [json.loads(line) for line in f if line.strip()]
    rest = sorted((c for c in found if concurrent(c)), key=lambda c: json.dumps(c, sort_keys=True))
    return [c for c in found if not concurrent(c)] + rest


def unordered_world(data):
    """rex-world.json with remote_do sorted: hosts are asked at once."""
    try:
        world = json.loads(data.decode("utf-8"))
    except ValueError:
        return data
    if isinstance(world, dict) and isinstance(world.get("remote_do"), list):
        world["remote_do"].sort(key=lambda d: json.dumps(d, sort_keys=True))
        return json.dumps(world, indent=1).encode()
    return data


def run(scenario, sides, folder, stage=None):
    """Run scenario with these sides (each command's build copied to stage,
    when given); what it left, sides' own paths written as {bin}/{python}."""
    case = ParityCase("run")
    case.sides, case.folder, case.stage = sides, folder, stage
    case.run = lambda: None
    saved = os.environ.get("REX_CREW_TEST_BIN")
    result = unittest.TestResult()
    try:
        case.setUp()
        try:
            scenario(case)
            if case._fake is not None:
                case._fake.save()
            found = tree(case.base)
            if "rex-world.json" in found:
                found["rex-world.json"] = unordered_world(found["rex-world.json"])
            got = {"steps": case.steps, "tree": found,
                   "rex": calls(case.rex_log), "detached": case.detached_cut(),
                   "error": None}
        except Exception as e:  # a scenario's own assertion, or a crash
            got = {"steps": case.steps, "tree": {}, "rex": [], "detached": [],
                   "error": "%s: %s" % (type(e).__name__, e)}
    finally:
        case.doCleanups()
        shutil.rmtree(folder, True)
        if saved is None:
            os.environ.pop("REX_CREW_TEST_BIN", None)
        else:
            os.environ["REX_CREW_TEST_BIN"] = saved
    del result
    return normalize(got, sides, stage)


# What each side may pick for itself, written the same before comparing:
# install-rex's temporary file for `rex config check` (a random name), and
# the Python the frozen Python writes into init.lua's setup{} (the one it runs
# on), left out: the native build writes none (known difference
# install-rex-python-line).
SAME_ON_BOTH = [
    (re.compile(r"rex-crew-check-[A-Za-z0-9_]+\.lua"), "rex-crew-check-{tmp}.lua"),
    (re.compile(r'(setup\{ )python = \\?"[^"\\]*\\?", '), r'\1'),
]


def normalize(got, sides, stage=None):
    pairs = []
    for s in sides:
        pairs += s.own_paths()
    if stage:
        pairs += [(os.path.realpath(stage), "{bin}"), (stage, "{bin}")]
    pairs.sort(key=lambda pair: -len(pair[0]))

    def text(t):
        for old, new in pairs:
            t = t.replace(old, new)
        for pattern, new in SAME_ON_BOTH:
            t = pattern.sub(new, t)
        return t

    def value(v):
        if isinstance(v, str):
            return text(v)
        if isinstance(v, list):
            return [value(x) for x in v]
        if isinstance(v, dict):
            return {k: value(x) for k, x in v.items()}
        return v

    def data(b):
        for old, new in pairs:
            b = b.replace(old.encode(), new.encode())
        for pattern, new in SAME_ON_BOTH:
            b = re.compile(pattern.pattern.encode()).sub(new.encode(), b)
        return b

    return {"steps": [dict(s, side=s["side"].name, out=text(s["out"]), err=text(s["err"]),
                           args=value(s["args"])) for s in got["steps"]],
            "tree": {k: data(v) for k, v in got["tree"].items()},
            "rex": value(got["rex"]), "detached": value(got["detached"]),
            "error": got["error"]}


# ---------------------------------------------------------------------------
# Comparing two runs


def parsed(name, data):
    if name.endswith(".json"):
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError:
            return None
    if name.endswith(".jsonl"):
        try:
            return [json.loads(line) for line in data.decode("utf-8").splitlines() if line]
        except ValueError:
            return None
    return None


def text_diff(a, b, label):
    a = a.decode("utf-8", "replace") if isinstance(a, bytes) else a
    b = b.decode("utf-8", "replace") if isinstance(b, bytes) else b
    lines = difflib.unified_diff(a.splitlines(True), b.splitlines(True), "A " + label,
                                 "B " + label, n=1)
    return "".join(list(lines)[:40])


def compare(a, b):
    """What differs between two normalized runs, as readable lines."""
    out = []
    if a["error"] or b["error"]:
        if a["error"] != b["error"]:
            out.append("scenario error: A %r, B %r" % (a["error"], b["error"]))
    for i in range(max(len(a["steps"]), len(b["steps"]))):
        if i >= len(a["steps"]) or i >= len(b["steps"]):
            out.append("step %d: only one side ran it" % (i + 1))
            break
        sa, sb = a["steps"][i], b["steps"][i]
        what = "step %d (%s)" % (i + 1, " ".join(sa["args"]))
        if sa["code"] != sb["code"]:
            out.append("%s: exit %d vs %d" % (what, sa["code"], sb["code"]))
        usage = sa["code"] == sb["code"] == 2 and sa["err"].startswith("usage:")
        if usage and harness.usage_error_key(sa["err"]) == harness.usage_error_key(sb["err"]):
            sb = dict(sb, err=sa["err"])  # worded differently by argparse: allowed
        for k in ("out", "err"):
            if sa[k] != sb[k]:
                out.append("%s: std%s differs\n%s" % (what, k, text_diff(sa[k], sb[k], k)))
    ta, tb = a["tree"], b["tree"]
    for name in sorted(set(ta) - set(tb)):
        out.append("file only after A: %s" % name)
    for name in sorted(set(tb) - set(ta)):
        out.append("file only after B: %s" % name)
    for name in sorted(set(ta) & set(tb)):
        if ta[name] == tb[name]:
            continue
        pa, pb = parsed(name, ta[name]), parsed(name, tb[name])
        kind = ("same values, different bytes" if pa is not None and pa == pb
                else "different contents")
        out.append("file %s: %s\n%s" % (name, kind, text_diff(ta[name], tb[name], name)))
    if a["rex"] != b["rex"]:
        out.append("rex calls differ\n" + text_diff(
            "\n".join(json.dumps(c, sort_keys=True) for c in a["rex"]) + "\n",
            "\n".join(json.dumps(c, sort_keys=True) for c in b["rex"]) + "\n", "rex calls"))
    if a["detached"] != b["detached"]:
        out.append("background starts differ: A %r, B %r" % (a["detached"], b["detached"]))
    return out


# ---------------------------------------------------------------------------
# Scenarios: functions of a ParityCase. Each command they run is a step.

SCENARIOS = []


def scenario(fn):
    SCENARIOS.append(fn)
    return fn


@scenario
def init_and_config(t):
    root = t.init_crew()
    t.run_cli("config", cwd=root)
    t.run_cli("config", "--path", cwd=root)
    t.run_cli("projects")
    t.run_cli("projects", "--json")
    t.run_cli("init", "--name", "demo", "--crew", "x:claude", cwd=root)  # already there


@scenario
def repo_crew_and_move(t):
    root = t.project_dir("repo")
    t.run_cli("init", "--name", "repo", "--crew", "dev:claude", "rev:codex", "--in-repo",
              cwd=root)
    t.run_cli("config", cwd=root)
    t.run_cli("move", "--to-home", cwd=root)
    t.run_cli("config", "--path", cwd=root)
    t.run_cli("move", "--to-repo", cwd=root)


@scenario
def settings(t):
    root = t.init_crew()
    t.run_cli("set", "effort", "high", cwd=root)
    t.run_cli("set", "model", "opus", "--for", "dev", cwd=root)
    t.run_cli("set", "effort", "loud", cwd=root)  # refused
    t.run_cli("add", "qa", "--agent", "codex", "--role", "tests things", cwd=root)
    t.run_cli("add", "qa", "--effort", "low", cwd=root)
    t.run_cli("remove", "rev", cwd=root)
    t.run_cli("remove", "nobody", cwd=root)
    t.run_cli("config", cwd=root)


@scenario
def version(t):
    t.run_cli("version")
    t.run_cli("-p", "anything", "version")
    t.run_cli("--project=anything", "version")
    t.run_cli("version", "extra")  # exit 2: compared by its usage key
    t.run_cli("-p", "-1", "version")  # a negative number is a value, not an option
    t.run_cli("-p", "-x", "version")  # exit 2
    t.run_cli("version", "-x")  # exit 2


def statusline_snapshot(t, states, **extra):
    """The relay's snapshot of demo, current on the virtual clock."""
    snap = {"at": "2026-01-02T03:04:05Z", "time": t.clock()["wall"], "window_id": "window:fake",
            "outbox": 0, "mail": 0,
            "members": [{"name": n, "agent": "claude", "state": st, "msg": None, "pending": 0}
                        for n, st in states.items()]}
    snap.update(extra)
    t.write_json(os.path.join(t.state_home, "projects", "demo.status.json"), snap)


@scenario
def statusline_crew_line(t):
    root = t.init_crew()
    b = t.crew_tab()
    t.run_cli("statusline", env={"REX_BLOCK": b["leader"]})  # no snapshot: starts the relay
    statusline_snapshot(t, {"leader": "working", "dev": "blocked", "rev": "done"}, outbox=1)
    for width in ("200", "60", "40", "20", "12"):
        t.run_cli("statusline", "--width", width, env={"REX_BLOCK": b["leader"]})
        t.run_cli("statusline", "--color", "--width", width, env={"REX_BLOCK": b["dev"]})
    t.run_cli("statusline", env={"REX_BLOCK": b["rev"], "COLUMNS": "30"})
    t.run_cli("-p", "demo", "statusline", "rev")
    t.run_cli("report", "--from", "dev", "done", cwd=root)
    t.run_cli("statusline", "--color", env={"REX_BLOCK": b["leader"]})  # unread mail
    t.run_cli("-p", "nope", "statusline")  # exit 1
    t.run_cli("statusline")  # no pane: nothing


@scenario
def statusline_claude(t):
    root = t.init_crew()
    b = t.crew_tab()
    statusline_snapshot(t, {"leader": "idle", "dev": "working", "rev": "-"})
    command = "printf 'base one\\n'; echo \"$REX_CREW_STATUSLINE\"; cat >/dev/null"
    t.write_json(os.path.join(t.env["CLAUDE_CONFIG_DIR"], "settings.json"),
                 {"statusLine": {"type": "command", "command": command}})
    info = json.dumps({"session_id": "s/1", "cwd": os.path.join(root, "sub"),
                       "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
                       "effort": {"level": "high"},
                       "context_window": {"used_percentage": 64.5, "context_window_size": 200000,
                                          "total_input_tokens": 129000},
                       "rate_limits": {"five_hour": {"used_percentage": 12.5}}})
    dev = {"REX_BLOCK": b["dev"], "COLUMNS": "90"}
    t.run_cli("statusline", "--claude", stdin=info, env=dev)  # base off: no refresh
    t.run_cli("statusline", "--set-base", "show", cwd=root)
    t.run_cli("statusline", "--claude", stdin=info, env=dev)  # starts the refresh
    refresh = [d for d in t.detached() if "--claude-refresh" in d["argv"]]
    cut = refresh[0]["argv"].index("statusline")
    t.run_cli(*refresh[0]["argv"][cut:])  # the refresh itself, on the next side
    t.run_cli("statusline", "--claude", stdin=info, env=dev)  # the cached lines
    t.run_cli("statusline", "--claude", stdin=info, env=dict(dev, COLUMNS="40"))  # another key
    t.run_cli("statusline", "--claude", "--base", "run", stdin=info, env=dev)
    t.run_cli("statusline", "--claude", stdin="not json", env=dev)
    t.run_cli("statusline", "--claude", stdin=info)  # outside the crew
    for mode in ("run", "off", "default"):
        t.run_cli("statusline", "--set-base", mode, cwd=root)
    t.run_cli("statusline", "--set-base", "show", "--machine")
    t.run_cli("statusline", "--set-base", "default", "--machine")
    t.run_cli("statusline", "--machine")  # exit 1
    t.run_cli("statusline", "--remove", cwd=root)


@scenario
def overview(t):
    t.run_cli("overview")  # no projects yet
    root = t.init_crew()
    t.init_crew("closed")
    b = t.crew_tab()
    rex = t.fake_rex()
    rex.blocks[b["dev"]]["status"] = [{"state": "working", "updated_at": "1"}]
    t.run_cli("report", "--from", "dev", "done", cwd=root)
    t.run_cli("overview")
    t.run_cli("overview", "--json")
    statusline_snapshot(t, {"leader": "blocked", "dev": "idle", "rev": "-"},
                        window_id=rex.blocks[b["leader"]]["window_id"])
    t.run_cli("overview")
    rows = [{"name": "api", "root": "/srv/api", "kind": "repo", "crew": ["dev"], "tab": True,
             "counts": {"working": 1, "error": 1}, "mail": 2, "leader": "idle"}]
    rex.remotes.update({
        "new.ts.net": {"answers": {"do crew_overview": {"host_id": "h-new",
                                                        "overview": json.dumps(rows)}}},
        "old.ts.net": {"answers": {
            "do crew_overview": {"code": 1, "err": "error: no action named crew_overview"},
            "do crew_projects": {"host_id": "h-old", "projects": [
                {"name": "legacy", "tab": {"window_id": "w"}}, {"name": "plain"}]}}},
        "self.ts.net": {"answers": {"do crew_overview": {"host_id": "fake-host",
                                                         "overview": rows}}}})
    hosts = {"REX_CREW_HOSTS": "new.ts.net old.ts.net self.ts.net gone.ts.net"}
    t.run_cli("overview", "--all-hosts", env=hosts)
    t.run_cli("overview", "--all-hosts", "--json", env=hosts)
    del rex.remotes["new.ts.net"]  # gone: its last answer, stale
    t.run_cli("overview", "--all-hosts", env=hosts)
    t.run_cli("overview", "--all-hosts", "--budget", "0.8", "--json", env=hosts)


@scenario
def close_projects(t):
    """close: refused with its reasons, --dry-run, --json, --force, a crew
    with no open tab, --idle over several (this pane's own only when named,
    and last), other hosts' answers, and an older Rex closing pane by pane."""
    root = t.init_crew("demo")
    t.init_crew("web", ("sh:shell",))
    t.init_crew("api", ("sh:shell",))
    t.init_crew("gone", ("sh:shell",))
    rex = t.fake_rex()
    tabs = {name: t.crew_tab(name) for name in ("demo", "web", "api")}
    for name, b in tabs.items():
        rex.blocks[b["leader"]]["resume"] = [
            {"chosen": True, "command": ["claude", "--resume", name + "-leader"]}]
    b = tabs["demo"]
    rex.blocks[b["dev"]]["status"] = [{"state": "working", "msg": "running tests"}]
    t.edit_state("demo", lambda s: s.update(recrew_pending={
        "rev": {"action": "restart", "since": "2026-01-02T03:04:05Z"},
        "old": {"action": "close", "since": "2026-01-02T03:04:05Z"}}))
    t.run_cli("close", "demo")
    t.run_cli("close", "--json", cwd=root)
    t.run_cli("close", "demo", "--dry-run", "--force")
    t.run_cli("close", "demo", "web")
    t.run_cli("close", "--all-hosts", "demo")
    me = {"REX_BLOCK": tabs["web"]["leader"]}
    t.run_cli("close", "--idle", "--dry-run", env=me)
    t.run_cli("close", "--idle", "--json", env=me)
    t.run_cli("close", "--idle", "gone", "web", "nosuch", env=me)
    t.run_cli("close", "gone")
    rex.remotes.update({
        "far.ts.net": {"answers": {"whoami": {"host_id": "far"}, "do crew_close": {
            "result": json.dumps({"dry_run": True, "projects": [
                {"name": "x", "status": "would close", "reasons": []},
                {"name": "y", "status": "skipped", "reasons": ["dev: working"]}]})}}},
        "empty.ts.net": {"answers": {"whoami": {"host_id": "e"},
                                     "do crew_close": {"result": "{}"}}},
        "bad.ts.net": {"answers": {"whoami": {"host_id": "b"},
                                   "do crew_close": {"result": "not json"}}},
        "old.ts.net": {"answers": {"whoami": {"host_id": "o"}, "do crew_close": {
            "code": 1, "err": "error: no action named crew_close"}}},
        "self.ts.net": {"answers": {"whoami": {"host_id": "fake-host"}}}})
    hosts = {"REX_CREW_HOSTS": "far.ts.net empty.ts.net bad.ts.net old.ts.net self.ts.net"}
    t.run_cli("close", "--idle", "--all-hosts", "--dry-run", env=hosts)
    t.run_cli("close", "--idle", "--all-hosts", "--dry-run", "--json", env=hosts)
    rex.extra["unsupported"] = ["session.close_window"]
    rex.blocks[b["rev"]]["fails"] = ["close"]
    t.run_cli("close", "demo", "--force")
    rex.blocks[b["rev"]]["fails"] = []
    t.run_cli("close", "demo", "--force")
    t.run_cli("close", "demo")


@scenario
def brief_and_whoami(t):
    root = t.init_crew()
    b = t.crew_tab()
    t.run_cli("brief", "dev", cwd=root)
    t.run_cli("brief", cwd=root, env={"REX_BLOCK": b["rev"]})
    t.run_cli("whoami", env={"REX_BLOCK": b["dev"]})
    t.run_cli("whoami", "--json", env={"REX_BLOCK": b["leader"]})
    t.run_cli("whoami")


@scenario
def mail_report_and_log(t):
    root = t.init_crew()
    t.run_cli("report", "--from", "dev", "first: done", cwd=root)
    t.run_cli("report", "--from", "rev", "second\nwith two lines", cwd=root)
    t.run_cli("report", "--from", "nobody", "refused", cwd=root)
    t.run_cli("mail", cwd=root)
    t.run_cli("mail", "next", cwd=root)
    t.run_cli("mail", "--json", cwd=root)
    t.run_cli("mail", "read", "2", cwd=root)
    t.run_cli("mail", "all", cwd=root)
    t.run_cli("log", cwd=root)
    t.run_cli("log", "--json", cwd=root)


@scenario
def send_through_the_fake(t):
    root = t.init_crew()
    b = t.crew_tab()
    t.run_cli("send", "--from", "leader", "dev", "please look at the tests", cwd=root,
              env={"REX_BLOCK": b["leader"]})
    t.run_cli("send", "--from", "leader", "all", "stand-up in five", cwd=root,
              env={"REX_BLOCK": b["leader"]})
    t.run_cli("send", "--from", "dev", "rev", "a note", cwd=root, env={"REX_BLOCK": b["dev"]})
    t.run_cli("log", cwd=root)


@scenario
def messages_that_wait(t):
    """send and report when the message can't go in now: an agent that waits
    on the user, --force, a leader whose input box holds text, no Rex (the
    outbox), messages that aren't UTF-8, and status retrying what is pending."""
    root = t.init_crew("demo", ("dev:claude", "rev:codex", "sh:shell"))
    b = t.crew_tab()
    rex = t.fake_rex()
    lead = {"REX_BLOCK": b["leader"]}
    rex.blocks[b["dev"]]["status"] = [{"state": "blocked", "msg": "Allow Bash?"}]
    rex.blocks[b["rev"]]["status"] = []
    t.run_cli("send", "dev", "one", cwd=root, env=lead)
    t.run_cli("send", "dev,rev,sh", "two", cwd=root, env=lead)
    t.run_cli("send", "--force", "rev", "three", cwd=root, env=lead)
    t.run_cli("send", "dev,ghost", "nobody gets this", cwd=root, env=lead)
    t.run_cli("send", "dev", " ", cwd=root, env=lead)
    t.run_cli("send", "rev", cwd=root, env=lead, stdin="from stdin\r\nsecond line\n")
    t.run_cli("log", "--pending", cwd=root)
    with open(os.path.join(FIXTURES, "vt", "02-text.vt"), encoding="utf-8", newline="") as f:
        rex.blocks[b["leader"]]["vt"] = f.read()
    t.run_cli("report", "--from", "dev", "the user is typing", cwd=root)
    with open(os.path.join(FIXTURES, "vt", "01-empty-input.vt"), encoding="utf-8",
              newline="") as f:
        rex.blocks[b["leader"]]["vt"] = f.read()
    t.run_cli("send", "--from", "rev", "leader,dev", "now the box is empty", cwd=root)
    t.run_cli("report", "--from", "dev", os.fsdecode(b"not utf-8: \xff"), cwd=root)
    t.run_cli("send", "--from", os.fsdecode(b"d\xe9v"), "rev", "hi", cwd=root)
    rex.blocks[b["dev"]]["status"] = [{"state": "idle"}]
    t.run_cli("status", cwd=root)
    t.run_cli("status", "--json", cwd=root)
    t.run_cli("log", cwd=root)
    t.run_cli("mail", "all", cwd=root)
    t.env["REX_BIN"] = t.path("no-rex")
    t.run_cli("send", "--from", "dev", "rev,leader", "from a sandbox", cwd=root)
    t.run_cli("report", "--from", "rev", "also from a sandbox", cwd=root)


@scenario
def messages_over_files_changed_by_hand(t):
    """send and report over a log, a mailbox, a mail state and settings that
    aren't as rex-crew writes them, and when a paste or a key press fails."""
    root = t.init_crew("demo", ("dev:claude", "rev:codex", "sh:shell"))
    b = t.crew_tab()
    rex = t.fake_rex()
    lead = {"REX_BLOCK": b["leader"]}
    state_file(
        t, "demo.log.jsonl",
        {"status": "pending"}, {"to": "dev", "status": "pending"},
        {"to": 5, "text": "five", "status": "pending"},
        {"to": ["dev"], "text": "a list", "status": "pending"},
        {"to": "dev", "text": {"not": "text"}, "status": "pending"},
        {"to": "dev", "text": None, "status": "pending", "control": True},
        {"to": "ghost", "text": "to nobody", "status": "pending"},
        {"to": "sh", "text": "echo from the outbox", "status": "pending", "via": "outbox"},
        {"to": "dev", "text": "/compact", "status": "pending", "control": 1, "from": "rex-crew"},
        b"not json\n", b"[1, 2]\n", b"\xff\xfe\n", b"\n",
        {"id": 7, "at": "2025-12-31T10:00:00Z", "from": "dev", "to": "leader",
         "text": "by number", "status": "pending"},
        {"id": ["x"], "at": "2025-12-31T10:01:00Z", "from": None, "to": "leader",
         "text": {"not": "text"}, "status": "pending", "reason": "x"},
        {"id": "", "from": ["a"], "to": "leader", "text": "[from ['a']] a list of senders",
         "status": "pending"},
        {"to": "leader", "status": "pending"},
        {"id": "eeee5555", "at": 5, "from": "rev", "to": "leader",
         "text": "  [from rev] spaces around \u00e9t\u00e9 ", "status": "pending"})
    # A mailbox whose last line was cut short, after one that isn't a message.
    state_file(t, "demo.mail.jsonl",
               {"seq": 4, "id": "aaaa0004", "at": "2025-12-30T00:00:00Z", "from": "dev",
                "text": "four"},
               {"seq": "5", "text": "not numbered"},
               b'{"seq": 6, "id": "aaaa0006", "from": "dev", "text": "cut sh')
    t.run_cli("send", "rev", "one", cwd=root, env=lead)
    t.run_cli("log", cwd=root)
    t.run_cli("mail", "all", cwd=root)
    mail_state = os.path.join(t.state_home, "projects", "demo.mail.json")
    for n, notice in enumerate((
            "typed", ["x"], {"time": "x", "reads": "y", "repeats": -9, "seq": [1]},
            {"time": True, "reads": 1.5, "repeats": "2", "seq": None, "seen": 0},
            {"time": 1e9, "reads": 0, "repeats": 7, "seq": 99, "seen": True},
            {"time": 1767323045.0, "reads": 0, "repeats": 1, "seq": 1, "seen": False})):
        t.write_json(mail_state, {"upto": 2, "extra": [4, "x"], "reads": 1, "notice": notice})
        rex.blocks[b["leader"]]["status"] = [{"state": "idle", "updated_at": (
            "2026-13-45T25:61:61Z", 5, "2026-01-02T03:04:60Z", "2026-01-02T12:04:06.5+09:00",
            "2026-01-01T22:04:06-0500", "2026-01-02T03:04:06")[n]}]
        t.run_cli("report", "--from", "dev", "about notice %d" % n, cwd=root)
    t.run_cli("mail", "all", cwd=root)
    # Settings of another type: the pause before Enter, the input marker.
    for delay in ("soon", None, -1, [0.1], True, "0.25", " 1_0 ", 2, 0):
        t.edit_crew("demo", lambda c: c.update(agents={
            "claude": {"submit_delay": delay, "input_marker": 5}}))
        t.run_cli("send", "dev,leader", "--from", "rev", "delay %r" % (delay,), cwd=root)
    t.edit_crew("demo", lambda c: c.update(agents={}))
    # A paste, a key press and typing that fail.
    rex.blocks[b["dev"]]["status"] = [{"state": "blocked", "msg": "Allow?"}]
    t.run_cli("send", "dev", "waits", cwd=root, env=lead)
    rex.blocks[b["dev"]]["status"] = [{"state": "idle"}]
    rex.blocks[b["dev"]]["fails"] = ["paste"]
    t.run_cli("send", "rev", "an older one can't be retried", cwd=root, env=lead)
    t.run_cli("report", "--from", "rev", "filed all the same", cwd=root)
    rex.blocks[b["dev"]]["fails"] = ["send-key"]
    t.run_cli("send", "rev,leader", "--from", "dev", "enter fails for dev", cwd=root)
    rex.blocks[b["dev"]]["fails"] = []
    rex.blocks[b["leader"]]["fails"] = ["paste"]
    t.run_cli("mail", "next", cwd=root)
    t.run_cli("report", "--from", "rev", "the leader can't be told", cwd=root)
    rex.blocks[b["sh"]]["fails"] = ["send"]
    t.run_cli("send", "sh", "echo typing fails", cwd=root, env=lead)
    rex.blocks[b["rev"]]["fails"] = ["process", "program_status"]
    t.run_cli("send", "rev", "no answer about the pane", cwd=root, env=lead)
    t.run_cli("log", "-n", "40", cwd=root)
    t.run_cli("mail", "all", cwd=root)


def relay_once(t, root):
    """`relay --once`, its lines' pid written PID (each run has its own)."""
    t.run_cli("relay", "--once", cwd=root)
    step = t.steps[-1]
    step["out"] = re.sub(r"^(\S+ relay )\d+: ", r"\1PID: ", step["out"], flags=re.M)


@scenario
def relay_over_the_outbox(t):
    """relay --once over the outbox: messages sent from a sandbox, files
    written by hand (not JSON, not an object, unknown senders and
    recipients, a plain shell pane, members a re-crew removed), a member
    that can't take messages yet, then the re-crew work left for later."""
    root = t.init_crew("demo", ("dev:claude", "rev:codex", "sh:shell"))
    b = t.crew_tab()
    rex = t.fake_rex()
    os.makedirs(os.path.join(t.state_home, "projects"), exist_ok=True)
    rex_bin = t.env.get("REX_BIN")
    t.env["REX_BIN"] = t.path("no-rex")
    t.run_cli("send", "--from", "dev", "rev", "from a sandbox", cwd=root)
    t.run_cli("report", "--from", "rev", "a report from a sandbox", cwd=root)
    t.run_cli("send", "--from", "rev", "dev,sh", "to dev and sh", cwd=root)
    t.env["REX_BIN"] = rex_bin
    box = os.path.join(root, ".rex-crew", "outbox")
    for n, body in enumerate((
            b"not json", b"\xff\xfe", b"",
            {"from": "ghost", "to": "rev", "text": "who?"},
            {"from": "dev", "to": "nobody", "text": "to nobody"},
            {"from": "dev", "to": 7, "text": "to a number"},
            {"from": "rev", "to": "sh", "text": "echo hi"},
            {"id": 9, "at": "2026-01-01T00:00:00Z", "from": "dev", "to": "leader",
             "text": "  numbered  "},
            {"from": "old", "to": "leader", "text": "last words"},
            {"from": "old", "to": "dev", "text": "psst"},
            {"from": "dev", "to": "old", "text": "bye"})):
        os.makedirs(box, exist_ok=True)
        with open(os.path.join(box, "%020d-h%02d.json" % (n, n)), "wb") as f:
            f.write(body if isinstance(body, bytes) else json.dumps(body).encode())
    t.edit_state("demo", lambda s: s.update(recrew_removed={"old": "2026-01-02T03:04:05Z"}))
    rex.blocks[b["dev"]]["status"] = [{"state": "blocked", "msg": "Allow Bash?"}]
    relay_once(t, root)
    t.run_cli("log", "-n", "40", cwd=root)
    t.run_cli("mail", "all", cwd=root)
    rex.blocks[b["dev"]]["status"] = [{"state": "idle"}]
    relay_once(t, root)
    # A re-crew whose first entry is moot while the other two wait: they
    # keep their order, and so does the state around the list.
    since = "2026-01-02T03:04:05Z"
    for name in ("dev", "rev"):
        rex.blocks[b[name]]["status"] = [{"state": "working", "msg": "busy"}]
    t.edit_state("demo", lambda s: s.update(recrew_pending={
        "ghost": {"action": "restart", "since": since},
        "dev": {"action": "restart", "since": since},
        "rev": {"action": "restart", "since": since}}, later="a key after the list"))
    relay_once(t, root)
    for name in ("dev", "rev"):
        rex.blocks[b[name]]["status"] = [{"state": "idle"}]
    relay_once(t, root)
    t.run_cli("log", "-n", "6", cwd=root)
    # What a re-crew left for later: a restart with the role note, one for
    # a member no longer in the crew, a close of a member added back.
    t.edit_crew("demo", lambda c: c["crew"][1].update(role="Reviews the docs"))
    rex.blocks[b["rev"]]["status"] = [{"state": "idle"}]
    t.edit_state("demo", lambda s: s.update(recrew_pending={
        "rev": {"action": "restart", "since": "2026-01-02T03:04:05Z", "fresh": False,
                "cd": None, "role": True},
        "ghost": {"action": "restart", "since": "2026-01-02T03:04:05Z"},
        "dev": {"action": "close", "since": "2026-01-02T03:04:05Z", "block_id": b["dev"]}}))
    relay_once(t, root)
    t.run_cli("log", "-n", "40", cwd=root)
    t.run_cli("status", "--json", cwd=root)


@scenario
def relay_over_outbox_files_of_another_shape(t):
    """Outbox files the Python's relay died on (it then delivered nothing
    more): a scenario of its own, once to leave relay_over_the_outbox's
    files compared."""
    root = t.init_crew("demo", ("dev:claude", "rev:codex"))
    t.crew_tab()
    os.makedirs(os.path.join(t.state_home, "projects"), exist_ok=True)
    box = os.path.join(root, ".rex-crew", "outbox")
    for n, body in enumerate(([1, 2], {"from": "dev", "to": "rev", "text": 5})):
        t.write_json(os.path.join(box, "%020d-z%d.json" % (n, n)), body)
    t.run_cli("relay", "--once", cwd=root)
    t.run_cli("log", "-n", "3", cwd=root)


@scenario
def status_and_statusline(t):
    root = t.init_crew()
    b = t.crew_tab()
    t.fake_rex().blocks[b["dev"]]["status"] = [{"state": "working", "updated_at": "1"}]
    t.run_cli("status", cwd=root)
    t.run_cli("status", "--json", cwd=root)
    t.run_cli("-p", root, "statusline", "leader")
    info = json.dumps({"model": {"display_name": "Opus 5.5"}, "effort": {"level": "high"},
                       "context_window": {"used_percentage": 36.4}, "cwd": root})
    for columns in ("120", "40", "16"):
        t.run_cli("-p", root, "statusline", "--claude", "leader", stdin=info,
                  env={"COLUMNS": columns})
    t.run_cli("overview")
    t.run_cli("overview", "--json")


@scenario
def status_rows_and_what_it_learns(t):
    """status over what it learns and shows: sessions (Rex's resume record,
    Codex's rollouts), launch records read from ps, where a setting comes
    from, a re-crew that waits, the tab without the leader's pane, the
    init.lua warning; and over state, log, rollout and crew files changed by
    hand."""
    root = t.init_crew("demo", ("dev:claude", "rev:codex", "qa:codex", "oc:opencode",
                                "sh:shell"))
    b = t.crew_tab()
    rex = t.fake_rex()

    def status(**env):
        t.run_cli("status", cwd=root, env=env)
        t.run_cli("status", "--json", cwd=root, env=env)

    def slot(st, name):
        return st["leader"] if name == "leader" else st["crew"][name]

    def set_slot(name, **fields):
        def change(st):
            slot(st, name).update(fields)
        t.edit_state("demo", change)

    def rollout(name, raw=None, day="2026/01/02", **payload):
        path = os.path.join(t.env["CODEX_HOME"], "sessions", day, "rollout-%s.jsonl" % name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        meta = {"type": "session_meta", "payload": dict(
            {"id": name.upper(), "cwd": root, "timestamp": "2026-01-02T03:03:10Z"}, **payload)}
        with open(path, "wb") as f:
            f.write(raw if raw is not None else (json.dumps(meta) + "\n{}\n").encode())

    def no_rollouts():
        for folder, _, names in os.walk(os.path.join(t.env["CODEX_HOME"], "sessions")):
            for name in names:
                os.unlink(os.path.join(folder, name))

    def ps(member, command):
        rex.ps[str(rex.pid(b[member]))] = command

    # Sessions and launch records, learned and then answered from the state.
    since = "2026-01-02T03:03:05Z"
    rex.blocks[b["leader"]]["resume"] = [
        {"chosen": False, "command": ["claude", "--resume", "OLD"]},
        {"chosen": True, "reported_command": ["claude", "--resume", "L1"]}]
    rex.blocks[b["dev"]]["resume"] = [
        {"chosen": True, "command": ["claude", "--model", "x", "--resume", "S1"]}]
    set_slot("rev", started_at=since)
    set_slot("qa", started_at=since)
    rollout("b", timestamp="2026-01-02T03:03:30Z")
    rollout("a")
    rollout("c", cwd=t.path("elsewhere"), timestamp="2026-01-02T03:03:00Z")
    rollout("d", day="2025/12/31")
    ps("dev", "claude --effort high --model=opus --resume S1")
    ps("rev", "codex -c model_reasoning_effort=\"high\" -m 'gpt-6' resume A")
    ps("qa", "codex --model")
    t.write_json(os.path.join(t.env["CLAUDE_CONFIG_DIR"], "settings.json"),
                 {"effortLevel": "low", "model": "sonnet"})
    status()
    ps("dev", "claude --effort max")
    rex.blocks[b["dev"]]["resume"] = [{"chosen": True, "command": ["claude", "--resume"]}]
    status()
    rex.blocks[b["dev"]]["process"]["foreground"]["pid"] = 4242
    rex.ps["4242"] = "claude --effort max --model haiku"
    rex.blocks[b["dev"]]["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S2"]}]
    set_slot("leader", launched={"effort": "max", "pid": None, "model": None})
    status(TZ="Pacific/Honolulu")

    # Where a setting comes from, and one changed since the agent started.
    def settings(c):
        c["leader"]["effort"] = "max"
        c["crew"][0]["model"] = "haiku"
        c["crew"][1]["effort"] = "medium"
        c["defaults"] = {"effort": "low", "model": {"codex": "gpt-6", "opencode": "x/y"}}
    t.edit_crew("demo", settings)
    status()

    # What the agents say, and a re-crew that waits.
    t.edit_crew("demo", lambda c: c["crew"][0].update(role="builds  the\tthing"))
    rex.blocks[b["leader"]]["status"] = [{"state": "working", "msg": "x" * 61}]
    rex.blocks[b["rev"]]["status"] = []
    rex.blocks[b["qa"]]["status"] = [{"state": "blocked", "msg": " Allow\n  this? "}]
    rex.blocks[b["sh"]]["process"] = {"foreground": {"argv0": "-zsh", "name": "zsh", "pid": 7}}
    t.edit_state("demo", lambda st: st.update(recrew_pending={
        "dev": {"action": "restart"}, "rev": {"action": "close"},
        "sh": {"action": "restart"}, "gone": {"action": "close"}}))
    status()
    rex.blocks[b["dev"]]["status"] = [
        {"state": "working", "msg": "2 shells still running", "app": "claude-code",
         "updated_at": "2026-01-02T03:04:09Z"},
        {"id": "b0", "state": "working", "app": "claude-code"},
        {"id": "b1", "state": "working", "app": "claude-code"}]
    status()
    rex.blocks[b["dev"]]["status"] = [{"state": "idle", "app": "claude-code"}]
    with open(os.path.join(FIXTURES, "vt", "22-claude-idle-three-shells.vt"), encoding="utf-8",
              newline="") as f:
        rex.blocks[b["dev"]]["vt"] = f.read()
    status()
    rex.blocks[b["dev"]]["vt"] = "· 12 background tasks · x\r\n\x1b[2m\x1b[0m\n \n"
    status()
    rex.blocks[b["dev"]]["vt"] = "3 shellss"
    status()

    # The warning about init.lua lines that load nothing.
    marker = " -- rex-crew: managed line"
    init_lua = os.path.join(t.env["XDG_CONFIG_HOME"], "rex", "init.lua")
    os.makedirs(os.path.dirname(init_lua), exist_ok=True)
    here = t.path("lua here")
    os.makedirs(here, exist_ok=True)
    open(os.path.join(here, "rex_crew.lua"), "w").close()
    gone = t.path("gone")
    for text in (
            'do\n  package.path = "%s/?.lua;" .. path%s\nend%s\n' % (gone, marker, marker),
            'do\n  package.path = "%s/?.lua;" .. path%s\nend%s\n' % (here, marker, marker),
            'require("rex_crew").setup{}%s\n' % marker,
            'x\r  package.path = "%s\\\\a\\"b\\nc/?.lua;" .. path%s\rmore' % (gone, marker),
            'package.path = "a" package.path = "%s\\/?.lua;" .. path%s\n' % (gone, marker),
            'package.path = "%s/?.lua;" .. path\nprint(1)%s\n' % (gone, marker),
            b"\xff\n" + ('package.path = "%s/?.lua;" .. path%s\n' % (gone, marker)).encode()):
        with open(init_lua, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode())
        status()
    mine = t.path("my-init.lua")
    with open(mine, "w") as f:
        f.write('package.path = "%s/?.lua;" .. path%s\n' % (gone, marker))
    status(REX_CONFIG=mine)
    os.unlink(init_lua)

    # The tab without the leader's pane: where most of the crew's panes are.
    first = rex.blocks[b["dev"]]["window_id"]
    other = rex.window(rex.windows[first]["session_id"], "other")
    del rex.blocks[b["leader"]]
    rex.blocks[b["sh"]]["window_id"] = other
    status()
    for name in ("dev", "rev", "qa"):
        rex.blocks[b[name]]["window_id"] = other
    status()

    # State changed by hand (the Python gave a traceback over the first of
    # these).
    for odd in (5, "x", ["dev"], {"dev": 5, "rev": {"action": "close"}, "qa": {},
                                  "oc": {"action": 5}, "sh": {"action": ["restart"]}}):
        t.edit_state("demo", lambda st: st.update(recrew_pending=odd))
        status()
    set_slot("dev", session=["a"], launched={"pid": "x", "effort": ["a", 1.0, True]})
    set_slot("qa", session=5, launched=[1], started_at=5)
    set_slot("rev", session=None, started_at=True, block_id=7)
    set_slot("oc", launched={"pid": None, "model": {"a": None}, "effort": "ignored"})
    status()
    set_slot("rev", started_at=since, block_id=b["rev"],
             launched={"pid": 1.0, "effort": 2, "model": False})
    set_slot("qa", session={"a": 1}, launched={"effort": 1.5, "model": ""})
    status()
    state_file(t, "demo.log.jsonl", {"status": "pending"}, {"status": "pending", "to": None},
               {"status": "pending", "to": ["dev"], "text": "x"},
               {"status": "pending", "to": "qa", "text": 5},
               {"status": "pending", "to": "qa", "text": "x", "control": 1},
               {"status": ["pending"], "to": "qa", "text": "x"})
    rex.blocks[b["qa"]]["status"] = [{"state": "working"}]
    status()

    # Rollouts of another shape than Codex writes.
    good = {"id": "A", "cwd": root, "timestamp": "2026-01-02T03:03:10Z"}

    def meta(**payload):
        return json.dumps({"type": "session_meta", "payload": dict(good, **payload)}).encode()
    for raw in (b"[]", b"5", b"null", b"", b"\n" + meta(), b'{"type": "session_meta"}',
                b'{"type": "session_meta", "payload": "x"}',
                json.dumps({"type": 5, "payload": good}).encode(),
                meta(cwd=5), meta(cwd=["a"]), meta(cwd="a\x00b"), meta(id=["a"]), meta(id=5),
                meta(id={"a": 1}), meta(id=""), meta(id=5, session_id="S"),
                meta().replace(b'"A"', b'"\xff"'), meta()[:-1], b"\xef\xbb\xbf" + meta(),
                meta(id=None, session_id="S"), meta() + b"\r\n\xff\n", b" " + meta() + b" \r\n",
                meta(timestamp=5), meta(cwd=None), meta(cwd=0)):
        no_rollouts()
        set_slot("rev", session=None)
        rollout("a", raw=raw)
        t.run_cli("status", "--json", cwd=root)
    no_rollouts()
    set_slot("rev", session=None)
    for name in ("m", "b", "x"):
        rollout(name)
    rollout("z", timestamp=["2020"])
    rollout("y", day="2026/01/01", timestamp="2026-01-01T00:00:00Z")
    t.run_cli("status", "--json", cwd=root, env={"TZ": "Pacific/Honolulu"})
    home = t.path("co[d]ex*")
    t.env["CODEX_HOME"] = home
    set_slot("rev", session=None)
    rollout("a", id="BRACKETS")
    t.run_cli("status", "--json", cwd=root)

    # A command line that isn't UTF-8.
    ps("dev", {"hex": b"claude --effort hi\xffgh --model \xe9 x\r\n".hex()})
    set_slot("dev", launched=None, session=None)
    t.run_cli("status", "--json", cwd=root)

    # Presets of another shape; an agent nobody defined.
    ps("dev", "claude --effort high --model=opus e x")
    for flags in (5, True, "--effort", {"--effort": 1}, [5, None, "--effort"], [["--effort"]],
                  ["e"], []):
        t.edit_crew("demo", lambda c: c.update(agents={"claude": {"effort_flags": flags,
                                                                  "session_flag": flags}}))
        set_slot("dev", launched=None, session=None)
        t.run_cli("status", "--json", cwd=root)
    t.edit_crew("demo", lambda c: c.update(agents={"claude": {"session": 5, "start": 5},
                                                   "codex": {"start": None}}))
    status()
    t.edit_crew("demo", lambda c: c["crew"][3].update(agent="nope"))
    status()


@scenario
def up_from_a_shell(t):
    root = t.init_crew()
    rex = t.fake_rex()
    rex.block(rex.window(rex.session("main"), "work"), "term", block_id="block:me")
    t.run_cli("up", cwd=root, env={"REX_BLOCK": "block:me"})
    t.run_cli("up", cwd=root, env={"REX_BLOCK": "block:me"})
    t.run_cli("status", cwd=root)
    t.run_cli("statusline", "--remove", cwd=root)


@scenario
def up_layouts_and_a_second_tab(t):
    """up: the layout Rex is asked for (two columns, members added later, a
    leader ratio as text), a preset's pane environment, panes started and
    labelled again, the crew status line next to the user's own, --json, a
    second tab refused and then taken with --force (one pane won't move),
    and --lead."""
    root = t.init_crew(crew=("dev:claude", "rev:shell", "qa:shell", "ops:shell", "doc:mine"))

    def change(cfg):
        cfg["agents"] = {"mine": {"start": [], "env": {"MINE": "{name}/{project}", "NONE": "",
                                                       "REX_CREW_NAME": "over"}}}
        cfg["layout"] = {"leader_ratio": " 0.3 "}
    t.edit_crew("demo", change)
    settings = os.path.join(root, ".claude", "settings.local.json")
    t.write_json(settings, {"statusLine": {"type": "command", "command": "my-line"}})
    rex = t.fake_rex()
    main = rex.session("main")
    rex.block(rex.window(main, "work"), "term", block_id="block:me")
    here = {"REX_BLOCK": "block:me"}
    t.run_cli("up", cwd=root, env=here)
    t.run_cli("add", "x1", "--agent", "shell", cwd=root)
    t.run_cli("add", "x2", "--agent", "shell", cwd=root)
    t.run_cli("up", "--json", cwd=root, env=here)
    st = t.state("demo")
    rex = t.fake_rex()
    rex.blocks[st["crew"]["dev"]["block_id"]]["process"] = {
        "foreground": {"argv0": "-zsh", "name": "zsh"}}
    rex.blocks[st["crew"]["qa"]["block_id"]]["label"] = "renamed"
    rex.save()
    with open(settings, "w") as f:
        f.write("{nope")
    t.run_cli("up", cwd=root, env=here)
    os.remove(settings)
    t.run_cli("up", cwd=root, env=here)
    rex = t.fake_rex()
    rex.blocks[st["crew"]["rev"]["block_id"]]["fails"] = ["close"]
    rex.block(rex.window(main, "other"), "shell", block_id="block:other")
    rex.save()
    other = {"REX_BLOCK": "block:other"}
    t.run_cli("up", cwd=root, env=other)
    t.run_cli("up", cwd=root, env={"REX_BLOCK": st["crew"]["qa"]["block_id"]})
    t.run_cli("up", "--force", "--json", cwd=root, env=other)
    t.edit_crew("demo", lambda c: c.update(leader={"agent": "here"}, agents={
        "here": {"start": ["sh", "-c", "echo leading", "{name}"]}}))
    t.run_cli("up", "--lead", cwd=root, env=other)
    t.run_cli("status", "--json", cwd=root)


@scenario
def cycle_round_the_tabs(t):
    """cycle: the order of the open tabs here and (from the cache) on other
    hosts, the move from a pane or a session, showing the target, and --app's
    skipped hosts, notices and the slow hosts it remembers."""
    t.virtual_clock(wall=1767323045.0)
    root = t.init_crew("demo", crew=("dev:shell",))
    t.init_crew("alpha", crew=())
    demo, alpha = t.crew_tab("demo"), t.crew_tab("alpha")

    def far(name, host, session, window):
        short = host.split(".")[0]
        return {"name": name, "host": host, "host_name": short,
                "label": "%s \u00b7 %s" % (name, short),
                "tab": {"session_id": session, "window_id": window, "blocks": ["blk-" + name]}}
    t.write_json(os.path.join(t.state_home, "cycle-hosts.json"), {
        "at": 1767323045.0 - 20, "hosts": ["pro.ts.net", "air.ts.net"], "skipped": [],
        "rows": {"pro.ts.net": [far("q", "pro.ts.net", "rs", "rq"), far("p", "pro.ts.net", "rs", "rp")],
                 "air.ts.net": [far("z", "air.ts.net", "as", "az"), {"name": "shut", "tab": None}]}})
    app = {"client_id": "client:app-1", "info": {"kind": "app", "label": "Mac"}}
    rex = t.fake_rex()
    rex.answers["client ls"] = {"clients": [app]}
    rex.remotes["pro.ts.net"] = {"answers": {"client ls": {"clients": [
        dict(app, client_id="client:there-9")]}}}
    rex.remotes["air.ts.net"] = {"answers": {"client ls": {"clients": []}}}
    rex.save()
    for args, block in ((["next"], demo["leader"]), (["prev"], alpha["leader"]),
                        (["next", "--json"], "blk-p"), (["prev", "--no-focus", "--json"], None),
                        (["next", "--session", "as", "--no-focus"], None),
                        (["next", "--no-hosts", "--json"], demo["leader"]),
                        (["next", "--client", "client:x"], alpha["leader"]),
                        (["next", "--app", "--no-focus", "--json"], "blk-q"),
                        (["next", "--app", "--no-focus"], "blk-q"),
                        (["prev", "--app", "--no-focus", "--json"], alpha["leader"]),
                        ([], None), (["sideways"], None)):
        t.run_cli("cycle", *args, cwd=root, env={"REX_BLOCK": block})
    rex = t.fake_rex()
    rex.remotes["pro.ts.net"]["answers"]["client ls"] = {"code": 1, "err": "error: no route"}
    rex.save()
    t.run_cli("cycle", "next", "--app", "--no-focus", "--json", cwd=root,
              env={"REX_BLOCK": demo["leader"]})
    t.run_cli("cycle", "next", "--app", "--no-focus", "--json", cwd=root,
              env={"REX_BLOCK": demo["leader"]})


@scenario
def open_here_and_on_another_host(t):
    """open: a tab from nothing (Rex's first session, or a new one), repaired,
    shown by an app; and --host: opened there and switched to, the reasons it
    says it couldn't switch, and hosts that fail."""
    root = t.init_crew(crew=("dev:claude", "rev:shell"))
    rex = t.fake_rex()
    rex.save()
    t.run_cli("open", "--no-focus", cwd=root)
    st = t.state("demo")
    rex = t.fake_rex()
    del rex.blocks[st["crew"]["rev"]["block_id"]]
    rex.save()
    t.run_cli("open", "--client", "client:mine", "--json", cwd=root)
    t.run_cli("open", "demo", "--no-focus", cwd=t.work)
    t.run_cli("open", "nope", cwd=t.work)
    app = {"client_id": "client:local-1234", "info": {"kind": "app", "label": "Mac"}}
    there = {"client_id": "client:remote-5678", "info": {"kind": "app", "label": "Mac"}}
    opened = {"project": "demo", "root": "/there/demo", "session_id": "session:there",
              "window_id": "window:there", "created_window": True, "statusline": {},
              "added": {"1": "dev"}, "moved": {},
              "started": {"2": {"name": "rev", "command": "x"},
                          "1": {"name": "dev", "command": "claude --resume S1"}}}

    def host(**answers):
        rex = t.fake_rex()
        rex.remotes["pro.tail.ts.net"] = {"answers": dict({
            "whoami": {"host_id": "host:pro"}, "do crew_open": opened,
            "client ls": {"clients": [there]}}, **answers)}
        rex.answers["client ls"] = {"clients": [app]}
        rex.save()
    host()
    t.run_cli("open", "--host", "pro.tail.ts.net", "demo", cwd=t.work)
    t.run_cli("open", "--host", "pro.tail.ts.net", "demo", "--json", cwd=t.work)
    t.run_cli("open", "--host", "pro.tail.ts.net", "demo", "--client", "nobody", cwd=t.work)
    host(**{"client ls": {"clients": [dict(there, info={"kind": "app", "label": "B"})]}})
    t.run_cli("open", "--host", "pro.tail.ts.net", "demo", "--json", cwd=t.work)
    for answers in ({"whoami": {"host_id": "fake-host"}}, {"whoami": {"code": 1, "err": "x"}},
                    {"do crew_open": {}}, {"do crew_open": {"code": 1, "err": "error: boom"}}):
        host(**answers)
        t.run_cli("open", "--host", "pro.tail.ts.net", "demo", cwd=t.work)
    t.run_cli("open", "--host", "pro.tail.ts.net", cwd=t.work)
    t.run_cli("open", "--host", "pro.tail.ts.net", "demo", "--fresh", cwd=t.work)
    t.run_cli("open", "--host", "nowhere", "demo", cwd=t.work)


@scenario
def peek_and_restart(t):
    root = t.init_crew()
    b = t.crew_tab()
    t.fake_rex().blocks[b["dev"]]["screen"] = "line one\nline two\n"
    t.run_cli("peek", "dev", cwd=root)
    t.run_cli("restart", "rev", cwd=root, env={"REX_BLOCK": b["leader"]})
    t.run_cli("status", cwd=root)


@scenario
def recrew_plans(t):
    root = t.init_crew(crew=("dev:claude", "rev:codex", "oc:opencode"))
    b = t.crew_tab()
    t.fake_rex().blocks[b["rev"]]["status"] = [{"state": "working", "updated_at": "1"}]
    plan = t.path("plan.json")
    with open(plan, "w") as f:
        json.dump({"crew": [{"name": "dev", "model": "opus", "role": "builds"},
                            {"name": "rev", "effort": "high"},
                            {"name": "qa", "agent": "codex", "role": "QA"}],
                   "leader": {"effort": "high"}}, f)
    t.run_cli("recrew", "--plan", plan, "--dry-run", cwd=root)
    t.run_cli("recrew", "--plan", plan, "--dry-run", "--json", cwd=root)
    t.run_cli("recrew", "--plan", plan, "--close", cwd=root, env={"REX_BLOCK": b["leader"]})
    t.run_cli("recrew", "--apply-pending", cwd=root)
    t.fake_rex().blocks[b["rev"]]["status"] = [{"state": "idle", "updated_at": "2"}]
    t.run_cli("recrew", "--apply-pending", "--json", cwd=root)
    t.run_cli("status", cwd=root)
    t.run_cli("log", cwd=root)
    t.run_cli("recrew", "--plan", "-", "--dry-run", cwd=root,
              stdin=json.dumps({"crew": [{"name": "dev", "role": 5}]}))


@scenario
def install_rex_round_trip(t):
    """install-rex adding, keeping, removing and putting back its lines in
    init.lua, around the user's own, with rex config check and reload
    answering each way (porter2's probe, phase 6). No mixed runs: a side
    finding the other's Python in setup{} rightly writes its own lines again."""
    marker = "-- rex-crew: managed line"
    rex = t.fake_rex()
    init = t.path("xdg-config", "rex", "init.lua")
    os.makedirs(os.path.dirname(init), exist_ok=True)

    def put(text):
        if os.path.islink(init) or os.path.isfile(init):
            os.remove(init)
        with open(init, "w") as f:
            f.write(text)

    t.run_cli("install-rex")
    t.run_cli("install-rex")
    t.run_cli("install-rex", "--uninstall")
    t.run_cli("install-rex", "--uninstall")
    put('-- mine\n  local ok, err = pcall(function() require("rex_crew").setup{ python = "/old", '
        'rex_bin = "/r", grace = 30, name = "x; y", t = { 1, a = "b" }, f = os.getenv("X") } '
        'end) ' + marker + "\n")
    t.run_cli("install-rex")
    put('  local ok, err = pcall(function() require("rex_crew").setup{ python = "p", '
        'name = "x } end) ' + marker + "\n")
    t.run_cli("install-rex")
    put('do %s\n  package.path = "/gone/rex/?.lua;" .. path %s\nend %s\n' % (marker, marker, marker))
    t.run_cli("install-rex")
    with open(t.path("xdg-config", "rex", "rex_crew.lua"), "w") as f:
        f.write("-- `rex-crew install-rex` copies this file to Rex's config directory\n")
    t.run_cli("install-rex", "--no-reload")
    rex.answers["config reload"] = {"code": 1, "err": "no server"}
    put("-- mine\n")
    t.run_cli("install-rex")
    rex.answers["config check"] = {"code": 1, "out": "bad\n", "err": "worse"}
    t.run_cli("install-rex", "--uninstall")
    put("x\n")
    t.run_cli("install-rex")
    rex.answers.pop("config check")
    os.remove(init)
    os.symlink("/nonexistent/dir/init.lua", init)
    t.run_cli("install-rex")
    os.remove(init)
    os.makedirs(init)
    t.run_cli("install-rex")


install_rex_round_trip.mixed = False


def git(t, cwd, *args):
    """git in the scenario's folder, with fixed names and dates: the same
    commits, the same hashes, on both sides."""
    env = dict(t.base_env(), **t.env)
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_AUTHOR_DATE="2026-01-02T03:04:05Z",
               GIT_COMMITTER_DATE="2026-01-02T03:04:05Z")
    subprocess.run(["git", "-C", cwd] + list(args), check=True, capture_output=True, env=env)


def put_file(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


@scenario
def update_a_checkout_and_other_hosts(t):
    """update in a throwaway clone (REX_CREW_TEST_SELF): up to date, --check,
    a refusal, the update with new skills, the reload later and its report,
    --restart-idle with no project, other hosts (porter2, phase 6). git's own
    folders are removed before the files are compared: they hold the times
    git ran."""
    origin, seed, root = t.path("origin.git"), t.path("seed"), t.path("checkout")
    t.env["REX_CREW_TEST_BREW_PREFIXES"] = t.path("no-homebrew")
    t.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
    rex = t.fake_rex()
    git(t, t.base, "init", "-q", "--bare", "-b", "main", origin)
    git(t, t.base, "init", "-q", "-b", "main", seed)

    def push(msg, files):
        for rel, text in files.items():
            put_file(os.path.join(seed, rel), text)
        git(t, seed, "add", "-A")
        git(t, seed, "commit", "-qm", msg)
        git(t, seed, "push", "-q", "file://" + origin, "main")

    push("0.4.4", {"bin/rex-crew": 'VERSION = "0.4.4"\n', "skills/crew-lead/SKILL.md": "one\n",
                   "rex/rex_crew.lua": "-- rex-crew\n"})
    git(t, t.base, "clone", "-q", "file://" + origin, root)
    t.env["REX_CREW_TEST_SELF"] = os.path.join(root, "bin", "rex-crew")
    t.run_cli("update")
    push("0.4.5", {"bin/rex-crew": 'VERSION = "0.4.5"\n', "skills/crew-lead/SKILL.md": "two\n"})
    t.run_cli("update", "--check")
    t.run_cli("update", "--check", "--json")
    put_file(os.path.join(root, "skills", "crew-lead", "SKILL.md"), "mine\n")
    t.run_cli("update")  # refused: uncommitted changes
    git(t, root, "checkout", "--", ".")
    rex.answers["actions"] = {"actions": [{"name": "crew_open", "source": os.path.join(
        root, "rex", "rex_crew.lua") + ":3", "keywords": "rexcrew-lua:0-0@/elsewhere"}]}
    t.run_cli("update", "--restart-idle")
    push("0.4.6", {"skills/crew-lead/SKILL.md": "three\n"})
    t.run_cli("update", "--reload-later", "--json")
    t.run_cli("update", "--reload-report")
    t.run_cli("update", "--reload-now")
    t.run_cli("update", "--reload-report")
    rex.remotes["pro.ts.net"] = {"answers": {"do crew_update": {"seq": [
        {"result": json.dumps({"status": "updated", "reload": {"scheduled": True},
                               "old": "a" * 40, "new": "b" * 40, "files": ["bin/rex-crew"],
                               "commits": ["x one"], "old_version": "1", "new_version": "2",
                               "restarted": [{"project": "p", "name": "dev"}]})},
        {"result": json.dumps({"done": False})},
        {"result": json.dumps({"done": True, "ok": False, "diagnostics": ["bad"]})},
        {"result": json.dumps({"status": "up to date", "old": "c" * 40,
                               "old_version": "2"})}]}}}
    t.run_cli("update", "--host", "pro.ts.net", "--restart-idle")
    t.env["REX_CREW_HOSTS"] = "local pro.ts.net air.ts.net"
    t.run_cli("update", "--all-hosts", "--json")
    t.run_cli("update", "--all-hosts")
    for folder in (origin, os.path.join(seed, ".git"), os.path.join(root, ".git")):
        shutil.rmtree(folder)


@scenario
def update_a_homebrew_install(t):
    """update of a Homebrew keg (a fake prefix, the fake brew): up to date, a
    failed brew update, --check, an upgrade, and brew outdated or upgrade
    failing (porter2, phase 6)."""
    t.fake_command("claude", {"argv": ["plugin", "list", "--json"], "out": "[]\n"})
    t.fake_rex()
    prefix = t.path("homebrew")
    cellar = os.path.join(prefix, "Cellar", "rex-crew")
    for v in ("0.4.4", "0.4.5"):
        put_file(os.path.join(cellar, v, "bin", "rex-crew"), 'VERSION = "%s"\n' % v)
        put_file(os.path.join(cellar, v, "share", "rex-crew", "bin", "rex-crew"),
                 'VERSION = "%s"\n' % v)
        put_file(os.path.join(cellar, v, "share", "rex-crew", "skills", "x", "SKILL.md"), v)
    os.makedirs(os.path.join(prefix, "opt"))
    os.symlink(os.path.join("..", "Cellar", "rex-crew", "0.4.5"),
               os.path.join(prefix, "opt", "rex-crew"))
    t.env["REX_CREW_TEST_SELF"] = os.path.join(cellar, "0.4.4", "bin", "rex-crew")
    newer = json.dumps({"formulae": [{"name": "rex-crew", "installed_versions": ["0.4.4"],
                                      "current_version": "0.4.5"}]})

    def brew(update=None, outdated=None, upgrade=None):
        t._fake_rules["brew"] = [dict({"argv": ["update"]}, **(update or {})),
                                 dict({"argv": ["outdated"]}, **(outdated or {})),
                                 dict({"argv": ["upgrade"]}, **(upgrade or {}))]
        t._write_fake_rules()

    brew(outdated={"out": json.dumps({"formulae": []})})
    t.run_cli("update")
    brew(update={"code": 1, "err": "Error: offline"}, outdated={"out": newer})
    t.run_cli("update", "--check")
    t.run_cli("update", "--check", "--json")
    brew(outdated={"code": 1, "err": "Error: broken"})
    t.run_cli("update")
    brew(outdated={"out": newer}, upgrade={"code": 1, "out": "Warning: locked"})
    t.run_cli("update", "--json")
    brew(outdated={"out": newer})
    t.run_cli("update")
    t.run_cli("update", "--json")


def state_file(t, name, *lines):
    """Write a file under the state's projects folder: each line as it is
    (bytes) or as JSON."""
    path = os.path.join(t.state_home, "projects", name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        for line in lines:
            f.write(line if isinstance(line, bytes)
                    else (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
    return path


@scenario
def brief_notes(t):
    root = t.init_crew()
    t.edit_crew("demo", lambda c: c.update(brief="  From crew.json \u2713\u00a0"))
    t.edit_crew("demo", lambda c: c["crew"][0].update(role="Builds \ud55c\uae00", cwd="pkg/web"))
    notes = os.path.join(os.path.dirname(t.home_crew_path("demo")), "brief.md")
    with open(notes, "wb") as f:
        f.write("\u00a0\nFrom brief.md \u2713\r\nline two\rline three\n\n".encode("utf-8"))
    t.run_cli("brief", cwd=root)
    t.run_cli("brief", "dev", cwd=root)
    t.run_cli("brief", "rev", cwd=root, env={"PATH": "%s:%s" % (
        os.path.dirname(t.stage or harness.DEFAULT_BIN), t.env["PATH"])})  # found on PATH
    t.run_cli("brief", "nobody", cwd=root)
    with open(notes, "wb") as f:
        f.write(b"caf\xe9\n")
    t.run_cli("brief", "dev", cwd=root)  # not UTF-8: left out, with a line on stderr
    t.run_cli("brief", cwd=root)
    os.remove(notes)
    t.edit_crew("demo", lambda c: c.update(brief=["notes", "", " as lines \u2713"]))
    t.run_cli("brief", cwd=root)  # a list of lines
    t.edit_crew("demo", lambda c: c.update(brief={"notes": 5}))
    t.run_cli("brief", cwd=root)  # not a string: left out
    t.run_cli("brief", "dev", cwd=root)
    repo = t.project_dir("repo")
    t.run_cli("init", "--in-repo", "--name", "repo", "--crew", "solo:shell", cwd=repo)
    t.run_cli("brief", cwd=repo)
    t.run_cli("brief", "solo", cwd=repo)


@scenario
def mail_marks(t):
    """Each side reads the marks the other wrote (mixed runs)."""
    root = t.init_crew()
    at = "2026-01-02T03:0%d:00Z"
    state_file(t, "demo.mail.jsonl",
               {"seq": 1, "id": "aaaa1111", "at": at % 1, "from": "dev", "text": "first: done",
                "sent_at": "2026-01-02T02:59:00Z"},
               b'{"seq": 2, "id": "bbbb2222", "from": "de',
               b"\n",
               {"seq": 3, "id": "cccc3333", "at": at % 3, "from": "rev",
                "text": "third\nwith two   lines \u2713 \ud55c\uae00"},
               b'{"seq": 4, "id": "dddd4444", "from": "dev", "text": "not UTF-8 \xff"}\n',
               {"seq": 5, "at": None, "from": 3, "text": ["a", 1, None]},
               {"seq": "6", "id": "ffff6666", "from": "dev", "text": "a seq that is no number"},
               {"seq": 7, "id": "gggg7777", "at": at % 7, "from": "dev", "text": "x" * 150})
    t.run_cli("mail", cwd=root)
    t.run_cli("mail", "--json", cwd=root)
    t.run_cli("mail", "read", "3", cwd=root)
    t.run_cli("mail", "next", "--json", cwd=root)
    t.run_cli("mail", "read", "#3", cwd=root)
    t.run_cli("mail", "all", cwd=root)
    t.run_cli("mail", "next", cwd=root)
    t.run_cli("mail", "read", "gggg7777", "--json", cwd=root)
    t.run_cli("mail", "all", "--json", "-n", "2", cwd=root)
    t.run_cli("mail", "read", "99", cwd=root)
    t.run_cli("mail", "read", cwd=root)
    t.run_cli("mail", "next", cwd=root)  # nothing left
    t.run_cli("mail", "next", "--json", cwd=root)
    t.run_cli("mail", cwd=root)
    t.run_cli("report", "--from", "dev", "one more", cwd=root)
    t.run_cli("mail", cwd=root)
    t.run_cli("mail", "next", cwd=root)
    t.run_cli("report", "--from", "rev", "and another", cwd=root)
    t.run_cli("mail", "next", "--json", cwd=root)
    t.run_cli("mail", "all", "-n", "3", cwd=root)
    t.run_cli("mail", "bogus", cwd=root)  # exit 2


@scenario
def log_of_many_shapes(t):
    root = t.init_crew()
    at = "2026-01-02T03:0%d:00Z"
    state_file(t, "demo.log.jsonl",
               {"at": at % 0, "from": "leader", "to": "dev", "text": "[from leader] a task",
                "status": "delivered", "id": "a1"},
               {"at": at % 1, "from": "dev", "to": "leader", "text": "[from dev] done",
                "status": "mailed", "mail": 1, "mailed_at": at % 1},
               {"at": at % 2, "from": "leader", "to": "rev", "text": "[from leader] review it",
                "status": "pending", "reason": "rev is working"},
               b'{"at": "cut short by a cra',
               b"\n", b"[1, 2]\n", b'"text"\n', b"5\n", b"null\n",
               b'{"at": "x", "from": "dev", "to": "rev", "text": "not UTF-8 \xff"}\n',
               {"at": at % 3, "from": "dev", "to": "rev", "text": "no reason", "status": "pending"},
               {"text": "no other field"},
               {"at": at % 4, "from": "rev", "to": "leader",
                "text": "  long \u2713 \ud55c\uae00:\n\n" + "word   " * 40, "status": "mailed",
                "mail": "7"},
               {"at": None, "from": 3, "to": ["a", "b"], "text": 5, "status": "delivered"},
               {"at": at % 5, "from": "dev", "to": "leader",
                "text": ["a", 1, None, True, 1.5, {"k": "v"}], "status": "failed", "reason": 7},
               {"at": at % 6, "from": "dev", "to": "rev", "text": False, "status": "pending",
                "reason": "it's \"quoted\""})
    t.run_cli("log", cwd=root)
    t.run_cli("log", "-n", "2", cwd=root)
    t.run_cli("log", "-n", "0", cwd=root)
    t.run_cli("log", "--lines=-3", cwd=root)
    t.run_cli("log", "--pending", cwd=root)
    t.run_cli("log", "--json", cwd=root)
    t.run_cli("log", "--pending", "--json", "-n", "1", cwd=root)
    t.run_cli("log", "-n", "x", cwd=root)  # exit 2
    t.run_cli("-p", "demo", "log", "-n", "1")
    t.run_cli("-p", "nope", "log")


@scenario
def projects_and_hosts(t):
    t.run_cli("projects")  # none yet
    t.run_cli("projects", "--json")
    root = t.init_crew()
    t.init_crew("closed", crew=())
    repo = t.project_dir("repo")
    t.run_cli("init", "--in-repo", "--name", "repo", "--crew", "solo:shell", cwd=repo)
    gone = t.project_dir("gone")
    t.run_cli("init", "--in-repo", "--name", "gone", cwd=gone)
    os.remove(os.path.join(gone, ".rex-crew", "crew.json"))
    t.crew_tab()
    t.edit_state("closed", lambda s: s.update(updated_at="2026-01-01T00:00:00Z"))
    t.run_cli("projects", cwd=root)
    t.run_cli("projects", "--json")
    t.run_cli("projects", "--tabs", "--json")
    rows = [{"name": "api", "root": "/srv/api", "config": True, "crew": ["dev", "rev"],
             "kind": "repo", "config_path": "/srv/api/.rex-crew/crew.json",
             "updated_at": "2026-01-01T00:00:00Z"},
            {"name": "ml \u2713", "root": "/srv/ml", "config": False, "crew": [], "kind": "home",
             "config_path": "/home/u/.config/rex-crew/crews/ml/crew.json",
             "updated_at": "2026-02-01T00:00:00Z",
             "tab": {"session_id": "s", "window_id": "w", "blocks": ["b"]}}]
    odd = [{"name": "bare"}, {"name": "typed", "root": 5, "crew": "a,b", "config": 0,
                              "kind": ["x"], "updated_at": 7},
           {"name": ""}, {"name": 5}, {"root": "/r"}, "junk", None]
    t.fake_rex().remotes.update({
        "pro.ts.net": {"answers": {"do crew_projects": {"host_id": "h-pro",
                                                        "projects": json.dumps(rows)}}},
        "odd.ts.net": {"answers": {"do crew_projects": {"host_id": "h-odd", "projects": odd}}},
        "old.ts.net": {"answers": {"do crew_projects": {
            "code": 1, "err": 'Error: no action named "crew_projects". Run "rex actions" to '
                              'list them.'}}},
        "self.ts.net": {"answers": {"do crew_projects": {"host_id": "fake-host",
                                                         "projects": rows}}},
        "alias.ts.net": {"answers": {"do crew_projects": {"projects": rows}}},
        "text.ts.net": {"answers": {"do crew_projects": {"code": 0, "out": "hello"}}},
        "empty.ts.net": {"answers": {"do crew_projects": {"host_id": "h-empty",
                                                          "projects": {}}}}})
    hosts = {"REX_CREW_HOSTS": "pro.ts.net odd.ts.net old.ts.net self.ts.net alias.ts.net "
                               "text.ts.net empty.ts.net gone.ts.net"}
    t.run_cli("projects", "--all-hosts", env=hosts)
    t.run_cli("projects", "--all-hosts", "--json", env=hosts)
    t.run_cli("projects", "--all-hosts", "--tabs", "--json", "--timeout", "1.5", env=hosts)
    t.run_cli("projects", "--host", "pro.ts.net", "--host", "local")
    t.run_cli("projects", "--host", "empty.ts.net")
    t.run_cli("projects", "--host", "gone.ts.net", "--json")
    t.run_cli("projects", "--timeout", "0")  # exit 2
    t.run_cli("projects", "--all-hosts", "--host", "pro.ts.net", env={"REX_CREW_HOSTS": None})


@scenario
def peek_screens(t):
    root = t.init_crew()
    b = t.crew_tab()
    rex = t.fake_rex()
    rex.blocks[b["dev"]]["screen"] = "\n".join("line %d  " % i for i in range(1, 61)) + "\n\n \n"
    rex.blocks[b["rev"]]["screen"] = ("a\x0bb\x0cc\x85d\u2028e\u2029f \u00a0\u3000\n\n"
                                      "  indented \u2713\t\n\u00a0\n\x1f\nend\n\n")
    t.run_cli("peek", "dev", cwd=root)
    t.run_cli("peek", "dev", "-n", "3", cwd=root)
    t.run_cli("peek", "dev", "--lines=0", "--compact", cwd=root)
    t.run_cli("peek", "dev", "-n", "-58", cwd=root)
    t.run_cli("peek", "rev", cwd=root)
    t.run_cli("peek", "rev", "--compact", cwd=root)
    t.run_cli("peek", "leader", cwd=root)
    t.run_cli("peek", "nobody", cwd=root)
    t.run_cli("peek", cwd=root)  # exit 2
    t.edit_state("demo", lambda s: s["crew"]["dev"].update(block_id="block:closed"))
    t.run_cli("peek", "dev", cwd=root)
    t.edit_state("demo", lambda s: s["crew"]["dev"].update(block_id=5))
    t.run_cli("peek", "dev", cwd=root)


@scenario
def config_of_many_shapes(t):
    root = t.init_crew(crew=("dev:claude", "rev:codex", "oc:opencode", "sh:shell"))
    t.edit_crew("demo", lambda c: c.update({
        "defaults": {"effort": "high", "model": {"claude": "opus"}},
        "x-notes": {"\ud55c\uae00": ["\u2713", 1, 2.5, 1e22, 1e-7, True, None, {}, []],
                    "quote": "a \"b\" \\ c\n\td </script> \u007f \u2028"},
        "leader": {"agent": "claude", "model": "sonnet"}}))
    t.edit_crew("demo", lambda c: c["crew"][0].update(effort="max", args=["--model", "haiku"]))
    t.run_cli("config", cwd=root)
    t.run_cli("config", "--path", cwd=root)
    t.run_cli("-p", root, "config", "--path")
    t.run_cli("-p", os.path.dirname(t.home_crew_path("demo")), "config", "--path")
    t.run_cli("-p", "nope", "config")
    t.run_cli("config", "--json", cwd=root)  # exit 2
    # Fields of another type than rex-crew writes: read as not given.
    t.edit_crew("demo", lambda c: c.update(agents={
        "claude": {"start": "claude", "efforts": 5, "effort_flags": {"a": 1}},
        "codex": "codex", "mine": {"start": [5, "mine"], "efforts": ["low", 7]}}))
    t.edit_crew("demo", lambda c: c["crew"][0].update(args="--model haiku"))
    t.edit_crew("demo", lambda c: c["crew"][1].update(args=[5, "--x", None]))
    t.run_cli("config", cwd=root)
    t.edit_crew("demo", lambda c: c.update(agents=["claude"]))
    t.run_cli("config", cwd=root)


@scenario
def init_of_many_kinds(t):
    one = t.project_dir("one")
    named = t.project_dir("My Project! \u2713")
    repo = t.project_dir("repo")
    free = t.project_dir("free")
    t.run_cli("init", cwd=one)
    t.run_cli("init", "--crew", "a:claude", "b:codex", "c", "d:shell", "--leader", "codex",
              "--effort", "high", "--model", "gpt-5", cwd=named)
    t.run_cli("-p", "my-project", "config")
    t.run_cli("init", cwd=one)  # there already
    t.run_cli("init", "--force", "--crew", "solo:opencode", "--effort", "low", cwd=one)
    t.run_cli("init", "--name", "other", cwd=one)  # one directory, one home crew
    t.run_cli("init", "--in-repo", cwd=one)  # a home crew works there
    t.run_cli("init", "--in-repo", "--root", repo, "--crew", "solo:shell", "rev:codex")
    t.run_cli("init", "--root", repo, "--name", "repo-home")  # the repo crew wins
    t.run_cli("init", "--in-repo", "--root", free, "--name", "one")  # the name is taken
    t.run_cli("init", "--root", free, "--name", "Bad Name")
    t.run_cli("init", "--root", free, "--crew", "a:claude", "a:codex")
    t.run_cli("init", "--root", free, "--leader", "mine", "--crew", "x:nosuch")
    t.run_cli("init", "--root", free, "--force", "--effort", "loud")
    t.run_cli("init", "--root", os.path.join(t.work, "missing"))
    t.run_cli("init", "--in-repo", "--root", os.path.join(t.work, "made", "deep"), "--name",
              "made")
    t.run_cli("projects")
    t.run_cli("projects", "--json")


@scenario
def members_and_their_settings(t):
    root = t.init_crew(crew=("dev:claude", "rev:codex", "oc:opencode", "sh:shell"))
    t.edit_crew("demo", lambda c: c.update({"x-keep": {"\ud55c\uae00": [1.5, None, 1e22]}}))
    t.run_cli("add", "qa", "--agent", "codex", "--role", "Tests things \u2713", "--cwd",
              "pkg/web", "--arg=--verbose", "--arg", "x y", "--effort", "low", "--model",
              "gpt-5", cwd=root)
    t.run_cli("add", "dev", "--role", "Implements", "--arg=--effort=low", "--effort", "high",
              cwd=root)
    t.run_cli("add", "dev", "--agent", "opencode", cwd=root)
    t.run_cli("add", "qa", "--effort", "default", "--model", "", cwd=root)
    t.run_cli("add", "Bad Name", cwd=root)
    t.run_cli("add", "new", "--agent", "nosuch", cwd=root)
    t.run_cli("add", "rev", "--effort", "loud", cwd=root)
    t.run_cli("set", "effort", "high", cwd=root)
    t.run_cli("set", "model", "opus", cwd=root)
    t.run_cli("set", "model", "gpt-5", "--agent", "codex", cwd=root)
    t.run_cli("set", "effort", "ultra", cwd=root)
    t.run_cli("set", "effort", "max", "--for", "rev", cwd=root)
    t.run_cli("set", "model", "sonnet", "--for", "leader", cwd=root)
    t.run_cli("set", "model", "x", "--for", "dev", "--agent", "codex", cwd=root)
    t.run_cli("set", "effort", "high", "--agent", "codex", cwd=root)
    t.run_cli("set", "effort", "default", "--for", "rev", cwd=root)
    t.run_cli("set", "model", "default", cwd=root)
    t.run_cli("set", "effort", "", cwd=root)
    t.run_cli("set", "colour", "red", cwd=root)  # exit 2
    t.run_cli("remove", "oc", cwd=root)
    t.run_cli("remove", "oc", cwd=root)
    t.run_cli("remove", "leader", cwd=root)
    t.run_cli("-p", "demo", "remove", "sh", "--close")  # no pane to close
    t.run_cli("config", cwd=root)


@scenario
def remove_and_close(t):
    root = t.init_crew(crew=("dev:claude", "rev:codex", "qa:codex"))
    b = t.crew_tab()
    t.run_cli("remove", "qa", cwd=root)  # its pane stays
    t.run_cli("remove", "rev", "--close", cwd=root)
    rex = t.fake_rex()
    del rex.blocks[b["dev"]]
    rex.save()
    t.run_cli("remove", "dev", "--close", cwd=root)  # removed, and the pane is gone already
    t.run_cli("config", cwd=root)


@scenario
def down_and_what_stays(t):
    root = t.init_crew(crew=("dev:claude", "rev:codex", "qa:codex", "sh:shell"))
    b = t.crew_tab()
    rex = t.fake_rex()
    rex.blocks[b["dev"]]["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S1"]}]
    rex.blocks[b["rev"]]["fails"] = ["close"]
    del rex.blocks[b["qa"]]
    rex.save()
    t.run_cli("down", "ghost", "leader", "sh", "sh", cwd=root)
    t.run_cli("down", cwd=root)          # dev closes, rev won't, qa is gone already
    rex = t.fake_rex()
    rex.blocks[b["rev"]]["fails"] = []
    rex.save()
    t.run_cli("down", cwd=root)
    t.run_cli("down", cwd=root)          # nothing left to close
    t.run_cli("status", cwd=root)
    t.run_cli("down", "--nope", cwd=root)


@scenario
def restart_of_every_kind(t):
    root = t.init_crew(crew=("dev:claude", "rev:codex", "oc:opencode", "sh:shell", "my:claude"))

    def change(cfg):
        cfg["agents"] = {"mine": {
            "start": ["mine", "{project}/{name}", "{root}", "{cwd}", "{session}|", "{{x}}",
                      "{nope}", "{}"],
            "resume": ["mine", "-r", "{session}"], "resume_last": ["mine", "--last"],
            "statusline": ["--line", "{name}"], "prompt": "--ask", "rename": "/name {name}",
            "effort_args": ["-e{effort}"], "efforts": ["low", "max"]}}
        cfg["crew"][0].update(effort="high", model="opus", args=["--verbose", "it's"])
        cfg["crew"][1].update(effort="low", args=["-c", "model_reasoning_effort=high"])
        cfg["crew"][4].update(agent="mine", effort="high", model="m1", cwd="sub")
    t.edit_crew("demo", change)
    b = t.crew_tab()
    rex = t.fake_rex()
    rex.blocks[b["dev"]]["resume"] = [{"chosen": True, "command": ["claude", "--resume", "S1"]}]
    rex.save()
    for args in (["dev"], ["dev", "--fresh"], ["leader"], ["rev"], ["rev", "--fresh"],
                 ["rev", "--fresh"], ["oc"], ["oc", "--fresh"], ["oc"], ["sh"], ["my"],
                 ["my", "--fresh"], ["my"], ["nobody"], []):
        t.run_cli("restart", *args, cwd=root)
    t.run_cli("log", "--json", cwd=root)
    rex = t.fake_rex()
    rex.blocks[b["dev"]]["status"] = [{"state": "working", "msg": "Editing  a file"}]
    rex.save()
    t.run_cli("restart", "dev", cwd=root)
    t.run_cli("restart", "dev", "--force", cwd=root)
    rex = t.fake_rex()
    del rex.blocks[b["rev"]]
    rex.save()
    t.run_cli("restart", "rev", cwd=root)
    t.run_cli("status", "--json", cwd=root)


@scenario
def values_that_arent_utf8(t):
    root = t.init_crew()
    other = t.project_dir("other")
    bad = b"a\xffb".decode("utf-8", "surrogateescape")
    t.run_cli("add", "new", "--role", bad, cwd=root)
    t.run_cli("add", "dev", "--arg", "fine", "--arg", bad, cwd=root)
    t.run_cli("add", "dev", "--model", bad, "--cwd", bad, cwd=root)
    t.run_cli("add", bad, cwd=root)
    t.run_cli("add", "new", "--agent", bad, cwd=root)
    t.run_cli("set", "model", bad, cwd=root)
    t.run_cli("set", "effort", bad, "--for", "dev", cwd=root)
    t.run_cli("set", "model", "x", "--for", bad, cwd=root)
    t.run_cli("remove", bad, cwd=root)
    t.run_cli("init", "--root", other, "--leader", bad)
    t.run_cli("init", "--root", other, "--crew", "a:" + bad)
    t.run_cli("init", "--root", other, "--name", bad)
    t.run_cli("init", "--root", os.path.join(other, bad))
    t.run_cli("brief", bad, cwd=root)
    t.run_cli("peek", bad, cwd=root)
    t.run_cli("mail", "read", bad, cwd=root)
    t.run_cli("-p", bad, "config")
    t.run_cli("log", "-n", bad, cwd=root)  # exit 2
    t.run_cli("config", cwd=root)


@scenario
def errors(t):
    t.run_cli("status")  # no project here
    t.run_cli("-p", "nope", "status")
    t.run_cli("nosuchcommand")
    t.run_cli("send")
    t.run_cli("set", "effort")
    t.run_cli("version")


SCENARIO_NAMES = [f.__name__ for f in SCENARIOS]


# ---------------------------------------------------------------------------
# Contention


def contention(a, b, n, folder):
    """n processes of each side file a report at once. Problems, as lines."""
    case = ParityCase("run")
    case.sides, case.folder = (a,), folder
    case.run = lambda: None
    problems = []
    saved = os.environ.get("REX_CREW_TEST_BIN")
    try:
        case.setUp()
        root = case.init_crew()
        procs = []
        for i in range(n):
            for side in (a, b):
                case.use(side)
                env = dict(case.env)
                procs.append(subprocess.Popen(
                    case.argv(["report", "--from", "dev", "%s %d" % (side.name, i)]),
                    cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        for p in procs:
            out, err = p.communicate(timeout=120)
            if p.returncode != 0:
                problems.append("a report failed (%d): %s" % (p.returncode, err.decode()[:200]))
        path = os.path.join(case.state_home, "projects", "demo.mail.jsonl")
        with open(path, "rb") as f:
            data = f.read()
        if not data.endswith(b"\n"):
            problems.append("the mailbox doesn't end in a newline")
        msgs = []
        for line in data.split(b"\n"):
            if not line:
                continue
            try:
                msgs.append(json.loads(line.decode("utf-8")))
            except ValueError:
                problems.append("a torn line: %r" % line[:80])
        seqs = [m.get("seq") for m in msgs]
        if seqs != list(range(1, 2 * n + 1)):
            problems.append("numbers aren't 1..%d in order: %r" % (2 * n, seqs))
        texts = sorted(m.get("text") for m in msgs)
        want = sorted("%s %d" % (s.name, i) for i in range(n) for s in (a, b))
        if texts != want:
            problems.append("messages lost or doubled: %r" % texts)
        log = []
        with open(os.path.join(case.state_home, "projects", "demo.log.jsonl"), "rb") as f:
            for line in f.read().split(b"\n"):
                try:
                    log += [json.loads(line.decode("utf-8"))] if line else []
                except ValueError:
                    problems.append("a torn log line: %r" % line[:80])
        if sorted(e.get("mail") or 0 for e in log) != list(range(1, 2 * n + 1)) or \
                {e.get("status") for e in log} != {"mailed"}:
            problems.append("the log doesn't hold each report once: %r"
                            % [(e.get("status"), e.get("mail")) for e in log])
        if not problems:
            problems += readers(case, (a, b), n, root)
        if not problems:
            problems += senders(case, (a, b), n, root)
    finally:
        case.doCleanups()
        shutil.rmtree(folder, True)
        if saved is None:
            os.environ.pop("REX_CREW_TEST_BIN", None)
        else:
            os.environ["REX_CREW_TEST_BIN"] = saved
    return problems


def readers(case, sides, n, root):
    """n processes of each side take the leader's next message at once, from a
    mailbox of 2n: each message is taken once, and the marks count them all
    (the mailbox lock is one lock for both sides). Problems, as lines."""
    problems, procs = [], []
    for i in range(n):
        for side in sides:
            case.use(side)
            procs.append(subprocess.Popen(case.argv(["mail", "next", "--json"]), cwd=root,
                                          env=dict(case.env), stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE))
    taken = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        if p.returncode != 0:
            problems.append("a `mail next` failed (%d): %s" % (p.returncode, err.decode()[:200]))
            continue
        taken.append((json.loads(out).get("message") or {}).get("seq"))
    taken.sort(key=lambda seq: seq or 0)   # None: "no unread mail"
    if taken != list(range(1, 2 * n + 1)):
        problems.append("messages read twice or not at all: %r" % taken)
    with open(os.path.join(case.state_home, "projects", "demo.mail.json")) as f:
        marks = json.load(f)
    read = {k: marks.get(k) for k in ("upto", "extra", "reads")}
    if read != {"upto": 2 * n, "extra": [], "reads": 2 * n}:
        problems.append("the marks after %d reads: %r" % (2 * n, read))
    return problems


def senders(case, sides, n, root):
    """n processes of each side send a member a message at once, through the
    fake Rex, with one already pending for it: each is pasted once, the
    pending one first, and the log holds them all (the project's lock is one
    lock for both sides). Problems, as lines."""
    problems, procs = [], []
    case.virtual_clock()
    b = case.crew_tab()
    rex = case.fake_rex()
    rex.blocks[b["dev"]]["status"] = [{"state": "blocked", "msg": "?"}]
    case.use(sides[0])
    case.run_cli("send", "--from", "leader", "dev", "the first", cwd=root)
    rex.blocks[b["dev"]]["status"] = [{"state": "idle"}]
    rex.save()
    for i in range(n):
        for side in sides:
            case.use(side)
            procs.append(subprocess.Popen(
                case.argv(["send", "--from", "leader", "dev", "%s %d" % (side.name, i)]),
                cwd=root, env=dict(case.env), stdout=subprocess.PIPE, stderr=subprocess.PIPE))
    for p in procs:
        out, err = p.communicate(timeout=120)
        if p.returncode != 0 or out != b"delivered to dev\n":
            problems.append("a send failed (%d): %r %s" % (p.returncode, out,
                                                           err.decode()[:200]))
    rex.load()
    first = lambda text: text.split("\n")[0].replace("[from leader] ", "")
    pasted = [first(text) for text in rex.blocks[b["dev"]]["pastes"]]
    want = sorted("%s %d" % (s.name, i) for i in range(n) for s in sides)
    if pasted[:1] != ["the first"] or sorted(pasted[1:]) != want:
        problems.append("pasted, in order: %r" % pasted)
    if rex.blocks[b["dev"]]["keys"] != ["enter"] * (2 * n + 1):
        problems.append("keys: %r" % rex.blocks[b["dev"]]["keys"])
    sent = []
    with open(os.path.join(case.state_home, "projects", "demo.log.jsonl"), "rb") as f:
        for line in f.read().split(b"\n"):
            try:
                e = json.loads(line.decode("utf-8")) if line else {}
            except ValueError:
                problems.append("a torn log line: %r" % line[:80])
                continue
            if e.get("to") == "dev":
                sent.append((first(e.get("text") or ""), e.get("status")))
    if sent[:1] != [("the first", "delivered")] or \
            sorted(sent[1:]) != [(text, "delivered") for text in want]:
        problems.append("the log's messages to dev: %r" % sent)
    return problems


# ---------------------------------------------------------------------------


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--a", default=os.environ.get("REX_CREW_PARITY_A"),
                    help="side A: BUILD or PYTHON:BUILD (default: --a-ref's build)")
    ap.add_argument("--a-ref", metavar="REF",
                    help="side A: a build of this git ref (default: the newest v* tag "
                    "before HEAD)")
    ap.add_argument("--b", default=os.environ.get("REX_CREW_PARITY_B", DEFAULT_B),
                    help="side B (default: %(default)s)")
    ap.add_argument("-k", action="append", default=[],
                    help="only scenarios whose name contains this (repeatable)")
    ap.add_argument("--no-mixed", action="store_true", help="skip the mixed runs")
    ap.add_argument("--contention", type=int, default=8, metavar="N",
                    help="processes of each side filing mail at once (0: skip)")
    ap.add_argument("--list", action="store_true", help="list the scenarios")
    args = ap.parse_args(argv)
    if args.list:
        print("\n".join(SCENARIO_NAMES))
        return 0
    if args.a and args.a_ref:
        ap.error("--a and --a-ref name the same side: give one")
    chosen = [f for f in SCENARIOS if not args.k or any(k in f.__name__ for k in args.k)]
    if not chosen:
        print("parity: no scenario matches %s" % " ".join(args.k), file=sys.stderr)
        return 1
    with machine_lock("parity.py " + " ".join(argv if argv is not None else sys.argv[1:]),
                      targeted=bool(args.k)):
        return run_parity(args, chosen)


def run_parity(args, chosen):
    if not args.a:
        ref = args.a_ref or last_release()
        args.a = build_ref(ref)
        print("A is %s" % ref)
    a, b = Side(args.a, "A"), Side(args.b, "B")
    folder = os.path.join(os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-parity-")), "t")
    stage = os.path.join(os.path.dirname(folder), "build", "bin", "rex-crew")
    failed = 0
    print("A: %s\nB: %s" % (a.spec, b.spec))
    try:
        for fn in chosen:
            ref = run(fn, (a,), folder, stage)
            runs = [("B", (b,))]
            if not args.no_mixed and getattr(fn, "mixed", True):
                runs += [("A,B", (a, b)), ("B,A", (b, a))]
            problems = []
            if ref["error"]:
                problems.append("A: %s" % ref["error"])
            for label, sides in runs:
                got = run(fn, sides, folder, stage)
                problems += ["[%s] %s" % (label, p) for p in compare(ref, got)]
            steps = "%d steps" % len(ref["steps"])
            if problems:
                failed += 1
                print("DIFF %s (%s)" % (fn.__name__, steps))
                for p in problems:
                    print("  " + p.replace("\n", "\n    "))
            else:
                print("ok   %s (%s, %d runs)" % (fn.__name__, steps, 1 + len(runs)))
        if args.contention:
            problems = contention(a, b, args.contention, folder)
            if problems:
                failed += 1
                print("DIFF contention (%d of each side)" % args.contention)
                for p in problems:
                    print("  " + p)
            else:
                print("ok   contention (%d of each side filing mail at once, reading it, then sending to one member)"
                      % args.contention)
    finally:
        shutil.rmtree(os.path.dirname(folder), True)
    print("parity: %s" % ("%d differ" % failed if failed else "everything matched"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
