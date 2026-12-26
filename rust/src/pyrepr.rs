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

pub fn printable(c: char) -> bool {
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

/// a == b for what json.loads gives: a number equals another of the same
/// value whatever its type (1 == 1.0), and True and False are 1 and 0.
pub fn py_eq(a: &Value, b: &Value) -> bool {
    enum Num {
        Int(i128),
        Float(f64),
    }
    fn num(v: &Value) -> Option<Num> {
        match v {
            Value::Bool(b) => Some(Num::Int(*b as i128)),
            Value::Number(n) => match (n.as_i64(), n.as_u64(), n.as_f64()) {
                (Some(i), _, _) => Some(Num::Int(i as i128)),
                (_, Some(u), _) => Some(Num::Int(u as i128)),
                (_, _, Some(f)) => Some(Num::Float(f)),
                _ => None,
            },
            _ => None,
        }
    }
    fn whole(i: i128, f: f64) -> bool {
        f.fract() == 0.0 && f.abs() < 1e38 && f as i128 == i
    }
    match (num(a), num(b)) {
        (Some(Num::Int(x)), Some(Num::Int(y))) => return x == y,
        (Some(Num::Float(x)), Some(Num::Float(y))) => return x == y,
        (Some(Num::Int(i)), Some(Num::Float(f))) | (Some(Num::Float(f)), Some(Num::Int(i))) => {
            return whole(i, f)
        }
        (Some(_), None) | (None, Some(_)) => return false,
        (None, None) => {}
    }
    match (a, b) {
        (Value::Array(x), Value::Array(y)) => {
            x.len() == y.len() && x.iter().zip(y).all(|(p, q)| py_eq(p, q))
        }
        (Value::Object(x), Value::Object(y)) => {
            x.len() == y.len() && x.iter().all(|(k, p)| y.get(k).is_some_and(|q| py_eq(p, q)))
        }
        _ => a == b,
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

/// The zero of each run of ten decimal digits (Unicode category Nd) that
/// isn't ASCII: int() and float() read these as digits. From the pinned
/// Python's unicodedata, as rust/src/unicode_tables.rs is:
/// [c for c in range(128, 0x110000) if unicodedata.category(chr(c)) == "Nd"
///  and unicodedata.digit(chr(c)) == 0].
#[rustfmt::skip]
const DIGIT_ZEROS: &[u32] = &[
    0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66, 0xde6,
    0xe50, 0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90, 0x1b50,
    0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0, 0xff10,
    0x104a0, 0x10d30, 0x11066, 0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450, 0x114d0, 0x11650,
    0x116c0, 0x11730, 0x118e0, 0x11950, 0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16a60, 0x16ac0,
    0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e950,
    0x1fbf0,
];

/// A number's text as int() and float() see it: decimal digits of any
/// script as ASCII ones, any whitespace as a space.
pub fn ascii_number(text: &str) -> String {
    text.chars()
        .map(|c| {
            let cp = c as u32;
            if cp < 128 {
                return c;
            }
            if is_space(c) {
                return ' ';
            }
            match DIGIT_ZEROS.iter().find(|&&z| (z..z + 10).contains(&cp)) {
                Some(z) => char::from(b'0' + (cp - z) as u8),
                None => c,
            }
        })
        .collect()
}

/// int(text): whitespace around, a sign, digits (of any script) with single
/// underscores between them. None where Python raises ValueError. Values past
/// i64 saturate (rex-crew compares them only with small numbers).
pub fn py_int(text: &str) -> Option<i64> {
    let s = ascii_number(text);
    let s = s.trim_matches(|c: char| is_space(c));
    let (negative, digits) = match s.as_bytes().first() {
        Some(b'-') => (true, &s[1..]),
        Some(b'+') => (false, &s[1..]),
        _ => (false, s),
    };
    let b = digits.as_bytes();
    if b.is_empty() || !b[0].is_ascii_digit() || !b[b.len() - 1].is_ascii_digit() {
        return None;
    }
    let mut value: i64 = 0;
    for (i, c) in b.iter().enumerate() {
        match c {
            b'_' if b[i - 1] != b'_' => {}
            b'0'..=b'9' => {
                let d = i64::from(c - b'0');
                value = value
                    .saturating_mul(10)
                    .saturating_add(if negative { -d } else { d });
            }
            _ => return None,
        }
    }
    Some(value)
}

/// "%g" % x: six significant digits, trailing zeros dropped, exponent
/// form (e+06, e-05) below 1e-4 and from 1e6 up. Rust's {:e} rounds an
/// exact tie to even, as Python does.
pub fn percent_g(x: f64) -> String {
    if x.is_nan() {
        return "nan".to_string();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.to_string();
    }
    let trim = |s: &str| -> String {
        if s.contains('.') {
            s.trim_end_matches('0').trim_end_matches('.').to_string()
        } else {
            s.to_string()
        }
    };
    let sci = format!("{:.5e}", x);
    let (mantissa, exp) = sci.split_once('e').unwrap_or((sci.as_str(), "0"));
    let exp: i32 = exp.parse().unwrap_or(0);
    if (-4..6).contains(&exp) {
        trim(&format!("{:.*}", (5 - exp) as usize, x))
    } else {
        format!(
            "{}e{}{:02}",
            trim(mantissa),
            if exp < 0 { '-' } else { '+' },
            exp.abs()
        )
    }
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
            ("\u{0663}\u{0665}", Some(35)),
            ("\u{2003}\u{ff14}2 ", Some(42)),
        ] {
            assert_eq!(py_int(s), want, "{:?}", s);
        }
    }

    #[test]
    fn percent_g_as_python() {
        // python3 -c 'print(["%g" % x for x in XS])'
        for (x, want) in [
            (1.5, "1.5"),
            (3.0, "3"),
            (1.2000000000000002, "1.2"),
            (0.3, "0.3"),
            (1e-5, "1e-05"),
            (0.0001, "0.0001"),
            (123456.5, "123456"),
            (999999.5, "1e+06"),
            (1234565.0, "1.23456e+06"),
            (1e16, "1e+16"),
            (1e300, "1e+300"),
            (-0.0, "-0"),
            (0.0, "0"),
            (2.5e-7, "2.5e-07"),
            (f64::INFINITY, "inf"),
        ] {
            assert_eq!(percent_g(x), want, "{:?}", x);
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
