"""Black-box CLI tests for rex-crew: run a build of it as a separate process,
in throwaway homes, and look only at what it prints, the files it leaves and
the commands it calls.

The build under test is REX_CREW_TEST_BIN (default: this checkout's
bin/rex-crew). The same tests are meant to run against the Python script and,
later, the native binary.

Isolation, by construction: a child's environment is built from nothing, not
copied from this process, so no REX_* variable, real HOME, ~/.claude or
~/.config reaches it. `rex` is a guard that records the call and fails, until a
test sets up the fake Rex (fake_rex(), crew_tab()). `ps` is always a fake that
knows only the fake world's pids.

Run: `python3 -m unittest discover -s tests` (everything), or from tests/,
`python3 -m unittest cli.test_config_commands`.

Writing a test:
    from cli.harness import CliCase, both_paths

    @both_paths    # also through `python3 FILE`: only for a few representative classes
    class ThingTest(CliCase):
        def test_it(self):
            root = self.init_crew()                  # home crew "demo": dev, rev
            r = self.ok("config", "--path", cwd=root)  # exit 0, else fails with output
            self.assertEqual(r.out, self.home_crew_path("demo") + "\n")
            self.fails("remove", "nobody", cwd=root)   # exit 1 (code=2 for usage)
            self.assertEqual(self.rex_calls(), [])     # it never called rex

With Rex: `blocks = self.crew_tab()` gives a fake Rex tab with the crew running
(see fakerex.py for the world it answers from); `self.fake_rex()` is that world.
Files: snapshot()/changes()/assertUnchanged(), edit_crew(), edit_state().
Background work (a relay, a refresh) is recorded, never started: detached()
lists it, run_detached(entry) runs one on demand; start_cli() runs the build
in the background when a test needs a live relay. claude, brew and
xcode-select are fakes too: fake_command(name, {"argv": [...], "out": ...}).

Assert on stdout/stderr text, exit codes, files (crew_json, state, registry,
files) and rex_calls()/ps_calls(); never import bin/rex-crew here.
"""

import atexit
import functools
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from cli import fakerex, known_differences, native

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_BIN = os.path.join(ROOT, "bin", "rex-crew")

GUARD_EXIT = 97  # the guard rex's exit status

# The exhaustive sweeps (every command per malformed file, every width per help
# text) run only with REX_CREW_TEST_SLOW=1 (`run.py --slow`, the daily run on
# main); a plain run checks one representative case of each.
SLOW = os.environ.get("REX_CREW_TEST_SLOW") == "1"

_SESSION = None


def session_dir():
    """Shared by every test of this run: the guard rex, a python3 for the
    command path, and the caches (Python's own and rex-crew's code cache),
    which only make runs faster."""
    global _SESSION
    if _SESSION is None:
        _SESSION = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-cli-"))
        atexit.register(shutil.rmtree, _SESSION, True)
        bindir = os.path.join(_SESSION, "bin")
        os.makedirs(bindir)
        os.makedirs(os.path.join(_SESSION, "caches"))
        # The command path's sh prelude runs `python3`: this Python.
        os.symlink(sys.executable, os.path.join(bindir, "python3"))
        # Guards: rex and ssh log the call and fail. A #!/bin/sh shebang that
        # execs this Python, so paths with spaces work.
        for name, what in (("rex", "Rex"), ("ssh", "ssh")):
            script = os.path.join(_SESSION, "guard_%s.py" % name)
            with open(script, "w") as f:
                f.write(GUARD_PY % {"name": name, "what": what, "exit": GUARD_EXIT})
            wrapper = os.path.join(bindir, name)
            with open(wrapper, "w") as f:
                f.write("#!/bin/sh\nexec %s %s \"$@\"\n"
                        % (shlex.quote(sys.executable), shlex.quote(script)))
            os.chmod(wrapper, 0o755)
        # Fakes: ps on PATH for every test (it answers only for the fake
        # world's pids, so no test ever reads a real process), and a rex
        # that answers from a world file, used once a test calls fake_rex().
        # claude, brew, xcode-select: scripted fakes (fake_command()), so a
        # real one on /usr/bin or anywhere else never runs.
        script = os.path.join(_SESSION, "fake_cmd.py")
        with open(script, "w") as f:
            f.write(fakerex.FAKE_CMD)
        for name in fakerex.FAKE_COMMANDS:
            wrapper = os.path.join(bindir, name)
            with open(wrapper, "w") as f:
                f.write("#!/bin/sh\nexec %s %s %s \"$@\"\n" % (
                    shlex.quote(sys.executable), shlex.quote(script), shlex.quote(name)))
            os.chmod(wrapper, 0o755)
        for name, body in (("rex-fake", fakerex.FAKE_REX), ("ps", fakerex.FAKE_PS)):
            script = os.path.join(_SESSION, name.replace("-", "_") + ".py")
            with open(script, "w") as f:
                f.write(body)
            wrapper = os.path.join(bindir, name)
            with open(wrapper, "w") as f:
                f.write("#!/bin/sh\nexec %s %s \"$@\"\n"
                        % (shlex.quote(sys.executable), shlex.quote(script)))
            os.chmod(wrapper, 0o755)
    return _SESSION


GUARD_PY = '''import json, os, sys
log = os.environ.get("REX_CREW_TEST_REX_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": sys.argv[1:], "guard": True, "cmd": "%(name)s"}) + "\\n")
sys.stderr.write("fake %(name)s: no %(what)s is set up for this test\\n")
sys.exit(%(exit)d)
'''


_NATIVE_TARGET = None


def source_build():
    """The build as given (REX_CREW_TEST_BIN, else this checkout's), never
    staged: for tests about the stub itself (its prelude, its PORTED list)."""
    return os.path.abspath(os.environ.get("REX_CREW_TEST_BIN") or DEFAULT_BIN)


def target():
    """The build under test: REX_CREW_TEST_BIN, else this checkout's. With
    REX_CREW_TEST_NATIVE ("version statusline"), a staged copy of it whose
    REX_CREW_PORTED names those commands, beside the native binary
    (cli/native.py): they run natively, the rest in Python."""
    global _NATIVE_TARGET
    build = source_build()
    ported = os.environ.get("REX_CREW_TEST_NATIVE")
    if not ported:
        checked_native(build)
        return build
    if _NATIVE_TARGET is None:
        _NATIVE_TARGET = native.stage(build, ported.split(),
                                      os.path.join(session_dir(), "native-build"))
    return _NATIVE_TARGET


_PORTED = {}
_CHECKED = set()


def checked_native(build):
    """A checkout whose REX_CREW_PORTED names commands runs them with its
    libexec/rex-crew-native: the tests would quietly run the Python without
    it, and old code with an old one. So it must be there and newer than the
    files it is built from (cli/native.py stale())."""
    if build in _CHECKED or os.path.realpath(build) != os.path.realpath(DEFAULT_BIN):
        return
    _CHECKED.add(build)
    if ported_commands(build):
        why = native.stale(os.path.join(ROOT, "libexec", "rex-crew-native"))
        if why:
            raise SystemExit("rex-crew tests: %s: run rust/install-native" % why)


def ported_commands(build):
    """The commands build runs natively: every one for a native binary, else
    its stub's REX_CREW_PORTED list (staged by REX_CREW_TEST_NATIVE)."""
    if build not in _PORTED:
        if not python_runnable(build):
            _PORTED[build] = None  # all of them
        else:
            with open(build, encoding="utf-8", errors="replace") as f:
                _PORTED[build] = set(native.ported_line(f.read()) or ())
    return _PORTED[build]


def python_runnable(path):
    """True when `python3 PATH` runs it (the script, or the stub's Python side)."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and b"python" in head


def usage_error_key(err):
    """What must match in an argparse usage error (exit 2) across Pythons and
    builds: the usage lines and the error's first five words. argparse words
    the rest differently from one Python to the next (3.9 quotes the choices
    and lists optional nargs="*" arguments as required; 3.12 doesn't). So
    for a missing argument the key is "the following arguments are required:"
    and doesn't say which one: that is exactly where they differ."""
    lines = err.rstrip("\n").split("\n")
    usage, last = lines[:-1], lines[-1]
    prog, sep, message = last.partition(": error: ")
    return {"usage": "\n".join(usage), "error": "%s%s%s" % (prog, sep, " ".join(message.split()[:5]))}


class Snapshot(dict):
    """{path: text} of a snapshot(), with the roots it covers."""
    roots = ()


class Result(object):
    def __init__(self, argv, code, out, err):
        self.argv, self.code, self.out, self.err = argv, code, out, err

    def json(self):
        return json.loads(self.out)

    def lines(self):
        return self.out.splitlines()

    def __repr__(self):
        return "Result(%r, code=%r)\n--- stdout\n%s--- stderr\n%s" % (
            self.argv, self.code, self.out, self.err)


class CliCase(unittest.TestCase):
    """A test with its own homes. `self.run_cli(...)` runs the build under test.

    mode is "command" (run the file itself, as Claude Code, Rex and the agents
    do) or "python" (`python3 FILE`, as relays, old Lua and the smoke test do);
    see both_paths()."""

    mode = "command"
    interpreter = None  # the Python for mode "python" (default: this one)

    def make_base(self):
        """The test's folder (removed when it ends). tests/parity.py gives
        both builds the same one, in turn."""
        return os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-test-"))

    def setUp(self):
        if type(self) in SKIPPED_TWINS:
            self.skipTest(SKIPPED_TWINS[type(self)])
        self.base = self.make_base()
        self.addCleanup(shutil.rmtree, self.base, True)
        for d in ("home", "state", "config", "claude", "codex", "xdg-config", "work"):
            os.makedirs(os.path.join(self.base, d))
        lib = os.path.join(self.base, "home", "Library")
        os.makedirs(lib)
        os.symlink(os.path.join(session_dir(), "caches"), os.path.join(lib, "Caches"))
        self.home = self.path("home")
        self.state_home = self.path("state")
        self.config_home = self.path("config")
        self.work = self.path("work")
        self.rex_log = self.path("rex-calls.jsonl")
        self._fake = None
        self._background = []
        self.env = self.base_env()
        self._fake_rules = {k: list(v) for k, v in fakerex.DEFAULT_RULES.items()}
        self._write_fake_rules()
        if self.mode == "python" and not python_runnable(self.build()):
            self.skipTest("%s isn't run by python3" % self.build())

    def base_env(self):
        env = {
            "PATH": os.pathsep.join([os.path.join(session_dir(), "bin"), "/usr/bin", "/bin"]),
            "HOME": self.home,
            "LANG": "en_US.UTF-8",
            "TZ": "UTC",  # local dates (e.g. Codex session folders) match UTC ones
            "TMPDIR": tempfile.gettempdir(),
            "REX_CREW_HOME": self.state_home,
            "REX_CREW_CONFIG_HOME": self.config_home,
            "REX_CREW_HOSTS": "",
            # Nothing outlives a test: a relay, background refresh or deferred
            # reload is recorded there instead of started (see detached()).
            "REX_CREW_TEST_NO_DETACH": self.path("detached.jsonl"),
            # No Homebrew prefix is looked in unless a test makes one.
            "REX_CREW_TEST_BREW_PREFIXES": "",
            "REX_BIN": os.path.join(session_dir(), "bin", "rex"),
            "REX_CREW_TEST_REX_LOG": self.rex_log,
            "REX_CREW_TEST_FAKES": self.path("fakes.json"),
            "CLAUDE_CONFIG_DIR": self.path("claude"),
            "CODEX_HOME": self.path("codex"),
            "XDG_CONFIG_HOME": self.path("xdg-config"),
            "XDG_CACHE_HOME": os.path.join(session_dir(), "caches"),
            # git sees no system or user config, never climbs out of the test
            # folder, and reaches no remote but file:// ones.
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CEILING_DIRECTORIES": self.base,
            "GIT_SSH_COMMAND": os.path.join(session_dir(), "bin", "ssh"),
            "GIT_TERMINAL_PROMPT": "0",
        }
        return env

    # -- paths and files -----------------------------------------------------

    def path(self, *parts):
        return os.path.join(self.base, *parts)

    def project_dir(self, name="proj"):
        d = os.path.join(self.work, name)
        os.makedirs(d, exist_ok=True)
        return d

    def read_json(self, *parts):
        with open(os.path.join(*parts)) as f:
            return json.load(f)

    def write_json(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")

    def home_crew_path(self, name):
        return os.path.join(self.config_home, "crews", name, "crew.json")

    def crew_json(self, name):
        return self.read_json(self.home_crew_path(name))

    def state(self, name):
        path = os.path.join(self.state_home, "projects", name + ".json")
        return self.read_json(path) if os.path.exists(path) else None

    def registry(self):
        path = os.path.join(self.state_home, "projects.json")
        return self.read_json(path) if os.path.exists(path) else {}

    def files(self, root):
        """Every file under root, as sorted paths relative to it."""
        found = []
        for d, _, names in os.walk(root):
            for n in names:
                found.append(os.path.relpath(os.path.join(d, n), root))
        return sorted(found)

    def calls(self, cmd):
        """Calls to the guard (or, later, fake) command cmd, oldest first."""
        if not os.path.exists(self.rex_log):
            return []
        found = []
        with open(self.rex_log) as f:
            for line in f:
                if line.strip():
                    call = json.loads(line)
                    if call.pop("cmd", "rex") == cmd:
                        found.append(call)
        return found

    def rex_calls(self):
        return self.calls("rex")

    def ps_calls(self):
        return self.calls("ps")

    def fake_command(self, name, *rules):
        """Rules for the fake `name` (claude, brew, xcode-select), tried before
        the ones it has: {"argv": prefix, "code": 0, "out": "", "err": ""}."""
        if name not in fakerex.FAKE_COMMANDS:
            raise ValueError("no fake %s; add it to fakerex.FAKE_COMMANDS" % name)
        self._fake_rules[name] = list(rules) + self._fake_rules.get(name, [])
        self._write_fake_rules()

    def _write_fake_rules(self):
        with open(self.env["REX_CREW_TEST_FAKES"], "w") as f:
            json.dump(self._fake_rules, f)

    def run_detached(self, entry, *extra, **kw):
        """Run what a detached() entry would have started (a relay needs
        "--once" in extra, or it never ends)."""
        argv = list(entry["argv"]) + list(extra)
        return self.run_cli(*argv, cwd=entry.get("cwd") or self.work, **kw)

    def detached_pythons(self):
        """The REX_CREW_PYTHON each background start was given, oldest first."""
        path = self.env.get("REX_CREW_TEST_NO_DETACH")
        if not path or not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line).get("python") for line in f if line.strip()]

    def detached(self):
        """What the runs would have started in the background, oldest first:
        [{"argv": [...], "cwd": ...}], with argv cut after the build itself,
        which each starts as a command (rust-port.md 6.1), so ["-p", "demo",
        "relay"]."""
        path = self.env.get("REX_CREW_TEST_NO_DETACH")
        if not path or not os.path.exists(path):
            return []
        with open(path) as f:
            found = [json.loads(line) for line in f if line.strip()]
        me = os.path.realpath(self.build())
        for d in found:
            # REX_CREW_PYTHON handed to the start (self_env): an interpreter
            # that exists. Tests that care read it from detached_pythons().
            python = d.pop("python", None)
            if not (python and os.path.isabs(python) and os.access(python, os.X_OK)):
                self.fail("a detached run isn't given a usable REX_CREW_PYTHON: %r" % (d,))
            # Run as a command (self_command), so its prelude dispatches:
            # never `python3 FILE` while the build is executable.
            if not d["argv"] or os.path.realpath(d["argv"][0]) != me:
                self.fail("a detached run doesn't start the build under test (%s) as a "
                          "command: %r" % (me, d["argv"]))
            d["argv"] = d["argv"][1:]
        return found

    # -- the fake Rex --------------------------------------------------------

    def fake_rex(self):
        """From now on rex is the fake (see fakerex.py); its world is saved
        before every run. Returns the world to build on."""
        if self._fake is None:
            self._fake = fakerex.FakeRex(self.path("rex-world.json"))
            self.env["REX_BIN"] = os.path.join(session_dir(), "bin", "rex-fake")
            self.env["REX_CREW_TEST_REX_WORLD"] = self._fake.path
            self._fake.save()
        return self._fake

    def crew_tab(self, name="demo", **kw):
        """A fake Rex tab with name's leader and crew running; {name: block id}."""
        return fakerex.crew_tab(self, self.fake_rex(), name, **kw)

    # -- editing and comparing files -------------------------------------------

    def state_path(self, name):
        return os.path.join(self.state_home, "projects", name + ".json")

    def write_state(self, name, data):
        self.write_json(self.state_path(name), data)

    def edit_json(self, path, change):
        """Read path, let change(data) edit it in place (or return a new
        value), write it back. Returns the result."""
        data = self.read_json(path)
        new = change(data)
        data = data if new is None else new
        self.write_json(path, data)
        return data

    def edit_crew(self, name, change):
        return self.edit_json(self.registry()[name]["config"], change)

    def edit_state(self, name, change):
        if not os.path.exists(self.state_path(name)):
            self.write_state(name, {"crew": {}})
        return self.edit_json(self.state_path(name), change)

    SNAPSHOT_SKIP = (".lock",)

    def snapshot(self, *roots):
        """Every file under roots (default: the state and config homes and
        the work folder) as {path: text}; lock files left out. It remembers
        its roots, so changes(before) looks at the same ones."""
        roots = roots or (self.state_home, self.config_home, self.work)
        found = Snapshot()
        found.roots = roots
        for root in roots:
            for d, _, names in os.walk(root):
                for n in names:
                    path = os.path.join(d, n)
                    if n.endswith(self.SNAPSHOT_SKIP):
                        continue
                    with open(path, "rb") as f:
                        data = f.read()
                    try:
                        found[path] = data.decode("utf-8")
                    except UnicodeDecodeError:
                        found[path] = data
        return found

    def changes(self, before, after=None):
        """{"added": [...], "removed": [...], "changed": [...]}: paths relative
        to the test folder, sorted, between two snapshots (after: now)."""
        if after is None:
            after = self.snapshot(*getattr(before, "roots", ()))
        rel = lambda paths: sorted(os.path.relpath(p, self.base) for p in paths)
        return {"added": rel(set(after) - set(before)),
                "removed": rel(set(before) - set(after)),
                "changed": rel(p for p in set(before) & set(after) if before[p] != after[p])}

    def assertUnchanged(self, before, after=None):
        self.assertEqual(self.changes(before, after),
                         {"added": [], "removed": [], "changed": []})

    def ssh_calls(self):
        return self.calls("ssh")

    # -- running -------------------------------------------------------------

    def build(self):
        """The build this test runs (target())."""
        return target()

    def argv(self, args):
        if self.mode == "python":
            # -X utf8, as the stub's launcher runs it (a direct run without it
            # re-executes itself so: test_utf8_mode covers that).
            return [self.interpreter or sys.executable, "-X", "utf8", self.build()] + list(args)
        return [self.build()] + list(args)

    def run_cli(self, *args, stdin="", cwd=None, env=None, timeout=60):
        if self._fake is not None:
            self._fake.save()
        full_env = dict(self.env)
        full_env.update(env or {})
        full_env = {k: v for k, v in full_env.items() if v is not None}
        raw = isinstance(stdin, bytes)  # bytes in: what isn't UTF-8 goes as it is
        try:
            p = subprocess.run(self.argv(args), input=stdin, capture_output=True, text=not raw,
                               cwd=cwd or self.work, env=full_env, timeout=timeout)
        finally:
            if self._fake is not None:
                self._fake.load()
        if raw:
            return Result(list(args), p.returncode, p.stdout.decode(), p.stderr.decode())
        return Result(list(args), p.returncode, p.stdout, p.stderr)

    def start_cli(self, *args, cwd=None, env=None):
        """Run the build in the background (a relay, say); it is stopped when
        the test ends. Its output goes to files: background_output(p)."""
        full_env = dict(self.env)
        full_env.update(env or {})
        full_env = {k: v for k, v in full_env.items() if v is not None}
        if self._fake is not None:
            self._fake.save()
        n = len(self._background)
        out = open(self.path("background-%d.out" % n), "w")
        p = subprocess.Popen(self.argv(args), stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT, cwd=cwd or self.work, env=full_env)
        p.output_path = out.name
        self._background.append(p)
        self.addCleanup(self._stop, p, out)
        return p

    def _stop(self, p, out):
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        out.close()

    def background_output(self, p):
        with open(p.output_path) as f:
            return f.read()

    def wait_until(self, check, timeout=30, what="the condition"):
        """Poll check() (real time) until it returns something true; that
        value. The fake world is reloaded before each check."""
        if self._fake is not None:
            self._fake.save()  # edits made since the last run reach the world first
        deadline = time.monotonic() + timeout
        while True:
            if self._fake is not None:
                self._fake.load()
            value = check()
            if value:
                return value
            if time.monotonic() > deadline:
                self.fail("timed out waiting for %s" % what)
            time.sleep(0.05)

    def ok(self, *args, **kw):
        r = self.run_cli(*args, **kw)
        self.assertEqual(r.code, 0, r)
        return r

    def fails(self, *args, code=1, **kw):
        r = self.run_cli(*args, **kw)
        self.assertEqual(r.code, code, r)
        return r

    # -- determinism hooks (bin/rex-crew reads them only when set) -------------

    def virtual_clock(self, wall=1767323045.0, mono=1000.0, step=0.0):
        """From now on every run of this test shares one virtual clock: reads
        return it (plus step each), sleeps advance it without waiting. The
        default wall time is 2026-01-02T03:04:05Z."""
        path = self.path("clock.json")
        self.write_json(path, {"wall": wall, "mono": mono, "step": step})
        self.env["REX_CREW_TEST_CLOCK"] = path
        return path

    def clock(self):
        return self.read_json(self.env["REX_CREW_TEST_CLOCK"])

    def seeded_ids(self, seed="test"):
        """From now on ids are sha256("SEED:N")[:2*nbytes], N = 1, 2, ..."""
        path = self.path("ids.json")
        self.write_json(path, {"seed": seed, "count": 0})
        self.env["REX_CREW_TEST_SEED"] = path
        return path

    @staticmethod
    def seeded_id(seed, n, nbytes):
        return hashlib.sha256(("%s:%d" % (seed, n)).encode()).hexdigest()[:2 * nbytes]

    # -- common setups -------------------------------------------------------

    def init_crew(self, name="demo", crew=("dev:claude", "rev:codex"), *, extra=()):
        """A home crew for a project folder named after it. Returns the folder."""
        root = self.project_dir(name)
        self.ok("init", "--name", name, "--crew", *crew, *extra, cwd=root)
        return root

    # -- known Python differences (cli/known_differences.py) -----------------

    def runs_natively(self, command):
        """True when the build under test runs command natively (both entry
        paths do: `python3 bin/rex-crew` hands a ported command over too)."""
        ported = ported_commands(self.build())
        return ported is None or command in ported

    def python_differs(self, key):
        """True when the command key is about runs on Python here, where the
        known difference key applies: a case only native passes is skipped
        (`if self.python_differs(KEY): continue`)."""
        command, _ = known_differences.entry(key)
        return not self.runs_natively(command)


def python_differs(key):
    """A test only the native build passes, for the reason in
    cli/known_differences.py: skipped where the command runs on Python. A
    key the list doesn't have fails when the module is imported."""
    command, why = known_differences.entry(key)

    def wrap(test):
        @functools.wraps(test)
        def run(self, *args, **kw):
            if self.python_differs(key):
                self.skipTest("known Python difference (%s): %s" % (key, why))
            return test(self, *args, **kw)
        return run
    return wrap


# Twins skipped on this run: {class: why}. CliCase.setUp skips them first thing.
SKIPPED_TWINS = {}


def twin_plan():
    """(run the command, run the python3 twin) for a both_paths class: each
    behaviour once per build. While REX_CREW_PORTED is empty, a plain run's
    command is the stub running the same Python as the twin, so only the twin
    runs (the stub's own path: test_dispatch, test_utf8_mode, LauncherTest and
    the always=True classes). Once it isn't, or with --native, the command is
    the shipped path and the twin (Python only) is skipped.
    REX_CREW_TEST_BOTH=1 runs both: the daily run on main, and a batch that
    touches the stub, the loader, cli_name/stable_script/self_command/
    self_python/self_env or harness.argv()."""
    if os.environ.get("REX_CREW_TEST_BOTH") == "1":
        return True, True
    if os.environ.get("REX_CREW_TEST_NATIVE"):
        return True, False
    ported = ported_commands(source_build())
    if ported is None:  # not the stub: as before
        return True, True
    return (True, False) if ported else (False, True)


def both_paths(cls=None, *, always=False):
    """Run a CliCase class both as a command and through python3: adds a
    "<Name>Python" twin to the module that defines cls. Which of the two runs
    is twin_plan()'s call; always=True runs both on every run (a class that
    checks what only the stub's start path computes: cli_name() in the hints,
    the detached argv)."""
    if cls is None:
        return lambda c: both_paths(c, always=always)
    twin = type(cls.__name__ + "Python", (cls,), {"mode": "python",
                                                  "__module__": cls.__module__})
    sys.modules[cls.__module__].__dict__[twin.__name__] = twin
    if not always:
        command, python = twin_plan()
        if not command:
            SKIPPED_TWINS[cls] = ("REX_CREW_PORTED is empty: on a plain run %s covers it "
                                  "(REX_CREW_TEST_BOTH=1 runs both)" % twin.__name__)
        if not python:
            SKIPPED_TWINS[twin] = ("the command path covers it on this run "
                                   "(REX_CREW_TEST_BOTH=1 runs both)")
    return cls
