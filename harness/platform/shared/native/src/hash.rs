// harness/platform/shared/native/src/hash.rs
// Purpose: SHA-256 and what is made with it (HMAC-SHA256, the digest of a file, of many files on several cores), without
//   Python's help and so without waiting for its lock; and quick marks of things for this process alone.
// Used by: the parts of entries/ that check, sign or name something by its content, record/redaction.rs, ui/kept.rs,
//   entries/file_watch.rs.

use std::fs;
use std::hash::{BuildHasher, Hash, RandomState};
use std::io::{self, Read};
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};

use sha2::{Digest, Sha256};

// Marks things with 128 bits of each, made with keys of this process alone: the same mark is the same thing, and nobody
// can write a thing that passes for another. Never to be kept beyond the process.
pub struct Marks([RandomState; 2]);

impl Marks {
    pub fn new() -> Self {
        Marks([RandomState::new(), RandomState::new()])
    }

    pub fn of(&self, thing: impl Hash) -> u128 {
        let [high, low] = self.0.each_ref().map(|k| u128::from(k.hash_one(&thing)));
        high << 64 | low
    }

    // Returns: 64 bits, for things of which only a few million are ever beside each other, and a mistake would harm no one.
    pub fn quick(&self, thing: impl Hash) -> u64 {
        self.0[0].hash_one(thing)
    }
}

// Returns: ``bytes`` in hexadecimal digits.
pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

// Returns: The SHA-256 of ``data``.
pub fn sha256(data: &[u8]) -> [u8; 32] {
    Sha256::digest(data).into()
}

// Returns: The HMAC-SHA256 of ``data`` with ``key``.
pub fn hmac(key: &[u8], data: &[u8]) -> [u8; 32] {
    let mut pad = [0u8; 64];
    let short = if key.len() > 64 {
        sha256(key).to_vec()
    } else {
        key.to_vec()
    };
    pad[..short.len()].copy_from_slice(&short);
    let inner = sha256(&[&pad.map(|b| b ^ 0x36), data].concat());
    sha256(&[&pad.map(|b| b ^ 0x5c)[..], &inner].concat())
}

// Returns: The SHA-256 (hex) of the rest of ``file``.
pub fn of_open(file: &mut fs::File) -> io::Result<String> {
    let mut made = Sha256::new();
    let mut held = Vec::new();
    while file.take(1 << 18).read_to_end(&mut held)? > 0 {
        made.update(&held);
        held.clear();
    }
    Ok(hex(&made.finalize()))
}

// Returns: The SHA-256 (hex) of each file of ``paths``, in their order, read on up to four cores.
pub fn of_files<P: AsRef<Path> + Sync>(paths: &[P]) -> Vec<io::Result<String>> {
    let cores = std::thread::available_parallelism().map_or(1, usize::from);
    let next = AtomicUsize::new(0);
    let work = || {
        let mut out = Vec::new();
        loop {
            let n = next.fetch_add(1, Ordering::Relaxed);
            let Some(path) = paths.get(n) else {
                return out;
            };
            out.push((
                n,
                fs::File::open(path).and_then(|mut file| of_open(&mut file)),
            ));
        }
    };
    let mut all = std::thread::scope(|scope| {
        let others = cores.min(4).min(paths.len().div_ceil(16)).saturating_sub(1);
        // (A thread the system does not give leaves its files to the others.)
        let start = |_| std::thread::Builder::new().spawn_scoped(scope, work).ok();
        let others: Vec<_> = (0..others).filter_map(start).collect();
        let mut all = work();
        for one in others {
            match one.join() {
                Ok(some) => all.extend(some),
                Err(why) => std::panic::resume_unwind(why),
            }
        }
        all
    });
    all.sort_by_key(|(n, _)| *n);
    all.into_iter().map(|(_, digest)| digest).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_message_is_signed_as_rfc_4231_has_it() {
        let made = hmac(b"Jefe", b"what do ya want for nothing?");
        let right = "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843";
        assert_eq!(hex(&made), right);
        let made = hmac(
            &[0xaa; 131],
            b"Test Using Larger Than Block-Size Key - Hash Key First",
        );
        let right = "60e431591ee0b67f0d8a26aacbf5b77f8e0bc6213728c5140546040f0ee37f54";
        assert_eq!(hex(&made), right);
    }
}
