#!/bin/sh
''':'
# Run as a command, /bin/sh reads these lines and starts Python with a small
# launcher that loads this file's code, compiled, from a cache keyed on the
# file's content: a script run directly is compiled whole on every start,
# about half of a status line run. Run as `python3 rex-crew` (tests, relays,
# the smoke test), these lines are only a string, which also makes it the
# module's __doc__: main() reads REX_CREW_PORTED from it.
#
# REX_CREW_PORTED lists the commands the native build runs (docs/design/
# rust-port.md 6.1); it is the one list, for this prelude and for main(). A
# listed command goes to ../libexec/rex-crew-native, beside this file's
# real path, when that is executable. REX_CREW_IMPL=python runs everything
# here; REX_CREW_IMPL=native runs everything there. With the list empty and
# no REX_CREW_IMPL=native, none of this forks: the status line pays nothing.
REX_CREW_PORTED="version whoami log config statusline mail brief peek set add remove init move send report install-rex status overview down restart up open projects cycle relay close recrew update"
if [ -n "$REX_CREW_PORTED" ] && [ "${REX_CREW_IMPL:-}" != python ] ||
        [ "${REX_CREW_IMPL:-}" = native ]; then
    rex_crew_self=$0
    case $rex_crew_self in */*) ;; *) rex_crew_self=./$rex_crew_self ;; esac
    while [ -h "$rex_crew_self" ]; do
        rex_crew_link=$(readlink "$rex_crew_self")
        case $rex_crew_link in
            /*) rex_crew_self=$rex_crew_link ;;
            *) rex_crew_self=${rex_crew_self%/*}/$rex_crew_link ;;
        esac
    done
    rex_crew_native=${rex_crew_self%/*}/../libexec/rex-crew-native
    if [ "${REX_CREW_IMPL:-}" = native ]; then
        exec "$rex_crew_native" "$@"
    fi
    rex_crew_command=""
    rex_crew_skip=""
    for rex_crew_arg in "$@"; do  # the subcommand: the first word past the options
        if [ -n "$rex_crew_skip" ]; then rex_crew_skip=; continue; fi
        case $rex_crew_arg in
            -p|--project) rex_crew_skip=1 ;;
            -*) ;;
            *) rex_crew_command=$rex_crew_arg; break ;;
        esac
    done
    case " $REX_CREW_PORTED " in
        *" $rex_crew_command "*)
            if [ -n "$rex_crew_command" ] && [ -x "$rex_crew_native" ]; then
                exec "$rex_crew_native" "$@"
            fi ;;
    esac
fi
# -X utf8: Python's UTF-8 mode, whatever the locale (rust-port.md 6.1): files,
# pipes, stdin and stdout are UTF-8, as the native build's are, so Korean text
# under LC_ALL=ko_KR.eucKR or en_US.ISO8859-1 is written and printed, not a
# UnicodeEncodeError halfway through a command.
exec "${REX_CREW_PYTHON:-python3}" -X utf8 -c '
import sys
if sys.path and sys.path[0] == "":
    del sys.path[0]  # not the current directory: a json.py there must not shadow the stdlib
def _rexcrew_code():
    import marshal, os, stat
    path = sys.argv[1]
    del sys.argv[0]
    sys.path.insert(0, os.path.dirname(os.path.realpath(path)))
    with open(path, "rb") as f:
        source = f.read()
    def own(st):  # ours, and nobody else may write to it
        return st.st_uid == os.getuid() and not st.st_mode & 0o022
    folder = None
    try:
        import hashlib
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser(
            "~/Library/Caches" if sys.platform == "darwin" else "~/.cache")
        key = hashlib.sha256(source + sys.version.encode()).hexdigest()[:40]
        folder = os.path.join(base, "rex-crew", "code")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        st = os.lstat(folder)
        if not (stat.S_ISDIR(st.st_mode) and own(st)):
            folder = None  # a cache someone else can write to runs nothing
        cache = os.path.join(folder, key) if folder else None
    except Exception:
        folder = cache = None
    if cache:
        try:
            with os.fdopen(os.open(cache, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
                if own(os.fstat(f.fileno())):
                    code = marshal.load(f)
                    try:
                        os.utime(cache)  # in use: the pruning below keeps it
                    except OSError:
                        pass
                    return path, code
        except Exception:
            pass
    code = compile(source, path, "exec")
    if cache and not sys.dont_write_bytecode:  # PYTHONDONTWRITEBYTECODE, -B
        try:
            tmp = "%s.%d.tmp" % (cache, os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as f:
                marshal.dump(code, f)
            os.replace(tmp, cache)
            for name in os.listdir(folder):  # other versions, unused for 30 days
                other = os.path.join(folder, name)
                if os.path.getmtime(other) < os.path.getmtime(cache) - 30 * 86400:
                    os.remove(other)
        except Exception:
            pass
    return path, code
__file__, _rexcrew = _rexcrew_code()
del _rexcrew_code
exec(_rexcrew)
' "$0" "$@"
'''
"""rex-crew: run an agent crew in one Rex tab per project.

The leader is the main chat pane; crew members (Claude Code, Codex, OpenCode,
or any CLI agent) run in terminal panes beside it. A crew is defined by a
crew.json that does not depend on any one agent. A home crew keeps it in
~/.config/rex-crew/crews/NAME/ (with "root", the directory it works in); a repo
crew keeps it in the project's .rex-crew/crew.json. Runtime state (pane IDs,
agent sessions, messages) lives under ~/.local/state/rex-crew.

Only the Python standard library is used, and Python 3.8+ is enough.
"""

import argparse
import contextlib
import copy
import datetime
import errno
import fcntl
import glob
import hashlib
import ipaddress
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import zlib

VERSION = "0.5.0"

CONFIG_DIR = ".rex-crew"
CONFIG_FILE = "crew.json"
TERMINAL_FLAVOR = "com.superlogical.terminal.shell"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
RESERVED_NAMES = {"leader", "all", "user", "crew"}
SHELLS = {
    "zsh", "bash", "fish", "sh", "dash", "ksh", "mksh", "oksh", "pdksh",
    "tcsh", "csh", "nu", "yash", "ash", "elvish", "xonsh", "pwsh", "login",
}
DEFAULT_LEADER_RATIO = 0.5
MAX_STACK = 4  # crew panes per column before a second column is used

CREW_PROMPT = (
    "You are crew member '{name}' of the rex-crew project '{project}'. "
    "Run `{cli} brief {name}` now and follow it. Tasks from the leader arrive later as new "
    "messages."
)
LEADER_PROMPT = (
    "You lead the rex-crew project '{project}'. You orchestrate: every piece of work "
    "goes to a crew member, and you don't do it yourself. "
    "Run `{cli} brief leader` now and follow it."
)
OUTBOX_DIR = "outbox"

# Built-in agent presets. crew.json "agents" overrides or extends them.
#   start         argv that starts a new agent session
#   resume        argv that continues a known session ({session})
#   resume_last   argv that continues the latest session when none is known
#   prompt        how the first prompt is passed: "positional", a flag such as
#                 "--prompt", or "none"
#   session       how the agent's session ID is learned:
#                   reported  from Rex's program resume records (Claude Code)
#                   assigned  rex-crew picks the ID up front (OpenCode)
#                   codex     from Codex's rollout files
#                   none      not tracked
#   session_flag  for "reported": the flag whose value is the session ID
#   statusline    extra argv that shows the crew status line in the agent
#   env           environment for the member's pane (values are filled in like argv)
#   rename        a command typed into the agent once its first turn is over, to
#                 name a new session after the member
#   status_required  deliver only while the agent reports its state (Codex reports
#                 nothing while its startup questions are on screen)
#   reports_state  the agent reports its state whenever it runs, so no state means
#                 it isn't ready (a startup question, a crash); the leader gets no
#                 mail notice then. Agents without it (custom ones) still get notices
#   submit_delay  seconds between pasting a message and pressing Enter
#   input_marker  what the agent's input line starts with (Claude Code's "❯"),
#                 so rex-crew sees whether the user is typing there before it
#                 types a mail notice
#   effort_args   argv that sets the reasoning effort ({effort}); absent when the
#                 agent has no such option
#   efforts       the effort levels the agent accepts (checked when set)
#   effort_flags  raw arguments that set the effort too (warned about in "args")
#   model_args, model_flags  the same for the model ({model})
# Codex's status line takes only its built-in items; the thread title carries the crew name.
CODEX_STATUS_LINE = ('tui.status_line=["thread-title","run-state","model-with-reasoning",'
                     '"context-remaining","git-branch"]')

AGENT_PRESETS = {
    "claude": {
        "start": ["claude", "--permission-mode", "auto", "-n", "{project}/{name}"],
        "resume": ["claude", "--resume", "{session}", "--permission-mode", "auto",
                   "-n", "{project}/{name}"],
        "statusline": ["--settings", "{claude_settings}"],
        "prompt": "positional",
        "session": "reported",
        "session_flag": "--resume",
        "reports_state": True,
        "input_marker": "\u276f",
        "submit_delay": 0.6,
        "effort_args": ["--effort", "{effort}"],
        "efforts": ["low", "medium", "high", "xhigh", "max"],
        "effort_flags": ["--effort"],
        "model_args": ["--model", "{model}"],
        "model_flags": ["--model"],
    },
    "codex": {
        "start": ["codex", "--approve-for-me",
                  "-c", "sandbox_workspace_write.network_access=true"],
        "resume": ["codex", "resume", "{session}", "--approve-for-me",
                   "-c", "sandbox_workspace_write.network_access=true"],
        "resume_last": ["codex", "resume", "--last", "--approve-for-me",
                        "-c", "sandbox_workspace_write.network_access=true"],
        "statusline": ["-c", CODEX_STATUS_LINE],
        "rename": "/rename {project}/{name}",
        "status_required": True,
        "reports_state": True,
        "prompt": "positional",
        "session": "codex",
        "submit_delay": 0.6,
        # Codex reads both from its config; -c works for new and resumed sessions.
        "effort_args": ["-c", 'model_reasoning_effort="{effort}"'],
        "efforts": ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"],
        "effort_flags": ["model_reasoning_effort"],
        "model_args": ["-m", "{model}"],
        "model_flags": ["-m", "--model", "model"],
    },
    "opencode": {
        "start": ["opencode", "--auto", "--session", "{session}"],
        "resume": ["opencode", "--auto", "--session", "{session}"],
        "env": {"OPENCODE_CLI_CONFIG_CONTENT": "{opencode_cli_config}"},
        "prompt": "--prompt",
        "session": "assigned",
        "session_prefix": "ses_rc",
        "reports_state": True,
        "submit_delay": 0.5,
    },
    "shell": {
        "start": None,
        "prompt": "none",
        "session": "none",
        "submit_delay": 0.1,
    },
}


class CrewError(Exception):
    """An error to report to the user without a traceback."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Small helpers


# ---------------------------------------------------------------------------
# Clock, sleep and random ids
#
# Every read of the time, every sleep and every random id goes through these,
# so the black-box tests can make them deterministic. Unless the test
# variables are set they are the plain calls.
#   REX_CREW_TEST_CLOCK=FILE  a virtual clock shared by every process of a test:
#                             {"wall": ..., "mono": ..., "step": ...}. Reads
#                             return it (each read adds "step"); a sleep adds its
#                             seconds instead of waiting (plus a real 1 ms, so
#                             loops don't spin). Scenarios run a relay with
#                             `relay --once`, never as a loop.
#   REX_CREW_TEST_SEED=FILE   ids from {"seed": ..., "count": ...}: the next id
#                             is sha256("SEED:COUNT"), and the count goes up.
#   REX_CREW_TEST_NO_DETACH=FILE  a process meant to outlive this one (a relay,
#                             a background refresh, the deferred reload) is not
#                             started: one JSON line {"argv", "cwd"} is added to
#                             FILE instead.
#   REX_CREW_TEST_SELF=PATH   where this build takes itself to be installed (a
#                             checkout's bin/rex-crew or a Homebrew keg's), so
#                             update tests never touch the real install. It is
#                             brew_keg()'s default, so with a keg path whatever
#                             is written down or run later by stable_script()
#                             (detached argv, CodeWatch, install-rex's `cli`)
#                             names the fake keg too.
#   REX_CREW_TEST_BREW_PREFIXES=DIR:DIR  the Homebrew prefixes looked in for
#                             another rex-crew, instead of $HOMEBREW_PREFIX and
#                             BREW_PREFIXES; empty, none.

TEST_CLOCK = os.environ.get("REX_CREW_TEST_CLOCK")
TEST_SEED = os.environ.get("REX_CREW_TEST_SEED")
TEST_NO_DETACH = os.environ.get("REX_CREW_TEST_NO_DETACH")
TEST_SELF = os.environ.get("REX_CREW_TEST_SELF")
TEST_BREW_PREFIXES = os.environ.get("REX_CREW_TEST_BREW_PREFIXES")


def _test_file(path, update):
    """Read and update a test hook's JSON file under its lock. Its errors are
    RuntimeErrors, so the code's own `except OSError` paths can't take them
    for a real failure."""
    try:
        with open(path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with open(path) as f:
                    data = json_loads(f.read())
                result = update(data)
                tmp = "%s.tmp.%d" % (path, os.getpid())
                with open(tmp, "w") as f:
                    json.dump(data, f)
                os.replace(tmp, path)
                return result
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except (OSError, ValueError, TypeError) as e:
        raise RuntimeError("test clock: %s: %s" % (path, e))


def _clock_read(key):
    def read(data):
        data["wall"] = float(data.get("wall", 0)) + float(data.get("step", 0))
        data["mono"] = float(data.get("mono", 0)) + float(data.get("step", 0))
        return data[key]
    return _test_file(TEST_CLOCK, read)


def wall():
    """time.time()."""
    return _clock_read("wall") if TEST_CLOCK else time.time()


def mono():
    """time.monotonic()."""
    return _clock_read("mono") if TEST_CLOCK else time.monotonic()


def nap(seconds):
    """time.sleep()."""
    if not TEST_CLOCK:
        return time.sleep(seconds)

    def advance(data):
        data["wall"] = float(data.get("wall", 0)) + max(0.0, seconds)
        data["mono"] = float(data.get("mono", 0)) + max(0.0, seconds)
    _test_file(TEST_CLOCK, advance)
    # A real millisecond, so wait loops and relays don't spin a core.
    time.sleep(0.001)


def utc_now():
    """datetime.datetime.now(datetime.timezone.utc)."""
    return datetime.datetime.fromtimestamp(wall(), datetime.timezone.utc)


def detach(argv, **popen_args):
    """subprocess.Popen() for a process that outlives this one."""
    if not TEST_NO_DETACH:
        return subprocess.Popen(argv, **popen_args)
    try:
        with open(TEST_NO_DETACH, "a") as f:
            f.write(json.dumps({"argv": list(argv), "cwd": popen_args.get("cwd"),
                                "python": (popen_args.get("env") or {}).get("REX_CREW_PYTHON")})
                    + "\n")
    except OSError as e:
        raise RuntimeError("test detach: %s: %s" % (TEST_NO_DETACH, e))
    return None


def run_in_group(argv, timeout, **popen_args):
    """subprocess.run(argv, capture_output=True) in a process group of its
    own, all of which a timeout ends (SIGTERM, then SIGKILL): a build's
    cargo and rustc, which outlive the script that started them otherwise.
    (returncode, stdout, stderr) as bytes; returncode None on a timeout."""
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True, **popen_args)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except OSError:
                pass
            try:
                p.communicate(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue
        return None, b"", b""
    return p.returncode, out, err


def token(nbytes):
    """secrets.token_hex(nbytes)."""
    if not TEST_SEED:
        return secrets.token_hex(nbytes)

    def take(data):
        data["count"] = int(data.get("count", 0)) + 1
        return "%s:%d" % (data.get("seed", ""), data["count"])
    return hashlib.sha256(_test_file(TEST_SEED, take).encode()).hexdigest()[:2 * nbytes]


def now_iso():
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    if not text:
        return None
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def config_home():
    """Where home crews live: $REX_CREW_CONFIG_HOME, else $XDG_CONFIG_HOME/rex-crew."""
    base = os.environ.get("REX_CREW_CONFIG_HOME")
    if base:
        return base
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config")
    return os.path.join(xdg, "rex-crew")


def state_home():
    base = os.environ.get("REX_CREW_HOME")
    if base:
        return base
    xdg = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    return os.path.join(xdg, "rex-crew")


JSON_MAX_DEPTH = 127   # nesting serde_json reads (the native side); deeper is refused


def json_refused(why):
    """The JSONDecodeError (a ValueError) json_loads() raises, every caller
    already handling it; no position, the refusal being the value's."""
    error = json.JSONDecodeError(why, "", 0)
    error.args = (why,)
    return error


def json_constant(name):
    raise json_refused("%s is not a number rex-crew reads" % name)


def json_float(literal):
    value = float(literal)
    if math.isinf(value):
        raise json_refused("number out of range: %s" % literal)
    return value


def json_int(literal):
    # No integer in range has more than 20 digits (JSON has no leading zeros): a
    # longer one is refused before int(), which takes quadratic time on it and,
    # past 4300 digits, raises a plain ValueError on Python 3.12 (3.9.14+).
    if len(literal.lstrip("-")) > 20 or not -2 ** 63 <= int(literal) < 2 ** 64:
        raise json_refused("number out of range: %s" % (literal if len(literal) <= 30
                                                         else literal[:30] + "…"))
    return int(literal)


STRICT_JSON = json.JSONDecoder(parse_constant=json_constant, parse_float=json_float,
                               parse_int=json_int)
SURROGATE_RE = re.compile("[\ud800-\udfff]")
ESCAPED_SURROGATE_RE = re.compile(r"\\u[dD][89a-fA-F]")
JSON_STRING_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
JSON_ESCAPE_RE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|.)")


def json_text_refusal(text):
    """Why serde_json (the native side) refuses this valid JSON text, which
    json.loads read: a lone surrogate escape (in a key too) or a raw one,
    or nesting deeper than JSON_MAX_DEPTH; None when neither. The text, not
    the parsed value: json.loads keeps only the last value of a repeated
    key, and serde refuses what an earlier one held while it parses."""
    if not text.isascii() and SURROGATE_RE.search(text):
        return "a lone surrogate"   # a raw one: only surrogateescape makes them
    if "\\u" in text and ESCAPED_SURROGATE_RE.search(text):
        for string in JSON_STRING_RE.findall(text):
            if "\\u" not in string:
                continue
            high_end = None     # where a high surrogate escape ended, until its low one
            for m in JSON_ESCAPE_RE.finditer(string):
                code = int(m.group(1), 16) if m.group(1) else None
                low = code is not None and 0xDC00 <= code <= 0xDFFF
                if high_end is not None:
                    if not (low and m.start() == high_end):
                        return "a lone surrogate"
                    high_end = None
                elif code is not None and 0xD800 <= code <= 0xDBFF:
                    high_end = m.end()
                elif low:
                    return "a lone surrogate"
            if high_end is not None:
                return "a lone surrogate"
    if text.count("[") + text.count("{") > JSON_MAX_DEPTH:
        depth = 0
        for c in re.sub(r"[^][{}]", "", JSON_STRING_RE.sub("", text)):
            depth += 1 if c in "[{" else -1
            if depth > JSON_MAX_DEPTH:
                return "nested too deep"
    return None


def json_loads(text):
    """json.loads(text) for what rex-crew reads (files, mail and log lines,
    rex's and Claude's answers), refusing what the native side's reader
    refuses: NaN and Infinity, a number that overflows (a float beyond f64,
    an integer beyond 64 bits), a lone surrogate (\\ud800), and nesting
    deeper than JSON_MAX_DEPTH. Bytes are read as UTF-8 (json.loads would
    guess UTF-16 or UTF-32 too)."""
    if isinstance(text, (bytes, bytearray)):
        text = text.decode("utf-8")
    elif not isinstance(text, str):
        raise TypeError("the JSON object must be str, bytes or bytearray, not %s"
                        % type(text).__name__)
    try:
        data = STRICT_JSON.decode(text)
    except RecursionError:
        raise json_refused("nested too deep")
    why = json_text_refusal(text)
    if why:
        raise json_refused(why)
    return data


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json_loads(f.read())
    except OSError:
        return default  # missing, or unreadable inside an agent's sandbox
    except ValueError as e:  # not JSON, or not UTF-8 (UnicodeDecodeError)
        raise CrewError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    """Write data to path through a temp file beside it. When that fails, the
    temp file is removed, and an OSError names path itself (not its folder or
    the temp file, whose name has this process's pid)."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except FileExistsError:
            # A file where path's folder should be. "PATH: File exists" would
            # read as if path were there.
            raise OSError(errno.ENOTDIR, os.strerror(errno.ENOTDIR)) from None
        try:
            with open(tmp, "w") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        if e.errno is None:
            raise
        raise OSError(e.errno, e.strerror, path) from None


def slugify(text):
    slug = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")
    return (slug or "project")[:32]


def shell_join(argv):
    return " ".join(shlex.quote(a) for a in argv)


def short(text, width):
    if not isinstance(text, str):  # from a file: shown as Python shows it
        text = str(text) if text else ""
    text = " ".join(text.split())
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def is_shell_process(proc):
    """True when the pane's foreground program is a shell (no agent running)."""
    fg = (proc or {}).get("foreground") or {}
    if not fg:
        return True
    argv0 = os.path.basename((fg.get("argv0") or "").lstrip("-"))
    name = os.path.basename(fg.get("name") or "")
    return argv0 in SHELLS or (not argv0 and name in SHELLS)


def fill(argv, values):
    out = []
    for arg in argv:
        try:
            out.append(arg.format(**values))
        except (KeyError, IndexError, ValueError):
            out.append(arg)
    return out


# ---------------------------------------------------------------------------
# Rex access


def find_rex():
    env = os.environ.get("REX_BIN")
    if env:
        return env
    found = shutil.which("rex")
    if found:
        return found
    # Not Rex.app/Contents/MacOS/rex: that is the app itself (MacOS/Rex on a
    # case-insensitive disk), which starts the app instead of running a command.
    app_cli = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
    candidates = [
        os.path.expanduser("~/Library/Application Support/com.superlogical.rex/RexServer/"
                           "Versions/Current/Rex Server.app/Contents/MacOS/rex"),
        os.path.join("/Applications", app_cli),
        os.path.join(os.path.expanduser("~/Applications"), app_cli),
        "/usr/local/bin/rex",
        "/opt/homebrew/bin/rex",
        "/usr/bin/rex",
    ]
    for c in candidates:
        if os.access(c, os.X_OK):
            return c
    raise CrewError("the rex command was not found; install Rex or set REX_BIN")


def block_target(block):
    """Rex CLI arguments that name a block wherever it is. -b alone looks in
    the caller's session (the one REX_BLOCK is in), so from another project's
    pane a crew's block would be "not found"; a block ID given as the session
    makes Rex use the session that holds it."""
    return ["-s", block, "-b", block]


def rex_text(data):
    """What rex printed, as text: UTF-8 whatever the locale says, U+FFFD for
    bytes that aren't (a pane's screen may hold any), and \\r\\n or a lone \\r
    as \\n, as subprocess's text mode reads them."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def check_pinned_server(rex_bin):
    """When an action runs rex-crew, rex_crew.lua names the server that ran it
    (REX_CREW_SERVER_INSTANCE) and points REX_SERVER at it. Make sure the rex
    CLI really reaches that server, and not one REX_SERVER was inherited from,
    before acting on it. Raises CrewError on a mismatch; does nothing outside
    an action."""
    want = os.environ.get("REX_CREW_SERVER_INSTANCE")
    if not want:
        return
    code, out, err = run_rex(rex_bin, ["whoami", "--json"], 10)
    try:
        answer = json_loads(out) if code == 0 else None
    except ValueError:
        answer = None
    # An answer that isn't an object names no server.
    have = answer.get("instance_id") if isinstance(answer, dict) else None
    if have != want:
        raise CrewError("the rex CLI reaches server %s (REX_SERVER=%s), not the one that ran "
                        "this action (%s); refusing to act on it"
                        % (have or "?(%s)" % (first_line(err) or "no answer"),
                           os.environ.get("REX_SERVER") or "unset", want))


class Rex:
    """Thin wrapper over the rex CLI. Every call is one subprocess."""

    def __init__(self):
        self.bin = find_rex()
        self._sessions = None
        check_pinned_server(self.bin)

    def run(self, args, input_text=None, check=True):
        try:
            p = subprocess.run([self.bin] + list(args), capture_output=True, timeout=30,
                               input=None if input_text is None else input_text.encode("utf-8"))
        except subprocess.TimeoutExpired:
            raise CrewError("rex %s timed out" % " ".join(args[:3]))
        except OSError as e:  # REX_BIN names a file that's gone, or can't run
            raise CrewError("can't run rex at %s: %s" % (self.bin, e.strerror or e))
        p.stdout, p.stderr = rex_text(p.stdout), rex_text(p.stderr)
        if check and p.returncode != 0:
            msg = (p.stderr or p.stdout).strip() or "exit status %d" % p.returncode
            raise CrewError("rex %s: %s" % (" ".join(args[:3]), msg))
        return p

    def api(self, method, payload=None, session=None, check=True):
        args = ["api", "call"]
        if session:
            args += ["-s", session]
        args += [method, json.dumps(payload or {})]
        p = self.run(args, check=check)
        if p.returncode != 0:
            return None
        out = p.stdout.strip()
        if not out:
            return {}
        try:
            data = json_loads(out)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            # rex said it worked, and printed something that is no answer.
            if check:
                raise CrewError("rex api call %s: the answer isn't JSON: %s"
                                % (method, short(out, 80)))
            return None
        return data

    def block_call(self, block, method, payload=None):
        p = self.run(["block", "call"] + block_target(block) + [method] +
                     ([json.dumps(payload)] if payload is not None else []), check=False)
        if p.returncode != 0:
            return None
        try:
            return json_loads(p.stdout or "{}")
        except json.JSONDecodeError:
            return None

    # -- discovery --------------------------------------------------------

    def sessions(self):
        if self._sessions is None:
            data = self.api("session.list") or {}
            self._sessions = data.get("sessions") or []
        return self._sessions

    def blocks_index(self):
        """block_id -> {session_id, window_id, label} for every placed block."""
        index = {}
        for s in self.sessions():
            sid = s.get("session_id")
            data = self.api("session.list_blocks", session=sid, check=False) or {}
            for b in data.get("blocks") or []:
                if b.get("placement", "placed") != "placed" or not b.get("window_id"):
                    continue
                index[b["block_id"]] = {
                    "session_id": sid,
                    "window_id": b.get("window_id"),
                    "label": b.get("label"),
                }
        return index

    def view(self, session):
        return self.api("session.view", session=session, check=False) or {}

    def process(self, block):
        return self.block_call(block, "process")

    def screen_vt(self, block):
        """The pane's screen as escape sequences, ending with the cursor's
        position (ESC[row;colH); None when Rex doesn't answer."""
        data = self.block_call(block, "format", {"format": "vt", "extra_cursor": True})
        return data.get("content") if isinstance(data, dict) else None

    def program_state(self, block, session=None):
        """The agent's reported state: idle, working, blocked, done or error.

        Some agents (OpenCode) report a record per session, with the session
        ID as the record's id, next to a root record for the whole program.
        When the member's session is known, its own record wins; records of
        other sessions in the same pane don't describe this member.

        Claude Code's records with an id are its background tasks (shells,
        subagents), not sessions: its root record wins, and "tasks" counts
        the tasks still running (the key only when some do). Once its turn
        is over while they run, the root reads "working", "N shells still
        running": that is reported as idle (the prompt is free), with the
        tasks; a restart would still kill them (background_tasks()).
        """
        data = self.block_call(block, "program_status") or {}
        records = data.get("records") or []
        if not records:
            return None
        latest = lambda rs: max(rs, key=lambda r: r.get("updated_at") or "")
        roots = [r for r in records if not r.get("id")]
        with_id = [r for r in records if r.get("id")]
        if any(r.get("app") in TASK_RECORD_APPS for r in records):
            tasks = sum(1 for r in with_id if r.get("state") == "working")
            rec = latest(roots or records)
            out = {"state": rec.get("state"), "msg": rec.get("msg") or rec.get("title"),
                   "app": rec.get("app"), "at": rec.get("updated_at")}
            if tasks:
                out["tasks"] = tasks
                if out["state"] == "working" and TASKS_LEFT_RE.match(out["msg"] or ""):
                    out["state"] = "idle"
            return out
        if session and with_id:
            own = [r for r in with_id if r.get("id") == session]
            if not own:
                return {"state": "idle", "msg": None, "app": with_id[0].get("app")}
            rec = latest(own)
        else:
            rec = latest(roots or records)
        return {"state": rec.get("state"), "msg": rec.get("msg") or rec.get("title"),
                "app": rec.get("app"), "at": rec.get("updated_at")}

    def resume_command(self, block):
        data = self.block_call(block, "program_resume_records") or {}
        for rec in data.get("records") or []:
            if rec.get("chosen"):
                return rec.get("command") or rec.get("reported_command")
        return None

    # -- actions ----------------------------------------------------------

    def paste(self, block, text):
        self.api("block.event", {"block_id": block, "event": {
            "type": "paste", "payload": {"text": text}}}, session=block)

    def type_text(self, block, text):
        self.run(["send"] + block_target(block) + [text])

    def key(self, block, key):
        self.run(["send-key"] + block_target(block) + [key])

    def close_block(self, block):
        """Close a pane wherever it is. None when it closed, else why not."""
        p = self.run(["block", "close", "-s", block, block], check=False)
        if p.returncode == 0:
            return None
        return first_line(p.stderr or p.stdout) or "exit status %d" % p.returncode


# ---------------------------------------------------------------------------
# Projects: config, registry, state


def find_project_root(start):
    """The nearest directory at or above start with a repo crew (.rex-crew/crew.json)."""
    path = os.path.abspath(start)
    while True:
        if os.path.isfile(os.path.join(path, CONFIG_DIR, CONFIG_FILE)):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


HOME_CREWS_DIR = "crews"


def crews_dir():
    return os.path.join(config_home(), HOME_CREWS_DIR)


def home_config_path(name):
    return os.path.join(crews_dir(), name, CONFIG_FILE)


def repo_config_path(root):
    return os.path.join(root, CONFIG_DIR, CONFIG_FILE)


def home_root(cfg):
    """A home crew's "root", resolved (symlinks, ~), or None when it has none."""
    root = cfg.get("root") if isinstance(cfg, dict) else None
    if not isinstance(root, str) or not root.strip():
        return None
    return os.path.realpath(os.path.expanduser(root.strip()))


def home_crews():
    """Every home crew: name -> {"config_path", "root"} (root None if unreadable)."""
    try:
        names = sorted(os.listdir(crews_dir()))
    except OSError:
        return {}
    crews = {}
    for name in names:
        path = home_config_path(name)
        if not NAME_RE.match(name) or not os.path.isfile(path):
            continue
        try:
            root = home_root(read_json(path) or {})
        except CrewError:
            root = None
        crews[name] = {"config_path": path, "root": root}
    return crews


_WARNED = set()


def warn_once(text):
    if text not in _WARNED:
        _WARNED.add(text)
        print("rex-crew: warning: %s" % text, file=sys.stderr)


def find_crew_config(start):
    """The crew.json that governs directory start, or None.

    Walks up from start (symlinks resolved). At each directory a repo crew
    (.rex-crew/crew.json) and home crews whose "root" is that directory are
    candidates, so the nearest one wins; on a tie the repo crew wins, with a
    warning. Two home crews on the same root are ambiguous.
    """
    path = os.path.realpath(start)
    homes = home_crews()
    while True:
        here = sorted(n for n, h in homes.items() if h["root"] == path)
        repo = repo_config_path(path)
        if os.path.isfile(repo):
            if here:
                warn_once("%s has a repo crew and the home crew %s for the same directory; "
                          "using the repo crew (run `rex-crew move --to-home` or remove one)"
                          % (path, ", ".join(here)))
            return repo
        if len(here) == 1:
            return homes[here[0]]["config_path"]
        if len(here) > 1:
            raise CrewError("the home crews %s all work in %s; pass -p NAME to pick one"
                            % (", ".join(here), path))
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def crews_dir_name(path):
    """For a path inside crews_dir(): the crew name it is under (None for the
    crews folder itself or a name that can't be one). False when the path is
    not inside crews_dir() at all."""
    crews = os.path.realpath(crews_dir())
    real = os.path.realpath(os.path.abspath(path))
    if real != crews and not real.startswith(crews.rstrip(os.sep) + os.sep):
        return False
    rest = os.path.relpath(real, crews)
    name = rest.split(os.sep, 1)[0] if rest != "." else ""
    return name if NAME_RE.match(name) else None


def project_in_crews_dir(path):
    """The crew a path inside crews_dir() stands for. Never walks up out of it:
    crews_dir()/NAME means the crew NAME, even after it moved to its repo."""
    name = crews_dir_name(path)
    if not name:
        raise CrewError("%s is inside the home crews folder (%s) but names no crew"
                        % (path, crews_dir()))
    try:
        return load_project_by_name(name)
    except CrewError as e:
        raise CrewError("%s: the home crew %r is gone, and %s" % (path, name, e))


def is_home_crew_dir(path):
    """True for a home crew's own folder, such as ~/.config/rex-crew/crews/NAME."""
    return (os.path.isfile(os.path.join(path, CONFIG_FILE)) and
            os.path.realpath(os.path.dirname(os.path.abspath(path).rstrip(os.sep))) ==
            os.path.realpath(crews_dir()))


def registry_path():
    return os.path.join(state_home(), "projects.json")


def load_registry():
    """name -> {"root", "config"}. An entry (or a whole file) of another shape
    is left out, and so is a "root" or "config" that isn't a string: they
    can't name a crew."""
    reg = read_json(registry_path(), {}) or {}
    if not isinstance(reg, dict):
        return {}
    return {k: {f: x for f, x in v.items() if f not in ("root", "config") or isinstance(x, str)}
            for k, v in reg.items() if isinstance(v, dict)}


def read_project_state(path):
    """A project's state file: an object whose "crew" maps names to records,
    and whose "leader" (when there is one) is a record. Parts of another
    shape are left out (the next save drops them)."""
    st = read_json(path, {}) or {}
    if not isinstance(st, dict):
        st = {}
    crew = st.get("crew")
    st["crew"] = {k: v for k, v in crew.items() if isinstance(v, dict)} \
        if isinstance(crew, dict) else {}
    if "leader" in st and not isinstance(st["leader"], dict):
        del st["leader"]
    return st


def registered_config(entry):
    """The crew.json a registry entry points at, if it still exists."""
    for path in (entry.get("config"), repo_config_path(entry.get("root") or "")):
        if path and os.path.isfile(path):
            return path
    return None


def register(name, root, config_path=None):
    """Record a project's name, root and crew.json. Names are unique across
    home and repo crews."""
    config_path = config_path or repo_config_path(root)
    real = os.path.realpath(config_path)
    home = home_config_path(name)
    if os.path.isfile(home) and os.path.realpath(home) != real:
        raise CrewError("project name %r is already used by the home crew %s; set a "
                        "different \"project\" in %s" % (name, home, config_path))
    reg = load_registry()
    other = reg.get(name)
    if other:
        theirs = registered_config(other)
        if theirs and os.path.realpath(theirs) != real and \
                os.path.realpath(other.get("root", "")) != os.path.realpath(root):
            raise CrewError("project name %r is already used by %s; set a different "
                            "\"project\" in %s" % (name, theirs, config_path))
    entry = {"root": root, "config": config_path}
    if reg.get(name) != entry:
        reg[name] = entry
        write_json(registry_path(), reg)


def validate_config(cfg, path):
    if not isinstance(cfg, dict):
        raise CrewError("%s must hold a JSON object" % path)
    cfg.setdefault("version", 1)
    cfg.setdefault("leader", {"agent": "claude"})
    if not isinstance(cfg["leader"], dict):
        raise CrewError("%s: \"leader\" must be an object" % path)
    cfg.setdefault("crew", [])
    if not isinstance(cfg["crew"], list):
        raise CrewError("%s: \"crew\" must be a list" % path)
    seen = set()
    for m in cfg["crew"]:
        name = m.get("name") if isinstance(m, dict) else None
        if not isinstance(name, str) or not NAME_RE.match(name) or name in RESERVED_NAMES:
            raise CrewError("%s: bad crew name %r (use a-z, 0-9, - and _; not %s)"
                            % (path, name, ", ".join(sorted(RESERVED_NAMES))))
        if name in seen:
            raise CrewError("%s: crew name %r appears twice" % (path, name))
        seen.add(name)
        m.setdefault("agent", "claude")
    defaults = cfg.get("defaults", {})
    if not isinstance(defaults, dict):
        raise CrewError("%s: \"defaults\" must be an object" % path)
    for where, d in [("defaults", defaults), ("leader", cfg["leader"])] + \
            [("crew member %s" % m["name"], m) for m in cfg["crew"]]:
        for key in SETTINGS:
            value = d.get(key)
            if where == "defaults" and key == "model" and isinstance(value, dict):
                if all(isinstance(v, str) and v for v in value.values()):
                    continue
                raise CrewError("%s: defaults' \"model\" maps agents to model names"
                                % path)
            if value is not None and not (isinstance(value, str) and value):
                raise CrewError("%s: %s's %r must be a non-empty string" % (path, where, key))
    line = cfg.get("statusline", {})
    if not isinstance(line, dict):
        raise CrewError("%s: \"statusline\" must be an object" % path)
    if "base" in line and parse_base_mode(line["base"]) is False:
        raise CrewError("%s: statusline's \"base\" is \"show\", \"run\" or false, not %r"
                        % (path, line["base"]))
    return cfg


def cli_name():
    """The rex-crew command as other agents' shells can run it.

    The bare name when the user's PATH finds this script. Claude Code puts a
    plugin's bin/ on PATH for its own tools only, so a copy found there
    doesn't count: other agents get the full path instead.
    """
    me = os.path.realpath(os.path.abspath(__file__))
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or "/.claude/plugins/" in d + "/":
            continue
        cand = os.path.join(d, "rex-crew")
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            if os.path.realpath(cand) == me:
                return "rex-crew"
            break
    return shlex.quote(stable_script(me))


def role_text(value):
    """A member's "role" as text: a list of strings joined with spaces;
    anything else that isn't a string is no role."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return " ".join(value)
    return ""


def read_member_fields(cfg, state):
    """Read the leader's and members' "agent", "cwd" and "role" so that one bad
    field never blocks messaging (the leader, 2026-12-14): an "agent" that
    isn't a non-empty string reads as the agent its pane was started with
    (else "claude"); a "cwd" that isn't a string as none; a "role" as
    role_text(). Only starting that pane refuses (Project.check_startable).
    Changes cfg in place; returns [(dict, key, as written, as read)] so
    save_config() can write what the user wrote."""
    read_as = []
    people = [("leader", cfg["leader"])] + [(m["name"], m) for m in cfg["crew"]]
    for name, d in people:
        agent = d.get("agent", "claude")
        if not (isinstance(agent, str) and agent):
            slot = state.get("leader") if name == "leader" else state["crew"].get(name)
            started = (slot or {}).get("agent")
            read = started if isinstance(started, str) and started else "claude"
            read_as.append((d, "agent", agent, read))
            d["agent"] = read
        if name == "leader":
            continue
        if d.get("cwd") is not None and not isinstance(d["cwd"], str):
            read_as.append((d, "cwd", d["cwd"], None))
            d["cwd"] = None
        if d.get("role") is not None and not isinstance(d["role"], str):
            read_as.append((d, "role", d["role"], role_text(d["role"])))
            d["role"] = role_text(d["role"])
    return read_as


class Project:
    """A crew: a repo crew (ROOT/.rex-crew/crew.json) or a home crew
    (crews/NAME/crew.json in config_home(), whose "root" names the directory
    it works in)."""

    def __init__(self, root=None, config_path=None):
        if config_path is None:
            config_path = repo_config_path(os.path.realpath(root))
        self.config_path = os.path.abspath(config_path)
        self.definition_dir = os.path.dirname(self.config_path)
        self.kind = "repo" if os.path.basename(self.definition_dir) == CONFIG_DIR else "home"
        if not os.path.isfile(self.config_path):
            raise CrewError("%s is missing" % self.config_path)
        self.config = validate_config(read_json(self.config_path) or {}, self.config_path)
        if self.kind == "repo":
            self.root = os.path.realpath(os.path.dirname(self.definition_dir))
            self.name = self.config.get("project") or slugify(os.path.basename(self.root))
            if not isinstance(self.name, str):
                raise CrewError("%s: bad project name %r" % (self.config_path, self.name))
        else:
            self.name = os.path.basename(self.definition_dir)
            if self.config.get("project") not in (None, "", self.name):
                raise CrewError("%s: \"project\" is %r, but a home crew is named after its "
                                "folder (%r)" % (self.config_path, self.config["project"],
                                                 self.name))
            self.root = home_root(self.config)
            if self.root is None:
                raise CrewError("%s: a home crew needs \"root\", the directory it works in"
                                % self.config_path)
        if not NAME_RE.match(self.name):
            raise CrewError("%s: bad project name %r" % (self.config_path, self.name))
        self.state_path = os.path.join(state_home(), "projects", self.name + ".json")
        self.log_path = os.path.join(state_home(), "projects", self.name + ".log.jsonl")
        self.lock_path = os.path.join(state_home(), "projects", self.name + ".lock")
        self.state = read_project_state(self.state_path)
        self.read_as = read_member_fields(self.config, self.state)

    # -- config -----------------------------------------------------------

    def save_config(self):
        """Write crew.json. A member field read_member_fields() read as
        something else is written as the user wrote it, unless a command has
        set it since."""
        people = [self.config.get("leader")] + list(self.config.get("crew") or [])
        put_back = []
        for d, key, raw, read in self.read_as:
            if any(d is p for p in people) and key in d and d[key] == read:
                put_back.append((d, key, read))
                d[key] = raw
        try:
            write_json(self.config_path, self.config)
        finally:
            for d, key, read in put_back:
                d[key] = read

    def set_field(self, d, key, value):
        """Set a member's field on purpose: save_config() writes this value,
        also when it is what a bad one was read as (`add dev --agent claude`
        is how a bad "agent" is repaired)."""
        self.read_as = [r for r in self.read_as if not (r[0] is d and r[1] == key)]
        d[key] = value

    def unusable(self, name):
        """The first field that keeps the leader or a member from being
        started: (key, the value as written), or None."""
        for d, key, raw, read in self.read_as:
            if key in ("agent", "cwd") and \
                    (d.get("name") if d is not self.config.get("leader") else "leader") == name:
                return key, raw
        return None

    def check_startable(self, names):
        """CrewError when one of names (the leader or members about to be
        started in a pane) has an "agent" or "cwd" that can't be used."""
        for name in names:
            bad = self.unusable(name)
            if not bad:
                continue
            who = "leader" if name == "leader" else "crew member %s" % name
            if bad[0] == "agent":
                raise CrewError("%s: %s's \"agent\" must be a non-empty string, not %r"
                                % (self.config_path, who, bad[1]))
            raise CrewError("%s: %s's \"cwd\" must be a string, not %r"
                            % (self.config_path, who, bad[1]))

    def members(self):
        return list(self.config.get("crew") or [])

    def member(self, name):
        for m in self.members():
            if m["name"] == name:
                return m
        return None

    def leader_cfg(self):
        leader = dict(self.config.get("leader") or {})
        leader.setdefault("agent", "claude")
        leader["name"] = "leader"
        return leader

    def preset(self, agent):
        base = dict(AGENT_PRESETS.get(agent) or {})
        # "agents" that isn't an object, or an entry of it that isn't one,
        # defines nothing.
        agents = self.config.get("agents")
        override = agents.get(agent) if isinstance(agents, dict) else None
        if override and isinstance(override, dict):
            base.update(override)
        if not base:
            raise CrewError("unknown agent %r; define it under \"agents\" in %s"
                            % (agent, self.config_path))
        return base

    def leader_ratio(self):
        ratio = (self.config.get("layout") or {}).get("leader_ratio", DEFAULT_LEADER_RATIO)
        try:
            ratio = float(ratio)
        except (TypeError, ValueError):
            ratio = DEFAULT_LEADER_RATIO
        return min(0.9, max(0.1, ratio))

    def cli(self):
        """How agents should call rex-crew for this project.

        Agents may run their tools outside the pane (OpenCode's background
        service) or in a sandbox that can't read rex-crew's state, so the
        project is named by its path rather than looked up from the pane.
        """
        return "%s -p %s" % (cli_name(), shlex.quote(self.selector()))

    @property
    def brief_path(self):
        return os.path.join(self.definition_dir, "brief.md")

    def where(self):
        """Where the crew is defined, for people: "home crew, PATH" or "repo crew, PATH"."""
        return "%s crew, %s" % (self.kind, self.config_path)

    def selector(self):
        """What `-p` takes to find exactly this crew: the root of a repo crew, the
        folder of a home crew (a path, so no registry lookup is needed)."""
        return self.root if self.kind == "repo" else self.definition_dir

    def outbox(self):
        """The root's outbox folder. Older versions queued messages right in it;
        they are still read from there."""
        return os.path.join(self.root, CONFIG_DIR, OUTBOX_DIR)

    def outbox_for(self, sender):
        """Where a sender queues messages: outbox/<project>/ under the root, so
        crews that share a directory never read each other's messages. A
        sandboxed agent can only write inside its own workspace, so a member
        whose cwd is outside the root (an absolute "cwd") uses its own
        directory's .rex-crew/outbox/<project>/."""
        base = self.root
        member = self.member(sender or "")
        if member:
            cwd = self.member_cwd(member)
            if not is_within(cwd, self.root):
                base = cwd
        return os.path.join(base, CONFIG_DIR, OUTBOX_DIR, self.name)

    def outboxes(self):
        """Every folder the relay reads: this project's subfolders, and the
        root's outbox itself for messages queued by older versions."""
        boxes = [self.outbox()]
        for name in ["leader"] + [m["name"] for m in self.members()]:
            box = self.outbox_for(name)
            if box not in boxes:
                boxes.append(box)
        return boxes

    def member_cwd(self, member):
        cwd = member.get("cwd") or "."
        return os.path.normpath(os.path.join(self.root, os.path.expanduser(cwd)))

    # -- state ------------------------------------------------------------

    def save_state(self):
        self.state["root"] = self.root
        self.state["updated_at"] = now_iso()
        write_json(self.state_path, self.state)

    def slot(self, name):
        """The runtime record of the leader or one crew member."""
        if name == "leader":
            return self.state.setdefault("leader", {})
        return self.state["crew"].setdefault(name, {})

    lock_held = False  # True inside lock(): flock on a second open would wait forever

    @contextlib.contextmanager
    def lock(self):
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)
        with open(self.lock_path, "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.lock_held = True
            try:
                # Another process may have changed the state while we waited.
                self.state = read_project_state(self.state_path)
                yield
            finally:
                self.lock_held = False
                fcntl.flock(f, fcntl.LOCK_UN)


def is_within(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def no_such_project(name):
    return CrewError("no project named %r; run `rex-crew projects` to list them" % name)


def project_known(name):
    """True when a project of this name exists: a home crew, or in the registry."""
    if NAME_RE.match(name or "") and os.path.isfile(home_config_path(name)):
        return True
    return name in load_registry()


def load_project_by_name(name):
    if NAME_RE.match(name or "") and os.path.isfile(home_config_path(name)):
        return Project(config_path=home_config_path(name))
    entry = load_registry().get(name)
    if not entry:
        raise no_such_project(name)
    path = registered_config(entry)
    if not path:
        raise CrewError("project %r: %s is missing" % (
            name, entry.get("config") or repo_config_path(entry.get("root") or "?")))
    return Project(config_path=path)


def identify_block(block):
    """Find which project and role a pane belongs to: (project, name) or None."""
    if not block:
        return None
    for name, entry in sorted(load_registry().items()):
        state = read_project_state(os.path.join(state_home(), "projects", name + ".json"))
        if (state.get("leader") or {}).get("block_id") == block:
            return name, "leader"
        for crew, rec in (state.get("crew") or {}).items():
            if rec.get("block_id") == block:
                return name, crew
    return None


def env_identity():
    """(project, name) from REX_CREW_PROJECT and REX_CREW_NAME (name may be None),
    when they can be trusted; else None.

    rex-crew sets them in its panes, but a process started from one passes
    them on: a Rex server started from a crew pane gives them to every pane it
    opens later. So in a Rex pane (REX_BLOCK set) they count only when that
    pane is the same member's; the pane itself decides otherwise. Without
    REX_BLOCK (a sandbox that drops it, a script) they are all there is, and
    the same when rex-crew's state can't be read here (a sandbox that hides
    it): then no pane can be told apart, so the env is the best answer."""
    project = os.environ.get("REX_CREW_PROJECT")
    if not project:
        return None
    name = os.environ.get("REX_CREW_NAME") or None
    block = os.environ.get("REX_BLOCK")
    if block:
        ident = identify_block(block)
        if ident is None and not identity_state_readable():
            return project, name
        if ident is None or ident[0] != project or (name and ident[1] != name):
            return None
    return project, name


def identity_state_readable():
    """False when identify_block() couldn't read what it needs (the registry,
    the projects folder or a project's state) for a reason other than its
    not being there yet."""
    def readable(path, folder=False):
        try:
            if folder:
                os.listdir(path)
            else:
                with open(path, "rb"):
                    pass
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    if not readable(registry_path()) or not readable(os.path.join(state_home(), "projects"),
                                                     folder=True):
        return False
    try:
        names = list(load_registry())
    except CrewError:
        return False
    return all(readable(os.path.join(state_home(), "projects", n + ".json")) for n in names)


def resolve_project(explicit=None):
    """Pick the project from --project, the caller's pane, or the directory."""
    if explicit:
        refuse_non_utf8(("the project's name or path", explicit))
        if os.path.isdir(explicit) or os.sep in explicit:
            if crews_dir_name(explicit) is not False:
                return project_in_crews_dir(explicit)
            path = find_crew_config(explicit)
            if not path:
                raise CrewError(no_crew_message(explicit))
            return Project(config_path=path)
        return load_project_by_name(explicit)
    ident = identify_block(os.environ.get("REX_BLOCK"))
    if ident:
        return load_project_by_name(ident[0])
    env_project = (env_identity() or (None, None))[0]
    known_env = env_project and (env_project in load_registry() or
                                 os.path.isfile(home_config_path(env_project)))
    if crews_dir_name(os.getcwd()) is not False:
        # Never walk up out of the crews folder. A folder there that names no
        # crew falls back to the pane's project before it is an error.
        try:
            return project_in_crews_dir(os.getcwd())
        except CrewError:
            if known_env:
                return load_project_by_name(env_project)
            raise
    path = find_crew_config(os.getcwd())
    if path:
        return Project(config_path=path)
    if known_env:
        return load_project_by_name(env_project)
    raise CrewError("no rex-crew project here: run `rex-crew init` in the directory the "
                    "crew works in, or pass --project NAME")


def reload_project(project):
    """The same crew read again, wherever it lives now (`move` changes the path)."""
    if os.path.isfile(project.config_path):
        return Project(config_path=project.config_path)
    return load_project_by_name(project.name)


def no_crew_message(path):
    return ("no crew for %s: no %s/%s in or above it, and no home crew (%s) whose \"root\" "
            "is it or a directory above it" % (path, CONFIG_DIR, CONFIG_FILE, crews_dir()))


def caller_identity(project):
    """'leader', a crew name, or 'user' for the pane running this command."""
    block = os.environ.get("REX_BLOCK")
    if block:
        if project.slot("leader").get("block_id") == block:
            return "leader"
        for name, rec in project.state["crew"].items():
            if rec.get("block_id") == block:
                return name
    env = env_identity()
    if env and env[1] and env[0] == project.name:
        return env[1]
    return "user"


# ---------------------------------------------------------------------------
# Agent commands and sessions


SETTINGS = ("effort", "model")


def member_setting(project, member, key):
    """(value, source) of a member's effort or model: its own, else the crew's
    default ("defaults" applies to crew members, not the leader), else (None, None)."""
    if member.get(key):
        return member[key], "own"
    if member["name"] != "leader":
        if key == "model":
            value = default_model(project, member["agent"])
        else:
            value = (project.config.get("defaults") or {}).get(key)
        if value:
            return value, "crew default"
    return None, None


def default_models(project):
    """The crew's default model per agent. Model names belong to one agent, so
    "defaults": {"model": {"claude": "opus", "codex": "gpt-6"}}. A plain string
    (from before) counts for the leader's agent only."""
    value = (project.config.get("defaults") or {}).get("model")
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value:
        return {project.leader_cfg()["agent"]: value}
    return {}


def default_model(project, agent):
    return default_models(project).get(agent)


def str_list(value):
    """A list's strings; [] for anything that isn't a list. A preset's argv,
    levels and flags and a member's "args" come from crew.json: what has
    another shape there counts as not given."""
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def uses_placeholder(preset, key):
    token = "{%s}" % key
    return any(token in a for k in ("start", "resume", "resume_last")
               for a in str_list(preset.get(k)))


def effort_levels(preset):
    """The effort levels an agent takes; [] when it takes any."""
    return str_list(preset.get("efforts"))


def setting_supported(preset, key):
    return preset.get(key + "_args") is not None or uses_placeholder(preset, key)


def raw_setting_args(preset, member, key):
    """Raw "args" that already set this (such as --effort medium)."""
    flags = str_list(preset.get(key + "_flags"))
    return [a for a in str_list(member.get("args"))
            if any(a == f or a.startswith(f + "=") for f in flags)]


def check_setting(project, agent, key, value):
    """Refuse an effort the agent doesn't accept; a note when it ignores it."""
    preset = project.preset(agent)
    if not setting_supported(preset, key):
        return "%s has no %s option; it is ignored for this agent" % (agent, key)
    levels = effort_levels(preset) if key == "effort" else None
    if levels and value not in levels:
        raise CrewError("%s takes effort %s, not %r" % (agent, ", ".join(levels), value))
    return None


def setting_args(project, member, preset):
    """The argv for a member's effort and model, by the agent's preset. A
    problem is warned about once and the setting left out, so the agent still
    starts: an unknown level, a raw arg that sets it too (that one wins), or an
    agent without the option (warned only when the member sets it itself)."""
    out = []
    for key in SETTINGS:
        value, source = member_setting(project, member, key)
        if not value:
            continue
        who = "%s/%s" % (project.name, member["name"])
        template = preset.get(key + "_args")
        if template is None:
            if not uses_placeholder(preset, key) and source == "own":
                warn_once("%s: %s has no %s option; %r is ignored"
                          % (who, member["agent"], key, value))
            continue
        levels = effort_levels(preset) if key == "effort" else None
        if levels and value not in levels:
            warn_once("%s: %s takes effort %s, not %r; started without it"
                      % (who, member["agent"], ", ".join(levels), value))
            continue
        raw = raw_setting_args(preset, member, key)
        if raw:
            warn_once("%s: \"args\" sets the %s too (%s); using that and not %s %r. "
                      "Remove it from args to use the setting"
                      % (who, key, " ".join(raw), key, value))
            continue
        out += fill(template, {key: value})
    return out


def tilde(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def agent_family(project, member):
    """Which agent program a member runs (claude, codex, opencode), for reading
    its own settings; None for anything else."""
    preset = known_preset(project, member["agent"]) or {}
    start = preset.get("start")
    program = start[0] if isinstance(start, list) and start and isinstance(start[0], str) else ""
    for name in [member["agent"], os.path.basename(program)]:
        for family in ("claude", "codex", "opencode"):
            if name == family or name.startswith(family + "-"):
                return family
    return None


def read_settings_file(path):
    try:
        data = read_json(path, None)
    except (CrewError, ValueError):  # not JSON, or not UTF-8: no setting from it
        return None
    return data if isinstance(data, dict) else None


CODEX_TOP_KEY_RE = r'^\s*%s\s*=\s*"([^"]*)"\s*(?:#.*)?$'


def codex_top_setting(path, key):
    """A top-level string key of Codex's config.toml (before any [table])."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except (OSError, ValueError):
        return None
    for line in text.splitlines():
        if line.strip().startswith("["):
            break
        m = re.match(CODEX_TOP_KEY_RE % re.escape(key), line)
        if m and m.group(1):
            return m.group(1)
    return None


def agent_own_default(project, member, key):
    """(value, where) the agent itself falls back to when rex-crew passes no
    effort or model: Claude Code's settings files (the member's folder's
    .claude/settings.local.json, then .claude/settings.json, then the user's),
    Codex's config.toml, OpenCode's config. (None, None) when none sets it."""
    family = agent_family(project, member)
    if family == "claude":
        field = {"effort": "effortLevel", "model": "model"}[key]
        cwd = project.member_cwd(member)
        user_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        for path in (os.path.join(cwd, ".claude", "settings.local.json"),
                     os.path.join(cwd, ".claude", "settings.json"),
                     os.path.join(user_dir, "settings.json")):
            value = (read_settings_file(path) or {}).get(field)
            if isinstance(value, str) and value:
                return value, tilde(path)
    elif family == "codex":
        field = {"effort": "model_reasoning_effort", "model": "model"}[key]
        path = os.path.join(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"),
                            "config.toml")
        value = codex_top_setting(path, field)
        if value:
            return value, tilde(path)
    elif family == "opencode" and key == "model":
        xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        for name in ("opencode.json", "config.json"):
            path = os.path.join(xdg, "opencode", name)
            value = (read_settings_file(path) or {}).get("model")
            if isinstance(value, str) and value:
                return value, tilde(path)
    return None, None


def effective_setting(project, member, key):
    """(value, source, where) of what a member's agent runs with: source is
    "member" (or "leader"), "defaults", "user default" (where = the agent's
    own settings file), "agent default" (value None: the agent's built-in),
    "plain shell" (value None: no agent runs there to take one) or "not taken"
    (value None: the agent has no such option, as OpenCode has no effort)."""
    preset = known_preset(project, member["agent"])
    if preset is not None and preset.get("start") is None:
        return None, "plain shell", None
    if preset is not None and not setting_supported(preset, key):
        return None, "not taken", None  # the agent has no such option
    value, source = member_setting(project, member, key)
    if value:
        if source == "own":
            return value, "leader" if member["name"] == "leader" else "member", None
        return value, "defaults", None
    value, where = agent_own_default(project, member, key)
    if value:
        return value, "user default", where
    return None, "agent default", None


def setting_text(value, source, where):
    if not value:
        return "-"
    if source == "user default":
        return "%s (from %s)" % (value, where)
    return "%s (%s)" % (value, source)


def settings_summary(project):
    """Lines with each pane's effective effort and model, and where each comes
    from, the agent's own settings included (an effort nobody set in the crew
    may be xhigh from ~/.claude/settings.json)."""
    lines = []
    for member in [project.leader_cfg()] + project.members():
        # An agent nobody defined must not stop `config` or `set` from showing
        # the rest; it can't start anyway, and `up` says so.
        preset = known_preset(project, member["agent"])
        parts = []
        for key in SETTINGS:
            if preset is not None and preset.get("start") is None:
                parts.append("%s -" % key)  # a plain shell: nothing to pass it to
                continue
            value, source = member_setting(project, member, key)
            if not value:
                own, where = agent_own_default(project, member, key)
                parts.append("%s %s (from %s)" % (key, own, where) if own else "%s -" % key)
                continue
            text = "%s %s" % (key, value)
            if source == "crew default":
                text += " (crew default)"
            if preset is None:
                text += " (agent not defined)"
            elif not setting_supported(preset, key):
                text += " (ignored by %s)" % member["agent"]
            elif raw_setting_args(preset, member, key):
                text += " (overridden by args)"
            parts.append(text)
        lines.append("%-12s %-9s %s" % (member["name"], member["agent"], ", ".join(parts)))
    return lines


def claude_settings(member):
    """The --settings JSON for a Claude Code pane. Crew members start without
    prompt suggestions, which cost tokens nobody reads; the leader keeps them."""
    settings = {"statusLine": claude_statusline_setting()}
    if member["name"] != "leader":
        settings["promptSuggestionEnabled"] = False
    return json.dumps(settings, separators=(",", ":"))


def session_values(project, member, session=None):
    return {
        "project": project.name,
        "name": member["name"],
        "session": session or "",
        "root": project.root,
        "cwd": project.member_cwd(member),
        "claude_settings": claude_settings(member),
        "opencode_cli_config": opencode_cli_config(),
        "effort": member_setting(project, member, "effort")[0] or "",
        "model": member_setting(project, member, "model")[0] or "",
    }


def initial_prompt(project, member):
    template = LEADER_PROMPT if member["name"] == "leader" else CREW_PROMPT
    return template.format(project=project.name, name=member["name"], cli=project.cli())


def start_argv(project, member, session=None, prompt=True):
    preset = project.preset(member["agent"])
    base = preset.get("start")
    if not base:
        return None
    values = session_values(project, member, session)
    argv = fill(base, values) + fill(preset.get("statusline") or [], values) + \
        setting_args(project, member, preset) + list(member.get("args") or [])
    style = preset.get("prompt", "positional")
    if prompt and style != "none":
        text = initial_prompt(project, member)
        argv += [text] if style == "positional" else [style, text]
    return argv


def resume_argv(project, member, session):
    preset = project.preset(member["agent"])
    values = session_values(project, member, session)
    extra = fill(preset.get("statusline") or [], values) + \
        setting_args(project, member, preset) + list(member.get("args") or [])
    if session and preset.get("resume"):
        return fill(preset["resume"], values) + extra
    if preset.get("resume_last"):
        return fill(preset["resume_last"], values) + extra
    return None


def new_assigned_session(preset):
    return (preset.get("session_prefix") or "rc") + token(12)


def session_from_command(command, flag):
    if not command:
        return None
    for i, arg in enumerate(command[:-1]):
        if arg == flag:
            return command[i + 1]
    return None


def codex_sessions_dir():
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    return os.path.join(home, "sessions")


def find_codex_session(cwd, since, taken):
    """The first Codex rollout started in cwd at or after `since`."""
    since_dt = parse_iso(since)
    if not since_dt:
        return None
    base = codex_sessions_dir()
    days = {since_dt.date(), utc_now().date(),
            datetime.datetime.fromtimestamp(wall()).date()}
    files = []
    for day in days:
        pattern = os.path.join(base, "%04d" % day.year, "%02d" % day.month,
                               "%02d" % day.day, "rollout-*.jsonl")
        files.extend(glob.glob(pattern))
    best = None
    for path in set(files):
        try:
            if os.path.getmtime(path) < since_dt.timestamp() - 5:
                continue
            with open(path) as f:
                meta = json_loads(f.readline())
        except (OSError, ValueError):
            continue
        payload = meta.get("payload") or {}
        sid = payload.get("id") or payload.get("session_id")
        if meta.get("type") != "session_meta" or not sid or sid in taken:
            continue
        if os.path.realpath(payload.get("cwd") or "") != os.path.realpath(cwd):
            continue
        started = payload.get("timestamp") or ""
        if best is None or started < best[0]:
            best = (started, sid)
    return best[1] if best else None


def learn_session(rex, project, member, slot, proc):
    """Record the agent session running in a pane, so it can be resumed."""
    if not slot.get("block_id") or is_shell_process(proc):
        return False
    preset = project.preset(member["agent"])
    kind = preset.get("session")
    found = None
    if kind == "reported":
        found = session_from_command(rex.resume_command(slot["block_id"]),
                                     preset.get("session_flag", "--resume"))
    elif kind == "codex":
        taken = {r.get("session") for n, r in project.state["crew"].items()
                 if n != member["name"] and r.get("session")}
        lead = project.slot("leader")
        if member["name"] != "leader" and lead.get("session"):
            taken.add(lead["session"])
        if not slot.get("session"):
            found = find_codex_session(project.member_cwd(member),
                                       slot.get("started_at"), taken)
    if found and found != slot.get("session"):
        slot["session"] = found
        return True
    return False


# ---------------------------------------------------------------------------
# Layout


def block_node(label, cwd, env):
    return {"block": {"flavor": TERMINAL_FLAVOR, "label": label,
                      "options": {"cwd": cwd, "env": env}}}


def split_node(direction, before, after, ratio):
    return {"split": {"direction": direction, "ratio": round(ratio, 4),
                      "before": before, "after": after}}


def stack(nodes):
    """Stack nodes top to bottom in equal parts."""
    if len(nodes) == 1:
        return nodes[0]
    return split_node("vertical", nodes[0], stack(nodes[1:]), 1.0 / len(nodes))


def crew_area(nodes):
    """One column of up to MAX_STACK panes, or two side by side."""
    if len(nodes) <= MAX_STACK:
        return stack(nodes)
    half = (len(nodes) + 1) // 2
    return split_node("horizontal", stack(nodes[:half]), stack(nodes[half:]), 0.5)


def pane_env(project, name):
    env = {"REX_CREW_PROJECT": project.name, "REX_CREW_NAME": name}
    for var in ("REX_CREW_HOME", "REX_CREW_CONFIG_HOME"):
        if os.environ.get(var):
            env[var] = os.environ[var]
    member = project.leader_cfg() if name == "leader" else project.member(name)
    if member:
        values = session_values(project, member)
        try:
            preset_env = project.preset(member["agent"]).get("env") or {}
        except CrewError:
            preset_env = {}
        for key, value in preset_env.items():
            filled = fill([value], values)[0]
            if filled:
                env[key] = filled
    return env


def opencode_cli_config():
    """OpenCode TUI config that loads rex-crew's status line plugin, or "" without it."""
    plugin = os.path.join(package_root(), "rex", "opencode")
    if not os.path.isfile(os.path.join(plugin, "tui.tsx")):
        return ""
    return json.dumps({"plugins": [{"package": plugin,
                                    "options": {"cli": stable_script()}}]},
                      separators=(",", ":"))


def crew_nodes(project, members):
    project.check_startable([m["name"] for m in members])  # before any pane opens
    return [block_node(m["name"], project.member_cwd(m), pane_env(project, m["name"]))
            for m in members]


# ---------------------------------------------------------------------------
# Crew operations


class World:
    """What Rex has right now, looked up once per command."""

    def __init__(self, rex):
        self.rex = rex
        self.blocks = rex.blocks_index()
        self._proc = {}

    def alive(self, block):
        # A pane id that isn't text (a state file changed by hand) is no pane.
        return isinstance(block, str) and bool(block) and block in self.blocks

    def proc(self, block):
        if block not in self._proc:
            self._proc[block] = self.rex.process(block) if self.alive(block) else None
        return self._proc[block]

    def forget(self, block):
        self._proc.pop(block, None)


def project_window(project, world):
    """The window that holds the project's panes, as (session_id, window_id)."""
    lead = project.slot("leader").get("block_id")
    if world.alive(lead):
        b = world.blocks[lead]
        return b["session_id"], b["window_id"]
    counts = {}
    for rec in project.state["crew"].values():
        b = rec.get("block_id")
        if world.alive(b):
            key = (world.blocks[b]["session_id"], world.blocks[b]["window_id"])
            counts[key] = counts.get(key, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0]
    return None


def launch(rex, project, member, slot, fresh=False):
    """Type the agent's start or resume command at the pane's shell prompt."""
    project.check_startable([member["name"]])
    argv = agent_argv(project, member, slot, fresh=fresh)
    if not argv:
        return None  # a plain shell pane
    # An agent that just exited can leave stray input (such as a key release
    # report) on the shell's line: clear the line before typing.
    rex.key(slot["block_id"], "ctrl+e")
    rex.key(slot["block_id"], "ctrl+u")
    rex.type_text(slot["block_id"], shell_join(argv))
    rex.key(slot["block_id"], "enter")
    return argv


def agent_argv(project, member, slot, fresh=False):
    """The start or resume command for a member; records what it chose in slot."""
    preset = project.preset(member["agent"])
    if not preset.get("start"):
        return None
    argv = None
    # "Resume the latest session" is only for a member that ran before and whose
    # session ID wasn't learned; a new member starts a new session.
    if slot.get("agent") and slot["agent"] != member["agent"]:
        fresh = True  # the session there is another agent's (a re-crew changed it)
    if not fresh and (slot.get("session") or
                      (preset.get("resume_last") and slot.get("started_at"))):
        argv = resume_argv(project, member, slot.get("session"))
    if argv is None:
        session = None
        if preset.get("session") == "assigned":
            session = new_assigned_session(preset)
            slot["session"] = session
        else:
            slot.pop("session", None)
        argv = start_argv(project, member, session=session)
        if preset.get("rename"):
            queue_control(project, member["name"],
                          fill([preset["rename"]], session_values(project, member))[0])
    slot["agent"] = member["agent"]
    slot["started_at"] = now_iso()
    # What it runs with, so `status` can tell a changed setting that waits for
    # a restart (a leader's effort after a re-crew, say).
    slot["launched"] = {key: effective_setting(project, member, key)[0] for key in SETTINGS}
    return argv


def create_window(rex, project, session_id, members, focus=True):
    leader = project.leader_cfg()
    lead_node = block_node("leader", project.root, pane_env(project, "leader"))
    if members:
        layout = split_node("horizontal", lead_node, crew_area(crew_nodes(project, members)),
                            project.leader_ratio())
    else:
        layout = lead_node
    res = rex.api("session.new_window", {"window_label": project.name, "layout": layout,
                                         "focus": focus}, session=session_id)
    blocks = res.get("block_ids") or []
    project.state["session_id"] = session_id
    project.state["window_id"] = res.get("window_id")
    project.slot("leader").update({"block_id": blocks[0], "agent": leader["agent"]})
    for m, b in zip(members, blocks[1:]):
        project.slot(m["name"]).update({"block_id": b, "agent": m["agent"]})
    return res.get("window_id")


def add_crew_panes(rex, project, world, session_id, window_id, missing):
    """Split new crew panes into the project's window (window_id)."""
    if not missing:
        return
    lead = project.slot("leader").get("block_id")
    # Only panes in that window can anchor the split. A crew pane left in
    # another tab (one that wouldn't close) isn't in this session's window,
    # and splitting next to it would fail.
    existing = [project.slot(m["name"]).get("block_id") for m in project.members()
                if world.alive(project.slot(m["name"]).get("block_id"))
                and world.blocks[project.slot(m["name"])["block_id"]].get("window_id") == window_id]
    if existing:
        anchor, direction, ratio = existing[-1], "vertical", 1.0 / (len(missing) + 1)
        layout = stack(crew_nodes(project, missing))
    elif world.alive(lead):
        anchor, direction, ratio = lead, "horizontal", project.leader_ratio()
        layout = crew_area(crew_nodes(project, missing))
    else:
        raise CrewError("no pane of project %r is open to split" % project.name)
    res = rex.api("session.new_split", {"anchor_id": anchor, "direction": direction,
                                        "side": "after", "ratio": round(ratio, 4),
                                        "layout": layout}, session=session_id)
    for m, b in zip(missing, res.get("block_ids") or []):
        project.slot(m["name"]).update({"block_id": b, "agent": m["agent"]})
        world.blocks[b] = {"session_id": session_id, "window_id": world.blocks[anchor]["window_id"],
                           "label": m["name"]}


def heal(rex, project, world, include_leader=True, fresh=False):
    """Start the agent in every project pane that only runs a shell."""
    started = []
    members = ([project.leader_cfg()] if include_leader else []) + project.members()
    shells = []
    for m in members:
        block = project.slot(m["name"]).get("block_id")
        if world.alive(block):
            proc = world.proc(block)
            if proc is not None and is_shell_process(proc):
                shells.append(m)
    project.check_startable([m["name"] for m in shells])  # before any is started
    for m in shells:
        slot = project.slot(m["name"])
        block = slot.get("block_id")
        argv = launch(rex, project, m, slot, fresh=fresh)
        if argv:
            started.append((m["name"], argv))
            world.forget(block)
    return started


def sync_sessions(rex, project, world):
    changed = False
    for m in [project.leader_cfg()] + project.members():
        slot = project.slot(m["name"])
        if world.alive(slot.get("block_id")):
            changed |= learn_session(rex, project, m, slot, world.proc(slot["block_id"]))
    return changed


def label_panes(rex, project, world):
    for m in [project.leader_cfg()] + project.members():
        b = project.slot(m["name"]).get("block_id")
        if world.alive(b) and world.blocks[b].get("label") != m["name"]:
            rex.api("session.set_block_label", {"block_id": b, "label": m["name"]},
                    session=b, check=False)


def focus(rex, session_id, window_id, client=None):
    rex.api("session.focus_window", {"window_id": window_id}, session=session_id, check=False)
    if client:
        rex.run(["-C", client, "do", "session.select", "session_id=" + session_id,
                 "window_id=" + window_id], check=False)


# ---------------------------------------------------------------------------
# Messages


def log_message(project, entry):
    os.makedirs(os.path.dirname(project.log_path), exist_ok=True)
    with open(project.log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_log(project):
    """The log's entries, oldest first. A line that isn't a JSON object (cut
    short by a crash, not UTF-8) is left out."""
    entries = []
    try:
        with open(project.log_path, "rb") as f:
            for line in f:
                try:
                    entry = json_loads(line.decode("utf-8")) if line.strip() else None
                except ValueError:  # not JSON, or not UTF-8 (UnicodeDecodeError)
                    continue
                if isinstance(entry, dict):
                    entries.append(entry)
    except FileNotFoundError:
        pass
    return entries


def rewrite_log(project, entries):
    os.makedirs(os.path.dirname(project.log_path), exist_ok=True)
    tmp = project.log_path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    os.replace(tmp, project.log_path)


def target_agent(project, target):
    if target == "leader":
        return project.leader_cfg()["agent"]
    member = project.member(target)
    return member["agent"] if member else None


def is_plain_shell(project, target):
    agent = target_agent(project, target)
    return agent is not None and project.preset(agent).get("start") is None


def format_message(project, sender, target, text):
    if is_plain_shell(project, target):
        return text.strip()  # a plain shell pane runs the text as a command
    body = "[from %s] %s" % (sender, text.strip())
    if target == "leader":
        return body
    cli = project.cli()
    if sender in ("leader", "user"):
        hint = 'When done or blocked, run: %s report --from %s "<summary>"' % (cli, target)
    else:
        hint = 'Reply with: %s send --from %s %s "<message>"' % (cli, target, sender)
    return body + "\n(" + hint + ")"


def submit_delay(preset):
    """Seconds between pasting a message and pressing Enter. A "submit_delay"
    that isn't a number of seconds, 0 or more, counts as the default (it was
    a traceback after the paste, with Enter never pressed)."""
    try:
        delay = float(preset.get("submit_delay", 0.5))
    except (TypeError, ValueError, OverflowError):
        return 0.5
    return delay if 0 <= delay < float("inf") else 0.5


def try_deliver(rex, project, world, target, text, force=False, allow_shell=True):
    """Deliver one message. Returns (delivered, reason)."""
    agent = target_agent(project, target)
    if agent is None:
        return False, "no crew member named %r" % target
    block = project.slot(target).get("block_id")
    if not world.alive(block):
        return False, "pane is not open (run `rex-crew open`)"
    if project.preset(agent).get("start") is None:
        if not allow_shell:
            return False, "a plain shell pane only takes commands from the leader or the user"
        rex.type_text(block, text)
        rex.key(block, "enter")
        return True, None
    proc = world.proc(block)
    if proc is None or is_shell_process(proc):
        return False, ("agent is not running in the pane (run `rex-crew open` or "
                       "`rex-crew restart %s`)" % target)
    if not force:
        st = rex.program_state(block, project.slot(target).get("session"))
        if st and st.get("state") == "blocked":
            return False, "agent is waiting on the user (%s)" % (st.get("msg") or "blocked")
        if not st and project.preset(agent).get("status_required"):
            return False, "agent isn't ready yet (it may be asking you something in its pane)"
    rex.paste(block, text)
    nap(submit_delay(project.preset(agent)))
    rex.key(block, "enter")
    return True, None


def queue_control(project, target, text):
    """Queue a command for an agent's own prompt, typed in once the agent is idle."""
    entries = [e for e in read_log(project)
               if not (e.get("control") and e["to"] == target and e.get("status") == "pending")]
    entries.append({"id": token(4), "at": now_iso(), "from": "rex-crew",
                    "to": target, "text": text, "status": "pending", "control": True})
    rewrite_log(project, entries)


def deliver_control(rex, project, world, target, text):
    """Type a queued agent command, once the agent has finished its turn."""
    block = project.slot(target).get("block_id")
    if not world.alive(block):
        return False, "pane is not open"
    proc = world.proc(block)
    if proc is None or is_shell_process(proc):
        return False, "agent is not running in the pane"
    st = rex.program_state(block, project.slot(target).get("session"))
    if not st or st.get("state") not in ("idle", "done"):
        return False, "waiting for the agent to finish its turn"
    rex.type_text(block, text)  # typed, not pasted: a pasted slash command is plain text
    nap(0.3)
    rex.key(block, "enter")
    return True, None


def flush_pending(rex, project, world):
    """Retry messages that could not be delivered earlier, oldest first."""
    entries = migrate_log_to_mail(project)
    pending = [e for e in entries if e.get("status") == "pending"]
    if not pending:
        return 0
    delivered = 0
    stuck = set()
    for e in pending:
        if not isinstance(e.get("to"), str) or not isinstance(e.get("text"), str):
            continue  # not an entry rex-crew wrote: left as it is (it was a traceback)
        if e["to"] in stuck:
            continue
        if e.get("control"):
            ok, reason = deliver_control(rex, project, world, e["to"], e["text"])
        else:
            ok, reason = try_deliver(rex, project, world, e["to"], e["text"],
                                     allow_shell=e.get("via") != "outbox")
        if ok:
            e["status"] = "delivered"
            e["delivered_at"] = now_iso()
            delivered += 1
        else:
            e["reason"] = reason
            if not e.get("control"):  # an agent command doesn't hold up messages
                stuck.add(e["to"])
    rewrite_log(project, entries)
    return delivered


def write_outbox(project, sender, targets, text):
    """Leave messages in the project for the relay to deliver.

    Agents that can't reach Rex (a sandbox, or tools that run outside the
    pane) can still write inside the project they work on.
    """
    box = project.outbox_for(sender)
    os.makedirs(box, exist_ok=True)
    ignore_outbox(box)
    for target in targets:
        entry = {"id": token(4), "at": now_iso(), "from": sender, "to": target,
                 "text": text.strip()}
        name = "%020d-%s.json" % (wall() * 1e6, entry["id"])
        tmp = os.path.join(box, ".%s.tmp" % name)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(entry, f, ensure_ascii=False)
            os.replace(tmp, os.path.join(box, name))
        except BaseException:
            try:
                os.remove(tmp)  # no half-written file left for a later run to find
            except OSError:
                pass
            raise


OUTBOX_ONLY_IGNORE = "# rex-crew's message outbox; nothing here belongs in git\n*\n"
REPO_CREW_IGNORE = "# Messages waiting for the rex-crew relay\n%s/\n" % OUTBOX_DIR


def ignore_outbox(box):
    """Keep an outbox out of git. A repo crew's .rex-crew/.gitignore (from
    init) already does; for any other .rex-crew folder rex-crew made only for
    the outbox, ignore all of it."""
    folder = os.path.dirname(os.path.dirname(box))  # .rex-crew/ of .rex-crew/outbox/NAME
    ignore = os.path.join(folder, ".gitignore")
    if os.path.exists(ignore) or os.path.isfile(os.path.join(folder, CONFIG_FILE)):
        return
    try:
        with open(ignore, "w") as f:
            f.write(OUTBOX_ONLY_IGNORE)
    except OSError:
        pass


def outbox_files(project):
    """Every queued message file of the project, as full paths, oldest first."""
    found = []
    for box in project.outboxes():
        try:
            names = os.listdir(box)
        except OSError:
            continue
        found += [os.path.join(box, n) for n in names
                  if n.endswith(".json") and not n.startswith(".")]
    return sorted(found, key=os.path.basename)


def process_outbox(rex, project, world):
    """Deliver messages that agents left in the project's outbox."""
    delivered = 0
    stuck = set()
    for path in outbox_files(project):
        try:
            msg = read_json(path) or {}
        except CrewError:
            msg = {}
        sender, target, text = msg.get("from"), msg.get("to"), (msg.get("text") or "").strip()
        entry = {"id": msg.get("id") or token(4), "at": msg.get("at") or now_iso(),
                 "from": sender, "to": target, "via": "outbox"}
        problem = None
        removed = project.state.get("recrew_removed") or {}
        known = sender == "leader" or project.member(sender or "") is not None
        if not text:
            problem = "empty or unreadable message"
        elif not known and not (sender in removed and target == "leader"):
            problem = ("%s left the crew (re-crew); only its reports to the leader are taken"
                       % sender if sender in removed else "unknown sender %r" % sender)
        elif target == "leader":
            # A member a re-crew removed may still be finishing: its report is
            # signed as such.
            mail_message(project, sender if known else "%s (removed)" % sender, text,
                         sent_at=msg.get("at"), via="outbox",
                         src="outbox:%s" % (msg.get("id") or os.path.basename(path)))
            os.remove(path)
            delivered += 1
            continue
        elif target_agent(project, target or "") is None and target in removed:
            entry.update({"text": text, "status": "orphaned",
                          "reason": "%s left the crew (re-crew); not delivered" % target})
            log_message(project, entry)
            os.remove(path)
            continue
        elif target_agent(project, target or "") is None:
            problem = "unknown recipient %r" % target
        elif is_plain_shell(project, target):
            problem = "a plain shell pane only takes commands from the leader or the user"
        if problem:
            entry.update({"text": text, "status": "rejected", "reason": problem})
            log_message(project, entry)
            os.remove(path)
            continue
        if target in stuck:
            continue
        entry["text"] = format_message(project, sender, target, text)
        ok, reason = try_deliver(rex, project, world, target, entry["text"], allow_shell=False)
        if not ok:
            stuck.add(target)
            continue
        entry.update({"status": "delivered", "delivered_at": now_iso()})
        log_message(project, entry)
        os.remove(path)
        delivered += 1
    return delivered


def send_message(project, sender, targets, text, force=False):
    """Deliver now if Rex is reachable; otherwise queue in the project outbox.
    A message to the leader goes to its mailbox instead (see mail_message).

    Returns (target, status, reason) tuples, where status is "delivered",
    "mailed" (reason: its mailbox number), "pending" (kept in the log and
    retried) or "outbox".
    """
    results = {}
    direct = [t for t in targets if t != "leader"]
    if "leader" in targets:
        try:
            # Under the project lock, like every change to the message log;
            # reports an older rex-crew left pending go in first, as they came first.
            with project.lock():
                migrate_log_to_mail(project)
                msg = mail_message(project, sender, text, src="send:" + token(16))
            results["leader"] = ("leader", "mailed", "#%d" % msg["seq"])
        except OSError:
            # Nothing was filed (mail_message raises only then): the state
            # folder isn't writable here, so the outbox takes it.
            direct.append("leader")
    try:
        rex = Rex()
        world = World(rex)
    except CrewError as e:
        if direct:
            try:
                write_outbox(project, sender, direct, text)
            except OSError as oe:
                raise CrewError("Rex is out of reach (%s) and %s is not writable (%s)"
                                % (e, project.outbox_for(sender), oe))
        for t in direct:
            results[t] = (t, "outbox", "Rex is out of reach from here; the project's relay "
                          "delivers it from %s" % project.outbox_for(sender))
        if results.get("leader", ("", ""))[1] == "mailed":
            ensure_relay(project)  # it tells the leader
        return [results[t] for t in targets]
    with project.lock():
        try:
            flush_pending(rex, project, world)
        except (CrewError, OSError) as e:
            if results.get("leader", ("", ""))[1] != "mailed":
                raise
            # The leader's copy is filed: failing now would make a retry file
            # it twice. The older messages wait for the relay.
            print("rex-crew: warning: older pending messages weren't retried (%s); the "
                  "relay tries again" % e, file=sys.stderr)
        for target in direct:
            if target == "leader":  # the mailbox wasn't writable
                write_outbox(project, sender, [target], text)
                results[target] = (target, "outbox", "the leader's mailbox isn't writable "
                                   "from here; the relay files it from %s"
                                   % project.outbox_for(sender))
                continue
            body = format_message(project, sender, target, text)
            ok, reason = try_deliver(rex, project, world, target, body, force=force)
            entry = {"id": token(4), "at": now_iso(), "from": sender,
                     "to": target, "text": body,
                     "status": "delivered" if ok else "pending"}
            if reason:
                entry["reason"] = reason
            log_message(project, entry)
            results[target] = (target, entry["status"], reason)
        if results.get("leader", ("", ""))[1] == "mailed":
            try:
                notify_leader(rex, project, world)
            except (CrewError, OSError) as e:
                # It is filed; a failure here must not look like a failed
                # send (a retry would file it twice). The relay tries again.
                print("rex-crew: warning: the leader wasn't told about its mail yet (%s); "
                      "the relay tries again" % e, file=sys.stderr)
    ensure_relay(project)
    return [results[t] for t in targets]


# ---------------------------------------------------------------------------
# The leader's mailbox
#
# Messages to the leader (reports, `send leader`, outbox messages) are not
# typed into its prompt: they could land out of order or in the middle of its
# turn. They are kept, in order of arrival, in the project's mailbox
# (state_home/projects/NAME.mail.jsonl, one JSON line per message, numbered
# under the mailbox lock). When the leader is idle with unread mail, the relay
# types one line, "[mail] 3 new from dev, reviewer: run `rex-crew mail next`",
# and the leader reads them one at a time with `rex-crew mail next`.
#
# Notices: one per batch. After a notice, another one comes when the leader
# has read something since, or when new mail arrived and the leader has already
# seen the last notice (its turn started after it). If it read nothing, the
# same notice comes again after 2, 5, then every 10 minutes (a notice it saw
# but let be, or one that got lost). Never while the leader is busy, blocked
# or failed; a leader agent that reports no state gets them when idle or not.

MAIL_TAIL_CHUNK = 8192
MAIL_SRC_SCAN = 1 << 20    # bytes from the end searched for a message's source id


def mail_path(project):
    return os.path.join(state_home(), "projects", project.name + ".mail.jsonl")


def mail_state_path(project):
    return os.path.join(state_home(), "projects", project.name + ".mail.json")


@contextlib.contextmanager
def mail_lock(project):
    """The mailbox's own lock. Taken alone or inside project.lock(), never
    the other way around."""
    path = os.path.join(state_home(), "projects", project.name + ".mail.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def is_whole(v):
    """An int as JSON has it (a bool is not one)."""
    return isinstance(v, int) and not isinstance(v, bool)


def parse_mail_line(line):
    """A mailbox line's message, or None for a line cut short by a crash (or
    any line that isn't an object with a whole-number "seq")."""
    try:
        msg = json_loads(line.decode("utf-8") if isinstance(line, bytes) else line)
    except (ValueError, UnicodeDecodeError):
        return None
    return msg if isinstance(msg, dict) and is_whole(msg.get("seq")) else None


def last_mail_seq(project):
    """The number of the newest message, 0 for an empty mailbox. Reads the
    file from its end."""
    try:
        f = open(mail_path(project), "rb")
    except FileNotFoundError:
        return 0
    with f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        buf = b""
        while pos > 0:
            step = min(MAIL_TAIL_CHUNK, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
            lines = buf.split(b"\n")
            for line in reversed(lines if pos == 0 else lines[1:]):
                msg = parse_mail_line(line) if line.strip() else None
                if msg:
                    return int(msg["seq"])
            buf = lines[0] if pos else b""  # complete lines were unreadable: go further back
    return 0


def mail_with_src(project, src, sender=None, text=None):
    """The message filed from source src (and, when given, from sender with
    text: two sources that happen to share an id stay apart), looking back
    MAIL_SRC_SCAN bytes from the end of the mailbox: a retry after a crash comes
    soon after the first try, so the first one is near the end. The line the
    look-back starts in is read whole, however long it is."""
    try:
        f = open(mail_path(project), "rb")
    except FileNotFoundError:
        return None
    with f:
        f.seek(0, os.SEEK_END)
        start = max(0, f.tell() - MAIL_SRC_SCAN)
        while start > 0:  # back to the start of the line it falls in
            step = min(MAIL_TAIL_CHUNK, start)
            f.seek(start - step)
            nl = f.read(step).rfind(b"\n")
            if nl >= 0:
                start = start - step + nl + 1
                break
            start -= step
        f.seek(start)
        lines = f.read().split(b"\n")
    needle = json.dumps(src).encode("utf-8")
    for line in reversed(lines):
        if needle in line:
            msg = parse_mail_line(line)
            if not msg or msg.get("src") != src:
                continue
            if sender is not None and msg.get("from") != sender:
                continue
            if text is not None and msg.get("text") != text.strip():
                continue
            return msg
    return None


def mail_message(project, sender, text, sent_at=None, via=None, src=None):
    """File a message in the leader's mailbox and log it. Returns its record.
    Callers hold project.lock() (the log is rewritten under it); the mailbox
    lock orders the numbers.

    src names where the message came from (a log entry, an outbox file, a
    send). A message whose src is already in the mailbox isn't filed again:
    a crash after filing but before the source was marked done (the log
    rewritten, the outbox file removed) must not make a second copy. Only a
    failure to file raises OSError; a failure to log is left at that."""
    path = mail_path(project)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with mail_lock(project):
        if src:
            done = mail_with_src(project, src, sender, text)
            if done:
                return done
        msg = {"seq": last_mail_seq(project) + 1, "id": token(4), "at": now_iso(),
               "from": sender, "text": text.strip()}
        if src:
            msg["src"] = src
        if sent_at and sent_at != msg["at"]:
            msg["sent_at"] = sent_at
        if via:
            msg["via"] = via
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data  # don't glue onto a line cut short
            while data:
                data = data[os.write(fd, data):]
            os.fsync(fd)
        finally:
            os.close(fd)
    entry = {"id": msg["id"], "at": msg["at"], "from": sender, "to": "leader",
             "text": msg["text"], "status": "mailed", "mail": msg["seq"]}
    if via:
        entry["via"] = via
    if via != "migrated":  # the old entry itself becomes "mailed"
        try:
            log_message(project, entry)
        except OSError:
            pass  # the mailbox has it; the log is only the record
    return msg


def read_mail(project):
    """Every message in the mailbox, oldest first."""
    found = []
    try:
        with open(mail_path(project), "rb") as f:
            for line in f:
                msg = parse_mail_line(line) if line.strip() else None
                if msg:
                    found.append(msg)
    except FileNotFoundError:
        pass
    found.sort(key=lambda m: int(m["seq"]))
    return found


def mail_state(project):
    """What the leader has read, and the last notice. Counts of another type
    read as none: "upto" and "reads" 0, "extra" its whole numbers only."""
    try:
        st = read_json(mail_state_path(project), {}) or {}
    except CrewError:
        st = {}
    if not isinstance(st, dict):
        return {}
    for key in ("upto", "reads"):
        if key in st and not is_whole(st[key]):
            st[key] = 0
    if "extra" in st:
        extra = st["extra"]
        st["extra"] = [e for e in extra if is_whole(e)] if isinstance(extra, list) else []
    return st


def mail_is_read(st, seq):
    return seq <= int(st.get("upto") or 0) or seq in (st.get("extra") or [])


def mark_mail_read(st, seq):
    upto = int(st.get("upto") or 0)
    extra = set(st.get("extra") or [])
    extra.add(seq)
    while upto + 1 in extra:
        upto += 1
        extra.discard(upto)
    st["upto"] = upto
    st["extra"] = sorted(e for e in extra if e > upto)
    st["reads"] = int(st.get("reads") or 0) + 1


def unread_mail(project, st=None):
    st = mail_state(project) if st is None else st
    return [m for m in read_mail(project) if not mail_is_read(st, int(m["seq"]))]


def unread_mail_count(project):
    """Unread messages, without reading the whole mailbox (for the status line)."""
    st = mail_state(project)
    last = last_mail_seq(project)
    upto = min(int(st.get("upto") or 0), last)
    return max(0, last - upto - sum(1 for e in st.get("extra") or [] if upto < e <= last))


def take_mail(project, ident=None):
    """The oldest unread message (or the one numbered or with the id ident),
    marked read. Returns (message or None, unread left)."""
    with mail_lock(project):
        st = mail_state(project)
        msgs = read_mail(project)
        if ident is None:
            pick = next((m for m in msgs if not mail_is_read(st, int(m["seq"]))), None)
        else:
            key = str(ident).lstrip("#")
            pick = next((m for m in msgs if str(m["seq"]) == key or m.get("id") == key), None)
            if pick is None:
                raise CrewError("no message %s in the mailbox (`rex-crew mail all` lists them)"
                                % ident)
        if pick is not None and not mail_is_read(st, int(pick["seq"])):
            mark_mail_read(st, int(pick["seq"]))
            write_json(mail_state_path(project), st)
        left = sum(1 for m in msgs if not mail_is_read(st, int(m["seq"])))
    return pick, left


def strip_from(sender, text):
    prefix = "[from %s] " % sender
    return text[len(prefix):] if text.startswith(prefix) else text


def migrate_pending_to_mail(project, entries):
    """Messages an older rex-crew left pending for the leader go to the
    mailbox. Changes entries in place; True if any moved."""
    moved = False
    for e in entries:
        if e.get("status") == "pending" and e.get("to") == "leader" and not e.get("control"):
            # An id or a text that isn't text (a log changed by hand) counts
            # as none: these were tracebacks.
            ident, text = e.get("id"), e.get("text")
            if not isinstance(ident, str) or not ident:
                ident = hashlib.sha1(json.dumps(
                    [e.get("at"), e.get("from"), e.get("text")]).encode("utf-8")).hexdigest()[:12]
            msg = mail_message(project, e.get("from") or "?", strip_from(
                e.get("from"), text if isinstance(text, str) else ""), sent_at=e.get("at"),
                via="migrated", src="log:" + ident)
            e.update({"status": "mailed", "mail": msg["seq"], "mailed_at": msg.get("at")})
            e.pop("reason", None)
            moved = True
    return moved


def migrate_log_to_mail(project):
    """migrate_pending_to_mail on the message log; returns its entries. Run
    it under project.lock()."""
    entries = read_log(project)
    if migrate_pending_to_mail(project, entries):
        rewrite_log(project, entries)
    return entries


def mail_notice(project, unread):
    senders = []
    for m in unread:
        if m.get("from") not in senders:
            senders.append(m.get("from"))
    return "[mail] %d new from %s: run `%s mail next`" % (
        len(unread), ", ".join(str(s) for s in senders), project.cli())


def iso_time(text):
    """Seconds since the epoch for an ISO time with any fraction, or None."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?$",
                 str(text or ""))
    if not m:
        return None
    try:
        base = datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
    except ValueError:  # the 13th month, the 61st second
        return None
    zone = m.group(3) or "Z"
    offset = 0
    if zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        digits = zone[1:].replace(":", "")
        offset = sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    secs = (base - datetime.datetime(1970, 1, 1)).total_seconds() - offset
    return secs + (float(m.group(2)) if m.group(2) else 0.0)


def notice_count(notice, key):
    """A count the last notice recorded; one of another type (a mail state
    changed by hand) reads as 0, as mail_state() reads its own counts."""
    value = notice.get(key)
    return value if is_whole(value) and value > 0 else 0


def notice_time(notice):
    """When the last notice was typed, as wall(); 0 for another type."""
    value = notice.get("time")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        return float(value)
    except OverflowError:
        return 0.0


def leader_saw_notice(notice, st):
    """Whether the leader's turn started after the notice: it is busy now,
    or its state changed since the notice was typed."""
    if notice.get("seen"):
        return True
    if (st or {}).get("state") not in ("idle", "done", None):
        return True
    at = iso_time((st or {}).get("at"))
    return at is not None and at > notice_time(notice)


MAIL_NOTICE_BACKOFF = (120, 300, 600)  # seconds before a notice is repeated: the
                                       # 1st, 2nd and every later time


def notice_backoff(repeats):
    return MAIL_NOTICE_BACKOFF[min(repeats, len(MAIL_NOTICE_BACKOFF) - 1)]


VT_CURSOR_RE = re.compile(r"\x1b\[(\d+);(\d+)H$")
VT_SEQ_RE = re.compile(r"\x1b\[([0-9;:?]*)([A-Za-z])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.")


def sgr_dim(params, dim):
    """Whether text is dim after an SGR sequence with these parameters. The
    arguments of a colour (38/48/58;5;n, 38;2;r;g;b, 38:2::r:g:b) are skipped,
    not read as attributes."""
    tokens = (params or "0").split(";")
    i = 0
    while i < len(tokens):
        t = tokens[i]
        i += 1
        if ":" in t:  # a colour with its arguments in one token
            continue
        if t in ("38", "48", "58"):
            if i < len(tokens) and tokens[i] == "5":
                i += 2
            elif i < len(tokens) and tokens[i] == "2":
                i += 4
            continue
        if t in ("", "0", "22"):
            dim = False
        elif t == "2":
            dim = True
    return dim


def vt_lines(vt):
    """A vt screen dump's lines, each a list of (char, dim) cells."""
    lines, line, state, pos = [], [], {"dim": False}, 0

    def put(text):
        for ch in text:
            if ch == "\n":
                lines.append(line[:])
                del line[:]
            elif ch != "\r":
                line.append((ch, state["dim"]))

    for m in VT_SEQ_RE.finditer(vt):
        put(vt[pos:m.start()])
        pos = m.end()
        if m.group(2) == "m":
            state["dim"] = sgr_dim(m.group(1), state["dim"])
        elif m.group(2) == "C":
            put(" " * int(m.group(1) or 1))
    put(vt[pos:])
    lines.append(line)
    return lines


def is_rule(cells):
    return "".join(c for c, _ in cells).strip().startswith("\u2500")


def prompt_input(vt, marker):
    """Whether the user has typed into an agent's input box, from its screen:
    "empty", "text", or None when it can't tell: no cursor, or the cursor
    isn't inside the box (between its top and bottom rules of "─"; a dialog,
    another screen). Claude Code keeps the terminal's cursor at its caret.
    Inside the box, only a bare marker and space (with at most a dim
    suggested prompt after it), the caret right after them, is empty;
    anything else is text: words after the marker, more lines, a long input
    scrolled inside the box ("─── ↑ 4 more ───", the marker off screen), a
    shell-mode "!" line."""
    m = VT_CURSOR_RE.search(vt or "")
    if not m:
        return None
    row, col = int(m.group(1)) - 1, int(m.group(2))
    lines = vt_lines(vt[:m.start()])
    if not 0 <= row < len(lines) or is_rule(lines[row]):
        return None
    top = next((i for i in range(row - 1, -1, -1) if is_rule(lines[i])), None)
    bottom = next((i for i in range(row + 1, len(lines)) if is_rule(lines[i])), None)
    if top is None or bottom is None:
        return None
    if re.search("\u2191 ?\\d+ more", "".join(c for c, _ in lines[top])):
        return "text"  # the input is longer than the box (the rule may also carry
                       # the session's name, "─── proj/leader ─", which says nothing)
    body = lines[top + 1:bottom]
    if len(body) != 1:
        return "text"
    cells = body[0]
    if "".join(c for c, _ in cells[:len(marker)]) != marker or col > len(marker) + 2:
        return "text"
    if any(not c.isspace() and not d for c, d in cells[len(marker):]):
        return "text"
    return "empty"


def leader_typing(rex, project, block, agent):
    """True when the leader's input line has text the user hasn't sent."""
    marker = (known_preset(project, agent) or {}).get("input_marker")
    if not marker or not isinstance(marker, str):
        return False  # no way to tell for this agent
    try:
        return prompt_input(rex.screen_vt(block), marker) == "text"
    except CrewError:
        return False


def notify_leader(rex, project, world):
    """Type a mail notice into the leader's prompt when the rules allow it.
    Returns True if one was typed. Run it under project.lock()."""
    if unread_mail_count(project) == 0 or is_plain_shell(project, "leader"):
        return False
    slot = project.slot("leader")
    block = slot.get("block_id")
    if not world.alive(block):
        return False
    proc = world.proc(block)
    if proc is None or is_shell_process(proc):
        return False
    st = rex.program_state(block, slot.get("session"))
    state = (st or {}).get("state")
    agent = project.leader_cfg()["agent"]
    with mail_lock(project):
        ms = mail_state(project)
        notice = ms.get("notice")
        if not isinstance(notice, dict):
            notice = None  # not a record rex-crew wrote: as if none was typed
        if notice and not notice.get("seen") and leader_saw_notice(notice, st):
            notice["seen"] = True
            write_json(mail_state_path(project), ms)
        if state is None:
            # An agent known to report its state (Claude Code, Codex, OpenCode)
            # isn't ready without one: a startup question, a crash. Only a custom
            # agent, which may never report, gets notices by the same rules.
            preset = project.preset(agent)
            if preset.get("reports_state") or preset.get("status_required"):
                return False
        elif state not in ("idle", "done"):
            return False  # never into a busy, blocked or failed leader
        unread = unread_mail(project, ms)
        if not unread:
            return False
        repeats = 0
        if notice:
            read_since = int(ms.get("reads") or 0) > notice_count(notice, "reads")
            new_since = int(unread[-1]["seq"]) > notice_count(notice, "seq")
            if read_since or (new_since and notice.get("seen")):
                pass
            elif wall() - notice_time(notice) >= notice_backoff(
                    notice_count(notice, "repeats")):
                # Seen but not acted on, or swallowed (no turn followed it), and
                # nothing read since: say it again, less and less often.
                repeats = notice_count(notice, "repeats") + 1
            else:
                return False
        reads = int(ms.get("reads") or 0)
    if leader_typing(rex, project, block, agent):
        # The user is writing to the leader: a notice would land in their
        # text. Nothing is recorded, so the relay asks again next tick.
        return False
    started = wall()
    rex.paste(block, mail_notice(project, unread))
    nap(submit_delay(project.preset(agent)))
    rex.key(block, "enter")
    with mail_lock(project):
        ms = mail_state(project)
        ms["notice"] = {"at": now_iso(), "time": started, "seq": int(unread[-1]["seq"]),
                        "count": len(unread), "reads": reads, "seen": False,
                        "repeats": repeats}
        write_json(mail_state_path(project), ms)
    return True


# ---------------------------------------------------------------------------
# Relay: delivers outbox and pending messages in the background


def relay_lock_path(project):
    return os.path.join(state_home(), "projects", project.name + ".relay.lock")


def relay_stop_path(project):
    """While this file exists, the project's relay stops (see stop_relay)."""
    return os.path.join(state_home(), "projects", project.name + ".relay.stop")


def drop_relay_stop(project):
    try:
        os.remove(relay_stop_path(project))
    except OSError:
        pass


RELAY_STOP_WAIT = 5.0   # seconds `close` waits for the relay to stop
CLOSE_IDLE_RELAY_BUDGET = 20.0  # seconds `close --idle` waits for relays in all; it
                                # runs under crew_close's 50 s on other hosts


def stop_relay(project, wait=RELAY_STOP_WAIT):
    """Ask the project's relay to stop and wait for it: True once none runs.
    A relay that doesn't stop in time finds the request later, or stops by
    itself once the panes are gone; open and up clear the request. So does
    any send or report meanwhile (send_message ends with ensure_relay): then
    this times out, and close's second quiet check sees the new message. That
    is on purpose; a request that outlives its purpose leaves a crew unserved."""
    if not relay_running(project):
        drop_relay_stop(project)
        return True
    write_json(relay_stop_path(project), {"at": now_iso(), "by": os.getpid()})
    deadline = mono() + wait
    while relay_running(project) and mono() < deadline:
        nap(0.2)
    if relay_running(project):
        return False
    drop_relay_stop(project)
    return True


# A relay that rejected new code keeps running its old code (CodeWatch). Its
# log then says so after its last restart marker, in words every version
# since 0.3 writes (rust-port.md 6.3).
RELAY_STUCK_WORDS = ("doesn't load (", "keeping the running relay")
RELAY_RESTART_MARKS = (": started for ", "restarting the relay")
RELAY_TERM_WAIT = 5.0   # seconds a stuck relay gets to exit after SIGTERM


def relay_log_tail(project, size=65536):
    """The last lines of the project's relay log ([] when there is none)."""
    path = os.path.join(state_home(), "projects", project.name + ".relay.log")
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def relay_stuck(project, lines=None):
    """The relay log's line where the running relay rejected new code, when
    no restart came after it; else None."""
    for line in reversed(relay_log_tail(project) if lines is None else lines):
        if any(m in line for m in RELAY_RESTART_MARKS):
            return None
        if all(w in line for w in RELAY_STUCK_WORDS):
            return line
    return None


def relay_log_pid(project, lines=None):
    """The pid of the last "relay PID: started for" in the relay log (a
    restart keeps the pid), or None."""
    for line in reversed(relay_log_tail(project) if lines is None else lines):
        m = re.search(r" relay ([0-9]+): started for ", line)  # the relay writes ASCII
        if m:
            return int(m.group(1))
    return None


def relay_pid(project, lines=None):
    """The running relay's pid (relay_log_pid), when ps shows that pid as
    this project's relay (`... -p CREW relay`); else None. Never this
    process."""
    pid = relay_log_pid(project, lines)
    if pid is None or pid == os.getpid():
        return None
    words = process_command(pid).split()
    if not words or words[-1] != "relay":
        return None
    names = {project.selector(), project.root, project.name}
    reals = {os.path.realpath(project.selector()), os.path.realpath(project.root)}
    for i, word in enumerate(words[:-1]):
        if word in ("-p", "--project") and (words[i + 1] in names or
                                             os.path.realpath(words[i + 1]) in reals):
            return pid
    return None


def stop_stuck_relay(project, wait=RELAY_TERM_WAIT):
    """Stop a relay stuck on old code (rust-port.md 6.3): one whose log says
    new code doesn't load, with no restart since. Only when the code on disk
    runs here (its smoke test), so a working relay is never traded for one
    that can't start. Under the project lock, which the relay types under, so
    it is between deliveries; then SIGTERM, and wait for the relay lock.
    None when nothing is stuck; "stopped" (the caller starts it again:
    ensure_relay); else why it was left running."""
    lines = relay_log_tail(project)
    if not relay_stuck(project, lines):
        return None
    if relay_log_pid(project, lines) == os.getpid():
        return None  # the stuck relay itself (its own sends): nothing to do here
    problem = smoke_test(stable_script())
    if problem:
        return "left running: the code on disk doesn't run here either (%s)" % problem
    with contextlib.nullcontext() if project.lock_held else project.lock():
        if relay_running(project):
            pid = relay_pid(project, lines)
            if pid is None:
                return "left running: no process to stop matches its log"
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = mono() + wait
            while relay_running(project) and mono() < deadline:
                nap(0.2)
            if relay_running(project):
                return "left running: it didn't stop within %gs" % wait
    return "stopped"


def restart_stuck_relays(projects, rex_bin=None):
    """stop_stuck_relay, then ensure_relay, for every project with one; what
    happened to each ([] when none was stuck). `update` runs it every time."""
    out = []
    for project in projects:
        try:
            if not relay_running(project):
                continue
            status = stop_stuck_relay(project)
            if status is None:
                continue
            if status == "stopped":
                status = "restarted" if ensure_relay(project, rex_bin) else "stopped"
        except (OSError, CrewError) as e:
            status = "left running: %s" % e
        out.append({"project": project.name, "status": status})
    return out


def relay_running(project):
    path = relay_lock_path(project)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def outliving_env(env=None):
    """The environment for a process that outlives the action that started it
    (a relay, a background refresh). The pinned server's instance id goes: it
    changes when Rex restarts, and such a process would then refuse every Rex
    call. REX_SERVER (the server's socket path) stays; it survives restarts."""
    env = dict(os.environ if env is None else env)
    env.pop("REX_CREW_SERVER_INSTANCE", None)
    return env


# A Homebrew Python: PREFIX/Cellar/python@3.X/VERSION/... or PREFIX/opt/python@3.X/...
# The formula needs none, so it can go (brew autoremove, a move to python@3.Y).
HOMEBREW_PYTHON_RE = re.compile(
    r"^(?P<prefix>.+?)/(?P<kind>Cellar|opt)/(?P<formula>python@[0-9.]+)/")


def homebrew_python_match(path):
    """The HOMEBREW_PYTHON_RE match for a Homebrew Python's path (as given,
    else resolved), or None."""
    for p in (path or "", os.path.realpath(path or "")):
        m = HOMEBREW_PYTHON_RE.match(p)
        if m:
            return m
    return None


def homebrew_python_prefix(path):
    """The Homebrew prefix of a Homebrew Python's path, else None."""
    m = homebrew_python_match(path)
    return m.group("prefix") if m else None


def lasting_python(path):
    """An interpreter path to write down for later runs (init.lua): a Homebrew
    Python becomes the prefix's bin/python3, which follows whichever python@3
    Homebrew links; a keg-only one (not linked) its opt/python@3.X path, which
    outlasts its patch upgrades; anything else stays as it is."""
    m = homebrew_python_match(path)
    if not m:
        return path
    linked = os.path.join(m.group("prefix"), "bin", "python3")
    if os.path.exists(linked):
        return linked
    opt_bin = os.path.join(m.group("prefix"), "opt", m.group("formula"), "bin")
    for name in (os.path.basename(path), "python3"):
        candidate = os.path.join(opt_bin, name)
        if os.path.exists(candidate):
            return candidate
    return path


def usable_python(path):
    """True when path runs a Python rex-crew can use (3.8 or later). macOS's
    /usr/bin/python3 counts only with developer tools installed: without them
    running it opens an install dialog instead."""
    if not path or not os.path.exists(path):
        return False
    if path == "/usr/bin/python3" and sys.platform == "darwin":
        try:
            if subprocess.run(["xcode-select", "-p"], capture_output=True,
                              timeout=5).returncode != 0:
                return False
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        p = subprocess.run([path, "-c", "import sys; sys.exit(sys.version_info < (3, 8))"],
                           capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0


def self_python():
    """The interpreter to start rex-crew with again (a relay, its re-exec, a
    background refresh): this one while it is there; when it is gone (a
    Homebrew Python removed under a running relay), the first usable one of
    Homebrew's bin/python3 (or opt/python@3.X), /usr/bin/python3 and python3
    on PATH."""
    exe = sys.executable or ""
    if exe and os.path.exists(exe):
        return exe
    seen = set()
    for candidate in (lasting_python(exe), "/usr/bin/python3", shutil.which("python3")):
        if candidate and candidate not in seen:
            seen.add(candidate)
            if usable_python(candidate):
                return candidate
    return exe or "python3"


def self_command(*args, script=None):
    """The argv that starts rex-crew again (a relay, its re-exec, a
    background refresh, the deferred reload, the smoke test): the stub
    (bin/rex-crew, by stable_script()) run as a command, so the dispatch in
    its prelude decides which side runs it (rust-port.md 6.1). Start it with
    self_env(). A stub that isn't executable runs as `python3 -X utf8 FILE`,
    whose main() dispatches the same way, in UTF-8 mode as the stub runs it."""
    script = script or stable_script()
    if os.access(script, os.X_OK):
        return [script] + list(args)
    return [self_python(), "-X", "utf8", script] + list(args)


def self_env(env=None):
    """env (os.environ by default) for self_command(), with REX_CREW_PYTHON
    naming the interpreter the stub runs the Python with: a start from a
    minimal PATH (Rex's action environment) has no python3 on it. Always
    this run's self_python(), never one inherited (it may be gone)."""
    env = dict(os.environ if env is None else env)
    env["REX_CREW_PYTHON"] = self_python()
    return env


def ensure_relay(project, rex_bin=None, fix_stuck=True):
    """Start the project's relay unless one is running. Returns True if started.
    With fix_stuck, one stuck on old code is stopped first (stop_stuck_relay);
    the status line passes False: it never waits on a relay."""
    # Whoever calls this wants the project served: a stop request from `close`
    # goes, even while the relay it was meant for still runs (it may not have
    # seen it yet, and would quit right after a reopen).
    drop_relay_stop(project)
    if os.environ.get("REX_CREW_NO_RELAY"):
        return False
    # One stuck on old code is stopped and started again (rust-port.md 6.3).
    if relay_running(project) and (not fix_stuck or stop_stuck_relay(project) != "stopped"):
        return False
    env = outliving_env()
    env.pop("REX_BLOCK", None)
    try:
        env["REX_BIN"] = rex_bin or find_rex()
    except CrewError:
        return False
    log_path = os.path.join(state_home(), "projects", project.name + ".relay.log")
    with open(log_path, "a") as log:
        detach(self_command("-p", project.selector(), "relay"), stdin=subprocess.DEVNULL,
               stdout=log, stderr=log, cwd=project.root, env=self_env(env), close_fds=True,
               start_new_session=True)
    return True


RELAY_CODE_CHECK = 5   # seconds between checks for a new rex-crew script
RELAY_CODE_SMOKE = 5   # seconds the new script gets to run `version`; the
                       # relay delivers nothing meanwhile, and a healthy run takes
                       # well under one


def script_signature(path=None):
    """What identifies this script's file on disk, or None when it can't be read."""
    try:
        st = os.stat(path or os.path.realpath(__file__))
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


class CodeWatch:
    """Tells a long-running relay when its script was replaced by a new
    version (an upgrade, a git pull). It waits for the file to settle (the same
    for two checks) and to compile, so a half-written or broken file never
    takes the relay down: the running code carries on and logs why."""

    def __init__(self, path=None):
        # Under Homebrew, opt/rex-crew/bin/rex-crew: after `brew upgrade` it
        # leads to the new version's file, so the change shows.
        self.path = path or stable_script()
        self.running = script_signature(self.path)
        self.seen = self.running
        self.rejected = None

    def changed(self, say):
        sig = script_signature(self.path)
        if sig is None or sig == self.running or sig == self.rejected:
            self.seen = sig if sig is not None else self.seen
            return False
        if sig != self.seen:
            self.seen = sig  # wait one more check for it to settle
            return False
        try:
            with open(self.path, "rb") as f:
                compile(f.read(), self.path, "exec")
        except (OSError, SyntaxError, ValueError) as e:
            return self.reject(sig, say, e)
        problem = smoke_test(self.path)
        if problem:
            return self.reject(sig, say, problem)
        return True

    def reject(self, sig, say, why):
        self.rejected = sig
        say("new code in %s doesn't load (%s); keeping the running relay" % (self.path, why))
        return False


def smoke_test(path):
    """Why the script at path can't run, or None: it must run `version` and
    exit 0 within RELAY_CODE_SMOKE seconds, started as the relay will be
    (self_command), so the new stub's prelude runs too."""
    try:
        p = subprocess.run(self_command("version", script=path), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=RELAY_CODE_SMOKE,
                           env=self_env())
    except subprocess.TimeoutExpired:
        return "`version` took over %ds" % RELAY_CODE_SMOKE
    except OSError as e:
        return "can't run it: %s" % e
    if p.returncode != 0:
        last = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[-1]
        return "`version` exited %d%s" % (p.returncode, ": " + last if last else "")
    return None


def restart_relay(lock, say):
    """Run the relay again with the new code: same interpreter, arguments,
    environment and log. Closing the lock lets the new process take it (another
    relay that grabs it first serves the project instead; the new one then
    exits). Messages are safe: this only runs between ticks, when every message
    either was delivered and removed or is still waiting in the outbox."""
    say("rex-crew changed on disk; restarting the relay with the new code")
    sys.stdout.flush()
    sys.stderr.flush()
    lock.close()
    argv = list(sys.argv)
    if argv and brew_keg(os.path.realpath(argv[0])):
        argv[0] = stable_script(os.path.realpath(argv[0]))  # not a versioned keg
    # self_env: this interpreter may be gone (a Homebrew Python removed)
    argv = self_command(*argv[1:], script=argv[0])
    os.execve(argv[0], argv, self_env())


def cmd_relay(args):
    project = resolve_project(args.project)
    lock = open(relay_lock_path(project), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if not args.once:
            return  # another relay serves this project
    say = lambda text: print("%s relay %d: %s" % (now_iso(), os.getpid(), text), flush=True)
    if not args.once:
        say("started for %s" % project.root)
    # A relay outlives the action that may have started it; a re-exec keeps
    # this environment, so drop the instance pin here too (see outliving_env).
    os.environ.pop("REX_CREW_SERVER_INSTANCE", None)
    rex = Rex()
    gone = 0
    last_tick = last_check = last_sync = last_code = 0.0
    wait = 1.0
    code = CodeWatch()
    while True:
        if not args.once and os.path.exists(relay_stop_path(project)):
            say("stopping: `rex-crew close` asked")
            drop_relay_stop(project)
            return
        now = wall()
        if not args.once and now - last_code >= RELAY_CODE_CHECK:
            last_code = now
            if code.changed(say):
                restart_relay(lock, say)
                return
        if outbox_files(project) or now - last_tick >= SNAPSHOT_EVERY:
            last_tick = now
            try:
                project = reload_project(project)
                tell = []
                with project.lock():
                    world = World(rex)
                    migrate_log_to_mail(project)  # older reports first, then the outbox
                    process_outbox(rex, project, world)
                    flush_pending(rex, project, world)
                    notify_leader(rex, project, world)
                    if project.state.get("recrew_pending"):
                        done, _, tell = apply_recrew_pending(rex, project, world)
                        for d in done:
                            say("re-crew: %s" % recrew_done_text(d))
                        if done:
                            project.save_state()
                    if now - last_sync >= 10:
                        last_sync = now
                        if sync_sessions(rex, project, world):
                            project.save_state()
                for name, text in tell:  # outside the lock: delivery takes it
                    send_message(project, "leader", [name], text)
                where = project_window(project, world)
                if where:
                    try:
                        learned = {}
                        write_snapshot(project, member_rows(rex, project, world, learned),
                                       where[1])
                        remember_launched(project, learned)
                    except CrewError as e:
                        say("status snapshot: %s" % e)
                if now - last_check >= 10:
                    last_check = now
                    gone = gone + 1 if where is None else 0
                wait = 3.0 if outbox_files(project) else 1.0
            except CrewError as e:
                gone += 1
                say("error: %s" % e)
                wait = 5.0
            if gone >= 6:
                say("the project's panes are gone; stopping")
                return
        if args.once:
            return
        nap(wait)


# ---------------------------------------------------------------------------
# Status line
#
# The relay writes a snapshot of every member's state a few times a minute.
# `rex-crew statusline` turns it into one line for the pane it runs in: the
# leader sees the crew, a crew member sees who it is. OpenCode shows it
# through a TUI plugin, Codex through its built-in status items.
#
# Claude Code runs `rex-crew statusline --claude` as its status line: the crew
# line, then a line built from the JSON Claude Code passes (model, effort,
# context used, the directory when it isn't the project's). Nothing else runs.
# The user's own statusLine command is left out unless "statusline": {"base":
# ...} asks for it, in crew.json or for the whole machine in config.json:
# "show" puts its output underneath, "run" only runs it (for what it writes
# elsewhere). It runs in the background with a cache, since such commands can
# be slow.

SNAPSHOT_EVERY = 3            # seconds between the relay's status snapshots
SNAPSHOT_FRESH = 20           # seconds a snapshot counts as current
STATUSLINE_REFRESH = 5        # seconds between Claude Code status line runs
BASE_CACHE_TTL = 120          # seconds the user's own status line output is reused
CLAUDE_STATUSLINE_MARK = "statusline --claude"
STATE_MARKS = {"working": "●", "running": "●", "idle": "○", "done": "✓", "blocked": "!",
               "error": "✗", "stopped": "✗", "shell": "▪", "-": "·"}
STATE_COLORS = {"working": "33", "running": "33", "done": "32", "blocked": "1;31",
                "error": "31", "stopped": "31", "idle": "2", "shell": "2", "-": "2"}


# Apps whose program_status records with an id are background tasks, not
# sessions (Claude Code: one per background shell or subagent).
TASK_RECORD_APPS = ("claude-code",)

# Claude Code's root record once its turn is over while background tasks run.
TASKS_LEFT_RE = re.compile(r"\d+ [a-z ]+ still running$")

# Claude Code's footer (the screen's last line) while background work runs:
# "⏵⏵ auto mode on · 3 shells · /tasks to see subagents · ↓ to manage".
BACKGROUND_FOOTER_RE = re.compile(
    r"(?:^|\u00b7)\s*(\d+)\s+(?:shells?|agents?|subagents?|background tasks?|tasks?)"
    r"\s*(?:\u00b7|$)")


def background_on_screen(vt):
    """How many background tasks Claude Code's footer (the screen's last
    non-empty line) says run, from a `format vt` screen; 0 for none or no
    screen. A count in the conversation above doesn't count."""
    if not vt:
        return 0
    text = re.sub(r"\x1b\[[0-9;:?]*[A-Za-z]", "", vt)
    lines = [l.strip() for l in text.replace("\r", "").split("\n") if l.strip()]
    if not lines:
        return 0
    m = BACKGROUND_FOOTER_RE.search(lines[-1])
    return int(m.group(1)) if m else 0


def background_tasks(rex, block, st, agent=None):
    """How many background tasks (shells, subagents) a Claude Code member
    runs: its task records (program_state's "tasks"), else its footer (a
    version that doesn't report them as records). A restart would kill
    them, so restarts "when idle" wait (recrew, update --restart-idle)."""
    if (st or {}).get("tasks"):
        return st["tasks"]
    if (st or {}).get("app") in TASK_RECORD_APPS or agent == "claude":
        return background_on_screen(rex.screen_vt(block))
    return 0


def row_state(row):
    """The one-word state `status` shows for a member row."""
    if row["pane"] != "open":
        return "-"
    if not row["running"]:
        return "stopped"
    return row["state"] or "running"


def snapshot_path(project):
    return os.path.join(state_home(), "projects", project.name + ".status.json")


def write_snapshot(project, rows, window_id):
    write_json(snapshot_path(project), {
        "at": now_iso(), "time": wall(), "window_id": window_id,
        "outbox": len(outbox_files(project)),
        "mail": unread_mail_count(project),
        "members": [{"name": r["name"], "agent": r["agent"], "state": row_state(r),
                     "msg": r["msg"], "pending": r["pending"]} for r in rows],
    })


def read_snapshot(project):
    """The latest status snapshot, or None when it is missing or out of date.
    Parts of another shape than write_snapshot() writes read as absent:
    "members" its objects with a string "name", a "state" that isn't a
    string as none, and counts ("pending", "outbox", "mail") that aren't
    whole numbers as 0."""
    try:
        snap = read_json(snapshot_path(project), None)
        age = wall() - float(snap.get("time") or 0)
    except (CrewError, AttributeError, TypeError, ValueError):
        return None
    if not 0 <= age <= SNAPSHOT_FRESH:
        return None
    members = snap.get("members")
    snap["members"] = [m for m in members if isinstance(m, dict) and
                       isinstance(m.get("name"), str)] if isinstance(members, list) else []
    for m in snap["members"]:
        if m.get("state") is not None and not isinstance(m["state"], str):
            m["state"] = None
        if "pending" in m and not is_whole(m["pending"]):
            m["pending"] = 0
    for key in ("outbox", "mail"):
        if key in snap and not is_whole(snap[key]):
            snap[key] = 0
    return snap


def statusline_variants(project, name, snap):
    """The status line for a member, from the most detailed form to the shortest.

    Each form is a list of (text, ANSI color or None) parts.
    """
    members = {m.get("name"): m for m in (snap or {}).get("members", [])}

    def state(n):
        return (members.get(n) or {}).get("state") if snap else None

    def mark(n, words):
        st = state(n)
        if not st:
            return [(n, None)]
        text = STATE_MARKS.get(st, "?")
        if words and st not in ("idle", "shell", "running"):
            text += " " + st
        return [(n + " ", None), (text, STATE_COLORS.get(st))]

    sep = (" │ ", "2")
    if name == "leader":
        crew = [m["name"] for m in project.members()]
        kind = (" · %s crew" % project_kind(project), "2")
        pending = sum(int(m.get("pending") or 0) for m in members.values())
        pending += int((snap or {}).get("outbox") or 0)
        try:
            mail = unread_mail_count(project)  # read now: it changes between snapshots
        except OSError:
            mail = int((snap or {}).get("mail") or 0)
        tail = [sep, ("✉ %d unread" % mail, "1;33")] if mail else []
        if pending:
            tail += [sep if not tail else (" · ", "2"), ("%d queued" % pending, "33")]
        if not snap:
            tail = [sep, ("crew status starting…", "2")]
        head = [("◆ %s" % project.name, "1"), (" · leader", None)]

        def crew_parts(words, spacer):
            parts = []
            for i, n in enumerate(crew):
                if i:
                    parts.append((spacer, None))
                parts += mark(n, words)
            return parts or [("no crew yet", "2")]
        return [
            head + [kind, sep] + crew_parts(True, "  ") + tail,
            head + [sep] + crew_parts(True, "  ") + tail,
            head + [sep] + crew_parts(False, "  ") + tail,
            [("◆ %s" % project.name, "1"), sep] + crew_parts(False, " "),
            head,
        ]
    member = project.member(name) or {}
    role = short(member.get("role") or "", 40)
    mine = int((members.get(name) or {}).get("pending") or 0)
    head = [("◇ %s" % project.name, "1"), (" · %s" % name, None), (" (crew)", "2")]
    lead = [sep] + mark("leader", True)
    tail = [sep, ("✉ %d waiting" % mine, "33")] if mine else []
    return [
        head + ([(" · " + role, "2")] if role else []) + lead + tail,
        head + lead + tail,
        [("◇ %s · %s" % (project.name, name), "1")] + [sep] + mark("leader", False),
        [("◇ %s · %s" % (project.name, name), "1")],
    ]


def char_width(ch):
    """Terminal columns one character takes on its own: none for a combining
    mark (Mn, Me), a format character (Cf: ZWJ, ZWSP, U+FE0F; the soft
    hyphen excepted) or a Hangul medial vowel or final consonant (it joins
    the syllable before it); two for an East Asian wide or fullwidth
    character; else one. width_clusters() adds what depends on neighbours."""
    if ch == "\u00ad":
        return 1
    if unicodedata.category(ch) in ("Mn", "Me", "Cf") or unicodedata.combining(ch):
        return 0
    if "\u1160" <= ch <= "\u11ff" or "\ud7b0" <= ch <= "\ud7ff":
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def width_clusters(text):
    """text as [cluster, columns] pairs: each character that takes a column,
    with the zero-width ones after it, which a cut never separates from it.
    U+FE0F (emoji presentation) after a narrow character makes it two
    columns, as terminals draw it: ⚠️ is 2. A ZWJ emoji sequence counts each
    emoji (👨‍👩‍👧 is 6); terminals differ there (rust-port.md 5.1, item 8)."""
    out = []
    for ch in text:
        w = char_width(ch)
        if w or not out:
            out.append([ch, w])
            continue
        out[-1][0] += ch
        if ch == "\ufe0f" and out[-1][1] == 1:
            out[-1][1] = 2
    return out


def text_width(text):
    """Terminal columns text takes (see width_clusters)."""
    return sum(w for _, w in width_clusters(text))


def cut_to_width(text, limit):
    """text cut to at most limit columns, ending in … when it was cut. A
    character keeps its marks and variation selector."""
    if text_width(text) <= limit:
        return text
    out, used = [], 1  # room for the …
    for cluster, w in width_clusters(text):
        if used + w > limit:
            break
        out.append(cluster)
        used += w
    return "".join(out) + "…"


def fit_parts(variants, width=None, color=False):
    """The first form that fits in width (less the 4 columns Claude Code keeps),
    rendered; the shortest one cut down when none does."""
    def render(parts):
        if not color:
            return "".join(t for t, _ in parts)
        return "".join("\033[%sm%s\033[0m" % (c, t) if c else t for t, c in parts)

    limit = max(width - 4, 10) if width else None
    for parts in variants:
        if limit is None or sum(text_width(t) for t, _ in parts) <= limit:
            return render(parts)
    return cut_to_width(" ".join("".join(t for t, _ in variants[-1]).split()), limit)


def statusline_text(project, name, width=None, color=False, snap=None):
    return fit_parts(statusline_variants(project, name, snap), width, color)


def project_kind(project):
    """"repo" for ROOT/.rex-crew/crew.json, else "home"."""
    path = getattr(project, "config_path", "") or ""
    return "repo" if os.path.basename(os.path.dirname(path)) == CONFIG_DIR else "home"


def claude_info(data):
    """The JSON Claude Code passes a status line, as a dict ({} when unreadable)."""
    try:
        info = json_loads(data) if data and data.strip() else {}
    except Exception:  # bad JSON, and JSON nested past the recursion limit
        return {}
    return info if isinstance(info, dict) else {}


def _field(info, *path):
    for key in path:
        if not isinstance(info, dict):
            return None
        info = info.get(key)
    return info


def tokens_text(n):
    if n >= 999500:
        return "%.1fM" % (n / 1e6)
    if n >= 1000:
        return "%dk" % round(n / 1000.0)
    return str(n)


def home_path(path):
    home = os.path.expanduser("~")
    if path == home or path.startswith(home + "/"):
        return "~" + path[len(home):]
    return path


def info_variants(info, project=None, name=None):
    """Claude Code's own facts for the second line, longest form first: model,
    effort, context used, and the directory when it isn't the project root.
    Only what the JSON says: effort is absent when the model doesn't take one,
    and the crew's setting may not be what runs. [] when there is neither a
    model nor a context figure."""
    model = _field(info, "model", "display_name") or _field(info, "model", "id")
    effort = _field(info, "effort", "level")
    model = " ".join(model.split()) if isinstance(model, str) and model.strip() else None
    effort = " ".join(effort.split()) if isinstance(effort, str) and effort.strip() else None
    ctx = tokens = None
    pct = _field(info, "context_window", "used_percentage")
    if isinstance(pct, (int, float)) and not isinstance(pct, bool) and math.isfinite(pct):
        pct = min(100.0, max(0.0, float(pct)))
        color = "32" if pct < 50 else "33" if pct < 80 else "31"
        ctx = ("ctx %d%%" % round(pct), color)
        usage = _field(info, "context_window", "current_usage")
        if isinstance(usage, dict):
            n = 0
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
                v = usage.get(k)
                n += v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0
            if n:
                tokens = (" (%s)" % tokens_text(n), "2")
    where = None
    cwd = _field(info, "workspace", "current_dir") or info.get("cwd")
    if isinstance(cwd, str) and cwd:
        root = getattr(project, "root", None)
        if root is None:
            where = home_path(cwd)
        elif os.path.realpath(cwd) != os.path.realpath(root):
            rel = os.path.relpath(os.path.realpath(cwd), os.path.realpath(root))
            where = rel if not rel.startswith("..") else home_path(cwd)

    def join(items):
        parts = []
        for item in items:
            if not item:
                continue
            if parts:
                parts.append((" · ", "2"))
            parts += item
        return parts

    if not model and not ctx:
        return []  # nothing from Claude Code worth a line
    m = [(model, None)] if model else None
    e = [("effort %s" % effort, None)] if effort else None
    e_short = [(effort, None)] if effort else None
    c = [ctx] + ([tokens] if tokens else []) if ctx else None
    c_short = [ctx] if ctx else None
    w = [(where, "36")] if where else None
    forms = [join([m, e, c, w]), join([m, e, c_short, w]), join([m, e, c_short]),
             join([m, e_short, c_short]), join([m, c_short]), join([c_short or m])]
    return [f for f in forms if f]


def user_config_path():
    """This machine's rex-crew settings (not a crew's)."""
    return os.path.join(config_home(), "config.json")


def read_user_config():
    try:
        cfg = read_json(user_config_path(), {})
    except CrewError:
        return {}
    return cfg if isinstance(cfg, dict) else {}


def parse_base_mode(value):
    """"show", "run", None (off), or False when the value isn't one of them."""
    if value is None or value is False or value in ("off", "false", "none", ""):
        return None
    if value in ("show", "run"):
        return value
    return False


def base_mode(project=None):
    """What to do with the user's own Claude Code statusLine command: the crew's
    "statusline": {"base": ...}, else this machine's config.json, else off."""
    for cfg in ([project.config] if project is not None else []) + [read_user_config()]:
        line = cfg.get("statusline") if isinstance(cfg, dict) else None
        if isinstance(line, dict) and "base" in line:
            mode = parse_base_mode(line["base"])
            return mode or None
    return None


def set_base_mode(args):
    mode = args.set_base
    value = None if mode == "default" else (mode if mode in ("show", "run") else False)
    if args.machine:
        path = user_config_path()
        try:
            with open(path) as f:
                cfg = json_loads(f.read())
        except FileNotFoundError:
            cfg = {}
        except (OSError, ValueError):  # unreadable, or not JSON: never overwrite it
            cfg = None
        if not isinstance(cfg, dict):
            raise CrewError("%s isn't a JSON object; fix or remove %s" % (path, path))
        line = cfg.get("statusline")
        if not isinstance(line, dict):
            line = cfg["statusline"] = {}
        if value is None:
            line.pop("base", None)
        else:
            line["base"] = value
        if not line:
            cfg.pop("statusline", None)
        os.makedirs(config_home(), exist_ok=True)
        write_json(user_config_path(), cfg)
        where = "this machine (%s)" % user_config_path()
    else:
        project = resolve_project(args.project)
        with project.lock():
            line = project.config.get("statusline")
            if not isinstance(line, dict):
                line = project.config["statusline"] = {}
            if value is None:
                line.pop("base", None)
            else:
                line["base"] = value
            if not line:
                project.config.pop("statusline", None)
            project.save_config()
        where = "crew %s" % project.name
    words = {"show": "runs and is shown under the crew line",
             "run": "runs in the background; its output isn't shown",
             False: "doesn't run"}
    if value is None:
        print("%s: base status line setting cleared (%s)" % (where, "falls back to this "
              "machine's" if not args.machine else "off unless a crew sets it"))
    else:
        print("%s: your own Claude Code statusLine command %s" % (where, words[value]))
    print("  Claude Code panes pick it up on their next status line refresh.")


def statusline_identity(args):
    """(project, member name) of the pane the status line is drawn in, or None."""
    if args.project:
        project = resolve_project(args.project)
        name = args.name or caller_identity(project)
    else:
        ident = identify_block(os.environ.get("REX_BLOCK"))
        env = None if ident else env_identity()
        if ident:
            project, name = load_project_by_name(ident[0]), ident[1]
        elif env and env[1] and env[0] in load_registry():
            project, name = load_project_by_name(env[0]), env[1]
        else:
            return None
        name = args.name or name
    if name != "leader" and not project.member(name):
        return None
    return project, name


def crew_statusline(args, width=None, color=False, ident=None):
    ident = ident or statusline_identity(args)
    if not ident:
        return None
    project, name = ident
    snap = read_snapshot(project)
    if snap is None:
        try:
            ensure_relay(project, fix_stuck=False)  # e.g. Rex restarted, nothing started it
        except OSError:
            pass
    return statusline_text(project, name, width, color, snap)


def claude_statusline_setting():
    return {"type": "command", "command": "%s %s" % (cli_name(), CLAUDE_STATUSLINE_MARK),
            "padding": 0, "refreshInterval": STATUSLINE_REFRESH}


def claude_base_command(info):
    """The user's own Claude Code status line command, which ours shows under the crew line."""
    dirs = []
    ws = info.get("workspace") if isinstance(info.get("workspace"), dict) else {}
    for d in (ws.get("project_dir"), ws.get("current_dir"), info.get("cwd")):
        if isinstance(d, str) and d and d not in dirs:
            dirs.append(d)
    paths = []
    for d in dirs:
        paths += [os.path.join(d, ".claude", "settings.local.json"),
                  os.path.join(d, ".claude", "settings.json")]
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    paths.append(os.path.join(config_dir, "settings.json"))
    for path in paths:
        try:
            settings = read_json(path, {})
        except CrewError:
            continue
        line = settings.get("statusLine") if isinstance(settings, dict) else None
        command = line.get("command") if isinstance(line, dict) else None
        if isinstance(command, str) and command.strip() and \
                CLAUDE_STATUSLINE_MARK not in command and line.get("type", "command") == "command":
            return command
    return None


def claude_base_lines(data):
    """The user's own status line output, from a cache that is refreshed in the background.

    That command can be slow (seconds), and Claude Code cancels a status line
    that is still running when the next refresh is due, so it never runs in
    the foreground here.
    """
    try:
        info = json_loads(data) if data.strip() else {}
    except ValueError:
        info = {}
    if not isinstance(info, dict):
        info = {}
    command = claude_base_command(info)
    if not command:
        return []
    transcript = info.get("transcript_path") or ""
    try:
        size = os.path.getsize(transcript) if transcript else 0
    except OSError:
        size = 0
    key = hashlib.sha1(json.dumps(
        [command, transcript, size, os.environ.get("COLUMNS"), info.get("rate_limits"),
         (info.get("model") or {}).get("id") if isinstance(info.get("model"), dict) else None],
        sort_keys=True, default=str).encode()).hexdigest()
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(info.get("session_id") or "none"))[:80]
    cache = os.path.join(state_home(), "statusline", sid + ".json")
    try:
        cached = read_json(cache, {}) or {}
    except CrewError:
        cached = {}
    lines = cached.get("lines") if isinstance(cached.get("lines"), list) else []
    try:
        fresh = cached.get("key") == key and \
            wall() - float(cached.get("time") or 0) < BASE_CACHE_TTL
    except (TypeError, ValueError):
        fresh = False
    if not fresh:
        start_base_refresh(cache, key, command, data)
    return [str(line) for line in lines]


def start_base_refresh(cache, key, command, data):
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache + ".lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return  # a refresh is already running
        fcntl.flock(f, fcntl.LOCK_UN)
    tmp = "%s.in.%d" % (cache, os.getpid())
    with open(tmp, "w") as f:
        f.write(data)
    os.replace(tmp, cache + ".in")
    detach(self_command("statusline", "--claude-refresh", cache, "--key", key,
                        "--base-command", command),
           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
           stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
           env=self_env(outliving_env()))


def claude_base_refresh(args):
    cache = args.claude_refresh
    lock = open(cache + ".lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    try:
        with open(cache + ".in") as f:
            data = f.read()
    except OSError:
        data = ""
    try:
        # REX_CREW_STATUSLINE tells the command it runs under the crew line.
        out = subprocess.run(["/bin/sh", "-c", args.base_command], input=data, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=dict(os.environ, REX_CREW_STATUSLINE="1"),
                             timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    lines = out.rstrip("\n").split("\n") if out.strip() else []
    write_json(cache, {"key": args.key, "time": wall(), "lines": lines})
    week = wall() - 7 * 86400
    for path in glob.glob(os.path.join(os.path.dirname(cache), "*")):
        try:
            if os.path.getmtime(path) < week:
                os.remove(path)
        except OSError:
            pass


def project_statusline_path(project):
    return os.path.join(project.root, ".claude", "settings.local.json")


def install_project_statusline(project):
    """Show the crew status line in every Claude Code session in the project.

    It goes in the project's .claude/settings.local.json, which Claude Code
    reloads, so a leader that is already running picks it up too. Panes that
    are not part of the crew show only the model/effort/context line (and the
    user's own status line when the "base" setting asks for it).
    Returns a note for the user, or None when nothing changed.
    """
    path = project_statusline_path(project)
    rel = os.path.relpath(path, project.root)
    try:
        settings = read_json(path, {})
    except CrewError:
        return "left %s alone: it isn't valid JSON" % rel
    if not isinstance(settings, dict):
        return "left %s alone: it doesn't hold a JSON object" % rel
    current = settings.get("statusLine")
    wanted = claude_statusline_setting()
    if current == wanted:
        return None
    if current and CLAUDE_STATUSLINE_MARK not in str((current or {}).get("command", "")):
        return ("kept the statusLine already in %s, so Claude Code panes started outside "
                "rex-crew won't show the crew line" % rel)
    settings["statusLine"] = wanted
    write_json(path, settings)
    exclude_from_git(project.root, rel)
    return "crew status line: added to %s" % rel


def remove_project_statusline(project):
    path = project_statusline_path(project)
    try:
        settings = read_json(path, {})
    except CrewError:
        return False
    line = settings.get("statusLine") if isinstance(settings, dict) else None
    if not isinstance(line, dict) or CLAUDE_STATUSLINE_MARK not in str(line.get("command", "")):
        return False
    del settings["statusLine"]
    if settings:
        write_json(path, settings)
    else:
        os.remove(path)
    return True


def exclude_from_git(root, relpath):
    """Keep a local file out of git when nothing ignores it yet."""
    try:
        ignored = subprocess.run(["git", "-C", root, "check-ignore", "-q", relpath],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if ignored.returncode != 1:
            return  # ignored already (0), or not a git work tree (128)
        out = subprocess.run(["git", "-C", root, "rev-parse", "--git-path", "info/exclude"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if out.returncode != 0 or not out.stdout.strip():
            return
        path = out.stdout.strip()
        if not os.path.isabs(path):
            path = os.path.join(root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write("/%s\n" % relpath)
    except OSError:
        pass


def cmd_statusline(args):
    if args.claude_refresh:
        return claude_base_refresh(args)
    if args.set_base:
        return set_base_mode(args)
    if args.machine:
        raise CrewError("--machine goes with --set-base")
    if args.remove:
        project = resolve_project(args.project)
        print("removed the crew status line from %s" % project_statusline_path(project)
              if remove_project_statusline(project) else "no crew status line to remove")
        return
    width = args.width
    if width is None:
        try:
            width = int(os.environ.get("COLUMNS") or 0) or None
        except ValueError:
            width = None
    if args.claude:
        # Claude Code shows nothing when this fails, so never fail.
        try:
            data = sys.stdin.read()
        except Exception:
            data = ""
        try:
            info = claude_info(data)
        except Exception:
            info = {}
        lines = []
        project = name = None
        try:
            ident = statusline_identity(args)
            if ident:
                project, name = ident
        except Exception:
            pass
        if project is not None:
            try:
                lines.append(crew_statusline(args, width, color=True, ident=(project, name)))
            except Exception:
                pass
        try:
            variants = info_variants(info, project, name)
            if variants:
                lines.append(fit_parts(variants, width, color=True))
        except Exception:
            pass
        try:
            mode = args.base or base_mode(project)
            if mode in ("show", "run"):
                base = claude_base_lines(data)
                if mode == "show":
                    lines += base
        except Exception:
            pass
        lines = [l for l in lines if l]
        if lines:
            print("\n".join(lines))
        return
    line = crew_statusline(args, width, color=args.color)
    if line:
        print(line)


# ---------------------------------------------------------------------------
# Commands


def refuse_non_utf8(*options):
    """Refuse the first of (what to call it, value or list of values) that
    isn't valid UTF-8, before anything is written. argv keeps such bytes as
    lone surrogates, which a JSON file can't hold."""
    for label, value in options:
        for v in value if isinstance(value, list) else [value]:
            if isinstance(v, str):
                try:
                    v.encode("utf-8")
                except UnicodeEncodeError:
                    raise CrewError("%s isn't valid UTF-8" % label)


def new_crew_config(name, leader, crew_specs):
    cfg = {
        "version": 1,
        "project": name,
        "leader": {"agent": leader},
        "layout": {"leader_ratio": DEFAULT_LEADER_RATIO},
        "brief": "",
        "crew": [],
    }
    for spec in crew_specs or []:
        cname, _, agent = spec.partition(":")
        cfg["crew"].append({"name": cname, "agent": agent or "claude", "role": ""})
    return cfg


def name_taken(name, config_path):
    """The other crew.json that already uses this project name, or None."""
    real = os.path.realpath(config_path)
    home = home_config_path(name)
    if os.path.isfile(home) and os.path.realpath(home) != real:
        return home
    entry = load_registry().get(name)
    theirs = registered_config(entry) if entry else None
    if theirs and os.path.realpath(theirs) != real:
        return theirs
    return None


def home_crews_on(root, but=None):
    return sorted(n for n, h in home_crews().items() if h["root"] == root and n != but)


def cmd_init(args):
    refuse_non_utf8(("--root", args.root), ("--leader", args.leader), ("--crew", args.crew),
                    ("--effort", args.effort), ("--model", args.model))
    root = os.path.realpath(args.root or os.getcwd())
    refuse_non_utf8(("this directory's path", root))
    name = args.name or slugify(os.path.basename(root))
    if not NAME_RE.match(name) or name in RESERVED_NAMES:
        raise CrewError("bad project name %r (use a-z, 0-9, - and _)" % name)
    if args.in_repo:
        path = repo_config_path(root)
    else:
        path = home_config_path(name)
    if os.path.exists(path) and not args.force:
        raise CrewError("%s already exists (pass --force to overwrite)" % path)
    if args.in_repo:
        homes = home_crews_on(root)
        if homes:
            raise CrewError("the home crew %s already works in %s; a repo crew there would "
                            "take over from it. Use `rex-crew -p %s move --to-repo` to move "
                            "it into the repo" % (", ".join(homes), root, homes[0]))
    taken = name_taken(name, path)
    if taken:
        raise CrewError("the project name %r is already used by %s; pass --name to pick "
                        "another" % (name, taken))
    if not args.in_repo:
        if os.path.isfile(repo_config_path(root)):
            raise CrewError("%s has a repo crew (%s), which wins over a home crew for the "
                            "same directory; move it with `rex-crew move --to-home`, or pass "
                            "--in-repo" % (root, repo_config_path(root)))
        others = home_crews_on(root, but=name)
        if others:
            raise CrewError("the home crew %s already works in %s; one directory takes one "
                            "home crew" % (", ".join(others), root))
        if not os.path.isdir(root):
            raise CrewError("%s is not a directory" % root)
    if args.leader not in AGENT_PRESETS:
        print("note: %r is not a built-in agent; define it under \"agents\"" % args.leader,
              file=sys.stderr)
    cfg = new_crew_config(name, args.leader, args.crew)
    defaults = {k: getattr(args, k) for k in SETTINGS if getattr(args, k)}
    notes = []
    if defaults:  # checked before anything is written
        view = Project.__new__(Project)
        view.config, view.config_path = cfg, path
        for key, value in sorted(defaults.items()):
            notes += apply_default(view, key, value)
            notes.append("default %s %s for %s" % (key, value, default_reach(view, key)))
    if not args.in_repo:
        cfg["root"] = root
    validate_config(cfg, path)
    write_json(path, cfg)
    if args.in_repo:
        with open(os.path.join(root, CONFIG_DIR, ".gitignore"), "w") as f:
            f.write(REPO_CREW_IGNORE)
    register(name, root, path)
    print("created %s (%s crew %r for %s, leader %s, %d crew)" % (
        path, "repo" if args.in_repo else "home", name, root, args.leader, len(cfg["crew"])))
    for note in notes:
        print("  %s" % note)


# -- Moving a crew between the repo and home ----------------------------------

def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def write_new(path, data):
    """Write bytes to path through a temp file; refuse if path exists."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "wb") as f:
        f.write(data)
    if os.path.exists(path):
        os.remove(tmp)
        raise CrewError("%s appeared while moving; nothing was changed" % path)
    os.rename(tmp, path)


def crew_json_bytes(cfg):
    return (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def git_says(root, *args):
    """Run git in root; its exit status, or None when git or a repo is missing."""
    try:
        # Only its exit status is read: what it prints (a path, which may hold
        # any bytes) is never decoded.
        p = subprocess.run(["git", "-C", root] + list(args), capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.returncode


def git_tracks(root, path):
    return git_says(root, "ls-files", "--error-unmatch", "--", os.path.relpath(path, root)) == 0


def read_ignore(path):
    """A .gitignore's text, to tell rex-crew's own two from the user's: None
    when it can't be read, "" (nobody's own) when it isn't valid UTF-8."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None
    except ValueError:
        return ""


def keep_file(path):
    """How to put a file back as it is now (gone, if it isn't there): a step
    for all_or_nothing()'s undo list."""
    try:
        data = read_bytes(path)
    except OSError:
        data = None

    def put_back():
        if data is None:
            if os.path.isfile(path):
                os.remove(path)
        elif not os.path.isfile(path) or read_bytes(path) != data:
            with open(path, "wb") as f:
                f.write(data)
    return put_back


@contextlib.contextmanager
def all_or_nothing(undo):
    """The steps of a move that come after its copy was checked. When one
    fails, what was done is taken back (undo: steps, the last one first), and
    the move is refused in one line: nothing was moved. Without this the
    crew was left in both places, and the repo's copy is the one that wins."""
    try:
        yield
    except (OSError, CrewError) as e:
        why = os_error_text(e) if isinstance(e, OSError) else str(e)
        failed = []
        for step in reversed(undo):
            try:
                step()
            except OSError as e2:
                failed.append(os_error_text(e2))
        if failed:
            raise CrewError("%s; undoing the move failed too (%s)" % (why, "; ".join(failed)))
        raise CrewError("%s; nothing was moved" % why)


def move_to_home(project):
    if project.kind == "home":
        raise CrewError("%s is already a home crew (%s)" % (project.name, project.config_path))
    target_dir = os.path.join(crews_dir(), project.name)
    if os.path.exists(target_dir):
        raise CrewError("%s already exists; nothing was moved" % target_dir)
    others = home_crews_on(project.root)
    if others:
        raise CrewError("the home crew %s already works in %s; nothing was moved"
                        % (", ".join(others), project.root))
    cfg = read_json(project.config_path)
    cfg["project"] = project.name
    cfg["root"] = project.root
    brief = read_bytes(project.brief_path) if os.path.isfile(project.brief_path) else None
    # Build the new folder beside its final place, check it, then rename it in.
    os.makedirs(crews_dir(), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".%s.moving-" % project.name, dir=crews_dir())
    try:
        with open(os.path.join(tmp, CONFIG_FILE), "wb") as f:
            f.write(crew_json_bytes(cfg))
        if brief is not None:
            with open(os.path.join(tmp, "brief.md"), "wb") as f:
                f.write(brief)
        if read_json(os.path.join(tmp, CONFIG_FILE)) != cfg or (
                brief is not None and read_bytes(os.path.join(tmp, "brief.md")) != brief):
            raise CrewError("the copy in %s doesn't match; nothing was moved" % tmp)
        if os.path.exists(target_dir):
            raise CrewError("%s appeared while moving; nothing was moved" % target_dir)
        os.rename(tmp, target_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    undo = [lambda: shutil.rmtree(target_dir)]
    with all_or_nothing(undo):
        moved = Project(config_path=os.path.join(target_dir, CONFIG_FILE))
        if (moved.name, moved.root, moved.members()) != (project.name, project.root,
                                                         project.members()):
            raise CrewError("%s doesn't load as the same crew" % moved.config_path)
        removed = [project.config_path]
        undo.append(keep_file(project.config_path))
        os.remove(project.config_path)
        if brief is not None:
            undo.append(keep_file(project.brief_path))
            os.remove(project.brief_path)
            removed.append(project.brief_path)
        # The repo crew's .gitignore (from init or move --to-repo) would show up
        # in git as untracked now that nothing else is there; the outbox-only
        # one ignores itself. A tracked or user-edited .gitignore is left alone.
        ignore = os.path.join(project.definition_dir, ".gitignore")
        if read_ignore(ignore) == REPO_CREW_IGNORE and not git_tracks(project.root, ignore):
            undo.append(keep_file(ignore))
            with open(ignore, "w") as f:
                f.write(OUTBOX_ONLY_IGNORE)
        undo.append(keep_file(registry_path()))
        register(moved.name, moved.root, moved.config_path)
    return moved, removed, []


def move_to_repo(project):
    if project.kind == "repo":
        raise CrewError("%s is already a repo crew (%s)" % (project.name, project.config_path))
    if not os.path.isdir(project.root):
        raise CrewError("the crew's root %s is not a directory; nothing was moved"
                        % project.root)
    target = repo_config_path(project.root)
    target_brief = os.path.join(project.root, CONFIG_DIR, "brief.md")
    for path in (target, target_brief):
        if os.path.exists(path):
            raise CrewError("%s already exists; nothing was moved" % path)
    cfg = read_json(project.config_path)
    cfg.pop("root", None)
    cfg["project"] = project.name
    brief = read_bytes(project.brief_path) if os.path.isfile(project.brief_path) else None
    folder = os.path.dirname(target)
    made_folder = not os.path.isdir(folder)
    os.makedirs(folder, exist_ok=True)
    ignore = os.path.join(folder, ".gitignore")
    written = []

    def drop_copy():
        for path in written:
            os.remove(path)
        if made_folder:
            try:
                os.rmdir(folder)
            except OSError:
                pass  # something else is in it by now
    try:
        write_new(target, crew_json_bytes(cfg))
        written.append(target)
        if brief is not None:
            write_new(target_brief, brief)
            written.append(target_brief)
        moved = Project(project.root)
        if (read_json(target) != cfg or (brief is not None and
                                         read_bytes(target_brief) != brief) or
                (moved.name, moved.members()) != (project.name, project.members())):
            raise CrewError("the copy in %s doesn't match; nothing was moved" % folder)
    except BaseException:
        drop_copy()
        raise
    undo = [drop_copy]
    with all_or_nothing(undo):
        # A .gitignore that ignores the whole folder (made for a home crew's
        # outbox) would hide crew.json from git: swap it for the repo crew's.
        current = read_ignore(ignore)
        if current is None or current == OUTBOX_ONLY_IGNORE:
            undo.append(keep_file(ignore))
            with open(ignore, "w") as f:
                f.write(REPO_CREW_IGNORE)
        removed = [project.config_path]
        undo.append(keep_file(project.config_path))
        os.remove(project.config_path)
        if brief is not None:
            undo.append(keep_file(project.brief_path))
            os.remove(project.brief_path)
            removed.append(project.brief_path)
        notes = []
        left = sorted(os.listdir(project.definition_dir))
        if left:
            notes.append("kept %s: it still holds %s"
                         % (project.definition_dir, ", ".join(left)))
        else:
            undo.append(lambda: os.mkdir(project.definition_dir))
            os.rmdir(project.definition_dir)
        if git_says(project.root, "check-ignore", "-q", "--",
                    os.path.relpath(target, project.root)) == 0:
            notes.append("warning: git ignores %s, so it won't be committed; check the repo's "
                         ".gitignore files (`git check-ignore -v %s`)"
                         % (target, os.path.relpath(target, project.root)))
        undo.append(keep_file(registry_path()))
        register(moved.name, moved.root, moved.config_path)
    return moved, removed, notes


def cmd_move(args):
    project = resolve_project(args.project)
    with project.lock():
        if args.to_home:
            moved, removed, notes = move_to_home(project)
        else:
            moved, removed, notes = move_to_repo(project)
    print("moved crew %s to %s" % (moved.name, moved.where()))
    for path in removed:
        print("  removed %s" % path)
    for note in notes:
        print("  %s" % note)
    if moved.kind == "home":
        print("  if the repo tracked those files in git, commit their removal")
    else:
        print("  the crew is now in the repo; commit %s if you want it shared"
              % os.path.dirname(moved.config_path))


def cmd_add(args):
    project = resolve_project(args.project)
    if not NAME_RE.match(args.name) or args.name in RESERVED_NAMES:
        raise CrewError("bad crew name %r" % args.name)
    refuse_non_utf8(("--role", args.role), ("--cwd", args.cwd), ("--arg", args.arg),
                    ("--effort", args.effort), ("--model", args.model))
    member = project.member(args.name)
    created = member is None
    if created:
        member = {"name": args.name, "agent": args.agent or "claude", "role": ""}
        project.config["crew"].append(member)
    if args.agent:
        project.set_field(member, "agent", args.agent)
    if args.role is not None:
        project.set_field(member, "role", args.role)
    if args.cwd is not None:
        project.set_field(member, "cwd", args.cwd)
    if args.arg is not None:
        member["args"] = list(args.arg)
    project.preset(member["agent"])  # validates the agent name
    notes = []
    for key in SETTINGS:
        value = getattr(args, key)
        if value is not None:
            notes += apply_setting(project, member, key, value)
    for key in SETTINGS:  # an agent change can make a kept setting invalid
        if member.get(key) and getattr(args, key) is None and args.agent:
            note = check_setting(project, member["agent"], key, member[key])
            if note:
                notes.append(note)
    project.save_config()
    if created:
        print("added crew member %s (%s). Run `rex-crew up` to start it."
              % (args.name, member["agent"]))
        # Agent members: any preset that starts a program (the shell starts none).
        agents = [m for m in project.config["crew"]
                  if project.preset(m.get("agent") or "claude").get("start") is not None]
        if len(agents) > CREW_HINT_SIZE:
            notes.append(
                "%d agents in the crew now. Past %d, coordination usually costs more than it "
                "adds on coding work: give each extra one its own parallel area (a directory or "
                "a worktree with --cwd), or keep the work with fewer members"
                % (len(agents), CREW_HINT_SIZE))
    else:
        print("updated crew member %s (%s). It takes effect on `rex-crew restart %s`."
              % (args.name, member["agent"], args.name))
    for note in notes:
        print("  note: %s" % note)


CLEAR_VALUES = ("", "default")
# `add` notes it past this many agent members (not the leader, not plain
# shells); see docs/research/multi-agent-crews.md.
CREW_HINT_SIZE = 3


def apply_setting(project, target, key, value):
    """Set or clear (value "default") an effort or model on a member, the
    leader or the crew defaults (target is the dict to change). Notes to print."""
    if value in CLEAR_VALUES:
        target.pop(key, None)
        return []
    notes = []
    agents = [target["agent"]] if target.get("agent") else \
        sorted({m["agent"] for m in project.members()})
    for agent in agents:
        try:
            note = check_setting(project, agent, key, value)
        except CrewError:
            if target.get("agent"):
                raise
            note = "%s doesn't take effort %r; its members start without it" % (agent, value)
        if note:
            notes.append(note)
    for m in [target] if target.get("agent") else []:
        raw = raw_setting_args(project.preset(m["agent"]), m, key)
        if raw:
            notes.append("\"args\" sets the %s too (%s) and wins; remove it with "
                         "`rex-crew add %s --arg ...` to use this setting"
                         % (key, " ".join(raw), m.get("name", "")))
    target[key] = value
    return notes


def apply_default(project, key, value, agent=None):
    """Set or clear (value "default") a crew default in project.config. The
    effort is shared: refused when no agent of the crew (the leader's included)
    takes it, a note for those that don't. The model is per agent, the leader's
    agent unless given. Returns the notes to print."""
    defaults = project.config.setdefault("defaults", {})
    leader_agent = project.leader_cfg()["agent"]
    member_agents = {m["agent"] for m in project.members()}
    notes = []
    if key == "effort":
        if agent:
            raise CrewError("--agent goes with model; the effort default is shared and each "
                            "agent checks it against its own levels")
        if value in CLEAR_VALUES:
            defaults.pop("effort", None)
        else:
            takers, levels = [], {}
            for a in sorted(member_agents | {leader_agent}):
                preset = known_preset(project, a)
                if preset is None:  # not built in or defined: passed through
                    takers.append(a)
                    continue
                if not setting_supported(preset, "effort"):
                    if a in member_agents:
                        notes.append("%s has no effort option; its members ignore it" % a)
                    continue
                if effort_levels(preset) and value not in effort_levels(preset):
                    levels[a] = effort_levels(preset)
                    if a in member_agents:
                        notes.append("%s doesn't take effort %r; its members start without it"
                                     % (a, value))
                else:
                    takers.append(a)
            if not takers and levels:
                raise CrewError("no agent of this crew takes effort %r (%s)" % (value, "; ".join(
                    "%s: %s" % (a, ", ".join(lv)) for a, lv in sorted(levels.items()))))
            defaults["effort"] = value
    else:
        # A named --agent must exist (a typo would store a model nobody gets);
        # the leader's own agent passes through like it does everywhere else.
        preset = project.preset(agent) if agent else known_preset(project, leader_agent)
        agent = agent or leader_agent
        models = default_models(project)
        if value in CLEAR_VALUES:
            models.pop(agent, None)
        else:
            if preset is not None and not setting_supported(preset, "model"):
                raise CrewError("%s has no model option" % agent)
            models[agent] = value
            if agent not in member_agents:
                notes.append("no crew member runs %s yet" % agent)
        if models:
            defaults["model"] = models
        else:
            defaults.pop("model", None)
    if not defaults:
        project.config.pop("defaults", None)
    return notes


def known_preset(project, agent):
    try:
        return project.preset(agent)
    except CrewError:
        return None


def default_reach(project, key, agent=None):
    """Which members a crew default reaches, as text."""
    if key == "model":
        agent = agent or project.leader_cfg()["agent"]
        members = [m for m in project.members() if m["agent"] == agent]
        what = "%s members" % agent
    else:
        members = project.members()
        what = "crew members"
    use = [m["name"] for m in members if not m.get(key)]
    own = [m["name"] for m in members if m.get(key)]
    text = "%s: %s" % (what, ", ".join(use) or "none yet")
    if own:
        text += "; %s keep their own" % ", ".join(own)
    return text


def cmd_set(args):
    project = resolve_project(args.project)
    refuse_non_utf8(("the value", args.value))
    who = args.target
    with project.lock():
        if args.agent and who is not None:
            raise CrewError("--agent goes with the crew default; --for already names who")
        if who is None:
            notes = apply_default(project, args.key, args.value, args.agent)
            project.save_config()
            target = None
        elif who == "leader":
            target = project.config.setdefault("leader", {"agent": "claude"})
            target.setdefault("agent", "claude")
        else:
            target = project.member(who)
            if target is None:
                raise CrewError("no crew member %r" % who)
        if target is not None:
            notes = apply_setting(project, target, args.key, args.value)
            project.save_config()
    shown = "cleared" if args.value in CLEAR_VALUES else args.value
    if who is None:
        print("crew default %s: %s, for %s. They pick it up on `rex-crew restart NAME`."
              % (args.key, shown, default_reach(project, args.key, args.agent)))
    elif who == "leader":
        print("leader %s: %s. It applies when rex-crew next starts the leader "
              "(a running leader is not changed)." % (args.key, shown))
    else:
        print("%s %s: %s. It takes effect on `rex-crew restart %s`." % (who, args.key, shown, who))
    for note in notes:
        print("  note: %s" % note)
    for line in settings_summary(project):
        print("  " + line)


def cmd_remove(args):
    project = resolve_project(args.project)
    if not project.member(args.name):
        raise CrewError("no crew member named %r" % args.name)
    project.config["crew"] = [m for m in project.members() if m["name"] != args.name]
    project.save_config()
    with project.lock():
        rec = project.state["crew"].pop(args.name, None)
        # A pane id that isn't text names no pane (a state file edited by hand).
        block = text_or(rec.get("block_id"), None) if rec else None
        err = None
        if args.close and block:
            err = Rex().close_block(block)
        project.save_state()
    print("removed %s" % args.name)
    if err:
        raise CrewError("but its pane %s is still open: %s" % (block, err))


def panes_to_start(project, world, adopt_block=None):
    """Who ensure_up() would start a pane or agent for: the leader (unless
    this pane is adopted as it) and each member, when the tab is new or its
    pane is missing or only runs a shell; and, when the leader moves to
    another tab, the members whose panes it closes and opens again there."""
    if adopt_block and world.alive(adopt_block):
        here = world.blocks[adopt_block]["window_id"]
    else:
        where = project_window(project, world)
        here = where[1] if where else None

    def runs_agent(block):
        proc = world.proc(block) if world.alive(block) else None
        return proc is not None and not is_shell_process(proc)

    names = []
    lead = project.slot("leader").get("block_id")
    if adopt_block is None and (here is None or not runs_agent(lead)):
        names.append("leader")
    for m in project.members():
        block = project.slot(m["name"]).get("block_id")
        if here is None or not runs_agent(block) or \
                (adopt_block and world.blocks[block]["window_id"] != here):
            names.append(m["name"])
    return names


def ensure_up(rex, project, world, adopt_block=None, session_hint=None, fresh=False,
              focus_new=True):
    """Make sure the project's tab exists with every pane, and agents run in them.

    Returns a dict describing the result.
    """
    register(project.name, project.root, project.config_path)
    project.check_startable(panes_to_start(project, world, adopt_block))  # before any change
    created = False
    lead = project.slot("leader")
    if adopt_block:
        current = lead.get("block_id")
        if current and current != adopt_block and world.alive(current):
            where = world.blocks[current]
            raise CrewError(
                "project %r already has a leader pane in another tab (%s); run "
                "`rex-crew open %s` to go there, or pass --force to lead from here"
                % (project.name, where["window_id"], project.name), code=2)
        if current != adopt_block:
            # A new leader pane. Keep the old leader's session so `up --lead` can
            # resume it; an agent already running here reports its own.
            kept = {k: v for k, v in lead.items() if k == "session"}
            lead.clear()
            lead.update(kept)
        lead.update({"block_id": adopt_block, "agent": project.leader_cfg()["agent"],
                     "adopted": True})
        if "started_at" not in lead:
            lead["started_at"] = now_iso()
    where = project_window(project, world)
    if where is None:
        session_id = session_hint or project.state.get("session_id")
        if not session_id or session_id not in {s["session_id"] for s in rex.sessions()}:
            sessions = rex.sessions()
            if not sessions:
                created_session = rex.api("session.create", {"label": project.name})
                session_id = created_session.get("session_id")
                rex._sessions = None  # the cached list doesn't have the new session
            else:
                session_id = sessions[0]["session_id"]
        # Panes from an older tab are gone; start over.
        project.state["crew"] = {n: {k: v for k, v in r.items() if k in ("session",)}
                                 for n, r in project.state["crew"].items()}
        keep_session = lead.get("session")
        lead.clear()
        if keep_session:
            lead["session"] = keep_session
        window_id = create_window(rex, project, session_id, project.members(), focus=focus_new)
        world.blocks = rex.blocks_index()
        created = True
        where = (session_id, window_id)
    session_id, window_id = where
    project.state["session_id"] = session_id
    project.state["window_id"] = window_id
    moved = []
    if adopt_block:
        # The leader now works from this tab. Crew panes left in another tab
        # would run the same sessions twice: close them, and they open again
        # here and resume their sessions.
        for name, rec in sorted(project.state["crew"].items()):
            b = rec.get("block_id")
            if world.alive(b) and world.blocks[b]["window_id"] != window_id:
                err = rex.close_block(b)
                if err:  # it stays where it is, still this member's pane
                    print("rex-crew: couldn't move %s's pane here: %s" % (name, err),
                          file=sys.stderr)
                    continue
                world.blocks.pop(b, None)
                world.forget(b)
                rec.pop("block_id", None)
                moved.append(name)
    missing = [m for m in project.members()
               if not world.alive(project.slot(m["name"]).get("block_id"))]
    add_crew_panes(rex, project, world, session_id, window_id, missing)
    if not created:
        rex.api("session.set_window_label", {"window_id": window_id, "label": project.name},
                session=session_id, check=False)
        label_panes(rex, project, world)
    sync_sessions(rex, project, world)
    started = heal(rex, project, world, include_leader=adopt_block is None, fresh=fresh)
    project.save_state()
    statusline_note = None
    if any(m["agent"] == "claude" for m in [project.leader_cfg()] + project.members()):
        statusline_note = install_project_statusline(project)
    ensure_relay(project, rex.bin)
    return {"project": project.name, "root": project.root, "session_id": session_id,
            "window_id": window_id, "created_window": created, "statusline": statusline_note,
            "added": [m["name"] for m in missing], "moved": moved,
            "started": [{"name": n, "command": shell_join(a)} for n, a in started]}


def cmd_up(args):
    rex = Rex()
    project = resolve_project(args.project)
    block = os.environ.get("REX_BLOCK")
    if not block:
        raise CrewError("`rex-crew up` must run inside a Rex pane (REX_BLOCK is not set); "
                        "use `rex-crew open` from elsewhere")
    ident = identify_block(block)
    if ident and ident[1] != "leader":
        raise CrewError("this pane is crew member %r of %r; run `up` from the leader pane"
                        % (ident[1], ident[0]))
    world = World(rex)
    if not world.alive(block):
        raise CrewError("this pane (%s) is not open in Rex" % block)
    lead_argv = None
    with project.lock():
        if args.force:
            lead = project.slot("leader")
            if lead.get("block_id") != block:
                lead.pop("block_id", None)
        if args.lead:
            project.check_startable(["leader"])  # before this tab changes
        result = ensure_up(rex, project, world, adopt_block=block, fresh=args.fresh)
        if args.lead:
            lead_argv = leader_argv(project, fresh=args.fresh)
            project.save_state()
    report_up(result, args.json)
    if lead_argv:
        # This terminal becomes the leader.
        sys.stdout.flush()
        os.chdir(project.root)
        try:
            os.execvp(lead_argv[0], lead_argv)
        except OSError as e:
            raise CrewError("could not start the leader (%s): %s" % (lead_argv[0], e))


def leader_argv(project, fresh=False):
    """The command that starts or resumes the leader agent, recorded in state."""
    project.check_startable(["leader"])
    return agent_argv(project, project.leader_cfg(), project.slot("leader"), fresh=fresh)


def cmd_open(args):
    if not is_local_host(args.host):
        return cmd_open_remote(args)
    rex = Rex()
    project = resolve_project(args.name or args.project)
    session_hint = args.session
    if not session_hint and os.environ.get("REX_BLOCK"):
        world0 = rex.blocks_index()
        b = world0.get(os.environ["REX_BLOCK"])
        if b:
            session_hint = b["session_id"]
    world = World(rex)
    with project.lock():
        result = ensure_up(rex, project, world, session_hint=session_hint, fresh=args.fresh,
                           focus_new=not args.no_focus)
        flush_pending(rex, project, World(rex))
    if not args.no_focus:
        focus(rex, result["session_id"], result["window_id"], args.client)
    report_up(result, args.json)


def app_clients(clients):
    """The Rex apps (not CLIs) in a `rex client ls --json` answer."""
    out = []
    for c in (clients or {}).get("clients") or []:
        info = c.get("info") or {}
        if info.get("kind") == "app" and c.get("connection_state", "connected") == "connected":
            out.append(c)
    return out


def pick_local_app(apps, session_id=None, wanted=None):
    """The app to switch: the one named, else the one showing this pane's session,
    else the only app. None when it can't tell."""
    if wanted:
        exact = [c for c in apps if wanted in (c.get("client_id"),
                                               (c.get("info") or {}).get("label"))]
        if exact:
            return exact[0] if len(exact) == 1 else None
        # An ID suffix, as `rex client ls` shows it, and only when exactly one app
        # has it: an ambiguous one picks nothing rather than the wrong app.
        ends = [c for c in apps if len(wanted) >= 4
                and (c.get("client_id") or "").endswith(wanted)]
        return ends[0] if len(ends) == 1 else None
    if session_id:
        mine = [c for c in apps if session_id in (c.get("session_ids") or [])]
        if len(mine) == 1:
            return mine[0]
    return apps[0] if len(apps) == 1 else None


def same_app_on_host(apps, app):
    """This app's own connection to another host: the app with the same label."""
    label = (app.get("info") or {}).get("label")
    same = [c for c in apps if (c.get("info") or {}).get("label") == label]
    return same[0] if len(same) == 1 else None


def rex_apps(rex_bin, prefix, timeout):
    """(the Rex apps a server lists, None and why when it can't list them)."""
    code, out, err = run_rex(rex_bin, prefix + ["client", "ls", "--json"], timeout)
    if code != 0:
        return None, first_line(err) or "no answer"
    try:
        return app_clients(json_loads(out or "{}")), None
    except ValueError:
        return None, "unreadable client list"


def local_app(rex_bin, client=None, session=None, timeout=10.0):
    """(this machine's Rex app to switch, None and why). client names it (an
    action passes the app that ran it); else the one showing session (or this
    pane's), else the only one."""
    apps, err = rex_apps(rex_bin, [], timeout)
    if apps is None:
        return None, "could not list Rex apps: %s" % err
    my_session = session
    if my_session is None and os.environ.get("REX_BLOCK") and not client:
        code, out, _ = run_rex(rex_bin, ["whoami", "--json"], timeout)
        if code == 0:
            try:
                my_session = (json_loads(out or "{}") or {}).get("session_id")
            except ValueError:
                pass
    app = pick_local_app(apps, my_session, client)
    if app is None:
        if client:
            return None, "no Rex app %s here" % (
                "…" + client[-6:] if client.startswith("client:") else repr(client))
        return None, ("%d Rex apps are connected; pass --client to choose one" % len(apps)
                      if apps else "no Rex app is connected")
    return app, None


def show_tab(rex_bin, app, host, session_id, window_id, timeout=10.0):
    """Ask app (this machine's Rex app) to show a tab. (None, False) when it
    did, else (why, slow): slow when the host didn't answer or couldn't list
    its apps, as opposed to a quick refusal. A tab on another host is asked for
    only through the app's own connection to that host: this machine's server
    doesn't have that session, and the app answers a session.select for it
    with "Go to Session could not be completed"."""
    select = ["do", "session.select", "--args",
              json.dumps({"session_id": session_id, "window_id": window_id})]
    deadline = mono() + timeout
    left = lambda: max(0.5, deadline - mono())
    if host is None:
        code, _, err1 = run_rex(rex_bin, ["-C", app["client_id"]] + select, timeout)
        if code == 0:
            return None, False
    else:
        remote_apps, err = rex_apps(rex_bin, ["-S", host], timeout)
        if remote_apps is None:
            return "could not list the Rex apps on %s: %s" % (host_short(host), err), True
        remote = same_app_on_host(remote_apps, app)
        if remote is None:
            return ("this Rex app isn't connected to %s; connect to it in the app"
                    % host_short(host)), False
        code, _, err1 = run_rex(rex_bin, ["-S", host, "-C", remote["client_id"]] + select,
                                left())
        if code == 0:
            return None, False
        if code is None:  # no answer in time
            return "%s didn't answer: %s" % (host_short(host), err1), True
    why = re.sub(r"^error:\s*", "", first_line(err1), flags=re.I) or "it refused"
    if "remote control" not in why.lower():
        why += "; switching from the CLI needs Remote Control on in the app"
    return "the Rex app didn't switch to it: %s" % why, False


def switch_app(rex_bin, host, session_id, window_id, client=None, timeout=10.0,
               session=None):
    """Ask this machine's Rex app to show a tab, here or on another host.
    Returns None on success, else a sentence saying why it didn't. Client
    actions need Remote Control on in the app. session names the session the
    caller looks at, to pick the app when several are connected. timeout is
    for the whole of it."""
    deadline = mono() + timeout
    app, why = local_app(rex_bin, client, session, min(2.0, timeout))
    if app is None:
        return why
    return show_tab(rex_bin, app, host, session_id, window_id,
                    max(0.5, deadline - mono()))[0]


def check_not_this_machine(rex_bin, host, timeout):
    """Refuse a host that turns out to be this machine's own server."""
    there = server_host_id(rex_bin, host, timeout)
    if there is None:
        code, _, err = run_rex(rex_bin, ["-S", host, "--timeout", "%gs" % timeout, "whoami",
                                         "--json"], timeout + 2)
        raise CrewError("%s: %s" % (host, re.sub(r"^error:\s*", "", first_line(err),
                                                    flags=re.I) or "no answer"))
    if there == server_host_id(rex_bin, None, timeout):
        raise CrewError("%s answered as this machine's own Rex server (its address may not "
                        "answer, and Rex fell back to this one); nothing was opened. For a "
                        "project here, run `rex-crew open NAME`" % host)


# Keys of `open --json` that hold lists (notes, problems and skipped come
# from newer versions of open; listing them is harmless where they're absent).
OPEN_LIST_KEYS = ("added", "moved", "started", "notes", "problems", "skipped")


def normalize_lua_lists(result):
    """An open result that came through Lua, shaped like a local `open --json`.
    Lua has one table type, so an empty list arrives as {} and a list can
    arrive as {"1": .., "2": ..}. A local open has no object-valued keys, so
    every empty {} becomes [], and the known list keys always are lists."""
    out = dict(result)
    for key, value in list(out.items()):
        if value == {}:
            out[key] = []
        elif key in OPEN_LIST_KEYS and isinstance(value, dict):
            try:
                out[key] = [v for _, v in sorted(value.items(), key=lambda kv: int(kv[0]))]
            except (TypeError, ValueError):
                out[key] = list(value.values())
    for key in ("added", "moved", "started"):
        if not isinstance(out.get(key), list):
            out[key] = list(out.get(key) or [])
    return out


def cmd_open_remote(args):
    """`open --host HOST NAME`: open or repair the tab on HOST, then show it here."""
    name = args.name or args.project
    if not name:
        raise CrewError("name the project to open on %s (see `rex-crew projects --host %s`)"
                        % (args.host, args.host))
    if args.fresh or args.session:
        raise CrewError("--fresh and --session don't work with --host; run `rex-crew open` "
                        "on that host instead")
    rex_bin = find_rex()
    timeout = OPEN_TIMEOUT if args.timeout is None else args.timeout
    deadline = mono() + timeout  # for the host's part; the switch adds 5 s at most
    check_not_this_machine(rex_bin, args.host, min(timeout, HOST_TIMEOUT * 2))
    result = host_action(rex_bin, args.host, "crew_open", {"project": name},
                         timeout=max(1.0, deadline - mono()))
    if not isinstance(result, dict) or not result.get("session_id"):
        raise CrewError("%s: crew_open returned no tab" % args.host)
    result = normalize_lua_lists(result)
    result["host"] = args.host
    note = None
    if not args.no_focus:
        note = switch_app(rex_bin, args.host, result["session_id"], result.get("window_id"),
                          args.client, timeout=5.0)
    result["switched"] = (not args.no_focus) and note is None
    if result["switched"]:
        mark_slow(args.host, None)  # it answers: the cycle keys may ask it again
    if note:
        result["switch_why"] = short_switch_why(note)
        result["host_name"] = host_short(args.host)
        note = "opened, but " + note
        result["switch_error"] = note
        print("rex-crew: %s" % note, file=sys.stderr)
    report_up(result, args.json)


def report_up(result, as_json):
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    where = " on %s" % result["host"] if result.get("host") else ""
    print("project %s%s: %s %s" % (result.get("project"), where,
                                   "opened new tab" if result.get("created_window") else "tab",
                                   result.get("window_id")))
    if result.get("moved"):
        print("  moved here from the old tab: %s" % ", ".join(result["moved"]))
    if result.get("added"):
        print("  added panes: %s" % ", ".join(result["added"]))
    for s in result.get("started") or []:
        print("  started %-12s %s" % (s["name"], short(s["command"], 100)))
    if not result.get("started") and not result.get("added"):
        print("  every pane is already running")
    if result.get("statusline"):
        print("  %s" % result["statusline"])


def member_rows(rex, project, world, learned=None):
    """One row per member (leader first): its pane, agent state and pending
    messages. learned, a dict, collects the launch records read on the way
    (see launched_record) for remember_launched."""
    pending = [e for e in read_log(project)
               if e.get("status") == "pending" and not e.get("control")]
    rows = []
    for m in [project.leader_cfg()] + project.members():
        slot = project.slot(m["name"])
        block = slot.get("block_id")
        row = {"name": m["name"], "agent": m["agent"], "role": m.get("role", ""),
               "block_id": block, "pane": "open" if world.alive(block) else "missing",
               "running": False, "state": None, "msg": None, "session": slot.get("session"),
               "state_reported": None,
               "pending": sum(1 for e in pending if e["to"] == m["name"])}
        for key in SETTINGS:
            value, source, where = effective_setting(project, m, key)
            row[key] = {"value": value, "source": source}
            if where:
                row[key]["from"] = where
        if m["name"] in (project.state.get("recrew_pending") or {}):
            row["recrew_pending"] = recrew_pending_label(
                project, m["name"], project.state["recrew_pending"][m["name"]].get("action"))
        if world.alive(block):
            proc = world.proc(block)
            plain = project.preset(m["agent"]).get("start") is None
            row["running"] = plain or (proc is not None and not is_shell_process(proc))
            row["shell"] = plain
            if plain and proc is not None and is_shell_process(proc):
                row["state"] = "shell"
            st = None if plain else rex.program_state(block, slot.get("session"))
            if not plain and row["running"]:
                row["state_reported"] = bool(st and st.get("state"))
            if st:
                row["state"], row["msg"] = st.get("state"), st.get("msg")
                if st.get("tasks"):
                    row["background"] = st["tasks"]
            if row.get("recrew_pending") and row["running"] and not plain and \
                    "background" not in row and (st or {}).get("state") in QUIET_STATES:
                # Why an idle member's restart still waits (recrew_state): a
                # version without task records shows them only on screen.
                n = background_tasks(rex, block, st, m["agent"])
                if n:
                    row["background"] = n
            if not plain and row["running"]:
                rec, new = launched_record(project, m, slot, proc)
                if new and learned is not None:
                    learned[m["name"]] = (block, rec)
                for key in SETTINGS:
                    if rec is None or key not in rec or \
                            row[key]["source"] in ("plain shell", "not taken"):
                        continue
                    if rec[key] != row[key]["value"]:
                        row[key]["running"] = rec[key]  # the new one applies on restart
        rows.append(row)
    return rows


def process_command(pid):
    """A process's command line as ps shows it, or ""."""
    try:
        return subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def flag_value(command, flags):
    """The value a command line gives one of flags (--effort high, --effort=high,
    -c model_reasoning_effort="high"), or None."""
    words = command.split()
    for i, word in enumerate(words):
        for f in flags:
            if word == f and i + 1 < len(words):
                return words[i + 1].strip("'\"")
            if word.startswith(f + "="):
                return word[len(f) + 1:].strip("'\"")
    return None


def launched_record(project, member, slot, proc):
    """(what a running agent was started with, as {"pid", "effort", "model"};
    whether that was learned just now and should be saved), or (None, False)
    when there is no command line to read.

    rex-crew records it when it launches an agent (agent_argv; the pid is
    filled in at the first look). An agent started otherwise, or before
    rex-crew recorded it, is read from its command line once (one ps for all
    settings): a setting's flag, else the agent's own default. A new pid (the
    agent was restarted by hand) is read again."""
    pid = ((proc or {}).get("foreground") or {}).get("pid")
    rec = slot.get("launched")
    if isinstance(rec, dict) and rec.get("pid") in (None, pid):
        if rec.get("pid") is None and pid:
            return dict(rec, pid=pid), True
        return rec, False
    command = process_command(pid) if pid else ""
    if not command:
        return None, False
    preset = known_preset(project, member["agent"]) or {}
    rec = {"pid": pid}
    for key in SETTINGS:
        flags = preset.get(key + "_flags")
        if flags:
            rec[key] = flag_value(command, flags) or agent_own_default(project, member, key)[0]
    return rec, True


def remember_launched(project, learned):
    """Save launch records member_rows learned ({name: (block, record)}), for
    panes that still hold the same block. Takes project.lock()."""
    if not learned:
        return
    with project.lock():
        for name, (block, rec) in learned.items():
            slot = project.slot(name)
            if slot.get("block_id") == block:
                slot["launched"] = rec
        project.save_state()


def collect_status(rex, project):
    world = World(rex)
    with project.lock():
        if sync_sessions(rex, project, world):
            project.save_state()
        flush_pending(rex, project, world)
    learned = {}
    rows = member_rows(rex, project, world, learned)
    remember_launched(project, learned)
    where = project_window(project, world)
    if where:
        write_snapshot(project, rows, where[1])
        ensure_relay(project, rex.bin)
    return {"project": project.name, "root": project.root,
            "window_id": where[1] if where else None,
            "session_id": where[0] if where else None,
            "relay": relay_running(project), "outbox": len(outbox_files(project)),
            "mail": unread_mail_count(project),
            "members": rows}


SOURCE_TAGS = {"member": "", "leader": "", "defaults": "defaults", "user default": "user"}


def setting_cell(setting):
    """An effort or model for the status table: the value, and where it comes
    from unless the member set it itself."""
    if "running" in setting:  # changed, not yet restarted
        return "%s, %s until restart" % (setting.get("value") or "-",
                                         setting["running"] or "default")
    if not setting.get("value"):
        return "-"
    tag = SOURCE_TAGS.get(setting.get("source"), "")
    return "%s (%s)" % (setting["value"], tag) if tag else setting["value"]


def cmd_status(args):
    rex = Rex()
    project = resolve_project(args.project)
    status = collect_status(rex, project)
    problem = rex_loader_problem(rex_config_path())
    if args.json:
        if problem:
            status["warnings"] = [problem]
        print(json.dumps(status, indent=2, ensure_ascii=False))
        return
    tab = status["window_id"] or "not open (run `rex-crew open %s`)" % project.name
    print("project %s  root %s\ntab %s  relay %s%s" % (
        project.name, project.root, tab, "running" if status["relay"] else "stopped",
        "  outbox %d waiting" % status["outbox"] if status["outbox"] else ""))
    if status.get("mail"):
        print("leader mail: %d unread (`%s mail next`)" % (status["mail"], project.cli()))
    print("%-12s %-9s %-8s %-9s %-16s %-14s %s" % ("NAME", "AGENT", "PANE", "STATE", "EFFORT",
                                                  "MODEL", "DETAIL"))
    for r in status["members"]:
        state = row_state(r)
        detail = r["msg"] or r["role"] or ""
        if r.get("state_reported") is False:
            detail = "[agent reports no state] %s" % detail
        if r["pending"]:
            detail = "[%d pending] %s" % (r["pending"], detail)
        if r.get("recrew_pending"):
            detail = "[%s pending: %s] %s" % (r["recrew_pending"], "background tasks"
                                              if r.get("background") and r["state"] in
                                              QUIET_STATES else "re-crew", detail)
        print("%-12s %-9s %-8s %-9s %-16s %-14s %s" % (
            r["name"], r["agent"], r["pane"], state, setting_cell(r["effort"]),
            setting_cell(r["model"]), short(detail, 60)))
    sources = {r[k].get("from") for r in status["members"] for k in SETTINGS
               if r[k]["source"] == "user default"}
    if sources:
        print("(user) = the agent's own default, from %s; set one with `%s set effort LEVEL "
              "[--for NAME]` or `%s recrew`" % (", ".join(sorted(sources)), project.cli(),
                                                project.cli()))
    if problem:
        print("warning: " + problem)


def message_text(words):
    """The message of `send` and `report`: its words, or else all of stdin,
    read as UTF-8 whatever the locale says, with \r\n and a lone \r as \n
    (as text mode reads them). A message that isn't valid UTF-8 is refused
    before anything is written: neither the mailbox, the log nor an outbox
    file can hold it (this was a traceback, and `send` left a half-written
    file in the outbox)."""
    if words:
        refuse_non_utf8(("the message", words))
        return " ".join(words)
    if sys.stdin is None:  # closed: an empty message (this was a traceback)
        return ""
    stdin = getattr(sys.stdin, "buffer", None)
    if stdin is None:  # a stdin that is text already
        return sys.stdin.read()
    try:
        text = stdin.read().decode("utf-8")
    except UnicodeDecodeError:
        raise CrewError("the message isn't valid UTF-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def cmd_send(args):
    project = resolve_project(args.project)
    refuse_non_utf8(("--from", args.sender))
    sender = args.sender or caller_identity(project)
    text = message_text(args.message)
    if not text.strip():
        raise CrewError("empty message")
    if args.to == "all":
        targets = [m["name"] for m in project.members()
                   if project.preset(m["agent"]).get("start") and m["name"] != sender]
    else:
        targets = [t for t in args.to.split(",") if t]
    for t in targets:
        if t != "leader" and not project.member(t):
            raise CrewError("no crew member named %r (crew: %s)"
                            % (t, ", ".join(m["name"] for m in project.members()) or "none"))
    results = send_message(project, sender, targets, text, force=args.force)
    failed = False
    for target, status, reason in results:
        if status == "delivered":
            print("delivered to %s" % target)
        elif status == "mailed":
            print("delivered to %s (mailbox %s; the leader reads it when its turn is over)"
                  % (target, reason))
        elif status == "outbox":
            print("queued for %s: %s" % (target, reason))
        else:
            failed = True
            print("not delivered to %s yet: %s" % (target, reason))
    if failed:
        print("the project's relay retries it every few seconds (`rex-crew log --pending`)")
        sys.exit(3)


def cmd_report(args):
    args.to = "leader"
    args.force = False
    cmd_send(args)


def cmd_peek(args):
    rex = Rex()
    project = resolve_project(args.project)
    if args.name != "leader" and not project.member(args.name):
        raise CrewError("no crew member named %r" % args.name)
    block = project.slot(args.name).get("block_id")
    if not block or not isinstance(block, str):
        raise CrewError("%s has no pane yet" % args.name)
    p = rex.run(["capture"] + block_target(block) + ["--trim", "--unwrap"])
    lines = [ln.rstrip() for ln in p.stdout.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    if args.compact:
        lines = [ln for ln in lines if ln.strip()]
    print("\n".join(lines[-args.lines:]))


def stop_agent(rex, block, proc):
    """Bring a pane back to its shell prompt."""
    for _ in range(3):
        rex.key(block, "ctrl+c")
        nap(0.5)
        proc = rex.process(block)
        if proc is None or is_shell_process(proc):
            return True
    fg = (proc or {}).get("foreground") or {}
    pid = fg.get("pid")
    if pid:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.kill(int(pid), sig)
            except (ProcessLookupError, PermissionError):
                pass
            nap(1.0)
            proc = rex.process(block)
            if proc is None or is_shell_process(proc):
                return True
    return False


def cmd_restart(args):
    rex = Rex()
    project = resolve_project(args.project)
    member = project.leader_cfg() if args.name == "leader" else project.member(args.name)
    if not member:
        raise CrewError("no crew member named %r" % args.name)
    world = World(rex)
    with project.lock():
        why = None if args.force else restart_busy(rex, project, world, member)
        if why:
            raise CrewError("%s %s; use --force to restart anyway" % (args.name, why))
        argv = restart_member(rex, project, world, member, fresh=args.fresh)
        project.save_state()
    ensure_relay(project, rex.bin)
    print("restarted %s: %s" % (args.name, shell_join(argv) if argv else "(shell)"))


def restart_busy(rex, project, world, member):
    """Why a restart would cut a member's agent off mid-work (it's working,
    or idle with background tasks a restart kills), else None. A stopped,
    idle or done agent, or a plain shell pane, restarts as asked."""
    slot = project.slot(member["name"])
    block = slot.get("block_id")
    if not world.alive(block) or project.preset(member["agent"]).get("start") is None:
        return None
    proc = world.proc(block)
    if proc is None or is_shell_process(proc):
        return None
    st = rex.program_state(block, slot.get("session")) or {}
    if st.get("state") == "working":
        return "is working" + (" (%s)" % short(st["msg"], 60) if st.get("msg") else "")
    if st.get("state") in ("idle", "done"):
        n = background_tasks(rex, block, st, member["agent"])
        if n:
            return "has %d background task%s running" % (n, "" if n == 1 else "s")
    return None


def restart_member(rex, project, world, member, fresh=False):
    """Stop the agent in a member's pane and start it again (resuming its
    session unless fresh). Returns the command typed. Hold project.lock()."""
    name = member["name"]
    project.check_startable([name])  # before its agent is stopped
    slot = project.slot(name)
    block = slot.get("block_id")
    if not world.alive(block):
        raise CrewError("%s has no open pane; run `rex-crew open`" % name)
    learn_session(rex, project, member, slot, world.proc(block))
    if not is_shell_process(world.proc(block)):
        if not stop_agent(rex, block, world.proc(block)):
            raise CrewError("could not stop the agent in %s's pane" % name)
    return launch(rex, project, member, slot, fresh=fresh)


# ---------------------------------------------------------------------------
# Re-crew: re-plan the crew from a declarative plan
#
# `rex-crew recrew --plan FILE` takes the crew as it should be: every member
# with its agent, role, effort, model and cwd, plus the crew defaults and the
# leader's effort and model. Members the plan leaves out are removed; a key the
# plan leaves out of a member keeps its value, and null clears it. crew.json is
# written in one step, unknown keys kept. Then the running crew is brought in
# line, never interrupting anyone: a member whose start command changed (agent,
# effort, model, cwd, args) restarts only when idle or done, and otherwise is
# left as "restart pending" until `recrew --apply-pending` or the relay finds
# it idle. A new session when the agent or folder changed, else the old one
# resumed. A member whose role alone changed is told in one message (its brief
# reads the role from crew.json). New members open as `up` opens them. A
# removed member's pane closes only with --close, and only when idle; messages
# still queued for it are kept in the log as "orphaned" and reported.

PLAN_MEMBER_KEYS = ("agent", "role", "effort", "model", "cwd", "args")
PLAN_SECTION_KEYS = {"defaults": SETTINGS, "leader": SETTINGS}
READY_STATES = ("idle", "done", "shell", "missing")
RECREW_REMOVED_KEEP = 7 * 86400  # seconds a removed member's reports are still taken
COSTLY_EFFORTS = ("xhigh", "max", "ultra")


def read_plan(path):
    try:
        text = sys.stdin.read() if path == "-" else open(path).read()
    except OSError as e:
        raise CrewError("can't read the plan %s: %s" % (path, e))
    try:
        plan = json_loads(text)
    except ValueError as e:
        raise CrewError("the plan is not valid JSON: %s" % e)
    if not isinstance(plan, dict) or not isinstance(plan.get("crew"), list):
        raise CrewError("the plan is a JSON object with \"crew\": a list of members "
                        "({\"name\", \"agent\", \"role\", \"effort\", \"model\", \"cwd\"})")
    return plan


def plan_config(project, plan, dry_run=False):
    """(the crew.json the plan asks for, notes). A copy of the current one with
    the plan's changes; keys the plan doesn't know are kept. Raises CrewError
    for a bad plan, before anything changes."""
    cfg = copy.deepcopy(project.config)
    old = {m["name"]: m for m in cfg.get("crew") or []}
    crew, seen, dropped = [], set(), []
    for spec in plan["crew"]:
        name = spec.get("name") if isinstance(spec, dict) else None
        if not name or not NAME_RE.match(name) or name in RESERVED_NAMES:
            raise CrewError("plan: bad member name %r (a-z, 0-9, - and _; not %s)"
                            % (name, ", ".join(sorted(RESERVED_NAMES))))
        if name in seen:
            raise CrewError("plan: %s appears twice" % name)
        seen.add(name)
        unknown = sorted(set(spec) - set(PLAN_MEMBER_KEYS) - {"name"})
        if unknown:
            raise CrewError("plan: %s has unknown key(s) %s (it takes %s)"
                            % (name, ", ".join(unknown), ", ".join(PLAN_MEMBER_KEYS)))
        member = copy.deepcopy(old.get(name) or {"name": name, "agent": "claude", "role": ""})
        for key in PLAN_MEMBER_KEYS:
            if key not in spec:
                continue
            value = spec[key]
            if key == "role":
                member["role"] = value or ""
            elif value is None or value == "" or value == []:
                member.pop(key, None)
            elif key == "args" and not (isinstance(value, list)
                                        and all(isinstance(a, str) for a in value)):
                raise CrewError("plan: %s's args must be a list of strings" % name)
            elif key != "args" and not isinstance(value, str):
                raise CrewError("plan: %s's %s must be a string" % (name, key))
            else:
                member[key] = value
        member.setdefault("agent", "claude")
        if name in old and spec.get("agent") and spec["agent"] != old[name].get("agent"):
            # Another agent: the old one's effort, model and args (those the
            # plan doesn't give again) mean nothing to a plain shell pane.
            preset = known_preset(project, spec["agent"])
            if preset is not None and preset.get("start") is None:
                gone = [k for k in ("effort", "model", "args")
                        if k not in spec and member.pop(k, None) is not None]
                if gone:
                    listed = " and ".join([", ".join(gone[:-1]), gone[-1]] if len(gone) > 1
                                          else gone)
                    dropped.append("%s is a plain shell pane now: its %s %s dropped"
                                   % (name, listed, "will be" if dry_run else
                                      "was" if len(gone) == 1 else "were"))
        crew.append(member)
    cfg["crew"] = crew
    for section, keys in PLAN_SECTION_KEYS.items():
        if section not in plan:
            continue
        given = plan[section]
        if not isinstance(given, dict):
            raise CrewError("plan: %r must be an object" % section)
        unknown = sorted(set(given) - set(keys))
        if unknown:
            raise CrewError("plan: %s takes %s, not %s" % (section, ", ".join(keys),
                                                            ", ".join(unknown)))
        target = cfg.setdefault(section, {})
        for key, value in given.items():
            if value is None or value == "" or value == {}:
                target.pop(key, None)
            else:
                target[key] = value
        if section == "defaults" and not target:
            cfg.pop("defaults", None)
    validate_config(cfg, project.config_path)
    new = project_with_config(project, cfg)
    notes = list(dropped)
    for m in [new.leader_cfg()] + new.members():
        new.preset(m["agent"])  # an agent nobody defined
        for key in SETTINGS:
            if m.get(key):
                note = check_setting(new, m["agent"], key, m[key])  # raises for a bad level
                if note:
                    notes.append("%s: %s" % (m["name"], note))
        effort = member_setting(new, m, "effort")[0]
        if effort in COSTLY_EFFORTS:
            notes.append("%s runs at effort %s, the costliest; keep it only if asked"
                         % (m["name"], effort))
    effort = (cfg.get("defaults") or {}).get("effort")
    for m in new.members():
        if not m.get("effort") and effort:
            levels = (known_preset(new, m["agent"]) or {}).get("efforts")
            if levels and effort not in levels:
                notes.append("%s: %s doesn't take the default effort %r; it starts without it"
                             % (m["name"], m["agent"], effort))
    return cfg, notes


def project_with_config(project, cfg):
    other = copy.copy(project)
    other.config = cfg
    other.read_as = read_member_fields(cfg, other.state)
    return other


def launch_view(project, member):
    """What a member's start command depends on, with the crew's defaults
    applied: a change in any of it needs a restart."""
    preset = project.preset(member["agent"])
    if preset.get("start") is None:
        # A plain shell pane: no agent to pass an effort, model or args to.
        return {"agent": member["agent"], "effort": None, "model": None,
                "cwd": project.member_cwd(member), "args": []}
    view = {"agent": member["agent"], "cwd": project.member_cwd(member),
            "args": list(member.get("args") or [])}
    for key in SETTINGS:
        # A setting the agent doesn't take (OpenCode has no effort) changes
        # nothing it is started with: no restart for it.
        view[key] = (member_setting(project, member, key)[0]
                     if setting_supported(preset, key) else None)
    return view


def shown_setting(project, member, key, value):
    """A setting for the diff: the value, or what the agent runs with instead
    when the crew sets none ("xhigh (from ~/.claude/settings.json)")."""
    if value or key not in SETTINGS:
        return value
    found = effective_setting(project, member, key)
    return setting_text(*found) if found[0] else None


def recrew_diff(project, cfg):
    """How the plan's crew.json (cfg) differs from the current one."""
    new = project_with_config(project, cfg)
    old_members = {m["name"]: m for m in project.members()}
    new_members = {m["name"]: m for m in new.members()}
    diff = {"added": [], "removed": [], "changed": [], "role": [], "same": [], "leader": {}}
    for name, m in new_members.items():
        if name not in old_members:
            diff["added"].append({"name": name, "agent": m["agent"], "role": m.get("role", ""),
                                  "effort": effective_setting(new, m, "effort")[:2],
                                  "model": effective_setting(new, m, "model")[:2]})
            continue
        before, after = launch_view(project, old_members[name]), launch_view(new, m)
        fields = {k: [shown_setting(project, old_members[name], k, before[k]),
                      shown_setting(new, m, k, after[k])]
                  for k in before if before[k] != after[k]}
        old_role, new_role = old_members[name].get("role") or "", m.get("role") or ""
        entry = {"name": name}
        if old_role != new_role:
            entry["role"] = [old_role, new_role]
        if fields:
            entry["fields"] = fields
            # Another agent's session can't be resumed, nor a session begun in
            # another folder (Claude Code keeps them per folder).
            entry["fresh"] = "agent" in fields or "cwd" in fields
            entry["cd"] = after["cwd"] if "cwd" in fields else None
            diff["changed"].append(entry)
        elif "role" in entry:
            diff["role"].append(entry)
        else:
            diff["same"].append(name)
    diff["removed"] = [n for n in old_members if n not in new_members]
    before, after = launch_view(project, project.leader_cfg()), launch_view(new, new.leader_cfg())
    diff["leader"] = {k: [shown_setting(project, project.leader_cfg(), k, before[k]),
                          shown_setting(new, new.leader_cfg(), k, after[k])]
                      for k in ("effort", "model") if before[k] != after[k]}
    return diff


RECREW_DONE = {"restart": "restarted {}", "close": "closed {}",
               # now a plain shell pane: its agent was stopped, or had exited
               "stop": "stopped the old agent of {}", "exited": "the old agent of {} has exited"}


def recrew_done_text(d):
    return RECREW_DONE[d["action"]].format(d["name"])


def recrew_pending_label(project, name, action):
    """How a pending re-crew action reads: a restart of a member that is a
    plain shell pane now only stops its old agent."""
    if action == "restart" and project.member(name) and is_plain_shell(project, name):
        return "agent stop"
    return action


def recrew_state(rex, world, project, name):
    """Whether a member can be restarted or closed now: idle, done, shell (no
    agent runs), missing (no pane), or what it's doing (working, blocked,
    unknown when it reports nothing)."""
    if rex is None:
        return "unknown"
    slot = project.slot(name)
    block = slot.get("block_id")
    if not world.alive(block):
        return "missing"
    proc = world.proc(block)
    if proc is None:
        return "unknown"
    if is_shell_process(proc):
        if old_agent_in_pane(project, name):
            # The old agent has exited: from now on this is a plain shell pane,
            # and an agent the user starts in it is theirs, never stopped.
            slot["agent"] = project.member(name)["agent"]
            slot.pop("session", None)
            slot.pop("started_at", None)
        return "shell"
    member = project.member(name)
    if member and is_plain_shell(project, name):
        if not old_agent_in_pane(project, name):
            return "working"  # a plain shell pane running a command: never type into it
        # It was an agent until this re-crew: what runs there is that agent,
        # judged by its own report; with none, it may be anything (the user
        # left it, or ran something else): "unknown", stop it yourself.
    st = rex.program_state(block, slot.get("session"))
    state = (st or {}).get("state") or "unknown"
    if state in ("idle", "done") and background_tasks(
            rex, block, st, slot.get("agent") or (member or {}).get("agent")):
        return "background tasks"  # idle, but a restart would kill them
    return state


OLD_AGENT_UNKNOWN = ("%s is a plain shell pane now, but what runs in it reports no state: "
                     "stop it yourself (re-crew types nothing there); the pane then stays a "
                     "plain shell")


def old_agent_in_pane(project, name):
    """The agent a member's pane was started with, when the crew now makes it
    a plain shell pane (a re-crew changed it) and that agent wasn't stopped
    yet; else None."""
    if not is_plain_shell(project, name):
        return None
    was = project.slot(name).get("agent")
    if not was or was == (project.member(name) or {}).get("agent"):
        return None
    preset = known_preset(project, was)
    return was if preset is not None and preset.get("start") else None


def recrew_restart(rex, project, world, member, fresh=False, cd=None):
    """Restart a member's agent with its new settings (hold project.lock()):
    stop it, cd to its new folder if it moved, start it (a new session when
    fresh). Returns the command typed."""
    project.check_startable([member["name"]])  # before its agent is stopped
    slot = project.slot(member["name"])
    block = slot.get("block_id")
    proc = world.proc(block)
    if not fresh:
        learn_session(rex, project, member, slot, proc)
    if proc is not None and not is_shell_process(proc):
        if not stop_agent(rex, block, proc):
            raise CrewError("could not stop the agent in %s's pane" % member["name"])
    world.forget(block)
    if fresh:
        slot.pop("session", None)
        slot.pop("started_at", None)
    if project.preset(member["agent"]).get("start") is None:
        # Now a plain shell pane: the old agent is stopped and nothing is typed
        # (a cd typed there would be the only command; it opens there next time).
        slot["agent"] = member["agent"]
        slot.pop("session", None)
        slot.pop("started_at", None)
        return None
    if cd:
        rex.key(block, "ctrl+e")
        rex.key(block, "ctrl+u")
        rex.type_text(block, "cd " + shlex.quote(cd))
        rex.key(block, "enter")
    return launch(rex, project, member, slot, fresh=fresh)


def message_gist(text, width=80):
    return short(" ".join((text or "").split()), width)


def apply_recrew(rex, project, world, cfg, diff, close=False):
    """Write the plan's crew.json and bring the running crew in line (hold
    project.lock(); rex None when Rex is out of reach: only the config
    changes). Returns what happened; "tell" lists (name, text) to send once the
    lock is released."""
    res = {"restarted": [], "stopped": [], "exited": [], "pending": [], "opened": [], "started": [], "tell": [],
           "closed": [], "left_open": [], "orphaned": [], "notes": []}
    project.config = cfg
    project.read_as = read_member_fields(cfg, project.state)
    project.save_config()  # written whole and renamed into place
    pend = project.state.setdefault("recrew_pending", {})
    # Who left, so their last reports still reach the leader (see process_outbox).
    gone = project.state.setdefault("recrew_removed", {})
    for name in diff["removed"]:
        gone[name] = now_iso()
    for a in diff["added"]:
        gone.pop(a["name"], None)
    cutoff = wall() - RECREW_REMOVED_KEEP
    for name, at in list(gone.items()):
        if (iso_time(at) or 0) < cutoff:
            gone.pop(name)
    if not gone:
        project.state.pop("recrew_removed", None)
    # Removed members.
    entries = read_log(project)
    held = False
    for name in diff["removed"]:
        for e in entries:
            if e.get("to") == name and e.get("status") == "pending":
                e.update({"status": "orphaned",
                          "reason": "%s left the crew (re-crew); not delivered" % name})
                held = True
                res["orphaned"].append({"to": name, "id": e.get("id"), "from": e.get("from"),
                                        "text": message_gist(e.get("text"))})
        state = recrew_state(rex, world, project, name)
        slot = project.state["crew"].get(name) or {}
        block = slot.get("block_id")
        pend.pop(name, None)
        if state == "missing" or rex is None:
            project.state["crew"].pop(name, None)
            continue
        if not close:
            project.state["crew"].pop(name, None)
            res["left_open"].append({"name": name, "block_id": block,
                                     "why": "without --close the pane stays"})
            continue
        if state in READY_STATES:
            err = rex.close_block(block)
            if err:
                res["left_open"].append({"name": name, "block_id": block, "why": err})
            else:
                res["closed"].append(name)
            project.state["crew"].pop(name, None)
        else:
            # Kept under its name until it can close; it isn't in crew.json.
            pend[name] = {"action": "close", "since": now_iso(), "block_id": block}
            res["pending"].append({"name": name, "action": "close", "state": state})
    if held:
        rewrite_log(project, entries)
    for ch in diff["changed"]:
        if ch["fresh"]:
            # Another agent's or another folder's session can't be resumed:
            # whatever starts this member next (re-crew, `up`) starts a new one.
            project.slot(ch["name"]).pop("session", None)
            project.slot(ch["name"]).pop("started_at", None)
    if rex is None:
        for ch in diff["changed"]:
            old = pend.get(ch["name"]) or {}
            pend[ch["name"]] = {"action": "restart", "since": old.get("since") or now_iso(),
                                "fresh": bool(old.get("fresh") or ch["fresh"]),
                                "cd": ch.get("cd") or old.get("cd")}
        res["notes"].append("Rex is out of reach: crew.json is written; changed members "
                            "restart with `rex-crew recrew --apply-pending`, new ones open "
                            "with `rex-crew up` or `open`")
        res["pending"] += [{"name": ch["name"], "action": "restart", "state": "unknown"}
                           for ch in diff["changed"]]
        return res
    # New members open as `up` opens them, in the project's tab.
    added = [a["name"] for a in diff["added"]]
    if added:
        opened = open_new_members(rex, project, world, added)
        if opened is None:
            res["notes"].append("the project's tab isn't open: %s open%s with `%s up` or "
                                "`rex-crew open %s`" % (", ".join(added),
                                                        "s" if len(added) == 1 else "",
                                                        project.cli(), project.name))
        else:
            res["opened"], res["started"], slow = opened
            for name in slow:
                res["notes"].append("%s's pane opened but its shell wasn't ready; `%s up` "
                                    "starts it" % (name, project.cli()))
    # Changed members: now if idle, else later.
    for ch in diff["changed"]:
        name = ch["name"]
        old = pend.pop(name, None) or {}
        fresh = bool(ch["fresh"] or old.get("fresh"))
        cd = ch.get("cd") or old.get("cd")
        if set(ch["fields"]) == {"cwd"} and is_plain_shell(project, name):
            # Still a plain shell pane, in another folder: typing `cd` could land
            # in a command running there. The pane opens there next time.
            res["notes"].append("%s is a plain shell pane: nothing is typed into it; it opens "
                                "in %s next time" % (name, tilde(cd)))
            continue
        state = recrew_state(rex, world, project, name)
        if state == "missing":
            res["notes"].append("%s has no pane; it starts with the new settings when it "
                                "opens" % name)
            continue
        if state in READY_STATES:
            try:
                argv = recrew_restart(rex, project, world, project.member(name), fresh, cd)
                if argv is None and is_plain_shell(project, name):
                    res["exited" if state == "shell" else "stopped"].append(name)
                    continue
                res["restarted"].append({"name": name, "fresh": fresh,
                                         "command": shell_join(argv) if argv else "(shell)"})
                if "role" in ch and not fresh:
                    tell_role(project, name, res["tell"], res["notes"])
                continue
            except CrewError as e:
                state = str(e)
        pend[name] = {"action": "restart", "since": old.get("since") or now_iso(),
                      "fresh": fresh, "cd": cd, "role": "role" in ch or old.get("role")}
        res["pending"].append({"name": name, "action": "restart", "state": state})
        if is_plain_shell(project, name) and state == "unknown":
            res["notes"].append(OLD_AGENT_UNKNOWN % name)
    for ch in diff["role"]:
        tell_role(project, ch["name"], res["tell"], res["notes"])
    if not pend:
        project.state.pop("recrew_pending", None)
    return res


def open_new_members(rex, project, world, names):
    """Open panes for new members in the project's tab and start their agents,
    leaving every other pane alone (unlike `up`, which starts any idle shell).
    None when the tab isn't open; else (opened, started, not started)."""
    where = project_window(project, world)
    if where is None:
        return None
    missing = [project.member(n) for n in names
               if not world.alive(project.slot(n).get("block_id"))]
    add_crew_panes(rex, project, world, where[0], where[1], missing)
    label_panes(rex, project, world)
    started, waiting = [], list(missing)
    deadline = wall() + 10
    while waiting:
        for m in list(waiting):
            slot = project.slot(m["name"])
            world.forget(slot["block_id"])
            proc = world.proc(slot["block_id"])
            if proc is not None and is_shell_process(proc):
                if launch(rex, project, m, slot):
                    started.append(m["name"])
                world.forget(slot["block_id"])
                waiting.remove(m)
        if not waiting or wall() >= deadline:
            break
        nap(0.5)
    if any(project.member(n)["agent"] == "claude" for n in started):
        install_project_statusline(project)
    return [m["name"] for m in missing], started, [m["name"] for m in waiting]


def tell_role(project, name, tell, notes):
    """Queue the role message for a member, unless it is a plain shell pane:
    what is typed there runs as a command."""
    if is_plain_shell(project, name):
        notes.append("%s is a plain shell pane: its new role is in crew.json; no message, "
                     "which the shell would run" % name)
        return
    tell.append((name, role_message(project, name)))


def role_message(project, name):
    member = project.member(name) or {}
    return ("Your role in the crew changed. It is now: %s\nYour brief (`%s brief %s`) has "
            "it; carry on with it in mind." % (member.get("role") or "(none set)",
                                               project.cli(), name))


def apply_recrew_pending(rex, project, world):
    """Restart (or close) the members a re-crew left for later, those now idle.
    Hold project.lock(). Returns (done, still pending, messages to send). The
    state is saved after each member, and one member's failure stays its own:
    a member already restarted is never restarted again on the next try."""
    pend = project.state.get("recrew_pending") or {}
    done, waiting, tell = [], [], []
    for name, p in list(pend.items()):
        try:
            outcome = recrew_pending_step(rex, project, world, name, p, tell)
        except Exception as e:  # noqa: one member's trouble must not stop the rest
            outcome = ("wait", "failed: %s" % e)
        if outcome is None:
            pend.pop(name, None)
        elif outcome[0] == "wait":
            waiting.append({"name": name, "action": p.get("action"), "state": outcome[1]})
            continue
        else:
            pend.pop(name, None)
            done.append(outcome[1])
        if not pend:
            project.state.pop("recrew_pending", None)
        project.save_state()
    if not pend:
        project.state.pop("recrew_pending", None)
    return done, waiting, tell


def recrew_pending_step(rex, project, world, name, p, tell):
    """One pending entry: None when it's moot (drop it), ("wait", why), or
    ("done", record)."""
    member = project.member(name)
    if p.get("action") == "close":
        if member is not None:  # it was added back: nothing to close
            return None
        block = p.get("block_id")
        if not world.alive(block):
            project.state["crew"].pop(name, None)
            return None
        state = recrew_state(rex, world, project, name)
        if state not in READY_STATES:
            return ("wait", state)
        err = rex.close_block(block)
        if err:
            return ("wait", err)
        project.state["crew"].pop(name, None)
        return ("done", {"name": name, "action": "close"})
    if member is None:
        return None
    state = recrew_state(rex, world, project, name)
    if state == "missing":
        return None  # it starts with its settings when its pane opens
    if state not in READY_STATES:
        return ("wait", state)
    try:
        argv = recrew_restart(rex, project, world, member, bool(p.get("fresh")), p.get("cd"))
    except CrewError as e:
        return ("wait", str(e))
    if argv is None and is_plain_shell(project, name):
        return ("done", {"name": name, "action": "exited" if state == "shell" else "stop"})
    if p.get("role") and not p.get("fresh"):
        tell_role(project, name, tell, [])
    return ("done", {"name": name, "action": "restart", "fresh": bool(p.get("fresh")),
                     "command": shell_join(argv) if argv else "(shell)"})


def recrew_lines(project, diff, states, notes, dry_run):
    """The plan's effect, as text."""
    def new_shell(ch):
        agent = (ch["fields"].get("agent") or [None, None])[1]
        preset = known_preset(project, agent) if agent else None
        return preset is not None and preset.get("start") is None
    new_crew = {m["name"]: m for m in project.members()}
    lines = []
    show = lambda pair: "%s (%s)" % tuple(pair) if pair[0] else "- (%s)" % pair[1]
    for a in diff["added"]:
        lines.append("  + %-12s %-9s effort %s, model %s; opens as `up` would. Role: %s"
                     % (a["name"], a["agent"], show(a["effort"]), show(a["model"]),
                        short(a["role"] or "(none)", 60)))
    for name in diff["removed"]:
        state = states.get(name, "unknown")
        lines.append("  - %-12s removed; its pane %s" % (name, {
            "missing": "isn't open"}.get(state, "closes with --close when idle (now %s)" % state)))
    for ch in diff["changed"]:
        state = states.get(ch["name"], "unknown")
        parts = ["%s %s -> %s" % (k, v[0] or "-", v[1] or "-") for k, v in ch["fields"].items()
                 if k != "cwd"]
        if "cwd" in ch["fields"]:
            parts.append("cwd %s -> %s" % tuple(tilde(p) for p in ch["fields"]["cwd"]))
        if "role" in ch:
            parts.append("role changed")
        when = ("restart now" if state in READY_STATES else
                "restart pending (now %s)" % state)
        if state == "missing":
            when = "no pane: starts with these when it opens"
        if set(ch["fields"]) == {"cwd"} and is_plain_shell(project, ch["name"]):
            lines.append("  ~ %-12s %s; a plain shell pane: opens there next time, nothing "
                         "typed" % (ch["name"], "; ".join(parts)))
            continue
        if new_shell(ch):
            # An agent member made a plain shell pane: its agent stops, nothing starts.
            stop = ("its agent has exited already" if state == "shell" else
                    "its agent stops now" if state in READY_STATES else
                    "no pane" if state == "missing" else
                    "what runs there reports no state: stop it yourself" if state == "unknown"
                    else "its agent stops once idle (now %s)" % state)
            lines.append("  ~ %-12s %s; %s, then it stays a plain shell (nothing typed)"
                         % (ch["name"], "; ".join(parts), stop))
            continue
        lines.append("  ~ %-12s %s; %s%s" % (ch["name"], "; ".join(parts), when,
                                             ", new session" if ch["fresh"] else
                                             ", session resumed"))
    for ch in diff["role"]:
        lines.append("  r %-12s role: %s -> %s; %s"
                     % (ch["name"], short(ch["role"][0] or "(none)", 40),
                        short(ch["role"][1] or "(none)", 40),
                        "a plain shell pane: no message" if is_plain_shell(project, ch["name"])
                        else "told in one message, no restart"))
    for name in diff["same"]:
        lines.append("  = %-12s unchanged" % name)
    for key, (a, b) in diff["leader"].items():
        lines.append("  leader %s %s -> %s: applies when the leader restarts (re-crew doesn't "
                     "restart it)" % (key, a or "-", b or "-"))
    if not lines:
        lines.append("  (no members)")
    head = "re-crew %s%s:" % (project.name, " (dry run; nothing changed)" if dry_run else "")
    return [head] + lines + ["  note: %s" % n for n in notes]


def cmd_recrew(args):
    project = resolve_project(args.project)
    sender = caller_identity(project)
    try:
        rex = Rex()
    except CrewError as e:
        if args.apply_pending:
            raise
        rex, offline = None, str(e)
    if args.apply_pending:
        with project.lock():
            world = World(rex)
            done, waiting, tell = apply_recrew_pending(rex, project, world)
            project.save_state()
        for name, text in tell:
            send_message(project, sender, [name], text)
        ensure_relay(project, rex.bin)
        if args.json:
            print(json.dumps({"done": done, "pending": waiting}, indent=2, ensure_ascii=False))
            return
        for d in done:
            print("%s%s" % (recrew_done_text(d),
                               " (new session)" if d.get("fresh") else ""))
        for w in waiting:
            print("still pending: %s %s (now %s)" % (recrew_pending_label(
                project, w["name"], w["action"]), w["name"], w["state"]))
        if not done and not waiting:
            print("nothing pending")
        return
    if not args.plan:
        raise CrewError("give the new crew with --plan FILE (- for stdin), or --apply-pending")
    plan = read_plan(args.plan)
    with project.lock():
        # crew.json as it is now (another `set`, `add` or re-crew may have
        # written it since this command started): the plan goes on top of that.
        fresh = reload_project(project)
        project.config, project.config_path = fresh.config, fresh.config_path
        cfg, notes = plan_config(project, plan, dry_run=args.dry_run)
        diff = recrew_diff(project, cfg)
        world = World(rex) if rex else None
        states = {n: recrew_state(rex, world, project, n)
                  for n in diff["removed"] + [c["name"] for c in diff["changed"]]}
        if args.dry_run:
            if args.json:
                print(json.dumps({"diff": diff, "states": states, "notes": notes,
                                  "dry_run": True}, indent=2, ensure_ascii=False))
            else:
                print("\n".join(recrew_lines(project_with_config(project, cfg), diff, states,
                                             notes, True)))
            return
        res = apply_recrew(rex, project, world, cfg, diff, close=args.close)
        project.save_state()
    told = []
    for name, text in res.pop("tell"):
        try:
            for target, status, reason in send_message(project, sender, [name], text):
                told.append({"name": target, "status": status})
        except CrewError as e:
            res["notes"].append("couldn't tell %s about its role: %s" % (name, e))
    res["told"] = told
    if rex is None:
        res["notes"].append(offline)
    elif project_window(project, World(rex)) is not None:
        # No tab, no panes to deliver to: a relay would only stop again.
        ensure_relay(project, rex.bin)
    if args.json:
        print(json.dumps(dict(res, diff=diff, notes=notes + res["notes"]), indent=2,
                         ensure_ascii=False))
        return
    for line in recrew_lines(project, diff, states, notes, False)[:1]:
        print(line)
    for r in res["restarted"]:
        print("  restarted %s%s" % (r["name"], " (new session)" if r["fresh"] else ""))
    for name in res["stopped"]:
        print("  stopped %s's agent: a plain shell pane now" % name)
    for name in res["exited"]:
        print("  the old agent of %s has exited: a plain shell pane now" % name)
    for name in res["opened"]:
        print("  opened %s" % name)
    for t in told:
        print("  told %s about its new role (%s)" % (t["name"], t["status"]))
    for name in res["closed"]:
        print("  closed %s's pane" % name)
    for lo in res["left_open"]:
        print("  %s's pane %s is left open: %s" % (lo["name"], lo["block_id"], lo["why"]))
    for p in res["pending"]:
        action = recrew_pending_label(project, p["name"], p["action"])
        print("  %s pending: %s (now %s); `%s recrew --apply-pending` or the relay does it "
              "once idle" % (action, p["name"], p["state"], project.cli()))
    for o in res["orphaned"]:
        print("  held for %s (removed), from %s: %s" % (o["to"], o["from"], o["text"]))
    for n in notes + res["notes"]:
        print("  note: %s" % n)


def cmd_down(args):
    rex = Rex()
    project = resolve_project(args.project)
    names = args.names or [m["name"] for m in project.members()]
    with project.lock():
        world = World(rex)
        sync_sessions(rex, project, world)
        failed = []
        for name in names:
            rec = project.state["crew"].get(name) or {}
            if world.alive(rec.get("block_id")):
                err = rex.close_block(rec["block_id"])
                if err:  # the pane runs on: keep it in the slot
                    failed.append(name)
                    print("rex-crew: couldn't close %s (%s): %s" % (name, rec["block_id"], err),
                          file=sys.stderr)
                    continue
                print("closed %s" % name)
            rec.pop("block_id", None)
        project.save_state()
    if failed:
        raise CrewError("%s still open" % ", ".join(failed))


# ---------------------------------------------------------------------------
# close: park a quiet project. Its tab closes, the agents' session ids stay in
# its state, and `rex-crew open` brings it back with the sessions resumed, as
# after a Rex restart.

QUIET_STATES = ("idle", "done")
CLOSE_HOST_TIMEOUT = 60.0   # seconds for `close --idle` on another host


def caller_block_in(world, where):
    """This pane's block when it is in the tab where = (session, window)."""
    block = os.environ.get("REX_BLOCK")
    if block and world.alive(block) and \
            (world.blocks[block]["session_id"], world.blocks[block]["window_id"]) == where:
        return block
    return None


def quiet_reasons(rex, project, world, me=None):
    """Why the project isn't quiet, one line each; [] when it is. me, the
    member running this command, is left out (it is busy running it)."""
    reasons = []
    for row in member_rows(rex, project, world):
        name = row["name"]
        if name == me:
            continue
        state = row_state(row)
        if not (row.get("shell") or state in QUIET_STATES + ("shell", "stopped", "-")):
            msg = short(row.get("msg") or "", 60)
            reasons.append("%s: %s%s" % (name, state, " (%s)" % msg if msg else ""))
        elif row["running"] and not row.get("shell") and not row.get("session") and \
                project.preset(row["agent"]).get("session") in ("reported", "codex", "assigned"):
            reasons.append("%s: no session id recorded yet, so it would start fresh" % name)
        if state in QUIET_STATES and not row.get("shell"):
            # Idle, but closing the pane would kill its background tasks.
            n = row.get("background") or background_tasks(rex, row["block_id"], None,
                                                          row["agent"])
            if n:
                reasons.append("%s: %d background task%s running"
                               % (name, n, "" if n == 1 else "s"))
        if row["pending"]:
            reasons.append("%s: %d message(s) waiting for delivery" % (name, row["pending"]))
        if row.get("recrew_pending"):
            reasons.append("%s: re-crew pending (%s)" % (name, row["recrew_pending"]))
    known = {m["name"] for m in [project.leader_cfg()] + project.members()}
    for name in sorted(set(project.state.get("recrew_pending") or {}) - known):
        reasons.append("%s: re-crew pending" % name)
    unread = unread_mail_count(project)
    if unread:
        reasons.append("leader: %d unread mail (`rex-crew mail`)" % unread)
    queued = len(outbox_files(project))
    if queued:
        reasons.append("%d message(s) in the outbox, not yet delivered" % queued)
    return reasons


def close_window(rex, where, world, last=None):
    """Close the tab where = (session, window); None when it closed, else why
    not. Without session.close_window (an older Rex), close its panes one by
    one, last (this pane) at the end."""
    session_id, window_id = where
    try:
        rex.api("session.close_window", {"session_id": session_id, "window_id": window_id},
                session=session_id)
        return None
    except CrewError as e:
        first_error = str(e)
    blocks = sorted(b for b, info in world.blocks.items()
                    if (info["session_id"], info["window_id"]) == where)
    blocks.sort(key=lambda b: b == last)
    errors = [err for err in (rex.close_block(b) for b in blocks) if err]
    return "%s; %s" % (first_error, errors[0]) if errors else None


def close_project(rex, project, world, force=False, dry_run=False, explicit=True,
                  relay_wait=RELAY_STOP_WAIT):
    """Close one project's tab if it is quiet (or forced). Returns a dict:
    status closed / would close / skipped / not open / failed, reasons, and
    own_tab = (session, window) when the tab holding this pane is still to be
    closed (finish_close does it, after everything else)."""
    res = {"name": project.name, "status": None, "reasons": []}
    with project.lock():
        if sync_sessions(rex, project, world):
            project.save_state()
    where = project_window(project, world)
    if where is None:
        res["status"] = "not open"
        if not dry_run:
            stop_relay(project)
        return res
    own = caller_block_in(world, where)
    me = caller_identity(project) if own else None
    if own and not explicit:
        res["status"] = "skipped"
        res["reasons"] = ["this pane's project (name it to close it)"]
        return res
    if not force:
        res["reasons"] = quiet_reasons(rex, project, world, me)
        if res["reasons"]:
            res["status"] = "skipped"
            return res
    if dry_run:
        res["status"] = "would close"
        return res
    # The relay takes the project lock: wait for it outside the lock.
    if not stop_relay(project, relay_wait):
        res["reasons"].append("its relay didn't stop yet (one from an older rex-crew doesn't "
                              "know how); it stops by itself once the panes are gone")
    with project.lock():
        if not force:
            # The relay may have delivered something meanwhile: ask again.
            world = World(rex)
            again = quiet_reasons(rex, project, world, me)
            if again:
                res["status"], res["reasons"] = "skipped", again
                ensure_relay(project, rex.bin)
                return res
        project.state["closed_at"] = now_iso()
        project.save_state()
        if own:
            res["status"], res["own_tab"] = "closed", where
            res["own_block"] = own
            return res
        err = close_window(rex, where, world)
        if err:
            res["status"] = "failed"
            res["reasons"].append(err)
            return res
    res["status"] = "closed"
    return res


def finish_close(rex, results):
    """Close the tab holding this pane, the last thing this command does."""
    for res in results:
        if res.get("own_tab"):
            sys.stdout.flush()
            sys.stderr.flush()
            err = close_window(rex, res.pop("own_tab"), World(rex), last=res.pop("own_block"))
            if err:  # still here: say so
                raise CrewError("couldn't close %s's tab: %s" % (res["name"], err))


def close_line(res, host=None):
    where = " on %s" % host if host else ""
    if res["status"] in ("closed", "would close"):
        line = "%s %s%s" % (res["status"], res["name"], where)
        if res["status"] == "closed":
            line += "; `rex-crew open %s` brings it back" % res["name"]
        for note in res["reasons"]:
            line += "\n  note: %s" % note
        return line
    if res["status"] == "not open":
        return "%s%s has no open tab" % (res["name"], where)
    word = "not closed" if res["status"] == "failed" else "skipped"
    return "%s %s%s: %s" % (word, res["name"], where, "; ".join(res["reasons"]))


def close_idle(rex, names, force=False, dry_run=False):
    """close_project for each project with an open tab here (or each named)."""
    world = World(rex)
    results = []
    budget_end = mono() + CLOSE_IDLE_RELAY_BUDGET
    for name in names or sorted(set(load_registry()) | set(home_crews())):
        try:
            project = load_project_by_name(name)
        except CrewError as e:
            if names:
                results.append({"name": name, "status": "failed", "reasons": [str(e)]})
            continue
        if not names and project_window(project, world) is None:
            continue
        try:
            wait = max(0.5, min(RELAY_STOP_WAIT, budget_end - mono()))
            results.append(close_project(rex, project, world, force=force, dry_run=dry_run,
                                         explicit=bool(names), relay_wait=wait))
        except CrewError as e:
            results.append({"name": name, "status": "failed", "reasons": [str(e)]})
    # This pane's tab goes last, after the others.
    results.sort(key=lambda r: bool(r.get("own_tab")))
    return results


def close_on_host(rex_bin, host, dry_run, timeout=CLOSE_HOST_TIMEOUT):
    """`rex-crew close --idle` on another host, through its crew_close action."""
    try:
        quick = min(timeout, HOST_TIMEOUT)
        there = server_host_id(rex_bin, host, quick)
        if there is not None and there == server_host_id(rex_bin, None, quick):
            raise CrewError("it answered as this machine's own Rex server (its address may not "
                            "answer); this machine's tabs are above")
        raw = host_action(rex_bin, host, "crew_close", {"dry_run": bool(dry_run)},
                          timeout=timeout)
        res = json_loads(raw.get("result")) if isinstance(raw, dict) else None
        if not isinstance(res, dict):
            raise ValueError
    except CrewError as e:
        why = str(e)
        return {"host": host, "error": why[len(host) + 2:] if why.startswith(host + ": ") else why}
    except (TypeError, ValueError):
        return {"host": host, "error": "crew_close's answer isn't JSON"}
    res["host"] = host
    return res


def cmd_close(args):
    if args.all_hosts and not args.idle:
        raise CrewError("--all-hosts goes with --idle")
    rex = Rex()
    if args.idle:
        results = close_idle(rex, args.names, force=args.force, dry_run=args.dry_run)
    else:
        if len(args.names) > 1:
            raise CrewError("name one project, or pass --idle to close several")
        project = resolve_project(args.names[0] if args.names else args.project)
        results = [close_project(rex, project, World(rex), force=args.force,
                                 dry_run=args.dry_run)]
    hosts = []
    if args.all_hosts:
        rex_bin = rex.bin
        hosts = [close_on_host(rex_bin, h, args.dry_run, args.timeout)
                 for h in rex_hosts(rex_bin) if not is_local_host(h)]
    refused = not args.idle and results[0]["status"] == "skipped"
    if refused and not args.json:
        r = results[0]
        raise CrewError("not closing %s: it isn't quiet (`rex-crew close --force %s` closes "
                        "it anyway)\n%s" % (r["name"], r["name"],
                                            "\n".join("  " + why for why in r["reasons"])))
    if args.json:
        out = {"dry_run": bool(args.dry_run),
               "projects": [{k: v for k, v in r.items() if k not in ("own_tab", "own_block")}
                            for r in results]}
        if args.all_hosts:
            out["hosts"] = hosts
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        lines = [close_line(r) for r in results]
        if args.idle and not results:
            lines.append("no open crew tabs here")
        for h in hosts:
            if h.get("error"):
                lines.append("skipped host %s: %s" % (h["host"], h["error"]))
                continue
            got = h.get("projects") or []
            lines += [close_line(r, host_short(h["host"])) for r in got]
            if not got:
                lines.append("no open crew tabs on %s" % host_short(h["host"]))
        print("\n".join(lines))
    failed = [r for r in results if r["status"] == "failed"]
    if refused:
        raise CrewError("%s isn't quiet" % results[0]["name"])
    finish_close(rex, results)
    if failed:
        raise CrewError("%d tab(s) not closed" % len(failed))


def cmd_brief(args):
    project = resolve_project(args.project)
    name = args.name or caller_identity(project)
    if name == "user":
        name = "leader"
    members = project.members()
    lines = []
    if name == "leader":
        lead = project.leader_cfg()
        lines += [
            "# rex-crew brief: you are the LEADER of project '%s'" % project.name,
            "",
            "Project root: %s" % project.root,
            "Crew definition: %s (%s crew; change it with `add`/`remove`, not by hand"
            " unless asked)" % (project.config_path, project.kind),
            "You run in the left pane of the project's Rex tab, as %s. The crew runs in the"
            " panes beside you; each one is a separate agent session." % lead["agent"],
            "",
            "## Crew",
        ]
        for m in members:
            lines.append("- %s (%s): %s" % (m["name"], m["agent"], m.get("role") or "no role set"))
        if not members:
            lines.append("- (none yet: `rex-crew add NAME --agent AGENT --role ROLE`, then `rex-crew up`)")
        cli = project.cli()
        lines += [
            "",
            "## Your job: orchestrate, never do the work yourself",
            "You are the orchestrator, not a worker. Every piece of hands-on work goes to a"
            " crew member: writing or editing code and docs, running builds and tests,"
            " debugging, and investigating the codebase. This holds for small tasks too,"
            " even a one-line change. Do not edit files yourself.",
            "",
            "What you do:",
            "- Talk with the user: understand the request, ask about anything unclear, and"
            " report the outcome.",
            "- Plan: split the request into tasks, find what depends on what, and give"
            " independent tasks to different members so they run in parallel.",
            "- Assign: pick the member whose role fits each task best. Write each task so it"
            " stands alone, since the member hasn't seen your conversation: the goal, the"
            " files, constraints, what not to touch, and how to verify the result.",
            "- Track and review: follow progress, read the reports critically, and send"
            " follow-ups or fixes back to the member who did the work. Have the result checked"
            " by another member (a reviewer or tester) when it matters.",
            "- Integrate: make sure the pieces fit, then tell the user what was done and by whom.",
            "",
            "Allowed for you: rex-crew commands, and quick read-only looks that help you plan"
            " or judge a result (git status, git diff, reading a file to write a precise task)."
            " If you notice you are about to edit a file, run the tests, or dig into a bug,"
            " stop and delegate it instead.",
            "",
            "- No member fits a task? Give it to the closest one, or add a member for it"
            " (`%s add NAME --agent AGENT --role ROLE`, then `%s up`) after checking with the"
            " user. Don't do it yourself." % (cli, cli),
            "- Every member is busy? Queue the task to the member who should do it, or wait."
            " Don't do it yourself.",
            "",
            "## Commands",
            "- Send a task: `%s send NAME \"<task>\"` (NAME may be a comma list or `all`)."
            " For a long task: `%s send NAME < task.md`." % (cli, cli),
            "- See who is busy: `%s status`. Read a pane: `%s peek NAME`." % (cli, cli),
            "- Reports and messages from the crew go to your mailbox, in the order they"
            " arrive. When your turn is over and mail is waiting, a line like `[mail] 2 new"
            " from dev, reviewer: run `%s mail next`` appears in your prompt. Then run `%s"
            " mail next`: it prints the oldest unread message, which starts with `[from"
            " NAME]` (from the crew, not from the user). Handle it (review it, send"
            " follow-ups) before you run `%s mail next` again for the next one, one message"
            " at a time, until it says there is no unread mail. `%s mail` lists what is"
            " unread." % (cli, cli, cli, cli),
            "- After sending tasks, end your turn: mail is only announced when your turn is"
            " over, so never sleep or poll while you wait for it.",
            "- A task that can't be delivered yet (the agent waits on a permission prompt,"
            " or isn't running) is retried by the project's relay; `%s log --pending` lists"
            " them." % cli,
            "- Restart a stuck member: `%s restart NAME` (add --fresh for a new session)." % cli,
            "- The work has shifted, or the user asks to re-crew: propose the new crew (who"
            " stays, goes, joins; agent, role, effort and model each) and get the user's"
            " approval, then `%s recrew --plan FILE --dry-run` and `%s recrew --plan FILE`"
            " (the crew-recrew skill walks through it)." % (cli, cli),
            "- Avoid giving two members overlapping files at the same time.",
        ]
    else:
        member = project.member(name)
        if not member:
            raise CrewError("no crew member named %r" % name)
        lines += [
            "# rex-crew brief: you are crew member '%s' of project '%s'" % (name, project.name),
            "",
            "Project root: %s" % project.root,
            "Working directory: %s" % project.member_cwd(member),
            "Your role: %s" % (member.get("role") or "general engineer; the leader will say what to do"),
            "Leader: %s, in the left pane of this Rex tab." % project.leader_cfg()["agent"],
        ]
        others = [m for m in members if m["name"] != name]
        if others:
            lines.append("Other crew members:")
            for m in others:
                lines.append("- %s (%s): %s" % (m["name"], m["agent"], m.get("role") or "-"))
        cli = project.cli()
        lines += [
            "",
            "## How the crew works",
            "The leader orchestrates and does no hands-on work: it plans, assigns tasks,"
            " reviews, and talks with the user. You are the one who does the work. Take each"
            " task all the way: make the change, run the checks, verify the result. Don't hand"
            " back half-done work, and don't expect the leader to finish it.",
            "- Stay within your role. If a task needs another role, say so in your report"
            " so the leader can assign it, or ask that member directly.",
            "- If a task is unclear or too big, report that with a concrete question or a"
            " proposed split instead of guessing.",
            "",
            "## Protocol",
            "- Tasks arrive as messages starting with `[from leader]` (or `[from NAME]` from"
            " another member). Work only on what you are asked.",
            "- When you finish, get blocked, or need a decision, report to the leader with"
            " this exact command (run it with your shell tool):",
            "    %s report --from %s \"<what you did, files changed, how you verified it, "
            "open questions>\"" % (cli, name),
            "  Always report when a task is done or blocked: the leader waits for it and"
            " can't see your work otherwise. Keep it short and concrete, one report per task.",
            "- To ask another member directly:",
            "    %s send --from %s NAME \"<message>\"" % (cli, name),
            "- If the command says the message was queued in the outbox, that is fine: the"
            " relay delivers it. Don't retry it.",
            "- Between tasks, end your turn and stay idle. Each task arrives as a new"
            " message, and one only gets through when your turn is over: never wait, sleep,"
            " or poll for the next task.",
            "- Never type into other panes yourself; always go through rex-crew.",
            "- Do not commit, push, or delete files outside your task unless the task says so.",
            "",
            "Reply to this brief with one short line confirming your role, then end your turn.",
        ]
    # Every pane is told to run this for its role and protocol, so notes that
    # can't be used never stop it: they are left out, with a line on stderr.
    left_out = "; left out of the project notes"
    extra = project.config.get("brief") or ""
    if isinstance(extra, list) and all(isinstance(v, str) for v in extra):
        extra = "\n".join(extra)  # notes written as a list of lines
    if not isinstance(extra, str):
        warn_once("%s: \"brief\" must be a string or a list of strings%s" % (project.config_path, left_out))
        extra = ""
    extra = extra.strip()
    brief_file = project.brief_path
    if os.path.isfile(brief_file):
        try:
            with open(brief_file, encoding="utf-8") as f:
                extra = (extra + "\n\n" + f.read().strip()).strip()
        except UnicodeDecodeError:
            warn_once("%s isn't valid UTF-8%s" % (brief_file, left_out))
        except OSError as e:
            warn_once("%s: %s%s" % (brief_file, e.strerror or e, left_out))
    if extra:
        lines += ["", "## Project notes", extra]
    print("\n".join(lines))


def cmd_whoami(args):
    block = os.environ.get("REX_BLOCK")
    ident = identify_block(block)
    result = {"block_id": block, "project": None, "name": None}
    if ident:
        result["project"], result["name"] = ident
    else:
        env = env_identity()
        if env:
            # Trusted only for a project that exists; when rex-crew's state
            # can't be read here (a sandbox), there is no telling, so it is.
            if identity_state_readable() and not project_known(env[0]):
                raise no_such_project(env[0])
            result["project"], result["name"] = env
    if args.json:
        print(json.dumps(result))
    elif result["project"]:
        print("%s in project %s" % (result["name"], result["project"]))
    else:
        print("not a rex-crew pane")


def open_tab(project, world):
    """The project's open tab as {session_id, window_id, blocks}, or None.
    blocks lists every pane in that window, so a focused pane names its tab."""
    where = project_window(project, world)
    if where is None:
        return None
    blocks = sorted(b for b, info in world.blocks.items()
                    if (info["session_id"], info["window_id"]) == where)
    return {"session_id": where[0], "window_id": where[1], "blocks": blocks}


def local_project_rows(tabs=False):
    """This machine's projects, home and repo crews, most recently updated first.
    With tabs, each row also has "tab": its open tab (open_tab) or None."""
    reg = load_registry()
    homes = home_crews()
    rows = []
    world = None
    if tabs:
        try:
            world = World(Rex())
        except CrewError:
            world = None  # Rex is out of reach: no tab is known to be open
    for name in sorted(set(reg) | set(homes)):
        if name in homes:
            kind, path = "home", homes[name]["config_path"]
            root = homes[name]["root"] or ""
        else:
            entry = reg[name]
            path = registered_config(entry) or entry.get("config") or \
                repo_config_path(entry.get("root") or "")
            kind = "repo" if os.path.basename(os.path.dirname(path)) == CONFIG_DIR else "home"
            root = entry.get("root") or ""
        state = read_project_state(os.path.join(state_home(), "projects", name + ".json"))
        cfg_ok = os.path.isfile(path)
        crew = []
        tab = None
        if cfg_ok:
            try:
                project = Project(config_path=path)
                crew = [m["name"] for m in project.members()]
                root = project.root
                if world is not None:
                    tab = open_tab(project, world)
            except CrewError:
                cfg_ok = False
        row = {"name": name, "root": root, "config": cfg_ok, "crew": crew,
               "kind": kind, "config_path": path, "updated_at": state.get("updated_at")}
        if tabs:
            row["tab"] = tab
        rows.append(row)
    rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    return rows


# ---------------------------------------------------------------------------
# Other hosts: projects on the Rex servers in `rex hosts`
#
# Another host runs rex-crew through its own Rex config: `rex -S HOST do
# crew_projects` and `crew_open` are actions that rex/rex_crew.lua defines, and
# Rex runs them on that host. So a host shows up only when its Rex loads
# rex_crew.lua (rexd, or `rex-crew install-rex` there).

LOCAL = "local"
HOST_TIMEOUT = 3.0     # seconds for each host when listing projects
OPEN_TIMEOUT = 60.0    # seconds for opening a project on another host


def host_short(label):
    """A short name for a host label: `ashons-mbp.tailnet.ts.net` -> `ashons-mbp`.

    The scheme, login and port of an address are dropped; an IP address stays
    whole, since its first part names nothing.
    """
    text = (label or "").strip()
    if text.startswith("unix:"):
        return os.path.basename(text[5:].rstrip("/")) or label
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].rsplit("@", 1)[-1]
    if text.startswith("["):
        return text.split("]", 1)[0] + "]"
    if text.count(":") == 1:
        text = text.split(":", 1)[0]
    if re.match(r"^[0-9.]+$", text) or ":" in text:
        return text or label
    return text.split(".", 1)[0] or label


def is_local_host(host):
    return host is None or host == "" or host == LOCAL


def label_row(row, host=None):
    """Add host fields to a project row: host (None here), host_name, label."""
    row = dict(row)
    row["host"] = None if is_local_host(host) else host
    row["host_name"] = LOCAL if row["host"] is None else host_short(host)
    row["label"] = "%s \u00b7 %s" % (row["name"], row["host_name"])
    return row


def run_rex(rex_bin, argv, timeout, env=None):
    """Run rex; return (returncode, stdout, error text). Never raises."""
    try:
        p = subprocess.run([rex_bin] + list(argv), capture_output=True, timeout=timeout,
                           env=env)
    except subprocess.TimeoutExpired:
        return None, "", "no answer within %ds" % max(1, round(timeout))
    except OSError as e:
        return None, "", str(e)
    out, err = rex_text(p.stdout), rex_text(p.stderr)
    err = err.strip() or out.strip() or "exit status %d" % p.returncode
    return p.returncode, out, (err if p.returncode != 0 else "")


def first_line(text):
    text = (text or "").strip()
    return text.splitlines()[0] if text else ""


def rex_hosts(rex_bin, timeout=HOST_TIMEOUT):
    """Labels of the hosts in `rex hosts`, in its order. Empty when it fails.
    $REX_CREW_HOSTS (labels or addresses, split by commas or spaces) replaces
    the list: `rex hosts` reads the user's own list whatever REX_SERVER says."""
    override = os.environ.get("REX_CREW_HOSTS")
    if override is not None:
        return [h for h in re.split(r"[\s,]+", override) if h]
    code, out, _ = run_rex(rex_bin, ["hosts", "--json"], timeout)
    if code != 0:
        return []
    try:
        data = json_loads(out or "{}")
    except ValueError:
        return []
    hosts = data.get("hosts") if isinstance(data, dict) else data
    labels = []
    for h in hosts or []:
        if not isinstance(h, dict):
            continue
        # Rex 1.0 nests each host: {"host": {"label": ...}, "from": "home"}.
        inner = h.get("host") if isinstance(h.get("host"), dict) else h
        label = inner.get("label")
        if label and label not in labels:
            labels.append(label)
    return labels


def server_host_id(rex_bin, host=None, timeout=HOST_TIMEOUT):
    """The host_id of the server that answers for host (this machine's when None).

    When a host's address doesn't answer, Rex may fall back to this machine's
    server, so comparing host_ids is how to tell the two apart.
    """
    argv = (["-S", host] if host else []) + ["--timeout", "%gs" % timeout, "whoami", "--json"]
    code, out, _ = run_rex(rex_bin, argv, timeout + 2)
    if code != 0:
        return None
    try:
        data = json_loads(out or "{}")
    except ValueError:
        return None
    return data.get("host_id") if isinstance(data, dict) else None


def local_host_id(rex_bin, timeout=HOST_TIMEOUT):
    return server_host_id(rex_bin, None, timeout)


def host_action(rex_bin, host, action, args=None, timeout=HOST_TIMEOUT):
    """Run one of rex_crew.lua's actions on another host and return its result.

    Raises CrewError with a short reason when the host can't be reached, has
    no such action (no rex-crew there), or the action fails.
    """
    argv = ["-S", host, "--timeout", "%gs" % timeout, "do", action, "--origin", "api",
            "--json"]
    if args:
        argv += ["--args", json.dumps(args)]
    # The subprocess gets a little longer than rex's own limit, so rex can say why.
    code, out, err = run_rex(rex_bin, argv, timeout + 2)
    if code != 0:
        line = re.sub(r"^error:\s*", "", first_line(err), flags=re.I)
        if re.search(r"no action named|unknown action|action .*not (found|defined)", line, re.I):
            raise CrewError("%s: no %s action there (rex-crew is missing or older than this one)" % (host, action))
        raise CrewError("%s: %s" % (host, line or "failed"))
    try:
        return json_loads(out) if (out or "").strip() else None
    except ValueError:
        raise CrewError("%s: %s returned something that isn't JSON" % (host, action))


def parse_remote_projects(result):
    """(host_id, rows) from what crew_projects returns. Raises CrewError."""
    if not isinstance(result, dict):
        raise CrewError("unexpected answer from crew_projects")
    projects = result.get("projects")
    if isinstance(projects, str):
        try:
            projects = json_loads(projects) if projects.strip() else []
        except ValueError:
            raise CrewError("crew_projects returned something that isn't JSON")
    if isinstance(projects, dict) and not projects:
        projects = []  # an empty Lua table comes back as {}
    if not isinstance(projects, list):
        raise CrewError("unexpected answer from crew_projects")
    rows = [p for p in projects if isinstance(p, dict) and isinstance(p.get("name"), str)
            and p["name"]]
    return result.get("host_id"), rows


def host_projects(rex_bin, host, timeout=HOST_TIMEOUT, tabs=False):
    """(host_id, rows) for one host. Raises CrewError with a short reason.
    With tabs, rows carry "tab" (see open_tab); a host whose rex-crew is too
    old to report tabs answers without them, so none of its tabs count."""
    # An older crew_projects declares no args, so Rex lets tabs through and
    # it answers without them.
    result = host_action(rex_bin, host, "crew_projects", {"tabs": True} if tabs else None,
                         timeout=timeout)
    try:
        host_id, rows = parse_remote_projects(result)
    except CrewError as e:
        raise CrewError("%s: %s" % (host, e))
    if not host_id:  # an older rex_crew.lua there doesn't say
        host_id = server_host_id(rex_bin, host, timeout)
    return host_id, rows


def text_or(value, default):
    """value when it is a string that says something, else default."""
    return value if isinstance(value, str) and value else default


def all_host_rows(rex_bin, hosts=None, timeout=HOST_TIMEOUT, fetch=None, include_local=True,
                  tabs=False):
    """Projects of this machine, then of each host that answers.

    hosts defaults to `rex hosts`. Each host is asked in parallel, and one
    that is down, slow (past timeout) or without rex-crew is skipped: it adds
    an entry to the second list, [{"host", "reason"}], and never fails the
    rest. A host that turns out to be this machine is left out. Returns
    (rows, skipped), every row labeled by label_row().
    """
    fetch = fetch or (lambda h: host_projects(rex_bin, h, timeout, tabs=tabs))
    rows = [label_row(r) for r in local_project_rows(tabs=tabs)] if include_local else []
    if hosts is None:
        hosts = rex_hosts(rex_bin, timeout)
    hosts = [h for h in hosts if not is_local_host(h)]
    if not hosts:
        return rows, []
    answers = {}

    def ask(h):
        try:
            answers[h] = ("ok", fetch(h))
        except CrewError as e:
            answers[h] = ("error", str(e))
        except Exception as e:  # never let one host break the list
            answers[h] = ("error", "%s: %s" % (h, e))

    threads = [threading.Thread(target=ask, args=(h,), daemon=True) for h in hosts]
    me = [None]
    me_thread = threading.Thread(target=lambda: me.__setitem__(0, local_host_id(rex_bin, timeout)),
                                 daemon=True)
    for t in threads + [me_thread]:
        t.start()
    deadline = mono() + timeout + 3
    for t in threads + [me_thread]:
        t.join(max(0.0, deadline - mono()))
    skipped = []
    for h in hosts:
        kind, value = answers.get(h, ("error", "%s: no answer within %gs" % (h, timeout)))
        if kind == "error":
            skipped.append({"host": h, "reason": value})
            continue
        host_id, remote = value
        if host_id and me[0] and host_id == me[0]:
            # This machine, under another name or because Rex fell back to the
            # local server when the host's address didn't answer.
            skipped.append({"host": h, "reason": "%s: answered as this machine" % h})
            continue
        remote = sorted(remote, key=lambda r: text_or(r.get("updated_at"), ""), reverse=True)
        rows += [label_row(r, h) for r in remote]
    return rows, skipped


# -- Overview: every crew and how it's doing, for the picker -----------------
#
# shift+cmd+k opens Crew: Open Project…, which lists every crew project, here
# and on each host, with its state: tab open or not, how many members work,
# are blocked, done or stopped, and the leader's unread mail. Those that need
# the user come first. This machine's rows come at once (from the relays'
# status snapshots); each host answers one `crew_overview` call within a
# budget shared by all of them, else its last answer is shown, marked stale.

OVERVIEW_BUDGET = 1.5        # seconds the other hosts share
OVERVIEW_KEEP = 7 * 86400    # seconds a host's last answer is kept to show as stale
OVERVIEW_ORDER = ("working", "blocked", "done", "idle", "stopped", "error")
OVERVIEW_GROUPS = ("attention", "working", "idle", "open", "closed", "host")


def overview_counts(states):
    counts = {}
    for st in states:
        key = {"running": "working", "shell": "idle", "-": None}.get(st, st)
        if key:
            counts[key] = counts.get(key, 0) + 1
    return counts


def overview_finish(row):
    """Add group and text to an overview row (also one from another host)."""
    counts = row.get("counts") or {}
    mail = int(row.get("mail") or 0)
    if row.get("error"):
        group, text = "host", row["error"]
    elif row.get("plain"):
        # An older rex-crew there: its projects, without their state.
        tab = row.get("tab")
        group = "closed" if tab is False else "open"
        text = {True: "open", False: "closed"}.get(tab, "tab unknown")
    elif not row.get("tab"):
        # No tab: closed (`rex-crew close`, a Rex restart, or never opened);
        # picking it opens it. Unread mail waits for the user either way.
        group, text = ("attention" if mail else "closed"), "closed"
    else:
        if counts.get("blocked") or counts.get("error") or mail or \
                row.get("leader") in ("blocked", "error"):
            group = "attention"
        elif counts.get("working") or row.get("leader") == "working":
            group = "working"
        else:
            group = "idle"
        parts = ["%d %s" % (counts[k], k) for k in OVERVIEW_ORDER if counts.get(k)]
        if row.get("leader") in ("blocked", "error"):
            parts.insert(0, "leader %s" % row["leader"])
        text = " · ".join(parts) or "open"
    if mail:
        text += " · ✉ %d" % mail
    if row.get("stale"):
        text += " (stale)"
    row["group"], row["text"] = group, text
    return row


def project_overview(project, rex, world):
    """One project's overview row (this machine)."""
    tab = open_tab(project, world) if world is not None else None
    row = {"name": project.name, "root": project.root, "kind": project.kind,
           "crew": [m["name"] for m in project.members()], "tab": tab is not None,
           "counts": {}, "mail": unread_mail_count(project), "leader": None}
    if tab is not None:
        snap = read_snapshot(project)
        if snap and snap.get("window_id") == tab["window_id"]:
            members = snap.get("members") or []
            states = {m.get("name"): m.get("state") for m in members}
        else:  # no relay snapshot: ask Rex
            states = {r["name"]: row_state(r) for r in member_rows(rex, project, world)}
        row["leader"] = states.pop("leader", None)
        row["counts"] = overview_counts(states.values())
    return label_row(row)


def local_overview_rows():
    try:
        rex = Rex()
        world = World(rex)
    except CrewError:
        rex = world = None  # Rex is out of reach: no tab is known to be open
    rows = []
    for name in sorted(set(load_registry()) | set(home_crews())):
        try:
            project = load_project_by_name(name)
            rows.append(overview_finish(project_overview(project, rex, world)))
        except CrewError:
            continue  # its config is gone; `projects` lists it as missing
    return rows


def overview_cache_path():
    return os.path.join(state_home(), "overview-hosts.json")


def plain_overview_rows(rows):
    """Overview rows from crew_projects rows (an older rex-crew without
    crew_overview): open or not, no member states. tab is None when that
    host doesn't report tabs either."""
    out = []
    for r in rows:
        if r.get("config") is False:
            continue
        out.append({"name": r.get("name"), "root": r.get("root"), "kind": r.get("kind"),
                    "crew": r.get("crew") or [], "plain": True,
                    "tab": (bool(r["tab"]) if "tab" in r else None),
                    "counts": {}, "mail": 0, "leader": None})
    return out


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def clean_overview_row(r):
    """A row from another host (its answer, or our cache of it) with the
    fields overview uses, each of the right type; None for one without a
    name. Another host's rex-crew may be older, newer, or broken."""
    if not isinstance(r, dict) or not isinstance(r.get("name"), str) or not r["name"]:
        return None
    text = lambda v: v if isinstance(v, str) else None
    crew, counts, tab = r.get("crew"), r.get("counts"), r.get("tab")
    row = {"name": r["name"], "root": text(r.get("root")), "kind": text(r.get("kind")),
           "crew": [c for c in crew if isinstance(c, str)] if isinstance(crew, list) else [],
           "tab": tab if tab is None or isinstance(tab, bool) else bool(tab),
           "counts": {k: v for k, v in counts.items() if isinstance(v, int) and
                      not isinstance(v, bool)} if isinstance(counts, dict) else {},
           "mail": r["mail"] if isinstance(r.get("mail"), int) and
           not isinstance(r["mail"], bool) else 0,
           "leader": text(r.get("leader"))}
    if r.get("plain") is True:
        row["plain"] = True
    return row


def clean_overview_rows(rows):
    return [c for c in (clean_overview_row(r) for r in rows) if c is not None]


def host_overview(rex_bin, host, timeout):
    """(host_id, rows) from another host's crew_overview, or from its
    crew_projects when its rex-crew is older (plain rows). Raises CrewError."""
    started = mono()
    try:
        result = host_action(rex_bin, host, "crew_overview", None, timeout=timeout)
    except CrewError as e:
        if "no crew_overview action" not in str(e):
            raise
        left = max(0.3, timeout - (mono() - started))
        host_id, rows = host_projects(rex_bin, host, left, tabs=True)
        return host_id, clean_overview_rows(plain_overview_rows(rows))
    if not isinstance(result, dict):
        raise CrewError("%s: unexpected answer from crew_overview" % host)
    rows = result.get("overview")
    try:
        rows = json_loads(rows) if isinstance(rows, str) else rows
    except ValueError:
        raise CrewError("%s: crew_overview returned something that isn't JSON" % host)
    if isinstance(rows, dict) and not rows:
        rows = []
    if not isinstance(rows, list):
        raise CrewError("%s: unexpected answer from crew_overview" % host)
    return result.get("host_id"), clean_overview_rows(rows)


def overview_rows(rex_bin=None, hosts=None, budget=None, fetch=None, now=None):
    """Every crew's overview row: this machine's, then each host's that answers
    within the budget (they share it), else its last answer marked stale, or
    one row saying the host isn't answering. Sorted: attention first, then
    working, idle, closed; this machine before the hosts."""
    budget = OVERVIEW_BUDGET if budget is None else budget
    now = wall() if now is None else now
    hosts = [h for h in (hosts or []) if not is_local_host(h)]
    fetch = fetch or (lambda h: host_overview(rex_bin, h, budget))
    answers = {}

    def ask(h):
        try:
            answers[h] = ("ok", fetch(h))
        except CrewError as e:
            answers[h] = ("error", str(e))
        except Exception as e:  # never let one host break the list
            answers[h] = ("error", "%s: %s" % (h, e))

    me = [None]
    threads = [threading.Thread(target=ask, args=(h,), daemon=True) for h in hosts]
    if hosts and rex_bin:
        threads.append(threading.Thread(
            target=lambda: me.__setitem__(0, local_host_id(rex_bin, budget)), daemon=True))
    deadline = mono() + budget
    for t in threads:
        t.start()
    rows = local_overview_rows()  # meanwhile
    for t in threads:
        t.join(max(0.0, deadline - mono()))
    try:
        cache = read_json(overview_cache_path(), {}) if hosts else {}
    except CrewError:  # not JSON: our own cache, best effort; the next answer rewrites it
        cache = {}
    cache = cache if isinstance(cache, dict) else {}
    changed = False
    for order, h in enumerate(hosts, 1):
        kind, value = answers.get(h, ("error", "%s: no answer within %gs" % (h, budget)))
        if kind == "ok" and value[0] and me[0] and value[0] == me[0]:
            continue  # this machine under another name
        if kind == "ok":
            got = [label_row(dict(r, stale=False), h) for r in value[1]]
            cache[h] = {"at": now, "rows": value[1]}
            changed = True
        else:
            old = cache.get(h)
            old = old if isinstance(old, dict) else {}
            at, kept = old.get("at"), old.get("rows")
            if isinstance(kept, list) and is_number(at) and 0 <= now - at < OVERVIEW_KEEP:
                got = [label_row(dict(r, stale=True, stale_why=value), h)
                       for r in clean_overview_rows(kept)]
            else:
                got = [label_row({"name": host_short(h), "error": "host not answering",
                                  "why": value, "crew": []}, h)]
        for r in got:
            r["host_order"] = order
            rows.append(overview_finish(r))
    if changed:
        try:
            write_json(overview_cache_path(), cache)
        except OSError:
            pass
    rank = {g: i for i, g in enumerate(OVERVIEW_GROUPS)}
    rows.sort(key=lambda r: (rank.get(r.get("group"), 9), r.get("host_order") or 0,
                             r.get("name") or ""))
    return rows


def cmd_overview(args):
    rex_bin, hosts = None, []
    if args.all_hosts:
        rex_bin = find_rex()
        hosts = rex_hosts(rex_bin, args.budget)
    rows = overview_rows(rex_bin, hosts, budget=args.budget)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    if not rows:
        print("no projects yet; run `rex-crew init` in a project root")
        return
    for r in rows:
        print("%-20s %-14s %s" % (r["name"], r.get("host_name") or LOCAL, r["text"]))
        if r.get("crew"):
            print("%-20s %-14s crew: %s" % ("", "", ", ".join(r["crew"])))


# -- Cycling through open project tabs ---------------------------------------
#
# Crew: Next/Previous Project (no default key; next_key/prev_key in setup{})
# run `rex-crew cycle next|prev`. A keypress must not
# wait on a slow host, so the other hosts' open tabs come from a cache: used
# as is while fresh, used and refreshed in the background (`cycle --refresh`)
# while merely recent. With nothing recent, the keypress starts that refresh
# and waits for it at most CYCLE_WAIT seconds, then goes on without it.

CYCLE_FRESH = 15            # seconds the other hosts' tab list is used as is
CYCLE_KEEP = 600            # seconds it is still used while a refresh runs
CYCLE_WAIT = 2.0            # seconds a keypress waits for a list it has to ask for


def cycle_cache_path():
    return os.path.join(state_home(), "cycle-hosts.json")


def refresh_cycle_cache(rex_bin, timeout=HOST_TIMEOUT, hosts=None):
    """Ask every host for its open tabs and save the answer. Hosts that don't
    answer are left out, so their old tabs stop counting. Returns the cache,
    or None when another refresh is already running."""
    os.makedirs(state_home(), exist_ok=True)
    lock = open(cycle_cache_path() + ".lock", "a")
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None
        if hosts is None:
            hosts = rex_hosts(rex_bin, timeout)
        rows, skipped = all_host_rows(rex_bin, hosts=hosts, timeout=timeout,
                                      include_local=False, tabs=True)
        by_host = {}
        for r in rows:
            by_host.setdefault(r["host"], []).append(r)
        cache = {"at": wall(), "hosts": [h for h in hosts if not is_local_host(h)],
                 "rows": by_host, "skipped": skipped}
        write_json(cycle_cache_path(), cache)
        return cache
    finally:
        lock.close()


def refresh_in_background():
    """Start `rex-crew cycle --refresh` detached, so this keypress doesn't wait."""
    try:
        detach(self_command("cycle", "--refresh"),
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL, start_new_session=True,
               env=self_env(outliving_env()))
    except OSError:
        pass


def read_cycle_cache():
    cache = read_json(cycle_cache_path(), None)
    if not isinstance(cache, dict) or not isinstance(cache.get("at"), (int, float)):
        return None
    return cache


def remote_tab_rows(rex_bin, now=None):
    """(rows of other hosts, labeled, in `rex hosts` order; age of the list in
    seconds, or None when there is none)."""
    now = wall() if now is None else now
    cache = read_cycle_cache()
    age = None if cache is None else now - cache["at"]
    if age is None or age < 0 or age >= CYCLE_KEEP:
        # Nothing recent: refresh in the background and wait a little for it.
        # A host that hangs then delays only the next keypress's list.
        refresh_in_background()
        deadline = mono() + CYCLE_WAIT
        while mono() < deadline:
            nap(0.05)
            fresh = read_cycle_cache()
            if fresh is not None and (cache is None or fresh["at"] > cache["at"]):
                cache = fresh
                break
        if cache is None:
            return [], None
        age = max(0.0, now - cache["at"])
    elif age >= CYCLE_FRESH:
        refresh_in_background()
    rows = []
    for host in cache.get("hosts") or []:
        rows += (cache.get("rows") or {}).get(host) or []
    return rows, age


def tab_order(local_rows, remote_rows):
    """The open tabs to cycle through: this machine's, then each host's in
    `rex hosts` order (remote_rows keeps it); by project name within each."""
    out = sorted((r for r in local_rows if r.get("tab")), key=lambda r: r["name"])
    groups, order = {}, []
    for r in remote_rows:
        if not r.get("tab"):
            continue
        if r["host"] not in groups:
            groups[r["host"]] = []
            order.append(r["host"])
        groups[r["host"]].append(r)
    for host in order:
        out += sorted(groups[host], key=lambda r: r["name"])
    return out


def current_tab(tabs, block=None, session=None):
    """The index of the focused tab in tabs, or None. The focused pane (block
    IDs are unique across hosts) decides. The session counts only when no pane
    is given, and only if it holds exactly one of the tabs: a pane in another
    tab of that session (a spare shell tab) is not on a crew tab."""
    if block:
        for i, r in enumerate(tabs):
            if block in (r["tab"].get("blocks") or []):
                return i
        return None
    if session:
        hits = [i for i, r in enumerate(tabs) if r["tab"].get("session_id") == session]
        if len(hits) == 1:
            return hits[0]
    return None


CYCLE_SLOW_KEEP = 120       # seconds a host that didn't answer is skipped by the keys
CYCLE_BUDGET = 3.0          # seconds a keypress may spend asking other hosts


def cycle_slow_path():
    return os.path.join(state_home(), "cycle-slow-hosts.json")


def cycle_slow(host, now=None):
    """Why host was skipped lately for not answering (only slow failures are
    kept: a refusal takes a fraction of a second and may be lifted any time)."""
    now = wall() if now is None else now
    try:
        entry = (read_json(cycle_slow_path(), {}) or {}).get(host) or {}
    except CrewError:
        return None
    if 0 <= now - float(entry.get("at") or 0) < CYCLE_SLOW_KEEP:
        return entry.get("why")
    return None


def mark_slow(host, why=None, now=None):
    """Remember a host that didn't answer, or (why None) forget it."""
    try:
        data = read_json(cycle_slow_path(), {}) or {}
    except CrewError:
        data = {}
    if why is None:
        if host not in data:
            return
        data.pop(host)
    else:
        data[host] = {"at": wall() if now is None else now, "why": why}
    try:
        os.makedirs(state_home(), exist_ok=True)
        write_json(cycle_slow_path(), data)
    except OSError:
        pass  # it is asked again next time


def app_cycle(rex_bin, tabs, direction, cur, client=None, session=None, budget=None):
    """For an action: the tab the Rex app that ran it can show, going round from
    cur. A tab here, it shows itself (the action asks it); a tab on another host
    only if the app switches to it through its own connection to that host,
    which needs Remote Control. A host that refuses is skipped for this round;
    one that doesn't answer for a while; past the time budget, the rest are.
    Returns (index or None, switched, {host: why} for the hosts skipped)."""
    n = len(tabs)
    if not n:
        return None, False, {}
    step = 1 if direction == "next" else -1
    start = (0 if step == 1 else n - 1) if cur is None else (cur + step) % n
    refused = {}
    app, app_why = None, None
    budget = CYCLE_BUDGET if budget is None else budget
    deadline = mono() + budget
    for k in range(n):
        j = (start + k * step) % n
        if j == cur:
            continue
        t = tabs[j]
        host = t["host"]
        if host is None:
            return j, False, refused
        if host in refused:
            continue
        why = cycle_slow(host)
        if why is None and app is None and app_why is None:
            app, app_why = local_app(rex_bin, client, session, timeout=min(2.0, budget))
        if why is None and app is None:
            why = app_why
        if why is None:
            left = deadline - mono()
            if left < 0.5:
                why = "no time left to ask (%ds per key press)" % round(budget)
            else:
                why, slow = show_tab(rex_bin, app, host, t["tab"]["session_id"],
                                     t["tab"]["window_id"], timeout=left)
                if why is None:
                    mark_slow(host, None)
                    return j, True, refused
                if slow:
                    mark_slow(host, why)
        refused[host] = why
    return None, False, refused


def short_switch_why(why):
    why = re.sub(r"^the Rex app didn't switch to it: ", "", why)
    return re.sub(r"; switching from the CLI needs Remote Control on in the app$",
                  " (needs Remote Control)", why)


def skipped_notice(tabs, refused, found):
    """What to tell the user about the other hosts' tabs the app couldn't show:
    "can't show pro's tabs (a, b): Remote Control is off"."""
    parts = []
    for host, why in refused.items():
        names = [t["name"] for t in tabs if t["host"] == host]
        why = short_switch_why(why)
        parts.append("%s's tab%s (%s): %s" % (host_short(host), "" if len(names) == 1 else "s",
                                             ", ".join(names), why))
    return ("skipped " if found else "can't show ") + "; ".join(parts)


def cycle_target(tabs, direction, current):
    """The tab to go to: the next or previous one, wrapping around; from no
    current tab, next is the first and prev the last."""
    if not tabs:
        return None
    step = 1 if direction == "next" else -1
    if current is None:
        return 0 if step == 1 else len(tabs) - 1
    return (current + step) % len(tabs)


def cmd_cycle(args):
    rex_bin = find_rex()
    if args.refresh:
        refresh_cycle_cache(rex_bin)
        return
    if not args.direction:
        raise CrewError("say which way: `rex-crew cycle next` or `rex-crew cycle prev`")
    local = [label_row(r) for r in local_project_rows(tabs=True)]
    remote, age = ([], None) if args.no_hosts else remote_tab_rows(rex_bin)
    tabs = tab_order(local, remote)
    block = args.block or (None if args.session else os.environ.get("REX_BLOCK"))
    cur = current_tab(tabs, block, args.session)
    switched, refused = False, {}
    if args.app:
        i, switched, refused = app_cycle(rex_bin, tabs, args.direction, cur, args.client,
                                         args.session)
    else:
        i = cycle_target(tabs, args.direction, cur)
    result = {"target": None, "from": None, "index": i, "count": len(tabs),
              "hosts_age": None if age is None else round(age, 1)}
    if args.app:
        result["switched"] = switched
        if refused:
            result["skipped"] = {host_short(h): w for h, w in refused.items()}
            result["notice"] = skipped_notice(tabs, refused, i is not None)
    if cur is not None:
        result["from"] = tabs[cur]["label"]
    if i is not None:
        t = tabs[i]
        result["target"] = {"name": t["name"], "host": t["host"], "host_name": t["host_name"],
                            "label": t["label"], "session_id": t["tab"]["session_id"],
                            "window_id": t["tab"]["window_id"]}
    note = None
    if result["target"] and not args.no_focus and not args.app:
        t = result["target"]
        if t["host"] is None:
            focus(Rex(), t["session_id"], t["window_id"], args.client)
        if not args.client:
            note = switch_app(rex_bin, t["host"], t["session_id"], t["window_id"])
        result["switched"] = note is None
        if note:
            result["switch_error"] = note
    if args.app and i is None and cur is not None and not refused:
        result["stay"] = True  # the only crew tab is this one: nothing to do
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    if result["target"] is None:
        print(result.get("notice") or ("this is the only crew tab" if result.get("stay")
                                       else "no crew project tab is open"))
        return
    print("%s (%d of %d)" % (result["target"]["label"], i + 1, len(tabs)))
    if result.get("notice"):
        print("rex-crew: %s" % result["notice"], file=sys.stderr)
    if note:
        print("rex-crew: %s" % note, file=sys.stderr)


# ---------------------------------------------------------------------------
# Updating rex-crew
#
# `rex-crew update` brings the checkout rex-crew runs from up to date (a
# fast-forward of its branch's upstream) and applies what it can:
#   * Rex's config is reloaded: Rex doesn't watch the Lua files. A reload
#     cancels the action that asked for it, so when an action runs the update
#     (crew_update, for --host) the reload runs afterwards, detached.
#   * Claude Code reads the plugin from this folder at each session start; its
#     recorded version is brought in step (`claude plugin update`).
#   * Relays restart on the new code by themselves; their logs are read to
#     confirm it.
#   * Running agents keep the skills they loaded: --restart-idle restarts the
#     idle crew members (never a busy one, the leader or this pane), and the
#     summary names what else needs a restart.

UPDATE_RELAY_WAIT = 25      # seconds to wait for the relays to log their restart
# Inside crew_update (another host asked; rex_crew.lua gives the command 220s)
# every step gets less. A checkout: fetch 60, then plugin_list 30 + 2 x plugin
# 40 + relays 10 = 180 < 220. A Homebrew install: brew update, outdated and
# upgrade share one "brew" deadline of 90 (brew update at most 30 of it), then
# the same 120 = 210 < 220.
UPDATE_ACTION_LIMITS = {"fetch": 60, "plugin": 40, "plugin_list": 30, "relays": 10,
                        "brew": 90, "brew_update": 30, "native": 35}
UPDATE_LIMITS = {"fetch": 120, "plugin": 120, "plugin_list": 60, "relays": UPDATE_RELAY_WAIT,
                 "brew": 900, "brew_update": 300, "native": 900}
BREW_UPGRADE_MIN = 10       # seconds left that are worth starting `brew upgrade` with
UPDATE_HOST_TIMEOUT = 240   # seconds for a whole update on another host
UPDATE_RELOAD_DELAY = 2     # seconds a deferred reload waits for its action to end
VERSION_RE = re.compile(r'^VERSION = "([^"]+)"', re.M)
SKILL_DIRS = ("skills/", ".claude-plugin/", ".agents/", ".codex-plugin/", "rex/opencode/")


class UpdateRefused(CrewError):
    """The checkout can't be updated as it is; nothing was changed."""


def update_self():
    """The installed rex-crew that `update` updates: this script."""
    return TEST_SELF or os.path.realpath(__file__)


def checkout_root():
    """The folder rex-crew runs from (bin/rex-crew's parent's parent)."""
    return os.path.dirname(os.path.dirname(update_self()))


BREW_KEG_RE = re.compile(r"^(?P<prefix>.+)/Cellar/rex-crew/(?P<version>[^/]+)/bin/rex-crew$")


def brew_keg(script=None):
    """This script's Homebrew install, or None for a git checkout (or a copy).
    Homebrew keeps each version in Cellar/rex-crew/VERSION and points
    opt/rex-crew at the current one: paths written anywhere (init.lua, plugin
    records, relays) use opt/, which survives `brew upgrade`; the versioned
    folder goes away with the next cleanup. {prefix, version, keg, opt, bin,
    share}: share is opt/rex-crew/share/rex-crew (the formula's pkgshare),
    or the keg's own when opt is missing."""
    me = script or update_self()
    m = BREW_KEG_RE.match(me)
    if not m:
        return None
    prefix = m.group("prefix")
    keg = os.path.dirname(os.path.dirname(me))
    opt = os.path.join(prefix, "opt", "rex-crew")
    base = opt if os.path.isdir(os.path.join(opt, "share", "rex-crew")) else keg
    return {"prefix": prefix, "version": m.group("version"), "keg": keg, "opt": opt,
            "bin": os.path.join(base, "bin", "rex-crew"),
            "share": os.path.join(base, "share", "rex-crew")}


def package_root(script=None):
    """Where rex-crew's other files are (rex/, skills/, the plugin manifests):
    the checkout, or under Homebrew the stable share/rex-crew."""
    me = script or os.path.realpath(__file__)
    brew = brew_keg(me)
    # Not checkout_root(): that one is for updating, this only finds files.
    return brew["share"] if brew else os.path.dirname(os.path.dirname(me))


def stable_script(script=None):
    """This script by a path that outlives an upgrade: Homebrew's opt/ path, or
    the checkout's own. Used for what runs later or is written down."""
    brew = brew_keg(script)
    return brew["bin"] if brew else (script or os.path.realpath(__file__))


def git(root, *argv, timeout=60):
    """git in root. It can't prompt: no terminal (its own session, so ssh can't
    open /dev/tty either), no credential prompt, and ssh in batch mode unless
    the user configured an ssh command of their own."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    if not env.get("GIT_SSH_COMMAND") and not env.get("GIT_SSH"):
        try:
            own = subprocess.run(["git", "-C", root, "config", "core.sshCommand"],
                                 capture_output=True, text=True, timeout=10,
                                 stdin=subprocess.DEVNULL).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            own = ""
        if not own:
            env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    try:
        p = subprocess.run(["git", "-C", root] + list(argv), capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL, env=env,
                           start_new_session=True)
    except FileNotFoundError:
        return 127, "", "git is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "git %s took over %ds" % (argv[0], timeout)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def version_at(root, rev):
    code, text, _ = git(root, "show", "%s:bin/rex-crew" % rev)
    m = VERSION_RE.search(text) if code == 0 else None
    return m.group(1) if m else None


def plan_update(root, fetch=True, fetch_timeout=120):
    """What updating the checkout would do: {root, branch, upstream, old, new,
    ahead, commits, files, old_version, new_version}. Raises UpdateRefused."""
    code, top, _ = git(root, "rev-parse", "--show-toplevel")
    if code != 0:
        raise UpdateRefused("%s isn't a git checkout; update rex-crew the way it was "
                            "installed" % root)
    if os.path.realpath(top) != os.path.realpath(root):
        raise UpdateRefused("%s is inside the git checkout %s, not one of its own" % (root, top))
    code, branch, _ = git(root, "symbolic-ref", "--short", "-q", "HEAD")
    if code != 0:
        raise UpdateRefused("%s has no branch checked out (detached HEAD); check one out "
                            "first" % root)
    code, upstream, _ = git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if code != 0:
        raise UpdateRefused(
            "branch %s in %s has no upstream, so there is nothing to pull. Merge main into it "
            "by hand (git fetch origin && git merge origin/main), then run `rex-crew update` "
            "again to apply it" % (branch, root))
    code, dirty, _ = git(root, "status", "--porcelain", "--untracked-files=no")
    if code != 0 or dirty:
        raise UpdateRefused("%s has uncommitted changes; commit or stash them first:\n%s"
                            % (root, dirty or "(git status failed)"))
    if fetch:
        code, remote, _ = git(root, "config", "branch.%s.remote" % branch)
        if code == 0 and remote and remote != ".":
            code, _, err = git(root, "fetch", "--quiet", remote, timeout=fetch_timeout)
            if code != 0:
                raise UpdateRefused("git fetch %s failed: %s" % (remote, first_line(err)))
    _, old, _ = git(root, "rev-parse", "HEAD")
    _, new, _ = git(root, "rev-parse", "@{u}")
    _, base, _ = git(root, "merge-base", "HEAD", "@{u}")
    plan = {"root": root, "branch": branch, "upstream": upstream, "old": old, "new": new,
            "ahead": 0, "commits": [], "files": [],
            "old_version": version_at(root, "HEAD"), "new_version": version_at(root, "@{u}")}
    if base == new:  # nothing new upstream; maybe local commits on top
        _, ahead, _ = git(root, "rev-list", "--count", "@{u}..HEAD")
        plan["ahead"] = int(ahead or 0)
        plan["new"], plan["new_version"] = old, plan["old_version"]
        return plan
    if base != old:
        _, ahead, _ = git(root, "rev-list", "--count", "@{u}..HEAD")
        raise UpdateRefused("%s has %s commit(s) that %s doesn't: not a fast-forward. Merge "
                            "%s by hand, then run `rex-crew update` again to apply it"
                            % (branch, ahead or "some", upstream, upstream))
    _, log, _ = git(root, "log", "--oneline", "--no-decorate", "HEAD..@{u}")
    _, files, _ = git(root, "diff", "--name-only", "HEAD", "@{u}")
    plan["commits"] = log.splitlines()
    plan["files"] = files.splitlines()
    return plan


def is_loopback_endpoint(target):
    """Whether a Rex endpoint (http://127.0.0.1:7000, tcp://[::1]:7000,
    localhost:7000) names a loopback host, which is always this machine."""
    try:
        host = urllib.parse.urlsplit(target if "://" in target else "//" + target).hostname
    except ValueError:  # a malformed address, such as "http://["
        return False
    if not host:
        return False
    if host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_server_is_local(rex_bin, timeout=HOST_TIMEOUT):
    """Reloading Rex, or reading which rex_crew.lua it runs, is about this
    machine's server and this checkout. Outside an action (where the pin
    checks the server), REX_SERVER may name another machine's server, which
    can have a file at the same path. A unix socket is on this machine; any
    loopback address too (host_id is per server, not per machine, so a second
    server here would not match); any other address must answer with the
    host_id of this machine's own server (the one rex reaches without
    REX_SERVER). Raises CrewError otherwise."""
    if os.environ.get("REX_CREW_SERVER_INSTANCE"):
        return  # check_pinned_server covers it
    target = (os.environ.get("REX_SERVER") or "").strip()
    if not target or target.startswith(("unix:", "/")) or is_loopback_endpoint(target):
        return
    there = server_host_id(rex_bin, None, timeout)
    env = dict(os.environ)
    env.pop("REX_SERVER", None)
    # --autostart=false: asking must not start a server that wasn't running.
    code, out, _ = run_rex(rex_bin, ["--autostart=false", "--timeout", "%gs" % timeout,
                                     "whoami", "--json"], timeout + 2, env=env)
    try:
        here = (json_loads(out or "{}") or {}).get("host_id") if code == 0 else None
    except (ValueError, AttributeError):
        here = None
    if there and here and there == here:
        return
    raise CrewError("REX_SERVER=%s %s; skipped, as it may be another machine's Rex. Run it "
                    "without REX_SERVER, or there with `rex-crew update --host HOST`"
                    % (target, "answers as host %s, not this machine (%s)" % (there, here)
                       if there and here else "can't be matched to this machine (%s)"
                       % ("no answer from it" if not there else
                          "no answer from this machine's own server")))


def reload_rex(rex_bin, root):
    """`rex config reload` here, and where Rex loads rex_crew.lua from.
    {ok, generation, diagnostics, error, loaded_from, note}."""
    out = {"ok": False, "generation": None, "diagnostics": [], "error": None,
           "loaded_from": None, "note": None}
    try:
        check_pinned_server(rex_bin)  # never reload a server nobody asked about
        check_server_is_local(rex_bin)
    except CrewError as e:
        out["error"] = str(e)
        return out
    code, text, err = run_rex(rex_bin, ["config", "reload", "--json"], 30)
    try:
        data = json_loads(text) if text.strip() else {}
    except ValueError:
        data = {}
    out["generation"] = data.get("generation") if isinstance(data, dict) else None
    out["diagnostics"] = (data.get("diagnostics") or []) if isinstance(data, dict) else []
    out["ok"] = code == 0
    if code != 0 and not out["diagnostics"]:
        out["error"] = first_line(err) or "rex config reload exited %d" % code
    code, text, _ = run_rex(rex_bin, ["actions", "--json"], 15)
    try:
        data = json_loads(text) if code == 0 and text.strip() else None
    except ValueError:
        data = None
    actions = data.get("actions", data) if isinstance(data, dict) else data
    if isinstance(actions, list):
        found = [a for a in actions if isinstance(a, dict) and a.get("name") == "crew_open"]
        source = (found[0].get("source") or "") if found else ""
        path = re.sub(r":\d+$", "", source)
        if not found:
            out["note"] = "Rex hasn't loaded rex-crew's actions; run `install.sh --rex`"
        elif path:
            out["loaded_from"] = path
            mine = os.path.join(os.path.realpath(root), "rex", "rex_crew.lua")
            # Rex gives a file below the config's folder relative to it.
            same = os.path.realpath(path) == mine if os.path.isabs(path) else \
                mine.endswith(os.sep + os.path.normpath(path))
            if not same:
                out["note"] = ("Rex loads rex-crew from %s, not from this checkout; update "
                               "that copy (rexd?) too" % path)
    return out


LUA_MARK_RE = re.compile(r"\brexcrew-lua:(\S+)")


def lua_fingerprint(path):
    """The fingerprint rex_crew.lua gives itself when Rex loads it (see
    fingerprint() there), for the file at path; None if it can't be read."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    adler = zlib.adler32(data) & 0xffffffff
    return "%04x%04x-%d" % (adler >> 16, adler & 0xffff, len(data))


def rex_actions(rex_bin):
    """The actions Rex lists (metadata only; nothing runs), or None."""
    code, text, _ = run_rex(rex_bin, ["actions", "--json"], 15)
    try:
        data = json_loads(text) if code == 0 and text.strip() else None
    except ValueError:
        return None
    actions = data.get("actions", data) if isinstance(data, dict) else data
    return actions if isinstance(actions, list) else None


def loaded_lua_path(source, root):
    """The file an action's source ("path:line") names, or None when it can't
    be told from here: Rex gives a file below init.lua's folder relative to
    it, and the server's init.lua may not be the one this CLI would read.
    Without any source, this checkout's file."""
    path = re.sub(r":\d+$", "", source or "")
    if not path:
        return os.path.join(root, "rex", "rex_crew.lua")
    if not os.path.isabs(path):
        path = os.path.join(os.path.dirname(rex_config_path()), path)
        if not os.path.isfile(path):
            return None
    return path


def parse_lua_mark(keywords):
    """(fingerprint, path or None) from crew_open's rexcrew-lua:... keyword,
    or None without one. An unreadable file gives the fingerprint "none"."""
    mark = LUA_MARK_RE.search(keywords or "")
    if not mark:
        return None
    fp, _, where = mark.group(1).partition("@")
    return fp, (urllib.parse.unquote(where) if where else None)


def lua_staleness(rex_bin, root):
    """Whether Rex runs an older rex_crew.lua than the file on disk:
    {"stale": True/False/None (can't tell), "why": text}. The module names the
    file it was read from, and that exact file is compared."""
    try:
        check_pinned_server(rex_bin)
        check_server_is_local(rex_bin)
    except CrewError as e:
        return {"stale": None, "why": str(e)}
    actions = rex_actions(rex_bin)
    if actions is None:
        return {"stale": None, "why": "can't list Rex's actions"}
    found = [a for a in actions if isinstance(a, dict) and a.get("name") == "crew_open"]
    if not found:
        return {"stale": None, "why": "Rex hasn't loaded rex-crew's actions; run "
                "`install.sh --rex`"}
    mark = parse_lua_mark(found[0].get("keywords"))
    source_path = loaded_lua_path(found[0].get("source"), root)
    if mark is None:
        # A module from before fingerprints. If the file it came from has them
        # now, Rex hasn't loaded the newer file yet; if not, Rex runs a copy
        # that update doesn't refresh (rexd's, say): reloading wouldn't help.
        if source_path is None:
            return {"stale": None, "why": "Rex runs a rex_crew.lua from before this version, "
                    "from %s, which can't be found from here" % found[0].get("source")}
        try:
            with open(source_path, "rb") as f:
                newer = b"rexcrew-lua" in f.read()
        except OSError:
            return {"stale": None, "why": "can't read %s" % source_path}
        if newer:
            return {"stale": True, "why": "Rex runs a rex_crew.lua from before this version"}
        return {"stale": None, "why": "Rex runs an older copy of rex_crew.lua (%s) that "
                "update doesn't refresh" % source_path}
    fp, path = mark
    if fp == "none":
        return {"stale": None, "why": "the rex_crew.lua Rex loaded couldn't read itself"}
    if path and not os.path.isabs(path):
        path = None  # relative to the server's working folder: can't tell from here
    path = path or source_path
    if path is None:
        return {"stale": None, "why": "can't tell which file Rex loaded rex_crew.lua from "
                "(%s)" % found[0].get("source")}
    disk = lua_fingerprint(path)
    if disk is None:
        return {"stale": None, "why": "can't read %s" % path}
    if disk != fp:
        return {"stale": True, "why": "the rex_crew.lua Rex runs is older than %s" % path}
    return {"stale": False, "why": None}


def apply_stale_lua(res, rex_bin, root, check=False, reload_later=False):
    """Nothing to pull, but the checkout may have changed by other means (a
    commit, a pull by hand, a branch switch): reload Rex when it runs an older
    rex_crew.lua than the one on disk. Only then: a reload cancels any action
    running on that server and runs init.lua again."""
    st = lua_staleness(rex_bin, root)
    res["lua"] = st
    if st["stale"] is None:
        res["notes"].append("couldn't tell whether Rex runs the current rex_crew.lua: %s"
                            % st["why"])
    if not st["stale"]:
        return
    if check:
        res["notes"].append("would reload Rex: %s" % st["why"])
    elif reload_later:
        schedule_reload()
        res["reload"] = {"scheduled": True, "why": st["why"]}
    else:
        res["reload"] = dict(reload_rex(rex_bin, root), why=st["why"])


def reload_state_path():
    return os.path.join(state_home(), "update-reload.json")


def schedule_reload():
    """Reload Rex's config from a detached process once the action that runs
    this update has ended: a reload cancels a running action. It keeps the
    pinned instance id on purpose: it lives two seconds, and if Rex restarted
    meanwhile it must not reload whichever server answers now."""
    os.makedirs(state_home(), exist_ok=True)
    write_json(reload_state_path(), {"scheduled_at": wall(), "done": False})
    detach(self_command("update", "--reload-now"),
           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
           stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
           env=self_env())


def deferred_reload():
    nap(UPDATE_RELOAD_DELAY)
    try:
        result = reload_rex(find_rex(), package_root())
    except CrewError as e:
        result = {"ok": False, "error": str(e), "diagnostics": []}
    state = read_json(reload_state_path(), {}) or {}
    state.update(result, done=True, done_at=wall())
    write_json(reload_state_path(), state)


def claude_plugin_step(root, check=False, claude=None, limits=None, if_stale=False):
    """Bring Claude Code's record of the rex-crew plugin in step with this
    checkout. {installed, id, version, folder, updated, note}. if_stale (when
    nothing new came in): a copy is updated only when its recorded version
    isn't the one in root's plugin manifest."""
    limits = limits or UPDATE_LIMITS
    claude = claude or shutil.which("claude")
    if not claude:
        return {"installed": False}
    try:
        p = subprocess.run([claude, "plugin", "list", "--json"], capture_output=True, text=True,
                           timeout=limits["plugin_list"], stdin=subprocess.DEVNULL)
        entries = json_loads(p.stdout) if p.returncode == 0 and p.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        entries = None
    if isinstance(entries, dict):
        entries = entries.get("installed") or entries.get("plugins")
    if not isinstance(entries, list):
        return {"installed": None, "note": "couldn't read `claude plugin list --json`"}
    mine = [e for e in entries if isinstance(e, dict) and str(e.get("id", "")).startswith(
        "rex-crew@")]
    if not mine:
        return {"installed": False}
    e = mine[0]
    res = {"installed": True, "id": e["id"], "version": e.get("version"),
           "folder": e.get("readFromFolder"), "updated": False, "note": None}
    folder = e.get("readFromFolder")
    if folder and os.path.realpath(folder) != os.path.realpath(root):
        res["note"] = "Claude Code reads rex-crew from %s, not this checkout" % folder
        return res
    if folder and e.get("folderVersion") in (None, e.get("version")):
        return res  # read from here, and its recorded version is current
    if if_stale and not folder and e.get("version") == plugin_manifest_version(root):
        return res
    if check:
        res["note"] = "would run `claude plugin update %s`" % e["id"]
        return res
    calls = [] if folder else [[claude, "plugin", "marketplace", "update",
                                e["id"].split("@", 1)[1]]]
    calls.append([claude, "plugin", "update", e["id"]])
    for argv in calls:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=limits["plugin"],
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as err:
            res["note"] = "`%s` failed: %s" % (" ".join(argv[1:]), err)
            return res
        if p.returncode != 0:
            res["note"] = "`%s` failed: %s" % (" ".join(argv[1:]),
                                               first_line(p.stderr or p.stdout))
            return res
    res["updated"] = True
    res["version"] = e.get("folderVersion") or plugin_manifest_version(root)
    return res


def plugin_manifest_version(root):
    """The version in root's .claude-plugin/plugin.json, or VERSION."""
    data = read_json(os.path.join(root, ".claude-plugin", "plugin.json"), None)
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and version else VERSION


def known_projects():
    """Every project on this machine that can be loaded."""
    out = []
    for name in sorted(set(load_registry()) | set(home_crews())):
        try:
            out.append(load_project_by_name(name))
        except CrewError:
            pass
    return out


def relay_restarts(projects, since, wait=UPDATE_RELAY_WAIT, sleep=nap):
    """Read the relays' logs for their restart on the new code. since is an
    ISO time; returns [{project, status, line}] with status "restarted",
    "rejected" (the new code didn't load; the old relay runs on), "unconfirmed"
    (nothing logged in time) or "not running"."""
    waiting, out = {}, []
    for project in projects:
        try:
            running = relay_running(project)
        except OSError:
            running = False
        if not running:
            out.append({"project": project.name, "status": "not running", "line": None})
            continue
        waiting[project.name] = os.path.join(state_home(), "projects",
                                             project.name + ".relay.log")
    deadline = mono() + wait
    while True:
        for name, path in list(waiting.items()):
            try:
                with open(path, errors="replace") as f:
                    lines = f.read().splitlines()[-200:]
            except OSError:
                lines = []
            for line in lines:
                if line[:20] < since:
                    continue
                if "changed on disk; restarting" in line:
                    out.append({"project": name, "status": "restarted", "line": line})
                elif "doesn't load" in line:
                    out.append({"project": name, "status": "rejected", "line": line})
                else:
                    continue
                del waiting[name]
                break
        if not waiting or mono() >= deadline:
            break
        sleep(1)
    out += [{"project": n, "status": "unconfirmed", "line": None} for n in waiting]
    return sorted(out, key=lambda r: r["project"])


def restart_idle_members(projects, me=None):
    """Restart crew members whose agent is idle or done so they load new skills.
    Never the leader, a busy member, a plain shell, or the pane running this
    (me = (project, name)). Returns (restarted, skipped) lists of dicts."""
    rex = Rex()
    world = World(rex)
    restarted, skipped = [], []
    for project in projects:
        rows = member_rows(rex, project, world)
        for row in rows[1:]:
            who = {"project": project.name, "name": row["name"]}
            state = row_state(row)
            why = None
            if me and (project.name, row["name"]) == tuple(me):
                why = "this pane"
            elif row.get("shell") or state == "shell":
                why = "a plain shell"
            elif row["pane"] != "open" or not row["running"]:
                why = "not running"
            elif state not in ("idle", "done"):
                why = state
            if why:
                skipped.append(dict(who, reason=why))
                continue
            try:
                with project.lock():
                    # The state above can be seconds old: ask again, just before.
                    slot = project.slot(row["name"])
                    st = rex.program_state(slot.get("block_id"), slot.get("session"))
                    now = (st or {}).get("state")
                    if now not in ("idle", "done"):
                        skipped.append(dict(who, reason="now %s" % (now or "unknown")))
                        continue
                    if background_tasks(rex, slot.get("block_id"), st, row.get("agent")):
                        skipped.append(dict(who, reason="background tasks"))
                        continue
                    restart_member(rex, project, world, project.member(row["name"]))
                    project.save_state()
                restarted.append(who)
            except CrewError as e:
                skipped.append(dict(who, reason=str(e)))
        if any(r["project"] == project.name for r in restarted):
            ensure_relay(project, rex.bin)
    return restarted, skipped


def checkout_native(root):
    """The checkout's native build, libexec/rex-crew-native."""
    return os.path.join(root, "libexec", "rex-crew-native")


# The sources a native build is made from, as tests/cli/native.py's stale() reads them.
NATIVE_SOURCES = ("bin/rex-crew", "rust/build.rs", "rust/Cargo.toml", "rust/Cargo.lock")


def native_stale(root, files, version):
    """Why the checkout's native build must be built again, or None. Only a
    checkout that has one, or whose build update removed (it left
    libexec/rex-crew-native.wanted): one that never had one runs everything
    in Python and needs no cargo (rust-port.md 6.1)."""
    path = checkout_native(root)
    if not os.path.lexists(path):
        return "it was missing" if os.path.lexists(path + ".wanted") else None
    if any(f.startswith("rust/") for f in files):
        return "the update changed rust/"
    try:
        built = os.path.getmtime(path)
    except OSError:
        built = None
    sources = [os.path.join(root, rel) for rel in NATIVE_SOURCES]
    for folder, dirnames, names in os.walk(os.path.join(root, "rust", "src")):
        dirnames.sort()
        sources += [os.path.join(folder, n) for n in sorted(names) if n.endswith(".rs")]
    for src in sources:
        try:
            if built is not None and os.path.getmtime(src) > built:
                return "it was older than %s" % os.path.relpath(src, root)
        except OSError:
            pass
    if version:  # the stub's VERSION; none read, no telling
        try:
            p = subprocess.run([path, "version"], capture_output=True, timeout=10,
                               stdin=subprocess.DEVNULL)
            have = rex_text(p.stdout).strip() if p.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            have = ""
        if have != "rex-crew %s" % version:
            return "it reported %s, not rex-crew %s" % (have or "nothing", version)
    return None


def native_build_env():
    """The environment rust/install-native runs in: Rex's action environment
    has a short PATH, so cargo's own folder is added when PATH has none."""
    env = dict(os.environ)
    cargo_home = os.path.expanduser("~/.cargo/bin")
    if not shutil.which("cargo") and os.path.isdir(cargo_home):
        env["PATH"] = cargo_home + os.pathsep + env.get("PATH", "")
    return env


def remove_native(root, out):
    """Take the checkout's stale native build away, so the stub runs every
    command in Python, which matches the pulled code; libexec/rex-crew-native
    .wanted beside it says to build it again. Fills out["removed"] (or
    out["remove_error"])."""
    path = checkout_native(root)
    try:
        with open(path + ".wanted", "a"):
            pass
    except OSError:
        pass
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        out["remove_error"] = "%s: %s" % (path, e.strerror)
        return out
    out["removed"] = path
    return out


def build_native(root, why, timeout):
    """rust/install-native in the checkout (cargo build, the version check,
    libexec/rex-crew-native replaced by rename), in its own process group,
    all of which a timeout ends (cargo and rustc too, which would hold the
    build folder's lock). {"built": True, "why": why}, or {"error": its first
    error line}: then the stale build is removed (remove_native) until the
    switch; the next update tries again."""
    try:
        code, out, err = run_in_group([os.path.join(root, "rust", "install-native")], timeout,
                                      cwd=root, env=native_build_env())
    except OSError as e:
        return remove_native(root, {"why": why, "error": str(e)})
    if code is None:
        return remove_native(root, {"why": why, "error": "no build within %ds" % timeout})
    if code == 0:
        try:
            os.remove(checkout_native(root) + ".wanted")
        except OSError:
            pass
        return {"built": True, "why": why}
    lines = [ln.strip() for ln in rex_text(err + out).splitlines() if ln.strip()]
    error = next((ln for ln in lines if ln.startswith("error") or "install-native:" in ln),
                 lines[-1] if lines else "exit status %d" % code)
    return remove_native(root, {"why": why, "error": error})


def native_build_log():
    return os.path.join(state_home(), "native-build.log")


def build_native_later(root, why):
    """For a Rex action, which can't wait for cargo: the stale build is
    removed at once (the stub runs Python meanwhile) and rust/install-native
    runs detached, its output in native-build.log. It installs by rename when
    done and then removes the .wanted marker; if it fails, the marker stays
    and the next update builds it again."""
    out = remove_native(root, {"why": why, "background": True, "log": native_build_log()})
    script = '"$1/rust/install-native" && rm -f "$1/libexec/rex-crew-native.wanted"'
    try:
        os.makedirs(state_home(), exist_ok=True)
        with open(out["log"], "wb") as log:
            detach(["/bin/sh", "-c", script, "sh", root], cwd=root, env=native_build_env(),
                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                   close_fds=True, start_new_session=True)
    except OSError as e:
        out.update(background=False, error=str(e))
    return out


def native_step(res, root, files, version, check, limits, reload_later):
    """Build the checkout's native side again when it is stale."""
    why = native_stale(root, files, version)
    if not why:
        return
    if check:
        res["native"] = {"would_build": True, "why": why}
    elif reload_later:
        res["native"] = build_native_later(root, why)
    else:
        res["native"] = build_native(root, why, limits["native"])


def update_here(check=False, restart_idle=False, all_projects=False, project_arg=None,
                reload_later=False, fetch=True, root=None):
    """Update this machine's checkout and apply it. Returns the result dict."""
    brew = None if root else brew_keg()
    if brew:
        return update_brew(brew, check, restart_idle, all_projects, project_arg, reload_later)
    elsewhere = None if root else brew_install_elsewhere()
    root = root or checkout_root()
    limits = UPDATE_ACTION_LIMITS if reload_later else UPDATE_LIMITS
    res = {"host": None, "root": root, "status": None, "reason": None, "needs": [],
           "notes": [moving_to_brew_note(elsewhere)] if elsewhere else []}
    try:
        plan = plan_update(root, fetch=fetch, fetch_timeout=limits["fetch"])
    except UpdateRefused as e:
        res.update(status="refused", reason=str(e))
        try:  # nothing changes on a refusal; say so if Rex runs an older module
            st = lua_staleness(find_rex(), root)
        except CrewError:
            st = {"stale": None}
        if st.get("stale"):
            res["notes"].append("%s; `rex config reload` applies the file on disk"
                                % st["why"])
        return res
    res.update(plan)
    if plan["old"] == plan["new"]:
        res["status"] = "up to date"
        if plan["ahead"]:
            res["notes"].append("%s has %d commit(s) not in %s"
                                % (plan["branch"], plan["ahead"], plan["upstream"]))
        # A checkout pulled by hand: its native build may lag.
        native_step(res, root, [], plan.get("old_version"), check, limits, reload_later)
        # Nothing new, but the plugin's record may still lag (a checkout
        # committed in, a plain `brew upgrade`). Before the reload: scheduled,
        # it must come last.
        res["claude_plugin"] = claude_plugin_step(root, check=check, limits=limits,
                                                  if_stale=True)
        try:
            rex_bin = find_rex()
        except CrewError:
            rex_bin = None
        if rex_bin:
            apply_stale_lua(res, rex_bin, root, check=check, reload_later=reload_later)
        return res
    if check:
        res["status"] = "would update"
        native_step(res, root, plan["files"], plan.get("new_version"), True, limits, False)
        return res
    since = now_iso()
    code, _, err = git(root, "merge", "--ff-only", "--quiet", plan["new"])
    if code != 0:
        res.update(status="failed", reason="git merge --ff-only failed: %s" % first_line(err))
        return res
    res["status"] = "updated"
    files = plan["files"]
    native_step(res, root, files, plan.get("new_version"), False, limits, reload_later)
    after_update(res, root, "bin/rex-crew" in files,
                 bool([f for f in files if f.startswith(SKILL_DIRS)]), since, limits,
                 restart_idle, all_projects, project_arg, reload_later)
    return res


def after_update(res, root, new_bin, new_skills, since, limits, restart_idle=False,
                 all_projects=False, project_arg=None, reload_later=False):
    """What follows new files, from git or Homebrew: reload Rex, bring the
    Claude Code plugin record in step, let relays re-exec, and say which agents
    need a restart for new skills."""
    try:
        rex_bin = find_rex()
    except CrewError as e:
        rex_bin = None
        res["reload"] = {"ok": False, "error": str(e)}
    if rex_bin and not reload_later:
        res["reload"] = reload_rex(rex_bin, root)
    # Claude Code's plugin record.
    res["claude_plugin"] = claude_plugin_step(root, limits=limits)
    # Relays: they watch bin/rex-crew.
    projects = known_projects()
    if new_bin:
        res["relays"] = relay_restarts(projects, since, wait=limits["relays"])
    # Agents keep what they loaded.
    if new_skills:
        if restart_idle:
            try:
                mine = projects if all_projects else [resolve_project(project_arg)]
                me = identify_block(os.environ.get("REX_BLOCK"))
                res["restarted"], res["not_restarted"] = restart_idle_members(mine, me)
            except CrewError as e:  # the update itself went through
                res["notes"].append("restarting idle members failed: %s" % e)
        res["needs"].append(
            "agents that should use the new skills: a Claude Code, Codex or OpenCode "
            "session loads them when it starts (or /reload-plugins in Claude Code)"
            + ("; busy members and the leader were left alone" if restart_idle else
               "; `rex-crew update --restart-idle` restarts the idle crew members, "
               "`rex-crew restart NAME` one member, and the leader is restarted by hand"))
    if rex_bin and reload_later:
        # Last: the reload cancels the action running this, so it must come
        # after everything else, once the action has returned.
        schedule_reload()
        res["reload"] = {"scheduled": True}


# -- Homebrew installs --------------------------------------------------------


def brew_command(brew=None):
    brew = brew or brew_keg()
    own = os.path.join(brew["prefix"], "bin", "brew") if brew else None
    return own if own and os.access(own, os.X_OK) else shutil.which("brew")


def run_brew(brew_bin, argv, timeout):
    """(exit code or None, stdout, stderr) of a brew command that can't prompt."""
    env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ENV_HINTS="1",
               NONINTERACTIVE="1")
    try:
        p = subprocess.run([brew_bin] + argv, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        return None, "", "no answer within %ds" % timeout
    except OSError as e:
        return None, "", str(e)
    return p.returncode, p.stdout, p.stderr


def brew_outdated(brew_bin, timeout):
    """(installed, newest) when Homebrew has a newer rex-crew, else None.
    Raises UpdateRefused when brew can't tell."""
    code, out, err = run_brew(brew_bin, ["outdated", "--json=v2", "rex-crew"], timeout)
    try:
        data = json_loads(out) if out.strip() else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise UpdateRefused("`brew outdated rex-crew` failed: %s" % (
            first_line(err) or "exit status %s" % code))
    for f in data.get("formulae") or []:
        if f.get("name") in ("rex-crew",) or str(f.get("name", "")).endswith("/rex-crew"):
            installed = (f.get("installed_versions") or ["?"])[-1]
            return installed, f.get("current_version") or "?"
    return None


def tree_digest(root, parts=SKILL_DIRS):
    """A digest of the files under root/parts (skills, plugin manifests), to
    tell whether an upgrade changed them."""
    h = hashlib.sha1()
    for part in parts:
        base = os.path.join(root, part.rstrip("/"))
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                h.update(os.path.relpath(path, root).encode() + b"\0")
                try:
                    with open(path, "rb") as f:
                        h.update(f.read())
                except OSError:
                    pass
    return h.hexdigest()


def shadowing_link(brew=None):
    """A rex-crew earlier on PATH than Homebrew's (install.sh's ~/.local/bin
    link to a checkout, say), as (path, what it points at), or None."""
    brew = brew or brew_keg()
    if not brew:
        return None
    brew_bin = os.path.join(brew["prefix"], "bin")
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or "/.claude/plugins/" in d + "/":
            continue
        cand = os.path.join(d, "rex-crew")
        if not (os.path.isfile(cand) and os.access(cand, os.X_OK)):
            continue
        if os.path.realpath(d) == os.path.realpath(brew_bin) or brew_keg(os.path.realpath(cand)):
            return None  # Homebrew's comes first
        return cand, os.path.realpath(cand)
    return None


def home_short(path):
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def shadow_note(brew=None):
    found = shadowing_link(brew)
    if not found:
        return None
    path, target = found
    return ("%s (%s) comes before Homebrew's rex-crew on PATH, so shells and agents run that "
            "one; remove it to use Homebrew's: `rm %s`%s" % (
                home_short(path), home_short(target), shlex.quote(path),
                " (or `install.sh --uninstall` in that checkout, which also removes its "
                "skill links and plugin)" if os.path.islink(path) else ""))


BREW_PREFIXES = ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew")


def brew_install_elsewhere():
    """Homebrew's rex-crew command when one is installed but this script isn't
    it (a checkout that PATH finds first), else None."""
    me = update_self()
    if TEST_BREW_PREFIXES is not None:
        prefixes = TEST_BREW_PREFIXES.split(os.pathsep)
    else:
        prefixes = [os.environ.get("HOMEBREW_PREFIX")] + list(BREW_PREFIXES)
    for prefix in prefixes:
        if not prefix:
            continue
        cand = os.path.join(prefix, "opt", "rex-crew", "bin", "rex-crew")
        if os.path.isfile(cand) and os.path.realpath(cand) != me:
            return cand
    return None


def moving_to_brew_note(brew_cli):
    """What to do when Homebrew's rex-crew is installed but a checkout runs."""
    share = os.path.join(os.path.dirname(os.path.dirname(brew_cli)), "share", "rex-crew")
    link = os.path.join(os.environ.get("REX_CREW_BIN_DIR") or os.path.expanduser(
        "~/.local/bin"), "rex-crew")
    first = ("`rm %s` (install.sh's link to this checkout; `install.sh --uninstall` here "
             "also removes its skill links and Claude plugin)" % shlex.quote(link)
             if os.path.islink(link) and os.path.realpath(link) == os.path.realpath(__file__)
             else "take this checkout's bin/ off PATH")
    return ("Homebrew's rex-crew is installed too (%s), but this checkout runs, which this "
            "update keeps current. To use Homebrew's: %s, then `rex-crew install-rex` and "
            "`claude plugin marketplace add %s`" % (home_short(brew_cli), first,
                                                    home_short(share)))


def update_brew(brew, check=False, restart_idle=False, all_projects=False, project_arg=None,
                reload_later=False):
    """`rex-crew update` for a Homebrew install: brew update, brew upgrade
    rex-crew, then the same steps as after a git update."""
    limits = UPDATE_ACTION_LIMITS if reload_later else UPDATE_LIMITS
    root = brew["share"]
    res = {"host": None, "root": root, "install": "homebrew", "status": None,
           "reason": None, "needs": [], "notes": [], "old_version": brew["version"],
           "new_version": brew["version"]}
    note = shadow_note(brew)
    if note:
        res["notes"].append(note)
    brew_bin = brew_command(brew)
    if not brew_bin:
        res.update(status="refused", reason="rex-crew came from Homebrew, but `brew` isn't "
                   "found")
        return res
    # One deadline for every brew step (see UPDATE_ACTION_LIMITS).
    deadline = mono() + limits["brew"]
    left = lambda: max(1, int(deadline - mono()))
    code, _, err = run_brew(brew_bin, ["update", "--quiet"], min(limits["brew_update"], left()))
    if code != 0:
        res["notes"].append("`brew update` failed (%s); checked against what Homebrew "
                            "already knew" % (first_line(err) or "exit status %s" % code))
    try:
        newer = brew_outdated(brew_bin, left())
    except UpdateRefused as e:
        res.update(status="refused", reason=str(e))
        return res
    if newer is None:
        res["status"] = "up to date"
        # Nothing new, but the plugin's record may still lag (a checkout
        # committed in, a plain `brew upgrade`). Before the reload: scheduled,
        # it must come last.
        res["claude_plugin"] = claude_plugin_step(root, check=check, limits=limits,
                                                  if_stale=True)
        try:
            rex_bin = find_rex()
        except CrewError:
            rex_bin = None
        if rex_bin:
            apply_stale_lua(res, rex_bin, root, check=check, reload_later=reload_later)
        return res
    res["old_version"], res["new_version"] = newer
    if check:
        res["status"] = "would update"
        return res
    if deadline - mono() < BREW_UPGRADE_MIN:
        res.update(status="failed", reason="brew took the time there was (%ds) before `brew "
                   "upgrade rex-crew`; run `rex-crew update` there" % limits["brew"])
        return res
    since = now_iso()
    skills_before = tree_digest(root)
    code, out, err = run_brew(brew_bin, ["upgrade", "rex-crew"], left())
    if code != 0:
        res.update(status="failed", reason="`brew upgrade rex-crew` failed: %s" % (
            first_line(err) or first_line(out) or "exit status %s" % code))
        return res
    res["status"] = "updated"
    now = brew_keg(os.path.realpath(brew["bin"]))
    if now:
        res["new_version"] = now["version"]
    after_update(res, root, True, tree_digest(root) != skills_before, since, limits,
                 restart_idle, all_projects, project_arg, reload_later)
    return res


def reload_lines(rl):
    """Summary lines for a Rex config reload result."""
    lines = []
    if rl.get("scheduled"):
        lines.append("  Rex config: reload scheduled")
    elif rl.get("ok") and not rl.get("diagnostics"):
        lines.append("  Rex config reloaded (generation %s), no problems" % rl.get("generation"))
    elif rl:
        problems = rl.get("diagnostics") or [rl.get("error")]
        lines.append("  Rex config reload: %s" % "; ".join(
            str(p.get("message", p) if isinstance(p, dict) else p) for p in problems if p))
    if rl.get("note"):
        lines.append("  note: %s" % rl["note"])
    return lines


def native_lines(res):
    """The native build's line of an update summary, when it was built (or
    would be)."""
    nb = res.get("native")
    if not isinstance(nb, dict):
        return []
    why = " (%s)" % nb["why"] if nb.get("why") else ""
    if nb.get("would_build"):
        return ["  native build: would build it again%s" % why]
    if nb.get("built"):
        return ["  native build: built again%s" % why]
    gone = "every command runs in Python until it is built" if nb.get("removed") else \
        "couldn't remove the old one (%s)" % nb.get("remove_error")
    if nb.get("background"):
        return ["  native build: building in the background%s, log in %s; %s"
                % (why, nb.get("log"), gone)]
    if nb.get("error"):
        return ["  native build failed%s: %s; %s (the next update tries again, or run "
                "rust/install-native)" % (why, nb["error"], gone)]
    return []


def update_summary(res):
    """Short text lines for an update result, whatever its outcome, then a
    line for each relay found stuck on old code (restart_stuck_relays)."""
    return update_outcome_lines(res) + [
        "  relay stuck on old code: %s %s" % (r["project"], r["status"])
        for r in res.get("stuck_relays") or []]


def update_outcome_lines(res):
    host = res.get("host")
    where = "" if not host else "%s: " % host_short(host)
    short_sha = lambda s: (s or "?")[:7]
    status = res.get("status")
    if status in ("refused", "failed", "error"):
        return (["%srex-crew not updated: %s" % (where, res.get("reason"))]
                + ["  note: %s" % n for n in res.get("notes") or []])
    ver = lambda a, b: a if a == b else "%s -> %s" % (a, b)
    if res.get("install") == "homebrew":
        if status == "up to date":
            lines = ["%srex-crew %s (Homebrew) is up to date" % (where, res.get("old_version"))]
            if res.get("reload"):
                lines.append("  %s, so:" % res["reload"].get("why", "Rex's config was stale"))
                lines += reload_lines(res["reload"])
            lines += plugin_lines(res, quiet=True)
            return lines + ["  note: %s" % n for n in res.get("notes") or []]
        if status == "would update":
            return (["%srex-crew would update (Homebrew): %s -> %s" % (
                where, res.get("old_version"), res.get("new_version"))]
                + ["  note: %s" % n for n in res.get("notes") or []])
        lines = ["%srex-crew updated by Homebrew: %s -> %s" % (
            where, res.get("old_version"), res.get("new_version"))]
        return lines + update_detail_lines(res)
    if status == "up to date":
        lines = ["%srex-crew is up to date (%s, %s)" % (where, short_sha(res.get("old")),
                                                        res.get("old_version"))]
        if res.get("reload"):
            lines.append("  %s, so:" % res["reload"].get("why", "Rex's config was stale"))
            lines += reload_lines(res["reload"])
        lines += plugin_lines(res, quiet=True) + native_lines(res)
        return lines + ["  " + n for n in res.get("notes") or []]
    lines = ["%srex-crew %s: %s -> %s (%s), %d commit(s), %d file(s)" % (
        where, "would update" if status == "would update" else "updated",
        short_sha(res.get("old")), short_sha(res.get("new")),
        ver(res.get("old_version"), res.get("new_version")), len(res.get("commits") or []),
        len(res.get("files") or []))]
    if status == "would update":
        lines += ["  " + c for c in (res.get("commits") or [])[:10]]
        return lines + native_lines(res)
    return lines + update_detail_lines(res)


def update_detail_lines(res):
    """The lines after an update's first: Rex, the plugin, relays, restarts."""
    lines = reload_lines(res.get("reload") or {}) + plugin_lines(res) + native_lines(res)
    relays = res.get("relays")
    if relays:
        by = {}
        for r in relays:
            by.setdefault(r["status"], []).append(r["project"])
        lines.append("  relays: " + "; ".join("%s %s" % (k, ", ".join(v))
                                              for k, v in sorted(by.items())))
    elif "bin/rex-crew" not in (res.get("files") or []):
        lines.append("  relays: no new relay code")
    if res.get("restarted") is not None:
        lines.append("  restarted idle members: %s" % (", ".join(
            "%s/%s" % (r["project"], r["name"]) for r in res["restarted"]) or "none"))
    for n in res.get("notes") or []:
        lines.append("  note: %s" % n)
    for n in res.get("needs") or []:
        lines.append("  still needs a restart: %s" % n)
    return lines


def plugin_lines(res, quiet=False):
    """The Claude Code plugin's lines of an update summary; quiet (nothing new
    came in): only when its record was brought in step, or there's a note."""
    cp = res.get("claude_plugin") or {}
    lines = []
    if cp.get("installed") and (cp.get("updated") or not quiet):
        folder = cp.get("folder")
        if not folder:
            text = "installed as a copy"
        elif os.path.realpath(folder) == os.path.realpath(res.get("root") or checkout_root()):
            text = "reads this checkout"
        else:
            text = "reads %s" % folder
        if cp.get("updated"):
            text += "; recorded version brought to %s" % cp.get("version")
        lines.append("  Claude Code plugin %s: %s" % (cp.get("id"), text))
    if cp.get("note"):
        lines.append("  note: %s" % cp["note"])
    return lines


def update_on_host(rex_bin, host, check, restart_idle, all_projects,
                   timeout=UPDATE_HOST_TIMEOUT, sleep=nap):
    """Run `rex-crew update` on another host through its crew_update action.
    There is no current project there, so --restart-idle covers them all."""
    args = {"check": bool(check), "restart_idle": bool(restart_idle),
            "all_projects": bool(all_projects or restart_idle)}
    try:
        raw = host_action(rex_bin, host, "crew_update", args, timeout=timeout)
        res = json_loads(raw.get("result")) if isinstance(raw, dict) else None
        if not isinstance(res, dict):
            raise ValueError
    except CrewError as e:
        return {"host": host, "status": "error", "reason": str(e)}
    except (TypeError, ValueError):
        return {"host": host, "status": "error", "reason": "crew_update's answer isn't JSON"}
    res["host"] = host
    if (res.get("reload") or {}).get("scheduled"):
        deadline = mono() + UPDATE_RELOAD_DELAY + 20
        while mono() < deadline:
            sleep(1)
            try:
                raw = host_action(rex_bin, host, "crew_update", {"reload_report": True},
                                  timeout=15)
                rep = json_loads(raw.get("result") or "{}")
            except (CrewError, TypeError, ValueError, AttributeError):
                continue
            if isinstance(rep, dict) and rep.get("done"):
                rep.pop("done", None)
                res["reload"] = rep
                break
        else:
            res["reload"] = {"ok": False, "error": "no reload report within 20s"}
    return res


def cmd_update(args):
    if args.reload_now:
        return deferred_reload()
    if args.reload_report:
        print(json.dumps(read_json(reload_state_path(), {}) or {}))
        return
    named = list(args.host or [])
    rex_bin = None
    hosts = []
    if args.all_hosts or named:
        rex_bin = find_rex()
        hosts = rex_hosts(rex_bin) if args.all_hosts else []
        hosts += [h for h in named if h not in hosts]
    local = not named or args.all_hosts or any(is_local_host(h) for h in named)
    results = []
    if local:
        res = update_here(args.check, args.restart_idle, args.all_projects,
                          args.project, reload_later=args.reload_later)
        if not args.check:
            # Every run, "up to date" included: a relay stuck on old code
            # (rust-port.md 6.3).
            try:
                stuck = restart_stuck_relays(known_projects())
            except (OSError, CrewError) as e:
                stuck = [{"project": "?", "status": "left running: %s" % e}]
            if stuck:
                res["stuck_relays"] = stuck
        results.append(res)
    for h in hosts:
        if is_local_host(h):
            continue
        results.append(update_on_host(rex_bin, h, args.check, args.restart_idle,
                                      args.all_projects, args.timeout))
    failed = any(r.get("status") in ("refused", "failed", "error") for r in results)
    if args.json:
        print(json.dumps(results[0] if len(results) == 1 and not hosts else results,
                         indent=2, ensure_ascii=False))
    else:
        for r in results:
            print("\n".join(update_summary(r)))
    if failed:
        sys.stdout.flush()
        raise CrewError("%d of %d update(s) didn't go through" % (
            sum(r.get("status") in ("refused", "failed", "error") for r in results),
            len(results)))
    unbuilt = sum(isinstance(r.get("native"), dict) and bool(r["native"].get("error"))
                  for r in results)
    if unbuilt:
        sys.stdout.flush()
        raise CrewError("the native build failed%s" % (
            "" if len(results) == 1 else " on %d of %d" % (unbuilt, len(results))))


def cmd_projects(args):
    named = list(args.host or [])
    if args.all_hosts or named:
        rex_bin = find_rex()
        include_local = args.all_hosts or any(is_local_host(h) for h in named)
        hosts = named
        if args.all_hosts:
            # Every host in `rex hosts`, plus any named one it doesn't have.
            hosts = rex_hosts(rex_bin, args.timeout)
            hosts += [h for h in named if h not in hosts]
        rows, skipped = all_host_rows(rex_bin, hosts=hosts, timeout=args.timeout,
                                      include_local=include_local, tabs=args.tabs)
        for s in skipped:
            print("rex-crew: skipped %s" % s["reason"], file=sys.stderr)
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
            return
        if not rows:
            print("no projects yet; run `rex-crew init` in a project root")
        for r in rows:
            # A row from another host may lack a field or have one of another
            # type (an older or newer rex-crew there).
            flag = "" if r.get("config", True) else "  (config missing)"
            print("%-20s %-16s %-4s %s  crew: %s%s" % (
                r["name"], r["host_name"], text_or(r.get("kind"), "?"),
                text_or(r.get("root"), ""), ", ".join(str_list(r.get("crew"))) or "-", flag))
        return
    rows = local_project_rows(tabs=args.tabs)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    if not rows:
        print("no projects yet; run `rex-crew init` in a project root")
    for r in rows:
        flag = "" if r["config"] else "  (config missing)"
        print("%-20s %-4s %s  crew: %s%s" % (r["name"], r["kind"], r["root"],
                                            ", ".join(r["crew"]) or "-", flag))
        print("%-20s      defined in %s" % ("", r["config_path"]))


def mail_header(msg):
    return "[from %s] #%s %s%s" % (msg.get("from"), msg.get("seq"), msg.get("at"),
                                   " (sent %s)" % msg["sent_at"] if msg.get("sent_at") else "")


def cmd_mail(args):
    project = resolve_project(args.project)
    action = args.action or "list"
    cli = project.cli()
    if action in ("next", "read"):
        if action == "read" and not args.id:
            raise CrewError("which message? `%s mail read NUMBER` (`%s mail all` lists them)"
                            % (cli, cli))
        msg, left = take_mail(project, args.id if action == "read" else None)
        if args.json:
            print(json.dumps({"message": msg, "unread": left}, indent=2, ensure_ascii=False))
            return
        if msg is None:
            print("no unread mail")
            return
        print(mail_header(msg))
        print(msg.get("text") or "")
        if left:
            print("\n(%d more unread: handle this one, then run `%s mail next`)" % (left, cli))
        else:
            print("\n(no more unread mail)")
        return
    if action == "all":
        st = mail_state(project)
        msgs = read_mail(project)[-args.lines:] if args.lines else read_mail(project)
        if args.json:
            print(json.dumps([dict(m, read=mail_is_read(st, int(m["seq"]))) for m in msgs],
                             indent=2, ensure_ascii=False))
            return
        if not msgs:
            print("the mailbox is empty")
        for m in msgs:
            mark = " " if mail_is_read(st, int(m["seq"])) else "*"
            print("%s #%-4s %s %s: %s" % (mark, m["seq"], m.get("at"), m.get("from"),
                                         short(m.get("text"), 100)))
        return
    unread = unread_mail(project)  # list
    if args.json:
        print(json.dumps({"unread": len(unread), "messages": [
            {"seq": m["seq"], "id": m.get("id"), "at": m.get("at"), "from": m.get("from"),
             "preview": short(m.get("text"), 100)}
            for m in unread]}, indent=2, ensure_ascii=False))
        return
    if not unread:
        print("no unread mail (`%s mail all` shows the history)" % cli)
        return
    print("%d unread (oldest first; `%s mail next` reads one):" % (len(unread), cli))
    for m in unread:
        print("  #%-4s %s %s: %s" % (m["seq"], m.get("at"), m.get("from"),
                                     short(m.get("text"), 100)))


def cmd_log(args):
    project = resolve_project(args.project)
    entries = read_log(project)
    if args.pending:
        entries = [e for e in entries if e.get("status") == "pending"]
    if args.json:
        print(json.dumps(entries[-args.lines:], indent=2, ensure_ascii=False))
        return
    for e in entries[-args.lines:]:
        if e.get("status") == "delivered":
            status = ""
        elif e.get("status") == "mailed":
            status = "  [mail #%s]" % e.get("mail")
        else:
            status = "  [%s: %s]" % (e.get("status"), e.get("reason", ""))
        print("%s %s -> %s: %s%s" % (e.get("at", ""), e.get("from"), e.get("to"),
                                     short(e.get("text"), 120), status))


def cmd_config(args):
    project = resolve_project(args.project)
    if args.path:
        print(project.config_path)
        return
    # stdout stays plain JSON; where it lives goes to stderr.
    print("# %s" % project.where(), file=sys.stderr)
    for line in settings_summary(project):
        print("#   " + line, file=sys.stderr)
    print(json.dumps(project.config, indent=2, ensure_ascii=False))


# -- Rex integration (palette action and resume rules) -----------------------

LUA_MARKER = "-- rex-crew: managed line"
# Only the module that install-rex copied beside init.lua before 0.2.0 says this.
OLD_LUA_MODULE_SIGN = "`rex-crew install-rex` copies this file to Rex's config directory"


def rex_config_path():
    """The init.lua that Rex reads: $REX_CONFIG, else rex/init.lua in the config dir."""
    env = os.environ.get("REX_CONFIG")
    if env:
        return env
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(xdg, "rex", "init.lua")


def rex_lua_dir():
    """The rex/ folder that holds rex_crew.lua: the checkout's, or Homebrew's
    opt/rex-crew/share/rex-crew/rex (never a versioned Cellar folder)."""
    return os.path.join(package_root(), "rex")


def lua_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def rex_setup_call(python, rex_bin, extra=()):
    opts = []
    if python:
        opts.append("python = %s" % lua_quote(python))
    opts.append("rex_bin = %s" % lua_quote(rex_bin))
    opts += list(extra)
    return 'require("rex_crew").setup{ %s }' % ", ".join(opts)


# One `name = value` option in the managed setup{} line: a quoted string, a
# boolean or a number. install-rex writes python and rex_bin itself; any other
# option there (key, hosts, ...) is the user's, and a reinstall keeps it.
SETUP_LINE_RE = re.compile(r'require\("rex_crew"\)\.setup\{(.*)\} end\)')
OWN_SETUP_OPTIONS = ("python", "rex_bin")
LUA_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
LUA_NUMBER_RE = re.compile(r"-?(?:0[xX][0-9a-fA-F]+|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
                           r"(?:[eE][+-]?[0-9]+)?)$")
LUA_STRING_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"$|\'(?:[^\'\\\n]|\\.)*\'$')


def lua_split(body):
    """Split a Lua table constructor's body at its top-level "," and ";".
    None when a string or brace is left open."""
    parts, depth, quote, start, i = [], 0, None, 0, 0
    while i < len(body):
        ch = body[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return None
        elif ch in ",;" and depth == 0:
            parts.append(body[start:i])
            start = i + 1
        i += 1
    if quote or depth:
        return None
    parts.append(body[start:])
    return parts


def lua_simple_value(text):
    """True for a Lua literal we can copy as is: a string (either quote), a
    number, true/false/nil, or a table of those (items or name = value)."""
    text = text.strip()
    if text in ("true", "false", "nil") or LUA_NUMBER_RE.match(text) or \
            LUA_STRING_RE.match(text):
        return True
    if text.startswith("{") and text.endswith("}"):
        items = lua_split(text[1:-1])
        if items is None:
            return False
        if items and not items[-1].strip():
            items = items[:-1]  # a trailing separator
        for item in items:
            name, eq, value = item.partition("=")
            if eq and LUA_NAME_RE.match(name.strip()) and not value.startswith("="):
                item = value
            if not lua_simple_value(item):
                return False
        return True
    return False


def user_setup_options(text, warn=None):
    """The user's own options from init.lua's managed setup{} line, as Lua text.
    Every option that is a plain literal is kept; anything else (a function
    call, a malformed number such as 1.2.3) is dropped and named on stderr,
    rather than written into a line `rex config check` would then reject."""
    if warn is None:
        warn = lambda msg: print("rex-crew: %s" % msg, file=sys.stderr)
    for line in (text or "").splitlines():
        if LUA_MARKER not in line:
            continue
        m = SETUP_LINE_RE.search(line)
        if not m:
            continue
        pieces = lua_split(m.group(1))
        if pieces is None:
            warn("dropped the setup options in init.lua: unbalanced quotes or braces in %r"
                 % m.group(1).strip())
            return []
        found = []
        for piece in pieces:
            if not piece.strip():
                continue
            name, eq, value = piece.partition("=")
            name = name.strip()
            if not eq or not LUA_NAME_RE.match(name) or value.startswith("=") or \
                    not lua_simple_value(value):
                warn("dropped a setup option from init.lua it can't keep: %r" % piece.strip())
                continue
            if name not in OWN_SETUP_OPTIONS:
                found.append("%s = %s" % (name, value.strip()))
        return found
    return []


def lua_unquote(text):
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), text)


# The line of rex_loader_lines that names the folder rex_crew.lua is loaded from.
LOADER_DIR_RE = re.compile(r'package\.path = "((?:[^"\\]|\\.)*)/\?\.lua;" \.\. path')


def rex_loader_problem(init_path, text=None):
    """Why init.lua's rex-crew lines load nothing, or None when they are fine or absent.

    The lines run inside pcall, so a moved or deleted checkout doesn't break the
    rest of the config; Rex only logs it. This finds that case from the file.
    """
    if text is None:
        try:
            with open(init_path) as f:
                text = f.read()
        except (OSError, UnicodeDecodeError):
            return None
    ours = [ln for ln in text.splitlines() if LUA_MARKER in ln]
    if not ours:
        return None
    for line in ours:
        m = LOADER_DIR_RE.search(line)
        if m:
            module = os.path.join(lua_unquote(m.group(1)), "rex_crew.lua")
            break
    else:  # the one line that versions before 0.2.0 wrote
        module = os.path.join(os.path.dirname(init_path), "rex_crew.lua")
    if os.path.isfile(module):
        return None
    return ("%s loads %s, which is gone, so Rex has no \"Crew: Open Project…\" action or "
            "resume rules; run `install.sh --rex` (or `rex-crew install-rex`) from the "
            "rex-crew checkout you use now" % (init_path, module))


def rex_loader_lines(lua_dir, python, rex_bin, extra=()):
    """The init.lua lines that load rex_crew.lua from lua_dir, each with LUA_MARKER.

    package.path points at lua_dir only while the module loads, so the other
    files in rex/ never shadow the user's own modules. pcall keeps a moved or
    broken checkout from stopping the rest of init.lua. rex.log does nothing in
    a config file, so the error goes into a stand-in for the palette action:
    running it says what went wrong instead of the action just being gone. The
    stand-in is left out when another copy, such as rexd's, already set up.
    """
    body = [
        "do",
        "  local path = package.path",
        "  package.path = %s .. path" % lua_quote(lua_dir + "/?.lua;"),
        "  local ok, err = pcall(function() %s end)" % rex_setup_call(python, rex_bin, extra),
        "  package.path = path",
        # Not when another copy (rexd's) already ran setup: that action works.
        '  if not ok and not package.loaded["rex_crew.setup"] then',
        '    rex.action{ name = "crew_open", title = "Crew: Open Project…", category = "Crew",',
        '      args = { project = "string?" }, run = function()',
        '        error("rex-crew did not load (" .. tostring(err):match("^[^\\n]*") .. '
        '"); run install.sh --rex in your rex-crew checkout", 0)',
        "      end }",
        "  end",
        "end",
    ]
    return ["%s %s" % (line, LUA_MARKER) for line in body]


def check_rex_module(rex, lua_dir, python, rex_bin, extra=()):
    """Load rex_crew.lua in Rex's checker, without the pcall init.lua wraps it in."""
    fd, probe = tempfile.mkstemp(prefix="rex-crew-check-", suffix=".lua")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("package.path = %s .. package.path\n" % lua_quote(lua_dir + "/?.lua;"))
            f.write(rex_setup_call(python, rex_bin, extra) + "\n")
        check = rex.run(["config", "check", probe], check=False)
    finally:
        os.remove(probe)
    if check.returncode != 0:
        print(check.stdout + check.stderr, file=sys.stderr)
        raise CrewError("%s/rex_crew.lua has errors, so %s was not changed"
                        % (lua_dir, rex_config_path()))


def is_old_rex_module(path):
    """True for the copy that install-rex wrote beside init.lua before 0.2.0."""
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    try:
        with open(path) as f:
            return OLD_LUA_MODULE_SIGN in f.read(2048)
    except (OSError, UnicodeDecodeError):
        return False


def cmd_install_rex(args):
    init_path = rex_config_path()
    old_module = os.path.join(os.path.dirname(init_path), "rex_crew.lua")
    lua_dir = rex_lua_dir()
    module = os.path.join(lua_dir, "rex_crew.lua")
    try:
        with open(init_path) as f:
            init_text = f.read()
    except FileNotFoundError:
        init_text = None
    current = init_text or ""
    stale = rex_loader_problem(init_path, current)
    # Our lines, from this version or an older one, all carry the marker.
    kept = "".join(ln for ln in current.splitlines(True) if LUA_MARKER not in ln)
    try:
        rex = Rex()
    except CrewError:
        if args.uninstall:
            rex = None  # removing our lines needs no Rex
        elif args.skip_without_rex:
            print("rex: Rex isn't installed, skipped; install Rex, then run "
                  "`rex-crew install-rex`")
            return
        else:
            raise
    if args.uninstall:
        new_text = kept
    else:
        if init_text is not None:
            # Our own lines run inside pcall, so any error here is the user's.
            check = rex.run(["config", "check", init_path], check=False)
            if check.returncode != 0:
                print(check.stdout + check.stderr, file=sys.stderr)
                raise CrewError("rex config check already reports errors in %s, before any "
                                "change; fix them and run install-rex again (nothing was "
                                "changed)" % init_path)
        # As is (a resolved path breaks on upgrades), except a Homebrew Python:
        # its versioned path goes with python@3.X, so Homebrew's bin/python3.
        # Kept until every command is native (rust-port.md 6.4): Rex's action
        # environment may have no python3 on PATH for the stub's prelude, and
        # `python3 bin/rex-crew` dispatches like the stub does.
        python = lasting_python(sys.executable) or None
        extra = user_setup_options(current)
        check_rex_module(rex, lua_dir, python, rex.bin, extra)
        if kept and not kept.endswith("\n"):
            kept += "\n"
        new_text = kept + "\n".join(rex_loader_lines(lua_dir, python, rex.bin, extra)) + "\n"

    changed = new_text != current
    backup = init_path + ".rex-crew.bak"
    backed_up = False
    if changed:
        # Only the first change is backed up, so the backup stays the file as it
        # was before rex-crew touched it.
        if init_text and not os.path.exists(backup):
            shutil.copyfile(init_path, backup)
            backed_up = True
        os.makedirs(os.path.dirname(os.path.abspath(init_path)), exist_ok=True)
        with open(init_path, "w") as f:  # through a link, if init.lua is one
            f.write(new_text)
    if rex is not None and changed:
        check = rex.run(["config", "check", init_path], check=False)
        if check.returncode != 0:
            print(check.stdout + check.stderr, file=sys.stderr)
            if not args.uninstall:
                if init_text is None:
                    os.remove(init_path)
                else:
                    with open(init_path, "w") as f:
                        f.write(init_text)
                raise CrewError("rex config check reports errors in %s with the rex-crew "
                                "lines in it, so it was put back as it was" % init_path)
            print("note: rex config check reports errors in %s" % init_path, file=sys.stderr)
    if is_old_rex_module(old_module):
        os.remove(old_module)
        print("removed %s, the copy that older versions installed" % old_module)
    reloaded = False
    if rex is not None and changed and not args.no_reload:
        reloaded = rex.run(["config", "reload", "--autostart=false"],
                           check=False).returncode == 0
    if args.uninstall:
        if changed:
            print("removed the rex-crew lines from %s" % init_path)
        else:
            print("%s has no rex-crew lines" % init_path)
    else:
        if stale:
            print("note: %s loaded rex-crew from a checkout that is gone; it loads %s now"
                  % (init_path, module))
        print("%s %s %s" % (init_path, "now loads" if changed else "already loads", module))
        print("Rex palette: \"Crew: Open Project…\"  (CLI: rex do crew_open)")
    if backed_up:
        print("saved the old init.lua as %s" % backup)
    if changed and rex is not None and not args.no_reload and not reloaded:
        print("Rex isn't running here; it reads init.lua when it starts")


def cmd_version(args):
    print("rex-crew %s" % VERSION)


# ---------------------------------------------------------------------------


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


def build_parser():
    # allow_abbrev=False everywhere: an option is taken only by its full name
    # (--proj isn't --project), as the native build will.
    p = GuardedParser(
        prog="rex-crew", allow_abbrev=False,
        description="Run an agent crew (leader + crew panes) in one Rex tab per project.")
    p.add_argument("-p", "--project", help="project name or path (default: this pane's "
                   "project, then the directory)")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", parser_class=CrewParser)

    def add(name, func, help_text, **kw):
        sp = sub.add_parser(name, help=help_text, description=help_text, allow_abbrev=False, **kw)
        sp.set_defaults(func=func)
        return sp

    sp = add("init", cmd_init, "create a crew for this directory: a home crew in "
             "~/.config/rex-crew/crews/NAME (default), or .rex-crew/crew.json with --in-repo")
    sp.add_argument("--in-repo", action="store_true",
                    help="keep the crew in the project's .rex-crew/crew.json (a repo crew)")
    sp.add_argument("--name", help="project name (default: directory name)")
    sp.add_argument("--leader", default="claude", help="leader agent (default: claude)")
    sp.add_argument("--crew", nargs="*", metavar="NAME:AGENT", help="crew members to add")
    sp.add_argument("--root", help="the directory the crew works in (default: current "
                    "directory)")
    sp.add_argument("--force", action="store_true", help="overwrite an existing config")
    sp.add_argument("--effort", help="the crew's default reasoning effort, such as medium")
    sp.add_argument("--model", help="the crew's default model, for members on the leader's "
                    "agent (other agents: `rex-crew set model NAME --agent AGENT`)")

    sp = add("add", cmd_add, "add or update a crew member")
    sp.add_argument("name")
    sp.add_argument("--agent", help="claude, codex, opencode, shell, or one from \"agents\"")
    sp.add_argument("--role", help="what this member is responsible for")
    sp.add_argument("--cwd", help="working directory: relative to the crew's root, or an "
                    "absolute path (a crew can span several repos)")
    sp.add_argument("--arg", action="append", help="extra argument for the agent command "
                    "(repeatable), such as --arg=--verbose")
    sp.add_argument("--effort", help="reasoning effort for this member, such as medium "
                    "(\"default\" clears it: the crew default applies)")
    sp.add_argument("--model", help="model for this member, such as sonnet "
                    "(\"default\" clears it)")

    sp = add("set", cmd_set, "set the crew's default effort or model, or one member's "
             "or the leader's (takes effect when the agent restarts)")
    sp.add_argument("key", choices=SETTINGS)
    sp.add_argument("value", help="the level or model; \"default\" clears it")
    sp.add_argument("--for", dest="target", metavar="NAME",
                    help="a crew member or \"leader\" (default: the crew default)")
    sp.add_argument("--agent", help="for a default model: the agent it is for (default: "
                    "the leader's agent); model names differ between agents")

    sp = add("recrew", cmd_recrew, "re-plan the crew from a plan: add, remove and change "
             "members; restart the changed ones once idle")
    sp.add_argument("--plan", metavar="FILE", help="the crew as it should be, as JSON "
                    "(- for stdin): {\"crew\": [{\"name\", \"agent\", \"role\", "
                    "\"effort\", \"model\", \"cwd\"}], \"defaults\": {...}, "
                    "\"leader\": {...}}; members it leaves out are removed")
    sp.add_argument("--dry-run", action="store_true",
                    help="print what would change, and change nothing")
    sp.add_argument("--close", action="store_true",
                    help="close removed members' panes (each once it is idle)")
    sp.add_argument("--apply-pending", action="store_true",
                    help="restart (or close) the members a re-crew left busy, those now idle")
    sp.add_argument("--json", action="store_true")

    sp = add("move", cmd_move, "move the crew's crew.json and brief.md between the repo "
             "(.rex-crew/) and home (~/.config/rex-crew/crews/NAME)")
    to = sp.add_mutually_exclusive_group(required=True)
    to.add_argument("--to-home", action="store_true", help="make a repo crew a home crew")
    to.add_argument("--to-repo", action="store_true", help="make a home crew a repo crew")

    sp = add("remove", cmd_remove, "remove a crew member from the config")
    sp.add_argument("name")
    sp.add_argument("--close", action="store_true", help="also close its pane")

    sp = add("up", cmd_up, "lead from this pane: open crew panes beside it and start them")
    sp.add_argument("--force", action="store_true",
                    help="lead from this pane even if another tab leads the project")
    sp.add_argument("--fresh", action="store_true", help="start new agent sessions")
    sp.add_argument("--lead", action="store_true",
                    help="then start the leader agent in this terminal (from a plain shell)")
    sp.add_argument("--json", action="store_true")

    sp = add("open", cmd_open, "open or repair a project's tab and go to it")
    sp.add_argument("name", nargs="?", help="project name (see `rex-crew projects`)")
    sp.add_argument("--session", help="Rex session for a new tab (default: this pane's)")
    sp.add_argument("--client", help="Rex app to switch to the tab (needs Remote Control)")
    sp.add_argument("--no-focus", action="store_true")
    sp.add_argument("--fresh", action="store_true", help="start new agent sessions")
    sp.add_argument("--host", help="open it on this Rex host (see `rex hosts`) and switch "
                    "this Rex app to it; `local` is this machine")
    sp.add_argument("--timeout", type=positive_seconds, help="seconds to wait for the host "
                    "(default: %g)" % OPEN_TIMEOUT)
    sp.add_argument("--json", action="store_true")

    sp = add("status", cmd_status, "show each member's pane and what its agent is doing")
    sp.add_argument("--json", action="store_true")

    sp = add("send", cmd_send, "send a message to crew members or the leader")
    sp.intermixed = True
    sp.add_argument("to", help="crew name, comma list, `leader`, or `all`")
    sp.add_argument("message", nargs="*", help="the message (default: read stdin)")
    sp.add_argument("--from", dest="sender", help="sender name to show (default: this pane)")
    sp.add_argument("--force", action="store_true",
                    help="deliver even if the agent waits on the user")

    sp = add("report", cmd_report, "send a message to the leader (for crew members)")
    sp.intermixed = True
    sp.add_argument("message", nargs="*", help="the report (default: read stdin)")
    sp.add_argument("--from", dest="sender", help="sender name to show (default: this pane)")

    sp = add("peek", cmd_peek, "print the end of a member's pane")
    sp.add_argument("name")
    sp.add_argument("-n", "--lines", type=int, default=40)
    sp.add_argument("--compact", action="store_true", help="drop blank lines")

    sp = add("restart", cmd_restart, "restart the agent in a member's pane")
    sp.add_argument("name", help="crew name or `leader`")
    sp.add_argument("--fresh", action="store_true", help="start a new session")
    sp.add_argument("--force", action="store_true",
                    help="restart even a working agent, or one with background tasks")

    sp = add("down", cmd_down, "close crew panes (the leader pane stays)")
    sp.add_argument("names", nargs="*", help="crew names (default: all)")

    sp = add("close", cmd_close, "close a quiet project's tab; `rex-crew open` brings it back "
             "with the agents' sessions resumed")
    sp.add_argument("names", nargs="*", metavar="PROJECT",
                    help="the project (default: this pane's); with --idle, only these")
    sp.add_argument("--force", action="store_true", help="close even if it isn't quiet")
    sp.add_argument("--idle", action="store_true",
                    help="close every quiet project tab on this machine (this pane's own "
                    "project only when named)")
    sp.add_argument("--all-hosts", action="store_true",
                    help="with --idle, also on every host in `rex hosts`")
    sp.add_argument("--dry-run", action="store_true", help="only say what would close")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--timeout", type=positive_seconds, default=CLOSE_HOST_TIMEOUT,
                    help="seconds to wait for each other host (default: %(default)g)")

    sp = add("brief", cmd_brief, "print the role and protocol for this pane's member")
    sp.add_argument("name", nargs="?", help="member name (default: this pane's)")

    sp = add("whoami", cmd_whoami, "show which project and member this pane is")
    sp.add_argument("--json", action="store_true")

    sp = add("overview", cmd_overview, "every crew project and its state: tab, members "
             "working/blocked/done, unread mail (attention first)")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--all-hosts", action="store_true",
                    help="also every host in `rex hosts` (a host that doesn't answer in "
                    "time shows its last answer, marked stale)")
    sp.add_argument("--budget", type=positive_seconds, default=OVERVIEW_BUDGET,
                    help="seconds the other hosts share (default %(default)s)")

    sp = add("projects", cmd_projects, "list known projects")
    sp.add_argument("--all-hosts", action="store_true",
                    help="also list the projects of every host in `rex hosts`")
    sp.add_argument("--host", action="append", metavar="HOST",
                    help="list this host's projects (repeatable; `local` is this machine; "
                    "with --all-hosts, added to the hosts in `rex hosts`)")
    sp.add_argument("--timeout", type=positive_seconds, default=HOST_TIMEOUT,
                    help="seconds to wait for each host (default: %g)" % HOST_TIMEOUT)
    sp.add_argument("--tabs", action="store_true",
                    help="add each project's open tab (\"tab\" in --json; slower)")
    sp.add_argument("--json", action="store_true")

    sp = add("update", cmd_update, "update rex-crew's checkout (git pull --ff-only) and apply "
             "it: reload Rex, update the Claude Code plugin's record, check the relays")
    sp.add_argument("--check", action="store_true", help="only say what would change")
    sp.add_argument("--restart-idle", action="store_true",
                    help="also restart idle crew members (this project's, or every project's "
                    "with --all-projects) so they load new skills; never a busy one or the "
                    "leader")
    sp.add_argument("--all-projects", action="store_true",
                    help="with --restart-idle: every project on this machine")
    sp.add_argument("--host", action="append", metavar="HOST",
                    help="update this host instead, through Rex (repeatable; `local` is "
                    "this machine)")
    sp.add_argument("--all-hosts", action="store_true",
                    help="update this machine and every host in `rex hosts` "
                    "($REX_CREW_HOSTS replaces that list)")
    sp.add_argument("--timeout", type=positive_seconds, default=UPDATE_HOST_TIMEOUT,
                    help="seconds for each other host (default: %g)" % UPDATE_HOST_TIMEOUT)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--reload-later", action="store_true", help=argparse.SUPPRESS)
    sp.add_argument("--reload-now", action="store_true", help=argparse.SUPPRESS)
    sp.add_argument("--reload-report", action="store_true", help=argparse.SUPPRESS)

    sp = add("cycle", cmd_cycle, "go to the next or previous crew project tab that is open, "
             "on this machine and other hosts (Crew: Next/Previous Project)")
    sp.add_argument("direction", nargs="?", choices=("next", "prev"))
    sp.add_argument("--block", help="the focused pane, which names the current tab "
                    "(default: this pane, $REX_BLOCK)")
    sp.add_argument("--session", help="the focused session, when no pane names the tab")
    sp.add_argument("--no-hosts", action="store_true",
                    help="only this machine's tabs")
    sp.add_argument("--no-focus", action="store_true",
                    help="only print the target; don't switch to it")
    sp.add_argument("--client", help="the Rex app to switch (see `rex client ls`)")
    sp.add_argument("--app", action="store_true",
                    help="for the Next/Previous keys: go only to a tab the Rex app can show, switching "
                    "it to another host's tab itself when it allows that (Remote Control), "
                    "and say which tabs it skipped")
    sp.add_argument("--refresh", action="store_true",
                    help="refresh the other hosts' list of open tabs and exit")
    sp.add_argument("--json", action="store_true")

    sp = add("mail", cmd_mail, "read the leader's mailbox: the crew's reports, in order")
    sp.add_argument("action", nargs="?", choices=["list", "next", "read", "all"],
                    help="list (default): unread messages; next: print the oldest unread one "
                    "and mark it read; read ID: one message by number; all: the history")
    sp.add_argument("id", nargs="?", help="the message number for `read`")
    sp.add_argument("-n", "--lines", type=int, default=50, help="messages `all` shows (0: all)")
    sp.add_argument("--json", action="store_true")

    sp = add("log", cmd_log, "show recent crew messages")
    sp.add_argument("-n", "--lines", type=int, default=20)
    sp.add_argument("--pending", action="store_true", help="only undelivered messages")
    sp.add_argument("--json", action="store_true")

    sp = add("config", cmd_config, "print the project's crew config (stderr says where "
             "it lives)")
    sp.add_argument("--path", action="store_true", help="print only its path")

    sp = add("install-rex", cmd_install_rex,
             "add the \"Crew: Open Project…\" action and resume rules to Rex's init.lua")
    sp.add_argument("--uninstall", action="store_true", help="remove the lines again")
    sp.add_argument("--no-reload", action="store_true", help="don't ask Rex to reload init.lua")
    sp.add_argument("--skip-without-rex", action="store_true",
                    help="do nothing when Rex isn't installed (used by install.sh)")

    sp = add("relay", cmd_relay, "deliver queued messages in the background "
             "(started by up, open and status)")
    sp.add_argument("--once", action="store_true", help="deliver what is queued, then exit")

    sp = add("statusline", cmd_statusline, "print the crew status line for this pane "
             "(used by the agents' status lines)")
    sp.add_argument("name", nargs="?", help="member (default: this pane's)")
    sp.add_argument("--claude", action="store_true",
                    help="run as Claude Code's statusLine command: read its JSON on stdin and "
                    "add a line with the model, effort and context used")
    sp.add_argument("--base", choices=("show", "run"),
                    help="with --claude: run your own statusLine command too, and show its "
                    "output (show) or not (run); default: the \"statusline\" setting")
    sp.add_argument("--set-base", choices=("show", "run", "off", "default"),
                    help="save what --claude does with your own statusLine command, for "
                    "this crew (or this machine with --machine); default clears it")
    sp.add_argument("--machine", action="store_true",
                    help="with --set-base: for every crew on this machine (config.json)")
    sp.add_argument("--width", type=int, help="columns available (default: $COLUMNS)")
    sp.add_argument("--color", action="store_true", help="use ANSI colors")
    sp.add_argument("--remove", action="store_true",
                    help="take the crew status line out of the project's "
                    ".claude/settings.local.json")
    sp.add_argument("--claude-refresh", help=argparse.SUPPRESS)
    sp.add_argument("--key", help=argparse.SUPPRESS)
    sp.add_argument("--base-command", help=argparse.SUPPRESS)

    add("version", cmd_version, "print the version")
    return p


def ported_commands():
    """The commands the native build runs: REX_CREW_PORTED in this file's
    prelude, which is the module's __doc__ (one list for both sides)."""
    m = re.search(r'^REX_CREW_PORTED="([^"]*)"$', __doc__ or "", re.M)
    return m.group(1).split() if m else []


def subcommand(argv):
    """The first word past the global options, as the prelude finds it."""
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg in ("-p", "--project"):
            skip = True
        elif not arg.startswith("-"):
            return arg
    return None


def native_path():
    """libexec/rex-crew-native beside this file's real path (the keg's or
    the checkout's)."""
    return os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                         os.pardir, "libexec", "rex-crew-native"))


def run_native(argv):
    """Exec the native build when the prelude would have: run as `python3
    bin/rex-crew` (an old Lua with python =, an old relay) it never saw the
    command. Returns when Python should run it, including when the exec
    fails (missing, wrong architecture): then Python runs it. With
    REX_CREW_IMPL=native a failed exec is an error, as in the prelude."""
    impl = os.environ.get("REX_CREW_IMPL")
    if impl == "python":
        return
    forced = impl == "native"
    # Sent here by a native build older than this file's PORTED (it lacks the
    # command): run it in Python. Popped, so nothing it starts inherits it.
    lacks = os.environ.pop("REX_CREW_NATIVE_LACKS", None)
    if not forced:
        ported = ported_commands()
        if not ported or subcommand(argv) not in ported or subcommand(argv) == lacks:
            return
    native = native_path()
    if not forced and not os.access(native, os.X_OK):
        return
    try:
        os.execv(native, [native] + list(argv))
    except OSError as e:
        if forced:
            print("rex-crew: can't run %s: %s" % (native, e.strerror or e), file=sys.stderr)
            sys.exit(126)


def os_error_text(e):
    """"PATH: Permission denied" for an OSError that names a file, else its
    own text."""
    if e.filename is not None and e.strerror:
        return "%s: %s" % (os.fsdecode(e.filename) if isinstance(e.filename, bytes)
                           else e.filename, e.strerror)
    return e.strerror or str(e)


def main(argv=None):
    if argv is None:
        run_native(sys.argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    try:
        args.func(args)
    except CrewError as e:
        print("rex-crew: %s" % e, file=sys.stderr)
        return e.code
    except KeyboardInterrupt:
        return 130
    except OSError as e:
        # A file that can't be read or written (an agent's sandbox, a folder
        # that isn't one): one line, as any other error. A closed stdout
        # stays what it was, and the relay's log keeps its traceback.
        if isinstance(e, BrokenPipeError) or args.command == "relay":
            raise
        print("rex-crew: %s" % os_error_text(e), file=sys.stderr)
        return 1
    return 0


def utf8_mode_argv():
    """The argv that runs this command again in Python's UTF-8 mode, or None
    when this run is in it already (the stub's launcher passes -X utf8) or
    can't be started again. A direct `python3 bin/rex-crew` gets here: the
    tests' Python path, a hand-run one."""
    if sys.flags.utf8_mode or not sys.executable or not os.path.exists(sys.executable):
        return None
    return ([sys.executable] + subprocess._args_from_interpreter_flags()
            + ["-X", "utf8"] + sys.argv)


if __name__ == "__main__":
    utf8_argv = utf8_mode_argv()
    if utf8_argv:
        try:
            os.execv(utf8_argv[0], utf8_argv)
        except OSError:
            pass    # this run goes on in the locale's encoding
    sys.exit(main())
