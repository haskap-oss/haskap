# tests/entries/test_osv_scanner_call_analysis.py
# Purpose: OSV-Scanner's call analysis, as upstream runs it: Go's on by default with the
#   pinned Go of its installation first on its PATH (govulncheck over each go.mod, its modules
#   from proxy.golang.org and sum.golang.org through the entry's allow-list), Rust's and
#   Java's when an "osv-scanner:" line asks; Rust's builds a copy of the working copy in the
#   run's scratch with the pinned Rust (fetched the first time a run asks), its outputs naming
#   the working copy, never as a check. Offline: the pins, the hosts, how its options decide
#   each language (as upstream's parser does), the launch plan and the shim's rewrite. Jailed
#   and live (HASKAP_LIVE_PROVIDER_TESTS=1: the real osv.dev, Go's proxy and crates.io): a Go
#   module whose called vulnerability is marked called and the rest not, as a person's run
#   and as a check; a Rust project built in its copy, the working copy unchanged.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from adapters._shared import said, scanner
from adapters._shared.jail_path import jail_path
from harness.entries import broker, install, registry
from harness.entries.contract import RunContext
from tests.entries.test_scanner_entries import _osv_hosts, _ready, _tree, scan

HERE = Path(__file__).resolve().parents[2]


def _entry():
    return registry.entries()["osv-scanner"]


def _osv():
    from adapters.osv_scanner_adapter import runner as osv

    return osv


# ------------------------------------------------------------------ pins and hosts

def test_go_is_pinned_in_its_installation_and_rust_fetched_when_asked():
    m = _entry().manifest
    for plat, arch in (("linux-x64", "amd64"), ("linux-arm64", "arm64")):
        (go,) = m.install.extra[plat]
        assert go.url == f"https://go.dev/dl/go1.27.4.linux-{arch}.tar.gz"
        assert go.to == "go" and go.strip == 1 and len(go.sha256) == 64 and go.size > 6e7
    assert set(m.install.extra) == {"linux-x64", "linux-arm64"}
    for plat, triple in (("linux-x64", "x86_64"), ("linux-arm64", "aarch64")):
        files = m.install.optional_data[f"rust-{plat}"].files
        assert [f.url.rsplit("/", 1)[-1] for f in files] == [
            f"{c}-1.100.0-{triple}-unknown-linux-gnu.tar.xz" for c in ("rustc", "cargo",
                                                                     "rust-std")]
        assert all(f.url.startswith("https://static.rust-lang.org/dist/2026-11-12/")
                   and f.to == "rust" and f.strip == 2 and len(f.only) == 1 for f in files)
    assert _osv().RUST == {"linux-x64": "rust-linux-x64", "linux-arm64": "rust-linux-arm64"}


def test_its_call_analysis_hosts_are_gos_and_crates_ios_and_maven_centrals():
    hosts = _entry().manifest.network.hosts
    assert hosts[:3] == ("api.osv.dev", "api.deps.dev", "repo.maven.apache.org")
    assert set(hosts[3:]) == {"proxy.golang.org", "sum.golang.org", "index.crates.io",
                              "static.crates.io", "repo1.maven.org",
                              "osv-vulnerabilities.storage.googleapis.com",
                              "registry.npmjs.org", "pypi.org", "files.pythonhosted.org"}
    m = _entry().manifest
    assert m.controls["risky_commands"] == "no-commands" and m.sandbox.workspace == "ro"
    # Its offline database is kept in the entry's home across runs.
    assert m.sandbox.home is True
    assert any("never as a check" in r for r in m.risk.reasons)


def test_offline_mode_keeps_the_database_in_the_entrys_home(tmp_path, monkeypatch):
    from harness.entries import homes

    osv = _osv()
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    for task in ("osv-scanner: --offline-vulnerabilities --download-offline-databases\n",
                 "osv-scanner: --offline\n"):
        ctx = _ctx(tmp_path, task)
        plan = osv.RUNNER.prepare(ctx)
        db = tmp_path / "home" / osv.OFFLINE_DB
        assert db.is_dir()
        argv = list(said.command(plan.argv))
        assert argv[argv.index("--local-db-path") + 1] == str(db)
        # The database folder is writable (its download writes there) and the scan still
        # writes its SARIF findings.
        assert db in plan.rw
        assert argv[argv.index("--output-file") + 1] == str(ctx.outputs_dir / scanner.FINDINGS)
    # No offline option: no --local-db-path, nothing added to the home.
    plan = osv.RUNNER.prepare(_ctx(tmp_path))
    assert "--local-db-path" not in plan.argv
    # The database's location is Haskap's to set: a task may not point --local-db-path itself.
    with pytest.raises(ValueError, match="Haskap sets"):
        osv.RUNNER.prepare(_ctx(tmp_path, "osv-scanner: --local-db-path /tmp/x\n"))


# The same states upstream's CreateCallAnalysisStates gives (callanalysis_parser.go and its
# test cases).
@pytest.mark.parametrize("options,expected", [
    ([], {"go": True, "rust": False, "jar": False}),
    (["--call-analysis=rust"], {"go": True, "rust": True, "jar": False}),
    (["--call-analysis", "all"], {"go": True, "rust": True, "jar": True}),
    (["--no-call-analysis=go"], {"go": False, "rust": False, "jar": False}),
    (["--no-call-analysis", "all"], {"go": False, "rust": False, "jar": False}),
    (["--call-analysis=all", "--no-call-analysis=go"], {"go": False, "rust": True, "jar": True}),
    (["--call-analysis=rust,jar"], {"go": True, "rust": True, "jar": True}),
    (["--call-analysis=rust", "--no-call-analysis=all"],
     {"go": False, "rust": False, "jar": False}),
])
def test_its_options_decide_each_language_as_upstream_does(options, expected):
    assert _osv().call_analysis(options) == expected


# ------------------------------------------------------------------ the launch plan

def _ctx(tmp_path: Path, task: str = "", as_check: bool = False, library: bool = False):
    e = _entry()
    inst = tmp_path / "install"
    prog = install.program(e, inst)
    prog.parent.mkdir(parents=True, exist_ok=True)
    prog.write_text("#!/bin/sh\n", encoding="utf-8")
    (inst / "go" / "bin").mkdir(parents=True, exist_ok=True)
    (inst / "go" / "bin" / "go").write_text("#!/bin/sh\n", encoding="utf-8")
    inputs = {}
    if task:
        (tmp_path / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = tmp_path / "task.md"
    if library:
        inputs["library"] = tmp_path / "lib"
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                      workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                      inputs=inputs, connection="api_key", model="",
                      proxy_port=broker.PROXY_PORT, proxy_token="", as_check=as_check)


def test_its_scan_runs_upstreams_call_analysis_with_the_pinned_go_first_on_its_path(tmp_path):
    ctx = _ctx(tmp_path)
    plan = _osv().RUNNER.prepare(ctx)
    assert "--no-call-analysis" not in plan.argv and "--call-analysis" not in plan.argv
    # The system's programs after it, as every scanner's PATH ends (on Windows its System32).
    assert plan.env["PATH"] == jail_path(ctx.install_dir / "go" / "bin", git=True)
    assert plan.argv[-1] == "." and plan.chdir == ctx.workspace
    # Nothing else of the person's, and no grant.
    assert set(plan.env) <= {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                             "NO_COLOR", "PATH"}
    # As a check too (it runs none of the project's code); and Java's, which only reads jars.
    for task in ("", "osv-scanner: --call-analysis=jar\n"):
        plan = _osv().RUNNER.prepare(_ctx(tmp_path, task, as_check=True))
        assert str(ctx.install_dir / "go" / "bin") in plan.env["PATH"]


def test_its_rust_call_analysis_builds_a_copy_of_the_working_copy(tmp_path, monkeypatch):
    osv = _osv()
    rust = tmp_path / "rust-set"
    (rust / "rust" / "bin").mkdir(parents=True)
    asked = []
    monkeypatch.setattr(osv, "rust_dir", lambda ctx: asked.append(1) or rust)
    ctx = _ctx(tmp_path, "osv-scanner: --call-analysis=rust\nformats: json\n")
    ws = ctx.workspace
    (ws / "Cargo.toml").write_text("[package]\nname='a'\n", encoding="utf-8")
    (ws / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    (ws / "target" / "release").mkdir(parents=True)
    (ws / "target" / "release" / "big").write_bytes(b"x")
    (ws / "link").symlink_to("src")
    plan = osv.RUNNER.prepare(ctx)
    copy = ctx.scratch / osv.BUILDS / "workspace"
    assert asked == [1]
    assert sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*")) == [
        "Cargo.lock", "Cargo.toml", "link", "src", "src/main.rs"]
    assert (copy / "link").is_symlink()
    argv = list(said.command(plan.argv))
    assert argv[:3] == [osv.PYTHON, "-I", str(osv.SHIM)]
    assert argv[argv.index("--rewrite") + 1] == f"{copy}={ws.resolve()}"
    command = argv[argv.index("--") + 1:]
    assert command[-1] == str(copy) and plan.chdir == copy
    assert "--call-analysis=rust" in command
    assert plan.env["PATH"].split(os.pathsep)[:2] == [str(rust / "rust" / "bin"),
                                                str(ctx.install_dir / "go" / "bin")]
    assert rust in plan.ro and copy.is_relative_to(ctx.scratch)
    # The working copy itself is untouched and still bound read-only.
    assert (ws / "target" / "release" / "big").exists() and ws in plan.ro


def test_its_rust_call_analysis_copies_only_what_holds_a_cargo_lock(tmp_path, monkeypatch):
    osv = _osv()
    monkeypatch.setattr(osv, "rust_dir", lambda ctx: pytest.fail("Rust fetched for nothing"))
    ctx = _ctx(tmp_path, "osv-scanner: --call-analysis all\n")
    (ctx.workspace / "go.mod").write_text("module x\n", encoding="utf-8")
    plan = osv.RUNNER.prepare(ctx)
    assert plan.argv[-1] == "." and "--rewrite" not in plan.argv
    assert not (ctx.scratch / osv.BUILDS).exists()
    # The Library's Cargo.lock: its own copy, the working copy scanned where it is.
    rust = tmp_path / "rust-set"
    monkeypatch.setattr(osv, "rust_dir", lambda ctx: rust)
    (tmp_path / "lib" / "crate").mkdir(parents=True)
    (tmp_path / "lib" / "crate" / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    ctx = _ctx(tmp_path, "osv-scanner: --call-analysis=rust\n", library=True)
    plan = osv.RUNNER.prepare(ctx)
    copy = ctx.scratch / osv.BUILDS / "library"
    argv = list(said.command(plan.argv))
    assert argv[-2:] == [".", str(copy)] and plan.chdir == ctx.workspace
    assert f"{copy}={(tmp_path / 'lib').resolve()}" in argv
    assert (copy / "crate" / "Cargo.lock").is_file()


def test_its_rust_call_analysis_is_never_run_as_a_check(tmp_path, monkeypatch):
    osv = _osv()
    monkeypatch.setattr(osv, "rust_dir", lambda ctx: pytest.fail("Rust fetched for a check"))
    for line in ("--call-analysis=rust", "--call-analysis all", "--call-analysis=go,rust"):
        ctx = _ctx(tmp_path, f"osv-scanner: {line}\n", as_check=True)
        (ctx.workspace / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
        with pytest.raises(ValueError, match="not run as a check"):
            osv.RUNNER.prepare(ctx)


def test_rust_is_refused_plainly_where_haskap_carries_none(tmp_path, monkeypatch):
    osv = _osv()
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    ctx = _ctx(tmp_path, "osv-scanner: --call-analysis=rust\n")
    (ctx.workspace / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    with pytest.raises(ValueError, match="carries for Linux"):
        osv.RUNNER.prepare(ctx)


# The shim writes a copy's paths back as the folder it stands for, in every file it wrote.
def test_the_shim_writes_the_copys_paths_back_as_the_working_copys(tmp_path):
    osv = _osv()
    copy, real = tmp_path / "scratch" / "call-analysis" / "workspace", tmp_path / "ws"
    writer = tmp_path / "writer.py"
    writer.write_text("import sys\nopen(sys.argv[2], 'w').write("
                      "'{\"uri\": \"file://' + sys.argv[1] + '/Cargo.lock\"} ' + sys.argv[3])\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    got = subprocess.run(
        [sys.executable, "-I", str(osv.SHIM), "--ran", "0,1", "--rewrite", f"{copy}={real}",
         "--each", f"sarif={out / 'f.sarif'}", "--each", f"json={out / 'r.json'}", "--",
         sys.executable, str(writer), str(copy), "{out}", "{format}"], check=False)
    assert got.returncode == 0
    for name, fmt in (("f.sarif", "sarif"), ("r.json", "json")):
        assert (out / name).read_text(encoding="utf-8") == f'{{"uri": "file://{real}/Cargo.lock"}} {fmt}'


# ------------------------------------------------------------------ jailed, live

LIVE = pytest.mark.skipif(os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                          reason="reaches osv.dev, Go's proxy and crates.io "
                                 "(HASKAP_LIVE_PROVIDER_TESTS=1)")
READY = pytest.mark.skipif(not _ready("osv-scanner"),
                           reason="OSV-Scanner is not installed here, or no sandbox")

# A Go module calling golang.org/x/text v0.3.7's language.ParseAcceptLanguage (GO-2022-1059)
# and requiring golang.org/x/net at a version with known vulnerabilities, none of whose code
# it imports.
GO_MOD = """module example.com/hello

go 1.22

require golang.org/x/text v0.3.7

require golang.org/x/net v0.0.0-20220722155237-a158d28d115b // indirect
"""
GO_SUM = """golang.org/x/net v0.0.0-20220722155237-a158d28d115b h1:PxfKdU9lEEDYjdIzOtC4qFWgkU2rGHdKlKowJSMN9h0=
golang.org/x/net v0.0.0-20220722155237-a158d28d115b/go.mod h1:XRhObCWvk6IyKnWLug+ECip1KBveYUHfp+8e9klMJ9c=
golang.org/x/text v0.3.7 h1:olpwvP2KacW1ZWvsR7uQhoyTYvKAupfQrRGBFM352Gk=
golang.org/x/text v0.3.7/go.mod h1:u+2+/6zg+i71rQMx5EYifcz6MCKuco9NR6JIITiCfzQ=
"""
GO_MAIN = """package main

import (
	"fmt"

	"golang.org/x/text/language"
)

func main() {
	t, _, err := language.ParseAcceptLanguage("en-US,fr;q=0.8")
	fmt.Println(t, err)
}
"""
CARGO_TOML = """[package]
name = "hello"
version = "0.1.0"
edition = "2021"

[dependencies]
smallvec = "=1.6.0"
"""
RUST_MAIN = """use smallvec::SmallVec;

fn main() {
    let mut v: SmallVec<[u8; 4]> = SmallVec::new();
    v.insert_many(0, [1u8, 2, 3].iter().cloned());
    println!("{:?}", v);
}
"""
CARGO_LOCK = """# This file is automatically @generated by Cargo.
# It is not intended for manual editing.
version = 4

[[package]]
name = "hello"
version = "0.1.0"
dependencies = [
 "smallvec",
]

[[package]]
name = "smallvec"
version = "1.6.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "1a55ca5f3b68e41c979bf8c46a6f1da892ca4db8f94023ce0bd32407573b1ac0"
"""


# Returns: {vulnerability id: its called mark or None} from OSV-Scanner's JSON report.
def _called(report: Path) -> dict[str, bool | None]:
    data = json.loads(report.read_text(encoding="utf-8"))
    out = {}
    for r in data["results"]:
        for p in r["packages"]:
            for g in p["groups"]:
                analysis = g.get("experimental_analysis") or {}
                for i in g["ids"]:
                    out[i] = analysis[i]["called"] if i in analysis else None
    return out


def _live_scan(ws: Path, tmp_path: Path, task: str, as_check: bool = False):
    from harness.entries import way_out

    (tmp_path / "task.md").write_text(task, encoding="utf-8")
    return scan("osv-scanner", ws, tmp_path, inputs={"task": tmp_path / "task.md"},
                make_gate=lambda ptmp: way_out.HostsGate(_osv_hosts(), parent=ptmp),
                as_check=as_check)


@LIVE
@READY
@pytest.mark.parametrize("as_check", [False, True])
def test_its_go_call_analysis_marks_what_the_module_calls(tmp_path, as_check):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "go.mod").write_text(GO_MOD, encoding="utf-8")
    (ws / "go.sum").write_text(GO_SUM, encoding="utf-8")
    (ws / "main.go").write_text(GO_MAIN, encoding="utf-8")
    before = _tree(ws)
    outcome, out, gate = _live_scan(ws, tmp_path, "formats: json\n", as_check)
    assert outcome.status == "completed", outcome
    called = _called(out / "reports" / "osv-scanner.json")
    assert called["GO-2022-1059"] is True, called
    uncalled = [i for i, c in called.items() if c is False]
    assert len(uncalled) >= 5, called
    # Every finding is still in the SARIF log, called or not.
    sarif = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert "GO-2022-1059" in sarif and all(i in sarif for i in uncalled)
    assert "proxy.golang.org:443" in gate.reached() and gate.refused() == []
    assert set(gate.reached()) <= {f"{h}:443" for h in _osv_hosts()}
    assert _tree(ws) == before


@LIVE
@READY
def test_its_rust_call_analysis_builds_its_copy_and_names_the_working_copy(tmp_path):
    from harness.entries import install as inst

    if inst.optional_ready(_entry(), "rust-linux-x64") is None \
            and inst.platform_key() == "linux-x64":
        pytest.skip("the pinned Rust is not fetched here (it is the first time a run asks)")
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "Cargo.toml").write_text(CARGO_TOML, encoding="utf-8")
    (ws / "Cargo.lock").write_text(CARGO_LOCK, encoding="utf-8")
    (ws / "src" / "main.rs").write_text(RUST_MAIN, encoding="utf-8")
    before = _tree(ws)
    outcome, out, gate = _live_scan(ws, tmp_path,
                                    "osv-scanner: --call-analysis=rust\nformats: json\n")
    assert outcome.status == "completed", outcome
    called = _called(out / "reports" / "osv-scanner.json")
    # Its analysis ran (RUSTSEC-2021-0003 has function-level data, so it is marked either
    # way; upstream matches legacy-mangled names, and Rust 1.100 mangles as v0, so it is
    # marked not called: upstream's own result with this Rust).
    assert called["RUSTSEC-2021-0003"] is not None, called
    copy = tmp_path / "scratch" / "call-analysis" / "workspace"
    assert (copy / "target" / "release" / "hello").is_file()
    for f in (out / scanner.FINDINGS, out / "reports" / "osv-scanner.json"):
        text = f.read_text(encoding="utf-8")
        assert str(copy) not in text and str(ws.resolve() / "Cargo.lock") in text
    assert {"index.crates.io:443", "static.crates.io:443"} <= set(gate.reached())
    assert gate.refused() == []
    # The working copy is unchanged: no target/ made in it.
    assert _tree(ws) == before and not (ws / "target").exists()
