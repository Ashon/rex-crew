"""No test starts rex-crew on the user's own home, crew or Rex.

Importing this module wraps every way a Python process starts another one:
subprocess (Popen, and so run, call, check_output, os.popen), os.system,
os.posix_spawn*, os.exec* and os.spawn*. tests/cli/__init__.py imports it,
and so do test_rex_crew.py, test_fixtures.py and parity.py themselves, so
every test process under tests/ has it (tests/e2e/ doesn't: see below).

A command line that names a build (bin/rex-crew or a copy or link of it,
rex-crew-native, install.sh, the build under test) anywhere in it is taken
for a start of it, unless the program is one that only reads files (READERS).
It is refused, with RealEnvironment naming every reason, when its
environment would let it reach the real thing:

- HOME isn't set, or is the user's home. The native build looks the home
  up when HOME is missing, and the crews, the state and Rex's config are
  found from it.
- A folder the build reads instead of ~ (REX_CREW_HOME, XDG_CONFIG_HOME,
  CLAUDE_CONFIG_DIR...) is inside the user's home.
- REX_SERVER, REX_BLOCK, REX_SESSION, REX_CONFIG or a REX_CREW_* variable
  has the value it had when the tests were started (in a crew member's
  pane, say; a worker of tests/run.py is told what that was). A test sets its own (a fake block, a throwaway server), which
  differs. Not compared: REX_CREW_TEST_* (the suite's own knobs) and the
  variables that are words, not places (WORDS: a member called "dev" runs
  tests about a member called "dev").
- REX_SERVER isn't set and the rex the build would run is the real one:
  REX_BIN names it, or REX_BIN isn't set and PATH has no rex but the real
  one. It would talk to the real Rex's server.
- The command line changes the environment itself (env -i, env -u,
  HOME=...), where this can't follow.

A wrong refusal is loud and says why; a miss is silent. So what counts as a
start is wide: a build named in a shell's command string or in python -c
code counts too.

Why: tests once ran the native binary with only PATH set. That was harmless
while it knew few commands, and one of them was `send dev hi`.

Not covered: tests/e2e/ (the real rex and a login shell on a throwaway
server, with the real HOME by design; its own checks are in throwaway.py),
what a started process starts in turn, and code run in this process.
"""

import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile

NAMES = ("rex-crew", "rex-crew-native", "install.sh")
# Programs that are given a build to read or copy, never to run.
READERS = ("otool", "ls", "cp", "cat", "git", "shellcheck", "file", "stat", "chmod", "ln", "rm",
           "mv", "diff", "cmp", "shasum", "codesign")
PANE = ("REX_SERVER", "REX_BLOCK", "REX_SESSION", "REX_CONFIG")
KNOBS = "REX_CREW_TEST_"
HANDED = KNOBS + "STARTED_FROM"
# REX_CREW_* that say who or how, not where: the same value as the real
# one reaches nothing once the homes and the server are the test's own.
WORDS = ("REX_CREW_NAME", "REX_CREW_PROJECT", "REX_CREW_IMPL", "REX_CREW_PYTHON",
         "REX_CREW_NO_RELAY")
# What a build reads instead of a folder under ~.
FOLDERS = ("REX_CREW_HOME", "REX_CREW_CONFIG_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
           "CLAUDE_CONFIG_DIR", "CODEX_HOME", "REX_CONFIG")
# A build named in a shell's command string or in code: the name as a whole
# word or the end of a path. Not "rex-crew-test-x1" (a temp folder of the
# tests) and not "rex-crew/..." (a checkout).
NAMED = re.compile(r"(?<![\w.-])(?:rex-crew(?:-native)?|install\.sh)(?![\w.-]|/)")
TEXT = re.compile(r"[\s;|&$`()<>'\"=]")
# A command line that sets its own environment.
OWN_ENV = re.compile(r"\benv\s+-|\bunset\s+HOME\b|(?<![\w])HOME=")
PID = os.getpid()


class RealEnvironment(BaseException):
    """A test was about to start rex-crew where it could reach the user's
    own home, crew or Rex. Not an Exception: an `except Exception` between
    the start and the test (a status line that never fails, a thread) must
    not turn it into a passing test."""


def text(value):
    return os.fsdecode(value) if isinstance(value, (bytes, os.PathLike)) else str(value)


def real(path):
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def _real(environ):
    """The homes, the variables and the rex of the environment the tests
    started from."""
    homes = set()
    try:
        homes.add(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        pass
    if environ.get("HOME"):
        homes.add(environ["HOME"])
    names = {k: v for k, v in environ.items()
             if v and (k in PANE or (k.startswith("REX_CREW_") and not k.startswith(KNOBS)
                                     and k not in WORDS))}
    rex = shutil.which("rex", path=environ.get("PATH") or os.defpath)
    return {real(h) for h in homes if h}, names, real(rex) if rex else None


def _started_from():
    """_real() of the environment the whole run started from. The first
    test process to import this reads its own and hands it on in
    REX_CREW_TEST_STARTED_FROM: tests/run.py imports every test module to
    list the tests, test_rex_crew.py gives its process a home of its own
    there, and the workers inherit that, not what the user started."""
    try:
        homes, names, rex = json.loads(os.environ[HANDED])
        return set(homes), dict(names), rex
    except (KeyError, ValueError, TypeError):
        pass
    found = _real(os.environ)
    os.environ[HANDED] = json.dumps([sorted(found[0]), found[1], found[2]])
    return found


# Read once, before any test changes os.environ.
REAL_HOMES, REAL_VARS, REAL_REX = _started_from()


def is_home(path):
    if real(path) in REAL_HOMES:
        return True
    for home in REAL_HOMES:     # /users/NAME, a firmlink: the same folder
        try:
            if os.path.samefile(path, home):
                return True
        except (OSError, ValueError):
            pass
    return False


def in_home(path):
    """Inside a real home, and not inside the temp folder (which some keep
    under their home)."""
    path, tmp = real(path), real(tempfile.gettempdir())

    def under(folder):
        return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)
    return any(under(h) and not (under(tmp) and tmp != h and tmp.startswith(h))
               for h in REAL_HOMES)


def builds():
    """The builds under test, whatever their files are called."""
    return {real(os.environ[k]) for k in (KNOBS + "BIN", KNOBS + "NATIVE_BIN")
            if os.environ.get(k)}


def named(word):
    """Whether a word of a command line is a build: by its file name, or the
    name of what a link leads to. A folder of that name (a checkout) isn't
    one; only a word with a / is looked up, from this process's folder."""
    if "/" not in word:
        return word in NAMES
    if os.path.isdir(word):
        return False
    return (os.path.basename(word) in NAMES or os.path.basename(real(word)) in NAMES
            or real(word) in builds())


def is_rex_crew(args):
    """Whether a command line starts rex-crew: any word of it is a build, or
    names one in a command string or code (sh -c, python -c, --opt=PATH)."""
    if isinstance(args, (str, bytes)):
        return bool(NAMED.search(text(args)))  # shell=True, os.system
    if isinstance(args, os.PathLike):
        return named(text(args))
    words = [text(w) for w in args]
    if not words or os.path.basename(words[0]) in READERS:
        return False
    return any(named(w) or bool(TEXT.search(w) and NAMED.search(w)) for w in words)


def own_env(args):
    """Whether the command line sets the environment itself."""
    if isinstance(args, (str, bytes, os.PathLike)):
        return bool(OWN_ENV.search(text(args)))
    words = [text(w) for w in args]
    if words and os.path.basename(words[0]) == "env" and any(
            w.startswith("-") or w.startswith("HOME=") for w in words[1:]):
        return True
    return any(TEXT.search(w) and OWN_ENV.search(w) for w in words)


def is_real_rex(path):
    """True for the rex the tests were started with, and for any app's."""
    path = real(path)
    return path == REAL_REX or path.startswith("/Applications/")


def problems(env):
    """Why a rex-crew process with this environment (None: this process's)
    could reach the real home, crew or Rex; [] when it can't."""
    env = os.environ if env is None else env
    env = {text(k): text(v) for k, v in env.items()}
    found = []
    home = env.get("HOME")
    if not home:
        found.append("HOME isn't set (the native build would look the real home up)")
    elif is_home(home):
        found.append("HOME is the real home, %s" % home)
    for name in FOLDERS:
        if env.get(name) and in_home(env[name]):
            found.append("%s is inside the real home (%s)" % (name, env[name]))
    for name in sorted(REAL_VARS):
        if env.get(name) == REAL_VARS[name]:
            found.append("%s comes from the real environment (%s)" % (name, REAL_VARS[name]))
    # With a REX_SERVER of the test's own (the real one is refused above) any
    # rex will do: it talks to that server. Without one, a rex talks to the
    # real server, so it has to be the test's own.
    if not env.get("REX_SERVER"):
        if env.get("REX_BIN"):
            if is_real_rex(env["REX_BIN"]):
                found.append("REX_BIN is the real rex (%s) and REX_SERVER isn't set"
                             % env["REX_BIN"])
        else:
            rex = shutil.which("rex", path=env["PATH"]) if env.get("PATH") else None
            if rex is None or is_real_rex(rex):
                found.append("neither REX_BIN nor REX_SERVER is set and PATH has no rex of "
                             "the test's own (the build would find the real Rex)")
    return found


def check(args, env):
    """Refuse when args would start rex-crew with env."""
    if not is_rex_crew(args):
        return
    found = problems(env)
    if own_env(args):
        found.append("the command line sets its own environment (env -i, env -u, HOME=...), "
                     "which can't be checked here: pass env= instead")
    if not found:
        return
    shown = args if isinstance(args, (str, bytes, os.PathLike)) else " ".join(
        text(a) for a in args)
    message = ("tests/guard.py: refusing to start %s: %s. Give it a home of its own, a rex "
               "that isn't the real one and none of the real REX_* variables (CliCase's "
               "base_env(), test_native.py's BARE)." % (text(shown), "; ".join(found)))
    if os.getpid() != PID:
        # A forked child (os.fork() and exec, pty.spawn): raising here would
        # leave a second copy of the test runner behind, and tell nobody.
        sys.stderr.write(message + "\n")
        sys.stderr.flush()
        os._exit(97)
    raise RealEnvironment(message)


POPEN = ("args", "bufsize", "executable", "stdin", "stdout", "stderr", "preexec_fn", "close_fds",
         "shell", "cwd", "env")


def _popen_init(init):
    def guarded(self, *a, **kw):
        given = dict(zip(POPEN, a))
        given.update(kw)
        args = given.get("args")
        if args is None:
            return init(self, *a, **kw)    # its own TypeError
        plain = isinstance(args, (str, bytes, os.PathLike))
        if not plain and not isinstance(args, (list, tuple)):
            args = list(args)   # an iterator is read once: pass the list on
            if a:
                a = (args,) + a[1:]
            else:
                kw["args"] = args
        env = given.get("env")
        # shell=True with a list: sh -c ITEM0 ITEM1...
        check(["sh", "-c"] + list(args) if given.get("shell") and not plain else args, env)
        if given.get("executable") is not None:    # the program, whatever argv calls it
            check([given["executable"]] + ([] if plain else list(args)[1:]), env)
        return init(self, *a, **kw)
    guarded.__name__, guarded.__doc__ = init.__name__, init.__doc__
    return guarded


# The os calls that give the program and its argv apart, with the names of
# their arguments ("env" missing: this process's environment).
CALLS = {"execv": ("path", "argv"), "execve": ("path", "argv", "env"),
         "execvp": ("file", "args"), "execvpe": ("file", "args", "env"),
         "posix_spawn": ("path", "argv", "env"), "posix_spawnp": ("path", "argv", "env"),
         "spawnv": ("mode", "file", "args"), "spawnve": ("mode", "file", "args", "env"),
         "spawnvp": ("mode", "file", "args"), "spawnvpe": ("mode", "file", "args", "env")}


def _os_call(call, names):
    def guarded(*a, **kw):
        given = dict(zip(names, a))
        given.update(kw)
        program = given.get("path", given.get("file"))
        argv = given.get("argv", given.get("args"))
        if program is not None and argv is not None:
            check([program] + list(argv)[1:], given.get("env"))
        return call(*a, **kw)
    guarded.__name__, guarded.__doc__ = call.__name__, call.__doc__
    return guarded


def _os_system(call):
    def guarded(command):
        check(command, None)
        return call(command)
    guarded.__name__, guarded.__doc__ = call.__name__, call.__doc__
    return guarded


_installed = False


def install():
    """Wrap the ways to start a process. Once per process; again is a no-op.
    subprocess's run, call, check_output, getoutput and os.popen all go
    through Popen; os.execl* and os.spawnl* through the calls in CALLS."""
    global _installed
    if _installed:
        return
    _installed = True
    subprocess.Popen.__init__ = _popen_init(subprocess.Popen.__init__)
    os.system = _os_system(os.system)
    for name, names in CALLS.items():
        call = getattr(os, name, None)
        if call is not None:
            setattr(os, name, _os_call(call, names))


def installed():
    return _installed


install()
