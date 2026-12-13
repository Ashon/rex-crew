"""A throwaway Rex server for the E2E scripts, and what they share.

Nothing here may reach this machine's own Rex, crews or agents:
  - the server and every command start from an environment with every REX_*
    variable removed (and CLAUDE_CONFIG_DIR, CODEX_HOME pointed at temp
    folders), plus only what the test sets: the throwaway socket, temp crew
    homes, REX_CREW_HOSTS="";
  - before anything is written, `rex whoami` must name the throwaway socket
    and the server process we started, and that process's environment must
    hold no REX_SERVER, REX_BLOCK, REX_SESSION or REX_CREW_PROJECT/NAME;
  - the server's panes run a login zsh with the real HOME, which would find
    the real claude/codex/opencode and reach the real server (panes get
    REX_BLOCK but not REX_SERVER). So ZDOTDIR points at a temp folder whose
    .zshenv exports the throwaway socket and homes, and whose every startup
    file puts stubs first on PATH (claude, codex, opencode, which log and
    exit 1; /etc/zprofile's path_helper reorders PATH in between). A probe
    pane checks what its shell resolves before the test starts.
The build under test is REX_CREW_TEST_BIN (default: this checkout's
bin/rex-crew). Each script cleans up after itself: relays it started, the
server, the temp folder (kept with --keep).
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
BIN = os.path.abspath(os.environ.get("REX_CREW_TEST_BIN") or os.path.join(ROOT, "bin", "rex-crew"))
LUA_DIR = os.path.join(ROOT, "rex")
AGENT = os.path.join(HERE, "agent.py")
STUBBED = ("claude", "codex", "opencode")
SERVER_ENV_FORBIDDEN = ("REX_SERVER", "REX_BLOCK", "REX_SESSION", "REX_CREW_PROJECT",
                        "REX_CREW_NAME")

STUB = """#!/bin/sh
echo "$0 $*" >> %(log)s
echo "E2E stub: the real $(basename "$0") must not run here" >&2
exit 1
"""


def python_runnable(path):
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and b"python" in head


class Throwaway(object):

    def __init__(self, name, init_lua="", keep=None):
        self.name = name
        self.keep = "--keep" in sys.argv if keep is None else keep
        self.rex = shutil.which("rex")
        if not self.rex:
            raise SystemExit("e2e: no rex on PATH")
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="rex-crew-e2e-%s-" % name))
        self.sock = "unix://" + os.path.join(self.dir, "r.sock")
        self.home = os.path.join(self.dir, "state")
        self.cfg = os.path.join(self.dir, "cfg")
        self.stubs = os.path.join(self.dir, "stubs")
        self.zdot = os.path.join(self.dir, "zdot")
        self.init_lua_text = init_lua
        self.ok = True
        self.srv = None
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith("REX_") and k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME",
                                                           "ZDOTDIR")}
        clean["PATH"] = os.pathsep.join([self.stubs, clean.get("PATH", "/usr/bin:/bin")])
        clean["CLAUDE_CONFIG_DIR"] = os.path.join(self.dir, "claude")
        clean["CODEX_HOME"] = os.path.join(self.dir, "codex")
        self.clean = clean
        self.crew_env = {"REX_CREW_HOME": self.home, "REX_CREW_CONFIG_HOME": self.cfg,
                         "REX_CREW_HOSTS": ""}
        self.env = dict(clean, REX_SERVER=self.sock, REX_BIN=self.rex, **self.crew_env)

    # -- reporting -------------------------------------------------------

    def check(self, what, cond, extra=""):
        print(("PASS " if cond else "FAIL ") + what
              + ((" :: " + str(extra)[-1200:]) if not cond else ""), flush=True)
        self.ok = self.ok and bool(cond)
        return bool(cond)

    @staticmethod
    def wait_for(cond, secs):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.3)
        return bool(cond())

    # -- running ---------------------------------------------------------

    def crew_argv(self, *args):
        if python_runnable(BIN):
            return [sys.executable, BIN] + list(args)
        return [BIN] + list(args)

    def crew(self, *args, env=None, stdin=None, timeout=120):
        return subprocess.run(self.crew_argv(*args), env=dict(self.env, **(env or {})),
                              input=stdin, capture_output=True, text=True, timeout=timeout)

    def R(self, *args, timeout=30):
        """rex against the throwaway server only."""
        return subprocess.run([self.rex, "-S", self.sock, "--autostart=false"] + list(args),
                              env=self.clean, capture_output=True, text=True, timeout=timeout)

    def type_into(self, block, line):
        """Type a line into a pane of the throwaway server and press enter.
        Never one of this machine's panes."""
        assert block and block != os.environ.get("REX_BLOCK"), block
        self.R("send", "-s", block, "-b", block, line)
        self.R("send-key", "-s", block, "-b", block, "enter")

    def pane_command(self, *args):
        """A shell line that runs the build inside a throwaway pane."""
        env = "REX_SERVER=%s REX_BIN=%s REX_CREW_HOSTS= REX_CREW_HOME=%s REX_CREW_CONFIG_HOME=%s" % (
            shlex.quote(self.sock), shlex.quote(self.rex), shlex.quote(self.home),
            shlex.quote(self.cfg))
        return env + " " + " ".join(shlex.quote(a) for a in self.crew_argv(*args))

    # -- the stand-in agent's files ----------------------------------------

    def agent_preset(self, **extra):
        """An agent preset that runs tests/e2e/agent.py: it logs its argv to
        argv-NAME, reports the state in state-NAME and logs what is typed into
        it to got-NAME (all in self.dir)."""
        preset = {"start": [sys.executable, AGENT, self.dir, "{name}"], "prompt": "none",
                  "session": "none", "reports_state": True}
        preset.update(extra)
        return preset

    def argv(self, name):
        try:
            with open(os.path.join(self.dir, "argv-" + name)) as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def got(self, name):
        try:
            with open(os.path.join(self.dir, "got-" + name)) as f:
                return f.read()
        except OSError:
            return ""

    def set_state(self, name, state):
        with open(os.path.join(self.dir, "state-" + name), "w") as f:
            f.write(state)

    def state(self, project):
        with open(os.path.join(self.home, "projects", project + ".json")) as f:
            return json.load(f)

    def write_crew(self, project, config):
        d = os.path.join(self.cfg, "crews", project)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "crew.json"), "w") as f:
            json.dump(config, f, indent=2)
        return d

    def windows(self):
        out = set()
        listing = json.loads(self.R("api", "call", "session.list", "{}").stdout or "{}")
        for s in listing.get("sessions") or []:
            data = json.loads(self.R("api", "call", "-s", s["session_id"], "session.list_blocks",
                                     "{}").stdout or "{}")
            out |= {b.get("window_id") for b in data.get("blocks") or [] if b.get("window_id")}
        return out

    def relay_pids(self, project=None):
        found = set()
        projects = os.path.join(self.home, "projects")
        if not os.path.isdir(projects):
            return found
        for n in os.listdir(projects):
            if n.endswith(".relay.log") and (project is None or n == project + ".relay.log"):
                with open(os.path.join(projects, n)) as f:
                    found |= {int(p) for p in re.findall(r"relay (\d+): started", f.read())}
        return found

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except (ProcessLookupError, TypeError):
            return False

    # -- the server --------------------------------------------------------

    def start(self):
        for d in (self.stubs, self.zdot, self.home, self.cfg, self.clean["CLAUDE_CONFIG_DIR"],
                  self.clean["CODEX_HOME"]):
            os.makedirs(d, exist_ok=True)
        for name in STUBBED:
            path = os.path.join(self.stubs, name)
            with open(path, "w") as f:
                f.write(STUB % {"log": shlex.quote(os.path.join(self.dir, "stub-calls.log"))})
            os.chmod(path, 0o755)
        exports = dict(self.crew_env, REX_SERVER=self.sock, REX_BIN=self.rex,
                       CLAUDE_CONFIG_DIR=self.clean["CLAUDE_CONFIG_DIR"],
                       CODEX_HOME=self.clean["CODEX_HOME"])
        with open(os.path.join(self.zdot, ".zshenv"), "w") as f:
            f.write("export PATH=%s:$PATH\n" % shlex.quote(self.stubs))
            for k, v in sorted(exports.items()):
                f.write("export %s=%s\n" % (k, shlex.quote(v)))
        # A login shell then runs /etc/zprofile, whose path_helper puts the
        # system paths (Homebrew's too) back in front: the stubs go first
        # again in every file that runs after it.
        for rc in (".zprofile", ".zshrc", ".zlogin"):
            with open(os.path.join(self.zdot, rc), "w") as f:
                f.write("export PATH=%s:$PATH\n" % shlex.quote(self.stubs))
        with open(os.path.join(self.dir, "init.lua"), "w") as f:
            f.write(self.init_lua_text)
        server_env = dict(self.clean, ZDOTDIR=self.zdot, **self.crew_env)
        self.srv = subprocess.Popen(
            [self.rex, "server", "run", "--listen", self.sock, "--config",
             os.path.join(self.dir, "init.lua"), "--state-dir", os.path.join(self.dir, "st"),
             "--restore=false", "--log-level", "warn"],
            env=server_env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=open(os.path.join(self.dir, "server.err"), "w"))
        self.wait_for(lambda: os.path.exists(self.sock[len("unix://"):]), 10)
        self.guard()
        return self

    def guard(self):
        who = {}
        if self.wait_for(lambda: self.R("whoami", "--json").returncode == 0, 10):
            who = json.loads(self.R("whoami", "--json").stdout or "{}")
        if not (who.get("endpoint") == self.sock and who.get("pid") == self.srv.pid):
            self.stop()
            raise SystemExit("e2e: %s doesn't answer as the server this script started: %r"
                             % (self.sock, who))
        env = subprocess.run(["ps", "eww", "-p", str(self.srv.pid)], capture_output=True,
                             text=True).stdout
        bad = [k for k in SERVER_ENV_FORBIDDEN if re.search(r"(^|\s)%s=" % k, env)]
        if bad:
            self.stop()
            raise SystemExit("e2e: the throwaway server inherited %s" % ", ".join(bad))
        # A pane's shell: stubs first, the throwaway socket set.
        probe = json.loads(self.R("new", "e2e-probe", "--json").stdout or "{}")
        block = ((probe.get("initial_windows") or [{}])[0].get("block_ids") or [None])[0]
        out = os.path.join(self.dir, "probe.txt")
        if block:
            self.type_into(block, "{ command -v %s; echo \"$REX_SERVER\"; } > %s"
                           % (" ".join(STUBBED), shlex.quote(out)))
        seen = []
        if self.wait_for(lambda: os.path.exists(out) and
                         len(open(out).read().splitlines()) == len(STUBBED) + 1, 15):
            seen = open(out).read().splitlines()
        want = [os.path.join(self.stubs, n) for n in STUBBED] + [self.sock]
        if probe.get("session_id"):
            self.R("session", "close", probe["session_id"])
        if seen != want:
            self.stop()
            raise SystemExit("e2e: a throwaway pane's shell sees %r, not the stubs and the "
                             "throwaway socket %r" % (seen, want))
        print("e2e %s: throwaway Rex %s (pid %d), checked" % (self.name, self.sock, self.srv.pid),
              flush=True)

    def ours(self, pid):
        """True when pid is still a relay this test started: its command line
        says relay and names a crew under the throwaway folder. A relay that
        ended earlier leaves its pid in the log, and the system may since
        have given that pid to something else."""
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                             text=True).stdout
        return " relay" in cmd and self.dir in cmd

    def stop(self):
        for pid in self.relay_pids():
            if self.alive(pid) and self.ours(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        if self.srv is not None:
            self.R("server", "stop")
            try:
                self.srv.wait(10)
            except subprocess.TimeoutExpired:
                self.srv.kill()
                self.srv.wait()
            self.srv = None
        stub_log = os.path.join(self.dir, "stub-calls.log")
        if os.path.exists(stub_log):
            with open(stub_log) as f:
                self.check("no real agent was asked for", False, f.read())
        if self.keep:
            print("kept", self.dir)
        else:
            shutil.rmtree(self.dir, True)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
        return False

    def finish(self):
        print("%s: %s" % (self.name, "ALL PASS" if self.ok else "SOME FAILED"), flush=True)
        return 0 if self.ok else 1
