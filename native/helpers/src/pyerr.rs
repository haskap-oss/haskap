// native/helpers/src/pyerr.rs
// Purpose: The Python exceptions the helpers' originals can raise, by the type name their output
//   shows (``type(exc).__name__``) and the message the last line of a traceback carries, with
//   the two families their ``except`` clauses catch (OSError's and ValueError's), and the
//   OSError subclass Python raises for each errno.
// Used by: every module of native/helpers that can fail as Python would.

use crate::tables;

// One raised exception.
#[derive(Clone, Debug)]
pub struct PyErr {
    pub name: &'static str,
    pub message: String,
}

pub type PyResult<T> = Result<T, PyErr>;

impl PyErr {
    // Returns: An exception of type ``name`` saying ``message``.
    pub fn new(name: &'static str, message: &str) -> PyErr {
        PyErr { name, message: message.to_string() }
    }

    // Returns: Whether ``except OSError`` catches it.
    pub fn is_oserror(&self) -> bool {
        matches!(self.name, "OSError" | "BlockingIOError" | "ChildProcessError"
            | "BrokenPipeError" | "ConnectionAbortedError" | "ConnectionRefusedError"
            | "ConnectionResetError" | "FileExistsError" | "FileNotFoundError"
            | "IsADirectoryError" | "NotADirectoryError" | "InterruptedError"
            | "PermissionError" | "ProcessLookupError" | "TimeoutError")
    }

    // Returns: Whether ``except ValueError`` catches it.
    pub fn is_valueerror(&self) -> bool {
        matches!(self.name, "ValueError" | "JSONDecodeError" | "UnicodeDecodeError"
            | "UnicodeEncodeError")
    }

    // Returns: The last line of the traceback Python prints for it uncaught.
    pub fn traceback_line(&self) -> String {
        if self.message.is_empty() {
            self.name.to_string()
        } else {
            format!("{}: {}", self.name, self.message)
        }
    }
}

// Returns: The OSError subclass Python raises for ``errno`` (PEP 3151's mapping).
pub fn oserror_name(errno: i32) -> &'static str {
    match errno {
        libc::EAGAIN | libc::EALREADY | libc::EINPROGRESS => "BlockingIOError",
        libc::ECHILD => "ChildProcessError",
        libc::EPIPE | libc::ESHUTDOWN => "BrokenPipeError",
        libc::ECONNABORTED => "ConnectionAbortedError",
        libc::ECONNREFUSED => "ConnectionRefusedError",
        libc::ECONNRESET => "ConnectionResetError",
        libc::EEXIST => "FileExistsError",
        libc::ENOENT => "FileNotFoundError",
        libc::EISDIR => "IsADirectoryError",
        libc::ENOTDIR => "NotADirectoryError",
        libc::EINTR => "InterruptedError",
        libc::EACCES | libc::EPERM => "PermissionError",
        libc::ESRCH => "ProcessLookupError",
        libc::ETIMEDOUT => "TimeoutError",
        _ => "OSError",
    }
}

// Returns: os.strerror(``errno``) as the Python the helpers are checked against writes it (on
//   Linux glibc's text, from the table: a static binary's own C library words some differently).
#[cfg(target_os = "linux")]
pub fn strerror(errno: i32) -> String {
    tables::STRERROR.get(errno as usize).map(|s| s.to_string())
        .unwrap_or_else(|| format!("Unknown error {errno}"))
}

// Returns: os.strerror(``errno``): the system C library's own text (Python's there).
#[cfg(not(target_os = "linux"))]
pub fn strerror(errno: i32) -> String {
    let _ = &tables::STRERROR;
    unsafe { std::ffi::CStr::from_ptr(libc::strerror(errno)) }.to_string_lossy().into_owned()
}

// Returns: The OSError Python raises for ``errno`` (``[Errno N] text``, and ``: 'file'`` when it
//   names one, given here already as its repr).
pub fn oserror(errno: i32, filename_repr: Option<&str>) -> PyErr {
    let mut message = format!("[Errno {errno}] {}", strerror(errno));
    if let Some(f) = filename_repr {
        message.push_str(": ");
        message.push_str(f);
    }
    PyErr { name: oserror_name(errno), message }
}

// Returns: The errno of the last failed system call.
pub fn last_errno() -> i32 {
    std::io::Error::last_os_error().raw_os_error().unwrap_or(0)
}
