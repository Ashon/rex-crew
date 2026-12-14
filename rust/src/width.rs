//! Terminal columns, as bin/rex-crew counts them (design 3, subtle area 8):
//! char_width from the generated table (unicode_tables.rs), then the rules
//! that depend on neighbours. The pure fixtures text_width.json and
//! cut_to_width.json pin both.

use crate::unicode_tables::{WIDE, ZERO};

fn within(table: &[(u32, u32)], cp: u32) -> bool {
    table
        .binary_search_by(|&(lo, hi)| {
            if hi < cp {
                std::cmp::Ordering::Less
            } else if lo > cp {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

/// Columns one character takes on its own: 0, 1 or 2.
pub fn char_width(c: char) -> usize {
    let cp = c as u32;
    if within(ZERO, cp) {
        0
    } else if within(WIDE, cp) {
        2
    } else {
        1
    }
}

/// text as (cluster, columns): each character that takes a column with the
/// zero-width ones after it, which a cut never separates from it. U+FE0F
/// after a one-column character makes it two.
pub fn width_clusters(text: &str) -> Vec<(String, usize)> {
    let mut out: Vec<(String, usize)> = Vec::new();
    for c in text.chars() {
        let w = char_width(c);
        match out.last_mut() {
            Some(last) if w == 0 => {
                last.0.push(c);
                if c == '\u{fe0f}' && last.1 == 1 {
                    last.1 = 2;
                }
            }
            _ => out.push((c.to_string(), w)),
        }
    }
    out
}

/// Terminal columns text takes.
pub fn text_width(text: &str) -> usize {
    width_clusters(text).iter().map(|(_, w)| w).sum()
}

/// text cut to at most limit columns, ending in "…" when it was cut.
pub fn cut_to_width(text: &str, limit: i64) -> String {
    if text_width(text) as i64 <= limit {
        return text.to_string();
    }
    let mut out = String::new();
    let mut used = 1; // room for the …
    for (cluster, w) in width_clusters(text) {
        if used + w as i64 > limit {
            break;
        }
        out.push_str(&cluster);
        used += w as i64;
    }
    out.push('…');
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    fn fixture(name: &str) -> Vec<Value> {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        let v: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        v["cases"].as_array().unwrap().clone()
    }

    #[test]
    fn text_width_fixture() {
        for case in fixture("text_width") {
            let got = text_width(case["args"][0].as_str().unwrap());
            assert_eq!(
                got as u64,
                case["want"].as_u64().unwrap(),
                "{}",
                case["name"]
            );
        }
    }

    #[test]
    fn cut_to_width_fixture() {
        for case in fixture("cut_to_width") {
            let got = cut_to_width(
                case["args"][0].as_str().unwrap(),
                case["args"][1].as_i64().unwrap(),
            );
            assert_eq!(got, case["want"].as_str().unwrap(), "{}", case["name"]);
        }
    }

    #[test]
    fn table_edges() {
        assert_eq!(char_width('a'), 1);
        assert_eq!(char_width('\u{ad}'), 1); // the soft hyphen
        assert_eq!(char_width('\u{301}'), 0);
        assert_eq!(char_width('\u{200d}'), 0);
        assert_eq!(char_width('\u{1160}'), 0);
        assert_eq!(char_width('가'), 2);
        assert_eq!(char_width('🙂'), 2);
        assert_eq!(char_width('\u{10ffff}'), 1);
    }
}
