// harness/platform/shared/native/build.rs
// Purpose: Lets the library leave Python's own functions to the Python that loads it, on macOS, whose
//   linker otherwise refuses them. Tells it which rules for secrets it has (HASKAP_RULES), by the files they and what they
//   are made with are in, so that what was gone over by them need not be again.
// Used by: cargo, when it builds harness/platform/shared/native.

// The rules for secrets, and every part of this library that decides what they find.
const RULES: [&str; 5] = [
    "src/record/redaction.rs",
    "src/record/private_key.rs",
    "src/chars.rs",
    "src/sre.rs",
    "src/py.rs",
];

fn main() {
    // (Each of these is then noted beside the library, whose age harness/platform/native.py checks.)
    for file in ["build.rs", "Cargo.toml", "Cargo.lock"] {
        println!("cargo:rerun-if-changed={file}");
    }
    // (A hash that is the same everywhere: FNV-1a.)
    let mut rules: u64 = 0xcbf2_9ce4_8422_2325;
    for file in RULES {
        println!("cargo:rerun-if-changed={file}");
        for byte in std::fs::read(file).unwrap_or_default() {
            rules = (rules ^ u64::from(byte)).wrapping_mul(0x0100_0000_01b3);
        }
    }
    println!("cargo:rustc-env=HASKAP_RULES={rules:016x}");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        println!("cargo:rustc-cdylib-link-arg=-Wl,-undefined,dynamic_lookup");
    }
}
