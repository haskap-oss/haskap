// native/exec_guard/src/main.rs
// Purpose: The exec check's supervisor as a process of its own (harness.runtime.execve_guard,
//   Rust backend). Started as ``haskap-exec-guard --fd N [--via K] -- COMMAND...`` in place
//   of the Python launch helper, it forks the command's process and stays its parent: the
//   child installs the seccomp filter (directly, or as ``--stage`` behind the first K words,
//   a memory scope's systemd-run) and hands the listener up; this process checks every exec
//   of the tree below it (Yama ptrace_scope 1 lets it read its descendants' memory), forwards
//   to the child the signals its own parent sends it, and exits as the child exits. ExecGuard
//   (Python) configures it over descriptor N. ``--selftest`` reads test requests on stdin.
// Used by: harness.runtime.execve_guard (ExecGuard.wrap's command, start, trust, close);
//   tests/entries/test_execve_guard.py and tests/entries/test_exec_guard_rust.py.

#![no_main]

mod classify;
mod guard;
mod procfs;
mod pyjson;
mod pystr;
mod pytables;
mod risk;
mod seccomp;

use guard::{Decider, Guard};
use pyjson::V;
use pystr::{errno, os_error_text, S};
use std::ffi::{CStr, CString};
use std::io::{BufRead, Write};
use std::sync::atomic::Ordering;
use std::sync::Arc;

// The usage line, as the Python helper's.
const USAGE: &[u8] = b"usage: haskap-exec-guard --fd N [--via K] -- COMMAND [ARGS...]\n";
// How long the stage waits for the supervisor's go-ahead, in seconds (the helper's 30).
const STAGE_WAIT_MS: i32 = 30_000;
// How long in-flight checks may finish once the command has ended, in seconds (as long as
// ExecGuard.close waits for its loop).
const END_GRACE: f64 = 2.0;

// Writes ``b`` to standard error.
fn say(b: &[u8]) {
    // SAFETY: b is valid for its length.
    unsafe { libc::write(2, b.as_ptr() as *const _, b.len()) };
}

// Writes all of ``b`` to ``fd``. Returns: whether it was written.
fn write_all(fd: i32, mut b: &[u8]) -> bool {
    while !b.is_empty() {
        // SAFETY: b is valid for its length.
        let n = unsafe { libc::send(fd, b.as_ptr() as *const _, b.len(), libc::MSG_NOSIGNAL) };
        if n < 0 {
            if errno() == libc::EINTR {
                continue;
            }
            return false;
        }
        b = &b[n as usize..];
    }
    true
}

// Returns: Up to ``max`` bytes received on ``fd`` and the descriptors that came with them
//   (an empty read is the end). Errors: the errno.
fn recv_fds(fd: i32, max: usize) -> Result<(Vec<u8>, Vec<i32>), i32> {
    let mut buf = vec![0u8; max];
    let mut cmsg = [0u64; 32];
    let mut iov = libc::iovec { iov_base: buf.as_mut_ptr() as *mut _, iov_len: max };
    // SAFETY: msghdr is plain data; the pointers set below outlive the call.
    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cmsg.as_mut_ptr() as *mut _;
    msg.msg_controllen = std::mem::size_of_val(&cmsg) as _;
    let n = loop {
        // SAFETY: msg is fully set up.
        let n = unsafe { libc::recvmsg(fd, &mut msg, libc::MSG_CMSG_CLOEXEC) };
        if n < 0 && errno() == libc::EINTR {
            continue;
        }
        break n;
    };
    if n < 0 {
        return Err(errno());
    }
    let mut fds = Vec::new();
    // SAFETY: walking the control messages recvmsg filled in.
    unsafe {
        let mut c = libc::CMSG_FIRSTHDR(&msg);
        while !c.is_null() {
            if (*c).cmsg_level == libc::SOL_SOCKET && (*c).cmsg_type == libc::SCM_RIGHTS {
                let data = libc::CMSG_DATA(c) as *const i32;
                let count = ((*c).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / 4;
                for i in 0..count {
                    fds.push(*data.add(i));
                }
            }
            c = libc::CMSG_NXTHDR(&msg, c);
        }
    }
    buf.truncate(n as usize);
    Ok((buf, fds))
}

// Sends ``data`` with descriptor ``fd`` on socket ``sock``. Errors: the errno.
fn send_fd(sock: i32, data: &[u8], fd: i32) -> Result<(), i32> {
    let mut cmsg = [0u64; 4];
    let mut iov = libc::iovec { iov_base: data.as_ptr() as *mut _, iov_len: data.len() };
    // SAFETY: msghdr is plain data; the pointers set below outlive the call.
    let mut msg: libc::msghdr = unsafe { std::mem::zeroed() };
    msg.msg_iov = &mut iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cmsg.as_mut_ptr() as *mut _;
    // SAFETY: the control buffer holds one descriptor's message.
    unsafe {
        msg.msg_controllen = libc::CMSG_SPACE(4) as _;
        let c = libc::CMSG_FIRSTHDR(&msg);
        (*c).cmsg_level = libc::SOL_SOCKET;
        (*c).cmsg_type = libc::SCM_RIGHTS;
        (*c).cmsg_len = libc::CMSG_LEN(4) as _;
        *(libc::CMSG_DATA(c) as *mut i32) = fd;
    }
    loop {
        // SAFETY: msg is fully set up.
        let n = unsafe { libc::sendmsg(sock, &msg, libc::MSG_NOSIGNAL) };
        if n >= 0 {
            return Ok(());
        }
        if errno() != libc::EINTR {
            return Err(errno());
        }
    }
}

// Sets signal ``sig``'s disposition to ``handler`` (SIG_IGN or SIG_DFL). Returns: the old one.
fn disposition(sig: i32, handler: libc::sighandler_t) -> libc::sighandler_t {
    // SAFETY: sigaction structures are plain data.
    unsafe {
        let mut new: libc::sigaction = std::mem::zeroed();
        let mut old: libc::sigaction = std::mem::zeroed();
        new.sa_sigaction = handler;
        libc::sigemptyset(&mut new.sa_mask);
        libc::sigaction(sig, &new, &mut old);
        old.sa_sigaction
    }
}

// What Python's start-up does to the command the helper execs, done here the same: SIGPIPE
// and SIGXFSZ ignored, and a C locale coerced to C.UTF-8 in the environment (PEP 538).
fn as_python_would() {
    disposition(libc::SIGPIPE, libc::SIG_IGN);
    disposition(libc::SIGXFSZ, libc::SIG_IGN);
    // SAFETY: getenv/setlocale/nl_langinfo/setenv in a single-threaded process.
    unsafe {
        let all = libc::getenv(c"LC_ALL".as_ptr());
        if !all.is_null() && *all != 0 {
            return;
        }
        libc::setlocale(libc::LC_CTYPE, c"".as_ptr());
        let cur = libc::setlocale(libc::LC_CTYPE, std::ptr::null());
        if cur.is_null() || CStr::from_ptr(cur).to_bytes() != b"C" {
            return;
        }
        for target in [c"C.UTF-8", c"C.utf8", c"UTF-8"] {
            if !libc::setlocale(libc::LC_CTYPE, target.as_ptr()).is_null() {
                let codeset = libc::nl_langinfo(libc::CODESET);
                if codeset.is_null() || *codeset == 0 {
                    libc::setlocale(libc::LC_CTYPE, c"".as_ptr());
                    continue;
                }
                libc::setenv(c"LC_CTYPE".as_ptr(), target.as_ptr(), 1);
                return;
            }
        }
    }
}

// The launch stage (the Python helper's _helper): installs the filter, hands the listener to
// the supervisor on ``fd``, waits for its "K" and execs ``argv``.
// Returns: Never on success; 126 when the filter cannot be installed or the supervisor does
//   not take the listener (the command never runs unchecked); 127 when argv cannot be run.
fn stage(fd: i32, argv: &[Vec<u8>]) -> i32 {
    as_python_would();
    let refuse = |why: &str| {
        say(format!("haskap: refusing to run without the exec check: {why}\n").as_bytes());
        126
    };
    let (listener, killable) = match seccomp::install() {
        Ok(x) => x,
        Err(why) => return refuse(&why),
    };
    if let Err(e) = send_fd(fd, if killable { b"L" } else { b"l" }, listener) {
        return refuse(&os_error_text(e));
    }
    procfs::close(listener);
    let mut p = libc::pollfd { fd, events: libc::POLLIN, revents: 0 };
    // SAFETY: p is one valid pollfd.
    let ready = loop {
        let n = unsafe { libc::poll(&mut p, 1, STAGE_WAIT_MS) };
        if n < 0 && errno() == libc::EINTR {
            continue;
        }
        break n;
    };
    if ready < 0 {
        return refuse(&os_error_text(errno()));
    }
    if ready == 0 {
        return refuse("timed out");
    }
    let mut b = [0u8; 1];
    // SAFETY: b is valid for one byte.
    let n = unsafe { libc::recv(fd, b.as_mut_ptr() as *mut _, 1, 0) };
    if n < 0 {
        return refuse(&os_error_text(errno()));
    }
    if n != 1 || b[0] != b'K' {
        return refuse("the supervisor did not take the listener");
    }
    procfs::close(fd);
    if argv[0].is_empty() {
        say(b"ValueError: execv() arg 2 first element cannot be empty\n");
        return 1;
    }
    let c: Vec<CString> = argv.iter().map(|a| procfs::cpath(a)).collect();
    let mut ptrs: Vec<*const libc::c_char> = c.iter().map(|a| a.as_ptr()).collect();
    ptrs.push(std::ptr::null());
    // SAFETY: ptrs is a NULL-terminated array of valid C strings.
    unsafe { libc::execv(ptrs[0], ptrs.as_ptr()) };
    let e = errno();
    let shown = pystr::utf8_replace(&pystr::repr(&pystr::fsdecode(&argv[0])));
    let mut line = b"haskap: could not run ".to_vec();
    line.extend_from_slice(&shown);
    line.extend_from_slice(format!(": {}\n", os_error_text(e)).as_bytes());
    say(&line);
    127
}

// Returns: The descriptor number in ``arg`` (Python's int()), or None.
fn fd_arg(arg: &[u8]) -> Option<i32> {
    std::str::from_utf8(arg).ok()?.trim().parse().ok()
}

// Returns: The value of a "--name V" pair at ``args[i]``, when it is that pair.
fn pair<'a>(args: &'a [Vec<u8>], i: usize, name: &[u8]) -> Option<&'a [u8]> {
    if args.get(i).map(|a| a.as_slice()) == Some(name) {
        return args.get(i + 1).map(|a| a.as_slice());
    }
    None
}

// The signals this process takes on its signalfd: its child's end, and those it forwards to
// the child when its own parent sends them.
fn handled() -> libc::sigset_t {
    // SAFETY: sigset_t is plain data, filled by sigemptyset/sigaddset.
    unsafe {
        let mut set: libc::sigset_t = std::mem::zeroed();
        libc::sigemptyset(&mut set);
        for sig in [libc::SIGCHLD, libc::SIGHUP, libc::SIGINT, libc::SIGQUIT, libc::SIGTERM, libc::SIGUSR1,
                    libc::SIGUSR2, libc::SIGALRM, libc::SIGTSTP, libc::SIGTTIN, libc::SIGTTOU, libc::SIGCONT,
                    libc::SIGWINCH, libc::SIGURG, libc::SIGVTALRM, libc::SIGPROF, libc::SIGPWR, libc::SIGIO] {
            libc::sigaddset(&mut set, sig);
        }
        for sig in libc::SIGRTMIN()..=libc::SIGRTMAX() {
            libc::sigaddset(&mut set, sig);
        }
        set
    }
}

// Ends this process as the child ended: its exit code, or killed by the same signal.
fn mirror(status: i32) -> ! {
    // SAFETY: process-ending calls; nothing runs after them.
    unsafe {
        if libc::WIFSIGNALED(status) {
            let sig = libc::WTERMSIG(status);
            libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0);
            disposition(sig, libc::SIG_DFL);
            let mut set: libc::sigset_t = std::mem::zeroed();
            libc::sigemptyset(&mut set);
            libc::sigaddset(&mut set, sig);
            libc::pthread_sigmask(libc::SIG_UNBLOCK, &set, std::ptr::null_mut());
            libc::syscall(libc::SYS_tgkill, libc::getpid(), libc::gettid(), sig);
            libc::_exit(128 + sig);
        }
        libc::_exit(if libc::WIFEXITED(status) { libc::WEXITSTATUS(status) } else { 1 })
    }
}

// Returns: The child's wait status once it has ended.
fn wait_child(pid: i32) -> i32 {
    let mut status = 0;
    loop {
        // SAFETY: waitpid on our own child.
        let r = unsafe { libc::waitpid(pid, &mut status, 0) };
        if r == pid {
            return status;
        }
        if r < 0 && errno() != libc::EINTR {
            return 1 << 8;
        }
    }
}

// Returns: The JSON array of strings ``v`` as code points (None for anything else).
fn strings(v: Option<&V>) -> Option<Vec<S>> {
    match v {
        Some(V::List(l)) => l.iter().map(|x| x.as_str().cloned()).collect(),
        _ => None,
    }
}

// Returns: An [dev, ino] identity (None for null or anything else).
fn ident(v: Option<&V>) -> Option<(u64, u64)> {
    match v {
        Some(V::List(l)) if l.len() == 2 => match (&l[0], &l[1]) {
            (V::Int(a), V::Int(b)) => Some((a.parse().ok()?, b.parse().ok()?)),
            _ => None,
        },
        _ => None,
    }
}

// Returns: The supervisor for ExecGuard's configuration ``cfg``.
fn configure(cfg: &V, killable: bool, record: Option<i32>) -> Guard {
    let agent = cfg.get("agent").and_then(V::as_str).cloned().unwrap_or_default();
    let enforce = cfg.get("enforce") != Some(&V::Bool(false));
    let marked = cfg.get("marked") == Some(&V::Bool(true));
    let unmarked = if marked { procfs::filters("self").map(|n| n + 1) } else { None };
    let decide = match cfg.get("decide") {
        Some(d @ V::Dict(_)) => Decider::Socket {
            path: d.get("path").and_then(V::as_str).cloned().unwrap_or_default(),
            timeout: match d.get("timeout") {
                Some(V::Float(f)) => Some(*f),
                Some(V::Int(i)) => i.parse().ok(),
                _ => None,
            },
            bridge: d.get("bridge") == Some(&V::Bool(true)),
        },
        _ => Decider::Nothing,
    };
    let g = Guard::new(agent, enforce, unmarked, decide, killable, record);
    if let Some(V::List(rows)) = cfg.get("trusted") {
        let mut t = g.trusted.lock().unwrap();
        for row in rows {
            if let V::List(pair) = row {
                if let Some(argv) = strings(pair.first()) {
                    t.insert(argv, ident(pair.get(1)));
                }
            }
        }
    }
    g
}

// Starts a thread answering notification ``n``, counted so close never drops the listener
// under it. A thread that cannot start refuses the exec.
fn dispatch(g: &Arc<Guard>, n: seccomp::Notif) {
    *g.active.lock().unwrap() += 1;
    let g2 = g.clone();
    // Room for reading an answer nested as deep as Python reads one (pyjson's MAX_DEPTH);
    // only the pages used are ever backed.
    let spawned = std::thread::Builder::new().stack_size(64 << 20).spawn(move || {
        g2.handle(n);
        let mut active = g2.active.lock().unwrap();
        *active -= 1;
        if *active == 0 && g2.closed.load(Ordering::SeqCst) {
            g2.drop_listener();
        }
    });
    if spawned.is_err() {
        seccomp::answer(g.listener.load(Ordering::SeqCst), n.id, libc::EPERM);
        *g.active.lock().unwrap() -= 1;
    }
}

// Stops supervising (ExecGuard.close): no more notifications are taken, the listener is
// closed once no check uses it, and the record is closed.
fn close_guard(g: &Arc<Guard>) {
    g.closed.store(true, Ordering::SeqCst);
    {
        let active = g.active.lock().unwrap();
        if *active == 0 {
            g.drop_listener();
        }
    }
    g.close_record();
}

// Returns: The counts line sent to ExecGuard when it closes.
fn counts_line(g: &Guard) -> Vec<u8> {
    let counts = g.counts.lock().unwrap();
    let mut out = b"{\"counts\": {".to_vec();
    for (i, (k, v)) in counts.iter().enumerate() {
        if i > 0 {
            out.extend_from_slice(b", ");
        }
        out.extend_from_slice(format!("\"{k}\": {v}").as_bytes());
    }
    out.extend_from_slice(b"}}\n");
    out
}

// The supervisor: forks the command's process, takes its listener, tells ExecGuard on
// ``chan``, takes its configuration and supervises until the command ends.
fn supervise(chan: i32, via: usize, cmd: Vec<Vec<u8>>, me: Vec<u8>) -> ! {
    // What this process started with, for its child to start with too.
    // SAFETY: plain signal-mask and disposition calls in a single-threaded process.
    let mut start_mask: libc::sigset_t = unsafe { std::mem::zeroed() };
    unsafe { libc::sigprocmask(libc::SIG_SETMASK, std::ptr::null(), &mut start_mask) };
    let pipe_was = disposition(libc::SIGPIPE, libc::SIG_IGN);
    let xfsz_was = disposition(libc::SIGXFSZ, libc::SIG_IGN);
    // SAFETY: plain calls; descriptors are checked.
    let parent = unsafe { libc::getppid() };
    let parent_fd = unsafe { libc::syscall(seccomp::SYS_PIDFD_OPEN, parent, 0) } as i32;
    if unsafe { libc::getppid() } != parent {
        unsafe { libc::_exit(1) };
    }
    let mut pair = [0i32; 2];
    if unsafe { libc::socketpair(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC, 0, pair.as_mut_ptr()) } != 0 {
        say(format!("haskap: refusing to run without the exec check: {}\n", os_error_text(errno())).as_bytes());
        unsafe { libc::_exit(126) };
    }
    let (ours, theirs) = (pair[0], pair[1]);
    let set = handled();
    unsafe { libc::sigprocmask(libc::SIG_BLOCK, &set, std::ptr::null_mut()) };
    let sfd = unsafe { libc::signalfd(-1, &set, libc::SFD_CLOEXEC) };
    // SAFETY: fork in a single-threaded process.
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        say(format!("haskap: refusing to run without the exec check: {}\n", os_error_text(errno())).as_bytes());
        unsafe { libc::_exit(126) };
    }
    if pid == 0 {
        // The command's process.
        unsafe {
            libc::close(chan);
            libc::close(ours);
            libc::close(sfd);
            if parent_fd >= 0 {
                libc::close(parent_fd);
            }
            disposition(libc::SIGPIPE, pipe_was);
            disposition(libc::SIGXFSZ, xfsz_was);
            libc::sigprocmask(libc::SIG_SETMASK, &start_mask, std::ptr::null_mut());
        }
        if via == 0 {
            let code = stage(theirs, &cmd);
            unsafe { libc::_exit(code) };
        }
        // Behind a wrapper (a memory scope's systemd-run): it execs this binary's stage.
        // SAFETY: clearing close-on-exec on our own descriptor.
        unsafe { libc::fcntl(theirs, libc::F_SETFD, 0) };
        let mut argv: Vec<Vec<u8>> = cmd[..via].to_vec();
        argv.push(me.clone());
        argv.push(b"--stage".to_vec());
        argv.push(b"--fd".to_vec());
        argv.push(theirs.to_string().into_bytes());
        argv.push(b"--".to_vec());
        argv.extend_from_slice(&cmd[via..]);
        let c: Vec<CString> = argv.iter().map(|a| procfs::cpath(a)).collect();
        let mut ptrs: Vec<*const libc::c_char> = c.iter().map(|a| a.as_ptr()).collect();
        ptrs.push(std::ptr::null());
        // SAFETY: ptrs is a NULL-terminated array of valid C strings.
        unsafe { libc::execvp(ptrs[0], ptrs.as_ptr()) };
        let e = errno();
        let mut line = b"haskap: could not run ".to_vec();
        line.extend_from_slice(&pystr::utf8_replace(&pystr::repr(&pystr::fsdecode(&argv[0]))));
        line.extend_from_slice(format!(": {}\n", os_error_text(e)).as_bytes());
        say(&line);
        unsafe { libc::_exit(127) };
    }
    procfs::close(theirs);
    // From here on nothing of the command's standard streams is held here.
    // SAFETY: /dev/null replaces this process's own standard streams.
    unsafe {
        let null = libc::open(c"/dev/null".as_ptr(), libc::O_RDWR | libc::O_CLOEXEC);
        if null >= 0 {
            for fd in 0..3 {
                libc::dup3(null, fd, 0);
            }
            if null > 2 {
                libc::close(null);
            }
        }
    }
    close_others(&[chan, ours, sfd, parent_fd]);
    // The listener from the stage.
    let got = match recv_fds(ours, 1) {
        Ok((b, fds)) if b.len() == 1 && fds.len() == 1 => Some((fds[0], b[0] == b'L')),
        Ok((_, fds)) => {
            fds.iter().for_each(|&f| procfs::close(f));
            None
        }
        Err(_) => None,
    };
    let Some((listener, killable)) = got else {
        procfs::close(chan);
        procfs::close(ours);
        mirror(wait_child(pid));
    };
    // ExecGuard learns the listener came and sends its configuration (and the record).
    let mut cfg_bytes: Vec<u8> = Vec::new();
    let mut record: Option<i32> = None;
    let mut config_ok = write_all(chan, if killable { b"L" } else { b"l" });
    while config_ok && !cfg_bytes.contains(&b'\n') {
        match recv_fds(chan, 65536) {
            Ok((b, fds)) if !b.is_empty() => {
                for f in fds {
                    if record.is_none() {
                        record = Some(f);
                    } else {
                        procfs::close(f);
                    }
                }
                cfg_bytes.extend_from_slice(&b);
            }
            _ => config_ok = false,
        }
    }
    let line_end = cfg_bytes.iter().position(|&b| b == b'\n').unwrap_or(cfg_bytes.len());
    let cfg = if config_ok { pyjson::loads(&cfg_bytes[..line_end]).ok() } else { None };
    let Some(cfg) = cfg else {
        // ExecGuard never took it: the stage runs nothing.
        procfs::close(listener);
        procfs::close(ours);
        procfs::close(chan);
        if let Some(r) = record {
            procfs::close(r);
        }
        mirror(wait_child(pid));
    };
    let mut pending: Vec<u8> = cfg_bytes[(line_end + 1).min(cfg_bytes.len())..].to_vec();
    let g = Arc::new(configure(&cfg, killable, record));
    g.listener.store(listener, Ordering::SeqCst);
    write_all(ours, b"K");
    procfs::close(ours);
    let mut chan_open = write_all(chan, b"K");
    if !chan_open {
        close_guard(&g);
        procfs::close(chan);
    }
    let mut ended: Option<(i32, std::time::Instant)> = None;
    loop {
        let listening = !g.closed.load(Ordering::SeqCst) && ended.is_none();
        let lfd = if listening { g.listener.load(Ordering::SeqCst) } else { -1 };
        let mut fds = [
            libc::pollfd { fd: lfd, events: libc::POLLIN, revents: 0 },
            libc::pollfd { fd: if chan_open { chan } else { -1 }, events: libc::POLLIN, revents: 0 },
            libc::pollfd { fd: sfd, events: libc::POLLIN, revents: 0 },
            libc::pollfd { fd: parent_fd, events: libc::POLLIN, revents: 0 },
        ];
        let timeout = match ended {
            Some((status, until)) => {
                if *g.active.lock().unwrap() == 0 || std::time::Instant::now() >= until {
                    g.kill_held();
                    if chan_open {
                        // ExecGuard.close reads its counts after this process has ended.
                        write_all(chan, &counts_line(&g));
                    }
                    mirror(status);
                }
                5
            }
            None => -1,
        };
        // SAFETY: fds is a valid array of pollfds.
        let n = unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as _, timeout) };
        if n < 0 {
            continue;
        }
        if fds[0].revents & libc::POLLIN != 0 {
            if let Some(note) = seccomp::recv(lfd) {
                dispatch(&g, note);
            }
        } else if fds[0].revents & (libc::POLLHUP | libc::POLLERR | libc::POLLNVAL) != 0 {
            // No process holds the filter any more.
            close_listener_only(&g);
        }
        if fds[1].revents != 0 {
            let mut buf = [0u8; 65536];
            // SAFETY: buf is valid for its length.
            let k = unsafe { libc::recv(chan, buf.as_mut_ptr() as *mut _, buf.len(), 0) };
            if k <= 0 {
                close_guard(&g);
                procfs::close(chan);
                chan_open = false;
            } else {
                pending.extend_from_slice(&buf[..k as usize]);
                while let Some(i) = pending.iter().position(|&b| b == b'\n') {
                    let line: Vec<u8> = pending.drain(..=i).collect();
                    let Ok(msg) = pyjson::loads(&line[..line.len() - 1]) else { continue };
                    match msg.get("op").and_then(V::as_str).map(|s| pystr::lossy(s)).as_deref() {
                        Some("trust") => {
                            if let Some(argv) = strings(msg.get("argv")) {
                                g.trusted.lock().unwrap().insert(argv, ident(msg.get("ident")));
                            }
                            write_all(chan, b"t");
                        }
                        Some("close") => {
                            close_guard(&g);
                            write_all(chan, &counts_line(&g));
                            procfs::close(chan);
                            chan_open = false;
                            break;
                        }
                        _ => {}
                    }
                }
            }
        }
        if fds[2].revents & libc::POLLIN != 0 {
            // SAFETY: signalfd_siginfo is plain data, read whole from the signalfd.
            let mut si: libc::signalfd_siginfo = unsafe { std::mem::zeroed() };
            let size = std::mem::size_of::<libc::signalfd_siginfo>();
            let k = unsafe { libc::read(sfd, &mut si as *mut _ as *mut _, size) };
            if k as usize == size {
                let sig = si.ssi_signo as i32;
                if sig == libc::SIGCHLD {
                    let mut status = 0;
                    // SAFETY: waitpid on our own child.
                    if unsafe { libc::waitpid(pid, &mut status, libc::WNOHANG) } == pid && ended.is_none() {
                        close_guard(&g);
                        ended = Some((status, std::time::Instant::now() + std::time::Duration::from_secs_f64(END_GRACE)));
                    }
                } else if si.ssi_pid as i32 == parent {
                    // SAFETY: forwarding a signal to our own child.
                    unsafe { libc::kill(pid, sig) };
                }
            }
        }
        if fds[3].revents != 0 {
            // ExecGuard's process has ended: so has the check (as when its thread ended).
            unsafe { libc::_exit(1) };
        }
    }
}

// The listener has no holder left: it is closed (once no check uses it).
fn close_listener_only(g: &Arc<Guard>) {
    g.closed.store(true, Ordering::SeqCst);
    let active = g.active.lock().unwrap();
    if *active == 0 {
        g.drop_listener();
    }
}

// Closes every descriptor of this process but ``keep`` (the command's own descriptors are
// the child's alone, as the helper exec'd away from them).
fn close_others(keep: &[i32]) {
    let Ok(dir) = std::fs::read_dir("/proc/self/fd") else { return };
    let fds: Vec<i32> = dir.filter_map(|e| e.ok()?.file_name().to_str()?.parse().ok()).collect();
    for fd in fds {
        if fd > 2 && !keep.contains(&fd) {
            procfs::close(fd);
        }
    }
}

// The test mode: one JSON request per line on stdin, one JSON answer per line on stdout,
// for tests/entries/test_exec_guard_rust.py to compare with Python.
fn selftest() -> i32 {
    let stdin = std::io::stdin();
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    let strs = |v: &[S]| V::List(v.iter().map(|x| V::Str(x.clone())).collect());
    for line in stdin.lock().split(b'\n') {
        let Ok(line) = line else { break };
        let Ok(req) = pyjson::loads(&line) else {
            let _ = out.write_all(b"{\"error\": \"unreadable\"}\n");
            continue;
        };
        let op = req.get("op").and_then(V::as_str).map(|s| pystr::lossy(s)).unwrap_or_default();
        let s = |k: &str| req.get(k).and_then(V::as_str).cloned().unwrap_or_default();
        let hex = |k: &str| -> Vec<u8> {
            let h = pystr::lossy(&s(k));
            (0..h.len() / 2).filter_map(|i| u8::from_str_radix(&h[2 * i..2 * i + 2], 16).ok()).collect()
        };
        let answer = match op.as_str() {
            "classify" => {
                let c = s("command");
                let segs = classify::segments(&c);
                let triggers = classify::classify_segments(&c, &segs);
                V::Dict(vec![
                    (pystr::s("plain"), V::Bool(classify::plain(&c, &s("name"), req.get("shell") == Some(&V::Bool(true))))),
                    (pystr::s("triggers"), V::List(triggers.iter().map(|t| V::Str(pystr::s(t))).collect())),
                    (pystr::s("segments"), V::List(segs.iter().map(|(w, sep)| V::List(vec![strs(w), V::Str(sep.clone())])).collect())),
                    (pystr::s("tokens"), match classify::shlex_tokens(&c) {
                        Ok(t) => strs(&t),
                        Err(()) => V::Null,
                    }),
                ])
            }
            "command" => {
                let argv = strings(req.get("argv")).unwrap_or_default();
                let name = s("name");
                V::Dict(vec![
                    (pystr::s("command"), V::Str(classify::command_of(&name, &argv))),
                    (pystr::s("script"), match classify::shell_script(&name, &argv) {
                        Some(x) => V::Str(x),
                        None => V::Null,
                    }),
                ])
            }
            "decode" => V::Dict(vec![(pystr::s("s"), V::Str(pystr::fsdecode(&hex("hex"))))]),
            "repr" => V::Dict(vec![(pystr::s("repr"), V::Str(pystr::repr(&s("s"))))]),
            "float" => {
                let bits = u64::from_str_radix(&pystr::lossy(&s("bits")), 16).unwrap_or(0);
                let x = f64::from_bits(bits);
                V::Dict(vec![
                    (pystr::s("repr"), V::Str(pystr::s(&pystr::float_repr(x)))),
                    (pystr::s("r6"), V::Str(pystr::s(&pystr::float_repr(pystr::round(x, 6))))),
                    (pystr::s("r3"), V::Str(pystr::s(&pystr::float_repr(pystr::round(x, 3))))),
                ])
            }
            "answer" => match risk::read_answer(&hex("hex")) {
                Ok((a, r)) => V::Dict(vec![(pystr::s("allowed"), V::Bool(a)), (pystr::s("reason"), V::Str(r))]),
                Err(name) => V::Dict(vec![(pystr::s("raised"), V::Str(pystr::s(&name)))]),
            },
            "tables" => {
                let t = |r: &[(u32, u32)]| V::List(r.iter().map(|&(a, b)| V::List(vec![V::Int(a.to_string()), V::Int(b.to_string())])).collect());
                V::Dict(vec![
                    (pystr::s("unicode"), V::Str(pystr::s(pytables::UNICODE_VERSION))),
                    (pystr::s("word"), t(pytables::WORD)),
                    (pystr::s("digit"), t(pytables::DIGIT)),
                    (pystr::s("space"), t(pytables::SPACE)),
                    (pystr::s("printable"), t(pytables::PRINTABLE)),
                ])
            }
            "program" => V::List(seccomp::program(&seccomp::ARCH).iter().map(|&(c, jt, jf, k)| {
                V::List(vec![V::Int(c.to_string()), V::Int(jt.to_string()), V::Int(jf.to_string()), V::Int(k.to_string())])
            }).collect()),
            _ => V::Dict(vec![(pystr::s("error"), V::Str(pystr::s("unknown op")))]),
        };
        let mut b = Vec::new();
        pyjson::dumps(&mut b, &answer);
        b.push(b'\n');
        let _ = out.write_all(&b);
    }
    let _ = out.flush();
    0
}

// The entry point (no Rust runtime start-up: the standard descriptors and signal
// dispositions stay exactly as the parent left them, as they did for the Python helper).
#[no_mangle]
pub extern "C" fn main(argc: libc::c_int, argv: *const *const libc::c_char) -> libc::c_int {
    // SAFETY: the C runtime passes argc valid C strings.
    let args: Vec<Vec<u8>> = (0..argc as usize)
        .map(|i| unsafe { CStr::from_ptr(*argv.add(i)) }.to_bytes().to_vec())
        .collect();
    let rest = &args[1.min(args.len())..];
    if rest.first().map(|a| a.as_slice()) == Some(b"--selftest") {
        return selftest();
    }
    if rest.first().map(|a| a.as_slice()) == Some(b"--stage") {
        let Some(fd) = pair(rest, 1, b"--fd").and_then(fd_arg) else {
            say(USAGE);
            return 2;
        };
        if rest.get(3).map(|a| a.as_slice()) != Some(b"--") || rest.len() < 5 {
            say(USAGE);
            return 2;
        }
        return stage(fd, &rest[4..]);
    }
    let Some(chan) = pair(rest, 0, b"--fd").and_then(fd_arg) else {
        say(USAGE);
        return 2;
    };
    let (via, at) = match pair(rest, 2, b"--via") {
        Some(k) => match std::str::from_utf8(k).ok().and_then(|k| k.parse::<usize>().ok()) {
            Some(k) => (k, 4),
            None => {
                say(USAGE);
                return 2;
            }
        },
        None => (0, 2),
    };
    if rest.get(at).map(|a| a.as_slice()) != Some(b"--") || rest.len() < at + 2 || rest.len() < at + 2 + via {
        say(USAGE);
        return 2;
    }
    let me = if args[0].starts_with(b"/") {
        args[0].clone()
    } else {
        procfs::readlink("/proc/self/exe").unwrap_or_else(|_| args[0].clone())
    };
    supervise(chan, via, rest[at + 1..].to_vec(), me)
}
