# To do

## Native macOS support

- [x] Run catalog entries natively on macOS, in a Seatbelt jail in place of Linux's sandbox
  (harness/runtime/macos_jail.py). Documented in docs/macos.md.
- [x] Add a macOS form for what is refused there today (docs/macos.md, "What does not run on a Mac").
- [ ] Optional Linux VM on macOS for the entries the Mac sandbox cannot run. Another agent is building it.
- Add macOS pins where entries and local model runtimes only list Linux today.

## Native Windows support

- Run Haskap natively on Windows. Built, not yet run on a real Windows PC: catalog entries run
  in an AppContainer and job object of their own, as the user, built from the same jail
  description as bubblewrap (harness/runtime/windows_jail.py, windows_sandbox.py,
  windows_launch.py), behind readiness checks that refuse every entry until they pass; the
  desktop app has an opt-in native backend (HASKAP_DESKTOP_BACKEND=native-windows), and Docker
  stays its default. Still to do: run `py -3.12 scripts\windows_check.py` on Windows 10 and 11
  (x64 and Arm) and fix what it finds; carry the backend's packages in the Windows installer
  (desktop/electron/stage_runtime.py); a live check of each entry pinned for Windows; then make
  native the default. Refused on Windows today, each with its reason: entries whose tools read
  the public web themselves or need interception, a display, a browser, containers, the GPU,
  a live preview, a login shell, and the exec-time command check.
- Add Windows pins to each entry's install section. Pinned: gitleaks, osv-scanner, vale,
  opencode (x64 and Arm), opengrep, goose, auto-editor (x64). The rest have no Windows build at
  their pinned version, need a Python shim or Linux-only extras, or are refused on Windows.
  Also pinned since (PR #16): ruff, shellcheck, typos, pandoc, syft, trivy.
- Open on Windows, to settle on a real PC: whether a grant's ACL change follows junctions
  out of the granted folder; harness/anthropic anchored.py opens folders with O_DIRECTORY and
  dir_fd at import, so repo copies cannot be made on Windows yet; harness/github/drafts.py
  still locks with fcntl.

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
