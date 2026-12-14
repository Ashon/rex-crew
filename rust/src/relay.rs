//! The relay's files, starting one, and stopping one stuck on old code (the
//! Python's relay section; rust-port.md 6.3). The relay itself is
//! cmd/relay.rs.

use std::fs::{File, OpenOptions};
use std::process::Command;
use std::time::Duration;

use crate::error::Result;
use crate::fsx::{makedirs, strerror, FsError};
use crate::paths::{dirname, join_all, realpath, state_home, var_set};
use crate::proc::{self, RunError};
use crate::project::{Locked, Project};
use crate::pyrepr::{is_space, strip};
use crate::rex::find_rex;
use crate::selfstart::{environ, outliving_env, self_command, self_env};
use crate::timefmt::{mono, nap};

/// A relay that rejected new code keeps running its old code (CodeWatch).
/// Its log then says so after its last restart marker, in words every
/// version since 0.3 writes.
const RELAY_STUCK_WORDS: [&str; 2] = ["doesn't load (", "keeping the running relay"];
const RELAY_RESTART_MARKS: [&str; 2] = [": started for ", "restarting the relay"];
/// Seconds a stuck relay gets to exit after SIGTERM.
pub const RELAY_TERM_WAIT: f64 = 5.0;
/// Seconds the code on disk gets to run `version` (smoke_test).
const RELAY_CODE_SMOKE: u64 = 5;

fn project_path(project: &Project, suffix: &str) -> String {
    join_all(&[
        &state_home(),
        "projects",
        &format!("{}{}", project.name, suffix),
    ])
}

pub fn relay_lock_path(project: &Project) -> String {
    project_path(project, ".relay.lock")
}

/// While this file exists, the project's relay stops (stop_relay).
pub fn relay_stop_path(project: &Project) -> String {
    project_path(project, ".relay.stop")
}

pub fn relay_log_path(project: &Project) -> String {
    project_path(project, ".relay.log")
}

pub fn drop_relay_stop(project: &Project) {
    let _ = std::fs::remove_file(relay_stop_path(project));
}

/// relay_running(project): a relay holds the project's relay lock. The lock
/// file is opened as the Python opens it (append, made with its folder).
pub fn relay_running(project: &Project) -> std::io::Result<bool> {
    let path = relay_lock_path(project);
    makedirs(std::path::Path::new(&dirname(&path)))?;
    let f: File = OpenOptions::new().create(true).append(true).open(&path)?;
    // try_lock: Err(WouldBlock) while a relay holds it; any other error
    // counts as held too (the Python's `except OSError: return True`).
    Ok(f.try_lock().is_err())
}

/// relay_running(), its OSError as the Python's main() shows one.
fn running(project: &Project) -> Result<bool> {
    relay_running(project).map_err(|err| {
        FsError {
            path: relay_lock_path(project),
            err,
        }
        .into()
    })
}

/// ensure_relay(project, rex_bin, fix_stuck): start the project's relay
/// unless one is running; Ok(true) when started. A stop request from
/// `close` goes first. With fix_stuck, one stuck on old code is stopped
/// first (stop_stuck_relay, which takes the project lock); the status line
/// passes false: it never waits on a relay. A caller that holds the lock
/// calls ensure_relay_locked().
pub fn ensure_relay(project: &mut Project, rex_bin: Option<&str>, fix_stuck: bool) -> Result<bool> {
    drop_relay_stop(project);
    if var_set("REX_CREW_NO_RELAY").is_some() {
        return Ok(false);
    }
    if running(project)?
        && (!fix_stuck || stop_stuck_relay(project, RELAY_TERM_WAIT)?.as_deref() != Some("stopped"))
    {
        return Ok(false);
    }
    start_relay(project, rex_bin)
}

/// ensure_relay() under the project lock this process holds (`close`): the
/// Python's lock_held path, where stop_stuck_relay takes no lock.
pub fn ensure_relay_locked(
    project: &Locked<'_>,
    rex_bin: Option<&str>,
    fix_stuck: bool,
) -> Result<bool> {
    drop_relay_stop(project);
    if var_set("REX_CREW_NO_RELAY").is_some() {
        return Ok(false);
    }
    if running(project)?
        && (!fix_stuck
            || stop_stuck_relay_locked(project, RELAY_TERM_WAIT)?.as_deref() != Some("stopped"))
    {
        return Ok(false);
    }
    start_relay(project, rex_bin)
}

/// Seconds `close` waits for the relay to stop.
pub const RELAY_STOP_WAIT: f64 = 5.0;

/// stop_relay(project, wait), close's: ask the project's relay to stop and
/// wait for it; true once none runs. A relay that doesn't stop in time finds
/// the request later, or stops by itself once the panes are gone; open and
/// up clear the request, and so does any send or report meanwhile (its
/// ensure_relay): then this times out, and close's second quiet check sees
/// the new message. A request that outlives its purpose would leave a crew
/// unserved.
pub fn request_relay_stop(project: &Project, wait: f64) -> Result<bool> {
    if !running(project)? {
        drop_relay_stop(project);
        return Ok(true);
    }
    let request = serde_json::json!({"at": crate::timefmt::now_iso(), "by": std::process::id()});
    crate::fsx::write_json(&relay_stop_path(project), &request)?;
    let deadline = mono() + wait;
    while running(project)? && mono() < deadline {
        nap(0.2);
    }
    if running(project)? {
        return Ok(false);
    }
    drop_relay_stop(project);
    Ok(true)
}

/// ensure_relay()'s start: `rex-crew -p CREW relay` through the stub, in a
/// session of its own, appending to NAME.relay.log; false when no rex is
/// found (find_rex's CrewError).
fn start_relay(project: &Project, rex_bin: Option<&str>) -> Result<bool> {
    let mut env = outliving_env();
    env.remove(&std::ffi::OsString::from("REX_BLOCK"));
    let rex = match rex_bin {
        Some(bin) if !bin.is_empty() => bin.to_string(),
        _ => match find_rex() {
            Ok(bin) => bin,
            Err(_) => return Ok(false),
        },
    };
    env.insert("REX_BIN".into(), rex.into());
    let path = relay_log_path(project);
    let failed = |err| FsError {
        path: path.clone(),
        err,
    };
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(failed)?;
    let argv = self_command(&["-p", project.selector(), "relay"]);
    proc::detach(&argv, Some(&project.root), &self_env(env), &log).map_err(|err| FsError {
        path: argv[0].clone(),
        err,
    })?;
    Ok(true)
}

/// stop_stuck_relay(project, wait): stop a relay stuck on old code, one
/// whose log says new code doesn't load, with no restart since. Only when
/// the code on disk runs here (smoke_test), so a working relay is never
/// traded for one that can't start. Under the project lock, which the relay
/// types under, so it is between deliveries; then SIGTERM, and wait for the
/// relay lock. None when nothing is stuck; "stopped" (the caller starts it
/// again: ensure_relay); else why it was left running.
pub fn stop_stuck_relay(project: &mut Project, wait: f64) -> Result<Option<String>> {
    match stuck(project) {
        Stuck::Go(lines) => {
            let locked = project.lock()?;
            Ok(Some(stop_relay(&locked, &lines, wait)?))
        }
        Stuck::Done(said) => Ok(said),
    }
}

/// stop_stuck_relay() with the project lock already held.
#[allow(dead_code)] // `close` (phase 3) calls it
pub fn stop_stuck_relay_locked(project: &Locked<'_>, wait: f64) -> Result<Option<String>> {
    match stuck(project) {
        Stuck::Go(lines) => Ok(Some(stop_relay(project, &lines, wait)?)),
        Stuck::Done(said) => Ok(said),
    }
}

enum Stuck {
    /// Nothing to do: None, or why the relay was left running.
    Done(Option<String>),
    /// Stop it (the log's lines, read once).
    Go(Vec<String>),
}

/// stop_stuck_relay()'s checks before the lock.
fn stuck(project: &Project) -> Stuck {
    let lines = relay_log_tail(project, 65536);
    if relay_stuck(&lines).is_none() {
        return Stuck::Done(None);
    }
    if relay_log_pid(&lines) == Some(i64::from(std::process::id())) {
        return Stuck::Done(None); // the stuck relay itself (its own sends)
    }
    if let Some(problem) = smoke_test() {
        return Stuck::Done(Some(format!(
            "left running: the code on disk doesn't run here either ({})",
            problem
        )));
    }
    Stuck::Go(lines)
}

/// stop_stuck_relay()'s part under the lock: SIGTERM to the relay ps shows,
/// then wait up to `wait` seconds for its lock to go.
fn stop_relay(project: &Project, lines: &[String], wait: f64) -> Result<String> {
    if running(project)? {
        let Some(pid) = relay_pid(project, lines) else {
            return Ok("left running: no process to stop matches its log".to_string());
        };
        // ProcessLookupError (it went meanwhile) is fine, as in the Python;
        // relay_pid() never gives a pid outside pid_t.
        if let Ok(pid) = libc::pid_t::try_from(pid) {
            // SAFETY: kill() takes any pid and signal number; it only fails.
            unsafe { libc::kill(pid, libc::SIGTERM) };
        }
        let deadline = mono() + wait;
        while running(project)? && mono() < deadline {
            nap(0.2);
        }
        if running(project)? {
            return Ok(format!(
                "left running: it didn't stop within {}s",
                seconds_g(wait)
            ));
        }
    }
    Ok("stopped".to_string())
}

/// "%g" % seconds for the waits this file uses (whole or short ones).
fn seconds_g(seconds: f64) -> String {
    if seconds.fract() == 0.0 && seconds.abs() < 1e15 {
        format!("{}", seconds as i64)
    } else {
        format!("{}", seconds)
    }
}

/// relay_log_tail(project, size): the last lines of the project's relay log
/// (none when there is none), as str.splitlines() splits them.
pub fn relay_log_tail(project: &Project, size: u64) -> Vec<String> {
    use std::io::{Read, Seek, SeekFrom};
    let Ok(mut f) = File::open(relay_log_path(project)) else {
        return Vec::new();
    };
    let Ok(end) = f.seek(SeekFrom::End(0)) else {
        return Vec::new();
    };
    let mut bytes = Vec::new();
    if f.seek(SeekFrom::Start(end.saturating_sub(size))).is_err()
        || f.read_to_end(&mut bytes).is_err()
    {
        return Vec::new();
    }
    crate::agents::splitlines(&String::from_utf8_lossy(&bytes))
        .into_iter()
        .map(str::to_string)
        .collect()
}

/// relay_stuck(lines): the log's line where the running relay rejected new
/// code, when no restart came after it.
pub fn relay_stuck(lines: &[String]) -> Option<&str> {
    for line in lines.iter().rev() {
        if RELAY_RESTART_MARKS.iter().any(|m| line.contains(m)) {
            return None;
        }
        if RELAY_STUCK_WORDS.iter().all(|w| line.contains(w)) {
            return Some(line);
        }
    }
    None
}

/// relay_log_pid(lines): the pid of the last "relay PID: started for" (a
/// restart keeps the pid). The Python's re.search(r" relay (\d+): started
/// for "); a pid past i64 is one no process has (None here, the same end).
pub fn relay_log_pid(lines: &[String]) -> Option<i64> {
    // The newest such line decides, even when its pid is past i64 (no
    // process has it): an older line's pid is no longer the relay's.
    lines
        .iter()
        .rev()
        .find_map(|line| started_pid(line))
        .flatten()
}

/// The pid of a "relay PID: started for" line: None when the line isn't
/// one, Some(None) when its pid doesn't fit an i64.
fn started_pid(line: &str) -> Option<Option<i64>> {
    let mut rest = line;
    while let Some(at) = rest.find(" relay ") {
        let after = &rest[at + " relay ".len()..];
        let digits = after.bytes().take_while(u8::is_ascii_digit).count();
        if digits > 0 && after[digits..].starts_with(": started for ") {
            return Some(after[..digits].parse().ok());
        }
        rest = &rest[at + 1..];
    }
    None
}

/// relay_pid(project, lines): the running relay's pid (relay_log_pid), when
/// ps shows that pid as this project's relay (`... -p CREW relay`); never
/// this process.
pub fn relay_pid(project: &Project, lines: &[String]) -> Option<i64> {
    let pid = relay_log_pid(lines)?;
    if pid == i64::from(std::process::id()) {
        return None;
    }
    relay_command_is(project, &process_command(pid)).then_some(pid)
}

/// Whether a ps command line is this project's relay: its last word is
/// "relay" and a -p/--project before it names the crew (its selector, root
/// or name, or the same folder).
fn relay_command_is(project: &Project, command: &str) -> bool {
    let words: Vec<&str> = command.split(is_space).filter(|w| !w.is_empty()).collect();
    if words.last() != Some(&"relay") {
        return false;
    }
    let names = [
        project.selector(),
        project.root.as_str(),
        project.name.as_str(),
    ];
    let reals = [realpath(project.selector()), realpath(&project.root)];
    words.windows(2).any(|pair| {
        (pair[0] == "-p" || pair[0] == "--project")
            && (names.contains(&pair[1]) || reals.contains(&realpath(pair[1])))
    })
}

/// process_command(pid): the process's command line as ps shows it, or "".
pub fn process_command(pid: i64) -> String {
    let mut cmd = Command::new("ps");
    cmd.args(["-o", "command=", "-p", &pid.to_string()]);
    match proc::run(cmd, None, Duration::from_secs(5)) {
        Ok(out) => strip(&proc::text(&out.stdout)).to_string(),
        Err(_) => String::new(),
    }
}

/// smoke_test(stable_script()): why the code on disk can't run, or None. It
/// must run `version` and exit 0 within RELAY_CODE_SMOKE seconds, started
/// as the relay will be (self_command), so the new stub's prelude runs too.
pub fn smoke_test() -> Option<String> {
    smoke_run(&self_command(&["version"]))
}

/// smoke_test() for the command argv (ending in `version`).
pub fn smoke_run(argv: &[String]) -> Option<String> {
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]).env_clear().envs(self_env(environ()));
    // input: empty, so stdin is at its end at once (the Python's DEVNULL).
    match proc::run(cmd, Some(b""), Duration::from_secs(RELAY_CODE_SMOKE)) {
        Err(RunError::Timeout) => Some(format!("`version` took over {}s", RELAY_CODE_SMOKE)),
        Err(RunError::Os(e)) => Some(format!("can't run it: {}", strerror(&e))),
        Ok(out) => {
            let code = match (out.code, out.signal) {
                (Some(code), _) => i64::from(code),
                (None, Some(signal)) => -i64::from(signal),
                (None, None) => -1,
            };
            if code == 0 {
                return None;
            }
            let said = if out.stderr.is_empty() {
                &out.stdout
            } else {
                &out.stderr
            };
            let text = proc::text(said);
            let last = crate::agents::splitlines(strip(&text))
                .last()
                .copied()
                .unwrap_or("");
            Some(format!(
                "`version` exited {}{}",
                code,
                if last.is_empty() {
                    String::new()
                } else {
                    format!(": {}", last)
                }
            ))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(text: &[&str]) -> Vec<String> {
        text.iter().map(|s| s.to_string()).collect()
    }

    const STUCK: &str = "2026-01-02T03:04:06Z relay 41: new code in /x/bin/rex-crew doesn't \
                         load (`version` exited 1: boom); keeping the running relay";

    #[test]
    fn reading_the_log() {
        let started = "2026-01-02T03:04:05Z relay 41: started for /w/demo";
        let log = lines(&[started, STUCK]);
        assert_eq!(relay_stuck(&log), Some(STUCK));
        assert_eq!(relay_log_pid(&log), Some(41));
        // A restart after it: not stuck; the restart's pid counts.
        let log = lines(&[
            started,
            STUCK,
            "2026-01-02T03:04:07Z relay 41: rex-crew changed on disk; restarting the relay",
            "2026-01-02T03:04:08Z relay 52: started for /w/demo",
        ]);
        assert_eq!(relay_stuck(&log), None);
        assert_eq!(relay_log_pid(&log), Some(52));
        assert_eq!(relay_stuck(&lines(&[started])), None);
        assert_eq!(relay_log_pid(&lines(&[STUCK])), None);
        // re.search: the first " relay DIGITS: started for " in a line.
        assert_eq!(
            started_pid("x relay y relay 7: started for z"),
            Some(Some(7))
        );
        // The newest started line decides, even with a pid past i64.
        let huge = lines(&[
            "2026-01-02T03:04:05Z relay 41: started for /w/demo",
            "2026-01-02T03:04:08Z relay 99999999999999999999: started for /w/demo",
        ]);
        assert_eq!(relay_log_pid(&huge), None);
        // Digits of another script aren't a pid (the relay writes ASCII).
        assert_eq!(started_pid("x relay \u{0663}: started for z"), None);
        assert_eq!(started_pid(" relay 7 : started for z"), None);
        assert_eq!(started_pid(" relay : started for z"), None);
        assert_eq!(
            started_pid(" relay 99999999999999999999: started for z"),
            Some(None)
        );
    }

    #[test]
    fn a_relays_command_line() {
        let project = Project {
            config_path: "/c/crews/demo/crew.json".into(),
            definition_dir: "/c/crews/demo".into(),
            kind: crate::project::Kind::Home,
            config: serde_json::json!({}),
            root: "/w/demo".into(),
            name: "demo".into(),
            state_path: String::new(),
            state: serde_json::Map::new(),
            read_as: Vec::new(),
        };
        let is = |command: &str| relay_command_is(&project, command);
        let python = "/usr/bin/python3 -c <the loader> /x/bin/rex-crew";
        for crew in ["/c/crews/demo", "/w/demo", "demo"] {
            assert!(is(&format!("{} -p {} relay", python, crew)), "{}", crew);
            assert!(
                is(&format!("{} --project\t{}  relay", python, crew)),
                "{}",
                crew
            );
        }
        for other in [
            format!("{} -p /elsewhere relay", python),
            format!("{} -p /c/crews/demo status", python),
            format!("{} relay", python),
            "relay".to_string(),
            String::new(),
            format!("{} -p", python),
        ] {
            assert!(!is(&other), "{}", other);
        }
    }
}
