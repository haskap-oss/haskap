# To do

## Native macOS support

- [x] Run catalog entries natively on macOS, in a Seatbelt jail in place of Linux's sandbox
  (harness/runtime/macos_jail.py). Documented in docs/macos.md.
- [x] Add a macOS form for what is refused there today (docs/macos.md, "What does not run on a Mac").
- [ ] Optional Linux VM on macOS for the entries the Mac sandbox cannot run. Another agent is building it.
- Add macOS pins where entries and local model runtimes only list Linux today.

## Native Windows support

- Run Haskap natively on Windows. Today the Windows app runs Haskap's Linux backend in a local
  Docker engine.
- Add Windows pins to each entry's install section.

## Testing

- A live end-to-end run on each supported subscription. The commands, and the matrix cells each
  run confirms, are in [docs/live-testing.md](docs/live-testing.md); it needs the owner's
  accounts.
- A beta test with outside users. The guide is [docs/beta-testing.md](docs/beta-testing.md) and
  the issue forms are in `.github/ISSUE_TEMPLATE/`; testers still need inviting.
- Run `tests/entries/test_routes_every_entry.py` (every model-calling entry on every connection,
  offline) on a machine with every entry installed. On 2026-11-23 a fresh container could
  install 24 of 91 entries (its network blocked the rest); all 411 cells that ran passed.
- A clean install of Ubuntu 24.04 (where setup builds its own git) and Debian 13 on a real
  machine. Ubuntu 25.10 passed in a fresh container on 2026-11-23: setup, start, the owner's
  setup page, stop, and `tests/installation`.
