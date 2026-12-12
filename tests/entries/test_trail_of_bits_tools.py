# tests/entries/test_trail_of_bits_tools.py
# Purpose: Checks the tools the Trail of Bits Skills pack installs for its skills: each pinned for
#   every computer its project publishes for, each download by its sha256 (uv, Rust, Go, Java
#   with Maven, .NET, LLVM, Lean, Foundry, Echidna, YARA-X, GitHub CLI, Ruby, Node.js, CMake,
#   Ninja, and Valgrind and Make on Linux), Semgrep, Slither and Trailmark in its own Python;
#   no skill note claiming a tool it now has is missing; the person's GitHub account given to gh
#   beside the environment; and, where it is installed, the real jail (offline) running each
#   tool from PATH on tiny inputs: Semgrep finds a rule's match, Clang builds and runs a
#   libFuzzer target with AddressSanitizer, YARA-X compiles and scans, Lean checks a theorem,
#   Foundry and Echidna start, Valgrind runs a program, and the rest answer.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check runs where the pack is
#   installed (`harness entries install trail-of-bits-skills`) and a sandbox can start.

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import accounts, install, manifest, registry
from harness.runtime import winsock_unix

# The parts of every computer's downloads, and those published for some computers only.
EVERYWHERE = ("uv-", "rustc-1.99.1", "rust-std-1.99.1", "cargo-1.99.1", "go1.27.4",
              "OpenJDK25U-jdk", "dotnet-sdk-9.0.319", "lean-4.36.0", "foundry_v1.10.0",
              "echidna-2.4.0", "yara-x-v1.24.0", "gh_2.105.0", "portable-ruby-3.4.5", "node-v24.21.0",
              "cmake-4.4.4", "ninja-")
# What is still not given, as the manifest says (and the skills' notes): no build, no daemon,
# not open source.
STILL_MISSING = ("CodeQL", "Burp Suite", "Docker")


def _pack() -> registry.Entry:
    e = registry.get("trail-of-bits-skills")
    assert e is not None, "trail-of-bits-skills is not listed in adapters/index.yaml"
    return e


def test_its_tools_are_pinned_for_every_computer_their_projects_publish_for():
    m = _pack().manifest
    assert set(m.install.release) == set(manifest.DEFAULT_PLATFORMS)
    for plat in manifest.DEFAULT_PLATFORMS:
        names = [d.url.rsplit("/", 1)[1] for d in (m.install.release[plat],
                                                  *m.install.extra[plat])]
        for part in EVERYWHERE:
            assert any(part in n for n in names), (plat, part)
        # LLVM publishes no macOS x86-64 build; Valgrind and Make come from Ubuntu's packages.
        assert any("LLVM-23.1.5" in n for n in names) == (plat != "darwin-x64"), plat
        assert ("clang" in m.pack.platform_tools[plat]) == (plat != "darwin-x64"), plat
        assert ("valgrind" in m.pack.platform_tools[plat]) == plat.startswith("linux"), plat
        assert {"java", "cmake"} <= set(m.pack.platform_tools[plat]), plat
    assert {d.url.rsplit("/", 1)[1] for d in m.install.data} == {
        "apache-maven-3.9.16-bin.tar.gz", "apktool_3.0.3.jar"}
    downloads = [*m.install.release.values(), *m.install.data,
                 *(d for ds in m.install.extra.values() for d in ds)]
    assert all(d.url.startswith("https://") and len(d.sha256) == 64 for d in downloads)
    lock = (_pack().adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    for pin in ("semgrep==", "slither-analyzer==", "crytic-compile==", "solc-select==",
                "trailmark==", "yara-python=="):
        assert pin in lock, pin
    assert m.pack.python == "venv" and m.network.web == "public"


def test_no_note_says_a_tool_it_installs_is_missing():
    m = _pack().manifest
    text = (_pack().adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    for s in m.pack.skills:
        assert "Haskap does not install" not in s.note, s.name
        assert "no network" not in s.note, s.name
    for missing in STILL_MISSING:
        assert missing in text, missing
    # gh acts with the person's GitHub account: those skills say so, at R3.
    by_name = {s.name: s for s in m.pack.skills}
    for name in ("gh-cli", "github-triage", "pr-improver"):
        assert by_name[name].risk == "R3", name
    assert m.risk.tier == "R3" and m.accounts == ("github",)
    assert [f.env for f in accounts.ACCOUNTS["github"].fields] == ["GH_TOKEN"]


def _jail_ready() -> bool:
    e = registry.get("trail-of-bits-skills")
    return (e is not None and shutil.which("bwrap") is not None
            and install.platform_key() == "linux-x64" and install.installed(e) is not None)


# Runs ``script`` with /bin/sh in the pack's host's real jail (its tools on PATH, its source and
# installation read-only), offline, in working folder run/ws.
# Returns: The finished process.
def _jailed(tmp_path: Path, script: str, timeout: int = 900) -> subprocess.CompletedProcess:
    from harness.entries import broker
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (run / "home").mkdir(exist_ok=True)
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "trail-of-bits-skills",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script],
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    cmd, env, tok = b.command(req)
    try:
        return subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=timeout, check=False)
    finally:
        relay.close()
        b.stop()          # the pack's container daemon, started for this launch, ends too


FILES = {
    "rule.yaml": ("rules:\n  - id: no-eval\n    pattern: eval(...)\n    message: eval is "
                  "dangerous\n    languages: [python]\n    severity: ERROR\n"),
    "app.py": "x = input()\neval(x)\n",
    "fuzz.c": ("#include <stdint.h>\n#include <stddef.h>\n"
               "int LLVMFuzzerTestOneInput(const uint8_t *d, size_t n) {\n"
               "  return n > 3 && d[0] == 'H' && d[1] == 'X' ? 0 : 0;\n}\n"),
    "berry.yar": 'rule berry { strings: $a = "haskap" condition: $a }\n',
    "sample.txt": "a haskap berry\n",
    "Proof.lean": "theorem two_add_two : 2 + 2 = 4 := rfl\n",
    "hello.c": '#include <stdio.h>\nint main(void) { puts("hello"); return 0; }\n',
}


# The real jail, offline: each tool runs from PATH on a tiny input of its own.
@pytest.mark.skipif(not _jail_ready(), reason="trail-of-bits-skills or bubblewrap is not installed")
def test_the_jail_runs_each_tool_from_path(tmp_path):
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    for name, text in FILES.items():
        (ws / name).write_text(text, encoding="utf-8")
    proc = _jailed(tmp_path, (
        "set -e; semgrep --version; "
        "semgrep --config rule.yaml --metrics off --json app.py > semgrep.json; "
        "grep -c no-eval semgrep.json; "
        "clang --version | head -1; "
        "clang -g -fsanitize=fuzzer,address fuzz.c -o fuzzer; ./fuzzer -runs=200 2>&1 | tail -1; "
        "yr check berry.yar; yr scan berry.yar sample.txt; "
        "lean Proof.lean && echo lean-ok; lake --version; "
        "forge --version | head -1; echidna --version; "
        "slither --version; crytic-compile --version; trailmark --version; "
        "cc -O0 -o hello hello.c 2>/dev/null || clang -O0 -o hello hello.c; "
        "valgrind --error-exitcode=9 ./hello > valgrind.txt 2>&1; cat valgrind.txt; "
        "make --version | head -1; "
        "cargo --version; go version; java -version 2>&1 | head -1; mvn -v | head -1; "
        "dotnet --version; ruby --version; node --version; gh --version | head -1; "
        "uv --version; cmake --version | head -1; ninja --version"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    out = proc.stdout
    for said in ("1.184.0", "clang version 23.1.5", "Done 200 runs", "berry sample.txt",
                 "lean-ok", "1.10.0", "Echidna 2.4.0", "0.11.6", "0.7.1",
                 "ERROR SUMMARY: 0 errors",
                 "GNU Make 4.4.1", "cargo 1.99.1", "go1.27.4", "25.0.5", "3.9.16", "9.0.319",
                 "ruby 3.4.5", "v24.21.0", "2.105.0", "uv 0.12.23", "4.4.4", "1.13.2"):
        assert said in out, said


AFL_TARGET = ("#include <stdio.h>\n#include <string.h>\n#include <unistd.h>\n"
              "int main(void) { char b[64] = {0}; ssize_t n = read(0, b, 63);\n"
              "  if (n > 2 && b[0] == 'H' && b[1] == 'X') puts(\"deep\");\n  return 0; }\n")


# The real jail, offline: AFL++ (built from its pinned source at install) instruments a program
# with afl-clang-fast and fuzzes it for a few seconds with afl-fuzz, which writes its stats.
@pytest.mark.skipif(not _jail_ready() or not install.platform_key().startswith("linux"),
                    reason="trail-of-bits-skills or bubblewrap is not installed")
def test_the_jail_fuzzes_with_afl_built_from_source(tmp_path):
    ws = tmp_path / "run" / "ws"
    (ws / "in").mkdir(parents=True)
    (ws / "target.c").write_text(AFL_TARGET, encoding="utf-8")
    (ws / "in" / "seed").write_text("abc", encoding="utf-8")
    proc = _jailed(tmp_path, (
        "set -e; afl-fuzz -h 2>&1 | head -2; "
        "afl-clang-fast -o target target.c; "
        "AFL_NO_UI=1 AFL_NO_AFFINITY=1 afl-fuzz -V 6 -i in -o out -- ./target > fuzz.log 2>&1 "
        "|| (tail -30 fuzz.log; exit 1); "
        "grep -E '^(execs_done|afl_version)' out/default/fuzzer_stats"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "afl_version" in proc.stdout and "5.03c" in proc.stdout
    done = [ln for ln in proc.stdout.splitlines() if ln.startswith("execs_done")]
    assert done and int(done[0].split(":")[1]) > 0


# The real jail, offline: ProVerif (built from its pinned source with OCaml at install) proves a
# tiny protocol leaks its secret.
@pytest.mark.skipif(not _jail_ready() or not install.platform_key().startswith("linux"),
                    reason="trail-of-bits-skills or bubblewrap is not installed")
def test_the_jail_runs_proverif_built_from_source(tmp_path):
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    (ws / "p.pv").write_text("free c: channel.\nfree s: bitstring [private].\n"
                             "query attacker(s).\nprocess out(c, s)\n", encoding="utf-8")
    proc = _jailed(tmp_path, "set -e; proverif p.pv | grep RESULT")
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "RESULT not attacker(s[]) is false." in proc.stdout
