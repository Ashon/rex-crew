//! The commands, one file each (`cmd/NAME.rs`, `run(&Invocation)`). A
//! command's file owns its options, its output and its exit code; what two
//! commands share goes into a foundation module (see rust/README.md), not
//! from one command file into another.

use crate::cli::Invocation;

pub mod version;

/// A command's entry point: the global options and the command's own
/// arguments, as the front parser left them.
pub type Run = fn(&Invocation);

/// Every command this binary runs. Adding one is its file plus one line
/// here; `rex-crew-native --native` lists them, and a test checks that the
/// stub's REX_CREW_PORTED names none that's missing.
pub const TABLE: &[(&str, Run)] = &[("version", version::run)];

/// The command's entry point, if this binary runs it.
pub fn find(name: &str) -> Option<Run> {
    TABLE.iter().find(|(n, _)| *n == name).map(|(_, run)| *run)
}

/// The names in TABLE, space-separated.
pub fn names() -> String {
    TABLE.iter().map(|(n, _)| *n).collect::<Vec<_>>().join(" ")
}
