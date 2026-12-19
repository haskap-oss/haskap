<!-- adapters/trail_of_bits_skills_adapter/brief.md
Purpose: What the Trail of Bits Skills pack's host is told before the task: the tools this
  sandbox gives it and how its skills' commands work here. {install} and {outputs} are filled
  in per run; its "windows" sections are kept on Windows alone and its "not windows" ones
  elsewhere (harness.entries.packs.platform_sections); this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# The security tools here

The Trail of Bits Skills pack's skills are offered to you; pick the ones that fit the task by
their descriptions. The tools they run are installed for you, each a pinned release, on your
PATH:

- **Semgrep** (`semgrep`), **Slither** (`slither`, with `crytic-compile` and `solc-select`),
  **Trailmark** (`trailmark`) and **yara-python** in the `python3` on your PATH.
- **uv** (`uv`, `uvx`): `uv run`, `uv add` and `uv tool install` fetch packages from PyPI.
<!-- not windows -->
- **Clang/LLVM 23** (`clang`, `clang++`, libFuzzer and the sanitizers, `ld.lld`,
  `llvm-symbolizer`, `llvm-profdata`, `llvm-cov`, `clang-tidy`, `lldb`), **CMake**, **Ninja**
  and **GNU Make**; `gcc` and `gdb` where this computer has them.
- **Rust 1.99.1** (`cargo`, `rustc`, `rustfmt`, `cargo-clippy`). There is no rustup: where a
  skill says `cargo +nightly fuzz ...`, run `RUSTC_BOOTSTRAP=1 cargo fuzz ...` (install
  cargo-fuzz with `cargo install cargo-fuzz`).
<!-- /not windows -->
<!-- windows -->
- **Clang/LLVM 23** as llvm-mingw builds it for Windows (`clang`, `clang++`, `ld.lld`,
  `llvm-symbolizer`, `llvm-profdata`, `llvm-cov`, `clang-tidy`, `clang-format`, `lldb`), with
  its own C library (mingw-w64 on UCRT) and libc++, so programs build, link and run with no
  Visual Studio: libFuzzer (`-fsanitize=fuzzer`), AddressSanitizer and UBSan work; there is no
  MSVC, `cl.exe` or Windows SDK. A program you build is `name.exe`. **CMake**, **Ninja** and
  **GNU Make 4.4.1** (`make`). There is no GDB and no Valgrind.
- **Rust 1.99.1** (`cargo`, `rustc`, `rustfmt`, `cargo-clippy`): its windows-gnu toolchain,
  which links with its own MinGW linker. There is no rustup: where a skill says
  `cargo +nightly fuzz ...`, run `RUSTC_BOOTSTRAP=1 cargo fuzz ...` (install cargo-fuzz with
  `cargo install cargo-fuzz`).
- **Shells**: your commands run in PowerShell; `bash` and `sh` (BusyBox's POSIX shell) run a
  skill's shell scripts and `bash -c '...'` lines.
<!-- /windows -->
- **Go 1.27.4**, **Java 25** (`java`, `javac`) with **Maven** (`mvn`), the **.NET 9 SDK**
  (`dotnet`), **Node.js 24** (`node`, `npm`, `npx`), **Ruby 3.4** (`ruby`, `gem`, `bundle`).
- **Foundry** (`forge`, `cast`, `anvil`, `chisel`) and **Echidna** (`echidna`).
- **Lean 4.36** (`lean`, `lake`), **YARA-X** (`yr`), **Valgrind** (`valgrind`, on Linux),
  **apktool** as `java -jar {install}/apktool/apktool.jar`.
<!-- windows -->
- **ProVerif 2.05** (`proverif`, `proveriftotex`), its project's own Windows build (its GTK
  simulator, `proverif_interact`, is not here).
<!-- /windows -->
- **GitHub CLI** (`gh`): it works with your GitHub account when you have connected it in this
  entry's Setup (it reads `GH_TOKEN`); without it, `gh` stops at sign-in.

## How their commands work here

- **Packages and downloads come from the public web** when a skill asks for them (PyPI for
  `uv`, crates.io, npm, the Go module proxy, Maven Central, Solidity compilers for
  solc-select, Semgrep's rule registry, Lean's Mathlib cache). Every connection goes through
  Haskap's one way out and is recorded, and every command is checked first.
<!-- not windows -->
- **AFL++ 5.03c** (on Linux): built from its source when this pack was installed, `afl-fuzz`,
  `afl-clang-fast`, `afl-clang-lto`, `afl-cmin`, `afl-tmin` and the rest on your PATH; its
  binary-only modes (QEMU, Unicorn, Frida) are not built. The sandbox cannot run
  `afl-system-config`, and does not need to: AFL++'s own CPU-frequency and crash-handler checks
  are switched off for you.
- **ProVerif 2.05** (on Linux): `proverif` and `proveriftotex`, built from its source with
  OCaml when this pack was installed (its GTK simulator, `proverif_interact`, is not built).
- **Docker and kind** (Linux): `docker`, `kind` and `podman` are on your PATH, talking to a
  rootless Podman daemon Haskap runs beside this sandbox (`DOCKER_HOST`). `docker build` uses the
  classic builder (no BuildKit), `kind` uses Podman's provider. Images are pulled through
  Haskap's one way out; containers get it as their proxy (`HTTPS_PROXY` is set in them) and have
  no other route out, and they can bind only this run's own folders. The daemon maps one user
  id, so an image's files are all owned by root inside its containers.
<!-- /not windows -->
<!-- windows -->
- **Not on Windows:** AFL++ (no Windows build), Valgrind (none either: constant-time-testing's
  Timecop step), and Docker or kind (Haskap runs no container daemon on Windows): the aflpp,
  atheris, ossfuzz and ruzzy skills are not offered here; devcontainer-setup writes its files
  without trying the container, and Trailmark's and CodeQL's kind steps cannot run.
<!-- /windows -->
- **Not here:** Burp Suite (PortSwigger's own program, not open source: the Burp project parser
  skill's search cannot run without it), and CodeQL (its licence is not open source: it is the catalog's own CodeQL entry, in
  its non-free area). Say which steps you could not run and why, and do the rest.
- Write findings and reports where the task asks; put files the task wants returned in
  `{outputs}`.

## The task
