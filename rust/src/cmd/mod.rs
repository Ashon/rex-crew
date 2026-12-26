//! The commands, one file each (`cmd/NAME.rs`, `run(&Invocation)`). A
//! command's file owns its options, its output and its exit code; what two
//! commands share goes into a foundation module (see rust/README.md), not
//! from one command file into another.

use crate::args::Spec;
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
pub mod mcp;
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
/// here; `rex-crew-native --native` lists them, and a test checks that they
/// are the commands cli::parse takes.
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
    ("mcp", mcp::run),
];

/// A command's `spec()`.
pub type SpecFn = fn() -> Spec;

/// Each command's parser (its file's `spec()`), in TABLE's order: every
/// command but `version`, which takes no arguments and reads -h itself.
/// `rex-crew-native --specs` prints them; tests/fixtures/pure/argparse.json
/// holds them with real argparse's answers, and a test checks that it holds
/// these, no more and no fewer (an extra command shows there too).
pub const SPECS: &[(&str, SpecFn)] = &[
    ("whoami", whoami::spec),
    ("log", log::spec),
    ("config", config::spec),
    ("statusline", statusline::spec),
    ("mail", mail::spec),
    ("brief", brief::spec),
    ("peek", peek::spec),
    ("set", set::spec),
    ("add", add::spec),
    ("remove", remove::spec),
    ("init", init::spec),
    ("move", move_::spec),
    ("send", send::spec),
    ("report", report::spec),
    ("install-rex", install_rex::spec),
    ("status", status::spec),
    ("overview", overview::spec),
    ("down", down::spec),
    ("restart", restart::spec),
    ("up", up::spec),
    ("open", open::spec),
    ("projects", projects::spec),
    ("cycle", cycle::spec),
    ("relay", relay::spec),
    ("close", close::spec),
    ("recrew", recrew::spec),
    ("update", update::spec),
    ("mcp", mcp::spec),
];

/// Every command's spec as the fixture holds it, in TABLE's order.
pub fn specs_fixture() -> serde_json::Value {
    let mut m = serde_json::Map::new();
    for (name, spec) in SPECS {
        m.insert(name.to_string(), spec().fixture(name));
    }
    serde_json::Value::Object(m)
}

/// The command's entry point, if this binary runs it.
pub fn find(name: &str) -> Option<Run> {
    TABLE.iter().find(|(n, _)| *n == name).map(|(_, run)| *run)
}

/// The names in TABLE, space-separated.
pub fn names() -> String {
    TABLE.iter().map(|(n, _)| *n).collect::<Vec<_>>().join(" ")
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// The commands that take no Spec: they read their own words.
    const NO_SPEC: &[&str] = &["version"];
    /// The fixture's made-up specs, for shapes no command has.
    const MADE_UP: &[&str] = &["many"];

    #[test]
    fn every_command_but_version_has_a_spec() {
        let table: Vec<&str> = TABLE
            .iter()
            .map(|(n, _)| *n)
            .filter(|n| !NO_SPEC.contains(n))
            .collect();
        let specs: Vec<&str> = SPECS.iter().map(|(n, _)| *n).collect();
        assert_eq!(table, specs);
    }

    /// tests/fixtures/pure/argparse.json holds every command's spec as the
    /// command builds it, and no other command's: one added, removed or
    /// changed without the fixture (and real argparse's answers for it,
    /// tests/gen_argparse.py) fails here.
    #[test]
    fn the_argparse_fixture_holds_the_commands_specs() {
        let text = include_str!("../../../tests/fixtures/pure/argparse.json");
        let fixture: Value = serde_json::from_str(text).unwrap();
        let held = fixture["specs"].as_object().unwrap();
        let ours = specs_fixture();
        let ours = ours.as_object().unwrap();
        let extra: Vec<&String> = ours.keys().filter(|n| !held.contains_key(*n)).collect();
        let gone: Vec<&String> = held
            .keys()
            .filter(|n| !ours.contains_key(*n) && !MADE_UP.contains(&n.as_str()))
            .collect();
        assert!(
            extra.is_empty() && gone.is_empty(),
            "commands the fixture lacks: {:?}; fixture specs no command has: {:?} \
             (run tests/gen_argparse.py)",
            extra,
            gone
        );
        for (name, spec) in ours {
            assert_eq!(
                Some(spec),
                held.get(name),
                "{}'s spec differs from the fixture's (run tests/gen_argparse.py)",
                name
            );
        }
    }
}
