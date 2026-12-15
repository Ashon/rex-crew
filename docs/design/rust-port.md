# Porting rex-crew to a single Rust binary

Status: approved 2026-12-13 (against 0.4.2 / 95fc25e), with the decisions in section 2, and
revised after review.

## 1. Why, and what we measured

rex-crew is one Python 3.8+ script, `bin/rex-crew` (7,870 lines, stdlib only). It comes with
`tests/test_rex_crew.py` (7,180 lines, 502 tests, most of which call internals) and
`rex/rex_crew.lua` (544 lines, loaded by Rex). Homebrew installs the tag's source tarball, and
macOS's or Homebrew's `python3` runs it. Three things hurt:

1. **Python paths.**
   - `/usr/bin/python3` is a shim. Without the Command Line Tools it opens an install dialog
     instead of running.
   - Homebrew Pythons are versioned (`opt/python@3.15/bin/python3.15`) and go away on upgrade
     under running relays (fixed in 0.4.1/0.4.2 with `self_python()` and `usable_python()`).
   - init.lua carries a `python = ...` path that has to be kept right.
2. **Status line cost.** Claude Code runs `rex-crew statusline --claude` every 5 s
   (`STATUSLINE_REFRESH`) in every Claude pane, and on every event.
3. **Relay memory.** There is one long-lived Python process per open crew.

Measurements were taken with `statusline --claude`, a sample Claude JSON on stdin, and a
throwaway crew in temp homes. There was no relay (`REX_CREW_NO_RELAY=1`) and no Rex calls (the
snapshot was fresh). The first run is shown separately from the median of the next 24.

| | this Mac, CLT Python 3.9.6 | the Pro, Homebrew Python 3.15.3 |
|---|---|---|
| `python -c pass` | 15.9 ms (21.5 through the `/usr/bin/python3` shim) | 17.2 ms |
| compiling `bin/rex-crew` alone | 53.6 ms | 56.8 ms |
| `statusline --claude`, first / median | 83.0 / 83.0 ms (shim: 87.7 / 88.0) | 80.6 / 82.6 ms |
| the same through a cached-module launcher | 46.6 ms | – |
| `/usr/bin/true` (native floor) | 1.8 ms | – |
| one `rex` CLI call (`rex whoami --json`) | 24.8 ms | – |
| peak RSS of one status line run | 41 MB | – |
| relay RSS | 43 MB (1 relay) | 49.6–50.2 MB each (6 relays, ≈ 300 MB) |

What this means:

- **The cost is all startup.** The first run is no slower than the median, so there is no warm
  cache to win. A truly cold run (page cache evicted) was not measured; it needs `sudo purge`.
- **Compilation is the biggest part.** A script run directly is never cached as `.pyc`, so
  every status line recompiles 7.8k lines (≈ 37–40 ms of the ≈ 82 ms).
- **On the Pro it adds up.** About 28 Claude panes × one run per 5 s ≈ 5.6 runs/s × 82 ms ≈ 0.46
  of a CPU core, all the time, before the user's own base status line command. A Rust status line
  should land under 5 ms (≈ 0.03 core).
- **A cheaper Python-side fix exists** (phase 0a, done as a patch):
  - `bin/rex-crew` stays the real file; only its compiled code is cached.
  - Python compiles a script whole before running any of it, so the loader is an `sh` prelude:
    the file starts `#!/bin/sh`, and its first lines are a string to Python.
  - Run as a command, `sh` starts `python3 -c LOADER`. The loader reads the file, keys a cache
    entry on sha256(content + `sys.version`) in the user cache folder, loads it with `marshal`
    or compiles and writes it atomically, then executes it as `__main__`.
  - Run as `python3 bin/rex-crew` (tests, relays, the smoke test, Lua with `python =`), it is
    plain Python as before.
  - Measured as a command through `/usr/bin/python3`: 86 → 56 ms median. The first run after
    the file changes compiles and writes the cache (~100 ms). The earlier estimate (46.6 ms, a
    module launcher) was without the shim, `sh` and hashing.
  - The cache honours `PYTHONDONTWRITEBYTECODE`/`-B`, and entries unused for 30 days are pruned
    on a cache miss.
  - It does not fix paths or memory.
- **The port does not make `rex` calls cheaper.** Each `rex` call costs ≈ 25 ms of process
  startup. A relay tick runs every 3 s (`SNAPSHOT_EVERY`), and on every loop pass while outbox
  files wait. Each tick builds a `World` (lists sessions and blocks), then reads `process` and
  `program_state` for each member for the snapshot. That is about 1 + sessions + 2 × members
  `rex` processes per tick (from reading the code, not measured). See decision 9 and section 9.

## 2. Decisions, goals and non-goals

### Decisions (the user, 2026-12-13)

1. **Targets:** Apple silicon macOS only.
2. **Options:** full option names only, with no argparse prefix abbreviations. Byte parity of
   `--help` is a non-goal.
3. **Phase 0a now:** the code cache ships in the next patch release.
4. **Signing:** the linker's ad-hoc signature is enough for the Homebrew bottles.
5. **Checkouts:** git checkout installs stay supported for development; they need `cargo`.
6. **Minimum macOS:** whatever Rex supports.
7. **Feature freeze:** each command is frozen once it is being ported (bug fixes only, made in
   both implementations).
8. **Python fallback:** `REX_CREW_IMPL=python` and `libexec/` stay for one release after the
   switch (0.6.0), and go in the next.
9. **A batched Rex API:** a later investigation, outside this plan.

### Goals

- **One self-contained binary, `rex-crew`.** It links only macOS's libSystem (dynamically, as
  every macOS program does). Nothing to find: no Python, no CLT dialog, no `python =` line in
  init.lua.
- **Behaviour parity, so both versions can run side by side on the same files** during the
  transition: a Python relay with a Rust status line, a Rust `send` with a Python relay, and so
  on. In detail:
  - **File formats:** read and write every file the same way:
    - the crew config: `crew.json`;
    - the registry: `projects.json`;
    - in `projects/`:
      - state: `NAME.json`;
      - log: `NAME.log.jsonl`;
      - mailbox: `NAME.mail.jsonl` and `NAME.mail.json`;
      - snapshot: `NAME.status.json`;
      - relay log: `NAME.relay.log`;
      - locks: `NAME.lock`, `NAME.mail.lock`, `NAME.relay.lock`;
      - relay stop request: `NAME.relay.stop` (`close` writes it; `ensure_relay` removes
        it, even while a relay runs, since its callers want the project served);
    - outbox files: `.rex-crew/outbox/SENDER/%020d-ID.json`;
    - `statusline/SID.json` with its `.lock` and `.in`;
    - `overview-hosts.json`, `cycle-hosts.json` with its `.lock`, `cycle-slow-hosts.json`;
    - `update-reload.json`, `config.json`;
    - the managed lines of init.lua.

    Keys the reader doesn't know are kept on rewrite, as now.
  - **Locks:** the same lock files and the same `flock(2)` semantics (section 4.4).
  - **CLI:** the same subcommands, options, exit codes, text output and `--json` output, byte
    for byte where tests can check it.
  - **The Lua actions and the Claude/Codex plugins keep working unchanged.** They call
    `rex-crew` by name or path.
- **A port, not a rewrite.** Keep the same structure and names (`Project`, `World`, `slot`,
  `try_deliver`, `prompt_input`, ...), so reviewers can read the Python and Rust side by side.
- **Each phase ships on its own and can be undone** with an env switch.

### Non-goals

- New features, or changes in behaviour, wording or file layout during the port. Bugs found
  are fixed in Python first, then ported.
- Porting `rex/rex_crew.lua`: it stays Lua. Its only change is to stop passing a Python
  (section 6.4).
- Talking to the Rex server over its socket instead of the `rex` CLI. It stays a subprocess per
  call, as now; the change could come later (decision 9, section 9).
- Async I/O. The only concurrency today is threads fanning out to hosts (`all_host_rows`,
  `overview_rows`), and `std::thread` covers it.
- Byte parity of `--help` text and argparse's usage messages. Same options and exit code 2 on a
  usage error, yes; the same words, no (section 5.3). The wrapping is the same, though: argparse
  wraps to `$COLUMNS` or the terminal's width, and the native build prints fixed text, so the
  Python wraps for 80 columns everywhere (`FixedWidthHelp`), in any pane and with any `COLUMNS`.
- Prefix abbreviations of options (decision 2). Python accepts them today, so the Python side
  turns them off (`allow_abbrev=False`) in phase 0c, one release before any Rust command
  ships. Agents and skills already use full names.

## 3. Inventory of the current CLI

The global option is `-p/--project NAME|PATH`. These env vars are read:

- `REX_BLOCK`, `REX_SERVER`, `REX_BIN`, `REX_CONFIG` (`REX_SESSION` is not read, only removed
  from what the Lua passes on);
- `REX_CREW_HOME`, `REX_CREW_CONFIG_HOME`, `REX_CREW_HOSTS`, `REX_CREW_NO_RELAY`,
  `REX_CREW_PROJECT`, `REX_CREW_NAME`, `REX_CREW_SERVER_INSTANCE`, `REX_CREW_BIN_DIR`,
  `REX_CREW_STATUSLINE` (set for the user's base command);
- `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `HOMEBREW_PREFIX`,
  `COLUMNS`, `PATH`, `GIT_SSH`, `GIT_SSH_COMMAND` (the git update sets `ssh -o BatchMode=yes`
  when neither is set).

Options come from `build_parser()`. Effects come from a call-graph walk from each `cmd_*`,
checked by reading the code. The walk over-approximates: a column means the command *can* do
this.

Legend:

- **L** is the project lock (`NAME.lock`, exclusive `flock`). Taking it re-reads the state.
- **M** is the mail lock (`NAME.mail.lock`), taken alone (`mail`) or inside L; never L inside M.
- **R** is the relay lock (`NAME.relay.lock`, non-blocking).
- **rex** means `rex` subprocess calls. **scr** means screen reads (`block call ... screen`,
  `program_state`, `capture`). **type** means it types into panes (`send`, `send-key`,
  `block.event` paste).

| Command | Options | Files | L/M/R | rex | scr | type |
|---|---|---|---|---|---|---|
| `init` | `--in-repo --name --leader --crew NAME:AGENT... --root --force --effort --model` | `crew.json` (home or repo), `.rex-crew/.gitignore`, registry | – | – | – | – |
| `add` | `NAME --agent --role --cwd --arg... --effort --model` | `crew.json` | – | – | – | – |
| `set` | `{effort,model} VALUE --for NAME --agent` | `crew.json` | L | – | – | – |
| `recrew` | `--plan FILE\|- --dry-run --close --apply-pending --json` | `crew.json`, state, log, mailbox, outbox | L M R | yes | yes | yes: ctrl+c, the launch command, role notes; closes panes with `--close` |
| `move` | `--to-home --to-repo` | moves `crew.json` (and its `.gitignore`), registry; checks git tracking (`git ls-files`) | L | yes | – | – |
| `remove` | `NAME --close` | `crew.json`, state, log (orphans) | L | yes | – | closes the pane |
| `up` | `--force --fresh --lead --json` | state, log, the project status line file (+ `.git/info/exclude`); Claude settings go in argv (`--settings` JSON) | L R | `session.create`, `session.new_split` | – | launch commands |
| `open` | `NAME? --session --client --no-focus --fresh --host --timeout --json` | as `up`, plus mailbox | L M R | yes, plus `-S HOST do crew_open` | yes | yes |
| `status` | `--json` | state (`sync_sessions`, `remember_launched`), log (flushes pending), snapshot | L M R | yes | yes | **yes**: pending deliveries (not the mail notice: only the relay types that) |
| `send` | `TO MESSAGE... --from --force` | log or outbox, mailbox (to the leader) | L M R | yes | yes | yes: types and pastes when idle |
| `report` | `MESSAGE... --from` | mailbox, log, or outbox in a sandbox | L M R | yes | yes | – (the relay types the notice) |
| `peek` | `NAME -n/--lines --compact` | – | – | `capture --trim --unwrap` | yes | – |
| `restart` | `NAME --fresh` | state | L R | yes | – | ctrl+c ×3, then SIGTERM/SIGKILL to the pid, then the launch command |
| `down` | `NAMES...` | state | L | yes | – | closes panes |
| `close` | `PROJECT... --force --idle --all-hosts --dry-run --json --timeout` | state (`sync_sessions`, `closed_at`), `NAME.relay.stop` (waits on R) | L R | `session.close_window` (else `block close`), `-S HOST do crew_close` | yes | – (closes the tab; its own last) |
| `brief` | `NAME?` | reads | – | – | – | – |
| `whoami` | `--json` | reads | – | – | – | – |
| `overview` | `--json --all-hosts --budget` | reads states and snapshots, `overview-hosts.json` | – | `-S HOST do crew_overview` | `program_state` | – |
| `projects` | `--all-hosts --host --timeout --tabs --json` | registry | – | `-S HOST do ...`, tabs | – | – |
| `update` | `--check --restart-idle --all-projects --host --all-hosts --timeout --json --reload-later --reload-now --reload-report` | git checkout or brew keg, `update-reload.json`, relay logs, the Claude plugin record | L R | `actions --json`, `config reload`, `-S HOST do crew_update` | yes | `--restart-idle` restarts members |
| `cycle` | `DIRECTION? --block --session --no-hosts --no-focus --client --app --refresh --json` | `cycle-hosts.json` (+ lock), `cycle-slow-hosts.json` | – | views, focus, app switch | – | – |
| `mail` | `ACTION? ID? -n --json` | `mail.jsonl` (read), `mail.json` (read marks) | M | – | – | – |
| `log` | `-n --pending --json` | log (read) | – | – | – | – |
| `config` | `--path` | reads | – | – | – | – |
| `install-rex` | `--uninstall --no-reload --skip-without-rex` | init.lua managed lines | – | `config check/reload`, `keymap` | – | – |
| `relay` | `--once` | everything under `projects/NAME.*`, outboxes | L M R | yes | yes | yes |
| `statusline` | `NAME? --claude --base MODE --set-base MODE --machine --width --color --remove --claude-refresh --key --base-command` | registry, state, snapshot, Claude settings, `statusline/*`, `config.json` (`--set-base`), project statusline file (`--remove`) | – | only through `ensure_relay` | – | – |
| `version` | – | – | – | – | – | – |

### Background processes

They are all started detached (`start_new_session=True`) with `outliving_env()`, by
`[self_python(), stable_script(), ...]`:

- **The relay** (`ensure_relay`, from `status`, `send`, `up`, `statusline` when the snapshot is
  stale, ...). It holds R for life.
  - Each tick (every 3 s, `SNAPSHOT_EVERY`, or every loop pass while outbox files wait):
    - under L, with a fresh `World`:
      - old log entries for the leader are migrated to the mailbox;
      - outbox files are delivered or mailed;
      - pending log entries are flushed;
      - mail notices are typed into the leader under the guard;
      - `recrew_pending` is applied;
      - `sync_sessions` runs every 10 s;
    - outside L:
      - re-crew role notes are sent (`send_message` takes L itself);
      - the snapshot is written and the launch records it learned are saved
        (`remember_launched` takes L for that write).

    All pane typing happens under L. That matters for stopping a relay safely (section 6.3).
  - It exits when the project's panes are gone, or at once when `NAME.relay.stop` exists
    (`close` asks; checked at the top of every loop pass).
  - It logs to `NAME.relay.log`.
- **The status line base refresh** (`statusline --claude-refresh`). It runs the user's own
  status line command with `sh -c`, with a 60 s timeout. The output is cached for 120 s
  (`BASE_CACHE_TTL`) under a sha1 key. A non-blocking lock means one runs at a time per Claude
  session.
- **The cycle refresh** (`refresh_cycle_cache`) asks other hosts for their tabs after a keypress,
  with a 3 s budget.
- **The deferred reload** (`schedule_reload`). `update` run from a Rex action cannot reload Rex
  itself (a reload cancels the action), so it writes `update-reload.json` and starts a detached
  process that reloads 2 s later, pinned to the server instance.

### Subtle areas

These are where a port can go wrong quietly. Each gets golden tests before it is ported.

1. **Mailbox filing** (`mail_message`):
   - It runs under M, inside L. `mail` (read marks) takes M alone.
   - The mailbox is created with mode 0600.
   - `seq` is the last line's seq + 1.
   - It appends with `O_APPEND`, then `fsync`.
   - A newline is written first if the file doesn't end in one (a line cut short by a crash).
   - **Dedup:** before filing, it scans the last 1 MiB (`MAIL_SRC_SCAN`) for the same `src`, and
     also the same sender and text. The scan starts on a line boundary. This is what makes a
     retry after a crash safe.
   - Read marks are `upto` plus `extra` in `NAME.mail.json`.
   - Notices back off at 120/300/600 s.
2. **`prompt_input` and screen parsing:**
   - It decides whether the user is typing in the leader's input box. This gates every mail
     notice.
   - It works from VT text: the cursor is `ESC[r;cH` at the end (`VT_CURSOR_RE`), and the box
     is found between rules of `─`.
   - It recognizes dim (suggested) text, "↑ N more" rules and the shell-mode `!` line.
   - `program_state` and `is_shell_process` decide idle, done, busy or shell.
   - Claude Code's `program_status` records with an `id` are its background tasks (shells,
     subagents), not sessions as OpenCode's are: its root record wins, and `tasks` counts
     the running ones. A root "working" that reads "N shells still running" while tasks
     run is idle (the turn is over). `background_tasks` (the records, else the footer's
     "N shells" on the last screen line, `background_on_screen`) holds restarts "when
     idle" (re-crew, `--restart-idle`) as "background tasks".
   - Any drift here types into a user's half-written prompt.
3. **Relay self re-exec** (`CodeWatch`, `smoke_test`, `restart_relay`):
   - It watches `stable_script()`'s `(ino, size, mtime_ns)` and waits one more check for the
     file to settle.
   - Then it compiles the file, runs `version` within 5 s, closes R and execs itself with the
     same argv.
   - For a binary this becomes a binary swap (section 4.6).
4. **Remote hosts:**
   - `host_action` = `rex -S HOST --timeout Ts do ACTION --origin api --json [--args JSON]`, with
     the subprocess allowed T+2 s.
   - The budgets are 3 s per host for listing (`HOST_TIMEOUT`), 1.5 s shared for overview
     (`OVERVIEW_BUDGET`) and 3 s for cycle (`CYCLE_BUDGET`).
   - Slow hosts are remembered in `cycle-slow-hosts.json`.
   - The pinned-server check (`REX_CREW_SERVER_INSTANCE`) stops it from acting on the wrong Rex.
5. **Re-crew restarts:**
   - It only restarts members that are idle or done; otherwise the restart stays pending, and
     the relay applies it later.
   - A plain-shell switch stops the old agent once it is idle.
   - Settings an agent doesn't take are ignored.
   - Launch records are kept in the slot's `launched` (pid, effort, model).
6. **Update:**
   - A git install: `fetch`, then `--ff-only`.
   - A brew install: `brew update`, then `brew upgrade rex-crew`.
   - Each has its own limits (`UPDATE_LIMITS`, `UPDATE_ACTION_LIMITS`, plus one shared deadline
     in action mode).
   - It checks the Lua's staleness against `rex actions --json` (the `rexcrew-lua:` adler32
     fingerprint) and reloads now or later.
   - It syncs the Claude plugin record.
   - It waits for relays to log that they restarted.
   - `--host` runs it on another host through its Lua action.
7. **install-rex:**
   - It rewrites only the managed lines (`-- rex-crew: managed line`) and keeps the user's
     lines byte for byte.
   - It writes `python = lasting_python(...)`: Homebrew's `bin/python3` or `opt/python@3.X`.
   - It checks the result with `rex config check`, then reloads and verifies the keymap.
8. **Text width:**
   - Status line fitting counts East Asian Wide/Fullwidth as 2 columns
     (`unicodedata.east_asian_width`), and as 0 combining marks (Mn, Me), format characters
     (Cf, except the soft hyphen U+00AD) and Hangul medial vowels and final consonants
     (U+1160–11FF, U+D7B0–D7FF). U+FE0F after any 1-column character makes it 2 (⚠️); terminals
     draw 2 only for characters with an emoji presentation, so "a" + U+FE0F is an over-count,
     which only shortens the line. A cut never separates a character from the zero-width ones
     after it. (Phase 0c, `char_width`/`width_clusters`.)
   - The native side implements these rules by hand rather than taking the `unicode-width`
     crate's answers, which differ on ZWJ emoji sequences: Python counts each emoji of 👨‍👩‍👧
     (6 columns), the crate's 0.2 says 2 and terminals disagree. The pure fixtures
     `text_width.json` and `cut_to_width.json` pin the rules, ZWJ sequences included.
   - Python 3.9 (Unicode 13) and 3.15 (Unicode 16) already disagree on newer characters.
9. **Formats owned by others that rex-crew reads:**
   - Codex rollout files (`CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`), to find a member's
     session;
   - a hand-rolled TOML subset (Codex config);
   - Claude settings: project `.claude/settings{,.local}.json` and the user's
     (`CLAUDE_CONFIG_DIR`, else `~/.claude`), for effort, model and the base status line;
   - the OpenCode config;
   - Rex's JSON outputs (`session.list`, `list_blocks`, `process`, `program_state`, `actions`,
     `keymap`, `config check`).
10. **Contracts inside rex-crew:**
    - `update` parses the relay log's wording ("doesn't load", "restarting the relay"). Rust must
      write the same lines.
    - `rex-plugin.toml` and `rex/config.lua` pass `python=` to the Lua.
    - `install.sh` needs `python3` to parse JSON. After the switch it must use the binary
      instead, or plain `sh`.

## 4. Architecture

### 4.1 Layout

There is one crate, `rex-crew`, in `rust/` at first (moved to the top level at the switch). It is
built as a single binary and its modules mirror the Python sections:

```
rust/src/
  main.rs         subcommand dispatch (the front is the sh stub, 6.1)
  cli.rs          argparse-compatible parser driven by a table (4.2)
  paths.rs        config_home, state_home, registry, crews dir
  jsonfmt.rs      Python-compatible JSON writer (4.5)
  fsx.rs          atomic write, O_APPEND+fsync append, flock guards, outbox file names
  timefmt.rs      now_iso / parse_iso (second precision, UTC, "Z"), civil-from-days
  proc.rs         run with timeout (spawn, try_wait loop, kill), detached spawn (setsid)
  rex.rs          Rex wrapper (run, api, block_call, screen_vt, program_state, send, key, paste), World
  project.rs      Project, validate_config, registry, identity (block, env)
  presets.rs      AGENT_PRESETS, settings (effort/model), Claude/Codex settings readers
  vt.rs           vt_lines, is_rule, prompt_input, is_shell_process
  log.rs mail.rs outbox.rs deliver.rs     the message path
  relay.rs codewatch.rs                   the relay loop and the binary swap
  statusline.rs width.rs (+ width_table.rs, generated)
  hosts.rs overview.rs cycle.rs projects.rs
  lifecycle.rs    up/open/restart/down/close, launch, stop_agent, agent_argv
  recrew.rs  update.rs (git, brew, plugin, reload, lua fingerprint)  install_rex.rs
```

### 4.2 Crates

Keep them few and boring:

| Crate | Why |
|---|---|
| `serde_json` with `preserve_order` and `float_roundtrip` | JSON. Insertion order matters for byte parity, since Python dicts keep it (a repeated key keeps its first place and its last value in both). `float_roundtrip` parses floats correctly rounded, as Python does. Data stays `serde_json::Value` maps wherever files are read and rewritten, so unknown keys survive. Typed structs only for read-only views. |
| `libc` | `setsid` in `pre_exec`, `kill`, `getentropy` (for `token_hex`). Terminal checks use std's `IsTerminal`. |
| `sha1_smol` (or ~80 lines vendored) | Two sha1 keys: the status line cache key (so Python and Rust panes share one cache entry), and the `src` of log entries migrated to the mailbox (`"log:" + sha1(...)` for entries without an id), which the dedup compares. |

Left out:

- **clap.** Its errors differ from argparse, and agents and skills call these commands. A
  table-driven parser of ~250 lines reproduces what is used: positional `?` and `*`, the message
  remainder (`MESSAGE...`), `--opt=value`, repeated `--arg`, choices and `--`. It has no prefix
  abbreviations (decision 2).
- **chrono.**
- **nix**, since std's `File::lock` (Rust 1.89+) is `flock(2)` on macOS and Linux.
- **Any async runtime.**

The minimum Rust version is 1.89 (`File::lock`), set as `rust-version` in Cargo.toml.

Everything else is std. Python's `shlex.quote`, `urlsplit().hostname`, `unquote`, `ipaddress`
and `adler32` are each a few lines.

### 4.3 Calling rex

Each call is a subprocess, as now: `Rex::run(args, input, timeout=30s)`. The binary is resolved
the same way (`REX_BIN`, `find_rex`), and so is the pinned-server check. std's `Command` has no
timeout, so `proc.rs` spawns the child, polls `try_wait` and kills it at the deadline. Host
fan-out uses one thread per host plus a deadline, the same as now.

What rex prints is text through one function on each side, `rex_text()` and `proc::text`: UTF-8
whatever the locale says, U+FFFD for each part that isn't UTF-8 (a pane's screen, a label or
another host's answer may hold any bytes; this was a traceback), and `\r\n` or a lone `\r` as
`\n`, as Python's text mode read them. `tests/fixtures/pure/rex_text.json` pins it byte by
byte, and `tests/cli/test_rex_text.py` that the commands use it.

### 4.4 Locking and writes during side-by-side running

- **Locks:**
  - Python's `fcntl.flock` is BSD `flock(2)`, and `File::lock` / `try_lock` is the same call.
    Both implementations therefore exclude each other on the same lock files.
  - Never use `fcntl(F_SETLK)` record locks. They don't interact with `flock` on macOS.
  - Lock files are opened the way Python opens them (`"w"` for L, `"a"` for the others).
  - The order rule carries over: M alone or inside L, never L inside M.
  - A lock lives as long as its `File`. Guards own the `File` and unlock on drop; never let a
    temporary `File` go out of scope while the lock should still be held.
  - Never open the same lock file twice in one process. A `flock` lock belongs to the open file
    description, not the process, so an exclusive lock on a second open blocks against the
    first: a deadlock inside one thread.
  - A non-blocking `try_lock` that fails gives `WouldBlock`. That is where Python gets
    `OSError` (`BlockingIOError`), meaning "a relay or refresh already runs".
- **Atomic writes:**
  - JSON files (`write_json`): `indent=2`, `ensure_ascii=False`, a trailing `"\n"`, written to
    `PATH.tmp.PID`, then renamed. A failed write removes the temp file and names PATH itself.
  - The log: written whole the same way (`rewrite_log`), always under L.
  - Outbox files: written to `.NAME.tmp` in the box, then renamed to
    `%020d-ID.json` (microseconds since the epoch, then `token_hex(4)`).
- **The mailbox append:** exactly as described in section 3, subtle area 1 (O_APPEND, fsync,
  newline repair, 1 MiB `src` scan).
- **Files that can't be read or written:** a command that an OSError ends prints one line,
  `rex-crew: PATH: STRERROR` (exit 1), on both sides: Python's `main()` catches it, and the
  native side prints `fsx::strerror`. Two exceptions stay as they were: a closed stdout
  (BrokenPipeError in Python, SIGPIPE natively) and the relay, whose log keeps a traceback.

### 4.5 JSON, time and text parity

- **Four JSON shapes.** `jsonfmt.rs` is one `serde_json::ser::Formatter` with these modes:

  | Shape | Where | Separators | Non-ASCII |
  |---|---|---|---|
  | pretty | JSON files (`write_json`), `--json` prints | `indent=2` (serde's pretty form, `{}` and `[]` when empty) | kept (`ensure_ascii=False`) |
  | python-compact | jsonl lines: log, mailbox; outbox files | `", "` and `": "` | kept |
  | python-compact-ascii | `rex api` payloads, `do --args`, the dedup needle (`json.dumps(src)`), `print(json.dumps(result))`, sha1 inputs (with `sort_keys`) | `", "` and `": "` | `\uXXXX` |
  | tight-ascii | Claude `--settings` in argv, the OpenCode config | `","` and `":"` | `\uXXXX` |

  Every call site is listed in the port of its phase. The parity runner compares bytes.
- **Floats:**
  - `time.time()` values in snapshots and caches. Python's `repr` and ryu both print the shortest
    round-trip digits, and differ only in exponent form (`1e+16` vs `1e16`).
  - The status line key also hashes floats that Claude supplies (`rate_limits`). They must be
    formatted the way Python's `repr` does, including the exponent forms, or the key differs. A
    differing key only costs an extra refresh, but parity tests pin it.
- **Time:**
  - `%Y-%m-%dT%H:%M:%SZ` in UTC, with second precision.
  - Most durations and deadlines (23 sites) use `time.monotonic()`, which is `Instant` in Rust.
    `time.time()` (19 sites) is used for stored times and file ages.
- **Width:** `unicode_tables.rs` is generated by `rust/gen-unicode-tables` from bin/rex-crew's
  own `char_width()` (the zero-width and wide ranges) and `str.isprintable()` (for `repr`),
  under the pinned Python 3.12 (Unicode 15). Parity tests avoid characters whose width changed
  between Unicode 13 and 16.
- **Random ids:** `token_hex(n)` with n = 4 (message and outbox ids), 12 and 16, from
  `getentropy`.
- **Pinned by pure fixtures** (`tests/fixtures/pure`, read by `tests/test_fixtures.py` and by
  `cargo test`): `json_dumps` (the four shapes, floats, escapes, key order), `now_iso` and
  `parse_iso` (strptime's own reading of the format: one-digit fields, a space-padded day,
  lowercase `t`/`z`), `text_width` and `cut_to_width`, `posixpath` (normpath, dirname,
  basename), and `py_repr` (`%r` in messages: quotes, escapes, None/True, floats, lists, dicts).
- **A known difference:** "PATH is not valid JSON: DETAIL" gives Python's json wording as
  DETAIL ("Expecting value: line 1 column 1 (char 0)") and serde's on the native side. Tests
  compare up to the colon.
- **A `-p` that isn't UTF-8 is refused** by `resolve_project()` on both sides, before anything
  looks for it: "rex-crew: the project's name or path isn't valid UTF-8", exit 1 (the standing
  rule for option values that aren't UTF-8). Native paths are text, so such a path couldn't be
  followed as the Python followed it, and no crew rex-crew wrote has such a name or folder
  (`init` refuses one). Commands that never look for the project (`whoami`, `version`) and
  `statusline --claude` (which never fails) are as before.
- **One strict JSON reader** (the leader, 2026-12-14): every JSON rex-crew reads goes through
  `json_loads()` in bin/rex-crew and `jsonfmt::loads()` natively. Both refuse what rex-crew never
  writes and the two parsers read differently: `NaN`, `Infinity` and `-Infinity`, a float beyond
  f64 (`1e400`; `1e-400` is 0.0), an integer outside -2^63..2^64-1, a lone surrogate (`"\ud800"`,
  a key too), and nesting deeper than 127. The integer `-0` is 0 on both sides (serde alone reads
  -0.0). Bytes are read as UTF-8 only (Python's json guesses UTF-16 and UTF-32 too). A refused
  whole file is the usual one line, "PATH is not valid JSON: DETAIL"; a refused line in a line
  file (log, mailbox) is skipped, as a line that isn't JSON always was; a refused answer from rex
  or Claude is one that can't be read, at each call site as before. `tests/cli/test_strict_json.py`
  and `jsonfmt`'s `strict_reading` test pin it. The one change users could see: a hand-edited
  `crew.json` with `NaN` in it used to load.
- **Number text:** `float(str)` (a snapshot's "time") also takes non-ASCII digits in Python; the
  native side takes ASCII only. `int(str)` (`$COLUMNS`) is the same.
- **Odd snapshots read alike** (phase 1, part 4): a status snapshot whose parts have another
  shape than `write_snapshot()` writes reads them as absent on both sides: "members" keeps its
  objects with a string "name", a "state" that isn't a string is none, and "pending", "outbox"
  and "mail" that aren't whole numbers are 0. (The Python crashed on most of these before.)
- **A known difference: Rex's answers of another shape** (phase 3). Rex answers `process`,
  `program_status`, `session.list` and `session.list_blocks` with JSON objects holding lists of
  objects, and never anything else. Given another shape (a list where an object belongs, a
  record that is a number), the Python's `Rex` class is a traceback in many places; the native
  side reads such a part as no answer (no process, no records, no such pane). Left as it is:
  the Python isn't fixed for answers Rex doesn't give.
- **A known difference: the wording of a failed write** (phase 3). When the disk is full or a
  file can't be renamed, the Python's error comes from `os.write`, `os.fsync` or the file
  object and names no file ("rex-crew: No space left on device"); a failed rename names both
  ("... 'A' -> 'B'"). The native side always names the one file it was writing
  ("PATH: No space left on device"). Same exit status, same files left behind; only the line
  differs, and the native one says more.
- **A known difference: Codex rollouts under names that aren't UTF-8** (phase 3). With equal
  timestamps the Python orders rollout paths as text (bytes that aren't UTF-8 as lone
  surrogates) and the native side as bytes, so a tie between two such names can go the other
  way; a `CODEX_HOME` that isn't UTF-8 finds no rollouts natively; and one with `[`, `*` or
  `?` in it makes the Python's glob list the parent folder first (unreadable parent: nothing
  found), which the native side doesn't need. None of these is a name Codex or rex-crew
  writes.

### 4.6 The relay's binary swap

`CodeWatch` carries over, with the compile step dropped:

- **Watching:**
  - It watches two files through Homebrew's `opt/` link, which points into the new keg after
    `brew upgrade`: the stub (`stable_script()`, `opt/rex-crew/bin/rex-crew`) and the native
    binary (`opt/rex-crew/libexec/rex-crew-native`). After the switch the stub may be
    byte-identical across releases; the native binary is not.
  - A change needs a settled `(ino, size, mtime_ns)` across two checks 5 s apart.
- **Checking:** run `STUB version` within 5 s. It must exit 0 **and** print the version the
  native binary reports (a smoke test that also catches a binary for the wrong architecture).
- **Swapping:**
  1. Flush the relay log.
  2. Close R.
  3. `execv(stub, same argv)` with the same env, so the stub decides which side runs the new
     relay (and `REX_CREW_IMPL` still applies).
  4. The new process takes R. If another relay got there first, it serves and the new one
     exits, as now.
- **Rejecting:** a file that fails the check is remembered (`rejected`) and logged once. The
  running relay carries on.
- **macOS specifics:**
  - A running binary whose file is deleted keeps running: `brew cleanup` removing the old keg is
    harmless.
  - Overwriting a signed Mach-O **in place** gets running copies killed by code signing.
    Installs must always write a new file and rename it (brew does; `cargo install` and our
    own update path must too).
- **When it swaps:** only between ticks, when every message is either delivered and removed or
  still in the outbox.

## 5. Test strategy: black-box first

Before porting a line, turn the core of today's suite into **CLI tests that run either
implementation**. Today 137 test lines go through `cli()` or `main()`; the rest call internals.

### 5.1 Harness (`tests/cli/`, Python unittest, stdlib)

- **Which build runs:** `REX_CREW_TEST_BIN=/path/to/rex-crew` (the stub, a Python-only build or
  the native binary). The default is `bin/rex-crew`. It is named apart from the user-facing
  `REX_CREW_IMPL=python|native` switch.
- **Each test gets temp homes:** `REX_CREW_HOME`, `REX_CREW_CONFIG_HOME`, `HOME`,
  `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, with `REX_CREW_HOSTS=""` and all `REX_*` env removed.
- **A fake `rex`** (one Python script, set as `REX_BIN` and first on `PATH`). It is a stateful
  mini-Rex: a split creates a block, a close removes it, typed text lands on a block's screen,
  and a launch command changes its `process`.
  - **The surface it must answer** (every shape in `bin/rex-crew` today):
    - `api`: `session.list`, `session.list_blocks`, `session.view`, `session.create`,
      `session.new_split`, `session.new_window`, `session.focus_window`,
      `session.set_block_label`, `session.set_window_label`, `block.event` (paste);
    - `block call`: `process`, `format` (screen VT), `program_status`,
      `program_resume_records`;
    - `send`, `send-key`, `capture --trim --unwrap`, `block close`;
    - `actions --json`, `config check --json FILE`, `config reload --json`, `whoami --json`,
      `hosts`, `client ls`;
    - the `-S HOST` and `-C CLIENT` prefixes, `--timeout`, `-S HOST do ACTION --origin api
      --json [--args JSON]` with per-host delays, errors and "no action named", and
      `-C CLIENT do session.select` (the app switch).
  - **Other fakes:** `ps` (process command lines), `brew`, `git` (a real git in a temp repo),
    `xcode-select`, `claude plugin ...` (marketplace and install records), and the user's base
    status line command.
  - It is driven by a scenario JSON: initial sessions and blocks, each block's `process`, screen
    and `program_state`, and the host answers.
  - It records every call as JSON lines.
  - Tests assert on files written, stdout, exit code and **the recorded calls**: what was typed
    into which block, and what was never typed.
- **Determinism hooks**, added to Python first:
  - `REX_CREW_TEST_CLOCK`: a virtual clock for `time.time()`, `time.monotonic()` **and**
    `time.sleep()`. Deadlines, budgets, back-offs and the relay's waits advance it instead of
    waiting, so a 600 s notice back-off takes no real time;
  - `REX_CREW_TEST_SEED` (deterministic `token_hex`);
  - `REX_CREW_TEST_NO_DETACH` (run what would be detached in the foreground, or record it).
    The native build records the argv it would start too, with the build's own path in it
    (`EXE ARGS`, as Python records `python3 SCRIPT ARGS`): the harness cuts each argv after the
    element whose real path is the build under test, and fails when there is none;
  - `REX_CREW_TEST_SELF` (where the build takes itself to be installed: a checkout's
    `bin/rex-crew` or a Homebrew keg's, so update tests run against a throwaway clone or a
    fake keg, never the real install; with a keg, what `stable_script()` writes down or runs
    later names the fake keg too);
  - `REX_CREW_TEST_BREW_PREFIXES` (`:`-separated; empty for none) replaces `BREW_PREFIXES`
    (`/opt/homebrew`, `/usr/local`, Linuxbrew) and `$HOMEBREW_PREFIX`, which
    `brew_install_elsewhere()` reads, so update tests don't depend on what this machine has
    installed. The harness sets it empty for every test.
  - `REX_CREW_TEST_REX_CANDIDATES` (`:`-separated; empty for none) replaces the fixed places
    `find_rex()` looks in once `REX_BIN` and `PATH` found nothing (Rex.app, `/opt/homebrew/bin`,
    …), so "the rex command was not found" and `install-rex --skip-without-rex` can be tested
    on a machine that has Rex. Only the tests that take rex off `PATH` set it. Native only
    (`rust/src/rex.rs`): the Python is frozen, so its no-rex tests skip
    (`install-rex-test-rex-candidates`). The tests that set it also set a `REX_SERVER` of their
    own: `tests/guard.py` can't tell whether a start runs native or Python, so the hook is no
    rex of the test's own to it.
  - `REX_CREW_TEST_HIDE_COMMAND=NAME` made the native binary act as one built without NAME,
    to test the hand-back to the Python; both went in phase 8.

  They are read only when set.

### 5.2 What converts how

- **Directly to CLI tests** (already CLI-shaped, or about files): `SettingsCliTest`,
  `ProjectsCommandTest`, `CycleCommandTest` (with the fake rex), `HomeOutputTest`,
  `HomeInitTest`, `MoveTest`/`MoveGitTest`, the `recrew --plan --dry-run --json` tests,
  `InstallRexTest` and `InstallShTest` (init.lua in a temp home), `ValidateConfigTest` (through
  `config`), `MailboxTest` (through `report`, `mail` and `log`), and the `OverviewTest` and
  `StatuslineTextTest` outputs.
- **Need the fake rex** (scenario tests): `MailNoticeTest`, `ProcessOutboxTest`, `OutboxTest`,
  `RecrewTest` (restarts and pending), `OpenRemoteTest`, `AllHostRowsTest`, `HostActionTest`,
  `PinnedServerTest`, `UpdateStepsTest`, `UpdatePlanTest`, `UpdateSafetyTest`, `BrewTest`,
  `LuaStalenessTest`, `CodexLaunchTest`, `ArgvTest`, `LayoutTest`, `RelayCodeWatchTest` (with a
  fake new binary).
- **Pure functions become shared golden fixtures:**
  - The functions: `SlugifyTest`, `ShortTest`, `FillTest`, `ProgramStateTest`,
    `IsShellProcessTest`, `prompt_input` cases, `NormalizeLuaListsTest`, `CycleOrderTest`,
    `RowStateTest`, `FormatMessageTest`, `SessionFromCommandTest`.
  - Their input/output tables move to `tests/fixtures/*.json`, read by the Python tests and by
    `cargo test`.
  - The VT screens used by the mail guard tests become fixture files. They are the most
    valuable fixtures in the repo.
- **What the black-box fake leaves out:** about 190 tests in 35 classes. They get these homes:
  - **Rust unit tests, with fixtures shared with Python:** `ClaudeStatuslineTest` and
    `ClaudeLinesTest` (Claude JSON in, lines out), `EnvIdentityTest`, `ProgramStateTest`,
    `SessionFromCommandTest`, `FindCodexSessionTest` (rollout trees as fixture folders),
    `RexConfigCheckTest` (`config check` JSON fixtures), `CycleCacheTest`.
  - **CLI tests with temp homes and no rex:** `ProjectTest`, `HomeProjectTest`,
    `HomeResolutionTest`, `HomeSelectionTest`, `HomeInitTest`, `CrewsDirPathTest`, and the
    `Settings*` classes (through `set`, `add`, `config` and `status --json`).
  - **Fake-rex scenarios:** `AppSwitchTest` and `RexServerTest` (`client ls`, `-C`, pinned
    instance).
  - **Python-only until the switch,** then dropped: internal helpers with no behaviour of their
    own (`CliNameTest` exact spellings, the `self_python` order).
- **E2E against throwaway Rex servers:** the re-crew, picker/overview and relay-Python scripts
  used for 0.4.x. Today they live outside the repo. Bring them into `tests/e2e/` with the guard
  that every `REX_*` variable is unset and `rex whoami` is checked before any write. They take
  `REX_CREW_TEST_BIN` too. They run before each release, not in CI.

### 5.3 Parity runner (`tests/parity.py`)

1. Run the same scenario list against the Python script and the Rust binary, each in an
   identical copy of a temp home.
2. Normalize pids, temp paths and durations. Ids and time are deterministic through the hooks.
3. Diff stdout, stderr, exit code, the resulting file tree (JSON files compared as parsed values
   **and** as bytes), and the fake rex's call log.
4. Add mixed runs: Python writes and Rust reads, and the reverse, for every file kind. Lock
   contention runs: N processes of each kind filing mail at once must give gapless seqs, no
   duplicates and no torn lines.
5. A side is `BUILD` (run as a command) or `PYTHON:BUILD` (run as `PYTHON BUILD`). Until the
   native build exists, B defaults to `/usr/bin/python3:bin/rex-crew`; with a second Python
   (uv's or Homebrew's 3.12) it checks that two Pythons agree.
6. Usage errors (exit 2) compare by exit code, the `usage:` lines and the error's first five
   words only (`usage_error_key()` in `tests/cli/harness.py`; the goldens do the same):
   argparse words the rest differently in each Python (3.9 quotes the choices and calls an
   optional `nargs="*"` argument required, 3.12 doesn't), so the native build can match only
   one wording. Help output (`-h`, exit 0) is compared by its usage line and command list
   only, or not at all: Python 3.10 renamed "optional arguments:" to "options:".
   The Pythons also *read* some command lines differently, and the native side reads them as
   3.9 does (`rust/src/args.rs`, as `cli.rs` does for the front). The pure fixture
   `argparse.json` lists them (`cases_3_9`):
   - an optional positional after an option stays empty on 3.9, so `mail read --json 5` and
     `mail read -n 2 7` are "unrecognized arguments: 5"/"7" there (and natively), and work on
     3.12 and later. `mail` is the only command with two optional positionals. Decided
     (leader): leave it, and write the options last wherever a doc, a skill or a hint shows
     one (`mail read 5 --json`), which every Python and the native side read alike;
   - a second `--` is a word on 3.9 and dropped by later Pythons (`mail -- read --`);
   - letters after `-h` (`log -hx`) are a usage error on 3.9 and the help later.

   Two readings of 3.9's were bugs and are fixed in the Python (`GuardedParser`), so every
   Python and the native side agree: `-h=` was an IndexError traceback from argparse, now the
   usage error later Pythons give; and a `--` that is itself the value, an option's own
   (`--role=--`, `-n=--`) or a positional's one word (`set -- effort --`), became an empty
   list (written to crew.json as `"role": []`, or a TypeError), now the text `--`.
7. Before each command, its side's build is copied to one path both sides share
   (`build/bin/rex-crew` in the run's temp folder, with the build's `../rex` and
   `../libexec/rex-crew-native` copied along, since `package_root()` looks there). Every path a build prints is then the same bytes on both sides,
   also where output cuts it short (`log` ends long lines in "…" mid-path), which no
   rewriting after the fact can repair. The contention check runs both sides at once, so it
   keeps their own paths.
8. **The native side is tested through the real dispatch.** Until phase 8 a staged copy of
   the stub whose `REX_CREW_PORTED` named the commands under test ran them natively and the
   rest in Python (`run.py --native`, `parity.py --b-native`). Since phase 8 the stub runs
   every command natively, so the CLI suite runs `bin/rex-crew` as it ships. In 0.6.0
   parity's default sides were `IMPL=python:bin/rex-crew` (A, the frozen Python) and
   `bin/rex-crew` (B), with `known=KEY` steps and `@python_differs(KEY)` tests for the decided
   differences (`tests/cli/known_differences.py`). The release after removed the Python and
   all of that: parity became a release regression check, A an older release (`--a BUILD`, or
   `--a-ref REF`: the ref's tree exported to `.e2e/parity-builds/COMMIT` and built once with
   its own `rust/install-native`; by default the newest `v*` tag before HEAD) and B this
   checkout. What the Python answered stays pinned in the goldens, the pure fixtures (cargo
   tests; `tests/test_fixtures.py` checks each has one, and still checks `argparse.json`
   against real argparse with the Python's parser classes; its specs are the commands' own,
   `rex-crew-native --specs`, which `tests/gen_argparse.py` reads and `cmd::tests` checks it
   holds exactly, so a command added, dropped or given new options without the fixture fails,
   and `test_dispatch` checks the command list against it), and
   `tests/fixtures/frozen_python_argv.json` (its exit codes and usage errors for odd command
   lines, captured on 3.9 when it went). `tests/cli/native.py` `stage()` copies a build with
   its native binary and `rex/`, for tests that change one of them. Tests about the stub
   itself read `source_build()`, and `CliCase.build()` is the one place a test's build is
   chosen.
   - Each behaviour runs once per build, through the command path (phase 8 removed the
     `@both_paths` twins that also ran it through `python3 bin/rex-crew`, and
     `tests/test_rex_crew.py`, the in-process tests of the Python). `run.py --slow`
     (`REX_CREW_TEST_SLOW=1`) adds the exhaustive sweeps a plain run samples.
   - `tests/cli/test_native.py` (skipped without a native build) checks that the binary was
     built from this stub (`version`), keeps every subcommand the Python had, links
     only system libraries (libSystem, and the libiconv the libc crate adds), reads argv as
     bytes (non-UTF-8 arguments are shown as Python shows them, `\udcXX`), reads `-h`
     combinations as Python 3.9's argparse does (against the frozen Python's captured
     answers), and dies by SIGPIPE (141 in a shell,
     nothing printed) when its stdout's reader goes away: one output helper,
     `rust/src/out.rs`, never a panic. SIGPIPE stays ignored otherwise, so a child that
     exits without reading its stdin (a user's status line command) is an EPIPE to drop,
     as in Python (`rust/src/proc.rs`).

CI runs the CLI suite against both implementations and the parity runner on macOS (section 7).
`tests/run.py` runs the suite in parallel (one process per test class).

## 6. Phases

Each phase ends with:

- the CLI suite green against both implementations for the phase's commands;
- the parity runner clean;
- one release run on the Pro for a few days.

Effort is in crew-days (one dev member, with reviewer time counted in).

| # | Phase | Contents | Exit criteria | Effort |
|---|---|---|---|---|
| 0a | Code cache | `bin/rex-crew` gets the `sh` prelude and the content-keyed code cache (section 1). It stays the real file, so no path changes (`__file__`, `stable_script`, `cli_name`, `BREW_KEG_RE`, the git update's `bin/rex-crew` checks, the formula and the test loader all stay as they are) | Status line −30 ms; tests green; relays still see code changes (E2E) | 2–3 (patch done) |
| 0b | Harness | 5.1–5.3: the stateful fake rex and the other fakes, the virtual clock and the other hooks, fixtures exported, the 35 left-out classes placed, E2E in the repo | The converted suite is green on Python, run as a command and through `python3` | 10–15 |
| 0c | Transition-ready Python | The stub dispatch in the prelude (6.1) with an empty `PORTED` list; Python's `main()` honours the same list; `self_command()` everywhere Python starts itself; `allow_abbrev=False`; `install-rex` keeps `python =` (still needed for unported commands); the relay-stop helper (6.3) | A release whose behaviour is unchanged; a test binary placed as the native side takes `version` through all three entry paths (command, `python3 bin/rex-crew`, the Lua) | 3–4 |
| 1 | `statusline` + `overview` | Hot paths: identity, snapshot read, variants, fitting, width, Claude info and base cache (sha1 key parity, Python float repr), `--set-base`/`--remove`; overview rows, host fan-out, budgets, cache | Byte-identical status lines across the fixtures; ≤ 8 ms median on the Pro through the stub; overview parity with slow and dead hosts | 7–10 |
| 2 | Read-only and config commands | `version whoami config brief log peek projects mail`, then `init add set move remove` | Parity; `mail` read marks interoperate under M | 5–7 |
| 3 | `send` / `report` / `status` | Log, outbox, mailbox filing, dedup and the migration `src`, `try_deliver`, `prompt_input`, `flush_pending`, snapshot, `remember_launched` | All mail scenarios; lock contention mixed with Python; no typing when the input box has text (fixtures) | 7–9 |
| 4 | `relay` | Loop, ticks (inside and outside L), notices, outbox, pending re-crew, `sync_sessions`, exit when the panes are gone, the binary swap, the same relay-log wording | A Rust relay on the same files as Python CLIs and the reverse; the swap E2E (brew upgrade simulated); RSS < 5 MB | 8–10 |
| 5 | `up` / `open` / `restart` / `down` / `cycle` | Pane creation and layout, `agent_argv` (presets, `--settings`, effort, model), `stop_agent`, remote `open`, `cycle` with the app switch | Fake-rex scenarios plus E2E on a throwaway server, including a remote host | 8–10 |
| 6 | `update` / `install-rex` | git and brew paths, limits and deadlines, Lua staleness + reload now or later, plugin sync, relay restart wait, `--host`/`--all-hosts`; init.lua managed lines | Update E2E (git and brew fakes); init.lua byte-preservation fixtures; a real Pro update | 7–9 |
| 7 | `recrew` | Plan validation, diff (ignored settings), restarts and pending, `--close`, notes and wording | The re-crew E2E; the dry-run JSON matches | 5–7 |
| 8 | The switch | `PORTED` = everything; the Python stays in `libexec/` behind `REX_CREW_IMPL=python` for one release (decision 8), then goes; `install-rex` stops writing `python =`; tests run against Rust only; README and skills say nothing about Python | One release with no Python run on the Pro and this Mac | 3–5 |

Known Python crashes waiting for a phase. Each is fixed in Python (a one-line error and a test)
by the chunk that pins that command before it is ported:
(Since 2026-12-15 the Python is frozen: a crash or edge case found from then on is left in
the Python and listed in `tests/cli/known_differences.py`, with the native side pinned; only
harm to live crews today, or what the switch itself needs, is still fixed in Python.)

- **Phase 3, `send` / `report`** (fixed with the tests that pin them, `tests/cli/test_send.py`):
  a message with bytes that aren't UTF-8 (`send dev $'hi\xff'`, `report --from dev $'done\xff'`,
  or the same on stdin) was a traceback (UnicodeEncodeError "surrogates not allowed", from the
  surrogateescape argv), and `send` left a partial `….json.tmp` in the outbox; so was a `--from`
  with such bytes. Both are now refused in one line before anything is written ("the message
  isn't valid UTF-8", "--from isn't valid UTF-8"), as `set`, `add` and `init` refuse such
  values. Stdin is read as UTF-8 whatever the locale says, with `\r\n` and a lone `\r` as
  `\n`. A failed outbox write removes its temporary file. The native side matches.
  Found while porting them, and fixed on both sides with `NotAsRexCrewWritesThemTest`
  (`tests/cli/test_send.py`, `test_notice.py`): a closed stdin (now an empty message); a
  pending log entry whose "to" or "text" isn't text (left as it is); an old report to the
  leader whose "id" or "text" isn't text (filed like one with no id; such a text is empty);
  a notice record in the mail state that isn't an object (as if none was typed), or whose
  counts or time are of another type (read as 0); a preset's "submit_delay" that isn't a
  number of seconds, 0 or more (the default, 0.5: it was a traceback after the paste, with
  Enter never pressed); an "input_marker" that isn't text (no way to tell whether the user
  is typing); an agent's "updated_at" that matches the pattern but is no time (the 13th
  month); a pane id in the state that isn't text (no pane).
- **Phase 1, `statusline --claude`**: three Python crashes, left in the frozen Python and listed
  as known differences (`tests/cli/known_differences.py`; the native side is pinned by
  `tests/cli/test_statusline.py`): the user's own status line command printing bytes that
  aren't UTF-8 kills the background refresh, so its cache is never written and every status
  line starts another (native: U+FFFD, `\r\n` and a lone `\r` as `\n`); stdin that isn't
  UTF-8 is read as surrogates that the `.in` write refuses, so no refresh starts (native: no
  input, and the refresh starts); a `transcript_path` that isn't a str is a file descriptor
  or a TypeError that drops the user's lines (native: none).
- **Phase 7, `recrew`** (pinned by `tests/cli/test_recrew.py` and the golden
  `tests/fixtures/cli/recrew.json`; the Python is frozen, so these are known differences in
  `tests/cli/known_differences.py` that native `recrew` must meet): a `--plan FILE` that isn't
  UTF-8 is "the plan isn't valid UTF-8" (Python: a UnicodeDecodeError traceback; the same
  bytes on stdin got as far as the name check); a member name that isn't a string is
  'plan: each member is a JSON object with a "name" (a string)' (Python: a TypeError
  traceback); a role that isn't a string is refused (Python writes it to crew.json as it
  came); the note "X runs at effort max, the costliest" isn't given for a member whose agent
  takes no effort; changed args read as shell words (`args - -> --model haiku`; Python shows
  `['--model', 'haiku']`), and args in crew.json that aren't strings as JSON.
  Native `recrew` (`rust/src/cmd/recrew.rs`, the plan, diff and apply in `rust/src/recrew.rs`)
  meets these, and parity `recrew_plans` matches it with the Python up to its known step. A
  plan's JSON refusals keep the Python's words where the golden pins them ("a lone
  surrogate", "NaN is not a number rex-crew reads"); every other JSON error is serde's, as
  in every native command. `--apply-pending` prints each restart's fresh flag and command
  and the members still waiting, as the Python does. With `recrew` native every real
  command is in the native build (the hand-back to the Python went in phase 8). Not met by a test, where the native build decides: a
  member made a plain shell pane while it has no pane reads "no pane" in the plan's text
  (the Python's branch for it is never reached, since its ready states include "missing",
  so it says "its agent stops now"); an empty `--plan` is no plan, as in the Python.
- **Phase 6, `install-rex`** (pinned by `tests/cli/test_install_rex.py`; the Python is frozen,
  so these are known differences in `tests/cli/known_differences.py` that native `install-rex`
  must meet): an init.lua that isn't UTF-8 is "INIT isn't valid UTF-8; nothing was changed",
  with `--uninstall` too (Python: a UnicodeDecodeError traceback, read with the locale's
  encoding); the user's own lines stay byte for byte, `\r\n` and a lone `\r` included, also
  when removed or put back (Python reads in text mode and writes `\n`). Native writes init.lua
  by a temporary file renamed over its real path, keeping its mode: the file is replaced, not
  rewritten in place, so a hard link to it no longer follows, and its owner and extended
  attributes are the new file's (a symbolic link is followed, as before).
- **Phase 3, `status`: where the native build decides** (the Python is frozen since
  2026-12-15; `tests/cli/test_status_rows.py` pins the native behaviour, and each case below
  is an entry in `tests/cli/known_differences.py`). The Python gives a traceback, the native
  build an answer, over files changed by hand: a "recrew_pending" in the state that isn't an
  object, or an entry of it that isn't one (left out); a "session" that is a list or an
  object while a Codex member's session is looked up (a session that isn't text is
  nobody's); a "started_at" that isn't text (no time); a pending log entry without "to"
  (counted for nobody); a preset's "effort_flags" / "model_flags" that isn't a list of
  strings (the strings of a list, else none); the leader's "cwd" that isn't text (none); and
  a Codex rollout whose first line isn't what Codex writes (not an object, a "payload" that
  isn't one, an id that isn't a string, a "cwd" that isn't a path or holds a NUL: not this
  pane's session; a "timestamp" that isn't a string reads as none). Where the Python answers
  differently: rollouts with equal timestamps go by path natively (by the order of a Python
  set there, which changes from run to run); a `CODEX_HOME` with `[` or `*` in its name
  finds its rollouts natively (the Python's glob finds none); the first line of a rollout is
  the bytes up to the first `\n`, read as UTF-8 (the Python reads text, so bytes that aren't
  UTF-8 anywhere in the first 8 KiB hide the file and a lone `\r` ends the line); a command
  line from `ps` that isn't UTF-8 has U+FFFD for those bytes natively (no command line, so
  no launch record, in the Python); and the counts in Claude Code's "N shells still running"
  and footer, and in "\u2191 N more" above a scrolled input box, are ASCII digits natively
  (any Unicode digit in the Python).
- **Phase 1, `overview`**: a crew whose mailbox can't be read (say, a folder in its place) is
  an `OSError` traceback in the frozen Python that leaves out every crew; natively it is no
  mail (a known difference, `overview-mailbox-unreadable`). The native wait for other hosts
  follows Python's `join(timeout)` loop: each host thread in turn, for what is left of the
  budget then, in real time. Under the test clock `mono()` doesn't move, so a wait measured on
  it alone ran on until the slowest host gave up.
- **Phase 5, `down`** (`tests/cli/test_down.py` pins it: which panes close and in what order,
  names that are nobody's, a pane that is gone, one that won't close, what the state keeps).
  No crash was found in it; the fake rex learned to fail a `block close` (`"fails":
  ["close"]`).
- **Phase 5, `restart`** (`tests/cli/test_restart.py` pins the whole command line typed for
  each kind of agent and a preset of the user's own, and what the state and the log record;
  `rust/src/start.rs` is the start layer `up`, `open` and `recrew` will share). Where the
  native build decides: a preset argument with more than a name in braces (`{name!r}`,
  `{name:>8}`, `{name[0]}`, `{name.x}`) stays as written, where the Python formats the first
  three as `str.format` does and crashes on the last (known difference
  `restart-preset-format-spec`); and `stop_agent` signals the pane's foreground program only
  when its pid is above 1, where the Python passes whatever Rex answered to `os.kill` (-1:
  every process of the user). Crew files changed by hand that no test meets, where the
  native build decides: a member's `"args"` given as a string (the Python types each letter)
  or holding non-strings (a TypeError); a preset's `"start"`, `"resume"` or `"resume_last"`
  given as a string (letters) or holding non-strings (an AttributeError); a preset
  `"prompt"` of null or false (a TypeError); `"model_args"` or `"effort_args"` given as a
  string (letters); a slot `"session"` that is true but not text (the Python resumes with
  it; natively it is no session, as for `status-session-not-text`); a `"rename"` or
  `"session_prefix"` that isn't text (the Python crashes); and a member's `"effort"` or
  `"model"` that isn't text (the Python uses it as the member's own setting; natively the
  crew default applies).
- **Phase 5, `up`** (`tests/cli/test_up.py` pins the layout Rex is asked for, each pane's
  environment, leading from a second tab, panes started and labelled again, the crew status
  line in `.claude/settings.local.json`, `--json` and `--lead`; `rust/src/layout.rs` holds
  what `open` will share). Where the native build decides, each a known difference: a
  `"layout"` in crew.json that is true but no object (default leader ratio), a preset `"env"`
  value that isn't a string (left out of the pane's environment), and a `"statusLine"` that is
  true but no object (the user's own, kept); the Python gives an AttributeError over each.
  Not met by a test: Rex answering a new tab without panes is a one-line error natively (an
  IndexError in the Python), and a project folder that is gone when `--lead` starts the
  leader is "rex-crew: PATH: STRERROR" (a traceback in the Python). The relay `up` starts
  runs under the Python design 6.1 picks, where the Python passes on its own interpreter.
- **Phase 5, `open`** (`tests/cli/test_open.py` pins a tab opened from nothing in Rex's
  sessions, repaired, focused and shown by an app; and `--host`: what the host is asked, how
  this Rex app is switched to the tab there, each reason it says it couldn't, hosts that fail,
  and `--timeout`; `rust/src/apps.rs` holds the app switching the cycle keys will share). No
  crash was met on what Rex or a host answers in their own shapes. Not met by a test, where
  the native build decides: a project name or `--session`/`--client`/`--host` that isn't
  UTF-8 is a one-line error; a `client ls` answer that is JSON but no object lists no apps;
  an `open` result from a host whose "added", "moved" or "started" is neither a list, an
  object nor a string reads as none, and a "started" entry without "name" or "command" shows
  them empty (the Python gives a traceback over each); a cycle-slow-hosts.json that holds no
  object is left as no hosts.
- **`projects`** (`tests/cli/test_projects.py`, now on both paths for other hosts too, pins
  this machine's crews, `--tabs`, and each host's rows: skipped, slow, older, this machine
  under another name, one that can't say who it is, and rows of another shape;
  `local_project_rows` and `all_host_rows` are what the cycle keys build on). A `--host` that
  isn't UTF-8 is a one-line error, as `open`'s is (`projects-host-not-utf8`). Not met by a
  test, where the native build decides: this machine's projects with an "updated_at" that is
  a number or another non-text value sort as never updated (the Python gives a traceback
  comparing it with text).
- **`cycle`** (`tests/cli/test_cycle.py` pins the tab order, the move from a pane or a session,
  showing the target here and on another host, and `--app`'s skipped hosts, notices, the only
  tab staying and the slow hosts it remembers; `CycleTest` and `CycleCacheTest` in
  `test_background.py`, now on both paths, the cache and its refresh; the pure fixture
  `cycle.json` is replayed by `cargo test`). Not met by a test, where the native build decides:
  in the cache or a host's rows, a tab that isn't an object counts as none, a row that isn't
  an object, a host that isn't text and rows under it that aren't a list are left out, and a
  tab without "session_id" or "window_id" gives null there; in cycle-slow-hosts.json, an entry
  that isn't an object or an "at" that isn't a number counts as never slow, and a "why" that
  isn't text is shown as Python's str() would (the Python gives a traceback over each).
- **Phase 4, `relay`** (`tests/cli/test_relay.py` pins it on both builds: the outbox,
  oldest first, what it turns down and why, a member that can't take messages keeping them in
  order, reports filed once, members a re-crew removed; the tick: the snapshot, older reports
  moved to the mailbox first; the loop: the stop file, a second relay, the panes gone after
  six checks, a failing tick; the re-crew work left for later; and the code watch on a
  private copy of the build: a new version restarts the relay in place, one that doesn't run
  `version` is logged once and kept out. Parity: `relay_over_the_outbox`, `relay_over_outbox_files_of_another_shape`). The native relay
  also watches `libexec/rex-crew-native` beside its stub, which `install-native` replaces
  alone, and runs the new binary's `version` before it restarts on it. While the binary is
  missing (`update` removes it before it builds the new one) it keeps running and waits for
  the new one, unless the stub changed too: restarting then would hand the relay to the Python
  until the next stub change. Its log lines are the
  Python's word for word (`update` and `relay_stuck()` read them). Where the native build
  decides: an outbox file whose JSON isn't an object, or whose "text" isn't a string, is
  rejected and removed (`relay-outbox-shape`), and a "recrew_pending" of another shape is
  dropped as the state is read (`relay-recrew-pending-shape`): the Python relay dies on each
  every tick and then delivers nothing. A file that can't be written during a tick (the log,
  the mailbox, an outbox file it removes) is that tick's "error: ..." natively; in the Python
  it is a traceback that ends the relay (the next command starts another). The log only
  grows, and each tick reads it (older reports, pending messages, the snapshot's pending
  counts): it is read a line at a time and only the pending entries are kept
  (`msglog::scan_log`, `pending_log`), and a delivery rewrites it a line at a time with those
  entries in their places (`rewrite_log_changes`, the same bytes as rewriting it whole). Read
  whole, the live crew's relay held 10.4 MB, and a throwaway one 9.1 MB at 1,000 entries
  (1.3 MB of log) and 19.6 MB at 4,000 (5.4 MB). Measured on a throwaway Rex server, 25 s
  of ticks each: 3.6 MB resident with no log, 3.7 MB at 1,000 entries and 3.8 MB at 4,000
  (footprint 2.0-2.2 MB; the Python relay: 43-50 MB).
- **`close`** (ported with phase 7; `tests/cli/test_close.py` and `test_close_paths.py` pin it
  on both builds: every reason a project isn't quiet (busy, no session id yet, background
  tasks, messages waiting, the outbox, unread mail, re-crew work, also for names no longer in
  the crew), `--dry-run`, `--force`, `--json`, the tab holding this pane closed last, `--idle`
  over several and its named crews, `--all-hosts` and the answers that aren't a result, an
  older Rex without `session.close_window` closing pane by pane, and a tab that won't close.
  Parity: `close_projects`). The relay is asked to stop through `NAME.relay.stop` outside the
  project lock, as in the Python, and the second quiet check runs under it. The fake Rex's
  world takes `"unsupported"`: API methods that fail as an older Rex's do.
- **Phase 6, `update`** (pinned by `tests/cli/test_update_git.py`, `test_update_hosts.py`,
  `test_update_brew.py`, `test_update.py`, `test_update_native.py` and `test_relay_stop.py`;
  parity's `update_a_checkout_and_other_hosts` and `update_a_homebrew_install`): the native
  side runs a git checkout and a Homebrew install whole (the refusals, "up to date",
  `--check`, the merge or the upgrade, the reload now or from an action later, whether Rex
  runs the rex_crew.lua on disk, the native rebuild, the plugin record, the relays' restart
  and the stuck relays, `--json`, `--reload-now` and `--reload-report`), other hosts
  (`--host`, `--all-hosts`: their `crew_update` action, then its reload's report; a host named
  twice runs twice, as in the Python) and `--restart-idle` (`--all-projects`). A host's answer
  whose `reload` is neither an object nor empty is no reload scheduled (Python: a traceback);
  any error restarting one member is that member's reason, and any error of the restarts (a
  `-p` that isn't UTF-8 among them) is the update's note, where the Python lets all but its
  own errors through as a traceback. What git, brew and claude print is read as UTF-8 with
  U+FFFD (Python: a traceback, known difference `update-git-not-utf8`). Rex answers of another
  shape than Rex gives are read as none where the Python would crash: crew_open's `keywords`
  or `source` that isn't a string; a `diagnostics` that isn't a list is one problem (Python
  joins a string's characters). A `brew outdated` answer whose `formulae` isn't a list, or
  holds something that isn't an object, is refused ("`brew outdated rex-crew`'s answer isn't
  understood", known difference `update-brew-answer`; Python: a traceback), so a format change
  can't hide an upgrade; an `installed_versions` that is a string is that version (Python
  takes its last character); a plugin entry's `readFromFolder` that is neither a string nor
  empty is "couldn't read `claude plugin list --json`".
- **Other programs' output that isn't UTF-8** gives a traceback (UnicodeDecodeError from
  `subprocess.run(text=True)`, which also decodes with the locale's encoding). rex's own output
  is fixed (4.3). Left for the chunk that pins each command, to fix the same way (UTF-8,
  U+FFFD):
  - the project status line's setup, which reads `git rev-parse --git-path`
    (`exclude_from_git`; a path may hold any bytes);
  - phases 3 and 5, every command that reads a pane's process: `ps -o command=`;
  - phase 6, the relay's `version` check of a new build (`update`'s git, brew and claude
    output is native now: above).
  `move` asks git too (`ls-files`, `check-ignore`), and reads only its exit status: what git
  prints is never decoded there (`git_says`), and the native side does the same.

The total is roughly **65–85 crew-days**. Phases 0a–1 (≈ 20–30 days) remove the status line
cost.

### 6.1 The front: a permanent `sh`/Python stub

`bin/rex-crew` never becomes the Mach-O itself. It stays the 0a polyglot, and grows a dispatch:

- **Run as a command:**
  - The `sh` prelude resolves `$0` through symlinks (`/opt/homebrew/bin/rex-crew` →
    `../Cellar/rex-crew/X/bin/rex-crew`, `~/.local/bin/rex-crew` → a checkout), one `readlink`
    per link.
  - It finds the subcommand by skipping `-p/--project VALUE` and other options.
  - If the subcommand is in `PORTED`, `REX_CREW_IMPL` isn't `python` and the native binary is
    executable, it execs `NATIVE "$@"`.
  - Otherwise it runs the Python loader, as in 0a, with `${REX_CREW_PYTHON:-python3}`.
  - The Python always runs in its UTF-8 mode (`-X utf8`; the leader, 2026-12-14), as the
    native build reads and writes UTF-8 whatever the locale. The loader line passes it; so do
    `self_command()`'s `python3 -X utf8 FILE` fallback (both sides) and the Rex module's
    command when it names a Python. A direct `python3 bin/rex-crew` without it re-executes
    itself with it (`utf8_mode_argv()`). Before, under `LC_ALL=ko_KR.eucKR` or
    `en_US.ISO8859-1`, a Korean report was filed and then a `UnicodeEncodeError` while
    logging it, and `mail` and `log` couldn't print it. UTF-8 mode also gives stdin and stdout
    `surrogateescape`: a word that isn't UTF-8 is written back as its bytes, as natively.
  - The native binary is `../libexec/rex-crew-native` from the resolved stub, in the keg and in
    a checkout alike. In a checkout, `install.sh` and `update` build with `cargo build --release
    --locked`, run the built binary's `version` and check that it matches the stub's `VERSION`,
    then copy it to `libexec/rex-crew-native.tmp.PID` (its own, so two builds ending together
    can't interleave their copies) and rename it into place. A relay never runs
    cargo's `target/` file, which cargo rewrites in place. `update` does it (`rust/install-native`,
    in its own process group, all of it ended on a timeout) in a checkout that has a native
    build, when it is stale: the update touched `rust/`, it is older than `bin/rex-crew`,
    `rust/build.rs`, `rust/Cargo.toml`, `Cargo.lock` or a `rust/src` file (the tests'
    `stale()` rule), or it reports another version (the leader, 2026-12-15; in the frozen
    Python too, as the switch needs it). The native `update` never removes a working binary
    (the leader, 2026-12-15, for 0.5.0): only `rust/install-native`'s rename replaces it. A
    build that fails keeps the old one in use and `update` exits 1, the error in its summary;
    the next update, finding it still stale, tries again. The update that pulls the next
    release runs the old release's code, and from 0.6.0 the stub has no Python to fall back on
    for a missing binary, so a removed binary would leave every command failing. An old binary
    runs a newer stub's commands (nothing refuses another version; `test_dispatch` pins it). A
    Rex action (`--reload-later`) builds detached while the old binary stays in use, its output
    in `native-build.log` in the state folder. From 0.6.0 a checkout whose binary is missing
    gets it built (when it has `rust/install-native`: every release since the port does), as no
    command runs without it; the `libexec/rex-crew-native.wanted` marker that older updates left
    where they removed a stale binary is no longer needed, and the build removes it when it
    installs. `libexec/rex-crew-native` goes in the
    repository's `.gitignore`, so a built binary never shows up as a change in a checkout.
  - Measured with `/usr/bin/true` as the native side:
    - a direct exec: 2.0 ms;
    - the stub on its real path, with `-p X statusline --claude` scanned: 6.7 ms;
    - the stub through a Homebrew-style symlink: 7.8 ms (≈ 5.8 ms of overhead, against ≈ 82 ms
      today).
  - The status line can skip even that: in phase 1 the Claude `statusLine` setting can name
    `PREFIX/opt/rex-crew/libexec/rex-crew-native statusline --claude` directly (the `opt` path
    survives upgrades). Panes pick it up when their agent restarts. The `opt` path is
    Homebrew's; a checkout names its own `libexec/rex-crew-native` (an absolute path in the
    checkout), which `install.sh` and `update` replace by rename, so the path stays valid.
- **One `PORTED` list** (until phase 8): it lived in the prelude's `case` line. Python's `main()` reads it from
  its own file (the source is in memory anyway), and a test checks that the native binary's
  compiled-in list is the same.
- **A failed exec:**
  - On the Python path, `os.execv` failing (`OSError`: missing, wrong architecture, not
    executable) fell back to running the command in Python until phase 8; since then it is
    the stub's one-line error (below).
  - On the `sh` path, `exec` replaces the shell, so the stub execs only when `-x` holds. Each
    install checks the binary with `version` first (above, and the bottle's `test do`). A
    binary that still can't run exits non-zero with the shell's message (126 when it is
    missing; macOS's `/bin/sh` exits 1 on a malformed Mach-O), and `REX_CREW_IMPL=python`
    gets past it.
  - The two paths differ on a file with no `#!` and no valid header: `sh` runs it as a shell
    script (ENOEXEC), Python falls back. So `libexec/rex-crew-native` is only ever installed
    by writing `rex-crew-native.tmp.PID` and renaming it into place (never written in place), and
    the `version` check after the install catches a wrong file.
- **`VERSION` stays in `bin/rex-crew` forever.** `bin/release` checks it, the git update reads
  it, and the native build must match it.
  - `rust/build.rs` compiles in the stub's `VERSION` (Cargo's own version stays 0.0.0), so a
    release bumps one place and the two can't drift. The frozen Python's own `VERSION` is the
    same (a test checks).
  - Until phase 8 it compiled in `REX_CREW_PORTED` too (`rex-crew-native --ported`), and a
    command the binary lacked went back to the Python (`REX_CREW_NATIVE_LACKS`); under
    `REX_CREW_IMPL=native` it was refused whole. Phase 8 removed all three: every command is
    native, and the front parser takes only the commands the binary has.
  - The first `PORTED` list (2026-12-15) is every command on main that was parity-green:
    `version whoami log config statusline mail brief peek set add remove init move send
    report`; `status` and `overview` join as they land, and `install-rex` joined once its
    parity scenario (`install_rex_round_trip`) was on main, as `update` did with its two
    (`update_a_checkout_and_other_hosts`, `update_a_homebrew_install`). The tests refuse to run a checkout
    without a `libexec/rex-crew-native` newer than every file it is built from (`tests/cli/native.py` `stale()`): they would quietly test the Python, or old
    code.
- **Run as `python3 bin/rex-crew`** (old Lua with `python =`, old relays, 0.4.x's
  `[self_python(), stable_script(), "update", "--reload-now"]`): `main()` checks the same
  `PORTED` list and `os.execv`s the native binary, else runs the Python as today.
- **The Python fallback in `libexec/`** (phase 8, one release) is run by the stub with
  `__file__` set to the stub's path, as the 0a loader does. `stable_script()`, `cli_name()` and
  the keg checks therefore keep naming `bin/rex-crew`, never the `libexec` file.
- **Phase 8 (0.6.0):** `bin/rex-crew` is a stub of about 60 lines, an `sh` part and a Python
  part (for `python3 bin/rex-crew`) that both exec `../libexec/rex-crew-native` for every
  command. The Python part costs one Python start, only on the legacy paths, until Rex
  reloads the new Lua and the relays restart. With no binary there (or one `sh` can't run),
  it prints one line naming the fix and exits 127: "rex-crew: no native build at PATH; build
  it with rust/install-native (a checkout) or brew reinstall rex-crew (Homebrew);
  REX_CREW_IMPL=python runs the Python meanwhile". `REX_CREW_IMPL=python` runs the frozen
  Python, `../libexec/rex-crew.py`, compiled with the stub's path as `__file__` and in UTF-8
  mode from either part. The frozen Python's own `update` in a checkout still removes a stale
  binary whose build failed and rebuilds a missing one only with the `.wanted` marker; in
  0.6.0 that leaves the stub with nothing to run until `rust/install-native`. Only an explicit
  `REX_CREW_IMPL=python rex-crew update` reaches it (the Python is frozen; the native
  `update` keeps a working binary).
- **The release after 0.6.0:** the stub alone. `libexec/rex-crew.py`, `REX_CREW_IMPL` and
  `REX_CREW_PYTHON` are gone (a shell that still sets them changes nothing), and the no-binary
  line ends at "(Homebrew)". The native side starts nothing in Python: a stub that isn't
  executable is run by `/bin/sh`, whose part execs the native build all the same.
- **Escape hatch (0.6.0 only):** `REX_CREW_IMPL=python` runs the frozen Python, for one command or a whole
  pane, for one release (any other value runs the native build; `native` forced it before
  phase 8). A Claude `statusLine` that names the native binary directly (above) bypasses the stub,
  so neither `REX_CREW_IMPL` nor `PORTED` applies to it; to get the Python status line back,
  its `statusLine` has to name `bin/rex-crew` again, which applies when the agent restarts.
- **Relaunches:** everything that starts rex-crew in the background, from either side (relays,
  refreshes, the deferred reload, the smoke test), runs `bin/rex-crew` (the stub), so dispatch
  stays in one place. Until the release after 0.6.0, the native side passed the Python it would use (the same order as
  `self_python()`: Homebrew's `bin/python3` or `opt/python@3.X`, `/usr/bin/python3` only with
  developer tools, `PATH`) as `REX_CREW_PYTHON`. An unported command started from a minimal
  `PATH` (Rex's action environment) then still gets a working Python. It tells whether
  `/usr/bin/python3` has developer tools behind it from the files `xcode-select -p` reads
  (`$DEVELOPER_DIR`, `/var/db/xcode_select_link`, Xcode's and the Command Line Tools' folders)
  and that folder's `usr/bin/python3`, without starting `xcode-select`, so a relay start runs no
  more programs than the Python's does (`selfstart.rs`).
- **No mid-way splits:** a command runs entirely on one side.
- **No `python.json` cache:** the stub runs `REX_CREW_PYTHON` or `python3` from `PATH`, as the
  0.4 shebang did, so there is no stored path to go stale. Python's own fallbacks
  (`self_python`) stay as they are for the paths that need them.

This keeps `stable_script()`, `cli_name()`, `BREW_KEG_RE`, CodeWatch, the formula's `bin/`
layout and every recorded path unchanged through the whole transition.

### 6.2 Homebrew: both, then only Rust

- **Phases 0c–7:**
  - The formula installs `bin/rex-crew` (the stub with the Python), and
    `libexec/rex-crew-native`, built from the tag's source at install for now and from a bottle
    later (section 7).
  - No Python dependency is declared, since macOS's or Homebrew's Python runs the Python part as
    today.
- **Phase 8, one release (decision 8):** `bin/rex-crew` is the stub (section 6.1); the Python
  body is `libexec/rex-crew.py`, reachable through `REX_CREW_IMPL=python`. The keg installs
  both under `libexec`.
- **The release after:** `bin/rex-crew` is only the stub, and the keg's `libexec` only the
  native build. `pkgshare` (Lua, skills, plugins) is unchanged throughout.

### 6.3 Old versions meeting new files

The stub removes the hard cases. `bin/rex-crew` is always runnable by Python and always passes
`compile()`, so these keep working:

- **A 0.4.x relay's CodeWatch and smoke test.** They pass: `version` goes through the stub. The
  relay re-execs `python3 bin/rex-crew relay`, and the stub hands it to the native relay once
  that is ported.
- **The old Lua's unconditional `python3 <cli>`** (rex_crew.lua:178). It still works, with no
  reload needed.
- **0.4.x's action-mode `update --reload-now` spawn.** It still works.
- **Users who jump versions** (0.4.x → any later release). Nothing depends on passing through a
  stepping stone.

Two rules remain:

- **Stopping a relay** (needed only if a relay is stuck on old code for another reason):
  1. Take L. All relay pane typing happens under L, so holding it means the relay is between
     deliveries.
  2. Send SIGTERM to the relay's pid (from `ps`, matched on `-p CREW relay`).
  3. Wait for it to exit and release R.
  4. Release L, then `ensure_relay`.

  The new `update` does this on **every** run, including "up to date", for any relay whose log
  has "doesn't load" after its last restart marker ("started for" / "restarting the relay"),
  the same reading `update` uses today. `ensure_relay` does it when it finds such a relay holding R. An
  outbox being empty is not used as a signal.
  Phase 0c (`stop_stuck_relay`, `restart_stuck_relays`):
  - The relay's pid is the last "relay PID: started for" in its log (a restart keeps the pid),
    and it is signalled only when `ps` shows that pid as `... -p CREW relay` for this
    project, never the caller itself.
  - It is stopped only when the code on disk passes the relay's own smoke test here, so a
    working relay is never traded for one that can't start (`update` runs the old code while
    it pulls the new).
  - The status line never does it: it starts a missing relay but never waits on one.
  - A caller that already holds L (`close`'s skipped path) doesn't take it again.
- **Stale Lua:** every `update` already compares the loaded Lua's fingerprint with the file and
  reloads (or schedules a reload). The native `status` and relay start also check it once, and
  log a warning that names `rex config reload`.

### 6.4 The Lua and the plugins

- **Lua:** `crew_runner` keeps prepending `cfg.python` when set. That is harmless, since
  `python3 bin/rex-crew` dispatches. `rex-plugin.toml` and `rex/config.lua` keep passing
  `python=` until the switch.
- **After the switch (0.6.0, porter2):** `install-rex` stops writing `python =` and drops
  one an older version wrote (the frozen Python still writes it: known difference
  `install-rex-python-line`; parity leaves it out). The Lua runs `cli` directly and ignores a
  `python` option, so an `init.lua` nobody ran `install-rex` on again stops starting Python as
  soon as Rex loads the new Lua (which `update` does). rexd's own copy of the repository has
  no native build, so the Lua's default `cli` there is the `rex-crew` that `install.sh --bin`
  or Homebrew installed (`~/.local/bin/rex-crew`, `/opt/homebrew/bin/rex-crew`,
  `/usr/local/bin/rex-crew`), when its own folder has no `libexec/rex-crew-native`. Only
  there: `rex/config.lua` passes `rexd = true`, so a checkout without a build fails loudly
  rather than run another install (the reviewer).
- **Plugins:** the Claude and Codex plugins and the skills call `rex-crew ...` by name, and the
  Claude status line setting is `rex-crew statusline --claude`. None of them changes.
- **install.sh:** it no longer needs `python3`: macOS's `plutil` reads `claude plugin
  marketplace list --json`. In a checkout it builds the native side (`--native`, the first
  default step, and `--rex` when the binary is missing) with `rust/install-native`; without
  `cargo` it keeps a build that is there and fails the step when there is none.

## 7. Build and distribution

- **Target:** `aarch64-apple-darwin` only (decision 1). macOS-only code paths stay as they are.
- **Size and floor:**
  - The release profile uses `lto = true`, `codegen-units = 1`, `strip = true`, `panic =
    "abort"`.
  - The binary should come out at 1–2 MB.
  - It links nothing beyond libSystem.
  - `MACOSX_DEPLOYMENT_TARGET` is set to the oldest macOS Rex supports (decision 6).
  - `rust-version = "1.89"`.
- **Formula:**
  - **The first native release (0.5.0) builds at install** (the user, 2026-12-15):
    - `depends_on "rust" => :build` and `depends_on arch: :arm64`;
    - `install` runs `rust/install-native` (cargo build `--locked`, the `version` check, the
      rename), then `libexec.install`s the binary;
    - `test do` runs the binary's `version`, and the stub's with `REX_CREW_PYTHON=/usr/bin/false`,
      so a stub that fell back to Python fails it.
    - `update-tap.sh` and `bin/release` are unchanged: the url and sha256 are still the
      tarball's.
    - The cost: each `brew upgrade` compiles (about 20 s here, 100 s at load 48), and the first
      one also installs Homebrew's rust.
    - cargo downloads crates in `install`, which Homebrew 7 allows by default. Should Homebrew
      make `install` offline, a `fetch` method (`cargo fetch --locked`) does the downloading.
    - `brew upgrade` unlinks the old keg before it builds and links it back only from its own
      `ensure`, which a SIGKILL skips. It acts on a SIGTERM only once the build step returns
      (measured in a throwaway prefix). So a deadline that falls mid-build leaves no `rex-crew`
      on `PATH` (`brew link rex-crew` brings it back). From a Rex action (`--reload-later`:
      `crew_update`, `update --host`), whose brew deadline is 90 s, `update` therefore doesn't
      start the upgrade: it fails with "the new version builds from source ...; run
      `rex-crew update` in a terminal on that Mac" (known difference
      `update-brew-action-build`). A terminal `update` gives brew 900 s.
  - **Next:** bottles, with the source build as their fallback. The rest of this list is that
    plan.
  - It ships bottles (arm64 only), built by rex-crew's own CI on the tag push, the way
    supragnosis's `release.yml` does.
  - `homebrew-release`'s `bin/release rex-crew vX.Y.Z` waits for them and renders the formula
    with the bottle block.
  - A source fallback (`depends_on "rust" => :build`, `cargo build --release --locked`)
    installs `libexec/rex-crew-native` for `brew install --build-from-source`.
  - `update-tap.sh` gains the bottle sums.
  - The Actions minutes have run out before, so `bin/release --local rex-crew` builds the
    bottle on this Mac.
- **Signing:** the linker's ad-hoc signature only (decision 4). Bottles aren't quarantined, and a
  binary with no install names to rewrite keeps its signature.
- **CI** (rex-crew has no `ci.yml` yet). On macOS-arm64, the jobs are:
  - the Python tests on `/usr/bin/python3` and a Homebrew Python;
  - `cargo test`;
  - the CLI suite against both implementations;
  - the parity runner, against the native build and, as a standing job from phase 1, with a
    second Python (`--b PYTHON3.12:bin/rex-crew`), since `/usr/bin/python3` is 3.9.

  On tags, a bottle job runs. `bin/release` already waits for a `ci.yml` when one exists.
- **Building:** `rust/install-native` builds (`cargo build --release --locked --target
  aarch64-apple-darwin`, `MACOSX_DEPLOYMENT_TARGET=15.0`, Rex's own floor), checks that the
  binary's `version` is the stub's, and installs `libexec/rex-crew-native` by rename. The
  phase 1 build is about 310 KB, arm64, linker-signed ad hoc, linking only libSystem (and
  libiconv, which the libc crate links).
  `rust/target/` is ignored.
- **Checkouts** (decision 5):
  - `install.sh` and `rex-crew update` on a checkout run `cargo build --release --locked`
    after the pull.
  - The binary is installed by rename, never by copying over a running one (code signing
    kills a running binary whose file is changed in place).
  - Without `cargo`, the stub runs the Python until the switch, and reports what is missing
    after it.

## 8. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Delivery drift (`prompt_input`, idle detection) makes rex-crew type into a busy agent or a half-written prompt | Port line by line; VT fixtures shared by both suites; fake-rex scenarios assert what was never typed; phase 3 runs on the Pro behind `REX_CREW_IMPL` before it becomes the default |
| Mixed versions corrupt shared files (lost keys, torn mailbox lines, duplicate seqs) | `Value` maps for every rewrite; `flock` interop and contention tests (one `File` per lock per process); append and dedup ported exactly; mixed-writer parity runs |
| Old relays, old Lua or old update spawns meet the new layout | The permanent stub (6.1, 6.3); relays stopped only under L; every `update` cleans up relays stuck on old code |
| Two implementations to maintain for months | A per-command freeze once porting starts (decision 7); short phases; the switch has its own exit criteria |
| JSON, float and width details differ quietly | Four `jsonfmt` shapes with byte parity tests; Python float repr where hashed; a generated width table |
| A binary overwritten in place gets killed by code signing | Always install by rename (brew does); `update` and `install.sh` do too |
| CI minutes run out on release days | `bin/release --local` builds the bottle; the source fallback in the formula |
| The 0b harness grows into a project of its own (a stateful mini-Rex) | Built incrementally: phase 1 needs only the read paths; typing and pane creation come with phases 3 and 5 |
| The relay stays expensive because of `rex` process cost | Out of scope (decision 9); measure the calls per tick in phase 4 |

## 9. Later

- **A batched Rex API** (decision 9): blocks, `process` and `program_state` for many blocks in
  one request, or a stable socket protocol. Investigate after phase 4, with the relay's measured
  calls per tick.
- **Dropping the `sh` stub,** making `bin/rex-crew` the Mach-O itself, once no 0.4-era Lua or
  relay can still be around. It saves ~3.5 ms per run. Not before a release that warns about it.
