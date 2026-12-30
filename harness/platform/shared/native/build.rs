// harness/platform/shared/native/build.rs
// Purpose: Lets the library leave Python's own functions to the Python that loads it, on macOS, whose
//   linker otherwise refuses them.
// Used by: cargo, when it builds harness/platform/shared/native.

fn main() {
    // (Each of these is then noted beside the library, whose age harness/platform/native.py checks.)
    for file in ["build.rs", "Cargo.toml", "Cargo.lock"] {
        println!("cargo:rerun-if-changed={file}");
    }
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        println!("cargo:rustc-cdylib-link-arg=-Wl,-undefined,dynamic_lookup");
    }
}
