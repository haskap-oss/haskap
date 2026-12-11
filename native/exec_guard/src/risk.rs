// native/exec_guard/src/risk.rs
// Purpose: Asks the run's risk service about one command, speaking
//   adapters/_shared/injail/risk_client.py's protocol exactly as risk_client.ask does (one
//   JSON line out, one back, a timeout on each socket operation, every failure a refusal
//   with the same words), so no Python runs for it.
// Used by: guard.rs (_decide's call of the service, and of ExecGuard's own decide function
//   behind its bridge socket).

use crate::pyjson::{self, V};
use crate::pystr::{self, errno, os_error_name, S};
use std::time::Instant;

// The most of an answer read (risk_client.MAX_ANSWER).
const MAX_ANSWER: usize = 64 * 1024;

// What asking gave: (allowed, reason), or (bridge only) the name of the exception the
// decide function raised.
pub enum Answer {
    Given(bool, S),
    Raised(String),
}

// A failure of the exchange: the Python exception's class name.
struct Why(String);

// Returns: Err for OSError errno ``e``.
fn os(e: i32) -> Why {
    Why(os_error_name(e).to_string())
}

// One socket, closed when dropped.
struct Sock(i32);

impl Drop for Sock {
    fn drop(&mut self) {
        // SAFETY: the descriptor is this value's own.
        unsafe { libc::close(self.0) };
    }
}

// Waits until ``fd`` is ready for ``events`` (or forever without a deadline).
// Errors: TimeoutError past the deadline; the poll's own error.
fn wait(fd: i32, events: i16, deadline: Option<Instant>) -> Result<(), Why> {
    let Some(deadline) = deadline else { return Ok(()) };
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        let ms = (left.as_nanos().div_ceil(1_000_000)).min(i32::MAX as u128) as i32;
        let mut p = libc::pollfd { fd, events, revents: 0 };
        // SAFETY: p is one valid pollfd.
        let n = unsafe { libc::poll(&mut p, 1, ms) };
        if n < 0 {
            let e = errno();
            if e == libc::EINTR {
                continue;
            }
            return Err(os(e));
        }
        if n == 0 {
            return Err(Why("TimeoutError".into()));
        }
        return Ok(());
    }
}

// Returns: The first line of the answer to ``request`` from the socket at ``path`` (as
//   risk_client reads it). Errors: the exception risk_client.ask would have caught.
fn exchange(path: &[u32], request: &[u8], timeout: Option<f64>) -> Result<Vec<u8>, Why> {
    let addr = pystr::fsencode(path).ok_or_else(|| Why("UnicodeEncodeError".into()))?;
    // SAFETY: plain socket creation.
    let fd = unsafe { libc::socket(libc::AF_UNIX, libc::SOCK_STREAM | libc::SOCK_CLOEXEC, 0) };
    if fd < 0 {
        return Err(os(errno()));
    }
    let sock = Sock(fd);
    // SAFETY: sockaddr_un is plain data; zeroed is a valid value.
    let mut sa: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    sa.sun_family = libc::AF_UNIX as libc::sa_family_t;
    let base = std::mem::size_of::<libc::sa_family_t>();
    let len = if addr.is_empty() || addr[0] != 0 {
        if addr.len() >= sa.sun_path.len() {
            return Err(Why("OSError".into()));
        }
        base + addr.len() + 1
    } else {
        if addr.len() > sa.sun_path.len() {
            return Err(Why("OSError".into()));
        }
        base + addr.len()
    };
    for (i, b) in addr.iter().enumerate() {
        sa.sun_path[i] = *b as libc::c_char;
    }
    let deadline_of = |t: Option<f64>| t.map(|t| Instant::now() + std::time::Duration::from_secs_f64(t.max(0.0)));
    if timeout.is_some() {
        // SAFETY: fcntl on our own descriptor.
        unsafe { libc::fcntl(fd, libc::F_SETFL, libc::fcntl(fd, libc::F_GETFL) | libc::O_NONBLOCK) };
    }
    loop {
        // SAFETY: sa is a valid sockaddr_un of length len.
        let rc = unsafe { libc::connect(fd, &sa as *const _ as *const libc::sockaddr, len as libc::socklen_t) };
        if rc == 0 {
            break;
        }
        let e = errno();
        if e == libc::EINTR {
            continue;
        }
        if e == libc::EINPROGRESS && timeout.is_some() {
            wait(fd, libc::POLLOUT, deadline_of(timeout))?;
            let mut err: i32 = 0;
            let mut l = std::mem::size_of::<i32>() as libc::socklen_t;
            // SAFETY: err and l are valid for SO_ERROR.
            unsafe { libc::getsockopt(fd, libc::SOL_SOCKET, libc::SO_ERROR, &mut err as *mut _ as *mut _, &mut l) };
            if err != 0 {
                return Err(os(err));
            }
            break;
        }
        return Err(os(e));
    }
    let deadline = deadline_of(timeout);
    let mut sent = 0;
    while sent < request.len() {
        wait(fd, libc::POLLOUT, deadline)?;
        // SAFETY: the slice is valid for its length.
        let n = unsafe { libc::send(fd, request[sent..].as_ptr() as *const _, request.len() - sent, libc::MSG_NOSIGNAL) };
        if n < 0 {
            let e = errno();
            if e == libc::EINTR || (timeout.is_some() && e == libc::EAGAIN) {
                continue;
            }
            return Err(os(e));
        }
        sent += n as usize;
    }
    let mut data: Vec<u8> = Vec::new();
    let mut buf = [0u8; 4096];
    while !data.contains(&b'\n') && data.len() < MAX_ANSWER {
        let n = loop {
            wait(fd, libc::POLLIN, deadline_of(timeout))?;
            // SAFETY: buf is valid for its length.
            let n = unsafe { libc::recv(fd, buf.as_mut_ptr() as *mut _, buf.len(), 0) };
            if n < 0 {
                let e = errno();
                if e == libc::EINTR || (timeout.is_some() && e == libc::EAGAIN) {
                    continue;
                }
                return Err(os(e));
            }
            break n as usize;
        };
        if n == 0 {
            break;
        }
        data.extend_from_slice(&buf[..n]);
    }
    drop(sock);
    let line = match data.iter().position(|&b| b == b'\n') {
        Some(i) => data[..i].to_vec(),
        None => data,
    };
    Ok(if line.is_empty() { b"{}".to_vec() } else { line })
}

// Returns: The request line risk_client.ask sends: json.dumps({"command", "cwd"}) + "\n".
fn request(command: &[u32], cwd: &[u32]) -> Vec<u8> {
    let mut out = b"{\"command\": ".to_vec();
    pystr::json_str_ascii(&mut out, command);
    out.extend_from_slice(b", \"cwd\": ");
    pystr::json_str_ascii(&mut out, cwd);
    out.extend_from_slice(b"}\n");
    out
}

// Returns: (allowed, reason) as risk_client.ask(command, cwd, path=path, timeout=timeout)
//   returns it; for a bridge (``bridge``: ExecGuard's own decide function), the exception
//   that function raised instead, when it raised one.
pub fn ask(command: &[u32], cwd: &[u32], path: &[u32], timeout: Option<f64>, bridge: bool) -> Answer {
    if path.is_empty() {
        return Answer::Given(false, pystr::s("Haskap's safety check is not reachable from this sandbox."));
    }
    let answer = exchange(path, &request(command, cwd), timeout)
        .and_then(|line| pyjson::loads(&line).map_err(|f| match f {
            pyjson::Fail::Recursion => Why("!RecursionError".into()),
            f => Why(f.name().into()),
        }));
    let answer = match answer {
        Ok(a) => a,
        Err(Why(name)) => {
            if let Some(raised) = name.strip_prefix('!') {
                // Not one of the exceptions risk_client catches: it propagates.
                return Answer::Raised(raised.to_string());
            }
            return Answer::Given(false, pystr::s(&format!("Haskap's safety check did not answer ({name}).")));
        }
    };
    if bridge {
        if let Some(V::Str(name)) = answer.get("error") {
            return Answer::Raised(pystr::lossy(name));
        }
    }
    let allowed = match (&answer, answer.get("allowed")) {
        (V::Dict(_), Some(V::Bool(b))) => *b,
        _ => return Answer::Given(false, pystr::s("Haskap's safety check answered in a shape it does not know.")),
    };
    let reason = match answer.get("reason") {
        Some(v) if v.truthy() => v.py_str(),
        _ => S::new(),
    };
    Answer::Given(allowed, reason)
}

// Returns: risk_client.ask's reading of a raw answer ``data`` (the bytes it received), for
//   the test mode: (allowed, reason), or the name of an exception that would propagate.
pub fn read_answer(data: &[u8]) -> Result<(bool, S), String> {
    let line = match data.iter().position(|&b| b == b'\n') {
        Some(i) => data[..i].to_vec(),
        None => data.to_vec(),
    };
    let line = if line.is_empty() { b"{}".to_vec() } else { line };
    let answer = match pyjson::loads(&line) {
        Ok(a) => a,
        Err(pyjson::Fail::Recursion) => return Err("RecursionError".into()),
        Err(f) => return Ok((false, pystr::s(&format!("Haskap's safety check did not answer ({}).", f.name())))),
    };
    let allowed = match (&answer, answer.get("allowed")) {
        (V::Dict(_), Some(V::Bool(b))) => *b,
        _ => return Ok((false, pystr::s("Haskap's safety check answered in a shape it does not know."))),
    };
    let reason = match answer.get("reason") {
        Some(v) if v.truthy() => v.py_str(),
        _ => S::new(),
    };
    Ok((allowed, reason))
}
