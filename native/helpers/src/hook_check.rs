// native/helpers/src/hook_check.rs
// Purpose: adapters/_shared/injail/hook_check.py, step for step: one command hook of a skill
//   pack's Claude Code plugin, asked about as it will run (${CLAUDE_PLUGIN_ROOT} filled in) on
//   the run's risk socket unless the same line was allowed before in this session (a mark named
//   by its SHA-256 in $TMPDIR/haskap-hook-checks), then run unchanged by /bin/sh -c with the
//   process's own environment; a refused one exits 2 with the reason.
// Used by: main.rs, for `haskap-helper <injail>/hook_check.py <folder> -- <command>`.

use crate::pyenv::PyEnv;
use crate::pyerr::PyErr;
use crate::pystr::{self, S};
use crate::{process, risk, sha256};
use std::os::unix::ffi::OsStrExt;

// Returns: os.path.join(``a``, ``b``).
fn join(a: &[u32], b: &[u32]) -> S {
    if b.first() == Some(&0x2F) {
        return b.to_vec();
    }
    let mut out = a.to_vec();
    if !out.is_empty() && out.last() != Some(&0x2F) {
        out.push(0x2F);
    }
    out.extend_from_slice(b);
    out
}

// Returns: ``p`` as a path (None for one os functions refuse: they then fail as OSError would
//   be caught here).
fn path(p: &[u32]) -> Option<std::path::PathBuf> {
    let b = pystr::encode_surrogateescape(p).ok()?;
    if b.contains(&0) {
        return None;
    }
    Some(std::path::PathBuf::from(std::ffi::OsStr::from_bytes(&b)))
}

// Returns: os.path.split(``p``).
fn split(p: &[u32]) -> (S, S) {
    let i = p.iter().rposition(|&c| c == 0x2F).map(|i| i + 1).unwrap_or(0);
    let mut h = p[..i].to_vec();
    if !h.is_empty() && h.iter().any(|&c| c != 0x2F) {
        while h.last() == Some(&0x2F) {
            h.pop();
        }
    }
    (h, p[i..].to_vec())
}

// os.makedirs(``name``, ``mode``, exist_ok=True), step for step. Returns: Err(errno) for the
//   OSError it raises (the caller catches it, as the original's try does).
fn makedirs(name: &[u32], mode: u32) -> Result<(), i32> {
    let (mut head, mut tail) = split(name);
    if tail.is_empty() {
        (head, tail) = split(&head);
    }
    if !head.is_empty() && !tail.is_empty()
        && !path(&head).map(|p| std::fs::metadata(p).is_ok()).unwrap_or(false) {
        match makedirs(&head, 0o777) {
            Err(e) if e != libc::EEXIST => return Err(e),
            _ => {}
        }
        if tail == pystr::s(".") {
            return Ok(());
        }
    }
    let Some(p) = path(name) else { return Err(libc::EINVAL) };
    let c = std::ffi::CString::new(p.as_os_str().as_bytes()).expect("no NUL");
    if unsafe { libc::mkdir(c.as_ptr(), mode as libc::mode_t) } == 0 {
        return Ok(());
    }
    let e = crate::pyerr::last_errno();
    if p.is_dir() { Ok(()) } else { Err(e) }
}

// Returns: The exit status when the hook does not run (2), or 1 when it cannot become /bin/sh.
pub fn run(env: &PyEnv, argv: &[S]) -> i32 {
    if argv.len() < 3 || argv[1] != pystr::s("--") {
        env.write_stderr(&pystr::s("hook_check: usage: hook_check.py <folder> -- <command>\n"));
        return 2;
    }
    let command = argv[2].clone();
    let root = env.get_s("CLAUDE_PLUGIN_ROOT").unwrap_or_default();
    let dot = pystr::s(".");
    let shown = pystr::replace(
        &pystr::replace(&command, &pystr::s("${CLAUDE_PLUGIN_ROOT:-.}"),
                        if root.is_empty() { &dot } else { &root }),
        &pystr::s("${CLAUDE_PLUGIN_ROOT}"), &root);
    let tmp = env.get_s("TMPDIR").filter(|t| !t.is_empty()).unwrap_or_else(|| pystr::s("/tmp"));
    let marks = join(&tmp, &pystr::s("haskap-hook-checks"));
    let digest = match pystr::encode_strict(&shown) {
        Ok(b) => sha256::hexdigest(&b),
        Err((start, end)) => process::die(env, &unicode_encode_error(&shown, start, end)),
    };
    let mark = join(&marks, &pystr::s(&digest));
    if !process::isfile(&mark) {
        let (allowed, reason) = match process::getcwd()
            .and_then(|cwd| risk::ask(env, &shown, &cwd, false, risk::TIMEOUT)) {
            Ok((a, r, _)) => (a, r),
            Err(e) => (false, pystr::s(&format!("it could not decide ({})", e.name))),
        };
        if !allowed {
            let mut msg = pystr::s("Haskap's safety check did not allow this plugin hook: ");
            msg.extend(reason);
            msg.push(0x0A);
            env.write_stderr(&msg);
            return 2;
        }
        if makedirs(&marks, 0o700).is_ok() {
            if let Some(p) = path(&mark) {
                let c = std::ffi::CString::new(p.as_os_str().as_bytes()).expect("no NUL");
                let fd = unsafe {
                    libc::open(c.as_ptr(), libc::O_WRONLY | libc::O_CREAT | libc::O_CLOEXEC,
                               0o600 as libc::c_uint)
                };
                if fd >= 0 {
                    unsafe {
                        libc::close(fd);
                    }
                }
            }
        }
    }
    let sh = pystr::s("/bin/sh");
    let err = process::execv(env, &sh, &[sh.clone(), pystr::s("-c"), command]);
    process::die(env, &err)
}

// Returns: The UnicodeEncodeError str.encode() raises for the surrogates ``text`` has at
//   [start, end).
fn unicode_encode_error(text: &[u32], start: usize, end: usize) -> PyErr {
    let message = if end - start == 1 {
        let mut r = S::new();
        pystr::repr(&text[start..end], &mut r);
        format!("'utf-8' codec can't encode character {} in position {start}: surrogates not \
                 allowed", String::from_utf8_lossy(&pystr::encode_stream(&r, "backslashreplace")))
    } else {
        format!("'utf-8' codec can't encode characters in position {start}-{}: surrogates not \
                 allowed", end - 1)
    };
    PyErr::new("UnicodeEncodeError", &message)
}
