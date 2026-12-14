//! `rex-crew report`: a message to the leader (for crew members): `send
//! leader`, never forced.

use std::ffi::OsStr;

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;

const USAGE: &str = "usage: rex-crew report [-h] [--from SENDER] [message ...]";
const HELP: &str = "send a message to the leader (for crew members)

positional arguments:
  message        the report (default: read stdin)

options:
  -h, --help     show this help message and exit
  --from SENDER  sender name to show (default: this pane)
";

pub fn run(inv: &Invocation) {
    let spec = Spec::new(USAGE, HELP)
        .arg(Arg::pos("message").star())
        .arg(Arg::opt(&["--from"]).dest("sender"))
        .intermixed();
    let args = args::parse_or_exit(&spec, &inv.rest);
    super::ended(super::send::send(
        inv,
        OsStr::new("leader"),
        args.text("sender"),
        args.list("message").unwrap_or_default(),
        false,
    ));
}
