//! `statusline --claude`'s own parts (the Python's Claude status line
//! section): Claude Code's JSON, the line with its model, effort and context,
//! and the user's own statusLine command, shown from a cache that a
//! background `statusline --claude-refresh` keeps fresh.

use std::ffi::OsStr;
use std::fs::{self, File, OpenOptions};
use std::os::unix::ffi::OsStrExt;
use std::process::Command;
use std::time::Duration;

use serde_json::{json, Map, Value};

use crate::cmd::log::py_str;
use crate::error::Result;
use crate::fsx::{makedirs, read_json, write_json, FsError};
use crate::jsonfmt::{self, Shape};
use crate::mail::py_float_str;
use crate::paths::{dirname, expanduser, join, join_all, realpath, relpath, state_home, var};
use crate::proc;
use crate::project::Project;
use crate::pyrepr::{squeeze, strip, truthy};
use crate::selfstart::{outliving_env, self_command};
use crate::timefmt::wall;

/// A piece of a line and its ANSI color.
pub type Part = (String, Option<&'static str>);

/// Seconds the user's own status line output is reused.
const BASE_CACHE_TTL: f64 = 120.0;
/// What marks our own command in a statusLine setting.
pub const CLAUDE_STATUSLINE_MARK: &str = "statusline --claude";

/// claude_info(data): the JSON Claude Code passes a status line, as an
/// object (empty when unreadable).
pub fn claude_info(data: &str) -> Map<String, Value> {
    if strip(data).is_empty() {
        return Map::new();
    }
    match jsonfmt::loads(data) {
        Ok(Value::Object(info)) => info,
        _ => Map::new(),
    }
}

/// _field(info, *path).
fn field<'a>(info: &'a Map<String, Value>, path: &[&str]) -> Option<&'a Value> {
    let mut value = info.get(path[0])?;
    for key in &path[1..] {
        value = value.as_object()?.get(*key)?;
    }
    Some(value)
}

/// `a or b` for two values that may be absent.
fn or<'a>(a: Option<&'a Value>, b: Option<&'a Value>) -> Option<&'a Value> {
    match a {
        Some(v) if truthy(v) => Some(v),
        _ => b,
    }
}

/// " ".join(value.split()) for a str with something in it, else None.
fn words(value: Option<&Value>) -> Option<String> {
    match value {
        Some(Value::String(s)) if !strip(s).is_empty() => Some(squeeze(s)),
        _ => None,
    }
}

/// home_path(path): "~" for the home folder at its start.
fn home_path(path: &str) -> String {
    let home = expanduser("~");
    match path.strip_prefix(home.as_str()) {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => format!("~{}", rest),
        _ => path.to_string(),
    }
}

/// A JSON int that isn't a bool, as Python's int (JSON ints fit in i128).
fn json_int(value: Option<&Value>) -> Option<i128> {
    match value? {
        Value::Number(n) if n.is_i64() => n.as_i64().map(i128::from),
        Value::Number(n) if n.is_u64() => n.as_u64().map(i128::from),
        _ => None,
    }
}

/// tokens_text(n).
fn tokens_text(n: i128) -> String {
    if n >= 999_500 {
        format!("{:.1}M", n as f64 / 1e6)
    } else if n >= 1000 {
        format!("{}k", (n as f64 / 1000.0).round_ties_even() as i128)
    } else {
        n.to_string()
    }
}

/// info_variants(info, project, name): Claude Code's own facts for the
/// second line, longest form first: model, effort, context used, and the
/// directory when it isn't the project root. None when there is neither a
/// model nor a context figure.
pub fn info_variants(info: &Map<String, Value>, root: Option<&str>) -> Vec<Vec<Part>> {
    let model = words(or(
        field(info, &["model", "display_name"]),
        field(info, &["model", "id"]),
    ));
    let effort = words(field(info, &["effort", "level"]));
    let mut ctx = None;
    let mut tokens = None;
    let pct = match field(info, &["context_window", "used_percentage"]) {
        Some(Value::Number(n)) => n.as_f64().filter(|p| p.is_finite()),
        _ => None,
    };
    if let Some(pct) = pct {
        let pct = pct.clamp(0.0, 100.0);
        let color = if pct < 50.0 {
            "32"
        } else if pct < 80.0 {
            "33"
        } else {
            "31"
        };
        ctx = Some((
            format!("ctx {}%", pct.round_ties_even() as i64),
            Some(color),
        ));
        if let Some(Value::Object(usage)) = field(info, &["context_window", "current_usage"]) {
            let n: i128 = [
                "input_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            ]
            .iter()
            .filter_map(|k| json_int(usage.get(*k)).filter(|v| *v > 0))
            .sum();
            if n != 0 {
                tokens = Some((format!(" ({})", tokens_text(n)), Some("2")));
            }
        }
    }
    let mut place = None;
    if let Some(Value::String(cwd)) =
        or(field(info, &["workspace", "current_dir"]), info.get("cwd"))
    {
        if !cwd.is_empty() {
            place = match root {
                None => Some(home_path(cwd)),
                Some(root) if realpath(cwd) != realpath(root) => {
                    let rel = relpath(&realpath(cwd), &realpath(root));
                    Some(if rel.starts_with("..") {
                        home_path(cwd)
                    } else {
                        rel
                    })
                }
                Some(_) => None,
            };
        }
    }
    if model.is_none() && ctx.is_none() {
        return Vec::new(); // nothing from Claude Code worth a line
    }
    let m = model.map(|m| vec![(m, None)]);
    let e = effort
        .as_ref()
        .map(|e| vec![(format!("effort {}", e), None)]);
    let e_short = effort.map(|e| vec![(e, None)]);
    let c = ctx
        .clone()
        .map(|c| std::iter::once(c).chain(tokens).collect::<Vec<_>>());
    let c_short = ctx.map(|c| vec![c]);
    let w = place.map(|p| vec![(p, Some("36"))]);
    let join_parts = |items: &[&Option<Vec<Part>>]| -> Vec<Part> {
        let mut parts: Vec<Part> = Vec::new();
        for item in items.iter().filter_map(|i| i.as_ref()) {
            if !parts.is_empty() {
                parts.push((" · ".to_string(), Some("2")));
            }
            parts.extend(item.iter().cloned());
        }
        parts
    };
    let last = if c_short.is_some() { &c_short } else { &m };
    [
        join_parts(&[&m, &e, &c, &w]),
        join_parts(&[&m, &e, &c_short, &w]),
        join_parts(&[&m, &e, &c_short]),
        join_parts(&[&m, &e_short, &c_short]),
        join_parts(&[&m, &c_short]),
        join_parts(&[last]),
    ]
    .into_iter()
    .filter(|f| !f.is_empty())
    .collect()
}

/// parse_base_mode(value): Some("show"/"run"), None (off), or Some("")
/// for a value that isn't one of them (the Python's False).
fn parse_base_mode(value: &Value) -> Option<&'static str> {
    match value {
        Value::Null | Value::Bool(false) => None,
        Value::String(s) if ["off", "false", "none", ""].contains(&s.as_str()) => None,
        Value::String(s) if s == "show" => Some("show"),
        Value::String(s) if s == "run" => Some("run"),
        _ => Some(""),
    }
}

/// user_config_path(): this machine's rex-crew settings (not a crew's).
pub fn user_config_path() -> String {
    join(&crate::paths::config_home(), "config.json")
}

/// edit_user_config(change): change this machine's config.json in place
/// (made when missing; one that isn't a JSON object is never overwritten).
pub fn edit_user_config(change: impl FnOnce(&mut Map<String, Value>)) -> crate::error::Result<()> {
    let path = user_config_path();
    let cfg = match std::fs::read(&path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Some(Value::Object(Map::new())),
        Err(_) => None, // unreadable: never overwritten
        Ok(bytes) => String::from_utf8(bytes)
            .ok()
            .and_then(|text| crate::jsonfmt::loads(&text).ok()),
    };
    let Some(Value::Object(mut cfg)) = cfg else {
        return Err(crate::crew_err!(
            "{} isn't a JSON object; fix or remove {}",
            path,
            path
        ));
    };
    change(&mut cfg);
    let home = crate::paths::config_home();
    crate::fsx::makedirs(std::path::Path::new(&home)).map_err(|err| crate::fsx::FsError {
        path: home.clone(),
        err,
    })?;
    crate::fsx::write_json(&path, &Value::Object(cfg))?;
    Ok(())
}

/// read_user_config(): the machine's settings, empty when missing, not JSON
/// or not an object.
pub fn read_user_config() -> Value {
    match read_json(&user_config_path()) {
        Ok(Some(v @ Value::Object(_))) => v,
        _ => json!({}),
    }
}

/// base_mode(project): what to do with the user's own Claude Code
/// statusLine command: the crew's "statusline": {"base": ...}, else this
/// machine's config.json, else off. Only "show" or "run" come back.
pub fn base_mode(project: Option<&Project>) -> Option<&'static str> {
    let configs = project
        .map(|p| p.config.clone())
        .into_iter()
        .chain(std::iter::once(read_user_config()));
    for cfg in configs {
        if let Some(Value::Object(line)) = cfg.get("statusline") {
            if let Some(value) = line.get("base") {
                return parse_base_mode(value).filter(|m| !m.is_empty());
            }
        }
    }
    None
}

/// claude_base_command(info): the user's own Claude Code status line
/// command, which ours shows under the crew line.
fn claude_base_command(info: &Map<String, Value>) -> Option<String> {
    let no_ws = Map::new();
    let ws = match info.get("workspace") {
        Some(Value::Object(ws)) => ws,
        _ => &no_ws,
    };
    let mut dirs: Vec<&str> = Vec::new();
    for d in [
        ws.get("project_dir"),
        ws.get("current_dir"),
        info.get("cwd"),
    ] {
        if let Some(Value::String(d)) = d {
            if !d.is_empty() && !dirs.contains(&d.as_str()) {
                dirs.push(d);
            }
        }
    }
    let mut paths: Vec<String> = Vec::new();
    for d in dirs {
        paths.push(join_all(&[d, ".claude", "settings.local.json"]));
        paths.push(join_all(&[d, ".claude", "settings.json"]));
    }
    let config_dir = var("CLAUDE_CONFIG_DIR")
        .filter(|d| !d.is_empty())
        .unwrap_or_else(|| expanduser("~/.claude"));
    paths.push(join(&config_dir, "settings.json"));
    for path in paths {
        let Ok(settings) = read_json(&path) else {
            continue; // not JSON
        };
        let Some(Value::Object(line)) = settings.as_ref().and_then(|s| s.get("statusLine")) else {
            continue;
        };
        let Some(Value::String(command)) = line.get("command") else {
            continue;
        };
        let kind_is_command = match line.get("type") {
            None => true,
            Some(t) => t == "command",
        };
        if !strip(command).is_empty()
            && !command.contains(CLAUDE_STATUSLINE_MARK)
            && kind_is_command
        {
            return Some(command.clone());
        }
    }
    None
}

/// float(value or 0) as the cache's "time" is read: None where Python
/// raises TypeError or ValueError.
fn py_float_or_0(value: Option<&Value>) -> Option<f64> {
    match value {
        None => Some(0.0),
        Some(v) if !truthy(v) => Some(0.0),
        Some(Value::Bool(_)) => Some(1.0),
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(s)) => py_float_str(s),
        Some(_) => None,
    }
}

/// The cache file's name for a session: its id with anything outside
/// [A-Za-z0-9_.-] as "_", at most 80 characters.
fn session_file(session_id: Option<&Value>) -> String {
    let id = match session_id {
        Some(v) if truthy(v) => py_str(Some(v)),
        _ => "none".to_string(),
    };
    id.chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || "_.-".contains(c) {
                c
            } else {
                '_'
            }
        })
        .take(80)
        .collect()
}

/// The cache key: sha1 of json.dumps([command, transcript, size, $COLUMNS,
/// rate_limits, model id], sort_keys=True), so Python and native panes
/// share one entry (rust-port.md 4.5).
fn base_key(command: &str, info: &Map<String, Value>) -> String {
    let transcript = match info.get("transcript_path") {
        Some(Value::String(t)) => t.clone(),
        _ => String::new(),
    };
    let size = if transcript.is_empty() {
        0
    } else {
        fs::metadata(&transcript).map(|m| m.len()).unwrap_or(0)
    };
    let model_id = match info.get("model") {
        Some(Value::Object(model)) => model.get("id").cloned().unwrap_or(Value::Null),
        _ => Value::Null,
    };
    let key = json!([
        command,
        transcript,
        size,
        var("COLUMNS"),
        info.get("rate_limits").cloned().unwrap_or(Value::Null),
        model_id,
    ]);
    let text = jsonfmt::dumps(&key, Shape::CompactAscii, true);
    sha1_smol::Sha1::from(text.as_bytes()).digest().to_string()
}

/// claude_base_lines(data): the user's own status line output, from a cache
/// that is refreshed in the background. That command can be slow, and
/// Claude Code cancels a status line still running when the next refresh is
/// due, so it never runs in the foreground here. Err where the Python
/// raises (cmd_statusline drops it: no base lines).
pub fn claude_base_lines(data: &str) -> Result<Vec<String>> {
    let info = claude_info(data);
    let Some(command) = claude_base_command(&info) else {
        return Ok(Vec::new());
    };
    let key = base_key(&command, &info);
    let cache = join_all(&[
        &state_home(),
        "statusline",
        &format!("{}.json", session_file(info.get("session_id"))),
    ]);
    let cached = match read_json(&cache) {
        Ok(Some(v)) if truthy(&v) => v,
        _ => json!({}),
    };
    let Value::Object(cached) = cached else {
        return Err(crate::crew_err!("the status line cache isn't an object")); // AttributeError
    };
    let lines = match cached.get("lines") {
        Some(Value::Array(lines)) => lines.clone(),
        _ => Vec::new(),
    };
    let fresh = cached.get("key") == Some(&Value::String(key.clone()))
        && py_float_or_0(cached.get("time")).is_some_and(|t| wall() - t < BASE_CACHE_TTL);
    if !fresh {
        start_base_refresh(&cache, &key, &command, data)?;
    }
    Ok(lines.iter().map(|l| py_str(Some(l))).collect())
}

fn fs_err(path: &str) -> impl Fn(std::io::Error) -> FsError + '_ {
    move |err| FsError {
        path: path.to_string(),
        err,
    }
}

/// start_base_refresh(cache, key, command, data): Claude's JSON goes to
/// CACHE.in, and `statusline --claude-refresh` starts in the background,
/// unless one already holds CACHE.lock.
fn start_base_refresh(cache: &str, key: &str, command: &str, data: &str) -> Result<()> {
    let folder = dirname(cache);
    makedirs(std::path::Path::new(&folder)).map_err(fs_err(&folder))?;
    let lock_path = format!("{}.lock", cache);
    let lock: File = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&lock_path)
        .map_err(fs_err(&lock_path))?;
    if lock.try_lock().is_err() {
        return Ok(()); // a refresh is already running
    }
    drop(lock);
    let tmp = format!("{}.in.{}", cache, std::process::id());
    fs::write(&tmp, data).map_err(fs_err(&tmp))?;
    fs::rename(&tmp, format!("{}.in", cache)).map_err(fs_err(&tmp))?;
    let argv = self_command(&[
        "statusline",
        "--claude-refresh",
        cache,
        "--key",
        key,
        "--base-command",
        command,
    ]);
    let devnull = OpenOptions::new()
        .write(true)
        .open("/dev/null")
        .map_err(fs_err("/dev/null"))?;
    proc::detach(&argv, None, &outliving_env(), &devnull).map_err(fs_err(&argv[0]))?;
    Ok(())
}

/// claude_base_refresh(args): run the user's command on Claude's JSON
/// (CACHE.in) and write its lines to CACHE, unless another refresh holds
/// CACHE.lock; then drop the folder's files older than a week.
pub fn claude_base_refresh(cache: &OsStr, key: Option<&str>, command: &OsStr) -> Result<()> {
    let cache = cache.to_string_lossy().into_owned();
    let lock_path = format!("{}.lock", cache);
    let lock: File = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&lock_path)
        .map_err(fs_err(&lock_path))?;
    if lock.try_lock().is_err() {
        return Ok(());
    }
    // Text written by start_base_refresh; anything else is no input.
    let data = fs::read(format!("{}.in", cache))
        .ok()
        .and_then(|b| String::from_utf8(b).ok())
        .unwrap_or_default();
    // A command that exits without reading all of its input is no error:
    // SIGPIPE stays ignored here (out.rs), and std restores it in the child.
    let mut cmd = Command::new("/bin/sh");
    cmd.arg("-c").arg(command).env("REX_CREW_STATUSLINE", "1");
    let out = match proc::run_stdout(cmd, Some(data.as_bytes()), Duration::from_secs(60)) {
        Ok(out) => proc::text(&out.stdout),
        Err(_) => String::new(),
    };
    let lines: Vec<Value> = if strip(&out).is_empty() {
        Vec::new()
    } else {
        out.trim_end_matches('\n')
            .split('\n')
            .map(Value::from)
            .collect()
    };
    let mut record = Map::new();
    record.insert("key".into(), key.into());
    record.insert("time".into(), json!(wall()));
    record.insert("lines".into(), Value::Array(lines));
    write_json(&cache, &Value::Object(record))?;
    let week = wall() - 7.0 * 86400.0;
    let folder = dirname(&cache);
    if let Ok(entries) = fs::read_dir(if folder.is_empty() {
        "."
    } else {
        folder.as_str()
    }) {
        for entry in entries.flatten() {
            // glob's "*": not the names that start with a dot.
            if entry.file_name().as_bytes().first() == Some(&b'.') {
                continue;
            }
            let path = entry.path();
            let old = fs::metadata(&path)
                .and_then(|m| m.modified())
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .is_some_and(|age| age.as_secs_f64() < week);
            if old {
                let _ = fs::remove_file(&path);
            }
        }
    }
    Ok(())
}
