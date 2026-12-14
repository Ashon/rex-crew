//! The commands, one file each (`cmd/NAME.rs`, `run(&Invocation)`). A
//! command's file owns its options, its output and its exit code; what two
//! commands share goes into a foundation module (see rust/README.md), not
//! from one command file into another.

use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::identity::resolve_project;
use crate::out;
use crate::project::Project;

pub mod add;
pub mod brief;
pub mod close;
pub mod config;
pub mod cycle;
pub mod down;
pub mod init;
pub mod install_rex;
pub mod log;
pub mod mail;
pub mod move_;
pub mod open;
mod overview;
pub mod peek;
pub mod projects;
pub mod recrew;
pub mod relay;
pub mod remove;
pub mod report;
pub mod restart;
pub mod send;
pub mod set;
pub mod status;
pub mod statusline;
pub mod up;
pub mod update;
pub mod version;
pub mod whoami;

/// A command's entry point: the global options and the command's own
/// arguments, as the front parser left them.
pub type Run = fn(&Invocation);

/// Every command this binary runs. Adding one is its file plus one line
/// here; `rex-crew-native --native` lists them, and a test checks that the
/// stub's REX_CREW_PORTED names none that's missing.
pub const TABLE: &[(&str, Run)] = &[
    ("version", version::run),
    ("whoami", whoami::run),
    ("log", log::run),
    ("config", config::run),
    ("statusline", statusline::run),
    ("mail", mail::run),
    ("brief", brief::run),
    ("peek", peek::run),
    ("set", set::run),
    ("add", add::run),
    ("remove", remove::run),
    ("init", init::run),
    ("move", move_::run),
    ("send", send::run),
    ("report", report::run),
    ("install-rex", install_rex::run),
    ("status", status::run),
    ("overview", overview::run),
    ("down", down::run),
    ("restart", restart::run),
    ("up", up::run),
    ("open", open::run),
    ("projects", projects::run),
    ("cycle", cycle::run),
    ("relay", relay::run),
    ("close", close::run),
    ("recrew", recrew::run),
    ("update", update::run),
];

/// The command's entry point, if this binary runs it.
pub fn find(name: &str) -> Option<Run> {
    if hidden(name) {
        return None;
    }
    TABLE.iter().find(|(n, _)| *n == name).map(|(_, run)| *run)
}

/// Test hook: REX_CREW_TEST_HIDE_COMMAND=NAME makes this binary act as one
/// built without NAME (find() and --native leave it out; cli::parse still
/// takes it), so the hand-back to the Python can be tested once every real
/// command is native. Unset, it changes nothing. Read on each call, not
/// kept, so each test process sees its own.
fn hidden(name: &str) -> bool {
    std::env::var_os("REX_CREW_TEST_HIDE_COMMAND").is_some_and(|h| h == name)
}

/// The names in TABLE, space-separated.
pub fn names() -> String {
    TABLE
        .iter()
        .map(|(n, _)| *n)
        .filter(|n| !hidden(n))
        .collect::<Vec<_>>()
        .join(" ")
}

/// How a command ends: nothing more to say, or the Python's CrewError
/// ("rex-crew: TEXT" on stderr, exit 1).
pub fn ended(result: Result<()>) {
    if let Err(e) = result {
        out::eprint(&format!("rex-crew: {}\n", e));
        out::exit(1);
    }
}

/// resolve_project(args.project): the crew -p names, or this pane's, or this
/// directory's. A -p that isn't UTF-8 names nothing rex-crew could have
/// written, and is refused as the Python refuses it.
pub fn resolve(inv: &Invocation) -> Result<Project> {
    resolve_project(project_arg(inv)?)
}

/// -p as text, or None when it isn't given. One that isn't UTF-8 names
/// nothing rex-crew could have written, and is refused as the Python's
/// resolve_project() refuses it.
pub fn project_arg(inv: &Invocation) -> Result<Option<&str>> {
    match &inv.project {
        None => Ok(None),
        Some(p) => p
            .to_str()
            .map(Some)
            .ok_or_else(|| crew_err!("the project's name or path isn't valid UTF-8")),
    }
}
