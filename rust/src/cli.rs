//! The command line, the way bin/rex-crew's argparse reads it: global options
//! (-p/--project, -h), then the subcommand and its arguments. No prefix
//! abbreviations (decision 2). Usage errors exit 2 with argparse's usage line
//! and "rex-crew: error: ..."; their wording past the first words, and --help
//! text, aren't byte-compared (docs/design/rust-port.md 2, non-goals).
//!
//! Arguments are OS strings: any bytes, as Python takes them (it decodes
//! with surrogateescape). A message shows bytes that aren't UTF-8 the way
//! Python prints such an argument to stderr: \udcXX.

use std::ffi::{OsStr, OsString};
use std::os::unix::ffi::OsStrExt;

use crate::out;

/// Every subcommand of bin/rex-crew, in its parser's order (argparse lists
/// them in this order in an "invalid choice" error).
#[rustfmt::skip]
pub const COMMANDS: &[&str] = &[
    "init", "add", "set", "recrew", "move", "remove", "up", "open", "status", "send", "report",
    "peek", "restart", "down", "close", "brief", "whoami", "overview", "projects", "update",
    "cycle", "mail", "log", "config", "install-rex", "relay", "statusline", "version",
];

pub const TOP_USAGE: &str = "usage: rex-crew [-h] [-p PROJECT] COMMAND ...";

/// What the global options and the subcommand came to.
#[derive(Debug, PartialEq)]
pub struct Invocation {
    pub project: Option<OsString>,
    pub command: String,
    pub rest: Vec<OsString>,
}

/// The outcome of reading the global part of argv.
#[derive(Debug, PartialEq)]
pub enum Parsed {
    Run(Invocation),
    /// -h before any subcommand: the top-level help, exit 0.
    Help,
    /// A usage error: (usage line, message), exit 2.
    Usage(String, String),
}

/// An argument as Python would print it in a message: undecodable bytes as
/// \udcXX (surrogateescape, then stderr's backslashreplace).
pub fn shown(arg: &OsStr) -> String {
    let mut text = String::new();
    for chunk in arg.as_bytes().utf8_chunks() {
        text.push_str(chunk.valid());
        for b in chunk.invalid() {
            text.push_str(&format!("\\udc{:02x}", b));
        }
    }
    text
}

/// What argparse takes for a negative number, not an option: a value for
/// -p, or a positional ('^-\d+$|^-\d*\.\d+$').
pub fn negative_number(arg: &[u8]) -> bool {
    let digits = |s: &[u8]| !s.is_empty() && s.iter().all(u8::is_ascii_digit);
    match arg.strip_prefix(b"-") {
        None => false,
        Some(rest) => match rest.iter().position(|&b| b == b'.') {
            None => digits(rest),
            Some(dot) => (dot == 0 || digits(&rest[..dot])) && digits(&rest[dot + 1..]),
        },
    }
}

/// An argument argparse reads as an option: it starts with "-", isn't "-"
/// alone, isn't a negative number, and has no space (argparse takes one
/// with a space for a value).
pub fn looks_like_option(arg: &[u8]) -> bool {
    arg.len() > 1 && arg[0] == b'-' && !negative_number(arg) && !arg.contains(&b' ')
}

fn invalid_choice(word: &OsStr) -> Parsed {
    let choices: Vec<String> = COMMANDS.iter().map(|c| format!("'{}'", c)).collect();
    Parsed::Usage(
        TOP_USAGE.to_string(),
        format!(
            "argument COMMAND: invalid choice: '{}' (choose from {})",
            shown(word),
            choices.join(", ")
        ),
    )
}

/// Reads -p/--project (also -pVALUE, -p=VALUE and --project=VALUE), -h/--help
/// and the subcommand, as the top-level parser does.
pub fn parse(args: &[OsString]) -> Parsed {
    let mut project = None;
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_bytes();
        if arg == b"-h" || arg == b"--help" || (arg.starts_with(b"-h") && !arg.starts_with(b"--")) {
            // -hX is -h then X: the help wins.
            return Parsed::Help;
        } else if arg == b"-p" || arg == b"--project" {
            match args.get(i + 1) {
                Some(v) if !looks_like_option(v.as_bytes()) => {
                    project = Some(v.clone());
                    i += 2;
                }
                _ => {
                    return Parsed::Usage(
                        TOP_USAGE.to_string(),
                        "argument -p/--project: expected one argument".to_string(),
                    )
                }
            }
        } else if let Some(v) = arg.strip_prefix(b"--project=") {
            project = Some(OsStr::from_bytes(v).to_os_string());
            i += 1;
        } else if arg.starts_with(b"-p") && !arg.starts_with(b"--") {
            let v = &arg[2..];
            let v = v.strip_prefix(b"=").unwrap_or(v); // -p=x is "x", as in argparse
            project = Some(OsStr::from_bytes(v).to_os_string());
            i += 1;
        } else if arg == b"--" {
            // Python 3.9's argparse takes "--" for the subcommand (3.12 skips it).
            return invalid_choice(&args[i]);
        } else if looks_like_option(arg) {
            return Parsed::Usage(
                TOP_USAGE.to_string(),
                format!("unrecognized arguments: {}", shown(&args[i])),
            );
        } else if let Some(c) = COMMANDS.iter().find(|c| c.as_bytes() == arg) {
            return Parsed::Run(Invocation {
                project,
                command: c.to_string(),
                rest: args[i + 1..].to_vec(),
            });
        } else {
            return invalid_choice(&args[i]);
        }
    }
    // No subcommand: argparse prints the whole help and exits 2.
    Parsed::Usage(TOP_USAGE.to_string(), String::new())
}

/// -h or --help among a subcommand's arguments, before any "--": argparse
/// prints that subcommand's help, whatever else is there.
pub fn wants_help(rest: &[OsString]) -> bool {
    for arg in rest {
        let a = arg.as_bytes();
        if a == b"--" {
            return false;
        }
        if a == b"-h" || a == b"--help" {
            return true;
        }
    }
    false
}

/// Print a usage error the way argparse does and exit 2.
pub fn usage_exit(usage: &str, message: &str) -> ! {
    if message.is_empty() {
        out::print(&format!(
            "{}\n\nRun an agent crew (leader + crew panes) in one Rex tab per project.\n",
            usage
        ));
    } else {
        out::eprint(&format!("{}\nrex-crew: error: {}\n", usage, message));
    }
    out::exit(2)
}

/// A subcommand's arguments past the ones it takes: argparse reports them
/// with the top-level usage line.
pub fn unrecognized(rest: &[OsString]) -> ! {
    let words: Vec<String> = rest.iter().map(|a| shown(a)).collect();
    usage_exit(
        TOP_USAGE,
        &format!("unrecognized arguments: {}", words.join(" ")),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn argv(s: &str) -> Vec<OsString> {
        s.split_whitespace().map(OsString::from).collect()
    }

    fn run(project: Option<&str>, command: &str, rest: &str) -> Parsed {
        Parsed::Run(Invocation {
            project: project.map(OsString::from),
            command: command.to_string(),
            rest: argv(rest),
        })
    }

    #[test]
    fn project_forms() {
        assert_eq!(parse(&argv("version")), run(None, "version", ""));
        assert_eq!(parse(&argv("-p x version")), run(Some("x"), "version", ""));
        assert_eq!(
            parse(&argv("--project x version a")),
            run(Some("x"), "version", "a")
        );
        assert_eq!(
            parse(&argv("--project=x version")),
            run(Some("x"), "version", "")
        );
        assert_eq!(parse(&argv("-px version")), run(Some("x"), "version", ""));
        assert_eq!(parse(&argv("-p=x version")), run(Some("x"), "version", ""));
        assert_eq!(
            parse(&argv("-p a -p b version")),
            run(Some("b"), "version", "")
        );
        assert_eq!(
            parse(&argv("-p -1 version")),
            run(Some("-1"), "version", "")
        );
        assert_eq!(
            parse(&argv("-p -.5 version")),
            run(Some("-.5"), "version", "")
        );
        assert_eq!(parse(&argv("-p - version")), run(Some("-"), "version", ""));
        let spaced = vec![
            OsString::from("-p"),
            OsString::from("-a b"),
            OsString::from("version"),
        ];
        assert_eq!(parse(&spaced), run(Some("-a b"), "version", ""));
    }

    #[test]
    fn errors() {
        assert!(matches!(parse(&argv("-p")), Parsed::Usage(_, m) if m.contains("-p/--project")));
        assert!(matches!(parse(&argv("-p -x version")), Parsed::Usage(..)));
        assert!(matches!(parse(&argv("-p -1x version")), Parsed::Usage(..)));
        assert!(matches!(parse(&argv("nope")), Parsed::Usage(_, m) if m.contains("'nope'")));
        assert!(matches!(
            parse(&argv("--proj x version")),
            Parsed::Usage(..)
        ));
        assert!(matches!(parse(&argv("-- version")), Parsed::Usage(_, m) if m.contains("'--'")));
        assert!(matches!(parse(&argv("")), Parsed::Usage(_, m) if m.is_empty()));
        assert_eq!(parse(&argv("-h")), Parsed::Help);
        assert_eq!(parse(&argv("-hp version")), Parsed::Help);
    }

    #[test]
    fn negative_numbers() {
        for yes in ["-1", "-12", "-.5", "-1.5", "-0.0"] {
            assert!(negative_number(yes.as_bytes()), "{}", yes);
        }
        for no in ["-", "-a", "-1.", "-1x", "--1", "1", "-.", "-1.2.3", ""] {
            assert!(!negative_number(no.as_bytes()), "{}", no);
        }
    }

    #[test]
    fn help_anywhere_before_dashdash() {
        assert!(wants_help(&argv("extra -h")));
        assert!(wants_help(&argv("--help extra")));
        assert!(!wants_help(&argv("-- -h")));
        assert!(!wants_help(&argv("extra")));
    }

    #[test]
    fn bytes_that_arent_utf8() {
        let raw = OsStr::from_bytes(b"a\xffb\xc3").to_os_string();
        assert_eq!(shown(&raw), "a\\udcffb\\udcc3");
        assert!(matches!(parse(&[raw]), Parsed::Usage(_, m) if m.contains("'a\\udcffb\\udcc3'")));
    }
}
