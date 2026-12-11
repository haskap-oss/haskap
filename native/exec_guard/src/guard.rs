// native/exec_guard/src/guard.rs
// Purpose: The supervisor of one jailed launch, ported line for line from
//   harness/runtime/execve_guard.py's ExecGuard (_handle, _decide, _trusted_launch, _tell,
//   _row, _write), _resolve and _shebang, _filename and _Verify: it reads each exec's path
//   and arguments from the asking thread's memory, resolves its program as the jail sees
//   it, decides (trusted launch, allow-cache, the deterministic step, the risk service),
//   answers, records the JSONL audit row and verifies the new image before it runs.
// Used by: main.rs (one Guard per launch; a thread per notification runs Guard::handle).

use crate::classify::{command_of, plain, shell_script};
use crate::procfs::{self, Image};
use crate::pystr::{self, basename, os_error_name, strerror, S};
use crate::risk::{self, Answer};
use crate::seccomp::{self, Notif, ARCH, SYS_PIDFD_GETFD, SYS_PIDFD_OPEN};
use std::collections::{BTreeMap, HashMap};
use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

// What one exec may carry before it is refused as unreadable.
const MAX_ARGS: usize = 1 << 16;
const MAX_ARGV_BYTES: i64 = 4 << 20;
// How much of each argument, and how many, the audit record keeps.
const RECORD_ARG_CHARS: usize = 2_000;
const RECORD_ARGS: usize = 200;
// Commands the deterministic step allowed, remembered (most recent first).
pub const CACHE_SIZE: usize = 8_192;
// How long a process's refused command is refused again without asking, in seconds.
const REFUSED_MEMO: f64 = 5.0;
// How long an allowed exec is watched for having happened, in seconds.
const VERIFY_LIMIT: f64 = 30.0;
const PAGE: u64 = 4096;
const AT_FDCWD: i32 = -100;
const AT_EMPTY_PATH: u64 = 0x1000;

// Why a handler gave up: the name of the Python exception the reference would have raised.
pub type Raise = String;

// Who decides what the deterministic step does not allow.
pub enum Decider {
    // No service: refused ("no-service").
    Nothing,
    // A socket speaking risk_client's protocol: the run's risk service, or (bridge) a
    // decide function ExecGuard serves; timeout None waits forever.
    Socket { path: S, timeout: Option<f64>, bridge: bool },
}

// What the program of one exec is, as the jail sees it (execve_guard._Program).
#[derive(Clone, Default)]
pub struct Program {
    pub shown: S,
    pub real: S,
    pub ident: Option<(u64, u64)>,
    pub why: S,
    pub errno: i32,
    pub anonymous: bool,
    pub script: Vec<(u64, u64)>,
}

impl Program {
    // Returns: A program known only by the path asked.
    fn new(shown: S) -> Program {
        Program { shown, ..Default::default() }
    }

    // Returns: The name the program is classified by: its file's name, else the path's.
    fn name(&self) -> &[u32] {
        basename(if self.real.is_empty() { &self.shown } else { &self.real })
    }

    // Records an OSError from resolving: its text and errno.
    fn failed(&mut self, e: i32, why: Option<&str>) {
        self.why = pystr::s(&why.map(str::to_string).unwrap_or_else(|| strerror(e)));
        if self.why.is_empty() {
            self.why = pystr::s("unreadable");
        }
        self.errno = e;
    }
}

// The commands the deterministic step allowed: an LRU of CACHE_SIZE (an OrderedDict).
#[derive(Default)]
struct Cache {
    stamp: HashMap<S, u64>,
    order: BTreeMap<u64, S>,
    next: u64,
}

impl Cache {
    // Returns: Whether command is cached; a hit moves it to the newest end.
    fn hit(&mut self, command: &S) -> bool {
        let Some(old) = self.stamp.get(command).copied() else { return false };
        self.order.remove(&old);
        self.next += 1;
        self.order.insert(self.next, command.clone());
        self.stamp.insert(command.clone(), self.next);
        true
    }

    // Adds command (left where it is when already there), dropping the oldest past the size.
    fn add(&mut self, command: &S) {
        if !self.stamp.contains_key(command) {
            self.next += 1;
            self.order.insert(self.next, command.clone());
            self.stamp.insert(command.clone(), self.next);
        }
        while self.stamp.len() > CACHE_SIZE {
            let (&k, _) = self.order.iter().next().unwrap();
            let c = self.order.remove(&k).unwrap();
            self.stamp.remove(&c);
        }
    }
}

// The state shared by the cache's lock in Python: the cache and the refused memo.
#[derive(Default)]
struct Memory {
    cache: Cache,
    refused: HashMap<(i32, S), (Instant, S)>,
}

// The supervisor of one launch (ExecGuard).
pub struct Guard {
    pub agent: S,
    pub enforce: bool,
    // The filters a process of the tree has unmarked (None: none is marked).
    pub unmarked: Option<i64>,
    pub decide: Decider,
    pub killable: bool,
    pub trusted: Mutex<HashMap<Vec<S>, Option<(u64, u64)>>>,
    memory: Mutex<Memory>,
    pending: Mutex<HashMap<i32, Arc<Verify>>>,
    out: Mutex<Option<i32>>,
    pub listener: AtomicI32,
    // Handlers still using the listener, and whether close has come.
    pub active: Mutex<usize>,
    pub closed: AtomicBool,
    pub counts: Mutex<BTreeMap<&'static str, u64>>,
}

// Returns: time.time() as Python computes it (nanoseconds over 1e9, as a float).
fn now_ts() -> f64 {
    let d = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default();
    let ns = d.as_nanos();
    if ns % 1_000_000_000 == 0 { (ns / 1_000_000_000) as f64 } else { ns as f64 / 1e9 }
}

// Returns: The first ``n`` code points of s (s[:n]).
fn cut(s: &[u32], n: usize) -> &[u32] {
    &s[..s.len().min(n)]
}

impl Guard {
    // Returns: A supervisor with the given configuration (nothing is started).
    pub fn new(agent: S, enforce: bool, unmarked: Option<i64>, decide: Decider, killable: bool,
               record: Option<i32>) -> Guard {
        Guard {
            agent,
            enforce,
            unmarked,
            decide,
            killable,
            trusted: Mutex::new(HashMap::new()),
            memory: Mutex::new(Memory::default()),
            pending: Mutex::new(HashMap::new()),
            out: Mutex::new(record),
            listener: AtomicI32::new(-1),
            active: Mutex::new(0),
            closed: AtomicBool::new(false),
            counts: Mutex::new(BTreeMap::new()),
        }
    }

    // Counts one outcome (ExecGuard.counts).
    fn count(&self, what: &'static str) {
        *self.counts.lock().unwrap().entry(what).or_insert(0) += 1;
    }

    // Returns: Whether process tid's execs are refused when the check refuses them.
    fn enforcing(&self, tid: i32) -> bool {
        if self.enforce {
            return true;
        }
        let Some(unmarked) = self.unmarked else { return false };
        matches!(procfs::filters(&tid.to_string()), Some(n) if n > unmarked)
    }

    // Closes the record: nothing more is written (ExecGuard.close).
    pub fn close_record(&self) {
        let mut out = self.out.lock().unwrap();
        if let Some(fd) = out.take() {
            procfs::close(fd);
        }
    }

    // Closes the listener (the caller holds ``active``'s lock).
    pub fn drop_listener(&self) {
        let fd = self.listener.swap(-1, Ordering::SeqCst);
        if fd >= 0 {
            procfs::close(fd);
        }
    }

    // Kills every process whose exec is still held for verification (the supervisor is
    // ending, so it could never be let go after its check).
    pub fn kill_held(&self) {
        for v in self.pending.lock().unwrap().values() {
            if *v.held.lock().unwrap() && !*v.done.lock().unwrap() {
                // SAFETY: plain signal.
                unsafe { libc::kill(v.tgid, libc::SIGKILL) };
            }
        }
    }

    // Answers notification nid on the listener.
    fn answer(&self, nid: u64, error: i32) {
        seccomp::answer(self.listener.load(Ordering::SeqCst), nid, error);
    }

    // Returns: Whether notification nid is still waiting.
    fn valid(&self, nid: u64) -> bool {
        seccomp::valid(self.listener.load(Ordering::SeqCst), nid)
    }

    // Decides and answers one exec (ExecGuard._handle); any failure refuses (EPERM).
    pub fn handle(self: &Arc<Self>, n: Notif) {
        let (nid, tid) = (n.id, n.pid as i32);
        if let Err(name) = self.handle_inner(&n) {
            let row = self.row(tid, "deny", &Program::default(), &[], &[], "error",
                               &pystr::s(&format!("the check failed ({name})")), 0.0, "", &[]);
            let _ = self.write(&row);
            self.answer(nid, libc::EPERM);
        }
    }

    // The body of handle; an Err is the exception the reference's except clause catches.
    fn handle_inner(self: &Arc<Self>, n: &Notif) -> Result<(), Raise> {
        let (nid, tid, nr) = (n.id, n.pid as i32, n.nr);
        let execveat = nr == ARCH.execveat;
        if tid == 0 {
            self.answer(nid, libc::EPERM);
            return Ok(());
        }
        let tgid = procfs::tgid_of(tid);
        // The process's previous exec is verified first: it is waiting in this one, so what
        // runs now is what that exec started.
        let earlier = self.pending.lock().unwrap().remove(&tgid);
        if let Some(earlier) = earlier {
            earlier.finish(self, procfs::image(tgid))?;
        }
        let dirfd = if execveat { (n.args[0] & 0xFFFF_FFFF) as u32 as i32 } else { AT_FDCWD };
        let (pptr, aptr) = if execveat { (n.args[1], n.args[2]) } else { (n.args[0], n.args[1]) };
        let flags = if execveat { n.args[4] } else { 0 };
        let mem = procfs::open(&format!("/proc/{tid}/mem"), libc::O_RDONLY | libc::O_CLOEXEC)
            .map_err(|e| os_error_name(e).to_string())?;
        let read = read_exec(mem, pptr, aptr);
        procfs::close(mem);
        let (path_b, argv_b) = match read {
            Ok(r) => r,
            Err(ReadFail::Os(code)) => {
                if self.valid(nid) {
                    self.write(&self.row(tid, "deny", &Program::default(), &[], &[], "unreadable",
                                         &pystr::s("its path or arguments could not be read"), 0.0, "", &[]))?;
                }
                self.answer(nid, code);
                return Ok(());
            }
            Err(ReadFail::Long(what)) => {
                if self.valid(nid) {
                    self.write(&self.row(tid, "deny", &Program::default(), &[], &[], "unreadable",
                                         &pystr::s(&format!("its path or arguments are {what}")), 0.0, "", &[]))?;
                }
                self.answer(nid, libc::E2BIG);
                return Ok(());
            }
        };
        let path = pystr::fsdecode(&path_b);
        let argv: Vec<S> = argv_b.iter().map(|a| pystr::fsdecode(a)).collect();
        if !self.valid(nid) {
            return Ok(()); // gone: the read may not be its memory
        }
        let enforce = self.enforcing(tid);
        let prog = resolve(tid, dirfd, &path, &path_b, flags);
        if (prog.errno == libc::ENOENT || prog.errno == libc::ENOTDIR) && flags & AT_EMPTY_PATH == 0 {
            self.count("missing");
            self.answer(nid, prog.errno);
            return Ok(());
        }
        let started = Instant::now();
        let (mut allowed, reason, via, command);
        if prog.anonymous {
            (allowed, reason, via) = (false, pystr::s("a program with no file on disk"), "anonymous");
            command = command_of(prog.name(), &argv);
        } else if self.trusted_launch(&path, &argv, &prog) {
            (allowed, reason, via) = (true, pystr::s("started by Haskap"), "launch");
            command = command_of(prog.name(), &argv);
        } else {
            (allowed, reason, via, command) = self.decide(&prog, &argv, &format!("/proc/{tid}/cwd"), tgid, enforce)?;
        }
        let ms = pystr::round(started.elapsed().as_secs_f64() * 1000.0, 3);
        if !enforce {
            let would = if via == "audit" { "ask" } else if allowed { "allow" } else { "deny" };
            self.write(&self.row(tid, "allow", &prog, &argv, &command, via, &reason, ms, would, &path))?;
            allowed = true;
        } else {
            self.write(&self.row(tid, if allowed { "allow" } else { "deny" }, &prog, &argv, &command, via,
                                 &reason, ms, "", &path))?;
        }
        self.count(if allowed { "allow" } else { "deny" });
        if !allowed {
            tell(tgid, &prog, &reason);
            self.answer(nid, libc::EPERM);
            return Ok(());
        }
        // With a killable wait the asking thread, still in this call, takes the SIGSTOP on
        // its way back to user space, so the new image stops before its first instruction.
        // SAFETY: tgkill with integer arguments.
        let held = self.killable && enforce
            && unsafe { libc::syscall(ARCH.tgkill, tgid, tid, libc::SIGSTOP) } == 0;
        let check = Arc::new(Verify {
            tid,
            tgid,
            nr,
            prog,
            argv,
            filename: filename(&path, dirfd, flags),
            before: procfs::image(tgid),
            held: Mutex::new(held),
            enforce,
            done: Mutex::new(false),
        });
        self.pending.lock().unwrap().insert(tgid, check.clone());
        self.answer(nid, 0);
        let r = check.watch(self);
        {
            let mut p = self.pending.lock().unwrap();
            if p.get(&tgid).is_some_and(|c| Arc::ptr_eq(c, &check)) {
                p.remove(&tgid);
            }
        }
        r
    }

    // Whether this exec is one Haskap launches itself (ExecGuard._trusted_launch).
    fn trusted_launch(&self, path: &[u32], argv: &[S], prog: &Program) -> bool {
        let trusted = self.trusted.lock().unwrap();
        let Some(ident) = trusted.get(argv) else { return false };
        if argv.is_empty() || path != &argv[0][..] {
            return false;
        }
        match ident {
            None => true,
            Some(i) => prog.ident == Some(*i) || prog.script.contains(i),
        }
    }

    // Decides one exec (ExecGuard._decide).
    // Returns: (allowed, reason, how, the command decided on).
    fn decide(&self, prog: &Program, argv: &[S], cwd_link: &str, tgid: i32, enforce: bool)
              -> Result<(bool, S, &'static str, S), Raise> {
        let empty = S::new();
        let names: [&[u32]; 3] = [prog.name(), basename(&prog.shown),
                                  if argv.is_empty() { &empty } else { basename(&argv[0]) }];
        let mut pairs: Vec<(S, S)> = Vec::new();
        for n in names {
            if !n.is_empty() {
                let c = command_of(n, argv);
                if !pairs.iter().any(|(k, _)| *k == c) {
                    pairs.push((c, n.to_vec()));
                }
            }
        }
        if pairs.is_empty() {
            pairs.push((command_of(&[], argv), S::new()));
        }
        let mut hit = true;
        let mut ask = S::new();
        for (command, name) in &pairs {
            if self.memory.lock().unwrap().cache.hit(command) {
                continue;
            }
            hit = false;
            if plain(command, name, shell_script(name, argv).is_some()) {
                self.memory.lock().unwrap().cache.add(command);
            } else if ask.is_empty() {
                ask = command.clone();
            }
        }
        if ask.is_empty() {
            return Ok((true,
                       pystr::s(if hit { "allowed before (no risky pattern)" } else { "No risky-action pattern found." }),
                       if hit { "cache" } else { "classify" }, pairs[0].0.clone()));
        }
        if !enforce {
            return Ok((false, pystr::s("would be asked of the safety check"), "audit", ask));
        }
        let (path, timeout, bridge) = match &self.decide {
            Decider::Nothing => {
                return Ok((false, pystr::s("Haskap's safety check is not reachable for this entry"), "no-service", ask));
            }
            Decider::Socket { path, timeout, bridge } => (path, *timeout, *bridge),
        };
        let now = Instant::now();
        let memo = {
            let mut m = self.memory.lock().unwrap();
            m.refused.retain(|_, (t, _)| now.saturating_duration_since(*t).as_secs_f64() <= REFUSED_MEMO);
            m.refused.get(&(tgid, ask.clone())).map(|(_, r)| r.clone())
        };
        if let Some(reason) = memo {
            return Ok((false, reason, "refused-before", ask));
        }
        let cwd = procfs::readlink(cwd_link).map(|b| pystr::fsdecode(&b)).unwrap_or_default();
        let (allowed, reason) = match risk::ask(&ask, &cwd, path, timeout, bridge) {
            Answer::Given(a, r) => (a, r),
            Answer::Raised(name) => return Err(name),
        };
        if !allowed && tgid != 0 {
            self.memory.lock().unwrap().refused.insert((tgid, ask.clone()), (Instant::now(), reason.clone()));
        }
        Ok((allowed, reason, "service", ask))
    }

    // Returns: One audit row, as json.dumps(row, ensure_ascii=False) + "\n", UTF-8 with
    //   "replace" (ExecGuard._row and _write's encoding).
    #[allow(clippy::too_many_arguments)]
    fn row(&self, pid: i32, decision: &str, prog: &Program, argv: &[S], command: &[u32], via: &str,
           reason: &[u32], ms: f64, would: &str, path: &[u32]) -> Vec<u8> {
        let mut o = Vec::with_capacity(256);
        o.extend_from_slice(b"{\"event\": \"exec\", \"ts\": ");
        o.extend_from_slice(pystr::float_repr(pystr::round(now_ts(), 6)).as_bytes());
        o.extend_from_slice(b", \"agent\": ");
        pystr::json_str(&mut o, &self.agent);
        o.extend_from_slice(format!(", \"pid\": {pid}, \"decision\": ").as_bytes());
        pystr::json_str(&mut o, &pystr::s(decision));
        o.extend_from_slice(b", \"via\": ");
        pystr::json_str(&mut o, &pystr::s(via));
        o.extend_from_slice(b", \"reason\": ");
        pystr::json_str(&mut o, cut(reason, 1000));
        o.extend_from_slice(b", \"path\": ");
        pystr::json_str(&mut o, if path.is_empty() { &prog.shown } else { path });
        o.extend_from_slice(b", \"program\": ");
        pystr::json_str(&mut o, &prog.real);
        o.extend_from_slice(format!(", \"argc\": {}, \"argv\": [", argv.len()).as_bytes());
        for (i, a) in argv.iter().take(RECORD_ARGS).enumerate() {
            if i > 0 {
                o.extend_from_slice(b", ");
            }
            pystr::json_str(&mut o, cut(a, RECORD_ARG_CHARS));
        }
        o.extend_from_slice(b"], \"command\": ");
        pystr::json_str(&mut o, cut(command, RECORD_ARG_CHARS * 4));
        o.extend_from_slice(b", \"check_ms\": ");
        o.extend_from_slice(pystr::float_repr(ms).as_bytes());
        if !prog.why.is_empty() {
            o.extend_from_slice(b", \"unresolved\": ");
            pystr::json_str(&mut o, &prog.why);
        }
        if !would.is_empty() {
            o.extend_from_slice(b", \"mode\": \"audit\", \"would\": ");
            pystr::json_str(&mut o, &pystr::s(would));
        }
        o.extend_from_slice(b"}\n");
        o
    }

    // Appends one row to the audit record, when there is one. Errors: the write's OSError.
    fn write(&self, row: &[u8]) -> Result<(), Raise> {
        let out = self.out.lock().unwrap();
        if let Some(fd) = *out {
            // SAFETY: row is valid for its length; fd is the record's.
            if unsafe { libc::write(fd, row.as_ptr() as *const _, row.len()) } < 0 {
                return Err(os_error_name(pystr::errno()).to_string());
            }
        }
        Ok(())
    }
}

// Why the path or arguments of an exec could not be read: the errno to answer with
// (EFAULT or EPERM), or what was too long.
enum ReadFail {
    Os(i32),
    Long(&'static str),
}

// Returns: The errno an OSError of errno e (or a wild pointer: None) is answered with.
fn read_errno(e: Option<i32>) -> ReadFail {
    match e {
        None | Some(libc::EIO) | Some(libc::EFAULT) => ReadFail::Os(libc::EFAULT),
        Some(_) => ReadFail::Os(libc::EPERM),
    }
}

// Returns: ``size`` bytes read at ``addr`` of an open /proc/TID/mem (os.pread), or what
//   failed: Some(errno), or None for an address past what an offset can hold.
fn pread(mem: i32, size: u64, addr: u64) -> Result<Vec<u8>, Option<i32>> {
    if addr > i64::MAX as u64 {
        return Err(None);
    }
    let mut buf = vec![0u8; size as usize];
    // SAFETY: buf is valid for size bytes.
    let n = unsafe { libc::pread(mem, buf.as_mut_ptr() as *mut _, size as usize, addr as i64) };
    if n < 0 {
        return Err(Some(pystr::errno()));
    }
    buf.truncate(n as usize);
    Ok(buf)
}

// Returns: The NUL-terminated string at addr, at most limit bytes (_cstring).
fn cstring(mem: i32, addr: u64, limit: i64) -> Result<Vec<u8>, ReadFail> {
    let mut out: Vec<u8> = Vec::new();
    while out.len() as i64 <= limit {
        let at = addr.checked_add(out.len() as u64).ok_or(ReadFail::Os(libc::EFAULT))?;
        let chunk = pread(mem, PAGE - at % PAGE, at).map_err(read_errno)?;
        if chunk.is_empty() {
            return Err(ReadFail::Os(libc::EFAULT));
        }
        if let Some(end) = chunk.iter().position(|&b| b == 0) {
            out.extend_from_slice(&chunk[..end]);
            return Ok(out);
        }
        out.extend_from_slice(&chunk);
    }
    Err(ReadFail::Long("too long"))
}

// Returns: The exec's path and its argument list (_cstring of the path, then _argv).
fn read_exec(mem: i32, pptr: u64, aptr: u64) -> Result<(Vec<u8>, Vec<Vec<u8>>), ReadFail> {
    let path = cstring(mem, pptr, 4096)?;
    let mut out: Vec<Vec<u8>> = Vec::new();
    if aptr == 0 {
        return Ok((path, out));
    }
    let mut total: i64 = 0;
    loop {
        if out.len() >= MAX_ARGS {
            return Err(ReadFail::Long("too many arguments"));
        }
        let at = aptr.checked_add(8 * out.len() as u64).ok_or(ReadFail::Os(libc::EFAULT))?;
        let raw = pread(mem, 8, at).map_err(read_errno)?;
        if raw.len() != 8 {
            return Err(ReadFail::Os(libc::EFAULT));
        }
        let ptr = u64::from_ne_bytes(raw[..8].try_into().unwrap());
        if ptr == 0 {
            return Ok((path, out));
        }
        let s = cstring(mem, ptr, MAX_ARGV_BYTES - total)?;
        total += s.len() as i64 + 1;
        out.push(s);
    }
}

// Returns: The program of an exec by thread tid, as the jail sees it (_resolve).
fn resolve(tid: i32, dirfd: i32, path: &S, path_b: &[u8], flags: u64) -> Program {
    if path.is_empty() && flags & AT_EMPTY_PATH != 0 {
        let mut prog = Program::new(pystr::s(&format!("/proc/self/fd/{dirfd}")));
        let link = format!("/proc/{tid}/fd/{dirfd}");
        let r = (|| -> Result<(), i32> {
            let target = pystr::fsdecode(&procfs::readlink(&link)?);
            prog.real = target.clone();
            let (dev, ino, mode) = procfs::stat(&link)?;
            prog.ident = Some((dev, ino));
            prog.anonymous = pystr::starts(&target, "/memfd:") || pystr::starts(&target, "memfd:")
                || pystr::ends(&target, " (deleted)") || !pystr::starts(&target, "/");
            if procfs::is_reg(mode) {
                shebang(&mut prog, tid, &link)?;
            }
            Ok(())
        })();
        if let Err(e) = r {
            prog.failed(e, None);
        }
        return prog;
    }
    if pystr::eq(path, "/proc/self/exe") || pystr::eq(path, "/proc/thread-self/exe") {
        let mut prog = Program::new(path.clone());
        let link = format!("/proc/{tid}/exe");
        let r = (|| -> Result<(), i32> {
            prog.real = pystr::fsdecode(&procfs::readlink(&link)?);
            let (dev, ino, mode) = procfs::stat(&link)?;
            prog.ident = Some((dev, ino));
            prog.anonymous = pystr::ends(&prog.real, " (deleted)") || !pystr::starts(&prog.real, "/");
            if procfs::is_reg(mode) {
                shebang(&mut prog, tid, &link)?;
            }
            Ok(())
        })();
        if let Err(e) = r {
            prog.failed(e, None);
        }
        return prog;
    }
    let mut prog = Program::new(path.clone());
    let mut why: Option<&str> = None;
    let r = (|| -> Result<(), i32> {
        let mut full = path_b.to_vec();
        if !path_b.starts_with(b"/") {
            let base = if dirfd == AT_FDCWD {
                procfs::readlink(&format!("/proc/{tid}/cwd"))?
            } else {
                procfs::readlink(&format!("/proc/{tid}/fd/{dirfd}"))?
            };
            if !base.starts_with(b"/") {
                why = Some("no directory");
                return Err(libc::ENOENT);
            }
            let end = base.iter().rposition(|&c| c != b'/').map(|i| i + 1).unwrap_or(0);
            full = base[..end].to_vec();
            full.push(b'/');
            full.extend_from_slice(path_b);
        }
        let root = procfs::open(&format!("/proc/{tid}/root"), libc::O_PATH | libc::O_DIRECTORY | libc::O_CLOEXEC)?;
        let fd = procfs::open_in_root(root, &full);
        procfs::close(root);
        let fd = fd?;
        let r = (|| -> Result<(), i32> {
            let (dev, ino, mode) = procfs::fstat(fd)?;
            prog.ident = Some((dev, ino));
            prog.real = pystr::fsdecode(&procfs::readlink(&format!("/proc/self/fd/{fd}"))?);
            if procfs::is_reg(mode) {
                shebang(&mut prog, tid, &format!("/proc/self/fd/{fd}"))?;
            }
            Ok(())
        })();
        procfs::close(fd);
        r
    })();
    if let Err(e) = r {
        prog.failed(e, why);
    }
    prog
}

// Records a script's interpreters (up to the kernel's four levels) on prog.script (_shebang).
// Errors: an fstat's errno (as the reference lets it propagate to _resolve).
fn shebang(prog: &mut Program, tid: i32, where_: &str) -> Result<(), i32> {
    let mut held: i32 = -1;
    let mut where_ = where_.to_string();
    let r = (|| -> Result<(), i32> {
        for _level in 0..4 {
            let Ok(head) = procfs::head(&where_, 256) else { return Ok(()) };
            let words: Vec<&[u8]> = if head.starts_with(b"#!") {
                let line = head[2..].split(|&c| c == b'\n').next().unwrap_or(&[]);
                line.split(|c| b" \t\n\r\x0b\x0c".contains(c)).filter(|w| !w.is_empty()).collect()
            } else {
                Vec::new()
            };
            if words.is_empty() {
                return Ok(());
            }
            let Ok(root) = procfs::open(&format!("/proc/{tid}/root"), libc::O_PATH | libc::O_DIRECTORY | libc::O_CLOEXEC)
            else { return Ok(()) };
            let fd = procfs::open_in_root(root, words[0]);
            procfs::close(root);
            let Ok(fd) = fd else { return Ok(()) };
            if held >= 0 {
                procfs::close(held);
            }
            held = fd;
            let (dev, ino, _) = procfs::fstat(fd)?;
            prog.script.push((dev, ino));
            where_ = format!("/proc/self/fd/{fd}");
        }
        Ok(())
    })();
    if held >= 0 {
        procfs::close(held);
    }
    r
}

// Returns: The name the kernel gives the program of an exec (_filename).
fn filename(path: &S, dirfd: i32, flags: u64) -> S {
    if pystr::starts(path, "/") || dirfd == AT_FDCWD {
        return path.clone();
    }
    if path.is_empty() && flags & AT_EMPTY_PATH != 0 {
        return pystr::s(&format!("/dev/fd/{dirfd}"));
    }
    let mut out = pystr::s(&format!("/dev/fd/{dirfd}/"));
    out.extend_from_slice(path);
    out
}

// Writes one line on the refused process's standard error, saying why (ExecGuard._tell).
fn tell(tgid: i32, prog: &Program, reason: &[u32]) {
    // SAFETY: raw syscalls with integer arguments; descriptors closed below.
    let pidfd = unsafe { libc::syscall(SYS_PIDFD_OPEN, tgid, 0) } as i32;
    if pidfd < 0 {
        return;
    }
    let theirs = unsafe { libc::syscall(SYS_PIDFD_GETFD, pidfd, 2, 0) } as i32;
    if theirs >= 0 {
        let mut p = libc::pollfd { fd: theirs, events: libc::POLLOUT, revents: 0 };
        // SAFETY: p is one valid pollfd.
        if unsafe { libc::poll(&mut p, 1, 500) } > 0 {
            let name: &[u32] = if prog.name().is_empty() { &prog.shown } else { prog.name() };
            let mut line = pystr::s("haskap: ");
            line.extend_from_slice(name);
            line.extend(pystr::s(" was not run (Operation not permitted): "));
            line.extend_from_slice(reason);
            line.push(0x0A);
            let mut b = pystr::utf8_replace(&line);
            b.truncate(libc::PIPE_BUF);
            // SAFETY: b is valid for its length.
            unsafe { libc::write(theirs, b.as_ptr() as *const _, b.len()) };
        }
        procfs::close(theirs);
    }
    procfs::close(pidfd);
}

// The verification of one allowed exec (execve_guard._Verify).
pub struct Verify {
    tid: i32,
    tgid: i32,
    nr: i32,
    prog: Program,
    argv: Vec<S>,
    filename: S,
    before: Option<Image>,
    held: Mutex<bool>,
    enforce: bool,
    done: Mutex<bool>,
}

// Returns: Whether a /proc/TID/syscall first field says "running" or the exec's number.
fn in_exec(state: &Option<Vec<u8>>, nr: i32) -> bool {
    match state {
        None => false,
        Some(s) => s == b"running" || *s == nr.to_string().into_bytes(),
    }
}

impl Verify {
    // Watches until the exec has happened or failed, the process is gone, or VERIFY_LIMIT.
    // The one difference from the Python's: the first look again comes after 25 µs, not
    // 200 µs (then doubling to 50 ms as there): a held program waits stopped until it is
    // seen, and most execs are done well inside 200 µs. What is decided is the same.
    fn watch(&self, g: &Guard) -> Result<(), Raise> {
        let mut delay = 0.000025f64;
        let deadline = Instant::now() + Duration::from_secs_f64(VERIFY_LIMIT);
        while !*self.done.lock().unwrap() && Instant::now() < deadline {
            let now = procfs::image(self.tgid);
            if now.is_none() {
                return self.finish(g, None);
            }
            let held = *self.held.lock().unwrap();
            if held {
                if matches!(procfs::state(self.tgid).as_deref(), Some(b"T") | Some(b"t")) {
                    // Its image as it is now that it has stopped.
                    return self.finish(g, procfs::image(self.tgid));
                }
            } else if now != self.before {
                return self.finish(g, now);
            } else {
                let state = procfs::syscall_of(self.tid);
                if state.is_none() {
                    return self.finish(g, procfs::image(self.tgid));
                }
                if !in_exec(&state, self.nr) {
                    return self.finish(g, None);
                }
            }
            std::thread::sleep(Duration::from_secs_f64(delay));
            delay = (delay * 2.0).min(0.05);
        }
        // Never let go unchecked.
        let now = procfs::image(self.tgid);
        if now.is_none() || now != self.before {
            return self.finish(g, now);
        }
        let state = procfs::syscall_of(self.tid);
        if state.is_some() && !in_exec(&state, self.nr) {
            return self.finish(g, None);
        }
        {
            let mut done = self.done.lock().unwrap();
            if *done {
                return Ok(());
            }
            *done = true;
        }
        let row = g.row(self.tgid, "unverified", &self.prog, &self.argv, &[], "verify",
                        &pystr::s("still in its exec; ended"), 0.0, "", &[]);
        g.write(&row)?;
        // SAFETY: plain signal.
        unsafe { libc::kill(self.tgid, libc::SIGKILL) };
        Ok(())
    }

    // Checks the image ``now`` once, then lets a held process go on, or kills it when what
    // runs was refused.
    fn finish(&self, g: &Guard, now: Option<Image>) -> Result<(), Raise> {
        {
            let mut done = self.done.lock().unwrap();
            if *done {
                return Ok(());
            }
            *done = true;
        }
        let mut killed = false;
        let r = if now.is_some() && now != self.before {
            match self.check(g) {
                Ok(ok) => {
                    killed = !ok;
                    Ok(())
                }
                Err(e) => Err(e),
            }
        } else {
            Ok(())
        };
        if killed {
            // SAFETY: plain signal.
            unsafe { libc::kill(self.tgid, libc::SIGKILL) };
        } else if *self.held.lock().unwrap() {
            // SAFETY: plain signal.
            unsafe { libc::kill(self.tgid, libc::SIGCONT) };
        }
        r
    }

    // Returns: Whether what runs now is what was checked, or (stopped first) passes the same
    //   check. False means it is to be killed.
    fn check(&self, g: &Guard) -> Result<bool, Raise> {
        procfs::settled(self.tgid);
        let read = (|| -> Result<((u64, u64), S, Vec<S>), i32> {
            let (dev, ino, _) = procfs::stat(&format!("/proc/{}/exe", self.tgid))?;
            let real = pystr::fsdecode(&procfs::readlink(&format!("/proc/{}/exe", self.tgid))?);
            let raw = procfs::read(&format!("/proc/{}/cmdline", self.tgid))?;
            let mut parts: Vec<&[u8]> = raw.split(|&b| b == 0).collect();
            parts.pop();
            Ok(((dev, ino), real, parts.iter().map(|a| pystr::fsdecode(a)).collect()))
        })();
        let Ok((ident, real, cmdline)) = read else { return Ok(true) };
        if cmdline.is_empty() && !procfs::has_memory(self.tgid) {
            return Ok(true); // it has already ended (or is ending)
        }
        let same = if !self.prog.script.is_empty() {
            let mut tail = vec![self.filename.clone()];
            tail.extend(self.argv.iter().skip(1).cloned());
            self.prog.script.contains(&ident) && cmdline.len() >= tail.len()
                && cmdline[cmdline.len() - tail.len()..] == tail[..]
        } else {
            let want: Vec<S> = if self.argv.is_empty() { vec![S::new()] } else { self.argv.clone() };
            Some(ident) == self.prog.ident && real == self.prog.real && cmdline == want
        };
        if same {
            return Ok(true);
        }
        {
            let mut held = self.held.lock().unwrap();
            if !*held {
                // SAFETY: plain signal.
                unsafe { libc::kill(self.tgid, libc::SIGSTOP) };
                *held = true;
            }
        }
        let mut prog = Program::new(real.clone());
        prog.real = real;
        prog.ident = Some(ident);
        let (mut allowed, reason, via, command) =
            g.decide(&prog, &cmdline, &format!("/proc/{}/cwd", self.tgid), self.tgid, self.enforce)?;
        if !self.enforce {
            allowed = true;
        }
        let row = g.row(self.tgid, if allowed { "changed-allow" } else { "changed-kill" }, &prog, &cmdline,
                        &command, via, &reason, 0.0, "", &[]);
        g.write(&row)?;
        Ok(allowed)
    }
}
