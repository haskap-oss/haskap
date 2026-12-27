# tests/entries/test_rust_anything_pack.py
# Purpose: Checks the Rust Anything skill pack: its own program and every language it ports pinned
#   for each computer it runs on, each download by its sha256; its MCP server without the switch
#   that lets an agent go past a check; its brief saying who decides what its skill asks a person;
#   Swift fetched only once the person says yes; Haskap's own commands around the pinned Zig and
#   Swift (shim/) passing on what they are given; and, where it is installed, the real jail
#   (offline) running each language, compiling C and Rust with nothing of the computer's own, PHP's
#   FFI calling a library built there, and its MCP server offering exactly the tools the manifest
#   names.
# Used by: pytest (scripts/run_tests.py collects it). The jailed checks run where the pack is
#   installed (`harness entries install rust-anything`) and a sandbox can start.

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import install, manifest, optional_terms, packs, registry
from harness.runtime import winsock_unix

PACK = "rust-anything"
# The parts of every computer's downloads, and those of Linux alone.
EVERYWHERE = ("rust-anything-v6.4.0", "uv-", "rustc-1.99.1", "rust-std-1.99.1", "cargo-1.99.1",
              "rustfmt-1.99.1", "clippy-1.99.1", "wasm32-unknown-unknown", "wasm-bindgen-0.2.130",
              "go1.27.4", "OpenJDK25U-jdk", "dotnet-sdk-9.0.319", "portable-ruby-3.4.5",
              "node-v24.21.0", "powershell-7.7.1")
LINUX = ("zig-", "php-8.6.1", "libffi-3.8.3", "aarch64-linux-android", "armv7-linux-androideabi",
         "x86_64-linux-android", "libc6-dev", "libstdc++-11-dev", "libcurl4")


def _pack() -> registry.Entry:
    e = registry.get(PACK)
    assert e is not None, f"{PACK} is not listed in adapters/index.yaml"
    return e


def test_every_language_it_ports_is_pinned_for_every_computer():
    m = _pack().manifest
    assert set(m.install.release) == set(manifest.DEFAULT_PLATFORMS) == set(m.platforms)
    for plat in manifest.DEFAULT_PLATFORMS:
        names = [d.url.rsplit("/", 1)[1] for d in (m.install.release[plat],
                                                  *m.install.extra[plat])]
        for part in EVERYWHERE:
            assert any(part in n for n in names), (plat, part)
        for part in LINUX:
            assert any(part in n for n in names) == plat.startswith("linux"), (plat, part)
        assert {"java", "javac", "jfr"} <= set(m.pack.platform_tools[plat]), plat
        assert ({"cc", "c++", "php", "swiftc"} <= set(m.pack.platform_tools[plat])) \
            == plat.startswith("linux"), plat
    assert [d.url.rsplit("/", 1)[1] for d in m.install.data] == ["kotlin-compiler-2.5.0.zip"]
    downloads = [*m.install.release.values(), *m.install.data,
                 *(d for ds in m.install.extra.values() for d in ds),
                 *(f for o in m.install.optional_data.values() for f in o.files)]
    assert all(d.url.startswith("https://") and len(d.sha256) == 64 for d in downloads)
    assert "pytest==" in (_pack().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    assert m.network.web == "public" and m.pack.python == "venv"


# Zig is the version Haskap pins for itself, so one computer never has two.
def test_its_c_compiler_is_haskaps_own_zig():
    import yaml

    from harness.paths import harness_root

    pin = yaml.safe_load((harness_root() / "config" / "toolchains.yaml").read_text(
        encoding="utf-8"))["zig"]
    m = _pack().manifest
    for plat, want in (("linux-x64", pin), ("linux-arm64", pin["aarch64"])):
        [zig] = [d for d in m.install.extra[plat] if d.to == "zig"]
        assert (zig.url, zig.sha256) == (want["url"], want["sha256"]), plat


# Going past one of its checks is the person's decision: its server is started without the
# switch that would let the agent do it, no second agent is started, and the brief says so.
def test_the_agent_cannot_go_past_a_check():
    m = _pack().manifest
    [server] = m.pack.mcp.values()
    assert server.args == ("mcp",)
    assert m.pack.clients == () and m.accounts == ()
    brief = packs.brief(_pack(), Path("/run/outputs")) if _installed() else (
        _pack().adapter_dir / "brief.md").read_text(encoding="utf-8")
    for said in ("never pass `--agent`", "never your decision", "never edit or delete the original",
                 "Never install rustup", "only when `gate` passes"):
        assert said in brief, said


# Swift is 1.1 GB: the person is asked before it is fetched, on Linux only, and its commands say
# what is missing until then.
def test_swift_is_fetched_only_after_a_yes():
    m = _pack().manifest
    sets = m.install.optional_data
    assert {k: v.platforms for k, v in sets.items()} == {
        "swift-x64": ("linux-x64",), "swift-arm64": ("linux-arm64",)}
    for s in sets.values():
        assert s.first_use and optional_terms.needs_yes(s, 1 << 30)
    for plat in ("linux-x64", "linux-arm64"):
        named = m.pack.env_on(plat)["RUST_PORT_SWIFT"]
        assert named == "{optional:swift-" + plat.split("-")[1] + "}"
    assert "RUST_PORT_SWIFT" not in m.pack.env_on("darwin-arm64")


# A copy of the pack's shims laid out as its installation is, with stand-ins for Zig and Swift
# that print what they were given, one argument a line.
@pytest.fixture
def shims(tmp_path) -> Path:
    here = _pack().adapter_dir / "shim"
    out = tmp_path / "inst"
    for d in ("shims", "zig", "swift-sysroot", "swift-more/usr/lib/x86_64-linux-gnu"):
        (out / d).mkdir(parents=True)
    said = out / "zig" / "zig"
    said.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n', encoding="utf-8")
    said.chmod(0o755)
    for name, source in (("cc", "cc"), ("c++", "cc"), ("ra-ld", "ra-ld"), ("swift", "swift"),
                         ("swiftc", "swift")):
        shutil.copy2(here / source, out / "shims" / name)
        (out / "shims" / name).chmod(0o755)
    swift = tmp_path / "opt" / "swift" / "usr" / "bin"
    swift.mkdir(parents=True)
    for name in ("swift", "swiftc"):
        shutil.copy2(said, swift / name)
    return out


# Returns: The arguments shim ``name`` started its program with, given ``args``.
def _given(shims: Path, name: str, *args: str, swift: bool = True) -> list[str]:
    env = {"PATH": "/usr/bin:/bin"}
    if swift:
        env["RUST_PORT_SWIFT"] = str(shims.parent / "opt")
    proc = subprocess.run([str(shims / "shims" / name), *args], env=env, capture_output=True,
                          text=True, check=True)
    return proc.stdout.splitlines()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts, for Linux")
def test_the_c_compiler_passes_on_what_it_is_given(shims):
    got = _given(shims, "cc", "--target=x86_64-unknown-linux-gnu", "-O2", "-DX=a b", "x.c", "")
    assert got[0] == "cc" and got[-4:] == ["-O2", "-DX=a b", "x.c", ""]
    assert not any(a.startswith("--target") for a in got)
    assert "-fno-sanitize=undefined" in got
    assert _given(shims, "c++", "x.cc")[0] == "c++"
    # Another computer's target is not this shim's to drop: Zig says what it cannot do.
    assert "--target=wasm32-wasi" in _given(shims, "cc", "--target=wasm32-wasi", "x.c")
    assert _given(shims, "ra-ld", "-o", "x") == ["ld.lld", "-o", "x"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts, for Linux")
def test_swift_uses_the_pinned_headers_and_linker(shims):
    sys_root = f"--sysroot={shims / 'swift-sysroot'}"
    got = _given(shims, "swiftc", "-O", "a b.swift")
    assert got[-2:] == ["-O", "a b.swift"] and sys_root in got
    assert f"--ld-path={shims / 'shims' / 'ra-ld'}" in got
    got = _given(shims, "swift", "build", "-c", "release")
    assert got[0] == "build" and got[-2:] == ["-c", "release"] and sys_root in got
    for plain in (["--version"], ["package", "resolve"], []):
        assert _given(shims, "swift", *plain) == plain
    proc = subprocess.run([str(shims / "shims" / "swiftc"), "x.swift"], capture_output=True,
                          env={"PATH": "/usr/bin:/bin"}, text=True, check=False)
    assert proc.returncode == 127 and "not on this computer" in proc.stderr


# Returns: Whether the pack is installed here.
def _installed() -> bool:
    e = registry.get(PACK)
    return e is not None and install.installed(e) is not None


# Returns: Whether the pack and its host are installed and a sandbox can start.
def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    host = registry.get("claude-code")
    return (install.platform_key().startswith("linux") and _bwrap_works() and _installed()
            and host is not None and install.installed(host) is not None)


# Runs ``script`` with /bin/sh in the pack's host's real jail (its tools on PATH, its source and
# installation read-only), offline, in working folder run/ws.
# Returns: The finished process.
def _jailed(tmp_path: Path, script: str, timeout: int = 300) -> subprocess.CompletedProcess:
    from harness.entries import broker
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (run / "home").mkdir(exist_ok=True)
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": PACK, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script],
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    cmd, env, tok = b.command(req)
    try:
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        relay.close()
        b.stop()


FILES = {
    "add.c": "int add(int a, int b) { return a + b; }\n",
    "main.c": '#include <stdio.h>\nint add(int, int);\nint main(void) { printf("c %d\\n", '
              "add(2, 3)); return 0; }\n",
    "main.rs": 'extern "C" { fn add(a: i32, b: i32) -> i32; }\n'
               'fn main() { println!("rust {}", unsafe { add(20, 3) }); }\n',
    "add.php": '<?php $f = FFI::cdef("int add(int a, int b);", __DIR__ . "/libadd.so"); '
               'echo "php ", $f->add(200, 3), "\\n";\n',
    "test_a.py": "def test_a():\n    assert 1 + 1 == 2\n",
}


@pytest.mark.skipif(not _jail_ready(), reason="rust-anything, Claude Code or bubblewrap is not installed")
def test_the_jail_runs_every_language(tmp_path):
    proc = _jailed(tmp_path, (
        "set -e; rust-anything --version; cargo --version; cargo fmt --version; "
        "cargo clippy --version; rustdoc --version; wasm-bindgen --version; go version; "
        "java -version 2>&1 | head -1; javac -version; kotlinc -version 2>&1; dotnet --version; "
        "pwsh --version; ruby --version; bundle --version; node --version; uv --version; "
        "php --version | head -1; php -m | grep FFI; python3 -m pytest --version; "
        "ls $(rustc --print sysroot)/lib/rustlib"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    for said in ("6.4.0", "cargo 1.99.1", "rustfmt", "clippy", "rustdoc 1.99.1",
                 "wasm-bindgen 0.2.130", "go1.27.4", "25.0.5", "kotlinc-jvm 2.5.0", "9.0.319",
                 "PowerShell 7.7.1", "ruby 3.4.5", "v24.21.0", "uv 0.12.23", "PHP 8.6.1", "FFI",
                 "pytest 9.2.0", "wasm32-unknown-unknown", "aarch64-linux-android"):
        assert said in proc.stdout, said


# C, C++, Rust linked with C, and PHP calling the library through FFI, each built in the jail by
# the pinned Zig.
@pytest.mark.skipif(not _jail_ready(), reason="rust-anything, Claude Code or bubblewrap is not installed")
def test_the_jail_builds_c_and_rust_with_the_pinned_compiler(tmp_path):
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    for name, text in FILES.items():
        (ws / name).write_text(text, encoding="utf-8")
    proc = _jailed(tmp_path, (
        "set -e; cc --version; cc -O2 -shared -fPIC add.c -o libadd.so; "
        "cc main.c -L. -ladd -Wl,-rpath,$PWD -o main; ./main; "
        "rustc main.rs -L . -l add -C link-arg=-Wl,-rpath,$PWD -o rmain; ./rmain; "
        "php add.php; python3 -m pytest -q test_a.py; "
        "swiftc x.swift 2>&1 || true"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    for said in ("clang version", "c 5", "rust 23", "php 203", "1 passed"):
        assert said in proc.stdout, said


# Its MCP server offers exactly the tools the manifest lets the host call.
@pytest.mark.skipif(not _jail_ready(), reason="rust-anything, Claude Code or bubblewrap is not installed")
def test_its_server_offers_the_tools_the_manifest_names(tmp_path):
    said = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    (ws / "in").write_text("".join(json.dumps(x) + "\n" for x in said), encoding="utf-8")
    proc = _jailed(tmp_path, "rust-anything mcp < in", timeout=60)
    got = [json.loads(x) for x in proc.stdout.splitlines()]
    [tools] = [x["result"]["tools"] for x in got if x.get("id") == 2]
    [server] = _pack().manifest.pack.mcp.values()
    assert sorted(t["name"] for t in tools) == sorted(server.tools)
