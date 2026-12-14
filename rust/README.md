# rex-crew's native side

This crate builds `rex-crew-native`, the Rust port of `bin/rex-crew`. The plan and its reasons
are in [docs/design/rust-port.md](../docs/design/rust-port.md); read sections 2 to 5 before porting
anything. This file is the working guide: where things go, the rules, and how to check your work.

The port runs side by side with the Python. `bin/rex-crew` (the stub) execs this binary for the
commands in its `REX_CREW_PORTED` line, and for every command when `REX_CREW_IMPL=native` is set.
Everything else runs in Python. Both work on the same files at the same time, so the native side
must produce the **same bytes** as the Python: output, files, rex calls and exit codes.

## Module map

Foundations are shared by every command. Each has one owner, who reviews any change to it. If you
need something a foundation doesn't have, ask its owner, or add it in your chunk and say so when
you send the chunk for review. Don't copy it into a command file.

| Module | What | Owner |
|---|---|---|
| `main.rs` | `--ported`/`--native`, front parse, dispatch through `cmd::TABLE` | dev |
| `cli.rs` | the front parser (argparse 3.9's behaviour), `shown()` (`\udcXX`), usage errors | dev |
| `out.rs` | all stdout/stderr writes; SIGPIPE only for stdout | dev |
| `jsonfmt.rs` | `json.dumps` in the four shapes (design 4.5), `float_repr` | dev |
| `paths.rs` | `os.path.join`, env reads, `config_home`, `state_home` | dev |
| `fsx.rs` | `read_json`, `write_json` (tmp + rename), `strerror` | dev |
| `proc.rs` | `run()`: subprocess.run semantics, input and a timeout, the deadline covering the output too. The only runner: don't add a second | dev |
| `timefmt.rs` | `wall`/`mono`/`nap` (with the test clock), `now_iso`, `parse_iso` | dev |
| `width.rs`, `project.rs`, `identity.rs`, `mail.rs` | text width, projects/registry, who a pane is, mail counts | dev (phase 1 part 3b) |
| `cmd/mod.rs` | `TABLE`: every native command | shared: one line per command |
| `cmd/NAME.rs` | one command: its options, output and exit | whoever ports it |

Later phases add `rex.rs` (calling rex), `vt.rs`, `log.rs`, `mailbox.rs`, `outbox.rs`, `relay.rs`
and others (design 4.1). Each is created by the first chunk that needs it, with an owner named here.
Two people never write the same module at the same time.

## Rules

1. **Parity first.** Each command's behaviour is pinned by black-box tests (`tests/cli/`, golden
   fixtures in `tests/fixtures/cli/`, pure fixtures in `tests/fixtures/pure/`) **before** it is
   ported. If something you're about to port isn't pinned, pin it in Python first, as its own
   chunk.
2. **`REX_CREW_PORTED` gets a command only when it's fully green.** That means the whole CLI
   suite under `--native CMD`, `parity.py --b-native CMD`, and no known differences left. Until
   then it runs only through `REX_CREW_IMPL=native` and the test runners.
3. **A crash in the Python is a bug.** Fix it in `bin/rex-crew` with a one-line error and a test,
   have the native side match, and list the fix in the chunk's commit message. Ask the leader only
   when a fix changes behaviour that users or scripts may rely on. Features are frozen in a
   command's Python while it's being ported; bug fixes go in both sides.
4. **Never panic.** Every failure is a message and an exit code, as in the Python. No
   `unwrap()` on anything from outside the process (files, env, rex, argv), nor on thread joins
   or locks whose result depends on outside data (`unwrap_or_default()` or a real error instead);
   `expect()` only on invariants. `panic = "abort"` turns a panic into exit 134.
5. **Wording is byte for byte.**
   - OS errors print `fsx::strerror(&e)` ("No such file or directory"), never Rust's Display
     (which adds " (os error 2)").
   - A file a command can't read or write ends it with `rex-crew: PATH: STRERROR` and exit 1,
     as the Python's `main()` prints an OSError: PATH is the file the command meant to read or
     write (for `write_json`, the target, never its temp file or its folder).
   - Usage errors (exit 2) compare only by usage line and first words (`usage_error_key`), so
     argparse's wording past that is free.
   - The JSON decode detail after "is not valid JSON:" is serde's (a known difference, design 4.5).
6. **Output goes through `out`:** `out::print`, `out::eprint`, `out::exit`. Never `println!`.
7. **JSON goes through `jsonfmt`**, in the shape the Python's call site uses (design 4.5). Files are
   `fsx::write_json`. Values stay `serde_json::Value`, so unknown keys survive a rewrite.
8. **Time, sleeps and ids go through `timefmt`** (and the test-hook helpers), so
   `REX_CREW_TEST_CLOCK`, `REX_CREW_TEST_SEED` and `REX_CREW_TEST_NO_DETACH` work on this side too.
   Every test hook is a no-op unless its variable is set.
9. **Paths are strings joined by `paths::join`**, so printed paths are the Python's bytes.
10. **Locks are `File::lock`/`try_lock` (flock)**, never `fcntl` record locks. Open lock files the way
    the Python does, and never open one twice in one process (design 4.4).
11. **No new crates** without the leader's yes. The set is serde_json, libc and sha1_smol (design 4.2).
12. **Floats** print as Python's `repr` (`jsonfmt::float_repr`), wherever the Python prints or hashes one.
13. **Argv is bytes; JSON is text.** `cli` gives `OsString`s, as Python's argv keeps undecodable
    bytes as surrogates (`\udcXX`, `cli::shown()`). Anything that goes into JSON must be valid
    UTF-8: do what the Python does with such an argument at that call site (an error, or a
    decision recorded in design 4.5), never `to_string_lossy()` on your own.
14. **Starting rex-crew again goes through the stub.** A relay, a background refresh or a
    re-exec runs `bin/rex-crew` (the Python's `self_command()`/`stable_script()`, with
    `REX_CREW_PYTHON` set as `self_env()` sets it), never `rex-crew-native` directly, so
    `REX_CREW_PORTED` keeps deciding which side runs it. Background starts also honour the
    `REX_CREW_TEST_NO_DETACH` hook.

## Build, test, compare

```sh
rust/install-native                    # release build into libexec/rex-crew-native (by rename)
(cd rust && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test)

python3 tests/run.py                   # the whole suite, against the Python
python3 tests/run.py --native "version statusline"   # the suite through a stub that sends these to native
python3 tests/parity.py --b-native "version statusline"   # Python vs that stub, scenario by scenario
python3 tests/parity.py -k statusline --b-native statusline   # one scenario
/usr/bin/python3 tests/run.py          # also on Apple's 3.9, the oldest Python supported
```

`cargo test` also replays the pure fixtures it has a port for (`json_dumps`, `now_iso`,
`parse_iso`, ...). A new pure function's fixture goes in `tests/fixtures/pure/NAME.json`, with an
adapter in `tests/test_fixtures.py` if it isn't a plain bin/rex-crew function.

## Safety

The crew that builds rex-crew runs on rex-crew, so a slip here breaks the tools in use.

- **Work in a git worktree of your own** (`git worktree add --detach`), never in the main
  checkout. Don't commit or push unless your task says so.
- **Never edit the main checkout's `bin/rex-crew`.** The running relays watch it (CodeWatch) and
  restart when it changes.
- **Never run `update` or `move` against the main checkout**, the real crews, or
  `~/.config/rex-crew` / `~/.local/state/rex-crew`. Reading them is fine.
- **Keep the real Rex, the real crews, `~/.claude` and every other machine out of every test:**
  temporary homes, the fake rex (`tests/cli/fakerex.py`), and `REX_*` unset. The harness does
  this; anything you run by hand must do it too.
- **End-to-end tests (`tests/e2e/`) use a throwaway Rex server.** Run them with
  `env -u REX_SERVER -u REX_BLOCK -u REX_SESSION -u REX_CREW_PROJECT -u REX_CREW_NAME` and
  every other `REX_CREW_*` your shell has (`REX_CREW_HOME`, `REX_CREW_IMPL`, `REX_CREW_PYTHON`...:
  `for v in $(env | grep -o '^REX_CREW_[A-Z_]*'); do unset $v; done`), check `rex whoami` answers from the throwaway server before anything writes, put the stub's directory
  first on PATH in the panes' shells, and close the tabs, relays and agent sessions a test starts.
- Never type into another pane; stop only the programs you started.

## Porting a command

1. Read its Python and its tests. List what isn't pinned yet, and pin that first (rule 1).
2. Add `cmd/NAME.rs` and its line in `cmd::TABLE`.
3. Get `tests/run.py --native NAME` and `parity.py --b-native NAME` green. Every difference is
   either fixed or, rarely, a decided known difference written in design 4.5.
4. Send the chunk for review. Adding NAME to `REX_CREW_PORTED` in `bin/rex-crew` is the last step,
   in a chunk of its own or together with the port when everything is green.
