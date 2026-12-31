// harness/platform/linux/command-check/src/procfs.rs
// Purpose: What the exec check reads of a process from /proc and the file system, as
//   harness/runtime/execve_guard.py reads it (_state, _image, _settled, _has_memory,
//   _syscall, _tgid, filters, os.stat, os.readlink, openat2 in a process's root), with
//   Python's error behaviour: an OSError's errno, or None where Python gives None.
// Used by: guard.rs.

use crate::pystr::errno;
use crate::seccomp::SYS_OPENAT2;
use std::ffi::CString;
use std::io::Read;
use std::os::unix::ffi::OsStrExt;

// A process's image: its exe's (device, inode) and its startcode, endcode and startstack.
pub type Image = (u64, u64, Vec<u8>, Vec<u8>, Vec<u8>);

// Fields of /proc/PID/stat, counted from its state as split after the name.
const STARTCODE: usize = 23;
const ENDCODE: usize = 24;
const STARTSTACK: usize = 25;
const ARG_START: usize = 45;
const ARG_END: usize = 46;

// Returns: A C string of ``b``, cut at its first NUL (as ctypes passes bytes).
pub fn cpath(b: &[u8]) -> CString {
    let end = b.iter().position(|&c| c == 0).unwrap_or(b.len());
    CString::new(&b[..end]).unwrap_or_default()
}

// Returns: The whole file at ``path``. Errors: its errno.
pub fn read(path: &str) -> Result<Vec<u8>, i32> {
    let mut f = std::fs::File::open(path).map_err(|e| e.raw_os_error().unwrap_or(libc::EIO))?;
    let mut out = Vec::new();
    f.read_to_end(&mut out).map_err(|e| e.raw_os_error().unwrap_or(libc::EIO))?;
    Ok(out)
}

// Returns: The first ``n`` bytes of the file at ``path`` (fewer at its end). Errors: errno.
pub fn head(path: &str, n: usize) -> Result<Vec<u8>, i32> {
    let f = std::fs::File::open(path).map_err(|e| e.raw_os_error().unwrap_or(libc::EIO))?;
    let mut out = Vec::new();
    f.take(n as u64).read_to_end(&mut out).map_err(|e| e.raw_os_error().unwrap_or(libc::EIO))?;
    Ok(out)
}

// Returns: os.readlink(path) as bytes. Errors: errno.
pub fn readlink(path: &str) -> Result<Vec<u8>, i32> {
    std::fs::read_link(path)
        .map(|p| p.as_os_str().as_bytes().to_vec())
        .map_err(|e| e.raw_os_error().unwrap_or(libc::EIO))
}

// Returns: os.stat(path) (following links): (st_dev, st_ino, st_mode). Errors: errno.
pub fn stat(path: &str) -> Result<(u64, u64, u32), i32> {
    let c = CString::new(path).map_err(|_| libc::EINVAL)?;
    // SAFETY: st is written by stat; c is a valid C string.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::stat(c.as_ptr(), &mut st) } != 0 {
        return Err(errno());
    }
    Ok((st.st_dev, st.st_ino, st.st_mode))
}

// Returns: os.fstat(fd): (st_dev, st_ino, st_mode). Errors: errno.
pub fn fstat(fd: i32) -> Result<(u64, u64, u32), i32> {
    // SAFETY: st is written by fstat.
    let mut st: libc::stat = unsafe { std::mem::zeroed() };
    if unsafe { libc::fstat(fd, &mut st) } != 0 {
        return Err(errno());
    }
    Ok((st.st_dev, st.st_ino, st.st_mode))
}

// Returns: Whether st_mode is a regular file's.
pub fn is_reg(mode: u32) -> bool {
    mode & libc::S_IFMT == libc::S_IFREG
}

// Returns: os.open(path, flags) as a descriptor. Errors: errno.
pub fn open(path: &str, flags: i32) -> Result<i32, i32> {
    let c = CString::new(path).map_err(|_| libc::EINVAL)?;
    // SAFETY: c is a valid C string.
    let fd = unsafe { libc::open(c.as_ptr(), flags) };
    if fd < 0 { Err(errno()) } else { Ok(fd) }
}

// Closes ``fd``.
pub fn close(fd: i32) {
    // SAFETY: the caller owns fd.
    unsafe { libc::close(fd) };
}

// struct open_how for openat2.
#[repr(C)]
struct OpenHow {
    flags: u64,
    mode: u64,
    resolve: u64,
}

// Returns: An O_PATH descriptor of ``path`` as the process whose root is ``root`` sees it
//   (execve_guard._open_in_root). A path with ".." is given up by the system (EAGAIN) when any folder of the computer is
//   renamed meanwhile: it is asked again, TRIES times at most (a program in the jail can rename without end).
//   Errors: the lookup's errno.
pub fn open_in_root(root: i32, path: &[u8]) -> Result<i32, i32> {
    const RESOLVE_NO_MAGICLINKS: u64 = 0x02;
    const RESOLVE_IN_ROOT: u64 = 0x10;
    const TRIES: usize = 1000;
    let how = OpenHow {
        flags: (libc::O_PATH | libc::O_CLOEXEC) as u64,
        mode: 0,
        resolve: RESOLVE_IN_ROOT | RESOLVE_NO_MAGICLINKS,
    };
    let c = cpath(path);
    let mut e = 0;
    for _ in 0..TRIES {
        // SAFETY: c and how outlive the call; the size is how's.
        let fd = unsafe { libc::syscall(SYS_OPENAT2, root, c.as_ptr(), &how, std::mem::size_of::<OpenHow>()) };
        if fd >= 0 {
            return Ok(fd as i32);
        }
        e = errno();
        if e != libc::EAGAIN {
            break;
        }
    }
    Err(e)
}

// Returns: The text after the last ")" of ``b`` split on ASCII whitespace (bytes.split()).
fn after_name(b: &[u8]) -> Vec<Vec<u8>> {
    let tail = match b.iter().rposition(|&c| c == b')') {
        Some(i) => &b[i + 1..],
        None => b,
    };
    tail.split(|c| b" \t\n\r\x0b\x0c".contains(c)).filter(|w| !w.is_empty()).map(|w| w.to_vec()).collect()
}

// Returns: /proc/PID/stat's fields after the name, or None when it cannot be read.
fn stat_fields(pid: i32) -> Option<Vec<Vec<u8>>> {
    read(&format!("/proc/{pid}/stat")).ok().map(|b| after_name(&b))
}

// Returns: Python's int(b) for an ASCII decimal field, or None (its ValueError).
fn int(b: &[u8]) -> Option<i128> {
    std::str::from_utf8(b).ok()?.trim().parse().ok()
}

// Returns: Process pid's state letter, or None when it is gone (_state).
pub fn state(pid: i32) -> Option<Vec<u8>> {
    stat_fields(pid)?.into_iter().next()
}

// Returns: Process tgid's image, or None when it is gone (_image).
pub fn image(tgid: i32) -> Option<Image> {
    let (dev, ino, _) = stat(&format!("/proc/{tgid}/exe")).ok()?;
    let f = stat_fields(tgid)?;
    if f.len() <= STARTSTACK {
        return None;
    }
    Some((dev, ino, f[STARTCODE].clone(), f[ENDCODE].clone(), f[STARTSTACK].clone()))
}

// Waits (up to a second) until the new image's argument area is in place (_settled).
pub fn settled(tgid: i32) {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(1);
    while std::time::Instant::now() < deadline {
        let Some(f) = stat_fields(tgid) else { return };
        if f.is_empty() {
            return;
        }
        if f[0] == b"Z" || f[0] == b"X" {
            return;
        }
        if f.len() <= ARG_END {
            return;
        }
        let (Some(end), Some(start)) = (int(&f[ARG_END]), int(&f[ARG_START])) else { return };
        if end > start && start > 0 {
            return;
        }
        std::thread::sleep(std::time::Duration::from_micros(500));
    }
}

// Returns: Whether process pid still has its memory (_has_memory).
pub fn has_memory(pid: i32) -> bool {
    let Some(f) = stat_fields(pid) else { return false };
    if f.is_empty() || f.len() <= ARG_END {
        return false;
    }
    let Some(end) = int(&f[ARG_END]) else { return false };
    f[0] != b"Z" && f[0] != b"X" && end > 0
}

// Returns: The first field of /proc/TID/syscall, or None when the thread is gone (_syscall).
pub fn syscall_of(tid: i32) -> Option<Vec<u8>> {
    let b = read(&format!("/proc/{tid}/syscall")).ok()?;
    let first = match b.iter().position(|&c| c == b' ') {
        Some(i) => &b[..i],
        None => &b[..],
    };
    let ws = |c: &u8| b" \t\n\r\x0b\x0c".contains(c);
    let a = first.iter().position(|c| !ws(c)).unwrap_or(first.len());
    let z = first.iter().rposition(|c| !ws(c)).map(|i| i + 1).unwrap_or(a);
    Some(first[a..z.max(a)].to_vec())
}

// Returns: The value of the first "Name:" line of /proc/PID/status, as an int.
fn status_int(pid: &str, name: &[u8]) -> Option<i64> {
    let b = read(&format!("/proc/{pid}/status")).ok()?;
    for line in b.split_inclusive(|&c| c == b'\n') {
        if line.starts_with(name) {
            let words: Vec<&[u8]> = line.split(|c| b" \t\n\r\x0b\x0c".contains(c)).filter(|w| !w.is_empty()).collect();
            return words.get(1).and_then(|w| int(w)).map(|v| v as i64);
        }
    }
    None
}

// Returns: Thread tid's process id, or tid when it cannot be read (_tgid).
pub fn tgid_of(tid: i32) -> i32 {
    status_int(&tid.to_string(), b"Tgid:").map(|v| v as i32).unwrap_or(tid)
}

// Returns: How many seccomp filters process ``pid`` has, or None (filters).
pub fn filters(pid: &str) -> Option<i64> {
    status_int(pid, b"Seccomp_filters:")
}
