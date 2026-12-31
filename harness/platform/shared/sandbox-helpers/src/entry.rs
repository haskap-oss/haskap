// harness/platform/shared/sandbox-helpers/src/entry.rs
// Purpose: haskap-helper's start on Unix (main.rs's header says what it does): which script it
//   was given, whether it may act for it (the script and its imports unchanged), and the
//   helper's run on a thread of its own with Python's stack depth, or the Python original.
// Used by: main.rs (the process's entry, `main`, is here).

use std::ffi::OsString;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};

// The scripts this binary was built from, which it must find unchanged to act for them.
const REFERENCES: [(&str, &[u8]); 21] = [
    ("pretooluse_hook.py", include_bytes!("../../../../../adapters/_shared/injail/pretooluse_hook.py")),
    ("risk_client.py", include_bytes!("../../../../../adapters/_shared/injail/risk_client.py")),
    ("meter_hook.py", include_bytes!("../../../../../adapters/_shared/injail/meter_hook.py")),
    ("tool_shell.py", include_bytes!("../../../../../adapters/_shared/injail/tool_shell.py")),
    ("confine.py", include_bytes!("../../../../../adapters/_shared/injail/confine.py")),
    ("checked_shell.py", include_bytes!("../../../../../adapters/_shared/injail/checked_shell.py")),
    ("hook_check.py", include_bytes!("../../../../../adapters/_shared/injail/hook_check.py")),
    ("unix_client.py", include_bytes!("../../../../../adapters/_shared/injail/unix_client.py")),
    ("netjail_forward.py", include_bytes!("../../../../../harness/platform/linux/netjail_forward.py")),
    ("netjail.py", include_bytes!("../../../../../harness/platform/linux/netjail.py")),
    ("claude_forward.py", include_bytes!("../../../../../harness/subscription/claude_forward.py")),
    ("env_exec.py", include_bytes!("../../../../../harness/runtime/env_exec.py")),
    ("way_out_relay.py", include_bytes!("../../../../../adapters/_shared/injail/way_out_relay.py")),
    ("preview_bridge.py", include_bytes!("../../../../../adapters/_shared/injail/preview_bridge.py")),
    ("target_forward.py", include_bytes!("../../../../../adapters/_shared/injail/target_forward.py")),
    ("project_hook.py", include_bytes!("../../../../../adapters/_shared/injail/project_hook.py")),
    ("claude_project_hook.py", include_bytes!("../../../../../adapters/_shared/injail/claude_project_hook.py")),
    ("copilot_project_hook.py", include_bytes!("../../../../../adapters/_shared/injail/copilot_project_hook.py")),
    ("claude_shell.py", include_bytes!("../../../../../adapters/claude_code_adapter/shim/claude_shell.py")),
    ("haskap_web_mcp.py", include_bytes!("../../../../../adapters/_shared/injail/haskap_web_mcp.py")),
    ("haskap_ask_mcp.py", include_bytes!("../../../../../adapters/_shared/injail/haskap_ask_mcp.py")),
];
// The Python the scripts are run by when this binary does not act for them.
const PYTHON: &str = "/usr/bin/python3";
// The stack the helpers run on: json.loads reaches about 58,000 levels of nesting before
// Python's RecursionError, and so must this parser.
const STACK: usize = 256 << 20;

// Returns: The embedded copy of script ``name``.
fn reference(name: &str) -> &'static [u8] {
    REFERENCES.iter().find(|(n, _)| *n == name).map(|(_, b)| *b).expect("a known script")
}

// Returns: Whether the file at ``path`` is exactly the embedded ``name`` (and, for a module,
//   not shadowed by a package of that name beside it, which Python would import instead).
fn unchanged(path: &Path, name: &str) -> bool {
    if name != "pretooluse_hook.py" && name != "meter_hook.py" && name != "tool_shell.py"
        && name != "checked_shell.py" && name != "hook_check.py" && name != "netjail_forward.py"
        && name != "preview_bridge.py" && name != "target_forward.py" && name != "netjail.py"
        && name != "claude_forward.py" && name != "env_exec.py" && name != "way_out_relay.py"
        && name != "claude_shell.py" && !name.ends_with("_mcp.py") && !PROJECT_HOOKS.contains(&name) {
        let package = path.with_extension("");
        if package.join("__init__.py").exists() {
            return false;
        }
    }
    std::fs::read(path).map(|b| b == reference(name)).unwrap_or(false)
}

// Returns: os.path.dirname(os.path.abspath(``script``)): the folder its own imports come from,
//   ".." resolved by name as Python's normpath resolves it.
fn script_dir(script: &[u8]) -> PathBuf {
    let mut full = Vec::new();
    if script.first() != Some(&b'/') {
        if let Ok(cwd) = std::env::current_dir() {
            full.extend_from_slice(cwd.as_os_str().as_bytes());
            full.push(b'/');
        }
    }
    full.extend_from_slice(script);
    let lead = if full.starts_with(b"//") && !full.starts_with(b"///") { 2 } else { 1 };
    let mut parts: Vec<&[u8]> = Vec::new();
    for p in full.split(|&b| b == b'/') {
        if p.is_empty() || p == b"." {
            continue;
        }
        if p == b".." {
            parts.pop();
            continue;
        }
        parts.push(p);
    }
    parts.pop();
    let mut out = b"/".repeat(lead);
    out.extend_from_slice(&parts.join(&b'/'));
    PathBuf::from(OsString::from_vec(out))
}

// Returns: Whether this binary may act for script ``name`` given ``args`` (see the header).
fn may_act(name: &str, script: &[u8], args: &[Vec<u8>]) -> bool {
    let path = Path::new(std::ffi::OsStr::from_bytes(script));
    if !unchanged(path, name) {
        return false;
    }
    let here = script_dir(script);
    match name {
        "pretooluse_hook.py" => {
            let folder = match args.first() {
                Some(f) => PathBuf::from(OsString::from_vec(f.clone())),
                None => here.clone(),
            };
            // (It imports unix_client.py from beside itself, before the folder's risk_client.)
            unchanged(&folder.join("risk_client.py"), "risk_client.py")
                && unchanged(&here.join("unix_client.py"), "unix_client.py")
        }
        "meter_hook.py" => unchanged(&here.join("unix_client.py"), "unix_client.py"),
        "tool_shell.py" => unchanged(&here.join("confine.py"), "confine.py"),
        "checked_shell.py" => unchanged(&here.join("confine.py"), "confine.py")
            && unchanged(&here.join("risk_client.py"), "risk_client.py")
            && unchanged(&here.join("unix_client.py"), "unix_client.py"),
        "hook_check.py" => match args.first() {
            Some(f) if args.len() >= 3 => {
                let folder = PathBuf::from(OsString::from_vec(f.clone()));
                unchanged(&folder.join("risk_client.py"), "risk_client.py")
                    && unchanged(&folder.join("unix_client.py"), "unix_client.py")
            }
            // (Its usage error comes before any import.)
            _ => true,
        },
        // (Everything it does ends in the tool shell of the folder it is given.)
        "claude_shell.py" => cfg!(target_os = "linux") && args.len() >= 2 && {
            let mut shell = args[0].clone();
            shell.extend_from_slice(b"/tool_shell.py");
            let folder = script_dir(&shell);
            ["tool_shell.py", "confine.py", "unix_client.py"].iter()
                .all(|n| unchanged(&folder.join(n), n))
        },
        "netjail_forward.py" | "preview_bridge.py" | "target_forward.py" | "netjail.py"
        | "claude_forward.py" | "env_exec.py" | "way_out_relay.py" => {
            relay_takes(name, args)
        }
        // (What a tool of theirs needs beside them, the Python reads when it is started for it.)
        "haskap_web_mcp.py" | "haskap_ask_mcp.py" => mcp_takes(name, args),
        // (risk_client.py imports unix_client.py from beside itself.)
        h if PROJECT_HOOKS.contains(&h) => {
            unchanged(&here.join("risk_client.py"), "risk_client.py")
                && unchanged(&here.join("unix_client.py"), "unix_client.py")
                && hook_takes(name, args)
        }
        _ => false,
    }
}

// Returns: Whether this binary waits in front of MCP server ``name`` started with ``args``
//   (mcp_front.rs): Linux only.
#[cfg(target_os = "linux")]
fn mcp_takes(name: &str, args: &[Vec<u8>]) -> bool {
    crate::mcp_front::takes(name, args)
}

#[cfg(not(target_os = "linux"))]
fn mcp_takes(_name: &str, _args: &[Vec<u8>]) -> bool {
    false
}

// The project hooks this binary acts for (on Linux).
const PROJECT_HOOKS: [&str; 3] = ["project_hook.py", "claude_project_hook.py", "copilot_project_hook.py"];

// Returns: Whether project hook ``name`` (project_hook.rs, claude_project_hook.rs,
//   copilot_project_hook.rs) takes ``args`` itself: Linux only, and only with standard input,
//   output and error open (the Python's hooks end otherwise in ways not modelled here).
#[cfg(target_os = "linux")]
fn hook_takes(name: &str, args: &[Vec<u8>]) -> bool {
    if (0..3).any(|fd| unsafe { libc::fcntl(fd, libc::F_GETFD) } < 0) {
        return false;
    }
    let text: Vec<crate::pystr::S> = args.iter().map(|a| crate::pystr::decode_surrogateescape(a)).collect();
    match name {
        "project_hook.py" => crate::project_hook::takes(args),
        "claude_project_hook.py" => crate::claude_project_hook::takes(&text),
        _ => crate::copilot_project_hook::takes(&text),
    }
}

#[cfg(not(target_os = "linux"))]
fn hook_takes(_name: &str, _args: &[Vec<u8>]) -> bool {
    false
}

// Returns: Whether relay ``name`` (netjail_forward.rs, preview_bridge.rs, target_forward.rs,
//   claude_forward.rs), the jail's network launcher (netjail.rs) or its environment's starter
//   (env_exec.rs) takes ``args`` itself: Linux only.
#[cfg(target_os = "linux")]
fn relay_takes(name: &str, args: &[Vec<u8>]) -> bool {
    match name {
        "netjail_forward.py" => crate::netjail_forward::takes(args),
        "netjail.py" => crate::netjail::takes(args),
        "claude_forward.py" => crate::claude_forward::takes(args),
        "env_exec.py" => crate::env_exec::takes(args),
        "way_out_relay.py" => crate::way_out_relay::takes(args),
        "preview_bridge.py" => crate::preview_bridge::takes(args),
        _ => crate::target_forward::takes(args),
    }
}

#[cfg(not(target_os = "linux"))]
fn relay_takes(_name: &str, _args: &[Vec<u8>]) -> bool {
    false
}

// Becomes the Python original: `/usr/bin/python3 -I <script> ARGS...`, with the environment
// and signals this process started with.
pub(crate) fn become_python(script: &[u8], args: &[Vec<u8>]) -> ! {
    let mut argv: Vec<std::ffi::CString> = vec![
        std::ffi::CString::new(PYTHON).unwrap(), std::ffi::CString::new("-I").unwrap()];
    for a in std::iter::once(script).chain(args.iter().map(|a| a.as_slice())) {
        argv.push(std::ffi::CString::new(a.to_vec()).expect("an argument has no NUL"));
    }
    let mut ptrs: Vec<*const libc::c_char> = argv.iter().map(|c| c.as_ptr()).collect();
    ptrs.push(std::ptr::null());
    unsafe {
        libc::execv(argv[0].as_ptr(), ptrs.as_ptr());
    }
    let e = std::io::Error::last_os_error();
    crate::pyenv::write_all(2, format!("haskap-helper: cannot start {PYTHON}: {e}\n").as_bytes());
    std::process::exit(2)
}

// Prints each embedded script's name and SHA-256, one per line.
fn print_references() -> ! {
    for (name, bytes) in REFERENCES {
        crate::pyenv::write_all(1, format!("{name} {}\n", crate::sha256::hexdigest(bytes)).as_bytes());
    }
    std::process::exit(0)
}

// The process's entry, as C's (no Rust runtime start: it would reopen a closed standard input,
// output or error on /dev/null, which Python sees as closed, and set signals of its own).
#[cfg(not(test))]
#[no_mangle]
pub extern "C" fn main(argc: libc::c_int, argv: *const *const libc::c_char) -> libc::c_int {
    let raw: Vec<Vec<u8>> = (0..argc.max(0) as usize)
        .map(|n| unsafe { std::ffi::CStr::from_ptr(*argv.add(n)) }.to_bytes().to_vec())
        .collect();
    let mut i = 1;
    if raw.get(1).map(|a| a.as_slice()) == Some(b"--references") && raw.len() == 2 {
        print_references();
    }
    if raw.get(1).map(|a| a.as_slice()) == Some(b"--version") && raw.len() == 2 {
        crate::pyenv::write_all(1, format!("haskap-helper {} (Unicode and errno tables of Python {})\n",
                                    env!("CARGO_PKG_VERSION"), crate::tables::PYTHON_VERSION).as_bytes());
        std::process::exit(0);
    }
    if raw.get(1).map(|a| a.as_slice()) == Some(b"-I") {
        i = 2;
    }
    let Some(script) = raw.get(i).cloned() else {
        crate::pyenv::write_all(2, b"usage: haskap-helper [-I] <injail>/<helper>.py [args...]\n");
        std::process::exit(2)
    };
    let args: Vec<Vec<u8>> = raw[i + 1..].to_vec();
    let name = String::from_utf8_lossy(Path::new(std::ffi::OsStr::from_bytes(&script))
        .file_name().map(|n| n.as_bytes()).unwrap_or(b"")).into_owned();
    if !may_act(&name, &script, &args) {
        become_python(&script, &args);
    }
    // A relay forks and serves for the jail's life, and the network launcher makes a user
    // namespace (which a process of more than one thread may not): each starts on this, the
    // process's own thread, before any other is made.
    #[cfg(target_os = "linux")]
    match name.as_str() {
        "netjail_forward.py" => crate::netjail_forward::run(&script, &args),
        "netjail.py" => crate::netjail::run_netjail(&args),
        "claude_forward.py" => crate::claude_forward::run(&script, &args),
        "env_exec.py" => crate::env_exec::run(&script, &args),
        "way_out_relay.py" => crate::way_out_relay::run(&args),
        "preview_bridge.py" => crate::preview_bridge::run(&args),
        "target_forward.py" => crate::target_forward::run(&args),
        "haskap_web_mcp.py" | "haskap_ask_mcp.py" => crate::mcp_front::run(&script, &name, &args),
        _ => {}
    }
    // A failure of this binary itself fails closed, as each original's own failures do: the
    // hook blocks (2), the meter changes nothing (0), the others run nothing (1).
    let failed = match name.as_str() {
        "pretooluse_hook.py" => 2,
        "meter_hook.py" => 0,
        _ => 1,
    };
    let hook = name == "pretooluse_hook.py";
    std::panic::set_hook(Box::new(move |_| {
        if hook {
            crate::pyenv::write_all(2, b"Haskap's safety check could not decide (an internal error \
                                  of haskap-helper); not run.\n");
        }
        std::process::exit(failed);
    }));
    let env = crate::pyenv::start();
    let argv: Vec<crate::pystr::S> = args.iter().map(|a| crate::pystr::decode_surrogateescape(a)).collect();
    let (raw_script, raw_args) = (script.clone(), args.clone());
    let work = std::sync::Arc::new(move || match name.as_str() {
        "pretooluse_hook.py" => crate::pretooluse::run(&env),
        "meter_hook.py" => crate::meter::run(&env, &argv),
        "tool_shell.py" => crate::tool_shell::run(&env, &argv),
        "checked_shell.py" => crate::checked_shell::run(&env, &argv),
        #[cfg(target_os = "linux")]
        "claude_shell.py" => crate::claude_shell::run(&env, &raw_script, &raw_args, &argv),
        #[cfg(target_os = "linux")]
        "project_hook.py" => crate::project_hook::run(&env, &raw_script, &raw_args),
        #[cfg(target_os = "linux")]
        "claude_project_hook.py" => crate::claude_project_hook::run(&env, &argv),
        #[cfg(target_os = "linux")]
        "copilot_project_hook.py" => crate::copilot_project_hook::run(&env, &argv),
        _ => {
            let _ = (&raw_script, &raw_args);
            crate::hook_check::run(&env, &argv)
        }
    });
    let on_thread = work.clone();
    match std::thread::Builder::new().stack_size(STACK).spawn(move || on_thread()) {
        Ok(worker) => {
            // Signals go to the helper's thread (a Ctrl-C must interrupt its read, as Python's
            // would).
            unsafe {
                let mut all: libc::sigset_t = std::mem::zeroed();
                libc::sigfillset(&mut all);
                libc::pthread_sigmask(libc::SIG_BLOCK, &all, std::ptr::null_mut());
            }
            std::process::exit(worker.join().unwrap_or(failed))
        }
        Err(_) => {
            // No room for that stack: on this one, nesting limited to what it holds.
            crate::json::shallow();
            std::process::exit(work())
        }
    }
}
