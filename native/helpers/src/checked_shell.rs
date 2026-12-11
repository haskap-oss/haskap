// native/helpers/src/checked_shell.rs
// Purpose: adapters/_shared/injail/checked_shell.py, step for step: the command line of a shell
//   invocation (the operand of -c, given as -c, -lc, -cl or with -l apart) is asked about, with
//   the positional arguments after it shell-quoted, on the run's risk socket (risk.rs); an
//   allowed line becomes the real bash with --noprofile --norc, without the variables
//   HASKAP_CLIENT_ONLY names and those that load code (confine.rs), in a Landlock domain of its
//   own; a refused one, or a use of the shell that gives no line, exits 126 saying why (an
//   interactive shell asked for in a terminal says so and waits for Enter, or Ctrl-C).
// Used by: main.rs, for `haskap-helper <injail>/checked_shell.py ARGS...` (the "bash" script
//   host_agents.write_checked_shell writes).

use crate::confine;
use crate::pyenv::PyEnv;
use crate::pyerr::PyErr;
use crate::pystr::{self, S};
use crate::tool_shell::Env;
use crate::{process, risk};

// The real shells an allowed line runs in, the first that exists.
const BASH: [&str; 2] = ["/usr/bin/bash", "/bin/bash"];
// The status a refused line exits with.
const REFUSED: i32 = 126;

// Returns: Where in ``args`` the command line is (the original's line_at), or None.
pub fn line_at(args: &[S]) -> Option<usize> {
    let (mut i, mut command) = (0, false);
    while i < args.len() {
        let a = &args[i];
        if *a == pystr::s("--") {
            i += 1;
            break;
        }
        if a.first() != Some(&0x2D) || *a == pystr::s("-") {
            break;
        }
        if [pystr::s("--login"), pystr::s("--noprofile"), pystr::s("--norc")].contains(a) {
            i += 1;
            continue;
        }
        if a.starts_with(&[0x2D, 0x2D]) || !a[1..].iter().all(|&c| c == 0x6C || c == 0x63) {
            return None;
        }
        command = command || a[1..].contains(&0x63);
        i += 1;
        if command {
            break;
        }
    }
    if !command || i >= args.len() {
        return None;
    }
    Some(i)
}

// Returns: The text the check is asked about (the original's asked_line).
pub fn asked_line(args: &[S], at: usize) -> S {
    let mut out = args[at].clone();
    let rest = &args[at + 1..];
    if !rest.is_empty() {
        out.push(0x20);
        out.extend(pystr::shlex_join(rest));
    }
    out
}

static INTERRUPTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

// Notes a SIGINT (Python's KeyboardInterrupt), so the read it interrupts gives up.
extern "C" fn on_sigint(_: libc::c_int) {
    INTERRUPTED.store(true, std::sync::atomic::Ordering::SeqCst);
}

// Waits for one line on standard input, as sys.stdin.readline() does under the original's
// ``except (OSError, KeyboardInterrupt)``: Ctrl-C or a failed read ends the wait; a line that is
// not UTF-8 under the strict handler ends the process with 1 (the uncaught UnicodeDecodeError).
fn wait_for_enter(env: &PyEnv) {
    unsafe {
        let mut sa: libc::sigaction = std::mem::zeroed();
        sa.sa_sigaction = on_sigint as *const () as usize;
        sa.sa_flags = 0;
        libc::sigaction(libc::SIGINT, &sa, std::ptr::null_mut());
    }
    let mut line = Vec::new();
    let mut buf = [0u8; 8192];
    loop {
        let n = unsafe { libc::read(0, buf.as_mut_ptr() as *mut libc::c_void, buf.len()) };
        if n < 0 {
            if crate::pyerr::last_errno() == libc::EINTR
                && !INTERRUPTED.load(std::sync::atomic::Ordering::SeqCst) {
                continue;
            }
            return;
        }
        if n == 0 {
            break;
        }
        line.extend_from_slice(&buf[..n as usize]);
        if line.contains(&b'\n') {
            break;
        }
    }
    if env.stdio_errors == "strict" && pystr::decode_strict(&line).is_none() {
        process::die(env, &PyErr::new("UnicodeDecodeError", ""));
    }
}

// Returns: The exit status (REFUSED) when the line does not run; an allowed one never returns.
pub fn run(env: &PyEnv, args: &[S]) -> i32 {
    let Some(at) = line_at(args) else {
        env.write_stderr(&pystr::s(
            "Haskap's checked shell runs only a command line given with -c; nothing was run.\n"));
        if args.is_empty() {
            if !env.has_stdin {
                std::process::exit(1);
            }
            if process::isatty(0) && process::isatty(2) {
                env.write_stderr(&pystr::s(
                    "Type each command in the agent's own shell mode instead (a line starting \
                     with !), where it is checked. Press Enter to go back.\n"));
                wait_for_enter(env);
            }
        }
        return REFUSED;
    };
    let line = args[at].clone();
    let asked = asked_line(args, at);
    let cwd = process::getcwd().unwrap_or_else(|e| process::die(env, &e));
    let (allowed, reason, _) = risk::ask(env, &asked, &cwd, false, risk::TIMEOUT)
        .unwrap_or_else(|e| process::die(env, &e));
    if !allowed {
        let mut msg = pystr::s("Haskap's safety check refused this command: ");
        msg.extend(if reason.is_empty() { pystr::s("no reason given") } else { reason });
        msg.push(0x0A);
        env.write_stderr(&msg);
        return REFUSED;
    }
    let Some(bash) = BASH.iter().map(|b| pystr::s(b))
        .find(|b| process::isfile(b) && process::executable(b)) else {
        env.write_stderr(&pystr::s(
            "Haskap's checked shell found no bash to run the command in.\n"));
        return REFUSED;
    };
    let mut e = Env::of(env);
    let hidden: Vec<S> = e.get(&pystr::s("HASKAP_CLIENT_ONLY")).cloned().unwrap_or_default()
        .split(|&c| c == 0x2C).map(pystr::strip).filter(|n| !n.is_empty()).collect();
    e.0.retain(|(k, _)| !hidden.contains(k) && !confine::is_loader_env(k));
    let abi = confine::restrict().unwrap_or(0);
    e.set(pystr::s("HASKAP_CONFINED"), pystr::s(&abi.to_string()));
    let mut argv = vec![bash.clone(), pystr::s("--noprofile"), pystr::s("--norc"), pystr::s("-c"),
                        line];
    argv.extend(args[at + 1..].iter().cloned());
    let err = process::execve(&bash, &argv, &e.0);
    process::die(env, &err)
}
