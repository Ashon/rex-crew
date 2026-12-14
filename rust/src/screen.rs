//! Reading an agent's screen: whether the user has typed into its input box
//! (prompt_input), from the pane's `format vt` text. This gates every mail
//! notice: any drift here types into a user's half-written prompt, so the
//! screens of tests/fixtures/vt (real panes) are replayed below.

use crate::pyrepr::is_space;

/// One screen cell: its character, and whether it is dim (a suggestion).
type Cell = (char, bool);

/// VT_CURSOR_RE, r"\x1b\[(\d+);(\d+)H$": the cursor's position, which
/// `extra_cursor` puts last. (where it starts, row, column), both as
/// written (from 1). `$` also matches before one final newline.
fn cursor(vt: &str) -> Option<(usize, i64, i64)> {
    let body = vt.strip_suffix('\n').unwrap_or(vt);
    let body = body.strip_suffix('H')?;
    let start = body.rfind("\x1b[")?;
    let (row, col) = body[start + 2..].split_once(';')?;
    let number = |s: &str| {
        (!s.is_empty() && s.chars().all(|c| c.is_ascii_digit()))
            .then(|| s.parse::<i64>().unwrap_or(i64::MAX))
    };
    Some((start, number(row)?, number(col)?))
}

/// One match of VT_SEQ_RE at the start of text (which starts with ESC):
/// (its length in bytes, the parameters and final letter of a CSI
/// sequence).
///
///   \x1b\[([0-9;:?]*)([A-Za-z])  |  \x1b\][^\x07\x1b]*(?:\x07|\x1b\\)  |  \x1b.
fn sequence(text: &str) -> Option<(usize, Option<(&str, char)>)> {
    let rest = &text[1..];
    if let Some(csi) = rest.strip_prefix('[') {
        let params = csi
            .find(|c: char| !(c.is_ascii_digit() || matches!(c, ';' | ':' | '?')))
            .unwrap_or(csi.len());
        if let Some(last) = csi[params..]
            .chars()
            .next()
            .filter(char::is_ascii_alphabetic)
        {
            return Some((2 + params + 1, Some((&csi[..params], last))));
        }
    }
    if let Some(osc) = rest.strip_prefix(']') {
        let end = osc.find(['\x07', '\x1b']).unwrap_or(osc.len());
        if osc[end..].starts_with('\x07') {
            return Some((2 + end + 1, None));
        }
        if osc[end..].starts_with("\x1b\\") {
            return Some((2 + end + 2, None));
        }
    }
    // ESC and any one character but a newline ("." in the regex).
    let next = rest.chars().next().filter(|c| *c != '\n')?;
    Some((1 + next.len_utf8(), None))
}

/// sgr_dim(params, dim): whether text is dim after an SGR sequence with
/// these parameters. The arguments of a colour (38/48/58;5;n, 38;2;r;g;b,
/// 38:2::r:g:b) are skipped, not read as attributes.
fn sgr_dim(params: &str, mut dim: bool) -> bool {
    let tokens: Vec<&str> = if params.is_empty() { "0" } else { params }
        .split(';')
        .collect();
    let mut i = 0;
    while i < tokens.len() {
        let t = tokens[i];
        i += 1;
        if t.contains(':') {
            continue; // a colour with its arguments in one token
        }
        if matches!(t, "38" | "48" | "58") {
            match tokens.get(i) {
                Some(&"5") => i += 2,
                Some(&"2") => i += 4,
                _ => {}
            }
            continue;
        }
        match t {
            "" | "0" | "22" => dim = false,
            "2" => dim = true,
            _ => {}
        }
    }
    dim
}

/// vt_lines(vt): a vt screen dump's lines, each a list of cells.
fn vt_lines(vt: &str) -> Vec<Vec<Cell>> {
    let mut lines: Vec<Vec<Cell>> = Vec::new();
    let mut line: Vec<Cell> = Vec::new();
    let mut dim = false;
    let mut put = |text: &str, dim: bool, line: &mut Vec<Cell>| {
        for ch in text.chars() {
            if ch == '\n' {
                lines.push(std::mem::take(line));
            } else if ch != '\r' {
                line.push((ch, dim));
            }
        }
    };
    let mut rest = vt;
    while let Some(at) = rest.find('\x1b') {
        let Some((len, csi)) = sequence(&rest[at..]) else {
            // A lone ESC (the last character, or before a newline) is text.
            let end = at + 1;
            put(&rest[..end], dim, &mut line);
            rest = &rest[end..];
            continue;
        };
        put(&rest[..at], dim, &mut line);
        rest = &rest[at + len..];
        match csi {
            Some((params, 'm')) => dim = sgr_dim(params, dim),
            // int(params or 1): the cursor moved right over that many cells.
            Some((params, 'C')) => {
                let n = if params.is_empty() {
                    Some(1)
                } else {
                    params.parse::<usize>().ok()
                };
                // The Python's int() raises on "1;2" or "?5": a screen rex
                // never writes. Nothing is put for it here.
                put(&" ".repeat(n.unwrap_or(0).min(10_000)), dim, &mut line);
            }
            _ => {}
        }
    }
    put(rest, dim, &mut line);
    lines.push(line);
    lines
}

fn text(cells: &[Cell]) -> String {
    cells.iter().map(|(c, _)| *c).collect()
}

/// is_rule(cells): a line of the box's frame.
fn is_rule(cells: &[Cell]) -> bool {
    crate::pyrepr::strip(&text(cells)).starts_with('\u{2500}')
}

/// re.search("↑ ?[0-9]+ more", line): the rule of a box whose input is
/// longer than it shows.
fn more_above(line: &str) -> bool {
    line.match_indices('\u{2191}').any(|(at, arrow)| {
        let rest = &line[at + arrow.len()..];
        let rest = rest.strip_prefix(' ').unwrap_or(rest);
        let digits = rest.chars().take_while(char::is_ascii_digit).count();
        let after: String = rest.chars().skip(digits).collect();
        digits > 0 && after.starts_with(" more")
    })
}

/// What prompt_input() answers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Input {
    Empty,
    Text,
}

/// prompt_input(vt, marker): whether the user has typed into an agent's
/// input box, from its screen: Empty, Text, or None when it can't tell: no
/// cursor, or the cursor isn't inside the box (between its top and bottom
/// rules of "─"; a dialog, another screen). Claude Code keeps the
/// terminal's cursor at its caret. Inside the box, only a bare marker and
/// space (with at most a dim suggested prompt after it), the caret right
/// after them, is empty; anything else is text: words after the marker,
/// more lines, a long input scrolled inside the box ("─── ↑ 4 more ───",
/// the marker off screen), a shell-mode "!" line.
pub fn prompt_input(vt: Option<&str>, marker: &str) -> Option<Input> {
    let vt = vt.unwrap_or("");
    let (start, row, col) = cursor(vt)?;
    let row = row - 1;
    let lines = vt_lines(&vt[..start]);
    if row < 0 || row >= lines.len() as i64 {
        return None;
    }
    let row = row as usize;
    if is_rule(&lines[row]) {
        return None;
    }
    let top = (0..row).rev().find(|&i| is_rule(&lines[i]))?;
    let bottom = (row + 1..lines.len()).find(|&i| is_rule(&lines[i]))?;
    if more_above(&text(&lines[top])) {
        // The input is longer than the box (the rule may also carry the
        // session's name, "─── proj/leader ─", which says nothing).
        return Some(Input::Text);
    }
    let body = &lines[top + 1..bottom];
    if body.len() != 1 {
        return Some(Input::Text);
    }
    let cells = &body[0];
    let marker_len = marker.chars().count();
    let head: String = cells.iter().take(marker_len).map(|(c, _)| *c).collect();
    if head != marker || col > marker_len as i64 + 2 {
        return Some(Input::Text);
    }
    // str.isspace() and char::is_whitespace differ on U+001C..U+001F only,
    // which Python counts as space.
    let space = |c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c);
    if cells
        .iter()
        .skip(marker_len)
        .any(|(c, dim)| !space(*c) && !dim)
    {
        return Some(Input::Text);
    }
    Some(Input::Empty)
}

/// One match of BACKGROUND_FOOTER_RE starting where `rest` does (after the
/// line's start or a "·"): its count.
///
///   \s*([0-9]+)\s+(?:shells?|agents?|subagents?|background tasks?|tasks?)\s*(?:·|$)
fn footer_count(rest: &str) -> Option<u64> {
    let rest = rest.trim_start_matches(is_space);
    let digits = rest.len() - rest.trim_start_matches(|c: char| c.is_ascii_digit()).len();
    let after = rest[digits..].trim_start_matches(is_space);
    if digits == 0 || after.len() == rest.len() - digits {
        return None;
    }
    let ends = |tail: &str| {
        let tail = tail.trim_start_matches(is_space);
        tail.is_empty() || tail.starts_with('\u{b7}')
    };
    let named = ["shell", "agent", "subagent", "background task", "task"]
        .iter()
        .filter_map(|word| after.strip_prefix(word))
        .any(|tail| tail.strip_prefix('s').is_some_and(ends) || ends(tail));
    // A count no pane shows (beyond 64 bits) reads as none.
    named.then(|| rest[..digits].parse().unwrap_or(0))
}

/// background_on_screen(vt): how many background tasks Claude Code's footer
/// (the screen's last non-empty line) says run, from a `format vt` screen;
/// 0 for none or no screen. A count in the conversation above doesn't
/// count.
pub fn background_on_screen(vt: Option<&str>) -> u64 {
    let Some(vt) = vt.filter(|vt| !vt.is_empty()) else {
        return 0;
    };
    // re.sub(r"\x1b\[[0-9;:?]*[A-Za-z]", "", vt)
    let mut text = String::with_capacity(vt.len());
    let mut rest = vt;
    while let Some(at) = rest.find("\x1b[") {
        text.push_str(&rest[..at]);
        let csi = &rest[at + 2..];
        let params = csi
            .find(|c: char| !(c.is_ascii_digit() || matches!(c, ';' | ':' | '?')))
            .unwrap_or(csi.len());
        if csi[params..].starts_with(|c: char| c.is_ascii_alphabetic()) {
            rest = &csi[params + 1..];
        } else {
            text.push_str("\x1b[");
            rest = csi;
        }
    }
    text.push_str(rest);
    let text = text.replace('\r', "");
    let Some(line) = text
        .split('\n')
        .map(|l| l.trim_matches(is_space))
        .rfind(|l| !l.is_empty())
    else {
        return 0;
    };
    // The leftmost match: from the line's start, else after a "·".
    footer_count(line)
        .or_else(|| {
            line.match_indices('\u{b7}')
                .find_map(|(at, dot)| footer_count(&line[at + dot.len()..]))
        })
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    #[test]
    fn background_on_screen_fixture() {
        let path = format!("{}/pure/background_on_screen.json", fixtures());
        let fixture: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let cases = fixture["cases"].as_array().unwrap();
        for case in cases {
            let screen = case["screen"].as_str().map(|name| {
                std::fs::read_to_string(format!("{}/vt/{}", fixtures(), name)).unwrap()
            });
            assert_eq!(
                Some(background_on_screen(screen.as_deref())),
                case["want"].as_u64(),
                "{}",
                case["name"]
            );
        }
        assert!(cases.len() >= 5);
    }

    #[test]
    fn more_above_counts_in_ascii_digits() {
        assert!(more_above(
            "\u{2500}\u{2500} \u{2191} 4 more \u{2500}\u{2500}"
        ));
        assert!(more_above("\u{2191}12 more"));
        // [0-9], as the Python's pattern: not every digit Unicode knows.
        assert!(!more_above("\u{2191} \u{663} more"));
        assert!(!more_above("\u{2191} \u{bd} more"));
        assert!(!more_above("\u{2191}  4 more"));
        assert!(!more_above("\u{2191} more"));
        assert!(!more_above("\u{2191} 4more"));
    }

    #[test]
    fn the_footer() {
        for (line, want) in [
            ("3 shells", 3),
            ("x \u{b7} 3 shells \u{b7} y", 3),
            ("  12 background tasks  ", 12),
            ("1 task\u{b7}", 1),
            ("\u{b7}2 agents", 2),
            ("x \u{b7} 1 subagent", 1),
            ("3 shellss", 0),
            ("3shells", 0),
            ("x 3 shells", 0),
            ("3 shells x", 0),
            ("shells", 0),
            ("3 shells \u{b7} 4 tasks", 3),
            ("3 shell x \u{b7} 4 tasks", 4),
            ("a\n\x1b[2m 2 shells \x1b[0m\r\n\n  \n", 2),
            ("2 shells\x1b[1;1H", 2),
            ("2 shells\x1b[1~", 0),
            ("", 0),
        ] {
            assert_eq!(background_on_screen(Some(line)), want, "{:?}", line);
        }
        assert_eq!(background_on_screen(None), 0);
    }

    fn fixtures() -> String {
        format!("{}/../tests/fixtures", env!("CARGO_MANIFEST_DIR"))
    }

    #[test]
    fn prompt_input_fixture() {
        let path = format!("{}/pure/prompt_input.json", fixtures());
        let fixture: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let cases = fixture["cases"].as_array().unwrap();
        for case in cases {
            let screen = case["screen"].as_str().map(|name| {
                std::fs::read_to_string(format!("{}/vt/{}", fixtures(), name)).unwrap()
            });
            let want = match case["want"].as_str() {
                Some("empty") => Some(Input::Empty),
                Some("text") => Some(Input::Text),
                Some(other) => panic!("{}", other),
                None => None,
            };
            assert_eq!(
                prompt_input(screen.as_deref(), case["marker"].as_str().unwrap()),
                want,
                "{}",
                case["name"]
            );
        }
        assert!(cases.len() >= 19);
    }

    fn boxed(body: &str, cursor: &str) -> String {
        format!(
            "hello\n\u{2500}\u{2500}\u{2500}\n{}\n\u{2500}\u{2500}\u{2500}\n{}",
            body, cursor
        )
    }

    #[test]
    fn the_cursor() {
        assert_eq!(cursor("x\x1b[3;4H"), Some((1, 3, 4)));
        assert_eq!(cursor("x\x1b[3;4H\n"), Some((1, 3, 4)));
        assert_eq!(cursor("x\x1b[3;4H\n\n"), None);
        assert_eq!(cursor("x\x1b[3;4Hy"), None);
        assert_eq!(cursor("x\x1b[;4H"), None);
        assert_eq!(cursor("x\x1b[3H"), None);
        assert_eq!(cursor("\x1b[1;1H\x1b[03;004H"), Some((6, 3, 4)));
        assert_eq!(cursor(""), None);
    }

    #[test]
    fn screens_made_by_hand() {
        let m = "\u{276f}";
        for (vt, want) in [
            (boxed("\u{276f} ", "\x1b[3;3H"), Some(Input::Empty)),
            (boxed("\u{276f}", "\x1b[3;2H"), Some(Input::Empty)),
            (boxed("\u{276f} hi", "\x1b[3;5H"), Some(Input::Text)),
            // Dim text after the marker is a suggestion; the caret is still at the start.
            (
                boxed("\u{276f} \x1b[2mtry this\x1b[22m", "\x1b[3;3H"),
                Some(Input::Empty),
            ),
            (
                boxed("\u{276f} \x1b[2mtry\x1b[0m this", "\x1b[3;3H"),
                Some(Input::Text),
            ),
            (
                boxed("\u{276f} \x1b[38;5;2mgreen\x1b[0m", "\x1b[3;3H"),
                Some(Input::Text),
            ),
            (
                boxed("\u{276f} \x1b[2;38;2;1;2;3mdim\x1b[0m", "\x1b[3;3H"),
                Some(Input::Empty),
            ),
            (
                boxed("\u{276f} \x1b[38:2::1:2:3;2mdim\x1b[0m", "\x1b[3;3H"),
                Some(Input::Empty),
            ),
            // The caret further right than the marker and its space.
            (boxed("\u{276f}    ", "\x1b[3;6H"), Some(Input::Text)),
            (boxed("! ls", "\x1b[3;5H"), Some(Input::Text)),
            (boxed("\u{276f} a\n  b", "\x1b[4;4H"), Some(Input::Text)),
            // The cursor on a rule, above the box, or past the screen.
            (boxed("\u{276f} ", "\x1b[2;1H"), None),
            (boxed("\u{276f} ", "\x1b[1;1H"), None),
            (boxed("\u{276f} ", "\x1b[9;1H"), None),
            (boxed("\u{276f} ", "\x1b[0;1H"), None),
            (boxed("\u{276f} ", ""), None),
            // Cursor-right as spaces; a title sequence; a lone escape.
            (
                boxed("\u{276f}\x1b[1C\x1b]0;title\x07", "\x1b[3;3H"),
                Some(Input::Empty),
            ),
            (boxed("\u{276f} \x1b[3Cx", "\x1b[3;3H"), Some(Input::Text)),
            (boxed("\u{276f} \x1b", "\x1b[3;3H"), Some(Input::Text)),
        ] {
            assert_eq!(prompt_input(Some(&vt), m), want, "{:?}", vt);
        }
        let scrolled =
            "\u{2500}\u{2500} \u{2191} 4 more \u{2500}\n  text\n\u{2500}\u{2500}\n\x1b[2;3H";
        assert_eq!(prompt_input(Some(scrolled), m), Some(Input::Text));
        let named = "\u{2500}\u{2500} proj/leader \u{2500}\n\u{276f} \n\u{2500}\u{2500}\n\x1b[2;3H";
        assert_eq!(prompt_input(Some(named), m), Some(Input::Empty));
        assert_eq!(prompt_input(None, m), None);
    }
}
