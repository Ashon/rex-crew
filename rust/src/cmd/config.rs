//! `rex-crew config`: the project's crew config.

use crate::agents::settings_summary;
use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::error::Result;
use crate::jsonfmt::{dumps, Shape};
use crate::out;

const USAGE: &str = "usage: rex-crew config [-h] [--path]";
const HELP: &str = "print the project's crew config (stderr says where it lives)

options:
  -h, --help  show this help message and exit
  --path      print only its path
";

fn config(inv: &Invocation, path: bool) -> Result<()> {
    let project = super::resolve(inv)?;
    if path {
        out::print(&format!("{}\n", project.config_path));
        return Ok(());
    }
    // stdout stays plain JSON; where it lives goes to stderr.
    let mut about = format!("# {}\n", project.where_());
    for line in settings_summary(&project) {
        about.push_str(&format!("#   {}\n", line));
    }
    out::eprint(&about);
    out::print(&format!(
        "{}\n",
        dumps(&project.config, Shape::Pretty, false)
    ));
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP).arg(Arg::flag(&["--path"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(config(inv, args.flag("path")));
}
