//! Which agent session runs in a pane, so it can be resumed: Claude Code's
//! from the resume record Rex chose (session_from_command()), Codex's from
//! its rollout files (find_codex_session()); learn_session() and
//! sync_sessions(), as bin/rex-crew has them.

use std::collections::{BTreeSet, HashSet};
use std::ffi::OsString;
use std::io::{BufRead, BufReader};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::PathBuf;
use std::time::UNIX_EPOCH;

use serde_json::{json, Value};

use crate::agents::{leader_cfg, member_cwd, name_of};
use crate::error::Result;
use crate::jsonfmt;
use crate::paths::{expanduser, join, realpath, var_set};
use crate::project::Project;
use crate::pyrepr::{py_eq, truthy};
use crate::rex::{is_shell_process, Rex, World};
use crate::timefmt::{iso, parse_iso, wall};

/// session_from_command(command, flag): the value after a flag in an
/// agent's command, as rex gave it. A command that isn't a list has none.
pub fn session_from_command(command: Option<&Value>, flag: &Value) -> Option<Value> {
    let command = command?.as_array()?;
    command
        .iter()
        .zip(command.iter().skip(1))
        .find(|(arg, _)| py_eq(arg, flag))
        .map(|(_, value)| value.clone())
}

/// codex_sessions_dir().
fn codex_sessions_dir() -> String {
    let home = var_set("CODEX_HOME").unwrap_or_else(|| expanduser("~/.codex"));
    join(&home, "sessions")
}

/// A day's folder under the sessions folder: "2026/01/02".
fn day_folder(year: i64, month: i64, day: i64) -> String {
    format!("{:04}/{:02}/{:02}", year, month, day)
}

/// The UTC day of a time, as a folder.
fn utc_day(secs: f64) -> Option<String> {
    let text = iso(secs); // "2026-01-02T03:04:05Z"
    let mut parts = text.get(..10)?.split('-').map(str::parse::<i64>);
    let (year, month, day) = (
        parts.next()?.ok()?,
        parts.next()?.ok()?,
        parts.next()?.ok()?,
    );
    Some(day_folder(year, month, day))
}

/// The local day of a time (datetime.fromtimestamp(t).date()), as a folder.
fn local_day(secs: f64) -> Option<String> {
    // fromtimestamp() rounds to the microsecond (half to even) first.
    let t = ((secs * 1e6).round_ties_even() / 1e6).floor() as libc::time_t;
    // SAFETY: tm is plain data, zeroed before localtime_r fills it; both
    // pointers are valid for the call.
    let tm = unsafe {
        let mut tm: libc::tm = std::mem::zeroed();
        if libc::localtime_r(&t, &mut tm).is_null() {
            return None;
        }
        tm
    };
    Some(day_folder(
        tm.tm_year as i64 + 1900,
        tm.tm_mon as i64 + 1,
        tm.tm_mday as i64,
    ))
}

/// The id of the session a rollout file's first line is about, and its
/// timestamp, when it is one of the pane working in `cwd` (a real path)
/// that nobody has taken. A first line of another shape than Codex writes
/// is no session of this pane.
fn rollout_session(line: &[u8], cwd: &str, taken: &HashSet<String>) -> Option<(String, String)> {
    let meta = jsonfmt::loads(std::str::from_utf8(line).ok()?).ok()?;
    let payload = meta.as_object()?.get("payload")?.as_object()?;
    let given = |key: &str| payload.get(key).filter(|v| truthy(v));
    let sid = given("id")
        .or_else(|| payload.get("session_id"))?
        .as_str()?;
    if meta.get("type").and_then(Value::as_str) != Some("session_meta")
        || sid.is_empty()
        || taken.contains(sid)
    {
        return None;
    }
    let theirs = match given("cwd") {
        Some(cwd) => cwd.as_str()?,
        None => "", // the folder rex-crew runs in, as the Python reads it
    };
    if theirs.contains('\0') || realpath(theirs) != cwd {
        return None;
    }
    let started = payload.get("timestamp").and_then(Value::as_str);
    Some((started.unwrap_or("").to_string(), sid.to_string()))
}

/// find_codex_session(cwd, since, taken): the first Codex rollout started
/// in cwd at or after `since`: by the "timestamp" of its first line (up to
/// the newline, read as UTF-8), and by its path among equal ones. The
/// files are CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl for since's
/// day, today's UTC day and today's local day, written no more than 5 s
/// before `since`.
pub fn find_codex_session(
    cwd: &str,
    since: Option<&Value>,
    taken: &HashSet<String>,
) -> Option<String> {
    find_codex_session_at(codex_sessions_dir, &mut wall, cwd, since, taken)
}

/// find_codex_session() with the sessions folder and the clock given (the
/// fixture test's).
fn find_codex_session_at(
    sessions_dir: impl FnOnce() -> String,
    clock: &mut dyn FnMut() -> f64,
    cwd: &str,
    since: Option<&Value>,
    taken: &HashSet<String>,
) -> Option<String> {
    let since = parse_iso(since?.as_str()?)? as f64;
    let base = sessions_dir();
    // The clock is read twice, as the Python does (utc_now(), then wall()),
    // and before anything else can end the search: under the tests' clock
    // every read moves it on.
    let (now_utc, now_local) = (clock(), clock());
    let days: BTreeSet<String> = [utc_day(since), utc_day(now_utc), local_day(now_local)]
        .into_iter()
        .flatten()
        .collect();
    if cwd.contains('\0') {
        return None; // no path is this one
    }
    let cwd = realpath(cwd);
    // Paths as bytes: a name needn't be UTF-8.
    let mut files: Vec<Vec<u8>> = Vec::new();
    for day in days {
        let folder = join(&base, &day);
        let Ok(names) = std::fs::read_dir(&folder) else {
            continue;
        };
        for name in names.flatten() {
            let name = name.file_name();
            let bytes = name.as_bytes();
            // rollout-*.jsonl
            if bytes.len() >= 14 && bytes.starts_with(b"rollout-") && bytes.ends_with(b".jsonl") {
                let mut path = folder.clone().into_bytes();
                path.push(b'/');
                path.extend_from_slice(bytes);
                files.push(path);
            }
        }
    }
    files.sort();
    let mut best: Option<(String, String)> = None;
    for path in files {
        let path = PathBuf::from(OsString::from_vec(path));
        let Some(mtime) = std::fs::metadata(&path)
            .ok()
            .and_then(|meta| meta.modified().ok())
        else {
            continue;
        };
        let mtime = match mtime.duration_since(UNIX_EPOCH) {
            Ok(after) => after.as_secs_f64(),
            Err(before) => -before.duration().as_secs_f64(),
        };
        if mtime < since - 5.0 {
            continue;
        }
        let mut line = Vec::new();
        let read =
            std::fs::File::open(&path).and_then(|f| BufReader::new(f).read_until(b'\n', &mut line));
        if read.is_err() {
            continue;
        }
        let Some((started, sid)) = rollout_session(&line, &cwd, taken) else {
            continue;
        };
        if best.as_ref().is_none_or(|(first, _)| started < *first) {
            best = Some((started, sid));
        }
    }
    best.map(|(_, sid)| sid)
}

/// learn_session(rex, project, member, proc): record the agent session
/// running in a pane, so it can be resumed. Whether the state changed.
pub fn learn_session(
    rex: &Rex,
    project: &mut Project,
    member: &Value,
    proc: Option<&Value>,
) -> Result<bool> {
    let name = name_of(member);
    let field = |project: &Project, key: &str| {
        project
            .slot(name)
            .and_then(|slot| slot.get(key))
            .cloned()
            .unwrap_or(Value::Null)
    };
    let block = field(project, "block_id");
    let Some(block) = block.as_str().filter(|b| !b.is_empty()) else {
        return Ok(false);
    };
    if is_shell_process(proc) {
        return Ok(false);
    }
    let preset = crate::start::member_preset(project, member)?;
    let mut found = None;
    match preset.get("session").and_then(Value::as_str) {
        Some("reported") => {
            let flag = preset.get("session_flag").cloned();
            found = session_from_command(
                rex.resume_command(block)?.as_ref(),
                &flag.unwrap_or(json!("--resume")),
            );
        }
        Some("codex") => {
            // The others' sessions; one that isn't text is none.
            let mut taken: HashSet<String> = HashSet::new();
            fn session(rec: &Value) -> Option<&str> {
                rec.get("session").and_then(Value::as_str)
            }
            if let Some(Value::Object(crew)) = project.state.get("crew") {
                taken.extend(
                    crew.iter()
                        .filter(|(n, _)| n.as_str() != name)
                        .filter_map(|(_, rec)| session(rec))
                        .map(str::to_string),
                );
            }
            if name != "leader" {
                taken.extend(
                    project
                        .state
                        .get("leader")
                        .and_then(session)
                        .map(str::to_string),
                );
            }
            if !truthy(&field(project, "session")) {
                let since = field(project, "started_at");
                found = find_codex_session(&member_cwd(project, member), Some(&since), &taken)
                    .map(Value::String);
            }
        }
        _ => {}
    }
    match found {
        Some(found) if truthy(&found) && !py_eq(&found, &field(project, "session")) => {
            project.set_slot(name, "session", found);
            Ok(true)
        }
        _ => Ok(false),
    }
}

/// sync_sessions(rex, project, world): learn the session of every pane
/// that is there. Whether the state changed. Under the project's lock.
pub fn sync_sessions(rex: &Rex, project: &mut Project, world: &World) -> Result<bool> {
    let mut everyone = vec![leader_cfg(project)];
    everyone.extend(project.members().iter().cloned());
    let mut changed = false;
    for m in &everyone {
        let name = name_of(m);
        project.ensure_slot(name);
        let block = project
            .slot(name)
            .and_then(|slot| slot.get("block_id"))
            .and_then(Value::as_str)
            .map(str::to_string);
        if world.alive(block.as_deref()) {
            let proc = world.proc(block.as_deref())?;
            changed |= learn_session(rex, project, m, proc.as_ref())?;
        }
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(name: &str) -> Value {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    }

    #[test]
    fn find_codex_session_fixture() {
        // Each case's rollout files under a folder of its own, {work},
        // {other} and {link} (a link to {work}) beside them, and the clock
        // at the fixture's "now".
        let fx = fixture("find_codex_session");
        let now = parse_iso(fx["now"].as_str().unwrap()).unwrap() as f64;
        let cases = fx["cases"].as_array().unwrap();
        assert!(cases.len() >= 7);
        for (i, case) in cases.iter().enumerate() {
            let base =
                std::env::temp_dir().join(format!("rex-crew-codex-{}-{}", std::process::id(), i));
            let base = base.to_string_lossy().to_string();
            let _ = std::fs::remove_dir_all(&base);
            let places: Vec<(&str, String)> = ["work", "other", "link"]
                .iter()
                .map(|p| (*p, format!("{}/{}", base, p)))
                .collect();
            std::fs::create_dir_all(&places[0].1).unwrap();
            std::fs::create_dir_all(&places[1].1).unwrap();
            std::os::unix::fs::symlink(&places[0].1, &places[2].1).unwrap();
            let fill = |text: &str| {
                places.iter().fold(text.to_string(), |t, (k, v)| {
                    t.replace(&format!("{{{}}}", k), v)
                })
            };
            let home = format!("{}/codex", base);
            for f in case["files"].as_array().unwrap() {
                let path = format!("{}/{}", home, f["path"].as_str().unwrap());
                std::fs::create_dir_all(crate::paths::dirname(&path)).unwrap();
                std::fs::write(&path, fill(f["text"].as_str().unwrap())).unwrap();
                let at = f["mtime"]
                    .as_str()
                    .map_or(now, |t| parse_iso(t).unwrap() as f64);
                let time = UNIX_EPOCH + std::time::Duration::from_secs_f64(at);
                std::fs::File::options()
                    .write(true)
                    .open(&path)
                    .unwrap()
                    .set_times(
                        std::fs::FileTimes::new()
                            .set_accessed(time)
                            .set_modified(time),
                    )
                    .unwrap();
            }
            let taken: HashSet<String> = case["taken"]
                .as_array()
                .unwrap()
                .iter()
                .map(|t| t.as_str().unwrap().to_string())
                .collect();
            let got = find_codex_session_at(
                || join(&home, "sessions"),
                &mut || now,
                &fill(case["cwd"].as_str().unwrap()),
                Some(&case["since"]),
                &taken,
            );
            std::fs::remove_dir_all(&base).unwrap();
            assert_eq!(
                got.map_or(Value::Null, Value::String),
                case["want"],
                "{}",
                case["name"]
            );
        }
    }

    #[test]
    fn session_from_command_fixture() {
        let v = fixture("session_from_command");
        let cases = v["cases"].as_array().unwrap();
        for case in cases {
            let got = session_from_command(Some(&case["args"][0]), &case["args"][1]);
            assert_eq!(got.unwrap_or(Value::Null), case["want"], "{}", case["name"]);
        }
        assert!(cases.len() >= 6);
    }

    #[test]
    fn the_first_line_of_a_rollout() {
        let none = HashSet::new();
        let cwd = realpath("");
        let got = |line: &str| rollout_session(line.as_bytes(), &cwd, &none);
        let found = Some(("T".to_string(), "A".to_string()));
        assert_eq!(
            got("{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\", \"timestamp\": \"T\"}}\n"),
            found
        );
        assert_eq!(
            got("{\"type\": \"session_meta\", \"payload\": {\"session_id\": \"A\", \"id\": \"\", \"cwd\": null, \"timestamp\": \"T\"}}\r\n"),
            found
        );
        for line in [
            "",
            "\n",
            "[]",
            "5",
            "{\"type\": \"session_meta\"}",
            "{\"type\": \"session_meta\", \"payload\": [1]}",
            "{\"type\": \"turn\", \"payload\": {\"id\": \"A\"}}",
            "{\"type\": \"session_meta\", \"payload\": {\"id\": 5, \"session_id\": \"A\"}}",
            "{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\", \"cwd\": 5}}",
            "{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\", \"cwd\": \"/nowhere\"}}",
            "{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\", \"cwd\": \"a\\u0000b\"}}",
            "\u{feff}{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\"}}",
        ] {
            assert_eq!(got(line), None, "{:?}", line);
        }
        assert_eq!(
            got("{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\", \"timestamp\": 5}}"),
            Some((String::new(), "A".to_string()))
        );
        let taken: HashSet<String> = ["A".to_string()].into();
        assert_eq!(
            rollout_session(
                b"{\"type\": \"session_meta\", \"payload\": {\"id\": \"A\"}}",
                &cwd,
                &taken
            ),
            None
        );
    }

    #[test]
    fn days() {
        assert_eq!(utc_day(1767323045.0).as_deref(), Some("2026/01/02"));
        assert_eq!(utc_day(0.0).as_deref(), Some("1970/01/01"));
        assert!(local_day(1767323045.0).is_some());
    }
}
