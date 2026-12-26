//! The message log and delivery (the Python's "Messages" section): the
//! project's log of messages (NAME.log.jsonl, rewritten only under the
//! project's lock), what a message looks like in an agent's prompt,
//! delivering one into a pane, retrying the ones that wait, and the outbox
//! a sender without Rex leaves files in.

use std::collections::HashSet;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, BufWriter, Write as _};

use serde_json::{json, Map, Value};

use crate::agents::{agent_of, cli, leader_cfg, member_cwd, preset};
use crate::cmd::log::py_str;
use crate::error::{CrewError, Result};
use crate::fsx::{makedirs_named, strerror, FsError};
use crate::ids::token;
use crate::jsonfmt::{dumps, Shape};
use crate::mail::py_float_str;
use crate::mailbox::migrate_log_to_mail;
use crate::paths::{dirname, is_file, join, join_all};
use crate::project::{is_within, project_file, Project, CONFIG_DIR, CONFIG_FILE};
use crate::pyrepr::{str_repr, strip, truthy};
use crate::rex::{is_shell_process, Rex, World};
use crate::timefmt::{nap, now_iso, wall};

pub type Entry = Map<String, Value>;
type Fs<T> = std::result::Result<T, FsError>;

/// What stops a delivery: the Python's CrewError, or an OSError about a
/// file. Both end a command the same way ("rex-crew: TEXT", exit 1); a
/// caller that goes on after one says it as Python's "%s" % e does.
#[derive(Debug)]
pub enum Trouble {
    Crew(CrewError),
    Os(FsError),
}

impl From<CrewError> for Trouble {
    fn from(e: CrewError) -> Self {
        Trouble::Crew(e)
    }
}

impl From<FsError> for Trouble {
    fn from(e: FsError) -> Self {
        Trouble::Os(e)
    }
}

impl From<Trouble> for CrewError {
    fn from(e: Trouble) -> Self {
        match e {
            Trouble::Crew(e) => e,
            Trouble::Os(e) => e.into(),
        }
    }
}

/// str(OSError): "[Errno 13] Permission denied: '/the/file'".
pub fn os_error_str(e: &FsError) -> String {
    format!(
        "[Errno {}] {}: {}",
        e.err.raw_os_error().unwrap_or(0),
        strerror(&e.err),
        str_repr(&e.path)
    )
}

impl Trouble {
    /// "%s" % e.
    pub fn shown(&self) -> String {
        match self {
            Trouble::Crew(e) => e.to_string(),
            Trouble::Os(e) => os_error_str(e),
        }
    }
}

pub const OUTBOX_DIR: &str = "outbox";
pub const OUTBOX_ONLY_IGNORE: &str =
    "# rex-crew's message outbox; nothing here belongs in git\n*\n";

pub fn log_path(project: &Project) -> String {
    project_file(&project.name, ".log.jsonl")
}

/// A log line as read_log() takes it: UTF-8 holding a JSON object.
fn parse_entry(line: &[u8]) -> Option<Entry> {
    let text = std::str::from_utf8(line).ok()?;
    match crate::jsonfmt::loads(text) {
        Ok(Value::Object(entry)) => Some(entry),
        _ => None,
    }
}

/// The log's entries one at a time, as read_log() reads them (a line that
/// isn't UTF-8 or a JSON object is left out): f(the entry's place among
/// them, the entry). Only what f keeps stays in memory: the relay reads the
/// log every few seconds, and the log only grows.
pub fn scan_log(project: &Project, f: impl FnMut(usize, Entry)) -> Fs<()> {
    scan_entries(&log_path(project), f)
}

fn scan_entries(path: &str, mut f: impl FnMut(usize, Entry)) -> Fs<()> {
    let path = path.to_string();
    let file = match fs::File::open(&path) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(err) => return Err(FsError { path, err }),
    };
    let mut reader = BufReader::new(file);
    let (mut buf, mut index) = (Vec::new(), 0);
    loop {
        buf.clear();
        let n = reader.read_until(b'\n', &mut buf).map_err(|err| FsError {
            path: path.clone(),
            err,
        })?;
        if n == 0 {
            return Ok(());
        }
        if let Some(entry) = parse_entry(buf.strip_suffix(b"\n").unwrap_or(&buf)) {
            f(index, entry);
            index += 1;
        }
    }
}

/// The log's pending entries, each with its place (scan_log()).
pub fn pending_log(project: &Project) -> Fs<Vec<(usize, Entry)>> {
    let mut pending = Vec::new();
    scan_log(project, |i, e| {
        if is(&e, "status", "pending") {
            pending.push((i, e));
        }
    })?;
    Ok(pending)
}

/// rewrite_log(project, entries) for the log as it is with `changed` (from
/// scan_log(), in its order) in their places: the same file, written one
/// line at a time. Under the project lock, as the scan was.
pub fn rewrite_log_changes(project: &Project, changed: &[(usize, Entry)]) -> Fs<()> {
    rewrite_entries(&log_path(project), changed)
}

fn rewrite_entries(path: &str, changed: &[(usize, Entry)]) -> Fs<()> {
    makedirs_named(&dirname(path))?;
    let tmp = format!("{}.tmp.{}", path, std::process::id());
    let tmp_err = |err| FsError {
        path: tmp.clone(),
        err,
    };
    let mut out = BufWriter::new(fs::File::create(&tmp).map_err(tmp_err)?);
    let mut next = changed.iter().peekable();
    let mut failed = None;
    scan_entries(path, |i, entry| {
        let text = match next.next_if(|(at, _)| *at == i) {
            Some((_, e)) => line(e),
            None => line(&entry),
        };
        if failed.is_none() {
            failed = out.write_all(text.as_bytes()).err();
        }
    })?;
    if let Some(err) = failed {
        return Err(tmp_err(err));
    }
    out.flush().map_err(tmp_err)?;
    drop(out);
    fs::rename(&tmp, path).map_err(tmp_err)
}

fn line(entry: &Entry) -> String {
    let mut text = dumps(&Value::Object(entry.clone()), Shape::Compact, false);
    text.push('\n');
    text
}

/// log_message(project, entry): one more line at the log's end.
pub fn log_message(project: &Project, entry: &Entry) -> Fs<()> {
    let path = log_path(project);
    makedirs_named(&dirname(&path))?;
    OpenOptions::new()
        .append(true)
        .create(true)
        .open(&path)
        .and_then(|mut f| f.write_all(line(entry).as_bytes()))
        .map_err(|err| FsError { path, err })
}

/// rewrite_log(project, entries): the whole log, through a temporary file.
pub fn rewrite_log(project: &Project, entries: &[Entry]) -> Fs<()> {
    let path = log_path(project);
    makedirs_named(&dirname(&path))?;
    let tmp = format!("{}.tmp.{}", path, std::process::id());
    let text: String = entries.iter().map(line).collect();
    fs::write(&tmp, text)
        .and_then(|_| fs::rename(&tmp, &path))
        .map_err(|err| FsError { path: tmp, err })
}

/// target_agent(project, target): the agent of the leader or a member.
pub fn target_agent(project: &Project, target: &str) -> Option<String> {
    if target == "leader" {
        return Some(agent_of(&leader_cfg(project)).to_string());
    }
    project.member(target).map(|m| agent_of(m).to_string())
}

/// is_plain_shell(project, target): a pane with no agent, which runs what
/// it is sent as a command.
pub fn is_plain_shell(project: &Project, target: &str) -> Result<bool> {
    let Some(agent) = target_agent(project, target) else {
        return Ok(false);
    };
    Ok(preset(project, &agent)?
        .get("start")
        .is_none_or(Value::is_null))
}

/// format_message(project, sender, target, text): what is pasted.
pub fn format_message(project: &Project, sender: &str, target: &str, text: &str) -> Result<String> {
    if is_plain_shell(project, target)? {
        return Ok(strip(text).to_string());
    }
    let body = format!("[from {}] {}", sender, strip(text));
    if target == "leader" {
        return Ok(body);
    }
    let cli = cli(project);
    let hint = if sender == "leader" || sender == "user" {
        format!(
            "When done or blocked, run: {} report --from {} \"<summary>\"",
            cli, target
        )
    } else {
        format!(
            "Reply with: {} send --from {} {} \"<message>\"",
            cli, target, sender
        )
    };
    Ok(format!("{}\n({})", body, hint))
}

fn slot_text<'a>(project: &'a Project, name: &str, key: &str) -> Option<&'a str> {
    project.slot(name)?.get(key)?.as_str()
}

/// submit_delay(preset): seconds between pasting a message and pressing
/// Enter. A "submit_delay" that isn't a number of seconds, 0 or more (as
/// float() reads one), counts as the default.
pub fn submit_delay(preset: &Map<String, Value>) -> f64 {
    let delay = match preset.get("submit_delay") {
        None => Some(0.5),
        Some(Value::Bool(b)) => Some(f64::from(u8::from(*b))),
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(s)) => py_float_str(s),
        Some(_) => None,
    };
    delay.filter(|d| d.is_finite() && *d >= 0.0).unwrap_or(0.5)
}

/// Why a message waits when its agent asks the user something.
const ASKS_THE_USER: &str = "agent is waiting on the user";

/// Why a message wasn't delivered, as the log keeps it: without the agent's
/// question, which can carry the command it asks about, secrets included.
/// The screen shows it in full.
pub fn logged_reason(why: &str) -> &str {
    if why.starts_with(ASKS_THE_USER) {
        ASKS_THE_USER
    } else {
        why
    }
}

/// try_deliver(rex, project, world, target, text, force, allow_shell):
/// deliver one message. (delivered, why not).
pub fn try_deliver(
    rex: &Rex,
    project: &Project,
    world: &World,
    target: &str,
    text: &str,
    force: bool,
    allow_shell: bool,
) -> Result<(bool, Option<String>)> {
    let no = |why: String| Ok((false, Some(why)));
    let Some(agent) = target_agent(project, target) else {
        return no(format!("no crew member named {}", str_repr(target)));
    };
    let Some(block) = slot_text(project, target, "block_id").filter(|b| world.alive(Some(b)))
    else {
        return no("pane is not open (run `rex-crew open`)".to_string());
    };
    let preset = preset(project, &agent)?;
    if preset.get("start").is_none_or(Value::is_null) {
        if !allow_shell {
            return no(
                "a plain shell pane only takes commands from the leader or the user".to_string(),
            );
        }
        rex.type_text(block, text)?;
        rex.key(block, "enter")?;
        return Ok((true, None));
    }
    let proc = world.proc(Some(block))?;
    if proc.is_none() || is_shell_process(proc.as_ref()) {
        return no(format!(
            "agent is not running in the pane (run `rex-crew open` or `rex-crew restart {}`)",
            target
        ));
    }
    if !force {
        let st = rex.program_state(block, slot_text(project, target, "session"))?;
        if let Some(st) = &st {
            if st.get("state").and_then(Value::as_str) == Some("blocked") {
                let msg = st.get("msg").filter(|m| truthy(m));
                return no(format!(
                    "{} ({})",
                    ASKS_THE_USER,
                    msg.map_or("blocked".to_string(), |m| py_str(Some(m)))
                ));
            }
        }
        let none = st.as_ref().is_none_or(|st| st.is_empty());
        if none && preset.get("status_required").is_some_and(truthy) {
            return no(
                "agent isn't ready yet (it may be asking you something in its pane)".to_string(),
            );
        }
    }
    rex.paste(block, text)?;
    nap(submit_delay(&preset));
    rex.key(block, "enter")?;
    Ok((true, None))
}

/// deliver_control(rex, project, world, target, text): type a queued agent
/// command, once the agent has finished its turn.
pub fn deliver_control(
    rex: &Rex,
    project: &Project,
    world: &World,
    target: &str,
    text: &str,
) -> Result<(bool, Option<String>)> {
    let no = |why: &str| Ok((false, Some(why.to_string())));
    let Some(block) = slot_text(project, target, "block_id").filter(|b| world.alive(Some(b)))
    else {
        return no("pane is not open");
    };
    let proc = world.proc(Some(block))?;
    if proc.is_none() || is_shell_process(proc.as_ref()) {
        return no("agent is not running in the pane");
    }
    let st = rex.program_state(block, slot_text(project, target, "session"))?;
    let state = st
        .as_ref()
        .and_then(|st| st.get("state"))
        .and_then(Value::as_str);
    if !matches!(state, Some("idle") | Some("done")) {
        return no("waiting for the agent to finish its turn");
    }
    rex.type_text(block, text)?; // typed, not pasted: a pasted slash command is plain text
    nap(0.3);
    rex.key(block, "enter")?;
    Ok((true, None))
}

fn is(entry: &Entry, key: &str, text: &str) -> bool {
    entry.get(key).and_then(Value::as_str) == Some(text)
}

/// flush_pending(rex, project, world): retry messages that could not be
/// delivered earlier, oldest first. How many went. Under the project's
/// lock.
pub fn flush_pending(
    rex: &Rex,
    project: &Project,
    world: &World,
) -> std::result::Result<usize, Trouble> {
    let mut entries = migrate_log_to_mail(project)?;
    if !entries.iter().any(|(_, e)| is(e, "status", "pending")) {
        return Ok(0);
    }
    let mut delivered = 0;
    let mut stuck: HashSet<String> = HashSet::new();
    for (_, e) in entries
        .iter_mut()
        .filter(|(_, e)| is(e, "status", "pending"))
    {
        // An entry with no recipient or text of its own (not one rex-crew
        // wrote) is left as it is.
        let (Some(to), Some(text)) = (
            e.get("to").and_then(Value::as_str).map(str::to_string),
            e.get("text").and_then(Value::as_str).map(str::to_string),
        ) else {
            continue;
        };
        if stuck.contains(&to) {
            continue;
        }
        let control = e.get("control").is_some_and(truthy);
        let (ok, reason) = if control {
            deliver_control(rex, project, world, &to, &text)?
        } else {
            let from_outbox = is(e, "via", "outbox");
            try_deliver(rex, project, world, &to, &text, false, !from_outbox)?
        };
        if ok {
            e.insert("status".into(), json!("delivered"));
            e.insert("delivered_at".into(), json!(now_iso()));
            delivered += 1;
        } else {
            e.insert(
                "reason".into(),
                reason.map_or(Value::Null, |r| json!(logged_reason(&r))),
            );
            if !control {
                stuck.insert(to); // an agent command doesn't hold up messages
            }
        }
    }
    rewrite_log_changes(project, &entries)?;
    Ok(delivered)
}

/// project.outbox_for(sender): where a sender queues messages:
/// outbox/<project>/ under the root, so crews that share a directory never
/// read each other's messages. A sandboxed agent can only write inside its
/// own workspace, so a member whose cwd is outside the root (an absolute
/// "cwd") uses its own directory's .rex-crew/outbox/<project>/.
pub fn outbox_for(project: &Project, sender: &str) -> String {
    let mut base = project.root.clone();
    if let Some(member) = project.member(sender) {
        let cwd = member_cwd(project, member);
        if !is_within(&cwd, &project.root) {
            base = cwd;
        }
    }
    join_all(&[&base, CONFIG_DIR, OUTBOX_DIR, &project.name])
}

/// ignore_outbox(box): keep an outbox out of git. A repo crew's
/// .rex-crew/.gitignore (from init) already does; for any other .rex-crew
/// folder rex-crew made only for the outbox, ignore all of it.
fn ignore_outbox(outbox: &str) {
    let folder = dirname(&dirname(outbox)); // .rex-crew/ of .rex-crew/outbox/NAME
    let ignore = join(&folder, ".gitignore");
    if std::path::Path::new(&ignore).exists() || is_file(&join(&folder, CONFIG_FILE)) {
        return;
    }
    let _ = fs::write(&ignore, OUTBOX_ONLY_IGNORE);
}

/// write_outbox_at(outbox, sender, targets, text): leave messages in the
/// project for the relay to deliver. Agents that can't reach Rex (a
/// sandbox, or tools that run outside the pane) can still write inside the
/// project they work on. `outbox` is the folder outbox_for() gives: send
/// names it in its message as it writes, so it passes its own rather than
/// paying for outbox_for()'s path resolution twice.
pub fn write_outbox_at(outbox: &str, sender: &str, targets: &[&str], text: &str) -> Fs<()> {
    makedirs_named(outbox)?;
    ignore_outbox(outbox);
    for target in targets {
        let mut entry = Map::new();
        let id = token(4);
        entry.insert("id".into(), json!(id));
        entry.insert("at".into(), json!(now_iso()));
        entry.insert("from".into(), json!(sender));
        entry.insert("to".into(), json!(target));
        entry.insert("text".into(), json!(strip(text)));
        // "%020d" % (wall() * 1e6)
        let name = format!("{:020}-{}.json", (wall() * 1e6) as i128, id);
        let tmp = join(outbox, &format!(".{}.tmp", name));
        let text = dumps(&Value::Object(entry), Shape::Compact, false);
        let written = fs::write(&tmp, text).and_then(|_| fs::rename(&tmp, join(outbox, &name)));
        if let Err(err) = written {
            let _ = fs::remove_file(&tmp); // no half-written file left for a later run
            return Err(FsError { path: tmp, err });
        }
    }
    Ok(())
}

/// project.outbox(): the root's outbox folder. Older versions queued
/// messages right in it; they are still read from there.
pub fn outbox(project: &Project) -> String {
    join_all(&[&project.root, CONFIG_DIR, OUTBOX_DIR])
}

/// project.outboxes(): every folder the relay reads: this project's
/// subfolders, and the root's outbox itself for messages queued by older
/// versions.
pub fn outboxes(project: &Project) -> Vec<String> {
    let mut boxes = vec![outbox(project)];
    let names = std::iter::once("leader".to_string()).chain(project.members().iter().map(|m| {
        crate::project::get_str(m, "name")
            .unwrap_or_default()
            .to_string()
    }));
    for name in names {
        let found = outbox_for(project, &name);
        if !boxes.contains(&found) {
            boxes.push(found);
        }
    }
    boxes
}

/// outbox_files(project): every queued message file of the project, as
/// full paths, oldest first.
pub fn outbox_files(project: &Project) -> Vec<String> {
    let mut found: Vec<(String, String)> = Vec::new();
    for outbox in outboxes(project) {
        let Ok(names) = fs::read_dir(&outbox) else {
            continue;
        };
        for name in names.flatten() {
            // A name that isn't UTF-8 ends in ".json" as bytes or not at all.
            let name = name.file_name();
            let bytes = name.as_encoded_bytes();
            if bytes.ends_with(b".json") && !bytes.starts_with(b".") {
                let name = name.to_string_lossy().into_owned();
                found.push((name.clone(), join(&outbox, &name)));
            }
        }
    }
    found.sort_by(|a, b| a.0.cmp(&b.0));
    found.into_iter().map(|(_, path)| path).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn submit_delay_fixture() {
        let path = format!(
            "{}/../tests/fixtures/pure/submit_delay.json",
            env!("CARGO_MANIFEST_DIR")
        );
        let v: Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
        let cases = v["cases"].as_array().unwrap();
        assert!(cases.len() >= 35);
        for case in cases {
            let got = submit_delay(case["args"][0].as_object().unwrap());
            assert_eq!(Some(got), case["want"].as_f64(), "{}", case["name"]);
        }
    }

    #[test]
    fn the_log_rewritten_line_by_line_as_whole() {
        // Lines read_log() leaves out (not UTF-8, not an object, cut short,
        // empty) and keys in any order: rewriting the pending entries in
        // place gives the bytes reading and rewriting the whole log gives.
        let dir = std::env::temp_dir().join(format!("rex-crew-scan-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("p.log.jsonl").to_string_lossy().to_string();
        let mut raw: Vec<u8> = Vec::new();
        raw.extend_from_slice(b"{\"id\":\"a\",\"to\":\"dev\",\"status\":\"delivered\"}\n");
        raw.extend_from_slice(b"\xff\xfe not utf-8\n[1, 2]\n\n{\"cut\": \n");
        raw.extend_from_slice(
            b"{\"status\": \"pending\", \"to\": \"dev\", \"text\": \"\\u00e9\"}\n",
        );
        raw.extend_from_slice(b"{\"z\":1,\"a\":2}\r\n");
        raw.extend_from_slice(b"{\"status\":\"pending\",\"to\":\"rev\"}");
        fs::write(&path, &raw).unwrap();
        // As before: the whole log, changed, written whole.
        let mut whole: Vec<Entry> = raw.split(|b| *b == b'\n').filter_map(parse_entry).collect();
        let mut pending = Vec::new();
        scan_entries(&path, |i, e| {
            if is(&e, "status", "pending") {
                pending.push((i, e));
            }
        })
        .unwrap();
        assert_eq!(pending.iter().map(|(i, _)| *i).collect::<Vec<_>>(), [1, 3]);
        for (i, e) in pending.iter_mut() {
            e.insert("status".into(), json!("delivered"));
            whole[*i] = e.clone();
        }
        let want: String = whole.iter().map(line).collect();
        rewrite_entries(&path, &pending).unwrap();
        assert_eq!(fs::read_to_string(&path).unwrap(), want);
        let mut seen = 0;
        scan_entries(&dir.join("none").to_string_lossy(), |_, _| seen += 1).unwrap();
        assert_eq!(seen, 0); // no log: no entries
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn an_os_error_as_python_shows_it() {
        let e = FsError {
            path: "/the/file's".to_string(),
            err: std::io::Error::from_raw_os_error(13),
        };
        assert_eq!(
            os_error_str(&e),
            "[Errno 13] Permission denied: \"/the/file's\""
        );
        assert_eq!(
            Trouble::Os(e).shown(),
            "[Errno 13] Permission denied: \"/the/file's\""
        );
        assert_eq!(Trouble::Crew(CrewError("no".into())).shown(), "no");
    }
}
