//! rex-crew (docs/design/rust-port.md, rust/README.md). bin/rex-crew, the
//! stub, execs it for every command.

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

fn main() {
    let args: Vec<OsString> = env::args_os().skip(1).collect();
    if args.len() == 1 && args[0] == "--native" {
        out::print(&format!("{}\n", cmd::names()));
        return;
    }
    // Every command's parser, as tests/fixtures/pure/argparse.json holds it
    // (tests/gen_argparse.py reads it from here).
    if args.len() == 1 && args[0] == "--specs" {
        let specs = cmd::specs_fixture();
        out::print(&format!(
            "{}\n",
            jsonfmt::dumps(&specs, jsonfmt::Shape::Pretty, false)
        ));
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
    // cli::parse takes only the commands argparse knows, and every one of
    // them is in cmd::TABLE (a test checks): this can't miss.
    let Some(run) = cmd::find(&inv.command) else {
        out::eprint(&format!(
            "rex-crew: `{}` isn't in this build\n",
            inv.command
        ));
        out::exit(1);
    };
    run(&inv);
}
