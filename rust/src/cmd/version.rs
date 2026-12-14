//! `rex-crew version`.

use crate::cli::{self, Invocation};
use crate::{out, VERSION};

const USAGE: &str = "usage: rex-crew version [-h]";

pub fn run(inv: &Invocation) {
    match cli::help_flag(&inv.rest) {
        Some(Ok(())) => {
            out::print(&format!(
                "{}\n\noptions:\n  -h, --help  show this help message and exit\n",
                USAGE
            ));
            return;
        }
        Some(Err(message)) => cli::usage_exit(USAGE, &message),
        None => {}
    }
    if inv.rest.is_empty() {
        out::print(&format!("rex-crew {}\n", VERSION));
    } else {
        cli::unrecognized(&inv.rest);
    }
}
