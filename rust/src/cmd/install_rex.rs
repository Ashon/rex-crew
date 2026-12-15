//! `rex-crew install-rex`: the lines in Rex's init.lua that load
//! rex_crew.lua (the "Crew: Open Project…" action and the resume rules),
//! added, kept up to date, or removed again.
//!
//! The user's own lines go back byte for byte: init.lua is read as bytes
//! (one that isn't UTF-8 is refused before anything changes), and written
//! whole, to a temporary file renamed over it (the file a link points to,
//! when init.lua is one).

use std::ffi::CString;
use std::io::Write;
use std::os::unix::fs::PermissionsExt;

use crate::args::{self, Arg, Spec};
use crate::cli::Invocation;
use crate::crew_err;
use crate::error::Result;
use crate::fsx::{makedirs_named, FsError};
use crate::out;
use crate::paths::{dirname, expanduser, is_file, join, realpath, var_set};
use crate::pyrepr::{str_repr, strip};
use crate::rex::Rex;
use crate::selfstart::package_root;

const USAGE: &str = "usage: rex-crew install-rex [-h] [--uninstall] [--no-reload]
                            [--skip-without-rex]";
const HELP: &str = "add the \"Crew: Open Project…\" action and resume rules to Rex's init.lua

options:
  -h, --help          show this help message and exit
  --uninstall         remove the lines again
  --no-reload         don't ask Rex to reload init.lua
  --skip-without-rex  do nothing when Rex isn't installed (used by install.sh)
";

/// LUA_MARKER: every line rex-crew writes into init.lua carries it.
pub const LUA_MARKER: &str = "-- rex-crew: managed line";
/// Only the module that install-rex copied beside init.lua before 0.2.0 says this.
const OLD_LUA_MODULE_SIGN: &str =
    "`rex-crew install-rex` copies this file to Rex's config directory";
/// install-rex writes these setup options itself; any other is the user's.
/// `python` it wrote until 0.6.0 (the Python that ran the command): it is
/// dropped from older lines, as the native build needs none (rust-port.md
/// 6.4, phase 8).
const OWN_SETUP_OPTIONS: [&str; 2] = ["python", "rex_bin"];

/// rex_config_path(): the init.lua Rex reads: $REX_CONFIG, else
/// rex/init.lua in the config folder.
pub fn rex_config_path() -> String {
    if let Some(env) = var_set("REX_CONFIG") {
        return env;
    }
    let xdg = var_set("XDG_CONFIG_HOME").unwrap_or_else(|| expanduser("~/.config"));
    crate::paths::join_all(&[&xdg, "rex", "init.lua"])
}

/// rex_lua_dir(): the rex/ folder that holds rex_crew.lua.
pub fn rex_lua_dir() -> String {
    join(&package_root(), "rex")
}

/// str.splitlines(True): the lines with their ends, at every boundary
/// Python's str knows.
fn splitlines_keep(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0;
    let mut chars = text.char_indices().peekable();
    while let Some((at, c)) = chars.next() {
        let ends = matches!(
            c,
            '\n' | '\r'
                | '\x0b'
                | '\x0c'
                | '\x1c'
                | '\x1d'
                | '\x1e'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if !ends {
            continue;
        }
        let mut end = at + c.len_utf8();
        if c == '\r' {
            if let Some((_, '\n')) = chars.peek() {
                chars.next();
                end += 1;
            }
        }
        lines.push(&text[start..end]);
        start = end;
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// str.splitlines(): the lines without their ends.
fn splitlines(text: &str) -> Vec<&str> {
    splitlines_keep(text)
        .into_iter()
        .map(|ln| {
            let body = ln.trim_end_matches(['\n', '\r']);
            if body.len() < ln.len() {
                body
            } else {
                // one of the other boundaries: one character
                let mut chars = ln.chars();
                match chars.next_back() {
                    Some(c) if is_boundary(c) => chars.as_str(),
                    _ => ln,
                }
            }
        })
        .collect()
}

fn is_boundary(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r'
            | '\x0b'
            | '\x0c'
            | '\x1c'
            | '\x1d'
            | '\x1e'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

/// lua_quote(text): a Lua string literal.
fn lua_quote(text: &str) -> String {
    format!(
        "\"{}\"",
        text.replace('\\', "\\\\")
            .replace('"', "\\\"")
            .replace('\n', "\\n")
    )
}

/// rex_setup_call(rex_bin, extra): the setup{} call.
fn rex_setup_call(rex_bin: &str, extra: &[String]) -> String {
    let mut opts = vec![format!("rex_bin = {}", lua_quote(rex_bin))];
    opts.extend(extra.iter().cloned());
    format!("require(\"rex_crew\").setup{{ {} }}", opts.join(", "))
}

/// lua_split(body): a Lua table constructor's body split at its top-level
/// "," and ";". None when a string or brace is left open.
fn lua_split(body: &str) -> Option<Vec<&str>> {
    let mut parts = Vec::new();
    let mut depth = 0i64;
    let mut quote: Option<char> = None;
    let mut start = 0;
    let mut chars = body.char_indices();
    while let Some((i, ch)) = chars.next() {
        if let Some(q) = quote {
            if ch == '\\' {
                chars.next();
            } else if ch == q {
                quote = None;
            }
        } else if ch == '"' || ch == '\'' {
            quote = Some(ch);
        } else if ch == '{' {
            depth += 1;
        } else if ch == '}' {
            depth -= 1;
            if depth < 0 {
                return None;
            }
        } else if (ch == ',' || ch == ';') && depth == 0 {
            parts.push(&body[start..i]);
            start = i + 1;
        }
    }
    if quote.is_some() || depth != 0 {
        return None;
    }
    parts.push(&body[start..]);
    Some(parts)
}

/// LUA_NAME_RE: a Lua name, the whole text.
fn is_lua_name(text: &str) -> bool {
    let mut chars = text.chars();
    matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

/// LUA_NUMBER_RE: a Lua number, the whole text.
fn is_lua_number(text: &str) -> bool {
    let s = text.strip_prefix('-').unwrap_or(text);
    if let Some(hex) = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
        if !hex.is_empty() && hex.chars().all(|c| c.is_ascii_hexdigit()) {
            return true;
        }
    }
    let b = s.as_bytes();
    let digits = |from: usize| b[from..].iter().take_while(|c| c.is_ascii_digit()).count();
    let mut i = digits(0);
    if i > 0 {
        if b.get(i) == Some(&b'.') {
            i += 1 + digits(i + 1);
        }
    } else if b.first() == Some(&b'.') && digits(1) > 0 {
        i = 1 + digits(1);
    } else {
        return false;
    }
    if matches!(b.get(i), Some(b'e' | b'E')) {
        let mut j = i + 1;
        if matches!(b.get(j), Some(b'+' | b'-')) {
            j += 1;
        }
        let n = digits(j);
        if n > 0 {
            i = j + n;
        }
    }
    i == b.len()
}

/// LUA_STRING_RE: one quoted Lua string (either quote, escapes, no
/// newline), the whole text.
fn is_lua_string(text: &str) -> bool {
    let mut chars = text.chars();
    let Some(q) = chars.next().filter(|c| *c == '"' || *c == '\'') else {
        return false;
    };
    while let Some(c) = chars.next() {
        match c {
            '\\' => {
                if matches!(chars.next(), None | Some('\n')) {
                    return false;
                }
            }
            '\n' => return false,
            c if c == q => return chars.as_str().is_empty(),
            _ => {}
        }
    }
    false
}

/// lua_simple_value(text): a Lua literal that can be copied as it is: a
/// string, a number, true/false/nil, or a table of those (items or
/// name = value).
fn lua_simple_value(text: &str) -> bool {
    let text = strip(text);
    if matches!(text, "true" | "false" | "nil") || is_lua_number(text) || is_lua_string(text) {
        return true;
    }
    if text.len() >= 2 && text.starts_with('{') && text.ends_with('}') {
        let Some(mut items) = lua_split(&text[1..text.len() - 1]) else {
            return false;
        };
        if items.last().is_some_and(|last| strip(last).is_empty()) {
            items.pop(); // a trailing separator
        }
        return items.into_iter().all(|item| {
            let item = match item.split_once('=') {
                Some((name, value)) if is_lua_name(strip(name)) && !value.starts_with('=') => value,
                _ => item,
            };
            lua_simple_value(item)
        });
    }
    false
}

/// SETUP_LINE_RE.search(line): what is between `setup{` and the last
/// `} end)` after it.
fn setup_line_body(line: &str) -> Option<&str> {
    const HEAD: &str = "require(\"rex_crew\").setup{";
    let at = line.find(HEAD)? + HEAD.len();
    let end = line[at..].rfind("} end)")?;
    Some(&line[at..at + end])
}

/// user_setup_options(text): the user's own options from init.lua's
/// managed setup{} line, as Lua text. Every option that is a plain literal
/// is kept; anything else is dropped and named on stderr.
fn user_setup_options(text: &str) -> Vec<String> {
    user_setup_options_warning(text, &mut |msg| {
        out::eprint(&format!("rex-crew: {}\n", msg))
    })
}

/// user_setup_options() with its warnings given to warn.
fn user_setup_options_warning(text: &str, warn: &mut dyn FnMut(String)) -> Vec<String> {
    for line in splitlines(text) {
        if !line.contains(LUA_MARKER) {
            continue;
        }
        let Some(body) = setup_line_body(line) else {
            continue;
        };
        let Some(pieces) = lua_split(body) else {
            warn(format!(
                "dropped the setup options in init.lua: unbalanced quotes or braces in {}",
                str_repr(strip(body))
            ));
            return Vec::new();
        };
        let mut found = Vec::new();
        for piece in pieces {
            if strip(piece).is_empty() {
                continue;
            }
            let (name, value) = match piece.split_once('=') {
                Some((name, value)) => (strip(name), Some(value)),
                None => (strip(piece), None),
            };
            let keep =
                value.filter(|v| is_lua_name(name) && !v.starts_with('=') && lua_simple_value(v));
            let Some(value) = keep else {
                warn(format!(
                    "dropped a setup option from init.lua it can't keep: {}",
                    str_repr(strip(piece))
                ));
                continue;
            };
            if !OWN_SETUP_OPTIONS.contains(&name) {
                found.push(format!("{} = {}", name, strip(value)));
            }
        }
        return found;
    }
    Vec::new()
}

/// lua_unquote(text): a Lua string's body as text (\n, and \X as X).
fn lua_unquote(text: &str) -> String {
    let mut out = String::new();
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next() {
            Some('n') => out.push('\n'),
            Some('\n') => out.push_str("\\\n"), // `.` takes no newline
            Some(other) => out.push(other),
            None => out.push('\\'),
        }
    }
    out
}

/// LOADER_DIR_RE.search(line): the folder in `package.path = "DIR/?.lua;"
/// .. path`, as written (still quoted).
fn loader_dir(line: &str) -> Option<&str> {
    const HEAD: &str = "package.path = \"";
    const TAIL: &str = "/?.lua;\" .. path";
    for (at, _) in line.match_indices(HEAD) {
        let body = &line[at + HEAD.len()..];
        let mut chars = body.char_indices();
        while let Some((i, c)) = chars.next() {
            if body[i..].starts_with(TAIL) {
                return Some(&body[..i]);
            }
            match c {
                '"' => break,
                '\\' => match chars.next() {
                    Some((_, '\n')) | None => break,
                    _ => {}
                },
                _ => {}
            }
        }
    }
    None
}

/// rex_loader_problem(init_path, text): why init.lua's rex-crew lines load
/// nothing, or None when they are fine or absent.
fn rex_loader_problem(init_path: &str, text: &str) -> Option<String> {
    let ours: Vec<&str> = splitlines(text)
        .into_iter()
        .filter(|ln| ln.contains(LUA_MARKER))
        .collect();
    if ours.is_empty() {
        return None;
    }
    let module = match ours.iter().find_map(|ln| loader_dir(ln)) {
        Some(dir) => join(&lua_unquote(dir), "rex_crew.lua"),
        // the one line that versions before 0.2.0 wrote
        None => join(&dirname(init_path), "rex_crew.lua"),
    };
    if is_file(&module) {
        return None;
    }
    Some(format!(
        "{} loads {}, which is gone, so Rex has no \"Crew: Open Project…\" action or resume \
         rules; run `install.sh --rex` (or `rex-crew install-rex`) from the rex-crew checkout \
         you use now",
        init_path, module
    ))
}

/// rex_loader_lines(lua_dir, rex_bin, extra): the init.lua lines that load
/// rex_crew.lua from lua_dir, each with LUA_MARKER.
fn rex_loader_lines(lua_dir: &str, rex_bin: &str, extra: &[String]) -> Vec<String> {
    let body = [
        "do".to_string(),
        "  local path = package.path".to_string(),
        format!("  package.path = {} .. path", lua_quote(&format!("{}/?.lua;", lua_dir))),
        format!(
            "  local ok, err = pcall(function() {} end)",
            rex_setup_call(rex_bin, extra)
        ),
        "  package.path = path".to_string(),
        "  if not ok and not package.loaded[\"rex_crew.setup\"] then".to_string(),
        "    rex.action{ name = \"crew_open\", title = \"Crew: Open Project…\", category = \"Crew\","
            .to_string(),
        "      args = { project = \"string?\" }, run = function()".to_string(),
        "        error(\"rex-crew did not load (\" .. tostring(err):match(\"^[^\\n]*\") .. \"); \
         run install.sh --rex in your rex-crew checkout\", 0)"
            .to_string(),
        "      end }".to_string(),
        "  end".to_string(),
        "end".to_string(),
    ];
    body.iter()
        .map(|ln| format!("{} {}", ln, LUA_MARKER))
        .collect()
}

/// A new file from a mkstemp-style template (its last `suffix` bytes kept),
/// created 0600 and opened for writing: (its path, the file).
fn mkstemp(template: &str, suffix: usize) -> std::io::Result<(String, std::fs::File)> {
    let c = CString::new(template).map_err(|_| std::io::Error::from_raw_os_error(libc::EINVAL))?;
    let mut buf = c.into_bytes_with_nul();
    // SAFETY: buf is a writable NUL-terminated template ending in XXXXXX
    // plus `suffix` bytes; mkstemps fills the Xs in place.
    let fd = unsafe { libc::mkstemps(buf.as_mut_ptr().cast(), suffix as libc::c_int) };
    if fd < 0 {
        return Err(std::io::Error::last_os_error());
    }
    buf.pop();
    let path = String::from_utf8_lossy(&buf).into_owned();
    // SAFETY: fd was just opened by mkstemps and is owned by nothing else.
    let file = unsafe { <std::fs::File as std::os::fd::FromRawFd>::from_raw_fd(fd) };
    Ok((path, file))
}

/// The process's umask (read by setting it and putting it back).
fn umask() -> u32 {
    // SAFETY: umask can't fail; it is set back at once, before any file is made.
    unsafe {
        let um = libc::umask(0);
        libc::umask(um);
        um as u32
    }
}

/// check_rex_module(rex, lua_dir, extra): load rex_crew.lua in Rex's
/// checker, without the pcall init.lua wraps it in.
fn check_rex_module(rex: &Rex, lua_dir: &str, extra: &[String], init_path: &str) -> Result<()> {
    let dir = std::env::temp_dir();
    let dir = dir.to_string_lossy();
    let template = join(dir.trim_end_matches('/'), "rex-crew-check-XXXXXXXX.lua");
    let (probe, mut f) = mkstemp(&template, 4).map_err(|err| FsError {
        path: template.clone(),
        err,
    })?;
    let text = format!(
        "package.path = {} .. package.path\n{}\n",
        lua_quote(&format!("{}/?.lua;", lua_dir)),
        rex_setup_call(&rex.bin, extra)
    );
    let written = f.write_all(text.as_bytes());
    drop(f);
    let check = written
        .map_err(|err| FsError {
            path: probe.clone(),
            err,
        })
        .map_err(Into::into)
        .and_then(|()| rex.run(&["config", "check", &probe], None, false));
    let _ = std::fs::remove_file(&probe);
    let check = check?;
    if check.code != 0 {
        out::eprint(&format!("{}{}\n", check.stdout, check.stderr));
        return Err(crew_err!(
            "{}/rex_crew.lua has errors, so {} was not changed",
            lua_dir,
            init_path
        ));
    }
    Ok(())
}

/// is_old_rex_module(path): the copy that install-rex wrote beside
/// init.lua before 0.2.0 (its first 2048 characters carry the sign).
fn is_old_rex_module(path: &str) -> bool {
    let p = std::path::Path::new(path);
    if p.is_symlink() || !p.is_file() {
        return false;
    }
    let Ok(data) = std::fs::read(path) else {
        return false;
    };
    let text = match std::str::from_utf8(&data) {
        Ok(t) => t,
        Err(e) => match std::str::from_utf8(&data[..e.valid_up_to()]) {
            // Python fails on bad bytes inside the first chunk it decodes.
            Ok(t) if t.chars().count() >= 2048 && e.valid_up_to() >= 8192 => t,
            _ => return false,
        },
    };
    let end = text.char_indices().nth(2048).map_or(text.len(), |(i, _)| i);
    text[..end].contains(OLD_LUA_MODULE_SIGN)
}

/// write_init_lua(path, data): init.lua written whole, to a temporary file
/// renamed over it, so Rex never reads half of it. Through a link, the file
/// it points to is replaced and the link stays. Its mode is kept (a new
/// file's is 0666 less the umask, as open() makes it).
fn write_init_lua(path: &str, data: &[u8]) -> Result<()> {
    let named = |err| FsError {
        path: path.to_string(),
        err,
    };
    // init.lua's own folder is made, never the folder of a link's target:
    // a link that points nowhere fails as open() fails on it.
    makedirs_named(&dirname(&crate::paths::abspath(path)))?;
    let target = realpath(path);
    let folder = dirname(&target);
    let (tmp, mut f) = mkstemp(&join(&folder, ".init.lua.XXXXXXXX"), 0).map_err(named)?;
    let mode = match std::fs::metadata(&target) {
        Ok(meta) => meta.permissions().mode() & 0o7777,
        Err(_) => 0o666 & !umask(),
    };
    let done = f
        .write_all(data)
        .and_then(|()| f.set_permissions(std::fs::Permissions::from_mode(mode)))
        .and_then(|()| {
            drop(f);
            std::fs::rename(&tmp, &target)
        });
    if let Err(err) = done {
        let _ = std::fs::remove_file(&tmp);
        return Err(named(err).into());
    }
    Ok(())
}

/// shutil.copyfile(src, dst): the bytes, into a new file (0666 less the
/// umask); an error names the file it was about.
fn copyfile(src: &str, dst: &str) -> Result<()> {
    let data = std::fs::read(src).map_err(|err| FsError {
        path: src.to_string(),
        err,
    })?;
    std::fs::write(dst, data).map_err(|err| FsError {
        path: dst.to_string(),
        err,
    })?;
    Ok(())
}

struct Opts {
    uninstall: bool,
    no_reload: bool,
    skip_without_rex: bool,
}

fn install_rex(opts: &Opts) -> Result<()> {
    let init_path = rex_config_path();
    let old_module = join(&dirname(&init_path), "rex_crew.lua");
    let lua_dir = rex_lua_dir();
    let module = join(&lua_dir, "rex_crew.lua");
    let init_data = match std::fs::read(&init_path) {
        Ok(data) => Some(data),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(err) => {
            return Err(FsError {
                path: init_path,
                err,
            }
            .into())
        }
    };
    let init_text = match &init_data {
        None => None,
        // As it is, \r\n and all: the lines that aren't ours go back byte
        // for byte.
        Some(data) => Some(
            std::str::from_utf8(data)
                .map_err(|_| crew_err!("{} isn't valid UTF-8; nothing was changed", init_path))?,
        ),
    };
    let current = init_text.unwrap_or("");
    let stale = rex_loader_problem(&init_path, current);
    // Our lines, from this version or an older one, all carry the marker.
    let mut kept: String = splitlines_keep(current)
        .into_iter()
        .filter(|ln| !ln.contains(LUA_MARKER))
        .collect();
    let rex = match Rex::new() {
        Ok(rex) => Some(rex),
        Err(_) if opts.uninstall => None, // removing our lines needs no Rex
        Err(_) if opts.skip_without_rex => {
            out::print(
                "rex: Rex isn't installed, skipped; install Rex, then run `rex-crew install-rex`\n",
            );
            return Ok(());
        }
        Err(e) => return Err(e),
    };
    let new_text = match &rex {
        Some(rex) if !opts.uninstall => {
            if init_text.is_some() {
                // Our own lines run inside pcall, so any error here is the user's.
                let check = rex.run(&["config", "check", &init_path], None, false)?;
                if check.code != 0 {
                    out::eprint(&format!("{}{}\n", check.stdout, check.stderr));
                    return Err(crew_err!(
                        "rex config check already reports errors in {}, before any change; fix \
                         them and run install-rex again (nothing was changed)",
                        init_path
                    ));
                }
            }
            let extra = user_setup_options(current);
            check_rex_module(rex, &lua_dir, &extra, &init_path)?;
            if !kept.is_empty() && !kept.ends_with('\n') {
                kept.push('\n');
            }
            let lines = rex_loader_lines(&lua_dir, &rex.bin, &extra);
            format!("{}{}\n", kept, lines.join("\n"))
        }
        _ => kept,
    };

    let changed = new_text != current;
    let backup = format!("{}.rex-crew.bak", init_path);
    let mut backed_up = false;
    if changed {
        // Only the first change is backed up, so the backup stays the file
        // as it was before rex-crew touched it.
        if !current.is_empty() && !std::path::Path::new(&backup).exists() {
            copyfile(&init_path, &backup)?;
            backed_up = true;
        }
        write_init_lua(&init_path, new_text.as_bytes())?;
    }
    if let (Some(rex), true) = (&rex, changed) {
        let check = rex.run(&["config", "check", &init_path], None, false)?;
        if check.code != 0 {
            out::eprint(&format!("{}{}\n", check.stdout, check.stderr));
            if !opts.uninstall {
                match &init_data {
                    None => std::fs::remove_file(&init_path).map_err(|err| FsError {
                        path: init_path.clone(),
                        err,
                    })?,
                    Some(data) => write_init_lua(&init_path, data)?,
                }
                return Err(crew_err!(
                    "rex config check reports errors in {} with the rex-crew lines in it, so it \
                     was put back as it was",
                    init_path
                ));
            }
            out::eprint(&format!(
                "note: rex config check reports errors in {}\n",
                init_path
            ));
        }
    }
    if is_old_rex_module(&old_module) {
        std::fs::remove_file(&old_module).map_err(|err| FsError {
            path: old_module.clone(),
            err,
        })?;
        out::print(&format!(
            "removed {}, the copy that older versions installed\n",
            old_module
        ));
    }
    let mut reloaded = false;
    if let (Some(rex), true, false) = (&rex, changed, opts.no_reload) {
        reloaded = rex
            .run(&["config", "reload", "--autostart=false"], None, false)?
            .code
            == 0;
    }
    if opts.uninstall {
        if changed {
            out::print(&format!("removed the rex-crew lines from {}\n", init_path));
        } else {
            out::print(&format!("{} has no rex-crew lines\n", init_path));
        }
    } else {
        if stale.is_some() {
            out::print(&format!(
                "note: {} loaded rex-crew from a checkout that is gone; it loads {} now\n",
                init_path, module
            ));
        }
        out::print(&format!(
            "{} {} {}\n",
            init_path,
            if changed {
                "now loads"
            } else {
                "already loads"
            },
            module
        ));
        out::print("Rex palette: \"Crew: Open Project…\"  (CLI: rex do crew_open)\n");
    }
    if backed_up {
        out::print(&format!("saved the old init.lua as {}\n", backup));
    }
    if changed && rex.is_some() && !opts.no_reload && !reloaded {
        out::print("Rex isn't running here; it reads init.lua when it starts\n");
    }
    Ok(())
}

/// The command's parser (tests/fixtures/pure/argparse.json pins it).
pub fn spec() -> Spec {
    Spec::new(USAGE, HELP)
        .arg(Arg::flag(&["--uninstall"]))
        .arg(Arg::flag(&["--no-reload"]))
        .arg(Arg::flag(&["--skip-without-rex"]))
}

pub fn run(inv: &Invocation) {
    let args = args::parse_or_exit(&spec(), &inv.rest);
    super::ended(install_rex(&Opts {
        uninstall: args.flag("uninstall"),
        no_reload: args.flag("no_reload"),
        skip_without_rex: args.flag("skip_without_rex"),
    }));
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    /// tests/fixtures/pure/NAME.json (once checked against the Python too).
    fn pure_fixture(name: &str) -> Value {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
    }

    fn strings(v: &Value) -> Vec<String> {
        v.as_array()
            .unwrap()
            .iter()
            .map(|s| s.as_str().unwrap().to_string())
            .collect()
    }

    #[test]
    fn lua_quote_fixture() {
        for case in pure_fixture("lua_quote")["cases"].as_array().unwrap() {
            let got = lua_quote(case["args"][0].as_str().unwrap());
            assert_eq!(json!(got), case["want"], "{}", case["name"]);
        }
    }

    #[test]
    fn rex_setup_call_fixture() {
        for case in pure_fixture("rex_setup_call")["cases"].as_array().unwrap() {
            let a = &case["args"];
            let got = rex_setup_call(a[0].as_str().unwrap(), &strings(&a[1]));
            assert_eq!(json!(got), case["want"], "{}", case["name"]);
        }
    }

    #[test]
    fn rex_loader_lines_fixture() {
        for case in pure_fixture("rex_loader_lines")["cases"]
            .as_array()
            .unwrap()
        {
            let a = &case["args"];
            let got = rex_loader_lines(
                a[0].as_str().unwrap(),
                a[1].as_str().unwrap(),
                &strings(&a[2]),
            );
            assert_eq!(json!(got), case["want"], "{}", case["name"]);
        }
    }

    #[test]
    fn user_setup_options_fixture() {
        for case in pure_fixture("user_setup_options")["cases"]
            .as_array()
            .unwrap()
        {
            let text = case["args"][0]
                .as_str()
                .unwrap_or("")
                .replace("{marker}", LUA_MARKER);
            let mut warned = Vec::new();
            let found = user_setup_options_warning(&text, &mut |m| warned.push(m));
            assert_eq!(
                json!({"found": found, "warned": warned}),
                case["want"],
                "{}",
                case["name"]
            );
        }
    }

    #[test]
    fn lua_literals() {
        for yes in ["1", "-1.5", ".5", "1.", "0x1F", "1e10", "2E-3", "-0X0"] {
            assert!(is_lua_number(yes), "{}", yes);
        }
        for no in ["", "-", "0x", "1.2.3", "e5", "1e", "1e+", ".", "1x"] {
            assert!(!is_lua_number(no), "{}", no);
        }
        for yes in [r#""a""#, "'b'", r#""a\"b""#, r#""""#] {
            assert!(is_lua_string(yes), "{}", yes);
        }
        for no in [r#""a"#, r#""a" "b""#, r#""a\""#, "'a\"", "\"a\nb\""] {
            assert!(!is_lua_string(no), "{}", no);
        }
        assert!(lua_simple_value(" { 1, a = 'x'; {true}, } "));
        assert!(lua_simple_value("{}"));
        assert!(!lua_simple_value("{ f() }"));
        assert!(!lua_simple_value("{"));
        assert!(!lua_simple_value("os.getenv(\"X\")"));
        assert_eq!(
            lua_split("a, 'b,c'; {d, e}"),
            Some(vec!["a", " 'b,c'", " {d, e}"])
        );
        assert_eq!(lua_split("a, \"b"), None);
        assert_eq!(lua_split("a}"), None);
    }

    #[test]
    fn setup_options() {
        let line = format!(
            "  local ok, err = pcall(function() require(\"rex_crew\").setup{{ python = \"p\", \
             rex_bin = \"r\", grace = 30, name = \"x; y\" }} end) {}",
            LUA_MARKER
        );
        assert_eq!(
            user_setup_options(&line),
            vec!["grace = 30", "name = \"x; y\""]
        );
        assert_eq!(
            user_setup_options("no marker setup{ a = 1 } end)"),
            Vec::<String>::new()
        );
    }

    #[test]
    fn loader_dir_and_lines() {
        let line = r#"  package.path = "/a/b\"c/?.lua;" .. path"#;
        assert_eq!(loader_dir(line), Some(r#"/a/b\"c"#));
        assert_eq!(lua_unquote(r#"/a/b\"c\n"#), "/a/b\"c\n");
        assert_eq!(loader_dir(r#"package.path = "x" .. path"#), None);
        let lines = rex_loader_lines("/r", "/rex", &[]);
        assert_eq!(lines.len(), 12);
        assert_eq!(
            lines[8],
            format!(
                "        error(\"rex-crew did not load (\" .. tostring(err):match(\"^[^\\n]*\") \
                 .. \"); run install.sh --rex in your rex-crew checkout\", 0) {}",
                LUA_MARKER
            )
        );
    }

    #[test]
    fn lines_split_as_python_splits_them() {
        assert_eq!(
            splitlines_keep("a\r\nb\rc\x0cd"),
            vec!["a\r\n", "b\r", "c\x0c", "d"]
        );
        assert_eq!(splitlines("a\r\nb\rc\x0cd\n"), vec!["a", "b", "c", "d"]);
        assert_eq!(splitlines_keep(""), Vec::<&str>::new());
    }
}
