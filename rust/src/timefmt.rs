//! The clock (with bin/rex-crew's test hook) and the one time format,
//! "%Y-%m-%dT%H:%M:%SZ" in UTC.
//!
//! REX_CREW_TEST_CLOCK=FILE is a virtual clock shared by every process of a
//! test, {"wall", "mono", "step"}: each read adds "step" and returns it, and
//! a sleep adds its seconds instead of waiting (plus a real millisecond).
//! The file is read and rewritten under FILE.lock, as the Python does, so
//! both sides of a parity run share it. Unset (or empty), these are the
//! plain calls.

use std::fs::{self, File, OpenOptions};
use std::sync::OnceLock;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value};

use crate::jsonfmt::{self, Shape};
use crate::out;

fn test_clock() -> Option<&'static str> {
    static CLOCK: OnceLock<Option<String>> = OnceLock::new();
    CLOCK
        .get_or_init(|| {
            std::env::var("REX_CREW_TEST_CLOCK")
                .ok()
                .filter(|p| !p.is_empty())
        })
        .as_deref()
}

/// A test hook's JSON file, read and rewritten under its lock. A broken
/// hook file ends the run (the Python raises RuntimeError).
pub fn test_file<T>(path: &str, update: impl FnOnce(&mut Map<String, Value>) -> T) -> T {
    let fail = |e: &dyn std::fmt::Display| -> ! {
        out::eprint(&format!("rex-crew: test clock: {}: {}\n", path, e));
        out::exit(1)
    };
    let lock: File = OpenOptions::new()
        .create(true)
        .append(true)
        .open(format!("{}.lock", path))
        .unwrap_or_else(|e| fail(&e));
    lock.lock().unwrap_or_else(|e| fail(&e));
    let text = fs::read_to_string(path).unwrap_or_else(|e| fail(&e));
    let mut data = match jsonfmt::loads(&text) {
        Ok(Value::Object(map)) => map,
        Ok(_) => fail(&"not a JSON object"),
        Err(e) => fail(&e),
    };
    let result = update(&mut data);
    // json.dump(data, f): the default separators, ensure_ascii.
    let tmp = format!("{}.tmp.{}", path, std::process::id());
    let text = jsonfmt::dumps(&Value::Object(data), Shape::CompactAscii, false);
    fs::write(&tmp, text).unwrap_or_else(|e| fail(&e));
    fs::rename(&tmp, path).unwrap_or_else(|e| fail(&e));
    drop(lock);
    result
}

fn number(data: &Map<String, Value>, key: &str) -> f64 {
    data.get(key).and_then(Value::as_f64).unwrap_or(0.0)
}

fn clock_read(path: &str, key: &str) -> f64 {
    test_file(path, |data| {
        let step = number(data, "step");
        for k in ["wall", "mono"] {
            let v = number(data, k) + step;
            data.insert(k.to_string(), Value::from(v));
        }
        number(data, key)
    })
}

/// time.time().
pub fn wall() -> f64 {
    match test_clock() {
        Some(path) => clock_read(path, "wall"),
        None => SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0),
    }
}

/// time.monotonic(): only differences mean anything.
pub fn mono() -> f64 {
    static START: OnceLock<Instant> = OnceLock::new();
    match test_clock() {
        Some(path) => clock_read(path, "mono"),
        None => START.get_or_init(Instant::now).elapsed().as_secs_f64() + 1000.0,
    }
}

/// seconds as a Duration that is safe to add to Instant::now(): none for a
/// negative or NaN count, at most 2^32 seconds (136 years) for a huge one
/// (`--budget 1e20`), where Duration::from_secs_f64 would panic.
pub fn duration(seconds: f64) -> Duration {
    let most = Duration::from_secs(u64::from(u32::MAX));
    if seconds.is_nan() || seconds <= 0.0 {
        Duration::ZERO
    } else {
        Duration::try_from_secs_f64(seconds).map_or(most, |d| d.min(most))
    }
}

/// time.sleep().
pub fn nap(seconds: f64) {
    match test_clock() {
        None => std::thread::sleep(duration(seconds)),
        Some(path) => {
            test_file(path, |data| {
                for k in ["wall", "mono"] {
                    let v = number(data, k) + seconds.max(0.0);
                    data.insert(k.to_string(), Value::from(v));
                }
            });
            std::thread::sleep(Duration::from_millis(1)); // loops don't spin a core
        }
    }
}

/// Whole seconds of a time.time() value as datetime.fromtimestamp() takes
/// them: microseconds rounded half to even, which can carry a second.
fn whole_seconds(ts: f64) -> i64 {
    let t = ts.trunc();
    let mut secs = t as i64;
    let mut us = ((ts - t) * 1e6).round_ties_even();
    if us >= 1e6 {
        secs += 1;
        us -= 1e6;
    }
    if us < 0.0 {
        secs -= 1;
    }
    secs
}

/// Days since 1970-01-01 as (year, month, day): Howard Hinnant's civil_from_days.
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719468;
    let era = z.div_euclid(146097);
    let doe = z.rem_euclid(146097);
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (yoe + era * 400 + i64::from(m <= 2), m, d)
}

fn days_from_civil(y: i64, m: u32, d: u32) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let yoe = y.rem_euclid(400);
    let mp = if m > 2 { m - 3 } else { m + 9 } as i64;
    let doy = (153 * mp + 2) / 5 + d as i64 - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// A time.time() value as "%Y-%m-%dT%H:%M:%SZ" (UTC).
pub fn iso(ts: f64) -> String {
    let secs = whole_seconds(ts);
    let (y, m, d) = civil_from_days(secs.div_euclid(86400));
    let s = secs.rem_euclid(86400);
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z",
        y,
        m,
        d,
        s / 3600,
        s / 60 % 60,
        s % 60
    )
}

/// now_iso().
pub fn now_iso() -> String {
    iso(wall())
}

/// One character class of strptime's regexes.
type Class = fn(u8) -> bool;

fn digit(c: u8) -> bool {
    c.is_ascii_digit()
}

/// A field's alternatives, in the regex's order (strptime's %m, %d, %H, %M, %S).
const MONTH: &[&[Class]] = &[
    &[|c| c == b'1', |c| (b'0'..=b'2').contains(&c)],
    &[|c| c == b'0', |c| (b'1'..=b'9').contains(&c)],
    &[|c| (b'1'..=b'9').contains(&c)],
];
const DAY: &[&[Class]] = &[
    &[|c| c == b'3', |c| c == b'0' || c == b'1'],
    &[|c| c == b'1' || c == b'2', digit],
    &[|c| c == b'0', |c| (b'1'..=b'9').contains(&c)],
    &[|c| (b'1'..=b'9').contains(&c)],
    &[|c| c == b' ', |c| (b'1'..=b'9').contains(&c)],
];
const HOUR: &[&[Class]] = &[
    &[|c| c == b'2', |c| (b'0'..=b'3').contains(&c)],
    &[|c| c == b'0' || c == b'1', digit],
    &[digit],
];
const MINUTE: &[&[Class]] = &[&[|c| (b'0'..=b'5').contains(&c), digit], &[digit]];
const SECOND: &[&[Class]] = &[
    &[|c| c == b'6', |c| c == b'0' || c == b'1'],
    &[|c| (b'0'..=b'5').contains(&c), digit],
    &[digit],
];

/// The field at `at`: the first alternative that matches and is followed by
/// `then` (a non-digit, so no other alternative could be), and its value.
fn field(b: &[u8], at: &mut usize, alts: &[&[Class]], then: Option<u8>) -> Option<u32> {
    for alt in alts {
        let end = *at + alt.len();
        if end > b.len() || !alt.iter().zip(&b[*at..end]).all(|(class, c)| class(*c)) {
            continue;
        }
        let next = b.get(end).map(u8::to_ascii_uppercase);
        if next == then {
            let value = b[*at..end]
                .iter()
                .filter(|c| c.is_ascii_digit())
                .fold(0, |n, c| n * 10 + (c - b'0') as u32);
            *at = end + usize::from(then.is_some());
            return Some(value);
        }
    }
    None
}

/// parse_iso(): seconds since the epoch, or None. As strptime reads
/// "%Y-%m-%dT%H:%M:%SZ": its regexes (case-insensitive; a day may be
/// space-padded), then a real date and time (second 60 is refused).
/// Python's \d also takes non-ASCII digits; these don't.
pub fn parse_iso(text: &str) -> Option<i64> {
    let b = text.as_bytes();
    if b.len() < 5 || !b[..4].iter().all(u8::is_ascii_digit) || b[4] != b'-' {
        return None;
    }
    let year: i64 = text[..4].parse().ok()?;
    let mut at = 5;
    let month = field(b, &mut at, MONTH, Some(b'-'))?;
    let day = field(b, &mut at, DAY, Some(b'T'))?;
    let hour = field(b, &mut at, HOUR, Some(b':'))?;
    let minute = field(b, &mut at, MINUTE, Some(b':'))?;
    let second = field(b, &mut at, SECOND, Some(b'Z'))?;
    if at != b.len() || second > 59 {
        return None;
    }
    let leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0;
    let days_in = [
        31,
        if leap { 29 } else { 28 },
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ];
    if year < 1 || day > days_in[month as usize - 1] {
        return None;
    }
    let days = days_from_civil(year, month, day);
    Some(days * 86400 + (hour * 3600 + minute * 60 + second) as i64)
}

/// Rex's timestamps, "2026-01-02T03:04:05.678901+09:00" (or Z), as seconds
/// since the epoch; None for anything else.
pub fn parse_stamp(text: &str) -> Option<f64> {
    let (at, rest) = (text.get(..19)?, text.get(19..)?);
    let local = parse_iso(&format!("{}Z", at))?;
    let zone = rest
        .strip_prefix('.')
        .map_or(rest, |r| r.trim_start_matches(|c: char| c.is_ascii_digit()));
    if zone.eq_ignore_ascii_case("z") {
        return Some(local as f64);
    }
    let sign = match zone.as_bytes().first()? {
        b'+' => 1,
        b'-' => -1,
        _ => return None,
    };
    let (h, m) = zone[1..].split_once(':')?;
    let two = |s: &str, below: i64| -> Option<i64> {
        let digits = s.len() == 2 && s.bytes().all(|b| b.is_ascii_digit());
        s.parse().ok().filter(|n| digits && *n < below)
    };
    let offset = two(h, 24)? * 3600 + two(m, 60)? * 60;
    Some((local - sign * offset) as f64)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rex_stamps() {
        for (text, want) in [
            ("2026-01-02T03:04:05Z", Some(1767323045.0)),
            ("2026-01-02T03:04:05.99Z", Some(1767323045.0)),
            ("2026-01-02T12:04:05.566214+09:00", Some(1767323045.0)),
            ("2026-01-01T21:34:05-05:30", Some(1767323045.0)),
            ("2026-01-02T03:04:05", None),
            ("2026-01-02T03:04:05+9:00", None),
            ("2026-01-02T03:04:05+0900", None),
            ("2026-01-02T03:04:05+é:00", None),
            ("2026-13-02T03:04:05Z", None),
            ("2026-01-02T03:04:0é", None),
            ("fake", None),
            ("", None),
        ] {
            assert_eq!(parse_stamp(text), want, "{:?}", text);
        }
    }

    #[test]
    fn durations_never_panic() {
        assert_eq!(duration(1.5), Duration::from_millis(1500));
        assert_eq!(duration(0.0), Duration::ZERO);
        assert_eq!(duration(-3.0), Duration::ZERO);
        assert_eq!(duration(f64::NAN), Duration::ZERO);
        let most = Duration::from_secs(u64::from(u32::MAX));
        for huge in [1e20, f64::INFINITY, 5e9] {
            assert_eq!(duration(huge), most);
            let _ = std::time::Instant::now() + duration(huge); // no overflow
        }
    }

    fn fixture(name: &str) -> Vec<Value> {
        let path = format!(
            "{}/../tests/fixtures/pure/{}.json",
            env!("CARGO_MANIFEST_DIR"),
            name
        );
        let v: Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
        v["cases"].as_array().unwrap().clone()
    }

    #[test]
    fn iso_fixture() {
        for case in fixture("now_iso") {
            let ts = case["args"][0].as_f64().unwrap();
            assert_eq!(iso(ts), case["want"].as_str().unwrap(), "{}", case["name"]);
        }
    }

    #[test]
    fn parse_iso_fixture() {
        for case in fixture("parse_iso") {
            let got = parse_iso(case["args"][0].as_str().unwrap());
            assert_eq!(got, case["want"].as_i64(), "{}", case["name"]);
        }
    }
}
