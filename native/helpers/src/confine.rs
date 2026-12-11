// native/helpers/src/confine.rs
// Purpose: adapters/_shared/injail/confine.py's abi(), restrict(), client_only() and the loader
//   variables, as tool_shell.py and checked_shell.py use them: the calling process put in a
//   Landlock domain of its own nested below the agent's, every file access still allowed (one
//   rule granting all of an ABI's rights on /), with no_new_privs set, so the command it becomes
//   cannot read the agent's /proc environ or memory. The ruleset is made with the 8-byte
//   attribute confine.py passes (file rights only). It needs ABI 2 or later; with less, or off
//   Linux, nothing is done and 0 is the ABI.
// Used by: tool_shell.rs, checked_shell.rs.

use crate::pyerr::PyErr;

// The least ABI confinement is applied with.
const MIN_ABI: i64 = 2;
// Every file access right an ABI knows (ABI 1: execute .. make symlink; 2: refer; 3: truncate;
// 5: ioctl on devices).
const ABI1_FS: u64 = (1 << 13) - 1;

// Returns: The rights ABI ``v`` knows (confine.py's _FS_BY_ABI, _FS_LATEST past it).
fn rights(v: i64) -> u64 {
    match v {
        1 => ABI1_FS,
        2 => ABI1_FS | 1 << 13,
        3 | 4 => ABI1_FS | 1 << 13 | 1 << 14,
        _ => ABI1_FS | 1 << 13 | 1 << 14 | 1 << 15,
    }
}

// Returns: The Landlock ABI the kernel offers (0 for none).
#[cfg(target_os = "linux")]
pub fn abi() -> i64 {
    let v = unsafe { libc::syscall(444, std::ptr::null::<u8>(), 0usize, 1u32) };
    if v > 0 { v } else { 0 }
}

// Returns: 0: Landlock is Linux's.
#[cfg(not(target_os = "linux"))]
pub fn abi() -> i64 {
    0
}

// Returns: An OSError(errno, ``call``) as confine.py raises it.
fn failed(call: &str) -> PyErr {
    let e = crate::pyerr::last_errno();
    PyErr { name: crate::pyerr::oserror_name(e), message: format!("[Errno {e}] {call}") }
}

// Puts the calling process in a nested Landlock domain allowing every file access. Returns: the
//   ABI used, or 0 where confinement is not available (nothing done). Errors: the OSError
//   confine.restrict raises (no_new_privs may already be set, as there).
#[cfg(target_os = "linux")]
pub fn restrict() -> Result<i64, PyErr> {
    let version = abi();
    if version < MIN_ABI {
        return Ok(0);
    }
    let r = rights(version);
    let attr: u64 = r;
    let rfd = unsafe { libc::syscall(444, &attr as *const u64, 8usize, 0u32) };
    if rfd < 0 {
        return Err(failed("landlock_create_ruleset"));
    }
    let rfd = rfd as i32;
    let result = (|| {
        let root = unsafe { libc::open(c"/".as_ptr(), libc::O_PATH | libc::O_CLOEXEC) };
        if root < 0 {
            return Err(crate::pyerr::oserror(crate::pyerr::last_errno(), Some("'/'")));
        }
        // struct landlock_path_beneath_attr, packed: a u64 then an s32.
        let mut rule = [0u8; 12];
        rule[..8].copy_from_slice(&r.to_ne_bytes());
        rule[8..].copy_from_slice(&root.to_ne_bytes());
        let added = unsafe { libc::syscall(445, rfd, 1i32, rule.as_ptr(), 0u32) };
        let err = if added < 0 { Some(failed("landlock_add_rule")) } else { None };
        unsafe {
            libc::close(root);
        }
        if let Some(e) = err {
            return Err(e);
        }
        if unsafe { libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) } < 0 {
            return Err(failed("prctl(PR_SET_NO_NEW_PRIVS)"));
        }
        if unsafe { libc::syscall(446, rfd, 0u32) } < 0 {
            return Err(failed("landlock_restrict_self"));
        }
        Ok(version)
    })();
    unsafe {
        libc::close(rfd);
    }
    result
}

// Returns: 0: nothing to confine with off Linux.
#[cfg(not(target_os = "linux"))]
pub fn restrict() -> Result<i64, PyErr> {
    let _ = (MIN_ABI, rights(0), failed as fn(&str) -> PyErr, abi());
    Ok(0)
}

// Variables that change what a program starts or loads before the checked line does
// (confine.LOADER_ENV), and the prefixes of those.
const LOADER_ENV: [&str; 23] = [
    "BASH_ENV", "ENV", "NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME",
    "PYTHONINSPECT", "PYTHONUSERBASE", "PERL5OPT", "PERL5LIB", "PERLLIB", "RUBYOPT", "RUBYLIB",
    "SHELLOPTS", "BASHOPTS", "PS4", "IFS", "GLOBIGNORE", "PROMPT_COMMAND", "CDPATH", "GCONV_PATH",
    "LOCPATH"];
const LOADER_ENV_MORE: [&str; 2] = ["NLSPATH", "HOSTALIASES"];
const LOADER_PREFIXES: [&str; 3] = ["LD_", "DYLD_", "BASH_FUNC_"];

// Returns: Whether variable ``name`` (a decoded name) is one of those (confine.is_loader_env).
pub fn is_loader_env(name: &[u32]) -> bool {
    let is = |w: &str| name.len() == w.len() && name.iter().zip(w.chars()).all(|(&a, b)| a == b as u32);
    let starts = |w: &str| name.len() >= w.len()
        && name.iter().zip(w.chars()).all(|(&a, b)| a == b as u32);
    LOADER_ENV.iter().chain(LOADER_ENV_MORE.iter()).any(|w| is(w))
        || LOADER_PREFIXES.iter().any(|p| starts(p))
}
