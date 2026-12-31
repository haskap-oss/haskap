// harness/platform/shared/sandbox-helpers/src/main.rs
// Purpose: haskap-helper, the native form of Haskap's per-tool-call helpers in an entry's jail,
//   started in place of the system Python: `haskap-helper [-I] <injail>/<name>.py ARGS...` does
//   what `/usr/bin/python3 -I <injail>/<name>.py ARGS...` does, with the same arguments,
//   environment, input, output, exit status and every byte it writes elsewhere, in about a
//   millisecond instead of tens. The Python scripts stay the reference: the binary acts only
//   when the script it was given, and each module that script imports (risk_client.py,
//   unix_client.py, confine.py), is byte for byte the one it was built from (embedded below);
//   otherwise, and for any script it does not implement, it becomes
//   `/usr/bin/python3 -I <script> ARGS...`, so an edited script is never silently out of step.
//   Implemented: pretooluse_hook.py,
//   meter_hook.py, tool_shell.py, checked_shell.py and hook_check.py; and, on Linux, the relays
//   a jail starts behind: harness/platform/linux/netjail.py (the network a transparent way out's jail
//   is given, before bubblewrap), harness/platform/linux/netjail_forward.py (that way out's relay),
//   harness/subscription/claude_forward.py (every other jail's way out),
//   harness/runtime/env_exec.py (a jail's program given its environment from a descriptor),
//   way_out_relay.py (an agent container's way out on Haskap's container daemon),
//   preview_bridge.py (a live preview's, or webhooks') and target_forward.py (a target app's),
//   each `haskap-helper <dir>/<name>.py ARGS` (netjail_forward.rs, preview_bridge.rs,
//   target_forward.rs, sharing relay.rs); and, on Linux, the hooks that run a working copy's own
//   agent hooks: project_hook.py, claude_project_hook.py and copilot_project_hook.py
//   (project_hook.rs, claude_project_hook.rs, copilot_project_hook.rs, sharing hook_answer.rs);
//   on Linux, what each shell line of Claude Code's own runs goes through
//   (adapters/claude_code_adapter/shim/claude_shell.py: claude_shell.rs);
//   and, on Linux, what waits in front of haskap_web_mcp.py and haskap_ask_mcp.py until a tool of
//   theirs is called (mcp_front.rs).
//   `haskap-helper --version` says which Python's tables it carries;
//   `haskap-helper --references` prints the SHA-256 of each embedded script, for Haskap's
//   runners to check the binary against the checkout before choosing it
//   (adapters/_shared/injail/helper_bin.py).
//   The start itself is entry.rs; off Unix (Windows) the program is only a stub.
// Used by: the commands adapters/_shared/injail/helper_bin.py builds (hooks, shell prefixes,
//   checked shells), and harness.runtime.jail (the transparent way out's relay), inside entries'
//   jails. Built from harness/platform/shared/sandbox-helpers (cargo build --release).

// (A test build keeps Rust's own entry, which runs the tests.)
#![cfg_attr(all(unix, not(test)), no_main)]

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
#[cfg(target_os = "linux")]
mod netjail;
#[cfg(target_os = "linux")]
mod netjail_forward;
#[cfg(target_os = "linux")]
mod claude_forward;
#[cfg(target_os = "linux")]
mod claude_project_hook;
#[cfg(target_os = "linux")]
mod claude_shell;
#[cfg(target_os = "linux")]
mod copilot_project_hook;
#[cfg(target_os = "linux")]
mod env_exec;
#[cfg(target_os = "linux")]
mod env_fd;
#[cfg(target_os = "linux")]
mod hook_answer;
#[cfg(target_os = "linux")]
mod mcp_front;
#[cfg(target_os = "linux")]
mod mcp_tools;
#[cfg(target_os = "linux")]
mod preview_bridge;
#[cfg(target_os = "linux")]
mod project_hook;
#[cfg(target_os = "linux")]
mod relay;
#[cfg(target_os = "linux")]
mod target_forward;
#[cfg(target_os = "linux")]
mod way_out_relay;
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
// program only says so, so that a build of every Cargo project in harness/platform/ still builds.
#[cfg(not(unix))]
fn main() {
    eprintln!("haskap-helper runs on Linux and macOS only");
    std::process::exit(2);
}
