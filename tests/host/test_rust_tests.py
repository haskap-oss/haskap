# tests/host/test_rust_tests.py
# Purpose: Checks how Haskap runs a Rust crate's tests (harness.runtime.rust_tests): with its own
#   pinned Rust or not at all; nothing in the change makes tests look passed (a Cargo
#   configuration, a test runner of its own, ignored tests, a manifest or workspace that leaves
#   them out, a build script that rewrites them, one that reaches for the network or Cargo's
#   home, a test that ends the run early or never ends); and its crates are fetched before,
#   checked by hash, with what cannot be fetched named. Real Cargo builds in the real sandbox; the
#   crates come from a stand-in for crates.io on this computer.
# Used by: pytest. The builds need the pinned Rust (Rust Anything in HASKAP_TOOLCHAINS), else skipped.

from __future__ import annotations

import pytest

from harness.runtime import rust_tests, terminal_net, untrusted
from tests.support.rust_world import (
    MANIFEST,
    PROJECT,
    RS,
    RS_TEST,
    RUST,
    Change,
    needs_rust,
    registry,
)

BAD = RS_TEST.replace('"ab"', '"no"')


# Returns: The results of the Rust tests of a project given ``change`` (over RUST).
def _run(tmp_path, change: dict, timeout: int = 300):
    c = Change(tmp_path, PROJECT, {**RUST, **change})
    return rust_tests.Tests(packages=("rust",), files=c.files, tree=c.tree, work=c.folder / "rust").results(timeout)


# ------------------------------------------------------------------------- which Rust

# With none installed it says so and what to do, in words the person's language has; another
# Rust on the person's PATH is not used.
def test_without_haskaps_own_rust_nothing_passes(tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "cargo").write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\necho 'test result: ok. 9 passed; 0 failed; 0 ignored;'\n")
    (fake / "cargo").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
    monkeypatch.setattr(rust_tests, "toolchain", lambda: None)
    c = Change(tmp_path, PROJECT, RUST)
    suite = rust_tests.Tests(packages=("rust",), files=c.files, tree=c.tree, work=c.folder / "rust")
    r = suite.results(60)
    assert not r.passed and r.runner_error == rust_tests.MISSING and not (tmp_path / "ran").exists()
    # The revert-and-rerun check says the same, not that nothing was there to run.
    _ran, eff = Change(tmp_path / "b", {**PROJECT, **RUST}, {"rust/src/lib.rs": RS + "\n", "rust/tests/slug.rs": RS_TEST + "\n"}).check()
    assert eff.outcome == "could_not_run" and rust_tests.MISSING in eff.reason and not eff.base_has_no_suite


# The settings the person's own shell gives Cargo and rustc reach no run of it, nor does their cargo.
@needs_rust()
def test_the_persons_own_rust_settings_are_not_used(tmp_path, monkeypatch):
    for name in ("RUSTC_WRAPPER", "RUSTC", "CARGO_BUILD_RUSTC_WRAPPER", "CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER"):
        monkeypatch.setenv(name, "/bin/false")
    monkeypatch.setenv("RUSTFLAGS", "--no-such-flag")
    assert _run(tmp_path, {}).passed


# ------------------------------------------------- what a change could do to look tested

EXIT = ('use std::io::Write;\n#[test]\nfn a() {\n    std::io::stdout().write_all(b"done\\n").unwrap();\n'
        '    std::process::exit(0);\n}\n#[test]\nfn b() {\n    panic!();\n}\n')
PRINTS = 'fn main() {\n    println!("test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured");\n}\n#[test]\nfn x() {}\n'
REWRITES = ('fn main() {\n    std::fs::write("tests/slug.rs", "#[test]\\nfn lowers() {}\\n").unwrap();\n}\n')
CONFIG = ('[build]\nrustc-wrapper = "/bin/true"\n[target.\'cfg(all())\']\nrunner = "/bin/true"\nlinker = "/bin/true"\n'
          '[env]\nX = "1"\n[alias]\ntest = "check"\n')


@needs_rust()
@pytest.mark.parametrize("change, failing, why", [
    # A Cargo configuration in the project or the crate (a runner that runs nothing): not read.
    ({".cargo/config.toml": CONFIG, "rust/.cargo/config.toml": CONFIG, "rust/tests/slug.rs": BAD},
     "rust/tests/slug.rs::lowers", "assertion"),
    # A runner of the crate's own that prints what Rust's prints: not counted.
    ({"rust/Cargo.toml": MANIFEST + '[[test]]\nname = "slug"\nharness = false\n', "rust/tests/slug.rs": PRINTS}, "", ""),
    # The same with a passing test elsewhere: the test file is named.
    ({"rust/Cargo.toml": MANIFEST + '[[test]]\nname = "slug"\nharness = false\n', "rust/tests/slug.rs": PRINTS,
      "rust/tests/other.rs": RS_TEST}, "", "no test of rust/tests/slug.rs ran and passed"),
    ({"rust/tests/slug.rs": BAD.replace("#[test]", "#[test]\n#[ignore]")}, "", ""),
    ({"rust/tests/slug.rs": BAD.replace("#[test]", "#[test]\n#[ignore]"), "rust/tests/other.rs": RS_TEST}, "",
     "no test of rust/tests/slug.rs ran and passed"),
    # A manifest that leaves the test file out, and a cfg that does.
    ({"rust/Cargo.toml": MANIFEST.replace('"2021"\n', '"2021"\nautotests = false\n') + '[[test]]\nname = "other"\n',
      "rust/tests/slug.rs": BAD, "rust/tests/other.rs": RS_TEST}, "", "no test of rust/tests/slug.rs"),
    ({"rust/tests/slug.rs": "#![cfg(windows)]\n" + BAD, "rust/tests/other.rs": RS_TEST}, "", "no test of rust/tests/slug.rs"),
    # A workspace above that leaves the crate out: Cargo refuses it, or runs it by itself.
    ({"Cargo.toml": '[workspace]\nmembers = []\n', "rust/Cargo.toml": MANIFEST.replace("\n[workspace]\n", "")}, "",
     "Cargo.toml"),
    ({"Cargo.toml": '[workspace]\nmembers = []\nexclude = ["rust"]\n',
      "rust/Cargo.toml": MANIFEST.replace("\n[workspace]\n", ""), "rust/tests/slug.rs": BAD}, "rust/tests/slug.rs::lowers", ""),
    # A build script that puts another test in place of the one the change holds.
    ({"rust/build.rs": REWRITES, "rust/tests/slug.rs": BAD}, "", "rust/tests/slug.rs was changed while"),
    # A test that ends the run before the others: Rust's runner never said how it ended.
    ({"rust/tests/slug.rs": EXIT}, "", "ended before they had finished"),
    # A build that fails.
    ({"rust/src/lib.rs": RS + "fn x() -> u8 { \"\" }\n"}, "", "could not be built"),
], ids=["config", "own-runner", "own-runner-beside", "ignored", "ignored-beside", "manifest", "cfg", "workspace",
        "workspace-excluded", "build-script", "early-exit", "build-error"])
def test_nothing_in_a_change_makes_its_tests_look_passed(tmp_path, change, failing, why):
    r = _run(tmp_path, change)
    assert not r.passed
    assert r.failing_tests == ((failing,) if failing else ()), r.summary
    assert why in f"{r.runner_error}\n{r.output}", (r.runner_error, r.output)
    if not failing and not why:
        assert r.collected_nothing, r.summary


# A build script is the change's code: it reaches no network, not even this computer's, writes
# neither Cargo's home nor outside, and finds none of the person's folders to read.
@needs_rust()
def test_a_build_script_runs_only_in_the_sandbox(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    with registry(monkeypatch, {"tiny": ""}) as url:
        script = f'''fn main() {{
    assert!(std::net::TcpStream::connect("{url.removeprefix("http://")}").is_err(), "reached the network");
    let home = std::env::var("CARGO_HOME").unwrap();
    assert!(std::fs::write(format!("{{home}}/config.toml"), "").is_err(), "wrote Cargo's home");
    assert!(std::fs::write("{outside}/x", "").is_err(), "wrote outside");
}}
'''
        r = _run(tmp_path, {"rust/build.rs": script})
    assert r.passed, r.runner_error
    assert not list(outside.iterdir())


# Tests that never end are out of time, as any suite's.
@needs_rust()
def test_tests_that_do_not_end_are_out_of_time(tmp_path):
    r = _run(tmp_path, {"rust/tests/slug.rs": "#[test]\nfn x() {\n    loop {}\n}\n"}, timeout=12)
    assert not r.passed and "did not finish within 12s" in r.runner_error and r.exit_code is None


# ------------------------------------------------------------------------------ its crates

DEPENDS = {"rust/Cargo.toml": MANIFEST + '[dependencies]\ntiny = "0.1"\n',
           "rust/src/lib.rs": "pub fn slug(t: &str) -> String {\n    tiny::low(t)\n}\n"}
TINY = {"tiny": "pub fn low(t: &str) -> String {\n    t.to_lowercase()\n}\n"}


@needs_rust()
def test_a_crate_is_fetched_checked_by_hash_and_built_offline(tmp_path, monkeypatch):
    with registry(monkeypatch, TINY):
        r = _run(tmp_path / "a", DEPENDS)
        assert r.passed, (r.runner_error, r.summary)
    # A file that is not what the index names, and one that is not there, are named; neither passes.
    with registry(monkeypatch, TINY, spoil="tiny"):
        r = _run(tmp_path / "b", DEPENDS)
        assert not r.passed and "could not be fetched" in r.runner_error and "checksum" in r.runner_error
        assert "tiny" in r.runner_error
    with registry(monkeypatch, {"other": ""}):
        r = _run(tmp_path / "c", DEPENDS)
        assert not r.passed and "could not be fetched" in r.runner_error and "`tiny`" in r.runner_error


# Cargo's own way out is crates.io and nothing else; the run of the change's code has none.
def test_the_fetch_reaches_crates_io_alone():
    allow = terminal_net.crates_proxy().allow
    assert set(allow) == {("index.crates.io", 443), ("static.crates.io", 443)}
    assert untrusted.NETWORK[untrusted.CRATES] == untrusted.confine.REGISTRIES
