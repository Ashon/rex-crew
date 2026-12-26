//! `rex-crew send`: a message to crew members or the leader. Delivered now
//! when Rex is in reach; otherwise left in the project's outbox for the
//! relay. A message to the leader goes to its mailbox instead.

use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::io::Read as _;
use std::os::unix::ffi::OsStrExt;

use serde_json::{json, Map};

use crate::agents::{agent_of, preset};
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::strerror;
use crate::identity::{caller_identity, check_sender};
use crate::ids::token;
use crate::mailbox::{mail_message, migrate_log_to_mail, notify_leader, Filing};
use crate::msglog::{
    flush_pending, format_message, log_message, logged_reason, os_error_str, outbox_for,
    try_deliver, write_outbox_at,
};
use crate::out;
use crate::project::{get_str, NoLock, Project};
use crate::pyrepr::{os_repr, strip, truthy};
use crate::relay::ensure_relay;
use crate::rex::{Rex, World};
use crate::timefmt::now_iso;

const USAGE: &str = "usage: rex-crew send [-h] [--from SENDER] [--force] to [message ...]";
const HELP: &str = "send a message to crew members or the leader

positional arguments:
  to             crew name, comma list, `leader`, or `all`
  message        the message (default: read stdin)

options:
  -h, --help     show this help message and exit
  --from SENDER  sender name to show (default: this pane)
  --force        deliver even if the agent waits on the user
";

/// How a message to one target ended.
#[derive(Clone, PartialEq)]
pub enum Status {
    Delivered,
    /// With its mailbox number, "#7".
    Mailed(String),
    /// Kept in the log and retried; with the reason.
    Pending(Option<String>),
    /// Left in an outbox; with why.
    Outbox(String),
}

/// message_text(words): the message of `send` and `report`: its words, or
/// else all of stdin, with \r\n and a lone \r as \n. A message that isn't
/// valid UTF-8 is refused before anything is written: neither the mailbox,
/// the log nor an outbox file can hold it.
fn message_text(words: &[OsString]) -> Result<String> {
    let refused = || crew_err!("the message isn't valid UTF-8");
    if !words.is_empty() {
        let words: Option<Vec<&str>> = words.iter().map(|w| w.to_str()).collect();
        return Ok(words.ok_or_else(refused)?.join(" "));
    }
    let mut bytes = Vec::new();
    // A closed stdin reads as an empty one.
    std::io::stdin()
        .read_to_end(&mut bytes)
        .map_err(|e| crew_err!("{}", strerror(&e)))?;
    let text = String::from_utf8(bytes).map_err(|_| refused())?;
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

/// The leader's copy, filed under the project's lock like every change to
/// the message log; reports an older rex-crew left pending go in first, as
/// they came first. Ok(None) when nothing was filed because the state
/// folder isn't writable here (the Python's OSError): the outbox takes it.
fn file_for_leader(project: &mut Project, sender: &str, text: &str) -> Result<Option<String>> {
    let locked = match project.try_lock() {
        Ok(locked) => locked,
        Err(NoLock::State(e)) => return Err(e),
        Err(NoLock::File(_) | NoLock::Flock(_)) => return Ok(None),
    };
    if migrate_log_to_mail(&locked).is_err() {
        return Ok(None);
    }
    let src = format!("send:{}", token(16));
    let how = Filing {
        src: Some(&src),
        ..Filing::default()
    };
    Ok(mail_message(&locked, &json!(sender), text, how)
        .ok()
        .map(|msg| format!("#{}", msg["seq"])))
}

/// send_message(project, sender, targets, text, force): how it ended for
/// each target, in the targets' order.
pub fn send_message(
    project: &mut Project,
    sender: &str,
    targets: &[String],
    text: &str,
    force: bool,
) -> Result<Vec<(String, Status)>> {
    let mut results: HashMap<&str, Status> = HashMap::new();
    let mut direct: Vec<&str> = targets
        .iter()
        .map(String::as_str)
        .filter(|t| *t != "leader")
        .collect();
    let mut mailed = false;
    if targets.iter().any(|t| t == "leader") {
        match file_for_leader(project, sender, text)? {
            Some(number) => {
                results.insert("leader", Status::Mailed(number));
                mailed = true;
            }
            None => direct.push("leader"),
        }
    }
    let listed = |results: &HashMap<&str, Status>| -> Vec<(String, Status)> {
        targets
            .iter()
            .filter_map(|t| Some((t.clone(), results.get(t.as_str())?.clone())))
            .collect()
    };
    let rex = Rex::new();
    let world = match &rex {
        Ok(rex) => World::new(rex).map(|world| (rex, world)),
        Err(e) => Err(crew_err!("{}", e)),
    };
    let (rex, world) = match world {
        Ok(found) => found,
        Err(e) => {
            let outbox = outbox_for(project, sender);
            if !direct.is_empty() {
                write_outbox_at(&outbox, sender, &direct, text).map_err(|oe| {
                    crew_err!(
                        "Rex is out of reach ({}) and {} is not writable ({})",
                        e,
                        outbox,
                        os_error_str(&oe)
                    )
                })?;
            }
            for t in &direct {
                results.insert(
                    t,
                    Status::Outbox(format!(
                        "Rex is out of reach from here; the project's relay delivers it from {}",
                        outbox
                    )),
                );
            }
            if mailed {
                ensure_relay(project, None, true)?; // it tells the leader
            }
            return Ok(listed(&results));
        }
    };
    {
        let locked = project.lock()?;
        if let Err(e) = flush_pending(rex, &locked, &world) {
            if !mailed {
                return Err(e.into());
            }
            // The leader's copy is filed: failing now would make a retry
            // file it twice. The older messages wait for the relay.
            out::eprint(&format!(
                "rex-crew: warning: older pending messages weren't retried ({}); the relay tries \
                 again\n",
                e.shown()
            ));
        }
        for target in &direct {
            if *target == "leader" {
                // The mailbox wasn't writable.
                let outbox = outbox_for(&locked, sender);
                write_outbox_at(&outbox, sender, &[target], text)?;
                results.insert(
                    target,
                    Status::Outbox(format!(
                        "the leader's mailbox isn't writable from here; the relay files it from {}",
                        outbox
                    )),
                );
                continue;
            }
            let body = format_message(&locked, sender, target, text)?;
            let (ok, reason) = try_deliver(rex, &locked, &world, target, &body, force, true)?;
            let mut entry = Map::new();
            entry.insert("id".into(), json!(token(4)));
            entry.insert("at".into(), json!(now_iso()));
            entry.insert("from".into(), json!(sender));
            entry.insert("to".into(), json!(target));
            entry.insert("text".into(), json!(body));
            entry.insert(
                "status".into(),
                json!(if ok { "delivered" } else { "pending" }),
            );
            if let Some(reason) = reason.as_deref().filter(|r| !r.is_empty()) {
                entry.insert("reason".into(), json!(logged_reason(reason)));
            }
            log_message(&locked, &entry)?;
            results.insert(
                target,
                if ok {
                    Status::Delivered
                } else {
                    Status::Pending(reason)
                },
            );
        }
        if mailed {
            if let Err(e) = notify_leader(rex, &locked, &world) {
                // It is filed; a failure here must not look like a failed
                // send (a retry would file it twice). The relay tries again.
                out::eprint(&format!(
                    "rex-crew: warning: the leader wasn't told about its mail yet ({}); the \
                     relay tries again\n",
                    e.shown()
                ));
            }
        }
    }
    // Not under the lock: stopping a relay stuck on old code takes it.
    ensure_relay(project, None, true)?;
    Ok(listed(&results))
}

/// The members' names, as an error lists them.
fn crew_names(project: &Project) -> String {
    let names: Vec<&str> = project
        .members()
        .iter()
        .filter_map(|m| get_str(m, "name"))
        .collect();
    if names.is_empty() {
        "none".to_string()
    } else {
        names.join(", ")
    }
}

/// Who `to` names: everyone with an agent but the sender, or the names of
/// a comma list.
fn targets(project: &Project, to: &OsStr, sender: &str) -> Result<Vec<String>> {
    if to == "all" {
        let mut found = Vec::new();
        for m in project.members() {
            let name = get_str(m, "name").unwrap_or_default();
            let starts = preset(project, agent_of(m))?
                .get("start")
                .is_some_and(truthy);
            if starts && name != sender {
                found.push(name.to_string());
            }
        }
        return Ok(found);
    }
    let mut found = Vec::new();
    for piece in to
        .as_bytes()
        .split(|b| *b == b',')
        .filter(|p| !p.is_empty())
    {
        // A name that isn't UTF-8 is nobody's.
        match std::str::from_utf8(piece) {
            Ok(name) if name == "leader" || project.member(name).is_some() => {
                found.push(name.to_string())
            }
            _ => {
                return Err(crew_err!(
                    "no crew member named {} (crew: {})",
                    os_repr(piece),
                    crew_names(project)
                ))
            }
        }
    }
    Ok(found)
}

/// cmd_send(args); `report` is this with "leader" and no force.
pub fn send(
    inv: &Invocation,
    to: &OsStr,
    sender: Option<&OsStr>,
    words: &[OsString],
    force: bool,
) -> Result<()> {
    let mut project = super::resolve(inv)?;
    let sender = match sender {
        Some(s) => s
            .to_str()
            .ok_or_else(|| crew_err!("--from isn't valid UTF-8"))?,
        None => "",
    };
    check_sender(&project, sender, "a message")?;
    let sender = if sender.is_empty() {
        caller_identity(&project)?
    } else {
        sender.to_string()
    };
    let text = message_text(words)?;
    if strip(&text).is_empty() {
        return Err(crew_err!("empty message"));
    }
    let targets = targets(&project, to, &sender)?;
    let results = send_message(&mut project, &sender, &targets, &text, force)?;
    let mut failed = false;
    let mut lines = String::new();
    for (target, status) in results {
        lines += &match status {
            Status::Delivered => format!("delivered to {}\n", target),
            Status::Mailed(number) => format!(
                "delivered to {} (mailbox {}; the leader reads it when its turn is over)\n",
                target, number
            ),
            Status::Outbox(why) => format!("queued for {}: {}\n", target, why),
            Status::Pending(reason) => {
                failed = true;
                format!(
                    "not delivered to {} yet: {}\n",
                    target,
                    reason.as_deref().unwrap_or("None")
                )
            }
        };
    }
    if failed {
        lines += "the project's relay retries it every few seconds (`rex-crew log --pending`)\n";
    }
    out::print(&lines);
    if failed {
        out::exit(3);
    }
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::pos("to"))
        .arg(Arg::pos("message").star())
        .arg(Arg::opt(&["--from"]).dest("sender"))
        .arg(Arg::flag(&["--force"]))
        .intermixed()
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    let to = args.text("to").unwrap_or_default().to_os_string();
    super::ended(send(
        inv,
        &to,
        args.text("sender"),
        args.list("message").unwrap_or_default(),
        args.flag("force"),
    ));
}
