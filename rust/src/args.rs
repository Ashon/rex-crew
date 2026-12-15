//! A subcommand's own arguments, read the way its argparse parser in
//! bin/rex-crew reads them (Python 3.9's argparse, as cli.rs follows it for
//! the front; allow_abbrev=False). A command describes its arguments in a
//! `Spec`, close to its add_argument calls, and gets an `Args` back, or the
//! help, or a usage error for `cli::usage_exit`.
//!
//! The pure fixture tests/fixtures/pure/argparse.json pins this against
//! real argparse parsers: "cases" hold on every Python, "cases_3_9" are
//! 3.9's own readings, which this follows:
//! - positionals are taken in chunks between the options, so an optional
//!   positional left empty before an option stays empty (`mail read --json 5`
//!   leaves "5" over);
//! - the first "--" ends the options, and is dropped from the positional
//!   that takes it; a later "--" is a word like any other;
//! - a short flag followed by letters reads them as more short flags
//!   ("-hn5" is -h, then -n 5), and "ignores" what isn't one.
//!
//! Two things 3.9 gets wrong are read as later Pythons read them, as the
//! Python's GuardedParser does: "-h=" is a usage error (3.9 crashes), and a
//! "--" that is itself the value, an option's own (`--role=--`) or a
//! positional's one word (`set -- effort --`), is the text "--" (3.9 stores
//! an empty list).
//!
//! A spec that is `intermixed()` (`send`, `report`) takes its options
//! after the positionals too, as the Python's CrewParser does with
//! parse_known_intermixed_args: the options are read first, wherever they
//! are, then the positionals from the words left over. With a "--" among
//! the words it is read the plain way.
//!
//! Arguments stay OS strings (rust/README.md rule 13). A value read as an
//! int or as seconds must be text; a choice must equal one of the choices;
//! every other value keeps its bytes, and the command decides what bytes
//! that aren't UTF-8 mean.

use std::ffi::{OsStr, OsString};
use std::os::unix::ffi::OsStrExt;

use crate::cli;
use crate::mail::py_float_str;
use crate::out;
use crate::pyrepr;

/// A parsed value.
#[derive(Clone, Debug, PartialEq)]
pub enum Val {
    /// Not given, and no default (Python's None).
    None,
    Flag(bool),
    Text(OsString),
    /// type=int. Python's ints have no bounds: one past i64 is the nearest
    /// bound, which reads the same wherever rex-crew uses one (a count).
    Int(i64),
    /// type=positive_seconds.
    Num(f64),
    List(Vec<OsString>),
}

/// How many words an argument takes: argparse's nargs (0 is a flag).
#[derive(Clone, Copy, Debug, PartialEq)]
enum Nargs {
    Zero,
    One,
    Maybe,
    Star,
    Plus,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Type {
    Text,
    Int,
    Seconds,
}

/// One add_argument call.
#[derive(Clone, Debug)]
pub struct Arg {
    /// "-n", "--lines"; none for a positional.
    flags: Vec<String>,
    dest: String,
    metavar: Option<String>,
    nargs: Nargs,
    append: bool,
    kind: Type,
    choices: Vec<String>,
    default: Val,
    help: bool,
    /// help=argparse.SUPPRESS: left out of the usage (which the command's
    /// USAGE text already is); kept so the spec says all its parser did.
    hidden: bool,
}

impl Arg {
    fn new(flags: &[&str], dest: &str, nargs: Nargs, default: Val) -> Arg {
        Arg {
            flags: flags.iter().map(|f| f.to_string()).collect(),
            dest: dest.to_string(),
            metavar: None,
            nargs,
            append: false,
            kind: Type::Text,
            choices: Vec::new(),
            default,
            help: false,
            hidden: false,
        }
    }

    /// argparse's dest for option strings: the first long one, else the
    /// first, without its dashes and with "-" as "_".
    fn dest_of(flags: &[&str]) -> String {
        let pick = flags
            .iter()
            .find(|f| f.starts_with("--"))
            .or(flags.first())
            .copied()
            .unwrap_or("");
        pick.trim_start_matches('-').replace('-', "_")
    }

    /// action="store_true".
    pub fn flag(flags: &[&str]) -> Arg {
        Arg::new(flags, &Arg::dest_of(flags), Nargs::Zero, Val::Flag(false))
    }

    /// An option that takes one value.
    pub fn opt(flags: &[&str]) -> Arg {
        Arg::new(flags, &Arg::dest_of(flags), Nargs::One, Val::None)
    }

    /// A positional that takes one word.
    pub fn pos(name: &str) -> Arg {
        Arg::new(&[], name, Nargs::One, Val::None)
    }

    /// nargs="?".
    pub fn maybe(mut self) -> Arg {
        self.nargs = Nargs::Maybe;
        self
    }

    /// nargs="*".
    pub fn star(mut self) -> Arg {
        self.nargs = Nargs::Star;
        self
    }

    /// nargs="+".
    pub fn plus(mut self) -> Arg {
        self.nargs = Nargs::Plus;
        self
    }

    /// action="append".
    pub fn append(mut self) -> Arg {
        self.append = true;
        self
    }

    /// type=int.
    pub fn int(mut self) -> Arg {
        self.kind = Type::Int;
        self
    }

    /// type=positive_seconds.
    pub fn seconds(mut self) -> Arg {
        self.kind = Type::Seconds;
        self
    }

    pub fn choices(mut self, choices: &[&str]) -> Arg {
        self.choices = choices.iter().map(|c| c.to_string()).collect();
        self
    }

    pub fn dest(mut self, dest: &str) -> Arg {
        self.dest = dest.to_string();
        self
    }

    /// help=argparse.SUPPRESS: an option the usage doesn't show.
    pub fn hidden(mut self) -> Arg {
        self.hidden = true;
        self
    }

    /// The name an error gives a positional (an option's shows only in the
    /// usage, which the command's USAGE text already is).
    pub fn metavar(mut self, metavar: &str) -> Arg {
        self.metavar = Some(metavar.to_string());
        self
    }

    pub fn default(mut self, default: Val) -> Arg {
        self.default = default;
        self
    }

    fn positional(&self) -> bool {
        self.flags.is_empty()
    }

    /// What an error calls it: "-n/--lines", or a positional's metavar or dest.
    fn name(&self) -> String {
        if self.positional() {
            self.metavar.clone().unwrap_or_else(|| self.dest.clone())
        } else {
            self.flags.join("/")
        }
    }
}

/// A command's parser: its usage lines (argparse's, pinned by the fixture
/// and the goldens), what -h prints after them, and its arguments in
/// add_argument order.
#[derive(Clone, Debug)]
pub struct Spec {
    pub usage: String,
    pub help: String,
    args: Vec<Arg>,
    /// Required mutually exclusive groups: indexes into args.
    exclusive: Vec<Vec<usize>>,
    /// Options may come after the positionals too.
    intermixed: bool,
}

impl Spec {
    /// usage is "usage: rex-crew COMMAND [-h] ..."; -h/--help is there
    /// already, as in every argparse parser.
    pub fn new(usage: &str, help: &str) -> Spec {
        let mut h = Arg::flag(&["-h", "--help"]);
        h.help = true;
        Spec {
            usage: usage.to_string(),
            help: help.to_string(),
            args: vec![h],
            exclusive: Vec::new(),
            intermixed: false,
        }
    }

    pub fn arg(mut self, arg: Arg) -> Spec {
        self.args.push(arg);
        self
    }

    /// add_mutually_exclusive_group(required=True) of these flags' options.
    pub fn exclusive(mut self, flags: &[&str]) -> Spec {
        let group = flags
            .iter()
            .map(|f| {
                // A flag this parser doesn't have is a mistake in the spec itself.
                self.args
                    .iter()
                    .position(|a| a.flags.iter().any(|x| x == f))
                    .expect("exclusive(): a flag the spec doesn't have")
            })
            .collect();
        self.exclusive.push(group);
        self
    }

    /// The Python's `sp.intermixed = True`.
    pub fn intermixed(mut self) -> Spec {
        self.intermixed = true;
        self
    }

    /// The spec as tests/fixtures/pure/argparse.json holds it, close to the
    /// add_argument calls of the parser it stands for: {"command", "usage",
    /// "args", "exclusive"?, "intermixed"?}, each arg {"pos"|"opt", "flag"?,
    /// "append"?, "nargs"?, "choices"?, "type"?, "default"?, "dest"?,
    /// "metavar"?, "hidden"?}, with only what differs from argparse's own
    /// default. `rex-crew-native --specs` prints every command's, which
    /// tests/gen_argparse.py turns into the fixture's argparse answers.
    pub fn fixture(&self, command: &str) -> serde_json::Value {
        use serde_json::{json, Map, Value};
        let mut args = Vec::new();
        for a in self.args.iter().filter(|a| !a.help) {
            let mut m = Map::new();
            let flags: Vec<&str> = a.flags.iter().map(String::as_str).collect();
            if a.positional() {
                m.insert("pos".into(), json!(a.dest));
            } else {
                m.insert("opt".into(), json!(flags));
            }
            if a.nargs == Nargs::Zero {
                m.insert("flag".into(), json!(true));
            }
            if a.append {
                m.insert("append".into(), json!(true));
            }
            let nargs = match a.nargs {
                Nargs::Maybe => Some("?"),
                Nargs::Star => Some("*"),
                Nargs::Plus => Some("+"),
                Nargs::Zero | Nargs::One => None,
            };
            if let Some(n) = nargs {
                m.insert("nargs".into(), json!(n));
            }
            if !a.choices.is_empty() {
                m.insert("choices".into(), json!(a.choices));
            }
            let kind = match a.kind {
                Type::Int => Some("int"),
                Type::Seconds => Some("positive_seconds"),
                Type::Text => None,
            };
            if let Some(k) = kind {
                m.insert("type".into(), json!(k));
            }
            let default = match &a.default {
                Val::Text(t) => Some(json!(t.to_string_lossy())),
                Val::Int(n) => Some(json!(n)),
                Val::Num(n) => Some(json!(n)),
                Val::List(l) => Some(json!(l
                    .iter()
                    .map(|w| w.to_string_lossy().into_owned())
                    .collect::<Vec<_>>())),
                Val::None | Val::Flag(_) => None,
            };
            if let Some(d) = default {
                m.insert("default".into(), d);
            }
            // A positional's dest is its name ("pos" above).
            if !a.positional() && a.dest != Arg::dest_of(&flags) {
                m.insert("dest".into(), json!(a.dest));
            }
            if let Some(mv) = &a.metavar {
                m.insert("metavar".into(), json!(mv));
            }
            if a.hidden {
                m.insert("hidden".into(), json!(true));
            }
            args.push(Value::Object(m));
        }
        let mut spec = Map::new();
        spec.insert("command".into(), json!(command));
        spec.insert("usage".into(), json!(self.usage));
        spec.insert("args".into(), Value::Array(args));
        if !self.exclusive.is_empty() {
            let groups: Vec<Vec<&str>> = self
                .exclusive
                .iter()
                .map(|g| g.iter().map(|&i| self.args[i].flags[0].as_str()).collect())
                .collect();
            spec.insert("exclusive".into(), json!(groups));
        }
        if self.intermixed {
            spec.insert("intermixed".into(), json!(true));
        }
        Value::Object(spec)
    }

    fn find_flag(&self, flag: &[u8]) -> Option<usize> {
        self.args
            .iter()
            .position(|a| a.flags.iter().any(|f| f.as_bytes() == flag))
    }
}

/// The namespace: every argument's value by dest.
#[derive(Clone, Debug, PartialEq)]
pub struct Args {
    vals: Vec<(String, Val)>,
}

impl Args {
    pub fn get(&self, dest: &str) -> &Val {
        self.vals
            .iter()
            .find(|(d, _)| d == dest)
            .map(|(_, v)| v)
            .unwrap_or(&Val::None)
    }

    pub fn flag(&self, dest: &str) -> bool {
        matches!(self.get(dest), Val::Flag(true))
    }

    pub fn text(&self, dest: &str) -> Option<&OsStr> {
        match self.get(dest) {
            Val::Text(t) => Some(t.as_os_str()),
            _ => None,
        }
    }

    pub fn int(&self, dest: &str) -> Option<i64> {
        match self.get(dest) {
            Val::Int(n) => Some(*n),
            _ => None,
        }
    }

    pub fn num(&self, dest: &str) -> Option<f64> {
        match self.get(dest) {
            Val::Num(n) => Some(*n),
            _ => None,
        }
    }

    /// None when the option was never given; an empty list for one given
    /// without words (nargs="*").
    pub fn list(&self, dest: &str) -> Option<&[OsString]> {
        match self.get(dest) {
            Val::List(l) => Some(l.as_slice()),
            _ => None,
        }
    }
}

/// What parsing came to.
#[derive(Clone, Debug, PartialEq)]
pub enum Outcome {
    Args(Args),
    /// -h: print the usage and the help, exit 0.
    Help,
    /// A usage error (exit 2): the usage lines to show (the command's, or
    /// the top-level ones for leftover words) and the message.
    Usage(String, String),
}

/// repr() of an argument: of its text, with bytes that aren't UTF-8 as
/// Python shows the surrogates argv holds them as (\udcXX).
pub fn repr(arg: &OsStr) -> String {
    let bytes = arg.as_bytes();
    let Ok(text) = std::str::from_utf8(bytes) else {
        // Each chunk's repr, in one pair of quotes. The quote is Python's
        // pick for the whole text: " only when there is a ' and no ".
        let valid: String = bytes.utf8_chunks().map(|c| c.valid()).collect();
        let quote = if valid.contains('\'') && !valid.contains('"') {
            '"'
        } else {
            '\''
        };
        let mut out = String::new();
        out.push(quote);
        for chunk in bytes.utf8_chunks() {
            let inner = pyrepr::str_repr(chunk.valid());
            let (theirs, body) = (inner.chars().next(), &inner[1..inner.len() - 1]);
            if theirs == Some(quote) {
                out.push_str(body);
            } else {
                // Quoted the other way: undo its escape of its own quote,
                // and escape ours.
                for c in body.chars() {
                    if c == quote {
                        out.push('\\');
                    }
                    out.push(c);
                }
            }
            for b in chunk.invalid() {
                out.push_str(&format!("\\udc{:02x}", b));
            }
        }
        out.push(quote);
        return out;
    };
    pyrepr::str_repr(text)
}

/// positive_seconds(text): a finite number above zero, or its message.
fn positive_seconds(arg: &OsStr) -> Result<f64, String> {
    let value = arg
        .to_str()
        .and_then(|t| py_float_str(&pyrepr::ascii_number(t)));
    match value {
        None => Err(format!("{} is not a number of seconds", repr(arg))),
        Some(v) if v > 0.0 && v < f64::INFINITY => Ok(v),
        Some(_) => Err(format!(
            "seconds must be a finite number above 0, not {}",
            repr(arg)
        )),
    }
}

/// Why parsing stopped.
enum Stop {
    Help,
    /// The message of an error with the command's own usage.
    Error(String),
}

fn argument_error(arg: &Arg, message: &str) -> Stop {
    Stop::Error(format!("argument {}: {}", arg.name(), message))
}

/// An option as argparse classifies it: its argument (None when the parser
/// has no such option), how it was written, and the value written with it
/// ("-n5", "--lines=5").
type Optional<'a> = (Option<usize>, &'a [u8], Option<&'a [u8]>);

struct Run<'a> {
    spec: &'a Spec,
    words: &'a [OsString],
    pass: Pass,
    /// One letter per word: O for an option, A for anything else, - for
    /// the first "--".
    pattern: Vec<u8>,
    seen: Vec<bool>,
    seen_given: Vec<bool>,
    vals: Vec<Val>,
    extras: Vec<OsString>,
    /// Positionals not consumed yet: indexes into spec.args.
    positionals: Vec<usize>,
}

impl<'a> Run<'a> {
    /// argparse's _parse_optional.
    fn optional(&self, word: &'a OsStr) -> Result<Option<Optional<'a>>, Stop> {
        let arg = word.as_bytes();
        if arg.first() != Some(&b'-') {
            return Ok(None);
        }
        if let Some(i) = self.spec.find_flag(arg) {
            return Ok(Some((Some(i), arg, None)));
        }
        if arg.len() == 1 {
            return Ok(None);
        }
        if let Some(eq) = arg.iter().position(|&b| b == b'=') {
            if let Some(i) = self.spec.find_flag(&arg[..eq]) {
                return Ok(Some((Some(i), &arg[..eq], Some(&arg[eq + 1..]))));
            }
        }
        if !arg.starts_with(b"--") {
            // A short option with its value, or with more short flags,
            // stuck to it: "-n5", "-hn5".
            let mut found = Vec::new();
            for (i, a) in self.spec.args.iter().enumerate() {
                for flag in &a.flags {
                    if arg.len() >= 2 && flag.as_bytes() == &arg[..2] {
                        found.push((i, flag.as_str(), Some(&arg[2..])));
                    } else if flag.as_bytes().starts_with(arg) {
                        found.push((i, flag.as_str(), None));
                    }
                }
            }
            if found.len() > 1 {
                let names: Vec<&str> = found.iter().map(|f| f.1).collect();
                return Err(Stop::Error(format!(
                    "ambiguous option: {} could match {}",
                    cli::shown(word),
                    names.join(", ")
                )));
            }
            if let Some(&(i, _, explicit)) = found.first() {
                return Ok(Some((Some(i), &arg[..2.min(arg.len())], explicit)));
            }
        }
        let negative_options = self
            .spec
            .args
            .iter()
            .any(|a| a.flags.iter().any(|f| cli::negative_number(f.as_bytes())));
        if cli::negative_number(arg) && !negative_options {
            return Ok(None);
        }
        if arg.contains(&b' ') {
            return Ok(None);
        }
        Ok(Some((None, arg, None)))
    }

    /// One value, as its type and choices take it (argparse's _get_value
    /// and _check_value).
    fn value(&self, arg: &Arg, word: &OsStr) -> Result<Val, Stop> {
        let val = match arg.kind {
            Type::Text => Val::Text(word.to_os_string()),
            Type::Int => match word.to_str().and_then(pyrepr::py_int) {
                Some(n) => Val::Int(n),
                None => {
                    return Err(argument_error(
                        arg,
                        &format!("invalid int value: {}", repr(word)),
                    ))
                }
            },
            Type::Seconds => match positive_seconds(word) {
                Ok(n) => Val::Num(n),
                Err(message) => return Err(argument_error(arg, &message)),
            },
        };
        if !arg.choices.is_empty() && !arg.choices.iter().any(|c| c.as_bytes() == word.as_bytes()) {
            let list: Vec<String> = arg.choices.iter().map(|c| pyrepr::str_repr(c)).collect();
            return Err(argument_error(
                arg,
                &format!(
                    "invalid choice: {} (choose from {})",
                    repr(word),
                    list.join(", ")
                ),
            ));
        }
        Ok(val)
    }

    /// argparse's take_action: the words an argument got become its value.
    fn take(&mut self, index: usize, words: &[OsString], explicit: bool) -> Result<(), Stop> {
        let spec = self.spec;
        let arg = &spec.args[index];
        self.seen[index] = true;
        // The first "--" among a positional's words is dropped. An option
        // only ever holds one as its own value, which it keeps; so does a
        // positional whose one word it is (a "--" after the first).
        let mut words = words.to_vec();
        let the_word = arg.nargs == Nargs::One && words.len() == 1;
        if !explicit && !the_word {
            if let Some(at) = words.iter().position(|w| w == "--") {
                words.remove(at);
            }
        }
        // An optional positional left empty keeps its default, and doesn't
        // count as given (for the exclusive groups).
        let empty_default =
            arg.positional() && words.is_empty() && matches!(arg.nargs, Nargs::Maybe);
        let value = if empty_default {
            None
        } else {
            Some(match arg.nargs {
                Nargs::Zero => Val::Flag(true),
                // An option with nargs="?" and no word gets its const: None.
                Nargs::One | Nargs::Maybe => match words.first() {
                    Some(word) => self.value(arg, word)?,
                    None => Val::None,
                },
                Nargs::Star | Nargs::Plus => {
                    for word in &words {
                        self.value(arg, word)?;
                    }
                    Val::List(words.clone())
                }
            })
        };
        let Some(value) = value else {
            return Ok(());
        };
        self.seen_given[index] = true;
        for group in spec.exclusive.iter().filter(|g| g.contains(&index)) {
            if let Some(&other) = group.iter().find(|&&o| o != index && self.seen_given[o]) {
                return Err(argument_error(
                    arg,
                    &format!("not allowed with argument {}", spec.args[other].name()),
                ));
            }
        }
        if arg.help {
            return Err(Stop::Help);
        }
        if arg.append {
            let mut list = match std::mem::replace(&mut self.vals[index], Val::None) {
                Val::List(l) => l,
                _ => Vec::new(),
            };
            match value {
                Val::Text(t) => list.push(t),
                Val::List(l) => list.extend(l),
                _ => {}
            }
            self.vals[index] = Val::List(list);
        } else {
            self.vals[index] = value;
        }
        Ok(())
    }

    /// How many of the words from `start` an option takes.
    fn option_count(&self, arg: &Arg, start: usize) -> Result<usize, Stop> {
        let words = self.pattern[start.min(self.pattern.len())..]
            .iter()
            .take_while(|&&c| c == b'A')
            .count();
        match arg.nargs {
            Nargs::Zero => Ok(0),
            Nargs::One if words >= 1 => Ok(1),
            Nargs::One => Err(argument_error(arg, "expected one argument")),
            Nargs::Maybe => Ok(words.min(1)),
            Nargs::Star => Ok(words),
            Nargs::Plus if words >= 1 => Ok(words),
            Nargs::Plus => Err(argument_error(arg, "expected at least one argument")),
        }
    }

    /// argparse's consume_optional: the option at `start`, with what it
    /// takes. Returns where to go on.
    fn consume_optional(&mut self, start: usize, option: Optional<'a>) -> Result<usize, Stop> {
        let spec = self.spec;
        let (mut index, mut written, mut explicit) = option;
        // The short flags met on the way ("-hn5": -h, then -n with 5).
        let mut taken: Vec<(usize, Vec<OsString>, bool)> = Vec::new();
        let stop;
        loop {
            let Some(i) = index else {
                self.extras.push(self.words[start].clone());
                return Ok(start + 1);
            };
            let arg = &spec.args[i];
            let Some(value) = explicit else {
                let count = self.option_count(arg, start + 1)?;
                stop = start + 1 + count;
                taken.push((i, self.words[start + 1..stop].to_vec(), false));
                break;
            };
            if arg.nargs == Nargs::Zero && !written.starts_with(b"--") {
                // A short flag with more after it: the next letter is
                // another short option, the rest its value or more flags.
                let ignored = || {
                    argument_error(
                        arg,
                        &format!(
                            "ignored explicit argument {}",
                            repr(OsStr::from_bytes(value))
                        ),
                    )
                };
                // One character, not one byte: a letter that isn't ASCII
                // is no option.
                let Some(&letter) = value.first().filter(|b| b.is_ascii()) else {
                    return Err(ignored());
                };
                let next = [b'-', letter];
                let Some(n) = spec.find_flag(&next) else {
                    return Err(ignored());
                };
                taken.push((i, Vec::new(), false));
                index = Some(n);
                written = &b"-?"[..];
                explicit = if value.len() > 1 {
                    Some(&value[1..])
                } else {
                    None
                };
            } else if arg.nargs == Nargs::Zero {
                return Err(argument_error(
                    arg,
                    &format!(
                        "ignored explicit argument {}",
                        repr(OsStr::from_bytes(value))
                    ),
                ));
            } else {
                stop = start + 1;
                taken.push((i, vec![OsStr::from_bytes(value).to_os_string()], true));
                break;
            }
        }
        for (i, words, explicit) in taken {
            self.take(i, &words, explicit)?;
        }
        Ok(stop)
    }

    /// argparse's consume_positionals: as many of the positionals left as
    /// the words from `start` (up to the next option) can fill.
    fn consume_positionals(&mut self, start: usize) -> Result<usize, Stop> {
        let spec = self.spec;
        let nargs: Vec<Nargs> = self
            .positionals
            .iter()
            .map(|&i| spec.args[i].nargs)
            .collect();
        let pattern = &self.pattern[start.min(self.pattern.len())..];
        let counts = match_partial(&nargs, pattern);
        let mut at = start;
        let filled: Vec<usize> = self.positionals.drain(..counts.len()).collect();
        for (index, count) in filled.into_iter().zip(counts) {
            let words = self.words[at..at + count].to_vec();
            at += count;
            self.take(index, &words, false)?;
        }
        Ok(at)
    }

    fn run(&mut self, options: &[Option<Optional<'a>>]) -> Result<(), Stop> {
        let spec = self.spec;
        let last_option = options.iter().rposition(Option::is_some);
        let mut start = 0;
        while let Some(last) = last_option.filter(|&last| start <= last) {
            let next = (start..=last)
                .find(|&i| options[i].is_some())
                .unwrap_or(last);
            if start != next {
                let end = self.consume_positionals(start)?;
                if end > start {
                    start = end;
                    continue;
                }
            }
            if options[start].is_none() {
                self.extras.extend(self.words[start..next].iter().cloned());
                start = next;
            }
            let Some(option) = options[start] else {
                break;
            };
            start = self.consume_optional(start, option)?;
        }
        let stop = self.consume_positionals(start)?;
        self.extras.extend(self.words[stop..].iter().cloned());

        let missing: Vec<String> = spec
            .args
            .iter()
            .enumerate()
            .filter(|(i, a)| a.positional() && !self.seen[*i] && required(a))
            .map(|(_, a)| a.name())
            .collect();
        if !missing.is_empty() && self.pass != Pass::Options {
            return Err(Stop::Error(format!(
                "the following arguments are required: {}",
                missing.join(", ")
            )));
        }
        // The second pass asks for no option (argparse turns "required" off).
        let groups = spec
            .exclusive
            .iter()
            .filter(|_| self.pass != Pass::Positionals);
        for group in groups {
            if !group.iter().any(|&i| self.seen_given[i]) {
                let names: Vec<String> = group.iter().map(|&i| spec.args[i].name()).collect();
                return Err(Stop::Error(format!(
                    "one of the arguments {} is required",
                    names.join(" ")
                )));
            }
        }
        Ok(())
    }
}

/// A positional argparse insists on: every one but nargs="?" (3.9 counts
/// nargs="*" too; it is always matched, so it never shows).
fn required(arg: &Arg) -> bool {
    !matches!(arg.nargs, Nargs::Maybe)
}

/// argparse's _match_arguments_partial: the longest run of positionals,
/// from the first, whose patterns together match the start of `pattern`;
/// each one's count of words. A positional's pattern is its words between
/// any "-" (the first "--"): "-*A-*", "-*A?-*", "-*[A-]*", "-*A[A-]*",
/// matched greedily and backtracking, as the regular expressions are.
fn match_partial(nargs: &[Nargs], pattern: &[u8]) -> Vec<usize> {
    for n in (1..=nargs.len()).rev() {
        let mut counts = Vec::new();
        if match_from(&nargs[..n], pattern, 0, &mut counts) {
            return counts;
        }
    }
    Vec::new()
}

fn match_from(nargs: &[Nargs], pattern: &[u8], at: usize, counts: &mut Vec<usize>) -> bool {
    let Some((first, rest)) = nargs.split_first() else {
        return true;
    };
    let run = |from: usize, of: &[u8]| {
        pattern[from.min(pattern.len())..]
            .iter()
            .take_while(|c| of.contains(c))
            .count()
    };
    let is_word = |i: usize| pattern.get(i) == Some(&b'A');
    for before in (0..=run(at, b"-")).rev() {
        let p = at + before;
        let words: Vec<usize> = match first {
            Nargs::Zero => vec![0],
            Nargs::One => {
                if is_word(p) {
                    vec![1]
                } else {
                    vec![]
                }
            }
            Nargs::Maybe => {
                if is_word(p) {
                    vec![1, 0]
                } else {
                    vec![0]
                }
            }
            Nargs::Star => (0..=run(p, b"A-")).rev().collect(),
            Nargs::Plus => {
                if is_word(p) {
                    (1..=1 + run(p + 1, b"A-")).rev().collect()
                } else {
                    vec![]
                }
            }
        };
        for w in words {
            let q = p + w;
            for after in (0..=run(q, b"-")).rev() {
                counts.push(before + w + after);
                if match_from(rest, pattern, q + after, counts) {
                    return true;
                }
                counts.pop();
            }
        }
    }
    false
}

/// What one pass over the words reads.
#[derive(Clone, Copy, PartialEq)]
enum Pass {
    /// Everything, in argparse's own order.
    Whole,
    /// parse_known_intermixed_args' first pass: the options, wherever they
    /// are; every other word is left over.
    Options,
    /// Its second: the positionals, from what the first left over.
    Positionals,
}

/// What a pass came to.
struct Read {
    seen_given: Vec<bool>,
    vals: Vec<Val>,
    extras: Vec<OsString>,
}

fn pass(
    spec: &Spec,
    words: &[OsString],
    pass: Pass,
    before: Option<Read>,
) -> Result<Read, Outcome> {
    let before = before.unwrap_or_else(|| Read {
        seen_given: vec![false; spec.args.len()],
        vals: spec.args.iter().map(|a| a.default.clone()).collect(),
        extras: Vec::new(),
    });
    let mut run = Run {
        spec,
        words,
        pass,
        pattern: Vec::with_capacity(words.len()),
        seen: vec![false; spec.args.len()],
        seen_given: before.seen_given,
        vals: before.vals,
        extras: Vec::new(),
        positionals: (0..spec.args.len())
            .filter(|&i| pass != Pass::Options && spec.args[i].positional())
            .collect(),
    };
    let stopped = |stop| match stop {
        Stop::Help => Outcome::Help,
        Stop::Error(message) => Outcome::Usage(spec.usage.clone(), message),
    };
    let mut options: Vec<Option<Optional>> = Vec::with_capacity(words.len());
    let mut dashes = false;
    for word in words {
        if dashes {
            run.pattern.push(b'A');
            options.push(None);
        } else if word == "--" {
            dashes = true;
            run.pattern.push(b'-');
            options.push(None);
        } else {
            let option = run.optional(word).map_err(stopped)?;
            run.pattern.push(if option.is_some() { b'O' } else { b'A' });
            options.push(option);
        }
    }
    run.run(&options).map_err(stopped)?;
    Ok(Read {
        seen_given: run.seen_given,
        vals: run.vals,
        extras: run.extras,
    })
}

/// Read a command's arguments (what follows its name).
pub fn parse(spec: &Spec, words: &[OsString]) -> Outcome {
    // A "--" (before a message word that starts with "-") gets the plain
    // parser: Python 3.9's intermixed one drops it.
    let read = if spec.intermixed && !words.iter().any(|w| w == "--") {
        pass(spec, words, Pass::Options, None).and_then(|mut first| {
            let rest = std::mem::take(&mut first.extras);
            pass(spec, &rest, Pass::Positionals, Some(first))
        })
    } else {
        pass(spec, words, Pass::Whole, None)
    };
    let read = match read {
        Ok(read) => read,
        Err(outcome) => return outcome,
    };
    if !read.extras.is_empty() {
        // The front parser's error, as parse_args reports what a
        // subcommand left over.
        let words: Vec<String> = read.extras.iter().map(|w| cli::shown(w)).collect();
        return Outcome::Usage(
            cli::TOP_USAGE.to_string(),
            format!("unrecognized arguments: {}", words.join(" ")),
        );
    }
    let vals = spec
        .args
        .iter()
        .zip(read.vals)
        .filter(|(a, _)| !a.help)
        .map(|(a, v)| (a.dest.clone(), v))
        .collect();
    Outcome::Args(Args { vals })
}

/// Read a command's arguments, or print its help (exit 0) or the usage
/// error (exit 2) and leave.
pub fn parse_or_exit(spec: &Spec, words: &[OsString]) -> Args {
    match parse(spec, words) {
        Outcome::Args(args) => args,
        Outcome::Help => {
            out::print(&format!("{}\n\n{}", spec.usage, spec.help));
            out::exit(0)
        }
        Outcome::Usage(usage, message) => cli::usage_exit(&usage, &message),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Map, Value};
    use std::os::unix::ffi::OsStringExt;

    fn spec_from(spec: &Value) -> Spec {
        let mut s = Spec::new(spec["usage"].as_str().unwrap(), "");
        for a in spec["args"].as_array().unwrap() {
            let strs = |key: &str| -> Vec<&str> {
                a.get(key)
                    .and_then(Value::as_array)
                    .map(|l| l.iter().filter_map(Value::as_str).collect())
                    .unwrap_or_default()
            };
            let is = |key: &str| a.get(key).and_then(Value::as_bool).unwrap_or(false);
            let mut arg = if let Some(name) = a.get("pos").and_then(Value::as_str) {
                Arg::pos(name)
            } else if is("flag") {
                Arg::flag(&strs("opt"))
            } else {
                Arg::opt(&strs("opt"))
            };
            if is("append") {
                arg = arg.append();
            }
            match a.get("nargs").and_then(Value::as_str) {
                Some("?") => arg = arg.maybe(),
                Some("*") => arg = arg.star(),
                Some("+") => arg = arg.plus(),
                _ => {}
            }
            match a.get("type").and_then(Value::as_str) {
                Some("int") => arg = arg.int(),
                Some("positive_seconds") => arg = arg.seconds(),
                _ => {}
            }
            if a.get("choices").is_some() {
                arg = arg.choices(&strs("choices"));
            }
            if let Some(d) = a.get("dest").and_then(Value::as_str) {
                arg = arg.dest(d);
            }
            if let Some(m) = a.get("metavar").and_then(Value::as_str) {
                if arg.positional() {
                    arg = arg.metavar(m);
                }
            }
            match a.get("default") {
                Some(Value::String(t)) => arg = arg.default(Val::Text(OsString::from(t))),
                Some(Value::Number(n)) if n.is_i64() => {
                    arg = arg.default(Val::Int(n.as_i64().unwrap()))
                }
                Some(Value::Number(n)) => arg = arg.default(Val::Num(n.as_f64().unwrap())),
                _ => {}
            }
            s = s.arg(arg);
        }
        for group in spec
            .get("exclusive")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let flags: Vec<&str> = group
                .as_array()
                .unwrap()
                .iter()
                .filter_map(Value::as_str)
                .collect();
            s = s.exclusive(&flags);
        }
        if spec.get("intermixed").and_then(Value::as_bool) == Some(true) {
            s = s.intermixed();
        }
        s
    }

    fn word(v: &Value) -> OsString {
        match v {
            Value::String(s) => OsString::from(s),
            other => {
                let hex = other["hex"].as_str().unwrap();
                let bytes = (0..hex.len())
                    .step_by(2)
                    .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).unwrap())
                    .collect();
                OsString::from_vec(bytes)
            }
        }
    }

    fn text(w: &OsStr) -> Value {
        match w.to_str() {
            Some(t) => json!(t),
            None => {
                let hex: String = w.as_bytes().iter().map(|b| format!("{:02x}", b)).collect();
                json!({ "hex": hex })
            }
        }
    }

    /// What the fixture's Python side keeps of an outcome.
    fn shown(outcome: Outcome) -> Value {
        match outcome {
            Outcome::Help => json!({"help": true}),
            Outcome::Usage(usage, message) => {
                let prog = usage.strip_prefix("usage: ").unwrap();
                let prog = prog.split(" [").next().unwrap();
                let words: Vec<&str> = message.split_whitespace().take(5).collect();
                json!({"usage": usage, "error": format!("{}: error: {}", prog, words.join(" "))})
            }
            Outcome::Args(args) => {
                let mut values = Map::new();
                for (dest, val) in &args.vals {
                    let v = match val {
                        Val::None => Value::Null,
                        Val::Flag(b) => json!(b),
                        Val::Text(t) => text(t),
                        Val::Int(n) => json!(n),
                        Val::Num(n) => json!(n),
                        Val::List(l) => Value::Array(l.iter().map(|w| text(w)).collect()),
                    };
                    values.insert(dest.clone(), v);
                }
                json!({ "values": values })
            }
        }
    }

    /// The shared fixture: what real argparse parsers make of each argv,
    /// on every Python ("cases") and as 3.9 reads it ("cases_3_9").
    #[test]
    fn fixture() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/pure/argparse.json"
        );
        // REX_CREW_ARGPARSE_FIXTURE: another file of the same shape (a
        // larger, generated one, to compare against argparse at random).
        let path = std::env::var("REX_CREW_ARGPARSE_FIXTURE").unwrap_or(path.to_string());
        let fixture: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let mut failed = Vec::new();
        let mut count = 0;
        for list in ["cases", "cases_3_9"] {
            for case in fixture[list].as_array().unwrap() {
                let args = case["args"].as_array().unwrap();
                let spec = spec_from(&fixture["specs"][args[0].as_str().unwrap()]);
                let words: Vec<OsString> = args[1].as_array().unwrap().iter().map(word).collect();
                let mut want = case["want"].clone();
                // Past i64, Python keeps counting; this side stops at the bound.
                if let Some(lines) = want.pointer_mut("/values/lines") {
                    if lines.is_f64() || lines.as_u64().is_some_and(|n| n > i64::MAX as u64) {
                        let big = lines.as_f64().unwrap();
                        *lines = json!(if big < 0.0 { i64::MIN } else { i64::MAX });
                    }
                }
                let got = shown(parse(&spec, &words));
                count += 1;
                if got != want {
                    failed.push(format!("{}\n  got  {}\n  want {}", case["name"], got, want));
                }
            }
        }
        assert!(count > 400, "{}", count);
        assert!(
            failed.is_empty(),
            "{} differ:\n{}",
            failed.len(),
            failed.join("\n")
        );
    }

    #[test]
    fn getters() {
        let spec = Spec::new(
            "usage: rex-crew x [-h] [-n LINES] [--json] [--arg ARG] [name]",
            "",
        )
        .arg(Arg::opt(&["-n", "--lines"]).int().default(Val::Int(20)))
        .arg(Arg::flag(&["--json"]))
        .arg(Arg::opt(&["--arg"]).append())
        .arg(Arg::pos("name").maybe());
        let words: Vec<OsString> = ["dev", "--arg=a", "--arg", "b"]
            .iter()
            .map(OsString::from)
            .collect();
        let Outcome::Args(args) = parse(&spec, &words) else {
            panic!("not parsed");
        };
        assert_eq!(args.int("lines"), Some(20));
        assert!(!args.flag("json"));
        assert_eq!(args.text("name"), Some(OsStr::new("dev")));
        assert_eq!(args.list("arg").map(<[OsString]>::len), Some(2));
        assert_eq!(args.list("nope"), None);
        assert_eq!(args.num("lines"), None);
    }

    /// Past the five words the fixture compares: what 3.9 says was ignored.
    #[test]
    fn ignored_explicit_arguments() {
        let spec = Spec::new("usage: rex-crew x [-h] [--json]", "").arg(Arg::flag(&["--json"]));
        for (word, ignored) in [
            ("-h=x", "'x'"),
            ("-hh=x", "'=x'"),
            ("-hx", "'x'"),
            ("-h=", "''"),
            ("-hh=", "'='"),
            ("--json=x", "'x'"),
            ("--help=", "''"),
        ] {
            let got = parse(&spec, &[OsString::from(word)]);
            let Outcome::Usage(_, message) = got else {
                panic!("{}: {:?}", word, got);
            };
            let want = format!("ignored explicit argument {}", ignored);
            assert!(message.ends_with(&want), "{}: {}", word, message);
        }
    }

    #[test]
    fn repr_of_bytes() {
        let bad = OsString::from_vec(b"a\xffb".to_vec());
        assert_eq!(repr(&bad), "'a\\udcffb'");
        let bad = OsString::from_vec(b"it's\xff".to_vec());
        assert_eq!(repr(&bad), "\"it's\\udcff\"");
        let bad = OsString::from_vec(b"a\"b'\xfe\n".to_vec());
        assert_eq!(repr(&bad), "'a\"b\\'\\udcfe\\n'");
        assert_eq!(repr(OsStr::new("plain")), "'plain'");
    }
}
