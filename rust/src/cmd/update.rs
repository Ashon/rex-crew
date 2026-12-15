//! `rex-crew update` (docs/design/rust-port.md, phase 6, part 2): a git
//! checkout brought up to date (a fast-forward of its branch's upstream)
//! and applied. Rex's config is reloaded (Rex doesn't watch the Lua files;
//! from a Rex action, later and detached, since a reload cancels the action),
//! also when nothing came in but Rex runs an older rex_crew.lua than the one
//! on disk; the checkout's native build is built again when stale; Claude
//! Code's record of the plugin is brought in step; the relays' logs are read
//! for their restart on new code, and relays stuck on old code are stopped
//! and started again. --reload-now and --reload-report are the deferred
//! reload's halves.
//!
//! A Homebrew install takes `brew update` and `brew upgrade rex-crew`
//! instead of git, then the same steps.
//!
//! --host and --all-hosts run it on other hosts through their crew_update
//! action (and wait for the reload it schedules there); --restart-idle
//! restarts the idle crew members when new skills came in.
//!
//! Every program's output is read as UTF-8 with U+FFFD for what isn't
//! (Python's strict decoding is a traceback: update-git-not-utf8), and a
//! Rex answer of an unexpected shape is "none" where the Python would crash.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use serde_json::{json, Map, Value};

use crate::agents::splitlines;
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::cmd::install_rex::rex_config_path;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{self, strerror, FsError};
use crate::hosts::{host_action, host_short, is_local_host, rex_hosts};
use crate::identity::{identify_block, resolve_project};
use crate::jsonfmt::{self, Shape};
use crate::out;
use crate::paths::{
    dirname, expanduser, home, is_dir, is_file, join, join_all, normpath, realpath, relpath,
    state_home, var, var_set, which,
};
use crate::proc::{self, RunError};
use crate::project::{home_crews, load_project_by_name, load_registry, Project};
use crate::pyrepr::{self, str_repr, strip, truthy};
use crate::relay::ensure_relay;
use crate::relay::{self, RELAY_TERM_WAIT};
use crate::rex::{check_pinned_server, find_rex, first_line, run_rex, Rex, World};
use crate::rows::{member_rows, row_state, QUIET_STATES};
use crate::selfstart::{
    environ, own_stub, package_root, self_command, shlex_quote, update_self, BREW_PREFIXES,
};
use crate::start::{background_tasks, restart_member};
use crate::timefmt::{mono, nap, now_iso, wall};

const USAGE: &str = "usage: rex-crew update [-h] [--check] [--restart-idle] [--all-projects]
                       [--host HOST] [--all-hosts] [--timeout TIMEOUT]
                       [--json]";
const HELP: &str = "update rex-crew's checkout (git pull --ff-only) and apply it: reload Rex,
update the Claude Code plugin's record, check the relays

options:
  -h, --help         show this help message and exit
  --check            only say what would change
  --restart-idle     also restart idle crew members (this project's, or every
                     project's with --all-projects) so they load new skills;
                     never a busy one or the leader
  --all-projects     with --restart-idle: every project on this machine
  --host HOST        update this host instead, through Rex (repeatable;
                     `local` is this machine)
  --all-hosts        update this machine and every host in `rex hosts`
                     ($REX_CREW_HOSTS replaces that list)
  --timeout TIMEOUT  seconds for each other host (default: 240)
  --json
";

/// Seconds each step may take. Inside crew_update (another host asked;
/// rex_crew.lua gives the command 220 s) every step gets less: fetch 60,
/// then plugin_list 30 + 2 x plugin 40 + relays 10 = 180 < 220, and the
/// native build goes to the background (35 is only its budget's share).
#[derive(Clone, Copy)]
struct Limits {
    fetch: f64,
    plugin: f64,
    plugin_list: f64,
    relays: f64,
    native: f64,
    /// One deadline for every brew step (update, outdated, upgrade)...
    brew: f64,
    /// ...of which `brew update` gets at most this.
    brew_update: f64,
}

const UPDATE_LIMITS: Limits = Limits {
    fetch: 120.0,
    plugin: 120.0,
    plugin_list: 60.0,
    relays: 25.0,
    native: 900.0,
    brew: 900.0,
    brew_update: 300.0,
};
const UPDATE_ACTION_LIMITS: Limits = Limits {
    fetch: 60.0,
    plugin: 40.0,
    plugin_list: 30.0,
    relays: 10.0,
    native: 35.0,
    brew: 90.0,
    brew_update: 30.0,
};
/// Seconds left that are worth starting `brew upgrade` with.
const BREW_UPGRADE_MIN: f64 = 10.0;
/// Seconds a deferred reload waits for its action to end.
const UPDATE_RELOAD_DELAY: f64 = 2.0;
/// Seconds for each host when asking which server answers.
const HOST_TIMEOUT: f64 = 3.0;
/// Seconds for a whole update on another host.
const UPDATE_HOST_TIMEOUT: f64 = 240.0;
/// Changed files under these mean new skills for the agents.
const SKILL_DIRS: [&str; 5] = [
    "skills/",
    ".claude-plugin/",
    ".agents/",
    ".codex-plugin/",
    "rex/opencode/",
];
/// The sources a native build is made from, as tests/cli/native.py's
/// stale() reads them (and every rust/src/**.rs).
const NATIVE_SOURCES: [&str; 4] = [
    "bin/rex-crew",
    "rust/build.rs",
    "rust/Cargo.toml",
    "rust/Cargo.lock",
];

type Res = Map<String, Value>;

/// stdin=subprocess.DEVNULL, near enough: an empty stdin, at its end at once.
const NO_INPUT: &[u8] = b"";

/// str(value) as Python prints it in "%s": a string as it is, None, True,
/// False, a number's repr, anything else its repr.
fn py_str(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => pyrepr::repr(other),
    }
}

/// Python's == for JSON values: 1 and 1.0 are equal.
fn py_eq(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => x.as_f64() == y.as_f64(),
        _ => a == b,
    }
}

fn get<'a>(m: &'a Res, key: &str) -> Option<&'a Value> {
    m.get(key)
}

fn get_str<'a>(m: &'a Res, key: &str) -> Option<&'a str> {
    m.get(key).and_then(Value::as_str)
}

fn is_true(m: &Res, key: &str) -> bool {
    m.get(key).is_some_and(truthy)
}

/// The OSError text Python gives for a program that couldn't start:
/// "[Errno 2] No such file or directory: 'PATH'".
fn os_error_text(e: &std::io::Error, path: &str) -> String {
    format!(
        "[Errno {}] {}: {}",
        e.raw_os_error().unwrap_or(0),
        strerror(e),
        str_repr(path)
    )
}

/// "%gs" of a number of seconds, as rex's --timeout takes it.
fn g_seconds(timeout: f64) -> String {
    if timeout.fract() == 0.0 {
        format!("{}s", timeout as i64)
    } else {
        format!("{}s", timeout)
    }
}

/// "%d" of a number of seconds.
fn secs(timeout: f64) -> i64 {
    timeout as i64
}

/// Run argv with stdin from /dev/null in a session of its own.
fn new_session(cmd: &mut Command) {
    // SAFETY: setsid() is async-signal-safe, and nothing else runs between
    // fork and exec.
    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
}

// -- git ------------------------------------------------------------------

/// git in root: (returncode, stdout, stderr), both stripped. It can't
/// prompt: no terminal (its own session, so ssh can't open /dev/tty
/// either), no credential prompt, and ssh in batch mode unless the user
/// configured an ssh command of their own.
fn git(root: &str, argv: &[&str], timeout: f64) -> (i32, String, String) {
    let mut env = environ();
    env.insert("GIT_TERMINAL_PROMPT".into(), "0".into());
    env.insert("LC_ALL".into(), "C".into());
    if var_set("GIT_SSH_COMMAND").is_none() && var_set("GIT_SSH").is_none() {
        let mut cmd = Command::new("git");
        cmd.args(["-C", root, "config", "core.sshCommand"]);
        let own = match proc::run(cmd, Some(NO_INPUT), Duration::from_secs(10)) {
            Ok(out) => strip(&proc::text(&out.stdout)).to_string(),
            Err(_) => String::new(),
        };
        if own.is_empty() {
            env.insert("GIT_SSH_COMMAND".into(), "ssh -o BatchMode=yes".into());
        }
    }
    let mut cmd = Command::new("git");
    cmd.args(["-C", root]).args(argv).env_clear().envs(&env);
    new_session(&mut cmd);
    match proc::run(cmd, Some(NO_INPUT), Duration::from_secs_f64(timeout)) {
        Err(RunError::Os(e)) if e.kind() == std::io::ErrorKind::NotFound => {
            (127, String::new(), "git is not installed".to_string())
        }
        Err(RunError::Os(e)) => (126, String::new(), format!("git: {}", strerror(&e))),
        Err(RunError::Timeout) => (
            124,
            String::new(),
            format!("git {} took over {}s", argv[0], secs(timeout)),
        ),
        Ok(out) => (
            out.returncode(),
            strip(&proc::text(&out.stdout)).to_string(),
            strip(&proc::text(&out.stderr)).to_string(),
        ),
    }
}

/// The VERSION in bin/rex-crew at rev.
fn version_at(root: &str, rev: &str) -> Option<String> {
    let (code, text, _) = git(root, &["show", &format!("{}:bin/rex-crew", rev)], 60.0);
    if code != 0 {
        return None;
    }
    version_in(&text)
}

/// re.search(r'^VERSION = "([^"]+)"', text, re.M): at the start of any
/// line, whatever follows the closing quote.
fn version_in(text: &str) -> Option<String> {
    const START: &str = "VERSION = \"";
    let mut at = 0;
    loop {
        if text[at..].starts_with(START) {
            let rest = &text[at + START.len()..];
            if let Some(end) = rest.find('"').filter(|&e| e > 0) {
                return Some(rest[..end].to_string());
            }
        }
        at += text[at..].find('\n')? + 1;
    }
}

/// What updating the checkout would do: {root, branch, upstream, old, new,
/// ahead, commits, files, old_version, new_version}; Err is why it can't
/// be updated as it is (nothing was changed).
fn plan_update(root: &str, fetch: bool, fetch_timeout: f64) -> std::result::Result<Res, String> {
    let (code, top, _) = git(root, &["rev-parse", "--show-toplevel"], 60.0);
    if code != 0 {
        return Err(format!(
            "{} isn't a git checkout; update rex-crew the way it was installed",
            root
        ));
    }
    if realpath(&top) != realpath(root) {
        return Err(format!(
            "{} is inside the git checkout {}, not one of its own",
            root, top
        ));
    }
    let (code, branch, _) = git(root, &["symbolic-ref", "--short", "-q", "HEAD"], 60.0);
    if code != 0 {
        return Err(format!(
            "{} has no branch checked out (detached HEAD); check one out first",
            root
        ));
    }
    let (code, upstream, _) = git(
        root,
        &["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        60.0,
    );
    if code != 0 {
        return Err(format!(
            "branch {} in {} has no upstream, so there is nothing to pull. Merge main into it \
             by hand (git fetch origin && git merge origin/main), then run `rex-crew update` \
             again to apply it",
            branch, root
        ));
    }
    let (code, dirty, _) = git(
        root,
        &["status", "--porcelain", "--untracked-files=no"],
        60.0,
    );
    if code != 0 || !dirty.is_empty() {
        return Err(format!(
            "{} has uncommitted changes; commit or stash them first:\n{}",
            root,
            if dirty.is_empty() {
                "(git status failed)"
            } else {
                &dirty
            }
        ));
    }
    if fetch {
        let (code, remote, _) = git(
            root,
            &["config", &format!("branch.{}.remote", branch)],
            60.0,
        );
        if code == 0 && !remote.is_empty() && remote != "." {
            let (code, _, err) = git(root, &["fetch", "--quiet", &remote], fetch_timeout);
            if code != 0 {
                return Err(format!("git fetch {} failed: {}", remote, first_line(&err)));
            }
        }
    }
    let (_, old, _) = git(root, &["rev-parse", "HEAD"], 60.0);
    let (_, new, _) = git(root, &["rev-parse", "@{u}"], 60.0);
    let (_, base, _) = git(root, &["merge-base", "HEAD", "@{u}"], 60.0);
    let old_version = version_at(root, "HEAD");
    let mut plan = Res::new();
    plan.insert("root".into(), root.into());
    plan.insert("branch".into(), branch.clone().into());
    plan.insert("upstream".into(), upstream.clone().into());
    plan.insert("old".into(), old.clone().into());
    plan.insert("new".into(), new.clone().into());
    plan.insert("ahead".into(), 0.into());
    plan.insert("commits".into(), json!([]));
    plan.insert("files".into(), json!([]));
    plan.insert("old_version".into(), old_version.clone().into());
    plan.insert("new_version".into(), version_at(root, "@{u}").into());
    if base == new {
        // Nothing new upstream; maybe local commits on top.
        let (_, ahead, _) = git(root, &["rev-list", "--count", "@{u}..HEAD"], 60.0);
        plan.insert("ahead".into(), ahead.parse::<i64>().unwrap_or(0).into());
        plan.insert("new".into(), old.into());
        plan.insert("new_version".into(), old_version.into());
        return Ok(plan);
    }
    if base != old {
        let (_, ahead, _) = git(root, &["rev-list", "--count", "@{u}..HEAD"], 60.0);
        return Err(format!(
            "{} has {} commit(s) that {} doesn't: not a fast-forward. Merge {} by hand, then \
             run `rex-crew update` again to apply it",
            branch,
            if ahead.is_empty() { "some" } else { &ahead },
            upstream,
            upstream
        ));
    }
    let (_, log, _) = git(
        root,
        &["log", "--oneline", "--no-decorate", "HEAD..@{u}"],
        60.0,
    );
    let (_, files, _) = git(root, &["diff", "--name-only", "HEAD", "@{u}"], 60.0);
    plan.insert("commits".into(), splitlines(&log).into());
    plan.insert("files".into(), splitlines(&files).into());
    Ok(plan)
}

// -- which server, and which rex_crew.lua it runs ---------------------------

/// Whether a Rex endpoint (http://127.0.0.1:7000, tcp://[::1]:7000,
/// localhost:7000) names a loopback host, which is always this machine:
/// urlsplit()'s hostname, as Python finds it.
fn is_loopback_endpoint(target: &str) -> bool {
    let url = if target.contains("://") {
        target.to_string()
    } else {
        format!("//{}", target)
    };
    // The scheme: letters first, then letters, digits, + - . up to a colon.
    let mut rest = url.as_str();
    if let Some(colon) = url.find(':') {
        let scheme = &url[..colon];
        if scheme.starts_with(|c: char| c.is_ascii_alphabetic())
            && scheme
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c))
        {
            rest = &url[colon + 1..];
        }
    }
    let Some(after) = rest.strip_prefix("//") else {
        return false;
    };
    let netloc = &after[..after.find(['/', '?', '#']).unwrap_or(after.len())];
    if netloc.contains('[') != netloc.contains(']') {
        return false; // a malformed address, such as "http://["
    }
    let hostport = netloc.rsplit_once('@').map_or(netloc, |(_, h)| h);
    let host = if let Some(inner) = hostport.strip_prefix('[') {
        inner.split(']').next().unwrap_or("")
    } else {
        hostport.split(':').next().unwrap_or("")
    }
    .to_lowercase();
    if host.is_empty() {
        return false;
    }
    if host == "localhost" || host.ends_with(".localhost") {
        return true;
    }
    host.parse::<std::net::IpAddr>()
        .is_ok_and(|ip| ip.is_loopback())
}

/// The host_id of this machine's own server: the one rex reaches without
/// REX_SERVER. --autostart=false: asking must not start a server that
/// wasn't running.
fn own_server_host_id(rex_bin: &str, timeout: f64) -> Option<Value> {
    let t = g_seconds(timeout);
    let mut cmd = Command::new(rex_bin);
    cmd.args(["--autostart=false", "--timeout", &t, "whoami", "--json"])
        .env_remove("REX_SERVER");
    let out = proc::run(cmd, None, Duration::from_secs_f64(timeout + 2.0)).ok()?;
    if out.returncode() != 0 {
        return None;
    }
    let text = proc::text(&out.stdout);
    match jsonfmt::loads(if text.is_empty() { "{}" } else { &text }) {
        Ok(Value::Object(m)) => m.get("host_id").cloned(),
        _ => None,
    }
}

/// Reloading Rex, or reading which rex_crew.lua it runs, is about this
/// machine's server and this checkout. Outside an action (where the pin
/// checks the server), REX_SERVER may name another machine's server, which
/// can have a file at the same path. A unix socket is on this machine; any
/// loopback address too; any other address must answer with the host_id of
/// this machine's own server.
fn check_server_is_local(rex_bin: &str) -> Result<()> {
    if var_set("REX_CREW_SERVER_INSTANCE").is_some() {
        return Ok(()); // check_pinned_server covers it
    }
    let target = var("REX_SERVER").unwrap_or_default();
    let target = strip(&target);
    if target.is_empty()
        || target.starts_with("unix:")
        || target.starts_with('/')
        || is_loopback_endpoint(target)
    {
        return Ok(());
    }
    let there = crate::hosts::server_host_id(rex_bin, None, HOST_TIMEOUT).filter(truthy);
    let here = own_server_host_id(rex_bin, HOST_TIMEOUT).filter(truthy);
    if let (Some(t), Some(h)) = (&there, &here) {
        if t == h {
            return Ok(());
        }
    }
    let why = match (&there, &here) {
        (Some(t), Some(h)) => format!(
            "answers as host {}, not this machine ({})",
            py_str(t),
            py_str(h)
        ),
        (None, _) => "can't be matched to this machine (no answer from it)".to_string(),
        (Some(_), None) => {
            "can't be matched to this machine (no answer from this machine's own server)"
                .to_string()
        }
    };
    Err(crew_err!(
        "REX_SERVER={} {}; skipped, as it may be another machine's Rex. Run it without \
         REX_SERVER, or there with `rex-crew update --host HOST`",
        target,
        why
    ))
}

/// The actions Rex lists (metadata only; nothing runs), or None.
fn rex_actions(rex_bin: &str) -> Option<Vec<Value>> {
    let (code, text, _) = run_rex(rex_bin, &["actions", "--json"], 15.0);
    if code != Some(0) || strip(&text).is_empty() {
        return None;
    }
    actions_of(jsonfmt::loads(&text).ok()?)
}

/// The list in `rex actions --json`'s answer: {"actions": [...]} or a bare list.
fn actions_of(data: Value) -> Option<Vec<Value>> {
    let actions = match data {
        Value::Object(mut m) => match m.remove("actions") {
            Some(a) => a,
            None => Value::Object(m),
        },
        other => other,
    };
    match actions {
        Value::Array(list) => Some(list),
        _ => None,
    }
}

/// The crew_open action, rex-crew's, among them.
fn crew_open(actions: &[Value]) -> Option<&Res> {
    actions
        .iter()
        .filter_map(Value::as_object)
        .find(|a| a.get("name").and_then(Value::as_str) == Some("crew_open"))
}

/// An action's "source" ("path:line"), as text; "" for none (or one that
/// isn't text).
fn action_source(action: &Res) -> &str {
    action.get("source").and_then(Value::as_str).unwrap_or("")
}

/// source without its ":LINE" (re.sub(r":\d+$", "", source), before a
/// final newline too, as Python's $ matches there). Rex writes the line in
/// ASCII digits; Python's \d would take other decimal digits as well.
fn without_line(source: &str) -> String {
    let (body, nl) = match source.strip_suffix('\n') {
        Some(b) => (b, "\n"),
        None => (source, ""),
    };
    let head = body.trim_end_matches(|c: char| c.is_ascii_digit());
    match head.strip_suffix(':') {
        Some(kept) if head.len() < body.len() => format!("{}{}", kept, nl),
        _ => source.to_string(),
    }
}

/// The file an action's source names, or None when it can't be told from
/// here: Rex gives a file below init.lua's folder relative to it. Without
/// any source, this checkout's file.
fn loaded_lua_path(source: &str, root: &str) -> Option<String> {
    let path = without_line(source);
    if path.is_empty() {
        return Some(join_all(&[root, "rex", "rex_crew.lua"]));
    }
    if !path.starts_with('/') {
        let path = join(&dirname(&rex_config_path()), &path);
        return is_file(&path).then_some(path);
    }
    Some(path)
}

/// (fingerprint, path or None) from crew_open's rexcrew-lua:FP@PATH
/// keyword, or None without one. An unreadable file gives "none".
fn parse_lua_mark(keywords: &str) -> Option<(String, Option<String>)> {
    const MARK: &str = "rexcrew-lua:";
    let mut from = 0;
    while let Some(at) = keywords[from..].find(MARK) {
        let start = from + at;
        let word_before = keywords[..start]
            .chars()
            .next_back()
            .is_some_and(|c| c.is_alphanumeric() || c == '_');
        let body_start = start + MARK.len();
        let body: String = keywords[body_start..]
            .chars()
            .take_while(|c| !pyrepr::is_space(*c))
            .collect();
        if !word_before && !body.is_empty() {
            let (fp, where_) = match body.split_once('@') {
                Some((fp, w)) => (fp.to_string(), w),
                None => (body.clone(), ""),
            };
            let path = (!where_.is_empty()).then(|| unquote(where_));
            return Some((fp, path));
        }
        from = body_start;
    }
    None
}

/// urllib.parse.unquote(): %XX as bytes, read as UTF-8 (U+FFFD for what
/// isn't); a % without two hex digits stays as it is.
fn unquote(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let (hi, lo) = (bytes[i + 1], bytes[i + 2]);
            if hi.is_ascii_hexdigit() && lo.is_ascii_hexdigit() {
                let digit = |b: u8| (b as char).to_digit(16).unwrap_or(0) as u8;
                out.push(digit(hi) * 16 + digit(lo));
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Adler-32, as zlib.adler32 gives it.
fn adler32(data: &[u8]) -> u32 {
    let (mut a, mut b) = (1u32, 0u32);
    for chunk in data.chunks(5552) {
        for &x in chunk {
            a += u32::from(x);
            b += a;
        }
        a %= 65521;
        b %= 65521;
    }
    (b << 16) | a
}

/// The fingerprint rex_crew.lua gives itself when Rex loads it, for the
/// file at path; None if it can't be read.
fn lua_fingerprint(path: &str) -> Option<String> {
    let data = std::fs::read(path).ok()?;
    let adler = adler32(&data);
    Some(format!(
        "{:04x}{:04x}-{}",
        adler >> 16,
        adler & 0xffff,
        data.len()
    ))
}

fn staleness(stale: Option<bool>, why: Option<String>) -> Res {
    let mut m = Res::new();
    m.insert("stale".into(), stale.into());
    m.insert("why".into(), why.into());
    m
}

/// Whether Rex runs an older rex_crew.lua than the file on disk: {"stale":
/// true/false/null (can't tell), "why"}. The module names the file it was
/// read from, and that exact file is compared.
fn lua_staleness(rex_bin: &str, root: &str) -> Res {
    if let Err(e) = check_pinned_server(rex_bin).and_then(|()| check_server_is_local(rex_bin)) {
        return staleness(None, Some(e.0));
    }
    let Some(actions) = rex_actions(rex_bin) else {
        return staleness(None, Some("can't list Rex's actions".into()));
    };
    let Some(found) = crew_open(&actions) else {
        return staleness(
            None,
            Some("Rex hasn't loaded rex-crew's actions; run `install.sh --rex`".into()),
        );
    };
    let source = action_source(found);
    let mark = parse_lua_mark(found.get("keywords").and_then(Value::as_str).unwrap_or(""));
    let source_path = loaded_lua_path(source, root);
    let shown = found.get("source").map_or("None".to_string(), py_str);
    let Some((fp, path)) = mark else {
        // A module from before fingerprints. If the file it came from has
        // them now, Rex hasn't loaded the newer file yet; if not, Rex runs a
        // copy that update doesn't refresh (rexd's, say).
        let Some(source_path) = source_path else {
            return staleness(
                None,
                Some(format!(
                    "Rex runs a rex_crew.lua from before this version, from {}, which can't \
                     be found from here",
                    shown
                )),
            );
        };
        return match std::fs::read(&source_path) {
            Err(_) => staleness(None, Some(format!("can't read {}", source_path))),
            Ok(data) if data.windows(11).any(|w| w == b"rexcrew-lua") => staleness(
                Some(true),
                Some("Rex runs a rex_crew.lua from before this version".into()),
            ),
            Ok(_) => staleness(
                None,
                Some(format!(
                    "Rex runs an older copy of rex_crew.lua ({}) that update doesn't refresh",
                    source_path
                )),
            ),
        };
    };
    if fp == "none" {
        return staleness(
            None,
            Some("the rex_crew.lua Rex loaded couldn't read itself".into()),
        );
    }
    // A path relative to the server's working folder can't be placed from here.
    let Some(path) = path.filter(|p| p.starts_with('/')).or(source_path) else {
        return staleness(
            None,
            Some(format!(
                "can't tell which file Rex loaded rex_crew.lua from ({})",
                shown
            )),
        );
    };
    match lua_fingerprint(&path) {
        None => staleness(None, Some(format!("can't read {}", path))),
        Some(disk) if disk != fp => staleness(
            Some(true),
            Some(format!("the rex_crew.lua Rex runs is older than {}", path)),
        ),
        Some(_) => staleness(Some(false), None),
    }
}

/// `rex config reload` here, and where Rex loads rex_crew.lua from: {ok,
/// generation, diagnostics, error, loaded_from, note}.
fn reload_rex(rex_bin: &str, root: &str) -> Res {
    let mut out = Res::new();
    out.insert("ok".into(), false.into());
    out.insert("generation".into(), Value::Null);
    out.insert("diagnostics".into(), json!([]));
    out.insert("error".into(), Value::Null);
    out.insert("loaded_from".into(), Value::Null);
    out.insert("note".into(), Value::Null);
    // Never reload a server nobody asked about.
    if let Err(e) = check_pinned_server(rex_bin).and_then(|()| check_server_is_local(rex_bin)) {
        out.insert("error".into(), e.0.into());
        return out;
    }
    let (code, text, err) = run_rex(rex_bin, &["config", "reload", "--json"], 30.0);
    let data = if strip(&text).is_empty() {
        Value::Object(Res::new())
    } else {
        jsonfmt::loads(&text).unwrap_or_else(|_| Value::Object(Res::new()))
    };
    if let Value::Object(d) = &data {
        out.insert(
            "generation".into(),
            d.get("generation").cloned().unwrap_or(Value::Null),
        );
        if let Some(diags) = d.get("diagnostics").filter(|v| truthy(v)) {
            out.insert("diagnostics".into(), diags.clone());
        }
    }
    out.insert("ok".into(), (code == Some(0)).into());
    if code != Some(0) && !is_true(&out, "diagnostics") {
        let first = first_line(&err);
        out.insert(
            "error".into(),
            if first.is_empty() {
                format!(
                    "rex config reload exited {}",
                    code.map_or("None".to_string(), |c| c.to_string())
                )
            } else {
                first.to_string()
            }
            .into(),
        );
    }
    let (code, text, _) = run_rex(rex_bin, &["actions", "--json"], 15.0);
    let actions = if code == Some(0) && !strip(&text).is_empty() {
        jsonfmt::loads(&text).ok().and_then(actions_of)
    } else {
        None
    };
    if let Some(actions) = actions {
        match crew_open(&actions) {
            None => {
                out.insert(
                    "note".into(),
                    "Rex hasn't loaded rex-crew's actions; run `install.sh --rex`".into(),
                );
            }
            Some(found) => {
                let path = without_line(action_source(found));
                if !path.is_empty() {
                    out.insert("loaded_from".into(), path.clone().into());
                    let mine = join_all(&[&realpath(root), "rex", "rex_crew.lua"]);
                    // Rex gives a file below the config's folder relative to it.
                    let same = if path.starts_with('/') {
                        realpath(&path) == mine
                    } else {
                        mine.ends_with(&format!("/{}", normpath(&path)))
                    };
                    if !same {
                        out.insert(
                            "note".into(),
                            format!(
                                "Rex loads rex-crew from {}, not from this checkout; update \
                                 that copy (rexd?) too",
                                path
                            )
                            .into(),
                        );
                    }
                }
            }
        }
    }
    out
}

fn notes_push(res: &mut Res, note: String) {
    if let Some(Value::Array(notes)) = res.get_mut("notes") {
        notes.push(note.into());
    }
}

/// Nothing to pull, but the checkout may have changed by other means (a
/// commit, a pull by hand, a branch switch): reload Rex when it runs an
/// older rex_crew.lua than the one on disk. Only then: a reload cancels any
/// action running on that server and runs init.lua again.
fn apply_stale_lua(
    res: &mut Res,
    rex_bin: &str,
    root: &str,
    check: bool,
    reload_later: bool,
) -> Result<()> {
    let st = lua_staleness(rex_bin, root);
    res.insert("lua".into(), Value::Object(st.clone()));
    let why = get_str(&st, "why").unwrap_or("None").to_string();
    let stale = get(&st, "stale").and_then(Value::as_bool);
    if stale.is_none() {
        notes_push(
            res,
            format!(
                "couldn't tell whether Rex runs the current rex_crew.lua: {}",
                why
            ),
        );
    }
    if stale != Some(true) {
        return Ok(());
    }
    if check {
        notes_push(res, format!("would reload Rex: {}", why));
    } else if reload_later {
        schedule_reload()?;
        res.insert("reload".into(), json!({"scheduled": true, "why": why}));
    } else {
        let mut rl = reload_rex(rex_bin, root);
        rl.insert("why".into(), why.into());
        res.insert("reload".into(), Value::Object(rl));
    }
    Ok(())
}

fn reload_state_path() -> String {
    join(&state_home(), "update-reload.json")
}

/// Reload Rex's config from a detached process once the action that runs
/// this update has ended: a reload cancels a running action. It keeps the
/// pinned instance id on purpose: it lives two seconds, and if Rex
/// restarted meanwhile it must not reload whichever server answers now.
fn schedule_reload() -> Result<()> {
    fsx::makedirs_named(&state_home())?;
    fsx::write_json(
        &reload_state_path(),
        &json!({"scheduled_at": wall(), "done": false}),
    )?;
    let argv = self_command(&["update", "--reload-now"]);
    let null = OpenOptions::new()
        .write(true)
        .open("/dev/null")
        .map_err(|err| FsError {
            path: "/dev/null".into(),
            err,
        })?;
    proc::detach(&argv, None, &environ(), &null).map_err(|err| FsError {
        path: argv[0].clone(),
        err,
    })?;
    Ok(())
}

/// --reload-now: the detached half of schedule_reload().
fn deferred_reload() -> Result<()> {
    nap(UPDATE_RELOAD_DELAY);
    let result = match find_rex() {
        Ok(bin) => reload_rex(&bin, &package_root()),
        Err(e) => {
            let mut m = Res::new();
            m.insert("ok".into(), false.into());
            m.insert("error".into(), e.0.into());
            m.insert("diagnostics".into(), json!([]));
            m
        }
    };
    let path = reload_state_path();
    let mut state = match fsx::read_json(&path)? {
        Some(Value::Object(m)) => m,
        _ => Res::new(),
    };
    for (k, v) in result {
        state.insert(k, v);
    }
    state.insert("done".into(), true.into());
    state.insert("done_at".into(), wall().into());
    fsx::write_json(&path, &Value::Object(state))?;
    Ok(())
}

// -- the native build -------------------------------------------------------

/// The checkout's native build, libexec/rex-crew-native.
fn checkout_native(root: &str) -> String {
    join_all(&[root, "libexec", "rex-crew-native"])
}

fn lexists(path: &str) -> bool {
    std::fs::symlink_metadata(path).is_ok()
}

fn mtime(path: &str) -> Option<f64> {
    let modified = std::fs::metadata(path).ok()?.modified().ok()?;
    let since = modified.duration_since(std::time::UNIX_EPOCH).ok()?;
    Some(since.as_secs_f64())
}

/// os.walk(folder) in sorted order: its .rs files, top folder first.
fn rust_sources(folder: &str, found: &mut Vec<String>) {
    let Ok(entries) = std::fs::read_dir(folder) else {
        return;
    };
    let mut names: Vec<(String, bool)> = entries
        .flatten()
        .filter_map(|e| {
            let name = e.file_name().into_string().ok()?;
            let dir = std::fs::metadata(e.path()).is_ok_and(|m| m.is_dir());
            let link = e.file_type().is_ok_and(|t| t.is_symlink());
            Some((name, dir && !link))
        })
        .collect();
    names.sort();
    for (name, dir) in &names {
        if !dir && name.ends_with(".rs") {
            found.push(join(folder, name));
        }
    }
    for (name, dir) in &names {
        if *dir {
            rust_sources(&join(folder, name), found);
        }
    }
}

/// Why the checkout's native build must be built again, or None. A
/// checkout without one gets one when it has rust/install-native (every
/// release since the port does): from 0.6.0 every command runs natively
/// (rust-port.md 6.1, phase 8), so a checkout needs cargo.
fn native_stale(root: &str, files: &[String], version: Option<&str>) -> Option<String> {
    let path = checkout_native(root);
    if !lexists(&path) {
        return is_file(&join_all(&[root, "rust", "install-native"]))
            .then(|| "it was missing".to_string());
    }
    if files.iter().any(|f| f.starts_with("rust/")) {
        return Some("the update changed rust/".into());
    }
    let built = mtime(&path);
    let mut sources: Vec<String> = NATIVE_SOURCES.iter().map(|rel| join(root, rel)).collect();
    rust_sources(&join_all(&[root, "rust", "src"]), &mut sources);
    if let Some(built) = built {
        for src in &sources {
            if mtime(src).is_some_and(|m| m > built) {
                return Some(format!("it was older than {}", relpath(src, root)));
            }
        }
    }
    let version = version?; // the stub's VERSION; none read, no telling
    let mut cmd = Command::new(&path);
    cmd.arg("version");
    let have = match proc::run(cmd, Some(NO_INPUT), Duration::from_secs(10)) {
        Ok(out) if out.returncode() == 0 => strip(&proc::text(&out.stdout)).to_string(),
        _ => String::new(),
    };
    let want = format!("rex-crew {}", version);
    (have != want).then(|| {
        format!(
            "it reported {}, not {}",
            if have.is_empty() { "nothing" } else { &have },
            want
        )
    })
}

/// The environment rust/install-native runs in: Rex's action environment
/// has a short PATH, so cargo's own folder is added when PATH has none.
fn native_build_env() -> BTreeMap<OsString, OsString> {
    let mut env = environ();
    let cargo_home = expanduser("~/.cargo/bin");
    if which("cargo").is_none() && is_dir(&cargo_home) {
        let path = var("PATH").unwrap_or_default();
        env.insert("PATH".into(), format!("{}:{}", cargo_home, path).into());
    }
    env
}

/// A stale or failed build never takes a working one away: the stub has no
/// Python to fall back on (rust-port.md 6.1, phase 8), and an old build
/// runs a newer stub's commands. Only rust/install-native's rename replaces
/// it. Fills out's "kept" with the build that stays in use, when there is
/// one.
fn keep_native(root: &str, mut out: Res) -> Res {
    let path = checkout_native(root);
    if lexists(&path) {
        out.insert("kept".into(), path.into());
    }
    out
}

/// A finished run: its returncode, stdout and stderr.
type GroupRan = (i32, Vec<u8>, Vec<u8>);

/// What a program in a process group of its own printed, or None when the
/// timeout ended the whole group (SIGTERM, then SIGKILL): cargo and rustc,
/// which would otherwise outlive the script and hold the build folder's
/// lock. Err when it couldn't start.
fn run_in_group(
    program: &str,
    cwd: &str,
    env: &BTreeMap<OsString, OsString>,
    timeout: f64,
) -> std::io::Result<Option<GroupRan>> {
    let mut cmd = Command::new(program);
    cmd.current_dir(cwd)
        .env_clear()
        .envs(env)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    new_session(&mut cmd);
    let mut child = cmd.spawn()?;
    let pid = child.id() as libc::pid_t;
    let drain = |pipe: Option<Box<dyn Read + Send>>| {
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let mut buf = Vec::new();
            if let Some(mut p) = pipe {
                let _ = p.read_to_end(&mut buf);
            }
            let _ = tx.send(buf);
        });
        rx
    };
    let out_rx = drain(
        child
            .stdout
            .take()
            .map(|p| Box::new(p) as Box<dyn Read + Send>),
    );
    let err_rx = drain(
        child
            .stderr
            .take()
            .map(|p| Box::new(p) as Box<dyn Read + Send>),
    );
    let (tx, done) = mpsc::channel();
    thread::spawn(move || {
        let _ = tx.send(child.wait());
    });
    let deadline = std::time::Instant::now() + Duration::from_secs_f64(timeout);
    let left = || deadline.saturating_duration_since(std::time::Instant::now());
    // The pipes close only when every process holding them has ended: the
    // script and whatever it started (cargo, rustc).
    let mut out = None;
    let mut err = None;
    let mut closed = |wait: Duration| {
        let until = std::time::Instant::now() + wait;
        let left = || until.saturating_duration_since(std::time::Instant::now());
        if out.is_none() {
            out = out_rx.recv_timeout(left()).ok();
        }
        if out.is_some() && err.is_none() {
            err = err_rx.recv_timeout(left()).ok();
        }
        out.is_some() && err.is_some()
    };
    match done.recv_timeout(left()) {
        Ok(Ok(status)) if closed(left()) => {
            use std::os::unix::process::ExitStatusExt;
            let code = status
                .code()
                .unwrap_or_else(|| -status.signal().unwrap_or(0));
            return Ok(Some((
                code,
                out.unwrap_or_default(),
                err.unwrap_or_default(),
            )));
        }
        Ok(Err(e)) => return Err(e),
        // The deadline, or its pipes outlived it: something it started runs on.
        _ => {}
    }
    for sig in [libc::SIGTERM, libc::SIGKILL] {
        // SAFETY: killpg only sends a signal to the group this child leads.
        unsafe {
            libc::killpg(pid, sig);
        }
        if closed(Duration::from_secs(10)) {
            break;
        }
    }
    Ok(None)
}

/// rust/install-native in the checkout (cargo build, the version check,
/// libexec/rex-crew-native replaced by rename). {"built": true, "why"}, or
/// {"why", "error": its first error line, "kept"}: the old build stays in
/// use (keep_native) and the next update tries again.
fn build_native(root: &str, why: &str, timeout: f64) -> Res {
    let mut failed = Res::new();
    failed.insert("why".into(), why.into());
    let script = join_all(&[root, "rust", "install-native"]);
    let (code, out, err) = match run_in_group(&script, root, &native_build_env(), timeout) {
        Err(e) => {
            failed.insert("error".into(), os_error_text(&e, &script).into());
            return keep_native(root, failed);
        }
        Ok(None) => {
            failed.insert(
                "error".into(),
                format!("no build within {}s", secs(timeout)).into(),
            );
            return keep_native(root, failed);
        }
        Ok(Some(ran)) => ran,
    };
    if code == 0 {
        let _ = std::fs::remove_file(format!("{}.wanted", checkout_native(root)));
        return json!({"built": true, "why": why})
            .as_object()
            .cloned()
            .unwrap_or_default();
    }
    let mut both = err;
    both.extend_from_slice(&out);
    let text = proc::text(&both);
    let lines: Vec<&str> = splitlines(&text)
        .into_iter()
        .map(strip)
        .filter(|l| !l.is_empty())
        .collect();
    let error = lines
        .iter()
        .find(|l| l.starts_with("error") || l.contains("install-native:"))
        .or(lines.last())
        .map_or(format!("exit status {}", code), |l| l.to_string());
    failed.insert("error".into(), error.into());
    keep_native(root, failed)
}

fn native_build_log() -> String {
    join(&state_home(), "native-build.log")
}

/// For a Rex action, which can't wait for cargo: rust/install-native runs
/// detached, its output in native-build.log, while the old build stays in
/// use. It installs by rename when done and then removes any .wanted
/// marker (older updates left one where they removed a stale build); if it
/// fails, the old build stays and the next update, finding it still stale,
/// builds it again.
fn build_native_later(root: &str, why: &str) -> Res {
    let mut out = Res::new();
    out.insert("why".into(), why.into());
    out.insert("background".into(), true.into());
    out.insert("log".into(), native_build_log().into());
    let mut out = keep_native(root, out);
    let script = "\"$1/rust/install-native\" && rm -f \"$1/libexec/rex-crew-native.wanted\"";
    let argv: Vec<String> = ["/bin/sh", "-c", script, "sh", root]
        .iter()
        .map(|s| s.to_string())
        .collect();
    // Each failure names its file, as the Python's str(OSError) does.
    let named = |path: String| move |e: std::io::Error| os_error_text(&e, &path);
    let started = fsx::makedirs(std::path::Path::new(&state_home()))
        .map_err(named(state_home()))
        .and_then(|()| File::create(native_build_log()).map_err(named(native_build_log())))
        .and_then(|log| {
            proc::detach(&argv, Some(root), &native_build_env(), &log)
                .map_err(named("/bin/sh".to_string()))
        });
    if let Err(text) = started {
        out.insert("background".into(), false.into());
        out.insert("error".into(), text.into());
    }
    out
}

/// Build the checkout's native side again when it is stale.
fn native_step(
    res: &mut Res,
    root: &str,
    files: &[String],
    version: Option<&str>,
    check: bool,
    limits: Limits,
    reload_later: bool,
) {
    let Some(why) = native_stale(root, files, version) else {
        return;
    };
    let native = if check {
        json!({"would_build": true, "why": why})
            .as_object()
            .cloned()
            .unwrap_or_default()
    } else if reload_later {
        build_native_later(root, &why)
    } else {
        build_native(root, &why, limits.native)
    };
    res.insert("native".into(), Value::Object(native));
}

// -- Claude Code's plugin record ---------------------------------------------

/// The version in root's .claude-plugin/plugin.json, or VERSION.
fn plugin_manifest_version(root: &str) -> Result<String> {
    let data = fsx::read_json(&join_all(&[root, ".claude-plugin", "plugin.json"]))?;
    Ok(data
        .as_ref()
        .and_then(|d| d.get("version"))
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .map_or_else(|| crate::VERSION.to_string(), str::to_string))
}

/// subprocess.run(argv, capture_output=True, timeout): (code, out, err), or
/// the text of the exception it raised.
fn run_program(
    argv: &[String],
    timeout: f64,
) -> std::result::Result<(i32, String, String), String> {
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]);
    match proc::run(cmd, Some(NO_INPUT), Duration::from_secs_f64(timeout)) {
        Ok(out) => Ok((
            out.returncode(),
            proc::text(&out.stdout),
            proc::text(&out.stderr),
        )),
        Err(RunError::Os(e)) => Err(os_error_text(&e, &argv[0])),
        Err(RunError::Timeout) => Err(format!(
            "Command '[{}]' timed out after {} seconds",
            argv.iter()
                .map(|a| str_repr(a))
                .collect::<Vec<_>>()
                .join(", "),
            pyrepr::float_py(timeout).trim_end_matches(".0")
        )),
    }
}

/// Bring Claude Code's record of the rex-crew plugin in step with this
/// checkout: {installed, id, version, folder, updated, note}. if_stale
/// (nothing new came in): a copy is updated only when its recorded version
/// isn't the one in root's plugin manifest.
fn claude_plugin_step(root: &str, check: bool, limits: Limits, if_stale: bool) -> Result<Res> {
    let mut res = Res::new();
    let Some(claude) = which("claude") else {
        res.insert("installed".into(), false.into());
        return Ok(res);
    };
    let listed = run_program(
        &[
            claude.clone(),
            "plugin".into(),
            "list".into(),
            "--json".into(),
        ],
        limits.plugin_list,
    );
    let entries = match listed {
        Ok((0, out, _)) if !strip(&out).is_empty() => jsonfmt::loads(&out).ok(),
        _ => None,
    };
    let entries = match entries {
        Some(Value::Object(m)) => m
            .get("installed")
            .filter(|v| truthy(v))
            .or_else(|| m.get("plugins"))
            .cloned(),
        other => other,
    };
    let Some(Value::Array(entries)) = entries else {
        res.insert("installed".into(), Value::Null);
        res.insert(
            "note".into(),
            "couldn't read `claude plugin list --json`".into(),
        );
        return Ok(res);
    };
    let Some(e) = entries.iter().filter_map(Value::as_object).find(|e| {
        e.get("id")
            .and_then(Value::as_str)
            .is_some_and(|id| id.starts_with("rex-crew@"))
    }) else {
        res.insert("installed".into(), false.into());
        return Ok(res);
    };
    let id = get_str(e, "id").unwrap_or_default().to_string();
    let folder = match e.get("readFromFolder") {
        Some(Value::String(f)) if !f.is_empty() => Some(f.as_str()),
        Some(other) if truthy(other) => {
            // Neither a folder nor none: read as a list it can't use.
            res.insert("installed".into(), Value::Null);
            res.insert(
                "note".into(),
                "couldn't read `claude plugin list --json`".into(),
            );
            return Ok(res);
        }
        _ => None,
    };
    res.insert("installed".into(), true.into());
    res.insert("id".into(), id.clone().into());
    res.insert(
        "version".into(),
        e.get("version").cloned().unwrap_or(Value::Null),
    );
    res.insert(
        "folder".into(),
        e.get("readFromFolder").cloned().unwrap_or(Value::Null),
    );
    res.insert("updated".into(), false.into());
    res.insert("note".into(), Value::Null);
    if let Some(folder) = folder {
        if realpath(folder) != realpath(root) {
            res.insert(
                "note".into(),
                format!(
                    "Claude Code reads rex-crew from {}, not this checkout",
                    folder
                )
                .into(),
            );
            return Ok(res);
        }
        let fv = e.get("folderVersion").unwrap_or(&Value::Null);
        if fv.is_null() || py_eq(fv, e.get("version").unwrap_or(&Value::Null)) {
            return Ok(res); // read from here, and its recorded version is current
        }
    }
    if if_stale
        && folder.is_none()
        && e.get("version").and_then(Value::as_str) == Some(&plugin_manifest_version(root)?)
    {
        return Ok(res);
    }
    if check {
        res.insert(
            "note".into(),
            format!("would run `claude plugin update {}`", id).into(),
        );
        return Ok(res);
    }
    let mut calls: Vec<Vec<String>> = Vec::new();
    if folder.is_none() {
        let market = id.split_once('@').map_or("", |(_, m)| m);
        calls.push(vec![
            claude.clone(),
            "plugin".into(),
            "marketplace".into(),
            "update".into(),
            market.into(),
        ]);
    }
    calls.push(vec![claude, "plugin".into(), "update".into(), id]);
    for argv in &calls {
        let what = argv[1..].join(" ");
        match run_program(argv, limits.plugin) {
            Err(err) => {
                res.insert("note".into(), format!("`{}` failed: {}", what, err).into());
                return Ok(res);
            }
            Ok((code, out, err)) if code != 0 => {
                let text = if err.is_empty() { out } else { err };
                res.insert(
                    "note".into(),
                    format!("`{}` failed: {}", what, first_line(&text)).into(),
                );
                return Ok(res);
            }
            Ok(_) => {}
        }
    }
    res.insert("updated".into(), true.into());
    let version = match e.get("folderVersion").filter(|v| truthy(v)) {
        Some(v) => v.clone(),
        None => plugin_manifest_version(root)?.into(),
    };
    res.insert("version".into(), version);
    Ok(res)
}

// -- relays ----------------------------------------------------------------

// -- a Homebrew install ---------------------------------------------------------

/// A Homebrew install of rex-crew: PREFIX/Cellar/rex-crew/VERSION/bin/rex-crew.
/// bin and share are opt/rex-crew's (which outlive `brew upgrade`) when
/// opt has the formula's share folder, else the keg's own.
struct Keg {
    prefix: String,
    version: String,
    bin: String,
    share: String,
}

/// brew_keg(script): the install script is in, or None for a git checkout.
fn brew_keg(script: &str) -> Option<Keg> {
    let rest = script.strip_suffix("/bin/rex-crew")?;
    let (head, version) = rest.rsplit_once('/')?;
    let prefix = head.strip_suffix("/Cellar/rex-crew")?;
    if prefix.is_empty() || version.is_empty() {
        return None;
    }
    let keg = rest.to_string();
    let opt = join_all(&[prefix, "opt", "rex-crew"]);
    let base = if is_dir(&join_all(&[&opt, "share", "rex-crew"])) {
        opt
    } else {
        keg
    };
    Some(Keg {
        prefix: prefix.to_string(),
        version: version.to_string(),
        bin: join_all(&[&base, "bin", "rex-crew"]),
        share: join_all(&[&base, "share", "rex-crew"]),
    })
}

/// brew: the prefix's own when it runs, else the one on PATH.
fn brew_command(keg: &Keg) -> Option<String> {
    let own = join_all(&[&keg.prefix, "bin", "brew"]);
    if crate::paths::is_executable(&own) {
        Some(own)
    } else {
        which("brew")
    }
}

/// (exit code or None, stdout, stderr) of a brew command that can't prompt.
fn run_brew(brew_bin: &str, argv: &[&str], timeout: f64) -> (Option<i32>, String, String) {
    let mut cmd = Command::new(brew_bin);
    cmd.args(argv)
        .env("HOMEBREW_NO_AUTO_UPDATE", "1")
        .env("HOMEBREW_NO_ENV_HINTS", "1")
        .env("NONINTERACTIVE", "1");
    match proc::run(cmd, Some(NO_INPUT), Duration::from_secs_f64(timeout)) {
        Ok(out) => (
            Some(out.returncode()),
            proc::text(&out.stdout),
            proc::text(&out.stderr),
        ),
        Err(RunError::Timeout) => (
            None,
            String::new(),
            format!("no answer within {}s", secs(timeout)),
        ),
        Err(RunError::Os(e)) => (None, String::new(), os_error_text(&e, brew_bin)),
    }
}

fn code_text(code: Option<i32>) -> String {
    code.map_or("None".to_string(), |c| c.to_string())
}

/// (installed, newest) when Homebrew has a newer rex-crew, else None; Err
/// (why it can't be told) when brew can't tell.
fn brew_outdated(
    brew_bin: &str,
    timeout: f64,
) -> std::result::Result<Option<(Value, Value)>, String> {
    let (code, out, err) = run_brew(brew_bin, &["outdated", "--json=v2", "rex-crew"], timeout);
    let data = if strip(&out).is_empty() {
        None
    } else {
        jsonfmt::loads(&out).ok()
    };
    let Some(Value::Object(data)) = data else {
        let first = first_line(&err);
        return Err(format!(
            "`brew outdated rex-crew` failed: {}",
            if first.is_empty() {
                format!("exit status {}", code_text(code))
            } else {
                first.to_string()
            }
        ));
    };
    // A brew answer of another shape is refused, never read as "up to date":
    // a format change mustn't hide an upgrade (the Python crashes on it).
    let not_understood = || "`brew outdated rex-crew`'s answer isn't understood".to_string();
    let formulae = match data.get("formulae") {
        Some(Value::Array(list)) => list.as_slice(),
        Some(other) if truthy(other) => return Err(not_understood()),
        _ => &[],
    };
    for f in formulae {
        let Some(f) = f.as_object() else {
            return Err(not_understood());
        };
        let named = f
            .get("name")
            .and_then(Value::as_str)
            .is_some_and(|n| n == "rex-crew" || n.ends_with("/rex-crew"));
        if !named {
            continue;
        }
        let installed = match f.get("installed_versions") {
            Some(Value::Array(list)) if !list.is_empty() => list[list.len() - 1].clone(),
            Some(Value::String(v)) if !v.is_empty() => Value::String(v.clone()),
            _ => "?".into(),
        };
        let current = f
            .get("current_version")
            .filter(|v| truthy(v))
            .cloned()
            .unwrap_or_else(|| "?".into());
        return Ok(Some((installed, current)));
    }
    Ok(None)
}

/// A digest of the files under root/parts (skills, plugin manifests), to
/// tell whether an upgrade changed them: os.walk's order, files sorted, and
/// each one's path from root, a NUL, then its bytes.
fn tree_digest(root: &str) -> String {
    fn walk(folder: &str, root: &str, h: &mut sha1_smol::Sha1) {
        let Ok(entries) = std::fs::read_dir(folder) else {
            return;
        };
        let mut names: Vec<(String, bool, bool)> = entries
            .flatten()
            .filter_map(|e| {
                let name = e.file_name().into_string().ok()?;
                let dir = std::fs::metadata(e.path()).is_ok_and(|m| m.is_dir());
                let link = e.file_type().is_ok_and(|t| t.is_symlink());
                Some((name, dir, link))
            })
            .collect();
        names.sort();
        for (name, dir, _) in &names {
            if !dir {
                let path = join(folder, name);
                h.update(relpath(&path, root).as_bytes());
                h.update(b"\0");
                if let Ok(data) = std::fs::read(&path) {
                    h.update(&data);
                }
            }
        }
        for (name, dir, link) in &names {
            if *dir && !link {
                walk(&join(folder, name), root, h);
            }
        }
    }
    let mut h = sha1_smol::Sha1::new();
    for part in SKILL_DIRS {
        walk(&join(root, part.trim_end_matches('/')), root, &mut h);
    }
    h.digest().to_string()
}

/// A rex-crew earlier on PATH than Homebrew's (install.sh's ~/.local/bin
/// link to a checkout, say), as (path, what it points at), or None.
fn shadowing_link(keg: &Keg) -> Option<(String, String)> {
    let brew_bin_dir = join(&keg.prefix, "bin");
    let path = var("PATH").unwrap_or_default();
    for d in path.split(':') {
        if d.is_empty() || format!("{}/", d).contains("/.claude/plugins/") {
            continue;
        }
        let cand = join(d, "rex-crew");
        if !(is_file(&cand) && crate::paths::is_executable(&cand)) {
            continue;
        }
        if realpath(d) == realpath(&brew_bin_dir) || brew_keg(&realpath(&cand)).is_some() {
            return None; // Homebrew's comes first
        }
        let target = realpath(&cand);
        return Some((cand, target));
    }
    None
}

fn shadow_note(keg: &Keg) -> Option<String> {
    let (path, target) = shadowing_link(keg)?;
    let is_link = std::fs::symlink_metadata(&path).is_ok_and(|m| m.file_type().is_symlink());
    Some(format!(
        "{} ({}) comes before Homebrew's rex-crew on PATH, so shells and agents run that one; \
         remove it to use Homebrew's: `rm {}`{}",
        home_short(&path),
        home_short(&target),
        shlex_quote(&path),
        if is_link {
            " (or `install.sh --uninstall` in that checkout, which also removes its skill \
             links and plugin)"
        } else {
            ""
        }
    ))
}

/// `rex-crew update` for a Homebrew install: brew update, brew upgrade
/// rex-crew, then the same steps as after a git update.
fn update_brew(
    keg: &Keg,
    check: bool,
    reload_later: bool,
    restart: Option<&Restart>,
) -> Result<Res> {
    let limits = if reload_later {
        UPDATE_ACTION_LIMITS
    } else {
        UPDATE_LIMITS
    };
    let root = keg.share.clone();
    let mut res = Res::new();
    res.insert("host".into(), Value::Null);
    res.insert("root".into(), root.clone().into());
    res.insert("install".into(), "homebrew".into());
    res.insert("status".into(), Value::Null);
    res.insert("reason".into(), Value::Null);
    res.insert("needs".into(), json!([]));
    res.insert("notes".into(), json!([]));
    res.insert("old_version".into(), keg.version.clone().into());
    res.insert("new_version".into(), keg.version.clone().into());
    if let Some(note) = shadow_note(keg) {
        notes_push(&mut res, note);
    }
    let Some(brew_bin) = brew_command(keg) else {
        res.insert("status".into(), "refused".into());
        res.insert(
            "reason".into(),
            "rex-crew came from Homebrew, but `brew` isn't found".into(),
        );
        return Ok(res);
    };
    let deadline = mono() + limits.brew;
    let left = || ((deadline - mono()) as i64).max(1) as f64;
    let (code, _, err) = run_brew(
        &brew_bin,
        &["update", "--quiet"],
        limits.brew_update.min(left()),
    );
    if code != Some(0) {
        let first = first_line(&err);
        notes_push(
            &mut res,
            format!(
                "`brew update` failed ({}); checked against what Homebrew already knew",
                if first.is_empty() {
                    format!("exit status {}", code_text(code))
                } else {
                    first.to_string()
                }
            ),
        );
    }
    let newer = match brew_outdated(&brew_bin, left()) {
        Ok(newer) => newer,
        Err(reason) => {
            res.insert("status".into(), "refused".into());
            res.insert("reason".into(), reason.into());
            return Ok(res);
        }
    };
    let Some((installed, newest)) = newer else {
        res.insert("status".into(), "up to date".into());
        // Nothing new, but the plugin's record may still lag. Before the
        // reload: scheduled, it must come last.
        let cp = claude_plugin_step(&root, check, limits, true)?;
        res.insert("claude_plugin".into(), Value::Object(cp));
        if let Ok(rex_bin) = find_rex() {
            apply_stale_lua(&mut res, &rex_bin, &root, check, reload_later)?;
        }
        return Ok(res);
    };
    res.insert("old_version".into(), installed);
    res.insert("new_version".into(), newest);
    if check {
        res.insert("status".into(), "would update".into());
        return Ok(res);
    }
    if reload_later {
        // The formula builds the native part with cargo: a minute or more,
        // past what a Rex action waits (90 s for brew). Killed mid-build,
        // brew leaves the old keg unlinked, so no rex-crew on PATH.
        res.insert("status".into(), "failed".into());
        res.insert(
            "reason".into(),
            "the new version builds from source (a minute or more), longer than a Rex action \
             waits; run `rex-crew update` in a terminal on that Mac"
                .into(),
        );
        return Ok(res);
    }
    if deadline - mono() < BREW_UPGRADE_MIN {
        res.insert("status".into(), "failed".into());
        res.insert(
            "reason".into(),
            format!(
                "brew took the time there was ({}s) before `brew upgrade rex-crew`; run \
                 `rex-crew update` there",
                secs(limits.brew)
            )
            .into(),
        );
        return Ok(res);
    }
    let since = now_iso();
    let skills_before = tree_digest(&root);
    let (code, out, err) = run_brew(&brew_bin, &["upgrade", "rex-crew"], left());
    if code != Some(0) {
        let why = [first_line(&err), first_line(&out)]
            .into_iter()
            .find(|l| !l.is_empty())
            .map_or_else(
                || format!("exit status {}", code_text(code)),
                str::to_string,
            );
        res.insert("status".into(), "failed".into());
        res.insert(
            "reason".into(),
            format!("`brew upgrade rex-crew` failed: {}", why).into(),
        );
        return Ok(res);
    }
    res.insert("status".into(), "updated".into());
    if let Some(now) = brew_keg(&realpath(&keg.bin)) {
        res.insert("new_version".into(), now.version.into());
    }
    let new_skills = tree_digest(&root) != skills_before;
    after_update(
        &mut res,
        &root,
        true,
        new_skills,
        &since,
        limits,
        reload_later,
        restart,
    )?;
    Ok(res)
}

/// Every project on this machine that can be loaded, by name.
fn known_projects() -> Result<Vec<Project>> {
    let mut names: Vec<String> = load_registry()?.keys().cloned().collect();
    names.extend(home_crews().into_keys());
    names.sort();
    names.dedup();
    Ok(names
        .iter()
        .filter_map(|n| load_project_by_name(n).ok())
        .collect())
}

/// Read the relays' logs for their restart on the new code (since: an ISO
/// time): [{project, status, line}] with status "restarted", "rejected"
/// (the new code didn't load; the old relay runs on), "unconfirmed"
/// (nothing logged in time) or "not running".
fn relay_restarts(projects: &[Project], since: &str, wait: f64) -> Vec<Value> {
    let mut out: Vec<(String, Value)> = Vec::new();
    let mut waiting: Vec<(String, String)> = Vec::new();
    for project in projects {
        if !relay::relay_running(project).unwrap_or(false) {
            out.push((
                project.name.clone(),
                json!({"project": project.name, "status": "not running", "line": null}),
            ));
            continue;
        }
        waiting.push((project.name.clone(), relay::relay_log_path(project)));
    }
    let deadline = mono() + wait;
    loop {
        waiting.retain(|(name, path)| {
            let mut data = Vec::new();
            let _ = File::open(path).and_then(|mut f| f.read_to_end(&mut data));
            let text = String::from_utf8_lossy(&data);
            let lines = splitlines(&text);
            let tail = &lines[lines.len().saturating_sub(200)..];
            for line in tail {
                let stamp: String = line.chars().take(20).collect();
                if stamp.as_str() < since {
                    continue;
                }
                let status = if line.contains("changed on disk; restarting") {
                    "restarted"
                } else if line.contains("doesn't load") {
                    "rejected"
                } else {
                    continue;
                };
                out.push((
                    name.clone(),
                    json!({"project": name, "status": status, "line": line}),
                ));
                return false;
            }
            true
        });
        if waiting.is_empty() || mono() >= deadline {
            break;
        }
        nap(1.0);
    }
    for (name, _) in waiting {
        out.push((
            name.clone(),
            json!({"project": name, "status": "unconfirmed", "line": null}),
        ));
    }
    out.sort_by(|a, b| a.0.cmp(&b.0));
    out.into_iter().map(|(_, v)| v).collect()
}

/// stop_stuck_relay, then ensure_relay, for every project with one; what
/// happened to each ([] when none was stuck). Every update but --check.
fn restart_stuck_relays(projects: Vec<Project>) -> Vec<Value> {
    let mut out = Vec::new();
    for mut project in projects {
        let status = match relay::relay_running(&project) {
            Err(e) => format!(
                "left running: {}",
                os_error_text(&e, &relay::relay_lock_path(&project))
            ),
            Ok(false) => continue,
            Ok(true) => match relay::stop_stuck_relay(&mut project, RELAY_TERM_WAIT) {
                Ok(None) => continue,
                Ok(Some(s)) if s == "stopped" => {
                    match relay::ensure_relay(&mut project, None, true) {
                        Ok(true) => "restarted".to_string(),
                        Ok(false) => "stopped".to_string(),
                        Err(e) => format!("left running: {}", e),
                    }
                }
                Ok(Some(s)) => s,
                Err(e) => format!("left running: {}", e),
            },
        };
        out.push(json!({"project": project.name, "status": status}));
    }
    out
}

// -- Homebrew installed besides a checkout -----------------------------------------

fn home_short(path: &str) -> String {
    let home = home();
    match path.strip_prefix(&home) {
        Some(rest) if rest.is_empty() || rest.starts_with('/') => format!("~{}", rest),
        _ => path.to_string(),
    }
}

/// Homebrew's rex-crew command when one is installed but this script isn't
/// it (a checkout that PATH finds first), else None.
fn brew_install_elsewhere() -> Option<String> {
    let me = update_self();
    let prefixes: Vec<String> = match var("REX_CREW_TEST_BREW_PREFIXES") {
        Some(listed) => listed.split(':').map(str::to_string).collect(),
        None => std::iter::once(var("HOMEBREW_PREFIX").unwrap_or_default())
            .chain(BREW_PREFIXES.iter().map(|p| p.to_string()))
            .collect(),
    };
    prefixes
        .iter()
        .filter(|p| !p.is_empty())
        .map(|p| join_all(&[p, "opt", "rex-crew", "bin", "rex-crew"]))
        .find(|cand| is_file(cand) && realpath(cand) != me)
}

/// What to do when Homebrew's rex-crew is installed but a checkout runs.
fn moving_to_brew_note(brew_cli: &str) -> String {
    let share = join_all(&[&dirname(&dirname(brew_cli)), "share", "rex-crew"]);
    let bin_dir = var_set("REX_CREW_BIN_DIR").unwrap_or_else(|| expanduser("~/.local/bin"));
    let link = join(&bin_dir, "rex-crew");
    let is_link = std::fs::symlink_metadata(&link).is_ok_and(|m| m.file_type().is_symlink());
    let first = if is_link && realpath(&link) == realpath(&own_stub()) {
        format!(
            "`rm {}` (install.sh's link to this checkout; `install.sh --uninstall` here also \
             removes its skill links and Claude plugin)",
            shlex_quote(&link)
        )
    } else {
        "take this checkout's bin/ off PATH".to_string()
    };
    format!(
        "Homebrew's rex-crew is installed too ({}), but this checkout runs, which this update \
         keeps current. To use Homebrew's: {}, then `rex-crew install-rex` and `claude plugin \
         marketplace add {}`",
        home_short(brew_cli),
        first,
        home_short(&share)
    )
}

// -- the update ---------------------------------------------------------------

fn strings(v: Option<&Value>) -> Vec<String> {
    v.and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

/// Update this machine's checkout and apply it: the result.
/// --restart-idle: whose idle members to restart once new skills came in.
struct Restart {
    /// Every project on this machine (--all-projects), else -p's or the
    /// current one.
    all_projects: bool,
    /// -p, or why it can't name a project (it isn't UTF-8): an error of
    /// the restarts, not of the update.
    project_arg: std::result::Result<Option<String>, String>,
}

fn update_here(check: bool, reload_later: bool, restart: Option<&Restart>) -> Result<Res> {
    if let Some(keg) = brew_keg(&update_self()) {
        return update_brew(&keg, check, reload_later, restart);
    }
    let root = dirname(&dirname(&update_self()));
    let limits = if reload_later {
        UPDATE_ACTION_LIMITS
    } else {
        UPDATE_LIMITS
    };
    let mut res = Res::new();
    res.insert("host".into(), Value::Null);
    res.insert("root".into(), root.clone().into());
    res.insert("status".into(), Value::Null);
    res.insert("reason".into(), Value::Null);
    res.insert("needs".into(), json!([]));
    res.insert(
        "notes".into(),
        brew_install_elsewhere()
            .map(|cli| vec![moving_to_brew_note(&cli)])
            .unwrap_or_default()
            .into(),
    );
    let plan = match plan_update(&root, true, limits.fetch) {
        Ok(plan) => plan,
        Err(reason) => {
            res.insert("status".into(), "refused".into());
            res.insert("reason".into(), reason.into());
            // Nothing changes on a refusal; say so if Rex runs an older module.
            if let Ok(rex_bin) = find_rex() {
                let st = lua_staleness(&rex_bin, &root);
                if get(&st, "stale").and_then(Value::as_bool) == Some(true) {
                    let why = get_str(&st, "why").unwrap_or_default();
                    notes_push(
                        &mut res,
                        format!("{}; `rex config reload` applies the file on disk", why),
                    );
                }
            }
            return Ok(res);
        }
    };
    for (k, v) in plan {
        res.insert(k, v);
    }
    let files = strings(res.get("files"));
    if res.get("old") == res.get("new") {
        res.insert("status".into(), "up to date".into());
        let ahead = res.get("ahead").and_then(Value::as_i64).unwrap_or(0);
        if ahead != 0 {
            let note = format!(
                "{} has {} commit(s) not in {}",
                get_str(&res, "branch").unwrap_or_default(),
                ahead,
                get_str(&res, "upstream").unwrap_or_default()
            );
            notes_push(&mut res, note);
        }
        // A checkout pulled by hand: its native build may lag.
        let version = get_str(&res, "old_version").map(str::to_string);
        native_step(
            &mut res,
            &root,
            &[],
            version.as_deref(),
            check,
            limits,
            reload_later,
        );
        // Nothing new, but the plugin's record may still lag. Before the
        // reload: scheduled, it must come last.
        let cp = claude_plugin_step(&root, check, limits, true)?;
        res.insert("claude_plugin".into(), Value::Object(cp));
        if let Ok(rex_bin) = find_rex() {
            apply_stale_lua(&mut res, &rex_bin, &root, check, reload_later)?;
        }
        return Ok(res);
    }
    let version = get_str(&res, "new_version").map(str::to_string);
    if check {
        res.insert("status".into(), "would update".into());
        native_step(
            &mut res,
            &root,
            &files,
            version.as_deref(),
            true,
            limits,
            false,
        );
        return Ok(res);
    }
    let since = now_iso();
    let new = get_str(&res, "new").unwrap_or_default().to_string();
    let (code, _, err) = git(&root, &["merge", "--ff-only", "--quiet", &new], 60.0);
    if code != 0 {
        res.insert("status".into(), "failed".into());
        res.insert(
            "reason".into(),
            format!("git merge --ff-only failed: {}", first_line(&err)).into(),
        );
        return Ok(res);
    }
    res.insert("status".into(), "updated".into());
    native_step(
        &mut res,
        &root,
        &files,
        version.as_deref(),
        false,
        limits,
        reload_later,
    );
    let new_bin = files.iter().any(|f| f == "bin/rex-crew");
    let new_skills = files
        .iter()
        .any(|f| SKILL_DIRS.iter().any(|d| f.starts_with(d)));
    after_update(
        &mut res,
        &root,
        new_bin,
        new_skills,
        &since,
        limits,
        reload_later,
        restart,
    )?;
    Ok(res)
}

/// What follows new files: reload Rex, bring the Claude Code plugin record
/// in step, let relays re-exec, and say which agents need a restart for new
/// skills.
#[allow(clippy::too_many_arguments)] // the Python's after_update(), argument for argument
fn after_update(
    res: &mut Res,
    root: &str,
    new_bin: bool,
    new_skills: bool,
    since: &str,
    limits: Limits,
    reload_later: bool,
    restart: Option<&Restart>,
) -> Result<()> {
    let rex_bin = match find_rex() {
        Ok(bin) => Some(bin),
        Err(e) => {
            res.insert("reload".into(), json!({"ok": false, "error": e.0}));
            None
        }
    };
    if let (Some(bin), false) = (&rex_bin, reload_later) {
        res.insert("reload".into(), Value::Object(reload_rex(bin, root)));
    }
    let cp = claude_plugin_step(root, false, limits, false)?;
    res.insert("claude_plugin".into(), Value::Object(cp));
    // Relays: they watch bin/rex-crew.
    let mut projects = known_projects()?;
    if new_bin {
        res.insert(
            "relays".into(),
            relay_restarts(&projects, since, limits.relays).into(),
        );
    }
    // Agents keep what they loaded.
    if new_skills {
        if let Some(restart) = restart {
            match restart_idle(restart, &mut projects) {
                Ok((done, not_done)) => {
                    res.insert("restarted".into(), done.into());
                    res.insert("not_restarted".into(), not_done.into());
                }
                // The update itself went through.
                Err(e) => notes_push(res, format!("restarting idle members failed: {}", e)),
            }
        }
        let how = if restart.is_some() {
            "; busy members and the leader were left alone"
        } else {
            "; `rex-crew update --restart-idle` restarts the idle crew members, `rex-crew \
             restart NAME` one member, and the leader is restarted by hand"
        };
        if let Some(Value::Array(needs)) = res.get_mut("needs") {
            needs.push(
                format!(
                    "agents that should use the new skills: a Claude Code, Codex or OpenCode \
                     session loads them when it starts (or /reload-plugins in Claude Code){}",
                    how
                )
                .into(),
            );
        }
    }
    if rex_bin.is_some() && reload_later {
        // Last: the reload cancels the action running this, so it must come
        // after everything else, once the action has returned.
        schedule_reload()?;
        res.insert("reload".into(), json!({"scheduled": true}));
    }
    Ok(())
}

// -- idle members, and other hosts ---------------------------------------------

/// --restart-idle's projects (every one with --all-projects, else -p's or
/// the current one), and this pane, which is never restarted.
fn restart_idle(restart: &Restart, known: &mut Vec<Project>) -> Result<(Vec<Value>, Vec<Value>)> {
    let mut mine = if restart.all_projects {
        std::mem::take(known)
    } else {
        let arg = restart
            .project_arg
            .clone()
            .map_err(|e| crew_err!("{}", e))?;
        vec![resolve_project(arg.as_deref())?]
    };
    let me = identify_block(var("REX_BLOCK").as_deref())?;
    restart_idle_members(&mut mine, me)
}

/// One member of restart_idle_members()'s answer: {project, name}, and
/// why it was left alone.
fn member_entry(project: &str, name: &str, reason: Option<Value>) -> Value {
    let mut m = Res::new();
    m.insert("project".into(), project.into());
    m.insert("name".into(), name.into());
    if let Some(r) = reason {
        m.insert("reason".into(), r);
    }
    Value::Object(m)
}

/// Restart crew members whose agent is idle or done so they load new
/// skills. Never the leader, a busy member, a plain shell, or the pane
/// running this (me = (project, name)). (restarted, skipped).
fn restart_idle_members(
    projects: &mut [Project],
    me: Option<(String, String)>,
) -> Result<(Vec<Value>, Vec<Value>)> {
    let rex = Rex::new()?;
    let world = World::new(&rex)?;
    let (mut restarted, mut skipped) = (Vec::new(), Vec::new());
    let quiet = |state: Option<&str>| state.is_some_and(|s| QUIET_STATES.contains(&s));
    for project in projects.iter_mut() {
        let rows = member_rows(&rex, project, &world, None)?;
        let pname = project.name.clone();
        for row in rows.iter().skip(1) {
            let name = row
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let state = row_state(row);
            // The state itself as the reason, whatever its type.
            let why = if me.as_ref() == Some(&(pname.clone(), name.clone())) {
                Some(json!("this pane"))
            } else if row.get("shell").is_some_and(truthy) || state.as_str() == Some("shell") {
                Some(json!("a plain shell"))
            } else if row.get("pane").and_then(Value::as_str) != Some("open")
                || !row.get("running").is_some_and(truthy)
            {
                Some(json!("not running"))
            } else if !quiet(state.as_str()) {
                Some(state.clone())
            } else {
                None
            };
            if why.is_some() {
                skipped.push(member_entry(&pname, &name, why));
                continue;
            }
            let agent = row
                .get("agent")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let attempt = (|| -> Result<Option<String>> {
                let mut locked = project.lock()?;
                // The state above can be seconds old: ask again, just before.
                let slot = locked.slot(&name).cloned().unwrap_or_default();
                let block = slot.get("block_id").and_then(Value::as_str);
                let session = slot.get("session").and_then(Value::as_str);
                let st = match block {
                    Some(b) => rex.program_state(b, session)?,
                    None => None,
                };
                let now = st.as_ref().and_then(|s| s.get("state")).cloned();
                if !quiet(now.as_ref().and_then(Value::as_str)) {
                    return Ok(Some(format!(
                        "now {}",
                        now.filter(truthy)
                            .map_or_else(|| "unknown".to_string(), |n| py_str(&n))
                    )));
                }
                if background_tasks(&rex, block.unwrap_or(""), st.as_ref(), &agent)? > 0 {
                    return Ok(Some("background tasks".to_string()));
                }
                let member = locked
                    .member(&name)
                    .cloned()
                    .ok_or_else(|| crew_err!("no crew member named {}", str_repr(&name)))?;
                restart_member(&rex, &mut locked, &world, &member, false)?;
                locked.save_state()?;
                Ok(None)
            })();
            match attempt {
                Ok(None) => restarted.push(member_entry(&pname, &name, None)),
                Ok(Some(reason)) => skipped.push(member_entry(&pname, &name, Some(reason.into()))),
                Err(e) => skipped.push(member_entry(&pname, &name, Some(e.0.into()))),
            }
        }
        let mine = Value::String(pname);
        if restarted.iter().any(|r| r.get("project") == Some(&mine)) {
            ensure_relay(project, Some(&rex.bin), true)?;
        }
    }
    Ok((restarted, skipped))
}

/// What a host's crew_update action answered: its "result", text holding
/// JSON. None when it isn't that.
fn action_result(raw: Option<&Value>) -> Option<Value> {
    let text = raw?.get("result")?.as_str()?;
    jsonfmt::loads(text).ok()
}

/// Run `rex-crew update` on another host through its crew_update action.
/// There is no current project there, so --restart-idle covers them all.
fn update_on_host(
    rex_bin: &str,
    host: &str,
    check: bool,
    restart_idle: bool,
    all_projects: bool,
    timeout: f64,
) -> Res {
    let failed = |reason: String| {
        let mut m = Res::new();
        m.insert("host".into(), host.into());
        m.insert("status".into(), "error".into());
        m.insert("reason".into(), reason.into());
        m
    };
    let args = json!({"check": check, "restart_idle": restart_idle,
                      "all_projects": all_projects || restart_idle});
    let raw = match host_action(rex_bin, host, "crew_update", Some(&args), timeout) {
        Ok(raw) => raw,
        Err(e) => return failed(e.0),
    };
    let Some(Value::Object(mut res)) = action_result(raw.as_ref()) else {
        return failed("crew_update's answer isn't JSON".to_string());
    };
    res.insert("host".into(), host.into());
    let scheduled =
        matches!(res.get("reload"), Some(Value::Object(rl)) if is_true(rl, "scheduled"));
    if scheduled {
        // The reload there runs once its action has ended: ask for its report.
        let deadline = mono() + UPDATE_RELOAD_DELAY + 20.0;
        let mut report = None;
        while mono() < deadline {
            nap(1.0);
            let asked = host_action(
                rex_bin,
                host,
                "crew_update",
                Some(&json!({"reload_report": true})),
                15.0,
            );
            let rep = match &asked {
                // json_loads(raw.get("result") or "{}")
                Ok(raw) => match raw.as_ref().and_then(|r| r.get("result")) {
                    Some(r) if truthy(r) => action_result(raw.as_ref()),
                    _ => Some(Value::Object(Res::new())),
                },
                Err(_) => None,
            };
            if let Some(Value::Object(mut rep)) = rep {
                if is_true(&rep, "done") {
                    rep.shift_remove("done");
                    report = Some(rep);
                    break;
                }
            }
        }
        let rl = report.unwrap_or_else(|| {
            let mut m = Res::new();
            m.insert("ok".into(), false.into());
            m.insert("error".into(), "no reload report within 20s".into());
            m
        });
        res.insert("reload".into(), Value::Object(rl));
    }
    res
}

// -- what it says ---------------------------------------------------------------

/// Summary lines for a Rex config reload result.
fn reload_lines(rl: &Res) -> Vec<String> {
    let mut lines = Vec::new();
    if is_true(rl, "scheduled") {
        lines.push("  Rex config: reload scheduled".to_string());
    } else if is_true(rl, "ok") && !is_true(rl, "diagnostics") {
        lines.push(format!(
            "  Rex config reloaded (generation {}), no problems",
            py_str(rl.get("generation").unwrap_or(&Value::Null))
        ));
    } else if !rl.is_empty() {
        let problems: Vec<Value> = match rl.get("diagnostics").filter(|v| truthy(v)) {
            Some(Value::Array(list)) => list.clone(),
            Some(other) => vec![other.clone()],
            None => vec![rl.get("error").cloned().unwrap_or(Value::Null)],
        };
        let text: Vec<String> = problems
            .iter()
            .filter(|p| truthy(p))
            .map(|p| match p {
                Value::Object(m) => py_str(m.get("message").unwrap_or(p)),
                other => py_str(other),
            })
            .collect();
        lines.push(format!("  Rex config reload: {}", text.join("; ")));
    }
    if let Some(note) = rl.get("note").filter(|v| truthy(v)) {
        lines.push(format!("  note: {}", py_str(note)));
    }
    lines
}

/// The native build's line, when it was built (or would be).
fn native_lines(res: &Res) -> Vec<String> {
    let Some(Value::Object(nb)) = res.get("native") else {
        return vec![];
    };
    let why = match nb.get("why").filter(|v| truthy(v)) {
        Some(w) => format!(" ({})", py_str(w)),
        None => String::new(),
    };
    if is_true(nb, "would_build") {
        return vec![format!("  native build: would build it again{}", why)];
    }
    if is_true(nb, "built") {
        return vec![format!("  native build: built again{}", why)];
    }
    let gone = if truthy(nb.get("kept").unwrap_or(&Value::Null)) {
        "the old one stays in use until it is built"
    } else {
        "rex-crew can't run until it is built"
    };
    if is_true(nb, "background") {
        return vec![format!(
            "  native build: building in the background{}, log in {}; {}",
            why,
            py_str(nb.get("log").unwrap_or(&Value::Null)),
            gone
        )];
    }
    if let Some(err) = nb.get("error").filter(|v| truthy(v)) {
        return vec![format!(
            "  native build failed{}: {}; {} (the next update tries again, or run \
             rust/install-native)",
            why,
            py_str(err),
            gone
        )];
    }
    vec![]
}

/// The Claude Code plugin's lines; quiet (nothing new came in): only when
/// its record was brought in step, or there's a note.
fn plugin_lines(res: &Res, quiet: bool) -> Vec<String> {
    let empty = Res::new();
    let cp = match res.get("claude_plugin") {
        Some(Value::Object(m)) => m,
        _ => &empty,
    };
    let mut lines = Vec::new();
    if is_true(cp, "installed") && (is_true(cp, "updated") || !quiet) {
        let mut text = match get_str(cp, "folder").filter(|f| !f.is_empty()) {
            None => "installed as a copy".to_string(),
            Some(folder) => {
                let root = get_str(res, "root")
                    .filter(|r| !r.is_empty())
                    .map_or_else(|| dirname(&dirname(&update_self())), str::to_string);
                if realpath(folder) == realpath(&root) {
                    "reads this checkout".to_string()
                } else {
                    format!("reads {}", folder)
                }
            }
        };
        if is_true(cp, "updated") {
            text.push_str(&format!(
                "; recorded version brought to {}",
                py_str(cp.get("version").unwrap_or(&Value::Null))
            ));
        }
        lines.push(format!(
            "  Claude Code plugin {}: {}",
            py_str(cp.get("id").unwrap_or(&Value::Null)),
            text
        ));
    }
    if let Some(note) = cp.get("note").filter(|v| truthy(v)) {
        lines.push(format!("  note: {}", py_str(note)));
    }
    lines
}

fn short_sha(v: Option<&Value>) -> String {
    let s = v
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or("?");
    s.chars().take(7).collect()
}

fn opt_str(v: Option<&Value>) -> String {
    py_str(v.unwrap_or(&Value::Null))
}

fn note_lines(res: &Res, prefix: &str) -> Vec<String> {
    res.get("notes")
        .and_then(Value::as_array)
        .map(|n| {
            n.iter()
                .map(|x| format!("{}{}", prefix, py_str(x)))
                .collect()
        })
        .unwrap_or_default()
}

fn outcome_lines(res: &Res) -> Vec<String> {
    let status = get_str(res, "status").unwrap_or("");
    let at = match res.get("host").filter(|h| truthy(h)) {
        Some(host) => format!("{}: ", host_short(&py_str(host))),
        None => String::new(),
    };
    if matches!(status, "refused" | "failed" | "error") {
        let mut lines = vec![format!(
            "{}rex-crew not updated: {}",
            at,
            opt_str(res.get("reason"))
        )];
        lines.extend(note_lines(res, "  note: "));
        return lines;
    }
    let count = |key: &str| res.get(key).and_then(Value::as_array).map_or(0, Vec::len);
    if get_str(res, "install") == Some("homebrew") {
        let (old_v, new_v) = (
            opt_str(res.get("old_version")),
            opt_str(res.get("new_version")),
        );
        if status == "up to date" {
            let mut lines = vec![format!("{}rex-crew {} (Homebrew) is up to date", at, old_v)];
            if let Some(Value::Object(rl)) = res.get("reload").filter(|v| truthy(v)) {
                lines.push(format!(
                    "  {}, so:",
                    rl.get("why")
                        .map_or("Rex's config was stale".to_string(), py_str)
                ));
                lines.extend(reload_lines(rl));
            }
            lines.extend(plugin_lines(res, true));
            lines.extend(note_lines(res, "  note: "));
            return lines;
        }
        if status == "would update" {
            let mut lines = vec![format!(
                "{}rex-crew would update (Homebrew): {} -> {}",
                at, old_v, new_v
            )];
            lines.extend(note_lines(res, "  note: "));
            return lines;
        }
        let mut lines = vec![format!(
            "{}rex-crew updated by Homebrew: {} -> {}",
            at, old_v, new_v
        )];
        lines.extend(detail_lines(res));
        return lines;
    }
    if status == "up to date" {
        let mut lines = vec![format!(
            "{}rex-crew is up to date ({}, {})",
            at,
            short_sha(res.get("old")),
            opt_str(res.get("old_version"))
        )];
        if let Some(Value::Object(rl)) = res.get("reload").filter(|v| truthy(v)) {
            lines.push(format!(
                "  {}, so:",
                rl.get("why")
                    .map_or("Rex's config was stale".to_string(), py_str)
            ));
            lines.extend(reload_lines(rl));
        }
        lines.extend(plugin_lines(res, true));
        lines.extend(native_lines(res));
        lines.extend(note_lines(res, "  "));
        return lines;
    }
    let (old_v, new_v) = (
        opt_str(res.get("old_version")),
        opt_str(res.get("new_version")),
    );
    let ver = if old_v == new_v {
        old_v
    } else {
        format!("{} -> {}", old_v, new_v)
    };
    let mut lines = vec![format!(
        "{}rex-crew {}: {} -> {} ({}), {} commit(s), {} file(s)",
        at,
        if status == "would update" {
            "would update"
        } else {
            "updated"
        },
        short_sha(res.get("old")),
        short_sha(res.get("new")),
        ver,
        count("commits"),
        count("files")
    )];
    if status == "would update" {
        lines.extend(
            strings(res.get("commits"))
                .iter()
                .take(10)
                .map(|c| format!("  {}", c)),
        );
        lines.extend(native_lines(res));
        return lines;
    }
    lines.extend(detail_lines(res));
    lines
}

/// The lines after an update's first: Rex, the plugin, relays, restarts.
fn detail_lines(res: &Res) -> Vec<String> {
    let empty = Res::new();
    let rl = match res.get("reload") {
        Some(Value::Object(m)) => m,
        _ => &empty,
    };
    let mut lines = reload_lines(rl);
    lines.extend(plugin_lines(res, false));
    lines.extend(native_lines(res));
    let relays = res
        .get("relays")
        .and_then(Value::as_array)
        .filter(|r| !r.is_empty());
    if let Some(relays) = relays {
        let mut by: BTreeMap<String, Vec<String>> = BTreeMap::new();
        for r in relays {
            by.entry(opt_str(r.get("status")))
                .or_default()
                .push(opt_str(r.get("project")));
        }
        let parts: Vec<String> = by
            .iter()
            .map(|(k, v)| format!("{} {}", k, v.join(", ")))
            .collect();
        lines.push(format!("  relays: {}", parts.join("; ")));
    } else if !strings(res.get("files"))
        .iter()
        .any(|f| f == "bin/rex-crew")
    {
        lines.push("  relays: no new relay code".to_string());
    }
    if let Some(done) = res.get("restarted").filter(|v| !v.is_null()) {
        let names: Vec<String> = done
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|r| format!("{}/{}", opt_str(r.get("project")), opt_str(r.get("name"))))
                    .collect()
            })
            .unwrap_or_default();
        lines.push(format!(
            "  restarted idle members: {}",
            if names.is_empty() {
                "none".to_string()
            } else {
                names.join(", ")
            }
        ));
    }
    lines.extend(note_lines(res, "  note: "));
    if let Some(needs) = res.get("needs").and_then(Value::as_array) {
        lines.extend(
            needs
                .iter()
                .map(|n| format!("  still needs a restart: {}", py_str(n))),
        );
    }
    lines
}

/// Short text lines for an update result, then one for each relay found
/// stuck on old code.
fn update_summary(res: &Res) -> Vec<String> {
    let mut lines = outcome_lines(res);
    if let Some(stuck) = res.get("stuck_relays").and_then(Value::as_array) {
        lines.extend(stuck.iter().map(|r| {
            format!(
                "  relay stuck on old code: {} {}",
                opt_str(r.get("project")),
                opt_str(r.get("status"))
            )
        }));
    }
    lines
}

fn update(
    args: &args::Args,
    project_arg: std::result::Result<Option<String>, String>,
) -> Result<()> {
    if args.flag("reload_now") {
        return deferred_reload();
    }
    if args.flag("reload_report") {
        let state = fsx::read_json(&reload_state_path())?
            .filter(truthy)
            .unwrap_or_else(|| Value::Object(Res::new()));
        out::print(&format!(
            "{}\n",
            jsonfmt::dumps(&state, Shape::CompactAscii, false)
        ));
        return Ok(());
    }
    let check = args.flag("check");
    let restart_idle = args.flag("restart_idle");
    let all_projects = args.flag("all_projects");
    let all_hosts = args.flag("all_hosts");
    // --host names that aren't UTF-8 can't name a Rex host.
    let named: Vec<String> = args
        .list("host")
        .unwrap_or(&[])
        .iter()
        .map(|h| h.to_string_lossy().into_owned())
        .collect();
    let mut rex_bin = String::new();
    let mut hosts: Vec<String> = Vec::new();
    if all_hosts || !named.is_empty() {
        rex_bin = find_rex()?;
        if all_hosts {
            hosts = rex_hosts(&rex_bin, HOST_TIMEOUT);
        }
        // Against `rex hosts`' list only: a host named twice runs twice.
        let listed = hosts.clone();
        hosts.extend(named.iter().filter(|h| !listed.contains(h)).cloned());
    }
    let local = named.is_empty() || all_hosts || named.iter().any(|h| is_local_host(Some(h)));
    let mut results: Vec<Res> = Vec::new();
    if local {
        let restart = restart_idle.then(|| Restart {
            all_projects,
            project_arg: project_arg.clone(),
        });
        let mut res = update_here(check, args.flag("reload_later"), restart.as_ref())?;
        if !check {
            // Every run, "up to date" included: a relay stuck on old code
            // (rust-port.md 6.3).
            let stuck = match known_projects() {
                Ok(projects) => restart_stuck_relays(projects),
                Err(e) => vec![json!({"project": "?", "status": format!("left running: {}", e)})],
            };
            if !stuck.is_empty() {
                res.insert("stuck_relays".into(), stuck.into());
            }
        }
        results.push(res);
    }
    let timeout = args.num("timeout").unwrap_or(UPDATE_HOST_TIMEOUT);
    for h in &hosts {
        if is_local_host(Some(h)) {
            continue;
        }
        results.push(update_on_host(
            &rex_bin,
            h,
            check,
            restart_idle,
            all_projects,
            timeout,
        ));
    }
    let gone = |r: &Res| matches!(get_str(r, "status"), Some("refused" | "failed" | "error"));
    let failed = results.iter().filter(|r| gone(r)).count();
    if args.flag("json") {
        let shown = if results.len() == 1 && hosts.is_empty() {
            Value::Object(results[0].clone())
        } else {
            Value::Array(results.iter().cloned().map(Value::Object).collect())
        };
        out::print(&format!(
            "{}\n",
            jsonfmt::dumps(&shown, Shape::Pretty, false)
        ));
    } else {
        for r in &results {
            out::print(&format!("{}\n", update_summary(r).join("\n")));
        }
    }
    if failed > 0 {
        return Err(crew_err!(
            "{} of {} update(s) didn't go through",
            failed,
            results.len()
        ));
    }
    let unbuilt = results
        .iter()
        .filter(|r| matches!(r.get("native"), Some(Value::Object(nb)) if is_true(nb, "error")))
        .count();
    if unbuilt > 0 {
        return Err(crew_err!(
            "the native build failed{}",
            if results.len() == 1 {
                String::new()
            } else {
                format!(" on {} of {}", unbuilt, results.len())
            }
        ));
    }
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--check"]))
        .arg(Arg::flag(&["--restart-idle"]))
        .arg(Arg::flag(&["--all-projects"]))
        .arg(Arg::opt(&["--host"]).append().metavar("HOST"))
        .arg(Arg::flag(&["--all-hosts"]))
        .arg(
            Arg::opt(&["--timeout"])
                .seconds()
                .metavar("TIMEOUT")
                .default(args::Val::Num(UPDATE_HOST_TIMEOUT)),
        )
        .arg(Arg::flag(&["--json"]))
        .arg(Arg::flag(&["--reload-later"]).hidden())
        .arg(Arg::flag(&["--reload-now"]).hidden())
        .arg(Arg::flag(&["--reload-report"]).hidden())
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    // -p matters only to --restart-idle (its project).
    let project = super::project_arg(inv)
        .map(|p| p.map(str::to_string))
        .map_err(|e| e.0);
    super::ended(update(&args, project));
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Inside crew_update (rex_crew.lua gives the command 220 s) a git
    /// update's steps and a Homebrew one's must fit that limit.
    #[test]
    fn action_limits_fit_crew_update() {
        let a = UPDATE_ACTION_LIMITS;
        let after = a.plugin_list + 2.0 * a.plugin + a.relays;
        assert!(a.fetch + after + a.native < 220.0);
        assert!(a.brew + after < 220.0);
        assert!(a.brew_update <= a.brew);
        let lua = include_str!("../../../rex/rex_crew.lua");
        assert!(lua.contains("crew(argv, 220, true)"));
    }

    #[test]
    fn adler32_as_zlib() {
        assert_eq!(adler32(b""), 1);
        assert_eq!(adler32(b"Wikipedia"), 0x11e6_0398);
        // zlib.adler32(b"\xff" * 100000): the sums wrap more than once.
        assert_eq!(adler32(&vec![0xffu8; 100_000]), 0x149a_302c);
    }

    #[test]
    fn a_timeout_ends_the_whole_group() {
        // A grandchild that ignores SIGTERM keeps the pipes open: it gets
        // SIGKILL once they stay open 10 s after SIGTERM.
        let dir = std::env::temp_dir().join(format!("rex-crew-group-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let dir = dir.to_string_lossy().into_owned();
        let script = join(&dir, "build");
        std::fs::write(
            &script,
            "#!/bin/sh\n(trap '' TERM; exec sleep 60) &\necho $! > \"$0.pid\"\nsleep 60\n",
        )
        .unwrap();
        std::fs::set_permissions(&script, std::os::unix::fs::PermissionsExt::from_mode(0o755))
            .unwrap();
        let start = std::time::Instant::now();
        let ran = run_in_group(&script, &dir, &environ(), 1.0).unwrap();
        assert!(ran.is_none());
        let waited = start.elapsed().as_secs_f64();
        assert!((10.0..30.0).contains(&waited), "{}", waited);
        let pid: libc::pid_t = std::fs::read_to_string(format!("{}.pid", script))
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        // SAFETY: signal 0 only asks whether the process exists.
        let alive = |pid| unsafe { libc::kill(pid, 0) == 0 };
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while alive(pid) && std::time::Instant::now() < deadline {
            thread::sleep(Duration::from_millis(50));
        }
        assert!(!alive(pid), "the grandchild outlived the group kill");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn version_lines() {
        assert_eq!(version_in("x\nVERSION = \"0.4.5\"\n"), Some("0.4.5".into()));
        assert_eq!(version_in("VERSION = \"1\"  # release\n"), Some("1".into()));
        assert_eq!(
            version_in("VERSION = \"\"\nVERSION = \"2\""),
            Some("2".into())
        );
        assert_eq!(version_in(" VERSION = \"1\"\nVERSION = 3"), None);
    }

    #[test]
    fn loopback_endpoints() {
        for yes in [
            "http://127.0.0.1:7000",
            "tcp://[::1]:7000",
            "localhost:7000",
            "LOCALHOST",
            "x.localhost:1",
            "http://u@127.9.9.9/path",
        ] {
            assert!(is_loopback_endpoint(yes), "{}", yes);
        }
        for no in [
            "http://[",
            "10.0.0.1:7000",
            "tcp://host.example:7000",
            "",
            "1x://127.0.0.1",
        ] {
            assert!(!is_loopback_endpoint(no), "{}", no);
        }
    }

    #[test]
    fn line_numbers_and_marks() {
        assert_eq!(without_line("/a/rex_crew.lua:12"), "/a/rex_crew.lua");
        assert_eq!(without_line("/a/rex_crew.lua:12\n"), "/a/rex_crew.lua\n");
        assert_eq!(without_line("/a/b:x"), "/a/b:x");
        assert_eq!(without_line("/a/b:"), "/a/b:");
        assert_eq!(
            parse_lua_mark("crew rexcrew-lua:0a0b0c0d-12@/a%20b/rex_crew.lua x"),
            Some(("0a0b0c0d-12".into(), Some("/a b/rex_crew.lua".into())))
        );
        assert_eq!(
            parse_lua_mark("rexcrew-lua:none"),
            Some(("none".into(), None))
        );
        assert_eq!(parse_lua_mark("xrexcrew-lua:1@/a"), None);
        assert_eq!(parse_lua_mark("crew project"), None);
        assert_eq!(unquote("%C3%A9%zz%4"), "é%zz%4");
        assert_eq!(unquote("%ff"), "\u{fffd}");
    }
}
