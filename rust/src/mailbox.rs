//! Filing in the leader's mailbox and telling the leader (the Python's
//! "The leader's mailbox" section, its writing half; rust/src/mail.rs and
//! cmd/mail.rs read it).
//!
//! Messages to the leader are not typed into its prompt: they are kept, in
//! order of arrival, in NAME.mail.jsonl, one JSON line each, numbered under
//! the mailbox's lock M (taken alone or inside the project's lock L, never
//! the other way around). When the leader is idle with unread mail, one
//! line is typed, "[mail] 3 new from dev, reviewer: run `rex-crew mail
//! next`": once per batch, never into text the user is writing, and again
//! after 2, 5, then every 10 minutes if nothing was read.

use std::fs::{File, OpenOptions};
use std::io::{Read as _, Seek as _, SeekFrom, Write as _};
use std::os::fd::AsRawFd as _;
use std::os::unix::fs::{FileExt as _, OpenOptionsExt as _};

use serde_json::{json, Map, Value};

use crate::agents::{agent_of, cli, known_preset, leader_cfg, preset};
use crate::cmd::log::py_str;
use crate::cmd::mail::{is_read, mail_lock, number, read_mail, seq, whole, Message};
use crate::fsx::{makedirs_named, write_json, FsError};
use crate::ids::token;
use crate::jsonfmt::{dumps, Shape};
use crate::mail::{
    last_mail_seq, mail_path, mail_state, mail_state_path, parse_mail_line, unread_mail_count,
    MAIL_TAIL_CHUNK,
};
use crate::msglog::{
    is_plain_shell, log_message, pending_log, rewrite_log_changes, submit_delay, Entry, Trouble,
};
use crate::paths::dirname;
use crate::project::Project;
use crate::pyrepr::{py_eq, strip, truthy};
use crate::rex::{is_shell_process, Rex, World};
use crate::screen::{prompt_input, Input};
use crate::timefmt::{nap, now_iso, wall};

type Fs<T> = std::result::Result<T, FsError>;

/// Bytes from the end searched for a message's source id.
const MAIL_SRC_SCAN: u64 = 1 << 20;

/// mail_with_src(project, src, sender, text): the message filed from source
/// src by sender with text (two sources that happen to share an id stay
/// apart), looking back MAIL_SRC_SCAN bytes from the end of the mailbox: a
/// retry after a crash comes soon after the first try, so the first one is
/// near the end. The line the look-back starts in is read whole, however
/// long it is.
fn mail_with_src(
    project: &Project,
    src: &str,
    sender: &Value,
    text: &str,
) -> std::io::Result<Option<Message>> {
    let mut f = match File::open(mail_path(project)) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    let size = f.seek(SeekFrom::End(0))?;
    let mut start = size.saturating_sub(MAIL_SRC_SCAN);
    while start > 0 {
        // Back to the start of the line it falls in.
        let step = MAIL_TAIL_CHUNK.min(start);
        let mut buf = vec![0u8; step as usize];
        f.read_exact_at(&mut buf, start - step)?;
        if let Some(nl) = buf.iter().rposition(|b| *b == b'\n') {
            start = start - step + nl as u64 + 1;
            break;
        }
        start -= step;
    }
    f.seek(SeekFrom::Start(start))?;
    let mut tail = Vec::new();
    f.read_to_end(&mut tail)?;
    // json.dumps(src): what the line holds when src is ASCII, as every src
    // rex-crew makes is.
    let needle = dumps(&json!(src), Shape::CompactAscii, false).into_bytes();
    let holds = |line: &[u8]| line.windows(needle.len()).any(|w| w == needle.as_slice());
    for line in tail.split(|b| *b == b'\n').rev() {
        if !holds(line) {
            continue;
        }
        let Some(msg) = parse_mail_line(line) else {
            continue;
        };
        if msg.get("src").and_then(Value::as_str) != Some(src)
            || !py_eq(msg.get("from").unwrap_or(&Value::Null), sender)
            || msg.get("text").and_then(Value::as_str) != Some(strip(text))
        {
            continue;
        }
        return Ok(Some(msg));
    }
    Ok(None)
}

/// What a message is filed with besides its sender and text.
#[derive(Default, Clone, Copy)]
pub struct Filing<'a> {
    /// When it was sent, if that was earlier than now (an outbox file, an
    /// old log entry).
    pub sent_at: Option<&'a Value>,
    /// "outbox" or "migrated".
    pub via: Option<&'a str>,
    /// Where it came from (a log entry, an outbox file, a send). A message
    /// whose src is already in the mailbox isn't filed again: a crash after
    /// filing but before the source was marked done (the log rewritten, the
    /// outbox file removed) must not make a second copy.
    pub src: Option<&'a str>,
}

/// mail_message(project, sender, text, sent_at, via, src): file a message
/// in the leader's mailbox and log it. Its record. Callers hold the
/// project's lock (the log is rewritten under it); the mailbox's lock
/// orders the numbers. Only a failure to file is Err; a failure to log is
/// left at that.
pub fn mail_message(project: &Project, sender: &Value, text: &str, how: Filing) -> Fs<Message> {
    let path = mail_path(project);
    let failed = |err| FsError {
        path: path.clone(),
        err,
    };
    makedirs_named(&dirname(&path))?;
    let text = strip(text);
    let msg = {
        let _lock = mail_lock(project)?;
        if let Some(src) = how.src.filter(|s| !s.is_empty()) {
            if let Some(done) = mail_with_src(project, src, sender, text).map_err(failed)? {
                return Ok(done);
            }
        }
        let mut msg = Map::new();
        let next = last_mail_seq(project).map_err(failed)? + 1;
        msg.insert("seq".into(), number(next));
        msg.insert("id".into(), json!(token(4)));
        msg.insert("at".into(), json!(now_iso()));
        msg.insert("from".into(), sender.clone());
        msg.insert("text".into(), json!(text));
        if let Some(src) = how.src.filter(|s| !s.is_empty()) {
            msg.insert("src".into(), json!(src));
        }
        if let Some(sent_at) = how
            .sent_at
            .filter(|s| truthy(s) && Some(*s) != msg.get("at"))
        {
            msg.insert("sent_at".into(), sent_at.clone());
        }
        if let Some(via) = how.via.filter(|v| !v.is_empty()) {
            msg.insert("via".into(), json!(via));
        }
        let mut data = dumps(&Value::Object(msg.clone()), Shape::Compact, false).into_bytes();
        data.push(b'\n');
        // os.open(path, O_RDWR | O_APPEND | O_CREAT, 0o600)
        let mut f = OpenOptions::new()
            .read(true)
            .append(true)
            .create(true)
            .mode(0o600)
            .open(&path)
            .map_err(failed)?;
        let size = f.metadata().map_err(failed)?.len();
        if size > 0 {
            let mut last = [0u8; 1];
            let n = f.read_at(&mut last, size - 1).map_err(failed)?;
            if n != 1 || last[0] != b'\n' {
                data.insert(0, b'\n'); // don't glue onto a line cut short
            }
        }
        f.write_all(&data).map_err(failed)?;
        // os.fsync(fd): the plain call (File::sync_all asks macOS for a
        // full flush of the disk, which the Python doesn't).
        if unsafe { libc::fsync(f.as_raw_fd()) } != 0 {
            return Err(failed(std::io::Error::last_os_error()));
        }
        msg
    };
    if how.via != Some("migrated") {
        // The old entry itself becomes "mailed".
        let mut entry = Map::new();
        entry.insert("id".into(), msg["id"].clone());
        entry.insert("at".into(), msg["at"].clone());
        entry.insert("from".into(), sender.clone());
        entry.insert("to".into(), json!("leader"));
        entry.insert("text".into(), msg["text"].clone());
        entry.insert("status".into(), json!("mailed"));
        entry.insert("mail".into(), msg["seq"].clone());
        if let Some(via) = how.via.filter(|v| !v.is_empty()) {
            entry.insert("via".into(), json!(via));
        }
        // The mailbox has it; the log is only the record.
        let _ = log_message(project, &entry);
    }
    Ok(msg)
}

/// sha1(json.dumps([at, from, text]))'s first 12 hex digits: the source id
/// of a log entry that has no id of its own.
fn entry_digest(e: &Entry) -> String {
    let field = |key: &str| e.get(key).cloned().unwrap_or(Value::Null);
    let text = dumps(
        &json!([field("at"), field("from"), field("text")]),
        Shape::CompactAscii,
        false,
    );
    let mut hex = sha1_smol::Sha1::from(text.as_bytes()).digest().to_string();
    hex.truncate(12);
    hex
}

/// migrate_pending_to_mail(project, entries): messages an older rex-crew
/// left pending for the leader go to the mailbox. Changes entries in place;
/// true if any moved.
fn migrate_pending_to_mail<'a>(
    project: &Project,
    entries: impl Iterator<Item = &'a mut Entry>,
) -> Fs<bool> {
    let mut moved = false;
    for e in entries {
        let pending = e.get("status").and_then(Value::as_str) == Some("pending")
            && e.get("to").and_then(Value::as_str) == Some("leader")
            && !e.get("control").is_some_and(truthy);
        if !pending {
            continue;
        }
        // An id or a text that isn't text (a log changed by hand) counts
        // as none.
        let id = e
            .get("id")
            .and_then(Value::as_str)
            .filter(|id| !id.is_empty());
        let src = format!("log:{}", id.map_or_else(|| entry_digest(e), str::to_string));
        let sender = e
            .get("from")
            .filter(|f| truthy(f))
            .cloned()
            .unwrap_or(json!("?"));
        // strip_from(sender, text): an old entry's text began "[from X] ".
        let text = e.get("text").and_then(Value::as_str).unwrap_or("");
        let prefix = format!("[from {}] ", py_str(e.get("from")));
        let text = text
            .strip_prefix(prefix.as_str())
            .unwrap_or(text)
            .to_string();
        let msg = mail_message(
            project,
            &sender,
            &text,
            Filing {
                sent_at: e.get("at"),
                via: Some("migrated"),
                src: Some(&src),
            },
        )?;
        e.insert("status".into(), json!("mailed"));
        e.insert("mail".into(), msg["seq"].clone());
        e.insert(
            "mailed_at".into(),
            msg.get("at").cloned().unwrap_or(Value::Null),
        );
        e.shift_remove("reason");
        moved = true;
    }
    Ok(moved)
}

/// migrate_log_to_mail(project): migrate_pending_to_mail on the message
/// log; its entries. Under the project's lock.
pub fn migrate_log_to_mail(project: &Project) -> Fs<Vec<(usize, Entry)>> {
    let mut pending = pending_log(project)?;
    if migrate_pending_to_mail(project, pending.iter_mut().map(|(_, e)| e))? {
        rewrite_log_changes(project, &pending)?;
    }
    Ok(pending) // with the reports now mailed
}

/// mail_notice(project, unread): the line typed into the leader's prompt.
fn mail_notice(project: &Project, unread: &[Message]) -> String {
    let mut senders: Vec<&Value> = Vec::new();
    for m in unread {
        let from = m.get("from").unwrap_or(&Value::Null);
        // `not in`: by ==, so 1, 1.0 and true are one sender.
        if !senders.iter().any(|s| py_eq(s, from)) {
            senders.push(from);
        }
    }
    let names: Vec<String> = senders.iter().map(|s| py_str(Some(s))).collect();
    format!(
        "[mail] {} new from {}: run `{} mail next`",
        unread.len(),
        names.join(", "),
        cli(project)
    )
}

/// iso_time(text): seconds since the epoch for an ISO time with any
/// fraction and zone ("Z", "+09:00", "-0500", none), or None: for text of
/// another form, and for one of this form that is no time (the 13th month).
///
///   (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?$
pub fn iso_time(text: &str) -> Option<f64> {
    let b = text.strip_suffix('\n').unwrap_or(text).as_bytes();
    let digits = |from: usize, n: usize| -> Option<i64> {
        let part = b.get(from..from + n)?;
        part.iter()
            .all(u8::is_ascii_digit)
            .then(|| part.iter().fold(0i64, |v, d| v * 10 + i64::from(d - b'0')))
    };
    let shape = b"0000-00-00T00:00:00";
    if b.len() < shape.len() {
        return None;
    }
    for (i, c) in shape.iter().enumerate() {
        if *c != b'0' && b[i] != *c {
            return None;
        }
    }
    let (year, month, day) = (digits(0, 4)?, digits(5, 2)?, digits(8, 2)?);
    let (hour, minute, second) = (digits(11, 2)?, digits(14, 2)?, digits(17, 2)?);
    // What strptime and datetime take: a day the month has, a second up
    // to 59 (strptime reads 60 and 61 too, which datetime then refuses).
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let month_days = [
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    if year < 1
        || !(1..=12).contains(&month)
        || day < 1
        || day > month_days[(month - 1) as usize]
        || hour > 23
        || minute > 59
        || second > 59
    {
        return None;
    }
    let mut rest = &b[shape.len()..];
    let mut fraction = 0.0;
    if rest.first() == Some(&b'.') {
        let n = rest[1..].iter().take_while(|c| c.is_ascii_digit()).count();
        if n == 0 {
            return None;
        }
        fraction = std::str::from_utf8(&rest[..n + 1])
            .ok()?
            .parse::<f64>()
            .ok()?;
        rest = &rest[n + 1..];
    }
    let mut offset = 0i64;
    match rest {
        [] | [b'Z'] => {}
        [sign @ (b'+' | b'-'), zone @ ..] => {
            let zone: Vec<u8> = match zone {
                [h1, h2, b':', m1, m2] | [h1, h2, m1, m2] => vec![*h1, *h2, *m1, *m2],
                _ => return None,
            };
            if !zone.iter().all(u8::is_ascii_digit) {
                return None;
            }
            let d = |i: usize| i64::from(zone[i] - b'0');
            offset = (d(0) * 10 + d(1)) * 3600 + (d(2) * 10 + d(3)) * 60;
            if *sign == b'-' {
                offset = -offset;
            }
        }
        _ => return None,
    }
    // Days since 1970-01-01 (the proleptic Gregorian calendar).
    let y = year - i64::from(month <= 2);
    let era = y.div_euclid(400);
    let yoe = y - era * 400;
    let mp = (month + 9) % 12;
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = era * 146_097 + doe - 719_468;
    let secs = days * 86_400 + hour * 3600 + minute * 60 + second - offset;
    Some(secs as f64 + fraction)
}

/// notice_time(notice): when the last notice was typed, as wall(); 0 for
/// another type (a mail state changed by hand).
fn notice_time(notice: &Map<String, Value>) -> f64 {
    match notice.get("time") {
        Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0),
        _ => 0.0,
    }
}

/// notice_count(notice, key): a count the last notice recorded; one of
/// another type reads as 0, as mail_state() reads its own counts.
fn notice_count(notice: &Map<String, Value>, key: &str) -> i128 {
    notice.get(key).and_then(whole).unwrap_or(0).max(0)
}

/// leader_saw_notice(notice, st): whether the leader's turn started after
/// the notice: it is busy now, or its state changed since the notice was
/// typed.
fn leader_saw_notice(notice: &Map<String, Value>, st: Option<&Map<String, Value>>) -> bool {
    if notice.get("seen").is_some_and(truthy) {
        return true;
    }
    let state = st.and_then(|st| st.get("state")).filter(|s| !s.is_null());
    if state.is_some_and(|s| !matches!(s.as_str(), Some("idle") | Some("done"))) {
        return true;
    }
    let at = st
        .and_then(|st| st.get("at"))
        .filter(|at| truthy(at))
        .and_then(|at| iso_time(&py_str(Some(at))));
    at.is_some_and(|at| at > notice_time(notice))
}

/// Seconds before a notice is repeated: the 1st, 2nd and every later time.
const MAIL_NOTICE_BACKOFF: [f64; 3] = [120.0, 300.0, 600.0];

fn notice_backoff(repeats: i128) -> f64 {
    MAIL_NOTICE_BACKOFF[repeats.clamp(0, 2) as usize]
}

/// leader_typing(rex, project, block, agent): true when the leader's input
/// line has text the user hasn't sent.
fn leader_typing(rex: &Rex, project: &Project, block: &str, agent: &str) -> bool {
    let preset = known_preset(project, agent);
    let Some(marker) = preset
        .as_ref()
        .and_then(|p| p.get("input_marker"))
        .and_then(Value::as_str)
        .filter(|m| !m.is_empty())
    else {
        return false; // no way to tell for this agent
    };
    match rex.screen_vt(block) {
        Ok(vt) => prompt_input(vt.as_deref(), marker) == Some(Input::Text),
        Err(_) => false,
    }
}

/// leader_prompt_empty(rex, project, block, agent): whether the leader's
/// prompt is seen empty: false whenever it can't be told (an agent without
/// an input marker, no screen, no cursor in the input box), the safe answer
/// before anything is typed over it or the agent is stopped.
pub fn leader_prompt_empty(rex: &Rex, project: &Project, block: &str, agent: &str) -> bool {
    let preset = known_preset(project, agent);
    let Some(marker) = preset
        .as_ref()
        .and_then(|p| p.get("input_marker"))
        .and_then(Value::as_str)
        .filter(|m| !m.is_empty())
    else {
        return false;
    };
    match rex.screen_vt(block) {
        Ok(vt) => prompt_input(vt.as_deref(), marker) == Some(Input::Empty),
        Err(_) => false,
    }
}

/// notify_leader(rex, project, world): type a mail notice into the
/// leader's prompt when the rules allow it. True if one was typed. Under
/// the project's lock.
pub fn notify_leader(
    rex: &Rex,
    project: &Project,
    world: &World,
) -> std::result::Result<bool, Trouble> {
    let mail_err = |err| FsError {
        path: mail_path(project),
        err,
    };
    if unread_mail_count(project).map_err(mail_err)? == 0 || is_plain_shell(project, "leader")? {
        return Ok(false);
    }
    let slot = project.slot("leader");
    let text = |key: &str| slot.and_then(|s| s.get(key)).and_then(Value::as_str);
    let Some(block) = text("block_id").filter(|b| world.alive(Some(b))) else {
        return Ok(false);
    };
    let proc = world.proc(Some(block))?;
    if proc.is_none() || is_shell_process(proc.as_ref()) {
        return Ok(false);
    }
    let st = rex.program_state(block, text("session"))?;
    let state = st
        .as_ref()
        .and_then(|st| st.get("state"))
        .filter(|s| !s.is_null());
    let agent = agent_of(&leader_cfg(project)).to_string();
    let (unread, repeats, reads) = {
        let _lock = mail_lock(project)?;
        let mut ms = mail_state(project);
        let unseen = ms
            .get("notice")
            .and_then(Value::as_object)
            .filter(|n| !n.get("seen").is_some_and(truthy))
            .is_some_and(|n| leader_saw_notice(n, st.as_ref()));
        if unseen {
            if let Some(Value::Object(notice)) = ms.get_mut("notice") {
                notice.insert("seen".into(), json!(true));
            }
            write_json(&mail_state_path(project), &Value::Object(ms.clone()))?;
        }
        match state {
            None => {
                // An agent known to report its state (Claude Code, Codex,
                // OpenCode) isn't ready without one: a startup question, a
                // crash. Only a custom agent, which may never report, gets
                // notices by the same rules.
                let preset = preset(project, &agent)?;
                let reports = |key: &str| preset.get(key).is_some_and(truthy);
                if reports("reports_state") || reports("status_required") {
                    return Ok(false);
                }
            }
            // Never into a busy, blocked or failed leader.
            Some(s) if !matches!(s.as_str(), Some("idle") | Some("done")) => return Ok(false),
            Some(_) => {}
        }
        let unread: Vec<Message> = read_mail(project)?
            .into_iter()
            .filter(|m| !is_read(&ms, seq(m)))
            .collect();
        let Some(newest) = unread.last().map(seq) else {
            return Ok(false);
        };
        let reads = ms.get("reads").and_then(whole).unwrap_or(0);
        let mut repeats = 0;
        if let Some(notice) = ms
            .get("notice")
            .and_then(Value::as_object)
            .filter(|n| !n.is_empty())
        {
            let read_since = reads > notice_count(notice, "reads");
            let new_since = newest > notice_count(notice, "seq");
            if read_since || (new_since && notice.get("seen").is_some_and(truthy)) {
                // Tell it now.
            } else if wall() - notice_time(notice)
                >= notice_backoff(notice_count(notice, "repeats"))
            {
                // Seen but not acted on, or swallowed (no turn followed it),
                // and nothing read since: say it again, less and less often.
                repeats = notice_count(notice, "repeats") + 1;
            } else {
                return Ok(false);
            }
        }
        (unread, repeats, reads)
    };
    if leader_typing(rex, project, block, &agent) {
        // The user is writing to the leader: a notice would land in their
        // text. Nothing is recorded, so the relay asks again next tick.
        return Ok(false);
    }
    let started = wall();
    rex.paste(block, &mail_notice(project, &unread))?;
    let preset = preset(project, &agent)?;
    nap(submit_delay(&preset));
    rex.key(block, "enter")?;
    let _lock = mail_lock(project)?;
    let mut ms = mail_state(project);
    let mut notice = Map::new();
    notice.insert("at".into(), json!(now_iso()));
    notice.insert("time".into(), json!(started));
    notice.insert("seq".into(), number(unread.last().map_or(0, seq)));
    notice.insert("count".into(), json!(unread.len()));
    notice.insert("reads".into(), number(reads));
    notice.insert("seen".into(), json!(false));
    notice.insert("repeats".into(), number(repeats));
    ms.insert("notice".into(), Value::Object(notice));
    write_json(&mail_state_path(project), &Value::Object(ms))?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso_time_fixture() {
        let path = format!(
            "{}/../tests/fixtures/pure/iso_time.json",
            env!("CARGO_MANIFEST_DIR")
        );
        let v: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let cases = v["cases"].as_array().unwrap();
        assert!(cases.len() >= 46);
        for case in cases {
            let got = iso_time(case["args"][0].as_str().unwrap());
            assert_eq!(got, case["want"].as_f64(), "{}", case["name"]);
        }
    }

    #[test]
    fn the_digest_of_an_entry_without_an_id() {
        let e: Entry = serde_json::from_str(
            r#"{"at": "2025-12-31T10:01:00Z", "from": "rev", "text": "no id 한글"}"#,
        )
        .unwrap();
        // hashlib.sha1(json.dumps([at, from, text]).encode()).hexdigest()[:12]
        assert_eq!(entry_digest(&e), "09e1c1532a40");
    }

    #[test]
    fn back_off() {
        assert_eq!(
            [-1, 0, 1, 2, 3, 99].map(notice_backoff),
            [120.0, 120.0, 300.0, 600.0, 600.0, 600.0]
        );
    }
}
