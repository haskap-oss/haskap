# tests/entries/test_trail_of_bits_tools.py
# Purpose: Checks the tools the Trail of Bits Skills pack installs for its skills: each pinned for
#   every computer its project publishes for, each download by its sha256 (uv, Rust, Go, Java
#   with Maven, .NET, LLVM, Lean, Foundry, Echidna, YARA-X, GitHub CLI, Ruby, Node.js, CMake,
#   Ninja, and Valgrind and Make on Linux), Semgrep, Slither and Trailmark in its own Python;
#   on Windows x64 each project's own Windows build (llvm-mingw's LLVM, with its GNU Make;
#   RubyInstaller's Ruby; ProVerif's own build; BusyBox as bash), every skill offered there but
#   the four whose tools are Linux's alone; no skill note claiming a tool it now has is missing;
#   the person's GitHub account given to gh beside the environment; and, where it is installed,
#   the real jail (offline) running each tool from PATH on tiny inputs: Semgrep finds a rule's
#   match, Clang builds and runs a libFuzzer target with AddressSanitizer, YARA-X compiles and
#   scans, Lean checks a theorem, Foundry and Echidna start, Valgrind runs a program (on Linux),
#   ProVerif proves a leak (on Windows; on Linux below), and the rest answer.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check runs where the pack is
#   installed (`harness entries install trail-of-bits-skills`) and a sandbox can start (on
#   Windows its POSIX lines in the pinned BusyBox's sh).

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import accounts, install, manifest, packs, registry
from harness.runtime import winsock_unix

# The parts of every computer's downloads, and those published for some computers only.
EVERYWHERE = ("uv-", "rustc-1.99.1", "rust-std-1.99.1", "cargo-1.99.1", "go1.27.4",
              "OpenJDK25U-jdk", "dotnet-sdk-9.0.319", "lean-4.36.0", "foundry_v1.10.0",
              "echidna-2.4.0", "yara-x-v1.24.0", "gh_2.105.0", "node-v24.21.0",
              "cmake-4.4.4", "ninja-")
# Ruby: Homebrew's portable build on Linux and macOS, RubyInstaller's own archive on Windows.
RUBY = {"windows-x64": "rubyinstaller-3.4.5-1-x64.7z"}
# The platforms it runs on: every one but Windows Arm64, for which not all its tools are built.
PLATFORMS = (*manifest.DEFAULT_PLATFORMS, "windows-x64")
# The skills not offered on Windows, each for a tool that is Linux's (and macOS') alone: AFL++,
# atheris' builds, OSS-Fuzz's Docker images, ruzzy.
NOT_ON_WINDOWS = {"aflpp", "atheris", "ossfuzz", "ruzzy"}
# What is still not given, as the manifest says (and the skills' notes): no build, no daemon,
# not open source.
STILL_MISSING = ("CodeQL", "Burp Suite", "Docker")


def _pack() -> registry.Entry:
    e = registry.get("trail-of-bits-skills")
    assert e is not None, "trail-of-bits-skills is not listed in adapters/index.yaml"
    return e


def test_its_tools_are_pinned_for_every_computer_their_projects_publish_for():
    m = _pack().manifest
    assert set(m.install.release) == set(PLATFORMS) == set(m.platforms)
    for plat in PLATFORMS:
        names = [d.url.rsplit("/", 1)[1] for d in (m.install.release[plat],
                                                  *m.install.extra[plat])]
        for part in (*EVERYWHERE, RUBY.get(plat, "portable-ruby-3.4.5")):
            assert any(part in n for n in names), (plat, part)
        # LLVM publishes no macOS x86-64 build; on Windows it is llvm-mingw's build of the same
        # LLVM. Valgrind and Make are conda-forge's (below), Make on Windows from llvm-mingw.
        llvm = "llvm-mingw-20261104-ucrt-x86_64.zip" if plat == "windows-x64" else "LLVM-23.1.5"
        assert any(llvm in n for n in names) == (plat != "darwin-x64"), plat
        assert ("clang" in m.pack.platform_tools[plat]) == (plat != "darwin-x64"), plat
        assert ("valgrind" in m.pack.platform_tools[plat]) == plat.startswith("linux"), plat
        assert ("make" in m.pack.platform_tools[plat]) == (not plat.startswith("darwin")), plat
        assert {"java", "cmake", "uv", "node", "npm", "bundle"} <= set(
            m.pack.platform_tools[plat]), plat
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
    # Valgrind and Make are conda-forge's, which need no library but glibc (any Linux), with
    # Ubuntu's Valgrind for 32-bit programs, which conda-forge's leaves out, beside its tools.
    for plat, conda in (("linux-x64", "linux-64"), ("linux-arm64", "linux-aarch64")):
        own = [d for d in m.install.extra[plat] if d.to in ("valgrind", "make")]
        assert [d.to for d in own if f"/conda-forge/{conda}/" in d.url] == ["valgrind", "make"]
    tools32 = next(d for d in m.install.extra["linux-x64"] if d.to == "valgrind" and d.strip)
    assert "usr/libexec/valgrind/memcheck-x86-linux" in tools32.only


# On Windows x64: each tool is that project's own Windows build, by the checksum its project
# publishes (or GitHub's digest of the release asset), named as its program is there; every
# skill is offered but the four whose tools are Linux's (and macOS') alone; no container daemon.
def test_on_windows_each_tool_is_its_projects_windows_build():
    m = _pack().manifest
    assert m.install.programs == {"windows-x64": "uv/uv.exe"}
    assert m.install.release["windows-x64"].url.endswith("uv-x86_64-pc-windows-msvc.zip")
    win = m.install.extra["windows-x64"]
    hosts = {d.url.split("/")[2] for d in win}
    assert hosts == {"static.rust-lang.org", "go.dev", "github.com", "builds.dotnet.microsoft.com",
                     "nodejs.org", "bblanche.gitlabpages.inria.fr", "frippery.org"}
    names = [d.url.rsplit("/", 1)[1] for d in win]
    # Rust's windows-gnu toolchain with its own linker, so nothing of Visual Studio is needed.
    for part in ("rustc", "rust-std", "cargo", "rustfmt", "clippy", "rust-mingw"):
        assert f"{part}-1.99.1-x86_64-pc-windows-gnu.tar.xz" in names, part
    by = {d.url.rsplit("/", 1)[1]: d for d in win}
    # RubyInstaller's 7z archive, unpacked by the pinned 7-Zip; ProVerif's own Windows build
    # without its GTK simulator; BusyBox as bash, Haskap's own pin of it.
    assert by["rubyinstaller-3.4.5-1-x64.7z"].unpack == "7z"
    assert "proverif2.05/proverif.exe" in by["proverifbin2.05.tar.gz"].only
    assert not any("interact" in o for o in by["proverifbin2.05.tar.gz"].only)
    busybox = by["busybox-w64-FRP-6354-g5f09fb446.exe"]
    assert busybox.to == "shell/bash.exe"
    import yaml

    from harness.paths import harness_root

    pin = yaml.safe_load((harness_root() / "config" / "toolchains.yaml").read_text(
        encoding="utf-8"))["busybox"]["win32-x64"]
    assert (busybox.url, busybox.sha256) == (pin["url"], pin["sha256"])
    tools = m.pack.platform_tools["windows-x64"]
    assert tools["make"] == "llvm/bin/mingw32-make" and tools["sh"] == tools["bash"] == "shell/bash"
    assert tools["npm"].endswith("npm-cli.js") and tools["bundle"].endswith("/exe/bundle")
    assert "valgrind" not in tools and not any(t.startswith("afl-") for t in tools)
    # The skills offered there, and those that are not (each named on its page).
    assert {s.name for s in m.pack.skills if s.platforms} == NOT_ON_WINDOWS
    assert all("windows-x64" not in s.platforms for s in m.pack.skills if s.platforms)
    assert packs.platform_skills(m) == [{
        "platforms": list(manifest.DEFAULT_PLATFORMS), "skills": sorted(
            NOT_ON_WINDOWS, key=[s.name for s in m.pack.skills].index),
        "here": install.platform_key() != "windows-x64"}]
    assert sum(1 for s in m.pack.skills if not s.platforms) == 93
    # No container daemon natively there (Haskap's is rootless Podman, Linux's); Linux's needs
    # name it, which this PC's Linux VM gives the whole pack once it is set up
    # (harness.machines.windows_vm.reason).
    assert m.sandbox.platform_needs == {"windows-x64": (), "linux-x64": ("container-daemon",),
                                        "linux-arm64": ("container-daemon",)}
    assert ("container-daemon" in m.sandbox.needs) == (install.platform_key() != "windows-x64")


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
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("trail-of-bits-skills")
    return (e is not None and install.platform_key() in ("linux-x64", "windows-x64")
            and _bwrap_works() and install.installed(e) is not None)


# Runs ``script`` with /bin/sh in the pack's host's real jail (its tools on PATH, its source and
# installation read-only), offline, in working folder run/ws; on Windows with the pinned
# BusyBox's sh (a copy in the run's folder, which the jail may read).
# Returns: The finished process.
def _jailed(tmp_path: Path, script: str, timeout: int = 900) -> subprocess.CompletedProcess:
    from harness.entries import broker
    from harness.runtime import toolchains
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (run / "home").mkdir(exist_ok=True)
    ptmp.mkdir()
    shell = ["/bin/sh", "-c"]
    if sys.platform == "win32":
        busybox = toolchains.busybox()
        shell = [str(shutil.copy2(busybox, run / busybox.name)), "sh", "-c"]
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "trail-of-bits-skills",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*shell, script],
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
    # A 32-bit program that asks nothing of the system: it only ends.
    "hello32.S": ".globl _start\n_start: mov $1,%eax\nxor %ebx,%ebx\nint $0x80\n",
}


# The real jail, offline: each tool runs from PATH on a tiny input of its own.
@pytest.mark.skipif(not _jail_ready() or sys.platform == "win32",
                    reason="trail-of-bits-skills or bubblewrap is not installed")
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
        "valgrind --version; clang --target=i386-linux-gnu -nostdlib -static -fuse-ld=lld "
        "-o hello32 hello32.S; valgrind ./hello32 > valgrind32.txt 2>&1; "
        "grep -q '0 errors' valgrind32.txt && echo valgrind-32-bit-ok; "
        "make --version | head -1; "
        "cargo --version; go version; java -version 2>&1 | head -1; mvn -v | head -1; "
        "dotnet --version; ruby --version; node --version; gh --version | head -1; "
        "uv --version; cmake --version | head -1; ninja --version"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    out = proc.stdout
    for said in ("1.184.0", "clang version 23.1.5", "Done 200 runs", "berry sample.txt",
                 "lean-ok", "1.10.0", "Echidna 2.4.0", "0.11.6", "0.7.1",
                 "ERROR SUMMARY: 0 errors", "valgrind-3.28.1", "valgrind-32-bit-ok",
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


PROVERIF = ("free c: channel.\nfree s: bitstring [private].\n"
            "query attacker(s).\nprocess out(c, s)\n")


# The real Windows jail, offline: each tool runs from PATH (each its Windows build) on a tiny
# input of its own, from BusyBox's sh: Clang (llvm-mingw's) builds and runs a libFuzzer target
# with AddressSanitizer and a plain program, GNU Make builds from a Makefile, ProVerif proves a
# leak, Maven's own script runs in BusyBox's sh, gem runs on the pack's Ruby, and the rest answer.
@pytest.mark.skipif(not _jail_ready() or sys.platform != "win32",
                    reason="trail-of-bits-skills is not installed here, or this is not Windows")
def test_the_windows_jail_runs_each_tool_from_path(tmp_path):
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    make = "hello.exe: hello.c\n\tclang -O0 -o hello.exe hello.c\n"
    for name, text in {**FILES, "p.pv": PROVERIF, "Makefile": make}.items():
        (ws / name).write_text(text, encoding="utf-8", newline="\n")
    proc = _jailed(tmp_path, (
        "set -e; semgrep --version; "
        "semgrep --config rule.yaml --metrics off --json app.py > semgrep.json; "
        "grep -c no-eval semgrep.json; "
        "clang --version | head -1; "
        "clang -g -fsanitize=fuzzer,address fuzz.c -o fuzzer.exe; "
        "./fuzzer.exe -runs=200 2>&1 | tail -1; "
        "make --version | head -1; make; ./hello.exe; "
        "yr check berry.yar; yr scan berry.yar sample.txt; "
        "lean Proof.lean && echo lean-ok; lake --version; "
        "forge --version | head -1; echidna --version; "
        "slither --version; crytic-compile --version; trailmark --version; "
        "proverif p.pv | grep RESULT; "
        "cargo --version; go version; java -version 2>&1 | head -1; mvn -v | head -1; "
        "dotnet --version; ruby --version; gem --version; bundle --version; node --version; "
        "npm --version; gh --version | head -1; uv --version; cmake --version | head -1; "
        "ninja --version; bash -c 'echo bash-ok'"))
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    out = proc.stdout
    for said in ("1.184.0", "clang version 23.1.5", "Done 200 runs", "GNU Make 4.4.1", "hello",
                 "berry sample.txt", "lean-ok", "1.10.0", "Echidna 2.4.0", "0.11.6", "0.7.1",
                 "RESULT not attacker(s[]) is false.", "cargo 1.99.1", "go1.27.4", "25.0.5",
                 "3.9.16", "9.0.319", "ruby 3.4.5", "2.6.9", "v24.21.0", "2.105.0",
                 "uv 0.12.23", "4.4.4", "1.13.2", "bash-ok"):
        assert said in out, said
