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
    "cycle", "mail", "log", "config", "install-rex", "relay", "statusline", "version", "mcp",
];

pub const TOP_USAGE: &str = "usage: rex-crew [-h] [-p PROJECT] COMMAND ...";

/// `rex-crew -h`: the usage line, what rex-crew is, and what it does alone.
pub const TOP_HELP: &str = "Run an agent crew (leader + crew panes) in one Rex tab per project.

With no COMMAND, rex-crew runs `up --lead`: from a plain terminal in Rex, it
opens the crew's panes beside it and starts the leader agent there.";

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
    /// No subcommand (only -p PROJECT, if anything): `up --lead` from a
    /// plain terminal, see bare().
    Bare(Option<OsString>),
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
/// and the subcommand, as the top-level parser does. With no subcommand it
/// is Bare.
pub fn parse(args: &[OsString]) -> Parsed {
    let mut project = None;
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_bytes();
        if arg == b"-h" || arg == b"--help" {
            return Parsed::Help;
        } else if arg.starts_with(b"-h") {
            // -hX: -h, then X as more short options (Python 3.9's argparse).
            return help_chain(&arg[2..], args.get(i + 1));
        } else if let Some(v) = arg.strip_prefix(b"--help=") {
            return Parsed::Usage(TOP_USAGE.to_string(), ignored_help(v));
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
    Parsed::Bare(project)
}

/// Why `rex-crew` alone, from a terminal that isn't a user's own, doesn't run
/// `up --lead`.
pub const BARE_REFUSED: &str = "rex-crew: with no COMMAND, rex-crew runs `up --lead` only from a \
     plain terminal, and this isn't one (no terminal, or a pane rex-crew started); give a COMMAND";

/// `rex-crew` alone (or with -p PROJECT) is `up --lead`, the one command a
/// user types to lead a crew from this pane (the user's decision,
/// 2026-12-16). Only from a plain terminal: stdin and stdout a terminal, and
/// not a pane rex-crew started (REX_CREW_NAME). An agent's tool shell has no
/// terminal, and an agent that types `rex-crew` to see the commands must not
/// start a second copy of the leader inside it: it gets the help, as it
/// did before, and None.
pub fn bare(project: Option<OsString>, plain_terminal: bool) -> Option<Invocation> {
    if !plain_terminal {
        return None;
    }
    Some(Invocation {
        project,
        command: "up".to_string(),
        rest: vec![OsString::from("--lead")],
    })
}

fn ignored_help(explicit: &[u8]) -> String {
    format!(
        "argument -h/--help: ignored explicit argument '{}'",
        shown(OsStr::from_bytes(explicit))
    )
}

/// What argparse 3.9 makes of "-h" followed by more letters: each is
/// another short option, run only once all of them are read. -h and -p
/// are the only short options at the top: -hh is help, -hpX is help (X the
/// project), -hp takes the next argument (and wants one); anything else
/// (-hz, -h=x, -h-p, -hh=x) is "ignored explicit argument". (3.12 shows the help
/// for -hz; decision 1ca026d7 picks one Python, and the rest compare by
/// usage key.)
fn help_chain(mut rest: &[u8], next: Option<&OsString>) -> Parsed {
    // "-h=X" splits at the "=" (-h is the whole option); after a chained
    // -h ("-hh=X") the "=" is the next letter, and stays.
    let split = rest.first() == Some(&b'=');
    loop {
        match rest.first() {
            None => return Parsed::Help,
            Some(b'h') => rest = &rest[1..],
            Some(b'p') if rest.len() > 1 => return Parsed::Help,
            Some(b'p') => {
                return match next {
                    Some(v) if !looks_like_option(v.as_bytes()) => Parsed::Help,
                    _ => Parsed::Usage(
                        TOP_USAGE.to_string(),
                        "argument -p/--project: expected one argument".to_string(),
                    ),
                }
            }
            Some(_) => {
                let explicit = if split { &rest[1..] } else { rest };
                return Parsed::Usage(TOP_USAGE.to_string(), ignored_help(explicit));
            }
        }
    }
}

/// What a subcommand that has only -h makes of its arguments' help flags,
/// before any "--", taken in order as argparse acts on them: None when
/// there are none; Ok(()) to print its help (-h, --help, -hh...);
/// Err(message) for -hX, -h=X or --help=X, a usage error with that
/// subcommand's usage line. Whichever comes first wins.
pub fn help_flag(rest: &[OsString]) -> Option<Result<(), String>> {
    for arg in rest {
        let a = arg.as_bytes();
        if a == b"--" {
            break;
        }
        let error = if let Some(v) = a.strip_prefix(b"--help=") {
            Some(ignored_help(v))
        } else if a.starts_with(b"-h") && !a.starts_with(b"--") {
            // "-h=X" is -h with X (argparse splits at the "=" when "-h"
            // is the whole option); in "-hh=X" the "=" is the letter after
            // the last -h, and stays.
            if let Some(v) = a.strip_prefix(b"-h=") {
                Some(ignored_help(v))
            } else {
                a[2..]
                    .iter()
                    .position(|&c| c != b'h')
                    .map(|at| ignored_help(&a[2 + at..]))
            }
        } else if a == b"--help" {
            None
        } else {
            continue;
        };
        return Some(error.map_or(Ok(()), Err));
    }
    None
}

/// Print a usage error the way argparse does and exit 2. The "PROG: error:"
/// line names the parser: "rex-crew", or "rex-crew COMMAND" for a
/// subcommand's own usage line.
pub fn usage_exit(usage: &str, message: &str) -> ! {
    let prog = usage.strip_prefix("usage: ").unwrap_or(usage);
    let prog = prog.split(" [").next().unwrap_or(prog);
    out::eprint(&format!("{}\n{}: error: {}\n", usage, prog, message));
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
        assert_eq!(parse(&argv("-h")), Parsed::Help);
    }

    #[test]
    fn no_command_is_up_lead() {
        let demo = || Some(OsString::from("demo"));
        assert_eq!(parse(&argv("")), Parsed::Bare(None));
        assert_eq!(parse(&argv("-p demo")), Parsed::Bare(demo()));
        assert_eq!(parse(&argv("--project=demo")), Parsed::Bare(demo()));
        assert_eq!(parse(&argv("-pdemo")), Parsed::Bare(demo()));
        // From a plain terminal it is up --lead; from any other, nothing.
        assert_eq!(
            bare(demo(), true),
            Some(match run(Some("demo"), "up", "--lead") {
                Parsed::Run(inv) => inv,
                _ => unreachable!(),
            })
        );
        assert_eq!(bare(demo(), false), None);
        // Help and errors stay what they were.
        assert_eq!(parse(&argv("--help")), Parsed::Help);
        assert_eq!(parse(&argv("-p demo -h")), Parsed::Help);
        assert!(matches!(parse(&argv("-p")), Parsed::Usage(..)));
        assert!(matches!(parse(&argv("-x")), Parsed::Usage(..)));
        assert!(matches!(parse(&argv("help")), Parsed::Usage(_, m) if m.contains("'help'")));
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
        assert_eq!(help_flag(&argv("extra -h")), Some(Ok(())));
        assert_eq!(help_flag(&argv("--help extra")), Some(Ok(())));
        assert_eq!(help_flag(&argv("-hhh")), Some(Ok(())));
        assert_eq!(help_flag(&argv("-- -h")), None);
        assert_eq!(help_flag(&argv("extra")), None);
        let ignored = |x: &str| {
            Some(Err(format!(
                "argument -h/--help: ignored explicit argument '{}'",
                x
            )))
        };
        assert_eq!(help_flag(&argv("-hz")), ignored("z"));
        assert_eq!(help_flag(&argv("-h=x")), ignored("x"));
        assert_eq!(help_flag(&argv("-hh=x")), ignored("=x"));
        assert_eq!(help_flag(&argv("-hh=")), ignored("="));
        assert_eq!(help_flag(&argv("-hhx")), ignored("x"));
        assert_eq!(help_flag(&argv("--help=1")), ignored("1"));
        assert_eq!(help_flag(&argv("-h -hz")), Some(Ok(())));
        assert_eq!(help_flag(&argv("-hz -h")), ignored("z"));
    }

    #[test]
    fn top_level_help_chains() {
        let ignored = |x: &str| format!("argument -h/--help: ignored explicit argument '{}'", x);
        for help in [
            "-hp version",
            "-hpx version",
            "-hh version",
            "-hpx",
            "-hp=x version",
            "-hp -1",
        ] {
            assert_eq!(parse(&argv(help)), Parsed::Help, "{}", help);
        }
        for (args, message) in [
            ("-hz version", ignored("z")),
            ("-hzp version", ignored("zp")),
            ("-h=x", ignored("x")),
            ("-hh=x", ignored("=x")),
            ("-hh=", ignored("=")),
            ("-h-p", ignored("-p")),
            ("--help=x", ignored("x")),
            ("--help=", ignored("")),
            ("-p x --help=1", ignored("1")),
            (
                "-hp",
                "argument -p/--project: expected one argument".to_string(),
            ),
            (
                "-hp -x",
                "argument -p/--project: expected one argument".to_string(),
            ),
        ] {
            assert_eq!(
                parse(&argv(args)),
                Parsed::Usage(TOP_USAGE.to_string(), message),
                "{}",
                args
            );
        }
    }

    #[test]
    fn bytes_that_arent_utf8() {
        let raw = OsStr::from_bytes(b"a\xffb\xc3").to_os_string();
        assert_eq!(shown(&raw), "a\\udcffb\\udcc3");
        assert!(matches!(parse(&[raw]), Parsed::Usage(_, m) if m.contains("'a\\udcffb\\udcc3'")));
    }
}
