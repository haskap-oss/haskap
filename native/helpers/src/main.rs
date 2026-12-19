// native/helpers/src/main.rs
// Purpose: haskap-helper, the native form of Haskap's per-tool-call helpers in an entry's jail,
//   started in place of the system Python: `haskap-helper [-I] <injail>/<name>.py ARGS...` does
//   what `/usr/bin/python3 -I <injail>/<name>.py ARGS...` does, with the same arguments,
//   environment, input, output, exit status and every byte it writes elsewhere, in about a
//   millisecond instead of tens. The Python scripts stay the reference: the binary acts only
//   when the script it was given, and each module that script imports (risk_client.py,
//   unix_client.py, confine.py), is byte for byte the one it was built from (embedded below);
//   otherwise, and for any script it does not implement, it becomes
//   `/usr/bin/python3 -I <script> ARGS...`, so an edited script is never silently out of step.
//   Implemented: pretooluse_hook.py, meter_hook.py, tool_shell.py, checked_shell.py and
//   hook_check.py.
//   `haskap-helper --version` says which Python's tables it carries;
//   `haskap-helper --references` prints the SHA-256 of each embedded script, for Haskap's
//   runners to check the binary against the checkout before choosing it
//   (adapters/_shared/injail/helper_bin.py).
//   The start itself is entry.rs; off Unix (Windows) the program is only a stub.
// Used by: the commands adapters/_shared/injail/helper_bin.py builds (hooks, shell prefixes,
//   checked shells), inside entries' jails. Built from native/helpers (cargo build --release).

#![cfg_attr(unix, no_main)]

#[cfg(unix)]
mod checked_shell;
#[cfg(unix)]
mod confine;
#[cfg(unix)]
mod hook_check;
#[cfg(unix)]
mod json;
#[cfg(unix)]
mod meter;
#[cfg(unix)]
mod pretooluse;
#[cfg(unix)]
mod process;
#[cfg(unix)]
mod pyenv;
#[cfg(unix)]
mod pyerr;
#[cfg(unix)]
mod pyfloat;
#[cfg(unix)]
mod pystr;
#[cfg(unix)]
mod risk;
#[cfg(unix)]
mod sha256;
#[cfg(unix)]
mod sock;
#[cfg(unix)]
mod tables;
#[cfg(unix)]
mod tool_shell;
#[cfg(unix)]
mod entry;

// Off Unix there is nothing to stand in for (Haskap starts no such helper on Windows): the
// program only says so, so that a build of every Cargo project under native/ still builds.
#[cfg(not(unix))]
fn main() {
    eprintln!("haskap-helper runs on Linux and macOS only");
    std::process::exit(2);
}
