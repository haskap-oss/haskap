// native/helpers/src/process.rs
// Purpose: The os functions the exec helpers' originals call, with Python's checks and errors:
//   os.execve (its argument checks first: argv[0] not empty, no empty variable name, then the
//   OSError naming the path), os.execv (the process's own environment, an OSError without the
//   path), os.path.isfile, os.access(X_OK), os.getcwd, isatty, and the traceback's last line an
//   uncaught exception ends the process with (exit 1).
// Used by: tool_shell.rs, checked_shell.rs, hook_check.rs.

use crate::pyenv::PyEnv;
use crate::pyerr::{last_errno, oserror, PyErr, PyResult};
use crate::pystr::{self, S};
use std::ffi::CString;
use std::os::unix::ffi::OsStrExt;

// Returns: ``text`` as a C string for a system call (os.fsencode). Errors: ValueError for an
//   embedded NUL, UnicodeEncodeError for a surrogate it cannot encode.
pub fn cstr(text: &[u32]) -> PyResult<CString> {
    let b = pystr::encode_surrogateescape(text)
        .map_err(|_| PyErr::new("UnicodeEncodeError", ""))?;
    CString::new(b).map_err(|_| PyErr::new("ValueError", "embedded null byte"))
}

// Returns: os.path.isfile(``p``).
pub fn isfile(p: &[u32]) -> bool {
    match pystr::encode_surrogateescape(p) {
        Ok(b) if !b.contains(&0) => std::fs::metadata(std::ffi::OsStr::from_bytes(&b))
            .map(|m| m.is_file()).unwrap_or(false),
        _ => false,
    }
}

// Returns: os.access(``p``, os.X_OK).
pub fn executable(p: &[u32]) -> bool {
    match cstr(p) {
        Ok(c) => unsafe { libc::access(c.as_ptr(), libc::X_OK) == 0 },
        Err(_) => false,
    }
}

// Returns: os.getcwd() as a Python str. Errors: the OSError it raises (a deleted folder).
pub fn getcwd() -> PyResult<S> {
    let mut buf = vec![0u8; 4096];
    loop {
        let p = unsafe { libc::getcwd(buf.as_mut_ptr() as *mut libc::c_char, buf.len()) };
        if !p.is_null() {
            let n = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
            return Ok(pystr::decode_surrogateescape(&buf[..n]));
        }
        let e = last_errno();
        if e == libc::ERANGE {
            let len = buf.len() * 2;
            buf.resize(len, 0);
            continue;
        }
        return Err(oserror(e, None));
    }
}

// Returns: Whether descriptor ``fd`` is a terminal.
pub fn isatty(fd: i32) -> bool {
    unsafe { libc::isatty(fd) == 1 }
}

// Returns: The NULL-terminated pointer array of ``items``.
fn ptrs(items: &[CString]) -> Vec<*const libc::c_char> {
    let mut v: Vec<*const libc::c_char> = items.iter().map(|c| c.as_ptr()).collect();
    v.push(std::ptr::null());
    v
}

// Becomes ``path`` with ``argv`` and environment ``env`` (os.execve). Returns: the exception
//   Python raises instead (its checks, or the OSError naming ``path``).
pub fn execve(path: &[u32], argv: &[S], env: &[(S, S)]) -> PyErr {
    let run = || -> PyResult<PyErr> {
        let cpath = cstr(path)?;
        if argv.is_empty() {
            return Err(PyErr::new("ValueError", "execve: argv must not be empty"));
        }
        let cargs = argv.iter().map(|a| cstr(a)).collect::<PyResult<Vec<_>>>()?;
        if cargs[0].as_bytes().is_empty() {
            return Err(PyErr::new("ValueError", "execve: argv first element cannot be empty"));
        }
        let mut cenv = Vec::with_capacity(env.len());
        for (k, v) in env {
            let key = cstr(k)?;
            if key.as_bytes().is_empty() || key.as_bytes()[1..].contains(&b'=') {
                return Err(PyErr::new("ValueError", "illegal environment variable name"));
            }
            let val = cstr(v)?;
            let mut entry = key.into_bytes();
            entry.push(b'=');
            entry.extend_from_slice(val.as_bytes());
            cenv.push(CString::new(entry).expect("no NUL in either part"));
        }
        let (a, e) = (ptrs(&cargs), ptrs(&cenv));
        unsafe {
            libc::execve(cpath.as_ptr(), a.as_ptr(), e.as_ptr());
        }
        let mut name = S::new();
        pystr::repr(path, &mut name);
        Ok(oserror(last_errno(), Some(&String::from_utf8_lossy(
            &pystr::encode_stream(&name, "backslashreplace")))))
    };
    match run() {
        Ok(e) | Err(e) => e,
    }
}

// Becomes ``path`` with ``argv`` and the process's own environment as Python left it
// (os.execv: Python's coerced C environment, duplicates and all). Returns: the exception
// Python raises instead (an OSError without the path).
pub fn execv(env: &PyEnv, path: &[u32], argv: &[S]) -> PyErr {
    let run = || -> PyResult<PyErr> {
        let cpath = cstr(path)?;
        let cargs = argv.iter().map(|a| cstr(a)).collect::<PyResult<Vec<_>>>()?;
        if cargs.is_empty() || cargs[0].as_bytes().is_empty() {
            return Err(PyErr::new("ValueError", "execv() arg 2 first element cannot be empty"));
        }
        let cenv: Vec<CString> = env.raw.iter()
            .map(|e| CString::new(e.clone()).expect("an environment entry has no NUL"))
            .collect();
        let (a, e) = (ptrs(&cargs), ptrs(&cenv));
        unsafe {
            libc::execve(cpath.as_ptr(), a.as_ptr(), e.as_ptr());
        }
        Ok(oserror(last_errno(), None))
    };
    match run() {
        Ok(e) | Err(e) => e,
    }
}

// Ends the process as Python does on uncaught exception ``e``: the traceback's last line on
// stderr (where there is one; the frames before it are not reproduced), exit status 1.
pub fn die(env: &PyEnv, e: &PyErr) -> ! {
    let mut line = pystr::s(&e.traceback_line());
    line.push(0x0A);
    env.stderr_s(&line);
    std::process::exit(1)
}
