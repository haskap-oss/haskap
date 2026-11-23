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

- Further feature testing across the catalog, on every connection.
- A live end-to-end run on each supported subscription.
- A clean install on a fresh Linux machine.
- A beta test with outside users.
