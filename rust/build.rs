//! Reads the release, VERSION, from the stub, bin/rex-crew, so it is written
//! once (docs/design/rust-port.md 6.1).

use std::fs;

fn quoted_after<'a>(text: &'a str, prefix: &str) -> Option<&'a str> {
    text.lines()
        .find_map(|line| line.strip_prefix(prefix))
        .and_then(|rest| rest.strip_suffix('"'))
}

fn main() {
    let stub = concat!(env!("CARGO_MANIFEST_DIR"), "/../bin/rex-crew");
    println!("cargo:rerun-if-changed={}", stub);
    let text = fs::read_to_string(stub).expect("bin/rex-crew is readable");
    let version = quoted_after(&text, "VERSION = \"").expect("VERSION = \"...\" in bin/rex-crew");
    println!("cargo:rustc-env=REX_CREW_VERSION={}", version);
}
