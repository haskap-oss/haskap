<!-- adapters/rust_anything_adapter/brief.md
Purpose: What the Rust Anything pack's host is told before the task: the tools this sandbox gives
  it, who decides what its skill asks a person, and how its steps work here. {install} and
  {outputs} are filled in per run; this comment is left out.
Used by: harness.entries.packs.brief (manifest pack.brief). -->
# Porting to Rust here

The `rust-anything` skill is offered to you with its own MCP server (`rust-anything`, every tool)
and the same program as a command. Read the skill first and follow it. You are the agent that
writes the Rust: never pass `--agent` to `go`.

## Installed for you

Pinned releases on your PATH, with nothing to set up:

- **Rust 1.99.1** (`cargo`, `rustc`, `rustfmt`, `cargo clippy`) with the WebAssembly target and
  `wasm-bindgen` 0.2.130. There is no rustup, so `rust-anything doctor` reports
  `wasm32-unknown-unknown` and the Android targets as missing when they are there: build anyway.
  If a new crate locks another `wasm-bindgen`, run
  `cargo update -p wasm-bindgen --precise 0.2.130` in it.
- **The languages it ports from**: Node.js 24, `python3` 3.12 with pytest and `uv`, Go 1.27,
  Ruby 3.4, Java 25, Kotlin 2.5, .NET 9, PowerShell 7.7; on Linux also PHP 8.6 with FFI and a C
  and C++ compiler (`cc`, `c++`: Zig's Clang). On a Mac the C compiler and Swift are Apple's
  Command Line Tools, and PHP is the person's own if they have it.
- **Swift 6.4** on Linux, when the person agreed to its download: `swiftc` says so if it is not
  here. Port the rest, and say in your report that Swift needs that download.
- **Android** (`build --profile android`): works when the person installed the Android Skills entry
  (`ANDROID_NDK_HOME` is set then). There is no device here, so `record --profile android` cannot
  run.

Crates and the project's own packages (npm, PyPI, Go modules, Maven Central, RubyGems, NuGet) come
from the public web through Haskap's one way out: every connection is recorded and every command is
checked first. Never install rustup or another toolchain.

## What the skill asks a person

Nobody answers questions in the middle of this run. The person approved this step's plan, and they
review the change at the end. So where the skill says to wait for the user:

- **The plan, the units and their order**: take them from the task. If the task names no unit,
  choose with `analyze` (and `profile` when speed is the goal), start with the first ready unit, and
  say what you chose and why.
- **The end state** (`bridge --end-state`): the one the task implies. When it says to keep the
  original as the source (someone goes on writing Python and ships the Rust), use `bindings`, and
  never edit or delete the original. When it says to replace it, use `replace`, and still leave
  deleting the original to the person. When it says neither, use `scaffold`.
- **Going past a check** (`force`, every `accept_*`, `--allow-dropped`, waiving or attesting an
  obligation): never your decision. Leave that unit unfinished and say in your report what the person
  has to decide, with the exact numbers.
- **A new app's spec and cases** (`new`): write them from the task, and list them in your report for
  the person to check.

## Working on a project again

When the working copy already has ported crates (`rust/*/rust-anything.json`), do not port them
again. Run `drift` and `map` first: record and port only the units whose original changed since,
then `gate` each of them. If nothing changed, say so and change nothing.

## Done means

- A unit is done only when `gate` passes in this run. Report every unit with its result: ported and
  passed, started but not passing (with the cases that differ), or left in the original language
  and why.
- `gate` compares the port with recorded cases. Say that, and never that the two are proved equal.
- Commit the crate with its recording (`cases.jsonl`), as the skill says, so the next run can check
  it. Leave out build output (`target/`).
- Put a report the task asks for, and `report/REPORT.md` when you made one, in {outputs}.
