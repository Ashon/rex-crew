"""A fake Rex for the black-box tests: a `rex` command that answers from a
world file the test writes, changes it as Rex would, and records every call.

    rex = self.fake_rex()                 # in a CliCase
    blocks = self.crew_tab("demo")        # a tab with the leader and each member
    rex.blocks[blocks["dev"]]["status"] = [{"state": "working", "msg": "tests"}]
    r = self.ok("status", cwd=root)       # saved before each run, reloaded after
    self.rex_calls()                      # [{"argv": [...]}, ...]
    rex.blocks[blocks["dev"]]["ran"]      # command lines typed + enter in the pane

The world (REX_CREW_TEST_REX_WORLD) is plain JSON, shaped like what Rex holds:
    sessions  [{"session_id", "label"}]
    windows   {window_id: {"session_id", "label"}}
    blocks    {block_id: {"window_id", "label", "placement", "process",
                          "status": [records], "resume": [records],
                          "screen": text, "vt": text, "cwd", "env",
                          "line": the shell line being typed, "ran": [lines run],
                          "typed": [text sent to a running agent], "keys": [...],
                          "pastes": [...], "stubborn": ctrl+c doesn't stop it,
                          "on_run": "start" (default) or "ignore",
                          "reports": false: a started program reports no state,
                          "fails": [what fails for this pane: block call methods,
                                    "paste", "send", "send-key", "close"]}}
    ps        {pid: command line}       answered by the fake `ps`
    answers   {"whoami" | "hosts" | "client ls" | "actions" | "config check" |
               "config reload" | "do ACTION": a JSON value, or {"code", "out", "err"},
               or {"sleep": seconds, "then": one of those} for a slow host: the
               call lets the world go (others run meanwhile), waits, answers;
               or {"seq": [one of those, ...]}: the n-th call gets the n-th,
               the last one again after that}
    remotes   {host: a world}           what `rex -S HOST ...` reaches
    focused, selected, closed, closed_windows, remote_do, next_pid: what the
                                        writes left behind
    unsupported [api methods]           an older Rex: each fails as unknown
    checked   [{"path", "text"}]        each file `config check` was given, as it
                                        was then (install-rex's probe is gone after)

Reads: session.list, session.list_blocks, block call process / format /
program_status / program_resume_records, capture, and the answers above.
Writes: session.create, new_window and new_split (panes from the layout's
leaves, in order), set_block_label, set_window_label, focus_window, focus_block,
close_window (the window and its blocks go; its id is added to "closed_windows"),
block.event (paste), send, send-key, block close, -C CLIENT do session.select
and -S HOST do ACTION. Enter at a shell runs the typed line: its first word
becomes the pane's program with a new pid (its ps line is the whole line),
and it reports itself idle (unless "reports" is false). ctrl+c brings a
running program back to the shell. A call the fake doesn't know is recorded
and fails with exit 2 ("fake rex: unsupported").

Each run (and each wait_until poll) reloads the world, replacing rex.blocks
and the rest with fresh dicts: a reference a test keeps (pane = rex.blocks[b])
goes stale after the next run. Read through rex.blocks[b] again each time.

Fake pids start at FIRST_PID, above any real pid (macOS 99999, Linux 2**22),
so code that signals one never reaches a real process. A block named on the
command line (-b) is found only in the session -s names, else in REX_BLOCK's,
as Rex finds it.
"""

import fcntl
import json
import os

FAKE_REX = r'''import fcntl, json, os, sys, time

argv = sys.argv[1:]
world_path = os.environ.get("REX_CREW_TEST_REX_WORLD")
log = os.environ.get("REX_CREW_TEST_REX_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": argv, "cmd": "rex"}) + "\n")

lock = open(world_path + ".lock", "a")
fcntl.flock(lock, fcntl.LOCK_EX)  # one call at a time sees and changes the world
with open(world_path) as f:
    root = json.load(f)
dirty = False


def save():
    tmp = "%s.tmp.%d" % (world_path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(root, f, indent=1)
    os.replace(tmp, world_path)


def done(out=None, code=0, err=""):
    if dirty:
        save()
    if out is not None:
        sys.stdout.write(out if isinstance(out, str) else json.dumps(out) + "\n")
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    sys.exit(code)


def unsupported():
    done(code=2, err="fake rex: unsupported: %s" % " ".join(argv))


# Global options: -S HOST, -C CLIENT, --timeout T, --autostart=false.
args = list(argv)
host = client = None
while args and args[0].startswith("-"):
    a = args.pop(0)
    if a in ("-S", "-C", "--timeout") and args:
        v = args.pop(0)
        if a == "-S":
            host = v
        elif a == "-C":
            client = v
    elif a.startswith("--autostart") or a.startswith("--timeout="):
        pass
    else:
        unsupported()
world = root
if host is not None:
    world = (root.get("remotes") or {}).get(host)
    if world is None:
        done(code=1, err="fake rex: %s: host unreachable" % host)

sessions = world.setdefault("sessions", [])
windows = world.setdefault("windows", {})
blocks = world.setdefault("blocks", {})
ps = world.setdefault("ps", {})


def options(rest):
    # -s X -b B, and the rest in order
    opts, pos = {}, []
    while rest:
        a = rest.pop(0)
        if a in ("-s", "-b") and rest:
            opts[a] = rest.pop(0)
        else:
            pos.append(a)
    return opts, pos


def session_of(target):
    # a session id, or the session holding a block id
    if target in blocks:
        return windows.get(blocks[target].get("window_id"), {}).get("session_id")
    return target


def block_or_fail(b, opts=None):
    """A block by id. From the CLI (opts given) it is looked up as Rex does:
    in the session -s names (a session id, or a block id standing for its
    session), else only in the caller's own session (REX_BLOCK's). API
    payloads name blocks by id, wherever they are."""
    if b not in blocks:
        done(code=1, err="error: block not found: %s" % b)
    if opts is not None:
        scope = opts.get("-s") or os.environ.get("REX_BLOCK")
        if scope is None or session_of(b) != session_of(scope):
            done(code=1, err="error: block not found: %s" % b)
    return blocks[b]


def answer(key, default):
    global dirty
    a = (world.get("answers") or {}).get(key, default)
    if isinstance(a, dict) and "seq" in a:
        used = world.setdefault("seq_used", {})
        n = used.get(key, 0)
        used[key] = n + 1
        dirty = True
        a = a["seq"][min(n, len(a["seq"]) - 1)]
    if isinstance(a, dict) and "sleep" in a:
        # A slow host: other calls see the world while this one waits.
        if dirty:
            save()
            dirty = False
        fcntl.flock(lock, fcntl.LOCK_UN)
        time.sleep(float(a["sleep"]))
        a = a.get("then", {"ok": True})
    if isinstance(a, dict) and "code" in a:
        done(a.get("out", ""), a.get("code", 0), a.get("err", ""))
    done(a)


def new_id(kind, label):
    n = world.get("next_id", 1)
    world["next_id"] = n + 1
    return "%s:fake-%s-%d" % (kind, label or kind, n)


def new_pid():
    pid = root.get("next_pid", 5000001)
    root["next_pid"] = pid + 1
    return pid


def leaves(node, found):
    # the layout's block leaves, in order
    if isinstance(node, dict):
        if isinstance(node.get("block"), dict):
            found.append(node["block"])
            return found
        for v in node.values():
            leaves(v, found)
    elif isinstance(node, list):
        for v in node:
            leaves(v, found)
    return found


def place(window_id, layout):
    ids = []
    for leaf in leaves(layout, []):
        opts = leaf.get("options") or {}
        bid = new_id("block", leaf.get("label"))
        blocks[bid] = {"window_id": window_id, "label": leaf.get("label"),
                       "placement": "placed", "cwd": opts.get("cwd"), "env": opts.get("env"),
                       "screen": "", "status": [], "resume": [], "line": "", "ran": [],
                       "keys": [], "typed": [], "pastes": []}
        ids.append(bid)
    return ids


SHELL = {"foreground": {"argv0": "-zsh", "name": "zsh"}}


def is_shell(block):
    fg = (block.get("process") or {}).get("foreground") or {}
    return not fg or os.path.basename(fg.get("argv0", "").lstrip("-")) in ("zsh", "bash", "sh", "fish")


if args[:2] == ["api", "call"]:
    opts, pos = options(args[2:])
    method = pos[0] if pos else ""
    try:
        payload = json.loads(pos[1]) if len(pos) > 1 else {}
    except ValueError:
        done(code=1, err="error: bad JSON payload")
    if method in (world.get("unsupported") or []):  # an older Rex
        done(code=1, err="error: unknown method %s" % method)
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
    dirty = True
    if method == "session.create":
        sid = new_id("session", payload.get("label"))
        sessions.append({"session_id": sid, "label": payload.get("label")})
        done({"session_id": sid})
    if method == "session.new_window":
        sid = session_of(opts.get("-s"))
        if sid not in {s["session_id"] for s in sessions}:
            done(code=1, err="error: session not found: %s" % opts.get("-s"))
        wid = new_id("window", payload.get("window_label"))
        windows[wid] = {"session_id": sid, "label": payload.get("window_label")}
        if payload.get("focus"):
            world["focused"] = wid
        done({"window_id": wid, "block_ids": place(wid, payload.get("layout"))})
    if method == "session.new_split":
        anchor = payload.get("anchor_id")
        block_or_fail(anchor)
        done({"block_ids": place(blocks[anchor]["window_id"], payload.get("layout"))})
    if method == "session.set_block_label":
        block_or_fail(payload.get("block_id"))["label"] = payload.get("label")
        done({})
    if method == "session.set_window_label":
        if payload.get("window_id") not in windows:
            done(code=1, err="error: window not found: %s" % payload.get("window_id"))
        windows[payload["window_id"]]["label"] = payload.get("label")
        done({})
    if method == "session.close_window":
        wid = payload.get("window_id")
        if wid not in windows:
            done(code=1, err="error: window not found: %s" % wid)
        del windows[wid]
        for b in [b for b, info in blocks.items() if info.get("window_id") == wid]:
            del blocks[b]
        world.setdefault("closed_windows", []).append(wid)
        done({})
    if method == "session.focus_window":
        if payload.get("window_id") not in windows:
            done(code=1, err="error: window not found: %s" % payload.get("window_id"))
        world["focused"] = payload["window_id"]
        done({})
    if method == "session.focus_block":
        block = block_or_fail(payload.get("block_id"))
        if session_of(payload["block_id"]) != opts.get("-s"):
            done(code=1, err="error: block not found: %s" % payload["block_id"])
        world["focused"], world["focused_block"] = block["window_id"], payload["block_id"]
        done({})
    if method == "block.event":
        block = block_or_fail(payload.get("block_id"))
        event = payload.get("event") or {}
        if event.get("type") != "paste":
            unsupported()
        if "paste" in (block.get("fails") or []):
            done(code=1, err="error: fake rex: paste fails here")
        block.setdefault("pastes", []).append((event.get("payload") or {}).get("text"))
        done({})
    dirty = False
    unsupported()

if args[:2] == ["block", "call"]:
    opts, pos = options(args[2:])
    if len(pos) < 1:
        unsupported()
    block = block_or_fail(opts.get("-b"), opts)
    method = pos[0]
    if method in (block.get("fails") or []):
        done(code=1, err="error: fake rex: %s fails here" % method)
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
    block = block_or_fail(opts.get("-b") or (pos[0] if pos else None), opts)
    text = block.get("screen", "")
    done(text if text.endswith("\n") or not text else text + "\n")

if args[:1] in (["send"], ["send-key"]):
    opts, pos = options(args[1:])
    block = block_or_fail(opts.get("-b"), opts)
    if len(pos) != 1:
        unsupported()
    if args[0] in (block.get("fails") or []):
        done(code=1, err="error: fake rex: %s fails here" % args[0])
    dirty = True
    if args[0] == "send":
        if is_shell(block):
            block["line"] = block.get("line", "") + pos[0]
        else:
            block.setdefault("typed", []).append(pos[0])
        done()
    key = pos[0]
    block.setdefault("keys", []).append(key)
    if key == "ctrl+u" and is_shell(block):
        block["line"] = ""
    elif key == "enter" and is_shell(block):
        line, block["line"] = block.get("line", ""), ""
        block.setdefault("ran", []).append(line)
        words = line.split()
        # A shell builtin (`cd DIR`, as a re-crew types before a restart in
        # another folder) leaves the shell in front.
        if words and words[0] not in ("cd", "export") and block.get("on_run", "start") == "start":
            pid = new_pid()
            name = os.path.basename(words[0])
            block["process"] = {"foreground": {"argv0": name, "name": name, "pid": pid}}
            ps[str(pid)] = line
            # A started agent reports itself idle, as real ones do once up.
            block["status"] = [{"state": "idle", "app": name, "updated_at": "fake"}] \
                if block.get("reports", True) else []
    elif key == "ctrl+c" and not is_shell(block) and not block.get("stubborn"):
        block["process"] = None
        block["status"] = []
    done()

if args[:2] == ["block", "close"]:
    opts, pos = options(args[2:])
    b = pos[0] if pos else opts.get("-b")
    if "close" in (block_or_fail(b, opts).get("fails") or []):
        done(code=1, err="error: fake rex: close fails here\nand a second line")
    dirty = True
    del blocks[b]
    world.setdefault("closed", []).append(b)
    done()

if args[:1] == ["do"]:
    if client is not None and args[1:2] == ["session.select"]:
        dirty = True
        world.setdefault("selected", []).append({"client": client, "args": args[2:]})
        done()
    if host is not None and len(args) > 1:
        dirty = True
        root.setdefault("remote_do", []).append({"host": host, "argv": args[1:]})
        answer("do " + args[1], {"ok": True})
    unsupported()

DEFAULTS = {"whoami": {"instance_id": "fake-instance", "host_id": "fake-host"},
            "hosts": {"hosts": []}, "client ls": {"clients": []},
            "actions": {"actions": []}, "config check": {"ok": True, "diagnostics": []},
            "config reload": {"generation": 1, "diagnostics": []}}
if args[:2] == ["config", "check"] and len(args) > 2:
    try:
        with open(args[2], encoding="utf-8", errors="replace", newline="") as f:
            checked = f.read()
    except OSError:
        checked = None
    root.setdefault("checked", []).append({"path": args[2], "text": checked})
    dirty = True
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
if isinstance(command, dict):  # {"hex": ...}: a command line of any bytes
    sys.stdout.buffer.write(bytes.fromhex(command["hex"]) + b"\n")
else:
    print(command)
'''

# Other commands rex-crew runs (claude, brew, xcode-select): each answers from
# rules in REX_CREW_TEST_FAKES, {name: [rule, ...]}. A rule is {"argv": a
# prefix of the arguments, "code", "out", "err"}; the first match answers, and
# a call no rule matches fails with exit 2 ("fake NAME: unsupported"). Every
# call is recorded, as {"argv", "cmd": NAME}.
FAKE_CMD = r'''import json, os, sys

name, argv = sys.argv[1], sys.argv[2:]
log = os.environ.get("REX_CREW_TEST_REX_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": argv, "cmd": name}) + "\n")
rules = []
path = os.environ.get("REX_CREW_TEST_FAKES")
if path:
    with open(path) as f:
        rules = json.load(f).get(name) or []
for rule in rules:
    prefix = rule.get("argv") or []
    if argv[:len(prefix)] == prefix:
        sys.stdout.write(rule.get("out", ""))
        sys.stderr.write(rule.get("err", ""))
        sys.exit(rule.get("code", 0))
sys.stderr.write("fake %s: unsupported: %s\n" % (name, " ".join(argv)))
sys.exit(2)
'''

FAKE_COMMANDS = ("claude", "brew", "xcode-select")

# What a fake command answers before a test says otherwise.
DEFAULT_RULES = {
    "xcode-select": [{"argv": ["-p"], "out": "/Library/Developer/CommandLineTools\n"}],
}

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
        self.extra = {"next_pid": FIRST_PID}  # focused, selected, closed, remote_do, ...
        self._saved = None

    KEYS = ("sessions", "windows", "blocks", "ps", "answers", "remotes")

    def world(self):
        data = dict(self.extra)
        data.update((k, getattr(self, k)) for k in self.KEYS)
        return data

    def _locked(self):
        lock = open(self.path + ".lock", "a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        return lock

    def save(self):
        """Write the world, unless it is what was last read: a background run
        (a relay) may have changed the file since, and that must not be lost."""
        text = json.dumps(self.world(), indent=1)
        if text == self._saved:
            return
        lock = self._locked()
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                f.write(text)
            os.replace(tmp, self.path)
            self._saved = text
        finally:
            lock.close()

    def load(self):
        """Take back what the fake changed during a run."""
        lock = self._locked()
        try:
            with open(self.path) as f:
                data = json.load(f)
        finally:
            lock.close()
        for k in self.KEYS:
            setattr(self, k, data.pop(k, None) or ({} if k != "sessions" else []))
        self.extra = data
        self._saved = json.dumps(self.world(), indent=1)

    def get(self, key, default=None):
        return self.extra.get(key, default)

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
             "screen": screen, "status": [], "resume": [], "line": "", "ran": [],
             "keys": [], "typed": [], "pastes": [], "cwd": cwd}
        if agent:
            pid = self.extra.get("next_pid", FIRST_PID)
            self.extra["next_pid"] = pid + 1
            fg = dict(AGENT_PROCESS.get(agent, {"argv0": agent, "name": agent}), pid=pid)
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
