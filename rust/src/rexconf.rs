//! Rex's init.lua as rex-crew reads it: where it is (rex_config_path())
//! and whether the lines install-rex wrote there still load something
//! (rex_loader_problem()), as bin/rex-crew has them.

use crate::agents::splitlines;
use crate::paths::{dirname, expanduser, is_file, join, join_all, var_set};

/// What marks a line of init.lua as rex-crew's.
pub const LUA_MARKER: &str = "-- rex-crew: managed line";

/// rex_config_path(): the init.lua that Rex reads: $REX_CONFIG, else
/// rex/init.lua in the config dir.
pub fn rex_config_path() -> String {
    if let Some(path) = var_set("REX_CONFIG") {
        return path;
    }
    let xdg = var_set("XDG_CONFIG_HOME").unwrap_or_else(|| expanduser("~/.config"));
    join_all(&[&xdg, "rex", "init.lua"])
}

/// lua_unquote(text): \n is a newline, any other escaped character itself.
fn lua_unquote(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars();
    while let Some(c) = chars.next() {
        match (c, chars.clone().next()) {
            ('\\', Some(next)) => {
                chars.next();
                out.push(if next == 'n' { '\n' } else { next });
            }
            _ => out.push(c),
        }
    }
    out
}

/// LOADER_DIR_RE searched in a line: the folder rex_loader_lines() names,
/// still as Lua wrote it.
///
///   package\.path = "((?:[^"\\]|\\.)*)/\?\.lua;" \.\. path
fn loader_dir(line: &str) -> Option<&str> {
    const OPEN: &str = "package.path = \"";
    const CLOSE: &str = "/?.lua;";
    let mut from = 0;
    while let Some(at) = line[from..].find(OPEN) {
        let body = &line[from + at + OPEN.len()..];
        // The string's characters up to its closing quote: an escaped one
        // is two, and the folder must end where one of them does.
        let mut ends = Vec::new();
        let mut chars = body.char_indices();
        let mut quote = None;
        while let Some((i, c)) = chars.next() {
            ends.push(i);
            match c {
                '"' => {
                    quote = Some(i);
                    break;
                }
                '\\' if chars.next().is_none() => break,
                _ => {}
            }
        }
        if let Some(quote) = quote {
            let folder = body[..quote].strip_suffix(CLOSE);
            if let Some(folder) = folder.filter(|f| ends.contains(&f.len())) {
                if body[quote..].starts_with("\" .. path") {
                    return Some(folder);
                }
            }
        }
        from += at + 1;
    }
    None
}

/// rex_loader_problem(init_path): why init.lua's rex-crew lines load
/// nothing, or None when they are fine or absent (or the file can't be
/// read as UTF-8).
///
/// The lines run inside pcall, so a moved or deleted checkout doesn't break
/// the rest of the config; Rex only logs it. This finds that case from the
/// file.
pub fn rex_loader_problem(init_path: &str) -> Option<String> {
    let text = String::from_utf8(std::fs::read(init_path).ok()?).ok()?;
    let ours: Vec<&str> = splitlines(&text)
        .into_iter()
        .filter(|line| line.contains(LUA_MARKER))
        .collect();
    if ours.is_empty() {
        return None;
    }
    let module = match ours.iter().find_map(|line| loader_dir(line)) {
        Some(folder) => join(&lua_unquote(folder), "rex_crew.lua"),
        // The one line that versions before 0.2.0 wrote.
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_folder_a_loader_line_names() {
        for (line, want) in [
            (
                "  package.path = \"/a/b/?.lua;\" .. path -- x",
                Some("/a/b"),
            ),
            ("package.path = \"/?.lua;\" .. path", Some("")),
            (
                "package.path = \"/a\\\"b\\\\/?.lua;\" .. path",
                Some("/a\\\"b\\\\"),
            ),
            // An escaped slash isn't the one before ?.lua.
            ("package.path = \"/a\\/?.lua;\" .. path", None),
            ("package.path = \"/a/?.lua;\" ..path", None),
            ("package.path = \"/a/?.lua;x\" .. path", None),
            ("package.path = \"/a/?.lua;", None),
            ("package.path = \"/a\\", None),
            (
                "package.path = \"a\" package.path = \"/b/?.lua;\" .. path",
                Some("/b"),
            ),
            (
                "package.path = \"package.path = \"/b/?.lua;\" .. path",
                Some("/b"),
            ),
            ("package_path = \"/a/?.lua;\" .. path", None),
            ("", None),
        ] {
            assert_eq!(loader_dir(line), want, "{:?}", line);
        }
    }

    #[test]
    fn unquoting() {
        assert_eq!(lua_unquote("a\\\"b\\\\c\\nd\\x"), "a\"b\\c\ndx");
        assert_eq!(lua_unquote("a\\"), "a\\");
        assert_eq!(lua_unquote("\\\\n"), "\\n");
    }
}
