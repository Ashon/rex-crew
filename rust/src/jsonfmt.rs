//! JSON written byte for byte as bin/rex-crew's json.dumps writes it
//! (docs/design/rust-port.md 4.5). Four shapes:
//!
//! | Shape        | Python                                    | Where                         |
//! |--------------|-------------------------------------------|-------------------------------|
//! | Pretty       | indent=2, ensure_ascii=False              | JSON files, `--json` prints   |
//! | Compact      | (", ", ": "), ensure_ascii=False          | jsonl lines, outbox files     |
//! | CompactAscii | (", ", ": "), ensure_ascii (the default)  | rex payloads, sha1 inputs     |
//! | TightAscii   | (",", ":"), ensure_ascii                  | Claude --settings, OpenCode   |
//!
//! Floats print as Python's repr does (shortest round trip; an exponent, as
//! "1e+16" or "1e-05", below 1e-4 or from 1e16 on; "1.0" for whole numbers).
//! The pure fixture tests/fixtures/pure/json_dumps.json pins all of it.

use serde_json::{Map, Value};

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Shape {
    Pretty,
    Compact,
    CompactAscii,
    TightAscii,
}

impl Shape {
    pub fn from_name(name: &str) -> Option<Shape> {
        match name {
            "pretty" => Some(Shape::Pretty),
            "compact" => Some(Shape::Compact),
            "compact-ascii" => Some(Shape::CompactAscii),
            "tight-ascii" => Some(Shape::TightAscii),
            _ => None,
        }
    }

    fn ascii(self) -> bool {
        matches!(self, Shape::CompactAscii | Shape::TightAscii)
    }

    fn item_sep(self) -> &'static str {
        match self {
            Shape::Pretty => ",",
            Shape::Compact | Shape::CompactAscii => ", ",
            Shape::TightAscii => ",",
        }
    }

    fn key_sep(self) -> &'static str {
        match self {
            Shape::TightAscii => ":",
            _ => ": ",
        }
    }
}

/// json_loads(text) (bin/rex-crew): JSON as both sides read it. serde_json
/// already refuses what the Python's json_loads() refuses on top of
/// json.loads: NaN and Infinity, a float beyond f64, a lone surrogate, and
/// nesting deeper than 127. Two differences are handled here: an integer
/// beyond 64 bits (serde reads it as a float) is refused, and the integer
/// literal -0 is the int 0 (serde reads -0.0). Err is the reason, for
/// "PATH is not valid JSON: REASON".
pub fn loads(text: &str) -> Result<Value, String> {
    let fixed = integer_literals(text)?;
    serde_json::from_str(fixed.as_deref().unwrap_or(text)).map_err(|e| e.to_string())
}

/// The text's integer literals (outside strings) checked: one beyond 64 bits
/// is Err; a -0 is rewritten as " 0" (the same length, so serde's error
/// positions stay), giving Some(new text). A malformed number is left to
/// serde's own error.
fn integer_literals(text: &str) -> Result<Option<String>, String> {
    let b = text.as_bytes();
    let mut zeros = Vec::new();
    let (mut i, mut in_string) = (0, false);
    while i < b.len() {
        let c = b[i];
        if in_string {
            match c {
                b'\\' => i += 1,
                b'"' => in_string = false,
                _ => {}
            }
            i += 1;
        } else if c == b'"' {
            in_string = true;
            i += 1;
        } else if c == b'-' || c.is_ascii_digit() {
            let start = i;
            while i < b.len() && matches!(b[i], b'0'..=b'9' | b'.' | b'e' | b'E' | b'+' | b'-') {
                i += 1;
            }
            let token = &text[start..i];
            let digits = token.strip_prefix('-').unwrap_or(token);
            let integer = !digits.is_empty()
                && digits.bytes().all(|d| d.is_ascii_digit())
                && (digits == "0" || !digits.starts_with('0'));
            if integer {
                if token == "-0" {
                    zeros.push(start);
                } else if token.parse::<i64>().is_err() && token.parse::<u64>().is_err() {
                    // Cut as the Python's json_int() cuts it (the token is ASCII).
                    let shown = match token.len() > 30 {
                        true => format!("{}…", &token[..30]),
                        false => token.to_string(),
                    };
                    return Err(format!("number out of range: {}", shown));
                }
            }
        } else {
            i += 1;
        }
    }
    if zeros.is_empty() {
        return Ok(None);
    }
    let mut fixed = text.as_bytes().to_vec();
    for at in zeros {
        fixed[at] = b' ';
    }
    Ok(String::from_utf8(fixed).ok())
}

/// json.dumps(value, ...) in this shape; sort_keys as Python's.
pub fn dumps(value: &Value, shape: Shape, sort_keys: bool) -> String {
    let mut out = String::new();
    write_value(&mut out, value, shape, sort_keys, 0);
    out
}

/// The pretty shape plus the newline write_json() adds: a JSON file's bytes.
pub fn file_text(value: &Value) -> String {
    let mut text = dumps(value, Shape::Pretty, false);
    text.push('\n');
    text
}

fn newline(out: &mut String, shape: Shape, depth: usize) {
    if shape == Shape::Pretty {
        out.push('\n');
        for _ in 0..depth {
            out.push_str("  ");
        }
    }
}

fn write_value(out: &mut String, value: &Value, shape: Shape, sort_keys: bool, depth: usize) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                out.push_str(&i.to_string());
            } else if let Some(u) = n.as_u64() {
                out.push_str(&u.to_string());
            } else {
                out.push_str(&float_repr(n.as_f64().unwrap_or(f64::NAN)));
            }
        }
        Value::String(s) => write_str(out, s, shape.ascii()),
        Value::Array(items) => {
            if items.is_empty() {
                out.push_str("[]");
                return;
            }
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(shape.item_sep());
                }
                newline(out, shape, depth + 1);
                write_value(out, item, shape, sort_keys, depth + 1);
            }
            newline(out, shape, depth);
            out.push(']');
        }
        Value::Object(map) => {
            if map.is_empty() {
                out.push_str("{}");
                return;
            }
            out.push('{');
            for (i, (key, item)) in entries(map, sort_keys).into_iter().enumerate() {
                if i > 0 {
                    out.push_str(shape.item_sep());
                }
                newline(out, shape, depth + 1);
                write_str(out, key, shape.ascii());
                out.push_str(shape.key_sep());
                write_value(out, item, shape, sort_keys, depth + 1);
            }
            newline(out, shape, depth);
            out.push('}');
        }
    }
}

/// A map's entries in insertion order, or sorted by key (code point order,
/// which is UTF-8 byte order: Python's str order).
fn entries(map: &Map<String, Value>, sort_keys: bool) -> Vec<(&String, &Value)> {
    let mut found: Vec<(&String, &Value)> = map.iter().collect();
    if sort_keys {
        found.sort_by(|a, b| a.0.cmp(b.0));
    }
    found
}

/// A JSON string as Python writes it: ensure_ascii escapes everything
/// outside space..'~' (DEL and non-ASCII included, astral characters as a
/// surrogate pair); without it, only '"', '\\' and control characters.
pub fn write_str(out: &mut String, s: &str, ascii: bool) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c if ascii && !(' '..='~').contains(&c) => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    out.push_str(&format!("\\u{:04x}", unit));
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// Python's repr() of a float (also what json.dumps writes, with NaN,
/// Infinity and -Infinity for the values JSON has no word for).
pub fn float_repr(f: f64) -> String {
    if f.is_nan() {
        return "NaN".to_string();
    }
    if f.is_infinite() {
        return if f > 0.0 { "Infinity" } else { "-Infinity" }.to_string();
    }
    // Rust's {:e} is the shortest round-trip form: "-1.25e-7", "0e0".
    let sci = format!("{:e}", f);
    let (mantissa, exp) = sci.split_once('e').expect("{:e} has an exponent");
    let exp: i32 = exp.parse().expect("{:e} exponent");
    let (sign, mantissa) = match mantissa.strip_prefix('-') {
        Some(m) => ("-", m),
        None => ("", mantissa),
    };
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    // Python: the value is 0.DIGITS x 10^decpt; it uses an exponent when
    // decpt is below -3 or above 16.
    let decpt = exp + 1;
    let body = if f == 0.0 {
        "0.0".to_string()
    } else if !(-3..=16).contains(&decpt) {
        let mut m = digits[..1].to_string();
        if digits.len() > 1 {
            m.push('.');
            m.push_str(&digits[1..]);
        }
        format!("{}e{}{:02}", m, if exp < 0 { '-' } else { '+' }, exp.abs())
    } else if decpt <= 0 {
        format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
    } else if digits.len() as i32 <= decpt {
        format!(
            "{}{}.0",
            digits,
            "0".repeat((decpt - digits.len() as i32) as usize)
        )
    } else {
        format!(
            "{}.{}",
            &digits[..decpt as usize],
            &digits[decpt as usize..]
        )
    };
    format!("{}{}", sign, body)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats() {
        for (f, want) in [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (1.0, "1.0"),
            (12.5, "12.5"),
            (0.1, "0.1"),
            (1e16, "1e+16"),
            (1e15, "1000000000000000.0"),
            (1.5e16, "1.5e+16"),
            (1e-5, "1e-05"),
            (1e-4, "0.0001"),
            (1.25e-7, "1.25e-07"),
            (1767323045.0, "1767323045.0"),
            (1767323045.25, "1767323045.25"),
            (1.0 / 3.0, "0.3333333333333333"),
            (1e300, "1e+300"),
            (-2.5e-300, "-2.5e-300"),
            (123456789012345680.0, "1.2345678901234568e+17"),
            (f64::INFINITY, "Infinity"),
        ] {
            assert_eq!(float_repr(f), want, "{:?}", f);
        }
    }

    /// The shared fixture: what Python's json.dumps writes for each shape.
    #[test]
    fn fixture() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/pure/json_dumps.json"
        );
        let fixture: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let cases = fixture["cases"].as_array().unwrap();
        assert!(cases.len() > 20);
        for case in cases {
            let args = case["args"].as_array().unwrap();
            let shape = Shape::from_name(args[1].as_str().unwrap()).unwrap();
            let got = dumps(&args[0], shape, args[2].as_bool().unwrap());
            assert_eq!(got, case["want"].as_str().unwrap(), "{}", case["name"]);
        }
    }

    /// What json_loads() refuses or reads as an int, as the Python's does
    /// (tests/cli/test_strict_json.py pins the same on both sides).
    #[test]
    fn strict_reading() {
        let ok = |t: &str| loads(t).unwrap_or_else(|e| panic!("{}: {}", t, e));
        let refused = |t: &str| assert!(loads(t).is_err(), "{}", t);
        assert_eq!(dumps(&ok("-0"), Shape::Compact, false), "0");
        assert_eq!(
            dumps(&ok("[-0, -0.0, \"-0\"]"), Shape::Compact, false),
            "[0, -0.0, \"-0\"]"
        );
        assert_eq!(
            dumps(&ok("{\"a\":-0}"), Shape::Compact, false),
            "{\"a\": 0}"
        );
        assert_eq!(ok("18446744073709551615").as_u64(), Some(u64::MAX));
        assert_eq!(ok("-9223372036854775808").as_i64(), Some(i64::MIN));
        assert_eq!(ok("1e-400").as_f64(), Some(0.0));
        assert_eq!(ok("\"\\ud83d\\ude00\"").as_str(), Some("😀"));
        assert_eq!(
            ok("\"a\\\"-0 18446744073709551616\"").as_str(),
            Some("a\"-0 18446744073709551616")
        );
        for t in [
            "18446744073709551616",
            "-9223372036854775809",
            "[1, 99999999999999999999999]",
            "NaN",
            "[Infinity]",
            "-Infinity",
            "1e400",
            "-1e400",
            "\"\\ud800\"",
            "\"\\udc00\"",
            "{\"\\udc00\": 1}",
        ] {
            refused(t);
        }
        let nested = |n: usize| format!("{}{}", "[".repeat(n), "]".repeat(n));
        ok(&nested(127));
        refused(&nested(128));
        refused(&nested(5000));
        let objects = |n: usize| format!("{}1{}", "{\"a\":".repeat(n), "}".repeat(n));
        ok(&objects(127));
        assert_eq!(
            loads(&"9".repeat(5000)),
            Err(format!("number out of range: {}…", "9".repeat(30)))
        );
        refused(&objects(128));
    }
}
