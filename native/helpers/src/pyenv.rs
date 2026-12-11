// native/helpers/src/pyenv.rs
// Purpose: What `/usr/bin/python3 -I` has made of its process before the helper's first line
//   runs, which the helpers' originals then see or pass on:
//   * os.environ: the process's environment as Python reads it (an entry without "=" left out,
//     the first of two of a name kept, a name split at its first "="), after PEP 538's locale
//     coercion: with LC_ALL empty and the LC_CTYPE locale the C one (no LC_CTYPE or LANG, "C",
//     "POSIX", or a locale this system does not have), Python sets LC_CTYPE=C.UTF-8 first, so a
//     program the helper starts is given it too;
//   * the errors handler of sys.stdin and sys.stdout: "surrogateescape" in the C, POSIX and
//     C.UTF-8 locales and in UTF-8 mode (which the C locale turns on), else "strict";
//   * which of sys.stdin, sys.stdout and sys.stderr exist (None for a descriptor that is not
//     open at start);
//   * the signals it leaves ignored for whatever the process becomes: SIGPIPE and SIGXFSZ.
//   Every locale is taken to use UTF-8 (Haskap's jails set LANG=C.UTF-8); a locale with another
//   codeset is not modelled.
// Used by: main.rs (once, at start), and the helpers through the PyEnv it gives them.

// The process as Python started it.
pub struct PyEnv {
    // os.environ's entries in order, as bytes.
    pub environ: Vec<(Vec<u8>, Vec<u8>)>,
    // The C environment itself after Python's coercion (what os.execv passes on): every entry,
    // duplicates and entries without "=" included.
    pub raw: Vec<Vec<u8>>,
    // sys.stdin's and sys.stdout's errors handler.
    pub stdio_errors: &'static str,
    // Whether sys.stdin, sys.stdout and sys.stderr exist.
    pub has_stdin: bool,
    pub has_stdout: bool,
    pub has_stderr: bool,
}

#[cfg(target_os = "macos")]
extern "C" {
    fn _NSGetEnviron() -> *const *const *const libc::c_char;
}
#[cfg(not(target_os = "macos"))]
extern "C" {
    #[link_name = "environ"]
    static C_ENVIRON: *const *const libc::c_char;
}

// Returns: The process's raw environment entries, in order.
fn raw_environ() -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    unsafe {
        #[cfg(target_os = "macos")]
        let mut p = *_NSGetEnviron();
        #[cfg(not(target_os = "macos"))]
        let mut p = C_ENVIRON;
        if p.is_null() {
            return out;
        }
        while !(*p).is_null() {
            out.push(std::ffi::CStr::from_ptr(*p).to_bytes().to_vec());
            p = p.add(1);
        }
    }
    out
}

// Returns: The first value of ``name`` among ``raw`` entries (getenv's answer).
fn getenv<'a>(raw: &'a [Vec<u8>], name: &[u8]) -> Option<&'a [u8]> {
    raw.iter().find(|e| e.len() > name.len() && e.starts_with(name) && e[name.len()] == b'=')
        .map(|e| &e[name.len() + 1..])
}

// Returns: ``codeset`` as glibc normalizes it (letters lowered, digits kept, the rest dropped;
//   "iso" before one of digits only).
fn normalize_codeset(codeset: &str) -> String {
    let kept: String = codeset.chars().filter(|c| c.is_ascii_alphanumeric())
        .map(|c| c.to_ascii_lowercase()).collect();
    if !kept.is_empty() && kept.chars().all(|c| c.is_ascii_digit()) {
        format!("iso{kept}")
    } else {
        kept
    }
}

// Returns: ``name`` with its codeset normalized (language_territory.codeset@modifier).
fn normalized(name: &str) -> String {
    let (main, modifier) = match name.split_once('@') {
        Some((m, x)) => (m, Some(x)),
        None => (name, None),
    };
    let mut out = match main.split_once('.') {
        Some((lang, cs)) => format!("{lang}.{}", normalize_codeset(cs)),
        None => main.to_string(),
    };
    if let Some(m) = modifier {
        out.push('@');
        out.push_str(m);
    }
    out
}

// Returns: The names in glibc's locale archive (/usr/lib/locale/locale-archive): its name hash
//   table's entries that lead to a locale.
fn archive_names() -> Vec<String> {
    use std::io::{Read, Seek, SeekFrom};
    let mut out = Vec::new();
    let Ok(mut f) = std::fs::File::open("/usr/lib/locale/locale-archive") else { return out };
    let mut head = [0u8; 32];
    if f.read_exact(&mut head).is_err() {
        return out;
    }
    let word = |i: usize| u32::from_ne_bytes([head[i], head[i + 1], head[i + 2], head[i + 3]]);
    if word(0) != 0xde02_0109 {
        return out;
    }
    let (hash_off, hash_size) = (word(8) as u64, word(16) as usize);
    let (str_off, str_used) = (word(20) as u64, word(24) as usize);
    let mut table = vec![0u8; hash_size.saturating_mul(12).min(1 << 24)];
    let mut strings = vec![0u8; str_used.min(1 << 24)];
    if f.seek(SeekFrom::Start(hash_off)).is_err() || f.read_exact(&mut table).is_err()
        || f.seek(SeekFrom::Start(str_off)).is_err() || f.read_exact(&mut strings).is_err() {
        return out;
    }
    for e in table.chunks(12) {
        let name_off = u32::from_ne_bytes([e[4], e[5], e[6], e[7]]) as u64;
        let rec = u32::from_ne_bytes([e[8], e[9], e[10], e[11]]);
        if rec == 0 || name_off < str_off {
            continue;
        }
        let at = (name_off - str_off) as usize;
        if at < strings.len() {
            let end = strings[at..].iter().position(|&b| b == 0).map(|n| at + n)
                .unwrap_or(strings.len());
            out.push(String::from_utf8_lossy(&strings[at..end]).into_owned());
        }
    }
    out
}

// Returns: Whether glibc's setlocale(LC_CTYPE, ``name``) succeeds here: C, POSIX and C.UTF-8 are
//   built in; any other must be in the locale archive or its own folder (under its name, or with
//   its codeset normalized).
fn locale_exists(name: &str) -> bool {
    if name == "C" || name == "POSIX" {
        return true;
    }
    if name.contains('/') || name.is_empty() {
        return false;
    }
    let norm = normalized(name);
    if norm == "C.utf8" {
        return true;
    }
    for candidate in [name, norm.as_str()] {
        if std::path::Path::new("/usr/lib/locale").join(candidate).join("LC_CTYPE").is_file() {
            return true;
        }
    }
    archive_names().iter().any(|n| *n == norm || n == name)
}

// Returns: Whether descriptor ``fd`` is open (Python's is_valid_fd).
fn fd_open(fd: i32) -> bool {
    unsafe { libc::fcntl(fd, libc::F_GETFD) >= 0 }
}

// Returns: The process as Python would have started it, its environment coerced as Python
//   coerces it (see the header), and SIGPIPE and SIGXFSZ ignored as Python leaves them.
pub fn start() -> PyEnv {
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
        libc::signal(libc::SIGXFSZ, libc::SIG_IGN);
    }
    let mut raw = raw_environ();
    let nonempty = |v: Option<&[u8]>| v.filter(|x| !x.is_empty()).map(|x| x.to_vec());
    let lc_all = nonempty(getenv(&raw, b"LC_ALL"));
    let name = lc_all.clone().or_else(|| nonempty(getenv(&raw, b"LC_CTYPE")))
        .or_else(|| nonempty(getenv(&raw, b"LANG"))).unwrap_or_else(|| b"C".to_vec());
    let name = String::from_utf8_lossy(&name).into_owned();
    let ctype = if locale_exists(&name) {
        if name == "POSIX" { "C".to_string() } else { name }
    } else {
        "C".to_string()
    };
    let legacy = ctype == "C";
    let mut stdio_errors = if legacy || ctype == "C.UTF-8" || ctype == "C.utf8" {
        "surrogateescape"
    } else {
        "strict"
    };
    if legacy && lc_all.is_none() {
        // setenv("LC_CTYPE", "C.UTF-8", 1): the first LC_CTYPE entry replaced, else one added.
        let entry = b"LC_CTYPE=C.UTF-8".to_vec();
        match raw.iter().position(|e| e.starts_with(b"LC_CTYPE=")) {
            Some(i) => raw[i] = entry,
            None => raw.push(entry),
        }
        stdio_errors = "surrogateescape";
    }
    let mut environ: Vec<(Vec<u8>, Vec<u8>)> = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for e in raw.iter() {
        if let Some(eq) = e.iter().position(|&b| b == b'=') {
            let key = e[..eq].to_vec();
            if seen.insert(key.clone()) {
                environ.push((key, e[eq + 1..].to_vec()));
            }
        }
    }
    PyEnv { environ, raw, stdio_errors, has_stdin: fd_open(0), has_stdout: fd_open(1),
            has_stderr: fd_open(2) }
}

impl PyEnv {
    // Returns: os.environ.get(``name``) as bytes.
    pub fn get(&self, name: &str) -> Option<&[u8]> {
        self.environ.iter().find(|(k, _)| k == name.as_bytes()).map(|(_, v)| v.as_slice())
    }

    // Returns: os.environ.get(``name``) as a Python str (surrogateescape), None when unset.
    pub fn get_s(&self, name: &str) -> Option<crate::pystr::S> {
        self.get(name).map(crate::pystr::decode_surrogateescape)
    }

    // Writes ``bytes`` to standard error, as sys.stderr would (nothing when it does not exist).
    pub fn stderr(&self, bytes: &[u8]) {
        if self.has_stderr {
            write_all(2, bytes);
        }
    }

    // Writes Python str ``text`` as sys.stderr.write does: without a standard error (sys.stderr
    // None) the AttributeError ends the process with 1, its traceback having nowhere to go.
    pub fn write_stderr(&self, text: &[u32]) {
        if !self.has_stderr {
            std::process::exit(1);
        }
        self.stderr_s(text);
    }

    // Writes Python str ``text`` to standard error (backslashreplace).
    pub fn stderr_s(&self, text: &[u32]) {
        self.stderr(&crate::pystr::encode_stream(text, "backslashreplace"));
    }

    // Writes Python str ``text`` as print(..., file=sys.stderr) does: to standard error, or,
    // when there is none (sys.stderr None, so print falls back to sys.stdout), to standard
    // output with its errors handler (a surrogate it cannot encode ends the process with 1, as
    // the uncaught UnicodeEncodeError would, its traceback having nowhere to go).
    pub fn print_err(&self, text: &[u32]) {
        if self.has_stderr {
            self.stderr_s(text);
        } else if self.has_stdout {
            let encodable = if self.stdio_errors == "strict" {
                crate::pystr::encode_strict(text).is_ok()
            } else {
                crate::pystr::encode_surrogateescape(text).is_ok()
            };
            if !encodable {
                std::process::exit(1);
            }
            self.stdout_s(text);
        }
    }

    // Writes Python str ``text`` to standard output (its errors handler).
    pub fn stdout_s(&self, text: &[u32]) {
        if self.has_stdout {
            write_all(1, &crate::pystr::encode_stream(text, self.stdio_errors));
        }
    }
}

// Writes all of ``bytes`` to descriptor ``fd`` (best effort, as a closed pipe leaves it).
pub fn write_all(fd: i32, mut bytes: &[u8]) {
    while !bytes.is_empty() {
        let n = unsafe { libc::write(fd, bytes.as_ptr() as *const libc::c_void, bytes.len()) };
        if n < 0 {
            if crate::pyerr::last_errno() == libc::EINTR {
                continue;
            }
            return;
        }
        bytes = &bytes[n as usize..];
    }
}

// Returns: All of standard input (EOF included), or the errno that ended the read.
pub fn read_stdin() -> Result<Vec<u8>, i32> {
    let mut out = Vec::new();
    let mut buf = vec![0u8; 1 << 16];
    loop {
        let n = unsafe { libc::read(0, buf.as_mut_ptr() as *mut libc::c_void, buf.len()) };
        if n < 0 {
            let e = crate::pyerr::last_errno();
            if e == libc::EINTR {
                continue;
            }
            return Err(e);
        }
        if n == 0 {
            return Ok(out);
        }
        out.extend_from_slice(&buf[..n as usize]);
    }
}

// Returns: sys.stdin.read() as Python's str: decoded with the stdio errors handler. Errors:
//   AttributeError without a standard input, UnicodeDecodeError (strict), OSError.
pub fn stdin_text(env: &PyEnv) -> crate::pyerr::PyResult<crate::pystr::S> {
    use crate::pyerr::PyErr;
    if !env.has_stdin {
        return Err(PyErr::new("AttributeError", "'NoneType' object has no attribute 'read'"));
    }
    let bytes = read_stdin().map_err(|e| crate::pyerr::oserror(e, None))?;
    if env.stdio_errors == "strict" {
        crate::pystr::decode_strict(&bytes).ok_or_else(|| PyErr::new("UnicodeDecodeError", ""))
    } else {
        Ok(crate::pystr::decode_surrogateescape(&bytes))
    }
}
