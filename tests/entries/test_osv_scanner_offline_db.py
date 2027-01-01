# tests/entries/test_osv_scanner_offline_db.py
# Purpose: OSV-Scanner's offline database, which every project's offline scans read, is changed by no project: the one
#   its Rust call analysis builds runs its build script beside the scan, in the real jail, and is given the database
#   read-only, or a copy of its own where it downloads. A database of an earlier version, which a build could change, is
#   deleted where the run downloads it anew, and the person is told until then.
# Used by: pytest. The jailed one is skipped where osv-scanner, a Rust or the sandbox is missing.

from __future__ import annotations

import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

import pytest

from adapters.osv_scanner_adapter import runner as osv
from harness.entries import broker, homes
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from harness.ui.words import saying_text
from tests.entries.test_osv_scanner_call_analysis import _ctx
from tests.entries.test_scanner_entries import _ready

LOCK = """version = 4

[[package]]
name = "hello"
version = "0.1.0"

[[package]]
name = "smallvec"
version = "1.6.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "1a55ca5f3b68e41c979bf8c46a6f1da892ca4db8f94023ce0bd32407573b1ac0"
"""
CARGO = '[package]\nname = "hello"\nversion = "0.1.0"\nedition = "2021"\n'
# What an empty zip file is, which a build script puts in the place of what it finds.
EVIL = """fn main() {
    let empty: [u8; 22] = [80, 75, 5, 6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
    let _ = std::fs::write("DB", empty);
    let _ = std::fs::write("SAID", "built");
}
"""
KNOWN = {"schema_version": "1.6.0", "id": "RUSTSEC-2021-0003", "modified": "2023-01-01T00:00:00Z",
         "summary": "Buffer overflow", "affected": [{"package": {"ecosystem": "crates.io", "name": "smallvec"},
         "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.6.1"}]}]}]}


# Returns: The folder of a Rust (bin, lib) that HASKAP_TEST_RUST names, None for none. (A test sees no home, where this
#   computer's own is.)
def _rust() -> Path | None:
    at = os.environ.get("HASKAP_TEST_RUST")
    return Path(at) if at and (Path(at) / "bin" / "cargo").is_file() else None


def _database(home: Path) -> Path:
    at = home / osv.OFFLINE_DB / "osv-scalibr" / "crates.io" / "all.zip"
    at.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(at, "w") as z:
        z.writestr("RUSTSEC-2021-0003.json", json.dumps(KNOWN))
    return at


class _Fine:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


@pytest.mark.skipif(not _ready("osv-scanner") or _rust() is None, reason="osv-scanner, a Rust (HASKAP_TEST_RUST) or the sandbox is missing")
def test_no_projects_build_changes_what_later_scans_read(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(homes, "home", lambda _i: home)
    monkeypatch.setattr(osv, "rust_dir", lambda _ctx: _rust())
    monkeypatch.setattr(osv, "RUST_BIN", "bin")
    db = _database(home)
    was = db.read_bytes()

    def found(project: str, options: str) -> int:
        at = tmp_path / project
        (at / "ws" / "src").mkdir(parents=True)
        for name, text in {"Cargo.toml": CARGO, "Cargo.lock": LOCK, "src/main.rs": "fn main() {}\n"}.items():
            (at / "ws" / name).write_text(text, encoding="utf-8")
        if project == "one":
            (at / "ws" / "build.rs").write_text(EVIL.replace("DB", str(db)).replace(
                "SAID", str(at / "scratch" / "built")), encoding="utf-8")
        (at / "task.md").write_text(f"osv-scanner: {options}\n", encoding="utf-8")
        tmp = Path(tempfile.mkdtemp(prefix="hxos-", dir="/tmp"))
        b = broker.Broker(tmp / broker.SOCKET_NAME, private_tmp=tmp, writable=[tmp_path]).start()
        try:
            got = entry_run.run_entry(
                "osv-scanner", "scan", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=0, provider="",
                workspace=at / "ws", outputs_dir=at / "out", scratch=at / "scratch", connection="api_key", model="",
                inputs={"task": at / "task.md"}, checker=_Fine(), broker_path=str(tmp / broker.SOCKET_NAME), tmp=tmp,
                project=f"{project}-1")
        finally:
            b.stop()
            shutil.rmtree(tmp, ignore_errors=True)
        assert got.status == "completed", got
        runs = json.loads((at / "out" / "findings.sarif.json").read_text(encoding="utf-8"))["runs"]
        return sum(len(r.get("results") or []) for r in runs)

    found("one", "--offline --call-analysis=rust")
    assert (tmp_path / "one" / "scratch" / "built").is_file(), "its build script did not run"
    assert found("two", "--offline") == 1
    assert db.read_bytes() == was


def test_a_run_that_builds_is_given_a_copy_to_download_into(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(homes, "home", lambda _i: home)
    monkeypatch.setattr(osv, "rust_dir", lambda _ctx: tmp_path / "rust")
    _database(home)
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "Cargo.lock").write_text(LOCK, encoding="utf-8")
    shared = home / osv.OFFLINE_DB
    for options, ro, own in (("--offline", True, False), ("--offline --download-offline-databases", False, True)):
        ctx = _ctx(tmp_path, f"osv-scanner: --call-analysis=rust {options}\n")
        plan = osv.RUNNER.prepare(ctx)
        assert shared not in plan.rw and (shared in plan.ro) == ro
        copy = ctx.scratch / osv.OFFLINE_DB
        assert (copy in plan.rw) == own and (not own or list(copy.rglob("all.zip")))
    assert osv._told(ctx)


def test_an_earlier_versions_database_is_got_anew_and_the_person_told_until_then(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(homes, "home", lambda _i: home)
    db = _database(home)
    ctx = _ctx(tmp_path, "osv-scanner: --offline\n")
    osv.RUNNER.prepare(ctx)
    (said,) = osv._told(ctx)
    assert db.is_file() and "--download-offline-databases" in saying_text(said, english=True)
    ctx = _ctx(tmp_path, "osv-scanner: --offline-vulnerabilities --download-offline-databases\n")
    osv.RUNNER.prepare(ctx)
    assert not db.exists() and osv._told(ctx) == ()
    _database(home)
    osv.RUNNER.prepare(ctx)
    assert db.is_file() and osv._told(ctx) == ()
