"""A fake Rex for the black-box tests: a `rex` command that answers from a
world file the test writes, and records every call.

    rex = self.fake_rex()                 # in a CliCase
    blocks = rex.crew_tab("demo")         # a tab with the leader and each member
    rex.blocks[blocks["dev"]]["status"] = [{"state": "working", "msg": "tests"}]
    r = self.ok("status", cwd=root)       # the world is saved before each run
    self.rex_calls()                      # [{"argv": [...]}, ...]

The world (REX_CREW_TEST_REX_WORLD) is plain JSON, shaped like what Rex holds:
    sessions  [{"session_id", "label"}]
    windows   {window_id: {"session_id", "label"}}
    blocks    {block_id: {"window_id", "label", "placement", "process",
                          "status": [records], "resume": [records],
                          "screen": text, "vt": text}}
    ps        {pid: command line}       answered by the fake `ps`
    answers   {"whoami" | "hosts" | "client ls" | "actions" | "config check" |
               "config reload": a JSON value, or {"code", "out", "err"}}
    remotes   {host: a world}           what `rex -S HOST ...` reaches
Fake pids start at FIRST_PID, above any real pid. A block is found only in the
session -s names, else in REX_BLOCK's, as Rex finds it. This is the read side: discovery, process, format, program_status,
program_resume_records, capture, and the answers above. A call the fake
doesn't know is recorded and fails with exit 2 ("fake rex: unsupported").
"""

import json
import os

FAKE_REX = r'''import json, os, sys

argv = sys.argv[1:]
world_path = os.environ.get("REX_CREW_TEST_REX_WORLD")
log = os.environ.get("REX_CREW_TEST_REX_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": argv, "cmd": "rex"}) + "\n")


def done(out=None, code=0, err=""):
    if out is not None:
        sys.stdout.write(out if isinstance(out, str) else json.dumps(out) + "\n")
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    sys.exit(code)


def unsupported():
    done(code=2, err="fake rex: unsupported: %s" % " ".join(argv))


with open(world_path) as f:
    world = json.load(f)

# Global options: -S HOST, -C CLIENT, --timeout T, --autostart=false.
args = list(argv)
host = None
while args and args[0].startswith("-"):
    a = args.pop(0)
    if a in ("-S", "-C", "--timeout") and args:
        v = args.pop(0)
        if a == "-S":
            host = v
    elif a.startswith("--autostart") or a.startswith("--timeout="):
        pass
    else:
        unsupported()
if host is not None:
    remote = (world.get("remotes") or {}).get(host)
    if remote is None:
        done(code=1, err="fake rex: %s: host unreachable" % host)
    world = remote

sessions = world.get("sessions") or []
windows = world.get("windows") or {}
blocks = world.get("blocks") or {}


def options(rest):
    """-s X -b B and positionals."""
    opts, pos = {}, []
    while rest:
        a = rest.pop(0)
        if a in ("-s", "-b") and rest:
            opts[a] = rest.pop(0)
        else:
            pos.append(a)
    return opts, pos


def session_of(target):
    """A session id, or the session holding a block id."""
    if target in blocks:
        return windows.get(blocks[target].get("window_id"), {}).get("session_id")
    return target


def block_or_fail(opts, pos):
    """The block -b (or the first positional) names, looked up as Rex does:
    in the session -s names (a session id, or a block id standing for its
    session), else only in the caller's own session (REX_BLOCK's)."""
    b = opts.get("-b") or (pos[0] if pos else None)
    scope = opts.get("-s") or os.environ.get("REX_BLOCK")
    if b not in blocks or scope is None or session_of(b) != session_of(scope):
        done(code=1, err="error: block not found: %s" % b)
    return b, blocks[b]


def answer(key, default):
    a = (world.get("answers") or {}).get(key, default)
    if isinstance(a, dict) and "code" in a:
        done(a.get("out", ""), a.get("code", 0), a.get("err", ""))
    done(a)


SHELL = {"foreground": {"argv0": "-zsh", "name": "zsh"}}

if args[:2] == ["api", "call"]:
    opts, pos = options(args[2:])
    method = pos[0] if pos else ""
    if method == "session.list":
        done({"sessions": [{"session_id": s["session_id"], "label": s.get("label")}
                           for s in sessions]})
    if method == "session.list_blocks":
        sid = session_of(opts.get("-s"))
        if sid not in {s["session_id"] for s in sessions}:
            done(code=1, err="error: session not found: %s" % opts.get("-s"))
        done({"blocks": [{"block_id": b, "window_id": v.get("window_id"),
                          "label": v.get("label"), "placement": v.get("placement", "placed")}
                         for b, v in blocks.items()
                         if windows.get(v.get("window_id"), {}).get("session_id") == sid]})
    unsupported()

if args[:2] == ["block", "call"]:
    opts, pos = options(args[2:])
    if len(pos) < 1:
        unsupported()
    b, block = block_or_fail(opts, [])
    method = pos[0]
    if method == "process":
        done(block.get("process") or SHELL)
    if method == "format":
        done({"content": block.get("vt", block.get("screen", ""))})
    if method == "program_status":
        done({"records": block.get("status") or []})
    if method == "program_resume_records":
        done({"records": block.get("resume") or []})
    unsupported()

if args[:1] == ["capture"]:
    opts, pos = options(args[1:])
    b, block = block_or_fail(opts, pos)
    text = block.get("screen", "")
    done(text if text.endswith("\n") or not text else text + "\n")

DEFAULTS = {"whoami": {"instance_id": "fake-instance", "host_id": "fake-host"},
            "hosts": {"hosts": []}, "client ls": {"clients": []},
            "actions": {"actions": []}, "config check": {"ok": True, "diagnostics": []},
            "config reload": {"generation": 1, "diagnostics": []}}
for key, default in DEFAULTS.items():
    words = key.split()
    if args[:len(words)] == words:
        answer(key, default)
unsupported()
'''

FAKE_PS = r'''import json, os, sys

argv = sys.argv[1:]
log = os.environ.get("REX_CREW_TEST_REX_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": argv, "cmd": "ps"}) + "\n")
world = {}
path = os.environ.get("REX_CREW_TEST_REX_WORLD")
if path:
    with open(path) as f:
        world = json.load(f)
pid = argv[argv.index("-p") + 1] if "-p" in argv else None
command = (world.get("ps") or {}).get(str(pid)) if pid else None
if argv[:2] != ["-o", "command="] or pid is None:
    sys.stderr.write("fake ps: unsupported: %s\n" % " ".join(argv))
    sys.exit(2)
if command is None:
    sys.exit(1)  # no such process, as ps says it
print(command)
'''

# Above any pid an OS hands out (macOS 99999, Linux at most 2**22), so code
# that signals a fake agent's pid gets ProcessLookupError, never a real process.
FIRST_PID = 5000001

AGENT_PROCESS = {
    "claude": {"argv0": "claude", "name": "node"},
    "codex": {"argv0": "codex", "name": "codex"},
    "opencode": {"argv0": "opencode", "name": "opencode"},
}


class FakeRex(object):
    """The world a test's fake rex answers from. Saved before each run."""

    def __init__(self, path):
        self.path = path
        self.sessions = []
        self.windows = {}
        self.blocks = {}
        self.ps = {}
        self.answers = {}
        self.remotes = {}
        self._next_pid = FIRST_PID

    def world(self):
        return {"sessions": self.sessions, "windows": self.windows, "blocks": self.blocks,
                "ps": self.ps, "answers": self.answers, "remotes": self.remotes}

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.world(), f, indent=1)
        os.replace(tmp, self.path)

    # -- building --------------------------------------------------------

    def session(self, label="main", session_id=None):
        sid = session_id or "session:%s-%d" % (label, len(self.sessions) + 1)
        self.sessions.append({"session_id": sid, "label": label})
        return sid

    def window(self, session_id, label, window_id=None):
        wid = window_id or "window:%s-%d" % (label, len(self.windows) + 1)
        self.windows[wid] = {"session_id": session_id, "label": label}
        return wid

    def block(self, window_id, label, agent=None, command=None, state=None, msg=None,
              screen="", block_id=None, cwd=None):
        """A pane. agent runs it (with a pid; command is its ps line), else a shell."""
        bid = block_id or "block:%s-%d" % (label, len(self.blocks) + 1)
        b = {"window_id": window_id, "label": label, "placement": "placed",
             "screen": screen, "status": [], "resume": []}
        if agent:
            pid = self._next_pid
            self._next_pid += 1
            fg = dict(AGENT_PROCESS.get(agent, {"argv0": agent, "name": agent}), pid=pid)
            if cwd:
                fg["cwd"] = cwd
            b["process"] = {"foreground": fg}
            self.ps[str(pid)] = command or agent
        if state:
            b["status"].append({"state": state, "msg": msg, "app": agent,
                                "updated_at": "2026-01-02T03:04:05Z"})
        self.blocks[bid] = b
        return bid

    def pid(self, block_id):
        return ((self.blocks[block_id].get("process") or {}).get("foreground") or {}).get("pid")


def crew_tab(case, rex, name="demo", running=True, state="idle", session=None):
    """A tab for crew name, as `rex-crew up` leaves it: the leader's and each
    member's panes, labelled, the agents running (else shells), and the
    project's state pointing at them. Returns {member name: block id}."""
    cfg = case.crew_json(name) if os.path.exists(case.home_crew_path(name)) else \
        case.read_json(case.registry()[name]["config"])
    sid = session or rex.session(name)
    wid = rex.window(sid, name)
    members = [("leader", (cfg.get("leader") or {}).get("agent", "claude"))] + \
        [(m["name"], m.get("agent", "claude")) for m in cfg.get("crew") or []]
    found = {}
    for member, agent in members:
        found[member] = rex.block(wid, member, agent=agent if running else None,
                                  state=state if running else None,
                                  block_id="block:%s-%s" % (name, member))
    st = case.state(name) or {}
    st.setdefault("crew", {})
    st["leader"] = dict(st.get("leader") or {}, block_id=found["leader"])
    for member, _ in members[1:]:
        st["crew"][member] = dict(st["crew"].get(member) or {}, block_id=found[member])
    case.write_state(name, st)
    return found
