//! rex-crew's native side (docs/design/rust-port.md, rust/README.md).
//! bin/rex-crew, the stub, execs it for the commands in REX_CREW_PORTED, or
//! for every command with REX_CREW_IMPL=native; everything else runs in the
//! stub's Python.

mod claudeline;
mod cli;
mod cmd;
mod out;

// Foundations not used by a ported command yet: each loses its allow once
// one is (phase 1 parts 4-6).
#[allow(dead_code)]
mod agents;
mod apps;
#[allow(dead_code)]
mod args;
mod error;
#[allow(dead_code)]
mod fsx;
#[allow(dead_code)]
mod hosts;
mod identity;
mod ids;
#[allow(dead_code)]
mod jsonfmt;
mod layout;
mod mail;
mod mailbox;
mod msglog;
mod paths;
#[allow(dead_code)]
mod proc;
#[allow(dead_code)]
mod project;
#[allow(dead_code)]
mod pyrepr;
mod recrew;
mod relay;
mod rex;
mod rexconf;
mod rows;
mod screen;
mod selfstart;
mod sessions;
mod snapshot;
mod start;
#[allow(dead_code)] // open_tab: for cycle (phase 5)
mod tabs;
#[allow(dead_code)]
mod timefmt;
mod width;
#[allow(dead_code)]
#[rustfmt::skip]
mod unicode_tables;

use std::env;
use std::ffi::OsString;

use cli::Parsed;

/// The release, bin/rex-crew's VERSION (build.rs).
pub const VERSION: &str = env!("REX_CREW_VERSION");

/// The stub's REX_CREW_PORTED when this was built (build.rs): the commands
/// it hands to this binary. `rex-crew-native --ported` prints it, so a test
/// can tell a binary built from another stub.
pub const PORTED: &str = env!("REX_CREW_PORTED");

fn main() {
    let args: Vec<OsString> = env::args_os().skip(1).collect();
    if args.len() == 1 && (args[0] == "--ported" || args[0] == "--native") {
        let list = if args[0] == "--ported" {
            PORTED.to_string()
        } else {
            cmd::names()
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
    // REX_CREW_IMPL=native sends every command here: one this binary
    // doesn't run is refused whole, never half run. Sent by the stub's
    // PORTED list instead, it is a binary older than the stub (a checkout
    // pulled, not yet rebuilt): the Python runs it, as without this binary.
    // REX_CREW_NATIVE_LACKS tells the Python's run_native() not to send it
    // back; it pops it, so nothing the command starts inherits it.
    let Some(run) = cmd::find(&inv.command) else {
        if env::var_os("REX_CREW_IMPL").as_deref() != Some("native".as_ref()) {
            let stub = selfstart::own_stub();
            // The stub's ${REX_CREW_PYTHON:-python3}, with self_python()'s
            // search for the default (a minimal PATH has no python3).
            let python = env::var("REX_CREW_PYTHON")
                .ok()
                .filter(|p| !p.is_empty())
                .unwrap_or_else(selfstart::self_python);
            let err = std::os::unix::process::CommandExt::exec(
                std::process::Command::new(&python)
                    .args(["-X", "utf8"])
                    .arg(&stub)
                    .args(&args)
                    .env("REX_CREW_NATIVE_LACKS", &inv.command),
            );
            out::eprint(&format!("rex-crew: can't run {}: {}\n", python, err));
            out::exit(126);
        }
        out::eprint(&format!(
            "rex-crew: `{}` isn't in the native build yet; REX_CREW_IMPL=python runs it\n",
            inv.command
        ));
        out::exit(1);
    };
    run(&inv);
}
