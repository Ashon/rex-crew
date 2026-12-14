//! The relay's files and starting one (the Python's relay section). The
//! relay itself stays in Python until its phase.

use std::fs::{File, OpenOptions};

use crate::fsx::makedirs;
use crate::paths::{dirname, join_all, state_home, var_set};
use crate::project::Project;
use crate::rex::find_rex;
use crate::selfstart::{outliving_env, self_command, self_env};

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

/// ensure_relay(project, fix_stuck=False), as the status line calls it:
/// start the project's relay unless one is running; Ok(true) when started.
/// A stop request from `close` goes first. Never stops one stuck on old
/// code (that is `update`'s, and waits). Err is the OSError the Python's
/// caller drops.
pub fn ensure_relay_no_fix(project: &Project) -> std::io::Result<bool> {
    drop_relay_stop(project);
    if var_set("REX_CREW_NO_RELAY").is_some() {
        return Ok(false);
    }
    if relay_running(project)? {
        return Ok(false);
    }
    let mut env = outliving_env();
    env.remove(&std::ffi::OsString::from("REX_BLOCK"));
    let Ok(rex) = find_rex() else {
        return Ok(false);
    };
    env.insert("REX_BIN".into(), rex.into());
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(relay_log_path(project))?;
    crate::proc::detach(
        &self_command(&["-p", project.selector(), "relay"]),
        &project.root,
        &self_env(env),
        &log,
    )?;
    Ok(true)
}
