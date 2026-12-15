//! Message ids: token(nbytes), the Python's secrets.token_hex(nbytes).
//!
//! REX_CREW_TEST_SEED=FILE makes them repeatable for a test, as the Python
//! does: {"seed", "count"}, each id sha256("SEED:N")'s first hex digits, N
//! counted in the file under its lock, so both sides of a parity run take
//! their ids from one sequence.

use std::fmt::Write as _;
use std::io::Read as _;
use std::sync::OnceLock;

use serde_json::{json, Value};

use crate::timefmt::test_file;

fn seed_file() -> Option<&'static str> {
    static SEED: OnceLock<Option<String>> = OnceLock::new();
    SEED.get_or_init(|| {
        std::env::var("REX_CREW_TEST_SEED")
            .ok()
            .filter(|p| !p.is_empty())
    })
    .as_deref()
}

fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        let _ = write!(out, "{:02x}", b);
    }
    out
}

/// nbytes from the system's random source.
fn random(nbytes: usize) -> Vec<u8> {
    let mut buf = vec![0u8; nbytes];
    let read = std::fs::File::open("/dev/urandom").and_then(|mut f| f.read_exact(&mut buf));
    if read.is_err() {
        // No /dev (a sandbox): the C library's generator, which can't fail.
        unsafe { libc::arc4random_buf(buf.as_mut_ptr().cast(), buf.len()) };
    }
    buf
}

/// token(nbytes): 2 * nbytes hex digits.
pub fn token(nbytes: usize) -> String {
    let Some(path) = seed_file() else {
        return hex(&random(nbytes));
    };
    let text = test_file(path, |data| {
        // int(data.get("count", 0)) + 1
        let count = data.get("count").and_then(Value::as_i64).unwrap_or(0) + 1;
        data.insert("count".into(), json!(count));
        let seed = data.get("seed").and_then(Value::as_str).unwrap_or("");
        format!("{}:{}", seed, count)
    });
    let mut id = hex(&sha256(text.as_bytes()));
    id.truncate(2 * nbytes);
    id
}

const K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

/// SHA-256, for the test seam only (ids in real use are random).
fn sha256(data: &[u8]) -> [u8; 32] {
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&((data.len() as u64).wrapping_mul(8)).to_be_bytes());
    // The padding made msg a whole number of 64-byte blocks: nothing is left over.
    for block in msg.as_chunks::<64>().0 {
        let mut w = [0u32; 64];
        for (i, word) in block.as_chunks::<4>().0.iter().enumerate() {
            w[i] = u32::from_be_bytes(*word);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let mut v = h;
        for i in 0..64 {
            let s1 = v[4].rotate_right(6) ^ v[4].rotate_right(11) ^ v[4].rotate_right(25);
            let ch = (v[4] & v[5]) ^ (!v[4] & v[6]);
            let t1 = v[7]
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = v[0].rotate_right(2) ^ v[0].rotate_right(13) ^ v[0].rotate_right(22);
            let maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
            let t2 = s0.wrapping_add(maj);
            v = [
                t1.wrapping_add(t2),
                v[0],
                v[1],
                v[2],
                v[3].wrapping_add(t1),
                v[4],
                v[5],
                v[6],
            ];
        }
        for (a, b) in h.iter_mut().zip(v) {
            *a = a.wrapping_add(b);
        }
    }
    let mut out = [0u8; 32];
    for (i, word) in h.iter().enumerate() {
        out[i * 4..i * 4 + 4].copy_from_slice(&word.to_be_bytes());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_as_hashlib() {
        for (text, want) in [
            (
                "",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            ),
            (
                "abc",
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            ),
            // What a test's first id comes from (tests/cli/harness.py seeded_id).
            (
                "test:1",
                "7030916e7f09b40dd85ccf1fe0d9dc85320ebb85bb2f271aa7523a39ba81f4bd",
            ),
        ] {
            assert_eq!(hex(&sha256(text.as_bytes())), want, "{:?}", text);
        }
        // Two blocks, and the length that just doesn't fit one.
        let long = "a".repeat(119);
        assert_eq!(
            hex(&sha256(long.as_bytes())),
            "31eba51c313a5c08226adf18d4a359cfdfd8d2e816b13f4af952f7ea6584dcfb"
        );
        let edge = "a".repeat(55);
        assert_eq!(
            hex(&sha256(edge.as_bytes())),
            "9f4390f8d30c2dd92ec9f095b65e2b9ae9b0a925a5258e241c9f1e910f734318"
        );
    }

    #[test]
    fn random_ids() {
        let a = token(4);
        let b = token(16);
        assert_eq!((a.len(), b.len()), (8, 32));
        assert!(a
            .chars()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
        assert_ne!(token(16), b);
    }
}
