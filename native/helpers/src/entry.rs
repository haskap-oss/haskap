// native/helpers/src/entry.rs
// Purpose: haskap-helper's start on Unix (main.rs's header says what it does): which script it
//   was given, whether it may act for it (the script and its imports unchanged), and the
//   helper's run on a thread of its own with Python's stack depth, or the Python original.
// Used by: main.rs (the process's entry, `main`, is here).

use std::ffi::OsString;
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::path::{Path, PathBuf};

// The scripts this binary was built from, which it must find unchanged to act for them.
const REFERENCES: [(&str, &[u8]); 8] = [
    ("pretooluse_hook.py", include_bytes!("../../../adapters/_shared/injail/pretooluse_hook.py")),
    ("risk_client.py", include_bytes!("../../../adapters/_shared/injail/risk_client.py")),
    ("meter_hook.py", include_bytes!("../../../adapters/_shared/injail/meter_hook.py")),
    ("tool_shell.py", include_bytes!("../../../adapters/_shared/injail/tool_shell.py")),
    ("confine.py", include_bytes!("../../../adapters/_shared/injail/confine.py")),
    ("checked_shell.py", include_bytes!("../../../adapters/_shared/injail/checked_shell.py")),
    ("hook_check.py", include_bytes!("../../../adapters/_shared/injail/hook_check.py")),
    ("unix_client.py", include_bytes!("../../../adapters/_shared/injail/unix_client.py")),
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
        && name != "checked_shell.py" && name != "hook_check.py" {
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
        _ => false,
    }
}

// Becomes the Python original: `/usr/bin/python3 -I <script> ARGS...`, with the environment
// and signals this process started with.
fn become_python(script: &[u8], args: &[Vec<u8>]) -> ! {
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
    let work = std::sync::Arc::new(move || match name.as_str() {
        "pretooluse_hook.py" => crate::pretooluse::run(&env),
        "meter_hook.py" => crate::meter::run(&env, &argv),
        "tool_shell.py" => crate::tool_shell::run(&env, &argv),
        "checked_shell.py" => crate::checked_shell::run(&env, &argv),
        _ => crate::hook_check::run(&env, &argv),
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
