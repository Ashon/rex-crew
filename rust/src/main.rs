//! rex-crew's native side (docs/design/rust-port.md). bin/rex-crew, the stub,
//! execs it for the commands in REX_CREW_PORTED, or for every command with
//! REX_CREW_IMPL=native; everything else runs in the stub's Python.

mod cli;
mod out;

use std::env;
use std::ffi::OsString;

use cli::Parsed;

/// The release, bin/rex-crew's VERSION (build.rs).
pub const VERSION: &str = env!("REX_CREW_VERSION");

/// The stub's REX_CREW_PORTED when this was built (build.rs): the commands
/// it hands to this binary. `rex-crew-native --ported` prints it, so a test
/// can tell a binary built from another stub.
pub const PORTED: &str = env!("REX_CREW_PORTED");

/// The commands this binary runs (`rex-crew-native --native` prints them).
/// REX_CREW_IMPL=native sends it others too: those are refused, never half
/// run. A test checks that every command in PORTED is here.
const NATIVE: &[&str] = &["version"];

fn cmd_version(rest: &[OsString]) {
    if cli::wants_help(rest) {
        out::print("usage: rex-crew version [-h]\n\noptions:\n  -h, --help  show this help message and exit\n");
    } else if rest.is_empty() {
        out::print(&format!("rex-crew {}\n", VERSION));
    } else {
        cli::unrecognized(rest);
    }
}

fn main() {
    out::init();
    let args: Vec<OsString> = env::args_os().skip(1).collect();
    if args.len() == 1 && (args[0] == "--ported" || args[0] == "--native") {
        let list = if args[0] == "--ported" {
            PORTED.to_string()
        } else {
            NATIVE.join(" ")
        };
        out::print(&format!("{}\n", list));
        return;
    }
    let inv = match cli::parse(&args) {
        Parsed::Run(inv) => inv,
        Parsed::Help => {
            out::print(&format!(
                "{}\n\nRun an agent crew (leader + crew panes) in one Rex tab per project.\n",
                cli::TOP_USAGE
            ));
            return;
        }
        Parsed::Usage(usage, message) => cli::usage_exit(&usage, &message),
    };
    if !NATIVE.contains(&inv.command.as_str()) {
        out::eprint(&format!(
            "rex-crew: `{}` isn't in the native build yet; REX_CREW_IMPL=python runs it\n",
            inv.command
        ));
        out::exit(1);
    }
    match inv.command.as_str() {
        "version" => cmd_version(&inv.rest),
        _ => unreachable!(),
    }
}
