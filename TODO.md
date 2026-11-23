# To do

## Native macOS support

- Run catalog entries natively on macOS, with a macOS sandbox in place of Linux's. The entry
  broker now starts each entry in a Seatbelt jail as the user (harness/runtime/macos_jail.py);
  still to do: a live check on a Mac of each entry that lists macOS, and a macOS form for what
  is refused there today (entries whose tools read the public web or a provider's own address
  through the jail's own network, a virtual display, a browser, containers, the GPU, the
  exec-time command check).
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

## Testing

- Further feature testing across the catalog, on every connection.
- A live end-to-end run on each supported subscription.
- A clean install on a fresh Linux machine.
- A beta test with outside users.
