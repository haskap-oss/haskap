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

- Run Haskap natively on Windows. Today the Windows app runs Haskap's Linux backend in a local
  Docker engine.
- Add Windows pins to each entry's install section.

## Testing

- Further feature testing across the catalog, on every connection.
- A live end-to-end run on each supported subscription.
- A clean install on a fresh Linux machine.
- A beta test with outside users.
