// native/exec_guard/src/seccomp.rs
// Purpose: The exec check's seccomp side, as harness/runtime/execve_guard.py has it: the
//   per-architecture numbers, the filter program (_program: native execve and execveat
//   notify the supervisor, the x32 and compat ABIs' fail with EPERM, everything else is
//   allowed), its installation with a user-notification listener (killable wait when the
//   kernel has it), and the listener's receive, answer and id-valid calls.
// Used by: main.rs (the launch stage installs the filter; the supervisor receives),
//   guard.rs (answers).

use crate::pystr::{errno, strerror};

// One architecture's numbers: audit id; seccomp, execve, execveat; the x32 execve and
// execveat (refused); the compat ABI's execve and execveat (refused); tgkill.
pub struct Arch {
    pub audit: u32,
    pub seccomp: i64,
    pub execve: i32,
    pub execveat: i32,
    pub x32: &'static [u32],
    pub compat: &'static [u32],
    pub tgkill: i64,
}

#[cfg(target_arch = "x86_64")]
pub const ARCH: Arch = Arch {
    audit: 0xC000003E,
    seccomp: 317,
    execve: 59,
    execveat: 322,
    x32: &[0x40000000 | 520, 0x40000000 | 545],
    compat: &[11, 358],
    tgkill: 234,
};

#[cfg(target_arch = "aarch64")]
pub const ARCH: Arch = Arch {
    audit: 0xC00000B7,
    seccomp: 277,
    execve: 221,
    execveat: 281,
    x32: &[],
    compat: &[11, 387],
    tgkill: 131,
};

pub const SYS_PIDFD_OPEN: i64 = 434;
pub const SYS_PIDFD_GETFD: i64 = 438;
pub const SYS_OPENAT2: i64 = 437;
const SECCOMP_SET_MODE_FILTER: i64 = 1;
const FLAG_NEW_LISTENER: i64 = 1 << 3;
const FLAG_WAIT_KILLABLE: i64 = 1 << 5;
const RET_ALLOW: u32 = 0x7FFF0000;
const RET_NOTIFY: u32 = 0x7FC00000;
const RET_EPERM: u32 = 0x00050000 | libc::EPERM as u32;
const NOTIF_RECV: u64 = 0xC0502100;
const NOTIF_SEND: u64 = 0xC0182101;
const NOTIF_ID_VALID: u64 = 0x40082102;
const FLAG_CONTINUE: u32 = 1;

// struct sock_filter: one BPF instruction.
#[repr(C)]
#[derive(Clone, Copy)]
struct SockFilter {
    code: u16,
    jt: u8,
    jf: u8,
    k: u32,
}

// struct sock_fprog: the program's length and its instructions' address.
#[repr(C)]
struct SockFprog {
    len: u16,
    filter: *const SockFilter,
}

// struct seccomp_notif: one notified syscall (id, asking thread, number, arch, args).
#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Notif {
    pub id: u64,
    pub pid: u32,
    pub flags: u32,
    pub nr: i32,
    pub arch: u32,
    pub ip: u64,
    pub args: [u64; 6],
}

// struct seccomp_notif_resp: the answer (value, negative errno, flags).
#[repr(C)]
struct Resp {
    id: u64,
    val: i64,
    error: i32,
    flags: u32,
}

// Returns: The filter program, as (code, jt, jf, k) with jumps resolved (execve_guard._program).
pub fn program(a: &Arch) -> Vec<(u16, u8, u8, u32)> {
    const LD: u16 = 0x20;
    const JEQ: u16 = 0x15;
    const JGE: u16 = 0x35;
    const RET: u16 = 0x06;
    let mut code: Vec<(u16, &str, &str, u32)> = Vec::new();
    let mut labels: Vec<(&str, usize)> = Vec::new();
    code.push((LD, "", "", 4));
    code.push((JEQ, "native", "", a.audit));
    code.push((LD, "", "", 0));
    for &nr in a.compat {
        code.push((JEQ, "deny", "", nr));
    }
    code.push((RET, "", "", RET_ALLOW));
    labels.push(("native", code.len()));
    code.push((LD, "", "", 0));
    code.push((JEQ, "notify", "", a.execve as u32));
    code.push((JEQ, "notify", "", a.execveat as u32));
    if !a.x32.is_empty() {
        code.push((JGE, "", "allow", 0x40000000));
        for &nr in a.x32 {
            code.push((JEQ, "deny", "", nr));
        }
    }
    labels.push(("allow", code.len()));
    code.push((RET, "", "", RET_ALLOW));
    labels.push(("notify", code.len()));
    code.push((RET, "", "", RET_NOTIFY));
    labels.push(("deny", code.len()));
    code.push((RET, "", "", RET_EPERM));
    let at = |name: &str| labels.iter().find(|(n, _)| *n == name).map(|(_, i)| *i).unwrap();
    code.iter()
        .enumerate()
        .map(|(i, &(c, jt, jf, k))| {
            let jt = if jt.is_empty() { 0 } else { (at(jt) - i - 1) as u8 };
            let jf = if jf.is_empty() { 0 } else { (at(jf) - i - 1) as u8 };
            (c, jt, jf, k)
        })
        .collect()
}

// Installs the filter on this process (and so on everything it execs and starts).
// Returns: (the user-notification listener, whether a received notification's wait is
//   killable only: SECCOMP_FILTER_FLAG_WAIT_KILLABLE_RECV, Linux 5.19).
// Errors: The Unavailable message execve_guard.install gives.
// Side effects: Sets no_new_privs; irreversibly filters this process's execs.
pub fn install() -> Result<(i32, bool), String> {
    // SAFETY: prctl with integer arguments.
    if unsafe { libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) } != 0 {
        return Err(format!("no_new_privs: {}", strerror(errno())));
    }
    let prog: Vec<SockFilter> = program(&ARCH)
        .into_iter()
        .map(|(code, jt, jf, k)| SockFilter { code, jt, jf, k })
        .collect();
    let fprog = SockFprog { len: prog.len() as u16, filter: prog.as_ptr() };
    let mut killable = true;
    // SAFETY: fprog points at prog, alive for the call.
    let mut fd = unsafe {
        libc::syscall(ARCH.seccomp, SECCOMP_SET_MODE_FILTER, FLAG_NEW_LISTENER | FLAG_WAIT_KILLABLE, &fprog)
    };
    if fd < 0 && errno() == libc::EINVAL {
        killable = false;
        // SAFETY: as above.
        fd = unsafe { libc::syscall(ARCH.seccomp, SECCOMP_SET_MODE_FILTER, FLAG_NEW_LISTENER, &fprog) };
    }
    if fd < 0 {
        return Err(format!("seccomp listener: {}", strerror(errno())));
    }
    Ok((fd as i32, killable))
}

// Returns: The next notification on ``listener``, or None when the receive failed.
pub fn recv(listener: i32) -> Option<Notif> {
    let mut n = Notif::default();
    // SAFETY: n is a zeroed seccomp_notif of the size the ioctl expects.
    let rc = unsafe { libc::ioctl(listener, NOTIF_RECV as _, &mut n) };
    if rc == 0 { Some(n) } else { None }
}

// Answers notification ``id``: go on (error 0) or fail with ``error``.
pub fn answer(listener: i32, id: u64, error: i32) {
    let resp = Resp {
        id,
        val: 0,
        error: if error != 0 { -error } else { 0 },
        flags: if error != 0 { 0 } else { FLAG_CONTINUE },
    };
    // SAFETY: resp is a valid seccomp_notif_resp.
    unsafe { libc::ioctl(listener, NOTIF_SEND as _, &resp) };
}

// Returns: Whether notification ``id`` is still waiting (its asker is still in the call).
pub fn valid(listener: i32, id: u64) -> bool {
    let v: u64 = id;
    // SAFETY: v is a valid u64 for the ioctl to read.
    unsafe { libc::ioctl(listener, NOTIF_ID_VALID as _, &v) == 0 }
}
