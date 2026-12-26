//! Rex, the terminal rex-crew drives: finding its command line tool, and
//! class Rex's calls. Every call is one process, and what rex prints is
//! read through proc::text (rust/README.md rule 16). An answer of another
//! shape than rex gives (not an object, a list where a text belongs) reads
//! as no answer, never as a panic.

use std::cell::RefCell;
use std::collections::HashMap;
use std::process::Command;
use std::time::Duration;

use serde_json::{json, Map, Value};

use crate::crew_err;
use crate::error::Result;
use crate::fsx::strerror;
use crate::jsonfmt::{self, dumps, Shape};
use crate::paths::{expanduser, is_executable, join, var, var_set, which};
use crate::proc::{self, RunError};
use crate::pyrepr::{self, str_repr, strip};

/// Rex.app's command line tool inside the app (not Contents/MacOS/rex: that
/// is the app itself, MacOS/Rex on a case-insensitive disk, which starts
/// the app instead of running a command).
const APP_CLI: &str = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex";

/// find_rex(): $REX_BIN, else `rex` on PATH, else where Rex installs it,
/// or, when the tests set REX_CREW_TEST_REX_CANDIDATES, only the places it
/// lists (`:`-separated; empty for none), so "no rex" can be tested on a
/// machine that has Rex and never finds the real one.
pub fn find_rex() -> Result<String> {
    if let Some(bin) = var_set("REX_BIN") {
        return Ok(bin);
    }
    if let Some(found) = which("rex") {
        return Ok(found);
    }
    let candidates = match var(TEST_REX_CANDIDATES) {
        Some(listed) => test_candidates(&listed),
        None => vec![
            expanduser(
                "~/Library/Application Support/com.superlogical.rex/RexServer/\
                 Versions/Current/Rex Server.app/Contents/MacOS/rex",
            ),
            join("/Applications", APP_CLI),
            join(&expanduser("~/Applications"), APP_CLI),
            "/usr/local/bin/rex".to_string(),
            "/opt/homebrew/bin/rex".to_string(),
            "/usr/bin/rex".to_string(),
        ],
    };
    candidates
        .into_iter()
        .find(|c| is_executable(c))
        .ok_or_else(|| crew_err!("the rex command was not found; install Rex or set REX_BIN"))
}

/// The tests' list of where find_rex() looks once REX_BIN and PATH found
/// nothing (tests/guard.py accepts it only while none of them is the real
/// rex).
const TEST_REX_CANDIDATES: &str = "REX_CREW_TEST_REX_CANDIDATES";

/// test_candidates(listed): the `:`-separated places, empty ones left out.
fn test_candidates(listed: &str) -> Vec<String> {
    listed
        .split(':')
        .filter(|c| !c.is_empty())
        .map(str::to_string)
        .collect()
}

/// block_target(block): the rex arguments that name a block wherever it is.
/// -b alone looks in the caller's session; a block id given as the session
/// makes Rex use the session that holds it.
pub fn block_target(block: &str) -> [&str; 4] {
    ["-s", block, "-b", block]
}

/// first_line(text): the first line of the stripped text.
pub fn first_line(text: &str) -> &str {
    let text = strip(text);
    match text.find([
        '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
    ]) {
        Some(end) => &text[..end],
        None => text,
    }
}

/// What one rex call came to: subprocess's returncode, and its output as
/// text.
pub struct Ran {
    pub code: i32,
    pub stdout: String,
    pub stderr: String,
}

/// run_rex(rex_bin, argv, timeout): (returncode, stdout, error text); the
/// code is None when rex gave no answer in time or couldn't be started.
/// The error text is empty for a call that worked.
pub fn run_rex(rex_bin: &str, argv: &[&str], timeout: f64) -> (Option<i32>, String, String) {
    let mut cmd = Command::new(rex_bin);
    cmd.args(argv);
    match proc::run(cmd, None, crate::timefmt::duration(timeout)) {
        Err(RunError::Timeout) => {
            // round(): halves to the even number, as Python rounds.
            let secs = (timeout.round_ties_even() as i64).max(1);
            (None, String::new(), format!("no answer within {}s", secs))
        }
        // str(OSError): "[Errno 2] No such file or directory: 'PATH'".
        Err(RunError::Os(e)) => (
            None,
            String::new(),
            format!(
                "[Errno {}] {}: {}",
                e.raw_os_error().unwrap_or(0),
                strerror(&e),
                str_repr(rex_bin)
            ),
        ),
        Ok(out) => {
            let code = out.returncode();
            let (stdout, stderr) = (proc::text(&out.stdout), proc::text(&out.stderr));
            let err = match (strip(&stderr), strip(&stdout)) {
                _ if code == 0 => String::new(),
                ("", "") => format!("exit status {}", code),
                ("", out) => out.to_string(),
                (err, _) => err.to_string(),
            };
            (Some(code), stdout, err)
        }
    }
}

/// check_pinned_server(rex_bin): when an action runs rex-crew, the Lua
/// names the server that ran it (REX_CREW_SERVER_INSTANCE) and points
/// REX_SERVER at it. This makes sure the rex CLI really reaches that server
/// before anything acts on it; outside an action it does nothing.
pub fn check_pinned_server(rex_bin: &str) -> Result<()> {
    let Some(want) = var_set("REX_CREW_SERVER_INSTANCE") else {
        return Ok(());
    };
    let (code, out, err) = run_rex(rex_bin, &["whoami", "--json"], 10.0);
    let answer: Option<Value> = (code == Some(0))
        .then(|| jsonfmt::loads(&out).ok())
        .flatten();
    let have = answer
        .as_ref()
        .and_then(|a| a.as_object())
        .and_then(|a| a.get("instance_id"));
    if have.and_then(Value::as_str) == Some(want.as_str()) {
        return Ok(());
    }
    let reached = match have.filter(|h| pyrepr::truthy(h)) {
        Some(Value::String(text)) => text.clone(),
        Some(other) => pyrepr::repr(other),
        None => {
            let why = first_line(&err);
            format!("?({})", if why.is_empty() { "no answer" } else { why })
        }
    };
    Err(crew_err!(
        "the rex CLI reaches server {} (REX_SERVER={}), not the one that ran this action ({}); \
         refusing to act on it",
        reached,
        var_set("REX_SERVER").unwrap_or_else(|| "unset".to_string()),
        want
    ))
}

/// One placed pane of blocks_index(): where it is and what it is called,
/// as rex gave them.
#[derive(Debug, Clone, PartialEq)]
pub struct Placed {
    pub session_id: Value,
    pub window_id: Value,
    pub label: Value,
}

/// class Rex: a thin wrapper over the rex CLI.
pub struct Rex {
    pub bin: String,
    sessions: RefCell<Option<Vec<Value>>>,
}

impl Rex {
    /// The same rex, for another thread.
    pub fn another(&self) -> Rex {
        Rex {
            bin: self.bin.clone(),
            sessions: RefCell::new(None),
        }
    }

    /// Rex(): the rex to use, checked against the server an action named.
    pub fn new() -> Result<Rex> {
        let bin = find_rex()?;
        check_pinned_server(&bin)?;
        Ok(Rex {
            bin,
            sessions: RefCell::new(None),
        })
    }

    /// rex.run(args, input_text, check): one rex call, 30 seconds at most.
    /// With check, a call that fails is a CrewError with what rex said.
    pub fn run(&self, args: &[&str], input: Option<&str>, check: bool) -> Result<Ran> {
        let about = || args.iter().take(3).copied().collect::<Vec<_>>().join(" ");
        let mut cmd = Command::new(&self.bin);
        cmd.args(args);
        let out = match proc::run(cmd, input.map(str::as_bytes), Duration::from_secs(30)) {
            Ok(out) => out,
            Err(RunError::Timeout) => return Err(crew_err!("rex {} timed out", about())),
            // REX_BIN names a file that's gone, or can't run.
            Err(RunError::Os(e)) => {
                return Err(crew_err!("can't run rex at {}: {}", self.bin, strerror(&e)))
            }
        };
        let ran = Ran {
            code: out.returncode(),
            stdout: proc::text(&out.stdout),
            stderr: proc::text(&out.stderr),
        };
        if check && ran.code != 0 {
            let said = strip(if ran.stderr.is_empty() {
                &ran.stdout
            } else {
                &ran.stderr
            });
            let said = if said.is_empty() {
                format!("exit status {}", ran.code)
            } else {
                said.to_string()
            };
            return Err(crew_err!("rex {}: {}", about(), said));
        }
        Ok(ran)
    }

    /// rex.close_block(block): close a pane wherever it is. None when it
    /// closed, else why not.
    pub fn close_block(&self, block: &str) -> Result<Option<String>> {
        let ran = self.run(&["block", "close", "-s", block, block], None, false)?;
        if ran.code == 0 {
            return Ok(None);
        }
        let said = first_line(if ran.stderr.is_empty() {
            &ran.stdout
        } else {
            &ran.stderr
        });
        Ok(Some(if said.is_empty() {
            format!("exit status {}", ran.code)
        } else {
            said.to_string()
        }))
    }

    /// rex.api(method, payload, session, check): the answer's object; an
    /// empty one when rex printed nothing; None when the call failed
    /// (without check), or when it printed something that is no answer.
    pub fn api(
        &self,
        method: &str,
        payload: Option<&Value>,
        session: Option<&str>,
        check: bool,
    ) -> Result<Option<Map<String, Value>>> {
        let empty = Value::Object(Map::new());
        let payload = dumps(
            payload.filter(|p| pyrepr::truthy(p)).unwrap_or(&empty),
            Shape::CompactAscii,
            false,
        );
        let mut args = vec!["api", "call"];
        if let Some(session) = session.filter(|s| !s.is_empty()) {
            args.extend(["-s", session]);
        }
        args.extend([method, &payload]);
        let ran = self.run(&args, None, check)?;
        if ran.code != 0 {
            return Ok(None);
        }
        let out = strip(&ran.stdout);
        if out.is_empty() {
            return Ok(Some(Map::new()));
        }
        match jsonfmt::loads(out) {
            Ok(Value::Object(data)) => Ok(Some(data)),
            // rex said it worked, and printed something that is no answer.
            _ if check => Err(crew_err!(
                "rex api call {}: the answer isn't JSON: {}",
                method,
                pyrepr::short(out, 80)
            )),
            _ => Ok(None),
        }
    }

    /// rex.block_call(block, method, payload): the answer, or None when the
    /// call failed or printed something that isn't JSON.
    pub fn block_call(
        &self,
        block: &str,
        method: &str,
        payload: Option<&Value>,
    ) -> Result<Option<Value>> {
        let payload = payload.map(|p| dumps(p, Shape::CompactAscii, false));
        let mut args = vec!["block", "call"];
        args.extend(block_target(block));
        args.push(method);
        args.extend(payload.as_deref());
        let ran = self.run(&args, None, false)?;
        if ran.code != 0 {
            return Ok(None);
        }
        let out = if ran.stdout.is_empty() {
            "{}"
        } else {
            &ran.stdout
        };
        Ok(jsonfmt::loads(out).ok())
    }

    /// rex.sessions(): Rex's sessions, asked for once.
    pub fn sessions(&self) -> Result<Vec<Value>> {
        if let Some(known) = self.sessions.borrow().as_ref() {
            return Ok(known.clone());
        }
        let data = self.api("session.list", None, None, true)?;
        let found = match data.and_then(|mut d| d.remove("sessions")) {
            Some(Value::Array(sessions)) => sessions,
            _ => Vec::new(),
        };
        *self.sessions.borrow_mut() = Some(found.clone());
        Ok(found)
    }

    /// rex._sessions = None: a session was made, so the list is asked for
    /// again.
    pub fn forget_sessions(&self) {
        *self.sessions.borrow_mut() = None;
    }

    /// rex.blocks_index(): every placed block by its id.
    pub fn blocks_index(&self) -> Result<HashMap<String, Placed>> {
        let mut index = HashMap::new();
        for s in self.sessions()? {
            let sid = s.get("session_id").cloned().unwrap_or(Value::Null);
            let data = self.api("session.list_blocks", None, sid.as_str(), false)?;
            let Some(Value::Array(blocks)) = data.and_then(|mut d| d.remove("blocks")) else {
                continue;
            };
            for b in blocks {
                let placed = b.get("placement").is_none_or(|p| p == "placed");
                let window = b.get("window_id").cloned().unwrap_or(Value::Null);
                let Some(id) = b.get("block_id").and_then(Value::as_str) else {
                    continue;
                };
                if !placed || !pyrepr::truthy(&window) {
                    continue;
                }
                index.insert(
                    id.to_string(),
                    Placed {
                        session_id: sid.clone(),
                        window_id: window,
                        label: b.get("label").cloned().unwrap_or(Value::Null),
                    },
                );
            }
        }
        Ok(index)
    }

    /// rex.process(block): the pane's foreground program, as rex tells it.
    pub fn process(&self, block: &str) -> Result<Option<Value>> {
        self.block_call(block, "process", None)
    }

    /// rex.screen_vt(block): the pane's screen as escape sequences, ending
    /// with the cursor's position (ESC[row;colH); None when Rex doesn't
    /// answer.
    pub fn screen_vt(&self, block: &str) -> Result<Option<String>> {
        let asked = json!({"format": "vt", "extra_cursor": true});
        let data = self.block_call(block, "format", Some(&asked))?;
        Ok(data
            .as_ref()
            .and_then(|d| d.get("content"))
            .and_then(Value::as_str)
            .map(str::to_string))
    }

    /// rex.resume_command(block): the command of the resume record Rex
    /// chose for the pane ("command", else "reported_command"), as rex
    /// gave it.
    pub fn resume_command(&self, block: &str) -> Result<Option<Value>> {
        let data = self.block_call(block, "program_resume_records", None)?;
        let Some(Value::Array(records)) = data.as_ref().and_then(|d| d.get("records")) else {
            return Ok(None);
        };
        for rec in records.iter().filter_map(Value::as_object) {
            if rec.get("chosen").is_some_and(pyrepr::truthy) {
                let given = |key: &str| rec.get(key).filter(|v| pyrepr::truthy(v)).cloned();
                return Ok(given("command").or_else(|| rec.get("reported_command").cloned()));
            }
        }
        Ok(None)
    }

    /// rex.program_state(block, session): the agent's reported state (see
    /// program_state() below).
    pub fn program_state(
        &self,
        block: &str,
        session: Option<&str>,
    ) -> Result<Option<Map<String, Value>>> {
        let data = self.block_call(block, "program_status", None)?;
        Ok(program_state(data.as_ref(), session))
    }

    /// rex.paste(block, text): as a paste, which an agent takes as one
    /// piece of text whatever its lines.
    pub fn paste(&self, block: &str, text: &str) -> Result<()> {
        let event = json!({"block_id": block, "event": {
            "type": "paste", "payload": {"text": text}}});
        self.api("block.event", Some(&event), Some(block), true)?;
        Ok(())
    }

    /// rex.type_text(block, text): typed, key by key.
    pub fn type_text(&self, block: &str, text: &str) -> Result<()> {
        let mut args = vec!["send"];
        args.extend(block_target(block));
        args.push(text);
        self.run(&args, None, true).map(|_| ())
    }

    /// rex.key(block, key): one key, by name ("enter", "ctrl+c").
    pub fn key(&self, block: &str, key: &str) -> Result<()> {
        let mut args = vec!["send-key"];
        args.extend(block_target(block));
        args.push(key);
        self.run(&args, None, true).map(|_| ())
    }
}

/// Shells: a pane whose foreground program is one of these runs no agent.
const SHELLS: [&str; 18] = [
    "zsh", "bash", "fish", "sh", "dash", "ksh", "mksh", "oksh", "pdksh", "tcsh", "csh", "nu",
    "yash", "ash", "elvish", "xonsh", "pwsh", "login",
];

/// is_shell_process(proc): true when the pane's foreground program is a
/// shell (no agent running).
pub fn is_shell_process(proc: Option<&Value>) -> bool {
    let fg = proc
        .and_then(|p| p.get("foreground"))
        .and_then(Value::as_object);
    let Some(fg) = fg.filter(|fg| !fg.is_empty()) else {
        return true;
    };
    let text = |key: &str| fg.get(key).and_then(Value::as_str).unwrap_or("");
    let argv0 = crate::paths::basename(text("argv0").trim_start_matches('-'));
    let name = crate::paths::basename(text("name"));
    SHELLS.contains(&argv0.as_str()) || (argv0.is_empty() && SHELLS.contains(&name.as_str()))
}

/// Apps whose program_status records with an id are background tasks.
pub const TASK_RECORD_APPS: [&str; 1] = ["claude-code"];

/// TASKS_LEFT_RE, r"\d+ [a-z ]+ still running$" matched from the start:
/// what Claude Code's root record reads once its turn is over while
/// background tasks run.
pub fn tasks_left(msg: &str) -> bool {
    let msg = msg.strip_suffix('\n').unwrap_or(msg);
    let Some(rest) = msg.strip_suffix(" still running") else {
        return false;
    };
    let digits = rest.chars().take_while(char::is_ascii_digit).count();
    let words = &rest[digits..];
    digits > 0
        && words.len() >= 2
        && words.starts_with(' ')
        && words.chars().all(|c| c == ' ' || c.is_ascii_lowercase())
}

/// max(rs, key=updated_at or ""): the first of the newest records.
fn latest<'a>(rs: &[&'a Map<String, Value>]) -> &'a Map<String, Value> {
    let stamp = |r: &Map<String, Value>| {
        r.get("updated_at")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string()
    };
    let mut best = rs[0];
    for r in &rs[1..] {
        if stamp(r) > stamp(best) {
            best = r;
        }
    }
    best
}

/// What program_state() answers from a `block call program_status` answer:
/// the agent's reported state (idle, working, blocked, done or error), its
/// message, app and time.
///
/// Some agents (OpenCode) report a record per session, with the session id
/// as the record's id, next to a root record for the whole program. When
/// the member's session is known, its own record wins; records of other
/// sessions in the same pane don't describe this member.
///
/// Claude Code's records with an id are its background tasks (shells,
/// subagents), not sessions: its root record wins, and "tasks" counts the
/// tasks still running and "task_list" lists them, the longest running first
/// (the keys only when some do; see tasks.rs). Once its turn is over
/// while they run, the root reads "working", "N shells still running": that
/// is reported as idle (the prompt is free), with the tasks.
pub fn program_state(data: Option<&Value>, session: Option<&str>) -> Option<Map<String, Value>> {
    let records: Vec<&Map<String, Value>> = data?
        .get("records")?
        .as_array()?
        .iter()
        .filter_map(Value::as_object)
        .collect();
    if records.is_empty() {
        return None;
    }
    let field = |r: &Map<String, Value>, key: &str| r.get(key).cloned().unwrap_or(Value::Null);
    let has_id = |r: &&Map<String, Value>| r.get("id").is_some_and(pyrepr::truthy);
    let answer = |rec: &Map<String, Value>| {
        let msg = Some(field(rec, "msg"))
            .filter(pyrepr::truthy)
            .unwrap_or_else(|| field(rec, "title"));
        let mut out = Map::new();
        out.insert("state".into(), field(rec, "state"));
        out.insert("msg".into(), msg);
        out.insert("app".into(), field(rec, "app"));
        out.insert("at".into(), field(rec, "updated_at"));
        out
    };
    let roots: Vec<&Map<String, Value>> = records.iter().copied().filter(|r| !has_id(r)).collect();
    let with_id: Vec<&Map<String, Value>> = records.iter().copied().filter(has_id).collect();
    let roots_or_all = if roots.is_empty() { &records } else { &roots };
    let is_task_app = |r: &&Map<String, Value>| {
        r.get("app")
            .and_then(Value::as_str)
            .is_some_and(|app| TASK_RECORD_APPS.contains(&app))
    };
    if records.iter().any(is_task_app) {
        let mut running: Vec<Value> = with_id
            .iter()
            .filter(|r| r.get("state").and_then(Value::as_str) == Some("working"))
            .map(|r| crate::tasks::from_record(r))
            .collect();
        crate::tasks::sort(&mut running);
        let tasks = running.len();
        let mut out = answer(latest(roots_or_all));
        if roots.is_empty() {
            // Only tasks: a task's title is no message of the agent's.
            out.insert("msg".into(), Value::Null);
        }
        if tasks > 0 {
            out.insert("tasks".into(), json!(tasks));
            let working = out.get("state").and_then(Value::as_str) == Some("working");
            let msg = out.get("msg").and_then(Value::as_str).unwrap_or("");
            if working && tasks_left(msg) {
                out.insert("state".into(), json!("idle"));
            }
            out.insert("task_list".into(), Value::Array(running));
        }
        return Some(out);
    }
    if let Some(session) = session.filter(|s| !s.is_empty() && !with_id.is_empty()) {
        let own: Vec<&Map<String, Value>> = with_id
            .iter()
            .copied()
            .filter(|r| r.get("id").and_then(Value::as_str) == Some(session))
            .collect();
        if own.is_empty() {
            let mut out = Map::new();
            out.insert("state".into(), json!("idle"));
            out.insert("msg".into(), Value::Null);
            out.insert("app".into(), field(with_id[0], "app"));
            return Some(out);
        }
        return Some(answer(latest(&own)));
    }
    Some(answer(latest(roots_or_all)))
}

/// class World: what Rex has right now, looked up once per command.
pub struct World<'a> {
    pub rex: &'a Rex,
    pub blocks: HashMap<String, Placed>,
    procs: RefCell<HashMap<String, Option<Value>>>,
}

impl<'a> World<'a> {
    pub fn new(rex: &'a Rex) -> Result<World<'a>> {
        Ok(World {
            rex,
            blocks: rex.blocks_index()?,
            procs: RefCell::new(HashMap::new()),
        })
    }

    /// world.forget(block): its foreground program is asked for again
    /// (an agent was just started in it).
    pub fn forget(&self, block: &str) {
        self.procs.borrow_mut().remove(block);
    }

    /// world.alive(block): the pane is there.
    pub fn alive(&self, block: Option<&str>) -> bool {
        block.is_some_and(|b| !b.is_empty() && self.blocks.contains_key(b))
    }

    /// world.proc(block): its foreground program, asked for once.
    pub fn proc(&self, block: Option<&str>) -> Result<Option<Value>> {
        let Some(block) = block.filter(|b| self.alive(Some(b))) else {
            return Ok(None);
        };
        if let Some(known) = self.procs.borrow().get(block) {
            return Ok(known.clone());
        }
        let found = self.rex.process(block)?;
        self.procs
            .borrow_mut()
            .insert(block.to_string(), found.clone());
        Ok(found)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_tests_own_rex_candidates() {
        assert_eq!(test_candidates(""), Vec::<String>::new());
        assert_eq!(test_candidates("::"), Vec::<String>::new());
        assert_eq!(
            test_candidates("/nowhere/rex::/t/rex"),
            vec!["/nowhere/rex".to_string(), "/t/rex".to_string()]
        );
    }

    fn fixture(name: &str) -> Value {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    }

    #[test]
    fn is_shell_process_fixture() {
        let cases = fixture("is_shell_process");
        let cases = cases["cases"].as_array().unwrap();
        for case in cases {
            let proc = Some(&case["args"][0]).filter(|p| !p.is_null());
            assert_eq!(
                is_shell_process(proc),
                case["want"].as_bool().unwrap(),
                "{}",
                case["name"]
            );
        }
        assert!(cases.len() >= 11);
    }

    #[test]
    fn program_state_fixture() {
        let cases = fixture("program_state");
        let cases = cases["cases"].as_array().unwrap();
        for case in cases {
            let data = Some(&case["args"][0]).filter(|d| !d.is_null());
            let got = program_state(data, case["args"][1].as_str());
            let want = case["want"].as_object().cloned();
            assert_eq!(got, want, "{}", case["name"]);
            if let (Some(got), Some(want)) = (&got, &want) {
                // The keys in the Python's order too.
                assert_eq!(
                    got.keys().collect::<Vec<_>>(),
                    want.keys().collect::<Vec<_>>(),
                    "{}",
                    case["name"]
                );
            }
        }
        assert!(cases.len() >= 16);
    }

    #[test]
    fn answers_of_another_shape() {
        for odd in [
            json!([1]),
            json!("x"),
            json!({"records": {"a": 1}}),
            json!({"records": [1]}),
        ] {
            assert_eq!(program_state(Some(&odd), None), None, "{}", odd);
        }
        for odd in [
            json!([1]),
            json!("zsh"),
            json!({"foreground": "x"}),
            json!({"foreground": [1]}),
        ] {
            assert!(is_shell_process(Some(&odd)), "{}", odd);
        }
        assert!(!is_shell_process(Some(
            &json!({"foreground": {"argv0": 5, "name": "claude"}})
        )));
    }

    #[test]
    fn tasks_left_as_the_regex() {
        for (msg, want) in [
            ("2 shells still running", true),
            ("12 background tasks still running\n", true),
            ("2 shells still running now", false),
            ("shells still running", false),
            ("2 still running", false),
            ("2  still running", false),
            ("2 a still running", true),
            ("2 x  still running still running", true),
            ("2 Shells still running", false),
            (" 2 shells still running", false),
        ] {
            assert_eq!(tasks_left(msg), want, "{:?}", msg);
        }
    }
}
