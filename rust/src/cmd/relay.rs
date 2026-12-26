//! `rex-crew relay`: the project's background loop (rust-port.md 6.3). Each
//! tick, under the project's lock: older reports in the log go to the
//! leader's mailbox, the outbox files are delivered, pending messages are
//! retried, the leader hears of new mail, and what a re-crew left for later
//! is done. Outside the lock: the re-crew's role notes, and the status
//! snapshot the status lines read. It stops when `close` asks (the stop
//! file), when the project's panes have been gone for a minute, and
//! restarts itself when rex-crew on disk is replaced by a version that
//! runs.
//!
//! Typing only happens under the lock, and only between the stop checks,
//! so a relay told to stop types nothing more.

use std::fs::{File, OpenOptions};
use std::os::unix::fs::MetadataExt as _;
use std::os::unix::process::CommandExt as _;
use std::process::Command;

use serde_json::{json, Map, Value};

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::cmd::send::send_message;
use crate::error::Result;
use crate::fsx::{read_json, FsError};
use crate::ids::token;
use crate::mailbox::{mail_message, migrate_log_to_mail, notify_leader, Filing};
use crate::msglog::{
    flush_pending, format_message, is_plain_shell, log_message, outbox_files, target_agent,
    try_deliver, Entry,
};
use crate::out;
use crate::paths::{basename, dirname, is_file, join_all};
use crate::project::{load_project_by_name, Project};
use crate::pyrepr::{repr, strip, truthy};
use crate::recrew::{apply_recrew_pending, recrew_done_text};
use crate::relay::{drop_relay_stop, relay_lock_path, relay_stop_path, smoke_run, smoke_test};
use crate::rex::{Rex, World};
use crate::rows::{member_rows, remember_launched};
use crate::selfstart::{environ, self_command, stable_script};
use crate::sessions::sync_sessions;
use crate::snapshot::write_snapshot;
use crate::tabs::project_window;
use crate::timefmt::{nap, now_iso, wall};

const USAGE: &str = "usage: rex-crew relay [-h] [--once]";
const HELP: &str = "deliver queued messages in the background (started by up, open and status)

options:
  -h, --help  show this help message and exit
  --once      deliver what is queued, then exit
";

/// Seconds between the relay's status snapshots (and ticks).
const SNAPSHOT_EVERY: f64 = 3.0;
/// Seconds between checks for a new rex-crew on disk.
const RELAY_CODE_CHECK: f64 = 5.0;
/// Seconds between the checks that the project's panes are there, and
/// between session syncs.
const CHECK_EVERY: f64 = 10.0;
/// Checks without the project's panes before the relay stops.
const GONE_CHECKS: u32 = 6;

/// One line of the relay's log: "AT relay PID: TEXT".
fn say(text: &str) {
    out::print(&format!(
        "{} relay {}: {}\n",
        now_iso(),
        std::process::id(),
        text
    ));
}

/// reload_project(project): the same crew read again, wherever it lives now
/// (`move` changes the path).
pub fn reload_project(project: &Project) -> Result<Project> {
    if is_file(&project.config_path) {
        return Project::load(&project.config_path);
    }
    load_project_by_name(&project.name)
}

fn remove(path: &str) -> Result<()> {
    std::fs::remove_file(path).map_err(|err| {
        FsError {
            path: path.to_string(),
            err,
        }
        .into()
    })
}

/// "%s" % value, for a field of an outbox file (which anyone may write).
fn shown(value: &Value) -> String {
    crate::cmd::log::py_str(Some(value))
}

/// process_outbox(rex, project, world): deliver the messages agents left in
/// the project's outboxes, oldest first. Each file is removed once its
/// message is delivered, filed in the leader's mailbox, or logged as turned
/// down; a message for a member that can't take it now stays for the next
/// tick, and so does every later one for that member (the order holds).
fn process_outbox(rex: &Rex, project: &Project, world: &World) -> Result<()> {
    let mut stuck: Vec<String> = Vec::new();
    for path in outbox_files(project) {
        // Unreadable, not JSON, or not an object: nothing to deliver.
        let msg: Map<String, Value> = match read_json(&path) {
            Ok(Some(Value::Object(msg))) => msg,
            _ => Map::new(),
        };
        let field = |key: &str| msg.get(key).cloned().unwrap_or(Value::Null);
        let (sender, target) = (field("from"), field("to"));
        let text = match msg.get("text") {
            Some(Value::String(text)) => strip(text).to_string(),
            _ => String::new(),
        };
        let id = msg.get("id").filter(|v| truthy(v));
        let mut entry = Entry::new();
        entry.insert("id".into(), id.cloned().unwrap_or_else(|| json!(token(4))));
        entry.insert(
            "at".into(),
            msg.get("at")
                .filter(|v| truthy(v))
                .cloned()
                .unwrap_or_else(|| json!(now_iso())),
        );
        entry.insert("from".into(), sender.clone());
        entry.insert("to".into(), target.clone());
        entry.insert("via".into(), json!("outbox"));
        let removed = match project.state.get("recrew_removed") {
            Some(Value::Object(removed)) => removed.clone(),
            _ => Map::new(),
        };
        let sender_name = sender.as_str().unwrap_or("");
        let target_name = target.as_str().unwrap_or("");
        let sender_gone = sender.is_string() && removed.contains_key(sender_name);
        let target_gone = target.is_string() && removed.contains_key(target_name);
        let known = sender_name == "leader" || project.member(sender_name).is_some();
        let mut problem = None;
        if text.is_empty() {
            problem = Some("empty or unreadable message".to_string());
        } else if !known && !(sender_gone && target_name == "leader") {
            problem = Some(if sender_gone {
                format!(
                    "{} left the crew (re-crew); only its reports to the leader are taken",
                    sender_name
                )
            } else {
                format!("unknown sender {}", repr(&sender))
            });
        } else if target_name == "leader" && target.is_string() {
            // A member a re-crew removed may still be finishing: its report
            // is signed as such.
            let from = if known {
                sender.clone()
            } else {
                json!(format!("{} (removed)", sender_name))
            };
            let src = format!("outbox:{}", id.map_or_else(|| basename(&path), shown));
            mail_message(
                project,
                &from,
                &text,
                Filing {
                    sent_at: msg.get("at"),
                    via: Some("outbox"),
                    src: Some(&src),
                },
            )?;
            remove(&path)?;
            continue;
        } else if target_agent(project, target_name).is_none() && target_gone {
            entry.insert("text".into(), json!(text));
            entry.insert("status".into(), json!("orphaned"));
            entry.insert(
                "reason".into(),
                json!(format!(
                    "{} left the crew (re-crew); not delivered",
                    target_name
                )),
            );
            log_message(project, &entry)?;
            remove(&path)?;
            continue;
        } else if !target.is_string() || target_agent(project, target_name).is_none() {
            problem = Some(format!("unknown recipient {}", repr(&target)));
        } else if is_plain_shell(project, target_name)? {
            problem =
                Some("a plain shell pane only takes commands from the leader or the user".into());
        }
        if let Some(problem) = problem {
            entry.insert("text".into(), json!(text));
            entry.insert("status".into(), json!("rejected"));
            entry.insert("reason".into(), json!(problem));
            log_message(project, &entry)?;
            remove(&path)?;
            continue;
        }
        if stuck.iter().any(|t| t == target_name) {
            continue;
        }
        let body = format_message(project, sender_name, target_name, &text)?;
        let (ok, _) = try_deliver(rex, project, world, target_name, &body, false, false)?;
        if !ok {
            stuck.push(target_name.to_string());
            continue;
        }
        entry.insert("text".into(), json!(body));
        entry.insert("status".into(), json!("delivered"));
        entry.insert("delivered_at".into(), json!(now_iso()));
        log_message(project, &entry)?;
        remove(&path)?;
    }
    Ok(())
}

/// What identifies a file on disk: (inode, size, mtime in ns).
type Signature = (u64, u64, i128);

fn signature(path: &str) -> Option<Signature> {
    let st = std::fs::metadata(path).ok()?;
    let mtime_ns = i128::from(st.mtime()) * 1_000_000_000 + i128::from(st.mtime_nsec());
    Some((st.ino(), st.size(), mtime_ns))
}

/// The code a relay runs: the stub, and the native binary beside it.
type Code = (Signature, Option<Signature>);

/// CodeWatch: tells the relay when rex-crew on disk was replaced by a new
/// version (an upgrade, a git pull, `install-native`). It waits for the
/// files to settle (the same for two checks) and for the new code to run
/// `version`, so a half-written or broken file never takes the relay down:
/// the running code carries on and logs why, once.
struct CodeWatch {
    /// The stub, by a path that outlives an upgrade (under Homebrew
    /// opt/rex-crew/bin/rex-crew, which leads to the new version's file
    /// after `brew upgrade`).
    stub: String,
    /// The native binary beside it, which `install-native` replaces alone.
    native: String,
    running: Option<Code>,
    seen: Option<Code>,
    rejected: Option<Code>,
}

impl CodeWatch {
    fn new() -> CodeWatch {
        let stub = stable_script();
        let native = join_all(&[&dirname(&dirname(&stub)), "libexec", "rex-crew-native"]);
        let mut watch = CodeWatch {
            stub,
            native,
            running: None,
            seen: None,
            rejected: None,
        };
        watch.running = watch.code();
        watch.seen = watch.running;
        watch
    }

    fn code(&self) -> Option<Code> {
        Some((signature(&self.stub)?, signature(&self.native)))
    }

    /// changed(): the new code is there, settled, and runs.
    fn changed(&mut self) -> bool {
        let Some(code) = self.code() else {
            return false; // can't be read now: the old code carries on
        };
        if Some(code) == self.running || Some(code) == self.rejected {
            self.seen = Some(code);
            return false;
        }
        if Some(code) != self.seen {
            self.seen = Some(code); // wait one more check for it to settle
            return false;
        }
        let stub_changed = self.running.map(|r| r.0) != Some(code.0);
        if code.1.is_none() && !stub_changed {
            // The binary is gone (deleted by hand, or by an older update
            // that removed a stale build before building the new one).
            // Restarting now would find nothing to run; the running code is
            // in memory, so wait for the new binary.
            return false;
        }
        let native_changed = self.running.map(|r| r.1) != Some(code.1);
        let mut problem = None;
        if stub_changed || !native_changed {
            problem = smoke_test().map(|why| (self.stub.clone(), why));
        }
        if problem.is_none() && native_changed && code.1.is_some() {
            let argv = [self.native.clone(), "version".to_string()];
            problem = smoke_run(&argv).map(|why| (self.native.clone(), why));
        }
        if let Some((path, why)) = problem {
            self.rejected = Some(code);
            say(&format!(
                "new code in {} doesn't load ({}); keeping the running relay",
                path, why
            ));
            return false;
        }
        true
    }
}

/// restart_relay(lock): run the relay again with the new code: the same
/// arguments, environment and log, started as any relay is (the stub, whose
/// prelude picks the side). Closing the lock lets the new process take it
/// (another relay that grabs it first serves the project instead; this one
/// then exits). Messages are safe: this only runs between ticks, when every
/// message was delivered and removed or still waits in its outbox file.
fn restart_relay(lock: File) -> Result<()> {
    say("rex-crew changed on disk; restarting the relay with the new code");
    drop(lock);
    let args: Vec<String> = std::env::args_os()
        .skip(1)
        .map(|a| a.to_string_lossy().into_owned())
        .collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let argv = self_command(&args);
    let err = Command::new(&argv[0])
        .args(&argv[1..])
        .env_clear()
        .envs(environ())
        .exec();
    Err(FsError {
        path: argv[0].clone(),
        err,
    }
    .into())
}

/// One tick's work: under the lock, then outside it. Whether the project's
/// tab is there. Sessions are synced once last_sync is CHECK_EVERY old.
fn tick(rex: &Rex, project: &mut Project, now: f64, last_sync: &mut f64) -> Result<bool> {
    let world;
    let mut tell = Vec::new();
    {
        let mut locked = project.lock()?;
        world = World::new(rex)?;
        migrate_log_to_mail(&locked)?; // older reports first, then the outbox
        process_outbox(rex, &locked, &world)?;
        flush_pending(rex, &locked, &world)?;
        notify_leader(rex, &locked, &world)?;
        if locked
            .state
            .get("recrew_pending")
            .is_some_and(|p| p.is_object() && truthy(p))
        {
            let (done, _, notes) = apply_recrew_pending(rex, &mut locked, &world)?;
            for d in &done {
                say(&format!("re-crew: {}", recrew_done_text(d)));
            }
            if !done.is_empty() {
                locked.save_state()?;
            }
            tell = notes;
        }
        if now - *last_sync >= CHECK_EVERY {
            *last_sync = now;
            if sync_sessions(rex, &mut locked, &world)? {
                locked.save_state()?;
            }
        }
    }
    for (name, text) in tell {
        // Outside the lock: delivery takes it.
        send_message(project, "leader", &[name], &text, false)?;
    }
    let Some((_, window_id)) = project_window(project, &world) else {
        return Ok(false);
    };
    let snapshot = (|| {
        let mut learned = Vec::new();
        let rows = member_rows(rex, project, &world, Some(&mut learned))?;
        write_snapshot(project, &rows, &window_id)?;
        remember_launched(project, learned)?;
        Ok::<_, crate::error::CrewError>(rows)
    })();
    let rows = match snapshot {
        Ok(rows) => rows,
        Err(e) => {
            say(&format!("status snapshot: {}", e));
            return Ok(true);
        }
    };
    match crate::modelfail::check_failed_models(rex, project, &world, &rows) {
        Ok(tell) => {
            for text in tell {
                say(&format!("model failed: {}", text));
                send_message(project, "rex-crew", &["leader".to_string()], &text, false)?;
            }
        }
        Err(e) => say(&format!("failed models: {}", e)),
    }
    Ok(true)
}

/// cmd_relay(args).
fn relay(inv: &Invocation, once: bool) -> Result<()> {
    let mut project = super::resolve(inv)?;
    let lock_path = relay_lock_path(&project);
    let lock = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&lock_path)
        .map_err(|err| FsError {
            path: lock_path.clone(),
            err,
        })?;
    if lock.try_lock().is_err() && !once {
        return Ok(()); // another relay serves this project
    }
    if !once {
        say(&format!("started for {}", project.root));
    }
    // A relay outlives the action that may have started it; a restart keeps
    // this environment, so drop the instance pin here too (outliving_env).
    std::env::remove_var("REX_CREW_SERVER_INSTANCE");
    let rex = Rex::new()?;
    let mut gone = 0;
    let (mut last_tick, mut last_check, mut last_sync, mut last_code) = (0.0, 0.0, 0.0, 0.0);
    let mut wait = 1.0;
    let mut code = CodeWatch::new();
    loop {
        if !once && std::path::Path::new(&relay_stop_path(&project)).exists() {
            say("stopping: `rex-crew close` asked");
            drop_relay_stop(&project);
            return Ok(());
        }
        let now = wall();
        if !once && now - last_code >= RELAY_CODE_CHECK {
            last_code = now;
            if code.changed() {
                return restart_relay(lock);
            }
        }
        if !outbox_files(&project).is_empty() || now - last_tick >= SNAPSHOT_EVERY {
            last_tick = now;
            let ticked = reload_project(&project).and_then(|fresh| {
                project = fresh;
                tick(&rex, &mut project, now, &mut last_sync)
            });
            match ticked {
                Ok(there) => {
                    if now - last_check >= CHECK_EVERY {
                        last_check = now;
                        gone = if there { 0 } else { gone + 1 };
                    }
                    wait = if outbox_files(&project).is_empty() {
                        1.0
                    } else {
                        3.0
                    };
                }
                Err(e) => {
                    gone += 1;
                    say(&format!("error: {}", e));
                    wait = 5.0;
                }
            }
            if gone >= GONE_CHECKS {
                say("the project's panes are gone; stopping");
                return Ok(());
            }
        }
        if once {
            return Ok(());
        }
        nap(wait);
    }
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP).arg(Arg::flag(&["--once"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(relay(inv, args.flag("once")));
}
