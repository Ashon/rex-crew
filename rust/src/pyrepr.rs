//! Python's view of what JSON holds: repr(), for the error messages
//! bin/rex-crew builds with %r ("bad crew name 'X'", "project 'X': ... is
//! missing"; the pure fixture tests/fixtures/pure/py_repr.json pins it),
//! truthiness (`x or default`), and str.strip().
//!
//! Known differences, none of which bin/rex-crew's own files hold: a JSON
//! string with a lone surrogate escape (serde_json refuses it; Python reads
//! it), and integers past 64 bits (serde_json reads them as floats).

use crate::jsonfmt::float_repr;
use crate::unicode_tables::NOT_PRINTABLE;
use serde_json::Value;

fn printable(c: char) -> bool {
    let cp = c as u32;
    NOT_PRINTABLE
        .binary_search_by(|&(lo, hi)| {
            if hi < cp {
                std::cmp::Ordering::Less
            } else if lo > cp {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_err()
}

/// repr(s) for a str.
pub fn str_repr(s: &str) -> String {
    os_repr(s.as_bytes())
}

/// repr() of an argument as Python's argv holds it: valid UTF-8 as str_repr
/// shows it, each undecodable byte as the surrogate it reads as (\udcXX).
pub fn os_repr(bytes: &[u8]) -> String {
    let quote = if bytes.contains(&b'\'') && !bytes.contains(&b'"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::with_capacity(bytes.len() + 2);
    out.push(quote);
    for chunk in bytes.utf8_chunks() {
        escape_into(&mut out, chunk.valid(), quote);
        for b in chunk.invalid() {
            out.push_str(&format!("\\udc{:02x}", b));
        }
    }
    out.push(quote);
    out
}

fn escape_into(out: &mut String, s: &str, quote: char) {
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if printable(c) => out.push(c),
            c if (c as u32) < 0x100 => out.push_str(&format!("\\x{:02x}", c as u32)),
            c if (c as u32) < 0x10000 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push_str(&format!("\\U{:08x}", c as u32)),
        }
    }
}

/// repr(f) for a float: as JSON writes it, but inf and nan.
pub fn float_py(f: f64) -> String {
    if f.is_nan() {
        "nan".to_string()
    } else if f.is_infinite() {
        if f > 0.0 { "inf" } else { "-inf" }.to_string()
    } else {
        float_repr(f)
    }
}

/// repr() of the value json.loads would give.
pub fn repr(v: &Value) -> String {
    match v {
        Value::Null => "None".to_string(),
        Value::Bool(b) => if *b { "True" } else { "False" }.to_string(),
        Value::Number(n) => match (n.as_i64(), n.as_u64(), n.as_f64()) {
            (Some(i), _, _) => i.to_string(),
            (_, Some(u), _) => u.to_string(),
            (_, _, Some(f)) => float_py(f),
            _ => n.to_string(),
        },
        Value::String(s) => str_repr(s),
        Value::Array(a) => format!("[{}]", a.iter().map(repr).collect::<Vec<_>>().join(", ")),
        Value::Object(m) => format!(
            "{{{}}}",
            m.iter()
                .map(|(k, v)| format!("{}: {}", str_repr(k), repr(v)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}

/// bool(v) for what json.loads gives: None, False, 0, 0.0, "", [] and {}
/// are false.
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(m) => !m.is_empty(),
    }
}

/// str.isspace() for one character: Rust's whitespace plus the ASCII
/// separators U+001C..U+001F, which Python counts and Rust doesn't.
pub fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// str.strip().
pub fn strip(s: &str) -> &str {
    s.trim_matches(is_space)
}

/// " ".join(text.split()): runs of whitespace (str.isspace) as one space,
/// none at either end.
pub fn squeeze(text: &str) -> String {
    text.split(is_space)
        .filter(|w| !w.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

/// short(text, width): squeezed, and cut to width characters (code points,
/// as Python's len counts) ending in "…" when longer.
pub fn short(text: &str, width: i64) -> String {
    let text = squeeze(text);
    let len = text.chars().count() as i64;
    if len <= width {
        return text;
    }
    let keep = usize::try_from(width.saturating_sub(1)).unwrap_or(0);
    let mut out: String = text.chars().take(keep).collect();
    out.push('…');
    out
}

/// int(s) for a str: surrounding whitespace, a sign, ASCII digits with
/// single underscores between them. None where Python raises ValueError.
/// Values past i64 saturate (rex-crew compares them only with small
/// numbers). Python also takes non-ASCII digits; that is a known difference.
pub fn py_int(s: &str) -> Option<i64> {
    let s = strip(s);
    let (negative, digits) = match s.as_bytes().first() {
        Some(b'-') => (true, &s[1..]),
        Some(b'+') => (false, &s[1..]),
        _ => (false, s),
    };
    let b = digits.as_bytes();
    if b.is_empty() || b[0] == b'_' || b[b.len() - 1] == b'_' || digits.contains("__") {
        return None;
    }
    let mut n: i128 = 0;
    for c in b {
        match c {
            b'_' => continue,
            b'0'..=b'9' => n = (n * 10 + i128::from(c - b'0')).min(i128::from(i64::MAX) + 1),
            _ => return None,
        }
    }
    let n = if negative { -n } else { n };
    Some(n.clamp(i128::from(i64::MIN), i128::from(i64::MAX)) as i64)
}

/// repr() of an optional str: None when absent.
pub fn opt_repr(s: Option<&str>) -> String {
    s.map_or_else(|| "None".to_string(), str_repr)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The shared fixture's cases for text (the Python's short() also takes
    /// other values; the native side only ever gives it text).
    #[test]
    fn short_fixture() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/pure/short.json"
        );
        let fixture: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let mut seen = 0;
        for case in fixture["cases"].as_array().unwrap() {
            let Some(text) = case["args"][0].as_str() else {
                continue;
            };
            let width = case["args"][1].as_i64().unwrap();
            assert_eq!(
                short(text, width),
                case["want"].as_str().unwrap(),
                "{}",
                case["name"]
            );
            seen += 1;
        }
        assert!(seen >= 7);
    }

    #[test]
    fn argv_repr() {
        assert_eq!(os_repr(b"a\xff"), "'a\\udcff'");
        assert_eq!(os_repr(b"it's\xc3"), "\"it's\\udcc3\"");
        assert_eq!(os_repr("é\n".as_bytes()), "'é\\n'");
    }

    #[test]
    fn short_squeeze_and_int() {
        assert_eq!(squeeze(" a \t b\u{1f}c\n"), "a b c");
        assert_eq!(short("abcdef", 4), "abc…");
        assert_eq!(short("  ab  ", 2), "ab");
        assert_eq!(short("abc", 0), "…");
        assert_eq!(short("한글입니다", 3), "한글…");
        for (s, want) in [
            ("42", Some(42)),
            (" -7\n", Some(-7)),
            ("+4_2", Some(42)),
            ("4__2", None),
            ("_4", None),
            ("4_", None),
            ("", None),
            ("-", None),
            ("4.0", None),
            ("0x10", None),
            ("99999999999999999999999", Some(i64::MAX)),
            ("-99999999999999999999999", Some(i64::MIN)),
        ] {
            assert_eq!(py_int(s), want, "{:?}", s);
        }
    }

    #[test]
    fn py_repr_fixture() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/pure/py_repr.json"
        );
        let v: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        for case in v["cases"].as_array().unwrap() {
            assert_eq!(
                repr(&case["args"][0]),
                case["want"].as_str().unwrap(),
                "{}",
                case["name"]
            );
        }
    }

    #[test]
    fn floats_json_has_no_word_for() {
        assert_eq!(float_py(f64::INFINITY), "inf");
        assert_eq!(float_py(f64::NEG_INFINITY), "-inf");
        assert_eq!(float_py(f64::NAN), "nan");
        assert_eq!(opt_repr(None), "None");
    }

    #[test]
    fn truth_and_strip() {
        for v in ["null", "false", "0", "0.0", "-0.0", "\"\"", "[]", "{}"] {
            assert!(!truthy(&serde_json::from_str(v).unwrap()), "{}", v);
        }
        for v in ["true", "1", "0.5", "\" \"", "[0]", "{\"a\": 0}"] {
            assert!(truthy(&serde_json::from_str(v).unwrap()), "{}", v);
        }
        assert_eq!(strip("\u{1c}\u{85}\u{3000} x y\t\n\u{1f}"), "x y");
        assert_eq!(strip("\u{200b}x"), "\u{200b}x"); // ZWSP isn't space
    }
}
